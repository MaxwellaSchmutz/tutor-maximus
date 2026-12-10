"""tutor.codecheck: parser tags, syntax-tree facts and the vetoes that can only lower a verdict."""
import builtins

import pytest

from tutor import codecheck
from tutor.codecheck import facts, parse, veto

RECURSIVE = "def leaf_count(tree):\n    if isinstance(tree, int):\n        return 1\n    return sum(leaf_count(t) for t in tree)\n"
TALLY = "class Tally:\n    def __init__(self):\n        self.count = 0\n    def add(self, text):\n        self.count += int(text)\n        return self.count\n"


@pytest.mark.parametrize("code,tag,line", [
    ("def f(x) return 1", "def_header", 1),
    ("def f(x)\n    return 1", "def_header", 1),
    ("class Tally\n    pass", "def_header", 1),
    ("x = 1\nif x > 0\n    y = 1", "block_colon", 2),
    ("for i in range(3)\n    pass", "block_colon", 1),
    ("while True print(1)", "block_colon", 1),
    ("def f(x):\nreturn 1", "indentation", 2),
    ("def f(x):\n    return 1\n  y = 2", "indentation", 3),
    ("x = 1\n    y = 2", "indentation", 2),
    ("x = [1, 2\n", "bracket", 1),
    ("print(1))", "bracket", 1),
    ("s = \"abc\n", "string", 1),
    ("s = '''abc", "string", 1),
    ("x = = 2", "other", 1),
])
def test_parse_tags_the_construct_where_the_parser_stopped(code, tag, line):
    out = parse(code)
    assert out["ok"] is False and out["error"]["tag"] == tag and out["error"]["line"] == line
    assert out["error"]["tag"] in codecheck.TAGS and isinstance(out["error"]["msg"], str) and out["error"]["msg"]
    assert tag in codecheck.CONSTRUCT


def test_parse_accepts_valid_and_empty_text_and_survives_hostile_input():
    assert parse(RECURSIVE) == {"ok": True, "error": None}
    assert parse("") == {"ok": True, "error": None} and parse("# only a comment") == {"ok": True, "error": None}
    assert parse("x = 1\x00")["ok"] is False                       # a null byte is a ValueError in ast.parse
    assert parse("(" * 5000)["ok"] is False                        # deep nesting must not escape as an exception


def test_learner_code_is_parsed_and_never_executed(tmp_path, monkeypatch):
    marker = tmp_path / "ran.txt"
    code = f"open({str(marker)!r}, 'w').write('x')\nimport os\nos.mkdir({str(tmp_path / 'made')!r})\nraise SystemExit(3)\n"
    for name in ("exec", "eval"):
        monkeypatch.setattr(builtins, name, lambda *a, **k: (_ for _ in ()).throw(AssertionError("learner code was run")))
    assert parse(code)["ok"] is True
    assert facts(code)["parsed"] is True and veto("py.iteration", facts(code)) == "unknown"
    monkeypatch.undo()
    assert not marker.exists() and not (tmp_path / "made").exists()


def test_facts_list_defs_classes_self_calls_loops_instance_state_and_conversions():
    f = facts(RECURSIVE)
    assert (f["parsed"], f["defs"], f["classes"], f["self_calls"], f["loops"]) == (True, ["leaf_count"], [], ["leaf_count"], 1)
    t = facts(TALLY)
    assert t["classes"] == ["Tally"] and t["self_attr_assign"] == ["Tally"] and t["conversions"] == ["int"]
    assert set(t["defs"]) == {"__init__", "add"} and t["self_calls"] == [] and t["loops"] == 0
    loops = facts("for a in xs:\n    while a:\n        a -= 1\nys = [float(x) for x in xs]\nzs = {str(x): x for x in xs}\n")
    assert loops["loops"] == 4 and loops["conversions"] == ["float", "str"]
    method = facts("class Node:\n    def depth(self):\n        return 1 + self.depth()\n")
    assert method["self_calls"] == ["depth"] and method["self_attr_assign"] == []
    # a class attribute or a local variable is not instance state; calling another function is not recursion
    assert facts("class Tally:\n    count = 0\n    def add(self, text):\n        count = int(text)\n        return count\n")["self_attr_assign"] == []
    assert facts("def f(x):\n    return g(x)\ndef g(x):\n    return x\n")["self_calls"] == []
    # two functions that call each other are recursive, so a required-recursion veto must not fire on them
    mutual = facts("def count(tree):\n    return 1 if isinstance(tree, int) else each(tree)\ndef each(trees):\n    return sum(count(t) for t in trees)\n")
    assert mutual["self_calls"] == ["count", "each"] and veto("py.recursion", mutual, {"py.recursion": True}) is None


def test_facts_of_unparseable_or_empty_text_are_empty_and_say_so():
    broken = facts("def f(x) return f(x)")
    assert broken["parsed"] is False and broken["self_calls"] == [] and broken["loops"] == 0
    assert set(broken) >= {"defs", "classes", "self_calls", "loops", "self_attr_assign", "conversions"}
    empty = facts("")
    assert empty["parsed"] is True and empty["statements"] == 0


def test_veto_lowers_a_claimed_success_only_when_the_construct_is_absent():
    iterative = facts("def leaf_count(tree):\n    total = 0\n    for t in tree:\n        total += 1\n    return total\n")
    assert veto("py.recursion", facts(RECURSIVE)) is None
    assert veto("py.recursion", iterative) == "unknown"
    assert veto("py.recursion", iterative, {"py.recursion": True}) == "gap"
    assert veto("py.iteration", iterative) is None and veto("py.iteration", facts("def f(x):\n    return x + 1\n")) == "unknown"
    assert veto("py.object_state", facts(TALLY)) is None
    no_state = facts("class Tally:\n    def add(self, text):\n        return int(text)\n")
    assert veto("py.object_state", no_state) == "unknown" and veto("py.object_state", no_state, {"py.object_state": True}) == "gap"
    for verdict in ("gap", "unknown"):
        assert "Checked from the code" in codecheck.veto_reason("py.recursion", verdict)


def test_veto_never_applies_to_other_skills_unparsed_code_or_missing_facts():
    plain = facts("x = 1\n")
    for skill in ("py.algorithm", "py.syntax", "py.types", "m290.anything"):
        assert veto(skill, plain, {skill: True}) is None
    assert veto("py.recursion", facts("def f(x) return 1"), {"py.recursion": True}) is None     # the parser error is its own observation
    assert veto("py.recursion", None) is None and veto("py.recursion", {}) is None
    assert veto("py.recursion", facts("# nothing yet"), {"py.recursion": True}) == "unknown"     # no code shows nothing either way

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


@pytest.mark.parametrize("code,names", [
    # the function is handed to map instead of being called by name
    ("def leaf_count(tree):\n    if isinstance(tree, int):\n        return 1\n    return sum(map(leaf_count, tree))\n", ["leaf_count"]),
    # a method calls the same method on its children, not on self
    ("class Node:\n    def __init__(self, kids):\n        self.kids = kids\n    def size(self):\n        return 1 + sum(k.size() for k in self.kids)\n", ["size"]),
    ("import functools\ndef depth(t):\n    return 0 if isinstance(t, int) else 1 + functools.reduce(max, map(depth, t), 0)\n", ["depth"]),
    ("def walk(t):\n    step = walk\n    return [step(c) for c in t] if isinstance(t, list) else t\n", ["walk"]),
])
def test_recursion_through_a_passed_name_or_another_objects_method_is_not_vetoed(code, names):
    f = facts(code)
    assert f["self_calls"] == names
    assert veto("py.recursion", f, {"py.recursion": True}) is None and veto("py.recursion", f) is None


def test_code_that_never_refers_to_its_own_name_is_still_a_required_recursion_gap():
    iterative = facts("def leaf_count(tree):\n    total = 0\n    stack = [tree]\n    while stack:\n        t = stack.pop()\n"
                      "        if isinstance(t, int):\n            total += 1\n        else:\n            stack.extend(t)\n    return total\n")
    assert iterative["self_calls"] == [] and veto("py.recursion", iterative, {"py.recursion": True}) == "gap"
    other = facts("class Node:\n    def size(self):\n        return len(self.kids)\n")       # reads an attribute, calls nothing of its own
    assert other["self_calls"] == [] and veto("py.recursion", other, {"py.recursion": True}) == "gap"


def test_shows_construct_checks_the_tree_for_what_a_syntax_drill_was_about():
    shows = codecheck.shows_construct
    assign, function, loop = facts("x = 1\n"), facts("def area(w, h):\n    return w * h\n"), facts("for i in range(3):\n    print(i)\n")
    assert facts("if x:\n    pass\n")["blocks"] == 1 and loop["blocks"] == 1 and assign["blocks"] == 0
    assert facts("ys = [x for x in xs]\n")["blocks"] == 0                      # a comprehension has no block colon
    assert (shows("def_header", assign), shows("def_header", function), shows("def_header", facts("class A:\n    pass\n"))) == (False, True, True)
    assert (shows("block_colon", assign), shows("block_colon", function), shows("block_colon", loop)) == (False, False, True)
    assert (shows("indentation", assign), shows("indentation", function), shows("indentation", loop)) == (False, True, True)
    for tag in ("bracket", "string", "other", None):                           # nothing structural to require
        assert shows(tag, assign) is None
    assert shows("def_header", facts("def f(x) return 1")) is None and shows("def_header", None) is None

"""Deterministic facts about a learner's Python, from the standard library parser only.

Learner code is parsed, never compiled, imported or executed. parse() says whether the
text is Python and tags the construct where the parser stopped; facts() lists what the
syntax tree contains; veto() says when those facts contradict a grader's 'success'.
A veto can only lower a verdict. Nothing here can raise one. Where the tree cannot rule a
construct out (a function that refers to its own name in any way may be recursive), the
facts say it is present, so the grader's verdict stands.
"""
import ast
import re

TAGS = ("def_header", "block_colon", "indentation", "bracket", "string", "other")
CONSTRUCT = {
    "def_header": "a def or class header line, which must end with a colon",
    "block_colon": "the colon that ends an if, for, while, else, try or with line",
    "indentation": "consistent indentation of the lines inside a block",
    "bracket": "matching opening and closing brackets",
    "string": "opening and closing quotes of a string",
    "other": "the form of a single Python statement",
}
CONVERSIONS = ("int", "float", "str", "bool", "list", "tuple", "set", "dict")
HEADER = re.compile(r"\s*(async\s+def|def|class)\b")
BLOCK = re.compile(r"\s*(if|elif|else|for|while|try|except|finally|with|match|case|async\s+for|async\s+with)\b")
BLOCKS = (ast.If, ast.Try, ast.With, ast.AsyncWith, ast.Match) + ((ast.TryStar,) if hasattr(ast, "TryStar") else ())
VETOED = ("py.recursion", "py.object_state", "py.iteration")
ERRORS = (SyntaxError, ValueError, RecursionError, MemoryError)


def _tree(code):
    return ast.parse(code if isinstance(code, str) else "")


def _tag(exc, code):
    msg = str(getattr(exc, "msg", "") or exc)
    if isinstance(exc, IndentationError) or "indent" in msg:
        return "indentation"
    if "unterminated" in msg and "string" in msg or "EOL while scanning" in msg or "EOF while scanning" in msg:
        return "string"
    if "was never closed" in msg or "unmatched" in msg or "does not match opening" in msg:
        return "bracket"
    lines = str(code).splitlines()
    n = getattr(exc, "lineno", None)
    line = lines[n - 1] if isinstance(n, int) and 0 < n <= len(lines) else str(getattr(exc, "text", "") or "")
    line = line.split("#")[0].rstrip()
    if "expected ':'" in msg or ("invalid syntax" in msg and not line.endswith(":")):
        if HEADER.match(line):
            return "def_header"
        if BLOCK.match(line):
            return "block_colon"
    return "other"


def parse(code):
    """{'ok': bool, 'error': None | {'line', 'msg', 'tag'}}. Empty text parses."""
    try:
        _tree(code)
    except ERRORS as exc:
        return {"ok": False, "error": {"line": getattr(exc, "lineno", None), "msg": str(getattr(exc, "msg", "") or exc),
                                       "tag": _tag(exc, code)}}
    return {"ok": True, "error": None}


def _self_assigned(function):
    """True when a method assigns to an attribute of its first parameter (self.count = ..., self.count += ...)."""
    args = function.args.posonlyargs + function.args.args
    if not args:
        return False
    me = args[0].arg
    for n in ast.walk(function):
        targets = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, (ast.AugAssign, ast.AnnAssign)) else []
        for target in targets:
            for part in ast.walk(target):
                if isinstance(part, ast.Attribute) and isinstance(part.value, ast.Name) and part.value.id == me:
                    return True
    return False


def facts(code):
    """What the syntax tree contains. 'parsed' is False (and every list empty) when the text is not Python."""
    out = {"parsed": False, "statements": 0, "defs": [], "classes": [], "self_calls": [], "loops": 0,
           "self_attr_assign": [], "conversions": [], "blocks": 0}
    try:
        tree = _tree(code)
    except ERRORS:
        return out
    out.update(parsed=True, statements=len(tree.body))
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    called = {}
    for node in ast.walk(tree):
        if isinstance(node, functions):
            out["defs"].append(node.name)
            # Every way the body can reach a function counts as a possible call: a direct call, the name passed
            # as a value (map(leaf_count, tree)), a method on self or cls, or a same-named method on another
            # object (child.size() inside size). Missing one would turn correct recursion into a counted gap.
            for n in ast.walk(node):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                    called.setdefault(node.name, set()).add(n.id)
                elif isinstance(n, ast.Attribute) and (n.attr == node.name or isinstance(n.value, ast.Name) and n.value.id in ("self", "cls")):
                    called.setdefault(node.name, set()).add(n.attr)
        elif isinstance(node, ast.ClassDef):
            out["classes"].append(node.name)
            if any(isinstance(item, functions) and _self_assigned(item) for item in node.body):
                out["self_attr_assign"].append(node.name)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.While, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            out["loops"] += 1
            out["blocks"] += isinstance(node, (ast.For, ast.AsyncFor, ast.While))
        elif isinstance(node, BLOCKS):
            out["blocks"] += 1
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in CONVERSIONS:
            if node.func.id not in out["conversions"]:
                out["conversions"].append(node.func.id)
    # A function is recursive when it can reach itself: directly, or through other functions defined here.
    for name in out["defs"]:
        seen, todo = set(), list(called.get(name, ()))
        while todo:
            step = todo.pop()
            if step not in seen and step in called:
                seen.add(step)
                todo.extend(called[step])
        if name in seen and name not in out["self_calls"]:
            out["self_calls"].append(name)
    return out


def veto(skill_id, facts, required=None):
    """None, or the verdict a claimed 'success' must be lowered to.

    'unknown' when the code cannot show the skill (no code, or the construct is absent);
    'gap' only when the task explicitly required the construct (required[skill_id] is true)
    and parsed code does not contain it. Code that does not parse is never vetoed here:
    the parser error is its own observation and says nothing about the other skills.
    """
    if skill_id not in VETOED or not facts or not facts.get("parsed"):
        return None
    if not facts.get("statements"):
        return "unknown"
    present = {"py.recursion": facts.get("self_calls"), "py.object_state": facts.get("self_attr_assign"),
               "py.iteration": facts.get("loops")}[skill_id]
    if present:
        return None
    return "gap" if (required or {}).get(skill_id) else "unknown"


def veto_reason(skill_id, verdict):
    what = {"py.recursion": "no function in the submitted Python calls itself",
            "py.object_state": "no class in the submitted Python assigns to an attribute of its own instance",
            "py.iteration": "the submitted Python has no loop or comprehension"}.get(skill_id, "the construct is absent")
    return ("Checked from the code: %s, which this task required." if verdict == "gap"
            else "Checked from the code: %s, so this answer does not show the skill.") % what


def shows_construct(tag, facts):
    """Whether parsed code contains the construct a syntax drill was about. None when the tag names nothing checkable.

    def_header: a def or class. block_colon: an if, for, while, try, with or match block.
    indentation: any of those. Brackets, strings and 'other' have no structural requirement,
    so the parser's verdict stands.
    """
    if not facts or not facts.get("parsed"):
        return None
    headers = bool(facts.get("defs") or facts.get("classes"))
    if tag == "def_header":
        return headers
    if tag == "block_colon":
        return bool(facts.get("blocks"))
    if tag == "indentation":
        return bool(headers or facts.get("blocks"))
    return None

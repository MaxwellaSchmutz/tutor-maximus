"""Loop courses: the modules python_tutor.py can run, and the rules each one must meet.

A loop course is a module with the names in NAMES. python_tutor.py loads one per process
(env TUTOR_COURSE). check() is run on load, so a course that breaks a rule never starts.
"""
import importlib
import re

from . import registry

LOOPS = {"python": "tutor.course_python", "proofs290": "tutor.course_proofs290"}
NAMES = ("COURSE_ID", "FACTORS", "IDS", "SKILL_ID", "LABEL", "DIMENSION", "PREREQ", "TASKS", "PRIMARY", "UNITS", "SCOPE",
         "DIMENSION_GUIDE", "SPEC", "ANSWER", "EDITOR", "FORMAT", "STATIC", "CONSTRUCT", "IDEA", "FORM", "ANSWER_KEY", "PURPOSE",
         "RUBRIC_VERSION", "SOURCE", "DB_FILE", "REFERENCE", "SYMBOLS", "WORDS")
WORDS = ("none_submitted", "empty_answer", "drill_title", "plan_label", "answer_label", "answer_short", "answer_new",
         "fill_label", "learner", "teacher")
PAGE_WORDS = ("plan_label", "answer_label", "answer_short", "answer_new", "fill_label")     # the only words the page is sent


def load(key):
    """The course module for a key of LOOPS, or for a dotted module path."""
    course = importlib.import_module(LOOPS.get(key, key))
    check(course)
    return course


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def check(course):
    """Raises ValueError naming the first rule the course breaks."""
    def need(ok, what):
        if not ok:
            raise ValueError(f"{getattr(course, '__name__', course)}: {what}")

    for name in NAMES:
        need(hasattr(course, name), "missing " + name)
    factors, ids = course.FACTORS, course.IDS
    need(len(factors) == len(ids) == len(set(ids)), "FACTORS and IDS must pair up, with no id twice")
    need(course.IDEA in factors and course.FORM in factors, "IDEA and FORM must be in FACTORS")
    need(course.DIMENSION.get(course.SKILL_ID[course.IDEA]) == "conceptual", "IDEA must be the conceptual skill")
    need(course.DIMENSION.get(course.SKILL_ID[course.FORM]) == "notation", "FORM must be the notation skill")
    for sid, needs in course.PREREQ.items():
        need(sid in ids and all(p in ids for p in needs), "PREREQ names an unknown skill")
    seen = {}

    def acyclic(sid):
        if seen.get(sid) == 1:
            return False
        if sid not in seen:
            seen[sid] = 1
            if not all(acyclic(p) for p in course.PREREQ.get(sid, ())):
                return False
            seen[sid] = 2
        return True
    need(all(acyclic(sid) for sid in ids), "PREREQ has a cycle")
    need(len(course.PRIMARY) == len(course.TASKS), "PRIMARY needs one entry per task")
    idea, form = factors.index(course.IDEA), factors.index(course.FORM)
    for n, (title, prompt, indices) in enumerate(course.TASKS):
        need(_text(title) and _text(prompt), f"task {n} needs a title and a prompt")
        need(all(type(i) is int and 0 <= i < len(factors) for i in indices), f"task {n} has a bad index")
        need(course.PRIMARY[n] in indices and idea in indices and form in indices, f"task {n} must include its primary skill, IDEA and FORM")
    unit_ids = [u["id"] for u in course.UNITS]
    need(len(set(unit_ids)) == len(unit_ids), "unit ids must be unique")
    for u in course.UNITS:
        need(u["skills"] and all(s in factors for s in u["skills"]), f"unit {u['id']} needs skills from FACTORS")
    need(all(any(f in u["skills"] for u in course.UNITS) for f in factors), "every skill must be in a unit")
    need(course.ANSWER in ("code", "proof") and course.EDITOR in ("code", "math"), "unknown ANSWER or EDITOR")
    need(course.STATIC is not None or course.FORMAT is False, "FORMAT needs STATIC")
    need(course.STATIC is None or callable(getattr(course, "required", None)), "STATIC needs required(problem)")
    need(course.ANSWER != "proof" or _text(getattr(course, "RUBRIC", None)), "a proof course needs RUBRIC")
    ref = course.REFERENCE
    need(ref is None or len(ref) == len(course.TASKS) and all(_text(r) for r in ref), "REFERENCE needs one text per task")
    need(all(_text(course.WORDS.get(k)) for k in WORDS), "WORDS is incomplete")
    need("other" in course.CONSTRUCT, "CONSTRUCT needs 'other'")
    need(all(len(pair) == 2 and all(isinstance(x, str) for x in pair) for pair in course.SYMBOLS), "SYMBOLS must be pairs of text")
    registry.check(course.SPEC)
    need(course.SPEC.id == course.COURSE_ID, "SPEC.id must be COURSE_ID")


LOOSE = "$ \t\r\n"       # what a model drops or adds when it copies a line of TeX


def quoted(course, quote, *texts):
    """The learner's own words a quote points at, or None.

    Code must match exactly, and any text that is not empty counts. In a proof the quote must hold more than spaces;
    its $ signs and spaces may differ, and so may the stop a model ends a cut sentence with; the stretch of the
    learner's text is returned.
    """
    proof = course.ANSWER == "proof"
    if not isinstance(quote, str) or not (quote.strip() if proof else quote):
        return None
    if any(quote in t for t in texts):
        return quote
    want = "".join(ch for ch in quote if ch not in LOOSE).strip(".,;:…")
    if not proof or not want:
        return None
    for text in texts:
        kept = [i for i, ch in enumerate(text) if ch not in LOOSE]
        at = "".join(text[i] for i in kept).find(want)
        if at >= 0:
            return text[kept[at]:kept[at + len(want) - 1] + 1]
    return None


# A model that is told to keep line breaks out of JSON sometimes writes the two characters \ and n instead.
# TeX commands that begin with \n are left alone: a lower-case letter follows, or one of the negated arrows.
TYPED_BREAK = re.compile(r"\\n(?![a-z])(?!Rightarrow|Leftarrow|Leftrightarrow|[vV][dD]ash)")


def lines(value):
    """The same reply with every line break that was typed as \\ n made a real one."""
    if isinstance(value, dict):
        return {k: lines(v) for k, v in value.items()}
    if isinstance(value, list):
        return [lines(v) for v in value]
    return TYPED_BREAK.sub("\n", value) if isinstance(value, str) else value


class Tidy:
    """A model whose replies go through lines(). For courses written in TeX; code may hold \\ n on purpose."""

    def __init__(self, model):
        self._model = model

    def __getattr__(self, name):
        return getattr(self._model, name)

    def thorough(self):
        return Tidy(self._model.thorough())

    def complete(self, *args, **kwargs):
        return lines(self._model.complete(*args, **kwargs))


def fill(value, course):
    """Put the course's words into a prompt, or into every prompt of a dict or tuple."""
    if isinstance(value, dict):
        return {k: fill(v, course) for k, v in value.items()}
    if isinstance(value, tuple):
        return tuple(fill(v, course) for v in value)
    return (value.replace("[[learner]]", course.WORDS["learner"]).replace("[[teacher]]", course.WORDS["teacher"])
            .replace("[[scope]]", course.SPEC.scope_label))

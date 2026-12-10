"""Seeded Python course: six assessed skills and the four entrance tasks.

The skills are the reviewed, assessed layer. A graph extracted from course files can
add concepts around them but never replaces or rewrites them.
"""
from .registry import CourseSpec, SkillSpec, register

COURSE_ID = "python"
FACTORS = ("Algorithm", "Python syntax", "Types and conversion", "Iteration and indexing", "Object state", "Recursion")
IDS = ("py.algorithm", "py.syntax", "py.types", "py.iteration", "py.object_state", "py.recursion")
SKILL_ID = dict(zip(FACTORS, IDS))
LABEL = dict(zip(IDS, FACTORS))
DIMENSION = {"py.algorithm": "conceptual", "py.syntax": "notation"}  # every other skill is procedural
# Each skill REQUIRES the skills listed for it.
PREREQ = {"py.recursion": ("py.iteration",), "py.object_state": ("py.types",), "py.iteration": ("py.types",)}
# Entrance tasks: title, prompt, indices into FACTORS of the skills each one can show.
TASKS = [
    ("Homework 00–01 · parsing and decisions", "Write total_minutes(entries). Each entry is a string such as '12'. Return the sum of the values at least 10. An empty list returns 0.", [0,1,2,3]),
    ("Homework 02 · grids and pixels", "Write bright_positions(rows). Return the (x, y) coordinates of values above 200 in a rectangular list of rows, in row order. For [[4, 210], [201, 8]] return [(1, 0), (0, 1)].", [0,1,3]),
    ("Homework 03 · classes", "Define a Tally with an initial integer count of zero. Its add(text) method receives an integer written as a string, updates this instance's count and returns the new count. Two tallies must keep separate counts.", [0,1,2,4]),
    ("Homework 04 and Project 03 · recursion", "Write recursive leaf_count(tree). A tree is an integer or a list of trees. Each integer counts as one leaf. For [7, [8, 9], []] return 3.", [0,1,3,5])
]
SCOPE = "Introductory Python: planning an algorithm, syntax, types and conversion, iteration and indexing, object state and recursion."
DIMENSION_GUIDE = {
    "conceptual": "the plan: what the program must do and an algorithm that would do it",
    "procedural": "the technique carried out correctly: types and conversions, loops and indexing, object state, recursion",
    "notation": "Python syntax: code that parses, with headers, colons, indentation, brackets and quotes written correctly",
    "communication": "names, structure and a stated contract that let a reader follow the code",
}

SPEC = CourseSpec(
    id=COURSE_ID, title="Python programming", domain="code", version=1, contract="python_practice",
    skills=tuple(SkillSpec(id=sid, label=LABEL[sid], dimension=DIMENSION.get(sid, "procedural"),
                           prerequisites=PREREQ.get(sid, ()), body={"factor": LABEL[sid]}, position=n)
                 for n, sid in enumerate(IDS)),
    dimension_guide=DIMENSION_GUIDE,
    diagnostic=tuple({"id": f"task:{n}", "title": title, "prompt": prompt, "level": "entrance",
                      "factors": [FACTORS[i] for i in indices], "skills": [IDS[i] for i in indices]}
                     for n, (title, prompt, indices) in enumerate(TASKS)),
    scope_label=SCOPE,
)
register(SPEC)

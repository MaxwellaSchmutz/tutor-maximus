"""Seeded Python course: six assessed skills the ten entrance tasks and the course units.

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
# Entrance tasks: title, prompt, indices into FACTORS of the skills each one can show. Saved rows refer to them by
# position, so new tasks go at the end.
TASKS = [
    ("Homework 00–01 · parsing and decisions", "Write total_minutes(entries). Each entry is a string such as '12'. Return the sum of the values at least 10. An empty list returns 0.", [0,1,2,3]),
    ("Homework 02 · grids and pixels", "Write bright_positions(rows). Return the (x, y) coordinates of values above 200 in a rectangular list of rows, in row order. x is the column and y is the row, both counted from 0. For [[4, 210, 7], [8, 9, 201]] return [(1, 0), (2, 1)].", [0,1,3]),
    ("Homework 03 · classes", "Define a Tally with an initial integer count of zero. Its add(text) method receives an integer written as a string, updates this instance's count and returns the new count. Two tallies must keep separate counts.", [0,1,2,4]),
    ("Homework 04 and Project 03 · recursion", "Write recursive leaf_count(tree). A tree is an integer or a list of trees. Each integer counts as one leaf. For [7, [8, 9], []] return 3.", [0,1,3,5]),
    ("Homework 01 and Progress Check 1 · records in text", "Write average_plays(lines). Each line is text such as 'Baba Yetu,26': a song title without commas, then its number of plays. Return the average number of plays as a float. Skip any line whose second part is not a whole number. Return 0.0 when no line can be used. For ['A,10', 'B,five', 'C,20'] return 15.0.", [0,1,2,3]),
    ("Homework 05 · dictionaries and strings", "Write count_by_site(links). Each link looks like 'site/page', for example 'news/today'. Return a dictionary from each site to the number of its links. A link with no '/' is ignored. For ['news/today', 'shop/cart', 'news/old', 'home'] return {'news': 2, 'shop': 1}.", [0,1,3]),
    ("Project 01 · functions as arguments", "Write change_pixels(rows, change). rows is a list of lists of integers and change is a function that takes one integer and returns one integer. Return a new list of lists with change applied to every value. The original rows must stay as they were. With a change that doubles, [[1, 2], [3]] gives [[2, 4], [6]].", [0,1,3]),
    ("Homework 03 · a grid that can be copied", "Define a class Board. Board(rows) receives a list of lists of integers. get(x, y) returns the value in column x of row y, set(x, y, value) changes it, and copy() returns a new Board. Changing one of the two boards must never change the other.", [0,1,3,4]),
    ("Project 02 · inheritance", "Define a class Particle that stores x and y and has move(), which returns the particle's position as a tuple (x, y) without changing it. Define Sand, which inherits from Particle; its move() adds one to this instance's y and returns the new position. Sand must not repeat the code that stores x and y.", [0,1,4]),
    ("Homework 04 · recursion on lists", "Write recursive merge(a, b). Both lists are already sorted in ascending order. Return one new sorted list with every item of both, without calling sort or sorted and without changing a or b. For [1, 4] and [2, 3, 9] return [1, 2, 3, 4, 9]. Either list may be empty.", [0,1,5]),
]
PRIMARY = (2, 3, 4, 5, 2, 3, 3, 4, 4, 5)    # the FACTORS index each entrance task is mainly about
# The course in teaching order. The planning agent places the learner on these and draws study steps from them.
UNITS = [
    dict(id="hw00", title="Homework 00 · Pizza", topics="variables, arithmetic, constants, if statements, input and formatted output", skills=["Python syntax", "Types and conversion"]),
    dict(id="hw01", title="Homework 01 · College admissions", topics="reading files, splitting lines, converting text to numbers, lists, functions", skills=["Types and conversion", "Iteration and indexing"]),
    dict(id="pc1", title="Progress Check 1 · Playlist stats", topics="CSV records, totals, first and last item, largest value with ties, formatting durations", skills=["Types and conversion", "Iteration and indexing", "Algorithm"]),
    dict(id="hw02", title="Homework 02 · Image manipulation", topics="nested loops over rows and columns, coordinates, changing pixels, functions with parameters", skills=["Iteration and indexing", "Algorithm"]),
    dict(id="p01", title="Project 01 · Image processing", topics="command-line arguments, functions as arguments, breaking a program into functions", skills=["Algorithm", "Iteration and indexing"]),
    dict(id="hw03", title="Homework 03 · The Grid class", topics="classes, instance attributes, methods, copying, equality, raising errors", skills=["Object state"]),
    dict(id="pc2", title="Progress Check 2 · Library card", topics="designing a small class whose methods update its own state", skills=["Object state", "Types and conversion"]),
    dict(id="p02", title="Project 02 · Falling sand", topics="inheritance, overriding methods, objects that interact on a grid", skills=["Object state", "Algorithm"]),
    dict(id="hw04", title="Homework 04 · Merge sort", topics="recursion on lists, base cases, slicing, merging sorted lists", skills=["Recursion", "Iteration and indexing"]),
    dict(id="p03", title="Project 03 · Recursive mazes", topics="recursive backtracking, undoing a choice, file input and output", skills=["Recursion", "Algorithm"]),
    dict(id="hw05", title="Homework 05 · Robots", topics="string parsing, prefixes, rules kept in an object, polite web requests", skills=["Object state", "Iteration and indexing"]),
    dict(id="p04", title="Project 04 · Web crawler", topics="dictionaries, visited links, work queues, HTML, plotting counts", skills=["Algorithm", "Iteration and indexing"]),
]
SCOPE = "Introductory Python: planning an algorithm, syntax, types and conversion, iteration and indexing, object state and recursion."
DIMENSION_GUIDE = {
    "conceptual": "the plan: what the program must do and an algorithm that would do it",
    "procedural": "the technique carried out correctly: types and conversions, loops and indexing, object state, recursion",
    "notation": "Python syntax: code that parses, with headers, colons, indentation, brackets and quotes written correctly",
    "communication": "names, structure and a stated contract that let a reader follow the code",
}

SPEC = CourseSpec(
    id=COURSE_ID, title="Python programming", domain="code", version=2, contract="python_practice",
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

# What python_tutor.py needs to run this course as a lesson loop (tutor/courses.py lists the names).
from . import codecheck  # noqa: E402

ANSWER, EDITOR, FORMAT = "code", "code", True
STATIC = codecheck              # the answer is parsed, and the parser decides the notation skill
CONSTRUCT = codecheck.CONSTRUCT
IDEA, FORM = "Algorithm", "Python syntax"
ANSWER_KEY = "python"           # the key the answer has in what the model is sent
PURPOSE, RUBRIC_VERSION, SOURCE = "asia", "asia-3", "asia_turn"     # stored with saved work: never change
DB_FILE = "asia_tutor.sqlite3"
REFERENCE = None
SYMBOLS = ()
WORDS = {
    "none_submitted": "No Python submitted.",
    "empty_answer": "Enter a plan or some Python.",
    "drill_title": "Syntax drill",
    "plan_label": "Your idea in pseudocode",
    "answer_label": "Your Python attempt",
    "answer_short": "Your Python",
    "answer_new": "Your Python, new version",
    "fill_label": "The code to complete",
    "learner": "an introductory Python learner",
    "teacher": "Python teacher",
}


def required(problem):
    """The constructs an exercise asks for by name, for codecheck.veto."""
    return {"py.recursion": "recursi" in problem.lower(), "py.object_state": "instance" in problem.lower() or "class" in problem.lower()}
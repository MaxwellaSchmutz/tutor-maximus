"""A made-up proof course for tests of the lesson-loop engine. Its content means nothing."""
from tutor.registry import CourseSpec, SkillSpec, register

COURSE_ID = "stubproof"
FACTORS = ("Proof strategy", "Notation and proof writing", "Injectivity")
IDS = ("stub.strategy", "stub.notation", "stub.injective")
SKILL_ID = dict(zip(FACTORS, IDS))
LABEL = dict(zip(IDS, FACTORS))
DIMENSION = {"stub.strategy": "conceptual", "stub.notation": "notation", "stub.injective": "procedural"}
PREREQ = {}
TASKS = [
    ("Stub · first", "Let $f\\colon \\mathbb{Z}\\to\\mathbb{Z}$ be given by $f(n)=n+4$. Prove that $f$ is injective.", [0, 1, 2]),
    ("Stub · second", "Let $g\\colon \\mathbb{Z}\\to\\mathbb{Z}$ be given by $g(n)=n^2$. Decide whether $g$ is injective and justify it.", [0, 1, 2]),
]
PRIMARY = (2, 2)
UNITS = [dict(id="one", title="Stub unit", topics="made-up topics", skills=list(FACTORS))]
SCOPE = "Stub scope: injective functions on the integers."
DIMENSION_GUIDE = {"conceptual": "what must be shown", "procedural": "the method carried out", "notation": "symbols and reasons written correctly",
                   "communication": "the conclusion stated"}
SPEC = CourseSpec(
    id=COURSE_ID, title="Stub proofs", domain="proof", version=1, contract="proof_practice",
    skills=tuple(SkillSpec(id=sid, label=LABEL[sid], dimension=DIMENSION[sid], prerequisites=PREREQ.get(sid, ()), body={"factor": LABEL[sid]}, position=n)
                 for n, sid in enumerate(IDS)),
    dimension_guide=DIMENSION_GUIDE,
    diagnostic=tuple({"id": f"task:{n}", "title": title, "prompt": prompt, "level": "entrance",
                      "factors": [FACTORS[i] for i in indices], "skills": [IDS[i] for i in indices]} for n, (title, prompt, indices) in enumerate(TASKS)),
    scope_label=SCOPE,
)
register(SPEC)

ANSWER, EDITOR, FORMAT, STATIC = "proof", "math", False, None
CONSTRUCT = {"other": "a definition stated in symbols with every variable introduced"}
IDEA, FORM = "Proof strategy", "Notation and proof writing"
ANSWER_KEY = "proof"
PURPOSE, RUBRIC_VERSION, SOURCE = "m290", "stub-1", "loop_turn"
DB_FILE = "stub_loop.sqlite3"
RUBRIC = "STUB_RUBRIC_CANARY Judge the idea and the proof. Return JSON {observations, feedback}."
REFERENCE = ("STUB_REFERENCE_CANARY one", "STUB_REFERENCE_CANARY two")
SYMBOLS = (("∈", "\\in "), ("→", "\\to "))
WORDS = {
    "none_submitted": "No proof submitted.",
    "empty_answer": "Enter an idea or a proof.",
    "drill_title": "Notation drill",
    "plan_label": "Your idea",
    "answer_label": "Your written proof",
    "answer_short": "Your proof",
    "answer_new": "Your proof, new version",
    "fill_label": "The proof to complete",
    "learner": "a stub learner",
    "teacher": "stub teacher",
}

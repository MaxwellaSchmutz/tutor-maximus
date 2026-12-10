"""Seeded Math 290 course, assembled from the existing reviewed maps.

Nothing here is a second copy: goals, requirements, topics and task designs are read
from goals290, curriculum and practice_designs. Goal nodes keep the goal id
('m290.<slug>') and topic nodes keep the concept id ('math290.<key>'), so ledger rows
join goal_model and concepts without a mapping table.
"""
from .curriculum import MATH_TOPICS
from .goals290 import GOALS, REQUIREMENTS, SCOPE
from .practice_designs import DESIGNS
from .registry import CourseSpec, SkillSpec, register

COURSE_ID = "math290"
TOPIC_KIND = {key: kind for key, _label, kind, _pages, _keywords, _pre in MATH_TOPICS}
DIMENSION_GUIDE = {
    "conceptual": "the definitions and what is to be shown",
    "procedural": "strategy and valid inferences",
    "notation": "variables declared with their domains, quantifiers and symbols written correctly",
    "communication": "justifications and conclusion stated",
}


def dimension(topic_key):
    """Proof-method topics are assessed on carrying the method out; the rest on the idea."""
    return "procedural" if TOPIC_KIND.get(topic_key) == "proof" else "conceptual"


def goal_id(slug):
    return "m290." + slug


def topic_id(key):
    return "math290." + key


def _skills():
    out = []
    for pos, (slug, section, target, topic, pages, refs, pre, variations) in enumerate(GOALS):
        requirements = REQUIREMENTS[slug]
        out.append(SkillSpec(
            id=goal_id(slug), label=target, dimension=dimension(topic), kind="skill",
            prerequisites=tuple(goal_id(p) for p in pre), position=pos,
            body={"section": section, "topic_id": topic_id(topic), "requirements": list(requirements),
                  "variations": list(variations), "exercises": list(refs), "book_pages": list(pages),
                  "budget": {"responses": 14, "minutes": max(20, len(requirements) * 8), "failed_approaches": 2},
                  "design": DESIGNS[slug]}))
    for pos, (key, label, kind, pages, keywords, pre) in enumerate(MATH_TOPICS):
        out.append(SkillSpec(
            id=topic_id(key), label=label, dimension=dimension(key), kind="concept",
            prerequisites=tuple(topic_id(p) for p in pre), position=len(GOALS) + pos,
            body={"topic_kind": kind, "book_pages": list(pages), "keywords": list(keywords)}))
    return tuple(out)


SPEC = CourseSpec(
    id=COURSE_ID, title="Math 290", domain="proof", version=1, contract="math290_proof",
    skills=_skills(), dimension_guide=DIMENSION_GUIDE, scope_label=SCOPE,
    extras={"edges": [[goal_id(g[0]), topic_id(g[3]), "part_of"] for g in GOALS]},
)
register(SPEC)

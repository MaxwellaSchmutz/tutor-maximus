"""Plain-language explanations of what the learner model believes and why.

Pure: no database, no clock, no network, no model call. Every sentence is assembled by
application code from estimate fields, decision fields and graph fields. No learner
answer, evidence quote or grader reason text is read or returned here.
"""
from . import learner_model
from .learner_model import DISCLAIMER, MIN_EFFECTIVE, MODEL_VERSION
from .selector import OVERALL, SELECTOR_VERSION, candidates

MAX_ROWS = 20
CODES = ("notation_not_concept", "concept_not_notation", "both_gap", "cannot_separate", "communication_only", "none")
TEXT = {
    "proof": {
        "notation_not_concept": "Reasoning shown; a required written step is missing.",
        "concept_not_notation": "The written form is in place; the gap is in the reasoning itself.",
        "both_gap": "Both the reasoning and the written form have a gap; the reasoning comes first.",
        "cannot_separate": "This answer cannot show whether the difficulty is the reasoning or the way it is written.",
        "communication_only": "The reasoning and notation hold; the explanation is hard to follow.",
        "none": "No gap was observed in this answer.",
    },
    "code": {
        "notation_not_concept": "Plan is sound; the difficulty is Python syntax.",
        "concept_not_notation": "The Python is well formed; the gap is in the plan.",
        "both_gap": "Both the plan and the Python syntax have a gap; the plan comes first.",
        "cannot_separate": "This answer cannot show whether the difficulty is the plan or the Python syntax.",
        "communication_only": "The plan and syntax hold; the naming or explanation is hard to follow.",
        "none": "No gap was observed in this answer.",
    },
    "general": {
        "notation_not_concept": "The idea is shown; the difficulty is the notation or written form.",
        "concept_not_notation": "The written form is in place; the gap is in the idea or method.",
        "both_gap": "Both the idea and the written form have a gap; the idea comes first.",
        "cannot_separate": "This answer cannot show whether the difficulty is the idea or the way it is written.",
        "communication_only": "The idea and notation hold; the explanation is hard to follow.",
        "none": "No gap was observed in this answer.",
    },
}
CONDITIONS = {
    "independent_unfamiliar": "independent attempt on a new task",
    "independent_repeat": "attempt on a repeated task or one not verified as new",
    "assisted": "attempt with help",
    "guided": "guided attempt",
    "homework": "homework attempt",
}
OUTCOMES = {"success": "Success", "gap": "Gap", "unknown": "Not graded with confidence"}


def _outcome(value):
    """A channel value may be an outcome, a grader result or a channel estimate."""
    if isinstance(value, dict):
        value = value.get("last_outcome") or value.get("outcome") or value.get("result")
    return {"ok": "success", "success": "success", "gap": "gap"}.get(value, "unknown")


def diagnose(channels, domain):
    """One finding that separates understanding from written form, or says that it cannot."""
    seen = {dim: _outcome(value) for dim, value in (channels or {}).items()}
    gaps = {dim for dim, value in seen.items() if value == "gap"}
    concept, procedure, notation = seen.get("conceptual"), seen.get("procedural"), seen.get("notation")
    if "gap" in (concept, procedure):
        code = "both_gap" if notation == "gap" else "concept_not_notation"
    elif concept != "success" or procedure == "unknown":
        # Without a verdict on the idea, a gap elsewhere cannot be attributed to form alone.
        code = "cannot_separate" if gaps or "unknown" in seen.values() else "none"
    elif notation == "gap":
        code = "notation_not_concept"
    elif "communication" in gaps:
        code = "communication_only"
    else:
        code = "none"
    text = TEXT.get(domain, TEXT["general"])[code]
    if code == "concept_not_notation" and notation != "success":
        text = text.split("; ")[1]
        text = text[0].upper() + text[1:-1] + "; the written form was not separately assessed."
    return [{"code": code, "text": text}]


def _pct(value):
    return f"{round(100 * value)}%"


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def range_text(est):
    """A range and an evidence phrase. Never a bare percentage, and no point value on thin evidence."""
    n = (est or {}).get("n_effective") or 0
    if not est or est.get("lo") is None or est.get("hi") is None:
        return "not enough evidence yet (no independent observation)"
    span = f"{_pct(est['lo'])} to {_pct(est['hi'])}"
    if n < MIN_EFFECTIVE:
        return f"not enough evidence yet ({_plural(n, 'independent observation')}; plausible range {span})"
    return f"plausible range {span} from {_plural(n, 'independent observation')}"


def _row(item):
    what = f"{OUTCOMES.get(item.get('outcome'), 'Recorded')}, {CONDITIONS.get(item.get('condition'), item.get('condition') or 'attempt')}"
    return {"when": item.get("created"), "what": what, "why": item.get("reason") or ""}


def _uncertain(node, est):
    node, out = node or {}, []
    n = (est or {}).get("n_effective") or 0
    if n == 0:
        out.append("No independent observation yet, so the range is the starting assumption, not a measurement.")
    elif n < MIN_EFFECTIVE:
        out.append(f"Thin evidence: {_plural(n, 'independent observation')}; one more result could move the range a lot.")
    if est:
        tallies, graders = est.get("tallies") or {}, est.get("graders") or {}
        if tallies.get("unknown"):
            out.append(f"{_plural(tallies['unknown'], 'answer')} could not be graded with confidence and did not count either way.")
        if est.get("stability") == "inconsistent":
            out.append(f"Recent results switch between success and gap ({_plural(est.get('reversals') or 0, 'reversal')}).")
        if est.get("retention") == "untested" and n:
            out.append("Retention is untested: no check has followed an earlier counted success by at least a day.")
        elif est.get("retention") == "gap_observed":
            out.append("The latest delayed check showed a gap, so earlier successes may not have lasted.")
        ai, graded = (graders.get("ai_single") or 0) + (graders.get("ai_double") or 0), sum(v or 0 for v in graders.values())
        if ai:
            out.append(f"{ai} of {_plural(graded, 'graded observation')} relied on AI grading"
                       + (f", {graders['ai_single']} with a single review" if graders.get("ai_single") else "")
                       + "; an AI grade can be wrong.")
        if est.get("staleness_days") is None and n:
            out.append("The date of the last verified result is unknown.")
    if node.get("status") in ("uncertain", "unsupported"):
        out.append(f"This skill is marked {node['status']} in the course map built from the materials.")
    elif str(node.get("confidence") or "reviewed").startswith("machine"):
        out.append("This skill was extracted from the course materials by machine and has not been reviewed.")
    return out


def skill_card(node, est, ready):
    """One skill's entry in the explanation payload. est may be None for an unobserved skill."""
    node, est = node or {}, est or None
    lines = (est or {}).get("explain") or []
    ready = ready or {"state": "unassessed", "met": [], "unmet": ["no independent observation yet"]}
    return {
        "skill_id": node.get("id") or (est or {}).get("skill_id"),
        "label": node.get("label") or node.get("id") or (est or {}).get("skill_id"),
        "range_text": range_text(est),
        "evidence": (est or {}).get("evidence", "none"),
        "n_effective": (est or {}).get("n_effective") or 0,
        "stability": (est or {}).get("stability", "insufficient"),
        "retention": (est or {}).get("retention", "untested"),
        "counted": [_row(item) for item in lines if item.get("weight")][-MAX_ROWS:],
        "not_counted": [_row(item) for item in lines if not item.get("weight")][-MAX_ROWS:],
        "uncertain": _uncertain(node, est),
        "readiness": {"state": ready.get("state"), "met": list(ready.get("met") or []), "unmet": list(ready.get("unmet") or [])},
        "external_gate": None,
    }


def why_question(decision, g):
    """Why this question: the rule that fired, the numbers it read and what it passed over."""
    decision, nodes = decision or {}, (g or {}).get("nodes") or {}
    label = lambda sid: (nodes.get(sid) or {}).get("label") or sid
    return {
        "skill_id": decision.get("skill_id"),
        "label": label(decision.get("skill_id")),
        "kind": decision.get("kind", "none"),
        "rule": decision.get("rule", "none"),
        "reason": decision.get("reason", "No selection has been made yet."),
        "inputs": dict(decision.get("inputs") or {}),
        "detail": dict(decision.get("detail") or {}),
        "alternatives": [dict(alt, label=label(alt.get("skill_id"))) for alt in decision.get("alternatives") or []],
    }


def _gate(gate):
    if not gate:
        return None
    status = gate.get("status")
    note = f"The course's own goal loop reports '{status}'. It is a separate rule and is shown beside the estimate, not merged into it."
    if gate.get("blocked"):
        note += " It currently blocks this skill from selection."
    return {"source": gate.get("source", "goal_loop"), "status": status, "note": note}


def _materials(g):
    issues = [i for i in g.get("issues") or [] if i.get("status", "open") == "open"]
    out = []
    if issues:
        kinds = sorted({i.get("kind") or "issue" for i in issues})
        out.append(f"The course map has {_plural(len(issues), 'open issue')} ({', '.join(kinds)}), so some skills or links may be wrong or missing.")
    if any(e.get("status") == "unsupported" for e in g.get("edges") or []):
        out.append("At least one prerequisite link has no supporting source page and is not used for selection.")
    if not candidates(g):
        out.append("No skills have been built for this course yet; the materials may be incomplete.")
    return out


def course_explanation(g, estimates, decision, *, sealed=False, gates=None, baseline=None, readiness=None, domain=None):
    """The 3.5 payload. gates, baseline (predict_eval.report) and readiness ({skill_id: readiness}) are
    supplied by the caller; readiness defaults to learner_model.readiness over the given estimates."""
    if sealed:
        return {"sealed": True}
    g, estimates, gates = g or {}, estimates or {}, gates or {}
    domain = domain or g.get("domain") or "general"
    assumptions, version = [], MODEL_VERSION
    for est in estimates.values():
        version = est.get("model_version") or version
        assumptions += [a for a in est.get("assumptions") or [] if a not in assumptions]
    assumptions = assumptions or list(learner_model.ASSUMPTIONS)
    skills = []
    for node in candidates(g):
        sid = node["id"]
        est = estimates.get((sid, OVERALL))
        channels = {dim: e for (s, dim), e in estimates.items() if s == sid and dim != OVERALL}
        ready = (readiness or {}).get(sid)
        if ready is None and est:
            ready = learner_model.readiness(est, channels)
        card = skill_card(node, est, ready)
        card["external_gate"] = _gate(gates.get(sid))
        if channels:
            card["diagnosis"] = diagnose(channels, domain)
        skills.append(card)
    return {
        "sealed": False, "calibrated": False, "disclaimer": DISCLAIMER,
        "model_version": version, "selector_version": (decision or {}).get("selector_version") or SELECTOR_VERSION,
        "why_this_question": why_question(decision, g),
        "skills": skills,
        "uncertain": _materials(g),
        "baseline": dict(baseline) if baseline else {"n": 0, "insufficient_data": True, "scores": None,
                                                     "note": "No prediction evaluation was supplied. " + DISCLAIMER + "."},
        "assumptions": assumptions,
    }

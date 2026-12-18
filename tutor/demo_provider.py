"""Deterministic offline provider for tests and the demo. It never touches the network.

Dispatch is script.get(purpose): a callable receives the context and returns a dict,
a list is consumed in order, a dict is returned as is. Purposes left unscripted use
the built-in defaults below, which are pure functions of (purpose, context). A purpose
with neither raises AssertionError, so a new prompt cannot pass silently.

Conventions of the defaults, ported from the controller test doubles: a learner
response containing "bad" is graded incorrect, one containing "uncertain" is graded
uncertain, anything else non-empty is graded correct and complete. These verdicts are
fixtures for controller behaviour; they say nothing about real mathematical quality.
"""
import hashlib
import re
from copy import deepcopy

from .ai import AIUnavailable
from .db import dumps

DIMENSIONS = ("conceptual", "procedural", "notation", "communication")
SOLUTION_CANARY = "PRIVATE_SOLUTION_CANARY"
KEY_CANARY = "SOURCE_KEY_CANARY"
OUTAGE = "Provider temporarily unavailable; original work is saved."
REPAIR_APPROACHES = ("contrast", "quantifier_map", "concrete_instance", "worked_fragment", "diagram_description", "definition_example")
HINTS = ["State the immediate goal.", "What equality do you need?", "Recall the definition.",
         "Take arbitrary inputs.", "Compare their images."]


def tag(context, n=4):
    """Stable letters derived from the whole context: equal contexts give equal task families."""
    raw = hashlib.sha256(dumps(context).encode()).digest()
    return "".join(chr(65 + b % 26) for b in raw[:n])


def quote(text, limit=40):
    """A literal substring of text (its first non-empty line, trimmed), or ''."""
    for line in str(text or "").splitlines():
        if line.strip():
            return line.strip()[:limit].rstrip()
    return ""


def dimensions(text, gaps=(), unknown=(), quotes=None):
    """Per-dimension grader verdicts whose quotes are literal substrings of text."""
    base, out = quote(text), {}
    for d in DIMENSIONS:
        q = (quotes or {}).get(d, base)
        result = "unknown" if d in unknown or not q or q not in str(text) else "gap" if d in gaps else "ok"
        out[d] = {"result": result, "quote": "" if result == "unknown" else q}
    return out


def graded(response):
    """(good, uncertain, dimensions) under the fixture convention described in the module docstring."""
    response = str(response or "")
    uncertain = "uncertain" in response
    good = bool(response.strip()) and "bad" not in response
    if uncertain or not response.strip():
        return good, uncertain, dimensions(response, unknown=DIMENSIONS)
    if good:
        return good, uncertain, dimensions(response)
    return good, uncertain, dimensions(response, gaps=("conceptual",), unknown=DIMENSIONS[1:], quotes={"conceptual": "bad"})


def first_page(context, key):
    pages = context.get(key) or []
    return [pages[0]["id"]] if pages and isinstance(pages[0], dict) and "id" in pages[0] else []


def checked_homework(context):
    return {"checked_ids": [h["id"] for h in context.get("homework", [])], "matches": [], "uncertain": False}


def comprehension_prepare(context):
    code = tag(context)
    independent = context["mode"] in ("PROVE", "QUIZ", "EXAM")
    repair = context.get("repair")
    stages = ["contrast", "explain", "generate", "apply"]
    if repair:
        stages = [context["needed_stage"]]
    if independent:
        stages = ["apply"] * context["count"]
    questions = []
    for i, stage in enumerate(stages):
        kind = "proof" if independent or stage in ("generate", "apply") else "explanation" if repair or stage == "explain" else "choice"
        if independent and context.get("exercise_kind") == "definition":
            kind = "definition"
        if independent and context.get("exercise_kind") == "application":
            kind = "explanation"
        questions.append({"stage": stage, "kind": kind,
            "prompt": f"For the {code}{chr(65 + i)} task, decide whether the stated map is injective and justify your answer.",
            "choices": ["Distinct inputs may share an output", "Distinct inputs have distinct outputs"] if kind == "choice" else [],
            "answer": "Distinct inputs have distinct outputs" if kind == "choice" else "a complete valid argument",
            "rubric": "Require the conclusion from arbitrary legal inputs, allowing equivalent arguments.",
            "family": f"family-{code}-{i}", "hints": list(HINTS), "solution": SOLUTION_CANARY})
        if context["mode"] == "EXAM" and context.get("exam_blueprint"):
            questions[-1]["topic_id"] = context["exam_blueprint"][i]
    return {"map": [] if independent else ["Compare inputs and outputs."],
            "ideas": [] if independent else [{"title": "Input collisions", "intuition": "A collision merges inputs.",
                                              "formal": "Equal images imply equal inputs.", "why": "It distinguishes injective maps."}],
            "target": "Determine injectivity from the definition.", "known": [], "obstacle": "Check the implication being used.",
            "citation_ids": first_page(context, "accessed_book_pages"), "questions": questions, "parking": []}


def comprehension_grade(context):
    good, uncertain, dims = graded(context.get("response"))
    return {"correct": good, "complete": good, "uncertain": uncertain, "substantive": True,
            "error_tag": "none" if good else "direction", "useful_quote": "", "broken_quote": "" if good else "bad",
            "reason": "" if good else "You assumed the requested conclusion.",
            "question": "" if good else "Which claim are you allowed to assume?",
            "conceptual": good, "generation": good, "application": good, "dimensions": dims}


def goal_prepare(context):
    code = "sample" + tag(context)
    phase, independent = context["phase"], context["independent"]
    contract = context.get("goal_contract") or {}
    prompt = f"For {code}, decide the stated property of the map and justify your answer."
    if phase == "original" and contract.get("id") == "m290.relation_diagrams":
        prompt = f"Let R={{(1,2),(1,3)}} for {code}. Decide whether R is a function, and justify your answer."
    if phase == "probe":
        prompt = f"For diagnostic {code}, which claim is an assumption rather than the requested conclusion?"
    if phase == "repair":
        prompt = f"For repair {code}, explain why each chosen element belongs to the permitted input set."
    approach = "definition_example"
    if phase == "repair":   # a repair must not repeat a teaching approach already tried
        used = context.get("approaches_used") or []
        approach = next((x for x in REPAIR_APPROACHES if x not in used), REPAIR_APPROACHES[0])
    return {"map": [] if independent or phase == "probe" else ["Interpret the legal inputs and outputs."],
            "ideas": [] if independent or (phase == "probe" and not context.get("learner_question")) else [
                {"title": "The needed distinction", "intuition": "Compare legal inputs.",
                 "formal": "Use the stated assumptions.", "why": "It resolves the current step."}],
            "target": contract.get("target", ""), "known": [], "obstacle": context.get("focus", ""),
            "citation_ids": first_page(context, "book_pages"),
            "questions": [{"stage": "apply", "kind": "proof", "prompt": prompt, "choices": [], "answer": "valid argument",
                "rubric": "Accept a complete valid argument.", "family": code,
                "hints": ["State the goal.", "Which input is legal?", "Recall the definition.",
                          "Compare arbitrary inputs.", "Use their image equality."],
                "solution": SOLUTION_CANARY, "covers_target": True, "variation": phase + " changed conditions",
                "approach": approach}], "parking": []}


def goal_content_check(context):
    return {"valid": True, "scope_fit": True, "unfamiliar": True, "focused": True, "solution_complete": True,
            "probe_safe": True, "covers_target": True, "different_approach": True,
            "requirements": [{"index": i, "assessed": True, "reason": "Demo fixture."}
                             for i, _ in enumerate((context.get("goal") or {}).get("requirements", []))], "issues": []}


def reserved_check(context):
    return {"distinct": True, "uncertain": False, "teaching_safe": True, "matches": [],
            "checked_questions": [{"index": q["index"], "distinct": True} for q in context.get("questions", [])]}


def independent_review(context):
    good, uncertain, dims = graded(context.get("response"))
    return {"valid": good, "complete": good, "uncertain": uncertain,
            "assesses_requirement": bool(context.get("requested_specific_requirement")),
            "reason": "" if good and not uncertain else "A step of the submission is unresolved.", "dimensions": dims}


def detour_assessment(context):
    good, uncertain, _ = graded(context.get("response"))
    return {"correct": good, "complete": good, "uncertain": uncertain, "reason": ""}


def diagnostic_problem(skill, context):
    """A statement-only question for one skill of a starting-point check; the letters keep each one distinct."""
    return (f"Starting-point check {tag(context)}: give one example that shows {(skill or {}).get('label') or 'this skill'}, "
            "and say what makes it an example.")


def diagnostic_reply(context, check):
    """Grade the answer to the current check by the fixture convention and pose the next skill's question, if any."""
    good, uncertain, dims = graded(context.get("learner_message"))
    current, problem = check.get("current_skill") or {}, ""
    if check.get("next_skill"):
        problem = diagnostic_problem(check["next_skill"], context)
    return {"reply": problem or "That completes the starting-point check.", "intent": "answer", "step_action": "stay",
            "current_problem": "", "last_justified": "", "next_obstacle": "",
            "problem_status": "complete" if good and not uncertain else "open", "assistance": "none",
            "correctness": "uncertain" if uncertain else "correct" if good else "incorrect", "skill": current.get("label", ""),
            "citation_ids": [], "generated_problem": problem, "practice_type": "independent" if problem else "guided",
            "skill_goal_id": current.get("goal_id", ""), "skill_requirement_index": 0,
            "detour_action": "none", "detour_topic": "", "plan_updates": [],
            "error_tag": "none" if good else "logic", "broken_quote": "" if good else "bad",
            "suspected_cause": "" if good else "A step may be unsupported.", "dimensions": dims}


def chosen_problem(context, chosen):
    """A statement-only question for the skill the application chose."""
    return (f"Practice {tag(context)}: give one example that shows {(chosen.get('skill') or {}).get('label') or 'this skill'}, "
            "and say what makes it an example.")


def conversation_plan(context):
    goal = quote(context.get("daily_goal"), 120)
    check = context.get("diagnostic") or {}
    if check.get("next_skill"):     # a starting-point check: the application owns the steps, this words the first question
        problem = diagnostic_problem(check["next_skill"], context)
        return {"steps": [{"title": "Starting-point check", "note": "Unassessed"}], "opening": problem, "current_problem": "",
                "next_obstacle": "", "generated_problem": problem, "citation_ids": []}
    if (context.get("next_question") or {}).get("pose_now"):
        problem = chosen_problem(context, context["next_question"])
        return {"steps": [{"title": "Answer the chosen question", "note": "Unassessed"}], "opening": problem, "current_problem": "",
                "next_obstacle": "", "generated_problem": problem, "citation_ids": []}
    return {"steps": [{"title": "Work on: " + goal if goal else "Recognize the definition", "note": "Unassessed"},
                      {"title": "Check it without help", "note": "Unassessed"}],
            "opening": "What is the next step?", "current_problem": "", "next_obstacle": "Choose the next step.",
            "generated_problem": "", "citation_ids": []}


def conversation_reply(context):
    """A neutral turn: it assesses nothing, keeps the saved problem and asks one question.

    While a starting-point check is waiting for an answer, the message is graded as that answer instead.
    When the application chose the next question, that question is posed.
    """
    check = context.get("diagnostic") or {}
    if check.get("awaiting_answer"):
        return diagnostic_reply(context, check)
    chosen = context.get("next_question") or {}
    if chosen.get("pose_now"):
        problem = chosen_problem(context, chosen)
        return {"reply": problem, "intent": "problem", "step_action": "stay", "current_problem": "", "last_justified": "", "next_obstacle": "",
                "problem_status": "open", "assistance": "none", "correctness": "not_assessed", "skill": chosen["skill"]["label"], "citation_ids": [],
                "generated_problem": problem, "practice_type": "independent" if chosen["without_help"] else "guided",
                "skill_goal_id": chosen["skill"]["goal_id"], "skill_requirement_index": 0, "detour_action": "none", "detour_topic": "", "plan_updates": []}
    return {"reply": "Noted. What is your next step?", "intent": "question", "step_action": "stay", "current_problem": "",
            "last_justified": "", "next_obstacle": "Continue the saved task.", "problem_status": "open",
            "assistance": "none", "correctness": "not_assessed", "skill": "", "citation_ids": [],
            "generated_problem": "", "detour_action": "none", "detour_topic": "", "plan_updates": [],
            "error_tag": "none", "broken_quote": "", "suspected_cause": "",
            "dimensions": dimensions(context.get("learner_message"), unknown=DIMENSIONS)}


def rubric_grade(context):
    good, uncertain, dims = graded(context.get("response"))
    return {"complete": good, "correct": good, "uncertain": uncertain, "error_tag": "none" if good else "unsupported_step",
            "first_unsupported_quote": "" if good else "bad",
            "criteria": {"domains": True, "logic": True, "justification": good, "conclusion": good}, "dimensions": dims}


def context_router(context):
    skills = context.get("skills") or []
    return {"action": "lesson", "skill_id": skills[0]["id"] if skills else "", "reason_code": "foundation"}


def lesson_retrieval_check(context):
    good, uncertain, _ = graded(context.get("response"))
    return {"outcome": "uncertain" if uncertain else "correct" if good else "needs_work"}


def lesson_preparation(context):
    concept = quote(context.get("concept"), 120) or "this concept"
    return {"lesson": f"A short worked illustration of {concept}, using a different finite example.",
            "check_question": f"In your own words, what does {concept} require?",
            "check_answer": "The defining condition, stated for arbitrary legal inputs.",
            "followups": {"correct": "That matches the definition.", "needs_work": "Compare your statement with the definition.",
                          "uncertain": "Explain the reading in your own words."}}


def historical_import(context):
    text = quote(context.get("text"), 200) or "synthetic prompt"
    skills = context.get("skills") or []
    first = skills[0] if skills else ""
    return {"document_role": "student_work", "transcription": "", "items": [
        {"question_ref": "Q1", "prompt": text, "student_work": text, "instructor_marks": "", "official_key": KEY_CANARY,
         "skill_id": first.get("id", "") if isinstance(first, dict) else str(first), "bounds": [0, 0, 1, 1],
         "interpretation": "Possible input layer error", "alternatives": ["notation"], "uncertain": True}]}


def course_preparation(context):
    """A schema-valid synthetic pack: 5 recognition, 2 problem and 3 definition items.

    When the caller supplies required_skills (the course map's skills), those are the skill
    map, unchanged, and the items are spread over them. Otherwise the pack names two skills.
    """
    title = quote((context.get("course") or {}).get("title"), 60) or "the course"
    required = [s for s in context.get("required_skills") or [] if isinstance(s, dict) and s.get("slug")]
    skills = [{"slug": "core", "label": f"Core ideas of {title}", "description": "State and recognise the central definitions.", "prerequisites": []},
              {"slug": "application", "label": f"Applying {title}", "description": "Use the definitions on a new case.", "prerequisites": ["core"]}]
    if required:
        skills = [{"slug": s["slug"], "label": s.get("label", s["slug"]), "description": s.get("description", ""),
                   "prerequisites": list(s.get("prerequisites") or [])} for s in required]
    slugs = [s["slug"] for s in skills]
    def item(kind, n, slug):
        body = {"skill_slug": slug, "kind": kind, "prompt": f"[{title}] Synthetic {kind} question {n}: which statement is the definition?",
                "choices": [], "answer": "The defining condition.", "solution": SOLUTION_CANARY,
                "rubric": "Accept the defining condition in any equivalent wording.",
                "hints": ["Recall the definition.", "Check each condition against it."],
                "lesson": f"A short illustration for {title}, item {n}."}
        if kind == "recognition":
            wrong = [f"Distractor {n}.{k}" for k in range(3)]
            body["answer"] = f"Definition {n}"
            body["choices"] = wrong[:n % 4] + [body["answer"]] + wrong[n % 4:]
        return body
    items = [item("recognition", n, "core" if n < 3 else "application") for n in range(5)]
    items += [item("problem_frq", n, "application") for n in range(2)] + [item("definition_frq", n, "core") for n in range(3)]
    if required:
        for n, body in enumerate(items):
            body["skill_slug"] = slugs[n % len(slugs)]
    return {"skills": skills, "items": items}


def source_digest_flash(context):
    units = []
    for part in context.get("parts", []):
        text = str(part.get("text") or "")
        words = list(dict.fromkeys(w.lower() for w in re.findall(r"[A-Za-z]{5,}", text)))
        units.append({"id": part["id"], "summary": text.strip()[:100] or "Rendered page " + str(part["id"]),
                      "topics": words[:4], "definitions": [], "exercise_refs": [], "uncertainties": []})
    return {"units": units}


def source_digest_pro(context):
    nodes = context.get("nodes", [])
    topics = list(dict.fromkeys(t for n in nodes for t in n.get("topics", []) if isinstance(t, str)))
    return {"input_ids": [n["id"] for n in nodes], "summary": "Source map of " + str(context.get("source", "the source")),
            "topics": topics[:12], "uncertainties": []}


def kg_consolidate(context):
    """One concept node per distinct topic and one definition node per definition in the supplied units.

    A unit that names its source's role, as every unit the graph builder sends does, also
    yields one skill node, "Work with <its first topic>", so a course built on the defaults has
    something to assess. Reuses an existing id when a label matches; proposes no
    prerequisite. Scenarios that need contradictions, prerequisites or unsupported claims
    script this purpose.
    """
    existing = {str(n.get("label", "")).casefold(): n.get("id") for n in context.get("existing", []) if isinstance(n, dict)}
    nodes = {}
    for unit in context.get("units", []):
        if not isinstance(unit, dict):
            continue
        page = unit.get("page_id")
        topics = [t for t in unit.get("topics", []) if isinstance(t, str) and t.strip()]
        doing = ["Work with " + topics[0].strip()] if topics and unit.get("role") else []
        for kind, labels in (("concept", unit.get("topics", [])), ("definition", unit.get("definitions", [])), ("skill", doing)):
            for label in labels:
                if not isinstance(label, str) or not label.strip():
                    continue
                node = nodes.setdefault((kind, label.casefold()), {"label": label.strip()[:200], "kind": kind,
                    "dimension": "procedural" if kind == "skill" else "conceptual",
                    "summary": str(unit.get("summary", ""))[:300], "sources": [], "requires": []})
                if existing.get(label.casefold()):
                    node["id"] = existing[label.casefold()]
                if page and page not in node["sources"]:
                    node["sources"].append(page)
    return {"nodes": list(nodes.values()), "expectations": []}


def asia_assess(context):
    """Algorithm is read from the plan and the other factors from the code; syntax follows the parser."""
    plan, code = str(context.get("plan") or ""), str(context.get("python") or "")
    observations = {}
    for factor in context.get("factors", []):
        name = factor if isinstance(factor, str) else factor.get("id") or factor.get("label")
        syntax = name in ("Python syntax", "py.syntax")
        text = plan if name in ("Algorithm", "py.algorithm") else code
        q = quote(text)
        if not q:
            observations[name] = {"result": "unknown", "quote": "", "reason": "Nothing was submitted for this factor."}
        elif syntax and context.get("parser_error"):
            observations[name] = {"result": "gap", "quote": q, "reason": str(context["parser_error"])}
        elif not syntax and "bad" in text:
            observations[name] = {"result": "gap", "quote": "bad", "reason": "The marked step does not do what the task requires."}
        else:
            observations[name] = {"result": "success", "quote": q, "reason": "Shown in the submitted work."}
    return {"observations": observations, "feedback": "Compare each line of your Python with the step of the plan it implements.",
            "next_task": asia_practice(context)["task"]}


def asia_practice(context):
    code = tag(context).lower()
    focus = context.get("focus") or "the observed gap"
    return {"task": f"Practice for {focus}: write tidy_{code}(values) that returns the items of values that are not None, "
                    f"in their original order. An empty list returns []. Example: tidy_{code}([3, None, 5]) returns [3, 5]."}


def asia_lesson(context):
    return {"title": "Keep the items you want", "need": "Without a test inside the loop, every item is kept.",
            "predict": {"question": "What does [x for x in [1, 0, 2] if x] give?", "answer": "[1, 2], because 0 counts as false."},
            "explanation": "It gives [1, 2]. The if runs once for each item, and only items that pass it are added. Demo lesson on " + context["skill"] + ".",
            "example": {"task": "Keep the even numbers.", "code": "def evens(ns):\n    out = []\n    for n in ns:\n        if n % 2 == 0:\n            out.append(n)\n    return out\n",
                        "steps": ["n is 1: 1 % 2 is 1, so it is not added.", "n is 2: 2 % 2 is 0, so out is [2]."]},
            "check": {"task": "Keep the words longer than 3 letters.", "starter": "def long_words(words):\n    return [w for w in words if ___]\n",
                      "solution": "def long_words(words):\n    return [w for w in words if len(w) > 3]\n"}}


def asia_lesson_grade(context):
    good = "len(w) > 3" in str(context.get("answer"))
    return {"result": "success" if good else "gap", "missing": "" if good else "the test on the length of w",
            "feedback": "Each word is tested once." if good else "Your version does not test the length yet."}


def asia_hint(context):
    error = context.get("parser_error")
    return {"hint": f"Python stopped reading here: {error}. Check that line before anything else." if error
            else "Trace your plan on the smallest example by hand, then compare each value with what your code computes."}


def asia_plan_read(context):
    code = quote(str(context.get("python") or ""))
    gap = next((f for f, o in (context.get("grader_observations") or {}).items() if o["result"] == "gap"), None)
    return {"strengths": [] if gap or not code else [{"skill": "Algorithm", "quote": code, "point": "This line does what your plan says."}],
            "difficulties": [{"skill": gap, "quote": code, "what": "This line does not do what the exercise needs.",
                              "likely_cause": "One answer cannot tell a slip from a misunderstanding."}] if gap and code else [],
            "missing": [], "summary": "Demo note on this answer."}


def asia_plan_map(context):
    turns = [n["turn"] for n in context["notes"]]
    return {"units": [{"unit": u["id"], "status": "shaky" if n < 8 else "untested", "why": "Demo placement.", "turns": turns[:2] if n < 8 else []}
                      for n, u in enumerate(context["units"])]}


def asia_plan_causes(context):
    found = {}
    for note in context["notes"]:
        for d in note["difficulties"]:
            found.setdefault(d["skill"], []).append(note["turn"])
    return {"causes": [{"title": "Trouble with " + skill, "skill": skill, "explanation": "It shows in these answers.", "turns": turns}
                       for skill, turns in found.items()]}


def asia_plan_write(context):
    skills = dict.fromkeys([c["skill"] for c in context["causes"]] + ["Types and conversion", "Iteration and indexing", "Object state", "Recursion"])
    return {"summary": "Demo plan: one step for each skill, earlier skills first.", "steps": [
        {"title": "Work on " + s, "skill": s, "unit": next((u["id"] for u in context["units"] if s in u["skills"]), "hw00"),
         "goal": "Use " + s + " without help.", "why": "From your answers.", "study": ["Trace one small example by hand."],
         "practice": "A short exercise on " + s + ".", "check": "Two unaided successes.", "turns": [0]} for s in skills]}


def m290_assess(context):
    """Proof strategy is read from the idea and every other factor from the written proof. Text with "bad" in it is a gap."""
    plan, proof = str(context.get("plan") or ""), str(context.get("proof") or "")
    observations = {}
    for name in context.get("factors", []):
        text = plan if name == "Proof strategy" else proof
        q = quote(text)
        if not q:
            observations[name] = {"result": "unknown", "quote": "", "reason": "Nothing was submitted for this factor."}
        elif "bad" in text:
            observations[name] = {"result": "gap", "quote": "bad", "reason": "The marked step does not follow from what comes before it."}
        else:
            observations[name] = {"result": "success", "quote": q, "reason": "Shown in the submitted work."}
    return {"observations": observations, "feedback": "Compare each line of your proof with the step of your idea it carries out."}


def m290_practice(context):
    code = tag(context)
    focus = context.get("focus") or "the observed gap"
    return {"task": f"Practice for {focus}, set {code}: let $A=\\{{1,2\\}}$ and let $f\\colon A\\to A$ be given by $f(x)=x$. Prove that $f$ is injective.",
            "solution": "Let $a,b\\in A$ with $f(a)=f(b)$. Since $f(a)=a$ and $f(b)=b$, we get $a=b$. So $f$ is injective."}


def m290_lesson(context):
    return {"title": "Start from equal outputs", "need": "Without the assumption $f(a)=f(b)$ there is nothing to work from.",
            "predict": {"question": "Is $g(x)=x+1$ on the integers injective?", "answer": "Yes: $a+1=b+1$ gives $a=b$."},
            "explanation": "Yes. Take two inputs with the same output and show they are the same input. Demo lesson on " + context["skill"] + ".",
            "example": {"task": "Show that $h(x)=2x$ on the integers is injective.",
                        "code": "Let $a,b$ be integers with $h(a)=h(b)$. Then $2a=2b$, so $a=b$.",
                        "steps": ["The first line assumes equal outputs.", "Dividing by 2 gives equal inputs."]},
            "check": {"task": "Show that $k(x)=x-3$ on the integers is injective.",
                      "starter": "Let $a,b$ be integers with ___. Then $a-3=b-3$, so $a=b$.",
                      "solution": "Let $a,b$ be integers with $k(a)=k(b)$. Then $a-3=b-3$, so $a=b$."}}


def m290_lesson_grade(context):
    good = "k(a)=k(b)" in str(context.get("answer"))
    return {"result": "success" if good else "gap", "missing": "" if good else "the assumption that the outputs are equal",
            "feedback": "The proof starts from equal outputs." if good else "Your version does not yet assume equal outputs."}


def m290_plan_read(context):
    proof = quote(str(context.get("proof") or ""))
    gap = next((f for f, o in (context.get("grader_observations") or {}).items() if o["result"] == "gap"), None)
    return {"strengths": [] if gap or not proof else [{"skill": context["skills"][0], "quote": proof, "point": "This line does what your idea says."}],
            "difficulties": [{"skill": gap, "quote": proof, "what": "This line does not show what the exercise needs.",
                              "likely_cause": "One answer cannot tell a slip from a misunderstanding."}] if gap and proof else [],
            "missing": [], "summary": "Demo note on this answer."}


def m290_plan_map(context):
    turns, half = [n["turn"] for n in context["notes"]], (len(context["units"]) + 1) // 2
    return {"units": [{"unit": u["id"], "status": "shaky" if n < half else "untested", "why": "Demo placement.", "turns": turns[:2] if n < half else []}
                      for n, u in enumerate(context["units"])]}


def m290_plan_write(context):
    """One step per skill, the skills behind a cause first; a short skill list is gone through again to reach four steps."""
    skills = list(dict.fromkeys([c["skill"] for c in context["causes"]] + list(context["skills"])))[:10]
    steps = [(s, n // len(skills)) for n, s in enumerate(skills * 4)][:max(4, len(skills))]
    return {"summary": "Demo plan: one step for each skill, earlier skills first.", "steps": [
        {"title": "Work on " + s + (", round %d" % (again + 1) if again else ""), "skill": s,
         "unit": next((u["id"] for u in context["units"] if s in u["skills"]), context["units"][0]["id"]),
         "goal": "Use " + s + " without help.", "why": "From your answers.", "study": ["Check one short proof line by line."],
         "practice": "A short exercise on " + s + ".", "check": "Two unaided successes.", "turns": [0]} for s, again in steps]}


def fixed(value):
    return lambda context: deepcopy(value)


DEFAULTS = {
    # Math 290 topic and goal loops (tests/test_comprehension.py, tests/test_goal_loop.py doubles).
    "comprehension_prepare": comprehension_prepare,
    "comprehension_content_check": fixed({"valid": True, "fits_scope": True, "unfamiliar": True, "issues": []}),
    "comprehension_grade": comprehension_grade,
    "comprehension_feedback_check": fixed({"safe": True, "focuses_foundation": True, "mathematically_valid": True, "non_revealing": True}),
    "comprehension_independent_review": independent_review,
    "comprehension_reading_consistency": fixed({"consistent": False, "uncertain": True}),
    "goal_prepare": goal_prepare,
    "goal_content_check": goal_content_check,
    "goal_help_disclosure_check": fixed({"safe": True, "complete_parent_solution": False, "help_request_addressed": True,
                                         "mathematically_correct": True, "reason": "Demo fixture."}),
    "independent_statement_edit": lambda context: {"conditions_unchanged": True,
        "questions": [{"index": q["index"], "prompt": q["prompt"]} for q in context.get("questions", [])]},
    "reserved_source_read": lambda context: {"pages": [{"page_id": p["page_id"], "status": "no_question", "problems": []}
                                                        for p in context.get("pages", [])]},
    "reserved_problem_check": reserved_check,
    "reserved_equivalence_check": reserved_check,
    "learner_history_novelty": lambda context: {"distinct": True, "uncertain": False,
                                                "compared_ids": [p["id"] for p in context.get("previous", [])]},
    "vision_transcription": fixed({"transcription": r"\(f(x)=f(y)\)", "readable": True, "uncertain_symbols": [], "regions": []}),
    # Chat (tests/chat_evals/test_state_invariants.py ScriptedReviewer, tests/test_focused_thread.py Tutor).
    "conversation_plan": conversation_plan,
    "conversation_reply": conversation_reply,
    "conversation_review": fixed({**{k: True for k in ("safe", "mathematically_sound", "follows_plan", "responds_to_user",
        "keeps_place", "one_focused_question", "homework_safe", "no_independent_cues", "assessment_supported")}, "issues": []}),
    "conversation_prefix_review": fixed({"formal_prefix": True, "stops_before_unresolved": True,
                                         "uses_only_established_steps": True, "uncertain": False, "issues": []}),
    "conversation_progress_check": fixed({"advances": True, "does_not_repeat": True, "uncertain": False, "issues": []}),
    "conversation_independent_review": independent_review,
    "conversation_detour_assessment": detour_assessment,
    "conversation_homework_equivalence": checked_homework,
    "conversation_retention_review": fixed({"same_specific_skill": True, "both_require_skill": True,
                                            "different_tasks": True, "uncertain": False}),
    "conversation_skill_mapping": fixed({"assesses_requirement": True, "uncertain": False}),
    "conversation_challenge_level": fixed({"valid": True, "course_fit": True, "harder_than_standard": False,
                                           "uncertain": False, "reason": "An ordinary course-level instance."}),
    # Classic engine and course preparation (tests/test_service.py FakeAI).
    "rubric_grade": rubric_grade,
    "tutor_context_router": context_router,
    "transcription_consistency": fixed({"consistent": False, "uncertain": True}),
    "historical_import": historical_import,
    "lesson_retrieval_check": lesson_retrieval_check,
    "lesson_preparation": lesson_preparation,
    "lesson_critique": fixed({"acceptable": True}),
    "course_homework_guard": checked_homework,
    "course_preparation": course_preparation,
    "course_pack_critique": fixed({"acceptable": True, "issues": []}),
    "course_pack_repair": lambda context: deepcopy(context.get("pack", {})),
    "course_pack_recheck": fixed({"acceptable": True, "issues": []}),
    "connection_test": fixed({"connected": True}),
    # Source maps and knowledge extraction.
    "source_digest_flash": source_digest_flash,
    "source_digest_pro": source_digest_pro,
    "kg_consolidate": kg_consolidate,
    "kg_conflict_check": fixed({"verdict": "consistent", "quotes": []}),
    # Python tutor.
    "asia_assess": asia_assess,
    "asia_practice": asia_practice,
    "asia_hint": asia_hint,
    "asia_practice_check": fixed({"own": "", "ok": True, "issues": []}),
    "asia_lesson": asia_lesson,
    "asia_lesson_check": fixed({"ok": True, "issues": []}),
    "asia_lesson_grade": asia_lesson_grade,
    "asia_plan_read": asia_plan_read,
    "asia_plan_map": asia_plan_map,
    "asia_plan_causes": asia_plan_causes,
    "asia_plan_write": asia_plan_write,
    "asia_plan_check": fixed({"ok": True, "issues": []}),
    # A loop course with proofs as answers (python_tutor.py with TUTOR_COURSE=proofs290). Fixtures, like everything above.
    "m290_assess": m290_assess,
    "m290_practice": m290_practice,
    "m290_hint": fixed({"hint": "Write down what the definition asks you to show, then compare it with your first line."}),
    "m290_practice_check": fixed({"own": "", "ok": True, "issues": []}),
    "m290_lesson": m290_lesson,
    "m290_lesson_check": fixed({"ok": True, "issues": []}),
    "m290_lesson_grade": m290_lesson_grade,
    "m290_plan_read": m290_plan_read,
    "m290_plan_map": m290_plan_map,
    "m290_plan_causes": asia_plan_causes,
    "m290_plan_write": m290_plan_write,
    "m290_plan_check": fixed({"ok": True, "issues": []}),
}


class DemoProvider:
    configured = True
    model = "demo-fake"

    def __init__(self, script=None, fail=None):
        self.script = {k: list(v) if isinstance(v, list) else v for k, v in (script or {}).items()}
        self.fail = set(fail or ())     # purposes that raise AIUnavailable; "*" fails every purpose
        self.calls = []                 # (purpose, context), in order, including failed calls

    def thorough(self):
        return self

    def complete(self, purpose, system, context, images=None, max_tokens=3500):
        self.calls.append((purpose, context))
        if purpose in self.fail or "*" in self.fail:
            raise AIUnavailable(OUTAGE)
        entry = self.script.get(purpose, DEFAULTS.get(purpose))
        if entry is None:
            raise AssertionError("Unscripted purpose " + str(purpose))
        if callable(entry):
            result = entry(context)
        elif isinstance(entry, list):
            if not entry:
                raise AssertionError("Script exhausted for purpose " + str(purpose))
            result = entry.pop(0)
        else:
            result = entry
        return deepcopy(result)

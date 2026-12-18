"""Selector and explanation are pure functions of a graph, estimates and the last attempt.

Fixtures are plain dicts in the plan's section 3 shapes, so nothing here needs a database,
a clock or a provider.
"""
import copy
import json

import pytest

from tutor import explain, selector
from tutor.selector import SELECTOR_VERSION, choose, diagnostic_plan

NOW = 1_000_000.0
DAY = 86400
DISCLAIMER = "Provisional practice-planning estimate; not a prediction of exam performance"


def node(sid, position, dimension="conceptual", **extra):
    return dict(dict(id=sid, kind="skill", dimension=dimension, label=sid.split(".")[-1].title(), body={}, sources=[],
                     status="active", confidence="reviewed", origin="seed", position=position), **extra)


def graph(*nodes, requires=(), issues=(), course_id="demo"):
    """requires: (src, dst) pairs meaning src REQUIRES dst."""
    edges = [dict(course_id=course_id, src=src, dst=dst, kind="prerequisite", status="active", origin="seed", sources=[])
             for src, dst in requires]
    return dict(course_id=course_id, nodes={n["id"]: n for n in nodes}, edges=edges, issues=list(issues), build=None)


def est(sid, successes=0, gaps=0, *, dimension="overall", lo=None, hi=None, due=None, interval=None, last=None,
        stability=None, retention="untested", explain_rows=(), tallies=None, graders=None):
    n = successes + gaps
    mean = (1 + successes) / (2 + n)
    return dict(
        skill_id=sid, dimension=dimension, model_version="beta-1", calibrated=False, a=1.0 + successes, b=1.0 + gaps,
        mean=mean, lo=max(0.0, mean - 0.3) if lo is None else lo, hi=min(1.0, mean + 0.3) if hi is None else hi,
        n_effective=n, successes=successes, gaps=gaps,
        tallies=dict(dict.fromkeys(("assisted_success", "assisted_gap", "repeat_success", "repeat_gap", "unknown", "voided"), 0),
                     **(tallies or {})),
        families=n, days_observed=1 if n else 0,
        levels={level: dict(s=0, g=0) for level in ("entrance", "standard", "harder")},
        graders=dict(dict.fromkeys(("deterministic", "ai_single", "ai_double", "human"), 0), **(graders or {})),
        evidence="none" if n == 0 else "thin" if n < 3 else "moderate" if n < 6 else "established",
        stability=stability or ("insufficient" if n < 3 else "consistent"), reversals=0,
        last_outcome=last if last is not None else ("success" if successes and not gaps else "gap" if gaps else None),
        last_verified=NOW - DAY if n else None, staleness_days=1.0 if n else None,
        delayed=dict(a=1.0, b=1.0, mean=0.5, lo=0.025, hi=0.975, n=0), retention=retention,
        review=dict(due=due, interval_days=interval, reason=""), explain=list(explain_rows), assumptions=["assumption one"])


def table(*estimates):
    return {(e["skill_id"], e["dimension"]): e for e in estimates}


A, B, C = "c.alpha", "c.beta", "c.gamma"
READY = dict(successes=2, last="success")


def three(**kw):
    return graph(node(A, 0), node(B, 1), node(C, 2), **kw)


# --- the seven rules, each on a minimal fixture ----------------------------------------------

def test_rule_1_assisted_or_guided_success_gets_an_independent_check_on_the_same_skill():
    estimates = table(est(A, **READY), est(B, **READY), est(C, **READY))
    for condition in ("assisted", "guided"):
        d = choose(three(), estimates, NOW, last=dict(skill_id=B, condition=condition, outcome="success", channels={}, detail={}))
        assert (d["skill_id"], d["kind"], d["rule"]) == (B, "independent_check", "independent_check")
        assert d["detail"]["after_condition"] == condition and condition in d["reason"]
    for last in (dict(skill_id=B, condition="assisted", outcome="gap"),
                 dict(skill_id=B, condition="independent_unfamiliar", outcome="success"),
                 dict(skill_id=B, condition="homework", outcome="success")):
        assert choose(three(), estimates, NOW, last=last)["rule"] == "none"


def test_rule_2_conceptual_success_with_notation_gap_drills_the_notation_skill_with_the_construct_tag():
    g = graph(node("py.algorithm", 0), node("py.syntax", 1, "notation"), node("py.types", 2, "procedural"))
    estimates = table(est("py.algorithm", **READY), est("py.syntax", **READY), est("py.types", **READY))
    last = dict(skill_id="py.algorithm", condition="independent_unfamiliar", outcome="gap",
                channels=dict(conceptual="success", notation="gap"), detail=dict(syntax_tag="def_header", line=1))
    d = choose(g, estimates, NOW, last=last)
    assert (d["skill_id"], d["kind"], d["rule"]) == ("py.syntax", "notation_drill", "notation_drill")
    assert d["detail"] == dict(channel="notation", tag="def_header", from_skill="py.algorithm", line=1)
    assert "def_header" in d["reason"]
    for channels in (dict(conceptual="gap", notation="gap"), dict(conceptual="unknown", notation="gap"),
                     dict(conceptual="success", notation="success"), dict(notation="gap")):
        assert choose(g, estimates, NOW, last=dict(last, channels=channels))["rule"] == "none"


def test_rule_2_stays_on_the_same_skill_when_the_course_has_no_single_notation_skill():
    none_g = three()
    many_g = graph(node(A, 0), node(B, 1, "notation"), node(C, 2, "notation"))
    linked_g = graph(node(A, 0), node(B, 1, "notation"), node(C, 2, "notation"), requires=[(A, C)])
    estimates = table(est(A, **READY), est(B, **READY), est(C, **READY))
    last = dict(skill_id=A, condition="independent_unfamiliar", outcome="gap",
                channels=dict(conceptual="success", procedural="success", notation="gap"), detail=dict(tag="missing_declaration"))
    for g, target in ((none_g, A), (many_g, A), (linked_g, C)):
        d = choose(g, estimates, NOW, last=last)
        assert (d["skill_id"], d["rule"], d["detail"]["channel"], d["detail"]["tag"]) == (target, "notation_drill", "notation", "missing_declaration")


def test_a_gate_review_date_is_followed_until_the_ledger_has_a_later_check_and_schedule_of_its_own():
    gate = {C: dict(blocked=False, status="ready", due=NOW - 2 * DAY)}
    others = (est(A, **READY), est(B, **READY))
    # the fixture dates the last counted result at NOW - DAY, after the gate's date, and the replayed recheck is 3 days out
    overtaken = est(C, due=NOW + 3 * DAY, interval=3, **READY)
    assert selector.gate_due(overtaken, gate[C]) is None
    d = choose(three(), table(*others, overtaken), NOW, gates=gate)
    assert d["rule"] == "none"
    assert choose(three(), table(*others, dict(overtaken, review=dict(due=NOW - 60, interval_days=3, reason=""))), NOW, gates=gate)["detail"]["source"] == "review schedule"
    # still followed: the last counted result is older than the gate's date ...
    older = dict(overtaken, last_verified=NOW - 3 * DAY)
    assert selector.gate_due(older, gate[C]) == NOW - 2 * DAY
    d = choose(three(), table(*others, older), NOW, gates=gate)
    assert (d["rule"], d["skill_id"], d["detail"]["source"], d["inputs"]["gate_due"]) == ("delayed_review", C, "course gate", NOW - 2 * DAY)
    # ... or the ledger has no schedule of its own (no counted success), or no estimate at all
    assert selector.gate_due(est(C, gaps=1), gate[C]) == NOW - 2 * DAY and selector.gate_due(None, gate[C]) == NOW - 2 * DAY
    assert selector.gate_due(overtaken, dict(blocked=False, status="unassessed", due=0)) is None and selector.gate_due(overtaken, None) is None


def test_rule_3_earliest_due_review_wins_and_a_gate_due_counts():
    estimates = table(est(A, due=NOW - DAY, interval=3, **READY), est(B, due=NOW - 3 * DAY, interval=1, **READY),
                      est(C, due=NOW + DAY, interval=3, **READY))
    d = choose(three(), estimates, NOW)
    assert (d["skill_id"], d["kind"], d["rule"]) == (B, "delayed_review", "delayed_review")
    assert d["inputs"]["due"] == NOW - 3 * DAY and d["detail"]["overdue_days"] == 3.0 and d["detail"]["source"] == "review schedule"
    assert [a["skill_id"] for a in d["alternatives"]] == []          # only one candidate per rule is reported
    gated = choose(three(), table(est(A, **READY), est(B, **READY), est(C, **READY)), NOW,
                   gates={C: dict(blocked=False, status="review_due", due=NOW - 60)})
    assert (gated["skill_id"], gated["rule"], gated["detail"]["source"]) == (C, "delayed_review", "course gate")
    assert gated["inputs"]["due"] == NOW - 60
    # goal_model stores review_due 0 for "never scheduled"; that is not a review overdue since 1970
    unscheduled = choose(three(), table(est(A, **READY), est(B, **READY), est(C, **READY)), NOW,
                         gates={sid: dict(blocked=False, status="unassessed", due=0) for sid in (A, B, C)})
    assert unscheduled["rule"] == "none"
    zero_gate = choose(three(), table(est(A, due=NOW - DAY, interval=1, **READY), est(B, **READY), est(C, **READY)), NOW,
                       gates={A: dict(blocked=False, status="ready", due=0)})
    assert (zero_gate["rule"], zero_gate["inputs"]["due"], zero_gate["inputs"]["gate_due"]) == ("delayed_review", NOW - DAY, None)
    not_yet = choose(three(), table(est(A, due=NOW + 1, **READY), est(B, **READY), est(C, **READY)), NOW)
    assert not_yet["rule"] == "none"
    assert choose(three(), table(est(A, due=NOW, **READY), est(B, **READY), est(C, **READY)), NOW)["skill_id"] == A


def test_rule_4_two_counted_gaps_with_an_unverified_prerequisite_checks_the_prerequisite():
    g = three(requires=[(C, A)])
    estimates = table(est(A, successes=1, due=NOW + DAY), est(B, **READY), est(C, gaps=2))
    d = choose(g, estimates, NOW)
    assert (d["skill_id"], d["kind"], d["rule"]) == (A, "prerequisite_check", "prerequisite_check")
    assert d["detail"] == dict(for_skill=C, gaps=2, prerequisite_n_effective=1)
    assert d["inputs"]["n_effective"] == 1
    one_gap = choose(g, table(est(A, successes=1), est(B, **READY), est(C, gaps=1)), NOW)
    assert one_gap["rule"] == "practice"
    verified = choose(g, table(est(A, **READY), est(B, **READY), est(C, gaps=2)), NOW)
    assert (verified["skill_id"], verified["rule"]) == (C, "practice")


def test_rule_4_does_not_probe_a_prerequisite_for_a_notation_only_gap_or_through_an_unsupported_edge():
    g = three(requires=[(C, A)])
    estimates = table(est(A, successes=1), est(B, **READY), est(C, gaps=2),
                      est(C, successes=2, dimension="conceptual"), est(C, gaps=2, dimension="notation"))
    d = choose(g, estimates, NOW)
    assert d["rule"] == "practice" and "prerequisite_check" not in [a["kind"] for a in d["alternatives"]]
    unsupported = three(requires=[(C, A)])
    unsupported["edges"][0]["status"] = "unsupported"
    assert choose(unsupported, table(est(A, successes=1), est(B, **READY), est(C, gaps=2)), NOW)["rule"] == "practice"


def test_rule_5_unobserved_skills_go_first_by_most_dependents_then_position():
    g = three(requires=[(A, C), (B, C)])
    d = choose(g, {}, NOW)
    assert (d["skill_id"], d["kind"], d["rule"]) == (C, "diagnostic", "diagnostic")
    assert d["detail"] == dict(dependents=2, unobserved=3) and d["inputs"]["n_effective"] == 0 and d["inputs"]["lo"] is None
    assert choose(three(), {}, NOW)["skill_id"] == A
    chain = three(requires=[(A, B), (B, C)])                     # C supports both, transitively
    assert choose(chain, {}, NOW)["skill_id"] == C
    assert choose(chain, table(est(C, successes=1, due=NOW + DAY)), NOW)["skill_id"] == B


def test_rule_6_practises_the_lowest_lower_bound_with_ties_to_fewest_observations_then_position():
    d = choose(three(), table(est(A, successes=1, gaps=1, lo=0.20), est(B, gaps=1, lo=0.05), est(C, **READY)), NOW)
    assert (d["skill_id"], d["kind"], d["rule"]) == (B, "practice", "practice")
    assert d["inputs"]["lo"] == 0.05 and d["inputs"]["n_effective"] == 1 and d["detail"] == dict(not_ready=2)
    assert "5%" in d["reason"]
    tie = choose(three(), table(est(A, successes=1, gaps=2, lo=0.1), est(B, gaps=1, lo=0.1), est(C, gaps=1, lo=0.1)), NOW)
    assert tie["skill_id"] == B
    # ready needs two successes, a latest success, consistent results and no channel ending on a gap
    channel_gap = table(est(A, **READY), est(A, gaps=1, dimension="communication"), est(B, **READY), est(C, **READY))
    assert (choose(three(), channel_gap, NOW)["skill_id"], choose(three(), channel_gap, NOW)["rule"]) == (A, "practice")
    unstable = table(est(A, **READY), est(B, successes=3, gaps=2, last="success", stability="inconsistent"), est(C, **READY))
    assert choose(three(), unstable, NOW)["skill_id"] == B
    ended_on_gap = table(est(A, **READY), est(B, **READY), est(C, successes=3, gaps=1, last="gap"))
    assert choose(three(), ended_on_gap, NOW)["skill_id"] == C


def test_rule_7_none_when_every_skill_is_ready_and_nothing_is_due():
    d = choose(three(), table(est(A, **READY), est(B, **READY), est(C, **READY)), NOW)
    assert d == dict(skill_id=None, kind="none", rule="none", reason=d["reason"], inputs={}, detail=dict(skipped=0),
                     alternatives=[], selector_version=SELECTOR_VERSION)
    assert "readiness rule" in d["reason"]
    empty = choose(graph(), {}, NOW)
    assert (empty["skill_id"], empty["rule"]) == (None, "none") and "No skill" in empty["reason"]


# --- ordering, gates and shape ------------------------------------------------------------------

def test_first_matching_rule_wins_and_lower_rules_are_listed_as_alternatives():
    g = graph(node(A, 0), node(B, 1, "notation"), node(C, 2), node("c.delta", 3), node("c.eps", 4), requires=[("c.delta", C)])
    estimates = table(est(A, successes=1, due=NOW - DAY), est(B, successes=1, due=NOW + DAY), est(C, successes=1, due=NOW + DAY),
                      est("c.delta", gaps=2))
    last = dict(skill_id=A, condition="assisted", outcome="success", channels=dict(conceptual="success", notation="gap"),
                detail=dict(syntax_tag="block_colon"))
    order = ["independent_check", "notation_drill", "delayed_review", "prerequisite_check", "diagnostic", "practice"]
    assert list(selector.RULES) == order + ["none"]
    d = choose(g, estimates, NOW, last=last)
    assert d["rule"] == "independent_check" and d["skill_id"] == A
    assert [(a["kind"], a["skill_id"]) for a in d["alternatives"]] == [
        ("notation_drill", B), ("delayed_review", A), ("prerequisite_check", C), ("diagnostic", "c.eps"), ("practice", "c.delta")]
    assert all("independent_check" in a["why_not"] for a in d["alternatives"])
    # removing the trigger of each rule in turn exposes the next one
    assert choose(g, estimates, NOW, last=dict(last, condition="independent_unfamiliar"))["rule"] == "notation_drill"
    assert choose(g, estimates, NOW)["rule"] == "delayed_review"
    estimates[(A, "overall")]["review"]["due"] = NOW + DAY
    assert choose(g, estimates, NOW)["rule"] == "prerequisite_check"
    estimates[("c.delta", "overall")] = est("c.delta", gaps=1)
    assert choose(g, estimates, NOW)["rule"] == "diagnostic"
    estimates[("c.eps", "overall")] = est("c.eps", successes=1, due=NOW + DAY)
    assert choose(g, estimates, NOW)["rule"] == "practice"


def test_an_unobserved_skill_is_chosen_before_a_skill_with_one_gap():
    """The old argmin(mean) loop kept returning the skill with a gap and never looked at the rest."""
    estimates = table(est(A, gaps=1, lo=0.01))
    seen = []
    for _ in range(2):
        d = choose(three(), estimates, NOW)
        assert d["rule"] == "diagnostic"
        seen.append(d["skill_id"])
        estimates[(d["skill_id"], "overall")] = est(d["skill_id"], successes=1, due=NOW + DAY)
    assert seen == [B, C]
    d = choose(three(), estimates, NOW)
    assert (d["skill_id"], d["rule"]) == (A, "practice")


@pytest.mark.parametrize("how", ["gate", "exclude"])
def test_blocked_and_excluded_skills_are_never_chosen_by_any_rule(how):
    g = graph(node(A, 0, "notation"), node(B, 1), node(C, 2), requires=[(B, A), (C, A)])
    kw = dict(gates={A: dict(blocked=True, status="locked", due=NOW - DAY)}) if how == "gate" else dict(exclude=(A,))
    assisted = dict(skill_id=A, condition="assisted", outcome="success", channels={}, detail={})
    notation = dict(skill_id=B, condition="independent_unfamiliar", outcome="gap", channels=dict(conceptual="success", notation="gap"), detail={})
    cases = [
        (table(est(A, **READY), est(B, **READY), est(C, **READY)), assisted),                      # rule 1 would pick A
        (table(est(A, **READY), est(B, **READY), est(C, **READY)), notation),                      # rule 2 would pick A
        (table(est(A, due=NOW - DAY, **READY), est(B, **READY), est(C, **READY)), None),           # rule 3
        (table(est(A, successes=1, due=NOW + DAY), est(B, gaps=2), est(C, **READY)), None),        # rule 4
        ({}, None),                                                                                 # rule 5
        (table(est(A, gaps=3, lo=0.0), est(B, gaps=1, lo=0.3), est(C, gaps=1, lo=0.4)), None),     # rule 6
    ]
    for estimates, last in cases:
        d = choose(g, estimates, NOW, last=last, **kw)
        assert d["skill_id"] != A, d
        skipped = [a for a in d["alternatives"] if a["skill_id"] == A]
        assert [a["kind"] for a in skipped] == ["skipped"]
        assert ("locked" if how == "gate" else "excluded") in skipped[0]["why_not"]
    assert choose(g, {}, NOW, **kw)["skill_id"] == B
    everything = choose(g, {}, NOW, exclude=(A, B, C))
    assert (everything["skill_id"], everything["rule"], everything["detail"]) == (None, "none", dict(skipped=3))
    assert A not in diagnostic_plan(graph(node(A, 0, status="retired"), node(B, 1)), {})


def test_only_active_skill_nodes_are_candidates():
    g = graph(node(A, 0, status="retired"), node(B, 1, status="missing_prerequisite"), node(C, 2, status="uncertain"),
              dict(node("c.concept", 3), kind="concept"), dict(node("c.def", 4), kind="definition"))
    assert [n["id"] for n in selector.candidates(g)] == [C]
    assert choose(g, {}, NOW)["skill_id"] == C


def test_decision_is_json_serialisable_complete_and_leaves_its_inputs_untouched():
    g, estimates = three(requires=[(C, A)]), table(est(A, successes=1, due=NOW - 5), est(C, gaps=2))
    gates, last = {B: dict(blocked=True, status="locked", due=None)}, dict(skill_id=C, condition="independent_unfamiliar", outcome="gap")
    before = copy.deepcopy((g, estimates, gates, last))
    d = choose(g, estimates, NOW, gates=gates, last=last, exclude=[])
    assert (g, estimates, gates, last) == before
    assert set(d) == {"skill_id", "kind", "rule", "reason", "inputs", "detail", "alternatives", "selector_version"}
    assert {"mean", "lo", "hi", "n_effective", "due"} <= set(d["inputs"]) and d["selector_version"] == "selector-1"
    assert all(set(a) == {"skill_id", "kind", "why_not"} for a in d["alternatives"])
    assert json.loads(json.dumps(d)) == d
    assert choose(g, estimates, NOW, gates=gates, last=last) == d            # deterministic


def test_diagnostic_plan_takes_foundations_first_then_thinnest_evidence_and_skips_ready_skills():
    g = graph(node(A, 0), node(B, 1), node(C, 2), node("c.delta", 3), node("c.eps", 4), node("c.zeta", 5),
              requires=[(A, "c.delta"), (B, "c.delta"), (C, B)])
    assert diagnostic_plan(g, {}) == ["c.delta", B, A, C, "c.eps"]
    assert diagnostic_plan(g, {}, k=2) == ["c.delta", B] and diagnostic_plan(g, {}, k=0) == []
    estimates = table(est("c.delta", **READY), est(B, successes=1, gaps=1), est(A, gaps=1))
    assert diagnostic_plan(g, estimates, k=6) == [C, "c.eps", "c.zeta", A, B]
    assert diagnostic_plan(graph(), {}) == []


# --- diagnose --------------------------------------------------------------------------------

def test_diagnose_separates_notation_from_concept_per_domain():
    code = explain.diagnose({"conceptual": "success", "notation": "gap"}, "code")
    assert code == [{"code": "notation_not_concept", "text": "Plan is sound; the difficulty is Python syntax."}]
    proof = explain.diagnose({"conceptual": "success", "procedural": "success", "notation": "gap"}, "proof")
    assert proof[0]["code"] == "notation_not_concept"
    assert "reasoning shown; a required written step is missing" in proof[0]["text"].casefold()
    general = explain.diagnose({"conceptual": "success", "notation": "gap"}, "statistics")
    assert general[0]["code"] == "notation_not_concept" and general[0]["text"] == explain.TEXT["general"]["notation_not_concept"]


def test_diagnose_unknown_conceptual_channel_cannot_separate():
    for channels in ({"conceptual": "unknown", "notation": "gap"}, {"conceptual": "unknown"}, {"notation": "gap"},
                     {"conceptual": "success", "procedural": "unknown", "notation": "gap"},
                     {"conceptual": "not-a-result", "communication": "gap"}):
        for domain in ("code", "proof", "general"):
            found = explain.diagnose(channels, domain)
            assert [f["code"] for f in found] == ["cannot_separate"], channels
            assert "cannot" in found[0]["text"]


@pytest.mark.parametrize("channels,code", [
    ({"conceptual": "gap", "notation": "success"}, "concept_not_notation"),
    ({"conceptual": "success", "procedural": "gap", "notation": "success"}, "concept_not_notation"),
    ({"conceptual": "gap"}, "concept_not_notation"),
    ({"conceptual": "gap", "notation": "gap"}, "both_gap"),
    ({"conceptual": "success", "procedural": "gap", "notation": "gap"}, "both_gap"),
    ({"conceptual": "success", "procedural": "success", "notation": "success", "communication": "gap"}, "communication_only"),
    ({"conceptual": "success", "notation": "gap", "communication": "gap"}, "notation_not_concept"),
    ({"conceptual": "success", "procedural": "success", "notation": "success", "communication": "success"}, "none"),
    ({"conceptual": "success"}, "none"),
    ({}, "none"),
    (None, "none"),
])
def test_diagnose_codes(channels, code):
    for domain in ("code", "proof", "general"):
        found = explain.diagnose(channels, domain)
        assert len(found) == 1 and found[0]["code"] == code and found[0]["code"] in explain.CODES
        assert found[0]["text"].strip()


def test_diagnose_accepts_grader_results_and_channel_estimates_and_does_not_overclaim():
    assert explain.diagnose({"conceptual": {"result": "ok", "quote": "x"}, "notation": {"result": "gap", "quote": "y"}}, "proof")[0]["code"] == "notation_not_concept"
    channels = {"conceptual": est(A, successes=1, dimension="conceptual"), "notation": est(A, gaps=1, dimension="notation")}
    assert explain.diagnose(channels, "code")[0]["code"] == "notation_not_concept"
    assessed = explain.diagnose({"conceptual": "gap", "notation": "success"}, "code")[0]["text"]
    unassessed = explain.diagnose({"conceptual": "gap"}, "code")[0]["text"]
    assert "well formed" in assessed and "well formed" not in unassessed and "not separately assessed" in unassessed
    assert set(explain.TEXT) == {"proof", "code", "general"} and all(set(t) == set(explain.CODES) for t in explain.TEXT.values())


# --- cards and the course payload ---------------------------------------------------------------

def rows():
    return [
        dict(obs_id="demo:1:c.alpha:overall:", created=NOW - 3 * DAY, outcome="success", condition="independent_unfamiliar",
             weight=1.0, reason="independent, new task family"),
        dict(obs_id="demo:2:c.alpha:overall:", created=NOW - 2 * DAY, outcome="success", condition="assisted",
             weight=0.0, reason="assisted: not independent evidence", quote="PRIVATE-ANSWER-TEXT"),
        dict(obs_id="demo:3:c.alpha:overall:", created=NOW - 2 * DAY, outcome="success", condition="independent_unfamiliar",
             weight=0.0, reason="repeat of a task family already counted"),
        dict(obs_id="demo:4:c.alpha:overall:", created=None, outcome="unknown", condition="independent_unfamiliar",
             weight=0.0, reason="not assessed or grade uncertain"),
    ]


def test_range_text_never_gives_a_point_value_on_thin_evidence():
    assert explain.range_text(None) == "not enough evidence yet (no independent observation)"
    fresh = explain.range_text(est(A, lo=0.025, hi=0.975))
    assert fresh == "not enough evidence yet (0 independent observations; plausible range 2% to 98%)"
    thin = explain.range_text(est(A, successes=1, lo=0.158, hi=0.987))
    assert thin == "not enough evidence yet (1 independent observation; plausible range 16% to 99%)"
    assert explain.range_text(est(A, successes=2, lo=0.29, hi=0.99)).startswith("not enough evidence yet")
    solid = explain.range_text(est(A, successes=3, gaps=1, lo=0.28, hi=0.95))
    assert solid == "plausible range 28% to 95% from 4 independent observations" and "not enough" not in solid
    assert "67%" not in thin and "mean" not in solid


def test_skill_card_lists_counted_and_not_counted_rows_with_reasons_and_no_private_text():
    e = est(A, successes=1, explain_rows=rows(), tallies=dict(assisted_success=1, repeat_success=1, unknown=1),
            graders=dict(ai_single=1))
    ready = dict(state="not_ready", met=["latest counted outcome is a success"],
                 unmet=["needs a second independent success", "needs a second task family"], rule="readiness-1", provisional=True)
    card = explain.skill_card(node(A, 0), e, ready)
    assert set(card) == {"skill_id", "label", "range_text", "evidence", "n_effective", "stability", "retention", "counted",
                         "not_counted", "uncertain", "readiness", "external_gate"}
    assert (card["skill_id"], card["label"], card["evidence"], card["n_effective"]) == (A, "Alpha", "thin", 1)
    assert card["counted"] == [dict(when=NOW - 3 * DAY, what="Success, independent attempt on a new task", why="independent, new task family")]
    assert [r["why"] for r in card["not_counted"]] == ["assisted: not independent evidence",
                                                      "repeat of a task family already counted", "not assessed or grade uncertain"]
    assert card["not_counted"][0]["what"] == "Success, attempt with help" and card["not_counted"][2]["when"] is None
    assert card["not_counted"][2]["what"].startswith("Not graded with confidence")
    assert card["readiness"] == dict(state="not_ready", met=ready["met"], unmet=ready["unmet"])
    assert card["external_gate"] is None
    text = " ".join(card["uncertain"])
    assert "Thin evidence: 1 independent observation" in text and "could not be graded" in text
    assert "Retention is untested" in text and "1 of 1 graded observation relied on AI grading" in text and "single review" in text
    assert "PRIVATE-ANSWER-TEXT" not in json.dumps(card)


def test_skill_card_for_an_unobserved_or_machine_extracted_skill():
    card = explain.skill_card(node(B, 1, confidence="machine", origin="extracted"), None, None)
    assert (card["evidence"], card["n_effective"], card["stability"], card["retention"]) == ("none", 0, "insufficient", "untested")
    assert card["counted"] == [] and card["not_counted"] == [] and card["range_text"].startswith("not enough evidence yet")
    assert card["readiness"] == dict(state="unassessed", met=[], unmet=["no independent observation yet"])
    assert any("No independent observation yet" in u for u in card["uncertain"])
    assert any("extracted from the course materials by machine" in u for u in card["uncertain"])
    flagged = explain.skill_card(node(B, 1, status="unsupported"), None, None)
    assert any("marked unsupported" in u for u in flagged["uncertain"])
    shaky = explain.skill_card(node(A, 0), dict(est(A, successes=3, gaps=3, stability="inconsistent", retention="gap_observed"), reversals=3), None)
    assert any("3 reversals" in u for u in shaky["uncertain"]) and any("delayed check showed a gap" in u for u in shaky["uncertain"])


def test_why_question_carries_rule_inputs_and_labelled_alternatives():
    g = three()
    d = choose(g, table(est(A, gaps=1, lo=0.01, hi=0.84)), NOW, gates={C: dict(blocked=True, status="locked", due=None)})
    why = explain.why_question(d, g)
    assert (why["skill_id"], why["label"], why["kind"], why["rule"]) == (B, "Beta", "diagnostic", "diagnostic")
    assert why["reason"] == d["reason"] and why["inputs"] == d["inputs"] and why["inputs"]["n_effective"] == 0
    assert [(a["skill_id"], a["label"], a["kind"]) for a in why["alternatives"]] == [(A, "Alpha", "practice"), (C, "Gamma", "skipped")]
    blank = explain.why_question(None, g)
    assert (blank["skill_id"], blank["rule"], blank["alternatives"]) == (None, "none", []) and blank["reason"]


def explained(**kw):
    g = three(requires=[(C, A)], issues=[dict(id="i1", kind="contradiction", status="open", node_ids=[A], detail="x"),
                                         dict(id="i2", kind="duplicate", status="resolved", node_ids=[B], detail="y")])
    estimates = table(est(A, successes=1, due=NOW + DAY, interval=1, explain_rows=rows(), tallies=dict(unknown=1), graders=dict(ai_single=1)),
                      est(A, successes=1, dimension="conceptual"), est(A, gaps=1, dimension="notation"))
    gates = {A: dict(blocked=False, status="ready", due=None)}
    decision = choose(g, estimates, NOW, gates=gates)
    readiness = {A: dict(state="not_ready", met=["latest counted outcome is a success"],
                         unmet=["needs a second independent success", "needs a second task family"])}
    baseline = dict(n=1, min_scored=20, insufficient_data=True, scores=None, note="1 scored prediction")
    return decision, explain.course_explanation(g, estimates, decision, gates=gates, baseline=baseline, readiness=readiness,
                                                domain="proof", **kw)


def test_course_explanation_answers_the_four_questions_and_is_marked_uncalibrated():
    decision, out = explained()
    assert {"sealed", "calibrated", "disclaimer", "model_version", "selector_version", "why_this_question", "skills",
            "baseline", "assumptions"} <= set(out)
    assert out["sealed"] is False and out["calibrated"] is False
    assert (out["disclaimer"], out["model_version"], out["selector_version"]) == (DISCLAIMER, "beta-1", "selector-1")
    assert out["assumptions"] == ["assumption one"]
    # 1. why this question: the rule that fired and the numbers it read
    why = out["why_this_question"]
    assert (why["skill_id"], why["rule"], why["label"]) == (B, "diagnostic", "Beta") and why["reason"] == decision["reason"]
    assert why["inputs"]["n_effective"] == 0 and [a["kind"] for a in why["alternatives"]] == ["practice"]
    # 2. which observations counted and which did not, each with its reason
    cards = {c["skill_id"]: c for c in out["skills"]}
    assert list(cards) == [A, B, C]
    assert [r["why"] for r in cards[A]["counted"]] == ["independent, new task family"]
    assert [r["why"] for r in cards[A]["not_counted"]] == ["assisted: not independent evidence",
                                                          "repeat of a task family already counted", "not assessed or grade uncertain"]
    # 3. what is uncertain: thin evidence, unknown grades, untested retention, AI-graded share, incomplete materials
    text = " ".join(cards[A]["uncertain"])
    for phrase in ("Thin evidence", "could not be graded", "Retention is untested", "relied on AI grading"):
        assert phrase in text
    assert any("1 open issue (contradiction)" in u for u in out["uncertain"])
    assert any("No independent observation yet" in u for u in cards[B]["uncertain"])
    # 4. why ready or not ready: met and unmet clauses, plus the course's own gate beside them
    assert cards[A]["readiness"]["state"] == "not_ready" and "needs a second task family" in cards[A]["readiness"]["unmet"]
    assert cards[A]["readiness"]["met"] == ["latest counted outcome is a success"]
    assert cards[A]["external_gate"]["source"] == "goal_loop" and cards[A]["external_gate"]["status"] == "ready"
    assert "separate rule" in cards[A]["external_gate"]["note"] and cards[B]["external_gate"] is None
    assert cards[B]["readiness"]["state"] == "unassessed"
    assert cards[A]["diagnosis"][0]["code"] == "notation_not_concept" and "diagnosis" not in cards[B]
    assert "required written step is missing" in cards[A]["diagnosis"][0]["text"]
    assert out["baseline"]["insufficient_data"] is True and out["baseline"]["n"] == 1 and out["baseline"]["scores"] is None
    assert json.loads(json.dumps(out)) == out and "PRIVATE-ANSWER-TEXT" not in json.dumps(out)


def test_sealed_explanation_reveals_nothing():
    assert explained(sealed=True)[1] == {"sealed": True}
    assert explain.course_explanation(None, None, None, sealed=True) == {"sealed": True}


def test_course_explanation_defaults_are_honest_when_the_caller_supplies_nothing():
    out = explain.course_explanation(graph(), {}, None)
    assert out["skills"] == [] and out["calibrated"] is False and out["sealed"] is False
    assert out["baseline"]["insufficient_data"] is True and out["baseline"]["scores"] is None and out["baseline"]["n"] == 0
    assert out["why_this_question"]["rule"] == "none" and out["why_this_question"]["skill_id"] is None
    assert any("No skills have been built" in u for u in out["uncertain"])
    blocked = explain.course_explanation(three(), {}, None, gates={A: dict(blocked=True, status="locked", due=None)})
    assert "blocks this skill" in blocked["skills"][0]["external_gate"]["note"]
    flagged = three(requires=[(B, A)])
    flagged["edges"][0]["status"] = "unsupported"
    assert any("no supporting source page" in u for u in explain.course_explanation(flagged, {}, None)["uncertain"])


def test_selector_and_explanation_agree_with_the_real_learner_model_when_it_is_present():
    learner_model = pytest.importorskip("tutor.learner_model")

    def obs(i, skill, outcome, condition="independent_unfamiliar", dimension="overall", family=None, at=0.0):
        return dict(obs_id=f"demo:{i}:{skill}:{dimension}:", course_id="demo", skill_id=skill, dimension=dimension, facet="",
                    source="demo", source_id=str(i), family=family or f"f{i}", outcome=outcome, condition=condition, phase=None,
                    level="standard", grader="ai_single", grader_model="demo-fake", rubric_version="r1", quote="", reason="",
                    detail=None, created=NOW - 5 * DAY + at, prior=None, voided=False, void_reason="")

    g = three()
    history = [obs(1, A, "success"), obs(2, A, "success", "assisted", at=60), obs(3, A, "success", family="f1", at=120),
               obs(4, A, "unknown", at=180)]
    estimates = learner_model.estimate_all(history, NOW)
    last = dict(skill_id=A, condition="assisted", outcome="success", channels={}, detail={})
    assert choose(g, estimates, NOW, last=last)["rule"] == "independent_check"
    due = choose(g, estimates, NOW)                                # the first success scheduled a recheck one day later
    assert (due["skill_id"], due["rule"]) == (A, "delayed_review") and due["inputs"]["n_effective"] == 1
    early = choose(g, learner_model.estimate_all(history, NOW - 5 * DAY + 600), NOW - 5 * DAY + 600)
    assert (early["skill_id"], early["rule"]) == (B, "diagnostic")
    out = explain.course_explanation(g, estimates, due)             # readiness comes from learner_model.readiness
    card = out["skills"][0]
    assert out["model_version"] == learner_model.MODEL_VERSION and out["assumptions"] == list(learner_model.ASSUMPTIONS)
    assert card["evidence"] == "thin" and len(card["counted"]) == 1 and len(card["not_counted"]) == 3
    assert card["readiness"]["state"] == "not_ready" and "needs a second task family" in card["readiness"]["unmet"]
    assert card["range_text"].startswith("not enough evidence yet (1 independent observation; plausible range ")
    assert explain.course_explanation(g, {}, None)["assumptions"] == list(learner_model.ASSUMPTIONS)
    two = learner_model.estimate_all([obs(1, A, "success"), obs(2, A, "success", at=2 * DAY)], NOW - 2 * DAY)
    assert selector.ready(two[(A, "overall")]) and learner_model.readiness(two[(A, "overall")])["state"] in ("ready_to_advance", "retained")
    assert A not in diagnostic_plan(g, two) and choose(g, two, NOW - 2 * DAY)["skill_id"] == B


# --- agreement with the modules built beside these ---------------------------------------------

def test_selector_ready_matches_learner_model_readiness_on_every_short_history():
    """selector.ready restates the readiness-1 advance clauses; the two must never drift apart."""
    import itertools

    from tutor import learner_model

    def rows(pattern, dimension="overall"):
        return [dict(obs_id=f"demo:{i}:{A}:{dimension}:", skill_id=A, dimension=dimension, family=f"f{i % 4}",
                     outcome={"S": "success", "G": "gap", "U": "unknown"}[ch],
                     condition="assisted" if ch == "a" else "independent_unfamiliar", level="standard", grader="ai_single",
                     created=NOW + i * DAY / 2, voided=False) for i, ch in enumerate(pattern)]

    checked = 0
    for length in range(0, 7):
        for pattern in itertools.product("SGU", repeat=length):
            overall = learner_model.estimate(rows(pattern), NOW + 10 * DAY, skill_id=A, dimension="overall")
            for channels in ({}, {"notation": learner_model.estimate(rows("G", "notation"), NOW)},
                             {"notation": learner_model.estimate(rows("S", "notation"), NOW)}):
                state = learner_model.readiness(overall, channels)["state"]
                assert selector.ready(overall, channels) == (state in ("ready_to_advance", "retained")), (pattern, state)
                checked += 1
    assert checked == 3 * sum(3 ** n for n in range(7))
    assert explain.DISCLAIMER == learner_model.DISCLAIMER and explain.MODEL_VERSION == learner_model.MODEL_VERSION


def test_selector_walks_match_the_knowledge_graph_walks_for_every_edge_status():
    from tutor import kgraph

    g = three(requires=[(B, A), (C, B)])
    g["nodes"]["c.delta"], g["nodes"]["c.eps"] = node("c.delta", 3), node("c.eps", 4)
    g["edges"] += [dict(src="c.delta", dst=A, kind="prerequisite", status="uncertain"),
                   dict(src="c.eps", dst=A, kind="prerequisite", status="unsupported"),
                   dict(src="c.eps", dst=B, kind="prerequisite", status="retired"),
                   dict(src="c.eps", dst=C, kind="part_of", status="active")]
    for sid in g["nodes"]:
        assert selector.dependents(g, sid) == sorted(kgraph.dependents(g, sid, transitive=True)), sid
        assert sorted(selector.prerequisites(g, sid)) == sorted(kgraph.prerequisites(g, sid)), sid
    assert selector.dependents(g, A) == [B, "c.delta", C] and selector.prerequisites(g, "c.eps") == []


def test_python_course_runs_end_to_end_from_ledger_rows_to_an_explained_decision(tmp_path):
    """Registry, graph, ledger, model, selector, explanation and evaluation on one file, with their real shapes."""
    from tutor import course_python, kgraph, learner_model, ledger, predict_eval, registry
    from tutor.coredb import CoreDB

    db = CoreDB(tmp_path / "python" / "python.sqlite3")
    ledger.ensure_schema(db)
    registry.install(db, course_python.SPEC, now=NOW)
    g = kgraph.graph(db, course_python.COURSE_ID)
    domain = registry.profile(db, course_python.COURSE_ID)["domain"]

    def turn(c, n, verdicts, condition="independent_unfamiliar", at=0.0, detail=None):
        for skill, outcome in verdicts.items():
            assert ledger.record(c, ledger.Observation(
                obs_id="", course_id="python", skill_id=skill, dimension="overall", facet="", source="asia_turn", source_id=n,
                family=f"task:{n}", outcome=outcome, condition=condition, phase=None, level="entrance",
                grader="deterministic" if skill == "py.syntax" else "ai_single", grader_model="demo-fake", rubric_version="r1",
                quote="PRIVATE-ANSWER-TEXT", reason="PRIVATE-GRADER-REASON", detail=detail if skill == "py.syntax" else None,
                created=NOW + at), now=NOW + at)

    def state(now):
        rows = ledger.observations(db, "python")
        return rows, learner_model.estimate_all(rows, now)

    rows, estimates = state(NOW)
    first = choose(g, estimates, NOW)                                # nothing observed: the skill most others rest on
    assert (first["skill_id"], first["rule"]) == ("py.types", "diagnostic") and first["detail"]["dependents"] == 3
    assert diagnostic_plan(g, estimates, k=3) == ["py.types", "py.iteration", "py.algorithm"]

    with db.transaction() as c:                                      # sound plan, def header without its colon
        turn(c, 0, {"py.algorithm": "success", "py.syntax": "gap", "py.types": "success"}, detail={"syntax_tag": "def_header", "line": 1})
    rows, estimates = state(NOW + 60)
    last = dict(skill_id="py.algorithm", condition="independent_unfamiliar", outcome="success",
                channels=dict(conceptual="success", notation="gap"), detail=rows[1].detail)
    assert explain.diagnose(last["channels"], domain) == [dict(code="notation_not_concept", text="Plan is sound; the difficulty is Python syntax.")]
    drill = choose(g, estimates, NOW + 60, last=last)
    assert (drill["skill_id"], drill["rule"], drill["detail"]["tag"], drill["detail"]["line"]) == ("py.syntax", "notation_drill", "def_header", 1)

    with db.transaction() as c:                                      # the same task again with help: recorded, never counted
        turn(c, 1, {"py.syntax": "success"}, condition="assisted", at=120)
    rows, after = state(NOW + 180)
    assert {k: after[("py.syntax", "overall")][k] for k in ("a", "b", "lo", "hi", "n_effective")} == \
           {k: estimates[("py.syntax", "overall")][k] for k in ("a", "b", "lo", "hi", "n_effective")}
    assert after[("py.syntax", "overall")]["tallies"]["assisted_success"] == 1
    check = choose(g, after, NOW + 180, last=dict(skill_id="py.syntax", condition="assisted", outcome="success"))
    assert (check["skill_id"], check["rule"]) == ("py.syntax", "independent_check")

    later = NOW + DAY + 3600                                         # a day on, the first successes are due a recheck
    rows, due = state(later)
    review = choose(g, due, later)
    assert review["rule"] == "delayed_review" and review["skill_id"] in ("py.algorithm", "py.types")
    assert review["detail"]["source"] == "review schedule" and review["inputs"]["interval_days"] == 1

    out = explain.course_explanation(g, due, review, baseline=predict_eval.report(rows), domain=domain)
    cards = {card["skill_id"]: card for card in out["skills"]}
    assert list(cards) == list(course_python.IDS) and out["calibrated"] is False and out["sealed"] is False
    assert out["why_this_question"]["label"] == course_python.LABEL[review["skill_id"]]
    assert [r["why"] for r in cards["py.syntax"]["counted"]] == ["independent, new task family"]
    assert [r["why"] for r in cards["py.syntax"]["not_counted"]] == ["assisted: not independent evidence"]
    assert cards["py.syntax"]["range_text"].startswith("not enough evidence yet (1 independent observation")
    assert cards["py.syntax"]["readiness"]["state"] == "not_ready" and cards["py.recursion"]["readiness"]["state"] == "unassessed"
    assert out["baseline"]["n"] == 3 and out["baseline"]["insufficient_data"] is True and out["baseline"]["scores"] is None
    text = json.dumps(out)
    assert json.loads(text) == out and "PRIVATE" not in text       # no quote or grader reason reaches the explanation
    assert "PRIVATE" not in json.dumps(kgraph.public_view(g)) and "PRIVATE" not in json.dumps(predict_eval.report(rows))
    # the stored predictions are the ones a replay of the same ledger makes
    for index, row in enumerate(r for r in rows if r.skill_id == "py.syntax"):
        replayed = learner_model.estimate([r for r in rows if r.skill_id == "py.syntax"][:index], row.created)
        assert row.prior["mean"] == replayed["mean"] and row.prior["n_effective"] == replayed["n_effective"]

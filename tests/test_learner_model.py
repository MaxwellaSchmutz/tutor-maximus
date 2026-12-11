"""The Bayesian learner model is a pure replay: weights, interval, stability, retention, review schedule."""
import json
import math

import pytest

from tutor import learner_model as lm
from tutor.ledger import Observation, obs_id

DAY = 86400
T0 = 1_700_000_000.0


def ob(n, outcome="success", *, family=None, condition="independent_unfamiliar", t=T0, skill="s.one",
       dimension="overall", level="standard", grader="ai_single", voided=False):
    return Observation(obs_id("demo", n, skill, dimension), "c1", skill, dimension, "", "demo", str(n),
                       family or "fam:%s" % n, outcome, condition, None, level, grader, "demo-fake", "r1",
                       "", "", None, t, voided=voided, void_reason="disputed" if voided else "")


def seq(outcomes, step=60.0, **kw):
    return [ob(i, "success" if ch == "S" else "gap", t=T0 + i * step, **kw) for i, ch in enumerate(outcomes)]


def mass_between(a, b, lo, hi, n=20000):
    """Independent check: Simpson integration of the Beta density, no shared code with the model."""
    norm = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b))
    f = lambda x: norm * x ** (a - 1) * (1 - x) ** (b - 1)
    h = (hi - lo) / n
    return (f(lo) + f(hi) + sum((4 if i % 2 else 2) * f(lo + i * h) for i in range(1, n))) * h / 3


# ---- interval ---------------------------------------------------------------------------

def test_beta_interval_matches_closed_forms():
    assert lm.beta_interval(1, 1) == pytest.approx((0.025, 0.975), abs=1e-12)
    assert lm.beta_interval(2, 1) == pytest.approx((math.sqrt(0.025), math.sqrt(0.975)), abs=1e-12)      # CDF x^2
    assert lm.beta_interval(2, 1) == pytest.approx((0.158, 0.987), abs=5e-4)
    assert lm.beta_interval(1, 2) == pytest.approx((1 - math.sqrt(0.975), 1 - math.sqrt(0.025)), abs=1e-12)
    assert lm.beta_interval(1, 2) == pytest.approx((0.013, 0.842), abs=5e-4)
    assert lm.beta_interval(5, 5) == pytest.approx((0.212, 0.788), abs=5e-4)
    assert lm.beta_interval(1, 7) == pytest.approx((1 - 0.975 ** (1 / 7), 1 - 0.025 ** (1 / 7)), abs=1e-12)  # CDF 1-(1-x)^7
    assert lm.beta_interval(9, 1) == pytest.approx((0.025 ** (1 / 9), 0.975 ** (1 / 9)), abs=1e-12)
    assert lm.beta_interval(2, 1, 0.5) == pytest.approx((0.5, math.sqrt(0.75)), abs=1e-12)


@pytest.mark.parametrize("a,b", [(1, 1), (2, 1), (3, 3), (5, 5), (2, 9), (12, 3), (31, 4), (1, 40), (2.5, 7.5)])
def test_beta_interval_holds_95_percent_with_equal_tails(a, b):
    lo, hi = lm.beta_interval(a, b)
    assert 0 < lo < a / (a + b) < hi < 1 or (a == 1 or b == 1)
    assert mass_between(a, b, lo, hi) == pytest.approx(0.95, abs=1e-7)
    assert mass_between(a, b, 0.0, lo) == pytest.approx(0.025, abs=1e-7)
    assert lm.beta_cdf(a, b, lo) == pytest.approx(0.025, abs=1e-10) and lm.beta_cdf(a, b, hi) == pytest.approx(0.975, abs=1e-10)
    mirrored = lm.beta_interval(b, a)
    assert (1 - mirrored[1], 1 - mirrored[0]) == pytest.approx((lo, hi), abs=1e-10)


def test_beta_interval_rejects_invalid_parameters():
    for args in ((0, 1), (1, -1), (1, 1, 1.0), (1, 1, 0)):
        with pytest.raises(ValueError):
            lm.beta_interval(*args)


# ---- zero and sparse evidence (category h) -------------------------------------------------

def test_zero_observations_is_the_uniform_prior():
    est = lm.estimate([], T0)
    assert (est["mean"], est["lo"], est["hi"]) == (0.5, 0.025, 0.975)
    assert (est["a"], est["b"], est["n_effective"], est["evidence"]) == (1.0, 1.0, 0, "none")
    assert est["stability"] == "insufficient" and est["retention"] == "untested" and est["last_outcome"] is None
    assert est["review"] == {"due": None, "interval_days": None, "reason": "no independent success yet"}
    assert est["calibrated"] is False and est["model_version"] == "beta-1" == lm.MODEL_VERSION
    assert est["assumptions"] == list(lm.ASSUMPTIONS) and "not a prediction of exam performance" in est["assumptions"][0]
    assert lm.readiness(est)["state"] == "unassessed"
    assert lm.estimate_all([], T0) == {}


def test_one_success_and_one_gap_give_the_known_intervals():
    up, down = lm.estimate(seq("S"), T0), lm.estimate(seq("G"), T0)
    assert (up["a"], up["b"], up["mean"]) == (2.0, 1.0, pytest.approx(2 / 3, abs=1e-6))
    assert (up["lo"], up["hi"]) == pytest.approx((0.158114, 0.987421), abs=1e-6)
    assert (down["lo"], down["hi"]) == pytest.approx((0.012579, 0.841886), abs=1e-6)
    assert up["evidence"] == down["evidence"] == "thin"


def test_interval_narrows_monotonically_under_consistent_evidence():
    for letter in "SG":
        widths = [est["hi"] - est["lo"] for est in (lm.estimate(seq(letter * n), T0) for n in range(0, 13))]
        assert all(later < earlier for earlier, later in zip(widths, widths[1:]))
    means = [lm.estimate(seq("S" * n), T0)["mean"] for n in range(0, 8)]
    assert means == sorted(means) and means[-1] == pytest.approx(8 / 9, abs=1e-6)


def test_evidence_label_follows_effective_observations():
    labels = [lm.estimate(seq("S" * n), T0)["evidence"] for n in range(0, 8)]
    assert labels == ["none", "thin", "thin", "moderate", "moderate", "moderate", "established", "established"]
    assert lm.MIN_EFFECTIVE == 3


# ---- weighting (categories c, d, e) ---------------------------------------------------------

@pytest.mark.parametrize("condition", ["assisted", "guided", "homework", "independent_repeat"])
def test_non_independent_work_adds_nothing(condition):
    base = lm.estimate(seq("S"), T0)
    extra = [ob(10, "success", condition=condition, t=T0 + 100), ob(11, "gap", condition=condition, t=T0 + 200)]
    est = lm.estimate(seq("S") + extra, T0)
    assert [est[k] for k in ("a", "b", "mean", "lo", "hi", "n_effective")] == [base[k] for k in ("a", "b", "mean", "lo", "hi", "n_effective")]
    kind = "repeat" if condition == "independent_repeat" else "assisted"
    assert est["tallies"][kind + "_success"] == 1 and est["tallies"][kind + "_gap"] == 1
    lines = est["explain"][1:]
    assert [line["weight"] for line in lines] == [0.0, 0.0]
    assert all(line["reason"] == condition + ": not independent evidence" for line in lines)
    assert lm.weight(extra[0], set()) == (0.0, condition + ": not independent evidence")


def test_unknown_outcome_adds_nothing_in_either_direction():
    est = lm.estimate([ob(1, "unknown"), ob(2, "unknown", t=T0 + 5)], T0)
    assert (est["mean"], est["n_effective"], est["evidence"], est["tallies"]["unknown"]) == (0.5, 0, "none", 2)
    assert {line["reason"] for line in est["explain"]} == {"not assessed or grade uncertain"}
    # an uncertain grade does not use up the task family either
    later = lm.estimate([ob(1, "unknown", family="f"), ob(2, "success", family="f", t=T0 + 5)], T0)
    assert later["n_effective"] == 1 and later["successes"] == 1


def test_second_observation_in_a_family_is_a_repeat():
    rows = [ob(1, "gap", family="f"), ob(2, "success", family="f", t=T0 + 60), ob(3, "success", family="f", t=T0 + 120)]
    est = lm.estimate(rows, T0)
    assert (est["successes"], est["gaps"], est["n_effective"], est["families"]) == (0, 1, 1, 1)
    assert est["tallies"]["repeat_success"] == 2
    assert [line["weight"] for line in est["explain"]] == [1.0, 0.0, 0.0]
    assert "repeat" in est["explain"][1]["reason"] and est["explain"][0]["reason"] == "independent, new task family"
    # an assisted attempt does not consume the family; the cap is on counted observations
    est = lm.estimate([ob(1, "success", family="f", condition="assisted"), ob(2, "success", family="f", t=T0 + 60)], T0)
    assert est["n_effective"] == 1 and est["explain"][1]["weight"] == 1.0


def test_weight_rules_apply_in_order():
    assert lm.weight(ob(1, "unknown", condition="assisted", voided=True), {"fam:1"}) == (0.0, "disputed or voided")
    assert lm.weight(ob(1, "unknown", condition="assisted"), {"fam:1"}) == (0.0, "not assessed or grade uncertain")
    assert lm.weight(ob(1, condition="guided"), {"fam:1"}) == (0.0, "guided: not independent evidence")
    assert lm.weight(ob(1), {"fam:1"}) == (0.0, "repeat of a task family already counted")
    assert lm.weight(ob(1), {("overall", "fam:1")}) == (0.0, "repeat of a task family already counted")
    assert lm.weight(ob(1), {"fam:2"}) == (1.0, "independent, new task family")
    assert lm.weight({"outcome": "gap", "condition": "independent_unfamiliar", "family": "x"}, set())[0] == 1.0


def test_levels_and_graders_are_tallied_without_a_difficulty_parameter():
    rows = [ob(1, level="entrance", grader="deterministic"), ob(2, "gap", level="harder", t=T0 + 1),
            ob(3, level="harder", grader="ai_double", t=T0 + 2), ob(4, level="harder", condition="assisted", t=T0 + 3)]
    est = lm.estimate(rows, T0)
    assert est["levels"] == {"entrance": {"s": 1, "g": 0}, "standard": {"s": 0, "g": 0}, "harder": {"s": 1, "g": 1}}
    assert est["graders"] == {"deterministic": 1, "ai_single": 1, "ai_double": 1, "human": 0}
    assert (est["a"], est["b"]) == (3.0, 2.0)                      # level never changes the weight


# ---- stability --------------------------------------------------------------------------

def test_inconsistent_and_insufficient_are_distinct_from_each_other_and_from_width():
    flip, sparse = lm.estimate(seq("SGSGSG"), T0), lm.estimate(seq("SG"), T0)
    assert (flip["stability"], flip["reversals"]) == ("inconsistent", 5)
    assert (sparse["stability"], sparse["reversals"]) == ("insufficient", 1)
    assert flip["mean"] == sparse["mean"] == 0.5
    blocked = lm.estimate(seq("SSSGGG"), T0)                       # same counts as flip: identical interval
    assert (blocked["lo"], blocked["hi"]) == (flip["lo"], flip["hi"]) and blocked["stability"] == "consistent"
    assert flip["hi"] - flip["lo"] < sparse["hi"] - sparse["lo"]   # narrower interval, yet the unstable one
    assert lm.estimate(seq("SSSS"), T0)["stability"] == "consistent"
    assert lm.estimate(seq("SGS"), T0)["stability"] == "consistent"      # 2 reversals but fewer than 4 observations
    assert lm.estimate(seq("SGSS"), T0)["stability"] == "inconsistent"


def test_stability_looks_at_the_last_six_counted_outcomes_only():
    est = lm.estimate(seq("SGSGSG" + "SSSSSS"), T0)
    assert (est["reversals"], est["stability"]) == (0, "consistent")
    assert lm.STABILITY_WINDOW == 6
    noisy = seq("SSSS") + [ob(20 + i, "gap", condition="assisted", t=T0 + 1000 + i) for i in range(3)]
    assert lm.estimate(noisy, T0)["reversals"] == 0                # uncounted rows are not outcomes


# ---- retention and review schedule (category j) -----------------------------------------------

def test_delayed_estimate_uses_only_gaps_of_at_least_one_day():
    rows = [ob(1, t=T0), ob(2, t=T0 + DAY - 1), ob(3, t=T0 + DAY - 1 + DAY)]
    est = lm.estimate(rows[:2], T0)
    assert est["delayed"] == {"a": 1.0, "b": 1.0, "mean": 0.5, "lo": 0.025, "hi": 0.975, "n": 0}
    assert est["retention"] == "untested" and est["review"]["interval_days"] == 1
    est = lm.estimate(rows, T0)
    assert (est["delayed"]["a"], est["delayed"]["b"], est["delayed"]["n"]) == (2.0, 1.0, 1)
    assert (est["delayed"]["lo"], est["delayed"]["hi"]) == pytest.approx((0.158114, 0.987421), abs=1e-6)
    assert est["retention"] == "demonstrated" and est["successes"] == 3
    assert lm.DELAY_SECONDS == DAY


def test_delay_is_measured_from_the_previous_counted_observation():
    # the assisted attempt a day later is not a verification, so the next check 2 h after it is still delayed
    rows = [ob(1, t=T0), ob(2, condition="assisted", t=T0 + DAY), ob(3, "gap", t=T0 + DAY + 7200)]
    est = lm.estimate(rows, T0)
    assert (est["delayed"]["n"], est["retention"], est["last_verified"]) == (1, "gap_observed", T0 + DAY + 7200)
    # a success right after that gap is not a delayed check and does not clear it
    est = lm.estimate(rows + [ob(4, t=T0 + DAY + 7300)], T0)
    assert (est["delayed"]["n"], est["retention"]) == (1, "gap_observed")
    est = lm.estimate(rows + [ob(4, t=T0 + DAY + 7300), ob(5, t=T0 + 3 * DAY + 7300)], T0)
    assert (est["delayed"]["n"], est["retention"]) == (2, "demonstrated")


def test_review_interval_expands_and_caps():
    gaps_days, t, rows, seen = [1, 3, 6, 12, 24, 30, 30], T0, [], []
    for i, days in enumerate(gaps_days):
        rows.append(ob(i, t=t))
        review = lm.estimate(rows, t)["review"]
        seen.append(review["interval_days"])
        assert review["due"] == t + days * DAY
        t = review["due"]                                          # answer exactly when it falls due
    assert seen == [1, 3, 6, 12, 24, 30, 30]


def test_failed_delayed_check_halves_the_interval():
    rows = [ob(0, t=T0), ob(1, t=T0 + DAY), ob(2, t=T0 + 4 * DAY), ob(3, t=T0 + 10 * DAY)]
    assert lm.estimate(rows, T0)["review"]["interval_days"] == 12
    failed = rows + [ob(4, "gap", t=T0 + 22 * DAY)]
    est = lm.estimate(failed, T0)
    assert est["review"]["interval_days"] == 6 and est["review"]["due"] == T0 + 23 * DAY
    assert est["retention"] == "gap_observed" and "halved" in est["review"]["reason"]
    assert (est["delayed"]["a"], est["delayed"]["b"]) == (4.0, 2.0)
    est = lm.estimate(failed + [ob(5, t=T0 + 23 * DAY)], T0)       # recovery resumes from the halved interval
    assert est["review"]["interval_days"] == 12 and est["review"]["due"] == T0 + 35 * DAY and est["retention"] == "demonstrated"
    floor = lm.estimate([ob(0, t=T0), ob(1, "gap", t=T0 + 60), ob(2, "gap", t=T0 + 120)], T0)["review"]
    assert floor["interval_days"] == 1 and floor["due"] == T0 + 120 + DAY


def test_early_success_does_not_extend_the_interval_and_gap_before_success_sets_no_review():
    est = lm.estimate([ob(0, t=T0), ob(1, t=T0 + 3600)], T0)
    assert est["review"]["interval_days"] == 1 and est["review"]["due"] == T0 + DAY
    assert lm.estimate([ob(0, "gap", t=T0)], T0)["review"]["due"] is None
    uncounted = lm.estimate([ob(0, t=T0), ob(1, condition="assisted", t=T0 + 2 * DAY)], T0)
    assert uncounted["review"]["interval_days"] == 1 and uncounted["retention"] == "untested"


def test_a_first_success_after_a_gap_is_not_a_delayed_check_because_nothing_had_been_retained():
    # fail on day 0, pass twice on day 2 in two families: nothing was known on day 0, so nothing was retained
    rows = [ob(0, "gap", t=T0), ob(1, t=T0 + 2 * DAY), ob(2, t=T0 + 2 * DAY + 60)]
    first = lm.estimate(rows[:2], T0)
    assert (first["retention"], first["delayed"]["n"]) == ("untested", 0)
    assert first["review"] == {"due": T0 + 3 * DAY, "interval_days": 1, "reason": "first independent success; recheck after 1 day"}
    est = lm.estimate(rows, T0)
    assert (est["retention"], est["delayed"]["n"], est["successes"]) == ("untested", 0, 2)
    ready = lm.readiness(est)
    assert ready["state"] == "ready_to_advance" and "latest delayed check was a success" not in ready["met"]
    # the recheck a day after the first success is the first delayed check
    later = lm.estimate(rows + [ob(3, t=T0 + 3 * DAY + 60)], T0)
    assert (later["retention"], later["delayed"]["n"], lm.readiness(later)["state"]) == ("demonstrated", 1, "retained")
    # two gaps a day apart with no success say nothing about retention either
    none = lm.estimate([ob(0, "gap", t=T0), ob(1, "gap", t=T0 + 2 * DAY)], T0)
    assert (none["retention"], none["delayed"]["n"], none["successes"]) == ("untested", 0, 0)
    # a gap a day after a success is still a failed delayed check
    lost = lm.estimate([ob(0, t=T0), ob(1, "gap", t=T0 + 2 * DAY)], T0)
    assert (lost["retention"], lost["delayed"]["n"]) == ("gap_observed", 1)


def test_a_delayed_success_before_the_due_date_counts_for_retention_but_does_not_stretch_the_schedule():
    # daily successes: the longest gap ever survived is one day, so the recheck must not drift out to 30 days
    rows, seen, dues = [], [], []
    for day in range(6):
        rows.append(ob(day, t=T0 + day * DAY))
        review = lm.estimate(rows, T0)["review"]
        seen.append(review["interval_days"])
        dues.append(round((review["due"] - T0) / DAY))
    assert seen == [1, 3, 3, 3, 6, 6]
    assert dues == [1, 4, 4, 4, 10, 10]
    est = lm.estimate(rows, T0)
    assert est["retention"] == "demonstrated" and est["delayed"]["n"] == 5      # each still counts as a delayed check


# ---- robustness -------------------------------------------------------------------------

def test_rows_without_a_timestamp_are_tolerated_and_sort_first():
    rows = [ob(1, "gap", family="f", t=T0), ob(2, "success", family="f", t=None), ob(3, "success", t=None)]
    est = lm.estimate(rows, T0 + DAY)
    assert [line["obs_id"].split(":")[1] for line in est["explain"]] == ["2", "3", "1"]
    assert [line["weight"] for line in est["explain"]] == [1.0, 1.0, 0.0]      # the timed row is the family repeat
    assert (est["successes"], est["gaps"], est["days_observed"]) == (2, 0, 0)
    assert est["last_verified"] is None and est["staleness_days"] is None and est["retention"] == "untested"
    assert est["review"] == {"due": None, "interval_days": 1, "reason": "first independent success; recheck after 1 day"}
    # the first timed counted success gives the pending review a date; it is not a delayed check
    est = lm.estimate(rows + [ob(4, t=T0 + 5 * DAY)], T0 + 6 * DAY)
    assert est["review"]["due"] == T0 + 6 * DAY and est["delayed"]["n"] == 0
    assert (est["last_verified"], est["staleness_days"], est["days_observed"]) == (T0 + 5 * DAY, 1.0, 1)


def test_voided_row_is_excluded_and_listed():
    rows = [ob(1), ob(2, voided=True, t=T0 + 60), ob(3, family="fam:2", t=T0 + 120)]
    est = lm.estimate(rows, T0)
    assert (est["successes"], est["n_effective"], est["tallies"]["voided"]) == (2, 2, 1)
    assert est["explain"][1] == {"obs_id": "demo:2:s.one:overall:", "created": T0 + 60, "outcome": "success",
                                 "condition": "independent_unfamiliar", "weight": 0.0, "reason": "disputed or voided"}
    assert est["explain"][2]["weight"] == 1.0                      # the voided row did not use up family fam:2


def test_replay_is_byte_identical_and_json_serialisable():
    rows = seq("SGSSG", step=DAY * 1.5) + [ob(9, "unknown", t=None), ob(10, condition="homework", t=T0 + 7)]
    first = json.dumps(lm.estimate(rows, T0 + 30 * DAY), sort_keys=True)
    assert first == json.dumps(lm.estimate(list(rows), T0 + 30 * DAY), sort_keys=True)
    as_dicts = [{k: getattr(r, k) for k in r.__dataclass_fields__} for r in rows]
    assert first == json.dumps(lm.estimate(as_dicts, T0 + 30 * DAY), sort_keys=True)
    assert first == json.dumps(lm.estimate(sorted(rows, key=lambda r: r.created or 0), T0 + 30 * DAY), sort_keys=True)
    assert json.loads(first)["calibrated"] is False
    expected = {"skill_id", "dimension", "model_version", "calibrated", "a", "b", "mean", "lo", "hi", "n_effective",
                "successes", "gaps", "tallies", "families", "days_observed", "levels", "graders", "evidence", "stability",
                "reversals", "last_outcome", "last_verified", "staleness_days", "delayed", "retention", "review",
                "explain", "assumptions"}
    assert expected <= set(json.loads(first))
    assert set(json.loads(first)["tallies"]) == {"assisted_success", "assisted_gap", "repeat_success", "repeat_gap", "unknown", "voided"}


def test_estimate_all_groups_by_skill_and_dimension():
    rows = [ob(1), ob(1, "gap", dimension="notation"), ob(2, skill="s.two", t=T0 + 1), ob(3, "gap", t=T0 + 2)]
    every = lm.estimate_all(rows, T0)
    assert list(every) == [("s.one", "overall"), ("s.one", "notation"), ("s.two", "overall")]
    assert (every[("s.one", "overall")]["successes"], every[("s.one", "overall")]["gaps"]) == (1, 1)
    assert every[("s.one", "notation")]["gaps"] == 1 and every[("s.two", "overall")]["skill_id"] == "s.two"
    assert every[("s.one", "notation")] == lm.estimate(rows, T0, skill_id="s.one", dimension="notation")
    with pytest.raises(ValueError):
        lm.estimate(rows, T0)                                      # mixed input must say which pair it wants
    empty = lm.estimate(rows, T0, skill_id="s.none", dimension="overall")
    assert (empty["skill_id"], empty["dimension"], empty["n_effective"]) == ("s.none", "overall", 0)


# ---- readiness --------------------------------------------------------------------------

def test_readiness_names_the_unmet_clauses():
    one = lm.readiness(lm.estimate(seq("S"), T0))
    assert one["state"] == "not_ready" and one["rule"] == "readiness-1" and one["provisional"] is True
    assert one["unmet"] == ["needs a second independent success", "needs a second task family"]
    assert "latest counted outcome is a success" in one["met"]
    two = lm.readiness(lm.estimate(seq("SS"), T0))
    assert (two["state"], two["unmet"]) == ("ready_to_advance", [])
    assert lm.readiness(lm.estimate(seq("SSG"), T0))["unmet"] == ["latest counted outcome is a gap"]
    assert lm.readiness(lm.estimate(seq("SGSGS"), T0))["unmet"] == ["recent outcomes are inconsistent"]
    assert lm.readiness(lm.estimate(seq("G"), T0))["state"] == "not_ready"
    repeated = lm.estimate([ob(1, family="f"), ob(2, family="f", t=T0 + 60)], T0)
    assert lm.readiness(repeated)["state"] == "not_ready"          # the same family twice is one observation


def test_readiness_is_blocked_by_a_channel_gap_and_retained_needs_a_delayed_success():
    est = lm.estimate(seq("SS"), T0)
    notation_gap = lm.estimate([ob(1, "gap", dimension="notation")], T0)
    for channels in ({"notation": notation_gap, "conceptual": lm.estimate([], T0)}, {"notation": "gap", "conceptual": "success"}):
        blocked = lm.readiness(est, channels)
        assert blocked["state"] == "not_ready" and blocked["unmet"] == ["latest counted outcome is a gap in: notation"]
    assert lm.readiness(est, {"notation": "success", "conceptual": None})["state"] == "ready_to_advance"
    kept = lm.estimate([ob(1), ob(2, t=T0 + DAY)], T0)
    assert lm.readiness(kept)["state"] == "retained" and "latest delayed check was a success" in lm.readiness(kept)["met"]
    slipped = [ob(1), ob(2, "gap", t=T0 + 2 * DAY)] + [ob(3 + i, t=T0 + 2 * DAY + 60 + i) for i in range(3)]
    assert lm.readiness(lm.estimate(slipped, T0))["unmet"] == ["recent outcomes are inconsistent"]
    lost = lm.estimate(slipped + [ob(10 + i, t=T0 + 2 * DAY + 600 + i) for i in range(3)], T0)   # the slip left the window
    assert lost["retention"] == "gap_observed" and lm.readiness(lost)["state"] == "ready_to_advance"

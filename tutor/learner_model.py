"""Provisional Bayesian learner model: a pure replay of ledger observations.

No database, no clock, stdlib only. Every estimate is recomputed from the observations
it is given, so nothing here is stored except the `prior` the ledger copies onto each
row. Weights are 0 or 1 and are decided by application-assigned fields (condition,
family, outcome), never by a model's opinion of the learner.

Observations may be ledger.Observation objects or plain dicts with the same keys.
"""
import math

MODEL_VERSION = "beta-1"
PRIOR = (1.0, 1.0)
MIN_EFFECTIVE = 3
DELAY_SECONDS = 86400
STABILITY_WINDOW = 6
ESTABLISHED = 6
MAX_INTERVAL_DAYS = 30
READINESS_RULE = "readiness-1"
LEVELS = ("entrance", "standard", "harder")
GRADER_KINDS = ("deterministic", "ai_single", "ai_double", "human")
DISCLAIMER = "Provisional practice-planning estimate; not a prediction of exam performance"
ASSUMPTIONS = (
    DISCLAIMER + ".",
    "Uncalibrated: no measurement of predictive accuracy exists for this learner.",
    "Starts from a uniform Beta(1,1) prior for every skill and dimension.",
    "Only independent work on an unfamiliar task counts; assisted, guided, homework and repeated work add nothing.",
    "At most one observation per task family counts, so resubmissions and near-copies are not treated as new evidence.",
    "Uncertain or missing grades and disputed observations add nothing in either direction.",
    "Counted observations are weighted equally: no item difficulty, slip, guess or forgetting parameter is fitted.",
    "Most grades come from an AI grader and are provisional observations, not verified facts.",
    "Retention is judged only from counted checks that follow an earlier counted success and come at least one day after the previous counted result.",
    "The review interval grows only when a delayed check is passed on or after the day it was due; an early success leaves the schedule as it was.",
    "The 95% range is an equal-tailed Beta interval; it reflects how little evidence there is, not grading error.",
)


def _g(obs, key, default=None):
    return obs.get(key, default) if isinstance(obs, dict) else getattr(obs, key, default)


def _betacf(a, b, x):
    """Continued fraction for the incomplete beta function (modified Lentz)."""
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 1000):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-15:
            break
    return h


def beta_cdf(a, b, x):
    """Regularized incomplete beta I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def _quantile(a, b, p):
    lo, hi = 0.0, 1.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if mid == lo or mid == hi:
            break
        if beta_cdf(a, b, mid) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def beta_interval(a, b, mass=0.95):
    """Exact equal-tailed interval of Beta(a, b): each tail holds (1 - mass) / 2."""
    if not (a > 0 and b > 0 and 0 < mass < 1):
        raise ValueError("beta_interval needs a > 0, b > 0 and 0 < mass < 1")
    tail = (1.0 - mass) / 2.0
    return _quantile(a, b, tail), _quantile(a, b, 1.0 - tail)


def weight(obs, counted_families):
    """(0 or 1, reason). counted_families holds the families already counted for this skill and dimension."""
    if _g(obs, "voided"):
        return 0.0, "disputed or voided"
    if _g(obs, "outcome") not in ("success", "gap"):
        return 0.0, "not assessed or grade uncertain"
    condition = _g(obs, "condition")
    if condition != "independent_unfamiliar":
        return 0.0, "%s: not independent evidence" % condition
    family = _g(obs, "family")
    if family in counted_families or (_g(obs, "dimension"), family) in counted_families:
        return 0.0, "repeat of a task family already counted"
    return 1.0, "independent, new task family"


def _r(value):
    return round(value, 6)


def _beta(successes, gaps):
    a, b = PRIOR[0] + successes, PRIOR[1] + gaps
    lo, hi = beta_interval(a, b)
    return a, b, _r(a / (a + b)), _r(lo), _r(hi)


def _ordered(observations):
    return sorted(observations, key=lambda o: _g(o, "created") or 0)     # stable: unknown times first, ledger order kept


def estimate(observations, now, *, skill_id=None, dimension=None):
    """Estimate for one (skill, dimension). Mixed input needs skill_id and dimension to say which one."""
    rows = [o for o in observations if (skill_id is None or _g(o, "skill_id") == skill_id)
            and (dimension is None or _g(o, "dimension") == dimension)]
    keys = {(_g(o, "skill_id"), _g(o, "dimension")) for o in rows}
    if len(keys) > 1:
        raise ValueError("estimate() takes one (skill, dimension); use estimate_all() or pass skill_id and dimension")
    if keys:
        skill_id, dimension = next(iter(keys))
    counted, success_families, outcomes, days = set(), set(), [], set()
    successes = gaps = delayed_s = delayed_g = 0
    tallies = dict.fromkeys(("assisted_success", "assisted_gap", "repeat_success", "repeat_gap", "unknown", "voided"), 0)
    levels = {level: {"s": 0, "g": 0} for level in LEVELS}
    graders = dict.fromkeys(GRADER_KINDS, 0)
    last_verified = last_delayed = interval = due = None
    review_reason = "no independent success yet"
    explain = []
    for o in _ordered(rows):
        w, reason = weight(o, counted)
        outcome, condition, t = _g(o, "outcome"), _g(o, "condition"), _g(o, "created")
        explain.append({"obs_id": _g(o, "obs_id"), "created": t, "outcome": outcome, "condition": condition,
                        "weight": w, "reason": reason})
        if not w:
            if _g(o, "voided"):
                tallies["voided"] += 1
            elif outcome not in ("success", "gap"):
                tallies["unknown"] += 1
            else:
                kind = "repeat" if condition in ("independent_unfamiliar", "independent_repeat") else "assisted"
                tallies["%s_%s" % (kind, outcome)] += 1
            continue
        good = outcome == "success"
        # Nothing can have been retained before a first success: a check is delayed only once one exists.
        delayed = bool(successes) and t is not None and last_verified is not None and t >= last_verified + DELAY_SECONDS
        counted.add(_g(o, "family"))
        outcomes.append(outcome)
        level = _g(o, "level") or "standard"
        levels.setdefault(level, {"s": 0, "g": 0})["s" if good else "g"] += 1
        grader = _g(o, "grader")
        graders[grader] = graders.get(grader, 0) + 1
        if t is not None:
            days.add(int(t // 86400))
        if delayed:
            last_delayed = outcome
            delayed_s, delayed_g = delayed_s + good, delayed_g + (not good)
        if good:
            success_families.add(_g(o, "family"))
            if not successes:
                interval, due = 1, None if t is None else t + 86400
                review_reason = "first independent success; recheck after 1 day"
            elif delayed and (due is None or t >= due):
                # Passing a check before it was due shows nothing about a longer gap, so the schedule stays.
                interval = min(MAX_INTERVAL_DAYS, max(3, 2 * interval))
                due = t + interval * 86400
                review_reason = "delayed check passed; next recheck in %d days" % interval
            elif due is None and t is not None:
                due = t + interval * 86400
            successes += 1
        else:
            if successes:
                interval = max(1, interval // 2)
                due = due if t is None else t + 86400
                review_reason = "gap after an earlier success; interval halved, recheck after 1 day"
            gaps += 1
        if t is not None:
            last_verified = t
    n = successes + gaps
    a, b, mean, lo, hi = _beta(successes, gaps)
    da, db, dmean, dlo, dhi = _beta(delayed_s, delayed_g)
    window = outcomes[-STABILITY_WINDOW:]
    reversals = sum(1 for x, y in zip(window, window[1:]) if x != y)
    return {
        "skill_id": skill_id, "dimension": dimension, "model_version": MODEL_VERSION, "calibrated": False,
        "a": a, "b": b, "mean": mean, "lo": lo, "hi": hi, "n_effective": n, "successes": successes, "gaps": gaps,
        "tallies": tallies, "families": len(counted), "success_families": len(success_families), "days_observed": len(days),
        "levels": levels, "graders": graders,
        "evidence": "none" if n == 0 else "thin" if n < MIN_EFFECTIVE else "moderate" if n < ESTABLISHED else "established",
        "stability": "insufficient" if n < MIN_EFFECTIVE else "inconsistent" if n >= 4 and reversals >= 2 else "consistent",
        "reversals": reversals, "last_outcome": outcomes[-1] if outcomes else None, "last_verified": last_verified,
        "staleness_days": None if last_verified is None else round(max(0.0, now - last_verified) / 86400, 2),
        "delayed": {"a": da, "b": db, "mean": dmean, "lo": dlo, "hi": dhi, "n": delayed_s + delayed_g},
        "retention": "untested" if last_delayed is None else "demonstrated" if last_delayed == "success" else "gap_observed",
        "review": {"due": due, "interval_days": interval, "reason": review_reason},
        "explain": explain, "assumptions": list(ASSUMPTIONS), "disclaimer": DISCLAIMER,
    }


def estimate_all(observations, now):
    """{(skill_id, dimension): estimate} for every pair present, in first-seen order."""
    groups = {}
    for o in observations:
        groups.setdefault((_g(o, "skill_id"), _g(o, "dimension")), []).append(o)
    return {key: estimate(rows, now) for key, rows in groups.items()}


def readiness(est, channels=None):
    """Labelled advisory rule. channels maps a dimension to its estimate or to its last counted outcome."""
    met, unmet = [], []

    def clause(ok, yes, no):
        (met if ok else unmet).append(yes if ok else no)

    clause(est["successes"] >= 2, "at least 2 independent successes", "needs a second independent success")
    clause(est.get("success_families", est["successes"]) >= 2, "successes in at least 2 task families", "needs a second task family")
    clause(est["last_outcome"] == "success", "latest counted outcome is a success",
           "latest counted outcome is a gap" if est["last_outcome"] else "no counted outcome yet")
    clause(est["stability"] != "inconsistent", "recent outcomes are not inconsistent", "recent outcomes are inconsistent")
    failing = sorted(name for name, value in (channels or {}).items()
                     if (value.get("last_outcome") if isinstance(value, dict) else value) == "gap")
    clause(not failing, "no dimension's latest counted outcome is a gap",
           "latest counted outcome is a gap in: " + ", ".join(failing))
    if est["n_effective"] == 0:
        state = "unassessed"
    elif unmet:
        state = "not_ready"
    elif est["retention"] == "demonstrated":
        state = "retained"
        met.append("latest delayed check was a success")
    else:
        state = "ready_to_advance"
    return {"state": state, "met": met, "unmet": unmet, "rule": READINESS_RULE, "provisional": True}

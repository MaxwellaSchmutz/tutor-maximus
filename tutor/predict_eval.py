"""Prequential check of the learner model's predictions against simple baselines.

Pure: no database, no clock, no network. Every counted observation (weight 1 under the
beta-1 rule) is predicted from the counted observations before it in the same
(skill, dimension) stream, then scored. Nothing here is fitted, and nothing here claims
the estimates are calibrated: below MIN_SCORED predictions the report carries no scores.

beta_recency_shadow is a shadow predictor. Its discount is an unfitted constant; it is
never shown to a learner and is promotable only if it beats plain Beta on Brier score
with at least MIN_SCORED scored predictions.
"""
import math
from types import SimpleNamespace

from .learner_model import DISCLAIMER, weight

MIN_SCORED = 20
SHADOW_DISCOUNT = 0.8


def fixed_half(history):
    return 0.5


def running_rate(history):
    return sum(history) / len(history) if history else 0.5


def last_outcome(history):
    return float(history[-1]) if history else 0.5


def beta(history):
    return (1 + sum(history)) / (2 + len(history))


def beta_recency_shadow(history):
    n = len(history)
    a = 1 + sum(SHADOW_DISCOUNT ** (n - 1 - i) for i, y in enumerate(history) if y)
    b = 1 + sum(SHADOW_DISCOUNT ** (n - 1 - i) for i, y in enumerate(history) if not y)
    return a / (a + b)


def bkt_fixed(history, known=0.5, learn=0.1, slip=0.1, guess=0.1):
    """Two-state knowledge tracing with stated, unfitted constants (update as in CAHLR/OATutor, MIT). Scored here only."""
    for y in history:
        right = known * (1 - slip) + (1 - known) * guess
        known = known * (1 - slip) / right if y else known * slip / (1 - right)
        known += (1 - known) * learn
    return known * (1 - slip) + (1 - known) * guess


# name -> function of the earlier counted outcomes (1 success, 0 gap; oldest first) -> P(success)
PREDICTORS = {
    "fixed_half": fixed_half,
    "running_rate": running_rate,
    "last_outcome": last_outcome,
    "beta": beta,
    "beta_recency_shadow": beta_recency_shadow,
    "bkt_fixed": bkt_fixed,
}


def replay(observations, predictors=None):
    """Per counted observation: {'obs_id', 'y', 'q': {name: p}}, each p made before y was seen.

    Observations are ledger.Observation objects (or dicts with the same keys). Unknown
    timestamps sort first, as in ledger.observations; ties keep the given order.
    """
    predictors = PREDICTORS if predictors is None else predictors
    rows = [SimpleNamespace(**o) if isinstance(o, dict) else o for o in observations]
    rows = sorted(rows, key=lambda o: getattr(o, "created", None) or 0)
    history, counted, out = {}, {}, []
    for o in rows:
        key = (o.skill_id, o.dimension)
        families = counted.setdefault(key, set())
        if weight(o, families)[0] <= 0:
            continue
        seen = history.setdefault(key, [])
        y = 1 if o.outcome == "success" else 0
        out.append({"obs_id": o.obs_id, "y": y, "q": {name: float(f(list(seen))) for name, f in predictors.items()}})
        seen.append(y)
        families.add(o.family)
    return out


def brier(pairs):
    """Mean squared error over (p, y) pairs; lower is better, 0.25 is a constant 0.5."""
    pairs = list(pairs)
    if not pairs:
        raise ValueError("no scored predictions")
    return sum((p - y) ** 2 for p, y in pairs) / len(pairs)


def log_loss(pairs, eps=1e-6):
    """Mean negative log likelihood over (p, y) pairs, with p clamped to [eps, 1 - eps]."""
    pairs = list(pairs)
    if not pairs:
        raise ValueError("no scored predictions")
    total = 0.0
    for p, y in pairs:
        p = min(1 - eps, max(eps, p))
        total -= math.log(p if y else 1 - p)
    return total / len(pairs)


def report(observations):
    """Aggregates only: no observation ids, quotes or reasons leave this function."""
    scored = replay(observations)
    names = list(PREDICTORS)
    n = len(scored)
    out = {"n": n, "min_scored": MIN_SCORED, "insufficient_data": n < MIN_SCORED, "scores": None,
           "predictors": names, "shadow_beats_beta": None, "calibrated": False}
    if n < MIN_SCORED:
        out["note"] = f"{n} scored prediction{'' if n == 1 else 's'}; at least {MIN_SCORED} are needed before any score is reported. {DISCLAIMER}."
        return out
    out["scores"] = {name: {"brier": brier((row["q"][name], row["y"]) for row in scored),
                            "log_loss": log_loss((row["q"][name], row["y"]) for row in scored)} for name in names}
    out["shadow_beats_beta"] = out["scores"]["beta_recency_shadow"]["brier"] < out["scores"]["beta"]["brier"]
    out["note"] = f"{n} scored predictions from one learner, each made before its outcome was seen. Lower is better; a constant 0.5 scores Brier 0.25. {DISCLAIMER}."
    return out

"""When to teach, when to test again and when to change course, read from the counted outcomes.

Pure: no database, clock, network or model call. The displayed estimate (learner_model, Beta)
weighs every counted answer alike, so it cannot follow someone who is learning. The choice
between a lesson and another exercise needs a view of the present, so it uses the same Beta
update with older answers discounted. This view decides only what happens next. It is never
shown as an ability, stored as evidence or used for readiness.
"""
from .learner_model import beta_cdf

DISCOUNT = 0.8          # weight of each counted answer relative to the one after it
CAN_DO = 0.5            # the success rate below which another attempt is unlikely to help by itself
TEACH_BELOW = 0.4       # teach when the chance of being above CAN_DO is under this
LIMIT = 3               # counted gaps in a row on one skill before something else comes first
CONFIDENCE = {"guessing": 0.25, "unsure": 0.5, "fairly": 0.75, "certain": 0.95}
MIN_PAIRS = 20          # answers with a stated confidence before calibration is shown


def outcomes(est):
    """Counted outcomes, oldest first: True for a success, False for a gap."""
    return [line["outcome"] == "success" for line in (est or {}).get("explain") or [] if line.get("weight")]


def chance(est):
    """Probability that the present success rate is above CAN_DO. 0.5 with no evidence."""
    a = b = 1.0
    for good in outcomes(est):
        a, b = 1 + DISCOUNT * (a - 1) + good, 1 + DISCOUNT * (b - 1) + (not good)
    return 1 - beta_cdf(a, b, CAN_DO)


def gaps_in_a_row(est):
    n = 0
    for good in reversed(outcomes(est)):
        if good:
            break
        n += 1
    return n


def stage(est):
    """'teach', 'recheck' (a gap that may be a slip), 'practise' or 'unknown' for one skill."""
    seen = outcomes(est)
    if not seen:
        return "unknown"
    if seen[-1]:
        return "practise"
    return "teach" if chance(est) < TEACH_BELOW else "recheck"


def strip(est):
    """The evidence in order for display: s counted success, g counted gap, n recorded but not counted."""
    return ["n" if not line.get("weight") else "s" if line["outcome"] == "success" else "g" for line in (est or {}).get("explain") or []]


def calibration(pairs):
    """Stated confidence against results, from (confidence, succeeded) pairs; None until there are enough."""
    pairs = [(c, bool(y)) for c, y in pairs if c in CONFIDENCE]
    if len(pairs) < MIN_PAIRS:
        return None
    return [dict(confidence=name, answers=len(got), right=sum(got)) for name in CONFIDENCE
            if (got := [y for c, y in pairs if c == name])]

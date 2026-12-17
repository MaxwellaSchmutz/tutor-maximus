# Learner model (`beta-1`)

Code: [tutor/learner_model.py](../tutor/learner_model.py). Input: the evidence ledger. Nothing is stored; every estimate is a replay, so the same rows always give the same numbers.

## Quantity

For each skill and each dimension (conceptual, procedural, notation, communication), θ is the chance the learner succeeds on a first attempt, without help, at a task family not seen before.

## Weight rule

Each observation weighs 0 or 1. First match wins:

1. voided: 0
2. outcome `unknown`: 0
3. condition is not `independent_unfamiliar` (assisted, guided, homework, repeat): 0
4. this task family already counted for this skill and dimension: 0
5. otherwise: 1

Condition, family and outcome are set by application code. An unaided first answer on a new task counts whether right or wrong.

## Posterior

Prior Beta(1,1). With s counted successes and g counted gaps the posterior is Beta(1+s, 1+g), mean (1+s)/(2+s+g). The range is the exact equal-tailed 95% interval.

| Counted | Posterior | Mean | 95% interval |
|---|---|---|---|
| none | Beta(1,1) | 0.500 | 0.025 to 0.975 |
| 1 success | Beta(2,1) | 0.667 | 0.158 to 0.987 |
| 3 successes | Beta(4,1) | 0.800 | 0.398 to 0.994 |
| 2 successes, 1 gap | Beta(3,2) | 0.600 | 0.194 to 0.932 |
| 6 successes | Beta(7,1) | 0.875 | 0.590 to 0.996 |

Evidence label: `none` (0 counted), `thin` (1-2), `moderate` (3-5), `established` (6+). Below three counted observations the interface shows "not enough evidence yet" and no number.

## Stability

Separate from interval width. Over the last six counted outcomes: `insufficient` below three counted; `inconsistent` with at least four counted and at least two reversals; otherwise `consistent`.

## Retention

A counted observation is "delayed" when an earlier counted success exists and it comes at least one day after the previous counted observation. Delayed outcomes feed a second Beta(1,1). Label: `untested`, `demonstrated`, or `gap_observed`. The main mean is never lowered just because time passed.

## Review interval

- First counted success: 1 day.
- Delayed success on or after the due date: `min(30, max(3, 2 × interval))`, giving 1, 3, 6, 12, 24, 30.
- Delayed success before the due date: schedule unchanged.
- Counted gap after a success: interval halved (minimum 1), due in 1 day.

## Teach or test (`tutor/pacing.py`)

The estimate above weighs old and new answers alike, so it cannot follow someone who is learning. The choice between a lesson and another exercise uses the same update with older answers discounted: before each counted answer, a and b keep 0.8 of what they had above 1. Let p be the chance that the present success rate is above 0.5.

| Counted answers | p | Next |
|---|---|---|
| gap | 0.25 | teach |
| success, gap | 0.45 | recheck |
| three successes, gap | 0.68 | recheck |
| success, gap, gap | 0.27 | teach |
| gap, gap, success | 0.41 | practise |

The rule: latest counted answer a gap and p < 0.4 means teach. This value is never shown, stored or used for readiness. The constants are judgements, not fitted.

Learners can also say how sure they are. That chooses the kind of lesson (a sure gap is set against the correct idea) and, after 20 answers, is shown beside the results. It never changes an estimate.

## Readiness (`readiness-1`, advisory)

`ready_to_advance` needs all of: two counted successes; in two task families; latest counted outcome a success; not `inconsistent`; no dimension whose latest counted outcome is a gap. `retained` also needs the latest delayed outcome to be a success.

## Assumptions

- Uncalibrated, and not a prediction of exam performance.
- The uniform prior is a statement of ignorance.
- Counted observations weigh equally. No difficulty, slip, guess or forgetting parameter is fitted.
- Outcomes are treated as exchangeable and θ as fixed, although practice is meant to change it.
- Most grades come from an AI grader. The range does not include grading error.

## Not adopted

- **BKT**: four parameters per skill cannot be identified from one learner and a few observations. A version with fixed values is scored beside the others in `predict_eval.py` and decides nothing.
- **IRT**: each generated task is answered once by one person, so difficulty cannot be estimated. Outcomes are tallied by level instead.
- **A fitted forgetting curve**: no recall-at-lag data exists to fit a half-life.

[tutor/predict_eval.py](../tutor/predict_eval.py) scores the Beta mean against three baselines (constant 0.5, running rate, last outcome) and a recency-discounted Beta that is never shown. It reports nothing below 20 scored predictions.

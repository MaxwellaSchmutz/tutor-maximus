# Bayesian learning models for Tutor Maximus

The Python tutor needs to choose what to ask next when a learner can design an algorithm but has difficulty expressing it in Python. The proof tutor needs evidence of independent transfer and retention. Both decisions benefit from a prediction with a clearly defined outcome and an inspectable record of the work behind it.

## What the code estimates

Both tutors use one model, `beta-1`, in [tutor/learner_model.py](../tutor/learner_model.py). Its only input is the append-only evidence ledger ([tutor/ledger.py](../tutor/ledger.py)). Nothing is stored: every estimate is recomputed by replaying the ledger, so the same rows always give the same numbers.

### The quantity

For one skill, and separately for each of four dimensions of that skill (conceptual, procedural, notation, communication), let θ be the chance that the learner succeeds on a first attempt, without help, at a task of a family not seen before. The model's belief about θ is a Beta distribution.

### The weight rule

Each ledger observation has a weight of 0 or 1. The first matching rule decides:

1. disputed or voided: 0
2. the outcome is `unknown` (not assessed, or the grade was uncertain): 0
3. the condition is anything other than `independent_unfamiliar` (assisted, guided, homework, or a repeat): 0
4. an observation of the same task family has already been counted for this skill and dimension: 0
5. otherwise: 1

The fields these rules read (condition, family, outcome) are set by application code, never by a model's opinion of the learner. The family of a generated proof-tutor question is the digest of its own wording, not the label its generator returned. The condition is decided from facts known before grading: an unaided first answer on a task verified as new counts whether it was right or wrong, because counting only the right ones would let an estimate rise and never fall. Rule 4 is a cap on correlated evidence: a resubmission or a near copy of a task adds nothing.

### The posterior and its interval

The prior is Beta(1,1), uniform on [0,1]. With s counted successes and g counted gaps the posterior is Beta(1+s, 1+g), with mean (1+s)/(2+s+g). The reported range is the exact equal-tailed 95% interval: the 2.5% and 97.5% quantiles of that Beta, computed from the regularized incomplete beta function (a continued fraction, inverted by bisection; standard library only).

| Counted evidence | Posterior | Mean | 95% interval |
| --- | --- | --- | --- |
| none | Beta(1,1) | 0.500 | 0.025 to 0.975 |
| 1 success | Beta(2,1) | 0.667 | 0.158 to 0.987 |
| 1 gap | Beta(1,2) | 0.333 | 0.013 to 0.842 |
| 3 successes | Beta(4,1) | 0.800 | 0.398 to 0.994 |
| 2 successes, 1 gap | Beta(3,2) | 0.600 | 0.194 to 0.932 |
| 6 successes | Beta(7,1) | 0.875 | 0.590 to 0.996 |

These rows are arithmetic, not data. They show how wide the range stays: after three unaided successes in three different task families the lower bound is still below 0.4. For that reason the interface shows "not enough evidence yet" and no point value below three counted observations. The evidence label is `none` at 0 counted observations, `thin` at 1 or 2, `moderate` at 3 to 5 and `established` from 6.

### Stability

Stability is reported separately from the width of the interval, because the two answer different questions. Among the last six counted outcomes, a reversal is a success followed by a gap or a gap followed by a success. The label is `insufficient` below three counted observations, `inconsistent` with at least four counted observations and at least two reversals, and `consistent` otherwise. Alternating results and a long run of successes can have similar means; only one of them is stable.

### Difficulty

No difficulty parameter exists. Counted outcomes are tallied by level (`entrance`, `standard`, `harder`) and by grader kind, and the tallies are reported beside the estimate. They do not change it.

### The delayed estimate of retention

A counted observation is "delayed" when an earlier counted success exists for the same skill and dimension and it comes at least one day (86,400 seconds) after the previous counted observation. Before a first success nothing can have been retained, so a success a day after a gap is a first success and not a delayed check. Delayed outcomes feed a second Beta, also from a Beta(1,1) prior, kept apart from the main one. The retention label follows the latest delayed outcome: `untested` when there is none, `demonstrated` after a delayed success, `gap_observed` after a delayed gap.

The main mean is never lowered because time has passed. Elapsed time is reported as `staleness_days` and acts only through the review schedule.

### The review interval

The interval is a deterministic rule replayed from the same counted observations:

- The first counted success sets the interval to 1 day and the review due one day later.
- A delayed counted success on or after the day the review was due sets the interval to min(30, max(3, 2 × interval)) days and the review due that many days later. Successive reviews passed when due therefore give 1, 3, 6, 12, 24, 30, 30. A delayed success before the due date still counts for retention and leaves the schedule as it was: passing early shows nothing about a longer gap, so daily successes give 1, 3, 3, 3, 6, 6 and not a 30-day interval after a week.
- A counted success that is not delayed leaves the interval as it was.
- A counted gap after an earlier success halves the interval (never below 1) and sets the review due one day later.

The goal loop keeps its own schedule in `goal_model` with the same doubling and halving, and chat episodes keep theirs. The progress panel lists a review as due when any of the three says so.

### Readiness

`readiness-1` is an advisory rule over the estimate. A skill is `ready_to_advance` when all of these hold: at least two counted successes; successes in at least two task families; the latest counted outcome is a success; stability is not `inconsistent`; no dimension's latest counted outcome is a gap. It is `retained` when, in addition, the latest delayed outcome is a success. It is `unassessed` with no counted observation and `not_ready` otherwise, with the failing clauses named. The Math 290 goal loop's own exit gate is unchanged and is shown beside this rule; see [ARCHITECTURE.md](ARCHITECTURE.md).

## Assumptions

The code carries these as `learner_model.ASSUMPTIONS` and returns them with every explanation:

- The estimate is a provisional aid to planning practice. It is not a prediction of exam performance.
- It is uncalibrated: no measurement of predictive accuracy exists for this learner.
- Every skill and dimension starts from a uniform prior, which is a statement of ignorance and not an estimate of anyone's ability.
- Only independent work on an unfamiliar task counts. Helped, guided, homework and repeated work adds nothing in either direction.
- At most one observation per task family counts.
- Uncertain or missing grades and disputed observations add nothing.
- Counted observations are weighted equally. No item difficulty, slip, guess or forgetting parameter is fitted.
- Most grades come from an AI grader and are provisional observations, not verified facts.
- Retention is judged only from counted checks that follow an earlier counted success and come at least one day after the previous counted result.
- The review interval grows only when a delayed check is passed on or after the day it was due.
- The 95% range reflects how little evidence there is. It does not include grading error.

Three further assumptions are built into the Beta-binomial form itself. Counted outcomes are treated as exchangeable given θ, so order does not change the mean. θ is treated as fixed over the history, although the whole purpose of practice is to change it. And task families are treated as comparable. Each is a simplification, and each is a reason to read the range as a floor on the real uncertainty.

## Why BKT, IRT and a forgetting curve were not adopted

Each of these is a reasonable model with the right data. This product does not have that data: one learner, and a handful of counted observations per skill.

- **Bayesian knowledge tracing.** BKT needs a prior, a learning rate, a guess rate and a slip rate per skill. With one learner and a few observations per skill these four are not identifiable: different combinations predict the same short sequence. Using textbook defaults would present invented numbers as inference.
- **Item response theory.** Separating learner ability from item difficulty needs the same items answered by several learners, or several comparable items answered by one. Here each generated task is answered once by one person, so difficulty cannot be estimated. Difficulty is handled by tallying outcomes per level instead.
- **A forgetting curve on the mean.** Half-life regression needs repeated recalls at measured lags to fit a half-life. None exist. An unfitted curve would lower the estimate with the passage of time and with no observation to support the change. Retention is instead a separate tally that moves only when a delayed check is actually graded.

What was adopted beyond a plain success count is conjugate or rule-level and needs no fitting: the 0 or 1 weights, the one-per-family cap, per-dimension Betas, the exact interval, the stability label, the level tallies, the delayed Beta and the review rule.

One candidate runs in shadow only. [tutor/predict_eval.py](../tutor/predict_eval.py) scores a recency-discounted Beta (discount 0.8, an unfitted constant) beside the plain Beta and three baselines. It is never shown to a learner, and it is a candidate for promotion only if it beats the plain Beta on Brier score over at least 20 scored predictions.

## What has been validated and what has not

Validated: the arithmetic and the rules. Tests with a scripted fake model and a simulated clock check the interval against closed forms, the weight rules in order, the family cap, the stability labels, the delayed tally, the interval sequence, the halving on a failed delayed check, and that a replay is byte-identical. The stored prior on each ledger row is checked against a replay.

Not validated: everything about real learning. No learning outcome has been measured. No prediction has been scored against real held-out work; `scripts/eval_predictions.py` reports `insufficient_data` until a database holds at least 20 scored predictions. Grades are fallible AI observations and no sample has been compared with human grading. The review intervals are a rule of thumb that has only been exercised with simulated time. All of this is for one learner. [RELIABILITY.md](RELIABILITY.md) lists the checks one by one.

The sections below are the background research that informed these choices. They describe candidate models and a validation plan; they are not descriptions of the code.

## Models worth comparing

| Model | Quantity estimated | Data required and decision in this tutor |
| --- | --- | --- |
| Independent Beta–Bernoulli | Per-skill observed success rate | Simple reproducible baseline for a single learner. Equally weights old and recent work. Accumulates certainty even when task mix changes. |
| Bayesian knowledge tracing (BKT) | Hidden learned state of an individual skill over opportunities | Use when repeated, attributable observations exist. Fit gain, guess, slip and prior knowledge with shared constraints. A wrong answer can be a slip. A correct answer can be a guess. The original programming tutor traced explicit production rules. [Corbett and Anderson](https://doi.org/10.1007/BF01099821) |
| Contextual BKT | Slip and guess vary with interaction evidence | Consider when hints, guessing and task forms reliably produce different response processes. Context predictions must use only information available at prediction time. [Baker, Corbett and Aleven](https://www.cs.cmu.edu/~rsbaker/EDMGuessSlip2008P.pdf) |
| Hierarchical item response theory | Probability of correctness given learner ability and item difficulty | A Rasch baseline uses logit P(correct) = ability − difficulty. Shared anchors and overlapping item assignments are needed to compare learners or calibrate generated item families. Hierarchical priors partially pool sparse estimates. Fix the location scale. A single learner answering a unique item once provides too little evidence to learn both its difficulty and the learner's ability. [Stan Development Team](https://mc-stan.org/docs/2_26/stan-users-guide/item-response-models-section.html) |
| Performance Factors Analysis | Probability of a future correct response conditional on prior successes and failures for the required skills | Fit a logistic intercept and skill-specific coefficients on prior success and failure counts. A compact multi-skill benchmark useful if a larger longitudinal sample becomes available. [Pavlik, Cen and Koedinger](https://pact.cs.cmu.edu/koedinger/pubs/AIED%202009%20final%20Pavlik%20Cen%20Keodinger%20corrected.pdf) |
| Half-life regression | Probability of recall after an elapsed interval | A candidate scheduling baseline uses p = 2^(−Δ/h), with elapsed time Δ and estimated half-life h. The original study concerned language learning. Transfer to proof construction or writing Python requires delayed task data from this tutor. [Settles and Meeder](https://aclanthology.org/P16-1174/) |
| Deep knowledge tracing | Conditional next-response probability learned from interaction sequences | Compare only if many diverse sequences justify training and a temporal holdout shows incremental value. The original recurrent model learned representations from learner interactions. This project currently needs attribution at specific proof or syntax steps. [Piech et al.](https://papers.nips.cc/paper/5654-deep-knowledge-tracing) |

### How a BKT update works

Let p be the probability of knowledge immediately before an attempt, g the chance of a correct response in the unlearned state, and s the chance of an incorrect response in the learned state. The predictive probability of correctness is q = p(1−s)+(1−p)g. After a correct observation the filtered belief is p' = p(1−s)/q. After an incorrect observation it is p' = ps/(1−q). With transition probability t for learning after practice the next prior is p'+(1−p')t. These equations describe a single-skill observation and the original no-forgetting transition. [Corbett and Anderson](https://doi.org/10.1007/BF01099821)

For illustration only, use p=0.40, g=0.20, s=0.10 and t=0.15. Then q=0.48. A correct answer gives filtered knowledge 0.75 and next prior 0.7875. An incorrect answer gives filtered knowledge about 0.0769 and next prior about 0.2154. Those two post-practice values incorporate assumed learning between attempts. A tutor which advances every skill for every hint or idle day would be inserting opportunities without supporting evidence.

Weak identification matters with little data. Several parameter combinations can have nearly indistinguishable predictions in a finite sample. Estimates can also assign meanings inconsistent with the proposed latent states. Constrain a learned student to have a higher success probability than an unlearned one, check sensitivity to priors, inspect parameter recovery on simulated sequences and verify externally against fresh tasks. Four responses cannot establish four separate transition and emission parameters for each factor. [Beck and Chang](https://www.cs.cmu.edu/~kkchang/paper/BeckChang.2007.UserModeling.IdentifiabilityStudentModel.pdf) and [Doroudi and Brunskill](https://eric.ed.gov/?id=ED596611)

## Evidence collection and adaptive practice design

Status against the code, item by item. (1) The ledger stores the time, course, skill, task family, condition, rubric version, grader kind and model, and the prediction made before the observation counted; writes are idempotent and a replay reproduces every estimate. It stores no prompt version and no reference-material policy. (2) Per-dimension verdicts anchored to literal quotes, and the `unknown` outcome, are implemented. No sample has been reviewed against human judgment and grading error is not tracked. (3) The condition of each attempt is recorded, helped work is kept and not counted, and at most one observation per task family counts. No combined readiness figure is computed across factors. (4) Implemented as the selector's ordered rules. (5) A delayed tally and a review schedule exist; measurements at several lags do not. (6) The first stage is implemented. The shadow candidate is a recency-discounted Beta rather than BKT, and nothing is fitted.

1. **Record the observation before feedback.** Store the time, course, anonymized learner ID, task and family ID, versioned prompt and rubric, targeted skills, unseen or repeated status, reference-material policy, assistance before submission, first response, and the grader version. Save later hints, revisions, model predictions and adjudications as separate events. Persist the prediction made before seeing the response. Idempotent event IDs and reproducible replay prevent retries or regrades from duplicating evidence.
2. **Require observable evidence for each factor.** A pseudocode loop can support algorithm design. Assess placement of a type conversion from the Python expression that performs it. A syntax exception can explain a missing colon even when the surrounding plan is sound. An unanswered factor or behavior obscured by a previous failure gets unknown. An exact quote anchors a claim but cannot establish its correctness. Blind-review a sample against human judgments and adjudicate disputed evidence. Track grading error separately by factor and response channel.
3. **Separate open-note and independent conditions.** Ordinary permitted reference lookup, a worked solution, a targeted tutor hint, and a later independent attempt convey different information. Capture them distinctly. Keep assisted success available for practice planning. Count the first eligible attempt at most once per factor and task. A single response testing three factors produces correlated evidence. Multiplying the three marginal probabilities would assume independence and can materially misstate overall readiness.
4. **Choose a task that identifies the gap.** A wrong colon with a sound plan calls for a small fresh header-writing exercise. A conversion mistake calls for predicting one expression's input and output types, then implementing it in a different context. Reserve some opportunities for poorly measured skills and mixed independent problems. Always choosing the lowest posterior mean risks repeatedly presenting the same family and never discovering other weaknesses.
5. **Measure actual retention.** Schedule delayed fresh work with comparable demands and record elapsed time, intervening practice, assistance and novelty. Where feasible, sample multiple lags and retain examples from each. A successful revision, an answer copied from a demonstrated pattern, and independent success on a new task after a delay support different decisions. Until there are repeated measured delays, show the time since the last verified observation and schedule a check.
6. **Plan upgrades in stages.** First add evidence counts, uncertainty intervals, timestamps, family IDs and inspectable attribution. Then shadow-score a bounded BKT candidate alongside the Beta baseline. Later fit hierarchical difficulty and time effects if there is enough varied evidence. To study families with multiple requirements, construct a reviewed item-by-skill map and use single-factor probes to distinguish plausible causes. The published research informs candidate designs. These stages are implementation recommendations.

## Validation and promotion criteria

Define the primary outcome before fitting: success on the learner's first independent attempt at an unfamiliar item from an eligible family, under specified aids and delay. Keep separate outcomes for delayed transfer and immediate practice. Create synthetic invariants for skipped answers, repeated retries, correct algorithm with invalid Python, wrong type with valid Python, and dependent errors. These test attribution and accounting only. Actual predictive validity requires real held-out learner work.

Evaluate in chronological order. Train tuning parameters on earlier sessions, freeze them, issue a prediction for each later eligible item and record its outcome before updating. Group related variants and revisions by family. Hold out entire families for the transfer evaluation. If the application expands to additional learners, run a learner-held-out evaluation as well. Use a fixed mixed assessment drawn independently of the recommendation policy alongside adaptive practice. This helps detect apparent improvements caused by selecting easier problems.

Report eligible sample size, distinct families, lag distribution, missingness and disagreement rate. Compare against fixed-rate, Beta and recent-history baselines. Score one pre-attempt probability per outcome using Brier loss mean((q−y)^2) and binary log loss mean(−y log q−(1−y) log(1−q)), with a preregistered clipping rule for numerical stability. Plot observed pass rates against predicted probabilities with counts and uncertainty. Inspect results by skill, assistance policy, task difficulty and delay. ROC AUC can describe ranking but cannot establish probability calibration. [Gneiting and Raftery](https://sites.stat.washington.edu/raftery/Research/PDF/Gneiting2007jasa.pdf)

When sampling uncertainty permits, use paired differences on identical held-out items and intervals that preserve family, session or learner clustering. With few independent clusters, publish the individual outcomes and explicitly report insufficient precision. Fit sensitivity analyses under multiple defensible priors and skill mappings. Test how conclusions change after removing uncertain grades. Reserve untouched final holdout sessions so tuning choices cannot leak into the reported estimate.

Assess scheduling impact separately from prediction accuracy. A model can predict a mistake while recommending an ineffective lesson. A feasible single-learner pilot alternates or randomizes comparable skill families between two schedules, with matched practice time and fresh delayed tests. Preregister the outcome and exclusions, record exposure and carryover, and limit conclusions to that learner and study period. Promote a candidate only when it improves held-out forecast quality and the tested practice policy supports the intended delayed learning outcome. Until that evidence exists, expose the model and its assumptions as a provisional aid to selecting practice.

# Reliability

The software has been checked against its own rules. Whether those rules help anyone learn has not been measured.

## Validated

- **Tests with a fake model.** Full offline suite on 2026-12-11: 805 passed, 13 skipped, 0 failed. The 465 tests in this repository all passed; the rest, including the 13 skipped, are local tests that need private files.
- **Scripted demo.** `scripts/demo.py --scenario all` drives both apps through five scenarios: 93 assertions and 4 isolation checks.
- **One live call.** `tests/live_vision_model.py` confirmed `deepseek-v4-pro` accepts an image.

All delays in tests and the demo are simulated by moving a patched clock.

## Not validated

- **Learning outcomes.** Nothing measures whether a learner improved or retained anything.
- **Calibration.** No prediction has been scored on real work.
- **Grading quality.** Most grades are one model call. None has been compared with human grading.
- **Prompts on the live model.** The grading, drill, hint and graph prompts were exercised with the fake model only.
- **Graph quality at scale.** Graph building was tested on small synthetic files.
- **More than one learner.** Every observation carries the learner id `owner`.

## Failure categories and their tests

| Category | Tested in |
|---|---|
| Idea right, syntax wrong | `test_python_tutor.py`, demo B |
| Reasoning right, written form incomplete | `test_math_evidence.py`, demo A |
| Ambiguous evidence | `test_math_evidence.py`, `test_python_tutor.py` |
| Helped work counted as mastery | `test_math_evidence.py`, `test_python_tutor.py`, demo A |
| Repeated submissions | `test_ledger.py`, `test_learner_model.py`, demo B |
| Prerequisite misdiagnosis | `test_math_evidence.py`, `test_selector_explain.py` |
| Contradictory extraction | `test_kg_extract.py`, demo C |
| Uncertainty on sparse evidence | `test_learner_model.py`, `test_selector_explain.py` |
| Recovery after interruption | `test_core_api.py`, `test_python_tutor.py`, `test_python_plan.py`, demo D |
| Delayed assessment | `test_learner_model.py`, `test_core_api.py`, demo D |
| Provider failure | `test_ai_adapter.py`, `test_python_tutor.py` |
| Private-record isolation | `test_isolation.py`, `test_kg_extract.py` |

## Known limits

- A counted chat gap rests on a single model grade.
- `readiness-1` reads recent outcomes, not the mean: eight gaps then two successes in two task families reads `ready_to_advance`.
- One gap among successes (success, success, gap, success) reads `inconsistent` and blocks readiness for a while.
- A chat answer reaches the ledger only when matched to a course requirement, and only its first answer.
- Help outside the app is invisible unless the learner says so.
- The enforced handling of a notation-only gap lives in the goal loop (`/?classic=1`). In default chat the follow-up is written by the model.
- Practice is not recommended for a course until every unblocked skill has one counted observation (35 on Math 290).
- On ordinary Python turns any code that parses counts as a syntax success. Only `def` header and block-colon drills check for the construct.
- Only the first 8 graph skills are sent to the practice-writing call per prepare run.
- A graph built from uploads is machine-made and unreviewed.
- The Python tutor has no upload path.
- The application chooses the skill of the next chat question; the model words it. Whether the question really tests that skill is checked by a model when the answer is graded.
- A problem may resemble a page nobody has read. The evidence still counts and carries a `not_compared` note naming the source. A scanned practice page with only a machine reading is compared with that reading, which may be a summary. A scan whose page carries 80 or more characters of stray text is taken as read.
- The readiness rule is implemented in both `learner_model.readiness` and `selector.ready`; a test keeps them in agreement.

## Check it yourself

```sh
python -m pytest tests -q
python scripts/demo.py --scenario all
python scripts/eval_predictions.py data/workspace.sqlite3 --course math290
```

The third opens the database read-only and prints `insufficient_data` until 20 predictions have been scored.

# Reliability: what has been checked and what has not

This page separates two things that are easy to run together: checks that the software does what its rules say, and evidence that the rules help anyone learn. The first exists. The second does not.

## What has been validated

- **Deterministic tests with a fake model.** The tracked tests in `tests/` run both applications against `tutor.demo_provider.DemoProvider`, a scripted stand-in for the model. They show what the application does with a given grade. They say nothing about whether a real grade would be right.
- **Simulated time.** Every delay in a test or in the demo is produced by moving a patched clock. No rule about retention or review intervals has been observed over a real day.
- **A scripted walkthrough.** `scripts/demo.py --scenario all` drives both applications through their HTTP routes in five scenarios and asserts each end state: 91 scenario assertions and 4 isolation checks. The learner in it is the script.
- **One live provider check.** `tests/live_vision_model.py` made one call with a synthetic image and `deepseek-v4-pro` accepted it. That is the only live-model result relied on here.
- **A browser check of the chat controls.** `tests/browser_core_ui.py` (not collected by pytest, not tracked) drives the tools menu, both dialogs, the hint toggle, the exam form, the starting-point check and draft adoption in headless Chrome with the fake model.

## What is hypothetical

- **Learning outcomes.** Nothing here measures whether a learner improved, retained anything, or did better on an exam. No such claim is made.
- **Calibration.** The estimates are uncalibrated. No prediction of the model has been scored on real work. `scripts/eval_predictions.py` will score a database, and it prints `insufficient_data` below 20 scored predictions. The count it uses includes per-dimension rows as well as whole-attempt rows, so 20 is not 20 attempts.
- **Grading quality.** Most grades come from one model call, some from two. They are stored as provisional observations (`ai_single`, `ai_double`). No sample has been compared with human grading. The only verdicts the code can stand behind are the deterministic ones: the Python parser, the syntax-tree vetoes, and the rule that a quoted verdict must quote the learner's actual text.
- **The new prompts on the live model.** The dimension clauses, the Python drill and hint prompts and the two graph prompts have not been run against the live model in this work. Earlier live results in other documents were obtained on a different model and are historical.
- **More than one learner.** The product is single-learner. Every observation carries the constant learner id `owner`.
- **Graph quality at scale.** Graph building was tested on small synthetic files. Its time and accuracy on the full Math 290 material are unmeasured.

## Twelve failure categories

Each cell names the test that covers the behaviour, or says that nothing does. Test files are under `tests/`. "Demo A" to "Demo E" are scenarios of `scripts/demo.py`, asserted again in `test_demo.py`.

| | Category | Proof tutor (Math 290 and uploaded courses) | Python tutor |
|---|---|---|---|
| a | Idea right, syntax wrong | Not applicable: no code is graded. See b. | Covered. The parser decides the syntax gap whatever the model claims. `test_asia_tutor.py::test_sound_plan_with_a_broken_def_header_is_a_syntax_gap_whatever_the_model_claims`; Demo B. |
| b | Reasoning right, written form incomplete | Covered in the goal loop. A notation-only gap gives status `developing`, no prerequisite probe, and a request for the missing step. `test_math_evidence.py::test_notation_only_gap_is_developing_without_a_probe`; Demo A. Depends on the grader returning per-dimension verdicts with literal quotes; without them the older behaviour applies (`test_grader_without_dimensions_keeps_the_old_behaviour`). | Same mechanism as a: the plan is the conceptual channel and syntax is the notation channel. `test_selector_explain.py::test_rule_2_conceptual_success_with_notation_gap_drills_the_notation_skill_with_the_construct_tag`. |
| c | Ambiguous evidence | Covered. An uncertain grade is `unknown`, weighs nothing and opens no hypothesis; an unverifiable quote drops the verdict. `test_math_evidence.py::test_uncertain_verdict_is_unknown_weight_zero_and_no_hypothesis`, `::test_dimension_verdicts_are_kept_only_when_they_can_be_checked`, `::test_pending_legacy_rubric_writes_no_evidence_and_no_gap`. | Covered. `test_asia_tutor.py::test_a_quote_that_is_not_in_the_answer_downgrades_that_factor_instead_of_failing_the_request`, `::test_no_python_leaves_syntax_and_the_code_only_skills_unassessed`. |
| d | Helped work counted as mastery | Covered. Assisted, guided and homework work weighs nothing, and work later identified as copied stops counting. `test_math_evidence.py::test_assisted_chat_episode_is_recorded_with_weight_zero_and_a_tentative_finding`, `::test_homework_goal_attempt_is_recorded_with_weight_zero`, `::test_independent_chat_answer_later_identified_as_copied_stops_counting`; `test_core_api.py::test_a_helped_success_in_the_goal_loop_makes_the_next_recommendation_an_independent_check`; Demo A. | Covered. `test_asia_tutor.py::test_a_ticked_help_box_changes_no_estimate_and_asks_for_an_unaided_check_on_the_same_skill`, `::test_a_server_recorded_hint_makes_the_turn_assisted_whatever_the_checkbox_says`, `::test_homework_mode_is_recorded_and_never_counted`. Whether help outside the application was used is self-reported. |
| e | Repeated submissions | Covered. `test_math_evidence.py::test_replaying_an_attempt_leaves_one_row_and_a_dispute_voids_it`; `test_ledger.py::test_record_is_idempotent_on_obs_id`; `test_learner_model.py::test_second_observation_in_a_family_is_a_repeat`. | Covered. `test_asia_tutor.py::test_replaying_a_turn_is_refused_and_a_resubmitted_answer_is_never_counted`; Demo B. |
| f | Prerequisite misdiagnosis | Covered in the goal loop. A suspected cause stays tentative until a focused check on the same dimension fails. `test_math_evidence.py::test_failed_probe_on_the_same_dimension_supports_the_hypothesis`, `::test_passed_probe_does_not_support_the_hypothesis`, `::test_two_passing_probe_families_after_a_suspected_gap_create_no_plan`. | Selector rule only. `test_selector_explain.py::test_rule_4_does_not_probe_a_prerequisite_for_a_notation_only_gap_or_through_an_unsupported_edge`. No end-to-end test in the Python tutor reaches rule 4. |
| g | Contradictory extraction from materials | Covered for uploaded courses. `test_kg_extract.py::test_contradictory_definitions_open_a_contradiction_issue_and_both_pages_stay_citable`, `::test_conflict_check_fails_closed_when_the_model_is_unavailable`, `::test_a_prerequisite_claim_without_a_page_reference_is_unsupported_and_not_followed`; Demo C. A contradiction between differently worded labels is not detected. | Not applicable: the six skills are seeded and the Python tutor has no upload path. |
| h | Uncertainty on sparse evidence | Covered. `test_learner_model.py::test_zero_observations_is_the_uniform_prior`; `test_selector_explain.py::test_range_text_never_gives_a_point_value_on_thin_evidence`; `test_core_api.py::test_goal_report_adds_an_evidence_line_and_confidence_without_changing_levels`. | Covered. `test_asia_tutor.py::test_a_fresh_database_shows_not_enough_evidence_for_every_skill_and_one_observation_is_thin`. |
| i | Recovery after interruption | Covered. `test_core_api.py::test_restart_mid_diagnostic_gives_retry_and_loses_no_work`, `::test_prepare_job_names_the_stage_that_failed_and_a_retry_resumes`; `test_kg_extract.py::test_source_maps_interrupted_by_a_restart_are_queued_again_on_startup`; Demo D. | Covered. `test_asia_tutor.py::test_a_new_client_on_the_same_database_resumes_the_same_turn_prompt_and_server_draft`; Demo D. |
| j | Delayed assessment | Covered with simulated time only. `test_learner_model.py::test_review_interval_expands_and_caps`, `::test_failed_delayed_check_halves_the_interval`; `test_math_evidence.py::test_failed_delayed_review_halves_the_interval`; `test_core_api.py::test_a_passed_delayed_review_doubles_the_next_interval`; Demo D. | Covered with simulated time only. `test_asia_tutor.py::test_after_a_simulated_day_the_selection_is_a_delayed_review_and_retention_follows_the_result`; Demo D. |
| k | Provider failure | Covered. `test_ai_adapter.py::test_provider_failure_is_unavailable_logged_once_and_not_retried`; `test_math_evidence.py::test_auxiliary_check_failure_is_recorded_and_the_reply_still_arrives`; `test_core_api.py::test_prepare_job_names_the_stage_that_failed_and_a_retry_resumes`. A process death in the middle of a chat model call is covered by `test_restart_mid_diagnostic_gives_retry_and_loses_no_work`. | Covered. `test_asia_tutor.py::test_a_failed_review_saves_nothing_but_the_draft`, `::test_a_failed_practice_keeps_the_graded_turn_and_the_retry_does_not_grade_again`; Demo B. |
| l | Private-record isolation | Covered. `test_isolation.py::test_the_two_apps_write_disjoint_files_and_neither_sees_the_others_text`; `test_kg_extract.py::test_key_learner_work_and_set_aside_text_never_reach_the_model_or_the_public_view`; `test_core_api.py::test_explain_payload_answers_the_four_questions_without_quoting_the_learner`. | Covered. `test_isolation.py::test_importing_asia_tutor_never_creates_or_touches_the_real_database`; `test_ledger.py::test_two_files_never_share_observations`; the demo's isolation checks. |

## Known limits of the evidence rules

- **Chat evidence can raise an estimate and cannot lower it.** A chat answer is flagged independent only when it was judged correct, so a wrong first answer in chat or in a starting-point check is recorded as not independent and weighs nothing. A learner sees this in "Why this?" as a "Recorded but not counted" row. Gaps are counted from the goal loop and from the Python tutor.
- **One gap among successes blocks readiness for a while.** With at least four counted outcomes, two reversals in the last six make the stability label `inconsistent`. Success, success, gap, success is two reversals.
- **Help outside the application is invisible.** In the Python tutor the learner ticks a box; in the proof tutor a learner can say work was copied. Nothing detects it otherwise.
- **The isolation test can fail falsely.** `test_isolation.py` and the demo compare the size and modification time of the real data files before and after. Using the real tutor during a run changes them.
- **The readiness rule exists twice.** `learner_model.readiness` and `selector.ready` implement the same clauses. A test compares them on every short history; a change to one must be made in both.
- **Unparseable Python cannot be vetoed.** When the submitted code does not parse, the syntax-tree checks cannot run, so a model verdict on another factor quoted from that code is kept as an AI grade.

## Checking for yourself

```sh
python -m pytest tests -q                       # tests/conftest.py isolates every path first
python scripts/demo.py --scenario all           # exit code 1 if any assertion fails
python scripts/eval_predictions.py data/workspace.sqlite3 --course math290    # read-only, aggregates only
```

The first two need no API key and no network. The third opens the named database read-only and prints one JSON object; expect `insufficient_data: true` until there are at least 20 scored predictions.

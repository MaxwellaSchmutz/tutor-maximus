# Architecture

This document describes the code as it is on this branch. It was written from the source, and each section names the module it describes so a claim can be checked against the file.

Tutor Maximus is two small web applications for one learner. They share a set of course-independent modules, called the core below, and they never share a database file.

- The proof tutor (`tutor/server.py`, `web/`) teaches Math 290 proof writing and any course built from uploaded files.
- The Python tutor (`asia_tutor.py`, `asia_tutor.html`) teaches six introductory Python skills.

Neither application measures learning outcomes. Both record graded attempts, estimate from them how often the learner succeeds without help on a new task, and use that estimate to choose practice. What has and has not been validated is in [RELIABILITY.md](RELIABILITY.md). The mathematics is in [BAYESIAN-LEARNING.md](BAYESIAN-LEARNING.md).

## Layout

```
web/ (chat UI, classic UI)            asia_tutor.html
        |                                   |
tutor/server.py                       asia_tutor.py           HTTP, sign-in, CSRF, sealing
        |                                   |
conversation, study, goal_loop,             |                 Math 290 engines, kept as they were
workers, engine                             |
        |   math_evidence (adapter)         |
        v                                   v
+------------------------- shared core -------------------------+
| registry   kgraph   ledger   learner_model   selector         |
| explain    predict_eval      codecheck       coredb           |
+----------------------------------------------------------------+
        |                                   |
data/workspace.sqlite3                data/asia_tutor.sqlite3  same core tables in each file
data/grading.sqlite3, data/files/
```

The core modules are flat files in `tutor/`. `learner_model`, `selector`, `explain`, `predict_eval` and `codecheck` are pure: no database, no clock, no network and no model call. They use the standard library only.

## The two applications

### Proof tutor

`tutor.server.create_app(root, ai_override)` builds a FastAPI application over one data directory. `app.py` serves it on port 8765. The directory holds `workspace.sqlite3` (courses, sessions, messages, evidence), `grading.sqlite3` (answer keys and private grading material) and `files/` (uploaded sources). When the application starts on the configured data directory and Math 290 has no sources yet, it indexes the PDFs in `./290` into that directory.

The engines that existed before the core are unchanged in what they decide:

- `conversation.py` owns the chat thread: messages, the saved problem, modes (LEARN, PROVE, QUIZ, EXAM, HOMEWORK), the focus timer, parked problems and the distinction between help and evidence. The model proposes a reply; this module validates it and decides what is stored.
- `goal_loop.py` runs a finite assessment on one performance goal: a diagnostic, then repair or related and uncued tasks, with a frozen exit condition and a work budget.
- `study.py` runs topic sessions and grades a response with `comprehension_grade`.
- `engine.py` and `workers.py` serve the classic fixed-round workspace.

`web/chat.js` is the default interface. Its tools menu starts a starting-point check, switches mode, sets the hint level, starts a timed exam, and opens two dialogs built from the core's read routes: "Why this?" and "Course map".

### Python tutor

`asia_tutor.py` is one file serving one page on port 8766. Its routes:

| Route | What it does |
|---|---|
| `GET /` | the page |
| `GET /state` | the current exercise, the six skill estimates, the saved draft and hints. Never calls the model. It is the container health check. |
| `POST /answer` | grades one turn and saves it with its ledger rows in one transaction, then tries to generate the next exercise |
| `POST /draft` | saves the unsent plan and code for the open turn |
| `POST /hint` | one hint from the model, worded for the mode (a single pointer in hints mode, the next step in guided mode); refused with 409 in independent and exam mode. The turn is then recorded as assisted whatever the checkbox says |
| `POST /practice` | generates the next exercise when the earlier attempt failed to; it never grades again |
| `GET /explain`, `GET /graph` | the core's explanation and the seeded skill graph |

Learner code is parsed with Python's `ast` module (`tutor/codecheck.py`). It is never compiled, imported or executed. The parser decides the "Python syntax" factor before the model is asked, and the model's opinion on that factor is not used. For the other factors a model verdict is kept only if its quote is a literal substring of the plan or the code; otherwise the factor is recorded as `unknown`. `codecheck.veto` lowers a claimed success when the syntax tree lacks the construct (no self-call for recursion, no assignment to `self` for object state, no loop for iteration). A veto can lower a verdict and can never raise one.

Modes are guided, hints, independent, homework and exam. Homework turns and helped turns are stored and never counted. Exam mode stores the feedback and withholds it until the next attempt is submitted. While it is withheld, `/state` shows nothing derived from that turn: the skill estimates and due reviews are computed without it, `/explain` answers `{"sealed": true}`, and the next exercise is chosen from the evidence before the turn, on a different skill, never as a drill or recheck of it. The verdict therefore does not show through the title, the reason or the next task. A syntax gap found in an exam turn starts no immediate drill; it is in the ledger and the ordinary rules pick it up afterwards.

A syntax drill is about one construct. Text that parses without it (a single assignment on a `def` header drill) is recorded as `unknown`, not as a counted success. A skill whose attempts keep not counting, because every answer used a hint or could not be graded, is set aside for one selection after two such turns in a row, so practice moves to another skill and comes back.

Every saved turn carries a three-part `practice` entry (the next entrance task, the generated exercise, or a placeholder while one is pending), because the release before the shared core reads that entry from the latest row. See the rollback note in `deploy/OPERATIONS.md`.

The page has no login of its own. A POST whose `Origin` is not the page's own origin is refused. Started as `python asia_tutor.py` it serves loopback host names only (`ASIA_ALLOWED_HOSTS` adds others), which stops a page on another site from reaching it by pointing its own name at 127.0.0.1. Behind the deployment's proxy the host check is off and the proxy's site name and password apply.

## Model roles and routing

`tutor/ai.py` is the only code that calls the model provider (DeepSeek's chat completions endpoint). Every call asks for one JSON object, with `thinking` disabled, temperature 0.3 and a 100 second timeout. A response that is not valid JSON is requested once more; every other failure raises `AIUnavailable` and is not retried. Each call writes one `ai_calls` row with the purpose, the model name, the status and the token counts.

`tutor/config.py` names four roles. All four default to `deepseek-v4-pro`.

| Setting | Environment variable | Used for |
|---|---|---|
| `MODEL` | `DEEPSEEK_MODEL` | the default for every role, and the Python tutor |
| `COORDINATOR_MODEL` | `DEEPSEEK_COORDINATOR_MODEL` | chat planning and replies, graph consolidation, the second pass of source maps |
| `FLASH_MODEL` | `DEEPSEEK_FLASH_MODEL` | auxiliary checks and the first pass of source maps. "flash" is the name of the role in the code, not of a model. |
| `VISION_MODEL` | `DEEPSEEK_VISION_MODEL` | every call that attaches an image: handwriting, photographed pages, scanned sources |

A blank value means "use the default". Image input on `deepseek-v4-pro` was confirmed by one live call with a synthetic image (`tests/live_vision_model.py`, a script the operator runs with the real key; it is not part of the test suite). If a future model rejects images, set `DEEPSEEK_VISION_MODEL` to one that accepts them; no code change is needed.

`tutor/demo_provider.DemoProvider` is a scripted stand-in with the same `complete` method. Every tracked test and the demo use it. It raises `AssertionError` for a purpose that has neither a script nor a built-in default, and a test scans the application source so a new prompt cannot be added without one.

## The shared core

### Courses and the knowledge graph

`registry.py` defines a `CourseSpec`: a reviewed, in-code description of a course with its assessed skills, their prerequisites, and how the four evidence dimensions (conceptual, procedural, notation, communication) read in that subject. Two specs are seeded:

- `course_math290.py` assembles 35 skill nodes from the existing goal map (`goals290`), concept nodes for the topics, and prerequisite and part-of edges. Goal nodes keep their goal id (`m290.<slug>`), so ledger rows join the goal loop's tables without a mapping.
- `course_python.py` holds six skills (`py.algorithm`, `py.syntax`, `py.types`, `py.iteration`, `py.object_state`, `py.recursion`), their prerequisites and the four entrance tasks.

`kgraph.py` stores one graph per course: typed nodes, typed edges, open issues and build history. Rows are upserted by id and never deleted. A node missing from a newer build of the same origin is marked `retired`, so evidence recorded against it keeps its target. A build only rewrites rows of its own origin, so reviewed seed skills survive any extraction. `kgraph.public_view` is what a learner may see: it strips private body keys and drops pages the caller may not show.

### Courses from uploaded files

A course with no spec is built from its materials by a background job (`POST /api/courses/{id}/prepare`), in four named stages:

1. `source_maps`: `source_digest.py` indexes each bounded part of each file and saves a per-part summary.
2. `knowledge_graph`: `kg_extract.KnowledgeBuilder` sends those summaries, for roles book, notes, practice and assessment only, to the model in batches of at most 16 parts. The model proposes nodes. Application code decides everything that is stored.
3. `validate`: enums are checked; every cited page must be a real page of that course or the row is `unsupported`; a prerequisite no node matches becomes a `missing_prerequisite` stub with an issue; nodes read only from unconfirmed images are `uncertain`; a cycle is rejected. Definitions with the same label from different sources are compared by a second model call, and anything other than "consistent" opens a `contradiction` issue. That check fails closed: if the model is unavailable the issue stays open.
4. `practice`: `learning.py` takes skills and goals from the graph's skill nodes.

Answer keys, learner work and material set aside are never read by the builder, so their text cannot reach a node, an edge or an issue of a new build. Material can also be set aside after a build. Its nodes are then still stored until the next build, so the proof tutor reads the graph through a filter (`kgraph.hide_pages`): a node, link or issue that rests only on set-aside pages is not shown, not assessed and not named to the model, and a goal taken from such a node is left out of the tutor's context. Taking the material back in restores it at once. Deleting an upload retires its nodes, blanks the summaries that cited it, resolves the open issues that quoted it and drops the cached model answers that mention it.

A build is skipped when the fingerprint of its inputs is unchanged. A prepare job waits for source maps as long as they keep making progress and fails only after 15 minutes without any. A course that already has skills of its own from before it had a map keeps that skill map: the graph is still built, but no second skill set or goals are added beside the earlier ones.

`scripts/ingest_course.py` runs the same pipeline for a folder on disk. Run it with the tutor stopped. It opens the store without the server's crash recovery, so it cannot mark the server's jobs, uploads or maps as interrupted. A manifest entry that matches no file stops the run, and a file already saved under another source type is refused until the earlier copy is removed.

### The evidence ledger

`ledger.py` defines two tables that exist in both database files:

- `lm_observations`: one row per (source, source id, skill, dimension, facet). Rows are inserted once and never updated or deleted.
- `lm_events`: a dispute or correction (`void`, `downgrade_assisted`, `restore`) appended against a row and applied when the ledger is read.

Each row carries the outcome (`success`, `gap`, `unknown`), the condition, the task family, the level, the grader kind (`deterministic`, `ai_single`, `ai_double`, `human`), the grader model, the rubric version, and `prior`: the estimate as it stood before this row counted.

Application code assigns the condition. The model never does.

| Writer | Condition |
|---|---|
| Python tutor | `homework` in homework mode; `assisted` if the help box is ticked or a hint was served; `independent_repeat` if the prompt or the code matches an earlier turn; otherwise `independent_unfamiliar` |
| Goal loop | `independent_unfamiliar` when the loop's own rule says the attempt was independent; else `homework`, `assisted` (help was given) or `guided` |
| Chat | `independent_unfamiliar` for a first answer given unaided on a task verified as new, whether it was right or wrong; else `homework`, `assisted` (help came before the answer) or `independent_repeat` (the task was not verified as new, or the answer was later said to be copied) |
| Topic session, classic workspace | `independent_unfamiliar` or `assisted` |

The chat condition is decided from facts known before grading. `chat_episodes.independent` also requires a correct answer, so on its own it would let only successes count; the unaided fact is therefore saved separately when the answer arrives (`chat_episode_unaided`, an added table). For an episode answered before that table existed, a backfill uses the nearest rule the stored row allows: the task was verified as new, it was not homework, and no help came before the first answer.

The task family of a generated question is the digest of its own wording (`study_questions.fingerprint`, as `q:<digest>`), not the label the generating model gave it. The same question answered again is one family; two different questions the model labelled alike are two.

The Math 290 engines keep their own stores (`goal_observations`, `comprehension_evidence`, `chat_episodes`, `evidence`), which stay authoritative for their own rules. When one of them withdraws an attempt's independence afterwards (homework identified, work said to be copied, a hint card opened or solutions retired in the classic workspace), the same transaction appends a `downgrade_assisted` event, so the ledger row stops counting too. `math_evidence.py` writes the matching ledger rows on the same connection, so they commit or roll back together. `math_evidence.backfill` rebuilds the same rows with the same ids from the older stores. It runs once, on the first start, guarded by a marker; running it again adds only missing rows and appends a downgrade for any row whose own store has since withdrawn its independence. The Python tutor copies any saved turn that has no ledger rows each time it starts.

Graders may return a verdict per dimension. A verdict is kept only when its quote is a literal substring of the learner's text; otherwise that dimension is `unknown`. This is what lets the applications tell "the reasoning is right and a written step is missing" from "the reasoning is wrong".

### The learner model

`learner_model.estimate(observations, now)` replays the ledger. Nothing is stored except the `prior` copied onto each row; a test asserts that the stored prior equals the replayed one. In short: a uniform Beta(1,1) prior per skill and dimension, a weight of 0 or 1 per observation, an exact 95% interval, a stability label, a separate tally of delayed checks, and a review interval. The full definition and its assumptions are in [BAYESIAN-LEARNING.md](BAYESIAN-LEARNING.md).

### The selector

`selector.choose(graph, estimates, now, gates, last)` returns one decision with its rule, a reason in words, the numbers it read, and the alternatives it passed over. The first matching rule wins:

1. `independent_check`: the last attempt was a success with help, so the same skill is asked again without help.
2. `notation_drill`: the last attempt showed the idea and not the written form, so the form is drilled.
3. `delayed_review`: the earliest review that is already due.
4. `prerequisite_check`: a skill with two counted gaps in different task families has a prerequisite with fewer than two counted observations.
5. `diagnostic`: a skill with no counted observation, most dependents first.
6. `practice`: the skill with the lowest lower bound among those not ready.
7. `none`.

Only active skill nodes are candidates. Skills the goal loop has blocked, and retired or stub nodes, are never chosen. A review date held by the goal loop counts as due until the ledger has a counted result dated on or after it and a later review of its own; after that the replayed schedule is followed, since the goal loop's date only moves in its own workspace. The "last attempt" is the newest dated row on a skill the selector can pick; the copy of a goal attempt that is mirrored onto its topic is not a newer attempt.

### Explanations

`explain.py` assembles sentences from estimate, decision and graph fields. It reads no learner answer, no quote and no grader reason. `course_explanation` answers four questions: why this question, which observations counted and which did not (each with its reason), what is uncertain, and why the skill is or is not ready. Every payload carries `calibrated: false` and the sentence "Provisional practice-planning estimate; not a prediction of exam performance". Below three counted observations the text is "not enough evidence yet" and no point value is shown.

`predict_eval.py` scores five predictors, each prediction made before its outcome is seen: the model's own mean, three simple baselines (a constant 0.5, the running success rate, the last outcome) and a recency-discounted variant that is never shown to a learner. It reports no score below 20 scored predictions.

## Readiness: two rules, shown side by side

The goal loop's exit gate (`goal_loop.py`) is unchanged and still decides the goal's status. A goal becomes `ready` when the full target was solved independently in the diagnostic, or when a related task and an uncued task were both solved independently. It becomes `retained` when a later review of the full target succeeds independently after an actual delay of at least one day.

The core adds a stricter advisory rule, `readiness-1` (`learner_model.readiness`). `ready_to_advance` needs all of: at least two counted successes; successes in at least two task families; the latest counted outcome a success; recent outcomes not inconsistent; no dimension whose latest counted outcome is a gap. `retained` also needs the latest delayed check to be a success. The core never writes the goal loop's status. Where the two disagree the explanation shows both, with the goal loop's status labelled as an external gate.

## How the chat uses the core

- `GET /api/courses/{id}/learner-model`, `/explain` and `/knowledge-graph` are read-only. While independent work is open anywhere (a PROVE or QUIZ thread, an exam not yet submitted, an unanswered uncued question, or an independent goal-loop attempt) they answer only `{"sealed": true}`.
- `POST /api/courses/{id}/chat-session/diagnostic` starts a starting-point check: up to five skills chosen by `selector.diagnostic_plan`, one question without help per skill. It records evidence and never sets a goal status. It is idempotent on its event id.
- The chat context sent to the model carries the selector's recommendation, open tentative hypotheses, a repeated error tag when one has appeared on two different problems, and compact evidence cards. The model is told to prefer the recommendation when the learner has not chosen what to do, to treat every hypothesis as tentative, and never to tell the learner that a skill is mastered or ready because of them.
- `POST .../mode` switches mode or sets `hint_level` to `minimal` or `normal`. The hint level is a state flag, not a mode. A mode command is an application control: it is never recorded as an answer, and during a starting-point check it leaves the open question unanswered.
- "Resume parked problem N" restores a saved problem exactly, without a model call.
- A starting-point check ends when its questions are answered. The learner can also leave it: "End the check" in the tools menu (or a message such as "stop the check") closes it without a model call and saves its open question under For later; asking for help on a check question, setting its question aside for other work, or setting a new goal closes it too. After that the tutor's problems are ordinary ones. A problem is treated as the next check question only directly after the previous one was answered.
- The "Start review" control asks for one problem without help on the due skill. It parks the open problem first, like "Try one on my own".
- When the same tentative error appears on a second problem, the tutor's reply ends with an offer of a short lesson. Only a short, plain yes or no is read as a reply to that offer. Any other message withdraws the offer and is handled as the ordinary message it is, so an answer to the tutor's question is graded.

## Storage rules

- Every table the core added is created with `CREATE TABLE IF NOT EXISTS`. No existing table definition was changed, because several inserts are positional.
- Learner rows are not deleted or rewritten. Corrections are appended events. Graph rows are retired, not removed.
- The two applications open different files. `coredb.CoreDB` gives the Python tutor's file the same access surface the proof tutor's `Store` has.
- `learner_id` is the constant `'owner'` on every observation. The column exists so a later migration has somewhere to start; nothing uses it to separate learners.

## Failure behaviour

- Provider failure: the adapter raises `AIUnavailable`. The Python tutor answers 503 and keeps the draft; if grading succeeded and only the next exercise failed, the graded turn is saved and `/state` reports `practice_pending`. The chat stores the request and offers a retry with the same event id. A failed auxiliary check is recorded and the reply still arrives.
- Restart: an unfinished chat request is left as `retry`. A prepare job reports the stage that failed and resumes from it. Source maps left `interrupted` are queued again on startup, which makes model calls in the background for the unfinished parts only.
- Replay: every write that a client can repeat is keyed by an event id or a turn number; a replay returns the stored result or 409.

## Privacy

- `.env`, `data/`, `290/`, `Asias_class/` and `example/` are never committed. The repository's `.gitignore` is an allowlist.
- `tests/conftest.py` points `TUTOR_DATA_DIR`, `TUTOR_ENV_FILE`, `ASIA_TUTOR_DB` and `TUTOR_EXAMPLE_DIR` at a scratch directory and empties the API key before anything imports `tutor`. A test asserts the real data files were not created or changed and that no supplied history is imported.
- `TUTOR_EXAMPLE_DIR` names the folder from which the proof tutor imports a supplied Math 290 history once (default `./example`). The tests and the demo point it at an empty folder; only a run with `TUTOR_REAL_DATA_TESTS=1` reads the real one.
- Prompts in tracked source address the learners by first name. This is an owner decision.

## Limitations

- Single learner. There is no account model and no per-learner separation of evidence.
- Most grades are produced by a model. They are stored as provisional observations, and nothing in the code can verify them except the Python parser and the literal-quote checks.
- The estimates are uncalibrated. No fitted parameter exists anywhere in the model.
- A chat answer reaches the ledger only when it was matched to a course requirement, and only its first answer does; revisions add no row. A wrong first answer counts as a gap only when it was unaided on a task verified as new, and that gap rests on a single model grade.
- `readiness-1` looks at recent outcomes, not at the mean: two counted successes in two task families with the latest outcome a success read `ready_to_advance` unless the last six outcomes reverse twice. A run of gaps followed by two successes is therefore ready at a low mean. The explanation shows both.
- The application-enforced handling of a sound answer with a missing written step (fixed wording, no prerequisite probe, a fresh unaided task) exists in the goal loop, which is opened from the earlier workspace (`/?classic=1`). In the default chat the same answer is recorded with its per-dimension verdicts and a tentative finding, and the reply and the follow-up are the model's.
- Under selector rule 5, practice is not recommended for a course until every unblocked skill has one counted observation. On Math 290 that is 35 skills.
- A graph built from uploads is machine-made and unreviewed. The course map says so, and its issues list what was flagged; an unflagged error is still possible.
- The Python tutor has no upload path. A graph built with `scripts/ingest_course.py` lands in the proof tutor's workspace, not in the Python tutor's `/graph`.
- Starting a review from the progress panel asks for one unaided problem on the due skill; the model, not the application, writes the review question and is not forced to choose that skill.
- Opening a cited page from the course map counts as reading that page, as it does in the source viewer.
- In the goal loop, time on an open question is charged to the goal's work budget up to 30 minutes without an event; a longer stretch is treated as an absence and charged nothing, so thinking for longer than that on one question is undercounted. Suspending a study session marks the open question interrupted so its answer is not treated as independent.
- The Python tutor's guided and hints modes differ only in how a hint is worded; neither changes grading.
- A goal or classic-workspace skill row taken from a course-map node stays in its own table after the node is retired or its material is set aside. The chat leaves such goals out of its context; the earlier workspace still lists them until the course is prepared again.

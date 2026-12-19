# Architecture

Two FastAPI apps sharing a set of course-independent modules. The second runs once per lesson course (Python, Math 290). No two processes share a database file. The first one signs people in and is the only one a browser talks to.

```
web/ (chat UI)                 python_tutor.html
tutor/server.py                python_tutor.py          HTTP, sign-in, sealing
conversation, study,
goal_loop, workers, engine                            Math 290 engines (pre-existing)
      math_evidence.py                                adapter: old stores -> ledger
----------------------- shared core -----------------------
registry  kgraph  ledger  learner_model  selector
explain   predict_eval    codecheck      coredb
-----------------------------------------------------------
data/workspace.sqlite3         data/asia_tutor.sqlite3 (Python)
data/grading.sqlite3, data/files/    data/proofs290_loop.sqlite3 (Math 290 lessons)
```

`learner_model`, `selector`, `explain`, `predict_eval` and `codecheck` are pure: no database, clock, network or model call.

## Rule that shapes everything

The model interprets work and writes exercises. Application code owns the evidence, the estimate and every decision. A model verdict is kept only if its quote is a literal substring of the learner's text; otherwise it is `unknown`.

## Model provider

`tutor/ai.py` is the only code that calls DeepSeek. Each call asks for one JSON object (thinking disabled, temperature 0.3, 100 s timeout), retries once on invalid JSON, raises `AIUnavailable` on anything else, and logs a row in `ai_calls`.

Four roles in `tutor/config.py`, all defaulting to `deepseek-v4-pro`, each with an env override: `DEEPSEEK_MODEL`, `DEEPSEEK_COORDINATOR_MODEL`, `DEEPSEEK_FLASH_MODEL`, `DEEPSEEK_VISION_MODEL` (any call with an image). `tutor.demo_provider.DemoProvider` is the scripted offline stand-in used by every test and the demo.

## Evidence ledger (`ledger.py`)

- `lm_observations`: one insert-only row per (source, source id, skill, dimension, facet), with outcome (`success`/`gap`/`unknown`), condition, task family, level, grader kind, and the estimate as it stood before the row counted.
- `lm_events`: appended corrections (`void`, `downgrade_assisted`, `restore`), applied when the ledger is read. Always read through `ledger.observations()`.

Dimensions are `overall`, `conceptual`, `procedural`, `notation`, `communication`. Conditions are `independent_unfamiliar`, `independent_repeat`, `assisted`, `guided`, `homework`, assigned by application code from facts known before grading.

The Math 290 engines keep their own tables. `math_evidence.py` writes the matching ledger rows in the same transaction, and a one-time backfill rebuilds them with the same ids from older data.

## Learner model and selector

`learner_model.estimate(observations, now)` replays the ledger; nothing else is stored. The maths is in [BAYESIAN-LEARNING.md](BAYESIAN-LEARNING.md).

`selector.choose` returns one decision with its rule, reason and passed-over alternatives. First match wins:

1. `independent_check`: last success was helped; ask again without help.
2. `notation_drill`: the idea was right and the written form was not.
3. `delayed_review`: a review is due.
4. `prerequisite_check`: two counted gaps in different task families, with a thinly evidenced prerequisite.
5. `diagnostic`: a skill with no counted observation.
6. `practice`: lowest lower bound among skills not ready.

`explain.py` turns the estimate and decision into the "Why this?" payload. It never quotes the learner.

## Courses and the knowledge graph

`registry.py` holds the reviewed course specs: Math 290 for the chat workspace (35 skills from the existing goal map), Python (six skills) and the Math 290 lesson course (`proofs290`, eight skills). `kgraph.py` stores nodes, edges, issues and builds per course. Rows are never deleted; a node missing from a newer build is marked `retired`.

A course with no spec is built by `POST /api/courses/{id}/prepare` in five stages:

1. `source_maps`: summarise each part of each file.
2. `knowledge_graph`: `kg_extract.KnowledgeBuilder` sends summaries to the model in batches of at most 16 parts; the model proposes nodes and must reuse existing ids.
3. `validate` (application code): a cited page must exist or the row is `unsupported`; an unmatched prerequisite becomes a `missing_prerequisite` stub; image-only nodes are `uncertain`; cycles are rejected; same-label definitions from different sources are compared and anything but "consistent" opens a `contradiction` issue.
4. `skills`: the map's skills and goals are saved and the course becomes `ready`, so answers can be recorded even if the next stage fails.
5. `practice`: `learning.py` takes skills from the graph and has the model write, critique and repair practice items.

Answer keys, learner work and set-aside material are never read by the builder. A build is skipped when its inputs are unchanged.

## Sign-in and courses

```mermaid
flowchart TD
    V["Visit /"] --> S{Session cookie?}
    S -- no --> F[Sign-in page: name and password]
    F -- POST /api/login --> S
    S -- yes --> H[Your courses: cards from GET /api/home]
    H -- workspace account --> L["/course/proofs290/: Math 290 lessons"]
    H -- workspace account --> W["/workspace?course=id: chat workspace"]
    H -- python account --> P["/python/: Python programming"]
    W --> O[Sign out: POST /api/logout]
    L --> O
    P --> O
    O --> F
```

```mermaid
flowchart LR
    B[Browser] --> C[Caddy, HTTPS]
    C --> M["tutor/server.py :8765<br>accounts, sessions, course list, workspace API"]
    M -- "/python/* with X-Tutor-Gateway" --> Y["python_tutor.py :8766<br>Python course"]
    M -- "/course/proofs290/* with X-Tutor-Gateway" --> Z["python_tutor.py :8767<br>TUTOR_COURSE=proofs290<br>Math 290 lessons"]
    M --> D1[("workspace.sqlite3<br>grading.sqlite3")]
    Y --> D2[("asia_tutor.sqlite3")]
    Z --> D3[("proofs290_loop.sqlite3")]
    M -.-> A[DeepSeek]
    Y -.-> A
    Z -.-> A
```

- Accounts (`config.accounts()`): name, password, space. Space `workspace` is the workspace and its database, plus the Math 290 lesson course; space `python` is the Python course service. `config.courses_of(account)` lists the lesson courses of an account; that list decides `/python/`, `/course/<id>/` and the course cards. A session row stores the account name; a row without one is signed out.
- A `python` session gets 403 on the workspace API (`/api/*` except `/api/home`, `/api/me`, `/api/logout`; `/v1/*`; `/assessment-imports*`). A `workspace` session gets 403 on `/python/*`, and a session whose account lacks a course gets 403 on `/course/<id>/*`. Without a session both give 303 to `/` for a page and 401 otherwise.
- Gateway: `/python/{path}` is forwarded to `PYTHON_TUTOR_URL` and `/course/proofs290/{path}` to `MATH_LOOP_URL`, with method, query, body, Host and Origin kept. Any other `/course/<id>` is 404. Only proxied HTML may run inline script; every other page keeps `script-src 'self'`.
- With `TUTOR_GATEWAY=1` a course service answers only requests carrying `X-Tutor-Gateway` and sends the rest to `/`. With `TUTOR_GATEWAY_KEY` set on both services the header must carry that value. `/health` stays open for the container check and returns no learner data.
- `GET /api/home`: the Python account gets its one card. The workspace account gets the Math 290 lesson course first when `MATH_LOOP_URL` is set, then the workspace courses, titled "… · chat workspace". A lesson course card takes its status from that service's `/state`.
- `web/shell.js` and `web/theme.css` give every page the same header, colours, buttons and cards. The Python service serves its own copies of them from `web/` by relative URL.

## Python tutor (`python_tutor.py`)

| Route | Does |
|---|---|
| `GET /state` | current exercise, estimates, draft. Never calls the model. The container check is `GET /health`. |
| `POST /answer` | diagnostic: saves the answer ungraded. Practice: grades and saves a turn with its ledger rows; the next exercise is written in the background |
| `POST /lesson` | moves the open lesson on: `predict`, `check`, `close`, or `skip` |
| `POST /revise`, `GET /solution` | another version of a judged answer, never counted; the worked solution, only after the exercise was answered |
| `POST /draft`, `/hint`, `/practice` | save a draft; one hint (marks the turn assisted); regenerate a pending exercise |
| `GET /plan`, `POST /plan` | the planning stages and the plan; start, resume or update it |
| `POST /reset` | `{turns: n}` erases the learner's record if exactly n answers are saved, after copying the database file beside it |
| `POST /format` | lays out valid Python with Black; code that does not parse is left alone |
| `GET /explain`, `/graph` | explanation payload and skill graph |

Learner code is parsed with `ast` and never executed. The parser decides the syntax factor. `codecheck.veto` can lower a claimed success when the tree lacks the construct (no self-call for recursion, no loop for iteration) and can never raise one. Modes: guided, hints, independent, homework, exam. Exam mode withholds feedback, and everything derived from it, until the next submission.

The diagnostic is ten fixed questions in a row; a question can be skipped, which moves no estimate. Each answer is saved at once, then graded and read in the background while the next is written; the server returns no grade, estimate, hint or explanation until all ten are graded. After the last one a background thread runs the planning agent (`tutor/python_plan.py`), with the model's reasoning on: finish grading and reading the answers (up to ten at once), map the 12 course units, find causes, write the plan, check it (up to three rounds), prepare the first exercise. Every stage is saved in `marks`, `plan_notes` and `plans`, so a failure or restart continues where it stopped. Quotes must be the learner's own text, and a unit with no supporting answer is `untested`.

After the plan, each answer leads to one of these (`pacing.py` decides, `teach.py` writes):

1. **Teach** when the latest counted answer is a gap and recent answers make success unlikely, or when the learner says they do not know. Predict, explanation with a traced example, fill in the blanks, then an exercise alone. One lesson per gap, each with a different approach.
2. **Recheck** when a gap follows several successes: it may be a slip.
3. **Change course** after three counted gaps in a row on a skill: go to a weak prerequisite, or leave the skill for one exercise.
4. **Practise** otherwise.

Lessons, hints and revisions never count. Only the unaided exercise does. Each exercise is written with a solution, checked by a second call and rewritten once if it fails; the grader is given the solution. A lesson that fails its check twice is not shown. `lessons`, `prepared` and `revisions` hold these beside the turns, whose format is unchanged.

The plan orders practice only. Syntax drills, unaided rechecks and due reviews still come first. A step is finished by two counted successes on exercises set for it.

### One program, one course per process

`TUTOR_COURSE` names the course (`tutor/courses.py`; default `python`). A course is a module with skills, ten diagnostic tasks, units, words for the page and a few switches; `courses.check` refuses one that breaks a rule. `tutor/course_python.py` is the Python course and sends and stores what it did before this existed.

`tutor/course_proofs290.py` is Math 290 with proofs as answers: 8 skills (`p290.*`), 11 units, ten tasks with model proofs that only the grader is sent. Same routes, screens, selector and pacing. What differs:

- No parser. Every skill, notation included, is graded by one model call; the only check in code is that the quote is the learner's own text. Nothing verifies a proof mechanically.
- Prompts come from `tutor/proof_prompts.py`, purposes are `m290_*`, ledger source `loop_turn`, rubric `proofs290-1`.
- Its database is `proofs290_loop.sqlite3` (`TUTOR_COURSE_DB`). `PYTHON_TUTOR_DB` is not read, and the names of the workspace and Python files are refused at start.
- An exercise that fails its check on both drafts, or cannot be checked, is not given: the next exercise stays pending and is written again on request. (The Python course has a parser in front of that check and still gives such an exercise, without its solution.)
- The lesson is written after its exercise, for the step that exercise turns on. The answer to that exercise is recorded as `guided` and does not count; the selector then sets a fresh exercise without a lesson, which does.
- An exercise for Proof strategy or Notation and proof writing is also graded on the skill of its topic (the first mathematical skill of the plan step's unit, else the least certain one), so a mathematical error is not booked as a writing gap.
- The page (`GET /course` tells it which course) shows a plain box with a symbol row and a KaTeX preview in place of the code editor, and no Format button. `/format` returns `code: null`.

## Proof tutor additions

- `GET /api/courses/{id}/learner-model`, `/explain`, `/knowledge-graph`: read-only, and answer only `{"sealed": true}` while independent work is open.
- `POST /api/courses/{id}/chat-session/diagnostic`: a starting-point check of up to five skills. Records evidence, never sets a goal status.
- `POST .../mode`: switch mode (LEARN, PROVE, QUIZ, EXAM, HOMEWORK) or set `hint_level`.
- The chat context sent to the model carries the selector's recommendation, tentative hypotheses and compact evidence cards.
- When no problem is open and the learner names no topic, the application chooses the next question (`Conversation._choose`): the selector's pick within the learner's goal, stored with its reason in `state['why']`. A success with help is followed by one unaided question, a request the learner adds to an answer wins over the pick, "Start review" forces the due skill (leaving homework mode, a lesson or a check, with the open problem parked), and a skill chosen twice without a counted success is passed over once.
- Unread material never changes what an answer counts for. Only a practice or assessment page with no text of its own (under 80 characters beside an unread image counts as none) and no usable machine reading blocks a generated problem; other gaps are saved as `not_compared` in the observation's `detail` (`materials_state.py`).
- The goal loop's own exit gate still sets goal status. The core's `readiness-1` rule is advisory and shown beside it.

## Storage and failure rules

- New tables only (`CREATE TABLE IF NOT EXISTS`). No existing table is changed: named sessions are in `account_sessions`, and the older `sessions` table is left unused.
- Learner rows are never deleted or rewritten. Corrections are appended events.
- Every repeatable write is keyed by an event id or turn number; a replay returns the stored result or 409.
- Provider failure: the Python tutor returns 503 and keeps the draft; the chat stores the request for retry.
- Restart: unfinished chat requests become `retry`, interrupted source maps are re-queued, prepare jobs resume from the failed stage.
- `.env`, `data/`, `290/`, `Asias_class/` and `example/` are never committed; `.gitignore` is an allowlist.

Limits are listed in [RELIABILITY.md](RELIABILITY.md).

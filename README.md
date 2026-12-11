# Tutor Maximus

Tutor Maximus is a personal study workspace for proof writing and introductory Python. Its purpose is to help a learner solve unfamiliar problems independently and revisit those skills after a delay. The proof tutor follows a saved line of reasoning. The Python tutor reads a learner’s pseudocode and Python separately so a missing colon can be addressed while preserving a correct algorithm.

It is built for one learner. It records graded attempts, estimates from them how often the learner succeeds without help on a new task, and uses that estimate to plan practice. It has not been shown to improve learning: no learning outcome has been measured and the estimates are uncalibrated. [What has and has not been validated](docs/RELIABILITY.md).

## How the tutors work

The proof tutor supports guided learning, independent proofs, quizzes, timed exams and homework hints. It records the original answer, assistance, revisions and later attempts. A learner can attach a photo, confirm the transcription, write on a sketchpad, or return to an unfinished proof. A new course can be built from uploaded files: the application maps the materials, builds a course map of skills, definitions and prerequisites with page references, and lists what it could not support or found contradictory.

The Python tutor opens with four short, open-note tasks covering conversion, iteration, object state and recursion. A Python parser decides syntax; the code is parsed and never run. The model reviews the plan and the code against specific factors, and a verdict is kept only when it quotes the learner’s actual text.

Both tutors write graded attempts to an append-only evidence ledger and share one learner model. The Python tutor writes every graded turn. In the proof tutor a chat answer is written only when it was matched to a course requirement, and only its first answer; revisions add no row.

- An observation counts only when it was independent work on a task family not counted before, whether it succeeded or not. Helped, guided, homework and repeated work is recorded and adds nothing. Uncertain grades add nothing.
- Each skill has a Beta estimate from a uniform prior, shown as a 95% range with the number of observations behind it. Below three counted observations the interface says “not enough evidence yet” and shows no point value.
- Retention is a separate tally that moves only when a check at least a day after an earlier success is graded. A deterministic rule sets the next review: 1, 3, 6, 12, 24, then 30 days when each review is passed on or after its due date, halved after a failed delayed check.
- In the Python tutor the next exercise is chosen by ordered rules. In the proof tutor the same rules choose the questions of a starting-point check and give the tutor a recommendation; the model writes chat problems, and the goal loop of the earlier workspace keeps its own scheduler. Both tutors can explain the choice: why this question, what counted and what did not, what is uncertain, and why a skill is or is not ready.

These estimates describe performance on the observed tasks. They are a provisional aid to planning practice and not a prediction of exam performance. AI grades are fallible observations. [The model, its assumptions and what was left out](docs/BAYESIAN-LEARNING.md).

## Run locally

Use Python 3.14. Create a virtual environment, activate it, and install the project dependencies.

~~~sh
python -m venv .venv
# Windows PowerShell
.venv/Scripts/Activate.ps1
# Linux or macOS: source .venv/bin/activate
python -m pip install -r requirements.txt
~~~

Copy .env.example to .env and set DEEPSEEK_API_KEY. Run the proof app and Python app in separate terminals using the virtual environment.

~~~sh
python app.py
python asia_tutor.py
~~~

Open the proof tutor at http://127.0.0.1:8765 and the Python tutor at http://127.0.0.1:8766. A fresh installation creates its own databases. Add authorized study materials through the proof tutor’s interface.

## Model routing

Every model role uses `deepseek-v4-pro` by default, with thinking disabled. `DEEPSEEK_MODEL` changes the default; `DEEPSEEK_COORDINATOR_MODEL`, `DEEPSEEK_FLASH_MODEL` and `DEEPSEEK_VISION_MODEL` override one role each and are described in [.env.example](.env.example) and the [architecture document](docs/ARCHITECTURE.md#model-roles-and-routing).

Image input on `deepseek-v4-pro` was confirmed by one live call with a synthetic image (`python tests/live_vision_model.py`, which needs the real key and is not part of the suite). If a model you configure rejects images, set `DEEPSEEK_VISION_MODEL` to one that accepts them.

## Tests and the offline demo

Neither needs an API key or a network connection. Both use a scripted fake model and a scratch directory; `tests/conftest.py` points every data path away from your own data before anything is imported.

~~~sh
python -m pip install -r requirements-dev.txt
python -m pytest tests -q
python scripts/demo.py --scenario all
~~~

Time in the tests is simulated. A default run reads no private file: tests that need the owner’s own course library or chat export are skipped unless `TUTOR_REAL_DATA_TESTS=1` is set.

Result recorded on 2026-12-11 from a default run with no key and no network: 805 passed, 13 skipped, 0 failed, in about 15 minutes. The 465 tests tracked in this repository all passed. The other 340 passed and the 13 skipped are local tests kept outside the repository; the skipped ones need the owner’s private files.

The demo walks both tutors through five scripted scenarios and asserts each end state (93 scenario assertions and 4 isolation checks): a proof with sound reasoning and an undeclared variable; a sound plan with a broken `def` line; a course built from two uploaded files; a return after a restart and a simulated day; and both tutors explaining themselves. The learner in the demo is the script and every grade is a fixture, so a passing run shows what the application does with a given grade. It is not evidence that anyone learned anything. [What each test and scenario covers](docs/RELIABILITY.md).

## Scripts

| Command | Purpose |
| --- | --- |
| `python scripts/demo.py [--scenario A\|B\|C\|D\|E\|all] [--json OUT] [--keep] [--serve [--ports 8765,8766]]` | the offline walkthrough |
| `python scripts/eval_predictions.py DATABASE [--course ID]` | scores the learner model’s predictions against simple baselines. Opens the file read-only and prints aggregates only; reports `insufficient_data` below 20 scored predictions |
| `python scripts/ingest_course.py --data DIR --course ID --folder PATH [--roles manifest.json] [--title T] [--timeout S]` | indexes a folder of course files, maps them and builds the course map in DIR/workspace.sqlite3. Calls the model. Run with the app stopped. Stops on a manifest entry that matches no file, and refuses a file already saved under another source type |
| `python scripts/backup.py SOURCE DESTINATION` | copies a data directory: the proof tutor’s two databases, files and import profiles, and the Python tutor’s database, whichever are present. Run with the app stopped |
| `python scripts/prepare_source_maps.py`, `python scripts/index_reserved_sources.py` | operator maintenance of source maps and reserved coursework |

## Production and maintenance

The proof tutor and Python tutor share a dedicated EC2 t3.micro. [Proof workspace](https://tutor.rexmaximus.click/) | [Python workspace](https://tutor.rexmaximus.click/asia/) | [Authenticated course materials](https://tutor.rexmaximus.click/asia/materials/). Caddy terminates HTTPS. The two tutors keep their own SQLite state. Course materials, confirmed readings, learner responses, deployment credentials and provider secrets belong in private storage.

Use the local checkout to workshop a change, run the tests and the demo, commit the reviewed source and push to main. The EC2 timer deploys a new main revision and records it after both services pass their health checks; there is no test gate on the server, so main must only receive a revision that passed locally. [Release and recovery procedures](deploy/OPERATIONS.md). Persistent application data lives outside the Git checkout. A source update must preserve the learner’s work: new tables are added, existing tables are not altered and learner rows are not deleted.

## Documents

- [Architecture](docs/ARCHITECTURE.md): the two applications, the shared core, model roles, the evidence ledger, readiness rules and limitations, written from the code.
- [Reliability](docs/RELIABILITY.md): what has been validated and what is hypothetical, with the test behind each failure category.
- [Bayesian learning](docs/BAYESIAN-LEARNING.md): the model as implemented, its assumptions, why BKT, IRT and a forgetting curve were not adopted, and the background research.

## Third-party software

The bundled browser math renderer is KaTeX and the QR encoder is qrcode-generator. Their licenses accompany the libraries in web/vendor.

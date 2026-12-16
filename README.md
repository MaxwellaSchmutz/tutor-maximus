# Tutor Maximus

Two tutors for one learner: a Math 290 proof tutor and an intro Python tutor. Both record graded attempts in an evidence ledger and count only unaided work on new tasks toward a per-skill Beta estimate, which picks the next exercise. A new course can be built from uploaded files.

No learning outcome has been measured and the estimates are uncalibrated. See [what is and isn't validated](docs/RELIABILITY.md).

## Run

Python 3.14. Copy `.env.example` to `.env` and set `DEEPSEEK_API_KEY`.

~~~sh
python -m venv .venv
.venv/Scripts/Activate.ps1        # Linux/macOS: source .venv/bin/activate
python -m pip install -r requirements.txt
python app.py                     # proof tutor, http://127.0.0.1:8765
python asia_tutor.py              # Python tutor, http://127.0.0.1:8766
~~~

## Test

No API key or network needed; both use a scripted fake model.

~~~sh
python -m pip install -r requirements-dev.txt
python -m pytest tests -q
python scripts/demo.py --scenario all
~~~

## Docs

- [Architecture](docs/ARCHITECTURE.md)
- [Learner model](docs/BAYESIAN-LEARNING.md)
- [Reliability and limits](docs/RELIABILITY.md)
- [Operations](deploy/OPERATIONS.md)

KaTeX, qrcode-generator and CodeMirror are bundled under `web/vendor` with their licenses.

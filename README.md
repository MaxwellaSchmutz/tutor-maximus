# Tutor Maximus

One site with a sign-in page and a course list per account. Two tutors sit behind it: a Math 290 proof tutor and an intro Python tutor. Both record graded attempts in an evidence ledger and count only unaided work on new tasks toward a per-skill Beta estimate, which picks the next exercise. A new course can be built from uploaded files.

No learning outcome has been measured and the estimates are uncalibrated. See [what is and isn't validated](docs/RELIABILITY.md).

## Run

Python 3.14. Copy `.env.example` to `.env` and set `DEEPSEEK_API_KEY`.

~~~sh
python -m venv .venv
.venv/Scripts/Activate.ps1        # Linux/macOS: source .venv/bin/activate
python -m pip install -r requirements.txt
python app.py                     # the site: sign-in, course list, workspace. http://127.0.0.1:8765
python python_tutor.py            # Python tutor on its own, http://127.0.0.1:8766
~~~

Math 290 also runs as the same lesson loop as the Python course (diagnostic, study plan, lessons, exercises), with proofs as answers. Start `python_tutor.py` with `TUTOR_COURSE=proofs290` (port 8767, its own file `proofs290_loop.sqlite3` in the data folder) and set `MATH_LOOP_URL=http://127.0.0.1:8767` for `app.py`: the owner's course list then shows it first, at `/course/proofs290/`, and the chat workspace stays at `/workspace`. Proofs are graded by the model only; nothing checks them mechanically.

With `TUTOR_PASSWORD` empty the site opens without sign-in, on loopback only. With it set, `/` is the sign-in page. Two accounts by default: the owner (`TUTOR_OWNER_NAME`, `TUTOR_PASSWORD`) gets the workspace courses, the learner (`TUTOR_LEARNER_NAME`, `TUTOR_LEARNER_PASSWORD`) gets the Python course and cannot sign in until that password is set. To show the Python course inside the site at `/python/`, set `PYTHON_TUTOR_URL=http://127.0.0.1:8766` for `app.py`. See `.env.example`.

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

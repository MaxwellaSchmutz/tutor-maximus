# Tutor Maximus

Tutor Maximus is a personal study workspace for proof writing and introductory Python. Its purpose is to help a learner solve unfamiliar problems independently and revisit those skills after a delay. The proof tutor follows a saved line of reasoning. The Python tutor reads a learner’s pseudocode and Python separately so a missing colon can be addressed while preserving a correct algorithm.

## How the tutors work

The proof tutor supports guided learning, independent proofs, quizzes, timed exams and homework hints. It records the original answer, assistance, revisions and later attempts. A learner can attach a photo, confirm the transcription, write on a sketchpad, or return to an unfinished proof.

The Python tutor opens with four short, open-note tasks covering conversion, iteration, object state and recursion. A Python parser identifies syntax errors. DeepSeek reviews the submitted plan and code against specific factors. A Beta-binomial estimate summarizes reviewed independent observations for each factor. Adaptive practice follows the assessment. These estimates measure performance on the observed tasks. Predicting exam readiness requires evidence on held-out questions and delayed transfer.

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

The public tests exercise the provider adapter and secure phone uploads.

~~~sh
python -m pip install -r requirements-dev.txt
python -m pytest tests -q
~~~

Open the proof tutor at http://127.0.0.1:8765 and the Python tutor at http://127.0.0.1:8766. A fresh installation creates its own databases. Add authorized study materials through the proof tutor’s interface.

## Production and maintenance

The proof tutor and Python tutor share a dedicated EC2 t3.micro. [Proof workspace](https://tutor.rexmaximus.click/) | [Python workspace](https://tutor.rexmaximus.click/asia/) | [Authenticated course materials](https://tutor.rexmaximus.click/asia/materials/). Caddy terminates HTTPS. The two tutors keep their own SQLite state. Course materials, confirmed readings, learner responses, deployment credentials and provider secrets belong in private storage.

Use the local checkout to workshop a change, run the public tests with python -m pytest tests -q, commit the reviewed source and push to main. The EC2 timer deploys a new main revision and records it after both services pass their health checks. [Release and recovery procedures](deploy/OPERATIONS.md). Persistent application data lives outside the Git checkout. A source update must preserve the learner’s work.

The project research covers likelihoods, learning transitions, forgetting, calibration and validation. [Bayesian learning research](docs/BAYESIAN-LEARNING.md).

The architecture document describes the two workspaces, request lifecycle, evidence contracts, failure behavior and operating assumptions. [System design](docs/Tutor-Maximus-System-Design.docx).

## Third-party software

The bundled browser math renderer is KaTeX and the QR encoder is qrcode-generator. Their licenses accompany the libraries in web/vendor.

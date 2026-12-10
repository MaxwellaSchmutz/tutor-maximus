"""Hermetic defaults for every test run; this file is imported before any test module.

Without it a bare `pytest` would resolve tutor.config.DATA to the real data/ folder,
load the real .env and let asia_tutor open data/asia_tutor.sqlite3. The environment is
therefore pointed at a scratch directory before anything imports `tutor`.

TUTOR_REAL_DATA_TESTS=1 opts in to the tests that read the operator's own course
library. In that mode an operator-supplied TUTOR_DATA_DIR is kept; everything else is
still scratch, and .env is still not loaded.
"""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
REAL_DATA = os.environ.get("TUTOR_REAL_DATA_TESTS") == "1"
SCRATCH = Path(tempfile.mkdtemp(prefix="tutor-maximus-tests-"))
atexit.register(shutil.rmtree, SCRATCH, ignore_errors=True)

(SCRATCH / "data").mkdir()
(SCRATCH / "asia").mkdir()
(SCRATCH / "empty.env").write_text("", encoding="utf-8")
if not (REAL_DATA and os.environ.get("TUTOR_DATA_DIR")):
    os.environ["TUTOR_DATA_DIR"] = str(SCRATCH / "data")
os.environ["TUTOR_ENV_FILE"] = str(SCRATCH / "empty.env")
os.environ["ASIA_TUTOR_DB"] = str(SCRATCH / "asia" / "asia_tutor.sqlite3")
# An empty key makes the real adapter refuse before any request; tests inject fakes.
os.environ["DEEPSEEK_API_KEY"] = ""
os.environ["TUTOR_PASSWORD"] = ""
os.environ["TUTOR_PUBLIC_ORIGIN"] = ""
if "tutor.config" in sys.modules:
    raise pytest.UsageError("tutor.config was imported before tests/conftest.py could isolate it.")
for path in (ROOT, TESTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

REAL_LIBRARY = ("test_source_practice.py::test_actual_math290_quiz5_page_in_isolated_workspace",)
# These three assert the content of the owner's private chat exports. The reviewed
# profile is keyed by a SHA-256 of that transcript (tutor/transcript.py context_report)
# or by literal openings of its turns (tutor/older_history.py), so a synthetic profile
# cannot stand in for it. They run only where the private files are provisioned.
PROFILE = {
    "test_plain_chat.py::test_import_report_preserves_cues_uncertainty_and_exact_parent": ("reports", "best_example_current_context.md"),
    "test_plain_chat.py::test_imported_parking_notes_survive_a_resumed_daily_plan": ("reports", "best_example_current_context.md"),
    "test_continuous_chat.py::test_all_older_context_is_restored_and_paged_without_replacing_work": ("older", "example_chats.md"),
}


def provisioned(profile, transcript):
    data = Path(os.environ["TUTOR_DATA_DIR"])
    return (data / "private_imports" / (profile + ".json")).is_file() and (ROOT / "example" / transcript).is_file()


def pytest_collection_modifyitems(config, items):
    for item in items:
        name = item.nodeid.replace("\\", "/").rsplit("/", 1)[-1]
        if name in REAL_LIBRARY and not REAL_DATA:
            item.add_marker(pytest.mark.skip(reason="Reads the operator's real course library; set TUTOR_REAL_DATA_TESTS=1 to run."))
        elif name in PROFILE and not provisioned(*PROFILE[name]):
            item.add_marker(pytest.mark.skip(reason="Needs the private import profile private_imports/%s.json and example/%s, "
                "which are tied to a private transcript and never committed. Run with TUTOR_REAL_DATA_TESTS=1 and "
                "TUTOR_DATA_DIR pointing at a data directory that holds them." % PROFILE[name]))

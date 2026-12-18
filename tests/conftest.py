"""Hermetic defaults for every test run; this file is imported before any test module.

Without it a bare `pytest` would resolve tutor.config.DATA to the real data/ folder,
load the real .env and let python_tutor open data/asia_tutor.sqlite3. The environment is
therefore pointed at a scratch directory before anything imports `tutor`.

TUTOR_REAL_DATA_TESTS=1 opts in to the tests that read the operator's own course
library. In that mode an operator-supplied TUTOR_DATA_DIR is kept and the supplied-history
folder (example/, or TUTOR_EXAMPLE_DIR) is read; everything else is still scratch, and
.env is still not loaded. Without it the supplied-history folder is an empty scratch path.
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
(SCRATCH / "python").mkdir()
(SCRATCH / "empty.env").write_text("", encoding="utf-8")
if not (REAL_DATA and os.environ.get("TUTOR_DATA_DIR")):
    os.environ["TUTOR_DATA_DIR"] = str(SCRATCH / "data")
os.environ["TUTOR_ENV_FILE"] = str(SCRATCH / "empty.env")
os.environ["PYTHON_TUTOR_DB"] = str(SCRATCH / "python" / "asia_tutor.sqlite3")
for _name in ("ASIA_TUTOR_DB", "TUTOR_GATEWAY", "PYTHON_TUTOR_URL", "TUTOR_COURSE", "TUTOR_COURSE_DB", "MATH_LOOP_URL", "TUTOR_ACCOUNTS", "TUTOR_OWNER_NAME", "TUTOR_LEARNER_NAME", "TUTOR_LEARNER_PASSWORD"):
    os.environ.pop(_name, None)      # the developer's shell must not reach a test
# The supplied-history folder holds a private chat export that Conversation.initialize would copy into
# every math290 test database. Only the opt-in real-data run may read it.
if not REAL_DATA:
    os.environ["TUTOR_EXAMPLE_DIR"] = str(SCRATCH / "no-example")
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

# These take their fixture state (the imported turns, the open problem) from what Conversation.initialize imports out of the
# supplied-history folder, and compare it with the private file itself. They cannot run without reading that transcript,
# so like the three above they run only in the opt-in real-data mode. A parametrized test is listed once.
SUPPLIED_HISTORY = (
    "test_continuous_chat.py::test_cursor_has_no_history_ceiling_and_handles_equal_times",
    "test_focused_thread.py::test_import_preserves_original_once_and_survives_restart",
    "test_plain_chat.py::test_context_import_never_overwrites_actual_work",
    "test_plain_chat.py::test_goal_changes_from_chat_are_idempotent_and_proof_goals_are_not_daily_goals",
    "test_plain_chat.py::test_restatement_is_exact_and_cannot_mutate_checkpoint_or_attempts",
    "test_plain_chat.py::test_negated_navigation_never_parks_the_parent",
)


def supplied_history():
    example = Path(os.environ.get("TUTOR_EXAMPLE_DIR") or ROOT / "example")
    return REAL_DATA and (example / "best_example_current_context.md").is_file()


def provisioned(profile, transcript):
    if not REAL_DATA:       # a hermetic run never reads the private transcript, wherever it is
        return False
    data = Path(os.environ["TUTOR_DATA_DIR"])
    example = Path(os.environ.get("TUTOR_EXAMPLE_DIR") or ROOT / "example")
    return (data / "private_imports" / (profile + ".json")).is_file() and (example / transcript).is_file()


def pytest_collection_modifyitems(config, items):
    for item in items:
        name = item.nodeid.replace("\\", "/").rsplit("/", 1)[-1]
        if name in REAL_LIBRARY and not REAL_DATA:
            item.add_marker(pytest.mark.skip(reason="Reads the operator's real course library; set TUTOR_REAL_DATA_TESTS=1 to run."))
        elif name.split("[")[0] in SUPPLIED_HISTORY and not supplied_history():
            item.add_marker(pytest.mark.skip(reason="Reads the private chat export in the supplied-history folder (example/), which a hermetic "
                "run never opens. Run with TUTOR_REAL_DATA_TESTS=1 where that folder is present."))
        elif name in PROFILE and not provisioned(*PROFILE[name]):
            item.add_marker(pytest.mark.skip(reason="Needs the private import profile private_imports/%s.json and example/%s, "
                "which are tied to a private transcript and never committed. Run with TUTOR_REAL_DATA_TESTS=1 and "
                "TUTOR_DATA_DIR pointing at a data directory that holds them." % PROFILE[name]))

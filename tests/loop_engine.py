"""A second copy of the lesson-loop engine for another course, beside the Python one the other tests import."""
import importlib.util
import itertools
import sys
from pathlib import Path

from tutor.demo_provider import DemoProvider

ENGINE = Path(__file__).resolve().parents[1] / "python_tutor.py"
_count = itertools.count()


def load(course, db_path, monkeypatch):
    """Run python_tutor.py again under another module name, for this course and database file.

    The module python_tutor that is already imported is not touched. The environment and the
    module entry are undone by monkeypatch when the test ends.
    """
    monkeypatch.setenv("TUTOR_COURSE", course)
    if db_path is None: monkeypatch.delenv("TUTOR_COURSE_DB", raising=False)       # the course's default file in the data folder
    else: monkeypatch.setenv("TUTOR_COURSE_DB", str(db_path))
    name = "loop_engine_%d" % next(_count)
    spec = importlib.util.spec_from_file_location(name, ENGINE)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


class Recording(DemoProvider):
    """The fake model, also keeping the system prompt of every call as (purpose, system)."""

    def __init__(self, script=None, fail=None):
        super().__init__(script, fail)
        self.systems = []

    def complete(self, purpose, system, context, images=None, max_tokens=3500):
        self.systems.append((purpose, system))
        return super().complete(purpose, system, context, images, max_tokens)

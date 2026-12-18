"""scripts/backup.py on synthetic data directories: what is copied, what is refused, and that the source is left alone."""
import importlib.util
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from tutor.coredb import CoreDB, meta_get, meta_set
from tutor.db import Store

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("backup_script", ROOT / "scripts" / "backup.py")
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

CANARY = "SYNTHETIC-BACKUP-CANARY"


def proof_data(folder):
    store = Store(folder)
    store.put_key("backup_probe", {"note": CANARY})
    (folder / "files" / "source.txt").write_text(CANARY, encoding="utf-8")
    (folder / "private_imports").mkdir()
    (folder / "private_imports" / "reports.json").write_text(json.dumps({"note": CANARY}), encoding="utf-8")
    return store


def python_data(folder):
    folder.mkdir(parents=True, exist_ok=True)
    db = CoreDB(folder / "asia_tutor.sqlite3")
    with db.transaction() as c:
        meta_set(c, "backup_probe", {"note": CANARY})
    return db


def tables(path):
    with closing(sqlite3.connect(path)) as c:
        return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_a_local_data_directory_is_copied_whole_and_the_copies_open(tmp_path):
    data, out = tmp_path / "data", tmp_path / "out"
    proof_data(data)
    python_data(data)
    before = {p.name: p.stat().st_size for p in data.iterdir() if p.is_file()}
    copied = script.backup(data, out)
    assert copied == ["workspace.sqlite3", "grading.sqlite3", "asia_tutor.sqlite3", "files/", "private_imports/"]
    assert tables(out / "workspace.sqlite3") == tables(data / "workspace.sqlite3") and tables(out / "grading.sqlite3") == tables(data / "grading.sqlite3")
    assert meta_get(CoreDB(out / "asia_tutor.sqlite3"), "backup_probe") == {"note": CANARY}
    assert CANARY.encode() in (out / "grading.sqlite3").read_bytes() or CANARY.encode() in (out / "workspace.sqlite3").read_bytes()
    assert (out / "files" / "source.txt").read_text(encoding="utf-8") == CANARY
    assert json.loads((out / "private_imports" / "reports.json").read_text(encoding="utf-8")) == {"note": CANARY}
    listing = (out / "backup.txt").read_text(encoding="utf-8").splitlines()
    assert listing[0].startswith("Tutor Maximus backup ") and listing[1:] == copied
    assert {p.name: p.stat().st_size for p in data.iterdir() if p.is_file() and p.name in before} == before      # the source is only read


def test_the_python_tutors_directory_alone_is_a_valid_source(tmp_path):
    data, out = tmp_path / "python-data", tmp_path / "out"
    python_data(data)
    assert script.backup(data, out) == ["asia_tutor.sqlite3"]
    assert sorted(p.name for p in out.iterdir()) == ["asia_tutor.sqlite3", "backup.txt"]
    assert meta_get(CoreDB(out / "asia_tutor.sqlite3"), "backup_probe") == {"note": CANARY}


def test_a_proof_workspace_without_optional_folders_is_copied(tmp_path):
    data, out = tmp_path / "data", tmp_path / "out"
    Store(data)
    assert script.backup(data, out) == ["workspace.sqlite3", "grading.sqlite3", "files/"]
    assert not (out / "private_imports").exists() and not (out / "asia_tutor.sqlite3").exists()


def test_refusals_write_nothing(tmp_path):
    data, empty = tmp_path / "data", tmp_path / "empty"
    proof_data(data)
    empty.mkdir()
    with pytest.raises(ValueError, match="must be a Tutor Maximus data directory"):
        script.backup(empty, tmp_path / "out-empty")
    with pytest.raises(ValueError, match="outside the source"):
        script.backup(data, data / "inside")
    with pytest.raises(ValueError, match="outside the source"):
        script.backup(data, data)
    half = tmp_path / "half"
    half.mkdir()
    (half / "workspace.sqlite3").write_bytes((data / "workspace.sqlite3").read_bytes())
    with pytest.raises(ValueError, match="needs both"):
        script.backup(half, tmp_path / "out-half")
    assert not (tmp_path / "out-empty").exists() and not (data / "inside").exists() and not (tmp_path / "out-half").exists()
    # An existing destination is never merged into or overwritten.
    (tmp_path / "taken").mkdir()
    with pytest.raises(FileExistsError):
        script.backup(data, tmp_path / "taken")
    assert list((tmp_path / "taken").iterdir()) == []


def test_command_line_reports_what_was_copied_and_exits_two_on_a_bad_source(tmp_path, capsys):
    data = tmp_path / "data"
    proof_data(data)
    assert script.main([str(data), str(tmp_path / "out")]) == 0
    printed = capsys.readouterr().out
    assert "Copied: workspace.sqlite3, grading.sqlite3, files/, private_imports/" in printed and "Keep this directory encrypted" in printed
    with pytest.raises(SystemExit) as stopped:
        script.main([str(tmp_path / "missing"), str(tmp_path / "out2")])
    assert stopped.value.code == 2 and not (tmp_path / "out2").exists()


def test_the_math_lesson_loops_file_is_copied_with_the_workspace(tmp_path):
    data, out = tmp_path / "data", tmp_path / "out"
    proof_data(data)
    with CoreDB(data / "proofs290_loop.sqlite3").transaction() as c:
        meta_set(c, "backup_probe", {"note": CANARY})
    assert script.backup(data, out) == ["workspace.sqlite3", "grading.sqlite3", "proofs290_loop.sqlite3", "files/", "private_imports/"]
    assert meta_get(CoreDB(out / "proofs290_loop.sqlite3"), "backup_probe") == {"note": CANARY}

"""Consistent SQLite backups plus private source files. Run with the app stopped.

    python scripts/backup.py SOURCE DESTINATION

SOURCE is a Tutor Maximus data directory. The proof tutor's holds workspace.sqlite3,
grading.sqlite3 and files/, and private_imports/ where import profiles were provisioned.
The Python tutor's holds asia_tutor.sqlite3. A local data directory holds both. The Math 290
lesson loop keeps proofs290_loop.sqlite3 beside the proof tutor's files. Whatever
is present is copied; a directory with neither store, or with half of the proof tutor's
pair, is refused. DESTINATION must not exist yet and must be outside SOURCE.

Each database is copied with SQLite's backup API and the copy is checked before the
script reports success. The copy holds private learner records: keep it encrypted.
"""
import argparse
import contextlib
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sqlite3
import sys

WORKSPACE = ('workspace.sqlite3', 'grading.sqlite3')
PYTHON = 'asia_tutor.sqlite3'
LOOP = 'proofs290_loop.sqlite3'
FOLDERS = ('files', 'private_imports')


def backup(source, destination):
    """Copy one data directory. Returns the names copied; raises ValueError before anything is written."""
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if source == destination or source in destination.parents:
        raise ValueError('Backup destination must be outside the source data directory.')
    pair = [name for name in WORKSPACE if (source/name).is_file()]
    if pair and len(pair) != len(WORKSPACE):
        raise ValueError('The source holds only one of workspace.sqlite3 and grading.sqlite3; a proof workspace needs both.')
    databases = pair + [name for name in (PYTHON, LOOP) if (source/name).is_file()]
    if not databases:
        raise ValueError('The source must be a Tutor Maximus data directory (workspace.sqlite3 and grading.sqlite3, or asia_tutor.sqlite3).')
    destination.mkdir(parents=True, exist_ok=False)
    for name in databases:
        with contextlib.closing(sqlite3.connect(source/name)) as original, contextlib.closing(sqlite3.connect(destination/name)) as copy:
            original.backup(copy)
            if copy.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError('The copy of %s did not pass its integrity check. Do not rely on this backup.' % name)
    folders = [name for name in FOLDERS if (source/name).is_dir()]
    for name in folders:
        shutil.copytree(source/name, destination/name)
    copied = databases + [name + '/' for name in folders]
    (destination/'backup.txt').write_text('Tutor Maximus backup '+datetime.now(timezone.utc).isoformat()+'\n'+'\n'.join(copied)+'\n', encoding='utf-8')
    return copied


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args(argv)
    try:
        copied = backup(args.source, args.destination)
    except ValueError as error:
        parser.error(str(error))
    print('Copied: '+', '.join(copied))
    print('Private workspace backup complete. Keep this directory encrypted.')
    return 0


if __name__ == '__main__':
    sys.exit(main())

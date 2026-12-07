"""Consistent SQLite backups plus private source files. Run with the app stopped."""
import argparse
import contextlib
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sqlite3

parser = argparse.ArgumentParser()
parser.add_argument('source', type=Path)
parser.add_argument('destination', type=Path)
args = parser.parse_args()
source, destination = args.source.resolve(), args.destination.resolve()
if source == destination or source in destination.parents:
    parser.error('Backup destination must be outside the source data directory.')
destination.mkdir(parents=True, exist_ok=False)
for name in ['workspace.sqlite3', 'grading.sqlite3']:
    if not (source/name).is_file():
        parser.error('The source must be a complete Tutor Maximus data directory.')
    with contextlib.closing(sqlite3.connect(source/name)) as original, contextlib.closing(sqlite3.connect(destination/name)) as backup:
        original.backup(backup)
shutil.copytree(source/'files',destination/'files')
(destination/'backup.txt').write_text('Tutor Maximus backup '+datetime.now(timezone.utc).isoformat(),encoding='utf-8')
print('Private workspace backup complete. Keep this directory encrypted.')

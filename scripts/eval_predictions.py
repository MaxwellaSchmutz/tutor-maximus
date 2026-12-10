"""Score the learner model's predictions against simple baselines for one database.

Opens the SQLite file read-only and prints aggregates only: counts and scores, never
observation ids, quotes, reasons or task families.

    py scripts/eval_predictions.py data/workspace.sqlite3 [--course math290]
"""
import argparse
import contextlib
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tutor import predict_eval

FIELDS = 'obs_id,course_id,skill_id,dimension,family,outcome,condition,created'


def load(path, course=None):
    """Ledger rows with the latest lm_events entry applied, in ledger order. None when there is no ledger."""
    path = Path(path).resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    with contextlib.closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as c:
        c.row_factory = sqlite3.Row
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'lm_observations' not in tables:
            return None
        where, args = (' WHERE course_id=?', (course,)) if course else ('', ())
        rows = [dict(r) for r in c.execute(f'SELECT {FIELDS} FROM lm_observations{where} ORDER BY COALESCE(created,0), rowid', args)]
        events = {}
        if 'lm_events' in tables:
            for r in c.execute('SELECT obs_id, kind FROM lm_events ORDER BY created, rowid'):
                events[r['obs_id']] = r['kind']
    for row in rows:
        kind = events.get(row['obs_id'])
        row['voided'] = kind == 'void'
        if kind == 'downgrade_assisted' and row['condition'] in ('independent_unfamiliar', 'independent_repeat'):
            row['condition'] = 'assisted'
    return [SimpleNamespace(**row) for row in rows]


def summary(path, course=None):
    rows = load(path, course)
    if rows is None:
        return {'ledger': False, 'observations': 0, 'overall': predict_eval.report([]), 'courses': {}}
    courses = sorted({o.course_id for o in rows})
    return {'ledger': True, 'observations': len(rows), 'overall': predict_eval.report(rows),
            'courses': {cid: predict_eval.report([o for o in rows if o.course_id == cid]) for cid in courses}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('database', type=Path, help='workspace.sqlite3 or asia_tutor.sqlite3; opened read-only')
    parser.add_argument('--course', default=None)
    args = parser.parse_args(argv)
    try:
        out = summary(args.database, args.course)
    except FileNotFoundError:
        parser.error('No database file at that path.')
    except sqlite3.Error as exc:
        parser.error(f'Could not read the database: {type(exc).__name__}.')
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

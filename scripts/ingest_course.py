"""Index a folder of course material, map it and build the course's knowledge graph.

    py scripts/ingest_course.py --data DIR --course ID --folder PATH [--roles manifest.json]

Every PDF, text, Markdown, Python and image file under PATH is saved as a course source
in DIR (the same store the tutor uses: DIR/workspace.sqlite3 and DIR/files), indexed,
mapped and consolidated into the knowledge graph of course ID. The course row is created
when it does not exist. A re-run skips files already saved, reuses every cached model
result and makes no model call when nothing changed.

The manifest is a JSON object from a file's path relative to PATH (forward slashes), or
its bare name, to a source type: book, notes, practice, assessment, key or learner_work.
"*" sets the default; without it the default is notes. Key and learner-work files are
stored but never enter the graph.

The graph describes the material. It does not replace a seeded course's reviewed skills:
for the Python course the six seeded skills remain the assessed layer.

Prints one JSON object of counts and file names, never file content. Exit code 0 when the
graph is current, 1 when mapping did not finish or the model was unavailable, 2 on bad input.
"""
import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tutor.ai import AIUnavailable
from tutor.context_upload import CHUNK_BYTES, EXTENSIONS, ROLES, ContextUploads
from tutor.db import Store
from tutor.kg_extract import KnowledgeBuilder
from tutor.source_digest import SourceDigests
from tutor.sources import Sources


def load_roles(path):
    if path is None:
        return {}
    roles = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(roles, dict) or any(not isinstance(k, str) or v not in ROLES for k, v in roles.items()):
        raise ValueError('The roles manifest must map file names to one of: ' + ', '.join(sorted(ROLES)))
    return roles


def files(folder):
    return sorted(p for p in Path(folder).rglob('*') if p.is_file() and p.suffix.lower() in EXTENSIONS)


def save(uploads, course_id, path, name, role):
    """Save and index one file through the ordinary upload path. Returns its upload row."""
    h = hashlib.sha256()
    with path.open('rb') as inp:
        while block := inp.read(1024 * 1024):
            h.update(block)
    row = uploads.create(course_id, {'name': name, 'size': path.stat().st_size, 'role': role,
                                     'event_id': f'ingest-{h.hexdigest()[:40]}-{role}'})
    with path.open('rb') as inp:
        inp.seek(row['offset'])
        while row['status'] == 'uploading' and row['offset'] < row['size']:
            chunk = inp.read(CHUNK_BYTES)
            row = uploads.put(course_id, row['id'], row['offset'], hashlib.sha256(chunk).hexdigest(), chunk)
    row, run = uploads.queue(course_id, row['id'])
    if run:
        uploads.index(course_id, row['id'])
    return uploads.public(uploads.row(course_id, row['id']))


def run(data, course_id, folder, roles=None, ai=None, title=None, timeout=3600.0, poll=1.0):
    """Returns the printed report. ai is any provider with complete(); the default is the configured model."""
    folder = Path(folder)
    if not folder.is_dir():
        raise ValueError('The folder does not exist.')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', course_id):
        raise ValueError('Use a course id of letters, digits, hyphens and underscores.')
    roles = roles or {}
    store = Store(data)
    Sources(store)
    if ai is None:
        from tutor import config
        from tutor.ai import DeepSeek
        flash, pro = DeepSeek(store, model=config.FLASH_MODEL), DeepSeek(store, model=config.COORDINATOR_MODEL)
    else:
        flash = pro = ai
    uploads, digests = ContextUploads(store), SourceDigests(store, flash, pro)
    uploads.digests = digests
    report = {'course': course_id, 'uploads': {}, 'problems': []}
    try:
        if not store.one('SELECT id FROM courses WHERE id=?', (course_id,)):
            store.execute('INSERT INTO courses (id,title,goal,scope,deadline,minutes,created,status) VALUES (?,?,?,?,?,?,?,?)',
                          (course_id, title or course_id, '', '', '', 30, time.time(), 'needs_preparation'))
        for path in files(folder):
            relative = path.relative_to(folder).as_posix()
            role = roles.get(relative, roles.get(path.name, roles.get('*', 'notes')))
            name = relative.replace('/', ' - ')[-255:]
            try:
                row = save(uploads, course_id, path, name, role)
                status, error = row['status'], row['error']
            except HTTPException as exc:
                status, error = 'rejected', str(exc.detail)
            report['uploads'][status] = report['uploads'].get(status, 0) + 1
            if status not in ('ready', 'partial'):
                report['problems'].append({'name': name, 'status': status, 'error': error})
        digests.enqueue_course(course_id, retry=True)
        deadline = time.monotonic() + timeout
        state = digests.status(course_id)
        while state['waiting'] and time.monotonic() < deadline:
            time.sleep(poll)
            state = digests.status(course_id)
        report['digests'] = {k: v for k, v in state.items() if k != 'sources'}
        report['problems'] += [{'name': s['name'], 'status': 'map ' + str(s['status']), 'error': s['error'] or ''}
                               for s in state['sources'] if s['status'] in ('failed', 'unreadable')]
        if state['waiting']:
            report['build'] = {'status': 'not_run', 'reason': 'Source mapping did not finish in time. Run again to resume.'}
            return report
        try:
            report['build'] = KnowledgeBuilder(store, pro, digests).build(course_id)
        except AIUnavailable as exc:
            report['build'] = {'status': 'not_run', 'reason': str(exc)}
        return report
    finally:
        digests.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--data', type=Path, required=True, help='data directory of the tutor store')
    parser.add_argument('--course', required=True, help='course id; created when absent')
    parser.add_argument('--folder', type=Path, required=True, help='folder of course material')
    parser.add_argument('--roles', type=Path, help='JSON manifest: file name -> source type')
    parser.add_argument('--title', help='title for a course this run creates')
    parser.add_argument('--timeout', type=float, default=3600.0, help='seconds to wait for source mapping')
    args = parser.parse_args(argv)
    try:
        report = run(args.data, args.course, args.folder, load_roles(args.roles), title=args.title, timeout=args.timeout)
    except (OSError, ValueError) as exc:
        print(json.dumps({'error': str(exc)}))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0 if report['build'].get('status') in ('complete', 'unchanged', 'empty') else 1


if __name__ == '__main__':
    sys.exit(main())

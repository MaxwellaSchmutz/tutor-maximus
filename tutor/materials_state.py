"""What is still unread in a course's materials.

An unread page never changes what a learner's own work shows. It matters only for copies: a generated
problem cannot be compared with a page nobody has read. A practice or assessment page with no text of its
own and no usable machine reading blocks generation; any smaller gap is a note kept with the evidence.
"""
import json

INCOMPLETE_STATUSES=('uploading','indexing','partial','unreadable','failed','cancel_requested')
PROTECTED=('practice','assessment')
READ_STATUSES=('readable','blank','work_only','no_question')   # of source_problem_reads: the page's questions are known
STRAY_TEXT=80   # characters: a practice or assessment page with less is a scan with a header or a stamp until it is read


def incomplete_materials(c, course_id):
    names={r['name'] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {'context_uploads','context_deferred'}<=names:return []
    placeholders=','.join('?' for _ in INCOMPLETE_STATUSES)
    result=[dict(r) for r in c.execute(f'''SELECT u.id,u.name,u.role,u.status,
        EXISTS(SELECT 1 FROM context_deferred d WHERE d.upload_id=u.id) AS deferred
        FROM context_uploads u WHERE u.course_id=? AND u.role!='key' AND
        (EXISTS(SELECT 1 FROM context_deferred d WHERE d.upload_id=u.id) OR u.unreadable_units>0 OR u.status IN ({placeholders}))
        ORDER BY u.created''',(course_id,*INCOMPLETE_STATUSES)).fetchall()]
    if 'source_digests' in names:
        for r in c.execute('''SELECT s.id,s.name,s.role,d.status,0 AS deferred
            FROM source_digests d JOIN course_sources s ON s.id=d.source_id
            WHERE s.course_id=? AND s.role!='key' AND d.status!='ready'
            AND s.id NOT IN (SELECT source_id FROM context_uploads WHERE course_id=? AND source_id!='')''',(course_id,course_id)):
            result.append(dict(r))
    return result


def digest_reads(body):
    """True when a source-map unit describes what is on the page, not only that it could not be read."""
    if isinstance(body.get('readable'),bool):return body['readable']
    # Units saved before that field: doubts and nothing found on the page is not a reading.
    return bool(body.get('topics') or body.get('definitions') or body.get('exercise_refs') or not body.get('uncertainties'))


def transcription_reads(text):
    """True when a machine transcription holds more than unreadable markers."""
    return len(text.replace('[?]','').strip())>=20


def unread_protected_pages(c, course_id):
    """Practice and assessment pages with no text of their own and no usable machine reading. Material set aside is left out.

    An uploaded page with unread visual content and only a few characters of text (a page number, a scanner's stamp) counts as having none.
    """
    names={r['name'] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    text='trim(p.text,char(9,10,12,13,32))';bare=text+"=''"
    if 'context_page_flags' in names:bare='('+bare+' OR length('+text+')<%d AND EXISTS (SELECT 1 FROM context_page_flags f WHERE f.source_id=s.id AND f.page=p.pdf_page))'%STRAY_TEXT
    unread=[]
    for r in c.execute("""SELECT p.id,s.id AS source_id,s.name,s.hash,p.pdf_page FROM source_pages p JOIN course_sources s ON s.id=p.source_id
            WHERE s.course_id=? AND s.role IN (?,?) AND COALESCE(json_extract(s.metadata,'$.deferred'),0)!=1 AND """+bare+' ORDER BY s.id,p.pdf_page',(course_id,*PROTECTED)).fetchall():
        if 'source_digest_units' in names and any(digest_reads(json.loads(u['body'])) for u in c.execute(
                'SELECT body FROM source_digest_units WHERE source_id=? AND part_id=?',(r['source_id'],r['id']+'@visual'))):continue
        if 'context_readings' in names and any(transcription_reads(u['proposed']) for u in c.execute(
                'SELECT t.proposed FROM context_readings t JOIN context_uploads x ON x.id=t.upload_id WHERE x.source_id=? AND t.page=?',(r['source_id'],r['pdf_page']))):continue
        if 'source_problem_reads' in names and c.execute('SELECT 1 FROM source_problem_reads WHERE page_id=? AND source_hash=? AND status IN (?,?,?,?)',
                (r['id'],r['hash'],*READ_STATUSES)).fetchone():continue
        unread.append({k:r[k] for k in ('id','source_id','name','pdf_page')})
    return unread


def not_compared(c, course_id):
    """Names of sources with reserved problems that a new problem cannot be fully compared with, for the note on its evidence."""
    found=[r['name'] for r in incomplete_materials(c,course_id) if r['role'] in ('book',*PROTECTED)]
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_problem_reads'").fetchone():
        found+=[r['name'] for r in c.execute("""SELECT DISTINCT s.name FROM source_problem_reads q JOIN source_pages p ON p.id=q.page_id
            JOIN course_sources s ON s.id=p.source_id WHERE s.course_id=? AND s.role!='key' AND q.status='uncertain'""",(course_id,)).fetchall()]
    return list(dict.fromkeys(found))

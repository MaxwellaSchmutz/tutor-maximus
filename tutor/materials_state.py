"""What is still unread in a course's materials.

An unread page never changes what a learner's own work shows. It matters only for copies: a generated
problem cannot be compared with a page nobody has read. A practice or assessment page with no text and
no machine reading blocks generation; any smaller gap is a note kept with the evidence.
"""

INCOMPLETE_STATUSES=('uploading','indexing','partial','unreadable','failed','cancel_requested')
PROTECTED=('practice','assessment')
READ_STATUSES=('readable','blank','work_only','no_question')   # of source_problem_reads: the page's questions are known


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


def unread_protected_pages(c, course_id):
    """Practice and assessment pages with neither text nor a machine reading. Material set aside is left out."""
    names={r['name'] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    known=[]
    if 'source_digest_units' in names:known.append("SELECT 1 FROM source_digest_units u WHERE u.page_id=p.id")
    if 'context_readings' in names:known.append("SELECT 1 FROM context_readings r JOIN context_uploads x ON x.id=r.upload_id WHERE x.source_id=s.id AND r.page=p.pdf_page AND trim(r.proposed)!=''")
    if 'source_problem_reads' in names:known.append("SELECT 1 FROM source_problem_reads q WHERE q.page_id=p.id AND q.source_hash=s.hash AND q.status IN ("+','.join(repr(x) for x in READ_STATUSES)+")")
    return [dict(r) for r in c.execute("""SELECT p.id,s.id AS source_id,s.name,p.pdf_page FROM source_pages p JOIN course_sources s ON s.id=p.source_id
        WHERE s.course_id=? AND s.role IN (?,?) AND COALESCE(json_extract(s.metadata,'$.deferred'),0)!=1 AND trim(p.text,char(9,10,12,13,32))=''"""
        +''.join(' AND NOT EXISTS ('+sql+')' for sql in known)+' ORDER BY s.id,p.pdf_page',(course_id,*PROTECTED)).fetchall()]


def not_compared(c, course_id):
    """Names of sources with reserved problems that a new problem cannot be fully compared with, for the note on its evidence."""
    found=[r['name'] for r in incomplete_materials(c,course_id) if r['role'] in ('book',*PROTECTED)]
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_problem_reads'").fetchone():
        found+=[r['name'] for r in c.execute("""SELECT DISTINCT s.name FROM source_problem_reads q JOIN source_pages p ON p.id=q.page_id
            JOIN course_sources s ON s.id=p.source_id WHERE s.course_id=? AND s.role!='key' AND q.status='uncertain'""",(course_id,)).fetchall()]
    return list(dict.fromkeys(found))

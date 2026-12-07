"""Conservative evidence handling while course materials are incomplete."""
import json
from .db import dumps


INCOMPLETE_STATUSES=('uploading','indexing','partial','unreadable','failed','cancel_requested')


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


def taint_active(c,course_id,now):
    """Remember incompleteness during an active task even after files recover."""
    tables={r['name'] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'chat_sessions' in tables:
        for session in c.execute("SELECT id,state FROM chat_sessions WHERE course_id=? AND status!='ended'",(course_id,)).fetchall():
            state=json.loads(session['state']);pending=state.get('pending') or {}
            if state.get('episode_id') and state.get('problem_status')=='open':
                ids=state.setdefault('deferred_tainted_episodes',[])
                if state['episode_id'] not in ids:ids.append(state['episode_id'])
            if pending.get('event_id'):
                ids=state.setdefault('deferred_tainted_events',[])
                if pending['event_id'] not in ids:ids.append(pending['event_id'])
            c.execute('UPDATE chat_sessions SET state=?,revision=revision+1,updated=? WHERE id=?',(dumps(state),now,session['id']))
    if 'study_sessions' in tables:
        cols={r['name'] for r in c.execute('PRAGMA table_info(study_sessions)')}
        if {'course_id','status','id','state'}<=cols:
            for session in c.execute("SELECT id,status,state FROM study_sessions WHERE course_id=? AND status NOT IN ('closed','complete','suspended')",(course_id,)).fetchall():
                state=json.loads(session['state']);pack_id=state.get('pack_id')
                if pack_id and 'study_questions' in tables:
                    ids=state.setdefault('incomplete_material_question_ids',[])
                    for q in c.execute('SELECT id FROM study_questions WHERE session_id=? AND pack_id=?',(session['id'],pack_id)).fetchall():
                        if q['id'] not in ids:ids.append(q['id'])
                if session['status']=='preparing':state['incomplete_material_generation']=True
                c.execute('UPDATE study_sessions SET state=? WHERE id=?',(dumps(state),session['id']))
    if 'assignments' in tables:
        for assignment in c.execute('SELECT id,settings FROM assignments WHERE course_id=? AND closed=0',(course_id,)).fetchall():
            settings=json.loads(assignment['settings']);settings['deferred_evidence_tainted']=True
            c.execute('UPDATE assignments SET settings=? WHERE id=?',(dumps(settings),assignment['id']))

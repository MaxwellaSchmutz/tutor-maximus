"""Explicit, source-backed assessment practice with learner-confirmed readings.

This path never treats a generated restatement or a reservation-catalog
fallback as an original question. Source previews remain exposure evidence,
even if the learner cancels. A source-backed attempt is never credited as
unfamiliar independent transfer merely because it is completed correctly.
"""
import json
import re
import time
from copy import deepcopy
from pathlib import Path

import fitz
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from .ai import AIUnavailable
from .db import digest, dumps, uid


_NUMBERED = re.compile(r'(?m)^[ \t]*(\d{1,3})[.)][ \t]+')
_ANSWER_SECTION = re.compile(r'(?im)^\s*(?:answer\s+key|solutions?|answers?)(?:\s+key)?\s*(?:[:.]|$)')


def numbered_questions(text):
    """Return exact page substrings, never a reconstruction or an answer key."""
    if not isinstance(text, str) or _ANSWER_SECTION.search(text):
        return []
    starts = list(_NUMBERED.finditer(text))
    result = []
    for index, match in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(text)
        raw = text[match.start():end].strip()
        if 8 <= len(raw) <= 6000:
            result.append({'reference':match[1]+'@'+str(match.start()),
                           'label':'Question '+match[1], 'text':raw})
    return result


class SourcePractice:
    def __init__(self, conversation, sources):
        self.conversation, self.sources = conversation, sources
        self.store = conversation.store
        with self.store.connect() as c:
            c.executescript('''
                CREATE TABLE IF NOT EXISTS source_practice_previews (
                  id TEXT PRIMARY KEY,session_id TEXT NOT NULL,course_id TEXT NOT NULL,
                  event_id TEXT NOT NULL,fingerprint TEXT NOT NULL,source_id TEXT NOT NULL,
                  source_hash TEXT NOT NULL,source_name TEXT NOT NULL,page INTEGER NOT NULL,
                  page_label TEXT NOT NULL,page_hash TEXT NOT NULL,reference TEXT NOT NULL,
                  extracted TEXT NOT NULL,confirmed TEXT NOT NULL,visual_unconfirmed INTEGER NOT NULL,
                  image_available INTEGER NOT NULL,checkpoint TEXT NOT NULL,status TEXT NOT NULL,
                  episode_id TEXT NOT NULL,created REAL NOT NULL,UNIQUE(session_id,event_id));
                CREATE TABLE IF NOT EXISTS source_practice_provenance (
                  episode_id TEXT PRIMARY KEY,preview_id TEXT NOT NULL,source_id TEXT NOT NULL,
                  source_hash TEXT NOT NULL,source_name TEXT NOT NULL,page INTEGER NOT NULL,
                  page_label TEXT NOT NULL,reference TEXT NOT NULL,extracted TEXT NOT NULL,
                  confirmed TEXT NOT NULL,user_corrected INTEGER NOT NULL,created REAL NOT NULL);
            ''')

    @staticmethod
    def _valid_id(value):
        return isinstance(value,str) and 0 < len(value) <= 150 and bool(re.fullmatch(r'[\w.-]+',value))

    def _session(self, course_id, sid, c=None):
        row = self.conversation.row(sid, course_id, c=c)
        st = row['state']
        if row['status'] == 'ended':
            raise HTTPException(409,'Open the saved conversation first.')
        if st.get('pending') or st.get('pending_reading'):
            raise HTTPException(409,'Finish the saved response before choosing a source problem.')
        if row['mode'] in ('EXAM','HOMEWORK'):
            raise HTTPException(409,'Finish the exam or use Learn mode before choosing a course problem.')
        if st.get('detour'):
            raise HTTPException(409,'Finish or leave the learning stop before choosing another problem.')
        if (row['mode'] in ('PROVE','QUIZ') or st.get('uncued')) and st.get('problem_status')=='open':
            raise HTTPException(409,'Finish the current independent problem before opening another source.')
        if c:
            legacy=c.execute("""SELECT 1 FROM study_sessions WHERE status NOT IN ('closed','complete','suspended')
                AND (mode IN ('PROVE','QUIZ','EXAM') OR json_extract(state,'$.loop.independent')=1) LIMIT 1""").fetchone()
            others=c.execute("SELECT id,mode,state FROM chat_sessions WHERE status!='ended' AND id!=?",(sid,)).fetchall()
            if legacy or any(r['mode'] in ('PROVE','QUIZ') or (r['mode']=='EXAM' and not json.loads(r['state']).get('exam_submitted')) or
                             (json.loads(r['state']).get('uncued') and not json.loads(r['state']).get('problem_started')) for r in others):
                raise HTTPException(403,'Finish the active independent work before opening another source.')
        else:
            if self.conversation.independent_seal(sid):
                raise HTTPException(403,'Finish the active independent work before opening another source.')
            legacy=self.store.one("""SELECT 1 FROM study_sessions WHERE status NOT IN ('closed','complete','suspended')
                AND (mode IN ('PROVE','QUIZ','EXAM') OR json_extract(state,'$.loop.independent')=1) LIMIT 1""")
            if legacy:raise HTTPException(403,'Finish the active independent work before opening another source.')
        return row

    def _source(self, course_id, source_id, c=None):
        sql="SELECT * FROM course_sources WHERE id=? AND course_id=? AND role IN ('practice','assessment') AND COALESCE(json_extract(metadata,'$.deferred'),0)!=1"
        row=dict(value) if c and (value:=c.execute(sql,(source_id,course_id)).fetchone()) else (None if c else self.store.one(sql,(source_id,course_id)))
        if not row:raise HTTPException(404,'Practice or assessment source not found.')
        return row

    def _page(self, source, page, c=None):
        if type(page) is not int or not 1<=page<=source['pages']:
            raise HTTPException(404,'Source page not found.')
        sql='SELECT * FROM source_pages WHERE source_id=? AND pdf_page=?'
        found=c.execute(sql,(source['id'],page)).fetchone() if c else self.store.one(sql,(source['id'],page))
        if not found:raise HTTPException(404,'Source page not found.')
        return dict(found)

    def _image_info(self, source, page):
        meta=json.loads(source['metadata']);path=self.store.root/'files'/source['path']
        if meta.get('kind')=='text':return False,False
        if meta.get('kind')=='image':return True,True
        if path.suffix.lower()!='.pdf':return False,False
        try:
            with fitz.open(path) as pdf:
                p=pdf[page-1]; visual=bool(p.get_images() or len(p.get_drawings())>2)
            if meta.get('context_upload'):
                flag=self.store.one('SELECT 1 FROM context_page_flags WHERE source_id=? AND page=?',(source['id'],page))
                return True,bool(flag)
            return True,visual
        except (OSError,RuntimeError,ValueError,IndexError):
            return False,True

    def list_sources(self,course_id,sid):
        self._session(course_id,sid)
        return self.store.rows("SELECT id,name,role,pages FROM course_sources WHERE course_id=? AND role IN ('practice','assessment') AND COALESCE(json_extract(metadata,'$.deferred'),0)!=1 ORDER BY name",(course_id,))

    def questions(self,course_id,sid,source_id,page):
        self._session(course_id,sid);source=self._source(course_id,source_id);value=self._page(source,page)
        if _ANSWER_SECTION.search(value['text']):
            raise HTTPException(409,'This page may contain answers. Choose a blank practice or assessment page.')
        return [{'reference':q['reference'],'label':q['label']} for q in numbered_questions(value['text'])]

    def preview(self,course_id,sid,body):
        if not isinstance(body,dict) or set(body)-{'source_id','page','reference','event_id'}:
            raise HTTPException(422,'Choose a source, page, and question.')
        source_id=body.get('source_id');page=body.get('page');reference=body.get('reference');event_id=body.get('event_id')
        if not self._valid_id(event_id) or not isinstance(source_id,str) or not isinstance(reference,str) or len(reference)>150:
            raise HTTPException(422,'Choose a valid source question and request ID.')
        fingerprint=digest(body); row=self._session(course_id,sid);source=self._source(course_id,source_id);value=self._page(source,page)
        if _ANSWER_SECTION.search(value['text']):
            raise HTTPException(409,'This page may contain answers. Choose a blank practice or assessment page.')
        candidates=numbered_questions(value['text'])
        selected=next((q for q in candidates if q['reference']==reference),None)
        if reference=='manual': selected={'reference':'manual','label':'User-confirmed question','text':''}
        if not selected:raise HTTPException(404,'That question could not be found on this page.')
        image,visual=self._image_info(source,page)
        if not value['text'].strip():visual=True
        if row['mode'] in ('PROVE','QUIZ') and (visual or reference=='manual'):
            raise HTTPException(409,'Review uncertain source pages in Learn mode before starting independent practice.')
        now=time.time();preview_id=uid('source_preview_')
        checkpoint={k:row['state'].get(k) for k in ('context_id','current_problem','problem_status','detour')}
        checkpoint.update({'mode':row['mode'],'goal':row['goal'],
                           'continuation_possible':reference=='manual' or bool(candidates and reference==candidates[-1]['reference'] and page<source['pages'])})
        with self.store.transaction() as c:
            row=self._session(course_id,sid,c);live=self._source(course_id,source_id,c);page_row=self._page(live,page,c)
            existing=c.execute('SELECT * FROM source_practice_previews WHERE session_id=? AND event_id=?',(sid,event_id)).fetchone()
            if existing:
                if existing['fingerprint']!=fingerprint:raise HTTPException(409,'This preview request ID was used for a different question.')
                return self.public(dict(existing))
            if live['hash']!=source['hash'] or digest(page_row['text'])!=digest(value['text']):
                raise HTTPException(409,'The source changed. Refresh the question list and try again.')
            if row['state'].get('context_id')!=checkpoint['context_id'] or row['mode']!=checkpoint['mode']:
                raise HTTPException(409,'The conversation changed. Open the source picker again.')
            c.execute('UPDATE source_pages SET accessed=? WHERE id=?',(now,page_row['id']))
            c.execute('INSERT INTO source_practice_previews VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (preview_id,sid,course_id,event_id,fingerprint,source_id,source['hash'],source['name'],page,value['label'],digest(value['text']),reference,
                 selected['text'],'',int(visual),int(image),dumps(checkpoint),'offered','',now))
            record=c.execute('SELECT * FROM source_practice_previews WHERE id=?',(preview_id,)).fetchone()
        return self.public(dict(record))

    @staticmethod
    def public(preview):
        image=(f"/api/courses/{preview['course_id']}/chat-session/{preview['session_id']}/source-practice/previews/{preview['id']}/image" if preview['image_available'] else None)
        checkpoint=json.loads(preview['checkpoint'])
        return {'id':preview['id'],'reading':preview['confirmed'] or preview['extracted'],
                'source_name':preview['source_name'],'page':preview['page'],'label':preview['page_label'],
                'reference':preview['reference'],'visual_unconfirmed':bool(preview['visual_unconfirmed']),
                'continuation_possible':bool(checkpoint.get('continuation_possible')),
                'image_url':image,'requires_confirmation':True,'status':preview['status']}

    def image(self,course_id,sid,preview_id):
        row=self._session(course_id,sid)
        if row['mode']!='LEARN':raise HTTPException(403,'Review source page images in Learn mode.')
        preview=self.store.one('SELECT * FROM source_practice_previews WHERE id=? AND session_id=? AND course_id=?',(preview_id,sid,course_id))
        if not preview or not preview['image_available']:raise HTTPException(404,'Source image is not available.')
        source=self._source(course_id,preview['source_id']);self._page(source,preview['page'])
        if source['hash']!=preview['source_hash']:raise HTTPException(409,'The source changed. Choose the question again.')
        return self.sources.page_image(course_id,preview['source_id'],preview['page'])

    @staticmethod
    def _homework_state(c):
        study=[dict(r) for r in c.execute("SELECT id,state FROM study_sessions WHERE mode='HOMEWORK' ORDER BY id")]
        chats=[dict(r) for r in c.execute('SELECT id,state FROM chat_sessions ORDER BY id')]
        return digest({'study':study,'chats':chats})

    def confirm(self,course_id,sid,body):
        if not isinstance(body,dict) or set(body)-{'preview_id','event_id','reading','park_current','uncued'}:
            raise HTTPException(422,'Confirm the source reading and whether to park the current problem.')
        pid=body.get('preview_id');event_id=body.get('event_id');reading=body.get('reading');park=body.get('park_current',False);uncued=body.get('uncued',False)
        if not self._valid_id(pid) or not self._valid_id(event_id) or not isinstance(reading,str) or not 8<=len(reading.strip())<=6000 or type(park) is not bool or type(uncued) is not bool:
            raise HTTPException(422,'Confirm a complete question and a valid request ID.')
        if '[?]' in reading:raise HTTPException(422,'Resolve unreadable notation before confirming this question.')
        reading=reading.strip();fingerprint=digest(body)
        preview=self.store.one('SELECT * FROM source_practice_previews WHERE id=? AND session_id=? AND course_id=?',(pid,sid,course_id))
        if not preview:raise HTTPException(404,'Source preview not found.')
        with self.store.connect() as c:
            previous=c.execute('SELECT hash FROM chat_requests WHERE session_id=? AND event_id=?',(sid,event_id)).fetchone()
            if previous:
                if previous['hash']!=fingerprint:raise HTTPException(409,'That request ID was used for different content.')
                return self.conversation.view(sid,course_id)
            homework_before=self._homework_state(c)
        try:
            if self.conversation._is_saved_homework(preview['extracted'],reading):
                raise HTTPException(409,'This matches identified homework. Continue it in Homework mode for hints only.')
        except AIUnavailable:
            raise HTTPException(503,'This problem could not be separated from saved homework. Your place is preserved; retry.') from None
        now=time.time();episode=uid('episode_')
        with self.store.transaction() as c:
            row=self._session(course_id,sid,c);st=row['state']
            previous=c.execute('SELECT hash FROM chat_requests WHERE session_id=? AND event_id=?',(sid,event_id)).fetchone()
            if previous:
                if previous['hash']!=fingerprint:raise HTTPException(409,'That request ID was used for different content.')
                return self.conversation.view(sid,course_id)
            if self._homework_state(c)!=homework_before:raise HTTPException(409,'Saved work changed during the check. Retry confirmation.')
            p=c.execute('SELECT * FROM source_practice_previews WHERE id=? AND session_id=? AND course_id=?',(pid,sid,course_id)).fetchone()
            if not p or p['status']!='offered':raise HTTPException(409,'This source preview was already used. Choose another question.')
            source=self._source(course_id,p['source_id'],c);page=self._page(source,p['page'],c)
            if source['hash']!=p['source_hash'] or digest(page['text'])!=p['page_hash']:
                raise HTTPException(409,'The source changed. Review the question again.')
            before=json.loads(p['checkpoint'])
            if any(st.get(k)!=before.get(k) for k in ('context_id','current_problem','problem_status','detour')) or row['mode']!=before['mode'] or row['goal']!=before['goal']:
                raise HTTPException(409,'The conversation changed. Review the question again.')
            if st.get('current_problem') and st.get('problem_status')=='open':
                if not park:raise HTTPException(409,'Choose whether to park the current problem before starting this one.')
                st.setdefault('parked_problems',[]).append({'current_problem':st['current_problem'],'context_id':st.get('context_id'),
                    'episode_id':st.get('episode_id'),'last_justified':st.get('last_justified',''),
                    'next_obstacle':st.get('next_obstacle',''),'detour':deepcopy(st.get('detour')),
                    'parked_at':now,'reason':'learner chose a course problem'})
            st.update({'context_id':episode,'episode_id':episode,'current_problem':reading,'problem_status':'open',
                       'problem_started':False,'last_justified':'','next_obstacle':'','detour':None,'uncued':bool(uncued and row['mode']=='LEARN')})
            c.execute('INSERT INTO chat_episodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (episode,sid,course_id,reading,'course_assessment',row['mode'],'','',dumps([]),dumps([]),'unassessed',0,0,now,None,None,1))
            source_note={'id':page['id'],'title':source['name'],'authors':'','page':page['label'],
                         'pdf_page':None if json.loads(source['metadata']).get('kind') in ('text','image') else p['page'],
                         'section':'','visual_unconfirmed':bool(p['visual_unconfirmed']),
                         'source_confirmed':True,'user_corrected':reading!=p['extracted']}
            c.execute('INSERT INTO chat_messages VALUES (?,?,?,?,?,?,?)',(uid('msg_'),sid,'assistant',reading,'course_problem',
                dumps({'context_id':episode,'citations':[source_note]}),now))
            c.execute('INSERT INTO source_practice_provenance VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                (episode,pid,source['id'],source['hash'],source['name'],p['page'],p['page_label'],p['reference'],p['extracted'],reading,int(reading!=p['extracted']),now))
            c.execute("UPDATE source_practice_previews SET status='confirmed',confirmed=?,episode_id=? WHERE id=?",(reading,episode,pid))
            c.execute('INSERT INTO chat_requests VALUES (?,?,?,?,?,?,?,?)',(sid,event_id,fingerprint,'source_practice','done',dumps(body),'{}',now))
            c.execute('UPDATE chat_sessions SET state=?,revision=revision+1,updated=? WHERE id=?',(dumps(st),now,sid))
        return self.conversation.view(sid,course_id)


def create_source_practice_router(conversation,sources):
    practice=SourcePractice(conversation,sources);router=APIRouter()
    root='/api/courses/{course_id}/chat-session/{session_id}/source-practice'

    @router.get(root+'/sources')
    def sources_list(course_id:str,session_id:str):return {'sources':practice.list_sources(course_id,session_id)}

    @router.get(root+'/sources/{source_id}/pages/{page}/questions')
    def questions(course_id:str,session_id:str,source_id:str,page:int):
        return {'questions':practice.questions(course_id,session_id,source_id,page),'manual_available':True}

    @router.post(root+'/preview')
    async def preview(course_id:str,session_id:str,request:Request):
        return {'preview':practice.preview(course_id,session_id,await request.json())}

    @router.get(root+'/previews/{preview_id}/image')
    def image(course_id:str,session_id:str,preview_id:str):
        return Response(practice.image(course_id,session_id,preview_id),media_type='image/png')

    @router.post(root+'/confirm')
    async def confirm(course_id:str,session_id:str,request:Request):
        import asyncio
        body=await request.json()
        return {'session':await asyncio.to_thread(practice.confirm,course_id,session_id,body)}

    return router

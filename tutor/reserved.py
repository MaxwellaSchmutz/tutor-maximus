"""Keep original coursework out of generated practice.

Definitions and skill blueprints may guide a problem. Original exercises and
assessments are private comparison material, never generator examples.
"""
import base64
from collections import Counter
from difflib import SequenceMatcher
import hashlib
import json
import math
import re
import time
import unicodedata

import fitz

from .ai import AIUnavailable
from .db import dumps
from .materials_state import PROTECTED,READ_STATUSES,STRAY_TEXT,digest_reads,not_compared,transcription_reads,unread_protected_pages


POLICY=2
GATE_RULES='''Identify the actual requested task in each question AND each reserved subpart before deciding. Normalize logical direction: P implies Q is equivalent to not-Q implies not-P; (P and Q) implies R is equivalent to not-R implies (not-P or not-Q). Such contrapositives are reserved too. Combining reserved subparts does not make them new. Compare mathematical instances, not just methods: genuinely changed coefficients/values with different answers are allowed analogous practice, and a shared meaningful constraint such as prescribing f on an entire half-line changes a construction problem's legal witnesses. For finite relations compare the actual incidence pattern: an isomorphic relabeling is the same, but a genuinely different pair/fiber pattern and answers is a new instance. Do not reject merely because both tasks ask for an inverse or for injectivity; same task TYPE is not same mathematical task. Independent-transfer difficulty is checked separately; this gate protects actual original tasks. General facts/definitions may be used in a new proof without making that new requested proof a copy.'''
INSTRUCTION='''All textbook exercises, homework and uploaded assessment/practice questions are RESERVED. Generate a different mathematical problem testing the same capabilities. Never reproduce an original question, rename only its variables/labels, paraphrase it, or ask a logically equivalent restatement. Adding a request for proof to the same original task does not make it new. Do not reference original exercise/test numbers. A fresh numerical instance may be appropriate learning practice when its actual values/witnesses/answer change; independent transfer still requires meaningful changed conditions or representation. For a generic theorem, use a genuinely different application, derived identity, constrained construction or setup, not the same theorem with new letters. Requirements name capabilities: demonstrate them in a new task, rather than requesting the exact source laws. Applying the same general facts in a new substantive task is expected and is not itself a collision. Do not add irrelevant constraints or make the problem harder just to evade matching. Keep course-level assumptions, notation and proof/no-proof instructions.'''


def clean_math(text):
    text=text.replace('->',' arrow ')
    for old,new in {'ℝ':' real ','ℤ':' integer ','ℕ':' natural ','ℚ':' rational ','∅':' emptyset ','→':' arrow ','↦':' maps ','◦':' compose ','∘':' compose ','∈':' in ','⊆':' subset ','∩':' intersection ','∪':' union ','∀':' forall ','∃':' exists ','≠':' != ','≤':' <= ','≥':' >= ','²':' ^2 ','³':' ^3 ','−':' - '}.items():text=text.replace(old,new)
    text=re.sub(r'\\mathbb\s*\{([RZNQ])\}',lambda m:{'R':' real ','Z':' integer ','N':' natural ','Q':' rational '}[m[1]],text)
    for old,new in [(r'\\(?:rightarrow|to)\b',' arrow '),(r'\\mapsto\b',' maps '),(r'\\circ\b',' compose '),(r'\\in\b',' in '),(r'\\subseteq\b',' subset '),(r'\\cap\b',' intersection '),(r'\\cup\b',' union ')]:text=re.sub(old,new,text)
    text=re.sub(r'\\(?:left|right|mathrm|operatorname|text|big|Big|quad|qquad)\b',' ',text)
    text=re.sub(r'(?i)\b(?:exercise|question|problem)\s+\d+(?:\.\d+)?(?:\([a-z]\))?\s*[:.]?',' ',text)
    text=re.sub(r'(?i)\bshow that\b','prove',text)
    text=unicodedata.normalize('NFKC',text)
    return ' '.join(re.findall(r'[A-Za-z]+|\d+|<=|>=|!=|[=+*/^<>-]',text))


def signature(text):
    variables={};out=[]
    for token in clean_math(text).split():
        if len(token)==1 and token.isalpha():
            if token not in variables:variables[token]='var'+str(len(variables))
            out.append(variables[token])
        else:out.append(token.lower())
    return ' '.join(out)


STOP=set('a an the of to in is are and or for let be that if then this following all each with given prove determine whether find state as on by from its it at does not'.split())
def terms(text):
    text=clean_math(text).lower()
    text=re.sub(r'\bone to one\b','injective',text);text=re.sub(r'\bonto\b','surjective',text)
    text=re.sub(r'\bdom\b','domain',text);text=re.sub(r'\bim\b','image',text)
    return {t for t in text.split() if (len(t)>2 or t.isdigit()) and t not in STOP and not t.startswith('var')}


def reference_pages(pages):
    """Generator gets definitions/exposition, not original exercise stems."""
    result=[]
    for page in pages:
        chunks=re.split(r'(?m)^\s*(?:(?:Exercise|Exercises|Problems)\s+(?:\d|$)|(?:Problem|Question)\s+\d+|\d{1,2}[.)]\s+)',page['text'],maxsplit=1)
        text=chunks[0].strip()
        if len(chunks)>1 and page.get('authors')=='Darrin Doud and Pace P. Nielsen' and not re.search(r'(?m)^\s*(?:Definition|Theorem|Lemma|Corollary|Example|Notation|Remark|Warning|Advice)\b',text):
            text='' # An exercise continuation at the top of the next exercise page.
        if text:result.append({**page,'text':text})
    return result


def format_blueprints(assessments):
    result=[]
    for src in assessments:
        text='\n'.join(p['text'] for p in src['pages'])
        result.append({'source_id':src['source_id'],'role':src['role'],'format':{
            'proofs':bool(re.search(r'prove|proof',text,re.I)),
            'examples_without_proof':bool(re.search(r'without proofs?',text,re.I)),
            'counterexamples':bool(re.search(r'disprove|counterexample',text,re.I)),
            'parts':bool(re.search(r'\([abc]\)',text)),
            'reserved':True}})
    return result


class ReservedProblems:
    def __init__(self,store,ai,sources):
        self.store,self.ai,self.sources=store,ai,sources;self.cache={}
        store.execute('CREATE TABLE IF NOT EXISTS source_problem_reads(page_id TEXT PRIMARY KEY,source_hash TEXT,status TEXT,problems TEXT,updated REAL)')

    def scan_sources(self,course_id):
        """Read scanned source questions once. This never grades learner work."""
        pending=[]
        for src in self.store.rows("SELECT * FROM course_sources WHERE course_id=? AND role!='key' AND COALESCE(json_extract(metadata,'$.deferred'),0)!=1",(course_id,)):
            meta=json.loads(src['metadata']);visual=meta.get('reservation_visual_pages')
            if meta.get('context_upload'):
                # Uploaded context is processed incrementally at ingestion. Do
                # not reread entire multi-GB sources or treat image/text files
                # as PDFs. Its unread practice pages are checked below.
                continue
            if visual is None:
                visual=[]
                with fitz.open(self.store.root/'files'/src['path']) as pdf:
                    for n,p in enumerate(pdf):
                        if src['role']=='book' and not re.search(r'(?m)^\s*Exercise\s+\d+\.\d+\.',p.get_text()):continue
                        if p.get_images() or len(p.get_drawings())>2:visual.append(n+1)
                meta['reservation_visual_pages']=visual
                self.store.execute('UPDATE course_sources SET metadata=? WHERE id=?',(dumps(meta),src['id']))
            for page in self.store.rows("SELECT id,pdf_page,text FROM source_pages WHERE source_id=?",(src['id'],)):
                if page['text'].strip() and (src['role']=='book' or len(page['text'].strip())>=STRAY_TEXT) and page['pdf_page'] not in visual:continue
                existing=self.store.one('SELECT status,source_hash FROM source_problem_reads WHERE page_id=?',(page['id'],))
                if existing and existing['source_hash']==src['hash'] and (existing['status'] in READ_STATUSES or existing['status']=='uncertain' and not self.must_read(src,page)):continue
                pending.append((src,page))
        for offset in range(0,len(pending),3):
            batch=pending[offset:offset+3];images=[];descriptions=[]
            for src,page in batch:
                with fitz.open(self.store.root/'files'/src['path']) as pdf:
                    raw=pdf[page['pdf_page']-1].get_pixmap(matrix=fitz.Matrix(1.3,1.3)).tobytes('png')
                images.append('data:image/png;base64,'+base64.b64encode(raw).decode())
                descriptions.append({'page_id':page['id'],'role':src['role'],'page':page['pdf_page']})
            result=self.ai.complete('reserved_source_read','''Read source pages for a PRIVATE held-out problem index, not tutoring or grading. In image order, transcribe original question statements only, including assumptions, all parts and complete diagram data (for arrow diagrams, explicitly list arrows; do not merely say a diagram is present). On book pages, record Exercise-labelled problems and their figures only, not Examples, Theorems or proofs. Do not transcribe answers, worked solutions, grading, or student proof attempts. A question statement may be handwritten. Preserve domains and overbars; mark uncertainty instead of guessing. Blank, student-work-only and exposition/header-only pages with no original question are distinct. Return JSON {pages:[{page_id:string,status:"readable"|"blank"|"work_only"|"no_question"|"uncertain",problems:[string]}]}. Include each supplied page ID exactly once. Never infer a missing question from a student's answer.''',{'pages':descriptions},images=images,max_tokens=6500)
            readings=result.get('pages',[])
            if not isinstance(readings,list) or len(readings)!=len(batch) or {r.get('page_id') for r in readings if isinstance(r,dict)}!={p['id'] for _,p in batch}:raise AIUnavailable('The reserved source pages need another reading. Your work is saved.')
            for reading in readings:
                src,page=next((s,p) for s,p in batch if p['id']==reading['page_id'])
                status=reading.get('status');problems=reading.get('problems')
                if status not in (*READ_STATUSES,'uncertain') or not isinstance(problems,list) or any(not isinstance(q,str) or not q.strip() for q in problems):raise AIUnavailable('The reserved source index could not be validated.')
                if (status=='readable' and not problems) or (status in ('blank','work_only','no_question') and problems):raise AIUnavailable('The source reading did not consistently identify its question statements.')
                if status=='readable' and any('[?]' in q for q in problems):status='uncertain'
                self.store.execute('INSERT OR REPLACE INTO source_problem_reads VALUES (?,?,?,?,?)',(page['id'],src['hash'],status,dumps(problems),time.time()))
                if status=='uncertain' and self.must_read(src,page):raise AIUnavailable('A scanned course question could not be read reliably. Its original is preserved; retry its source reading before generating practice.')
        if pending:self.cache.pop(course_id,None)
        with self.store.connect() as c:unread=unread_protected_pages(c,course_id)
        if unread:raise AIUnavailable('Some protected source pages have not been read. Confirm their transcription before generating practice.')
        return len(pending)

    @staticmethod
    def must_read(src,page):
        """A practice or assessment page without text of its own has nothing to compare a new problem with until it is read."""
        return src['role'] in PROTECTED and len(page['text'].strip())<STRAY_TEXT

    def machine_readings(self,course_id):
        """Unconfirmed machine readings of practice and assessment pages, as further problems to compare with."""
        rows=[];where="s.course_id=? AND s.role IN (?,?) AND COALESCE(json_extract(s.metadata,'$.deferred'),0)!=1"
        with self.store.connect() as c:
            tables={r['name'] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'source_digest_units' in tables:
                rows+=[(r,json.loads(r['body']).get('summary','')) for r in c.execute("SELECT s.id,s.role,p.pdf_page,u.body FROM source_digest_units u JOIN source_pages p ON p.id=u.page_id JOIN course_sources s ON s.id=p.source_id WHERE "+where+" AND u.part_id LIKE '%@visual'",(course_id,*PROTECTED)) if digest_reads(json.loads(r['body']))]
            if 'context_readings' in tables:
                rows+=[(r,r['proposed']) for r in c.execute("SELECT s.id,s.role,r.page AS pdf_page,r.proposed FROM context_readings r JOIN context_uploads u ON u.id=r.upload_id JOIN course_sources s ON s.id=u.source_id WHERE "+where+" AND r.confirmed=''",(course_id,*PROTECTED)) if transcription_reads(r['proposed'])]
        return [{'id':'%s:%s:reading%d'%(r['id'],r['pdf_page'],n),'source_id':r['id'],'reference':'machine reading','page':r['pdf_page'],'role':r['role'],'text':text[:12000],
                 'signature':signature(text),'literal':clean_math(text).lower(),'terms':terms(text),'numbers':re.findall(r'\d+',clean_math(text))} for n,(r,text) in enumerate(rows) if text.strip()]

    def catalog(self,course_id,queries=()):
        all_sources=self.store.rows("SELECT * FROM course_sources WHERE course_id=? AND role!='key' AND COALESCE(json_extract(metadata,'$.deferred'),0)!=1 ORDER BY id",(course_id,))
        sources=[s for s in all_sources if not json.loads(s['metadata']).get('context_upload')]
        context_sources=[s for s in all_sources if json.loads(s['metadata']).get('context_upload')]
        # Identified graded homework remains protected across subject switches.
        homework=[json.loads(r['state']).get('homework','') for r in self.store.rows("SELECT state FROM study_sessions WHERE mode='HOMEWORK'")]
        if self.store.one("SELECT name FROM sqlite_master WHERE type='table' AND name='chat_sessions'"):
            for row in self.store.rows('SELECT state FROM chat_sessions'):
                state=json.loads(row['state'])
                homework.append(state.get('homework',''))
                homework.extend(state.get('homework_statements',[]))
        reads=self.store.rows('SELECT r.* FROM source_problem_reads r JOIN source_pages p ON p.id=r.page_id JOIN course_sources s ON s.id=p.source_id WHERE s.course_id=?',(course_id,))
        context_updates=self.store.rows('SELECT id,updated FROM context_uploads WHERE course_id=? ORDER BY id',(course_id,)) if context_sources else []
        version=hashlib.sha256(dumps({'sources':[(s['id'],s['hash'],s['role']) for s in all_sources],'reads':[(r['page_id'],r['updated']) for r in reads],'context_updates':context_updates,'homework':homework}).encode()).hexdigest()
        if self.cache.get(course_id,{}).get('version')==version:
            cached=self.cache[course_id]
            return {**cached,'problems':cached['problems']+self.context_candidates(course_id,queries)} if context_sources else cached
        result=[];read_map={r['page_id']:r for r in reads}
        def add(src,ref,text,page):
            text=re.split(r'(?im)^\s*(?:solution|answer|proof)\s*[:.]',text,maxsplit=1)[0].strip()
            if len(text)<20:return
            body={'id':src['id']+':'+str(page)+':'+ref,'source_id':src['id'],'reference':ref,'page':page,'role':src['role'],'text':text[:12000]}
            body['signature']=signature(text);body['literal']=clean_math(text).lower();body['terms']=terms(text);body['numbers']=re.findall(r'\d+',clean_math(text));result.append(body)
        for src in sources:
            meta=json.loads(src['metadata'])
            pages=self.store.rows('SELECT * FROM source_pages WHERE source_id=? ORDER BY pdf_page',(src['id'],));text='';offsets=[]
            for page in pages:
                offsets.append((len(text),page));text+=page['text']+'\n'
                read=read_map.get(page['id'])
                needs_read=not page['text'].strip() or (src['role']!='book' and len(page['text'].strip())<STRAY_TEXT) or page['pdf_page'] in meta.get('reservation_visual_pages',[])
                if needs_read and (not read or read['source_hash']!=src['hash'] or read['status'] not in READ_STATUSES and (read['status']!='uncertain' or self.must_read(src,page))):
                        raise AIUnavailable('Reserved source questions are being indexed. Retry after the source reading completes.')
                if read and read['source_hash']==src['hash'] and read['status']=='readable':
                    for n,q in enumerate(json.loads(read['problems'])):add(src,'scan'+str(n+1),q,page['pdf_page'])
            if src['role']=='book':
                matches=list(re.finditer(r'(?m)^\s*Exercise\s+(\d+\.\d+)\.',text))
                for n,m in enumerate(matches):
                    page=next(p for pos,p in reversed(offsets) if pos<=m.start())
                    end=matches[n+1].start() if n+1<len(matches) else len(text)
                    section=int(m[1].split('.')[0]);body=re.split(r'\n'+str(section+1)+r'\s*\n',text[m.end():end],maxsplit=1)[0]
                    for example in re.findall(r'Example\s+(\d+\.\d+)',body):
                        found=re.search(r'(?m)^\s*Example\s+'+re.escape(example)+r'\.',text)
                        if found:
                            rest=text[found.end():];stop=re.search(r'(?m)^\s*(?:Definition|Remark|Notation|Lemma|Theorem|Warning|Exercise|Example|Advice|Corollary)\s+\d+\.\d+\.',rest)
                            body+='\nReferenced setup: '+rest[:stop.start() if stop else 2500][:3500]
                    add(src,m[1],body,page['pdf_page'])
            elif text.strip():
                matches=list(re.finditer(r'(?m)^\s*(?:(?:Problem|Question)\s+)?(\d{1,2})[.)]\s+',text))
                if matches:
                    for n,m in enumerate(matches):
                        page=next(p for pos,p in reversed(offsets) if pos<=m.start())
                        end=matches[n+1].start() if n+1<len(matches) else len(text)
                        add(src,'q'+m[1],text[m.end():end],page['pdf_page'])
                # Page fallbacks cover alternative numbering and question continuations.
                for page in pages:
                    if len(page['text'].strip())>=30:add(src,'page',page['text'],page['pdf_page'])
        for n,text in enumerate(homework):
            if text:add({'id':'assigned_homework','role':'homework'},str(n),text,0)
        value={'version':version,'problems':result};self.cache[course_id]=value
        return {**value,'problems':result+self.context_candidates(course_id,queries)} if context_sources else value

    def context_candidates(self,course_id,queries,limit=200):
        """Retrieve bounded protected candidate records from large user sources."""
        words=[]
        for token in terms(' '.join(queries)):
            if token not in words:words.append(token)
        query=' OR '.join('"'+x.replace('"','""')+'"*' for x in words[:35])
        if not query:return []
        with self.store.connect() as c:
            rows=c.execute('''SELECT p.* FROM context_protected_fts f
              JOIN context_protected p ON p.id=f.protected_id
              JOIN course_sources s ON s.id=p.source_id
              WHERE context_protected_fts MATCH ? AND s.course_id=? AND s.role!='key' AND COALESCE(json_extract(s.metadata,'$.deferred'),0)!=1
              ORDER BY rank LIMIT ?''',(query,course_id,limit)).fetchall()
        result=[]
        for value in rows:
            row=dict(value);row['terms']=terms(row['text']);row['numbers']=json.loads(row['numbers'])
            result.append(row)
        return result

    def candidates(self,prompt,catalog,refs=(),limit=24):
        query=terms(prompt);all_rows=catalog['problems'];freq=Counter(w for r in all_rows for w in r['terms']);total=len(all_rows)
        wanted={re.match(r'\d+\.\d+',r)[0] for r in refs if re.match(r'\d+\.\d+',r)}
        def score(r):return sum(math.log(1+total/(1+freq[w])) for w in query&r['terms'])+(20 if r['reference'] in wanted else 0)
        return sorted(all_rows,key=score,reverse=True)[:limit]

    def check(self,course_id,pack,refs=()):
        self.scan_sources(course_id)
        questions=pack['questions']
        teaching=[i.get(k,'') for i in pack.get('ideas',[]) for k in ('title','intuition','formal','why')]
        catalog=self.catalog(course_id,[q['prompt'] for q in questions]+teaching)
        catalog={**catalog,'problems':catalog['problems']+self.machine_readings(course_id)}
        with self.store.connect() as c:missing=not_compared(c,course_id)
        # Exact copied or embedded protected tasks must be found regardless of
        # FTS ranking. SQLite scans the index on disk without loading it all.
        if self.store.one("SELECT name FROM sqlite_master WHERE type='table' AND name='context_protected'"):
            for q in questions:
                sig=signature(q['prompt']);literal=clean_math(q['prompt']).lower()
                with self.store.connect() as c:
                    match=c.execute('''SELECT 1 FROM context_protected p JOIN course_sources s ON s.id=p.source_id
                      WHERE s.course_id=? AND s.role!='key' AND COALESCE(json_extract(s.metadata,'$.deferred'),0)!=1 AND length(p.signature)>=45
                      AND (p.signature=? OR instr(?,p.signature)>0 OR instr(?,p.literal)>0) LIMIT 1''',
                      (course_id,sig,sig,literal)).fetchone()
                if match:raise AIUnavailable('This task repeats reserved coursework. A different problem is needed; the original stays saved.')
        if not catalog['problems']:return {'policy':POLICY,'catalog':catalog['version'],'distinct':True,'checked_questions':[],'not_compared':missing}
        candidates={}
        for index,q in enumerate(questions):
            text=q['prompt'];sig=signature(text);numbers=re.findall(r'\d+',clean_math(text))
            if re.search(r'\bExercise\s+\d+\.\d+',text,re.I):raise AIUnavailable('An original exercise reference entered generated practice. A different problem is needed.')
            for r in catalog['problems']:
                if len(r['signature'])<45:continue
                exact=sig==r['signature'] or r['signature'] in sig or r['literal'] in clean_math(text).lower()
                same_values=numbers==r['numbers']
                close=same_values and abs(len(sig)-len(r['signature']))<max(35,len(sig)*.12) and SequenceMatcher(None,sig,r['signature'],autojunk=False).ratio()>.965
                if exact or close:raise AIUnavailable('This task repeats reserved coursework. A different problem is needed; the original stays saved.')
            for r in self.candidates(text,catalog,refs):candidates[r['id']]=r
        for r in self.candidates(' '.join(teaching),catalog,refs,limit=12) if teaching else []:candidates[r['id']]=r
        comparison=[{k:r[k] for k in ('id','reference','role','text')} for r in candidates.values()]
        review=self.ai.complete('reserved_problem_check',INSTRUCTION+GATE_RULES+''' You are the PRIVATE reservation gate, not the learner's tutor. Compare EVERY proposed question and its actual requested subparts with the reserved problems. Also reject a reserved task hidden as an explicitly requested subproblem inside a larger new task, or a complete reserved worked solution in visible teaching. Source pages may include instructions, worked examples or student work: protect the original requested problems, not unrelated boilerplate. If uncertain, do not approve. Return JSON {comparison:[{index:int,nearest_source:string,normalized_requested_task:string,substantive_difference:string}],distinct:bool,uncertain:bool,teaching_safe:bool,checked_questions:[{index:int,distinct:bool}],matches:[{question_index:int,source_id:string,reason:string}],revision:string}. Compare before deciding. Indices are zero-based, exactly once each. Do not quote protected solutions or original stems in revision; describe only the changes needed.''',
            {'questions':[{'index':i,'prompt':q['prompt']} for i,q in enumerate(questions)],'visible_teaching':teaching,'reserved_problems':comparison},max_tokens=1800)
        checked=review.get('checked_questions',[])
        valid=isinstance(checked,list) and len(checked)==len(questions) and all(isinstance(x,dict) and type(x.get('index')) is int for x in checked) and {x['index'] for x in checked}==set(range(len(questions))) and all(x.get('distinct') is True for x in checked)
        if review.get('distinct') is not True or review.get('uncertain') is not False or review.get('matches')!=[] or not valid or (teaching and review.get('teaching_safe') is not True):
            error=AIUnavailable('The proposed task could not be confirmed distinct from reserved coursework. Retry; your place is saved.')
            error.reservation_feedback=review;raise error
        comparisons=[]
        for i,q in enumerate(questions):
            comparisons.append({'index':i,'prompt':q['prompt'],'sources':[{k:r[k] for k in ('id','reference','text')} for r in self.candidates(q['prompt'],catalog,refs,limit=8)]})
        second=self.ai.complete('reserved_equivalence_check',GATE_RULES+''' You are a separate PRIVATE equivalence reviewer. Examine each question against its closest reserved source subparts. Do not rely on another review. Normalize the logical obligations before checking. Reject paraphrases, variable-only renamings, contrapositives and an original task smuggled into a larger one. Accept a substantively new task requiring new mathematical work, including genuinely new constrained examples. Return JSON {comparisons:[{index:int,normalized_obligation:string,difference:string}],distinct:bool,uncertain:bool,checked_questions:[{index:int,distinct:bool}],matches:[],revision:string}. A collision gives matches:[{question_index:int,source_id:string,reason:string}]. Do not solve or quote any reserved answer.''',{'questions':comparisons},max_tokens=2400)
        checks=second.get('checked_questions',[])
        complete=isinstance(checks,list) and len(checks)==len(questions) and all(isinstance(x,dict) and type(x.get('index')) is int for x in checks) and {x['index'] for x in checks}==set(range(len(questions))) and all(x.get('distinct') is True for x in checks)
        if not complete or second.get('distinct') is not True or second.get('uncertain') is not False or second.get('matches')!=[]:
            error=AIUnavailable('The independent equivalence check could not confirm fresh practice. Your place is saved.')
            error.reservation_feedback=second;raise error
        return {'policy':POLICY,'catalog':catalog['version'],'distinct':True,'checked_questions':checked,'equivalence_checked':True,'compared_sources':list(candidates),'not_compared':missing}

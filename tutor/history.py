"""Check independent problems against the learner's actual exposed history."""
from .ai import AIUnavailable
from .reserved import signature
from concurrent.futures import ThreadPoolExecutor
import re


def parity_implication(prompt):
    """Recognize a narrow class of integer parity implications, not arbitrary prose."""
    text=' '.join(prompt.casefold().replace('²','^2').split()).rstrip('.! ')
    square=r'(?:squared|\^\s*\{?\s*2\s*\}?|\*\*\s*2)'
    prefix=r'(?:prove|show|demonstrate|establish)\s+(?:that\s+)?'
    # Full matches prevent silently dropping restrictions, extra cases, or parts.
    direct=re.fullmatch(prefix+r'if\s+(?:an?\s+)?integer\s+(?P<v>[a-z])\s+(?:has\s+)?(?P=v)\s*'+square+r'\s+(?:is\s+)?(?P<p>even|odd)\s*,?\s*then\s+(?P=v)\s+is\s+(?P<q>even|odd)',text)
    if direct:return (('square',direct['p']),('base',direct['q']))
    reverse=re.fullmatch(prefix+r'for\s+(?:any|every|each)\s+(?P<p>even|odd)\s+integer\s+(?P<v>[a-z])\s*,?\s*(?:the\s+)?(?:integer\s+)?(?P=v)\s*'+square+r'\s+(?:is\s+)?(?P<q>even|odd)',text)
    if reverse:return (('base',reverse['p']),('square',reverse['q']))
    return None


def parity_equivalent(a,b):
    left,right=parity_implication(a),parity_implication(b)
    if not left or not right:return False
    complement={'even':'odd','odd':'even'}
    contrapositive=tuple((kind,complement[parity]) for kind,parity in reversed(left))
    return right==left or right==contrapositive


class HistoryNovelty:
    def __init__(self,store,ai):
        self.store,self.ai=store,ai

    def history(self,course_id,c=None):
        def rows(sql,args):
            return [dict(r) for r in c.execute(sql,args).fetchall()] if c else self.store.rows(sql,args)
        rows_study=rows('''SELECT q.id,q.prompt FROM study_questions q
            JOIN study_sessions s ON s.id=q.session_id
            WHERE q.exposed=1 ORDER BY s.created,q.id''',())
        legacy=rows('''SELECT DISTINCT i.id,i.prompt FROM items i
            JOIN attempts a ON a.item_id=i.id''',())
        result=[{'id':'study:'+r['id'],'prompt':r['prompt']} for r in rows_study]+[
            {'id':'legacy:'+r['id'],'prompt':r['prompt']} for r in legacy]
        exists=rows("SELECT name FROM sqlite_master WHERE type='table' AND name='chat_episodes'",())
        if exists:
            chats=rows('SELECT id,problem FROM chat_episodes WHERE exposed=1 ORDER BY created,id',())
            result.extend({'id':'chat:'+r['id'],'prompt':r['problem']} for r in chats)
            from .transcript import dialogue
            from .older_history import reviewed_dialogue
            if rows("SELECT name FROM sqlite_master WHERE name='chat_transcript_sources'",()):
                for source in rows('SELECT session_id,source_hash,original FROM chat_transcript_sources',()):
                    for i,turn in enumerate(dialogue(source['original']) or reviewed_dialogue(source['original'])):
                        if turn['role']!='assistant':continue
                        content=turn['content'];start=content.rfind('Next, let ')
                        problem=content[start+6:] if start>=0 else content if content.startswith('Let ') else ''
                        if not problem and '?' in content:problem=content
                        if problem:result.append({'id':f"import:{source['source_hash']}:{i}",'prompt':problem})
        preview_table=rows("SELECT name FROM sqlite_master WHERE type='table' AND name='source_practice_previews'",())
        if preview_table:
            for r in rows('SELECT id,extracted,confirmed FROM source_practice_previews',()):
                extracted=r.get('extracted') or '';confirmed=r.get('confirmed') or ''
                if extracted.strip():result.append({'id':'source-preview:'+r['id']+':extracted','prompt':extracted})
                if confirmed.strip() and confirmed!=extracted:result.append({'id':'source-preview:'+r['id']+':confirmed','prompt':confirmed})
        return result

    def check(self,course_id,questions,phase):
        previous=self.history(course_id);checked=0
        for index,q in enumerate(questions):
            # Earlier questions within a form will be encountered before this one.
            prior=previous+[{'id':'form:'+str(i),'prompt':x['prompt']} for i,x in enumerate(questions[:index])]
            current=signature(q['prompt'])
            if any(current==signature(p['prompt']) for p in prior):
                raise AIUnavailable('This independent question repeats earlier work. A fresh problem is needed.')
            if any(parity_equivalent(q['prompt'],p['prompt']) for p in prior):
                raise AIUnavailable('This independent question is equivalent to earlier work. A fresh problem is needed.')
            # Compare all exposed statements in bounded batches, never learner answers.
            batches=[prior[start:start+25] for start in range(0,len(prior),25)]
            def review(batch):
                return self.ai.complete('learner_history_novelty', '''You are a private novelty comparator, not a tutor. Compare the proposed task with EVERY previous task, independently of how each is worded. First translate each requested conclusion and assumptions into its logical obligation, including quantifiers and domains. Compare their logical direction and check both the direct form and contrapositive: P implies Q and not-Q implies not-P are the SAME task, even when the words, variables, or apparent proof method differ. For integer parity, not-even means odd and not-odd means even; for example "if n squared is even then n is even" and "if n is odd then n squared is odd" are contrapositives, not changed numerical instances. The earlier task requested as an embedded subpart also makes the new task non-distinct. Do not let different wording or a change from even to odd alone override logical equivalence. A genuine domain or assumption change that changes the legal cases or answer can be distinct; the same topic or method alone does not make two problems equivalent. Consider meaningful changed representations and conditions, not just changed variables or numbers. Keep all previous statements and this comparison private; do not solve any problem or quote answers. For each previous ID, check direct equivalence, contrapositive and embedded subtask before deciding. Return JSON {distinct:bool,uncertain:bool,compared_ids:[string],reason:string}; include every supplied previous ID exactly once. If any task is equivalent or embedded, distinct must be false; if uncertain, uncertain must be true.''',
                    {'phase':phase,'question':q['prompt'],'previous':batch},max_tokens=1200)
            if len(batches)>1:
                with ThreadPoolExecutor(max_workers=min(3,len(batches))) as pool:results=list(pool.map(review,batches))
            else:results=[review(batch) for batch in batches]
            for batch,result in zip(batches,results):
                ids=result.get('compared_ids',[])
                if result.get('distinct') is not True or result.get('uncertain') is not False or not isinstance(ids,list) or len(ids)!=len(batch) or any(not isinstance(x,str) for x in ids) or set(ids)!={p['id'] for p in batch}:
                    error=AIUnavailable('The independent question could not be confirmed fresh relative to earlier work. Retry; your place is saved.')
                    error.history_feedback=result
                    raise error
                checked+=len(batch)
        return {'distinct':True,'checked':checked,'phase':phase,'exposed_ids':[p['id'] for p in previous]}

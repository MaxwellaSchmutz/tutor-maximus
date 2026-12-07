"""Private, page-addressable course sources. Citations are made from accessed pages."""
import hashlib
import heapq
import json
import re
import shutil
import time
from pathlib import Path

import fitz
from fastapi import HTTPException

from .config import ROOT
from .db import dumps


def relevant_excerpt(text, keywords, limit=7000):
    """Return a bounded, contiguous excerpt containing the query when possible.

    An indexed text segment can be 12,000 characters and a confirmed visual
    reading can be longer. Truncating every hit at the start would omit a hit
    near the end of the segment. Prefer windows containing distinct query
    terms, breaking ties toward less frequent terms. Excerpt offsets let the
    caller distinguish this partial view from the full source page.
    """
    if len(text) <= limit:
        return text, 0, len(text)
    matches = []
    seen = set()
    for keyword in keywords:
        term = str(keyword).strip()
        key = term.casefold()
        if not term or key in seen:
            continue
        seen.add(key)
        pattern = re.compile(re.escape(term), re.IGNORECASE)
        # Bounded per-term matches prevent a repetitive large page from
        # creating an unbounded in-memory position list.
        for count, match in enumerate(pattern.finditer(text)):
            if count >= 64:
                break
            matches.append((match.start(), key))
    if not matches:
        return text[:limit], 0, limit
    frequencies = {}
    for _, key in matches:
        frequencies[key] = frequencies.get(key, 0) + 1
    best = None
    for position, _ in matches:
        start = max(0, min(position - limit // 2, len(text) - limit))
        end = start + limit
        covered = {key for pos, key in matches if start <= pos < end}
        weight = sum(1 / frequencies[key] for key in covered)
        score = (len(covered), weight, -start)
        if best is None or score > best[0]:
            best = (score, start, end)
    _, start, end = best
    return text[start:end], start, end


class Sources:
    def __init__(self, store):
        self.store = store
        with store.connect() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS course_sources(id TEXT PRIMARY KEY,course_id TEXT,name TEXT,role TEXT,
              path TEXT,hash TEXT,pages INTEGER,metadata TEXT,created REAL);
            CREATE TABLE IF NOT EXISTS source_pages(id TEXT PRIMARY KEY,source_id TEXT,pdf_page INTEGER,
              label TEXT,section TEXT,text TEXT,accessed REAL);
            """)

    def index_local(self, directory=ROOT / "290", course_id="math290"):
        directory = Path(directory)
        if not directory.is_dir():
            return []
        return [self.index_file(path, course_id) for path in sorted(directory.glob("*.pdf"))]

    def index_file(self, path, course_id, role=None, name=None):
        path = Path(path)
        raw_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        source_id = "src_" + hashlib.sha256((course_id+raw_hash).encode()).hexdigest()[:24]
        existing=self.store.one("SELECT id,metadata FROM course_sources WHERE id=?", (source_id,))
        if existing:
            if role=='book' and json.loads(existing['metadata']).get('authors')=='Darrin Doud and Pace P. Nielsen':
                self.store.execute("UPDATE course_sources SET role='book' WHERE id=?",(source_id,))
            return source_id
        with fitz.open(path) as pdf:
            if pdf.needs_pass or len(pdf)>800:
                raise HTTPException(422, "Use an unlocked PDF with at most 800 pages.")
            first = "\n".join(pdf[n].get_text() for n in range(min(2,len(pdf))))
            is_doud = "Darrin Doud" in first and "Nielsen" in first
            source_name = name or path.name
            if role is None:
                role = "book" if is_doud else ("key" if re.search(r"key|solutions",path.name,re.I) else
                    "learner_work" if first.lstrip().startswith("Graded") else "practice" if "practice" in path.name.lower() else "assessment")
            if role not in {"book","key","learner_work","practice","assessment","notes"}:
                raise HTTPException(422,"Choose a valid source type.")
            metadata = {"title":"A Transition to Advanced Mathematics" if is_doud else source_name,
                "authors":"Darrin Doud and Pace P. Nielsen" if is_doud else "",
                "edition":"Version 1.04 · August 9, 2024" if is_doud and "1.04" in first else "",
                "course_fit":"User-supplied course source", "scanned_pages":[]}
            contents = pdf.get_toc()
            sections = [(page,title,level) for level,title,page in contents]
            rows=[]
            for n,page in enumerate(pdf):
                text=page.get_text().replace('ﬁ','fi').replace('ﬀ','ff').replace('ﬂ','fl').replace('ﬃ','ffi').replace('ﬄ','ffl')
                section=""
                applicable=[s for s in sections if s[0]<=n+1 and s[2]<=2]
                if applicable:
                    section=applicable[-1][1]
                label=page.get_label() or str(n+1)
                if not text.strip():metadata["scanned_pages"].append(n+1)
                rows.append((f"{source_id}:{n+1}",source_id,n+1,label,section,text,0))
            dest=self.store.root/"files"/(source_id+".pdf")
            if path.resolve()!=dest.resolve():shutil.copyfile(path,dest)
            with self.store.transaction() as c:
                c.execute("INSERT INTO course_sources VALUES (?,?,?,?,?,?,?,?,?)",(source_id,course_id,source_name,role,dest.name,raw_hash,len(pdf),dumps(metadata),time.time()))
                c.executemany("INSERT INTO source_pages VALUES (?,?,?,?,?,?,?)",rows)
        return source_id

    def list(self, course_id):
        return [{"id":s["id"],"name":s["name"],"role":s["role"],"pages":s["pages"],"metadata":json.loads(s["metadata"])}
                for s in self.store.rows("SELECT * FROM course_sources WHERE course_id=? ORDER BY CASE role WHEN 'book' THEN 0 ELSE 1 END,name",(course_id,))]

    def context(self, course_id, topic, limit=5):
        ranges=topic.get("source_pages",[])
        keywords=topic.get("keywords",[]) or topic["label"].lower().split()
        digest_pages={}
        if getattr(self,'digests',None):
            for hit in self.digests.navigation(course_id,keywords):
                source_id,_,page=hit['page_id'].rpartition(':')
                if page.isdigit():digest_pages.setdefault(source_id,[]).append(int(page))
        books=self.store.rows("SELECT * FROM course_sources WHERE course_id=? AND role IN ('book','notes') AND COALESCE(json_extract(metadata,'$.deferred'),0)!=1 ORDER BY CASE role WHEN 'book' THEN 0 ELSE 1 END",(course_id,))
        candidates=[]
        serial=0
        # Keep only a bounded number of candidate pages in Python even when a
        # course contains very large user-supplied text sources.
        cap=max(1,limit)
        def candidate(score,book,page):
            nonlocal serial
            serial+=1
            item=(score,-page['pdf_page'],serial,book,page)
            if len(candidates)<cap:heapq.heappush(candidates,item)
            elif item[:2]>candidates[0][:2]:heapq.heapreplace(candidates,item)
        anchors=[]
        for book in books:
            meta=json.loads(book['metadata'])
            function_topic=bool(re.search(r'function|domain|codomain|well.?defined|injectiv|surjectiv|composition',topic['label'],re.I))
            doud=meta.get('authors')=='Darrin Doud and Pace P. Nielsen'
            selected_ranges=list(ranges)+digest_pages.get(book['id'],[])
            if doud and function_topic:
                anchors.extend((book,p) for p in (192,193,196))
                if not selected_ranges:
                    for pattern,nums in [(r'well.?defined',[192,193,188]),(r'injectiv',[206,207]),(r'surjectiv',[210,211]),(r'composition',[215,216,218]),(r'function|domain|codomain',[193,196,197])]:
                        if re.search(pattern,topic['label'],re.I):selected_ranges.extend(nums)
            if meta.get('context_upload'):
                # New large sources are indexed incrementally with SQLite FTS.
                # Search returns bounded pages; do not fetch the entire 5 GB
                # source corpus into application memory for each tutoring turn.
                terms=[]
                for keyword in keywords:
                    for token in re.findall(r'\w+',str(keyword).lower()):
                        if len(token)>1 and token not in terms:terms.append(token)
                query=' OR '.join('"'+x.replace('"','""')+'"*' for x in terms[:20])
                if query:
                    with self.store.connect() as c:
                        rows=c.execute('''SELECT p.* FROM context_upload_fts f
                          JOIN source_pages p ON p.id=f.page_id
                          WHERE context_upload_fts MATCH ? AND f.source_id=?
                          ORDER BY rank LIMIT ?''',(query,book['id'],max(cap*4,20)))
                        for found in rows:
                            row=dict(found);low=row['text'].lower()
                            score=sum(low.count(str(k).lower()) for k in keywords)
                            if row['pdf_page'] in selected_ranges:score+=1000
                            if score:candidate(score+(5000 if book['role']=='book' else 0),book,row)
            else:
                with self.store.connect() as c:
                    for found in c.execute("SELECT * FROM source_pages WHERE source_id=? AND text!=''",(book["id"],)):
                        row=dict(found);low=row['text'].lower()
                        score=sum(low.count(str(k).lower()) for k in keywords)
                        if row['pdf_page'] in selected_ranges:score+=1000
                        if score:candidate(score+(5000 if book['role']=='book' else 0),book,row)
        candidates.sort(key=lambda x:(-x[0],-x[1]))
        result=[]
        chosen=[(score,book,page) for score,_,_,book,page in candidates[:limit]]
        for book,number in anchors:
            if not any(b['id']==book['id'] and p['pdf_page']==number for _,b,p in chosen):
                page=self.store.one('SELECT * FROM source_pages WHERE source_id=? AND pdf_page=?',(book['id'],number))
                if page:chosen.append((0,book,page))
        for _,book,page in chosen:
            self.store.execute("UPDATE source_pages SET accessed=? WHERE id=?",(time.time(),page["id"]))
            meta=json.loads(book["metadata"])
            unconfirmed=bool(meta.get('context_upload') and self.store.one('SELECT 1 FROM context_page_flags WHERE source_id=? AND page=?',(book['id'],page['pdf_page'])))
            excerpt,start,end=relevant_excerpt(page['text'],keywords)
            result.append({"id":page["id"],"source_id":book["id"],"title":meta["title"],"authors":meta["authors"],
                "pdf_page":None if meta.get('kind') in ('text','image') else page["pdf_page"],"page":page["label"],"section":page["section"],"text":excerpt,
                "excerpt_start":start,"excerpt_end":end,"excerpt_truncated":start>0 or end<len(page['text']),
                "visual_unconfirmed":unconfirmed})
        return result

    def assessments(self, course_id, scope="", limit=2):
        sources=self.store.rows("SELECT * FROM course_sources WHERE course_id=? AND role IN ('practice','assessment') AND COALESCE(json_extract(metadata,'$.deferred'),0)!=1",(course_id,))
        if re.search(r'24\s*[–-]\s*28',scope):
            sources=[s for s in sources if re.search(r'(?:q|quiz)\s*5(?:\D|$)',s['name'],re.I)]
        quiz=re.search(r"quiz\s*(\d+)",scope,re.I)
        if quiz:
            matches=[s for s in sources if re.search(r"(?:q|quiz)\s*"+quiz[1]+r"(?:\D|$)",s["name"],re.I)]
            sources=matches or [s for s in sources if not re.search(r"(?:q|quiz)\s*\d",s["name"],re.I)]
        sources.sort(key=lambda s: (not (quiz and re.search(r"(?:q|quiz)\s*"+quiz[1]+r"(?:\D|$)",s["name"],re.I)),s["role"]!="practice",s["name"]))
        result=[]
        for src in sources[:limit]:
            pages=self.store.rows("SELECT * FROM source_pages WHERE source_id=? AND text!='' ORDER BY pdf_page LIMIT 4",(src["id"],))
            for page in pages:
                self.store.execute("UPDATE source_pages SET accessed=? WHERE id=?",(time.time(),page["id"]))
            keys=self.store.rows("SELECT * FROM course_sources WHERE course_id=? AND role='key' AND COALESCE(json_extract(metadata,'$.deferred'),0)!=1",(course_id,))
            keys=[k for k in keys if quiz and re.search(r"(?:q|quiz)\s*"+quiz[1]+r"(?:\D|$)",k["name"],re.I)]
            private=[]
            for key in keys[:1]:
                for p in self.store.rows("SELECT * FROM source_pages WHERE source_id=? AND text!='' ORDER BY pdf_page LIMIT 4",(key["id"],)):
                    self.store.execute("UPDATE source_pages SET accessed=? WHERE id=?",(time.time(),p["id"]))
                    private.append({"name":key["name"],"pdf_page":p["pdf_page"],"text":p["text"][:7000]})
            result.append({"source_id":src["id"],"name":src["name"],"role":src["role"],"exposed_practice":True,
                "pages":[{"pdf_page":p["pdf_page"],"text":p["text"][:7000]} for p in pages],"private_official_solutions":private})
        return result

    def exercises(self,course_id,refs):
        """Actual exercise text, page-addressed; hints remain private model context."""
        book=self.store.one("SELECT * FROM course_sources WHERE course_id=? AND role='book' AND COALESCE(json_extract(metadata,'$.deferred'),0)!=1 AND json_extract(metadata,'$.authors')='Darrin Doud and Pace P. Nielsen' ORDER BY created LIMIT 1",(course_id,))
        if not book:return []
        rows=self.store.rows('SELECT * FROM source_pages WHERE source_id=? AND pdf_page BETWEEN 186 AND 228 ORDER BY pdf_page',(book['id'],))
        text='';offsets=[]
        for row in rows:offsets.append((len(text),row));text+=row['text']+'\n'
        matches=list(re.finditer(r'Exercise\s+((?:24|25|26|27|28)\.\d+)\.',text))
        result=[]
        wanted={re.match(r'\d+\.\d+',r)[0] for r in refs}
        for n,m in enumerate(matches):
            if m[1] not in wanted:continue
            row=next(r for pos,r in reversed(offsets) if pos<=m.start())
            end=matches[n+1].start() if n+1<len(matches) else len(text)
            # Never absorb a later section's exposition into the previous exercise.
            body=re.split(r'\n(?:25|26|27|28)\s*\n',text[m.start():end],maxsplit=1)[0].split('\nCHAPTER VIII.')[0][:8000]
            self.store.execute('UPDATE source_pages SET accessed=? WHERE id=?',(time.time(),row['id']))
            result.append({'reference':m[1],'source_id':book['id'],'page_id':row['id'],'pdf_page':row['pdf_page'],'printed_page':row['label'],'text':body})
        return result

    def citations(self, ids, context):
        allowed={p["id"]:p for p in context}
        if not isinstance(ids,list) or any(x not in allowed for x in ids):
            raise ValueError("Unaccessed source citation")
        return [{k:p[k] for k in ("id","source_id","title","authors","pdf_page","page","section")}
                for p in [allowed[x] for x in dict.fromkeys(ids)]]

    def page_image(self, course_id, source_id, page):
        src=self.store.one("SELECT * FROM course_sources WHERE id=? AND course_id=?",(source_id,course_id))
        if not src or src["role"]=="key" or not 1<=page<=src["pages"]:
            raise HTTPException(404,"Source page unavailable in this subject.")
        if json.loads(src['metadata']).get('kind') in ('text','image'):
            raise HTTPException(404,"This source does not have PDF page images.")
        with fitz.open(self.store.root/"files"/src["path"]) as pdf:
            return pdf[page-1].get_pixmap(matrix=fitz.Matrix(1.5,1.5)).tobytes("png")

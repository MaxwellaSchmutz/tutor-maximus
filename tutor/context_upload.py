"""Resumable, bounded-memory course-context uploads.

The application owns authentication and CSRF middleware; mount the returned
router inside that middleware. Uploaded content is private course data.
"""
import codecs
import base64
import hashlib
import io
import json
import os
import re
import time
from pathlib import Path

import fitz
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import Response
from PIL import Image, UnidentifiedImageError
from .materials_state import taint_active

from .ai import AIUnavailable, literal_vision
from .db import dumps, uid

LIMIT_BYTES = 5_000_000_000
CHUNK_BYTES = 8 * 1024 * 1024
TEXT_UNIT = 12_000
ROLES = {'book', 'notes', 'practice', 'assessment', 'key', 'learner_work'}
# Everything that is not a PDF or an image is read as UTF-8 text, so source code is a text source.
EXTENSIONS = {'.pdf', '.txt', '.md', '.markdown', '.py', '.png', '.jpg', '.jpeg', '.webp'}


class UploadCancelled(Exception):
    pass


class ContextUploads:
    def __init__(self, store, vision=None, recover=True):
        self.store = store
        self.vision = vision
        self.digests = None
        with store.connect() as c:
            c.executescript('''
                CREATE TABLE IF NOT EXISTS context_uploads (
                  id TEXT PRIMARY KEY, course_id TEXT NOT NULL, name TEXT NOT NULL,
                  size INTEGER NOT NULL, role TEXT NOT NULL, offset INTEGER NOT NULL,
                  status TEXT NOT NULL, phase TEXT NOT NULL, indexed_units INTEGER NOT NULL,
                  total_units INTEGER, unreadable_units INTEGER NOT NULL, error TEXT NOT NULL,
                  source_id TEXT NOT NULL, path TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS context_upload_chunks (
                  upload_id TEXT NOT NULL, offset INTEGER NOT NULL, size INTEGER NOT NULL,
                  hash TEXT NOT NULL, PRIMARY KEY(upload_id,offset));
                CREATE TABLE IF NOT EXISTS context_create_events (
                  course_id TEXT NOT NULL, event_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
                  upload_id TEXT NOT NULL, PRIMARY KEY(course_id,event_id));
                CREATE TABLE IF NOT EXISTS context_readings (
                  upload_id TEXT NOT NULL, page INTEGER NOT NULL, proposed TEXT NOT NULL,
                  confirmed TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY(upload_id,page));
                CREATE TABLE IF NOT EXISTS context_page_flags (
                  source_id TEXT NOT NULL, page INTEGER NOT NULL, reason TEXT NOT NULL,
                  PRIMARY KEY(source_id,page));
                CREATE TABLE IF NOT EXISTS context_deferred (
                  upload_id TEXT PRIMARY KEY,created REAL NOT NULL);
                CREATE VIRTUAL TABLE IF NOT EXISTS context_upload_fts USING fts5(
                  source_id UNINDEXED, page_id UNINDEXED, text, tokenize='unicode61');
                CREATE TABLE IF NOT EXISTS context_protected (
                  id TEXT PRIMARY KEY, source_id TEXT NOT NULL, page INTEGER NOT NULL,
                  reference TEXT NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL,
                  signature TEXT NOT NULL, literal TEXT NOT NULL, numbers TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS context_protected_signature ON context_protected(signature);
                CREATE VIRTUAL TABLE IF NOT EXISTS context_protected_fts USING fts5(
                  protected_id UNINDEXED, text, tokenize='unicode61');
            ''')
            # Indexing happens in the service process; interrupted work can be retried. A second process opening the same
            # store (recover=False) must not mark the server's uploads in progress as failed.
            if recover:
                c.execute("UPDATE context_uploads SET status='failed',phase='interrupted',error='Indexing was interrupted. Retry indexing; the original file is saved.',updated=? WHERE status='indexing'", (time.time(),))
                c.execute("UPDATE context_uploads SET status='failed',phase='interrupted',error='Cancellation was interrupted. Remove the saved file again to finish cancellation.',updated=? WHERE status='cancel_requested'", (time.time(),))

    @staticmethod
    def public(row):
        if not row:
            raise HTTPException(404, 'Context upload not found.')
        value={k: row[k] for k in ('id','course_id','name','size','role','offset','status','phase','indexed_units','total_units','unreadable_units','error','source_id','created','updated')}
        value['deferred']=bool(row.get('deferred',False))
        return value

    def row(self, course_id, upload_id, c=None):
        sql = 'SELECT u.*,EXISTS(SELECT 1 FROM context_deferred d WHERE d.upload_id=u.id) AS deferred FROM context_uploads u WHERE u.id=? AND u.course_id=?'
        if c:
            found = c.execute(sql, (upload_id,course_id)).fetchone()
            return dict(found) if found else None
        return self.store.one(sql, (upload_id,course_id))

    def legacy_bytes(self, course_id, c):
        # Existing originals added through the earlier source interface count too;
        # uploaded rows that already became sources are counted only once.
        rows = c.execute('''SELECT path FROM course_sources WHERE course_id=? AND id NOT IN
          (SELECT source_id FROM context_uploads WHERE course_id=? AND source_id!='')''', (course_id,course_id)).fetchall()
        paths=set()
        for row in rows:
            paths.add(row['path'])
        # Assessment-import originals use their document ID as the filename.
        for row in c.execute("SELECT id,duplicate_of FROM documents WHERE course_id=?",(course_id,)):
            paths.add(row['duplicate_of'] or row['id'])
        total = 0
        for name in paths:
            path = self.store.root / 'files' / name
            try: total += path.stat().st_size
            except OSError: pass
        return total

    def used(self, course_id, c):
        return c.execute('SELECT COALESCE(SUM(size),0) FROM context_uploads WHERE course_id=?', (course_id,)).fetchone()[0] + self.legacy_bytes(course_id,c)

    def create(self, course_id, body):
        if not isinstance(body,dict) or set(body)-{'name','size','role','event_id'}:
            raise HTTPException(422,'Supply a file name, size and source type.')
        name = body.get('name'); size = body.get('size'); role = body.get('role','notes')
        if not isinstance(name,str) or not name.strip() or len(name)>255 or '/' in name or '\\' in name or '\x00' in name:
            raise HTTPException(422,'Use a valid file name.')
        if Path(name).suffix.lower() not in EXTENSIONS:
            raise HTTPException(422,'Use a PDF, UTF-8 text, Markdown, Python, PNG or JPEG file.')
        if type(size) is not int or not 0 < size <= LIMIT_BYTES:
            raise HTTPException(422,'File size must be between 1 byte and 5 GB.')
        if role not in ROLES: raise HTTPException(422,'Choose a valid source type.')
        event_id=body.get('event_id','')
        if not isinstance(event_id,str) or len(event_id)>150 or (event_id and not re.fullmatch(r'[\w.-]+',event_id)):
            raise HTTPException(422,'Use a valid upload request ID.')
        fingerprint=hashlib.sha256(dumps({'name':name,'size':size,'role':role}).encode()).hexdigest()
        upload_id=uid('ctx_'); now=time.time(); path=upload_id+Path(name).suffix.lower()
        with self.store.transaction() as c:
            if not c.execute('SELECT 1 FROM courses WHERE id=?',(course_id,)).fetchone():
                raise HTTPException(404,'Subject not found.')
            if event_id:
                old=c.execute('SELECT fingerprint,upload_id FROM context_create_events WHERE course_id=? AND event_id=?',(course_id,event_id)).fetchone()
                if old:
                    if old['fingerprint']!=fingerprint:raise HTTPException(409,'This upload request ID was used for different content.')
                    existing=self.row(course_id,old['upload_id'],c)
                    if not existing:raise HTTPException(410,'This upload request was cancelled. Start a new upload.')
                    return self.public(existing)
            if self.used(course_id,c)+size>LIMIT_BYTES:
                raise HTTPException(413,'This class has a 5 GB total context limit, including uploads in progress.')
            c.execute('INSERT INTO context_uploads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                      (upload_id,course_id,name,size,role,0,'uploading','uploading',0,None,0,'','',path,now,now))
            if role!='key':taint_active(c,course_id,now)
            if event_id:c.execute('INSERT INTO context_create_events VALUES (?,?,?,?)',(course_id,event_id,fingerprint,upload_id))
        return self.public(self.row(course_id,upload_id))

    def release_reservation(self,course_id,upload_id):
        """Release a classic route's in-flight reservation without touching its file."""
        with self.store.transaction() as c:
            row=self.row(course_id,upload_id,c)
            if row and row['status']=='uploading' and row['offset']==0:
                c.execute('DELETE FROM context_uploads WHERE id=?',(upload_id,))

    def defer(self,course_id,upload_id,deferred):
        if type(deferred) is not bool:raise HTTPException(422,'Choose whether to set this material aside.')
        now=time.time()
        with self.store.transaction() as c:
            row=self.row(course_id,upload_id,c)
            if not row:raise HTTPException(404,'Context upload not found.')
            if row['status'] in ('uploading','indexing','cancel_requested'):
                raise HTTPException(409,'Finish or cancel this upload before setting it aside.')
            if deferred:
                c.execute('INSERT OR IGNORE INTO context_deferred VALUES (?,?)',(upload_id,now))
                if row['role']!='key':taint_active(c,course_id,now)
            else:c.execute('DELETE FROM context_deferred WHERE upload_id=?',(upload_id,))
            if row['source_id']:
                c.execute("UPDATE course_sources SET metadata=json_set(metadata,'$.deferred',json(?)) WHERE id=? AND course_id=?",('true' if deferred else 'false',row['source_id'],course_id))
            c.execute('UPDATE context_uploads SET updated=? WHERE id=?',(now,upload_id))
            return self.public(self.row(course_id,upload_id,c))

    def put(self, course_id, upload_id, offset, chunk_hash, payload):
        if type(offset) is not int or offset<0 or not re.fullmatch(r'[0-9a-f]{64}',chunk_hash or ''):
            raise HTTPException(422,'Supply a valid offset and SHA-256 chunk hash.')
        if not payload or len(payload)>CHUNK_BYTES: raise HTTPException(413,'Chunk must be at most 8 MiB.')
        if hashlib.sha256(payload).hexdigest()!=chunk_hash: raise HTTPException(422,'Chunk checksum did not match.')
        with self.store.transaction() as c:
            row=self.row(course_id,upload_id,c)
            if not row: raise HTTPException(404,'Context upload not found.')
            path=self.store.root/'files'/row['path']
            actual=path.stat().st_size if path.exists() else 0
            if actual < row['offset']:
                raise HTTPException(409,'The saved file is incomplete. Its original upload needs recovery.')
            previous=c.execute('SELECT size,hash FROM context_upload_chunks WHERE upload_id=? AND offset=?',(upload_id,offset)).fetchone()
            if previous:
                if previous['size']==len(payload) and previous['hash']==chunk_hash:
                    return self.public(row)
                raise HTTPException(409,'That offset was already saved with different content.')
            if row['status']!='uploading' or offset!=row['offset']:
                raise HTTPException(409,'The upload offset changed; refresh its saved offset and retry.')
            if offset+len(payload)>row['size']: raise HTTPException(413,'Chunk exceeds the reserved file size.')
            # A crash can leave uncommitted bytes. Truncate those before appending.
            with path.open('r+b' if path.exists() else 'w+b') as out:
                out.seek(offset);out.truncate();out.write(payload);out.flush();os.fsync(out.fileno())
            c.execute('INSERT INTO context_upload_chunks VALUES (?,?,?,?)',(upload_id,offset,len(payload),chunk_hash))
            c.execute('UPDATE context_uploads SET offset=?,updated=? WHERE id=?',(offset+len(payload),time.time(),upload_id))
            return self.public(self.row(course_id,upload_id,c))

    def queue(self, course_id, upload_id):
        with self.store.transaction() as c:
            row=self.row(course_id,upload_id,c)
            if not row: raise HTTPException(404,'Context upload not found.')
            if row['status']=='cancel_requested':raise HTTPException(409,'Cancellation is in progress.')
            if row['status'] in ('ready','partial','unreadable','indexing'): return self.public(row),False
            if row['offset']!=row['size']: raise HTTPException(409,'Finish uploading before indexing.')
            c.execute("UPDATE context_uploads SET status='indexing',phase='reading',indexed_units=0,total_units=NULL,unreadable_units=0,error='',updated=? WHERE id=?",(time.time(),upload_id))
            return self.public(self.row(course_id,upload_id,c)),True

    def delete(self,course_id,upload_id):
        with self.store.transaction() as c:
            row=self.row(course_id,upload_id,c)
            if not row: raise HTTPException(404,'Context upload not found.')
            if row['status'] in ('indexing','cancel_requested'):
                c.execute("UPDATE context_uploads SET status='cancel_requested',phase='cancelling',updated=? WHERE id=?",(time.time(),upload_id))
                return False
            self._delete_rows(c,row)
        (self.store.root/'files'/row['path']).unlink(missing_ok=True)
        return True

    def _delete_rows(self,c,row):
            upload_id=row['id'];course_id=row['course_id'];source_id=row['source_id'] or 'src_'+upload_id
            if source_id:
                if self.digests:
                    for table in ('source_digest_fts','source_digest_units','source_digest_merges','source_digest_parts','source_digests'):
                        c.execute('DELETE FROM '+table+' WHERE source_id=?',(source_id,))
                c.execute('DELETE FROM context_page_flags WHERE source_id=?',(source_id,))
                c.execute('DELETE FROM context_protected_fts WHERE protected_id IN (SELECT id FROM context_protected WHERE source_id=?)',(source_id,))
                c.execute('DELETE FROM context_protected WHERE source_id=?',(source_id,))
                c.execute('DELETE FROM context_upload_fts WHERE source_id=?',(source_id,))
                # Course-map nodes that only this material supported are retired, never deleted.
                from .kg_extract import retire_for_pages
                retire_for_pages(c,course_id,[p['id'] for p in c.execute('SELECT id FROM source_pages WHERE source_id=?',(source_id,)).fetchall()])
                c.execute('DELETE FROM source_pages WHERE source_id=?',(source_id,))
                c.execute('DELETE FROM course_sources WHERE id=? AND course_id=?',(source_id,course_id))
            c.execute('DELETE FROM context_upload_chunks WHERE upload_id=?',(upload_id,))
            c.execute('DELETE FROM context_readings WHERE upload_id=?',(upload_id,))
            c.execute('DELETE FROM context_deferred WHERE upload_id=?',(upload_id,))
            c.execute('DELETE FROM context_uploads WHERE id=?',(upload_id,))

    def _check_cancel(self,course_id,upload_id):
        row=self.row(course_id,upload_id)
        if not row or row['status']=='cancel_requested':raise UploadCancelled()

    def _finish_cancel(self,course_id,upload_id):
        with self.store.transaction() as c:
            row=self.row(course_id,upload_id,c)
            if not row or row['status']!='cancel_requested':return
            self._delete_rows(c,row)
        (self.store.root/'files'/row['path']).unlink(missing_ok=True)

    def index(self,course_id,upload_id):
        row=self.row(course_id,upload_id)
        if row and row['status']=='cancel_requested':
            self._finish_cancel(course_id,upload_id);return
        if not row or row['status']!='indexing': return
        path=self.store.root/'files'/row['path']; ext=Path(row['name']).suffix.lower()
        source_id='src_'+upload_id; unreadable=0; count=0; readable=0; flags={}
        try:
            with self.store.transaction() as c:
                c.execute('DELETE FROM context_page_flags WHERE source_id=?',(source_id,))
                c.execute('DELETE FROM context_protected_fts WHERE protected_id IN (SELECT id FROM context_protected WHERE source_id=?)',(source_id,))
                c.execute('DELETE FROM context_protected WHERE source_id=?',(source_id,))
                c.execute('DELETE FROM context_upload_fts WHERE source_id=?',(source_id,))
                c.execute('DELETE FROM source_pages WHERE source_id=?',(source_id,))
                c.execute('DELETE FROM course_sources WHERE id=?',(source_id,))
            h=hashlib.sha256()
            with path.open('rb') as inp:
                while block:=inp.read(1024*1024):
                    h.update(block)
                    if inp.tell()%(64*1024*1024)==0:self._check_cancel(course_id,upload_id)
            image_file=ext in {'.png','.jpg','.jpeg','.webp'}
            metadata={'title':row['name'],'authors':'','course_fit':'User-supplied course source','context_upload':True,'kind':'pdf' if ext=='.pdf' else 'image' if image_file else 'text','scanned_pages':[]}
            def insert(batch, unit_count, missing, total):
                with self.store.transaction() as c:
                    live=self.row(course_id,upload_id,c)
                    if not live or live['status']=='cancel_requested':raise UploadCancelled()
                    c.executemany('INSERT INTO source_pages VALUES (?,?,?,?,?,?,?)',batch)
                    c.executemany('INSERT INTO context_upload_fts(source_id,page_id,text) VALUES (?,?,?)',[(source_id,x[0],x[5]) for x in batch if x[5].strip()])
                    c.executemany('INSERT INTO context_page_flags VALUES (?,?,?)',[(source_id,x[2],flags.pop(x[2])) for x in batch if x[2] in flags])
                    self.protect_batch(c,row,source_id,batch)
                    c.execute('UPDATE context_uploads SET indexed_units=?,total_units=?,unreadable_units=?,updated=? WHERE id=?',(unit_count,total,missing,time.time(),upload_id))
            batch=[]
            if image_file:
                total=1;count=1;unreadable=1;metadata['scanned_pages']=[1]
                flags[1]='Image content has not been transcribed.'
                batch.append((f'{source_id}:1',source_id,1,'Image 1','', '',0))
            elif ext=='.pdf':
                with fitz.open(path) as pdf:
                    if pdf.needs_pass: raise ValueError('PDF is password-protected; provide an unlocked copy.')
                    total=len(pdf)
                    for i in range(total):
                        page=pdf[i]; content=page.get_text(); count=i+1
                        if content.strip():readable+=1
                        visual=bool(page.get_images() or len(page.get_drawings())>2)
                        if not content.strip() or visual:
                            unreadable+=1
                            flags[count]='Page contains unread visual content.' if visual else 'Page has no extractable text.'
                            if len(metadata['scanned_pages'])<50:metadata['scanned_pages'].append(count)
                        batch.append((f'{source_id}:{count}',source_id,count,page.get_label() or str(count),'',content,0))
                        if len(batch)>=16:insert(batch,count,unreadable,total);batch=[]
            else:
                total=None;decoder=codecs.getincrementaldecoder('utf-8-sig')('strict');buffer=''
                with path.open('rb') as inp:
                    while raw:=inp.read(256*1024):
                        buffer+=decoder.decode(raw)
                        while len(buffer)>=TEXT_UNIT:
                            count+=1;chunk=buffer[:TEXT_UNIT];buffer=buffer[TEXT_UNIT:]
                            if chunk.strip():readable+=1
                            batch.append((f'{source_id}:{count}',source_id,count,f'Text segment {count}','',chunk,0))
                            if len(batch)>=16:insert(batch,count,0,None);batch=[]
                    buffer+=decoder.decode(b'',final=True)
                if buffer:
                    count+=1
                    if buffer.strip():readable+=1
                    batch.append((f'{source_id}:{count}',source_id,count,f'Text segment {count}','',buffer,0))
                total=count
            if batch:insert(batch,count,unreadable,total)
            metadata['unreadable_page_count']=unreadable
            state='unreadable' if not readable else 'partial' if unreadable else 'ready'
            error=('Some pages contain images or diagrams that have not been read.' if state=='partial' else
                   'Image saved, but its contents have not been transcribed or indexed.' if state=='unreadable' and image_file else
                   'No extractable text was found; the original is saved but its contents were not read.' if state=='unreadable' else '')
            with self.store.transaction() as c:
                live=self.row(course_id,upload_id,c)
                if not live or live['status']=='cancel_requested':raise UploadCancelled()
                if live.get('deferred') and state=='ready':
                    c.execute('DELETE FROM context_deferred WHERE upload_id=?',(upload_id,));metadata['deferred']=False
                else:metadata['deferred']=bool(live.get('deferred'))
                c.execute('INSERT INTO course_sources VALUES (?,?,?,?,?,?,?,?,?)',(source_id,course_id,row['name'],row['role'],row['path'],h.hexdigest(),count,dumps(metadata),time.time()))
                c.execute('UPDATE context_uploads SET status=?,phase=?,indexed_units=?,total_units=?,unreadable_units=?,error=?,source_id=?,updated=? WHERE id=?',(state,'complete',count,total,unreadable,error,source_id,time.time(),upload_id))
        except UploadCancelled:
            self._finish_cancel(course_id,upload_id)
        except Exception as exc:
            with self.store.transaction() as c:
                c.execute('DELETE FROM context_page_flags WHERE source_id=?',(source_id,))
                c.execute('DELETE FROM context_protected_fts WHERE protected_id IN (SELECT id FROM context_protected WHERE source_id=?)',(source_id,))
                c.execute('DELETE FROM context_protected WHERE source_id=?',(source_id,))
                c.execute('DELETE FROM context_upload_fts WHERE source_id=?',(source_id,))
                c.execute('DELETE FROM source_pages WHERE source_id=?',(source_id,))
                c.execute('DELETE FROM course_sources WHERE id=?',(source_id,))
                message=('Text is not valid UTF-8. The original is saved; provide a UTF-8 copy.' if isinstance(exc,UnicodeDecodeError) else
                         str(exc) if isinstance(exc,ValueError) else 'This file could not be indexed. The original is saved; retry or provide a readable file.')
                c.execute("UPDATE context_uploads SET status='failed',phase='failed',error=?,updated=? WHERE id=?",(message[:500],time.time(),upload_id))
        # Provider failures must not delete successfully extracted originals.
        final=self.row(course_id,upload_id)
        if self.digests and final and final['source_id'] and final['status'] in ('ready','partial','unreadable'):
            self.digests.enqueue(final['source_id'])

    @staticmethod
    def protect_batch(c,row,source_id,batch):
        """Incrementally index possible original questions for the reservation gate."""
        if row['role']=='key':return
        from .reserved import clean_math, signature
        protected=[]
        for page in batch:
            text=page[5]
            if not text.strip():continue
            pattern=(r'(?m)^\s*Exercise\s+(\d+\.\d+)\.' if row['role']=='book' else
                     r'(?m)^\s*(?:(?:Problem|Question)\s+)?(\d{1,3})[.)]\s+')
            matches=list(re.finditer(pattern,text))
            parts=[(m[1],text[m.end():matches[i+1].start() if i+1<len(matches) else len(text)]) for i,m in enumerate(matches)]
            if row['role']!='book':parts.append(('page',text))
            for i,(ref,body) in enumerate(parts):
                body=re.split(r'(?im)^\s*(?:solution|answer|proof)\s*[:.]',body,maxsplit=1)[0].strip()[:12000]
                if len(body)<20:continue
                pid=f'{source_id}:{page[2]}:{ref}:{i}'
                protected.append((pid,source_id,page[2],ref,row['role'],body,signature(body),clean_math(body).lower(),dumps(re.findall(r'\d+',clean_math(body)))))
        c.executemany('INSERT INTO context_protected VALUES (?,?,?,?,?,?,?,?,?)',protected)
        c.executemany('INSERT INTO context_protected_fts(protected_id,text) VALUES (?,?)',[(p[0],p[5]) for p in protected])

    def preview(self,course_id,upload_id,page):
        row=self.row(course_id,upload_id)
        if not row:raise HTTPException(404,'Context upload not found.')
        if row['role']=='key':raise HTTPException(403,'Solution-key pages are not available in the learner view.')
        if row['status'] not in ('ready','partial','unreadable') or type(page) is not int or not 1<=page<=(row['total_units'] or 0):
            raise HTTPException(404,'That page is not available.')
        path=self.store.root/'files'/row['path'];ext=path.suffix.lower()
        try:
            if ext=='.pdf':
                with fitz.open(path) as pdf:
                    p=pdf[page-1];rect=p.rect
                    if rect.width<=0 or rect.height<=0:raise ValueError('Invalid PDF page size.')
                    scale=min(2,1200/max(rect.width,rect.height))
                    return p.get_pixmap(matrix=fitz.Matrix(scale,scale),alpha=False).tobytes('png')
            if ext not in {'.png','.jpg','.jpeg','.webp'}:raise HTTPException(404,'Text segments do not have page images.')
            if row['size']>25_000_000:raise HTTPException(413,'Image preview is limited to 25 MB. The original remains saved.')
            with Image.open(path) as image:
                if image.width*image.height>40_000_000:raise HTTPException(413,'Image is too large to preview safely; the original remains saved.')
                image.thumbnail((1200,1200));out=io.BytesIO();image.convert('RGB').save(out,format='PNG');return out.getvalue()
        except (ValueError,RuntimeError,UnidentifiedImageError,OSError):
            raise HTTPException(422,'This page cannot be rendered. The original remains saved.') from None

    def read_page(self,course_id,upload_id,page,refresh=False):
        row=self.row(course_id,upload_id)
        if not row:raise HTTPException(404,'Context upload not found.')
        existing=self.store.one('SELECT proposed,confirmed FROM context_readings WHERE upload_id=? AND page=?',(upload_id,page))
        if existing and (not refresh or existing['confirmed']):
            return {'page':page,'reading':existing['confirmed'] or existing['proposed'],'confirmed':bool(existing['confirmed'])}
        if not self.store.one('SELECT 1 FROM context_page_flags WHERE source_id=? AND page=?',(row['source_id'],page)):
            raise HTTPException(409,'This page has no unconfirmed visual reading.')
        if self.vision is None:raise HTTPException(503,'Transcription is unavailable. The original remains saved.')
        image=self.preview(course_id,upload_id,page)
        try:result=literal_vision(self.vision,['data:image/png;base64,'+base64.b64encode(image).decode('ascii')])
        except AIUnavailable:raise HTTPException(503,'The transcription needs a retry. The original remains saved.') from None
        proposed=result['transcription']
        with self.store.transaction() as c:
            live=self.row(course_id,upload_id,c)
            if not live or live['status'] not in ('partial','unreadable','ready'):
                raise HTTPException(409,'This upload is no longer available for transcription.')
            if not c.execute('SELECT 1 FROM context_page_flags WHERE source_id=? AND page=?',(live['source_id'],page)).fetchone():
                raise HTTPException(409,'This page has already been confirmed or removed.')
            existing=c.execute('SELECT confirmed FROM context_readings WHERE upload_id=? AND page=?',(upload_id,page)).fetchone()
            c.execute('INSERT OR REPLACE INTO context_readings VALUES (?,?,?,?,?)',(upload_id,page,proposed,existing['confirmed'] if existing else '',time.time()))
        return {'page':page,'reading':proposed,'uncertain_symbols':result['uncertain_symbols'],'readable':result['readable']}

    def confirm_page(self,course_id,upload_id,page,reading):
        if type(page) is not int or not isinstance(reading,str) or not reading.strip() or len(reading)>24000:
            raise HTTPException(422,'Supply the confirmed page transcription (up to 24,000 characters).')
        if '[?]' in reading:raise HTTPException(422,'Resolve unreadable markers before adding this page to searchable context.')
        row=self.row(course_id,upload_id)
        if not row or not row['source_id']:raise HTTPException(404,'Context upload not found.')
        with self.store.transaction() as c:
            proposed=c.execute('SELECT proposed,confirmed FROM context_readings WHERE upload_id=? AND page=?',(upload_id,page)).fetchone()
            old=c.execute('SELECT text FROM source_pages WHERE id=?',(f"{row['source_id']}:{page}",)).fetchone()
            if not proposed or not old:raise HTTPException(409,'Request and review a transcription of this page first.')
            if proposed['confirmed']:
                if proposed['confirmed']==reading:return self.public(self.row(course_id,upload_id,c))
                raise HTTPException(409,'This page already has a different confirmed transcription.')
            if not c.execute('SELECT 1 FROM context_page_flags WHERE source_id=? AND page=?',(row['source_id'],page)).fetchone():
                raise HTTPException(409,'This page has no unconfirmed visual reading.')
            content=(old['text']+'\n\nConfirmed visual transcription:\n'+reading) if old['text'].strip() else reading
            pid=f"{row['source_id']}:{page}"
            c.execute('UPDATE source_pages SET text=? WHERE id=?',(content,pid))
            c.execute('DELETE FROM context_upload_fts WHERE page_id=?',(pid,))
            c.execute('INSERT INTO context_upload_fts(source_id,page_id,text) VALUES (?,?,?)',(row['source_id'],pid,content))
            c.execute('DELETE FROM context_protected_fts WHERE protected_id IN (SELECT id FROM context_protected WHERE source_id=? AND page=?)',(row['source_id'],page))
            c.execute('DELETE FROM context_protected WHERE source_id=? AND page=?',(row['source_id'],page))
            self.protect_batch(c,row,row['source_id'],[(pid,row['source_id'],page,'','',content,0)])
            c.execute('DELETE FROM context_page_flags WHERE source_id=? AND page=?',(row['source_id'],page))
            c.execute('UPDATE context_readings SET confirmed=?,updated=? WHERE upload_id=? AND page=?',(reading,time.time(),upload_id,page))
            remaining=max(0,row['unreadable_units']-1);status='partial' if remaining else 'ready'
            if not remaining:
                c.execute('DELETE FROM context_deferred WHERE upload_id=?',(upload_id,))
                c.execute("UPDATE course_sources SET metadata=json_set(metadata,'$.deferred',json('false')) WHERE id=? AND course_id=?",(row['source_id'],course_id))
            message='Some pages contain images or diagrams that have not been read.' if remaining else ''
            c.execute('UPDATE context_uploads SET status=?,unreadable_units=?,error=?,updated=? WHERE id=?',(status,remaining,message,time.time(),upload_id))
            return self.public(self.row(course_id,upload_id,c))


def create_context_router(store, vision=None, uploads=None):
    uploads=uploads or ContextUploads(store,vision);router=APIRouter()
    root='/api/courses/{course_id}/context-uploads'
    @router.get(root)
    def list_uploads(course_id:str):
        if not store.one('SELECT id FROM courses WHERE id=?',(course_id,)):raise HTTPException(404,'Subject not found.')
        with store.connect() as c:
            used=uploads.used(course_id,c)
            rows=c.execute('SELECT u.*,EXISTS(SELECT 1 FROM context_deferred d WHERE d.upload_id=u.id) AS deferred FROM context_uploads u WHERE course_id=? ORDER BY created DESC',(course_id,)).fetchall()
            return {'uploads':[uploads.public(dict(r)) for r in rows],'used_bytes':used,'limit_bytes':LIMIT_BYTES}
    @router.post(root)
    async def create(course_id:str,request:Request):return {'upload':uploads.create(course_id,await request.json())}
    @router.get(root+'/{upload_id}')
    def get(course_id:str,upload_id:str):return {'upload':uploads.public(uploads.row(course_id,upload_id))}
    @router.put(root+'/{upload_id}')
    async def put(course_id:str,upload_id:str,request:Request):
        try:offset=int(request.headers.get('upload-offset',''))
        except ValueError:raise HTTPException(422,'Supply a valid upload offset.') from None
        content_length=request.headers.get('content-length')
        if content_length and (not content_length.isdigit() or int(content_length)>CHUNK_BYTES):raise HTTPException(413,'Chunk must be at most 8 MiB.')
        payload=bytearray()
        async for block in request.stream():
            payload.extend(block)
            if len(payload)>CHUNK_BYTES:raise HTTPException(413,'Chunk must be at most 8 MiB.')
        return {'upload':uploads.put(course_id,upload_id,offset,request.headers.get('x-chunk-sha256',''),payload)}
    @router.post(root+'/{upload_id}/complete')
    def complete(course_id:str,upload_id:str,background:BackgroundTasks):
        row,run=uploads.queue(course_id,upload_id)
        if run:background.add_task(uploads.index,course_id,upload_id)
        return {'upload':row}
    @router.post(root+'/{upload_id}/defer')
    async def defer(course_id:str,upload_id:str,request:Request):
        body=await request.json()
        if not isinstance(body,dict) or set(body)!={'deferred'}:raise HTTPException(422,'Choose whether to set this material aside.')
        return {'upload':uploads.defer(course_id,upload_id,body['deferred'])}
    @router.get(root+'/{upload_id}/pages/{page}')
    def preview(course_id:str,upload_id:str,page:int):return Response(uploads.preview(course_id,upload_id,page),media_type='image/png')
    @router.post(root+'/{upload_id}/reading')
    async def reading(course_id:str,upload_id:str,request:Request):
        body=await request.json()
        if not isinstance(body,dict) or type(body.get('page')) is not int:raise HTTPException(422,'Choose a page.')
        import asyncio
        return await asyncio.to_thread(uploads.read_page,course_id,upload_id,body['page'],body.get('refresh') is True)
    @router.get(root+'/{upload_id}/reading/{page}')
    def get_reading(course_id:str,upload_id:str,page:int):
        if not uploads.row(course_id,upload_id):raise HTTPException(404,'Context upload not found.')
        result=store.one('SELECT proposed,confirmed FROM context_readings WHERE upload_id=? AND page=?',(upload_id,page))
        if not result:raise HTTPException(404,'No transcription has been proposed for this page.')
        return {'page':page,'reading':result['confirmed'] or result['proposed'],'confirmed':bool(result['confirmed'])}
    @router.post(root+'/{upload_id}/reading/confirm')
    async def confirm(course_id:str,upload_id:str,request:Request):
        body=await request.json()
        if not isinstance(body,dict):raise HTTPException(422,'Supply a confirmed transcription.')
        result=uploads.confirm_page(course_id,upload_id,body.get('page'),body.get('reading'))
        if uploads.digests and result.get('source_id'):uploads.digests.enqueue(result['source_id'],retry=True)
        return {'upload':result}
    @router.delete(root+'/{upload_id}')
    def delete(course_id:str,upload_id:str):
        removed=uploads.delete(course_id,upload_id)
        return {'deleted':removed,'cancel_requested':not removed}
    return router

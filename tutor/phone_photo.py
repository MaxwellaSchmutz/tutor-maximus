"""Temporary, upload-only local-network bridge for a learner's phone.

The tutoring app remains bound to loopback. This separate listener carries no
workspace APIs, credentials, questions, or learner records. Images stay in
memory until the desktop collects them, the transfer expires, or it is closed.
"""
import base64
import hashlib
import hmac
import ipaddress
import io
import re
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from fastapi import APIRouter, HTTPException, Request, Response

from PIL import Image, UnidentifiedImageError


TTL_SECONDS = 600
MAX_PHOTO_BYTES = 10_000_000
MAX_PIXELS = 40_000_000
MAX_PHOTOS = 3

# This page is intentionally self-contained. The capability is carried only in
# the URL fragment, then sent in a request header, never in a request URL.
PHONE_PAGE = '''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#f7f7f4" media="(prefers-color-scheme: light)"><meta name="theme-color" content="#15191b"><meta name="referrer" content="no-referrer"><title>Send photos to Tutor Maximus</title><style>:root{color-scheme:dark;--bg:#15191b;--raised:#22282b;--text:#d9dedb;--muted:#95a09b;--accent:#8fb8a6;--accent-ink:#10201a;--focus:#a9cfe0}@media(prefers-color-scheme:light){:root{color-scheme:light;--bg:#f7f7f4;--raised:#ffffff;--text:#202a25;--muted:#55635b;--accent:#2c5f4b;--accent-ink:#ffffff;--focus:#1d6a8a}}body{margin:0;background:var(--bg);color:var(--text);font:16px/1.5 system-ui,sans-serif}main{max-width:34rem;margin:3rem auto;padding:0 1.3rem}h1{font:2rem Georgia,serif}label,button{display:block;margin:1rem 0}input{display:block;width:100%;margin-top:.6rem}button{background:var(--accent);color:var(--accent-ink);border:0;border-radius:.6rem;padding:.9rem 1.3rem;font:inherit;font-weight:600}button:disabled{background:var(--raised);color:var(--muted)}:focus-visible{outline:2px solid var(--focus);outline-offset:2px}#status{min-height:2rem}small{color:var(--muted)}</style></head><body><main><h1>Send your work</h1><p>Choose or take photos of your written work. They will appear in your open tutoring question.</p><label>Photos of your work<input id="photos" type="file" accept="image/*" multiple></label><button id="send" type="button">Send photos</button><p id="status" role="status" aria-live="polite"></p><small>Up to three pages. Keep this page open while sending.</small></main><script>
const input=document.getElementById('photos'),button=document.getElementById('send'),status=document.getElementById('status');
const token=decodeURIComponent(location.hash.slice(1))||sessionStorage.getItem('phone-upload-token')||'';if(token)sessionStorage.setItem('phone-upload-token',token);history.replaceState(null,'',location.pathname);
const ids=JSON.parse(sessionStorage.getItem('phone-upload-ids')||'{}');
function uploadId(file,index){const key=[file.name,file.size,file.lastModified,index].join(':');if(!ids[key]){ids[key]=crypto.randomUUID?crypto.randomUUID():String(Date.now())+'-'+index+'-'+Math.random().toString(36).slice(2);sessionStorage.setItem('phone-upload-ids',JSON.stringify(ids))}return ids[key]}
function compress(file){return new Promise((resolve,reject)=>{if(file.type&&!file.type.startsWith('image/'))return reject(new Error('Choose a photo or image.'));const img=new Image(),url=URL.createObjectURL(file);img.onload=()=>{try{const scale=Math.min(1,1800/Math.max(img.width,img.height)),c=document.createElement('canvas');c.width=Math.max(1,Math.round(img.width*scale));c.height=Math.max(1,Math.round(img.height*scale));c.getContext('2d').drawImage(img,0,0,c.width,c.height);c.toBlob(b=>b?resolve(b):reject(new Error('Could not read that photo.')),'image/jpeg',.9);}catch(e){reject(new Error('Could not read that photo.'));}finally{URL.revokeObjectURL(url)}};img.onerror=()=>{URL.revokeObjectURL(url);reject(new Error('This photo format could not be read. Try JPEG or PNG, or take a new photo.'))};img.src=url})}
button.onclick=async()=>{const files=[...input.files];if(!token){status.textContent='This link is incomplete. Scan a new code on your computer.';return}if(!files.length||files.length>3){status.textContent='Choose one to three photos.';return}button.disabled=true;try{for(let i=0;i<files.length;i++){status.textContent='Sending page '+(i+1)+' of '+files.length+'…';const blob=await compress(files[i]);const id=uploadId(files[i],i);const response=await fetch('upload',{method:'POST',headers:{'Content-Type':'image/jpeg','X-Upload-Token':token,'X-Upload-Id':id},body:blob,credentials:'omit',cache:'no-store'});if(!response.ok){const info=await response.json().catch(()=>({}));throw new Error(info.detail||'The photo could not be sent.')} }status.textContent='Sent. Keep your original photos until they appear on your computer.';input.value=''}catch(e){status.textContent=e.message||'Connection lost. Return to your computer and scan a new code if needed.'}finally{button.disabled=false}};
</script></body></html>'''.encode('utf-8')


def local_ipv4():
    """Find the address used by the default route without sending a packet."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(('1.1.1.1', 53))
            address = probe.getsockname()[0]
        parsed = ipaddress.ip_address(address)
        if parsed.version == 4 and parsed.is_private and not parsed.is_loopback and not parsed.is_link_local:
            return address
    except OSError:
        pass
    raise RuntimeError('No private local network address is available. Connect this computer and your phone to the same Wi-Fi and try again.')


# The hosted page loads the same script as the LAN page under the app's CSP.
_page_head, _, _page_tail = PHONE_PAGE.partition(b"<script>")
PHONE_SCRIPT, _, _page_end = _page_tail.partition(b"</script>")
HOSTED_PAGE = _page_head + b'<script src="/phone/client.js"></script>' + _page_end

class Transfer:
    def __init__(self, course_id, session_id, question_id, address, ttl=TTL_SECONDS, hosted_origin=None):
        self.id = secrets.token_urlsafe(24)
        self.token = secrets.token_urlsafe(32)
        self.course_id, self.session_id, self.question_id = course_id, session_id, question_id
        self.expires_at = time.time() + ttl
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._photos = []
        self._seen = {}
        self._server = None
        if hosted_origin:
            self.origin = hosted_origin
            self.url = f"{hosted_origin}/phone/{self.id}/#{self.token}"
            threading.Thread(target=self._expire, args=(ttl,), daemon=True).start()
            return
        transfer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass  # Never log capabilities, image data, or phone identifiers.

            def setup(self):
                super().setup()
                self.connection.settimeout(15)

            def respond(self, status, body, content_type='application/json'):
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('X-Frame-Options', 'DENY')
                self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src blob:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path != '/' or transfer.closed:
                    return self.respond(404, b'{"detail":"This link is unavailable."}')
                self.respond(200, PHONE_PAGE, 'text/html; charset=utf-8')

            def do_POST(self):
                if self.path != '/upload' or transfer.closed:
                    return self.respond(404, b'{"detail":"This link is unavailable."}')
                try:
                    request_id, ctype, length = transfer.check_headers(self.headers)
                    transfer.receive(request_id, ctype, length, self.rfile.read(length))
                except HTTPException as exc:
                    import json
                    return self.respond(exc.status_code, json.dumps({"detail":exc.detail}).encode())
                self.respond(200,b'{"ok":true}')

        self._server = ThreadingHTTPServer((address,0),Handler)
        self._server.daemon_threads = True
        port = self._server.server_port
        self.origin = f'http://{address}:{port}'
        self.url = self.origin+'/#'+self.token
        threading.Thread(target=self._server.serve_forever,kwargs={'poll_interval':.2},daemon=True).start()
        threading.Thread(target=self._expire,args=(ttl,),daemon=True).start()

    def check_headers(self, headers):
        origin = headers.get('Origin', '')
        if origin and origin != self.origin:
            raise HTTPException(403, 'This request is not from the upload page.')
        supplied = headers.get('X-Upload-Token', '')
        if not supplied.isascii() or not hmac.compare_digest(supplied, self.token):
            raise HTTPException(403, 'Scan the code again to send photos.')
        request_id = headers.get('X-Upload-Id', '')
        if not re.fullmatch(r'[A-Za-z0-9_-]{8,100}', request_id):
            raise HTTPException(400, 'The photo request is invalid.')
        raw_length = headers.get('Content-Length', '')
        if not re.fullmatch(r'[0-9]{1,9}', raw_length) or not 1 <= int(raw_length) <= MAX_PHOTO_BYTES:
            raise HTTPException(413, 'Each photo must be under 10 MB.')
        ctype = headers.get('Content-Type', '').lower().split(';', 1)[0]
        if ctype not in ('image/jpeg','image/png'):
            raise HTTPException(415, 'Choose a JPEG or PNG image.')
        return request_id, ctype, int(raw_length)

    def receive(self, request_id, ctype, length, raw):
        try:
            if len(raw) != length:
                raise ValueError('incomplete')
            with Image.open(io.BytesIO(raw)) as image:
                if image.format not in ('JPEG','PNG') or image.width * image.height > MAX_PIXELS:
                    raise ValueError('invalid image')
                if ctype != {'JPEG':'image/jpeg','PNG':'image/png'}[image.format]:
                    raise ValueError('invalid type')
                image.verify()
        except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError):
            raise HTTPException(400, 'This image could not be read.') from None
        digest = hashlib.sha256(raw).hexdigest()
        with self._lock:
            if self.closed:
                raise HTTPException(410, 'This transfer expired.')
            existing = self._seen.get(request_id)
            if existing:
                if existing != digest:
                    raise HTTPException(409, 'This photo request was already used.')
                return
            if len(self._photos) >= MAX_PHOTOS:
                raise HTTPException(409, 'This transfer already has three pages.')
            self._seen[request_id] = digest
            self._photos.append({'id':request_id,'data_url':'data:'+ctype+';base64,'+base64.b64encode(raw).decode('ascii')})

    @property
    def closed(self):
        return self._done.is_set() or time.time() >= self.expires_at

    def _expire(self,ttl):
        self._done.wait(ttl)
        self.close()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()

    def close(self):
        self._done.set()
        with self._lock:self._photos.clear();self._seen.clear()

    def view(self):
        with self._lock:
            return {'status':'expired' if self.closed else 'open','question_id':self.question_id,
                    'photos':list(self._photos) if not self.closed else [],'expires_at':self.expires_at}


class PhonePhotos:
    def __init__(self, address_resolver=local_ipv4, hosted_origin=None):
        self.hosted_origin=hosted_origin
        self.resolve=address_resolver
        self._lock=threading.Lock()
        self._transfers={}

    def start(self,course_id,session_id,question_id):
        with self._lock:
            self._transfers={k:v for k,v in self._transfers.items() if not v.closed}
            if len(self._transfers)>=5:raise RuntimeError('Close an existing phone transfer before opening another.')
            if self.hosted_origin and not self.hosted_origin.startswith('https://'):
                raise RuntimeError('Hosted phone uploads require an HTTPS public origin.')
            address = None if self.hosted_origin else self.resolve()
            transfer=Transfer(course_id,session_id,question_id,address,hosted_origin=self.hosted_origin)
            self._transfers[transfer.id]=transfer
            return {'transfer_id':transfer.id,'url':transfer.url,'expires_at':transfer.expires_at}

    def get(self,transfer_id,course_id,session_id):
        with self._lock:
            transfer=self._transfers.get(transfer_id)
        if not transfer or (transfer.course_id,transfer.session_id)!=(course_id,session_id):return None
        return transfer

    def close_all(self):
        with self._lock:transfers=list(self._transfers.values());self._transfers.clear()
        for transfer in transfers:transfer.close()

    def hosted_transfer(self, transfer_id):
        with self._lock:
            transfer=self._transfers.get(transfer_id)
        if not self.hosted_origin or not transfer or transfer.closed:
            raise HTTPException(404, 'This link is unavailable.')
        return transfer


def hosted_router(manager):
    router = APIRouter(prefix='/phone')

    @router.get('/client.js')
    def client_script():
        return Response(PHONE_SCRIPT, media_type='text/javascript')

    @router.get('/{transfer_id}/')
    def landing(transfer_id: str):
        manager.hosted_transfer(transfer_id)
        return Response(HOSTED_PAGE, media_type='text/html')

    @router.post('/{transfer_id}/upload')
    async def upload(transfer_id: str, request: Request):
        transfer = manager.hosted_transfer(transfer_id)
        request_id, ctype, length = transfer.check_headers(request.headers)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > length:
                raise HTTPException(413, 'The image exceeds the declared size.')
            body.extend(chunk)
        transfer.receive(request_id, ctype, length, body)
        return {'ok':True}

    return router

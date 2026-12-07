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

from PIL import Image, UnidentifiedImageError


TTL_SECONDS = 600
MAX_PHOTO_BYTES = 10_000_000
MAX_PIXELS = 40_000_000
MAX_PHOTOS = 3

# This page is intentionally self-contained. The capability is carried only in
# the URL fragment, then sent in a request header, never in a request URL.
PHONE_PAGE = '''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer"><title>Send photos to Tutor Maximus</title><style>body{margin:0;background:#f7f6f0;color:#173a32;font:16px/1.5 system-ui,sans-serif}main{max-width:34rem;margin:3rem auto;padding:0 1.3rem}h1{font:2rem Georgia,serif}label,button{display:block;margin:1rem 0}input{display:block;width:100%;margin-top:.6rem}button{background:#164f3e;color:white;border:0;border-radius:.6rem;padding:.9rem 1.3rem;font:inherit;font-weight:600}button:disabled{opacity:.55}#status{min-height:2rem}small{color:#53645c}</style></head><body><main><h1>Send your work</h1><p>Choose or take photos of your written work. They will appear in your open tutoring question.</p><label>Photos of your work<input id="photos" type="file" accept="image/*" multiple></label><button id="send" type="button">Send photos</button><p id="status" role="status" aria-live="polite"></p><small>Up to three pages. Keep this page open while sending.</small></main><script>
const input=document.getElementById('photos'),button=document.getElementById('send'),status=document.getElementById('status');
const token=decodeURIComponent(location.hash.slice(1))||sessionStorage.getItem('phone-upload-token')||'';if(token)sessionStorage.setItem('phone-upload-token',token);history.replaceState(null,'',location.pathname);
const ids=JSON.parse(sessionStorage.getItem('phone-upload-ids')||'{}');
function uploadId(file,index){const key=[file.name,file.size,file.lastModified,index].join(':');if(!ids[key]){ids[key]=crypto.randomUUID?crypto.randomUUID():String(Date.now())+'-'+index+'-'+Math.random().toString(36).slice(2);sessionStorage.setItem('phone-upload-ids',JSON.stringify(ids))}return ids[key]}
function compress(file){return new Promise((resolve,reject)=>{if(file.type&&!file.type.startsWith('image/'))return reject(new Error('Choose a photo or image.'));const img=new Image(),url=URL.createObjectURL(file);img.onload=()=>{try{const scale=Math.min(1,1800/Math.max(img.width,img.height)),c=document.createElement('canvas');c.width=Math.max(1,Math.round(img.width*scale));c.height=Math.max(1,Math.round(img.height*scale));c.getContext('2d').drawImage(img,0,0,c.width,c.height);c.toBlob(b=>b?resolve(b):reject(new Error('Could not read that photo.')),'image/jpeg',.9);}catch(e){reject(new Error('Could not read that photo.'));}finally{URL.revokeObjectURL(url)}};img.onerror=()=>{URL.revokeObjectURL(url);reject(new Error('This photo format could not be read. Try JPEG or PNG, or take a new photo.'))};img.src=url})}
button.onclick=async()=>{const files=[...input.files];if(!token){status.textContent='This link is incomplete. Scan a new code on your computer.';return}if(!files.length||files.length>3){status.textContent='Choose one to three photos.';return}button.disabled=true;try{for(let i=0;i<files.length;i++){status.textContent='Sending page '+(i+1)+' of '+files.length+'…';const blob=await compress(files[i]);const id=uploadId(files[i],i);const response=await fetch('/upload',{method:'POST',headers:{'Content-Type':'image/jpeg','X-Upload-Token':token,'X-Upload-Id':id},body:blob,credentials:'omit',cache:'no-store'});if(!response.ok){const info=await response.json().catch(()=>({}));throw new Error(info.detail||'The photo could not be sent.')} }status.textContent='Sent. Keep your original photos until they appear on your computer.';input.value=''}catch(e){status.textContent=e.message||'Connection lost. Return to your computer and scan a new code if needed.'}finally{button.disabled=false}};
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


class Transfer:
    def __init__(self, course_id, session_id, question_id, address, ttl=TTL_SECONDS):
        self.id = secrets.token_urlsafe(24)
        self.token = secrets.token_urlsafe(32)
        self.course_id, self.session_id, self.question_id = course_id, session_id, question_id
        self.expires_at = time.time() + ttl
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._photos = []
        self._seen = {}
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
                origin=self.headers.get('Origin','')
                if origin and origin != transfer.origin:
                    return self.respond(403, b'{"detail":"This request is not from the upload page."}')
                supplied=self.headers.get('X-Upload-Token','')
                if not hmac.compare_digest(supplied,transfer.token):
                    return self.respond(403, b'{"detail":"Scan the code again to send photos."}')
                request_id=self.headers.get('X-Upload-Id','')
                if not re.fullmatch(r'[A-Za-z0-9_-]{8,100}',request_id):
                    return self.respond(400,b'{"detail":"The photo request is invalid."}')
                raw_length=self.headers.get('Content-Length','')
                if not raw_length.isdigit() or int(raw_length)<1 or int(raw_length)>MAX_PHOTO_BYTES:
                    return self.respond(413,b'{"detail":"Each photo must be under 10 MB."}')
                ctype=self.headers.get('Content-Type','').lower().split(';',1)[0]
                if ctype not in ('image/jpeg','image/png'):
                    return self.respond(415,b'{"detail":"Choose a JPEG or PNG image."}')
                try:
                    raw=self.rfile.read(int(raw_length))
                    if len(raw)!=int(raw_length):raise ValueError('incomplete')
                    with Image.open(io.BytesIO(raw)) as image:
                        if image.format not in ('JPEG','PNG') or image.width*image.height>MAX_PIXELS:
                            raise ValueError('invalid image')
                        if ctype != {'JPEG':'image/jpeg','PNG':'image/png'}[image.format]:raise ValueError('invalid type')
                        image.verify()
                except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError):
                    return self.respond(400,b'{"detail":"This image could not be read."}')
                digest=hashlib.sha256(raw).hexdigest()
                with transfer._lock:
                    if transfer.closed:return self.respond(410,b'{"detail":"This transfer expired."}')
                    existing=transfer._seen.get(request_id)
                    if existing:
                        if existing!=digest:return self.respond(409,b'{"detail":"This photo request was already used."}')
                        return self.respond(200,b'{"ok":true}')
                    if len(transfer._photos)>=MAX_PHOTOS:
                        return self.respond(409,b'{"detail":"This transfer already has three pages."}')
                    transfer._seen[request_id]=digest
                    transfer._photos.append({'id':request_id,'data_url':'data:'+ctype+';base64,'+base64.b64encode(raw).decode('ascii')})
                self.respond(200,b'{"ok":true}')

        self._server = ThreadingHTTPServer((address,0),Handler)
        self._server.daemon_threads = True
        port = self._server.server_port
        self.origin = f'http://{address}:{port}'
        self.url = self.origin+'/#'+self.token
        threading.Thread(target=self._server.serve_forever,kwargs={'poll_interval':.2},daemon=True).start()
        threading.Thread(target=self._expire,args=(ttl,),daemon=True).start()

    @property
    def closed(self):
        return self._done.is_set() or time.time() >= self.expires_at

    def _expire(self,ttl):
        self._done.wait(ttl)
        self.close()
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
    def __init__(self, address_resolver=local_ipv4):
        self.resolve=address_resolver
        self._lock=threading.Lock()
        self._transfers={}

    def start(self,course_id,session_id,question_id):
        with self._lock:
            self._transfers={k:v for k,v in self._transfers.items() if not v.closed}
            if len(self._transfers)>=5:raise RuntimeError('Close an existing phone transfer before opening another.')
            transfer=Transfer(course_id,session_id,question_id,self.resolve())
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

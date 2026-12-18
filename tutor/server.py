import base64
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import config, kgraph, registry
from .ai import AIUnavailable, DeepSeek
from .bank import seed
from .db import Store, digest, dumps, uid
from .engine import Engine, policy
from .learning import Learning
from .workers import Workers, render_pages
from .sources import Sources
from .study import Study
from .conversation import Conversation
from .context_upload import ContextUploads, create_context_router
from .source_digest import SourceDigests
from .kg_extract import KnowledgeBuilder
from .curriculum import init_curriculum
from .source_practice import create_source_practice_router
from .phone_photo import PhonePhotos, hosted_router


PREPARE_WAIT = 900      # seconds a prepare job waits for source maps without any progress before asking for a retry
PREPARE_POLL = 0.5
GATEWAY_WAIT = 900      # some Python course routes wait on the model
CSP = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
# Any signed-in account may call these. Every other workspace API needs a workspace account.
SHARED_API = ("/api/home", "/api/me", "/api/logout")


def session_secret(token, account):
    """Digest of the cookie token and the account's password. The token itself is never stored, so the row does not reveal the password."""
    return hashlib.sha256(f"{token}\0{account['password']}".encode()).hexdigest()


def client_address(request):
    """The caller's address. Behind the reverse proxy the peer is a private address and the proxy's last X-Forwarded-For entry is the caller."""
    peer = request.client.host if request.client else ""
    try:
        private = ipaddress.ip_address(peer).is_private
    except ValueError:
        private = False
    forwarded = request.headers.get("x-forwarded-for", "").rsplit(",", 1)[-1].strip()
    return forwarded[:64] if private and forwarded else peer


def body_fields(body, allowed, required=()):
    if not isinstance(body, dict) or set(body)-set(allowed) or any(k not in body for k in required):
        raise HTTPException(422, "Missing or unsupported fields.")


def create_app(root=None, ai_override=None):
    store = Store(root or config.DATA)
    seed(store)
    ai = ai_override or DeepSeek(store)
    engine, learning = Engine(store, ai), Learning(store, ai)
    workers = Workers(store, ai, engine)
    sources = Sources(store)
    if store.root.resolve()==config.DATA.resolve() and not sources.list("math290"):
        sources.index_local()
    study = Study(store,ai,sources)
    conversation = Conversation(store,ai,sources,study)
    context_uploads = ContextUploads(store, conversation.flash)
    source_digests = SourceDigests(store,conversation.flash,conversation.pro)
    context_uploads.digests=source_digests
    conversation.digests=source_digests
    sources.digests=source_digests
    for interrupted in store.rows("SELECT id,course_id FROM jobs WHERE kind='prepare' AND status IN ('queued','running','interrupted')"):
        store.finish_job(interrupted['id'],'failed',{'message':'Preparation was interrupted. Your goal and sources are saved; retry preparation.'})
        available=store.one('SELECT id FROM skills WHERE course_id=? LIMIT 1',(interrupted['course_id'],))
        store.execute('UPDATE courses SET status=? WHERE id=?',('ready' if available else 'needs_preparation',interrupted['course_id']))
    # Recover operations interrupted by a process restart; originals remain immutable.
    store.execute("UPDATE attempts SET status='vision_failed' WHERE status='vision_running'")
    store.execute("UPDATE attempts SET status='grade_failed' WHERE status='grading'")
    # Named sessions have their own table. The older 'sessions' table is left as it was, so an earlier release still runs on this database;
    # its rows carry no name and sign nobody in. 'secret' ties a session to the password it was opened with.
    store.execute("CREATE TABLE IF NOT EXISTS account_sessions (token TEXT PRIMARY KEY, csrf TEXT NOT NULL, expires REAL NOT NULL, account TEXT NOT NULL, secret TEXT NOT NULL)")
    store.execute("DELETE FROM account_sessions WHERE expires<?", (time.time(),))
    phone_photos=PhonePhotos(hosted_origin=config.ORIGIN)
    @asynccontextmanager
    async def lifespan(_app):
        try:yield
        finally:
            phone_photos.close_all()
            source_digests.close()
            for client in [_app.state.python_client, *_app.state.loop_clients.values()]:
                if client:await client.aclose()
    app = FastAPI(title="Tutor Maximus", docs_url=None, redoc_url=None, openapi_url=None,lifespan=lifespan)
    app.state.store, app.state.engine, app.state.ai = store, engine, ai
    app.state.python_transport = app.state.python_client = None      # a test sets python_transport to reach the Python app in-process
    app.state.loop_transports, app.state.loop_clients = {}, {}       # the same for the courses under /course/<id>/, by course id
    app.state.study,app.state.sources=study,sources
    app.state.conversation=conversation
    app.state.context_uploads=context_uploads
    app.state.source_digests=source_digests
    app.include_router(create_context_router(store, uploads=context_uploads))
    app.include_router(create_source_practice_router(conversation,sources))
    app.include_router(hosted_router(phone_photos))
    app.state.phone_photos=phone_photos
    @app.get('/api/courses/{course_id}/source-digests')
    def digest_status(course_id:str):
        if not store.one('SELECT id FROM courses WHERE id=?',(course_id,)):
            raise HTTPException(404,'Subject not found.')
        if conversation.independent_seal():
            raise HTTPException(403,'Source details are hidden during independent work.')
        return source_digests.status(course_id)

    @app.post('/api/courses/{course_id}/source-digests')
    async def digest_sources(course_id:str,request:Request):
        if conversation.independent_seal():
            raise HTTPException(403,'Source preparation is unavailable during independent work.')
        body=await request.json()
        body_fields(body,['retry'])
        return source_digests.enqueue_course(course_id,retry=body.get('retry') is True)
    limits = app.state.limits = defaultdict(deque)

    def prepare_course(course_id, job_id, replenish=False):
        """One prepare job: source maps, then the course map, its check, its skills and goals, then practice.

        Each stage is named in jobs.result while it runs and listed under 'stages' at the end.
        A seeded course keeps its reviewed map, so only practice is prepared for it. A stage
        that cannot finish fails the job and leaves saved work, sources and finished parts alone.
        """
        stages = []
        name = 'source_maps'
        try:
            if registry.seeded(course_id):
                stages.append({'name': 'knowledge_graph', 'status': 'skipped', 'reason': 'This course uses its reviewed course map.'})
            else:
                store.finish_job(job_id, 'running', {'message': 'Building source maps…', 'stage': name})
                state = source_digests.enqueue_course(course_id, retry=replenish)
                moved = lambda s: tuple(s.get(k) for k in ('done_parts', 'ready', 'partial', 'failed'))
                deadline, progress = time.monotonic() + PREPARE_WAIT, moved(state)
                while state['waiting'] and time.monotonic() < deadline:
                    time.sleep(PREPARE_POLL)
                    state = source_digests.status(course_id)
                    if moved(state) != progress:
                        # A textbook needs many model calls. The wait ends on a stall, not on a total that large material cannot meet.
                        deadline, progress = time.monotonic() + PREPARE_WAIT, moved(state)
                    store.finish_job(job_id, 'running', {'message': 'Building source maps…', 'stage': name,
                                                         'done': state['done_parts'], 'total': state['total_parts']})
                if state['waiting']:
                    raise AIUnavailable('Source maps are still being built. Retry preparation when they finish; finished parts are kept.')
                stages.append({'name': name, 'status': 'done', **{k: state[k] for k in ('ready', 'partial', 'failed', 'total')}})
                name = 'knowledge_graph'
                store.finish_job(job_id, 'running', {'message': 'Building the course map…', 'stage': name})
                built = KnowledgeBuilder(store, conversation.pro).build(course_id, job_id)
                stages.append({'name': name, 'status': built['status'], **{k: built[k] for k in ('added', 'changed', 'retired', 'issues')}})
                name = 'validate'
                store.finish_job(job_id, 'running', {'message': 'Checking the course map…', 'stage': name})
                g = kgraph.graph(store, course_id)
                pages = {r['id'] for r in store.rows('SELECT p.id FROM source_pages p JOIN course_sources s ON s.id=p.source_id WHERE s.course_id=?', (course_id,))}
                found = {}
                for finding in kgraph.validate(g, pages):
                    found[finding['kind']] = found.get(finding['kind'], 0) + 1
                stages.append({'name': name, 'status': 'done', 'nodes': len(g['nodes']), 'skills': len(learning.graph_skills(course_id)),
                               'open_issues': len(g['issues']), 'findings': found})
                name = 'skills'
                saved = learning.save_course_map_skills(course_id)
                if saved:
                    init_curriculum(store)      # skills taken from the course map get their concepts and cited pages
                stages.append({'name': name, 'status': 'done' if saved else 'skipped', 'saved': saved})
        except (AIUnavailable, KeyError, TypeError, ValueError) as exc:
            stages.append({'name': name, 'status': 'failed'})
            available = store.one('SELECT id FROM skills WHERE course_id=? LIMIT 1', (course_id,))
            store.execute('UPDATE courses SET status=? WHERE id=?', ('ready' if available else 'needs_preparation', course_id))
            message = str(exc) if isinstance(exc, AIUnavailable) else 'The course map could not be built. Existing work is safe. Retry preparation.'
            store.finish_job(job_id, 'failed', {'message': message, 'stage': name, 'stages': stages})
            return
        learning.prepare(course_id, job_id, replenish)
        job = store.one('SELECT status,result FROM jobs WHERE id=?', (job_id,))
        stages.append({'name': 'practice', 'status': job['status']})
        if job['status'] == 'done':
            init_curriculum(store)      # skills the practice writer named, when there is no course map to take them from
        store.finish_job(job_id, job['status'], {**json.loads(job['result']), 'stages': stages})

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = request.headers.get("host", "").split(":")[0]
        valid_hosts = {"127.0.0.1", "localhost", "testserver"}
        if config.ORIGIN:
            from urllib.parse import urlsplit
            valid_hosts.add(urlsplit(config.ORIGIN).hostname)
        if host not in valid_hosts:
            return JSONResponse({"detail": "Unrecognized host."}, 403)
        path = request.url.path
        expected_origin = config.ORIGIN or f"{request.url.scheme}://{request.headers.get('host')}"
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("origin", expected_origin).rstrip("/") != expected_origin:
            return JSONResponse({"detail": "This request must come from the tutoring workspace."}, 403)
        content_length = request.headers.get("content-length", "0")
        if not content_length.isdigit() or int(content_length) > 32_000_000:
            return JSONResponse({"detail": "Request exceeds the 32 MB batch limit."}, 413)
        token = request.cookies.get("tutor_session", "")
        session = store.one("SELECT csrf,expires,account,secret FROM account_sessions WHERE token=?", (hashlib.sha256(token.encode()).hexdigest(),)) if token else None
        account = config.accounts().get(session["account"]) if session else None
        # A session ends when it expires, when its account is removed and when the account's password changes.
        if session and (session["expires"] < time.time() or not account or not hmac.compare_digest(session["secret"], session_secret(token, account))):
            session = None
        if session:
            session = {**session, "name": account["name"], "space": account["space"], "courses": config.courses_of(account)}
        request.state.session = session
        loop = path.split("/")[2] if path.startswith("/course/") else None      # the course id of /course/<id> and /course/<id>/*
        loop = loop if loop in config.LOOPS else None                           # any other id has no route: 404 for everyone
        proxied = path == "/python" or path.startswith("/python/") or bool(loop)
        if proxied:
            if not session:
                if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
                    return RedirectResponse("/", 303)
                return JSONResponse({"detail": "Sign in to continue."}, 401)
            if loop not in session["courses"] if loop else session["space"] != "python":
                return JSONResponse({"detail": "This course is not part of this account."}, 403)
        if path.startswith(("/api/", "/v1/", "/assessment-imports")) and path not in ("/api/login", "/api/bootstrap"):
            if not session:
                return JSONResponse({"detail": "Open the local workspace or sign in to continue."}, 401)
            if session["space"] != "workspace" and path not in SHARED_API:
                return JSONResponse({"detail": "The workspace is not part of this account."}, 403)
            if request.method not in ("GET", "HEAD") and not hmac.compare_digest(request.headers.get("x-csrf-token", ""), session["csrf"]):
                return JSONResponse({"detail": "Your session needs to be refreshed before saving."}, 403)
        import re
        legacy_help=path.startswith(("/v1/assignments/","/assessment-imports")) or re.fullmatch(r"/api/courses/[^/]+(?:/sessions/.*|/documents/.*|/export)?",path) and request.method=='GET'
        if legacy_help and store.one("SELECT id FROM study_sessions WHERE (mode IN ('PROVE','QUIZ','EXAM','HOMEWORK') OR json_extract(state,'$.loop.independent')=1) AND status NOT IN ('closed','complete','suspended')"):
            return JSONResponse({"detail":"Use the active tutoring session. Earlier solution views reopen when it ends; your saved work is preserved."},403)
        chat_seal=conversation.independent_seal()
        chat_route=re.match(r'^/api/courses/([^/]+)/chat-session(?:/([^/]+))?',path)
        if chat_seal:
            own_chat=bool(chat_route and chat_route[1]==chat_seal['course_id'] and (chat_route[2]==chat_seal['id'] or (chat_route[2] is None and request.method=='GET')))
            # The three model views answer {sealed: true} themselves during independent work, with no detail.
            # A starting-point check is sealed by its own unanswered question; its start request may be replayed and decides for itself.
            model_view=request.method=='GET' and re.fullmatch(r'/api/courses/[^/]+/(?:learner-model|explain|knowledge-graph)',path) or bool(
                chat_route and chat_route[1]==chat_seal['course_id'] and chat_route[2]=='diagnostic' and request.method=='POST')
            if not own_chat and not model_view and (legacy_help or path.startswith('/v1/') or path.startswith('/assessment-imports') or path=='/api/courses' and request.method!='GET' or re.match(r'^/api/courses/[^/]+/',path)):
                return JSONResponse({'detail':'Return to the active independent conversation before opening other learning material.'},403)
        if chat_route:
            legacy_seal=store.one("SELECT course_id,mode FROM study_sessions WHERE (mode IN ('PROVE','QUIZ','EXAM') OR json_extract(state,'$.loop.independent')=1) AND status NOT IN ('closed','complete','suspended') LIMIT 1")
            if legacy_seal and legacy_seal['course_id']!=chat_route[1]:
                return JSONResponse({'detail':'Finish the active independent session before opening another subject.'},403)
        handoff_match=re.match(r'^/api/courses/([^/]+)/(?:learn|study/([^/]+)/events)$',path)
        if handoff_match and request.method=='POST':
            handoff=conversation.active_handoff(handoff_match[1])
            if handoff and (handoff_match[2] is None or handoff_match[2]==handoff['study_id']):
                return JSONResponse({'detail':'This saved question is being continued in chat. End the chat before reopening the earlier workspace.'},409)
        if path.startswith(("/api/", "/v1/", "/assessment-imports")):
            transfer=bool(request.method in ('PUT','GET') and re.fullmatch(r'/api/courses/[^/]+/context-uploads(?:/[^/]+)?',path))
            category = 'context_transfer' if transfer else "writes" if request.method == "POST" else "reads"
            key = (hashlib.sha256(token.encode()).hexdigest() if token else request.client.host, category)
            bucket = limits[key]
            now = time.monotonic()
            while bucket and bucket[0] < now-60:
                bucket.popleft()
            if len(bucket) >= (2400 if transfer else 100 if category == "writes" else 300):
                return JSONResponse({"detail": "Too many requests. Wait a minute; your work is saved."}, 429)
            bucket.append(now)
        try:
            response = await call_next(request)
        except Exception:
            # Never send exceptions, protected content or provider output to the browser.
            return JSONResponse({"detail": "The service could not finish this action. Your committed work is preserved."}, 500)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        # The Python course service sets its own cache rule on its files; everything else is never stored.
        if not (proxied and "cache-control" in response.headers):
            response.headers["Cache-Control"] = "no-store"
        # The Python course page carries its script inline. Only that proxied page may run inline script.
        inline = proxied and response.headers.get("content-type", "").startswith("text/html")
        response.headers["Content-Security-Policy"] = CSP.replace("script-src 'self'", "script-src 'self' 'unsafe-inline'") if inline else CSP
        return response

    def issue_session(response, account):
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        store.execute("INSERT INTO account_sessions (token,csrf,expires,account,secret) VALUES (?,?,?,?,?)",
                      (hashlib.sha256(token.encode()).hexdigest(), csrf, time.time()+30*86400, account, session_secret(token, config.accounts()[account])))
        response.set_cookie("tutor_session", token, httponly=True, samesite="strict", secure=bool(config.ORIGIN.startswith("https://")), max_age=30*86400)
        return csrf

    def open_owner():
        """The account used without sign-in when no password is set (loopback use), else None."""
        return None if config.PASSWORD else next((key for key, a in config.accounts().items() if a["space"] == "workspace"), None)

    @app.get("/api/bootstrap")
    def bootstrap(request: Request):
        session = request.state.session
        if session and session["space"] != "workspace" or not session and not open_owner():
            return {"authenticated": False}
        response = JSONResponse({"authenticated": True})
        csrf = session["csrf"] if session else issue_session(response, open_owner())
        profile = json.loads(store.one("SELECT value FROM meta WHERE key='profile'")["value"])
        if not profile.get("onboarded"):
            profile["name"] = session["name"] if session else config.accounts()[open_owner()]["name"]      # until the learner types one
        response.body = dumps({"authenticated": True, "csrf": csrf, "profile": profile,
            "provider": {"configured": ai.configured, "model": ai.model},
            "courses": course_list(), "jobs": jobs(), "policy_version": "1.2"}).encode()
        response.headers["content-length"] = str(len(response.body))
        return response

    @app.post("/api/login")
    async def login(request: Request):
        body = await request.json()
        body_fields(body, ["name", "password"], ["name", "password"])
        if not isinstance(body["name"], str) or not isinstance(body["password"], str) or len(body["name"]) > 80:
            raise HTTPException(422, "Enter your name and password.")
        key = body["name"].strip().lower()
        account = config.accounts().get(key)
        # Wrong guesses are counted per caller and name, so one caller cannot lock an account for everyone. Unknown names share one count.
        slot, now = (client_address(request), key if account else "", "login"), time.monotonic()
        for other in [k for k, b in limits.items() if k[-1] == "login" and (not b or b[-1] < now-60)]:
            del limits[other]
        bucket = limits[slot]
        while bucket and bucket[0] < now-60:
            bucket.popleft()
        if len(bucket) >= 10:
            raise HTTPException(429, "Too many attempts. Wait a minute and try again.")
        expected = account["password"] if account else ""
        # The compare runs for unknown names too, and an account without a password never signs in.
        if not hmac.compare_digest(body["password"].encode(), (expected or secrets.token_urlsafe(16)).encode()) or not expected:
            bucket.append(now)
            raise HTTPException(401, "That name and password were not accepted.")
        response = JSONResponse({"ok": True})
        issue_session(response, key)
        return response

    @app.post("/api/logout")
    def logout(request: Request):
        store.execute("DELETE FROM account_sessions WHERE token=?", (hashlib.sha256(request.cookies.get("tutor_session", "").encode()).hexdigest(),))
        response = JSONResponse({"ok": True})
        response.delete_cookie("tutor_session")
        return response

    @app.get("/api/me")
    def me(request: Request):
        return {"name": request.state.session["name"], "csrf": request.state.session["csrf"]}

    def python_client():
        """One client for the Python course service, or None when that service is not configured here."""
        if not (config.PYTHON_URL or app.state.python_transport):
            return None
        if not app.state.python_client:
            app.state.python_client = httpx.AsyncClient(base_url=config.PYTHON_URL or "http://python", transport=app.state.python_transport, timeout=GATEWAY_WAIT)
        return app.state.python_client

    def gateway_headers(request, names=("host", "origin")):
        sent = {"x-tutor-gateway": config.GATEWAY_KEY or "1", "x-tutor-user": request.state.session["name"]}
        return {**{n: request.headers[n] for n in names if n in request.headers}, **sent}

    def loop_client(course_id):
        """One client for a course under /course/<id>/, or None when its service is not configured here."""
        url, transport = config.loop_url(course_id), app.state.loop_transports.get(course_id)
        if course_id not in config.LOOPS or not (url or transport):
            return None
        if course_id not in app.state.loop_clients:
            app.state.loop_clients[course_id] = httpx.AsyncClient(base_url=url or "http://" + course_id, transport=transport, timeout=GATEWAY_WAIT)
        return app.state.loop_clients[course_id]

    async def python_card(request):
        from .course_python import SPEC
        card = {"id": SPEC.id, "title": SPEC.title, "kind": "python", "href": "", "status": "This course is not running here.", "next": ""}
        return await loop_card(request, card, python_client(), "/python/")

    async def loop_card(request, card, client, href):
        """Fill a course card from the course service's own state."""
        if not client:
            return card
        card["href"] = href
        try:
            reply = await client.get("/state", headers=gateway_headers(request), timeout=15)
            state = reply.json() if reply.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            state = None
        if not isinstance(state, dict):
            return {**card, "status": "This course cannot be reached right now."}
        done, total = state.get("entrance_done", 0), state.get("entrance", 0)
        card["status"] = f"First check: {done} of {total} done" if done < total else f"{state.get('turn', 0)} answers saved"
        card["next"] = str(state.get("title") or "")
        return card

    @app.get("/api/home")
    async def home(request: Request):
        session = request.state.session
        if session["space"] == "python":
            cards = [await python_card(request)]
        else:
            active = {r["course_id"] for r in store.rows("SELECT DISTINCT course_id FROM chat_sessions WHERE status='active'")}
            words = {"ready": "Ready", "preparing": "Preparing materials", "needs_preparation": "Needs materials"}
            # 'cs' is the seeded sample subject the workspace does not list either.
            cards = [{"id": c["id"], "title": c["title"], "kind": "workspace", "href": "/workspace?course=" + quote(c["id"], safe=""),
                      "status": words.get(c["status"], c["status"] or "Ready"), "next": "Continue your session" if c["id"] in active else "Start a session"}
                     for c in store.rows("SELECT id,title,status FROM courses ORDER BY created") if c["id"] != "cs"]
            # A lesson-loop course that runs here comes first. The older pages of the same subject are then named for what they are.
            loops = [await loop_card(request, {"id": cid, "title": config.LOOPS[cid]["title"], "kind": "course", "href": "", "status": "", "next": ""},
                                     loop_client(cid), "/course/" + cid + "/") for cid in session["courses"] if cid in config.LOOPS and loop_client(cid)]
            if loops:
                cards = loops + [{**c, "title": c["title"] + " · chat workspace"} for c in cards]
        return {"user": {"name": session["name"]}, "csrf": session["csrf"], "courses": cards}

    @app.get("/python")
    def python_root():
        return RedirectResponse("/python/", 308)

    @app.api_route("/python/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "DELETE"])
    async def python_gateway(path: str, request: Request):
        """Forward to the Python course service. The guard has already required a python-space session and a same-origin request."""
        return await forward(python_client(), path, request)

    @app.get("/course/{course_id}")
    def loop_root(course_id: str):
        if course_id not in config.LOOPS:
            raise HTTPException(404, "Not found.")
        return RedirectResponse("/course/" + course_id + "/", 308)

    @app.api_route("/course/{course_id}/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "DELETE"])
    async def loop_gateway(course_id: str, path: str, request: Request):
        """Forward to a lesson-loop course service. The guard has already required a session whose account has this course."""
        if course_id not in config.LOOPS:
            raise HTTPException(404, "Not found.")
        return await forward(loop_client(course_id), path, request)

    async def forward(client, path, request):
        if not client:
            raise HTTPException(503, "This course is not running here.")
        url = quote("/" + path) + ("?" + request.url.query if request.url.query else "")
        headers = gateway_headers(request, ("host", "origin", "content-type", "accept", "if-none-match", "if-modified-since"))
        try:
            reply = await client.request(request.method, url, content=await request.body(), headers=headers)
        except httpx.HTTPError:
            raise HTTPException(502, "This course cannot be reached right now. Your saved work is kept.") from None
        kept = {n: reply.headers[n] for n in ("content-type", "cache-control", "etag", "last-modified", "content-disposition", "location") if n in reply.headers}
        return Response(reply.content, reply.status_code, headers=kept)

    @app.post("/api/onboard")
    async def onboard(request: Request):
        body = await request.json()
        body_fields(body, ["name"], ["name"])
        if not isinstance(body["name"], str) or not 1 <= len(body["name"].strip()) <= 80:
            raise HTTPException(422, "Enter your first name.")
        store.execute("UPDATE meta SET value=? WHERE key='profile'", (dumps({"name": body["name"].strip(), "onboarded": True}),))
        return {"ok": True}

    def course_list():
        rows = store.rows("SELECT * FROM courses ORDER BY created")
        for course in rows:
            course["skills_count"] = store.one("SELECT COUNT(*) n FROM skills WHERE course_id=?", (course["id"],))["n"]
            course["attempts_count"] = store.one("SELECT COUNT(*) n FROM attempts at JOIN assignments a ON a.id=at.assignment_id WHERE a.course_id=?", (course["id"],))["n"]
            active = store.one("SELECT id,phase FROM assignments WHERE course_id=? AND closed=0 ORDER BY created DESC LIMIT 1", (course["id"],))
            course["active"] = active
        return rows

    @app.get("/api/courses")
    def get_courses():
        return course_list()

    @app.post("/api/courses")
    async def add_course(request: Request, background: BackgroundTasks):
        body = await request.json()
        body_fields(body, ["title", "goal", "scope", "deadline", "minutes","defer_prepare"], ["title", "goal"])
        if type(body.get('defer_prepare',False)) is not bool:raise HTTPException(422,"Invalid preparation preference.")
        for key in ["title", "goal", "scope", "deadline"]:
            if key in body and (not isinstance(body[key], str) or len(body[key]) > (200 if key == "title" else 6000)):
                raise HTTPException(422, "The learning goal is too long or invalid.")
        if not body["title"].strip() or not body["goal"].strip():
            raise HTTPException(422, "Give this subject a name and a learning goal.")
        minutes = body.get("minutes", 30)
        if type(minutes) is not int or not 5 <= minutes <= 240:
            raise HTTPException(422, "Choose between 5 and 240 study minutes per day.")
        c_id = uid("subject_")
        with store.transaction() as c:
            if c.execute("SELECT 1 FROM assignments WHERE closed=0 LIMIT 1").fetchone():
                raise HTTPException(409,"Finish or end your current round before preparing a new learning goal. Your work is saved.")
            study.suspend_for_transition(c)
            c.execute("INSERT INTO courses (id,title,goal,scope,deadline,minutes,created,status) VALUES (?,?,?,?,?,?,?,?)",
                (c_id, body["title"].strip(), body["goal"].strip(), body.get("scope", ""), body.get("deadline", ""), minutes, time.time(), "preparing"))
        if body.get('defer_prepare'):return {"id":c_id,"job_id":None}
        job_id = store.job("prepare", c_id)
        background.add_task(prepare_course, c_id, job_id)
        return {"id": c_id, "job_id": job_id}

    @app.get("/api/courses/{course_id}")
    def course_detail(course_id: str):
        course = store.one("SELECT * FROM courses WHERE id=?", (course_id,))
        if not course:
            raise HTTPException(404, "Subject not found.")
        skills = store.rows("SELECT * FROM skills WHERE course_id=? ORDER BY position", (course_id,))
        for skill in skills:
            skill["prerequisites"] = json.loads(skill["prerequisites"])
            skill["evidence"] = store.rows("SELECT kind,outcome,eligible,created,due FROM evidence WHERE course_id=? AND skill_id=?", (course_id, skill["id"]))
            skill["verified_correct"] = sum(e["eligible"] and e["outcome"] == "correct" for e in skill["evidence"])
            skill["pending"] = store.one("SELECT COUNT(*) n FROM attempts at JOIN items i ON i.id=at.item_id WHERE i.skill_id=? AND (at.status!='graded' OR json_extract(at.verdict,'$.verified')=0)", (skill["id"],))["n"]
        history = store.rows("SELECT id,kind,phase,created,ended,closed,slots,settings FROM assignments WHERE course_id=? ORDER BY created DESC LIMIT 20", (course_id,))
        for a in history:
            a["total"] = len(json.loads(a.pop("slots")))
            a["interrupted"] = json.loads(a.pop("settings")).get("interrupted", False)
        documents = store.rows("SELECT id,name,role,status,duplicate_of,created FROM documents WHERE course_id=? ORDER BY created DESC", (course_id,))
        active = next((a for a in history if not a["closed"]), None)
        due = store.one("SELECT COUNT(DISTINCT e.skill_id) n FROM evidence e WHERE e.course_id=? AND e.eligible=1 AND e.outcome='correct' AND e.due<=? AND NOT EXISTS (SELECT 1 FROM evidence newer WHERE newer.skill_id=e.skill_id AND newer.eligible=1 AND newer.outcome='correct' AND newer.created>e.created)", (course_id, time.time()))["n"]
        gaps = store.rows("SELECT * FROM gaps WHERE course_id=?", (course_id,))
        for gap in gaps:
            for key in ["sources", "probes", "return_point"]:
                gap[key] = json.loads(gap[key])
        result = {**course, "skills": skills, "history": history, "documents": documents, "active": active, "due_count": due,
                  "gaps": gaps, "plans": store.rows("SELECT version,reason,body,created FROM plans WHERE course_id=? ORDER BY version DESC", (course_id,)),
                  "messages": store.rows("SELECT role,text FROM messages WHERE course_id=? ORDER BY created DESC LIMIT 30", (course_id,))[::-1],
                  "items_count": store.one("SELECT COUNT(*) n FROM items WHERE course_id=?", (course_id,))["n"]}
        result["recommendation"] = "Resume your saved question" if active else ("Take your short baseline diagnostic" if not history and course_id == "math290" else ("A delayed retrieval check is due" if due else "Build evidence with a fresh practice round"))
        result["next_step"] = learning.next_step(course, skills, history, gaps, due)
        return result

    @app.post("/api/courses/{course_id}/settings")
    async def settings(course_id: str, request: Request):
        body = await request.json()
        body_fields(body, ["deadline", "minutes", "scope", "reason", "goal"])
        old = store.one("SELECT * FROM courses WHERE id=?", (course_id,))
        if not old:
            raise HTTPException(404, "Subject not found.")
        if type(body.get("minutes", old["minutes"])) is not int or not 5 <= body.get("minutes", old["minutes"]) <= 240:
            raise HTTPException(422, "Choose 5–240 minutes per day.")
        if any(not isinstance(body.get(k, ""), str) or len(body.get(k, "")) > 6000 for k in ["deadline", "scope", "reason", "goal"]):
            raise HTTPException(422, "Invalid settings.")
        with store.transaction() as c:
            c.execute("UPDATE courses SET deadline=?,minutes=?,scope=?,goal=?,plan_version=plan_version+1 WHERE id=?",
                (body.get("deadline", old["deadline"]), body.get("minutes", old["minutes"]), body.get("scope", old["scope"]), body.get("goal", old["goal"]), course_id))
            c.execute("INSERT INTO plans VALUES (?,?,?,?,?,?)", (uid(), course_id, old["plan_version"]+1, body.get("reason", "Prospective study settings update"), dumps(body), time.time()))
        return {"message": "Updated for future sessions. Current sessions keep their frozen plan."}

    @app.post("/api/courses/{course_id}/prepare")
    def prepare(course_id: str, background: BackgroundTasks):
        if store.one("SELECT id FROM study_sessions WHERE status NOT IN ('closed','complete','suspended')"):
            raise HTTPException(409,"Finish or end the saved learning session before preparing other material.")
        if store.one("SELECT id FROM assignments WHERE closed=0"):
            raise HTTPException(409, "Finish or end your current round before preparing new material.")
        if not store.one("SELECT id FROM courses WHERE id=?", (course_id,)):
            raise HTTPException(404, "Subject not found.")
        existing = store.one("SELECT id FROM jobs WHERE course_id=? AND kind='prepare' AND status IN ('queued','running')", (course_id,))
        if existing:
            return {"job_id": existing["id"]}
        job_id = store.job("prepare", course_id)
        store.execute("UPDATE courses SET status='preparing' WHERE id=?",(course_id,))
        background.add_task(prepare_course, course_id, job_id, True)
        return {"job_id": job_id}

    @app.post("/api/courses/{course_id}/coach")
    async def coach(course_id: str, request: Request):
        if store.one("SELECT id FROM study_sessions WHERE status NOT IN ('closed','complete','suspended')"):
            raise HTTPException(403,"Use the active Learn, Homework or assessment session for tutoring. Its original work and assistance record are preserved.")
        body = await request.json()
        body_fields(body, ["text"], ["text"])
        if not isinstance(body["text"], str) or not 1 <= len(body["text"].strip()) <= 5000:
            raise HTTPException(422, "Write a message under 5,000 characters.")
        from starlette.concurrency import run_in_threadpool
        try:
            return await run_in_threadpool(learning.coach, course_id, body["text"])
        except AIUnavailable as exc:
            raise HTTPException(503, str(exc)) from None

    @app.post("/api/courses/{course_id}/sessions")
    async def start(course_id: str, request: Request):
        if course_id=='math290' and store.one("SELECT id FROM course_sources WHERE course_id=? AND role IN ('book','practice','assessment')",(course_id,)):
            raise HTTPException(409,'Earlier rounds remain available for review. Start fresh practice from Learn so original coursework stays reserved.')
        if store.one("SELECT id FROM study_sessions WHERE status NOT IN ('closed','complete','suspended')"):
            raise HTTPException(409,"Resume or end the saved learning session before opening an earlier practice format.")
        body = await request.json()
        body_fields(body, ["kind", "mode", "target", "retention", "minutes"], ["kind"])
        if type(body.get("retention", False)) is not bool or type(body.get("minutes", 0)) is not int or not 0 <= body.get("minutes", 0) <= 240:
            raise HTTPException(422, "Invalid session settings.")
        if body.get("target") is not None and not isinstance(body["target"], str):
            raise HTTPException(422, "Invalid target skill.")
        return engine.start(course_id, body["kind"], body.get("mode", "repair"), body.get("target"), body.get("retention", False), body.get("minutes", 0))

    @app.get("/api/courses/{course_id}/sessions/{assignment_id}")
    def session(course_id: str, assignment_id: str, background: BackgroundTasks):
        result = engine.view(assignment_id, course_id)
        if result["closed"]:
            background.add_task(workers.process, assignment_id)
        return result

    @app.post("/v1/assignments/{assignment_id}/events")
    async def event(assignment_id: str, request: Request, background: BackgroundTasks):
        body = await request.json()
        result = engine.event(assignment_id, body)
        if body.get("kind") in ("submit_attempt", "skip", "abandon", "confirm_reading"):
            background.add_task(workers.process, assignment_id)
        return result

    @app.post("/api/courses/{course_id}/sessions/{assignment_id}/retry")
    def retry(course_id: str, assignment_id: str, background: BackgroundTasks):
        engine.assignment(assignment_id, course_id)
        background.add_task(workers.process, assignment_id)
        return {"message": "Retry queued. Frozen original work will be reused."}

    @app.get("/api/attempts/{attempt_id}/pages/{page}")
    def ink_page(attempt_id: str, page: int):
        attempt = store.one("SELECT * FROM attempts WHERE id=?", (attempt_id,))
        if not attempt:
            raise HTTPException(404, "Original work not found.")
        engine.assignment(attempt["assignment_id"])
        images = render_pages(json.loads(attempt["ink"]))
        if not 0 <= page < len(images):
            raise HTTPException(404, "Page not found.")
        return Response(images[page], media_type="image/png")

    @app.post("/assessment-imports")
    async def import_batch(background: BackgroundTasks, course_id: str = Form(...), role: str = Form("unknown"), files: list[UploadFile] = File(...)):
        if not store.one("SELECT id FROM courses WHERE id=?", (course_id,)):
            raise HTTPException(404, "Subject not found.")
        if role not in ("unknown", "student_work", "blank", "key", "notes") or not 1 <= len(files) <= 15:
            raise HTTPException(422, "Choose a source type and up to 15 files.")
        results = []
        total = 0
        for file in files:
            name = Path(file.filename or "unnamed").name[:200]
            raw = await file.read(15_000_001)
            total += len(raw)
            if len(raw) > 15_000_000 or total > 30_000_000 or not name.lower().endswith((".pdf", ".png", ".jpg", ".jpeg", ".webp", ".txt", ".md")) or not raw:
                results.append({"name": name, "status": "failed", "message": "Use PDF, photo, or text; maximum 15 MB per file and 30 MB per batch."})
                continue
            hashed = digest(raw)
            old = store.one("SELECT id FROM documents WHERE hash=? AND duplicate_of=''", (hashed,))
            document_id = uid("doc_")
            duplicate = old["id"] if old else ""
            if old:
                already_counted=store.one('SELECT 1 FROM documents WHERE course_id=? AND hash=?',(course_id,hashed))
                reservation=None if already_counted else context_uploads.create(course_id,{'name':name,'size':len(raw),'role':'notes'})
                try:
                    store.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (document_id, course_id, name, hashed, duplicate, role, "duplicate", "[]", "{}", time.time()))
                finally:
                    if reservation:context_uploads.release_reservation(course_id,reservation['id'])
                results.append({"id": document_id, "name": name, "status": "duplicate", "duplicate_of": duplicate})
                continue
            reservation=context_uploads.create(course_id,{'name':name,'size':len(raw),'role':'notes'})
            try:
                store.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (document_id, course_id, name, hashed, duplicate, role, "queued", "[]", "{}", time.time()))
                (store.root / "files" / document_id).write_bytes(raw)
            finally:context_uploads.release_reservation(course_id,reservation['id'])
            job_id = store.job("import", course_id, document_id)
            background.add_task(learning.import_document, document_id, job_id)
            results.append({"id": document_id, "name": name, "status": "queued", "job_id": job_id})
        return {"files": results}

    @app.get("/api/courses/{course_id}/documents/{document_id}")
    def document(course_id: str, document_id: str):
        doc = store.one("SELECT * FROM documents WHERE id=? AND course_id=?", (document_id, course_id))
        if not doc:
            raise HTTPException(404, "Source not found in this subject.")
        # Duplicates across subjects reveal no other course's content through this route.
        return {"id": doc["id"], "name": doc["name"], "role": doc["role"], "status": doc["status"], "duplicate_of": doc["duplicate_of"],
                "pages": [{**{k: v for k, v in p.items() if k != "preview"}, "has_preview": bool(p.get("preview"))} for p in json.loads(doc["pages"])], "analysis": json.loads(doc["analysis"])}

    @app.get("/api/courses/{course_id}/documents/{document_id}/pages/{page}")
    def doc_page(course_id: str, document_id: str, page: int):
        doc = store.one("SELECT pages FROM documents WHERE id=? AND course_id=?", (document_id, course_id))
        pages = json.loads(doc["pages"]) if doc else []
        if not 0 <= page < len(pages) or not pages[page].get("preview"):
            raise HTTPException(404, "Page preview is unavailable.")
        return FileResponse(store.root / "files" / pages[page]["preview"], media_type="image/png")

    @app.post("/api/courses/{course_id}/documents/{document_id}/reading")
    async def correct_doc(course_id: str, document_id: str, request: Request):
        body = await request.json()
        body_fields(body, ["region_id", "reading"], ["region_id", "reading"])
        if not isinstance(body["reading"], str) or len(body["reading"]) > 30000:
            raise HTTPException(422, "Invalid literal reading.")
        doc = store.one("SELECT analysis FROM documents WHERE id=? AND course_id=?", (document_id, course_id))
        if not doc:
            raise HTTPException(404, "Source not found.")
        analysis = json.loads(doc["analysis"])
        region = next((r for r in analysis.get("items", []) if r["id"] == body["region_id"]), None)
        if region is None:
            raise HTTPException(404, "Source region not found.")
        region["confirmed_reading"] = body["reading"]
        region["confirmed_at"] = time.time()
        store.execute("UPDATE documents SET analysis=? WHERE id=?", (dumps(analysis), document_id))
        return {"message": "Reading confirmed; the original is unchanged. A fresh probe is still needed."}

    @app.post("/api/courses/{course_id}/documents/{document_id}/retry")
    def retry_doc(course_id: str, document_id: str, background: BackgroundTasks):
        if not store.one("SELECT id FROM documents WHERE id=? AND course_id=? AND duplicate_of=''", (document_id, course_id)):
            raise HTTPException(404, "Original source not found.")
        job_id = store.job("import", course_id, document_id)
        background.add_task(learning.import_document, document_id, job_id)
        return {"job_id": job_id}

    @app.get("/api/jobs")
    def jobs():
        return [{**j, "result": json.loads(j["result"])} for j in store.rows("SELECT * FROM jobs ORDER BY created DESC LIMIT 30")]

    @app.post("/api/provider/test")
    def test_provider():
        result = ai.complete("connection_test", "Return JSON {connected:true}. No other fields.", {"task": "connection check"}, max_tokens=100)
        return {"connected": result.get("connected") is True, "model": ai.model}

    @app.get("/api/courses/{course_id}/export")
    def export(course_id: str):
        course = course_detail(course_id)
        attempts = store.rows("SELECT at.id,at.text,at.confirmed,at.assisted,at.created,a.kind,a.closed FROM attempts at JOIN assignments a ON a.id=at.assignment_id WHERE a.course_id=?", (course_id,))
        payload = {"course": {k: course[k] for k in ("title", "goal", "scope", "deadline", "minutes")}, "skills": course["skills"], "gaps": course["gaps"], "attempts": attempts,
                   "note": "Learner work and evidence only. Protected prompts, keys, rubrics and model reasoning are excluded."}
        return Response(dumps(payload), media_type="application/json", headers={"Content-Disposition": 'attachment; filename="study-progress.json"'})

    @app.get("/api/courses/{course_id}/learning-path")
    def learning_path(course_id: str):
        return study.path(course_id)

    # Read-only views of the shared learner model. Each answers {sealed: true}, with no detail, during independent work.
    @app.get('/api/courses/{course_id}/learner-model')
    def learner_model_view(course_id: str):
        return conversation.learner_model_view(course_id)

    @app.get('/api/courses/{course_id}/explain')
    def explain_course(course_id: str):
        return conversation.explanation(course_id)

    @app.get('/api/courses/{course_id}/knowledge-graph')
    def knowledge_graph(course_id: str):
        return conversation.knowledge_graph(course_id)

    @app.get('/api/courses/{course_id}/chat-session')
    def latest_conversation(course_id: str):
        return conversation.latest(course_id)

    @app.post('/api/courses/{course_id}/chat-session')
    def start_conversation(course_id: str, body: dict):
        body_fields(body,['goal','minutes','mode','scope','event_id','resume_study_id','resume_chat_id','exam_minutes'],['goal','minutes','event_id'])
        return {'session':conversation.start(course_id,body)}

    @app.post('/api/courses/{course_id}/chat-session/initialize')
    def initialize_conversation(course_id: str, body: dict):
        return {'session':conversation.initialize(course_id,body)}

    @app.post('/api/courses/{course_id}/chat-session/diagnostic')
    def conversation_diagnostic(course_id: str, body: dict):
        body_fields(body,['event_id'],['event_id'])
        return {'session':conversation.start_diagnostic(course_id,body)}

    @app.post('/api/courses/{course_id}/chat-session/{session_id}/daily-goal')
    def conversation_daily_goal(course_id: str, session_id: str, body: dict):
        return {'session':conversation.daily_goal(course_id,session_id,body)}

    @app.get('/api/courses/{course_id}/chat-session/{session_id}')
    def conversation_view(course_id: str,session_id: str):
        return {'session':conversation.view(session_id,course_id)}

    @app.get('/api/courses/{course_id}/chat-session/{session_id}/history')
    def conversation_history(course_id:str,session_id:str,before:str|None=None,limit:int=20):
        return conversation.history(course_id,session_id,before,limit)

    @app.post('/api/courses/{course_id}/chat-session/{session_id}/messages')
    def conversation_message(course_id: str,session_id: str,body: dict):
        body_fields(body,['message','event_id','photos','ink'],['event_id'])
        return {'session':conversation.send(course_id,session_id,body)}

    @app.post('/api/courses/{course_id}/chat-session/{session_id}/confirm-reading')
    def conversation_confirm(course_id: str,session_id: str,body: dict):
        body_fields(body,['message_id','text','event_id'],['message_id','text','event_id'])
        return {'session':conversation.confirm_reading(course_id,session_id,body)}

    @app.post('/api/courses/{course_id}/chat-session/{session_id}/retry')
    def conversation_retry(course_id: str,session_id: str,body: dict):
        body_fields(body,['event_id'],['event_id'])
        return {'session':conversation.retry(course_id,session_id,body)}

    @app.post('/api/courses/{course_id}/chat-session/{session_id}/timer')
    def conversation_timer(course_id: str,session_id: str,body: dict):
        body_fields(body,['action','event_id','minutes'],['action','event_id'])
        return {'session':conversation.timer_action(course_id,session_id,body)}

    @app.post('/api/courses/{course_id}/chat-session/{session_id}/mode')
    def conversation_mode(course_id: str,session_id: str,body: dict):
        body_fields(body,['mode','hint_level','event_id'],['event_id'])
        return {'session':conversation.change_mode(course_id,session_id,body)}

    @app.post('/api/courses/{course_id}/chat-session/{session_id}/end')
    def conversation_end(course_id: str,session_id: str,body: dict):
        body_fields(body,['event_id'],['event_id'])
        return {'session':conversation.end(course_id,session_id,body)}

    @app.post('/api/courses/{course_id}/chat-session/{session_id}/photo-transfers')
    def conversation_photo_start(course_id: str,session_id: str,body: dict):
        body_fields(body,['context_id'],['context_id'])
        row=conversation.row(session_id,course_id)
        context=body.get('context_id')
        if row['status']!='active' or row['state'].get('pending') or not isinstance(context,str) or context!=row['state'].get('context_id'):
            raise HTTPException(409,'Open the current conversation before starting a phone transfer.')
        try:return phone_photos.start(course_id,session_id,context)
        except (RuntimeError,OSError) as exc:
            raise HTTPException(503,str(exc) if isinstance(exc,RuntimeError) else 'Could not open a local phone transfer.') from None

    @app.get('/api/courses/{course_id}/chat-session/{session_id}/photo-transfers/{transfer_id}')
    def conversation_photo_status(course_id: str,session_id: str,transfer_id: str):
        conversation.row(session_id,course_id)
        transfer=phone_photos.get(transfer_id,course_id,session_id)
        if not transfer:raise HTTPException(404,'Phone transfer not found.')
        return transfer.view()

    @app.post('/api/courses/{course_id}/chat-session/{session_id}/photo-transfers/{transfer_id}/close')
    def conversation_photo_close(course_id: str,session_id: str,transfer_id: str,body: dict):
        body_fields(body,[])
        conversation.row(session_id,course_id)
        transfer=phone_photos.get(transfer_id,course_id,session_id)
        if not transfer:raise HTTPException(404,'Phone transfer not found.')
        transfer.close()
        return {'ok':True}

    @app.post("/api/courses/{course_id}/learn")
    async def start_study(course_id: str,request: Request,background: BackgroundTasks):
        body=await request.json()
        body_fields(body,["topic_id","mode","minutes","count","homework","exercise_kind","goal_id","familiarity","mixed_review","resume_session_id"])
        result=study.start(course_id,body.get("topic_id"),body.get("mode","LEARN"),body.get("minutes",45),body.get("count",4),body.get("homework",""),body.get("exercise_kind"),body.get('goal_id'),body.get('familiarity','new'),body.get('mixed_review',False),body.get('resume_session_id'))
        if not result["resumed"]:background.add_task(study.prepare,result["id"])
        return result

    @app.get("/api/courses/{course_id}/study/{session_id}")
    def study_view(course_id: str,session_id: str,background: BackgroundTasks):
        result=study.view(session_id,course_id)
        if result["mode"]=="EXAM" and result["status"]=="closed":background.add_task(study.run,("grade_exam",session_id))
        return result

    @app.post("/api/courses/{course_id}/study/{session_id}/events")
    async def study_event(course_id: str,session_id: str,request: Request,background: BackgroundTasks):
        study.session(session_id,course_id)
        result,job=study.event(session_id,await request.json())
        if job:background.add_task(study.run,job)
        return result

    @app.post('/api/courses/{course_id}/study/{session_id}/photo-transfers')
    async def start_phone_photo(course_id: str, session_id: str, request: Request):
        body=await request.json()
        body_fields(body,['question_id'],['question_id'])
        if not isinstance(body['question_id'],str) or len(body['question_id'])>200:
            raise HTTPException(422,'The current question is invalid.')
        session=study.session(session_id,course_id)
        question=study.current(session)
        if session['status']!='active' or session['state'].get('paused') or not question or question['id']!=body['question_id']:
            raise HTTPException(409,'Open the current question before starting a phone transfer.')
        try:return phone_photos.start(course_id,session_id,question['id'])
        except (RuntimeError,OSError) as exc:
            raise HTTPException(503,str(exc) if isinstance(exc,RuntimeError) else 'Could not open a local phone transfer. Check the network connection.') from None

    @app.get('/api/courses/{course_id}/study/{session_id}/photo-transfers/{transfer_id}')
    def phone_photo_status(course_id: str, session_id: str, transfer_id: str):
        study.session(session_id,course_id)
        transfer=phone_photos.get(transfer_id,course_id,session_id)
        if not transfer:raise HTTPException(404,'Phone transfer not found.')
        return transfer.view()

    @app.post('/api/courses/{course_id}/study/{session_id}/photo-transfers/{transfer_id}/close')
    def close_phone_photo(course_id: str, session_id: str, transfer_id: str):
        study.session(session_id,course_id)
        transfer=phone_photos.get(transfer_id,course_id,session_id)
        if not transfer:raise HTTPException(404,'Phone transfer not found.')
        transfer.close()
        return {'ok':True}

    @app.get("/api/courses/{course_id}/ledger")
    def ledger(course_id: str):
        sealed=store.one("SELECT id FROM study_sessions WHERE (mode IN ('PROVE','QUIZ','EXAM') OR json_extract(state,'$.loop.independent')=1) AND status NOT IN ('closed','complete','suspended')")
        if sealed:raise HTTPException(403,'Learning record opens after the independent attempt.')
        return study.ledger(course_id)

    @app.get("/api/courses/{course_id}/study/{session_id}/checkpoint")
    def checkpoint(course_id: str,session_id: str):
        a=study.session(session_id,course_id)
        row=store.one("SELECT body,created FROM study_checkpoints WHERE session_id=?",(session_id,))
        if not row:return {"saved":False}
        body=json.loads(row["body"])
        if study.independent(a) and a["status"] not in ("closed","complete"):
            body={k:v for k,v in body.items() if k in ("session_id","course_id","mode","question_index","paused","revision")}
        return {"saved":True,"checkpoint":body,"saved_at":row["created"]}

    @app.get("/api/courses/{course_id}/sources")
    def course_sources(course_id: str):
        return sources.list(course_id)

    @app.get("/api/courses/{course_id}/sources/{source_id}/pages/{page}")
    def source_page(course_id: str,source_id: str,page: int):
        sealed=store.one("SELECT id FROM study_sessions WHERE (mode IN ('PROVE','QUIZ','EXAM') OR json_extract(state,'$.loop.independent')=1) AND status NOT IN ('closed','complete','suspended')")
        if sealed:raise HTTPException(403,"Source reading resumes after the independent attempt.")
        content=sources.page_image(course_id,source_id,page)
        for t in store.rows("SELECT id,settings FROM concepts WHERE course_id=?",(course_id,)):
            if page in json.loads(t["settings"]).get("source_pages",[]):
                with store.transaction() as c:study.touch(c,t["id"])
        from .goals290 import goals
        for g in goals(store,course_id):
            if page in g['source_pages']:
                with store.transaction() as c:study.goal_loop.practice(c,g['id'])
        return Response(content,media_type="image/png")

    @app.post("/api/courses/{course_id}/sources")
    async def upload_source(course_id: str,background: BackgroundTasks,role: str=Form("book"),file: UploadFile=File(...)):
        if not store.one("SELECT id FROM courses WHERE id=?",(course_id,)):raise HTTPException(404,"Subject not found.")
        raw=await file.read(30_000_001)
        if len(raw)>30_000_000 or not raw.startswith(b"%PDF"):raise HTTPException(422,"Use a PDF up to 30 MB.")
        if role not in {"book","practice","assessment","notes","learner_work","key"}:raise HTTPException(422,"Choose a source type.")
        temp=store.root/"files"/(uid("source_upload_")+".pdf");created=False
        reservation=context_uploads.create(course_id,{'name':Path(file.filename or 'source.pdf').name,'size':len(raw),'role':'notes'})
        try:
            with temp.open('xb') as staged:
                created=True;staged.write(raw)
            source_id=sources.index_file(temp,course_id,role,Path(file.filename or "source.pdf").name)
        except (ValueError,RuntimeError) as exc:raise HTTPException(422,"This PDF could not be opened. Use an unlocked, readable PDF.") from None
        finally:
            if created:temp.unlink(missing_ok=True)
            context_uploads.release_reservation(course_id,reservation['id'])
        source_digests.enqueue(source_id)       # mapped in the background, like a chat upload; the course map reads these maps
        return {"id":source_id,"message":"Source indexed. Citations use the actual PDF page labels."}

    @app.get("/api/courses/{course_id}/responses/{attempt_id}/pages/{page}")
    def response_page(course_id: str,attempt_id: str,page: int):
        r=store.one("SELECT * FROM study_attempts WHERE id=?",(attempt_id,))
        if not r:raise HTTPException(404,"Original work not found.")
        study.session(r["session_id"],course_id)
        images=study.images(r)
        if not 0<=page<len(images):raise HTTPException(404,"Page not found.")
        return Response(images[page],media_type="image/png")

    @app.get("/health")
    def health():
        return {"status": "ok", "app": "tutor-maximus"}

    app.mount("/assets", StaticFiles(directory=config.ROOT / "web"), name="assets")

    @app.get("/")
    def index(request: Request):
        """The sign-in page for a visitor, the course list for a signed-in account."""
        session, issued = request.state.session, None
        if not session:
            issued = open_owner()
            if not issued:
                return FileResponse(config.ROOT / "web" / "signin.html")
        # Links saved before the workspace moved to /workspace.
        old = (issued or session["space"] == "workspace") and (set(request.query_params) & {"classic", "legacy"})
        response = RedirectResponse("/workspace?" + request.url.query, 303) if old else FileResponse(config.ROOT / "web" / "home.html")
        if issued:
            issue_session(response, issued)
        return response

    @app.get("/workspace")
    def workspace():
        # The page holds no data and is the same for everyone, so the service worker can keep it. Its script goes to "/" when not signed in.
        return FileResponse(config.ROOT / "web" / "index.html")

    @app.get("/sw.js")
    def service_worker():
        return FileResponse(config.ROOT / "web" / "sw.js", media_type="application/javascript", headers={"Service-Worker-Allowed": "/"})

    return app

import io
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from PIL import Image

from tutor import config
from tutor.phone_photo import PhonePhotos
from tutor.server import create_app


def test_hosted_phone_handoff(tmp_path, monkeypatch):
    origin = "https://tutor.example.test"
    monkeypatch.setattr(config, "ORIGIN", origin)
    monkeypatch.setattr(config, "PASSWORD", "sample-password")
    app = create_app(tmp_path)
    with TestClient(app, base_url=origin) as desktop, TestClient(app, base_url=origin) as phone:
        assert desktop.post("/api/login", json={"name":"maxwell","password":"sample-password"}).status_code == 200
        headers = {"X-CSRF-Token":desktop.get("/api/bootstrap").json()["csrf"]}
        session = desktop.post("/api/courses/math290/chat-session/initialize", headers=headers, json={"event_id":"phone-setup"}).json()["session"]
        path = f"/api/courses/math290/chat-session/{session['id']}/photo-transfers"
        req = {"context_id":session["checkpoint"]["context_id"]}
        assert desktop.post(path, json=req).status_code == 403
        ticket = desktop.post(path, headers=headers, json=req).json()
        parts = urlsplit(ticket["url"])
        assert parts.scheme == "https" and parts.hostname == "tutor.example.test"
        page = phone.get(parts.path)
        assert page.status_code == 200 and parts.fragment not in page.text and "/phone/client.js" in page.text
        assert phone.get("/phone/client.js").status_code == 200
        status_path = path + "/" + ticket["transfer_id"]
        assert phone.get(status_path).status_code == 401
        buffer = io.BytesIO()
        Image.new("RGB",(2,2)).save(buffer,format="PNG")
        png=buffer.getvalue()
        upload_headers={"Content-Type":"image/png","X-Upload-Id":"first-photo"}
        upload=parts.path+"upload"
        assert phone.post(upload,content=png,headers=upload_headers).status_code==403
        upload_headers["X-Upload-Token"]=parts.fragment
        for _ in range(2):
            assert phone.post(upload,content=png,headers=upload_headers).json()=={"ok":True}
        assert len(desktop.get(status_path).json()["photos"])==1
        assert desktop.post(status_path+"/close",headers=headers,json={}).status_code==200
        assert phone.post(upload,content=png,headers=upload_headers).status_code==404


def test_lan_phone_page_still_uses_separate_listener():
    import urllib.request
    manager=PhonePhotos(lambda:"127.0.0.1")
    try:
        ticket=manager.start("course","session","question")
        assert ticket["url"].startswith("http://127.0.0.1:")
        with urllib.request.urlopen(ticket["url"].split("#")[0],timeout=3) as response:
            assert b"fetch('upload'" in response.read()
    finally:
        manager.close_all()

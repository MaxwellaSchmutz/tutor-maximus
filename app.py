"""Run `python app.py`, then open http://127.0.0.1:8765."""
import os

from tutor import config

if __name__ == "__main__":
    import uvicorn
    host = os.environ.get("TUTOR_HOST", "127.0.0.1")
    if host not in ("localhost", "127.0.0.1") and not config.PASSWORD:
        raise SystemExit("Set TUTOR_PASSWORD before binding the server beyond loopback.")
    uvicorn.run("tutor.server:create_app", factory=True, host=host,
                port=int(os.environ.get("TUTOR_PORT", "8765")), access_log=False)

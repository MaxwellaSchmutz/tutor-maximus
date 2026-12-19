import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env():
    path = Path(os.environ.get("TUTOR_ENV_FILE", ROOT / ".env"))
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                name, value = line.split("=", 1)
                os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


load_env()
DATA = Path(os.environ.get("TUTOR_DATA_DIR", ROOT / "data")).resolve()
# Folder holding the owner's supplied Math 290 history. A demo points it at an empty folder so nothing private is imported.
EXAMPLE = Path(os.environ.get("TUTOR_EXAMPLE_DIR") or ROOT / "example").resolve()
# A blank value in an env file means "use the default", never an empty model name.
MODEL = os.environ.get("DEEPSEEK_MODEL") or "deepseek-v4-pro"
COORDINATOR_MODEL = os.environ.get("DEEPSEEK_COORDINATOR_MODEL") or MODEL
FLASH_MODEL = os.environ.get("DEEPSEEK_FLASH_MODEL") or MODEL      # auxiliary role, not a model name
VISION_MODEL = os.environ.get("DEEPSEEK_VISION_MODEL") or MODEL    # escape hatch if pro rejects images
KEY = os.environ.get("DEEPSEEK_API_KEY", "")
PASSWORD = os.environ.get("TUTOR_PASSWORD", "")
ORIGIN = os.environ.get("TUTOR_PUBLIC_ORIGIN", "").rstrip("/")
# Sign-in accounts. The owner opens the workspace; the learner opens the Python course service.
OWNER_NAME = os.environ.get("TUTOR_OWNER_NAME") or "maxwell"
LEARNER_NAME = os.environ.get("TUTOR_LEARNER_NAME") or "asia"
# Unset: the learner name is the password on a loopback service without TUTOR_PASSWORD, and the learner cannot sign in on a protected one.
LEARNER_PASSWORD = os.environ.get("TUTOR_LEARNER_PASSWORD", "")
# Optional override: a JSON list of {"name","password","space"}; space is "workspace" or "python".
# A row may add "courses": the lesson-loop courses the account opens and is shown. Without it the space decides.
ACCOUNTS = os.environ.get("TUTOR_ACCOUNTS", "")
# Base URL of the Python course service; /python/* is forwarded there. Empty: that course is not running here.
PYTHON_URL = os.environ.get("PYTHON_TUTOR_URL", "").rstrip("/")
# Optional secret both services share. When the Python service has it, it answers only requests that carry it.
GATEWAY_KEY = os.environ.get("TUTOR_GATEWAY_KEY", "")
# Base URL of the Math 290 lesson-loop service; /course/proofs290/* is forwarded there. Empty: not running here.
MATH_LOOP_URL = os.environ.get("MATH_LOOP_URL", "").rstrip("/")
SPACES = ("workspace", "python")
# Lesson-loop courses served under /course/<id>/. The Python course keeps its own address, /python/.
LOOPS = {"proofs290": {"title": "Math 290"}}
SPACE_COURSES = {"python": ("python",), "workspace": ("proofs290",)}


def courses_of(account):
    """The lesson-loop courses an account opens: its own list, else what its space gives."""
    return tuple(account["courses"]) if "courses" in account else SPACE_COURSES[account["space"]]


def loop_url(course_id):
    return MATH_LOOP_URL if course_id == "proofs290" else ""


def accounts():
    """Name (trimmed, lower case) -> {name, password, space}. Read on each call, so tests can patch the values above.

    A row of TUTOR_ACCOUNTS that lists its own courses keeps them under "courses"; courses_of() gives the list for any account.
    """
    import json
    if ACCOUNTS:
        rows = json.loads(ACCOUNTS)
    else:
        rows = [{"name": LEARNER_NAME, "password": LEARNER_PASSWORD or ("" if PASSWORD else LEARNER_NAME), "space": "python"},
                {"name": OWNER_NAME, "password": PASSWORD, "space": "workspace"}]   # last wins: the owner keeps a shared name
    out = {}
    for row in rows:
        name = str(row.get("name", "")).strip()
        if name and row.get("space") in SPACES:
            out[name.lower()] = {"name": name, "password": str(row.get("password") or ""), "space": row["space"]}
            if isinstance(row.get("courses"), list):
                out[name.lower()]["courses"] = tuple(c for c in row["courses"] if c == "python" or c in LOOPS)
    return out

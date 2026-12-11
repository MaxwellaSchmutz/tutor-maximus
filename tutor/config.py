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
FLASH_MODEL = os.environ.get("DEEPSEEK_FLASH_MODEL") or MODEL      # auxiliary role; now pro by default
VISION_MODEL = os.environ.get("DEEPSEEK_VISION_MODEL") or MODEL    # escape hatch if pro rejects images
KEY = os.environ.get("DEEPSEEK_API_KEY", "")
PASSWORD = os.environ.get("TUTOR_PASSWORD", "")
ORIGIN = os.environ.get("TUTOR_PUBLIC_ORIGIN", "").rstrip("/")

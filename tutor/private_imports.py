"""Local import profiles contain reviewed mappings derived from private coursework."""
import json
from .config import DATA


def read_profile(name):
    path = DATA / "private_imports" / (name + ".json")
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf8"))

"""Recover reviewed turn boundaries for an optional locally provisioned import."""
from .import_format import normalize_imported
from .private_imports import read_profile

profile = read_profile("older")
BOUNDARIES = tuple(profile.get("boundaries", ()))
STATED_GOAL = profile.get("goal", "")
STATED_SCOPE = profile.get("scope", "")


def reviewed_dialogue(raw):
    text=raw.replace('\r\n','\n')
    if not BOUNDARIES or not text.startswith(BOUNDARIES[0]) or any(text.count(a)!=1 for a in BOUNDARIES):
        return []
    positions=[text.index(a) for a in BOUNDARIES]
    if positions!=sorted(positions):
        return []
    positions.append(len(text))
    return [{'role':'user' if i%2==0 else 'assistant',
             'content':normalize_imported(text[positions[i]:positions[i+1]].strip()),
             'source_turn':i+1} for i in range(len(BOUNDARIES))]

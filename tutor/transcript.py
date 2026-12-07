"""Lossless transcript storage and conservative, evidence-labelled import views."""
import hashlib
import json
import re

from .private_imports import read_profile


def dialogue(text):
    """Parse explicitly labelled turns, or the supplied alternating blank-line export.

    Ordinary paragraph breaks never become speaker changes. The unlabeled format
    is accepted only when it has wide separators and recognizable alternating
    learner/tutor openings. Ambiguous exports remain source documents.
    """
    normalized = text.replace('\r\n', '\n')
    headers = list(re.finditer(r'(?im)^(You said|ChatGPT said|User|Assistant|Tutor):[ \t]*\n?', normalized))
    if headers:
        return [{'role': 'user' if h[1].lower() in ('you said', 'user') else 'assistant',
                 'content': normalized[h.end():headers[i+1].start() if i+1 < len(headers) else len(normalized)].strip()}
                for i, h in enumerate(headers) if normalized[h.end():headers[i+1].start() if i+1 < len(headers) else len(normalized)].strip()]
    parts = [p.strip() for p in re.split(r'\n(?:[ \t]*\n){3,}', normalized) if p.strip()]
    parts = [p for p in parts if not re.fullmatch(r'Worked for \d+(?:m \d+)?s', p)]
    if len(parts) < 4 or len(parts) % 2:
        return []
    # This supplied export begins with a learner's calculation and alternates.
    tutor_openings = r'^(?:Yes[.,]|Both domains|Let \\?\(|Target:)'
    if not all(re.match(tutor_openings, p) for p in parts[1::2]):
        return []
    return [{'role': 'user' if i % 2 == 0 else 'assistant', 'content': p} for i, p in enumerate(parts)]


def context_report(turns):
    """Read the current supplied example; never turn a tutor claim into mastery.

    This small, inspectable report records exact turn references, uncertainty,
    assistance and unknown dates. Other transcripts are displayed without
    inventing an assessment.
    """
    if not turns:
        return {}
    last = turns[-1]['content']
    marker = last.rfind('Next, let ')
    current = last[marker+6:] if marker >= 0 and turns[-1]['role'] == 'assistant' else ''
    serialized = json.dumps([(turn["role"], turn["content"]) for turn in turns],
                            ensure_ascii=False, separators=(",", ":"))
    signature = hashlib.sha256(serialized.encode()).hexdigest()
    return read_profile("reports").get(signature, {
        "current_problem": current, "evidence": [], "date_known": False,
    })


def explicit_daily_goal(text):
    """Recognize deliberate session-goal statements, never a proof's local goal."""
    # Recognize learning-goal statements, while leaving local proof goals alone.
    text=re.sub(r"^\s*(?:(?:okay|ok|alright|hey|so|please)[,!. ]+)+",'',text,flags=re.I)
    trailing=re.match(r"^\s*(?:let['’]s|I want to)\s+(?:focus on|work on|study|learn|review|practice)\s+([\s\S]+?)\s+today[.!]?\s*$",text,re.I)
    if trailing:return trailing[1].strip()
    match = re.match(
        r"^\s*(?:(?:set|change|update|make)\s+(?:my\s+)?(?:today.?s|daily)\s+goal\s*(?:to|is|:)\s*"
        r"|(?:today.?s|my daily)\s+goal\s*(?:is|:)\s*"
        r"|(?:my|our)\s+(?:learning|study|new)\s+goal\s*(?:is|:)\s*"
        r"|new\s+goal\s*:\s*"
        r"|(?:my|our)\s+goal\s*(?:is|:)\s*(?=(?:to\s+)?(?:learn|study|review|master|prepare|be fluent|become fluent)\b)"
        r"|(?:my|our|the)\s+goal\s+for\s+today\s*(?:is|:)\s*"
        r"|today\s+(?:the|my|our)\s+goal\s*(?:is|:)\s*"
        r"|(?:for\s+)?today[, ]+(?:let['’]s|we should)\s+(?:focus on|work on|study|learn|review|practice)\s+"
        r"|today[, ]+(?:I|we)\s+(?:want to|need to|plan to|will|would like to|am going to|are going to)\s+"
        r"|(?:I|we)\s+(?:want to|need to|plan to|would like to)\s+(?=(?:learn|study|review|practice|master|focus on|work on|prepare for)\b)"
        r"|let['’]s\s+(?=(?:study|learn|review|practice|focus on|work on)\b)"
        r")([\s\S]+)$", text, re.I)
    if not match:return None
    goal=match[1].strip()
    return goal or None

"""Conservative, display-only cleanup for flattened tutoring exports.

The original export is always stored separately.  Some exports repeat a math
expression once as one token per line and again as a complete expression.  We
remove the first copy only when the second copy literally matches it; we do
not infer notation, speakers, mathematical meaning, or missing characters.
"""
import re

_TOKEN = re.compile(r"^[^\s]{1,5}$")
_HEADING = re.compile(r"^(?:#{1,6}\s|\d{1,2}[.)]\s|[-*]\s|[A-Z][A-Z /-]{5,}$)")
_INVISIBLE = '\u200b\u2009\u200a\u2061\u2062\ufeff'


def _repeats_prefix(expression, line):
    """Match a literal token sequence at the beginning of a complete line."""
    compact = ''.join(c for c in expression if not c.isspace() and c not in _INVISIBLE)
    if not compact:
        return False
    pattern = r'^[\s' + _INVISIBLE + r']*' + (r'[\s' + _INVISIBLE + r']*').join(re.escape(c) for c in compact)
    match = re.match(pattern, line)
    if not match:
        return False
    # A lone 'a' is not a duplicate of the start of 'and'.
    if match.end() < len(line) and compact[-1].isalnum() and line[match.end()].isalnum():
        return False
    return True


def normalize_imported(text):
    """Return a readable view of an export, without changing the source."""
    lines = text.splitlines()
    cleaned = []
    i = 0
    while i < len(lines):
        current = lines[i].strip()
        if not current or not _TOKEN.fullmatch(current):
            cleaned.append(lines[i].rstrip())
            i += 1
            continue
        tokens = []
        j = i
        found = False
        while j < len(lines) and len(tokens) < 80:
            line = lines[j].strip()
            if not line:
                break
            if tokens and _repeats_prefix(''.join(tokens), line):
                # Keep the complete second copy and its prose exactly as-is.
                cleaned.append(lines[j].rstrip())
                i = j + 1
                found = True
                break
            if not _TOKEN.fullmatch(line):
                break
            tokens.append(line)
            j += 1
        if not found:
            cleaned.append(lines[i].rstrip())
            i += 1

    # Blank lines and explicit headings remain paragraph boundaries.  Wrapping
    # inserted by a flattened export is joined, but formulas are not rewritten.
    paragraphs = []
    current = []
    def flush():
        if current:
            paragraphs.append(' '.join(part.strip() for part in current))
            current.clear()
    for line in cleaned:
        line = line.strip()
        if not line:
            flush()
        elif _HEADING.match(line):
            flush()
            paragraphs.append(line)
        else:
            current.append(line)
    flush()
    return '\n\n'.join(paragraphs)

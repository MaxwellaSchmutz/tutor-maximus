"""The colour theme: WCAG contrast computed from the tokens, and no literal colours beside them."""
import re
from pathlib import Path

import pytest

from tutor.phone_photo import PHONE_PAGE

WEB = Path(__file__).resolve().parents[1] / "web"
THEME = (WEB / "theme.css").read_text(encoding="utf-8")
SHEETS = ["chat.css", "qr-upload.css", "studio.css", "style.css"]
ALLOWED_HEX = set()          # a sheet that truly needs a fixed colour names it here

SURFACES = ["bg", "surface", "raised", "hover", "well", "bubble"]
TEXT = ["text", "soft", "muted", "accent", "ok", "warn", "bad", "info"]
DOTS = ["dot-red", "dot-orange", "dot-yellow", "dot-green"]


def tokens(css):
    return dict(re.findall(r"--([\w-]+):(#[0-9a-f]{6})\b", css))


DARK_CSS, LIGHT_CSS = THEME.split("@media(prefers-color-scheme:light)")
DARK = tokens(DARK_CSS)
THEMES = {"dark": DARK, "light": {**DARK, **tokens(LIGHT_CSS)}}


def contrast(one, two):
    def luminance(value):
        parts = [int(value[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        red, green, blue = (v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in parts)
        return .2126 * red + .7152 * green + .0722 * blue
    high, low = sorted((luminance(one), luminance(two)), reverse=True)
    return (high + .05) / (low + .05)


def failures(theme, pairs, least):
    return [(ink, on, round(contrast(theme[ink], theme[on]), 2)) for ink, on in pairs if contrast(theme[ink], theme[on]) < least]


@pytest.mark.parametrize("name", THEMES)
def test_text_is_readable_on_every_surface(name):
    pairs = [(ink, on) for ink in TEXT for on in SURFACES]
    pairs += [(ink, state + "-bg") for state in ("ok", "warn", "bad", "info") for ink in (state, "text", "soft", "muted")]
    pairs += [("accent-ink", "accent"), ("accent-ink", "accent-hover"), ("paper-ink", "paper")]
    assert failures(THEMES[name], pairs, 4.5) == []


@pytest.mark.parametrize("name", THEMES)
def test_control_edges_focus_and_dots_are_visible(name):
    # --edge is too faint on --hover; test_a_hovered_outline_turns_to_the_accent covers that case.
    pairs = [("edge", on) for on in SURFACES if on not in ("hover", "bubble")]
    pairs += [(ink, on) for ink in ["focus", "accent"] + DOTS for on in SURFACES]
    assert failures(THEMES[name], pairs, 3.0) == []


@pytest.mark.parametrize("sheet", SHEETS)
def test_sheets_use_roles_not_literal_colours(sheet):
    css = (WEB / sheet).read_text(encoding="utf-8")
    assert set(re.findall(r"#[0-9a-fA-F]{3,8}\b(?=[;},)\s!])", css)) - ALLOWED_HEX == set()
    assert re.findall(r"\brgba?\(|\bhsla?\(|linear-gradient|:\s*(?:white|black)\b", css) == []
    assert set(re.findall(r"var\(--([\w-]+)", css)) <= set(re.findall(r"--([\w-]+):", THEME + css))


@pytest.mark.parametrize("sheet", SHEETS)
def test_a_hovered_outline_turns_to_the_accent(sheet):
    css = (WEB / sheet).read_text(encoding="utf-8")
    rules = [(name.strip(), body) for names, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css) for name in names.split(",")]
    outlined = {name for name, body in rules if re.search(r"border(?:-color)?:[^;]*var\(--edge\)", body)}
    for name, body in rules:
        if ":hover" in name and "background:var(--hover)" in body and name.split(":hover")[0] in outlined:
            assert "border-color:var(--accent)" in body, name


def test_math_errors_use_the_error_colour():
    for script in ("chat.js", "studio.js"):
        calls = re.findall(r"renderMathInElement\([^;]*throwOnError:false[^;]*;", (WEB / script).read_text(encoding="utf-8"))
        assert calls and all("errorColor:'var(--bad)'" in call for call in calls)


def test_prose_is_capped_at_a_readable_width():
    for sheet, name in (("chat.css", ".chat-message-body"), ("studio.css", ".prose")):
        bodies = re.findall(r"(?<=[}\n])" + re.escape(name) + r"\{([^}]*)\}", (WEB / sheet).read_text(encoding="utf-8"))
        assert any("max-width:68ch" in body for body in bodies)


def test_the_page_loads_the_theme_first_and_the_shell_caches_it():
    page = (WEB / "index.html").read_text(encoding="utf-8")
    assert re.findall(r'rel="stylesheet" href="([^"]+)"', page)[0] == "/assets/theme.css"
    assert re.findall(r'name="theme-color" content="(#\w+)"', page) == [THEMES["light"]["bg"], DARK["bg"]]
    assert "'/assets/theme.css'" in (WEB / "sw.js").read_text(encoding="utf-8")


def test_the_phone_page_uses_the_same_colours():
    dark, light = PHONE_PAGE.decode().split("@media(prefers-color-scheme:light)")
    for part, theme in ((dark, DARK), (light, THEMES["light"])):
        own = tokens(part)
        assert own and own == {name: theme[name] for name in own}

"""Macro steps as editable text: the safe, offline slice of v1 scripting.

One step per line, no shell, no loops, no network — every line becomes a
validated MacroStep and runs through the same bounded action worker as
every other action:

    type hello@example.com
    key tab
    combo ctrl+c
    delay 250
    click left
    media volume_up
    url https://example.com
    app calc.exe

Blank lines and lines starting with # are ignored.
"""
from __future__ import annotations
from .models import Action, MacroStep, canonical_key, canonical_keys

class MacroTextError(ValueError):
    pass

_OPS = ("key", "combo", "type", "delay", "click", "media", "url", "app")
EXAMPLE = ("type hello@example.com\nkey tab\ncombo ctrl+c\ndelay 250\n"
           "click left\nmedia volume_up")

def _unquote_type(text: str) -> str:
    """Quoted type text: \\n \\r \\t \\" \\\\ are escapes (format_macro_text
    writes them), any other \\x stays literal."""
    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        out, i = [], 1
        while i < len(text) - 1:
            ch = text[i]
            if ch == "\\" and i + 1 < len(text) - 1:
                nxt = text[i + 1]
                out.append({"n": "\n", "r": "\r", "t": "\t", '"': '"',
                            "\\": "\\"}.get(nxt, "\\" + nxt))
                i += 2
            else:
                out.append(ch); i += 1
        return "".join(out)
    return text

def parse_macro_text(text: str) -> tuple[MacroStep, ...]:
    steps: list[MacroStep] = []
    for lineno, raw in enumerate((text or "").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)  # space or tab separator
        op = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""
        if op not in _OPS:
            raise MacroTextError(
                f"Line {lineno}: unknown step “{op}” — use one of "
                + ", ".join(_OPS))
        if op == "key":
            step = MacroStep(op="key", key=canonical_key(rest))
        elif op == "combo":
            # Split on + only so "control+caps lock" keeps Caps Lock
            # as one key (audit 2.7).
            step = MacroStep(op="combo", keys=canonical_keys(
                [k.strip() for k in rest.split("+") if k.strip()]))
        elif op == "type":
            # Preserve the typed text exactly. Unquoted text loses
            # leading/trailing spaces to the line format; quote it
            # (type "  hi  ") to keep them — format_macro_text does
            # that automatically when round-tripping (audit 2.6).
            body = raw.strip()[len(parts[0]):].strip()
            step = MacroStep(op="text", text=_unquote_type(body))
        elif op == "delay":
            try:
                step = MacroStep(op="delay", ms=int(rest))
            except ValueError:
                raise MacroTextError(
                    f"Line {lineno}: delay needs milliseconds, like “delay 250”")
        elif op == "click":
            step = MacroStep(op="mouse", button=rest.lower() or "left")
        elif op == "media":
            step = MacroStep(op="media", target=rest.lower().replace(" ", "_"))
        elif op == "url":
            step = MacroStep(op="url", target=rest)
        else:  # app
            step = MacroStep(op="app", target=rest)
        errors = step.validate()
        if errors:
            raise MacroTextError(f"Line {lineno}: {errors[0]}")
        steps.append(step)
    if not steps:
        raise MacroTextError("Macro has no steps — add one step per line, "
                             "like “key enter”")
    errors = Action(type="macro", steps=tuple(steps)).validate()
    if errors:
        raise MacroTextError(errors[0])
    return tuple(steps)

def _quote_type(text: str) -> str:
    """Quote typed text the line format would otherwise mangle
    (leading/trailing space, quotes, newlines, backslashes), so
    opening the editor and saving never changes the macro."""
    if text and text == text.strip() and not any(
            c in text for c in '"\\\n\r\t'):
        return text
    escaped = (text.replace("\\", "\\\\").replace('"', '\\"')
               .replace("\r", "\\r").replace("\n", "\\n")
               .replace("\t", "\\t"))
    return f'"{escaped}"'

def format_macro_text(steps) -> str:
    lines = []
    for s in steps or ():
        if s.op == "key":
            lines.append(f"key {s.key}")
        elif s.op == "combo":
            lines.append("combo " + "+".join(s.keys))
        elif s.op == "text":
            lines.append(f"type {_quote_type(s.text)}")
        elif s.op == "delay":
            lines.append(f"delay {s.ms}")
        elif s.op == "mouse":
            lines.append(f"click {s.button}")
        elif s.op == "media":
            lines.append(f"media {s.target}")
        elif s.op == "url":
            lines.append(f"url {s.target or s.text}")
        elif s.op == "app":
            lines.append(f"app {s.target or s.text}")
        else:
            # Never silently drop a step in the editor: show it as a
            # comment so the user sees something was there.
            lines.append(f"# unknown step “{s.op}” (not editable here)")
    return "\n".join(lines)

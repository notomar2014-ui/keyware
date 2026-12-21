"""Offline plain-English binding parser (Text mode).

"F9 opens YouTube and F10 locks my PC" -> two reviewable Binding
proposals. Nothing is saved by this module; the UI shows proposals
for approval. Deterministic, no network, no AI key needed.

Safety rules (audit B7): a sentence this parser cannot read exactly
produces a clear error, never a plausible-looking wrong binding.
Negation is refused, repeat counts are honoured or refused, typed
text is never reinterpreted as a scope/action, unknown open targets
carry a visible "(check app name)" note, and one bad clause never
discards the good ones (see parse_sentence_partial).
"""
from __future__ import annotations
import re
from urllib.parse import quote_plus
from .models import (KNOWN_KEYS, Action, Binding, MacroStep,
                     canonical_key, canonical_keys, format_keys)

MAX_BINDINGS = 8  # like v1's AI binder cap per description
MAX_REPEATS = 10

SITES = {"youtube": "https://www.youtube.com", "google": "https://www.google.com",
         "gmail": "https://mail.google.com", "github": "https://github.com",
         "chatgpt": "https://chat.openai.com", "chat gpt": "https://chat.openai.com",
         "spotify": "https://open.spotify.com",
         "whatsapp": "https://web.whatsapp.com", "discord": "https://discord.com/app",
         "twitch": "https://www.twitch.tv", "reddit": "https://www.reddit.com",
         "twitter": "https://x.com", "x": "https://x.com",
         "instagram": "https://www.instagram.com", "netflix": "https://www.netflix.com",
         "maps": "https://maps.google.com", "google maps": "https://maps.google.com",
         "drive": "https://drive.google.com", "google drive": "https://drive.google.com",
         "classroom": "https://classroom.google.com",
         "google classroom": "https://classroom.google.com",
         "wikipedia": "https://www.wikipedia.org", "amazon": "https://www.amazon.com",
         "stack overflow": "https://stackoverflow.com",
         "stackoverflow": "https://stackoverflow.com",
         "telegram": "https://web.telegram.org", "notion": "https://www.notion.so",
         "figma": "https://www.figma.com", "canva": "https://www.canva.com",
         "zoom": "https://zoom.us", "outlook": "https://outlook.live.com",
         "teams": "https://teams.microsoft.com",
         "microsoft teams": "https://teams.microsoft.com",
         "onedrive": "https://onedrive.live.com",
         "google docs": "https://docs.google.com", "docs": "https://docs.google.com",
         "google sheets": "https://sheets.google.com",
         "sheets": "https://sheets.google.com",
         "google slides": "https://slides.google.com",
         "slides": "https://slides.google.com",
         "google calendar": "https://calendar.google.com",
         "calendar": "https://calendar.google.com",
         "google meet": "https://meet.google.com", "meet": "https://meet.google.com",
         "google translate": "https://translate.google.com",
         "translate": "https://translate.google.com",
         "linkedin": "https://www.linkedin.com",
         "facebook": "https://www.facebook.com", "tiktok": "https://www.tiktok.com",
         "pinterest": "https://www.pinterest.com", "ebay": "https://www.ebay.com"}
APPS = {"calculator": "calc.exe", "calc": "calc.exe", "notepad": "notepad.exe",
        "paint": "mspaint.exe", "terminal": "wt.exe",
        "windows terminal": "wt.exe", "chrome": "chrome.exe",
        "google chrome": "chrome.exe", "edge": "msedge.exe",
        "microsoft edge": "msedge.exe", "firefox": "firefox.exe",
        "vs code": "code.exe", "vscode": "code.exe",
        "visual studio code": "code.exe",
        "microsoft visual studio code": "code.exe",
        "explorer": "explorer.exe", "file explorer": "explorer.exe",
        "windows explorer": "explorer.exe", "settings": "ms-settings:",
        "windows settings": "ms-settings:", "task manager": "taskmgr.exe",
        "word": "winword.exe", "microsoft word": "winword.exe",
        "excel": "excel.exe", "microsoft excel": "excel.exe",
        "powerpoint": "powerpnt.exe", "power point": "powerpnt.exe",
        "microsoft powerpoint": "powerpnt.exe", "obs": "obs64.exe",
        "steam": "steam.exe", "cursor": "cursor.exe",
        "control panel": "control.exe", "command prompt": "cmd.exe",
        "powershell": "powershell.exe", "snipping tool": "snippingtool.exe",
        "wordpad": "wordpad.exe", "vlc": "vlc.exe", "zoom app": "zoom.exe",
        "discord app": "discord.exe", "spotify app": "spotify.exe",
        "telegram app": "telegram.exe", "slack": "slack.exe",
        "minecraft": "minecraft.exe", "roblox": "robloxplayerbeta.exe"}
# Known folders via the Windows shell namespace; os.startfile handles
# shell: targets, and no %USERPROFILE% expansion is needed.
FOLDERS = {"downloads": "shell:Downloads", "download folder": "shell:Downloads",
           "documents": "shell:Personal", "my documents": "shell:Personal",
           "desktop": "shell:Desktop", "pictures": "shell:My Pictures",
           "my pictures": "shell:My Pictures", "music": "shell:My Music",
           "videos": "shell:My Video", "home folder": "shell:Profile",
           "recycle bin": "shell:RecycleBinFolder"}
MEDIA = {"volume up": "volume_up", "volume down": "volume_down", "mute": "volume_mute",
         "mutes": "volume_mute", "unmute": "volume_mute", "unmutes": "volume_mute",
         "play pause": "media_play_pause", "play/pause": "media_play_pause",
         "pause music": "media_play_pause", "play music": "media_play_pause",
         "resume music": "media_play_pause", "pause song": "media_play_pause",
         "pauses music": "media_play_pause", "pauses the music": "media_play_pause",
         "next track": "media_next", "previous track": "media_prev",
         "next song": "media_next", "previous song": "media_prev",
         "stop music": "media_stop", "stops music": "media_stop",
         "turn volume up": "volume_up", "turn the volume up": "volume_up",
         "turn volume down": "volume_down", "turn the volume down": "volume_down",
         "raise volume": "volume_up", "raises volume": "volume_up",
         "raise the volume": "volume_up", "lower volume": "volume_down",
         "lowers volume": "volume_down", "lower the volume": "volume_down"}
KEY_WORDS = {**{f"f{i}": f"f{i}" for i in range(1, 25)},
             "caps lock": "caps_lock", "capslock": "caps_lock", "caps": "caps_lock",
             "copilot": "copilot", "copilot key": "copilot", "co-pilot": "copilot",
             "insert": "insert", "ins": "insert", "delete": "delete",
             "del": "delete", "home": "home", "end": "end",
             "page up": "page_up", "page down": "page_down",
             "pageup": "page_up", "pagedown": "page_down",
             "pgup": "page_up", "pgdn": "page_down",
             "scroll lock": "scroll_lock", "print screen": "print_screen",
             "printscreen": "print_screen", "prtsc": "print_screen",
             "pause": "pause", "pause break": "pause", "num lock": "num_lock",
             "menu": "menu", "space": "space", "spacebar": "space",
             "space bar": "space", "tab": "tab", "esc": "esc",
             "escape": "esc", "escape key": "esc", "enter": "enter",
             "return": "enter", "backspace": "backspace",
             "mouse x1": "mouse_x1", "mouse x2": "mouse_x2",
             "mouse button 4": "mouse_x1", "mouse button 5": "mouse_x2",
             "mouse wheel up": "mouse_wheel_up",
             "mouse wheel down": "mouse_wheel_down",
             "scroll wheel up": "mouse_wheel_up",
             "scroll wheel down": "mouse_wheel_down",
             "wheel up": "mouse_wheel_up", "wheel down": "mouse_wheel_down",
             "mouse left": "mouse_left", "mouse right": "mouse_right",
             "mouse middle": "mouse_middle", "middle click": "mouse_middle",
             "middle mouse button": "mouse_middle",
             "side button": "mouse_x1", "back button": "mouse_x1",
             "forward button": "mouse_x2",
             "semicolon": "semicolon", "comma": "comma", "period": "period",
             "slash": "slash", "backslash": "backslash", "minus": "minus",
             "equals": "equals", "equal": "equals", "plus": "equals",
             "quote": "quote", "backtick": "backtick",
             "bracket left": "bracket_left", "bracket right": "bracket_right",
             "arrow up": "up", "arrow down": "down", "arrow left": "left",
             "arrow right": "right", "up arrow": "up", "down arrow": "down",
             "left arrow": "left", "right arrow": "right",
             **{f"numpad {i}": f"numpad{i}" for i in range(10)},
             **{f"numpad{i}": f"numpad{i}" for i in range(10)}}
APP_SCOPES = {"chrome": "chrome.exe", "google chrome": "chrome.exe",
              "edge": "msedge.exe", "microsoft edge": "msedge.exe",
              "firefox": "firefox.exe", "vs code": "code.exe",
              "vscode": "code.exe", "code": "code.exe",
              "visual studio code": "code.exe", "cursor": "cursor.exe",
              "minecraft": "javaw.exe", "discord": "discord.exe",
              "spotify": "spotify.exe", "notepad": "notepad.exe",
              "explorer": "explorer.exe", "file explorer": "explorer.exe",
              "windows explorer": "explorer.exe",
              "terminal": "windowsterminal.exe",
              "windows terminal": "windowsterminal.exe",
              "word": "winword.exe", "microsoft word": "winword.exe",
              "excel": "excel.exe", "microsoft excel": "excel.exe",
              "powerpoint": "powerpnt.exe", "power point": "powerpnt.exe",
              "obs": "obs64.exe", "steam": "steam.exe",
              "telegram": "telegram.exe", "slack": "slack.exe",
              "zoom": "zoom.exe", "roblox": "robloxplayerbeta.exe",
              "paint": "mspaint.exe", "calculator": "calc.exe"}
# Shortcut name -> keys. Verb forms included; matched as a whole
# action phrase ("copies", "closes the tab"), never as a substring.
SHORTCUTS = {
    "copy": ("ctrl", "c"), "copies": ("ctrl", "c"),
    "copy selection": ("ctrl", "c"), "copies selection": ("ctrl", "c"),
    "paste": ("ctrl", "v"), "pastes": ("ctrl", "v"),
    "cut": ("ctrl", "x"), "cuts": ("ctrl", "x"),
    "undo": ("ctrl", "z"), "undoes": ("ctrl", "z"), "undos": ("ctrl", "z"),
    "redo": ("ctrl", "y"), "redoes": ("ctrl", "y"),
    "save": ("ctrl", "s"), "saves": ("ctrl", "s"),
    "select all": ("ctrl", "a"), "selects all": ("ctrl", "a"),
    "find": ("ctrl", "f"), "find in page": ("ctrl", "f"),
    "refresh": ("ctrl", "r"), "refreshes": ("ctrl", "r"),
    "reload": ("ctrl", "r"), "reloads": ("ctrl", "r"),
    "refresh page": ("ctrl", "r"), "refreshes page": ("ctrl", "r"),
    "reload page": ("ctrl", "r"), "reloads page": ("ctrl", "r"),
    "new tab": ("ctrl", "t"), "opens new tab": ("ctrl", "t"),
    "open new tab": ("ctrl", "t"),
    "close tab": ("ctrl", "w"), "closes tab": ("ctrl", "w"),
    "close current tab": ("ctrl", "w"), "closes current tab": ("ctrl", "w"),
    "reopen tab": ("ctrl", "shift", "t"), "reopens tab": ("ctrl", "shift", "t"),
    "reopen closed tab": ("ctrl", "shift", "t"),
    "new window": ("ctrl", "n"), "opens new window": ("ctrl", "n"),
    "go back": ("alt", "left"), "goes back": ("alt", "left"),
    "back": ("alt", "left"),
    "go forward": ("alt", "right"), "goes forward": ("alt", "right"),
    "forward": ("alt", "right"),
    "task manager": ("ctrl", "shift", "esc"),
    "show desktop": ("win", "d"), "shows desktop": ("win", "d"),
    "alt tab": ("alt", "tab"), "alt-tab": ("alt", "tab"),
    "switch windows": ("alt", "tab"), "switches windows": ("alt", "tab"),
    "switch window": ("alt", "tab"), "switch apps": ("alt", "tab"),
    "close window": ("alt", "f4"), "closes window": ("alt", "f4"),
    "quit app": ("alt", "f4"), "quits app": ("alt", "f4"),
    "minimize": ("win", "down"), "minimizes": ("win", "down"),
    "minimise": ("win", "down"), "minimises": ("win", "down"),
    "maximize": ("win", "up"), "maximizes": ("win", "up"),
    "maximise": ("win", "up"), "maximises": ("win", "up"),
    "snap left": ("win", "left"), "snap right": ("win", "right"),
    "print": ("ctrl", "p"), "prints": ("ctrl", "p"),
    "bold": ("ctrl", "b"), "italic": ("ctrl", "i"),
    "underline": ("ctrl", "u"),
    "zoom in": ("ctrl", "equals"), "zooms in": ("ctrl", "equals"),
    "zoom out": ("ctrl", "minus"), "zooms out": ("ctrl", "minus"),
    "address bar": ("ctrl", "l"), "focus address bar": ("ctrl", "l"),
    "devtools": ("ctrl", "shift", "i"), "developer tools": ("ctrl", "shift", "i"),
    "emoji picker": ("win", "period"), "clipboard history": ("win", "v"),
    "run dialog": ("win", "r"), "windows settings": ("win", "i"),
    "duplicate": ("ctrl", "d"), "duplicates": ("ctrl", "d"),
}
SEARCH_ENGINES = {
    "youtube": ("YouTube", "https://www.youtube.com/results?search_query={}"),
    "google": ("Google", "https://www.google.com/search?q={}"),
    "wikipedia": ("Wikipedia", "https://en.wikipedia.org/w/index.php?search={}"),
    "wiki": ("Wikipedia", "https://en.wikipedia.org/w/index.php?search={}"),
    "amazon": ("Amazon", "https://www.amazon.com/s?k={}"),
    "spotify": ("Spotify", "https://open.spotify.com/search/{}"),
    "github": ("GitHub", "https://github.com/search?q={}"),
    "reddit": ("Reddit", "https://www.reddit.com/search/?q={}"),
    "stack overflow": ("Stack Overflow", "https://stackoverflow.com/search?q={}"),
    "maps": ("Google Maps", "https://maps.google.com/maps?q={}"),
    "google maps": ("Google Maps", "https://maps.google.com/maps?q={}"),
    "bing": ("Bing", "https://www.bing.com/search?q={}"),
    "duckduckgo": ("DuckDuckGo", "https://duckduckgo.com/?q={}"),
}
NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                "eleven": 11, "twelve": 12, "twenty": 20}
_MODIFIERS = ("ctrl", "control", "alt", "shift", "win", "windows")
_MOD_CANON = {"control": "ctrl", "windows": "win"}

class ParseError(Exception):
    pass

# ---------------------------------------------------------------- clauses

def _strip_bullet(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^(?:[-•*·]|\[\s?\]|\d{1,2}[.)])\s+", "", text)
    return text.strip()

def _scan_split(text: str, separator) -> list[str]:
    """Split on separator(match, before, after) -> bool, respecting
    quotes so typed text like "fish and chips" is never cut."""
    parts, buf, quote, i = [], [], "", 0
    while i < len(text):
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "\"'" and (i == 0 or text[i - 1].isspace()):
            quote = ch; buf.append(ch); i += 1; continue
        m = separator.match(text, i)
        if m and m.end() > i and buf and separator.decide(
                "".join(buf), text[m.end():], m.group(0)):
            parts.append("".join(buf)); buf = []; i = m.end(); continue
        buf.append(ch); i += 1
    if buf:
        parts.append("".join(buf))
    return parts

class _Separator:
    def __init__(self, pattern, decide):
        self._re = re.compile(pattern, re.I)
        self.decide = decide
    def match(self, text, pos):
        return self._re.match(text, pos)

def _split_clauses(sentence: str) -> list[str]:
    # Strong separators always split: newlines, bullets on their own
    # line, semicolons. (B7: a newline batch used to collapse into
    # one wrong binding because the lock regex won over YouTube.)
    strong = _Separator(r"\r\n|\r|\n|;\s*",
                        lambda before, after, sep: True)
    clauses = []
    for chunk in _scan_split(sentence.strip(), strong):
        clauses += _split_new_bindings(chunk)
    return [c for c in (_strip_bullet(c).strip(" .!") for c in clauses) if c]

_NEW_BINDING_SEP = (
    r"\s*,\s*then\s+|\s+then\s+|\s*,\s*and\s+|\s+and\s+|\s*&\s*"
    r"|\s*,\s*|!\s+|\.\s+|\s+-\s+|\s+(?=\d{1,2}[.)]\s)")

def _split_new_bindings(chunk: str) -> list[str]:
    """Split "F9 opens YouTube and F10 locks" but not the shared
    trigger "F9 and F10 open YouTube" (nothing before the separator
    is a complete binding yet) nor the leader "Caps then Y opens"."""
    def decide(before, after, sep):
        return (_is_new_binding_start(after)
                and _looks_complete(before))
    return _scan_split(chunk, _Separator(_NEW_BINDING_SEP, decide))

def _looks_complete(text: str) -> bool:
    """True when text already holds a trigger plus an action, so a
    following trigger starts a new binding rather than sharing."""
    low = _strip_bullet(text).lower()
    if re.match(r"(swap|remap|turn off|disable)\b", low):
        return False  # "swap caps lock and esc" is one clause
    rest = _after_trigger(text)
    if rest is None:
        return False
    rest = rest.strip(" .!:-")
    if not rest or rest.lower() == "then":
        return False
    return _is_action_start(rest) or bool(
        re.match(r"(becomes|acts as|is|off|disabled)\b", rest, re.I))

def _is_new_binding_start(text: str) -> bool:
    text = _strip_bullet(text)
    low = text.lower()
    if re.match(r"(swap|remap|turn off|disable|switch off)\b", low):
        return True
    rest = _after_trigger(text)
    if rest is None:
        return False
    rest = rest.strip(" .!:-")
    return bool(rest) and (_is_action_start(rest) or bool(
        re.match(r"(becomes|acts as|is|off|disabled|held|hold)\b", rest, re.I)))

_ACTION_START = re.compile(
    r"(opens?|launch(?:es)?|starts?|go to|visit|types?|writes?|inserts?|"
    r"press(?:es)?|send|hit|locks?|screenshot|screen shot|volume|mute|"
    r"mutes?|unmutes?|play|pause|next|previous|stop|search(?:es)?|"
    r"googles?|look up|clicks?|waits?|does nothing|do nothing|nothing|"
    r"disable|turn off|swallow|copy|copies|paste|pastes|cut|cuts|undo|"
    r"undoes|redo|redoes|save|saves|select|find|refresh|reload|new tab|"
    r"close|closes|reopen|go back|goes back|go forward|task manager|"
    r"show desktop|shows desktop|switch|alt[ -]tab|minimi|maximi|snap|"
    r"print|bold|italic|underline|zoom|address bar|devtools|emoji|"
    r"clipboard|run dialog|duplicate|turn the volume|raise|lower|"
    r"auto[ -]?click)\b", re.I)

def _is_action_start(text: str) -> bool:
    return bool(_ACTION_START.match(text.strip()))

# ---------------------------------------------------------------- triggers

_KEY_PHRASE_RES = [
    (re.compile(r"\b" + re.escape(phrase).replace(r"\ ", r"[\s_-]+") + r"\b",
                re.I), key)
    for phrase, key in sorted(KEY_WORDS.items(), key=lambda kv: -len(kv[0]))]
_TAIL = (r"(?:function\s+\d{1,2}|" +
         "|".join(re.escape(p).replace(r"\ ", r"[\s_-]+")
                  for p in sorted(KEY_WORDS, key=len, reverse=True)) +
         r"|[a-z0-9]|\+|-|=)")
_CHORD_RE = re.compile(
    r"(ctrl|control|alt|shift|win|windows)"
    r"((?:\s*\+\s*|\s+)(?:ctrl|control|alt|shift|win|windows))*"
    r"\s*(?:\+\s*|\s+)(" + _TAIL + r")(?![a-z0-9])", re.I)
_MOD_ONLY_RE = re.compile(
    r"(ctrl|control|alt|shift|win|windows)"
    r"((?:\s*\+\s*)(?:ctrl|control|alt|shift|win|windows))+\b", re.I)
_MODE_PREFIX = re.compile(
    r"(triple[ -]?tap|triple[ -]?press|double[ -]?tap|double[ -]?press|"
    r"long[ -]?press|hold|holding|tap)\s+", re.I)
_FILLER = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+|when\s+i\s+press\s+|"
    r"when\s+pressing\s+|if\s+i\s+press\s+|pressing\s+|i\s+want\s+|"
    r"i'?d\s+like\s+|make\s+|set\s+|bind\s+|map\s+|let\s+)", re.I)

def _tail_key(token: str) -> str:
    token = token.strip().lower()
    m = re.match(r"function\s+(\d{1,2})$", token)
    if m:
        return f"f{int(m.group(1))}"
    if token in ("+", "="):
        return "equals"
    if token == "-":
        return "minus"
    return KEY_WORDS.get(re.sub(r"[\s_-]+", " ", token),
                         canonical_key(token))

def _parse_trigger_atom(text: str, pos: int = 0):
    """Trigger at pos: (keys, end) or None. Chord first, then the
    longest key phrase, then a single letter/digit."""
    sub = text[pos:]
    m = _CHORD_RE.match(sub)
    if m:
        mods = [_MOD_CANON.get(w, w) for w in
                re.findall(r"ctrl|control|alt|shift|win|windows",
                           m.group(0)[:m.start(3)], re.I)]
        mods = [w.lower() for w in mods]
        tail = _tail_key(m.group(3))
        if tail not in ("ctrl", "alt", "shift", "win"):
            return tuple(mods + [tail]), pos + m.end()
    m = re.match(r"function\s+(\d{1,2})\b", sub, re.I)
    if m and 1 <= int(m.group(1)) <= 24:
        return (f"f{int(m.group(1))}",), pos + m.end()
    for pattern, key in _KEY_PHRASE_RES:
        m = pattern.match(sub)
        if m:
            return (key,), pos + m.end()
    m = re.match(r"([a-z0-9])(?=[\s:=\-+>]|$|->|→)", sub, re.I)
    if m:
        return (m.group(1).lower(),), pos + m.end()
    m = _MOD_ONLY_RE.match(sub)
    if m:  # ctrl+win style modifier chord
        mods = [_MOD_CANON.get(w.lower(), w.lower()) for w in
                re.findall(r"ctrl|control|alt|shift|win|windows",
                           m.group(0), re.I)]
        return tuple(mods), pos + m.end()
    return None

def _skip_mode_and_filler(text: str):
    """(mode, pos, triple) after fillers and a mode prefix."""
    pos, mode, triple = 0, "tap", False
    while True:
        m = _FILLER.match(text[pos:])
        if m:
            pos += m.end(); continue
        m = _MODE_PREFIX.match(text[pos:])
        if m:
            word = m.group(1).lower()
            if word.startswith("triple"):
                triple = True
            elif word.startswith("double"):
                mode = "double_tap"
            elif word.startswith(("hold", "long")):
                mode = "hold"
            pos += m.end(); continue
        return mode, pos, triple

def _after_trigger(text: str):
    """Rest of the clause after mode/filler/trigger, or None."""
    text = _strip_bullet(text)
    _, pos, _ = _skip_mode_and_filler(text)
    atom = _parse_trigger_atom(text, pos)
    if atom is None:
        return None
    _, end = atom
    return text[end:]

# ---------------------------------------------------------------- scope

def _scope_proc(name: str):
    """Known scope alias -> process name, else None."""
    low = re.sub(r"\s+", " ", name.strip().lower())
    low = re.sub(r"^the\s+", "", low)
    low = re.sub(r"\s+(browser|app)$", "", low)
    if low in APP_SCOPES:
        return APP_SCOPES[low]
    for known, proc in sorted(APP_SCOPES.items(), key=lambda kv: -len(kv[0])):
        if low.startswith(known + " "):
            return proc
    return None

def _extract_scope(rest: str):
    """Trailing "in Chrome" -> (app, rest, generic). Typed/searched
    text is never eaten as a scope unless it was quoted complete:
    "F9 types meeting in zoom" types those words (B7)."""
    if re.search(r"\bwhile gaming\b", rest, re.I):
        return "javaw.exe", re.sub(r"\bwhile gaming\b", "", rest,
                                   flags=re.I).strip(), False
    m = re.search(r"\b(?:only in|while in|when in|in)\s+"
                  r"([A-Za-z0-9][A-Za-z0-9 ._-]*?)(?:\s+only)?\s*$", rest)
    if not m:
        return "", rest, False
    before, name = rest[:m.start()].strip(), m.group(1).strip()
    low = before.lower()
    quoted_type = bool(re.match(
        r"(?:types?|writes?|inserts?)\s+([\"']).*\1\s*$", before, re.I | re.S))
    sequence = bool(re.search(
        r"\b(?:then|and)\s+(?:press|types?|opens?|locks?|volume|mute|"
        r"clicks?|waits?|copies|pastes)\b", low))
    if re.match(r"(types?|writes?|inserts?|search|googles?|look up|play)",
                low) and not quoted_type and not sequence:
        return "", rest, False
    # A sequence ending in unquoted typed text: only a known/capitalised
    # scope is safe to strip, "types hello in obsidian" stays literal.
    last = re.split(r"\b(?:then|and)\b", low)[-1].strip()
    ends_typed = bool(re.match(r"(types?|writes?|inserts?)\b", last)) \
        and not quoted_type
    proc = _scope_proc(name)
    if proc:
        return proc, before, False
    if re.fullmatch(r"[\w-]+\.exe", name, re.I):
        return name.lower(), before, False
    words = name.split()
    capitalised = any(w[:1].isupper() for w in words)
    if len(words) <= 3 and (capitalised or len(words) == 1) \
            and not ends_typed:
        if len(words) == 1 and not capitalised:
            # Generic lowercase scope only when what precedes it is a
            # complete action or a known open target; otherwise the
            # "in X" is probably part of an unknown target and the
            # open parser will refuse it instead of guessing.
            open_m = re.match(r"(?:opens?|launch(?:es)?|starts?|go to|visit)"
                              r"\s+(.+)$", before, re.I)
            if open_m:
                target = open_m.group(1).strip().lower()
                target = re.sub(r"^the\s+", "", target)
                if target not in SITES and target not in APPS \
                        and target not in FOLDERS \
                        and not target.endswith(".exe"):
                    return "", rest, False
        return re.sub(r"[\s_-]+", "", name).lower() + ".exe", before, True
    return "", rest, False

# ---------------------------------------------------------------- actions

_NEGATION = re.compile(
    r"\b(do not|don't|dont|doesn't|does not|never|not|no|cannot|can't|"
    r"won't|wont)\b", re.I)

def _check_negation(text: str, what: str) -> None:
    """Refuse negation outside quotes. Typed/searched content is the
    caller's responsibility to exclude before calling."""
    unquoted = re.sub(r"\"[^\"]*\"|'[^']*'", " ", text)
    if _NEGATION.search(unquoted):
        raise ParseError(
            f"“{what}” sounds like a negation, so I won't guess the "
            "positive action. Say what the key should do, like "
            "“F9 locks my PC” or “F9 does nothing”.")

def _not_supported(segment: str) -> None:
    low = segment.lower()
    if re.search(r"\bauto[ -]?click|clicks?\s+(repeatedly|over and over)|"
                 r"click\s+every\b", low):
        raise ParseError("Auto-click isn't in Keyware 2 yet, so I can't "
                         "make that binding. A plain click works: "
                         "“F9 clicks”.")
    if re.search(r"\bwait(s)?\s+for\s+(the\s+)?window|window\s+appears\b",
                 low):
        raise ParseError("Waiting for a window isn't in Keyware 2 yet. "
                         "A timed wait works: “opens Notepad then waits "
                         "1 second then types hello”.")
    if re.search(r"\bwork(s)?\s+normally\b|\bnormally\s+in\b", low):
        raise ParseError("Per-app “work normally here” rules aren't in "
                         "Keyware 2 yet. Scoping a binding to one app "
                         "works: “F9 opens YouTube in Chrome”.")

def _strip_count(segment: str):
    """Trailing repeat count -> (segment, count). Never silently
    dropped (B7): over the cap is a clear error."""
    if re.search(r"\s+twice\s*$", segment, re.I):
        return re.sub(r"\s+twice\s*$", "", segment, flags=re.I), 2
    patterns = [
        r"\s+(?:x|×)\s*(\d{1,3})\s*$",
        r"\s+(\d{1,3})\s*(?:x|×|times)\s*$",
        r"\s+(" + "|".join(NUMBER_WORDS) + r")\s+times\s*$",
    ]
    for pattern in patterns:
        m = re.search(pattern, segment, re.I)
        if m:
            token = m.group(1).lower()
            count = NUMBER_WORDS.get(token, None)
            if count is None:
                count = int(token)
            if count > MAX_REPEATS:
                raise ParseError(
                    f"Repeating {count} times is over the limit of "
                    f"{MAX_REPEATS} here. Use a macro or script for more.")
            if count < 1:
                raise ParseError("A repeat count of zero does nothing; "
                                 "say “does nothing” if that's the point.")
            return segment[:m.start()].strip(), count
    m = re.search(r"\bvolume\s+(up|down)((?:\s+\1)+)\s*$", segment, re.I)
    if m:  # "volume up up up" is three presses, not one
        count = 1 + len(m.group(2).split())
        if count > MAX_REPEATS:
            raise ParseError(f"Repeating {count} times is over the "
                             f"limit of {MAX_REPEATS} here.")
        return segment[:m.start()] + f"volume {m.group(1)}", count
    # "volume up 3" / "next track 2": a bare count after a media
    # phrase is a repeat count (audit 2.6 — it used to error).
    m = re.match(r"(.+?)\s+(\d{1,3})\s*$", segment)
    if m and m.group(1).strip().lower() in MEDIA:
        count = int(m.group(2))
        if count > MAX_REPEATS:
            raise ParseError(f"Repeating {count} times is over the "
                             f"limit of {MAX_REPEATS} here.")
        if count < 1:
            raise ParseError("A repeat count of zero does nothing; "
                             "say “does nothing” if that's the point.")
        return m.group(1).strip(), count
    return segment, 1

def _repeat(action: Action, count: int) -> Action:
    if count == 1:
        return action
    steps = _action_steps(action)
    return Action(type="macro", steps=tuple(steps * count))

def _action_steps(action: Action) -> list[MacroStep]:
    t = action.type
    if t == "macro":
        return list(action.steps)
    if t == "open_url":
        return [MacroStep(op="url", target=action.target)]
    if t in ("open_app", "open_path"):
        return [MacroStep(op="app", target=action.target)]
    if t == "type_text":
        return [MacroStep(op="text", text=action.text)]
    if t == "key_combo":
        if len(action.keys) == 1:
            return [MacroStep(op="key", key=action.keys[0])]
        return [MacroStep(op="combo", keys=action.keys)]
    if t == "media":
        return [MacroStep(op="media", target=action.target)]
    if t == "lock_screen":
        return [MacroStep(op="combo", keys=("win", "l"))]
    if t == "screenshot":
        return [MacroStep(op="combo", keys=("win", "shift", "s"))]
    raise ParseError("“Does nothing” can't be combined with other actions.")

def _parse_combo(text: str):
    """'ctrl+c' / 'caps lock' / 'ctrl shift esc' -> keys tuple or None."""
    wanted = text.strip(" .").lower()
    wanted = re.sub(r"\s+key$", "", wanted)
    if not wanted:
        return None
    for phrase, key in sorted(KEY_WORDS.items(), key=lambda kv: -len(kv[0])):
        wanted = re.sub(rf"\b{re.escape(phrase)}\b", key, wanted)
    wanted = wanted.replace("+", " ")
    tokens = [canonical_key(t) for t in wanted.split() if t]
    if tokens and all(t in KNOWN_KEYS and not t.startswith("mouse")
                      and t != "copilot" for t in tokens):
        return tuple(tokens)
    return None

def _resolve_open_target(item: str):
    """One open target -> (action, label, unknown)."""
    raw = item.strip(" .")
    low = re.sub(r"\s+", " ", raw.lower())
    low = re.sub(r"^(the|a|an)\s+", "", low)
    low = re.sub(r"\s+(app|website|site)$", "", low)
    if not low:
        raise ParseError("Open what? Name a site, app or folder, like "
                         "“F9 opens YouTube”.")
    if re.search(r"\s+or\s+", low) and not re.search(r"[/\\:]", raw):
        # "opens YouTube or Spotify" used to become an app literally
        # named that. Ambiguous means ask, never guess (audit 2.7).
        raise ParseError(
            f"“{raw}” names two things with “or” — pick one, or use "
            "“and” to open both, like “F9 opens YouTube and Gmail”.")
    if " in " in f" {low} " and not re.search(r"[/\\:]", raw):
        raise ParseError(
            f"“{raw}” contains “in …” that I couldn't read as an app "
            "scope. Try “F9 opens YouTube in Chrome” or name the "
            "process, like “in chrome.exe”.")
    if re.match(r"^(https?://|www\.)", low) or \
            re.match(r"^[\w-]+(\.[\w-]+)+(/\S*)?$", low) and \
            re.search(r"\.(com|org|net|io|site|dev|gg|co|edu|gov|me|tv)\b",
                      low):
        url = raw if low.startswith("http") else "https://" + raw
        return Action(type="open_url", target=url), f"Open {raw}", False
    display = {"youtube": "YouTube", "github": "GitHub",
               "chatgpt": "ChatGPT", "chat gpt": "ChatGPT",
               "vs code": "VS Code", "vscode": "VS Code",
               "whatsapp": "WhatsApp", "tiktok": "TikTok",
               "linkedin": "LinkedIn", "onedrive": "OneDrive",
               "obs": "OBS", "vlc": "VLC"}.get(
                   low, raw if any(c.isupper() for c in raw)
                   else low.title())
    if low in SITES:
        return (Action(type="open_url", target=SITES[low]),
                f"Open {display}", False)
    if low in FOLDERS:
        return (Action(type="open_path", target=FOLDERS[low]),
                f"Open {display}", False)
    if low in APPS:
        return (Action(type="open_app", target=APPS[low]),
                f"Open {display}", False)
    # Path-like targets are files/folders, not app names.
    if re.match(r"^[a-z]:[\\/]", low) or raw.startswith(("~\\", "~/", "\\\\")) \
            or "%userprofile%" in low or re.search(r"[/\\]", raw) \
            or re.search(r"\.[a-z0-9]{2,5}$", low) and not low.endswith(".exe"):
        return (Action(type="open_path", target=raw),
                f"Open {raw}", False)
    if low.endswith(".exe"):
        return (Action(type="open_app", target=low),
                f"Open {low}", False)
    # Unknown name: Windows resolves many app names, but say so in
    # the preview instead of silently promising it launches.
    return (Action(type="open_app", target=raw),
            f"Open {raw}", True)

def _parse_open(segment: str):
    m = re.match(r"(?:opens?|launch(?:es)?|starts?|go to|visit)\s+(.+)$",
                 segment, re.I)
    target_text = m.group(1).strip(" .")
    # A URL's query string contains bare & and , ("watch?v=abc&list=xyz",
    # "?a=1,b=2"): only spaced separators split a target list then, so
    # the query is never mistaken for more things to open.
    if re.search(r"https?://|www\.|[\w-]+\.[\w-]+[/?#]",
                 target_text, re.I):
        split_re = r"\s*,\s+|\s+and\s+|\s+&\s+"
    else:
        split_re = r"\s*,\s*|\s+and\s+|\s*&\s*"
    items = [re.sub(r"^and\s+", "", i.strip(), flags=re.I) for i in
             re.split(split_re, target_text) if i.strip()]
    if len(items) > MAX_BINDINGS:
        raise ParseError(f"Opening {len(items)} things at once is over "
                         f"the limit of {MAX_BINDINGS}. Split it up.")
    actions, labels, unknown = [], [], False
    for item in items:
        if _is_action_start(item) and item.lower() not in SITES \
                and item.lower() not in APPS:
            raise ParseError(f"Didn't understand “{segment}”. Separate "
                             "actions with “then”, like “opens YouTube "
                             "then types hello”.")
        action, label, unk = _resolve_open_target(item)
        actions.append(action); labels.append(label); unknown |= unk
    notes = ["check app name"] if unknown else []
    if len(actions) == 1:
        return actions[0], labels[0], notes, "open"
    steps = []
    for action in actions:
        steps += _action_steps(action)
    return (Action(type="macro", steps=tuple(steps)),
            " + ".join(labels), notes, "open")

def _parse_search(segment: str):
    low = segment.lower()
    m = re.match(r"(?:search(?:es)?|look up)\s+(?:on\s+)?"
                 r"(youtube|google|wikipedia|wiki|amazon|spotify|github|"
                 r"reddit|stack overflow|google maps|maps|bing|duckduckgo)"
                 r"\s+for\s+(.+)$", segment, re.I)
    engine = query = None
    play = False
    if m:
        engine, query = m.group(1).lower(), m.group(2)
    else:
        m = re.match(r"googles?\s+(.+)$", segment, re.I)
        if m:
            engine, query = "google", m.group(1)
    if engine is None:
        m = re.match(r"(?:search(?:es)?\s+for|look up)\s+(.+)$", segment, re.I)
        if m:
            engine, query = "google", m.group(1)
    if engine is None:
        m = re.match(r"plays?\s+(.+?)\s+on\s+(youtube|spotify)\s*$",
                     segment, re.I)
        if m:
            query, engine, play = m.group(1), m.group(2).lower(), True
    if engine is None:
        m = re.match(r"(youtube|google)\s+(.+)$", segment, re.I)
        if m and not re.match(r"(opens?|types?)\b", low):
            engine, query = m.group(1).lower(), m.group(2)
    if engine is None:
        return None
    query = query.strip(" .\"'")
    if not query:
        raise ParseError("Search for what? Like “F9 searches YouTube "
                         "for minecraft”.")
    name, template = SEARCH_ENGINES[engine]
    url = template.format(quote_plus(query))
    label = (f"Play “{query}” on {name}" if play
             else f"Search {name} for “{query}”")
    notes = ["opens a search page"] if play else []
    return Action(type="open_url", target=url), label, notes, "open"

def _parse_action_segment(segment: str, previous_kind: str = ""):
    """One action phrase -> (action, label, notes, kind)."""
    segment = segment.strip(" .!")
    segment = re.sub(r"^(?:please|to|should|will)\s+", "", segment, flags=re.I)
    if not segment:
        raise ParseError("What should the key do? Like “F9 opens YouTube”.")
    _not_supported(segment)
    low = segment.lower()
    # Typed/searched content is literal: no count or negation games.
    m = re.match(r"(?:types?|writes?|inserts?)\s+(.+)$", segment, re.I | re.S)
    if m:
        text = m.group(1).strip()
        quoted = re.match(r"^([\"'])(.*)\1\s*$", text, re.S)
        if quoted:
            text = quoted.group(2)
        elif text[:1] in "\"'" and text[-1:] in "\"'":
            text = text[1:-1]
        if not text:
            raise ParseError("Type what? Like “F9 types hello”.")
        return (Action(type="type_text", text=text),
                f"Type “{text[:30]}”", [], "type")
    found = _parse_search(segment)
    if found:
        return found
    if re.match(r"(?:opens?|launch(?:es)?|starts?|go to|visit)\s+", low):
        # Every repeat form is refused, not just "2 times": "opens
        # YouTube twice" / "x2" used to become an app with that name.
        if re.search(r"\s+(?:twice|x\s*\d+|\d+\s*(?:x|times)|"
                     r"(?:" + "|".join(NUMBER_WORDS) + r")\s+times)\s*$",
                     low):
            raise ParseError("Opening the same thing repeatedly isn't "
                             "supported; name each target once, like "
                             "“opens YouTube and Gmail”.")
        return _parse_open(segment)
    segment, count = _strip_count(segment)
    low = segment.lower()
    m = re.match(r"(?:press(?:es)?|send|hit)\s+(.+)$", segment, re.I)
    if m:
        wanted = m.group(1).strip(" .")
        for phrase, media in sorted(MEDIA.items(), key=lambda kv: -len(kv[0])):
            if wanted.lower() == phrase:
                action = Action(type="media", target=media)
                return (_repeat(action, count),
                        media.replace("_", " ").title(), [], "media")
        keys = _parse_combo(wanted)
        if keys is None:
            raise ParseError(f"Didn't understand “press {wanted}”. Try "
                             "“press ctrl+c” or “press enter”.")
        action = Action(type="key_combo", keys=keys)
        return (_repeat(action, count), f"Press {format_keys(keys)}",
                [], "press")
    if re.search(r"\blocks?\b.*\b(pc|computer|screen|windows)\b|^locks?$",
                 low):
        return (_repeat(Action(type="lock_screen"), count),
                "Lock PC", [], "lock")
    if re.fullmatch(r"(takes?\s+)?(a\s+)?(screenshot|screen shot|snip)",
                    low):
        return (_repeat(Action(type="screenshot"), count),
                "Screenshot", [], "screenshot")
    for phrase, media in sorted(MEDIA.items(), key=lambda kv: -len(kv[0])):
        if low == phrase:
            return (_repeat(Action(type="media", target=media), count),
                    media.replace("_", " ").title(), [], "media")
    normalised = re.sub(r"\s+", " ", re.sub(r"\bthe\b", " ", low)).strip()
    if normalised in SHORTCUTS:
        keys = SHORTCUTS[normalised]
        return (_repeat(Action(type="key_combo", keys=keys), count),
                f"{normalised.title()} ({format_keys(keys)})",
                [], "press")
    m = re.fullmatch(r"(left|right|middle|double)?\s*clicks?", low) \
        or re.fullmatch(r"clicks?\s+(left|right|middle|double)", low)
    if m:
        button = m.group(1) or "left"
        steps = [MacroStep(op="mouse",
                           button="left" if button == "double" else button)]
        if button == "double":
            steps *= 2
        action = Action(type="macro", steps=tuple(steps))
        return (_repeat(action, count), f"{button.title()} click",
                [], "click")
    m = re.match(r"(?:waits?|delay|pause)\s+(?:for\s+)?"
                 r"(\d+(?:\.\d+)?)\s*(ms|milliseconds?|seconds?|secs?|s)\b",
                 low)
    if m:
        if len(m.group(1)) > 12:
            raise ParseError("A wait over 60 seconds isn't supported.")
        value = float(m.group(1))
        ms = int(value if m.group(2).startswith("m") else value * 1000)
        if ms > 60_000:
            raise ParseError("A wait over 60 seconds isn't supported.")
        steps = []
        while ms > 10_000:
            steps.append(MacroStep(op="delay", ms=10_000)); ms -= 10_000
        steps.append(MacroStep(op="delay", ms=ms))
        # The repeat count applies to waits too ("waits 1 second
        # twice" waited once before); binding validation caps the
        # total delay at 60 s.
        return (Action(type="macro", steps=tuple(steps * count)),
                f"Wait {m.group(1)} {m.group(2)}"
                + (f" x{count}" if count > 1 else ""), [], "wait")
    if re.fullmatch(r"(?:waits?|delay|pause)\s+(?:for\s+)?\d+(?:\.\d+)?",
                    low):
        raise ParseError("A wait needs a unit: “waits 500 ms” or "
                         "“waits 1 second”.")
    if re.fullmatch(r"do nothing|does nothing|nothing|disable|disabled|"
                    r"turn off|swallow|off", low):
        if count != 1:
            raise ParseError("“Does nothing” can't repeat.")
        return Action(type="none"), "Do nothing", [], "none"
    keys = _parse_combo(segment)
    if keys is not None:
        return (_repeat(Action(type="key_combo", keys=keys), count),
                f"Press {format_keys(keys)}", [], "press")
    if previous_kind == "open":
        # "opens YouTube then Gmail": a bare target continues opening.
        action, label, unknown = _resolve_open_target(segment)
        return action, label, (["check app name"] if unknown else []), "open"
    raise ParseError(f"Didn't understand “{segment}”. Try “opens YouTube”, "
                     "“types hello”, “locks my PC”, “volume up”, "
                     "“press ctrl+c”, “copies”, or “does nothing”.")

def _split_action_segments(rest: str) -> list[str]:
    """Sequence split: "types hello and press enter", "press ctrl+c
    then ctrl+v", "opens YouTube, locks my PC". "and"/"," only split
    before an action starter, so "types fish and chips" and
    "opens YouTube and Gmail" (multi-target) stay whole. "then"
    always separates a sequence step."""
    def decide(before, after, sep):
        if "then" in sep.lower():
            return True
        return _is_action_start(after) or _parse_combo(
            after.strip(" .!")) is not None and "+" in after
    sep = _Separator(r"\s*,\s*then\s+|\s+then\s+|\s*,\s*and\s+"
                     r"|\s+and\s+|\s*&\s*|\s*,\s*", decide)
    return [s.strip() for s in _scan_split(rest, sep) if s.strip()]

def _parse_action(rest: str):
    """Action phrase (maybe a sequence) -> (action, label, notes)."""
    segments = _split_action_segments(rest)
    if not segments:
        raise ParseError("What should the key do? Like “F9 opens YouTube”.")
    parsed, previous = [], ""
    for segment in segments:
        action, label, notes, kind = _parse_action_segment(segment, previous)
        parsed.append((action, label, notes, kind))
        previous = kind
    if len(parsed) == 1:
        action, label, notes, _ = parsed[0]
        return action, label, notes
    steps, labels, notes = [], [], []
    for index, (action, label, seg_notes, kind) in enumerate(parsed):
        if index and parsed[index - 1][3] == "open" \
                and kind in ("type", "press", "media", "click"):
            # Give the app/site a moment before typing into it; this
            # is a guess and the preview name says so.
            steps.append(MacroStep(op="delay", ms=300))
            if "wait guessed" not in notes:
                notes.append("wait guessed")
        steps += _action_steps(action)
        labels.append(label)
        notes += [n for n in seg_notes if n not in notes]
    if len(steps) > 64:
        raise ParseError("That sequence is over 64 steps; split it up.")
    return (Action(type="macro", steps=tuple(steps)),
            " then ".join(labels), notes)

# ---------------------------------------------------------------- clauses

def _remap_binding(keys, rhs: str, mode: str = "tap", app: str = ""):
    rhs = rhs.strip(" .!")
    normalised = re.sub(r"\s+", " ", re.sub(r"\bthe\b", " ", rhs.lower())).strip()
    if normalised in SHORTCUTS:
        combo = SHORTCUTS[normalised]
    else:
        combo = _parse_combo(rhs)
    if combo is None:
        raise ParseError(f"“{rhs}” isn't a key I know. Try “caps lock "
                         "becomes esc” or “F9 acts as ctrl+c”.")
    if canonical_keys(combo) == canonical_keys(keys):
        raise ParseError(f"{format_keys(keys)} already is "
                         f"{format_keys(combo)}. Pick a different key, "
                         "or “turn off "
                         f"{format_keys(keys).lower()}” to disable it.")
    if mode == "hold" and all(k in ("ctrl", "alt", "shift", "win")
                              for k in combo):
        raise ParseError("Holding a key to keep a modifier pressed "
                         "isn't in Keyware 2 yet.")
    if mode == "tap" and any(k in ("ctrl", "alt", "shift", "win")
                             for k in keys):
        mode = "chord"
    b = Binding(keys=keys, mode=mode, app=app,
                action=Action(type="key_combo", keys=combo),
                name=f"{format_keys(keys)} → {format_keys(combo)}")
    errors = b.validate()
    if errors:
        raise ParseError("; ".join(errors))
    return b

def _atom_exact(text: str):
    """Whole text is one trigger atom -> keys, else None."""
    text = _strip_bullet(text).strip(" .!")
    atom = _parse_trigger_atom(text, 0)
    if atom and not text[atom[1]:].strip(" .!"):
        return atom[0]
    return None

def _parse_swap(clause: str, app: str):
    m = re.match(r"(?:please\s+)?swap\s+(.+?)\s+(?:and|with)\s+(.+)$",
                 clause, re.I)
    if not m:
        m = re.match(r"(.+?)\s+and\s+(.+?)\s+(?:are\s+)?swapped\s*$",
                     clause, re.I)
    if not m:
        return None
    left, right = _atom_exact(m.group(1)), _atom_exact(m.group(2))
    if left is None or right is None:
        raise ParseError("Swap which two keys? Like “swap caps lock "
                         "and esc”.")
    if left == right:
        raise ParseError(f"Swapping {format_keys(left)} with itself "
                         "does nothing. Name two different keys, like "
                         "“swap caps lock and esc”.")
    return [_remap_binding(left, format_keys(right), app=app),
            _remap_binding(right, format_keys(left), app=app)]

def _parse_remap_prefix(clause: str, app: str):
    m = re.match(r"(?:remap|change|turn)\s+(.+?)\s+(?:to|into)\s+(.+)$",
                 clause, re.I)
    if not m:
        m = re.match(r"make\s+(.+?)\s+act\s+as\s+(.+)$", clause, re.I)
    if not m:
        m = re.match(r"(?:bind|map|set)\s+(.+?)\s+to\s+(.+)$", clause, re.I)
        if m and _parse_combo(m.group(2).strip(" .!")) is None \
                and re.sub(r"\bthe\b", " ", m.group(2).lower()).strip() \
                not in SHORTCUTS:
            return None  # "bind F9 to open YouTube" is a normal binding
    if not m:
        return None
    keys = _atom_exact(m.group(1))
    if keys is None:
        raise ParseError(f"Remap which key? “{m.group(1)}” isn't a key "
                         "I know. Like “remap caps lock to esc”.")
    return [_remap_binding(keys, m.group(2), app=app)]

def _try_leader(clause: str, app: str):
    """'Caps Lock then Y opens YouTube', 'Caps then Y then T …'.
    Returns bindings or None when this is not a leader sentence."""
    mode, pos, triple = _skip_mode_and_filler(clause)
    if triple or mode != "tap":
        return None
    atom = _parse_trigger_atom(clause, pos)
    if atom is None:
        return None
    keys, end = atom
    rest = clause[end:].strip()
    if not re.match(r"then\s+", rest, re.I):
        return None
    rest = re.sub(r"^then\s+", "", rest, flags=re.I)
    leader_keys = []
    while True:
        follow = _parse_trigger_atom(rest, 0)
        if follow is None or len(follow[0]) != 1:
            return None
        follow_keys, follow_end = follow
        after = rest[follow_end:].strip()
        if re.match(r"then\s+", after, re.I):
            leader_keys.append(follow_keys[0])
            rest = re.sub(r"^then\s+", "", after, flags=re.I)
            continue
        if after.startswith("+"):
            leader_keys.append(follow_keys[0])
            rest = after[1:].strip()
            continue
        if not after or not _is_action_start(after):
            return None  # "F9 then enter" is a press, not a leader
        leader_keys.append(follow_keys[0])
        rest = after
        break
    return [_finish_binding(keys, "leader", rest, app,
                            leader_keys=tuple(leader_keys))]

def _finish_binding(keys, mode, rest, app, leader_keys=(), hold_ms=400):
    if any(k in ("ctrl", "alt", "shift", "win") for k in keys):
        if mode == "tap":
            mode = "chord"  # B8 trigger shape: modifiers mean chord
        elif mode == "double_tap":
            raise ParseError("Double-tap needs one ordinary key, not a "
                             "modifier combination. Try “ctrl+shift+k "
                             "opens GitHub”.")
    rest = rest.strip(" .!,")
    rest = re.sub(r"^(?:to|should|will)\s+", "", rest, flags=re.I)
    if not rest:
        raise ParseError(f"What should {format_keys(keys)} do? Like "
                         "“F9 opens YouTube”.")
    # Negation, excluding literal typed/searched content — including
    # a typed segment later in a sequence ("opens YouTube then types
    # don't panic" types those words; audit 2.6 refused it).
    literal = re.match(r"(?:types?|writes?|inserts?|search|googles?|"
                       r"look up|plays?\s+.+\s+on\s+)", rest, re.I)
    if not literal:
        scrubbed = re.sub(
            r"\b(?:then|and)\s+(?:types?|writes?|inserts?)\s+.+?(?="
            r"\bthen\s+(?:press|opens?|locks?|volume|mute|clicks?|"
            r"waits?|copies|pastes)\b|$)", " then types …", rest,
            flags=re.I | re.S)
        _check_negation(scrubbed, rest)
    if mode == "hold":
        dur = re.search(r"\bfor\s+(\d+(?:\.\d+)?)\s*"
                        r"(ms|milliseconds?|seconds?|secs?|s)\b", rest, re.I)
        if dur and not literal:
            value = float(dur.group(1))
            hold_ms = int(value if dur.group(2).lower().startswith("m")
                          else value * 1000)
            rest = (rest[:dur.start()] + rest[dur.end():]).strip(" .")
    scope_app, rest, generic = _extract_scope(rest)
    app = app or scope_app
    m = re.match(r"(?:becomes|acts as|turns into|is)\s+(.+)$", rest, re.I)
    if m and mode != "leader":
        return _remap_binding(keys, m.group(1), mode=mode, app=app)
    action, label, notes = _parse_action(rest)
    if generic and "check app name" not in notes:
        notes.append("check app scope")
    name = label
    for note in notes:
        name = f"{name} ({note})"
    b = Binding(keys=keys, mode=mode, leader_keys=leader_keys,
                action=action, app=app, hold_ms=hold_ms,
                name=name[:80])
    if mode == "hold" and action.type == "key_combo" and all(
            k in ("ctrl", "alt", "shift", "win") for k in action.keys):
        raise ParseError("Holding a key to keep a modifier pressed "
                         "isn't in Keyware 2 yet.")
    errors = b.validate()
    if errors:
        raise ParseError("; ".join(errors))
    return b

def _parse_clause(clause: str, app: str = "") -> list[Binding]:
    clause = _strip_bullet(clause).strip(" .!")
    if not clause:
        return []
    if re.match(r"(?:please\s+)?(?:don't|do not|never)\b", clause, re.I):
        _check_negation(clause, clause)
    # Scope prefix: "in Chrome, F9 opens YouTube". An unknown
    # capitalised/single-word app works here exactly like the
    # trailing form ("... in Obsidian"), with the same check note;
    # it used to error with "No key found".
    m = re.match(r"(?:only\s+)?in\s+([A-Za-z0-9][A-Za-z0-9 ._-]*?)\s*,\s*"
                 r"(.+)$", clause, re.I)
    if m:
        name = m.group(1).strip()
        proc = _scope_proc(name)
        generic = False
        if not proc and re.fullmatch(r"[\w-]+\.exe", name, re.I):
            proc = name.lower()
        if not proc:
            words = name.split()
            if len(words) <= 3 and (len(words) == 1
                                    or any(w[:1].isupper()
                                           for w in words)):
                proc = re.sub(r"[\s_-]+", "", name).lower() + ".exe"
                generic = True
        if proc:
            # The remainder may itself be a batch ("in Chrome, F9 opens
            # YouTube and F10 locks"): the clause splitter could not see
            # past the scope prefix, so split here (audit 2.5 — this used
            # to collapse into one wrong multi-target binding).
            out = []
            for sub in _split_clauses(m.group(2)):
                out += _parse_clause(sub, app=app or proc)
            if generic and not app:
                for b in out:
                    if "(check app scope)" not in b.name:
                        b.name = (b.name + " (check app scope)")[:80]
            return out
    if re.match(r"(?:please\s+)?(?:swap|remap|change|turn|make|bind|"
                r"map|set|disable|switch off)\b", clause, re.I) \
            and not re.search(r"\b(types?|writes?|inserts?|search|"
                              r"googles?|look up)\b", clause, re.I):
        # Trailing scope on these forms: "swap caps lock and esc in
        # Chrome", "remap caps lock to esc in Chrome", "turn off caps
        # lock in Chrome" (audit 2.5 — all used to error).
        scoped_app, scoped_clause, _generic = _extract_scope(clause)
        if scoped_app:
            clause, app = scoped_clause, app or scoped_app
    for parser in (_parse_swap, _parse_remap_prefix):
        found = parser(clause, app)
        if found is not None:
            return found
    m = re.match(r"(?:turn off|disable|switch off)\s+(.+)$", clause, re.I)
    if m:
        keys = _atom_exact(m.group(1))
        if keys is not None:
            return [_finish_binding(keys, "tap", "does nothing", app)]
    leader = _try_leader(clause, app)
    if leader is not None:
        return leader
    mode, pos, triple = _skip_mode_and_filler(clause)
    if triple:
        raise ParseError("Triple-tap isn't in Keyware 2 yet. "
                         "Double-tap works: “double tap F9 opens YouTube”.")
    atom = _parse_trigger_atom(clause, pos)
    if atom is None:
        raise ParseError(f"No key found in “{clause}”. Start with a key — "
                         "“F9 opens YouTube”, “Caps Lock types hello”, "
                         "or “ctrl+shift+k opens GitHub”.")
    keys, end = atom
    triggers = [keys]
    # Shared trigger: "F9 and F10 and F11 open YouTube" -> one each.
    def shared_tail_ok(text: str) -> bool:
        # Iterative: recursion over a pasted trigger list raised
        # RecursionError past ~1000 shared triggers (audit 2.10).
        for _ in range(64):
            text = text.strip(" .!:-")
            if _is_action_start(text) or re.match(
                    r"(becomes|acts as|is|off|disabled|held|hold)\b",
                    text, re.I):
                return True
            sep = re.match(r"(?:,|&|and)\s+", text, re.I)
            if not sep:
                return False
            nxt = _parse_trigger_atom(text, sep.end())
            if nxt is None:
                return False
            text = text[nxt[1]:]
        return False
    while True:
        sep = re.match(r"\s*(?:,|&|and)\s+", clause[end:], re.I)
        if not sep:
            break
        nxt = _parse_trigger_atom(clause, end + sep.end())
        if nxt is None or not shared_tail_ok(clause[nxt[1]:]):
            break
        triggers.append(nxt[0])
        end = nxt[1]
    rest = clause[end:].strip()
    # Mode suffix: "F9 held locks", "F9 double tap opens", "F9 twice …"
    m = re.match(r"(held|hold|holding|long[ -]?press)\b\s*", rest, re.I)
    if m and mode == "tap":
        mode, rest = "hold", rest[m.end():]
    m = re.match(r"(double[ -]?tap|double[ -]?press|twice)\b\s*", rest, re.I)
    if m and mode == "tap":
        mode, rest = "double_tap", rest[m.end():]
    if re.match(r"triple[ -]?(tap|press)\b", rest, re.I):
        raise ParseError("Triple-tap isn't in Keyware 2 yet. "
                         "Double-tap works: “double tap F9 opens YouTube”.")
    rest = re.sub(r"^(?:key|button)\s+(?=[a-z])", "", rest, flags=re.I) \
        if not _is_action_start(rest) else rest
    rest = re.sub(r"^(?::|->|→|=)\s*", "", rest)
    if len(keys) == 1 and keys[0] in ("ctrl", "alt", "shift", "win"):
        raise ParseError(f"{format_keys(keys)} on its own can't be a "
                         "trigger. Add a key, like “ctrl+shift+k opens "
                         "GitHub”.")
    # "F9 and F9 open YouTube" is one binding, not a duplicate pair.
    triggers = list(dict.fromkeys(triggers))
    return [_finish_binding(trigger, mode, rest, app)
            for trigger in triggers]

def parse_sentence_partial(sentence: str):
    """(bindings, errors): good clauses survive a bad one, so the UI
    can preview/save what parsed and show what didn't."""
    if not sentence or not sentence.strip():
        return [], ["Type what the key should do, like “F9 opens YouTube”."]
    if len(sentence) > 4000:
        # Pasted paragraphs made clause splitting quadratic and
        # froze the UI (audit 2.10); a description is one line.
        return [], ["That description is too long; split it into "
                    "shorter batches."]
    bindings, errors = [], []
    for clause in _split_clauses(sentence):
        try:
            bindings += _parse_clause(clause)
        except ParseError as e:
            errors.append(str(e))
    if len(bindings) > MAX_BINDINGS:
        bindings = bindings[:MAX_BINDINGS]
        errors.append(f"Only the first {MAX_BINDINGS} bindings are "
                      "shown; split the rest into another batch.")
    if not bindings and not errors:
        errors.append("Type what the key should do, like “F9 opens YouTube”.")
    return bindings, errors

def parse_sentence(sentence: str) -> list[Binding]:
    bindings, errors = parse_sentence_partial(sentence)
    if errors and not bindings:
        raise ParseError(errors[0])
    if errors:
        raise ParseError("Some parts weren't understood: "
                         + " | ".join(errors))
    return bindings

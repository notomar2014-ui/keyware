"""Optional advanced scripting: a small, bounded line language per binding.

Ported from Keyware 1.x ``engine/script.py`` (see src/docs/TECHNICAL.md,
"Scripts"), adapted to the 2.x core. Safety contract, unchanged from v1:

- The hook never compiles or runs a script. Compilation (validation)
  happens when a binding is saved or loaded (``Binding.validate``) and
  again on the action worker before running.
- Running happens on the action worker, never the hook thread. Pause and
  panic cancel between steps (and during waits).
- A script cannot open a shell, run a command, open a script file,
  download anything, loop without a fixed limit, or wait more than two
  seconds in total. ``do`` is the only way to reach the binding's normal
  action.
- Variables live in the process (the runner owns them); they are never
  written to the config file.

Language (one statement per line, ``#`` comments)::

    if app is chrome.exe / else / end     if app is not chrome.exe
    if profile is Gaming                  if mod ctrl / if not mod ctrl
    if n > 3   if flag   if not flag      (== != >= <= > <)
    repeat 4 / end                        (at most 8, nested at most 4)
    set n = n + 1                         toggle flag
    type "hello"   key a   combo ctrl c   click left
    url https://example.com   app notepad.exe   path C:\\Notes
    media volume_up   media volume_up x3   wait 40
    lock   screenshot   stop   do
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from .models import (BLOCKED_PATH_EXTENSIONS, KNOWN_KEYS, MEDIA_KEYS,
                     MOUSE_BUTTONS, MOUSE_WHEEL, Action, _blocked_extension,
                     canonical_key, canonical_keys)

SCRIPT_MAX_CHARS = 2000
SCRIPT_MAX_LINES = 80
SCRIPT_MAX_LINE = 600
SCRIPT_MAX_STEPS = 128
SCRIPT_MAX_WAIT_MS = 500
SCRIPT_MAX_WAIT_TOTAL_MS = 2000
SCRIPT_MAX_REPEAT = 8
SCRIPT_MAX_DEPTH = 4
SCRIPT_MAX_VARS = 16
SCRIPT_MAX_TEXT = 500
SCRIPT_MAX_MEDIA = 10
SCRIPT_MAX_TYPED_CHARS = 2000
SCRIPT_MAX_OPEN_ACTIONS = 8
SCRIPT_VAR_LIMIT = 1_000_000
SCRIPT_EXAMPLE = ('if app is chrome.exe\n  type "hi"\nelse\n  do\nend')

_RESERVED = frozenset({
    "if", "else", "end", "repeat", "set", "toggle", "type", "combo",
    "key", "click", "url", "app", "path", "media", "wait", "lock",
    "screenshot", "do", "stop", "mod", "not", "profile", "is", "and", "or",
})
_MODS = frozenset({"ctrl", "alt", "shift", "win"})
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,15}")
# One-word shells / system tools a script may never open (v1 list, plus
# OpenConsole). Matched against the file stem, so "cmd", "cmd.exe" and
# "C:\\Windows\\System32\\cmd.exe" are all refused.
_SHELL_STEMS = frozenset({
    "cmd", "powershell", "pwsh", "powershell_ise", "powershell7", "wscript",
    "cscript", "mshta", "rundll32", "regsvr32", "reg", "regedit", "bcdedit",
    "diskpart", "shutdown", "taskkill", "schtasks", "netsh", "certutil",
    "bitsadmin", "wmic", "msiexec", "cipher", "sdelete", "ftp", "tftp",
    "conhost", "openconsole", "wt", "windowsterminal", "terminal", "wsl",
    "ubuntu", "debian", "kali", "winget", "bash", "sh", "python",
    "python3", "py",
})
# App-name aliases for `if app is ...` (v1 appidentity groups): the name
# you type is not always the process name (calc.exe -> CalculatorApp.exe).
_ALIAS_GROUPS = (
    frozenset({"calc", "calculator", "calculatorapp"}),
    frozenset({"mspaint", "paint", "paintstudioview"}),
    frozenset({"wt", "windowsterminal", "terminal"}),
    frozenset({"photos", "microsoftphotos"}),
    frozenset({"systemsettings", "settings", "windowssettings"}),
    frozenset({"xbox", "xboxpcapp", "xboxapp"}),
    frozenset({"snippingtool", "screensketch", "snip"}),
    frozenset({"winstoreapp", "windowsstore", "store"}),
    frozenset({"windowscamera", "camera"}),
    frozenset({"time", "windowsalarms", "clock"}),
    frozenset({"phoneexperiencehost", "yourphone", "phonelink"}),
    frozenset({"videoui", "mediaplayer", "groove"}),
    frozenset({"msteams", "teams", "microsoftteams"}),
    frozenset({"msedge", "microsoftedge", "edge"}),
)
_KEY_ALIASES = {"caps": "caps_lock", "capslock": "caps_lock",
                "printscreen": "print_screen", "prtsc": "print_screen",
                "ins": "insert", "ctl": "ctrl", "super": "win",
                "meta": "win", "pg_up": "page_up", "pg_dn": "page_down"}
_MEDIA_ALIASES = {
    "mute": "volume_mute", "unmute": "volume_mute",
    "volume_mute": "volume_mute", "volume_up": "volume_up",
    "volume up": "volume_up", "louder": "volume_up",
    "volume_down": "volume_down", "volume down": "volume_down",
    "quieter": "volume_down", "media_play_pause": "media_play_pause",
    "play_pause": "media_play_pause", "play/pause": "media_play_pause",
    "play pause": "media_play_pause", "play": "media_play_pause",
    "pause": "media_play_pause", "media_next": "media_next",
    "next": "media_next", "next track": "media_next",
    "media_prev": "media_prev", "prev": "media_prev",
    "previous": "media_prev", "previous track": "media_prev",
    "media_stop": "media_stop", "stop": "media_stop",
}


class ScriptError(ValueError):
    """A script does not compile. Message carries the line number."""


class ScriptLimit(ScriptError):
    """A script tried to run past its step, wait or variable budget."""


class ScriptCancelled(Exception):
    """Pause/panic cancelled the script. Not an error; stay quiet."""


@dataclass(frozen=True)
class ScriptContext:
    """What `if app/profile/mod` sees: a snapshot taken when the binding
    fired (on the hook), so a focus change mid-script cannot flip a
    branch halfway through."""
    app: str = ""               # foreground process, e.g. "chrome.exe"
    profile: str = ""           # live profile name
    mods: frozenset = frozenset()  # modifiers held when it fired

    def __post_init__(self):
        object.__setattr__(self, "app", str(self.app or "").strip().lower())
        object.__setattr__(self, "profile", str(self.profile or ""))
        object.__setattr__(self, "mods",
                           frozenset(m for m in (self.mods or ())
                                     if m in _MODS))


@lru_cache(maxsize=128)
def compile_script(source: str) -> tuple:
    """Compile source to opcodes. Raises ScriptError with a line number."""
    text = (source or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ScriptError("Script is empty.")
    if "\x00" in text:
        raise ScriptError("Script contains a character that cannot be saved.")
    if len(text) > SCRIPT_MAX_CHARS:
        raise ScriptError(f"Scripts are limited to {SCRIPT_MAX_CHARS} characters.")
    lines = text.split("\n")
    if len(lines) > SCRIPT_MAX_LINES:
        raise ScriptError(f"Scripts are limited to {SCRIPT_MAX_LINES} lines.")
    statements = []
    for number, raw in enumerate(lines, 1):
        if len(raw) > SCRIPT_MAX_LINE:
            raise ScriptError(f"Script line {number} is too long.")
        line = _strip_comment(raw).strip()
        if line:
            statements.append((number, *_parse_line(number, line)))
    if not statements:
        raise ScriptError("Add a statement, or clear the script.")
    return tuple(_link(statements))


def validate_script(source: str) -> list[str]:
    """[] when the script compiles (or is empty = no script)."""
    if not (source or "").strip():
        return []
    try:
        compile_script(source)
    except ScriptError as exc:
        return [str(exc)]
    return []


def execute_script(source: str, *, effects, action: Action,
                   ctx: ScriptContext, variables: dict,
                   cancelled=None) -> None:
    """Run a script on the calling (worker) thread.

    ``effects`` supplies the side effects: ``type_text(str)``,
    ``send_keys(tuple)``, ``click(button)``, ``open_action(Action)`` and
    ``sleep(seconds)``. ``cancelled`` is an optional zero-arg callable;
    when it turns true (pause/panic) the script stops between steps and
    ScriptCancelled is raised. Keys are press-and-release through
    ``send_keys``, so a cancelled script never leaves a key held.
    """
    program = compile_script(source)
    _interpret(program, effects=effects, action=action, ctx=ctx,
               variables=variables, cancelled=cancelled or (lambda: False))


# -- parsing -------------------------------------------------------------

def _strip_comment(line: str) -> str:
    quote = False
    index = 0
    while index < len(line):
        char = line[index]
        if quote and char == "\\":
            index += 2  # \" does not end the string; \\ is one escape
            continue
        if char == '"':
            quote = not quote
        elif char == "#" and not quote:
            return line[:index]
        index += 1
    return line


def _parse_line(number: int, line: str) -> tuple:
    parts = line.split(None, 1)  # space or tab separator
    word = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""
    try:
        if word == "if":
            if not rest:
                raise ScriptError("if needs a condition.")
            return ("if", _condition(rest))
        if word == "else":
            if not rest:
                return ("else",)
            if re.match(r"if\s", rest, re.I):
                return ("else_if", _condition(rest[2:].strip()))
            raise ScriptError("else stands on its own line "
                              "(or: else if …).")
        if word == "end":
            if rest:
                raise ScriptError("end stands on its own line.")
            return ("end",)
        if word == "repeat":
            return ("repeat", _count(rest, SCRIPT_MAX_REPEAT, "repeat"))
        if word == "set":
            return ("set", *_assignment(rest))
        if word == "toggle":
            return ("toggle", _varname(rest))
        if word == "type":
            return ("type", _string(rest))
        if word == "combo":
            return ("combo", tuple(_script_keys(rest, several=True)))
        if word == "key":
            return ("key", _script_keys(rest, several=False)[0])
        if word == "click":
            if rest.lower() not in ("left", "right", "middle", "x1", "x2"):
                raise ScriptError("click needs left, right, middle, "
                                  "x1, or x2.")
            return ("click", rest.lower())
        if word == "url":
            return ("url", _script_url(_unquote(rest)))
        if word == "app":
            return ("app", _script_app(_unquote(rest)))
        if word == "path":
            return ("path", _script_path(_unquote(rest)))
        if word == "media":
            return ("media", *_script_media(rest))
        if word == "wait":
            return ("wait", _count(rest, SCRIPT_MAX_WAIT_MS, "wait"))
        if word in ("lock", "screenshot", "do", "stop"):
            if rest:
                raise ScriptError(f"{word} takes nothing after it.")
            return (word,)
        if word in ("run", "exec", "eval", "import", "play", "command",
                    "shell", "python", "powershell", "cmd", "while", "for"):
            raise ScriptError(
                "Scripts cannot run commands, shells, or network lookups, "
                "and repeat is the only loop.")
        raise ScriptError(f"Unknown script line “{line[:80]}”.")
    except ScriptError as exc:
        if str(exc).startswith("Script line"):
            raise
        raise ScriptError(f"Script line {number}: {exc}") from None


def _link(statements: list) -> list:
    """Resolve if/else/repeat/end into jump targets; enforce nesting."""
    program: list[list] = []
    stack: list[tuple] = []

    def emit(op: list) -> int:
        program.append(op)
        return len(program) - 1

    for number, kind, *payload in statements:
        if kind in ("if", "repeat"):
            if len(stack) >= SCRIPT_MAX_DEPTH:
                raise ScriptError(
                    f"Script line {number}: blocks nest at most "
                    f"{SCRIPT_MAX_DEPTH} deep.")
            if kind == "if":
                emit(["if", payload[0], -1])
                # frame: [kind, if-index, else-used, end-jumps]
                stack.append(["if", len(program) - 1, False, []])
            else:
                emit(["repeat", payload[0], -1])
                stack.append(("repeat", len(program) - 1))
        elif kind in ("else", "else_if"):
            if not stack or stack[-1][0] != "if" or stack[-1][2]:
                raise ScriptError(f"Script line {number}: else needs an if.")
            frame = stack[-1]
            jump = emit(["jump", -1])  # taken branch skips to chain end
            frame[3].append(jump)
            program[frame[1]][2] = len(program)  # false branch here
            if kind == "else":
                frame[2] = True
            else:
                # else if: a fresh condition on the false branch; the
                # whole chain still closes with one end.
                emit(["if", payload[0], -1])
                frame[1] = len(program) - 1
        elif kind == "end":
            if not stack:
                raise ScriptError(
                    f"Script line {number}: end without if or repeat.")
            item = stack.pop()
            if item[0] == "if":
                if not item[2]:
                    program[item[1]][2] = len(program)
                for jump in item[3]:
                    program[jump][1] = len(program)
            else:
                emit(["next", item[1]])
                program[item[1]][2] = len(program)
        else:
            emit([kind, *payload])
    if stack:
        raise ScriptError("Script has an unclosed if or repeat. Add end.")
    return [tuple(op) for op in program]


def _condition(text: str) -> tuple:
    match = re.fullmatch(r"app\s+is\s+not\s+(\S+)", text, re.IGNORECASE)
    if match:
        return ("app", False, _exe(match.group(1)))
    match = re.fullmatch(r"app\s+is\s+(\S+)", text, re.IGNORECASE)
    if match:
        return ("app", True, _exe(match.group(1)))
    match = re.fullmatch(r"profile\s+is\s+(.+)", text, re.IGNORECASE)
    if match:
        name = " ".join(match.group(1).split())
        if not name or len(name) > 40:
            raise ScriptError("Name the profile, up to 40 characters.")
        return ("profile", name.casefold())
    match = re.fullmatch(r"not\s+mod\s+(ctrl|alt|shift|win)", text, re.IGNORECASE)
    if match:
        return ("mod", False, match.group(1).lower())
    match = re.fullmatch(r"mod\s+(ctrl|alt|shift|win)", text, re.IGNORECASE)
    if match:
        return ("mod", True, match.group(1).lower())
    match = re.fullmatch(
        r"([A-Za-z_][A-Za-z0-9_]{0,15})\s*(==|!=|>=|<=|>|<)\s*(-?\d+)", text)
    if match:
        return ("cmp", _varname(match.group(1)), match.group(2),
                _clamp_literal(match.group(3)))
    match = re.fullmatch(r"not\s+([A-Za-z_][A-Za-z0-9_]{0,15})", text, re.IGNORECASE)
    if match:
        return ("not", _varname(match.group(1)))
    match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]{0,15})", text)
    if match:
        return ("var", _varname(match.group(1)))
    raise ScriptError(
        "Condition not understood. Try: app is chrome.exe, "
        "profile is Gaming, mod ctrl, n > 1.")


def _assignment(text: str) -> tuple:
    match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]{0,15})\s*=\s*(.+)",
                         text.strip())
    if not match:
        raise ScriptError("set looks like: set n = n + 1")
    name, expr = _varname(match.group(1)), match.group(2).strip()
    if re.fullmatch(r"-?\d+", expr):
        return name, ("num", _clamp_literal(expr))
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,15}", expr):
        return name, ("var", _varname(expr))
    math = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]{0,15})\s*([+-])\s*(\d+)", expr)
    if math:
        return name, ("add", _varname(math.group(1)),
                      _clamp_literal(math.group(3))
                      * (1 if math.group(2) == "+" else -1))
    raise ScriptError(
        "set can copy a number or a name, or add or subtract a number.")


def _varname(text: str) -> str:
    name = (text or "").strip()
    if not _NAME.fullmatch(name) or name.lower() in _RESERVED:
        raise ScriptError(f"“{name or '?'}” cannot be a variable name.")
    return name


def _clamp_literal(text: str) -> int:
    value = int(text)
    if abs(value) > SCRIPT_VAR_LIMIT:
        raise ScriptError(f"Numbers must stay within ±{SCRIPT_VAR_LIMIT}.")
    return value


def _count(text: str, limit: int, what: str) -> int:
    if not re.fullmatch(r"\d+", (text or "").strip()):
        raise ScriptError(f"{what} needs a whole number.")
    value = int(text.strip())
    if value > limit:
        raise ScriptError(f"{what} cannot be more than {limit}.")
    return value


def _string(text: str) -> str:
    if not text.startswith('"'):
        raise ScriptError('type needs quotes: type "hello".')
    out: list[str] = []
    index = 1
    while index < len(text):
        char = text[index]
        if char == "\\" and index + 1 < len(text):
            out.append(text[index + 1])  # \" and \\ (any escaped char is literal)
            index += 2
            continue
        if char == '"':
            if text[index + 1:].strip():
                raise ScriptError("type has extra text after the quotes.")
            value = "".join(out)
            if len(value) > SCRIPT_MAX_TEXT:
                raise ScriptError(
                    f"type is limited to {SCRIPT_MAX_TEXT} characters.")
            if any(ord(c) < 32 and c != "\t" for c in value):
                raise ScriptError("type cannot contain control characters.")
            return value
        out.append(char)
        index += 1
    raise ScriptError("type is missing its closing quote.")


def _unquote(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        return text[1:-1]
    return text


def _app_stem(name: str) -> str:
    """Compact file stem: no directory/quotes/.exe, letters+digits only,
    trailing dots/spaces (which Windows strips) removed first."""
    leaf = re.split(r"[\\/]", str(name or "").strip().strip('"')
                    .rstrip("\\/"))[-1]
    leaf = leaf.split(":", 1)[0].rstrip(". ").lower()
    if leaf.endswith(".exe"):
        leaf = leaf[:-4].rstrip(". ")
    return re.sub(r"[^a-z0-9_]", "", leaf)


def _exe(token: str) -> str:
    name = _unquote(token).strip().lower()
    name = re.split(r"[\\/]", name)[-1]
    if name and "." not in name:
        name += ".exe"
    if not re.fullmatch(r"[^<>:\"/\\|?*\x00-\x1f]{1,60}\.exe", name or ""):
        raise ScriptError("Name an app like chrome.exe.")
    return name


def _check_target(text: str, what: str) -> str:
    text = (text or "").strip().strip('"')
    if not text:
        raise ScriptError(f"{what} needs a target.")
    if text.startswith("\\\\"):
        raise ScriptError(f"{what} cannot be a network (UNC) target.")
    if len(text) > 1000:
        raise ScriptError(f"{what} target is too long.")
    if "\x00" in text or any(c in text for c in "\n\r|&<>^"):
        raise ScriptError(f"{what} cannot contain shell characters.")
    # A colon is only a drive letter (C:\...). Anything else is a protocol
    # URI (ms-settings:, javascript:) or an NTFS stream (file.bat:x),
    # neither of which a script may hand to the shell association.
    if ":" in text and not re.match(r"^[A-Za-z]:[\\/]", text):
        raise ScriptError(f"{what} cannot be a protocol link or stream.")
    if ":" in text[2:]:
        # "C:\\notes.txt:stream" — the drive colon is fine, a second
        # colon is an NTFS alternate data stream (audit 2.5).
        raise ScriptError(f"{what} cannot be a protocol link or stream.")
    if re.search(r"\.exe\s+\S", text, re.I):
        raise ScriptError("App arguments are not supported; name just "
                          "the program, like notepad.exe.")
    return text


def _script_url(text: str) -> str:
    url = (text or "").strip()
    if len(url) > 1000:
        raise ScriptError("url is too long.")
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise ScriptError("url must start with http:// or https://.")
    # Same host/port check as a normal open_url action, so a script
    # URL that would fail at press time fails at save time instead.
    if Action(type="open_url", target=url).validate():
        raise ScriptError("url needs a host like example.com and no spaces.")
    return url


def _script_app(text: str) -> str:
    app = _check_target(text, "app")
    # calc.exe is the point of `app`; every other code-running extension
    # (including .lnk shortcuts, which can carry arguments) is refused,
    # disguises included ("run.bat.", "run.bat:stream") via models' check.
    if _blocked_extension(app) in BLOCKED_PATH_EXTENSIONS - {".exe"}:
        raise ScriptError("Scripts cannot open a shell, a script, or a system tool.")
    if _app_stem(app) in _SHELL_STEMS:
        raise ScriptError("Scripts cannot open a shell, a script, or a system tool.")
    return app


def _script_path(text: str) -> str:
    path = _check_target(text, "path")
    if "://" in path:
        raise ScriptError("That is a web address. Use url.")
    if any(c in path for c in "*?"):
        raise ScriptError("path cannot contain wildcards.")
    if _blocked_extension(path) in BLOCKED_PATH_EXTENSIONS:
        raise ScriptError(
            "Scripts cannot open programs or script files with path. "
            "Use app for a program.")
    return path


def _script_keys(text: str, *, several: bool) -> list:
    raw = [p for p in text.replace("+", " ").split() if p]
    if not raw:
        raise ScriptError("Name a key.")
    if not several and len(raw) != 1:
        raise ScriptError("key takes one key. Use combo for several.")
    if len(raw) > 6:
        raise ScriptError("combo is limited to 6 keys.")
    names = []
    for item in raw:
        name = _KEY_ALIASES.get(item.lower(), canonical_key(item))
        if name not in KNOWN_KEYS:
            raise ScriptError(f"Unknown key '{item}'.")
        if name in MOUSE_BUTTONS or name in MOUSE_WHEEL or name == "copilot":
            raise ScriptError(
                f"{item} can be a trigger, but a script cannot send it. "
                "Use click for mouse buttons.")
        if name not in names:
            names.append(name)
    keys = list(canonical_keys(names))
    if tuple(keys) == ("ctrl", "alt", "delete"):
        raise ScriptError("Ctrl+Alt+Delete cannot be sent by any app; "
                          "Windows reserves it.")
    return keys


def _script_media(text: str) -> tuple:
    body = " ".join((text or "").strip().lower().split())
    count = 1
    match = re.search(r"\s*[x×*]\s*(\d{1,3})$", body)
    if not match:
        match = re.search(r"\s+(\d{1,3})$", body)
    if match:
        count = int(match.group(1))
        body = body[:match.start()].strip()
    name = _MEDIA_ALIASES.get(body) or _MEDIA_ALIASES.get(body.replace("_", " "))
    if name is None or name not in MEDIA_KEYS:
        raise ScriptError(
            "media needs a name such as volume_up, mute, or next.")
    if not 1 <= count <= SCRIPT_MAX_MEDIA:
        raise ScriptError(
            f"A script can press a media key at most {SCRIPT_MAX_MEDIA} times.")
    return name, count


# -- running -------------------------------------------------------------

def _interpret(program, *, effects, action, ctx, variables, cancelled):
    pc = steps = waited = typed = opened = 0

    def open_budgeted(act):
        nonlocal opened
        opened += 1
        if opened > SCRIPT_MAX_OPEN_ACTIONS:
            raise ScriptLimit(
                f"Script stopped after {SCRIPT_MAX_OPEN_ACTIONS} "
                "open actions.")
        effects.open_action(act)
    frames: list[list[int]] = []  # repeat counters, innermost last
    while pc < len(program):
        if cancelled():
            raise ScriptCancelled()
        steps += 1
        if steps > SCRIPT_MAX_STEPS:
            raise ScriptLimit(f"Script stopped after {SCRIPT_MAX_STEPS} steps.")
        op = program[pc]
        kind = op[0]
        if kind == "if":
            pc = pc + 1 if _truth(op[1], ctx, variables) else op[2]
            continue
        if kind == "jump":
            pc = op[1]
            continue
        if kind == "repeat":
            if op[1] <= 0:
                pc = op[2]
                continue
            frames.append([op[1]])
            pc += 1
            continue
        if kind == "next":
            frames[-1][0] -= 1
            if frames[-1][0] > 0:
                pc = op[1] + 1
            else:
                frames.pop()
                pc += 1
            continue
        if kind == "set":
            _assign(variables, op[1], op[2])
        elif kind == "toggle":
            _assign(variables, op[1],
                    ("num", 0 if variables.get(op[1], 0) else 1))
        elif kind == "type":
            typed += len(op[1])
            if typed > SCRIPT_MAX_TYPED_CHARS:
                raise ScriptLimit(
                    f"Script typing is limited to "
                    f"{SCRIPT_MAX_TYPED_CHARS} characters in total.")
            effects.type_text(op[1])
        elif kind in ("combo", "key"):
            effects.send_keys(tuple(op[1]) if kind == "combo" else (op[1],))
        elif kind == "click":
            effects.click(op[1])
        elif kind == "url":
            open_budgeted(Action(type="open_url", target=op[1]))
        elif kind == "app":
            open_budgeted(Action(type="open_app", target=op[1]))
        elif kind == "path":
            open_budgeted(Action(type="open_path", target=op[1]))
        elif kind == "media":
            for _ in range(op[2]):
                if cancelled():
                    raise ScriptCancelled()
                effects.open_action(Action(type="media", target=op[1]))
        elif kind == "wait":
            if waited + op[1] > SCRIPT_MAX_WAIT_TOTAL_MS:
                raise ScriptLimit(
                    f"Script waits are limited to "
                    f"{SCRIPT_MAX_WAIT_TOTAL_MS} ms in total.")
            waited += op[1]
            _sleep_cancellable(effects, op[1], cancelled)
        elif kind == "lock":
            open_budgeted(Action(type="lock_screen"))
        elif kind == "screenshot":
            open_budgeted(Action(type="screenshot"))
        elif kind == "do":
            open_budgeted(action)
        elif kind == "stop":
            return
        else:  # pragma: no cover - compile only emits known ops
            raise ScriptError(f"Unknown script step '{kind}'.")
        pc += 1


def _sleep_cancellable(effects, ms: int, cancelled) -> None:
    """Sleep in small slices so pause/panic lands within ~25 ms."""
    remaining = ms / 1000
    while remaining > 0:
        if cancelled():
            raise ScriptCancelled()
        chunk = min(remaining, 0.025)
        effects.sleep(chunk)
        remaining -= chunk
    if cancelled():
        raise ScriptCancelled()


def _assign(variables: dict, name: str, expr: tuple) -> None:
    if name not in variables and len(variables) >= SCRIPT_MAX_VARS:
        raise ScriptLimit(f"Scripts can use {SCRIPT_MAX_VARS} variables.")
    if expr[0] == "num":
        value = int(expr[1])
    elif expr[0] == "var":
        value = int(variables.get(expr[1], 0))
    else:  # add
        value = int(variables.get(expr[1], 0)) + int(expr[2])
    variables[name] = max(-SCRIPT_VAR_LIMIT, min(SCRIPT_VAR_LIMIT, value))


def _apps_match(expected: str, actual: str) -> bool:
    """calc.exe matches CalculatorApp.exe; case and .exe are ignored.
    ApplicationFrameHost is a host for many apps, never a match itself
    unless named exactly."""
    left, right = _app_stem(expected), _app_stem(actual)
    if not left or not right:
        return False
    if left == right:
        return True
    return any(left in group and right in group for group in _ALIAS_GROUPS)


def _truth(cond: tuple, ctx: ScriptContext, variables: dict) -> bool:
    kind = cond[0]
    if kind == "app":
        return _apps_match(cond[2], ctx.app) is cond[1]
    if kind == "profile":
        return ctx.profile.casefold() == cond[1]
    if kind == "mod":
        return (cond[2] in ctx.mods) is cond[1]
    if kind == "var":
        return variables.get(cond[1], 0) != 0
    if kind == "not":
        return variables.get(cond[1], 0) == 0
    if kind == "cmp":
        left, op, right = variables.get(cond[1], 0), cond[2], cond[3]
        return {"==": left == right, "!=": left != right, ">": left > right,
                "<": left < right, ">=": left >= right,
                "<=": left <= right}[op]
    return False

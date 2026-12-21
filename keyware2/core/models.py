"""Keyware 2 core models: plain data + validation, no I/O, no GUI."""
from __future__ import annotations
import re, uuid
from dataclasses import dataclass, field, asdict
from typing import Any

SCHEMA_VERSION = 2
# Import/hand-edit caps (audit B9): generous for a human config, small
# enough that validation, conflict checks and the hook stay fast even
# for a hostile or accidental mega-config.
MAX_PROFILES = 50
MAX_BINDINGS_PER_PROFILE = 500
MAX_TOTAL_BINDINGS = 5000
MAX_APPS_PER_PROFILE = 50
MAX_APP_LENGTH = 128        # process-name scope, e.g. "chrome.exe"
MAX_LEADER_KEYS = 8         # follow-up sequence length
PANIC_KEYS = ("ctrl", "alt", "shift", "esc")
DEFAULT_PAUSE_HOTKEY = ("ctrl", "alt", "f12")
MODIFIERS = frozenset({"ctrl", "alt", "shift", "win"})
TRIGGER_MODES = ("tap", "hold", "double_tap", "chord", "leader")
ACTION_TYPES = ("open_url", "open_app", "open_path", "type_text", "key_combo",
                "macro", "media", "lock_screen", "screenshot", "none")
MEDIA_KEYS = ("volume_mute", "volume_up", "volume_down", "media_play_pause",
              "media_next", "media_prev", "media_stop")
MOUSE_BUTTONS = ("mouse_left", "mouse_right", "mouse_middle", "mouse_x1", "mouse_x2")
MOUSE_WHEEL = ("mouse_wheel_up", "mouse_wheel_down")  # instant notch events, never held
BLOCKED_PATH_EXTENSIONS = frozenset({".exe", ".bat", ".cmd", ".ps1", ".psm1",
    ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".msi", ".scr", ".hta",
    ".reg", ".lnk", ".url", ".scf", ".jar", ".com", ".cpl", ".msc",
    ".py", ".pyw", ".sh", ".rb", ".pl", ".php",
    ".msix", ".msixbundle", ".appx", ".appxbundle", ".application",
    ".pif", ".library-ms", ".html", ".htm", ".svg", ".msp", ".inf",
    ".gadget", ".ws", ".wsh", ".sct", ".chm"})
# Every key name the Windows hook can emit / SendInput can send. A typo'd
# trigger ("banana", "f99") used to validate fine and then never fire.
KNOWN_KEYS = frozenset(
    {"ctrl", "alt", "shift", "win", "esc", "tab", "enter", "space",
     "backspace", "delete", "insert", "home", "end", "page_up", "page_down",
     "left", "right", "up", "down", "caps_lock", "num_lock", "scroll_lock",
     "print_screen", "pause", "menu", "copilot",
     "semicolon", "equals", "comma", "minus", "period", "slash", "backtick",
     "bracket_left", "backslash", "bracket_right", "quote",
     "numpad_multiply", "numpad_add", "numpad_subtract", "numpad_decimal",
     "numpad_divide"}
    | {chr(c) for c in range(ord("a"), ord("z") + 1)}
    | {str(n) for n in range(10)}
    | {f"f{i}" for i in range(1, 25)}
    | {f"numpad{n}" for n in range(10)}
    | set(MEDIA_KEYS) | set(MOUSE_BUTTONS) | set(MOUSE_WHEEL))

# Schemes an open target may never use (audit 2.5): an imported config
# must not turn a key press into script execution or a local-file URL.
# Benign app protocols (ms-settings:, shell:, spotify:) stay allowed —
# the parser and folder shortcuts rely on them.
_BLOCKED_SCHEMES = ("javascript:", "vbscript:", "data:", "file:",
                    "ms-msdt:", "search-ms:", "ms-officecmd:")
# Protocol targets are allowlisted (audit 2.10): a denylist missed
# Office URI handlers etc.  Only schemes the parser/UI legitimately
# produce stay openable from a binding.
_ALLOWED_SCHEMES = ("ms-settings:", "shell:", "spotify:", "steam:",
                    "mailto:", "tel:", "ms-windows-store:")
CAD_KEYS = ("ctrl", "alt", "delete")  # secure attention sequence

def _target_problem(target: str) -> str:
    """Why an open_app/open_path/macro-app target is refused, or ""."""
    t = (target or "").strip()
    if any(ord(c) < 32 for c in t):
        return "Target cannot contain control characters"
    low = t.lower()
    if low.startswith(_BLOCKED_SCHEMES):
        return "That link type cannot be opened by Keyware"
    if t.startswith("\\\\"):
        return "Network (UNC) targets cannot be opened by Keyware"
    scheme = re.match(r"^([a-z][a-z0-9+.-]*):", low)
    if scheme and not re.match(r"^[a-z]:[\\/]", low):
        if not low.startswith(_ALLOWED_SCHEMES):
            return "That link type cannot be opened by Keyware"
    elif ":" in t[2:]:
        # NTFS alternate data stream: notes.txt:evil.bat (audit 2.10)
        return "That target cannot be opened by Keyware"
    # os.startfile/ShellExecute takes a file, not a command line:
    # "cmd.exe /c calc" would only fail at press time, so refuse it
    # at save time with a clear message instead.
    if re.search(r"\.exe\s+\S", t, re.I):
        return ("App arguments are not supported; name just the "
                "program, like calc.exe")
    return ""

def _url_is_valid(url: str) -> bool:
    """Open-URL shape shared by Action, macro url steps and scripts,
    so a target refused at press time is refused at save time.
    Accepts userinfo and IPv6 hosts; refuses empty host labels
    ("https://.example.com", "https://example..com") and ports
    outside 1-65535, which browsers reject anyway."""
    url = (url or "").strip()
    if not re.match(r"^(https?://|www\.)", url, re.I) \
            or any(c.isspace() or c == "\\" or ord(c) < 32 for c in url):
        return False
    rest = re.sub(r"^https?://", "", url, flags=re.I)
    authority = re.split(r"[/?#]", rest)[0]
    if "@" in authority:  # userinfo
        userinfo, authority = authority.rsplit("@", 1)
        if not userinfo:
            return False
    if authority.startswith("["):  # IPv6 literal
        match = re.fullmatch(r"\[([0-9a-fA-F:]+)\](?::(\d+))?", authority)
        return bool(match and ":" in match.group(1)
                    and (match.group(2) is None
                         or (len(match.group(2)) <= 5
                             and 1 <= int(match.group(2)) <= 65535)))
    host, colon, port = authority.rpartition(":")
    if colon:
        if not port.isdigit() or len(port) > 5 or not 1 <= int(port) <= 65535:
            return False
    else:
        host = authority
    host = host.rstrip(".").lower()
    if host == "localhost":
        return True
    labels = host.split(".")
    return len(labels) >= 2 and all(
        re.fullmatch(r"[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?", label)
        for label in labels)

def _blocked_extension(target: str) -> str:
    """Extension of a path, ignoring the disguises Windows ignores too:
    trailing spaces/dots/slashes ("run.bat ", "run.bat.", "run.bat/")
    and NTFS alternate-data-stream suffixes ("run.bat:stream")."""
    t = (target or "").strip().strip('"').rstrip(". /\\")
    leaf = re.split(r"[\\/]", t)[-1].split(":", 1)[0].rstrip(". ")
    return "." + leaf.rsplit(".", 1)[-1].lower() if "." in leaf else ""

def _safe_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        # OverflowError: JSON 1e999 parses to inf; int(inf) raises it
        # and used to quarantine the whole config (audit 2.6).
        return default

def _safe_bool(value, default: bool = True) -> bool:
    """Coerce hand-edited JSON booleans: "false"/"no"/0 must not be
    truthy just because they are non-empty strings."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "yes", "on", "1"):
            return True
        if low in ("false", "no", "off", "0", ""):
            return False
    return default

def _process_name(app: str) -> str:
    """Normalise an app scope to a process name: "Chrome" -> "chrome.exe"
    (the foreground check compares against e.g. "chrome.exe", so a bare
    name would silently never match)."""
    a = str(app or "").strip().lower()
    a = re.split(r"[\\/]", a)[-1]  # full path -> process basename
    if a and "." not in a:
        a += ".exe"
    return a
_ALIASES = {"control": "ctrl", "option": "alt", "cmd": "win", "command": "win",
            "windows": "win", "escape": "esc", "return": "enter", "del": "delete",
            "pgup": "page_up", "pgdn": "page_down", "spacebar": "space"}
_KEY_RE = re.compile(r"^[a-z0-9_]{1,24}$")

def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"

def canonical_key(key: str) -> str:
    k = str(key).strip().lower().replace(" ", "_").replace("-", "_")
    return _ALIASES.get(k, k)

def canonical_keys(keys) -> tuple[str, ...]:
    if isinstance(keys, str):
        keys = (keys,)
    elif isinstance(keys, dict):
        keys = ()
    else:
        try:
            keys = tuple(keys)
        except TypeError:
            keys = ()
    out: list[str] = []
    for k in keys or ():
        c = canonical_key(k)
        if c and c not in out:
            out.append(c)
    # modifiers first, stable order, then the rest
    order = ["ctrl", "alt", "shift", "win"]
    return tuple(sorted(out, key=lambda k: (order.index(k) if k in order else 9, k)))

def format_keys(keys) -> str:
    names = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win",
             "esc": "Esc", "page_up": "Page Up", "page_down": "Page Down",
             "caps_lock": "Caps Lock", "mouse_left": "Mouse Left",
             "mouse_right": "Mouse Right", "mouse_middle": "Mouse Middle",
             "mouse_x1": "Mouse X1", "mouse_x2": "Mouse X2",
             "mouse_wheel_up": "Mouse Wheel Up",
             "mouse_wheel_down": "Mouse Wheel Down"}
    return " + ".join(names.get(k, k.replace("_", " ").title()) for k in canonical_keys(keys))

@dataclass
class MacroStep:
    op: str  # key|combo|text|delay|mouse|url|app|media
    key: str = ""
    keys: tuple[str, ...] = ()
    text: str = ""
    ms: int = 0
    button: str = "left"
    target: str = ""
    def __post_init__(self):
        # Normalise however the step was built (editor, parser,
        # migration, hand-edited JSON): "KEY Caps Lock" is a key step.
        self.op = str(self.op or "").strip().lower()
        self.key = canonical_key(self.key or "")
        self.keys = canonical_keys(self.keys)
        self.button = str(self.button or "left").strip().lower()
        self.target = str(self.target or "").strip()
        self.text = "" if self.text is None else str(self.text)
        self.ms = _safe_int(self.ms, 0)
    def validate(self) -> list[str]:
        if self.op not in ("key", "combo", "text", "delay", "mouse", "url", "app", "media"):
            return [f"Unknown macro step: {self.op}"]
        if self.op == "delay" and not (0 <= self.ms <= 10_000):
            return ["Macro delay must be 0-10 seconds"]
        if self.op == "text" and not self.text:
            # Execution types `text`; a target-only text step would
            # validate, type nothing, and not round-trip in the editor.
            return ["Macro text step is empty"]
        if self.op in ("url", "app") and not (self.text or self.target):
            return [f"Macro {self.op} step is empty"]
        if len(self.text) > 5000 or len(self.target) > 1000:
            return ["Macro step text/target is too long"]
        if self.op == "key" and (self.key not in KNOWN_KEYS
                                 or self.key in MOUSE_BUTTONS
                                 or self.key in MOUSE_WHEEL
                                 or self.key == "copilot"):
            return [f"Macro key cannot be sent: {self.key or '(empty)'} "
                    "(use a click step for mouse buttons)"]
        if self.op == "combo":
            bad = [k for k in self.keys if k not in KNOWN_KEYS
                   or k in MOUSE_BUTTONS or k in MOUSE_WHEEL
                   or k == "copilot"]
            if bad or not self.keys:
                return [f"Macro combo key cannot be sent: "
                        f"{bad[0] if bad else '(empty)'}"]
            if canonical_keys(self.keys) == CAD_KEYS:
                return ["Ctrl+Alt+Delete cannot be sent by any app; "
                        "Windows reserves it"]
        if self.op == "mouse" and self.button not in ("left", "right", "middle", "x1", "x2"):
            return [f"Unknown mouse button: {self.button}"]
        if self.op == "url" and not _url_is_valid(self.target or self.text):
            return ["Macro URL must look like https://example.com "
                    "(no spaces)"]
        if self.op == "app" and _blocked_extension(self.target or self.text) \
                in BLOCKED_PATH_EXTENSIONS - {".exe"}:
            # calc.exe is the point of an app step; run.bat is not.
            return ["That file type runs code and cannot be opened"]
        if self.op == "app":
            problem = _target_problem(self.target or self.text)
            if problem:
                return [problem]
        if self.op == "media" and self.target not in MEDIA_KEYS:
            return ["Unknown media action"]
        return []
    def to_dict(self): d = asdict(self); d["keys"] = list(self.keys); return d
    @classmethod
    def from_dict(cls, d):
        # A junk step (123, null) becomes an unknown-op step that
        # validation reports, instead of crashing the whole load.
        d = dict(d) if isinstance(d, dict) else {}
        d.setdefault("op", "")
        d["keys"] = canonical_keys(d.get("keys"))
        d["key"] = canonical_key(d.get("key") or "")
        d["ms"] = _safe_int(d.get("ms"), 0)
        for f in ("op", "text", "button", "target"):
            if f in d and not isinstance(d[f], str):
                d[f] = str(d[f])
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})

@dataclass
class Action:
    type: str = "none"
    target: str = ""          # url / app / path / media key
    text: str = ""            # type_text
    keys: tuple[str, ...] = ()  # key_combo
    steps: tuple[MacroStep, ...] = ()
    def __post_init__(self):
        # Canonicalise however the action was built: the editor's
        # "control+caps lock" is Ctrl+Caps Lock, not an unknown-key
        # error, and duplicate keys press once (audit 2.6). Typed
        # text is NOT stripped — its spaces are the point.
        self.type = str(self.type or "none").strip().lower()
        self.target = str(self.target or "").strip()
        self.text = "" if self.text is None else str(self.text)
        self.keys = canonical_keys(self.keys)
        self.steps = tuple(self.steps or ())
    def validate(self) -> list[str]:
        errs = []
        if self.type not in ACTION_TYPES:
            errs.append(f"Unknown action: {self.type}")
        if self.type in ("open_url", "open_app", "open_path") and not self.target.strip():
            errs.append("Action target is empty")
        if self.type in ("open_app", "open_path"):
            problem = _target_problem(self.target)
            if problem:
                errs.append(problem)
        if self.type == "open_url" and not _url_is_valid(self.target):
            errs.append("URL must look like https://example.com or www.example.com")
        if self.type == "open_path" and _blocked_extension(self.target) \
                in BLOCKED_PATH_EXTENSIONS:
            errs.append("That file type runs code; use Open app instead")
        if self.type == "open_app" and _blocked_extension(self.target) \
                in BLOCKED_PATH_EXTENSIONS - {".exe"}:
            # calc.exe is the point of Open app; run.bat is not.
            errs.append("That file type runs code and cannot be opened")
        if self.type == "type_text" and not self.text:
            errs.append("Text to type is empty")
        if len(self.text) > 5000:
            errs.append("Text to type is limited to 5000 characters")
        if len(self.target) > 1000:
            errs.append("Action target is too long")
        if self.type == "key_combo":
            if not self.keys:
                errs.append("Key combo is empty")
            bad = [k for k in self.keys if k not in KNOWN_KEYS
                   or k in MOUSE_BUTTONS or k in MOUSE_WHEEL
                   or k == "copilot"]
            if bad:
                errs.append(f"Key cannot be sent in a combo: {bad[0]}")
            if canonical_keys(self.keys) == CAD_KEYS:
                errs.append("Ctrl+Alt+Delete cannot be sent by any "
                            "app; Windows reserves it")
        if self.type == "media" and self.target not in MEDIA_KEYS:
            errs.append("Unknown media action")
        if self.type == "macro":
            if not self.steps: errs.append("Macro has no steps")
            if len(self.steps) > 64: errs.append("Macro is limited to 64 steps")
            if sum(s.ms for s in self.steps if s.op == "delay") > 60_000:
                errs.append("Macro delays add up to more than 60 seconds")
            for s in self.steps: errs += s.validate()
        return errs
    def describe(self) -> str:
        return {"open_url": f"Open {self.target}", "open_app": f"Open {self.target}",
                "open_path": f"Open {self.target}", "type_text": "Type “" + self.text[:40]
                             + ("…”" if len(self.text) > 40 else "”"),
                "key_combo": f"Press {format_keys(self.keys)}",
                "macro": f"Macro ({len(self.steps)} steps)",
                "media": self.target.replace("_", " ").title(),
                "lock_screen": "Lock PC", "screenshot": "Screenshot",
                "none": "Do nothing (swallow key)"}.get(self.type, self.type)
    def to_dict(self):
        d = asdict(self); d["keys"] = list(self.keys)
        d["steps"] = [s.to_dict() for s in self.steps]; return d
    @classmethod
    def from_dict(cls, d):
        d = dict(d) if isinstance(d, dict) else {}
        d["keys"] = canonical_keys(d.get("keys"))
        steps = d.get("steps") if isinstance(d.get("steps"), (list, tuple)) else ()
        d["steps"] = tuple(MacroStep.from_dict(s) for s in steps)
        for f in ("type", "target", "text"):
            if f in d and not isinstance(d[f], str):
                d[f] = str(d[f])
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})

@dataclass
class Binding:
    keys: tuple[str, ...] = ()
    action: Action = field(default_factory=Action)
    mode: str = "tap"               # tap|hold|double_tap|chord|leader
    hold_ms: int = 400
    tap_action: Action | None = None  # optional separate tap for hold bindings
    leader_keys: tuple[str, ...] = () # sequence after leader key
    app: str = ""                   # process name scope, "" = everywhere
    enabled: bool = True
    name: str = ""
    script: str = ""                # optional advanced script (core/script.py);
                                    # "" = run the action directly, `do` in a
                                    # script runs it instead
    id: str = field(default_factory=lambda: new_id("bind"))
    def __post_init__(self):
        self.keys = canonical_keys(self.keys)
        # Leader keys are a sequence ("Caps then Y then T"): keep the
        # order the user wrote, only canonicalise + dedupe repeats.
        # A bare string is one key ("caps_lock"), not its letters.
        if isinstance(self.leader_keys, str):
            self.leader_keys = (self.leader_keys,)
        seen: list[str] = []
        for k in self.leader_keys or ():
            c = canonical_key(k)
            if c and (not seen or seen[-1] != c):
                seen.append(c)
        self.leader_keys = tuple(seen)
        self.app = _process_name(self.app)
        self.hold_ms = _safe_int(self.hold_ms, 400)
        self.name = str(self.name or "")
        # Normalise line endings + trim; a non-string script from a
        # hand-edited config becomes text and then fails compile
        # validation visibly instead of being silently dropped.
        self.script = ("" if self.script is None else str(self.script)
                       ).replace("\r\n", "\n").replace("\r", "\n").strip()
        self.enabled = _safe_bool(self.enabled, True)
        self.mode = str(self.mode or "tap").strip().lower()
    @property
    def trigger_label(self) -> str:
        base = format_keys(self.keys)
        if self.mode == "hold": return f"Hold {base}"
        if self.mode == "double_tap": return f"Double-tap {base}"
        if self.mode == "leader":
            seq = " then ".join(format_keys((k,)) for k in self.leader_keys)
            return f"{base} then {seq}"
        return base
    def validate(self) -> list[str]:
        errs = []
        if not self.keys: errs.append("No trigger key chosen")
        for k in self.keys + self.leader_keys:
            if not _KEY_RE.match(k) or k not in KNOWN_KEYS:
                errs.append(f"Unknown key: {k} (try f9, caps_lock, ctrl+shift+k)")
        if self.mode not in TRIGGER_MODES: errs.append(f"Unknown trigger mode: {self.mode}")
        # Trigger shape (audit B8): a modifier alone can never be a
        # trigger (swallowing Win/Ctrl breaks every chord built on it),
        # and two ordinary keys are not a tap. Hold keeps v2's chord
        # support (Ctrl+F9 held), so hold = modifiers + one real key;
        # chord must have at least one modifier.
        mods = [k for k in self.keys if k in MODIFIERS]
        plain = [k for k in self.keys if k not in MODIFIERS]
        if self.keys and self.mode in ("tap", "double_tap", "leader"):
            if mods or len(plain) != 1:
                errs.append(
                    f"{self.mode.replace('_', '-')} trigger must be exactly "
                    "one non-modifier key (e.g. f9, caps_lock, mouse_x1); "
                    "use chord mode for Ctrl/Alt/Shift/Win combinations")
        elif self.keys and self.mode == "chord":
            if not mods or len(plain) != 1:
                errs.append("Chord trigger must be one or more modifiers "
                            "(Ctrl/Alt/Shift/Win) plus exactly one other key")
        elif self.keys and self.mode == "hold":
            if len(plain) != 1:
                errs.append("Hold trigger must be one non-modifier key, "
                            "optionally with modifiers (e.g. f9 or ctrl+f9)")
        if "copilot" in self.keys and len(self.keys) > 1:
            errs.append("Copilot can only be a trigger on its own")
        if any(k in MOUSE_WHEEL for k in self.keys) \
                and self.mode not in ("tap", "chord"):
            errs.append("Mouse wheel triggers are instant: use tap "
                        "(wheel alone) or chord (Ctrl + wheel), not "
                        "hold/double-tap/leader")
        # v1 safety rule, restored (audit 2.6): left/right click on
        # their own would swallow every normal click. With a modifier
        # (Ctrl+left click) they are fine; middle/X1/X2 are fine alone.
        clicks = [k for k in self.keys
                  if k in ("mouse_left", "mouse_right")]
        if clicks and not mods:
            errs.append(f"{format_keys(clicks)} needs a modifier "
                        "(Ctrl, Alt, Shift or Win) so normal clicks "
                        "keep working")
        if set(self.keys) == {"ctrl", "alt", "delete"}:
            errs.append("Ctrl+Alt+Delete is reserved by Windows and "
                        "cannot be bound")
        if self.mode == "hold" and not (150 <= self.hold_ms <= 10_000):
            errs.append("Hold time must be 150 ms to 10 s")
        if self.mode == "leader":
            if not self.leader_keys:
                errs.append("Leader binding needs a follow-up key")
            if len(self.leader_keys) > MAX_LEADER_KEYS:
                errs.append(f"Leader sequence is limited to "
                            f"{MAX_LEADER_KEYS} keys")
            for k in self.leader_keys:
                if k in MODIFIERS or k in MOUSE_BUTTONS or k in MOUSE_WHEEL or k == "copilot":
                    errs.append(f"Leader follow-up cannot be {k}: use an "
                                "ordinary keyboard key (e.g. y, space, f9)")
        if canonical_keys(self.keys) == PANIC_KEYS:
            errs.append("Ctrl+Alt+Shift+Esc is the panic chord and cannot be bound")
        if len(self.app) > MAX_APP_LENGTH:
            errs.append(f"App scope is limited to {MAX_APP_LENGTH} characters")
        if self.app and not re.fullmatch(r"[^\\/:*?\"<>| ]+\.exe", self.app):
            # "Google Chrome" normalised to "google chrome.exe", which
            # no foreground process ever matches: the binding silently
            # never fired. Say so at save time (audit 2.6).
            errs.append("App scope must be a process name like "
                        "chrome.exe (no spaces)")
        if len(self.name) > 80:
            errs.append("Binding name is limited to 80 characters")
        errs += self.action.validate()
        if self.tap_action: errs += self.tap_action.validate()
        if self.script:
            # Compile on save/load (store validates both ways), never on
            # the hook. Lazy import: core/script.py imports this module.
            from .script import validate_script
            errs += validate_script(self.script)
        return errs
    def to_dict(self):
        d = asdict(self); d["keys"] = list(self.keys); d["leader_keys"] = list(self.leader_keys)
        d["action"] = self.action.to_dict()
        d["tap_action"] = self.tap_action.to_dict() if self.tap_action else None
        return d
    @classmethod
    def from_dict(cls, d):
        d = dict(d) if isinstance(d, dict) else {}
        if isinstance(d.get("keys"), str):
            d["keys"] = [d["keys"]]
        if isinstance(d.get("leader_keys"), str):
            d["leader_keys"] = [d["leader_keys"]]
        if "enabled" in d:
            d["enabled"] = _safe_bool(d["enabled"], True)
        d["action"] = Action.from_dict(d.get("action"))
        d["tap_action"] = Action.from_dict(d["tap_action"]) if d.get("tap_action") else None
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})

@dataclass
class Profile:
    name: str = "Global"
    apps: tuple[str, ...] = ()       # process names that auto-activate this profile
    bindings: tuple[Binding, ...] = ()
    id: str = field(default_factory=lambda: new_id("prof"))
    def __post_init__(self):
        apps = (self.apps,) if isinstance(self.apps, str) else (self.apps or ())
        self.apps = tuple(dict.fromkeys(
            _process_name(a) for a in apps
            if isinstance(a, str) and a.strip()))
        self.name = str(self.name or "Global").strip() or "Global"
    def to_dict(self):
        d = asdict(self); d["apps"] = list(self.apps)
        d["bindings"] = [b.to_dict() for b in self.bindings]; return d
    @classmethod
    def from_dict(cls, d):
        d = dict(d) if isinstance(d, dict) else {}
        raw = d.get("bindings") if isinstance(d.get("bindings"), (list, tuple)) else ()
        bindings, seen_ids = [], set()
        for b in raw:
            if not isinstance(b, dict):
                continue  # junk entry: skip it, keep the rest usable
            binding = Binding.from_dict(b)
            if not binding.id or binding.id in seen_ids:
                binding.id = new_id("bind")  # duplicates break edit/toggle
            seen_ids.add(binding.id)
            bindings.append(binding)
        d["bindings"] = tuple(bindings)
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})

@dataclass
class Settings:
    enabled: bool = True
    start_with_windows: bool = True
    start_minimized: bool = True
    theme: str = "dark"              # dark|light|system
    accent: str = "#111111"  # monochrome, like the logo (no purple)
    pause_hotkey: tuple[str, ...] = DEFAULT_PAUSE_HOTKEY
    show_toasts: bool = True
    check_updates: bool = True
    advanced_scripting: bool = False  # shows the script box in the editor;
                                      # existing scripts run either way
    double_tap_ms: int = 350
    leader_timeout_ms: int = 1500
    window_geometry: str = ""       # "1140x740+120+80", remembered size/pos
    def __post_init__(self):
        for f in ("enabled", "start_with_windows", "start_minimized",
                  "show_toasts", "check_updates"):
            setattr(self, f, _safe_bool(getattr(self, f), True))
        self.advanced_scripting = _safe_bool(self.advanced_scripting, False)
        if isinstance(self.pause_hotkey, str):
            # Split on + only: "ctrl+caps lock" is Ctrl+Caps Lock, not
            # Ctrl+Caps+Lock (audit 2.7).
            self.pause_hotkey = tuple(
                k.strip() for k in self.pause_hotkey.split("+") if k.strip())
        self.pause_hotkey = canonical_keys(self.pause_hotkey)
        # Shape (audit 2.5): modifiers plus one ordinary key. A lone
        # Ctrl would toggle pause on every Ctrl press, Ctrl+Alt+Delete
        # never reaches the hook, and a mouse button is not a hotkey;
        # any of those hand-edits reset to the default instead of
        # silently breaking pause.
        mods = [k for k in self.pause_hotkey if k in MODIFIERS]
        plain = [k for k in self.pause_hotkey if k not in MODIFIERS]
        if (not mods or len(plain) != 1
                or self.pause_hotkey == PANIC_KEYS
                or self.pause_hotkey == CAD_KEYS
                or any(k not in KNOWN_KEYS or k in MOUSE_BUTTONS
                       or k in MOUSE_WHEEL or k == "copilot"
                       for k in self.pause_hotkey)):
            self.pause_hotkey = DEFAULT_PAUSE_HOTKEY
        if not isinstance(self.theme, str) or self.theme not in ("dark", "light", "system"):
            self.theme = "dark"
        # Black & white only (Omar): any imported/hand-edited accent
        # colour is normalised away, not just the old purple ones.
        self.accent = "#111111"
        if not isinstance(self.window_geometry, str) or not re.match(
                r"^\d{3,5}x\d{3,5}([+-]-?\d{1,6}[+-]-?\d{1,6})?$",
                self.window_geometry or ""):
            self.window_geometry = ""
        # Clamp here, not only in from_dict: a directly built
        # Settings(double_tap_ms=-5) must not reach the engine.
        self.double_tap_ms = max(150, min(800,
                                          _safe_int(self.double_tap_ms, 350)))
        self.leader_timeout_ms = max(400, min(5000, _safe_int(
            self.leader_timeout_ms, 1500)))
    def to_dict(self): d = asdict(self); d["pause_hotkey"] = list(self.pause_hotkey); return d
    @classmethod
    def from_dict(cls, d):
        d = dict(d) if isinstance(d, dict) else {}
        # Pass the raw value through: __post_init__ canonicalises and
        # shape-checks it (a hand-edited "ctrl+alt+f12" string works).
        d["pause_hotkey"] = d.get("pause_hotkey") or DEFAULT_PAUSE_HOTKEY
        s = cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})
        s.double_tap_ms = max(150, min(800, _safe_int(s.double_tap_ms, 350)))
        s.leader_timeout_ms = max(400, min(5000, _safe_int(s.leader_timeout_ms, 1500)))
        return s

@dataclass
class Config:
    profiles: tuple[Profile, ...] = ()
    settings: Settings = field(default_factory=Settings)
    active_profile_id: str = ""
    schema_version: int = SCHEMA_VERSION
    def __post_init__(self):
        if not self.profiles:
            self.profiles = (Profile(name="Global"), Profile(name="Gaming"),
                             Profile(name="Browser", apps=("chrome.exe", "msedge.exe", "firefox.exe")),
                             Profile(name="Code", apps=("code.exe",)))
        if self.active_profile_id not in {p.id for p in self.profiles}:
            self.active_profile_id = self.profiles[0].id
    @property
    def active_profile(self) -> Profile:
        return next(p for p in self.profiles if p.id == self.active_profile_id)
    @property
    def global_profile(self) -> Profile:
        """The base profile overlaid under the live one (audit B1):
        the profile named Global, or the first profile if it was
        renamed/deleted, so the overlay never silently disappears."""
        for p in self.profiles:
            if p.name.lower() == "global":
                return p
        return self.profiles[0]
    def profile_for_app(self, process: str) -> Profile:
        """The live (effective) profile: the auto-profile matching the
        foreground app, else the manually active one. The engine
        overlays global_profile underneath this one."""
        proc = (process or "").strip().lower()
        for p in self.profiles:
            if proc and proc in p.apps: return p
        return self.active_profile
    def rename_profile(self, profile_id: str, new_name: str) -> "Config":
        name = (new_name or "").strip()
        if not name:
            raise ValueError("Profile name cannot be empty")
        if any(p.id != profile_id and p.name.lower() == name.lower()
               for p in self.profiles):
            raise ValueError(f"A profile named “{name}” already exists")
        if profile_id not in {p.id for p in self.profiles}:
            raise ValueError("Profile not found")
        profiles = tuple(
            Profile(name=name, apps=p.apps, bindings=p.bindings, id=p.id)
            if p.id == profile_id else p for p in self.profiles)
        return Config(profiles=profiles, settings=self.settings,
                      active_profile_id=self.active_profile_id)

    def delete_profile(self, profile_id: str) -> "Config":
        if len(self.profiles) <= 1:
            raise ValueError("Cannot delete the only profile")
        profiles = tuple(p for p in self.profiles if p.id != profile_id)
        if len(profiles) == len(self.profiles):
            raise ValueError("Profile not found")
        active = self.active_profile_id
        if active == profile_id:
            active = profiles[0].id
        return Config(profiles=profiles, settings=self.settings,
                      active_profile_id=active)

    def all_bindings(self):
        for p in self.profiles:
            for b in p.bindings: yield p, b
    def validate(self) -> list[str]:
        errs, seen = [], set()
        names = set()
        binding_ids: set = set()
        # Caps first (audit B9): an over-cap config is refused without
        # validating (and script-compiling) tens of thousands of
        # bindings just to say no.
        total = sum(len(p.bindings) for p in self.profiles)
        over_cap = (len(self.profiles) > MAX_PROFILES
                    or total > MAX_TOTAL_BINDINGS
                    or any(len(p.bindings) > MAX_BINDINGS_PER_PROFILE
                           for p in self.profiles))
        if len(self.profiles) > MAX_PROFILES:
            errs.append(f"Too many profiles: {len(self.profiles)} "
                        f"(limit {MAX_PROFILES})")
        if total > MAX_TOTAL_BINDINGS:
            errs.append(f"Too many bindings: {total} "
                        f"(limit {MAX_TOTAL_BINDINGS})")
        for p in self.profiles:
            if p.id in seen: errs.append(f"Duplicate profile id {p.id}")
            seen.add(p.id)
            if p.name.lower() in names:
                errs.append(f"Duplicate profile name “{p.name}”")
            names.add(p.name.lower())
            if len(p.name) > 40:
                errs.append(f"Profile name “{p.name[:20]}…” is over 40 characters")
            if len(p.bindings) > MAX_BINDINGS_PER_PROFILE:
                errs.append(f"Profile “{p.name}” has {len(p.bindings)} "
                            f"bindings (limit {MAX_BINDINGS_PER_PROFILE})")
            if len(p.apps) > MAX_APPS_PER_PROFILE:
                errs.append(f"Profile “{p.name}” auto-activates for "
                            f"{len(p.apps)} apps (limit {MAX_APPS_PER_PROFILE})")
            if not p.id:
                errs.append(f"Profile “{p.name}” has no id")
            for app in p.apps:
                if len(app) > MAX_APP_LENGTH:
                    errs.append(f"Profile “{p.name}” has an app name over "
                                f"{MAX_APP_LENGTH} characters")
                    break
                if not re.fullmatch(r"[^\\/:*?\"<>| ]+\.exe", app):
                    # Same silent-never-matches trap as a binding scope:
                    # "google chrome.exe" is not a process name.
                    errs.append(f"Profile “{p.name}” auto-activate app "
                                f"“{app}” must be a process name like "
                                "chrome.exe (no spaces)")
                    break
            for b in p.bindings:
                if not b.id or b.id in binding_ids:
                    errs.append(f"Duplicate or empty binding id in "
                                f"profile “{p.name}”")
                    break
                binding_ids.add(b.id)
            if not over_cap:
                for b in p.bindings:
                    errs += [f"{p.name} / {b.trigger_label}: {e}"
                             for e in b.validate()]
        return errs
    def to_dict(self):
        return {"schema_version": SCHEMA_VERSION,
                "active_profile_id": self.active_profile_id,
                "settings": self.settings.to_dict(),
                "profiles": [p.to_dict() for p in self.profiles]}
    @classmethod
    def from_dict(cls, d):
        d = dict(d) if isinstance(d, dict) else {}
        raw = d.get("profiles") if isinstance(d.get("profiles"), (list, tuple)) else ()
        profiles, seen_ids, seen_binding_ids = [], set(), set()
        for p in raw:
            if not isinstance(p, dict):
                continue
            profile = Profile.from_dict(p)
            if not profile.id or profile.id in seen_ids:
                profile.id = new_id("prof")
            seen_ids.add(profile.id)
            for b in profile.bindings:  # ids unique across ALL profiles
                if b.id in seen_binding_ids:
                    b.id = new_id("bind")
                seen_binding_ids.add(b.id)
            profiles.append(profile)
        return cls(profiles=tuple(profiles),
                   settings=Settings.from_dict(d.get("settings")),
                   active_profile_id=d.get("active_profile_id", "")
                   if isinstance(d.get("active_profile_id"), str) else "")

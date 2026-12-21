"""Crash-safe config storage: atomic writes, rotating backups, recovery.

Stability rules:
- Never write in place: write temp file in same dir, fsync, os.replace.
- Keep the last 5 good configs as .bak1..bak5.
- A corrupt main file falls back to the newest readable backup, and the
  corrupt file is quarantined (renamed, never deleted silently).
- Validation runs before save; an invalid config is refused, not persisted.
"""
from __future__ import annotations
import json, math, os, re, shutil, tempfile, threading, time
from pathlib import Path
from .models import (KNOWN_KEYS, MAX_APP_LENGTH, MAX_APPS_PER_PROFILE,
                     PANIC_KEYS, Binding, Config, _process_name,
                     canonical_key)

class ConfigError(Exception): pass

MAX_CONFIG_BYTES = 5_000_000  # a real config is kilobytes; refuse monsters

def _payload(cfg: Config) -> str:
    """Serialise, refusing anything load/import would refuse.

    Audit 2.10: save/export never checked size, so a valid config
    over 5 MB saved fine then quarantined itself on next load.
    Lone surrogates likewise crashed the utf-8 write raw."""
    try:
        payload = json.dumps(cfg.to_dict(), indent=2, ensure_ascii=False)
        size = len(payload.encode("utf-8"))
    except (UnicodeEncodeError, ValueError) as e:
        raise ConfigError(f"Config cannot be saved as text: {e}")
    if size > MAX_CONFIG_BYTES:
        raise ConfigError(
            "Config is too large to save safely "
            f"({size // 1000} KB); shorten typed text or remove bindings")
    return payload

def default_config_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home()))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "Keyware" / "config.json"

class ConfigStore:
    def __init__(self, path: Path | None = None, backups: int = 5):
        self.path = Path(path) if path else default_config_path()
        try:
            self.backups = max(0, int(backups))
        except (TypeError, ValueError, OverflowError):
            self.backups = 5
        self._lock = threading.RLock()
        self.last_recovery: str = ""

    def _backup_path(self, n: int) -> Path:
        return self.path.with_suffix(f".json.bak{n}")

    def load(self) -> Config:
        with self._lock:
            # Per-load message: a stale recovery note must not toast
            # again on the next clean load.
            self.last_recovery = ""
            saw_unusable = False
            first_parsed: Config | None = None
            for candidate in [self.path] + [self._backup_path(i) for i in range(1, self.backups + 1)]:
                if not candidate.exists():
                    continue
                try:
                    if candidate.stat().st_size > MAX_CONFIG_BYTES:
                        raise ConfigError("Config file is implausibly large")
                    data = json.loads(candidate.read_text(encoding="utf-8-sig"))
                    cfg = Config.from_dict(migrate(data))
                except ConfigError as e:
                    if "newer version" in str(e):
                        # Not corrupt — made by a newer Keyware. Never
                        # quarantine it (audit 2.6: it was renamed away
                        # and the next save silently overwrote the
                        # user's newer settings with defaults). Keep
                        # looking for a usable backup; save() preserves
                        # this file before any overwrite.
                        if candidate == self.path:
                            self.last_recovery = (
                                "Your settings were made by a newer "
                                "version of Keyware; update Keyware to "
                                "use them. Nothing was changed.")
                        continue
                    saw_unusable = True
                    if candidate == self.path:
                        self._quarantine(candidate)
                    continue
                except Exception:
                    saw_unusable = True
                    if candidate == self.path:
                        self._quarantine(candidate)
                    continue
                try:
                    valid = not cfg.validate()
                except Exception:
                    valid = False
                if valid:
                    if candidate != self.path and not self.last_recovery:
                        self.last_recovery = f"Recovered settings from {candidate.name}"
                    return cfg
                # Parses but is invalid (e.g. panic chord bound by hand):
                # keep looking for a valid backup; only fall back to this
                # one if nothing valid exists, so the UI can show/fix it.
                if first_parsed is None:
                    first_parsed = cfg
            if first_parsed is not None:
                if not self.last_recovery:
                    self.last_recovery = ("Settings need attention: "
                                          + first_parsed.validate()[0])
                return first_parsed
            if saw_unusable and not self.last_recovery:
                # Corrupt main and no usable backup: starting from
                # defaults must not be silent (the corrupt file was
                # quarantined beside the config, not deleted).
                self.last_recovery = (
                    "Your settings file could not be read, so Keyware "
                    "started with defaults. The unreadable file was "
                    "kept beside your settings, not deleted.")
            return Config()

    def _quarantine(self, path: Path) -> None:
        try:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            dest = path.with_name(f"config.corrupt-{stamp}.json")
            n = 2
            while dest.exists():  # never overwrite an earlier quarantine
                dest = path.with_name(f"config.corrupt-{stamp}-{n}.json")
                n += 1
            path.replace(dest)
        except OSError:
            pass

    def save(self, cfg: Config, rotate_backups: bool = True) -> None:
        errors = cfg.validate()
        if errors:
            raise ConfigError("Refusing to save invalid config: " + "; ".join(errors[:5]))
        payload = _payload(cfg)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._clean_stale_temps()
            if rotate_backups:
                self._rotate_backups()
            else:
                # Geometry-only saves (window moved) must not rotate:
                # five drags used to push every real backup out.
                self._preserve_unusable_main()
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".config-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload); fh.flush(); os.fsync(fh.fileno())
                os.replace(tmp, self.path)
                self._fsync_dir(self.path.parent)
            except BaseException:
                try: os.unlink(tmp)
                except OSError: pass
                raise

    @staticmethod
    def _fsync_dir(directory: Path) -> None:
        try:  # durability of the rename itself; unsupported on Windows
            fd = os.open(directory, os.O_RDONLY)
            try: os.fsync(fd)
            finally: os.close(fd)
        except OSError:
            pass

    def _clean_stale_temps(self) -> None:
        """Temp files from a crashed save, older than an hour."""
        try:
            cutoff = time.time() - 3600
            for tmp in self.path.parent.glob(".config-*.tmp"):
                try:
                    if tmp.stat().st_mtime < cutoff:
                        tmp.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    def _main_is_usable(self) -> bool:
        try:
            current = Config.from_dict(migrate(
                json.loads(self.path.read_text(encoding="utf-8-sig"))))
            return not current.validate()
        except Exception:
            return False

    def _preserve_unusable_main(self) -> None:
        """Before overwriting a main file we cannot use (corrupt,
        invalid, or made by a newer Keyware), keep a copy beside it
        so the overwrite is never silent data loss (audit 2.6)."""
        if not self.path.exists() or self._main_is_usable():
            return
        try:
            payload = self.path.read_bytes()
            for existing in self.path.parent.glob("config.corrupt-*.json"):
                try:
                    if existing.read_bytes() == payload:
                        return  # already preserved verbatim
                except OSError:
                    pass
            stamp = time.strftime("%Y%m%d-%H%M%S")
            dest = self.path.with_name(f"config.corrupt-{stamp}.json")
            n = 2
            while dest.exists():
                dest = self.path.with_name(f"config.corrupt-{stamp}-{n}.json")
                n += 1
            shutil.copyfile(self.path, dest)
        except OSError:
            pass

    def _rotate_backups(self) -> None:
        if self.backups <= 0:
            # backups=0 means none; the copy to bak1 below used to
            # happen anyway.
            if self.path.exists() and not self._main_is_usable():
                self._preserve_unusable_main()
            return
        if not self.path.exists():
            return
        # Never rotate a corrupt/invalid main file into bak1: that would
        # push the last good backups down for no benefit. Preserve a
        # copy instead, since save() is about to overwrite it.
        if not self._main_is_usable():
            self._preserve_unusable_main()
            return
        for n in range(self.backups, 1, -1):
            src, dst = self._backup_path(n - 1), self._backup_path(n)
            if src.exists():
                try: shutil.copyfile(src, dst)
                except OSError: pass
        try: shutil.copyfile(self.path, self._backup_path(1))
        except OSError: pass

    def export_to(self, dest: Path, cfg: Config) -> None:
        errors = cfg.validate()
        if errors:
            raise ConfigError("Refusing to export invalid config: "
                              + "; ".join(errors[:5]))
        dest = Path(dest)
        if dest.is_dir():
            raise ConfigError("That export path is a folder, not a file")
        payload = _payload(cfg)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".export-",
                                   suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload); fh.flush(); os.fsync(fh.fileno())
            os.replace(tmp, dest)
        except BaseException:
            try: os.unlink(tmp)
            except OSError: pass
            raise

    def import_from(self, src: Path) -> Config:
        try:
            if Path(src).stat().st_size > MAX_CONFIG_BYTES:
                raise ConfigError("That file is too large to be a Keyware config")
            raw = Path(src).read_text(encoding="utf-8-sig")
        except OSError as e:
            raise ConfigError(f"Could not read that file: {e.strerror or e}")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ConfigError(f"That file is not a Keyware config "
                              f"(invalid JSON, line {e.lineno})")
        try:
            cfg = Config.from_dict(migrate(data))
            errors = cfg.validate()
        except ConfigError:
            raise
        except Exception:
            raise ConfigError("Imported config is invalid")
        if errors:
            raise ConfigError("Imported config is invalid: " + "; ".join(errors[:5]))
        return cfg

def _version_number(value, field: str):
    """Coerce a schema/version field, or refuse it clearly.

    A hand-edited ``"schema_version": "3"`` must be refused as newer,
    not fall through into v1 migration and be mangled; ``"2"`` is a
    v2 config and keeps its profile/binding ids."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ConfigError(f"Config {field} is not a version number")
    if isinstance(value, (int, float)):
        # JSON 1e999 / NaN parse to inf/nan; int() on those raises
        # OverflowError/ValueError, escaping as a crash on import.
        if isinstance(value, float) and not math.isfinite(value):
            raise ConfigError(f"Config {field} is not a version number")
        if int(value) != value:
            raise ConfigError(f"Config {field} is not a version number")
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("vV").isdigit():
        return int(value.strip().lstrip("vV"))
    raise ConfigError(f"Config {field} is not a version number")


def _mig_bool(value, default=True):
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


def _mig_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _mig_str(value) -> str:
    return value if isinstance(value, str) else ("" if value is None else str(value))


def _mig_list(value) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _with_note(name: str, note: str) -> str:
    """Append a visible migration note to a binding name (<=80 chars,
    the Binding name limit). The note is how a not-ported v1 feature
    stays explicit in the UI instead of silently vanishing."""
    name = (name or "").strip()
    suffix = f"({note})"
    if suffix in name:
        return name[:80]
    room = 80 - len(suffix) - 1
    if room < 0:
        return suffix[:80]
    return (name[:room].rstrip() + " " + suffix).strip()


def _search_url(service: str, query: str) -> str:
    from urllib.parse import quote_plus
    q = quote_plus((query or "").strip())
    if (service or "").strip().lower() == "spotify":
        return f"https://open.spotify.com/search/{q}"
    return f"https://www.youtube.com/results?search_query={q}"


def _convert_step(raw, notes: list, disable: list) -> list[dict]:
    """One v1 MacroStep dict -> zero or more v2 step dicts."""
    if not isinstance(raw, dict):
        disable.append("a macro step was not ported")
        return []
    op = _mig_str(raw.get("op")).strip().lower()
    target = _mig_str(raw.get("target") or raw.get("url") or raw.get("app")
                      or raw.get("path")).strip()
    text = _mig_str(raw.get("text"))
    if op == "key":
        return [{"op": "key", "key": _mig_str(raw.get("key")).strip().lower()}]
    if op == "combo":
        return [{"op": "combo",
                 "keys": [_mig_str(k).strip().lower()
                          for k in _mig_list(raw.get("keys"))]}]
    if op == "text":
        return [{"op": "text", "text": text}]
    if op == "delay":
        # Cap before splitting: one hand-edited ms=10**12 used to
        # build 100M step dicts. Anything over the 60 s macro cap is
        # parked disabled by validation either way.
        ms = min(70_000, max(0, _mig_int(raw.get("ms"), 0)))
        steps = []
        while ms > 10_000:  # v2 caps one delay step at 10 s; split it
            steps.append({"op": "delay", "ms": 10_000})
            ms -= 10_000
        steps.append({"op": "delay", "ms": ms})
        return steps
    if op == "mouse":
        return [{"op": "mouse",
                 "button": _mig_str(raw.get("button") or "left").strip().lower()}]
    if op == "url":
        return [{"op": "url", "target": target}]
    if op in ("app", "path"):
        # v2 has no path macro step; the app step opens paths/folders
        # through the same shell opener.
        if _mig_list(raw.get("args")):
            disable.append("app arguments not ported from v1")
        if _mig_str(raw.get("fallback")).strip():
            notes.append("fallback site dropped in migration")
        return [{"op": "app", "target": target}]
    if op == "media":
        key = _mig_str(raw.get("key") or raw.get("media")).strip().lower()
        count = max(1, min(50, _mig_int(raw.get("count"), 1)))
        return [{"op": "media", "target": key} for _ in range(count)]
    if op == "lock":
        return [{"op": "combo", "keys": ["win", "l"]}]
    if op == "screenshot":
        return [{"op": "combo", "keys": ["win", "shift", "s"]}]
    if op == "wait_window":
        disable.append("wait-for-window became a plain delay; check it")
        return [{"op": "delay",
                 "ms": max(0, min(10_000, _mig_int(raw.get("ms"), 1000)))}]
    if op == "play":
        notes.append("play opens a search page")
        return [{"op": "url", "target": _search_url(target, text)}]
    disable.append(f"macro step “{op or '?'}” not ported from v1")
    return []


def _convert_action(raw, beside: dict, notes: list, disable: list) -> dict:
    """v1 Action dict (url/app/path/media/count fields) -> v2 Action dict.

    Unportable v1 actions (auto_click, run_command, unknown types)
    become an explicit disabled “none” via the caller's disable list,
    never an unknown-action validation failure for the whole import."""
    if isinstance(raw, str):
        raw = {"type": raw}
    act = dict(raw) if isinstance(raw, dict) else {}
    kind = _mig_str(act.get("type") or act.get("action_type")).strip().lower()
    # Older drafts kept target/text beside the action, not inside it.
    for field_name in ("target", "text", "url", "app", "path", "media",
                       "keys", "steps"):
        if not act.get(field_name) and beside.get(field_name):
            act[field_name] = beside[field_name]
    target = _mig_str(act.get("target")).strip()
    if kind in ("open_calculator", "calculator"):
        kind = "open_app"
        act.setdefault("app", "calc.exe")
    if kind == "open_url":
        url = _mig_str(act.get("url") or target).strip()
        if url and not url.lower().startswith(("http://", "https://", "www.")):
            url = "https://" + url  # v1 sometimes stored a bare domain
        if not url:
            disable.append("open-url target was empty in v1")
            return {"type": "none"}
        return {"type": "open_url", "target": url}
    if kind == "open_app":
        app = _mig_str(act.get("app") or target).strip()
        if _mig_list(act.get("args")):
            disable.append("app arguments not ported from v1")
        if _mig_str(act.get("fallback")).strip():
            notes.append("fallback site dropped in migration")
        if not app:
            disable.append("open-app target was empty in v1")
            return {"type": "none"}
        return {"type": "open_app", "target": app}
    if kind == "open_path":
        path = _mig_str(act.get("path") or target).strip()
        if not path:
            disable.append("open-path target was empty in v1")
            return {"type": "none"}
        return {"type": "open_path", "target": path}
    if kind == "media":
        key = _mig_str(act.get("media") or target).strip().lower()
        count = max(1, min(50, _mig_int(act.get("count"), 1)))
        if count == 1:
            return {"type": "media", "target": key}
        return {"type": "macro", "steps": [
            {"op": "media", "target": key} for _ in range(count)]}
    if kind == "type_text":
        return {"type": "type_text", "text": _mig_str(act.get("text"))}
    if kind == "key_combo":
        return {"type": "key_combo",
                "keys": [_mig_str(k).strip().lower()
                         for k in _mig_list(act.get("keys"))]}
    if kind == "macro":
        steps: list[dict] = []
        for raw_step in _mig_list(act.get("steps")):
            steps += _convert_step(raw_step, notes, disable)
        if len(steps) > 64:
            steps = steps[:64]
            disable.append("macro was over 64 steps and was trimmed")
        if not steps:
            disable.append("macro had no ported steps")
            return {"type": "none"}
        return {"type": "macro", "steps": steps}
    if kind in ("lock_screen", "screenshot", "none"):
        return {"type": kind}
    if kind == "play":
        notes.append("play opens a search page")
        return {"type": "open_url",
                "target": _search_url(_mig_str(act.get("service")),
                                      _mig_str(act.get("text")))}
    if kind in ("auto_click", "run_command"):
        disable.append(f"{kind.replace('_', '-')} not ported from v1")
        return {"type": "none"}
    disable.append(f"action “{kind or '?'}” not ported from v1")
    return {"type": "none"}


def _convert_binding(raw: dict, leader_key: str, profile_enabled: bool) -> dict:
    notes: list[str] = []
    disable: list[str] = []
    b = dict(raw)
    keys = b.get("keys")
    if keys is None:
        keys = b.get("trigger")
    if isinstance(keys, str):
        keys = [k.strip() for k in keys.split("+") if k.strip()]  # "ctrl+caps lock"
    keys = [_mig_str(k).strip().lower() for k in _mig_list(keys) if _mig_str(k).strip()]
    mode = _mig_str(b.get("mode") or "tap").strip().lower()
    leader_keys = [_mig_str(k).strip().lower()
                   for k in _mig_list(b.get("leader_keys")) if _mig_str(k).strip()]
    if mode == "tap_dance":
        mode = "double_tap"
        taps = _mig_int(b.get("taps"), 2)
        if taps != 2:
            disable.append(f"{taps}-tap not ported from v1")
    if mode == "leader" and not leader_keys:
        # Real v1: keys holds only the follow-up key; the leader key
        # itself is the top-level leader_key setting.
        if leader_key:
            leader_keys, keys = keys, [leader_key]
        else:
            mode = "tap"
            if not keys:
                keys = ["f24"]
            disable.append("leader key was not set in v1; rebind this")
    if mode not in ("tap", "hold", "double_tap", "chord", "leader"):
        disable.append(f"trigger mode “{mode}” not ported from v1")
        mode = "tap"
    if mode == "tap" and any(k in ("ctrl", "alt", "shift", "win")
                             for k in keys) \
            and any(k not in ("ctrl", "alt", "shift", "win") for k in keys):
        mode = "chord"  # v2 trigger shape: modifiers mean chord mode
    if not keys:
        keys = ["f24"]
        disable.append("trigger key was missing in v1; rebind this")
    # Unknown/exotic v1 keys (browser_back, oem_102, mouse wheel...)
    # would fail v2 validation for the whole config; park the binding
    # disabled on a placeholder and say so in its name.
    def _fix_keys(values):
        fixed = []
        for k in values:
            canon = canonical_key(k)
            if canon in KNOWN_KEYS:
                fixed.append(canon)
            else:
                disable.append(f"key “{k}” not ported from v1; rebind this")
                fixed.append("f24")
        return fixed
    keys = _fix_keys(keys)
    leader_keys = _fix_keys(leader_keys)
    if tuple(sorted(keys, key=lambda k: ("ctrl alt shift win".split().index(k)
                                         if k in ("ctrl", "alt", "shift", "win")
                                         else 9))) == PANIC_KEYS \
            and set(keys) == set(PANIC_KEYS):
        keys = ["f24"]
        disable.append("panic chord cannot be bound; rebind this")
    if _mig_bool(b.get("hold_press"), False):
        disable.append("hold-to-keep-key-pressed not ported from v1")
    rules = b.get("app_rules")
    rule_modes = []
    if isinstance(rules, dict):
        rule_modes = [_mig_str(v).strip().lower() for v in rules.values()]
    elif isinstance(rules, list):
        rule_modes = [_mig_str(r.get("mode")).strip().lower()
                      for r in rules if isinstance(r, dict)]
    if any(m and m != "keyware" for m in rule_modes):
        disable.append("per-app rules not ported from v1")
    if _mig_int(b.get("setup"), 0):
        disable.append("setup-only binding not ported from v1")
    action = _convert_action(b.get("action"), b, notes, disable)
    tap_action = None
    if isinstance(b.get("tap_action"), dict):
        tap_action = _convert_action(b["tap_action"], {}, notes, disable)
    script = _mig_str(b.get("script")).strip()
    if script:
        from .script import validate_script
        if validate_script(script):
            script = ""
            disable.append("v1 script does not compile in v2; re-add it")
    name = _mig_str(b.get("name") or b.get("label")).strip()
    for note in notes:
        name = _with_note(name, note)
    for reason in disable:
        name = _with_note(name, reason)
    out = {
        "id": _mig_str(b.get("id")).strip(),
        "keys": keys,
        "mode": mode,
        "leader_keys": leader_keys,
        "hold_ms": max(150, min(10_000, _mig_int(b.get("hold_ms"), 400))),
        "action": action,
        "tap_action": tap_action,
        "app": _mig_str(b.get("app") or b.get("app_scope")
                        or b.get("scope")).strip(),
        "enabled": bool(_mig_bool(b.get("enabled"), True)
                        and profile_enabled and not disable),
        "name": name[:80],
        "script": script,
    }
    if not out["id"]:
        out.pop("id")
    # Last line of defence: one malformed v1 binding must not refuse
    # the whole import. If v2 validation still objects (blocked path
    # type, empty combo, ...), park it disabled as “none” with the
    # reason in its name.
    errors = Binding.from_dict(out).validate()
    if errors:
        out["action"] = {"type": "none"}
        out["tap_action"] = None
        out["script"] = ""
        out["enabled"] = False
        out["name"] = _with_note(out["name"],
                                 f"not ported: {errors[0]}")[:80]
        if Binding.from_dict(out).validate():
            out["keys"] = ["f24"]
            out["leader_keys"] = []
            out["mode"] = "tap"
            # The invalid field may be the app scope itself; clearing
            # only the trigger left the whole import invalid (2.6).
            out["app"] = ""
    return out


def migrate(data: dict) -> dict:
    """Accept a real Keyware 1.x config (``version: 1``, settings at
    top level, ``process_names``/``label``/url-app-path-media action
    fields, top-level ``leader_key``) and older 2.x drafts; return a
    v2 dict. Unportable v1 features become disabled bindings whose
    name says what was not ported, instead of refusing the import."""
    if not isinstance(data, dict):
        raise ConfigError("Config root must be an object")
    schema = _version_number(data.get("schema_version"), "schema_version")
    version = _version_number(data.get("version"), "version")
    if schema is not None:
        if schema > 2:
            raise ConfigError(
                "That config was made by a newer version of Keyware; "
                "update Keyware to import it")
        if schema == 2:
            return data
        if schema < 1:
            raise ConfigError("Config schema_version is not a version number")
    elif version is not None and version > 1:
        raise ConfigError(
            "That config was made by a newer version of Keyware; "
            "update Keyware to import it")
    leader_key = _mig_str(data.get("leader_key")).strip().lower()
    profiles = data.get("profiles") or []
    if not profiles and isinstance(data.get("bindings"), list):
        profiles = [{"name": "Global", "bindings": data["bindings"]}]
    if isinstance(profiles, dict):
        profiles = [{"name": name, **(p if isinstance(p, dict) else {})}
                    for name, p in profiles.items()]
    if not isinstance(profiles, (list, tuple)):
        profiles = []
    out_profiles, seen_names = [], set()
    for p in profiles:
        if not isinstance(p, dict):
            continue
        profile_enabled = _mig_bool(p.get("enabled"), True)
        bindings = [_convert_binding(b, leader_key, profile_enabled)
                    for b in _mig_list(p.get("bindings"))
                    if isinstance(b, dict)]
        name = (_mig_str(p.get("name") or "Global").strip() or "Global")[:40]
        base, n = name, 2
        while name.lower() in seen_names:  # v2 refuses duplicate names
            name = f"{base} ({n})"; n += 1
        seen_names.add(name.lower())
        # Drop auto-activate apps v2 cannot use ("Google Chrome" ->
        # "google chrome.exe" is not a process name) instead of
        # refusing the whole v1 import for one bad scope.
        apps = []
        for raw_app in _mig_list(p.get("process_names")
                                 or p.get("apps")
                                 or p.get("processes")):
            proc = _process_name(_mig_str(raw_app))
            if proc and proc not in apps \
                    and len(proc) <= MAX_APP_LENGTH \
                    and re.fullmatch(r"[^\\/:*?\"<>| ]+\.exe", proc):
                apps.append(proc)
        profile = {"name": name,
                   "apps": apps[:MAX_APPS_PER_PROFILE],
                   "bindings": bindings}
        if _mig_str(p.get("id")).strip():
            profile["id"] = _mig_str(p["id"]).strip()
        out_profiles.append(profile)
    # Settings: a 2.x draft keeps its settings dict; real v1 keeps
    # them at top level. A disabled v1 install must stay disabled.
    settings = dict(data["settings"]) if isinstance(data.get("settings"), dict) else {}
    for field_name in ("enabled", "theme", "start_with_windows",
                       "pause_hotkey", "check_updates", "start_minimized",
                       "show_toasts"):
        if field_name in data:
            settings[field_name] = data[field_name]
    if "leader_window_ms" in data:
        settings["leader_timeout_ms"] = data["leader_window_ms"]
    if "tap_dance_window_ms" in data:
        settings["double_tap_ms"] = data["tap_dance_window_ms"]
    if "scripting" in data:
        settings["advanced_scripting"] = data["scripting"]
    if version == 1 and "start_minimized" not in settings:
        settings["start_minimized"] = False  # v1 opened its window
    ids = [p.get("id", "") for p in out_profiles]
    active = _mig_str(data.get("active_profile_id")).strip()
    if active not in ids:
        active = "global" if "global" in ids else (ids[0] if ids else "")
    return {"schema_version": 2, "profiles": out_profiles,
            "settings": settings, "active_profile_id": active}

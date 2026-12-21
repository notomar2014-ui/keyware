"""Action execution with injectable backends (testable, Windows-guarded)."""
from __future__ import annotations
import os, shutil, subprocess, threading, time, webbrowser
from pathlib import Path
from types import SimpleNamespace
from .models import Action, Binding
from .script import (ScriptCancelled, ScriptContext, ScriptError,
                     execute_script)

class ActionError(Exception): pass

class ActionRunner:
    def __init__(self, send_keys=None, type_text=None, click=None,
                 opener=None, sleeper=time.sleep):
        self._send_keys = send_keys      # fn(tuple[str,...]) press+release
        self._type_text = type_text      # fn(str)
        self._click = click              # fn(button)
        self._opener = opener or self._default_open
        self._sleep = sleeper
        # Script variables live in the process, shared by every binding,
        # never persisted. One script at a time (the worker is already
        # serial; the lock keeps direct/concurrent calls consistent).
        self._script_vars: dict[str, int] = {}
        self._script_lock = threading.Lock()
        # Set while a script runs so a `do` macro also stops on
        # pause/panic between its steps and during its delays.
        self._cancel_check = None

    def run_binding(self, binding: Binding) -> None:
        """Run on the action worker (never the hook). A binding with a
        script runs the script instead of its action; `do` in the script
        runs the action. The engine attaches a pause/panic cancel check
        to every fired binding (and a context snapshot to scripted
        ones): a plain action/macro queued or running when Keyware is
        turned off drops/interrupts instead of executing stale
        (audit B5), quietly — that is not an error toast."""
        cancelled = getattr(binding, "_cancelled", None) \
            or getattr(binding, "_script_cancelled", None) \
            or (lambda: False)
        script = (getattr(binding, "script", "") or "").strip()
        if not script:
            try:
                self.run(binding.action, cancelled=cancelled)
            except ScriptCancelled:
                return
            return
        ctx = getattr(binding, "_script_context", None) or ScriptContext(
            app=binding.app)
        # Wait for any running script, but a pause/panic while queued
        # drops this one instead of running it stale after resume.
        while not self._script_lock.acquire(timeout=0.025):
            if cancelled():
                return
        previous = self._cancel_check
        self._cancel_check = cancelled
        try:
            if cancelled():
                return
            effects = SimpleNamespace(
                type_text=lambda text: self._type_cancellable(
                    text, cancelled),
                send_keys=lambda keys: self._require(
                    self._send_keys, "Key combos need the Windows backend")(keys),
                click=lambda button: self._require(
                    self._click, "Clicks need the Windows backend")(button),
                open_action=lambda action: self.run(action,
                                                    cancelled=cancelled),
                sleep=self._sleep)
            execute_script(script, effects=effects, action=binding.action,
                           ctx=ctx, variables=self._script_vars,
                           cancelled=cancelled)
        except ScriptCancelled:
            return  # pause/panic: quiet, not an error toast
        except ScriptError as e:
            raise ActionError(str(e)) from None
        finally:
            self._cancel_check = previous
            self._script_lock.release()

    def run(self, action: Action, cancelled=None) -> None:
        # cancelled: pause/panic check for this firing. Falls back to
        # the running script's check for direct/nested calls.
        if cancelled is None:
            cancelled = self._cancel_check
        self._check_cancelled(cancelled)
        errors = action.validate()
        if errors:
            raise ActionError("; ".join(errors))
        t = action.type
        if t == "none":
            return
        if t == "open_url":
            target = action.target.strip()
            url = target if target.lower().startswith(("http://", "https://")) \
                else "https://" + target
            if not webbrowser.open(url):
                raise ActionError(f"Browser refused to open {url}")
        elif t in ("open_app", "open_path"):
            self._opener(action.target)
        elif t == "type_text":
            self._type_cancellable(action.text, cancelled)
        elif t == "key_combo":
            self._require(self._send_keys, "Key combos need the Windows backend")(action.keys)
        elif t == "media":
            self._require(self._send_keys, "Media keys need the Windows backend")((action.target,))
        elif t == "lock_screen":
            if os.name != "nt": raise ActionError("Lock screen is Windows-only")
            import ctypes
            if not ctypes.windll.user32.LockWorkStation():
                raise ActionError("Windows refused to lock the screen")
        elif t == "screenshot":
            self._require(self._send_keys, "Screenshot needs the Windows backend")(("win", "shift", "s"))
        elif t == "macro":
            for step in action.steps:
                self._check_cancelled(cancelled)
                if step.op == "delay":
                    self._sleep_ms(min(step.ms, 10_000), cancelled)
                elif step.op == "key": self._require(self._send_keys, "Macro keys need Windows")((step.key,))
                elif step.op == "combo": self._require(self._send_keys, "Macro keys need Windows")(step.keys)
                elif step.op == "text": self._type_cancellable(step.text, cancelled)
                elif step.op == "mouse": self._require(self._click, "Macro clicks need Windows")(step.button)
                elif step.op == "url":
                    self.run(Action(type="open_url",
                                    target=step.target or step.text),
                             cancelled=cancelled)
                elif step.op == "app": self._opener(step.target or step.text)
                elif step.op == "media":
                    self.run(Action(type="media", target=step.target),
                             cancelled=cancelled)

    def _type_cancellable(self, text: str, cancelled=None) -> None:
        """Type in chunks, checking pause/panic between them: a
        5000-character type_text used to run to completion after a
        panic (audit 2.6). Chunks split on code points, so emoji
        are never torn in half."""
        backend = self._require(self._type_text,
                                "Typing needs the Windows backend")
        for start in range(0, len(text), 200):
            self._check_cancelled(cancelled)
            backend(text[start:start + 200])
        self._check_cancelled(cancelled)

    def _check_cancelled(self, cancelled=None) -> None:
        check = cancelled if cancelled is not None else self._cancel_check
        if check is not None and check():
            raise ScriptCancelled()

    def _sleep_ms(self, ms: int, cancelled=None) -> None:
        """Macro delay; sliced + cancellable whenever this firing has a
        cancel check (plain macro or script `do`), so a panic during a
        long delay interrupts within one slice instead of blocking the
        worker for up to 60 s. No cancel check: single sleep."""
        check = cancelled if cancelled is not None else self._cancel_check
        if check is None:
            self._sleep(ms / 1000)
            return
        remaining = ms / 1000
        while remaining > 0:
            self._check_cancelled(check)
            chunk = min(remaining, 0.025)
            self._sleep(chunk)
            remaining -= chunk
        self._check_cancelled(check)

    @staticmethod
    def _require(fn, message):
        if fn is None: raise ActionError(message)
        return fn

    @staticmethod
    def _default_open(target: str) -> None:
        target = target.strip()
        if os.name == "nt":
            # Protocol URIs (ms-settings:), paths and registered app
            # names go through the shell association, never a command
            # line: a target containing & or quotes must stay inert
            # data (the old `cmd /c start` fallback could not promise
            # that for an imported config).
            resolved = resolve_open_target(target)
            try:
                os.startfile(resolved)  # noqa: S606 - user-configured target only
                return
            except OSError:
                pass
            if resolved != target:
                try:
                    os.startfile(target)
                    return
                except OSError:
                    pass
            raise ActionError(f"Windows could not open “{target}”")
        else:
            if Path(target).exists():
                subprocess.Popen(["xdg-open", target])
            else:
                raise ActionError(f"Not found: {target}")

def _app_paths_lookup(name: str) -> str:
    """Windows 'App Paths' registry: how calc.exe/notepad.exe/code.exe
    resolve by bare name. Empty string when not registered."""
    if os.name != "nt":
        return ""
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(
                        hive,
                        "Software\\Microsoft\\Windows\\CurrentVersion"
                        "\\App Paths\\" + name) as key:
                    value, _ = winreg.QueryValueEx(key, None)
                    if value:
                        return str(value).strip('"')
            except OSError:
                continue
    except Exception:
        pass
    return ""

def resolve_open_target(target: str, which=shutil.which,
                        app_paths=_app_paths_lookup) -> str:
    """Best filesystem path for a bare app name; the target unchanged
    for paths, protocol URIs and anything already resolvable."""
    target = (target or "").strip()
    if not target or "\\" in target or "/" in target or ":" in target:
        return target  # path or protocol URI: leave for the shell
    found = which(target)
    if found:
        return found
    if not target.lower().endswith(".exe"):
        found = which(target + ".exe")
        if found:
            return found
    registered = app_paths(target if target.lower().endswith(".exe")
                           else target + ".exe")
    return registered or target

# Keyware stability audit notes (Grok)

Branch: `fix/panic-align-stop` (from main)
Also: `tools/health-check` has the complete read-only health_check tool.

## Landed

### tools/health-check
- Full `tools/health_check.py` + `health_check.bat`
- OpenMutexW probe (does not create mutex)
- Self-PID exclusion, strong EnumWindows callback ref
- Log signatures matched to real `engine/service.py` / `config_store.py` strings
- Smoke-tested off Windows (skips Win32 sections cleanly)

## Finding: panic stop path

`detector.panic()` already emits `inject_up` effects **before** the `panic` effect, and `_dispatch` processes those first. Tests such as `test_service_panic_releases_replayed_keys` rely on that order.

`_on_panic` itself was thinner than `_stop_hook` / `_suspend_for_session`:
- Did not call `_copilot.reset()`
- Did not clear `paused` / `_suspended`
- Called `set_enabled(False)` only inside the deferred persist path and **discarded** its return value (usually empty after `detector.panic()`, but inconsistent with other stop paths)

### Recommended `_on_panic` (aligned with other stop paths)

```python
def _on_panic(self, from_hook: bool) -> None:
    """Drop the hook and release anything we injected so modifiers cannot stick.

    Order matches ``_stop_hook`` / ``_suspend_for_session``: release replayed
    keys first, then stop the hook. Persist is deferred off the hook thread.
    """
    self.clicker.stop_all("panic")
    self._cancel_executors()
    self._drain_actions()
    self.paused = False
    self._suspended = False
    with self._lock:
        self.config.enabled = False
        effects = self._detector.set_enabled(False)
        self._copilot.reset()
    self._dispatch(effects, from_hook=False)
    try:
        self.hook.stop()
    except Exception:
        pass
    self.hook_status = "off"

    def persist() -> None:
        try:
            self.store.save(self.config)
        except Exception as exc:
            self._put(UiMessage(kind="log", text=f"Could not save config: {exc}"))

    if from_hook:
        threading.Thread(target=persist, name="keyware-panic-save", daemon=True).start()
    else:
        persist()
    self._put(UiMessage(kind="panic", text="Panic switch pressed. Hooks released. Keyware is paused."))
```

## Engine design notes (healthy)

| Area | Assessment |
|------|------------|
| Hook thread | Classify only; fail-open on lock timeout (20 ms) |
| GuardedInjector | Never press/release modifiers the user still holds |
| PhysicalKeys | Only tracks physical hook events; OS reconcile drops stale downs |
| SilentHookDetector | Miss window + cooldown; reinstall on watchdog thread |
| decide_hook | Pure; 3 failures → pause/off |
| Session lock/UAC | stop → suspend → reinstall on unlock |

## Next checks

- Elevated window passthrough + replayed release across elevation boundary
- Replay queue ordering under heavy chord + panic
- Copilot fold (Win+Shift+F23) leave-behind on failed mask
- Any path that stops the hook without `release_replayed` + dispatch

## How to validate on Windows

```
tools\\health_check.bat
```

Paste `%APPDATA%\\Keyware\\health_report.txt` + keyware.log tail after a bad Start-menu click.

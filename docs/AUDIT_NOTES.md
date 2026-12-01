# Keyware stability audit notes (Grok)

**Not on main.** Branches:
- `tools/health-check` — health diagnostic tool
- `fix/panic-align-stop` — this audit + panic patch

## Landed

### tools/health-check
- Full `tools/health_check.py` + `health_check.bat`
- OpenMutexW probe (does not create mutex)
- Self-PID exclusion, strong EnumWindows callback ref
- Log signatures matched to real `engine/service.py` / `config_store.py` strings
- Smoke-tested off Windows

### fix/panic-align-stop
- `docs/AUDIT_NOTES.md` (this file)
- `patches/panic_align.patch` — apply against `engine/service.py` on main

## Finding: panic stop path

`detector.panic()` already emits `inject_up` **before** the `panic` effect; `_dispatch` processes ups first. Tests rely on that.

`_on_panic` was thinner than `_stop_hook` / `_suspend_for_session`:
- no `_copilot.reset()`
- no clear of `paused` / `_suspended`
- `set_enabled(False)` only in deferred persist, return value discarded

**Fix:** see `patches/panic_align.patch` — aligns order with other stop paths (release → stop → persist off hook thread).

## Checked healthy

| Area | Assessment |
|------|------------|
| Hook thread | Classify only; 20 ms lock timeout → fail-open |
| GuardedInjector | Never press/release modifiers user still holds |
| PhysicalKeys | Physical hook events only; OS reconcile drops stale downs |
| SilentHookDetector | Miss window + cooldown; reinstall on watchdog thread |
| decide_hook | Pure; 3 failures → pause/off |
| Session lock/UAC | `_suspend_for_session` releases replayed then stops |
| Elevated FG window | `note_integrity` releases replayed; passthrough observe |
| Integrity probe | OpenProcess ACCESS_DENIED only; fail-open on errors |
| Copilot fold | Pure state machine; stale tick 30s; service resets on stop/suspend |
| Config reload | `_adopt_config` under lock; start/stop hook as needed |
| Recording temp hook | Stops only if status != on |

## Minor edge (not patched)

`apply_session` reinstall path: when `action == reinstall` and `running` is still True, it `hook.stop()` then `_try_start_hook` without an explicit `release_replayed`. Normal unlock path goes through `_suspend_for_session` first (which does release). Low practical risk.

## How to validate on Windows

```
tools\\health_check.bat
```

Paste `%APPDATA%\\Keyware\\health_report.txt` + keyware.log tail after a bad Start-menu click.

Apply panic patch (from repo root on a branch from main):

```
git apply patches/panic_align.patch
```

(Or hand-edit `_on_panic` using the snippet in the first version of this doc.)

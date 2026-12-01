# Keyware stability audit notes (Grok)

**Not on main.** Branches:
- `tools/health-check` — health diagnostic tool
- `fix/panic-align-stop` — this audit + patches

## Landed

### tools/health-check
- Full `tools/health_check.py` + `health_check.bat`
- OpenMutexW probe (does not create mutex)
- Self-PID exclusion, strong EnumWindows callback ref
- Log signatures matched to real service/config_store strings
- Smoke-tested off Windows

### fix/panic-align-stop patches
| Patch | What |
|-------|------|
| `patches/panic_align.patch` | Align `_on_panic` with `_stop_hook` (release → stop → persist) |
| `patches/session_reinstall_release.patch` | `apply_session` reinstall: release replayed + reset Copilot before stop |

Apply from repo root on a branch from main:

```
git apply patches/panic_align.patch
git apply patches/session_reinstall_release.patch
```

## Findings fixed (in patches)

1. **Panic stop path** thinner than other stops — no copilot reset, no paused/suspended clear, set_enabled only in deferred persist.
2. **Session reinstall** when hook still `running` stopped without `release_replayed` (unlock normally goes via suspend; resume-with-running was the edge).

## Checked healthy

| Area | Assessment |
|------|------------|
| Hook thread | Classify only; 20 ms lock → fail-open |
| GuardedInjector | Blocks press/release of physical modifiers |
| PhysicalKeys | Hook-only tracking; OS reconcile drops stale downs |
| SilentHookDetector | Miss window + cooldown |
| decide_hook | Pure; 3 failures → pause/off |
| Session lock/UAC | suspend releases then stops |
| Elevated FG | note_integrity releases; passthrough observe |
| Integrity | ACCESS_DENIED only; fail-open |
| Copilot fold | Pure SM; 30s stale tick; reset on stop/suspend |
| Config reload | under lock; start/stop as needed |
| Workers | None sentinels + `_stop` Event; tick spin guard |
| Shutdown | release, stop hook, None to action/launch/replay queues |
| AutoClicker | 5 ms slices; always releases button on stop; one job at a time |

## Still optional / low priority

- Land patches as real `engine/service.py` commits on this branch (file is ~83 KB; patches are the portable form)
- PR into main when you want

## Validate on Windows

```
tools\\health_check.bat
```

Paste `%APPDATA%\\Keyware\\health_report.txt` + keyware.log tail after a bad Start-menu click.

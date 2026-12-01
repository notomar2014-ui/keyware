# grok/stability-final

Side branch (not main). Contains:

1. **tools/health_check.py** + **tools/health_check.bat** — read-only Windows diagnostic
2. **patches/** — apply onto main `engine/service.py`:
   - `panic_align.patch` — `_on_panic` releases injected keys + resets Copilot before stop
   - `session_reinstall_release.patch` — same on `apply_session` reinstall when hook still running

```
git apply patches/panic_align.patch
git apply patches/session_reinstall_release.patch
```

Review via PR into main when ready.

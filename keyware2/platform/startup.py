"""Start-with-Windows via HKCU Run key (per-user, no admin needed)."""
from __future__ import annotations
import os, sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "Keyware"
# Must equal the windows.startupTask TaskId in store/AppxManifest.xml.
STARTUP_TASK_ID = "KeywareStartup"

def _command(start_minimized: bool = True) -> str:
    """Run-key command. --background is encoded here (not re-decided
    at launch) so an explicit `main.py --background` always hides,
    while the Start-minimized setting controls only sign-in launches."""
    exe = Path(sys.executable)
    suffix = " --background" if start_minimized else ""
    if exe.name.lower().startswith("python"):
        main = Path(__file__).resolve().parents[2] / "main.py"
        return f'"{exe}" "{main}"{suffix}'
    return f'"{exe}"{suffix}'

def set_start_with_windows(enabled: bool,
                           start_minimized: bool = True) -> bool:
    """True if applied. False on non-Windows or registry failure.

    Packaged (MSIX) installs: the manifest startupTask owns sign-in
    launch and the HKCU Run key is virtualised, so writing it would
    create a duplicate/stale entry.  Report success without touching
    the registry; the user controls the task in Windows Settings >
    Apps > Startup.  (In-app toggling via the StartupTask API needs
    the winrt runtime on Windows and is a packaging-pass item.)"""
    if os.name != "nt":
        return False
    from ..core.updates import is_packaged
    if is_packaged():
        return True
    try:
        import winreg
        # CreateKeyEx: the Run key normally exists, but a stripped
        # profile without it should not make the toggle fail.
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ,
                                  _command(start_minimized))
            else:
                try:
                    winreg.DeleteValue(key, VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False

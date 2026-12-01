"""Keyware health check: find zombie instances, stale shortcuts, and log signatures.

Read-only. Run this on the Windows PC that shows the problem:

    tools\\health_check.bat        (double-click, keeps the window open)

or from a terminal:

    python tools\\health_check.py

Nothing is killed, deleted, or written except one report file,
``%APPDATA%\\Keyware\\health_report.txt``, so it can be pasted into an issue
or a coding-agent prompt.

Checks, in order:

1. Running Keyware processes (Keyware.exe, pythonw.exe with keyware on its
   command line) and whether each owns a window titled "Keyware". A process
   with no window at all is a zombie: it holds the single-instance mutex
   (``Local\\Keyware.single``), so every Start-menu click silently exits.
   A *hidden* window is normal — that is tray mode.
2. Whether that mutex is held even when no process was found.
3. Start menu / Desktop shortcut targets: do they still point at a real exe?
4. The HKCU Run value (Start with Windows): does its target still exist?
5. ``keyware.log`` signature counts (hook failures, silent hook removal,
   skipped keys, config trouble) and ``error.log`` (any content = a crash).
6. ``config.json``: parseable? Keyware enabled? dry run?
7. Package versions of the Python that runs this script, with a warning when
   customtkinter 6.x is installed (Keyware's UI is written for 5.2.x).

Off Windows, the Windows-only checks report "skipped" and the rest still run,
so the script can be smoke-tested in a development sandbox.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

APP_DIRNAME = "Keyware"
MUTEX_NAME = "Local\\Keyware.single"
WINDOW_TITLE = "Keyware"
REPORT_NAME = "health_report.txt"

# Patterns matched against the tail of keyware.log. Labels are for the report;
# the regexes track the real messages written by engine/service.py.
SIGNATURES = (
    # Order matters only for display; each pattern is counted independently against the log tail.
    # Strings match engine/service.py and engine/config_store.py log lines.
    ("hook failed to start or install", r"Hook failed \("),  # "Hook failed (exc). Keyware stayed off."
    ("watchdog gave up: Keyware turned itself OFF", r"failed to reinstall"),
    ("Windows silently removed the hook (keys stopped)", r"went quiet"),
    ("hook was reinstalled after a loss", r"Hook reinstalled"),
    ("hook unavailable on this PC", r"keyboard hook cannot run"),
    ("keys dropped to keep the keyboard responsive", r"Skipped a key"),
    ("config file trouble", r"Config was unreadable"),
    ("binding auto-armed Keyware", r"Keyware was OFF"),
    ("input engine error (key passed through)", r"Input engine error"),
)

findings: list[tuple[str, str]] = []  # (severity, message)


def note(severity: str, message: str) -> None:
    findings.append((severity, message))
    print(f"  [{severity}] {message}")


def section(title: str) -> None:
    print(f"\n== {title} " + "=" * max(4, 62 - len(title)))


def appdata_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / APP_DIRNAME
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / APP_DIRNAME.lower()


def is_windows() -> bool:
    return sys.platform == "win32"


def _powershell(command: str, timeout: int = 20) -> str:
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True, text=True, timeout=timeout, creationflags=flags, shell=False,
        )
        return completed.stdout or ""
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return ""

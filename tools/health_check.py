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
    ("hook failed to start or install", r"Hook failed"),
    ("watchdog gave up: Keyware turned itself OFF", r"failed to reinstall"),
    ("Windows silently removed the hook (keys stopped)", r"went quiet"),
    ("hook was reinstalled after a loss", r"Hook reinstalled"),
    ("hook unavailable on this PC", r"keyboard hook cannot run"),
    ("keys dropped to keep the keyboard responsive", r"Skipped a key"),
    ("config file trouble", r"Config was unreadable"),
    ("binding auto-armed Keyware", r"Keyware was OFF"),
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


def _json_rows(text: str) -> list[dict]:
    text = (text or "").strip()
    if not text:
        return []
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return []
    if isinstance(payload, dict):
        return [payload]
    return [row for row in payload if isinstance(row, dict)]


def _looks_like_keyware_app(name: str, command: str) -> bool:
    """True for the real app, not tools or arbitrary paths that contain 'keyware'."""
    name_l = name.lower()
    cmd_l = command.lower()
    if name_l == "keyware.exe":
        return True
    # Packaged / portable launchers and the source entry points.
    markers = (
        "keyware.exe",
        "keyware.pyw",
        "\\main.py",
        "/main.py",
        " main.py",
    )
    if any(marker in cmd_l for marker in markers):
        # Exclude this diagnostic and other tools under tools\\.
        if "health_check" in cmd_l or "\\tools\\" in cmd_l or "/tools/" in cmd_l:
            return False
        return True
    return False


# --- 1. processes and windows -------------------------------------------------

def keyware_processes() -> list[dict]:
    """(pid, name, commandline) for Keyware.exe and python processes running the app."""
    if not is_windows():
        print("  (skipped: not Windows)")
        return []
    rows = _json_rows(_powershell(
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -in 'Keyware.exe','pythonw.exe','python.exe' } | "
        "Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress"
    ))
    me = os.getpid()
    found = []
    for row in rows:
        command = str(row.get("CommandLine") or "")
        name = str(row.get("Name") or "")
        try:
            pid = int(row.get("ProcessId") or 0)
        except (TypeError, ValueError):
            pid = 0
        if pid == me or pid <= 0:
            continue
        if _looks_like_keyware_app(name, command):
            found.append({"pid": pid, "name": name, "cmd": command})
    return found


def keyware_window_pids() -> dict[int, list[str]]:
    """pids that own a top-level window titled "Keyware" (hidden ones count)."""
    if not is_windows():
        return {}
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    EnumWindows = user32.EnumWindows
    EnumWindows.argtypes = (WNDENUMPROC, ctypes.c_void_p)
    GetWindowTextW = user32.GetWindowTextW
    GetWindowTextW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int)
    GetWindowTextW.restype = ctypes.c_int
    GetWindowThreadProcessId = user32.GetWindowThreadProcessId
    GetWindowThreadProcessId.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32))
    IsWindowVisible = user32.IsWindowVisible
    IsWindowVisible.argtypes = (ctypes.c_void_p,)
    found: dict[int, list[str]] = {}

    def visit(hwnd, _extra):
        buffer = ctypes.create_unicode_buffer(256)
        size = GetWindowTextW(hwnd, buffer, 256)
        title = buffer.value if size else ""
        if title != WINDOW_TITLE:
            return True
        pid = ctypes.c_uint32(0)
        GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        state = "visible" if IsWindowVisible(hwnd) else "hidden (tray)"
        found.setdefault(int(pid.value), []).append(state)
        return True

    # Keep a strong reference so the callback is not GC'd during EnumWindows.
    callback = WNDENUMPROC(visit)
    EnumWindows(callback, None)
    return found


def mutex_held() -> str:
    """\"held\" / \"free\" / \"unknown\" for Local\\Keyware.single.

    Uses OpenMutexW so a free mutex is never created. Creating would race with a
    simultaneous Keyware launch and make the new instance exit as a duplicate.
    """
    if not is_windows():
        return "unknown"
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # SYNCHRONIZE = 0x00100000 — enough to open and close, no ownership change.
        SYNCHRONIZE = 0x00100000
        kernel32.OpenMutexW.argtypes = (ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p)
        kernel32.OpenMutexW.restype = ctypes.c_void_p
        kernel32.SetLastError(0)
        handle = kernel32.OpenMutexW(SYNCHRONIZE, False, MUTEX_NAME)
        if handle:
            kernel32.CloseHandle(handle)
            return "held"
        # ERROR_FILE_NOT_FOUND (2) = no mutex. Anything else = unknown.
        err = ctypes.get_last_error()
        if err in (2, 0):
            return "free"
        return "unknown"
    except Exception:
        return "unknown"


def check_processes() -> None:
    section("1. Running Keyware processes, windows, single-instance mutex")
    procs = keyware_processes()
    windows = keyware_window_pids()
    mutex = mutex_held()
    print(f"  mutex {MUTEX_NAME}: {mutex}")
    if not procs:
        print("  No Keyware process is running.")
        note("INFO", "Keyware is not running right now, so nothing can react to your keys. Start it once and watch this check again.")
        if mutex == "held":
            note("HIGH", "The single-instance mutex is held but no Keyware process was found. A process may be dying while holding it, or it belongs to another session. Sign out and back in if Start menu clicks do nothing.")
        return
    zombies = []
    for proc in procs:
        owned = windows.get(proc["pid"], [])
        state = ", ".join(owned) if owned else "no window"
        cmd = proc["cmd"]
        short = cmd if len(cmd) <= 90 else cmd[:87] + "..."
        print(f"  PID {proc['pid']}  {proc['name']}  [{state}]")
        print(f"      {short}")
        if not owned:
            zombies.append(proc)
    if zombies:
        for proc in zombies:
            note("HIGH",
                 f"PID {proc['pid']} ({proc['name']}) is running but owns no Keyware window: a zombie or a "
                 f"hung instance. It holds the single-instance mutex, so every Start-menu click exits silently. "
                 f"Fix: taskkill /PID {proc['pid']} /F   (then start Keyware again)")
    else:
        print("  Every Keyware process owns a window (hidden = tray mode, normal).")
    if len(procs) > 1 and not zombies:
        note("MEDIUM", f"{len(procs)} Keyware processes are alive; only one should be. The extras exit on their own; if they linger, note their start order.")


# --- 2. shortcuts and autostart ------------------------------------------------

SHORTCUTS = (
    r"%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Keyware.lnk",
    r"%USERPROFILE%\\Desktop\\Keyware.lnk",
    r"%USERPROFILE%\\OneDrive\\Desktop\\Keyware.lnk",
)


def _expand(text: str) -> Path:
    return Path(os.path.expandvars(str(text)))


def _ps_single_quoted(path: Path) -> str:
    """PowerShell single-quoted string; double any embedded single quotes."""
    return "'" + str(path).replace("'", "''") + "'"


def check_shortcuts() -> None:
    section("2. Shortcuts and Start-with-Windows target")
    if not is_windows():
        print("  (skipped: not Windows)")
        return
    targets_seen: set[str] = set()
    for raw in SHORTCUTS:
        link = _expand(raw)
        if not link.exists():
            continue
        target = ""
        try:
            target = _powershell(
                f"(New-Object -ComObject WScript.Shell).CreateShortcut({_ps_single_quoted(link)}).TargetPath"
            ).strip()
        except Exception:
            target = ""
        ok = bool(target) and _expand(target).exists()
        print(f"  {link}")
        print(f"      -> {target or '<unreadable>'}  {'OK' if ok else 'MISSING'}")
        if target:
            targets_seen.add(target)
        if not ok:
            note("HIGH", f"Shortcut {link} points at '{target or '?'}' which does not exist. Clicking it can do nothing or start nothing. Rebuild it: python tools\\make_shortcuts.py <path\\to\\Keyware.exe>")
        elif len(targets_seen) > 1:
            note("MEDIUM", "Shortcuts point at different Keyware copies. One install may be stale and reveal the other's window.")
    if not targets_seen:
        print("  No Keyware shortcuts found in the usual places.")
    run_value = _run_key_value()
    if run_value is not None:
        print(f"  HKCU...\\Run\\Keyware = {run_value}")
        # First quoted path, or the first whitespace-separated token.
        match = re.match(r'\s*"([^"]+)"|\s*(\S+)', run_value)
        exe = (match.group(1) or match.group(2) or "").strip() if match else ""
        if exe and not _expand(exe).exists():
            note("MEDIUM", f"Start with Windows points at '{exe}' which does not exist. Keyware will fail to start at sign-in until it is re-saved in Settings.")


def _run_key_value() -> str | None:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ) as key:
            value, _kind = winreg.QueryValueEx(key, "Keyware")
            return str(value)
    except OSError:
        return None
    except Exception:
        return None


# --- 3. logs -------------------------------------------------------------------

def tail(path: Path, lines: int) -> list[str]:
    """Last N lines without requiring the whole file in memory for huge logs."""
    try:
        size = path.stat().st_size
    except OSError:
        return []
    if size <= 0:
        return []
    # Read at most the last ~512 KiB; enough for several thousand typical log lines.
    read_from = max(0, size - 512 * 1024)
    try:
        with path.open("rb") as handle:
            handle.seek(read_from)
            data = handle.read()
    except OSError:
        return []
    text = data.decode("utf-8", errors="replace")
    if read_from > 0:
        # Drop the partial first line after a mid-file seek.
        nl = text.find("\n")
        if nl != -1:
            text = text[nl + 1 :]
    content = text.splitlines()
    return content[-lines:]


def check_logs() -> None:
    section("3. Logs in " + str(appdata_dir()))
    folder = appdata_dir()
    log = folder / "keyware.log"
    if not log.exists():
        print("  keyware.log not found (Keyware may never have run on this PC).")
        return
    lines = tail(log, 4000)
    print(f"  keyware.log: {len(lines)} lines read (tail).")
    for label, pattern in SIGNATURES:
        hits = [line for line in lines if re.search(pattern, line, re.IGNORECASE)]
        if not hits:
            continue
        print(f"  {len(hits):>4}x  {label}")
        print(f"        last: {hits[-1].strip()[:120]}")
        if "turned itself OFF" in label or "silently removed" in label:
            note("HIGH", f"{label}: {len(hits)} occurrences in the log tail. Example: {hits[-1].strip()[:110]}")
        elif "keys dropped" in label and len(hits) > 5:
            note("MEDIUM", f"{label}: {len(hits)} times. Something (often antivirus or a busy disk) is contending with the hook.")
    error = folder / "error.log"
    if error.exists():
        body = tail(error, 40)
        print(f"\n  error.log EXISTS — a Python crash was written ({error}):")
        for line in body:
            print(f"      {line[:130]}")
        note("HIGH", f"error.log exists at {error}. Its content is the crash traceback — include it in the bug report.")
    else:
        print("  error.log: not present (no written crash tracebacks).")
    print("\n  Last 10 log lines:")
    for line in tail(log, 10):
        print(f"      {line[:130]}")


# --- 4. config -------------------------------------------------------------------

def check_config() -> None:
    section("4. config.json")
    path = appdata_dir() / "config.json"
    if not path.exists():
        print(f"  {path} does not exist yet (defaults will be created on first run).")
        return
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        note("HIGH", f"config.json is unreadable ({exc}). Keyware falls back to defaults; your bindings may look gone.")
        return
    if not isinstance(raw, dict):
        note("HIGH", "config.json root is not an object. Keyware will fall back to defaults.")
        return
    enabled = bool(raw.get("enabled"))
    dry_run = bool(raw.get("dry_run"))
    print(f"  enabled={enabled}  dry_run={dry_run}  version={raw.get('version')}")
    print(f"  bindings: {sum(len(p.get('bindings') or []) for p in raw.get('profiles', []) if isinstance(p, dict))}"
          f" in {len(raw.get('profiles', []))} profiles")
    if not enabled:
        note("INFO", "config.enabled is false: Keyware starts OFF and no binding fires until you turn it on.")
    if dry_run:
        note("MEDIUM", "dry_run is true: every key is logged and passed through, nothing is remapped. Turn it off in Settings.")


# --- 5. package versions ---------------------------------------------------------

PACKAGES = ("customtkinter", "pynput", "pystray", "pillow", "pyinstaller")


def check_packages() -> None:
    section("5. Package versions of this Python")
    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as get_version

    print(f"  python {sys.version.split()[0]}  ({sys.executable})")
    in_venv = ".venv" in sys.executable or "venv" in sys.executable
    print(f"  running inside a virtualenv: {in_venv}")
    for package in PACKAGES:
        try:
            print(f"  {package}=={get_version(package)}")
        except PackageNotFoundError:
            print(f"  {package}: not installed here")
    try:
        ctk = get_version("customtkinter")
        if int(ctk.split(".")[0]) >= 6:
            note("HIGH",
                 f"customtkinter {ctk} is installed. Keyware's UI was written for 5.2.x; CTk 6 changed "
                 "configure()/cget(), focus behavior and scrollable frames. Recreate the venv with "
                 "customtkinter==5.2.2 pinned (see requirements.txt), or rebuild the exe with it.")
    except PackageNotFoundError:
        pass
    except (ValueError, IndexError):
        pass


# --- 6. verdict -------------------------------------------------------------------

def packaged() -> bool:
    """Whether *this* process has an MSIX package identity (not Keyware's)."""
    if not is_windows():
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # GetCurrentPackageFullName(uint32* length, char16* buffer)
        kernel32.GetCurrentPackageFullName.argtypes = (
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
        )
        kernel32.GetCurrentPackageFullName.restype = ctypes.c_int32
        length = ctypes.c_uint32(0)
        # ERROR_INSUFFICIENT_BUFFER (122) means a package name exists.
        result = int(kernel32.GetCurrentPackageFullName(ctypes.byref(length), None))
        return result == 122
    except Exception:
        return False


def verdict() -> None:
    section("Verdict")
    if not findings:
        print("  No problems found by this check. The next failing click should be captured by")
        print("  running this script again immediately after it happens.")
        return
    for severity, message in findings:
        print(f"  [{severity}] {message}")
    print("\n  Paste this report (and keyware.log tail) into the coding-agent prompt or a new issue.")


def main() -> int:
    findings.clear()
    print(f"Keyware health check  {time.strftime('%Y-%m-%d %H:%M:%S')}  "
          f"(checker: {'MSIX package' if packaged() else 'portable/source'})")
    check_processes()
    check_shortcuts()
    check_logs()
    check_config()
    check_packages()
    verdict()

    report = appdata_dir() / REPORT_NAME
    try:
        report.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "Keyware health check report (generated by tools/health_check.py)",
            f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"Platform: {'Windows' if is_windows() else sys.platform}  "
            f"(checker: {'MSIX package' if packaged() else 'portable/source'})",
            "",
        ]
        if findings:
            lines += [f"[{severity}] {message}" for severity, message in findings]
        else:
            lines.append("No problems found by this check.")
        lines += ["", f"Report file: {report}"]
        report.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"\nReport written to {report}")
    except Exception:
        print("\n(Could not write the report file; the summary above is the whole result.)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

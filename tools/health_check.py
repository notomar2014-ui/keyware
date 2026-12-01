"""Keyware health check: zombies, mutex, shortcuts, logs, config, packages.

Read-only. Run on the Windows PC that shows the problem:

    tools\\health_check.bat
    python tools\\health_check.py

Writes only %APPDATA%\\Keyware\\health_report.txt (paste into an issue or agent prompt).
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

# Substrings match real log lines from engine/service.py and engine/config_store.py.
SIGNATURES = (
    ("hook failed to start or install", r"Hook failed \("),
    ("watchdog gave up: Keyware turned itself OFF", r"failed to reinstall"),
    ("Windows silently removed the hook (keys stopped)", r"went quiet"),
    ("hook was reinstalled after a loss", r"Hook reinstalled"),
    ("hook unavailable on this PC", r"keyboard hook cannot run"),
    ("keys dropped to keep the keyboard responsive", r"Skipped a key"),
    ("config file trouble", r"Config was unreadable"),
    ("binding auto-armed Keyware", r"Keyware was OFF"),
    ("input engine error (key passed through)", r"Input engine error"),
)

findings: list[tuple[str, str]] = []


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


def mutex_held() -> bool | None:
    """True if Local\\Keyware.single is held. Uses OpenMutexW (does not create)."""
    if not is_windows():
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenMutexW.argtypes = (ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p)
        kernel32.OpenMutexW.restype = ctypes.c_void_p
        SYNCHRONIZE = 0x00100000
        handle = kernel32.OpenMutexW(SYNCHRONIZE, False, MUTEX_NAME)
        if handle:
            kernel32.CloseHandle(handle)
            return True
        return False
    except Exception:
        return None


def check_processes() -> None:
    section("Processes & single-instance mutex")
    if not is_windows():
        print("  (skipped — not Windows)")
        return
    try:
        me = os.getpid()
    except Exception:
        me = -1

    ps_cmd = r"""
$procs = Get-CimInstance Win32_Process | Where-Object {
  $_.Name -match '^(Keyware\.exe|pythonw?\.exe)$' -and
  ($_.Name -eq 'Keyware.exe' -or ($_.CommandLine -and $_.CommandLine -match 'keyware'))
}
$procs | ForEach-Object { "{0}`t{1}`t{2}" -f $_.ProcessId, $_.Name, ($_.CommandLine -replace "`n"," ") }
"""
    raw = _powershell(ps_cmd)
    rows = [line.split("\t", 2) for line in raw.splitlines() if line.strip()]
    rows = [(int(p), n, c) for p, n, c in rows if p.isdigit()]
    rows = [(p, n, c) for p, n, c in rows if p != me]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p), ctypes.c_void_p]
    user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    user32.IsWindowVisible.argtypes = [ctypes.c_void_p]

    windows_by_pid: dict[int, list[tuple[str, bool]]] = {}

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def enum_cb(hwnd, _lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value or ""
        if WINDOW_TITLE.lower() not in title.lower():
            return True
        pid = ctypes.c_uint32(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        visible = bool(user32.IsWindowVisible(hwnd))
        windows_by_pid.setdefault(int(pid.value), []).append((title, visible))
        return True

    _enum_cb_ref = enum_cb  # strong ref so GC does not collect during EnumWindows
    try:
        user32.EnumWindows(_enum_cb_ref, 0)
    except Exception as exc:
        note("warn", f"EnumWindows failed: {exc}")

    if not rows:
        print("  No Keyware processes found.")
        held = mutex_held()
        if held is True:
            note("critical", f"Mutex {MUTEX_NAME} is held but no Keyware process was found (orphaned lock).")
        elif held is False:
            print(f"  Mutex {MUTEX_NAME} is free.")
        else:
            print("  (could not probe mutex)")
        return

    for pid, name, cmdline in rows:
        wins = windows_by_pid.get(pid, [])
        if not wins:
            note("critical", f"PID {pid} ({name}) has no Keyware window — likely a zombie holding the mutex.")
        else:
            visible = any(v for _, v in wins)
            titles = ", ".join(t for t, _ in wins)
            mode = "visible" if visible else "hidden (tray mode — normal)"
            print(f"  PID {pid} ({name}): window(s) [{titles}] — {mode}")
        if cmdline:
            print(f"    cmd: {cmdline[:120]}")

    held = mutex_held()
    if held is True:
        print(f"  Mutex {MUTEX_NAME} is held (expected while a process is alive).")
    elif held is False:
        note("warn", f"Processes found but mutex {MUTEX_NAME} is free — unusual.")
    else:
        print("  (could not probe mutex)")


def _expand(text: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(text)))


def check_shortcuts() -> None:
    section("Shortcuts & Start with Windows")
    if not is_windows():
        print("  (skipped — not Windows)")
        return

    candidates = [
        r"%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Keyware.lnk",
        r"%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Keyware\\Keyware.lnk",
        r"%USERPROFILE%\\Desktop\\Keyware.lnk",
        r"%PUBLIC%\\Desktop\\Keyware.lnk",
        r"%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\Keyware.lnk",
    ]
    found_any = False
    for raw in candidates:
        path = _expand(raw)
        if not path.exists():
            continue
        found_any = True
        target = _resolve_lnk(path)
        if not target:
            note("warn", f"Shortcut exists but target unreadable: {path}")
            continue
        if not Path(target).exists():
            note("critical", f"Stale shortcut: {path} -> {target} (missing)")
        else:
            print(f"  OK {path.name} -> {target}")
    if not found_any:
        print("  No Keyware .lnk files found in common Start Menu / Desktop locations.")

    run_cmd = r"""
$v = Get-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'Keyware' -ErrorAction SilentlyContinue
if ($v) { $v.Keyware } else { '' }
"""
    run_val = _powershell(run_cmd).strip().strip('"')
    if not run_val:
        print("  HKCU Run: Keyware not set (Start with Windows off or managed by MSIX).")
        return
    exe_part = run_val.split(" --")[0].strip().strip('"')
    if not Path(exe_part).exists():
        note("critical", f"HKCU Run points at missing target: {run_val}")
    else:
        print(f"  HKCU Run OK: {run_val}")


def _resolve_lnk(path: Path) -> str:
    cmd = (
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{path}'); "
        f"$s.TargetPath"
    )
    return _powershell(cmd).strip()


def check_logs() -> None:
    section("Logs")
    base = appdata_dir()
    keyware_log = base / "keyware.log"
    error_log = base / "error.log"

    if error_log.exists():
        try:
            body = error_log.read_text(encoding="utf-8", errors="replace").strip()
        except Exception as exc:
            note("warn", f"Could not read error.log: {exc}")
            body = ""
        if body:
            note("critical", f"error.log has content ({len(body)} chars) — a prior crash was recorded.")
            print("  --- error.log tail ---")
            print("\n".join(body.splitlines()[-15:]))
        else:
            print("  error.log is empty (good).")
    else:
        print("  No error.log yet.")

    if not keyware_log.exists():
        print("  No keyware.log yet.")
        return
    try:
        text = keyware_log.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        note("warn", f"Could not read keyware.log: {exc}")
        return
    if len(text) > 200_000:
        text = text[-200_000:]
    print(f"  keyware.log size ~{keyware_log.stat().st_size} bytes (analyzing tail)")
    for label, pattern in SIGNATURES:
        count = len(re.findall(pattern, text))
        if count:
            severity = "critical" if count >= 3 or "failed" in label or "quiet" in label else "warn"
            note(severity, f"{label}: {count} time(s) in log tail")
        else:
            print(f"  {label}: 0")


def check_config() -> None:
    section("Config")
    path = appdata_dir() / "config.json"
    if not path.exists():
        note("warn", f"config.json not found at {path}")
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        note("critical", f"config.json is not parseable: {exc}")
        return
    enabled = data.get("enabled")
    dry = data.get("dry_run")
    print(f"  enabled={enabled!r}  dry_run={dry!r}")
    if enabled is False:
        note("warn", "Keyware is disabled in config (enabled=false).")
    if dry is True:
        note("warn", "Dry run is ON — keys are logged, not remapped.")
    if not isinstance(data.get("profiles"), list):
        note("warn", "config profiles field missing or not a list.")


def check_packages() -> None:
    section("Python packages (this interpreter)")
    print(f"  Python {sys.version.split()[0]}  {sys.executable}")
    for name in ("customtkinter", "pynput", "pillow"):
        try:
            mod = __import__(name if name != "pillow" else "PIL")
            ver = getattr(mod, "__version__", "?")
            print(f"  {name}: {ver}")
            if name == "customtkinter":
                major = str(ver).split(".")[0]
                if major == "6":
                    note("warn", "customtkinter 6.x installed; Keyware UI targets 5.2.x.")
        except ImportError:
            print(f"  {name}: (not installed in this interpreter)")


def packaged() -> bool:
    if not is_windows():
        return False
    try:
        length = ctypes.c_uint32(0)
        return int(ctypes.windll.kernel32.GetCurrentPackageFullName(ctypes.byref(length), None)) in (122, 0)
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
    print(
        f"Keyware health check  {time.strftime('%Y-%m-%d %H:%M:%S')}  "
        f"({'MSIX package' if packaged() else 'portable/source'})"
    )
    check_processes()
    check_shortcuts()
    check_logs()
    check_config()
    check_packages()
    verdict()

    report = appdata_dir() / REPORT_NAME
    try:
        report.parent.mkdir(parents=True, exist_ok=True)
        lines = ["Keyware health check report (generated by tools/health_check.py)", ""]
        lines += [f"[{severity}] {message}" for severity, message in findings]
        lines += ["", f"Report file: {report}"]
        report.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"\nReport written to {report}")
    except Exception:
        print("\n(Could not write the report file; the summary above is the whole result.)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""One Keyware process per Windows session.

Two running copies would both install hooks and every binding would
fire twice, so a second launch reveals the running window and exits.
The mutex name is shared with Keyware 1.x on purpose: v1 and v2 must
never remap at the same time either (quit v1 before testing v2).
Non-Windows is a no-op so development/preview runs are unaffected.

Reveal (audit 2.5): ShowWindow alone cannot un-withdraw a Tk window
hidden to the tray — Tk still believes it is withdrawn. v1 solved
this with a named activate event the running instance listens for
(and an ack so the second process stays alive for the foreground
hand-off); v2 now speaks the same protocol, so a second launch
reveals a tray-hidden v1 or v2 window properly, and vice versa.
"""
from __future__ import annotations
import os, re, threading
from typing import Callable

MUTEX_NAME = "Local\\Keyware.single"  # shared with v1: never double-hook
ACTIVATE_EVENT_NAME = "Local\\Keyware.activate"      # shared with v1
ACK_EVENT_NAME = "Local\\Keyware.activate.ack"       # shared with v1
ERROR_ALREADY_EXISTS = 183

def _kernel32():
    """kernel32 with 64-bit-safe handle signatures (ctypes otherwise
    truncates HANDLE returns to 32-bit ints)."""
    import ctypes
    kernel32 = ctypes.windll.kernel32
    for name in ("CreateMutexW", "CreateEventW", "OpenEventW"):
        fn = getattr(kernel32, name)
        fn.restype = ctypes.c_void_p
        fn.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p] \
            if name != "OpenEventW" else \
            [ctypes.c_ulong, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.SetEvent.argtypes = [ctypes.c_void_p]
    kernel32.ResetEvent.argtypes = [ctypes.c_void_p]
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p,
                                             ctypes.c_ulong]
    return kernel32

class SingleInstance:
    def __init__(self):
        self._handle = None
        self.acquired = True

    def acquire(self) -> bool:
        """True if this process is the one instance (or non-Windows)."""
        if os.name != "nt":
            return True
        try:
            kernel32 = _kernel32()
            handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
            if not handle:
                return True  # cannot tell; do not block the launch
            if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
                kernel32.CloseHandle(handle)
                self.acquired = False
                return False
            self._handle = handle
            return True
        except Exception:
            return True

    def release(self) -> None:
        if self._handle:
            try:
                _kernel32().CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None

def is_keyware_title(title: str) -> bool:
    """v1's window is titled exactly "Keyware"; v2's is
    "Keyware 2.5.0 — Make your keys your own". Anything else that
    merely starts with the word (a browser tab, a document) is not
    the running instance and must not be "revealed" instead."""
    title = (title or "").strip()
    return title == "Keyware" or bool(
        re.match(r"Keyware \d+\.\d+\.\d+ — ", title))

def signal_activate_existing(timeout_ms: int = 1000) -> bool:
    """Ask the running instance to show its window (see module
    docstring). True if the event was signalled."""
    if os.name != "nt":
        return False
    try:
        kernel32 = _kernel32()
        EVENT_ALL_ACCESS = 0x1F0003
        ack = kernel32.CreateEventW(None, True, False, ACK_EVENT_NAME)
        event = kernel32.OpenEventW(EVENT_ALL_ACCESS, False,
                                    ACTIVATE_EVENT_NAME)
        if not event:
            # Running instance may still be creating its window/event.
            event = kernel32.CreateEventW(None, True, False,
                                          ACTIVATE_EVENT_NAME)
        if not event:
            if ack:
                kernel32.CloseHandle(ack)
            return False
        if ack:
            kernel32.ResetEvent(ack)
        kernel32.SetEvent(event)
        if ack:
            # Stay alive briefly so the foreground hand-off is valid
            # while the running instance deiconifies on its Tk thread.
            kernel32.WaitForSingleObject(ack, timeout_ms)
            kernel32.CloseHandle(ack)
        kernel32.CloseHandle(event)
        return True
    except Exception:
        return False

def start_activate_listener(on_activate: Callable[[], None]):
    """Listen for second launches asking us to show the window.
    Returns the daemon thread, or None off Windows / on failure.
    The callback fires on the listener thread; marshal to Tk."""
    if os.name != "nt":
        return None
    try:
        kernel32 = _kernel32()
        event = kernel32.CreateEventW(None, True, False,
                                      ACTIVATE_EVENT_NAME)
        ack = kernel32.CreateEventW(None, True, False, ACK_EVENT_NAME)
        if not event:
            return None
    except Exception:
        return None
    def listen():
        while True:
            if kernel32.WaitForSingleObject(event, 0xFFFFFFFF) != 0:
                return
            kernel32.ResetEvent(event)
            try:
                on_activate()
            except Exception:
                pass
            if ack:
                kernel32.SetEvent(ack)
    thread = threading.Thread(target=listen, name="keyware-activate",
                              daemon=True)
    thread.start()
    return thread

def reveal_existing_window() -> bool:
    """Bring the running Keyware window to the front (restoring it if
    minimised/hidden to tray). Best effort; False if not found."""
    if os.name != "nt":
        return False
    signalled = signal_activate_existing()
    try:
        import ctypes
        import ctypes.wintypes as wt
        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def enum_proc(hwnd, _lparam):
            length = user32.GetWindowTextLengthW(hwnd)
            if length:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if is_keyware_title(buf.value):
                    found.append(hwnd)
                    return False
            return True

        user32.EnumWindows(enum_proc, 0)
        if not found:
            return signalled
        hwnd = found[0]
        # SW_RESTORE for minimised, SW_SHOW otherwise (restore would
        # un-maximise a maximised window).
        user32.ShowWindow(hwnd, 9 if user32.IsIconic(hwnd) else 5)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return signalled

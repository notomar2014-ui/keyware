"""Windows low-level keyboard/mouse hooks + SendInput (ctypes, no admin).

Safety: unbound keys are never swallowed (engine decides per event),
injected events are ignored, panic chord handled in the engine, hook
callback does no I/O and no action execution. Import-safe on non-Windows.
"""
from __future__ import annotations
import os, sys, threading, time
from ..core.engine import KeyEvent, TriggerEngine

IS_WINDOWS = os.name == "nt"

VK_NAMES = {0x08: "backspace", 0x09: "tab", 0x0D: "enter", 0x10: "shift",
            0x11: "ctrl", 0x12: "alt", 0x13: "pause", 0x14: "caps_lock",
            0x1B: "esc", 0x20: "space", 0x21: "page_up", 0x22: "page_down",
            0x23: "end", 0x24: "home", 0x25: "left", 0x26: "up", 0x27: "right",
            0x28: "down", 0x2C: "print_screen", 0x2D: "insert", 0x2E: "delete",
            0x5B: "win", 0x5C: "win", 0x5D: "menu", 0x90: "num_lock",
            0x91: "scroll_lock", 0xA0: "shift", 0xA1: "shift", 0xA2: "ctrl",
            0xA3: "ctrl", 0xA4: "alt", 0xA5: "alt", 0xAD: "volume_mute",
            0xAE: "volume_down", 0xAF: "volume_up", 0xB0: "media_next",
            0xB1: "media_prev", 0xB2: "media_stop", 0xB3: "media_play_pause"}
VK_NAMES.update({0x70 + i: f"f{i+1}" for i in range(24)})
VK_NAMES.update({ord(c): c.lower() for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"})
VK_NAMES.update({0x60 + i: f"numpad{i}" for i in range(10)})
VK_NAMES.update({0x6A: "numpad_multiply", 0x6B: "numpad_add",
                 0x6D: "numpad_subtract", 0x6E: "numpad_decimal",
                 0x6F: "numpad_divide",
                 0xBA: "semicolon", 0xBB: "equals", 0xBC: "comma",
                 0xBD: "minus", 0xBE: "period", 0xBF: "slash",
                 0xC0: "backtick", 0xDB: "bracket_left", 0xDC: "backslash",
                 0xDD: "bracket_right", 0xDE: "quote"})
# Preferred VK to inject when several hardware keys share one name
# (left-hand modifiers, so chords look like a real keyboard).
NAME_TO_VK = {"shift": 0xA0, "ctrl": 0xA2, "alt": 0xA4, "win": 0x5B,
              "mouse_left": 0x01, "mouse_right": 0x02, "mouse_middle": 0x04,
              "mouse_x1": 0x05, "mouse_x2": 0x06, "copilot": 0x86}
for vk, name in VK_NAMES.items():
    NAME_TO_VK.setdefault(name, vk)
# Every physical VK that can mean a logical key (left/right variants).
# The stuck-key poll must check them all: polling only L-Shift while
# R-Shift is held told the engine Shift was up mid-chord (audit 2.6).
NAME_TO_VKS: dict[str, tuple[int, ...]] = {}
for _vk, _name in VK_NAMES.items():
    NAME_TO_VKS[_name] = NAME_TO_VKS.get(_name, ()) + (_vk,)
for _name, _vk in NAME_TO_VK.items():
    if _vk not in NAME_TO_VKS.get(_name, ()):
        NAME_TO_VKS[_name] = NAME_TO_VKS.get(_name, ()) + (_vk,)

def key_physically_down(name: str, async_state) -> bool:
    """True if any physical variant of the key is down.
    async_state(vk) -> GetAsyncKeyState-style bitmask."""
    return any(async_state(vk) & 0x8000
               for vk in NAME_TO_VKS.get(name, ()))

class ModifierTracker:
    """Collapse left/right variants of one key (L-Ctrl + R-Ctrl) into a
    single logical key. Without this, releasing L-Ctrl while R-Ctrl is
    still held told the engine Ctrl was up and broke chords mid-press.
    feed() returns "emit" (send to engine), "swallow" (a second variant
    of an already-held key: hide it, the first variant is still down)."""
    def __init__(self):
        self._down_vks: dict[str, set[int]] = {}
    def feed(self, vk: int, name: str, down: bool) -> str:
        vks = self._down_vks.setdefault(name, set())
        if down:
            if vk in vks:
                return "emit"      # autorepeat of the same physical key
            vks.add(vk)
            return "emit" if len(vks) == 1 else "swallow"
        if vk not in vks:
            return "emit"          # release we never saw press: pass on
        vks.discard(vk)
        return "emit" if not vks else "swallow"
    def forget(self, name: str) -> None:
        """Drop all variants of a key (stuck-key poll force-released
        it in the engine after a missed key-up; without this the
        other variant's next press was swallowed as a duplicate)."""
        self._down_vks.pop(name, None)

def utf16_units(text: str) -> list[int]:
    """UTF-16 code units, so emoji/astral characters type correctly
    (keybd_event UNICODE takes one 16-bit unit at a time)."""
    data = text.encode("utf-16-le", "surrogatepass")
    return [int.from_bytes(data[i:i + 2], "little")
            for i in range(0, len(data), 2)]

def foreground_process() -> str:
    if not IS_WINDOWS:
        return ""
    try:
        import ctypes, ctypes.wintypes as wt
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        hwnd = user32.GetForegroundWindow()
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED
        if not handle: return ""
        buf = ctypes.create_unicode_buffer(512)
        size = wt.DWORD(len(buf))
        ok = kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
        kernel32.CloseHandle(handle)
        return os.path.basename(buf.value).lower() if ok else ""
    except Exception:
        return ""

class WindowsHook:
    """Owns hook thread + message pump + engine tick timer."""
    def __init__(self, engine: TriggerEngine):
        self.engine = engine
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._started = threading.Event()
        self.error: str = ""    # keyboard hook dead: remapping is off
        self.warning: str = ""  # mouse hook dead: keyboard still live

    def start(self) -> bool:
        if not IS_WINDOWS:
            self.error = "Remapping needs Windows; editing works here."
            return False
        if self._thread and self._thread.is_alive():
            if not self._stop.is_set():
                return True
            # Stopping but not yet dead: claiming "live" here left
            # no hook installed once the old thread exited.
            self._thread.join(timeout=2.0)
            if self._thread.is_alive():
                self.error = "Previous keyboard hook did not stop."
                return False
        self._stop.clear(); self._started.clear()
        self.error = ""; self.warning = ""
        self._thread = threading.Thread(target=self._run, daemon=True, name="keyware-hook")
        self._thread.start()
        if not self._started.wait(timeout=5.0):
            # Install never confirmed: do not let the UI claim Live.
            self.error = "Keyboard hook did not start in time."
            self._stop.set()
            return False
        return not self.error

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)

    def _run(self):
        import ctypes, ctypes.wintypes as wt
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        LRESULT = ctypes.c_ssize_t
        HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)

        class KBDLL(ctypes.Structure):
            _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD),
                        ("flags", wt.DWORD), ("time", wt.DWORD),
                        ("dwExtraInfo", ctypes.c_size_t)]
        class MSLL(ctypes.Structure):
            _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD),
                        ("flags", wt.DWORD), ("time", wt.DWORD),
                        ("dwExtraInfo", ctypes.c_size_t)]

        engine = self.engine
        tracker = ModifierTracker()
        def now_ms(): return int(time.monotonic() * 1000)

        @HOOKPROC
        def kb_proc(code, wparam, lparam):
            if code >= 0:
                info = ctypes.cast(lparam, ctypes.POINTER(KBDLL)).contents
                name = VK_NAMES.get(info.vkCode)
                if name:
                    down = wparam in (0x0100, 0x0104)      # WM_KEYDOWN/SYSKEYDOWN
                    injected = bool(info.flags & 0x10)     # LLKHF_INJECTED
                    if not injected and tracker.feed(info.vkCode, name, down) == "swallow":
                        return 1
                    try:
                        if engine.handle(KeyEvent(name, down, now_ms(), injected)):
                            return 1
                    except Exception:
                        pass  # hook must never crash the input chain
            return user32.CallNextHookEx(None, code, wparam, lparam)

        mouse_names = {0x0201: ("mouse_left", True), 0x0202: ("mouse_left", False),
                       0x0204: ("mouse_right", True), 0x0205: ("mouse_right", False),
                       0x0207: ("mouse_middle", True), 0x0208: ("mouse_middle", False)}
        @HOOKPROC
        def mouse_proc(code, wparam, lparam):
            if code >= 0:
                info = ctypes.cast(lparam, ctypes.POINTER(MSLL)).contents
                if wparam in mouse_names:
                    name, down = mouse_names[wparam]
                elif wparam == 0x020A:  # WM_MOUSEWHEEL: instant notches
                    delta = ctypes.c_short((info.mouseData >> 16) & 0xFFFF).value
                    if delta == 0:
                        return user32.CallNextHookEx(None, code, wparam, lparam)
                    name = "mouse_wheel_up" if delta > 0 else "mouse_wheel_down"
                    notches = max(1, min(5, abs(delta) // 120 or 1))
                    try:
                        swallow = False
                        for _ in range(notches):
                            if engine.handle(KeyEvent(
                                    name, True, now_ms(),
                                    bool(info.flags & 0x01))):
                                swallow = True
                        if swallow:
                            return 1
                    except Exception:
                        pass
                    return user32.CallNextHookEx(None, code, wparam, lparam)
                elif wparam in (0x020B, 0x020C):  # WM_XBUTTONDOWN/UP
                    button = (info.mouseData >> 16) & 0xFFFF  # 1=X1, 2=X2
                    if button not in (1, 2):
                        return user32.CallNextHookEx(None, code, wparam, lparam)
                    name = "mouse_x1" if button == 1 else "mouse_x2"
                    down = wparam == 0x020B
                else:
                    return user32.CallNextHookEx(None, code, wparam, lparam)
                try:
                    if engine.handle(KeyEvent(name, down, now_ms(), bool(info.flags & 0x01))):
                        return 1
                except Exception:
                    pass
            return user32.CallNextHookEx(None, code, wparam, lparam)

        self._kb_proc, self._mouse_proc = kb_proc, mouse_proc  # keep refs alive
        # 64-bit-safe signatures: hook handles are pointers, and
        # ctypes would otherwise truncate them to 32-bit ints.
        for fn in (user32.SetWindowsHookExW, kernel32.GetModuleHandleW):
            fn.restype = ctypes.c_void_p
        user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        hmod = kernel32.GetModuleHandleW(None)
        kb_hook = user32.SetWindowsHookExW(13, kb_proc, hmod, 0)     # WH_KEYBOARD_LL
        mouse_hook = user32.SetWindowsHookExW(14, mouse_proc, hmod, 0)  # WH_MOUSE_LL
        if not kb_hook:
            self.error = "Windows refused the keyboard hook."
            if mouse_hook:
                # Never leave a live mouse hook dispatching into the
                # engine while the UI says remapping is off.
                user32.UnhookWindowsHookEx(mouse_hook)
            self._started.set()
            return
        if not mouse_hook:
            self.warning = ("Windows refused the mouse hook; keyboard "
                            "bindings still work, mouse triggers do not.")
        self._started.set()
        msg = wt.MSG()
        last_app_check = 0.0
        last_stuck_check = 0.0
        while not self._stop.is_set():
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            now = time.monotonic()
            if now - last_app_check > 0.5:
                engine.foreground_app = foreground_process()
                last_app_check = now
            if now - last_stuck_check > 1.0:
                # A key-up can be missed across the secure desktop
                # (Ctrl+Alt+Del, Win+L). If the OS says a key the
                # engine thinks is held is physically up, forget it
                # instead of leaving chords broken until restart.
                last_stuck_check = now
                try:
                    for name in engine.held_keys():
                        if name == "copilot":
                            # Synthetic key: its VK state says nothing
                            # about the physical burst still being held,
                            # and force-releasing it would leak the
                            # absorbed Win/Shift releases (audit 2.5).
                            continue
                        if name in NAME_TO_VKS and not key_physically_down(
                                name, user32.GetAsyncKeyState):
                            engine.force_release(name)
                            tracker.forget(name)
                except Exception:
                    pass
            try: engine.tick(now_ms())
            except Exception: pass
            time.sleep(0.01)
        user32.UnhookWindowsHookEx(kb_hook)
        if mouse_hook: user32.UnhookWindowsHookEx(mouse_hook)

# Keys Windows treats as "extended" (right-hand modifiers, nav cluster,
# arrows, numpad divide): without KEYEVENTF_EXTENDEDKEY some apps see
# the numpad twin instead (Delete -> numpad decimal).
EXTENDED_KEYS = frozenset({"insert", "delete", "home", "end",
                           "page_up", "page_down", "left", "right",
                           "up", "down", "print_screen",
                           "numpad_divide", "menu", "win"})
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

def send_plan(keys) -> list[tuple[int, int]]:
    """(vk, flags) keybd_event calls for a combo: downs in order,
    ups reversed. Pure, so it is testable off Windows."""
    unknown = [k for k in keys if k not in NAME_TO_VK
               or k.startswith("mouse_") or k == "copilot"]
    if unknown:
        raise RuntimeError(f"Unknown key: {unknown[0]}")
    plan = []
    for key in keys:
        flags = KEYEVENTF_EXTENDEDKEY if key in EXTENDED_KEYS else 0
        plan.append((NAME_TO_VK[key], flags))
    for key in reversed(list(keys)):
        flags = KEYEVENTF_KEYUP | (
            KEYEVENTF_EXTENDEDKEY if key in EXTENDED_KEYS else 0)
        plan.append((NAME_TO_VK[key], flags))
    return plan

def send_keys(keys) -> None:
    if not IS_WINDOWS:
        raise RuntimeError("SendInput needs Windows")
    import ctypes
    user32 = ctypes.windll.user32
    for vk, flags in send_plan(keys):
        user32.keybd_event(vk, 0, flags, 0)

def release_copilot_modifiers() -> None:
    """After folding a Copilot press: tell Windows Win/Shift are up
    (their physical releases are swallowed). A mask key between the
    releases stops the Start menu opening."""
    if not IS_WINDOWS:
        return
    import ctypes
    user32 = ctypes.windll.user32
    user32.keybd_event(0xA0, 0, 2, 0)        # Shift up
    user32.keybd_event(0xE8, 0, 0, 0)        # mask key down/up
    user32.keybd_event(0xE8, 0, 2, 0)
    user32.keybd_event(0x5B, 0, 2, 0)        # Win up

def type_plan(text: str) -> list[tuple[int, int, int]]:
    """(vk, scan, flags) calls to type text. Newlines/tabs go as real
    Enter/Tab keys — a UNICODE \\n is ignored by many editors — and
    \\r\\n is one Enter, not two. Pure/testable off Windows."""
    plan = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch in "\r\n":
            if ch == "\r" and text[i + 1:i + 2] == "\n":
                i += 1
            vk = NAME_TO_VK["enter"]
            plan += [(vk, 0, 0), (vk, 0, KEYEVENTF_KEYUP)]
        elif ch == "\t":
            vk = NAME_TO_VK["tab"]
            plan += [(vk, 0, 0), (vk, 0, KEYEVENTF_KEYUP)]
        else:
            for unit in utf16_units(ch):
                plan += [(0, unit, KEYEVENTF_UNICODE),
                         (0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
        i += 1
    return plan

def type_text(text: str) -> None:
    if not IS_WINDOWS:
        raise RuntimeError("Typing needs Windows")
    import ctypes
    user32 = ctypes.windll.user32
    for vk, scan, flags in type_plan(text):
        user32.keybd_event(vk, scan, flags, 0)

def click(button: str) -> None:
    if not IS_WINDOWS:
        raise RuntimeError("Clicking needs Windows")
    import ctypes
    flags = {"left": (0x02, 0x04, 0), "right": (0x08, 0x10, 0),
             "middle": (0x20, 0x40, 0),
             "x1": (0x80, 0x100, 1), "x2": (0x80, 0x100, 2)}
    if button not in flags:
        raise RuntimeError(f"Unknown mouse button: {button}")
    down, up, data = flags[button]
    ctypes.windll.user32.mouse_event(down, 0, 0, data, 0)
    ctypes.windll.user32.mouse_event(up, 0, 0, data, 0)

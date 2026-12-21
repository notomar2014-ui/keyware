"""Keyware 2 UI: modern sidebar layout, binding cards, Text mode review.

Design: calm dark/light theme, one accent, big readable type, search-first
bindings list, inline enable toggles, conflict banner, empty states with a
clear next step, keyboard-accessible (Ctrl+K search, Ctrl+N new, Esc close).
CustomTkinter; falls back to a clear message if it is not installed.
"""
from __future__ import annotations
import copy, queue, re
from ..core.conflicts import find_conflicts
from ..core.macro import (EXAMPLE as MACRO_EXAMPLE, MacroTextError,
                          format_macro_text, parse_macro_text)
from ..core.models import (KNOWN_KEYS, MODIFIERS, MOUSE_BUTTONS,
                           PANIC_KEYS, Action, Binding, Config, Profile,
                           canonical_keys, format_keys)
from ..core.proposals import offline_propose
from ..core.script import validate_script
from .. import __version__
from ..core.store import ConfigError, ConfigStore

# ---- Keyware 2.2 design system: black & white, like the logo -------------
# Monochrome only (Omar: no purple). Accent inverts with theme: black on
# light, white on dark; ON_ACCENT is the text/icon colour sitting on it.
ACCENT = ("#111111", "#ffffff")
ACCENT_HOVER = ("#333333", "#e2e2e2")
ON_ACCENT = ("#ffffff", "#111111")
LIVE = ("#111111", "#ffffff")   # live / success (was teal)
DANGER = ("#111111", "#ffffff") # monochrome; weight + label carry the warning
BG = ("#f5f5f5", "#0b0b0b")  # pure grey: black & white only
SIDEBAR = ("#ffffff", "#141414")
CARD = ("#ffffff", "#1a1a1a")
CARD_HOVER = ("#f0f0f0", "#232323")
BORDER = ("#e2e2e2", "#2e2e2e")
MUTED = ("#666666", "#a3a3a3")
KEYCAP = ("#111111", "#ffffff")
KEYCAP_TEXT = ("#ffffff", "#111111")
SOFT = ("#eeeeee", "#242424")
# Chip hover: a step darker/lighter than SOFT, never KEYCAP — the old
# black/white keycap hover left the muted chip text unreadable on it
# (light grey on white in dark mode).
CHIP_HOVER = ("#dcdcdc", "#383838")
CHIP_TEXT = ("#444444", "#d4d4d4")  # stronger than MUTED so hover stays readable
INK = ("#111111", "#f5f5f5")       # primary text (explicit for dim states)
FONT = "Segoe UI"
EXAMPLES = ["F9 opens YouTube", "Caps Lock types hello@example.com",
            "Hold F10 locks my PC", "Double-tap F8 volume up",
            "F6 press ctrl+c", "F7 opens Calculator in Chrome",
            "Caps Lock then Y opens YouTube",
            "F9 opens YouTube and Gmail",
            "F9 searches YouTube for minecraft"]

def parse_pause_hotkey(text: str):
    """Editor text -> pause hotkey tuple, or None if the shape is not
    modifiers + one ordinary key (the Settings sanitiser would reset
    anything else to the default, so refuse it here with a message)."""
    keys = canonical_keys([k.strip() for k in
                           (text or "").split("+") if k.strip()])
    mods = [k for k in keys if k in MODIFIERS]
    plain = [k for k in keys if k not in MODIFIERS]
    if (not mods or len(plain) != 1 or keys == PANIC_KEYS
            or keys == ("ctrl", "alt", "delete")
            or any(k not in KNOWN_KEYS or k in MOUSE_BUTTONS
                   or k.startswith("mouse_wheel")
                   or k == "copilot" for k in keys)):
        return None
    return keys

def clamp_geometry(geometry: str, screen_w: int, screen_h: int) -> str:
    """Remembered window geometry, clamped to the current screen
    (audit 2.5): a position saved on a since-disconnected monitor
    must not reopen the window off-screen where it cannot be grabbed."""
    # Full match with both coordinates or neither: a partial
    # "1140x740+100" used to crash on int(None), and trailing junk
    # was passed through to Tk untouched.
    m = re.fullmatch(r"(\d+)x(\d+)(?:([+-]-?\d+)([+-]-?\d+))?",
                     geometry or "")
    if not m or screen_w <= 0 or screen_h <= 0:
        return "1140x740"
    width = max(min(940, screen_w), min(int(m.group(1)), screen_w))
    height = max(min(620, screen_h), min(int(m.group(2)), screen_h))
    if m.group(3) is None:
        return f"{width}x{height}"
    x = int(m.group(3)); y = int(m.group(4))
    # Keep at least a grabbable strip of the window on screen.
    x = max(-width + 160, min(x, screen_w - 160))
    y = max(0, min(y, screen_h - 80))
    return f"{width}x{height}{x:+d}{y:+d}"

def fit_window_geometry(width: int, height: int,
                        screen_w: int, screen_h: int) -> str:
    """Dialog size fitted to the screen: a fixed 520x780 editor on a
    768px-tall laptop put its Save row below the taskbar."""
    if screen_w <= 0 or screen_h <= 0:
        return f"{width}x{height}"
    return (f"{max(360, min(width, screen_w - 40))}x"
            f"{max(420, min(height, screen_h - 80))}")

def is_rememberable_geometry(geometry: str, state: str) -> bool:
    """Only a normal-state window has a size/position worth saving.
    Minimised/withdrawn windows report junk like 1x1+-32000+-32000
    on Windows, and a maximised ("zoomed") size would replace the
    user's chosen normal size; saving either loses the real one."""
    if state != "normal":
        return False
    m = re.fullmatch(r"(\d+)x(\d+)(?:[+-]-?\d+[+-]-?\d+)?",
                     geometry or "")
    return bool(m) and int(m.group(1)) >= 400 and int(m.group(2)) >= 300

class KeywareApp:
    def __init__(self, store: ConfigStore, config: Config, engine=None,
                 on_config_changed=None, hook_error="", action_errors=None,
                 hook_warning="", error_count=None):
        import customtkinter as ctk
        self.ctk = ctk
        self.store, self.config, self.engine = store, config, engine
        self.on_config_changed = on_config_changed or (lambda cfg: None)
        # hook_error: remapping is NOT live (non-Windows / hook refused).
        # The status card must say so instead of claiming "Live".
        self.hook_error = hook_error
        self.hook_warning = hook_warning
        self._action_errors = action_errors if action_errors is not None else []
        # error_count: callable returning the worker's monotonic error
        # count (the errors list itself is capped, so len() stalls).
        self._error_count = error_count or (lambda: len(self._action_errors))
        self._action_errors_seen = self._error_count()
        self._last_saved = copy.deepcopy(config)  # rollback point for _save
        self._last_save_error = ""
        self._toast_timer = None
        self._search_timer = None
        self._animate_timer = None
        self._geometry_timer = None
        self._undo_action = None       # Ctrl+Z target (last undo toast)
        self._tray_queue: queue.Queue = queue.Queue()
        self.tray_icon = None          # set by run_app when tray is live
        self._tray_hint_shown = False
        self._binding_switches = {}
        # Monochrome theme first: CTk's default blue leaked into
        # switches/scrollbars/entries wherever overrides were
        # incomplete (audit 2.10).  Omar: black & white only.
        try:
            from pathlib import Path as _P
            ctk.set_default_color_theme(
                str(_P(__file__).parent / "assets" / "monochrome.json"))
        except Exception:
            pass
        ctk.set_appearance_mode(config.settings.theme if config.settings.theme != "system" else "System")
        self.root = ctk.CTk()
        self.root.title(f"Keyware {__version__} — Make your keys your own")
        self.root.geometry(clamp_geometry(
            config.settings.window_geometry or "1140x740",
            self.root.winfo_screenwidth(), self.root.winfo_screenheight()))
        self.root.configure(fg_color=BG)
        self.root.minsize(min(940, self.root.winfo_screenwidth()),
                          min(620, self.root.winfo_screenheight()))
        try:  # window/taskbar icon: the keyboard logo, not Tk's feather
            from pathlib import Path
            from tkinter import PhotoImage
            self._icon_image = PhotoImage(
                file=str(Path(__file__).parent / "assets" / "logo.png"))
            self.root.iconphoto(True, self._icon_image)
        except Exception:
            self._icon_image = None
        self.root.bind("<Configure>", self._on_configure)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.page = "bindings"
        self.search_var = ctk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._on_search_changed())
        self._build()
        self._sync_power_ui()
        self._refresh()
        if self.hook_error:
            self._toast(self.hook_error, force=True)
        elif self.hook_warning:
            self._toast(self.hook_warning, force=True)
        def shortcut(fn):
            def run(event=None):
                focus = self.root.focus_get()
                if focus is not None and focus.winfo_class() in (
                        "Entry", "Text", "TEntry"):
                    return  # typing: Ctrl+N/1-4 must not eat input
                fn()
            return run
        self.root.bind("<Control-k>", shortcut(self._focus_search))
        self.root.bind("<Control-f>", shortcut(self._focus_search))
        self.root.bind("<Control-n>", shortcut(self._new_binding))
        for i, page in enumerate(("bindings", "text", "profiles", "settings"), 1):
            self.root.bind(f"<Control-Key-{i}>",
                           shortcut(lambda pg=page: self._show(pg)))
        self.root.bind("<Escape>", lambda e: self._on_escape())
        self.root.bind("<Control-z>", lambda e: self._undo_shortcut())
        # Do not autofocus search: CTk hides the placeholder (with the
        # Ctrl+K hint) while the entry is focused.
        self.root.focus_set()
        self.root.after(500, self._poll_engine_state)
        if store.last_recovery:
            self._toast(store.last_recovery, force=True)
        if config.settings.check_updates:
            # Delayed + off-thread: launch never waits on the network,
            # and a failure (offline) shows nothing at all.
            self.root.after(3000, self._check_updates_async)

    # ---------- design helpers ----------
    def _font(self, size=14, weight="normal"):
        return self.ctk.CTkFont(family=FONT, size=size, weight=weight)
    def _card(self, parent, **kw):
        return self.ctk.CTkFrame(parent, fg_color=CARD, border_width=1,
                                 border_color=BORDER, corner_radius=16, **kw)
    def _pill(self, parent, text, fg=SOFT, color=MUTED):
        f = self.ctk.CTkFrame(parent, fg_color=fg, corner_radius=999)
        self.ctk.CTkLabel(f, text=text, text_color=color,
                          font=self._font(11, "bold")).pack(padx=10, pady=3)
        return f
    def _keycap(self, parent, text, dim=False):
        f = self.ctk.CTkFrame(parent, fg_color=SOFT if dim else KEYCAP,
                              corner_radius=9,
                              border_width=1, border_color=BORDER)
        self.ctk.CTkLabel(f, text=text, text_color=MUTED if dim else KEYCAP_TEXT,
                          wraplength=230,
                          justify="left",
                          font=self._font(14, "bold")).pack(padx=12, pady=5)
        return f
    def _focus_ring(self, button):
        """Visible keyboard focus (monochrome): a border appears while
        the button has focus, so Tab navigation is trackable."""
        button.bind("<FocusIn>", lambda e: button.configure(
            border_width=2, border_color=MUTED))
        button.bind("<FocusOut>", lambda e: button.configure(border_width=0))
        return button
    def _primary(self, parent, text, command, **kw):
        kw.setdefault("height", 44)
        return self._focus_ring(self.ctk.CTkButton(parent, text=text, command=command,
            corner_radius=13, fg_color=ACCENT, hover_color=ACCENT_HOVER,
            text_color=ON_ACCENT, font=self._font(14, "bold"), **kw))
    def _ghost(self, parent, text, command, color=None, **kw):
        kw.setdefault("height", 36)
        return self._focus_ring(self.ctk.CTkButton(parent, text=text, command=command,
            corner_radius=10, fg_color="transparent", hover_color=SOFT,
            text_color=color or MUTED, font=self._font(13, "bold"), **kw))
    def _hover(self, widget):
        widget.bind("<Enter>", lambda e: widget.configure(fg_color=CARD_HOVER))
        widget.bind("<Leave>", lambda e: widget.configure(fg_color=CARD))
    def _animate_in(self, step=0):
        # gentle slide-in: main pane eases from +18px to rest
        if step == 0 and self._animate_timer is not None:
            try: self.root.after_cancel(self._animate_timer)
            except Exception: pass
        try:
            pad = 24 + max(0, 18 - step * 3)
            self.main.grid_configure(padx=(pad, 28))
            if step < 6:
                self._animate_timer = self.root.after(
                    16, lambda: self._animate_in(step + 1))
            else:
                self._animate_timer = None
        except Exception:
            pass

    # ---------- layout ----------
    def _build(self):
        ctk = self.ctk
        self.root.grid_columnconfigure(1, weight=1)
        self.root.grid_rowconfigure(0, weight=1)
        side = ctk.CTkFrame(self.root, width=248, corner_radius=0, fg_color=SIDEBAR,
                            border_width=1, border_color=BORDER)
        side.grid(row=0, column=0, sticky="nsew")
        side.grid_propagate(False)
        brand = ctk.CTkFrame(side, fg_color="transparent")
        brand.pack(fill="x", padx=22, pady=(26, 6))
        # Real Keyware logo (black/white keyboard, from the site assets).
        self._logo_image = None
        try:
            from pathlib import Path
            from PIL import Image
            assets = Path(__file__).parent / "assets"
            dark_path = assets / "logo-dark.png"  # inverted: white tile
            self._logo_image = ctk.CTkImage(
                light_image=Image.open(assets / "logo.png"),
                dark_image=Image.open(dark_path if dark_path.exists()
                                      else assets / "logo.png"),
                size=(46, 46))
            ctk.CTkLabel(brand, text="", image=self._logo_image).pack(side="left")
        except Exception:
            logo = ctk.CTkFrame(brand, width=46, height=46, corner_radius=14,
                                fg_color=ACCENT)
            logo.pack(side="left"); logo.pack_propagate(False)
            ctk.CTkLabel(logo, text="⌨", text_color=ON_ACCENT,
                         font=self._font(22, "bold")).pack(expand=True)
        bt = ctk.CTkFrame(brand, fg_color="transparent"); bt.pack(side="left", padx=12)
        ctk.CTkLabel(bt, text="Keyware", font=self._font(24, "bold")).pack(anchor="w")
        ctk.CTkLabel(bt, text="Make keys yours", text_color=MUTED,
                     font=self._font(11)).pack(anchor="w")
        ctk.CTkLabel(side, text="MENU", text_color=MUTED,
                     font=self._font(10, "bold")).pack(anchor="w", padx=26, pady=(24, 8))
        self.nav_buttons = {}
        for page, label in [("bindings", "▦   Bindings"), ("text", "✦   Text mode"),
                            ("profiles", "◎   Profiles"), ("settings", "⚙   Settings")]:
            btn = ctk.CTkButton(side, text=label, anchor="w", height=46, corner_radius=13,
                                fg_color="transparent", text_color=MUTED,
                                hover_color=SOFT, font=self._font(15, "bold"),
                                command=lambda p=page: self._show(p))
            btn.pack(fill="x", padx=16, pady=3)
            self._focus_ring(btn)
            self.nav_buttons[page] = btn
        # live status card pinned to bottom
        status = self._card(side); status.pack(side="bottom", fill="x", padx=16, pady=18)
        self.status_dot = ctk.CTkLabel(status, text="● Live", text_color=LIVE,
                                       font=self._font(13, "bold"))
        self.status_dot.pack(anchor="w", padx=16, pady=(14, 2))
        self.pause_label = ctk.CTkLabel(
            status, text="", text_color=MUTED, font=self._font(11),
            justify="left")
        self.pause_label.pack(anchor="w", padx=16)
        self._refresh_pause_label()
        self.foreground_label = ctk.CTkLabel(
            status, text="", text_color=MUTED, font=self._font(11),
            justify="left", wraplength=190)
        self.foreground_label.pack(anchor="w", padx=16)
        self.power_switch = ctk.CTkSwitch(status, text="Keyware ON", command=self._toggle_power,
                                          progress_color=LIVE, font=self._font(13, "bold"))
        self.power_switch.pack(anchor="w", padx=16, pady=(10, 14))
        if self.config.settings.enabled: self.power_switch.select()
        if self.hook_error:
            self.power_switch.configure(state="disabled")
        self.main = ctk.CTkFrame(self.root, corner_radius=0, fg_color="transparent")
        self.main.grid(row=0, column=1, sticky="nsew", padx=(24, 28), pady=26)
        toast_row = ctk.CTkFrame(self.root, fg_color="transparent")
        toast_row.grid(row=1, column=1, sticky="w", padx=24, pady=(0, 10))
        self.toast_label = ctk.CTkLabel(toast_row, text="", text_color=LIVE,
                                        font=self._font(13, "bold"),
                                        wraplength=540, justify="left")
        self.toast_label.pack(side="left")
        self.toast_action = ctk.CTkButton(
            toast_row, text="", width=64, height=28, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color=ON_ACCENT,
            font=self._font(12, "bold"))

    def _show(self, page, force=False):
        if page == self.page and not force:
            return  # Ctrl+1 on Bindings must not wipe scroll/focus
        self.page = page
        self._refresh()

    def _clear_main(self):
        for w in self.main.winfo_children():
            w.destroy()
        for page, btn in self.nav_buttons.items():
            btn.configure(fg_color=ACCENT if page == self.page else "transparent",
                          text_color=ON_ACCENT if page == self.page else MUTED)

    def _focus_search(self):
        if self.page != "bindings":
            self._show("bindings")
        try:
            self.search_entry.focus_set()
            self.search_entry.select_range(0, "end")
        except Exception:
            pass

    def _on_escape(self):
        if self.page == "bindings" and self.search_var.get():
            self.search_var.set("")
            self._focus_search()

    def _on_search_changed(self):
        # Keep the entry in sync when search_var is set programmatically
        # (Esc / Clear search), without fighting the user's typing.
        entry = getattr(self, "search_entry", None)
        if entry is not None:
            try:
                if entry.get() != self.search_var.get():
                    entry.delete(0, "end")
                    if self.search_var.get():
                        entry.insert(0, self.search_var.get())
            except Exception:
                pass
        # Debounce: rebuilding the card list on every keystroke is wasteful
        # and can drop characters on slower machines.
        if self._search_timer is not None:
            try: self.root.after_cancel(self._search_timer)
            except Exception: pass
        def render():
            self._search_timer = None
            if self.page == "bindings" and hasattr(self, "list_frame"):
                try:
                    self._render_binding_list()
                except Exception:
                    pass  # list frame mid-rebuild; next refresh renders query
        self._search_timer = self.root.after(120, render)

    def _toast(self, message, force=False, action_label="", action=None):
        if action_label and action is not None:
            # Undo must work even with toasts off (audit 2.10).
            self._undo_action = action
        if not force and not self.config.settings.show_toasts:
            return
        if self._toast_timer is not None:
            try: self.root.after_cancel(self._toast_timer)
            except Exception: pass
        self.toast_label.configure(text=message)
        if action_label and action:
            self._undo_action = action
        # An intervening plain toast must not erase a pending Undo.
        if action_label and action is not None:
            def run_action():
                self._clear_toast()
                action()
            self.toast_action.configure(text=action_label, command=run_action)
            self.toast_action.pack(side="left", padx=(10, 0))
        else:
            self.toast_action.pack_forget()
        self._toast_timer = self.root.after(6000 if action_label else 4000,
                                            self._clear_toast)

    def _clear_toast(self):
        if self._toast_timer is not None:
            try: self.root.after_cancel(self._toast_timer)
            except Exception: pass
        self._toast_timer = None
        self._undo_action = None
        try:
            self.toast_label.configure(text="")
            self.toast_action.pack_forget()
        except Exception:
            pass

    def _check_updates_async(self):
        import threading
        from ..core.updates import check_for_update

        def work():
            notice = check_for_update(__version__, enabled=True)
            if notice is None:
                return

            def show():
                def open_update():
                    try:
                        if notice.url.startswith("ms-windows-store:"):
                            import os
                            os.startfile(notice.url)  # Store app page
                        else:
                            import webbrowser
                            webbrowser.open(notice.url)
                    except Exception:
                        pass
                self._toast(
                    f"Keyware {notice.latest} is available "
                    f"(you have {notice.current}).",
                    force=True, action_label="Update", action=open_update)
            try:
                self.root.after(0, show)
            except Exception:
                pass  # window closed while checking

        threading.Thread(target=work, daemon=True,
                         name="keyware-update-check").start()

    def _save(self):
        was_paused = self.engine is not None and not self.engine.enabled
        try:
            self.store.save(self.config)
        except (ConfigError, OSError) as e:
            # Roll back to the last config that actually saved, so the UI
            # never shows unsaved state as if it were live.
            self._last_save_error = str(e)
            self.config = copy.deepcopy(self._last_saved)
            # The engine may hold the mutated pre-rollback object
            # (in-place edits: active profile, settings toggles), so
            # hand it the rolled-back config too (audit 2.5).
            if was_paused:
                # A failed unrelated edit must not un-pause/panic-stop.
                self.config.settings.enabled = False
            self.on_config_changed(self.config)
            if self.engine is not None:
                self.engine.enabled = self.config.settings.enabled
                self._sync_power_ui()
            self._refresh()
            self._toast(str(e), force=True)
            return False
        self._last_save_error = ""
        self._last_saved = copy.deepcopy(self.config)
        self.on_config_changed(self.config)
        return True

    def _refresh_pause_label(self):
        self.pause_label.configure(
            text="Unbound keys pass through.\n"
                 f"Pause: {format_keys(self.config.settings.pause_hotkey)}\n"
                 "Panic: Ctrl+Alt+Shift+Esc")

    def _sync_power_ui(self):
        on = self.config.settings.enabled
        if self.hook_error:
            self.status_dot.configure(text="● Editing only", text_color=MUTED)
        else:
            self.status_dot.configure(text="● Live" if on else "● Paused",
                                      text_color=LIVE if on else MUTED)
        self.power_switch.configure(text="Keyware ON" if on else "Keyware OFF")
        if on:
            self.power_switch.select()
        else:
            self.power_switch.deselect()
        if self.tray_icon is not None:
            from ..platform.tray import update_tray
            update_tray(self.tray_icon, on and not self.hook_error)

    def _poll_engine_state(self):
        """Pause/panic hotkeys change engine.enabled behind the UI's back;
        mirror that into the status card + settings so the next edit does
        not silently un-pause Keyware. Also drains tray commands (they
        arrive on the tray thread), surfaces action failures that used
        to vanish into the worker, and shows which profile is live."""
        try:
            while True:
                command = self._tray_queue.get_nowait()
                if command == "show":
                    self.root.deiconify(); self.root.lift()
                    self.root.focus_force()
                elif command == "toggle":
                    if self.hook_error:
                        pass  # editing only: tray must not flip power
                    else:
                        if self.config.settings.enabled:
                            self.power_switch.deselect()
                        else:
                            self.power_switch.select()
                        self._toggle_power()
                elif command == "quit":
                    self._quit()
                    return
        except queue.Empty:
            pass
        except Exception:
            pass
        try:
            if (self.engine is not None
                    and self.engine.enabled != self.config.settings.enabled):
                self.config.settings.enabled = self.engine.enabled
                self._sync_power_ui()
                self._toast("Keyware ON" if self.engine.enabled
                            else "Keyware paused (hotkey)")
            if self._error_count() > self._action_errors_seen:
                self._action_errors_seen = self._error_count()
                if self._action_errors:
                    self._toast("⚠ " + self._action_errors[-1], force=True)
            if self.engine is not None:
                live = self.config.profile_for_app(
                    self.engine.foreground_app)
                text = (f"Now: {live.name} ({self.engine.foreground_app})"
                        if self.engine.foreground_app and (
                            live.id != self.config.active_profile_id
                            or live.apps) else "")
                if self.foreground_label.cget("text") != text:
                    self.foreground_label.configure(text=text)
        except Exception:
            pass
        self.root.after(500, self._poll_engine_state)

    def _undo_shortcut(self):
        # Ctrl+Z undoes the last delete/import, unless typing in a field
        # (there it should undo text, not resurrect a binding).
        focus = self.root.focus_get()
        if focus is not None and focus.winfo_class() in ("Entry", "Text"):
            return
        if self._undo_action is not None:
            action, self._undo_action = self._undo_action, None
            self._clear_toast()
            action()

    # ---------- window lifecycle ----------
    def _on_configure(self, event):
        if event.widget is not self.root:
            return
        if self._geometry_timer is not None:
            try: self.root.after_cancel(self._geometry_timer)
            except Exception: pass
        self._geometry_timer = self.root.after(800, self._save_geometry)

    def _save_geometry(self):
        self._geometry_timer = None
        try:
            geometry = self.root.geometry()
            if not is_rememberable_geometry(geometry, self.root.state()):
                return  # minimised/hidden/maximised: keep the last real size
            if geometry != self.config.settings.window_geometry:
                self.config.settings.window_geometry = geometry
                # No backup rotation: window drags must not push the
                # real config backups out (audit 2.6).
                self.store.save(self.config, rotate_backups=False)
                self._last_saved = copy.deepcopy(self.config)
        except Exception:
            pass  # remembering size must never break the app

    def _on_close(self):
        self._save_geometry()
        if self.tray_icon is not None:
            # Tray is live: closing hides, keys keep working.
            self.root.withdraw()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                from ..platform.tray import notify_tray
                notify_tray(self.tray_icon,
                            "Keyware keeps running in the tray. "
                            "Right-click the tray icon to quit.")
        else:
            self._quit()

    def _quit(self):
        self._save_geometry()
        if self.tray_icon is not None:
            from ..platform.tray import stop_tray
            stop_tray(self.tray_icon)
            self.tray_icon = None
        self.root.destroy()

    # ---------- pages ----------
    def _refresh(self):
        self._clear_main()
        {"bindings": self._page_bindings, "text": self._page_text,
         "profiles": self._page_profiles, "settings": self._page_settings}[self.page]()
        self._animate_in()

    def _header(self, title, subtitle="", eyebrow="KEYWARE"):
        ctk = self.ctk
        ctk.CTkLabel(self.main, text=eyebrow, text_color=ACCENT,
                     font=self._font(11, "bold")).pack(anchor="w")
        ctk.CTkLabel(self.main, text=title, font=self._font(34, "bold")).pack(
            anchor="w", pady=(2, 0))
        if subtitle:
            ctk.CTkLabel(self.main, text=subtitle, text_color=MUTED,
                         font=self._font(13)).pack(anchor="w", pady=(4, 18))

    def _page_bindings(self):
        ctk = self.ctk
        prof = self.config.active_profile
        self._header("Bindings", "Every key, doing exactly what you told it.",
                     eyebrow=f"PROFILE · {prof.name.upper()}")
        self.stats_frame = ctk.CTkFrame(self.main, fg_color="transparent")
        self.stats_frame.pack(fill="x", pady=(0, 16))
        self._render_stats()
        conflicts = find_conflicts(self.config)
        errors = [c for c in conflicts if c.severity == "error"]
        warnings = [c for c in conflicts if c.severity == "warning"]
        shown = errors or warnings
        if shown:
            banner = ctk.CTkFrame(self.main, fg_color=("#e8e8e8", "#2a2a2a"), corner_radius=10)
            banner.pack(fill="x", pady=(0, 12))
            lines = [c.message for c in shown[:3]]
            if len(shown) > 3:
                lines.append(f"+{len(shown) - 3} more")
            if errors and warnings:
                lines.append(f"({len(warnings)} warning(s) too)")
            ctk.CTkLabel(banner, text="⚠ " + "\n⚠ ".join(lines),
                         wraplength=640, justify="left").pack(
                anchor="w", padx=14, pady=10)
        row = ctk.CTkFrame(self.main, fg_color="transparent"); row.pack(fill="x", pady=(0, 12))
        # No textvariable: CTkEntry placeholder text silently breaks when
        # one is set, so sync search_var manually both ways instead.
        self.search_entry = ctk.CTkEntry(row, height=46,
            corner_radius=14, border_color=BORDER, fg_color=CARD, font=self._font(14),
            placeholder_text="⌕  Search bindings…        Ctrl+K")
        if self.search_var.get():
            self.search_entry.insert(0, self.search_var.get())
        def sync_search(_event):
            value = self.search_entry.get()
            if value != self.search_var.get():
                self.search_var.set(value)
        self.search_entry.bind("<KeyRelease>", sync_search)
        # Mouse paste/cut produce no KeyRelease; sync after the edit lands.
        for seq in ("<<Paste>>", "<<Cut>>"):
            self.search_entry.bind(
                seq, lambda e: self.root.after_idle(
                    lambda: sync_search(None)))
        self.search_entry.pack(side="left", fill="x", expand=True)
        self._primary(row, "＋  New binding", self._new_binding).pack(side="left", padx=(10, 0))
        self.list_frame = ctk.CTkScrollableFrame(self.main, fg_color="transparent")
        self.list_frame.pack(fill="both", expand=True)
        self._render_binding_list()

    @staticmethod
    def _count(n, word):
        return f"{n} {word}" if n == 1 else f"{n} {word}s"

    def _render_stats(self):
        if not hasattr(self, "stats_frame"):
            return
        for w in self.stats_frame.winfo_children():
            w.destroy()
        prof = self.config.active_profile
        active = sum(1 for b in prof.bindings if b.enabled)
        for txt in (f"● {active} active",
                    self._count(len(prof.bindings), "binding"),
                    self._count(len(self.config.profiles), "profile")):
            self._pill(self.stats_frame, txt).pack(side="left", padx=(0, 8))

    def _render_binding_list(self):
        ctk = self.ctk
        self._binding_switches = {}
        for w in self.list_frame.winfo_children(): w.destroy()
        query = self.search_var.get().strip().lower()
        profile = self.config.active_profile
        shown = 0
        for b in profile.bindings:
            tap = b.tap_action.describe() if b.tap_action else ""
            haystack = (f"{b.trigger_label} {b.action.describe()} {b.app} "
                        f"{b.name} {b.mode} {b.action.type} "
                        f"{'+'.join(b.keys)} {'+'.join(b.leader_keys)} "
                        f"{b.action.target} {b.action.text} {tap} "
                        f"{'script' if b.script else ''} {b.script}").lower()
            if query and query not in haystack: continue
            shown += 1
            card = self._card(self.list_frame); card.pack(fill="x", pady=6)
            self._hover(card)
            # height must be explicit: a childless CTkFrame defaults to
            # 200px tall, which made every binding card huge.
            bar = ctk.CTkFrame(card, width=5, height=10, corner_radius=3,
                               fg_color=ACCENT if b.enabled else BORDER)
            bar.pack(side="left", fill="y", padx=(0, 4), pady=10)
            self._keycap(card, b.trigger_label, dim=not b.enabled).pack(
                side="left", padx=(12, 14), pady=16)
            left = ctk.CTkFrame(card, fg_color="transparent")
            left.pack(side="left", fill="x", expand=True, pady=12)
            title = b.name or b.action.describe()
            ctk.CTkLabel(left, text=title, font=self._font(16, "bold"),
                         text_color=INK if b.enabled else MUTED,
                         anchor="w", wraplength=460, justify="left").pack(anchor="w")
            detail = {"hold": f"Hold {b.hold_ms} ms", "double_tap": "Double-tap",
                      "leader": "Leader sequence", "chord": "Chord",
                      "tap": "Tap"}.get(b.mode, b.mode)
            sub = b.action.describe() if b.name else detail
            if b.script: sub += "  ·  script"
            if b.app: sub += f"  ·  only in {b.app}"
            if not b.enabled: sub += "  ·  off"
            ctk.CTkLabel(left, text=sub, text_color=MUTED, wraplength=460,
                         justify="left",
                         font=self._font(12), anchor="w").pack(anchor="w", pady=(2, 0))
            switch = ctk.CTkSwitch(card, text="On" if b.enabled else "Off",
                                   width=64, progress_color=LIVE,
                                   font=self._font(12, "bold"),
                                   command=lambda bid=b.id: self._toggle_binding(bid))
            switch.pack(side="right", padx=(4, 16))
            self._binding_switches[b.id] = switch
            if b.enabled: switch.select()
            self._ghost(card, "Delete", lambda bid=b.id: self._delete_binding(bid),
                        color=DANGER).pack(side="right", padx=2)
            self._ghost(card, "✎ Edit", lambda bid=b.id: self._edit_binding(bid)).pack(
                side="right", padx=2)
        if shown == 0:
            empty = self._card(self.list_frame); empty.pack(fill="x", pady=30)
            ctk.CTkLabel(empty, text="⌨", font=self._font(34)).pack(pady=(28, 4))
            if query and profile.bindings:
                ctk.CTkLabel(empty, text=f"No matches for “{query}”",
                             font=self._font(18, "bold")).pack()
                ctk.CTkLabel(empty,
                             text=f"Nothing in {profile.name} matches that search.",
                             text_color=MUTED, font=self._font(13)).pack(pady=(4, 14))
                self._ghost(empty, "Clear search (Esc)",
                            lambda: (self.search_var.set(""),
                                     self._focus_search())).pack(pady=(0, 24))
            else:
                ctk.CTkLabel(empty, text="No bindings yet",
                             font=self._font(18, "bold")).pack()
                ctk.CTkLabel(empty,
                             text="Describe one in plain English, or add it by hand.",
                             text_color=MUTED, font=self._font(13)).pack(pady=(4, 14))
                row = ctk.CTkFrame(empty, fg_color="transparent")
                row.pack(pady=(0, 24))
                self._primary(row, "✦  Text mode",
                              lambda: self._show("text")).pack(side="left", padx=4)
                self._ghost(row, "＋  New binding",
                            self._new_binding).pack(side="left", padx=4)

    def _page_text(self):
        ctk = self.ctk
        self._header("Text mode", "Describe it in plain English. Review before anything is saved.", eyebrow="✦ PLAIN ENGLISH")
        self.text_entry = ctk.CTkEntry(self.main, height=56, corner_radius=16,
            border_color=BORDER, fg_color=CARD, font=self._font(16),
            placeholder_text="✦  F9 opens YouTube and F10 locks my PC")
        self.text_entry.pack(fill="x")
        self.text_entry.bind("<Return>", lambda e: self._preview_text())
        self._previewed_text = None
        self.text_entry.bind("<KeyRelease>", self._invalidate_preview)
        ctk.CTkLabel(self.main, text="Press Enter to preview. Separate bindings with “and” or “;”. Nothing is saved until you approve it.",
                     text_color=MUTED, font=self._font(11)).pack(anchor="w", pady=(6, 0))
        self.text_entry.focus_set()
        chips = ctk.CTkFrame(self.main, fg_color="transparent"); chips.pack(fill="x", pady=10)
        for i, ex in enumerate(EXAMPLES):
            ctk.CTkButton(chips, text=ex, height=34, corner_radius=999,
                          fg_color=SOFT, hover_color=CHIP_HOVER, text_color=CHIP_TEXT,
                          font=self._font(12, "bold"),
                          command=lambda ex=ex: (self.text_entry.delete(0, "end"),
                                                 self.text_entry.insert(0, ex),
                                                 self._preview_text())).grid(
                              row=i // 2, column=i % 2, padx=4, pady=3, sticky="w")
        self._primary(self.main, "Preview bindings  →", self._preview_text).pack(
            anchor="w", pady=10)
        self.preview_frame = ctk.CTkScrollableFrame(
            self.main, fg_color="transparent")
        self.preview_frame.pack(fill="both", expand=True)

    def _invalidate_preview(self, event=None):
        # Editing after Preview must not leave stale proposals
        # saveable (audit 2.10).
        if getattr(self, "_previewed_text", None) is None:
            return
        try:
            if self.text_entry.get() == self._previewed_text:
                return
        except Exception:
            return
        self._previewed_text = None
        for w in self.preview_frame.winfo_children():
            w.destroy()

    def _preview_text(self):
        ctk = self.ctk
        for w in self.preview_frame.winfo_children(): w.destroy()
        # Partial results through the safe proposal boundary: scrub
        # obvious secrets, validate, conflict-check against the live
        # config.  Nothing saves until the review button below.
        self._previewed_text = self.text_entry.get()
        result = offline_propose(self._previewed_text, self.config)
        proposals, errors = result.bindings, result.errors
        seen_signatures = set()
        for b in proposals:
            card = self._card(self.preview_frame); card.pack(fill="x", pady=6)
            self._keycap(card, b.trigger_label).pack(side="left", padx=14, pady=14)
            ctk.CTkLabel(card, text="→", text_color=ACCENT,
                         font=self._font(18, "bold")).pack(side="left")
            ctk.CTkLabel(card, text=(b.name or b.action.describe())
                         + (f"  ·  only in {b.app}" if b.app else ""),
                         font=self._font(15, "bold"), wraplength=420,
                         justify="left").pack(side="left", padx=12)
            if any(mark in b.name for mark in
                   ("(check", "guessed", "search page")):
                self._pill(card, "⚠ check this").pack(side="right", padx=14)
            def signature(x):
                mode = "tap" if x.mode in ("tap", "chord") else x.mode
                return (mode, x.keys, tuple(x.leader_keys), x.app)
            existing = {signature(x)
                        for x in self.config.active_profile.bindings if x.enabled}
            if signature(b) in existing:
                self._pill(card, "⚠ already bound").pack(side="right", padx=14)
            elif signature(b) in seen_signatures:
                self._pill(card, "⚠ twice in this list").pack(side="right", padx=14)
            seen_signatures.add(signature(b))
        for error in errors:
            card = self._card(self.preview_frame); card.pack(fill="x", pady=6)
            ctk.CTkLabel(card, text="⚠  " + error, text_color=DANGER,
                         wraplength=640, justify="left",
                         font=self._font(13, "bold")).pack(
                             anchor="w", padx=16, pady=14)
        for note in result.warnings + result.review_notes:
            card = self._card(self.preview_frame); card.pack(fill="x", pady=6)
            ctk.CTkLabel(card, text="◎  " + note, text_color=MUTED,
                         wraplength=640, justify="left",
                         font=self._font(12, "bold")).pack(
                             anchor="w", padx=16, pady=12)
        if proposals:
            save_btn = self._primary(
                self.preview_frame,
                f"✓  Save {self._count(len(proposals), 'binding')} "
                f"to {self.config.active_profile.name}",
                lambda: self._save_proposals(proposals, save_btn))
            save_btn.pack(anchor="w", pady=14)

    def _save_proposals(self, proposals, button=None):
        if button is not None:
            if str(button.cget("state")) == "disabled":
                return  # double-click must not save twice
            button.configure(state="disabled", text="Saving…")
        profile = self.config.active_profile
        self._replace_profile(Profile(name=profile.name, apps=profile.apps,
                                      bindings=profile.bindings + tuple(proposals), id=profile.id))
        if self._save():
            self._toast("Saved. Your keys are live.")
            self._show("bindings")
        elif button is not None:
            # Save failed: _save() refreshed the page, which may have
            # destroyed this button; never configure a dead widget.
            try:
                if button.winfo_exists():
                    button.configure(state="normal", text="✓  Save again")
            except Exception:
                pass

    def _page_profiles(self):
        ctk = self.ctk
        self._header("Profiles", "A profile can auto-activate when its app is in front.", eyebrow="◎ WORKSPACES")
        profile_list = ctk.CTkScrollableFrame(self.main, fg_color="transparent")
        profile_list.pack(fill="both", expand=True)
        for p in self.config.profiles:
            is_active = p.id == self.config.active_profile_id
            card = self._card(profile_list); card.pack(fill="x", pady=6); self._hover(card)
            avatar = ctk.CTkFrame(card, width=48, height=48, corner_radius=24,
                                  fg_color=ACCENT if is_active else SOFT)
            avatar.pack(side="left", padx=16, pady=14); avatar.pack_propagate(False)
            ctk.CTkLabel(avatar, text=p.name[:1].upper(),
                         text_color=ON_ACCENT if is_active else ACCENT,
                         font=self._font(19, "bold")).pack(expand=True)
            left = ctk.CTkFrame(card, fg_color="transparent")
            left.pack(side="left", fill="x", expand=True)
            ctk.CTkLabel(left, text=p.name, font=self._font(17, "bold"),
                         anchor="w").pack(anchor="w")
            detail = self._count(len(p.bindings), "binding") + (f" · auto: {', '.join(p.apps)}" if p.apps else "")
            ctk.CTkLabel(left, text=detail, text_color=MUTED,
                         font=self._font(12), anchor="w").pack(anchor="w", pady=(2, 0))
            if is_active:
                self._pill(card, "● ACTIVE", fg=SOFT,
                           color=LIVE).pack(side="right", padx=16)
            else:
                self._primary(card, "Use", lambda pid=p.id: self._activate_profile(pid),
                              height=38, width=72).pack(side="right", padx=16)
            if len(self.config.profiles) > 1:
                self._ghost(card, "Delete", lambda pid=p.id: self._delete_profile(pid),
                            color=DANGER).pack(side="right", padx=2)
            self._ghost(card, "✎ Edit",
                        lambda pid=p.id: self._edit_profile(pid)).pack(
                side="right", padx=2)
        row = ctk.CTkFrame(self.main, fg_color="transparent"); row.pack(fill="x", pady=14)
        self.new_profile_entry = ctk.CTkEntry(row, placeholder_text="New profile name…",
            height=46, corner_radius=14, border_color=BORDER, fg_color=CARD,
            font=self._font(14))
        self.new_profile_entry.pack(side="left", fill="x", expand=True)
        self.new_profile_entry.bind("<Return>", lambda e: self._add_profile())
        self._primary(row, "＋  Add profile", self._add_profile).pack(side="left", padx=(10, 0))

    def _page_settings(self):
        ctk = self.ctk
        self._header("Settings", "Safe by design: no admin, hook never touches the network.", eyebrow="⚙ PREFERENCES")
        s = self.config.settings
        scroll = ctk.CTkScrollableFrame(self.main, fg_color="transparent")
        scroll.pack(fill="both", expand=True)
        group = self._card(scroll); group.pack(fill="x")
        def toggle(label, desc, attr):
            row = ctk.CTkFrame(group, fg_color="transparent"); row.pack(fill="x", padx=20, pady=14)
            txt = ctk.CTkFrame(row, fg_color="transparent"); txt.pack(side="left", fill="x", expand=True)
            ctk.CTkLabel(txt, text=label, font=self._font(15, "bold"), anchor="w").pack(anchor="w")
            ctk.CTkLabel(txt, text=desc, text_color=MUTED, font=self._font(12),
                         anchor="w", wraplength=500,
                         justify="left").pack(anchor="w", pady=(2, 0))
            sw = ctk.CTkSwitch(row, text="", progress_color=LIVE,
                               command=lambda: self._set_setting(attr, sw.get()))
            sw.pack(side="right")
            if getattr(s, attr): sw.select()
        toggle("Start with Windows", "Keyware is ready the moment you sign in.", "start_with_windows")
        self._divider(group)
        toggle("Start minimized", "When Windows starts Keyware, launch quietly in the tray.", "start_minimized")
        self._divider(group)
        toggle("Show toasts", "Small confirmations when bindings change.", "show_toasts")
        self._divider(group)
        toggle("Advanced scripting",
               "Adds an optional script box to the binding editor: if / "
               "repeat / set, bounded and shell-free. Existing scripts "
               "still run while this is off.",
               "advanced_scripting")
        self._divider(group)
        self._divider(group)
        toggle("Check for updates",
               "Quietly check GitHub for a newer Keyware on launch. "
               "Nothing is downloaded automatically.",
               "check_updates")
        row = ctk.CTkFrame(group, fg_color="transparent"); row.pack(fill="x", padx=20, pady=14)
        ctk.CTkLabel(row, text="Theme", font=self._font(15, "bold")).pack(side="left")
        menu = ctk.CTkOptionMenu(row, values=["Dark", "Light", "System"], fg_color=ACCENT, button_color=ACCENT, button_hover_color=ACCENT_HOVER, text_color=ON_ACCENT, corner_radius=11, font=self._font(13, "bold"),
                                 command=lambda v: self._set_theme(v.lower()))
        menu.set(s.theme.title()); menu.pack(side="right")
        pause_card = self._card(scroll); pause_card.pack(fill="x", pady=(14, 0))
        prow = ctk.CTkFrame(pause_card, fg_color="transparent")
        prow.pack(fill="x", padx=20, pady=14)
        ptxt = ctk.CTkFrame(prow, fg_color="transparent")
        ptxt.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(ptxt, text="Pause / resume hotkey",
                     font=self._font(15, "bold"), anchor="w").pack(anchor="w")
        ctk.CTkLabel(ptxt, text="Modifiers plus one key, like "
                     "ctrl+alt+f12. Panic (Ctrl+Alt+Shift+Esc) is fixed.",
                     text_color=MUTED, font=self._font(12),
                     anchor="w", wraplength=380, justify="left").pack(
            anchor="w", pady=(2, 0))
        self.pause_entry = ctk.CTkEntry(prow, width=170, height=42,
                                        font=self._font(14))
        self.pause_entry.insert(0, "+".join(s.pause_hotkey))
        self._primary(prow, "Apply", self._set_pause_hotkey,
                      height=42, width=84).pack(side="right", padx=(10, 0))
        self.pause_entry.pack(side="right", padx=(10, 0))
        self.pause_entry.bind("<Return>", lambda e: self._set_pause_hotkey())
        backup = self._card(scroll); backup.pack(fill="x", pady=(14, 0))
        brow = ctk.CTkFrame(backup, fg_color="transparent")
        brow.pack(fill="x", padx=20, pady=14)
        btxt = ctk.CTkFrame(brow, fg_color="transparent")
        btxt.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(btxt, text="Backup", font=self._font(15, "bold"),
                     anchor="w").pack(anchor="w")
        ctk.CTkLabel(btxt, text="Export all profiles to a file, or import one.",
                     text_color=MUTED, font=self._font(12),
                     anchor="w").pack(anchor="w", pady=(2, 0))
        self._ghost(brow, "Import…", self._import_config).pack(side="right", padx=2)
        self._ghost(brow, "Export…", self._export_config).pack(side="right", padx=2)
        ctk.CTkLabel(scroll, text=f"Pause/resume: {format_keys(s.pause_hotkey)} · "
                     "Panic (instant off): Ctrl+Alt+Shift+Esc",
                     text_color=MUTED, font=self._font(12)).pack(anchor="w", pady=(16, 2))
        ctk.CTkLabel(scroll, text="Shortcuts: Ctrl+K search · Ctrl+N new binding · "
                     "Ctrl+1–4 pages · Ctrl+Z undo · Esc clear search",
                     text_color=MUTED, font=self._font(12)).pack(anchor="w")
        ctk.CTkLabel(scroll, text=f"Keyware {__version__} · black & white, like the logo",
                     text_color=MUTED, font=self._font(12)).pack(anchor="w", pady=(2, 0))

    def _divider(self, parent):
        self.ctk.CTkFrame(parent, height=1, fg_color=BORDER).pack(
            fill="x", padx=20)

    def _export_config(self):
        from tkinter import filedialog
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Export Keyware config",
            defaultextension=".json", initialfile="keyware-config.json",
            filetypes=[("Keyware config", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            from pathlib import Path
            self.store.export_to(Path(path), self.config)
            self._toast("Config exported", force=True)
        except Exception as e:
            self._toast(f"Export failed: {e}", force=True)

    def _import_config(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            parent=self.root, title="Import Keyware config",
            filetypes=[("Keyware config", "*.json"), ("All files", "*.*")])
        if not path:
            return
        snapshot = copy.deepcopy(self.config)
        try:
            from pathlib import Path
            self.config = self.store.import_from(Path(path))
        except Exception as e:
            self._toast(str(e), force=True)
            return
        if self.engine is not None:
            self.engine.enabled = self.config.settings.enabled
            self._sync_power_ui()
        if self._save():
            self._apply_imported_look()
            self._refresh()
            self._toast("Config imported", force=True,
                        action_label="Undo",
                        action=lambda: self._undo_to(snapshot))

    def _undo_to(self, snapshot):
        self.config = copy.deepcopy(snapshot)
        if self.engine is not None:
            self.engine.enabled = self.config.settings.enabled
            self._sync_power_ui()
        if self._save():
            self._apply_imported_look()
            self._refresh()
            self._toast("Restored", force=True)

    def _apply_imported_look(self):
        # Imported/undone config may carry a different theme and pause
        # hotkey: apply both now, not at next launch (audit 2.6).
        theme = self.config.settings.theme
        self.ctk.set_appearance_mode(
            theme if theme != "system" else "System")
        self._refresh_pause_label()
        # Imported start-with-Windows/minimized must reach the Run
        # key now, not at next launch (which would rewrite it from
        # the imported config only if the app starts again).
        self._sync_startup_registry()

    # ---------- mutations ----------
    def _replace_profile(self, new_profile):
        self.config = Config(
            profiles=tuple(new_profile if p.id == new_profile.id else p
                           for p in self.config.profiles),
            settings=self.config.settings, active_profile_id=self.config.active_profile_id)

    def _toggle_power(self):
        self.config.settings.enabled = bool(self.power_switch.get())
        if self.engine: self.engine.enabled = self.config.settings.enabled
        self._sync_power_ui()
        if self._save():
            self._toast("Keyware ON" if self.config.settings.enabled
                        else "Keyware paused")

    def _toggle_binding(self, binding_id):
        p = self.config.active_profile
        import dataclasses
        bindings = tuple(dataclasses.replace(b, enabled=not b.enabled)
                         if b.id == binding_id else b for b in p.bindings)
        self._replace_profile(Profile(p.name, p.apps, bindings, p.id))
        if self._save():
            self._render_stats()
            self._render_binding_list()
            switch = self._binding_switches.get(binding_id)
            if switch is not None:
                try: switch.focus_set()
                except Exception: pass

    def _delete_binding(self, binding_id):
        snapshot = copy.deepcopy(self.config)
        p = self.config.active_profile
        self._replace_profile(Profile(p.name, p.apps,
                                      tuple(b for b in p.bindings if b.id != binding_id), p.id))
        if self._save():
            self._refresh()
            try: self.search_entry.focus_set()
            except Exception: pass
            self._toast("Binding deleted", action_label="Undo",
                        action=lambda: self._undo_to(snapshot))

    def _activate_profile(self, profile_id):
        self.config.active_profile_id = profile_id
        if self._save(): self._refresh()

    def _add_profile(self):
        name = self.new_profile_entry.get().strip()
        if not name:
            self._toast("Type a profile name first", force=True)
            self.new_profile_entry.focus_set()
            return
        if len(name) > 40:
            self._toast("Profile names are limited to 40 characters", force=True)
            return
        if any(p.name.lower() == name.lower() for p in self.config.profiles):
            self._toast(f"A profile named “{name}” already exists", force=True)
            return
        self.config = Config(profiles=self.config.profiles + (Profile(name=name),),
                             settings=self.config.settings,
                             active_profile_id=self.config.active_profile_id)
        if self._save(): self._refresh()

    def _edit_profile(self, profile_id):
        """Rename + auto-activate apps. The apps list had no editor at
        all before 2.5, so auto-profiles could only be created by
        importing or hand-editing the config."""
        ctk = self.ctk
        profile = next(p for p in self.config.profiles
                       if p.id == profile_id)
        win = ctk.CTkToplevel(self.root); win.title("Edit profile")
        win.geometry(fit_window_geometry(
            420, 330, win.winfo_screenwidth(), win.winfo_screenheight()))
        win.minsize(360, 300)
        win.transient(self.root); win.grab_set()
        ctk.CTkLabel(win, text="Profile name", anchor="w",
                     font=self._font(13, "bold")).pack(
            fill="x", padx=20, pady=(18, 4))
        entry = ctk.CTkEntry(win, height=44, font=self._font(15))
        entry.insert(0, profile.name)
        entry.pack(fill="x", padx=20); entry.focus_set()
        entry.select_range(0, "end")
        ctk.CTkLabel(win, text="Auto-activate in these apps "
                     "(comma-separated process names, empty = manual)",
                     anchor="w", wraplength=360, justify="left",
                     font=self._font(13, "bold")).pack(
            fill="x", padx=20, pady=(14, 4))
        apps_entry = ctk.CTkEntry(
            win, height=44, font=self._font(14),
            placeholder_text="chrome.exe, msedge.exe")
        apps_entry.insert(0, ", ".join(profile.apps))
        apps_entry.pack(fill="x", padx=20)
        ctk.CTkLabel(win, text="Global bindings stay live underneath "
                     "every profile; this profile wins on conflicts.",
                     text_color=MUTED, font=self._font(11),
                     wraplength=360, justify="left").pack(
            anchor="w", padx=20, pady=(6, 0))
        error = ctk.CTkLabel(win, text="", text_color=DANGER,
                             wraplength=360, justify="left")
        error.pack(anchor="w", padx=20, pady=(8, 0))
        def save():
            try:
                renamed = self.config.rename_profile(profile_id,
                                                     entry.get())
            except ValueError as e:
                error.configure(text=str(e)); return
            apps = tuple(a.strip() for a in
                         apps_entry.get().split(",") if a.strip())
            from ..core.models import _process_name
            normalised = tuple(_process_name(a) for a in apps)
            bad = [a for a in normalised
                   if not re.fullmatch(r"[^\\/:*?\"<>| ]+\.exe", a)]
            if bad:
                error.configure(
                    text="Auto-activate apps must be process names "
                         f"like chrome.exe (not “{bad[0]}”)")
                return
            clash = [p.name for p in self.config.profiles
                     if p.id != profile_id
                     and set(p.apps) & set(normalised)]
            if clash:
                error.configure(
                    text=f"{clash[0]} already auto-activates for one "
                         "of those apps; only the first profile in "
                         "the list would ever win.")
                return
            apps = normalised
            self.config = Config(
                profiles=tuple(
                    Profile(name=p.name, apps=apps, bindings=p.bindings,
                            id=p.id) if p.id == profile_id else p
                    for p in renamed.profiles),
                settings=renamed.settings,
                active_profile_id=renamed.active_profile_id)
            if self._save():
                win.destroy(); self._refresh()
                self._toast("Profile saved")
            else:
                error.configure(text=self._last_save_error)
        entry.bind("<Return>", lambda e: save())
        apps_entry.bind("<Return>", lambda e: save())
        win.bind("<Escape>", lambda e: win.destroy())
        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=14)
        self._ghost(row, "Cancel (Esc)", win.destroy).pack(side="left")
        self._primary(row, "Save profile", save).pack(side="right")

    def _delete_profile(self, profile_id):
        snapshot = copy.deepcopy(self.config)
        try:
            self.config = self.config.delete_profile(profile_id)
        except ValueError as e:
            self._toast(str(e), force=True); return
        if self._save():
            self._refresh()
            self._toast("Profile deleted", action_label="Undo",
                        action=lambda: self._undo_to(snapshot))

    def _sync_startup_registry(self):
        """Mirror start-with-Windows + start-minimized into the Run
        key. Returns False only on a Windows registry failure."""
        import os
        if os.name != "nt":
            return True  # nothing to sync off Windows; not an error
        from ..platform.startup import set_start_with_windows
        s = self.config.settings
        return set_start_with_windows(s.start_with_windows,
                                      s.start_minimized)

    def _set_setting(self, attr, value):
        setattr(self.config.settings, attr, bool(value))
        # Save first: writing the registry before a failed save left
        # Windows launching a setting the config had rolled back.
        if not self._save():
            return
        if attr in ("start_with_windows", "start_minimized"):
            if not self._sync_startup_registry():
                self._toast("Could not update the Windows startup entry",
                            force=True)

    def _set_pause_hotkey(self):
        keys = parse_pause_hotkey(self.pause_entry.get())
        if keys is None:
            self._toast("Pause hotkey must be modifiers plus one key, "
                        "like ctrl+alt+f12 (not the panic chord)",
                        force=True)
            return
        self.config.settings.pause_hotkey = keys
        if self._save():
            self._refresh_pause_label()
            self._refresh()  # settings text + conflict banner use it too
            self._toast(f"Pause hotkey: {format_keys(keys)}")

    def _set_theme(self, theme):
        self.config.settings.theme = theme
        if self._save():
            self.ctk.set_appearance_mode(theme if theme != "system" else "System")

    def _new_binding(self):
        self._binding_editor(None)

    def _edit_binding(self, binding_id):
        binding = next(b for b in self.config.active_profile.bindings if b.id == binding_id)
        self._binding_editor(copy.deepcopy(binding))

    # Human labels for the editor's action menus (values stay internal).
    ACTION_LABELS = {"open_url": "Open website", "open_app": "Open app",
                     "open_path": "Open file/folder", "type_text": "Type text",
                     "key_combo": "Press keys", "macro": "Macro steps",
                     "media": "Media key", "lock_screen": "Lock PC",
                     "screenshot": "Screenshot", "none": "Do nothing"}

    def _binding_editor(self, existing):
        """Editor: trigger, mode (incl. leader), action, macro steps,
        advanced script (when enabled, or already present), tap action,
        scope. Macro steps are edited as one step per line
        (key/combo/type/delay/click/media/url/app) and validated by the
        same core rules as imported macros; scripts compile-validate
        live and again on save."""
        ctk = self.ctk
        win = ctk.CTkToplevel(self.root)
        win.title("Edit binding" if existing else "New binding")
        win.geometry(fit_window_geometry(
            520, 780, win.winfo_screenwidth(), win.winfo_screenheight()))
        win.minsize(440, 560)
        win.transient(self.root); win.grab_set()
        body = ctk.CTkScrollableFrame(win, fg_color="transparent")
        body.pack(fill="both", expand=True)
        b = existing or Binding(keys=("f9",), action=Action(type="open_url", target="https://www.youtube.com"))
        fields = {}
        confirmed = {"duplicate": False}
        def field(label, value, placeholder=""):
            ctk.CTkLabel(body, text=label, anchor="w",
                         font=self._font(13, "bold")).pack(fill="x", padx=20, pady=(14, 4))
            entry = ctk.CTkEntry(body, height=42, font=self._font(14),
                                 placeholder_text=placeholder)
            entry.insert(0, value)
            entry.pack(fill="x", padx=20); return entry
        def menu(label, values, value):
            ctk.CTkLabel(body, text=label, anchor="w").pack(fill="x", padx=20, pady=(14, 4))
            m = ctk.CTkOptionMenu(body, values=values, fg_color=ACCENT, button_color=ACCENT, button_hover_color=ACCENT_HOVER, text_color=ON_ACCENT, corner_radius=11, font=self._font(13, "bold"))
            m.set(value if value in values else values[0])
            m.pack(fill="x", padx=20); return m
        label_to_type = {v: k for k, v in self.ACTION_LABELS.items()}
        def action_fields(prefix, action, allow_macro=False):
            types = ["open_url", "open_app", "open_path", "type_text",
                     "key_combo", "media", "lock_screen", "screenshot", "none"]
            if allow_macro or (action is not None and action.type == "macro"):
                types.insert(5, "macro")
            labels = [self.ACTION_LABELS[t] for t in types]
            m = menu(prefix + " action", labels,
                     self.ACTION_LABELS.get(action.type, "Do nothing")
                     if action else "Do nothing")
            target = ""
            if action:
                target = action.target or action.text or "+".join(action.keys)
            hints = {"open_url": "https://www.youtube.com",
                     "open_app": "calc.exe", "open_path": "C:\\Users\\me\\notes.txt",
                     "type_text": "hello@example.com", "key_combo": "ctrl+c",
                     "media": "volume_up", "lock_screen": "(no target needed)",
                     "screenshot": "(no target needed)", "none": "(no target needed)",
                     "macro": "(steps below)"}
            entry = field(prefix + " target", target,
                          hints.get(label_to_type[m.get()], ""))
            def sync_hint(choice, entry=entry, hints=hints):
                atype = label_to_type[choice]
                entry.configure(placeholder_text=hints.get(atype, ""),
                                state="disabled" if atype in
                                ("lock_screen", "screenshot", "none", "macro")
                                else "normal")
                if prefix == "Main":
                    sync_macro_box(atype)
            m.configure(command=sync_hint)
            return m, entry, sync_hint
        macro_box = {"widget": None}
        def sync_macro_box(atype):
            box = macro_box["widget"]
            if box is not None:
                box.configure(state="normal" if atype == "macro" else "disabled")
        def build_action(m, entry, original, from_macro_box=False):
            atype = label_to_type[m.get()]
            if atype == "macro":
                if not from_macro_box:
                    # Tap-action macro: steps preserved verbatim (the
                    # steps box edits the main action only).
                    return original
                steps = parse_macro_text(
                    macro_box["widget"].get("1.0", "end"))
                return Action(type="macro", steps=steps)
            raw = entry.get()
            target = raw if atype == "type_text" else raw.strip()
            return Action(type=atype,
                          target=target if atype in ("open_url", "open_app", "open_path", "media") else "",
                          text=target if atype == "type_text" else "",
                          keys=tuple(k.strip() for k in target.split("+") if k.strip())
                          if atype == "key_combo" else ())
        fields["name"] = field("Name (optional)", b.name, "e.g. Open YouTube")
        fields["keys"] = field("Trigger key(s)", "+".join(b.keys),
                               "f9  or  ctrl+shift+k  or  caps_lock  or  mouse_x1  or  mouse_wheel_up")
        mode_menu = menu("Trigger type",
                         ["tap", "hold", "double_tap", "chord", "leader"], b.mode)
        fields["leader_keys"] = field("Leader follow-up key(s), in order",
                                      "+".join(b.leader_keys), "y  or  y+t")
        fields["hold_ms"] = field("Hold time (ms)", str(b.hold_ms), "400")
        action_menu, fields["target"], sync_main = action_fields(
            "Main", b.action, allow_macro=True)
        ctk.CTkLabel(body, text="Macro steps (one per line)", anchor="w",
                     font=self._font(13, "bold")).pack(fill="x", padx=20, pady=(14, 4))
        macro_text = (format_macro_text(b.action.steps)
                      if b.action.type == "macro" else MACRO_EXAMPLE)
        box = ctk.CTkTextbox(body, height=128, font=self._font(13),
                             corner_radius=11, border_width=1,
                             border_color=BORDER)
        box.insert("1.0", macro_text)
        box.pack(fill="x", padx=20)
        macro_box["widget"] = box
        ctk.CTkLabel(body, text="key enter · combo ctrl+c · type hello · "
                     "delay 250 · click left · media volume_up · "
                     "url https://… · app calc.exe",
                     text_color=MUTED, font=self._font(11),
                     wraplength=440, justify="left").pack(
            anchor="w", padx=20, pady=(4, 0))
        sync_main(action_menu.get())
        # Advanced script box: shown when scripting is on, and also for a
        # binding that already has a script (so it stays visible, editable
        # and clearable while the setting is off). Empty = no script.
        script_box = None
        if self.config.settings.advanced_scripting or b.script.strip():
            ctk.CTkLabel(body, text="Advanced script (optional, empty = "
                         "run the main action)", anchor="w",
                         font=self._font(13, "bold")).pack(
                fill="x", padx=20, pady=(14, 4))
            script_box = ctk.CTkTextbox(body, height=110,
                                        font=self._font(13), corner_radius=11,
                                        border_width=1, border_color=BORDER)
            # Never prefill: an untouched box must stay "no script".
            script_box.insert("1.0", b.script)
            script_box.pack(fill="x", padx=20)
            script_note = ctk.CTkLabel(
                body, text="do runs the main action above. if app is "
                "chrome.exe · if profile is Gaming · if mod ctrl · "
                "repeat 4 … end · set n = n + 1 · toggle flag · "
                'type "hi" · key a · combo ctrl c · click left · '
                "url https://… · app notepad.exe · path C:\\Notes · "
                "media volume_up · wait 40 · lock · screenshot · stop. "
                "No shells or commands; pause/panic cancels it.",
                text_color=MUTED, font=self._font(11), wraplength=440,
                justify="left")
            script_note.pack(anchor="w", padx=20, pady=(4, 0))
            def check_script(_event=None, box=script_box,
                             note=script_note):
                source = box.get("1.0", "end")
                if not source.strip():
                    note.configure(text="Empty = no script; the main "
                                   "action runs as usual.",
                                   text_color=MUTED)
                    return
                errors = validate_script(source)
                note.configure(
                    text=("✓ Script looks good" if not errors else
                          "• " + errors[0]),
                    text_color=MUTED if not errors else DANGER)
            script_box.bind("<KeyRelease>", check_script)
            if b.script.strip():
                check_script()
        tap_menu, fields["tap_target"], _sync_tap = action_fields(
            "Tap (hold mode, optional)", b.tap_action)
        if b.tap_action is None:
            tap_menu.set(self.ACTION_LABELS["none"])
            _sync_tap(tap_menu.get())
        fields["app"] = field("Only in app (optional)", b.app, "chrome.exe")
        error = ctk.CTkLabel(body, text="", text_color=DANGER, wraplength=440,
                             justify="left", font=self._font(13, "bold"))
        error.pack(anchor="w", padx=20, pady=10)
        def sync_mode(choice):
            # Grey out fields the chosen trigger type does not use, so it
            # is obvious what matters (values are kept, just inactive).
            fields["leader_keys"].configure(
                state="normal" if choice == "leader" else "disabled")
            fields["hold_ms"].configure(
                state="normal" if choice == "hold" else "disabled")
            tap_state = "normal" if choice == "hold" else "disabled"
            tap_menu.configure(state=tap_state)
            tap_type = label_to_type[tap_menu.get()]
            fields["tap_target"].configure(
                state="normal" if choice == "hold" and tap_type not in
                ("lock_screen", "screenshot", "none", "macro") else "disabled")
        mode_menu.configure(command=lambda choice: (
            confirmed.update(duplicate=False), sync_mode(choice)))
        sync_mode(mode_menu.get())
        for entry in fields.values():
            entry.bind("<KeyRelease>",
                       lambda e: confirmed.update(duplicate=False))
        fields["keys"].focus_set()
        def save():
            keys = tuple(k.strip() for k in fields["keys"].get().split("+") if k.strip())
            leader_keys = tuple(k.strip() for k in
                                fields["leader_keys"].get().split("+") if k.strip())
            try:
                hold_ms = int(fields["hold_ms"].get().strip() or b.hold_ms)
            except ValueError:
                error.configure(text="Hold time must be a number of milliseconds")
                return
            try:
                main_action = build_action(action_menu, fields["target"],
                                           b.action, from_macro_box=True)
                tap_action = None
                if label_to_type[tap_menu.get()] != "none":
                    tap_action = build_action(tap_menu, fields["tap_target"],
                                              b.tap_action)
            except MacroTextError as e:
                error.configure(text=str(e)); return
            new_b = Binding(keys=keys, mode=mode_menu.get(),
                            action=main_action,
                            tap_action=tap_action, leader_keys=leader_keys,
                            hold_ms=hold_ms, name=fields["name"].get().strip(),
                            enabled=b.enabled,
                            # Box hidden (scripting off, no script yet)
                            # keeps whatever was there; shown box wins,
                            # including clearing it back to empty.
                            script=(script_box.get("1.0", "end")
                                    if script_box is not None else b.script),
                            app=fields["app"].get().strip(), id=b.id)
            errs = new_b.validate()
            if errs:
                error.configure(text="\n".join("• " + e for e in errs)); return
            p = self.config.active_profile
            def signature(x):
                mode = "tap" if x.mode in ("tap", "chord") else x.mode
                return (mode, x.keys, tuple(x.leader_keys), x.app)
            duplicate = any(x.id != b.id and x.enabled
                            and signature(x) == signature(new_b)
                            for x in p.bindings)
            if duplicate and not confirmed["duplicate"]:
                confirmed["duplicate"] = True
                error.configure(
                    text=f"⚠ {new_b.trigger_label} is already bound in "
                         f"{p.name}. Save again to add it anyway "
                         "(only one of them can win).")
                return
            bindings = tuple(new_b if x.id == b.id else x for x in p.bindings)
            if existing is None: bindings = p.bindings + (new_b,)
            self._replace_profile(Profile(p.name, p.apps, bindings, p.id))
            if self._save():
                win.destroy(); self._show("bindings", force=True)
                self._toast("Binding saved")
            else:
                error.configure(text=self._last_save_error)
        win.bind("<Escape>", lambda e: win.destroy())
        win.bind("<Control-Return>", lambda e: save())
        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=16)
        self._ghost(row, "Cancel (Esc)", win.destroy).pack(side="left")
        self._primary(row, "Save binding  (Ctrl+Enter)", save).pack(side="right")

    def run(self):
        self.root.mainloop()

def run_app(store, config, engine=None, on_config_changed=None,
            background=False, hook_error="", action_errors=None,
            hook_warning="", error_count=None):
    try:
        app = KeywareApp(store, config, engine, on_config_changed,
                         hook_error=hook_error, action_errors=action_errors,
                         hook_warning=hook_warning, error_count=error_count)
    except ImportError:
        raise SystemExit("CustomTkinter is not installed. Run: pip install customtkinter")
    # Keep the HKCU Run entry in step with the setting (and with this
    # copy's path if the folder moved): the toggle alone never wrote
    # it for the default-on first run (audit 2.6).
    from ..platform.startup import set_start_with_windows
    set_start_with_windows(config.settings.start_with_windows,
                           config.settings.start_minimized)
    # Optional tray: closing the window then hides instead of quitting,
    # and --background starts hidden. No tray -> previous behaviour.
    from ..platform.tray import start_tray
    app.tray_icon = start_tray(
        on_show=lambda: app._tray_queue.put("show"),
        on_toggle_power=lambda: app._tray_queue.put("toggle"),
        on_quit=lambda: app._tray_queue.put("quit"),
        is_on=lambda: app.config.settings.enabled and not app.hook_error)
    if app.tray_icon is not None:
        app._sync_power_ui()
    # A second launch (or v1) asks us to show the window through the
    # shared activate event; ShowWindow alone cannot un-withdraw Tk.
    from ..platform.instance import start_activate_listener
    start_activate_listener(lambda: app._tray_queue.put("show"))
    # Explicit --background always hides; start_minimized only
    # decides whether the sign-in Run entry passes --background.
    if background:
        if app.tray_icon is not None:
            app.root.withdraw()
        else:
            app.root.iconify()
    app.run()

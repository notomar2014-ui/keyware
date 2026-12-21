"""Optional system-tray icon (pystray). Monochrome, like the logo.

Entirely optional: if pystray is not installed or the tray backend
fails, start_tray returns None and the app behaves exactly as before
(closing the window quits). Callbacks fire on the tray thread; the UI
marshals them onto the Tk thread through a queue.
"""
from __future__ import annotations
from pathlib import Path
from typing import Callable

ASSETS = Path(__file__).resolve().parent.parent / "ui" / "assets"

def tray_icon_image(on: bool = True, size: int = 64):
    """The keyboard logo; dimmed while Keyware is paused/off."""
    from PIL import Image, ImageEnhance
    try:
        image = Image.open(ASSETS / "logo.png").convert("RGBA")
    except Exception:
        image = Image.new("RGBA", (size, size), (17, 17, 17, 255))
    if image.size != (size, size):
        image = image.resize((size, size), Image.LANCZOS)
    if not on:
        alpha = image.getchannel("A")
        image = ImageEnhance.Brightness(
            image.convert("RGB")).enhance(0.4).convert("RGBA")
        image.putalpha(alpha)
    return image

def start_tray(on_show: Callable[[], None],
               on_toggle_power: Callable[[], None],
               on_quit: Callable[[], None],
               is_on: Callable[[], bool]):
    """Start the tray icon; return it, or None if unavailable."""
    try:
        import pystray
    except Exception:
        return None
    try:
        icon = pystray.Icon(
            "keyware",
            tray_icon_image(on=is_on()),
            "Keyware",
            menu=pystray.Menu(
                pystray.MenuItem("Show Keyware", lambda *_: on_show(),
                                 default=True),
                pystray.MenuItem(
                    lambda *_: "Turn OFF" if is_on() else "Turn ON",
                    lambda *_: on_toggle_power()),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit", lambda *_: on_quit()),
            ),
        )
        import threading, time
        thread = threading.Thread(target=icon.run, name="keyware-tray",
                                  daemon=True)
        thread.start()
        # icon.run() fails on its own thread if the backend is dead;
        # returning the icon anyway made close-to-tray hide the
        # window with no tray to reopen it from. Give it a brief
        # moment to die; a still-running thread is taken as live.
        for _ in range(50):
            if not thread.is_alive():
                return None
            try:
                if icon.visible:
                    break
            except Exception:
                break  # cannot tell; thread-alive check decides
            time.sleep(0.01)
        return icon if thread.is_alive() else None
    except Exception:
        return None

def notify_tray(icon, message: str) -> None:
    """Best-effort tray balloon (first close-to-tray hint)."""
    if icon is None:
        return
    try:
        icon.notify(message, "Keyware")
    except Exception:
        pass

def update_tray(icon, on: bool) -> None:
    if icon is None:
        return
    try:
        icon.icon = tray_icon_image(on=on)
        icon.title = "Keyware" if on else "Keyware (paused)"
        icon.update_menu()
    except Exception:
        pass

def stop_tray(icon) -> None:
    if icon is None:
        return
    try:
        icon.stop()
    except Exception:
        pass

"""Audit regressions: UI geometry, startup/background, tray, hook.

Scope: ui/app.py + platform/* + main.py (black & white only).
"""
import re
import sys
from pathlib import Path

from keyware2.platform import startup
from keyware2.platform.tray import notify_tray
from keyware2.platform.windows_hook import ModifierTracker
from keyware2.ui.app import (clamp_geometry, fit_window_geometry,
                             is_rememberable_geometry)

ROOT = Path(__file__).parents[2]


def test_clamp_geometry_partial_and_junk_do_not_crash_or_pass_through():
    assert clamp_geometry("1140x740+100", 1920, 1080) == "1140x740"
    assert clamp_geometry("1140x740+100+50junk", 1920, 1080) == "1140x740"
    assert clamp_geometry("1140x740+100+50", 1920, 1080) == \
        "1140x740+100+50"


def test_editor_geometry_fits_small_screen():
    assert fit_window_geometry(520, 780, 1366, 768) == "520x688"
    assert fit_window_geometry(520, 780, 1920, 1080) == "520x780"


def test_only_normal_window_geometry_is_remembered():
    assert is_rememberable_geometry("1140x740+100+50", "normal")
    # Minimised/withdrawn junk and maximised size must not overwrite
    # the user's chosen normal size/position.
    assert not is_rememberable_geometry("1x1+-32000+-32000", "iconic")
    assert not is_rememberable_geometry("1920x1040+0+0", "zoomed")
    assert not is_rememberable_geometry("1140x740+100+50", "withdrawn")
    assert not is_rememberable_geometry("junk", "normal")


def test_startup_command_encodes_start_minimized(monkeypatch):
    monkeypatch.setattr(sys, "executable", r"C:\Keyware\Keyware.exe")
    assert startup._command(True) == \
        r'"C:\Keyware\Keyware.exe" --background'
    assert startup._command(False) == r'"C:\Keyware\Keyware.exe"'


def test_explicit_background_always_hides():
    source = (ROOT / "keyware2" / "ui" / "app.py").read_text()
    assert "if background and config.settings.start_minimized" \
        not in source
    assert re.search(r"\n    if background:\n", source)


def test_modifier_tracker_forget_after_stuck_release():
    tracker = ModifierTracker()
    assert tracker.feed(0xA2, "ctrl", True) == "emit"   # L-Ctrl down
    # L-Ctrl key-up missed (secure desktop); stuck poll force-releases
    # the logical key and forgets the tracker state.
    tracker.forget("ctrl")
    assert tracker.feed(0xA3, "ctrl", True) == "emit"   # R-Ctrl seen


def test_notify_tray_is_best_effort():
    notify_tray(None, "hi")  # must not raise

    class Broken:
        def notify(self, *args):
            raise RuntimeError("no backend")

    notify_tray(Broken(), "hi")  # must not raise
    seen = []

    class Ok:
        def notify(self, message, title):
            seen.append((message, title))

    notify_tray(Ok(), "hi")
    assert seen == [("hi", "Keyware")]


def test_self_test_does_not_rely_on_assert():
    source = (ROOT / "keyware2_main.py").read_text()
    assert not re.search(r"^\s*assert ", source, re.M)


def test_ui_platform_palette_is_pure_grey():
    for rel in ("keyware2/ui/app.py", "keyware2/platform/tray.py",
                "keyware2_main.py"):
        source = (ROOT / rel).read_text()
        for hex_color in re.findall(r"#[0-9a-fA-F]{6}", source):
            r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
            assert r == g == b, (rel, hex_color)

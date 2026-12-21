"""Audit 2.7 regressions: wheel triggers, hold modifiers, B/W, validation."""
import re
from pathlib import Path

from keyware2.core.conflicts import find_conflicts
from keyware2.core.engine import KeyEvent, TriggerEngine
from keyware2.core.macro import parse_macro_text
from keyware2.core.models import (Action, Binding, Config, Profile, Settings)
from keyware2.core.parser import ParseError, parse_sentence
from keyware2.ui.app import parse_pause_hotkey


def cfg(*bindings):
    return Config(profiles=(Profile(name="Global", bindings=bindings),))


def bind(keys, mode="tap", **kw):
    return Binding(keys=keys, mode=mode,
                   action=Action(type="lock_screen"), **kw)


def test_hold_extra_modifier_does_not_start_or_swallow():
    fired = []
    engine = TriggerEngine(cfg(bind(("ctrl", "f9"), "hold", hold_ms=200)),
                           fired.append)
    engine.handle(KeyEvent("ctrl", True, 0))
    engine.handle(KeyEvent("shift", True, 10))
    assert engine.handle(KeyEvent("f9", True, 20)) is False  # passes through
    engine.tick(500)
    assert fired == []
    # Exact modifiers still hold-fire.
    engine.handle(KeyEvent("f9", False, 600))
    engine.handle(KeyEvent("shift", False, 610))
    assert engine.handle(KeyEvent("f9", True, 620)) is True
    engine.tick(900)
    assert len(fired) == 1


def test_wheel_tap_and_ctrl_wheel_chord():
    fired = []
    engine = TriggerEngine(
        cfg(bind(("mouse_wheel_up",), name="bare"),
            bind(("ctrl", "mouse_wheel_up"), "chord", name="ctrl")),
        fired.append)
    assert engine.handle(KeyEvent("mouse_wheel_up", True, 0)) is True
    assert [b.name for b in fired] == ["bare"]
    assert engine.held_keys() == ()  # notch is never held
    engine.handle(KeyEvent("ctrl", True, 100))
    assert engine.handle(KeyEvent("mouse_wheel_up", True, 110)) is True
    assert [b.name for b in fired] == ["bare", "ctrl"]
    engine.handle(KeyEvent("ctrl", False, 120))
    # Unbound direction scrolls normally; paused wheel scrolls too.
    assert engine.handle(KeyEvent("mouse_wheel_down", True, 130)) is False
    engine.enabled = False
    assert engine.handle(KeyEvent("mouse_wheel_up", True, 140)) is False
    assert len(fired) == 2


def test_wheel_validation_shape():
    assert bind(("mouse_wheel_up",)).validate() == []
    assert bind(("ctrl", "mouse_wheel_down"), "chord").validate() == []
    assert bind(("mouse_wheel_up",), "hold").validate()
    assert bind(("mouse_wheel_up",), "double_tap").validate()
    assert bind(("caps_lock",), "leader",
                leader_keys=("mouse_wheel_up",)).validate()
    assert Action(type="key_combo",
                  keys=("mouse_wheel_up",)).validate()


def test_wheel_parser():
    (p,) = parse_sentence("mouse wheel up volume up")
    assert p.keys == ("mouse_wheel_up",) and p.action.target == "volume_up"
    (p,) = parse_sentence("ctrl+mouse wheel down volume down")
    assert p.keys == ("ctrl", "mouse_wheel_down") and p.mode == "chord"


def test_accent_always_black_and_white():
    for value in ("red", "#ff00ff", "purple", "#6c5ce7", 123, None):
        assert Settings.from_dict({"accent": value}).accent == "#111111"


def test_ui_palette_is_pure_grey():
    source = (Path(__file__).parents[1] / "ui" / "app.py").read_text()
    for hex_color in re.findall(r"#[0-9a-fA-F]{6}", source):
        r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
        assert r == g == b, hex_color


def test_profile_app_and_binding_id_validation():
    bad_app = Config(profiles=(Profile(name="Global",
                                       apps=("Google Chrome",)),))
    assert any("process name" in e for e in bad_app.validate())
    dup = Config(profiles=(
        Profile(name="Global", bindings=(bind(("f9",), id="same"),)),
        Profile(name="Other", bindings=(bind(("f10",), id="same"),))))
    assert any("binding id" in e for e in dup.validate())
    empty = cfg(bind(("f9",), id=""))
    assert any("binding id" in e for e in empty.validate())


def test_macro_and_pause_combo_spaces_in_key_names():
    (step,) = parse_macro_text("combo control+caps lock")
    assert step.keys == ("ctrl", "caps_lock")
    assert parse_pause_hotkey("ctrl+caps lock") == ("ctrl", "caps_lock")
    assert Settings.from_dict(
        {"pause_hotkey": "ctrl+caps lock"}).pause_hotkey == ("ctrl", "caps_lock")


def test_parser_or_is_ambiguous_not_an_app_name():
    try:
        parse_sentence("F9 opens YouTube or Spotify")
    except ParseError as e:
        assert "or" in str(e)
    else:
        raise AssertionError("expected ParseError")


def test_open_url_backslash_and_bad_port_refused():
    assert Action(type="open_url",
                  target="https://example.com\\@evil.com").validate()
    assert Action(type="open_url",
                  target="www.example.com:bad").validate()
    assert Action(type="open_url",
                  target="https://example.com:8443/x").validate() == []


def test_leader_followup_also_bound_warns():
    config = cfg(bind(("caps_lock",), "leader", leader_keys=("y",)),
                 bind(("y",)))
    assert any("sequence" in c.message and "wins" in c.message
               for c in find_conflicts(config))

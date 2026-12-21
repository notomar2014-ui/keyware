"""2.5.0 overnight audit regressions.

Each test pins a reproduced bug: key-up pairing (stuck modifiers),
tap/double-tap candidate order, modifier-completed chords, leader
timeout from release, BOM configs, junk macro steps, scope-prefix
batches, swap/remap trailing scopes, Ctrl+Alt+Delete combos,
dangerous open targets, pause-hotkey shape, script stream targets,
worker error counting, and the UI's pure helpers.
"""
import json

import pytest

from keyware2.core.engine import ActionWorker, KeyEvent, TriggerEngine
from keyware2.core.macro import MacroTextError, parse_macro_text
from keyware2.core.models import (Action, Binding, Config, MacroStep,
                                  Profile, Settings)
from keyware2.core.parser import parse_sentence, parse_sentence_partial
from keyware2.core.script import validate_script
from keyware2.core.store import ConfigStore
from keyware2.platform.instance import is_keyware_title
from keyware2.ui.app import clamp_geometry, parse_pause_hotkey


def make_engine(*bindings):
    fired = []
    cfg = Config(profiles=(Profile(name="Global",
                                   bindings=tuple(bindings)),))
    return TriggerEngine(cfg, fired.append), fired


def binding(keys, mode="tap", name="", **kw):
    return Binding(keys=keys, mode=mode, name=name,
                   action=Action(type="none"), **kw)


# -- engine pairing -------------------------------------------------------

def test_double_tap_listed_before_tap_fires_only_double():
    engine, fired = make_engine(binding(("f9",), "double_tap", "double"),
                                binding(("f9",), "tap", "tap"))
    engine.handle(KeyEvent("f9", True, 0))
    engine.handle(KeyEvent("f9", False, 50))
    engine.handle(KeyEvent("f9", True, 150))
    engine.handle(KeyEvent("f9", False, 200))
    engine.tick(1000)
    assert [b.name for b in fired] == ["double"]


def test_chord_modifier_autorepeat_does_not_swallow_its_release():
    engine, fired = make_engine(binding(("ctrl", "k"), "chord", "chord"))
    assert engine.handle(KeyEvent("ctrl", True, 0)) is False
    assert engine.handle(KeyEvent("k", True, 10)) is True
    assert engine.handle(KeyEvent("ctrl", True, 500)) is False  # repeat
    assert engine.handle(KeyEvent("k", False, 600)) is True
    # The app saw Ctrl down, so it must see Ctrl up (no stuck Ctrl).
    assert engine.handle(KeyEvent("ctrl", False, 700)) is False
    assert [b.name for b in fired] == ["chord"]


def test_hold_chord_modifier_release_passes_through():
    engine, _ = make_engine(binding(("ctrl", "f9"), "hold", "hold",
                                    tap_action=Action(type="none")))
    assert engine.handle(KeyEvent("ctrl", True, 0)) is False
    assert engine.handle(KeyEvent("f9", True, 10)) is True
    assert engine.handle(KeyEvent("ctrl", False, 100)) is False
    assert engine.handle(KeyEvent("f9", False, 110)) is True


def test_key_pressed_while_off_releases_after_reenable():
    engine, _ = make_engine(binding(("f9",), "tap", "tap"))
    engine.enabled = False
    assert engine.handle(KeyEvent("f9", True, 0)) is False
    engine.enabled = True
    assert engine.handle(KeyEvent("f9", False, 100)) is False


def test_repeat_of_passed_through_bound_key_passes():
    engine, fired = make_engine(binding(("f9",), "tap", "tap"))
    engine.handle(KeyEvent("ctrl", True, 0))
    assert engine.handle(KeyEvent("f9", True, 10)) is False  # ctrl+f9
    assert engine.handle(KeyEvent("f9", True, 500)) is False  # repeat
    assert engine.handle(KeyEvent("f9", False, 600)) is False
    assert fired == []


def test_modifier_does_not_complete_chord_or_hold():
    engine, fired = make_engine(binding(("ctrl", "k"), "chord", "chord"))
    assert engine.handle(KeyEvent("k", True, 0)) is False  # types k
    assert engine.handle(KeyEvent("ctrl", True, 10)) is False
    assert fired == []
    engine, fired = make_engine(binding(("ctrl", "f9"), "hold", "hold"))
    engine.handle(KeyEvent("f9", True, 0))
    assert engine.handle(KeyEvent("ctrl", True, 10)) is False
    engine.tick(1000)
    assert fired == []


def test_leader_timeout_runs_from_release_and_each_step():
    engine, fired = make_engine(
        binding(("caps_lock",), "leader", "lead", leader_keys=("y", "t")))
    engine.handle(KeyEvent("caps_lock", True, 0))
    engine.handle(KeyEvent("caps_lock", False, 2000))  # held, thinking
    assert engine.handle(KeyEvent("y", True, 2100)) is True
    engine.handle(KeyEvent("y", False, 2150))
    # Second step gets its own full window from the first step.
    assert engine.handle(KeyEvent("t", True, 3400)) is True
    assert [b.name for b in fired] == ["lead"]


def test_worker_error_count_is_monotonic_past_cap():
    def boom(_binding):
        raise RuntimeError("nope")
    worker = ActionWorker(boom)
    for _ in range(60):
        worker.submit(binding(("f9",)))
    worker.join(timeout=5)
    assert len(worker.errors) == ActionWorker.MAX_ERRORS
    assert worker.error_count == 60


# -- store / models --------------------------------------------------------

def test_bom_config_loads_and_imports(tmp_path):
    path = tmp_path / "config.json"
    store = ConfigStore(path)
    cfg = Config(profiles=(Profile(
        name="Global",
        bindings=(binding(("f9",), name="kept"),)),))
    store.save(cfg)
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())  # Notepad BOM
    loaded = store.load()
    assert loaded.profiles[0].bindings[0].name == "kept"
    assert not list(tmp_path.glob("config.corrupt-*.json"))
    assert store.import_from(path).profiles[0].bindings[0].name == "kept"


def test_junk_macro_step_validates_instead_of_crashing():
    cfg = Config.from_dict({"schema_version": 2, "profiles": [{
        "name": "Global", "bindings": [{
            "keys": ["f9"],
            "action": {"type": "macro", "steps": [123, None]}}]}]})
    assert any("Unknown macro step" in e for e in cfg.validate())


@pytest.mark.parametrize("action", [
    Action(type="key_combo", keys=("ctrl", "alt", "delete")),
    Action(type="macro", steps=(MacroStep(
        op="combo", keys=("ctrl", "alt", "delete")),)),
    Action(type="open_app", target="javascript:alert(1)"),
    Action(type="open_path", target="file:///C:/Windows/cmd.exe"),
    Action(type="open_app", target="cmd.exe /c calc"),
    Action(type="macro", steps=(MacroStep(op="app",
                                          target="cmd.exe /c calc"),)),
])
def test_unsendable_and_dangerous_actions_refused(action):
    assert action.validate()


@pytest.mark.parametrize("target", ["ms-settings:display",
                                    "shell:Downloads", "calc.exe",
                                    "C:\\Program Files\\app.exe"])
def test_benign_open_targets_still_allowed(target):
    assert Action(type="open_app", target=target).validate() == []


@pytest.mark.parametrize("hotkey", [("ctrl",), ("f12",), ("mouse_x1",),
                                    ("ctrl", "alt", "delete"),
                                    ("ctrl", "alt", "shift", "esc")])
def test_pause_hotkey_bad_shapes_reset_to_default(hotkey):
    assert Settings(pause_hotkey=hotkey).pause_hotkey == \
        ("ctrl", "alt", "f12")


def test_pause_hotkey_string_form_parses():
    settings = Settings.from_dict({"pause_hotkey": "ctrl+shift+f9"})
    assert settings.pause_hotkey == ("ctrl", "shift", "f9")


# -- parser ----------------------------------------------------------------

def test_scope_prefix_batch_splits_into_two_bindings():
    bindings, errors = parse_sentence_partial(
        "in Chrome, F9 opens YouTube and F10 locks")
    assert errors == []
    assert [(b.keys, b.app) for b in bindings] == [
        (("f9",), "chrome.exe"), (("f10",), "chrome.exe")]


@pytest.mark.parametrize("sentence", [
    "swap caps lock and esc in Chrome",
    "remap caps lock to esc in Chrome",
    "turn off caps lock in Chrome",
])
def test_trailing_scope_on_swap_remap_turn_off(sentence):
    bindings, errors = parse_sentence_partial(sentence)
    assert errors == []
    assert bindings and all(b.app == "chrome.exe" for b in bindings)


def test_shared_trigger_duplicate_deduped():
    bindings = parse_sentence("F9 and F9 open YouTube")
    assert len(bindings) == 1


def test_press_ctrl_alt_delete_refused_with_reason():
    bindings, errors = parse_sentence_partial("F9 press ctrl+alt+delete")
    assert bindings == []
    assert "cannot be sent" in errors[0]


# -- script / macro --------------------------------------------------------

@pytest.mark.parametrize("source", [
    "combo ctrl alt delete",
    "path C:\\notes.txt:stream",
    "app notepad.exe /flag",
])
def test_script_refuses_cad_streams_and_arguments(source):
    assert validate_script(source)


def test_macro_text_refuses_cad_and_arguments():
    with pytest.raises(MacroTextError):
        parse_macro_text("combo ctrl+alt+delete")
    with pytest.raises(MacroTextError):
        parse_macro_text("app cmd.exe /c calc")


# -- platform / UI helpers ---------------------------------------------------

@pytest.mark.parametrize("title,expected", [
    ("Keyware", True),
    ("Keyware 2.5.0 — Make your keys your own", True),
    ("Keyware - GitHub", False),
    ("Keyware notes.txt", False),
    ("", False),
])
def test_is_keyware_title(title, expected):
    assert is_keyware_title(title) is expected


def test_parse_pause_hotkey_helper():
    assert parse_pause_hotkey("ctrl+alt+f12") == ("ctrl", "alt", "f12")
    assert parse_pause_hotkey("ctrl") is None
    assert parse_pause_hotkey("ctrl+alt+delete") is None
    assert parse_pause_hotkey("banana") is None


def test_clamp_geometry_keeps_window_on_screen():
    assert clamp_geometry("1140x740+5000+3000", 1920, 1080) == \
        "1140x740+1760+1000"
    assert clamp_geometry("3000x2000+10+10", 1920, 1080) == \
        "1920x1080+10+10"
    assert clamp_geometry("1140x740+100+80", 1920, 1080) == \
        "1140x740+100+80"
    assert clamp_geometry("", 1920, 1080) == "1140x740"

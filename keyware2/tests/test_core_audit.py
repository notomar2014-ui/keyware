"""Core audit regressions (engine/parser/models/store/conflicts/
script/macro): each test pins a reproduced bug."""
import json

import pytest

from keyware2.core.conflicts import find_conflicts
from keyware2.core.engine import KeyEvent, TriggerEngine
from keyware2.core.macro import format_macro_text, parse_macro_text
from keyware2.core.models import (Action, Binding, Config, MacroStep,
                                  Profile, Settings, canonical_keys)
from keyware2.core.parser import parse_sentence, parse_sentence_partial
from keyware2.core.script import compile_script, validate_script
from keyware2.core.store import ConfigError, ConfigStore, migrate


def cfg(*bindings, profiles=None):
    return Config(profiles=profiles or
                  (Profile(name="Global", bindings=tuple(bindings)),))


def bind(keys, mode="tap", name="", **kw):
    return Binding(keys=keys, mode=mode, name=name,
                   action=Action(type="lock_screen"), **kw)


# --- engine: deferred tap / double-tap context ---------------------------

def test_pending_tap_not_lost_when_app_switches():
    tap_g = Binding(keys=("f9",), name="globalTap",
                    action=Action(type="open_url",
                                  target="https://example.com"))
    conf = cfg(profiles=(
        Profile(name="Global", bindings=(tap_g,)),
        Profile(name="Browser", apps=("chrome.exe",),
                bindings=(bind(("f9",), "double_tap", "chromeDbl"),)),
        Profile(name="Code", apps=("code.exe",), bindings=(
            Binding(keys=("f9",), name="codeTap",
                    action=Action(type="screenshot")),
            bind(("f9",), "double_tap", "codeDbl")))))
    fired = []
    engine = TriggerEngine(conf, lambda b: fired.append(b.name))
    engine.foreground_app = "chrome.exe"
    engine.handle(KeyEvent("f9", True, 0))
    engine.handle(KeyEvent("f9", False, 10))
    engine.foreground_app = "code.exe"
    engine.handle(KeyEvent("f9", True, 100))
    engine.handle(KeyEvent("f9", False, 110))
    engine.tick(1000)
    # Both presses were real taps in different apps; neither is lost.
    assert fired == ["globalTap", "codeTap"]


def test_double_tap_does_not_pair_across_profile_switch():
    conf = cfg(profiles=(
        Profile(name="Global",
                bindings=(bind(("f9",), "double_tap", "globalDbl"),)),
        Profile(name="Gaming", bindings=(
            bind(("f9",), name="gameTap"),
            bind(("f9",), "double_tap", "gameDbl")))))
    fired = []
    engine = TriggerEngine(conf, lambda b: fired.append(b.name))
    engine.handle(KeyEvent("f9", True, 0))
    engine.handle(KeyEvent("f9", False, 10))
    conf.active_profile_id = conf.profiles[1].id  # UI mutates in place
    engine.handle(KeyEvent("f9", True, 100))
    engine.handle(KeyEvent("f9", False, 110))
    engine.tick(1000)
    assert fired == ["gameTap"]  # one press in Gaming is a tap, not double


def test_leader_followup_with_ctrl_is_a_chord_not_leader():
    fired = []
    engine = TriggerEngine(cfg(
        bind(("caps_lock",), "leader", "leader", leader_keys=("y",)),
        bind(("ctrl", "y"), "chord", "ctrlY")),
        lambda b: fired.append(b.name))
    for key, down, at in [("caps_lock", 1, 0), ("caps_lock", 0, 10),
                          ("ctrl", 1, 20), ("y", 1, 30),
                          ("y", 0, 40), ("ctrl", 0, 50)]:
        engine.handle(KeyEvent(key, bool(down), at))
    assert fired == ["ctrlY"]
    # Shift+Y still completes the leader (capital follow-up).
    for key, down, at in [("caps_lock", 1, 100), ("caps_lock", 0, 110),
                          ("shift", 1, 120), ("y", 1, 130),
                          ("y", 0, 140), ("shift", 0, 150)]:
        engine.handle(KeyEvent(key, bool(down), at))
    assert fired == ["ctrlY", "leader"]


# --- conflicts ------------------------------------------------------------

def test_hold_overlap_warning_only_when_both_can_fire():
    # Exact modifiers (2.7): Ctrl+F9 chord never starts a hold-F9, and
    # F9 tap never starts a hold-Ctrl+F9. No "fires both" warning.
    for bindings in [(bind(("f9",), "hold"),
                      bind(("ctrl", "f9"), "chord")),
                     (bind(("ctrl", "f9"), "hold"), bind(("f9",))),
                     (bind(("ctrl", "f9"), "hold"),
                      bind(("ctrl", "shift", "f9"), "chord"))]:
        messages = [c.message for c in find_conflicts(cfg(*bindings))]
        assert not any("fires both" in m for m in messages), messages
    # Same exact chord: chord fires on press, hold fires if kept down.
    messages = [c.message for c in find_conflicts(cfg(
        bind(("ctrl", "f9"), "hold"), bind(("ctrl", "f9"), "chord")))]
    assert any("fires both" in m for m in messages)


def test_pause_superset_binding_warned_unreachable():
    messages = [c.message for c in find_conflicts(
        cfg(bind(("ctrl", "alt", "shift", "f12"), "chord")))]
    assert any("pause" in m.lower() for m in messages), messages


def test_conflicts_huge_invalid_chord_does_not_hang():
    keys = tuple("abcdefghijklmnopqrstuvwxyz") + ("f1", "f2", "f3", "f4")
    conflicts = find_conflicts(cfg(bind(keys, "chord"), bind(("a",))))
    assert isinstance(conflicts, list)  # returns; subset scan is capped


def test_leader_followup_own_binding_scoped_and_overlay():
    leader = bind(("caps_lock",), "leader", leader_keys=("y",),
                  app="code.exe")
    own_unscoped = bind(("y",))
    own_chrome = bind(("y",), app="chrome.exe")
    messages = [c.message for c in find_conflicts(
        cfg(leader, own_unscoped, own_chrome))]
    assert any("sequence wins" in m for m in messages), messages
    # Global leader vs a profile's own Y (overlay), and double/hold own.
    conf = cfg(profiles=(
        Profile(name="Global", bindings=(
            bind(("caps_lock",), "leader", leader_keys=("y",)),)),
        Profile(name="Code", apps=("code.exe",),
                bindings=(bind(("y",), "double_tap"),))))
    messages = [c.message for c in find_conflicts(conf)]
    assert any("sequence wins" in m for m in messages), messages


# --- parser ---------------------------------------------------------------

def test_parser_wait_repeat_count_honoured():
    (b,) = parse_sentence("F9 waits 1 second twice")
    assert [s.ms for s in b.action.steps] == [1000, 1000]


def test_parser_open_repeat_refused_not_unknown_app():
    for sentence in ("F9 opens YouTube twice", "F9 opens YouTube x2",
                     "F9 opens notepad twice"):
        bindings, errors = parse_sentence_partial(sentence)
        assert bindings == [] and errors, sentence


def test_parser_open_url_query_string_not_split():
    (b,) = parse_sentence(
        "F9 opens youtube.com/watch?v=abc&list=xyz")
    assert b.action.type == "open_url"
    assert b.action.target == \
        "https://youtube.com/watch?v=abc&list=xyz"
    (b,) = parse_sentence("F9 opens example.com/?a=1,b=2 and gmail.com")
    assert [s.target for s in b.action.steps] == [
        "https://example.com/?a=1,b=2", "https://gmail.com"]


def test_parser_clicks_left_and_scope_prefix_generic():
    (b,) = parse_sentence("F9 clicks left")
    assert b.action.steps[0].button == "left"
    (b,) = parse_sentence("in Obsidian, F9 opens YouTube")
    assert b.app == "obsidian.exe"
    assert "check app scope" in b.name


# --- models / macro / script ----------------------------------------------

def test_url_validation_host_forms():
    for good in ("https://[::1]/x", "https://user:pass@example.com/",
                 "https://example.com:8443/x", "www.example.com"):
        assert Action(type="open_url", target=good).validate() == [], good
    for bad in ("https://.example.com/", "https://example..com/",
                "https://example.com:99999/", "https://foo"):
        assert Action(type="open_url", target=bad).validate(), bad
    # Macro/script URLs get the same host check at save time, not a
    # surprise failure when the key is pressed.
    assert MacroStep(op="url", target="https://foo").validate()
    assert MacroStep(op="url",
                     target="https://example.com:abc").validate()
    assert validate_script("url https://example.com:abc")
    assert validate_script("url https://foo")


def test_macro_text_step_needs_text_and_cr_round_trip():
    assert MacroStep(op="text", target="hi").validate()
    steps = (MacroStep(op="text", text="a\r\nb"),)
    assert parse_macro_text(format_macro_text(steps)) == steps


def test_script_comment_after_escaped_quote():
    assert compile_script(r'type "a \" # hi"') == (("type", 'a " # hi'),)
    assert compile_script(r'type "a\\" # comment') == (("type", "a\\"),)


def test_settings_clamped_and_leader_string():
    settings = Settings(double_tap_ms=-5, leader_timeout_ms=10 ** 9)
    assert 150 <= settings.double_tap_ms <= 800
    assert 400 <= settings.leader_timeout_ms <= 5000
    binding = Binding(keys=("caps_lock",), mode="leader",
                      leader_keys="caps_lock",
                      action=Action(type="lock_screen"))
    assert binding.leader_keys == ("caps_lock",)
    assert canonical_keys(iter(["ctrl", "k"])) == ("ctrl", "k")


# --- store / migration ------------------------------------------------------

def test_store_version_inf_nan_is_config_error():
    for data in ({"schema_version": float("inf")},
                 {"schema_version": float("nan")},
                 {"version": float("inf")}):
        with pytest.raises(ConfigError):
            migrate(data)


def test_store_corrupt_no_backup_reports_and_recovery_resets(tmp_path):
    store = ConfigStore(tmp_path / "config.json")
    (tmp_path / "config.json").write_text("{bad", encoding="utf-8")
    store.load()
    assert store.last_recovery  # defaults are not silent
    store.save(cfg(bind(("f9",))))
    assert store.load().profiles[0].bindings[0].keys == ("f9",)
    assert store.last_recovery == ""  # stale message does not repeat


def test_store_zero_backups_keeps_none(tmp_path):
    store = ConfigStore(tmp_path / "config.json", backups=0)
    store.save(cfg(bind(("f9",))))
    store.save(cfg(bind(("f10",))))
    assert [p.name for p in tmp_path.iterdir()] == ["config.json"]


def test_migrate_huge_delay_and_bad_profile_apps():
    conf = Config.from_dict(migrate({"version": 1, "profiles": [{
        "name": "Global", "process_names": ["Google Chrome", "Chrome"],
        "bindings": [{"keys": ["f9"], "action": {
            "type": "macro",
            "steps": [{"op": "delay", "ms": 10 ** 12}]}}]}]}))
    assert conf.profiles[0].apps == ("chrome.exe",)
    assert conf.validate() == []
    assert conf.profiles[0].bindings[0].enabled is False

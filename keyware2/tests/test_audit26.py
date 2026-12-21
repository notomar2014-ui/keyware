"""2.6.0 audit/polish regressions.

Each test pins a bug found in the 2.6 deep audit: leader expiry while
held (the real hook ticks, so the 2.5 fix never landed), extra held
keys blocking taps, newer-config quarantine/overwrite, inf config
values, mouse left/right without a modifier, macro round-trip loss,
script else-if, and friends.
"""
import json

import pytest

from keyware2.core.actions import ActionRunner
from keyware2.core.conflicts import find_conflicts
from keyware2.core.engine import KeyEvent, TriggerEngine
from keyware2.core.macro import format_macro_text, parse_macro_text
from keyware2.core.models import (Action, Binding, Config, MacroStep,
                                  Profile)
from keyware2.core.parser import parse_sentence, parse_sentence_partial
from keyware2.core.script import validate_script
from keyware2.core.store import ConfigStore
from keyware2.platform.windows_hook import (key_physically_down,
                                            send_plan, type_plan)


def cfg_with(*bindings):
    return Config(profiles=(Profile(name="Global",
                                    bindings=tuple(bindings)),))


def bind(keys, mode="tap", **kw):
    return Binding(keys=keys, mode=mode,
                   action=Action(type="lock_screen"), **kw)


def make(cfg):
    fired = []
    return TriggerEngine(cfg, fired.append), fired


# --- leader: timeout runs from release, even while tick() runs ---

def test_leader_held_past_timeout_still_completes():
    engine, fired = make(cfg_with(
        bind(("caps_lock",), mode="leader", leader_keys=("y",))))
    assert engine.handle(KeyEvent("caps_lock", True, 0)) is True
    for t in range(100, 2100, 100):  # the hook ticks every ~10 ms
        engine.tick(t)
    assert engine.handle(KeyEvent("caps_lock", False, 2100)) is True
    assert engine.handle(KeyEvent("y", True, 2200)) is True
    assert len(fired) == 1


def test_leader_followup_while_leader_still_held_after_timeout():
    engine, fired = make(cfg_with(
        bind(("caps_lock",), mode="leader", leader_keys=("y",))))
    engine.handle(KeyEvent("caps_lock", True, 0))
    engine.tick(2000)
    assert engine.handle(KeyEvent("y", True, 2000)) is True
    assert len(fired) == 1


def test_leader_modifier_press_does_not_cancel():
    engine, fired = make(cfg_with(
        bind(("caps_lock",), mode="leader", leader_keys=("y",))))
    engine.handle(KeyEvent("caps_lock", True, 0))
    engine.handle(KeyEvent("caps_lock", False, 50))
    assert engine.handle(KeyEvent("shift", True, 100)) is False
    assert engine.handle(KeyEvent("y", True, 150)) is True
    assert len(fired) == 1


def test_leader_still_expires_after_release():
    engine, fired = make(cfg_with(
        bind(("caps_lock",), mode="leader", leader_keys=("y",))))
    engine.handle(KeyEvent("caps_lock", True, 0))
    engine.handle(KeyEvent("caps_lock", False, 50))
    engine.tick(5000)
    assert engine.handle(KeyEvent("y", True, 5100)) is False
    assert fired == []


# --- extra held keys: ordinary/mouse don't block, modifiers do ---

@pytest.mark.parametrize("extra", ["w", "mouse_left", "mouse_right"])
def test_tap_fires_with_ordinary_key_held(extra):
    engine, fired = make(cfg_with(bind(("f9",))))
    engine.handle(KeyEvent(extra, True, 0))
    assert engine.handle(KeyEvent("f9", True, 10)) is True
    assert len(fired) == 1


def test_tap_blocked_by_extra_modifier():
    engine, fired = make(cfg_with(bind(("f9",))))
    engine.handle(KeyEvent("shift", True, 0))
    assert engine.handle(KeyEvent("f9", True, 10)) is False
    assert fired == []


def test_chord_fires_with_ordinary_key_held_but_not_extra_modifier():
    engine, fired = make(cfg_with(bind(("ctrl", "k"), mode="chord")))
    engine.handle(KeyEvent("w", True, 0))
    engine.handle(KeyEvent("ctrl", True, 10))
    assert engine.handle(KeyEvent("k", True, 20)) is True
    assert len(fired) == 1
    engine2, fired2 = make(cfg_with(bind(("ctrl", "k"), mode="chord")))
    engine2.handle(KeyEvent("ctrl", True, 0))
    engine2.handle(KeyEvent("alt", True, 10))
    assert engine2.handle(KeyEvent("k", True, 20)) is False
    assert fired2 == []


def test_double_tap_does_not_pair_across_apps():
    cfg = Config(profiles=(
        Profile(name="Global", bindings=(
            bind(("f9",), mode="double_tap", app="chrome.exe"),
            bind(("f9",), mode="double_tap"))),))
    engine, fired = make(cfg)
    engine.foreground_app = "chrome.exe"
    engine.handle(KeyEvent("f9", True, 0))
    engine.handle(KeyEvent("f9", False, 50))
    engine.foreground_app = "code.exe"
    engine.handle(KeyEvent("f9", True, 200))
    assert fired == []  # first tap was in Chrome, not Code
    engine.handle(KeyEvent("f9", False, 250))
    engine.handle(KeyEvent("f9", True, 400))
    assert len(fired) == 1  # two taps in Code do pair


def test_set_config_resets_hold_clock():
    original = bind(("f9",), mode="hold", hold_ms=400)
    engine, fired = make(cfg_with(original))
    engine.handle(KeyEvent("f9", True, 0))
    edited = bind(("f10",), mode="hold", hold_ms=400, id=original.id)
    engine.set_config(cfg_with(edited))
    engine.handle(KeyEvent("f10", True, 100))
    engine.tick(450)  # old clock would fire here; new press is 350 ms in
    assert fired == []
    engine.tick(500)
    assert len(fired) == 1


# --- models ---

def test_mouse_left_right_need_modifier():
    assert bind(("mouse_left",)).validate()
    assert bind(("mouse_right",), mode="hold").validate()
    assert bind(("ctrl", "mouse_left"), mode="chord").validate() == []
    assert bind(("mouse_middle",)).validate() == []
    assert bind(("mouse_x1",)).validate() == []
    proposals, errors = parse_sentence_partial("mouse left opens YouTube")
    assert proposals == [] and errors


def test_app_scope_must_be_process_name():
    assert bind(("f9",), app="Google Chrome").validate()
    assert bind(("f9",), app="chrome").validate() == []
    assert bind(("f9",), app="chrome.exe").validate() == []


def test_action_and_step_canonicalise():
    action = Action(type="KEY_COMBO", keys=("control", "caps lock", "ctrl"))
    assert action.type == "key_combo"
    assert action.keys == ("ctrl", "caps_lock")
    assert action.validate() == []
    step = MacroStep(op="KEY", key="Caps Lock")
    assert step.op == "key" and step.key == "caps_lock"
    assert step.validate() == []


def test_dangerous_protocol_schemes_refused():
    for target in ("ms-msdt:/id PCWDiagnostic", "search-ms:query=x",
                   "ms-officecmd:ofe|u|https://example.com/x.docx"):
        action = Action(type="open_app", target=target)
        assert action.validate(), target
    assert Action(type="open_app", target="ms-settings:").validate() == []
    assert Action(type="open_path",
                  target="shell:Downloads").validate() == []


def test_macro_url_with_spaces_refused():
    step = MacroStep(op="url", target="https://exa mple.com")
    assert step.validate()


# --- store ---

def test_inf_config_values_do_not_quarantine(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"schema_version": 2, "profiles": [],'
                    ' "settings": {"double_tap_ms": 1e999}}')
    store = ConfigStore(path)
    cfg = store.load()
    assert path.exists()  # not quarantined
    assert cfg.settings.double_tap_ms == 350  # falls back to default


def test_newer_config_not_quarantined_and_preserved_on_save(tmp_path):
    path = tmp_path / "config.json"
    newer = json.dumps({"schema_version": 3, "profiles": []})
    path.write_text(newer)
    store = ConfigStore(path)
    cfg = store.load()
    assert path.read_text() == newer  # untouched
    assert "newer" in store.last_recovery
    store.save(cfg)  # user edits anyway: newer file kept as a copy
    copies = [p for p in tmp_path.glob("config.corrupt-*.json")
              if p.read_text() == newer]
    assert copies, "newer config must be preserved before overwrite"


def test_geometry_save_does_not_rotate_backups(tmp_path):
    path = tmp_path / "config.json"
    store = ConfigStore(path)
    cfg = cfg_with(bind(("f9",)))
    store.save(cfg)
    store.save(cfg)  # bak1 now exists
    bak1 = tmp_path / "config.json.bak1"
    assert bak1.exists()
    before = bak1.read_bytes()
    cfg.settings.window_geometry = "1000x700+10+10"
    store.save(cfg, rotate_backups=False)
    assert bak1.read_bytes() == before
    assert not (tmp_path / "config.json.bak2").exists()


def test_v1_migration_parks_mouse_left_and_junk_scope():
    from keyware2.core.store import migrate
    data = {"version": 1, "profiles": [{"name": "Global", "bindings": [
        {"keys": ["mouse_left"], "mode": "tap",
         "action": {"type": "open_url", "url": "https://example.com"}},
        {"keys": ["f9"], "mode": "tap", "app": "Google Chrome",
         "action": {"type": "lock_screen"}},
        {"keys": ["f10"], "mode": "tap",
         "action": {"type": "lock_screen"}}]}]}
    cfg = Config.from_dict(migrate(data))
    assert cfg.validate() == []  # parked, not import-refusing
    assert [b.enabled for b in cfg.profiles[0].bindings] == [
        False, False, True]


# --- conflicts ---

def test_tap_subset_message_is_accurate():
    cfg = cfg_with(bind(("k",)), bind(("ctrl", "k"), mode="chord"))
    messages = [c.message for c in find_conflicts(cfg)]
    assert any("order you press" in m for m in messages)
    assert not any("fires both" in m for m in messages)


def test_hold_chord_overlap_warns():
    # Updated for 2.7 exact-modifier holds: Ctrl+F9 never starts a
    # hold-F9, so that pair must NOT warn "fires both" any more.
    # The same exact chord as hold + chord still fires both.
    cfg = cfg_with(bind(("f9",), mode="hold"),
                   bind(("ctrl", "f9"), mode="chord"))
    messages = [c.message for c in find_conflicts(cfg)]
    assert not any("fires both" in m for m in messages)
    cfg = cfg_with(bind(("ctrl", "f9"), mode="hold"),
                   bind(("ctrl", "f9"), mode="chord"))
    messages = [c.message for c in find_conflicts(cfg)]
    assert any("fires both" in m for m in messages)


# --- macro text ---

@pytest.mark.parametrize("text", ["  hi  ", 'say "hi"', "line1\nline2",
                                  "tab\there", "back\\slash", "plain"])
def test_macro_type_round_trip(text):
    steps = (MacroStep(op="text", text=text),)
    assert parse_macro_text(format_macro_text(steps)) == steps


def test_macro_tab_separator_and_unknown_step_visible():
    assert parse_macro_text("key\tenter")[0].key == "enter"
    shown = format_macro_text((MacroStep(op="bogus"),))
    assert "bogus" in shown  # shown as a comment, not dropped silently


# --- script ---

def test_script_else_if_chain():
    typed = []
    from types import SimpleNamespace
    from keyware2.core.script import ScriptContext, execute_script
    effects = SimpleNamespace(
        type_text=typed.append, send_keys=lambda k: None,
        click=lambda b: None, open_action=lambda a: None,
        sleep=lambda s: None)
    source = ('if mod ctrl\n type "a"\nelse if mod alt\n type "b"\n'
              'else\n type "c"\nend')
    for mods, want in [(frozenset({"ctrl"}), "a"),
                       (frozenset({"alt"}), "b"), (frozenset(), "c")]:
        typed.clear()
        execute_script(source, effects=effects,
                       action=Action(type="none"),
                       ctx=ScriptContext(mods=mods), variables={})
        assert typed == [want]
    assert validate_script("else if mod ctrl\n do\nend")
    assert validate_script(
        "if mod ctrl\n do\nelse\n stop\nelse if mod alt\n do\nend")


def test_script_tab_and_click_x1():
    assert validate_script('type\t"hi"') == []
    assert validate_script("click x1") == []
    assert validate_script("click x2") == []


# --- parser ---

def test_parser_typed_negation_in_sequence():
    [b] = parse_sentence("F9 opens YouTube then types don't panic")
    assert b.action.type == "macro"
    texts = [s.text for s in b.action.steps if s.op == "text"]
    assert texts == ["don't panic"]


def test_parser_swap_same_key_and_remap_to_self_refused():
    for sentence in ("swap caps lock and caps lock",
                     "caps lock becomes caps lock"):
        proposals, errors = parse_sentence_partial(sentence)
        assert proposals == [] and errors, sentence


def test_parser_media_bare_count():
    [b] = parse_sentence("F9 volume up 3")
    assert b.action.type == "macro" and len(b.action.steps) == 3
    proposals, errors = parse_sentence_partial("F9 volume up 99")
    assert proposals == [] and errors


def test_parser_wait_needs_unit():
    proposals, errors = parse_sentence_partial("F9 waits 500 then types hi")
    assert proposals == []
    assert any("unit" in e for e in errors)


# --- actions / hook helpers ---

def test_type_text_cancellable_in_chunks():
    typed = []
    runner = ActionRunner(type_text=typed.append)
    state = {"cancel": False}

    def backend(text):
        typed.append(text)
        state["cancel"] = True  # panic lands after the first chunk

    runner._type_text = backend
    from keyware2.core.script import ScriptCancelled
    with pytest.raises(ScriptCancelled):
        runner.run(Action(type="type_text", text="x" * 1000),
                   cancelled=lambda: state["cancel"])
    assert typed == ["x" * 200]


def test_stuck_poll_checks_both_modifier_variants():
    # Only R-Shift (0xA1) is down; L-Shift (0xA0) is up.
    state = lambda vk: 0x8000 if vk == 0xA1 else 0
    assert key_physically_down("shift", state) is True
    assert key_physically_down("ctrl", state) is False


def test_send_and_type_plans():
    plan = send_plan(("ctrl", "delete"))
    # Delete carries the extended flag, Ctrl does not.
    assert plan[0][1] == 0 and plan[1][1] & 0x0001
    assert plan[-1][1] & 0x0002  # key-up last
    typed = type_plan("a\r\nb\tc")
    vks = [vk for vk, _scan, flags in typed if not flags & 0x0004]
    assert vks.count(0x0D) == 2  # one Enter down+up, not two
    assert vks.count(0x09) == 2  # Tab down+up

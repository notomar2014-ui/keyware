import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import pytest
from keyware2.core.actions import ActionError, ActionRunner
from keyware2.core.conflicts import find_conflicts
from keyware2.core.engine import ActionWorker, KeyEvent, TriggerEngine
from keyware2.core.models import Action, Binding, Config, Profile
from keyware2.core.parser import ParseError, parse_sentence
from keyware2.core.store import ConfigError, ConfigStore, migrate

def cfg_with(*bindings, apps=()):
    return Config(profiles=(Profile(name="Global", apps=apps, bindings=tuple(bindings)),))

def url_binding(key="f9", **kw):
    return Binding(keys=(key,), action=Action(type="open_url", target="https://example.com"), **kw)

# models / validation
def test_panic_chord_cannot_be_bound():
    b = Binding(keys=("ctrl", "alt", "shift", "esc"), action=Action(type="none"))
    assert any("panic" in e for e in b.validate())

def test_blocked_path_extension():
    b = Binding(keys=("f9",), action=Action(type="open_path", target="C:/x/run.bat"))
    assert b.validate()

def test_round_trip():
    cfg = cfg_with(url_binding())
    assert Config.from_dict(cfg.to_dict()).profiles[0].bindings[0].keys == ("f9",)

# store stability
def test_atomic_save_and_backup(tmp_path):
    store = ConfigStore(tmp_path / "config.json")
    store.save(cfg_with(url_binding()))
    store.save(cfg_with(url_binding("f10")))
    assert store.load().profiles[0].bindings[0].keys == ("f10",)
    assert store._backup_path(1).exists()

def test_corrupt_config_recovers_from_backup(tmp_path):
    store = ConfigStore(tmp_path / "config.json")
    store.save(cfg_with(url_binding()))
    store.save(cfg_with(url_binding("f10")))
    store.path.write_text("{not json", encoding="utf-8")
    recovered = store.load()
    assert recovered.profiles[0].bindings[0].keys == ("f9",)
    assert store.last_recovery
    assert list(tmp_path.glob("config.corrupt-*.json"))

def test_invalid_config_refused(tmp_path):
    store = ConfigStore(tmp_path / "config.json")
    bad = cfg_with(Binding(keys=(), action=Action(type="none")))
    with pytest.raises(ConfigError):
        store.save(bad)
    assert not store.path.exists()

def test_v1_migration():
    data = {"profiles": {"Global": {"bindings": [
        {"trigger": "f9", "action": "open_url", "target": "https://example.com"}]}}}
    cfg = Config.from_dict(migrate(data))
    assert cfg.profiles[0].bindings[0].action.type == "open_url"

# conflicts
def test_duplicate_conflict():
    conflicts = find_conflicts(cfg_with(url_binding(), url_binding()))
    assert any(c.severity == "error" for c in conflicts)

def test_app_scoped_not_conflict_with_global():
    conflicts = find_conflicts(cfg_with(url_binding(), url_binding(app="chrome.exe")))
    assert not any(c.severity == "error" for c in conflicts)

# parser
@pytest.mark.parametrize("sentence,keys,atype", [
    ("F9 opens YouTube", ("f9",), "open_url"),
    ("F10 locks my PC", ("f10",), "lock_screen"),
    ("Caps Lock types hello@example.com", ("caps_lock",), "type_text"),
    ("F8 volume up", ("f8",), "media"),
    ("F7 opens Calculator", ("f7",), "open_app"),
    ("ctrl+shift+k opens GitHub", ("ctrl", "shift", "k"), "open_url"),
])
def test_parser(sentence, keys, atype):
    [b] = parse_sentence(sentence)
    assert b.keys == keys and b.action.type == atype

def test_parser_multi_and_scope_and_hold():
    a, b = parse_sentence("Hold F10 locks my PC and F7 opens Calculator in Chrome")
    assert a.mode == "hold" and b.app == "chrome.exe"

def test_parser_rejects_gibberish():
    with pytest.raises(ParseError):
        parse_sentence("banana banana banana")

# engine
def make_engine(cfg):
    fired = []
    return TriggerEngine(cfg, fired.append), fired

def test_tap_and_passthrough():
    engine, fired = make_engine(cfg_with(url_binding()))
    assert engine.handle(KeyEvent("f9", True, 0)) is True
    assert engine.handle(KeyEvent("x", True, 5)) is False
    assert len(fired) == 1

def test_injected_events_ignored():
    engine, fired = make_engine(cfg_with(url_binding()))
    assert engine.handle(KeyEvent("f9", True, 0, injected=True)) is False
    assert not fired

def test_hold_fires_while_held_and_tap_action():
    hold = Binding(keys=("f9",), mode="hold", hold_ms=400,
                   action=Action(type="lock_screen"),
                   tap_action=Action(type="media", target="volume_up"))
    engine, fired = make_engine(cfg_with(hold))
    engine.handle(KeyEvent("f9", True, 0))
    engine.tick(399); assert not fired
    engine.tick(400); assert fired[0].action.type == "lock_screen"
    engine.handle(KeyEvent("f9", False, 500))
    engine.handle(KeyEvent("f9", True, 1000))
    engine.handle(KeyEvent("f9", False, 1100))
    assert fired[-1].action.type == "media"

def test_double_tap_defers_tap():
    tap = url_binding()
    double = Binding(keys=("f9",), mode="double_tap", action=Action(type="lock_screen"))
    engine, fired = make_engine(cfg_with(tap, double))
    engine.handle(KeyEvent("f9", True, 0)); engine.handle(KeyEvent("f9", False, 50))
    engine.tick(400)
    assert [b.action.type for b in fired] == ["open_url"]
    engine.handle(KeyEvent("f9", True, 1000)); engine.handle(KeyEvent("f9", False, 1050))
    engine.handle(KeyEvent("f9", True, 1200))
    assert fired[-1].action.type == "lock_screen"

def test_leader_sequence_and_timeout():
    leader = Binding(keys=("caps_lock",), mode="leader", leader_keys=("y",),
                     action=Action(type="open_url", target="https://youtube.com"))
    engine, fired = make_engine(cfg_with(leader))
    engine.handle(KeyEvent("caps_lock", True, 0)); engine.handle(KeyEvent("caps_lock", False, 50))
    engine.handle(KeyEvent("y", True, 200))
    assert len(fired) == 1
    engine.handle(KeyEvent("caps_lock", True, 1000)); engine.handle(KeyEvent("caps_lock", False, 1050))
    engine.tick(3000)
    engine.handle(KeyEvent("y", True, 3100))
    assert len(fired) == 1

def test_panic_and_pause():
    engine, fired = make_engine(cfg_with(url_binding()))
    for i, k in enumerate(["ctrl", "alt", "shift", "esc"]):
        engine.handle(KeyEvent(k, True, i))
    assert engine.enabled is False
    assert engine.handle(KeyEvent("f9", True, 100)) is False

def test_per_app_profile_and_scope():
    gaming = Profile(name="Gaming", apps=("javaw.exe",), bindings=(url_binding(),))
    cfg = Config(profiles=(Profile(name="Global"), gaming))
    engine, fired = make_engine(cfg)
    engine.foreground_app = "javaw.exe"
    assert engine.handle(KeyEvent("f9", True, 0)) is True
    assert engine.handle(KeyEvent("f9", False, 50)) is True  # paired release
    engine.foreground_app = "notepad.exe"
    assert engine.handle(KeyEvent("f9", True, 100)) is False

def test_worker_contains_errors():
    def boom(binding): raise RuntimeError("nope")
    worker = ActionWorker(boom)
    worker.submit(url_binding()); worker.join()
    assert worker.errors

# actions
def test_action_runner_backends():
    sent, typed = [], []
    runner = ActionRunner(send_keys=sent.append, type_text=typed.append)
    runner.run(Action(type="key_combo", keys=("ctrl", "c")))
    runner.run(Action(type="type_text", text="hi"))
    assert sent == [("ctrl", "c")] and typed == ["hi"]

def test_action_runner_macro_and_errors():
    from keyware2.core.models import MacroStep
    sent = []
    runner = ActionRunner(send_keys=sent.append, sleeper=lambda s: None)
    runner.run(Action(type="macro", steps=(MacroStep(op="delay", ms=10),
                                           MacroStep(op="key", key="enter"))))
    assert sent == [("enter",)]
    with pytest.raises(ActionError):
        ActionRunner().run(Action(type="type_text", text="hi"))

# --- 2.0.1 audit regressions ---
def test_hold_tap_action_no_double_fire():
    hold = Binding(keys=("f9",), mode="hold", hold_ms=400,
                   action=Action(type="lock_screen"),
                   tap_action=Action(type="media", target="volume_up"))
    engine, fired = make_engine(cfg_with(hold))
    engine.handle(KeyEvent("f9", True, 0))
    engine.tick(400)
    engine.handle(KeyEvent("f9", False, 500))
    assert [b.action.type for b in fired] == ["lock_screen"]  # exactly one

def test_hold_release_past_hold_ms_without_tick_no_tap():
    hold = Binding(keys=("f9",), mode="hold", hold_ms=400,
                   action=Action(type="lock_screen"),
                   tap_action=Action(type="media", target="volume_up"))
    engine, fired = make_engine(cfg_with(hold))
    engine.handle(KeyEvent("f9", True, 0))
    engine.handle(KeyEvent("f9", False, 900))  # tick never ran
    assert fired == []

def test_autorepeat_does_not_refire_tap():
    engine, fired = make_engine(cfg_with(url_binding()))
    for t in (0, 100, 200, 300):
        assert engine.handle(KeyEvent("f9", True, t)) is True
    assert len(fired) == 1
    engine.handle(KeyEvent("f9", False, 400))
    engine.handle(KeyEvent("f9", True, 500))
    assert len(fired) == 2

def test_autorepeat_unbound_passes_through_and_pause_no_retoggle():
    engine, fired = make_engine(cfg_with(url_binding()))
    assert engine.handle(KeyEvent("x", True, 0)) is False
    assert engine.handle(KeyEvent("x", True, 100)) is False  # repeat, unbound
    engine.handle(KeyEvent("x", False, 150))
    for i, k in enumerate(["ctrl", "alt", "f12"]):
        engine.handle(KeyEvent(k, True, 200 + i))
    assert engine.enabled is False
    engine.handle(KeyEvent("f12", True, 300))  # autorepeat of pause chord
    assert engine.enabled is False  # did not toggle back on

def test_autorepeat_double_tap_and_leader():
    double = Binding(keys=("f9",), mode="double_tap", action=Action(type="lock_screen"))
    engine, fired = make_engine(cfg_with(double))
    engine.handle(KeyEvent("f9", True, 0))
    engine.handle(KeyEvent("f9", True, 100))  # repeat, not second tap
    assert fired == []

def test_parser_press_combo_action():
    [b] = parse_sentence("F6 press ctrl+c")
    assert b.keys == ("f6",) and b.mode == "tap"
    assert b.action.type == "key_combo" and b.action.keys == ("ctrl", "c")
    [b] = parse_sentence("ctrl+c press ctrl+v")
    assert b.keys == ("ctrl", "c") and b.action.keys == ("ctrl", "v")
    [b] = parse_sentence("k press ctrl+v")
    assert b.keys == ("k",) and b.action.keys == ("ctrl", "v")

def test_profile_rename_delete():
    cfg = Config(profiles=(Profile(name="Global"), Profile(name="Gaming")))
    gid, gaming_id = cfg.profiles[0].id, cfg.profiles[1].id
    renamed = cfg.rename_profile(gaming_id, "  FPS  ")
    assert renamed.profiles[1].name == "FPS"
    with pytest.raises(ValueError):
        cfg.rename_profile(gaming_id, "global")  # duplicate, case-insensitive
    with pytest.raises(ValueError):
        cfg.rename_profile(gaming_id, "   ")
    deleted = renamed.delete_profile(renamed.active_profile_id)
    assert len(deleted.profiles) == 1
    assert deleted.active_profile_id == deleted.profiles[0].id
    with pytest.raises(ValueError):
        deleted.delete_profile(deleted.profiles[0].id)  # last profile

def test_v1_migration_top_level_bindings():
    data = {"bindings": [{"trigger": "f9", "action": "open_url",
                          "target": "https://example.com"}]}
    cfg = Config.from_dict(migrate(data))
    assert cfg.profiles[0].bindings[0].keys == ("f9",)

def test_examples_parse_and_no_misleading_email_chip():
    from keyware2.ui.app import EXAMPLES
    assert not any("my email" in ex for ex in EXAMPLES)
    for ex in EXAMPLES:
        assert parse_sentence(ex), ex

# --- 2.2.1 polish-pass regressions ---
def test_app_scoped_binding_wins_alone_not_both():
    global_b = url_binding()
    scoped = Binding(keys=("f9",), app="chrome.exe",
                     action=Action(type="lock_screen"))
    engine, fired = make_engine(cfg_with(global_b, scoped))
    engine.foreground_app = "chrome.exe"
    engine.handle(KeyEvent("f9", True, 0))
    assert [b.action.type for b in fired] == ["lock_screen"]  # only winner
    engine.handle(KeyEvent("f9", False, 50))
    engine.foreground_app = "notepad.exe"
    engine.handle(KeyEvent("f9", True, 100))
    assert fired[-1].action.type == "open_url"

def test_exact_duplicates_fire_once_and_tap_chord_collide():
    engine, fired = make_engine(cfg_with(url_binding(), url_binding()))
    engine.handle(KeyEvent("f9", True, 0))
    assert len(fired) == 1
    chord = Binding(keys=("f9",), mode="chord", action=Action(type="lock_screen"))
    assert any(c.severity == "error"
               for c in find_conflicts(cfg_with(url_binding(), chord)))

def test_set_config_does_not_unpause():
    engine, fired = make_engine(cfg_with(url_binding()))
    for i, k in enumerate(["ctrl", "alt", "f12"]):
        engine.handle(KeyEvent(k, True, i))
    assert engine.enabled is False
    engine.set_config(cfg_with(url_binding("f10")))  # an edit while paused
    assert engine.enabled is False
    assert engine.handle(KeyEvent("f10", True, 100)) is False
    assert fired == []

def test_leader_sequence_order_and_wrong_key_cancels():
    leader = Binding(keys=("caps_lock",), mode="leader", leader_keys=("y", "t"),
                     action=Action(type="open_url", target="https://youtube.com"))
    assert leader.leader_keys == ("y", "t")  # order preserved, not sorted
    assert leader.trigger_label == "Caps Lock then Y then T"
    engine, fired = make_engine(cfg_with(leader))
    engine.handle(KeyEvent("caps_lock", True, 0))
    engine.handle(KeyEvent("caps_lock", False, 10))
    assert engine.handle(KeyEvent("t", True, 20)) is False  # wrong order
    engine.handle(KeyEvent("t", False, 25))
    assert fired == []
    engine.handle(KeyEvent("caps_lock", True, 100))
    engine.handle(KeyEvent("caps_lock", False, 110))
    assert engine.handle(KeyEvent("y", True, 120)) is True
    assert engine.handle(KeyEvent("t", True, 130)) is True
    assert len(fired) == 1

def test_two_holds_sharing_first_key_both_fire():
    a = Binding(keys=("ctrl", "f9"), mode="hold", hold_ms=300,
                action=Action(type="lock_screen"))
    b = Binding(keys=("ctrl", "f10"), mode="hold", hold_ms=300,
                action=Action(type="screenshot"))
    engine, fired = make_engine(cfg_with(a, b))
    engine.handle(KeyEvent("ctrl", True, 0))
    engine.handle(KeyEvent("f9", True, 10))
    engine.handle(KeyEvent("f10", True, 20))
    engine.tick(400)
    assert {x.action.type for x in fired} == {"lock_screen", "screenshot"}

def test_deferred_tap_not_lost_without_tick():
    tap = url_binding()
    double = Binding(keys=("f9",), mode="double_tap",
                     action=Action(type="lock_screen"))
    engine, fired = make_engine(cfg_with(tap, double))
    engine.handle(KeyEvent("f9", True, 0)); engine.handle(KeyEvent("f9", False, 50))
    # next press long after the window, tick never ran: first tap must fire
    engine.handle(KeyEvent("f9", True, 2000))
    assert [b.action.type for b in fired] == ["open_url"]

def test_copilot_burst_folds_into_one_key():
    copilot = Binding(keys=("copilot",),
                      action=Action(type="open_url", target="https://example.com"))
    engine, fired = make_engine(cfg_with(copilot))
    released = []
    engine.on_copilot_press = lambda: released.append(True)
    assert engine.handle(KeyEvent("win", True, 0)) is False
    assert engine.handle(KeyEvent("shift", True, 1)) is False
    assert engine.handle(KeyEvent("f23", True, 2)) is True
    assert len(fired) == 1 and released == [True]
    assert engine.handle(KeyEvent("f23", True, 100)) is True   # autorepeat
    assert len(fired) == 1
    assert engine.handle(KeyEvent("f23", False, 200)) is True
    assert engine.handle(KeyEvent("shift", False, 201)) is True
    assert engine.handle(KeyEvent("win", False, 202)) is True
    # no copilot binding -> win+shift+f23 is an ordinary chord, untouched
    engine2, fired2 = make_engine(cfg_with(url_binding()))
    engine2.handle(KeyEvent("win", True, 0)); engine2.handle(KeyEvent("shift", True, 1))
    assert engine2.handle(KeyEvent("f23", True, 2)) is False
    assert fired2 == []

def test_unknown_keys_and_blocked_paths_rejected():
    assert Binding(keys=("banana",), action=Action(type="none")).validate()
    assert Binding(keys=("f99",), action=Action(type="none")).validate()
    assert Action(type="key_combo", keys=("ctrl", "banana")).validate()
    for target in ("C:/x/run.bat ", "C:/x/run.bat.", "C:/x/run.ps1",
                   "C:/x/run.py", "C:/x/shortcut.lnk"):
        assert Action(type="open_path", target=target).validate(), target
    assert Action(type="open_app", target="calc.exe").validate() == []
    assert Action(type="open_app", target="run.bat").validate()
    from keyware2.core.models import MacroStep
    macro = Action(type="macro", steps=(MacroStep(op="app", target="x.bat"),))
    assert macro.validate()
    assert Action(type="macro",
                  steps=(MacroStep(op="key", key="banana"),)).validate()

def test_app_scope_normalised_to_process_name():
    assert url_binding(app="Chrome").app == "chrome.exe"
    prof = Profile(name="B", apps="chrome")
    assert prof.apps == ("chrome.exe",)

def test_accent_is_monochrome_and_old_purple_migrated():
    from keyware2.core.models import Settings
    assert Settings().accent == "#111111"
    assert Settings.from_dict({"accent": "#6c5ce7"}).accent == "#111111"

def test_malformed_config_fields_do_not_crash():
    cfg = Config.from_dict({"profiles": [{"name": "G", "apps": "chrome.exe",
        "bindings": [{"keys": "f9", "hold_ms": "soon",
                      "action": {"type": "none"}}]}],
        "settings": {"double_tap_ms": "abc", "leader_timeout_ms": None}})
    assert cfg.profiles[0].bindings[0].keys == ("f9",)
    assert cfg.profiles[0].bindings[0].hold_ms == 400
    assert cfg.settings.double_tap_ms == 350
    # duplicate ids regenerated so edit/toggle hit exactly one binding
    dup = {"profiles": [{"name": "G", "id": "p1", "bindings": [
        {"id": "b1", "keys": ["f9"], "action": {"type": "none"}},
        {"id": "b1", "keys": ["f10"], "action": {"type": "none"}}]}]}
    ids = [b.id for b in Config.from_dict(dup).profiles[0].bindings]
    assert len(set(ids)) == 2

def test_store_load_prefers_valid_backup_over_invalid_main(tmp_path):
    store = ConfigStore(tmp_path / "config.json")
    store.save(cfg_with(url_binding()))
    store.save(cfg_with(url_binding("f10")))
    bad = cfg_with(Binding(keys=("ctrl", "alt", "shift", "esc"),
                           action=Action(type="none")))
    store.path.write_text(json.dumps(bad.to_dict()), encoding="utf-8")
    recovered = store.load()
    assert recovered.profiles[0].bindings[0].keys == ("f9",)
    assert "Recovered" in store.last_recovery

def test_store_export_import_roundtrip_and_friendly_errors(tmp_path):
    store = ConfigStore(tmp_path / "config.json")
    dest = tmp_path / "export.json"
    store.export_to(dest, cfg_with(url_binding()))
    assert store.import_from(dest).profiles[0].bindings[0].keys == ("f9",)
    junk = tmp_path / "junk.json"; junk.write_text("not json", encoding="utf-8")
    with pytest.raises(ConfigError, match="not a Keyware config"):
        store.import_from(junk)
    with pytest.raises(ConfigError, match="Could not read"):
        store.import_from(tmp_path / "missing.json")

def test_parser_quoted_text_and_does_nothing():
    a, b = parse_sentence('F9 types "fish and chips" and F10 locks my PC')
    assert a.action.text == "fish and chips" and b.action.type == "lock_screen"
    [c] = parse_sentence("F9 does nothing")
    assert c.action.type == "none"
    [d] = parse_sentence("Copilot key opens YouTube")
    assert d.keys == ("copilot",)

def test_action_runner_uppercase_url():
    opened = []
    import keyware2.core.actions as actions_mod
    orig = actions_mod.webbrowser.open
    actions_mod.webbrowser.open = lambda url: opened.append(url) or True
    try:
        ActionRunner().run(Action(type="open_url", target="HTTPS://example.com"))
        ActionRunner().run(Action(type="open_url", target="www.example.com"))
    finally:
        actions_mod.webbrowser.open = orig
    assert opened == ["HTTPS://example.com", "https://www.example.com"]

def test_modifier_tracker_and_utf16():
    from keyware2.platform.windows_hook import ModifierTracker, utf16_units
    t = ModifierTracker()
    assert t.feed(0xA2, "ctrl", True) == "emit"     # L-Ctrl down
    assert t.feed(0xA3, "ctrl", True) == "swallow"  # R-Ctrl down too
    assert t.feed(0xA2, "ctrl", False) == "swallow"  # L up, R still held
    assert t.feed(0xA3, "ctrl", False) == "emit"    # last release
    assert t.feed(0xA2, "ctrl", True) == "emit"
    assert t.feed(0xA2, "ctrl", True) == "emit"     # autorepeat
    assert utf16_units("a\U0001F600") == [0x61, 0xD83D, 0xDE00]

# --- 2.3.0 perfection-pass regressions ---
def test_hold_down_swallowed_and_partial_chord_no_tap():
    hold = Binding(keys=("caps_lock",), mode="hold", hold_ms=400,
                   action=Action(type="lock_screen"))
    engine, fired = make_engine(cfg_with(hold))
    assert engine.handle(KeyEvent("caps_lock", True, 0)) is True  # no caps toggle
    assert engine.handle(KeyEvent("caps_lock", True, 100)) is True  # repeat hidden
    assert engine.handle(KeyEvent("caps_lock", False, 200)) is True
    chord_hold = Binding(keys=("ctrl", "f9"), mode="hold", hold_ms=400,
                         action=Action(type="lock_screen"),
                         tap_action=Action(type="media", target="volume_up"))
    engine, fired = make_engine(cfg_with(chord_hold))
    assert engine.handle(KeyEvent("f9", True, 0)) is False   # partial: passes
    assert engine.handle(KeyEvent("f9", False, 100)) is False
    assert fired == []  # tap action must not fire for half a chord

def test_swallowed_down_pairs_up_and_repeats():
    chord = Binding(keys=("ctrl", "k"), mode="chord",
                    action=Action(type="lock_screen"))
    engine, fired = make_engine(cfg_with(chord))
    engine.handle(KeyEvent("ctrl", True, 0))
    assert engine.handle(KeyEvent("k", True, 10)) is True
    assert engine.handle(KeyEvent("k", True, 100)) is True   # repeat
    assert engine.handle(KeyEvent("k", False, 200)) is True  # paired up
    leader = Binding(keys=("caps_lock",), mode="leader", leader_keys=("y",),
                     action=Action(type="lock_screen"))
    engine, fired = make_engine(cfg_with(leader))
    engine.handle(KeyEvent("caps_lock", True, 0))
    assert engine.handle(KeyEvent("caps_lock", False, 10)) is True
    assert engine.handle(KeyEvent("y", True, 20)) is True
    assert engine.handle(KeyEvent("y", True, 500)) is True   # no leaked repeat
    assert engine.handle(KeyEvent("y", False, 600)) is True

def test_pause_drops_pending_tap_and_leader():
    tap = url_binding()
    double = Binding(keys=("f9",), mode="double_tap",
                     action=Action(type="lock_screen"))
    engine, fired = make_engine(cfg_with(tap, double))
    engine.handle(KeyEvent("f9", True, 0)); engine.handle(KeyEvent("f9", False, 50))
    for i, k in enumerate(["ctrl", "alt", "f12"]):
        engine.handle(KeyEvent(k, True, 100 + i))
    for k in ["f12", "alt", "ctrl"]:
        engine.handle(KeyEvent(k, False, 200))
    for i, k in enumerate(["ctrl", "alt", "f12"]):
        engine.handle(KeyEvent(k, True, 6000 + i))
    engine.tick(7000)
    assert fired == []  # stale deferred tap must not fire after resume

def test_cross_scope_tap_double_tap_defers():
    tap = url_binding(app="chrome.exe")
    double = Binding(keys=("f9",), mode="double_tap",
                     action=Action(type="lock_screen"))
    engine, fired = make_engine(cfg_with(tap, double))
    engine.foreground_app = "chrome.exe"
    engine.handle(KeyEvent("f9", True, 0)); engine.handle(KeyEvent("f9", False, 50))
    assert fired == []  # deferred, waiting to tell tap from double-tap
    engine.handle(KeyEvent("f9", True, 200))
    assert [b.action.type for b in fired] == ["lock_screen"]

def test_two_leaders_same_key_sequence_picks_winner():
    a = Binding(keys=("caps_lock",), mode="leader", leader_keys=("y",),
                action=Action(type="open_url", target="https://y.example.com"))
    b = Binding(keys=("caps_lock",), mode="leader", leader_keys=("g", "m"),
                action=Action(type="open_url", target="https://g.example.com"))
    engine, fired = make_engine(cfg_with(a, b))
    engine.handle(KeyEvent("caps_lock", True, 0))
    engine.handle(KeyEvent("caps_lock", False, 10))
    assert engine.handle(KeyEvent("g", True, 20)) is True
    assert engine.handle(KeyEvent("m", True, 30)) is True
    assert [x.action.target for x in fired] == ["https://g.example.com"]
    engine.handle(KeyEvent("g", False, 40)); engine.handle(KeyEvent("m", False, 50))
    engine.handle(KeyEvent("caps_lock", True, 100))
    engine.handle(KeyEvent("caps_lock", False, 110))
    engine.handle(KeyEvent("y", True, 120))
    assert fired[-1].action.target == "https://y.example.com"
    # prefix sequences warn in conflict detection
    short = Binding(keys=("caps_lock",), mode="leader", leader_keys=("y",),
                    action=Action(type="none"))
    long = Binding(keys=("caps_lock",), mode="leader", leader_keys=("y", "t"),
                   action=Action(type="none"))
    assert any("leader sequence" in c.message
               for c in find_conflicts(cfg_with(short, long)))

def test_force_release_clears_stuck_key():
    engine, fired = make_engine(cfg_with(url_binding()))
    engine.handle(KeyEvent("ctrl", True, 0))  # key-up will be "missed"
    assert engine.held_keys() == ("ctrl",)
    engine.force_release("ctrl")
    assert engine.held_keys() == ()
    assert engine.handle(KeyEvent("f9", True, 100)) is True
    assert len(fired) == 1

def test_worker_errors_bounded():
    def boom(binding): raise RuntimeError("nope")
    worker = ActionWorker(boom)
    for _ in range(60):
        worker.submit(url_binding())
    worker.join(timeout=5)
    assert 0 < len(worker.errors) <= ActionWorker.MAX_ERRORS

def test_conflict_subset_and_hold_double_warnings():
    subset = cfg_with(url_binding("k"),
                      Binding(keys=("ctrl", "k"), mode="chord",
                              action=Action(type="lock_screen")))
    assert any("part of" in c.message for c in find_conflicts(subset))
    both = cfg_with(Binding(keys=("f9",), mode="hold", action=Action(type="none")),
                    Binding(keys=("f9",), mode="double_tap",
                            action=Action(type="none")))
    assert any("hold and" in c.message for c in find_conflicts(both))

def test_parser_earliest_trigger_and_verb_first():
    [b] = parse_sentence("F9 types caps lock")
    assert b.keys == ("f9",) and b.action.text == "caps lock"
    [b] = parse_sentence("F9 types volume up")
    assert b.action.type == "type_text" and b.action.text == "volume up"
    a, b = parse_sentence("F9 opens YouTube, F10 locks my PC")
    assert a.keys == ("f9",) and b.keys == ("f10",)
    # Ctrl+Alt+Delete is reserved by Windows: it can never fire as a
    # trigger, so the parser refuses it instead of proposing it (B8).
    with pytest.raises(ParseError, match="reserved by Windows"):
        parse_sentence("ctrl+alt+delete opens task manager")
    [b] = parse_sentence("ctrl+space opens YouTube")
    assert b.keys == ("ctrl", "space")
    [b] = parse_sentence("mouse x1 opens YouTube")
    assert b.keys == ("mouse_x1",)
    [b] = parse_sentence("make F9 open YouTube")
    assert b.keys == ("f9",) and b.action.type == "open_url"
    [b] = parse_sentence("bind F9 to open YouTube")
    assert b.keys == ("f9",)
    [b] = parse_sentence("F9 lock")
    assert b.action.type == "lock_screen"
    [b] = parse_sentence("F9 pause music")
    assert b.action.type == "media"
    [b] = parse_sentence("F7 opens Calculator in code")
    assert b.app == "code.exe"
    [b] = parse_sentence("F9 press caps lock")
    assert b.action.keys == ("caps_lock",)
    [b] = parse_sentence("F9 press volume up")
    assert b.action.type == "media" and b.action.target == "volume_up"

def test_parser_leader_and_hold_duration():
    [b] = parse_sentence("Caps Lock then Y opens YouTube")
    assert b.mode == "leader" and b.keys == ("caps_lock",)
    assert b.leader_keys == ("y",) and b.action.type == "open_url"
    [b] = parse_sentence("Caps Lock then y+t opens YouTube")
    assert b.leader_keys == ("y", "t")
    [b] = parse_sentence("Hold F10 for 2 seconds locks my PC")
    assert b.mode == "hold" and b.hold_ms == 2000
    assert b.action.type == "lock_screen"

def test_bool_coercion_and_pause_sanitised():
    from keyware2.core.models import Settings
    s = Settings.from_dict({"enabled": "false", "show_toasts": "no",
                            "pause_hotkey": ["banana"]})
    assert s.enabled is False and s.show_toasts is False
    assert s.pause_hotkey == ("ctrl", "alt", "f12")
    s = Settings.from_dict({"pause_hotkey": ["ctrl", "alt", "shift", "esc"]})
    assert s.pause_hotkey == ("ctrl", "alt", "f12")  # panic cannot be pause
    b = Binding.from_dict({"keys": ["f9"], "enabled": "false",
                           "action": {"type": "none"}})
    assert b.enabled is False
    assert Settings.from_dict({"window_geometry": "junk"}).window_geometry == ""
    assert Settings.from_dict(
        {"window_geometry": "1140x740+10+20"}).window_geometry == "1140x740+10+20"

def test_app_path_scope_and_blocked_disguises():
    assert url_binding(
        app=r"C:\Program Files\Google\Chrome\Application\chrome.exe").app == "chrome.exe"
    for target in (r"C:\x\run.bat:stream", "C:/x/run.bat/", 'C:/x/run.bat"'):
        assert Action(type="open_path", target=target).validate(), target
    assert Action(type="open_url", target="www.").validate()
    assert Action(type="open_url", target="https://exa mple.com").validate()
    assert Action(type="open_url", target="https://example.com").validate() == []
    assert Action(type="type_text", text="x" * 5001).validate()
    from keyware2.core.models import MacroStep
    assert Action(type="macro", steps=tuple(
        MacroStep(op="delay", ms=10_000) for _ in range(7))).validate()
    assert Action(type="key_combo", keys=("ctrl", "mouse_x1")).validate()

def test_junk_entries_skipped_and_global_id_dedupe():
    cfg = Config.from_dict({"profiles": [123, {"name": "Real", "bindings": [42]}]})
    assert [p.name for p in cfg.profiles] == ["Real"]
    assert cfg.validate() == []
    dup = {"profiles": [
        {"name": "A", "bindings": [{"id": "b1", "keys": ["f9"],
                                    "action": {"type": "none"}}]},
        {"name": "B", "bindings": [{"id": "b1", "keys": ["f10"],
                                    "action": {"type": "none"}}]}]}
    ids = [b.id for _, b in Config.from_dict(dup).all_bindings()]
    assert len(set(ids)) == 2
    assert Config(profiles=(Profile(name="G"), Profile(name="g"))).validate()

def test_store_future_schema_and_v1_target_merge():
    with pytest.raises(ConfigError, match="newer version"):
        migrate({"schema_version": 3, "profiles": []})
    data = {"profiles": {"G": {"bindings": [
        {"trigger": "f9", "action": {"action_type": "open_url"},
         "target": "https://example.com"}]}}}
    cfg = Config.from_dict(migrate(data))
    assert cfg.profiles[0].bindings[0].action.target == "https://example.com"
    assert migrate({"profiles": {"G": ["junk"]}})["profiles"][0]["name"] == "G"

def test_store_backup_not_polluted_by_corrupt_main(tmp_path):
    store = ConfigStore(tmp_path / "config.json")
    store.save(cfg_with(url_binding()))
    store.save(cfg_with(url_binding("f10")))
    good_backup = store._backup_path(1).read_text(encoding="utf-8")
    store.path.write_text("{corrupt", encoding="utf-8")
    store.save(cfg_with(url_binding("f11")))
    assert store._backup_path(1).read_text(encoding="utf-8") == good_backup
    with pytest.raises(ConfigError, match="folder"):
        store.export_to(tmp_path, cfg_with(url_binding()))

def test_macro_text_round_trip_and_errors():
    from keyware2.core.macro import (MacroTextError, format_macro_text,
                                     parse_macro_text)
    text = ("# comment\ntype hello@example.com\nkey tab\ncombo ctrl+c\n"
            "delay 250\nclick left\nmedia volume_up\nurl https://example.com\n"
            "app calc.exe")
    steps = parse_macro_text(text)
    assert [s.op for s in steps] == ["text", "key", "combo", "delay",
                                     "mouse", "media", "url", "app"]
    assert parse_macro_text(format_macro_text(steps)) == steps
    with pytest.raises(MacroTextError, match="Line 2"):
        parse_macro_text("key enter\nbanana split")
    with pytest.raises(MacroTextError, match="delay"):
        parse_macro_text("delay soon")
    with pytest.raises(MacroTextError):
        parse_macro_text("app run.bat")  # blocked type, via core validation
    with pytest.raises(MacroTextError):
        parse_macro_text("   \n# only comments")

def test_resolve_open_target():
    from keyware2.core.actions import resolve_open_target
    assert resolve_open_target("ms-settings:") == "ms-settings:"
    assert resolve_open_target(r"C:\Apps\thing.exe") == r"C:\Apps\thing.exe"
    assert resolve_open_target(
        "calc", which=lambda name: "/x/calc.exe" if name == "calc.exe" else None,
        app_paths=lambda name: "") == "/x/calc.exe"
    assert resolve_open_target(
        "code.exe", which=lambda name: None,
        app_paths=lambda name: r"C:\VS Code\Code.exe") == r"C:\VS Code\Code.exe"
    assert resolve_open_target(
        "mystery", which=lambda name: None,
        app_paths=lambda name: "") == "mystery"

def test_tray_and_instance_import_safe():
    from keyware2.platform.instance import SingleInstance
    from keyware2.platform.tray import tray_icon_image, update_tray
    assert SingleInstance().acquire() is True  # no-op off Windows
    image = tray_icon_image(on=False, size=32)
    assert image.size == (32, 32)
    update_tray(None, True)  # must not raise

# --- audit 24: B1 profile overlay ---
def _app_binding(key, target, **kw):
    return Binding(keys=(key,), action=Action(type="open_app", target=target),
                   **kw)

def test_b1_global_bindings_fire_in_auto_profile_apps():
    # Default config ships Browser/Code auto-profiles; bindings saved
    # into Global (the active profile) must still fire there.
    default = Config()
    global_profile = Profile(name="Global", bindings=(
        _app_binding("f7", "calc.exe", app="chrome.exe"),
        _app_binding("f9", "notepad.exe")))
    cfg = Config(profiles=(global_profile,) + default.profiles[1:])
    engine, fired = make_engine(cfg)
    engine.foreground_app = "chrome.exe"
    assert engine.handle(KeyEvent("f7", True, 0)) is True
    engine.handle(KeyEvent("f7", False, 10))
    assert engine.handle(KeyEvent("f9", True, 20)) is True
    engine.handle(KeyEvent("f9", False, 30))
    assert [b.action.target for b in fired] == ["calc.exe", "notepad.exe"]
    engine.foreground_app = "code.exe"  # Code auto-profile: same overlay
    assert engine.handle(KeyEvent("f9", True, 40)) is True
    engine.handle(KeyEvent("f9", False, 50))
    assert engine.handle(KeyEvent("f7", True, 60)) is False  # chrome-scoped

def test_b1_overlay_precedence_scoped_then_profile_then_global():
    cfg = Config(profiles=(
        Profile(name="Global", bindings=(
            _app_binding("f7", "global-scoped.exe", app="chrome.exe"),
            _app_binding("f8", "global.exe"),
            _app_binding("f9", "global-scoped.exe", app="chrome.exe"),
            _app_binding("f10", "global.exe"))),
        Profile(name="Browser", apps=("chrome.exe",), bindings=(
            _app_binding("f7", "browser.exe"),
            _app_binding("f8", "browser-scoped.exe", app="chrome.exe"),
            _app_binding("f9", "browser-scoped.exe", app="chrome.exe"),
            _app_binding("f10", "browser.exe")))))
    engine, fired = make_engine(cfg)
    engine.foreground_app = "chrome.exe"
    for i, key in enumerate(("f7", "f8", "f9", "f10")):
        engine.handle(KeyEvent(key, True, i * 20))
        engine.handle(KeyEvent(key, False, i * 20 + 10))
    assert [b.action.target for b in fired] == [
        "global-scoped.exe",    # scoped Global beats unscoped profile
        "browser-scoped.exe",   # scoped profile beats unscoped Global
        "browser-scoped.exe",   # scoped profile beats scoped Global
        "browser.exe"]          # profile beats Global

def test_b1_active_profile_overlays_global_auto_replaces_active():
    gaming = Profile(name="Gaming", bindings=(_app_binding("f10", "game.exe"),))
    cfg = Config(profiles=(
        Profile(name="Global", bindings=(_app_binding("f9", "global.exe"),)),
        gaming,
        Profile(name="Browser", apps=("chrome.exe",),
                bindings=(_app_binding("f11", "browser.exe"),))),
        active_profile_id=gaming.id)
    engine, fired = make_engine(cfg)
    engine.foreground_app = "notepad.exe"  # no auto match: Gaming + Global
    for i, key in enumerate(("f9", "f10", "f11")):
        engine.handle(KeyEvent(key, True, i * 20))
        engine.handle(KeyEvent(key, False, i * 20 + 10))
    assert [b.action.target for b in fired] == ["global.exe", "game.exe"]
    fired.clear()
    engine.foreground_app = "chrome.exe"  # auto Browser replaces Gaming
    for i, key in enumerate(("f9", "f10", "f11")):
        engine.handle(KeyEvent(key, True, 100 + i * 20))
        engine.handle(KeyEvent(key, False, 110 + i * 20))
    assert [b.action.target for b in fired] == ["global.exe", "browser.exe"]

def test_b1_cross_overlay_tap_double_tap_and_conflicts():
    cfg = Config(profiles=(
        Profile(name="Global", bindings=(url_binding(),)),
        Profile(name="Browser", apps=("chrome.exe",), bindings=(
            Binding(keys=("f9",), mode="double_tap",
                    action=Action(type="lock_screen")),))))
    engine, fired = make_engine(cfg)
    engine.foreground_app = "chrome.exe"
    engine.handle(KeyEvent("f9", True, 0)); engine.handle(KeyEvent("f9", False, 50))
    assert fired == []  # Global tap deferred for Browser double-tap
    engine.handle(KeyEvent("f9", True, 200))
    assert [b.action.type for b in fired] == ["lock_screen"]
    conflicts = find_conflicts(cfg)
    assert any("tap and double-tap" in c.message for c in conflicts)
    # Same trigger in Global + profile is precedence, not an error.
    override = Config(profiles=(
        Profile(name="Global", bindings=(url_binding(),)),
        Profile(name="Browser", apps=("chrome.exe",),
                bindings=(_app_binding("f9", "browser.exe"),))))
    assert not any(c.severity == "error" for c in find_conflicts(override))

# --- audit 24: B2 panic/pause superset ---
@pytest.mark.parametrize("extra", ["w", "mouse_left"])
def test_b2_panic_and_pause_with_extra_key_held(extra):
    engine, fired = make_engine(cfg_with(url_binding()))
    panics = []
    engine.on_panic = lambda: panics.append(True)
    engine.handle(KeyEvent(extra, True, 0))  # gaming: W / mouse held
    for i, k in enumerate(["ctrl", "alt", "shift", "esc"]):
        engine.handle(KeyEvent(k, True, 10 + i))
    assert engine.enabled is False and panics == [True]
    # Extra keys while the panic chord stays held neither re-fire
    # panic nor let the pause chord toggle Keyware back on.
    engine.handle(KeyEvent("f12", True, 100))
    engine.handle(KeyEvent("x", True, 110))
    assert engine.enabled is False and panics == [True]
    engine.handle(KeyEvent("esc", False, 120))  # release part of panic
    engine.handle(KeyEvent("esc", True, 130))   # complete it again
    assert engine.enabled is False and panics == [True, True]

@pytest.mark.parametrize("extra", ["w", "mouse_left"])
def test_b2_pause_superset_fires_once_per_press(extra):
    engine, fired = make_engine(cfg_with(url_binding()))
    engine.handle(KeyEvent(extra, True, 0))
    for i, k in enumerate(["ctrl", "alt", "f12"]):
        engine.handle(KeyEvent(k, True, 10 + i))
    assert engine.enabled is False
    engine.handle(KeyEvent("f12", True, 100))  # autorepeat: no re-toggle
    assert engine.enabled is False
    engine.handle(KeyEvent("f12", False, 110))
    engine.handle(KeyEvent("f12", True, 120))  # deliberate re-press: resume
    assert engine.enabled is True

# --- audit 24: B4 gesture reset in the enabled setter ---
def test_b4_ui_off_resets_pending_tap_hold_and_leader():
    tap = url_binding()
    double = Binding(keys=("f9",), mode="double_tap",
                     action=Action(type="lock_screen"))
    engine, fired = make_engine(cfg_with(tap, double))
    engine.handle(KeyEvent("f9", True, 0)); engine.handle(KeyEvent("f9", False, 50))
    engine.enabled = False  # UI switch path, not the hotkey
    engine.tick(1000)
    engine.enabled = True
    engine.tick(1100)
    assert fired == []  # stale deferred tap must not fire

    hold = Binding(keys=("f9",), mode="hold", hold_ms=400,
                   action=Action(type="lock_screen"))
    engine, fired = make_engine(cfg_with(hold))
    engine.handle(KeyEvent("f9", True, 0))
    engine.enabled = False
    engine.tick(1000)
    engine.enabled = True
    engine.tick(1100)
    assert fired == []  # stale hold must not fire

    leader = Binding(keys=("caps_lock",), mode="leader", leader_keys=("y",),
                     action=Action(type="lock_screen"))
    engine, fired = make_engine(cfg_with(leader))
    engine.handle(KeyEvent("caps_lock", True, 0))
    engine.handle(KeyEvent("caps_lock", False, 50))
    engine.enabled = False
    engine.enabled = True
    assert engine.handle(KeyEvent("y", True, 100)) is False
    assert fired == []  # stale leader sequence must not fire

# --- audit 24: B5 queued actions cancel/drain, macro interrupt ---
def test_b5_plain_action_queued_before_off_never_runs():
    engine, fired = make_engine(cfg_with(_app_binding("f9", "calc.exe")))
    engine.handle(KeyEvent("f9", True, 0))
    assert len(fired) == 1
    engine.enabled = False  # UI off while the action sits in the queue
    opened = []
    runner = ActionRunner(opener=opened.append)
    runner.run_binding(fired[0])
    assert opened == []
    engine.enabled = True  # resume does not resurrect it
    runner.run_binding(fired[0])
    assert opened == []

def test_b5_worker_drains_queue_and_drops_cancelled():
    import threading
    started, release = threading.Event(), threading.Event()
    ran = []
    def blocking(binding):
        ran.append(binding.keys)
        started.set()
        release.wait(timeout=5)
    worker = ActionWorker(blocking)
    worker.submit(url_binding("f9"))
    assert started.wait(timeout=5)
    worker.submit(url_binding("f10"))
    worker.submit(url_binding("f11"))
    assert worker.cancel_pending() == 2
    release.set()
    worker.join(timeout=5)
    assert ran == [("f9",)]  # queued f10/f11 drained, never ran
    # Anything that slips past a drain is dropped at dequeue.
    ran.clear()
    stale = url_binding("f12")
    stale._cancelled = lambda: True
    worker2 = ActionWorker(lambda b: ran.append(b.keys))
    worker2.submit(stale)
    worker2.join(timeout=5)
    assert ran == [] and worker2.errors == []
    # Engine turn-off notifies the drain hook (main wires the worker).
    drained = []
    engine, _ = make_engine(cfg_with(url_binding()))
    engine.on_disabled = lambda: drained.append(True)
    engine.enabled = False
    assert drained == [True]

def test_b5_macro_interrupts_on_cancel_during_delay_and_between_steps():
    from keyware2.core.models import MacroStep
    state = {"cancel": False}
    typed, slept = [], []
    def sleeper(seconds):
        slept.append(seconds)
        state["cancel"] = True  # panic lands during the delay
    runner = ActionRunner(type_text=typed.append, sleeper=sleeper)
    macro = Binding(keys=("f9",), action=Action(type="macro", steps=(
        MacroStep(op="delay", ms=10_000), MacroStep(op="text", text="late"))))
    macro._cancelled = lambda: state["cancel"]
    runner.run_binding(macro)  # quiet, no ActionError
    assert typed == [] and sum(slept) < 1  # interrupted, not 10 s

    state = {"cancel": False}
    sent, typed = [], []
    def send(keys):
        sent.append(keys)
        state["cancel"] = True  # panic lands after the first step
    runner = ActionRunner(send_keys=send, type_text=typed.append,
                          sleeper=lambda s: None)
    macro = Binding(keys=("f9",), action=Action(type="macro", steps=(
        MacroStep(op="key", key="enter"), MacroStep(op="text", text="late"))))
    macro._cancelled = lambda: state["cancel"]
    runner.run_binding(macro)
    assert sent == [("enter",)] and typed == []
    # Uncancelled macro still runs to completion.
    typed.clear()
    macro._cancelled = lambda: False
    runner.run_binding(macro)
    assert typed == ["late"]

# --- audit 24: B8 trigger shape validation ---
@pytest.mark.parametrize("binding", [
    Binding(keys=("ctrl",), action=Action(type="none")),
    Binding(keys=("win",), action=Action(type="none")),
    Binding(keys=("shift",), action=Action(type="none")),
    Binding(keys=("ctrl", "alt"), action=Action(type="none")),
    Binding(keys=("f9", "f10"), action=Action(type="none")),
    Binding(keys=("f9",), mode="chord", action=Action(type="none")),
    Binding(keys=("ctrl", "alt"), mode="chord", action=Action(type="none")),
    Binding(keys=("f9", "f10"), mode="double_tap", action=Action(type="none")),
    Binding(keys=("ctrl",), mode="hold", action=Action(type="none")),
    Binding(keys=("f9", "f10"), mode="hold", action=Action(type="none")),
    Binding(keys=("ctrl", "copilot"), mode="chord", action=Action(type="none")),
    Binding(keys=("ctrl", "alt", "delete"), mode="chord",
            action=Action(type="none")),
    Binding(keys=("caps_lock",), mode="leader", leader_keys=("mouse_left",),
            action=Action(type="none")),
    Binding(keys=("caps_lock",), mode="leader", leader_keys=("ctrl",),
            action=Action(type="none")),
    Binding(keys=("caps_lock",), mode="leader", leader_keys=("copilot",),
            action=Action(type="none")),
    Binding(keys=("f9",), app="x" * 5000, action=Action(type="none")),
])
def test_b8_shape_invalid_triggers_rejected(binding):
    assert binding.validate(), binding

@pytest.mark.parametrize("binding", [
    Binding(keys=("f9",), action=Action(type="none")),
    Binding(keys=("mouse_x1",), action=Action(type="none")),
    Binding(keys=("copilot",), action=Action(type="none")),
    Binding(keys=("ctrl", "shift", "k"), mode="chord",
            action=Action(type="none")),
    Binding(keys=("ctrl", "mouse_left"), mode="chord",
            action=Action(type="none")),
    Binding(keys=("f9",), mode="hold", action=Action(type="none")),
    Binding(keys=("ctrl", "f9"), mode="hold", action=Action(type="none")),
    Binding(keys=("f9",), mode="double_tap", action=Action(type="none")),
    Binding(keys=("caps_lock",), mode="leader", leader_keys=("y", "t"),
            action=Action(type="none")),
    Binding(keys=("caps_lock",), mode="leader", leader_keys=("space",),
            action=Action(type="none")),
])
def test_b8_shape_valid_triggers_accepted(binding):
    assert binding.validate() == [], binding

# --- audit 24: B9 caps, candidates cache, bucketed conflicts ---
def test_b9_profile_and_binding_caps():
    from keyware2.core.models import (MAX_BINDINGS_PER_PROFILE, MAX_PROFILES,
                                      MAX_TOTAL_BINDINGS)
    many_profiles = Config(profiles=tuple(
        Profile(name=f"P{i}") for i in range(MAX_PROFILES + 1)))
    assert any("Too many profiles" in e for e in many_profiles.validate())
    at_cap = Config(profiles=tuple(
        Profile(name=f"P{i}") for i in range(MAX_PROFILES)))
    assert at_cap.validate() == []
    def filler(count):
        return tuple(Binding(keys=(f"f{i % 24 + 1}",),
                             action=Action(type="none"))
                     for i in range(count))
    over = cfg_with(*filler(MAX_BINDINGS_PER_PROFILE + 1))
    assert any("bindings (limit" in e for e in over.validate())
    assert cfg_with(*filler(MAX_BINDINGS_PER_PROFILE)).validate() == []
    per_profile = MAX_BINDINGS_PER_PROFILE
    profiles_needed = MAX_TOTAL_BINDINGS // per_profile + 1
    over_total = Config(profiles=tuple(
        Profile(name=f"P{i}", bindings=filler(per_profile))
        for i in range(profiles_needed)))
    assert any("Too many bindings" in e for e in over_total.validate())
    too_many_apps = Config(profiles=(Profile(
        name="Global", apps=tuple(f"app{i}.exe" for i in range(51))),))
    assert any("auto-activates" in e for e in too_many_apps.validate())

def test_b9_candidates_cached_per_config_and_foreground():
    cfg = Config(profiles=(
        Profile(name="Global", bindings=(url_binding(),)),
        Profile(name="Browser", apps=("chrome.exe",),
                bindings=(_app_binding("f10", "browser.exe"),))))
    engine, fired = make_engine(cfg)
    first = engine._candidates()
    assert engine._candidates() is first  # no recompute per keystroke
    engine.foreground_app = "chrome.exe"
    chrome = engine._candidates()
    assert chrome is not first
    assert {b.keys for b in chrome} == {("f9",), ("f10",)}
    engine.set_config(cfg)  # edit invalidates, even same object
    assert engine._candidates() is not chrome
    engine.config.active_profile_id = cfg.profiles[1].id  # UI mutates in place
    assert engine._candidates() is not chrome

def test_b9_conflicts_bucketed_and_deduped():
    import time
    bindings = [url_binding("k") for _ in range(300)] + [
        Binding(keys=("ctrl", "k"), mode="chord",
                action=Action(type="lock_screen")) for _ in range(300)]
    conflicts = find_conflicts(cfg_with(*bindings))
    subset = [c for c in conflicts if "is part of" in c.message]
    assert len(subset) == 1  # one warning, not 90,000 pairs
    big = cfg_with(*[Binding(keys=(f"f{i % 24 + 1}",),
                             action=Action(type="none"))
                     for i in range(2000)])
    start = time.monotonic()
    find_conflicts(big)
    assert time.monotonic() - start < 2.0  # was 6.35 s pairwise (audit)

# --- audit B3: real v1 migration -------------------------------------------
def test_b3_real_v1_config_migration():
    # Fixture produced by v1's own Config.to_dict() (src/engine/models.py):
    # version:1, settings at top level, process_names, label, action
    # url/app/path/media/count fields, top-level leader_key.
    import sys as _sys
    src_path = Path(__file__).resolve().parents[2] / "src"
    if not (src_path / "engine" / "models.py").exists():
        pytest.skip("v1 reference source not in this checkout (zip)")
    src = str(src_path)
    _sys.path.insert(0, src)
    try:
        from engine.models import (Action as V1Action, Binding as V1Binding,
                                   Config as V1Config, Profile as V1Profile)
    finally:
        _sys.path.remove(src)
    v1 = V1Config(
        enabled=False, theme="light", start_with_windows=False,
        leader_key="caps_lock", pause_hotkey=["ctrl", "alt", "f9"],
        profiles=[
            V1Profile(id="global", name="Global", process_names=[],
                      enabled=True, bindings=[
                V1Binding(id="b1", enabled=True, mode="tap", keys=["f9"],
                          label="YT", action=V1Action(
                              type="open_url", url="https://youtube.com")),
                V1Binding(id="b2", enabled=True, mode="leader", keys=["y"],
                          label="leader calc", action=V1Action(
                              type="open_app", app="calc.exe")),
                V1Binding(id="b3", enabled=True, mode="tap_dance",
                          keys=["f8"], taps=3, label="triple",
                          action=V1Action(type="media", media="volume_up",
                                          count=5)),
                V1Binding(id="b4", enabled=True, mode="tap", keys=["f7"],
                          label="cmd", action=V1Action(
                              type="run_command", command="calc")),
                V1Binding(id="b5", enabled=True, mode="tap", keys=["f6"],
                          label="play", action=V1Action(
                              type="play", service="youtube",
                              text="lofi beats")),
                V1Binding(id="b6", enabled=True, mode="hold",
                          keys=["caps_lock"], hold_ms=200, label="taphold",
                          hold_press=True,
                          action=V1Action(type="key_combo", keys=["ctrl"]),
                          tap_action=V1Action(type="key_combo",
                                              keys=["esc"])),
            ]),
            V1Profile(id="browser", name="Browser",
                      process_names=["chrome.exe"], enabled=False,
                      bindings=[
                V1Binding(id="b7", enabled=True, mode="tap", keys=["f9"],
                          label="notes", action=V1Action(
                              type="open_path",
                              path=r"C:\Users\Omar\notes.txt")),
            ]),
        ])
    cfg = Config.from_dict(migrate(v1.to_dict()))
    assert cfg.validate() == []
    # A disabled v1 install must not come back enabled.
    assert cfg.settings.enabled is False
    assert cfg.settings.theme == "light"
    assert cfg.settings.start_with_windows is False
    assert cfg.settings.pause_hotkey == ("ctrl", "alt", "f9")
    assert cfg.active_profile_id == "global"
    global_p, browser_p = cfg.profiles
    assert browser_p.apps == ("chrome.exe",)
    by_id = {b.id: b for b in global_p.bindings}
    assert by_id["b1"].name == "YT"
    assert by_id["b1"].action.target == "https://youtube.com"
    assert by_id["b2"].mode == "leader"
    assert by_id["b2"].keys == ("caps_lock",)
    assert by_id["b2"].leader_keys == ("y",)
    assert by_id["b2"].action.target == "calc.exe"
    # Triple-tap + media count: count ported as macro steps, binding
    # parked disabled with the reason in its name.
    assert by_id["b3"].enabled is False
    assert "3-tap not ported" in by_id["b3"].name
    assert [s.target for s in by_id["b3"].action.steps] == ["volume_up"] * 5
    assert by_id["b4"].enabled is False
    assert "run-command not ported" in by_id["b4"].name
    assert by_id["b4"].action.type == "none"
    assert "search_query=lofi+beats" in by_id["b5"].action.target
    assert by_id["b6"].enabled is False
    assert "hold-to-keep-key-pressed not ported" in by_id["b6"].name
    assert by_id["b6"].tap_action.keys == ("esc",)
    # Disabled v1 profile: its bindings stay off.
    assert browser_p.bindings[0].enabled is False
    assert browser_p.bindings[0].action.type == "open_path"

def test_b3_v1_default_config_and_schema_strings():
    import sys as _sys
    src_path = Path(__file__).resolve().parents[2] / "src"
    if not (src_path / "engine" / "models.py").exists():
        pytest.skip("v1 reference source not in this checkout (zip)")
    src = str(src_path)
    _sys.path.insert(0, src)
    try:
        from engine.models import default_config as v1_default
    finally:
        _sys.path.remove(src)
    cfg = Config.from_dict(migrate(v1_default().to_dict()))
    assert cfg.validate() == []
    assert cfg.settings.enabled is False
    assert cfg.active_profile_id == "global"
    leader = [b for _, b in cfg.all_bindings() if "leader key" in b.name]
    assert leader and leader[0].enabled is False  # v1 default has no leader
    with pytest.raises(ConfigError, match="newer version"):
        migrate({"schema_version": "3", "profiles": []})
    with pytest.raises(ConfigError, match="not a version"):
        migrate({"schema_version": "banana", "profiles": []})
    kept = migrate({"schema_version": "2", "active_profile_id": "keep",
                    "settings": {}, "profiles": [
                        {"id": "keep", "name": "G", "bindings": []}]})
    assert kept["profiles"][0]["id"] == "keep"  # string "2" keeps ids

# --- audit B7 + parser tier 1/2 --------------------------------------------
def test_b7_newline_bullet_numbered_batches():
    for sentence in ("F9 opens YouTube\nF10 locks my PC",
                     "- F9 opens YouTube\n- F10 locks my PC",
                     "• F9 opens YouTube\n• F10 locks my PC",
                     "1. F9 opens YouTube\n2. F10 locks my PC",
                     "F9 opens YouTube! F10 locks my PC",
                     "F9 opens YouTube, then F10 locks my PC"):
        a, b = parse_sentence(sentence)
        assert a.action.type == "open_url", sentence
        assert b.action.type == "lock_screen", sentence

def test_b7_scope_and_typed_text():
    for sentence, app in (
            ("F9 opens YouTube in Cursor", "cursor.exe"),
            ("F9 opens YouTube in Google Chrome", "chrome.exe"),
            ("F9 opens YouTube in Windows Terminal", "windowsterminal.exe"),
            ("F9 opens YouTube in notepad.exe", "notepad.exe"),
            ("F9 opens YouTube in obsidian", "obsidian.exe")):
        [b] = parse_sentence(sentence)
        assert b.app == app and b.action.type == "open_url", sentence
    [b] = parse_sentence("F9 types meeting in zoom")
    assert b.app == "" and b.action.text == "meeting in zoom"
    [b] = parse_sentence('F9 types "hello" in Chrome')
    assert b.app == "chrome.exe" and b.action.text == "hello"
    with pytest.raises(ParseError, match="app scope"):
        parse_sentence("F9 opens frobnicate in obsidian")

def test_b7_negation_counts_and_held():
    for sentence in ("F9 do not lock my PC", "F9 never mute",
                     "F9 should not lock my PC", "don't make F9 lock my PC"):
        with pytest.raises(ParseError, match="negation"):
            parse_sentence(sentence)
    [b] = parse_sentence("F9 types do not lock")  # typed text is literal
    assert b.action.text == "do not lock"
    for sentence in ("F9 volume up 5 times", "F9 volume up x5",
                     "F9 volume up five times"):
        [b] = parse_sentence(sentence)
        assert [s.target for s in b.action.steps] == ["volume_up"] * 5
    [b] = parse_sentence("F9 volume up up up")
    assert len(b.action.steps) == 3
    with pytest.raises(ParseError, match="over the limit"):
        parse_sentence("F9 volume up 99 times")
    [b] = parse_sentence("F9 held locks my PC")
    assert b.mode == "hold" and b.action.type == "lock_screen"
    [b] = parse_sentence("F9 opens file explorer")
    assert b.action.target == "explorer.exe"
    [b] = parse_sentence("F9 opens Obsidian")
    assert "check app name" in b.name  # unknown target warns, not silent

def test_parser_tier1_shared_multi_sequence_partial():
    from keyware2.core.parser import parse_sentence_partial
    a, b = parse_sentence("F9 and F10 open YouTube")
    assert (a.keys, b.keys) == (("f9",), ("f10",))
    a, b, c = parse_sentence("F9 and F10 and F11 lock my PC")
    assert [x.keys for x in (a, b, c)] == [("f9",), ("f10",), ("f11",)]
    [b] = parse_sentence("F9 opens YouTube and locks my PC")
    assert b.action.type == "macro"
    assert [s.op for s in b.action.steps] == ["url", "combo"]
    [b] = parse_sentence("F9 opens YouTube, Gmail and GitHub")
    assert [s.target for s in b.action.steps] == [
        "https://www.youtube.com", "https://mail.google.com",
        "https://github.com"]
    [b] = parse_sentence("F9 types hello and press enter")
    assert [s.op for s in b.action.steps] == ["text", "key"]
    assert b.action.steps[0].text == "hello"
    [b] = parse_sentence("F9 press ctrl+c then ctrl+v")
    assert [s.keys for s in b.action.steps] == [("ctrl", "c"), ("ctrl", "v")]
    [b] = parse_sentence("F9 opens notepad and types hello")
    assert [s.op for s in b.action.steps] == ["app", "delay", "text"]
    assert "wait guessed" in b.name
    # Partial results: the good clauses survive the bad one.
    bindings, errors = parse_sentence_partial(
        "F9 opens YouTube; banana banana; F10 locks my PC")
    assert [x.keys for x in bindings] == [("f9",), ("f10",)]
    assert len(errors) == 1
    bindings, errors = parse_sentence_partial(
        "; ".join(f"F{i} opens YouTube" for i in range(1, 12)))
    assert len(bindings) == 8 and errors  # batch cap, said out loud

def test_parser_tier2_remap_shortcuts_search_aliases():
    [b] = parse_sentence("Caps Lock becomes Escape")
    assert b.keys == ("caps_lock",) and b.action.keys == ("esc",)
    [b] = parse_sentence("remap caps lock to esc")
    assert b.action.keys == ("esc",)
    [b] = parse_sentence("F9 acts as ctrl+c")
    assert b.action.keys == ("ctrl", "c")
    a, b = parse_sentence("swap caps lock and esc")
    assert a.action.keys == ("esc",) and b.action.keys == ("caps_lock",)
    for sentence, keys in (("F9 copies", ("ctrl", "c")),
                           ("F9 pastes", ("ctrl", "v")),
                           ("F9 undoes", ("ctrl", "z")),
                           ("F9 closes the tab", ("ctrl", "w")),
                           ("F9 new tab", ("ctrl", "t")),
                           ("F9 select all", ("ctrl", "a")),
                           ("F9 go back", ("alt", "left")),
                           ("F9 task manager", ("ctrl", "shift", "esc")),
                           ("F9 show desktop", ("win", "d"))):
        [b] = parse_sentence(sentence)
        assert b.action.keys == keys, sentence
    [b] = parse_sentence("F9 searches YouTube for minecraft")
    assert b.action.target == \
        "https://www.youtube.com/results?search_query=minecraft"
    [b] = parse_sentence("F9 googles weather in dubai")
    assert b.action.target == "https://www.google.com/search?q=weather+in+dubai"
    [b] = parse_sentence("F9 play lofi beats on Spotify")
    assert "open.spotify.com/search/lofi+beats" in b.action.target
    assert "search page" in b.name
    for sentence, keys in (("caps opens YouTube", ("caps_lock",)),
                           ("escape key opens YouTube", ("esc",)),
                           ("spacebar opens YouTube", ("space",)),
                           ("function 9 opens YouTube", ("f9",)),
                           ("middle click opens YouTube", ("mouse_middle",)),
                           ("ctrl+plus zooms in", ("ctrl", "equals")),
                           ("ctrl+- zooms out", ("ctrl", "minus"))):
        [b] = parse_sentence(sentence)
        assert b.keys == keys, sentence
    for sentence, target in (
            ("F9 opens classroom", "https://classroom.google.com"),
            ("F9 opens wikipedia", "https://www.wikipedia.org"),
            ("F9 opens chat gpt", "https://chat.openai.com"),
            ("F9 opens visual studio code", "code.exe"),
            ("F9 opens microsoft word", "winword.exe"),
            ("F9 opens downloads", "shell:Downloads"),
            ("F9 opens documents", "shell:Personal")):
        [b] = parse_sentence(sentence)
        assert b.action.target == target, sentence
    [b] = parse_sentence(r"F9 opens C:\Users\Omar\notes.txt")
    assert b.action.type == "open_path"
    for sentence in ("F9: open YouTube", "F9 -> opens YouTube",
                     "when I press F9, open YouTube",
                     "I want F9 to open YouTube"):
        [b] = parse_sentence(sentence)
        assert b.keys == ("f9",) and b.action.type == "open_url", sentence
    with pytest.raises(ParseError, match="Triple-tap isn't"):
        parse_sentence("triple tap F9 opens YouTube")
    with pytest.raises(ParseError, match="Auto-click isn't"):
        parse_sentence("F9 auto clicks")

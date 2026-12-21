"""Advanced scripting (v1 port): bounded language, worker execution,
pause/panic cancel, compile-on-save/load, settings default off."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import pytest
from keyware2.core.actions import ActionError, ActionRunner
from keyware2.core.engine import KeyEvent, TriggerEngine
from keyware2.core.models import Action, Binding, Config, Profile, Settings
from keyware2.core.script import (SCRIPT_MAX_STEPS, ScriptCancelled,
                                  ScriptContext, ScriptError, compile_script,
                                  execute_script, validate_script)
from keyware2.core.store import ConfigError, ConfigStore

def harness(sleeper=None):
    sent, typed, clicked, opened, slept = [], [], [], [], []
    runner = ActionRunner(
        send_keys=lambda keys: sent.append(tuple(keys)),
        type_text=typed.append, click=clicked.append,
        opener=opened.append,
        sleeper=sleeper or (lambda s: slept.append(s)))
    return runner, sent, typed, clicked, opened, slept

def scripted(script, action=None, **kw):
    return Binding(keys=("f9",), script=script,
                   action=action or Action(type="open_app", target="calc.exe"),
                   **kw)

# -- compile: the language -------------------------------------------------
def test_all_ops_compile_and_branch():
    source = """
    # comment
    if app is chrome.exe
      type "hi # not a comment"
    else
      do
    end
    if profile is Gaming
      media volume_up x3
    end
    if not mod ctrl
      click left
    end
    repeat 2
      key a
      combo ctrl+c
      wait 40
    end
    url https://example.com/x
    app notepad.exe
    path C:\\Notes
    lock
    screenshot
    stop
    """
    assert compile_script(source)
    binding = scripted(source)
    effects = type("E", (), {})()
    events = []
    effects.type_text = lambda t: events.append(("type", t))
    effects.send_keys = lambda k: events.append(("keys", tuple(k)))
    effects.click = lambda b: events.append(("click", b))
    effects.open_action = lambda a: events.append(("action", a.type, a.target))
    effects.sleep = lambda s: events.append(("sleep", s))
    execute_script(source, effects=effects, action=binding.action,
                   ctx=ScriptContext(app="chrome.exe", profile="Gaming"),
                   variables={})
    assert ("type", "hi # not a comment") in events
    assert ("click", "left") in events
    assert events.count(("action", "media", "volume_up")) == 3
    assert ("action", "lock_screen", "") in events
    assert ("action", "screenshot", "") in events
    assert ("action", "open_app", "calc.exe") not in events  # do not taken

def test_app_alias_and_profile_and_mod_conditions():
    runner, sent, typed, *_ = harness()
    for app, expect in (("CalculatorApp.exe", "yes"), ("calc.exe", "yes"),
                        ("notepad.exe", "no"),
                        ("ApplicationFrameHost.exe", "no")):
        typed.clear()
        b = scripted('if app is calc.exe\n type "yes"\nelse\n type "no"\nend')
        b._script_context = ScriptContext(app=app)
        runner.run_binding(b)
        assert typed == [expect], app

@pytest.mark.parametrize("source", [
    "import os", "eval('1')", "run notepad", "command dir", "shell",
    "while true\n do\nend", "for x\n do\nend",
    "app cmd.exe", "app cmd", "app powershell.exe", "app pwsh",
    "app wt.exe", "app terminal", 'app "Windows Terminal"', "app wsl",
    "app ubuntu", "app python.exe", "app C:\\Windows\\System32\\cmd.exe",
    "app cmd.exe.", "app run.bat", "app tool.ps1", "app shortcut.lnk",
    "app ms-settings:", "path C:\\tools\\wipe.bat", "path C:\\x\\evil.exe",
    "path C:\\x\\a.lnk", "url javascript:alert(1)", "url file:///etc/passwd",
    "url https://exa mple.com", "repeat 9\n do\nend", "wait 501",
    "wait -1", "if app is chrome.exe\n do", "else\n do\nend",
    "end", "type hello", 'type "' + "x" * 501 + '"', "key mouse_left",
    "key copilot", "key banana", "combo ctrl banana", "click x3",
    "media banana", "media volume_up x11", "set do = 1", "toggle if",
    "set n = n * 2", "if setup is 2\n do\nend", "do now", "stop please",
    "x" * 2001, "\n".join(["key a"] * 81),
    "repeat 2\n" * 5 + "key a\n" + "end\n" * 5,  # nest 5 > 4
    "if mod ctrl\n" * 5 + "key a\n" + "end\n" * 5,
])
def test_unsafe_or_unbounded_scripts_rejected(source):
    with pytest.raises(ScriptError):
        compile_script(source)
    assert validate_script(source)  # same verdict via validate path

def test_nest_four_and_repeat_eight_are_legal():
    compile_script("repeat 8\n" * 4 + "key a\n" + "end\n" * 4)
    compile_script("wait 500")
    assert validate_script("") == [] and validate_script("  \n# only") != []

# -- runtime bounds ---------------------------------------------------------
def test_step_wait_and_var_budgets():
    runner, *_ = harness()
    with pytest.raises(ActionError, match=str(SCRIPT_MAX_STEPS)):
        runner.run_binding(scripted(
            "repeat 8\nrepeat 8\nrepeat 8\nset n = n + 1\nend\nend\nend"))
    assert runner._script_vars.get("n", 0) < 8 ** 3
    with pytest.raises(ActionError, match="2000"):
        runner.run_binding(scripted("repeat 8\n wait 500\nend"))
    many = "\n".join(f"set v{i} = {i}" for i in range(17))
    with pytest.raises(ActionError, match="16 variables"):
        runner.run_binding(scripted(many))

def test_repeat_set_toggle_and_vars_persist_across_bindings():
    runner, sent, typed, clicked, opened, slept = harness()
    runner.run_binding(scripted(
        "set n = n + 1\nif n == 2\n do\nelse\n stop\nend"))
    assert opened == []
    runner.run_binding(scripted(
        "set n = n + 1\nif n == 2\n do\nelse\n stop\nend"))
    assert opened == ["calc.exe"]  # second press only
    runner.run_binding(scripted(
        "toggle flag\nif flag\n type \"on\"\nelse\n type \"off\"\nend"))
    runner.run_binding(scripted(
        "toggle flag\nif flag\n type \"on\"\nelse\n type \"off\"\nend"))
    assert typed == ["on", "off"]
    runner.run_binding(scripted("repeat 3\n key a\nend"))
    assert sent.count(("a",)) == 3

def test_do_is_the_only_way_to_the_action():
    runner, sent, typed, clicked, opened, slept = harness()
    runner.run_binding(scripted('type "hi"'))
    assert opened == [] and typed == ["hi"]
    runner.run_binding(scripted("do\ndo"))
    assert opened == ["calc.exe", "calc.exe"]
    runner.run_binding(scripted("stop\ndo"))
    assert opened == ["calc.exe", "calc.exe"]

def test_media_click_screenshot_key_combo_effects():
    runner, sent, typed, clicked, opened, slept = harness()
    runner.run_binding(scripted(
        "media mute 2\nclick right\nscreenshot\nkey enter\ncombo ctrl shift esc"))
    assert sent == [("volume_mute",), ("volume_mute",),
                    ("win", "shift", "s"), ("enter",),
                    ("ctrl", "shift", "esc")]
    assert clicked == ["right"]

# -- cancel -----------------------------------------------------------------
def test_cancel_during_wait_and_between_steps():
    state = {"cancel": False}
    def sleeper(_s):
        state["cancel"] = True  # pause lands mid-wait
    runner, sent, typed, *_ = harness(sleeper=sleeper)
    b = scripted('wait 500\ntype "late"')
    b._script_cancelled = lambda: state["cancel"]
    runner.run_binding(b)  # quiet, no ActionError
    assert typed == []

def _engine_with_script(script="do"):
    cfg = Config(profiles=(
        Profile(name="Global"),
        Profile(name="Gaming", apps=("chrome.exe",),
                bindings=(Binding(keys=("ctrl", "f9"), script=script,
                                  action=Action(type="open_app",
                                                target="calc.exe")),))))
    fired = []
    engine = TriggerEngine(cfg, fired.append)
    engine.foreground_app = "chrome.exe"
    return engine, fired

def _press(engine, *keys, at=0):
    for i, key in enumerate(keys):
        engine.handle(KeyEvent(key, True, at + i))

def test_hook_only_snapshots_worker_runs_with_context():
    engine, fired = _engine_with_script(
        'if app is chrome.exe\n if profile is Gaming\n  if mod ctrl\n'
        '   type "yes"\n  end\n end\nend')
    _press(engine, "ctrl", "f9")
    assert len(fired) == 1
    engine.foreground_app = "notepad.exe"  # focus moves after the fire
    runner, sent, typed, *_ = harness()
    assert typed == []  # nothing ran on the hook
    runner.run_binding(fired[0])  # worker runs it, snapshot context wins
    assert typed == ["yes"]

@pytest.mark.parametrize("off", ["pause", "panic", "ui"])
def test_pause_panic_and_ui_off_cancel_fired_script(off):
    engine, fired = _engine_with_script('type "hi"\ndo')
    _press(engine, "ctrl", "f9")
    assert len(fired) == 1
    for key in ("f9", "ctrl"):  # release the trigger before pausing
        engine.handle(KeyEvent(key, False, 50))
    if off == "pause":
        _press(engine, "ctrl", "alt", "f12", at=100)
    elif off == "panic":
        _press(engine, "ctrl", "alt", "shift", "esc", at=100)
    else:
        engine.enabled = False  # UI power switch path
    assert engine.enabled is False
    runner, sent, typed, clicked, opened, slept = harness()
    runner.run_binding(fired[0])
    assert typed == [] and opened == []
    engine.enabled = True  # resume does not resurrect the stale script
    runner.run_binding(fired[0])
    assert typed == [] and opened == []

def test_cancel_inside_do_macro_delay():
    state = {"cancel": False}
    runner, sent, typed, *_ = harness(
        sleeper=lambda s: state.update(cancel=True))
    macro = Action(type="macro", steps=())
    from keyware2.core.models import MacroStep
    macro = Action(type="macro", steps=(
        MacroStep(op="delay", ms=5000), MacroStep(op="text", text="late")))
    b = scripted("do", action=macro)
    b._script_cancelled = lambda: state["cancel"]
    runner.run_binding(b)
    assert typed == []

def test_execute_script_raises_cancelled():
    effects = type("E", (), {})()
    effects.type_text = lambda t: None
    effects.send_keys = lambda k: None
    effects.click = lambda b: None
    effects.open_action = lambda a: None
    effects.sleep = lambda s: None
    with pytest.raises(ScriptCancelled):
        execute_script("key a", effects=effects, action=Action(type="none"),
                       ctx=ScriptContext(), variables={},
                       cancelled=lambda: True)

# -- models / store ---------------------------------------------------------
def test_settings_default_off_and_round_trip():
    assert Settings().advanced_scripting is False
    cfg = Config(profiles=(Profile(name="Global", bindings=(
        scripted("do\r\n"),)),),
        settings=Settings(advanced_scripting=True))
    again = Config.from_dict(json.loads(json.dumps(cfg.to_dict())))
    assert again.settings.advanced_scripting is True
    assert again.profiles[0].bindings[0].script == "do"
    assert cfg.validate() == []
    # hand-edited junk coerces safely, never crashes
    assert Settings.from_dict({"advanced_scripting": "false"}
                              ).advanced_scripting is False
    assert Settings.from_dict({"advanced_scripting": "yes"}
                              ).advanced_scripting is True

def test_invalid_script_fails_validate_save_and_import(tmp_path):
    bad = Config(profiles=(Profile(name="Global", bindings=(
        scripted("app cmd.exe"),)),))
    assert any("shell" in e for e in bad.validate())
    store = ConfigStore(tmp_path / "config.json")
    with pytest.raises(ConfigError):
        store.save(bad)
    assert not store.path.exists()
    store.save(Config(profiles=(Profile(name="Global", bindings=(
        scripted("do"),)),)))
    exported = tmp_path / "export.json"
    store.export_to(exported, store.load())
    data = json.loads(exported.read_text(encoding="utf-8"))
    data["profiles"][0]["bindings"][0]["script"] = "run calc"
    exported.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ConfigError):
        store.import_from(exported)

def test_load_prefers_valid_backup_over_invalid_script(tmp_path):
    store = ConfigStore(tmp_path / "config.json")
    store.save(Config(profiles=(Profile(name="Global", bindings=(
        scripted("do"),)),)))
    store.save(Config(profiles=(Profile(name="Global", bindings=(
        scripted("key a"),)),)))  # bak1 now holds the "do" config
    data = json.loads(store.path.read_text(encoding="utf-8"))
    data["profiles"][0]["bindings"][0]["script"] = "app powershell.exe"
    store.path.write_text(json.dumps(data), encoding="utf-8")
    loaded = store.load()  # compile-validates on load, falls back
    assert loaded.profiles[0].bindings[0].script == "do"

def test_existing_script_runs_while_setting_off():
    cfg = Config(profiles=(Profile(name="Global", bindings=(
        scripted("do"),)),))  # advanced_scripting defaults False
    assert cfg.settings.advanced_scripting is False
    assert cfg.validate() == []
    runner, sent, typed, clicked, opened, slept = harness()
    runner.run_binding(cfg.profiles[0].bindings[0])
    assert opened == ["calc.exe"]

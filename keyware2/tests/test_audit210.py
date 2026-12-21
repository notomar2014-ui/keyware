"""Audit 2.10 regressions."""
import json

import pytest

from keyware2.core.engine import ActionWorker, KeyEvent, TriggerEngine
from keyware2.core.models import Action, Binding, Config, Profile
from keyware2.core.parser import ParseError, parse_sentence
from keyware2.core.script import validate_script
from keyware2.core.store import ConfigError, ConfigStore, migrate
from keyware2.core.updates import read_latest_body


def test_save_refuses_oversize_and_surrogates(tmp_path):
    bindings = tuple(
        Binding(keys=(f"f{i % 24 + 1}",),
                action=Action(type="type_text", text="x" * 5000))
        for i in range(400))
    cfg = Config(profiles=tuple(
        Profile(name=f"P{n}", bindings=bindings) for n in range(3)))
    store = ConfigStore(tmp_path / "config.json")
    with pytest.raises(ConfigError):
        store.save(cfg)
    assert not (tmp_path / "config.json").exists()
    bad = Config(profiles=(Profile(name="Global", bindings=(
        Binding(keys=("f9",), name="\ud800",
                action=Action(type="lock_screen")),)),))
    with pytest.raises(ConfigError):
        store.save(bad)


def test_digit_crashes_are_refused_not_raised():
    assert Action(type="open_url",
                  target="https://example.com:" + "9" * 5000).validate()
    assert read_latest_body(
        b'{"tag_name":"v' + b"9" * 5000 + b'.0.0"}') is None
    with pytest.raises(ParseError):
        parse_sentence("F9 waits " + "9" * 400 + " seconds")
    with pytest.raises(ParseError):
        parse_sentence("F9 opens YouTube " + "and " * 2000)


def test_target_blocklist_ads_unc_protocols():
    for target in (r"C:\x.msix", r"C:\x.html", r"C:\notes.txt:evil.bat",
                   r"\\evil.example\share",
                   "ms-excel:ofe|u|https://evil.example/x.xlsx"):
        assert Action(type="open_path", target=target).validate(), target
    assert not Action(type="open_app", target="ms-settings:").validate()
    assert validate_script(r"path \\evil.example\share")
    assert validate_script("app cmd.exe/")


def test_leader_clears_on_foreground_switch():
    cfg = Config(profiles=(Profile(name="Global", bindings=(
        Binding(keys=("caps_lock",), mode="leader", leader_keys=("y",),
                app="chrome.exe",
                action=Action(type="lock_screen")),)),))
    fired = []
    engine = TriggerEngine(cfg, fired.append)
    engine.foreground_app = "chrome.exe"
    engine.handle(KeyEvent("caps_lock", True, 0))
    engine.handle(KeyEvent("caps_lock", False, 50))
    engine.foreground_app = "code.exe"
    assert engine.handle(KeyEvent("y", True, 100)) is False
    assert fired == []


def test_worker_queue_never_unbounded():
    worker = ActionWorker(lambda b: None, max_queue=0)
    assert worker._q.maxsize == 1


def test_migration_duplicate_truncated_names():
    data = {"version": 1, "profiles": [
        {"name": "A" * 40 + "1", "bindings": []},
        {"name": "A" * 40 + "2", "bindings": []}]}
    cfg = Config.from_dict(migrate(data))
    assert not [e for e in cfg.validate() if "Duplicate" in e]


def test_script_effect_budgets_and_else_if_tab():
    assert not validate_script(
        'if app is chrome.exe\n type "hi"\nelse if\tapp is code.exe\n'
        ' type "yo"\nend')
    from keyware2.core.script import execute_script, ScriptContext, ScriptLimit

    class Effects:
        def __init__(self): self.typed = 0; self.opened = 0
        def type_text(self, t): self.typed += len(t)
        def send_keys(self, k): pass
        def click(self, b): pass
        def open_action(self, a): self.opened += 1
        def sleep_ms(self, ms): pass

    fx = Effects()
    with pytest.raises(ScriptLimit):
        execute_script('repeat 8\n repeat 8\n  type "' + "x" * 500 +
                       '"\n end\nend', effects=fx,
                       action=Action(type="none"),
                       ctx=ScriptContext(), variables={})
    assert fx.typed <= 2000

"""Keyware 2 entry point.

  python main.py              open the app (hook starts on Windows)
  python main.py --self-test  headless engine/config checks, exit 0/1
  python main.py --background tray-style start (window hidden where supported)
"""
from __future__ import annotations
import argparse, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))

from keyware2 import __version__
from keyware2.core.actions import ActionRunner
from keyware2.core.engine import ActionWorker, KeyEvent, TriggerEngine
from keyware2.core.macro import format_macro_text, parse_macro_text
from keyware2.core.models import Action, Binding, Config, Profile
from keyware2.core.parser import parse_sentence
from keyware2.core.store import ConfigStore

def self_test() -> int:
    # Explicit checks, not assert: `python -O main.py --self-test`
    # strips asserts and would report success without testing.
    def check(condition, message):
        if not condition:
            raise AssertionError(message)
    checks = []
    cfg = Config(profiles=(Profile(name="Global", bindings=(
        Binding(keys=("f9",), action=Action(type="open_url", target="https://example.com")),)),))
    fired = []
    engine = TriggerEngine(cfg, fired.append)
    check(engine.handle(KeyEvent("f9", True, 0)) is True, 'engine.handle(KeyEvent("f9", True, 0)) is True')
    check(engine.handle(KeyEvent("x", True, 10)) is False, 'engine.handle(KeyEvent("x", True, 10)) is False')
    checks.append("tap fires, unbound key passes through")
    # Leader held past its timeout still completes (timeout runs from
    # release, and the hook ticks the whole time); a tap fires while
    # an ordinary key / mouse button is held.
    leader_cfg = Config(profiles=(Profile(name="Global", bindings=(
        Binding(keys=("caps_lock",), mode="leader", leader_keys=("y",),
                action=Action(type="lock_screen")),
        Binding(keys=("f9",), action=Action(type="lock_screen")))),))
    fired2 = []
    engine2 = TriggerEngine(leader_cfg, fired2.append)
    engine2.handle(KeyEvent("caps_lock", True, 0))
    for t in range(100, 2100, 100):
        engine2.tick(t)
    engine2.handle(KeyEvent("caps_lock", False, 2100))
    check(engine2.handle(KeyEvent("y", True, 2200)) is True, 'engine2.handle(KeyEvent("y", True, 2200)) is True')
    engine2.handle(KeyEvent("mouse_left", True, 2300))
    check(engine2.handle(KeyEvent("f9", True, 2400)) is True, 'engine2.handle(KeyEvent("f9", True, 2400)) is True')
    check(len(fired2) == 2, 'len(fired2) == 2')
    checks.append("leader hold + tap with mouse held")
    wheel_cfg = Config(profiles=(Profile(name="Global", bindings=(
        Binding(keys=("mouse_wheel_up",), action=Action(type="lock_screen")),)),))
    fired3 = []
    engine3 = TriggerEngine(wheel_cfg, fired3.append)
    check(engine3.handle(KeyEvent("mouse_wheel_up", True, 0)) is True, 'engine3.handle(KeyEvent("mouse_wheel_up", True, 0)) is True')
    check(engine3.held_keys() == () and len(fired3) == 1, 'engine3.held_keys() == () and len(fired3) == 1')
    checks.append("mouse wheel notch fires, never held")
    proposals = parse_sentence("F9 opens YouTube and F10 locks my PC")
    check(len(proposals) == 2, 'len(proposals) == 2')
    leader = parse_sentence("Caps Lock then Y opens YouTube")[0]
    check(leader.mode == "leader" and leader.leader_keys == ("y",), 'leader.mode == "leader" and leader.leader_keys == ("y",)')
    checks.append("plain-English parser (incl. leader sequences)")
    steps = parse_macro_text("type hi\nkey enter\ndelay 100")
    check(format_macro_text(steps).splitlines()[1] == "key enter", 'format_macro_text(steps).splitlines()[1] == "key enter"')
    checks.append("macro steps text round-trip")
    with tempfile.TemporaryDirectory() as tmp:
        store = ConfigStore(Path(tmp) / "config.json")
        store.save(cfg)
        check(store.load().profiles[0].bindings[0].keys == ("f9",), 'store.load().profiles[0].bindings[0].keys == ("f9",)')
    checks.append("atomic config save/load")
    for c in checks:
        print(f"ok - {c}")
    print(f"Keyware {__version__} self-test passed")
    return 0

def main() -> int:
    parser = argparse.ArgumentParser(prog="Keyware")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args()
    if args.version:
        print(__version__); return 0
    if args.self_test:
        return self_test()
    # One Keyware per session: a second copy would double-fire every
    # binding. Reveal the running window instead of starting again.
    from keyware2.platform.instance import SingleInstance, reveal_existing_window
    instance = SingleInstance()
    if not instance.acquire():
        if not args.background:
            reveal_existing_window()
        print("Keyware is already running.")
        return 0
    try:
        store = ConfigStore()
        config = store.load()
        from keyware2.platform import windows_hook as wh
        runner = ActionRunner(send_keys=wh.send_keys if wh.IS_WINDOWS else None,
                              type_text=wh.type_text if wh.IS_WINDOWS else None,
                              click=wh.click if wh.IS_WINDOWS else None)
        worker = ActionWorker(runner.run_binding)
        engine = TriggerEngine(config, worker.submit,
                               on_panic=lambda: print("Keyware panic: engine off"),
                               on_copilot_press=wh.release_copilot_modifiers,
                               # Any turn-off drains queued actions; a
                               # running macro/script interrupts via its
                               # cancel check (audit B5).
                               on_disabled=worker.cancel_pending)
        hook = wh.WindowsHook(engine)
        hook.start()
        if hook.error:
            print(hook.error)
        if hook.warning:
            print(hook.warning)
        from keyware2.ui.app import run_app
        try:
            run_app(store, config, engine, on_config_changed=engine.set_config,
                    background=args.background, hook_error=hook.error,
                    hook_warning=hook.warning,
                    action_errors=worker.errors,
                    error_count=lambda: worker.error_count)
        finally:
            hook.stop()
    finally:
        instance.release()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())

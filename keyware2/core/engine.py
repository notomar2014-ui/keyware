"""Pure trigger state machine: tap / hold / double-tap / chord / leader.

No OS calls here. The platform hook feeds timestamped key events in and
asks `should_swallow`; matched actions are emitted to a callback that runs
on a worker thread (the hook itself never executes actions, never touches
the network, never blocks). Fully unit-testable headless.

Invariants (2.3.0 audit):
- A swallowed key-down always swallows its repeats and its key-up, so
  apps never see an unpaired key-up or leaked autorepeat.
- Hold bindings swallow the completing key-down (Caps Lock must not
  toggle while it is a hold trigger) and only fire their tap action if
  the full chord was actually pressed.
- Pausing/panicking drops every half-finished gesture (pending tap,
  leader sequence, hold) so nothing stale fires on resume.
- Several leader bindings may share one leader key with different
  follow-up sequences; the sequence typed picks the winner.
- Audit 24: the Global profile overlays under the live (auto/active)
  profile, panic/pause fire on a superset of held keys, turning off
  by ANY path resets gestures and cancels queued/running actions.
"""
from __future__ import annotations
import copy, queue, threading, time
from dataclasses import dataclass
from typing import Callable
from .models import (Binding, Config, MODIFIERS, MOUSE_WHEEL, PANIC_KEYS,
                     canonical_key, canonical_keys)
from .script import ScriptContext

# The Copilot key sends Win down, Shift down, F23 down ~1 ms apart
# (Microsoft's spec). If all three land inside this window while a
# Copilot binding exists, fold the burst into one "copilot" key.
COPILOT_WINDOW_MS = 300
_COPILOT_BURST = ("win", "shift", "f23")

@dataclass
class KeyEvent:
    key: str
    down: bool
    at_ms: int
    injected: bool = False   # synthetic events from our own SendInput
    def __post_init__(self): self.key = canonical_key(self.key)

def _mode_group(mode: str) -> str:
    # "chord" is a multi-key tap; the two must not both fire on one press.
    return "tap" if mode in ("tap", "chord") else mode

class TriggerEngine:
    def __init__(self, config: Config, on_action: Callable[[Binding], None],
                 on_panic: Callable[[], None] | None = None,
                 on_pause_toggle: Callable[[], None] | None = None,
                 on_copilot_press: Callable[[], None] | None = None,
                 on_disabled: Callable[[], None] | None = None):
        self.config = config
        self.on_action = on_action
        self.on_panic = on_panic or (lambda: None)
        self.on_pause_toggle = on_pause_toggle or (lambda: None)
        # Called on every turn-off (panic, pause, UI switch, tray,
        # import/undo rollback): main wires this to the action
        # worker's queue drain so queued plain actions die with it.
        self.on_disabled = on_disabled or (lambda: None)
        self._lock = threading.RLock()
        # Hook releases Win/Shift in the OS when a Copilot press is folded
        # (their physical releases are swallowed, so without this Windows
        # would think Win is still held and open Start on release).
        self.on_copilot_press = on_copilot_press or (lambda: None)
        # Bumped whenever Keyware is turned off (pause hotkey, panic
        # chord, UI power switch): a script that fired before that must
        # cancel on the worker instead of running through the pause.
        self._cancel_generation = 0
        self._enabled = bool(config.settings.enabled)
        self._foreground_app = ""
        self._held: set[str] = set()
        self._down_at: dict[str, int] = {}
        self._swallowed: set[str] = set()       # downs we hid from the OS
        self._hold_fired: dict[str, tuple[str, ...]] = {}  # binding id -> keys
        self._hold_started: dict[str, int] = {}  # binding id -> chord-complete ms
        self._last_tap: dict[tuple, int] = {}
        self._pending_tap: dict[tuple, tuple[Binding, int]] = {}
        self._leaders: list[tuple[Binding, int, int]] = []  # binding, at, next idx
        self._copilot_absorbed: set[str] = set()
        # Panic already fired for the currently-held panic chord: extra
        # keys pressed while it is held must not re-fire panic or let
        # the pause chord toggle Keyware back on underneath it.
        self._panic_latched = False
        # _candidates cache (audit B9): (config, active_id, foreground,
        # candidates). Configs are replaced, not mutated, on edit
        # (set_config clears this); active_id is in the key because the
        # UI mutates it in place when switching profiles.
        self._candidates_cache: tuple | None = None

    @property
    def foreground_app(self) -> str:
        return self._foreground_app

    @foreground_app.setter
    def foreground_app(self, value: str) -> None:
        # A double-tap is two taps in the same app (audit 2.6): the
        # first tap in Chrome must not pair with a second in Code to
        # fire Code's double-tap. Deferred taps stay: that tap really
        # happened and its action is still owed.
        value = (value or "").lower()
        if value != self._foreground_app:
            self._foreground_app = value
            with self._lock:
                self._last_tap.clear()
                # Leader sequences are scoped to where they started:
                # Caps in Chrome then Y in Code must not fire (2.10).
                self._leaders = []

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        # Single choke point (audit B4/B5): EVERY turn-off path (panic
        # /pause hotkeys, UI switch, tray, import, undo, save rollback)
        # lands here, so gesture reset + action cancellation live here,
        # not in the hotkey branch. The lock makes the UI thread wait
        # for any in-flight hook event (RLock: hotkey path already
        # holds it).
        with self._lock:
            self._enabled = bool(value)
            if not self._enabled:
                self._cancel_generation += 1
                self._reset_gestures()
                self._notify(self.on_disabled)

    # -- config / state --------------------------------------------------
    def set_config(self, config: Config) -> None:
        with self._lock:
            self.config = config
            self._candidates_cache = None
            # NOTE: enabled is runtime state (panic/pause hotkeys, UI power
            # switch). Replacing the config after an edit must not silently
            # un-pause Keyware, so it is deliberately not copied here.
            self._pending_tap.clear(); self._last_tap.clear()
            self._leaders = []
            # Holds reset too (audit 2.6): an edited binding kept the
            # old trigger's hold clock, so the new trigger could fire
            # instantly from a press that predated the edit.
            self._hold_fired.clear(); self._hold_started.clear()

    def held_keys(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._held))

    def force_release(self, key: str) -> None:
        """Forget a key the OS says is no longer physically down (its
        key-up was missed, e.g. across the secure desktop). No tap
        action fires: a lost release is not a deliberate quick tap."""
        with self._lock:
            key = canonical_key(key)
            self._held.discard(key); self._down_at.pop(key, None)
            self._swallowed.discard(key)
            self._copilot_absorbed.discard(key)
            if key == "copilot":
                self._copilot_absorbed.clear()
            self._clear_hold_state(key)

    def _reset_gestures(self) -> None:
        self._pending_tap.clear(); self._last_tap.clear()
        self._leaders = []
        self._hold_started.clear()

    def _emit(self, binding: Binding) -> None:
        # The hook only snapshots; it never compiles or runs a script.
        # Every fired binding is copied (the config's binding must not
        # accumulate runtime state) with a cancel check tied to the
        # turn-off generation: a plain action or macro still queued or
        # running when Keyware is paused/panicked/switched off must
        # drop/interrupt instead of executing stale (audit B5), exactly
        # like scripts already did. A scripted binding also gets the
        # context `if app/profile/mod` should see (foreground app, live
        # profile, held modifiers at fire time).
        binding = copy.copy(binding)
        generation = self._cancel_generation
        cancelled = (lambda: generation != self._cancel_generation
                     or not self._enabled)
        binding._cancelled = cancelled
        binding._script_cancelled = cancelled  # pre-B5 name, kept working
        if getattr(binding, "script", ""):
            binding._script_context = ScriptContext(
                app=self.foreground_app,
                profile=self.config.profile_for_app(
                    self.foreground_app).name,
                mods=frozenset(self._held & MODIFIERS))
        try:
            self.on_action(binding)
        except Exception:
            pass  # a broken action callback must never break the hook

    def _notify(self, callback) -> None:
        try:
            callback()
        except Exception:
            pass

    def _candidates(self) -> list[Binding]:
        """Bindings live right now (audit B1): the live profile (auto
        match for the foreground app, else the active profile) overlaid
        on the Global profile, so Global bindings — including ones
        scoped to the foreground app, saved while Global was active —
        keep working in Chrome/Code instead of vanishing behind the
        Browser/Code auto-profiles. For the same trigger signature the
        precedence is: app-scoped in live profile > app-scoped in
        Global > unscoped in live profile > unscoped in Global, and
        only the winner fires. Different modes (tap vs double-tap,
        leader sequences) are different signatures and coexist across
        the overlay. Cached per (config, active profile, foreground)
        so the hook callback does not re-sort/canonicalise every
        binding on every keystroke (audit B9); callers must not mutate
        the returned list."""
        foreground = (self.foreground_app or "").lower()
        cache = self._candidates_cache
        if (cache is not None and cache[0] is self.config
                and cache[1] == self.config.active_profile_id
                and cache[2] == foreground):
            return cache[3]
        live = self.config.profile_for_app(foreground)
        global_profile = self.config.global_profile
        layers = [(live, 0)] if live.id == global_profile.id else \
            [(live, 0), (global_profile, 1)]
        ranked = []
        for profile, layer in layers:
            for index, b in enumerate(profile.bindings):
                if not b.enabled: continue
                if b.app and b.app != foreground: continue
                # scoped (0/1) beats unscoped (2/3); live beats Global
                # within each; original order breaks exact ties.
                rank = (0 if b.app else 2) + layer
                ranked.append((rank, index, b))
        ranked.sort(key=lambda item: (item[0], item[1]))
        out, seen = [], set()
        for _, _, b in ranked:
            sig = (_mode_group(b.mode), canonical_keys(b.keys),
                   tuple(b.leader_keys))
            if sig in seen: continue
            seen.add(sig)
            out.append(b)
        self._candidates_cache = (self.config,
                                  self.config.active_profile_id,
                                  foreground, out)
        return out

    # -- event entry ------------------------------------------------------
    def handle(self, ev: KeyEvent) -> bool:
        """Return True if the OS should swallow this event.

        Pairing invariant (audit 2.5): a key-up is swallowed only when
        its key-down was swallowed. Swallowing the release of a key
        whose press reached the app (a chord modifier, a key pressed
        while Keyware was off and released after re-enable, a key bound
        mid-press by a config edit) leaves the app believing the key is
        still held — a stuck Ctrl. The one exception is the absorbed
        Copilot burst, whose Win/Shift releases are hidden on purpose
        because synthetic releases were already sent. Autorepeat downs
        likewise never mark a key as swallowed: only the first,
        physical down decides pairing."""
        if ev.injected:
            return False
        if ev.key in MOUSE_WHEEL:
            # A wheel notch is instant, never held: no held/swallowed
            # pairing, each notch is its own press (audit 2.7).
            if not ev.down:
                return False
            with self._lock:
                if not self.enabled:
                    return False
                self._held.add(ev.key)
                try:
                    return self._dispatch(ev)
                finally:
                    self._held.discard(ev.key)
        with self._lock:
            was_held = ev.key in self._held
            was_absorbed = ev.key in self._copilot_absorbed
            swallow = self._handle(ev)
            if ev.down:
                if swallow and not was_held:
                    self._swallowed.add(ev.key)
            elif ev.key in self._swallowed:
                self._swallowed.discard(ev.key)
                swallow = True  # pair the swallowed down
            elif not was_absorbed:
                swallow = False  # the app saw the down; it must see the up
            return swallow

    def _handle(self, ev: KeyEvent) -> bool:
        # Copilot burst folding (see COPILOT_WINDOW_MS). Absorbed physical
        # releases/repeats are swallowed so Windows never sees the chord.
        if ev.key in self._copilot_absorbed:
            if ev.down:
                return True  # autorepeat of win/shift/f23
            self._copilot_absorbed.discard(ev.key)
            if ev.key == "f23" and "copilot" in self._held:
                swallow = self._dispatch(KeyEvent("copilot", False, ev.at_ms))
                self._held.discard("copilot"); self._down_at.pop("copilot", None)
                self._swallowed.discard("copilot")
                self._clear_hold_state("copilot")
                return True or swallow
            return True
        if (ev.down and ev.key == "f23" and self.enabled
                and set(self._held) == {"win", "shift"}
                and ev.at_ms - max(self._down_at.get(k, ev.at_ms)
                                   for k in ("win", "shift")) <= COPILOT_WINDOW_MS
                and any(canonical_keys(b.keys) == ("copilot",)
                        for b in self._candidates())):
            self._copilot_absorbed = set(_COPILOT_BURST)
            self._held = {"copilot"}
            self._down_at = {"copilot": ev.at_ms}
            self._swallowed.discard("win"); self._swallowed.discard("shift")
            self._notify(self.on_copilot_press)
            if self._dispatch(KeyEvent("copilot", True, ev.at_ms)):
                self._swallowed.add("copilot")
            return True
        pause_keys = set(canonical_keys(self.config.settings.pause_hotkey))
        # Autorepeat: a second key-down with no key-up in between is the
        # OS repeating a held key, not a new press. Never refire (this
        # also stops the pause chord toggling repeatedly while held).
        if ev.down and ev.key in self._held:
            if ev.key in self._swallowed:
                return True  # repeats of a hidden key stay hidden
            # Repeats of panic/pause chord keys stay hidden while the
            # chord is held (superset: extra keys may also be held);
            # repeats of the extra keys themselves pass through.
            if (ev.key in PANIC_KEYS and set(PANIC_KEYS) <= self._held) or \
                    (ev.key in pause_keys and pause_keys <= self._held):
                return True
            # Any other repeat follows its first down: hidden if that
            # was hidden (handled above), passed through if it reached
            # the app. Swallowing repeats of a merely-bound key whose
            # press passed through (extra modifier held, chord modifier,
            # pressed while off) desynced down/up pairing (audit 2.5).
            return False
        if ev.down:
            # The panic latch only lives while the full panic chord
            # stays held; releasing any part of it re-arms panic/pause.
            if not set(PANIC_KEYS) <= self._held:
                self._panic_latched = False
            self._held.add(ev.key); self._down_at.setdefault(ev.key, ev.at_ms)
            # Panic/pause are supersets (audit B2): holding W or a mouse
            # button must not defeat them. They fire on the key-down
            # that completes the chord (the pressed key is part of it),
            # once — autorepeat is handled above and the latch covers
            # extra keys pressed while the panic chord stays held.
            if ev.key in PANIC_KEYS and set(PANIC_KEYS) <= self._held \
                    and not self._panic_latched:
                self._panic_latched = True
                self.enabled = False  # setter resets gestures + cancels
                self._notify(self.on_panic)
                return True
            if ev.key in pause_keys and pause_keys <= self._held \
                    and not self._panic_latched:
                self.enabled = not self.enabled
                self._reset_gestures()  # toggling on drops stale gestures too
                self._notify(self.on_pause_toggle)
                return True
        if not self.enabled:
            if not ev.down:
                self._held.discard(ev.key); self._down_at.pop(ev.key, None)
                self._clear_hold_state(ev.key)
            return False
        # Dispatch key-up BEFORE clearing held/down_at/hold state, so
        # hold bindings can see whether the hold already fired and how
        # long the chord was complete (tap_action must not double-fire).
        swallow = self._dispatch(ev)
        if not ev.down:
            self._held.discard(ev.key); self._down_at.pop(ev.key, None)
            self._clear_hold_state(ev.key)
        return swallow

    def _clear_hold_state(self, key: str) -> None:
        for bid in [bid for bid, keys in self._hold_fired.items() if key in keys]:
            del self._hold_fired[bid]
        # _hold_started is keyed by binding id; drop entries whose chord
        # included this key (look the binding up in the live config).
        if self._hold_started:
            by_id = {b.id: b for _, b in self.config.all_bindings()}
            for bid in [bid for bid in self._hold_started
                        if bid not in by_id or key in canonical_keys(by_id[bid].keys)]:
                del self._hold_started[bid]

    def _flush_expired_pending(self, now_ms: int) -> None:
        """Fire deferred taps whose double-tap window has passed. Called
        from tick(), and on new presses so a tap is never lost when the
        next press arrives before the next tick."""
        for sig, (b, at) in list(self._pending_tap.items()):
            if now_ms - at > self.config.settings.double_tap_ms:
                del self._pending_tap[sig]
                self._emit(b)

    def _gesture_context(self) -> tuple:
        """(foreground app, live profile id) a tap/double-tap press
        belongs to. Pending/last taps are keyed by this as well as by
        key+binding: a deferred tap in Chrome must not be overwritten
        (lost) by a press in Code, and one press in each of two
        profiles is not a double-tap in either."""
        foreground = (self.foreground_app or "").lower()
        return foreground, self.config.profile_for_app(foreground).id

    def _drop_pending(self, keys: tuple, context: tuple) -> None:
        for sig in [sig for sig in self._pending_tap
                    if sig[0] == keys and sig[2:] == context]:
            del self._pending_tap[sig]

    def _trigger_matches(self, keys: tuple, ev_key: str) -> bool:
        """This press completes the trigger (audit 2.6). Extra
        ordinary keys held (W while gaming, the mouse button while
        dragging, fast-typing rollover) do not block a tap/chord/
        double-tap/leader — only extra MODIFIERS do, because those
        are what distinguish F9 from Shift+F9 and K from Ctrl+K.
        The completing key is never a modifier: pressing K first
        (it types) then Ctrl must not fire Ctrl+K (audit 2.5)."""
        if ev_key in MODIFIERS or ev_key not in keys:
            return False
        if not set(keys) <= self._held:
            return False
        return (self._held & MODIFIERS) == (set(keys) & MODIFIERS)

    def _dispatch(self, ev: KeyEvent) -> bool:
        cands = self._candidates()
        if ev.down:
            self._flush_expired_pending(ev.at_ms)
            swallow = self._dispatch_leader_followup(ev)
            if swallow is not None:
                return swallow
        if not ev.down and self._leaders:
            # The leader timeout runs from releasing the leader key,
            # not from pressing it (audit 2.5): holding Caps Lock for
            # two seconds while thinking, then letting go and pressing
            # Y, is still a leader sequence.
            self._leaders = [
                (b, ev.at_ms, idx) if ev.key in canonical_keys(b.keys)
                else (b, at, idx) for b, at, idx in self._leaders]
        swallow = False
        double_fired: set[tuple] = set()
        for b in cands:
            keys = canonical_keys(b.keys)
            if b.mode in ("tap", "chord"):
                if ev.down and self._trigger_matches(keys, ev.key):
                    # If a double-tap binding shares this key (any scope:
                    # candidates are already the scope winners), defer tap.
                    if b.mode == "tap" and any(o.mode == "double_tap" and
                            canonical_keys(o.keys) == keys for o in cands):
                        sig = (keys, b.id) + self._gesture_context()
                        self._pending_tap[sig] = (b, ev.at_ms)
                    else:
                        self._emit(b)
                    swallow = True
                elif not ev.down and ev.key in keys and len(keys) == 1:
                    swallow = swallow or self._is_bound_single(ev.key, cands)
            elif b.mode == "double_tap" and ev.down \
                    and self._trigger_matches(keys, ev.key):
                context = self._gesture_context()
                sig = (keys, b.id) + context
                last = self._last_tap.get(sig)
                if last is not None and ev.at_ms - last <= self.config.settings.double_tap_ms:
                    self._last_tap.pop(sig, None)
                    self._drop_pending(keys, context)
                    double_fired.add((keys, context))
                    self._emit(b)
                else:
                    self._last_tap[sig] = ev.at_ms
                swallow = True
            elif b.mode == "leader" and ev.down \
                    and self._trigger_matches(keys, ev.key):
                self._leaders = [entry for entry in self._leaders
                                 if entry[0].id != b.id]
                self._leaders.append((b, ev.at_ms, 0))
                swallow = True
            elif b.mode == "hold":
                if ev.down and ev.key not in MODIFIERS \
                        and ev.key in keys and set(keys) <= self._held \
                        and (self._held & MODIFIERS) == (set(keys) & MODIFIERS):
                    # Extra modifiers block a hold exactly like a tap/
                    # chord (audit 2.7): Ctrl+Shift+F9 must not start
                    # (or swallow F9 for) a Ctrl+F9 hold.
                    # Chord complete: hide this key-down (a hold Caps Lock
                    # must not toggle caps) and start the hold clock.
                    started = max(self._down_at.get(k, ev.at_ms) for k in keys)
                    self._hold_started.setdefault(b.id, started)
                    swallow = True
                elif not ev.down and ev.key in keys and b.id in self._hold_started:
                    swallow = True
                    held_ms = ev.at_ms - self._hold_started[b.id]
                    # tap_action fires only on a quick release: not if the
                    # hold already fired, and not if the chord was held
                    # past hold_ms but tick() never got to fire it.
                    if (b.tap_action and b.id not in self._hold_fired
                            and held_ms < b.hold_ms):
                        tap = copy.copy(b)
                        tap.action = b.tap_action
                        tap.tap_action = None
                        self._emit(tap)
        # Candidate order must not matter (audit 2.5): if the double-tap
        # binding was processed before the tap binding on this press,
        # the tap branch re-armed a deferred tap after the double had
        # already fired, so both fired. The double wins, always.
        for keys, context in double_fired:
            self._drop_pending(keys, context)
        return swallow

    def _dispatch_leader_followup(self, ev: KeyEvent) -> bool | None:
        """True = swallowed as (part of) a leader sequence, None = no
        leader consumed this key; it gets its normal chance below."""
        if not self._leaders:
            return None
        timeout = self.config.settings.leader_timeout_ms
        # The timeout runs from releasing the leader key (audit 2.5),
        # so an entry whose leader key is still physically held never
        # expires — tick() used to prune it mid-hold, which silently
        # undid that fix in the real hook (audit 2.6).
        live = [entry for entry in self._leaders
                if ev.at_ms - entry[1] <= timeout
                or set(canonical_keys(entry[0].keys)) & self._held]
        if not live:
            self._leaders = []
            return None
        # Re-pressing a leader key restarts its sequence below instead of
        # cancelling it as a "wrong" follow-up.
        if any(ev.key in canonical_keys(b.keys) for b, _, _ in live):
            self._leaders = live
            return None
        # A modifier press is never a follow-up key (validation forbids
        # it), so it must not cancel the sequence: Caps, Shift, Y is
        # still Caps-then-Y. The modifier itself passes through.
        if ev.key in MODIFIERS:
            self._leaders = live
            return None
        if (self._held & MODIFIERS) - {"shift"}:
            # Caps then Ctrl+Y is the Ctrl+Y chord, not Caps-then-Y:
            # only Shift may ride along on a follow-up (capital Y).
            # Other modifiers cancel the sequence and the press gets
            # its normal dispatch below.
            self._leaders = []
            return None
        matched, completed = [], None
        for binding, started, idx in live:
            if ev.key == binding.leader_keys[idx]:
                if idx + 1 >= len(binding.leader_keys):
                    completed = binding
                else:
                    # Each matched step refreshes the timeout, so a
                    # long sequence gets the full window per key.
                    matched.append((binding, ev.at_ms, idx + 1))
            # else: wrong follow-up for this sequence; it cancels.
        if completed is not None:
            self._leaders = []  # one sequence wins; the rest cancel
            self._emit(completed)
            return True
        if matched:
            self._leaders = matched
            return True
        self._leaders = []
        return None  # wrong key: never swallowed, normal dispatch

    def _is_bound_single(self, key: str, cands) -> bool:
        return any(canonical_keys(b.keys) == (key,) for b in cands)

    def tick(self, now_ms: int) -> None:
        """Call periodically (hook timer): fires holds + deferred taps."""
        with self._lock:
            if not self.enabled:
                return
            for b in self._candidates():
                if b.mode != "hold" or b.id not in self._hold_started:
                    continue
                keys = canonical_keys(b.keys)
                if keys and set(keys) <= self._held \
                        and (self._held & MODIFIERS) == (set(keys) & MODIFIERS):
                    if (now_ms - self._hold_started[b.id] >= b.hold_ms
                            and b.id not in self._hold_fired):
                        self._hold_fired[b.id] = keys
                        self._emit(b)
            self._flush_expired_pending(now_ms)
            timeout = self.config.settings.leader_timeout_ms
            # Never expire a leader whose key is still held: the
            # timeout starts at release (see _dispatch_leader_followup).
            self._leaders = [entry for entry in self._leaders
                             if now_ms - entry[1] <= timeout
                             or set(canonical_keys(entry[0].keys))
                             & self._held]

class ActionWorker:
    """Runs actions off the hook thread; bounded queue, errors contained."""
    MAX_ERRORS = 50
    def __init__(self, runner: Callable[[Binding], None], max_queue: int = 64):
        self._runner = runner
        # maxsize=0 means UNBOUNDED in queue.Queue (audit 2.10).
        self._q: queue.Queue = queue.Queue(
            maxsize=max(1, int(max_queue or 1)))
        self.errors: list[str] = []
        # Monotonic count: errors itself is trimmed to MAX_ERRORS, so
        # its length stops growing and a UI polling len() would never
        # see (or toast) errors past the cap (audit 2.5).
        self.error_count = 0
        self._thread = threading.Thread(target=self._loop, daemon=True, name="keyware-actions")
        self._thread.start()
    def _record_error(self, message: str) -> None:
        self.error_count += 1
        self.errors.append(message)
        del self.errors[:-self.MAX_ERRORS]  # bounded: never grow forever
    def submit(self, binding: Binding) -> None:
        try: self._q.put_nowait(binding)
        except queue.Full: self._record_error("Action queue full; dropped one action")
    def cancel_pending(self) -> int:
        """Drop every queued (not yet running) action; returns how many.
        Wired to the engine's on_disabled so panic/pause/UI-off drains
        the queue immediately (audit B5). A running macro/script is
        interrupted separately via its cancel check; anything that
        slips past the drain is dropped at dequeue below."""
        dropped = 0
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                return dropped
            dropped += 1
            self._q.task_done()
    # Back-compat / descriptive alias.
    drain = cancel_pending
    def _loop(self):
        while True:
            binding = self._q.get()
            try:
                cancelled = getattr(binding, "_cancelled", None) \
                    or getattr(binding, "_script_cancelled", None)
                if cancelled is not None and cancelled():
                    pass  # fired before a pause/panic: never run stale
                else:
                    self._runner(binding)
            except Exception as e:  # one bad action must never kill the engine
                try:
                    label = binding.trigger_label
                except Exception:
                    label = "Binding"
                self._record_error(f"{label}: {e}")
            finally: self._q.task_done()
    def join(self, timeout: float = 2.0) -> None:
        deadline = time.time() + timeout
        while self._q.unfinished_tasks and time.time() < deadline:
            time.sleep(0.01)

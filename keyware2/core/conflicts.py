"""Conflict detection so two bindings never silently fight over a key.

Bucketed (audit B9): checks group by trigger signature / key set /
leader sequence instead of comparing every pair, so a profile at the
500-binding cap (or an over-cap config being inspected) stays fast.
Warnings are deduped per distinct trigger pair — 200 copies of the
same subset pair are one warning, not 40,000.

Overlay-aware (audit B1): the Global profile lives underneath every
other profile, so Global-vs-profile interactions (tap vs double-tap
delay, leader prefix, tap subset of a chord) are checked too. The
same trigger in Global and a profile is NOT an error: precedence
(app-scoped > profile > Global) resolves it deterministically.
"""
from __future__ import annotations
from dataclasses import dataclass
from itertools import combinations
from .models import (MAX_LEADER_KEYS, Binding, Config, PANIC_KEYS,
                     canonical_keys, format_keys)

@dataclass
class Conflict:
    severity: str  # error|warning
    message: str
    binding_ids: tuple[str, ...] = ()

def _signature(b: Binding):
    # chord is a multi-key tap: tap + chord on the same keys collide.
    # Leader keys are an ordered sequence, so order is part of identity.
    mode = "tap" if b.mode in ("tap", "chord") else b.mode
    return (mode, canonical_keys(b.keys), tuple(b.leader_keys), b.app)

def _compatible_sources(a_entries, b_entries, relation):
    """Entries are (source_profile_id, app). Return a (source_a,
    source_b) pair whose app scopes can be live together (unscoped
    matches anything; scoped matches only the same app), honouring
    relation="same" (within one profile) or "diff" (Global vs the
    profile overlaid on it). None if no such pair."""
    def by_source(entries):
        grouped: dict[str, set[str]] = {}
        for source, app in entries:
            grouped.setdefault(source, set()).add(app)
        return grouped
    for source_a, apps_a in by_source(a_entries).items():
        for source_b, apps_b in by_source(b_entries).items():
            if relation == "same" and source_a != source_b:
                continue
            if relation == "diff" and source_a == source_b:
                continue
            if "" in apps_a or "" in apps_b or apps_a & apps_b:
                return source_a, source_b
    return None

def _mode_warnings(label, tagged, relation) -> list[Conflict]:
    """tap+double-tap / tap+hold / leader+other / hold+double-tap on
    the same keys, grouped by key set (no pair scans)."""
    by_key: dict[tuple, dict[str, set]] = {}
    for source, b in tagged:
        modes = by_key.setdefault(canonical_keys(b.keys), {})
        modes.setdefault(b.mode, set()).add((source, b.app))
    warnings = []
    for keys, modes in by_key.items():
        def pair(mode_a, mode_b):
            if mode_a not in modes or mode_b not in modes:
                return False
            return _compatible_sources(modes[mode_a], modes[mode_b],
                                       relation) is not None
        shown = format_keys(keys)
        if pair("tap", "double_tap"):
            warnings.append(Conflict("warning",
                f"{label}: {shown} has tap and double-tap; "
                "tap will wait briefly to tell them apart"))
        if pair("tap", "hold"):
            warnings.append(Conflict("warning",
                f"{label}: {shown} has tap and hold; "
                "use one hold binding with a tap action for instant response"))
        others = set()
        for mode in ("tap", "chord", "double_tap", "hold"):
            others |= modes.get(mode, set())
        if "leader" in modes and others and _compatible_sources(
                modes["leader"], others, relation) is not None:
            warnings.append(Conflict("warning",
                f"{label}: {shown} is a leader key and "
                "also has another binding; both will fire"))
        if pair("hold", "double_tap"):
            warnings.append(Conflict("warning",
                f"{label}: {shown} has hold and "
                "double-tap; a held second tap can fire both"))
    return warnings

def _leader_warnings(label, tagged, relation) -> list[Conflict]:
    """Leader sequences sharing a leader key are fine (the sequence
    picks the winner) unless one is a prefix of the other: the short
    one completes first and the long one can never finish. Bucketed
    by (leader key, sequence); each long sequence only looks up its
    own proper prefixes."""
    entries: dict[tuple, list] = {}  # (keys, seq) -> [(source, app, binding)]
    seen = set()
    for source, b in tagged:
        if b.mode != "leader" or not b.leader_keys \
                or len(b.leader_keys) > MAX_LEADER_KEYS:
            continue  # over-long sequences are invalid, never live
        key = (canonical_keys(b.keys), tuple(b.leader_keys))
        if (key, source, b.app) in seen:
            continue
        seen.add((key, source, b.app))
        entries.setdefault(key, []).append((source, b.app, b))
    warnings = []
    for (keys, seq), long_entries in entries.items():
        for cut in range(1, len(seq)):
            short_entries = entries.get((keys, seq[:cut]))
            if not short_entries:
                continue
            pair = _compatible_sources(
                [(s, a) for s, a, _ in short_entries],
                [(s, a) for s, a, _ in long_entries], relation)
            if pair is None:
                continue
            short = next(b for s, _, b in short_entries if s == pair[0])
            long = next(b for s, _, b in long_entries if s == pair[1])
            warnings.append(Conflict("warning",
                f"{label}: {short.trigger_label} / {long.trigger_label} "
                "— one leader sequence is the start of the other, "
                "so only the shorter can fire", (short.id, long.id)))
    return warnings

def _tap_subset_warnings(label, tagged, relation) -> list[Conflict]:
    """A tap/chord whose keys are a strict subset of another tap/chord:
    order decides which fires (K then Ctrl fires only K — a modifier
    never completes a chord; Ctrl then K fires only Ctrl+K). They
    never both fire, but the overlap surprises people. Bucketed by
    key set; each chord only looks up its own proper subsets."""
    entries: dict[frozenset, list] = {}  # key set -> [(source, app, binding)]
    seen = set()
    for source, b in tagged:
        if b.mode not in ("tap", "chord"):
            continue
        key = frozenset(canonical_keys(b.keys))
        if (key, source, b.app) in seen:
            continue
        seen.add((key, source, b.app))
        entries.setdefault(key, []).append((source, b.app, b))
    warnings = []
    for big_set, big_entries in entries.items():
        # A valid chord is at most 4 modifiers + 1 key. Anything
        # bigger is an invalid hand-edit; enumerating its subsets
        # would hang the UI (2**30 for a 30-key "chord").
        if len(big_set) < 2 or len(big_set) > 5:
            continue
        for size in range(1, len(big_set)):
            for subset in combinations(sorted(big_set), size):
                small_entries = entries.get(frozenset(subset))
                if not small_entries:
                    continue
                pair = _compatible_sources(
                    [(s, a) for s, a, _ in small_entries],
                    [(s, a) for s, a, _ in big_entries], relation)
                if pair is None:
                    continue
                small = next(b for s, _, b in small_entries if s == pair[0])
                big = next(b for s, _, b in big_entries if s == pair[1])
                warnings.append(Conflict("warning",
                    f"{label}: {small.trigger_label} is part of "
                    f"{big.trigger_label}; which one fires depends on "
                    "the order you press the keys in",
                    (small.id, big.id)))
    return warnings

def _hold_overlap_warnings(label, tagged, relation) -> list[Conflict]:
    """A hold and a chord on exactly the same keys: the chord fires
    on press and the hold fires if the key stays down, so both fire.
    Subset pairs no longer overlap (audit 2.7: extra modifiers block
    a hold exactly like a tap, so Ctrl+F9 never starts a hold-F9 and
    F9 never starts a hold-Ctrl+F9 — warning about those was false).
    Bucketed by plain key."""
    holds: dict[tuple, list] = {}
    taps: dict[tuple, list] = {}
    for source, b in tagged:
        keys = canonical_keys(b.keys)
        if b.mode == "hold":
            holds.setdefault(keys, []).append((source, b.app, b))
        elif b.mode == "chord":
            taps.setdefault(keys, []).append((source, b.app, b))
    warnings, seen = [], set()
    for keys, hold_entries in holds.items():
        # Exact-key bucket (audit 2.10): 500 duplicates used to pair
        # quadratically; one representative per source/app is enough
        # to warn once.
        reps_h = {(src, app): b for src, app, b in hold_entries}
        reps_t = {(src, app): b for src, app, b in taps.get(keys, [])}
        for (source_h, app_h), hold in reps_h.items():
            for (source_t, app_t), tap in reps_t.items():
                if relation == "same" and source_h != source_t:
                    continue
                if relation == "diff" and source_h == source_t:
                    continue
                if app_h and app_t and app_h != app_t:
                    continue
                pair = (hold.trigger_label, tap.trigger_label)
                if pair in seen:
                    continue
                seen.add(pair)
                warnings.append(Conflict("warning",
                    f"{label}: {tap.trigger_label} also starts "
                    f"{hold.trigger_label}; keeping the key down "
                    "fires both", (hold.id, tap.id)))
    return warnings

def _leader_own_warnings(label, tagged, relation) -> list[Conflict]:
    """A leader follow-up key that is also bound on its own (tap,
    chord, double-tap, hold or another leader): after the leader it
    completes the sequence and is swallowed; alone it fires its own
    binding. Every own binding is considered — a scoped duplicate
    must not hide an unscoped one that is live in the leader's app —
    and the Global overlay is checked with relation="diff"."""
    own_by_key: dict[str, list] = {}
    for source, b in tagged:
        keys = canonical_keys(b.keys)
        if len(keys) == 1 and b.mode in ("tap", "chord", "double_tap",
                                         "hold", "leader"):
            own_by_key.setdefault(keys[0], []).append((source, b))
    warnings = []
    for source, b in tagged:
        if b.mode != "leader" or not b.leader_keys:
            continue
        warned = False
        for follow in b.leader_keys:
            if warned:
                break
            for own_source, own in own_by_key.get(follow, []):
                if own.id == b.id:
                    continue
                if relation == "same" and source != own_source:
                    continue
                if relation == "diff" and source == own_source:
                    continue
                if b.app and own.app and b.app != own.app:
                    continue
                warnings.append(Conflict("warning",
                    f"{label}: {b.trigger_label} — "
                    f"{format_keys((follow,))} also has its "
                    "own binding; after the leader key the sequence "
                    "wins", (b.id, own.id)))
                warned = True
                break
    return warnings


def find_conflicts(cfg: Config) -> list[Conflict]:
    conflicts: list[Conflict] = []
    pause = set(canonical_keys(cfg.settings.pause_hotkey))
    for profile in cfg.profiles:
        enabled = [b for b in profile.bindings if b.enabled]
        by_sig: dict = {}
        for b in enabled:
            by_sig.setdefault(_signature(b), []).append(b)
            if canonical_keys(b.keys) == PANIC_KEYS:
                conflicts.append(Conflict("error",
                    f"{profile.name}: {format_keys(b.keys)} is the panic chord", (b.id,)))
            if canonical_keys(b.keys) == canonical_keys(cfg.settings.pause_hotkey):
                conflicts.append(Conflict("warning",
                    f"{profile.name}: {b.trigger_label} also pauses Keyware", (b.id,)))
            # Binding on part of the pause chord fires before pause engages.
            keys = set(canonical_keys(b.keys))
            if keys and keys < pause:
                conflicts.append(Conflict("warning",
                    f"{profile.name}: {b.trigger_label} is part of the "
                    "pause chord and may fire on the way to pausing",
                    (b.id,)))
            # A superset of the pause/panic chord can never fire:
            # completing it completes the pause/panic chord first
            # (Ctrl+Alt+Shift+F12 pauses instead of firing).
            if pause < keys:
                conflicts.append(Conflict("warning",
                    f"{profile.name}: {b.trigger_label} can never "
                    "fire — it contains the pause chord, so Keyware "
                    "pauses first", (b.id,)))
            if set(PANIC_KEYS) < keys:
                conflicts.append(Conflict("error",
                    f"{profile.name}: {b.trigger_label} can never "
                    "fire — it contains the panic chord", (b.id,)))
        for group in by_sig.values():
            if len(group) > 1:
                b = group[0]
                conflicts.append(Conflict("error",
                    f"{profile.name}: {b.trigger_label} is bound {len(group)} times"
                    + (f" in {b.app}" if b.app else "") + " — only one can win",
                    tuple(x.id for x in group)))
        tagged = [(profile.id, b) for b in enabled]
        conflicts += _mode_warnings(profile.name, tagged, "same")
        conflicts += _leader_warnings(profile.name, tagged, "same")
        conflicts += _leader_own_warnings(profile.name, tagged, "same")
        conflicts += _tap_subset_warnings(profile.name, tagged, "same")
        conflicts += _hold_overlap_warnings(profile.name, tagged, "same")
    # Global overlay: interactions between Global and each profile
    # that can be live on top of it (same-trigger overrides are
    # precedence, not conflicts, so no duplicate errors here).
    global_profile = cfg.global_profile
    global_tagged = [(global_profile.id, b)
                     for b in global_profile.bindings if b.enabled]
    if global_tagged:
        for profile in cfg.profiles:
            if profile.id == global_profile.id:
                continue
            tagged = global_tagged + [(profile.id, b)
                                       for b in profile.bindings if b.enabled]
            label = f"{global_profile.name} + {profile.name}"
            conflicts += _mode_warnings(label, tagged, "diff")
            conflicts += _leader_warnings(label, tagged, "diff")
            conflicts += _leader_own_warnings(label, tagged, "diff")
            conflicts += _tap_subset_warnings(label, tagged, "diff")
            conflicts += _hold_overlap_warnings(label, tagged, "diff")
    return conflicts

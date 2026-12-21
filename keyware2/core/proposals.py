"""Safe proposal layer for Text mode (offline-first).

This is the boundary a future AI provider would have to cross.  It
does no network I/O, holds no keys, and never saves anything: it
scrubs obvious secrets out of user text, validates proposed bindings
with the same model rules as the editor, reports conflicts against
the live config, and flags actions that deserve a second look.  The
UI review-before-save gate stays the only way a proposal becomes a
binding, whether the proposal came from the offline parser today or
an AI provider later (Omar decision still pending: provider, who
pays, key UX, privacy copy -- see PORTING_GAPS.md).
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field

from .conflicts import find_conflicts
from .models import Binding, Config
from .parser import parse_sentence_partial

MAX_PROPOSALS = 20
MAX_TEXT_CHARS = 4000

# Obvious-secret shapes.  Deliberately conservative: a false redaction
# in a preview is harmless, a leaked key in a future provider call is
# not.  Findings report only the kind, never the value.
_SECRET_PATTERNS = (
    ("api_key", re.compile(r"\b(?:sk|rk|pk)-[A-Za-z0-9_\-]{16,}\b")),
    ("api_key", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("api_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b")),
    ("bearer_token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{12,}")),
    ("password", re.compile(
        r"(?i)\b(?:password|passwd|pwd|secret|token|api[_ -]?key)\s*[:=]\s*\S+")),
    ("private_key", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
        re.S)),
    ("card_number", re.compile(r"\b(?:\d[ -]?){13,19}\b")),
)
_REDACTED = "[redacted]"

# Actions that change state outside Keyware or run user content.
# They are legal bindings; the review card must call them out.
_REVIEW_ACTIONS = {
    "open_app": "opens a program",
    "open_path": "opens a file or folder",
    "open_url": "opens a web link",
    "type_text": "types text for you",
    "macro": "runs a multi-step macro",
    "lock_screen": "locks the PC",
}


def scrub_secrets(text: str) -> tuple[str, tuple[str, ...]]:
    """(scrubbed text, kinds found).  Values are never returned."""
    out = str(text or "")[:MAX_TEXT_CHARS]
    kinds: list[str] = []
    for kind, pattern in _SECRET_PATTERNS:
        def _sub(match, kind=kind):
            # Card pattern also matches long ordinary numbers; only
            # redact when the digit count really looks like a card.
            if kind == "card_number":
                digits = re.sub(r"\D", "", match.group(0))
                if not 13 <= len(digits) <= 19:
                    return match.group(0)
            if kind not in kinds:
                kinds.append(kind)
            return _REDACTED
        out = pattern.sub(_sub, out)
    return out, tuple(kinds)


@dataclass
class ProposalSet:
    """Validated proposals awaiting explicit user review.  Nothing in
    here is saved; `bindings` are candidates only."""
    source: str                      # "offline" | "ai"
    bindings: list[Binding] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    review_notes: list[str] = field(default_factory=list)
    scrubbed_kinds: tuple[str, ...] = ()
    scrubbed_text: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.bindings) and not self.errors

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "bindings": [b.to_dict() for b in self.bindings],
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "review_notes": list(self.review_notes),
            "scrubbed_kinds": list(self.scrubbed_kinds),
        }


def _review_notes(bindings: list[Binding]) -> list[str]:
    notes = []
    for b in bindings:
        kinds = {b.action.type}
        if b.tap_action is not None:
            kinds.add(b.tap_action.type)
        for kind in sorted(kinds & _REVIEW_ACTIONS.keys()):
            notes.append(f"{b.trigger_label} {_REVIEW_ACTIONS[kind]}"
                         " — check it before saving.")
        if getattr(b, "script", ""):
            notes.append(f"{b.trigger_label} runs a script"
                         " — read it before saving.")
    return notes


def _conflict_warnings(bindings: list[Binding],
                       config: Config | None) -> list[str]:
    """Conflicts the proposals would introduce, checked on a copy so
    the live config is never mutated by a preview."""
    if config is None or not bindings:
        return []
    trial = copy.deepcopy(config)
    before = {c.message for c in find_conflicts(trial)}
    profile = trial.active_profile
    profile.bindings = tuple(profile.bindings) + tuple(
        copy.deepcopy(bindings))
    return [c.message for c in find_conflicts(trial)
            if c.message not in before]


def _finish(source: str, bindings, errors, config,
            scrubbed_text: str, kinds) -> ProposalSet:
    bindings = list(bindings or [])
    errors = list(errors or [])
    if len(bindings) > MAX_PROPOSALS:
        bindings = bindings[:MAX_PROPOSALS]
        errors.append(f"Only the first {MAX_PROPOSALS} proposals are "
                      "shown; split the rest into another batch.")
    valid = []
    for b in bindings:
        problems = b.validate()
        if problems:
            errors.extend(problems)
        else:
            valid.append(b)
    warnings = _conflict_warnings(valid, config)
    if kinds:
        warnings.append("Possible secrets were redacted before "
                        "preview (" + ", ".join(kinds) + ").")
    return ProposalSet(
        source=source, bindings=valid, errors=errors,
        warnings=warnings, review_notes=_review_notes(valid),
        scrubbed_kinds=tuple(kinds), scrubbed_text=scrubbed_text)


def offline_propose(text: str, config: Config | None = None) -> ProposalSet:
    """Today's Text mode through the proposal boundary: scrub, parse
    offline, validate, conflict-check.  No network, no keys."""
    scrubbed, kinds = scrub_secrets(text)
    if not scrubbed.strip():
        return _finish("offline", [],
                       ["Type what the key should do, like "
                        "“F9 opens YouTube”."],
                       config, scrubbed, kinds)
    bindings, errors = parse_sentence_partial(scrubbed)
    return _finish("offline", bindings, errors, config, scrubbed, kinds)


def validate_ai_payload(payload, config: Config | None = None,
                        user_text: str = "") -> ProposalSet:
    """Validate a future AI provider's JSON payload.  Accepts a list
    of binding dicts or {"bindings": [...]}; anything else, unknown
    fields with dangerous shapes, and invalid bindings are errors,
    never silently repaired into a save.  Still saves nothing."""
    scrubbed, kinds = scrub_secrets(user_text)
    if isinstance(payload, dict):
        items = payload.get("bindings")
    else:
        items = payload
    if not isinstance(items, list) or not items:
        return _finish("ai", [], ["AI proposal had no bindings."],
                       config, scrubbed, kinds)
    bindings, errors = [], []
    allowed = {"keys", "action", "mode", "hold_ms", "tap_action",
               "leader_keys", "app", "enabled", "name"}
    for item in items[:MAX_PROPOSALS + 1]:
        if not isinstance(item, dict):
            errors.append("AI proposal entry was not an object.")
            continue
        unknown = set(item) - allowed
        if unknown:
            # Includes "script": a model can never propose a script;
            # scripting stays manual and settings-gated.
            errors.append("AI proposal had unsupported fields: "
                          + ", ".join(sorted(unknown)) + ".")
            continue
        try:
            binding = Binding.from_dict(item)
        except Exception:  # malformed shapes must not crash preview
            errors.append("AI proposal entry could not be read.")
            continue
        problem = _ai_binding_problem(binding)
        if problem:
            errors.append(problem)
        else:
            bindings.append(binding)
    return _finish("ai", bindings, errors, config, scrubbed, kinds)


# AI-only safety, stricter than the manual editor (ported from v1
# ai_binder): a model inventing local paths or launching shells is a
# footgun; the user can still add those by hand.
_BLOCKED_APPS = frozenset({
    "cmd", "powershell", "powershell_ise", "pwsh", "wscript",
    "cscript", "mshta", "rundll32", "regsvr32", "reg", "regedit",
    "bcdedit", "diskpart", "format", "shutdown", "schtasks", "sc",
    "net", "netsh", "taskkill", "wmic", "certutil", "bitsadmin",
    "msiexec", "vssadmin", "takeown", "icacls", "bash", "wsl", "sh",
    "curl", "wget", "ftp", "tftp", "msbuild", "installutil",
    "forfiles", "gpedit", "secpol", "wevtutil", "fsutil", "wt",
    "windowsterminal", "terminal", "ubuntu", "debian", "kali",
    "winget", "conhost",
})
_DANGEROUS_TEXT = re.compile(
    r"(powershell|pwsh|\bcmd(\.exe)?\s*/[ck]\b|\brm\s+-[rf]"
    r"|\bdel\s+/|\bformat\s+[a-z]:|\bshutdown\s+/"
    r"|\breg\s+(add|delete)\b|\bbcdedit\b|\bdiskpart\b"
    r"|invoke-(webrequest|expression|restmethod)|\biex\b"
    r"|\|\s*(sh|bash)\b|\bnet\s+user\b|\bcertutil\b|\bmshta\b"
    r"|\brundll32\b|\bvssadmin\b|\bschtasks\b|start-process"
    r"|set-executionpolicy|downloadstring)", re.I)


def _ai_action_problem(action) -> str:
    if action.type == "open_path":
        return "AI proposals cannot open local paths; add it by hand."
    target = (action.target or "").strip()
    text = action.text or ""
    for value in (target, text):
        if value and scrub_secrets(value)[1]:
            return "AI proposal contained a possible secret."
    if action.type == "open_url":
        if not target.lower().startswith("https://") or "@" in (
                target.split("/", 3)[2] if target.count("/") >= 2
                else ""):
            return "AI proposals may only open https links without credentials."
    if action.type == "open_app":
        leaf = re.split(r"[\\/]", target)[-1].lower()
        stem = leaf[:-4] if leaf.endswith(".exe") else leaf
        if stem in _BLOCKED_APPS:
            return f"AI proposals cannot launch {leaf}."
    if _DANGEROUS_TEXT.search(text):
        return "AI proposal text looks like a system command."
    for step in action.steps or ():
        if step.op == "app":
            leaf = re.split(r"[\\/]", step.target or step.text)[-1].lower()
            stem = leaf[:-4] if leaf.endswith(".exe") else leaf
            if stem in _BLOCKED_APPS:
                return f"AI proposals cannot launch {leaf}."
        if step.op == "url":
            url = (step.target or step.text or "").strip()
            if not url.lower().startswith("https://"):
                return "AI proposals may only open https links."
        if _DANGEROUS_TEXT.search(step.text or ""):
            return "AI proposal text looks like a system command."
    return ""


def _ai_binding_problem(binding: Binding) -> str:
    if binding.script:
        return "AI proposals cannot include scripts."
    problem = _ai_action_problem(binding.action)
    if problem:
        return problem
    if binding.tap_action is not None:
        return _ai_action_problem(binding.tap_action)
    return ""

"""2.10 audit: proposal boundary, greyscale assets, Store prep."""
import json
import re
from pathlib import Path

from keyware2.core.models import Binding, Action, Config, Profile
from keyware2.core.proposals import (
    offline_propose, scrub_secrets, validate_ai_payload)
from keyware2.core.updates import STORE_PRODUCT
from keyware2.platform.startup import STARTUP_TASK_ID

ROOT = Path(__file__).resolve().parents[2]


def test_offline_propose_review_notes_and_no_mutation():
    cfg = Config()
    before = cfg.to_dict()
    result = offline_propose("F9 opens YouTube", cfg)
    assert result.ok and len(result.bindings) == 1
    assert result.review_notes
    assert cfg.to_dict() == before


def test_scrub_secrets_never_returns_values():
    text, kinds = scrub_secrets(
        "sk-1234567890abcdefghij password=hunter2 "
        "4111 1111 1111 1111")
    assert "hunter2" not in text and "4111" not in text
    assert set(kinds) == {"api_key", "password", "card_number"}


def test_ai_payload_rejects_script_path_shell_and_http():
    cases = [
        {"keys": ["f9"], "script": "type hi",
         "action": {"type": "none"}},
        {"keys": ["f9"], "action": {"type": "open_path",
                                    "target": "C:/secret.txt"}},
        {"keys": ["f9"], "action": {"type": "open_app",
                                    "target": "powershell.exe"}},
        {"keys": ["f9"], "action": {"type": "open_url",
                                    "target": "http://example.com"}},
        {"keys": ["f9"], "action": {"type": "type_text",
                                    "text": "powershell -enc x"}},
    ]
    for item in cases:
        result = validate_ai_payload([item], Config())
        assert not result.bindings and result.errors, item


def test_ai_payload_accepts_https_and_flags_review():
    result = validate_ai_payload(
        [{"keys": ["f10"], "mode": "tap",
          "action": {"type": "open_url",
                     "target": "https://example.com"}}], Config())
    assert result.ok and result.review_notes


def test_conflict_warning_against_live_config():
    cfg = Config(profiles=(Profile(name="Global", bindings=(
        Binding(keys=("f9",), mode="double_tap",
                action=Action(type="lock_screen")),)),))
    result = offline_propose("F9 opens YouTube", cfg)
    assert any("double-tap" in w for w in result.warnings)


def test_logo_assets_are_pure_greyscale():
    svg = (ROOT / "keyware2/ui/assets/logo.svg").read_text()
    for hexcode in re.findall(r"#([0-9a-f]{6})", svg):
        assert hexcode[0:2] == hexcode[2:4] == hexcode[4:6]
    from PIL import Image
    for name in ("logo.png", "logo-dark.png"):
        im = Image.open(ROOT / "keyware2/ui/assets" / name).convert("RGBA")
        assert all(r == g == b for r, g, b, a in im.getdata() if a)


def test_store_prep_manifest_and_identity():
    manifest = (ROOT / "store2/AppxManifest.xml").read_text()
    assert f'TaskId="{STARTUP_TASK_ID}"' in manifest
    assert "@@VERSION@@" in manifest  # filled at pack time, not by hand
    identity = json.loads((ROOT / "store2/partner-identity.json").read_text())
    assert identity["store_id"].lower() == STORE_PRODUCT.lower()
    build = (ROOT / "store2/build_msix.ps1").read_text()
    assert "keyware2\\__init__.py" in build
    assert "engine\\__init__.py" not in build
    assert (ROOT / "store/Assets/Square44x44Logo.scale-100.png").exists()
    listing = (ROOT / "store2/STORE_LISTING.md").read_text()
    assert "fully offline" in listing

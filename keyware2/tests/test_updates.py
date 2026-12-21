"""Update check port (2.9): pure logic + injected fetcher, no network."""
import io
import json

from keyware2.core.updates import (
    DOWNLOAD_URL, GITHUB_LATEST, MAX_BODY_BYTES, STORE_URL,
    check_for_update, fetch_latest_version, is_newer, is_packaged,
    notice_for, parse_release_version, read_latest_body, version_tuple,
)


def fake_opener(body, seen=None):
    def opener(url, timeout):
        if seen is not None:
            seen.append((url, timeout))
        return io.BytesIO(body)
    return opener


def test_version_tuple():
    assert version_tuple("v2.9.0") == (2, 9, 0)
    assert version_tuple(" 2.9.0 ") == (2, 9, 0)
    assert version_tuple("2.9") is None
    assert version_tuple("2.9.0-beta") is None
    assert version_tuple("") is None
    assert version_tuple(None) is None


def test_is_newer():
    assert is_newer("2.9.0", "2.8.0")
    assert is_newer("3.0.0", "2.9.9")
    assert not is_newer("2.8.0", "2.8.0")
    assert not is_newer("2.7.9", "2.8.0")
    assert not is_newer("junk", "2.8.0")


def test_parse_release_version():
    assert parse_release_version({"tag_name": "v2.9.1"}) == "2.9.1"
    assert parse_release_version({"tag_name": "nightly"}) is None
    assert parse_release_version({}) is None
    assert parse_release_version(["v2.9.1"]) is None


def test_read_latest_body_rejects_junk():
    assert read_latest_body(b'{"tag_name": "v3.0.0"}') == "3.0.0"
    assert read_latest_body(b"not json") is None
    assert read_latest_body(b"") is None
    assert read_latest_body(None) is None


def test_notice_for_packaged_vs_portable():
    store = notice_for("2.8.0", "2.9.0", packaged=True)
    assert store.url == STORE_URL and store.latest == "2.9.0"
    web = notice_for("2.8.0", "2.9.0", packaged=False)
    assert web.url == DOWNLOAD_URL
    assert notice_for("2.8.0", "2.8.0") is None
    assert notice_for("2.8.0", "2.9.0", enabled=False) is None
    assert notice_for("2.8.0", None) is None


def test_is_packaged_windowsapps_only():
    assert is_packaged(r"C:\Program Files\WindowsApps\Keyware\Keyware.exe")
    assert not is_packaged(r"C:\Users\omar\Keyware\Keyware.exe")
    assert not is_packaged("")


def test_fetch_uses_constant_https_url_and_parses():
    seen = []
    body = json.dumps({"tag_name": "v2.9.0"}).encode()
    assert fetch_latest_version(opener=fake_opener(body, seen)) == "2.9.0"
    assert seen[0][0] == GITHUB_LATEST
    assert seen[0][0].startswith("https://")


def test_fetch_failure_is_silent():
    def boom(url, timeout):
        raise OSError("offline")
    assert fetch_latest_version(opener=boom) is None


def test_fetch_rejects_oversized_body():
    body = b'{"tag_name": "v9.9.9", "pad": "' + b"x" * MAX_BODY_BYTES + b'"}'
    assert fetch_latest_version(opener=fake_opener(body)) is None


def test_check_for_update_disabled_never_fetches():
    def boom(url, timeout):
        raise AssertionError("must not fetch when disabled")
    assert check_for_update("2.8.0", enabled=False, opener=boom) is None


def test_check_for_update_end_to_end():
    body = json.dumps({"tag_name": "v2.9.0"}).encode()
    notice = check_for_update("2.8.0", packaged=True,
                              opener=fake_opener(body))
    assert notice is not None and notice.url == STORE_URL
    same = check_for_update("2.9.0", packaged=False,
                            opener=fake_opener(body))
    assert same is None

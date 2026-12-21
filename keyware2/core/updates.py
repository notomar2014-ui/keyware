"""Quiet update check (ported from v1 engine/updates.py + assist).

Reads the latest GitHub release tag of notomar2014-ui/keyware and
compares it with the running version. Nothing is downloaded, nothing
is installed, and any failure (offline, rate limit, bad payload)
returns no notice. The network call is injectable so tests never
touch the network.
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass

GITHUB_LATEST = ("https://api.github.com/repos/notomar2014-ui/keyware"
                 "/releases/latest")
STORE_PRODUCT = "9ngdp5bl0105"
STORE_URL = f"ms-windows-store://pdp/?productid={STORE_PRODUCT}"
DOWNLOAD_URL = "https://keyware.site/#install"
MAX_BODY_BYTES = 256 * 1024
TIMEOUT_SECONDS = 5

_VERSION = re.compile(r"^\d+\.\d+\.\d+$")


@dataclass(frozen=True)
class UpdateNotice:
    current: str
    latest: str
    url: str
    packaged: bool


def version_tuple(text: str) -> tuple[int, int, int] | None:
    raw = (text or "").strip()
    if raw.lower().startswith("v"):
        raw = raw[1:]
    if not _VERSION.fullmatch(raw) or any(
            len(part) > 9 for part in raw.split(".")):
        return None  # >4300-digit parts crash int() (audit 2.10)
    major, minor, patch = raw.split(".")
    return int(major), int(minor), int(patch)


def parse_release_version(payload: object) -> str | None:
    if not isinstance(payload, dict):
        return None
    tag = str(payload.get("tag_name") or "").strip()
    if tag.lower().startswith("v"):
        tag = tag[1:]
    return tag if version_tuple(tag) else None


def is_newer(latest: str, current: str) -> bool:
    new, old = version_tuple(latest), version_tuple(current)
    return bool(new and old and new > old)


def read_latest_body(body: bytes) -> str | None:
    try:
        payload = json.loads(body[:MAX_BODY_BYTES].decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, AttributeError, TypeError):
        return None
    return parse_release_version(payload)


def is_packaged(executable: str | None = None) -> bool:
    """True when running as the Microsoft Store (MSIX) install.

    Store installs live under WindowsApps; a PyInstaller portable exe
    elsewhere gets the website download link instead. Detection only
    picks which update link to open — it never changes behaviour.
    """
    exe = executable if executable is not None else sys.executable
    # PureWindowsPath: backslash paths must split even when this code
    # is exercised by tests running on Linux.
    from pathlib import PureWindowsPath
    parts = {p.lower() for p in PureWindowsPath(exe or "").parts}
    return "windowsapps" in parts


def notice_for(current: str, latest: str | None, *, enabled: bool = True,
               packaged: bool = False) -> UpdateNotice | None:
    found = version_tuple(latest or "")
    if not enabled or found is None or not is_newer(latest or "", current):
        return None
    return UpdateNotice(
        current=current,
        latest=".".join(str(p) for p in found),
        url=STORE_URL if packaged else DOWNLOAD_URL,
        packaged=bool(packaged),
    )


def fetch_latest_version(opener=None, timeout: float = TIMEOUT_SECONDS,
                         current: str = "") -> str | None:
    """Latest release version string, or None on any failure.

    `opener(url, timeout)` must return a response with .read(n);
    defaults to urllib with a Keyware user agent. HTTPS only — the
    URL is a module constant, never user input.
    """
    if opener is None:
        from urllib.request import Request, urlopen

        def opener(url, timeout):  # noqa: F811 - default network path
            req = Request(url, headers={
                "User-Agent": f"Keyware/{current or '2'}",
                "Accept": "application/vnd.github+json",
            })
            return urlopen(req, timeout=timeout)

    try:
        with opener(GITHUB_LATEST, timeout) as resp:
            body = resp.read(MAX_BODY_BYTES + 1)
    except Exception:
        return None
    if not isinstance(body, (bytes, bytearray)) or len(body) > MAX_BODY_BYTES:
        return None
    return read_latest_body(bytes(body))


def check_for_update(current: str, *, enabled: bool = True,
                     packaged: bool | None = None,
                     opener=None) -> UpdateNotice | None:
    if not enabled:
        return None
    latest = fetch_latest_version(opener=opener, current=current)
    return notice_for(current, latest, enabled=True,
                      packaged=is_packaged() if packaged is None else packaged)

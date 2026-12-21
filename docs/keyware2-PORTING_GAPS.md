# Keyware 2 porting gaps — assessment (2.10.0)

v1 lives in `src/` (1.4.4, shipped, Store). Keyware 2 lives in
`keyware2/` + `main.py`. Three v1 features were not ported; status:

## 1. Update check — PORTED in 2.9.0
`keyware2/core/updates.py`: GitHub latest-release tag vs running
version, 5s timeout, 256KB body cap, HTTPS constant URL, silent on
any failure, nothing downloaded. Settings toggle restored (the
`check_updates` setting already existed but did nothing). Launch
check runs delayed + off-thread; toast with Update action opens the
Store page for MSIX installs (`WindowsApps` path) or
keyware.site/#install for portable. 11 tests, injected fetcher.

## 2. AI Text mode — proposal boundary built (2.10.0), live AI needs Omar decision
`keyware2/core/proposals.py`: offline Text mode now previews through
secret-scrubbing, validation, conflict warnings and review notes;
future AI payloads are validated stricter (no scripts/paths/shell
apps, https only). No network/keys/auto-save. Live provider still
needs the decisions below.
v1: `src/assist/ai_binder.py` (1,406 lines) + `secret_store.py`.
Multi-provider (key-prefix detection), proxy transport, proposal
validation against v1 models, key scrubbing. Keyware 2 Text mode is
the offline parser only (`core/parser.py`, 1,228 lines) — no keys,
no network, works everywhere.
Porting honestly requires decisions code cannot make:
- Which provider(s) / proxy endpoint, and who pays for calls?
- Key storage UX in 2.x UI (v1 secret_store is Windows DPAPI —
  portable, but needs a settings surface + consent copy).
- Privacy copy: user text leaves the machine; Store listing and
  in-app disclosure must say so.
- Proposal model mapping v1 Binding -> keyware2 Binding (modes,
  leader, wheel, scripts) with the same review-before-save gate.
Estimate once decided: ~1 focused pass + tests; the validation and
scrubbing logic is reusable, the transport/key UI is the work.
Until then offline Text mode is the safe default, not a stub.

## 3. Store (MSIX) — prep built (2.10.0), Windows packaging pass needed
`store/` at repo root: manifest, assets, identity copy, build/
bundle/validate retargeted to 2.x, packaged startup guard, listing
+ WINDOWS_CHECKLIST.md. Remaining is the Windows pass below.
v1: `src/store/` (AppxManifest, build_msix.ps1 220 lines,
validate_msix.py, listing assets, partner identity). Keyware 2
builds a PyInstaller portable exe only (`build.bat`); no MSIX
manifest points at the 2.x entry point, and validate_msix.py reads
the v1 version from `src/engine/__init__.py`.
2.9.0 does the runtime half: packaged-vs-portable detection and
Store update routing. Remaining packaging work (Windows machine):
- AppxManifest for the 2.x exe (full-trust, same product identity
  9ngdp5bl0105), assets from keyware2/ui/assets (black & white).
- build/validate scripts retargeted to keyware2/__init__.py version.
- Startup task + single-instance behaviour inside MSIX container
  (mutex scope, registry startup key is virtualised — needs the
  manifest startupTask extension instead).
- Store submission is Omar's account action; never automated here.

## Windows play-test checklist (unchanged blockers)
Quit v1 first (shared single-instance mutex). Then: hook remaps,
tray icon/menu/balloon, live UI both themes, wheel triggers,
scripting, update toast (set check_updates on; expect silence when
current, toast only if a newer GitHub release exists).

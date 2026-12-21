# Keyware 2.8.0 — Make your keys your own

New stable, modern-UI version of Keyware (Windows key/mouse remapper +
macros + per-app profiles, described in plain English). Built fresh in
`keyware2/` after reading the v1.4.4 repo; v1 source is kept untouched in
`src/` for reference. **Not pushed to GitHub** — Omar approves first.

## What's better

**UI**
- Sidebar layout (Bindings / Text mode / Profiles / Settings) in black &
  white to match the Keyware logo (shown in the sidebar), dark/light/system
  themes, big readable type.
- Search-first bindings list (Ctrl+K), binding cards with inline on/off,
  Edit/Delete, conflict banner, friendly empty states.
- Text mode with example chips and a review-before-save preview — nothing
  is ever auto-saved.
- Toasts instead of popups; Ctrl+N new binding.
- Settings that actually do something: Start with Windows (HKCU Run key,
  no admin), Start minimized (`--background`), and Show toasts are all
  wired up.

**Stability**
- Atomic config writes (temp + fsync + replace), 5 rotating backups,
  corrupt-config quarantine + automatic recovery, invalid configs refused.
- Pure, unit-tested trigger engine (tap/hold/double-tap/chord/leader);
  hook callback does no I/O, actions run on a bounded worker queue, one
  bad action can never kill the engine.
- Conflict detection (duplicates, panic/pause collisions, tap vs
  double-tap warnings) shown in the UI.
- Offline deterministic plain-English parser — no network, no AI key.
- v1 config migration on load/import.

**2.3.0 perfection pass**
- Tray icon (optional pystray, monochrome; closing hides to tray,
  `--background` starts hidden) and single-instance protection shared
  with v1 — quit v1 before testing v2 so the two never double-hook.
- Macro steps editor: one validated step per line
  (`key enter`, `combo ctrl+c`, `type hello`, `delay 250`,
  `click left`, `media volume_up`, `url …`, `app calc.exe`).
- Engine hardening: hold triggers swallow their key-down (hold Caps
  Lock does not toggle caps), swallowed keys always pair down/up,
  pause/panic drops half-finished gestures, several leader bindings
  can share one leader key, missed key-ups are forgotten.
- Parser understands leader sentences ("Caps Lock then Y opens
  YouTube"), hold durations, mouse triggers and named chords;
  typed text is never reinterpreted as an action.
- Status card tells the truth when remapping is not live; action
  failures show as toasts; Ctrl+Z undo; window size/position
  remembered; keyboard focus rings.

**Safety (kept from v1)**
- Unbound keys never swallowed; injected events ignored.
- Panic: Ctrl+Alt+Shift+Esc instantly disables. Pause: Ctrl+Alt+F12.
- No admin rights; hook never touches the network.
- Code-running file types refused for "open path".

**2.8.0 deep audit**
- Engine taps/leaders survive app/profile switches correctly and leader
  follow-ups no longer steal Ctrl/Alt/Win chords; conflict warnings match
  exact-modifier holds and flag unreachable pause/panic supersets;
  parser handles repeats, URL queries, "clicks left" and generic app
  scopes; URL/macro/script validation is shared and strict; corrupt
  configs and v1 migration fail safe instead of crashing or resetting.
- UI/platform: window geometry survives minimise/maximise, dialogs fit
  small screens, --background/start-minimized/registry stay in sync,
  tray close tells the user and cannot strand the window, hook start
  confirms before claiming Live, self-test works under `python -O`.

**2.7.0 overnight audit**
- Mouse-wheel triggers: `mouse_wheel_up`/`mouse_wheel_down` as tap
  (bare wheel) or chord (Ctrl+wheel); Text mode understands "mouse
  wheel up volume up". A notch is instant, never held, and unbound
  or paused scrolling passes through untouched.
- Hold triggers respect extra modifiers like taps/chords do
  (Ctrl+Shift+F9 no longer starts a Ctrl+F9 hold); accent colour is
  forced black & white whatever a config says; profile auto-activate
  apps and duplicate/empty binding ids validate; macro/pause combos
  keep spaces in key names ("control+caps lock"); "opens YouTube or
  Spotify" asks instead of inventing an app; leader follow-ups that
  are also bound warn in the conflict banner.

**2.6.0 deep audit**
- Leader sequences survive holding the leader key while thinking;
  taps fire while gaming/dragging (extra ordinary keys held no longer
  block, extra modifiers still do); left/right click triggers need a
  modifier so normal clicks keep working; a newer-version config is
  never silently overwritten; macro text round-trips losslessly;
  scripts gain else-if. See CHANGELOG.md for the full audit list.

## Run on Windows

```bat
run.bat
```
or manually: `py -3 -m pip install -r requirements.txt` then `py -3 main.py`

## Build the exe

```bat
build.bat
```
Runs tests + self-test, then PyInstaller → `dist\Keyware\Keyware.exe`
(with `keyware2\ui\assets` bundled via `--add-data`, so the exe shows
the logo).

## Test (any OS, headless)

```bash
python -m pytest keyware2/tests -q
python main.py --self-test
```
310 tests pass; self-test passes. Remapping itself needs Windows
(WH_KEYBOARD_LL/WH_MOUSE_LL + SendInput); on Linux/macOS the UI edits
bindings and the engine logic is fully tested, but no hook is installed.

## Honest gaps vs v1.4.4

Core parity (remap, chords, holds, double-taps, leaders, macros, media,
per-app profiles/scopes, Text mode, panic/pause, start-with-Windows,
tray, single instance, mouse-wheel triggers) is in, plus bounded
advanced scripting (Settings toggle). Not yet ported: Store-app
launcher resolution depth, update check, AI Text mode (needs
network/key).
Port those onto this stable core rather than
growing the v1 monolith (ui/app.py was 3,432 lines; v2 UI is one focused
module over a tested core).

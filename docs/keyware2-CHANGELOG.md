# Changelog

## 2.10.0 (deep audit + proposal boundary + Store prep, local build)
- Data-loss fixes: save/export refuse configs over the 5 MB load cap
  or with lone surrogates instead of writing a file that quarantines
  itself on next load; >4300-digit numbers in URLs, update tags and
  parser waits are refused, not crashes; parser input capped.
- Security: open-target protocols allowlisted (Office URI handlers
  etc. refused), NTFS ADS reverse form and UNC targets refused,
  installer/ClickOnce/library-ms/html/svg/pif extensions blocked;
  script typed-char (2000) and open-action (8) effect budgets;
  script UNC/shell-trailing-slash evasions closed.
- Engine: leader sequences clear on foreground-app switch (no
  cross-app fire); hold tap-action keeps script/name/app; action
  queue can never be unbounded; conflict hold check bucketed by
  exact keys; migration truncates profile names before dedupe.
- UI (black & white enforced deeper): monochrome CustomTkinter
  theme shipped (default blue leaked into switches/scrollbars/
  entries), logo PNG/SVG/ICO converted to pure greyscale; save
  OSError rolls back without un-pausing; destroyed-button guard;
  Undo works with toasts off and survives intervening toasts;
  global shortcuts no longer fire while typing; tray toggle inert
  in editing-only mode; stale Text-mode preview invalidates on edit;
  small-screen geometry clamps to the screen.
- AI Text proposal boundary (safe offline): core/proposals.py —
  secret scrubbing, validation, conflict warnings, review notes;
  Text mode previews through it. Future AI payloads validated
  stricter (no scripts, no local paths, no shell apps, https only,
  secrets rejected). No network, no keys, nothing auto-saves;
  provider/payer/consent decisions still Omar's.
- Store/MSIX prep: store/ manifest, assets, identity copy,
  build/bundle/validate scripts retargeted to 2.x onedir build,
  validator refuses config/secrets in package, packaged startup
  guard (manifest startupTask owns sign-in, no HKCU write in MSIX),
  listing/checklist drafts. Windows pack/play-test/submission remain.
- 335 tests pass; self-test passes normally and under `python -O`.
  Windows hook/tray/live UI still need Omar Windows play-test
  (quit v1 first). Not pushed.

## 2.9.0 (update check ported, local build)
- Update check ported from v1: quiet GitHub latest-release check on
  launch (delayed, off-thread, 5s timeout, silent offline, nothing
  downloaded). Settings toggle restored — `check_updates` existed
  but did nothing. Toast with Update action opens the Store page
  for MSIX installs (WindowsApps detection) or keyware.site for
  portable. Black-and-white UI unchanged.
- PORTING_GAPS.md: AI Text mode and Store/MSIX packaging assessed,
  not ported — AI needs provider/key/privacy decisions from Omar;
  MSIX needs a Windows packaging pass (manifest, startupTask,
  validate retarget). Runtime packaged detection done here.
- 321 tests pass (11 new update tests, injected fetcher, no
  network); self-test passes normally and under `python -O`.
  Windows hook/tray/live UI/update toast still need Omar Windows
  play-test (quit v1 first). Not pushed.

## 2.8.0 (deep audit + polish, local build)
- Core: pending/last taps keyed by key+binding+app+live profile;
  leader follow-ups reject Ctrl/Alt/Win chords; conflict warnings
  narrowed to exact hold+chord, unreachable pause/panic supersets
  warned, subset enumeration capped; parser repeats/URL queries/
  clicks-left/generic scopes fixed; shared strict URL validation;
  macro/script round-trips; settings clamps; store/migration fail
  safe on NaN/infinity schema, corrupt config, huge v1 delays.
- UI/platform: geometry remember only normal sane state, clamp
  validation, dialogs fit screen, --background/start-minimized/
  registry sync (written only after successful save), tray balloon
  + dead-backend detection, hook confirm-or-error + restart join,
  stuck-modifier tracker clear, self-test assert-free (`python -O`).
- 310 tests pass; self-test passes normally and under `python -O`.
  Windows hook/tray/live UI still need Omar Windows play-test
  (quit v1 first). Not pushed - GitHub only on Omar approval.

## 2.7.0 (overnight audit + mouse wheel, local build)
- Mouse-wheel triggers (the last listed v1 gap): mouse_wheel_up /
  mouse_wheel_down bind as tap (bare wheel) or chord (Ctrl+wheel);
  hold/double-tap/leader and sending a wheel key are refused with a
  clear message. Engine treats a notch as instant — never held, no
  down/up pairing, each notch fires once; unbound direction and
  paused scrolling pass through. Windows hook reads WM_MOUSEWHEEL
  delta (multi-notch capped at 5). Parser: "mouse wheel up volume
  up", "ctrl+mouse wheel down …". Editor hint lists the wheel keys.
- Engine: extra modifiers now block hold triggers exactly like
  tap/chord — Ctrl+Shift+F9 used to start (and swallow F9 for) a
  Ctrl+F9 hold; tick() re-checks modifiers before firing.
- Black & white enforced: any accent value in a config (red,
  magenta, purple…) normalises to #111111, and the dark background
  is pure grey (#0b0b0b); a test asserts every UI palette hex is
  R=G=B.
- Validation: profile auto-activate apps must be process names
  ("google chrome.exe" silently never matched); duplicate/empty
  binding ids and empty profile ids are config errors; open_url
  refuses backslash host tricks and non-numeric ports.
- Parsing: macro "combo control+caps lock", pause hotkey
  "ctrl+caps lock" and v1-migrated key strings keep spaces inside
  key names instead of splitting into caps+lock. Text mode "F9
  opens YouTube or Spotify" now asks which one instead of creating
  an app literally named "youtube or spotify".
- Conflicts: a leader follow-up key that also has its own binding
  warns that the sequence wins after the leader.
- 282 tests pass in the workspace (11 new regressions; 280 + 2
  skipped from the zip alone); self-test passes (adds a wheel
  check); real UI screenshots in files/preview-v27. Windows hook/tray/live UI and the
  new wheel hook still need Omar's Windows play-test (quit v1
  first — shared mutex). Not pushed.

## 2.6.0 (deep audit + polish, local build)
- Engine: leader timeout truly runs from release now — tick() used to
  prune a leader entry while its key was still held, silently undoing
  the 2.5 fix in the real hook (holding Caps Lock while thinking
  killed the sequence). A modifier press no longer cancels a leader
  sequence. Tap/chord/double-tap/leader now fire while an ordinary
  key or mouse button is held (W while gaming, dragging, fast-typing
  rollover); only extra modifiers block, since those distinguish F9
  from Shift+F9. A double-tap no longer pairs taps across apps.
  Editing a binding resets its hold clock instead of inheriting the
  old trigger's.
- Safety: left/right click triggers need a modifier again (v1 rule —
  a bare mouse_left binding swallowed every normal click; Ctrl+click
  still works, middle/X1/X2 unaffected). App scopes must be process
  names ("Google Chrome" silently never matched). ms-msdt:/search-ms:/
  ms-officecmd: protocol targets refused. Long type_text is
  cancellable in chunks, so panic stops it mid-type.
- Config: a config from a newer Keyware is no longer quarantined and
  silently overwritten with defaults — it stays put, the UI says to
  update, and any later save preserves a copy first. JSON infinity
  values (1e999) fall back to defaults instead of quarantining the
  whole config. Window-geometry saves no longer rotate backups (five
  window drags pushed every real backup out). Stale temp files from
  crashed saves are cleaned. v1 migration parking now clears an
  invalid app scope instead of refusing the whole import.
- Parser: "opens YouTube then types don't panic" types the words
  (negation check no longer eats typed sequence segments); swap a key
  with itself / remap a key to itself are clear errors; "volume up 3"
  repeats; unit-less waits ask for a unit.
- Macro/script: macro type text round-trips losslessly through the
  editor (quoted escapes for spaces/quotes/newlines), tab separators
  work, unknown steps show as comments instead of vanishing. Scripts
  gain else-if chains, click x1/x2, and tab separators.
- Models: actions/steps canonicalise however they were built (editor
  "control+caps lock" works, duplicate combo keys press once).
- Windows platform: stuck-key poll checks both left/right modifier
  variants (holding R-Shift no longer reads as Shift-up mid-chord);
  nav/arrow keys send with the extended-key flag; typed newlines/tabs
  go as real Enter/Tab keys; LockWorkStation failure surfaces as an
  error toast. Start-with-Windows registry entry syncs on launch
  (default-on first run never wrote it; moved folders update).
- UI (still black & white): imported/undone theme + pause hotkey apply
  immediately; profile editor validates auto-activate process names
  and cross-profile clashes; binding cards mark scripted bindings;
  search matches leader keys, tap actions and "script"; foreground
  profile label clears when no app is in front.
- Conflicts: tap-subset warning now describes the real order-dependent
  behaviour; hold-vs-chord overlap (both fire) finally warns.
- 271 tests pass in the workspace (38 new regressions; 269 + 2
  skipped from the zip alone); self-test
  passes; real UI screenshots in files/preview-v26. Windows
  hook/tray/live UI still need Omar's Windows play-test (quit v1
  first — shared mutex).

## 2.5.0 (overnight polish/audit, local build)
- Engine pairing invariant: a key-up is swallowed only when its
  key-down was. Fixes stuck modifiers (chord Ctrl autorepeat ate the
  Ctrl release), hold-chord modifier releases, and keys pressed while
  Keyware was off being swallowed on release after re-enable.
  Autorepeats of a passed-through key now pass through too.
- Tap + double-tap on one key: only the double fires, regardless of
  which binding was created first (the tap used to also fire when
  double-tap was listed first).
- A modifier no longer completes a chord/hold: pressing K (it types)
  then Ctrl does not fire Ctrl+K or hide the Ctrl press. Leader
  timeout now runs from releasing the leader key and refreshes per
  matched step, so holding Caps Lock while thinking still works.
- Parser: "in Chrome, F9 opens YouTube and F10 locks" splits into two
  scoped bindings (was one wrong multi-target binding); trailing
  scope works on swap/remap/turn-off ("swap caps lock and esc in
  Chrome"); "F9 and F9 …" dedupes; "press ctrl+alt+delete" is refused
  with the reason (Windows reserves it; no app can send it — same for
  macro/script combos).
- Safety/validation: open targets refuse javascript:/vbscript:/data:/
  file: schemes, control characters, and app arguments
  ("cmd.exe /c calc" — ShellExecute takes a file, not a command
  line); script path refuses NTFS streams ("C:\notes.txt:stream");
  pause hotkey must be modifiers + one ordinary key (a lone Ctrl or
  Ctrl+Alt+Delete hand-edit resets to Ctrl+Alt+F12; "ctrl+alt+f12"
  string form now parses).
- Config: UTF-8 BOM files (Notepad-saved) load/import instead of
  being quarantined; a junk macro step validates with an error
  instead of crashing the load.
- UI (still black & white): profiles can finally be edited properly —
  name plus auto-activate apps (previously import/hand-edit only);
  pause hotkey is editable in Settings; remembered window position
  is clamped on-screen (disconnected-monitor safe); action-error
  toasts keep working past the 50-error cap; a failed proposal save
  re-enables its button; save rollback re-syncs the engine; search
  also matches target/text/script.
- Windows platform: second launch reveals a tray-hidden window via
  the shared v1 activate event (ShowWindow alone cannot un-withdraw
  Tk), window-title match no longer grabs browser tabs, 64-bit-safe
  handle signatures, a refused mouse hook warns instead of silently
  killing mouse triggers (and is unhooked if the keyboard hook
  fails), stuck-key poll no longer force-releases the Copilot key.
- Packaging: the two tests needing the v1 reference source now skip
  cleanly from the shipped zip (build.bat runs the suite there; it
  used to fail). 233 tests pass in the workspace (43 new
  regressions; 231 + 2 skipped from the zip alone); self-test passes; real UI
  screenshots in files/preview-v25. Windows hook/tray/live UI still
  need Omar's Windows play-test (quit v1 first — shared mutex).

## 2.4.0 (scripting + audit pass, local build)
- Advanced scripting ported safely from v1 (Settings toggle, off by
  default): bounded if app/profile/mod, repeat, variables, type/key/
  combo/click/url/app/path/media/wait/lock/screenshot/stop/do.
  No shell/command/script files; compile-validated on save/load;
  runs on worker, pause/panic/UI-off cancels.
- Audit P1 fixes: Global bindings work in auto-profile apps
  (overlay, scoped wins), panic/pause work with extra keys held,
  UI off resets gestures, queued actions/macros cancel on panic,
  trigger-shape validation, profile/binding caps.
- Real v1 config migration (targets, process_names, leader, script,
  settings incl. disabled stays disabled).
- Text mode offline upgrades: newline/bullet batches, partial
  results, shared triggers, multi-target, sequences to macros,
  counts, remap/swap, shortcuts, search, aliases; negation and
  silent-wrong phrasings now error instead of guessing.
- 190 tests pass; self-test passes. Black & white UI kept.
  Windows hook/tray/script live behaviour needs Omar play-test.

## 2.3.0 (perfection pass, local build)
- Engine: hold bindings now swallow the completing key-down (a hold
  Caps Lock no longer toggles caps) and a tap action can no longer
  fire when only part of a hold chord was pressed; every swallowed
  key-down now pairs with its repeats and key-up (leader follow-up
  keys no longer leak autorepeat); pausing/panicking drops pending
  taps, leader sequences and holds so nothing stale fires on resume;
  tap vs double-tap deferral works across app scopes; several leader
  bindings can share one leader key (the sequence typed picks the
  winner); callback exceptions are contained; the action worker's
  error list is bounded; the hook forgets keys whose key-up was
  missed across the secure desktop (GetAsyncKeyState poll).
- Parser: earliest trigger in the clause wins ("F9 types caps lock"
  types, "F9 opens YouTube, F10 ..." splits on the comma); typed text
  is never reinterpreted ("types volume up" types); named chord tails
  (ctrl+space, ctrl+alt+delete), mouse triggers ("mouse x1 ..."),
  numpad/punctuation/arrow keys, "make/bind F9 to ...", bare "lock",
  "pause music", more app scopes ("in code"), leader sentences
  ("Caps Lock then Y opens YouTube") and hold durations
  ("hold F10 for 2 seconds ...").
- Config/models: hand-edited "false" strings coerce to False; an
  unknown/panic pause hotkey resets to Ctrl+Alt+F12 instead of
  silently never working; app scopes given as full paths normalise
  to the process name; blocked-extension disguises (NTFS stream
  "run.bat:stream", trailing slash/quote) refused; URL host
  validation; typed-text and total macro-delay caps; junk profile/
  binding entries skipped instead of invalidating everything;
  binding ids unique across all profiles; duplicate profile names
  refused; window size/position remembered. Store: a config from a
  newer Keyware is refused with a clear message instead of being
  mangled; corrupt main file no longer pollutes the backups on the
  next save; 5 MB size cap; v1 action_type target/text merged.
- Actions: the `cmd /c start` fallback is gone (an imported target
  with & or quotes stays inert data); bare app names resolve via
  PATH and the Windows App Paths registry. Macro "app calc.exe"
  steps are allowed like Open app; mouse/Copilot keys are refused
  in send-combos with a clear error.
- New: macro steps editor — one validated step per line
  (key/combo/type/delay/click/media/url/app), the safe offline
  slice of v1 scripting; no shell, no loops, no network.
- New: optional tray icon (pystray, monochrome logo, dimmed while
  paused; Show / Turn ON-OFF / Quit). With a tray, closing the
  window hides it and --background starts hidden; without pystray
  behaviour is unchanged. Single instance per Windows session
  (mutex shared with v1 so the two never double-hook; a second
  launch reveals the running window — quit v1 before testing v2).
  Window/exe icon is the keyboard logo (keyware.ico).
- UI (still black & white): status card tells the truth when the
  hook is off ("Editing only", power switch disabled) and shows the
  pause chord + live auto-profile; action failures surface as
  toasts instead of vanishing; Ctrl+Z undoes delete/import;
  Profiles/Settings/Text-preview scroll; Ctrl+1-4 on the current
  page no longer wipes scroll/focus; disabled bindings dim;
  search matches mode/action/keys; editor uses human action labels,
  warns before saving a duplicate trigger, and preserves spaces in
  typed text; visible keyboard focus rings; toggle/delete keep
  keyboard focus sensible.
- 70 tests (18 new) + self-test + Xvfb UI smoke pass. Preview
  renders in files/preview-v23/ are real screenshots of the app
  under Xvfb (Linux fonts; Windows hook/tray/UI still needs Omar's
  play-test).

## 2.2.1 (polish pass, local build)
- Crash fix: opening Profiles died on a duplicate `height` argument,
  and binding cards were 220px tall (childless CTkFrame defaults to
  200px) — both found by a headless Xvfb UI smoke test / real
  screenshots, now part of the pass.
- Engine: app-scoped binding now wins alone (global twin no longer
  also fires); exact duplicates fire once; tap+chord collide in
  conflict detection; editing while paused no longer un-pauses;
  leader keys are an ordered sequence (wrong key cancels); two holds
  sharing a first key both fire; deferred tap cannot be lost between
  ticks; Copilot-key burst (Win+Shift+F23) folds into `copilot`.
- Keys: mouse X1/X2, numpad and punctuation keys added to the hook;
  left/right modifier variants collapse so releasing one Ctrl while
  the other is held no longer breaks chords; typing handles emoji
  (UTF-16 units); unknown keys in combos/macros are rejected instead
  of silently doing nothing; blocked code-file extensions cannot be
  bypassed with trailing space/dot, macro app steps, or Open app.
- Config: malformed fields coerced instead of quarantining the whole
  config; duplicate binding/profile ids regenerated; load prefers a
  valid backup over an invalid main file; atomic export; friendly
  import errors; bare app scope "Chrome" normalises to chrome.exe;
  leftover purple accent default removed/migrated to black.
- UI (still black & white): inverted logo for dark theme; undo toast
  for delete binding/profile and import; save failures roll back to
  the last saved config; pause/panic hotkeys sync into the status
  card; conflict banner shows warnings too; search empty state says
  "No matches" with Clear search; debounced search; Ctrl+K/F, Ctrl+N,
  Ctrl+1-4, Esc; Text mode warns on already-bound triggers and cannot
  double-save; Settings gains Import/Export, dividers, shortcuts and
  version footer; editor greys out unused fields, per-action target
  hints, Cancel/Esc/Ctrl+Enter, bulleted errors; rename dialog
  select-all + Cancel. Parser: quoted typed text may contain "and",
  "does nothing" and "Copilot key" understood, clearer errors.
- 52 tests (16 new) + self-test + Xvfb UI smoke pass. Preview renders
  in files/preview-v221/ are real screenshots of the app under Xvfb
  (Linux fonts; Windows hook/UI still needs Omar's play-test).

## 2.2.0 (black & white, local build)
- Recoloured to monochrome black/white to match the Keyware logo
  (Omar: no purple). Violet accent and teal live/success removed;
  accent inverts per theme (black on light, white on dark), keycaps
  are black-on-white / white-on-black, toggles and pills grayscale.
- Real logo wired in: black/white keyboard asset copied from the
  site assets to keyware2/ui/assets/logo.png (+ logo.svg), shown in
  the sidebar instead of the coloured tile + glyph (glyph fallback
  if the image cannot load).
- Core unchanged from 2.1.0. Preview renders in files/preview-v22/.

## 2.1.0 (UI redesign, local build)
- New design system: violet + teal palette, Segoe UI type scale,
  eyebrow headers, bordered cards with hover, keycap trigger chips,
  accent bar on active bindings, stats pills, profile avatars,
  grouped settings card with descriptions.
- Sidebar: logo tile, icon nav, Live/Paused status card with panic
  chord; page slide-in animation; teal toggles throughout.
- Text mode: larger input, pill example chips, keycap -> action
  preview cards. Empty state card. Editor buttons restyled.
- Core unchanged from 2.0.1; 36/36 tests + self-test pass.
- Preview renders in files/preview-v21/ (mock renders matching the
  implemented layout; live UI needs Windows play-test).

## 2.0.1 (audit fixes, local build)
- Fixed hold + tap_action double-firing on release.
- Fixed key autorepeat refiring tap/double-tap/leader bindings and
  re-toggling the pause chord while held.
- Fixed parser: "F6 press ctrl+c" now binds F6 to press Ctrl+C
  (earliest trigger wins; chord in the action is no longer eaten).
- Email example chip now types a visible example address; chips wrap.
- Settings: Start with Windows wired (HKCU Run key, no admin),
  Start minimized wired with --background, Show toasts wired;
  update-check toggle removed (it did nothing).
- Binding editor: leader mode, leader keys, hold time, tap action,
  name and enabled state preserved/editable; macro steps preserved.
- Profiles can be renamed and deleted (last profile protected,
  duplicate names refused).
- v1 migration handles top-level bindings; search trace registered once.
- Regression tests added for every audit bug.

## 2.0.0 (unreleased, local build)
- Fresh stable core: pure trigger engine, atomic config store with
  backups/recovery, conflict detection, offline plain-English parser.
- Modern sidebar UI: search, binding cards, Text mode review, profiles,
  settings, dark/light/system themes, toasts, keyboard shortcuts.
- Windows hook via ctypes (keyboard + mouse), SendInput backends,
  per-app profile auto-activation, panic/pause chords.
- 27 headless tests + `--self-test`. Not pushed; awaiting Omar approval
  and Windows play-test.

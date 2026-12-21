# Keyware 2 Store/MSIX — Windows checklist

Prep done on Linux: manifest template, assets, build/bundle/validate
scripts retargeted to `keyware2/__init__.py` + PyInstaller onedir
(`dist\Keyware\Keyware.exe` + `_internal`), packaged startup guard
(manifest `KeywareStartup` task owns sign-in launch; no HKCU Run
write inside MSIX), validator refuses config/secrets in package.

On a Windows machine (Omar / CI), in order:

1. Quit v1 first (shared single-instance mutex).
2. `build.bat` — tests, self-test, PyInstaller onedir build.
3. Prototype pack (must not upload):
   `store2\build_msix.ps1 -Prototype -Architecture x64 -SkipExeBuild`
   then arm64 on an ARM64 machine/runner.
4. Install prototype, play-test: hook remaps, tray, wheel triggers,
   scripting, update toast, startup task at sign-in, single-instance
   vs portable copy (double-hook check), appExecutionAlias.
5. Real identity pack with Partner Center values (verify in Partner
   Center first; `store2/partner-identity.json` is the copied v1 file):
   `store2\build_msix.ps1 -Architecture x64 -SkipExeBuild -IdentityName … -Publisher … -PublisherDisplayName … -DisplayName …`
6. `store2\bundle_msix.ps1 -InputDir dist\msix -OutDir dist\upload`
7. WACK, screenshot recapture (black & white UI, both themes).
8. Omar submits in Partner Center. Never automated. Store re-signs;
   packages stay unsigned here.

Open decisions: same-identity upgrade 1.4.4 → 2.x, keep arm64,
packaged startup always `--background` (minimised), support contact.

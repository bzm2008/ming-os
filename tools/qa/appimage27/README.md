# AppImage 27 offline VM lifecycle fixture

This probe must run as an ordinary user in an isolated Debian/Ming OS guest.
It creates its own temporary home and application state, downloads nothing, and
uses the candidate `/usr/local/bin/ming-appimage-installer` already in the guest.

Guest QA tools required: a C compiler (`cc`), `squashfs-tools` (`mksquashfs` and
`unsquashfs`), `gio`, and Python 3. The production installer itself uses only
Python's standard library. The test requires no AppImageTool or external binaries
and must never be run as root. If these QA tools are unavailable, report the missing
dependency without substituting a fake launch result.

```sh
python3 tools/qa/appimage27/guest.py --output /tmp/appimage27-evidence.json
```

The probe compiles the original `runtime.c` locally and appends a real SquashFS
containing a harmless `AppRun`. The generated ELF has Type-2 magic; the runtime
intentionally extracts its own SquashFS via `unsquashfs` and records only synthetic
launch arguments. This validates on-disk structure, real Linux execution and
Ming's launcher integration. It does not establish compatibility of the upstream
AppImage FUSE runtime or all third-party AppImages. A FUSE device can determine the
launch flag; this particular synthetic runtime always extracts the filesystem.

The filesystem offset follows the ELF boundary used by the [AppImage Type-2
runtime](https://github.com/AppImage/type2-runtime/blob/main/src/runtime/runtime.c),
including ELF layouts where the final section data extends past the section table.

Checks include read-only preview, explicit digest confirmation, rejection of a
changed file, an ELF header-only imitation and wrong architecture, actual copy
with readback, correct desktop entry (`gio launch`) and CLI reopen, literal
arguments, explicit upgrade with an unchanged launcher ID, repeat desktop launch
of the new version, user data preservation and removal. Evidence is written only
after every required check succeeds, and the script refuses to overwrite evidence.

The macOS unit checks are intentionally non-executing:

```sh
python3 -m unittest discover -s tests -p test_appimage_installer.py -v
python3 -m unittest discover -s tests -p test_firefox_app_chain.py -v
```

## CLI used by the package center

```sh
ming-appimage-installer inspect -- /path/to/file.AppImage
ming-appimage-installer install --sha256 EXPECTED_DIGEST -- /path/to/file.AppImage
ming-appimage-installer list
ming-appimage-installer upgrade --sha256 EXPECTED_DIGEST -- APP_ID /path/to/new.AppImage
ming-appimage-installer remove APP_ID
```

Each operation writes a single JSON object and exits 0 for success, 2 for a
validation/action failure or 3 for denied root use. Preview is read-only and
reports `publisher_verified: false`; a digest identifies approved bytes but is
not a publisher signature. The center must show this trust status and ask the
user before installing/upgrading or removing. After successful changes it refreshes
Ming's launcher catalogs. Desktop entries use a stable managed ID and invoke
`ming-appimage-installer run APP_ID` in the normal user session. Execution is only
possible after a deliberate launch, and it runs with ordinary user privileges.
The runtime itself is third-party code, so later execution does not constitute a
sandbox. No application configuration is deleted on removal. An old bare filename
CLI invocation now previews only, so callers have to use the explicit actions.

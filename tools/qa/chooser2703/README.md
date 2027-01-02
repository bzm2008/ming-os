# Offline package chooser (Xvfb)

Run this source-level check on a disposable Linux environment as an ordinary
user in a network namespace with no external interfaces, with an independent
Xvfb display and D-Bus session. Do not run it on an installed system desktop.
The probe refuses root, a non-Xvfb display, and network interfaces other than
loopback. The output directory must be new or empty and writable by that user.

Debian 13 dependencies: `python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-pytest
minisign jq xvfb xauth dbus-x11 imagemagick fonts-noto-cjk genisoimage`.
From the repository root, inside the offline namespace and with a writable
fixture environment:

```sh
MING_DISPOSABLE_X11=1 timeout 90 xvfb-run -a -s '-screen 0 1440x1050x24' \
  dbus-run-session -- /usr/bin/python3 -B tools/qa/chooser2703/probe.py /tmp/chooser-evidence
```

The test uses the real Settings update page and `Gtk.FileChooserNative` in its
local GTK implementation, selects files through the visible GTK dialog's
`set_file` API, then activates its real Accept or Cancel button. It uses a
fresh, disposable Minisign key and the generated `ming-update` Bash CLI with
only temporary trust, version and staging paths substituted. The CLI is
restricted to its unprivileged `offline-scan --json` dispatcher. A thin
adapter records the actual subprocess result and passes it into the Settings
callback. The two idle online/offline state reads return an empty test status;
any privileged capture request or other UI command fails the check.

Covered cases: cancel chooser without scanning; signed package in a Chinese
path containing spaces enables the installation control; opening the real
installation confirmation exposes its default Cancel response and the exact
bundle hash prefix; cancelling never requests authorization; payload and
signed metadata tampering and an actual synthetic non-bootable ISO renamed
`.ming-ota` refuse staging. The same plain ISO with its `.iso` extension is
rejected directly by the CLI (the native chooser itself filters `.ming-ota`).
Original file bytes and the empty staging directory are asserted at the end.
No system slot, updater installation action, device or live account is used.

Evidence is `result.json` and real X11 PNG screenshots of the chooser,
verification results, and confirmation. The temporary fixture and signing
key are automatically deleted. This test does not cover installed-image
integration or real update writes, which require separate disposable VM tests.

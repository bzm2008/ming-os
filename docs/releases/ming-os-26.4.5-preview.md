# Ming OS 26.4.5 preview

## Identity and trust

- Display/release name: **Ming OS 26.4.5 preview** (system ISO, not the Ming Tea app).
- Installed version: `26.4.5-preview.1`; build suffix: `preview1`.
- Build ID: `2645-preview1-<source-commit-12>-<UTC timestamp>`.
- The ISO, installed `/etc/ming-version`, `/etc/ming-os-build.json`, and external
  `*.build.json` receipt must identify the same source/version.
- Existing OTA and official-catalog Minisign keys were recovered and their
  possession verified locally against the checked-in public keys. No key
  rotation is required. Private keys and passphrases must never enter the
  repository, an ISO, CI variables, artifacts, or logs.
- OTA public-key SHA256:
  `a6b66e6d1c7891479ac30e9ef79691a7b036f122421941b966c8295ddf91798a`.
- Official-catalog public-key SHA256:
  `624b170440d8819398594b2eb83cdebe410aa4376bc6c2760f84c7769adc0976`.

## Build and publication boundary

`.github/workflows/ming-os-preview-iso.yml` builds the exact checkout in Debian
13. Its default is the **release** build profile. Xiahai is not preinstalled,
as requested; its vendor package is not a required release input. The release
profile still requires a nonempty, signed official catalog and pinned public
trust inputs, and fails when they are missing or invalid. An explicitly selected
`fast-test` build is internal-only and records `release_eligible=false`.

The official-catalog generator emits exactly the canonical UTF-8 bytes verified
by the runtime provider (without a trailing newline). The catalog signature is
verified with the real provider before use, not merely against the raw file.
The legacy 40-hex `public_key_fingerprint` metadata is the public-key file's
SHA1 identifier, not an OpenPGP fingerprint; the trust anchor is the independently
pinned SHA256 above.

Actions builds with public trust inputs only. Final artifact verification and
signing are performed locally. A successful Actions upload is not a published
OTA update, and a signed checksum is not an installation/rollback test.

## Future OTA

The preview continues to check the `stable` channel, so a later signed stable
`26.4.5` or newer can be offered without changing the client. Do not put this
preview on the stable discovery channel. Later previews require an explicit
preview-channel policy/publication; version comparison alone does not publish
an update.

The new release line must accept strictly forward versions, reject replay and
downgrades, and retain the older 26.4.1 compatibility contract separately.
Downloads remain **R2 → Gitee → GitHub**; only URLs and hashes authenticated by
the signed discovery document are used. Metadata discovery remains Gitee →
GitHub → production API. TLS, full SHA256/size checks, layout validation, and
A/B transaction checks remain mandatory.

For automatic A/B staging, install with the managed A/B layout. A legacy/single
root installation must not be declared A/B-ready: its supported path may require
ISO-based installation with a verified home backup. New source support does not
prove any particular existing installation can update.

## Acceptance still required

- Independently download and hash the final ISO and inspect its embedded key,
  version, source commit, and build receipt.
- Live boot and graphical installation, then cold boot without the ISO.
- Signed forward OTA on managed A/B storage; data preservation, successful boot,
  commit of the new slot, and failed-boot rollback.
- Provision and anonymously verify the actual R2 object and declared Gitee /
  GitHub parts before advancing any signed stable channel.

Do not reuse an older QA ISO under the new version name.

## Integration scope

- Forward-ported PR #22's installer receipt loading, native Dock verification,
  UEFI mount handling, final GRUB validation, and bounded identity writes.
- Forward-ported PR #20's calculator/files changes, PR #21's desktop/taskbar and
  deferred optional services, and PR #18's recorder workbench, portal fallback,
  and real-frame VFR capture. Existing newer recorder/OTA timer fixes are kept.
- Integrated PR #24's Debian 13 CI (also covering PR #23's equivalent CI work),
  with the preview/development targets and real Minisign test dependencies.
- PR #19 is **not blindly merged**: its account/session protocol predates the
  current `/account-state` broker and `account_generation` implementation.
  Current settings already use `ming_sca_settings.py`; replacing that stack
  would regress the newer account integration. Any remaining feature needs a
  separate forward-port, not replacement by the older branch.

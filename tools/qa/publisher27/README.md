# Ming Store verified publisher pilot

This lane reviews 29 distinct GUI products from the public
[Flathub AppStream API](https://flathub.org/api/v2/appstream).
The list prioritizes useful Chinese desktop tasks such as preparing PDFs,
compressing registration photos, studying, Markdown notes and plotting
experimental results. It makes no market share or domestic publisher claims.
[Flathub verification](https://docs.flathub.org/docs/for-users/verification)
confirms developer identity or an approved publisher. It does not imply
publisher-operated builds, independent software safety review, license
clearance for redistribution or operation from a particular network.
No Flatpak binary, mirror or third-party code is redistributed here.

## Evidence and duplicate review

[selection.tsv](selection.tsv) records the use case. [review.json](review.json)
stores per-application official API URL, response SHA256, verification method,
identity and observed AppStream version as of 2026-12-29. The generated
[catalog](../../../apps/ming-compat/publisher_catalog27.py) adds upstream home
page, license, runtime and public verification link. All observed entries were
verified, free-license, non-EOL, x86_64 stable desktop applications. None count
as a tested lifecycle on this evidence.

Reviewed C04 840c035ac465630abb3e45ed395cd2292239c8bb and the 18a3ae8f tree
including all six static catalog files and featured aliases, the exact 1,398
installed package readback, 1,843 DEP-11 packages and their source names, all
188 extra Debian candidates, 17 separately reviewed vendor projects and 999
Spark listings in 12 categories. Names, known aliases, upstream sites and
package IDs were normalized. Overlapping brands such as Koodo Reader, Pinta,
Resources, Foliate and PDF Arranger were excluded. As new catalogs ship,
recheck aliases and upstream URLs alongside the automated intersection.
Dynamic listing identity does not prove channel availability.

From the repository root, with the two release evidence paths supplied:

```sh
python3 tools/qa/publisher27/audit.py --installed "$C04_INSTALLED_JSON" --dynamic "$DEP11_DYNAMIC_JSON"
python3 -m unittest discover -s tests -p 'test_publisher27.py'
python3 -m unittest discover -s tests -p 'test_flatpak27.py'
```

The audit reads only bounded HTTPS metadata with no redirects. The historical
Git commit must be present. A changed Spark listing needs fresh review.
Use --write only after reviewing the new selection, publisher and metadata
diffs. No CI or public download is triggered by editing this review.

## Store adapter and trust boundaries

The installed modules are siblings in /usr/local/lib/ming-os/ming-compat.
The Store can read publisher27.catalog() without network access and embed
publisher_ui27.widget(app_id, on_change) as a GTK 4 details pane. The callback
takes no arguments. Never expose the private plan as an external action or
accept it from a link. Keep the confirmation pane inside the trusted Store.

* Opening the pane does not contact Flathub. A user-initiated check may
  identify one matching signed personal remote. Ambiguous, disabled,
  misdirected or unverified configurations stop. Without an existing remote,
  an explicit, separate action adds ming-flathub to this user only. The
  [official public descriptor](https://dl.flathub.org/repo/flathub.flatpakrepo)
  must contain the literal repository URL and fixed SHA256 of the complete
  2,844-byte public key export. No descriptor data is imported automatically.
  The personal remote is visible to other Flatpak tools and remains after
  removing an app. It is excluded from general dependency resolution.
* The remote must verify the summary and commits and have one trusted primary
  fingerprint 6E5C05D979C76DAF93C081354184DD4D907A7CAE. No custom key path,
  content URL, authenticator or proxy override is accepted. API and key
  requests reject HTTP redirects. Flatpak handles repository transport,
  signed metadata and any repository CDN redirects. Source URL and key are
  rechecked on the transaction, including before authentication. The pilot
  further confines outbound TLS to flathub.org and dl.flathub.org. No claim
  is made of an OS-wide network allowlist in production.
* An unavailable runtime has its own plan. It must match the reviewed
  application branch and architecture. Full declared metadata, commits,
  download and installation sizes are presented before approval. Only one
  exact transaction is allowed. No automatic related packages, rebase,
  authentication, unknown dependencies or system installs. Existing personal
  runtimes from another remote and system-only runtimes are left untouched.
  A shared runtime can remain installed if the app is cancelled or fails.
  Extension, locale and hardware-acceleration requirements need testing.
* The reviewed application requires a further explicit approval. A new
  release that changes publisher, license or runtime requires catalog review.
  Updating uses the identical channel and an exact old commit guard. A
  removed or unverified entry cannot be newly installed through this path.
  The existing compatibility center remains independent and can manage other
  trusted user sources; this pane does not change its policies. Existing
  Flatpak overrides and portal permissions continue to apply.
* No automatic launch, cleanup or data deletion. Updates to shared runtimes
  and changing a personal source are independent maintenance operations.
  Confirm the app works before reporting availability. Record any limitations
  such as missing translations, upload or online account requirements.

## Bounded privileged fixture

Only the coordinator changes tools/qa/publisher27/request on the designated
release branch. The hosted workflow runs an isolated RAM-only Debian 13
x86_64 guest, no block devices, no host shares, synthetic UID 1000. Runtime
memory also stores the root filesystem. Its 6 GiB configuration cannot prove
2/4 GiB or speed targets. The fixture uses the actual GTK action handlers and
ordinary libflatpak transactions. Its two fixed TLS relays have no listener
on the host. Before launching any target the guest NIC is disabled. The
second stage requires a matching visible X11 window and running Flatpak,
normal quit and relaunch, then removal and unchanged synthetic data.
Read publisher27.jsonl together with the job outcome. A failed, interrupted
or skipped stage is not a pass. The GTK detail component does not demonstrate
Store search or installed-system desktop integration on its own.

The pilot currently exercises the current release and rejects same-version
updates. A distinct older signed upstream build, same app ID and reviewed
runtime, must still be installed in an isolated fixture, launched offline,
updated through the reviewed action, reopened and removed before counting
an actual update. A moved commit with unchanged human version alone does not
prove a new product version. Missing historic commits or a runtime transition
remain explicit gaps. Verify the actual installed Store, desktop launchers,
OS upgrade and user-state retention before recording final acceptance.

To recheck a downloaded artifact independently, also confirm the GitHub job
conclusion, matching workflow and checkout SHA. A failed or incomplete job
cannot be promoted by a JSON file alone.

```sh
python3 tools/qa/publisher27/verify_pilot.py publisher27.jsonl --commit "$GITHUB_SHA"
python3 -m unittest discover -s tests -p 'test_publisher*27.py'
```

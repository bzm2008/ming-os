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

## Grouped history and memory checks

The separate `ming-27-publisher-batch.yml` is triggered only by the coordinator
on the release branch by changing `tools/qa/publisher27/batch-request.json`.
For example, a narrowly selected group is

```json
{"cohorts":{"gnome51":["com.github.huluti.Curtail","se.sjoerd.Graphs"]},"attempt":1}
```

The five allowed group keys are `gnome51`, `gnome50`, `kde611`, `fd25` and
`fd26`. An empty ID list selects an entire runtime, including any candidates
on hold. Prefer an explicit subset after review. Mixed-runtime, duplicate and
unlisted app IDs are rejected. The ingestion order follows the checked-in
catalog, and no URL or shell arguments are supplied through the request.

The batch uses a fresh sparse ordinary image file created by genext2fs
inside a disposable job. No host disk, existing OS image or user profile is
attached. The five separate boots per group are:

1. At 4 GiB, use the real GTK confirmations to install the signed runtime
   once, then install each signed app. In this guest only, ask the existing
   trusted remote for up to five successive parent commits. Require matching
   app ID, architecture, runtime and security policy. A transaction targeting
   the explicit historical digest must read back that digest. No old binary
   ever enters the shipping image. Record the synthetic document and set
   camera and notification denials through the Ming permission service.
2. At 2 GiB without a NIC, verify a visible window, nonblank content and
   normal exit for the seeded version. This is an old-version test only if a
   distinct human-readable version was found.
3. At 4 GiB, reread the exact old commit and invoke the GTK update action.
   Require matching before and after identity, original latest commit, stable
   document digest, UID and mode 0600, plus both portal denials on a fresh bus.
4. At 4 GiB without a NIC, require two launches, visible X11 windows,
   normal exits and retained decisions.
5. At 2 GiB without a NIC, repeat the two launches, then remove the user
   app and read back the retained document.

Each offline observation records the visible area, WM_CLASS, elapsed time
to first window, content entropy excluding the title bar, full capture hash
and a PNG preview. Timings include polling and are unsuitable for precision
latency claims. Review previews for blocked first-run choices, dialogs or
missing content. The fixture does not click an agreement, log in or interact
with third-party services. Do not infer business-feature
success from a nonblank window. No synthetic data is a user document.
An absent old release, changed permission set, unresolved dependency,
ambiguous window, abnormal exit or unverified historical version prevents a
full pass. Successful current lifecycles and validated upgrades are separate
arrays in the summary. Failed jobs retain per-boot JSONL and can be audited
with `python3 tools/qa/publisher27/summary.py /path/to/extracted-artifact`.
The script also writes PNG previews and a derived summary in that directory.
Keep original evidence intact by using a separate copy for re-analysis.

## Priority and privacy

[privacy-review.json](privacy-review.json) records the API digest, official
public summary metadata and review limitations for each applicant. These
HTTPS responses are useful for triage. The signed Flatpak plan is decisive
for any transaction. [priority.tsv](priority.tsv) distinguishes useful
offline work with relatively narrow static grants, extra integration review,
online-only core features, and holds for broad device or storage exposure.
Recheck using `python3 tools/qa/publisher27/permissions_report.py` and review
source changes before explicitly regenerating the report. The signed source
and all requested access remain visible even when the derived notices are
brief. X11, PulseAudio, device nodes, host file visibility and prior overrides
can exceed portal boundaries. Preserving a denial record does not prove the
absence of every direct access path. None of these records authorizes Store
publication or indicates a market-share ranking.

### Explicit predecessor runtime and task options

The default request leaves both options below off. Neither adds a production
code path. An opted-in isolated example is

```json
{"cohorts":{"gnome51":["com.github.huluti.Curtail","se.sjoerd.Graphs"]},"attempt":4,"preceding_runtime":true,"tasks":true}
```

* **preceding_runtime** permits an older upstream release to use exactly
  GNOME 50 when the current app requires 51, or Freedesktop 25.08 when it
  requires 26.08. The current reviewed catalogs contain those branches.
  An independent existing GTK runtime review through Collision or Sticky
  Notes must find the exact branch and pass all signature, end-of-life,
  source, size, permission, current-state and user confirmation checks.
  The test verifies that this review did **not** install the other application.
  A different branch, changed policy or unavailable release remains blocked.
* **tasks** enables three specific offline workflows after the 4 GiB checks.
  Curtail receives a generated PNG from an isolated synthetic home. The
  test requires an independent compressed sibling, smaller size, preserved
  dimensions, bounded pixel difference and unchanged original digest.
  Graphs receives two whitespace-delimited series through Flatpak's document
  forwarding, saves a project, reads back both arrays, exports a PNG with
  colored content, reopens the project, and verifies the original inputs.
  Quick PDF Join receives two synthetic PDFs by the GTK file chooser.
  Its output must have two pages, exact text in order and unmodified inputs.
  The Graphs actions target the [Graphs 2.0.10 interface](https://gitlab.gnome.org/World/Graphs/-/tree/v2.0.10/data/ui)
  and [project format](https://gitlab.gnome.org/World/Graphs/-/blob/v2.0.10/graphs/item.py).
  Missing or failed task evidence is no feature pass. No other app gains
  business-feature coverage by membership in the same batch.

The batch writes evidence to a root-owned report in the fresh guest image.
After each shutdown, debugfs reads only that report in read-only mode. The host compares the complete phase digest
with the separate console marker before reading it. Never reconstruct a
truncated PNG or infer a missing pass. The isolated guest requests software
Qt Quick rendering. If a standard launch lacks a matching window, a separate
diagnostic may capture its WM_CLASS or display-library error. That probe
cannot convert the original failure to a pass.


### Hold after runtime inspection

[CI 52519588193](https://github.com/bzm2008/ming-os/actions/runs/52519588193)
recorded the Sticky Notes package transition 2.2.1 to 2.3.0 but blank content
on the old and both new desktop checks. Its
[Flathub manifest](https://github.com/flathub/io.github.faridjaff.StickyNotesCanvas/blob/master/io.github.faridjaff.StickyNotesCanvas.yaml)
read on 2026-12-29 had SHA256
`1c8e722e784dd8812c797d6d2c839fd105ed87dc8fe35eb8450c57fa47a66716`
and referenced application revision 822658612fcc050ef72033f293b5fd3ffb104124.
The manifest selected Electron 32.3.3. The
[official release schedule](https://releases.electronjs.org/schedule) records
end of life for Electron 32 on 2025-03-03. The Flathub public metadata flag
for the Freedesktop runtime cannot certify all bundled dependencies.
Hold this entry until a supported upstream engine and a usable desktop flow
have independently been demonstrated.

## Readback checkpoint through attempt 6, 2026-12-29

[checkpoint-06.json](checkpoint-06.json) covers ten selected applications.
Eight passed both guest sizes, two ordinary launches, normal exits, retained
portal denials and private synthetic data plus uninstall. Three of those
eight additionally demonstrated an actual human-readable version change
between working old and new windows. No full-product or publication approval
is implied. The selected jobs include failures. These remain part of the
record even if a later task succeeds.

| App | Current lifecycle | Version transition | Specific evidence or missing check |
|---|---|---|---|
| Graphs | 2.0.10 | 2.0.9 → 2.0.10 | Two local series saved and parsed. An X11 title lookup interrupted the remaining PNG/reopen check. |
| Quick PDF Join | 1.2026.12.16 | 1.2026.12.11 → 1.2026.12.16 | Two-page content and order readback reached the success dialog. Dismissal timed out. |
| Scratchmark | v1.11.0 | v1.10.0 → v1.11.0 | Editor and library visible. Writing and saving still separate. |
| Curtail | 1.17.0 | Prior permissions differ | Verified compression on a lossless two-color synthetic image. 691,848 to 240 bytes, original digest preserved. No general compression ratio inferred. |
| Collision | 3.14.1 | Prior runtime differs | File selector visible. No file hash match yet. |
| Switcheroo | 2.6.0 | Same version, prior runtime differs | Import surface only. |
| Wildcard | 0.3.5 | Prior permissions differ | Pattern and sample visible. |
| Contrast | 0.0.11 | Prior runtime differs | Contrast ratio visible. |
| Image Compare | Failed | 1.4.3 → 1.5.0 package only | Empty contents in both sizes with software Qt Quick rendering. |
| Sticky Notes | Failed | 2.2.1 → 2.3.0 package only | Empty windows and separate engine support hold. |

To audit the selected rows without redoing the runs, supply a directory
containing extracted artifacts in `RUN/ming27-publisher-GROUP` format to
`python3 tools/qa/publisher27/checkpoint.py DIRECTORY`. Check the resulting
file digests against the committed record. Repeating an installation on the
same app and architecture cannot increase these distinct application totals.
Workload probes for library edits, checksum readback, image import and color
comparison, regex highlighting and foreground/background reversal are
separate from the results above. Blank launches stay recorded even if a
file association can display valid images.


### Later business evidence through attempt 9

The earlier checkpoint remains unchanged. Scope below is a disposable
Debian 13 guest with fixed public Flatpak origins and offline application use.

* [Quick PDF Join, attempt 8](https://github.com/bzm2008/ming-os/actions/runs/52524991250)
  passed the two-input task including success notification, page count,
  Poppler text and order, both input digests and normal exit. The result SHA256
  was `141cde7b5d4b3cff74055960409fc2163c536f9c8d1a45406e11a3228f30a3d7`.
  That run also included an unrelated failed Graphs job. Only this group
  passed. The separately defined installed Store test accepts this exact
  application and runtime commit pair.
* [Graphs, attempt 9](https://github.com/bzm2008/ming-os/actions/runs/52526124807)
  demonstrated a real issue. After the two input files were imported, both
  series were found in the saved project. The saving process exited with
  status 139. A new launch reopened the same project. PNG output at 800 by 600
  with 6,450 colored pixels was read back but the window was gone after export.
  Project SHA256 `833cfc2d860433dd4dc580db8b465e6e86424c00c9c172238511efa40b4e789d`;
  image SHA256 `56f2aa410e7803955513a8b7b901baf4f4b5d136dee348922732544f11b13d41`.
  **Hold this release.** A successful file readback does not establish stable
  editing or safe repeated saves. The observations do not identify the cause.
* [GNOME 50, attempt 7](https://github.com/bzm2008/ming-os/actions/runs/52523823837)
  showed the file hash result and dual-color image in the two target windows,
  but the clipboard and image verifier did not complete. A lingering instance
  prevented independent business checks for the next three apps. Preserve the
  successful prior lifecycle observations separately. No business-task pass
  is inferred for those five from the screenshots.

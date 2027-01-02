# Ming OS 27 release catalog lifecycle

This lane is independent from the ISO build. It starts a private disposable
Debian 13 amd64 container per application with two CPUs and 2 GiB (optionally
4 GiB) of memory on a GitHub-hosted runner. No host paths, X server, sockets,
credentials or personal files are mounted. The application desktop runs as a
new unprivileged UID with networking disconnected. The fixture uses the actual
Ming Store Python provider and `ming-store-control.py`, the same user-owned
opaque request format, candidate checks, archive download progress, exact
version readback, refresh and removal as the application. Fixture authorization
sets the UID after creating the request; only a real installed Ming OS VM can
establish graphical polkit authentication, real launcher refresh, or OTA
persistence. A desktop-refresh warning in the Debian fixture is recorded.

## Catalog selection

The exact static reference is C04 commit `840c035ac465630abb3e45ed395cd2292239c8bb`.
At discovery on 2026-12-29, official Debian main trixie amd64 release metadata
had 1,843 desktop-application packages in DEP-11. Among 762 other package names
owning a desktop file in Contents, 138 distinct source packages were selected.
Neither a static C04 identity nor a current DEP-11 package or its source
package is reused. DEP-11 already gave the previous system many existing
applications, so simply curating that same package again does not count. The
138 entries are lifecycle candidates until independently tested. They include
Chinese desktop applications such as UKUI Notebook and system monitor, Peony,
DDE Calendar and Kylin Video, and applications for office tasks, Chinese users'
local media, development, education, graphics, utilities and recreation.

Discovery used the official [Debian trixie main directory](https://deb.debian.org/debian/dists/trixie/main/).
The locally read InRelease identified Debian 13.8 and its release date was
2026-11-21. The metadata below matched its SHA256 list. No local archive
keyring verifier was present on the macOS discovery host; the actual signed
verification is done by APT in the isolated Debian lane against the Debian
archive keyring, and every new package is separately resolved through the
real provider's trusted main origin and source package checks.

| Discovery object | SHA256 |
| --- | --- |
| `InRelease` | `bfacad4ca61899ce20d4a0d439f29339f66541561b67506364efb88e27dee870` |
| `main/Contents-amd64.gz` | `3fb7f46705dee87d0721df64b7bc461a862edb4933c358973d55954e1fb0db48` |
| `main/Contents-all.gz` | `6e22294506feb918d3cd53c3296512911c2fb7ce6bb695d8ee6020a452b39094` |
| `main/dep11/Components-amd64.yml.gz` | `782b0a6b58526790764605aabf84356d1cfa7fda562d1b154ccb8998da73a9a2` |
| `main/binary-amd64/Packages.xz` | `be3d7d96a040eda0505c1808cccc67f183bbc05dff0842c50f88e6c396557412` |

The names and desktop IDs derive from package metadata/Contents; app purposes
are curated summaries. Chinese publisher projects such as Deepin and UKUI
are complemented by international applications for practical tasks used in
China, including WDL/OOXML document access, QR generation, bulk file renaming,
Python learning, source development, office, scientific work, accessibility
and media tools. This classification identifies the intended tasks and the
publisher origin where evident; it does not claim country-specific download
rankings or verified user-popularity data for individual international apps. Debian main is the selected distribution channel. The
Ming catalog does not ship these package binaries and does not claim their
precise license using only repository metadata. Each installed application's
copyright file is checked and recorded by SHA256.

## CI use

`ming-27-release-catalog.yml` accepts a bounded array of shard indexes (with a
shard size of 1–12) and a 2g or 4g memory setting. A guarded push changing
`request.json` triggers the selected shards. The default two shards are a small
pilot. The independent plan can be inspected without mutating the host:

```sh
python3 tools/qa/catalog-release27/plan.py --shard 0 --shard-size 6
```

With six packages per shard the first 138 entries span indexes 0–22. The twelve additional practical applications form indexes 23–24. The third, 38-entry batch forms indexes 25–31 (last two packages), preserving every first- and second-batch assignment. CI shards
are independent; launch failures, mismatched package identities and missing
artifacts never pass automatically. To avoid excess runtime, run the pilot
before dispatching the wider matrix. No download/installation can run from
this script outside the guarded repository's GitHub-hosted runner.

For each current-lane package the backend first installs using all three signed trixie main, updates and security archives (matching the installed system default), verifies the actual retained downloaded package bytes against that
signed index, validates the catalog desktop entry is owned by the installed
package and verifies a wrong version request left the actual dpkg database
unchanged. The application is launched via its actual desktop entry twice in
a private X11 session, with a stable attributable primary window observed
and normal window closure. Each launch records resource samples, first-window
time and a review screenshot. Window startup is separate from feature coverage.

The signed current suites are already enabled for current-lane direct install and remain available for ordinary historical-lane dependencies. Historical targets use the explicitly pinned snapshot below. The Store's actual refresh updates the candidate. A newer candidate must undergo genuine update/readback and a fresh
second private launch test; equal versions are recorded `no-new-version` and
no reinstallation is treated as an upgrade. Uninstallation uses the Store's
real removal path with package/desktop readback and an original synthetic
user-data hash. The result JSON distinguishes lifecycle success from real
update success; no-new-version does not produce an actual-update pass. Failed
or incomplete paths remain explicitly failed. Each shard's summary includes
per-stage evidence and the actual package identity/versions, archive hashes,
resource measurements and artifact paths. No downloaded binary is exported.

The current public trixie archive is tested, not a historical copy forced into
an installation. A later point release may add an app to DEP-11; the lane then
reports it as no longer incremental relative to the current dynamic inventory,
and it cannot count toward the new-channel result. A full installed-system VM
must still validate the Store frontend, desktop integration, release upgrade,
and low-resource performance. Feature-specific tests, proprietary vendor
channels, physical hardware and user sign-in are outside this container lane.

## Historical version lane

A point-release archive frequently has no higher candidate available after
refresh. `snapshot-versions.json` contains independently read official Debian
Snapshot metadata for six exact trixie archive times between 2023-07-01 and
2025-08-10. Discovery found a differently versioned package of matching source
identity for 132 of the first 138 entries, all twelve in the second batch, and 28 of 38 in the third batch; 172 of the 188 in total. Six had no different version at
these times: `dekko`, `efte`, `hexwalk`, `prerex`, `vimb`, `xcrysden`.
The manifest contains the InRelease and Packages-file hashes for each date and
the exact previous package version and SHA256 for each candidate; a difference
in strings alone is not a verified older version.

The separate `history` mode selects a version using actual Linux `dpkg
--compare-versions`, configures only the private container to use the chosen
fixed Snapshot URL with the Debian archive keyring, and explicitly verifies
the file hash of the authenticated InRelease. A per-source `Check-Valid-Until:
no` applies only to this chosen superseded archive in the fixture, because it
is deliberately historical. It does not disable signature validation, does
not affect the current repository, and is never part of the installed client.
The old package identity, hash, and version must match the recorded candidate.
The current trixie archive stays available for dependencies. All unrelated
historical packages have negative APT priority; only the exact uninstalled
older target, and independently matched small same-source exact-version
companions, receive explicit pins. The real APT solver plan must contain no
removal or downgrade of any installed package. The historical source and pins
are removed before checking for the current update. A real old install is followed by the same desktop launch checks, switching
back to the signed current main/updates/security repositories before refresh,
then an exact Store upgrade, old-version and same-version rejection, unchanged
dpkg readback on both rejected requests, new-version launches and removal.
Old dependencies may not match the current base; the normal APT no-removal,
no-downgrade safety options stay enabled and a failed historical install is
reported. Missing or non-older candidate versions are explicitly unverified.

On the guarded Linux CI runner, the same stable shard numbers are used:

```sh
bash tools/qa/catalog-release27/run 0 6 2g history
```

The distinct evidence directory is `catalog-release27-<shard>-<memory>-history`.
This lane's `actual_update_passed_count` is only incremented after a real
successful upgrade and subsequent two launches; a skipped historical version
or install failure cannot produce an upgrade pass.

A separate check of the current public Spark presentation index found a
second official distribution channel can still represent an existing software
brand: CPU-X (`cpux`) and Deskflow (`deskflow`) were already presented there.
Both new Debian-main channels retain their unique package identity and
lifecycle coverage, but should be excluded from a count of completely new
software brands. This check used public listing metadata and did not assert
that the prior Spark package remains signed, entitled, or runnable. Current
Spark availability and identity are distinct from new Debian-main availability.

## Additional official vendor candidates

The current public Xmind download page (https://xmind.com/download) identifies
its official Linux 64-bit DEB. Its public download endpoint redirected on
2026-12-29 to the exact `dl3.xmind.app` release listed in `vendor-probe.py`.
The response to HEAD gave 243,676,418 bytes. Its brand was absent from the
checked C04 static and current Spark presentation inventories. A second
candidate is uTools 8.1.1 (https://www.u-tools.cn/download/), 93,625,264 bytes
according to the official public endpoint, but uTools is an existing Spark
brand and only a new distribution channel would be countable. The script
accepts the vendor's expected redirect and fixed artifact base, never writes
any query from the response, and does not accept a changed path or size.

An unprivileged CI job may run the bounded discovery without installing:

```sh
python3 tools/qa/catalog-release27/vendor-probe.py --app xmind --output "$RUNNER_TEMP/xmind.json"
```

Only metadata and the computed file digest are retained. This first-party
HTTPS hash is a candidate Ming project pin, not a publisher cryptographic
signature. No catalog entry becomes installable until the exact DEB Package,
Version, Architecture, desktop entry, computed SHA256 and allowed release URL
have been reviewed and pinned in the existing official vendor provider. A
separate genuine Store install/relaunch/remove/update and license review is
then required. Neither vendor candidate counts as a completed lifecycle yet.

The isolated metadata CI run `52496336913` returned the actual DEB package
identity and project-computed hashes for both candidates. Xmind is
`xmind-vana` version `27.2.4042-202612282018` with `xmind.desktop` and SHA256
`3d49f29317b092d87fb0a7f01f6ca16d2fabe8564eb3d890bcac7feab058bd49`.
uTools is `utools` version `8.1.1` with `utools.desktop` and SHA256
`bf36ec8d627a7a266f76b95b790ab550771d6a204bcd19e1028e4a313928b4b3`.
These exact identities are pinned in the vendor catalog and provider; both
still need the real official vendor desktop test. The existing RC3 lane and
RC3 media pin are retained. The independent release vendor workflow accepts
only a `27.0.0` `release-candidate` image from the release branch's exact image
job. Its installed source code/catalog must match the pinned source; the new
vendor tests find the apps through the actual Store's search UI, perform the
normal vendor review and polkit authorization, download directly over narrowly
restricted TLS, disconnect networking, launch and exit twice, check Chromium
renderer sandbox restrictions and uninstall through the installed Store.

Once the release candidate's immutable image is built, the coordinator sets
`tools/vm27/vendor-release-candidate` to the same four-field pin format as the
historical RC3 lane (run ID, commit, SHA256, byte size). If desired, write
`tools/vm27/vendor-release-checkpoint` as a JSON array of the exact app IDs;
otherwise all five reviewed vendors are selected. The artifact prefix is
`ming27-release-vendor-*`. No change to the historical candidate, no broad
network, no real vendor accounts and no automatic acceptance of a vendor's
first-run agreement is needed.

The optional fifth argument selects a separate application toolkit scaling
fixture (`100` or `200`) at the same 1024×768 physical X11 display. The script
sets GTK/Qt scale environment variables, records the requested scale and real
window geometry/intersection and closes each observed application normally.
It retains separate screenshots and the exact requested scale in the result.
This is a toolkit exploration lane; third-party programs may ignore a scale
variable. It cannot verify Ming's production font scaling, all controls,
keyboard navigation or actual accessibility from the environment variables.
Those need native installed-system screenshots and application-specific tests.

```sh
bash tools/qa/catalog-release27/run 0 1 2g current 200
```

The evidence directory suffix is `-scale200` so it cannot overwrite the 100%
results or inflate the count of independent products.

The exact independent C04 installed-package readback
(outputs/RC3-04/验收记录/独立读回/installed-packages.json in the release evidence
workspace) contains 1,398 package identities. The c04-installed-review.json
record includes its SHA256 and the digest of the selected 188 package names.
The intersection is empty. The shard plan independently checks that its exact
candidate set still matches this readback review. This is a pinned evidence
reference rather than a copy of the prior ISO or an assumption made from the
curated catalog alone.

### Pack unresolved identities into targeted retry batches

The aggregate tool is read-only and retains every previous result. Its
`next_current_target_batches` contains groups of at most six unresolved package
identities, in the same canonical order as the original plans. Use `--exclude`
for each deliberately held or already scheduled identity. A fully verified
current or historical lifecycle is skipped by default; old ABI-only failures
remain eligible for independent current-release acceptance.

```sh
python3 tools/qa/catalog-release27/aggregate.py ../release27 --output /tmp/catalog-aggregate.json
python3 tools/qa/catalog-release27/plan.py --shard 42 --shard-size 6 --targets-json '["mupdf","tkgate"]'
```

A guarded Linux CI invocation may pass the exact target array to the existing
runner via `MING_CATALOG_TARGETS` with a unique batch ID. It validates the names
against the same static baseline review and current catalog, sorts them back
into canonical order, records each original index, and preserves the same
per-package directories and signature/transaction/runtime evidence. Standard
shards remain unchanged and targeted batches never accept arbitrary packages.

### Native historical ABI pilot

The isolated `native-history` lane was first proven with dupeGuru and is now scoped to the individually reviewed ABI targets in `native-history-targets.json`. A targeted shard includes at most six packages sharing one exact historical timestamp and InRelease digest. Unlike the concurrent-library history lane it initializes a fresh
old trixie rootfs with `debootstrap --force-check-gpg` using the exact pinned
Debian Snapshot InRelease digest and Debian archive keyring. It never attempts
to downgrade a current base or to change a shipping client's source. A fresh
GitHub-hosted temporary builder container mounts only the small controlled QA
context and its own temporary output path. Its historical package source alone
allows the old Valid-Until date. The builder's official current archive
keyring is copied to a distinct QA keyring path rather than overwriting an
installed keyring package file; this permits the same disposable rootfs to
later authenticate the genuine current archive.

The current candidate is read independently from the ordinary signed current
fixture first. The native old rootfs is initialized with the same synthetic
login UID, 2 GiB runtime limit and application QA code. It verifies the actual
old package version and signed-index SHA, installs through the real Store,
and must launch/exit twice as the ordinary user. Before upgrading, the
fixture atomically switches its own pinned historical source to official
current trixie sources. A normal exact Store update retains the existing
package inventory without removals or downgrades. If the target update also
updates Python itself, the final candidate and package readback is executed
under a fresh `/usr/bin/python3` process. New application launches, synthetic
user-data hash, uninstall, and package manager audit remain necessary.

Guarded CI invocation:

```sh
bash tools/qa/catalog-release27/run 11 1 2g native-history
MING_CATALOG_TARGETS='["zeal","tomboy-ng"]' bash tools/qa/catalog-release27/run 42 6 2g native-history
```

This emits separate `-native-history` evidence. It reuses one built, digest-checked immutable older root image for a reviewed same-snapshot batch. Every application gets a distinct overlay with its own exact plan and a separately created container, preserving isolated user state. Dependency transitions
that require an installed package removal/downgrade remain explicit failures.

The independent `catalog-audience-review.json` records a transparent audience
and task priority for each of the 188 entries. Seven explicitly Chinese
publisher projects, 92 general desktop tasks and 44 professional/educational
specialty tools form the 143-entry priority lane. The remaining 19 recreational,
17 niche/legacy, eight hardware-assisted entries, and one security-review hold
are distinct candidates with lower release priority. This is a curated fit
assessment, not a measured popularity ranking. The aggregate reports actual
verified identities by tier and `priority_current_target_batches` in original
order, excluding the already complete and any explicitly held/scheduled
identities. Optional games must not substitute for the requested useful
software coverage. A hidden or hardware-only window is not a feature pass.

The audience review also distinguishes cases where a generic private container
cannot establish the real application contract. UKUI System Monitor's official
package grants network file capabilities, and Deepin Log Viewer uses a
systemd-activated privileged D-Bus service and normal log-specific polkit
authorization. A native Ming VM using the unmodified installed package policy
and synthetic data is the appropriate lane. Granting extra container
capabilities or simulating a privileged backend is not acceptance. Zanshin's
observed dependency plan lacks its required Akonadi service; the optional
larger PIM runtime is deferred without adding a permanent service simply to
count another app. These, the documented CherryTree security hold, and Euler's
unconfirmed actual desktop entry are excluded from the priority container
retry groups until their separate verification routes are resolved.

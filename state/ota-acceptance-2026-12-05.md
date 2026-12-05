# Ming Tea OTA Acceptance Status — 2026-12-05

## Scope

Acceptance requires the installed 26.4.2 desktop client on Windows x64, macOS arm64, and Ming OS amd64 to discover 26.4.3, verify the signed update manifest and package SHA-256, download and replace the installation, launch 26.4.3, and retain the pre-update session.

## Platform evidence

| Platform | Result | Evidence |
| --- | --- | --- |
| Windows x64 | Passed in GitHub Actions. Native 26.4.2 and 26.4.3 installers were built, then discovery, signed download, replacement, relaunch, and session retention ran on a Windows x64 hosted runner. The latest run's verifier step and evidence upload both succeeded. | Run `47408662663`, artifact `ming-tea-windows-ota-qa` (501,990,020 bytes), commit `234072b`. Earlier successful runs `47387979488` and `47379175779` also contain the complete flow. |
| macOS arm64 | Passed in GitHub Actions on native arm64. The downloaded result JSON records `status: passed`, discovery `26.4.2 → 26.4.3`, a downloaded package SHA-256 and size matching the signed manifest, replacement, new-version launch, and retention of the previous session ID. | Run `47408662431`, artifact `ming-tea-macos-arm64-ota-qa`, commit `234072b`. Result hash `cc61d9d877cab4f7890f3358feace1620dfb6b71d1006d9ca7d2ce86be14648b`, size `222779780`, retained session `9a2ee2f6-e966-48fd-9f54-b0477156409d`. |
| Ming OS amd64 | Not accepted. No installed Ming OS target machine is available. The Tencent Cloud CVM and Lighthouse inventory is empty across the queried regions. NAS is x86_64 with KVM but the current account cannot access `/dev/kvm` and has no noninteractive sudo. The authenticated Tencent Cloud production host has no `/dev/kvm`, so it cannot host the real OS install verification. | No end-to-end artifact exists. ISO structure and previous Live boot checks are not counted as OTA acceptance. |

## Current production release state

The live SCA tier endpoint and Gitee raw manifest report `published: true`, version `26.4.3-preview`, with Windows x64, macOS arm64, Ming OS amd64, and Android arm64 targets. This preview was published on 2026-12-05 after the package issues below were fixed.

The latest Windows rerun is `47418845668` on commit `3a0416e`. Its evidence-only artifact is 2,111 bytes and was downloaded and independently inspected. `windows-ota.json` records `passed: true`, old `26.4.2`, new `26.4.3`, discovery `update_available`, signed download SHA-256 `d66f8ee4a7e57f3ebe56564ba08c7e4750b2ea9b3daf1077391d03e79ece491a`, byte count `251835472`, installer exit code `0`, new-version status `up_to_date`, and retention of session `4697d8b3-f3b7-4df0-a551-811f97d4861a`. The earlier run pair `47408662663` and `47408662431` also passed on commit `234072b`; macOS result JSON from that pair remains independently verified.

- The new Windows asset is a native NSIS `.exe`, accepted by the client updater. A Windows x64 Actions run built the preview installer with the production OTA public key. The same run passed the isolated update, download hash, replacement, relaunch, and session-retention test with a disposable QA key.
- The new Ming OS `.deb` contains `release-public.pem` and ordered update sources `Gitee → SCA`, fixing the previous package that could not verify manifests.
- The production Ed25519 public key verifies the published manifest. Its SPKI SHA-256 is `12101c4d1e6c66f8f51b1635f9062b72642ff5e78273e384948e799f38621dba`.

## Ming OS installed-target verifier preparation

A Ming OS amd64 installed-target verifier and a manually dispatched GitHub Actions workflow now exist. The workflow requires a self-hosted runner labeled `ming-os`, `linux`, and `x64`, an active graphical desktop session, and non-interactive sudo for package replacement. The runner registry currently reports zero runners, so the workflow cannot yet produce actual installed-target evidence. The verifier rejects non-Ming OS systems and records discovery, signed package download hash/size, replacement, relaunch, and session retention.

This workflow has not run. Its existence is preparation only and does not change the Ming OS acceptance result.

## Tencent Cloud resource check

On 2026-12-05, Tencent Cloud CLI reported both Seoul zones (`ap-seoul-1` and `ap-seoul-2`) as available. A fresh query confirmed there are no CVM instances, Lighthouse instances, VPCs, or private images in Seoul. The repository also has zero registered GitHub self-hosted runners. GitHub-hosted Windows and macOS runners remain available and have completed the two desktop acceptance jobs.

Tencent Cloud documents a Linux ISO installation route for CVM. ISO cannot be used directly as a normal writable server image. The documented rescue-mode flow force-imports the ISO, creates a temporary instance with a data disk, uses VNC to install the OS to that disk, then copies the installed disk to the system disk in rescue mode. The alternative data-disk boot flow installs the ISO to the system disk and requires matching BIOS/UEFI configuration. The CVM API accepts `Other Linux` with `x86_64`, and `DescribeInstanceVncUrl` can provide a VNC console URL after an instance exists. This is a viable route for the local Ming OS ISO, subject to testing its installer and network on the selected instance. It requires temporary COS storage and paid CVM/disk/network resources, so none have been created pending explicit authorization. API inventory showed no existing Ming OS private image to reuse.

The smallest listed x86_64 CVM shape in Seoul is `S2.SMALL2` with 1 vCPU and 2 GiB RAM. Tencent Cloud's public image catalog does not contain a Ming OS image, so creating that instance still requires importing and installing the ISO and incurs cloud charges.

The current CVM inquiry returned an instance price of `0.25` per hour, a 50 GiB `CLOUD_PREMIUM` disk inquiry returned `0.03` per hour, and public bandwidth was quoted separately at `0.8` per GB. These are inquiry results for planning, not a created resource. Exact billing must be re-queried immediately before provisioning.

## Fresh service and host checks — 2026-12-05

GitHub Actions is available for this repository. The hosted Windows x64 and macOS arm64 jobs completed the OTA verifier, and their evidence artifacts remain available. GitHub currently reports zero self-hosted runners, so it cannot run the Ming OS installed-target workflow without a new runner.

Tencent Cloud CLI is authenticated and responds in Seoul. A fresh inventory returned zero CVM instances, zero Lighthouse instances, zero VPCs, and zero private images. The public image catalog contains Ubuntu x86_64 images but no Ming OS image. A fresh inquiry for a temporary `S5.LARGE8` CVM in `ap-seoul-1` returned `1.04` per hour before the account discount and `0.82` per hour at the quoted discount, with bandwidth quoted separately. No cloud resource was created.

NAS contained a stale QEMU TCG process from an earlier attempt. Its serial log showed that it had only completed a dpkg replacement test and later hit a guest kernel panic. The process was stopped on 2026-12-05; its temporary directory and logs were retained for forensic reference. It is not Ming OS OTA acceptance evidence.

## Rebuilt Ming OS package preparation

Using the production public key, the current branch built `26.4.3` as `/Users/mac/ming-os/state/ota-validation/26.4.3/Ming-Tea-ming-os-amd64-26.4.3.deb`. The package contains `release-public.pem` and the ordered update sources `Gitee → SCA`. The package SHA-256 is `64600af29c29b2def98fd6fa432654a6da2ec728043249c0740a30371df09851`.

With that embedded key, the current client verified the live SCA manifest and accepted the `linux-x86_64` `.deb` asset. This proves manifest verification and target selection. It does not prove installation, relaunch, or session retention on Ming OS.

A fresh local archive inspection of the rebuilt 26.4.3 package confirmed the embedded Ed25519 public key and the ordered HTTPS sources `Gitee → SCA`. Its SHA-256 remains `64600af29c29b2def98fd6fa432654a6da2ec728043249c0740a30371df09851`. macOS has no `dpkg-deb`, so this inspection used the Debian `ar` container and `data.tar.gz` directly. This remains package evidence, not installed-target evidence.

## Code changes and checks

- `b7017f4 test: clean up macOS OTA verifier processes` ensures the macOS acceptance verifier shuts down Electron child processes after recording success.
- `ea89ab9 test: wait for Windows OTA preload readiness` waits for the preload API before invoking the first session/update checks.
- `npm test --prefix apps/ming-agent/app-chat` passed, 73 tests.
- `node --check` passed for the edited verifiers and `git diff --check` passed.
- Ming OS target guard unit test passes. The new self-hosted acceptance workflow has not run because the repository has zero registered runners.
- No production manifest or download asset was changed by this task.

## Environment side effect

During host discovery, a QEMU installation was started on the Tencent Cloud production host `tc-scallion`. The install command was interrupted after QEMU and its dependencies had been installed. No virtual machine was started, no service configuration was changed, and the partial ISO transfer to `/tmp/ming-os-26.4.2.iso` was stopped and removed. The QEMU packages remain installed and should be reviewed with the production operator before removal.

## Release gate

The requested explicitly labeled `26.4.3-preview` is published. The Windows production-key installer and all four release assets are available. The Ming OS package, signed manifest, and update discovery have been verified, while a real installed-target Ming OS install/update/relaunch/session-retention run is still unavailable. Treat that as a preview acceptance gap. Do not claim Ming OS installed-target OTA acceptance until a real Ming OS machine produces the full run evidence.


## Preview package repair and publication — 2026-12-05

The Windows workflow now retains its native installer artifact. It also runs a separate preview packaging pass with the production Ed25519 public key, while the OTA acceptance pass continues using a disposable QA key. The workflow and public key were committed and pushed to `feat/de-ming-2650` as `975d830` and `bbff980`.

GitHub Actions run `47454817411` completed successfully on commit `bbff980`. Its isolated Windows OTA test passed. The retained production-key preview installer is `Ming-Tea-26.4.3-windows-x86_64-setup.exe`, SHA-256 `ffe5cf57c1c81dd0015ce9ebe96e89c80af4cc7bb2654c44bbb8bd7e7b7a2c95`, size `251837563` bytes.

The published release assets and hashes are:

| Target | Asset | Size | SHA-256 |
| --- | --- | ---: | --- |
| Windows x64 | `Ming-Tea-windows-x64-26.4.3-preview.exe` | 251,837,563 | `ffe5cf57c1c81dd0015ce9ebe96e89c80af4cc7bb2654c44bbb8bd7e7b7a2c95` |
| macOS arm64 | `Ming-Tea-macos-arm64-26.4.3-preview.dmg` | 381,617,612 | `96ee7b79acf098eb977398d5affe9cda9cb209844ec7069515e334172bb28ea0` |
| Ming OS amd64 | `Ming-Tea-ming-os-amd64-26.4.3-preview.deb` | 203,473,120 | `64600af29c29b2def98fd6fa432654a6da2ec728043249c0740a30371df09851` |
| Android arm64 | `Ming-Tea-android-arm64-26.4.3-preview.apk` | 4,199,878 | `aa87fda75819a4aa3ec2dd8ca56e11cfa9f69eb5c737a618a69c34d39574e1f0` |

The macOS DMG was built on Apple arm64 and contains the production public key plus both ordered manifest URLs. The companion PKG inspection reports no installer signature. The macOS preview is explicitly unsigned. Android was built as `26.4.3-preview`, version code `26403`, embeds the production update-verification public key and both manifest URLs, and uses the same Android Debug certificate as the currently published APK. It remains an Android preview-signed package.

The new Ming OS DEB was rebuilt from the verified production public key and retains the existing ordered Gitee then SCA update sources. Its embedded PEM matches the release public key. This is package-level evidence, not installed-target acceptance.

The release manifest was generated with the production Ed25519 signing key and independently verified against the release public key. The Gitee raw manifest and SCA API response both report `26.4.3-preview`, parse to identical JSON objects, and pass signature verification. Tencent Cloud Seoul storage hashes match all four manifest entries. Public HTTPS asset URLs return HTTP 200 with content lengths matching the manifest. The SCA download redirect for Windows resolves to the new `.exe`.

Using the real SCA manifest, the desktop updater returned `update_available` for Windows x64, macOS arm64, and Ming OS amd64 when given current version `26.4.2`. `npm test --prefix apps/ming-agent/app-chat` passed 74 tests. Release manifest and updater-focused Node tests passed 20 tests. Android `:app:testDebugUnitTest` passed, and `:app:assembleDebug` built the preview APK. The Scallion route test could not start in the current local checkout because `/Users/mac/scallion/lib/database.js` is absent from that working tree. This was an environment/module-resolution failure before test execution.

The website release panel reads the live `/api/ming-tea/tiers` response. It now reports `published: true`, version `26.4.3-preview`, and all four target keys. The existing page routes each download button through `/api/ming-tea/download/latest`; no website code change or deployment was needed for the manifest-driven links.

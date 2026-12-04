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

The live SCA tier endpoint reports `published: true`, version `26.4.2-preview`, with Windows, macOS arm64, Ming OS amd64, and Android targets. This release was already published before this acceptance task.

A fresh check on 2026-12-05 returned the same `26.4.2-preview` manifest from both SCA and Gitee. The Windows asset is still a ZIP, and the Ming OS asset is still the older 203,472,636-byte package. No production asset or manifest changed during this check.

The latest Windows rerun is `47418845668` on commit `3a0416e`. Its evidence-only artifact is 2,111 bytes and was downloaded and independently inspected. `windows-ota.json` records `passed: true`, old `26.4.2`, new `26.4.3`, discovery `update_available`, signed download SHA-256 `d66f8ee4a7e57f3ebe56564ba08c7e4750b2ea9b3daf1077391d03e79ece491a`, byte count `251835472`, installer exit code `0`, new-version status `up_to_date`, and retention of session `4697d8b3-f3b7-4df0-a551-811f97d4861a`. The earlier run pair `47408662663` and `47408662431` also passed on commit `234072b`; macOS result JSON from that pair remains independently verified.

- The live Windows asset is a `.zip`. The current updater only accepts `.exe` or `.msi` for Windows, so the published Windows package cannot perform the required in-place OTA.
- The currently published Ming OS `.deb` has SHA-256 `3d95d246007edbaf53afe3f8dffd9d4e8a0dd111fae47f668c095d6ebc83c251`. Inspection of its `data.tar.gz` found `release-url` and `release-urls.json`, but no `release-public.pem`, which `ming-update.mjs` needs to verify an update manifest. This old published package must be rebuilt with the trusted update key before it can discover OTA updates.
- The production public key at `/etc/scallion/ming-tea-update-public.pem` verifies the live manifest. The earlier local comparison used the unrelated Minisign catalog keys and was not evidence about the Ming Tea Ed25519 update key.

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

Keep the new release unpublished until Ming OS amd64 has a real installed-target OTA run and the production updater key and install packages have been corrected. Do not use a container with a rewritten `/etc/os-release`, a Live boot, or static package inspection as a substitute for the required Ming OS installation/update/relaunch/session-retention proof.

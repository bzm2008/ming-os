# Ming Tea OTA Acceptance Status — 2026-12-05

## Scope

Acceptance requires the installed 26.4.2 desktop client on Windows x64, macOS arm64, and Ming OS amd64 to discover 26.4.3, verify the signed update manifest and package SHA-256, download and replace the installation, launch 26.4.3, and retain the pre-update session.

## Platform evidence

| Platform | Result | Evidence |
| --- | --- | --- |
| Windows x64 | Passed in GitHub Actions. Native 26.4.2 and 26.4.3 installers were built, then discovery, signed download, replacement, relaunch, and session retention ran on a Windows x64 hosted runner. | Run `47387979488`, artifact `ming-tea-windows-ota-qa`, commit `ea89ab9`. The previous successful run `47379175779` also contains the same complete flow before preload readiness was hardened. |
| macOS arm64 | Passed in GitHub Actions on native arm64. Discovery returned 26.4.2 → 26.4.3. Downloaded package SHA-256 and byte count match the signed manifest. Installer replaced the app, 26.4.3 launched, and the previous session ID remained available. | Run `47385118720`, artifact `ming-tea-macos-arm64-ota-qa`, commit `b7017f4`. `macos-ota-result.json` records `status: passed`, `discovery.status: update_available`, matching SHA-256 and size, and retained session ID. |
| Ming OS amd64 | Not accepted. No installed Ming OS target machine is available. The Tencent Cloud CVM and Lighthouse inventory is empty across the queried regions. NAS is x86_64 with KVM but the current account cannot access `/dev/kvm` and has no noninteractive sudo. The authenticated Tencent Cloud production host has no `/dev/kvm`, so it cannot host the real OS install verification. | No end-to-end artifact exists. ISO structure and previous Live boot checks are not counted as OTA acceptance. |

## Current production release state

The live SCA tier endpoint reports `published: true`, version `26.4.2-preview`, with Windows, macOS arm64, Ming OS amd64, and Android targets. This release was already published before this acceptance task.

A fresh check on 2026-12-05 returned the same `26.4.2-preview` manifest from both SCA and Gitee. The Windows asset is still a ZIP, and the Ming OS asset is still the older 203,472,636-byte package. No production asset or manifest changed during this check.

The current PR rerun provides fresh hosted-runner evidence for the first two rows: Windows run `47404574909` passed in 12m50s, and macOS arm64 run `47404574883` passed in 4m26s. The macOS run was manually rerun after a prior queue cancellation with no executed steps. Both fresh runs completed their full acceptance verifiers.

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

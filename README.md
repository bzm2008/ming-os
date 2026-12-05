# Ming OS 26.3.2 Home Edition

Ming OS is a Debian 13 / Trixie based Chinese desktop system for older PCs, family machines, and users who prefer buttons over terminal commands. The current candidate release is `26.3.2`, focused on reliable BIOS/UEFI boot, a branded installer, Chinese defaults, old 64-bit PC compatibility, and a small but polished desktop experience.

开发者请先阅读 [Ming OS 开发者全方位手册](docs/MING_OS_DEVELOPER_GUIDE.md)，其中包含仓库结构、分支边界、构建续跑、安全约束、测试门禁和发布验收流程。

## Current Release

| Item | Value |
| --- | --- |
| Version | 26.3.2 Home Edition |
| Base | Debian 13 / Trixie |
| Kernel | Debian 6.12 LTS family in the current ISO |
| Desktop | Xfce + Plank Dock + Ming desktop tools |
| ISO | `ming-os-26.3.2-home-amd64.iso` |
| Size | Build output TBD |
| SHA256 | Build output TBD |
| CPU target | Debian amd64 baseline; old 64-bit CPUs without AVX2 remain in scope |
| 32-bit status | Deferred; no i386 ISO in this release |

Official download:

```text
https://ming.scallion.uno/iso/ming-os-26.3.2-home-amd64.download
```

OTA endpoint:

```text
https://ming.scallion.uno/api/onion-update/check?version=26.2.0&channel=stable
```

GitHub release:

```text
https://github.com/bzm2008/ming-os/releases/tag/v26.3.2
```

## What Ming OS Is

- A complete desktop system, not just a theme pack.
- A Chinese-friendly daily-use system for older 64-bit hardware.
- A button-first interface that hides command-line complexity behind clear controls.
- A branded installer and installed system, so users do not feel they installed plain Debian.
- A system line that prioritizes bootability, installation success, and easy support diagnostics.

## 26.3.2 Highlights

- Repaired the ISO boot chain and requires BIOS, UEFI, Rufus, Ventoy, and desktop checks before release.
- Keeps BIOS/Legacy and UEFI El Torito boot entries in the ISO.
- Removes problematic GRUB `splash` / `install` kernel parameters while keeping the Ming installer session marker.
- Uses a stable ISO volume label: `MING_OS_2632`.
- Points Calamares `unpackfs.conf` at `/run/ming-installer/filesystem.squashfs`.
- Defaults installer locale/timezone to Chinese usage, including Asia/Shanghai behavior.
- Uses Microsoft Edge as the default browser through a stable Ming launcher.
- Enables Fcitx5 pinyin input by default for GTK, Qt, and X11 applications.
- Hardens Wi-Fi and Bluetooth support with NetworkManager, wpa_supplicant, ModemManager, BlueZ, Blueman, RF kill unblocking, and broad firmware coverage.
- Keeps the desktop installer branded as Ming OS instead of Debian.
- Publishes OTA metadata only after the final ISO size and SHA256 are known.
- Keeps older 64-bit CPUs such as first/second/third-generation i3/i5 and E3 V1/V2 class machines in the support target.

## Core Experience

- Dock-centered workflow with the top taskbar removed.
- Ming Settings as the main control center for common user actions.
- App library and desktop entries designed for users who prefer visible buttons.
- Microsoft Edge is the default browser entry on the desktop and Dock.
- Android-like desktop folders for grouping applications.
- All Disks entry to reduce anxiety around separate C/D-style partitions.
- Network, driver, printer, and diagnostic tools grouped in Settings rather than scattered on the desktop.
- Low-memory strategy with zram, lighter effects, cleanup helpers, and optional WeChat/WPS installers instead of preinstalling them.
- OTA update flow with readable status, checksum, size, and error messages.

## Install

For most users, download the ISO from the official website and write it with Rufus, Ventoy, or `dd`.

The one-click blank-disk A/B installation requires at least a 32 GiB disk. It creates two root slots, a shared `/boot`, and a separate `/home`; disks larger than 32 GiB provide more room for applications and user data.

The installer also offers a traditional BIOS/MBR A/B mode for older machines. Boot the ISO in Legacy/CSM mode to use it; the target disk is created with an `msdos` partition table, shared `/boot`, two root slots, and `/home`, and it keeps the same major OTA and rollback contract as GPT installs.

Supported test paths:

- Rufus ISO mode
- Rufus DD mode
- Ventoy Live boot
- VirtualBox DVD boot
- Direct disk write with `dd`

```bash
sudo dd if=ming-os-26.3.2-home-amd64.iso of=/dev/sdX bs=4M status=progress conv=fsync
```

Live/installer mode should enter the Ming OS installer without stopping at a Debian-branded desktop or a username/password prompt. If an old machine fails, record whether it stops before GRUB, at GRUB, while loading the kernel, or inside Calamares.

## OTA

Normal users should click the desktop update button. Advanced users can still use:

```bash
onion-update check
onion-update download
sudo onion-update install
```

### Already installed Ming OS 26.4.1 or earlier: run one update

Images built before 2026-10-05 shipped **without a window manager** (`xfwm4`).
On such an installation the desktop has no window decorations, windows cannot be
dragged by their title bar, clicking a window does not give it focus, and the
Ming taskbar may never become visible.

Run one update (the desktop update button, or `sudo onion-update install`) and
then log out and back in. Patch-level updates install packages named in the
signed manifest (`apt_packages`), which is how the window manager reaches
already-installed systems; see `docs/ota/README.md`.

Expected public OTA response:

```json
{
  "version": "26.3.2",
  "ready": true,
  "status": "ready",
  "download_url": "https://ming.scallion.uno/iso/ming-os-26.3.2-home-amd64.download",
  "checksum": "09f8f8493a539b37ad1973e5cbcb74db138c33eb3c01fd77f0ee6ad1b61f220c",
  "checksum_type": "sha256",
  "size": 1984790528
}
```

## GitHub Assets

If the ISO is split for GitHub Release assets, merge the parts before writing to USB.

```bash
cat ming-os-26.3.2-home-amd64.iso.part* > ming-os-26.3.2-home-amd64.iso
sha256sum -c ming-os-26.3.2-home-amd64.iso.sha256
```

Windows PowerShell:

```powershell
cmd /c copy /b ming-os-26.3.2-home-amd64.iso.part01+ming-os-26.3.2-home-amd64.iso.part02 ming-os-26.3.2-home-amd64.iso
Get-FileHash ming-os-26.3.2-home-amd64.iso -Algorithm SHA256
```

The merged file must match the SHA256 generated after the final build.

## Ming Tea GitHub collaboration and preview mirror

Ming Tea desktop and Android packages use the signed update manifest in this order: Gitee, the GitHub `ming-tea-preview` channel, then the SCA production endpoint. When more than one signed source is reachable, the highest verified version wins, which lets GitHub carry a newer preview while Gitee remains the normal channel. The current `26.4.3-preview` package set can be published as a GitHub prerelease mirror after its production URLs and hashes have been checked:

```bash
node apps/ming-agent/bin/publish-github-preview.mjs state/release-26.4.3-preview
```

The publisher verifies `latest.json` with `assets/trusted-keys/ming-tea-update-public.pem`, checks every platform package, uploads a versioned GitHub Release with the four installers, and refreshes the `ming-tea-preview` channel with the signed manifest. It accepts a complete bundle in one directory or the repository's split layout, where the manifest and Windows package are under `state/release-26.4.3-preview` and the other packages are under `state/releases/26.4.3-preview`. It never needs or accepts a signing private key. The GitHub channel is a signed preview source and collaboration mirror, while the SCA URL remains the final direct fallback.

Hosted coding agents can start from an issue, create a focused branch, run the pull request checks, and hand back a reviewable PR. See [`CONTRIBUTING.md`](CONTRIBUTING.md) and the pull request template for the exact workflow.

```text
09f8f8493a539b37ad1973e5cbcb74db138c33eb3c01fd77f0ee6ad1b61f220c
```

## Verification Status

Required validation for the 26.3.2 ISO:

- `xorriso -report_el_torito` shows BIOS and UEFI boot images.
- `/live/vmlinuz` is a valid Linux kernel, not zeroed data.
- BIOS isolinux and UEFI GRUB menus show Ming OS 26.3.2.
- VirtualBox BIOS smoke test reaches the Ming OS 26.3.2 installer, installs, and reboots into the hard disk.
- VirtualBox UEFI smoke test reaches the Ming OS 26.3.2 installer, installs, and reboots into the hard disk.

Recommended remaining field tests:

- Rufus ISO mode and DD mode on a first/second/third-generation Intel machine.
- Ventoy on older BIOS machines.
- A full install to a blank disk, followed by reboot into the installed system.
- Desktop update button check from an older installed Ming/Onion version.

## User Communication

- Ming OS can run on low-memory machines, but optional WeChat/WPS installs may become the largest memory consumers.
- The normal user path should be buttons, Settings, update UI, app folders, and graphical repair tools.
- Command-line usage is for advanced support, not daily operation.
- Current official release is Ming OS 26.3.2. Do not recommend older 26.2.x or failed 26.3.0-r builds to new users.

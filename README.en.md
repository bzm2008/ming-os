# Ming OS 27 · Qinglan Liuguang

[简体中文](README.md) | [繁體中文](README.zh-TW.md) | **English**

**Give older computers a new lease of life, with a Linux desktop designed for Chinese-speaking users.**

Ming OS is an open-source desktop operating system based on Debian 13 (Trixie). Our goal is a responsive, clean, beautiful desktop even on computers more than a decade old, without requiring terminal commands for everyday tasks.

[Official website / Download](https://ming.sca-hub.cn/) · [Current stable release and checksums](https://ming.sca-hub.cn/api/onion-update/iso-release?channel=stable) · [Releases and source code](https://github.com/bzm2008/ming-os/releases) · [Report an issue](https://github.com/bzm2008/ming-os/issues)

## Meet Ming OS 27

- **Lightweight and polished:** Native Ming desktop, window manager and Settings, with split, classic-menu and unified Dock layouts. Effects and transparency adapt to device capabilities.
- **Chinese-friendly by design:** Chinese UI, Pinyin input, graphical settings, driver diagnostics, application store and file management, with particular attention to the software and official distribution channels users in China need.
- **Unified storage management:** Browse and manage storage devices through a unified entry point instead of hunting through individual drives. Actual file allocation depends on available devices and storage settings.
- **Built-in applications and AI:** Ming Tea assistant, browser, file manager, office tools, screen recording, screenshots and music. Ming Tea supports Scallion account authorization. Third-party services and apps depend on the corresponding version and authorization.
- **Reliable updates:** A/B dual-slot updates and rollback, plus OSTree incremental delivery for applicable upgrade paths. Normal upgrades aim to retain files, app state and settings without repeating first-run setup.
- **Older-device compatibility:** Legacy BIOS and UEFI boot support, with network, audio, display, printer and other hardware diagnostics. Device-level support depends on Linux drivers and firmware.

## Download and install

| Item | Details |
| --- | --- |
| Product series | Ming OS 27 · Qinglan Liuguang |
| Base | Debian 13 / Trixie |
| Kernel | Linux 6.12 LTS family |
| Official installation image | amd64 (64-bit x86, Intel / AMD) |
| Boot modes | Legacy BIOS and UEFI |
| Storage | 27.0.2 dual-slot installation requires at least 28 GiB. The 27.0.3 candidate passed 26 GiB tests, including nominal 28 GB disks. Follow the installer requirements for the current image and leave extra space for files and apps. |

1. Download the latest official release from the [website](https://ming.sca-hub.cn/). R2 direct download and browser-based torrent download are available as shown on the website.
2. Verify the published SHA-256, then create a bootable USB drive with a tool such as Rufus or Ventoy.
3. Boot from the USB drive into the Live desktop and check your display, network and input devices before starting the graphical installer.
4. Select the intended disk or a supported manual partitioning option. Back up important files first, especially on disks containing an existing Windows or Linux installation.
5. Remove the USB drive after installation, reboot and follow the first-run setup.

The [stable release manifest](https://ming.sca-hub.cn/api/onion-update/iso-release?channel=stable) is the source of truth for the current version, download URL, file size and SHA-256. Do not use the amd64 image on 32-bit x86, ARM64 or other architectures; those adaptations are released separately.

## Updates and recovery

Installed users can open **Settings → System Update** to check for and install official updates. Older releases may require the supported intermediate upgrade path. Do not bypass integrity checks or intermediate versions.

The 27.0.3 release candidate adds offline update package verification, switching/resuming between R2 and torrent delivery, Scallion account recovery and automatic rollback after a detected startup failure. These features are available once the corresponding official version is released. Offline updates require official signed update bundles; follow the system's instructions rather than treating arbitrary ISO files as in-place updates.

Password recovery requires setup in advance. After upgrading to a version that supports Scallion recovery, bind the device while you can still sign in and store an offline recovery code safely.

## Applications and hardware

The app store distinguishes official Linux packages, official web links and applications still undergoing verification. A Windows/macOS-only application is not presented as a native Linux application, nor is a music platform's website presented as integrated playback.

Ming OS is designed for older computers, but support for individual graphics cards, Wi-Fi adapters, printers, touchscreens and fingerprint readers depends on the specific model. Check the compatibility report and hardware diagnostics in Settings. For reproducible issue reports, include the OS version, device model, screenshots and appropriately redacted diagnostics.

## Development and contributions

Ming OS source code is released under [GPL-3.0](LICENSE). Third-party components follow their respective licenses. Official installation images are distributed from our website; GitHub Releases hosts source and release materials.

- [Developer guide](docs/MING_OS_DEVELOPER_GUIDE.md) (Chinese)
- [Contributing](CONTRIBUTING.md) · [Security reporting](SECURITY.md)
- [27.0.2 official release source and materials](https://github.com/bzm2008/ming-os/releases/tag/ming-os-27.0.2-sources-9bf7a20f919e)
- [27 series desktop and update technical documentation (27.0.2 source snapshot)](https://github.com/bzm2008/ming-os/blob/9bf7a20f919e00005965d8754c2124c396be555e/docs/build/ming-27-qinglan.md)
- [27.0.3 candidate full-image acceptance run](https://github.com/bzm2008/ming-os/actions/runs/53295079072)

Use the source and build documentation for the specific version. Historical build scripts on the default branch may differ from the official 27-series image. Run the relevant unit and contract tests before submitting changes; installation, update and permissions changes require physical or virtual-machine acceptance testing. Never commit credentials, private keys or user data.

Feedback and [issues](https://github.com/bzm2008/ming-os/issues) are welcome, as are pull requests.

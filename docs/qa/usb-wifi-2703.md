# USB WLAN family qualification (27.0.3 candidate)

**No physical success claimed; AIC driver/firmware not bundled.** The 27.0.2
real report shows `a69c:5721 aicsemi Aic MSC` and only lo/eno1 in nmcli.
Watermark labels said MERCURY, model typed U3X; official site has UX3 AX300 V1.0
(3.10–6.2 listed, [official driver](https://service.mercurycom.com.cn/download-2916.html)
2025-01-18). This is a probable chassis/brand match, **not** confirmed hardware
revision, AIC MCU, or operational VID:PID. See the
[official product specs](https://www.mercurycom.com.cn/m/product-696?type=spec).
Do not assume the V1.1 UX9/UX9H drivers (which list newer kernels) fit UX3.

## Families and evidence

Linux's signed distro kernel and matching Debian firmware packages are first
choice. Rebrands are matched by USB modalias and actual silicon, not manufacturer
text. A candidate alias or firmware file is not a successful connection.

| Family | Existing kernel modules to read back in CI | Examples of applicable product families; check exact revision | Additional gate |
|---|---|---|---|
| Realtek | rtl8xxxu, rtl8192cu, rtw88_8821cu/8822bu/8822cu as available | TP-Link/Mercury/D-Link/Tenda/UGREEN models with these chips | firmware-realtek, exact aliases, associate + resume |
| MediaTek/Ralink | mt7601u, mt76x0u, mt76x2u, mt7921u, rt2800usb | COMFAST, Netgear, ASUS and other MT7612/MT7601/MT7921 USB | firmware-mediatek, exact aliases and regulatory domain |
| Qualcomm/Atheros | ath9k_htc, carl9170 | WNDA3200/AR7010 and other AR9271 models | signed firmware-atheros + free firmware-ath9k-htc, firmware-carl9170 with notices |
| Broadcom/Marvell | brcmfmac, mwifiex_usb, libertas_usb | exact USB aliases, independent of the laptop's PCI controller | keep unredistributable PCI b43 blobs separate; do not bundle STA DKMS |
| AICSemi | no new module claimed | probable Mercury UX3, similar TP-Link/Tenda/UGREEN variants | exact AIC DC/DW/D80/D81/MCU variant and actual post-switch VID:PID; source audit, ABI/signed build, firmware redistribution and physical acceptance |

Sources: [Linux 6.12 Realtek module definitions](https://github.com/torvalds/linux/blob/v6.12/drivers/net/wireless/realtek/rtw88/Makefile),
[Linux 6.12 MediaTek module definitions](https://github.com/torvalds/linux/blob/v6.12/drivers/net/wireless/mediatek/mt76/Makefile),
[Debian mode-switch data rules](https://sources.debian.org/src/usb-modeswitch-data/20191128-7/40-usb_modeswitch.rules/),
[Debian mode-switch package](https://packages.debian.org/trixie/usb-modeswitch),
[Linux wireless AR7010 mode switch](https://wireless.docs.kernel.org/en/latest/en/users/drivers/ath9k_htc.html),
[Radxa AIC maintained packaging/release history](https://github.com/radxa-pkg/aic8800/releases)
includes 6.12 compile fixes; this is not license clearance or actual
Debian 13/6.12.124 validation by itself. OEM binary driver publication alone is not
redistribution permission. Audit individual firmware notices and upstream source.

## Implemented preparation (not active automatic switch)

This candidate improves Settings detection of exact USB radio modalias matches
by reading the current kernel module index. It reports pre-switch IDs AIC
a69c:5721, Realtek 0bda:1a2b, Atheros 0cf3:20ff, MediaTek 0e8d:2870 as known
storage-mode network hints, never as a working radio. Existing B43 and any
currently connected adapter remain independent. It stages only official signed
Debian mode-switch tools/data offline and masks upstream's broad automatic rule;
that rule also includes modems, phones and printers. No automatic eject, reset,
USB switch or arbitrary third-party binary in this candidate. Build readback
will check package files/notices and report each available kernel USB module,
aliases and exact firmware files. AIC's observed ID is absent from Debian's
20191128-7 data, so the stock package alone will not restore it.

## Promotion gate before activating per-device automatic switching

Use qualification.py on a real measured record, exact kernel release and
exact hardware revision/operational VID:PID from the approved recipe. The
synthetic tests verify fail-closed conditions, not RF. Store the measured record
with build hash and physical hardware evidence; no accepted record exists yet.
Add only a narrowly scoped udev device-add rule for each accepted ID and
revision. Dispatch through a bounded privileged service, no shell interpolation,
verify the current sysfs USB instance, bus and device number plus exact VID/PID,
storage-class interface, approved mode-switch data recipe checksum and approved
target ID. Reject unknown, generic placeholder 1111:1111, ambiguous storage,
mounted/live boot or installer target media, swap, device mapper/RAID holders,
busy or uninspectable block device and active installer lock; revalidate before
the one targeted request. Do not use wildcard manufacturer/device class,
`eject /dev/sdX` or USB port-wide resets. Do not re-trigger on operational ID
or failure; report and let the user replug or obtain help. Guard must be tested
with actual live and installed system, ordinary USB flash drives, USB boot
media, two adapters, printer, USB tether, hubs; no disruption to existing WiFi.

For AIC separately: verify vendor/revision package and legal terms (driver and
firmware independently), pin source revision, build with headers of exact
signed image kernel in isolated amd64 CI, compare vermagic/modinfo alias and
module signature, validate firmware path and MCU revision/loader; never disable
Secure Boot, use unsigned/DKMS auto install or fetch at first boot. If proprietary
firmware lacks redistribution clearance, provide a reviewed user-local install
path instead and plainly say offline operation is not yet guaranteed.

Physical release acceptance: live coldplug, live hotplug, network manager scan,
connect WPA2/WPA3 where supported, DHCP/HTTP, disconnect/reassociate, suspend
wake, installed cold/hotplug; with installer and boot media inserted prove disk
contents unchanged. Verify existing Ethernet/WiFi and USB phone tether remain
usable. Same image's A/B update/rollback and signed-module verification must
pass. Only after this evidence can the exact adapter/revision be claimed
supported; no promise that every product in a rebrand family works.

## 27.0.3 isolated ABI and package evidence

The released 27.0.2 build06 inventory has kernel **6.12.124+deb13-amd64**,
package 6.12.124-1. [CI 53279185137](https://github.com/bzm2008/ming-os/actions/runs/53279185137)
completed successfully on Jan 2. Exact signed Debian package SHA256:
`2bbd8b45735cb1bf3845dd36f0cf35260cbd3ddaacba6ed30415d54363d54326`.
All 16 inspected USB driver modules present were signed by the Debian kernel
build key; the actual Marvell Libertas module is usb8xxx, not libertas_usb.
These modules expose several hundred USB aliases spanning rebranded adapters,
not just one vendor. The tested base firmware package versions are 20250410-2.
The audit showed that ath9k_htc (AR7010/AR9271) and carl9170 (AR9170) exact
firmware requests were missing when only firmware-atheros was staged. Therefore
the ISO candidate adds [firmware-ath9k-htc](https://packages.debian.org/trixie/firmware-ath9k-htc)
and [firmware-carl9170](https://packages.debian.org/trixie/firmware-carl9170),
with required exact firmware and copyright readback gates. Both packages have
Debian source packages; ensure source receipts accompany distribution.
ZD1211 old proprietary firmware remains held pending further licensing/source
review. No physical RF or whole image test is represented by the inventory.

The exact Mercury official UX3 V1.0 20250118 archive SHA256 is
`d5f702762ed0b6156d63ff9642b45811064627208d829aef1bb563320fb2d050`.
Vendor DEB aic8800fdrvpackage 1.1.0 SHA256
`07e5c1ee9279ed77c74dc8c68d6b53345ea646d6287193bb0b0b3bc4cf19bfaf`.
Its USB mode rule explicitly matches a69c:5721 and uses eject of an sd*
device. This confirms its install-media identity, not a safe general switch
recipe. The archive contains DC-family firmware for several variants, with
no clear blob-specific redistribution right found. No OEM postinst was executed.

Radxa release [5.0+git20260123.5f7be68d-12](https://github.com/radxa-pkg/aic8800/releases/tag/5.0%2Bgit20260123.5f7be68d-12)
driver DEB SHA256 `7c5aba2de97922719076e11e1ab63cb0125c2aa8c7e3297881237190830083a3`
was statically extracted and compiled against exact 6.12.124 headers in an
unprivileged, networkless container. aic_load_fw, aic8800_fdrv and aic_btusb
all compiled, have matching vermagic and GPL module tag. Signers were empty,
none were loaded, no vendor firmware was included or tested, no physical
MERCURY post-switch ID or MCU was observed. The separate firmware package lacks
clear per-blob license evidence; do not embed the package. CI proof includes
JSON hashes, modinfo aliases, and compiler log but no modules or firmware.

Settings explicitly exposes a USB storage-mode compatibility dialog and can copy
only exact VID:PID, kernel release, and lack of wireless interface. When another
physical radio is present it remains independent; when PCI b43 is also present
its existing help stays available, plus USB identity in the diagnostic row.
For this user, temporary Ethernet or phone USB tethering is recommended until
the exact hardware revision is qualified. New drivers should not be downloaded
or run automatically from that dialog. Build completion and physical testing
are still necessary before release.

## User-local UX3 preflight and WorkBuddy physical acceptance

This follow-on candidate provides a separate USB compatibility button when the
machine also has a PCI b43 radio or another working WiFi. It allows the operator
to select an official UX3 V1.0 20250118 ZIP or its DEB from a local file/U drive.
Known file size and SHA256 must exactly match; unknown versions are not accepted
as matching. No archive extraction, network access, privileged helper,
firmware install or module load occurs. Linux O_PATH pins the selected inode
before opening a regular file; nonregular files, symlinks, changes during reads
and oversized files are refused. A match means file identity, not compatibility,
not authorization and not an installation. The OEM ZIP and DEB were tested as
actual private inputs and neither is redistributed by this candidate.

### Physical stage A (read-only; can be done now)

On William's Dell or a spare physical x86 machine, boot the already available
Ming OS Live image and photograph the Mercury device's on-device label (model,
hardware revision only; obscure serial). With ethernet and USB tether not
required for this step, connect the adapter and open Ming Settings → 网络与蓝牙 →
USB 网卡兼容说明. Copy the sanitized USB diagnostic. If the brand/revision differs
from UX3 V1.0, do not use the UX3 archive; obtain that revision's own official
package. A WorkBuddy operator can also run these unprivileged read-only probes:
```
uname -r
lsusb -d a69c:5721
lsusb -t
nmcli -t -f DEVICE,TYPE,STATE device status
mokutil --sb-state
```
If a command is unavailable, record its absence; do not alter Secure Boot or use
an unknown sudo password. Do not submit MAC addresses, serials, SSIDs, private IPs
or full journal dumps through the group. On a Windows machine already using the
device's appropriate official driver, use Device Manager → adapter properties →
details → hardware IDs to record the operational VID:PID, if present; Windows
operation does not prove Linux operation. Do not infer any one of the Radxa
modinfo aliases is the observed physical adapter.

### Physical stage B (requires a separately authorized spare system)

1. Use a disposable machine/partition, no personal data; back up before testing.
   Disconnect extra removable storage, keep the Live boot drive identifiable and
   prevent the active installer from running. Obtain vendor firmware use terms
   for the *exact* hardware revision and locally supplied file; do not ship opaque
   blobs in Ming OS. Confirm precise MCU loader paths/source and file hashes.
2. Build the independently reviewed, pinned AIC source for the exact signed
   kernel ABI. The 6.12.124 compile-only receipt is useful but is not a load
   receipt. Record all three module hashes, vermagic, signer, exact aliases and
   MODVERSIONS. For release, sign in controlled Ming release signing infrastructure
   and verify the running kernel actually trusts the signing chain. For a
   local-only pilot, use an explicitly authorized user-held signing key and
   physical MOK enrollment where supported; never disable Secure Boot,
   bypass module enforcement, or place a private signing key on the public
   machine/CI. Stop if kernel trust cannot be established.
3. Obtain a reviewed exact single-device switch recipe only after current
   sysfs interface class and immutable USB path/VID:PID match. Confirm no mounted
   partition, root/live/installer backing disk, device mapper/swap holders,
   open/busy storage, another matched adapter, or active installer; on any
   ambiguity, stop. Vendor's eject-all matching sd* rule is evidence, not
   acceptable production implementation. A separate authorized test can exercise
   one specifically selected device in a clean lab, then measure actual new
   VID:PID and driver binding. Never run a generic `eject /dev/sdX` or reset a
   whole hub; never automate the action until exact allowlist and refusal tests pass.
4. Verify actual operational USB ID against module alias and firmware loader
   revision. Test scan, WPA2/WPA3 as supported, DHCP, HTTPS, disconnect/reconnect,
   suspend/resume, cold/hotplug in Live and installed OS. Repeat with another
   working adapter, Ethernet, USB tether, a printer and ordinary disks.
   Verify no disk writes/removals and no disruption to those devices. USB boot
   and active installation must refuse switching. Test signed update/rollback
   across A/B slots. Pass the measured record to qualification.py; no fabricated
   record qualifies.
5. Only then enable a narrowly targeted reviewed mode-switch dispatcher and
   reviewed locally supplied firmware path, or default bundled firmware if
   redistribution rights are separately established. If any gate is unmet,
   keep diagnostic-only capability and official file identification. No ISO or
   OTA should imply the adapter is yet usable.

**Specific current blockers:** OEM kernel range is listed through 6.2;
newer source compiled but module is unsigned/unloaded; physical post-switch PID,
MCU identity, loader/firmware behavior, firmware distribution/terms, signed
installed A/B integration and radio tests are not yet demonstrated. No local
installation command is supplied until those evidence and authorization gates
are achieved.

# Ming OS Offline OTA Bundle v1

An offline bundle is a `.ming-ota` tar archive containing exactly two regular
files: `manifest.json` and one root-level `*.iso` payload. Directories, links,
device nodes, extra files, and nested payload paths are rejected.

The UTF-8 JSON manifest requires `schema`, `version`, `build_id`,
`update_type`, `base_version`, `payload`, `payload_size`, `payload_sha256`,
`trusted_comment`, and `signature`. The schema identifier is
`ming.update.bundle.v1`; version 1 accepts only `update_type: major`.

The release signer signs the canonical JSON with only `signature` omitted.
`trusted_comment` remains inside the signed data and must use the Ming OS OTA
namespace. The `signature` value follows the existing system OTA JSON
convention: the detached Minisign signature record consumed by
`minisign -V -p <release-public-key> -m <canonical-json> -x <signature-file>`.
Never ship or store the signing private key in the OS image or repository.

The validator checks the exact installed `base_version`, forward version,
build-ID/version agreement, payload size and SHA256, then the system OTA
Minisign public key. Version 1 accepts only major ISO updates on an installed,
healthy Ming A/B layout. Patch/minor packages and dual-boot/non-A/B installs
are rejected; they continue to use their existing supported update routes.

## Installed 27.0.3 client

Open 设置中心 → 系统更新 → 离线更新 → 选择更新包… and choose a local file,
including a file on read-only removable media. 扫描 U 盘 is also available.
If several files match, select one explicitly. A successful scan does not
install anything. 安装离线更新 opens a confirmation dialog with cancel as
default. A separate Polkit authorization precedes writing the inactive
system slot. Reboot is a separate action. Cancel during verification, at
confirmation or during authorization. Keep the device attached and the
computer powered on after authorization.

Use a plain uncompressed tar with two normal file headers, no PAX or GNU
extensions, at least two zero terminator blocks and at most 1 MiB of trailing
zero padding. A standard `tar --format=ustar -cf update.ming-ota manifest.json candidate.iso`
meets this layout. The maximum payload is 8 GiB and the UTF-8 manifest is
limited to 1 MiB. Duplicate JSON keys and conflicting signature fields are
rejected. If supplied, the architecture must be amd64. The detached
Minisign trusted comment must exactly match the signed `trusted_comment`.
An online ISO and its download manifest are not a v1 offline package.

`ming-update offline-scan --json PATH` reports `bundle_sha256`,
`signature_verified`, `source_device`, `staging_device`,
`staging_available_bytes`, `staging_required_bytes` and `space_ok`.
The space estimate uses the nearest accessible staging ancestor. The
privileged reader rechecks the actual staging directory before copying,
reserving 256 MiB beyond the signed payload size. It reopens the selected
source with the caller's file permissions, verifies the signed metadata
again and binds the payload and entire envelope to the confirmed digest.
Only one ISO copy is written to private staging under
`/var/lib/ming-update/ab-staging`. Small temporary signature files contain
no image bytes. The shared writer locks the A/B operation, checks pending
transactions, rereads the staged ISO checksum and verifies the candidate's
embedded identity, architecture, expanded size and account compatibility
before clearing the inactive slot. The previous boot slot remains the
default until the normal health checks finish.

The writer removes its temporary ISO on return. At boot and on authorized
retry, orphaned private temporary copies from interrupted transfers are
reclaimed. New receipts bind to the pending A/B transaction. The current
boot's public status exposes version and build only, never the selected
filename. Older retained-ISO receipts still require checksum readback.

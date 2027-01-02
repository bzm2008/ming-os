# OTA R2 acceleration (isolated candidate)

Base: 88076bee2dadcfba1982806bf683d6c0692c1ca5. No deployment, new production data,
large network download, update staging, or source server changes.

## Integration
Existing ming-update check/download uses immutable verified snapshots, Minisign
release key, schema, eligible channel/route/version and signed mirror candidates.
Only the major ISO on the already allowlisted downloads.sca-hub.cn original origin
can attempt acceleration. SHA-addressed /ota/<sha256>.iso or named
/ming-os-*.iso only; no query/secret/redirect/alternate host. Existing other URLs,
small <32MiB objects, configured HTTPS/all proxy, absent second IPv4 DNS candidate,
and complete-size damaged caches retain existing paths. No hard-coded CF address.

The existing mirror helper resolves up to two current public IPv4 DNS answers,
compares exact non-zero <=1 MiB Range 206 responses (content range, length,
identity encoding, strong ETag and sample digest); HTTPS verification retains
the real SNI/Host. Two 16 MiB chunks maximum simultaneously, bounded deadlines,
measured standby selection on failures and throughput changes. No credentials,
telemetry, system routes or DNS configuration changed. Complete contiguous batches
are appended to the original checksum-named .tmp, fsynced; no second image.
A killed or dropped transfer can resume from the existing prefix. Final helper
SHA256 and existing shell size/SHA256 checks are both required before final name
and downloaded receipt. A whole mismatch truncates only new appended bytes and
falls back to the existing standard downloader's corrupt-prefix repair.
Network/Range/unsupported failures return to existing wget and signed mirror
fallback; TLS/HTTP denial/redirect/identity failures stop this accelerated R2
candidate rather than try alternate IPs, leaving existing signed mirror policy.
No HTTP certificate switches, no explicit proxy bypass, no account/entitlement
changes. Plain APT signed patch/minor packages are not ISO payloads and keep
their original APT/policy implementation. A/B, OSTree, backup, offline bundle,
install and rollback code unchanged. Old clients continue normal download until
installed with the updated client.

## Evidence and remaining gate
The test module uses disposable HTTPS certificates for the actual downloads.sca-hub.cn
name (trusted only by test context), two mapped loopback servers (no external
requests), real TLS SNI/Host and exact Range handling; interrupted batch, resumed
prefix, standby, malformed range, wrong ETag, corrupt full hash, denial,
redirect, untrusted certificate and proxy skip tested. The actual extracted
shipped shell signature verification and download dispatch invoke real Minisign
with disposable keys and the same helper parser and TLS range implementation.
Wrong/missing/tampered signatures are denied before transport. Small fixture
threshold/chunk size and Bash 3 compatible lowercase digest syntax are adjusted
only in the test harness. Ordinary wget fallback uses a fixture transport;
existing Linux wget/TLS tests remain unchanged. This is not an installed Linux
A/B OTA result. Before formal integration: test exact merged ISO in an isolated
Ming OS Linux VM with actual GNU wget/TLS, real signed preview/stable entitlement
workflow, interrupted/restarted download, storage-full and rollback; confirm
RAM/cpu and low-memory behavior. No production sign/push from this branch.

Rollback before publication: revert this commit (asset helper and single shell
branch). Existing normal CDN/Gitee/GitHub and APT behavior unchanged. After a
future release use existing signed OTA release and rollback procedure; do not
replace installed release scripts ad hoc.

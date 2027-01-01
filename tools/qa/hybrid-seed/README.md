# Ming OS 27 future hybrid seed candidate (disabled)
**Not public, not deployed.** Candidate uses one pinned WebTorrent node service
with native TCP/uTP and Node native WebRTC (node-datachannel). One whole-file v1
torrent and the very same raw bencoded info object are shared by all clients.
Native clients discover TCP/uTP through standard native HTTPS tracker; browser
clients negotiate WebRTC through WSS. Adding discovery and BEP19 url-list to
top-level metadata does not change infohash. WSS is not an HTTP/UDP peer
tracker and native-only testing does not imply browser WebRTC worked. A browser
and a native peer need not talk directly to each other: both can talk to the
same hybrid seed. A normal peer cannot accept a WebRTC-only connection.

Proposed, **not currently routed**:
- Native announce: https://downloads.sca-hub.cn/ota/tracker/announce
- Browser signaling: wss://downloads.sca-hub.cn/ota/tracker/ws
- R2 HTTPS fallback: exact ISO URL from existing signed release manifest,
  checksum-addressed preferred.
- Descriptor at `/ota/<iso-sha256>.torrent.json`; torrent at
  `/ota/<iso-sha256>.torrent`. Match OTA signer contract; descriptor full
  SHA-256, size, filename, torrent SHA-256, v1 SHA-1 infohash, exact URL,
  schema_version 1, trusted_comment 'Ming OS OTA Torrent v1' and signature.
  Publishing is a separate approval. The seeder holds **no signing key**.
  Root operator must verify existing signed release metadata and the exact
  signed torrent sidecar before populating root-owned config. Candidate checks
  every torrent piece, size, full ISO SHA256 and metadata; no dynamic paths
  or uploads, no automatic seed creation. DHT/LSD/PEX/NAT discovery disabled.
  R2 fallback never counts as positive peer transfer in QA.

## Operational safety / prerequisites
Keep independent runtime `/opt/ming-hybrid/runtime/node22/bin/node` (exact
22.19.0 plus reviewed upstream runtime checksum); pinned dependency tree
`npm ci --omit=dev --include=optional --no-audit --no-fund` in isolated
staging. Future operator must re-review dependency advisories and CVEs before
deployment/re-pin and rerun the evidence. No mutation of system Node20, PM2,
users/services, existing interface/firewall/cloud security group, CrossDesk,
TURN, FRP, Tailscale or QQ is authorized now. The service does not install,
open, or configure those items. Existing disk ~3.9 GiB free is tight; stage
only one release file without duplicating it, then preflight refuses disk
<1 GiB free after all staging or if host MemAvailable <512 MiB. No new builds
or packages on Mac. Aliyun must have verified `ip` + `tc`; failure is a hard
stop and never permits a fallback to shaping the host interface.

Candidate reserved peer port 51440 TCP and UDP, WebRTC UDP 42000-42127,
tracker TCP 18081 strictly internal. Existing traffic must remain unchanged
including signalling TCP9099, TURN3478 + dynamic TURN ports, FRP7802 tunnel,
QQ/website, Tailscale UDP40000. These proposed ports were absent in the
read-only snapshot; re-check at any future deployment. Never use existing
host ports/interface to implicitly test. Separate service UID, immutable
root-owned config/code/ISO (readable by service group, nonwritable), no
capabilities, no production credentials, private network namespace with
only loopback + a dedicated veth. No autostart/enable. `.disabled` files
are templates, not an installation or instructions to change production now.

For authorized future deployment only: use independent namespace
`/run/netns/mingseed`, service veth `mingseed0` (example namespace IP
10.206.24.2; host proxy 10.206.24.1). Reserve only reviewed address range.
Ingress from reverse proxy only on internal tracker port; proxy maps EXACT
paths /ota/tracker/announce→/announce (raw query bytes intact, no caching)
and /ota/tracker/ws→/ws (HTTP/1.1 Upgrade, no caching, strip untrusted
X-Forwarded-For and supply proxy-generated source). Explicit TLS required;
Cloudflare/R2 alone does not expose a seed daemon. An operator must first
verify domain routing, HTTPS proxy path and China ICP/service constraints.
Public TCP/UDP and ICE reachability still need explicit approval and external
tests. Restrict forwarding to candidate's dedicated IP and approved ports;
allow established responses, deny namespace access to host services,
cloud instance metadata, private/LAN addresses, and other destinations.
Do not bind or repurpose any existing port. WebTorrent outbound peer dialing
must be constrained to public addresses and approved network policy; protect
against tracker/ICE-advertised private or metadata candidates. Isolated test
uses no default routes/no outside communication. Direct RTC may be blocked
by strict NAT; no assumption of existing TURN usage or public ICE. Never
silently use CrossDesk TURN. If direct RTC isn't feasible, use R2 fallback.

**One aggregate cap**, not per-peer: one WebTorrent Client with one shared
uploadLimit=12*1024*1024 bytes/s for native and RTC. Independent wire ceiling:
the separately provisioned dedicated namespace veth root TBF must be
`rate 100663296bit burst 256kb latency 150ms` (12 MiB/s, bounded burst).
Only its veth egress (all seed/tracker/protocol overhead) is capped; no
host-interface shaping. Candidate service refuses to start without positive
preflight of both namespace and qdisc. Limit clients to 32 (max 64 permitted)
and tracker caps; CPU45%, MemoryHigh240MiB/Max300MiB, 512 FDs, no swap;
logs only aggregate state, no IP, peer IDs or SDP. Rate limiting is not a
guarantee of purchased uplink speed or zero impact under actual workload.
Further future authorized real external load test + monitor CrossDesk
latency and host resources before enabling download advertising. Abort if
resource pressure, error, peer checksum mismatch, route leakage or other
service health changes.

Rollback order, once a future deployment is approved: first turn off
signed/verified tracker feature exposure on website/OTA while keeping
R2 HTTPS download; stop only this dedicated service, remove only its proxy
routes and explicitly recorded candidate-owned firewall/DNAT entries,
destroy only candidate namespace and veth after confirming no other PID
uses them; leave all pre-existing interfaces and rules intact. Preserve
immutable original ISO/metadata. Compare exact before/after service
identity/PIDs/ports/firewall snapshots, test R2 and remote services.
Never flush firewall/qdisc, restart existing services, or use shared
production config rollback to undo this candidate.

## QA
`node --test contracts.test.mjs` (no npm install needed if Node22 available).
Dedicated GitHub workflow `.github/workflows/ming-hybrid-seed.yml` only
runs this isolated branch. A synthetic 32MiB AES-CTR file (not the ISO),
two isolated Linux network namespaces, Debian libtorrent and real Chromium
ensure no route to production. First two simultaneous native/RTC downloads
run without a kernel cap and exercise shared application limiter; uTP
independently; then stop seed and verify separate HTTPS range fallback.
CI assertions and report require final SHA256, transport evidence, overlap
and cap, memory, wrong-hash tracker rejection, successful fallback, qdisc.
A CI failure is not evidence of complete interoperability. No tests here
establish real public Aliyun routing, strict NAT or production authorization.

2027-01-01 checkpoint: [QA-results.md](QA-results.md) records the successful
same-instance TCP/uTP/RTC transport evidence and the successful synchronized
64MiB pair-only run, exact capped veth measurements, and limits of the failed
automatic built-in fallback. The latest request token runs only synchronized
pair QA; prior 32MiB standalone transport evidence remains the separate
historical run. The website / OTA explicit R2 fallback is a separate test.

**Split branch supersedes old combined production example.** In this
candidate, production tracker and seed must be separate. See
[SPLIT-PREFLIGHT.md](SPLIT-PREFLIGHT.md), `deploy/seed.split.disabled.json`,
`deploy/tracker.split.disabled.json`. Old combined topology was only a
local fixture and cannot be enabled for production.

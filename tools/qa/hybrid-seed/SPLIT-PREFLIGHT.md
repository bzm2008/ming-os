# Read-only production diagnosis and split deployment candidate — 2027-01-01
**Not deployed; no router, firewall, DNS, Nginx, tunnel, package, signing, or
ISO-copy action performed.** This is a separate candidate ref based on the
previous isolated hybrid QA, not a production launch authorization.

## Account and traffic
Existing Beijing 39.106.98.221 Alibaba Cloud SAS instance: read-only official
`ListInstances` with approved OAuth profile returned exact plan
`swas.s.c2m2s40b1.linux`, PrePaid, NORMAL, running, 2vCPU, 2GiB, 40GiB
system disk, BGP 200Mbps peak, one IPv4, expiry 2027-04-17T16:00Z.
`ListInstancesTrafficPackages` returned empty (no fixed quota/remainder).
Exact `ListPlans` entry has no Flow field; fixed-traffic control plans do
have Flow=1200/1500/2000. The official specification explicitly says
**no fixed monthly data transfer plan; no traffic charge** for this exact
model, 200Mbps peak:
https://help.aliyun.com/zh/simple-application-server/product-overview/instance-families/
The plan's included traffic is not a promise of sustained 200Mbps.
At 12MiB/s=100.663296Mbps: 42.1875GiB/h (45.2984832 decimal GB/h);
theoretical incremental outbound traffic charge under this exact plan is
¥0, not including services outside it. No upgrades, purchased bandwidth,
paid TURN, Cloudflare Worker plan/API calls or new subscription authorized.
No “remaining bytes” value exists for this plan. Keep a bounded service
even though traffic itself is unmetered, since other users/services share
the same CPU, memory, disk, NIC and actual uplink.

## Released identity (non-published)
Original NAS torrent only 9,187B was streamed to memory. Original SHA256
4e120b1f0339f498ec290964359412a7cd3c5d8b079cf174f3087128cb313c7d.
In-memory canonical wrapper (not written/signed/published) now exactly
9,262B, torrent SHA256
f6bcedaf4dd8bdc293e8f79a5901c4f3b748747268a46152554a9c0f01553b69.
v1 infohash unchanged a0a4fc228669e81f750dc973b834c1bb4857fce5; 8,972 raw
bencoded info bytes exactly equal, 1,860,415,488 bytes, 4MiB ×444 pieces,
filename ming-os-27.0.1-amd64.iso. Full official ISO SHA256
74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a.
Exact proposed trackers:
- https://ming.sca-hub.cn/ota/tracker/announce
- wss://ming.sca-hub.cn/ota/tracker/ws
R2 webseed byte-for-byte preserved:
https://downloads.sca-hub.cn/ota/74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a.iso
No change to original ISO, signed release or manifest. Descriptor is a
future separately reviewed signed wrapper; signer keys never on seeder.

## Physical host boundaries and why split
Alibaba Cloud's official FAQ says Cloudflare/CDN proxying a website whose
origin is actually China mainland does not waive filing:
https://help.aliyun.com/zh/icp-filing/basic-icp-service/support/faq-about-icp-filing-preparations
Therefore do not proxy Beijing's HTTP/WebSocket tracker via Seoul to dodge
filing. Put the actual signaling tracker on existing Seoul server
43.131.242.30. Put only the hybrid native peer/RTC **data seed** on Beijing
and verify P2P service compliance before opening it. No HTTP origin on Ali,
no CNAME/DNS changes, no media tunnel or proxy through Seoul.
Both clients use existing `ming.sca-hub.cn` HTTPS/WSS vhost, with one tracker
object for one allowed v1 infohash and separate native/RTC transport peers.
Payload travels directly between Ali and peers; no Seoul ISO copies.
Keep all `downloads.sca-hub.cn` R2 paths and existing formal objects untouched.

Read-only actual Seoul: cloudflared service active; authorized cloudflared
list/info confirms scallion-origin tunnel 4 edge connections, connector
origin 43.131.242.30. Nginx `ming.sca-hub.cn` existing vhost, TLS 200, no
candidate 18081. Available disk ~19GiB, RAM ~2.4GiB, Node22.23.5 present.
No Tailscale interfaces on Seoul or Beijing (cannot assume an overlay path).
Mac has no installed Wrangler or existing Worker-specific auth config; no
new route or account login. Prefer no Worker at all; same existing Seoul
vhost is sufficient in design. Actual Cloudflare tunnel's vhost ingress
mapping still must be verified; don't assume route identity from cloudflared
process existence alone. Existing main site access unchanged.

Future exact Nginx locations, not an installation: `location = /ota/tracker/announce`
to loopback 18081 `/announce`, GET only; raw percent-encoded query untouched,
no cache or request logging of peer IDs/infohash. `location = /ota/tracker/ws`
to loopback `/ws` with HTTP/1.1 and explicit Upgrade/Connection headers,
bounded 10s handshake and reviewed idle timeouts matching tracker interval.
No prefix/wildcard or root behavior change; all other methods/paths denied in
these two locations only. Existing `real_ip_header CF-Connecting-IP` trusts
Cloudflare published CIDRs, not cloudflared loopback in the inspected global
config. For this tracker alone, verify actual Nginx immediate socket and
trusted Cloudflare origin via realip original address and a controlled client.
Allow only verified Cloudflare ingress or verified local connector path;
do not trust arbitrary direct-origin client-supplied CF-Connecting-IP/XFF.
Rewrite X-Forwarded-For to one validated actual source address, do not
append `$proxy_add_x_forwarded_for`; strip other client-supplied identity
headers. Backend requires loopback proxy + one valid nonprivate source IP;
if correct source identity can't be demonstrated, fail closed. Test a
spoofed forwarded header against direct Seoul IP: must never impersonate a
seed/peer. Tracker no public 18081, no UDP tracker, no media listener,
one hash only, no scrape/relay, 64KiB WS max frame, 30 offers, 60 returned
native peers, 128 sessions, bounded source/global announcements. Source
identities and SDP never logged. Separate user and runtime, loopback-only
network policy; no production credentials, no ISO, no paid TURN.

## Beijing resource/immutable seed
Read-only actual: AliLinux3 x86_64/glibc2.32, about 839308 kB MemAvailable
at preflight, roots 4,090,871,808 free exact bytes, 2,024,067 free inodes.
Existing Node v20.20.2 / PM2 + FRP + CrossDesk + TURN + Tailscale + QQ
must not change. Existing 14 cloud firewall entries unchanged. Host ip/
iptables/nft/unshare/nsenter available; iproute-tc is NOT installed, no
independent Node22. Kernel forwarding=1, FORWARD policy DROP, Docker
DOCKER-USER chain currently only RETURN; never flush or replace them.
Only later authorized staging: review pinned Node22 binary security/current
version and npm lock against AliLinux3/glibc2.32/native add-on ABI, separately
install/test in /opt/ming-hybrid/runtime, not system Node. CI's exact Node
22.19.0 is a lab pin, not unconditional security approval. Obtain verified
official runtime and npm production-only dependencies into private staging;
strict CPU and disk limits; no compile on this tight host. Verify exact actual
`du` and native WEBRTC/UTP support before staging ISO. With one ISO remaining
2,230,456,320B (2.077GiB). Keep ≥1GiB after all files; therefore runtime+
deps+tc+temporary peak budget at most 1,156,714,496B, re-check live disk.
Do not duplicate source file or store it on Mac. Only once authorized:
pull exact signed R2 URL to private same-FS .part; enforce max size and full
SHA plus all pieces; atomic rename to
/var/lib/ming-hybrid/seed/ming-os-27.0.1-amd64.iso, root-owned 0440 with
trusted group. Existing `verifySeedFile` and immutable `readOnlyStore`
open O_RDONLY|O_NOFOLLOW, match inode/size/mtime/ctime, piece SHA1 and whole
SHA256, no write or delete. No second full copy. Stop on mismatch, space,
permission, ABI, or dependency failure. Keep data file absent until approved.

## Future bounded peer network, public acceptance, rollback
Candidate namespace /run/netns/mingseed has lo + only dedicated mingseed0
veth (10.206.24.2), host side 10.206.24.1. No root privileges/capabilities in
seed. Kernel hard TBF egress on **that** veth only, 100663296bit/s =
12582912 B/s, 256KiB burst, 150ms latency. No shaping eth0, CrossDesk, Docker,
TURN, FRP, Tailscale. App global limit one client, max 16 connections to
start (bounded max32), CPU45% MemoryHigh240MiB/Max300MiB no swap. Distinct
rootless systemd unit, no autostart until separately reviewed health gate.
Public native peer port TCP+UDP 51440; RTC UDP42000–42127 max128-port
allocation, no RTC TCP/TURN. No public 18081. Pre-existing CrossDesk TCP9099,
TCP/UDP3478, dynamic UDP50000–50100, Tailscale UDP40000 are never shared.
With Ali NAT, preserve source ports for those candidates via namespace-specific
SNAT and same-port DNAT from approved public IP; ensure actual server-reflexive
ICE public candidate of 39.106.98.221:42000–42127 via solely STUN (not TURN),
official Cloudflare free STUN endpoint stun.cloudflare.com:3478, and
selected UDP data channel proof. Browser P2P capability cannot be claimed
from private-only candidate. Local CI expressly has no STUN/outside route.
No permanent public opening until specific later approval and actual tests.

Minimum firewall design (no executable host changes yet): review exact
existing iptables-nft chain order; insert only uniquely named candidate-owned
jumps strictly scoped to dedicated veth and seed address, not a default,
flush or Docker rule replacement; allow established replies and only
reviewed inbound public peer/RTC ports with exact DNAT, initial canary
allowlisted tester source CIDRs. Namespace egress denies host routes,
private/LAN/loopback/metadata (including 100.100.100.200), link-local,
CGNAT/special/reserved/multicast and IPv6 absent tested IPv6 policy. Allow
only exact service DNS destinations/resolver, HTTPS/WSS tracker on fixed
host, STUN only reviewed UDP endpoint (resolve safely), public peer TCP/UDP
with rate, connection limits. SDP/malicious peer endpoints must not bypass
kernel deny policy. Never give arbitrary public reverse proxy / relay
access. Confirm ordinary native tracker sees actual seed public address
and exact 51440 (not Seoul connector IP); test public RTC ICE candidate,
native TCP/uTP and same full hash from outside, no R2 fallback during
positive peer tests, robust error fallback on strict NAT. Review service
operation only in actual host after separate authorization; use 32/64MiB
synthetic fixture first, externally limited allowlist/TTL, verify unknown
hash, spoofed XFF, private-IP SSRF, wrong path, wrong port, no other service
changes. Capture before/after socket/PID/firewall/route snapshots; compare
real CrossDesk/Tailscale latency/loss and QQ/FRP health. Start with
synthetic bounded traffic short intervals; stop only this seed if RAM
<512MiB, root free <1GiB, swap or CPU stalls, remote health degradation,
incorrect hash, public-route leakage, abnormal tracker requests. 12MiB/s
is hard max, not guarantee, and may need automatic stop / reduced qdisc
after explicit safe plan. Maintain R2 direct fallback during all tests.
Actual R2 HEAD 200 length correct but 0–0 range request unexpectedly
returned 200; abort wrong Range immediately and verify 206 before using
ranged rescue. No built-in WebTorrent webseed fallback claim.

Rollback: first stop exposing torrent feature metadata, keep existing R2
HTTPS original release. Stop only seed and tracker units; remove only two
exact Nginx tracker locations and reload after test of original config and
unchanged site/paths (no global rollback). Remove exactly recorded added
cloud firewall rule IDs and dedicated host jump/chain/namespace/veth,
keeping original rules/ports. Stop only candidate watchdog. Preserve
original immutable signed files and metadata. Compare before/after
snapshots; never restart or alter CrossDesk/TURN/FRP/Tailscale/QQ,
other Node/PM2, public site or current release. No paid purchase in plan.

## Isolated split-role acceptance (completed 08:56 Beijing)
First candidate c93efb5a, CI 53065012938, verified artifact 18370707350
SHA-256 92a20a69876dcd70cf4ab5fc1936325beb8e83fd194068462ef09e1457b0c877:
actual same-hash native TCP and Chromium RTC/UDP full 64MiB succeeded,
HTTP unknown hash and three malicious WS inputs rejected, but suite exit
143 from TERM sent to a shell wrapper not the real child. No overall
pass claimed. QA-only follow-up 768056e1 uses exec in each background
process, and samples separate tracker interface counters, same service
code. CI **53065428006 passed** (job164320198904). Artifact 18371775765
31,029B, 16 files, SHA-256 verified in memory
178050ad1588721ca34e08d7efb8477aeb30ce5afacc74196c03aa05cb8c2ef7,
report.json SHA256
048f55cd627ec29168a5afaf3fd40614d7d417e8fbd57e93a3ce1489e384ccbe.
No production data/files copied in QA. Three independent no-default-route
Linux network namespaces connected by disposable runner bridge:
tracker10.206.23.3, seed10.206.23.1, test clients10.206.23.2. No external STUN,
NAT or real public proxy chain verified; shared lab filesystem but tracker
config has no ISO/data path and media ports absent.
- Same 67,108,864 bytes and SHA256
  86d30561aefd5cd1ccbd25eccb50461ca71c1315dd13dfcd548816a0a357171f
  in true Chromium WebRTC/UDP and independently libtorrent TCP.
  Shared infohash b2a75d69c007917789846b4ab664d35791c2456a. One real browser
  DataChannel, getStats 67,162,264 bytes, TCP 11.301s; actual receives overlap
  11.196s. No webseed traffic. Independent previous combined-mode actual
  uTP proof 53000429026, not a fresh split-role uTP full transfer.
- Tracker namespaces differ from seed; tracker had only .3:18081,
  no native/RTC peer port, seed had no tracker port. Native HTTP announces
  6 / WSS 11, four negative HTTP/WS rejected (unknown hash, scrape,
  malformed peer ID). Tracker actual interface counters RX36,900/TX36,572B
  signaling only, peak RSS 88,670,208B (84.56MiB).
- Dedicated seed interface TBF hard 12,582,912B/s,
  peak actual 12,493,057B/s across 2,072 0.5–2s sampled windows
  (11.9143MiB/s), 141,774,299B measured interface TX incl payload/overhead;
  qdisc 144,776,639B, 197,045 overlimits, 0 drops/backlog,
  peak seed RSS148,344,832B (141.47MiB). Both services stopped cleanly.
- Native and browser received from the same externally discovered hybrid
  seed and tracker, not the same transport or browser built-in webseed.
  No production/Cloudflare/actual Ali changes in this work. Root separately
  began one approved private stage of original ISO; this agent did not
  access/write that staging directory or duplicate/download it.

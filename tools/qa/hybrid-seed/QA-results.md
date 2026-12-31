# Hybrid seed acceptance checkpoint — isolated only
Beijing 2027-01-01 00:43. No production service deployed, no signed descriptor
created, no R2 object/route/firewall/API/other service changed.

## Positive real interoperability
- Run 53000429026, exact production-service candidate 0aa3f62e; artifact
  18345191031 SHA-256
  d2c524efbb555c3dee41089d3a47985d9f9d26c4d1e1e486b5a4960314327a41
  (verified in memory). One Node 22.19/WebTorrent 3.0.21 client; full synthetic
  33,554,432-byte file, digest
  a18f355218e1261bb5f358b2bd2b6d33b923e9eb09484992794f7633dc410d53,
  same v1 infohash 8895d1c5aa7b16241b0dc5f9e3221453ade3272c.
  Independent libtorrent 2.0.10 TCP in 2.435s, uTP in 2.839s; real Chromium
  RTC/UDP 33,554,432 payload bytes, one actual data channel, 33,581,208
  getStats bytes: every client completed same SHA. Server recorded
  each transport 33,554,432 bytes and rejected an unknown hash.
  First pair connection timing did not overlap; native finished before
  RTC connected. Separate browser built-in HTTP webseed fallback timed out
  (no Range requests). The suite was therefore correctly marked failed, not
  misrepresented as an overall pass.
- Pair-only follow-up run 53001358959, tested commit
  6a7d8e1b15a1f4a02dc7152a0c26628c1877f0f7, job 164108120024, **passed**.
  Artifact 18344248136 (27,868 bytes, verified SHA-256
  2446f8771337e7dcefdd6232b986d9911735b486831a723f42a712251fc512ab);
  report.json SHA-256
  74dca3d5d644a189929d392cee63c5ed22630aedc5045bc8086ef65a8f727567.
  Two simultaneous 67,108,864-byte synthetic downloads: libtorrent TCP
  11.709s, Chromium actual UDP WebRTC one channel, 67,162,264 getStats bytes.
  Both independently SHA-256
  86d30561aefd5cd1ccbd25eccb50461ca71c1315dd13dfcd548816a0a357171f
  and same v1 infohash b2a75d69c007917789846b4ab664d35791c2456a. The
  browser connected before native was started and had zero payload until
  released. Actual client receive counters overlapped 9.994 seconds.
  No webseed request or bytes. One same server instance recorded exactly
  67,108,864 bytes for each transport and shutdown cleanly.
- Actual dedicated veth egress: fixed 12,582,912 B/s (12 MiB/s) aggregate
  TBF, 262,143-byte token burst, 149,999 µs latency; across 1,164 sampled
  windows 0.5–2s, peak 12,521,388 B/s (11.9413 MiB/s). Measured interface
  total 141,254,594 B includes packet and signaling overhead (128 MiB
  payload); qdisc itself saw 144,248,684 B, 112,432 packets, 193,879
  overlimits, zero drops or backlog. RSS peak 143,925,248 B (137.26MiB).
  Window assertions allow documented fixed token burst plus 5% timing
  uncertainty; actual measured peak was below the nominal cap. The
  application has one shared ThrottleGroup but piece/wire callback counts
  may represent buffered bytes; do not treat them as throughput. Proof of
  the hard service aggregate is from the dedicated kernel veth under actual
  overlapping transfers, not the application-only first attempt.
- Full source contract suite 6/6: bencode identity/unsafe formats, file
  size/SHA/piece verification, read-only immutable chunks, disabled config and
  exact limit, libtorrent default numwant 200 → parser 82 → bounded response
  60 with unknown-hash, malformed query, duplicates, and offer limits intact.

## Released-file identity (read-only, no publication)
Read only 9,187B NAS experiment torrent, not the ISO. Original torrent SHA256
4e120b1f0339f498ec290964359412a7cd3c5d8b079cf174f3087128cb313c7d,
infohash a0a4fc228669e81f750dc973b834c1bb4857fce5, size 1,860,415,488 bytes,
4MiB piece length, 444 piece hashes, canonical filename
ming-os-27.0.1-amd64.iso, exact known canonical R2 webseed. In-memory adding
only two proposed tracker tiers and preserving exact canonical webseed
produces 9,277B unsigned torrent
c68edfcb85f445e375be2f7438b930f0e8f314650b6a8b5cac897a8b3f6df089
with byte-identical raw info and identical v1 infohash. No such output saved,
signed or uploaded. Website and OTA may independently validate signed release
metadata through separate approved future work.

## Cleanup / actual host boundaries
CI used disposable GitHub-hosted runners, unshare isolated network/mount,
dedicated veth only, no default route in either lab namespace, explicit
rootless seed process. Final seed emitted stopped, HTTPS fixture shut down
with zero requests, test supervisor waited, and CI cleanup completed. Test
artifacts contain only lock/logs/report/identity/qdisc data, no ISO or
synthetic payload. No dependency installation/ISO download on Mac; sparse
source tree about 212KiB, original branch and other worktrees untouched.
Aliyun after tests (read-only via existing authorized SSH alias): 3.9GiB
disk free; ~733,416kB available memory; original Node v20.20.2 and PM2
PIDs 1857/672113/672224, FRP PID2470, TURN3546618, Tailscale3590865,
CrossDesk3972111, existing Node app PIDs present. No proposed peer/tracker/RTC
listening ports, /etc/ming-hybrid absent, /run/netns/mingseed absent. No
host interface, firewall, reused TURN, runtime or production service action.

## Not yet verified / release blocker
The test is an isolated lab, NOT external public ICE/NAT/China-network or
Aliyun production routing and load acceptance. The service must remain
disabled until separate authorization verifies independent runtime/dependency
security review, storage headroom, required ip/tc tools, actual minimum
namespace-specific ingress/egress policy (including SSRF/private/metadata
blocking), HTTPS/WSS routing and signed manifest/sidecar, rollback, and
co-existence with remote-desktop latency/service health on real uplink.
Namespace-specific public routing/firewall provisioning is documentation,
not a deployed or verified executable firewall setup. No production
bandwidth/cost guarantee. Use website/OTA explicit authenticated HTTPS
R2 fallback: in this lab automatic built-in browser webseed path did not
work; do not enable it on that basis or report a pass. Outside isolated QA,
a browser without reachable direct WebRTC may still need HTTP fallback.

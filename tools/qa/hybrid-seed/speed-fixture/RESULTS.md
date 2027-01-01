# Single browser WebRTC sender buffer / RTT diagnosis (not production)
2027-01-01 Beijing 12:44. Source-only review and disposable CI. The current
user's download was not interrupted. No production settings, firewall, limits,
runtime, website branch, or actual ISO traffic changed by this task.

## Existing production path
Website 343505c's exact vendor SHA256
83e64ec0d8428ec6e0d6429b8f685121c6a877d3c441a36d1ca30413583642c7 uses
**128KiB** torrent request blocks (stock WebTorrent version 3.0.21 uses 16KiB).
The production server allows up to128KiB blocks. Official metainfo pieces
are 4MiB, which is distinct from transport blocks; no metainfo change proposed.
Browser options have no downloadLimit, maxConns12 is a peer count, and
maxWebConns2 only applies to webSeed (disabled). One actual WebRTC peer.
Server has one global upload limit 12MiB/s + independent TBF on its dedicated
veth, not a guarantee per peer, no per-user 2MB cap. The root observed
1.4–1.9 MB/s actual payload, TBF overlimits unchanged, no backlog/drop,
CPU45% cgroup quota hardly hit. Prior native BT success ~10.929MiB/s is
a different TCP transport/time, not proof current WebRTC should match.

Exact seed c9861bf8 locked simple-peer10.1.2 lite.js has
MAX_BUFFERED_AMOUNT=64KiB and pauses its stream write callback after
DataChannel send if bufferedAmount exceeds that, resuming at the low
buffer event. webrtc-polyfill1.2.2 forwards threshold and events to
node-datachannel0.32.3. Ordered reliable single SCTP data channel, congestion/
RTT/fragment retransmission affect pacing. BufferedAmount is queued bytes
and cannot be equated with SCTP in-flight cwnd or a hard bytes/RTT limit.
WebTorrent adaptive request pipeline is 2+ceil(duration×wire speed/blockLen)
for 0.5–1s durations (honors positive peer reqq); no fixed2MB/s limit.
OPFS receives full4MiB pieces after SHA1 and uses createWritable/write/close;
64MiB pending cap fails closed to fallback, not a throttle. Full SHA256 and
target transaction performed *after* P2P download, not a concurrent fixed
rate cap. Seeder has 1-slot cache fetching whole piece then slicing ranges;
single peer default sequential selection. At root's production 30s read-only
sample payload45,224,329B, rchar41,982,715B/read_bytes41,943,040B, no major
fault delta (99→99), pgpgin/out10,362/10,397 pages, cache stable about242MB,
failcnt+1,074, inactive_file193.6MB. No evidence of excessive disk rereading
or major fault surge; cgroup cache/reclaim may affect micro latency, but
cumulative failcnt is not OOM or proof of current rate bound.

## Controlled comparison
New independent QA branch from production seeder c9861bf8, paired trial
commit 9dec5f1b. Exact copied 343505c production module and vendor
(QA only): transfer SHA4ca21830e08136ed142a46f78aa1131293fed5b86da10eaff7d13a1bd1f2e938,
contract SHA62b84bedb543e862f4d2f70093da31ea0f77961c48882bf3389d055271cd263f.
One actual Chromium peer, 16MiB synthetic file, 4MiB pieces, production
128KiB request blocks, actual production DiskPieceStore OPFS; verified
full SHA. No native concurrent traffic or HTTP fallback. Simulated delay
on isolated private bridge both directions (20/50/100ms target RTT), no
deliberately added loss, seed TBF12MiB/s unchanged. Same runner per RTT,
two independent namespaces/session/dataset, original64KiB vs test-only
one-constant sender threshold256KiB; actual browser vendor identical.
First run 53089780752: three valid 64KiB baselines, second variant did not
start because a disposable /run/netns filename persisted across unshare;
overall CI failed correctly. 21/50/100ms actual selected ICE RTT, payload
2,357,477 / 1,348,816 / 471,036 B/s, OPFS4MiB writes12.5–31.3ms, zero
TBF drops. Artifacts18380669187/18380778814/18382186258 digest verified.
QA cleanup correction removes only three exact owned lab namespace files;
no runtime/product source change. Paired run **53090008181 passed 3/3 jobs,
6/6 transfers**. Same full SHA256 all
21c1782356ec9576fbef27dc180ded86b5a8c3100e1b331f18be736d8a0d8a7d,
16,777,216B, bencoded infohash9aea4e12591bdfd2033dad783512144320c5d4a2,
128 payload messages, native RTC bytes ~16,779,031B, one real data channel
UDP, zero drops. Speeds are decimal B/s from first to last actual wire
payload (excluding first block, ICE handshake, final save), not nominal link
rate. Peak RSS of seeder process (not cgroup filecache) measured via logs.

| Actual RTC RTT | Original64KiB B/s | Test256KiB B/s | Change | Peak RSS64→256 bytes |
|---|---:|---:|---:|---:|
|21→20ms|2,592,332|2,258,390|-12.88%|125,943,808→127,868,928|
|50→50ms|1,133,463|2,487,729|+119.48%|128,425,984→128,020,480|
|100→100ms|613,138|566,292|-7.64%|121,438,208→127,246,336|

Elapsed payload seconds respectively 6.421→7.371, 14.686→6.691, 27.149→29.395.
OPFS writes usually12–20ms per4MiB, one cold first write137ms at100ms
baseline. TBF overlimits38→786,0→0,91→0, all drops0, no sustained shaping.
Only threshold changed. Different fresh session handshakes and congestion
startup introduce stochastic variation; one A/B at each target does not
establish a stable adaptive policy. These delay-only CI links are not the
actual Windows link.

Artifacts all verified in memory (small logs/reports only):
- 20ms artifact18382295263 SHA3e7f13fb318332d554442ca1a3b8b5b26b9c4f7c752dafa193c8ffa813847331
- 50ms artifact18381008649 SHA086cf483d1986b264814d9456fab91ab840caab5f50d4a9b1cd290c096436fef
- 100ms artifact18382385767 SHAc2b7696080434b971f0c5fd1339421f4e52e4ec0f3ce443d3c84a0d397198bac

## Recommendation
Current observed behavior is consistent with network/RTC stack single-peer
pacing (actual baseline2.36→1.35→0.47MB/s under controlled RTT); no fixed
2MB/s download cap and no evidence current global12MiB/s cap is limiting.
Do not claim actual user RTT or exact root cause without user-side stats.
Do NOT deploy 256KiB universally: single 50ms run improved but lower/
higher RTT runs did not. Once current download finishes, with consent get
selected candidate-pair RTT, actual delivered bytes/time, UDP loss/RTC
stats if available, browser request queue/OPFS timing, seeder queue and
memory/CPU/IO deltas. Then compare bounded repeated order-randomized
16/32/64/128KiB requests and 64/128/256KiB buffer candidates under actual
representative RTT/loss and real single+multi peer tests. Keep reliable
ordering, signed infohash/metainfo, all piece SHA1/full SHA256, storage cap,
strict Range fallback and total12MiB/s limit; no production modification
during user's current transfer. Browser could alternatively use native
torrent client when performance rather than in-browser convenience matters;
native TCP and WebRTC are separate protocols. Adding peers may improve speed
but is not automatically available, and does not justify weakening security.

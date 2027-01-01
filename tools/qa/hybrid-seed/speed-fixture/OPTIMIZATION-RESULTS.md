# Isolated single-peer browser WebRTC optimization, Jan 1 2027
No changes to production seed c9861bf8, website 343505c, live users,
trackers, R2, signed release metadata, or network rules. See RESULTS.md
for initial source and RTT diagnosis. All experiments use a freshly
generated 16,777,216-byte fixture, same single-file v1 infohash
9aea4e12591bdfd2033dad783512144320c5d4a2 and SHA256
21c1782356ec9576fbef27dc180ded86b5a8c3100e1b331f18be736d8a0d8a7d,
one actual Chromium UDP data channel and the production OPFS store,
4MiB SHA1 piece verification, independent full SHA256, three private
namespaces without a default route and original 12MiB/s seed TBF.
Transfer rate is decimal MB/s excluding handshake, first block and
final assembly; tail excludes first 4MiB. These are fresh sessions,
delay-only links, not William's actual network, not a public load test.
Full results/logs in referenced Actions run artifacts (5-day retention).

## Repeated alternatives, no recommendation to deploy
### Stage 1, c18de7be / run 53090921134
3 runners per RTT, repeated A/B/C in rotating order. Exact production
128KiB request and 64KiB native simple-peer sender buffer vs smaller
32KiB request and separately 128KiB sender buffer. 26 of 27 strict
transfers completed with exact whole SHA and no TBF drops. One 50ms
baseline failed before any transfer (ERR_NETWORK_CHANGED fixture
navigation); exclude that pairing. Paired tail variant/baseline ratios:
- RTT20: request32 median .824 (2.562/.824/.327); buffer128 median .988.
- RTT50: request32 median1.003 (1.098/.908); buffer128 median .999.
- RTT100: request32 median .826 (.770/.904/.826); buffer128 median1.007.
No stable improvement. Never change request block >128KiB.

### Stage 2, 7e285cb0 / run 53091428660
3 runners per RTT, same 128KiB/64KiB. Rotate baseline, coalesced
microtask replacing the 250ms requestIdleCallback schedule, and a fixed
minimum8 request window (honors positive peer reqq).
26 strict transfers, remaining 100ms window8 transfer reached full SHA
but lacked final native RTC witness, hence failed gate; do not count.
All reported full SHA exact and TBF drops zero.
- RTT20: baseline 7.786/4.479/5.302 MB/s; tick5.609/10.896/10.974;
  window8 10.968/7.364/10.975. Window8 median full ratio1.644 and tail1.781.
- RTT50: baseline1.490/.881/1.226; tick1.157/.811/1.022;
  window8 1.662/1.082/.853. Window8 median full1.115, tail1.10, one
  repeat -30%; tick median full.834, tail.82.
- RTT100: baseline.476/.632/.732; tick.408/.541/.454;
  window8 unavailable/.309/.318. Window8 median full.461, tail.471;
  tick median full.855, tail.87. Reject fixed global floor or tick.
Observed memory (seed RSS, not cgroup cache) ~123–140MiB; summed browser
namespace RSS includes shared pages, not unique physical memory.
A third candidate was bounded browser-local adaptive path, no release
code or security gates changed.

### Stage 3, 6ff0ecc9 / run 53092497042
Exact source vendor SHA
83e64ec0d8428ec6e0d6429b8f685121c6a877d3c441a36d1ca30413583642c7,
candidate derived SHA
09423e1a2d32f18e06b0e6015ca6e689a32d855135f319417a42f6e4aeb9f23f.
Implementation: browser only, three observations of nominated,
successful UDP pair local currentRoundTripTime <=30ms; existing positive
peer reqq clamp remains; not activated for unknown, non-WebRTC, ambiguous
or non-UDP path. Hysteresis 30–35ms; >=35ms and failed/unknown/disconnected
observation or 2.5s without available stats resets to original logic.
The local stats observations may repeat the latest ICE measurement,
not necessarily three independent on-wire RTT probes; no telemetry
leaves browser. Unit tests include disconnected and stale.
10 jobs: 9 paired static (20/50/100ms x3) and one dynamic 20→100→20ms
while holding selection; forced stats absence then restored, real data
transfer after release. No artificial loss; no real physical disconnection.

Dynamic case passed five ordered assertions:
low-on, high-off, low-reenabled, unknown-off, low-reacquired.
Once released, same 16MiB and full SHA, one actual UDP channel, zero
TBF drops, 2.768MB/s payload, 2.975MB/s tail, seed RSS131,686,400B,
browser summed RSS1,201,364KiB, heartbeat p95 .4ms. 142 floorUses in
dynamic case **includes calls while held without payload**, so is a
gate witness, not a measured speed improvement.
Artifact18382043965 SHA256
396844f487c5ff55842a912cdec73816aa42fa19157c2d1d7f7456da9387aa89.

20ms static repeats: exact baseline→adaptive B/s
10,980,306→4,234,475; 3,613,542→2,321,573; 3,550,344→7,104,022.
All activated but all **zero floorUses**: by the time three RTT
observations arrive the original adaptive request window already exceeds
8. Therefore these rates show session variation, not causal improvement.
50ms static: 1,196,953→1,183,431; 1,559,343→1,157,550;
1,082,824→1,862,006; candidate never activates, floorUses zero.
100ms static: 426,199→416,847; 432,183→395,028; 444,984→471,562 B/s.
Candidate never activates, floorUses zero. Full paired median ratios
20ms .642, 50ms .989, 100ms .978. In all 19 complete, same full SHA
and zero TBF drops. CI conclusion **success, 10/10 jobs**, 18 paired
transfers +1 dynamic. Browser UI heartbeat p95 0.1–2.1ms; seed RSS
120,025,088–144,175,104B; browser namespace summed RSS 1,163,472–
1,248,604KiB (shared pages potentially counted repeatedly).
No stable benefit or reason to add new runtime complexity. Keep original
production sender buffer, request block, request window/scheduler, and
current 12MiB/s aggregate upload limit unchanged.

All artifact ZIP contents validated in memory against GitHub SHA256:
| RTT/repeat | ID | SHA256 |
|---|---|---|
|20/1|18381414847|18ee4b99978fbff3e989aaa7fee0ebcad9688f9e1d6601af4b02a9a54870533b|
|20/2|18381953586|f374a1ffb0576d76842b36f8d2c2dbcd249eb72da220e36a48d0a385401cf30e|
|20/3|18382367415|e4f95f682464e4865f72a9417c16b505ac4e8a92a6442e0d3a59354e881ef21c|
|20/dynamic|18382043965|396844f487c5ff55842a912cdec73816aa42fa19157c2d1d7f7456da9387aa89|
|50/1|18382198465|878a1cd22d99e034a06ef620fe9ec301151ae81c4b6c1a4d113f5db3f14d7e84|
|50/2|18382917329|15d7e24656e2e199ba95a674e5e5c78bb61366bf43f1559d335f2239224e70f7|
|50/3|18383026921|0907837e02213e2e0a737c57a0d213e06431ab56cf429453a01c335a857008ad|
|100/1|18382452636|12a76f6c9861710efea77c847cb79994aacc797699b589607097f06cbba2720e|
|100/2|18382966191|76e78fbee7427f7e902f90b4582ade2ca6e6a0c42ce2876d1c3fff113a3ded6f|
|100/3|18383460034|3959c970c26f44aa5f161b2dd2a346f5e48cd25636014ca0b3a202ee15dfe059|

## Next direction (not implemented or deployed)
The user experienced 1.4–1.9MB/s, which is comparable to the controlled
50ms single RTC rates, but actual RTT/loss and route remain unknown.
The most directly actionable next measurement is local-only browser
selected UDP RTT, repeated receive MB/s and loss where available, plus
same-session native direct and R2 rates without interfering with existing
download. Offer native torrent download when speed is more important
than browser convenience. Add physically independent, authorized
WebRTC-compatible nearby seeds to improve aggregate parallel delivery
only after resource/cost and signed metadata compatibility checks; do
not presume that opening additional sockets to the same Ali seed or
raising its cap can improve a single path. Do not change the signature,
pieces, request bound, full SHA, strict Range and HTTPS fallback
guarantees, or restart/reconfigure anything for an ongoing download.
No additional parameter matrix is warranted on present evidence.

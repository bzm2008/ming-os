# Passive RTC seed / compatible secure runtime checkpoint
2027-01-01 Beijing 09:10. Candidate only; no production changes by this task.
Tested exact ref c9861bf834d6b0de2e67f7e67f5362626b5ff6dc.

## Initiator race fix and strict origins
Observed site Chrome traces previously showed a complete Node seed and
incomplete browser simultaneously announce offers with the same peer ID;
WebTorrent's duplicate peer-ID guard destroyed one, risking zero wires.
After prior hash allowlist, request accounting and original offer validation
(≤30), WS announce `left===0` now zeroes numwant and clears only unsolicited
offers. Swarm registration/event, peer ID, answer, offer_id/to_peer_id
unchanged, browser incomplete offers and native HTTPS unchanged. Complete
seed still answers real browser offer. Unknown/malformed/spam checks intact.
Production exact two Origins https://sca-hub.cn and https://ming.sca-hub.cn;
no suffix matching, no www/downloads/http/explicit port/null; absent Origin
for native Node client accepted. Fixture-only proxy seam requires explicit
fixtureProxy+fixture, exact .3 source & only single XFF .1/.2, prohibited in
production. Existing production proxy identity and public egress guards
remain independently required.

CI 53066153256 three separate namespaces x3, previous locked dependencies:
all passed real synchronized TCP/RTC pair, complete seed offers suppressed
5 each, overlapping real receive 7.395/6.595/6.798s; no drops, clean stops.
This is historical (previous vulnerable WS dependency, not for deployment).

## Dependency security change
Official current Node22 release index reports v22.24.0 security LTS
(2026-12-07), npm10.9.9; official tar SHA256
d97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2
and official SHASUMS256.txt digest
cca1065fd6c115a5e36949bce2f9a9f4902580a953e23e5f35a9af274452ebae.
Verified active release signer fingerprint 5BE8A3F6C8A5C01D106C0AD820B1A390B168D356
from pinned official nodejs/release-keys aa9c60e03ede6da1e133786ee621a6083b3a5e71
with valid GPG signature. No installs on Mac or live servers.

Failed compatibility CI 53066515164 (Bullseye retired mirror 404). Retry
53066685512 used official Debian archive in ephemeral builder; Node official
GPG+SHA, actual RTC/uTP echo 16KiB, and ABI passed, but **intentionally failed**
audit: ws@8.18.3 several public WebSocket DoS advisories, and ip@2.0.1 SSRF
categorization advisory transitively affecting tracker/discovery/WebTorrent.
No deployable artifact from either failure. Do not disable audit.
Official fixed WS8.23.4 exact integrity
sha512-fCvBW950sCPQdxt9hnxMvBNfEuoVX+yoX47AfFV1lrNkH2UVa51ek9M44MbNYqJ8yL6akB3JNdzSYGjeDv3DMw==.
The pinned official bittorrent-tracker 11.2.3 npm tar JS source was inspected:
one `ip` import, `package/lib/server/parse-udp.js`, only call to
`ipLib.toString(msg.readUInt32BE(84))`. Other lock packages do not use npm
`ip`. This disabled UDP tracker parser is independent from native uTP media.
Latest upstream ip 2.0.1 not patched. Private local compatibility module
`vendor/ip-compat` version 2.0.2 is NOT upstream release. It exposes only
strict uint32/four-byte IPv4 string conversion, no DNS, I/O, isPublic or
isPrivate API, invalid types/values/lengths/offsets throw. The vulnerable
original package is absent, not suppressed via audit exception. Runtime
`require.resolve('ip')` must be exactly the local module; `npm ls` verifies
dedupe, ws version exact. Boundary regressions include 0, 2^32-1, noninteger,
negative, overflow, invalid type/buffer/offset/length. Contract suite 10/10.
Kernel egress denials still mandatory; audit 0 is evidence, not assurance
of absence of all possible vulnerabilities.

## Secure runtime artifact
CI **53067048492 / job164325491051 success**. Official pinned Debian Bullseye
amd64 digest sha256:70509c95d1857a3704c0a5d92ee2e0adac95f612a9386889d70760bfd7c1ebba
(glibc2.31); no archived OS binaries included in deployment artifact.
Production-only npm lock, actual native RTC & uTP connected and delivered
16,384B identical SHA256
1e515854a45b809593ebe741e07aee6b6885b021b441637d270001013e18f6eb.
Audit reports **0 total vulnerabilities**, each info/low/moderate/high/critical
zero. ABI inspect all x86-64 native ELF: Node max GLIBC2.28, GLIBCXX3.4.21,
CXXABI1.3.9; node-datachannel GLIBC2.30; utp-native GLIBC2.17/
GLIBCXX3.4/CXXABI1.3.9; all below live Ali observed glibc2.32, GLIBCXX3.4.28,
CXXABI1.3.12. Target actual ldd/capability checks still compulsory (other
shared library dependencies may differ).
GitHub artifact **18371058684**, ZIP 38,465,903 bytes, GitHub digest
580f40840fea0ddded292b09466fe20f7578c5f3a12eeca15aeb91cf7bd04ef5.
Internal `ming-hybrid-node22-linux-x64.tar.xz` 38,459,104 bytes,
SHA256 dcb493f465471af3b0050d7a85835518922232c46f4b0b14268cf47b36ccc21e.
Unpacked bytes 247,966,032; ZIP+tar+unpacked expected peak 324,891,039 bytes,
plus filesystem overhead and actual live checks. CI artifact contains app,
rootless service candidates, private runtime/node22, vendor source and
metadata, no seed/ISO. Do not persist large ZIP on Mac. On separate approved
target stage, verify ZIP hash and size, inspect safe paths (including
intentional relative node_modules/ip to app/vendor), extract only exact
tar, hash and inspect tar, unpack into new root-owned target, check source
commit, then run rootless independent Node/ABI/native smoke. Do not
replace existing runtime or enable service solely on CI success. Root
preflight private Node binary path now requires v22.24.0.

## Secure-version true transport repeated acceptance
CI **53067048379**, 3/3 jobs actual independent namespace tracker and hybrid
seed and real Chromium with independent libtorrent. Every round exact
64MiB TCP, uTP and WebRTC UDP same SHA; TCP/RTC simultaneous actual receive
plus separate uTP; wrong HTTP hash and 3 negative WS rejected; seed no
tracker listener, tracker no media listener, only tens KB signaling;
clean stops. Configured TBF 12,582,912B/s and fixed 256KiB token burst;
0 drops all rounds. Three report archives SHA verified in memory:
- R1 artifact18370759188 digest
  2782d24e63208a39316d4bafea3292936a288efeab962c3b86c09593e08d15b7;
  report SHA fe07d369cee1d62be9cbbd218c3128b3944353fc5ded686f7f39a506058e6d66;
  actual overlap9.396s, suppressed10, TCP11.701s, uTP5.691s,
  TBF window peak12,506,780B/s, tracker RX43,361/TX48,108B,
  seed RSS143,093,760B.
- R2 artifact18371492798 digest
  de856af395b222c7c03fd3672e3c6d458926a2a99249657955518c3e813f872d;
  report SHA c045e89fda0adaf62ad3c345a0d4c5af38901d210d33f5d3977c67c684a82fb7;
  overlap9.118s, suppressed5, TCP11.688s, uTP5.676s,
  peak12,524,668B/s, tracker RX39,696/TX47,765B, seed RSS149,110,784B.
- R3 artifact18371981675 digest
  8c348e2e475a7f2689f15c4eb28fcfba35e3029a9fb1fa0c78df848a957adeb7;
  report SHA d14642b573c5860bf87becd89a2d06aba5b883da238421e396493f549d1f5868;
  overlap11.014s, suppressed5, TCP11.095s, uTP5.680s,
  peak12,630,110B/s (0.38% instant sample above nominal, within fixed
  burst/measurement envelope), tracker RX39,497/TX47,709B,
  seed RSS142,467,072B.

All runs network-isolated synthetic files, never public STUN/NAT or actual
production proxy verification. Website separate exact production-domain
fixture acceptance still belongs to website agent; do not confuse here
with real website launch. No paid action, no live machine modifications.

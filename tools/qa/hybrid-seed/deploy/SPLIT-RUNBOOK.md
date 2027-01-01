# Post-approval operator runbook / DISABLED REVIEW COPY
These are examples to run **only after root confirms the exact public
deployment and controlled tester CIDRs**. None has been executed on a live
host by this candidate. This document is not a script, and deliberately
contains unresolved review gates and placeholders. Preserve current site,
R2, CrossDesk/TURN/FRP/Tailscale/QQ.

## 0. Record a narrowly scoped rollback ledger first
On each server: save secure root-only copies of the exact currently modified
candidate target file(s), record their SHA-256, original mode/owner, service
status/PIDs and listening ports; capture `ip -br addr`, `ip route show`,
`iptables-save` / `ip6tables-save` read-only for comparison. Do not restore
whole rulesets. On Beijing use current Ali OAuth profile to list the same
instance's firewall rules, record 14 original rule IDs. All future added
rule IDs must enter a separate ledger; never delete a pre-existing rule.
Cloudflare existing tunnel and DNS stays untouched. A failure at any stage
means revert only that stage and retain direct R2.

## 1. Deliver isolated dependencies, no replacing existing runtimes
Before production install, in disposable Linux x86_64 CI on glibc ≤2.32
(e.g. Debian bullseye compatible runner/container), obtain patched reviewed
Node22 from signed official releases. The exact previous lab pin 22.19.0
was verified only in Ubuntu; select/pin a security-reviewed current Node22
patch and rerun native capability smoke test. Check expected SHA256 from
verified upstream release checksums and package-lock SHA; store a bounded
archive and record exact byte size. In isolated staging:
```bash
# Use absolute private Node22/bin/npm; prepend only for this process:
PATH="$STAGE/runtime/node22/bin:/usr/bin:/bin" npm ci --omit=dev --include=optional --no-audit --no-fund
PATH="$STAGE/runtime/node22/bin:/usr/bin:/bin" node --input-type=module -e 'import WT from "webtorrent"; if(!WT.WEBRTC_SUPPORT||!WT.UTP_SUPPORT)process.exit(1)'
find node_modules -name '*.node' -type f -exec readelf --version-info {} \;  # check highest GLIBC and GLIBCXX requirements
du -sb "$STAGE"
```
Node ABI/native modules must really import on AliLinux3 glibc2.32 with
that private runtime. No compilers/heavy builds on actual Aliyun. If
binary runtime/addon incompatible, stop, rebuild using CI and rerun; do
not alter system glibc, Node20, PM2 or runtime paths for other services.
Create reviewed root-owned non-login `mingseed` (Ali) and `mingtracker`
(Seoul) users, root-owned app/runtime/config directories, groups readable
only by their service. Use separate target trees. Verify using private
absolute binary `node --version` and test imports as that account only;
never set global PATH. Transfer only bounded, checksum-verified archived
code/dependencies directly; never duplicate full ISO. Staging free space
on Ali after archive unpack, ISO, tc and app must be ≥1GiB in all target
filesystems; check `df -B1`, `df -i`, `du -sb`, memory ≥512MiB and
same-file staging with root's existing ISO. Root already owns the separately
approved one ISO staging operation; do not repeat it.

AliLinux3 currently has iproute-6.2.0-6.0.1.al8.x86_64 but not tc.
After separately confirming package operation, first preview (package
manager can update cache; disk guard):
```bash
sudo dnf --setopt=install_weak_deps=False --assumeno install iproute-tc-6.2.0-6.0.1.al8.x86_64
```
Stop if transaction changes/removes any existing package or upgrades
iproute/kernel/network service. Only if exact verified signed vendor
`iproute-tc` is the sole new package and fits resource gate, perform
approved install of that exact version. Re-run `rpm -q iproute iproute-tc`,
`/usr/sbin/tc -V` and baseline health. If unavailable, stop rather than
upgrade shared networking. On rollback, do not remove tc if another
service now needs it; remove only this candidate package with confirmed
zero additional dependency-removal set, or leave unused benign package.

## 2. Prepare and stage tracker on Seoul (no ISO)
Root-owned `/etc/ming-hybrid-tracker/config.json` from the disabled tracker
split JSON; exact allowed infohash only from verified signed descriptor.
Separate Node22 app/runtime. Install dedicated service template *disabled*
(no [Install]); one-time controlled start requires reviewed root-owned
approved.armed with `MING_HYBRID_TRACKER_ARM=reviewed`. Before start,
`systemd-analyze verify <candidate-unit-file>`; after start check only
127.0.0.1:18081 and service identity/limits, no peer ports, no media file.
During isolated smoke test local loopback HTTP with wrong infohash fails;
WSS handshake only after TLS proxy added and exact route approved. Stop if
anything binds public addresses or the existing site changes.

Actual Nginx proxy source mode is unresolved until verified on a controlled
request; existing global CF real_ip rules do not include loopback connector.
**Never install this sample if the actual request's original TCP socket
doesn't match the reviewed proxy source.** No global real_ip changes.
If confirmed cloudflared reaches Nginx through local loopback, proposed
per-location review copy only (separate include in existing exact
`ming.sca-hub.cn` TLS server, after verifying location collisions):
```nginx
location = /ota/tracker/announce {
    set_real_ip_from 127.0.0.1;
    set_real_ip_from ::1;
    real_ip_header CF-Connecting-IP;
    real_ip_recursive off;
    if ($realip_remote_addr !~ "^(127\\.0\\.0\\.1|::1)$") { return 403; }
    if ($request_method != GET) { return 405; }
    access_log off;
    proxy_http_version 1.1;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Real-IP "";
    proxy_set_header CF-Connecting-IP "";
    proxy_set_header Host 127.0.0.1;
    proxy_set_header Connection "";
    proxy_set_header Upgrade "";
    proxy_connect_timeout 2s;
    proxy_read_timeout 10s;
    proxy_buffering off;
    proxy_cache off;
    add_header Cache-Control "no-store" always;
    proxy_pass http://127.0.0.1:18081/announce;
}
location = /ota/tracker/ws {
    set_real_ip_from 127.0.0.1;
    set_real_ip_from ::1;
    real_ip_header CF-Connecting-IP;
    real_ip_recursive off;
    if ($realip_remote_addr !~ "^(127\\.0\\.0\\.1|::1)$") { return 403; }
    if ($request_method != GET) { return 405; }
    access_log off;
    proxy_http_version 1.1;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Real-IP "";
    proxy_set_header CF-Connecting-IP "";
    proxy_set_header Host 127.0.0.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_connect_timeout 2s;
    proxy_read_timeout 180s;
    proxy_send_timeout 15s;
    proxy_buffering off;
    proxy_cache off;
    proxy_pass http://127.0.0.1:18081/ws;
}
```
If Cloudflare proxied traffic arrives instead via real edge socket public
CIDRs, review refreshed official Cloudflare ingress IP list and a
per-location original-source guard; don't use the loopback stanza. Test
`nginx -t` against copy and installed version, save exact original vhost
hash/backup, then only approved atomic include edit and graceful reload.
A test request with forged CF-Connecting-IP/XFF to direct Seoul IP and
wrong SNI/host must fail. Known controlled external client at canonical
host must see correct address, not origin/proxy. A later HTTPS announce
from Ali must advertise actual Ali public 39.106.98.221:51440; independently
decode compact peer list from tester and verify exact IP/port. If missing,
stop rather than overriding arbitrary peer IP. Known wrong hash fails,
WS unknown/hash/peer/scrape fails. Preserve HEAD original R2 and site
root/API, exact query percent bytes, no caching. No Cloudflare Worker,
DNS or new tunnel needed; if existing route identity cannot be proved,
stop for review.

## 3. Prepare data-only seed on Ali, all settings private first
One approved full ISO from root staging: after verifying length, official
SHA-256 and matching signed wrapper, move atomically on same filesystem
to exact /var/lib/ming-hybrid/seed/ming-os-27.0.1-amd64.iso and root/group
0440; use only approved original immutable staged file. Never copy a second
ISO. Populate seed split config from verified descriptor, same hash,
v1 pieces: `role:'seed'` and mint no tracker credentials on Ali. Confirm
production config strict canonical checksum R2 URL and two exact ming
tracker URLs. Set root-owned app/config and service account, not system
Node. Stage private systemd disabled service template, with separate
namespace path; verify systemd config before enabling.
Preflight itself independently checks authorized namespace identity, only
lo+mingseed0 and TBF, absolute pinned runtime, read-only root-owned file,
min 1GiB disk and 512MiB available memory, full SHA and all pieces.
Expect full-file reads at preflight and service boot; schedule low IO/CPU
priority and monitor actual existing services.

## 4. Dedicated veth and candidate-only firewall recipe (not executed)
Review namespace addresses against current `ip route` and no conflicts.
Before any command, exact approval and snapshot; use variables with reviewed
constant values only. Create namespace + veth with unique names; no default
routing or host rule changes until negative tests:
```bash
# Proposed names/addresses; refuse if any pre-existing interface/netns uses them.
sudo ip netns add mingseed
sudo ip link add mingseed-host type veth peer name mingseed0
sudo ip link set mingseed0 netns mingseed
sudo ip addr add 10.206.24.1/30 dev mingseed-host
sudo ip netns exec mingseed ip addr add 10.206.24.2/30 dev mingseed0
sudo ip netns exec mingseed ip link set lo up
sudo ip netns exec mingseed ip link set mingseed0 up
sudo ip link set mingseed-host up
sudo ip netns exec mingseed /usr/sbin/tc qdisc replace dev mingseed0 root tbf rate 100663296bit burst 256kb latency 150ms
sudo ip netns exec mingseed /usr/sbin/tc -j -s qdisc show dev mingseed0
```
Isolated per-namespace resolv.conf only if reviewed, never host DNS.
No host-wide sysctl changes: forwarding already 1. Production candidate
needs host scoped FORWARD and INPUT guard because Docker policy DROP and
veth→host is INPUT. Recipe order (do not install incomplete chains):
1. Create unused unique chains MINGSEED-FWD, MINGSEED-IN, MINGSEED-DNAT,
   MINGSEED-SNAT. Populate completely before adding any jump. Record each
   exact rule and chain in ledger. Separate IPv6 deny or no route; do not
   change host IPv6 controls.
2. INPUT: drop every packet from mingseed-host addressed to host; no
   host proxy/SSH/Docker/control service allowed. FWD from veth: drop
   spoofed source not 10.206.24.2, INVALID, all private/link-local/
   metadata/CGNAT/special/loopback/multicast/reserved destinations, host
   bridge/address ranges. Include 100.100.100.200 as explicit negative
   test. All unmatched DROP. Permit only approved resolver IP TCP/UDP53,
   fixed tracker TLS edge reviewed IPs TCP443, vetted STUN UDP3478 AND
   test peers' exact public CIDR and TCP/UDP; exclude all other egress in
   first canary. Permit conntrack ESTABLISHED/RELATED only after deny
   scope and source checks. For public general peers (later approval),
   review dynamic destination/policy and denial proof; do not simply turn
   initial egress into any routing. No TURN/STUN reuse of CrossDesk.
3. Incoming forwarding to mingseed-host: only original source tester
   CIDRs, destination 10.206.24.2, TCP/UDP 51440 & UDP 42000:42127, then
   established/related replies for verified outbound connections. No
   18081, other protocol or host port. Add exact per-interface jumps to
   DOCKER-USER for `-i mingseed-host` and `-o mingseed-host`, and INPUT
   for `-i mingseed-host`. All other packets unaffected.
4. PREROUTING DNAT only incoming eth0 destined exact host private
   172.24.56.173 and approved tester CIDRs/ports. Ali public 39.106.98.221
   is mapped by provider to host eth0, do not assign public IP to veth.
   Same port mappings to 10.206.24.2 TCP51440, UDP51440, UDP42000:42127.
   Scoped POSTROUTING SNAT only exact source 10.206.24.2 outbound eth0;
   use host private source to preserve socket port where possible.
   Never jump wildcard unrelated host traffic. Before enabling forward
   route verify cloud firewall still old rules and probe metadata/private
   deny locally. Add namespace-only default via 10.206.24.1 only once
   scoped filter active and inspected. Review `iptables -S` and `-t nat -S`;
   test from veth and outside candidate deny and allowed canary paths.
5. Cloud firewall exact new rules: only reviewer-confirmed source CIDRs,
   TCP51440 / UDP51440 / UDP42000–42127. Review read-only list before any
   create call, record each new RuleId after; don't use wildcard broad
   shared rule. Don't open 18081 or an extra public TLS domain on Ali.
   Later broad audience widening is separate explicit approval after
   public NAT/health and compliance evidence, not a side-effect of canary.
No modification of Docker, Tailscale existing relay, host sysctl, original
firewall rules, eth0 qdisc, network managers or system Node. Rollback removes
only exact jumps/rules and empty named chains, then exact dedicated veth
and netns. Never use `iptables-restore`, `iptables -F`, `nft flush ruleset`,
`ip link delete eth0`, or global qdisc replacement. Verify immutable
ledger before every deletion.

## 5. Minimum live canary (separate authorization required)
Run 32/64MiB synthetic signed-test fixture/hash on both candidate hosts,
known tester addresses only, never expose published torrent/download
metadata yet. Peer tracker allowlist must be only current fixture hash
until stop and controlled swap to official (no mixed hashes). Confirm
native clients discover 39.106.98.221:51440, native TCP and uTP full SHA,
real browser from external network has selected successful UDP candidate
showing actual public 39.106.98.221:42000–42127 server-reflexive direct path,
returns identical complete hash without webseed. Test strict NAT failure
explicit R2 fallback. Verify rogue SDP to private addresses, source/header
spoof, TLS/cert, unknown hash, out-of-scope port and metrics/statistics
scrape denied, exact 12MiB/s cap on dedicated veth, outbound tracker traffic
only small signaling on Seoul; media never over Seoul or Worker. Verify
CrossDesk/Tailscale baseline vs load (ping RTT/loss and actual remote
session quality), QQ/FRP processes and service endpoints unchanged. Stop
seed immediately on abnormal errors or resources <512MiB RAM/1GiB spare,
swap/IO pressure, relative latency/loss degradation. Candidate watchdog:
future separately reviewed root-only service, every 5s local resource and
health check, only permitted action `systemctl stop ming-hybrid-seed`;
no global system action or restart. On repeated/ambiguous probe errors,
fail closed until operator checks. Rate 12MiB/s configured upper bound,
not guarantee. Do not claim launch before actual mixed public acceptance
and website/OTA signed wrapper verification. Use existing direct R2 until
then.

## 6. Rollback checklist (reverse only recorded candidate changes)
Disable advertised P2P feature, keep R2 path. Stop only candidate watchdog,
seed and tracker. Remove only confirmed added Alibaba firewall RuleIds.
Remove only exact candidate jump references, then entries in dedicated
chains, then dedicated empty chains; remove candidate default route/veth/
namespace only after checking no other processes use them. Remove exact
Nginx include/change from original identified vhost, verify unchanged
original backup checksum, `nginx -t` then graceful reload. Verify existing
R2 HEAD, website/API, original service identities/ports, direct CrossDesk
and Tailscale, root resource state. Preserve one immutable ISO and original
signed release (separate approval for deleting candidate-only data).

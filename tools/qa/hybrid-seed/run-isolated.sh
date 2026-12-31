#!/bin/bash
# Only the private GitHub-runner network namespace; never a host interface.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 6 && $GITHUB_ACTIONS == true && $RUNNER_ENVIRONMENT == github-hosted &&
   $GITHUB_REPOSITORY == bzm2008/ming-os && $GITHUB_REF == refs/heads/dot/hybrid-seed-20270101 ]]
work=$1 uid=$2 gid=$3 node=$4 chrome=$5 hostns=$6
[[ $work == /tmp/ming-hybrid-* && -d $work && ! -L $work && $uid =~ ^[1-9][0-9]*$ && $gid =~ ^[1-9][0-9]*$ ]]
[[ $(readlink /proc/self/ns/net) != "$hostns" && $(ip -o link show | wc -l) -eq 1 ]]
export MING_HYBRID_ARM=reviewed
export MING_HYBRID_HOST_NETNS="$hostns"
export MING_HYBRID_NETNS="$(readlink /proc/self/ns/net)"
export NODE_EXTRA_CA_CERTS="$work/fixture.crt"
export SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
export CHROME_BIN="$chrome"
ip link set lo up
# ip netns mount is confined to the unshare --mount namespace.
ip netns add ming-hybrid-client
ip link add seed0 type veth peer name client0
ip link set client0 netns ming-hybrid-client
ip addr add 10.206.23.1/24 dev seed0
ip link set seed0 up
ip netns exec ming-hybrid-client ip addr add 10.206.23.2/24 dev client0
ip netns exec ming-hybrid-client ip link set client0 up
ip netns exec ming-hybrid-client ip link set lo up
! ip route | grep -q '^default'
! ip netns exec ming-hybrid-client ip route | grep -q '^default'
as_owner(){ setpriv --reuid "$uid" --regid "$gid" --clear-groups "$@"; }
client(){ ip netns exec ming-hybrid-client setpriv --reuid "$uid" --regid "$gid" --clear-groups "$@"; }
wait_ready(){
  local log=$1 who=$2
  for _ in $(seq 1 180); do
    grep -q '"event":"ready"' "$log" && return 0
    kill -0 "$who" 2>/dev/null || { tail -30 "$log"; return 1; }
    sleep 0.25
  done
  tail -30 "$log"; return 1
}
seed_pid= web_pid= one= two= sampler=
cleanup(){
  for pid in "$one" "$two" "$seed_pid" "$web_pid" "$sampler"; do
    if [[ -n $pid ]] && kill -0 "$pid" 2>/dev/null; then kill "$pid" || true; fi
  done
  wait || true
}
trap cleanup EXIT
# Launch directly under the runner uid (the process PID is stable).
setpriv --reuid "$uid" --regid "$gid" --clear-groups "$node" service.mjs --serve "$work/config.json" >"$work/seed.log" 2>&1 & seed_pid=$!
setpriv --reuid "$uid" --regid "$gid" --clear-groups "$node" fixture-web.mjs "$work" >"$work/web.log" 2>&1 & web_pid=$!
wait_ready "$work/seed.log" "$seed_pid"
wait_ready "$work/web.log" "$web_pid"
# The final supplementary test repeats only the synchronized pair, with the
# reviewed dedicated-veth all-traffic cap present throughout both transfers.
if grep -qx 'hybrid-lab-04' request; then
  export MING_HYBRID_PAIR=1
  tc qdisc replace dev seed0 root tbf rate 100663296bit burst 256kb latency 150ms
  tc -j -s qdisc show dev seed0 >"$work/qdisc.json"
  /usr/bin/python3 -B sample-net.py "$work" >"$work/tx.log" 2>&1 & sampler=$!
  client "$node" browser-test.mjs rtc-pair "$work" >"$work/browser-rtc.log" 2>&1 & two=$!
  for _ in $(seq 1 390); do
    grep -q '"event":"rtc-ready"' "$work/browser-rtc.log" && break
    kill -0 "$two" 2>/dev/null || { cat "$work/browser-rtc.log"; exit 12; }
    sleep .25
  done
  grep -q '"event":"rtc-ready"' "$work/browser-rtc.log"
  # Browser has real RTC connection but no selected pieces. Native standard
  # HTTPS tracker discovery only; release browser as soon as TCP wire exists.
  client /usr/bin/python3 -B native-test.py "$work" tcp >"$work/native-tcp.log" 2>&1 & one=$!
  for _ in $(seq 1 600); do
    grep -q '"event":"wire".*"type":"tcpIncoming"' "$work/seed.log" && break
    kill -0 "$one" 2>/dev/null || { tail -10 "$work/native-tcp.log"; exit 13; }
    sleep .02
  done
  grep -q '"event":"wire".*"type":"tcpIncoming"' "$work/seed.log"
  touch "$work/release-browser"
  status=0; wait "$one" || status=1; one=; wait "$two" || status=1; two=
  if [[ $status != 0 ]]; then tail -15 "$work/browser-rtc.log"; tail -15 "$work/native-tcp.log"; exit 14; fi
  sleep .5
  tc -j -s qdisc show dev seed0 >"$work/qdisc-after.json"
  touch "$work/stop-sampling"; wait "$sampler"; sampler=
  kill -TERM "$seed_pid"; wait "$seed_pid"; seed_pid=
  kill -TERM "$web_pid"; wait "$web_pid"; web_pid=
  /usr/bin/python3 -B evaluate-pair.py "$work" >"$work/report.json"
  cat "$work/report.json"
  exit 0
fi
# First wave: no kernel limiter at all. Prove one WebTorrent aggregate
# application limiter using simultaneous Chromium WebRTC and ordinary TCP.
! tc -j qdisc show dev seed0 | grep -q '"kind":"tbf"'
client /usr/bin/python3 -B native-test.py "$work" tcp >"$work/native-tcp.log" 2>&1 & one=$!
client "$node" browser-test.mjs rtc >"$work/browser-rtc.log" 2>&1 & two=$!
first=0; wait "$one" || first=1; one=; wait "$two" || first=1; two=
if [[ $first != 0 ]]; then
  echo "PRIMARY PAIR INCOMPLETE"; tail -25 "$work/native-tcp.log"; tail -25 "$work/browser-rtc.log"; tail -35 "$work/seed.log"; exit 7
fi
sleep 2
# Only the lab veth, never the server's eth0 or any existing interface.
# 12 MiB/s * 8 = 100663296 bits/s shared by all protocol overhead.
tc qdisc replace dev seed0 root tbf rate 100663296bit burst 256kb latency 150ms
tc -j -s qdisc show dev seed0 >"$work/qdisc.json"
client /usr/bin/python3 -B native-test.py "$work" utp >"$work/native-utp.log" 2>&1 & one=$!
wait "$one" || { tail -30 "$work/native-utp.log"; exit 8; }; one=
# Unknown hash must not create an open general-purpose swarm.
client curl -fsS --cacert "$work/fixture.crt"   'https://10.206.23.1:18081/announce?info_hash=aaaaaaaaaaaaaaaaaaaa&peer_id=bbbbbbbbbbbbbbbbbbbb&port=45555&left=1&compact=1&uploaded=0&downloaded=0'   >"$work/tracker-negative.txt"
sleep 1
kill -TERM "$seed_pid"; wait "$seed_pid"; seed_pid=
# Separate explicit fallback proof with no live seed/tracker. Not counted
# as proof of browser WebRTC transfer.
kill -USR1 "$web_pid"
client "$node" browser-test.mjs webseed >"$work/browser-webseed.log" 2>&1 & two=$!
wait "$two" || { tail -30 "$work/browser-webseed.log"; exit 9; }; two=
kill -TERM "$web_pid"; wait "$web_pid"; web_pid=
/usr/bin/python3 -B evaluate.py "$work" >"$work/report.json"
cat "$work/report.json"

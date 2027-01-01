#!/bin/bash
# Only synthetic GitHub runner. Three independent namespaces, no external route.
set -Eeuo pipefail
[[ $EUID == 0 && $# == 6 && $GITHUB_ACTIONS == true && $RUNNER_ENVIRONMENT == github-hosted &&
  $GITHUB_REPOSITORY == bzm2008/ming-os && $GITHUB_REF == refs/heads/dot/hybrid-seed-split-20270101 ]]
work=$1 uid=$2 gid=$3 node=$4 chrome=$5 hostns=$6
[[ $work == /tmp/ming-hybrid-* && -d $work && ! -L $work && $uid =~ ^[1-9][0-9]*$ && $gid =~ ^[1-9][0-9]*$ ]]
[[ $(readlink /proc/self/ns/net) != "$hostns" && $(ip -o link show | wc -l) -eq 1 ]]
export MING_HYBRID_ARM=reviewed MING_HYBRID_TRACKER_ARM=reviewed MING_HYBRID_PAIR=1 MING_HYBRID_SPLIT=1
export MING_HYBRID_HOST_NETNS="$hostns" NODE_EXTRA_CA_CERTS="$work/fixture.crt" SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt CHROME_BIN="$chrome"
ip link set lo up
ip link add labbridge type bridge
ip link set labbridge up
ns(){
  local n=$1 iface=$2 hostif=$3 addr=$4
  ip netns add "$n"
  ip link add "$hostif" type veth peer name "$iface"
  ip link set "$iface" netns "$n"
  ip link set "$hostif" master labbridge
  ip link set "$hostif" up
  ip netns exec "$n" ip link set lo up
  ip netns exec "$n" ip addr add "$addr/24" dev "$iface"
  ip netns exec "$n" ip link set "$iface" up
  ! ip netns exec "$n" ip route | grep -q '^default'
}
ns split-seed seed0 bs 10.206.23.1
ns split-client client0 bc 10.206.23.2
ns split-tracker tracker0 bt 10.206.23.3
! ip route | grep -q '^default'
export MING_HYBRID_NETNS="$(ip netns exec split-seed readlink /proc/self/ns/net)"
as(){ local n=$1;shift;ip netns exec "$n" setpriv --reuid "$uid" --regid "$gid" --clear-groups "$@"; }
as_bg(){ local n=$1;shift;exec ip netns exec "$n" setpriv --reuid "$uid" --regid "$gid" --clear-groups "$@"; }
seedns(){ ip netns exec split-seed "$@"; }
readyevent(){ local file=$1 pid=$2 event=$3
  for _ in $(seq 1 390); do
    grep -q "\"event\":\"$event\"" "$file" && return
    kill -0 "$pid" 2>/dev/null || { tail -30 "$file"; return 1; }
    sleep .25
  done; tail -30 "$file"; return 1
}
tracker= seed= web= native= browser= sampler=
cleanup(){
  for pid in "$browser" "$native" "$seed" "$web" "$tracker" "$sampler"; do
    [[ -z "$pid" ]]||kill "$pid" 2>/dev/null||true
  done
  wait || true
}
trap cleanup EXIT
# Separate tracker process and network interfaces. Lab shares a disposable
# filesystem, but tracker config only receives allowlisted infohash, no data path.
as_bg split-tracker "$node" tracker-service.mjs --serve "$work/tracker-config.json" >"$work/tracker.log" 2>&1 & tracker=$!
readyevent "$work/tracker.log" "$tracker" ready
as_bg split-seed "$node" service.mjs --serve "$work/config.json" >"$work/seed.log" 2>&1 & seed=$!
as_bg split-seed "$node" fixture-web.mjs "$work" >"$work/web.log" 2>&1 & web=$!
readyevent "$work/seed.log" "$seed" ready
readyevent "$work/web.log" "$web" ready
# The seed has no listener on 18081; the tracker has no 51440 TCP/UDP peer socket.
seedns ss -lntu >"$work/seed-listeners.txt"
ip netns exec split-tracker ss -lntu >"$work/tracker-listeners.txt"
! grep -Eq ':18081([[:space:]]|$)' "$work/seed-listeners.txt"
! grep -Eq ':51440([[:space:]]|$)' "$work/tracker-listeners.txt"
grep -Eq ':18081([[:space:]]|$)' "$work/tracker-listeners.txt"
grep -Eq ':51440([[:space:]]|$)' "$work/seed-listeners.txt"
seedns tc qdisc replace dev seed0 root tbf rate 100663296bit burst 256kb latency 150ms
seedns tc -j -s qdisc show dev seed0 >"$work/qdisc.json"
seedns /usr/bin/python3 -B sample-net.py "$work" >"$work/tx.log" 2>&1 & sampler=$!
as_bg split-client "$node" browser-test.mjs rtc-pair "$work" >"$work/browser-rtc.log" 2>&1 & browser=$!
readyevent "$work/browser-rtc.log" "$browser" rtc-ready
as_bg split-client /usr/bin/python3 -B native-test.py "$work" tcp >"$work/native-tcp.log" 2>&1 & native=$!
for _ in $(seq 1 600); do
  grep -q '"event":"wire".*"type":"tcpIncoming"' "$work/seed.log" && break
  kill -0 "$native" 2>/dev/null || { tail -20 "$work/native-tcp.log"; exit 13; }
  sleep .02
done
grep -q '"event":"wire".*"type":"tcpIncoming"' "$work/seed.log"
touch "$work/release-browser"
rc=0;wait "$native"||rc=1;native=;wait "$browser"||rc=1;browser=
if [[ $rc != 0 ]];then tail -25 "$work/native-tcp.log";tail -25 "$work/browser-rtc.log";tail -25 "$work/tracker.log";exit 14;fi
sleep .5
seedns tc -j -s qdisc show dev seed0 >"$work/qdisc-after.json"
touch "$work/stop-sampling";wait "$sampler";sampler=
# Separate native uTP complete transfer via same tracker + unchanged seed.
# Pair rate counters have already been captured, so do not confuse them.
as_bg split-client /usr/bin/python3 -B native-test.py "$work" utp >"$work/native-utp.log" 2>&1 & native=$!
wait "$native"||{ tail -25 "$work/native-utp.log";exit 15; };native=
# Strict HTTP even on trusted tracker's fixture namespace: no other swarms.
as split-client curl -fsS --cacert "$work/fixture.crt" 'https://10.206.23.3:18081/announce?info_hash=aaaaaaaaaaaaaaaaaaaa&peer_id=bbbbbbbbbbbbbbbbbbbb&port=45555&left=1&compact=1&uploaded=0&downloaded=0' >"$work/tracker-negative.txt"
grep -q 'announce rejected' "$work/tracker-negative.txt"
as split-client "$node" test-tracker-negative.mjs "$work" >"$work/tracker-ws-negative.log" 2>&1
ip netns exec split-tracker ip -j -s link show dev tracker0 >"$work/tracker-interface.json"
kill -TERM "$seed";wait "$seed";seed=
kill -TERM "$web";wait "$web";web=
kill -TERM "$tracker";wait "$tracker";tracker=
/usr/bin/python3 -B evaluate-pair.py "$work" >"$work/pair-report.json"
/usr/bin/python3 -B evaluate-split.py "$work" >"$work/report.json"
cat "$work/report.json"

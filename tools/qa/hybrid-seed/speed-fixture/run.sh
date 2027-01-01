#!/bin/bash
set -Eeuo pipefail
[[ $EUID == 0 && $# == 7 && $GITHUB_ACTIONS == true && $RUNNER_ENVIRONMENT == github-hosted && $GITHUB_REPOSITORY == bzm2008/ming-os &&
   $GITHUB_REF == refs/heads/dot/hybrid-performance-20270101 ]]
work=$1 uid=$2 gid=$3 node=$4 chrome=$5 hostns=$6 delay=$7
[[ $work == /tmp/ming-hybrid-speed-* && -d $work && ! -L $work && $uid =~ ^[1-9][0-9]*$ && $delay =~ ^(10|25|50)$ ]]
[[ $(readlink /proc/self/ns/net) != "$hostns" && $(ip -o link show | wc -l) -eq 1 ]]
export MING_HYBRID_ARM=reviewed MING_HYBRID_TRACKER_ARM=reviewed MING_HYBRID_SPEED=1
export MING_HYBRID_HOST_NETNS="$hostns" NODE_EXTRA_CA_CERTS="$work/fixture.crt" CHROME_BIN="$chrome"
ip link set lo up
ip link add labbridge type bridge
ip link set labbridge up
mk(){
 local n=$1 iface=$2 host=$3 addr=$4
 ip netns add "$n"
 ip link add "$host" type veth peer name "$iface"
 ip link set "$iface" netns "$n"
 ip link set "$host" master labbridge
 ip link set "$host" up
 ip netns exec "$n" ip link set lo up
 ip netns exec "$n" ip addr add "$addr/24" dev "$iface"
 ip netns exec "$n" ip link set "$iface" up
 ! ip netns exec "$n" ip route |grep -q '^default'
}
mk speed-seed seed0 bs 10.206.23.1
mk speed-client client0 bc 10.206.23.2
mk speed-tracker tracker0 bt 10.206.23.3
! ip route|grep -q '^default'
# Only isolated bridge egress: 2 x delay for seed-client RTT; leave TBF independent.
tc qdisc replace dev bs root netem delay "${delay}ms" limit 3000
tc qdisc replace dev bc root netem delay "${delay}ms" limit 3000
ip netns exec speed-seed ping -c3 -i.2 -W2 10.206.23.2 >"$work/ping.log"
ip netns exec speed-seed tc qdisc replace dev seed0 root tbf rate 100663296bit burst 256kb latency 150ms
export MING_HYBRID_NETNS="$(ip netns exec speed-seed readlink /proc/self/ns/net)"
bg(){ local n=$1;shift;exec ip netns exec "$n" setpriv --reuid "$uid" --regid "$gid" --clear-groups "$@"; }
waitready(){ local log=$1 pid=$2;for _ in $(seq 1 240);do grep -q '"event":"ready"' "$log"&&return;kill -0 "$pid" 2>/dev/null||{ tail -10 "$log";return 1; };sleep .25;done;return 1;}
tracker= seed= web= browser= rss_sampler=
cleanup(){
  rc=$?;trap - EXIT
  for p in "$browser" "$seed" "$web" "$tracker" "$rss_sampler";do [[ -z "$p" ]]||kill "$p" 2>/dev/null||true;done
  wait||true
  # Network namespace bind mounts disappear on unshare exit, but their
  # empty /run/netns filenames persist on its disposable shared filesystem.
  # Explicitly remove only these exact lab names before the second A/B run.
  for n in speed-seed speed-client speed-tracker; do
    if ip netns list | grep -Eq "^$n([[:space:]]|$)"; then ip netns del "$n" || rc=16; fi
  done
  exit "$rc"
}
trap cleanup EXIT
bg speed-tracker "$node" tracker-service.mjs --serve "$work/tracker-config.json" >"$work/tracker.log" 2>&1 & tracker=$!
waitready "$work/tracker.log" "$tracker"
bg speed-seed "$node" service.mjs --serve "$work/config.json" >"$work/seed.log" 2>&1 & seed=$!
bg speed-tracker "$node" speed-fixture/web.mjs "$work" >"$work/web.log" 2>&1 & web=$!
waitready "$work/seed.log" "$seed";waitready "$work/web.log" "$web"
bg speed-client "$node" speed-fixture/browser.mjs >"$work/browser.log" 2>&1 & browser=$!
# Conservative process-group RSS sum, shared pages may be counted multiple
# times; candidate comparison only. Read only PIDs of disposable client ns.
(
  while kill -0 "$browser" 2>/dev/null; do
    pids=$(ip netns pids speed-client | paste -sd, -)
    if [[ -n $pids ]]; then ps -p "$pids" -o rss= 2>/dev/null | awk '{s+=$1} END{print s+0}' || true; fi
    sleep .25
  done
) >"$work/browser-rss.log" & rss_sampler=$!
wait "$browser" || { tail -30 "$work/browser.log";tail -10 "$work/seed.log";exit 9;};browser=
wait "$rss_sampler"||true;rss_sampler=
ip netns exec speed-seed tc -j -s qdisc show dev seed0 >"$work/qdisc.json"
kill -TERM "$seed";wait "$seed";seed=
kill -TERM "$web";wait "$web";web=
kill -TERM "$tracker";wait "$tracker";tracker=

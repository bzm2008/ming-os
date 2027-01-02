#!/bin/bash
# No host mounts. Only the official image pull occurs before isolation.
set -euo pipefail
umask 077
ulimit -c 0
image='docker.io/jellyfin/jellyfin@sha256:6c78d98d1a5d7a2516a4cc2cbfdbd7de7b14426437cad4fc899f319081f2c6d8'
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
[[ ${GITHUB_REPOSITORY:-} == bzm2008/ming-os && ${GITHUB_REF:-} == refs/heads/codex/ming-os-27-release ]]
[[ ${GITHUB_SHA:-} =~ ^[a-f0-9]{40}$ && $(git rev-parse HEAD) == "$GITHUB_SHA" ]]
[[ $(uname -sm) == 'Linux x86_64' && $(node -p 'process.versions.node.split(".")[0]') == 24 ]]
if [[ $1 == prepare ]]; then
    timeout 200s docker pull --platform=linux/amd64 "$image"
    exit
fi
[[ $1 == run && -d "$RUNNER_TEMP" ]]
[[ $(docker image inspect -f '{{.Architecture}}/{{.Os}}' "$image") == amd64/linux ]]
lab=tools/qa/listen27
work=$(mktemp -d "$RUNNER_TEMP/tinglan.XXXXXXXX")
server=tinglan-server-${work##*.}
client=tinglan-client-${work##*.}
# Emit only known labels, even if the server died before the client started.
# Do not request server logs, inspect the process environment, or print raw errors.
diagnose() {
    local state listener category
    state=$(timeout 4s docker inspect --format '{{.State.Status}}:{{.State.OOMKilled}}:{{.State.ExitCode}}' "$server" 2>/dev/null) || state=unknown
    case "$state" in
        running:false:*)
            listener=$(timeout 4s docker exec "$server" /bin/sh -c '
                if grep -Eq "^[[:space:]]*[0-9]+: [[:xdigit:]]+:1FA0 [[:xdigit:]]+:0000 0A " /proc/net/tcp /proc/net/tcp6 2>/dev/null; then
                    echo listening
                else
                    echo not-listening
                fi' 2>/dev/null) || listener=unknown
            case "$listener" in
                listening) category=running-listen-8096 ;;
                not-listening) category=running-no-listener ;;
                *) category=running-no-probe ;;
            esac ;;
        *:true:*) category=out-of-memory ;;
        exited:false:71) category=wrong-uid ;;
        exited:false:72) category=unexpected-paths ;;
        exited:false:73) category=write-probe-failed ;;
        exited:false:74) category=insufficient-capacity ;;
        exited:false:75) category=missing-entrypoint ;;
        exited:false:*) category=server-exited ;;
        *) category=container-unavailable ;;
    esac
    echo "Jellyfin server state: $category"
}
cleanup() {
    diagnose
    docker rm -fv "$client" "$server" >/dev/null 2>&1 || :
    rm -rf -- "${work:?}"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
# Build reproducibly, stage only Node, the reviewed driver and the actual music source.
node apps/ming-music/ming/source.cjs "$work/source"
node "$work/source/ming/build.cjs"
install -m755 "$(command -v node)" "$work/node"
install -m644 "$lab/verify.cjs" "$work/verify.cjs"
[[ -z $(find "$work" -type l -print -quit) ]]
common=(--pull=never --platform=linux/amd64 --log-driver=none --no-healthcheck
        --user=10001:10001 --read-only --cap-drop=ALL --security-opt=no-new-privileges
        --pids-limit=384 --cpus=2 --ulimit core=0:0
        --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777
        --env HOME=/tmp)
# tmpfs size is a ceiling. Actual usage remains cgroup bounded. DataPath
# (/config/data) and ProgramDataPath (/config) reside on the same mount.
docker run -d --network=none --name "$server" "${common[@]}" \
    --memory=3584m --entrypoint /bin/sh \
    --tmpfs /config:rw,nosuid,nodev,noexec,size=3072m,uid=10001,gid=10001 \
    --tmpfs /cache:rw,nosuid,nodev,noexec,size=3072m,uid=10001,gid=10001 \
    --tmpfs /tones:rw,nosuid,nodev,noexec,size=1m,uid=10001,gid=10001 \
    "$image" -ec "$(cat "$lab/server-start.sh")" >/dev/null
docker inspect "$server" | python3 -IB "$lab/receipt.py" inspect
# One known WAV. No host files, media URLs or host credentials are supplied.
node -e 'process.stdout.write(require("./apps/ming-music/ming/test/signal.cjs")(2))' |
    docker exec -i "$server" /bin/sh -ec 'umask 077; cat >/tones/Calibration-Remote.wav; test "$(wc -c </tones/Calibration-Remote.wav)" = 88244'
# The second container shares only the first container network namespace (lo).
# Docker stdin is a one-way tar stream. There is no external route, user
# credential, docker socket, host mount, writable layer or runtime install.
tar -C "$work" -cf - node source verify.cjs |
    timeout --kill-after=5s 230s docker run --rm -i --network="container:$server" --name "$client" \
        "${common[@]}" --memory=1536m \
        --tmpfs /config:rw,nosuid,nodev,noexec,size=32m,uid=10001,gid=10001 \
        --tmpfs /cache:rw,nosuid,nodev,noexec,size=32m,uid=10001,gid=10001 \
        --tmpfs /lab:rw,exec,nosuid,nodev,size=192m,uid=10001,gid=10001 \
        --entrypoint /bin/sh "$image" -ec \
        'umask 077; cd /lab; tar --no-same-owner -xf -; exec ./node --no-warnings verify.cjs' 2>/dev/null |
    python3 -IB "$lab/receipt.py" accept "$image" "$GITHUB_SHA" "$RUNNER_TEMP"

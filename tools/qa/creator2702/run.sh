#!/bin/bash
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted &&
   "${GITHUB_REPOSITORY:-}" == bzm2008/ming-os &&
   "${GITHUB_REF:-}" == refs/heads/dot/2702-apps-creator-media-20270101 ]]
[[ "$#" == 1 && -d "$1" && ! -L "$1" && "$1" == "$RUNNER_TEMP/creator2702" ]]
proof=$1
name="ming-creator-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
image=debian@sha256:db311a288aef4e4e0a3c2c1de9a948150774c7a16ac449fc117c899faff8902c
docker pull --platform linux/amd64 "$image"
# The disposable user is given group write permission to the report directory
# by setup.sh. Preserve these host-owned streams before that ownership change.
for phase in setup install launch remove; do
    (set -o noclobber; : > "$proof/$phase.log")
done
printf '%s\n' "$image" > "$proof/image.txt"
printf '%s\n' "$GITHUB_SHA" > "$proof/source-commit.txt"
docker run -d --platform linux/amd64 --name "$name" --init --memory=3g --cpus=2   --pids-limit=512 --shm-size=256m --security-opt no-new-privileges   -v "$PWD:/code:ro" -v "$proof:/proof" "$image" sleep infinity
docker exec "$name" bash /code/tools/qa/creator2702/setup.sh > "$proof/setup.log" 2>&1
docker exec "$name" /usr/bin/python3 -IB /code/tools/qa/creator2702/transactions.py install   > "$proof/install.log" 2>&1

# GUI execution and application uninstall run with no network attachment.
docker network disconnect bridge "$name"
[[ "$(docker inspect -f '{{len .NetworkSettings.Networks}}' "$name")" == 0 ]]
docker exec --user 1100:1100   -e HOME=/home/creator-lab -e XDG_RUNTIME_DIR=/run/user/1100   -e LANG=C.UTF-8 -e GDK_BACKEND=x11 -e QT_QPA_PLATFORM=xcb -e LIBGL_ALWAYS_SOFTWARE=1   "$name" timeout -k5s 140s dbus-run-session -- xvfb-run -a   -s '-screen 0 1366x768x24 -noreset -nolisten tcp'   /usr/bin/python3 -IB /code/tools/qa/creator2702/desktop.py > "$proof/launch.log" 2>&1
docker exec "$name" /usr/bin/python3 -IB /code/tools/qa/creator2702/transactions.py remove   > "$proof/remove.log" 2>&1
# Keep positive results and exact safe blockers even when a matrix member
# fails. The job still only turns green when both active apps complete.
for phase in install remove; do
  jq -e '.complete and (.apps|length == 2)' "$proof/$phase.json" >/dev/null
done
jq -e 'length == 2 and all(.[]; .normal_close == true)' "$proof/desktop.json" >/dev/null
if [[ $(docker exec "$name" dpkg --audit | wc -c) != 0 ]]; then
  echo "dpkg audit was not empty" >&2
  exit 1
fi

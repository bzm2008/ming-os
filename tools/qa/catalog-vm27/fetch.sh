#!/bin/bash
set -euo pipefail
export LC_ALL=C
[[ -f /.dockerenv && $(id -u) == 0 && $(dpkg --print-architecture) == amd64 ]]
[[ -f /input/status && ! -L /input/status && -d /out && ! -L /out && -z $(ls -A /out) ]]
# All three mounts are created by the specifically scoped QA docker run.
mountpoint -q /fetch.sh
mountpoint -q /input/status
mountpoint -q /out
test "$(stat -c %s /input/status)" -lt 16777216
# Use an independent source definition; never edit the container's system sources.
sourcefile=$(mktemp /tmp/catalog-apt.XXXXXXXX.sources)
trap 'rm -f "$sourcefile"' EXIT
cat >"$sourcefile" <<'SOURCES'
Types: deb
URIs: http://deb.debian.org/debian
Suites: trixie trixie-updates
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg

Types: deb
URIs: http://security.debian.org/debian-security
Suites: trixie-security
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg
SOURCES
chmod 644 "$sourcefile"
sourceopts=(-o "Dir::Etc::sourcelist=$sourcefile" -o Dir::Etc::sourceparts=- \
            -o Acquire::AllowInsecureRepositories=false -o APT::Get::AllowUnauthenticated=false)
apt-get "${sourceopts[@]}" -o APT::Update::Error-Mode=any -o Acquire::Retries=2 -qq update
opts=("${sourceopts[@]}" -o Dir::State::status=/input/status -o Dir::Cache::archives=/out \
      --no-install-recommends --no-remove --no-upgrade)
apps=(deepin-movie deepin-calculator deepin-album deepin-screen-recorder)
apt-get "${opts[@]}" --simulate install "${apps[@]}" >/out/plan
apt-get "${opts[@]}" --download-only -yq install "${apps[@]}"

#!/bin/bash
# Only use unmodified Debian tools in a disposable GitHub Actions job.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == bzm2008/ming-os ]]
[[ ${GITHUB_REF:-} == refs/heads/codex/ming-os-27-rc2 && -d ${RUNNER_TEMP:?} ]]
out="$RUNNER_TEMP/wine27.json"
printf '%s\n' '{"ok":false,"step":"prepare"}' > "$out"
lab=$(mktemp -d "$RUNNER_TEMP/wine27.XXXXXXXX")
tag="ming-wine27-qa:${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}"
install -m755 assets/ming-wine-installer.py "$lab/ming-wine-installer"
install -m644 tools/qa/vendor27/{wine-sample.c,wine-sample.wxs,wine_session.py} "$lab/"
docker build -q --tag "$tag" -f- "$lab" <<'DOCKER'
FROM debian:13
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 -yqq \
    --no-install-recommends install wine wine64 fonts-wine msitools wixl \
    gcc-mingw-w64-x86-64-win32 python3 xauth xvfb openbox dbus-x11 xdotool \
    x11-utils wmctrl desktop-file-utils libglib2.0-bin fonts-dejavu-core procps
COPY ming-wine-installer /usr/local/bin/
COPY wine-sample.c wine-sample.wxs wine_session.py /opt/lab/
RUN useradd -m -s /bin/bash vendorfixture
USER vendorfixture
ENV HOME=/home/vendorfixture LANG=C.UTF-8
WORKDIR /home/vendorfixture
RUN x86_64-w64-mingw32-gcc -Os -s -mwindows -o MingSample.exe /opt/lab/wine-sample.c \
    && cp /opt/lab/wine-sample.wxs sample.wxs \
    && wixl -a x64 -o "Ming Sample.msi" sample.wxs
DOCKER
printf '%s\n' '{"ok":false,"step":"offline_launch"}' > "$out"
timeout 420 docker run --rm --network=none --memory=4g --cpus=2 "$tag" \
    xvfb-run -a -s '-screen 0 1366x768x24 -nolisten tcp' dbus-run-session -- \
    python3 -IB /opt/lab/wine_session.py | tee "$out"
jq -e '.ok' "$out"

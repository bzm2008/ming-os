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
timeout --kill-after=15s 460s docker build --progress=plain --tag "$tag" -f- "$lab" <<'DOCKER'
FROM debian:13
RUN printf 'Acquire::Retries "2";\nAcquire::http::Timeout "25";\nAcquire::https::Timeout "25";\n' >/etc/apt/apt.conf.d/90vendorqa \
    && apt-get update --error-on=any \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Dpkg::Use-Pty=0 -y \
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
# Bound the entire X11/DBus process group in the disposable guest as well
# as the outer client. The fallback cleanup may only target our own test ID.
cleanup() {
    local cid
    if [[ -s "$lab/cid" ]]; then
        cid=$(cat "$lab/cid")
        if [[ $cid =~ ^[0-9a-f]{64}$ ]]; then
            timeout --kill-after=3s 12s docker rm -f "$cid" >/dev/null 2>&1 || true
        fi
    fi
}
trap cleanup EXIT
timeout --kill-after=10s 360s docker run --rm --cidfile "$lab/cid" --init --network=none --memory=4g --cpus=2 "$tag" \
    timeout --kill-after=5s 320s xvfb-run -a -s '-screen 0 1366x768x24 -nolisten tcp' dbus-run-session -- \
    python3 -IB /opt/lab/wine_session.py | while IFS= read -r line; do
        jq -e 'type == "object" and has("step") and has("ok")' <<< "$line" >/dev/null
        printf '%s\n' "$line" > "$out.tmp"
        mv "$out.tmp" "$out"
        printf '%s\n' "$line"
    done
jq -e '.ok and .portable_verified and .installed_exe_verified and .user_data_recoverable' "$out"

#!/bin/bash
# A sealed input object, no devices, no account, no enclave or production secret.
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted && "$GITHUB_REPOSITORY" == bzm2008/ming-os &&
   "$GITHUB_REF" == refs/heads/codex/ming-os-27-release && "$RUNNER_TEMP" == /home/runner/work/_temp ]]
[[ "$(id -u)" != 0 && -z "${GH_TOKEN:-}" && -z "${GITHUB_TOKEN:-}" ]]
umask 077
qa="$PWD/tools/qa/discovery27"
lab="$RUNNER_TEMP/discovery"
media="$RUNNER_TEMP/candidate"
payload="$media/ming-os-27.0.0-amd64.iso"
test -f "$payload" && test ! -L "$payload"
mkdir "$lab" "$lab/out" "$lab/work" "$lab/prepared"
docker build -t ming-transport-base - <<'DOCKER'
FROM debian:13@sha256:44d3090379a2b9c3035efbb6c4176fcd8f10c4ee8cb929b545126f6dc320b02f
RUN apt-get -o Acquire::Retries=3 -o APT::Update::Error-Mode=any update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get install -yqq --no-install-recommends jq minisign python3 xorriso squashfs-tools \
    && useradd -m -u 19481 -U discovery
DOCKER
base=(--rm --network=none --read-only --security-opt=no-new-privileges --cap-drop=ALL
      --tmpfs /tmp:rw,nosuid,nodev,noexec,mode=1777,size=128m --ulimit core=0 --pids-limit=120 --cpus=2)
timeout -k 10s 350s docker run "${base[@]}" --user "$(id -u):$(id -g)" --memory=2g \
   -v "$qa:/qa:ro" -v "$media:/sealed:ro" -v "$lab/prepared:/prepared:rw" -v "$lab/work:/work:rw" \
   -w /qa ming-transport-base python3 -IB /qa/prepare.py
# Only the public *test* verifier and its private-to-the-lab examples leave
# the first tmpfs. No private key or manifest is ever an uploaded artifact.
cp "$qa"/{probe,local_transport}.py "$lab/prepared/"
(
    cd "$lab/prepared"
    docker build --network=none -t ming-transport-test -f - . <<'DOCKER'
FROM ming-transport-base
COPY --chmod=0755 client /usr/local/bin/ming-update
COPY --chmod=0644 mirrors /usr/lib/ming-os/ming_ota_mirrors.py
COPY --chmod=0644 test.pub /etc/ming-update/ota-release.minisign.pub
COPY --chmod=0644 *.json probe.py /exercise/
COPY --chmod=0755 local_transport.py /exercise/curl
COPY --chmod=0755 local_transport.py /exercise/wget
ENV HOME=/home/discovery
USER 19481:19481
WORKDIR /exercise
DOCKER
)
for role in same higher c04; do
    # Fresh namespaces. The only writable areas are in memory. No stage/apply,
    # disk device, host credential, UDisks, D-Bus or host network is exposed.
    timeout -k 10s 450s docker run "${base[@]}" --memory=4g --memory-swap=4g \
       --tmpfs /home/discovery:rw,nosuid,nodev,noexec,mode=0700,uid=19481,gid=19481,size=3g \
       -v "$lab/prepared/$role-version:/etc/ming-version:ro" \
       -v "$lab/prepared/$role-build:/etc/ming-os-build.json:ro" \
       -v "$payload:/payload/target.iso:ro" ming-transport-test \
       python3 -IB /exercise/probe.py "$role" > "$lab/out/$role.json"
    jq -e --arg role "$role" '.passed and .scenario==$role and .network=="none" and .production==false and
        .install_tested==false and .signed_with_test_key_only and .unprivileged' "$lab/out/$role.json" >/dev/null
done
jq -e '.bad_object_rejected and .changed_content_rejected and .changed_comment_rejected and
 .resume_verified and .whole_iso_sha256 and .partial_not_installable and .preview_offered_final and
 .stable_offered_final and .stable_rejected_rc and .channel_rejected and .downloaded_receipt' "$lab/out/c04.json" >/dev/null
jq -e '.same_build_suppressed' "$lab/out/same.json" >/dev/null
jq -e '.downgrade_rejected' "$lab/out/higher.json" >/dev/null

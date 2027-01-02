#!/bin/bash
set -euo pipefail
[[ $# == 2 && ( $1 == bios || $1 == uefi ) && ( $2 == 26 || $2 == retail28 || $2 == legacy ) ]]
[[ $RUNNER_TEMP == /home/runner/work/_temp && $GITHUB_ACTIONS == true && $CI == true &&
   $RUNNER_ENVIRONMENT == github-hosted && -c /dev/kvm && $(git rev-parse HEAD) == "$GITHUB_SHA" ]]
sudo timeout --kill-after=15s 3000s unshare --net --mount --propagation private -- env -i \
    PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 CI=true GITHUB_ACTIONS=true \
    GITHUB_REPOSITORY="$GITHUB_REPOSITORY" GITHUB_REF="$GITHUB_REF" GITHUB_RUN_ID="$GITHUB_RUN_ID" \
    GITHUB_SHA="$GITHUB_SHA" RUNNER_ENVIRONMENT="$RUNNER_ENVIRONMENT" LIBGUESTFS_BACKEND=direct \
    /usr/bin/python3 -IB tools/qa/signedab2703/probe.py "$1" "$2"
jq -e --arg case "$2" --arg sha "$GITHUB_SHA" --arg id "$GITHUB_RUN_ID" '
  .passed and .case==$case and .candidate.source_commit==$sha and .candidate.run==$id and
  .candidate.version=="27.0.3" and .sessions.seed.oobe_opened and
  all(.sessions|to_entries[]|select(.key!="seed"); .value.pam_login and (.value.oobe_opened|not)) and
  .first.wrong_key_rejected and .first.staged and .returned.home==.persisted.home and
  (if $case=="legacy" then .baseline.version=="27.0.2" and .first.payload_sha256==.candidate.iso_sha256
   else .first.near_full_rejected and .unplug.partial_cleaned and .second.staged and
        .second.readonly_usb and .second.bundle_sha256==.unplug.bundle_sha256 and
        .second.payload_sha256!=.first.payload_sha256 and .persisted.slot=="A" end)
' "$RUNNER_TEMP/signedab2703/report.json"

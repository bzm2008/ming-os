#!/usr/bin/env bash
set -Eeuo pipefail
[[ $# == 0 && $GITHUB_ACTIONS == true && $CI == true && $RUNNER_ENVIRONMENT == github-hosted &&
   $RUNNER_TEMP == /home/runner/work/_temp && $GITHUB_JOB == image && $GITHUB_EVENT_NAME == push &&
   $GITHUB_REPOSITORY == bzm2008/ming-os && $GITHUB_REF == refs/heads/codex/ming-os-27-0-2 &&
   $GITHUB_SHA =~ ^[a-f0-9]{40}$ && $(git rev-parse HEAD) == "$GITHUB_SHA" &&
   $SEALED_MEDIA_HASH =~ ^[a-f0-9]{64}$ && $SEALED_MEDIA_BYTES =~ ^[1-9][0-9]{9}$ &&
   -c /dev/kvm && ! -e $RUNNER_TEMP/storage2702 && ! -L $RUNNER_TEMP/storage2702 ]]
sudo timeout --kill-after=15s 1950s unshare --net -- env -i \
    PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 CI=true GITHUB_ACTIONS=true LIBGUESTFS_BACKEND=direct \
    GITHUB_REPOSITORY="$GITHUB_REPOSITORY" GITHUB_REF="$GITHUB_REF" RUNNER_ENVIRONMENT="$RUNNER_ENVIRONMENT" \
    GITHUB_JOB="$GITHUB_JOB" GITHUB_EVENT_NAME="$GITHUB_EVENT_NAME" GITHUB_RUN_ID="$GITHUB_RUN_ID" \
    GITHUB_RUN_ATTEMPT="$GITHUB_RUN_ATTEMPT" GITHUB_SHA="$GITHUB_SHA" CANDIDATE_SHA="$GITHUB_SHA" \
    SEALED_MEDIA_HASH="$SEALED_MEDIA_HASH" SEALED_MEDIA_BYTES="$SEALED_MEDIA_BYTES" MING_STORAGE_2702=files \
    /usr/bin/python3 -IB tools/qa/storage2702/files.py
jq -e --arg sha "$GITHUB_SHA" --arg hash "$SEALED_MEDIA_HASH" --arg bytes "$SEALED_MEDIA_BYTES" \
   --arg run "$GITHUB_RUN_ID" --arg attempt "$GITHUB_RUN_ATTEMPT" '
   .passed == true and .version=="27.0.2" and .probe=="files" and .firmware=="bios" and
   .synthetic_only==true and .physical_hardware==false and .commit==$sha and .sha256==$hash and
   .image_run==$run and .attempt==$attempt and (.size|tostring)==$bytes' "$RUNNER_TEMP/storage2702/storage-verdict.json"

#!/usr/bin/env bash
set -euo pipefail
[[ $RUNNER_TEMP == /home/runner/work/_temp && $GITHUB_ACTIONS == true && $CI == true &&
   $RUNNER_ENVIRONMENT == github-hosted && -c /dev/kvm && $(git rev-parse HEAD) == "$GITHUB_SHA" ]]
sudo timeout --kill-after=15s 2200s unshare --net -- env -i \
    PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 CI=true GITHUB_ACTIONS=true \
    GITHUB_REPOSITORY="$GITHUB_REPOSITORY" GITHUB_REF="$GITHUB_REF" GITHUB_RUN_ID="$GITHUB_RUN_ID" \
    GITHUB_SHA="$GITHUB_SHA" RUNNER_ENVIRONMENT="$RUNNER_ENVIRONMENT" LIBGUESTFS_BACKEND=direct \
    /usr/bin/python3 -IB tools/qa/signedab2702/probe.py
jq -e --arg sha "$GITHUB_SHA" --arg id "$GITHUB_RUN_ID" '
  .passed == true and .candidate.source_commit==$sha and .candidate.run==$id and
  .candidate.version=="27.0.2" and .baseline.iso_sha256=="74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a" and
  .first.real_offline_stage and .retry.real_offline_stage and .first.wrong_key_rejected and
  .first.payload_corruption_rejected and .rejected.transaction=="rollback_required" and
  .recovered.transaction=="rolled_back" and .persisted.transaction=="confirmed" and
  .upgraded.home==.returned.home and .returned.home==.persisted.home and
  .sessions.seed.oobe_opened and
  all(.sessions.recovered,.sessions.upgraded,.sessions.returned,.sessions.persisted; .pam_login and (.oobe_opened|not))' \
  "$RUNNER_TEMP/signedab2702/report.json"

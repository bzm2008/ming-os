#!/bin/bash
set -euo pipefail
[[ $# == 0 ]]
[[ $RUNNER_TEMP == /home/runner/work/_temp && $GITHUB_ACTIONS == true && $CI == true &&
   $RUNNER_ENVIRONMENT == github-hosted && -c /dev/kvm && $(git rev-parse HEAD) == "$GITHUB_SHA" ]]
sudo timeout --kill-after=15s 3000s unshare --net --mount --propagation private -- env -i \
    PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 CI=true GITHUB_ACTIONS=true \
    GITHUB_REPOSITORY="$GITHUB_REPOSITORY" GITHUB_REF="$GITHUB_REF" GITHUB_RUN_ID="$GITHUB_RUN_ID" \
    GITHUB_SHA="$GITHUB_SHA" RUNNER_ENVIRONMENT="$RUNNER_ENVIRONMENT" LIBGUESTFS_BACKEND=direct \
    /usr/bin/python3 -IB tools/qa/signedab2703/probe.py uefi legacy fault
jq -e --arg sha "$GITHUB_SHA" --arg id "$GITHUB_RUN_ID" '
  .passed and .mode=="fault" and .case=="legacy" and .firmware=="uefi" and
  .qa_source==$sha and .qa_run==$id and .candidate.version=="27.0.3" and
  .candidate.source_commit=="dee7a0cad109c962638297949df17babd016f52e" and .candidate.run=="53284040819" and
  .baseline.version=="27.0.2" and .first.payload_sha256==.candidate.iso_sha256 and
  .first.wrong_key_rejected and .first.staged and .["first-pending"].transaction=="pending" and
  .reset.guest_reset and .reset.actual_slot=="B" and .fault.slot=="B" and
  .rejected.transaction=="rollback_required" and .rejected.saved=="A" and .rejected.next=="A" and
  .recovered.transaction=="rolled_back" and .recovered.saved=="A" and .recovered.next==null and
  .recovered.home==.before and .rejected.home==.before and
  all(.recovered,.rejected; .migration_receipt and .identity_preserved and .boot_payload_intact) and
  .sessions.seed.oobe_opened and .sessions.recovered.pam_login and .sessions.recovered.slot=="A" and
  .sessions.recovered.oobe_opened==false and .continuity.automatic_health_rollback and
  .continuity.manual_grub_selection==false and .production_signing==false
' "$RUNNER_TEMP/signedab2703/report.json"

#!/bin/bash
# Run in the same hosted job as a verified build. No download or publishing.
set -euo pipefail
case ${TEST_BUILT_2703:-0} in
    1)
        [[ ${1:-} == exact ]]
        branch=refs/heads/codex/ming-os-27-0-3
        sizes='^(25[.]99|26|retail28)$'
        version=27.0.3
        ;;
    0)
        branch=refs/heads/codex/ming-os-27-0-2
        sizes='^(27[.]99|28|retail32|32|48)$'
        version=27.0.2
        if [[ ${1:-} == remaster ]]; then version=27.0.1; fi
        ;;
    *) exit 2 ;;
esac
[[ $GITHUB_ACTIONS == true && $GITHUB_REPOSITORY == bzm2008/ming-os &&
   $RUNNER_ENVIRONMENT == github-hosted && $GITHUB_REF == "$branch" &&
   $GITHUB_SHA =~ ^[a-f0-9]{40}$ && $(git rev-parse HEAD) == "$GITHUB_SHA" &&
   $RUNNER_TEMP == /home/runner/work/_temp && -c /dev/kvm ]]
scope=$1
shift
[[ $scope == exact || $scope == remaster ]]
qa=tools/qa/installer2702
if [[ $# == 1 && $1 == input && $scope == remaster ]]; then
    driver=input_probe.py
    result=$RUNNER_TEMP/manual-input/report.json
    limit=600
elif [[ $# == 1 && $1 == manual ]]; then
    driver=manual_accept.py
    result=$RUNNER_TEMP/manual-install/report.json
    limit=1250
elif [[ $# == 2 && $1 =~ ^(bios|uefi)$ && $2 =~ $sizes ]]; then
    driver=floor.py
    result=$RUNNER_TEMP/floor-results/$1/$2/report.json
    limit=730
    if [[ $scope == remaster && $2 == 28 ]]; then limit=1200; fi
else
    echo "expected manual or {bios|uefi} and a capacity matching $sizes" >&2
    exit 2
fi
[[ ! -e "$result" && ! -L "$result" ]]
args=("$RUNNER_TEMP")
if [[ $driver == floor.py ]]; then args+=("$1" "$2"); fi
sudo timeout --kill-after=10s "${limit}s" unshare --net -- env -i \
    PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 CI=true GITHUB_ACTIONS=true TEST_BUILT_2703="${TEST_BUILT_2703:-0}" \
    GITHUB_REPOSITORY="$GITHUB_REPOSITORY" GITHUB_REF="$GITHUB_REF" RUNNER_ENVIRONMENT="$RUNNER_ENVIRONMENT" \
    GITHUB_SHA="$GITHUB_SHA" GITHUB_RUN_ID="$GITHUB_RUN_ID" LIBGUESTFS_BACKEND=direct \
    /usr/bin/python3 -IB "$qa/$driver" "${args[@]}" "$scope"
if [[ $driver == input_probe.py ]]; then
    jq -e --arg sha "$GITHUB_SHA" '.diagnostic_complete and .passed==false and .installation_confirmed==false
        and .password_generated==false and .untouched==[true,true]
        and .source.qa_source==$sha and .source.media_scope=="remaster" and .source.qa_only
        and .source.release_authorized==false and (.source.input_probe_sha256|length==64)' "$result"
    exit 0
fi
jq -e --arg version "$version" --arg scope "$scope" --arg commit "$GITHUB_SHA" --arg run "$GITHUB_RUN_ID" '
    .passed and ((.source // .lab) |
        .version==$version and .media_scope==$scope and .qa_source==$commit and .qa_run==($run|tonumber)
        and .release_authorized==false and .qa_only==true
        and (.iso_sha256|test("^[a-f0-9]{64}$")))' "$result"
if [[ $driver == manual_accept.py ]]; then
    jq -e '.new_linux_disk_only_login and .summary_only_explicit_root and .deliberate_changes_correct
        and .independent_disk_bytewise_identical and (.matching_untouched_fields | all)
        and .vda1_mount=="/boot/efi" and .vda1_format==false and .vda3_mount=="/" and .vda3_format==true
        and .live_media.writable_secondary and .installed_media.live_iso==false and .installed_media.secondary_bytes==null
        and ([."primary-before", ."secondary-before", ."primary-after", ."secondary-after"] |
          all(.intended_root and .single_disk_only and .disk_readonly and .clean_exit))' "$result"
else
    jq -e --arg firmware "$1" --arg size "$2" '
        .firmware==$firmware and .capacity_bytes==({
          "25.99":27906549760,"26":27917287424,"retail28":28000000000,
          "27.99":30054033408,"28":30064771072,"retail32":32000000000,
          "32":34359738368,"48":51539607552}[$size]) and
        .exact_capacity_checked_by_qmp and
        (if $size=="27.99" or $size=="25.99" then
            .disk_identical_to_blank and .refused_before_account and .erase_control_hidden and
            ($size!="25.99" or (.write_counters.wr_bytes==0 and .write_counters.wr_operations==0
                and .write_counters.unmap_operations==0 and .guided_minimum_bytes==27917287424))
         else .disk_only_login and .shut_down_cleanly and .functional_layout_passed
           and .installed_build_id==.lab.embedded_build and ."installed-media".live_iso==false
           and .layout.root_a.part_size>=10737418240 and .layout.root_b.part_size>=10737418240
           and .layout.boot.part_size>=1073741824
           and .layout.home.part_size>=(if .lab.version=="27.0.3" then 4294967296 else 6442450944 end)
         end)' "$result"
fi

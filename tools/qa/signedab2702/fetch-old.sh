#!/usr/bin/env bash
# Fetch only the archived source installation. No credentials enter the VM job.
set -euo pipefail
[[ $GITHUB_ACTIONS == true && $RUNNER_ENVIRONMENT == github-hosted &&
   $GITHUB_REPOSITORY == bzm2008/ming-os && $GITHUB_REF == refs/heads/codex/ming-os-27-0-2 &&
   $RUNNER_TEMP == /home/runner/work/_temp && ! -e $RUNNER_TEMP/old2701 && ! -L $RUNNER_TEMP/old2701 ]]
test "$(git rev-parse HEAD)" = "$GITHUB_SHA"
id=52952548523
sha=5669ed59e2f33d0004cc076e3dfb1892e824be9c
api="repos/$GITHUB_REPOSITORY/actions/runs/$id"
gh api "$api" | jq -e --arg sha "$sha" '
  .event=="push" and .head_repository.full_name=="bzm2008/ming-os" and
  .head_branch=="codex/ming-os-27-0-1" and .head_sha==$sha and .path==".github/workflows/ming-2701-iso.yml"'
gh api "$api/jobs" | jq -e '[.jobs[] | select(.name=="image" and .conclusion=="success")]|length==1'
gh run download "$id" -n "ming27-release-$sha" --dir "$RUNNER_TEMP/old2701"

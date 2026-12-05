# GitHub OTA and Agent Collaboration Plan

> **For agentic workers:** Execute the checked tasks inline in this session. Preserve all existing untracked release materials.

**Goal:** Publish the current signed Ming Tea preview packages as a verified GitHub Release mirror and make repository collaboration through online coding agents predictable.

**Architecture:** Treat the production-signed `latest.json` as the trust source. A local release command verifies the manifest and every package before uploading assets to a GitHub prerelease. Repository contribution guidance, issue/PR templates, and hosted CI provide the collaboration path for GPT DOS and other agents.

**Tech Stack:** Node.js 22, GitHub CLI, GitHub Actions, Gradle wrapper.

**Spec:** User request to update the GitHub repository for OTA convenience and online GPT DOS collaboration.

## Global Constraints

- Keep production signing private keys out of the repository and GitHub Actions.
- Keep the existing Gitee primary and SCA fallback OTA endpoints unchanged.
- Preserve user-created untracked files and release inputs.
- Publish only artifacts whose size and SHA-256 match the production-signed manifest.

---

### Task 1: Verified GitHub Preview Publisher

**Files:**
- Create: `apps/ming-agent/bin/publish-github-preview.mjs`
- Test: `apps/ming-agent/app-chat/test/github-preview-publisher.test.mjs`

**Interfaces:**
- Consumes: `<release-directory>` containing `latest.json` and assets named by each manifest URL.
- Produces: A GitHub prerelease tagged `v<manifest.version>` with verified packages, `latest.json`, and `SHA256SUMS`.

- [ ] Validate the signed manifest with the tracked public key and verify each listed asset's size and SHA-256 before any GitHub mutation.
- [ ] Create or update the prerelease using `gh`, then upload validated assets.
- [ ] Test manifest and bundle validation with generated Ed25519 fixtures and mismatched assets.

### Task 2: Online Agent Collaboration Entry

**Files:**
- Create: `CONTRIBUTING.md`
- Create: `.github/PULL_REQUEST_TEMPLATE.md`
- Create: `.github/ISSUE_TEMPLATE/task.yml`

**Interfaces:**
- Consumes: Repository structure and existing `AGENTS.md` rules.
- Produces: A documented issue-to-branch-to-PR workflow usable by GPT DOS and other hosted agents.

- [ ] Document branch scope, required tests, OTA trust boundaries, and PR handoff.
- [ ] Add structured task issue and PR templates.

### Task 3: Pull Request Checks and Release

**Files:**
- Create: `.github/workflows/ming-tea-pr-checks.yml`
- Modify: `README.md`

**Interfaces:**
- Consumes: Existing Ming Tea Node tests and Android Gradle wrapper.
- Produces: Hosted PR checks and a documented GitHub preview release command.

- [ ] Run Ming Tea Node tests and Android unit tests/build on pull requests to `master`.
- [ ] Document the current release status and GitHub mirror publishing command.

### Task 4: Verify and Publish

- [ ] Run focused tests and Android Gradle verification.
- [ ] Publish `26.4.3-preview` from the existing prepared artifact directory.
- [ ] Commit only the planned tracked changes and push the existing PR branch.
- [ ] Confirm GitHub Release assets and PR checks.

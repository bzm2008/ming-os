# Ming OS OTA Acceptance Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Provide a repeatable Ming OS amd64 installed-target OTA verifier and CI entry without weakening the release gate.

**Architecture:** The verifier runs on an already installed Ming OS amd64 target, installs the old and new signed `.deb` packages through the system package path, drives the desktop preload API, and records discovery, manifest verification, package hash, replacement, relaunch, and session retention. CI validates the verifier and package contract on Linux, while real installed-target evidence remains dependent on a Ming OS host or self-hosted runner.

**Tech Stack:** Node.js 22, Electron, Debian packages, Ed25519 manifests, SHA-256, GitHub Actions.

**Spec:** `/Users/mac/ming-os/state/ota-acceptance-2026-12-05.md` and the active OTA objective.

## Global Constraints

- A real Ming OS target must report `ID=ming-os` in `/etc/os-release`.
- The verifier must not rewrite `/etc/os-release`, use a generic container, or count static package inspection as installed-target acceptance.
- The production release remains unpublished until the verifier records a complete passed run.
- Evidence must omit private keys, tokens, passwords, and authorization codes.

### Task 1: Add the installed-target Linux verifier

**Files:**
- Create: `apps/ming-agent/bin/verify-linux-ota.mjs`
- Test: `apps/ming-agent/app-chat/test/ming-update.test.mjs`

**Interfaces:**
- Inputs: `OLD_DEB NEW_DEB MANIFEST TLS_CERT TLS_KEY EVIDENCE_DIR`
- Output: `linux-ota-result.json`, installer logs, and a non-zero exit on any failed assertion.

- [ ] Check the target architecture and `/etc/os-release` before installing.
- [ ] Launch the installed desktop with isolated state and update URL inputs.
- [ ] Create a persistent session, call `checkUpdate()`, download the signed package, verify SHA-256 and byte count, install the new package, relaunch, and confirm the session ID remains available.
- [ ] Record `status`, versions, target, source, discovery, download hash, and after-install session IDs without secrets.

### Task 2: Add Linux acceptance workflow and host gate

**Files:**
- Create: `.github/workflows/ming-linux-ota-acceptance.yml`
- Modify: `state/ota-acceptance-2026-12-05.md`

**Interfaces:**
- Workflow labels: `self-hosted`, `ming-os`, `x64`.
- It builds both packages, creates an isolated signed manifest, runs the verifier, and uploads evidence.

- [ ] Build the old and new `.deb` packages with the isolated public key.
- [ ] Run package and verifier contract checks on a normal Ubuntu runner.
- [ ] Keep the full installed-target job on the explicit self-hosted Ming OS label so a green generic Linux job cannot be mistaken for acceptance.
- [ ] Document the exact runner requirement and current absence of an available runner.

### Task 3: Verify and commit the deliverable

- [ ] Run Node syntax checks and existing app-chat tests.
- [ ] Run `git diff --check`.
- [ ] Commit only the verifier, workflow, plan, and acceptance-status updates.

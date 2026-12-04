# Ming Tea OTA Platform Acceptance Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Produce repeatable evidence for Windows x64, macOS arm64, and Ming OS amd64 OTA discovery, signature and hash verification, replacement installation, relaunch, and session retention before release links are opened.

**Architecture:** Keep the existing signed manifest and platform packaging code. Add a macOS-native GitHub workflow and a small QA runner that creates an isolated signed manifest, starts a local HTTPS source, installs an old package, asserts a newer version is discovered, installs the downloaded package, and checks the same state directory after relaunch. Keep Ming OS evidence separate because the current host has no QEMU or Ming OS installation target.

**Tech Stack:** GitHub Actions, macOS arm64 runner, Node.js 22, Electron package scripts, Ed25519 manifests, native `installer`, shell and Node test scripts.

**Spec:** External goal `验收并补齐铭荼 Windows x64、macOS arm64、Ming OS amd64 三端 OTA`.

## Global Constraints

- Windows OTA assets must be `.exe` or `.msi`.
- macOS OTA assets may be `.pkg` or `.dmg` and must be installed by the native installer path.
- Ming OS desktop packages require `ID=ming-os` in `/etc/os-release`.
- Release links remain closed until all three platform evidence sets are complete.
- Signing keys and credentials must stay in the isolated QA workspace or the runner secret store.

### Task 1: Add the macOS OTA acceptance runner

**Files:**
- Create: `.github/workflows/ming-macos-ota-acceptance.yml`
- Create: `apps/ming-agent/bin/verify-macos-ota.mjs`

**Interfaces:**
- Consumes `package-macos.sh`, `create-release-manifest.mjs`, `ming-update.mjs`, and the Electron IPC methods `checkUpdate`, `listSessions`.
- Produces an uploaded evidence directory with discovery, signature, download hash, installer, launch, and session-retention records.

- [ ] Build isolated 26.4.2 and 26.4.3 `.pkg` files on the native `macos-15` arm64 runner.
- [ ] Start an HTTPS test source and publish a signed 26.4.3 manifest.
- [ ] Install 26.4.2, create a session, assert `update_available`, download and verify the package, install 26.4.3, relaunch, and assert the session ID remains.
- [ ] Upload logs, manifest, public key, package hash, and final result as an artifact.

### Task 2: Validate current platform gates and preserve release state

**Files:**
- Modify: `docs/handoff/HANDOFF-2026-11-21.md` only if fresh evidence changes the documented state.
- Test: existing `apps/ming-agent/app-chat/test/*.test.mjs` and package scripts.

**Interfaces:**
- Consumes the Windows run URL and the macOS artifact produced by Task 1.
- Produces a checklist stating which platform evidence is complete and which Ming OS prerequisite remains unavailable.

- [ ] Run focused desktop OTA tests and `git diff --check`.
- [ ] Query Tencent Cloud resources with the correct CLI syntax and record whether a real Ming OS target exists.
- [ ] Do not alter production manifests or download links while Ming OS evidence is missing.

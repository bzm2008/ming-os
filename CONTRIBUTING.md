# Contributing to Ming OS

Ming OS accepts changes from maintainers, hosted coding agents, and GPT DOS sessions through ordinary GitHub branches and pull requests.

## Agent workflow

1. Start from `master` or the branch named in the task and create a focused branch such as `agent/<short-topic>`.
2. Read `AGENTS.md` and the relevant README before editing.
3. Keep one behavioral change per pull request. Do not add files under `state/`, `.wrangler/`, or local build output unless the task explicitly asks for evidence.
4. Run the narrowest relevant tests, then include the exact commands and results in the pull request body.
5. Let GitHub Actions finish before asking for review. A hosted agent may continue by pushing another commit to the same branch.

## OTA trust boundary

The signed `latest.json` manifest is authoritative for desktop and Android updates. Clients check Gitee first, then the fixed GitHub `ming-tea-preview` channel, and finally `https://sca-hub.cn/api/ming-tea/update`. When multiple signed mirrors are reachable, the highest verified version wins, so the GitHub channel can carry a newer preview. Never commit a release signing key, account token, device credential, or generated private key. The production URL remains the final recovery source.

To publish the prepared preview directory after the packages have been uploaded to the production download service:

```bash
node apps/ming-agent/bin/publish-github-preview.mjs state/release-26.4.3-preview
```

The command verifies the tracked public key, every platform's size and SHA-256, and the GitHub asset list before returning the Release URL. It requires an authenticated `gh` CLI with permission to create releases in `bzm2008/ming-os`.

## Validation shortcuts

```bash
npm test --prefix apps/ming-agent/app-chat
./gradlew -p apps/ming-agent/android testDebugUnitTest assembleDebug
```

For a real installed Ming OS target, use the manually dispatched `Ming Tea Ming OS amd64 OTA acceptance` workflow. The workflow must run on the labeled self-hosted target and must not be replaced with a local simulation in a release claim.

## Pull requests

Describe the user-visible behavior, the files changed, the tests run, and any release or security impact. If the change affects OTA, include the manifest source, target platform, and whether the package was signed or is preview-only.

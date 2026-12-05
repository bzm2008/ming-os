# Ming Tea OTA 发布与网页入口 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 验证并发布带 Ed25519 签名、SHA-256 校验和双源回退的铭荼 OTA 清单，在网页开放更新与 Windows、macOS、Ming OS 预览版入口，并验证左侧报告问题反馈闭环。

**Architecture:** 以 `latest.json` 为唯一发布事实，Gitee raw 作为主源，`sca-hub.cn/api/ming-tea/update` 作为生产备用源。客户端先验签清单，再按当前平台下载并校验大小与 SHA-256。网页只根据生产接口返回的 `release.published` 和资产列表展示入口，反馈入口通过 IM Hub/站点反馈服务保存并可在后台查询。

**Tech Stack:** Node.js 22、Electron、React/Vite、Express、Ed25519、SHA-256、Gitee raw、SSH、Debian/Ming OS、Gradle/Android。

**Spec:** 本轮用户目标与既有 OTA 实现，重点文件为 `/Users/mac/ming-os/apps/ming-agent/app-chat/ming-update.mjs`、`/Users/mac/ming-os/apps/ming-agent/bin/create-release-manifest.mjs`、`/Users/mac/scallion/routes/mingTeaRelease.js`、`/Users/mac/scallion/src/pages/MingTea.jsx`。

## Global Constraints

- 生产发布目录使用首尔腾讯云 `tc-scallion:/srv/scallion/downloads/ming-tea`。
- Gitee 仓库使用 `bai-sca/ming-tea-updates` 的 `main/latest.json`。
- 签名算法必须为 Ed25519，公钥必须匹配生产验证公钥。
- 每个资产必须记录 HTTPS URL、文件大小和 SHA-256，客户端下载后重新校验。
- Windows 包只能在真实 Windows 构建环境验证后发布。
- macOS 正式预览包必须通过签名检查。若没有 Developer ID 和公证凭据，保持未发布并记录缺口。
- 只有公网双源、客户端验签、平台跳转和反馈闭环全部验证后，才打开网页生产入口。
- 不上传或输出任何私钥、访问令牌、密码或验证码。

---

### Task 1: 建立发布审计记录与签名匹配证据

**Files:**
- Create: `docs/superpowers/plans/2026-11-30-ming-tea-ota-release.md`（本计划）
- Create: `state/release-audit-2026-11-30.md`
- Test: shell 与 Node crypto 命令输出

**Interfaces:**
- Consumes: 生产公钥 `/Users/mac/scallion/config/ota-release.minisign.pub` 和候选私钥路径。
- Produces: 不含秘密内容的密钥匹配结论、构建机状态和阻塞项清单。

- [ ] **Step 1: 核对生产公钥和候选 Ed25519 私钥的公钥指纹**

运行：

```bash
openssl pkey -in /Users/mac/pm-hub/state/ming-tea/signing/update-private.pem -pubout -outform DER | shasum -a 256
openssl pkey -pubin -in /Users/mac/scallion/config/ota-release.minisign.pub -pubout -outform DER | shasum -a 256
```

Expected: 两个摘要一致，或明确记录候选私钥不匹配。

- [ ] **Step 2: 检查 macOS、Windows、Ming OS 构建前置条件**

运行：

```bash
security find-identity -v -p codesigning
ssh -o BatchMode=yes -o ConnectTimeout=10 ming-wsl 'hostname; powershell -NoProfile -Command "$PSVersionTable.PSVersion"'
test -f /Users/mac/ming-os/state/artifacts/job-e1dc5371/ming-os-26.4.2-home-amd64-rc4-fast-test.iso
```

Expected: 输出每个平台可用性。没有凭据的平台保留为阻塞，不伪造发布资产。

- [ ] **Step 3: 保存审计结果**

把版本、命令、退出码和阻塞项写入 `state/release-audit-2026-11-30.md`，不写入密钥内容。

---

### Task 2: 生成并本地验签正式清单

**Files:**
- Create: `state/ming-tea-release-0.2.0/spec.json`
- Create: `state/ming-tea-release-0.2.0/latest.json`
- Test: `/Users/mac/scallion/lib/mingTeaReleaseManifest.test.js`

**Interfaces:**
- Consumes: 已通过签名与平台验证的资产文件。
- Produces: `latest.json`，供 Gitee 与生产备用源使用。

- [ ] **Step 1: 选定真实资产并计算哈希**

运行：

```bash
shasum -a 256 <asset>
stat -f '%z' <asset>
```

Windows/macOS 资产缺失或不满足签名要求时，不得放入清单。

- [ ] **Step 2: 写入发布规格**

规格必须包含版本、说明和平台键。平台键使用 `windows-x86_64`、`darwin-aarch64`、`linux-x86_64`、`ming-os-x86_64` 中已实现的映射，若现有 schema 不接受 Ming OS 专用键，则使用现有 linux 键并在网页标签中标识 Ming OS。

- [ ] **Step 3: 使用生产私钥生成清单**

运行：

```bash
MING_TEA_RELEASE_SIGNING_KEY_FILE=/Users/mac/pm-hub/state/ming-tea/signing/update-private.pem \
node /Users/mac/ming-os/apps/ming-agent/bin/create-release-manifest.mjs \
  state/ming-tea-release-0.2.0/spec.json \
  state/ming-tea-release-0.2.0/latest.json
```

Expected: 生成文件且权限不超过 `0644`，清单不包含本机路径。

- [ ] **Step 4: 用 Scallion 验证清单**

运行：

```bash
node --test /Users/mac/scallion/lib/mingTeaReleaseManifest.test.js /Users/mac/scallion/routes/mingTeaRelease.test.js
```

Expected: 所有测试通过，并覆盖签名、资产字段、平台跳转和未发布状态。

---

### Task 3: 完成可发布资产与客户端链路验证

**Files:**
- Modify only if needed: `/Users/mac/ming-os/apps/ming-agent/app-chat/ming-update.mjs`
- Test: `/Users/mac/ming-os/apps/ming-agent/app-chat/test/ming-update.test.mjs`

**Interfaces:**
- Consumes: Task 2 的清单和双源 URL。
- Produces: `update_available`、`up_to_date`、`not_published`、`unavailable`、`invalid_manifest` 的可重复结果。

- [ ] **Step 1: 运行更新器单元测试**

运行：

```bash
node --test /Users/mac/ming-os/apps/ming-agent/app-chat/test/ming-update.test.mjs
```

- [ ] **Step 2: 对本地清单执行完整下载校验**

使用本地静态 HTTP 服务，验证清单签名、平台选择、下载大小和 SHA-256。覆盖 Gitee 主源失败后生产备用源成功。

- [ ] **Step 3: 对错误路径执行回归**

验证重复下载、截断响应、错误大小、错误哈希、取消和超时都不会留下临时文件。

- [ ] **Step 4: 只有测试失败时才修改更新器**

保持现有 API 与旧环境变量兼容，任何修改后重新运行全部更新测试。

---

### Task 4: 上传 Gitee 与首尔生产共享目录并验证公网

**Files:**
- Modify: Gitee `bai-sca/ming-tea-updates/main/latest.json`
- Create/Modify: `tc-scallion:/srv/scallion/downloads/ming-tea/*`

**Interfaces:**
- Consumes: Task 2 的正式清单与已验证资产。
- Produces: 两个公网可读、内容一致的更新源。

- [ ] **Step 1: 逐个上传资产并核对远端哈希**

运行 `scp` 后在远端使用 `sha256sum`，结果必须与清单一致。

- [ ] **Step 2: 上传 Gitee 清单**

通过已配置的 Gitee 工作流提交 `latest.json`，确认 raw URL 返回 HTTP 200。若本机没有认证，记录需要用户完成网页登录，不打印凭据。

- [ ] **Step 3: 上传生产清单和资产**

使用 `scp` 上传到 `/srv/scallion/downloads/ming-tea`，确认生产进程可以读到该目录。

- [ ] **Step 4: 验证双源内容**

运行：

```bash
curl --fail --silent --show-error https://gitee.com/bai-sca/ming-tea-updates/raw/main/latest.json
curl --fail --silent --show-error https://sca-hub.cn/api/ming-tea/update
```

Expected: 两份清单版本、签名、平台和哈希完全一致。

---

### Task 5: 开放网页更新与三端预览入口

**Files:**
- Modify: `/Users/mac/scallion/src/pages/MingTea.jsx`
- Modify if needed: `/Users/mac/scallion/routes/mingTeaRelease.js`
- Test: `/Users/mac/scallion/routes/mingTeaRelease.test.js`

**Interfaces:**
- Consumes: 生产 `/api/ming-tea/tiers` 的发布状态。
- Produces: 网页只在 `release.published=true` 且存在对应资产时显示下载入口，展示版本、平台、大小和校验提示。

- [ ] **Step 1: 先用未发布响应确认入口隐藏**

运行：

```bash
curl -i https://sca-hub.cn/api/ming-tea/tiers
```

Expected: `release.published=false` 时网页不展示下载按钮。

- [ ] **Step 2: 补齐平台显示名称**

Windows、macOS、Ming OS 三个平台必须分别显示。Ming OS 预览版使用独立文案和链接，不能让用户误以为是通用 Linux 包。

- [ ] **Step 3: 增加页面级验收**

构建 Scallion 前端并检查产物包含入口、版本和反馈链接，未发布状态仍保持隐藏。

- [ ] **Step 4: 生产发布后重新验证入口**

读取生产页面和 API，确认按钮 href 指向清单资产 URL，下载响应为预期 MIME 类型。

---

### Task 6: 验证左侧“报告问题”反馈闭环

**Files:**
- Modify only if needed: `/Users/mac/ming-os/apps/ming-agent/im-hub/public/index.html`
- Modify only if needed: `/Users/mac/ming-os/apps/ming-agent/im-hub/public/app.js`
- Test: `/Users/mac/ming-os/apps/ming-agent/im-hub/tests/workspace-feedback.test.mjs`

**Interfaces:**
- Consumes: 左侧反馈入口、`POST /api/feedback`、站点 feedback service。
- Produces: 带来源、平台、版本和问题描述的反馈记录与编号。

- [ ] **Step 1: 运行反馈测试**

运行：

```bash
npm test -- --test-name-pattern='feedback|问题|report'
```

- [ ] **Step 2: 提交隔离测试反馈**

使用随机无敏感内容的测试文本，验证 HTTP 201/200、记录编号和后台可查询性。

- [ ] **Step 3: 检查左侧入口可见性**

通过静态页面和浏览器烟测确认窄窗口、桌面和移动布局均能打开反馈表单。

---

### Task 7: 生产门禁与发布状态核对

**Files:**
- Modify: 生产共享目录与 Gitee 发布记录
- Test: 公网 curl、客户端测试和页面检查

**Interfaces:**
- Consumes: Tasks 1-6 的证据。
- Produces: 最终门禁报告和 `product.release.published=true`。

- [ ] **Step 1: 运行全部测试**

```bash
node --test /Users/mac/scallion/routes/mingTeaRelease.test.js /Users/mac/scallion/lib/mingTeaReleaseManifest.test.js
node --test /Users/mac/ming-os/apps/ming-agent/app-chat/test/ming-update.test.mjs
npm test --prefix /Users/mac/ming-os/apps/ming-agent/im-hub
```

- [ ] **Step 2: 验证三端入口和下载**

分别检查 Windows、macOS、Ming OS 的 URL、HTTP 状态、文件大小和哈希。

- [ ] **Step 3: 验证客户端回退与安装前校验**

先阻断 Gitee，再检查客户端是否使用主站备用源；下载篡改包时必须拒绝。

- [ ] **Step 4: 生成并保存门禁报告**

将真实结果写入 `state/release-audit-2026-11-30.md`，注明仍存在的外部阻塞。

- [ ] **Step 5: 只有全部通过才开放生产入口**

如果任一平台没有真实签名、构建或公网资产，保持 `release.published=false`，不要伪造成功。

---


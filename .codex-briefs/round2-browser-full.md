# 本轮增量任务：Ming 浏览器收口（2026-11-21）

## 现状（先读，别重写）

`apps/ming-browser/` 已经有：`firefox-policy.json`、`user.js`、`install.sh`、`ming-browser.desktop`、`README.md`、
`extension/`（manifest.json、background.js、content_scripts/page.js、sidebar/{index.html,sidebar.js,sidebar.css}）、
`native-host/`（`ming-browser-host`、`os.ming.browser.json`、`os.ming.AI1.service`）、`icons/`。

镜像侧已经接好：`build_onion_os.sh:284,369,1096` 拷贝、`modules/02_apps.sh:697-703` 调 `install.sh --image`。

**所以不要重写扩展主体**，本轮做下面 4 件收口。

## 1. AI 扩展实际没进镜像（最高优先级缺口）

实测事实：`install.sh` 只有在存在 `apps/ming-browser/ming-ai.xpi` 时才把它装成
`/usr/share/ming-os/ming-browser/ming-ai.xpi` 并写进 Firefox 策略（`normal_installed`）。
**而这个 xpi 文件不存在**（`ls apps/ming-browser/*.xpi` → 无）。
结果：镜像里只有策略 + native host，**AI 侧边栏扩展根本不会被装上**，用户永远看不到侧边栏。

要求：
- 让 `extension/` 能被确定性地打包成 xpi（写一个 `apps/ming-browser/build-xpi.sh` 或 Makefile 目标，
  extension ID 必须是 `ming-browser@ming-os`，与 install.sh 的校验一致）
- 打包产物接入镜像构建链（`modules/02_apps.sh` 或 build_onion_os.sh），保证 `install.sh --image` 拿到 xpi
- 若签名是阻塞项，就在交付里写清：Firefox 对 `normal_installed` 的 file:// xpi 是否要求签名、
  在 ESR 上实测结论是什么；不许含糊过去
- 加 `require_file` 校验门证明 xpi/扩展确实进镜像

## 2. 补 `tests/test_ming_browser.py`（交付标准要求的，现在不存在）

必须能在本机跑（本机**没装 pytest**，自己建 venv 或 `pip install --user pytest`，命令写进 README）。
覆盖至少：
- `firefox-policy.json` 是合法 JSON、关键 policy 存在（禁用 Pocket/推荐、默认搜索引擎、Homepage）
- `install.sh --image` 在 `DESTDIR` 下能幂等地铺出 `/usr/share/dbus-1/services/os.ming.AI1.service`、
  `/usr/lib/mozilla/native-messaging-hosts/os.ming.browser.json`、`/usr/share/applications/ming-firefox.desktop`
- xpi 存在时会被装并且扩展 ID 校验（可造一个最小合法 xpi 做正例、一个 ID 错的做反例）
- `native-host/os.ming.browser.json` 的 `allowed_extensions` 只包含 `ming-browser@ming-os`（白名单不许放开）
- `ming-browser-host` 不许开网络监听、不许读浏览历史（隐私纪律）

**不许改断言/删测试/加 skip 凑绿。**

## 3. 前端也归你（用户 2026-11-21 决定）

不再有「Claude 写前端」的分工。`sidebar/` 的界面与交互（大字号、中文优先、四五十岁用户能用）由你自己改，
不要等别人。原有纪律不变：不许硬分叉 Firefox、不许收集浏览历史、不许自建代理。

## 4. 文档

`README.md` 已存在 → 核对与现状是否一致，补齐：怎么启用 AI 侧边栏（用户视角一步步）、
native messaging 注册位置、断网降级表现、已知限制。

## 5. 交付时必须回答

- 改动文件完整路径清单
- 每项怎么验证（命令 + 关键输出）
- 哪些没验证、为什么（尤其是必须真机确认的：Firefox ESR 启动、扩展加载、native messaging 通道）
- 需要用户拍板的决策（列出来，不要自己拍）

## 写入边界（防并发覆盖，硬规则）

另外两个长期会话正在同时改同一个仓库，按文件分工，**越界不要动**：

- **你独占**：`apps/ming-browser/**`、`modules/02_apps.sh`、`tests/test_ming_browser.py`
- **本轮不要改 `build_onion_os.sh`**（system 会话独占）。你需要的校验门/拷贝改动，写成可直接粘贴的
  补丁块放在交付报告里（标明插入位置），由 Lead 合并后统一验
- **不要动**：`modules/03_desktop.sh`、`modules/08_settings_hub.sh`、`apps/ming-agent/**`、`system/**`
- 同一文件改前先 `git status --short` 看一眼，改完再 `git diff --stat` 报给 Lead

## 纪律

- 4GB 底线：不许加常驻进程、不许自建代理/过滤
- 不许硬编码 API key；key 走系统层 `os.ming.AI1`
- 原定 3.5 小时是软目标，宁可超时也不许牺牲上述任一条
# Ming 浏览器开发 — Firefox ESR + AI 层

## 背景

Ming OS 的 AI 浏览器基于 Firefox ESR 二次开发（用户要求，理由是 Chrome 太重）。

**技术方案**：
- Firefox ESR + 企业策略 + 自研扩展（不硬分叉，避免跟进安全补丁）
- AI 能读取和分析页面内容
- 调用系统层 `os.ming.AI1` D-Bus 服务

## 你的任务

实现 Firefox ESR 配置 + AI 扩展的第一版。

### 第 1 步：Firefox ESR 基础配置（目标：30 分钟）

1. 创建 Firefox 企业策略配置文件
2. 禁用不必要的 Firefox 服务（Pocket、推荐等）
3. 预配置中文语言包和搜索引擎（百度、必应）

**文件结构**：
- `~/ming-os/apps/ming-browser/firefox-policy.json` — 企业策略
- `~/ming-os/apps/ming-browser/user.js` — 用户偏好设置

**参考**：
- Firefox 企业策略：https://github.com/mozilla/policy-templates

### 第 2 步：AI 扩展开发（目标：2 小时）

实现 Firefox WebExtension，功能：

**核心功能**：
1. **页面内容提取**：
   - 提取当前页面的文本内容
   - 提取页面截图（用于视觉理解）
   - 提取页面元数据（标题、URL、摘要）

2. **AI 交互面板**：
   - 侧边栏形式的对话界面
   - 能向 AI 提问关于当前页面的内容
   - 能执行 AI 建议的操作（如填充表单）

3. **D-Bus 集成**：
   - 通过 Native Messaging 调用系统层 `os.ming.AI1`
   - 处理断网降级（显示离线提示）

**技术栈**：
- WebExtension Manifest V2（Firefox 仍支持）
- Native Messaging（扩展 ↔ Python 脚本 ↔ D-Bus）
- 简单的 HTML/CSS/JS 对话界面

**文件结构**：
- `~/ming-os/apps/ming-browser/extension/` — WebExtension 代码
  - `manifest.json`
  - `sidebar/` — AI 对话侧边栏
  - `content_scripts/` — 页面内容提取
  - `background.js` — 后台脚本
- `~/ming-os/apps/ming-browser/native-host/` — Native Messaging 宿主（Python）

### 第 3 步：桌面集成（目标：1 小时）

1. 创建 `.desktop` 文件（应用图标和启动项）
2. 配置默认浏览器设置
3. 集成到 Ming OS 应用菜单

**文件结构**：
- `~/ming-os/apps/ming-browser/ming-browser.desktop`
- `~/ming-os/apps/ming-browser/icons/` — 应用图标

## 交付标准

1. **代码结构**：
   - `~/ming-os/apps/ming-browser/` — 完整浏览器配置和扩展
   - 能在 Debian 13 上安装和运行

2. **测试脚本**：
   - `~/ming-os/tests/test_ming_browser.py` — 测试扩展功能
   - 测试 Native Messaging 通信
   - 测试 D-Bus 调用

3. **文档**：
   - `~/ming-os/apps/ming-browser/README.md` — 安装和配置说明
   - 包含用户使用指南（如何启用 AI 侧边栏）

## 禁止事项

- ❌ 不要硬分叉 Firefox（只用企业策略和扩展）
- ❌ 不要在扩展里硬编码 API key
- ❌ 不要实现自己的网络代理或过滤
- ❌ 不要收集用户浏览历史（隐私优先）

## 验收

完成后运行：
```bash
cd ~/ming-os
python3 -m pytest tests/test_ming_browser.py -v
# 手动测试：启动浏览器，打开侧边栏，测试 AI 对话
```

全部通过后告诉我。

**时间目标：3.5 小时内完成**

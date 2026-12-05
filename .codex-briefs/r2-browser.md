# Round 2 增量：AI 扩展真进镜像（2026-11-21，Lead 派单）

## 我刚验收了你上一轮的产出（诚实结论）

**做好的**：`tests/test_ming_browser.py` 建起来了（6 个测试：native message 往返、非法帧拒绝、
D-Bus 会话端点与离线错误、vision 走 JPEG、install 布局与策略、扩展行为），我独立跑过是全绿的；
`modules/02_apps.sh` 里把内联 `configure_firefox_policies` 改成调 `apps/ming-browser/install.sh --image`，
策略落到 `/etc/firefox-esr/policies` + `/usr/lib/firefox-esr/distribution` 两处，适老化偏好
（`font.minimum-size.zh-CN` 18、`layout.css.devPixelsPerPx` 1.25、书签栏常显）都保留了，新增了百度/必应搜索与
`RequestedLocales`。uBlock 仍只在 image 模式 force_install，语义没丢。

**没做到的（关键缺口）**：

1. **AI 扩展根本没进镜像**。`install.sh` 只有在拿到 `apps/ming-browser/ming-ai.xpi` 时才装扩展并写
   `normal_installed` 策略；而 `ls apps/ming-browser/*.xpi` 是空的，也**没有打包脚本**。
   结果：用户装完系统，浏览器里永远不会有 AI 侧边栏——这套代码等于没交付。
2. 旧策略里有 3 项新策略里没有了：`DisableSetDesktopBackground:false`、`NoDefaultBookmarks:false`、
   `PromptForDownloadLocation:false`。它们都是默认值、语义上是 no-op，但**要么补回去要么在报告里说明为什么省略**，
   别默默丢。

## 本轮必须做的 3 件

### 1. 让扩展确定性地进镜像（最高优先级）

- 写 `apps/ming-browser/build-xpi.sh`：从 `extension/` 打 xpi，扩展 ID 必须是 `ming-browser@ming-os`
  （与 `install.sh` 的校验一致），产物落到 `apps/ming-browser/ming-ai.xpi`
- 接入镜像链：`modules/02_apps.sh`（你独占）或 `install.sh --image` 内部按需构建；
  要保证构建机上不需要手工步骤
- **签名问题必须给结论，不许含糊**：Debian 13 的 Firefox ESR 上，
  `ExtensionSettings` + `file://` install_url 装的未签名 xpi 到底能不能用？
  `xpinstall.signatures.required=false` 在 ESR 上是否可经策略/`user.js` 关闭？
  给出你查到的依据（链接）或实测结论；如果只能靠手工签名，就明确写「本机无法完成、需用户提供签名包」并说明影响
- 加一个校验门（写成补丁块交 Lead）：证明 xpi 与扩展 ID 进镜像

### 2. 前端归你（用户 2026-11-21 决定）

`extension/sidebar/` 的界面与交互（大字号、中文优先、四五十岁用户可用）由你自己改到位，
不再有「Claude 写前端」的分工。纪律不变：不许硬分叉 Firefox、不许收集浏览历史、不许自建代理。

### 3. 交付报告（照这个格式，缺一项不算交付）

- 改动文件完整路径清单
- 每条验收命令 + 关键输出（含 `pytest tests/test_ming_browser.py -v` 的现在状态）
- 明确列出「没验证」和为什么（Firefox ESR 启动、扩展真实加载、native messaging 端到端——这些必须真机，
  写清是哪台机器没条件）
- 需要用户拍板的决策（列出来，不要自己拍）

## 写入边界

- 你独占：`apps/ming-browser/**`、`modules/02_apps.sh`、`tests/test_ming_browser.py`、`tests/ming_browser_extension.cjs`
- **不许改**：`build_onion_os.sh`（Lead 合并你的补丁块）、`modules/03_desktop.sh`、`modules/08_settings_hub.sh`、
  `modules/09_ai_services.sh`、`apps/ming-agent/**`、`system/**`
- 改前 `git status --short`，改完 `git diff --stat` 报给我

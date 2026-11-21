# Ming 浏览器

Ming 浏览器使用 Debian 的 Firefox ESR、企业策略和 Manifest V2 扩展。企业策略配置简体中文、百度默认搜索及可切换的必应，并关闭 Pocket、推荐、遥测和研究。Firefox ESR 仍通过 Debian 软件包更新。

## 在 Debian 13 安装

在仓库根目录运行以下命令。安装脚本会写入系统 Firefox ESR 企业策略。如果机器已有企业策略，请先备份并在安装后合并。

```bash
sudo apt install firefox-esr firefox-esr-l10n-zh-cn python3-dbus python3-gi libglib2.0-bin xdg-utils desktop-file-utils
sudo ./apps/ming-browser/install.sh
xdg-settings set default-web-browser ming-browser.desktop
xdg-settings get default-web-browser
```

在 Firefox 打开 `about:policies`，检查策略生效情况。默认偏好通过策略配置。若要在个人测试配置中使用 `user.js`，在 `about:profiles` 找到配置根目录，完全退出 Firefox 后把所需偏好合并到其中的 `user.js`。Firefox 每次启动都会应用该文件。

### 安装扩展

- 开发调试时，在 `about:debugging#/runtime/this-firefox` 选择「临时载入附加组件」，打开 `apps/ming-browser/extension/manifest.json`。重启 Firefox 后需要重新载入。
- Ming OS 镜像默认用 Python 标准库自动打包，并将 `ming-browser@ming-os.xpi` 安装到 Debian Firefox ESR 的系统扩展目录 `/usr/share/mozilla/extensions/{ec8030f7-c20a-464f-9b0e-13a3a9e97384}/`。构建过程无需 AMO 账号、人工签名或下载 Ming AI 扩展。已安装的 Ming OS 可从仓库运行 `sudo ./apps/ming-browser/install.sh --image` 并重启 Firefox。
- `./apps/ming-browser/build-xpi.sh` 在浏览器目录生成 `ming-ai.xpi`，也接受自定义输出路径。生成的 XPI 可提交 Mozilla 签名。独立安装签名包用 `sudo ./apps/ming-browser/install.sh /path/to/signed-ming-ai.xpi`。镜像构建发现 `apps/ming-browser/ming-ai.signed.xpi` 时优先使用它。Firefox 通过策略安装并验证签名。

### 签名与 Debian 系统扩展

- `ExtensionSettings` 的 `file:///` 提供本地 XPI，Mozilla 安装代码仍将它作为普通配置文件扩展处理。保留签名校验时，该路径会拒绝未签名 XPI。依据见 [ExtensionSettings](https://firefox-admin-docs.mozilla.org/reference/policies/extensionsettings/)、[策略安装实现](https://raw.githubusercontent.com/mozilla/gecko-dev/master/browser/components/enterprisepolicies/Policies.sys.mjs)和[本地 XPI 安装实现](https://raw.githubusercontent.com/mozilla/gecko-dev/master/toolkit/mozapps/extensions/internal/XPIInstall.sys.mjs)。
- Firefox ESR 支持 `xpinstall.signatures.required=false`。从 ESR 102.10 起可用 `Preferences` 策略设置，也可在未锁定的单个 ESR 配置文件的 `user.js` 写入 `user_pref("xpinstall.signatures.required", false);`。这会放宽该配置文件的扩展签名检查。Ming OS 镜像保留签名校验。依据见 [Mozilla ESR 签名说明](https://support.mozilla.org/en-US/kb/add-on-signing-in-firefox)和 [Preferences 策略](https://firefox-admin-docs.mozilla.org/reference/policies/preferences/)。
- 发布默认使用 Debian 的系统作用域。这样 Ming AI 扩展的打包和安装可以离线完成，无需 Mozilla 账号或签名服务。Debian Firefox ESR 使用 `--with-unsigned-addon-scopes=app,system` 和 `--allow-addon-sideload` 支持这条路径。镜像保留 Firefox 的签名校验设置。见 [Debian ESR 构建配置](https://sources.debian.org/src/firefox-esr/153.7.0esr-1/debian/browser.mozconfig.in/)。
- Firefox ESR 的基本作用域位为 `PROFILE=1`、`USER=2`、`APPLICATION=4`、`SYSTEM=8`。`/usr/share/mozilla/extensions` 属于 `SYSTEM`，`enabledScopes=13` 包含该位。Firefox 对新发现的外部扩展按 `autoDisableScopes` 与安装作用域的交集判断是否默认禁用。`7 & 8` 为零，Ming AI 不会被此设置自动禁用。见 Mozilla ESR 140 的 [作用域定义](https://github.com/mozilla-firefox/firefox/blob/esr140/toolkit/mozapps/extensions/AddonManager.sys.mjs)、[目录映射](https://github.com/mozilla-firefox/firefox/blob/esr140/toolkit/mozapps/extensions/internal/XPIProvider.sys.mjs)、[Linux 系统目录](https://github.com/mozilla-firefox/firefox/blob/esr140/toolkit/xre/nsXREDirProvider.cpp)和[自动禁用判断](https://github.com/mozilla-firefox/firefox/blob/esr140/toolkit/mozapps/extensions/internal/XPIDatabase.sys.mjs)。
- 全新配置文件首次启动时，Firefox 用 `SCOPE_ALL` 扫描已注册的扩展位置，包含系统目录。同一浏览器构建再次启动时，`startupScanScopes=8` 让 Firefox 继续扫描系统目录。见 [Mozilla ESR 140 启动扫描实现](https://github.com/mozilla-firefox/firefox/blob/esr140/toolkit/mozapps/extensions/internal/XPIProvider.sys.mjs)。

### 配置系统 AI

安装脚本注册 `os.ming.AI1` 的用户会话 D-Bus 激活文件。以桌面用户身份检查服务状态。如果用户目录已安装旧版 `ming-ai`，请更新该副本并重启用户服务，或改用安装脚本部署的系统级激活文件。

```bash
gdbus call --session --dest os.ming.AI1 --object-path /os/ming/AI1 --method os.ming.AI1.GetStatus
```

服务从当前用户的 `~/.baiwork/config.json` 读取 SiliconCloud 配置。保留现有配置内容，只添加或更新 `siliconflow` 字段。文件应仅允许当前用户读写（`chmod 600 ~/.baiwork/config.json`）。截图请求默认使用 `Qwen/Qwen3-VL-8B-Instruct`，可通过服务环境的 `MING_AI_VISION_MODEL` 更改。

```json
{"siliconflow": {"api_key": "替换为自己的密钥"}}
```

## 使用侧边栏

1. 打开普通 HTTP 或 HTTPS 页面。在 Firefox 工具栏的扩展菜单中点击 Ming AI 图标，授权当前页并打开侧边栏。可把图标固定到工具栏。
2. 输入问题，或点「总结网页」或「解释重点」填入示例。点「发送问题」后才发送当前页标题、摘要和部分正文，不附带当前页 URL。同一文档的后续请求会带上最近两轮对话。
3. 需要视觉分析时，勾选「附加可见区域截图」。每次发送单独选择。截图可能包括私人信息，提问前请核对屏幕内容。
4. 需要填写表单时，勾选「允许 AI 建议填写空白文本框」，说明要填写的内容。核对建议里的字段和值，再选择「确认填写」。每次填写一个空白文本框，页面原有内容保留。表单由用户在网页上核对和提交。
5. 如只想问某段文字，先在网页上选中它，再点侧边栏的「用选中的内容提问」。预览只保留前 2000 个字符，超出会提示。预览不会调用 AI；补上问题并点「发送问题」后才发送选区和问题，不附页面 URL、标题、全文、截图或对话历史。选区不写入磁盘，也不会进入后续请求的对话历史。

侧边栏先显示「正在读取页面」和「正在思考」，收到首段后显示「流式输出中」，答案随之追加。填写表单时，结构化回答会等到收齐并解析后再显示。旧版服务不支持流式时，会显示「正在思考…（一次性返回）」。点「取消」会立即回到空闲、丢弃未完成的回答并断开宿主；已发出的 AI 请求无法撤回，因为 D-Bus 契约没有取消方法。侧边栏内可按 Esc；若 Firefox 未关闭面板，焦点会移到「关闭」按钮，按 Enter 即可关闭。

宿主先订阅 `StreamDelta`、`StreamDone` 和 `StreamError`，再调用 `Stream`，按返回的 ID 筛选信号（包括方法返回前收到的信号）。整轮最多等 120 秒。仅在服务返回 `UnknownMethod` 时，宿主才发出 `{"type":"fallback"}`、改调 `Chat`，并通过 `done.answer` 一次性返回正文。Firefox 的 `connectNative` 使用原生字节序的四字节长度前缀，每帧一个 JSON 事件并立即刷新；诊断模式 `ming-browser-host --ndjson` 保持同样的输入帧格式，但 stdout 每行输出一个 JSON 事件。诊断客户端须保持 stdin 打开直到终止事件，提前关闭 stdin 视作取消。

增量携带从 1 开始的 `seq`，完成事件携带 `delta_count` 和 `char_count`（按 Unicode 码点）。扩展丢弃重复序号，最多缓存 8 个后续片段，仅按序展示连续内容。连续缺号超过 3 个、等候缺号满 5 秒、缓存溢出或完成统计不一致，均保留连续前缀并标为「部分结果」，不把它带进后续请求。系统错误只按 `code` 显示本地提示，不展示服务原始诊断。宿主也兼容没有 `seq` 的旧流式服务，按到达顺序补序号；旧协议无法检测信号缺失或乱序。

发送内容由系统 AI 服务转交 SiliconCloud。扩展的对话仅保留在当前侧边栏内存中，切换页面或关闭侧边栏会清除。私密窗口和 Firefox 受保护的页面不可读取。离线时侧边栏会提示，普通网页浏览仍可使用 Firefox 的离线能力。

## 验收

```bash
python3 -m pytest tests/test_ming_browser.py -v
```

自动测试覆盖扩展逻辑、Native Messaging、D-Bus 调用和安装。扩展行为测试使用 Node.js。

安装阶段运行 `verify-image.py`。Lead 可在仓库根目录用 `git apply apps/ming-browser/lead-image-gate.patch` 把同一校验接到打包前的最终根文件系统检查。该门校验部署路径、策略、归档完整性和扩展 ID。

在 Debian 13 的桌面会话使用全新 Firefox 配置文件启动 Ming 浏览器。在 `about:support` 的扩展列表确认 `ming-browser@ming-os` 已启用。在 `about:config` 确认签名校验仍启用。打开网页并提问，再测试带截图的问题。最后确认表单填写与离线提示。真实 Native Messaging 和 D-Bus 会话需要在这一步连通。

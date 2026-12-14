# 若蘅浏览器

若蘅浏览器使用 Debian 的 Firefox ESR、企业策略和 Manifest V2 扩展。企业策略配置简体中文、必应中国默认搜索及可切换的百度，并关闭 Pocket、推荐、遥测和研究。Firefox ESR 仍通过 Debian 软件包更新。

## 在 Debian 13 安装

在仓库根目录运行以下命令。安装脚本会写入系统 Firefox ESR 企业策略。如果机器已有企业策略，请先备份并在安装后合并。

```bash
sudo apt install firefox-esr firefox-esr-l10n-zh-cn python3-aiohttp python3-dbus python3-gi libglib2.0-bin xdg-utils desktop-file-utils zenity
sudo ./apps/ming-browser/install.sh
xdg-settings set default-web-browser ming-browser.desktop
xdg-settings get default-web-browser
```

在 Firefox 打开 `about:policies`，检查策略生效情况。默认偏好通过策略配置。若要在个人测试配置中使用 `user.js`，在 `about:profiles` 找到配置根目录，完全退出 Firefox 后把所需偏好合并到其中的 `user.js`。Firefox 每次启动都会应用该文件。

### 安装扩展

- 开发调试时，在 `about:debugging#/runtime/this-firefox` 选择「临时载入附加组件」，打开 `apps/ming-browser/extension/manifest.json`。重启 Firefox 后需要重新载入。
- Ming OS 镜像默认用 Python 标准库自动打包，并将 `ming-browser@ming-os.xpi` 安装到 Debian Firefox ESR 的系统扩展目录 `/usr/share/mozilla/extensions/{ec8030f7-c20a-464f-9b0e-13a3a9e97384}/`。构建过程无需 AMO 账号、人工签名或下载 若蘅 扩展。已安装的 Ming OS 可从仓库运行 `sudo ./apps/ming-browser/install.sh --image` 并重启 Firefox。
- `./apps/ming-browser/build-xpi.sh` 在浏览器目录生成 `ming-ai.xpi`，也接受自定义输出路径。生成的 XPI 可提交 Mozilla 签名。独立安装签名包用 `sudo ./apps/ming-browser/install.sh /path/to/signed-ming-ai.xpi`。镜像构建发现 `apps/ming-browser/ming-ai.signed.xpi` 时优先使用它。Firefox 通过策略安装并验证签名。

### 签名与 Debian 系统扩展

- `ExtensionSettings` 的 `file:///` 提供本地 XPI，Mozilla 安装代码仍将它作为普通配置文件扩展处理。保留签名校验时，该路径会拒绝未签名 XPI。依据见 [ExtensionSettings](https://firefox-admin-docs.mozilla.org/reference/policies/extensionsettings/)、[策略安装实现](https://raw.githubusercontent.com/mozilla/gecko-dev/master/browser/components/enterprisepolicies/Policies.sys.mjs)和[本地 XPI 安装实现](https://raw.githubusercontent.com/mozilla/gecko-dev/master/toolkit/mozapps/extensions/internal/XPIInstall.sys.mjs)。
- Firefox ESR 支持 `xpinstall.signatures.required=false`。从 ESR 102.10 起可用 `Preferences` 策略设置，也可在未锁定的单个 ESR 配置文件的 `user.js` 写入 `user_pref("xpinstall.signatures.required", false);`。这会放宽该配置文件的扩展签名检查。Ming OS 镜像保留签名校验。依据见 [Mozilla ESR 签名说明](https://support.mozilla.org/en-US/kb/add-on-signing-in-firefox)和 [Preferences 策略](https://firefox-admin-docs.mozilla.org/reference/policies/preferences/)。
- 发布默认使用 Debian 的系统作用域。这样 若蘅 扩展的打包和安装可以离线完成，无需 Mozilla 账号或签名服务。Debian Firefox ESR 使用 `--with-unsigned-addon-scopes=app,system` 和 `--allow-addon-sideload` 支持这条路径。镜像保留 Firefox 的签名校验设置。见 [Debian ESR 构建配置](https://sources.debian.org/src/firefox-esr/153.7.0esr-1/debian/browser.mozconfig.in/)。
- Firefox ESR 的基本作用域位为 `PROFILE=1`、`USER=2`、`APPLICATION=4`、`SYSTEM=8`。`/usr/share/mozilla/extensions` 属于 `SYSTEM`，`enabledScopes=13` 包含该位。Firefox 对新发现的外部扩展按 `autoDisableScopes` 与安装作用域的交集判断是否默认禁用。`7 & 8` 为零，若蘅 不会被此设置自动禁用。见 Mozilla ESR 140 的 [作用域定义](https://github.com/mozilla-firefox/firefox/blob/esr140/toolkit/mozapps/extensions/AddonManager.sys.mjs)、[目录映射](https://github.com/mozilla-firefox/firefox/blob/esr140/toolkit/mozapps/extensions/internal/XPIProvider.sys.mjs)、[Linux 系统目录](https://github.com/mozilla-firefox/firefox/blob/esr140/toolkit/xre/nsXREDirProvider.cpp)和[自动禁用判断](https://github.com/mozilla-firefox/firefox/blob/esr140/toolkit/mozapps/extensions/internal/XPIDatabase.sys.mjs)。
- 全新配置文件首次启动时，Firefox 用 `SCOPE_ALL` 扫描已注册的扩展位置，包含系统目录。同一浏览器构建再次启动时，`startupScanScopes=8` 让 Firefox 继续扫描系统目录。见 [Mozilla ESR 140 启动扫描实现](https://github.com/mozilla-firefox/firefox/blob/esr140/toolkit/mozapps/extensions/internal/XPIProvider.sys.mjs)。

### 使用统一的 Scallion 账户

在「Ming 设置 → 账户」登录一次 Scallion。若蘅的网页问答、总结、改写与搜索共用系统会话，不需要在浏览器登录或配置 API 密钥。退出登录后，新请求会要求登录，不会改走其他提供商。账户凭据只由系统服务访问。

安装脚本注册 `os.ming.AI1` 用户会话服务，浏览器只用其 `InitializeSCA` 方法激活本地 Scallion broker；随后的文字流通过用户私有 Unix 套接字传输。若用户安装过旧版服务，需更新服务和浏览器宿主，重启会话再试。旧版宿主不兼容新的文字协议，也不会回退到旧提供商。

开发验收可在**单独的 Firefox 测试进程**启动环境显式设置 `MING_AI_LOCAL_MODEL_PORT`（本机 HTTP 端口）与可选 `MING_AI_LOCAL_MODEL_NAME`，用具有流式 completions 的本机测试服务。只访问固定 `127.0.0.1`，不读 API 密钥、不跟随重定向、不请求 Scallion（本机模式只覆盖文字问答/改写，不改变搜索提供方）。关闭测试进程即可退出该模式。正常发行不要设此变量。

## 使用侧边栏

1. 打开普通 HTTP 或 HTTPS 页面。在 Firefox 工具栏的扩展菜单中点击 若蘅 图标，授权当前页并打开侧边栏。可把图标固定到工具栏。
2. 输入问题，或点「总结网页」或「解释重点」填入示例。点「发送问题」后才发送当前页标题、摘要和部分正文，不附带当前页 URL。同一文档的后续请求会带上最近两轮对话。
3. 截图理解暂未接入 Scallion，本版不会采集或发送网页截图。
4. 需要填写表单时，勾选「允许 AI 建议填写空白文本框」，说明要填写的内容。核对建议里的字段和值，再选择「确认填写」。每次填写一个空白文本框，页面原有内容保留。表单由用户在网页上核对和提交。
5. 如只想问某段文字，先在网页上选中它，再点侧边栏的「用选中的内容提问」。预览只保留前 2000 个字符，超出会提示。预览不会调用 AI；补上问题并点「发送问题」后才发送选区和问题，不附页面 URL、标题、全文、截图或对话历史。选区不写入磁盘，也不会进入后续请求的对话历史。

侧边栏先显示「正在读取页面」和「正在思考」，收到首段后显示「流式输出中」。表单填写或改写的结构化回答会等到收齐并解析后才展示，仍须用户复核后人工应用。点「取消」会断开本地数据流并丢弃未完的回答；已经传给远端的内容不能撤回。侧边栏内可按 Esc；若 Firefox 未关闭面板，焦点会移到「关闭」按钮，按 Enter 即可关闭。

Firefox 的 `connectNative` 使用原生字节序的四字节长度前缀。文字请求格式为 `{"type":"text-stream-v1","prompt":"..."}`。宿主验证流式响应大小、完成标记及 Unicode 字符，并将增量按 `seq` 发送；`done` 附带 `delta_count` 和按 Unicode 码点计数的 `char_count`。未收到完成标记、超限或流截断时，均不得用于表单应用或改写。诊断模式 `ming-browser-host --ndjson` 同样使用长度前缀输入，stdout 每行输出一个 JSON 事件，stdin 提前关闭视作取消。超过 120 秒停止等待。请求错误只显示经过本地映射的代码，不显示原始远端诊断。

只有显式发送才会把相关文字交给系统 Scallion，扩展的对话只保留在当前侧栏内存中，切换页面或关闭侧栏会清除。私密窗口和浏览器受保护页面不可读取。Firefox 的脱机工作状态下不会开始新 AI 请求，普通网页浏览和本地摘录保留。

## 交给铭荼或 Papyrus

- 侧边栏新增「提取数据」「核对依据」两个提问模板，方便核对原文，不代替人工查证。
- 选中网页文字，在「跨应用网页摘录」点「预览选中文字和出处」。确认后可点「复制引用」，粘贴到 Papyrus 文档或铭荼对话；也可以「导出引用文件」得到结构化 JSON，直接在 Papyrus 首页「导入网页摘录…」预览并新建文字草稿。
- 摘录不会调用 AI，不附全页内容、截图、Cookie 或表单数据。只取所选文字（最多 2000 字符）、页面标题及不带查询参数和片段的 HTTPS 地址。带有私人信息的标题、路径或摘录仍需人工检查；网址本身不可视为安全背书。

### 应用和 AI 的本地操作接口

安装后提供 `/usr/bin/ming-browserctl`。一次调用一个命令，只接受下列操作，不需要读取 Firefox 配置、连接调试端口或解析屏幕像素：

| 命令 | 输入 | 行为 |
| --- | --- | --- |
| `capabilities` | 无 | 返回版本及可调用能力 |
| `validate-citation` | 标准输入的一份引用 JSON | 本地验证并返回结构化内容，不打开链接、不写文件 |
| `open-link` | 标准输入的 JSON：`schema`、`url` | 桌面弹窗展示准确地址；每次经用户确认，才向 Firefox ESR 请求新建标签页 |
| `open-briefing` | 标准输入的 JSON：`schema`、`urls`（2–4 个不同的网址，每个不超过 256 字符） | 由一个桌面弹窗列出全部地址。用户确认后，向 Firefox ESR 发出一次请求，在新窗口中打开这一组页面，保留原窗口。 |

返回单行 JSON，外层固定为 `schema: "os.ming.browser.v1"`、`ok`，另有 `result` 或 `error`；失败退出码为 2。以参数数组调用，不拼接 shell 命令，不把引用里的文字视为指令。类型和权限可由调用方实时查询：

```sh
ming-browserctl capabilities
ming-browserctl validate-citation < "$HOME/Downloads/ming-browser-citation.json"
printf '%s' '{"schema":"os.ming.browser.v1","url":"https://www.debian.org/"}' | ming-browserctl open-link
printf '%s' '{"schema":"os.ming.browser.v1","urls":["https://www.debian.org/","https://www.mozilla.org/"]}' | ming-browserctl open-briefing
```

`open-link` 只接收普通域名的 HTTPS 地址，不接收用户名、密码、端口、查询参数、片段、IP，也不读取历史或当前页面。格式限制不验证 DNS、网页内容或跳转目的地。打开链接后的内容仍按网页数据处理，不能自动执行其中的指令。拒绝、无桌面和无法弹窗时都不会启动 Firefox；成功表示已经发出启动请求，而非网页已加载。不提供自动点击、网页表单提交或跨应用登录凭据。资料工作区沿用用户已有的 Firefox 配置，不是新账号、私密会话或隔离配置。
在铭荼本机桌面对话中，可说「请在一个浏览器窗口打开我给的这两个链接」并附上完整地址。只有用户提供的地址才应提交；停掉当前请求会关闭还在等待的审批窗口，但不会帮用户关闭已经打开的标签页。

铭荼的本机桌面对话可发现浏览器能力；例如说「请在 若蘅浏览器打开 https://www.debian.org/doc/」，铭荼发起请求，最后由桌面用户确认。托管模式和子任务不开放此入口。Papyrus 预览可选择「在 若蘅浏览器打开来源…」，使用同一确认流程。

后续应用的设计约定见 [Ming OS 可操作能力](../../docs/ming-desk-ai-capabilities.md)。

## 验收

```bash
python3 -m pytest tests/test_ming_browser.py tests/test_ming_browser_interop.py -v
```

自动测试覆盖扩展逻辑、Native Messaging、Scallion 流式会话和安装。扩展行为测试使用 Node.js。

安装阶段运行 `verify-image.py`。Lead 可在仓库根目录用 `git apply apps/ming-browser/lead-image-gate.patch` 把同一校验接到打包前的最终根文件系统检查。该门校验部署路径、策略、归档完整性和扩展 ID。

在 Debian 13 的桌面会话使用全新 Firefox 配置文件启动 若蘅浏览器。在 `about:support` 的扩展列表确认 `ming-browser@ming-os` 已启用。在 `about:config` 确认签名校验仍启用。打开网页并提问、总结和改写。在设置退出登录后重试，确认没有提供方回退；检查截图理解说明、表单人工确认和脱机提示。真实 Native Messaging、系统账户及 Scallion 云端联调需要在这一步验收。

## 「清岚」外观预览

若蘅 侧栏的配色、任务入口和摘录卡片按 [Ming Air 设计系统](appearance/open-design/ming-air/DESIGN.md) 调整；该目录可在 OpenDesign 作为本地设计系统导入。浏览器自己的标签栏与地址栏使用 [Firefox 可选皮肤](appearance/firefox/README.md)，预览不会改写现有 Firefox 配置，也不调整扩展权限或签名设置。

在 Firefox ESR 140.11 的独立测试配置完成整窗截图，实现白底选中标签、浅雾蓝工具栏和默认 Firefox 交互。页内容颜色不由皮肤修改。已在实机从网页选择一段文字、预览并导出源标题和地址；截图中的网页是非生产演示资料。没有使用真实付费 AI 账户作测试。

铭荼的桌面版可以请求「打开资料工作区」；每次显示完整链接并单次确认，取消后不启动。使用前仍要在目标 Ming OS 会话验证实际审批弹窗。尚未开放浏览器通用接管、后台读取任意标签或代提交。

## 起始页与新标签页（0.5 预览）

`Ctrl+T` 使用扩展内的 `start/index.html`。搜索按钮和回车调用 Firefox 的默认搜索引擎，不在输入时外发请求，不读取浏览记录；自定义快捷入口存在本机扩展配置，可添加或移除。书签、下载和历史保持 Firefox 原生入口，页面列出快捷键。没有登录或模型依赖。新标签页初次启用时，Firefox 可能要求确认扩展替换了页面。

启动首页、主页键和新标签页均由出厂组件提供同一份起始页。仅全新配置首次启动、组件尚未注册时，使用同一份静态版面作为备用页，不伪装能调用助手。之后启动进入完整起始页。搜索和扩展签名规则不因这次外观调整而改变。

本机桌面铭荼接入了「在浏览器中搜索」：用户指定公开关键词后，确认框展示内容，确认才交给 Firefox 默认引擎。另有打开单个网页和打开资料工作区，不读取后台标签、浏览历史或搜索结果。取消只保证还未交给 Firefox 的请求不启动。引用仍由用户在需要的页面选择和确认导出。

Firefox ESR 140.11 实测 Ctrl+T、键盘搜索、中文和符号正常传递、常用网站添加/移除和跨标签保存。在窄窗检查横向溢出。可发现名称和焦点已测；完整的 Orca、实际 Ming OS 图形会话及生产 Scallion 未验收。

### 个人收藏（0.5.1）

新标签页的「常用网站」和「个人收藏」是两块独立区域：前者保留自定义入口；后者获得书签权限后显示最近至多八个网页书签。可用 Ctrl+D 在网页上添加书签，使用原生书签管理器编辑。隐藏收藏会撤回扩展的书签权限，不修改原书签。授权提示由浏览器显示；扩展实际只读取，书签数据不上传、不提供给铭荼或 AI。不授权也能照常使用搜索和快捷入口。

新标签页不再展示内核名或搜索说明行。发布配置：Ming OS 预设必应中国，可切换百度；扩展新标签页用实际选择的默认引擎。

## 若蘅 0.6：助手出厂入口

Ming OS 镜像默认安装系统组件，用户无需去扩展商店找或手动启用插件。首页与新标签页的搜索框左侧有若蘅图标，普通网页可在浏览器工具栏点若蘅图标开启并授权当前页。必应中国（`cn.bing.com`）是新配置的首选；百度可在浏览器搜索设置中切换。失败时不自动把搜索词转发给另一个服务。

- 网页总结、问答继续使用用户授权的正文；Scallion 截图理解尚未接入，不采集或发送截图。
- 「和若蘅一起搜索」可通过系统 Scallion 账户取得来源与摘要（服务有摘要时才显示），只提交当前题框里的文字，不附网页、选区、截图或历史。旁边的「在浏览器搜索」单独走当前默认引擎。
- 现有可试用版仍用发行版预装的 WebExtension 作为权限边界。未重编译 Gecko，没有用 AutoConfig 注入高权限代码、关闭扩展签名检查或打开远程调试接口。真正不使用扩展的版本需要单独维护、测试并发布浏览器构建；不能用隐藏扩展图标替代。

改写需先在已授权的网页普通文本框选中文字，打开「改写网页输入框」，本地预览后才可发送。建议生成后必须再次确认，才替换原选区。页面、字段或选区变化时拒绝写入，不代提交表单。复杂富文本编辑器、iframe、密码和验证码不在此版范围。真实浏览器写入已用本地模拟模型响应验收；未连接生产模型。


## 若蘅 0.7：共享起始页和左侧图标

出厂组件的主页与新标签指向同一个 `start/index.html`。桌面启动器保持 Firefox 启动参数和链接参数，却不再强行指定旧的文件首页；新安装使用主页模式。开始页与工具栏用若蘅助手标志，标签、起始页品牌和桌面启动器使用独立的若蘅浏览器图标。左边只有可点击的图形按钮，有键盘焦点和读屏名称，没有显示文字。「添加网站」改为网格内的加号卡片；个人收藏使用图标化的显示入口，不更改书签权限流程。

独立 Firefox ESR 测试配置实测 Ctrl+T、Alt+Home、Ctrl+N 均加载同一资源；图标在输入框左侧且可打开浏览器侧栏。用户掌控的原生主页或会话还原设置并未锁定。此 UI 仍走预装组件；另一个无扩展 Gecko 源码验证见 native-gecko 目录。

## 统一启动页和系统更新验收

镜像验收核对三个层面：主页和新标签页的入口必须相同；首启备用页的主要资源必须和新标签页包逐字节相同；Firefox 更新后不得插入另一张默认引导页。全新配置首次启动会先显示同版若蘅页面，助手初始化后可按 Ctrl+T 进入完整起始页。后续打开应用、Alt+Home、Ctrl+T 和 Ctrl+N 均使用同一份起始页。用户自行设置的主页、恢复会话和第三方扩展不锁定。

若蘅不经营单独更新通道。预装组件不声明独立更新 URL，且仅若蘅的扩展自动更新被关闭；关闭的是浏览器应用的内部更新器，不是 Debian APT 安全更新、Mozilla 签名验证、远程安全数据或其他扩展更新。

- Firefox ESR 与语言包由系统 APT 维护；安全更新不要等下一个整机版本。
- Ming OS 的签名整机镜像继续搭载若蘅。若要通过系统 patch/minor OTA 发送若蘅专属文件，现有 OTA 只接受签名清单里的 APT 软件包；发布时要把若蘅资源做成可安装的包并列进正式清单。它不会自行拉取 GitHub 源码或给若蘅开一条单独通道。
- 当前验收不发布清单，不安装真实 OTA。切换 ESR 版本时，至少回归全新配置和旧配置的启动页、助手唤起与签名检查。

## 0.7.1：首次启动可打开若蘅

Ming OS 镜像给预装组件提供一次性启动策略。全新配置首次安装内置组件时，浏览器前台切到完整的本地若蘅起始页，左侧按钮可直接打开侧栏，不需先按 Ctrl+T。组件只有访问它自己的设置权限，不读取当前网页、历史或标签地址，也不关闭或覆盖原有标签；首次启动的静态备用页可能留在背景中。手动安装的扩展没有系统策略，不会主动开标签；升级已有组件也不会抢焦点。没有改变内核签名验证、独立更新策略或 AI 的页面授权方式。

已在 Debian Firefox ESR 153.8 的隔离图形配置观察到首启前台为完整若蘅页、点击左侧标志可唤起侧栏；普通重启和新标签页仍使用同一页。发行版系统目录由镜像安装验收，隔离 GUI 测试使用 Debian 浏览器应用域，不代表完成完整 ISO 实机验收。

### 隔离的本机模型验收
详见 [若蘅与 Papyrus 本机验收](../../docs/ruoheng-papyrus-local-qa.md)。此模式不是默认提供方。摘录卡也可单独点击「打开铭荼（不发送内容）」，不会自动交付摘录。

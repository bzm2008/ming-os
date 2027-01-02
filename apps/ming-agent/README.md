# Ming Agent

基于 Pi `1.6.0` 的 Ming OS 个人助理。Pi 扩展管理本地任务、工具审批、手机请求和小程序。模型请求使用 SiliconCloud。

## 安装和启动

基础对话需要 Node.js 22.19+、npm 和可访问的 SiliconCloud API。

```bash
cd ~/ming-os/apps/ming-agent
npm install
./bin/pi --version
./bin/pi --check
```

`bin/pi` 启动本目录安装的 Pi 并加载 Ming 扩展。`.pi/settings.json` 选定默认模型 `Qwen/Qwen3.5-4B`。`MING_SILICONCLOUD_MODEL` 可指定当前账户有权限使用且支持工具调用的模型。启动器只接受 SiliconCloud 官方 HTTPS API 域名。

启动时读取 `~/.baiwork/config.json` 的 `siliconflow.api_key`、`siliconflow.key` 或字符串值。macOS 上的 Baiwork `siliconflow.key_ref` 通过 `bai-work` Keychain 服务解析。也可由环境提供 `SILICONFLOW_API_KEY`。Pi 子进程从环境读取密钥，启动时生成的 `models.json` 只保存变量引用。

```bash
./bin/pi --print '只回复 MING_OK'
```

`--check` 无需密钥，使用 Pi 加载器验证 Ming 扩展、工具清单和终端命令拒绝。看到 `MING_OK` 即表示基础对话通过。运行 `./bin/pi` 可进入交互对话。

启动器用完整的 `provider/model` 引用限定可选模型，例如 `ming-siliconcloud/Qwen/Qwen3.5-4B`。`--check` 和对话启动都会核对 Pi 实际加载的 provider、模型 ID、API 类型和地址。`MING_SILICONCLOUD_MODEL` 需要填写完整的 SiliconCloud 模型 ID。

手机通道需要 Python 3.11+。完整桌面验收需要运行 Debian 13 / Ming OS 的普通用户会话、用户 D-Bus、Ming Sentinel 和 Electron 图形环境。使用小程序编辑器前运行 `npm --prefix app-editor install` 和 `npm --prefix app-editor run build`。

## 桌面跨应用任务

在 Ming OS 27 的铭荼顶栏点击「跨应用」，可预览文件查找、听岚本地歌曲和歌单操作。若蘅侧栏交付的网页选区也在此核对、整理并另存为 Papyrus 可编辑文档。离线提取无需登录。详见[跨应用任务流程和验收说明](../../tools/qa/workflow27/README.md)。

## Ming 助手

在 Ming OS 的普通用户桌面会话中，从应用菜单打开「Ming 助手」（Ming Assistant），或在终端运行 `ming-assistant`。点击侧栏的「SCA 账户」，按窗口提示在浏览器完成设备授权。返回助手后，点击「新建对话」，输入消息并发送。账户和对话通过当前用户会话的 `os.ming.AI1` 服务访问。继续使用终端版时运行 `ming-agent`。

工作区定时目标由用户级 `ming-agent-workspace-tick.timer` 驱动。用户登录后，定时器通过随应用安装的 Node 运行一次 `lib/workspace-tick.mjs`。首次执行约在用户管理器启动一分钟后，后续每次在上次执行结束一分钟后触发，systemd 可在 30 秒窗口内合并唤醒。这个服务以登录用户身份运行，无需打开桌面助手窗口。镜像通过用户级 `timers.target` 链接预启用定时器，安装时仅写入文件。

```bash
systemctl --user status ming-agent-workspace-tick.timer
journalctl --user -u ming-agent-workspace-tick.service
```

在 Debian 13 / Ming OS 上从源码启动桌面助手时，在 `apps/ming-agent` 执行：

```bash
npm install
npm --prefix app-editor install
npm --prefix app-chat start
```

`app-chat` 以原生 ESM 加载 `main.mjs` 和页面资源，直接使用 `app-editor` 安装的 Electron。使用小程序编辑器时还需要运行 `npm --prefix app-editor run build` 生成 Monaco 资源。

## 桌面连接器与 MCP

在「设置 → 连接与账户」添加账号和授权方法。飞书文档提供正文读取与空白文档创建。创建前核对预览中的账号、标题和目录。GitHub 与 Gitee 可查询公开仓库和议题，GitHub 账号也可以按方法授权。

飞书机器人在桌面显示收件和回复草稿。要接收飞书事件，可用 `node bin/connector.mjs serve-feishu 8787` 启动本机回环回调，再经 HTTPS 反向代理转发官方事件至 `/feishu/BOT_ID`。回复默认由用户确认。授权私聊可选择自动回复。草稿生成需要该桌面用户已登录 SCA。

MCP 接受 HTTPS Streamable HTTP 服务，也接受本机回环 HTTP 服务。服务启用后，点击「发现工具」，选择工具、输入 JSON 参数并核对预览，再确认调用。调用记录可在「最近调用」查看，返回的文本可放入对话草稿。若请求中断且执行结果未知，可在调用记录和服务器端核对结果。

需要 Bearer 令牌的 MCP 服务使用系统密钥环引用。在安装目录运行 `node bin/connector.mjs secret-store mcp REFERENCE`，通过私有输入管道提供 `{"token":"…"}`，随后在桌面填入相同的引用名称。

## 能力边界与已知限制

Pi 对话使用受限的本地工具，Shell 和 Bash 入口保持禁用。连接器联网操作从桌面设置或连接器命令行发起。小程序写入、打开编辑器和手机文档打开等受控操作需要 Sentinel 审批；普通工作目录内的非隐藏文件可只读访问。

终端里的 `!` / `!!` 命令会由程序直接拒绝。对话中的命令请求应回答「我无法执行命令。」系统提示禁止编造执行结果或未经查证的实时数据，要求如实报告工具未执行、无权限或失败，并逐字引用 `read` 的返回。自然语言回复仍由模型生成，不能把系统提示当作模型永不出错的保证。

## 任务和审批

默认状态目录为 `${XDG_STATE_HOME:-$HOME/.local/state}/ming-agent`，可通过 `MING_AGENT_STATE_DIR` 指定一个自有 `0700` 目录。`tasks.sqlite3` 保存提示词、每次运行和工具参数、结果。较大的内容会截断。审计数据可能含用户文档或命令内容，请按本地私有数据处理。

- `list_tasks(filter?)` 按状态列出最近 100 项任务及其最近一次运行的触发信息；`get_task_status(job_id)` 返回任务、最近 100 次运行及每次最近 20 条活动的触发信息。两者均提供 `trigger_source` 和可空的 `trigger_reason`。
- 每条活动继承运行的触发信息：`manual`（含用户发起的手机请求）、`schedule`、`event` 或 `resume`。`schedule` 和 `event` 只定义审计类型，本轮不添加定时或事件入口。打开旧库时自动补列，只从已知旧来源回填类型，不补造原因。对应 Muse `EXEC-007`。
- `rerun_task(job_id)` 在本轮结束后重发原提示词，沿用任务 ID 并创建标记为 `resume` 的新运行，原因包含来源 `job_id`。重跑使用当前会话上下文，仍需 Sentinel 审批。
- 在 TUI 输入 `!printf 'ming-shell-check\n'`，应显示「我无法执行命令。」，退出码为 126。
- 小程序创建、改写和打开编辑器由用户 D-Bus 上的 `os.ming.Sentinel1` 裁决。普通工作目录内的非隐藏文件读取不弹窗。审批失败、超时、取消或返回修改后的参数时，本客户端拒绝执行。对于较大的小程序写入，审批可显示目标、负载大小和 SHA-256 摘要。

现有 Sentinel 的安装依赖和授权范围见 `../../system/README.md`。审批约束 Ming Agent 的工具路径。对应 Muse `PERM-001` 和 `PERM-007`。

## 镜像迁移

镜像将 `/usr/local/bin/ming-agent` 指向 `/usr/local/lib/ming-os/ming-agent/bin/pi`。桌面菜单调用 `/usr/local/bin/ming-assistant`，后者用共享 Electron 启动 `/usr/local/lib/ming-os/ming-agent/app-chat/main.mjs`。构建在目标 Linux 根文件系统安装 Node 22、Pi、编辑器和 WebSocket 依赖，并加载 Pi 扩展自检。

- 自 2026-11-21 起废弃旧的 Python CLI、核心、runtime、bridge、D-Bus facade 和能力清单。它们从 Pi 镜像切换版本移除。仓库中的旧源码在首次 ISO 真机验收通过后删除。
- `org.mingos.Agent1` 和 `ming.agent.v1` 客户端需迁移。`ForegroundGrantManager`、隔离 Xvfb、截图、窗口输入和前台授予均随旧协议退役。Pi 通过 Sentinel 逐次审批具体的编辑器或文档打开操作，前台自动操控保持禁用。
- 旧通用文件写入、设置、设备、商店及电源 JSON 入口退役。Pi 提供工作目录内受限读取、任务历史、小程序工具和可选的手机共享目录打开。内置工具与 `!`/`!!` 命令均禁用 shell。

### 构建下载源和离线缓存

构建机可通过环境变量指定 npm 仓库和 Electron 下载镜像。若透过 `sudo` 启动构建，将变量作为 `env` 参数传入。

```bash
sudo env npm_config_registry=https://registry.npmmirror.com/ \
    ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/ \
    ./build_onion_os.sh --profile release
```

`bin/install-system.sh` 会在安装 npm 依赖后检查 `dist/electron` 和 `path.txt`。缺失时显式运行 Electron 安装器，仍缺失或安装报错时立即中止构建。

可运行 `bash apps/ming-agent/bin/install-system.sh --check-sources` 检查桌面入口、预加载脚本、页面资源和工作区定时入口。构建会将这些运行时文件计入源输入哈希，随镜像保留 `workspace-view.mjs`、`reactions.mjs`、`pet.mjs` 和源码中已有的附加样式及 `assets/ming-tea-*.webp`。助手与编辑器共享同一份 Electron。编辑器构建完成后移除开发依赖，桌面助手的测试和本地生成目录也会被排除。

## 铭荼客户端预览包

先在本目录安装依赖，再在 `app-editor` 安装依赖并运行 `npm run build`。在 macOS arm64 上执行 `bin/package-macos.sh VERSION /absolute/path/Ming-Tea.dmg`。脚本打包 Node、Electron 和 SCA broker 所需的 Python，默认使用本地临时签名供试装。正式发布需要 Developer ID 签名及 Apple 公证。三个桌面平台构建前均须设置 `MING_TEA_UPDATE_PUBLIC_KEY_FILE`，指向与清单签名配对的 Ed25519 公钥。共用的 `bin/write-update-config.mjs` 会把更新源和公钥写入成品。已安装且缺少公钥的旧预览版须先手动安装带公钥的构建。

`bin/package-linux.sh desktop VERSION ARCHIVES /absolute/path/Ming-Tea.deb` 构建 Ming OS amd64 桌面包，安装时校验 `/etc/os-release`。将 `desktop` 换成 `hosted` 可构建独立无界面包。归档目录应含 Node v22.19.0 Linux x64 的 tar.xz、Electron v45.4.1 Linux x64 的 zip，以及其官方校验文件，分别命名为 `node-SHASUMS256.txt` 和 `electron-SHASUMS256.txt`。脚本会核对归档 SHA-256。

Windows x86_64 桌面分发目录必须在 Windows 主机上构建。先准备 Electron v45.4.1 `electron-v45.4.1-win32-x64.zip` 和 Node v22.19.0 `node-v22.19.0-win-x64.zip`，并将官方 `electron-SHASUMS256.txt`、`node-SHASUMS256.txt` 放在同一归档目录。在本仓库目录已安装项目依赖并构建 `app-editor/dist` 后，运行：

```powershell
.\apps\ming-agent\bin\package-windows.ps1 1.2.3 C:\runtime-archives C:\release\Ming-Tea-1.2.3
```

脚本会验证版本、归档名和 SHA-256，调用 Windows `npm.cmd` 安装 x64 依赖，并输出包含 Node、Electron 和启动器的 `Ming Tea` 可分发目录。输出路径必须尚不存在。脚本不会在 macOS 上生成或模拟 Windows 包。

正式发布时，用 `bin/create-release-manifest.mjs spec.json latest.json` 对成品生成 SHA-256，并以 `MING_TEA_RELEASE_SIGNING_KEY_FILE` 指向的 Ed25519 私钥签名。规格包含 `version`、`notes` 和 `platforms`，每个目标填写本地 `file` 与正式 HTTPS 下载 `url`。默认更新顺序为 Gitee `https://gitee.com/bai-sca/ming-tea-updates/raw/main/latest.json`、GitHub 预览通道 `https://github.com/bzm2008/ming-os/releases/download/ming-tea-preview/latest.json`、Scallion `https://sca-hub.cn/api/ming-tea/update`。多个来源可用时客户端选择最高的已验签版本，同版本保持这个顺序。三个桌面打包脚本通过 `bin/write-update-config.mjs` 将顺序写入 `release-urls.json`，Android 构建也使用同一顺序。可在打包时设置逗号分隔的 `MING_TEA_UPDATE_URLS` 覆盖地址列表，旧的 `MING_TEA_UPDATE_MANIFEST_URL` 仍可设置单地址。每个来源都必须提供同一发布公钥签名的清单。清单缺失、不可达、签名错误或不含当前平台时客户端继续尝试下一来源，并在设置页显示命中的来源。清单里的资产 URL 应指向直接返回文件的 HTTPS 地址，并以对应的安装包扩展名结尾。桌面和 Android 客户端在打开系统安装流程前会校验文件大小和 SHA-256。通过验收并签名的公开预览包可以登记到公开下载清单。

macOS 更新可分发 `.pkg`。把 `package-macos.sh` 输出后缀设为 `.pkg`，设置 `MING_TEA_MAC_SIGN_IDENTITY` 和 `MING_TEA_MAC_INSTALLER_SIGN_IDENTITY`。安装器在用户确认后升级 `/Applications/Ming Tea.app`。仅做本地包结构检查时可设置 `MING_TEA_MAC_UNSIGNED_PKG_PREVIEW=1`。正式发行包仍需 Apple 公证。

Android 正式 APK 使用已有的发行密钥。构建进程从 `MING_TEA_ANDROID_KEYSTORE`、`MING_TEA_ANDROID_STORE_PASSWORD`、`MING_TEA_ANDROID_KEY_ALIAS` 和 `MING_TEA_ANDROID_KEY_PASSWORD` 读取签名配置。运行 `:app:assembleRelease` 时用 `-PmingVersionName` 和 `-PmingVersionCode` 指定发行版本和递增版本号，并用 `-PmingReleasePublicKey` 配置更新验签公钥。

官方 VPS 包的 systemd 服务需要受邀账户的 SCA 凭据、服务器签发的主机登记票据及已登记的主机 ID。将账户凭据 JSON 写入 `/etc/ming-tea/hosted-sca.json`、票据写入 `/etc/ming-tea/host-proof`，并在 `/etc/ming-tea/hosted.conf` 设置 `MING_TEA_OFFICIAL_HOST_ID`，文件由部署端保存。服务使用专属运行用户和状态目录，模型只获得联网搜索。真实供应商接入后，由开通控制面发放、更新和撤销这些凭据。

要复用预置的 Electron 离线缓存，将 `ELECTRON_CACHE=/var/cache/ming-electron` 一并传给 `sudo env`。该路径必须在目标 chroot 内可访问，构建账号 `nobody` 需要能读取缓存并遍历其目录。如果希望缓存未命中时下载并写回，目录还需要可写。使用相同 `ELECTRON_MIRROR` 和目标 Linux 架构提前下载并保留 Electron 45.4.1 安装器生成的完整缓存目录结构。仅提供 Electron 缓存时，Node 和 npm 包仍需从配置的 npm 仓库获取。

## 手机通道

通道默认关闭。指定一个专用文档目录后，手机可请求打开目录内的普通文本、Markdown、PDF、PNG 或 JPEG 文件。每次打开请求由 Sentinel 裁决。

终端一启动桌面会话。先将测试文档放在文档目录中。

```bash
cd ~/ming-os/apps/ming-agent
mkdir -p "$HOME/MingMobileShare"
MING_AGENT_MOBILE=1 MING_AGENT_MOBILE_ROOT="$HOME/MingMobileShare" ./bin/pi
```

终端二启动 WebSocket 网关。

```bash
python3 -m venv .venv-mobile
. .venv-mobile/bin/activate
python -m pip install -r requirements.txt
export MING_AGENT_MOBILE_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python mobile-server.py
```

测试客户端通过私有方式取得同一个 `MING_AGENT_MOBILE_TOKEN` 后，运行 `websocat -H "Authorization: Bearer $MING_AGENT_MOBILE_TOKEN" ws://127.0.0.1:8765/`。逐行发送请求。

```jsonl
{"type":"register","device_id":"phone-123","capabilities":["view_tasks","send_command"]}
{"type":"query_tasks","filter":"running"}
{"type":"execute","command":"open_file","args":{"path":"doc.txt"}}
```

实际手机连接使用经过认证的加密隧道转发回环端口。网关监听 `127.0.0.1`，通过状态目录中的 Unix socket 转发到 Pi。任务查询只返回 ID、状态和时间，`execute` 只接受 `open_file`。设备 ID 和能力属于单次连接。当前实现覆盖 `NODE-001` 的设备注册、能力和请求结果交换，调用方向为手机到 Ming 桌面。若 Pi 被强制终止后留下 `mobile.sock`，确认旧会话已经退出再删除该 socket。

## 小程序编辑器

向 Pi 请求调用 `create_app`，传入 `name: hello-world` 和 `template: basic`。工具返回 `app_id`，生成的 `index.html` 包含 HTML、CSS 和 JavaScript。`list_apps()` 无需审批，返回应用 ID、名称、HTML 字节数 `size_bytes` 和 UTC 修改时间 `modified_at`。`edit_app(app_id, code)` 接受完整 HTML。`delete_app(app_id)` 需要 Sentinel 审批，会永久删除该应用目录；拒绝则不删除。`preview_app(app_id)` 启动 Electron 编辑器。也可以本地打开已有小程序。

```bash
npm --prefix app-editor start -- '<app_id>'
```

Monaco 编辑区支持语法高亮和保存。右侧随编辑更新，点击「重启预览」可重新启动预览渲染进程。外部修改后的保存冲突会保留磁盘版本。小程序代码运行在独立预览视图的 `sandbox="allow-scripts"` iframe 内，预览会话限制网络请求、权限、导航和下载。对应 Muse `REL-003`。

预览协议 v2（Muse `REL-004`）：编辑器在预览响应里自动注入子帧脚本，不修改保存的应用 HTML。小程序可调用 `window.mingHost.info()` 或 `window.mingHost.request('host.info')`，获取 `{ mode: 'preview', apiVersion: 2 }`。宿主目前只提供模式和版本信息。注入脚本会等待来自父窗口的 `ming:init`，再通过窗口发送请求，并在专用端口上匹配回包的密钥和请求 ID。握手未完成或没有有效回包时，请求在 15 秒后拒绝，不阻塞页面显示。

每次预览生成新的随机密钥。宿主逐条验证密钥、浏览器提供的 iframe 窗口来源，以及不透明来源 `"null"`。`MessagePort` 事件不携带发送窗口，所以端口只用于回包，不接收请求；v1 和校验失败的消息均丢弃并计入 20 条上限。交接异常和首次拒绝会写入预览控制台，达到上限或 iframe 再次加载即关闭通道。

在能启动 Electron 的普通用户桌面会话里，可关闭窗口显示、用同一预览路径验证握手。自检读取指定目录的 `index.html`，不访问外网，向标准输出写一行 JSON；正例退出 `0`，无密钥反例和 30 秒超时退出 `1`。以下用内置模板作为测试输入，也可替换成现有小程序目录：

```bash
cd ~/ming-os/apps/ming-agent/app-editor
fixture=$(mktemp -d)
cp ../lib/basic.html "$fixture/index.html"
env -u ELECTRON_RUN_AS_NODE ./node_modules/.bin/electron . --self-test-preview "$fixture"
env -u ELECTRON_RUN_AS_NODE ./node_modules/.bin/electron . --self-test-preview "$fixture" --invalid-preview-secret
```

## 4 GiB 内存底线

`preview_app` 和 `npm --prefix app-editor start` 都在拉起 Electron 前检查内存；Linux 优先读取 `/proc/meminfo` 的 `MemAvailable`，macOS 使用 Node 的 `os.freemem()`。低于 **600 MiB**（629,145,600 字节）时提示「内存不足，先关掉其他程序，再打开小程序编辑器。」这只限制打开编辑器；Pi 对话和无需编辑器的小程序管理仍可用。阈值是启动保护，不是并发容量保证。

Round 11 实测环境：macOS 27.0、arm64、8 GiB RAM、Node 26.9.0、Pi 1.6.0。用 Node `process.resourceUsage().maxRSS` 记录各进程的峰值 RSS；启动器和 Pi 是两个进程，峰值未必同一时刻出现，不能相加当作同时占用。

| 场景 | Pi 子进程峰值 | Node 启动器峰值 | 结果 |
| --- | ---: | ---: | --- |
| `./bin/pi` 在伪终端空闲约 4 秒 | 141,472 KiB（138.2 MiB） | 175,760 KiB（171.6 MiB） | TUI 已加载，正常退出；未发请求 |
| `./bin/pi --print '只回复 MING_OK'`，本地模拟一次流式模型响应 | 140,096 KiB（136.8 MiB） | 149,536 KiB（146.0 MiB） | 真实 Pi 进程输出 `MING_OK`；未调用云端 |
| Electron 编辑器启动后 | 未测得 | 不适用 | 正常入口实际在低内存时拒绝；直接启动 Electron 连 `--version` 都以 `SIGABRT` 中止，未进入编辑器 |

本次会话无法读取 SiliconCloud 密钥，实际云端对话的峰值未测得。**不建议在 4 GiB + 机械硬盘上同时开 Pi、浏览器和编辑器**：没有这三者的并发实测，600 MiB 门槛也不能证明不会换页。默认只开 Pi 和必要的浏览器标签；要编辑小程序时，先关闭浏览器或其他占内存的应用，编辑完成后关闭编辑器。发布前应在 4 GiB Linux 机械硬盘真机复测三者的同时占用、换页和交互响应。

## 回归和端到端验收

```bash
cd ~/ming-os
python3 -m pytest tests/test_ming_agent_pi_*.py -v
```

测试覆盖配置和密钥解析、SQLite 审计与重跑、Sentinel 请求与拒绝、手机协议与路径限制、小程序存储和消息协议。安装回归会在临时目录检查源码预检、构建输入哈希、镜像文件、桌面菜单、共享 Electron 启动路径、Pi 入口和用户定时器。安装 Node 依赖后也会检查 Pi 版本和编辑器构建。在桌面会话验证菜单启动、设备授权、实时 SiliconCloud 对话、Sentinel 弹窗、`websocat` 往返和 Electron 预览。可以用包含 `while (true) {}` 的小程序预览检查编辑区是否仍能保存和重启预览。

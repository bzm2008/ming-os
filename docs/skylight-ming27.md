# Ming OS 27 桌面 AI 与账户服务联调

## 基线与认证

基线 Ming OS `840c035a`，站点 `ee5c8d8`。以下来自源码，只说明协议能力。未使用生产服务、真实账户或余额。William 已确认 Skylight 就是 Scallion。继续使用已受信的 `https://sca-hub.cn`、设备授权、系统密钥环，保留现有偏好和旧版设备授权别名。不得将用户令牌传给应用、渲染器、外部模型服务、日志或命令行。

- `POST /api/ming-agent/auth/device`，用户核对并批准后 `GET /api/ming-agent/auth/device/:deviceCode` 返回已批准设备会话。账号与登录权限由服务器校验。退出、换号、过期和偏好撤回应取消相关在途请求。应用只持有短期本机会话修订号。退出只清除本地凭据并取消在途请求。站点无逐设备服务器吊销能力，曾签发的 JWT 可能在 30 天内仍然有效。
- `GET /api/dev-api/software-auto/v1/usage` 的 `mode` 为 `free`、`paid`、`payg`，后者指无有效套餐但有按量余额。`/models` 是展示清单。客户端缓存、请求中的套餐声明、JWT 自述和本机配置均不能授权费用。付费资格应依据站点 `softwareTierForUser`，不依据老 Papyrus 计划。语音、联网搜索是独立能力和额度，不得由文本资格推断。
- 现有 `POST /api/dev-api/software-auto/v1/chat/completions` 的 JWT 路由没有禁止余额支付的参数。站点 `routes/devApi.js` 在 675 行附近调用 `softwareAutoContext(req)`，863 行附近 Auto 超次另行预扣，1071 行附近的 `strictPlan` 仅保护部分 API Key 路径。读取额度后再请求在并发、套餐过期和模型故障转移时仍可能触发余额扣费。客户端单方面添加请求头、提前查剩余次数均不能保证消费边界。
- 旧站点免费账户只接受 Free 或 Auto，免费请求明确传 `model: "free"`。旧版付费层不接受 Free 时会拒绝，客户端不应自动将这类失败改成收费请求。

## 桌面专用协议（站点隔离版 75ec6a3 已对接）

系统会话使用同一设备 JWT，只调用独立的 `POST /api/dev-api/software-auto/v1/ming-os/chat/completions`，以免旧站点忽略新请求头仍然走扣费路径。沿用现有 JSON 与 SSE、`Idempotency-Key` 和 `metadata.request_id`。服务器重新读取资格并在实际预留时核对。只允许以下组合，丢弃客户端传入的套餐、支付方式和路由偏好。

| 当前资格 | 期望请求模型 | 资金来源 |
| --- | --- | --- |
| free | free | 免费次数 |
| paid | auto | 先用套餐内 Auto 次数，再用有效套餐内额度，全程不得预留或扣按量余额 |
| payg、未知或不匹配 | 拒绝 | 无 |

如果站点选择允许无套餐余额用户使用 Free，需要明确政策和路由支持后单独验证。所有 Auto 池、候补模型、流中断、预扣与最终结算均需遵守同一限制。多发、重试和并发抢最后一个名额不能绕过。禁止跨账户重放。请求体不接受客户端自称的管理员、额度或付款许可。

认证失败返回 401 或 403 invalid_token，权限不足返回 403，资格变化及重复请求返回 409，额度或频率限制返回 402/429，超时返回 408/504。旧服务缺少新端点时不得回退到可扣费路径。浏览器、听岚等应用只在确认后发送本次批准的文字。中断不自动重放，不承诺撤销已发送内容或已经使用的次数。

## 隔离验收需求

联调仅在回环地址和临时目录内进行，使用独立随机测试签名、临时存储、合成身份与资料。真实站点路由与认证、模拟数据库和模型、真实模型、生产验收各自单列。覆盖设备核准、Free/Auto 选择、PAYG 拒绝、旧站点、套餐失效、额度耗尽、并发和自动回退、流式和普通文本、取消、拒绝、撤回、换号、离线、超时。汇总仅保留耗时、计数和结果，不保留令牌、原文或用户信息。

## 首批源码交付与边界

- 系统服务 `ming-ai`、`ming_sca.py` 分别由 `modules/09_ai_services.sh` 和浏览器安装器装入 `/usr/local/lib/ming-os` 与 `/usr/lib/ming-os`。前者的用户单元在 `/usr/lib/systemd/user/ming-ai.service`。只在用户会话按需启动。系统安装模式显式开启桌面资金策略，独立版与托管服务沿用原契约。
- 设置共享模块 `ming_sca_settings.py` 位于 `/usr/local/bin` 与 `/usr/local/lib/ming-os`。搜索、铭阅、便签和媒体助手通过当前账户请求。新增若蘅问答和听岚偏好。应用名是合作客户端的路由信息，不能阻止同 UID 非沙盒程序冒用身份。
- 铭荼 `/usr/lib/ming-tea/{lib,app-chat}` 的账户、模型策略、任务控制器、错误提示和模型设置，以及 Papyrus `/usr/share/ming-papyrus/workbench/sca.py` 均在原有 `tools/iso27-apps/inputs.list` 内。听岚 `/usr/share/ming-music/assistant.cjs` 与界面、主进程、预加载脚本由独立的 `build-music` 和 `source.cjs` 复制，验包比较运行文件和对应源码包。测试脚本只随源码交付。
- 若蘅源扩展 0.7.7 更新了发送提示，源目录独立构建两次 SHA256 均为 `581e2801884c3eede367fa32307b7327d9015bc5fb93a50396c61afce7fcaeb7`。随镜像仍走原 Firefox SYSTEM 目录或受支持的外部签名包流程，不改变验签策略。0.7.6 原生宿主消息和 D-Bus 签名保留，旧扩展的 SiliconCloud 告知已过时，交付前必须核对实装版本。这里没有签发 XPI 或重打 ISO。
- 旧站点缺少专用聊天端点时明确报错。PAYG 报 `billing_blocked`，身份过期、普通拒绝、套餐额度不足与请求频次限制分别处理。每次调用都按服务端用量选择 Free 或 Auto，成功后核对请求号与计费来源。资格变化或重复请求 409 时刷新用量，不重发内容。只提供纯文本，最多 64 条消息、消息序列化上限 128 KiB、输出上限 4096 token。图片、工具结果和非文字内容在本机拒绝。工具定义与支付路由不会发送。
- 若蘅独立搜索、铭荼手动生成资讯用 `/api/ai-assistant/search`。Scallion 会保存搜索词和结果，赠送次数结束后可能按次扣余额。系统账户下停止自动生成每日资讯，非手动搜索在本机拒绝，手动搜索须在独立 Zenity 框勾选本次确认，关闭、超时、权限撤回与换号均不发送。查询和显示名只经 stdin 交给确认框。桌面聊天失败不会调用搜索。语音转写与搜索的实际费用不属于专用聊天的验收范围。

## 脱敏隔离验收

在本仓库根目录运行，使用 Python 3.11+、aiohttp、Node 24+ 和独立站点夹具工作树 `75ec6a369eb799b3ab4237cae05d4395790d13f6`。站点依赖、MySQL 8 及 Redis 的前置条件见站点 `tests/fixtures/skylight/README.md`。

```sh
python3 tools/qa/skylight27/included.py "$SCALLION_FIXTURE"
# 追加真实听岚界面检查，输出目录须为空
node apps/ming-music/ming/build.cjs
python3 tools/qa/skylight27/included.py "$SCALLION_FIXTURE" "$ELECTRON_45_4_1" "$EMPTY_OUTPUT"
```

脚本自行启动 `bash tests/fixtures/skylight/run.sh --serve` 并在退出时关闭。只接受脚本启动的 127.0.0.1 临时端口与同进程组内新建的 MySQL Unix socket。仅在测试进程中替换设备授权 URL 验证为精确回环源。生产客户端仍校验固定 HTTPS 来源。MySQL、Redis、设备批准处理器、JWT 与预留结算代码实际运行，登录页、内存密钥环和模型响应均为替身。无需真实账户或生产密钥。

九个客户端路径为铭荼流式提供器、引文摘要、若蘅问答服务核心、Papyrus 选区、听岚、全局搜索、便签、铭阅、媒体摘要。额外验证两项结构化回复不符合预期时安全拒绝。听岚可选探针运行真实 Electron 应用，系统原生确认框由替身分别拒绝和同意，渲染器真实显示 AI 建议与歌单预览，并要求再次确认后创建。测试数据仅含两条无旋律校准信号。其余应用没有逐个运行完整 GUI。耗时是本机单次观测，包含子进程启动，不能视为模型推理延迟或老设备性能。

`joint.py` 搭配旧站点 `ee5c8d8` 只用于轻量单独回归，含合成专用聊天控制器、合成存储与合成模型。不能用它证明新站点路由或真实账本行为。Linux 另运行 `/usr/bin/python3 -IB tools/qa/skylight27/session.py` 检查私有 D-Bus 激活、Chat、流式回答、定向信号与宿主断开。该脚本同样使用合成上游与内存密钥环。正式发布前仍需在目标镜像验证真实用户密钥环及单次搜索确认框，未验证线上账户、真实模型、截图和工具调用。

## 集成 18 之后的界面复核

系统设置和铭荼先区分可信的账户资格，再展示可用于桌面文字聊天的次数和预算。免费次数不标成 Auto；付费档的套餐预算和套餐内 Auto 分开显示；单有按量余额不会造成可用或需充值的提示。独立版不改原有按量体验。账户过期清除旧用量。此变更只修展示，不改计费或服务器授权逻辑。

离线验证可使用已安装的 Chromium 和 playwright-core：

```sh
QA_CHROMIUM="/absolute/path/to/chromium" node tools/qa/skylight27/account-card.cjs
```

探针走真实铭荼账户按钮和刷新操作，模拟 Electron IPC 并截断全部外网。真实隔离服务复验继续使用上文 `included.py`；媒体转写与单次明示可能收费的联网搜索不属于此文字聊天协议。公开候选不得声称生产文字服务已开启或商用曲库已接入。

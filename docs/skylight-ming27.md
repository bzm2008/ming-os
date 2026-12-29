# Ming OS 27 桌面 AI 与账户服务联调

## 已有实现与待确认事项

基线 Ming OS `840c035a`，站点 `ee5c8d8`。以下来自源码，只说明协议能力。未使用生产服务、真实账户或余额。William 已确认 Skylight 就是 Scallion。继续使用已受信的 `https://sca-hub.cn`、设备授权、系统密钥环，保留现有偏好和旧版设备授权别名。不得将用户令牌传给应用、渲染器、外部模型服务、日志或命令行。

- `POST /api/ming-agent/auth/device`，用户核对并批准后 `GET /api/ming-agent/auth/device/:deviceCode` 返回已批准设备会话。账号与登录权限由服务器校验。退出、换号、过期和偏好撤回应取消相关在途请求。应用只持有短期本机会话修订号。
- `GET /api/dev-api/software-auto/v1/usage` 的 `mode` 为 `free`、`paid`、`payg`，后者指无有效套餐但有按量余额。`/models` 是展示清单。客户端缓存、请求中的套餐声明、JWT 自述和本机配置均不能授权费用。付费资格应依据站点 `softwareTierForUser`，不依据老 Papyrus 计划。语音、联网搜索是独立能力和额度，不得由文本资格推断。
- 现有 `POST /api/dev-api/software-auto/v1/chat/completions` 的 JWT 路由没有禁止余额支付的参数。站点 `routes/devApi.js` 在 675 行附近调用 `softwareAutoContext(req)`，863 行附近 Auto 超次另行预扣，1071 行附近的 `strictPlan` 仅保护部分 API Key 路径。读取额度后再请求在并发、套餐过期和模型故障转移时仍可能触发余额扣费。客户端单方面添加请求头、提前查剩余次数均不能保证消费边界。
- 旧站点免费账户只接受 Free 或 Auto，免费请求明确传 `model: "free"`。旧版付费层不接受 Free 时会拒绝，客户端不应自动将这类失败改成收费请求。

## 供站点审查的最小补充协议（提议，尚未确认部署）

请为同一设备 JWT 提供独立 `POST /api/dev-api/software-auto/v1/ming-os/chat/completions`，以免旧站点忽略新请求头仍然走扣费路径。沿用现有 JSON 与 SSE、`Idempotency-Key` 和 `metadata.request_id`。服务器重新读取资格并在实际预留时核对。只允许以下组合，丢弃客户端传入的套餐、支付方式和路由偏好。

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
- 若蘅源扩展 0.7.7 更新了发送提示，源目录独立构建两次 SHA256 均为 `257f67888f3aa4cfe82c031e6427a537216ea2493cca812a72412695bd95fa06`。随镜像仍走原 Firefox SYSTEM 目录或受支持的外部签名包流程，不改变验签策略。0.7.6 原生宿主消息和 D-Bus 签名保留，旧扩展的 SiliconCloud 告知已过时，交付前必须核对实装版本。这里没有签发 XPI 或重打 ISO。
- 旧站点仅 Free 路径可用。套餐和 PAYG 暂报 `billing_blocked`。配额过期、离线、模型不可用不自动改为其他付费请求。独立搜索与转写沿用各自的站点策略，不能用文本问答的联调证明其费用边界。

从本仓库根目录运行 `python3 tools/qa/skylight27/joint.py /path/to/scallion`，需 Python 3.11+、aiohttp、Node 24+、已在站点工作树安装的 express 与 jsonwebtoken。ee5c8d8 的 device、approve、JWT、usage 与 chat 控制器，真实套餐解析与合成用户表在回环联调。模型、配额、结算、存储和部分服务模块用替身，其中本地站点缺失的 softwareModelContext 也用了替身。9 项 Free 请求均返回预期合成结果，paid 和 payg 均没有发送模型请求。实测总计约一秒，包含进程启动，不能当作推理延迟或低配 VM 性能。

Linux 上使用 `/usr/bin/python3 -IB tools/qa/skylight27/session.py` 启动新的私有 D-Bus 会话，依赖 dbus-run-session、python3-dbus、python3-gi、python3-aiohttp，超时 45 秒。核对老 Chat、流式回答、定向信号和关闭浏览器宿主后的请求取消。此测试仍使用合成上游与内存密钥环。实际付费端点、Linux 真密钥环、图形界面与真实授权模型需独立验收。

# `token` 一次性凭证 —— 设计（契约 §0.5 第 2 层）

> 契约：`ming-shell` 生成 UUID，写入 `/run/user/<uid>/ming/tokens/<uuid>`（`0600`，60 s 过期），
> 被调服务读取并**立即 unlink**。这保证"确认对话框"与"实际执行"不可被绕过。
> **本文只是设计，本轮不实现**（消费方在 M3/M5）。

## 1. 谁生成
**`ming-shell`（按契约），`ming-session` 作 fallback。** token 语义是"用户在确认对话框按了
确定"，对话框在 shell 里 → 让 shell 生成，token 与"用户确认"是同一事件，没有第三方能凭空造。
session fallback 只服务 M3 之前 shell 还没实现 token、而 store/updated 已需确认的窗口，且
**日志记 `token-issued-by=session`** 供审计区分，可一键关掉。**不做**"服务自己给自己发
token"——那等于没有第二层。

## 2. 文件格式与权限
路径 `$XDG_RUNTIME_DIR/ming/tokens/<uuid>`（真机 = `/run/user/<uid>/ming/tokens/`，与
`allowed-peers` 同目录树），目录 `0700`、文件 `0600`。文件名即 token 本体（UUID v4 小写 36
字符），内容为空（或一行 `pid=<issuer>` 仅供取证，校验不读）—— 避免"内容与文件名不一致"
的第二真相。UUID 必须来自 CSPRNG（`getrandom(2)`，退化 `/dev/urandom`），**不用**
`rand()`/时间戳。创建用 `O_CREAT|O_EXCL|O_NOFOLLOW` + 先 `fchmod 0600` 再写；`O_EXCL` 防
攻击者预置文件（预置 = 预知 token）。

## 3. 过期与清理（谁负责删）
过期**不靠文件内容**，靠 `fstat` 的 `st_mtime`：`now - mtime > 60 s` → 视为过期、`unlink`、
返回 `NotAuthorized`。正常路径：服务校验后**立即 unlink**（消费即销毁）。兜底：`ming-session`
启动时扫 `tokens/` 删掉所有超 60 s 的残留（上次崩溃遗留）；会话退出时清空整个目录。不设
定时器（生命周期仅 60 s，上述两条已覆盖）；文件数上限 256，超限拒绝新发。

## 4. 消费方怎么用
对话框点"确定" → shell 生成 UUID 建 `tokens/<uuid>`（`0600`）→ token 作方法参数传给服务 →
服务 `open(..., O_RDONLY|O_NOFOLLOW)` → `fstat` 校验（普通文件、`st_uid==getuid()`、`0600`、
未过期）→ **先 `unlink` 再执行**（顺序不能反：先执行再删，崩溃重启后同一 token 可被重放）→
执行。`unlink` 失败视为校验失败。**并发**：`open` 与 `unlink` 之间有竞态，用 `unlink` 返回值
裁决——成功者执行，`ENOENT` 者返回 `NotAuthorized`（须真机并发验证）。

## 5. 失败模式
| 情况 | 判定 | 返回 |
|---|---|---|
| 参数缺失 / 空串 | 没带凭证 | `NotAuthorized` |
| 文件不存在 | 伪造/已用过/已清理 | `NotAuthorized` |
| 已过期（`mtime` > 60 s） | 过期 | `NotAuthorized`（并 unlink） |
| 已被用过 | 文件已 unlink | `NotAuthorized` |
| 路径是符号链接 | `O_NOFOLLOW` 拒绝 / 非普通文件 | `NotAuthorized`（**不** unlink，免得删别人文件） |
| 属主非本用户 / 模式非 `0600` | 不可信 | `NotAuthorized` |
| `unlink` 失败（EPERM/EIO） | 无法保证一次性 | `Failed`（**不执行**） |

除 `unlink` 失败外**统一对外 `NotAuthorized`**：不区分"不存在/过期/用过"，否则错误码本身
成为探测面（可判断某 UUID 是否曾被签发）。

## 6. 与 `allowed-peers` 的关系：**两层都要过**
`allowed-peers` 回答"**谁**在调用"（进程身份，挡同 uid 的任意进程）；`token` 回答"**用户是否
确认过**"（意图凭证，挡会话内被攻陷的组件，shell 自己也可能被利用）。二者维度不同、**不可
互替**：token 替代 PID 校验则任何拿到 token 的进程都行（且 token 会出现在命令行/日志里，泄漏
面更大）；PID 校验替代 token 则会话内组件无需确认就能关机。判定顺序：`uid` → `pid ∈
allowed-peers` → `token 校验并消费` → 执行。前两步失败连帧都不读（直接关连接），第三步失败
回 `NotAuthorized`。

## 7. 待真机验证
1. `getrandom(2)` 与 `O_EXCL` 撞车时的重试；2. `unlink` 竞态裁决在真并发下的正确性；
3. 真 logind 会话里 `$XDG_RUNTIME_DIR` 确为 `/run/user/<uid>` 且在 tmpfs（掉电即失，符合
60 s 假设）。

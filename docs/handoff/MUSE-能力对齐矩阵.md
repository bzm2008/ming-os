# Muse 报告 ↔ Ming OS 能力对齐矩阵

**生成时间**：2026-11-21
**对照对象**：`~/Documents/deepseek-harness/default-workspace/muse-frontend-study/Muse-研究报告-Agent版.md`
（1756 行，**297 条断言 / 30 个类别**，置信度分布 T 218 / S 35 / I 24 / U 20）
**对照范围**：`~/ming-os` 的 `system/`、`apps/`（ming-agent、ming-browser）、`assets/`、`desktop/`、`modules/`
**方法**：按断言 ID 抽取类别与结论 → 逐类在仓库里定位对应实现（读代码/跑测试/查证据）→ 给状态。
未找到证据的一律标 ○ 或「未核实」，不按印象下结论。

图例：● 对齐　◐ 部分　○ 缺　— 不适用（架构形态不同）

---

## 1. 框架层（这批才是真正该照抄的契约）

| 类别 | Muse 能力（断言数） | Ming OS 对应物 | 状态 | 证据 |
|---|---|---|---|---|
| ARCH | 权限/凭据为独立服务，agent daemon 不能绕过（5） | `system/ming-sentinel` 独立进程，`os.ming.Sentinel1` | ◐ | 权限独立有；**凭据服务（authd/vault）没有** |
| PERM | 审批服务、修改后放行、多级作用域、强类型载荷、审计（24） | `RequestPermission → (approved, modified_args)`；5 种作用域 `once/session/task/timed/forever`；`~/.config/ming/sentinel.db` | ◐ | `system/ming-sentinel/ming-sentinel:13,33,61` |
| EXEC | 任务持久、任务/运行分离、活动到命令与路径（22） | `tasks` / `runs` / `activities` 三表 + `trigger_source/trigger_reason` 溯源 | ● | `apps/ming-agent/lib/tasks.mjs`；Lead 实测写入与状态，EXEC-004/005/006/007 均对齐（goals/调度器/子 agent 仍缺，见 §4） |
| NODE | 设备注册 + 能力协商、服务端驱动 UI（5） | `mobile-server.py`：Bearer token、`register` + `capabilities`、`query_tasks` | ◐ | Lead 实测：错 token→401，未注册→`Invalid mobile request.`，注册→`registered` |
| REL | iframe sandbox + MessagePort + **逐帧 frameSecret**（22） | `app-editor`：CSP `default-src 'none'` + `sandbox` + v2 逐帧密钥；子帧 shim `preview-client.mjs` | ● | 真 Electron 离屏自检：正例 `{"ok":true,"result":{"apiVersion":2,"mode":"preview"}}` exit 0；反例 `{"ok":false,"error":"Preview rejected a request without a frame secret."}` exit 1 |
| CHAT | 四族流式事件、工具进度可见、压缩可见、seq/lane（11） | `Stream` + 三信号；增量带 seq、`StreamDone` 带统计、错误六类编码；浏览器按 seq 去重/补序，缺号降级为「部分结果」 | ◐ | seq 幂等**已做**；仍缺 lane 并行与上下文压缩事件；Debian 真机未验 |
| FS | 文件 API（stats/library/export/thumbnail/raw 通配）（3） | `assets/ming-files.py` + `ming-files-model.py`：枚举/搜索/复制/移动/取消/进度 | ◐ | 桌面级够用；无 HTTP API 形态 |
| RPC | 414 方法 / 88 命名空间注册表（6） | D-Bus：`Chat`/`CheckQuota`/`GetStatus` + sentinel 2 方法 | ○ | 架构不同，不追求对齐 |

## 2. 产品层（Muse 作为 AI 产品的形态，多数不是首版需求）

| 类别 | Muse 能力（断言数） | Ming OS | 状态 |
|---|---|---|---|
| CONTENT | Feed 编辑器式生成、按日 edition、`why_did_i_see_this`（38） | 无 | ○ |
| CONN | 连接器、方法级授权、多账户、capabilities 子集（6） | 无（`connector`/`oauth` 在源码 0 命中） | ○ |
| CRED | 凭据 catalog + capture 两步流程（4） | 只有 `config.json` + `~/.config/ming/secrets.env` | ○ |
| MEM | get/search、reindex、consolidate 由模型执行（6） | 无 | ○ |
| SPACE / SHARE | Space 运行时、受众、共享 agent 身份（9） | 无 | ○ |
| VOICE | 语义 VAD、16k/24k PCM、语音带工具、自定义音色（9） | 只有 `ming-audio-session.py`（音频路由与修复） | ○ |
| MAIL | 自建邮箱、所有权证明（4） | 无 | ○ |
| TRADE | 模型/推理档 root↔subagent 分离（3） | `MING_SILICONCLOUD_MODEL` 可覆盖；金融应用未开工 | ◐ |
| POS / LRN | 报告自身的对照表与方法论章节（27） | — | — |

## 3. 不适用（架构形态不同，照抄会带偏）

| 类别 | 原因 |
|---|---|
| APP（6） | Muse 是 macOS 原生 + 内联单文件 Web；我们是 Debian + GTK4 |
| BRIDGE（6） | `window.webkit.messageHandlers` 是 WebKit 宿主桥；我们用 D-Bus + Firefox native messaging |
| TX / PEER（27） | Noise XX daemon 间加密直连 + SAS 配对；我们单机 D-Bus，无跨机 daemon 需求 |
| BROW（8） | VNC/websockify 画面流 + 租约；我们的浏览器是本机 Firefox，人工操作 |
| ARCH 部分（LUKS/容器/UID 映射） | 我们不用容器化 VM 分层 |

## 4. 差距与优先级

**P0（已全部完成，2026-11-21）**
1. ~~REL-004：预览通道逐帧密钥 + `event.source`/`origin` 校验~~ ✅ 真 Electron 正反例均通过
2. ~~EXEC-007：`activities` 加 `trigger_source` / `trigger_reason`~~ ✅ 幂等迁移 + 回填

**P1（进展，2026-11-21）**
3. ~~CHAT-002：流式~~ ✅ `Stream` + 三信号 + 侧边栏增量渲染；仍缺 seq/lane 幂等与压缩事件
4. ~~PERM-014：审批按类型渲染~~ ✅ 文件写入/删除/命令/网络分别显示关键字段
5. ~~PERM-023：审计事件~~ ✅ audit 表 + `--audit` 查询
6. ~~PERM-004：审批"稍后再说"~~ ✅ snoozed 表 + `--snoozed/--unsnooze`，到期后下次请求重问
7. UIX-004 只做了轻量版（三态 + 人话错误），真流式之外的动词化工具进度未做
6. CONN / CRED：若首版要接网盘/股票/邮箱，必须先有连接器与凭据服务；不做则写进非目标

**P2（后置或不做）**
CONTENT、SPACE/SHARE、VOICE、MAIL、PEER/TX、RBRIDGE、APP —— 属 Muse 产品形态，不是"换一个能用的桌面系统"。

## 5. 我们反向领先的部分（Muse 报告不覆盖）

OTA A/B + Minisign 签名与离线包 schema、首次开机 OOBE、硬件诊断与性能分档、
Wine/Android 运行时与应用商店事务、多显示器与输入修复、音量自动挂载、性能状态面板。
这些是 OS 层能力，Muse 作为单体 app 没有对应物。

## 6. 引用纠错（本矩阵核对时发现）

- 交接文档第 2 章把 **PERM-007 标成 (T)**；Muse 原文是 **(S)**（产品自述，不是代码事实）。
- 交接文档把 **NODE-001 写成「手机端注册协议（device_id、capabilities）」**；原文是
  「VM 可向已注册设备发起调用并回收结果（invoke-ack / invoke-result）」——意思被改写。

## 7. 怎么复跑这份核对

```bash
cd ~/Documents/deepseek-harness/default-workspace/muse-frontend-study
grep -oE '\*\*[A-Z]+-[0-9]{3}\*\*' Muse-研究报告-Agent版.md | sort -u | sed 's/\*\*//g;s/-[0-9]*$//' \
  | sort | uniq -c | sort -rn          # 类别与条数
```

仓库侧核对应以「读代码 + 跑测试」为准，本矩阵每条 ◐/○ 都可按第 1 节的证据路径复核。

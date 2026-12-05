# Round 7：审批按类型渲染（PERM-014）+ 审计事件（PERM-023）

背景：对着 Muse 报告逐类核完，sentinel 有两处"契约在、细节没跟上"，本轮补。

## 1. 审批对话框按操作类型渲染（PERM-014）

现状（我自己读的 `system/ming-sentinel/ming-sentinel:61-95`）：对话框显示
`operation` 名称 + 一段裸 JSON（`json.dumps(details, indent=2)`）+ 授权范围下拉。
Muse 是**强类型载荷、按类型渲染专用 UI**（结账类显示商户/卡品牌/末四位/金额/币种）。

要求：
- 按 `operation` 前缀渲染关键字段（不是把 JSON 换个字体）：
  - `file.write` → 目标路径、内容字节数、SHA-256 前 16 位
  - `file.delete` → 目标路径、是否目录、条目数（能拿到就给）
  - `bash.exec` / `command.*` → 命令原文、cwd
  - `net.*` → 域名/SNI、是否含请求体
  - 其他 → 回退到现在的可编辑 JSON
- **"修改后放行"必须保留**：可编辑视图仍然存在（可以折叠到"高级"里），
  用户改完的 `modified_args` 要原样回传
- 字段缺失时降级显示，不许崩（sentinel 崩了会卡住整个会话）
- 测试：payload 各类型渲染函数的数据提取（纯函数就好，不要起 GTK）

## 2. 审计事件（PERM-023）

现状：`policies` 表只存最终状态，**没有历史**，也没记录每次审批决定。

要求：
- 新增 `audit` 表：`ts`、`operation`、`decision`(`allow`/`deny`/`modified`/`policy_change`)、
  `scope`、`actor`（能拿到就记 UID/会话，拿不到写 `unknown`）、`details_digest`（摘要，别存原文）
- `SetPolicy` 与每次 `RequestPermission` 决定都写一条
- 提供只读查询：要么加一个 D-Bus 方法 `GetAudit(limit) -> array`，要么提供 `ming-sentinel --audit`
  CLI（二选一，选你能测的那个）
- 测试：策略变更产生记录、审批拒绝产生记录、查询返回条数与字段正确

## 3. 顺带（如果还有时间，可选，不阻塞交付）

"snooze/稍后再说"（PERM-004）：审批队列里的请求可以标记"稍后再问"，记录截止时间，
超时后再弹一次。**做不完就明确写"未做"，不要半成品。**

## 纪律

- 只改 `system/**`、`tests/test_ming_*`
- 不许改 `build_onion_os.sh`、`modules/**`、`apps/**`（模块 09 的安装列表如果不用改就别动）
- 4GB 底线不变：不许常驻、不许加后台轮询进程
- 交付：改动文件路径、测试命令+输出、没验证的和原因（GTK 对话框在 macOS 上验不了，要写明）

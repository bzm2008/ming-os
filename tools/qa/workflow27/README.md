# 铭荼跨应用任务 · Ming OS 27

## 操作入口

1. 在若蘅普通 HTTPS 网页中框选文字。点击工具栏若蘅按钮，展开侧栏中的「跨应用网页摘录」。选「预览选中文字和出处」，核对标题、网址和选区。最多 2000 个字符，超出部分有截断提示。
2. 点击「仅将以上选区和出处交给铭荼整理」。铭荼在原有窗口展示主题、要点、原文及出处。默认只在本机根据标题、词项重合和句序挑选原句。选区安全性由用户复核，来源可核对，不保证网页说法为真。
3. 可选「用 Scallion 联网整理」。核对将发送的三项内容后，单次确认才调用系统服务的免费模型。超时、拒绝、账户变化或响应结构不符，保留现有预览。联网结果可切回本机提取。已发送的网络请求无法通过取消回收。
4. 点击「选择位置并另存」，选一个新的 DOCX 文件名。先经 Sentinel 批准生成，Papyrus 在内存中生成并回读文档，再由 Sentinel 审核目标路径、字节数和摘要。写入采用同目录临时文件和独占链接发布，拒绝覆盖、别名目录和不支持硬链接的目标。优先保存到本机个人目录。
5. 点击「用 Papyrus 编辑」在独立 Writer 窗口编辑保护副本。撤销另存要求再次确认和文件删除授权，只将本次生成、仍为同一文件且内容未改变的文档移入回收站。不能移入回收站时保留文件。已打开的保护副本独立保存。
6. 铭荼顶栏「跨应用」也可从本机查找文件和歌曲。输入「帮我找上周报告的文件」「帮我找旅人的歌」，或选择「整理歌单」并填「最近播放」与歌单名称。预览后仍须点击打开目标应用。歌曲必须已获授权并导入本地曲库。创建、取消或撤销歌单在听岚完成。不会从网页内容生成本机操作。查找词经目标应用命令参数交接，可能被本机进程查询看到，勿输入私密内容。

## 边界

- 保留不带内容的 `open-ming-tea`。带内容的 `prepare-citation` 仅允许受信任侧栏，重新核对活跃标签、私密状态和实际选区。宿主用 `ming-browserctl validate-citation` 检查 `os.ming.browser.citation.v1`，匿名内存文件以标准输入交付。Linux 铭荼第二次启动借助 Electron 单实例消息转交。正文不进入命令行、剪贴板、聊天历史或定时任务。未添加外部监听端口。
- `ming-chat:workflow` 只允许主窗口顶层本地页面，未注册到手机、远程工作区或模型工具。网页只能生成文档预览，不持有可信身份、文件路径或应用指令。角色分离采用独立的 `docx` 和查找类任务。每个任务都有随机 ID，只能对该 ID 允许的动作发起请求。模型只能返回有限长度的主题和要点，原文及来源由本机写入。
- 同时最多保留 8 项，执行操作串行，预览自进入队列起 15 分钟过期，保存后撤销窗口为 30 分钟。退出清空任务。取消会中止等待并屏蔽过期响应。写入或交接开始后不承诺撤回，另存可在成功后撤销。
- `render-docx` 不接收路径。鉴权走系统的 `document.create` 及 `file.write` / `file.delete`。工作流不创建持久许可。用户在 Sentinel 自行选择的已有授权范围仍有效。手动修改审批参数会导致本次操作停止，需要回到铭荼重新核对。

## 分层证据

| 层面 | 复查方式 | 证据范围 |
|---|---|---|
| 源码 | `QA_PYTHON=/path/to/python3 node --test tools/qa/workflow27/flow.test.mjs`，另跑 `python3 -m pytest -q tools/qa/workflow27/test_workflow.py tests/test_ming_browser.py tests/test_ming_browser_interop.py` | 真实扩展脚本在合成页面环境运行，真实 Papyrus DOCX 写入读回。受限 Unix 套接字模拟模型回应，不使用个人账户。覆盖恶意指令、敏感字段、切换标签、撤销保护、并发、冲突、权限和服务失败。 |
| 页面 | 已有 playwright-core 与 Chromium 的临时开发环境可执行 `QA_CHROMIUM=/absolute/chromium node tools/qa/workflow27/view.mjs /new/output` | 离线浏览器加载实际任务界面及协调器，模拟 Electron IPC。验证窄屏、100% / 200% 字号、预览后才交接、取消任务和重新打开。 |
| Debian 13 容器 | 当前分支按 request 触发 `bash tools/qa/workflow27/run` | 临时 HOME、无外网、独立会话的真实 Sentinel，分别一次拒绝生成、拒绝写入与允许。实际 native host → 内存描述符 → 铭荼 Node 适配器 → Papyrus → DOCX 重开及 LibreOffice 转 ODT 内容回读。适配器不证明 Electron 已收到消息，预设一次性审批不证明图形审批已实测。 |
| 完整测试机 | `timeout -k 10s 260s /usr/bin/python3 -IB /path/guest.py "$CANDIDATE_SHA"` | 只接受 QEMU 产品名 MingQAWorkspace 或 MingQAWorkflow、仅 lo、已安装 amd64 vm-test、非发布、SHA 一致、全新 mingtester 普通用户 X11 会话。串行运行。仅收集 `/home/mingtester/.cache/ming-workflow-vm/` 下的 report.json、first.png、second.png。 |

完整机脚本使用一次性独立 Firefox ESR 配置，读取该测试配置的扩展启用状态，保留发行版扩展签名规则。之后将两份合成摘录交给安装的原生宿主，检查第二次启动是否回到同一个铭荼进程、同一窗口，并通过离线 OCR 验证两个不同的合成标记。它不会访问外部 HTTPS 网页、不伪造 Firefox 授权点击，不操纵真实账户。真实 HTTPS 选区点击到手动审批、账号联网、真实本地乐库和硬件兼容仍须分项验证。

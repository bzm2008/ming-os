# 离线 HTTPS 摘录到可编辑文档

仅用于开发分支的独立 CI 专项。触发前核对 `tools/vm27/workspace-candidate` 中的 run、commit、SHA-256 和字节数。工作流只接受 `a7f9e8b49d0be2a2066ae8d1f707f8657c6efc17` 的 RC2 amd64 vm-test，需由协调者单独变更 `tools/qa/citation27/checkpoint`。修改其他源码或更新镜像指针不会自动运行。无发布或写仓库权限。

沿用现有 workspace 校验、全新 4 GiB BIOS KVM 安装、首次设置、普通账户、串口固定状态和正常关机。只在独立测试进程里为原协调器指定两个脚本及结果检查函数。原串口阶段名 `papyrus` 对应 HTTPS 夹具自测，`workflow` 对应整条真实桌面操作。分别沿用 300 秒与 260 秒上限。宿主验收进程使用独立断网命名空间，KVM 无网卡，来宾仅有 lo。不会把此探针安装到生产镜像。

- 每次运行在临时私有目录新建仅限 example.com 的短期测试证书链。CA 私钥不进来宾。仅向一次性测试 Firefox 配置复制新建的 NSS 信任库。临时服务绑定 127.0.0.1 随机端口，仅对精确 CONNECT example.com:443 和指定 GET 应答静态 HTML。没有 DNS、转发、网页脚本、外部站点、模型或真实账号。预检要求其他主机及端口被拒绝，系统默认信任库校验失败，指定临时 CA 后成功。
- 通过 X11 在合成段落上做鼠标选择，核对 PRIMARY。通过工具栏、侧栏的真实系统辅助功能动作进入预览并确认交接。核对选区与来源，检查预览前无铭荼窗口、无目标文件及相应授权记录。原生宿主、Electron、Sentinel 和 Papyrus 均由已装系统实际运行，不写预设审批，不模拟产品 IPC，不触发云端整理。
- 核对铭荼窗口进程、临时 HOME 和预览文字。实际选择全新 DOCX 路径。仅匹配会话总线登记的 Sentinel 进程及对应操作、目标、单次范围才点击允许，核对两条审计、文件长度、摘要和 0600 模式。使用「用 Papyrus 编辑」打开保护副本，在 Writer 键入测试标记并保存，确认原文档与原始快照不变。关机后独立检查 DOCX 和编辑副本中本机要点、原文、标题、来源及未选中正文、查询串、锚点均未混入的断言。
- 只导出白名单 JSON 与最多六张由宿主重编码的合成窗口图。原图、证书、密钥、完整文档、数据库、日志及测试盘均不作为产物。通过结果要求 `stage=verified`、`guest_shutdown=true`、`results.citation.passed=true`、`passed=true` 同时成立。部分截图或中间成功不构成闭环。此项只验证自动化 UI 操作，不证明人工使用、外部互联网、联网模型、2 GiB 或实机。
- 本地可用 `python3 -B tools/qa/citation27/test_probe.py -v` 复核文档断言、报告约束和其他 CONNECT 目标拒绝。需要 Node 和 python-docx，不启动服务或浏览器。只有 CI 在专用来宾里运行实际 HTTPS 和 GUI 验收。

### 诊断边界

`results.citation.events` 仅允许固定枚举。找到按钮、发出操作、核对界面与实际产生结果分别记录。比如 `preview_found` 只表示找到了预览按钮，`preview_pressed` 只表示已请求激活，后续须同时验证选区和来源。发生侧栏失败时，允许 `review.png` 保留最后一次已核对进程、标题和焦点的合成窗口，须结合 `review_verified` 判读。禁止导出原始辅助功能树、控件值、异常文本或其他窗口。终态仍以原有闭环和宿主读回为准。

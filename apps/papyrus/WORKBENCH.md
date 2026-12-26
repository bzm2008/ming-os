# Papyrus 文档工作台 0.1.0 预览

与原有的 Okular / Qt PDF 助手并行。工作台可从空白创建文字、演示、表格、PDF，在本机保存和搜索历史，编辑草稿，导出原生 Office 文件或 PDF。底部对话调用 Ming OS 现有的系统 Scallion 服务，明确的生成请求才创建草稿；问题只回答。AI 无权直接覆盖原稿。勾选附送草稿后，才会把当前已保存的草稿发给 Scallion；每次只授权一个请求。

## 预览安装
- 从一个已更新的 Ming OS 桌面会话安装 `sudo apt install ./ming-papyrus-workbench_0.1.0~preview4_all.deb`。
- 应用抽屉打开 Papyrus。更新了本分支 `ming-settings.py` 的系统可从「Ming 设置 → 账户 → Scallion 账户」启动登录窗口。未更新设置的旧系统也可直接从应用抽屉打开同一「Scallion 账户」窗口。
- 登录由 Scallion 网页批准；工作台不读或存账号密码、长期凭据。旧 PDF 助手的摘要和批注也复用同一 Scallion 通道。
- 预览的铭荼工具需要同时运行本分支的 Ming Agent；旧发行包不会自动多出新工具。单独安装 Papyrus 不改铭荼本身的其他功能，也不改构建镜像的默认软件。
- 卸载 `sudo apt remove ming-papyrus-workbench`；本地草稿会保留。库在 `$XDG_DATA_HOME/ming-papyrus`，默认 `~/.local/share/ming-papyrus`。

## 工作台与铭荼的接口
按普通本机用户运行。命令由 stdin 接收 JSON，stdout 返回版本为 1 的 JSON。没有远程监听，不接受任意要扫描或覆盖的文件路径。

| 命令 | 参数 |
|---|---|
| `papyrus-workbench list` | 可选 `query`，仅标题和版本 |
| `papyrus-workbench get` | `id` |
| `papyrus-workbench create` | `kind`（docx/pptx/xlsx/pdf）、`title`、结构化 `data` |
| `papyrus-workbench propose` | `id`、当前 `revision`、`title`、`data`；只保存待审核建议 |
| `papyrus-workbench export` | `id`，只导出到工作台私有目录 |

Excel 仅允许程序按指定列生成 SUM；模型给出的公式文本按文本保存。历史库和导出的文件不会自动上传或云同步。此版本是文档生成与结构化草稿编辑器，不重新排版任意既有 Office 文件，也不嵌入 WPS 的侧栏。Office 完整排版应交给桌面办公软件。

## 构建和验收
- 可用 `python -m pip install python-docx openpyxl XlsxWriter python-pptx reportlab pypdf` 准备功能测试环境；`python -m unittest discover -s tests -p 'test_papyrus*.py'`。
- 构建前通过 `python -m pip download --no-deps python-pptx==1.0.2` 获取纯 Python wheel。运行 `apps/papyrus/build-workbench-deb.sh /path/to/python_pptx-1.0.2-py3-none-any.whl /absolute/output`；脚本会核对固定 SHA-256，其余依赖来自 Debian 13。
- 真机验收：登录一次，分别用两应用调用 Scallion。普通问答不新建；对话生成新文件自动出现在历史；铭荼新建和读写请求经 Sentinel；Papers 并排审核建议，另一个窗口同时保存时拒绝覆盖新版本；退出系统 Scallion 登录后云端请求失败但仍能离线新建、编辑和导出。
- 用实际 WPS 或 LibreOffice 打开输出，再检查中文、预算合计、演示页数以及 PDF 打印版式。不要用生产私有文档做验收。

### Ming OS 27 桌面工作台

- 首页左侧按格式筛选本机草稿。按 Ctrl + K 或 Ctrl + F 搜索标题，按回车打开第一条结果。列表最多显示最近修改的 250 条匹配记录。
- 选择文字、表格、演示或 PDF 后直接进入编辑页。输入标题后按回车可移到正文。空白文档可使用会议纪要、预算表、项目汇报或活动通知模板，无需登录或联网。
- 切换到「文档预览」可检查尚未保存的修改。按 Ctrl + S 保存，Ctrl + E 保存并导出新文件。右栏的助手默认不附带草稿，每次勾选只对一次发送生效。

### 导入本地文档

在首页选「导入本地文档」，选中不超过 16 MB 的 DOCX、XLSX、PPTX 或 PDF 文件。核对提取的文字后选「新建本地草稿」。取消不会写入草稿库。导入全程离线，原件、手动副本和已有草稿保持不变。要保留复杂版式和图像，请保管好原文件。

- DOCX 提取标题、正文和小标题，表格每行转为一段文字。导出使用 A4 纸和原生标题样式。
- XLSX 支持一张可见工作表，最多 24 列、600 行数据，首行用作列名。仅识别末行的标准同列 SUM 合计，其他公式和日期转为文本。导出保留数字、布尔值和文本类型，合计同时带公式和缓存结果，打印时重复表头。
- PPTX 读取每页标题和普通文本框，每页最多 8 个要点，最多 30 页。分组对象、备注、动画和图表不导入。导出使用可编辑的标题占位符和项目符号。
- PDF 仅提取文字，最多 80 页，沿用工作台 300 段的草稿限制。阅读顺序、换行和分页可能变化。扫描件无 OCR，独立安装工作台时请一并安装 `python3-pypdf`。

用 `python -m pytest -q -rs tests/test_papyrus_roundtrip.py` 在临时目录验证四种格式的离线导出、回读、新建和再次导出。请检查输出中是否有因缺少组件而跳过的测试。

### GTK 界面回归与截图
Debian 13 安装 `python3-gi gir1.2-gtk-3.0 librsvg2-common fonts-noto-cjk python3-openpyxl python3-xlsxwriter xauth xvfb dbus-daemon adwaita-icon-theme` 后，可从项目根目录运行以下命令。

    PYTHONPATH=apps/papyrus xvfb-run -a -s '-screen 0 1280x800x24' dbus-run-session -- /usr/bin/python3 -B apps/papyrus/qa/visual_audit.py /tmp/papyrus-preview

脚本驱动真实 GTK 窗口，使用临时文档库，检查小窗口和标准窗口中的首页、筛选、四个模板、编辑和预览。Scallion 账号、模型响应、办公软件启动和文件选择器均使用测试替身。Excel 按钮使用实际导出器，并回读合计公式。不会访问用户文档或提交真实 AI 请求。

### 手动排版和 AI 草稿（preview3）

- 首页的对话区仍在底部；打开文档后，右栏是 AI 助手。演示可逐页预览，表格按网格预览。「编辑草稿」修改的是 Papyrus 的结构化内容，不是 WPS 式排版视图。
- 使用「用 Writer／Calc／Impress／Draw 编辑」在独立 LibreOffice 窗口打开隔离的办公副本。若未安装，在应用商店装 LibreOffice 对应组件；试装包不会强制拉入办公套件。
- WPS 文字旧侧栏使用 WPS 自己的文档宿主；旧 PDF 功能仍保留 Okular。LibreOffice 是这套 Linux 工作台新增的手动编辑后端，不是嵌入 Papyrus 的编辑画布。
- 在办公软件保存后，「继续编辑」会打开原来的副本；「另存编辑副本」逐字节复制当前手动结果，不覆盖目标。「另建编辑副本」从 AI 草稿生成新文件，不触碰旧副本。
- PDF 在 Draw 中可做简单排版，但可能与原始版面不同，改完用「导出为 PDF」可把结果保存回手动副本。阅读和批注继续用 PDF 批注助手。
- 手动改样式的 Office 副本不会自动反向生成 AI 草稿，也不会随聊天上传。对话附送的仍是你勾选的本地结构化草稿。

### 简体中文办公编辑器（本地验证）

系统若已安装桌面办公编辑器（`desktopeditors`），手动编辑入口优先用它打开可写副本，并为本次启动指定简体中文；未安装时保留旧版 LibreOffice 路径。新导出的文字稿、演示稿标记简体中文校对语言，不改已有文档的语言或全局配置。

独立安装的编辑器侧栏见 [同窗侧栏验证记录](office-host-spike/README.md)：文字、演示和 PDF 已验证本地模型对话、原生写入和保存重开；Scallion 账户联调未验收，预览包不自动启用该插件。

### 创作工作台预览

首页提供可选的「创作工作台…」，原办公编辑流程保持可用。设计编辑、素材复用、Scallion 对话、OpenDesign 对接边界及铭荼本地接口请见 [创作工作台](design-studio/README.md)。

### Ming 浏览器网页摘录

从 Ming AI 侧栏预览并导出网页摘录 JSON。在 Papyrus 首页选「导入网页摘录…」，核对原文、标题、来源和截断提示，再选「新建文字草稿」。也可以选「在 Ming 浏览器打开来源…」，浏览器会另行显示链接并请你确认。导入只新建本地草稿，不发给 AI，不修改已有文件。需要安装包含 `ming-browserctl` 的 Ming 浏览器。

### Ming OS 系统更新交付

从同一源码生成版本化 Debian 包及本地 APT 交付候选，不加入应用自更新器。见 [Papyrus 随 Ming OS 更新](SYSTEM-OTA.md)；本地候选不是已经签名或发布的系统更新。

### 本机模型验收
请参阅 [若蘅与 Papyrus 本机验收](../../docs/ruoheng-papyrus-local-qa.md)。本机测试失败不会自动改用云端；正式 Scallion 登录和创作工作室对话保持原路径。

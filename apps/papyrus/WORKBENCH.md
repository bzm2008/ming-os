# Papyrus 文档工作台 · Ming OS 27 青岚流光

首页「打开文件」处理本地办公文件。「新建文档」管理结构化草稿。工作台可从空白创建文字、演示、表格、PDF，在本机保存和搜索历史，编辑草稿，导出原生 Office 文件或 PDF。底部对话调用 Ming OS 现有的系统 Scallion 服务，明确的生成请求才创建草稿；问题只回答。AI 无权直接覆盖原稿。勾选附送草稿后，才会把当前已保存的草稿发给 Scallion；每次只授权一个请求。

## 预览安装
- 从一个已更新的 Ming OS 桌面会话安装 `sudo apt install ./ming-papyrus-workbench_0.2.0~beta1-1_all.deb`。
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
| `papyrus-workbench render-docx` | 仅接受 `kind=docx`、`title` 和结构化 `data.blocks`，内存生成后重开核对正文，返回 Base64、字节数及 SHA-256。不接受文件路径，不写入草稿库。 |
| `papyrus-workbench export` | `id`，建议同时给出已确认的 `revision`，仅导出到工作台私有目录 |

Excel 仅允许程序按指定列生成 SUM；模型给出的公式文本按文本保存。历史库和导出的文件不会自动上传或云同步。铭荼的结构化接口只操作草稿。文件管理器和本地用户可用 `papyrus-workbench ui --open /绝对路径` 打开原格式副本。桌面入口同时接受单个本地文件参数。文件路径不传入助手接口。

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

在首页选「提取文字草稿」，选中不超过 16 MB 的 DOCX、XLSX、PPTX 或 PDF 文件。核对提取的文字后选「新建本地草稿」。取消不会写入草稿库。导入全程离线，原件、手动副本和已有草稿保持不变。要保留复杂版式和图像，请保管好原文件。

- DOCX 提取标题、正文和小标题，表格每行转为一段文字。导出使用 A4 纸和原生标题样式。
- XLSX 支持一张可见工作表，最多 24 列、600 行数据，首行用作列名。仅识别末行的标准同列 SUM 合计，其他公式和日期转为文本。导出保留数字、布尔值和文本类型，合计同时带公式和缓存结果，打印时重复表头。
- PPTX 读取每页标题和普通文本框，每页最多 8 个要点，最多 30 页。分组对象、备注、动画和图表不导入。导出使用可编辑的标题占位符和项目符号。
- PDF 仅提取文字，最多 80 页，沿用工作台 300 段的草稿限制。阅读顺序、换行和分页可能变化。扫描件无 OCR，独立安装工作台时请一并安装 `python3-pypdf`。

用 `python -m pytest -q -rs tests/test_papyrus_roundtrip.py` 在临时目录验证四种格式的离线导出、回读、新建和再次导出。请检查输出中是否有因缺少组件而跳过的测试。

### GTK 界面回归与截图
Debian 13 安装 `python3-gi gir1.2-gtk-3.0 librsvg2-common fonts-noto-cjk python3-openpyxl python3-xlsxwriter xauth xvfb dbus-daemon adwaita-icon-theme` 后，可从项目根目录运行以下命令。

    PYTHONPATH=apps/papyrus xvfb-run -a -s '-screen 0 1280x800x24' dbus-run-session -- /usr/bin/python3 -B apps/papyrus/qa/visual_audit.py /tmp/papyrus-preview

脚本驱动真实 GTK 窗口，使用临时文档库，检查小窗口和标准窗口中的首页、筛选、四个模板、编辑和预览。Scallion 账号、模型响应、办公软件启动和文件选择器均使用测试替身。Excel 按钮使用实际导出器，并回读合计公式。不会访问用户文档或提交真实 AI 请求。

### 打开、编辑、恢复原格式文件

按 Ctrl + O 或选「本地办公文件 → 打开文件」。工作台为每次导入另建私有目录，保存初始备份和可写副本。原文件不变。最近副本按修改时间排列，双击继续编辑。「从备份恢复」会核对初始备份的 SHA-256，生成另一份副本。工作副本被移走后仍可恢复。打开同一原件多次会创建多份独立副本。文件与备份保存在本机 `ming-papyrus/documents`，需要预留空间。不要将这份本机备份当作异地备份。

- DOCX、ODT 用 LibreOffice Writer。可在编辑器中操作图文、样式、表格、目录和排版。
- XLSX、ODS 用 Calc。多表、公式、排序、筛选和图表在同一文件内处理。
- PPTX、ODP 用 Impress。保留演示编辑、图片、对象和放映入口。
- 在独立的 LibreOffice 窗口保存、撤销、打印、转换格式或导出 PDF。工作台的「另存副本」按字节复制已保存结果，要求同一扩展名和新文件名。请先在编辑器保存。保存到已有路径、符号链接或不支持硬链接的目标文件系统会失败，建议先另存到本机个人目录。
- 需要从头写作时，在首页新建草稿，可「套用模板」。在草稿编辑页打开独立副本排版。该副本与原草稿分开保留，历史草稿、修改提议和原有工作副本无须迁移。

每个文件最多 96 MiB，Office 容器解压后总计最多 256 MiB、8000 项。工作台拒绝检测出的宏、签名、加密和部分外部连接。它使用独立的 LibreOffice 配置禁用宏，不修改用户的常规办公配置。格式检测不能代替隔离环境或安全更新。不要在不可信文档中更新外部链接。复杂 OOXML 和 ODF 转换可能改变字体、目录、图形、公式、动画或对象。请先检查保存结果与打印预览，保留原件。资源紧张时按需逐个打开编辑器，简单文件可单独提取为草稿。缺少主引擎时保留本地草稿、备份、另存和文字提取能力，无法进行完整排版。

### PDF 和选区助手

PDF 工作副本在 Okular 中打开，可阅读、高亮、批注、填写受支持表单及打印。回到本地办公文件页，在页码框输入单页或连续范围。可提取指定页面、追加第二份 PDF、识别文字或在单页添加便签。

- 最多 600 页。便签使用原有 pypdf 增量写入路径，回读后才发布新文件。签名、加密、动态表单或检测到自动动作的文件停止处理。AI 无权签名。
- 拆合使用 qpdf。带表单的文件拒绝拆合。新文件只重组页面，目录、链接、文档级属性和无障碍标签可能丢失。请逐页检查。
- OCR 使用 Poppler 和 Tesseract 的简体中文、英文数据，在本机每次识别至多 10 页，另存 UTF-8 文本。请校对识别结果。识别结果不会自动发送给 AI。
- 在独立编辑器中复制需要处理的文字。在「选区助手」选择改写、摘要、生成提纲、解释公式、演示要点或审阅批注，再主动粘贴至多 4000 字。界面先展示此次发送内容和目标。确认才会发送，不会自动读取剪贴板、文件或历史对话。云端复用系统 Scallion 会话，登录状态变化或失败不写入。可选本机模型失败时不切换到云端。
- 返回建议可取消或另建文字草稿。PDF 选中单页并选择「审阅批注」时，可核对文字和页码后另存为便签副本。原件和现有工作副本保留。编辑器内的宏、签名、自动执行公式均不交给模型。
- 保留的结构化草稿聊天区仍支持另行主动勾选「附上已保存草稿」。它与本地文件选区助手分离，不读取手动编辑副本。

### 引擎选择与验收边界

按 Debian 发行渠道分别安装并保留各引擎名称、商标与许可文件。默认使用 LibreOffice 单套主引擎，原有 [ONLYOFFICE 侧栏验证记录](office-host-spike/README.md) 仅适用于隔离验证，插件未自动安装。详细选型、许可证来源、硬件检查和验证命令见源码仓库的 `tools/qa/papyrus27/README.md`。验证窗口启动、保存重开和性能时应分别注明平台、内存和样本，不能用脚本存在替代实际通过。

### 创作工作台预览

首页提供可选的「创作工作台…」，原办公编辑流程保持可用。设计编辑、素材复用、Scallion 对话、OpenDesign 对接边界及铭荼本地接口请见 [创作工作台](design-studio/README.md)。

### Ming 浏览器网页摘录

从 Ming AI 侧栏预览并导出网页摘录 JSON。在 Papyrus 首页选「导入网页摘录…」，核对原文、标题、来源和截断提示，再选「新建文字草稿」。也可以选「在 Ming 浏览器打开来源…」，浏览器会另行显示链接并请你确认。导入只新建本地草稿，不发给 AI，不修改已有文件。需要安装包含 `ming-browserctl` 的 Ming 浏览器。

### Ming OS 系统更新交付

从同一源码生成版本化 Debian 包及本地 APT 交付候选，不加入应用自更新器。见 [Papyrus 随 Ming OS 更新](SYSTEM-OTA.md)；本地候选不是已经签名或发布的系统更新。

### 本机模型验收
请参阅 [若蘅与 Papyrus 本机验收](../../docs/ruoheng-papyrus-local-qa.md)。本机测试失败不会自动改用云端；正式 Scallion 登录和创作工作室对话保持原路径。

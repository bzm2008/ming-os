# Papyrus · Ming OS 27 青岚流光

## 选型与分发

| 组件 | 选择依据与限制 | 发布核查 |
|---|---|---|
| [LibreOffice Writer](https://packages.debian.org/trixie/libreoffice-writer)、Calc、Impress | Debian 13 的 GTK3 集成和本地中文资源可复用，ODF 为原生保存格式，OOXML 通过过滤器交换。官方 Linux 要求列出 256 MB RAM，推荐 512 MB，不能推算复杂文档峰值或中文输入时延。见[官方要求](https://www.libreoffice.org/get-help/system-requirements/)。 | [MPL 2.0 及各版本随附组件条款](https://www.libreoffice.org/licenses/)。使用发行版独立进程及原名，核对安装包的版权、对应源码和再分发义务，不用 Papyrus 标识替换引擎商标。 |
| [ONLYOFFICE Desktop Editors](https://github.com/ONLYOFFICE/DesktopEditors) | Office 格式、PDF 编辑和宿主插件是可选验证方向。[官方要求](https://helpcenter.onlyoffice.com/desktop/installation/desktop-sys-reqs) 为双核 2 GHz、2 GB RAM 和 2 GB 磁盘。既有 10.0.0 样例只在隔离安装、本地 Qwen 及手动加载插件下验证部分操作。真实 Scallion、安装包自动启用、ODF 回读和低内存对比仍无证据。保留实验代码，不随镜像同时装两套办公引擎。 | [AGPLv3、附加法律声明和商标条款](https://github.com/ONLYOFFICE/DesktopEditors/blob/master/LICENSE)。如后续分发，按确切标签核对许可证、对应源码、品牌、图形资源和插件组件。 |
| [Okular](https://apps.kde.org/okular/) 和 [Poppler](https://poppler.freedesktop.org/) | 独立 PDF 阅读器负责[高亮和批注](https://docs.kde.org/stable_kf6/en/okular/okular/annotations.html)及[标准表单](https://docs.kde.org/stable_kf6/en/okular/okular/forms.html)。Poppler 命令只为 OCR 渲染单页，避免加载整本文档的图片。未引入自己的渲染内核。 | Okular 代码 GPL-2.0+，Poppler 核心按 GPL 发布，具体文件条款以发行包为准。独立程序保留原版权声明，核对发行包与对应源码。 |
| [qpdf](https://qpdf.readthedocs.io/en/stable/cli.html)、[Tesseract](https://github.com/tesseract-ocr/tesseract)、[pypdf](https://packages.debian.org/trixie/python3-pypdf) | 分别处理页面重组、离线文字识别和文档检查及增量便签。 | 来源为 Debian 包，保留包版权文件。OCR 语言数据单独按其随附许可核验。 |

中文字体和输入法是两项独立验收。Debian 13 amd64 优先。ARM64、龙芯和老 CPU 逐项检查对应仓库版本、GTK3 / Qt 集成、字体、Fcitx 与实际文档回读。以各架构实际安装和启动为准。以上没有为未测架构或 Windows 文件的全部复杂格式背书。

## 可复验的隔离测试

测试仅限临时 Debian 13 普通用户会话。各跑一次 2 GiB、4 GiB 虚拟机，使用新目录。不要在日常桌面启用 UNO 自动化。

- 运行组件包为 `libreoffice-writer libreoffice-calc libreoffice-impress libreoffice-gtk3 libreoffice-l10n-zh-cn okular qpdf poppler-utils tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-eng python3-pypdf` 和 Papyrus 工作台包及其依赖。
- QA 另需 `python3-uno xvfb xauth dbus-daemon openbox xdotool imagemagick`。安装包内的 `/usr/share/ming-papyrus/vendor` 提供现有验签构建链固定摘要的 python-pptx。直接从源码运行时传入 `PYTHONPATH=$PWD/apps/papyrus:/已核验的python-pptx解压路径`。
- 从仓库根目录执行 `MING_PAPYRUS_DISPOSABLE=1 tools/qa/papyrus27/run /tmp/papyrus-evidence-2g`。仅使用新建的本机测试 HOME、Xvfb 和会话总线。限定 340 秒，进程退出后清理测试 HOME，输出目录保留。
- `report.json` 每个用例落盘，另存包版本、日志、窗口截图、重开后的文档和 PDF 处理结果。报告中的内存来自客户机 `/proc/meminfo`。容器还单列 cgroup 限额与可用时的容器整体峰值，容器里的主机可见内存不能当作 VM 内存证据。每 200 ms 汇总一次进程组 RSS，包含重复共享页，可能漏掉瞬时峰值。CPU 为采样观察到的累计秒数。首窗时间从启动至识别窗口，后续打开在同一引擎会话中。未进行冷缓存刷新。
- Office 测试以产品启动命令为基础，仅测试进程增加本机随机 UNO 管道。图形界面中生成新编辑结果，保存、关闭、重开并校验真实文字、中文、表格、图片、多表、图表、公式值、演示对象，再从引擎导出 PDF。报告通过只覆盖这些断言。生产启动命令不开放 UNO 或 TCP。
- PDF 使用合成两页文件和带高亮、表单的样本。检测 Okular 窗口、保留表单和已有高亮、写入新便签、阻断表单重组、抽页与合并后顺序、英文 OCR 标记。Papyrus 通过真实 GApplication 接收本地路径并打开工作副本，检查原件、备份、副本内容一致。
- 单元测试可运行 `python3 -m pytest -q -rs tests/test_papyrus*.py`。无 Debian 构建工具时打包项会跳过。宿主插件单独保留原验证方式。

## 仍需人工或独立验证的场景

| 检查 | 通过依据 |
|---|---|
| 中文全拼、五笔和无障碍 | 在 Writer 正文、Calc 编辑栏、Impress 文本框、Okular 表单分别按键输入，检查候选位置、焦点、键盘撤销、保存重开及 100% / 200% 字号。记录引擎和输入法版本。 |
| 排版与复杂格式 | 逐项核验自动目录更新、页码、脚注、复杂图表、筛选排序、动画、母版、批注、修订、缺失字体和转换前后的打印预览。保留原件、重开截图和差异记录。 |
| PDF 互动与打印 | 在 Okular 实际拖选高亮、填写表单、保存重开，检查打印预览和授权的实体打印机。OCR 对中文扫描页及低质量图像单独测准确率。 |
| 数据保护 | 真实中断、磁盘空间不足、工作副本损坏、同名另存、升级回滚后保留旧库和新副本、账户切换后拒绝旧请求。未经允许不得向真实账户发送个人文档。 |
| 模型 | 仅授权后，分别验证本机与真实 Scallion 选区摘要、解释公式、取消、失败和确认后另存，记录是否真实服务。模型不代签、不执行脚本、没有原件写权限。 |

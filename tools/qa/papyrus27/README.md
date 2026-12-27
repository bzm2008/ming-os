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
| PDF 互动与打印 | 在 Okular 实际拖选高亮并保存重开，补测多种表单控件、打印预览和授权的实体打印机。OCR 对中文扫描页及低质量图像单独测准确率。 |
| 数据保护 | 真实中断、磁盘空间不足、工作副本损坏、同名另存、升级回滚后保留旧库和新副本、账户切换后拒绝旧请求。未经允许不得向真实账户发送个人文档。 |
| 模型 | 仅授权后，分别验证本机与真实 Scallion 选区摘要、解释公式、取消、失败和确认后另存，记录是否真实服务。模型不代签、不执行脚本、没有原件写权限。 |

## 完整虚拟机的单文件探针

`guest.py` 只用于断网的临时已安装测试机。在候选临时磁盘上提供该脚本，无须修改镜像、安装 UNO 或额外办公套件。QEMU SMBIOS 的厂商设为 `QEMU`，产品名为 `MingQAPapyrus` 或 `MingQAWorkspace`。以全新的 `mingtester` 普通用户登录 X11，确保没有已打开的 Papyrus 窗口、网络只有 lo、没有任何真实文档或账户。仅在已核实的 `vm-test`、`release_eligible=false`、amd64 候选中运行。由宿主使用已锁定的完整镜像源码摘要传参，超时建议 300 秒。

```sh
timeout --kill-after=10s 300s /usr/bin/python3 -I -B /path/guest.py "$CANDIDATE_SHA"
```

- 探针拒绝 Live、容器、真实主机、不同的账户、来源不匹配的镜像和已有的结果目录。验收前后复核身份和网络状态。临时测试 HOME、文件和独立办公配置放在新建的 `/home/mingtester/.cache/ming-papyrus-vm` 内，正常退出后仅保留 `report.json` 和独立的 `writer.png`。未成功完成的场景可能没有截图。只回收这两个文件，不能归档用户目录。
- 使用随镜像安装的引擎先将合成 DOCX 转为 ODT，再调用随镜像安装的 Papyrus 启动独立 Writer。校验活跃窗口 PID、用户、进程组和实际可执行文件。只操作带本轮随机标记的窗口。实际键入英文标记、保存、从 ODT 的 content.xml 回读中英文，另存并确认初始备份可恢复。截图仅捕获受测 Writer 窗口。该脚本禁用本进程的输入法以保证英文按键稳定，不计入五笔或全拼验收。
- 同机再调用已安装的 PDF 处理模块完成抽页、合并、便签和离线 OCR。读取 `passed`、`ordinary_before`、`ordinary_after`、`source_commit`、`writer_png_sha256`、`memory_kib`、`edited_sha256` 和阶段结果，不接受只有进程退出码或只见窗口。记录的是转换之后的工作台到 Writer 的打开耗时及 Writer 单进程 VmHWM 快照，不能和容器首窗、进程组 RSS 混用。
- 完整镜像的此项检查只覆盖 ODT 键盘写入和 PDF 处理。六种格式、Okular 真实表单编辑和独立测试管道仍按上节检查。

## 隔离环境检查记录

[运行 52118695449](https://github.com/bzm2008/ming-os/actions/runs/52118695449) 的两个 `suite` 作业使用源码 `6ca1a00c1e3ebbfd7d4a3fc76bae7735e777f55d`、Debian 13 amd64、无网络、两核上限。两份报告均为 `passed=true`、`failed=[]`，各 11 张截图的 SHA-256 与报告一致。Okular 打开标准表单后，实际键入新城市名，Ctrl+S 后独立读取字段确认已保存。PDF 另行检查已有高亮、增量批注、页面拆合和英文 OCR。此处只记录办公作业，不推断同一工作流输入法作业、完整虚拟机、物理机或真实 Scallion 的结果。

| 容器内存上限 | Writer 首窗 | Office 进程组最高采样 RSS | Papyrus 首窗 | Okular 首窗 |
|---|---:|---:|---:|---:|
| 2 GiB | 1425 ms | 572244 KiB | 389 ms | 389 ms |
| 4 GiB | 1410 ms | 574624 KiB | 386 ms | 393 ms |

表中为每档一次实测的样本值，非 P95 或性能保证。英文命令环境使用了真实中文样本文档，截图中的宏禁用提示可见。未验证实体打印、交互新建高亮、五笔候选、付费服务或所有第三方文档。

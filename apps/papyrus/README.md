# Papyrus

新工作台（文字、演示、表格、PDF、历史与对话）见 [WORKBENCH.md](WORKBENCH.md)。以下是保留的 PDF 阅读与批注助手。

## PDF 编辑器

原型使用两个窗口：Okular 负责阅读和手动编辑，Papyrus 文档助手负责提取文字和 AI 审阅。它不占用旧智能体的 `papyrus.desktop`，也不修改系统默认 PDF 应用。

## 在 Ming OS 上运行

在 Debian 13 图形会话中安装依赖，使用普通用户运行。需要 Ming Sentinel 的会话 D-Bus 服务；只有生成摘要和批注需要在 Ming 设置登录 Scallion。

```sh
sudo apt install okular python3-pyqt5 python3-pypdf python3-dbus
python3 apps/papyrus/papyrus-main.py [文件.pdf]
```

无参数时选择文件。批准读取后，在 Okular 中缩放、旋转、跳页、搜索或打开批注工具栏，添加高亮、便签和内嵌文字框，再保存。文档助手读取磁盘上的文件；手动编辑请先保存。若另存为其他文件，请重新启动助手打开新副本。

助手的页码从 1 开始，与阅读窗口独立。可先提取文字核对，再生成摘要或批注；仅发送指定页段，不自动上传文件。批注草稿可修改，导出后作为便签附在所选范围的第一页。导出只接受新文件名。目前需要支持硬链接的目标文件系统。不支持 OCR、替换原文、助手读取加密 PDF 或验证数字签名。

## 技术选型

| 取舍 | PDF.js + Canvas | Poppler + Qt（本版） |
| --- | --- | --- |
| 内存来源 | 浏览器进程、PDF worker、字体和画布；已启动浏览器时增量可能较低 | Okular 进程和渲染缓存，另有助手进程；提取和增量导出仍有额外峰值 |
| 编辑能力 | 可复用浏览器阅读和基本标注；独立前端仍须接通保存、权限与宿主通信 | 复用 Okular 完整阅读、搜索和标注界面；助手以 pypdf 写入标准便签 |
| 完整编辑 | 不作为 Office 式重新排版内核 | 同样不承诺重写原有段落或版式 |
| 开发成本 | 自定义交互灵活；本地文件授权与 Web 宿主集成需要额外工作 | 本轮不开发画布、坐标转换或撤销栈；代价是双窗口、不能同步当前页 |

选择 B 的依据是现成的编辑流程，不是未经测量的内存优势。打开大文件时助手不解析正文；用户操作后才逐页提取，每次最多 32 页、18,000 字符，不缓存整本文字或页面位图。页树、单页解压和导出仍可能消耗大量内存，字符上限不是进程内存上限。

### 4 GB 验收（待目标机实测）

在同一台 4 GB Ming OS VM、同一桌面分辨率、冷启动无其他 Firefox/Okular 实例条件下，对同一份 50 MB 以上、含文字和图片的非保密 PDF 各跑三次，记录文件大小、SHA256、页数和应用版本。在两个独立 systemd scope 中运行实际程序：

```sh
systemd-run --user --scope --unit=papyrus-a firefox-esr --no-remote -profile "$(mktemp -d)" "$PDF"
systemd-run --user --scope --unit=papyrus-b python3 apps/papyrus/papyrus-main.py "$PDF"
```

`PDF` 为同一文件的绝对路径。A 使用 Firefox 内置 PDF.js。依次记录首屏用时、跳到末页、搜索、放大到 200%、高亮另存；B 额外记录提取与批注导出。每阶段从另一终端运行 `systemctl --user show papyrus-b.scope -p MemoryCurrent -p MemoryPeak`（A 替换 unit 名）；关闭窗口前采样并确认所有渲染子进程都在该 scope。用三次峰值最大值对照 600–800 MiB 预算；AI 服务单独记录，不算入编辑器进程组。目前未取得两方案的 Debian GUI 实测数据，不据此承诺达标。

测试：`python3 -m pytest -q tests/test_papyrus_*.py`。目标机还需验证真实审批拒绝、批准、AI 超时、两类标注的保存与重新打开。

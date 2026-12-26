# 铭阅 · PDF 阅读器

运行 `ming-reader` 后打开本机 PDF，也可在文件管理器中选择一份或多份 PDF。每份文档各用一个窗口。按 Ctrl+O 打开，Ctrl+L 输入页码，左右箭头翻页，Ctrl+F 查找，F3 和 Shift+F3 定位下一处与上一处。按 Ctrl 加加号或减号缩放，Ctrl+0 恢复适应宽度。Ctrl+P 打印原件。

## 本机文件与批注

- 读取扩展名为 .pdf 的普通文件，单份最多 64 MiB。拒绝网络地址、文件符号链接和特殊文件。使用打开时的只读快照，外部修改后请重新打开。暂不支持输入 PDF 密码和扫描件 OCR。
- 右下角的「批注」打开本机批注栏。每页可编辑一条批注，最多 32000 字符，每份文档的批注合计最多 2 MiB。Ctrl+Z 撤销当前窗口最近一次保存或删除。其他窗口已修改批注时，重新打开文档后再编辑。
- 批注保存在 `$XDG_DATA_HOME/ming-reader/<PDF 内容的 SHA-256>.json`，默认目录为 `~/.local/share/ming-reader`。批注文件仅当前用户可读写，内容未加密。内容完全相同的副本共享批注。移动或删除 PDF 后批注仍保留，删除最后一条批注会移除对应的 JSON 文件。打印不包含本机批注。

## 选段与 AI

拖选页面文字，或打开「选取文字」后按需选择。复制和添加到批注均在本机完成。点击「AI 提取要点」后检查本机 Ming 账户，展示完整请求，只有点击「确认联网发送」后才将选段交给系统 Scallion 服务。每次最多 6000 个字符。服务按账户选择模型和添加请求编号，可能消耗额度。停止等待可关闭本机请求，已经发送的内容无法撤回。可对照原文后添加到批注草稿，手动保存。应用无独立登录或密钥存储，离线时仍可阅读、查找、批注、打印。

## Debian 13 测试

运行依赖包括 `python3-gi`、`python3-gi-cairo`、`python3-cairo`、`gir1.2-gtk-4.0`、`gir1.2-adw-1`、`gir1.2-poppler-0.18` 和 `poppler-data`。仅账户操作需要系统的 `ming_sca_settings.py` 和 Ming 账户服务。烟测另需 ReportLab、Xvfb、xauth、dbus-run-session、中文字体与 ImageMagick。

```sh
python3 -B -m unittest discover -s tests -p 'test_ming_reader*.py'
evidence=$(mktemp -d)
bash apps/ming-reader/smoke.sh "$evidence"
```

烟测使用临时个人目录和独立显示器，生成双页 PDF，打开两个窗口，测试查找、跳页、缩放、批注读写与撤销、GTK 打印到 PDF、浅深色界面和模拟的 AI 预览与确认。此检查不验证实体打印机和真实账户联网服务。

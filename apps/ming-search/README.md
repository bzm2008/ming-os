# 智能搜索

从桌面按 Super + Space，或运行 `/usr/local/bin/ming-search`。可选参数 `--query '连不上 Wi-Fi'` 仅用于预填。保密内容请直接在界面输入，避免出现在进程参数中。↑ ↓ 选择，回车打开，Ctrl + 1 至 5 切换类别，Esc 返回或退出。关闭窗口后不保留索引或搜索记录。

- 应用由 Gio 的可见应用目录提供。文件搜索使用 Ming 文件的个人存储范围，仅比较文件名，跳过隐藏文件、符号链接和其他挂载点。最近记录受 GTK 隐私选项控制。每次最多扫描 4500 个目录项，时间预算约 350 毫秒，最多收集 80 个候选，列表最多显示 40 项。文件系统阻塞时可能超时。安装包、可执行文件和未知格式在文件管理器中定位到父目录。
- “连不上 Wi-Fi”“检查更新”“视频字幕”会打开对应工具。选择商店搜索后，商店可能联网。安装、修复与更新由目标应用确认。
- “整理桌面图片”和“批量重命名”只处理桌面顶层常见图片。每批最多 50 张，只查看前 1500 个目录项。先预览，确认后跳过冲突或改动过的文件。关闭窗口或确认开始新批次前可以撤销。
- 普通搜索不读取账户。点击“询问 AI”或在“总结文档”中点击“预览发送内容”后，搜索才会异步核对本机登录状态和授权。确认页显示将使用的 Ming 账户和交给系统代理的完整 JSON 对象。不可见的控制字符以转义形式显示。可返回编辑或取消，此时文字尚未发送。
- 点击“确认联网发送”后，搜索通过标准输入将预览内容与本次登录的版本标识交给本机客户端。提问只附上输入框文字，摘要只附上手动粘贴的选段和预览中的摘要指令。系统代理管理凭据、添加请求编号并按账户选择模型。客户端会在发送前和显示回答前复核账户版本与授权，切换账户或关闭授权后会拒绝发送或丢弃迟到的回答。回答按纯文字显示。停止等待会关闭本机客户端，无法撤回已经发出的请求。
- 运行依赖为 Python 3、PyGObject、GTK 4、libadwaita 1，以及系统安装的 `ming-storage27.py`、`ming-calculator/calculator.py` 和 `ming_sca_settings.py`。仅 AI 联网操作需要系统 Scallion 代理及其 D-Bus 激活工具。启动器不自行管理凭据。

## 回归检查

仓库根目录运行以下命令。截图使用隔离的 Debian 图形环境、Xvfb 和 ImageMagick 的 `import`。原生测试只向合成适配器传递请求，不触发真实应用或账户服务。

```sh
python3 -B -m unittest discover -s tests -p 'test_ming_search*.py'
evidence=$(mktemp -d)
printf '%s\n' "$evidence"
for dim in 1024x768 1280x800; do
    MING_UI_EVIDENCE_DIR="$evidence/$dim" GSK_RENDERER=cairo GTK_A11Y=none \
        xvfb-run -a -s "-screen 0 ${dim}x24" dbus-run-session -- \
        python3 -B -m unittest discover -s tests -p 'test_ming_search_ui.py'
done
```

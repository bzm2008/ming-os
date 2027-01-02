# 若蘅首次启动验收

在一次性 Debian 13 Docker 容器的完整仓库内执行。预装 `python3 firefox-esr firefox-esr-l10n-zh-cn dbus dbus-x11 xvfb xauth xdotool fonts-dejavu-core fonts-noto-cjk ca-certificates passwd util-linux`。脚本使用相邻 `media` 目录的回环 Marionette 客户端，不执行媒体测试。

```sh
useradd -m mingstart
bash apps/ming-browser/install.sh --image
runuser -u mingstart -- env MING_DISPOSABLE_X11=1 tools/beta27/browser-start/run > /tmp/browser-start.json
```

运行器隔离 HOME、D-Bus 和 Xvfb，不继承个人会话。首次启动不传 URL，等待扩展初始化后统计标签，检查简体中文语言包和若蘅的激活状态。Ctrl+Shift+A 打开 Firefox 内置的“附加组件管理器”，以其本地化标题核对界面语言。Ctrl+T 必须增加一个标签并打开若蘅起始页。第二个全新配置首次打开自制本地页面，检查原地址和标题，再按 Alt+Home 并确认在同一标签回到若蘅。只输出状态和计数，成功时退出码为 0。打包策略可能触发 Firefox 正常的扩展更新请求。无需登录。

离线逻辑测试可用 `python3 -B -m unittest discover -s tools/beta27/browser-start`，无需运行浏览器。

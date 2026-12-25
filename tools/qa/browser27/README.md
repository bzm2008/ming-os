# Ming OS 27.0.0 浏览器首轮对照

在一次性 Debian 13 虚拟机内安装下列依赖。使用无个人数据的普通测试用户，从仓库根目录运行后两条命令。保留浏览器沙盒、系统安全策略和标准错误日志。只向回环地址提供合成页面。浏览器自身可能有后台联网请求，如需完全离线可在虚拟机层隔离外网并保留回环。

```sh
sudo apt-get install --no-install-recommends python3 firefox-esr chromium chromium-sandbox xvfb xauth dbus dbus-x11 fonts-dejavu-core
python3 -B -m unittest discover -s tools/qa/browser27
MING_DISPOSABLE_X11=1 xvfb-run -a -s '-screen 0 1440x900x24' dbus-run-session -- \
  python3 tools/qa/browser27/compare.py > /tmp/browser27.json
```

Firefox ESR 和 Chromium 进行三组交替顺序的对比，每次使用新临时 HOME 与配置目录打开相同的五个本地页面。每页生成表格、SVG 和 Canvas，检查布局与像素后持续回报。JSON 中的加载时间从进程启动算至所有页面首次回报，随后约每半秒采样一次，持续六秒。PSS 是浏览器独立会话及可追踪子进程的合计值，峰值限于采样窗口。CPU 按进程及已回收子进程的用户态与内核态时钟计数差估算，100% 代表一颗逻辑核。进程变动、跨时刻读取和后台活动会带来误差。Xvfb 和测试驱动不计入。

两组都成功才返回 0。页面超时、心跳停止、浏览器提前退出或 PSS 不完整都会标记失败。若沙盒进程的 smaps_rollup 不可读，对应样本 PSS 为 null。容器可能不支持浏览器沙盒所需的命名空间，保留失败记录并换兼容环境复核。

本测试仅给出三轮软件环境基线，同一虚拟机内先测 Firefox、再测 Chromium，第二轮逆序，第三轮恢复。各进程配置独立，操作系统页缓存仍然共享，不能据此选择默认浏览器。后续需在同一台低配实机交替顺序多轮测试，记录整机内存压力、交换、GPU 硬解和交互延迟。直播另用获准的固定测试流，控制分辨率、编码、码率和网络，记录首帧、掉帧、卡顿及长时稳定性。

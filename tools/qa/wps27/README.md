# WPS 官网交接检查

仅在 `codex/ming-os-27-release` 分支推送变更到 `tools/qa/wps27/site-request` 时运行。申请文件使用单行模式名。脚本和普通提交不创建该文件。

- `offline` 仅用断网容器的回环页和无效的合成字节验证 Firefox ESR 实际保存到本次私密目录，随后清理。仅在该进程内将入口和大小指向合成样例，不调用包解析或将其标记为通过验证的 DEB。
- `official` 先通过同一离线检查，再用独立容器的原版 `ming_wps_handoff.download()` 访问官网。通过 AT-SPI 核对页面、可见版本和列表项，用 Xvfb 的正常指针点击「立即下载」和「64 位 Deb 格式」对应的「For X64」。遇到协议、对话框、页面或包变化时停止，不选 RPM，不登录。下载成功须返回真实 VerifiedDeb 并完成清理。

两个容器均使用临时普通用户和独立 X11、D-Bus 会话，只有回环网络。官网阶段另挂载只读目录中的 Unix 套接字。宿主只允许与历史官网取样相同的五个域名做 443 CONNECT，包含页面所需的静态资源。浏览器内置策略再限制访问范围。隧道不解密 TLS，不证明全部请求路径。下载文件的判断依据是项目经官网取样固定的长度、摘要、包名、版本与架构，无法证明厂商签名。

产物 `ming27-wps-browser` 只含字段白名单处理后的 JSON。离线成功只证明配置和保存位置。官网成功止于交接和清理，不证明安装、启动、更新或许可已批准。模式间不共享文件。若浏览器环境或网站状态变化，应查看失败阶段与布尔字段，保留失败结果，另行审查，不放宽来源或摘要。

本地静态和合成检查可执行 `python3 -B -m unittest discover -s tests -p 'test_wps*27.py'`，无需网络和浏览器。

即使桌面进程遭超时终止，报告也只保留已刷出的固定事件名。依次检查 `private_home`、`display`、`atspi_ready`、`profile_private`、`fixture_page`、`page_checked`、`control_found`、`hit_test`、`sandbox_observed`、`fixture_file`、`fixture_received` 和清理阶段。由于浏览器和控件探测并发，事件之间可能交错。网页服务使用短超时的多线程连接以容纳浏览器的预连接。只有完整报告与会话进程、容器正常退出同时满足才算通过。

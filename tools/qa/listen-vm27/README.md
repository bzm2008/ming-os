# 听岚 0.1.8+ming3-1 离线装机验证

仅限 `bzm2008/ming-os` 的 `codex/ming-os-27-release` 分支。先合入测试，再由集成负责人提交本目录下的 `request`。内容为一行，用单个空格分隔镜像工作流 run ID、完整源码提交、ISO SHA256 和字节数。只接受集成 11 的 `3f820701a94fb6cf2875575ecb33d93eef74b939`。工作流会检查来源仓库、工作流、分支、成功的 image 作业、发行配置、清单与实际 ISO。无需下载上游播放器。

每档各开全新 48 GiB 虚拟盘，BIOS、标准 VGA、KVM、2048 或 4096 MiB，使用无外网的主机网络命名空间及无网卡客户机。实际安装并走完 OOBE，关机后在独立 QA 目录放入只读测试，正常重新登录。主包、源码、启动器、桌面文件和图标在测试前后比对。`manifest.json` 的源码来自该提交下的 `apps/ming-music` 以及 `tools/iso27-apps/build-music`，启动器取自该打包脚本，17 个 core 模块按 source.cjs 和 build.cjs 在临时目录离线生成。测试文件仅从已装系统的对应源码包读取，QA 目录中的 main.cjs 链接到真实安装文件。

- 桌面路径通过 GIO 调用已安装 desktop，通过 AppLaunchContext 的 launched 信号绑定子进程。若出现超时，只记录固定诊断项，独立启动对照不能替代桌面验收。分别测首次打开、同资料重开、打开临时校准 WAV、重开后读回曲库。记录进程参数是否被重写，核对 GIO 启动 PID、当前进程所属用户和会话、内核报告的运行程序 inode、曲库文件、X11 窗口标题、类名和实际绘制、渲染进程 NoNewPrivs 和 Seccomp、正常关闭及退出码。首次指登录后的首次启动，系统缓存保留。CPU 为约一秒观测，单位 0.1 个百分点；PSS 为可读取的进程之和，partial_pss 标示不完整。只测独立软件输出的左右校准信号，未验证物理声卡。
- 两个随包 Electron 探针另用空目录，分别核对 24 个本地步骤和 39 个多来源步骤，均使用静音合成校准音。Jellyfin 协议对端、账户、授权弹框回应均为模拟，证书仅由该探针进程临时信任。这里不验证真实平台、实体用户授权或第三方音乐。
- 每档产物名为 `ming27-installed-listening-2048` 或 `ming27-installed-listening-4096`，仅含 `report.json` 和通过场景的 `verified-*.png`。图片取自应用页面，重编码清除元数据。查失败先读 stage、failure_reason、results.failures 及两个场景的 next_step。不能用单档或部分步骤推断整体通过。

本地合同测试可运行 `python3 -B -m unittest discover -s tests -p test_listening_vm27.py -v`。只有离线 KVM 工作流可提供装机证据。

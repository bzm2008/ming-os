# 27.0.1 → 27.0.2 私有签名 A/B 验收

仅供同一 GitHub 托管 Linux 构建作业内调用。固定分支为 codex/ming-os-27-0-2，候选应为此次 GITHUB_SHA 和 GITHUB_RUN_ID 直接生成的 release-candidate。需要可用 KVM、独占的 4 GiB 来宾内存、足够的临时盘空间（建议另留 24 GiB 以上）。使用 restart2702 的 QEMU、OVMF、guestfs、Pillow、Tesseract 中英文及可用宿主内核，另需 xorriso 和 jq。建议按下列步骤编排。

1. 在构建前可用 /usr/bin/python3 -IB tools/qa/signedab2702/probe.py --preflight 检查三个共享用户数据写入模块与已发行旧版的摘要相同。此项依赖 Pillow。
2. 将新构建完整目录置于 $RUNNER_TEMP/media，包含 live.sha256、profile.json、build.json、live-efi.json、index-check.json、sources 与唯一的 ming-os-27.0.2-amd64.iso。
3. 仅给下载步骤传入 actions:read 的 GH_TOKEN，运行 bash tools/qa/signedab2702/fetch-old.sh 取回 52952548523 的 27.0.1 完整归档至 $RUNNER_TEMP/old2701。
4. 下一步骤不带令牌运行 bash tools/qa/signedab2702/check.sh。限时 2200 秒，CI 外拒绝运行。仅收集 $RUNNER_TEMP/signedab2702/report.json 与 session-*.png，勿上传临时目录、磁盘、串口或认证画面。

在无网 UEFI/KVM 中从空白 64 GiB qcow2 安装 27.0.1，使用实际首次密码设置和 LightDM 登录。首次安装观察到 OOBE 才允许继续。验证旧升级器字节及公钥，来宾在 /run 生成一次性 Minisign 私钥，签名即删。相同包必须先由原公钥拒绝，受损载荷必须被拒绝。仅对测试命令使用来宾私有挂载命名空间，临时只读绑定测试公钥，执行原版 ming-update offline-scan 与 offline-stage。没有写入或替换系统信任文件。

首次暂存后仅在停止的来宾 B 槽注入版本文件故障，实际健康检查触发自动回退 A。再次暂存相同已签名包并确认 B，创建第二份文档，使用安装的便签和 Dock 写入器修改状态，GRUB 单次返回 A，再启动已保存的 B。每次登录需 PAM 交互、桌面进程、应用用户态读回、OOBE 打开监测、事务状态、GRUB 与共享卷独立读回。B 的内核和 initrd 对照新 ISO。应用资料测试使用软件的读写接口，未通过应用窗口模拟编辑。

脚本退出 0 与 passed=true 只代表本次离线签名、A/B 和资料保全范围。offline_status_passed 单独报告旧 CLI 暂存状态查询。27.0.1 写暂存旁路记录的 jq 没有 -n，在标准输入关闭时可能生成空文件。只有直接观察到文件为空且 offline-status 明确报错才记为 EMPTY_RECORD，不判状态查询通过。无生产签名、联网更新、断电、Secure Boot、实体机或 OSTree 验收结论。

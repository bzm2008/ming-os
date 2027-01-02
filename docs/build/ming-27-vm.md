# Ming OS 27.0.0 · 测试介质与虚拟机验收

## 构建路径

27 的开发入口是 .github/workflows/ming-27-iso.yml。原 build_onion_os.sh 当前仍对应 26 系列，不能拿它的产物给 27 改名。新工作流通过 git archive 固定一个提交，在临时 Debian 13 容器构建 amd64 根文件系统。它只接受 Debian 公共源和受校验的运行时输入。基础包缓存与源码分离，每次组装均重新刷新 APT 索引与更新，重编译原生桌面，重做应用、引导和回执检查。

| 文件 | 验证内容 |
|---|---|
| build.json | source_commit、build_id、version、profile、release_eligible、iso_size、iso_sha256 |
| SHA256SUMS | 整份 ISO 的摘要，下载后在相同目录执行 sha256sum -c SHA256SUMS |
| packages.txt | squashfs 生成前的 dpkg 清单，按包名核对软件与版本 |
| boot.txt | El Torito 的 BIOS 与 UEFI 两个入口 |
| audit.json | 源码历史引用与目标系统软件包、登录会话分别统计。看 rootfs，不按源码命中数判定成品。 |

镜像为 27.0.0-alpha.1，profile 为 vm-test，release_eligible 固定为 false。构建只提供开发版，不创建 GitHub Release、R2 对象或签名更新清单。内置 OTA 公钥只用于验证，普通文件校验值不能替代正式签发。

## 验收路径

构建完成后调用 .github/workflows/ming-27-vm.yml，两个独立的 KVM 作业从同一构建物下载。每次运行前检查提交、文件大小与 SHA-256，建立仅一个全新 48 GiB qcow2 虚拟盘的无网客体，4 GiB 内存、4 个 vCPU，UEFI 单独复制 OVMF 变量文件。宿主系统没有磁盘直通，安装工具只在客体里工作。不要把验收脚本改为使用真实磁盘，也不要在已安装的用户会话运行交互测试。

1. 从实际 ISO 启动，检查 Ming Desktop 和安装方式页。
2. 核对空白盘容量及设备，使用常规 Calamares 分区、创建临时账户和摘要确认。密码仅存于测试进程内存，不上传密码页面。
3. 安装结束后关闭 Live 客体，移除光盘，用相同硬盘和固件冷启动。检查 QMP 介质记录中只剩 qcow2。
4. 登录，完成或跳过初次引导。打开我的存储与商店，检查重启、再次登录与正常关机。任一阶段失败不计通过。
5. 保存 BIOS、UEFI 各自的截图、构建回执、介质记录和测试结果。重放同一份旧构建物时，将 tools/vm27/candidate 设置为构建运行 ID 与完整源码提交，两者必须匹配。不得把旧构建验收记录归给新 ISO。

## 范围界限

单次虚拟机验收只认可对应镜像和覆盖路径。多盘、双系统、物理 Wi-Fi、老核显、打印机、真实升级到新槽和回滚均需额外独立结果。报告中心默认本地保存，服务器协议和生产部署复核前不发送。设计对照要求见 ../design/ming27/README.md。

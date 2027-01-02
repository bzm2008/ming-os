# Debian 13 商店条目验证

每组使用全新的 GitHub Actions `container: debian:13`（amd64、root），检出仓库时设置 `persist-credentials: false`。在仓库根目录执行一次，可按需拆成多个独立任务。

```bash
MING_APT_DISPOSABLE=1 bash tools/beta27/apt-check/run \
  libreoffice firefox-esr vlc obs-studio gimp inkscape git python3 steam-installer
```

每项输出 `/tmp/ming-apt-check/<包名>.json`。工作流应始终上传该目录。非可选项未通过时，跑完其余项目后返回非零。启动前未完成环境准备的条目保留 `setup_incomplete`。只在临时容器内运行，不挂载用户目录或登录会话。

- 用仓库内的 `DebianAptProvider` 查询精选目录、解析候选和读回安装版本。使用独立 APT 索引、Debian 归档密钥和 trixie、trixie-updates、trixie-security 源。缺少 CA 证书时先通过签名验证的 Debian main 引导安装证书。
- 先模拟依赖，再下载固定版本及依赖。APT 校验所有归档，测试另按签名索引核对目标包大小和 SHA-256，随后禁止联网补包。已是相同版本的组件记为 `already_installed`，不计作首次安装。Python 3 用于驱动测试，通常属于此类。
- 每项使用新建的普通用户和 HOME。图形应用独享 Xvfb、Openbox 与会话总线。仅当前台可见窗口符合应用类名、标题、尺寸、类型等条件且稳定至少 5 秒时记录 `main_window`。浏览器和图像编辑器使用合成的本地文件。VLC 明确禁用联网获取元数据，OBS 在检测到首次自动配置向导后用 Esc 取消。测试不代为同意许可，不登录。提示、开屏、弹窗和未确认窗口应根据 `launch.windows` 单独复核。Git、Python 只验证版本命令。
- Firefox ESR、Python 3 和商店保护项保留。只实际移除本轮新装且模拟计划仅涉及自身的白名单包，并读回状态。已有软件只模拟卸载。同组依赖保留到容器销毁。移除元包不证明所有子组件已移除。
- Steam 只检查候选和模拟依赖，保持原有体系结构配置，`passed` 为 `null`。不下载或安装 Steam 安装器、客户端或游戏。

本项验证不覆盖商店图形界面、Polkit、真实桌面入口或应用完整功能。离线契约测试可用 `python3 -IB tools/beta27/apt-check/test_apt_check.py` 单独运行。

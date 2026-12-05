# 铭 · 文件校验（0.1.0 试验版）

Debian 13 / Ming OS 的 GTK 3 SHA-256 校验工具。不联网、不修改原文件。

- 安装：用软件包安装器打开 `ming-checksum_0.1.0_all.deb`，或运行 `sudo apt install ./ming-checksum_0.1.0_all.deb`。
- 使用：从应用菜单打开「铭 · 文件校验」，选择或拖入待校验文件和清单；也可以粘贴来源提供的 64 位 SHA-256。校验时可取消，完成后可复制实际值。
- 卸载：`sudo apt remove ming-checksum`。应用不持久化用户配置。
- 安装需要权限，正常运行无需管理员权限。哈希一致不等于来源可信；应使用从可信渠道获取的校验值。

## 构建和云端复验

`python3 -m unittest -v test_core.py`；`desktop-file-validate ming-checksum.desktop`；`sh build-deb.sh`。有图形会话时运行 `/usr/bin/python3 test_gui.py`。清单支持原始值、GNU 和 BSD 常见格式，限定 UTF-8、最大 1 MiB。

## Ming OS 真机或虚拟机验收

1. 安装后从应用抽屉启动，确认中文名称和图标正常。
2. 分别从 Ming Files 和 Thunar 拖入真实 ISO 与清单；也试粘贴 SHA-256。
3. 用可信发布源提供的哈希验证通过，再用不同的值验证失败。测试取消和重试。
4. 在低分辨率、旧电脑和中文输入环境核对操作；卸载后确认菜单入口移除，原文件未动。

# 虚拟机缺陷修复：BIOS 乱码 + udisks2 失败

## 背景

首次完整构建的 ISO 在虚拟机验证时发现两个缺陷：

### 缺陷 1：BIOS 启动菜单中文乱码

**现象**：`é>æè!/ç®å½å Ming OS` 这类乱码，80×25 文本模式
**原因推测**：isolinux/GRUB 编码问题，Ming 主题的 vesamenu 未生效

### 缺陷 2：udisks2.service 启动失败

**现象**：`[FAILED] Failed to start udisks2.service - Disk Manager.`
**影响**：文件管理器无法挂载/卸载外部存储

## 你的任务

**修复这两个缺陷**

### 1. BIOS 菜单乱码

**检查文件**：
- `isolinux/isolinux.cfg` 编码
- `boot/grub/*.cfg` 编码
- vesamenu.c32 配置

**修复方向**：
- 确保 vesamenu 图形菜单生效
- 或提供 ASCII 英文备选

### 2. udisks2 启动失败

**检查**：
- systemd 单元依赖
- polkit 规则
- 相关日志（需要在构建环境查看）

**修复方向**：
- 补齐依赖
- 修复 polkit 配置
- 或在 Live 环境明确禁用

## 约束

- ✅ 可以修改 `boot/`、`isolinux/`、`grub/` 配置
- ✅ 可以修改 `modules/` 构建脚本
- ❌ 不要破坏 UEFI 启动
- ❌ 不要影响安装器

## 交付标准

1. 两个缺陷的根因分析
2. 具体改了哪些文件
3. 验证方法

**时间目标：2 小时完成**

# Ming Store 应用商店功能补强

## 背景

子代理发现 Ming Store **已有完整实现**：
- `assets/ming-store.py`（UI 层）
- `assets/ming-store-core.py`（核心逻辑）
- `assets/ming-wine-installer.py`（Wine 安装器）
- `assets/ming-store-catalog/` 多个 provider 配置

**测试覆盖**：
- `test_spark_store_provider.py`
- `test_ming_store_wine.py`
- `test_ming_store_core.py`
- `test_ming_store_integration.py`

## 你的任务

**检查并补强现有实现**：

### 1. 核对 50 软件清单

参考 `/Users/mac/ming-os/docs/handoff/COMPLETE_DEVELOPMENT_GUIDE.md` 的清单：

**社交（8）**：微信、QQ、钉钉、企业微信、飞书、腾讯会议、Zoom、Telegram
**办公（10）**：WPS Office、LibreOffice、福昕阅读器、网易有道词典等
**浏览器（5）**：Chrome、Edge、Firefox、360 安全浏览器、QQ 浏览器
**开发（8）**：VS Code、JetBrains Toolbox、Xshell、Navicat 等
**影音（7）**：网易云音乐、QQ 音乐、爱奇艺、腾讯视频、哔哩哔哩、VLC、MPV
**工具（8）**：百度网盘、迅雷、7-Zip、Everything、Notepad++等
**游戏（2）**：Steam、WeGame
**设计（2）**：GIMP、Inkscape

**检查**：
- `assets/ming-store-catalog/` 是否包含这 50 个软件？
- 缺失的需要补充到对应的 provider 配置

### 2. Wine 集成验证

**检查**：
- 微信/QQ 是否配置了 deepin-wine？
- Wine 应用是否有独立前缀？
- 「已测试的 Windows 程序」分类是否存在？

### 3. 测试验收

运行现有测试：
```bash
cd ~/ming-os
python3 -m pytest tests/test_ming_store_*.py -v
```

全部通过后，说明哪些测试通过、哪些功能已就绪。

## 交付标准

1. 50 软件清单的覆盖情况（已有 X 个，缺 Y 个）
2. 缺失软件的补充（更新 catalog 配置）
3. Wine 集成的验证结果
4. 测试通过情况

**时间目标：2 小时完成**

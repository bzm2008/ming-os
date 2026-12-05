# 「清岚」Firefox 标签栏预览

这是可选的 Firefox ESR 140 外观，不是替换 Firefox，也不是发布版默认设置。只配置一次测试用个人配置：

1. 切换到一个新的 Firefox 测试配置，使用浅色系统环境和内置浅色或系统主题。用 `about:support` 打开该测试配置目录，退出该 Firefox。
2. 将同目录 `chrome/userChrome.css` 安装到此测试配置下的 `chrome/` 文件夹。若已有同名文件，请不要覆盖。
3. 在此测试配置启用 `toolkit.legacyUserProfileCustomizations.stylesheets` 并重启。不需降低扩展签名检查。
4. 恢复只需移除这一测试文件或关掉本次启用的首选项。Firefox 更新后应重新截图回归，Mozilla 不正式支持这类自定义浏览器外观。

Firefox 原有标签拖拽、固定、关闭、Ctrl+Tab、标签溢出以及地址栏安全指示不变。深色与高对比模式保留 Firefox 默认标签皮肤。AI 侧栏使用独立 XPI。

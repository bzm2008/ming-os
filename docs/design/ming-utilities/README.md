# Ming OS 小应用 OpenDesign 组件稿

打开 `utility-preview.html` 查看离线组件稿。它不运行计算、文件访问或设备操作；实际交互和主题由 GTK4 应用承担。GTK 实现沿用这一组颜色和信息层级，并尊重系统的深色和对比度设置。

使用 OpenDesign 官方固定提交 [de4359c6](https://github.com/nexu-io/open-design/tree/de4359c6ee6b4f36f9585b7d6c146e26ccb7f2bf) 的项目清单验证器和 HTML 资源内联器。导出可由以下命令在开发机复现（不需 OpenDesign 后台、Electron 或任何账号）：

```sh
node --experimental-transform-types docs/design/ming-utilities/export-open-design.mjs /path/to/pinned/open-design
```

## 用户入口
- 应用抽屉搜索「铭算计算器」。Enter 计算，Esc 清除，Backspace 擦除输入。科学与专业功能使用应用内的 GNOME 计算器入口；未安装铭算时保留旧启动器。
- 从 Dock 或 Super+E 打开「Ming 文件」。行列表、路径、快捷位置与空态更加清楚；搜索需主动提交，现有打开、废纸篓、挂载和远程位置处理保持原有规则。

## 验证建议
在最小支持窗口和深色/高对比度主题下核对可达按钮、焦点、无匹配状态、目录权限错误。对计算器分别核对键盘、按钮、异常、长表达式和专业入口；对文件管理在临时目录测试新建、复制、移动、取消、废纸篓以及返回。桌面的性能和真实 4 GiB 整机验收另做，不以组件稿代替。

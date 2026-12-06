# OpenDesign 设计来源与复现

本目录的设计系统由 Ming OS 自己编写，采用 [OpenDesign](https://github.com/nexu-io/open-design) 官方系统包结构（`DESIGN.md`、令牌表、组件样例、`od-design-system-project/v1` 清单）。GTK CSS 是这套令牌的原生实现，截图与录屏功能不在 HTML 中运行。

开发期实际使用了官方仓库提交 [de4359c6](https://github.com/nexu-io/open-design/tree/de4359c6ee6b4f36f9585b7d6c146e26ccb7f2bf) 上的清单校验器和 HTML 资源内联导出器：

```sh
git clone https://github.com/nexu-io/open-design.git open-design
git -C open-design checkout de4359c6ee6b4f36f9585b7d6c146e26ccb7f2bf
node --experimental-transform-types apps/ming-recorder/design/export-open-design.mjs open-design
```

`recorder-preview.html` 是实际内联导出的单文件设计稿，内容不接设备、没有脚本，也不需要网络资源。没有运行 OpenDesign 设计代理、守护进程或 Electron，也没有把它们加入软件或系统镜像依赖。

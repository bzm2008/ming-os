# Papyrus · 纸间工作室（创作首页验证版）

在现有 Papyrus 的「创作工作台…」入口打开，原文字、表格、演示与 PDF 编辑器仍在。也可从本目录执行：

```sh
python3 serve.py --samples
```

`--samples` 只用于耐久化测试样稿；日常首次启动不自动创建样稿。页面运行在临时本机回环地址。编辑和复用保存在同一用户的创作库；当前没有同步或共享功能。真实 AI 请求复用 Ming OS 的 Scallion 系统服务：消息由用户主动发送，默认不附文档。勾选后只附当前设计的标题、文案和配色。AI 回复与待确认建议分开；未确认前不写项目。不把账户令牌交给页面，也不执行模型生成的 HTML 或命令。

## 两种编辑能力如何接合

- 设计项目保留可编辑属性：标题、副标题、配色、图形大小和位置；视频原型另有镜头缩放强度。不是完整的图层或时间线编辑器。
- 办公项目仍走原办公引擎。创作台的演示项目可导出文字框和形状仍可编辑的 PPTX 样张，而不是把整页贴成位图。导出是交接，不是双向无损同步。
- 素材库保存可编辑设计快照，复用时生成独立副本。HTML/SVG/PDF/PNG 是设计版面输出；MP4 是 4 秒的动态封面样张，不是通用视频生成。
- 铭荼经过原有本地命令入口调用 `design-list`、`design-get`、`design-create`、`design-revise`、`design-asset`、`design-reuse` 和 `design-export`。导出返回用户私有库内的版本化文件路径；创建、复用和导出不需要把令牌交给铭荼。
- 设计台的右侧助手已经是对话输入而不是操作下拉框。原办公编辑器的插件尚未换成同一对话，Scallion 在真实登录会话里的端到端联调未验收。

## OpenDesign 使用范围

参照 [OpenDesign 官方工程](https://github.com/nexu-io/open-design) 的设计系统与 HTML 源文件设计，已用官方工程 `de4359c6ee6b4f36f9585b7d6c146e26ccb7f2bf` 的 HTML 内联模块导出离线首页静态稿，并用同一提交中的真实 `DESIGN.md` 测试配色导入。Papyrus 自己制作首页排版和模板；不把这说成 OpenDesign 的 AI 已经替 Papyrus 完成生成。

可选 `python3 serve.py --open-design http://127.0.0.1:7456` 连接本地 OpenDesign 设计系统目录（只读），使用明确指定的回环地址并拒绝重定向。当前阶段不启动外部 Agent、不全量迁移上游引擎或执行上游项目内的脚本。原型只读取主色与强调色，不宣称同步所有品牌令牌。

## 我的建议

先验收「品牌套件 → 一张活动图／演示封面 → 直接编辑 → 存素材 → 铭荼复用」一条完整链路，再扩图层、时间线和文档内对话。底层各自保留编辑模型，统一项目入口、素材标识和对话；不要做将所有 HTML 强转为 Office 形状的无损承诺。

## 回归

```sh
python3 -m unittest -v test_studio
PAPYRUS_TEST_CHROMIUM=/path/to/chrome-headless-shell python3 test_ui.py /path/to/output-folder
node --experimental-transform-types open-design-home-export.mjs /path/to/verified-open-design-checkout /path/to/home-snapshot.html /path/to/offline.html
```

PNG/PDF 需要 Inkscape；MP4 还需要 FFmpeg；PPTX 使用工作台已有的 python-pptx。浏览器回归使用隔离的临时素材库与模拟模型，不计费。

## 首页办公入口与历史

首页的「新建办公文档」直接显示文字（Word）、表格（Excel）、演示（PPT）和 PDF。下方的「演示设计」只创建可导出 PPTX 的设计项目，两者不混。创建生成独立工作副本；从「项目与文档 → 办公文档」重开保留原工作副本，不覆盖已保存的手动改动。

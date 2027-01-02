# 常用中文桌面软件第二批官方发布源核查

2026-12-29 私下静态来源研究。以实际办公、学习、开发、个人资料、文件协作、创作和无障碍任务选型。没有使用下载量或项目星标来构造流行度排名，不把这些软件描述成全部国产厂商产品。

## 结果

- 审阅 46 个独立项目，取得 92 个官方稳定 release 标签下的固定资产记录。每条包含 release_id、tag、asset_id、精确 filename、byte count、SHA256、原始发布页与 API。45 个项目取得两版准确源码许可文本哈希；其中自定义授权和历史包架构仍分项保留。
- 核对 C04 既有目录、当前 release 源码 commit、已有 17 款国内应用审查、先前生产力/厂商目录、Flatpak 审查清单、188款仓库候选历史及 Spark 12 类公开库存 999 项。18个项目已有已知品牌匹配，单列作为官方渠道改善；28个尚未在已审库存匹配到身份，仍需实际 DEB/AppImage 与统一 DEP-11 包身份核查。
- 28 个非已知重复身份中，19 个是继续静态与隔离运行审查的候选（15 个 DEB、4 个 AppImage），另 9 个有明确的许可、中文界面或安全待决条件。没有下载完整程序、运行、安装、登录、注册、激活或联网 AI 模型，也没有新增合格软件计数。

[community-candidates.json](community-candidates.json) 包含每个项目的精确元数据、项目来源、中文/拼音搜索词、实际用途、原始源码许可证摘要、已有品牌匹配及限制。名称中的中文场景词用于搜索，不冒充项目官方译名。源代码许可证摘要不能直接清除整个二进制包中所有第三方许可义务。

## 非已知重复的优先静态候选

| 应用 | 场景 | 依据和范围 |
| --- | --- | --- |
| NoteGen | 本地记录与 Markdown 笔记 | GPL-3.0 两版 DEB，实际 tag 有 messages/zh.json。普通笔记离线，不使用外部 AI。 |
| eSearch | 合成截图、本地 OCR | GPL-3.0 两版 DEB，官方明确中文支持。屏幕捕获与剪贴板边界必须另验。 |
| AppFlowy | 个人任务、文档和工作区 | AGPL-3.0 两版 DEB，当前 tag 源码有 zh-CN/zh-TW。仅本地合成工作区，不触碰云账户。 |
| Super Productivity | 待办、番茄钟、时间记录 | MIT 两版 DEB，当前 tag 真实 zh/zh-tw 资源；官方明确离线、不需账户。 |
| Xournal++ | 学生手写、PDF 批注 | 官方 Debian trixie x64 两版约3MB；GPL-2.0 仓库声明及两tag GPLv2 文本证据已记录，tag License API 原 NOASSERTION 仍保留。 |
| InkNote | 轻量中文 Markdown | MIT 两版约10MB DEB；官方明确简中界面，本地写作。属于新兴项目，实际采用规模未核实。 |

## 条件静态候选

| 应用 | 使用范围及限制 |
| --- | --- |
| Folo | 两版带真实简繁中文 locale 的桌面 DEB，正常公开或自建 RSS 源。账号及AI翻译不自动接入。 |
| NextAI Translator | 两版 AMD64 DEB，简繁中文资源；官方说明翻译需获准 API key。仅合成文本和合法授权服务商另验。 |
| DeepChat | 两版 AMD64 DEB，Apache-2.0 与 zh-CN 等资源。约387MB，低配性能、模型及MCP工具边界待验。 |
| Jitsi Meet Desktop | 两版 AMD64 DEB、Apache-2.0 与 zh-CN。仅隔离授权会议服务，不触碰公开会议、真人账号或设备隐私。 |
| NoteBoard | 中文文档、本地文本和资料整理。两版 AGPL-3.0 DEB；新兴项目，先验证文件保真与实际UI。 |
| WJ Markdown Editor | 官方文档明确中英文界面切换，两版 MIT DEB；核心本地文本编辑。 |
| Handy | 两版小型 MIT DEB，zh/zh-TW源码，厂商离线语音模型文档支持中文；模型须另按许可获取。只测试合成语音和主动授权麦克风。 |
| Vibe | 两版 MIT DEB、当前zh-CN locale；本地音视频合成语音转写与SRT导出，不启用向Claude发送转写的可选摘要。 |
| ReadMD | 两版 MIT DEB，中文官网明确本地Markdown/Office/PDF转换，免云账号核心阅读。新兴产品待实测文档回读、中文输入和错误恢复。 |

## 非已知重复的 AppImage 候选

VNote（Qt 笔记文件及文档）、Saber（手写课堂笔记）、Seafile（中国厂商原生桌面同步客户端）、MPC-QT（本地视频播放和字幕）。均有两版官方稳定 x64 资产及精确摘要、源许可文本。MPC-QT 当前源码含 zh_CN Qt 翻译；只采用本地合成或用户授权视频，不请求受保护媒体。Seafile 只用隔离授权服务器及合成文件，不接真实云盘。

这些资产是**正常 FUSE 和运行安全待实测的便携候选**，并非已证明在 Ming OS 启动。检查真实ELF架构、AppRun、签名文件与完整字节、壳权限、相关沙盒、用户数据边界与可更新性。禁止关闭 Chromium renderer sandbox、改变用户内核防护或引入自动提权来通过测试。

## 暂缓和已知重复

非重复的九项暂缓：

- Anytype 的 Any Source Available License 1.0 有非商业/允许网络范围限制；LobeHub 社区许可对衍生发行增加商业许可条件；5ire 是修改 Apache 2.0 的社区/商业授权；AFFiNE 仓库按目录分配MIT和其他许可。必须按原发布对象和用户授权审查完整条款，不能将其称为普通开源可自由商业再分发。
- Beekeeper Studio 两个tag发布源码 launcher-script.sh hash 均为 8c7a2de930380fe602c1ef6c20c0f11c9b55b5f5918ad8bd980c151d6a75a375，实际含 --no-sandbox；维护者也公开说明Linux launcher使用禁沙盒参数，暂停直装候选。
- Logseq 旧版官方问题记录存在 sandbox 启动问题。当前2.0.x尚未实测，不能启用禁沙盒变通。
- Bruno 官方有中文README，但v4.4.0实际应用i18n翻译目录只列en.json；Notesnook 当前intl locale目录未见中文，均暂不纳入本批中文界面推荐。
- MD Reader 当前 GPL-3.0 源码存在；前一 v1.0.8 tag 根目录公开API未列LICENSE/COPYING且精确tag许可证API未返回文本，不能把新版本许可向前推定。

既有匹配18项：Readest、Gopeed、Electerm、Koodo Reader、Trilium Notes、Joplin、LocalSend、QtScrcpy、Tabby、LosslessCut、Shotcut、CopyQ、OpenComic、DBeaver CE、Cryptomator、darktable、MQTTX、SourceGit。

这里保留诸渠道的精确元数据供改进或独立诊断，均不重复计为新增。LosslessCut 官方建议的禁沙盒变通不能采用；Shotcut 前一官方 release tag 还包含不同 hotfix 版本资产，必须先核定紧邻真实软件版本；Joplin 通用 Linux DEB 文件名未显式确认AMD64；CopyQ 已知全局剪贴板隐私风险，需验证敏感内容排除和真实清空。SourceGit 官方仓库已迁移到 sourcegit-org/sourcegit，使用当前canonical地址；Spark已有2026.24，故两版新官方路径只是渠道改善。

## 复现

在独立工作树中运行，只有 GitHub CLI 官方公共元数据、官方 tag 的许可证文件、项目README和已知公开 Spark 目录的有限读取；无程序二进制下载。环境中已有正常授权的 GitHub CLI，仅用其公共API能力，不读取或打印凭据。现有成功记录可用 --retry-existing 保留并重试缺失项；如需新的日期快照则使用不带该选项的调用重新审查全部清单。

    python3 -IB tools/qa/daily27/community-discover.py --live-repo ../ming-27-release --prior-catalog-review ../release27/catalog-20h56.json

每个当前与前一正式 desktop release 必须同时满足非draft、非预发行、真实已上传、固定路径、AMD64资产名字/上游架构证据、精确 release ID/asset ID/filename/length/SHA256。找不到当前或前一稳定版时保留未证实，不跳过缺失版拼接两版；模板化版本路径只能匹配已读取的真实 API 资产名。对包含相似名称、不同架构或多个系列的项目要单独判明适用渠道。

后续静态CI验证真实完整包、许可及维护脚本和启动安全；真实VM核验下载、安装、启动、本地功能、升级、数据完整性与卸载才可成为合格渠道。不得复制或镜像未经许可的第三方安装包、账号、真实私密文件或媒体；不以项目热度、窗口存在、元数据成功或普通工具栏的显示代替完整使用验收。

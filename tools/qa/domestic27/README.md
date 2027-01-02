# Ming OS 27 国内软件官方渠道审核

本目录是独立、可复查的厂商发行渠道候选清单。它不修改 Ming Store
产品目录，不安装软件，不发布或镜像厂商文件。正式集成前由主线程
选择合适的实际 VM 生命周期验证和安全审查。

## 候选范围

2026-12-29 从 17 个发布者官方 GitHub Releases 项目中读回
34 个不同的正式发布资产。均固定为 amd64、前一正式版本和当前正式版本、
资产 ID、准确 URL、大小及 GitHub API 公布的完整 SHA256。初期人工审核
覆盖 C04 静态目录（含 featured 中的占位品牌）和 Spark 12 个分类当前
呈现目录 999 条；其中 8 个为候选新品牌、9 个为既有 Spark 品牌补强官方来源。
DEP-11 动态目录需使用现有签名 CI 基线按实际包标识去重。这个清单没有
得出“中国下载排行”或实际装机成功的结论。

- 首批小型 DEB：SwitchHosts、Tiny RDM，其中 Tiny RDM 采用 WebKitGTK 4.1
  专用 Debian 资产；Reqable 是厂商协议软件，先审核包元数据，运行前必须由
  用户自行接受协议。其次验证 Rubick、PicGo、Thoughts、Yank Note、OpenList Desktop。
- 独立 AppImage：Another Redis Desktop Manager、Bambu Studio、OrcaSlicer、Creality Print。
  三个切片应用分别由独立发行项目发布，验证仅使用自建本地模型，不连实体打印机或账户。
- 其他正式 DEB：Motrix、MarkText、draw.io Desktop、Cherry Studio、RustDesk。
  不使用真实远控目标、第三方数据、收费模型、未授权音乐/媒体或外部插件。

同一软件的不同架构、版本、AppImage 与 DEB 没有被重复计数。8 个新品牌
仍需实际动态目录复核；9 个已有 Spark 呈现入口只计来源、安装和更新的补强，
不能加入新增品牌数量。下载计数来自 Spark 自己的公开呈现页面，仅供来源去重核对。
实际包验收还须确认桌面入口、软件主体、用户数据、安装卸载与已有系统回归。
不能以链接、元数据、已下载字节或可见窗口当作完整功能通过。

每个开源项目的两份版本对应源许可文本 URL 和 SHA256 来自对应官方 tag。
它们是证据指针，尚不构成全部二进制第三方许可与商标许可审查。只允许直接从
发布者下载原始文件；不缓存分发、不重新打包、不预装。Reqable 官方
[下载页](https://reqable.com/download/) 指向同一 GitHub release 归档，
[协议](https://reqable.com/policy/)要求用户自行接受，禁止未经授权重新发布、
修改/破解或截获第三方数据。思绪源仓库 MIT 许可文本不能证明桌面产品各组件
适用同一许可，必须继续读取实际产品条款。

## 只读审查

```sh
python3 tools/qa/domestic27/audit.py
python3 tools/qa/domestic27/audit.py --apps switchhosts tiny-rdm rubick --output /tmp/domestic-metadata.json
```

第一条仅校验本地 manifest 并列出分批预计下载量，不发网络请求。
第二条从官方 API 按固定 tag 回读每项资产 ID、大小、SHA256 与发布时间，
同时重新获取版本化源许可文本并验证哈希。无包下载、无安装及运行。
遇到新版本、资产撤回或哈希变化必须失败并重新人工审查。

## 官方原包只读 CI 验证

在 unprivileged Linux GitHub-hosted `bzm2008/ming-os` worker 上，预先准备
`dpkg` 和 `squashfs-tools`，用小批量执行：

```sh
python3 tools/qa/domestic27/audit.py --apps switchhosts tiny-rdm rubick --download --output domestic-pilot.json
```

后续独立 shards 可依次选定其他 IDs；全 34 个资产累计约 3.70 GB，
不应在空间紧张的 Mac 上测试。每个包通过固定 HTTPS 源获取，
仅接受 GitHub 官方资产 CDN 重定向，限制体积、传输时间并流式 SHA256。
正式下载前核对官方 API 的独立摘要。GitHub HTTPS Release API digest
并不是维护者 Minisign/GPG 签名，本任务不宣称作者签名已通过。
仅检查 Debian 包控制字段、可见桌面入口，或 AppImage ELF/x86-64、
type-2/SquashFS 与可读桌面入口（不执行 AppImage runtime）。同一应用
两版的 DEB 包名相符且严格递增，两个版本的桌面 ID 必须有交集。
原包只存单个临时文件，验证后自动清理；只上传 JSON 证据。
可传入 `--baseline` 指定现有 `catalog-release27/dynamic.py` 生成的签名
Debian DEP-11 包清单。实际包名不符合人工 aliases 时结果记录给主线程复核。

结果分别记录官方元数据、实际下载、包/桌面入口、基线去重，以及独立的
安装、运行、实际升级、发布者签名布尔状态。此脚本永远不会把后四项
标成通过；VM 必须用真正的 Ming Store 入口完成旧版本安装、启动、本地
功能、更新至新版、确认原用户资料保全，再卸载。遇到未确认协议、运行时或
依赖缺失、无主窗口、非同一包身份、更新错误均留证，并停止对应产品集成。

## 已发现但暂不纳入双版本清单

- [飞书](https://www.feishu.cn/download) 和 [钉钉](https://www.dingtalk.com/download)
  官方网页均列 Linux；已经有 C04 入口及 Spark 记录。动态官方下载页尚缺清晰
  可固定的两版公开包地址与独立校验值。
- [Apifox](https://docs.apifox.com/download) 官方明确列出 Linux DEB 和 AppImage，
  Spark 原有品牌。需要取得正式版本化具体地址及公开认证摘要。
- [HBuilderX](https://www.dcloud.io/hbuilderx.html) 首页挂牌 Linux x64 tar.gz，
  但[官方 Linux 文档](https://hx.dcloud.net.cn/Tutorial/install/linux-cli)明确说明
  当前公开 CLI 并非图形编辑器。历史版本通过厂商指向的网盘取得。Spark 现有
  Wine 项目不等同原生 GUI。先确认正式图形 Linux 版本，CLI 不计桌面软件。
- SiYuan、AFFiNE 当前读回各只有一套可用正式双格式发布，未确认第二版。
  Logseq 官方近期发布备注仍标注 Beta Testing，不因 API 的 prerelease 字段
  为 false 而纳入稳定产品。
- Pot 与 SunnyCapturer 读到的官方 GitHub Release 资产没有 SHA256 digest，
  在批准可信独立摘要前暂缓。Chatbox 与 Umi-OCR 当前未取得合适的两个
  原生 DEB/AppImage 稳定资产。没有用 Spark 分发件替代厂商原包。

### 高价值专有厂商原包补充线索

见 `vendor-review.json`。ToDesk 公共 Linux 下载页同时公开两个版本的
通用 Debian amd64 原包，分别取得 200 HEAD 和 119875128/120383888
字节，尚无发布者 SHA256、签名、包内身份或实际运行证据；原网页中同版本
统信、麒麟、方德包不能代替通用 Debian。待取得可信固定摘要后才进入
隔离 VM 下载、实际装机/更新审核，必须屏蔽公网远控连接。
WPS 个人版 12.1.2.30327 官网给出版本化 DEB 直链，但本次 HEAD 返回 403，
不尝试规避。Apifox 官方文档中的 latest DEB zip HEAD 返回 200 和大小，
不是准确版本化 DEB 本身，也没有独立 SHA256。三个产品全部已存在 C04
或 Spark，不能算品牌新增，不能将公开网页和 HEAD 的成功计作可用安装。

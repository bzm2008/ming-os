# 听岚音乐 · 服务接入与交付边界

本次审查面向 Ming OS 27.0.0 的内部候选，日期为 2026 年 12 月 29 日。发行测试只使用本地生成的无旋律信号、合成曲目信息与临时测试身份。

## 已实现的来源

听岚沿用 [CoCo Music 0.1.8 的固定源码](https://github.com/markcxx/CoCoMusic/tree/18f06f6e08b9864671a5958eaf37c19629e45caa) 和 GPL-3.0-only。用户可明确选择本地目录，导入仅引用已入库本地文件的 M3U，或通过 Quick Connect 授权访问自己的 Jellyfin 音乐库。客户端对选中来源联合检索，可混合排队、收藏、整理歌单和撤销。会话凭据只留在主进程内存中，不进入歌单、查询历史或分发镜像。无服务时仍保留本地播放。

[真实服务互操作试验](https://github.com/bzm2008/ming-os/actions/runs/52549012018) 使用固定版本 Jellyfin 10.11.5。客户端与服务器共用无外网路由的回环网络，连接使用本次测试的 HTTPS 信任材料。成功完成 26 个步骤，包括真实普通用户配对、两段读取校准 WAV、撤销后拒绝、删除设备后的 401、重新配对和退出。重定向和传输故障由隔离代理注入。此项使用正式 Node 适配器，电子桌面界面在另外的合成环境中验证。[配对接口](https://github.com/jellyfin/jellyfin/blob/v10.11.5/Jellyfin.Api/Controllers/QuickConnectController.cs)和[音频控制器](https://github.com/jellyfin/jellyfin/blob/v10.11.5/Jellyfin.Api/Controllers/AudioController.cs)是复核依据。

## 三家在线平台

| 平台 | 本版处理 | 启用原生接入前须补齐的依据 |
| --- | --- | --- |
| 网易云音乐 | 打开官网或官方个人工具说明。未集成第三方登录、平台检索、曲目地址和在线播放。 | [个人 FAQ](https://developer.music.163.com/st/developer/document?docId=3b75ab8e475d41ca93d91ebd4dfd383f)和[官方 CLI 指南](https://developer.music.163.com/st/developer/document?docId=2327e302009c437eb02af48f63d6e514)区分了个人使用官方命令行工具和厂商接入。个人可在 Linux 使用官方工具，须自行完成入驻、配置和登录。个人入口无法证明项目可在公开发行的 Linux 客户端中代用户调用平台 API 或共享密钥。项目须另行核实[厂商入驻](https://developer.music.163.com/st/developer/document?docId=4313d6b51e6f42e0824a3c56a628a785)、[应用授权](https://developer.music.163.com/st/developer/document?docId=dedbcbb56c434e40aafcbc416901774c)和[数据验收与上线](https://developer.music.163.com/st/developer/document?docId=4edf1dd9ff644031820598306ca51197)。 |
| QQ 音乐 | 仅提供官方访问入口，客户端安装和音乐服务分别验收。 | 依照[腾讯音乐服务协议](https://www.tencentmusic.com/zh-cn/protocol.html)核对客户端授权、会员、数据及分发范围。[设备方案](https://cloud.tencent.com.cn/document/product/1081/67456)与[合作方 QPlay 示例](https://github.com/tencentmusic/QQMusic_Innovation_QPlay_OpenAPI_Demo/tree/partner)未证明本项目具有适用于 Linux 桌面的合作资格。 |
| 酷狗音乐 | 仅提供官网入口。 | [曲库开放计划](https://www.kugou.com/musiclibrary_openplan/?from=pcweb)列示的平台、计费与署名条件需分别核实。尚未取得适用于本项目的 Linux 桌面授权。 |

已读取网易云[官方公开文档目录](https://developer.music.163.com/api/openplatform/developer/api/doc/category)。本次原始响应 SHA-256 为 `b221270f02d3f36d5202b992a241c05dfe034a1ee83e129e945285bb1707ee68`。另见[网易官方工具说明](https://github.com/NetEase/skills)。同名的非官方软件不能代替官方工具。本轮没有安装该工具、申请平台接入、签约、获取私人密钥或播放任何外部音乐。

2026 年 12 月 30 日补充复核：[腾讯连连音乐服务文档](https://cloud.tencent.com.cn/document/product/1081/67456)描述的是物联网设备与 H5 面板；[酷狗曲库开放计划](https://www.kugou.com/musiclibrary_openplan/?from=pcweb)公开的播放组件适用于 Android 和 iOS，并要求计费及署名。两者均不是 Ming OS 桌面授权凭证。网易云的个人工具与正式发行的应用是不同场景，不能共用个人凭据。现有个人 Jellyfin 适配器不调用这些平台，也不读取浏览器会话。没有桌面分发、检索与播放的正式许可及文档前，保留链接而不新增商业适配器。

## 后续授权验收

每个正式来源分别记录可使用的账户类型、允许的系统与地区、检索权限、播放权限、逐项撤权和数据用途。令牌按厂商、账户和用途隔离，退出、换号或撤回时中止在途请求，清除缓存和过期队列能力。Ming 登录不代替厂商授权。若服务拒绝、授权过期或超出权益，只说明原因和官方处理入口，不替换曲源。上线前须确认条款、版权、配额、告知和数据上报义务，并分别用获授权的测试身份和素材验收。不得将个人凭据、供应商材料或未授权媒体封装到 ISO。

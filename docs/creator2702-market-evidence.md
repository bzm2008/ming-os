# Ming OS 27.0.2 创作、影音和学习软件候选

基线是 27.0.1 源码 `5669ed59e2f33d0004cc076e3dfb1892e824be9c`，Ming OS amd64。此次单独候选不修改正式镜像、部门以外的目录条目、APT 源和系统架构，不预装第三方应用。

## 新增策划入口

| 应用 | 类型 | 适合的使用场景 | 官方来源及边界 |
|---|---|---|---|
| Kdenlive | Debian main 官方来源，待验证 | 本地多轨视频剪辑，非线性项目 | [Debian trixie 软件包](https://packages.debian.org/trixie/kdenlive)，[组件版权](https://metadata.ftp-master.debian.org/changelogs/main/k/kdenlive/kdenlive_24.12.3-2+deb13u1_copyright)。不预装、不保证显卡或 2 GB 老机器能处理复杂项目。 |
| LibreCAD | Debian main 签名 APT | 编辑二维工程图和 DXF | [Debian trixie 软件包](https://packages.debian.org/trixie/librecad)，[组件版权](https://metadata.ftp-master.debian.org/changelogs/main/libr/librecad/librecad_2.2.0.2-1_copyright)。不是中望 CAD，不承诺 DWG 兼容。 |
| Thonny | Debian main 签名 APT | Python 入门、代码运行和步进调试 | [Debian trixie 软件包](https://packages.debian.org/trixie/thonny)是架构无关的 DEB，在本轮 amd64 范围使用。主程序 MIT/Expat，个别图像 EPL-1。 |
| 嘉立创 EDA 专业版 | 官方下载页，原生安装等待安全审查 | PCB 与电路原理图 | [厂商专业版文档](https://prodocs.lceda.cn/cn/faq/client-version/)确有 Linux DEB。4.1.128 amd64 公开文件 HEAD 200，336,191,712 字节。仅检验 128 KiB 范围响应（206），控制区声明包名 `lceda-pro`、版本 `4.1.128`、架构 amd64。未核整包签名或哈希。 |

三个 Debian 入口不依赖 AppStream 已存在，也不创建同包重复条目。当前设备必须由 APT 解析出来自 Debian main、具签名索引/SHA256 的候选；无索引或来源不匹配不可安装。该目录增补不等于开创新品牌：同包此前可能由 AppStream 动态发现。Kdenlive 虽有官方包但保持待验证。

嘉立创首段归档 `control.tar.gz` 的 SHA256 为 `d377dec4a17d87eb02ddbb93459f9aca13cf3858af19d6eab3f58a32e94e4059`。维护脚本会在未验证既有文件归属的情况下替换全局命令链接、删除全局旧桌面入口，且特定 debconf 选择会触发系统重启。未执行脚本、未下载完整包、未安装、未承诺权限或业务可用性，故只提供官方版本页，不提供安装或更新按钮。

## 核实并保留已有条目分类

- **QQ 音乐**：官方 1.1.8 amd64 完整包由[既有静态审查](https://github.com/bzm2008/ming-os/actions/runs/52556787128)取得并按 SHA256 `42d18d6a8c3c17414e5b6dbc0c3ac893bb2540c1c5c09ce90d241843cc593788` 核验。报告 ZIP 按 GitHub 提供的 SHA256 与 CRC 独立复核。本版原始 `qqmusic.desktop` 可非 root 写入，另有 0775 可执行文件及安装脚本授权/桌面维护动作；无独立厂商签名。保持原有 wait/hold，不安装、不运行、不绕过渲染隔离，未访问歌单或音频。
- **网易云音乐、腾讯视频、爱奇艺、优酷、哔哩哔哩、抖音、美图秀秀、Pixso**：保留各自既有官方网页，不增加“原生安装完成”计数。只做页面 URL 及 HEAD 连接核对，没有播放媒体、登录或上传。测试网络中网易云、腾讯视频、美图、Pixso 返回 200；B 站返回 412，爱奇艺、优酷、抖音连接不可确认。服务端状态不能解释为用户浏览器也无法使用。
- **中望 CAD**：[厂商包识别文档](https://forum.zwsoft.cn/archives/85186)明确区分 UOS、麒麟/方德及处理器渠道。本轮没有确认 Debian 通用支持、授权或可运行包，保留 hold。LibreCAD 的 DXF 功能不等于已验证中望 CAD。
- **VS Code**：[Microsoft 官方安装指南](https://code.visualstudio.com/docs/setup/linux)列出 Debian DEB，并说明可配置 APT 源和签名密钥。[静态签名审核](https://github.com/bzm2008/ming-os/actions/runs/52557944827)实际验证微软公布的密钥指纹、索引签名以及两个完整包哈希（`1.151.1-1797643246`、`1.151.0-1797318014`）。报告显示两个安装/移除脚本涉及源、网络和桌面注册，含 1 个特殊权限文件；主入口审核通过不代表已安全跑通安装生命周期。保留官方页面与用户提供 DEB，未在用户设备或本次 CI 加源、安装、登录、同意[厂商许可](https://code.visualstudio.com/license)或用沙盒例外发布。微软发行二进制与 MIT 发布的源码许可不同。
- **Steam**：[Debian 13 x86-64 的 contrib 安装器](https://packages.debian.org/trixie/steam-installer)依赖 `steam-libs-i386`。当前官方 ISO 使用 `main contrib non-free-firmware`，没有自动加入 i386。现有商店应给出 32 位运行库的解释和拒绝，本轮绝不自动添加架构或安装、联网获取 Valve 客户端、接受协议、登录或购买。
- **Blender**：该条目已有动态 Debian 来源和[精确 27.0.1 镜像的 GUI 安装/模型保存/重开/卸载验收](https://github.com/bzm2008/ming-os/actions/runs/53000701746)，不重复算一次新增，也不重复全量 ISO 实验。

## 实验范围

测试环境仅为一次性 x86-64 Debian 13 容器，挂载源码只读。测试通过实际 StoreController 搜索、生成请求、实现的根 helper 消费请求与摘要批准、签名 APT 事务。批准由测试适配器模拟，不宣称实际部署的 Polkit 对话、Ming Shell 集成、实体 GPU、物理机或下一版完整 ISO 已验证。可视化测试只在断网、常规用户、Xvfb 和 Openbox 中启动实际 DEB 拥有的桌面文件。CI 只上传测试日志和摘要，不留下载安装包。

[初次实际安装对照](https://github.com/bzm2008/ming-os/actions/runs/53096138890)的证据 ZIP 18383189530 SHA256 为 `a1fd16af4e1e1278b111bd7638c8b9132d8f7d0d0b3d05d33d78e2cbb0cc5ff4`。在这个环境中，Kdenlive 的事务要求更改受保护的 `libsystemd-shared`，商店拒绝且未安装；不外推到所有真实硬件。LibreCAD `2.2.0.2-1+b1` 与 Thonny `4.1.7-1` 均完成真实安装与正常桌面刷新，Thonny 取消对照无安装，Steam 缺少 32 位依赖而不变更架构。该轮 GUI 夹具因 GIO 子进程继承探测管道而超时，不能用作图形启动的成功或失败证据。

[最终验收 53096605524](https://github.com/bzm2008/ming-os/actions/runs/53096605524) 通过。测试提交 `8b924f98d5dda2110b4e39d0275651a5306c1616`；证据 18384552428（19792 字节）ZIP SHA256 `af01145d7f4cd0d84ce49b23124904e50e09d1a63ab33eacb490dd86f61221ef`，读回 ZIP 摘要和 CRC 一致。

| 应用 | 真实安装与依赖审核 | 断网普通用户运行 | 卸载 |
|---|---|---|---|
| LibreCAD `2.2.0.2-1+b1` | Debian trixie main，3 个额外依赖，下载 6,610,564 字节；dpkg/桌面 ID 核验通过 | 从包内 `librecad.desktop` 打开合成 `drawing.dxf`，主窗标题和进程吻合，正常关闭 | 商店 helper 正常卸载，桌面文件消失，DXF 摘要保持 |
| Thonny `4.1.7-1` | Debian trixie main，44 个额外依赖，下载 21,402,128 字节；先真实取消依赖审核并核对未装，再确认安装 | 包内 `org.thonny.Thonny.desktop` 打开合成 Python 文件，F5 运行写出预期值 45，正常关闭 | 商店 helper 正常卸载，桌面文件消失，Python 文件摘要保持 |

依赖数和字节数只属于此静态测试基线。两款图形启动沿用实验账户里已选好的基础语言/界面首选项，不把首次向导或升级记作验收。APT 源和信任文件逐字未变，最后 `dpkg --audit` 为空。Steam 保持缺 i386 的负向对照。Kdenlive 及嘉立创 EDA 的待验证不会打开商店安装权；没有商用软件、账号、媒体、真实硬件或者 27.0.2 完整发布镜像方面的额外声明。

# 高频桌面生产力软件官方渠道

2026-12-29，18 款在中国用户日常开发、办公、教学和知识管理场景有明确用途的应用。不是国内市场排名，软件也不全是国内厂商。读取的是发布页面、签名容器、包索引、校验旁文件和有限元数据，本机没有取得完整程序或执行、安装、注册、同意商业协议。

具体路径、SHA256、字节数与去重状态见 [productivity.json](productivity.json)。

## 优先独立验收

- Microsoft Edge、VS Code、Typora、ONLYOFFICE 厂商 APT 索引含当前和前一稳定版本。官方 InRelease 的 SHA256 栏所列压缩 Packages.gz 字节数和摘要与实读一致，两版包 HEAD 200 长度与索引一致。Mac 无 GPG 验证工具，本次未验证 InRelease 签名，CI 须验证可信发布钥之后读取索引并以其中 SHA256 校验安装包。Google Chrome 当前 stable 索引只含一版。
- ONLYOFFICE 两版官方 GitHub amd64 DEB 的 HTTPS Release 资产摘要与官方 APT 索引 SHA256 精确一致，是无需引入新系统仓库的候选。原生 Deb 仍待包内身份、维护脚本及真实运行复核。
- 思源笔记与 Obsidian：两版公开稳定 GitHub Release DEB 的资产 ID、精确大小及 SHA256 已记录。思源支持本地免费、无需注册写作；云服务另有授权。Obsidian 仅审核原生 DEB，不采用需要 --no-sandbox 的 AppImage 启动方式。
- JetBrains IDEA、PyCharm、WebStorm 官方 Release API 分别提供 2026.3.1→2026.3.2 两版 x64 tar.gz 的确切路径、大小与 SHA256 旁文件，均为大型 IDE；仅高资源开发场景独立评估，商业授权和登录由用户办理。
- Android Studio 官方当前页与官方历史归档给出 Rabbit 3 Patch1 与 Rabbit 3 的 Linux SHA256。下载需要用户自行接受 SDK 协议，本次未请求安装对象，不以 ChromeOS DEB 代替 Linux tar.gz。SDK 和模拟器不适合作为低配基础预装。
- 希沃白板官网只列麒麟/UOS等特定系统；公开网页正常读取的 softinfo 返回两个 amd64 DEB 同一版本。只保留对应厂商目标发行版的候选；未核实 Debian 运行和完整摘要。

## 复跑边界

从官方 URL 重新读取当日 InRelease 和压缩索引，使用独立临时 GPG keyring；其 gpgv 验证结果、VALIDSIG 的签名/主密钥指纹以及官方文档对照均须真实留存。核对 InRelease 签发时间、适用套件和架构，校验 Packages.gz 记录字节数及 SHA256，然后使用同一已认证索引的精确包版本及 SHA256。Typora 新公钥文件来自官方安全指引，未见官网独立公布的完整指纹；ONLYOFFICE 官方指引只有短ID，优先双方发布渠道吻合的固定资产。任何密钥变化需重新复核，禁用 trusted=yes 等绕过签名的选项和全系统信任第三方key。

GitHub 用官方项目仓库 /releases 查询并过滤 stable（非draft、非prerelease），核对 asset ID、原始 URL、字节和 digest。JetBrains 使用官方 data.services.jetbrains.com/products/releases 公开 API 并读回其 Linux 对应 SHA256 文件。第三方镜像、未验证重包、跨平台包、重复品牌的不同许可版不计新增。

C04 目录和 999 项 Spark 公共展示清单已核对；大量优质候选已经存在品牌，官方渠道改进不增加新增软件数。实际安装、启动、更新、卸载和完整依赖/权限验收均待后续隔离 CI；网页、旧版、厂商锁定版本及未获固定摘要的候选仍保留清晰限制。

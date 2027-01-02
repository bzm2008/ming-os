# 官方桌面 DEB 双版本静态预审

只读取公开软件发布包。每次最多四款，最多两个并行任务。仅由协调者在 `codex/ming-os-27-release` 分支提交本目录的 `request.json` 触发。不创建产品目录项目，不注册软件源，不进入虚拟机，不安装、启动或重分发软件，不访问账号和用户资料。

第一组示例

```json
{"apps":["note-gen","inknote","super-productivity"],"attempt":1}
```

第二组示例

```json
{"apps":["bruno","jitsi-meet","noteboard","wj-markdown"],"attempt":1}
```

单项重试时只选择该应用，递增 attempt（1 至 99）。预留 esearch、deepchat、appflowy、nextai-translator、folo，只有主线同步完整双版本清单后才能抓取。当前快照中 Bruno 仅供中文界面待审资料收集。Jitsi 等条件候选保留原限制。没有进行人气或国产属性认定。

补充组示例

```json
{"apps":["handy","vibe","readmd","xournalpp"],"attempt":3}
```

补充组以 cce1e235 中的 46 款清单为准。Handy 0.10.2 → 0.10.3、Vibe 3.3.8 → 3.4.0、ReadMD 2.3.8 → 2.3.9 均为有条件预审，只获取锁定的 DEB、官方发布元数据和许可文本。没有获取额外模型、启用麦克风、读取媒体或私人文件、调用云端模型或同步服务。模型许可与运行时权限留待独立审查。

### Xournal++ 的许可限制

仅对 xournalpp/xournalpp 的 Debian trixie x86_64 包 [v1.3.7](https://github.com/xournalpp/xournalpp/blob/v1.3.7/LICENSE) 和 [v1.3.8](https://github.com/xournalpp/xournalpp/blob/v1.3.8/LICENSE) 适用。cce1e235 记录仓库 SPDX 为 GPL-2.0，两份标签许可证的 API SPDX 均为 NOASSERTION。保留原值，不能据此确定 GPL-2.0-only 或 GPL-2.0-or-later。

只有清单中人工范围说明和仓库声明均匹配，才允许在无凭据步骤核对两个标签的 LICENSE。每份必须为 18,091 字节，全文 SHA256 为 `f9c375a1be4a41f7b70301dd83c91cb89e41567478859b77eef375a52d782505`，且正文结构须符合 GNU GPL Version 2, June 1991。任何一份不一致均不取包。满足条件只代表文本匹配。二进制许可、组件许可、商标和分发权仍未核准。报告保持 `license-text-hold` 或更严格的身份/重复限制，`pair_static_verified=false`。其他 NOASSERTION 条目仍拒绝。

## 输入与来源

- 依赖主线 `tools/qa/daily27/community-candidates.json`、`pins_source.py`、`pins_inspect.py` 及 `tools/qa/brands27/second_review.py`。前七款核对主线 36 项快照及补充树 42 项快照，后五款从补充快照锁定。locks.json 独立绑定每款的仓库、两个正式版本、发布时间、release ID、asset ID、完整公开下载地址、字节数、SHA256 及各自标签下的源码许可。catalog.py 还固定了锁定文件的规范 JSON 摘要。修改版本须重新人工审阅，不在测试时切换候选。
- 每个版本只向 api.github.com 对该仓库的 /releases/数字ID 发起一次指定的 GET，禁用重定向。此进程是唯一显式获得短期任务令牌的预审进程。两个 API 对象必须同时匹配固定版本、发布时间、正式状态和唯一上传资产。版本连续性来自社区清单按时间筛选的两次正式桌面发布快照。该接口不能独立证明这仍是今天最新的两版，也不能排除两次审核间的上游增删。
- 独立清空环境的进程先从 raw.githubusercontent.com 复核两个标签下的许可证长度、全文 SHA256 和标准文本特征，再通过共享下载器从精确 github.com 发布地址取件，只允许既有 GitHub 官方二进制 CDN 主机。不向公开下载或许可地址发送任务令牌。GitHub 发布摘要不充当独立发行签名。源码许可匹配也不等于二进制和内含组件已获完整分发许可。
- 下载对象只在临时托管 runner 上存在。静态解析使用无网络、只读根文件系统、非 root、移除 capabilities 的容器，输入挂载只读。通过 dpkg-deb 和 ArchiveReview 解析归档，不提取文件到系统，不调用 ldd，不执行维护脚本、包装脚本或安装程序。除平台自身的工作流操作之外，检验脚本不写入第三方服务。

## 证据解读

每项产物为 `ming27-desktop-pair-应用ID/report.json`，跨项目复核为 `ming27-desktop-group/group.json`。输出仅含固定公开标识、路径、摘要和布尔或计数类证据。不上传 DEB、原始 Exec 参数、维护脚本、许可证原文、归档日志、临时链接或凭据。

|字段|含义|
|---|---|
|stage|skipped 代表清单不符或已有渠道，inspected 代表完成两份静态检查。失败阶段独立记录。|
|static_class|staged 为待人工审查，conditional 保留限制，localization-hold 需要中文界面复核，existing-channel 不计新增，noncandidate 拒绝下载，identity-hold 表示包或启动链不满足约束。|
|versions[].inventory|保留识别到的包名、版本、架构、可见桌面文件、符号链接跳转、权限和父目录检查、ELF 摘要与入口段、沙盒辅助文件及维护脚本分类。缺失的父目录指归档未列出，仍需检查安装后路径。|
|pair_identity_verified / launcher_pair_verified|包名一致、版本递增、双版 amd64 身份及桌面和直接 ELF 启动链的独立判定。包装脚本不推定最终二进制。缺少直接链时，elf_candidates 只用于人工定位。|
|risk_hints / pair_static_verified|存在风险提示时不计完整静态验证。可能受条件约束的脚本行号和仅注释命中分别标记，这些提示不能证明语句实际执行。|
|group.json|按本批软件包名、桌面 ID 和启动 ELF 哈希复核重复身份。若标为 duplicate-identity，两者都暂缓。还要核对原清单星火快照、历史审核及主线当前商店目录。未命中既有快照不能证明所有渠道均未收录。|

每项均固定 `release_hold=true`、`vm_admitted=false`、`manual_review_required=true`、`new_application_count=0`。即使静态验证通过，也需要逐项复核脚本真实语义、发布许可和入口，再由独立任务决定是否准入隔离测试。后续不得把单项工作流绿灯当作安装、更新、卸载、场景功能或用户资料保留证明。

## 额外五款条件预审

只对源码提交 `51b50452f559a23eb0981259efb8da828bde2240` 的 `daily27/extra_candidates.json` 生效。原始文件 SHA256 为 `616135a70d802815a63aeae21481339bb9038f27ce1901a65fd084c4f8eeca2c`。快照、应用身份、双版正式发布、标签许可和中文资源对应关系必须保持一致。仍逐项核对主树当前目录和星火等既有收录记录。其他条目和其他格式不属于此项。

|请求 ID|前一版 → 当前版|需复核的源码许可|
|---|---|---|
|ente-photos|v2.0.0 → v2.0.1|AGPL-3.0。发布仓 ente/photos-desktop 与源码仓 ente/ente 的对应 photos-desktop-v 标签分别检查全文|
|mattermost|v6.4.2 → v6.4.3|Apache-2.0。仅这两版接受固定的 LICENSE.txt|
|rocketchat|4.19.5 → 4.20.0|MIT|
|zulip|v5.14.2 → v5.14.3|Apache-2.0|
|deltachat|v2.73.0 → v2.73.1|GPL-3.0|

每批最多四款。可按以下两批分别请求。

```json
{"apps":["ente-photos","mattermost","rocketchat"],"attempt":1}
```

```json
{"apps":["zulip","deltachat"],"attempt":1}
```

五项均只供条件预审。已有入口直接跳过。源码许可及中文翻译资源不能证明完整二进制授权、构建可复现或实际中文界面可用。不触碰相册、真实团队和邮箱，不执行登录、上传、同步或消息测试。单项及汇总均保留禁装、待审和新增计数为零。

## 两款国内品牌隐私条件预审

固定的 `domestic-source11.json` 从 2026-12-30 来源审查提取，仅保留 PicList 和 EcoPaste 的双版发布对象、对应标签提交、许可证指纹以及既有目录去重快照。正式版本元数据与固定下载对象须通过既有校验，标签许可证原文匹配后方可获取包。新增快照与锁文件各自固定摘要，不接受调用方 URL 或任意内容。

|请求 ID|前一版 → 当前版|标签许可证|
|---|---|---|
|piclist|v3.7.0 → v3.7.1|MIT|
|ecopaste|v2.4.0 → v2.4.1|Apache-2.0|

```json
{"apps":["piclist","ecopaste"],"attempt":1}
```

两款仅限条件静态检查维护脚本、依赖、桌面入口及 ELF 入口，不安装或运行。PicList 基于 PicGo，后续需要核查重复场景；从未测试外发、服务器、图片上传或云账户。EcoPaste 涉及系统剪贴板和现有历史功能，未启用剪贴板或接触隐私数据。报告保留 `privacy_review_required=true` 与 `review_scope`，其余运行验证字段及新增达标数为零。摘要、来源许可证或发布元数据不一致、已有渠道命中、归档入口异常等依照原流程拒绝或暂缓。静态结果须独立复核，不能据此准入 VM、认定用户功能或分发许可。

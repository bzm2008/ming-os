# WorkBuddy Code 的 DEB 准入审查

2026-12-29。暂不纳入安装、升级或卸载实测。涉及的两个版本均为 amd64 软件包 `codebuddy-cn`，与 `workbuddy` 办公助手独立。两个 IDE 版本只代表同一个产品。

从 [52536611558 记录](https://github.com/bzm2008/ming-os/actions/runs/52536611558) 中的官方固定对象复核了 CodeBuddy CN 5.0.1 和 WorkBuddy Code CN 5.1.0。分别通过 sources.acquire 从 download.codebuddy.cn 取件，完整大小及 SHA256 与第一次审计一致。在禁网、禁写、禁派生进程的沙箱中直接读取归档，未解包到文件系统，未执行安装包、脚本或程序。临时安装包已清理。[指纹记录](ide-hold.json) 包含报告、归档、桌面文件、包装程序和关键文件的 SHA256。没有可验证的厂商 SHA256 或独立签名。

|静态位置|确认的条件和行为|
|---|---|
|postinst 7–23、prerm 7|涉及 /usr/bin/buddycn、editor 候选项、桌面及 MIME 缓存。|
|postinst 25–66|读取 APT 配置、来源文件和 debconf 的 buddycn/add-microsoft-repo。两个版本的维护脚本字节一致。|
|postinst 69–121|当 debconf 并未明确返回 false 等条件成立时，既有 VS Code 来源配置或非交互运行都可能让脚本选择写入。检测到已有同一仓库时，禁止写来源的判断不能保证密钥写入也被阻止。|
|postinst 123–167|可能写入 APT 源目录中的 vscode.sources，指向 packages.microsoft.com/repos/code，移除旧的 vscode.list。还可能从脚本内嵌资料写入 /usr/share/keyrings/microsoft.gpg 并移除 /etc/apt/trusted.gpg.d/microsoft.gpg。无网不能阻止本地写入。|
|postrm 18–34|当 debconf 对应值为 true 时，脚本可删除 vscode.sources 和 /usr/share/keyrings/microsoft.gpg，未在删除前核对这些文件是否由当前安装创建。该逻辑并非只限 purge。其他使用同一配置的软件存在受影响风险。|
|usr/share/buddycn/chrome-sandbox|两版都有 root 所有的 4755 辅助文件。未据此判定渲染进程安全或不安全。|

当前安装确认只授权所选软件和已审核依赖，没有独立的软件源和信任变更授权。不能通过临时改写维护脚本、提前更改 debconf、放宽源检查或关闭沙盒完成验收。可在厂商提供不改变共享源的版本后重新审查，或单独评估厂商支持的明确拒绝添加来源流程。后续需分别核对全新安装、旧版保留已有 VS Code 来源与密钥、升级、卸载、重启和合成用户配置。不将这些尚未执行的测试计为通过。

# 若蘅与 Papyrus：无云账号的本机验收
在一次性 Debian 13 / Ming OS 桌面会话验收，不用当前的正式浏览器配置、文档或云账号。测试的 OpenAI 兼容服务应只绑定 `127.0.0.1`，并使用合成网页和样例文档。此模式不开启时，若蘅聊天仍用原 SiliconCloud 路径，Papyrus 仍用 Scallion。

| 入口 | 验收配置 | 验收范围 |
| --- | --- | --- |
| 若蘅 AI | 仅给临时会话的 `ming-ai` 进程设 `MING_AI_LOCAL_MODEL_PORT`；可设 `MING_AI_LOCAL_MODEL_NAME`（默认 `local-qwen`） | Chat / Stream 的文字问答、摘要、改写；不支持上传截图的视觉请求，不替代 Scallion 搜索。 |
| Papyrus 手动启动 | 仅给该工作台或旧 PDF 助手进程设 `PAPYRUS_LOCAL_MODEL_PORT`；可设 `PAPYRUS_LOCAL_MODEL_NAME` | 工作台文字对话、结构化草稿、旧 PDF 助手已确认的页段摘要与批注草稿。登录、素材工作室的云端对话仍用 Scallion。 |
| 编辑器侧栏 | 用已有 `--local-model-port` 启动私有办公桥；可设 `PAPYRUS_LOCAL_MODEL_NAME` | 预览适用文字改写、演示文字框、PDF 批注。应用建议仍需单独确认。 |

两个验收通道不会使用系统云密钥、环境代理或 HTTP 跳转，不可配置外部 URL，失败不切到线上。用 `dbus-run-session` 起独立会话可以不依赖 `systemctl --user` 进行请求冒烟测试，但不等于验证已安装系统的服务激活。实际桌面指标与安装门禁需用 Ming OS 镜像验证。

若蘅的「打开铭荼（不发送内容）」只请求启动已安装桌面入口；不读取或发送选区、网页、链接或截图。要传递摘录时仍由用户预览、复制，再手动粘贴；Papyrus 可走“导出引用文件 → 导入网页摘录”。

小模型可能照抄。若蘅会拒绝原样、换标点或包上常见标签的回显，原文不会变。Papyrus 办公桥会用示例提示、在本机重试一次改写，仍无法产生有效变化就停止；不以放宽校验来换成功率。0.5B 不保证任何文本都能改写或生成符合格式的文档。

环境问题不改生产保护：不要降级带主机定制后缀的 Poppler，也不要关闭 TLS 校验。Okular、代理证书、正式 Scallion/视觉、签名 OTA 与 4 GB 整机压力各自在匹配的系统镜像、网络和授权下验证。原版 Firefox 的欢迎页不等于若蘅受管首启。

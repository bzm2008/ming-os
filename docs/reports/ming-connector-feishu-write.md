# Ming 助手飞书文档写入

`feishu.doc.create` 使用飞书应用身份创建空白文档。需要飞书应用的 `docx:document` 权限、目标目录的创建权限，以及 Ming 助手中的账号启用和方法授权。[飞书创建文档 API](https://open.feishu.cn/document/server-docs/docs/docx-v1/document/create)

受信调用方先用 `connector.write.preview` 传入账号、方法及标题。可选的 `folderToken` 指定目标文件夹。预览显示实际提交参数与账号标识，有效期五分钟。确认操作只提交 `previewId` 和布尔值 `confirmed: true`。同一账号下每分钟最多向飞书发送三次创建请求。

提交后用 `connector.write.status` 查询结果。重复确认同一预览返回已有状态。文档 ID 只在飞书响应确认创建后返回。请求发送后连接超时、响应丢失或进程中断时，记录可能转为 `unknown`。先在飞书核对结果。对相同请求的新预览仍会返回原来的未知状态。`connector.write.revoke` 可撤销尚未发送的预览。账号停用、修改凭据引用或变更授权会使旧预览失效。

审计记录保存预览、确认、发送和终态的时间与原因代码。确认、过期或撤销时清除预览正文。凭据和令牌只用于请求，审计不记录它们或飞书错误正文。

本地验证使用注入的 HTTP 响应和临时 SQLite。真实飞书账号的授权及写入结果仍待联调。

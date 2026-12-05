/* 职责：设计令牌的 C 侧加载器 —— 读 ~/.cache/ming/tokens.json（由
 *       ming-tokens-gen 生成）并暴露查询接口；同时在 GFileMonitor 上监听
 *       tokens.css 变化，通知调用方重载样式（契约要求 ≤200ms 生效）。
 * 契约：docs/design/ming-desktop-config-schema.md（§5.1 定位与消费方式）
 * 状态：skeleton（未实现）
 * 负责人：desktop 平台组（共享库）
 */

/* 骨架锚点：本文件目前没有任何实现符号。空翻译单元会被 -Werror 下的
 * -Wempty-translation-unit 判为错误，因此留一个 typedef 让文件保持合法。
 * 实现落地（出现第一个函数/结构体）时删除这一行。 */
typedef int ming_ui_tokens_skeleton_anchor;

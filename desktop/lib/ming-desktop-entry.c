/* 职责：.desktop 文件解析 —— 替代 assets/ming-shell-common.py 里的 DesktopEntry。
 *       解析 [Desktop Entry] 的 Name/Exec/Icon/Categories/NoDisplay/Terminal，
 *       处理本地化 Name[zh_CN]、Exec 字段码（%f/%u/%F/%U）与 TryExec 校验。
 * 契约：docs/design/ming-desktop-config-schema.md（§2 shell.json 的 dock 项来源）
 * 状态：skeleton（未实现）
 * 负责人：desktop 平台组（共享库）
 */

/* 骨架锚点：本文件目前没有任何实现符号。空翻译单元会被 -Werror 下的
 * -Wempty-translation-unit 判为错误，因此留一个 typedef 让文件保持合法。
 * 实现落地（出现第一个函数/结构体）时删除这一行。 */
typedef int ming_desktop_entry_skeleton_anchor;

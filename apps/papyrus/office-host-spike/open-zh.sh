#!/bin/sh
# 启动器仅影响由 Papyrus 打开的本次编辑，不改已有个人设置。
set -eu
app=${PAPYRUS_OFFICE_EDITOR:-desktopeditors}
command -v "$app" >/dev/null 2>&1 || {
  printf '%s\n' '没有找到办公编辑器，请先安装桌面编辑器。' >&2
  exit 127
}
for name do
  case "$name" in /*) ;; *) printf '%s\n' '请传入文档的绝对路径。' >&2;exit 2;; esac
  if [ ! -f "$name" ]; then printf '%s\n' '找不到要打开的文档。' >&2;exit 2; fi
done
exec "$app" --lang=zh-CN "$@"

"""Calamares pre-partition gate. No password, hash or network access."""
import re


def allowed(storage):
    name = storage.value("username")
    return (type(name) is str and bool(re.fullmatch("[a-z_][a-z0-9_-]{0,31}",name))
            and name not in ("root","nobody","minglive") and not storage.value("autoLoginUser"))


def run():
    import libcalamares
    if not allowed(libcalamares.globalstorage):
        return ("请确认本机账户", "请设置有效的个人账户并关闭自动登录。磁盘分区操作尚未开始。")
    return None

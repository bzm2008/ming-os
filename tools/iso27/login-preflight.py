"""Pre-partition login and disk gate. No password, hash or network access."""
import runpy
import re


def allowed(storage):
    name = storage.value("username")
    return (type(name) is str and bool(re.fullmatch("[a-z_][a-z0-9_-]{0,31}",name))
            and name not in ("root","nobody","minglive") and not storage.value("autoLoginUser"))


def run():
    import libcalamares
    if not allowed(libcalamares.globalstorage):
        return ("请确认本机账户", "请设置有效的个人账户并关闭自动登录。磁盘分区操作尚未开始。")
    try:
        policy = runpy.run_path("/usr/lib/ming-os/drive-policy.py", run_name="ming_disk_policy")
        policy["record"](libcalamares.globalstorage)
    except Exception:
        return ("无法确认安装磁盘", "系统和引导程序需要安装在同一块磁盘。请检查所选磁盘是否连接、可写，并重新选择。尚未分区。")
    return None

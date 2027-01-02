"""Pre-partition login and disk gate. No password, hash or network access."""
import runpy
import re


def allowed(storage):
    name = storage.value("username")
    return (type(name) is str and bool(re.fullmatch("[a-z_][a-z0-9_-]{0,31}",name))
            and name not in ("root","nobody","minglive") and not storage.value("autoLoginUser"))


def run():
    import libcalamares
    storage = libcalamares.globalstorage
    try:
        policy = runpy.run_path("/usr/lib/ming-os/drive-policy.py", run_name="ming_disk_policy")
        # The guided recipe has no UsersViewStep. Expose the public local
        # name to networkcfg only, never an auto-login directive or secret.
        if (storage.value("username") is None and storage.value("autoLoginUser") is None
                and storage.value("mingErase") is True and policy["mode"]() in ("blank_ab", "legacy_mbr")):
            storage.insert("username", "ming")
        if not allowed(storage):
            return ("请确认本机账户", "请设置有效的个人账户并关闭自动登录。磁盘分区操作尚未开始。")
        try:
            policy["record"](libcalamares.globalstorage)
        except policy["InsufficientCapacity"]:
            return ("目标磁盘太小", "整盘安装至少需要 26 GiB，才能容纳引导分区、两个系统槽和个人资料。"
                    "请选择更大的磁盘。使用虚拟机时，请先关机并扩容虚拟硬盘。尚未更改磁盘。")
        except policy["InvalidManualTarget"]:
            return ("请检查手动分区", "将至少 16 GiB 的 ext4 分区挂载到 /；引导须使用同一块磁盘。"
                    "UEFI 模式请将 EFI 分区挂载到 /boot/efi，不要格式化现有 EFI 分区。尚未更改磁盘。")
    except Exception:
        return ("无法确认安装磁盘", "系统和引导程序需要安装在同一块磁盘。请检查所选磁盘是否连接、可写，并重新选择。尚未分区。")
    return None

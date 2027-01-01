"""Install only on a UI-verified, explicitly selected synthetic ext4 target."""
import re
from unittest.mock import patch

from manual import forward_button, require, run, show_manual_table
from chooser import assign_mount
from manual_form import personal_fields, review
import ab_probe


def install(vm, iso, editor):
    vm.boot("live",iso)
    show_manual_table(vm)
    assign_mount(vm, 1, editor)
    assign_mount(vm, 3, editor)
    vm.click(*forward_button(vm,"root-next"))
    form = vm.wait("account",r"姓名|名字|登录名|密码|全名|password",22,1)
    require(re.search("密码|password",form,re.I), "not the account form")
    secret = personal_fields(vm)
    review(vm)
    vm.wait("finished",r"安装完成|安装完毕|安装成功|一切就绪|安装过程已结束|已安装到|已安装在|已成功安装|现在重启|AllDone",320,5)
    vm.ab_check = "manual-qa"
    vm.fresh_owner = False
    def logged_in(machine,password):
        require(not machine.report["installed_media"]["live_iso"] and machine.report["installed_media"]["secondary_bytes"] is None,"booted installer, not installed disk")
        machine.report["new_linux_disk_only_login"] = True
        run.normal_power(machine,"shutdown")
    with patch.object(ab_probe,"exercise_apps",logged_in):
        run.cold_boot(vm,secret,1)

# Round 12b：`ming_argparse.py` 还要装到 /usr/local/sbin

## 事实

你刚把 `ming_argparse.py` 装到了 `/usr/local/bin` 和 `${lib_dir}`。但我核对了安装目标：
**有 7 个 import 它的脚本被装到 `/usr/local/sbin`**：

```
modules/01_base.sh        → /usr/local/sbin/ming-account-control
modules/01_base.sh        → /usr/local/sbin/ming-install-mode
modules/01_base.sh        → /usr/local/sbin/ming-installer-verify
modules/01_base.sh        → /usr/local/sbin/ming-performance-policy
modules/02_apps.sh        → /usr/local/sbin/ming-package-installer
modules/05_security_tools.sh → /usr/local/sbin/ming-security-control
modules/06_ota_update.sh  → /usr/local/sbin/ming-ota-ab
```

Python 只会把**运行脚本自身所在目录**加入 `sys.path`，所以这些 sbin 脚本仍然会
`ModuleNotFoundError: No module named 'ming_argparse'`。

## 要做

1. 在 `modules/03_desktop.sh` 里再补一条：
   `install -m 0644 "${asset_dir}/ming_argparse.py" /usr/local/sbin/ming_argparse.py`
   （顺序无所谓，模块 03 在所有 sbin 脚本落盘之后执行）
2. 更新你刚写的 `tests/test_ming_shell_assets.py`：断言三个安装位置都存在
   （`/usr/local/bin`、`/usr/local/sbin`、`${lib_dir}`），并且导入方里装到 sbin 的那 7 个
   也要被覆盖到
3. 跑：`bash -n modules/03_desktop.sh` 与
   `/tmp/ming-verify-venv/bin/python -m pytest tests/test_ming_shell_assets.py tests/test_build_script_contracts.py -q`

## 纪律
- 只改 `modules/03_desktop.sh` 和 `tests/test_ming_shell_assets.py`
- 不动 `build_onion_os.sh`（我已经在那边加了校验门）

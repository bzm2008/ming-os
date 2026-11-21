# Round 12：镜像里缺 `ming_argparse.py`，构建因此失败（既有缺陷，非本轮引入）

## 事实（我在腾讯云 Batch 真机上构建时抓到的）

镜像构建跑到最后的运行时校验时失败：

```
=====> Validating required Ming desktop runtime <=====
Traceback (most recent call last):
  File "/usr/local/bin/ming-device-control", line 5, in <module>
    from ming_argparse import add_required_subparsers
ModuleNotFoundError: No module named 'ming_argparse'
[ERROR] Ming device control runtime check failed
```

## 根因

- `assets/ming_argparse.py` **存在**（1019 字节）
- 但有 **14 个随镜像发布的脚本**都 `from ming_argparse import add_required_subparsers`
  （`ming-device-control` / `ming-audio-session` / `ming-appearance-control` / `ming-display-control` /
  `ming-hardware-status` / `ming-storage-status` / `ming-package-installer` / `ming-install-mode` /
  `ming-installer-verify` / `ming-ota-ab` / `ming-account-control` / `ming-security-control` /
  `ming-performance-policy` …）
- 而 `modules/03_desktop.sh` 里 **0 次** 提到 `ming_argparse`（`grep -c` 结果为 0），
  `git log -S "ming_argparse.py" -- modules/03_desktop.sh` 也是空 —— **从来没人装过它**

## 要做的（只改这个，别扩大范围）

1. 在 `modules/03_desktop.sh` 的 `install_ming_shell_components()` 里补安装（跟 `ming-store-core.py`
   那两行的风格一致）：
   - `install -m 0644 "${asset_dir}/ming_argparse.py" /usr/local/bin/ming_argparse.py`
   - `install -m 0644 "${asset_dir}/ming_argparse.py" "${lib_dir}/ming_argparse.py"`
   （装到 `/usr/local/bin` 是关键：bin 下的脚本 import 时，Python 会把脚本所在目录放进 sys.path）
2. 把 `ming_argparse.py` 加进第 331 行那个**存在性检查循环**的清单里
3. 加一条回归测试（文本契约即可，放 `tests/test_ming_agent_cli.py` 或新建 `tests/test_ming_shell_assets.py`）：
   - 断言 `modules/03_desktop.sh` 里同时有 `/usr/local/bin/ming_argparse.py` 和
     `${lib_dir}/ming_argparse.py` 两条安装
   - 断言 `assets/ming_argparse.py` 存在且非空
   - 断言 `assets/` 下所有 `from ming_argparse import` 的文件，其文件名都出现在安装脚本能覆盖的位置
     （这一条能做就做，做不到就只做前两条并说明）

## 纪律

- 只改 `modules/03_desktop.sh` 与 `tests/` 下的测试
- **不要改 `build_onion_os.sh`**（我在那边补校验门）
- 不要动 `apps/**`、`system/**`
- 交付：diff 摘要、`bash -n modules/03_desktop.sh`、相关 pytest 输出

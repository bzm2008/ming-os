# Round 5：修一条被你改坏的构建契约测试（Lead 派单，很小）

## 现象（我跑出来的，229 passed / 1 failed）

```
$ /tmp/ming-verify-venv/bin/python -m pytest tests/test_build_script_contracts.py -q
FAILED tests/test_build_script_contracts.py::BuildScriptContractTests::
       test_source_symlink_guard_has_physical_boundary_and_propagates_find_errors
AssertionError: 'if ! link="$(find -P "${source_root}" -type l -print -quit)"; then' not found
```

原因：你为了让构建能跑，把 `assert_source_tree_has_no_symlinks()` 里的 find 改成了带 prune 的版本
（`-path .../node_modules -o -path .../app-editor/node_modules -o -path .../app-editor/dist -o
-path .../.venv-mobile`）。**这个改动是必须的**——`node_modules/.bin/*` 全是符号链接，不 prune 构建就会
在 symlink 守卫这里直接失败。所以问题不在构建脚本，在那条**把整行字符串写死**的契约测试。

## 你要做的（只做这一件）

修 `tests/test_build_script_contracts.py::BuildScriptContractTests::
test_source_symlink_guard_has_physical_boundary_and_propagates_find_errors`：

- 让它断言**意图**而不是字面量：
  1. guard 里仍然有 `find -P`（物理路径、不跟随符号链接）
  2. 仍然有 `-type l -print -quit`
  3. 仍然有对 find 失败的传播（`if ! link=` + `return 1` 或等价写法）
  4. 新增断言：prune 必须覆盖 `apps/ming-agent/node_modules`、`apps/ming-agent/app-editor/dist`
     —— 因为这三个路径下确实会有合法符号链接/构建产物
- **不许为了让测试过而回退构建脚本里的 prune**（那会让镜像构建失败）
- 不许删测试、不许加 skip、不许 `assertIn("find -P")` 这种退化写法糊过去

## 验收（必须贴）

```
/tmp/ming-verify-venv/bin/python -m pytest tests/test_build_script_contracts.py -q
/tmp/ming-verify-venv/bin/python -m pytest tests/ -q -k "build or contract or release_gate" 
bash -n build_onion_os.sh
```

全绿再交。**只改 `tests/test_build_script_contracts.py`**，别的文件一个都不要碰
（`build_onion_os.sh` 已经提交在 31b7957，别动它）。

## 交付格式

改动文件路径、上面三条命令的输出、如果还有别的测试也写死了这次改动涉及的字符串，一并列出来。

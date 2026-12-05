# 职责：desktop/ 自己的集成测试（与仓库根 `tests/` 严格区分）。
#       - 仓库根 `tests/` = 现有 Ming OS 的 pytest 契约/回归套件（第三位同事的路径，不要动）
#       - 本目录 = 新桌面组件的测试：C 侧 cmocka（在 wm/tests/）、Python 侧 pytest、
#         以及需要 Xvfb 的端到端冒烟（EWMH 属性、启动顺序、降级路径）
# 契约：docs/design/ming-desktop-ewmh-matrix.md（§11 测试验收映射）
#       docs/build/desktop-build.md（验证命令清单）
# 状态：skeleton（尚未接入 CI；用例清单如下）
# 负责人：desktop 平台组（测试）

## 目录规划

```
desktop/tests/
├── README.md              # 本文件
├── conftest.py            # Xvfb fixture（:99，用完即弃）
├── test_wm_ewmh.py        # 对 T-SUP-01..11 的 xprop 断言（对应契约 §11）
├── test_session_order.py  # 启动顺序：settings → wm → shell，含超时降级
└── test_shell_singleton.py# shell 单实例：第二次启动应退出并激活已有实例
```

## 为什么单独一套

仓库根 `tests/` 的 110 个用例全部针对现有 shell 脚本（`modules/*.sh`）与
`assets/*.py`，迁移期它们必须保持全绿作为回归基线。新桌面的测试不能塞进去，
否则"旧系统还活着"这个信号会被新桌面的红/绿淹没。

## 运行方式

见 `docs/build/desktop-build.md` 的"一次性验证命令清单"。C 侧用例需要
`-Dtests=true` 才会被构建；Python 侧需要 `pytest` 与 `Xvfb`。

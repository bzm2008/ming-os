# Round 3：作用域风险核实 + 决策落纸（Lead 派单，短任务）

## 我独立复验了你上一轮的产出（这些是我自己跑的，不是听你说）

1. `DESTDIR=/tmp/ming-stage ./apps/ming-browser/install.sh --image` 在干净暂存根里铺出了：
   `/usr/share/mozilla/extensions/{ec8030f7-…}/ming-browser@ming-os.xpi`、两份 `policies.json`、
   `native-messaging-hosts/os.ming.browser.json`、`dbus-1/services/os.ming.AI1.service`、
   `ming-firefox.desktop`、`user.js` —— 通过。
2. `python3 apps/ming-browser/verify-image.py /tmp/ming-stage` → `Ming AI image gate: ming-browser@ming-os present`
3. `unzip -l ming-ai.xpi`：7 个文件，`manifest.json` 里 `id=ming-browser@ming-os`、MV2、v0.2.0 —— 通过。
4. 你引用的签名结论我按 Debian 源码核对过，**成立**：
   `firefox-esr/debian/browser.mozconfig.in` 里有
   `ac_add_options --with-unsigned-addon-scopes=app,system` 和 `ac_add_options --allow-addon-sideload`，
   所以 Debian 的 ESR 允许 `system` 作用域装未签名扩展。
   来源：https://sources.debian.org/src/firefox-esr/153.7.0esr-1/debian/browser.mozconfig.in/

## 本轮只有 3 件事

### 1. 核实 `extensions.autoDisableScopes=7` 是不是会把自己禁用掉（最高优先级）

你现在的写法（`install.sh` 的 image 分支）是：

```python
extensions.enabledScopes = 13
extensions.autoDisableScopes = 7
extensions.startupScanScopes = 8
```

我的担心：Firefox 的 scope 位是 `PROFILE=1 / APPLICATION=2 / SYSTEM=4 / APP_PROFILE=8 / APP_SYSTEM=16`。
`autoDisableScopes` 的含义是「**落在这些作用域里新装的扩展自动禁用，等用户手动启用**」。
如果 SYSTEM=4 被包含在 7 里，那 `/usr/share/mozilla/extensions` 装的这个扩展
**会被自动禁用**——目标是四五十岁电脑小白，他们永远不会去 about:addons 里点「启用」，
等于侧边栏还是看不到。

要求：
- 先确认 scope 位的真实定义与 `autoDisableScopes` 语义（给 Mozilla 文档或源码链接，不要凭印象）
- 如果确实会禁掉，改成不会禁掉的值（例如 `autoDisableScopes=3` 或 `0`），并说明为什么这样安全
  （注意：这与签名校验是两件事，别混）
- 顺手确认 `startupScanScopes=8` 在**首次启动**（全新 profile）场景下不会漏扫 system 作用域；
  如果你判断首次启动本来就会全扫，就把这个判断写成一行注释或 README 结论
- `verify-image.py` 里对应的断言要跟着改，别留一个自相矛盾的 gate

### 2. 把发布口径落纸（这是 Lead 的决策，不用再问）

- **默认走 Debian 系统作用域**（未签名 xpi + `--with-unsigned-addon-scopes`），因为构建离线可用、不依赖 Mozilla 账号
- **保留签名包覆盖路径**：存在 `apps/ming-browser/ming-ai.signed.xpi` 时优先用它（这条你已经做了，写进 README）
- README 里要有一段「为什么不用 MOZ 签名包做默认」的判断，给上面那个 Debian mozconfig 链接作依据

### 3. 报告

把「我复验通过的四项」补进你的交付报告，并回答第 1 条结论。
**不要改** `build_onion_os.sh`（我已合并你的补丁）、`modules/03_desktop.sh`、`modules/08_settings_hub.sh`、
`modules/09_ai_services.sh`、`apps/ming-agent/**`、`system/**`。

## 交付报告格式

- 改动文件完整路径
- 每条命令 + 关键输出（含 `pytest tests/test_ming_browser.py -q` 的现在状态）
- 没验证的和原因
- 需要用户拍板的决策（如果还有）

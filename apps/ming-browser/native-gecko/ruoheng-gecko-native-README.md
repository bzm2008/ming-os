# 若蘅原生 Gecko 入口 · 源码验证预览

此补丁以 Mozilla 正式标签 [FIREFOX_140_17_0esr_RELEASE](https://github.com/mozilla-firefox/firefox/tree/FIREFOX_140_17_0esr_RELEASE) 为基线，Git 提交为 `6fed6a98fa2b24fe2dcb9bd3e7f13569ce24aeea`。它不是安装包、现有若蘅扩展的替代品，也不是已经运行的原生 AI 侧栏。

## 有哪些内容

- C++ AboutRedirector 和 XPCOM 同时注册 `about:ruoheng`，浏览器打包清单收录本地页面。
- 浏览器原生菜单 **Tools → Ruoheng Workbench**（默认英语菜单；页面为简体中文）打开入口，地址栏也可直接输入 `about:ruoheng`。
- 页面只包含本地 HTML/CSS。没有脚本、扩展依赖、远程资源、账号读取或 AI broker 调用。内部路由声明 `URI_SAFE_FOR_UNTRUSTED_CONTENT` 和 `URI_MUST_LOAD_IN_CHILD`，没有启用脚本或要求以系统页面权限执行。
- 不修改扩展签名校验、浏览器沙箱、企业策略或用户配置，也不使用 AutoConfig。

## 已验证 / 待验证

已用 Mozilla 官方 Git 仓库的标签和其固定提交核对相关原始文件，并在这些未修改文件上运行 `git apply --check`；改动的两个 JavaScript 文件通过 `node --check`。还没有编译 Gecko，没有将原生入口装进现有 Firefox，也没有运行补丁附带的 xpcshell 用例或原生 GUI 测试。

## 在隔离开发环境构建并验收

先按 [Mozilla 的 Linux 源码构建说明](https://firefox-source-docs.mozilla.org/setup/linux_build.html) 准备依赖。也可从 [Mozilla 正式发布的源代码包](https://archive.mozilla.org/pub/firefox/releases/140.17.0esr/source/) 开始。以下命令假定你已经拥有 Mozilla 的 Firefox Git 仓库，且补丁位于该仓库的上一级目录。

```sh
git fetch origin tag FIREFOX_140_17_0esr_RELEASE
git switch --detach 6fed6a98fa2b24fe2dcb9bd3e7f13569ce24aeea
git apply --check ../ruoheng-gecko-native.patch
git apply ../ruoheng-gecko-native.patch
./mach bootstrap  # 选择 Firefox Desktop，而不是 Artifact Mode
./mach build
./mach test browser/components/about/test/unit/test_ruohengAbout.js
./mach run --temp-profile about:ruoheng
```

必须全量编译 Firefox：此改动包含 C++ 和 XPCOM 注册，不能用 Firefox 的 artifact build 代替。GUI 验收时确认无扩展也能通过原生菜单和地址栏打开、页面标题与“入口与权限说明”可用键盘操作、原生页面不读取其他标签或请求远程资源。不要用此固定 ESR 验证版本替换日常浏览器。正式发布前要将补丁移植到发行目标当前维护的 Gecko ESR 并补齐安全、运行及打包验收。

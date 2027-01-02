# RC2 AMD 宿主 KVM 独立验证

本实验补充 `tools/qa/amd27` 原矩阵，不覆盖原 TCG 结果及诊断。仅使用联调 04 的非发布 VM 测试镜像。原 QEMU 8.2 G4/G5 v1 模型均无 XSAVEOPT，本次保持这一原始模型条件。AMD KVM 结果也不能代表真实 Bulldozer/Piledriver 实体机或 Radeon 硬件测试。

| 配置 | QEMU 命名 CPU（拒绝不支持的扩展） | 固件 | 内存 | 第二次启动显卡 |
|---|---|---|---|---|
| `amd-fx` | `Opteron_G4-v1,svm=off,fma4=off,xop=off,enforce=on` | BIOS | 4 GiB | QXL |
| `amd-piledriver` | `Opteron_G5-v1,svm=off,fma4=off,xop=off,tbm=off,enforce=on` | UEFI | 2 GiB | std |

两个配置各使用双核及一个全新 48 GiB 可销毁虚拟磁盘，同一标准 GitHub Hosted Ubuntu 26.04 runner 串行执行。宿主须报告 `AuthenticAMD` 和可识别的 AMD CPU 产品型号、所需原生 CPU flags、已有可读写字符设备 `/dev/kvm`。每个模型先暂停 CPU、无磁盘、无网进行 QEMU `enforce=on` 和 QMP `query-kvm` 检查。宿主或模型不可用会得到明确 `unavailable`，不重新选机器，也不修改宿主内核、QEMU、KVM 权限或安全保护。实际安装的每次启动仍要求 `query-kvm` 同时 `present=true` 和 `enabled=true`。

正常 Live 安装、磁盘首次/第二次登录、应用 GUI/拼音输入、A/B 槽身份检查、虚拟 DHCP、合成无音频 720p 视频及正常关闭复用现有 vm27 工具；仅在一次性 VM 内安排附加只读观察器。第二次启动记录两个来宾 CPU 的限定 flags 列表，对照 AMD 家族、必要 CPU 功能和缺失的 XSAVEOPT/SVM/FMA4/XOP/TBM。原 guest fixture 的内部 `--tcg` 参数只用于较长的观察预算和正常浏览器退出流程，真实加速器始终由独立 QMP 检查确定。

本实验只保留 CPU 公共产品型号、来宾结果、四字段镜像凭据、检查点、截图、白名单 JSON 及普通电源事件。无原始宿主日志、核心转储或低层故障详情。每组安装上限 23 分钟，工作流上限 60 分钟。若一组不满足模型前置条件，只运行另一组已匹配的配置。若运行失败或不可用，联合接受结果为 false。

## 受控触发

仅限 `codex/ming-os-27-rc2` 分支。固定的 `request` 和定向复核的 `checkpoint` 首行必须完全相同。后者第二行须为 `stock-ubuntu26-after-debian11`，表示在 Debian QEMU 11 和此前版本均出现安装器退出后，在不同的标准 Ubuntu 环境独立核对原始指令，保存模型拒绝原因的有限枚举。每次仅一次宿主判定，未匹配不自动重试。request 内容须为一行四字段且与 `tools/vm27/compat-candidate` 固定身份完全一致。此实验不允许使用其他镜像：

```
52137395155 a7f9e8b49d0be2a2066ae8d1f707f8657c6efc17 596f7840321e04a463871c62c1b099bab5bf4feff35291be9152a9e26f1cebe2 1859129344
```

GitHub API 及原 `build.json`、`audit.json` 校验发源工作流、仓库、分支、源码、构建ID、版本、架构、大小及 SHA-256。只读 Actions 权限，无凭据持久化。不构建新 ISO，不改变生产代码和发布渠道。

`ming27-amd-kvm-original-models` 产物中的 `summary.json` 是联合验收入口。两组均实际成功并生成各自 `passed.txt` 才有 `accepted:true`；CI 成功状态本身不代表匹配宿主或兼容通过。`host.json`、`preflight.json`、`media-proof.json`、各组 `compat-*-machine.json`、`compat.json` 与 `checkpoint.json` 可交叉审计。GitHub 托管机的 CPU 型号是 runner 可见型号，不是实体测试机的硬件清单。

## 本地离线检查

```
python3 -B -m unittest discover -s tools/qa/amd-kvm27 -p test_probe.py -v
python3 -B -m unittest discover -s tests -p test_amd27.py -v
```

QEMU 参考：[官方命名 CPU 模型配置](https://www.qemu.org/docs/master/system/qemu-cpu-models.html)、[8.2.0 CPU 模型定义](https://gitlab.com/qemu-project/qemu/-/blob/v8.2.0/target/i386/cpu.c)。原 TCG 启动局限另见 `tools/qa/amd27/README.md`。

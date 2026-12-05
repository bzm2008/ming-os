# 腾讯云 Batch 构建 Ming OS 镜像

> 面向：需要出一版 ISO、但手上只有 macOS 的人。
> 一条命令：`./scripts/tencent-batch-build.sh`
> 首次验证：2026-11-21，环境 `env-nimdlz6j`（SA9.LARGE8 / 4C8G / ap-guangzhou-5 / Debian 13.7），
> 任务 `job-j08p8b7x`（fast-test 档）。

---

## 0. 为什么是 Batch，不是本机

`build_onion_os.sh` 要 Debian 13 + root + debootstrap + chroot + squashfs + xorriso。
macOS 上做不了（见 `desktop-build.md` §1.2）。腾讯云 Batch 的托管节点能跑，且用完即删。

## 1. 一条命令怎么跑

```bash
cd ~/ming-os
./scripts/tencent-batch-build.sh                 # 默认 fast-test 档
MING_BUILD_PROFILE=release ./scripts/...         # release 档（缺件会明确报错，见 §5）
KEEP_ENV=1 ./scripts/...                         # 构建完保留环境（调试用，记得手动删）
MING_GIT_URL=https://gitee.com/owner/ming-os.git ./scripts/...   # 公开仓库，不需要部署密钥
```

脚本做的事（每一步都带清理 trap，Ctrl-C 也会删环境）：

1. 认证：私有 Gitee 仓库时，临时生成 ed25519 部署密钥 → 注册到仓库 → 构建完撤销；
   或者用 `MING_GIT_URL` 指向公开仓库，完全不需要密钥
2. 建计算环境（默认 `SA9.LARGE8` 4C8G，`ap-guangzhou-5`，Debian 13.7 公共镜像，100G 系统盘）
3. 提交任务（内层脚本 base64 下发，外层只走 `sh` 兼容语法）
4. 轮询到结束，把 Base64 data URL 形式的日志解码打印，落到 `state/batch-build-*.log`
5. 删除计算环境（`KEEP_ENV=1` 时跳过）

可调环境变量：

| 变量 | 默认 | 说明 |
|---|---|---|
| `TC_REGION` | `ap-guangzhou` | tccli region |
| `TC_ZONE` | `ap-guangzhou-5` | 计算环境可用区（默认子网在这个区） |
| `TC_INSTANCE` | `SA9.LARGE8` | 4C8G；换机型见 §4 |
| `TC_IMAGE` | `img-9t9i177z` | Debian 13.7 64位 |
| `TC_VPC` / `TC_SUBNET` / `TC_SG` | 本账号默认值 | 换账号必须改 |
| `TC_BANDWIDTH` / `TC_BANDWIDTH_CHARGE` | `20` / `TRAFFIC_POSTPAID_BY_HOUR` | 公网上行 Mbps 与计费方式；流量 **0.80 元/GB** 往往比机器费贵，经常跑建议 `BANDWIDTH_POSTPAID_BY_HOUR`（固定带宽） |
| `MING_BUILD_PROFILE` | `fast-test` | `release` 需要 §5 的输入件 |
| `BUILD_TIMEOUT` | `14400` | 任务超时（秒） |
| `KEEP_ENV` | `0` | 保留环境 |
| `COS_BUCKET` | 空 | 填桶名则构建产物用**限时预签名 PUT** 直传 COS（节点不接触密钥） |
| `COS_PREFIX` | `ming-os` | COS 对象前缀 |
| `FETCH_ARTIFACTS` | `1` | 构建完用 `expect`+`scp` 把产物拉回 `state/artifacts/<job>/` |
| `GITEE_TOKEN` / `GITEE_REPO` | 读 `~/.config/gitee/credentials.yml` / `bai-sca/ming-os` | 私有仓库认证 |

## 2. 源码怎么进构建机（Gitee 镜像）

现场结论（2026-11-21）：

- 本机 Gitee 账号 `bai-sca` 原本没有任何仓库；镜像仓 `bai-sca/ming-os` 是这次新建的
- **Gitee 拒绝浅克隆推送**：`! [remote rejected] (shallow update not allowed)`。
  正确做法是推送一个包含完整 HEAD 树的普通提交：
  ```bash
  git archive HEAD | tar -x -C /tmp/gitee-push && cd /tmp/gitee-push
  git init -q -b master && git add -A && git commit -qm "mirror of ming-os@<sha>"
  git push -f <gitee-remote> master
  ```
  （77M 左右，一次性）
- 仓库默认**私有**：Gitee 要求「完成 2FA 或绑定可靠第三方账号」才能发布公开内容，
  否则 `PATCH /repos` 返回 422：`安全评级较低，发布公开内容前请…`
  - 公开后：构建机可直接 `https://gitee.com/<owner>/<repo>.git` 匿名拉取
  - 保持私有：用脚本的临时部署密钥（只读、一次性、构建完撤销）
- 从广州实测：`git clone` Gitee 秒级；GitHub 曾需 **180 秒**（`state/batch-probe-2026-11-20.txt`），
  所以构建机优先走 Gitee

## 3. 踩过的坑（改脚本前先看）

| 现象 | 原因 | 正确写法 |
|---|---|---|
| `SubmitJob` 报 `Zone, InstanceType and InstanceChargeType are mismatched` | task 既没给 `EnvId` 也没给 `ComputeEnv`，Batch 就去自动建 CVM | task 里必须显式 `EnvId`（或 `ComputeEnv`，二选一） |
| 任务 10 秒就挂：`/bin/sh: 27: Bad substitution` | **Batch 用 `/bin/sh` 执行 Command**，bash 专有语法（`PIPESTATUS`）直接炸 | 内层脚本 base64 下发 → 外层 `sh` 兼容 → `exec bash` |
| 环境 `CREATE_FAILED`：`Fail to create cvm instance` | gz-5 上 `C6.2XLARGE32` 实际建不出来（尽管 `DescribeAvailableCvmInstanceTypes` 列了它） | 用 `SA9.LARGE8`（4C8G）实测稳定 |
| `tccli batch SubmitJob --cli-input-json '<json>'` 不生效 | 该参数期望文件 | 写临时文件后用 `file://${path}` |
| `DescribeTaskLogs` 返回一坨 base64 | 日志是 `data:text/plain;base64,...` | 解码后再看 |

## 4. 机型怎么选

```bash
tccli batch DescribeAvailableCvmInstanceTypes --region ap-guangzhou \
  --Filters '[{"Name":"zone","Values":["ap-guangzhou-5"]}]'
```

- 默认 `SA9.LARGE8`（4C8G，**实测 0.60 元/小时** + 100G 云盘 + 流量 0.80 元/GB）
- 文档建议 8C32G 起步（更快的 squashfs/modules）：`SA9.2XLARGE32` / `S9.2XLARGE32`
- ⚠️ 列表里出现不代表能建（C6 就是反例），换机型先用 `DescribeComputeEnvActivities` 看
  `StateReason`，别反复试

## 5. 档位要求

| 档位 | 需要什么 | 现状 |
|---|---|---|
| `fast-test` | 无额外输入，zstd 压缩 | ✅ 可用（内部构建） |
| `release` | ① `assets/vendor/xiahai-xiaoming/xiahai-xiaoming_0.0.2-beta_amd64.deb`（仓库里只有 `receipt.json`）② `MING_OTA_RELEASE_PUBLIC_KEY_SOURCE`（仓库有 `assets/trusted-keys/ota-release.minisign.pub`）③ 官方目录签名三件套 + `MING_OFFICIAL_PUBLIC_KEY_SHA256` | ❌ 缺 ①③，需补件 |

## 6. 成本与清理

- 4C8G 约 0.35 元/小时，100G 云盘另计；一次 fast-test 构建通常 1–2 小时
- 脚本退出即删计算环境；**中途被杀也会删**（trap）
- 手工检查是否还有残留：
  ```bash
  tccli batch DescribeComputeEnvs --region ap-guangzhou
  tccli batch DescribeJobs --region ap-guangzhou --Limit 5
  ```

## 6.5 COS 上传（2026-11-21 实测：**本账号无法开通，已放弃**）

代码路径已写好（`COS_BUCKET=<桶名>` 即生效），但**本账号建桶被拒**：

```
$ python3 cos 建桶 (PUT /)        -> 403 AccessDenied（ap-guangzhou / ap-shanghai / ap-beijing 全一样）
$ GET https://cos.ap-guangzhou.myqcloud.com/  -> 200，<Buckets/> 为空
$ tccli cos create_bucket ...
Error: Access Denied.
```

账户侧已排除：余额 936 元、`OweAmount 0`、`IsCreditLimited false`、CAM 无子用户/协作者、密钥是 root。
**结论：对象存储服务在账号维度未开通；用户侧同样无法开通**（2026-11-21 确认），
COS 不再是本项目产物回传的可行路径。`COS_BUCKET` 代码保留，将来账号能开通时直接可用：

```bash
COS_BUCKET=ming-os-build-<APPID> ./scripts/tencent-batch-build.sh
# 产物会以限时预签名 URL 直传，脚本最后打印对象地址
```

实现要点（避免把密钥带到云上）：
- URL 在**本地**用 `tccli cos signurl --method PUT --expired 21600` 生成，只把 URL 传进任务
- 节点用 `curl -T` 上传，URL 过期即失效；不落盘任何 SecretId/SecretKey

## 7. 产物在哪

构建机内路径：`/var/tmp/ming-os-build/output/<profile>/`（ISO + sha256 + 构建元数据）。
Batch 不像 OTA 那样自带 COS 上传，**产物默认随节点删除**。要留住产物，二选一：

1. 在脚本的 inner 段加一段 `coscli cp`/`tccli` 上传到 COS（需要桶与密钥）
2. 或者 `KEEP_ENV=1` 保留环境，构建完手动 `scp`（需要登录密码/密钥，脚本没暴露）

**产物回传以 scp 为主路径**（COS 不可用）：`FETCH_ARTIFACTS=1` 时构建结束用 `expect` + `scp`
（root 密码由脚本现场生成、只存在临时目录）把 `output/<profile>/` 拉回 `state/artifacts/<job-id>/`。
`expect` 缺失会跳过并提示。3 GB 的 ISO 经 20 Mbps 出口约需 20–30 分钟。

也可以把节点当临时下载源（构建期间端口 22/80/8080 对公网可达）：

```bash
ssh root@<node-ip>            # 密码在脚本临时目录里
cd /var/tmp/ming-os-build/output/fast-test && python3 -m http.server 8080
curl -O http://<node-ip>:8080/<iso>
```

## 7.5 构建途中怎么盯（比日志更好用）

节点公网 IP 已知（脚本会打印），root 密码在临时目录里。直接 SSH 进节点看：

```bash
PASS=$(python3 -c "import json;print(json.load(open('/tmp/batch-env4.json'))['ComputeEnv']['EnvData']['LoginSettings']['Password'])")
expect -f /dev/stdin 1.2.3.4 "$PASS" 'tail -n 20 /var/tmp/build.log' <<'EXP'
set timeout 120
set ip [lindex $argv 0]; set pass [lindex $argv 1]; set cmd [lindex $argv 2]
spawn ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "root@$ip" $cmd
expect { -re "(?i)password:" { send "$pass\r"; exp_continue } eof }
catch wait result
exit [lindex $result 3]
EXP
```

2026-11-21 实测：`job-j08p8b7x` 跑到 modules 阶段时日志显示正在下载 `firefox-esr`（79.7 MB），
说明 debootstrap 已通过、模块在正常安装。

## 7.8 国内网络：默认镜像（2026-11-21 实测）

`03_desktop` 里的 `apps/ming-agent/bin/install-system.sh` 会 `npm install` 并下载 Electron 二进制。
**直连 GitHub（185.199.109.133）实测拖了 8 分钟以上**，所以构建脚本默认导出：

```bash
ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/
npm_config_registry=https://registry.npmmirror.com
```

要改用官方源就显式覆盖这两个变量（例如 `ELECTRON_MIRROR= npm_config_registry=https://registry.npmjs.org ./scripts/...`）。

## 8. 日志怎么看（2026-11-21 修正）

早期版本构建命令接了 `| tail -n 400`，导致**构建途中 `DescribeTaskLogs` 看不到任何进度**
（tail 会缓冲到 EOF）。现在改为 `tee /var/tmp/build.log` 流式输出，构建中即可拉日志：

```bash
tccli batch DescribeTaskLogs --region ap-guangzhou --JobId <job> --TaskName build --output json   | python3 -c "
import json,sys,base64
d=json.load(sys.stdin)
for it in d.get('TaskInstanceLogSet',[]):
    v=it.get('StdoutLog') or ''
    if v.startswith('data:'): v=base64.b64decode(v.split(',',1)[1]).decode('utf-8','replace')
    print(v[-2000:])
"
```

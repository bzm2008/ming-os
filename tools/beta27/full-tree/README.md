# Ming OS 27 ISO 版本树评测

仅在一次性 GitHub Actions Ubuntu 24.04 Linux 运行器上，以普通用户运行。比较
`27.0.0-alpha.4` 和 `27.0.0-beta.1` 的 amd64、vm-test 非发行镜像。
本实验只验证部署目录的内容、对象复用和离线切换。没有引导系统、切换真实系统槽位、
验证启动健康检查或实现正式 OTA 客户端。测试密钥只用于本次评测。

## 运行

工作流先校验两份归档各自固定的 SHA-256，再解包到 `RUNNER_TEMP` 下两个独立目录。
每个目录根部各有一份 `build.json` 和一个普通 `.iso` 文件。脚本复核 ISO 的大小、
SHA-256 和内嵌 `/etc/ming-os-build.json`。两个相互匹配的文件本身不能证明归档来源。
安装依赖的步骤与评测步骤分开，不给评测步骤传令牌、签名材料或仓库凭据。

```sh
sudo apt-get update -qq
sudo apt-get install -y --no-install-recommends ostree gnupg xorriso squashfs-tools
env -i PATH=/usr/bin:/bin GITHUB_ACTIONS="$GITHUB_ACTIONS" RUNNER_TEMP="$RUNNER_TEMP" \
    python3 -I -B tools/beta27/full-tree/evaluate.py \
    "$RUNNER_TEMP/alpha" "$RUNNER_TEMP/beta" > "$RUNNER_TEMP/full-tree.json"
```

进度写入 stderr。只有全部检查通过且临时目录已清理，stdout 才输出一份 JSON。
工作流只需收集成功的 JSON。建议整项作业预留 35 分钟。

临时目录由脚本在 `RUNNER_TEMP` 内创建，包含独立的 HOME、签名和验签目录。
xorriso 读取单段 SquashFS 偏移，unsquashfs 直接从 ISO 解包，不另存压缩镜像。
不挂载、不 chroot、不运行镜像内程序、不写宿主系统目录。每次只保留一份解压树，
提交并释放第二份树后才创建客户端部署。脚本不清理输入文件或运行器已有数据。

## 范围与空间

- `scope=usr` 表示完整的镜像内 `/usr`，包含系统依赖和内置应用。它不包含
  `/boot`、`/etc`、`/var`、用户目录等其他路径。
- 两份 ISO 就绪后，按较大的逻辑文件总量 × 1.5，加每项 8 KiB，再预留
  1 GiB 和文件系统总量 1/32 中较大者。空闲 inode 至少达到两倍条目数加 50,000。
  这是针对相近版本、压缩对象和共享硬链接的估算。典型完整评测建议留约 8 GiB
  额外空间，以运行时 `preflight` 中的实际清单、字节和 inode 估计为准。
- 仅当完整范围预检不通过，两个版本才一起退到 `scope=ming-apps`。该范围包含
  整个 `/usr/local`、Ming 自研应用目录（含铭荼、Papyrus）、桌面资源和匹配的启动入口、
  服务、策略、打包数据等。确切通配路径在 `preflight[-1].paths` 中。它按目录选取，
  可能包含第三方依赖，不能充当全系统结果。第二次预检不足或后续检查报错会直接失败。
- 以 OSTree `--canonical-permissions --no-xattrs` 提交到 archive 仓库。uid/gid
  统一为 0，普通文件和目录的权限保留 `mode & 0755`。用户态 bare-user-only
  部署不检验原始所有权、特权位、xattr、文件能力、时间戳或原始硬链接关系。

## 如何复核报告

两个提交和仓库 summary 均使用新生成的一天期 GPG 测试密钥签名。两个远程源都只导入
测试公钥并要求验证提交与 summary。Beta 的父提交必须是 Alpha。源仓库与客户端都通过
OSTree fsck。临时公钥指纹和两个提交 ID 供单次运行对照，跨运行可比较镜像及清单摘要。

| JSON 字段 | 计量方式 |
| --- | --- |
| `alpha`、`beta` 内的 `identity` | 镜像内构建标识、源提交、ISO SHA-256、字节数和 SquashFS 偏移 |
| `manifest_sha256` | 按相对路径排序，逐行对 ASCII 紧凑 JSON `[路径,记录]` 加 LF 后计算 SHA-256。记录为 `["file",权限,长度,内容SHA256]`、`["dir",权限]` 或 `["link",原始目标]`，不追踪树内链接 |
| `alpha_archive_objects` | Alpha 的全部归档对象，按文件后缀统计个数与文件长度。Alpha 经具名 file 远程源预装，不计作 HTTP 传输 |
| `beta_new_archive_objects` | Beta 提交前后按对象路径做差，含压缩的 filez、目录元数据、提交和签名，排除 summary 与 refs |
| `beta_http` | 在已装 Alpha 的同一仓库通过 127.0.0.1 拉取 Beta。禁用 static delta，实测对象级增量。`body_bytes` 为成功 GET 的响应体，含重复成功请求和发现文件，不含 HTTP 头、错误响应或网络协议开销。按类型的对象字节加 `discovery_bytes` 即为总数 |
| `client_extra_allocated_bytes` | 两次部署后对整个客户端目录分别执行一次 GNU du -s -B1，后者减前者。包含对象库、远程配置、元数据与两个部署的差额，共用硬链接只计一次。该数不代表设备物理写入量或峰值空间 |
| `shared_regular_paths`、`changes` | 两版同路径普通文件共用设备号和 inode 的数量，以及新增、移除和变化的条目数 |
| `pull_seconds`、`checkout_seconds`、`prepare_seconds` | 依次为拉取与验签、写出部署目录、从拉取开始经提交 ID 检查到 checkout 结束的单调时钟耗时。排除后续清单检查。回环耗时不预测公网下载速度 |
| `offline_switches`、`reverted_contents` | 停止 HTTP 服务后，原子替换实验目录内的活动链接，从 Alpha 到 Beta 再回到已保留的 Alpha。每次重读整树，与对应 ISO 的规范化清单逐项比较，单列切换和复核秒数 |

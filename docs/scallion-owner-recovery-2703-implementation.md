# 27.0.3 账户恢复隔离实装候选

**候选状态：未开启任何真实在线恢复；站点与 OS 均不部署正式密钥、公钥 pin 或端点开关。**
独立站点补丁基于 7699d6db120b1de3ae370fd70cc8c3ec46c4f9b0；系统基于
9bf7a20f919e00005965d8754c2124c396be555e。现有离线恢复码不依赖站点。
只有通过真实 Linux 与数据库资格验收、签名公共 pin 随可信更新交付，
并经过正式站点部署授权后才能开放。

## 用户实际流程

1. 设置中心 → Ming 账户 → 登录与恢复 → Scallion 账户恢复。
   仅在已安装根服务和正式公钥 pin 有效时展示。用户必须先启用本机密码；
   绑定时需要原本机密码、明确同意和选择已有 Scallion 密码账号的准确用户名。
   本机密码只经本机 stdin 交给 root helper，并由 libcrypt 与当前受保护的
   本机 shadow 校验，既不上传，也不把缓存 Polkit 结果当作原密码核验。
2. Root helper 创建独立随机设备 ID 和 Ed25519 私钥（shared /home 上的
   root-only 0600 原子文件）。只发送固定格式签名对象。设备签名的初始请求
   包含随机设备和用户名的 SHA-256 期待提示，目的为防止别人拿到二维码后
   绑定不同的账号；用户名本身不随请求传输。该提示不是认证凭据。
   页面二维码通过可信设备打开固定 Scallion 地址，用户重新输入 Scallion
   密码并明确确认绑定。站点回执必须签名且精确匹配当前 90 秒挑战。
3. 登录器 → 忘记密码 → 使用已绑定 Scallion 账户 → 重启进入原来的
   私有本机恢复环境。该环境继续保持 PrivateNetwork、PID 1、仅 lo、私有 X
   显示及原始拥有者/槽位/事务检查；网络通过 root-only AF_UNIX socket 到
   DynamicUser HTTPS relay，relay 仅能访问固定站点 issue/consume 两个动作，
   拒绝重定向/环境代理，不接收密码、私钥、磁盘/恢复码。
4. 先在另一设备批准「打开新密码表单」，本机两次填写新密码，再通过另一
   个独立挑战批准「最终确认重设本机密码」。只有 reset 专用签名回执
   被验证且本机上下文、用户、密码代次、槽位检查仍一致，先销毁共享本地
   binding，再由既有 root 服务调用固定 ming 的 chpasswd 与 readback/fsync。
   show 回执永远不能写密码。任一取消、超时、网络失败、签名/上下文异常，
   不自动写密码，用户可回到离线恢复码流程。完成后旧绑定不可继续使用，
   在线与离线两种恢复均建议重新绑定/生成。
5. 设置中心可显式核验状态、解除本机 binding，显示站点撤销二维码；
   站点撤销须本人重新认证并明确确认。删除本机私钥后不可发起新挑战。
   本机设置密码入口及离线恢复密码变更会使原在线绑定失效。

## 实现与测试

- OS：`tools/iso27/owner/scallion_client.py` 根保护原子持久绑定；
  `scallion_root.py` active local seat 与原密码核验、隔离 boot reset；
  `scallion_transport.py` 非特权固定 HTTPS relay；`scallion_settings.py`
  设置页面；`scallion_profile`、socket/service；既有 `owner/access.py`、
  `owner/owner.py`、`owner/view.py`、greeter、设置账户控制的窄入口。
  `configure` 仅新 27.0.3 release-candidate 安装组件，默认没有 public pin，
  systemd socket ConditionPathExists 门禁使其不监听。
- 站点：独立 Express 路由/确认网页、InnoDB 事务存储 adapter、手动迁移 SQL。
  使用现有 users 的 bcrypt 密码认证，而不是通用 30 天 JWT；挑战专属
  90 秒事务批准和 Ed25519 一次性回执；稳定 opaque binding 由独立 HMAC key
  生成，撤销和消费在同一热库设备行锁上执行，账户密码/关联身份变化后
  拒绝旧 grant；账户密码哈希从不包含在设备响应或恢复表中。浏览器使用
  HTTPS 固定 Origin、严格 JSON、no-store、CSP、referrer policy；只有
  精确 nonce/设备配对并经独立重认证可批准。
- 测试：14 个旧隔离模型升级测试（并发包含跨进程）、15 个既有契约测试、
  OS 真实持久化状态 6 项、真实 Node Express HTTP 端点测试、Python 真实
  客户端⇄Node HTTP 跨语言签名与 root orchestration 两项（模拟 root 账户、
  控制台和 chpasswd，未改变真实密码）。原账户控制回归。
  运行跨语言验收：
  ```sh
  MING_RECOVERY_SITE_FIXTURE=/path/to/scallion-candidate/tests/recovery2703/http-fixture.mjs \
      python3 -B tests/test_scallion_recovery_http2703.py -v
  ```
  Site fixture 仅监听 127.0.0.1，使用临时 SQLite、合成 bcrypt 用户与临时
  Ed25519 测试密钥，真实 HTTP 路由调用不涉及任何生产服务器或账号。

## 未完成的正式开放门禁（必须保留关闭）

- 真实站点 commit 7699d6d 的公众号验证码路径未见经过密文签名验证的
  独立恢复重认证。不能将普通公众号回执/登录 JWT 视为本次恢复认证。
  所以仅有微信登录而无站点密码的账户明确不支持；需要独立经审核的
  微信强验证/设备确认接口，不能为其放宽现有门禁。
- 实际生产 MySQL 热库的 SQL 迁移、行锁语义、跨 PM2 worker、事务失败
  回滚、账户变更、速率限制和临时记录清理需要隔离真实 MySQL 复测。
  当前 Node 测试使用 SQLite adapter，不能称生产数据库已验收。
  公网应测试受信 proxy 的真实来源限流；不得直接信任任意转发 IP。
- 真实 Linux 系统级首次绑定、Polkit/active seat、动态 socket 激活、
  private network、libcrypt、二维码 GTK、绑定/注销/重启/撤销、断电、
  密钥环与加密资料保全、A/B 连续升级/回滚和真实 chpasswd 全流程必须
  测试。现有活跃会话绑定检查包含 logind session ID 和当前锁定状态，
  但锁定后再解锁且未重新建会话的一次快速切换仍需真实事件订阅验证。
- 软件私钥 0600 不代表硬件不可复制；旧机无 TPM 需明确告知设备克隆
  风险。真实 pin/key 配置、轮换、密钥保管、凭据代次共享状态正式评审，
  不把测试 key 或普通 JWT secret 当作恢复签名。降级旧版回滚/密码修改
  可能复活旧 shadow，必须在跨版本真机验证中消除此边界。
- 完整镜像实际打包/签名、用户可用性与安全验收仍需主线集成。
  若 27.0.3 发布前尚未满足上述条件，应保持关闭且不对外宣称
  Scallion 在线密码找回已可使用。

## 2027-01-02 真 Linux / 事务补验

- 独立 Debian 13.7 x86_64 云机，通过签名 Debian 包索引下载并解包
  MariaDB 11.8.9（Debian 13 的 MySQL-compatible InnoDB），不安装宿主
  服务。仅 127.0.0.1 一次性合成数据库；无任何真实用户记录。
  实际三张表均 InnoDB；两个独立 Node HTTP 进程和独立 mysql2 连接池，
  绑定/显示表单消费各 8 路竞争均仅 1 成功；恶意错误签名使事务回滚，
  正确请求仍能成功；撤销与最终重置竞争仅 1 成功，撤销状态持久化，
  再消费拒绝。此项实际 MariaDB InnoDB 通过；不是 Oracle MySQL 版本及
  正式站点数据库的验证。实际测试脚本留在隔离站点仓库。
- Debian libcrypt 原生 yescrypt 对正确/错误密码、验证期间凭据改变以及
  原密码失效的检测通过。通过真实继承 AF_UNIX socketpair 的 stdin/out
  和仅回环的合成 TLS 验证 transport 真实入口，拒绝重定向、失信 TLS
  和任意 action；系统真实固定生产地址未调用。Debian13 systemd-analyze
  对两份实际 unit 文件验证通过。
- Debian GTK 4.18.6 的 Gdk.Texture 可实际加载两套合成 QR PNG，610×610；
  云包环境没有显示对象，不能证明实际 GTK 窗口交互。云沙箱拒绝 AF_UNIX
  bind / AF_NETLINK、无真实 systemd PID1，不能假称动态用户 socket/Polkit
  已在云机运行。一次性 namespace/chroot 合成 shadow 的默认 PAM chpasswd
  返回 PAM_start 26，未进行真实写入。
- 启动独立公开 OS 代码 + 合成测试的 GitHub Actions Debian13 runner
  （不包含私有站点代码或密钥、不使用大 ISO）：
  https://github.com/bzm2008/ming-os/actions/runs/53281980162 。
  真实系统级资格结论以实际 runner 最终结果为准；未验收前功能仍保持关闭。

可复现 Linux 单项测试：`python3 -B tests/test_scallion_recovery_linux2703.py -v`，
需要非 root Linux 用户、Python cryptography、OpenSSL 与仅回环 TLS 和
socketpair。完整 CI 只在一次性、无外网 Linux 容器内运行；其合成账号、
私有进程、测试 TLS 证书不得用于真实机器或真实站点。

GitHub Actions 第三轮（https://github.com/bzm2008/ming-os/actions/runs/53282304347）
在 Debian 13 容器内 52 项回归通过，实际默认禁用 socket、不活跃会话及
Polkit 非授权拒绝、root trusted_boot + PrivateNetwork、真正 systemd
socket 激活 DynamicUser 进程完成 HTTPS、两阶段签名批准、final 取消不写、
重新申请后实际 PAM chpasswd 修改合成账号成功、旧密码拒绝、新密码接受、
原离线恢复码失效而原 verifier 文件与合成用户文件保持均通过。
CI 中发现 root Python -ISB 不自动加载 Debian dist-packages，已在客户端
模块修复为仅检查后载入 root-owned 不可写的发行版包目录。该修复已随第三轮
通过核心实际验收。第三轮最后的 GTK 测试夹具因 runpy 默认 GType 模块名失效；
独立第四轮（https://github.com/bzm2008/ming-os/actions/runs/53282503339）
更正合法模块名，并增加实际私有 QR 页面 Xvfb 渲染及按钮点击。
测试环境仅一次性无外网 Debian 容器，HTTPS 域在容器 hosts 中映射 loopback
且使用合成 CA、合成 site fixture；真实网站未被访问，没有用户密码或生产密钥。
真实物理 seat0 正向 Polkit、真实 ISO/KVM、A/B 回滚与 Oracle MySQL/实际生产环境
仍须通过正式验收，当前仍不安装公共 pin 或启用网站恢复功能。

第四轮（53282503339，2027-01-02 18:08 北京时间）完整 **success**：
52 项回归、默认禁止 socket、真实 inactive-seat/Polkit 拒绝、真实
trusted_boot/PrivateNetwork、DynamicUser socket TLS、实际 PAM chpasswd、
取消不写及旧离线恢复码/用户文件保护均通过；实际 GTK4/Xvfb 已渲染
绑定集合和解绑 QR，并真实渲染、点击 show 与 reset 两个私有 QR 页面，
均产生预期 APPROVE-2703 回复；Linux yescrypt 代次变动和真实 TLS
socketpair 中继两个测试也通过。图形确认的点击为合成测试，正向真实物理
seat0 登录与 A/B 整镜像仍单列为门禁。另起第五轮在相同真实容器内验证
`ming-account-control` 修改本机密码被原 owner flock 阻塞、释放后实际密码
写入与旧在线绑定销毁：https://github.com/bzm2008/ming-os/actions/runs/53282704709。

第五轮（53282704709）完整 **success**：原账户控制回归纳入同一组；
真实账户设置密码进程在 owner lock 持有时保持阻塞，旧密码和绑定仍有效；
释放锁后真实账户设置 helper 完成密码更新并先撤销共享在线 binding，
验证新密码有效、旧 binding 不存在。实际 trusted_boot/二维码/DynamicUser
及上述各项在同一轮重新通过。此项 root fixture 明确限定在无网络的测试容器，
不将它宣称为物理 active seat 正向 Polkit 授权；真实系统上线门禁不变。

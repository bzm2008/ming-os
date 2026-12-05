# Ming OS OTA Test Infrastructure

测试专用 OTA 基础设施：独立的 minisign 测试密钥、清单签名工具、带故障注入的
Mock HTTPS 服务器、测试 CA。**绝不复用生产密钥或生产域名证书。**

## 0. 前置

- `python3` + `pynacl`（`python3 -m pip install --user pynacl`）
- `openssl`（系统自带即可）
- 可选：真 `minisign` 0.11（apt/brew），用于交叉验证本工具产出的签名
- 端点/清单字段均查实自 `modules/06_ota_update.sh`（`api_url()`、
  `validate_ota_discovery_schema`、`verify_signed_ota_manifest`）：
  服务器 `https://ming.sca-hub.cn`，接口 `/api/onion-update/check?version=V&channel=C`。

### minisign 格式说明（重要）

`make_test_keys.py` / `make_manifest.py` 在 Python 内实现 minisign 0.11 的
文件格式（已用真 `minisign` 二进制交叉验证：`minisign -S` 接受我们生成的
私钥，`minisign -V` 接受我们生成的签名，篡改即失败）：

- 公钥 blob = `"Ed" || keynum(8) || pk(32)`，keynum = `blake2b(pk, 8)`
- 签名 blob = `"Ed" || keynum(8) || sig(64)`
- 全局签名 = Ed25519 over `(sig || trusted_comment)`，**不含换行**
- 私钥 blob = 158 字节 SeckeyStruct（kdf_alg=`"\0\0"` 即免密）
- 清单签名 payload = `jq -S 'del(.signature, .minisign_signature)'` 的
  精确字节输出（有 jq 用 jq，无 jq 用等价 Python canonicaliser）

交叉验证命令（在有 minisign 的机器上）：

```bash
jq -r '.signature' manifest.json > manifest.minisig
jq -S 'del(.signature, .minisign_signature)' manifest.json > canonical.json
minisign -V -q -p fixtures/keys/ota_test.pub -m canonical.json -x manifest.minisig  # 退出码 0
```

## 1. 生成证书与密钥

```bash
cd tests/ota
./make_certs.sh                    # CA + 服务器证书 → fixtures/certs/
python3 make_test_keys.py --out-dir fixtures/keys --name ota_test
```

- CA：`CN=Ming OS Test CA`；服务器证书：`CN=ming.sca-hub.cn`，
  SAN=`DNS:ming.sca-hub.cn`。
- 私钥（`*.key`）被 `fixtures/*/.gitignore` 挡在 git 之外，仅 `.pub`/`.crt` 可入库。

## 2. 生成并签名测试清单

```bash
SHA=$(shasum -a 256 payload.iso | awk '{print $1}')
python3 make_manifest.py \
    --version 26.4.1 \
    --url "https://ming.sca-hub.cn/api/onion-update/download/26.4.1/ming-os-26.4.1.iso" \
    --sha256 "$SHA" --size "$(stat -f%z payload.iso)" \
    --out /tmp/ota-test/manifest.json \
    --key fixtures/keys/ota_test.key
```

字段与客户端契约一致：`schema=ming.update.discovery.v1`、`available`、
`delivery`、`capability`、`version`、`checksum`/`sha256`、`download_url`、
`signature`（minisign）、`trusted_comment`（`Ming OS OTA ...`）。

## 3. 启动 Mock Server（可直接复制）

```bash
python3 tests/ota/mock_server.py --port 8443 \
    --cert tests/ota/fixtures/certs/ming-sca-hub.crt \
    --key  tests/ota/fixtures/certs/ming-sca-hub.key \
    --manifest /tmp/ota-test/manifest.json \
    --payload  /tmp/ota-test/payload.iso
```

支持 `Range: bytes=N-` 断点续传（206 + `Content-Range`）。
每请求一行日志：`<method> <path> <range-header> -> <status> <bytes>`。

## 4. 故障注入

用 `--fault <name>` 或环境变量 `MING_OTA_FAULT=<name>`（8 种均可）：

```bash
F=truncate  # 其他取值: slow | bad_hash | bad_signature | expired | downgrade | error500 | redirect
python3 tests/ota/mock_server.py --port 8443 --cert tests/ota/fixtures/certs/ming-sca-hub.crt \
    --key tests/ota/fixtures/certs/ming-sca-hub.key \
    --manifest /tmp/ota-test/manifest.json --payload /tmp/ota-test/payload.iso --fault "$F"
```

| name | 行为 |
|---|---|
| `truncate` | 声明完整 Content-Length，只发一半即断开 |
| `slow` | 每 1KB sleep 0.5s（测超时/重试） |
| `bad_hash` | 实际内容与清单 sha256 不符 |
| `bad_signature` | 清单签名无效（篡改后的清单） |
| `expired` | 清单 `published_at`/`expires_at` 设为过去 |
| `downgrade` | 清单版本号低于当前（默认 25.0.0） |
| `error500` | 所有请求返回 500 |
| `redirect` | `/api/onion-update*` 302 跳到域外（默认 `https://evil.example.com`） |

## 5. 域名与证书（必读）

**客户端硬编码只接受 `https://ming.sca-hub.cn`**（`api_url()` 校验非此域名直接
拒绝），因此测试必须让本机把该域名解析到 mock server，并让 curl/客户端信任
自签 CA：

1. `/etc/hosts` 加一行：`127.0.0.1 ming.sca-hub.cn`
2. 信任 CA：`sudo security add-trusted-cert -d -r trustRoot \
   -k /Library/Keychains/System.keychain tests/ota/fixtures/certs/ming-test-ca.crt`
3. 或者免装 CA，直接用 `curl --cacert`：

```bash
curl --cacert tests/ota/fixtures/certs/ming-test-ca.crt \
    --resolve ming.sca-hub.cn:8443:127.0.0.1 \
    "https://ming.sca-hub.cn:8443/api/onion-update/check?version=26.3.0&channel=stable"
```

⚠️ `redirect` 故障故意跳到域外，客户端（`--max-redirect=0` / 域名白名单）必须拒绝，
这是安全边界测试，不是 mock server 的 bug。

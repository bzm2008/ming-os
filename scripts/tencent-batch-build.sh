#!/usr/bin/env bash
# 腾讯云 Batch 一条命令构建 Ming OS 镜像
#
# 用法：
#   ./scripts/tencent-batch-build.sh                 # 默认 fast-test 档
#   MING_BUILD_PROFILE=release ./scripts/...          # release 档（缺件会明确报错）
#   KEEP_ENV=1 ./scripts/...                         # 构建完保留环境（调试用）
#   MING_GIT_URL=https://gitee.com/xxx/ming-os.git ./scripts/...   # 用公开仓库，不需要部署密钥
#
# 前置：
#   - 本机有 tccli 且已配置（region 默认 ap-guangzhou）
#   - 私有 Gitee 仓库：设置 GITEE_TOKEN（或已在 ~/.config/gitee/credentials.yml）
#     脚本会临时生成 ed25519 部署密钥 → 注册到仓库 → 构建完自动撤销
#
# 为什么这样写（踩过的坑，别改）：
#   1) Batch 的 task 必须显式给 EnvId 或 ComputeEnv（二选一），否则它会去自动建 CVM，
#      报 "Zone, InstanceType and InstanceChargeType are mismatched"
#   2) Batch 用 /bin/sh 执行 Command，bash 专有语法（PIPESTATUS 等）会 Bad substitution
#      → 内层脚本 base64 下发，外层只用 sh 兼容语法，然后 exec bash
#   3) gz-5 上 C6.2XLARGE32 实际 CREATE_FAILED（Fail to create cvm instance），
#      SA9.LARGE8（4C8G）稳定可建
#   4) release 档要求：Xiahai .deb + OTA Minisign 公钥 + 官方目录签名三件套；
#      仓库里没有这些，内部构建请用 fast-test
set -euo pipefail

REGION="${TC_REGION:-ap-guangzhou}"
ZONE="${TC_ZONE:-ap-guangzhou-5}"
INSTANCE="${TC_INSTANCE:-SA9.LARGE8}"
IMAGE="${TC_IMAGE:-img-9t9i177z}"            # Debian 13.7 64位
VPC="${TC_VPC:-vpc-mvzvwb9f}"
SUBNET="${TC_SUBNET:-subnet-5p2gqhlq}"
SG="${TC_SG:-sg-hk14eurn}"
BANDWIDTH="${TC_BANDWIDTH:-20}"                    # 公网上行 Mbps
BANDWIDTH_CHARGE="${TC_BANDWIDTH_CHARGE:-TRAFFIC_POSTPAID_BY_HOUR}"  # 或 BANDWIDTH_POSTPAID_BY_HOUR（固定带宽）
PROFILE="${MING_BUILD_PROFILE:-fast-test}"
SKIP_XIAHAI="${MING_SKIP_XIAHAI:-1}"
TIMEOUT="${BUILD_TIMEOUT:-14400}"
KEEP_ENV="${KEEP_ENV:-0}"
KEEP_ENV_ON_FAILURE="${KEEP_ENV_ON_FAILURE:-1}"
MIRROR_SYNC="${MIRROR_SYNC:-1}"        # 1 = 构建前把本地 HEAD 快照推到 Gitee 镜像
GITEE_REPO="${GITEE_REPO:-bai-sca/ming-os}"
MING_GIT_URL="${MING_GIT_URL:-}"
STATE_DIR="${STATE_DIR:-$(cd -- "$(dirname -- "$0")/.." && pwd)/state}"
COS_BUCKET="${COS_BUCKET:-}"              # 例：ming-os-build-100048583422；留空则不走 COS
COS_PREFIX="${COS_PREFIX:-ming-os}"
FETCH_ARTIFACTS="${FETCH_ARTIFACTS:-1}"   # 1 = 构建完用 scp 把产物拉回本地（需要 expect）
ARTIFACT_DIR="${ARTIFACT_DIR:-${STATE_DIR}/artifacts}"
LOG_FILE="${STATE_DIR}/batch-build-$(date +%Y%m%d-%H%M%S).log"

die() { echo "[ERROR] $*" >&2; exit 1; }
log() { echo "[$(date +%H:%M:%S)] $*"; }

command -v tccli >/dev/null || die "需要 tccli"
command -v python3 >/dev/null || die "需要 python3"
mkdir -p "${STATE_DIR}"

# ---------- 0. 认证方式：公开 URL 或临时部署密钥 ----------
WORK_DIR="$(mktemp -d /tmp/ming-batch.XXXXXX)"
KEY_ID=""
CLEANUP_ENV=""
cleanup() {
  local rc=$?
  if [[ -n "${KEY_ID}" ]]; then
    log "撤销 Gitee 部署密钥 ${KEY_ID}"
    curl -s -m 20 -X DELETE "https://gitee.com/api/v5/repos/${GITEE_REPO}/keys/${KEY_ID}?access_token=${GITEE_TOKEN:-}" >/dev/null || true
  fi
  if [[ -n "${CLEANUP_ENV}" && "${KEEP_ENV}" != "1" ]]; then
    log "删除计算环境 ${CLEANUP_ENV}（避免继续计费）"
    tccli batch DeleteComputeEnv --region "${REGION}" --EnvId "${CLEANUP_ENV}" >/dev/null 2>&1 || true
  elif [[ -n "${CLEANUP_ENV}" ]]; then
    log "保留计算环境 ${CLEANUP_ENV}（KEEP_ENV=1，记得手动删除）"
  fi
  rm -rf "${WORK_DIR}"
  exit "${rc}"
}
trap cleanup EXIT INT TERM

if [[ -z "${MING_GIT_URL}" ]]; then
  GITEE_TOKEN="${GITEE_TOKEN:-$(python3 - <<'PY'
import os, re, pathlib
p = pathlib.Path(os.path.expanduser("~/.config/gitee/credentials.yml"))
try:
    m = re.search(r"token:\s*(\S+)", p.read_text())
    print(m.group(1) if m else "")
except OSError:
    print("")
PY
)}"
  [[ -n "${GITEE_TOKEN}" ]] || die "私有仓库需要 GITEE_TOKEN，或改用公开仓库：MING_GIT_URL=https://gitee.com/<owner>/<repo>.git"
  KEY_FILE="${WORK_DIR}/deploy_key"
  ssh-keygen -t ed25519 -N '' -C 'ming-batch-build' -f "${KEY_FILE}" >/dev/null
  python3 - "${GITEE_TOKEN}" "${KEY_FILE}.pub" > "${WORK_DIR}/deploy-key.json" <<'PYKEY'
import json, sys
print(json.dumps({
    "access_token": sys.argv[1],
    "title": "ming-batch-build-temp",
    "key": open(sys.argv[2]).read(),
    "read_only": True,
}))
PYKEY
  KEY_ID="$(curl -s -m 30 -X POST "https://gitee.com/api/v5/repos/${GITEE_REPO}/keys" \
    -H "Content-Type: application/json" \
    -d @"${WORK_DIR}/deploy-key.json" \
    | python3 -c "import json,sys;d=json.load(sys.stdin);print(d.get('id',''))")"
  [[ -n "${KEY_ID}" ]] || die "注册部署密钥失败"
  GIT_URL="git@gitee.com:${GITEE_REPO}.git"
  log "部署密钥已注册：${KEY_ID}"
else
  GIT_URL="${MING_GIT_URL}"
fi

# ---------- 0.5 同步 Gitee 镜像（关键：否则构建用的是旧快照） ----------
REPO_ROOT="$(cd -- "$(dirname -- "$0")/.." && pwd)"
LOCAL_SHA="$(git -C "${REPO_ROOT}" rev-parse --short HEAD)"
if [[ "${MIRROR_SYNC}" == "1" && -z "${MING_GIT_URL}" ]]; then
  log "同步 Gitee 镜像到本地 HEAD ${LOCAL_SHA}"
  SNAP="${WORK_DIR}/snapshot"
  mkdir -p "${SNAP}"
  git -C "${REPO_ROOT}" archive HEAD | tar -x -C "${SNAP}"
  git -C "${SNAP}" init -q -b master
  git -C "${SNAP}" add -A
  git -C "${SNAP}" -c user.name=mirror -c user.email=mirror@local commit -qm "mirror of ming-os@${LOCAL_SHA}"
  HELPER="${WORK_DIR}/git-cred.sh"
  printf '#!/bin/sh\n[ "$1" = get ] || exit 0\necho username=bai-sca\necho "password=%s"\n' "${GITEE_TOKEN}" > "${HELPER}"
  chmod 700 "${HELPER}"
  if git -C "${SNAP}" -c credential.helper="${HELPER}" push -q -f \
      "https://gitee.com/${GITEE_REPO}.git" master; then
    REMOTE_SHA="$(GIT_TERMINAL_PROMPT=0 git -c credential.helper="${HELPER}" ls-remote \
      "https://gitee.com/${GITEE_REPO}.git" master | cut -f1)"
    log "镜像已同步：${GITEE_REPO} → ${REMOTE_SHA:0:12}（本地 HEAD ${LOCAL_SHA}）"
  else
    die "Gitee 镜像同步失败（检查 GITEE_TOKEN 权限）"
  fi
fi

# ---------- 1. 创建计算环境 ----------
log "创建计算环境：${INSTANCE} @ ${ZONE}"
ENV_BODY="$(python3 - "${INSTANCE}" "${IMAGE}" "${VPC}" "${SUBNET}" "${SG}" "${BANDWIDTH}" "${BANDWIDTH_CHARGE}" "${WORK_DIR}/root-pass" "${ZONE}" <<'PY'
import json, secrets, sys
instance, image, vpc, subnet, sg, bandwidth, bandwidth_charge = sys.argv[1:8]
zone = sys.argv[9]
password = 'Mg' + secrets.token_urlsafe(18).replace('-', '').replace('_', '')[:16] + '9!'
open(sys.argv[8], 'w').write(password)
print(json.dumps({
    "ComputeEnv": {
        "EnvName": "ming-os-build-" + secrets.token_hex(3),
        "EnvDescription": "Ming OS image build (temporary)",
        "EnvType": "MANAGED",
        "DesiredComputeNodeCount": 1,
        "EnvData": {
            "InstanceType": instance,
            "ImageId": image,
            "InstanceChargeType": "POSTPAID_BY_HOUR",
            "SystemDisk": {"DiskType": "CLOUD_PREMIUM", "DiskSize": 100},
            "VirtualPrivateCloud": {"VpcId": vpc, "SubnetId": subnet},
            "InternetAccessible": {"InternetChargeType": bandwidth_charge,
                                   "InternetMaxBandwidthOut": int(bandwidth), "PublicIpAssigned": True},
            "LoginSettings": {"Password": password},
            "SecurityGroupIds": [sg],
        },
    },
    "Placement": {"Zone": zone},
}, ensure_ascii=False))
PY
)"
printf '%s' "${ENV_BODY}" > "${WORK_DIR}/env.json"
ENV_ID="$(tccli batch CreateComputeEnv --region "${REGION}" --cli-input-json "file://${WORK_DIR}/env.json" \
  | python3 -c "import json,sys;print(json.load(sys.stdin).get('EnvId',''))")"
[[ -n "${ENV_ID}" ]] || die "创建计算环境失败"
CLEANUP_ENV="${ENV_ID}"
log "计算环境：${ENV_ID}"

for _ in $(seq 1 40); do
  STATE="$(tccli batch DescribeComputeEnv --region "${REGION}" --EnvId "${ENV_ID}" --output json \
    | python3 -c "
import json,sys
d=json.load(sys.stdin); n=(d.get('ComputeNodeSet') or [{}])[0]
print(n.get('ComputeNodeState',''))" )"
  [[ "${STATE}" == "RUNNING" ]] && break
  [[ "${STATE}" == "CREATION_FAILED" ]] && die "节点创建失败：换 INSTANCE（gz-5 实测 SA9.LARGE8 可用）"
  sleep 15
done
[[ "${STATE}" == "RUNNING" ]] || die "节点 10 分钟内未就绪：${STATE}"

NODE_IP="$(tccli batch DescribeComputeEnv --region "${REGION}" --EnvId "${ENV_ID}" --output json \
  | python3 -c "
import json,sys
d=json.load(sys.stdin); n=(d.get('ComputeNodeSet') or [{}])[0]
print((n.get('PublicIpAddresses') or [''])[0])")"
[[ -n "${NODE_IP}" ]] || die "拿不到节点公网 IP"
log "节点公网 IP：${NODE_IP}"

# ---------- 2. 提交构建任务 ----------
INNER="${WORK_DIR}/inner.sh"
cat > "${INNER}" <<INNER_EOF
set -x
export DEBIAN_FRONTEND=noninteractive
export MING_BUILD_PROFILE=${PROFILE}
export MING_SKIP_XIAHAI=${SKIP_XIAHAI}
# 国内构建机默认走镜像；要改回官方源就显式覆盖这些变量
export ELECTRON_MIRROR="${ELECTRON_MIRROR:-https://npmmirror.com/mirrors/electron/}"
export npm_config_registry="${npm_config_registry:-https://registry.npmmirror.com}"
# Debian 源：默认走腾讯云内网镜像（内网流量不计费；实测公网 deb.debian.org 只有 ~2.8 Mbps）
export MING_DEBIAN_MIRROR="${MING_DEBIAN_MIRROR:-http://mirrors.tencentyun.com/debian/}"
export MING_DEBIAN_SECURITY_MIRROR="${MING_DEBIAN_SECURITY_MIRROR:-http://mirrors.tencentyun.com/debian-security}"
apt-get update -qq
apt-get install -y -qq git openssh-client ca-certificates curl gnupg
mkdir -p /root/.ssh && chmod 700 /root/.ssh
INNER_EOF
if [[ -n "${MING_GIT_URL}" ]]; then
  echo "GIT_URL='${GIT_URL}'" >> "${INNER}"
  cat >> "${INNER}" <<'INNER_EOF'
cd /var/tmp && rm -rf ming-os && git clone --depth 1 "${GIT_URL}" ming-os
INNER_EOF
else
  { echo "cat > /root/.ssh/ming_gitee <<'MINGKEY'"; cat "${KEY_FILE}"; echo "MINGKEY";
    echo "chmod 600 /root/.ssh/ming_gitee";
    echo "cd /var/tmp && rm -rf ming-os";
    echo "GIT_SSH_COMMAND=\"ssh -i /root/.ssh/ming_gitee -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null\" git clone --depth 1 '${GIT_URL}' ming-os";
  } >> "${INNER}"
fi
cat >> "${INNER}" <<INNER_EOF
cd ming-os || exit 90
git log --oneline -1
date -u
timeout $((TIMEOUT - 600)) stdbuf -oL -eL bash build_onion_os.sh --profile ${PROFILE} 2>&1 | tee /var/tmp/build.log
rc=\${PIPESTATUS[0]}
echo "BUILD_EXIT=\${rc}"
date -u
ls -la /var/tmp/ming-os-build/output/${PROFILE} 2>/dev/null
echo "=== tail of build log ==="
tail -n 120 /var/tmp/build.log 2>/dev/null
exit \$rc
INNER_EOF

COS_ISO_URL=""
if [[ -n "${COS_BUCKET}" ]]; then
  STAMP="$(date +%Y%m%d-%H%M%S)"
  PRESIGN() {
    tccli cos signurl --bucket "${COS_BUCKET}" --cos_key "$1" --method PUT --expired 21600 \
      --region "${REGION}" 2>/dev/null | tail -n 1
  }
  COS_ISO_URL="$(PRESIGN "${COS_PREFIX}/${PROFILE}/${STAMP}.iso")"
  COS_SHA_URL="$(PRESIGN "${COS_PREFIX}/${PROFILE}/${STAMP}.iso.sha256")"
  COS_META_URL="$(PRESIGN "${COS_PREFIX}/${PROFILE}/${STAMP}.build.json")"
  { echo "COS_ISO_URL='${COS_ISO_URL}'"; echo "COS_SHA_URL='${COS_SHA_URL}'"; echo "COS_META_URL='${COS_META_URL}'";
    cat <<'COS_UP'
if [[ -n "${COS_ISO_URL}" ]]; then
  out_dir="/var/tmp/ming-os-build/output/${PROFILE}"
  iso="$(ls -1 "${out_dir}"/*.iso 2>/dev/null | head -1)"
  if [[ -n "${iso}" ]]; then
    curl -sS -f -X PUT -T "${iso}" "${COS_ISO_URL}" && echo "COS_ISO_OK"
    sha="$(ls -1 "${out_dir}"/*.sha256 2>/dev/null | head -1)"
    [[ -n "${sha}" ]] && curl -sS -f -X PUT -T "${sha}" "${COS_SHA_URL}" && echo "COS_SHA_OK"
    meta="$(ls -1 "${out_dir}"/*.json 2>/dev/null | head -1)"
    [[ -n "${meta}" ]] && curl -sS -f -X PUT -T "${meta}" "${COS_META_URL}" && echo "COS_META_OK"
  else
    echo "COS_SKIP=no_iso"
  fi
fi
COS_UP
  } >> "${INNER}"
  log "COS 预签名已生成（桶 ${COS_BUCKET}，前缀 ${COS_PREFIX}/${PROFILE}）"
fi

B64="$(base64 < "${INNER}" | tr -d '\n')"
OUTER="printf '%s' '${B64}' | base64 -d > /tmp/run-build.sh
chmod +x /tmp/run-build.sh
exec bash /tmp/run-build.sh"

JOB_BODY="$(python3 - "${ENV_ID}" "${PROFILE}" "${TIMEOUT}" "${OUTER}" "${ZONE}" <<'PY'
import json, sys
env, profile, timeout, command, zone = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4], sys.argv[5]
print(json.dumps({
    "Job": {
        "JobName": "ming-os-build-" + profile,
        "JobDescription": "Ming OS build via tencent-batch-build.sh",
        "Priority": 1,
        "Tasks": [{
            "TaskName": "build",
            "TaskInstanceNum": 1,
            "EnvId": env,
            "Application": {"DeliveryForm": "LOCAL", "Command": command},
            "MaxRetryCount": 0,
            "Timeout": timeout,
        }],
    },
    "Placement": {"Zone": zone},
}, ensure_ascii=False))
PY
)"
printf '%s' "${JOB_BODY}" > "${WORK_DIR}/job.json"
JOB_ID="$(tccli batch SubmitJob --region "${REGION}" --cli-input-json "file://${WORK_DIR}/job.json" \
  | python3 -c "import json,sys;print(json.load(sys.stdin).get('JobId',''))")"
[[ -n "${JOB_ID}" ]] || die "提交任务失败"
log "任务已提交：${JOB_ID}（日志会写到 ${LOG_FILE}）"

# ---------- 3. 等结果 ----------
while :; do
  STATE="$(tccli batch DescribeJob --region "${REGION}" --JobId "${JOB_ID}" --output json \
    | python3 -c "import json,sys;print(json.load(sys.stdin).get('JobState',''))")"
  case "${STATE}" in
    SUCCEED|SUCCEEDED|FAILED|PARTIAL_FAILED|FAILED_INTERRUPTED) break ;;
  esac
  sleep 60
done

# ---------- 4. 取日志（Batch 返回 base64 data URL） ----------
tccli batch DescribeTaskLogs --region "${REGION}" --JobId "${JOB_ID}" --TaskName build --output json \
  | python3 -c "
import json, sys, base64
d = json.load(sys.stdin)
for item in d.get('TaskInstanceLogSet', []):
    for key in ('StdoutLog', 'StderrLog'):
        text = item.get(key) or ''
        if text.startswith('data:'):
            text = base64.b64decode(text.split(',', 1)[1]).decode('utf-8', 'replace')
        print(f'===== {key} =====')
        print(text[-8000:])
" | tee "${LOG_FILE}"

log "最终状态：${STATE}；日志：${LOG_FILE}"

case "${STATE}" in SUCCEED|SUCCEEDED) ;; *) KEEP_ENV=1 ;; esac
if [[ "${STATE}" != "SUCCEED" && "${STATE}" != "SUCCEEDED" && "${KEEP_ENV_ON_FAILURE}" == "1" ]]; then
  KEEP_ENV=1
  log "构建未成功：保留环境以便排查（KEEP_ENV_ON_FAILURE=1）"
  log "  节点：root@${NODE_IP}   密码：${WORK_DIR}/root-pass"
  log "  查日志：ssh root@${NODE_IP} 'tail -n 200 /var/tmp/build.log'"
  log "  清理：tccli batch DeleteComputeEnv --region ${REGION} --EnvId ${ENV_ID}"
fi

if [[ -n "${COS_ISO_URL}" ]]; then
  log "COS 上传地址：${COS_ISO_URL%%\?*}"
fi

if [[ "${FETCH_ARTIFACTS}" == "1" ]]; then
  if ! command -v expect >/dev/null; then
    log "缺少 expect，跳过产物回传（macOS 自带；Debian: apt install expect）"
  else
    mkdir -p "${ARTIFACT_DIR}/${JOB_ID}"
    log "开始回传 /var/tmp/ming-os-build/output/${PROFILE} → ${ARTIFACT_DIR}/${JOB_ID}"
    ROOT_PASS="$(cat "${WORK_DIR}/root-pass" 2>/dev/null || true)"
    expect -f - "${NODE_IP}" "${ROOT_PASS}" "/var/tmp/ming-os-build/output/${PROFILE}" "${ARTIFACT_DIR}/${JOB_ID}" <<'EXPECT_EOF'
set timeout 7200
set ip [lindex $argv 0]
set pass [lindex $argv 1]
set remote [lindex $argv 2]
set local [lindex $argv 3]
spawn scp -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -r "root@$ip:$remote/." "$local/"
expect {
  -re "(?i)password:" { send "$pass\r"; exp_continue }
  "Permission denied" { exit 2 }
  eof
}
catch wait result
exit [lindex $result 3]
EXPECT_EOF
    ROOT_PASS="$(cat "${WORK_DIR}/root-pass" 2>/dev/null || true)"
    expect -f - "${NODE_IP}" "${ROOT_PASS}" "/var/tmp/build.log" "${ARTIFACT_DIR}/${JOB_ID}/build.log" <<'EXPECT_LOG' || true
set timeout 600
set ip [lindex $argv 0]
set pass [lindex $argv 1]
set remote [lindex $argv 2]
set local [lindex $argv 3]
spawn scp -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "root@$ip:$remote" "$local"
expect {
  -re "(?i)password:" { send "$pass\r"; exp_continue }
  eof
}
catch wait result
exit [lindex $result 3]
EXPECT_LOG
    log "产物已在 ${ARTIFACT_DIR}/${JOB_ID}："
    ls -la "${ARTIFACT_DIR}/${JOB_ID}" 2>/dev/null || true
  fi
fi

case "${STATE}" in SUCCEED|SUCCEEDED) ;; *) exit 1 ;; esac

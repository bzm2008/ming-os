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
GITEE_REPO="${GITEE_REPO:-bai-sca/ming-os}"
MING_GIT_URL="${MING_GIT_URL:-}"
STATE_DIR="${STATE_DIR:-$(cd -- "$(dirname -- "$0")/.." && pwd)/state}"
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
  KEY_ID="$(curl -s -m 30 -X POST "https://gitee.com/api/v5/repos/${GITEE_REPO}/keys" \
    -H "Content-Type: application/json" \
    -d "$(python3 -c "import json,sys;print(json.dumps({'access_token':sys.argv[1],'title':'ming-batch-build-temp','key':open(sys.argv[2]).read(),'read_only':True}))" "${GITEE_TOKEN}" "${KEY_FILE}.pub")" \
    | python3 -c "import json,sys;d=json.load(sys.stdin);print(d.get('id',''))")"
  [[ -n "${KEY_ID}" ]] || die "注册部署密钥失败"
  GIT_URL="git@gitee.com:${GITEE_REPO}.git"
  log "部署密钥已注册：${KEY_ID}"
else
  GIT_URL="${MING_GIT_URL}"
fi

# ---------- 1. 创建计算环境 ----------
log "创建计算环境：${INSTANCE} @ ${ZONE}"
ENV_BODY="$(python3 - "${INSTANCE}" "${IMAGE}" "${VPC}" "${SUBNET}" "${SG}" "${BANDWIDTH}" "${BANDWIDTH_CHARGE}" <<'PY'
import json, secrets, sys
instance, image, vpc, subnet, sg, bandwidth, bandwidth_charge = sys.argv[1:8]
password = 'Mg' + secrets.token_urlsafe(18).replace('-', '').replace('_', '')[:16] + '9!'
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
    "Placement": {"Zone": "${ZONE}"},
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

# ---------- 2. 提交构建任务 ----------
INNER="${WORK_DIR}/inner.sh"
cat > "${INNER}" <<INNER_EOF
set -x
export DEBIAN_FRONTEND=noninteractive
export MING_BUILD_PROFILE=${PROFILE}
export MING_SKIP_XIAHAI=${SKIP_XIAHAI}
apt-get update -qq
apt-get install -y -qq git openssh-client ca-certificates curl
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
timeout $((TIMEOUT - 600)) bash build_onion_os.sh --profile ${PROFILE} 2>&1 | tee /var/tmp/build.log
rc=\${PIPESTATUS[0]}
echo "BUILD_EXIT=\${rc}"
date -u
ls -la /var/tmp/ming-os-build/output/${PROFILE} 2>/dev/null
echo "=== tail of build log ==="
tail -n 120 /var/tmp/build.log 2>/dev/null
exit \$rc
INNER_EOF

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
    SUCCEEDED|FAILED|PARTIAL_FAILED|FAILED_INTERRUPTED) break ;;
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
[[ "${STATE}" == "SUCCEEDED" ]] || exit 1

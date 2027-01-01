#!/bin/bash
# Dedicated ephemeral CI container only; NOT an Ali/Seoul install script.
set -Eeuo pipefail
[[ $GITHUB_ACTIONS == true && $GITHUB_REPOSITORY == bzm2008/ming-os &&
   $GITHUB_REF == refs/heads/dot/hybrid-seed-split-20270101 && $GITHUB_SHA =~ ^[a-f0-9]{40}$ &&
   $(uname -m) == x86_64 && -d /src && -d /out && ! -e /opt/ming-hybrid ]]
[[ "$(getconf GNU_LIBC_VERSION)" == "glibc 2.31" ]]
export DEBIAN_FRONTEND=noninteractive
# Bullseye is archived. Use official signed archive metadata only for
# glibc compatibility build container; no archived OS package is deployed.
mkdir -p /etc/apt/sources.list.d
find /etc/apt/sources.list.d -maxdepth 1 -type f -name '*.sources' -delete
cat >/etc/apt/sources.list <<'APT'
deb [check-valid-until=no] http://archive.debian.org/debian bullseye main
deb [check-valid-until=no] http://archive.debian.org/debian-security bullseye-security main
APT
apt-get -qq -o Acquire::Retries=3 update
apt-get -yqq --no-install-recommends install -o Acquire::Retries=3 ca-certificates curl xz-utils gnupg binutils file python3 libstdc++6 build-essential pkg-config
mkdir -p /tmp/ming-runtime-check/bundle/{runtime,app,meta}
cd /tmp/ming-runtime-check
bundle=$PWD/bundle
version=v22.24.0
tarfile=node-$version-linux-x64.tar.xz
sum=d97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2
catalog=cca1065fd6c115a5e36949bce2f9a9f4902580a953e23e5f35a9af274452ebae
keysrev=aa9c60e03ede6da1e133786ee621a6083b3a5e71
for p in "$tarfile" SHASUMS256.txt SHASUMS256.txt.sig; do
  curl -fLsS --retry 2 --max-time 120 -o "$p" "https://nodejs.org/dist/$version/$p"
done
echo "$catalog  SHASUMS256.txt" | sha256sum -c -
echo "$sum  $tarfile" | sha256sum -c -
grep -Fx "$sum  $tarfile" SHASUMS256.txt
export GNUPGHOME=$PWD/gnupg
mkdir -m700 "$GNUPGHOME"
keys=(5BE8A3F6C8A5C01D106C0AD820B1A390B168D356 DD792F5973C6DE52C432CBDAC77ABFA00DDBF2B7 F97B429D4DB00B9643F6A4C645D265CD0412B8B5 890C08DB8579162FEE0DF9DB8BEAB4DFCF555EF4 C82FA3AE1CBEDC6BE46B9360C43CEC45C17AB93C 108F52B48DB57BB0CC439B2997B01419BD92F80A 655F3B5C1FB3FA8D1A0CA6BDE4A7D232B936D2FD A363A499291CBBC940DD62E41F10027AF002F8B0)
for fpr in "${keys[@]}"; do
  curl -fLsS --retry 2 --max-time 20 "https://raw.githubusercontent.com/nodejs/release-keys/$keysrev/keys/$fpr.asc" | gpg --batch --import
done
gpg --batch --status-fd=1 --verify SHASUMS256.txt.sig SHASUMS256.txt >"$bundle/meta/gpg-verify.txt"
signer=$(awk '/^\[GNUPG:\] VALIDSIG / {print $NF}' "$bundle/meta/gpg-verify.txt")
[[ " ${keys[*]} " == *" $signer "* ]] # exact official primary fingerprint
tar -xJf "$tarfile" -C "$bundle/runtime"
mv "$bundle/runtime/node-$version-linux-x64" "$bundle/runtime/node22"
export PATH="$bundle/runtime/node22/bin:/usr/bin:/bin"
[[ $(node -v) == "$version" ]]
cp /src/{contract.mjs,contracts.test.mjs,readonly-store.mjs,tracker-core.mjs,tracker-service.mjs,service.mjs,package.json,package-lock.json,runtime-smoke.mjs} "$bundle/app/"
cp -a /src/vendor "$bundle/app/vendor"
mkdir -p "$bundle/app/deploy"
cp /src/deploy/{preflight.mjs,seed.split.disabled.json,tracker.split.disabled.json,ming-hybrid-seed.service.disabled,ming-hybrid-tracker.service.disabled} "$bundle/app/deploy/"
cd "$bundle/app"
npm ci --omit=dev --include=optional --no-audit --no-fund --registry=https://registry.npmjs.org/
# The vulnerable upstream classifier must be gone, not an audit ignore.
node -e "const ip=require('ip'); if(require.resolve('ip')!==require('node:path').resolve('vendor/ip-compat/index.cjs')||Object.keys(ip).join()!=='toString'||require('ws/package.json').version!=='8.23.4')process.exit(1)"
npm ls ip ws --all
node --test contracts.test.mjs | tee "$bundle/meta/contracts.log"
timeout 50s node runtime-smoke.mjs | tee "$bundle/meta/native-smoke.json"
# Validate actual native ELF dependencies against observed AliLinux3 ABI.
python3 - "$bundle" <<'PY' >"$bundle/meta/abi.json"
import json,sys,re,subprocess
from pathlib import Path
root=Path(sys.argv[1]); targets=[root/'runtime/node22/bin/node']+list((root/'app/node_modules').rglob('*.node'))
report=[]
for f in targets:
 if not f.is_file():continue
 kind=subprocess.check_output(['file','-b',str(f)],text=True)
 if 'ELF' not in kind or 'x86-64' not in kind:continue
 text=subprocess.check_output(['readelf','--version-info',str(f)],text=True)
 need=text.split('Version needs section',1)[-1] if 'Version needs section' in text else ''
 versions={}
 for abi,maxv in [('GLIBC',(2,32)),('GLIBCXX',(3,4,28)),('CXXABI',(1,3,12))]:
  nums=[tuple(map(int,m.split('.'))) for m in re.findall(r'Name: '+abi+r'_([0-9]+(?:\.[0-9]+)+)',need)]
  if nums:
   versions[abi]='.'.join(map(str,max(nums)))
   assert max(nums)<=maxv,(str(f),abi,max(nums),maxv)
 report.append({'path':str(f.relative_to(root)),'requirements':versions})
assert any('node-datachannel' in x['path'] for x in report)
assert any('utp-native' in x['path'] for x in report)
print(json.dumps({'glibc':'2.31','ali_requirements_ceiling':{'GLIBC':'2.32','GLIBCXX':'3.4.28','CXXABI':'1.3.12'},'ELF_x86_64':report},indent=2))
PY
# Read-only audit; no automatic update. Fail closed on high or critical, and
# unknown audit status. Retain findings even on a failed CI.
set +e
npm audit --omit=dev --json --registry=https://registry.npmjs.org/ >"$bundle/meta/audit.json"; audit_rc=$?
set -e
cp "$bundle/meta/audit.json" /out/audit.json
cp "$bundle/meta/abi.json" /out/abi.json
cp "$bundle/meta/native-smoke.json" /out/native-smoke.json
cp "$bundle/meta/contracts.log" /out/contracts.log
python3 - "$bundle/meta/audit.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]));v=d['metadata']['vulnerabilities'];print(v)
assert v['high']==v['critical']==0,(v,'Do not deploy high or critical vulnerable runtime.')
PY
[[ $audit_rc == 0 || $audit_rc == 1 ]]
cd /tmp/ming-runtime-check
cp SHASUMS256.txt SHASUMS256.txt.sig "$bundle/meta/"
printf '%s\n' "$GITHUB_SHA" >"$bundle/meta/source-commit.txt"
printf '%s\n' "$sum" >"$bundle/meta/official-node-tar-sha256.txt"
printf '%s\n' "$keysrev" >"$bundle/meta/node-release-keys-revision.txt"
(cd "$bundle/app" && sha256sum package-lock.json) >"$bundle/meta/package-lock.sha256"
du -sb "$bundle" | tee "$bundle/meta/unpacked-bytes.txt"
size=$(du -sb "$bundle" | cut -f1)
[[ $size -lt 402653184 ]]
# Standard tar names; no secrets, fixtures or payload ISO.
tar --sort=name --owner=0 --group=0 --numeric-owner -cJf /out/ming-hybrid-node22-linux-x64.tar.xz -C "$bundle" runtime app meta
[[ $(stat -c%s /out/ming-hybrid-node22-linux-x64.tar.xz) -lt 134217728 ]]
cd /out
sha256sum ming-hybrid-node22-linux-x64.tar.xz | tee SHA256SUMS
stat -c '%s' ming-hybrid-node22-linux-x64.tar.xz
cp "$bundle/meta/"{unpacked-bytes.txt,gpg-verify.txt,source-commit.txt,official-node-tar-sha256.txt,package-lock.sha256} /out/
chmod 644 /out/*

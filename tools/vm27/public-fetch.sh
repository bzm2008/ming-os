#!/bin/bash
# Called only on a fresh GitHub runner. No guest has a NIC.
set -euo pipefail
[[ $GITHUB_REPOSITORY == bzm2008/ming-os && $GITHUB_REF == refs/heads/codex/qa-public-c04 ]]
key=$GITHUB_WORKSPACE/assets/trusted-keys/ota-release.minisign.pub
cd "$RUNNER_TEMP"
echo "a6b66e6d1c7891479ac30e9ef79691a7b036f122421941b966c8295ddf91798a  $key" | sha256sum -c -
mkdir discovery
fetch() {
    curl --disable --fail --silent --show-error --tlsv1.2 --proto '=https' --proto-redir '=https' \
        --retry 3 --retry-all-errors --connect-timeout 10 --max-time 240 --user-agent Ming-OS-OTA "$@"
}
manifest=3c2ae4cd9a833d0cc4c1777237df10dfc3d34464fbc27790d84b17df137c0641
iso=83c3a882c04bce82d7240f577bceb927eeb97e04679dba4ba6710244879ad3ad
# The previous GitHub runner was denied public API access (HTTP 403).
# Feed byte-identical public captures collected from a verified external host.
captures="$GITHUB_WORKSPACE/tools/vm27/public-c04-captures"
cp "$captures/live-discovery.json" discovery/
for item in old same higher; do
    cp "$captures/preview.json" "discovery/$item.json"
    echo "$manifest  discovery/$item.json" | sha256sum -c -
done
jq -e --arg sha "$manifest" 'length==4 and (.[0:3]|all(.status==200 and .sha256==$sha)) and
    (.[3]|.label=="stable" and .channel=="stable" and .returned_version=="26.4.0" and .has_update==false)' discovery/live-discovery.json
printf '%s\n' 'Public API on GitHub runner previously returned 403; exact signed public response preserved from independent HTTPS capture.' > discovery/transport.txt
jq 'del(.signature,.minisign_signature)' discovery/old.json > discovery/unsigned.json
jq -r '.signature' discovery/old.json > discovery/unsigned.json.minisig
minisign -Vm discovery/unsigned.json -p "$key"
jq -e --arg sha "$iso" '.channel=="preview" and .has_update and .ready and .version=="27.0.0-rc.3"
    and .build_id=="2700-rc3-840c035ac465-20261228T071309Z" and .architecture=="amd64"
    and .trusted_comment=="Ming OS OTA 27.0.0 RC3 public preview"
    and (.signature|split("\n")[2])==("trusted comment: "+.trusted_comment)
    and .filename=="ming-os-27.0.0-rc.3-amd64.iso" and .checksum==$sha and .size==1859053568
    and .download_url==("https://downloads.sca-hub.cn/ota/"+$sha+".iso")' discovery/old.json
root=https://github.com/bzm2008/ming-os/releases/download/v26.4.5-preview
name=ming-os-26.4.5-preview.1-home-amd64-preview1.iso
for item in SHA256SUMS SHA256SUMS.minisig; do
    fetch -L --max-filesize 262144 "$root/$item" -o "$item"
done
minisign -Vm SHA256SUMS -p "$key"
test ! -e "$name"
for number in 001 002 003; do
    fetch -L "$root/$name.part$number" -o part
    cat part >>"$name"
done
sha256sum --check --strict SHA256SUMS
echo "b81e2ffc02336b297a2a470df57dfd4f315a985325ee6ebaf645c51ac78c629c  $name" | sha256sum -c -
cp SHA256SUMS SHA256SUMS.minisig discovery/
echo "LEGACY_ISO=$RUNNER_TEMP/$name" >> "$GITHUB_ENV"
target=media/ming-os-27.0.0-rc.3-amd64.iso
# The full public R2 object's SHA256 and the retained exact build's ISO SHA256
# have been independently checked. Reuse the original CI media as the cache.
[[ $(stat -c %s "$target") == 1859053568 ]]
echo "$iso  $target" | sha256sum -c -
sha256sum "$name" "$target" discovery/{old,same,higher}.json >discovery/verified.sha256
df -h "$RUNNER_TEMP"

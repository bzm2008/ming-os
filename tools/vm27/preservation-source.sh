#!/bin/bash
# Authenticate the exact old ISO before entering the fully disconnected guest lab.
set -Eeuo pipefail
[[ $GITHUB_REPOSITORY == bzm2008/ming-os ]]
case "$GITHUB_REF" in
    refs/heads/codex/ming-os-27-release) [[ $BASELINE == c04 || $BASELINE == preview1 ]] ;;
    refs/heads/codex/ming-os-27-0-1) [[ $MING_PRESERVE_2701 == 1 && $RUNNER_ENVIRONMENT == github-hosted ]] ;;
    *) exit 2 ;;
esac
[[ $GITHUB_ACTIONS == true && $RUNNER_TEMP == /home/runner/work/_temp ]]
key="$GITHUB_WORKSPACE/assets/trusted-keys/ota-release.minisign.pub"
echo "a6b66e6d1c7891479ac30e9ef79691a7b036f122421941b966c8295ddf91798a  $key" | sha256sum -c -
cd "$RUNNER_TEMP"
mkdir preservation
case "$BASELINE" in
    release23)
        # Private immutable CI artifact. No assertion of public OTA signature.
        echo '174185e33d284719b9a2bc6b987758f1a06419c4bee7518f564769b6436a9da4  release23/ming-os-27.0.0-amd64.iso' | sha256sum -c -
        ;;
    c04)
        # Byte-for-byte public capture from 3b254d1f. No production network request.
        manifest="$GITHUB_WORKSPACE/tools/vm27/preservation-c04.json"
        echo "3c2ae4cd9a833d0cc4c1777237df10dfc3d34464fbc27790d84b17df137c0641  $manifest" | sha256sum -c -
        jq 'del(.signature, .minisign_signature)' "$manifest" > c04.body
        jq -r '.signature' "$manifest" > c04.body.minisig
        minisign -Vm c04.body -p "$key"
        jq -e '.version=="27.0.0-rc.3" and .channel=="preview" and .architecture=="amd64" and
              .trusted_comment=="Ming OS OTA 27.0.0 RC3 public preview" and
              (.signature|split("\n")[2])==("trusted comment: "+.trusted_comment) and
              .build_id=="2700-rc3-840c035ac465-20261228T071309Z" and .size==1859053568 and
              .filename=="ming-os-27.0.0-rc.3-amd64.iso" and
              .checksum=="83c3a882c04bce82d7240f577bceb927eeb97e04679dba4ba6710244879ad3ad"' "$manifest"
        echo 'ffaf4ce3851277abf1e64960fb69d580a9c7eb2010e9e859ee21a7b699599db6  c04/build.json' | sha256sum -c -
        cp "$manifest" preservation/c04.json
        ;;
    preview1)
        root=https://github.com/bzm2008/ming-os/releases/download/v26.4.5-preview
        name=ming-os-26.4.5-preview.1-home-amd64-preview1.iso
        fetch() {
            curl --disable -fsSL --tlsv1.2 --proto '=https' --proto-redir '=https' \
                --retry 3 --retry-all-errors --connect-timeout 10 --max-time 240 "$@"
        }
        for item in SHA256SUMS SHA256SUMS.minisig; do
            fetch --max-filesize 262144 "$root/$item" -o "$item"
        done
        minisign -Vm SHA256SUMS -p "$key"
        [[ ! -e "$name" && ! -L "$name" ]]
        for number in 001 002 003; do
            fetch "$root/$name.part$number" -o part
            cat part >> "$name"
        done
        sha256sum --check --strict SHA256SUMS
        echo "b81e2ffc02336b297a2a470df57dfd4f315a985325ee6ebaf645c51ac78c629c  $name" | sha256sum -c -
        cp SHA256SUMS SHA256SUMS.minisig preservation/
        ;;
    *) exit 2 ;;
esac
df -h "$RUNNER_TEMP"

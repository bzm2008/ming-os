# Appended only to preservation_guest.COMMON in the installed disposable A.
[[ $PWD == /var/lib/ming-previous && $EUID == 0 && $tx == /home/.ming-ota/ab-transaction.json &&
   $(cat /sys/class/dmi/id/product_name) == MingQAPrevious && $(ls /sys/class/net) == lo ]] || exit 91
trap 'sync; systemctl poweroff --no-block' EXIT
umask 077
[[ $(cat /etc/ming-version) == 27.0.1 && $(cat /etc/ming-ota-slot) == A ]]
attempt=$(cat armed)
[[ -f armed && ! -L armed ]]
mv armed "$attempt-started"
dir=/home/.ming-ota/verified-media
key=/etc/ming-update/ota-release.minisign.pub
cli=/usr/local/bin/ming-update
bundle="$dir/candidate.ming-ota"
cd "$dir"
[[ $(stat -c %u:%a .) == 0:700 && $(realpath .) == "$dir" ]]
if [[ $attempt == first ]]; then
    [[ ! -e $tx && ! -L $tx && ! -e $bundle ]]
    echo '@DIGEST@  candidate.iso' | sha256sum --status -c -
    [[ $(findmnt -no FSTYPE -T /run) == tmpfs ]]
    tmp=$(mktemp -d /run/signedab.XXXXXXXX)
    # The only signing key is generated within the guest RAM filesystem.
    minisign -G -W -p lab.pub -s "$tmp/private" >/dev/null
    comment='Ming OS OTA private offline QA only @BUILD@'
    jq -n --arg comment "$comment" --argjson size "$(stat -c %s candidate.iso)" \
       '{schema:"ming.update.bundle.v1",version:"@NEXT@",build_id:"@BUILD@",update_type:"major",
         base_version:"27.0.1",payload:"candidate.iso",payload_size:$size,payload_sha256:"@DIGEST@",
         trusted_comment:$comment}' > canonical.json
    minisign -S -s "$tmp/private" -m canonical.json -x test.minisig -t "$comment" >/dev/null
    rm -- "$tmp/private"
    rmdir "$tmp"
    minisign -V -q -p lab.pub -m canonical.json -x test.minisig
    jq --rawfile sig test.minisig '. + {signature:$sig}' canonical.json > manifest.json
    tar -cf "$bundle" manifest.json candidate.iso
    sha256sum candidate.ming-ota > fingerprint
    echo PRESERVE_LAB_SIGNED >/dev/ttyS0
elif [[ $attempt == retry ]]; then
    [[ $(jq -er .status "$tx") == rolled_back ]]
    sha256sum --status -c fingerprint
else
    exit 3
fi
fingerprint=$(awk '{print $1}' fingerprint)
[[ $fingerprint =~ ^[a-f0-9]{64}$ ]]
# No system, user or builder trust store is modified. Only the child running
# the installed verifier sees the temporary public key in its private namespace.
isolated() {
    unshare --mount --propagation private -- /bin/bash -euc '
        mount --bind "$PWD/lab.pub" "$1"
        mount -o remount,bind,ro "$1"
        cmp "$PWD/lab.pub" "$1"
        shift
        exec "$@"
    ' child "$key" "$cli" "$@"
}
if [[ $attempt == first ]]; then
    # This identical valid test signature must fail with the release key.
    if "$cli" offline-stage --json "$bundle" --sha256 "$fingerprint" > wrong-key 2> diagnostic; then exit 4; fi
    jq -e '.ok==false and .reason=="signature_invalid"' wrong-key >/dev/null
    [[ ! -e $tx && ! -e /var/lib/ming-update/offline/staging.json ]]
    echo PRESERVE_WRONG_KEY_REJECTED >/dev/ttyS0
    # Change one payload byte in this synthetic QA archive only, not the ISO.
    /usr/bin/python3 -IB - "$bundle" <<'PY'
import os, sys, tarfile
with tarfile.open(sys.argv[1], "r:") as stream:
    position = stream.getmember("candidate.iso").offset_data + 32769
with open(sys.argv[1], "r+b", buffering=0) as stream:
    original = os.pread(stream.fileno(), 1, position)
    assert original == b"C"
    assert os.pwrite(stream.fileno(), b"X", position) == 1
    with open("offset", "x") as output:
        print(position, file=output)
PY
    if isolated offline-scan --json "$bundle" > damaged 2> diagnostic; then exit 5; fi
    jq -e '.ok==false and .reason=="payload_sha256_mismatch"' damaged >/dev/null
    printf C | dd of="$bundle" bs=1 seek="$(cat offset)" count=1 conv=notrunc status=none
    sha256sum --status -c fingerprint
    [[ ! -e $tx ]]
    echo PRESERVE_PAYLOAD_REJECTED >/dev/ttyS0
fi
isolated offline-scan --json "$bundle" > verified
jq -e '.ok and .version=="@NEXT@" and .build_id=="@BUILD@" and .payload_sha256=="@DIGEST@"' verified >/dev/null
echo PRESERVE_VALID_SIGNATURE >/dev/ttyS0
if ! isolated offline-stage --json "$bundle" --sha256 "$fingerprint" </dev/null > staged 2> diagnostic; then
    reason=OTHER
    if grep -Eq '空间不足|too small|insufficient expanded capacity' diagnostic; then reason=SPACE
    elif grep -Fq '个人资料可安全升级' diagnostic; then reason=ACCOUNT
    elif grep -Fq '签名验证失败' diagnostic; then reason=SIGNATURE
    fi
    echo "PRESERVE_ERROR_STAGE_$reason" >/dev/ttyS0
    exit 6
fi
echo '@KEY@  /etc/ming-update/ota-release.minisign.pub' | sha256sum --status -c -
jq -e '.status=="pending" and .previous_slot=="A" and .target_slot=="B" and
       .build_id=="@BUILD@" and .checksum=="@DIGEST@"' "$tx" >/dev/null
echo '@DIGEST@  /var/lib/ming-update/ab-staging/ming-os-27.0.2-offline.iso' | sha256sum --status -c -
echo "PRESERVE_STAGED $fingerprint" >/dev/ttyS0
# Keep the old client's side receipt independent of the A/B transaction.
if "$cli" offline-status > state && jq -e '.ok and .status=="staged" and .build_id=="@BUILD@"' state >/dev/null; then
    echo PRESERVE_STATUS_OK >/dev/ttyS0
elif [[ -f /var/lib/ming-update/offline/staging.json && ! -s /var/lib/ming-update/offline/staging.json ]] &&
        jq -e '.ok==false and .status=="failed"' state >/dev/null; then
    echo PRESERVE_STATUS_EMPTY_RECORD >/dev/ttyS0
else
    exit 7
fi

# Appended to preservation_guest.COMMON only in a stopped private VM.
[[ $PWD == /var/lib/ming-previous && $EUID == 0 && -f armed && ! -L armed ]]
trap 'sync; systemctl poweroff --no-block' EXIT
umask 077
attempt=$(cat armed)
mv armed "$attempt-started"
case "$attempt" in
    first)
        bundle="/home/ming/本地更新/candidate.ming-ota"
        [[ $(findmnt -nro UUID -T "$bundle") == "$(findmnt -nro UUID -T /home)" ]]
        ;;
    unplug|second)
        for ((i=0;i<120;i++)); do
            if [[ -b /dev/sda ]]; then break; fi
            sleep .25
        done
        [[ $(lsblk -dnro TRAN /dev/sda) == usb && $(cat /sys/class/block/sda/ro) == 1 ]]
        [[ $(blkid -p -s TYPE -o value /dev/sda) == iso9660 ]]
        mkdir -m700 /run/qa-usb
        mount -t iso9660 -o ro,nodev,nosuid,noexec /dev/sda /run/qa-usb
        bundle=/run/qa-usb/candidate.ming-ota
        [[ $(findmnt -nro SOURCE -T "$bundle") == /dev/sda ]]
        ;;
    *) exit 4 ;;
esac
[[ -f $bundle && ! -L $bundle && $(realpath "$bundle") == "$bundle" ]]
key=/etc/ming-update/ota-release.minisign.pub
if [[ $attempt == first ]]; then
    if /usr/local/bin/ming-update offline-scan --json "$bundle" >wrong 2>diagnostic; then exit 5; fi
    jq -e '.ok==false and .reason=="signature_invalid"' wrong >/dev/null
    [[ ! -e $tx && ! -e /var/lib/ming-update/offline/staging.json ]]
    echo PRESERVE_WRONG_KEY_REJECTED >/dev/ttyS0
fi
# Only the child process tree sees this ephemeral public key.
unshare --mount --propagation private -- /bin/bash -euc '
    mount --bind "$PWD/lab.pub" "$1"
    mount -o remount,bind,ro "$1"
    cmp "$PWD/lab.pub" "$1"
    exec /usr/bin/python3 -IB meter.py "$2" "$3"
' child "$key" "$bundle" "$attempt" >/dev/ttyS0
echo '@KEY@  /etc/ming-update/ota-release.minisign.pub' | sha256sum --status -c -
if mountpoint -q /run/qa-usb; then umount /run/qa-usb; fi
echo PRESERVE_STAGE_FINISHED >/dev/ttyS0

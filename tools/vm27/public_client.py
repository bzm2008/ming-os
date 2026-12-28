"""Inputs and assertions for one installed legacy -> published C04 upgrade.

The host authenticates the exact public bytes. Guest curl replay is scoped to
the tested processes, with no guest NIC, test keys or patched OTA binaries.
"""
import hashlib
import json
from pathlib import Path
import re

MANIFEST = '3c2ae4cd9a833d0cc4c1777237df10dfc3d34464fbc27790d84b17df137c0641'
PUBLIC = '/var/lib/ming-public-qa'
CACHE = '/var/cache/ming-update'
KEY = 'a6b66e6d1c7891479ac30e9ef79691a7b036f122421941b966c8295ddf91798a'

CURL = r"""#!/bin/bash
set -eu
[[ $(cat /sys/class/dmi/id/product_name) == MingQAUpgrade && $(ls /sys/class/net) == lo ]]
case "${!#}" in
    'https://ming.sca-hub.cn/api/onion-update/check?version=26.4.5-preview.1&channel=preview') file=old ;;
    'https://ming.sca-hub.cn/api/onion-update/check?version=27.0.0-rc.3&channel=preview') file=same ;;
    *) exit 22 ;;
esac
cd /var/lib/ming-public-qa
echo "@MANIFEST@  $file.json" | sha256sum -c --status -
exec cat "$file.json"
"""

COMMON = r"""
cd /
export PATH=/var/lib/ming-public-qa:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
cli=/usr/local/bin/ming-update
[[ $(ls /sys/class/net) == lo && $(id -u aaccept) == 19872 ]]
echo '@KEY@  /etc/ming-update/ota-release.minisign.pub' | sha256sum -c --status -
user_cli() { runuser -u aaccept -- env PATH="$PATH" HOME=/home/aaccept "$cli" "$@"; }
cache=/home/aaccept/.cache/ming-update
config=/home/aaccept/.config/ming-update/config.json
check_config() {
    jq -e '.channel=="preview" and .auto_check==false and .auto_download==false and
        .verify_checksum==true and .update_server=="https://ming.sca-hub.cn" and
        .api_endpoint=="/api/onion-update"' "$1" >/dev/null
}
"""
APPLY = r"""
step=public-config
report
[[ $(stat -c %u /home/aaccept) == 19872 ]]
[[ $(cat /etc/ming-version) == 26.4.5-preview.1 ]]
printf '\npreview\nfalse\nfalse\n' | user_cli config
printf '\npreview\nfalse\nfalse\n' | "$cli" config
check_config "$config"
check_config /etc/ming-update/config.json
step=public-check
report
user_cli check
[[ $(cat "$cache/checked-manifest.sha256") == @MANIFEST@ ]]
echo "@MANIFEST@  $cache/update_info.json" | sha256sum -c --status -
jq -e '.source=="production" and .available and .ready and .version=="@VERSION@"' "$cache/check-result.json" >/dev/null
step=public-apply
report
"$cli" apply --manifest "$cache/update_info.json" --sha256 @MANIFEST@ >/var/lib/ming-acceptance/stage.log 2>&1
step=public-verify
report
jq -e '.status=="staged" and .download_source=="cache" and .source=="production" and
       .checksum=="@DIGEST@" and .version=="@VERSION@" and .build_id=="@BUILD@" and
       .home_preservation.strategy=="ab_slot"' /etc/ming-update/state.json >/dev/null
[[ ! -e "$cache/update_info.json" && ! -e /var/cache/ming-update/update_info.json ]]
"""

RECHECK = r"""
set -euo pipefail
trap 'echo "MING_PUBLIC_RECHECK_FAILED_AT_$LINENO" >/dev/ttyS0' ERR
[[ $(cat /sys/class/dmi/id/product_name) == MingQAUpgrade && $(cat /etc/ming-ota-slot) == B ]]
[[ $(cat /etc/ming-version) == 27.0.0-rc.3 ]]
""" + COMMON + r"""
check_config "$config"
user_cli check
jq -e '.available==false and .source=="production" and .version==""' "$cache/check-result.json" >/dev/null
[[ ! -e "$cache/update_info.json" && ! -e "$cache/checked-manifest.sha256" ]]
echo MING_PUBLIC_CURRENT_SUPPRESSED >/dev/ttyS0
# Call the actual installed route function with a hypothetical higher version.
# Sourcing the help command defines its functions without mutating the OS version.
source "$cli" help >/dev/null
higher=/var/lib/ming-public-qa/higher.json
verify_signed_ota_manifest "$higher"
target=$(jq -er .version "$higher")
build=$(jq -er .build_id "$higher")
[[ $target == "$(current_version)" && $build == "$(current_build_id)" ]]
validate_update_route 26.4.5-preview.1 "$target" "" "$build"
if validate_update_route 27.0.0-rc.4 "$target" "" "$build"; then exit 12; fi
echo MING_PUBLIC_DOWNGRADE_REJECTED >/dev/ttyS0
"""


def render(script):
    return script.replace('@MANIFEST@', MANIFEST).replace('@KEY@', KEY)


def driver(legacy):
    start = legacy.index('export MING_OTA_AB_TRUSTED_STAGING_ROOT=')
    end = legacy.index('step=receipt', start)
    return legacy[:start] + render(COMMON + APPLY) + legacy[end:]


def prepare(g, media, slot):
    assert not g.exists(PUBLIC)
    g.mkdir_mode(PUBLIC, 0o755)
    for label in (('old',) if slot == 'A' else ('same', 'higher')):
        raw = (media.parent/'discovery'/(label+'.json')).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == MANIFEST
        dest = PUBLIC+'/'+label+'.json'
        g.write(dest, raw)
        g.chmod(0o644, dest)
    g.write(PUBLIC+'/curl', render(CURL).encode())
    g.chmod(0o755, PUBLIC+'/curl')
    if slot == 'B':
        g.write(PUBLIC+'/check', render(RECHECK).encode())
        g.chmod(0o600, PUBLIC+'/check')
    assert g.checksum('sha256', '/etc/ming-update/ota-release.minisign.pub') == KEY


def preload(g, image, receipt):
    g.mkdir_p(CACHE)
    g.chmod(0o755, CACHE)
    target = CACHE+'/'+image.name+'.'+receipt['iso_sha256']+'.tmp'
    assert not g.exists(target)
    g.upload(str(image), target)
    g.chmod(0o600, target)
    assert g.checksum('sha256', target) == receipt['iso_sha256']


def audit(vm, g, name, slot_a):
    config = '/aaccept/.config/ming-update/config.json'
    data = json.loads(g.read_file(config))
    assert g.stat(config)['uid'] == 19872
    assert data['channel'] == 'preview' and data['auto_check'] is data['auto_download'] is False
    assert data['verify_checksum'] is True
    assert data['update_server'] == 'https://ming.sca-hub.cn' and data['api_endpoint'] == '/api/onion-update'
    owner, = g.glob_expand('/*/qa-owner-note.txt')
    assert g.read_file(str(Path(owner).parent/'.config/ming-os/oobe-account-done')) == b'configured\n'
    evidence = {'preferences': {key: data[key] for key in ('channel','auto_check','auto_download','verify_checksum')},
                'owner_completion_retained': True, 'config_uid': 19872}
    if name == 'pending':
        g.umount_all()
        g.mount_ro(slot_a, '/')
        state = json.loads(g.read_file('/etc/ming-update/state.json'))
        assert state['status'] == 'staged' and state['download_source'] == 'cache'
        evidence['legacy_cli'] = {k: state[k] for k in (
            'status', 'source', 'download_source', 'version', 'build_id', 'checksum', 'download_time')}
        log = g.read_file('/var/lib/ming-acceptance/stage.log').decode(errors='replace')
        safe = [line for line in log.splitlines() if re.fullmatch(
            r'\[INFO\] (?:当前版本：26\.4\.5-preview\.1|更新来源：production|发现新版本：27\.0\.0-rc\.3|'
            r'正在下载 27\.0\.0-rc\.3|SHA256 校验通过。|新系统已写入非活动槽；旧槽仍是失败回退目标。)',line)]
        (vm.out/'installed-client.txt').write_text('\n'.join(safe)+'\n')
    else:
        boot = {'confirmed':'upgraded','persisted':'confirmed-return'}[name]
        serial = (vm.work/(boot+'.serial')).read_bytes()
        failed = re.findall(rb'MING_PUBLIC_RECHECK_FAILED_AT_([0-9]+)', serial)
        assert not failed, ('client recheck failed at line', failed)
        for label in ('CURRENT_SUPPRESSED','DOWNGRADE_REJECTED'):
            assert serial.count(('MING_PUBLIC_'+label).encode()) == 1, label
        evidence.update(same_version_check='no offer', higher_version_route='rejected 27.0.0-rc.4 -> rc.3')
    (vm.out/(name+'-public.json')).write_text(json.dumps(evidence, indent=2))

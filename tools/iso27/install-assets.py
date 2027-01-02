"""Stage existing, audited 26-series assets without invoking the Xfce provisioner."""
from pathlib import Path
import re
import subprocess
import sys

root = Path(sys.argv[1])
if not root.is_absolute() or root.resolve() == Path('/') or not root.is_dir():
    raise SystemExit('requires a separate staging root')
base = Path('modules/01_base.sh').read_text()
desktop = Path('modules/03_desktop.sh').read_text()


def heredoc(source, key):
    pattern = rf"<<\s*'{key}'\n(.*?)^{key}$"
    result, = re.findall(pattern, source, re.M | re.S)
    return result


def write(path, data, script=False):
    dest = root / path.lstrip('/')
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(data)
    dest.chmod(0o755 if script else 0o644)
    if script:
        subprocess.run(['bash','-n',dest],check=True)


mods = '/usr/lib/x86_64-linux-gnu/calamares/modules/ming-installer-target-receipt/'
write(mods+'main.py',heredoc(desktop,'TARGETRECEIPTPY'))
write(mods+'module.desc',heredoc(desktop,'TARGETRECEIPTDESC'))
write('/usr/lib/ming-os/sfdisk-live',heredoc(base,'SFDISKWRAPPER'),True)
partition_types = heredoc(base, "MINGFIXPARTTYPES")
# A duplicate or missing label on the selected disk must never let a global
# by-partlabel match cause a write to another attached Ming installation.
anchor = '    disk="$(part_disk "${part}")"\n'
if partition_types.count(anchor) != 1:
    raise ValueError("installer partition identity guard requires review")
partition_types = partition_types.replace(anchor, anchor +
    '    /usr/bin/python3 -IB /usr/lib/ming-os/drive-policy.py "$disk" || '
    'fail_partition_types "partition outside the selected system disk"\n')
write('/usr/local/sbin/ming-fix-partition-types', partition_types, True)
for key, filename in [('DIAGUPLOAD','bin/ming-diagnostic-upload'),
                      ('DIAGBUNDLE','bin/ming-diagnostic-bundle')]:
    write('/usr/local/'+filename,heredoc(base,key),True)
auth=heredoc(desktop,'MINGAUTHORIZE')
# Keep package management behind the exact Polkit command whitelist.
auth=auth[:auth.index('    edit)')] + auth[auth.index('    store)'):]
needle = 'if output="$(pkexec "${command[@]}" 2>&1)"; then'
assert auth.count(needle)==1
auth = auth.replace(needle, 'if [[ "${route}" == store ]]; then exec pkexec "${command[@]}"; fi\n'+needle)
write('/usr/local/bin/ming-authorized-action',auth,True)
identity=heredoc(base,'MINGIDENTITY')
start=identity.index('write_ota_ready_layout()')
layout=identity[start:identity.index('\nwrite_file() {',start)]
boot=identity[identity.index('kernel="$(find "${target}/boot" -maxdepth 1',identity.index('ensure_kernel_boot_links\n')):identity.index('# The Live root already carries')]
# ISO27 extracts and executes this specific fresh-install boot template from
# the 26-series module. Adjust the extracted menu, not the historical module:
# /etc/default/grub alone cannot change these explicitly generated linux lines.
def ming27_fresh_grub_template(boot):
    legacy = "quiet loglevel=3 systemd.show_status=false"
    normal = "quiet splash systemd.show_status=auto"
    diagnostic = "nosplash systemd.show_status=true"
    expected_compat = ("Ming OS (Safe Graphics)", "Ming OS (Old Intel / ThinkPad / MacBook)")
    pattern = r"(?ms)^[ \t]*menuentry '([^']+)'[^\n]*\n.*?^[ \t]*}\n"

    for name, slots in (("TARGETGRUBENTRY", True), ("TARGETGRUBSINGLE", False)):
        start = f"<<'{name}'\n"
        end = f"\n{name}\n"
        if boot.count(start) != 1 or boot.count(end) != 1:
            raise ValueError("fresh boot GRUB template changed; review required")
        section_start = boot.index(start) + len(start)
        section_end = boot.index(end, section_start)
        section = boot[section_start:section_end]
        regular = ("Ming OS", "Ming OS slot A", "Ming OS slot B") if slots else ("Ming OS",)
        compat = expected_compat + (("Ming OS (Radeon Legacy Recovery)",
                                     "Ming OS (Radeon GCN Recovery SI/CIK)") if slots else ())
        matches = list(re.finditer(pattern, section))
        if tuple(m.group(1) for m in matches) != regular + compat:
            raise ValueError("fresh boot menu entries/order changed; review required")
        replacements = {}
        extra = []
        for item in matches:
            title, entry = item.group(1), item.group(0)
            if entry.count(legacy) != 1:
                raise ValueError("fresh boot kernel flags changed; review required")
            if title in regular:
                replacements[entry] = entry.replace(legacy, normal)
                if (slots and title != "Ming OS") or not slots:
                    # Clone each slot's own kernel, initramfs and UUID. Never
                    # change the old slot title used by saved_entry/next_entry.
                    extra.append(entry.replace(f"menuentry '{title}'",
                                               f"menuentry '{title} - Show startup messages'")
                                 .replace(legacy, diagnostic)
                                 .replace(" rd.udev.log_level=3", "")
                                 .replace(" vt.global_cursor_default=0", ""))
            else:
                replacements[entry] = entry.replace(legacy, "nosplash " + legacy)
        for entry, replacement in replacements.items():
            section = section.replace(entry, replacement, 1)
        end_submenu = "}\nEOF"
        if not section.endswith(end_submenu):
            raise ValueError("missing fresh boot submenu terminator")
        section = section[:-len(end_submenu)] + "".join(extra) + end_submenu
        boot = boot[:section_start] + section + boot[section_end:]
    return boot


write('/usr/lib/ming-os/layout27.sh',layout+ming27_fresh_grub_template(boot),True)

write('/usr/share/polkit-1/actions/org.mingos.store.manage.policy',heredoc(desktop,'MINGSTOREPOLICY'))

# Run network repair without a privileged graphical window or a shared /tmp log.
network = heredoc(base, 'NETREPAIR')
network = network[:network.index('rfkill unblock all')]
network = network.replace('LOG="/tmp/ming-network-repair.log"', 'umask 077\nLOG=/var/log/ming-network-repair.log')
network = network.replace('mkdir -p /tmp', '[[ $EUID == 0 && $# == 1 ]] || exit 2')
write('/usr/local/bin/ming-network-repair', network, True)
write('/etc/polkit-1/rules.d/50-ming-network.rules', heredoc(base, 'MINGNETWORKPOLICY'))
write('/usr/local/sbin/ming-radio-repair', heredoc(base, 'RADIOREPAIR'), True)

apps = Path('modules/02_apps.sh').read_text()
write('/usr/local/sbin/ming-input-control', heredoc(apps, 'MINGINPUTCONTROL'), True)
write('/usr/local/bin/ming-fcitx5-watchdog', heredoc(apps, 'MINGFCITXWATCHDOG'), True)

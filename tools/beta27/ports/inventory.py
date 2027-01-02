"""Compare only signed Debian candidate availability. Do not install a foreign package."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

PLATFORMS = {'amd64': ('linux-image-amd64', 'grub-efi-amd64-bin'),
             'loong64': ('linux-image-loong64', 'grub-efi-loong64-bin'),
             'arm64': ('linux-image-arm64', 'grub-efi-arm64-bin'),
             'riscv64': ('linux-image-riscv64', 'grub-efi-riscv64-bin')}
KEYRING='/usr/share/keyrings/debian-archive-keyring.gpg'
BUILD_TOOLS='''qemu-system-misc qemu-system-loongarch64 qemu-system-arm qemu-system-riscv qemu-user
 qemu-user-static qemu-efi-loongarch64 qemu-efi-loong64 qemu-efi-aarch64
 gcc-loongarch64-linux-gnu libc6-dev-loong64-cross binutils-loongarch64-linux-gnu
 gcc-aarch64-linux-gnu gcc-riscv64-linux-gnu meson ninja-build debootstrap mmdebstrap'''.split()
RUNTIME='''busybox-static systemd-sysv libgtk-4-1 libgtk-3-0t64 libc6 libxcb1 libx11-6
 libadwaita-1-0 libpangocairo-1.0-0 libfreetype6 libsystemd0 libpam0g libxcb-composite0
 libxcb-damage0 libxcb-randr0 librsvg2-common ffmpeg mpv firmware-linux-free
 libime-bin fcitx5-pinyin fcitx5-config-qt fcitx5-rime ddcutil mesa-vulkan-drivers linux-image-loongarch64
 grub-efi-loongarch64-bin grub-efi-loongarch64 grub-efi-loong64
 firefox chromium nodejs npm libreoffice python3-openpyxl python3-docx'''.split()
DEV='''libxcb1-dev libxcb-randr0-dev libxcb-render0-dev libxcb-composite0-dev libxcb-damage0-dev
 libfreetype-dev libfontconfig-dev libsystemd-dev libx11-dev libpam0g-dev libaudit-dev
 libcap-ng-dev libselinux1-dev libcairo2-dev libpango1.0-dev libgtk-4-dev libadwaita-1-dev'''.split()


def parse_candidates(text):
    result={}
    name=None
    for line in text.splitlines():
        if line and not line.startswith(' ') and line.endswith(':'):
            name=line.split(':')[0]
        elif name and line.strip().startswith('Candidate:'):
            value=line.split(':',1)[1].strip()
            if value and value!='(none)':
                result[name]=value
            name=None
    return result


def main():
    assert os.environ.get('GITHUB_ACTIONS')=='true' and Path('/.dockerenv').is_file()
    out=Path('/tmp/ports-check')
    out.mkdir()
    common=set(Path('tools/iso27/packages').read_text().split())-{
        'linux-image-amd64','grub-pc-bin','grub-efi-amd64-bin','intel-microcode','amd64-microcode'}
    summary={}
    for suite in ('trixie','forky','sid'):
        targets=list(PLATFORMS) if suite!='sid' else ['amd64','loong64']
        if suite=='trixie':
            targets=['amd64','arm64','riscv64']
        with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
            base=Path(tmp)
            base.chmod(0o755)
            (base/'lists/partial').mkdir(parents=True)
            (base/'status').touch()
            (base/'port.list').write_text(
                'deb [signed-by='+KEYRING+' arch='+','.join(targets)+'] https://deb.debian.org/debian '
                +suite+' main contrib non-free-firmware\n')
            opts=['-o','Dir::Etc::sourcelist='+str(base/'port.list'),'-o','Dir::Etc::sourceparts=-',
                  '-o','Dir::State::lists='+str(base/'lists'),'-o','Dir::State::status='+str(base/'status'),
                  '-o','Dir::Cache::pkgcache=','-o','Dir::Cache::srcpkgcache=','-o','Acquire::Retries=3',
                  '-o','Acquire::Languages=none','-o','APT::Update::Error-Mode=any']
            for a in targets:
                opts+=['-o','APT::Architectures::='+a]
            subprocess.run(['apt-get',*opts,'update','-qq'],check=True,timeout=420)
            index,=(base/'lists').glob('*_InRelease')
            architectures=re.search('^Architectures: (.+)$',index.read_text(),re.MULTILINE)[1].split()
            data={'architectures':architectures,'candidates':{}}
            for arch in targets:
                if arch not in architectures:
                    continue
                packages=common|set(PLATFORMS[arch])|set(RUNTIME)|set(DEV)
                if arch=='amd64':
                    packages.update(BUILD_TOOLS)
                rows=subprocess.check_output(['apt-cache',*opts,'-o','APT::Architecture='+arch,'policy',
                    *sorted(packages)],stderr=subprocess.PIPE,timeout=120,universal_newlines=True)
                values=parse_candidates(rows)
                assert len(values)>40 and 'libc6' in values
                item={'available':values,'missing_base':sorted(common-values.keys()),
                      'missing_build':sorted(set(DEV)-values.keys()),
                      'missing_boot':sorted(set(PLATFORMS[arch])-values.keys())}
                data['candidates'][arch]=item
                print(suite,arch,len(values),'candidates',item['missing_base'],item['missing_build'],item['missing_boot'],flush=True)
            summary[suite]=data
            (out/'debian.json').write_text(json.dumps(summary,sort_keys=True,indent=2))


if __name__=='__main__':
    main()

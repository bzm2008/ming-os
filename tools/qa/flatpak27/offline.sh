#!/bin/bash
# Run only as an ordinary user in a disposable Debian 13 VM with working
# Flatpak sandbox support. All repositories, keys, apps and data are temporary.
set -euo pipefail
if [[ $(id -u) == 0 ]]; then
  echo 'Run as an ordinary VM test user, not root.' >&2
  exit 2
fi
for command in flatpak ostree gpg gcc python3 dbus-run-session; do
  command -v "$command" >/dev/null
done
root=$(cd "$(dirname "$0")/../../.." && pwd)
fixture=$(mktemp -d /tmp/ming-flatpak27-XXXXXXXX)
trap 'gpgconf --kill gpg-agent >/dev/null 2>&1 || true; rm -rf -- "$fixture"' EXIT
export HOME="$fixture/home"
export XDG_DATA_HOME="$HOME/.local/share" XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="$HOME/.cache"
export XDG_RUNTIME_DIR="$fixture/session" FLATPAK_USER_DIR="$HOME/.local/share/flatpak"
export FLATPAK_SYSTEM_DIR="$fixture/system-flatpak" GNUPGHOME="$fixture/gnupg"
mkdir -p "$HOME" "$XDG_DATA_HOME" "$XDG_CONFIG_HOME" "$XDG_CACHE_HOME" "$XDG_RUNTIME_DIR" "$GNUPGHOME" "$FLATPAK_SYSTEM_DIR"
chmod 0700 "$HOME" "$GNUPGHOME" "$XDG_RUNTIME_DIR"
arch=$(flatpak --default-arch)
gpg --batch --pinentry-mode loopback --passphrase '' --quick-generate-key 'Ming Fixture <fixture@example.invalid>' ed25519 sign 1d
key=$(gpg --batch --with-colons --fingerprint 'fixture@example.invalid' | awk -F: '$1=="fpr" {print $10; exit}')
gpg --batch --export "$key" > "$fixture/public.gpg"
mkdir -p "$fixture/runtime/files" "$fixture/runtime/usr/bin" "$fixture/runtime/usr/lib"
ln -s lib "$fixture/runtime/usr/lib64"
ln -s lib "$fixture/runtime/usr/lib32"
cat > "$fixture/runtime/metadata" <<'EOF'
[Runtime]
name=org.ming.FixturePlatform
EOF
# ldconfig is usually static in Debian. No external SDK or large runtime download.
cp "$(command -v ldconfig || echo /sbin/ldconfig)" "$fixture/runtime/usr/bin/ldconfig"
flatpak build-export --runtime --gpg-sign="$key" --gpg-homedir="$GNUPGHOME" "$fixture/repo" "$fixture/runtime" stable
flatpak remote-add --user --gpg-import="$fixture/public.gpg" fixture "file://$fixture/repo"
flatpak install --user --noninteractive --no-related fixture "runtime/org.ming.FixturePlatform/$arch/stable"

build_app() {
  local id=$1 version=$2 folder="$fixture/build-$1-$2" repository=$3
  shift 3
  mkdir -p "$folder/files/bin" "$folder/files/share/applications"
  cat > "$folder/metadata" <<EOF
[Application]
name=$id
runtime=org.ming.FixturePlatform/$arch/stable
sdk=org.ming.FixturePlatform/$arch/stable
EOF
  cat > "$folder/program.c" <<'EOF'
#include <stdio.h>
#include <stdlib.h>
int main(void) {
    const char *data = getenv("XDG_DATA_HOME");
    if (!data) return 10;
    char path[4096];
    if (snprintf(path, sizeof(path), "%s/ming-flatpak-marker", data) >= (int)sizeof(path)) return 11;
    FILE *marker = fopen(path, "w");
    if (!marker) return 12;
    fputs(VERSION "\n", marker);
    return fclose(marker) == 0 ? 0 : 13;
}
EOF
  gcc -static -Os -DVERSION=\""$version"\" "$folder/program.c" -o "$folder/files/bin/fixture"
  cat > "$folder/files/share/applications/$id.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Ming Fixture
Exec=fixture
Categories=Utility;
EOF
  flatpak build-finish --command=fixture "$folder"
  flatpak build-export "$@" "$repository" "$folder" stable
}
build_app org.ming.RemoteFixture v1 "$fixture/repo" --gpg-sign="$key" --gpg-homedir="$GNUPGHOME"
build_app org.ming.BundleFixture bundle "$fixture/localrepo"
flatpak build-bundle "$fixture/localrepo" "$fixture/local.flatpak" org.ming.BundleFixture stable
flatpak build-bundle --repo-url="https://unknown.example/repo" "$fixture/localrepo" "$fixture/with-origin.flatpak" org.ming.BundleFixture stable
cat > "$fixture/remote.flatpakref" <<EOF
[Flatpak Ref]
Version=1
Name=org.ming.RemoteFixture
Branch=stable
Url=file://$fixture/repo
RuntimeRepo=https://example.invalid/should-never-fetch.flatpakrepo
SuggestRemoteName=should-not-exist
GPGKey=not-a-trust-anchor
EOF
sed "s|Url=file://$fixture/repo|Url=https://example.invalid/untrusted|" "$fixture/remote.flatpakref" > "$fixture/unknown.flatpakref"
export PYTHONPATH="$root/apps/ming-compat" MING_FLATPAK_FIXTURE="$fixture"

# Use a temporary D-Bus session for each phase of the application lifecycle.
cat > "$fixture/scenario.py" <<'PY'
import os
from pathlib import Path
import subprocess
import sys
import time
import json

import flatpak27 as fp
from packages import Problem, inspect

folder = Path(os.environ['MING_FLATPAK_FIXTURE'])

def marker(item):
    return Path.home() / '.var' / 'app' / item['app_id'] / 'data' / 'ming-flatpak-marker'

def run_and_read(item, expected):
    fp.launch_app(item)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if marker(item).exists() and marker(item).read_text().strip() == expected:
            return
        time.sleep(0.1)
    raise RuntimeError('The sandboxed fixture did not write its expected marker: ' + expected)

def install(filename):
    review = inspect(folder / filename)
    assert review.route == 'flatpak', review.description
    installed = fp.install_ref(review)
    assert any(candidate['ref'] == installed['ref'] and candidate['commit'] == installed['commit']
               for candidate in fp.list_apps())
    desktop = Path(os.environ['FLATPAK_USER_DIR'])/'exports/share/applications'/f"{installed['app_id']}.desktop"
    assert desktop.exists(), 'Missing exported desktop entry'
    return installed

phase = sys.argv[1]
if phase == 'first':
    assert inspect(folder/'unknown.flatpakref').route == 'store'
    assert inspect(folder/'with-origin.flatpak').route == 'store'
    local = install('local.flatpak')
    assert not local['can_update']
    run_and_read(local, 'bundle')
    fp.remove_app(local)
    assert marker(local).read_text().strip() == 'bundle'
    assert not any(candidate['ref'] == local['ref'] for candidate in fp.list_apps())
    remote = install('remote.flatpakref')
    assert remote['can_update']
    run_and_read(remote, 'v1')
    assert not fp.inspect_update(remote)['available']
    (folder/'installed.json').write_text(json.dumps(remote))
    assert not any('should-not-exist' in r for r in subprocess.check_output(['flatpak', 'remotes', '--user', '--columns=name'], text=True).splitlines())
    print('PASS: unknown source, origin bundle rejection, user-scoped bundle and signed reference, sandbox launch, removal and personal data retention')
else:
    item = json.loads((folder/'installed.json').read_text())
    review = fp.inspect_update(item)
    assert review['available'], review
    try:
        fp.update_app(dict(review, commit='0'*64))
    except Problem:
        pass
    else:
        raise RuntimeError('A changed version review was accepted')
    updated = fp.update_app(review)
    assert updated['commit'] == review['commit'] and updated['commit'] != item['commit']
    run_and_read(updated, 'v2')
    fp.remove_app(updated)
    assert marker(updated).read_text().strip() == 'v2'
    assert fp.list_apps() == []
    print('PASS: signed update reviewed and pinned to its commit, altered review rejected, sandbox launch and removal')
PY

dbus-run-session -- /usr/bin/python3 "$fixture/scenario.py" first
build_app org.ming.RemoteFixture v2 "$fixture/repo" --gpg-sign="$key" --gpg-homedir="$GNUPGHOME"
dbus-run-session -- /usr/bin/python3 "$fixture/scenario.py" second

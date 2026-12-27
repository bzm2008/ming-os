#!/usr/bin/env bash
set -euo pipefail

echo "[09_ai_services] Installing on-demand Ming D-Bus services"
system_dir="${1:-/tmp/ming-build/system}"

# GNOME Keyring provides the desktop session's D-Bus-activated Secret Service.
apt-get install -y python3-dbus python3-aiohttp python3-gi gir1.2-gtk-4.0 \
    libglib2.0-bin libsecret-tools gnome-keyring

install -d -m 0755 \
    /usr/local/lib/ming-os \
    /usr/share/dbus-1/services \
    /usr/lib/systemd/user

install -m 0755 "${system_dir}/ming-ai/ming-ai" /usr/local/lib/ming-os/ming-ai
install -m 0644 "${system_dir}/ming-ai/ming_sca.py" /usr/local/lib/ming-os/ming_sca.py
for module in ming_beta ming_beta_manifest; do
    install -m 0644 "${system_dir}/ming-ai/$module.py" "/usr/local/lib/ming-os/$module.py"
done
install -m 0644 "${system_dir}/ming-ai/ming-ai.service" /usr/lib/systemd/user/ming-ai.service
install -m 0644 "${system_dir}/ming-ai/os.ming.AI1.service" /usr/share/dbus-1/services/os.ming.AI1.service

install -m 0755 "${system_dir}/ming-sentinel/ming-sentinel" /usr/local/lib/ming-os/ming-sentinel
install -m 0644 "${system_dir}/ming-sentinel/ming-sentinel.service" /usr/lib/systemd/user/ming-sentinel.service
install -m 0644 "${system_dir}/ming-sentinel/os.ming.Sentinel1.service" /usr/share/dbus-1/services/os.ming.Sentinel1.service

echo "[09_ai_services] Installed; units remain D-Bus activated, not enabled"

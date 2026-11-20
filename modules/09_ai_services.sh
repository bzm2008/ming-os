#!/usr/bin/env bash
set -euo pipefail

echo "[09_ai_services] Installing on-demand Ming D-Bus services"
system_dir="/tmp/ming-build/system"

apt-get install -y python3-dbus

install -d -m 0755 \
    /usr/local/lib/ming-os \
    /usr/share/dbus-1/services \
    /usr/lib/systemd/user

install -m 0755 "${system_dir}/ming-ai/ming-ai" /usr/local/lib/ming-os/ming-ai
install -m 0644 "${system_dir}/ming-ai/ming-ai.service" /usr/lib/systemd/user/ming-ai.service
install -m 0644 "${system_dir}/ming-ai/os.ming.AI1.service" /usr/share/dbus-1/services/os.ming.AI1.service

install -m 0755 "${system_dir}/ming-sentinel/ming-sentinel" /usr/local/lib/ming-os/ming-sentinel
install -m 0644 "${system_dir}/ming-sentinel/ming-sentinel.service" /usr/lib/systemd/user/ming-sentinel.service
install -m 0644 "${system_dir}/ming-sentinel/os.ming.Sentinel1.service" /usr/share/dbus-1/services/os.ming.Sentinel1.service

echo "[09_ai_services] Installed; units remain D-Bus activated, not enabled"

#!/usr/bin/env bash
set -euo pipefail

readonly source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
readonly tree_dir="$(cd -- "${source_dir}/../.." && pwd -P)"
readonly destination=/usr/local/lib/ming-os/ming-agent
readonly tick_unit=ming-agent-workspace-tick

check_sources() {
    local file
    for file in package.json lib/workspace-tick.mjs lib/workspace-store.mjs lib/sca-account.mjs lib/feed-runtime.mjs lib/connector-catalog.mjs lib/connector-mcp.mjs lib/connector-mcp-oauth.mjs lib/connector-link.mjs lib/connector-feishu-link.mjs lib/im-binding.mjs lib/wechat-binding.mjs lib/wechat-ilink.mjs bin/connector.mjs .pi/extensions/ming-search.ts \
        bin/stage-office.sh lib/office-export.mjs office/ming-export.py .pi/extensions/ming-office.ts \
        lib/computer-tool.mjs app-chat/{computer.mjs,computer-web.mjs,computer-native.mjs,computer-linux.py} \
        app-chat/assets/ming-tea-icon.png app-chat/{main.mjs,preload.cjs,index.html,styles.css,app.js,conversation.mjs,shell-security.mjs,workspace-view.mjs,settings.mjs,settings.css,dom.mjs,reactions.mjs,reactions.css,pet.mjs,pet.css,nested-corners.mjs}; do
        if [[ ! -f "${source_dir}/${file}" || ! -r "${source_dir}/${file}" ||
              ! -s "${source_dir}/${file}" || -L "${source_dir}/${file}" ]]; then
            printf 'Ming Assistant is missing or cannot use %s\n' "${file}" >&2
            return 1
        fi
    done
}

case "$#:${1:-}" in
    0:) install_services=true ;;
    1:--image) install_services=false ;; # Module 09 installs the services during the image build.
    1:--check-sources) check_sources; exit ;;
    *) printf 'Usage: %s [--check-sources|--image]\n' "$0" >&2; exit 2 ;;
esac
check_sources

readonly stage="$(mktemp -d /tmp/ming-agent-install.XXXXXXXX)"
trap 'rm -rf -- "${stage}"' EXIT
[[ -d "${stage}" ]]

apt-get install -y --no-install-recommends nodejs npm python3-websockets rsync gh \
    python3-pyatspi libgtk-3-0t64 libnss3 libasound2t64 libgbm1 libxss1 xdg-utils fonts-noto-color-emoji \
    curl python3-docx python3-openpyxl python3-reportlab python3-lxml python3-pil python3-xlsxwriter python3-typing-extensions fonts-noto-cjk
python3 -c 'from websockets.asyncio.server import serve'

install -d -m 0755 "${stage}/agent"
cp -R -- "${source_dir}/bin" "${source_dir}/lib" "${source_dir}/.pi" \
    "${source_dir}/mobile-server.py" \
    "${source_dir}/package.json" "${stage}/agent/"
sh "${source_dir}/bin/stage-office.sh" "${source_dir}/office" "${stage}/agent/office"
if [[ -f "${source_dir}/package-lock.json" ]]; then
    cp -- "${source_dir}/package-lock.json" "${stage}/agent/"
fi
install -d -m 0755 "${stage}/agent/app-editor" "${stage}/agent/app-chat"
rsync -a --exclude='/node_modules/' --exclude='/dist/' \
    "${source_dir}/app-editor/" "${stage}/agent/app-editor/"
rsync -a --exclude='node_modules' --exclude='dist' \
    --exclude='test' --exclude='tests' --exclude='coverage' --exclude='.claude' \
    --exclude='*.test.*' --exclude='*.spec.*' \
    --exclude='__pycache__/' --exclude='.pytest_cache/' --exclude='*.pyc' --exclude='*.pyo' \
    "${source_dir}/app-chat/" "${stage}/agent/app-chat/"
chown -hR nobody:nogroup "${stage}"

electron_cache="${ELECTRON_CACHE:-${stage}/electron-cache}"
if [[ -n "${npm_config_registry:-}" ]]; then
    export npm_config_replace_registry_host=always
fi

runuser -u nobody -- env "npm_config_cache=${stage}/npm-cache" "ELECTRON_CACHE=${electron_cache}" \
    "electron_config_cache=${electron_cache}" \
    bash -euo pipefail -c '
        cd "$1/agent"
        npm install --prefix "$1/runtime" --no-audit --no-fund --no-save node@22
        mv "$1/runtime/node_modules/node/bin/node" bin/node
        export PATH="$PWD/bin:$PATH"
        if [[ -f package-lock.json ]]; then
            npm ci --omit=dev --no-audit --no-fund
        else
            npm install --omit=dev --no-audit --no-fund
        fi
        if [[ -f app-editor/package-lock.json ]]; then
            npm --prefix app-editor ci --include=dev --no-audit --no-fund
        else
            npm --prefix app-editor install --include=dev --no-audit --no-fund
        fi
        npm --prefix app-editor run build
        # Reifying the dependency tree can replace Electron and its downloaded binary.
        rm -rf -- app-editor/node_modules/esbuild app-editor/node_modules/@esbuild
        rm -f -- app-editor/node_modules/.bin/esbuild
        (
            cd app-editor
            electron_ready() {
                [[ -f node_modules/electron/dist/electron && -x node_modules/electron/dist/electron &&
                    -s node_modules/electron/dist/electron && -f node_modules/electron/path.txt &&
                    $(< node_modules/electron/path.txt) == electron ]]
            }
            if ! electron_ready; then
                if ! node node_modules/electron/install.js || ! electron_ready; then
                    printf "%s\n" "错误：Electron 安装失败或未生成可执行文件。请检查 ELECTRON_MIRROR、ELECTRON_CACHE 和构建机网络。" >&2
                    exit 1
                fi
            fi
        )
        ./bin/pi --version
        MING_AGENT_STATE_DIR="$1/check-state" ./bin/pi --check
    ' bash "${stage}"

cat > "${stage}/ming-assistant" <<'LAUNCHER'
#!/bin/bash
set -euo pipefail

if (( EUID == 0 )); then
    printf '%s\n' 'Run ming-assistant as your desktop user.' >&2
    exit 1
fi

readonly agent=/usr/local/lib/ming-os/ming-agent
readonly main="${agent}/app-chat/main.mjs"
readonly electron="${agent}/app-editor/node_modules/electron/dist/electron"
if [[ ! -f "${main}" || ! -r "${main}" || ! -s "${main}" ]]; then
    printf 'Ming Assistant app is missing or unreadable: %s\n' "${main}" >&2
    exit 1
fi
if [[ ! -f "${electron}" || ! -x "${electron}" ]]; then
    printf 'Ming Assistant requires the shared Electron executable: %s\n' "${electron}" >&2
    exit 1
fi

unset ELECTRON_RUN_AS_NODE
exec "${electron}" "${main}"
LAUNCHER

cat > "${stage}/ming-assistant.desktop" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name=Ming 助手
Name[zh_CN]=Ming 助手
Exec=/usr/local/bin/ming-assistant
TryExec=/usr/local/bin/ming-assistant
Icon=ming-assistant
Terminal=false
Categories=Utility;
DESKTOP

cat > "${stage}/${tick_unit}.service" <<'SERVICE'
[Unit]
Description=Ming Assistant workspace tick

[Service]
Type=oneshot
ExecStart=/usr/local/lib/ming-os/ming-agent/bin/node /usr/local/lib/ming-os/ming-agent/lib/workspace-tick.mjs
SERVICE

cat > "${stage}/${tick_unit}.timer" <<'TIMER'
[Unit]
Description=Schedule Ming Assistant workspace ticks

[Timer]
OnStartupSec=1min
OnUnitInactiveSec=1min
AccuracySec=30s

[Install]
WantedBy=timers.target
TIMER

if [[ "${install_services}" == true ]]; then
    bash "${tree_dir}/modules/09_ai_services.sh" "${tree_dir}/system"
fi
install -d -m 0755 /usr/local/lib/ming-os /usr/local/bin /usr/share/applications \
    /usr/lib/systemd/user /etc/systemd/user/timers.target.wants /usr/share/icons/hicolor/512x512/apps
chown -hR root:root "${stage}/agent"
chmod -R go-w "${stage}/agent"
rm -rf -- "${destination}"
mv -- "${stage}/agent" "${destination}"
ln -sfn -- "${destination}/bin/pi" /usr/local/bin/ming-agent
install -m 0755 "${stage}/ming-assistant" /usr/local/bin/ming-assistant
install -m 0644 "${stage}/ming-assistant.desktop" /usr/share/applications/ming-assistant.desktop
install -m 0644 "${destination}/app-chat/assets/ming-tea-icon.png" /usr/share/icons/hicolor/512x512/apps/ming-assistant.png
install -m 0644 "${stage}/${tick_unit}.service" "${stage}/${tick_unit}.timer" /usr/lib/systemd/user/
# Enable offline for user managers at login.
ln -sfn -- "../../../../usr/lib/systemd/user/${tick_unit}.timer" \
    "/etc/systemd/user/timers.target.wants/${tick_unit}.timer"
rm -f /usr/local/bin/ming-agent-runtime /usr/local/bin/ming-agent-bridge \
    /usr/local/bin/ming-agent-core.py /usr/local/lib/ming-os/ming-agent-core.py \
    /usr/lib/ming-os/agent/agent-capabilities.json

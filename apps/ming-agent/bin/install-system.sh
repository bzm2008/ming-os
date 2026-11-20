#!/usr/bin/env bash
set -euo pipefail

readonly source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
readonly destination=/usr/local/lib/ming-os/ming-agent
readonly stage="$(mktemp -d /tmp/ming-agent-install.XXXXXXXX)"
trap 'rm -rf -- "${stage}"' EXIT
[[ -d "${stage}" && -f "${source_dir}/package.json" ]]

apt-get install -y --no-install-recommends nodejs npm python3-websockets \
    libgtk-3-0t64 libnss3 libasound2t64 libgbm1 libxss1 xdg-utils
python3 -c 'from websockets.asyncio.server import serve'

install -d -m 0755 "${stage}/agent"
cp -R -- "${source_dir}/bin" "${source_dir}/lib" "${source_dir}/.pi" \
    "${source_dir}/app-editor" "${source_dir}/mobile-server.py" \
    "${source_dir}/package.json" "${stage}/agent/"
if [[ -f "${source_dir}/package-lock.json" ]]; then
    cp -- "${source_dir}/package-lock.json" "${stage}/agent/"
fi
rm -rf -- "${stage}/agent/app-editor/node_modules" "${stage}/agent/app-editor/dist"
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
        if [[ -f package-lock.json ]]; then npm ci --no-audit --no-fund; else npm install --no-audit --no-fund; fi
        if [[ -f app-editor/package-lock.json ]]; then
            npm --prefix app-editor ci --no-audit --no-fund
        else
            npm --prefix app-editor install --no-audit --no-fund
        fi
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
        npm --prefix app-editor run build
        ./bin/pi --version
        MING_AGENT_STATE_DIR="$1/check-state" ./bin/pi --check
    ' bash "${stage}"

install -d -m 0755 /usr/local/lib/ming-os /usr/local/bin
chown -hR root:root "${stage}/agent"
chmod -R go-w "${stage}/agent"
rm -rf -- "${destination}"
mv -- "${stage}/agent" "${destination}"
ln -sfn -- "${destination}/bin/pi" /usr/local/bin/ming-agent
rm -f /usr/local/bin/ming-agent-runtime /usr/local/bin/ming-agent-bridge \
    /usr/local/bin/ming-agent-core.py /usr/local/lib/ming-os/ming-agent-core.py \
    /usr/lib/ming-os/agent/agent-capabilities.json

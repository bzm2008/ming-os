#!/bin/bash
# Stage into a private Debian userland. Never install on the host.
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd -P)
if [[ $# != 1 || $1 != /* || -e $1 || -L $1 ]]; then
    echo 'Supply a new absolute staging directory' >&2
    exit 2
fi
mkdir -- "$1"
stage=$(cd "$1" && pwd -P)
root=$stage/root
export PYTHONDONTWRITEBYTECODE=1
cd "$repo"
options=(-Dtests=true)
if [[ ${MING_ISO_PROFILE:-vm-test} == beta-candidate || ${MING_ISO_PROFILE:-vm-test} == release-candidate ]]; then
    # Build tests as separate binaries, never install them. Keep the
    # desktop optimized, with hardening and without embedded build paths.
    options+=(-Doptimization=2 -Ddebug=false -Db_ndebug=false -Dstrip=true)
    export CFLAGS="-ffile-prefix-map=$repo=. -fstack-protector-strong -Wformat -Werror=format-security"
    export LDFLAGS="-Wl,-z,relro,-z,now"
fi
meson setup "$stage/build" desktop --prefix=/usr --libdir=lib "${options[@]}"
ninja -C "$stage/build" -k 0 -j 3
meson install -C "$stage/build" --destdir "$root" --no-rebuild
bin="$root/usr/local/bin"
lib="$root/usr/local/lib/ming-os"
apps="$root/usr/share/applications"
icons="$root/usr/share/icons/hicolor/scalable/apps"
install -d "$bin" "$lib" "$apps" "$icons"
install -m755 assets/ming-storage-plan.py "$bin/ming-storage-plan"
install -m644 assets/ming_storage_disks.py assets/ming_storage_routes.py "$lib/"
for tool in files store settings; do
    install -m755 "assets/ming-$tool.py" "$bin/ming-$tool"
done
for module in ming-ui-tokens ming-storage27 ming-files-model ming-office-templates ming-store-core ming-device-control ming_sca_settings ming_argparse; do
    install -m644 "assets/$module.py" "$lib/"
done
bash assets/clock27/install "$root"
python3 -B assets/ming-ime27/install.py "$root"
install -m644 assets/ming_levels27.py assets/ming_energy27.py assets/ming_compat_report27.py assets/ming_dock_layout27.py assets/ming_developer27.py "$lib/"
# OOBE runs from /usr/lib/ming-os, Settings from /usr/local/lib/ming-os.
install -m644 assets/ming_disk_preview.py assets/ming_wallpaper27.py "$lib/"
install -m644 assets/ming_permissions27.py assets/ming_portal27.py "$lib/"
install -m755 assets/ming-permissions.py "$bin/ming-permissions"
backgrounds="$root/usr/share/backgrounds/ming"
install -Dm644 assets/wallpaper-ming-2640-abstract.png "$backgrounds/white-jade.png"
install -d "$backgrounds/thumbnails"
for name in terrace jade-estuary evening-silk white-jade; do
    python3 -IB tools/iso27-apps/header.py "$backgrounds/$name.png" "$backgrounds/thumbnails/$name.png"
done
for name in ming_dock_layout27.py ming_compat_report27.py ming_disk_preview.py ming_wallpaper27.py; do
    ln -s "../../local/lib/ming-os/$name" "$root/usr/lib/ming-os/$name"
done
install -d "$lib/ming-calculator" "$lib/ming-search" "$lib/ming-updates"
install -m644 apps/ming-calculator/calculator.py "$lib/ming-calculator/"
python3 -IB tools/iso27-apps/header.py "$root/usr/share/backgrounds/ming/terrace.png" "$lib/ming-search/terrace-preview.png"
install -m644 apps/ming-search/*.py apps/ming-search/*.css "$lib/ming-search/"
install -m755 apps/ming-search/main.py "$lib/ming-search/"
install -m644 apps/ming-updates/*.py "$lib/ming-updates/"
install -m755 apps/ming-updates/main.py "$lib/ming-updates/"
ln -s ../lib/ming-os/ming-search/main.py "$bin/ming-search"
ln -s ../lib/ming-os/ming-updates/main.py "$bin/ming-updates"
install -m644 apps/ming-updates/ming-updates.desktop "$apps/"
install -Dm755 apps/ming-updates/ming-app-update "$root/usr/local/sbin/ming-app-update"
install -m755 assets/ming-settings-backend.py "$lib/ming-settings-backend"
install -m644 assets/ming_argparse.py "$bin/"
install -m644 assets/ming-ui-tokens.py "$bin/"
install -m644 assets/ming_sca_settings.py "$bin/"
install -d "$lib/ming-store-catalog"
install -m644 assets/ming-store-catalog/*.json "$lib/ming-store-catalog/"
install -d "$lib/ming-store-art27"
install -m644 assets/ming-store-art27/{*.svg,LUCIDE-LICENSE} "$lib/ming-store-art27/"
app_icons=desktop/shell/ming_shell/art27
install -m644 "$app_icons/ming-feedback.svg" apps/ming-updates/ming-updates.svg "$icons/"
install -m644 "$app_icons/app-bin.svg" "$icons/ming-trash.svg"
entry() {
    local id=$1 label=$2 command=$3 category=$4
    install -m644 "$app_icons/app-$id.svg" "$icons/ming-$id.svg"
    printf '%s\n' '[Desktop Entry]' 'Type=Application' "Name=$label" "Exec=$command" \
      "Icon=ming-$id" 'Terminal=false' "Categories=$category;" > "$apps/ming-$id.desktop"
}
install -Dm644 assets/ming-update-art27/update.css "$lib/ming-update-art27/update.css"
install -m755 assets/ming-feedback27.py "$bin/ming-feedback"
cat > "$apps/ming-feedback.desktop" <<'ENTRY'
[Desktop Entry]
Type=Application
Name=错误反馈中心
Exec=ming-feedback
Icon=ming-feedback
Terminal=false
Categories=Utility;
ENTRY
entry settings 设置中心 ming-settings Settings
entry files 'Ming 文件' 'ming-files %u' Utility
printf 'MimeType=inode/directory;\n' >> "$apps/ming-files.desktop"
entry store 应用商店 ming-store System
entry terminal 终端 ming-term System
install -m755 assets/ming_cursor27.py "$lib/ming_cursor27.py"
install -Dm755 assets/ming-cursors27/apply-session "$lib/ming-cursors27/apply-session"
install -m644 assets/ming-cursors27/window-controls.css assets/ming-cursors27/window_controls.py "$lib/ming-cursors27/"
python3 -IB assets/ming-cursors27/build.py "$root/usr/share/icons"
install -d "$root/etc/xdg/autostart"
cat > "$root/etc/xdg/autostart/ming-cursor.desktop" <<'CURSOR'
[Desktop Entry]
Type=Application
Name=Ming pointer appearance
OnlyShowIn=Ming;
NoDisplay=true
Exec=/usr/local/lib/ming-os/ming_cursor27.py
CURSOR
install -Dm755 assets/ming-login-state27.py "$root/usr/libexec/ming-login-state"
printf 'StartupWMClass=ming-terminal\n' >> "$apps/ming-terminal.desktop"
desktop-file-validate "$apps"/*.desktop "$root/usr/share/xsessions/ming-session.desktop"
for program in ming-wm ming-session ming-shell ming-term ming-lock ming-updated ming-powerd ming-oobe; do
    test -x "$root/usr/bin/$program"
done
test -x "$root/usr/libexec/ming-greeter"
test -s "$root/etc/pam.d/ming-lock"
test -s "$root/usr/share/backgrounds/ming/terrace.png"
if [[ ${MING_DEFER_TESTS:-0} != 1 ]]; then
    meson test -C "$stage/build" --print-errorlogs --no-rebuild --num-processes 2
fi

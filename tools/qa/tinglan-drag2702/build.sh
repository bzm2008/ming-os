#!/bin/bash
set -Eeuo pipefail
[[ "$CI" == true && "$GITHUB_ACTIONS" == true && $EUID != 0 ]]
work=$1
test -d "$work" && test -w "$work"
# Exact release-pinned runtime payloads, downloaded only to disposable CI.
curl --disable --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --retry 2 --max-time 180 \
  https://nodejs.org/dist/v22.19.0/node-v22.19.0-linux-x64.tar.xz -o "$work/node.tar.xz"
echo "c0649af18e6a24f6fe5535a3e86b341dd49a8e71117c8b68bde973ef834f16f2  $work/node.tar.xz" | sha256sum -c -
curl --disable --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --retry 2 --max-time 180 \
  https://github.com/electron/electron/releases/download/v45.4.1/electron-v45.4.1-linux-x64.zip -o "$work/electron.zip"
echo "e1d077c7a087d7e344350ea0c5cd2b7dc5af3d9bf7979474f38e0fc1a560b875  $work/electron.zip" | sha256sum -c -
mkdir "$work/node" "$work/electron" "$work/deb"
tar -xJf "$work/node.tar.xz" --strip-components=1 -C "$work/node"
unzip -q "$work/electron.zip" -d "$work/electron"
export PATH="$work/node/bin:$PATH"
node --version
bash tools/iso27-apps/build-music apps/ming-music "$work/deb"
runtime=/usr/lib/ming-tea/app-editor/node_modules/electron/dist
test ! -e "$runtime"
sudo install -d "$runtime"
sudo cp -a "$work/electron/." "$runtime/"
sudo chown -R root:root "$runtime"
sudo chmod 4755 "$runtime/chrome-sandbox"
test "$(stat -c %u:%a "$runtime/chrome-sandbox")" = 0:4755
# Same official launch script and installed runtime tree as package, no ISO.
sudo dpkg-deb -x "$work/deb/"ming-music_*.deb /
for name in main.cjs index.html player.css preload.cjs; do
  cmp "apps/ming-music/ming/$name" "/usr/share/ming-music/$name"
done
# Compile only the exact product WM translation units, same flags and deps;
# do not build the desktop shell or whole image.
gcc -std=c11 -O2 -g -Wall -Wextra -Wpedantic -Werror -DMING_HAVE_XCB_RES=1 \
    -Idesktop/wm/include $(pkg-config --cflags xcb xcb-res xcb-randr xcb-render xcb-composite xcb-damage freetype2 fontconfig) \
    desktop/wm/src/*.c -o "$work/ming-wm" \
    $(pkg-config --libs xcb xcb-res xcb-randr xcb-render xcb-composite xcb-damage freetype2 fontconfig)
"$work/ming-wm" --version

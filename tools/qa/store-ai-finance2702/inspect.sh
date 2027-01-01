#!/usr/bin/env bash
# Exact public publisher objects observed on 2027-01-01. QA only.
# No install of vendor DEB/scripts, no execution of its binary or AppImage,
# no account/terms/AI service. AppImage local *copy* via the trusted Ming
# manager is tested in a clean per-run HOME, and removed again.
set -Eeuo pipefail
work=$1 proof=$2
test "$(id -u)" -ne 0
test "$(realpath "$work")" = "$(realpath "$RUNNER_TEMP")/ai-intake"
test "$(realpath "$proof")" = "$(realpath "$RUNNER_TEMP")/ai-proof"
cd "$GITHUB_WORKSPACE"
repo=$PWD
fail=0
fetch() {
  local url=$1 name=$2 size=$3 etag=$4
  curl --silent --show-error --fail --proto '=https' --max-redirs 0 \
    --connect-timeout 15 --max-time 180 --max-filesize "$size" \
    -D "$proof/$name.headers" -o "$work/$name" "$url" || return
  test "$(stat -c %s "$work/$name")" = "$size" || return
  grep -iFx "etag: \"$etag\"" <(tr -d '\r' <"$proof/$name.headers") || return
  chmod 600 "$work/$name"
  sha256sum "$work/$name" | sed "s|  $work/|  |" > "$proof/$name.sha256"
}
kimi() {
  local deb=KimiCode-linux-amd64.deb
  fetch 'https://cdn.kimi.com/kimi-code/desktop/download/KimiCode-linux-amd64.deb' "$deb" 118378548 a73c6565744d5746ae80516cb648719b || return
  dpkg-deb -I "$work/$deb" > "$proof/kimi-info.txt" || return
  dpkg-deb -c "$work/$deb" > "$proof/kimi-files.txt" || return
  test "$(dpkg-deb -f "$work/$deb" Architecture)" = amd64 || return
  dpkg-deb --ctrl-tarfile "$work/$deb" > "$work/kimi-ctrl.tar" || return
  python3 - "$work/kimi-ctrl.tar" "$proof" <<'PY' || return
import hashlib, json, os, pathlib, sys, tarfile
output=pathlib.Path(sys.argv[2]); records=[]
with tarfile.open(sys.argv[1]) as t:
    for member in t:
        name=member.name.lstrip("./")
        if not member.isfile() or not name or "/" in name: continue
        if name not in {"preinst","postinst","prerm","postrm","config","templates","control","conffiles","triggers"}:continue
        assert member.size <= 512*1024
        data=t.extractfile(member).read()
        (output/("kimi-ctrl-"+name+".txt")).write_bytes(data)
        records.append(dict(name=name, size=member.size, mode=oct(member.mode),sha256=hashlib.sha256(data).hexdigest()))
(output/"kimi-control-records.json").write_text(json.dumps(records,indent=2)+"\n")
PY
  # List type/mode, desktop launchers, bundled licenses and sandbox helpers;
  # extracting only small regular text files, never invoking a package file.
  python3 - "$work/$deb" "$proof" <<'PY' || return
import hashlib, json, pathlib,re,subprocess,sys,tarfile
proof=pathlib.Path(sys.argv[2])
p=subprocess.Popen(["dpkg-deb","--fsys-tarfile",sys.argv[1]],stdout=subprocess.PIPE)
rows=[]; texts=0
with tarfile.open(fileobj=p.stdout,mode="r|") as t:
    for m in t:
        name=m.name.removeprefix("./")
        lower=name.casefold(); leaf=lower.rsplit("/",1)[-1]
        if ((m.mode&0o6000) or leaf.endswith(".desktop") or leaf in {"chrome-sandbox","app.asar","appimagekit", "copyright","license.electron.txt","licenses.chromium.html"} or leaf.startswith("license")):
            rows.append(dict(path=name,mode=oct(m.mode),size=m.size,type=repr(m.type),uid=m.uid,gid=m.gid,link=m.linkname))
            if m.isfile() and m.size<=64*1024 and texts<32 and (leaf.endswith(".desktop") or leaf in {"copyright","license","license.txt","license.electron.txt"}):
                data=t.extractfile(m).read()
                target=proof/("kimi-entry-%02d-%s.txt"%(texts,re.sub(r"[^a-z0-9_-]","_",leaf)))
                target.write_bytes(data); texts+=1
                rows[-1]["text_sha256"]=hashlib.sha256(data).hexdigest()
assert p.wait()==0
(proof/"kimi-selected-members.json").write_text(json.dumps(rows,indent=2)+"\n")
PY
  printf 'DEB static readback only; no scripts or app launched.\n' > "$proof/kimi-scope.txt"
}
deepseek() {
  local app=deepseek-harness-0.4.0-rc.2-linux-x86_64.AppImage hash
  fetch 'https://download.deepseek.com/desktop/dsh-latest-linux-x64.AppImage' "$app" 411680540 8eaa9ce14f9cf7ff38c72446fcbb0a58 || return
  grep -iF "filename=\"$app\"" "$proof/$app.headers" || return
  hash=$(cut -d ' ' -f1 "$proof/$app.sha256")
  mkdir -m700 "$work/home"
  # Real frozen manager's non-root entrypoint, offline, no user session.
  sudo unshare --net -- runuser -u "$USER" -- env -i PATH=/usr/bin:/bin HOME="$work/home" \
    /usr/bin/python3 -I "$repo/assets/ming-appimage-installer.py" inspect "$work/$app" > "$proof/deepseek-inspect.json" || return
  python3 - "$proof/deepseek-inspect.json" "$hash" <<'PY' || return
import json,sys
p=json.load(open(sys.argv[1]))
assert p["ok"] and p["state"]=="inspected" and p["sha256"]==sys.argv[2] and p["architecture"]=="amd64" and p["size"]==411680540 and p["publisher_verified"] is False,p
PY
  # Local managed copy only, no runtime execution. Explicit hash, private home.
  sudo unshare --net -- runuser -u "$USER" -- env -i PATH=/usr/bin:/bin HOME="$work/home" \
    /usr/bin/python3 -I "$repo/assets/ming-appimage-installer.py" install --sha256 "$hash" "$work/$app" > "$proof/deepseek-import.json" || return
  python3 - "$proof/deepseek-import.json" "$work/home" "$hash" <<'PY' || return
import hashlib,json,pathlib,sys
p=json.load(open(sys.argv[1])); home=pathlib.Path(sys.argv[2]); expected=sys.argv[3]
assert p["ok"] and p["sha256"]==expected,p
target=pathlib.Path(p["installed_file"]); desktop=pathlib.Path(p["desktop_file"])
assert target.is_relative_to(home) and desktop.is_relative_to(home) and target.is_file() and desktop.is_file()
with target.open("rb") as f: assert hashlib.file_digest(f,"sha256").hexdigest()==expected
assert "ming-appimage-installer run " in desktop.read_text()
print(p["app_id"],"personal managed readback ok; no actual launch")
PY
  app_id=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["app_id"])' "$proof/deepseek-import.json")
  sudo unshare --net -- runuser -u "$USER" -- env -i PATH=/usr/bin:/bin HOME="$work/home" \
    /usr/bin/python3 -I "$repo/assets/ming-appimage-installer.py" remove "$app_id" > "$proof/deepseek-remove.json" || return
  python3 - "$proof/deepseek-remove.json" "$proof/deepseek-import.json" <<'PY' || return
import json,pathlib,sys
x=json.load(open(sys.argv[1])); p=json.load(open(sys.argv[2]))
assert x["ok"] and not pathlib.Path(p["installed_file"]).exists() and not pathlib.Path(p["desktop_file"]).exists(),x
PY
  printf 'Local AppImage inspect/copy/remove only; no runtime launch and no publisher signature approval.\n' > "$proof/deepseek-scope.txt"
}
kimi || fail=$((fail+1))
deepseek || fail=$((fail+1))
test "$fail" -eq 0

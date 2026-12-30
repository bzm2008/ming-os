"""One held cross-distribution trial. The input cannot nominate a path, URL or command."""
import hashlib
import json
from pathlib import Path
import re

# A separate reviewed commit must pin the exact static re-audit of BOTH packages.
# No workflow input, runtime flag, earlier receipt or downloaded file can set it.
REVIEWED_PAIR_SHA256 = "c2a7b2ac1dbbd08682b7e2d3a60d286b0d2b20c1a0639043374054d6bb8f3b54"
IMAGE = ("52710716424 84ad76c9fafe1da13b44617e6963f26f17b89466 "
         "d0d65b5b961a19419282bca0a771155283082fa421ca928f4311609d4bc13d44 1882224640")
BUILD = "2700-release-84ad76c9fafe-20261230T082013Z"
PRODUCT = "MingMeetingTransition18"
APP, PKG, NAME = "tencent-meeting", "wemeet", "腾讯会议"
DESKTOP = "wemeetapp.desktop"
HOSTS = ("updatecdn.meeting.qq.com",)
URL = ("https://updatecdn.meeting.qq.com/cos/72e0e0023e1d1e6d4123fba28821aea1/"
       "TencentMeeting_0300000000_3.26.10.401_x86_64_default.publish.officialwebsite.deb")
ARCHIVES = {
    "old": ("3.26.10.400", 197317508, "da663ae9c7cac7cf7b88b54f34a398b3a34abd36715231215b5b4062e4606ef5"),
    "new": ("3.26.10.401", 197268516, "70f37b029209c0ef91be9813eebf6650c6cb9a00f7c718490158773e2fe6acaf"),
}
DESKTOP_SHA = "a88402593881701cb91317f3ef39fc8faa115f5afde80e7f2e2326db91528708"
PRIOR_SCRIPTS = {
    "postinst": "0c7b23d409c6c74928aa4e138bab579cc6c9a087657d60094922d99939313904",
    "postrm": "4c4e8ce90df75b4fec10d87b0f3dd6456220616a45834cd3bf70079fa95133be",
    "preinst": "1d97650b611cfb0ef4f51fd31fb1bb21a27ceb97e05f9d3162b5fd959c9cab24",
}
SCRIPTS = (*PRIOR_SCRIPTS, "prerm")
PATHS = {"desktop": "/usr/share/applications/" + DESKTOP, "launcher": "/opt/wemeet/wemeetapp.sh",
         "main": "/opt/wemeet/bin/wemeetapp"}
COMMAND = PATHS["launcher"] + " %u"
DEPENDS = ["libnss3", "libx11-6", "desktop-file-utils", "libpulse0", "libgcrypt20",
           "libdbus-1-3", "libsystemd0", "libudev1"]
OPEN = ("old", "reopen")
STEPS = {
    "old": ("session", "review", "authorization", "transaction", "launched", "done"),
    "cancel": ("session", "card", "cancelled", "done"),
    "new": ("session", "updates", "card", "review", "authorization", "claimed", "downloaded", "transaction", "done"),
    "reopen": ("session", "open", "launched", "done"),
    "remove": ("session", "review", "authorization", "transaction", "done"),
}
RECEIPT = ("received", "offline", "verified", "installing")


def require(value, reason="identity"):
    if not value:
        raise RuntimeError(reason)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def read(path):
    st = path.lstat()
    require(path == path.resolve() and path.is_file() and st.st_nlink == 1 and 0 < st.st_size <= 65536)
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def gate():
    require(type(REVIEWED_PAIR_SHA256) is str and re.fullmatch("[0-9a-f]{64}", REVIEWED_PAIR_SHA256),
            "review pending")


def plan(pair):
    gate()
    require(type(pair) is dict and set(pair) == set(ARCHIVES) and fingerprint(pair) == REVIEWED_PAIR_SHA256)
    out = dict(app=APP, name=NAME, package=PKG, desktop=DESKTOP, executable=PATHS["launcher"], command=COMMAND,
               legacy=False, url=URL, commit=IMAGE.split()[1], mode="upgrade", pair=pair)
    for label, lock in ARCHIVES.items():
        row = pair[label]
        require(set(row) == {"size", "package", "version", "architecture", "sha256", "scripts", *PATHS}
                and row["package"] == PKG and row["architecture"] == "amd64" and type(row["size"]) is int
                and (row["version"], row["size"], row["sha256"]) == lock
                and row["desktop"]["sha256"] == DESKTOP_SHA)
        scripts = row["scripts"]
        require(type(scripts) is dict and set(PRIOR_SCRIPTS) <= set(scripts) <= set(SCRIPTS))
        if label == "old":
            require({k: v["sha256"] for k, v in scripts.items()} == PRIOR_SCRIPTS)
        for key in (*PATHS, *scripts):
            item = row[key] if key in PATHS else scripts[key]
            require(set(item) == {"size", "mode", "sha256"} and re.fullmatch("[0-9a-f]{64}", item["sha256"])
                    and type(item["size"]) is int and 0 < item["size"] <= (512*1024**2 if key == "main" else 524288)
                    and type(item["mode"]) is int and item["mode"] in ((0o644, 0o755) if key == "desktop" else (0o755,)))
        payload = {("program" if k == "launcher" else k): dict(row[k], regular=True, path=p)
                   for k, p in PATHS.items()}
        out[label] = dict(version=lock[0], size=lock[1], sha256=lock[2], payload=payload)
    return out


def validated(path):
    obj = read(path)
    require(fingerprint(obj) == fingerprint(plan(obj["pair"])))
    return obj


def notice(heading, body, current, default, close):
    lines = body.splitlines()
    return (current["app"] == APP and current["url"] == URL and heading == "从厂商下载并安装腾讯会议？"
            and default == close == "cancel" and len(lines) == 4 and lines[1:3] == [HOSTS[0], ""]
            and lines[0].startswith(ARCHIVES["new"][0] + " · amd64 · ")
            and lines[3] == "商店通过 HTTPS 下载并核对项目记录的 SHA256，未验证厂商签名。"
            "授权后会安装软件及所需依赖。请阅读并遵守厂商许可，首次启动时由你确认相关协议。")


def transfers(counts):
    labels = ("started", "hello", "origin", "connected", "sent", "received", "mib", "bulk")
    return counts == {HOSTS[0]: dict.fromkeys(labels, 1)} and all(type(v) is int for v in counts[HOSTS[0]].values())


def installed(phase):
    require(phase in STEPS)
    return "old" if phase in ("old", "cancel") else "new" if phase != "remove" else None


def script_path(key):
    require(key in SCRIPTS)
    return "/var/lib/dpkg/info/wemeet." + key


def journal_record(rows, stage):
    # The Store's recursive privacy filter masks *both* four-component
    # versions as IPv4-like strings. This validates the redaction, NOT the
    # software version. The guest and offline disk checks retain exact pins.
    if type(rows) is not list or len(rows) != 1 or type(rows[0]) is not dict:
        return False
    item = rows[0]
    if stage == "old":
        return (item.get("provider") == "local-deb" and item.get("action") == "install"
                and item.get("app_id") == PKG and item.get("state") == "installed"
                and item.get("version") == "[REDACTED]")
    state = item.get("installed_state")
    return (stage == "new" and item.get("action") == "update" and item.get("provider") == "vendor-official"
            and item.get("app_id") == APP and item.get("state") == "succeeded" and item.get("ok") is True
            and type(state) is dict and state.get("installed") is True and state.get("architecture") == "amd64"
            and state.get("version") == "[REDACTED]" and isinstance(item.get("request_id"), str)
            and bool(re.fullmatch("[0-9a-f]{32}", item["request_id"])))

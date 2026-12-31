"""Read the stopped shared volume and check only synthetic data. Never export account files."""
import hashlib
import json
from pathlib import Path
import re
import stat

import continuity_checks
import preservation_user as sample

HOME = "/mingtester"
ANSWER = ".config/ming-os/oobe-account-done"
KEYS = ("uid", "gid", "mode", "inode")


def entry(g, path, uid, gid, mode, *, folder=False):
    data = g.lstatns(path)
    assert data["st_uid"] == uid and data["st_gid"] == gid
    assert stat.S_IMODE(data["st_mode"]) == mode and g.realpath(path) == path
    if folder:
        assert stat.S_ISDIR(data["st_mode"])
        return dict(mode=oct(mode))
    assert stat.S_ISREG(data["st_mode"]) and data["st_nlink"] == 1
    return dict(mode=oct(mode), sha256=g.checksum("sha256", path))


def read_profile(g, edited, *, xfce, from_release=False):
    profile = g.lstatns(HOME)
    uid, gid = profile["st_uid"], profile["st_gid"]
    assert 1000 <= uid < 60000 and 1000 <= gid < 60000
    assert stat.S_ISDIR(profile["st_mode"]) and g.realpath(HOME) == HOME
    paths = {sample.PORTABLE: 0o700, sample.STATE: 0o600, sample.PACKAGE_STATE: 0o600,
             sample.BEFORE: 0o600, sample.SOURCE: 0o600, ANSWER: 0o600}
    assert g.read_file(HOME + "/" + ANSWER) == b"configured\n"
    assert g.read_file(HOME + "/" + sample.BEFORE) == sample.DOCUMENTS[0]
    assert g.read_file(HOME + "/" + sample.PORTABLE) == sample.APP
    assert json.loads(g.read_file(HOME + "/" + sample.STATE)) == {"document": "B" if edited else "A"}
    assert json.loads(g.read_file(HOME + "/" + sample.PACKAGE_STATE)) == {"view": "private"}
    assert sorted(g.ls(HOME + "/" + sample.FOLDER)) == ([Path(sample.AFTER).name] if edited else [])
    if edited:
        paths.update({sample.AFTER: 0o640, sample.POLICY: 0o600})
        assert g.read_file(HOME + "/" + sample.AFTER) == sample.DOCUMENTS[1]
        policy = json.loads(g.read_file(HOME + "/" + sample.POLICY))
        assert policy["enabled"] is False and policy["approved"] == {} and policy["preferred"] == ""
    if xfce:
        paths.update({sample.XFCE_PICTURE: 0o600, sample.OLD_CONFIG: 0o600, "Documents/fixture.txt": 0o600})
        assert uid == gid == 19872 and not g.exists("/.ming-first-run")
        assert not g.exists(HOME + "/.local/state/ming-os/oobe-account.jsonl")
        assert g.read_file(HOME + "/" + sample.SOURCE) == g.read_file(HOME + "/" + sample.XFCE_PICTURE)
        assert json.loads(g.read_file(HOME + "/" + sample.OLD_CONFIG))["wallpaper"] == "/home" + HOME + "/" + sample.XFCE_PICTURE
        other, = g.glob_expand("/*/qa-owner-note.txt")
        assert g.read_file(other) == b"original owner data\n"
        info = g.lstatns(other)
        assert info["st_uid"] == 1000 and stat.S_IMODE(info["st_mode"]) == 0o600
    else:
        continuity_checks.verify_home(g, edited)
    if edited or not xfce:
        paths.update({sample.DATABASE: 0o600, sample.SETTINGS: 0o600, sample.GRID: 0o600})
        settings = json.loads(g.read_file(HOME + "/" + sample.SETTINGS))
        assert settings["notifications"]["dnd"] is True
        assert settings["dock"]["layout"] == ("unified" if edited else "classic")
        assert settings["dock"]["pinned"] == sample.PINS[int(edited)]
        appearance = settings["appearance"]
        location = Path(appearance["wallpaper"])
        if edited or from_release:
            assert location.parent == Path("/home/mingtester/.local/share/ming/wallpapers")
            assert re.fullmatch(r"[a-f0-9]{64}\.png", location.name)
            if edited:
                assert appearance["wallpaper_fit"] == "contain"
            assert g.checksum("sha256", str(location)[5:]) == location.stem
            paths[str(location.relative_to("/home/mingtester"))] = 0o600
        else:
            assert location == Path("/home/mingtester") / sample.SOURCE
    folders = {"Ming QA": 0o750, sample.FOLDER: 0o700}
    if edited or from_release:
        folders[".local/share/ming/wallpapers"] = 0o700
    entries = {key: entry(g, HOME + "/" + key, uid, gid, mode, folder=key in folders)
               for key, mode in (paths | folders).items()}
    if xfce:
        entries["other_owner_note"] = entry(g, other, 1000, info["st_gid"], 0o600)
    return dict(uid=uid, gid=gid, mode=oct(stat.S_IMODE(profile["st_mode"])), inode=profile["st_ino"],
                entries=entries, profile_edited=edited, first_setup="legacy-marker" if xfce else "installer-and-skip",
                dock="unified" if edited else ("xfce" if xfce else "classic"))


def compare_edits(before, changed):
    assert not before["profile_edited"] and changed["profile_edited"]
    assert all(before[field] == changed[field] for field in KEYS)
    for name, old in before["entries"].items():
        current = changed["entries"][name]
        if name in (sample.DATABASE, sample.SETTINGS, sample.STATE):
            assert current["mode"] == old["mode"] and current["sha256"] != old["sha256"]
        else:
            assert old == current
    assert sample.AFTER in changed["entries"] and sample.POLICY in changed["entries"]


def account_guard(g):
    """Compare the D-Bus-independent local identity, never log any credential material."""
    rows = [row.split(b":") for row in g.read_file("/etc/passwd").splitlines() if row]
    users = {r[0]: r for r in rows if 1000 <= int(r[2]) < 60000}
    assert b"mingtester" in users and b"minglive" not in users
    groups = {r[0]: set(r[3].split(b",")) for r in
              (row.split(b":") for row in g.read_file("/etc/group").splitlines())}
    assert b"mingtester" in groups[b"sudo"]
    for name in (b"autologin", b"nopasswdlogin"):
        assert not groups.get(name, set()).intersection(users)
    shadow = {r[0]: r[1] for r in (line.split(b":") for line in g.read_file("/etc/shadow").splitlines())}
    assert all(shadow[name] and not shadow[name].startswith((b"!", b"*")) for name in users)
    # Ephemeral comparison only; never serialized or returned to the CI log.
    return {name: (row, hashlib.sha256(shadow[name]).digest()) for name, row in users.items()}


def boot_guard(g, parts):
    """Hash the active kernel, initrd and boot menu independently of the GRUB selection."""
    g.mount_ro(parts["boot"], "/")
    protected = {path: g.checksum("sha256", path) for path in
                 ("/grub/grub.cfg", "/ming-slots/A/vmlinuz", "/ming-slots/A/initrd.img")}
    g.umount_all()
    return protected

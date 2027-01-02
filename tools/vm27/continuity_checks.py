"""Host checks for the offline, disposable A/B continuity rehearsal."""
import hashlib
import json
import re
from pathlib import Path
import stat

import continuity_guest as fixture


BASELINES = {
    "rc1": ("27.0.0-rc.1", "52104996060 00a0b2e126e20121c8964e774e8eacc4f98d55c3 "
            "96ae6b7820f3ed0ccf5aca77d4b7d180c7e48235c47f196a246de22cb6fc2376"),
    "beta1": ("27.0.0-beta.1", "51907614425 9c14c1adf7b6818c1db467151c36a6cadce91e33 "
              "48e140e77444ecc43c2b6cdeab9bff9cb017c3cd7aed6c51d2e30be557cdc913"),
    "beta2": ("27.0.0-beta.2", "52026451619 12e35b9c888fc156fdadee61848f85d665b7aa7b "
              "81764c8d0c833094b3a9463ceaaf766c14fa3e61ba07854685420859b76355b8"),
    "beta3": ("27.0.0-beta.3", "52089195496 986965b22738498f8c5b7f82781796ea990840be "
              "283bbfb1f314f405cc94dc038ebec25e3191d61cecde095e1ad1806a2368b03e"),
}
FAULT_FILES = {"notes": fixture.DATABASE, "settings": fixture.SETTINGS}


def baselines(version):
    if version == "27.0.0-beta.3":
        return ["beta1", "beta2"]
    if version == "27.0.0-rc.1":
        return ["beta1", "beta2", "beta3"]
    if version in ("27.0.0-rc.2", "27.0.0-rc.3"):
        return ["beta1", "beta2", "beta3", "rc1"]
    raise ValueError("unsupported destination for previous-image rehearsal")


def incompatible_fixture(kind, raw):
    """Produce one explicit unsupported version without corrupting the file."""
    if kind == "notes":
        # SQLite stores PRAGMA user_version as one big-endian integer at offset 60.
        assert raw.startswith(b"SQLite format 3\0") and raw[60:64] == bytes(4)
        return raw[:60] + (2).to_bytes(4, "big") + raw[64:]
    assert kind == "settings"
    settings = json.loads(raw)
    assert settings.get("schema_version", 1) == 1
    settings["schema_version"] = 2
    return (json.dumps(settings, ensure_ascii=False, indent=2) + "\n").encode()


def first_run_proof(g, old):
    """Bind the Beta 3 installer and its persisted skip to the same synthetic owner."""
    receipt_path = "/.ming-first-run/installation.json"
    answer_path = "/.ming-first-run/answer"
    receipt = json.loads(g.read_file(receipt_path))
    answer = g.read_file(answer_path)
    owner = g.lstatns("/mingtester")
    assert receipt["schema"] == 1 and receipt["build_id"] == old["build_id"]
    assert re.fullmatch("[a-f0-9]{32}", receipt["id"])
    assert receipt["uid"] == owner["st_uid"] and receipt["gid"] == owner["st_gid"]
    assert receipt["profile_inode"] == owner["st_ino"]
    assert answer == ("S " + receipt["id"] + "\n").encode("ascii")
    for path, uid, mode in ((receipt_path, 0, 0o644), (answer_path, owner["st_uid"], 0o600)):
        info = g.lstatns(path)
        assert stat.S_ISREG(info["st_mode"]) and stat.S_IMODE(info["st_mode"]) == mode
        assert info["st_nlink"] == 1 and info["st_uid"] == uid and g.realpath(path) == path
    # The random enrollment token is private, even for an ephemeral test install.
    return hashlib.sha256(g.read_file(receipt_path) + answer).digest()


def stage_events(serial):
    """Only literal QA labels. No raw stderr, guest IDs, paths, or credentials."""
    labels = re.findall(rb"\bPREVIOUS_(STAGING|STAGED|STAGE_FAILURE_(?:STATE|LOGIN|GROUP|OTHER)"
                        rb"|PREFLIGHT_REFUSED|UNEXPECTED_ACCEPTANCE|WATCH_READY|WATCH_END"
                        rb"|OOBE_OPEN|INCOMPATIBLE_BEFORE_LOGIN)\b", serial)
    return [label.decode("ascii") for label in labels[:20]]


def verify_home(g, edited):
    """Stopped guest, read-only shared volume. Export only synthetic evidence."""
    home = "/mingtester"
    base = g.lstatns(home)
    uid, gid = base["st_uid"], base["st_gid"]
    assert stat.S_ISDIR(base["st_mode"]) and 1000 <= uid < 60000 and 1000 <= gid < 60000
    paths = {}
    expected = {"Ming QA": 0o750, fixture.FOLDER: 0o700, "previous.txt": 0o600,
                fixture.DATABASE: 0o600, fixture.SETTINGS: 0o600, fixture.ACCOUNT: 0o600,
                fixture.GRID: 0o600}
    if edited:
        expected[fixture.SECOND] = 0o640
    assert sorted(g.ls(home + "/" + fixture.FOLDER)) == ([Path(fixture.SECOND).name] if edited else [])
    for key, mode in expected.items():
        path = home + "/" + key
        info = g.lstatns(path)
        assert (info["st_uid"], info["st_gid"]) == (uid, gid)
        assert stat.S_IMODE(info["st_mode"]) == mode
        assert g.realpath(path) == path
        if key in ("Ming QA", fixture.FOLDER):
            assert stat.S_ISDIR(info["st_mode"])
            paths[key] = {"mode": oct(mode)}
        else:
            assert stat.S_ISREG(info["st_mode"]) and info["st_nlink"] == 1
            paths[key] = {"mode": oct(mode), "sha256": g.checksum("sha256", path)}
    assert g.read_file(home + "/previous.txt") == fixture.DOC
    if edited:
        assert g.read_file(home + "/" + fixture.SECOND) == fixture.AFTER
    assert g.read_file(home + "/" + fixture.ACCOUNT) == b"configured\n"
    config = json.loads(g.read_file(home + "/" + fixture.SETTINGS))
    assert config["oobe"]["completed"] is True and config["notifications"]["dnd"] is True
    assert config["dock"]["pinned"] == fixture.PINS[int(edited)]
    return dict(uid=uid, gid=gid, mode=oct(stat.S_IMODE(base["st_mode"])), entries=paths,
                oobe_completed=True, journal_revision=1 + int(edited), dock_order=int(edited))


def session_evidence(data, phase, slot):
    action = "seed" if phase == "installed" else phase
    markers = [f"PREVIOUS_BOOT_{slot}_{action}", "PREVIOUS_WATCH_READY",
               f"PREVIOUS_DESKTOP_{slot}_{action}", "PREVIOUS_WATCH_END"]
    positions = [data.index(item.encode()) for item in markers]
    assert positions == sorted(positions)
    assert all(data.count(item.encode()) == 1 for item in markers)
    assert (b"PREVIOUS_OOBE_OPEN" in data) == (phase == "installed")
    if phase == "installed":
        assert positions[1] < data.index(b"PREVIOUS_OOBE_OPEN") < positions[2]


def compare_edits(before, edited):
    for field in ("uid", "gid", "mode", "oobe_completed"):
        assert before[field] == edited[field]
    for path, entry in before["entries"].items():
        if path in (fixture.DATABASE, fixture.SETTINGS):
            assert entry["sha256"] != edited["entries"][path]["sha256"]
        else:
            assert edited["entries"][path] == entry

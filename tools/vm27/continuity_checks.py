"""Host checks for the offline, disposable A/B continuity rehearsal."""
import json
from pathlib import Path
import stat

import continuity_guest as fixture


BASELINES = {
    "beta1": ("27.0.0-beta.1", "51907614425 9c14c1adf7b6818c1db467151c36a6cadce91e33 "
              "48e140e77444ecc43c2b6cdeab9bff9cb017c3cd7aed6c51d2e30be557cdc913"),
    "beta2": ("27.0.0-beta.2", "52026451619 12e35b9c888fc156fdadee61848f85d665b7aa7b "
              "81764c8d0c833094b3a9463ceaaf766c14fa3e61ba07854685420859b76355b8"),
}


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

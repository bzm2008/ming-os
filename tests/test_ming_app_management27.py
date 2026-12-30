"""Contract for inventory-only discovery and format-scoped management routes."""
import importlib.util
import pathlib
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ming_store_app_management_test", ROOT / "assets/ming-store.py")
store = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store)

APP = "app/org.example.Notes/x86_64/stable"
IMAGE = "a" * 64


def mocked_catalog(app_id="priority-app", source="debian-apt", **details):
    return dict(app_id=app_id, package_name=app_id, name=app_id,
                source_id=source, _installed_state={"installed": True, "version": "1.2"}, **details)


def test_recognize_unlisted_local_deb_only_from_one_visible_trusted_owner(tmp_path):
    (tmp_path / "work.desktop").write_text(
        "[Desktop Entry]\nName=Vendor Work\nName[zh_CN]=办公工具\nType=Application\nExec=not-read %f\n")
    (tmp_path / "second.desktop").write_text("[Desktop Entry]\nName=More\nType=Application\n")
    (tmp_path / "quiet.desktop").write_text("[Desktop Entry]\nName=Private\nType=Application\nNoDisplay=true\n")
    (tmp_path / "ghost.desktop").write_text("[Desktop Entry]\nName=Forged\nType=Application\n")
    (tmp_path / "link.desktop").symlink_to("work.desktop")
    (tmp_path / "ambiguous.desktop").write_text("[Desktop Entry]\nName=Ambiguous\nType=Application\n")
    (tmp_path / "ambiguous.desktop").chmod(0o666)
    owner = tmp_path.stat().st_uid
    packages = {
        "vendor-work": {"installed": True, "version": "4.0", "architecture": "amd64", "size": 6144},
        "hidden": {"installed": True, "version": "1", "architecture": "amd64"},
        "dual": {"installed": True, "version": "1", "architecture": "amd64"},
    }
    calls = []
    def runner(argv, **kw):
        calls.append(argv)
        assert kw["shell"] is False
        return SimpleNamespace(returncode=0, stdout=(
            f"vendor-work:amd64: {tmp_path}/work.desktop\n"
            f"vendor-work: {tmp_path}/second.desktop\n"
            f"hidden: {tmp_path}/quiet.desktop\n"
            f"dual: {tmp_path}/link.desktop\n"
            f"dual: {tmp_path}/ambiguous.desktop\n"
            f"hidden: {tmp_path}/ambiguous.desktop\n"))
    rows, available = store._management_debs(packages, runner=runner, applications=tmp_path,
                                             trusted_uid=owner, languages=("zh_CN",))
    assert available and len(rows) == 1
    row = rows[0]
    assert (row["id"], row["name"], row["version"], row["size"]) == ("vendor-work", "办公工具", "4.0", 6144)
    assert row["route"] == "inspect" and "not-read" not in repr(row)
    assert len(calls) == 1 and calls[0][0] == "/usr/bin/dpkg-query"


def test_failed_scan_is_not_mistaken_for_an_empty_inventory(tmp_path):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("dpkg-query", 1)
    assert store._management_debs(None, runner=timeout) == ([], False)
    assert store._management_debs({}, runner=timeout) == ([], False)
    assert store._management_debs({}, applications=tmp_path, trusted_uid=tmp_path.stat().st_uid,
        runner=lambda *a, **kw: SimpleNamespace(returncode=1, stdout="", stderr="")) == ([], True)


def test_catalog_dedup_does_not_confuse_distinct_formats_or_impersonate_local_deb():
    good = mocked_catalog()
    web = mocked_catalog("other", installation_mode="website")
    known_wine = mocked_catalog("reviewed-wine", source="wine-official")
    debs = [dict(kind="deb", id="priority-app", name="Alias", route="inspect", size=1000),
            dict(kind="deb", id="other", name="Real DEB", route="inspect")]
    compatible = {"flatpaks": [
                      dict(ref=APP,name="Notes",version="",origin="example",scope="user",can_update=True,installed_size=2048),
                      dict(ref=APP,name="Notes",version="1",origin="old",scope="system",installation="default"),
                      dict(ref=APP,name="Duplicate",scope="user"),
                      dict(ref="app/bad;command/x86_64/stable",scope="user"),
                  ],
                  "appimages": [
                      dict(ok=True,state="installed",app_id=IMAGE,name="Image",size=4096),
                      dict(ok=True,state="installed",app_id="../../not-a-ref",name="Invalid"),
                  ],
                  "wine": [
                      dict(state="installed",app_id="reviewed-wine",name="Same receipt"),
                      dict(state="installed",app_id="honest-wine",name="Utility",size=123),
                      dict(state="failed",app_id="not-installed",name="Don't show"),
                  ]}
    rows = store._management_rows([good, good, web, known_wine], debs, compatible)
    known = [r for r in rows if r["kind"] == "deb" and r["id"] == "priority-app"]
    assert len(known) == 1 and known[0]["item"] is good and known[0]["size"] == 1000
    assert next(r for r in rows if r["id"] == "other")["route"] == "inspect"
    flatpak = [r for r in rows if r["kind"] == "flatpak"]
    assert {r["route"] for r in flatpak} == {"flatpak", "inspect"} and len(flatpak) == 2
    assert next(r for r in flatpak if r["route"] == "flatpak")["version"] == ""
    images = [r for r in rows if r["kind"] == "appimage"]
    assert len(images) == 1 and images[0]["size"] == 4096 and not images[0]["version"]
    wine = [r for r in rows if r["kind"] == "wine"]
    assert len(wine) == 2 and {r["route"] for r in wine} == {"wine"}
    assert next(r for r in wine if r["id"] == "reviewed-wine")["item"] is known_wine
    assert not next(r for r in wine if r["id"] == "honest-wine").get("size")


def test_protected_local_package_cannot_borrow_catalog_actions():
    sys = mocked_catalog("sys-pack")
    row, = store._management_rows([sys],
        [dict(kind="deb", id="sys-pack", name="System", route="inspect", protected=True)],
        {"flatpaks": [], "appimages": [], "wine": []})
    assert row["route"] == "inspect" and row["protected"]
    assert store._management_size(0) is None
    assert store._management_size(True) is None
    assert store._management_size("1024") is None



def test_appimage_needs_exact_managed_receipt_and_hash_for_catalog_version():
    recipe = mocked_catalog("reviewed-image")
    recipe["_installed_state"].update(managed_id=IMAGE, sha256="b" * 64)
    receipt = dict(ok=True, state="installed", app_id=IMAGE, name="Image", size=4096, sha256="b" * 64)
    matched, = store._management_rows([], [], {"appimages": [receipt]}, portable=[recipe])
    assert matched["route"] == "catalog" and matched["version"] == "1.2"
    changed, = store._management_rows([], [], {"appimages": [dict(receipt, sha256="c" * 64)]},
                                      portable=[recipe])
    assert changed["route"] == "appimage" and not changed["version"]


def test_package_center_deep_link_only_opens_a_validated_current_inventory_view(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "apps/ming-compat"))
    from center import main
    center = sys.modules[main.__module__]
    visits = []
    monkeypatch.setattr(center, "show", lambda path, selection=None: visits.append((path, selection)) or 0)
    monkeypatch.setattr(center.os, "getuid", lambda: 1000)
    monkeypatch.setattr(center.os, "geteuid", lambda: 1000)
    assert main(["--manage-flatpak", APP]) == 0
    assert main(["--manage-appimage", IMAGE]) == 0
    assert visits == [(None, ("flatpak", APP)), (None, ("appimage", IMAGE))]
    for args in (["--manage-appimage", "../../wrong"], ["--manage-flatpak", "app/org.invalid/../stable"],
                 ["--manage-appimage", IMAGE, "personal.deb"]):
        with pytest.raises(SystemExit) as failure:
            main(args)
        assert failure.value.code == 2
    assert len(visits) == 2

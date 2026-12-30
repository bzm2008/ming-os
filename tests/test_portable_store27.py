"""Synthetic structural AppImages only. No real network, media, accounts or execution."""
from dataclasses import replace
from email.message import Message
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest
import test_firefox_app_chain as contracts


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps/ming-compat"), str(ROOT / "assets")]
import ming_appimage_storage as storage
import portable_store27 as store
del sys.path[:2]

routes = storage.routes
UUID = "398275b4-6d2b-4f14-84bc-1f9efcde54ac"
REDIRECT = ("https://release-assets.githubusercontent.com/github-production-release-asset/"
            "123/5b18d72c-6307-4784-9064-1c2cbd7e40d2?sp=r&sig=test%2Bonly")


class Response(io.BytesIO):
    def __init__(self, data=b"", status=200, location=None):
        super().__init__(data)
        self.status = status
        self.headers = Message()
        self.headers["Content-Length"] = str(len(data))
        if location:
            self.headers["Location"] = location


@pytest.fixture
def lab(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    home, other = base / "home", base / "other"
    home.mkdir(mode=0o700)
    other.mkdir(mode=0o700)
    info = other.stat()
    disk = routes.storage.Root(other, info.st_dev, info.st_ino, 4096*routes.MIB, 2048*routes.MIB, True, True)
    devices = [routes.Target(UUID, disk, 3, True)]
    monkeypatch.setattr(routes, "targets", lambda _: devices)
    monkeypatch.setattr(routes, "allows_programs", lambda _: True)
    mod = contracts.load_module("portable_installer", ROOT / "assets/ming-appimage-installer.py")

    class Installer(mod.AppImageInstaller):
        def __init__(self, home):
            super().__init__(home=home, uid_getter=lambda: 1000, architecture="amd64")

        def _storage(self):
            return storage.Managed(self, mod.AppImageError)

    monkeypatch.setattr(mod, "AppImageInstaller", Installer)
    monkeypatch.setattr(store, "_runtime", lambda: (mod, storage, home))
    monkeypatch.setattr(os, "execv", lambda *_: pytest.fail("executed"))
    monkeypatch.setattr(os, "execve", lambda *_: pytest.fail("executed"))
    monkeypatch.setenv("HTTPS_PROXY", "http://untrusted.invalid")
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic")
    fake = base / "sample.AppImage"
    contracts.AppImageInstallerContracts.structural_type2(mod, fake)
    bodies = {}
    pins = []
    for i in range(1, 5):
        body = fake.read_bytes()[:-1] + bytes([i])
        pin = store.Release(f"{i}.0", f"v{i}", i + 20, i + 30, f"foo-{i}.AppImage",
                            len(body), hashlib.sha256(body).hexdigest())
        bodies[pin.sha256] = body
        pins.append(pin)
    item = store.Product("foo", "示例（合成测试）", "MingLab/Foo", pins[0], pins[1])
    responses, calls = [], []

    class Offline:
        def __init__(self, host, timeout):
            self.host = host
            assert 0 < timeout <= 15

        def request(self, method, path, headers):
            assert method == "GET" and set(headers) == {"User-Agent", "Accept"}
            calls.append((self.host, path, headers["Accept"]))

        def getresponse(self):
            return responses.pop(0)

        def close(self):
            pass

    monkeypatch.setattr(store.http.client, "HTTPSConnection", Offline)

    def publish(product=item, *, redirect=True, body=None, release_change=None, asset_change=None):
        pin = product.current
        asset = dict(id=pin.asset_id, state="uploaded", name=pin.filename, size=pin.size,
                     digest="sha256:" + pin.sha256,
                     url=f"https://api.github.com/repos/{product.repo}/releases/assets/{pin.asset_id}")
        asset.update(asset_change or {})
        release = dict(id=pin.release_id, tag_name=pin.tag, assets=[asset], draft=False, prerelease=False)
        release.update(release_change or {})
        responses[:] = [Response(json.dumps(release).encode())]
        if redirect:
            responses.append(Response(status=302, location=REDIRECT))
        responses.append(Response(bodies[pin.sha256] if body is None else body))
        monkeypatch.setattr(store, "APPLICATIONS", (product,))

    def apply(action="auto", **kwargs):
        plan = store.review("foo", action)
        return store.apply(plan, confirmed=True, **kwargs)["installed"]

    monkeypatch.setattr(store, "APPLICATIONS", (item,))
    return SimpleNamespace(**locals(), app=Installer(home))


def no_cache(lab):
    assert not list(lab.base.rglob("ming-portable-*"))


def test_read_only_review_and_fresh_confirmation(lab):
    plan = store.review("foo")
    assert not list(lab.home.iterdir()) and not lab.calls
    assert plan["action"] == "install" and plan["target"] == lab.item.current
    for wrong in ("", "../foo", 42):
        with pytest.raises(store.Problem):
            store.review(wrong)
    for changed in (dict(target=lab.item.previous), dict(install_directory="/tmp"), dict(placement="123"),
                    dict(description="skip"), dict(action="remove"), dict(action="update")):
        with pytest.raises(store.Problem):
            store.apply(dict(plan, **changed), confirmed=True)
    for confirmed in (False, 1, "true"):
        with pytest.raises(store.Problem):
            store.apply(plan, confirmed=confirmed)
    assert not lab.calls and not list(lab.home.iterdir())


def test_guest_approval_matches_real_store_update_description(lab, monkeypatch):
    # Use the product formatter, not a duplicated dialog in the guest test.
    guest = contracts.load_module("ming_portable_guest_copy",
                                  ROOT / "tools/qa/portable-vm27/portable_guest.py")
    monkeypatch.setattr(guest, "HOME", lab.home)
    initial = replace(lab.item, current=replace(lab.pins[1], tag="v2.0"))
    lab.publish(initial)
    lab.apply()
    product = replace(initial, previous=initial.current, current=replace(lab.pins[2], tag="v3.0"))
    lab.publish(product)
    review = store.review("foo", "update")
    pair = dict(name=product.name, repository=product.repo,
                old=vars(product.previous), new=vars(product.current))
    text = review["description"]
    assert guest.preview_matches(text, pair)
    for phrase in (product.repo, product.current.sha256, "未验证厂商签名", "不会自动运行",
                   "本账户的文件和网络", "不受额外沙盒隔离", str(Path(review["install_directory"]))):
        assert phrase in text
        assert not guest.preview_matches(text.replace(phrase, "…"), pair)


@pytest.mark.parametrize("secondary", [False, True])
def test_real_installer_lifecycle_multi_generation(lab, secondary):
    if secondary:
        routes.configure(lab.home, "prefer", lab.devices[0])
    lab.publish()
    progress = []
    installed = lab.apply(progress=lambda n, size: progress.append((n, size)))
    first = Path(installed["installed_file"])
    assert first.read_bytes() == lab.bodies[lab.item.current.sha256]
    assert first.is_relative_to(lab.other if secondary else lab.home)
    assert bool(installed["volume"]) == secondary
    assert progress[-1] == (lab.item.current.size,) * 2
    assert lab.calls == [
        (store.API, "/repos/MingLab/Foo/releases/22", "application/vnd.github+json"),
        (store.API, "/repos/MingLab/Foo/releases/assets/32", "application/octet-stream"),
        (store.CDN, REDIRECT.split(store.CDN)[1], "application/octet-stream")]
    assert store.review("foo")["action"] == "current"
    keep = first.parent / "preferences"
    keep.write_bytes(b"keep")
    launcher = Path(installed["desktop_file"])
    assert ("ming-appimage-installer run " + installed["managed_id"]) in launcher.read_text()
    for i in (2, 3):
        product = replace(lab.item, previous=lab.pins[i - 1], current=lab.pins[i],
                          origins=(lab.pins[1].sha256,) if i == 3 else ())
        lab.publish(product, redirect=False)
        updated = lab.apply("update")
        assert Path(updated["installed_file"]).read_bytes() == lab.bodies[product.current.sha256]
        assert updated["managed_id"] == installed["managed_id"]
        assert store.review("foo")["can_rollback"] == secondary
        if secondary:
            restored = lab.apply("rollback")
            assert restored["sha256"] == product.previous.sha256
            with pytest.raises(store.Problem):
                store.review("foo", "rollback")
            lab.publish(product)
            assert lab.apply()["sha256"] == updated["sha256"]
        else:
            assert not first.exists()
            with pytest.raises(store.Problem):
                store.review("foo", "rollback")
    assert lab.apply("remove") is None and not launcher.exists()
    assert not list(first.parent.glob("*.AppImage")) and keep.read_bytes() == b"keep"
    assert store.review("foo")["action"] == "install"
    no_cache(lab)


@pytest.mark.parametrize("change", [
    {"repo": "foo/../bar"}, {"repo": "foo/bar?token=1"}, {"name": "../foo"}, {"name": "a\nx"},
    {"asset_id": 0}, {"size": True}, {"tag": "foo?token=1"}, {"filename": "../foo.AppImage"},
    {"sha256": "1" * 63}, {"version": "0.1"}, {"version": "1.0.0"}])
def test_catalog_is_not_a_url_or_path(lab, monkeypatch, change):
    item = (replace(lab.item, **change) if set(change) & {"repo", "name"}
            else replace(lab.item, current=replace(lab.item.current, **change)))
    monkeypatch.setattr(store, "APPLICATIONS", (item,))
    with pytest.raises(store.Problem):
        store.review("foo")
    assert not lab.calls


@pytest.mark.parametrize("data", [
    dict(asset_change={"id": 888}), dict(asset_change={"digest": "sha256:" + "e" * 64}),
    dict(asset_change={"state": "new"}), dict(asset_change={"url": "https://example.invalid"}),
    dict(asset_change={"name": "another.AppImage"}), dict(asset_change={"size": 32}),
    dict(release_change={"draft": True}), dict(release_change={"prerelease": True}),
    dict(release_change={"id": 1234}), dict(release_change={"tag_name": "v5"})])
def test_changed_release_stops_before_binary(lab, data):
    lab.publish(**data)
    with pytest.raises(store.Problem):
        lab.apply()
    assert len(lab.calls) == 1 and not lab.app.managed_dir.exists()
    no_cache(lab)


@pytest.mark.parametrize("location", [
    REDIRECT.replace("https:", "http:"), REDIRECT.replace(".com/", ".com.invalid/"),
    REDIRECT.replace("https://", "https://user@"), REDIRECT.replace("/123/", "/../"),
    REDIRECT.replace(".com/", ".com:443/"), REDIRECT + "#unsafe", REDIRECT + "\\unsafe",
    "https://release-assets.githubusercontent.com/any", "file:///tmp/anything"])
def test_untrusted_redirect_is_not_followed_or_logged(lab, location):
    lab.publish()
    lab.responses[1] = Response(status=302, location=location)
    with pytest.raises(store.Problem) as error:
        lab.apply()
    assert "sig=" not in str(error.value) and len(lab.calls) == 2
    no_cache(lab)


@pytest.mark.parametrize("failure", ["digest", "size", "short", "twice", "timeout", "partial", "shape", "cancel"])
def test_failed_transfer_cleans_private_cache_and_never_commits(lab, failure, monkeypatch):
    lab.publish()
    cancel = threading.Event()
    if failure == "digest":
        lab.responses[-1] = Response(b"!" * lab.item.current.size)
    if failure == "size":
        lab.responses[-1] = Response(b"!" * (lab.item.current.size + 1))
    if failure == "short":
        lab.responses[-1].truncate(45)
    if failure == "twice":
        lab.responses[-1] = Response(status=302, location=REDIRECT)
    if failure == "timeout":
        def fail(_):
            raise TimeoutError(REDIRECT)
        lab.responses[-1].read1 = fail
    if failure == "partial":
        lab.responses[-1].status = 206
    if failure == "shape":
        body = b"!" * lab.item.current.size
        digest = hashlib.sha256(body).hexdigest()
        lab.publish(replace(lab.item, current=replace(lab.item.current, sha256=digest)), body=body)

    def progress(*_):
        file, = lab.home.rglob("*.AppImage")
        assert file.parent.stat().st_mode & 0o777 == 0o700 and file.stat().st_mode & 0o777 == 0o600
        if failure == "cancel":
            cancel.set()

    with pytest.raises(store.Problem) as error:
        lab.apply(cancel=cancel, progress=progress)
    assert "sig=" not in str(error.value) and not lab.app.managed_dir.exists()
    no_cache(lab)


@pytest.mark.parametrize("failure", ["replug", "offline", "low", "disable", "marker", "before_commit"])
def test_secondary_does_not_fallback_or_switch_after_approval(lab, failure, monkeypatch):
    routes.configure(lab.home, "prefer", lab.devices[0])
    lab.publish()
    installed = lab.apply()
    first = Path(installed["installed_file"])
    lab.publish(replace(lab.item, previous=lab.pins[1], current=lab.pins[2]))
    plan = store.review("foo")

    def change(*_):
        original = lab.devices[0]
        if failure == "offline":
            lab.devices.clear()
        elif failure == "low":
            lab.devices[0] = replace(original, root=replace(original.root, available=10))
        elif failure == "disable":
            routes.configure(lab.home, "disable")
        elif failure == "marker":
            (lab.other / routes.MARKER).unlink()
        else:
            lab.devices[0] = replace(original, generation=10)

    if failure == "before_commit":
        original = lab.Installer.install

        def just_before_lock(app, *args):
            change()
            return original(app, *args)

        monkeypatch.setattr(lab.Installer, "install", just_before_lock)
    with pytest.raises(store.Problem):
        store.apply(plan, confirmed=True, progress=None if failure == "before_commit" else change)
    assert first.read_bytes() == lab.bodies[lab.item.current.sha256]
    assert not list(lab.home.rglob("*.AppImage"))
    no_cache(lab)


@pytest.mark.parametrize("case", ["alias", "other", "changed", "launcher", "extra", "concurrent", "interrupted"])
def test_wrong_identity_or_racing_update_preserves_owner_files(lab, monkeypatch, case):
    lab.publish()
    installed = lab.apply()
    first = Path(installed["installed_file"])
    other = lab.base / "other.AppImage"
    other.write_bytes(lab.bodies[lab.pins[3].sha256])
    lab.publish(replace(lab.item, previous=lab.pins[1], current=lab.pins[2]))
    plan = store.review("foo", "remove" if case == "extra" else "auto")
    if case == "alias":
        first.rename(first.with_suffix(".saved"))
        first.symlink_to(other)
    elif case == "other":
        conflict = other.with_name(lab.item.name + ".AppImage")
        conflict.write_bytes(other.read_bytes())
        assert lab.app.install(conflict, lab.pins[3].sha256)["ok"]
    elif case == "changed":
        first.write_bytes(other.read_bytes())
    elif case == "launcher":
        Path(installed["desktop_file"]).write_bytes(b"someone else")
    elif case == "extra":
        extra = first.parent / ("e" * 64 + ".AppImage")
        extra.write_bytes(b"unrelated")
    elif case == "concurrent":
        original = lab.Installer.install

        def just_before_lock(app, *args):
            assert original(lab.app, other, lab.pins[3].sha256, installed["managed_id"])["ok"]
            return original(app, *args)

        monkeypatch.setattr(lab.Installer, "install", just_before_lock)
    elif case == "interrupted":
        def stop(*_):
            raise OSError("no space")
        monkeypatch.setattr(lab.Installer, "_atomic_write", stop)

    with pytest.raises(store.Problem):
        store.apply(plan, confirmed=True)
    if case == "concurrent":
        assert lab.app.list_installed()["apps"][0]["sha256"] == lab.pins[3].sha256
    elif case == "alias":
        assert first.is_symlink() and other.read_bytes() == lab.bodies[lab.pins[3].sha256]
    elif case == "changed":
        assert first.read_bytes() == other.read_bytes()
    else:
        assert first.read_bytes() == lab.bodies[lab.item.current.sha256]
    if case == "extra":
        assert extra.read_bytes() == b"unrelated"
    if case == "launcher":
        assert Path(installed["desktop_file"]).read_bytes() == b"someone else"
    no_cache(lab)


def test_missing_rollback_or_foreign_initial_digest_refused(lab, monkeypatch):
    routes.configure(lab.home, "prefer", lab.devices[0])
    lab.publish()
    first = Path(lab.apply()["installed_file"])
    product = replace(lab.item, previous=lab.pins[1], current=lab.pins[2])
    lab.publish(product)
    current = lab.apply()
    json.dumps(current)
    assert store.review("foo")["can_rollback"]
    first.unlink()
    with pytest.raises(store.Problem):
        store.review("foo", "rollback")
    assert Path(current["installed_file"]).read_bytes() == lab.bodies[product.current.sha256]
    monkeypatch.setattr(store, "APPLICATIONS", (replace(product, previous=lab.pins[0]),))
    with pytest.raises(store.Problem):
        store.review("foo", "remove")


def test_stale_catalog_after_confirmation_and_cancel_during_inspection(lab, monkeypatch):
    lab.publish()
    with pytest.raises(store.Problem):
        lab.apply(progress=lambda *_: monkeypatch.setattr(store, "APPLICATIONS", ()))
    cancel = threading.Event()
    original = lab.Installer.inspect

    def during_inspect(*args):
        cancel.set()
        return original(*args)

    monkeypatch.setattr(lab.Installer, "inspect", during_inspect)
    lab.publish()
    with pytest.raises(store.Problem, match="已取消"):
        lab.apply(cancel=cancel)
    assert not lab.app.list_installed()["apps"]
    no_cache(lab)


def test_untrusted_home_or_cache_parent(lab):
    lab.publish()
    for directory in (".local", ".cache"):
        path = lab.home / directory
        path.symlink_to(lab.other, target_is_directory=True)
        with pytest.raises(store.Problem):
            lab.apply()
        assert not list(lab.other.iterdir()) and not lab.calls
        path.unlink()


def test_no_blind_success_after_manager_readback_failure(lab, monkeypatch):
    original = lab.Installer._success

    def stale(app, *args, **kwargs):
        result = original(app, *args, **kwargs)
        Path(result["desktop_file"]).write_bytes(b"replaced after write")
        return result

    monkeypatch.setattr(lab.Installer, "_success", stale)
    lab.publish()
    with pytest.raises(store.Problem, match="桌面入口"):
        lab.apply()
    no_cache(lab)


def test_no_blind_removal_success_when_mount_disappears(lab, monkeypatch):
    routes.configure(lab.home, "prefer", lab.devices[0])
    lab.publish()
    lab.apply()
    original = lab.Installer._success

    def unplug(app, *args, **kwargs):
        result = original(app, *args, **kwargs)
        lab.devices.clear()
        return result

    monkeypatch.setattr(lab.Installer, "_success", unplug)
    with pytest.raises(store.Problem, match="无法核实原安装盘"):
        lab.apply("remove")


def test_duplicate_lineage_or_unknown_owner_cannot_authorize(lab, monkeypatch):
    foreign = replace(lab.item, app_id="other", name="其他", repo="Other/Other",
                      previous=lab.pins[2], current=lab.pins[3], origins=(lab.item.current.sha256,))
    monkeypatch.setattr(store, "APPLICATIONS", (lab.item, foreign))
    with pytest.raises(store.Problem, match="冲突"):
        store.review("foo")
    monkeypatch.setattr(store, "APPLICATIONS", ())
    with pytest.raises(store.Problem, match="没有已审核"):
        store.review("foo")
    assert not lab.calls and not list(lab.home.iterdir())


def test_cache_cleanup_never_unlinks_foreign_replacement(lab):
    lab.publish()
    intruder = lab.base / "unrelated"
    intruder.write_bytes(b"keep")

    def swap(*_):
        cached, = lab.home.rglob("*.AppImage")
        cached.unlink()
        os.link(intruder, cached)

    with pytest.raises(store.Problem):
        lab.apply(progress=swap)
    assert intruder.read_bytes() == b"keep" and intruder.stat().st_nlink == 2
    assert not lab.app.managed_dir.exists()


def test_isolated_release_list_matches_reviewed_saber_releases():
    pins=json.loads((ROOT / "tools/qa/portable27/pins.json").read_bytes())["saber"]
    assert {row.app_id for row in store.APPLICATIONS}=={"saber","localsend"}
    item=store._entry("saber")
    assert item==store._entry("saber") and item.repo==pins["repository"] and item.name=="Saber"
    for version,pin in (("current",item.current),("previous",item.previous)):
        raw=pins[version]
        assert pin.version==raw["tag"][1:]
        assert all(getattr(pin,key)==raw[key] for key in ("sha256","tag","filename","release_id","asset_id","size"))
    for other in ("vnote","seafile","Saber"):
        with pytest.raises(store.Problem):
            store._entry(other)


def test_localsend_requires_both_exact_publisher_assets_and_approved_elf_checks(monkeypatch):
    review=json.loads((ROOT/"tools/qa/portable-abi27/localsend-audit.json").read_bytes())
    item=store._entry("localsend")
    assert review["pair_inspected"] and review["pair_anonymous_store_verified"]
    assert not review["launched"] and not review["release_approved"]
    assert item.repo == review["repository"] == "localsend/localsend"
    for label in ("previous","current"):
        row=getattr(item,label)
        expected=review["versions"][label]["pin"]
        assert row.tag=="v"+row.version
        assert all(getattr(row,field)==expected[field] for field in
                   ("release_id","asset_id","filename","size","sha256","tag"))
        for change in (dict(repo="wrong/target"),dict(name="other"),dict(app_id="unknown"),
                       {label: replace(row,sha256="a"*64)}):
            forged=replace(item, **change)
            monkeypatch.setattr(store,"APPLICATIONS",(forged,))
            with pytest.raises(store.Problem):
                store._entry(forged.app_id)


def test_manually_installed_exact_publisher_filename_survives_update(lab):
    source=lab.base/lab.item.previous.filename
    source.write_bytes(lab.bodies[lab.item.previous.sha256])
    receipt=lab.app.install(source,lab.item.previous.sha256)
    assert receipt["ok"]
    old=store.installed_status("foo")
    assert old==dict(installed=True,version="1.0",update=True)
    assert not lab.calls
    lab.publish()
    result=lab.apply("update")
    assert result["managed_id"]==lab.item.previous.sha256
    assert store.installed_status("foo")==dict(installed=True,version="2.0",update=False)
    assert lab.apply("remove") is None
    assert store.installed_status("foo") is None


@pytest.mark.parametrize("secondary", [True,False])
def test_installed_appimage_update_source_requires_payload_lineage_and_no_network(lab, secondary):
    if secondary:
        routes.configure(lab.home, "prefer", lab.devices[0])
    lab.publish()
    pin=lab.item.previous
    source=lab.base/pin.filename
    source.write_bytes(lab.bodies[pin.sha256])
    checked=lab.app.inspect(source)
    assert checked["ok"] and checked["sha256"]==pin.sha256
    receipt=lab.app.install(source,pin.sha256,placement=checked.get("placement"))
    assert receipt["ok"],receipt
    before=store.source_for_install(receipt)
    assert before==dict(app_id="foo",repo="MingLab/Foo",current="1.0",latest="2.0",update=True,hold="")
    for delta in (dict(app_id="f"*64),dict(sha256="a"*64),dict(installed_file="/tmp/not-the-payload"),
                  dict(legacy=True),dict(ok=False),dict(architecture="arm64"),dict(size=3)):
        assert store.source_for_install(dict(receipt,**delta)) is None
    assert not lab.calls
    lab.apply("update")
    assert store.source_for_install(receipt) is None
    count=len(lab.calls)
    updated,=lab.app.list_installed()["apps"]
    current=store.source_for_install(updated)
    assert current["latest"]==current["current"]=="2.0" and not current["update"]
    assert len(lab.calls)==count


def test_appimage_manual_selection_keeps_local_name_unbound(lab):
    lab.publish()
    file=lab.base/lab.item.previous.filename
    pin=lab.pins[2]
    file.write_bytes(lab.bodies[pin.sha256])
    entry=lab.app.install(file,pin.sha256)
    assert entry["ok"] and store.source_for_install(entry) is None
    assert not lab.calls


def test_publisher_filename_does_not_authorize_the_other_version(lab):
    source=lab.base/lab.item.current.filename
    source.write_bytes(lab.bodies[lab.item.previous.sha256])
    assert lab.app.install(source,lab.item.previous.sha256)["ok"]
    with pytest.raises(store.Problem):
        store.review("foo")
    assert not lab.calls


@pytest.mark.parametrize("runtime,expected", [
    ("glibc 2.41", "本机为 GLIBC 2.41。此版本所需的系统运行库版本更高"),
    ("glibc 2.9", "本机为 GLIBC 2.9。此版本所需的系统运行库版本更高"),
    ("glibc 2.43", "本机为 GLIBC 2.43。这两版在当前环境中尚未通过运行验证"),
    ("glibc 2.44", "本机为 GLIBC 2.44。这两版在当前环境中尚未通过运行验证"),
    (None, "未能确认本机 GLIBC 版本"), ("other libc", "未能确认本机 GLIBC 版本")])
def test_saber_hold_denies_previews_and_previously_confirmed_transactions(lab, monkeypatch, runtime, expected):
    item = store._HELD_SABER
    monkeypatch.setattr(store, "APPLICATIONS", (item,))
    monkeypatch.setattr(os, "confstr", lambda _: runtime, raising=False)
    plan = store.review("saber")
    assert plan["action"] == "unavailable" and not plan["installed"] and not plan["can_rollback"]
    assert expected in plan["description"] and "需要 GLIBC 2.43" in plan["description"]
    assert "1.37.2" in plan["description"] and "1.38.0" in plan["description"]
    assert ("本机为 GLIBC 2.41" in plan["description"]) == (runtime == "glibc 2.41")
    monkeypatch.setattr(store, "_manager", lambda: pytest.fail("should reject before storage access"))
    for action in ("install", "update", "rollback", "download"):
        with pytest.raises(store.Problem, match="暂不提供安装/更新"):
            store.review("saber", action)
        with pytest.raises(store.Problem, match="暂不提供安装/更新"):
            store.apply(dict(plan, action=action, description=""), confirmed=True)
    assert not lab.calls and not list(lab.home.iterdir())


@pytest.mark.parametrize("edition", ["previous", "current"])
def test_held_local_records_are_manageable_without_offering_updates(lab, monkeypatch, edition):
    # Metadata only. A mocked local record does not exercise vendor payloads.
    item = store._HELD_SABER
    pin = getattr(item, edition)
    monkeypatch.setattr(store, "APPLICATIONS", (item,))
    old = dict(managed_id=item.previous.sha256, sha256=pin.sha256, size=pin.size, version=pin.version,
               installed_file=str(lab.home / "existing.AppImage"), mount=None,
               previous=dict(sha256=item.previous.sha256, size=item.previous.size, architecture="amd64"))
    monkeypatch.setattr(store, "_installed", lambda *a, **kw: old)
    assert store.installed_status("saber") == dict(installed=True, version=pin.version, update=False)
    status = store.review("saber")
    assert status["action"] == "unavailable" and status["installed"] == old and not status["can_rollback"]
    plan = store.review("saber", "remove")
    assert plan["target"] == pin and not plan["can_rollback"] and "保留个人资料" in plan["description"]
    with pytest.raises(store.Problem):
        store.apply(plan)
    monkeypatch.setattr(store, "_commit", lambda app, storage, action, cancel: action)
    assert store.apply(plan, confirmed=True) == plan
    assert not lab.calls and not list(lab.home.iterdir())


def test_synthetic_brand_and_digest_aliases_cannot_reopen_channel(lab, monkeypatch):
    for forged in (replace(lab.item, app_id="saber"), replace(lab.item, name="Saber"),
                   replace(lab.item, repo="Saber-Notes/Saber"),
                   replace(lab.item, origins=(store._HELD_SABER.current.sha256,))):
        monkeypatch.setattr(store, "APPLICATIONS", (forged,))
        with pytest.raises(store.Problem, match="审核范围"):
            store.review(forged.app_id)
    assert not lab.calls

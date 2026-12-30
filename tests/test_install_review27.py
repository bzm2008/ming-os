"""Synthetic transaction checks. No service manager, real package or credentials."""
import copy
import importlib.util
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
src = ROOT / "assets"


def module(stem):
    spec = importlib.util.spec_from_file_location("review_under_test",src/(stem+".py"))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


review = module("ming_install_review")
apt = review.load()


def sample(cached=False):
    fields=dict(version="1.0",architecture="amd64",source="Debian · trixie/main",sha256="a"*64,
                archive_bytes=42,previous_version=None,installed_bytes=1024,size_known=True)
    return apt._plan(dict(fields,name="fixture",cached=False,download_bytes=0),
                     [dict(fields,name="hello",cached=cached,download_bytes=0 if cached else 42)])


def enough(_):
    return SimpleNamespace(free=2**32)


def test_approval_binds_extra_cost_sources_and_versions():
    initial=sample()
    packet=review.confirm_packet(initial)
    assert packet["approval"]==review.approval(initial)
    assert "hello" in review.detail_lines(packet) and "需要联网" in review.summary(packet)
    assert "无需联网" in review.summary(sample(True))
    assert "sha256" not in packet["primary"]
    assert review.check(initial,online=lambda:True,space=enough)==initial
    cached=sample(True)
    assert cached["digest"]==initial["digest"] and review.approval(cached)!=packet["approval"]
    review.checked_after_download(initial,cached)
    for key,value in (("name","different"),("version","1.1"),("source","other"),
                      ("previous_version","0.9"),("sha256","b"*64)):
        altered=copy.deepcopy(cached)
        altered["dependencies"][0][key]=value
        fresh=apt._plan(altered["primary"],altered["dependencies"])
        with pytest.raises(review.Refused):
            review.checked_after_download(initial,fresh)
    with pytest.raises(review.Refused):
        review.checked_after_download(initial,initial)
    with pytest.raises(review.Refused):
        review.check(initial,expected=review.approval(cached),online=lambda:True,space=enough)


def test_refusal_is_actionable_and_offline_install_remains_available(tmp_path):
    (tmp_path/"lo").mkdir()
    assert not review.route_available(tmp_path)
    with pytest.raises(review.Refused,match="需要联网"):
        review.check(sample(),online=lambda:False,space=enough)
    assert review.check(sample(True),online=lambda:False,space=enough)
    with pytest.raises(review.Refused,match="空间"):
        review.check(sample(True),online=lambda:False,space=lambda _: SimpleNamespace(free=0))
    (tmp_path/"eth1").mkdir()
    (tmp_path/"eth1"/"operstate").write_text("up\n")
    assert review.route_available(tmp_path)
    with pytest.raises(review.Refused,match="hello"):
        review.check(apt._failure("missing","hello"))
    assert "待确认" in review.summary(dict(sample(),size_known=False))


def test_only_an_exact_response_can_approve_an_outstanding_plan():
    token=review.approval(sample())
    for raw in [b"",b"p",b"n",b"y",b"Y"+token.encode(),b"y"+b"a"*64,b"y"+token.encode()]:
        r,w=os.pipe()
        try:
            os.write(w,raw)
            os.close(w)
            assert review.confirmed(r,token,timeout=.2)==(raw==b"y"+token.encode())
        finally:
            os.close(r)
    r,w=os.pipe()
    try:
        assert not review.confirmed(r,token,timeout=.01)
    finally:
        os.close(w)
        os.close(r)


def test_download_and_install_are_separate_tightly_scoped_apt_operations():
    command=("apt-get","-y","--no-remove","--no-install-recommends","install","/tmp/fixture.deb")
    dry=review.secure_target(command)
    run=review.secure_target(command,cached=True)
    assert "--download-only" in dry and "--no-download" not in dry
    assert "Dir::Bin::Methods=/usr/local/lib/ming-os/apt-file-methods" in run
    assert "--no-download" not in run and "--download-only" not in run
    for argv in (dry,run):
        assert argv[-2:]==command[-2:] and "--no-remove" in argv
        assert "APT::Get::AllowUnauthenticated=false" in argv
        assert "APT::Get::AllowDowngrades=false" in argv
        assert "--allow-unauthenticated" not in argv and "-f" not in argv
    with pytest.raises(review.Refused):
        review.secure_target(("apt-get","remove","hello"))


def test_staged_basename_and_path_never_grant_any_access():
    agreed=review.approval(sample())
    filename=review.staged_name("c"*32,agreed)
    assert review.STAGED.fullmatch(filename)[1]==agreed
    for token in ("../a","c"*31,"d"*33,"g"*32):
        with pytest.raises(review.Refused):
            review.staged_name(token,agreed)
    with tempfile.TemporaryDirectory() as folder:
        with pytest.raises(review.Refused):
            review.private_source(Path(folder)/filename,1000,Path(folder))


@pytest.mark.parametrize("prefix", [(), ("ming-os",), ("ming-os","store")])
def test_store_staging_creates_every_intermediate_privately(tmp_path, prefix):
    base = tmp_path.resolve()
    base.chmod(0o700)
    for n in range(len(prefix)):
        base.joinpath(*prefix[:n+1]).mkdir(mode=0o755)
        base.joinpath(*prefix[:n+1]).chmod(0o755)
    result = review.prepare_stage(base)
    assert result == base.joinpath(*review.STAGES)
    for n in range(1,4):
        assert base.joinpath(*review.STAGES[:n]).stat().st_mode & 0o777 == (0o755 if n<=len(prefix) else 0o700)
    assert review.prepare_stage(base)==result


@pytest.mark.parametrize("depth", (1,2,3))
def test_new_staging_does_not_touch_group_writable_legacy_directories(tmp_path,depth):
    base=tmp_path.resolve()
    base.chmod(0o700)
    for n in range(1,depth+1):
        node=base.joinpath(*review.STAGES[:n])
        node.mkdir(mode=0o700)
    node.chmod(0o775)
    (node/"personal").write_bytes(b"keep")
    assert review.prepare_stage(base)==base/review.PRIVATE_STAGE
    assert review.prepare_stage(base).stat().st_mode & 0o777==0o700
    assert node.stat().st_mode & 0o777==0o775 and (node/"personal").read_bytes()==b"keep"
    assert [p.name for p in node.iterdir()]==["personal"]


def test_rejects_swapped_staging_or_world_writable_paths(tmp_path):
    base=tmp_path.resolve()
    other=base/"other"
    other.mkdir(mode=0o700)
    via=base/"ming-os"
    via.symlink_to(other,target_is_directory=True)
    with pytest.raises((OSError,review.Refused)):
        review.prepare_stage(base)
    assert not list(other.iterdir())
    via.unlink()
    via.mkdir()
    via.chmod(0o777)
    with pytest.raises(review.Refused):
        review.prepare_stage(base)
    via.chmod(0o775)
    fallback=base/review.PRIVATE_STAGE
    fallback.symlink_to(other,target_is_directory=True)
    with pytest.raises((OSError,review.Refused)):
        review.prepare_stage(base)
    assert not list(other.iterdir())


def test_cache_creation_keeps_home_intact(tmp_path,monkeypatch):
    home=tmp_path.resolve()
    monkeypatch.setenv("HOME",str(home))
    root=home/".cache"
    data=review.prepare_stage(root)
    assert data==root.joinpath(*review.STAGES) and root.stat().st_mode & 0o777==0o700
    assert len(set(review.stage_directories(1001,home)))==4
    assert home/review.PRIVATE_STAGE not in review.stage_directories(1001,home)
    root.chmod(0o775)
    with pytest.raises(review.Refused):
        review.prepare_stage(root)
    assert root.stat().st_mode & 0o777==0o775


def test_running_client_guard_has_exact_boundaries_and_does_not_signal(tmp_path):
    assert set(review.INTERACTIVE_CLIENTS) == {"bytedance-feishu-stable","com.alibabainc.dingtalk","workbuddy","wps-office"}
    review.ensure_client_closed("unrelated",tmp_path/"missing")
    (tmp_path/"4").mkdir()
    (tmp_path/"51").mkdir()
    (tmp_path/"self").mkdir()
    (tmp_path/"self"/"exe").symlink_to("/opt/bytedance/feishu/feishu")
    for name,(root,title) in review.INTERACTIVE_CLIENTS.items():
        probe=tmp_path/"51"/"exe"
        probe.symlink_to(root.rstrip("/")+"-other/product")
        review.ensure_client_closed(name,tmp_path)
        probe.unlink()
        probe.symlink_to(root+"subfolder/secret-document")
        with pytest.raises(review.Refused) as exc:
            review.ensure_client_closed(name,tmp_path)
        assert exc.value.code=="application_running" and title in str(exc.value)
        assert "secret-document" not in str(exc.value)
        assert probe.is_symlink()
        probe.unlink()
        with pytest.raises(review.Refused) as missing:
            review.ensure_client_closed(name,tmp_path/"unknown")
        assert missing.value.code=="package_busy"

"""Trust boundaries and exact identity for the published DEBs. No external requests."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "tools/qa/domestic27"
CATALOG = ROOT / "assets/ming-store-catalog"
spec = importlib.util.spec_from_file_location("publisher_control", ROOT / "assets/ming-store-control.py")
control = importlib.util.module_from_spec(spec)
spec.loader.exec_module(control)
core = control._load_core()
HOLDS = {"xmind", "utools", "rubick", "tiny-rdm", "switchhosts", "picgo", "yank-note", "openlist-desktop", "drawio-desktop"}


def test_verified_package_points_to_one_exact_publisher_and_uses_verified_size():
    evidence = json.loads((QA / "deb-identities.json").read_bytes())["identities"]
    releases = json.loads((QA / "releases.json").read_bytes())["applications"]
    provider = core.VendorOfficialProvider(CATALOG)
    assert set(core.PUBLISHER_DEB_PINS) == set(evidence) and len(evidence) == 9
    assert HOLDS | core.VENDOR_PAGE_IDS == {row["app_id"] for row in provider.search("") if not row["enabled"]}
    for key, proof in evidence.items():
        app, = [row for row in releases if row["app_id"] == key]
        row = provider.get(key)
        reference = app["releases"][0]
        assert row["package_name"] == proof["package"] and row["version"] == proof["version"]
        assert row["desktop_ids"] == [proof["desktop"]] and row["vendor_homepage"] == reference["release_page"]
        assert row["identity"]["sha256"] == reference["sha256"] and row["download_size"] == reference["bytes"]
        assert row["download_url"] == reference["url"] and app["category"] in row["categories"]
        assert row["installed_size"] == proof["installed_bytes"] and proof["installed_bytes"] > 0
        assert ("估算" in row["installation_note"]) == (proof["size_source"]=="estimated-4k-blocks")
        assert not app.get("requires_explicit_license_acceptance_for_runtime")
        assert "--no-sandbox" not in proof["exec"]
        if key not in HOLDS:
            assert core.matches_publisher_deb(key, provider.resolve(key))


@pytest.mark.parametrize("key", sorted(HOLDS))
def test_unsupported_runtime_blocks_resolution_not_removal(key):
    provider = core.VendorOfficialProvider(CATALOG)
    with pytest.raises(core.ProviderUnavailable, match="暂停"):
        provider.resolve(key)
    assert provider.get(key)["protected"] is False


@pytest.mark.parametrize("changes", [
    {"version": "latest"}, {"app_id": "other"}, {"package_name": "other"},
    {"architectures": ["arm64"]}, {"desktop_ids":["other.desktop"]},
    {"identity":{"type":"sha256", "sha256":"0"*64}}, {"download_size": 100},
    {"download_url":"https://github.com/not/the-issued-file.deb"}, {"install_method":"other"}])
def test_do_not_trust_replaced_catalog_or_mismatched_privileged_plan(changes):
    provider = core.VendorOfficialProvider(CATALOG)
    candidate = provider.resolve("motrix")
    with patch.object(provider, "get", return_value=dict(candidate, **changes)):
        with pytest.raises(core.ProviderUnavailable):
            provider.resolve("motrix")
    ctl = control.StoreControl(catalog_root=CATALOG, runner=lambda *a,**kw:(0, "amd64", ""))
    ctl._secure_artifact_dir = Mock(side_effect=AssertionError("unexpected download"))
    request = SimpleNamespace(provider="vendor-official", app_id="motrix", request_id="b"*32)
    with pytest.raises(control.StoreControlError):
        ctl._official_install(request, candidate, dict(candidate, **changes), "install")
    ctl._secure_artifact_dir.assert_not_called()


@pytest.mark.parametrize("verb,present,arch", [
    ("install", True, "amd64"), ("update", False, None), ("update", True, "arm64"), ("update", True, "amd64")])
def test_no_unexpected_reinstallation_or_downgrade(verb,present,arch):
    provider = core.VendorOfficialProvider(CATALOG)
    candidate = provider.resolve("motrix")
    ctl = control.StoreControl(catalog_root=CATALOG, runner=lambda *a,**kw:(1, "", ""))
    request = SimpleNamespace(provider="vendor-official", app_id="motrix",
                              request_id="c"*32, expected_version=candidate['version'])
    ctl._provider = lambda _: provider
    ctl._load_request = lambda *args:(None,request)
    ctl._journal = Mock()
    ctl._installed = lambda name:dict(installed=present,version="9999",architecture=arch)
    ctl._official_install = Mock(side_effect=AssertionError("unexpected release mutation"))
    with pytest.raises(control.StoreControlError) as error:
        ctl._execute_request(1000, None, verb, request.request_id)
    assert error.value.state in ("candidate_changed","candidate_not_newer")
    ctl._official_install.assert_not_called()

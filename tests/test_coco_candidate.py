"""The candidate is an explicit, outside-project download, not an automatic install."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]/"assets/ming-store-catalog"


def test_only_the_approved_release_can_be_offered_as_a_local_coco_candidate():
    catalog=json.loads((ROOT/"vendor-official.json").read_bytes())
    item, = [x for x in catalog["applications"] if x["app_id"] == "cocomusic"]
    assert item["license"] == "GPL-3.0-only"
    assert item["architectures"] == ["amd64"]
    assert item["installation_mode"] == "user-provided"
    assert item["vendor_homepage"] == "https://github.com/markcxx/CoCoMusic/releases/tag/v0.1.8"
    assert not item.get("download_url") and not item.get("version")
    assert item["package_name"] == "cocomusic" and "未验证" in item["installation_note"]
    rows=json.loads((ROOT/"featured.json").read_bytes())["categories"]["影音"]
    assert [r["sources"] for r in rows if r["name"] == "CoCo Music"] == [[["vendor-official","cocomusic"]]]

"""Cross-check the built release catalog against the current, pinned lifecycle records."""
import copy
import json
from pathlib import Path
import runpy

import pytest

ROOT=Path(__file__).resolve().parents[1]
CHANNELS=json.loads((ROOT/"assets/ming-store-catalog/debian-apt.json").read_bytes())
REVIEW=json.loads((ROOT/"tools/iso27/tested-apps.json").read_bytes())
GATE=runpy.run_path(str(ROOT/"tools/iso27/reviewed-catalog.py"))
AUDIT=runpy.run_path(str(ROOT/"tools/qa/beta-audit27/audit.py"))


def test_clean_build_matches_independent_inventory():
    actual = GATE["project"](CHANNELS,REVIEW)
    class Files:
        def cat(self,path):
            if path=="usr/share/doc/ming-os/software-validation.json":
                return (ROOT/"tools/iso27/tested-apps.json").read_bytes()
            assert path=="usr/share/ming-os/store/catalog/debian-apt.json"
            return json.dumps(actual).encode()
    info=AUDIT["reviewed_catalog"](Files(),ROOT)
    assert info["additional"]==len(REVIEW["channels"]) and REVIEW["new_identities"]>=100
    assert info["deferred"]==len(REVIEW["held"]) and info["original"]==36
    assert info["hardware_support"]==1
    assert any(row["package_name"]=="firmware-b43-installer" for row in actual["applications"])
    assert "firmware-b43-installer" not in REVIEW["channels"]
    assert {"kylin-video","cherrytree","zanshin","ukui-system-monitor"} <= set(REVIEW["held"])
    assert all(row["package_name"] not in REVIEW["held"] for row in actual["applications"])


def test_no_admission_from_stale_claim_or_editing_identity():
    for mode in ("extra","missing","source","desktop","older","count","hash","package","remove-original"):
        data=copy.deepcopy(CHANNELS)
        proof=copy.deepcopy(REVIEW)
        name,row=next((k,v) for k,v in proof["channels"].items() if v["historical_upgrade"])
        item,=[i for i in data["applications"] if i["package_name"]==name]
        if mode=="extra":
            proof["channels"]["nonexistent"]=row
        elif mode=="missing":
            del proof["channels"][name]
        elif mode=="source":
            row["source"]="x"
        elif mode=="desktop":
            item["desktop_ids"]=["not-this-app.desktop"]
        elif mode=="older":
            row["old_version"]=row["version"]
        elif mode=="count":
            proof["new_identities"]+=1
        elif mode=="hash":
            row["zip_sha256"]=""
        elif mode=="package":
            item["package_name"]="changed-name"
        elif mode=="remove-original":
            data["applications"].remove(next(r for r in data["applications"] if not r.get("catalog_round")))
        with pytest.raises((ValueError,KeyError)):
            GATE["project"](data,proof)


def test_hardware_support_exception_rejects_changed_missing_duplicate_or_extra_rows():
    for mode in ("version", "package", "missing", "duplicate", "second"):
        data=copy.deepcopy(CHANNELS)
        item=next(row for row in data["applications"] if row.get("catalog_round")=="27-hardware-support")
        if mode=="version":
            item["version"]="candidate"
        elif mode=="package":
            item["package_name"]="another-package"
        elif mode=="missing":
            data["applications"].remove(item)
        elif mode=="duplicate":
            data["applications"].append(copy.deepcopy(item))
        else:
            data["applications"].append(dict(item,app_id="another-package"))
        with pytest.raises(ValueError):
            GATE["project"](data,REVIEW)

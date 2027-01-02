"""The history is only a visual hint. Never install code, issue requests or trust log fields."""
import importlib.util
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("store_recovery27", ROOT / "assets/ming-store.py")
store = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store)


def record(action="install", **kw):
    return dict(dict(provider="vendor-official", app_id="motrix", action=action, state="succeeded",
                     ok=True, installed_state={"installed":action!="remove"}), **kw)


def test_use_present_catalog_not_commands_titles_or_urls_in_the_journal():
    provider=store.StoreController().catalog.registry.get("vendor-official")
    item=dict(provider.get("motrix"), _installed_state={"installed":False})
    fake=record(name="wrong title", command=["not-an-app"], download_url="file:///tmp/nothing")
    with patch.object(store.subprocess, "run", side_effect=AssertionError("external action")):
        actual=store.previous_applications([item],[fake])
        assert actual == [item] and actual[0] is item
        assert store.previous_applications([item],[fake,record("remove")]) == []
        assert store.previous_applications([item],[fake,record("remove",ok=False)]) == [item]
        assert store.previous_applications([item],[record("remove"),record("update")]) == [item]
        for row in ({},record(ok=1),record(state="pending"),record(provider="missing"),
                    record(installed_state=[]),record(app_id=[]),record("remove")):
            assert not store.previous_applications([item],[row])
        for changes in (dict(protected=True),dict(enabled=False),dict(installation_mode="user-provided"),
                        dict(_installed_state={"installed":False,"state":"status_unavailable"}),
                        dict(_installed_state={"installed":True}),dict(_installed_state={})):
            assert not store.previous_applications([dict(item,**changes)],[fake])


def test_only_read_bounded_real_file(tmp_path):
    data = tmp_path/"records"
    data.write_text("x"*2200000 + "\n"+json.dumps(record())+"\n")
    link = tmp_path/"link"
    link.symlink_to(data)
    pipe = tmp_path/"pipe"
    os.mkfifo(pipe)
    assert store.StoreController.read_log(link)==store.StoreController.read_log(pipe)==[]
    assert store.StoreController.read_log(data)[-1]["app_id"]=="motrix"


def test_personal_catalog_is_local_and_excludes_unreviewed_apps():
    with patch.object(store.os, "uname", return_value=type("Machine",(),{"machine":"x86_64"})()), \
            patch.object(store.subprocess,"run",side_effect=AssertionError("no remote reads")):
        assert {row["app_id"] for row in store._publisher_search("Flatpak")}==store.PUBLISHER_RELEASES
        assert store._publisher_search("Quick PDF Join")[0]["source_id"]=="publisher-flatpak"
        assert not store._publisher_search("unreviewed_software")
        assert not store._publisher_search("NormCap")
        assert not store._publisher_search("Graphs")
    with pytest.raises(ValueError):
        store._publisher_panel("se.sjoerd.Graphs")
    with pytest.raises(ValueError):
        store._publisher_panel("com.example.NotReviewed")

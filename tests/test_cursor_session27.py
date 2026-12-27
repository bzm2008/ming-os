from pathlib import Path
import runpy
from types import SimpleNamespace
import pytest

cursor=runpy.run_path(str(Path(__file__).resolve().parents[1]/"assets/ming_cursor27.py"))


def test_theme_honors_existing_values_and_scales_once():
    read=cursor["read"]
    assert read({})==("MingJade",24,24)
    assert read({},"Adwaita",48)==("Adwaita",48,48)
    assert read({"care":{"enabled":True}},size=24)==("MingJade",24,36)
    assert read({"care.enabled":True,"care.cursor_scale":2.0,
                 "appearance":{"cursor_size":64,"cursor_theme":"Adwaita"}})==("Adwaita",64,128)
    assert read({"care":{"enabled":False,"cursor_scale":2}})[2]==24
    assert read({"care.enabled":True,"care.cursor_scale":float("nan")})[2]==24


def test_external_theme_is_not_replaced_or_interpreted_as_a_path():
    interface=SimpleNamespace(get_user_value=lambda _:SimpleNamespace(get_string=lambda:"ThirdParty"),
                              get_int=lambda _:32)
    with pytest.raises(ValueError):
        cursor["read"]({},*cursor["defaults"](interface))
    for value in (True,0,-1,257, 3.5,"24"):
        with pytest.raises(ValueError):
            cursor["read"]({"appearance.cursor_size":value})
    with pytest.raises(ValueError):
        cursor["read"]({"appearance.cursor_theme":"../../icons"})
    assert "xinput" not in Path("assets/ming-cursors27/apply-session").read_text()

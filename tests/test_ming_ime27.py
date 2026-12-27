"""Ming Yan 27. All files and Fcitx controller calls are synthetic."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from unittest.mock import patch

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "assets/ming-ime27"
sys.path.insert(0, str(SOURCE))
import ming_ime as ime
from install import install
sys.path.pop(0)


@pytest.fixture
def settings(tmp_path):
    return ime.Settings(tmp_path / "config", tmp_path / "data")


def test_wubi_and_privacy_upgrade_is_exact_and_non_destructive(settings):
    personal = settings.data / "table/wbx.user.dict"
    ime.atomic(personal, b"fixture")
    ime.atomic(settings.path("profile"), ime.RC1_PROFILE)
    ime.atomic(settings.path("config"), ime.RC1_CONFIG)
    settings.migrate()
    assert settings.migrate() == []
    assert "Name=wbx" in ime.read(settings.path("profile"))
    assert settings.private()
    for name, original in (("profile", ime.RC1_PROFILE), ("config", ime.RC1_CONFIG)):
        assert ime.read(settings.config / (name + ".ming27-rc1.bak")) == original
        ime.atomic(settings.path(name), original + "# retained\n")
        assert settings.migrate() == []
        assert ime.read(settings.path(name)) == original + "# retained\n"
    assert personal.read_bytes() == b"fixture"
    with patch.object(ime, "controller", return_value=("Default", "pinyin", "us", {},
                                                       [("pinyin",), ("wbx",), ("third-party",)])):
        assert ime.active_engines() == ["pinyin", "wbx"]


def test_wubi_corrections_and_local_privacy_controls(settings):
    settings.migrate()
    prefs = {"typo": False, "correction": "QWERTY", "wubi_count": "6",
             "wubi_order": "No", "wubi_learning": False}
    ime.atomic(settings.path(ime.WUBI), "[Table]\nHint=True\n")
    base = settings.options()
    journal = {}
    changes = settings.apply(prefs, journal)
    assert all(settings.options()[k] == v for k, v in prefs.items())
    assert "Hint=True" in ime.read(settings.path(ime.WUBI))
    with patch.object(ime, "controller"):
        assert not ime.reload_settings(changes)
    settings.undo(journal)
    assert settings.options() == base
    for invalid in ({"correction": "bogus"}, {"wubi_count": 30}, {"wubi_order": "#"}):
        with pytest.raises(ValueError):
            settings.apply(invalid)
    ime.atomic(settings.path("config"), "[Behavior/DisabledAddons]\n0=custom\n")
    ime.atomic(settings.path(ime.TABLE), "Prediction=True\n")
    settings.apply({"prediction": True})
    assert not settings.private()
    settings.apply({"offline": True})
    assert settings.private()
    assert "0=custom" in ime.read(settings.path("config"))
    assert "Prediction=False" in ime.read(settings.path(ime.TABLE))


def test_install_is_confined_and_all_theme_references_resolve(tmp_path):
    image = tmp_path / "image"
    image.mkdir()
    for root in (Path("/"), Path("."), image / "missing"):
        with pytest.raises(ValueError):
            install(root)
    outside = tmp_path / "outside"
    outside.mkdir()
    (image / "usr").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        install(image)
    assert not list(outside.iterdir())
    (image / "usr").unlink()
    install(image)
    install(image)
    assert os.access(image / "usr/local/bin/ming-ime", os.X_OK)
    skeleton = image / "etc/skel"
    config = ime.Settings(skeleton / ".config", skeleton / ".local/share")
    assert config.migrate() == []
    assert config.private()
    assert config.options()["theme"] == "system"
    assert config.options()["count"] == "5"
    assert not config.options()["vertical"]
    assert config.managed_rime()
    assert "Name=rime" in ime.read(config.path("profile"))
    assert "FirstRun=False" in ime.read(config.path(ime.PINYIN))
    assert "0=cloudpinyin" in ime.read(config.path("config"))
    for name in (ime.LIGHT, ime.DARK):
        folder = image / "usr/share/fcitx5/themes" / name
        config_text = (folder / "theme.conf").read_text()
        refs = set(re.findall(r"^Image=(.*)$", config_text, re.M))
        assert refs == {file.name for file in folder.glob("*.png")}
        assert {"previous.png", "next.png", "panel.png", "selection.png"} <= refs
        for asset in refs:
            assert (folder / asset).read_bytes().startswith(b"\x89PNG")
    result = subprocess.run([sys.executable, "-B", image / "usr/local/bin/ming-ime",
                             "--repair", "--json"], capture_output=True, check=True,
                            env={"HOME": str(skeleton), "PATH": os.environ["PATH"]})
    assert not json.loads(result.stdout)["repairs"][0]["changed"]


def test_migration_and_repair_preserve_user_files_including_old_rime(settings):
    paths = {
        "profile": b"[Groups/0]\nName=Custom\nDefaultIM=table\n",
        ime.UI: b"Theme=custom\nFont=Custom 14\n",
        "config": b"[Hotkey/TriggerKeys]\n0=Super+space\n",
        ime.PINYIN: b"PageSize=7\n# My custom pinyin\n[Fuzzy]\nC_CH=True\n",
        ime.RIME: b"patch:\n  schema_list: []\n",
    }
    for name, data in paths.items():
        ime.atomic(settings.path(name), data)
    for data in (settings.data / "pinyin/user.dict", settings.data / "rime/luna.userdb/CURRENT"):
        ime.atomic(data, b"unchanged")
        assert settings.migrate() == []
        assert data.read_bytes() == b"unchanged"
    for name, data in paths.items():
        assert settings.path(name).read_bytes() == data
    settings.apply({"vertical": True, "count": 8})
    assert settings.path(ime.RIME).read_bytes() == paths[ime.RIME]
    assert settings.path("profile").read_bytes() == paths["profile"]
    assert "Theme=custom" in ime.read(settings.path(ime.UI))
    assert "# My custom pinyin\n[Fuzzy]\nC_CH=True" in ime.read(settings.path(ime.PINYIN))
    assert "0=Super+space" in ime.read(settings.path("config"))


def test_migrate_known_legacy_once_with_backup(settings):
    ime.atomic(settings.path(ime.UI), ime.LEGACY_UI)
    ime.atomic(settings.path("config"), "[Behavior]\nDefaultPageSize=7\n")
    assert set(settings.migrate()) == set(ime.DEFAULTS) | {ime.RIME}
    assert settings.migrate() == []
    assert ime.read(settings.path(ime.UI).with_name("classicui.conf.ming27.bak")) == ime.LEGACY_UI
    assert not settings.options()["vertical"]


def test_preferences_apply_preserves_extensions_and_live_reload(settings):
    settings.migrate()
    path = settings.path("config")
    ime.atomic(path, ime.read(path).replace("0=Control+space", "0=Control+space\n1=Super+space"))
    edits = {"shortcut": ime.TRIGGERS[1], "hint": False, "vertical": True, "size": "18",
             "theme": ime.DARK, "count": "6", "L_N": True, "chinese": False, "paired": True}
    changed = settings.apply(edits)
    assert all(settings.options()[key] == value for key, value in edits.items())
    assert "1=Super+space" in ime.read(path)
    assert '  "menu/page_size": 6' in ime.read(settings.path(ime.RIME))
    assert settings.apply(edits) == []
    with patch.object(ime, "controller") as controller, patch.object(ime, "action") as action:
        assert ime.reload_settings(changed)
        controller.assert_any_call("ReloadConfig")
        for name in ("classicui", "pinyin", "punctuation"):
            controller.assert_any_call("ReloadAddonConfig", "(s)", name)
        action.assert_called_once_with("rime/deploy")
    with patch.object(ime, "controller", side_effect=OSError):
        assert not ime.reload_settings(changed)


def test_reject_invalid_settings_and_linked_files(settings, tmp_path):
    settings.migrate()
    for updates in ({"count": 11}, {"size": 0}, {"shortcut": "bad\nkey"}, {"theme": "bad"}):
        with pytest.raises(ValueError):
            settings.apply(updates)
    outside = tmp_path / "target"
    outside.write_text("Theme=custom\n")
    filename = settings.path(ime.UI)
    filename.unlink()
    filename.symlink_to(outside)
    assert settings.migrate() == []
    with pytest.raises(ValueError):
        settings.apply({"theme": ime.DARK})
    assert outside.read_text() == "Theme=custom\n"


def test_private_defaults_are_explicit_and_do_not_capture_passwords(settings):
    settings.migrate()
    ime.atomic(settings.path(ime.PINYIN), "CloudPinyinEnabled=True\n")
    ime.atomic(settings.path("config"), "[Behavior]\nAllowInputMethodForPassword=True\n")
    assert not settings.private()
    settings.apply({"offline": True})
    assert settings.private()
    assert "ShowPreeditForPassword=False" in ime.read(settings.path("config"))


def test_no_overwrite_on_dict_import_export_and_reject_lossy_conversion(settings, tmp_path):
    source = tmp_path / "词表.txt"
    source.write_text("铭言 ming'yan -2\n")
    personal = settings.data / "pinyin/user.dict"
    ime.atomic(personal, b"synthetic words")
    destination = tmp_path / "export.txt"

    def copy(*args):
        args[-1].write_bytes(args[-2].read_bytes())

    with patch.object(ime, "convert", side_effect=copy):
        assert settings.import_dict(source) == 1
        with pytest.raises(FileExistsError):
            settings.import_dict(source)
        settings.export_dict(destination)
        with pytest.raises(FileExistsError):
            settings.export_dict(destination)
    assert destination.read_bytes() == personal.read_bytes()
    assert destination.stat().st_mode & 0o777 == 0o600
    for text in ("", "not valid nan", "bad X"):
        source.write_text(text)
        with pytest.raises(ValueError):
            settings.import_dict(source)
    source.write_text("铭言 ming'yan -2\n")
    with patch.object(ime, "convert", side_effect=lambda *args: args[-1].write_bytes(b"")):
        with pytest.raises(ValueError):
            settings.import_dict(source)


def test_follow_ming_appearance_without_changing_pinned_or_third_party_themes(settings):
    settings.migrate()
    config = settings.config.parent / "ming/settings.json"
    path = settings.path(ime.UI)
    for data, light, dark in (
        ({"appearance": {"theme": "dark"}}, ime.DARK, ime.DARK),
        ({"appearance.theme": "light"}, ime.LIGHT, ime.LIGHT),
        ({"appearance.theme": "auto"}, ime.LIGHT, ime.DARK),
    ):
        ime.atomic(config, json.dumps(data))
        assert settings.sync_theme() == [ime.UI]
        assert settings.sync_theme() == []
        assert settings.options()["theme"] == "system"
        ui = ime.values(ime.read(path))
        assert ui["", "Theme"] == light
        assert ui["", "DarkTheme"] == dark
    settings.apply({"theme": ime.LIGHT})
    ime.atomic(config, json.dumps({"appearance.theme": "dark"}))
    assert settings.sync_theme() == []
    assert settings.options()["theme"] == ime.LIGHT
    custom = "Theme=UserTheme\nDarkTheme=UserDark\nUseDarkTheme=True\n"
    ime.atomic(path, custom)
    assert settings.migrate() == []
    assert settings.sync_theme() == []
    assert ime.read(path) == custom


def test_rime_upgrade_does_not_add_patches_to_existing_user_data(settings):
    ime.atomic(settings.data / "rime/user.yaml", "var: {}\n")
    settings.migrate()
    assert not settings.path(ime.RIME).exists()
    settings.apply({"count": 7})
    assert not settings.path(ime.RIME).exists()


def test_personal_themes_are_local_validated_and_reversible(settings):
    settings.migrate()
    folder = settings.data / "themes"
    conf = ("[Metadata]\nName=Ink\nName[zh_CN]=墨蓝\n"
            "[InputPanel]\nNormalColor=#231456\nHighlightCandidateColor=not-a-color\n"
            "[InputPanel/Background]\nColor=#e7e9ec\n"
            "[InputPanel/Highlight]\nColor=#5745d4ff\n")
    ime.atomic(folder / "Ink/theme.conf", conf)
    ime.atomic(folder / "bad\nName/theme.conf", conf)
    ime.atomic(folder / "empty/theme.conf", "# incomplete")
    (folder / "link").symlink_to(folder / "Ink", target_is_directory=True)
    assert settings.personal_themes() == {"Ink": ("墨蓝", ("#e7e9ec", "#231456", "#5745d4ff", "#ffffff"))}
    before = settings.path(ime.UI).read_bytes()
    journal = {}
    settings.apply({"theme": "Ink", "paired": True}, journal)
    assert settings.options()["theme"] == "Ink"
    assert settings.sync_theme() == []
    assert settings.options()["paired"]
    assert set(settings.undo(journal)) == {ime.UI, ime.PUNCT}
    assert settings.path(ime.UI).read_bytes() == before
    assert not settings.path(ime.PUNCT).exists()
    assert (folder / "Ink/theme.conf").read_text() == conf
    with pytest.raises(ValueError):
        settings.apply({"theme": "../../Ink"})


def test_undo_refuses_to_erase_intervening_changes(settings):
    settings.migrate()
    journal = {}
    settings.apply({"theme": ime.DARK, "count": 7}, journal)
    path = settings.path(ime.UI)
    ime.atomic(path, "# user comment\n" + ime.read(path))
    with pytest.raises(ValueError):
        settings.undo(journal)
    assert ime.read(path).startswith("# user comment")
    assert settings.options()["count"] == "7"


def test_file_write_failure_rolls_back_partial_settings(settings):
    settings.migrate()
    original = settings.options()
    write = ime.atomic

    def fail_second(path, *args, **kwargs):
        if path == settings.path(ime.PINYIN):
            raise PermissionError()
        return write(path, *args, **kwargs)

    with patch.object(ime, "atomic", side_effect=fail_second):
        with pytest.raises(PermissionError):
            settings.apply({"theme": ime.DARK, "count": 9})
    assert settings.options() == original
    assert "DefaultPageSize=5" in ime.read(settings.path("config"))


def test_pinyin_preedit_uses_first_candidate_and_preserves_an_edited_profile(settings):
    settings.migrate()
    assert settings.options()["preedit"] == "Commit preview"
    assert ime.read(settings.path(ime.PUNCT)) == ""
    for option in ("Do not show", "Composing pinyin", "Commit preview"):
        settings.apply({"preedit": option})
        assert settings.options()["preedit"] == option
        path = settings.path(ime.PINYIN)
        ime.atomic(path, ime.read(path).replace("PreeditMode="+option, 'PreeditMode="'+option+'"'))
        assert settings.options()["preedit"] == option
    with pytest.raises(ValueError):
        settings.apply({"preedit": "CommitPreview"})
    prior = ime.DEFAULTS[ime.PINYIN].replace("PreeditMode=Commit preview\n", "")
    ime.atomic(settings.path(ime.PINYIN), prior + "# Personal\n")
    assert ime.PINYIN not in settings.migrate()
    assert settings.options()["preedit"] == "Composing pinyin"
    ime.atomic(settings.path(ime.PINYIN), prior)
    assert settings.migrate() == [ime.PINYIN]
    assert settings.options()["preedit"] == "Commit preview"
    assert settings.path(ime.PINYIN).with_name("pinyin.conf.ming27.bak").read_text() == prior
    assert not settings.migrate()

#!/usr/bin/env python3
"""Opt-in stdout/JSON backend for per-user Flathub; never uses APT or polkit."""
import argparse
import configparser
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

FLATPAK = "/usr/bin/flatpak"
REMOTE = "ming-flathub"
URL = "https://dl.flathub.org/repo/"
KEY_HASH = "8bdc20abc4e19c0796460beb5bfe0e7aa4138716999e19c6f2dbdd78cc41aeaa"
# Debian 13 libostree/GPGME re-exports the bundled key in canonical form.
# Keep both known encodings; a changed or enlarged keyring must fail closed.
REMOTE_KEY_HASHES = frozenset({KEY_HASH, "c504fa5dc891df6cfcc10021dd9addf08459007f1787f40b9c6fd3c7e58416ea"})
KEY = Path("/usr/share/ming-os/store/catalog/flathub.gpg")
ARCHES = {"x86_64", "aarch64"}
CATALOG = {
    "flatseal": ("com.github.tchx84.Flatseal", "Flatseal", "系统工具"),
    "gimp": ("org.gimp.GIMP", "GIMP", "图像设计"),
    "vlc": ("org.videolan.VLC", "VLC", "影音播放"),
}


class SourceError(Exception):
    pass


class Flathub:
    def __init__(self, key=KEY, binary=FLATPAK, config=None, runner=subprocess.run, uid=None, arch=None):
        self.key = Path(key)
        self.binary = Path(binary)
        self.arch = arch or platform.machine()
        self.uid = os.geteuid() if uid is None else uid
        self.runner = runner
        self.config = config or (
            Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
            / "flatpak/repo/config"
        )

    def catalog(self):
        return [
            {"app_id": item, "flatpak_id": ref, "name": title, "category": category,
             "source_id": "flathub", "branch": "stable", "source_scope": "user",
             "homepage": "https://flathub.org/apps/" + ref}
            for item, (ref, title, category) in CATALOG.items()
        ]

    def ready(self):
        if self.uid == 0:
            raise SourceError("仅可在普通桌面账户下操作 Flathub。")
        if self.arch not in ARCHES:
            raise SourceError("此架构未启用 Flathub。")
        if not self.binary.is_file():
            raise SourceError("尚未安装 Flatpak，请先从 Debian 安装 flatpak。")

    def enabled(self):
        repo = configparser.ConfigParser(interpolation=None, strict=True)
        try:
            with self.config.open(encoding="utf-8") as stream:
                repo.read_file(stream)
        except FileNotFoundError:
            return False
        except (OSError, configparser.Error, UnicodeError) as error:
            raise SourceError("无法读取用户 Flatpak 仓库配置。") from error
        section = 'remote "' + REMOTE + '"'
        if not repo.has_section(section):
            return False
        values = repo[section]
        if (values.get("url") != URL
                or values.get("gpg-verify") != "true"
                or values.get("gpg-verify-summary") != "true"
                or values.get("collection-id") or values.get("contenturl")
                or values.get("xa.oci") == "true" or values.get("xa.disable") == "true"):
            raise SourceError("同名来源的地址或签名策略不符，未更改现有来源。")
        keyring = self.config.with_name(REMOTE + ".trustedkeys.gpg")
        try:
            digest = hashlib.sha256(keyring.read_bytes()).hexdigest()
        except OSError as error:
            raise SourceError("无法读取已启用来源的 Flathub 公钥。") from error
        if digest not in REMOTE_KEY_HASHES:
            raise SourceError("Flathub 公钥已变更，未继续操作。")
        return True

    def call(self, args, timeout=60):
        self.ready()
        env = dict(os.environ)
        env["LC_ALL"] = "C.UTF-8"
        for key in ("FLATPAK_USER_DIR", "FLATPAK_SYSTEM_DIR", "FLATPAK_CONFIG_DIR",
                    "OSTREE_REPO", "GIO_USE_VFS"):
            env.pop(key, None)
        try:
            out = self.runner([str(self.binary), args[0], "--user", *args[1:]],
                              timeout=timeout, capture_output=True, text=True, env=env)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SourceError("Flatpak 操作未完成，请检查网络后重试。") from error
        if out.returncode:
            raise SourceError("Flatpak 操作失败：" + out.stderr.strip()[-1200:])
        return out

    def ref(self, app):
        try:
            ref = CATALOG[app][0]
        except KeyError as error:
            raise SourceError("该应用未列入 Flathub 精选目录。") from error
        return "app/%s/%s/stable" % (ref, self.arch)

    def enable(self, confirmed=False):
        self.ready()
        if not confirmed:
            raise SourceError("启用来源需要明确同意。")
        if self.enabled():
            return {"enabled": True, "changed": False}
        try:
            digest = hashlib.sha256(self.key.read_bytes()).hexdigest()
        except OSError as error:
            raise SourceError("找不到系统内置的 Flathub 公钥。") from error
        if digest != KEY_HASH:
            raise SourceError("系统内置的 Flathub 公钥校验不通过。")
        self.call(["remote-add", "--gpg-import=" + str(self.key), REMOTE, URL])
        if not self.enabled():
            raise SourceError("Flathub 来源尚未启用。")
        return {"enabled": True, "changed": True}

    def require_enabled(self):
        self.ready()
        if not self.enabled():
            raise SourceError("请先在当前账户下启用 Flathub。")

    def installed(self):
        self.require_enabled()
        out = self.call(["list", "--app", "--columns=application,arch,branch,origin,version"])
        reverse = {value[0]: item for item, value in CATALOG.items()}
        items = {}
        other = set()
        for line in out.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) not in (4, 5):
                continue
            ref, arch, branch, origin = fields[:4]
            version = fields[4] if len(fields) == 5 else ""
            if ref in reverse and arch == self.arch and branch == "stable":
                if origin == REMOTE:
                    items[reverse[ref]] = {"installed": True, "version": version}
                else:
                    other.add(reverse[ref])
        return items, other

    def details(self, app):
        ref = self.ref(app)
        self.require_enabled()
        out = self.call(["remote-info", REMOTE, ref])
        return {"app_id": app, "remote_info": out.stdout[-5000:]}

    def base_runtime(self, ref):
        runtime = self.call(["remote-info", "--show-runtime", REMOTE, ref]).stdout.strip()
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+/" + self.arch + r"/[a-zA-Z0-9_.-]+", runtime):
            raise SourceError("无法核实应用运行时。")
        result = self.call(["list", "--runtime", "--columns=ref,origin"])
        installed = False
        for entry in result.stdout.splitlines():
            candidate, _, origin = entry.partition("\t")
            if candidate in (runtime, "runtime/" + runtime):
                if origin != REMOTE:
                    raise SourceError("当前账户的基础运行时来自其他仓库，未混用来源。")
                installed = True
        return runtime, installed

    def transaction(self, action, app, confirmed=False):
        ref = self.ref(app)
        if action not in ("plan", "install", "update", "remove"):
            raise SourceError("不支持该操作。")
        if action != "plan" and not confirmed:
            raise SourceError("更改软件需要明确同意。")
        current, other = self.installed()
        if app in other:
            raise SourceError("当前账户的该应用来自其他仓库，未替换。")
        if action in ("update", "remove") and app not in current:
            raise SourceError("当前账户未通过此来源安装该应用。")
        if action == "plan":
            if app in current:
                raise SourceError("应用已安装；可在软件管理中查看。")
            details = self.details(app)
            runtime, runtime_installed = self.base_runtime(ref)
            if not runtime_installed:
                info = self.call(["remote-info", REMOTE, "runtime/" + runtime]).stdout[-5000:]
            else:
                info = ""
            return dict(details, planned=True, runtime=runtime, runtime_installed=runtime_installed,
                        runtime_info=info, sizes_are_estimates=True)
        if action == "install" and app in current:
            return current[app]
        args = {"install": ["install", "-y", "--noninteractive", REMOTE, ref],
                "update": ["update", "-y", "--noninteractive", ref],
                "remove": ["uninstall", "-y", "--noninteractive", ref]}
        if action in ("install", "update"):
            runtime, runtime_installed = self.base_runtime(ref)
            if not runtime_installed:
                # Reject missing index entries before letting Flatpak resolve dependencies.
                self.call(["remote-info", REMOTE, "runtime/" + runtime])
        self.call(args[action], timeout=900)
        after, _ = self.installed()
        if (app in after) != (action != "remove"):
            raise SourceError("无法核实软件安装状态。")
        return after.get(app, {"installed": False, "version": None})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("catalog", "status", "enable", "list", "details",
                                           "plan", "install", "update", "remove"))
    parser.add_argument("app", nargs="?", choices=sorted(CATALOG))
    parser.add_argument("--confirm", action="store_true")
    args = parser.parse_args(argv)
    needs_app = args.action in ("details", "plan", "install", "update", "remove")
    if needs_app != bool(args.app):
        parser.error("所选操作与应用参数不匹配。")
    provider = Flathub()
    try:
        if args.action == "catalog":
            result = {"applications": provider.catalog()}
        elif args.action == "status":
            result = {"available": provider.binary.is_file() and provider.arch in ARCHES
                      and provider.uid != 0, "enabled": provider.enabled()}
        elif args.action == "enable":
            result = provider.enable(args.confirm)
        elif args.action == "list":
            managed, other = provider.installed()
            result = {"managed": managed, "other_origins": sorted(other)}
        elif args.action == "details":
            result = provider.details(args.app)
        else:
            result = provider.transaction(args.action, args.app, args.confirm)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except SourceError as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())

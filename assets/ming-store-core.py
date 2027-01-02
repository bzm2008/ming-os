#!/usr/bin/env python3
"""Trusted catalog, provider, transaction and download logic for Ming Store."""


import base64
import copy
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
import datetime
import email.utils
import gzip
import importlib.util
import hashlib
import json
import lzma
import os
import pathlib
import re
import stat
import subprocess
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

def install_review():
    # Always use a sibling of the trusted module, never an entry on PYTHONPATH.
    path = pathlib.Path(__file__).resolve().with_name("ming_install_review.py")
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("依赖检查组件不可用，请检查系统更新。")
    spec = importlib.util.spec_from_file_location("ming_install_review", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _unlink_if_exists(path):
    """Python 3.6 compatible _unlink_if_exists(Path).

    Removes file at path; silently ignores FileNotFoundError.
    Other OSError exceptions (permissions, I/O errors) are propagated.
    """
    try:
        path.unlink()
    except FileNotFoundError:
        pass

try:
    import yaml
except ImportError:  # AppStream YAML is optional on minimal installed systems.
    yaml = None


CATALOG_SCHEMA = "ming.store.catalog.v1"
TRANSACTION_SCHEMA = "ming.store.transaction.v1"
ALLOWED_PROVIDERS = (
    "ming-official", "debian-apt", "vendor-official", "wine-official", "spark-public",
)
ALLOWED_ACTIONS = ("install", "update", "remove", "refresh")
SAFE_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
REQUEST_ID = re.compile(r"[a-f0-9]{32}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
# Both exact archives were located in the authenticated trixie contrib
# Packages index. New archive versions/bytes require review of the installer.
B43_INSTALLER_VERSION = "1:019-14"
B43_FIRMWARE_PACKAGES = (
    ("firmware-b43-installer", "all", "4f1c3ff18d09382f6e1c36c5fc9f498f9ac5b111ce8af7616b792f722c729bd8"),
    ("b43-fwcutter", "amd64", "0a0b3667a6de85a850ba1a0778aec334e0970dcaab2a03b31d0630f1978933c7"),
)
SAFE_PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]{0,127}\Z")
# Catalog metadata is installed separately from the Python runtime in release
# images.  Keep the path explicit so a deployed store never silently falls
# back to the source tree (which is absent on an installed system).
SYSTEM_CATALOG_ROOT = pathlib.Path("/usr/share/ming-os/store/catalog")
SAFE_WINE_APP = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
SAFE_WINE_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,127}\Z")
SAFE_WINE_EXECUTABLE = re.compile(r"(?:[A-Za-z0-9._ +()-]+/)*[A-Za-z0-9._ +()-]+\.exe\Z", re.IGNORECASE)
DEFAULT_APPSTREAM_PATHS = (
    "/var/cache/app-info/xmls/*.xml",
    "/var/cache/app-info/xmls/*.xml.gz",
    "/var/cache/swcatalog/xml/*.xml",
    "/var/cache/swcatalog/xml/*.xml.gz",
    "/var/lib/app-info/xmls/*.xml",
    "/var/lib/app-info/xmls/*.xml.gz",
    "/var/cache/swcatalog/yaml/*.yml",
    "/var/cache/swcatalog/yaml/*.yaml",
    "/var/cache/swcatalog/yaml/*.yml.gz",
    "/var/cache/swcatalog/yaml/*.yaml.gz",
    "/var/lib/swcatalog/yaml/*.yml",
    "/var/lib/swcatalog/yaml/*.yaml",
    "/var/lib/swcatalog/yaml/*.yml.gz",
    "/usr/share/ming-os/appstream/*.yml",
    "/usr/share/ming-os/appstream/*.yaml",
    "/usr/share/ming-os/appstream/*.yml.gz",
    "/usr/share/ming-os/appstream/*.yaml.gz",
    "/var/lib/swcatalog/yaml/*.yaml.gz",
)
# These paths are relative to a target rootfs.  Keep the source metadata
# separate from Ming's JSON catalog: the release gate must count applications
# that are actually shipped in the image, not synthetic catalog entries.
ROOTFS_APPSTREAM_PATTERNS = (
    "usr/share/metainfo/*.xml",
    "usr/share/metainfo/*.xml.gz",
    "usr/share/app-info/xmls/*.xml",
    "usr/share/app-info/xmls/*.xml.gz",
    "usr/share/swcatalog/xml/*.xml",
    "usr/share/swcatalog/xml/*.xml.gz",
    "var/cache/app-info/xmls/*.xml",
    "var/cache/app-info/xmls/*.xml.gz",
    "var/cache/swcatalog/xml/*.xml",
    "var/cache/swcatalog/xml/*.xml.gz",
    "var/lib/app-info/xmls/*.xml",
    "var/lib/app-info/xmls/*.xml.gz",
    "var/lib/swcatalog/xml/*.xml",
    "var/lib/swcatalog/xml/*.xml.gz",
    "var/cache/swcatalog/yaml/*.yml",
    "var/cache/swcatalog/yaml/*.yaml",
    "var/cache/swcatalog/yaml/*.yml.gz",
    "var/cache/swcatalog/yaml/*.yaml.gz",
    "var/lib/swcatalog/yaml/*.yml",
    "var/lib/swcatalog/yaml/*.yaml",
    "var/lib/swcatalog/yaml/*.yml.gz",
    "var/lib/swcatalog/yaml/*.yaml.gz",
    "usr/share/ming-os/appstream/*.yml",
    "usr/share/ming-os/appstream/*.yaml",
    "usr/share/ming-os/appstream/*.yml.gz",
    "usr/share/ming-os/appstream/*.yaml.gz",
)
# Release validation deliberately reads only the DEP-11 copies produced by the
# build.  Human-authored metainfo XML remains useful to the local/UI parser but
# is not evidence that a package came from the signed Debian archive.
ROOTFS_TRUSTED_APPSTREAM_PATTERNS = (
    "var/cache/swcatalog/yaml/*.yml",
    "var/cache/swcatalog/yaml/*.yaml",
    "var/cache/swcatalog/yaml/*.yml.gz",
    "var/cache/swcatalog/yaml/*.yaml.gz",
)
ROOTFS_APPSTREAM_PACKAGE_INDEX = "var/lib/ming-os/appstream-apt-packages.txt"
MIN_ROOTFS_APPSTREAM_APPS = 1000
SPARK_SOURCE_ID = "spark-public"
SPARK_BASE_URL = "https://cdn.d.store.deepinos.org.cn"
SPARK_MIRROR_URL = "https://mirrors.sdu.edu.cn/spark-store"


def legacy_runtime_package(package):
    value = str(package or "").strip().casefold()
    bases = (
        "spark-store", "ssinstall", "aptss", "apm", "amber-ce",
        "bookworm-run", "trixie-run", "cn.flamescion.bookworm-compatibility-mode",
    )
    return any(value == base or value.startswith(base + "-") for base in bases)


def spark_artifact_urls(url):
    """Only change the repository prefix. The signed path and digest stay fixed."""
    for origin, alternate in ((SPARK_BASE_URL, SPARK_MIRROR_URL),
                              (SPARK_MIRROR_URL, SPARK_BASE_URL)):
        prefix = origin + "/store/"
        if url.startswith(prefix):
            path = url[len(prefix):]
            if (SparkPublicProvider._safe_index_filename(path) == path
                    and re.fullmatch(r"[A-Za-z0-9._+~ /-]+", path)):
                return (url, alternate + "/store/" + path)
    raise DownloadRejected("星火下载路径不属于受信仓库。")


SPARK_CATEGORIES = (
    "network", "chat", "music", "video", "image_graphics", "games",
    "office", "reading", "development", "tools", "themes", "others",
)
SPARK_KEY_FINGERPRINT = "9D9AA859F75024B1A1ECE16E0E41D354A29A440C"
SPARK_ALLOWED_HOSTS = frozenset({
    "cdn.d.store.deepinos.org.cn",
    "mirrors.sdu.edu.cn",
})
SPARK_DEFAULT_CACHE_TTL = 30 * 24 * 60 * 60
SPARK_CATEGORY_WORKERS = 4
# Explicit source checks have a separate budget from the offline first paint.
# Allow two independent signed-index attempts even on a slow connection.
SPARK_FETCH_TIMEOUT = 18.0
SPARK_REFRESH_TIMEOUT = 100.0
MING_OFFICIAL_RELEASE_HOST = "github.com"
MING_OFFICIAL_REPOSITORY = "bzm2008/ming-os"
MING_OFFICIAL_RELEASE_PATH = re.compile(
    r"^/bzm2008/ming-os/releases/download/([^/]+)/([^/]+\.deb)$"
)


class StoreError(RuntimeError):
    pass


class InvalidCatalog(StoreError):
    pass


class ProviderUnavailable(StoreError):
    pass


class InvalidTransaction(StoreError):
    pass


class InvalidTransition(StoreError):
    pass


class DownloadRejected(StoreError):
    pass


class InsufficientSpace(StoreError):
    pass


class DownloadFailed(StoreError):
    pass


class IntegrityError(StoreError):
    pass


def _default_runner(command, timeout=15):
    try:
        completed = subprocess.run(
            list(command), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout,
            check=False, shell=False, env=dict(os.environ, LC_ALL="C.UTF-8"),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        # A minimal Live/development environment may not ship dpkg, apt or
        # PackageKit. Missing optional system tools are a readable status,
        # not an exception that tears down the whole store page.
        return 127, "", str(exc)
    return completed.returncode, completed.stdout, completed.stderr


def _catalog_root(catalog_root=None):
    if catalog_root is not None:
        return pathlib.Path(catalog_root)
    if SYSTEM_CATALOG_ROOT.is_dir():
        return SYSTEM_CATALOG_ROOT
    # Source checkouts keep the catalog beside the core module for local tests
    # and development previews.
    return pathlib.Path(__file__).with_name("ming-store-catalog")


def load_featured_catalog(catalog_root=None):
    path = _catalog_root(catalog_root) / "featured.json"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if document.get("schema") != "ming.store.featured.v1":
            raise ValueError("精选目录 schema 不受支持。")
        entries = [
            {"name": entry["name"], "category": category,
             "aliases": entry.get("aliases", []), "sources": entry.get("sources", [])}
            for category, entries in document["categories"].items() for entry in entries
        ]
        names = set()
        for entry in entries:
            name = entry["name"]
            aliases = entry["aliases"]
            sources = entry["sources"]
            if (not isinstance(name, str) or not name.strip() or name.casefold() in names
                    or not isinstance(aliases, list) or not all(isinstance(alias, str) for alias in aliases)
                    or not isinstance(sources, list)):
                raise ValueError("精选软件条目无效或重复。")
            for source in sources:
                if (not isinstance(source, list) or len(source) != 2
                        or source[0] not in ("debian-apt", "vendor-official", "wine-official")
                        or not isinstance(source[1], str) or not SAFE_ID.fullmatch(source[1])):
                    raise ValueError("精选软件来源引用无效。")
            names.add(name.casefold())
        return entries
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        raise InvalidCatalog("精选目录无法读取：%s" % exc) from exc


def _local_name(tag):
    return str(tag).rsplit("}", 1)[-1]


def _xml_child(element, name):
    for child in list(element):
        if _local_name(child.tag) == name:
            return child
    return None


def _xml_children(element, name):
    return [child for child in list(element) if _local_name(child.tag) == name]


def _xml_descendants(element, name):
    return [child for child in element.iter() if _local_name(child.tag) == name]


def _xml_text(element, path, default=""):
    current = element
    for part in path.split("/"):
        current = _xml_child(current, part)
        if current is None:
            return default
    return str(current.text or "").strip() or default


def parse_appstream_xml(document):
    """Convert trusted local AppStream metadata into Ming Store APT items."""
    try:
        root = ET.fromstring(document)
    except (ET.ParseError, TypeError, ValueError):
        return []

    items = []
    seen_packages = set()
    for component in _xml_descendants(root, "component"):
        if component.get("type") != "desktop-application":
            continue
        package = _xml_text(component, "pkgname").lower()
        if not SAFE_PACKAGE.fullmatch(package) or package in seen_packages:
            continue

        architectures = set()
        for node in _xml_descendants(component, "architecture"):
            value = str(node.text or node.get("arch") or "").strip().lower()
            if value:
                architectures.add(value)
        compatible = {"amd64", "x86_64", "all", "any", "noarch", "universal"}
        if architectures and architectures.isdisjoint(compatible):
            continue

        name = _xml_text(component, "name") or package
        component_id = _xml_text(component, "id")
        desktop_ids = []
        for launchable in _xml_children(component, "launchable"):
            desktop_id = str(launchable.text or "").strip()
            if launchable.get("type") == "desktop-id" and desktop_id.endswith(".desktop"):
                desktop_ids.append(desktop_id)
        if not desktop_ids and component_id.endswith(".desktop"):
            desktop_ids.append(component_id)

        categories_node = _xml_child(component, "categories")
        categories = [
            str(node.text or "").strip()
            for node in _xml_children(
                categories_node if categories_node is not None else component, "category")
            if str(node.text or "").strip()
        ]
        license_name = (
            _xml_text(component, "project_license")
            or _xml_text(component, "metadata_license")
            or "软件包元数据未声明许可证"
        )
        app_id = re.sub(r"[^a-z0-9._-]", "-", package)
        items.append({
            "app_id": app_id,
            "name": name,
            "summary": _xml_text(component, "summary"),
            "package_name": package,
            "version": "candidate",
            "architectures": ["amd64"],
            "install_method": "apt",
            "dependencies": [],
            "license": license_name,
            "categories": categories or ["其他"],
            "desktop_ids": list(dict.fromkeys(desktop_ids)),
            "identity": {"type": "apt-repository-signature", "required": True},
            "enabled": True,
            "protected": False,
        })
        seen_packages.add(package)
    return items


def _dep11_localized(value, default=""):
    if isinstance(value, str):
        return value.strip() or default
    if isinstance(value, dict):
        for key in ("zh-Hans-CN", "zh_CN", "C", "en"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        for candidate in value.values():
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
    return default


def _dep11_list(value):
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def parse_dep11_yaml(document):
    """Convert signed Debian DEP-11 YAML components into store items."""
    if yaml is None:
        return []
    try:
        # The signed Debian index contains thousands of documents. Keep
        # safe constructors on both paths. Never retry invalid input with a
        # more permissive loader. CI 52663319157 compares all row digests.
        if getattr(yaml, "CSafeLoader", None) is not None:
            documents = yaml.load_all(document, Loader=yaml.CSafeLoader)
        else:
            documents = yaml.safe_load_all(document)
    except (TypeError, ValueError, yaml.YAMLError):
        return []
    items = []
    seen_packages = set()
    try:
        for component in documents:
            if not isinstance(component, dict) or component.get("Type") != "desktop-application":
                continue
            package = str(component.get("Package") or component.get("PkgName") or "").strip().lower()
            if not SAFE_PACKAGE.fullmatch(package) or package in seen_packages:
                continue
            architectures = set(item.lower() for item in _dep11_list(
                component.get("Architectures") or component.get("Architecture")))
            compatible = {"amd64", "x86_64", "all", "any", "noarch", "universal"}
            if architectures and architectures.isdisjoint(compatible):
                continue
            component_id = str(component.get("ID") or "").strip()
            launchables = component.get("Launchable") or component.get("Launchables")
            if isinstance(launchables, dict):
                launchables = [launchables]
            desktop_ids = []
            for launchable in launchables if isinstance(launchables, list) else []:
                if isinstance(launchable, dict):
                    value = launchable.get("value") or launchable.get("ID") or launchable.get("id")
                    kind = launchable.get("type") or launchable.get("Type")
                    if kind and str(kind).lower() not in ("desktop-id", "desktop_id"):
                        continue
                else:
                    value = launchable
                value = str(value or "").strip()
                if value.endswith(".desktop"):
                    desktop_ids.append(value)
            if not desktop_ids and component_id.endswith(".desktop"):
                desktop_ids.append(component_id)
            categories = _dep11_list(component.get("Categories") or component.get("Category"))
            item = {
                "app_id": re.sub(r"[^a-z0-9._-]", "-", package),
                "name": _dep11_localized(component.get("Name"), package),
                "summary": _dep11_localized(component.get("Summary"), ""),
                "package_name": package,
                "version": "candidate",
                "architectures": ["amd64"],
                "install_method": "apt",
                "dependencies": [],
                "license": str(component.get("ProjectLicense") or component.get("MetadataLicense") or "软件包元数据未声明许可证"),
                "categories": categories or ["其他"],
                "desktop_ids": list(dict.fromkeys(desktop_ids)),
                "identity": {"type": "apt-repository-signature", "required": True},
                "enabled": True,
                "protected": False,
            }
            items.append(item)
            seen_packages.add(package)
    except (yaml.YAMLError, UnicodeError, RecursionError, TypeError, AttributeError, ValueError):
        # load_all is lazy. Do not expose a trusted-looking prefix of a
        # broken index or let one optional source hide the vendor catalog.
        return []
    return items


def _rootfs_appstream_paths(root, paths=None):
    """Return regular AppStream metadata files contained by *root*.

    The image may expose the same metadata through more than one glob.  A
    physical-file key keeps the inventory deterministic and avoids counting a
    duplicate XML file twice.  Symlinks are intentionally ignored so a build
    cannot satisfy the release gate by pointing outside the rootfs.
    """
    root = pathlib.Path(root)
    candidates = []
    if paths is None:
        for pattern in ROOTFS_APPSTREAM_PATTERNS:
            candidates.extend(sorted(root.glob(pattern)))
    else:
        for raw_path in paths:
            path = pathlib.Path(raw_path)
            candidates.append(path if path.is_absolute() else root / path)

    result = []
    seen = set()
    for path in candidates:
        try:
            metadata = path.lstat()
        except OSError:
            continue
        if path.is_symlink() or not stat.S_ISREG(metadata.st_mode):
            continue
        try:
            relative = path.resolve(strict=False).relative_to(root.resolve(strict=False))
        except ValueError:
            # Explicit paths must not let callers escape the target rootfs.
            continue
        key = (metadata.st_dev, metadata.st_ino)
        if key in seen:
            continue
        seen.add(key)
        result.append(root / relative)
    return tuple(result)


def _read_appstream_document(path):
    path = pathlib.Path(path)
    try:
        if path.suffix.casefold() == ".gz":
            with gzip.open(path, "rt", encoding="utf-8") as stream:
                return stream.read()
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def scan_appstream_rootfs(root, paths=None):
    """Inventory valid desktop applications present in a built rootfs.

    Only AppStream XML metadata under the target rootfs is considered.  Ming
    catalog JSON files, arbitrary paths and symlinked metadata are excluded by
    construction.  Package names are the identity boundary because one
    package can be represented by several AppStream files.
    """
    metadata_paths = _rootfs_appstream_paths(root, paths=paths)
    items_by_package = {}
    metadata_bytes = 0
    for path in metadata_paths:
        try:
            metadata_bytes += path.stat().st_size
        except OSError:
            continue
        parser = parse_dep11_yaml if path.suffix.casefold() in {".yml", ".yaml"} or path.name.casefold().endswith((".yml.gz", ".yaml.gz")) else parse_appstream_xml
        for item in parser(_read_appstream_document(path)):
            items_by_package.setdefault(item["package_name"], item)
    return {
        "count": len(items_by_package),
        "items": list(items_by_package.values()),
        "paths": [str(path) for path in metadata_paths],
        "metadata_bytes": metadata_bytes,
    }


def _trusted_appstream_inventory(root):
    """Scan only build-copied, regular DEP-11 files under the target rootfs."""
    root = pathlib.Path(root)
    candidates = []
    for pattern in ROOTFS_TRUSTED_APPSTREAM_PATTERNS:
        candidates.extend(sorted(root.glob(pattern)))
    paths = _rootfs_appstream_paths(
        root,
        paths=candidates,
    )
    items_by_package = {}
    metadata_bytes = 0
    for path in paths:
        try:
            metadata_bytes += path.stat().st_size
        except OSError:
            continue
        for item in parse_dep11_yaml(_read_appstream_document(path)):
            items_by_package.setdefault(item["package_name"], item)
    return {
        "count": len(items_by_package),
        "items": list(items_by_package.values()),
        "paths": [str(path) for path in paths],
        "metadata_bytes": metadata_bytes,
    }


def _read_rootfs_package_index(root, relative_path=ROOTFS_APPSTREAM_PACKAGE_INDEX):
    """Read the build-generated package identity index without following links."""
    root = pathlib.Path(root)
    path = root / relative_path
    try:
        info = path.lstat()
    except OSError:
        return set()
    if path.is_symlink() or not stat.S_ISREG(info.st_mode):
        return set()
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(root.resolve(strict=True))
        payload = path.read_text(encoding="ascii")
    except (OSError, UnicodeError, ValueError):
        return set()

    packages = set()
    for line in payload.splitlines():
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        if value.lower().startswith("package:"):
            value = value.split(":", 1)[1].strip()
        value = value.strip().strip("\"'").lower()
        if SAFE_PACKAGE.fullmatch(value):
            packages.add(value)
    return packages


def validate_appstream_rootfs(
    root,
    minimum=MIN_ROOTFS_APPSTREAM_APPS,
    inventory=None,
    strict=False,
    require_package_index=True,
):
    """Enforce the AppStream inventory contract for a target rootfs.

    ``strict=True`` is the release path.  It ignores caller-supplied inventory
    data and intersects copied DEP-11 records with the build-generated APT
    package identity index, so arbitrary metainfo XML cannot inflate the count.
    The non-strict path retains the historical UI/local parsing behavior.
    """
    try:
        minimum = int(minimum)
    except (TypeError, ValueError) as error:
        raise InvalidCatalog("AppStream 最低应用数量无效。") from error
    if minimum < 1:
        raise InvalidCatalog("AppStream 最低应用数量必须为正数。")

    if strict:
        trusted_inventory = _trusted_appstream_inventory(root)
        package_index = _read_rootfs_package_index(root)
        if require_package_index and not package_index:
            raise InvalidCatalog(
                "构建 rootfs 缺少可信的 AppStream APT 包索引。"
            )
        if require_package_index:
            trusted_inventory["items"] = [
                item for item in trusted_inventory["items"]
                if item.get("package_name") in package_index
            ]
            trusted_inventory["count"] = len(trusted_inventory["items"])
        inventory = trusted_inventory
    else:
        inventory = inventory or scan_appstream_rootfs(root)

    paths = inventory.get("paths")
    count = inventory.get("count")
    if not paths:
        raise InvalidCatalog("构建 rootfs 中没有可读取的 AppStream 元数据。")
    if not isinstance(count, int) or count < minimum:
        raise InvalidCatalog(
            "构建 rootfs 的 AppStream 仅包含 %s 个有效桌面应用，至少需要 %d 个。"
            % (count if isinstance(count, int) else "未知", minimum)
        )
    return inventory


class Provider:
    """Stable source-adapter interface used by the UI and transaction service."""

    source_id = ""

    def refresh_catalog(self):
        raise NotImplementedError

    def search(self, query):
        raise NotImplementedError

    def get(self, app_id):
        raise NotImplementedError

    def resolve(self, app_id):
        raise NotImplementedError

    def installed_state(self, app_id):
        raise NotImplementedError


class CatalogProvider(Provider):
    def __init__(self, source_id, catalog_root=None):
        if source_id not in ALLOWED_PROVIDERS:
            raise ValueError("不受支持的软件来源。")
        self.source_id = source_id
        self.catalog_root = _catalog_root(catalog_root)
        self._items = []

    def _load(self):
        path = self.catalog_root / (self.source_id + ".json")
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise InvalidCatalog("软件目录无法读取：%s" % exc) from exc
        return self._load_document(document)

    def _load_document(self, document):
        if not isinstance(document, dict) or document.get("schema") != CATALOG_SCHEMA:
            raise InvalidCatalog("软件目录 schema 不受支持。")
        source = document.get("source")
        items = document.get("applications")
        if not isinstance(source, dict) or source.get("id") != self.source_id:
            raise InvalidCatalog("软件目录来源身份不匹配。")
        if not isinstance(items, list):
            raise InvalidCatalog("软件目录 applications 字段无效。")
        checked = []
        seen = set()
        for raw in items:
            item = self._validate_item(raw)
            if item["app_id"] in seen:
                raise InvalidCatalog("软件目录包含重复 app_id。")
            seen.add(item["app_id"])
            item["source_id"] = self.source_id
            checked.append(item)
        self._items = checked
        return copy.deepcopy(checked)

    def _validate_item(self, raw):
        if not isinstance(raw, dict):
            raise InvalidCatalog("软件条目必须是对象。")
        item = copy.deepcopy(raw)
        for field in (
                "app_id", "name", "package_name", "version", "architectures",
                "install_method", "dependencies", "license", "identity",
                "enabled", "protected"):
            if field not in item:
                raise InvalidCatalog("软件条目缺少字段：%s" % field)
        if not SAFE_ID.fullmatch(str(item["app_id"])):
            raise InvalidCatalog("软件 app_id 无效。")
        if not SAFE_PACKAGE.fullmatch(str(item["package_name"])):
            raise InvalidCatalog("软件包名无效。")
        if (not isinstance(item["architectures"], list)
                or not any(str(arch).casefold() in {"amd64", "universal"}
                           for arch in item["architectures"])):
            raise InvalidCatalog("软件架构不受支持。")
        if not isinstance(item["identity"], dict):
            raise InvalidCatalog("软件身份信息无效。")
        if not isinstance(item["dependencies"], list) or not all(
                SAFE_ID.fullmatch(str(dependency)) for dependency in item["dependencies"]):
            raise InvalidCatalog("软件依赖字段无效。")
        if not isinstance(item["license"], str) or not item["license"].strip():
            raise InvalidCatalog("软件许可证说明缺失。")
        if not isinstance(item["enabled"], bool) or not isinstance(item["protected"], bool):
            raise InvalidCatalog("软件启用或保护状态无效。")
        identity_type = str(item["identity"].get("type") or "")
        installation_mode = str(item.get("installation_mode") or "catalog")
        if installation_mode not in {"catalog", "user-provided"}:
            raise InvalidCatalog("软件安装方式不受支持。")
        item["installation_mode"] = installation_mode
        if item.get("launch_mode") is not None:
            mime_types = item.get("file_mime_types")
            desktop_ids = item.get("desktop_ids")
            if (self.source_id != "debian-apt" or item["launch_mode"] != "open-file"
                    or not isinstance(mime_types, list) or not mime_types
                    or not all(isinstance(mime, str) and re.fullmatch(r"[a-z0-9.+-]+/[a-z0-9.+-]+", mime)
                               for mime in mime_types)
                    or not isinstance(desktop_ids, list) or len(desktop_ids) != 1
                    or not re.fullmatch(r"[A-Za-z0-9_.+-]+\.desktop", str(desktop_ids[0]))):
                raise InvalidCatalog("文件打开入口缺少受支持的应用或文档类型。")
            patterns = item.get("file_patterns", [])
            if (not isinstance(patterns, list) or not all(isinstance(pattern, str)
                    and re.fullmatch(r"\*\.[A-Za-z0-9]+", pattern) for pattern in patterns)):
                raise InvalidCatalog("文件打开入口的扩展名无效。")
        if self.source_id == "debian-apt" and identity_type != "apt-repository-signature":
            raise InvalidCatalog("APT 软件必须使用仓库签名身份。")
        if self.source_id == "vendor-official" and identity_type != "sha256":
            raise InvalidCatalog("厂商软件必须使用固定 SHA256 身份。")
        return item

    def refresh_catalog(self):
        return self._load()

    def _ensure_loaded(self):
        if not self._items:
            self._load()

    def search(self, query, *, predicate=None):
        """Optionally narrow the validated local rows before copying results."""
        self._ensure_loaded()
        needle = str(query or "").casefold().strip()
        result = []
        for item in self._items:
            if predicate is not None and not predicate(item):
                continue
            if not needle:
                result.append(copy.deepcopy(item))
                continue
            haystack = " ".join((
                str(item.get("name", "")), str(item.get("app_id", "")),
                str(item.get("package_name", "")),
                " ".join(str(value) for value in item.get("categories", [])),
            )).casefold()
            if needle in haystack:
                result.append(copy.deepcopy(item))
        return result

    def get(self, app_id):
        self._ensure_loaded()
        for item in self._items:
            if item["app_id"] == app_id:
                return copy.deepcopy(item)
        raise KeyError(app_id)

    def resolve(self, app_id):
        item = self.get(app_id)
        if not item.get("enabled", False):
            raise ProviderUnavailable("软件来源尚未固定版本和校验信息。")
        return item

    def installed_state(self, app_id):
        self.get(app_id)
        return {"installed": False, "version": None, "architecture": None}


def _installed_deb_state(rc, output):
    """One package query may contain multiple architectures. A pending row wins."""
    result = {"installed": False, "version": None, "architecture": None}
    if rc:
        if rc != 1:
            result["state"] = "status_unavailable"
        return result
    active = []
    for line in (output or "").strip().splitlines():
        fields = line.split("\t")
        if len(fields) != 3:
            result["state"] = "status_unavailable"
            continue
        status = fields[0].strip()
        if re.fullmatch(r"[uihrp]([HUFtW]|[ncHUFtWi]R)", status):
            return dict(result, state="configuration_pending", pending_status=status)
        if status in ("ii", "hi"):
            active.append(fields)
    if len(active) > 1:
        result["state"] = "status_unavailable"
    if len(active) == 1 and "state" not in result:
        _, version, arch = active[0]
        result.update(installed=True, version=version.strip(), architecture=arch.strip())
    return result


class MingOfficialProvider(CatalogProvider):
    PUBLIC_KEY_PATH = pathlib.Path("/etc/ming-os/store/ming-official-catalog.minisign.pub")

    def __init__(self, catalog_root=None, public_key_path=None, verifier=None, runner=None,
                 public_key_sha256=None):
        super().__init__("ming-official", catalog_root=catalog_root)
        self.public_key_path = pathlib.Path(public_key_path or self.PUBLIC_KEY_PATH)
        self.verifier = verifier or self._verify_signature
        self.runner = runner or _default_runner
        if public_key_sha256 is None:
            sidecar = self.public_key_path.with_name(self.public_key_path.name + ".sha256")
            try:
                public_key_sha256 = sidecar.read_text(encoding="ascii").strip()
            except OSError:
                public_key_sha256 = ""
        self.public_key_sha256 = str(public_key_sha256 or "").casefold()

    @staticmethod
    def _canonical_manifest(document):
        unsigned = copy.deepcopy(document)
        source = dict(unsigned.get("source") or {})
        source.pop("signature", None)
        unsigned["source"] = source
        return json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def _verify_signature(payload, signature, public_key):
        if not public_key.is_file() or not signature:
            return False
        try:
            with tempfile.TemporaryDirectory(prefix="ming-official-signature-") as directory:
                root = pathlib.Path(directory)
                message = root / "catalog.json"
                detached = root / "catalog.minisig"
                message.write_text(payload, encoding="utf-8")
                detached.write_text(signature + "\n", encoding="utf-8")
                result = subprocess.run(
                    ["minisign", "-Vm", str(message), "-x", str(detached), "-p", str(public_key)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=15, check=False, shell=False,
                )
                return result.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    @staticmethod
    def _release_artifact(item):
        url = str(item.get("download_url") or "")
        parsed = urllib.parse.urlsplit(url)
        match = MING_OFFICIAL_RELEASE_PATH.fullmatch(parsed.path)
        release_tag = str(item.get("release_tag") or "")
        version = str(item.get("version") or "")
        package = str(item.get("package_name") or "")
        filename = match.group(2) if match else ""
        expected_filename = "%s_%s_amd64.deb" % (package, version)
        # GitHub normalizes '~' in uploaded asset names to '.'. Keep the
        # Debian version in metadata, but bind either exact spelling to it.
        allowed_filenames = {expected_filename, expected_filename.replace("~", ".")}
        if (
            parsed.scheme != "https" or parsed.hostname != MING_OFFICIAL_RELEASE_HOST
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or not match or match.group(1) != release_tag
            or not release_tag or not version or filename not in allowed_filenames
            or pathlib.PurePosixPath(filename).suffix != ".deb"
            or str(item.get("sha256") or "").lower() != str(item.get("identity", {}).get("sha256") or "").lower()
            or not SHA256.fullmatch(str(item.get("sha256") or "").lower())
        ):
            raise InvalidCatalog("Ming 官方软件必须使用固定 GitHub Release、版本和 SHA256。")
        return {
            "url": url,
            "sha256": str(item["sha256"]).lower(),
            "filename": filename,
            "version": version,
            "architecture": "amd64",
        }

    def _load(self):
        path = self.catalog_root / "ming-official.json"
        signature_path = self.catalog_root / "ming-official.json.minisig"
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise InvalidCatalog("Ming 官方签名目录无法读取：%s" % exc) from exc
        source = document.get("source") if isinstance(document, dict) else None
        applications = document.get("applications") if isinstance(document, dict) else None
        if isinstance(applications, list) and not applications:
            self._items = []
            return []
        try:
            signature = signature_path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise InvalidCatalog("Ming 官方签名目录签名文件无法读取：%s" % exc) from exc
        if not self.public_key_sha256:
            raise InvalidCatalog("Ming 官方目录缺少公钥 SHA256 信任锚。")
        if self.public_key_sha256:
            try:
                key_digest = hashlib.sha256(self.public_key_path.read_bytes()).hexdigest()
            except OSError as exc:
                raise InvalidCatalog("Ming 官方公钥无法读取：%s" % exc) from exc
            if key_digest != self.public_key_sha256:
                raise InvalidCatalog("Ming 官方公钥 SHA256 与受保护身份不匹配。")
        if (
            not isinstance(source, dict)
            or source.get("id") != self.source_id
            or source.get("trust") != "minisign-required"
            or source.get("repository") != MING_OFFICIAL_REPOSITORY
            or not re.fullmatch(r"[0-9A-Fa-f]{40}", str(source.get("public_key_fingerprint") or ""))
            or not self.verifier(self._canonical_manifest(document), signature, self.public_key_path)
        ):
            raise InvalidCatalog("Ming 官方签名目录未通过身份校验。")
        # Parse exactly the document we just authenticated.
        return self._load_document(document)

    def _validate_item(self, raw):
        item = super()._validate_item(raw)
        if str(item.get("install_method") or "") != "deb":
            raise InvalidCatalog("Ming 官方软件必须使用 DEB 安装方式。")
        if str(item.get("identity", {}).get("type") or "") != "minisign":
            raise InvalidCatalog("Ming 官方软件必须使用 Minisign 身份。")
        artifact = self._release_artifact(item)
        item["sha256"] = artifact["sha256"]
        item["release_tag"] = str(item["release_tag"])
        item["download_url"] = artifact["url"]
        item["artifact_filename"] = artifact["filename"]
        return item

    def resolve(self, app_id):
        item = self.get(app_id)
        if not item.get("enabled"):
            raise ProviderUnavailable("Ming 官方软件当前不可安装。")
        resolved = copy.deepcopy(item)
        resolved.update({
            "resolved_version": item["version"],
            "resolved_architecture": "amd64",
            "apt_target": "%s=%s" % (item["package_name"], item["version"]),
            "sha256": item["sha256"],
            "download_url": item["download_url"],
        })
        return resolved

    def installed_state(self, app_id):
        item = self.get(app_id)
        rc, output, _error = self.runner(
            ["dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Version}\t${Architecture}", item["package_name"]],
            timeout=15,
        )
        return _installed_deb_state(rc, output)


# Only these exact public pages can be opened from the relevant catalog row.
# An HTTPS publisher page is not an installer or evidence of compatibility.
VENDOR_REVIEWED_PAGES = {
    "esearch": "https://github.com/xushengfeng/eSearch/releases",
    "cherrystudio": "https://github.com/CherryHQ/cherry-studio/releases",
    "onlyoffice": "https://www.onlyoffice.com/download-desktop",
    "siyuan": "https://b3log.org/siyuan/download.html",
    "typora": "https://typora.io/",
    "vibe": "https://github.com/thewh1teagle/vibe/releases/tag/v3.4.0",
    "handy": "https://github.com/cjpais/Handy/releases/tag/v0.10.3",
    "noteboard": "https://github.com/CrazyFigure/NoteBoard/releases/tag/v0.9.19",
    "inknote": "https://github.com/likehao19/InkNote/releases/tag/v0.2.23",
    "note-gen": "https://github.com/codexu/note-gen/releases/tag/note-gen-v0.43.0",
    "115life": "https://115.com/115/T988755.html",
    "123-cloud": "https://yun.123pan.cn/",
    "360-secure-browser": "https://browser.360.cn/se/linux/",
    "alipan": "https://www.alipan.com/",
    "baidunetdisk": "https://pan.baidu.com/download",
    "bilibili": "https://www.bilibili.com/",
    "chaoxing": "https://www.chaoxing.com/",
    "china-mobile-cloud": "https://yun.139.com/w/",
    "cocomusic": "https://github.com/markcxx/CoCoMusic/releases/tag/v0.1.8",
    "codebuddy": "https://www.codebuddy.cn/docs/ide/release-notes/release-notes",
    "crossdesk": "https://www.crossdesk.cn/download/",
    "dbeaver": "https://dbeaver.io/download/",
    "deepseek": "https://chat.deepseek.com/",
    # Exact publisher pages only; no mutable package URL or trading handoff.
    "deepseek-harness": "https://www.deepseek.com/zh/download/",
    "kimi-code": "https://www.kimi.com/code/docs/kimi-code-desktop/getting-started.html",
    "eastmoney": "https://quote.eastmoney.com/center/",
    "tonghuashun": "https://download.10jqka.com.cn/ths/linux/",
    "tonghuashun-data": "https://data.10jqka.com.cn/",
    "dazhihui": "https://www.gw.com.cn/",
    "tongdaxin": "https://www.tdx.com.cn/",
    "dingtalk": "https://www.dingtalk.com/download",
    "dingtalk-docs": "https://docs.dingtalk.com/",
    "doubao": "https://www.doubao.com/",
    "drawio-desktop": "https://github.com/jgraph/drawio-desktop/releases/tag/v33.0.9",
    "feishu": "https://www.feishu.cn/download",
    "feishu-docs": "https://docs.feishu.cn/",
    "foxit": "https://www.foxitsoftware.cn/pdf-editor-linux",
    "google-chrome": "https://www.google.com/chrome/",
    "ima": "https://ima.qq.com/",
    "iqiyi": "https://www.iqiyi.com/",
    "douyin": "https://www.douyin.com/",
    "jianying": "https://www.capcut.cn/",
    "kimi": "https://www.kimi.com/",
    "kingsoft-docs": "https://www.kdocs.cn/welcome",
    "marktext": "https://github.com/marktext/marktext/releases/tag/v0.24.0",
    "meitu": "https://pc.meitu.com/",
    "pixso": "https://pixso.cn/",
    "lceda-pro": "https://prodocs.lceda.cn/cn/faq/client-version/",
    "zwcad": "https://www.zwsoft.cn/download",
    "microsoft-edge": "https://www.microsoft.com/edge/download",
    "motrix": "https://github.com/agalwood/Motrix/releases/tag/v2.7.2",
    "netease-cloud-music": "https://music.163.com/",
    "nutstore": "https://www.jianguoyun.com/s/downloads/linux",
    "obsidian": "https://obsidian.md/download",
    "openlist-desktop": "https://github.com/OpenListTeam/OpenList-Desktop/releases/tag/v0.9.1",
    "picgo": "https://github.com/Molunerfinn/PicGo/releases/tag/v3.1.0",
    "qianwen": "https://www.qianwen.com/",
    "qq": "https://im.qq.com/linuxqq/index.shtml",
    "qqmusic": "https://y.qq.com/download/index.html",
    "qq-browser": "https://browser.qq.com/",
    "quark": "https://pan.quark.cn/",
    "quark-browser": "https://www.quark.cn/",
    "qwenwork": "https://qwenwork.cn/download",
    "qwenwork-web": "https://qwenwork.cn/signin",
    "rubick": "https://github.com/rubickCenter/rubick/releases/tag/v4.3.8",
    "rustdesk": "https://rustdesk.com/zh-cn/",
    "seewo": "https://easinote.seewo.com/",
    "shimo-docs": "https://shimo.im/welcome",
    "shimo-office": "https://shimooffice.com/download/",
    "sogou-pinyin": "https://pinyin.sogou.com/linux/",
    "spark-store": "https://github.com/spark-store-project/spark-store/releases",
    "sunlogin": "https://sunlogin.oray.com/download/",
    "switchhosts": "https://github.com/oldj/SwitchHosts/releases/tag/v5.0.4",
    "tencent-docs": "https://docs.qq.com/",
    "tencent-meeting": "https://meeting.tencent.com/download/",
    "tencent-video": "https://v.qq.com/",
    "thunder": "https://www.xunlei.com/",
    "tianyi-cloud": "https://cloud.189.cn/web/static/download-client/index.html",
    "tiny-rdm": "https://github.com/tiny-craft/tiny-rdm/releases/tag/v1.2.7",
    "todesk": "https://www.todesk.com/linux.html?v=5",
    "trae": "https://www.trae.cn/ide/download",
    "uc-browser": "https://www.uc.cn/zh-cn/browser/pc.html",
    "uc-drive": "https://drive.uc.cn/",
    "utools": "https://www.u-tools.cn/download/",
    "uuyc": "https://uuyc.163.com/",
    "vscode": "https://code.visualstudio.com/Download",
    "wechat": "https://linux.weixin.qq.com/",
    "wecom": "https://work.weixin.qq.com/",
    "weiyun": "https://www.weiyun.com/",
    "workbuddy": "https://www.workbuddy.cn/",
    "wps": "https://linux.wps.cn/",
    "xmind": "https://xmind.com/download",
    "yank-note": "https://github.com/purocean/yn/releases/tag/v3.93.1",
    "youdao-dict": "https://fanyi.youdao.com/download-multi",
    "youdao-note": "https://note.youdao.com/web/",
    "youku": "https://www.youku.com/",
    "yuque": "https://www.yuque.com/",
    "zhihuishu": "https://www.zhihuishu.com/",
    "zoom": "https://zoom.us/download",
}
_VENDOR_PAGE_ROWS = frozenset({
    "esearch", "cherrystudio", "onlyoffice", "siyuan", "typora",
    "uuyc", "workbuddy", "todesk", "sunlogin", "wecom", "qqmusic",
    "netease-cloud-music", "tencent-docs", "quark", "alipan", "youdao-note", "tianyi-cloud",
    "quark-browser", "qq-browser", "360-secure-browser", "uc-browser", "uc-drive", "weiyun", "115life",
    "china-mobile-cloud", "123-cloud",
    "foxit", "sogou-pinyin", "thunder", "bilibili", "codebuddy", "trae",
    "qwenwork", "qwenwork-web", "rustdesk", "crossdesk", "kimi", "doubao", "deepseek",
    "qianwen", "ima", "youku", "iqiyi", "tencent-video", "seewo",
    "deepseek-harness", "kimi-code", "eastmoney", "tonghuashun", "tonghuashun-data", "dazhihui", "tongdaxin",
    "chaoxing", "zhihuishu", "meitu", "jianying", "douyin", "pixso", "zwcad", "lceda-pro",
    "dingtalk-docs", "feishu-docs", "kingsoft-docs", "shimo-docs", "shimo-office", "yuque",
})


# Exact Linux amd64 objects inspected in run 52536611558. No grant URLs,
# runtime config, first-use trust or automatic promotion when the publisher
# changes a file. WorkBuddy alone supplied an independent digest in metadata.
# An approval is specific to the reviewed DEB, never to a brand or hostname.
# Candidate intake only. The WorkBuddy Linux object matched Tencent's
# current manifest and publisher digest (52536611558) and reached a visible
# offline window on two boots (52541621237). This allows testing its Store
# transaction. It does not certify AI, sign-in, process exit or older PCs.
# Feishu Beta passed two offline launches in 52576181257. The observed
# build shipped no deployment plugin. The exact digest prevents substitution.
# DingTalk 52666596834 reached a sandbox opt-out at launch after installing
# a setuid helper. Keep its identity for diagnosis only, never automatic intake.
# The publisher's 2026-12-30 Linux selector also returned lf6 for
# the identical path and release. No wildcard or rewritten temporary URL.
FEISHU_HOSTS = frozenset(("lf26-ug-sign.feishucdn.com", "lf9-ug-sign.feishucdn.com",
                         "lf3-ug-sign.feishucdn.com", "lf6-ug-sign.feishucdn.com"))
APPROVED_BRAND_DEBS = frozenset({
    "916d1a8e08f33b0b6376d6fe99d30fe3e15ba680a03f7ebe50237ee8d7576a22",
    "5212a8706d24c34fdf472850295a8e0d5a2f6843b46274905fbd896474bcbd46",
})
BRAND_DEB_PINS = {
    "feishu": {
        "package": "bytedance-feishu-stable", "version": "8.4.23-0",
        "desktop": "bytedance-feishu.desktop",
        "desktop_sha256": "3709ceb0f70377791deba99c3279dcbde1282ab7f2c0f8567b9442578e8cd0da",
        "bytes": 434777920, "installed_size": 1810645 * 1024,
        "sha256": "5212a8706d24c34fdf472850295a8e0d5a2f6843b46274905fbd896474bcbd46",
        "url": "https://lf26-ug-sign.feishucdn.com/ee-appcenter/3f2411ec/Feishu-linux_x64-8.4.23.deb",
        "selector": "https://www.feishu.cn/api/package_info?platform=10",
        "note": "飞书 Linux 测试版，仅限 amd64。商店会核对官网发布信息和安装包 SHA256。请先保存工作、退出飞书。已登录账户和会议功能尚未验证。",
    },
    "workbuddy": {
        "package": "workbuddy", "version": "5.11.8",
        "desktop": "workbuddy.desktop",
        "desktop_sha256": "1a0fa377ae80c18f6c55419d5b5c0a0584cbaa4ab14545564e7f390ef8d35d0e",
        "bytes": 450449560, "installed_size": 1639384957,
        "sha256": "916d1a8e08f33b0b6376d6fe99d30fe3e15ba680a03f7ebe50237ee8d7576a22",
        "url": "https://download.codebuddy.cn/workbuddy/saas/linux-x64-deb/WorkBuddy-linux-x64-deb-5.11.8.45417984-2cb2a2cb.deb",
        "selector": "https://www.workbuddy.cn/v2/update?platform=workbuddy-linux-x64-deb",
        "product_version": "5.11.8.45417984",
        "note": "核对腾讯官网版本、SHA256 和商店记录。关闭窗口后仍在后台运行。要完全退出，请打开控制中心 → 后台应用 → WorkBuddy 的菜单 → 退出。登录、AI 和渲染隔离尚未验证。",
    },
    "dingtalk": {
        "package": "com.alibabainc.dingtalk", "version": "9.0.0.261201001",
        "desktop": "com.alibabainc.dingtalk.desktop",
        "desktop_sha256": "90b205e110b87ab2b9244812e4d708696bc5afa9bb525e9a7518c1a971ee0ada",
        "bytes": 395944872, "installed_size": 1065917440,
        "sha256": "b63b8b47d1336d83d30095e2ddd9fde5108bd9c603513a84745601ca832aaf9d",
        "url": "https://dtapp-pub.dingtalk.com/dingtalk-desktop/xc_dingtalk_update/linux_deb/Release/com.alibabainc.dingtalk_9.0.0.261201001_amd64.deb",
        "selector": "https://www.dingtalk.com/win/d/qd=linux_amd64",
        "note": "从钉钉官网下载固定版本，按商店记录校验 SHA256。安装、更新或卸载前请先退出钉钉。",
    },
    "uuyc": {
        "package": "uuyc", "version": "4.53.0.8311-1",
        "desktop": "uuyc.desktop",
        "desktop_sha256": "91f31dade291855ab24ffb5ad1a9f7538a071c7bc7d1531e2fae0e7023cb3533",
        "bytes": 54139980, "installed_size": 202071388,
        "sha256": "1a12441fc115fd023840990afc94afdc2feeb28a211a4f9d624685f4cb4b215c",
        "url": "https://a56.gdl.netease.com/nrd-uuyc_4.53.0.8311-1_amd64.deb",
        "selector": "https://api.nrd.nie.163.com/api/v1/release/dl/8?channel=gwqd",
        "note": "仅供实验室评估。厂商安装脚本限 Ubuntu，软件会启用远控后台服务和套接字。请单独确认远程访问风险。安装空间为估算。",
    },
    "codebuddy": {
        "package": "codebuddy-cn", "version": "5.1.0",
        "desktop": "buddycn.desktop",
        "desktop_sha256": "2a26a1ad9a925ae92533208251a4b49ef835d33360c16fd18fdfcd4510b0c499",
        "bytes": 253906952, "installed_size": 1039601664,
        "sha256": "3db9eff0ae2a4beef8575844072e428acba7fadcba6faf71111677b01afd7bfb",
        "url": "https://download.codebuddy.cn/aiide/linux-x64/WorkBuddyCode-linux-x64-5.1.0.46905490-03118aa3-cn.deb",
        "note": "原 CodeBuddy IDE 的新版本，沿用原应用身份。智能编程服务的登录和费用请查阅厂商说明。",
    },
    "qwenwork": {
        "package": "qwen-work-cn", "version": "2.9.0-26122501",
        "desktop": "qwen-work-cn.desktop",
        "desktop_sha256": "e5f36d5bbf1e0a2047cee42ae78a40189ab168c8e7cd8eb4068d58cd84e77b3d",
        "bytes": 373091976, "installed_size": 1436098325,
        "sha256": "e23750c4b55018d7693baf40f979cb58a7fc27817f25ca4aa8cb6cf3e9ea2226",
        "url": "https://assets.qwenwork.cn/release/latest/qwenworkcn-linux-amd64.deb",
        "note": "官网地址随版本更新。仅接收与商店记录完全一致的安装包，关窗后可能继续在后台运行。使用 AI 前请核对账号套餐与资料权限。",
    },
}


def _approved_brand(app_id):
    return app_id in BRAND_DEB_PINS and BRAND_DEB_PINS[app_id]["sha256"] in APPROVED_BRAND_DEBS


VENDOR_PAGE_IDS = frozenset(key for key in _VENDOR_PAGE_ROWS if not _approved_brand(key))


def _brand_fields(app_id):
    pin = BRAND_DEB_PINS[app_id]
    return dict(package_name=pin["package"], version=pin["version"], architectures=["amd64"],
                vendor_channel="official-deb", availability="direct", install_method="vendor-deb",
                installation_mode="catalog", enabled=True, protected=False, download_url=pin["url"],
                download_size=pin["bytes"], installed_size=pin["installed_size"],
                desktop_ids=[pin["desktop"]], desktop_sha256=pin["desktop_sha256"],
                identity={"type": "sha256", "sha256": pin["sha256"]},
                requires_remote_service_consent=(app_id == "uuyc"), installation_note=pin["note"])


def matches_brand_deb(app_id, item):
    if (not _approved_brand(app_id) or type(item) is not dict or item.get("app_id") != app_id
            or item.get("vendor_homepage") != VENDOR_REVIEWED_PAGES[app_id]):
        return False
    expected = _brand_fields(app_id)
    pin = BRAND_DEB_PINS[app_id]
    # A resolved item may also carry redundant readback fields.
    for key, val in (("resolved_architecture", "amd64"), ("resolved_version", pin["version"]),
                     ("sha256", pin["sha256"]), ("artifact_filename", pin["url"].rsplit("/", 1)[1])):
        if key in item:
            expected[key] = val
    return all(type(item.get(k)) is type(v) and item[k] == v for k, v in expected.items())


# Direct DEB sources that do not publish a signed APT index here. Bind the
# amd64 package, version and exact website release URL independently of the
# catalog. Each catalog SHA256 is a project pin, not a publisher signature.
# WeChat rotates the same URL. Never accept a new hash on first use.
VENDOR_AMD64_DEBS = {
    "qq": ("linuxqq", "3.2.36-55723",
           "https://qqdl.gtimg.cn/qqfile/QQNTV2/9.9.38/release/1f13231a/QQ_3.2.36_261216_amd64_01.deb"),
    "wechat": ("wechat", "4.1.13.29",
               "https://dldir1v6.qq.com/weixin/Universal/Linux/WeChatLinux_x86_64.deb"),
    "tencent-meeting": ("wemeet", "3.26.10.401",
                        "https://updatecdn.meeting.qq.com/cos/72e0e0023e1d1e6d4123fba28821aea1/"
                        "TencentMeeting_0300000000_3.26.10.401_x86_64_default.publish.officialwebsite.deb"),
    "xmind": ("xmind-vana", "27.2.4042-202612282018",
              "https://dl3.xmind.app/Xmind-for-Linux-amd64bit-27.02.04042-202612282018.deb"),
    "utools": ("utools", "8.1.1", "https://open.u-tools.cn/download/utools_8.1.1_amd64.deb"),
}
VENDOR_AMD64_DEBS.update({key: (pin["package"], pin["version"], pin["url"])
                          for key, pin in BRAND_DEB_PINS.items()})
VENDOR_EXACT_REDIRECTS = {
    "utools": "https://res.u-tools.cn/release/utools_8.1.1_amd64.deb",
}


class _NoVendorRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise DownloadRejected("厂商下载路径已更改，请检查商店更新。")


class _ExactVendorRedirect(urllib.request.HTTPRedirectHandler):
    """Allow only the reviewed public release entry's precise CDN path."""
    def __init__(self, base, target):
        self.base = base
        self.target = target

    def matches(self, url):
        if not isinstance(url, str) or not all(33 <= ord(char) <= 126 for char in url):
            return False
        try:
            parsed = urllib.parse.urlsplit(url)
        except (TypeError, ValueError):
            return False
        return (parsed.scheme == "https" and not parsed.username and not parsed.password
                and not parsed.fragment and parsed._replace(query="").geturl() == self.target
                and re.fullmatch(r"[!-~]{0,4096}", parsed.query) is not None)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.full_url != self.base or req.get_method() != "GET" or not self.matches(newurl):
            raise DownloadRejected("厂商下载路径已更改，请检查商店更新。")
        clean = {"User-Agent": "Ming-Store/1"}
        if req.has_header("Range"):
            clean["Range"] = req.get_header("Range")
        return urllib.request.Request(newurl, headers=clean, method="GET")


def _check_workbuddy_release(client, pin, timeout):
    """Read the public metadata, never a URL or digest supplied by the user."""
    request = urllib.request.Request(pin["selector"], headers={"User-Agent": "Ming-Store/1"})
    with client.open(request, timeout=min(timeout, 12)) as response:
        raw = response.read(131073)
        if (response.geturl() != pin["selector"] or response.getcode() != 200 or len(raw) > 131072):
            raise DownloadRejected("无法核对 WorkBuddy 官方发行信息。")
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError):
        raise DownloadRejected("WorkBuddy 官方发行信息格式无效。") from None
    if (type(doc) is not dict or doc.get("version") != pin["product_version"]
            or doc.get("productVersion") != pin["product_version"]
            or doc.get("url") != pin["url"] or doc.get("sha256hash") != pin["sha256"]):
        raise DownloadRejected("WorkBuddy 发行信息已变化，请检查商店更新。")


def _feishu_release_url(client, pin, timeout):
    """Ask the publisher on each GET. Never store or synthesize a temporary grant."""
    request = urllib.request.Request(pin["selector"], headers={"User-Agent": "Ming-Store/1"})
    with client.open(request, timeout=min(12, timeout)) as response:
        raw = response.read(131073)
        if response.getcode() != 200 or response.geturl() != pin["selector"] or len(raw) > 131072:
            raise DownloadRejected("无法核对飞书官方发布信息。")

    def unique(pairs):
        doc = dict(pairs)
        if len(doc) != len(pairs):
            raise ValueError
        return doc

    try:
        doc = json.loads(raw, object_pairs_hook=unique)
        data = doc["data"]
        address = data["download_link"]
        if (type(doc.get("code")) is not int or doc["code"] != 0 or not isinstance(data, dict)
                or data.get("version_number") != "Linux-x64-deb@V8.4.23"
                or data.get("hash") != "4e52660e001fb4aaf1f6f53bce493342"
                or type(address) is not str or not re.fullmatch(r"[!-~]{1,4096}", address)
                or not address.startswith("https://") or "#" in address or "\\" in address):
            raise ValueError
        target = urllib.parse.urlsplit(address)
        if target.netloc not in FEISHU_HOSTS or target.path != urllib.parse.urlsplit(pin["url"]).path:
            raise ValueError
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
        raise DownloadRejected("飞书版本或下载地址已变化。请先刷新商店目录。") from None
    return address


def _brand_opener(app_id):
    if not _approved_brand(app_id):
        raise DownloadRejected("该发行包尚未通过安装审核。")
    pin = BRAND_DEB_PINS[app_id]
    target = pin["url"]
    # Use the public selector on every attempt (including resume), never
    # substitute the previously observed CDN target for the initial request.
    base = pin["selector"] if app_id in ("uuyc", "dingtalk") else target
    redirect = _ExactVendorRedirect(base, target) if base != target else _NoVendorRedirect()
    client = urllib.request.build_opener(redirect)

    def open_deb(request, timeout):
        if (request.full_url != target or request.get_method() != "GET" or request.data is not None
                or not _approved_brand(app_id)):
            raise DownloadRejected("请求与核验的官方发行包不一致。")
        headers = {"User-Agent": "Ming-Store/1"}
        offset = 0
        if request.has_header("Range"):
            match = re.fullmatch(r"bytes=([0-9]{1,12})-", request.get_header("Range"))
            if not match or int(match[1]) >= pin["bytes"]:
                raise DownloadRejected("下载续传位置无效。")
            offset = int(match[1])
            headers["Range"] = request.get_header("Range")
        if app_id == "workbuddy":
            _check_workbuddy_release(client, pin, timeout)
        address = _feishu_release_url(client, pin, timeout) if app_id == "feishu" else base
        try:
            response = client.open(urllib.request.Request(address, headers=headers), timeout=timeout)
        except OSError:
            if app_id == "feishu":
                raise OSError("飞书官方下载暂不可用，请稍后重试。") from None
            raise
        try:
            final = response.geturl()
            if not (redirect.matches(final) if base != target else final == address):
                raise DownloadRejected("厂商下载地址已变化，请检查商店更新。")
            size = pin["bytes"]
            status = response.getcode()
            if status == 206 and offset:
                if response.headers.get("Content-Range") != "bytes %d-%d/%d" % (offset, size - 1, size):
                    raise DownloadRejected("下载续传范围与已核验文件不一致。")
                size -= offset
            elif status != 200:
                raise DownloadRejected("厂商服务器未返回预期安装包。")
            if response.headers.get("Content-Length") not in (None, str(size)):
                raise DownloadRejected("厂商安装包长度与已核验文件不一致。")
            return response
        except Exception:
            response.close()
            raise

    return open_deb


def vendor_opener(app_id):
    """Request only vetted files. QQ issues a short-lived URL for each GET.

    The public im.qq.com/index/#/linux button submits the URL from
    pcConfig.json to its same-origin service. Never accept a caller-supplied
    base URL, follow an unreviewed redirect, fall back to HTTP, or persist the query.
    uTools permits one explicit vendor-origin redirect to its pinned CDN path.
    """
    if app_id in BRAND_DEB_PINS:
        return _brand_opener(app_id)
    base = VENDOR_AMD64_DEBS[app_id][2]
    target = VENDOR_EXACT_REDIRECTS.get(app_id)
    redirect = _ExactVendorRedirect(base, target) if target else _NoVendorRedirect()
    client = urllib.request.build_opener(redirect)

    def open_deb(request, timeout):
        if request.full_url != base or request.get_method() != "GET":
            raise DownloadRejected("请求与厂商发布路径不一致。")
        if target:
            response = client.open(request, timeout=timeout)
            if not redirect.matches(response.geturl()):
                response.close()
                raise DownloadRejected("厂商 CDN 地址不再匹配已核对版本。")
            return response
        if app_id != "qq":
            return client.open(request, timeout=timeout)
        endpoint = "https://im.qq.com/http2rpc/gotrpc/noauth/trpc.qqntv2.urlsign.UrlSign/GetSign"
        ticket = urllib.request.Request(
            endpoint, data=json.dumps({"url": base}, separators=(",", ":")).encode("ascii"),
            headers={"Content-Type": "application/json", "User-Agent": "Ming-Store/1",
                     "x-oidb": '{"uint32_command":"0x9b8e","uint32_service_type":1}'})
        with client.open(ticket, timeout=min(timeout, 12)) as response:
            raw = response.read(16385)
            if response.geturl() != endpoint or response.getcode() != 200 or len(raw) > 16384:
                raise DownloadRejected("QQ 官网下载响应无效。")
        try:
            reply = json.loads(raw)
            if type(reply["retcode"]) is not int or reply["retcode"] != 0:
                raise DownloadFailed("QQ 官网暂未授予本次下载，请稍后再试。")
            url = reply["data"]["url"]
        except (KeyError, TypeError, ValueError, RecursionError):
            raise DownloadRejected("无法确认 QQ 官网下载信息。") from None
        if not isinstance(url, str) or not re.fullmatch(re.escape(base) + r"\?[!-~]{1,4096}", url) or "#" in url:
            raise DownloadRejected("QQ 下载地址与已核对的厂商路径不符。")
        # Preserve only the standard Store identity and any resume range.
        headers = {"User-Agent": "Ming-Store/1"}
        if request.has_header("Range"):
            headers["Range"] = request.get_header("Range")
        return client.open(urllib.request.Request(url, headers=headers), timeout=timeout)

    return open_deb


# Reviewed GitHub Releases objects. Matching names, release paths and byte
# digests are required together. No mutable latest URLs or repository wildcards.
# See tools/qa/domestic27/deb-identities.json for the two-version QA receipts.
PUBLISHER_DEB_PINS = {
    # Additional isolated release pilots, cross-checked against desktop-pairs27/candidate-intake.json.
    "note-gen": ("note-gen", "0.43.0", "NoteGen.desktop", 28637314,
        "8f4b46676d0e0b06794a49e6f26364fddbc0e4cf280e9696ca5f9ec535158231",
        "https://github.com/codexu/note-gen/releases/download/note-gen-v0.43.0/NoteGen_0.43.0_amd64.deb"),
    "inknote": ("ink-note", "0.2.23", "InkNote.desktop", 10648222,
        "565d0ed3d25535ad3e2b0cae27f560c7ff357674a68089eb2e210361a51e5a8d",
        "https://github.com/likehao19/InkNote/releases/download/v0.2.23/InkNote-Linux-x86_64.deb"),
    "noteboard": ("note-board", "0.9.19", "NoteBoard.desktop", 16752106,
        "78f2968354b1e64b37c47e3f139b3dde137ed00f044c27b459e62a5db67719e3",
        "https://github.com/CrazyFigure/NoteBoard/releases/download/v0.9.19/NoteBoard_0.9.19_amd64.deb"),
    "handy": ("handy", "0.10.3", "Handy.desktop", 34923886,
        "13e50de3a4dd43b91742659d332f3797bf365169444826bc7c0e7fc192c3550e",
        "https://github.com/cjpais/Handy/releases/download/v0.10.3/Handy_0.10.3_amd64.deb"),
    "vibe": ("vibe", "3.4.0", "vibe.desktop", 36107084,
        "b70dd5037b50dd3cd067427805df61512d6fc350510e0d84f9a28bca7cfe4142",
        "https://github.com/thewh1teagle/vibe/releases/download/v3.4.0/vibe_3.4.0_amd64.deb"),
    "drawio-desktop": ("draw.io", "33.0.9", "drawio.desktop", 127888256,
        "906389db3214e431909eff8b882f06cbd28df363fecc77def066b6ce0f4ca8de",
        "https://github.com/jgraph/drawio-desktop/releases/download/v33.0.9/drawio-amd64-33.0.9.deb"),
    "marktext": ("marktext", "0.24.0", "marktext.desktop", 139357244,
        "3c668b582bc5f18686bf9b47879f3b3e93a41c5e154fb35e00ac85c4c68137ed",
        "https://github.com/marktext/marktext/releases/download/v0.24.0/marktext-linux-0.24.0.deb"),
    "motrix": ("motrix", "2.7.2", "motrix.desktop", 113026952,
        "d1051b755f06b60a7006305e6e8f10194228b5d6af1f5fe92d9ae5868b0d4198",
        "https://github.com/agalwood/Motrix/releases/download/v2.7.2/Motrix_2.7.2_amd64.deb"),
    "openlist-desktop": ("open-list-desktop", "0.9.1", "OpenList-Desktop.desktop", 52863000,
        "d9591b8c2970a8ad5c2ae1d50873545b260ccba1ac47fbc5ad1972d038242534",
        "https://github.com/OpenListTeam/OpenList-Desktop/releases/download/v0.9.1/OpenList-Desktop_0.9.1_amd64.deb"),
    "picgo": ("picgo", "3.1.0", "PicGo.desktop", 118703464,
        "530e7ed541f640518a6b6ce89bdaaf6ca4509d0542d1958c51f3653e1dad1eff",
        "https://github.com/Molunerfinn/PicGo/releases/download/v3.1.0/PicGo-3.1.0-amd64.deb"),
    "rubick": ("rubick", "4.3.8", "rubick.desktop", 76534132,
        "aee56242ac6267f963f89ec211878ce8f920a411abfa9e5068d013c7427ceb26",
        "https://github.com/rubickCenter/rubick/releases/download/v4.3.8/rubick_4.3.8_amd64.deb"),
    "switchhosts": ("switch-hosts", "5.0.4", "SwitchHosts.desktop", 5466180,
        "d0e6efade2b5229c20780ecd183d669c193b15055eb19601e7523ea688c7f640",
        "https://github.com/oldj/SwitchHosts/releases/download/v5.0.4/SwitchHosts-5.0.4-linux-amd64.deb"),
    "tiny-rdm": ("tinyrdm", "1.2.7", "tiny-rdm.desktop", 7144260,
        "3b89658d18b5331155d8380d327290921d867291a63d475e128aafc330401c0c",
        "https://github.com/tiny-craft/tiny-rdm/releases/download/v1.2.7/tiny-rdm_1.2.7_linux_amd64_webkit2_41.deb"),
    "yank-note": ("yank.note", "3.93.1", "yank-note.desktop", 129691170,
        "69156aa70cbf76602fdd6c54e6bb7b5d57753004bebac268e3a5a56ccf3d9a3a",
        "https://github.com/purocean/yn/releases/download/v3.93.1/Yank-Note-linux-amd64-3.93.1.deb"),
}


def matches_publisher_deb(app_id, item):
    pin = PUBLISHER_DEB_PINS.get(app_id)
    if not pin or type(item) is not dict or item.get("app_id") != app_id:
        return False
    package, version, desktop, size, digest, url = pin
    return (item.get("package_name") == package and item.get("version") == version
            and item.get("architectures") == ["amd64"] and item.get("desktop_ids") == [desktop]
            and item.get("download_url") == url and item.get("download_size") == size
            and type(item["download_size"]) is int and item.get("install_method") == "vendor-deb"
            and item.get("identity") == {"type": "sha256", "sha256": digest}
            and item.get("enabled") is True and item.get("protected") is False
            and item.get("installation_mode", "catalog") == "catalog")


class VendorOfficialProvider(CatalogProvider):
    def __init__(self, catalog_root=None):
        super().__init__("vendor-official", catalog_root=catalog_root)
        self.runner = _default_runner

    def _validate_item(self, raw):
        item = self._validate_vendor_row(raw)
        key = item["app_id"]
        if _approved_brand(key):
            item.pop("disabled_reason", None)
            item.update(_brand_fields(key))
            return super()._validate_item(item)
        return item

    def _validate_vendor_row(self, raw):
        if not isinstance(raw, dict) or not isinstance(raw.get("app_id"), str):
            raise InvalidCatalog("厂商条目缺少软件标识。")
        key = raw["app_id"]
        if key not in VENDOR_REVIEWED_PAGES or raw.get("vendor_homepage") != VENDOR_REVIEWED_PAGES[key]:
            raise InvalidCatalog("厂商官网与核验地址不符。")
        if key not in _VENDOR_PAGE_ROWS:
            if raw.get("install_method") != "vendor-deb":
                raise InvalidCatalog("厂商软件安装方式无效。")
            return super()._validate_item(raw)

        # These records deliberately have no dpkg identity, even when a
        # community package uses the same label. Never accept package fields.
        fixed = {"package_name": "", "version": None, "architectures": [], "dependencies": [],
                 "identity": {"type": "website"}, "installation_mode": "website", "install_method": "website"}
        channel = raw.get("vendor_channel")
        if (set(raw) != set(fixed) | {"app_id", "name", "categories", "vendor_homepage", "link_role",
                                      "vendor_channel", "availability", "disabled_reason", "license",
                                      "enabled", "protected"}
                or raw["enabled"] is not False or raw["protected"] is not True
                or any(raw[k] != v for k, v in fixed.items())
                or channel not in ("official-deb", "official-other", "website")
                or raw["availability"] != ("website" if channel == "website" else "hold")
                or raw["link_role"] not in ("web", "download", "publisher")
                or not isinstance(raw["categories"], list) or not raw["categories"]
                or not all(isinstance(s, str) and s.strip() for s in
                           [raw["name"], raw["license"], raw["disabled_reason"], *raw["categories"]])):
            raise InvalidCatalog("官网入口仅供浏览，不得绑定安装、更新或卸载操作。")
        item = copy.deepcopy(raw)
        item["installation_note"] = raw["disabled_reason"]
        return item

    def resolve(self, app_id):
        item = self.get(app_id)
        if ((app_id in _VENDOR_PAGE_ROWS and not _approved_brand(app_id))
                or item.get("installation_mode") == "website"):
            raise ProviderUnavailable(item.get("disabled_reason") or "仅提供官网入口。")
        if not item.get("enabled"):
            raise ProviderUnavailable(item.get("disabled_reason") or "此版本尚未通过兼容检查。")
        if app_id in BRAND_DEB_PINS and not matches_brand_deb(app_id, item):
            # A suspended channel retains the original explicit local-file
            # flow, never its pinned DEB or an automatic download action.
            local_ids = {"dingtalk": "com.alibabainc.dingtalk", "feishu": "bytedance-feishu"}
            if not (app_id in local_ids and not _approved_brand(app_id)
                    and item.get("installation_mode") == "user-provided"
                    and item.get("package_name") == local_ids[app_id]
                    and not item.get("download_url") and item.get("version") is None):
                raise ProviderUnavailable("发行包未通过审核或与核验记录不符。")
        if item.get("installation_mode") == "user-provided":
            resolved = copy.deepcopy(item)
            resolved["requires_user_artifact"] = True
            resolved["installation_note"] = item.get("installation_note") or (
                "请从软件厂商官方渠道下载 DEB，再通过 Ming Store 的本地安装入口确认安装。"
            )
            return resolved
        digest = item.get("identity", {}).get("sha256")
        url = item.get("download_url")
        if (
            not item.get("enabled") or not item.get("version")
            or not isinstance(digest, str) or not SHA256.fullmatch(digest)
            or not isinstance(url, str) or not url.startswith("https://")
        ):
            raise ProviderUnavailable("厂商软件尚未固定官方版本与 SHA256，暂不可安装。")
        # The provider label and a digest alone cannot authorize arbitrary
        # URLs. Each direct vendor integration binds its exact release layout.
        version = str(item["version"])
        if app_id == "dbeaver" and re.fullmatch(r"\d+\.\d+\.\d+", version):
            filename = "dbeaver-ce-%s-linux-x86_64.deb" % version
            expected_url = "https://github.com/dbeaver/dbeaver/releases/download/%s/%s" % (version, filename)
            expected = ("dbeaver-ce", version, expected_url)
        elif app_id in PUBLISHER_DEB_PINS:
            if not matches_publisher_deb(app_id, item):
                raise ProviderUnavailable("发布者、版本或文件摘要与已核验的发行包不一致，请刷新软件目录。")
            filename = url.rsplit("/", 1)[-1]
            expected = (item["package_name"], version, url)
        else:
            expected = VENDOR_AMD64_DEBS.get(app_id)
            filename = url.rsplit("/", 1)[-1]
        if (expected != (item["package_name"], version, url)
                or item.get("architectures") != ["amd64"]
                or item.get("install_method") != "vendor-deb"
                or type(item.get("download_size")) is not int or item["download_size"] <= 0):
            raise ProviderUnavailable("尚未验证厂商软件包的发布路径，请访问官网。")
        return dict(item, resolved_version=version, resolved_architecture="amd64",
                    sha256=digest, artifact_filename=filename)

    def installed_state(self, app_id):
        if app_id in _VENDOR_PAGE_ROWS and not _approved_brand(app_id):
            return super().installed_state(app_id)
        return MingOfficialProvider.installed_state(self, app_id)


class WineOfficialProvider(CatalogProvider):
    """Trusted Wine manifest adapter; installation is delegated to Toolbox.

    A Wine catalog entry is only actionable when the artifact identity is
    fixed in the image.  The provider deliberately never returns an EXE/MSI
    command or a user supplied URL to the privileged transaction helper.
    """

    PUBLIC_KEY_PATH = pathlib.Path("/etc/ming-os/store/ming-wine-catalog.minisign.pub")

    def __init__(self, catalog_root=None, home=None, verifier=None, public_key_path=None):
        super().__init__("wine-official", catalog_root=catalog_root)
        self.home = pathlib.Path(home or pathlib.Path.home())
        self.public_key_path = pathlib.Path(public_key_path or self.PUBLIC_KEY_PATH)
        self.verifier = verifier or self._verify_signature

    @staticmethod
    def _canonical_manifest(item):
        unsigned = copy.deepcopy(item)
        identity = dict(unsigned.get("identity") or {})
        identity.pop("signature", None)
        unsigned["identity"] = identity
        return json.dumps(
            {"schema": CATALOG_SCHEMA, "source": "wine-official", "application": unsigned},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )

    def _verify_signature(self, payload, signature, trusted_comment, public_key):
        if not public_key.is_file() or not signature:
            return False
        try:
            with tempfile.TemporaryDirectory(prefix="ming-wine-signature-") as directory:
                root = pathlib.Path(directory)
                message = root / "manifest.json"
                detached = root / "manifest.minisig"
                message.write_text(payload, encoding="utf-8")
                detached.write_text(signature + "\n", encoding="utf-8")
                result = subprocess.run(
                    ["minisign", "-Vm", str(message), "-x", str(detached),
                     "-p", str(public_key)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=15,
                    check=False, shell=False,
                )
                if result.returncode != 0:
                    return False
                # Minisign verifies the cryptographic signature and the
                # trusted comment separately.  Require the latter to match
                # the catalog field so a valid signature cannot be replayed
                # with a different application/version label.
                output = "%s\n%s" % (result.stdout or "", result.stderr or "")
                match = re.search(r"(?m)^Trusted comment:\s*(.*?)\s*$", output)
                return bool(match and match.group(1).strip() == str(trusted_comment).strip())
        except (OSError, subprocess.SubprocessError):
            return False

    def _validate_item(self, raw):
        item = super()._validate_item(raw)
        if item.get("install_method") != "wine-managed":
            raise InvalidCatalog("Wine 软件必须使用受控 Wine 安装方式。")
        wine_app_id = str(item.get("wine_app_id") or item.get("app_id") or "")
        if not SAFE_WINE_APP.fullmatch(wine_app_id):
            raise InvalidCatalog("Wine 应用 ID 无效。")
        item["wine_app_id"] = wine_app_id
        identity = item.get("identity") or {}
        if str(identity.get("type") or "") != "minisign":
            raise InvalidCatalog("Wine 软件必须使用 Minisign 清单身份。")
        if item.get("installation_mode") == "user-provided":
            item["requires_user_artifact"] = True
            item["installation_note"] = (
                "请从软件厂商官方渠道下载 EXE 或 MSI，再通过 Ming Wine 工具箱确认安装。"
            )
            return item
        if item.get("enabled"):
            version = str(item.get("version") or "")
            artifact = item.get("artifact")
            if (not version or version == "candidate" or not isinstance(artifact, dict)):
                raise InvalidCatalog("可安装的 Wine 软件必须固定版本和安装包。")
            url = str(artifact.get("url") or "")
            parsed = urllib.parse.urlsplit(url)
            digest = str(artifact.get("sha256") or "").lower()
            filename = str(artifact.get("filename") or "")
            executable = str(artifact.get("executable") or "")
            if (parsed.scheme != "https" or not parsed.hostname
                    or parsed.username or parsed.password
                    or not SHA256.fullmatch(digest)
                    or not SAFE_WINE_FILENAME.fullmatch(filename)
                    or pathlib.PurePath(filename).suffix.lower() not in {".exe", ".msi"}
                    or not SAFE_WINE_EXECUTABLE.fullmatch(executable)
                    or any(part in {"", ".", ".."} for part in executable.split("/"))):
                raise InvalidCatalog("Wine 安装包必须使用安全 HTTPS、SHA256 和启动文件。")
            signature = str(identity.get("signature") or "").strip()
            trusted_comment = str(identity.get("trusted_comment") or "").strip()
            if (not signature or not trusted_comment.startswith("Ming Wine manifest ")
                    or wine_app_id not in trusted_comment
                    or version not in trusted_comment):
                raise InvalidCatalog("Wine 清单签名或可信说明无效。")
            canonical = self._canonical_manifest(item)
            if not self.verifier(
                    canonical, signature, trusted_comment, self.public_key_path):
                raise InvalidCatalog("Wine 清单未通过 Minisign 密码学验签。")
            item["artifact"] = {
                "url": url, "sha256": digest, "filename": filename,
                "executable": executable,
            }
        else:
            reason = str(item.get("disabled_reason") or "").strip()
            if not reason:
                raise InvalidCatalog("不可安装的 Wine 软件必须说明原因。")
        return item

    def resolve(self, app_id):
        item = self.get(app_id)
        if item.get("installation_mode") == "user-provided":
            resolved = copy.deepcopy(item)
            resolved["requires_user_artifact"] = True
            return resolved
        if not item.get("enabled"):
            raise ProviderUnavailable(
                str(item.get("disabled_reason") or "Wine 软件尚未完成来源校验，暂不可安装。"))
        artifact = item["artifact"]
        resolved = copy.deepcopy(item)
        resolved.update({
            "resolved_version": item["version"],
            "download_url": artifact["url"],
            "sha256": artifact["sha256"],
            "artifact_filename": artifact["filename"],
            "wine_executable": artifact["executable"],
        })
        return resolved

    def installed_state(self, app_id):
        item = self.get(app_id)
        app_root = self.home / ".local" / "share" / "ming-wine" / "apps"
        app_dir = app_root / item["wine_app_id"]
        metadata_path = app_dir / "metadata.json"
        prefix = app_dir / "prefix"

        def damaged():
            return {
                "installed": False, "version": None,
                "architecture": None, "state": "damaged",
            }

        controlled_parts = [
            self.home, self.home / ".local", self.home / ".local" / "share",
            self.home / ".local" / "share" / "ming-wine", app_root, app_dir,
        ]
        try:
            for controlled in controlled_parts:
                info = controlled.lstat()
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                    return damaged()
            app_info = app_dir.lstat()
        except FileNotFoundError:
            return {"installed": False, "version": None,
                    "architecture": None, "state": "not_installed"}
        except OSError:
            return damaged()
        if stat.S_ISLNK(app_info.st_mode) or not stat.S_ISDIR(app_info.st_mode):
            return damaged()
        try:
            prefix_info = prefix.lstat()
            metadata_info = metadata_path.lstat()
        except OSError:
            return damaged()
        if (stat.S_ISLNK(prefix_info.st_mode) or not stat.S_ISDIR(prefix_info.st_mode)
                or stat.S_ISLNK(metadata_info.st_mode) or not stat.S_ISREG(metadata_info.st_mode)):
            return damaged()
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return damaged()
        if (not isinstance(metadata, dict)
                or metadata.get("schema") != "ming.wine.app.v1"
                or metadata.get("app_id") != item["wine_app_id"]):
            return damaged()
        installed = metadata.get("state") in {"installed", "installed_with_refresh_warning"}
        if not installed:
            return {"installed": False, "version": None,
                    "architecture": None, "state": str(metadata.get("state") or "not_installed")}
        if (str(metadata.get("prefix") or "") != str(prefix)
                or str(metadata.get("version") or "").strip() == ""
                or str(metadata.get("architecture") or "").strip() not in {"win32", "win64"}):
            return damaged()
        try:
            target_value = pathlib.Path(str(metadata.get("launch_target") or ""))
            target = target_value.resolve(strict=True)
            resolved_prefix = prefix.resolve(strict=True)
            inside_prefix = resolved_prefix == target or resolved_prefix in target.parents
            target_info = target.lstat()

            def no_symlink_components(path, root):
                try:
                    relative = path.relative_to(root)
                except ValueError:
                    return False
                current = root
                for part in relative.parts:
                    current = current / part
                    if stat.S_ISLNK(current.lstat().st_mode):
                        return False
                return True

            target_without_links = no_symlink_components(target_value, prefix)
        except (OSError, RuntimeError, ValueError):
            return damaged()
        expected_version = str(item.get("version") or "").strip()
        if (expected_version and expected_version != "candidate"
                and str(metadata.get("version") or "").strip() != expected_version):
            return damaged()
        # A catalog-managed Wine artifact has a fixed identity.  Metadata is
        # user-owned, so it cannot alone assert that this prefix belongs to
        # the current signed catalog application.
        artifact = item.get("artifact") if isinstance(item.get("artifact"), dict) else {}
        expected_artifact = str(artifact.get("sha256") or "").lower()
        if expected_artifact:
            if (not SHA256.fullmatch(expected_artifact)
                    or str(metadata.get("catalog_app_id") or "") != item.get("app_id")
                    or str(metadata.get("source_sha256") or "").lower() != expected_artifact):
                return damaged()
        if (not inside_prefix or target.suffix.casefold() != ".exe"
                or not target_without_links or target_value.is_symlink()
                or stat.S_ISLNK(target_info.st_mode)
                or not stat.S_ISREG(target_info.st_mode)):
            return damaged()
        return {
            "installed": installed,
            "version": str(metadata.get("version")),
            "architecture": str(metadata.get("architecture")),
            "state": metadata.get("state"),
        }


def parse_spark_packages(document):
    """Parse the public Spark repository Packages index without aptss.

    The returned records are deliberately plain data.  The caller must first
    verify the signed InRelease digest before using them for installation.
    """
    records = []
    current = {}
    last_key = None
    for line in str(document or "").splitlines():
        if not line.strip():
            if current:
                records.append(current)
            current = {}
            last_key = None
            continue
        if line[:1].isspace() and last_key:
            current[last_key] = "%s\n%s" % (current[last_key], line.strip())
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        current[key] = value.strip()
        last_key = key
    if current:
        records.append(current)
    return records


def parse_spark_inrelease(document, filename="Packages"):
    """Return the SHA256 digest advertised for one index in InRelease."""
    text = str(document or "")
    expected_filename = re.escape(str(filename or "Packages"))
    match = re.search(
        r"(?ms)^SHA256:\s*.*?^\s*([0-9a-f]{64})\s+\d+\s+"
        + expected_filename + r"\s*$",
        text,
    )
    if not match:
        raise InvalidCatalog("星火仓库 InRelease 缺少 %s SHA256。" % filename)
    return match.group(1).lower()


def parse_spark_release_date(document):
    """Parse the signed Release ``Date`` header as a UTC timestamp."""
    match = re.search(r"(?mi)^Date:\s*(.+?)\s*$", str(document or ""))
    if not match:
        raise InvalidCatalog("星火仓库 InRelease 缺少 Date。")
    try:
        parsed = email.utils.parsedate_to_datetime(match.group(1).strip())
    except (TypeError, ValueError, OverflowError) as exc:
        raise InvalidCatalog("星火仓库 InRelease Date 无效。") from exc
    if parsed is None:
        raise InvalidCatalog("星火仓库 InRelease Date 无效。")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.timestamp()


class SparkPublicProvider(Provider):
    """Adapter for the public Spark catalog and its signed APT index.

    Spark's JSON endpoints are useful presentation metadata, but are not an
    installation trust boundary.  A package is actionable only when its
    package/version/path/hash matches a verified InRelease/Packages pair.
    """

    source_id = SPARK_SOURCE_ID
    ARCH_DIR = "store"

    def __init__(self, cache_root=None, categories=None, fetcher=None,
                 release_verifier=None, keyring_path=None, base_url=None,
                 cache_ttl=SPARK_DEFAULT_CACHE_TTL, clock=None, max_response_bytes=32 * 1024 * 1024,
                 config_path=None, max_fetch_attempts=3,
                 fetch_timeout=SPARK_FETCH_TIMEOUT,
                 refresh_timeout=SPARK_REFRESH_TIMEOUT):
        self.cache_root = pathlib.Path(cache_root or (
            pathlib.Path.home() / ".cache" / "ming-os" / "store" / SPARK_SOURCE_ID
        ))
        self.categories = tuple(categories or SPARK_CATEGORIES)
        unknown = [category for category in self.categories if category not in SPARK_CATEGORIES]
        if unknown:
            raise ValueError("星火分类无效：%s" % ",".join(unknown))
        self.fetcher = fetcher or self._default_fetcher
        self.mirrored = fetcher is None and base_url is None
        self._resource_snapshot = {}
        self.release_verifier = release_verifier
        self.keyring_path = pathlib.Path(keyring_path or "/etc/ming-os/store/spark-archive-keyring.gpg")
        self.base_url = str(base_url or SPARK_BASE_URL).rstrip("/")
        self.cache_ttl = max(0, int(cache_ttl))
        self.clock = clock or time.time
        self.max_response_bytes = max(1024, int(max_response_bytes))
        self.max_fetch_attempts = max(1, min(int(max_fetch_attempts), 3))
        try:
            self.fetch_timeout = max(0.01, float(fetch_timeout))
        except (TypeError, ValueError):
            self.fetch_timeout = SPARK_FETCH_TIMEOUT
        try:
            self.refresh_timeout = max(0.05, float(refresh_timeout))
        except (TypeError, ValueError):
            self.refresh_timeout = SPARK_REFRESH_TIMEOUT
        self.config_path = pathlib.Path(config_path or (
            pathlib.Path("/usr/share/ming-os/store/catalog/spark-public.json")
        ))
        self._items = []
        self.catalog_state = "unavailable"
        self.index_digest = ""
        self.cache_trusted = False
        self.last_error = ""
        self.release_date = None
        self.cache_warning = ""
        self._resource_updates = {}
        self._resource_updates_lock = threading.Lock()

    @staticmethod
    def _safe_host(url):
        parsed = urllib.parse.urlsplit(str(url))
        return (
            parsed.scheme == "https" and parsed.hostname in SPARK_ALLOWED_HOSTS
            and not parsed.username and not parsed.password
        )

    @staticmethod
    def _json_digest(value):
        payload = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def _safe_filename(filename):
        value = str(filename or "")
        path = pathlib.PurePosixPath(value)
        if (
            not value or "\\" in value or "\x00" in value
            or path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts)
            or path.suffix.lower() != ".deb"
        ):
            return None
        return path.as_posix()

    @staticmethod
    def _tags(raw):
        value = raw.get("Tags", raw.get("tags", ""))
        return tuple(sorted({part.strip().casefold() for part in str(value).split(";") if part.strip()}))

    @staticmethod
    def _safe_https(value):
        if not isinstance(value, str):
            return ""
        parsed = urllib.parse.urlsplit(value)
        return value if parsed.scheme == "https" and parsed.hostname else ""

    def _load_policy(self):
        disabled = {
            "schema": "ming.store.spark-public.v1",
            "provider": self.source_id,
            "installation_enabled": False,
            "policy_valid": False,
            "installation_disabled_reason": (
                "星火公开目录当前仅供浏览，未独立配置可用于安装的可信公钥。"
            ),
        }
        try:
            document = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return disabled
        if not isinstance(document, dict):
            return disabled
        fingerprint = str(document.get("key_fingerprint") or "").strip().upper()
        valid_identity = (
            document.get("schema") == "ming.store.spark-public.v1"
            and document.get("provider") == self.source_id
            and fingerprint == SPARK_KEY_FINGERPRINT
            and bool(re.fullmatch(r"[0-9A-F]{40}", fingerprint))
        )
        enabled = bool(document.get("installation_enabled")) and valid_identity
        reason = str(document.get("installation_disabled_reason") or "").strip()
        if not enabled and not reason:
            reason = disabled["installation_disabled_reason"]
        return dict(document, installation_enabled=enabled,
                    policy_valid=valid_identity,
                    key_fingerprint=fingerprint,
                    installation_disabled_reason=reason)

    def _cache_paths(self):
        return (
            self.cache_root / "catalog.json",
            self.cache_root / "metadata.json",
            self.cache_root / "resources.json",
        )

    def _ensure_cache_root(self, create=False):
        """Create/check the private cache tree without following symlinks."""
        root = self.cache_root
        missing = []
        cursor = root
        while True:
            try:
                info = cursor.lstat()
            except FileNotFoundError:
                if not create:
                    raise ProviderUnavailable("没有可用的星火目录缓存。")
                missing.append(cursor)
                parent = cursor.parent
                if parent == cursor:
                    raise ProviderUnavailable("星火缓存目录路径无效。")
                cursor = parent
                continue
            except OSError as exc:
                raise ProviderUnavailable("无法检查星火缓存目录。") from exc
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise ProviderUnavailable("星火缓存目录不得是符号链接或普通文件。")
            break
        for path in reversed(missing):
            try:
                path.mkdir(mode=0o700)
                info = path.lstat()
            except FileExistsError:
                info = path.lstat()
            except OSError as exc:
                raise ProviderUnavailable("无法创建星火缓存目录。") from exc
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise ProviderUnavailable("星火缓存目录不得是符号链接或普通文件。")
        try:
            info = root.lstat()
        except OSError as exc:
            raise ProviderUnavailable("无法检查星火缓存目录。") from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise ProviderUnavailable("星火缓存目录不得是符号链接或普通文件。")
        if os.name == "posix":
            getuid = getattr(os, "getuid", None)
            if getuid is not None and info.st_uid != getuid():
                raise ProviderUnavailable("星火缓存目录必须由当前用户拥有。")
            if stat.S_IMODE(info.st_mode) & 0o077:
                raise ProviderUnavailable("星火缓存目录权限过宽。")
        return root

    def _atomic_write(self, path, payload):
        self._ensure_cache_root(create=True)
        if path.is_symlink():
            raise ProviderUnavailable("星火缓存路径不得是符号链接。")
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".%s." % path.name, suffix=".tmp", dir=str(self.cache_root)
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary_name, 0o600)
            os.replace(temporary_name, path)
        finally:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass

    def _default_fetcher(self, url, headers=None):
        if not self._safe_host(url):
            raise DownloadRejected("星火来源主机不在 HTTPS 白名单中。")
        request_headers = {"User-Agent": "Ming-Store/1", "Accept": "application/json, text/plain"}
        if headers:
            request_headers.update(dict(headers))
        request = urllib.request.Request(str(url), headers=request_headers, method="GET")
        try:
            opener = urllib.request.build_opener(_CheckedRedirect(SPARK_ALLOWED_HOSTS))
            response = opener.open(request, timeout=self.fetch_timeout)
        except urllib.error.HTTPError as exc:
            # urllib represents a conditional GET hit as an exception.
            with exc:
                if exc.code != 304 or not self._safe_host(exc.geturl()):
                    raise
                return {"status": 304, "headers": dict(exc.headers.items()), "final_url": exc.geturl()}
        with response:
            status = int(response.getcode() or 0)
            final_url = response.geturl() if hasattr(response, "geturl") else str(url)
            if not self._safe_host(final_url):
                raise DownloadRejected("星火目录重定向到了不受信任的 HTTPS 主机。")
            body = response.read(self.max_response_bytes + 1)
            if len(body) > self.max_response_bytes:
                raise DownloadRejected("星火目录响应超过大小限制。")
            package_index = urllib.parse.urlsplit(str(url)).path.rstrip("/").casefold().endswith(("/packages", "/packages.xz"))
            return {
                "status": status,
                "headers": dict(response.headers.items()),
                # Packages is a signed byte index.  Keep the wire bytes for
                # its InRelease hash and expose a replacement-decoded view
                # only for the tolerant stanza parser.
                "body": body.decode("utf-8", errors="replace" if package_index else "strict"),
                "_raw_body": body,
                "final_url": final_url,
            }

    def _invoke_fetcher(self, url, headers, timeout):
        """Call an arbitrary fetcher without allowing it to block the UI.

        The production urllib fetcher has its own socket timeout, but tests and
        vendor adapters are ordinary callables and may block in DNS or a
        library call.  A daemon worker lets the caller enforce a hard bound;
        a late response is discarded and can never publish cache state.
        """
        result = []
        error = []

        def run():
            try:
                result.append(self.fetcher(url, headers))
            except BaseException as exc:  # propagate the original fetch error
                error.append(exc)

        worker = threading.Thread(target=run, name="ming-spark-fetch", daemon=True)
        worker.start()
        worker.join(max(0.01, float(timeout)))
        if worker.is_alive():
            raise DownloadFailed("星火来源请求超时。")
        if error:
            raise error[0]
        return result[0] if result else None

    def _fetch(self, path, etag=None, deadline=None):
        url = path if str(path).startswith("https://") else self.base_url + "/" + str(path).lstrip("/")
        if not self._safe_host(url):
            raise DownloadRejected("星火来源主机不在 HTTPS 白名单中。")
        headers = {"Accept": "application/json, text/plain"}
        if etag:
            headers["If-None-Match"] = str(etag)
        remaining = self.fetch_timeout
        if deadline is not None:
            remaining = min(remaining, float(deadline) - time.monotonic())
            if remaining <= 0:
                raise DownloadFailed("星火目录刷新超时。")
        response = self._invoke_fetcher(url, headers, remaining)
        if not isinstance(response, dict):
            raise ProviderUnavailable("星火来源返回格式无效。")
        final_url = response.get("final_url")
        if final_url is not None and not self._safe_host(final_url):
            raise DownloadRejected("星火目录重定向到了不受信任的 HTTPS 主机。")
        status = int(response.get("status") or 0)
        if status == 304:
            return response
        if status != 200:
            if status in (408, 425, 429) or 500 <= status <= 599:
                raise DownloadFailed("星火来源暂时不可用（HTTP %s）。" % status)
            raise ProviderUnavailable("星火来源请求失败（HTTP %s）。" % status)
        package_index = str(path).rstrip("/").casefold().endswith(("/packages", "/packages.xz"))
        body = response.get("body", "")
        raw_body = response.get("_raw_body")
        if raw_body is not None and not isinstance(raw_body, (bytes, bytearray)):
            raise DownloadRejected("星火来源响应原始内容格式无效。")
        if isinstance(body, (bytes, bytearray)):
            raw_body = bytes(body)
            body = raw_body.decode("utf-8", errors="replace" if package_index else "strict")
        elif isinstance(body, str):
            if raw_body is None:
                raw_body = body.encode("utf-8")
            else:
                raw_body = bytes(raw_body)
            # Always derive the text view from the bytes used for integrity
            # checks.  This prevents a custom fetcher from supplying a
            # different text representation for the same response.
            body = raw_body.decode("utf-8", errors="replace" if package_index else "strict")
        else:
            raise DownloadRejected("星火来源响应内容格式无效。")
        if len(raw_body) > self.max_response_bytes:
            raise DownloadRejected("星火来源响应超过大小限制。")
        response["body"] = body
        response["_raw_body"] = raw_body
        return response

    @staticmethod
    def _header(headers, name):
        for key, value in dict(headers or {}).items():
            if str(key).casefold() == name.casefold():
                return str(value).strip()
        return ""

    def _load_resource_cache(self, required=False):
        _catalog_path, _metadata_path, resources_path = self._cache_paths()
        try:
            info = resources_path.lstat()
        except FileNotFoundError:
            if required:
                raise IntegrityError("星火资源缓存缺失，无法安全使用 304 响应。")
            return {}
        except OSError as exc:
            raise ProviderUnavailable("无法检查星火资源缓存。") from exc
        if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
                or (os.name == "posix" and stat.S_IMODE(info.st_mode) & 0o077)):
            raise IntegrityError("星火资源缓存不可信，无法安全使用。")
        try:
            document = json.loads(resources_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            raise IntegrityError("星火资源缓存格式无效。") from exc
        resources = document.get("resources") if isinstance(document, dict) else None
        if (not isinstance(document, dict)
                or document.get("schema") != "ming.store.spark-resources.v1"
                or not isinstance(resources, dict)):
            raise IntegrityError("星火资源缓存 schema 无效。")
        if document.get("origin", SPARK_BASE_URL) != self.base_url:
            return {}
        checked = {}
        for key, entry in resources.items():
            if not isinstance(key, str) or not isinstance(entry, dict):
                raise IntegrityError("星火资源缓存条目无效。")
            body = entry.get("body")
            body_hash = str(entry.get("body_sha256") or "").lower()
            if not isinstance(body, str) or not SHA256.fullmatch(body_hash):
                raise IntegrityError("星火资源缓存内容不完整。")
            encoded_body = entry.get("body_b64")
            if encoded_body is None:
                raw_body = body.encode("utf-8")
            else:
                if not isinstance(encoded_body, str):
                    raise IntegrityError("星火资源缓存原始内容无效。")
                try:
                    raw_body = base64.b64decode(
                        encoded_body.encode("ascii"), validate=True
                    )
                except (ValueError, UnicodeError):
                    raise IntegrityError("星火资源缓存原始内容无效。")
                if raw_body.decode("utf-8", errors="replace") != body:
                    raise IntegrityError("星火资源缓存展示内容与原始内容不一致。")
            if hashlib.sha256(raw_body).hexdigest() != body_hash:
                raise IntegrityError("星火资源缓存内容校验失败。")
            etag = entry.get("etag")
            if etag is not None and not isinstance(etag, str):
                raise IntegrityError("星火资源缓存 ETag 无效。")
            checked[key] = {
                "etag": str(etag or ""), "body": body, "body_sha256": body_hash,
                "body_b64": encoded_body, "raw_body": raw_body,
            }
        return checked

    def _fetch_resource(self, path, deadline=None):
        key = str(path).lstrip("/")
        cached = self._resource_snapshot.get(key)
        response = None
        retry_error = None
        for attempt in range(self.max_fetch_attempts):
            if deadline is not None and time.monotonic() >= deadline:
                raise DownloadFailed("星火目录刷新超时。")
            try:
                response = self._fetch(
                    path, etag=(cached or {}).get("etag") or None,
                    deadline=deadline,
                )
                break
            except (OSError, DownloadFailed) as exc:
                retry_error = exc
                if (attempt + 1 >= self.max_fetch_attempts
                        or (deadline is not None and time.monotonic() >= deadline)):
                    raise
        if response is None:
            raise ProviderUnavailable("星火目录请求失败：%s" % retry_error)
        status = int(response.get("status") or 0)
        if status == 304:
            if (not cached or not cached.get("etag")
                    or not isinstance(cached.get("body"), str)):
                raise IntegrityError("星火服务器返回 304，但没有对应的完整验证缓存。")
            response_etag = self._header(response.get("headers"), "ETag")
            if response_etag and response_etag != cached.get("etag"):
                raise IntegrityError("星火服务器 304 的 ETag 与缓存不匹配。")
            body = cached["body"]
            raw_body = cached.get("raw_body", body.encode("utf-8"))
            body_hash = hashlib.sha256(raw_body).hexdigest()
            if body_hash != str(cached.get("body_sha256") or "").lower():
                raise IntegrityError("星火 304 缓存内容校验失败。")
            with self._resource_updates_lock:
                self._resource_updates[key] = {
                    name: value for name, value in cached.items() if name != "raw_body"
                }
            return {"status": 200, "headers": {"ETag": cached.get("etag", "")},
                    "body": body, "raw_body": raw_body, "from_cache": True}
        body = response.get("body", "")
        if not isinstance(body, str):
            raise IntegrityError("星火资源响应内容无效。")
        raw_body = response.get("_raw_body")
        if not isinstance(raw_body, (bytes, bytearray)):
            raw_body = body.encode("utf-8")
        raw_body = bytes(raw_body)
        if len(raw_body) > self.max_response_bytes:
            raise DownloadRejected("星火来源响应超过大小限制。")
        etag = self._header(response.get("headers"), "ETag")
        update = {
            "etag": etag,
            "body": body,
            "body_sha256": hashlib.sha256(raw_body).hexdigest(),
        }
        if raw_body != body.encode("utf-8"):
            update["body_b64"] = base64.b64encode(raw_body).decode("ascii")
        with self._resource_updates_lock:
            self._resource_updates[key] = update
        return dict(response, body=body, raw_body=raw_body)

    def _write_resource_cache(self, resources):
        _catalog_path, _metadata_path, resources_path = self._cache_paths()
        self._atomic_write(resources_path, {
            "schema": "ming.store.spark-resources.v1",
            "resources": resources, "origin": self.base_url,
        })

    def _verify_inrelease(self, inrelease):
        if self.release_verifier is not None:
            return bool(self.release_verifier(inrelease, self.keyring_path))
        try:
            key_info = self.keyring_path.lstat()
        except OSError as exc:
            raise ProviderUnavailable("星火仓库公钥缺失，暂不能安装。") from exc
        if (stat.S_ISLNK(key_info.st_mode) or not stat.S_ISREG(key_info.st_mode)
                or not shutil.which("gpgv")):
            raise ProviderUnavailable("星火仓库公钥或 gpgv 缺失，暂不能安装。")
        with tempfile.TemporaryDirectory(prefix="ming-spark-release-") as directory:
            path = pathlib.Path(directory) / "InRelease"
            path.write_text(inrelease, encoding="utf-8")
            try:
                result = subprocess.run(
                    ["gpgv", "--status-fd=1", "--keyring", str(self.keyring_path), str(path)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=20, check=False, shell=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise ProviderUnavailable("星火仓库签名校验组件不可用。") from exc
        if result.returncode != 0:
            return False
        expected = SPARK_KEY_FINGERPRINT.casefold()
        for line in str(result.stdout or "").splitlines():
            fields = line.strip().split()
            if len(fields) < 10 or fields[:2] != ["[GNUPG:]", "VALIDSIG"]:
                continue
            signing_fingerprint = fields[2].casefold()
            primary_fingerprint = fields[11].casefold() if len(fields) > 11 else ""
            if (re.fullmatch(r"[0-9a-f]{40}", signing_fingerprint)
                    and (signing_fingerprint == expected or primary_fingerprint == expected)):
                return True
        return False

    @staticmethod
    def _safe_index_filename(filename):
        """Return a canonical relative repository path or ``None``.

        Debian's ``Filename`` comes from a signed index, but the index still
        must not be permitted to encode traversal, absolute paths or empty
        components before it is used to derive a download URL.
        """
        value = str(filename or "")
        if not value or "\\" in value or "\x00" in value:
            return None
        parts = value.split("/")
        if parts[:1] == ["."]:
            parts = parts[1:]
        if (not parts or any(part in {"", ".", ".."} for part in parts)
                or pathlib.PurePosixPath(parts[-1]).suffix.lower() != ".deb"):
            return None
        return "/".join(parts)

    @staticmethod
    def _record_index(records):
        index = {}
        for record in records:
            package = str(record.get("Package") or "").strip().lower()
            if not SAFE_PACKAGE.fullmatch(package):
                continue
            architecture = str(record.get("Architecture") or "").strip().lower()
            if architecture not in {"amd64", "all"}:
                continue
            filename = SparkPublicProvider._safe_index_filename(record.get("Filename"))
            digest = str(record.get("SHA256") or "").strip().lower()
            if not SHA256.fullmatch(digest) or not filename:
                continue
            index.setdefault(package, []).append({
                "package": package,
                "architecture": architecture,
                "version": str(record.get("Version") or "").strip(),
                "filename": filename,
                "sha256": digest,
                "sha512": str(record.get("SHA512") or "").strip().lower(),
                "size": int(record["Size"]) if re.fullmatch(r"[0-9]{1,12}", record.get("Size", "")) else None,
                "depends": str(record.get("Depends") or "").strip(),
                "pre_depends": str(record.get("Pre-Depends") or "").strip(),
            })
        return index

    def _map_item(self, raw, category, package_index, index_digest):
        if not isinstance(raw, dict):
            return None
        name = str(raw.get("Name", raw.get("name", ""))).strip()
        package = str(raw.get("Pkgname", raw.get("pkgname", ""))).strip().lower()
        version = str(raw.get("Version", raw.get("version", ""))).strip()
        filename = self._safe_filename(raw.get("Filename", raw.get("filename", "")))
        app_id = "spark-" + re.sub(r"[^a-z0-9._-]", "-", package).strip("-")
        if not SAFE_PACKAGE.fullmatch(package) or not SAFE_ID.fullmatch(app_id):
            return None
        tags = self._tags(raw)
        install_method = "spark-wine-deb" if any(
            "wine" in tag or tag.startswith("dwine") for tag in tags
        ) else "spark-deb"
        item = {
            "app_id": app_id,
            "name": name or package,
            "summary": str(raw.get("More", raw.get("more", ""))).strip()[:1000],
            "package_name": package,
            "version": version,
            "architectures": ["amd64"],
            "install_method": install_method,
            "dependencies": [],
            "dependency_names": [],
            "license": "星火条目未声明许可证，请查看来源说明",
            "categories": [category],
            "spark_tags": list(tags),
            "spark_category": category,
            "desktop_ids": [],
            "identity": {
                "type": "spark-inrelease-sha256", "inrelease_sha256": index_digest,
            },
            "enabled": False,
            "protected": False,
            "source_id": self.source_id,
            "website": self._safe_https(raw.get("Website", raw.get("website", ""))),
            "icon_url": self._safe_https(raw.get("icons", raw.get("Icons", ""))),
            "metadata_url": self.base_url + "/store/" + category + "/" + package + "/app.json",
        }
        if filename is None:
            item["disabled_reason"] = "星火条目文件路径不安全。"
            return item
        candidates = package_index.get(package, [])
        match = next((record for record in candidates if record["version"] == version), None)
        expected_path = "%s/%s/%s" % (category, package, filename)
        if match is None or match["filename"] != expected_path:
            item["disabled_reason"] = "星火条目未匹配签名索引，暂不可安装。"
            return item
        item["identity"].update({
            "sha256": match["sha256"], "sha512": match["sha512"],
            "architecture": match["architecture"],
        })
        item["architectures"] = [match["architecture"]]
        dependencies = [part.strip() for part in match["depends"].split(",") if part.strip()]
        pre_depends = [part.strip() for part in match["pre_depends"].split(",") if part.strip()]
        item["dependencies"] = dependencies
        item["pre_dependencies"] = pre_depends
        item["dependency_names"] = [
            part.split("(", 1)[0].strip().split(":", 1)[0].strip()
            for part in dependencies + pre_depends
        ]
        item["download_url"] = self.base_url + "/store/%s/%s/%s" % (category, package, filename)
        item["resolved_version"] = version
        item["resolved_architecture"] = match["architecture"]
        item["artifact_filename"] = filename
        item["download_size"] = match["size"]
        item["sha256"] = match["sha256"]
        if install_method == "spark-wine-deb":
            item["compatibility_state"] = "toolbox_required"
            item["compatibility_reason"] = (
                "星火 Wine 软件需要 Ming 工具箱的兼容声明和独立前缀，"
                "不能通过普通 APT 安装。"
            )
            item["disabled_reason"] = "该星火 Wine 软件需要兼容声明/工具箱，不能通过普通 APT 安装。"
            item["enabled"] = False
        elif legacy_runtime_package(package) or any(
                legacy_runtime_package(atom.split("(", 1)[0].split(":", 1)[0])
                for group in dependencies + pre_depends for atom in group.split("|")):
            item["disabled_reason"] = "依赖已退役的兼容运行时，当前仅供浏览。"
        elif not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+~ -]{0,127}\.deb", filename):
            item["disabled_reason"] = "软件包文件名不符合安装要求。"
        else:
            item["enabled"] = True
        return item

    def _remote_refresh(self):
        # Never combine indexes from out-of-sync mirrors or reuse a different
        # server's ETag. A fallback has to pass the complete verification again.
        origins = (SPARK_BASE_URL, SPARK_MIRROR_URL) if self.mirrored else (self.base_url,)
        deadline = time.monotonic() + self.refresh_timeout
        for number, origin in enumerate(origins):
            self.base_url = origin
            try:
                return self._refresh_origin(deadline - (self.refresh_timeout * .45
                                                        if len(origins) > 1 and not number else 0))
            except (DownloadRejected, DownloadFailed, IntegrityError, InvalidCatalog,
                    ProviderUnavailable, OSError, ValueError):
                if number == len(origins) - 1:
                    raise
            finally:
                self._resource_snapshot = {}

    def _verified_packages(self, inrelease, deadline):
        # The public CDN sometimes serves a newer plain index than its signed
        # release. Prefer the smaller compressed representation when available.
        formats = ("Packages.xz", "Packages") if self.mirrored else ("Packages", "Packages.xz")
        last_error = None
        for filename in formats:
            try:
                advertised = parse_spark_inrelease(inrelease, filename)
            except InvalidCatalog as exc:
                last_error = last_error or exc
                continue
            try:
                response = self._fetch_resource("store/" + filename, deadline=deadline)
                raw = response["raw_body"]
                if hashlib.sha256(raw).hexdigest() != advertised:
                    raise IntegrityError("星火 %s 索引 SHA256 与 InRelease 不一致。" % filename)
                if filename.endswith(".xz"):
                    stream = lzma.LZMADecompressor(format=lzma.FORMAT_XZ)
                    raw = stream.decompress(raw, max_length=self.max_response_bytes + 1)
                    if len(raw) > self.max_response_bytes or not stream.eof or stream.unused_data:
                        raise IntegrityError("星火 Packages.xz 解压结果超过安全限制。")
                return advertised, raw.decode("utf-8", errors="replace")
            except (IntegrityError, DownloadFailed, OSError, ProviderUnavailable) as exc:
                last_error = exc
            except lzma.LZMAError:
                last_error = IntegrityError("星火 Packages.xz 解压失败。")
        raise last_error

    def _refresh_origin(self, deadline):
        try:
            self._resource_snapshot = self._load_resource_cache(required=False)
        except IntegrityError:
            # Recover by making unconditional requests. A 304 without a valid
            # cache will still fail, and stale display data remains read-only.
            self._resource_snapshot = {}
        policy = self._load_policy()
        policy_enabled = bool(policy.get("installation_enabled"))
        self._resource_updates = {}
        self.cache_warning = ""
        advertised = ""
        release_timestamp = None
        package_index = {}
        if policy_enabled:
            inrelease = self._fetch_resource("store/InRelease", deadline=deadline)["body"]
            if not self._verify_inrelease(inrelease):
                raise ProviderUnavailable("星火仓库 InRelease 签名验证失败。")
            release_timestamp = parse_spark_release_date(inrelease)
            now = float(self.clock())
            if release_timestamp > now + 5 * 60:
                raise InvalidCatalog("星火仓库 InRelease Date 来自未来，已拒绝。")
            if release_timestamp < now - self.cache_ttl:
                raise InvalidCatalog("星火仓库 InRelease 已明显过期，已拒绝。")
            _catalog_path, metadata_path, _resources_path = self._cache_paths()
            try:
                previous = json.loads(metadata_path.read_text(encoding="utf-8"))
                previous_date = float(previous.get("release_timestamp"))
            except (OSError, ValueError, TypeError, AttributeError):
                previous_date = None
            if previous_date is not None and release_timestamp < previous_date:
                raise IntegrityError("星火仓库 InRelease Date 回退，已拒绝重放。")
            advertised, packages = self._verified_packages(inrelease, deadline)
            package_index = self._record_index(parse_spark_packages(packages))
        # Category JSON documents are independent presentation resources. Fetch
        # them with a small bounded pool so a slow category cannot make the
        # store appear frozen for minutes, while preserving deterministic merge
        # order and the same per-resource integrity checks.
        category_responses = {}
        worker_count = min(SPARK_CATEGORY_WORKERS, max(1, len(self.categories)))
        # Do not use an executor context manager here.  Its implicit
        # ``shutdown(wait=True)`` turns a bounded refresh into an unbounded UI
        # stall when an adapter gets stuck after the deadline.  Explicitly
        # cancel pending work and return immediately; the normal fetch path is
        # already bounded and any late worker is harmlessly discarded.
        pool = ThreadPoolExecutor(
            max_workers=worker_count, thread_name_prefix="ming-spark-category"
        )
        futures = {}
        try:
            futures = {
                category: pool.submit(
                    self._fetch_resource, "store/%s/applist.json" % category,
                    deadline,
                )
                for category in self.categories
            }
            for category in self.categories:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DownloadFailed("星火目录刷新超时。")
                try:
                    category_responses[category] = futures[category].result(
                        timeout=remaining
                    )
                except FutureTimeoutError as exc:
                    raise DownloadFailed("星火目录刷新超时。") from exc
        finally:
            for future in futures.values():
                future.cancel()
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except TypeError:  # Python < 3.9 compatibility
                pool.shutdown(wait=False)

        items = []
        seen = set()
        for category in self.categories:
            response = category_responses[category]
            try:
                raw_items = json.loads(response["body"])
            except (TypeError, ValueError) as exc:
                raise InvalidCatalog("星火分类目录 JSON 无效：%s" % category) from exc
            if not isinstance(raw_items, list):
                raise InvalidCatalog("星火分类目录必须是数组：%s" % category)
            for raw in raw_items:
                item = self._map_item(raw, category, package_index, advertised)
                if item is None or item["package_name"] in seen:
                    continue
                if not policy_enabled:
                    item["enabled"] = False
                    item["disabled_reason"] = str(
                        policy.get("installation_disabled_reason")
                        or "星火公开目录当前仅供浏览，不能安装。"
                    )
                seen.add(item["package_name"])
                items.append(item)
        catalog_path, metadata_path, _resources_path = self._cache_paths()
        self._atomic_write(catalog_path, items)
        self._atomic_write(metadata_path, {
            "schema": "ming.store.spark-cache.v1",
            "state": "ready" if policy_enabled else "browse-only",
            "timestamp": int(self.clock()),
            "inrelease_sha256": advertised,
            "release_timestamp": release_timestamp,
            "policy_enabled": policy_enabled,
            "catalog_sha256": self._json_digest(items),
        })
        self._write_resource_cache(self._resource_updates)
        self.index_digest = advertised
        self.release_date = release_timestamp
        self.catalog_state = "ready" if policy_enabled else "browse-only"
        self.cache_trusted = policy_enabled
        self.last_error = ""
        self._items = items
        return copy.deepcopy(items)

    def _load_cache(self):
        self._ensure_cache_root(create=False)
        catalog_path, metadata_path, _resources_path = self._cache_paths()
        for path in (catalog_path, metadata_path):
            try:
                info = path.lstat()
            except FileNotFoundError as exc:
                raise ProviderUnavailable("没有可用的星火目录缓存。") from exc
            except OSError as exc:
                raise ProviderUnavailable("无法检查星火目录缓存。") from exc
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise ProviderUnavailable("星火缓存路径不得是符号链接或特殊文件。")
            if os.name == "posix" and stat.S_IMODE(info.st_mode) & 0o077:
                raise ProviderUnavailable("星火目录缓存权限过宽。")
        try:
            items = json.loads(catalog_path.read_text(encoding="utf-8"))
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ProviderUnavailable("没有可用的星火目录缓存。") from exc
        if not isinstance(items, list) or not isinstance(metadata, dict):
            raise ProviderUnavailable("星火目录缓存格式无效。")
        if metadata.get("schema") != "ming.store.spark-cache.v1":
            raise ProviderUnavailable("星火目录缓存 schema 无效。")
        catalog_digest = str(metadata.get("catalog_sha256") or "").lower()
        if (not SHA256.fullmatch(catalog_digest)
                or self._json_digest(items) != catalog_digest):
            raise ProviderUnavailable("星火展示目录缓存校验失败。")
        checked_items = []
        for raw in items:
            if not isinstance(raw, dict):
                raise ProviderUnavailable("星火展示目录缓存格式无效。")
            item = dict(raw, source_id=self.source_id)
            item["enabled"] = False
            item["disabled_reason"] = "正在使用缓存目录，仅供浏览；安装前必须联网重新验签。"
            checked_items.append(item)
        self.index_digest = str(metadata.get("inrelease_sha256") or "")
        try:
            self.release_date = float(metadata.get("release_timestamp"))
        except (TypeError, ValueError):
            self.release_date = None
        if self.release_date is not None:
            age = max(0.0, float(self.clock()) - self.release_date)
            if age > self.cache_ttl:
                raise ProviderUnavailable("星火目录缓存已超过 30 天，必须联网重新验证。")
            if age >= 60:
                days = age / (24 * 60 * 60)
                self.cache_warning = (
                    "正在使用缓存目录（签名索引距发布时间约 %.1f 天），"
                    "仅供浏览；联网后才能安装。" % (days / 1.0)
                )
            else:
                self.cache_warning = "正在使用缓存目录，仅供浏览；联网后才能安装。"
        else:
            self.cache_warning = "正在使用缓存目录，无法确认签名索引时间；仅供浏览。"
        # Publish the cache only after every freshness and integrity check has
        # passed; an expired cache must not remain searchable in memory.
        self._items = checked_items
        self.cache_trusted = False
        return copy.deepcopy(self._items)

    def refresh_catalog(self):
        # A failed refresh must not leave a previously published catalog
        # searchable while its freshness state is being re-evaluated.
        self._items = []
        self.cache_trusted = False
        self.catalog_state = "unavailable"
        self.cache_warning = ""
        try:
            return self._remote_refresh()
        except (DownloadRejected, DownloadFailed, IntegrityError, InvalidCatalog,
                ProviderUnavailable, OSError, ValueError) as error:
            self.last_error = str(error)
            try:
                cached = self._load_cache()
            except ProviderUnavailable as cache_error:
                self.catalog_state = "unavailable"
                raise ProviderUnavailable(
                    "星火目录刷新失败，且没有可用缓存：%s（缓存状态：%s）"
                    % (error, cache_error)
                ) from error
            self.catalog_state = "stale"
            return cached

    def _ensure_loaded(self):
        if not self._items:
            try:
                self._load_cache()
            except ProviderUnavailable:
                return

    def search(self, query, *, predicate=None):
        self._ensure_loaded()
        needle = str(query or "").casefold().strip()
        return [
            copy.deepcopy(item) for item in self._items
            if (predicate is None or predicate(item))
            and (not needle or needle in " ".join((
                str(item.get("name", "")), str(item.get("package_name", "")),
                str(item.get("summary", "")), " ".join(item.get("spark_tags", [])),
            )).casefold())
        ]

    def get(self, app_id):
        self._ensure_loaded()
        for item in self._items:
            if item.get("app_id") == app_id:
                return copy.deepcopy(item)
        raise KeyError(app_id)

    def resolve(self, app_id):
        if not self.cache_trusted or self.catalog_state != "ready":
            raise ProviderUnavailable("星火目录需要联网刷新并重新验证签名后才能安装。")
        item = self.get(app_id)
        if not item.get("enabled"):
            raise ProviderUnavailable(str(item.get(
                "disabled_reason", "星火条目尚未通过签名索引验证。")))
        return item

    def installed_state(self, app_id):
        item = self.get(app_id)
        rc, output, _error = _default_runner((
            "dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Version}\t${Architecture}",
            item["package_name"],
        ), timeout=15)
        return _installed_deb_state(rc, output)


class DebianAptProvider(CatalogProvider):
    def __init__(self, catalog_root=None, runner=None, appstream_paths=None):
        super().__init__("debian-apt", catalog_root=catalog_root)
        self.runner = runner or _default_runner
        self.appstream_paths = self._resolve_appstream_paths(appstream_paths)

    def _validate_item(self, raw):
        item = super()._validate_item(raw)
        if "firmware-b43-installer" in (item["app_id"], item["package_name"]):
            # Debian's reviewed postinst downloads firmware separately and
            # verifies its fixed SHA512 before extraction. Never generalize
            # this exception to arbitrary contrib or proprietary packages.
            if not (item["app_id"] == item["package_name"] == "firmware-b43-installer"
                    and item.get("origin") == "debian-contrib" and item.get("source_package") == "b43-fwcutter"
                    and item["version"] == B43_INSTALLER_VERSION and item["architectures"] == ["amd64"]
                    and item.get("desktop_ids") == [] and item["install_method"] == "apt"
                    and item["identity"] == {"type": "apt-repository-signature", "required": True}):
                raise InvalidCatalog("Broadcom 固件安装器仅允许固定版本的 Debian contrib 签名渠道。")
        elif ("steam-installer" in (item["app_id"], item["package_name"])
                or item.get("origin") == "debian-contrib"):
            # A single audited contrib channel, not a general allow-list for
            # proprietary or third-party packages. Keep the versioned legacy
            # catalog intact; normalize only its exact known Steam identity.
            source_identity = (item.get("origin"), item.get("source_package"))
            if not (item["app_id"] == item["package_name"] == "steam-installer"
                    and source_identity in ((None, None), ("debian-contrib", "steam-installer"))
                    and item["architectures"] == ["amd64"] and item.get("desktop_ids") == ["steam.desktop"]
                    and item["version"] == "candidate" and item["install_method"] == "apt"
                    and item["identity"] == {"type": "apt-repository-signature", "required": True}):
                raise InvalidCatalog("Steam 安装器仅允许经审核的 Debian contrib 签名渠道。")
            item.update(origin="debian-contrib", source_package="steam-installer",
                        summary="Steam 游戏平台的 Debian 安装器；首次打开需联网下载 Steam 客户端。",
                        installation_note="仅接受 Debian 官方签名 contrib 的 Steam 安装器。需要 32 位（i386）运行库，系统不会静默添加其他架构；首次启动需要联网下载客户端并按 Valve 许可使用。安装器不代表游戏已经适配或能够运行。")
        if item["app_id"] == item["package_name"] == "blender":
            # Blender was already present in Debian's dynamic AppStream. Do
            # not manufacture an untested release-catalog entry or count a
            # second brand. Retain a real dynamic row, strictly bind its
            # candidate to the corresponding signed Debian main source.
            item.update(name="Blender", origin="debian-main", source_package="blender",
                        summary="三维建模、动画制作、渲染与视频编辑。", categories=["设计"],
                        installation_note="仅接受 Debian 官方 main 签名仓库中匹配的软件包。本机 OpenGL 与 GPU、渲染性能需另行验证；首次安装可能需要较多空间。")
            if (item.get("desktop_ids") != ["blender.desktop"] or item["version"] != "candidate"
                    or item["architectures"] != ["amd64"] or item["install_method"] != "apt"
                    or item["identity"] != {"type": "apt-repository-signature", "required": True}):
                item["enabled"] = False
                item["disabled_reason"] = "Blender 桌面启动器或软件包身份与已核实的 Debian 条目不一致。"
        return item

    @staticmethod
    def _resolve_appstream_paths(paths):
        if paths is not None:
            return tuple(pathlib.Path(path) for path in paths)
        resolved = []
        for pattern in DEFAULT_APPSTREAM_PATHS:
            resolved.extend(sorted(pathlib.Path("/").glob(pattern.lstrip("/"))))
        return tuple(dict.fromkeys(resolved))

    @staticmethod
    def _read_appstream(path):
        try:
            if path.suffix == ".gz":
                with gzip.open(path, "rt", encoding="utf-8") as stream:
                    return stream.read()
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return ""

    @staticmethod
    def _dep11_rows(path):
        # Parse the decompression stream in bounded chunks, avoiding a
        # second full Unicode copy in the Store process on small machines.
        try:
            reader = gzip.open if path.suffix.casefold() == ".gz" else open
            with reader(path, "rt", encoding="utf-8") as stream:
                return parse_dep11_yaml(stream)
        except (OSError, EOFError, UnicodeError):
            return []

    def refresh_catalog(self):
        curated = super().refresh_catalog()
        merged = {item["package_name"]: item for item in curated}
        for path in self.appstream_paths:
            if path.name.casefold().endswith((".yml", ".yaml", ".yml.gz", ".yaml.gz")):
                rows = self._dep11_rows(path)
            else:
                rows = parse_appstream_xml(self._read_appstream(path))
            for raw in rows:
                if raw["package_name"] in merged:
                    continue
                item = self._validate_item(raw)
                item["source_id"] = self.source_id
                merged[item["package_name"]] = item
        self._items = list(merged.values())
        return copy.deepcopy(self._items)

    def _ensure_loaded(self):
        if not self._items:
            self.refresh_catalog()

    def preview(self, app_id):
        return self.install_plan(app_id)[1]

    def install_plan(self, app_id):
        """Use APT's solver in simulation mode. Never parse shell commands or URLs."""
        target = self.resolve(app_id)["apt_target"]
        rc, output, error = self.runner(["apt-get", "-s", "--no-remove",
                                         "--no-install-recommends", "install", target], timeout=12)
        if rc or re.search(r"^Remv ", output, re.M):
            if app_id == "steam-installer" and "steam-libs-i386" in (output or "") + (error or ""):
                return False, "当前缺少 Steam 所需的 32 位运行库。请核对软件源与架构支持，系统不会自动添加其他架构。"
            return False, "目前无法在保留其他软件的情况下完成依赖检查。请检查软件源和依赖。"
        targets = []
        for name, version in re.findall(r"^Inst (\S+)(?: \[[^\]]+\])? \((\S+)", output, re.M):
            if re.fullmatch(r"[a-z0-9+.-]+(?::[a-z0-9-]+)?", name) and re.fullmatch(r"[0-9A-Za-z.+:~-]+", version):
                targets.append(name + "=" + version)
        if not targets:
            return False, "安装计划为空，请刷新安装状态。"
        if len(targets) > 400:
            return True, "需要处理 %d 个软件包，暂时无法估算空间。" % len(targets)
        count = len(targets)
        dependencies = [entry.split("=")[0] for entry in targets if entry != target]
        parts = ["需处理 %d 个包" % count]
        if dependencies:
            parts.append("包括 " + "、".join(dependencies[:4]) + (" 等" if len(dependencies) > 4 else ""))
        rc, metadata, _ = self.runner(["apt-cache", "show", *targets], timeout=12)
        if not rc:
            sizes = re.findall(r"^Size: (\d+)$", metadata, re.M)
            installed = re.findall(r"^Installed-Size: (\d+)$", metadata, re.M)
            if len(sizes) == count and len(installed) == count:
                archive = sum(map(int, sizes))
                expanded = 1024 * sum(map(int, installed))
                parts.append("包大小 %.1f MiB，展开后约 %.1f MiB" %
                             (archive / 1024**2, expanded / 1024**2))
                if archive + expanded + 64 * 1024**2 > min(
                        shutil.disk_usage("/").free, shutil.disk_usage("/var").free):
                    parts.append("可用空间不足，请清理后重新检查")
                    return False, " · ".join(parts)
        return True, " · ".join(parts)

    @staticmethod
    def _policies(output):
        """Ignore dpkg-only records, which APT reports as installed candidates."""
        result = {}
        package = candidate = None
        selected = False
        for line in output.splitlines():
            if line and not line[0].isspace() and line.endswith(":"):
                package = line.split(":", 1)[0]
                candidate = None
                selected = False
            elif package and line.strip().startswith("Candidate:"):
                candidate = line.split(":", 1)[1].strip()
            elif candidate:
                version = re.fullmatch(r"(?:\*\*\* )?(\S+)\s+-?\d+", line.strip())
                if version:
                    selected = version[1] == candidate
                elif selected:
                    origin = re.match(r"\s*-?\d+\s+(\S+)", line)
                    if origin and not origin[1].startswith("/"):
                        result.setdefault(package, {"version": candidate, "origins": []})["origins"].append(origin[1])
        return result

    @staticmethod
    def _accept_candidate(item, candidate):
        if not candidate or not candidate.get("origins"):
            return False
        if item.get("origin") == "ming-local":
            return all(re.fullmatch(r"file:/+usr/share/ming-os/packages/*", source)
                       for source in candidate["origins"])
        return True

    @staticmethod
    def _debian_main_cache():
        """Read APT's authenticated metadata, without opening a network connection."""
        try:
            import apt
            return apt.Cache()
        except (ImportError, OSError, RuntimeError):
            return None

    @staticmethod
    def _debian_archive_candidate(item, version, cache, component):
        """Curated Debian archive channels must resolve to an authenticated source.

        A version string alone is insufficient: APT can report a local-only
        installed version or the same version from a different archive.
        """
        try:
            candidate = cache[item["package_name"]].candidate
            if (not candidate or candidate.version != version
                    or candidate.source_name != item["source_package"]
                    or not SHA256.fullmatch(candidate.record["SHA256"])):
                return False
            origins = [origin for origin in candidate.origins if origin.archive != "now"]
            return bool(origins) and all(
                origin.trusted is True and origin.origin == "Debian"
                and origin.label in {"Debian", "Debian-Security"}
                and origin.codename in {"trixie", "trixie-updates", "trixie-security"}
                and origin.component == component
                for origin in origins
            )
        except (AttributeError, KeyError, TypeError, OSError, RuntimeError):
            return False

    @staticmethod
    def _debian_main_candidate(item, version, cache):
        return DebianAptProvider._debian_archive_candidate(item, version, cache, "main")

    @staticmethod
    def _debian_contrib_candidate(item, version, cache):
        if item.get("app_id") == item.get("package_name") == "firmware-b43-installer":
            if (item.get("origin") != "debian-contrib" or item.get("source_package") != "b43-fwcutter"
                    or item.get("version") != B43_INSTALLER_VERSION or version != B43_INSTALLER_VERSION):
                return False
            for package, arch, digest in B43_FIRMWARE_PACKAGES:
                try:
                    candidate = cache[package].candidate
                    if candidate.architecture != arch or candidate.record["SHA256"] != digest:
                        return False
                except (AttributeError, KeyError, TypeError, OSError, RuntimeError):
                    return False
                if not DebianAptProvider._debian_archive_candidate(
                        {"package_name": package, "source_package": "b43-fwcutter"}, version, cache, "contrib"):
                    return False
            return True
        if not (item.get("app_id") == item.get("package_name") == item.get("source_package") == "steam-installer"
                and item.get("origin") == "debian-contrib"):
            return False
        return DebianAptProvider._debian_archive_candidate(item, version, cache, "contrib")

    def trusted_debian_main_versions(self, items):
        """Reuse one read-only APT cache for a catalog or updates-list refresh.

        The privileged transaction always opens a fresh cache independently
        and compares its candidate to current APT policy before installing.
        """
        return self._trusted_debian_archive_versions(items, {"debian-main": self._debian_main_candidate})

    def trusted_debian_contrib_versions(self, items):
        return self._trusted_debian_archive_versions(items, {"debian-contrib": self._debian_contrib_candidate})

    def trusted_debian_archive_versions(self, items):
        return self._trusted_debian_archive_versions(items, {
            "debian-main": self._debian_main_candidate,
            "debian-contrib": self._debian_contrib_candidate,
        })

    def _trusted_debian_archive_versions(self, items, accept_by_origin):
        entries = [item for item in items if item.get("origin") in accept_by_origin]
        if not entries:
            return {}
        cache = self._debian_main_cache()
        if cache is None:
            return {}
        try:
            versions = {}
            for item in entries:
                try:
                    candidate = cache[item["package_name"]].candidate
                except (AttributeError, KeyError, TypeError, OSError, RuntimeError):
                    continue
                if candidate and accept_by_origin[item["origin"]](item, candidate.version, cache):
                    versions[item["app_id"]] = candidate.version
            return versions
        finally:
            cache.close()

    def availability(self, items):
        """One policy query per batch. Never use AppStream as install evidence."""
        packages = [item["package_name"] for item in items]
        policies = {}
        for start in range(0, len(packages), 600):
            rc, output, _ = self.runner(["apt-cache", "policy", *packages[start:start + 600]], timeout=15)
            if not rc:
                policies.update(self._policies(output))
        trusted_versions = self.trusted_debian_archive_versions(items)
        for item in items:
            policy = policies.get(item["package_name"])
            if not self._accept_candidate(item, policy):
                item["enabled"] = False
                item["disabled_reason"] = ("镜像内置仓库缺少对应版本，请检查软件源。"
                                           if item.get("origin") == "ming-local" else
                                           "APT 索引中没有可获取的版本，请检查镜像并刷新索引。")
            elif (item.get("origin") == "debian-main"
                  and trusted_versions.get(item["app_id"]) != policy["version"]):
                item["enabled"] = False
                item["disabled_reason"] = "当前候选未通过 Debian main 仓库、签名索引或软件包身份检查。"
            elif (item.get("origin") == "debian-contrib"
                  and trusted_versions.get(item["app_id"]) != policy["version"]):
                item["enabled"] = False
                item["disabled_reason"] = "该安装器未通过固定 Debian contrib 仓库、签名索引或软件包身份检查。"
            else:
                item["resolved_version"] = policy["version"]
                item["repository"] = {
                    "ming-local": "Ming 镜像内置",
                    "debian-main": "Debian 官方 main",
                    "debian-contrib": "Debian 官方 contrib",
                }.get(item.get("origin"), "系统 APT")

    def resolve(self, app_id):
        item = super().resolve(app_id)
        package = item["package_name"]
        rc, output, error = self.runner(["apt-cache", "policy", package], timeout=15)
        match = re.search(r"^\s*Candidate:\s*(\S+)\s*$", output or "", re.MULTILINE)
        if rc != 0 or not match or match.group(1) in ("(none)", "none"):
            raise ProviderUnavailable("APT 仓库中没有可安装版本。")
        version = match.group(1)
        if (item.get("origin") == "debian-main"
                and self.trusted_debian_main_versions([item]).get(app_id) != version):
            raise ProviderUnavailable("当前候选未通过 Debian main 仓库、签名索引或软件包身份检查。")
        if (item.get("origin") == "debian-contrib"
                and self.trusted_debian_contrib_versions([item]).get(app_id) != version):
            raise ProviderUnavailable("该安装器未通过固定 Debian contrib 仓库、签名索引或软件包身份检查。")
        if item.get("origin") == "ming-local" or "Version table:" in output:
            policy = self._policies(output).get(package)
            if not self._accept_candidate(item, policy):
                raise ProviderUnavailable("该版本没有匹配的软件仓库，请检查镜像并刷新索引。")
        rc, output, error = self.runner(["dpkg", "--print-architecture"], timeout=15)
        architecture = (output or "").strip()
        if rc != 0 or architecture not in item["architectures"]:
            raise ProviderUnavailable("当前系统架构不受该软件支持。")
        item["resolved_version"] = version
        item["resolved_architecture"] = architecture
        item["apt_target"] = "%s=%s" % (package, version)
        return item

    def installed_state(self, app_id):
        item = self.get(app_id)
        rc, output, error = self.runner(
            ["dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Version}\t${Architecture}", item["package_name"]],
            timeout=15,
        )
        return _installed_deb_state(rc, output)


class MemoryProvider(Provider):
    """Small in-memory adapter useful for merging cached or signed catalogs."""

    def __init__(self, source_id, items):
        if source_id not in ALLOWED_PROVIDERS:
            raise ValueError("不受支持的软件来源。")
        self.source_id = source_id
        self.items = [dict(item, source_id=source_id) for item in items]

    def refresh_catalog(self):
        return copy.deepcopy(self.items)

    def search(self, query):
        needle = str(query or "").casefold()
        return [
            copy.deepcopy(item) for item in self.items
            if not needle or needle in (str(item.get("name", "")) + " " + str(item.get("package_name", ""))).casefold()
        ]

    def get(self, app_id):
        for item in self.items:
            if item.get("app_id") == app_id:
                return copy.deepcopy(item)
        raise KeyError(app_id)

    def resolve(self, app_id):
        item = self.get(app_id)
        if not item.get("enabled"):
            raise ProviderUnavailable("软件条目当前不可用。")
        return item

    def installed_state(self, app_id):
        self.get(app_id)
        return {"installed": False, "version": None, "architecture": None}


class ProviderRegistry:
    def __init__(self, providers=None):
        providers = providers or {
            "ming-official": MingOfficialProvider(),
            "debian-apt": DebianAptProvider(),
            "vendor-official": VendorOfficialProvider(),
            "wine-official": WineOfficialProvider(),
            "spark-public": SparkPublicProvider(),
        }
        for source_id, provider in providers.items():
            if source_id not in ALLOWED_PROVIDERS:
                raise ValueError("不允许注册的软件来源：%s" % source_id)
            if getattr(provider, "source_id", source_id) != source_id:
                raise ValueError("Provider 身份不匹配。")
        self.providers = dict(providers)

    def get(self, source_id):
        try:
            return self.providers[source_id]
        except KeyError as exc:
            raise ProviderUnavailable("软件来源不可用。") from exc


class StoreCatalog:
    def __init__(self, registry=None):
        self.registry = registry or ProviderRegistry()

    def search(self, query, source_id=None):
        source_ids = [source_id] if source_id else list(self.registry.providers)
        result = []
        positions = {}
        for current in source_ids:
            provider = self.registry.get(current)
            try:
                items = provider.search(query)
            except StoreError:
                continue
            for item in items:
                identity = item.get("package_name") or item.get("app_id")
                if identity in positions:
                    continue
                positions[identity] = len(result)
                result.append(item)
        return result

    def get(self, source_id, app_id):
        return self.registry.get(source_id).get(app_id)

    def installed_state(self, source_id, app_id):
        return self.registry.get(source_id).installed_state(app_id)


class StoreTransactionRequest:
    FIELDS = {
        "schema", "request_id", "uid", "action", "provider", "app_id",
        "expected_version", "created_at",
    }

    def __init__(self, payload):
        self.schema = payload["schema"]
        self.request_id = payload["request_id"]
        self.uid = payload["uid"]
        self.action = payload["action"]
        self.provider = payload["provider"]
        self.app_id = payload["app_id"]
        self.expected_version = payload["expected_version"]
        self.created_at = payload["created_at"]

    @classmethod
    def from_dict(cls, payload):
        if not isinstance(payload, dict) or set(payload) != cls.FIELDS:
            raise InvalidTransaction("安装请求字段不完整或包含未授权字段。")
        if payload.get("schema") != TRANSACTION_SCHEMA:
            raise InvalidTransaction("安装请求 schema 不受支持。")
        if not REQUEST_ID.fullmatch(str(payload.get("request_id", ""))):
            raise InvalidTransaction("request_id 无效。")
        if not isinstance(payload.get("uid"), int) or payload["uid"] < 0:
            raise InvalidTransaction("uid 无效。")
        if payload.get("action") not in ALLOWED_ACTIONS:
            raise InvalidTransaction("安装操作不在白名单内。")
        if payload.get("provider") not in ALLOWED_PROVIDERS:
            raise InvalidTransaction("软件来源不受信任。")
        if not SAFE_ID.fullmatch(str(payload.get("app_id", ""))):
            raise InvalidTransaction("app_id 无效。")
        expected = payload.get("expected_version")
        if expected is not None and (
            not isinstance(expected, str) or len(expected) > 128
            or any(character in expected for character in "\r\n\0;|&`$<>")
        ):
            raise InvalidTransaction("期望版本无效。")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", str(payload.get("created_at", ""))):
            raise InvalidTransaction("created_at 无效。")
        return cls(payload)

    def to_dict(self):
        return {field: getattr(self, field) for field in self.FIELDS}


class TransactionStateMachine:
    TRANSITIONS = {
        "created": {"resolving", "failed"},
        "resolving": {"downloading", "awaiting_authorization", "failed"},
        "downloading": {"verifying", "failed"},
        "verifying": {"awaiting_authorization", "failed"},
        "awaiting_authorization": {"installing", "failed"},
        "installing": {"readback", "failed"},
        "readback": {"refreshing", "failed"},
        "refreshing": {"succeeded", "refresh_warning", "failed"},
        "succeeded": set(),
        "refresh_warning": set(),
        "failed": set(),
    }

    def __init__(self):
        self.state = "created"

    @property
    def terminal(self):
        return self.state in ("succeeded", "refresh_warning", "failed")

    def transition(self, state):
        if state not in self.TRANSITIONS.get(self.state, set()):
            raise InvalidTransition("不允许从 %s 跳转到 %s。" % (self.state, state))
        self.state = state
        return state


_SECRET = re.compile(
    r"(?i)\b(password|passwd|token|cookie|authorization|secret|api[_-]?key)\s*[:=]\s*[^\s,;]+"
)
_HOME = re.compile(r"(?i)(?:/home/|[A-Z]:\\Users\\)[^/\\\s]+")
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_MAC = re.compile(r"(?i)(?<![0-9a-f])(?:[0-9a-f]{2}:){5}[0-9a-f]{2}(?![0-9a-f])")
_SENSITIVE_KEYS = {
    "password", "passwd", "token", "cookie", "authorization", "secret",
    "api_key", "apikey", "private_key",
}


def redact(value):
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if str(key).casefold() in _SENSITIVE_KEYS else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    if not isinstance(value, str):
        return value
    text = _SECRET.sub(lambda match: match.group(1) + "=[REDACTED]", value)
    text = _HOME.sub("/home/[REDACTED]", text)
    text = _MAC.sub("[REDACTED]", text)
    text = _IPV4.sub("[REDACTED]", text)
    return text


class TransactionJournal:
    def __init__(self, path):
        self.path = pathlib.Path(path)

    def write(self, event):
        if not isinstance(event, dict):
            raise TypeError("日志事件必须是对象。")
        payload = redact(dict(event))
        payload.setdefault("timestamp", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        parent = self.path.parent
        missing = []
        current = parent
        while True:
            try:
                parent_info = current.lstat()
            except FileNotFoundError:
                missing.append(current)
                if current.parent == current:
                    raise OSError("日志父目录路径无效。")
                current = current.parent
                continue
            except OSError as exc:
                raise OSError("日志父目录无法校验：%s" % exc) from exc
            if stat.S_ISLNK(parent_info.st_mode) or not stat.S_ISDIR(parent_info.st_mode):
                raise OSError("日志父目录不得是符号链接或普通文件。")
            if current.parent == current:
                break
            current = current.parent

        for directory in reversed(missing):
            try:
                directory.mkdir(mode=0o700)
            except FileExistsError:
                pass
            try:
                parent_info = directory.lstat()
            except OSError as exc:
                raise OSError("日志父目录无法校验：%s" % exc) from exc
            if stat.S_ISLNK(parent_info.st_mode) or not stat.S_ISDIR(parent_info.st_mode):
                raise OSError("日志父目录不得是符号链接或普通文件。")
            if os.name == "posix" and stat.S_IMODE(parent_info.st_mode) & 0o022:
                raise OSError("日志父目录权限过宽。")

        current = parent
        while True:
            try:
                parent_info = current.lstat()
            except OSError as exc:
                raise OSError("日志父目录无法校验：%s" % exc) from exc
            if stat.S_ISLNK(parent_info.st_mode) or not stat.S_ISDIR(parent_info.st_mode):
                raise OSError("日志父目录不得是符号链接或普通文件。")
            if os.name == "posix" and stat.S_IMODE(parent_info.st_mode) & 0o022:
                raise OSError("日志父目录权限过宽。")
            if current.parent == current:
                break
            current = current.parent

        try:
            existing_info = self.path.lstat()
        except FileNotFoundError:
            existing_info = None
        except OSError as exc:
            raise OSError("日志文件无法校验：%s" % exc) from exc
        if existing_info is not None:
            if stat.S_ISLNK(existing_info.st_mode) or not stat.S_ISREG(existing_info.st_mode):
                raise OSError("日志文件不得是符号链接或特殊文件。")

        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(self.path, flags, 0o600)
        except OSError as exc:
            raise OSError("日志文件无法安全打开：%s" % exc) from exc
        try:
            info = os.fstat(descriptor)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise OSError("日志文件必须是普通文件。")
            if os.name == "posix":
                getuid = getattr(os, "geteuid", None)
                if getuid is not None and info.st_uid != getuid():
                    raise OSError("日志文件所有者不可信。")
                if stat.S_IMODE(info.st_mode) & 0o077:
                    os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
                descriptor = None
                stream.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
                stream.flush()
                if hasattr(os, "fsync"):
                    os.fsync(stream.fileno())
        finally:
            if descriptor is not None:
                os.close(descriptor)


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    """Check the next hop before sending an HTTP request, including 30x chains."""
    def __init__(self, hosts):
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if (target.scheme != "https" or not target.hostname or target.username or target.password
                or (self.hosts and target.hostname not in self.hosts)):
            raise DownloadRejected("下载地址被重定向到不受信任的来源。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class SecureDownloader:
    def __init__(self, opener=None, sleeper=None, attempts=3, timeout=30,
                 chunk_size=1024 * 256, max_bytes=8 * 1024 * 1024 * 1024,
                 allowed_hosts=None, redirect_hosts=(), progress=None, reserve_bytes=0, pinned_fd=None):
        self.pinned_fd = pinned_fd
        self.progress = progress
        self.reserve_bytes = reserve_bytes
        self.sleeper = sleeper or time.sleep
        self.attempts = attempts
        self.timeout = timeout
        self.chunk_size = chunk_size
        self.max_bytes = max(1, int(max_bytes))
        self.allowed_hosts = frozenset(
            str(host).casefold() for host in (allowed_hosts or ()) if str(host).strip()
        )
        self.redirect_hosts = self.allowed_hosts.union(host.casefold() for host in redirect_hosts)
        self.opener = opener or urllib.request.build_opener(_CheckedRedirect(self.redirect_hosts)).open

    @staticmethod
    def _validate(url, expected_sha256):
        parsed = urllib.parse.urlsplit(str(url))
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise DownloadRejected("只允许无账号信息的 HTTPS 下载地址。")
        digest = str(expected_sha256 or "").lower()
        if not SHA256.fullmatch(digest):
            raise DownloadRejected("SHA256 格式无效。")
        return digest

    @staticmethod
    def _ensure_destination_parent(path):
        """Create a private destination parent without following links."""
        parent = pathlib.Path(path).parent
        missing = []
        current = parent
        while True:
            try:
                info = current.lstat()
            except FileNotFoundError:
                missing.append(current)
            except OSError as exc:
                raise DownloadRejected("下载目标父目录无法校验：%s" % exc) from exc
            else:
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                    raise DownloadRejected("下载目标父目录不得是符号链接或普通文件。")
                break
            if current.parent == current:
                raise DownloadRejected("下载目标父目录路径无效。")
            current = current.parent

        for directory in reversed(missing):
            try:
                directory.mkdir(mode=0o700)
            except FileExistsError:
                pass
            try:
                info = directory.lstat()
            except OSError as exc:
                raise DownloadRejected("下载目标父目录无法校验：%s" % exc) from exc
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise DownloadRejected("下载目标父目录不得是符号链接或普通文件。")

    def download(self, url, destination, expected_sha256, mirrors=()):
        urls = tuple(dict.fromkeys((url, *mirrors)))
        for candidate in urls:
            if (self.allowed_hosts
                    and urllib.parse.urlsplit(candidate).hostname not in self.allowed_hosts):
                raise DownloadRejected("下载来源主机不在受信白名单中。")
            self._validate(candidate, expected_sha256)
        expected = self._validate(url, expected_sha256)
        destination = pathlib.Path(destination)
        partial = destination.with_suffix(destination.suffix + ".part")
        if self.pinned_fd is None:
            self._ensure_destination_parent(destination)
        else:
            # A held FD from a verified private lease, never a caller-selected
            # symlink. Neither an intermediate directory nor a second path is
            # accepted under this capability.
            info = os.fstat(self.pinned_fd)
            if (destination.parent != pathlib.Path("/proc/self/fd") / str(self.pinned_fd)
                    or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or not os.path.samestat(info, destination.parent.stat())):
                raise DownloadRejected("软件包缓存已变化。")
        if destination.is_symlink() or partial.is_symlink():
            raise DownloadRejected("下载目标不能是符号链接。")
        last_error = None
        for attempt in range(1, self.attempts + 1):
            url = urls[(attempt - 1) % len(urls)]
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
            flags |= getattr(os, "O_NOFOLLOW", 0)
            try:
                descriptor = os.open(partial, flags, 0o600)
                opened = os.fstat(descriptor)
                if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                    os.close(descriptor)
                    raise DownloadRejected("下载临时目标不是普通文件。")
            except DownloadRejected:
                raise
            except OSError as exc:
                raise DownloadRejected("无法安全打开下载临时文件：%s" % redact(str(exc))) from exc
            offset = opened.st_size
            headers = {"User-Agent": "Ming-Store/1"}
            if offset:
                headers["Range"] = "bytes=%d-" % offset
            escaped = urllib.parse.quote(str(url), safe=":/?&=%+@,;")
            request = urllib.request.Request(escaped, headers=headers, method="GET")
            try:
                stream = os.fdopen(descriptor, "r+b")
                descriptor = None
                with stream:
                    with self.opener(request, timeout=self.timeout) as response:
                        final_url = response.geturl() if hasattr(response, "geturl") else str(url)
                        final_parts = urllib.parse.urlsplit(final_url)
                        if (final_parts.scheme != "https" or final_parts.username
                                or final_parts.password
                                or (self.allowed_hosts and (
                                    not final_parts.hostname
                                    or final_parts.hostname.casefold() not in self.redirect_hosts))):
                            raise DownloadRejected("下载地址被重定向到不安全的非 HTTPS 来源。")
                        status = response.getcode()
                        append = bool(offset and status == 206)
                        if status not in (200, 206):
                            raise DownloadFailed("下载服务器未返回软件包。")
                        if not append:
                            offset = 0
                        content_length = None
                        response_headers = getattr(response, "headers", None)
                        if response_headers is not None:
                            try:
                                content_length = int(response_headers.get("Content-Length"))
                            except (TypeError, ValueError):
                                content_length = None
                        if content_length is not None and offset + content_length > self.max_bytes:
                            raise DownloadRejected("下载文件超过允许大小。")
                        expected_total = offset + content_length if content_length is not None else None
                        if self.reserve_bytes and shutil.disk_usage(destination.parent).free < (
                                self.reserve_bytes + max(0, content_length or 0)):
                            raise InsufficientSpace("磁盘空间不足，请释放空间后继续。")
                        if self.progress:
                            self.progress(offset, expected_total, urllib.parse.urlsplit(url).hostname)
                        digest = hashlib.sha256()
                        if append:
                            stream.seek(0)
                            for existing_chunk in iter(lambda: stream.read(self.chunk_size), b""):
                                digest.update(existing_chunk)
                            stream.seek(0, os.SEEK_END)
                        else:
                            stream.seek(0)
                            stream.truncate(0)
                        total = offset
                        while True:
                            chunk = response.read(self.chunk_size)
                            if not chunk:
                                break
                            total += len(chunk)
                            if total > self.max_bytes:
                                raise DownloadRejected("下载文件超过允许大小。")
                            if self.reserve_bytes:
                                space = os.fstatvfs(stream.fileno())
                                if space.f_bavail * (space.f_frsize or space.f_bsize) < self.reserve_bytes + len(chunk):
                                    raise InsufficientSpace("下载时剩余空间不足，已停止写入。")
                            stream.write(chunk)
                            digest.update(chunk)
                            if self.progress:
                                self.progress(total, expected_total, urllib.parse.urlsplit(url).hostname)
                        if expected_total is not None and total < expected_total:
                            raise OSError("下载中断，保留已下载部分。")
                        stream.flush()
                        os.fsync(stream.fileno())
                        completed = os.fstat(stream.fileno())
                actual = digest.hexdigest()
                if actual != expected:
                    _unlink_if_exists(partial)
                    _unlink_if_exists(destination)
                    raise IntegrityError("下载文件 SHA256 校验失败。")
                current = partial.lstat()
                if (not stat.S_ISREG(current.st_mode)
                        or (current.st_dev, current.st_ino) != (completed.st_dev, completed.st_ino)):
                    _unlink_if_exists(partial)
                    raise DownloadRejected("下载临时文件在校验期间被替换。")
                os.replace(partial, destination)
                return {
                    "ok": True, "state": "verified", "sha256": actual,
                    "attempts": attempt, "bytes": destination.stat().st_size,
                }
            except IntegrityError:
                if len(urls) > 1 and attempt < self.attempts:
                    continue
                raise
            except DownloadRejected:
                if descriptor is not None:
                    os.close(descriptor)
                _unlink_if_exists(partial)
                _unlink_if_exists(destination)
                raise
            except (OSError, TimeoutError) as exc:
                if descriptor is not None:
                    os.close(descriptor)
                last_error = exc
                if getattr(exc, "code", None) == 416:
                    _unlink_if_exists(partial)
                if attempt < self.attempts:
                    self.sleeper(min(attempt, 2))
        raise DownloadFailed("下载失败，已重试 %d 次：%s" % (self.attempts, redact(str(last_error))))


def default_catalog(catalog_root=None, runner=None):
    root = _catalog_root(catalog_root)
    return StoreCatalog(ProviderRegistry({
        "ming-official": MingOfficialProvider(root),
        "debian-apt": DebianAptProvider(root, runner=runner),
        "vendor-official": VendorOfficialProvider(root),
        "wine-official": WineOfficialProvider(root),
        SPARK_SOURCE_ID: SparkPublicProvider(config_path=root / "spark-public.json"),
    }))

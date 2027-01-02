"""Read-only cold catalog timing inside the exact 09 userspace. No package actions."""
import hashlib
import json
import os
from pathlib import Path
import resource
import runpy
import socket
import sys
import time

COMMIT = "f640d854197cc4c1ab5cd8e9d121a71ad9cdc8b0"
OUT = {"profile": "source-only", "timings": {}, "counts": {}, "network": False}


def require(ok):
    if not ok:
        raise RuntimeError("unexpected timing input")


def measure(key, fn):
    def observe(*args, **kwargs):
        start = time.monotonic_ns()
        value = fn(*args, **kwargs)
        elapsed = (time.monotonic_ns() - start) // 1000000
        OUT["timings"].setdefault(key, []).append(elapsed)
        return value
    return observe


def signature(items):
    return hashlib.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def main(mode):
    require(mode in ("current", "safe-c", "proposed") and __debug__ and sys.flags.isolated
            and os.getuid() == os.geteuid() != 0 and Path("/.dockerenv").is_file()
            and socket.if_nameindex() == [(1, "lo")] and os.statvfs("/").f_flag & os.ST_RDONLY
            and not any(k in os.environ for k in ("GH_TOKEN", "GITHUB_TOKEN")))
    record = json.loads(Path("/etc/ming-os-build.json").read_text())
    require(record["profile"] == "release-candidate" and record["source_commit"] == COMMIT)
    OUT.update(source=COMMIT, case=mode, build_id=record["build_id"])
    ui = runpy.run_path("/usr/local/bin/ming-store")
    controller = ui["StoreController"]()
    core = controller.core
    require(core.yaml is not None)
    actual = hashlib.sha256(Path(core.__file__).read_bytes()).hexdigest()
    if mode == "proposed":
        require(actual == os.environ["PROPOSED_CORE"])
        OUT["profile"] = "diagnostic read-only overlay, not installed product verification"
    OUT["core_sha256"] = actual
    apt = controller.catalog.registry.get("debian-apt")
    paths = tuple(path for path in apt.appstream_paths if path.is_file())
    OUT["sources"] = [{"bytes":p.stat().st_size,"suffix":"yaml" if ".yml" in p.name or ".yaml" in p.name else "xml",
                       "sha256":hashlib.sha256(p.read_bytes()).hexdigest()} for p in paths]
    if mode == "safe-c":
        require(hasattr(core.yaml,"CSafeLoader"))
        core.yaml.safe_load_all = lambda data: core.yaml.load_all(data, Loader=core.yaml.CSafeLoader)
    for method in ("parse_appstream_xml", "parse_dep11_yaml"):
        setattr(core,method,measure(method,getattr(core,method)))
    for name in ("_read_appstream","refresh_catalog","availability","trusted_debian_main_versions"):
        setattr(apt,name,measure(name,getattr(apt,name)))
    for name in controller.providers_for_section("catalog"):
        current=controller.catalog.registry.get(name)
        current.search=measure(name+" search",current.search)
    cold=ui["_store_inventory"]
    for key in ("_store_packages",):
        cold.__globals__[key]=measure(key,cold.__globals__[key])
    def inspect():
        data=cold(controller, updates_only=True)
        OUT["counts"].update(items=len(data["items"]),warnings=len(data["statuses"]),
                             validated_apt_rows=len(apt._items))
        OUT["items_digest"]=signature(data["items"])
        OUT["apt_digest"]=signature(apt._items)
        return data
    measure("home",cold)(controller,curated=True,home_preview=True)
    measure("updates",inspect)()
    measure("updates-warm",inspect)()
    measure("keyword",cold)(controller, "金山")
    OUT["rss_max_kib"]=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(json.dumps(OUT,sort_keys=True))


if __name__=="__main__":
    try:
        main(sys.argv[1])
    except Exception as exc:
        trace = exc.__traceback__
        lines = []
        while trace:
            if trace.tb_frame.f_code.co_filename == __file__:
                lines.append(trace.tb_lineno)
            trace = trace.tb_next
        print("Catalog timing refused", type(exc).__name__, lines, file=sys.stderr)
        raise SystemExit(1) from None

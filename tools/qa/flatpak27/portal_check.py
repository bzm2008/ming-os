"""Private, disposable D-Bus sessions inside the existing no-NIC Flatpak guest."""
import os
from pathlib import Path
import re
import subprocess
import time

import dbus
import ming_portal27 as privacy


def guard():
    root = Path(os.environ["MING_FLATPAK_FIXTURE"])
    assert __debug__ and re.fullmatch(r"/tmp/ming-flatpak27-[a-zA-Z0-9]{8}", str(root))
    assert Path.home() == root / "home" and root.stat().st_uid == os.getuid() != 0
    assert os.environ["XDG_RUNTIME_DIR"] in (str(root / "session"), str(root / "new-session"))
    assert os.environ.get("DBUS_SESSION_BUS_ADDRESS") and Path("/proc/1/comm").read_text().strip() in ("init", "bash")
    assert sorted(i.name for i in Path("/sys/class/net").iterdir()) == ["lo"]


def decisions(app, fresh):
    guard()
    other = "org.ming.BundleFixture"
    store = privacy.Portal()
    try:
        for key, (table, resource, _) in privacy.PORTALS.items():
            external = ("CITY", "1234") if key == "location" else ("yes",)
            denied = ("NONE", "0") if key == "location" else ("no",)
            if fresh:
                # Deliberately seed another app's *external* rule via the real
                # PermissionStore, not through the product under test.
                assert not store.get(other, key) and not store.get(app, key)
                for identity in (other, app):
                    store.store.SetPermission(table, True, resource, identity,
                                              dbus.Array(external, signature="s"), signature="sbssas", timeout=5)
                    assert store.get(identity, key) == external
                store.change(app, key, "deny")
            assert store.get(app, key) == denied and store.get(other, key) == external
            if not fresh:
                store.change(app, key, "ask")
                assert store.get(app, key) == () and store.get(other, key) == external
        if not fresh:
            print("PASS: persistent decisions on a fresh bus after app update, other app unchanged")
    finally:
        store.close()


def document(app, other):
    guard()
    sample = Path.home() / "portal-sample"
    with sample.open("xb") as fixture:
        fixture.write(b"QA document\n")
    store = privacy.Portal()
    try:
        docs = store._documents()
        # Use the packaged export client to pass the newly created regular
        # file with descriptor flags supported by this document portal.
        path = Path(subprocess.check_output(["/usr/bin/flatpak", "document-export", str(sample)],
                                            timeout=10, universal_newlines=True).strip())
        assert path.is_absolute() and path.name == sample.name
        doc = path.parent.name
        assert re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", doc)

        launches = set()
        starts = []

        def check_read(identity, stage, allowed):
            # Never forward the sample or an open fd. Each foreground Flatpak
            # reads the portal path itself, closes the file and exits before
            # the next operation. Allow several boot ticks between instances.
            time.sleep(.05)
            with subprocess.Popen(["/usr/bin/flatpak", "run", "--user", identity, doc],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  close_fds=True, universal_newlines=True) as proc:
                try:
                    output, _ = proc.communicate(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
                    raise
            assert proc.returncode == 0 and proc.pid not in launches
            launches.add(proc.pid)
            verdict, pid, start, error = output.split()
            assert verdict == ("read" if allowed else "denied") and int(pid) > 0
            assert int(start) > (starts[-1] if starts else 0)
            starts.append(int(start))
            print("DOC:", stage, verdict, proc.pid, int(pid), int(start), int(error), proc.returncode)

        assert app != other and doc not in store.documents(app)
        docs.GrantPermissions(doc, other, ["read"], signature="ssas", timeout=5)
        check_read(other, "control_before", True)
        check_read(app, "before_grant", False)
        docs.GrantPermissions(doc, app, ["read"], signature="ssas", timeout=5)
        assert store.documents(app).get(doc) == str(sample)
        check_read(app, "granted", True)
        store.revoke(app, doc, str(sample))
        assert doc not in store.documents(app) and store.documents(other).get(doc) == str(sample)
        check_read(app, "revoked", False)
        check_read(app, "reopened", False)
        check_read(other, "control_after", True)
        assert sample.read_bytes() == b"QA document\n"
        print("PASS: document portal denied, granted, revoked and denied on reopen, control and source unaffected")
    finally:
        store.close()

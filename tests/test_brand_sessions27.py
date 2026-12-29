"""Synthetic records only. Do not connect to the user's session or launch software."""
import json
import sys
from types import SimpleNamespace
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch


probe = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/qa/brands27/session_probe.py"))
SessionProbe = probe["SessionProbe"]
MAIN = probe["MAIN"]
OWNED = {MAIN, str(probe["DESKTOP"])}
CHECK = probe["checked"]
CLASSIFY = probe["classify"]


def kernel_record(start, state=b"S", code=0):
    fields = [b"0"] * 50
    fields[0], fields[19], fields[49] = state, str(start).encode(), str(code).encode()
    return b"221 (private ) name) " + b" ".join(fields)


def report(**kwargs):
    data = {k:0 for k in probe["COUNTS"]}
    data.update({k:False for k in probe["BOOL"]})
    data.update(tracked_before=10, package_processes=10, original_processes=10,
                same_window_owner=True, watcher="no-watcher", xembed_host="absent")
    data.update(kwargs)
    return data


class BrandSessions(unittest.TestCase):
    def test_identity_pid_reuse_and_missing_status_are_not_crashes(self):
        self.assertEqual(probe["_stat"](kernel_record(734,b"Z",11)), (734,b"Z",11))
        previous = {401:(734,MAIN), 402:(735,MAIN), 403:(736,MAIN)}
        def read(pid):
            if pid == 401:
                return (9734, b"Z", 11)
            raise FileNotFoundError()
        delta = probe["_lost"](previous, {401:(9734,MAIN), 403:previous[403]}, 401, read)
        self.assertEqual((delta["tracked_lost"],delta["zombies"]),(2,0))
        self.assertFalse(delta["owner_fatal_signal"])

    def test_real_status_categories(self):
        statuses = {301:(201,b"Z",11),302:(202,b"Z",15),303:(203,b"Z",256),304:(204,b"Z",0)}
        old = {p:(status[0],MAIN) for p,status in statuses.items()}
        result = probe["_lost"](old, {}, 301, statuses.__getitem__)
        self.assertEqual(result, dict(zombies=4, fatal_signal_exits=1, other_signal_exits=1,
                        nonzero_exits=1, tracked_lost=0, owner_fatal_signal=True))
        row = report(tracked_before=4, package_processes=0, original_processes=0, same_window_owner=False, **result)
        self.assertEqual(CLASSIFY(row,0), "owner-fault-signal")
        self.assertEqual(CLASSIFY(dict(row, owner_fatal_signal=False),0), "abnormal-exit-observed")

    def test_window_gone_cannot_be_promoted_to_clean_exit(self):
        gone = report(package_processes=0, original_processes=0, same_window_owner=False, tracked_lost=10)
        self.assertEqual(CLASSIFY(gone,0), "gone-exit-status-unknown")
        other = report(original_processes=9, tracked_lost=1, new_processes=1, same_window_owner=False)
        self.assertEqual(CLASSIFY(other,10), "owner-gone-other-processes")
        self.assertEqual(CLASSIFY(report(package_processes=9, original_processes=9, tracked_lost=1,
                                        unconfirmed_processes=1),10), "processes-unconfirmed")

    def test_host_presence_is_not_an_app_registration(self):
        self.assertEqual(CLASSIFY(report(xembed_host="present"),10), "resident-tray-unconfirmed")
        self.assertEqual(CLASSIFY(report(watcher="registered-host"),10), "resident-tray-unconfirmed")
        observed = report(watcher="registered-host", owner_has_sni=True, sni_owners=1, sni_items=2)
        self.assertEqual(CLASSIFY(observed,10), "resident-with-registered-tray")
        self.assertEqual(CLASSIFY(dict(observed,watcher="no-host"),10), "resident-sni-without-host")

    def test_distinct_item_owners_and_limits(self):
        owners = {":1.27":42,"org.kde.StatusNotifierItem-41-1":41}
        items = [":1.27/StatusNotifierItem",":1.27/second",":1.27/second","org.kde.StatusNotifierItem-41-1"]
        self.assertEqual(probe["_tray_owners"](items, owners.__getitem__, {42:(777,MAIN)}), ({42},2))
        for unsafe in (["not a service"], ["/path"], [":1.27"]*33):
            with self.assertRaises(ValueError):
                probe["_tray_owners"](unsafe, owners.__getitem__, {})

    def test_schema_no_identifiers_or_truthy_counts(self):
        for bad in [dict(pid=42), dict(title="private"), dict(entry_path="/home/private"),
                    dict(watcher="org.private.Application"), dict(xembed_host="unknown"),
                    dict(sni_owners=True),dict(sni_items=1),dict(owner_has_sni=True),
                    dict(sni_items=1,sni_owners=1), dict(tracked_before=1000),
                    dict(restricted_names_before=1),dict(owner_fatal_signal=True),dict(tracked_lost=1)]:
            with self.assertRaises(ValueError):
                CHECK(report(**bad),10)
        with self.assertRaises(ValueError):
            CHECK(report(),9)
        with self.assertRaises(ValueError):
            CHECK(report(),True)

    def test_session_bound_to_original_owner_and_revalidated_bus_pid(self):
        before = {201:(99999,MAIN),202:(99998,MAIN)}
        processes = dict.fromkeys(before, MAIN)
        env = SessionProbe.__init__.__globals__
        with patch.dict(env, guard=lambda:None, disconnected=lambda:None,
                        _processes=lambda *_:(before,1,1), _sni=lambda _:("registered-host",{201},1),
                        _xembed_host=lambda:"absent"):
            observer = SessionProbe("workbuddy",OWNED,processes,201)
            data = observer.finish(processes)
            self.assertEqual(CLASSIFY(data,2), "resident-with-registered-tray")
            self.assertTrue(data["owner_has_sni"])
            for secret in ("201","99999",MAIN):
                self.assertNotIn(secret, json.dumps(data))
            with self.assertRaises(ValueError):
                SessionProbe("codebuddy", OWNED, processes,201)
            with self.assertRaises(ValueError):
                SessionProbe("workbuddy",OWNED,processes,42)
            changed = {201:(3, MAIN),202:before[202]}
            rows = iter([before,before,changed])
            with patch.dict(env,_processes=lambda *_:(next(rows),0,0)), patch.object(Path,"read_bytes",side_effect=FileNotFoundError):
                data = observer.finish(processes)
                self.assertEqual((data["watcher"],data["sni_owners"]),("unavailable",0))
                self.assertEqual(CLASSIFY(data,2),"owner-gone-other-processes")

    def test_bus_queries_are_bounded_read_only_and_never_activate_a_service(self):
        calls = []
        class Bus:
            def call_sync(self, service, path, interface, method, args, signature, flags, timeout, cancel):
                calls.append(method)
                assert flags == 8 and 0 < timeout <= 150 and service in (probe["BUS"], ":1.9")
                assert method in ("Get", "NameHasOwner", "GetNameOwner",
                                  "GetConnectionUnixUser", "GetConnectionUnixProcessID")
                if method == "Get":
                    value = True if args[1] == "IsStatusNotifierHostRegistered" else [":1.5/StatusNotifierItem"]
                elif method == "GetNameOwner":
                    value = ":1.9" if args[0] == probe["SNI"] else args[0]
                elif method == "NameHasOwner":
                    value = True
                elif method == "GetConnectionUnixUser":
                    value = probe["os"].getuid()
                else:
                    value = 101
                return SimpleNamespace(unpack=lambda:(value,))

            def close_sync(self, _):
                calls.append("closed")

        gio = SimpleNamespace(DBusConnectionFlags=SimpleNamespace(AUTHENTICATION_CLIENT=1,MESSAGE_BUS_CONNECTION=2),
                              DBusCallFlags=SimpleNamespace(NO_AUTO_START=8),
                              DBusConnection=SimpleNamespace(new_for_address_sync=lambda *_:Bus()))
        glib = SimpleNamespace(Variant=lambda signature,values:values, VariantType=SimpleNamespace(new=str))
        fake = SimpleNamespace(Gio=gio,GLib=glib)
        with patch.dict(sys.modules, {"gi.repository":fake,"gi":SimpleNamespace(repository=fake)}):
            self.assertEqual(probe["_sni"]({101:(10,MAIN)}), ("registered-host",{101},1))
        self.assertEqual(calls[-1],"closed")

    def test_no_host_invocation(self):
        with self.assertRaises(ValueError):
            SessionProbe("workbuddy",OWNED,{},99)


if __name__ == "__main__":
    unittest.main()

"""Real NetworkManager + GTK in an offline, isolated network namespace.

Only this disposable container's veth pair and NetworkManager connection are
modified. No fake NetworkManager output or D-Bus signals are used.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time


LAB = Path("/run/ming-ethernet")
PROOF = Path("/proof")
ROOT = Path("/opt/ming-ethernet")
PORT = "mingqa0"
PEER = "mingpeer0"
PROFILE = "Ming-ethernet-fixture"
RESULT = {
    "verified": False,
    "scope": "Debian 13, container network namespace, real NetworkManager, veth, private D-Bus and GTK4/Xvfb; no internet, physical Ethernet, installed OS or sleep claim",
    "guards": {}, "stages": [], "ipv6": {"state": "not_tested"},
}


def save():
    (PROOF / "ethernet.json").write_text(json.dumps(RESULT, indent=2, ensure_ascii=False) + "\n")


def run(*args, timeout=20, check=True):
    return subprocess.run(args, universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout, check=check, env=dict(os.environ, LC_ALL="C.UTF-8"))


def assert_boundary():
    # Test the boundary before issuing any command that changes networking.
    assert __debug__ and sys.flags.isolated and Path("/.dockerenv").is_file()
    assert Path.cwd() == ROOT and os.getuid() == 0 and os.geteuid() == 0
    assert Path.home() == LAB / "home"
    assert os.getenv("DBUS_SYSTEM_BUS_ADDRESS") == "unix:path=/run/ming-ethernet/bus"
    status = Path("/proc/self/status").read_text()
    for key in ("CapEff", "CapPrm", "CapBnd"):
        assert int(re.search(rf"^{key}:\s+([0-9a-f]+)$", status, re.M)[1], 16) == 1 << 12
    assert re.search(r"^NoNewPrivs:\s+1$", status, re.M)
    assert all(not Path("/dev", name).exists() for name in ("input", "uinput", "dri", "kvm", "sda", "nvme0n1"))
    mounts = Path("/proc/mounts").read_text().splitlines()
    sys_mount = next(line.split() for line in mounts if line.split()[1] == "/sys")
    assert "ro" in sys_mount[3].split(",")


def guards():
    assert_boundary()
    assert not os.getenv("DISPLAY")
    assert [name for _, name in socket.if_nameindex()] == ["lo"]
    assert not run("ip", "route", "show", "default").stdout.strip()
    assert not run("ip", "-6", "route", "show", "default").stdout.strip()
    RESULT["guards"] = {"network_mode": "only_loopback_before_fixture", "capabilities": "NET_ADMIN only",
                        "no_new_privileges": True, "sysfs_readonly": True, "no_default_routes": True}
    RESULT["versions"] = {package: run("dpkg-query", "-W", "-f=${Version}", package).stdout.strip()
                          for package in ("network-manager", "dbus-daemon", "iproute2", "libgtk-4-1", "libadwaita-1-0")}
    RESULT["product_sha256"] = {
        name: hashlib.sha256((ROOT / "assets" / name).read_bytes()).hexdigest()
        for name in ("ming-settings.py", "ming-device-control.py")}
    assert RESULT["product_sha256"]["ming-device-control.py"] == hashlib.sha256(
        Path("/usr/local/bin/ming-device-control").read_bytes()).hexdigest()
    save()


def wait_command(label, command, condition, seconds=12):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = run(*command, timeout=3, check=False)
        if not result.returncode and condition(result.stdout):
            return
        time.sleep(.25)
    raise RuntimeError("timed out: " + label)


def start_network():
    run("ip", "link", "add", PORT, "type", "veth", "peer", "name", PEER)
    run("ip", "link", "set", "lo", "up")
    run("ip", "link", "set", PEER, "up")
    run("ip", "link", "set", PORT, "up")
    assert sorted(name for _, name in socket.if_nameindex()) == sorted(("lo", PORT, PEER))
    # This is a real private *system* bus. No service activation is allowed.
    # Only root inside this isolated namespace can connect to/use this bus.
    (LAB / "bus.conf").write_text(f'''<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN" "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>system</type>
  <listen>unix:path={LAB}/bus</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow user="root"/><allow own="*"/>
    <allow send_destination="*"/><allow receive_sender="*"/>
  </policy>
</busconfig>
''')
    (LAB / "nm.conf").write_text(f'''[main]
plugins=keyfile
auth-polkit=false
dns=none
rc-manager=unmanaged
no-auto-default=*
[connectivity]
enabled=false
[keyfile]
unmanaged-devices=interface-name:{PEER}
''')
    with (LAB / "dbus.log").open("w") as log:
        bus = subprocess.Popen(["dbus-daemon", "--nofork", "--nopidfile", "--config-file=" + str(LAB / "bus.conf")],
                               stdout=log, stderr=log)
    with (LAB / "nm.log").open("w") as log:
        nm = None
        try:
            wait_command("private system bus", ["dbus-send", "--system", "--print-reply",
                         "--dest=org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus.ListNames"],
                         lambda output: "org.freedesktop.DBus" in output)
            nm = subprocess.Popen(["/usr/sbin/NetworkManager", "--no-daemon",
                                   "--config=" + str(LAB / "nm.conf"),
                                   "--pid-file=" + str(LAB / "nm.pid")], stdout=log, stderr=log)
            wait_command("NetworkManager veth discovery", ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status"],
                         lambda output: any(line.startswith(PORT + ":") for line in output.splitlines()))
            device_type = run("nmcli", "-g", "GENERAL.TYPE", "device", "show", PORT).stdout.strip()
            RESULT["guards"]["networkmanager_device_type"] = device_type
            save()
            # A real virtual device may be reported as a different NM type.
            # Do not relabel it or fake output to get the Ethernet UI to pass.
            if device_type != "ethernet":
                raise RuntimeError("NetworkManager did not classify fixture port as ethernet: " + device_type)
            run("nmcli", "device", "set", PORT, "managed", "yes")
            run("nmcli", "connection", "add", "type", "ethernet", "ifname", PORT, "con-name", PROFILE,
                "connection.autoconnect", "no", "ipv4.method", "manual", "ipv4.addresses", "192.0.2.27/24",
                "ipv4.dns", "192.0.2.53", "ipv4.never-default", "yes", "ipv4.dad-timeout", "0",
                "ipv6.method", "ignore")
            run("nmcli", "--wait", "12", "connection", "up", PROFILE, "ifname", PORT)
            return bus, nm
        except Exception:
            stop(nm)
            stop(bus)
            raise


def stop(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=4)


def cli():
    data = json.loads(run("/usr/local/bin/ming-device-control", "ethernet-status",
                          "--json", "--no-internet-probe", timeout=30).stdout)
    assert data["ok"]
    row = next(item for item in data["devices"] if item["ifname"] == PORT)
    assert row["internet"]["state"] != "online"
    assert row["detail_read_ok"]
    return row


def gui():
    # The private bus and links already exist; this child is the real app entry.
    assert_boundary()
    assert sorted(name for _, name in socket.if_nameindex()) == sorted(("lo", PORT, PEER))
    assert os.getenv("DISPLAY", "").startswith(":")
    assert (LAB / "bus").is_socket()
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gtk

    errors = []
    sys.excepthook = lambda kind, _value, _tb: errors.append(kind.__name__)
    Adw.init()
    spec = importlib.util.spec_from_file_location("ming_settings_actual", ROOT / "assets/ming-settings.py")
    settings = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(settings)
    app = Adw.Application(application_id="org.mingos.EthernetAcceptance", flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register(None)
    window = settings.MingSettings(app, "网络与蓝牙")
    window.present()

    def pump(ms=100):
        loop = GLib.MainLoop()
        GLib.timeout_add(ms, loop.quit)
        loop.run()
        if errors:
            raise RuntimeError("GTK callback failed: " + errors[-1])

    def wait(label, condition, seconds=15):
        end = time.monotonic() + seconds
        while not condition():
            if time.monotonic() >= end:
                raise RuntimeError("timed out: " + label)
            pump()

    def widgets(widget):
        yield widget
        child = widget.get_first_child()
        while child:
            yield from widgets(child)
            child = child.get_next_sibling()

    def select_tab(name):
        label = {"ethernet": "有线网络", "wifi": "无线网络"}[name]
        stack = next(item for item in widgets(window.network_page) if isinstance(item, Gtk.Stack)
                     and item.get_child_by_name("ethernet") is not None)
        button = next(item for item in widgets(window.network_page)
                      if isinstance(item, Gtk.ToggleButton) and
                      (item.get_label() == label or any(isinstance(child, Gtk.Label) and child.get_label() == label
                                                       for child in widgets(item))))
        assert button.get_mapped()
        button.emit("clicked")
        wait("visible tab " + name, lambda: stack.get_visible_child_name() == name)

    def port_row():
        return next((row for row in window.ethernet_rows if row.get_title().startswith(PORT + " ·")), None)

    def has_text(*values):
        row = port_row()
        return bool(row and row.get_mapped() and all(value in row.get_subtitle() for value in values))

    def stage(name, expected_addr=None, expected_dns=None, absent=False):
        row = cli()
        kernel = json.loads(run("ip", "-4", "-j", "address", "show", "dev", PORT).stdout)
        kernel_ipv4 = [f"{address['local']}/{address['prefixlen']}"
                       for item in kernel for address in item["addr_info"]]
        if absent:
            assert row["state"] != "connected" and not row["ipv4"]["addresses"] and not row["ipv4"]["dns"]
            assert not kernel_ipv4
            wait(name + " disconnected GTK", lambda: has_text("IP：未获取", "DNS：未获取"))
        else:
            assert row["state"] == "connected" and expected_addr in kernel_ipv4
            assert expected_addr in row["ipv4"]["addresses"] and expected_dns in row["ipv4"]["dns"]
            wait(name + " GTK address and DNS", lambda: has_text(expected_addr, expected_dns))
        title = window.ethernet_status_row.get_title()
        assert title != "有线网络已联网"
        if not absent:
            assert title == "有线网络已连接，互联网待验证"
        assert ("已断开" if absent else "已连接") in port_row().get_title()
        details = port_row().get_subtitle()
        assert port_row().get_mapped() and PORT in port_row().get_title()
        RESULT["stages"].append({"name": name, "cli_state": row["state"], "ip4": row["ipv4"],
                                  "ip6": row["ipv6"], "kernel_ipv4": kernel_ipv4,
                                  "internet": row["internet"]["state"],
                                  "gtk_summary": title, "gtk_detail": details})
        pump(200)
        subprocess.run(["scrot", "-o", str(PROOF / (name + ".png"))], check=True, timeout=5)
        save()

    wait("network settings", lambda: hasattr(window, "ethernet_hotplug_view") and window.network_page.get_mapped())
    select_tab("ethernet")
    stage("01-initial", "192.0.2.27/24", "192.0.2.53")

    # Real NetworkManager disconnect. No manual refresh: GTK must observe the
    # actual StateChanged/IP config events and remove the old address and DNS.
    run("nmcli", "--wait", "10", "device", "disconnect", PORT)
    stage("02-disconnected", absent=True)
    assert not has_text("192.0.2.27/24") and not has_text("192.0.2.53")
    run("nmcli", "connection", "modify", PROFILE, "ipv4.addresses", "198.51.100.27/24",
        "ipv4.dns", "198.51.100.53")

    # User-facing reconnect button calls the real controller's ethernet-repair.
    row = port_row()
    repair = next(item for item in widgets(row) if isinstance(item, Gtk.Button) and item.get_label() == "重连此接口")
    assert repair.get_mapped() and repair.is_sensitive()
    repair.emit("clicked")
    wait("real reconnect to changed IP", lambda: has_text("198.51.100.27/24", "198.51.100.53"))
    stage("03-ui-reconnected", "198.51.100.27/24", "198.51.100.53")
    assert not has_text("192.0.2.27/24") and not has_text("192.0.2.53")

    # Change an active profile while hidden. Reapply sends real IP configuration
    # signals; returning to the tab must show the new values without refresh.
    select_tab("wifi")
    assert not window.ethernet_hotplug_view.get_mapped()
    run("nmcli", "connection", "modify", PROFILE, "ipv4.addresses", "203.0.113.27/24",
        "ipv4.dns", "203.0.113.53")
    run("nmcli", "--wait", "10", "device", "reapply", PORT)
    assert cli()["ipv4"]["addresses"] == ["203.0.113.27/24"]
    pump(500)
    select_tab("ethernet")
    stage("04-revealed", "203.0.113.27/24", "203.0.113.53")
    assert not has_text("198.51.100.27/24") and not has_text("198.51.100.53")

    # Docker's IPv6 configuration is intentionally not modified. Test only when
    # this isolated link exposes IPv6 support. Failure stays explicit in JSON.
    disable = Path("/proc/sys/net/ipv6/conf", PORT, "disable_ipv6")
    if not disable.is_file() or disable.read_text().strip() != "0":
        RESULT["ipv6"] = {"state": "unavailable", "reason": "kernel namespace or fixture port disables IPv6"}
    else:
        try:
            run("nmcli", "connection", "modify", PROFILE, "ipv6.method", "manual", "ipv6.addresses", "2001:db8::27/64",
                "ipv6.dns", "2001:db8::53", "ipv6.never-default", "yes")
            run("nmcli", "--wait", "12", "connection", "up", PROFILE, "ifname", PORT)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            RESULT["ipv6"] = {"state": "not_verified", "reason": "manual IPv6 profile did not activate within bounded guest test"}
        else:
            row = cli()
            assert "2001:db8::27/64" in row["ipv6"]["addresses"] and "2001:db8::53" in row["ipv6"]["dns"]
            kernel = json.loads(run("ip", "-6", "-j", "address", "show", "dev", PORT).stdout)
            assert any(address["local"] == "2001:db8::27" and address["prefixlen"] == 64
                       for item in kernel for address in item["addr_info"])
            wait("real IPv6 GTK details", lambda: has_text("2001:db8::27/64", "2001:db8::53"))
            stage("05-ipv6", "203.0.113.27/24", "203.0.113.53")
            RESULT["ipv6"] = {"state": "passed", "addresses": row["ipv6"]["addresses"], "dns": row["ipv6"]["dns"]}
    assert not run("ip", "route", "show", "default").stdout.strip()
    assert not run("ip", "-6", "route", "show", "default").stdout.strip()
    window.close()
    pump()
    RESULT["verified"] = True
    save()


def main():
    # Refuse accidental execution on a developer machine before writing even
    # an evidence file or inspecting any device.
    assert_boundary()
    if len(sys.argv) == 2 and sys.argv[1] == "--gui":
        # Persist progress from the supervisor without copying any daemon logs.
        RESULT.update(json.loads((PROOF / "ethernet.json").read_text()))
        try:
            gui()
        except Exception as error:
            RESULT["failure"] = {"phase": "gtk", "type": type(error).__name__,
                                 "reason": str(error).partition("\n")[0][:200] or "assertion failed"}
            save()
            return 1
        return 0
    bus = nm = None
    try:
        guards()
        bus, nm = start_network()
        RESULT["guards"]["real_private_networkmanager"] = True
        save()
        return subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1366x768x24 -nolisten tcp",
                               "dbus-run-session", "--", sys.executable, "-IB", __file__, "--gui"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=160).returncode
    except Exception as error:
        # If the GTK child timed out after publishing partial stages, retain
        # those stages along with the failure instead of overwriting them.
        if (PROOF / "ethernet.json").is_file():
            RESULT.update(json.loads((PROOF / "ethernet.json").read_text()))
        RESULT["daemon_diagnostics"] = {name: sum(line.lower().count("permission denied") +
                                                   line.lower().count("operation not permitted")
                                                   for line in (LAB / name).read_text(errors="replace").splitlines())
                                         for name in ("dbus.log", "nm.log") if (LAB / name).is_file()}
        RESULT["failure"] = {"phase": "isolated_daemon", "type": type(error).__name__,
                             "reason": str(error).partition("\n")[0][:200] or "assertion failed"}
        save()
        return 1
    finally:
        stop(nm)
        stop(bus)


if __name__ == "__main__":
    raise SystemExit(main())

#!/bin/sh
# Test only. The weather network request uses a public simulated location.
set -eu
[ "$#" -eq 1 ]
case "$1" in
    --disposable-public-location) screen=1280x800 ;;
    --disposable-narrow-cache) screen=320x480 ;;
    *) exit 2 ;;
esac
probe="$1"
[ -f /.dockerenv ] && [ -r /candidate/ming-glance-weather.py ] && [ -r /candidate/ming-phone-desktop.py ]
[ "$(cat /sys/fs/cgroup/memory.max)" = 4294967296 ]
[ "$(sed -n 's/^VERSION_CODENAME=//p' /etc/os-release)" = trixie ]
if [ "$probe" = --disposable-public-location ]; then
    test "$(ls -1 /sys/class/net | sort | paste -sd ' ')" != lo
    install -d /etc/geoclue/conf.d /run/dbus
    cat > /etc/geoclue/conf.d/99-ming-weather-static-test.conf <<'CONFIG'
[network-nmea]
enable=false
[3g]
enable=false
[cdma]
enable=false
[modem-gps]
enable=false
[wifi]
enable=false
[compass]
enable=false
[static-source]
enable=true
CONFIG
    # A public Beijing landmark fixture, not a personal location or live weather query.
    printf '%s\n' 39.908 116.397 44 29000 > /etc/geolocation
    chown geoclue:geoclue /etc/geolocation
    chmod 0600 /etc/geolocation
    dbus-daemon --system --fork --nopidfile
    # Use the installed unit's usual D-Bus activation; do not create or edit a policy.
    if ! timeout 10s gdbus call --system --dest org.freedesktop.DBus \
        --object-path /org/freedesktop/DBus --method org.freedesktop.DBus.StartServiceByName \
        org.freedesktop.GeoClue2 0; then
        printf '%s\n' 'MING_QA_GEOCLUE_ACTIVATION=failed'
        exit 1
    fi
    printf '%s\n' 'MING_QA_GEOCLUE_ACTIVATION=ready'
else
    [ "$(ls -1 /sys/class/net | sort | paste -sd ' ')" = lo ]
fi

profile=/run/ming-glance-live
install -d -m 0700 -o ming-weather-qa -g ming-weather-qa "$profile" "$profile/runtime" "$profile/config" "$profile/home"
runuser -u ming-weather-qa -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 GTK_A11Y=always \
    XDG_RUNTIME_DIR="$profile/runtime" XDG_CONFIG_HOME="$profile/config" HOME="$profile/home" \
    XDG_CURRENT_DESKTOP=XFCE XDG_SESSION_TYPE=x11 XDG_DATA_DIRS=/usr/local/share:/usr/share \
    GSETTINGS_BACKEND=keyfile MING_TASKBAR_MODE=1 PYTHONDONTWRITEBYTECODE=1 \
    timeout --kill-after=5s 145s xvfb-run -a --server-args="-screen 0 ${screen}x24 -nolisten tcp" dbus-run-session -- /bin/sh -eu -c '
        openbox >/dev/null 2>&1 &
        wm=$!
        trap "kill $wm >/dev/null 2>&1 || :" EXIT
        ready=false
        for i in $(seq 1 60); do
            if xprop -root _NET_SUPPORTING_WM_CHECK | grep -q "0x"; then ready=true; break; fi
            sleep .1
        done
        [ "$ready" = true ]
        if [ "$1" = --disposable-public-location ]; then
            gio launch /etc/xdg/autostart/geoclue-demo-agent.desktop
        fi
        /usr/bin/python3 /opt/ming-glance-live/probe-live-widget.py "$1"
    ' fixture "$probe"

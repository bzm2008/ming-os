#!/bin/sh
# The caller must use a disposable image, --network=none, no host devices,
# and a read-only mount for the exact reviewed weather candidate.
set -eu
[ -f /.dockerenv ] && [ -r /candidate/ming-glance-weather.py ]
# Fail closed unless the container only sees its own loopback network.
[ "$(ls -1 /sys/class/net | sort | paste -sd ' ')" = lo ]
dpkg-query -W geoclue-2.0 xdg-desktop-portal xdg-desktop-portal-gtk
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

# Two separate disposable profiles. Exercise the default opt-out first;
# explicitly simulate a user's standard opt-in only in the other test profile.
run_case() {
    case_name="$1"
    profile="/run/ming-weather-qa-$case_name"
    install -d -m 0700 -o ming-weather-qa -g ming-weather-qa "$profile" "$profile/config"
    runuser -u ming-weather-qa -- env \
        XDG_RUNTIME_DIR="$profile" XDG_CONFIG_HOME="$profile/config" \
        GSETTINGS_BACKEND=keyfile XDG_CURRENT_DESKTOP=XFCE LANG=C.UTF-8 \
        timeout --kill-after=5s 75s xvfb-run -a dbus-run-session -- /bin/sh -eu -c '
            if [ "$1" = "system-location-off" ]; then
                test "$(gsettings get org.gnome.system.location enabled)" = false
                set -- --expect-system-off
            elif [ "$1" = "system-location-on" ]; then
                gsettings set org.gnome.system.location enabled true
                test "$(gsettings get org.gnome.system.location enabled)" = true
                # Xvfb has no desktop autostart. Start the same distro-supplied
                # user agent that an XFCE login would start; do not add it to
                # the allowlist or alter permissions. This profile is synthetic.
                agent=/etc/xdg/autostart/geoclue-demo-agent.desktop
                test -r "$agent"
                gio launch "$agent"
                printf "%s\n" MING_QA_GEOCLUE_DESKTOP_AGENT_LAUNCHED
                set --
            else
                exit 2
            fi
            exec /usr/bin/python3 /opt/ming-weather-qa/probe-native-location.py \
                --disposable-offline-static-fixture "$@" /candidate/ming-glance-weather.py
        ' profile "$case_name"
}
run_case system-location-off
run_case system-location-on

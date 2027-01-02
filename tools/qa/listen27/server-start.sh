# Invoked as the server container's unprivileged user, before any API calls.
# Jellyfin 10.11.5 checks all three paths against 2,147,483,647 free bytes.
set -eu
umask 077
[ "$(id -u)" = 10001 ] || exit 71
[ "${JELLYFIN_DATA_DIR:-}" = /config ] && [ "${JELLYFIN_CACHE_DIR:-}" = /cache ] || exit 72
mkdir -p /config/data || exit 73
for p in /config /config/data /cache /tmp /tones; do
    probe=$(mktemp "$p/.lab-XXXXXXXX") || exit 73
    printf 'ok' > "$probe" || exit 73
    unlink "$probe" || exit 73
done
for p in /config /config/data /cache; do
    avail=$(df -Pk "$p" | awk 'NR==2 {print $4}')
    [ "$avail" -ge 2097152 ] || exit 74
done
[ -x /jellyfin/jellyfin ] || exit 75
exec /jellyfin/jellyfin

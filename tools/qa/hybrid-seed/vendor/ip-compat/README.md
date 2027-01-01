Private compatibility dependency, not an upstream release of npm `ip`.
The original `ip@2.0.1` implementation is not included. Pinned
bittorrent-tracker 11.2.3's only usage is its UDP tracker's parse-udp.js
import and toString(uint32); the UDP tracker is disabled by design.
Version 2.0.2 is solely a local semver compatibility label for that
dependency range. Shim exports only strict numeric/4-byte IPv4 formatting,
does not classify public/private addresses, and throws other inputs.
This eliminates the affected SSRF classification function rather than
silencing its advisory. Native uTP media is unrelated to UDP tracker;
HTTPS/WSS signaling and network-level private/metadata blocking remain.

# Debian 13 fingerprint software acceptance

This is a container-only package regression, independent of the Ming OS image and login UI. It is not an acceptance test of any physical sensor, real biometric, production PolicyKit policy, LightDM session, lock screen, suspend or OTA path.

The workflow is limited to the Ming 27.0.2 integration branch and a deliberate request file `tools/qa/fprint2702/request` (`fprint-real-NN`). A networked **build** installs signed Debian trixie packages in a disposable Docker image and uses APT source indices to obtain the installed fprintd package's exact source fixtures. Only Python fixture code is extracted (none of the upstream fingerprint image files). Package versions and source archive hashes are recorded. No real accounts or host volumes/devices are passed to the container. The runtime starts with no network, no capabilities, no privilege escalation or host namespaces. Its UID 0 is confined to the disposable container in order to authenticate the synthetic image-local account against its own shadow file. The test never modifies host PAM or uses production credentials.

Debian trixie currently packages fprintd 1.94.5-2, with the libfprint 1:1.94.9-1 build setting `-Ddrivers=all`, which includes `virtual_device` and `virtual_device_storage`. Reference packages and corresponding Debian source:

- https://packages.debian.org/trixie/fprintd
- https://packages.debian.org/trixie/libpam-fprintd
- https://packages.debian.org/trixie/libfprint-2-2
- https://deb.debian.org/debian/pool/main/f/fprintd/
- https://deb.debian.org/debian/pool/main/libf/libfprint/

The official `tests/fprintd.py` test fixture starts the packaged `/usr/libexec/fprintd` on a private test system bus with upstream mock logind and PolicyKit authorization. Those mocks are expected and must not be represented as the production authorization policy. `FP_VIRTUAL_DEVICE` and the vendor-provided string-scan commands operate only within the official fixture's Unix socket. With no simulation, the actual packaged manager is checked for no devices. The real packaged `pam_fprintd.so` runs through libpam's `pam_start_confdir` with two isolated services, never through any production PAM stack. The independent `pam_unix.so` fallback checks a synthetic container-local account, wrong password and empty password. The private fingerprint service is configured with `max-tries=1 timeout=10`, as Debian's own non-default `fprintd` profile does.

The eight tests cover no hardware, synthetic enrollment and deletion (including own/cross-user authorization check and directory permissions), matching and one-mismatch PAM results, no enrollment/remote refusal, timeout, disconnection, cancellation and password fallback. Results are stored in `ming2702-fprint` (`fingerprint.json`, package and source archive identities, logs). If the official virtual driver is missing, a separate upstream mock-D-Bus PAM suite is attempted using the packaged PAM module, with its limitations preserved in the report. Mock success does not make the real virtual-driver gate pass.

The systemd unit's declared `StateDirectory=fprint`, `StateDirectoryMode=0700`, `ProtectHome=true`, and `NoNewPrivileges=true` and the disabled-by-default PAM profile are checked as packaged configuration; the container does not boot systemd, thus this does not exercise all production sandboxing directives. Actual USB sensor enrollment, matching, persistence, suspend/replug, software-stack integration into Ming OS, and physical-device compatibility require further installed-system testing.

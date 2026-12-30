# Candidate21 isolated composite acceptance

This is an **engineering QA-only branch** (`dot/qa21-feedback`), not a
release workflow. It can execute only on a hosted GitHub KVM runner for the
project repository, one exact previously built candidate and a detached
network namespace. The unmodified candidate21 bytes must independently
match their pinned image job, source, profile, ISO size and SHA-256;
source payloads are compared to a detached checkout of that source.
No product files are replaced and no supplied physical device is ever
selected or written. Only a new disposable 48 GiB system disk and two
small synthetic raw data blobs are attached; the data blobs are hotplugged
only **after** the real installer has booted and initialized its sole disk.
Each writable data fixture gets its own explicitly allocated hotplug root port, matching the accepted Q35 replacement protocol. The original attempt 52738057799 stopped in the host preparation before any feedback test; its evidence is retained independently.

The normal installed 2 GiB BIOS guest is exercised like a user, under
bounded fixture constraints:

1. Observe fresh installed owner desktop and record time including first-run
   setup. Use real context menus in the desktop grid, normal file manager
   directory and FAT fixture; validate blank Word/Excel/PowerPoint actual
   ZIP structure, collision handling, content hash, filesystem and no
   abandoned private copies.
2. Generate an inert 160 MiB-payload local DEB in the disposable guest.
   Limit the session runtime to 128 MiB, system staging anchors to 96 MiB;
   leave the final installation root and private home cache ample. Preview
   and cancel before authorization with package database unchanged; use
   the actual verified desktop PolicyKit challenge to attempt installation
   with **every** approved staging target insufficient and confirm refusal
   and unchanged source/package state. Enroll the designated new fixed
   ext4 test disk, retry through the actual UI, observe root-private stage
   mount/device and bytes, and verify successful install, payload SHA,
   package database/audit and temp cleanup independently after shutdown.
   Authorization is only the generated disposable password, entered by host
   QMP after verified exact UID/PID/command/digest/focused empty prompt.
3. In actual Store manager verify detected untrusted local DEB row and
   version cannot be falsely upgraded or removed from an unverified source.
   Install the existing offline synthetic AppImage fixture through the
   shipping helper and use actual Store handoff to compatibility manager
   for cancel/remove and retained user config/original download. No third
   party provider is downloaded or claimed verified. Flatpak/Wine or WPS
   publisher lifecycle is not certified by this fixture.
4. Open a synthetic offline Chinese browser page and DOCX via actual
   desktop entries. Confirm both real owned windows, local document
   content, observe both for 60 seconds, record MemAvailable/SwapUsed/PSI
   where provided and X11 focused window activation latency/timeout,
   never label that as input-to-photon or prove a general speed improvement.
   Record separate first boot/OOBE and fixture reboot metrics; this is a
   controlled diagnostic using small temporary filesystems, not pristine
   physical hardware or a cross-version benchmark.

Only bounded synthetic screenshots (re-encoded), fixed structured
observations and digests are uploaded, no VM disk, credentials, source
archives, application profiles or raw serial line dump. A fail is not
masked; independently observed earlier stage results remain in the report.
Candidate21 preserved its once-run failure at the second isolated session: the clean installed disk and both explicit ports were confirmed, but no first guest event appeared. Diagnostic-only follow-up records finite setup/relay/client phases and fixed post-shutdown fixture existence, does not permit any additional input or weaken any gate, and never uploads raw serial, password prompts, or system journals.
Historical candidate19 source-contract failures and the installed splash
template issue remain documented; this QA cannot authorize formal release.

The diagnostic repeat isolated the client failure precisely: fixture setup, relay binding, session login, client imports and DBus all succeeded, then `wait-ready` raised `AttributeError` because the socket address was a string and the code called `.exists()`. A `wire_ready` guard now uses pathlib and requires an actual non-symlink Unix socket; bind/sendto keep the original string. Both the readiness and failure-report branches use it. No product files or functional gates change.

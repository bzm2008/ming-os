# Optical media Secure Boot measurement

On the release branch change `request` to the successful ISO run, source commit,
SHA-256 and byte count, or change `checkpoint` to repeat a failed measurement.
The workflow downloads that one release artifact, verifies its identity and
runs without networking, guest data disks, host disks or writable ISO access.
It uses independent, disposable copies of Debian OVMF variable templates.
Only the enrolled run uses the Secure Boot firmware, protected flash and
Microsoft key databases. The separate stock UEFI control has its own template.

Read `result.json` and both per-machine JSON, PNG and serial files. A green
**measurement** for the pinned unsigned negative control means that the
firmware explicitly denied the optical loader and ordinary UEFI reached Live.
It leaves `secure_boot_live_verified` false. Timeouts, missing enrollment,
ambiguous serial messages and absent control observations fail the job.
New builds require a signed file inventory, Linux Secure Boot and lockdown
messages and the Live UI. Quiet boots may lack positive serial evidence and
must then remain unverified pending a dedicated runtime measurement.
The PE signature list alone does not authenticate a signer.

This probe does not install an OS, verify an installed ESP, attest the
initramfs or filesystem, exercise rollback or represent physical hardware.
Keep the independent package/source audit and installed-system tests separate.

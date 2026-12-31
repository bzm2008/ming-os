# Isolated OSTree boot fault acceptance

This is a test plan, not a production install. It complements the successful
disk-only cross-release BIOS test and the separate blocks/inodes preflight.
The acceptance target is the disposable Debian 13 guest's original A and a
new GPG-signed B. Only fresh image files in a hosted KVM job may be attached.
No keys or disks from a real system, no public update endpoints, no new ISO.

1. Seed A and publish synthetic signed B. Boot A from a GRUB optical
   selector that reads the menu and kernel from a different real ext4 block
   device than the sysroot. The menu contains no kernel, release, nor BLS pins
   in the selector image itself. Validate A's owner files through the booted
   deployment.
2. Clone each scenario from that exact state using QCOW overlays. Fill only
   the detached boot filesystem and witness kernel ENOSPC there with abundant
   sysroot space. Require B's pinned ref to have been fetched, the actual
   deploy to refuse with ENOSPC, and both original boot and owner state to
   survive. Require a cold working A before any repair.
3. For two independent clones, pause the real libostree loader pointer
   rename immediately before or immediately after it. Kill the guest
   process from the host only after the scoped witness. Cold-boot from only
   the normal media, and validate that the original BLS configuration or a
   complete new configuration with A still default is readable. Verify
   repository fsck, old config digest and both owner-file hashes and inodes.
4. Do not infer EFI, ESP failure, signed production OTA, or physical
   power-loss behavior from this BIOS fixture. An ESP is not an ext4 /boot.

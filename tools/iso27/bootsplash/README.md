# Ming OS 27 boot screen

The 160 × 145 transparent watermark uses the existing Ming OS emblem
(`desktop/greeter/lightdm27/art/app-mark.svg`, rendered at 100 × 100)
and a text wordmark. A small Debian Plymouth spinner on a dark teal field
moves only during boot; there is no video, sound, or timed animation delay.
The packaged two-step, text and details plugins and prompt images are
preserved so graphics fallback and password prompts remain available.

The regular Live and installed entries enable Plymouth. In the graphical
boot screen, Esc switches to startup messages via Plymouth. Normal Live
startup still has both kernel consoles; its Plymouth renderer ignores the
serial device so it can show graphics on the local screen. The Live
graphics-compatibility entry and Live “Show startup messages” entry do not
start Plymouth. The installed GRUB recovery entry and A/B text entries
also opt out; the existing A/B slot titles and IDs remain intact.

The build checks the compressed root and unpacks the shipped initramfs,
then compares the actual theme files and checks the renderers and fallback
plugins. That is a packaging guard, not a graphical boot acceptance test.

Before shipping the change, boot the exact isolated candidate on BIOS,
UEFI/Secure Boot, and the older-graphics lane. Observe successive spinner
frames, the LightDM handoff and an Esc toggle. Run the Live compatibility
and text entries; test a normal installed reboot, and boot and roll back
across A/B slots without changing root UUID selection. Verify that a
missing graphics driver and an intentionally unavailable disposable boot
device still produce usable diagnostics, and compare size and time to the
desktop against the matching baseline.

## Upgrades from 26.x / earlier 27 previews

The old active updater owns the first transition and supplies the existing
shared GRUB menu. Never replace that known-working menu before the new
slot has booted, logged in successfully and been confirmed. The new
health service asynchronously queues an independent optional migration
service. It only recognizes the saved, confirmed current slot and the
exact enrolled root/boot/kernel/initramfs paths. It promotes that slot's
existing entry (and its same-root top-level entry when present), keeps
all fallback and hardware-recovery entries byte-identical and appends its
text diagnostics. The previous slot is not promoted prematurely. The
first boot from an old version may still use its old screen; the next
cold startup can use the new theme.

Both root-owned menu files are backed up beside the originals as
non-executable, content-addressed, hidden files. Every proposed change is
syntax-checked, the confirmed slot/transaction and files are rechecked
before and after writing, and renames are atomic. A transient error
attempts restoration from exact pre-edit bytes without altering another
writer's changed content. A crash between renames leaves either the old
valid shared menu or the verified new one; the next confirmed-health run
can safely finish. Unrecognized legacy menus keep their existing behavior.
This optional service cannot change the recorded health/rollback state
and does not regenerate EFI, alter GRUB environment, or replace kernels.

Require a real disposable old-version to new-version OTA: preserve the
old boot menu through the first new-slot boot, verify its successful
login and confirmed transaction, read both backups and both slot UUID
entries after migration, reboot the new slot and witness the animation,
then exercise the existing controlled rollback/previous-slot path.
A second upgrade should demonstrate opposite-slot promotion without
changing the previous or diagnostic entries. Source fixtures alone do
not establish this cross-version acceptance.

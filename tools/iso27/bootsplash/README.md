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

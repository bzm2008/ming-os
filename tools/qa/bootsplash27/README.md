# QA-only boot-animation witness

No request pin is provided until the image job has succeeded and the parent
has authorized the run. The separate QA branch receives a single line:
`<successful image run ID> <exact product commit> <ISO SHA256> <ISO bytes>`.
It must descend from the exact product commit. The workflow is push-triggered
only on that QA branch and request path. It neither builds an ISO nor
publishes anything. Full ISO artifacts stay on disposable CI runners, not
on the Mac.

- BIOS and ordinary UEFI each have three short optical phases: normal
  animation with actual keypress Esc, explicit graphics compatibility with
  Cairo proof, and the text diagnostics menu with a serial command line
  witness. Continue to the installer in each case, without selecting a disk.
- Secure UEFI uses the existing protected-enrolled VM and fresh install
  harness (one installation only), instruments boot and disk-only first
  login, then reuses verified EFI/lockdown/root proof and signed disk
  readback. It does not run the four main app/loop lanes.
- Whole unmodified QMP screen frames are saved only if the actual product
  watermark agrees and the loading indicator changes on two distinct
  samples. A static branded frame, altered-by-unrelated-motion frame, or
  synthetic preview is not acceptance. Text proof requires actual startup
  messages after Esc or the menu action, not just disappearance of the logo.
- The raw serial files are retained only from these offline disposable
  guests; no account form, password input, disk image or private file
  enters the public verification artifacts.
- This does not simulate an OTA or claim physical-hardware acceptance.
  Candidate A/B activation and rollback are tested in the existing separate
  OTA/preservation lanes against the exact relevant source/target media.

A missed fast animation window is an incomplete witness, not evidence of
a defect nor a pass. A failed mode retains other independent results and
the QA matrix does not fail-fast; inspect PNGs, receipts and boot messages
before deciding whether timing needs a narrower retry.

## Existing same-disk preservation experiment

The separate QA-only preservation patch opts in when the reviewed product
source includes `tools/iso27/bootsplash/migrate-menu.py`; the existing image
pin must still match. The read-only fixture in B verifies the shipped
helper bytes. Before confirmation, all previous menu and kernel/initrd
hashes must match, and no appearance-migration backups may exist, including
during the intentional power cut and rejected boot. The successful
production confirmation is followed by an observation-only wait for its
independent migration service, before the pre-existing one-shot A return.

The powered-off disk evidence reverses precisely the allowed B normal
flag change, the identical B text-diagnostics clone, and the same-root
top-level change if applicable. It demands exact equality with the
original shared menu and old inactive-root template, verifies both
content-addressed root-owned backups, and independently checks slot A/B
root, boot, kernel and initrd paths. All other entries, especially A's
hardware recovery entries, remain byte-exact. A's original kernel and
initrd remain under the unmodified original digest gate. Returned A and
persisted B must continue to have the same validated delta.

QMP samples the persisted B cold startup before authentication, and saves
only a matched two-frame branded animation. The normal continuity result
still records if the transient visual window was missed; that is not
animation acceptance. The existing interrupted staging, health-rejected
candidate, user profile continuity, one-shot return, saved target,
cryptographic identity, secondary device and original account checks
remain mandatory. None of these checks writes the GRUB menu.

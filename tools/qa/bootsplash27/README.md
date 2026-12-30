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

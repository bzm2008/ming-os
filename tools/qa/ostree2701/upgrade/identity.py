"""Immutable two-image identities and strictly derived, one-shot GRUB addon."""
import sys

PATCH = ("52952548523", "5669ed59e2f33d0004cc076e3dfb1892e824be9c",
         "74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a", 1860415488)
BUILD = "2701-release-5669ed59e2f3-20261231T110035Z"
ACCOUNT = "9410cc92c0adcc66dbe8a45f9e9c7700cc695c9512f2c3a930fcb612a608e43d"
COMPAT = "3e3fa70eec0dc842dd345f734a815910b6f8132a10cb604aa1ffa16ff9c6db36"
CONFIG = ("/etc/ming-version", "/etc/ming-update/state-compat.json", "/etc/ming-update/ota-release.minisign.pub",
          "/etc/lightdm/lightdm.conf.d/50-ming.conf", "/usr/local/bin/ming-settings",
          "/usr/local/sbin/ming-slot-users", "/usr/libexec/ming-owner-init")
STATUS = "/var/lib/dpkg/status"
REF = "ming/amd64/qa/27.0.1"
OLD = "ming/amd64/qa/27.0.0"


def menu(ids, text):
    from contract import bls, menu as checked_menu
    checked_menu(ids, text)  # UUID uniqueness, boot-pair binding and strict karg allowlist.
    link, linux, initrd = bls(text, ids["B"])
    # Debian 41_custom sources this at the end of the ORIGINAL grub.cfg.
    # No write to the installed /grub/grubenv. No replacement of default A.
    # A partially written/invalid token, missing B or failed consume falls
    # through to the installer's menu. No QA entry exists without a valid token.
    return f"""insmod serial
serial --unit=0 --speed=115200 --word=8 --parity=no --stop=1
terminal_output --append serial
echo MING_TREE_BIOS
set qa_choice=
set qa_next=
if search --no-floppy --fs-uuid --set=qa_root {ids['B']}; then
    if load_env -f ($qa_root)/boot/grub/grubenv qa_next; then
        if [ "$qa_next" = "reject" -o "$qa_next" = "trial" ]; then
            set qa_wanted=$qa_next
            set qa_next=
            if save_env -f ($qa_root)/boot/grub/grubenv qa_next; then
                set qa_next=invalid
                if load_env -f ($qa_root)/boot/grub/grubenv qa_next; then
                    if [ -z "$qa_next" ]; then
                        set qa_choice=$qa_wanted
                        echo MING_TREE_CONSUMED
                    fi
                fi
            fi
        fi
    fi
fi
if [ -n "$qa_choice" ]; then
    set timeout=0
    set default=ming-qa-tree
    if [ "$qa_choice" = "reject" ]; then
        set qa_reject=1
    else
        set qa_reject=0
    fi
    export qa_reject
    menuentry 'Ming isolated OSTree trial' --id 'ming-qa-tree' {{
        echo MING_TREE_PICK_B
        search --no-floppy --fs-uuid --set=root {ids['B']}
        linux {linux} root=UUID={ids['B']} rw quiet ostree={link} ming.reject=$qa_reject
        initrd {initrd}
    }}
else
    echo MING_TREE_PICK_A
fi
"""


if __name__ == "__main__":
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "installed"))
    from contract import PIN
    if sys.argv[1:] not in (["old"], ["new"]):
        raise SystemExit(2)
    print(*(PIN if sys.argv[1] == "old" else PATCH))

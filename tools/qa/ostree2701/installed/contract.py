"""The test accepts only this image and a fresh four-filesystem installation."""
import re

PIN = ("52780378400", "aea70b2b6331f1e987dbbbea2c61446636e960e2",
       "174185e33d284719b9a2bc6b987758f1a06419c4bee7518f564769b6436a9da4", 1860247552)
ID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
HASH = r"[0-9a-f]{64}"
LINK = rf"/ostree/boot\.[01]/ming/{HASH}/0"
FILES = ("/usr/bin/ming-wm", "/usr/local/bin/ming-files", "/etc/ming-os-build.json")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def volumes(layout):
    require(layout["schema"] == 1 and layout["layout"] == "ming-ab-v1"
            and set(layout["slots"]) == {"A", "B"}, "not a fresh A/B layout")
    result = {k: layout["slots"][k]["uuid"] for k in ("A", "B")}
    result.update({k: layout[k]["uuid"] for k in ("boot", "home")})
    require(len(set(result.values())) == 4 and all(re.fullmatch(ID, value) for value in result.values()),
            "unsafe volume identities")
    return result


def bls(text, root):
    fields = {}
    require(re.fullmatch(ID, root), "unsafe root identifier")
    for line in text.splitlines():
        if line and not line.startswith("#"):
            key, value = line.split(None, 1)
            require(key not in fields and key in {"title", "version", "options", "linux", "initrd",
                                                 "aboot", "abootcfg"}, "unexpected BLS")
            fields[key] = value
    require(fields["version"] == "1", "unexpected priority")
    args = fields["options"].split()
    link, = [a[7:] for a in args if a.startswith("ostree=")]
    require(re.fullmatch(LINK, link) and sorted(args) == sorted(["root=UUID=" + root, "rw", "quiet",
                                                               "ostree=" + link]), "unexpected options")
    paths = []
    for key, kind in (("linux", "vmlinuz-"), ("initrd", "initramfs-")):
        value = fields[key]
        require(re.fullmatch(rf"/(?:boot/)?ostree/ming-{link.split('/')[-2]}/{kind}[0-9A-Za-z.+-]+",
                             value), "unexpected boot file")
        paths.append("/boot/" + re.sub(r"^/boot/", "/", value).lstrip("/"))
    return link, *paths


def menu(ids, data):
    link, kernel, initrd = bls(data, ids["B"])
    require(set(ids) == {"boot", "home", "A", "B"} and len(set(ids.values())) == 4
            and all(re.fullmatch(ID, value) for value in ids.values()), "invalid UUID")
    return f"""set timeout=0
set default=old
set next_entry=missing
if ! load_env -f /boot/grub/grubenv next_entry; then halt; fi
if [ -n "$next_entry" ]; then
    if [ "$next_entry" != "reject" -a "$next_entry" != "trial" ]; then halt; fi
    set default=$next_entry
    set next_entry=
    if ! save_env -f /boot/grub/grubenv next_entry; then halt; fi
    set next_entry=missing
    if ! load_env -f /boot/grub/grubenv next_entry; then halt; fi
    if [ -n "$next_entry" ]; then halt; fi
    echo MING_TREE_CONSUMED
fi
menuentry 'Ming OS original A' --id 'old' {{
    echo MING_TREE_PICK_A
    search --no-floppy --fs-uuid --set=root {ids['boot']}
    linux /ming-slots/A/vmlinuz root=UUID={ids['A']} ro quiet
    initrd /ming-slots/A/initrd.img
}}
""" + "".join(f"""menuentry 'Ming OS OSTree B {kind}' --id '{kind}' {{
    echo MING_TREE_PICK_B
    search --no-floppy --fs-uuid --set=root {ids['B']}
    linux {kernel} root=UUID={ids['B']} rw quiet ostree={link} ming.reject={flag}
    initrd {initrd}
}}
""" for kind, flag in (("reject", 1), ("trial", 0)))

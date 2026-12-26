"""Complete missing installation messages in the pinned upstream Chinese catalogue.

This runs only in the image builder. The default translation is compiled into
Calamares, which prefers a full locale catalogue in its app data directory.
Keep the source with the compiled copy. Don't register an incomplete override.
"""
from collections import Counter
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET

UPSTREAM = "https://raw.githubusercontent.com/calamares/calamares/v3.3.14/lang/calamares_zh_CN.ts"
PIN = "2639827c281833c4305ece3a35ee757a4f9d4716136cddcc339eb1ed39e4dfdf"

# In the order of unfinished messages within the digest-pinned context.
TEXT = {
    "PartitionViewStep": (
        "保留其他操作系统，并安装 %1",
        "在磁盘 <strong>%2</strong>（%3）上保留其他操作系统，并安装 %1",
        '<strong><font color="#A32D26">将清空磁盘 %2（%3）上的全部数据，无法撤销。</font></strong>随后安装 %1。',
        "将用 %1 <strong>替换</strong>磁盘 <strong>%2</strong>（%3）上选定的分区。该分区原有数据将被删除。",
        "在磁盘 <strong>%1</strong>（%2）上按手动设置分区",
    ),
    "ResizePartitionJob": (
        "将分区 <strong>%1</strong> 从 %2 MiB 调整为 <strong>%3 MiB</strong>",
        "正在将分区 %1 从 %2 MiB 调整为 %3 MiB…",
    ),
    "ResizeVolumeGroupJob": (
        "将卷组 %1 从 %2 调整为 %3",
        "将卷组 <strong>%1</strong> 从 %2 调整为 <strong>%3</strong>",
        "正在将卷组 %1 从 %2 调整为 %3…",
    ),
    "SetPartFlagsJob": (
        "清除分区 <strong>%1</strong> 的标记",
        "清除 %1 MiB 的 <strong>%2</strong> 分区的标记",
        "清除新分区的标记",
        "将分区 <strong>%1</strong> 的标记设为 <strong>%2</strong>",
        "将 %1 MiB 的 <strong>%2</strong> 分区标记为 <strong>%3</strong>",
        "将新分区标记为 <strong>%1</strong>",
        "正在清除分区 <strong>%1</strong> 的标记…",
        "正在清除 %1 MiB 的 <strong>%2</strong> 分区的标记…",
        "正在清除新分区的标记…",
        "正在将分区 <strong>%1</strong> 的标记设为 <strong>%2</strong>…",
        "正在将 %1 MiB 的 <strong>%2</strong> 分区标记为 <strong>%3</strong>…",
        "正在将新分区标记为 <strong>%1</strong>…",
    ),
    "TarballRunner": ("归档解压设置无效", "从归档中提取文件 %1"),
    "UnpackFSCJob": ("展开文件系统",),
    "UnsquashRunner": ("压缩文件系统的解压设置无效", "解压文件 %1"),
}


def localize(raw):
    if hashlib.sha256(raw).hexdigest() != PIN:
        raise ValueError("Unexpected installer translation catalogue")
    tree = ET.fromstring(raw)
    assert tree.get("language") == "zh_CN"
    localized = set()
    for context in tree.findall("context"):
        name = context.findtext("name")
        if name not in TEXT:
            continue
        pending = [msg for msg in context.findall("message")
                   if msg.find("translation").get("type") == "unfinished"]
        translations = TEXT[name]
        assert len(pending) == len(translations), name
        assert name not in localized
        localized.add(name)
        for msg, chinese in zip(pending, translations):
            original = msg.findtext("source")
            if ("<strong>Erase</strong>" in original) != ("将清空磁盘" in chinese):
                raise ValueError("Incorrect disk action")
            if Counter(re.findall(r"%[0-9]+", original)) != Counter(re.findall(r"%[0-9]+", chinese)):
                raise ValueError("Installer variable mismatch")
            field = msg.find("translation")
            del field.attrib["type"]
            field.text = chinese
    assert localized == set(TEXT)
    return ET.tostring(tree, encoding="utf-8", xml_declaration=True)


def fetch():
    for attempt in range(4):
        try:
            with urllib.request.urlopen(UPSTREAM, timeout=25) as response:
                return response.read(2 * 1024**2)
        except OSError:
            if attempt == 3:
                raise
            time.sleep(2 + attempt)


def install(root):
    if not (Path("/.dockerenv").is_file() and root == Path("/target")
            and (root/"tmp/ming-build/iso27/.building").is_file()):
        raise SystemExit("Outside disposable image builder")
    version = subprocess.check_output(["chroot", str(root), "dpkg-query", "-W",
                                       "-f=${Version}", "calamares"], universal_newlines=True)
    if version.split("-")[0] != "3.3.14":
        raise SystemExit("Recheck installer translations for "+version)
    lang = root/"usr/share/calamares/lang"
    lang.mkdir(parents=True, exist_ok=True)
    source = lang/"calamares_zh_CN.ts"
    source.write_bytes(localize(fetch()))
    compiled = source.with_suffix(".qm")
    subprocess.run(["/usr/lib/qt6/bin/lrelease", "-nounfinished", str(source),
                    "-qm", str(compiled)], check=True)
    assert compiled.stat().st_size > 32000
    (lang/"MING-SOURCE.txt").write_text(
        "Calamares 3.3.14 Simplified Chinese catalogue\n"+UPSTREAM+"\nSHA256 "+PIN+
        "\nMing OS completes the disk confirmation and filesystem progress messages.\n"
        "See /usr/share/doc/calamares/copyright for the upstream license.\n")


if __name__ == "__main__":
    install(Path(sys.argv[1]))

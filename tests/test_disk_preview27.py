"""Installer and first-run enumeration must be read only, even on errors."""
from pathlib import Path
import json
import runpy
import subprocess
from unittest.mock import patch

import pytest


preview = runpy.run_path(str(Path(__file__).parents[1] / "assets/ming_disk_preview.py"))


def test_partitions_are_grouped_without_labels_or_identifiers():
    data = {"schema": 1,
            "disks": [{"path": "/dev/nvme0n1", "size": 1000, "transport": "nvme",
                       "partition_table": "gpt", "removable": False},
                      {"path": "/dev/sda", "size": 2000, "transport": "usb",
                       "partition_table": "mbr", "removable": True}],
            "volumes": [{"disk": "/dev/sda", "path": "/dev/sda1", "size": 1800,
                         "filesystem": "ntfs", "reason": "请先在 Windows 中完全关机",
                         "label": "private-label", "uuid": "private-id"}]}
    with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 0, stdout=json.dumps(data).encode())) as action:
        rows = preview["inventory"]()
    assert action.call_args.args[0] == ["/usr/local/bin/ming-storage-plan", "inventory"]
    assert action.call_count == 1
    assert [row[0] for row in rows] == [True, True, False]
    assert "NTFS" in rows[-1][1] and rows[1][-1] == "MBR"
    assert "private-" not in str(rows)


def test_unknown_inventory_is_not_presented_as_empty():
    for data in ({"schema": 2}, {"schema": 1, "error": "设备离线"}):
        with pytest.raises(ValueError):
            preview["disk_rows"](data)
    assert not preview["disk_rows"]({"schema": 1, "disks": [], "volumes": []})

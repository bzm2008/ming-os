"""Dock 只修改用户选择的单个键，保留其他组件的设置和未知键。"""

import json
import os
from pathlib import Path
import tempfile

from .oobe_launch import settings_path


def write_dock_option(name, value):
    path = Path(settings_path())
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    if not isinstance(data, dict) or not isinstance(data.get("dock", {}), dict):
        raise ValueError("无法识别现有 Dock 设置")
    data.setdefault("dock", {})[name] = value
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w",
                                     encoding="utf-8") as stream:
        temp = Path(stream.name)
        try:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)

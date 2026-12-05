"""User-selected browser citations; no background browsing or model access."""
import json
import os
from pathlib import Path
import stat
import subprocess

from .core import WorkbenchError

LAUNCHER = "/usr/bin/ming-browserctl"
API = "os.ming.browser.v1"
CITATION = "os.ming.browser.citation.v1"
LIMIT = 32_768
SESSION_ENV = ("HOME", "LANG", "LC_ALL", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
               "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "XDG_DATA_HOME",
               "XDG_CONFIG_HOME", "XDG_CACHE_HOME")

MESSAGES = {
    "user_declined": "已取消，未打开网页。",
    "invalid_url": "来源链接不符合浏览器的安全打开规则。",
    "no_desktop_session": "需要在 Ming OS 桌面会话打开来源。",
    "approval_unavailable": "没有收到桌面确认，未打开网页。",
    "browser_unavailable": "无法启动 Ming 浏览器。",
}


def _request(operation, body, run):
    env = {key: os.environ[key] for key in SESSION_ENV if key in os.environ}
    env["PATH"] = "/usr/bin:/bin"
    try:
        call = run([LAUNCHER, operation], input=body, stdout=subprocess.PIPE,
                   stderr=subprocess.DEVNULL, env=env,
                   timeout=93 if operation == "open-link" else 5, check=False)
    except FileNotFoundError as exc:
        raise WorkbenchError("请先安装支持网页摘录的 Ming 浏览器。") from exc
    except subprocess.TimeoutExpired as exc:
        raise WorkbenchError("没有收到浏览器回应。") from exc
    try:
        if len(call.stdout) > LIMIT:
            raise ValueError
        reply = json.loads(call.stdout)
        if not isinstance(reply, dict) or reply.get("schema") != API:
            raise ValueError
    except (ValueError, RecursionError) as exc:
        raise WorkbenchError("无法识别浏览器返回的数据。") from exc
    if call.returncode != 0 or reply.get("ok") is not True:
        code = reply.get("error")
        raise WorkbenchError(MESSAGES.get(code, "这不是可导入的 Ming 浏览器摘录。")
                             if isinstance(code, str) else "浏览器拒绝了此请求。")
    result = reply.get("result")
    if not isinstance(result, dict):
        raise WorkbenchError("浏览器没有返回可用结果。")
    return result


def read_citation(path, run=subprocess.run):
    # The user picks a regular local file; do not follow links or read streams/devices.
    try:
        descriptor = os.open(Path(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
                raise WorkbenchError("请选择不超过 32 KB 的网页摘录 JSON 文件。")
            data = file.read(LIMIT + 1)
    except OSError as exc:
        raise WorkbenchError("无法读取选择的摘录文件。请选择普通本地文件。") from exc
    if not data or len(data) > LIMIT:
        raise WorkbenchError("摘录文件为空或超过 32 KB。")
    record = _request("validate-citation", data, run)
    if record.get("schema") != CITATION:
        raise WorkbenchError("暂不支持这份摘录的版本。")
    return record


def open_source(record, run=subprocess.run):
    url = record["source"]["url"]
    data = json.dumps({"schema": API, "url": url}).encode()
    result = _request("open-link", data, run)
    if result.get("launch_requested") is not True or result.get("url") != url:
        raise WorkbenchError("浏览器未确认收到打开请求。")


def import_citation(library, record):
    source, quote = record["source"], record["quote"]
    title = "网页摘录 · " + " ".join(source["title"].split())[:91]
    blocks = [{"style":"heading", "text":"网页摘录"},
              {"style":"paragraph", "text":quote["text"]},
              {"style":"paragraph", "text":"来源：" + source["url"]}]
    if quote["truncated"]:
        blocks.append({"style":"paragraph", "text":"提示：这份摘录已截断，不是全文。"})
    return library.create("docx", title, {"blocks":blocks})

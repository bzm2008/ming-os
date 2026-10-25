"""`ming-tokens-gen` 的命令行入口、原子写入与 watch 模式。

职责边界：本模块只做**I/O 编排** —— 读 settings、调 `gen.build_tokens()`、把
结果原子地写到 `~/.cache/ming/`。所有视觉数值都在 `tokens.py`（契约逐行转写）
与 `gen.py`（组装/覆盖）里，本文件不含任何常量。

契约依据：docs/design/ming-desktop-config-schema.md
  - §5.1（652–670）：产物路径 `~/.cache/ming/tokens.css` / `tokens.json`
  - §5.9 规则 6（§5.9）：生成必须 ≤50 ms，超时保留旧文件并记 warning
  - §5.9 规则 8：生成失败 → **不覆盖**旧文件（桌面始终有一套可用令牌）

原子性：写 `<file>.tmp` → `os.replace()`（同目录 rename 在 POSIX 上是原子操作），
因此任何时刻读到的都是"全新"或"全旧"的完整文件，不存在半截文件。
"""

from __future__ import annotations

import argparse
import errno
import os
import pathlib
import sys
import time
from typing import Callable, Dict, List, Optional, Tuple

from . import gen
from .settings import Settings, default_out_dir, default_settings_path, load_settings

CSS_NAME = "tokens.css"
JSON_NAME = "tokens.json"
GTK3_NAME = "tokens-gtk3.css"
GTK414_NAME = "tokens-gtk414.css"

WATCH_POLL_SECONDS = 0.200      # 任务书要求：轮询 200ms
GENERATE_BUDGET_MS = 50.0       # 契约 §5.9 规则 6


# ---------------------------------------------------------------------------
# 原子写入
# ---------------------------------------------------------------------------
def atomic_write_text(path: pathlib.Path, text: str) -> None:
    """写 `<path>.tmp` → flush → fsync → `os.replace()`（原子）。

    不在 tmp 里留时间戳/随机量：同一输入重复写入得到逐字节相同的目标文件
    （契约 §5.9 规则 5 的幂等要求）。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)  # POSIX rename：原子，读者不会看到半截文件


# ---------------------------------------------------------------------------
# 生成 + 落盘
# ---------------------------------------------------------------------------
def generate_once(
    settings_path: Optional[pathlib.Path] = None,
    out_dir: Optional[pathlib.Path] = None,
    log: Optional[Callable[[str], None]] = None,
) -> Dict[str, object]:
    """生成一次并原子写入。返回摘要 dict（供 CLI 打印 / watch 复用）。"""
    settings_path = pathlib.Path(settings_path) if settings_path else default_settings_path()
    out_dir = pathlib.Path(out_dir) if out_dir else default_out_dir()
    say = log or (lambda _msg: None)

    started = time.perf_counter()
    settings = load_settings(str(settings_path))
    built = gen.build_tokens(settings)

    css_text = built["css"]
    json_text = built["json_text"]
    gtk3_text = built["gtk3_css"]
    gtk414_text = built["gtk414_css"]

    # 契约 §5.9 规则 8：生成失败不覆盖旧文件。先做自检再落盘 ——
    # 括号平衡 + 令牌总数 98，任一不满足就抛错，旧文件原封不动。
    _assert_sane(css_text, built["json"])

    atomic_write_text(out_dir / CSS_NAME, css_text)
    atomic_write_text(out_dir / JSON_NAME, json_text)
    atomic_write_text(out_dir / GTK3_NAME, gtk3_text)
    atomic_write_text(out_dir / GTK414_NAME, gtk414_text)

    elapsed_ms = (time.perf_counter() - started) * 1000.0
    if elapsed_ms > GENERATE_BUDGET_MS:
        say(
            "warning: 生成耗时 %.1f ms，超过契约 §5.9 规则 6 的 50 ms 预算" % elapsed_ms
        )

    meta = built["json"]["_meta"]
    return {
        "settings": settings,
        "settings_path": settings_path,
        "out_dir": out_dir,
        "css_path": out_dir / CSS_NAME,
        "json_path": out_dir / JSON_NAME,
        "gtk3_path": out_dir / GTK3_NAME,
        "gtk414_path": out_dir / GTK414_NAME,
        "css_token_total": meta["css_token_total"],
        "counts": meta["counts"],
        "care_changes": built["changes"],
        "gaps": built["gaps"],
        "warnings": built["warnings"],
        "elapsed_ms": elapsed_ms,
    }


def _assert_sane(css_text: str, json_payload: Dict[str, object]) -> None:
    """落盘前的廉价自检（契约 §5.9 规则 2：所有令牌必须输出）。"""
    if css_text.count("{") != css_text.count("}"):
        raise RuntimeError(
            "生成的 CSS 括号不平衡（%d 个 { / %d 个 }），拒绝覆盖旧文件"
            % (css_text.count("{"), css_text.count("}"))
        )
    total = json_payload["_meta"]["css_token_total"]
    if total != 98:
        raise RuntimeError(
            "令牌总数 %d ≠ 98（契约 §5.9 规则 2 要求全部输出），拒绝覆盖旧文件" % total
        )


# ---------------------------------------------------------------------------
# watch：inotify 优先，退化为 200ms 轮询
# ---------------------------------------------------------------------------
def _watch_inotify(path: pathlib.Path, on_change: Callable[[], None]) -> bool:
    """用 Linux inotify 监听单个文件的**所在目录**（编辑器多为 rename 落盘）。

    返回 True 表示已接管监听（阻塞直到 KeyboardInterrupt）；返回 False 表示
    当前平台不可用，调用方应退化为轮询。用 ctypes 直接调 libc，避免依赖
    pyinotify（目标系统未必装了它）。
    """
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes
        import ctypes.util
        import select
        import struct
    except Exception:
        return False

    libc_name = ctypes.util.find_library("c")
    if not libc_name:
        return False
    libc = ctypes.CDLL(libc_name, use_errno=True)

    IN_NONBLOCK = 0o4000
    IN_CLOSE_WRITE = 0x00000008
    IN_MODIFY = 0x00000002
    IN_MOVED_TO = 0x00000080
    IN_CREATE = 0x00000100
    IN_ATTRIB = 0x00000004
    IN_DELETE_SELF = 0x00000400
    IN_IGNORED = 0x00008000
    WATCH_MASK = (
        IN_CLOSE_WRITE | IN_MODIFY | IN_MOVED_TO | IN_CREATE | IN_ATTRIB
        | IN_DELETE_SELF | IN_IGNORED
    )

    try:
        fd = libc.inotify_init1(IN_NONBLOCK)
        if fd < 0:
            return False
    except AttributeError:
        return False

    directory = path.parent if path.parent.exists() else pathlib.Path(".")
    wd = libc.inotify_add_watch(fd, str(directory).encode(), WATCH_MASK)
    if wd < 0:
        os.close(fd)
        return False

    target = path.name.encode()
    event_struct = "iIII"  # struct inotify_event: wd, mask, cookie, len
    try:
        while True:
            ready, _, _ = select.select([fd], [], [], 1.0)
            if not ready:
                continue
            data = os.read(fd, 4096)
            offset = 0
            while offset + 16 <= len(data):
                _wd, mask, _cookie, length = struct.unpack_from(event_struct, data, offset)
                offset += 16 + length
                name = data[offset - length:offset].split(b"\x00", 1)[0] if length else b""
                if name and name != target:
                    continue
                if mask & (IN_CLOSE_WRITE | IN_MODIFY | IN_MOVED_TO | IN_CREATE | IN_ATTRIB):
                    on_change()
    except KeyboardInterrupt:
        pass
    finally:
        os.close(fd)
    return True


def _watch_poll(path: pathlib.Path, on_change: Callable[[], None]) -> None:
    """200ms 轮询兜底：以 (mtime_ns, size) 作为指纹，变了就重新生成。"""
    def fingerprint() -> Optional[Tuple[int, int]]:
        try:
            stat = path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    last = fingerprint()
    try:
        while True:
            time.sleep(WATCH_POLL_SECONDS)
            current = fingerprint()
            if current != last:
                last = current
                on_change()
    except KeyboardInterrupt:
        pass


def watch(
    settings_path: Optional[pathlib.Path] = None,
    out_dir: Optional[pathlib.Path] = None,
    log: Optional[Callable[[str], None]] = None,
) -> int:
    """先立即生成一次，然后监听 settings.json 变化并重新生成。"""
    settings_path = pathlib.Path(settings_path) if settings_path else default_settings_path()
    say = log or (lambda _msg: print(_msg, flush=True))

    def regenerate() -> None:
        try:
            result = generate_once(settings_path, out_dir, log=log)
            say(
                "regenerated: %s（%d 个令牌，%.1f ms）"
                % (result["css_path"], result["css_token_total"], result["elapsed_ms"])
            )
        except Exception as exc:  # 契约 §5.9 规则 8：失败保留旧文件，不崩
            say("error: 生成失败，保留旧文件：%s" % exc)

    regenerate()
    say("watching %s（inotify 优先，退化 200ms 轮询）" % settings_path)

    if _watch_inotify(settings_path, regenerate):
        return 0
    _watch_poll(settings_path, regenerate)
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ming-tokens-gen",
        description="生成 Ming OS 设计令牌（契约 %s %s）" % (gen.CONTRACT, gen.CONTRACT_SECTION),
    )
    parser.add_argument(
        "--settings",
        metavar="PATH",
        default=None,
        help="settings.json 路径（默认 ~/.config/ming/settings.json）",
    )
    parser.add_argument(
        "--out-dir",
        metavar="DIR",
        default=None,
        help="输出目录（默认 ~/.cache/ming）",
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="监听 settings.json 变化并重新生成",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="只在出错时输出",
    )
    parser.add_argument(
        "--version",
        action="version",
        version="%s %s" % (gen.GENERATOR_NAME, gen.GENERATOR_VERSION),
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    settings_path = pathlib.Path(args.settings) if args.settings else None
    out_dir = pathlib.Path(args.out_dir) if args.out_dir else None

    def say(message: str) -> None:
        if not args.quiet:
            print(message, flush=True)

    if args.watch:
        return watch(settings_path, out_dir, log=None if not args.quiet else (lambda _m: None))

    try:
        result = generate_once(settings_path, out_dir, log=say)
    except Exception as exc:
        print("ming-tokens-gen: 生成失败，旧文件未改动：%s" % exc, file=sys.stderr)
        return 1

    say("settings: %s" % result["settings_path"])
    say("wrote:    %s" % result["css_path"])
    say("wrote:    %s" % result["json_path"])
    say("wrote:    %s" % result["gtk3_path"])
    say("wrote:    %s" % result["gtk414_path"])
    say(
        "tokens:   %d（%s）"
        % (
            result["css_token_total"],
            " ".join("%s=%d" % (k, v) for k, v in result["counts"].items()),
        )
    )
    say("care:     %d 个覆盖" % len(result["care_changes"]))
    for warning in result["warnings"]:
        print("warning: %s" % warning, file=sys.stderr)
    for gap in result["gaps"]:
        print("gap: %s" % gap, file=sys.stderr)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

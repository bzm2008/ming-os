#!/usr/bin/python3 -I
"""Structured, user-facing hardware diagnostics for Ming OS."""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def run_command(command, timeout=2):
    # All probes are local. Never allow the X11 utilities to connect to a
    # remote display, nor inherit e.g. a user-provided D-Bus TCP address.
    environment = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C",
                   "MESA_SHADER_CACHE_DISABLE": "true"}
    if command[0] in ("glxinfo", "xrandr"):
        display = os.environ.get("DISPLAY", "")
        if not re.fullmatch(r":\d+(?:\.\d+)?", display):
            return 126, "", ""
        environment["DISPLAY"] = display
        for key in ("HOME", "XAUTHORITY", "XDG_RUNTIME_DIR"):
            if os.environ.get(key):
                environment[key] = os.environ[key]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=timeout, env=environment)
        return result.returncode, result.stdout.decode("utf-8", "replace").strip(), ""
    except subprocess.TimeoutExpired:
        return 124, "", ""
    except OSError:
        return 126, "", ""


MING_LEGACY_INTEL_XORG_HEADER = "# Managed by Ming OS legacy Intel Xorg setup"
KNOWN_DRM_DRIVERS = ("i915", "amdgpu", "radeon", "nouveau", "zx", "zhaoxin")


class HardwareStatus:
    def __init__(self, runner=run_command, render_nodes=None,
                 xorg_config_path=None, render_access=None, xorg_log_reader=None):
        self.runner = runner
        self.render_nodes = render_nodes or (lambda: sorted(Path("/dev/dri").glob("renderD*")))
        self.xorg_config_path = Path(xorg_config_path or "/etc/X11/xorg.conf.d/20-intel.conf")
        self.render_access = render_access or self._can_access_render_node
        self.xorg_log_reader = xorg_log_reader or self._read_xorg_logs
        self.deadline = None

    def _run(self, command, timeout=2):
        if self.deadline is not None:
            timeout = min(timeout, self.deadline - time.monotonic())
            if timeout <= 0:
                return 124, "", ""
        try:
            rc, output, error = self.runner(command, timeout=timeout)
            if not isinstance(output, str) or len(output) > 512 * 1024:
                return 126, "", ""
            return rc, output if rc == 0 else "", error
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            return 126, "", ""

    @staticmethod
    def _gpu_block(lspci_output):
        blocks, current = [], []
        for line in (lspci_output or "").splitlines():
            if line and not line[0].isspace():
                if current:
                    blocks.append(current)
                current = [line]
            elif current:
                current.append(line)
        if current:
            blocks.append(current)
        for block in blocks:
            text = "\n".join(block)
            if re.search(r"VGA compatible controller|3D controller|Display controller", text, re.I):
                return text
        return ""

    @staticmethod
    def _gpu_model(block):
        header = (block or "").splitlines()
        if not header:
            return "未检测到显卡"
        return re.sub(r"^[0-9a-f:.]+\s+(?:VGA compatible controller|3D controller|Display controller):\s*",
                      "", header[0], flags=re.I)

    @staticmethod
    def _codec_state(vainfo_output, names):
        # A codec can be advertised for encoding alone. Only the VLD entry
        # point promises decoding. Older inventory snapshots have bare profiles.
        lines = (vainfo_output or "").splitlines()
        detailed = any("VAEntrypoint" in line for line in lines)
        return "available" if any(
            (not detailed or "VAEntrypointVLD" in line) and any(re.search(name, line, re.I) for name in names)
            for line in lines) else "unsupported"

    @staticmethod
    def _can_access_render_node(path):
        return os.access(path, os.R_OK | os.W_OK)

    def _legacy_intel_config_present(self):
        try:
            config = self.xorg_config_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        return MING_LEGACY_INTEL_XORG_HEADER in config or all(re.search(pattern, config, re.M)
                                                               for pattern in (
            r'^\s*Identifier\s+"Intel Graphics"\s*$',
            r'^\s*Driver\s+"intel"\s*$',
            r'^\s*Option\s+"TearFree"\s+"true"\s*$',
            r'^\s*Option\s+"AccelMethod"\s+"sna"\s*$',
            r'^\s*Option\s+"DRI"\s+"3"\s*$',
            r'^\s*Option\s+"TripleBuffer"\s+"true"\s*$',
        ))

    @staticmethod
    def _read_xorg_logs():
        paths = [
            Path("/var/log/Xorg.0.log"),
            Path("/var/log/Xorg.1.log"),
            Path.home() / ".local/share/xorg/Xorg.0.log",
            Path.home() / ".local/share/xorg/Xorg.1.log",
        ]
        chunks = []
        for path in paths:
            try:
                if path.is_file():
                    chunks.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
        return "\n".join(chunks)

    @staticmethod
    def _xorg_backend(legacy_config, xorg_log):
        if legacy_config or re.search(r'LoadModule:\s*"intel"|intel_drv\.so|\bintel\(\d+\)', xorg_log, re.I):
            return "legacy-intel-ddx"
        if re.search(r'LoadModule:\s*"modesetting"|modesetting_drv\.so|\bmodeset(?:ting)?\(\d+\)', xorg_log, re.I):
            return "modesetting"
        if re.search(r'LoadModule:\s*"(?:amdgpu|ati|radeon|nouveau|zx)"|'
                     r'(?:amdgpu|radeon|nouveau|zx)(?:_drv)?\.so|'
                     r'\b(?:amdgpu|radeon|nouveau|zx)\(\d+\)', xorg_log, re.I):
            return "native-ddx"
        return "unknown"

    def graphics_status(self, diagnostics=True):
        _pci_rc, lspci, pci_error = self._run(["lspci", "-nnk"])
        virt_rc, virt_output, _virt_error = self._run(["systemd-detect-virt", "--quiet"])
        _cmdline_rc, cmdline, _cmdline_error = self._run(["cat", "/proc/cmdline"])
        _glx_rc, glxinfo, glx_error = self._run(["glxinfo", "-B"])
        va_rc, vainfo, va_error = self._run(["vainfo", "--display", "drm"])
        block = self._gpu_block(lspci)
        model = self._gpu_model(block)
        driver_match = re.search(r"Kernel driver in use:\s*(\S+)", block, re.I)
        # A globally loaded kernel module does not prove this adapter uses it.
        driver = driver_match.group(1) if driver_match else "未绑定"
        renderer_match = re.search(r"OpenGL renderer string:\s*(.+)", glxinfo, re.I)
        renderer = renderer_match.group(1).strip() if renderer_match else "未检测到 Mesa 渲染器"
        virtual = virt_rc == 0
        safe_graphics = bool(re.search(
            r"(?:^|\s)(?:nomodeset|ming\.graphics=compat)(?:\s|$)|(?:i915|amdgpu|radeon|nouveau)\.modeset=0", cmdline))
        software = bool(re.search(r"llvmpipe|softpipe|software rasterizer", renderer, re.I))
        try:
            render_paths = list(self.render_nodes())
        except OSError:
            render_paths = []
        render_node = bool(render_paths)
        # Paths returned by the production glob always exist.  Keep a distinct
        # unknown result for mocked/raced paths rather than falsely claiming a
        # permission failure in exported diagnostics.
        render_access = None
        try:
            if render_paths and all(path.exists() for path in render_paths):
                render_access = all(self.render_access(path) for path in render_paths)
        except OSError:
            render_access = None
        # A public report never needs session logs or a user's home directory.
        legacy_intel_config = diagnostics and self._legacy_intel_config_present()
        xorg_log = (self.xorg_log_reader() or "") if diagnostics else ""
        xorg_backend = self._xorg_backend(legacy_intel_config, xorg_log)
        codecs = {
            "h264": self._codec_state(vainfo, [r"H264", r"H\.264"]),
            "vp9": self._codec_state(vainfo, [r"VP9"]),
            # HD 620/Gen9 lacks AV1 hardware decode; this is a capability, not a failure.
            "av1": self._codec_state(vainfo, [r"AV1"]),
        }
        # GPU compositing is a separate capability from hardware video.  A
        # Radeon, AMDGPU or Zhaoxin device with working KMS/Mesa must not lose
        # its desktop GPU merely because one browser codec is unavailable.
        desktop_rendering = bool(
            block and driver_match and renderer_match and _glx_rc == 0 and render_node and render_access is True
            and xorg_backend in {"modesetting", "native-ddx"}
            and not virtual and not safe_graphics and not software)
        # Browsers can use the codecs that a particular GPU actually exposes;
        # requiring both H.264 and VP9 incorrectly disables supported AMD and
        # older Intel paths.
        va_ok = va_rc == 0 and any(
            codecs[name] == "available" for name in ("h264", "vp9"))
        vaapi_error = "" if va_rc == 0 else (va_error or vainfo or "vainfo returned an error")
        edge_hardware_video = desktop_rendering and va_ok

        if virtual:
            state = "attention"
            recommendation = "虚拟机使用模拟显卡。可在浏览器播放时查看实际解码方式。"
        elif safe_graphics:
            state = "attention"
            recommendation = "当前使用兼容图形启动。可在普通模式下重新检测硬件视频能力。"
        elif software:
            state = "attention"
            recommendation = "Mesa 正在软件渲染；请检查内核显卡驱动和 render 节点。"
        elif not block:
            state = "failure"
            recommendation = "未检测到可用显卡，请导出诊断信息。"
        elif driver == "未绑定":
            state = "failure"
            recommendation = "显卡未绑定主线 DRM 驱动；请检查内核日志、固件和显卡型号。"
        elif xorg_backend == "legacy-intel-ddx":
            state = "attention"
            recommendation = "内核 i915 已绑定，但桌面 Xorg 仍检测到旧的 Ming Intel DDX 配置；请运行兼容迁移后使用 modesetting。"
        elif xorg_backend == "unknown":
            state = "attention"
            recommendation = "已检测到内核 %s，但未获得 Xorg 后端证据；请重新登录后查看诊断。" % driver
        elif render_node and render_access is False:
            state = "attention"
            recommendation = "内核 %s 与 Xorg %s 已检测到，但当前用户没有 render 节点访问权限；请确认账户属于 render 组后重新登录。" % (driver, xorg_backend)
        elif vaapi_error:
            state = "attention"
            recommendation = "内核 %s 与 Xorg %s 已检测到，但 VA-API 检查失败：%s" % (driver, xorg_backend, vaapi_error)
        elif edge_hardware_video:
            state = "normal"
            recommendation = "检测到桌面渲染和视频解码支持。具体播放方式取决于视频格式与应用。"
        elif desktop_rendering:
            state = "normal"
            recommendation = "桌面 GPU 渲染正常；浏览器将为不支持的编解码自动使用软件解码。"
        else:
            state = "attention"
            recommendation = "暂时无法确认桌面图形加速。窗口异常时，可在显示设置中选择软件绘制。"

        evidence = [value for value in (pci_error, glx_error, va_error) if value]
        return {
            "model": model,
            "gpu_present": bool(block),
            "pci_inventory": _pci_rc == 0,
            "software": software,
            "accelerated": bool(renderer_match and not software and
                                re.search(r"^\s*Accelerated:\s*yes\s*$", glxinfo, re.M | re.I)),
            "unbound": bool(block and not driver_match and "Kernel modules:" in block),
            "pci_network": self._pci_network(lspci),
            "decode_profiles": bool(va_rc == 0 and re.search(
                r"^\s*VAProfile\w+\s*:\s*VAEntrypointVLD\s*$", vainfo, re.M)),
            "driver": driver,
            "kernel_driver": driver,
            "xorg_backend": xorg_backend,
            "xorg_log_evidence": bool(xorg_log),
            "legacy_intel_config": legacy_intel_config,
            "state": state,
            "recommendation": recommendation,
            "renderer": renderer,
            "render_node": render_node,
            "render_access": render_access,
            "desktop_rendering": desktop_rendering,
            "virtual_machine": virtual,
            "safe_graphics": safe_graphics,
            "vaapi": va_ok,
            "vaapi_error": vaapi_error,
            "codecs": codecs,
            "edge_hardware_video": edge_hardware_video,
            "evidence": evidence,
        }

    # All public cards use closed labels and evidence. The internal graphics
    # inventory above contains untrusted driver descriptions and is never
    # included wholesale in a CLI response, export, or clipboard.
    @staticmethod
    def card(model, driver, state, evidence, recommendation):
        return {"model": model, "driver": driver, "state": state,
                "evidence": evidence, "recommendation": recommendation}

    def audio_status(self, virtual=False):
        rc, output, _ = self._run(["aplay", "-l"])
        if not rc and re.search(r"^card [0-9]+: .+, device [0-9]+:", output, re.M):
            return self.card("播放设备", "ALSA", "driver", "系统已列出声音播放端点，尚未实际发声。",
                             "请在声音设置中选择输出，并手动测试扬声器和麦克风。")
        if virtual:
            cards_rc, cards, _ = self._run(["cat", "/proc/asound/cards"])
            if not cards_rc and re.fullmatch(r"-+ no soundcards -+", cards.strip()):
                return self.absent(True)
        return self.unknown("请检查声音设置。没有播放端点的记录，无法判断能否发声。")

    @staticmethod
    def _pci_network(output):
        # A network controller is not necessarily Wi-Fi. Require an explicit
        # wireless class label before assigning evidence to the wireless row.
        found = {}
        for block in re.split(r"\n(?=\S)", output):
            name = block.partition("\n")[0]
            if "Ethernet controller:" in name:
                kind = "ethernet"
            elif re.search(r"Network controller(?: \[[0-9a-f]{4}\])?:", name, re.I) and re.search(
                    r"wireless|wi-fi|wifi|wlan|\[14e4:4359\]", name, re.I):
                kind = "network"
            else:
                continue
            # A second device can have a working driver even if the first does not.
            bound = bool(re.search(r"Kernel driver in use:\s*\S+", block))
            if (kind == "network" and re.search(r"\[14e4:4359\]", name, re.I)
                    and re.search(r"Kernel driver in use:\s*bcma-pci-bridge\b", block)):
                bound = "bcma-bridge"
            if found.get(kind) is not True:
                found[kind] = bound or found.get(kind, False)
        return found

    def network_status(self, virtual=False):
        return self._network(virtual)["network"]

    def _network(self, virtual, pci=None):
        pci = pci or {}
        rc, output, _ = self._run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status"])
        rows = [line.rsplit(":", 2) for line in output.splitlines()]
        cards = {}
        for key, kind in (("network", "wifi"), ("ethernet", "ethernet")):
            model = "无线接口" if kind == "wifi" else "有线接口"
            hint = ("请在网络设置查看无线开关或驱动。未检测频段。"
                    if kind == "wifi" else "请检查网线及有线网络设置。")
            states = {row[2] for row in rows if len(row) == 3 and row[0] and row[1] == kind}
            if not states and key in pci:
                if pci[key] == "bcma-bridge":
                    card = self.card(model, "BCMA 总线桥", "limited", "BCM43228 PCI 桥已绑定，尚未发现无线接口。",
                                     "请打开网络设置中的 b43 固件兼容说明。")
                elif pci[key]:
                    card = self.card(model, "内核驱动", "driver", "控制器已绑定驱动，未确认本地连接。", hint)
                else:
                    card = self.card(model, "未确认", "detected", "发现控制器，未查到驱动绑定记录。", hint)
            elif rc or not rows or any(len(row) != 3 for row in rows):
                card = self.unknown("网络服务未返回完整状态，请稍后重测。")
            elif not states:
                card = self.absent(virtual, hint)
            elif "connected" in states:
                card = self.card(model, "NetworkManager", "normal", "网络服务报告本地连接已建立。",
                                 "没有访问互联网。上网情况需另行确认。")
            elif states <= {"unavailable", "unmanaged", "failed"}:
                card = self.card(model, "NetworkManager", "limited", "发现接口，当前不可用或未受管理。", hint)
            else:
                card = self.card(model, "NetworkManager", "detected",
                                 "发现接口，未确认本地连接。离线不代表设备异常。", hint)
            cards[key] = card
        return cards

    def unknown(self, hint="可稍后重新检测，或在系统设置中手动检查。"):
        return self.card("未知", "未确认", "unknown", "当前没有足够的检测证据。", hint)

    def absent(self, virtual, hint="请确认是否配有对应设备，再查看驱动状态。"):
        if virtual:
            return self.card("未提供", "不适用", "not_applicable",
                             "虚拟环境中没有发现此类接口。", "如有需要，请在宿主机中检查设备分配。")
        return self.unknown(hint)

    def _graphics_cards(self, gpu):
        virtual = gpu["virtual_machine"]
        driver = gpu["driver"]
        bound = driver != "未绑定"
        driver = driver if driver in KNOWN_DRM_DRIVERS + (
            "virtio-pci", "vmwgfx", "qxl", "nvidia", "xe", "bochs-drm") else (
                "内核驱动" if bound else "未确认")
        if not gpu["gpu_present"]:
            adapter = self.absent(virtual and gpu["pci_inventory"], "未列出 PCI 显卡，集成设备仍可能正常工作。")
        elif gpu["unbound"]:
            adapter = self.card("图形设备", driver, "limited", "找到了候选驱动模块，未发现已绑定的驱动。",
                                "请在驱动设置中检查适配情况。安装或更新前请先确认。")
        elif not bound:
            adapter = self.card("图形设备", driver, "detected", "发现显卡，未确认绑定的内核驱动。",
                                "若出现黑屏或卡顿，请检查固件和对应驱动。")
        else:
            adapter = self.card("图形设备", driver, "driver", "内核报告此显卡已绑定驱动。",
                                "请分别查看桌面渲染和视频解码能力。")

        if gpu["software"] or gpu["safe_graphics"] or gpu["render_access"] is False:
            reason = ("当前使用软件渲染。" if gpu["software"] else
                      "当前采用兼容图形启动。" if gpu["safe_graphics"] else "当前账户无法使用部分渲染节点。")
            rendering = self.card("桌面渲染", driver, "limited", reason,
                                  "基础桌面仍可使用。若有卡顿，请减少透明效果和动画。")
        elif gpu["accelerated"] and gpu["render_access"] is True:
            rendering = self.card("桌面渲染", driver, "normal", "当前会话成功查询到加速渲染器，渲染节点可访问。",
                                  "仅检查当前图形会话，未运行性能或稳定性测试。")
        else:
            rendering = self.unknown("请在图形桌面登录后重测。仅有内核驱动不能确认桌面加速。")
        if gpu["decode_profiles"]:
            video = self.card("解码接口", "VA-API", "driver",
                              "驱动公布了视频解码能力，尚未播放视频。",
                              "具体格式和应用是否使用硬件解码，需播放本地视频确认。")
        else:
            video = self.unknown("未确认视频解码能力。只有编码记录无法证明可以解码。")
        return adapter, rendering, video

    def _system(self):
        _, cpu, _ = self._run(["lscpu"])
        architecture = re.search(r"^Architecture:\s*(\S+)", cpu, re.M)
        flags = re.search(r"^(?:Flags|Features):[ \t]*(.*)$", cpu, re.M)
        architectures = {"x86_64": "x86-64", "aarch64": "ARM64", "riscv64": "RISC-V 64",
                         "loongarch64": "LoongArch 64", "i686": "x86", "armv7l": "ARMv7"}
        if architecture and architecture[1] in architectures:
            name = architectures[architecture[1]]
            features = [label for flag, label in (("sse2", "SSE2"), ("avx2", "AVX2"), ("asimd", "ASIMD"),
                                                   ("neon", "NEON")) if flags and flag in flags[1].split()]
            cpu_card = self.card(name, "系统信息", "detected",
                                 name + ("，已声明 " + "、".join(features) if features else "，未确认扩展指令集") + "。",
                                 "请选用与系统架构一致的软件。若应用要求额外指令，请查看其说明。")
        else:
            cpu_card = self.unknown()
        _, memory, _ = self._run(["cat", "/proc/meminfo"])
        total = re.search(r"^MemTotal:[ \t]*([1-9][0-9]{0,14}) kB$", memory, re.M)
        if total:
            kib = int(total[1])
            band = "不足 3 GiB" if kib < 3*1048576 else "3 至 6 GiB" if kib < 6*1048576 else "至少 6 GiB"
            ram = self.card("内存", "系统信息", "detected", "系统识别的内存" + band + "，未做压力测试。",
                            "同时运行大型应用时，可减少打开的标签页并关闭后台程序。")
        else:
            ram = self.unknown()
        _, disks, _ = self._run(["lsblk", "--nodeps", "--noheadings", "--raw", "--output", "TYPE"])
        disk = (self.card("存储设备", "系统信息", "detected", "系统列出了磁盘，未执行读写或健康测试。",
                          "请在磁盘设置查看健康信息，重要文件请保留备份。")
                if "disk" in disks.splitlines() else self.unknown())
        return {"cpu": cpu_card, "memory": ram, "disk": disk}

    def _peripherals(self, virtual):
        rc, controllers, _ = self._run(["ls", "-1", "/sys/class/bluetooth"])
        if not rc and re.search(r"^hci[0-9]+$", controllers, re.M):
            _, radio, _ = self._run(["rfkill", "--raw", "--noheadings", "--output", "TYPE,SOFT,HARD"])
            blocked = bool(re.search(r"^bluetooth\s+(?:blocked\s+\w+|unblocked\s+blocked)$", radio, re.M))
            bluetooth = self.card("蓝牙控制器", "内核接口", "limited" if blocked else "driver",
                                  "蓝牙开关已禁用。" if blocked else "内核已注册蓝牙控制器，未进行配对。",
                                  "请查看蓝牙设置及设备开关。配对需要你主动确认。")
        else:
            bluetooth = self.absent(virtual and not rc)
        _, screen, _ = self._run(["xrandr", "--current"])
        if re.search(r"^\S+ connected (?:primary )?[1-9]\d*x[1-9]\d*[+-]\d+[+-]\d+", screen, re.M):
            display = self.card("活动显示输出", "图形会话", "normal", "已查询到当前显示器的活动模式。",
                                "未测试其他分辨率、外接显示器和热插拔。")
        elif re.search(r"^\S+ connected\b", screen, re.M):
            display = self.card("显示输出", "图形会话", "detected", "发现显示接口，未确认活动模式。",
                                "请检查显示设置或外接线缆。")
        else:
            display = self.unknown("当前会话无法提供显示模式。可在显示设置中手动确认。")
        rc, supplies, _ = self._run(["ls", "-1", "/sys/class/power_supply"])
        if not rc and supplies.strip():
            power = self.card("供电接口", "内核接口", "detected", "发现供电接口，未测试电池寿命或充电能力。",
                              "如使用电池，请在电源设置查看实时状态。")
        else:
            power = self.absent(virtual and not rc, "台式机可能没有电池或可查询的供电接口。")
        _, sleep, _ = self._run(["cat", "/sys/power/state"])
        modes = [title for mode, title in (("freeze", "轻睡眠"), ("mem", "挂起"), ("disk", "休眠"))
                 if mode in sleep.split()]
        standby = (self.card("电源管理", "内核接口", "detected", "内核声明支持" + "、".join(modes) + "。",
                             "未实际执行睡眠或唤醒。请保存工作后再手动验证。")
                   if modes else self.unknown("系统未提供睡眠模式信息，未主动改变电源状态。"))
        return {"bluetooth": bluetooth, "display": display, "power": power, "sleep": standby}

    def _collect(self, detailed):
        self.deadline = time.monotonic() + 9
        try:
            gpu = self.graphics_status(diagnostics=False)
            virtual = gpu["virtual_machine"]
            graphics, rendering, video = self._graphics_cards(gpu)
            network = self._network(virtual, gpu["pci_network"])
            audio = self.audio_status(virtual)
            result = {"devices": {"graphics": graphics, "audio": audio, "network": network["network"]}}
            if detailed:
                rc, _, _ = self._run(["test", "-x", "/usr/local/bin/ming-compat"])
                assistant = (self.card("Windows 应用兼容助手", "本机应用", "detected",
                                       "已找到兼容助手。尚未验证任何 Windows 应用。",
                                       "可手动选择安装包查看原生替代建议。打开助手不会运行安装包。")
                             if rc == 0 else self.unknown("可在应用商店查找适合本机的原生替代应用。"))
                result.update(schema=1, virtual=virtual,
                              checks={**self._system(), "graphics": graphics, "rendering": rendering,
                                      "video": video, "audio": audio, **network, **self._peripherals(virtual)},
                              software={"windows": assistant})
            return result
        finally:
            self.deadline = None

    def status(self):
        return self._collect(False)

    def report(self):
        return self._collect(True)

    def export(self):
        return json.dumps(self.report(), ensure_ascii=False, indent=2, sort_keys=True)


def main(argv=None, service=None, stdout=None):
    parser = argparse.ArgumentParser(prog="ming-hardware-status")
    parser.add_argument("action", choices=("status", "report", "export"))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    service = service or HardwareStatus()
    stdout = stdout or sys.stdout
    if args.action == "export":
        print(service.export(), file=stdout)
    else:
        result = service.report() if args.action == "report" else service.status()
        print(json.dumps(result, ensure_ascii=False, sort_keys=True), file=stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Local search and fixed desktop destinations. No GTK, prompt execution or index."""
from dataclasses import dataclass
from functools import lru_cache
import importlib.util
from pathlib import Path
import re
import stat
import unicodedata

HERE = Path(__file__).resolve().parent
LIB = Path("/usr/local/lib/ming-os")
BIN = "/usr/local/bin/"
SCOPES = ("全部", "应用", "文件", "设置", "操作")


@lru_cache(maxsize=None)
def shared(relative):
    """Use the same arithmetic, storage rules and account broker as their owners."""
    path = LIB / relative
    if HERE.parent != LIB:
        path = (HERE.parent if "/" in relative else HERE.parents[1] / "assets") / relative
    spec = importlib.util.spec_from_file_location("search_" + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@dataclass(frozen=True)
class Hit:
    title: str
    detail: str
    kind: str
    target: str
    icon: str = "system-search-symbolic"
    terms: str = ""

    @property
    def tag(self):
        return {"app": "应用", "file": "文件", "recent": "最近使用", "page": "设置",
                "copy": "复制结果", "store": "商店", "preview": "先预览",
                "summary": "选取文字", "hint": "铭算"}.get(self.kind, "打开")


# Title, explanation, extra terms, icon. Page IDs match MingSettings.PAGE_ALIASES.
PAGES = {
    "energy": ("电源与电池", "查看供电、电池健康和电源模式", "电池 电量 电源模式 节能 续航 充电 energy battery", "battery-good-symbolic"),
    "time": ("日期与时间", "自动校时、更改时区和手动设置时间", "时间同步 时区 电脑时间不准 NTP 校准 日期", "preferences-system-time-symbolic"),
    "levels": ("声音与亮度", "调节音量、内屏背光和外接屏", "亮度 声音 音量 扬声器 静音 外接屏 HDMI", "audio-volume-high-symbolic"),
    "network": ("网络与蓝牙", "查看无线诊断、连接 Wi-Fi 或配对设备",
                "wifi wlan 无线网 蓝牙 连接网络 上网 断网 没网 热点 网卡 网速 耳机 network bluetooth", "network-wireless-symbolic"),
    "hardware": ("硬件与诊断", "查看驱动、网络修复和打印机", "驱动 网卡 修复 网络故障 打印机 诊断 显卡", "applications-system-symbolic"),
    "update": ("系统更新", "查看系统版本、更新详情与进度", "升级 版本 ota update", "software-update-available-symbolic"),
    "account": ("Ming 账户", "登录或管理 Scallion 账户", "账号 登录 退出登录 scallion ai", "avatar-default-symbolic"),
    "display": ("显示与无障碍", "分辨率、缩放和显示器", "屏幕 分辨率 亮度 缩放 外接显示器 大小", "video-display-symbolic"),
    "appearance": ("外观与指针", "更换壁纸、主题或指针", "壁纸 背景 桌面 主题 深色 暗色 鼠标", "preferences-desktop-theme-symbolic"),
    "storage": ("存储", "查看磁盘和可用空间", "磁盘 硬盘 空间 容量", "drive-harddisk-symbolic"),
    "安全": ("安全", "管理应用权限和系统保护", "密码 防火墙 隐私 录屏 摄像头 麦克风 定位 应用权限 沙盒", "security-high-symbolic"),
    "restore": ("系统还原", "查看可用还原选项", "恢复 还原 回退", "view-refresh-symbolic"),
    "care": ("关怀模式", "调整易用性选项", "大字 老人", "preferences-desktop-accessibility-symbolic"),
    "advanced": ("高级设置", "更多系统工具与兼容性选项", "声音 音量 音频 输入法 键盘 时间 日期", "preferences-other-symbolic"),
    "home": ("设置中心", "打开常用操作", "系统设置 settings", "preferences-system-symbolic"),
}

TOOLS = {
    "ming-updates": ("更新中心", "查看应用和系统更新", "系统更新 应用更新 更新 升级 update", "software-update-available-symbolic"),
    "ming-care": ("铭卫", "打开电脑管家", "体检 修复 清理 安全 管家", "security-high-symbolic"),
    "ming-monitor": ("铭察", "查看进程和资源占用", "任务管理器 进程 卡死 内存 cpu 无响应", "utilities-system-monitor-symbolic"),
    "ming-backup": ("铭备", "备份与恢复", "备份 迁移", "document-save-symbolic"),
    "ming-reader": ("铭阅", "打开 PDF 阅读器", "pdf 阅读 批注", "x-office-document-symbolic"),
    "ming-share": ("手机互传", "在电脑和手机间传送文件", "手机传文件 手机互传 铭传", "send-to-symbolic"),
    "ming-media-assist": ("视频字幕", "打开媒体助手，选择要处理的片段", "字幕 录音转文字 转写", "video-x-generic-symbolic"),
    "ming-files": ("我的文件", "打开 Ming 文件", "文件管理 文件夹", "folder-symbolic"),
}
FLOWS = {
    "sort": ("整理桌面图片", "移到桌面上的「桌面图片」文件夹，保留原文件名", "整理桌面 图片分类 照片归类", "folder-pictures-symbolic"),
    "rename": ("批量重命名桌面图片", "设置前缀和连续编号，逐项检查重名", "改名 重命名", "document-edit-symbolic"),
    "summary": ("总结文档", "粘贴选段，预览后再交给 Scallion", "文档摘要 提取要点 总结", "text-x-generic-symbolic"),
}
INTENTS = (
    ("energy", r"续航|电量|充电|电源模式|节能|电池健康|省电"),
    ("time", r"时间不准|校时|时间同步|同步时间|日期与时间|时区|时钟不对|系统时间"),
    ("levels", r"音量|亮度|没声音|没有声音|没声了|声音太|静音|屏幕太暗|屏幕太亮|调.*声音"),
    ("network", r"wifi|wlan|无线网|断网|网络|没网|连不上网|网连不上|无法上网|上不了网|不能上网"),
    ("ming-updates", r"更新|升级系统|升级软件"),
    ("ming-media-assist", r"字幕|转写|录音转文字"),
    ("rename", r"重命名|改名|批量命名|统一命名"),
    ("sort", r"(整理|归类|分类|收拾).*(桌面|照片|图片|截图)|(桌面|照片|图片|截图).*(整理|归类|分类|收拾)"),
    ("summary", r"摘要|总结|概括|提取.*要点|提炼.*重点"),
    ("ming-share", r"手机.*传|传.*手机"),
    ("ming-monitor", r"卡死|无响应|占内存|任务管理器"),
    ("ming-care", r"清理.*(缓存|垃圾|空间)|电脑体检"),
)
ALIASES = {"ming-browser": "浏览器 若蘅 firefox", "ming-recorder": "铭录 截图 录屏 录制",
           "ming-calculator": "铭算 计算器 calculator", "papyrus-workbench": "文档 办公 表格 演示",
           "ming-agent": "铭荼 助手", "ming-terminal": "终端 terminal"}
INSTALL = re.compile(r"^(?:(?:请|帮我|给我|我想|我要|怎么|如何|去商店|在商店|帮忙)\s*)*"
                     r"(?:搜索软件|找软件|下载并?安装|安装|装个|装一下|下载(?!目录|文件夹|的文件)|商店搜索|查找应用|找个|找一款|找一个|商店|install\b|download\b)"
                     r"\s*(?:一个|一款|一下|个)?\s*(.*)$", re.I)


def normalize(text):
    return re.sub(r"[\s\-‐‑–—_]+", "", unicodedata.normalize("NFKC", text).casefold())


@lru_cache(maxsize=1024)
def catalog_terms(title, extra):
    """Cache static app/settings labels only. No user queries, paths or history."""
    return normalize(title), tuple(normalize(token) for token in extra.split())


def match(term, title, extra):
    name, tokens = catalog_terms(title, extra) if extra else (normalize(title), ())
    if name == term:
        return 90
    if name.startswith(term):
        return 80
    if term in name:
        return 70
    if any(term in token for token in tokens):
        return 50
    return 0


def destination(key):
    if key in PAGES:
        kind, data = "page", PAGES[key]
    elif key in TOOLS:
        kind, data = "tool", TOOLS[key]
    else:
        kind, data = ("summary" if key == "summary" else "preview"), FLOWS[key]
    return Hit(data[0], data[1], kind, key, data[3])


def command(hit):
    """Only fixed helpers and options. Query text is never a program or option."""
    if hit.kind == "page" and hit.target in PAGES:
        return [BIN + "ming-settings", "--page", hit.target]
    if hit.kind == "tool" and hit.target in TOOLS:
        return [BIN + hit.target]
    if hit.kind == "store":
        return [BIN + "ming-store", "--search=" + hit.target]
    raise ValueError("无效的操作")


def arithmetic(text):
    expression = text.removeprefix("=").removesuffix("=").strip()
    if not (re.search(r"[0-9０-９]", expression) and re.search(r"[=+\-*/%−×÷＋－＊／％]", text)
            and re.fullmatch(r"[0-9０-９eE.．()（）+\-*/%−×÷＋－＊／％ ]+", expression)):
        return None
    try:
        calc = shared("ming-calculator/calculator.py")
    except (ImportError, OSError):
        return Hit("铭算暂不可用", "请检查计算器是否已安装", "hint", "")
    try:
        value = calc.display_result(calc.calculate(expression))
        return Hit(value, expression + " =", "copy", value, "accessories-calculator-symbolic")
    except calc.CalculationError as error:
        return Hit(str(error), "修改算式后重新计算", "hint", "", "dialog-information-symbolic")


def installation(text):
    found = INSTALL.match(text)
    if found:
        return found.group(1).strip("「」“” ？?")
    if text in ("应用商店", "软件商店", "找应用"):
        return ""
    suffix = re.fullmatch(r"(.{1,48}?)(?:怎么|如何|在哪|去哪里)(?:下载|安装)[？?]?", text)
    if suffix:
        return suffix.group(1).strip()
    return None


def store_query(text):
    query = installation(text)
    return text if query is None else query


def file_query(text):
    return re.sub(r"^(?:请|帮我|我想)*(?:找一下|查找|找|搜索)(?:文件名为|名为|文件)?[：: ]*", "", text.strip())


def search(text, scope, apps, files, active_ids=None):
    """AI is never a selectable default result. Opening the store is explicit."""
    text = text.strip()
    term = normalize(text)
    if not term and scope == "全部":
        update = "ming-updates" if active_ids is None or "ming-updates" in active_ids else "update"
        return [*files[:3], *(destination(key) for key in ("network", update, "sort", "summary"))]
    ranked = []
    if scope == "全部" and (answer := arithmetic(text)):
        ranked.append((140, answer))
    if scope in ("全部", "应用"):
        app_term = normalize(re.sub(r"^(?:请|帮我|我想)*(?:打开|启动|运行)\s*", "", text))
        for app in apps:
            stem = app.target.removesuffix(".desktop")
            score = match(app_term, app.title, f"{stem} {app.detail} {app.terms} {ALIASES.get(stem, '')}")
            if score:
                ranked.append((score + 1, app))
    if scope in ("全部", "文件"):
        file_term = normalize(file_query(text)) or term
        for item in files:
            score = match(file_term, item.title, "")
            if score:
                ranked.append((score, item))
    intent = next((key for key, pattern in INTENTS if re.search(pattern, term)), None)
    groups = {"设置": PAGES, "操作": {**FLOWS, **TOOLS}}
    for category, group in groups.items():
        if scope not in ("全部", category):
            continue
        for key, (name, _, terms, _) in group.items():
            if key in TOOLS and active_ids is not None and key not in active_ids:
                continue
            score = match(term, name, terms)
            if key == intent:
                score = 110
            elif intent == "network" and key == "hardware":
                score = 95
            elif intent == "ming-updates" and key == "update":
                score = 95
            if score:
                ranked.append((score, destination(key)))
    query = installation(text)
    if scope in ("全部", "应用") and query is not None:
        ranked.append((125, Hit(f"在商店搜索「{query}」" if query else "浏览应用商店",
                                "可能联网，安装前需在商店确认", "store", query, "system-software-install-symbolic")))
    ranked.sort(key=lambda pair: -pair[0])
    # Keep the highest-ranked way to open each program. A fixed action and
    # its visible .desktop must not occupy two rows in the combined scope.
    hits, seen = [], set()
    for _, item in ranked:
        if item.kind in ("app", "tool"):
            key = item.target.removesuffix(".desktop") if item.kind == "app" else item.target
            if key in seen:
                continue
            seen.add(key)
        hits.append(item)
        if len(hits) >= 40:
            break
    return hits


class Cancelled(Exception):
    pass


class Token:
    cancelled = False

    def raise_if_cancelled(self):
        if self.cancelled:
            raise Cancelled()


def file_hit(path, info, recent=False):
    if not str(path).isprintable():
        return None
    icon = "folder-symbolic" if stat.S_ISDIR(info.st_mode) else "text-x-generic-symbolic"
    return Hit(path.name, str(path.parent), "recent" if recent else "file", str(path), icon)


def local_files(home, recent_uris, text, token, *, inventory=None, limit=4500):
    storage = shared("ming-storage27.py")
    inventory = inventory or storage.discover(home)
    snapshot = storage.Snapshot(inventory, {})
    items = {}
    term = normalize(file_query(text)) or normalize(text)
    for uri in recent_uris[:50]:
        token.raise_if_cancelled()
        if not uri.startswith("file:///"):
            continue
        entry = storage.find_entry(uri, inventory, False)
        if entry and term in normalize(entry[0].name) and (hit := file_hit(*entry, recent=True)):
            items[entry[0]] = hit
    if term:
        for path, info in storage.walk(snapshot, token, True, False, limit, .35):
            if term in normalize(path.name) and path not in items and (hit := file_hit(path, info)):
                items[path] = hit
            if len(items) >= 80:
                snapshot.partial = True
                break
    return list(items.values()), snapshot.partial or bool(inventory.offline or inventory.invalid)


def file_action(home, hit):
    """Revalidate before launch. Reveal binaries, installers and shortcuts in Files."""
    storage = shared("ming-storage27.py")
    path = Path(hit.target)
    entry = storage.find_entry(path.as_uri(), storage.discover(home), False)
    if not entry:
        raise ValueError("文件已移动或不可用")
    if stat.S_ISDIR(entry[1].st_mode):
        return "folder", str(path)
    if entry[1].st_mode & 0o111 or storage.category(path) not in {"documents", "music", "pictures", "videos"}:
        return "folder", str(path.parent)
    return "document", path.as_uri()

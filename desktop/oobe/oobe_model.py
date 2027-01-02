#!/usr/bin/env python3
# 职责：OOBE（首次启动引导）的**纯逻辑** —— 步骤机、可中断续做、写回映射。
#       零 GTK 依赖，零文件 I/O（读写由 ming_oobe.py 负责），因此可在任何平台单测。
# 契约：docs/design/ming-desktop-config-schema.md
#         §1.15 `oobe`（首次启动引导）—— 键集合与"可中断并续做"的硬要求
#         §1.4  `appearance.theme`（light|dark|auto，default auto；auto 跟时间 18:00–06:00）
#         §1.13 `care.*`（关怀模式）
#         §0.1  未知枚举 → 回退默认值并记 warning，**不**崩溃
# 状态：M5 第 1 步（步骤机 + 续做 + 写回；GTK4 界面在 ming_oobe.py）
# 负责人：ming-oobe（首次启动引导）

"""OOBE 步骤机（纯逻辑）。

设计要点
========

1. 语言、时区、外观、关怀模式、存储说明、可选的 Scallion 登录和快速上手。
   旧版进度中的 account 指存储说明，不能据此推断云账户状态。

2. **可中断续做**（契约 §1.15 硬要求："每一步完成即写回，中断后从下一步继续"）。
   ``next_step(settings, progress)`` 从已写回的值推断首个未答步骤。
   ``resume_page`` 还会还原用户主动返回查看的页面。

3. **布尔步骤的可续做性是这个契约的一个缺口**（重要，别以为是 bug）：
   `oobe.care_choice` / `oobe.account_created` 都是 ``b`` 且默认 ``false`` ——
   **"用户答了 false" 与 "用户还没答" 在 settings.json 里完全一样**。
   契约的键集合里没有游标。所以本模块用第二个参数 ``progress``
   （OOBE 自己的进度文件）记录"哪些布尔步骤已问过"；
   ``progress is None`` 时退化为"布尔步骤一律视为未答"（保守，宁可多问一次）。
   ⇒ 用户最多被多问一次，**不会丢数据、不会跳过未答步骤**。

4. **纯函数**：``apply_step`` / ``finish`` 都返回**新的** settings 字典，
   不修改入参。调用方自己决定何时落盘。
"""


# --- 步骤标识 ---------------------------------------------------------------
#
# 与契约 §1.15 的键一一对应；``done`` 是终止态（不是设置键）。

STEP_WELCOME = "welcome"
STEP_LANGUAGE = "language"
STEP_TIMEZONE = "timezone"
STEP_THEME = "theme"
STEP_CARE = "care"
STEP_ACCOUNT = "account"
STEP_STORAGE = STEP_ACCOUNT  # 保留旧版存储说明的进度 ID。
STEP_SCALLION = "scallion"
STEP_QUICKSTART = "quickstart"
STEP_DONE = "done"

CHOICE_STEPS = (STEP_LANGUAGE, STEP_TIMEZONE, STEP_THEME, STEP_CARE)
SHORTCUT_STEPS = (STEP_LANGUAGE, STEP_THEME, STEP_CARE, STEP_STORAGE)
STEPS = (
    *CHOICE_STEPS,
    STEP_STORAGE,
    STEP_SCALLION,
    STEP_QUICKSTART,
)

#: 需要用户回答的步骤（``done`` 不在其中）。
ANSWERABLE_STEPS = STEPS

#: 允许的枚举值（契约 §1.15 / §1.4）。
THEME_CHOICES = ("light", "dark", "auto")

#: 主题选择 → ``appearance.theme`` 的映射。
#: 两者枚举完全一致（契约 §1.15 的 theme_choice 就是 §1.4 的 appearance.theme 的同一组值），
#: 所以是恒等映射；写成显式表是为了"契约改了这里会红"。
THEME_CHOICE_TO_APPEARANCE = {
    "light": "light",
    "dark": "dark",
    "auto": "auto",
}

#: 主题选择 → ``appearance.dark`` 的映射（派生值，给只认布尔的旧消费方用）。
#: ``auto`` 在 settings 里无法用布尔表达 —— 写成 ``False``，
#: **权威值永远是 `appearance.theme`**（见 normalize_theme）。
THEME_CHOICE_TO_DARK = {
    "light": False,
    "dark": True,
    "auto": False,
}


# --- 内部小工具 --------------------------------------------------------------

def _oobe_section(settings):
    """取 ``settings["oobe"]``（永远返回 dict，缺失/类型不对时给空 dict）。"""
    if not isinstance(settings, dict):
        return {}
    section = settings.get("oobe")
    return section if isinstance(section, dict) else {}


def _deep_copy(value):
    """只针对 settings 这种纯 dict/list/标量结构做深拷贝（不引入 copy 依赖）。"""
    if isinstance(value, dict):
        return {key: _deep_copy(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_deep_copy(item) for item in value]
    return value


def _truthy_string(value):
    """非空字符串才算"已答"。非字符串一律视为未答（契约里这些键都是 ``s``）。"""
    return isinstance(value, str) and value.strip() != ""


def _answered(progress, step):
    """``progress`` 里是否记录该步骤已答过。``progress is None`` → 一律未答。"""
    if not isinstance(progress, dict):
        return False
    answered = progress.get("answered")
    return isinstance(answered, list) and step in answered


# --- 续做判定 ----------------------------------------------------------------

def next_step(settings, progress=None):
    """返回用户**下一步**该看到哪一步；全部答完返回 ``STEP_DONE``。

    判定分两类：

    * **字符串步骤**（language / timezone / theme）：空串 = 未答，直接看 settings。
    * 关怀模式、存储说明及可跳过的步骤，查 ``progress``。
      缺失时保守地当作未答。进度只记录经过的页面，不记录登录状态。
    """
    if is_completed(settings):
        return STEP_DONE
    oobe = _oobe_section(settings)

    if not _truthy_string(oobe.get("language")):
        return STEP_LANGUAGE
    if not _truthy_string(oobe.get("timezone")):
        return STEP_TIMEZONE
    if not _truthy_string(oobe.get("theme_choice")):
        return STEP_THEME
    for step in (STEP_CARE, STEP_STORAGE, STEP_SCALLION, STEP_QUICKSTART):
        if not _answered(progress, step):
            return step
    return STEP_DONE


def resume_page(settings, progress):
    """返回 (页面, 是否为欢迎页快捷入口)。游标不能越过未答步骤或代替完成标记。"""
    if is_completed(settings):
        return STEP_DONE, False
    if not progress_is_sane(progress):
        progress = progress_reset()
    pending = next_step(settings, progress)
    page = progress.get("page")
    if page in SHORTCUT_STEPS and progress.get("shortcut") is True:
        return page, True
    if page == STEP_WELCOME or (page in STEPS and step_index(page) <= step_index(pending)):
        return page, False
    if pending == STEP_LANGUAGE:
        return STEP_WELCOME, False
    if pending == STEP_DONE:
        return STEP_QUICKSTART, False
    return pending, False


def previous_page(step, shortcut=False):
    index = step_index(step)
    return STEP_WELCOME if shortcut or index <= 0 else STEPS[index - 1]


def following_page(step, shortcut=False):
    if shortcut:
        return STEP_WELCOME
    if step == STEP_WELCOME:
        return STEP_LANGUAGE
    if step not in STEPS or step == STEPS[-1]:
        return STEP_DONE
    return STEPS[step_index(step) + 1]


def is_completed(settings):
    """``oobe.completed`` 是否为真。

    **注意**：契约里 ``completed`` 是布尔，用 ``is True`` 判断比 ``truthy`` 更严格 ——
    配置文件可能被手改成字符串 ``"false"``（那在 Python 里是 truthy），
    严格判断能避免"用户以为没完成，程序以为完成了"。
    """
    return _oobe_section(settings).get("completed") is True


def steps_remaining(settings, progress=None):
    """从当前状态到 ``done`` 还要经过几步（用于 UI 进度条）。"""
    order = list(STEPS) + [STEP_DONE]
    try:
        start = order.index(next_step(settings, progress))
    except ValueError:
        return len(STEPS)
    remaining = [step for step in STEPS if step in order[start:]]
    return len(remaining)


def step_index(step):
    """步骤在顺序里的下标（``done`` 返回 ``len(STEPS)``；未知返回 ``-1``）。"""
    order = list(STEPS) + [STEP_DONE]
    try:
        return order.index(step)
    except ValueError:
        return -1


# --- 写回 --------------------------------------------------------------------

def normalize_theme(value, warn=None):
    """把任意输入归一成契约 §1.4 允许的枚举之一。

    契约 §0.1："读到未知枚举值 → 回退默认值并记 warning，**不**崩溃"。
    默认值是 ``auto``（§1.4）。
    """
    if isinstance(value, str):
        candidate = value.strip().casefold()
        if candidate in THEME_CHOICES:
            return candidate
    if warn is not None:
        warn("theme: 未知枚举 %r，回退 auto（契约 §0.1）" % (value,))
    return "auto"


def apply_step(settings, step, value, warn=None):
    """把用户在某一步的选择写回 settings，返回**新的** settings 字典。

    写回规则（每条都对应契约里的键）：

    ==========  ==============================================================
    步骤         写入
    ==========  ==============================================================
    language    ``oobe.language`` = BCP-47 字符串
    timezone    ``oobe.timezone`` = IANA 时区名
    theme       ``oobe.theme_choice`` + **``appearance.theme``**（同值，
                因为两者枚举一致）+ ``appearance.dark``（派生，见下）
    care        ``oobe.care_choice`` + **``care.enabled``**（同值，
                这样 `ming-tokens-gen` 下次生成就用关怀倍率）
    account     仅旧调用显式传入布尔值时写 ``oobe.account_created``
    ==========  ==============================================================

    未知 ``step`` → 原样返回（深拷贝），不抛 —— UI 传错步骤不该让 OOBE 崩掉。
    """
    updated = _deep_copy(settings if isinstance(settings, dict) else {})
    oobe = updated.setdefault("oobe", {})
    if not isinstance(oobe, dict):          # 配置被手改成不是 dict 时自愈
        oobe = {}
        updated["oobe"] = oobe

    if step == STEP_LANGUAGE:
        oobe["language"] = str(value or "").strip()
        return updated

    if step == STEP_TIMEZONE:
        oobe["timezone"] = str(value or "").strip()
        return updated

    if step == STEP_THEME:
        choice = normalize_theme(value, warn=warn)
        oobe["theme_choice"] = choice
        appearance = updated.setdefault("appearance", {})
        if not isinstance(appearance, dict):
            appearance = {}
            updated["appearance"] = appearance
        # 权威值：appearance.theme（light|dark|auto，含 auto 语义）。
        appearance["theme"] = THEME_CHOICE_TO_APPEARANCE[choice]
        # 派生值：appearance.dark（给只认布尔的旧消费方）。
        # auto 无法用布尔表达 → 写 False，并在下面留注释说明权威值是 theme。
        appearance["dark"] = THEME_CHOICE_TO_DARK[choice]
        return updated

    if step == STEP_CARE:
        enabled = bool(value)
        oobe["care_choice"] = enabled
        care = updated.setdefault("care", {})
        if not isinstance(care, dict):
            care = {}
            updated["care"] = care
        care["enabled"] = enabled
        return updated

    if step == STEP_ACCOUNT and isinstance(value, bool):
        oobe["account_created"] = value
        return updated

    # 未知步骤 / done：原样返回（深拷贝已做，调用方拿到的是安全副本）。
    return updated


def finish(settings, version, warn=None):
    """标记 OOBE 完成：写 ``oobe.completed = True`` 与 ``oobe.completed_version``。

    ``version`` 读不到时调用方传 ``"unknown"`` —— 本函数不校验，只写。
    """
    updated = _deep_copy(settings if isinstance(settings, dict) else {})
    oobe = updated.setdefault("oobe", {})
    if not isinstance(oobe, dict):
        oobe = {}
        updated["oobe"] = oobe
    oobe["completed"] = True
    oobe["completed_version"] = str(version or "unknown")
    return updated


# --- 版本号读取（纯函数：入参是文件内容，方便单测）---------------------------

def read_version_from_os_release(text):
    """从 ``/etc/os-release`` 的内容里取 ``VERSION_ID``。

    为什么读 ``/etc/os-release`` 而不是自建 ``/etc/ming-os-release``：
    ``modules/01_base.sh`` 的 ``configure_os_identity()`` 只写 ``/etc/os-release``
    （``VERSION_ID="${MING_OS_VERSION}"``），仓库里**没有** ``/etc/ming-os-release``。

    解析规则（``os-release(5)`` 的格式）：
    ``KEY=VALUE``，值可用单/双引号包裹，允许行内 ``#`` 注释行。
    取不到或格式不对 → ``"unknown"``（**不抛**，OOBE 不能因为读版本失败而起不来）。
    """
    if not isinstance(text, str):
        return "unknown"
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or key.strip() != "VERSION_ID":
            continue
        candidate = value.strip()
        if len(candidate) >= 2 and candidate[0] == candidate[-1] and candidate[0] in "\"'":
            candidate = candidate[1:-1]
        candidate = candidate.strip()
        return candidate or "unknown"
    return "unknown"


# --- 进度文件（OOBE 自己的状态，不是契约的 settings 键）-----------------------

PROGRESS_VERSION = 1


def progress_mark(progress, step):
    """返回**新的** progress 字典，标记 ``step`` 已答。

    progress 结构：``{"version": 1, "answered": ["care", "account"]}``
    """
    updated = _deep_copy(progress) if isinstance(progress, dict) else {}
    updated["version"] = PROGRESS_VERSION
    answered = updated.get("answered")
    if not isinstance(answered, list):
        answered = []
    if step in ANSWERABLE_STEPS and step not in answered:
        answered.append(step)
    updated["answered"] = answered
    updated.pop("page", None)
    updated.pop("shortcut", None)
    return updated


def progress_page(progress, page, shortcut=False):
    """在 v1 已答列表旁增加可选游标，旧版可以忽略它。"""
    updated = _deep_copy(progress) if progress_is_sane(progress) else progress_reset()
    updated["page"] = page
    updated["shortcut"] = bool(shortcut and page in SHORTCUT_STEPS)
    return updated


def progress_reset():
    """回到"什么都没答"的干净状态（用于"重新运行 OOBE"）。"""
    return {"version": PROGRESS_VERSION, "answered": []}


def progress_is_sane(progress):
    """进度文件是否可信。

    不可信（类型不对 / 版本对不上）时调用方应 ``progress_reset()`` ——
    后果只是"布尔步骤会被多问一次"，**不会跳过任何步骤**，所以这里 fail-open。
    """
    if not isinstance(progress, dict):
        return False
    if progress.get("version") != PROGRESS_VERSION:
        return False
    answered = progress.get("answered")
    if answered is not None and not isinstance(answered, list):
        return False
    return True

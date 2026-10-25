"""契约 §5.11 要求的 16 份令牌快照测试（ming-ui-tokens 生成器）。

权威来源：docs/design/ming-desktop-config-schema.md

  §5.11（988–995）原文要求：
    「`tests/test_de_tokens.py` 必须对以下组合生成快照并逐字节比对：
      `(light, dark) × (care off, care on) × (accent teal, accent custom) ×
       (animations on/off)` = 16 份。」
    「生成器输出必须**确定**：不含时间戳、不含随机 ID、键按字母序。」
    「快照更新必须走 PR 并在描述里贴出 diff 摘要。」

本文件的设计原则 —— **快照不是"把当前输出抄一份当期望值"**：
除了 16 份快照（防回归），还有一组**直接解析契约正文**的断言：

  * §5.2 的 6 个 accent 变体（accent / strong / soft 明暗四色）从**文档表格**解析，
    与生成器输出比对 —— 生成器改错值，这里必挂（不是自己跟自己比）。
  * §5.10 的关怀模式覆盖表逐行解析，逐个令牌核对（正常值 + 关怀值两侧都比）。
  * §5.3–§5.8 的 12 个类别令牌清单从文档解析，核对 98 个令牌一个不少。

更新快照（首次生成或契约变更后，必须走 PR 并贴 diff 摘要）：

    MING_TOKENS_UPDATE_SNAPSHOTS=1 python3 -m unittest tests.test_de_tokens -v

或直接跑本文件并传 `--update`：

    python3 tests/test_de_tokens.py --update

默认**只比对不写入**：缺快照即失败，避免"没写过"被当成"通过"。
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
GEN_LIB = ROOT / "desktop" / "lib"
CONTRACT = ROOT / "docs" / "design" / "ming-desktop-config-schema.md"
SNAPSHOT_DIR = ROOT / "tests" / "tokens" / "snapshots"

UPDATE_ENV = "MING_TOKENS_UPDATE_SNAPSHOTS"
UPDATE_FLAGS = ("--update", "--update-snapshots")
_ARGV_UPDATE = any(flag in sys.argv for flag in UPDATE_FLAGS)

if str(GEN_LIB) not in sys.path:
    sys.path.insert(0, str(GEN_LIB))

from ming_tokens import build_tokens  # noqa: E402
from ming_tokens import tokens as T  # noqa: E402


# ---------------------------------------------------------------------------
# 契约 §5.11 的 16 个组合
# ---------------------------------------------------------------------------
ACCENT_CHOICES = ("teal", "custom")
CUSTOM_ACCENT_HEX = "#7A5AA8"   # 契约 §1.2：accent_custom 形如 ^#[0-9a-f]{6}$


def combos():
    """契约 §5.11 的笛卡尔积：2 × 2 × 2 × 2 = 16。"""
    return tuple(
        (theme, care, accent, animations)
        for theme in ("light", "dark")
        for care in (False, True)
        for accent in ACCENT_CHOICES
        for animations in (True, False)
    )


def combo_slug(theme, care, accent, animations):
    return "%s-care-%s-%s-anim-%s" % (
        theme,
        "on" if care else "off",
        accent,
        "on" if animations else "off",
    )


def combo_settings(theme, care, accent, animations):
    """组合 → settings.json 的原始 dict（走 settings_from_dict 归一化）。"""
    return {
        "appearance": {
            "theme": theme,
            "accent": accent,
            "accent_custom": CUSTOM_ACCENT_HEX if accent == "custom" else "",
            "animations": animations,
        },
        "care": {"enabled": care},
    }


def build(theme, care, accent, animations):
    return build_tokens(combo_settings(theme, care, accent, animations))


# ---------------------------------------------------------------------------
# 快照文本：一次生成的全部产物（§5.9 规则 7：tokens.json 与 tokens.css 同源）
# ---------------------------------------------------------------------------
ARTIFACTS = (
    ("tokens.css", "css"),
    ("tokens.json", "json_text"),
    ("tokens-gtk414.css", "gtk414_css"),
    ("tokens-gtk3.css", "gtk3_css"),
)
_SECTION_RE = re.compile(r"^##### (?P<name>.+) #####$")


def render_snapshot(built):
    chunks = []
    for label, key in ARTIFACTS:
        chunks.append("##### %s #####" % label)
        chunks.append(built[key].rstrip("\n"))
        chunks.append("")
    return "\n".join(chunks) + "\n"


def snapshot_path(theme, care, accent, animations):
    return SNAPSHOT_DIR / (combo_slug(theme, care, accent, animations) + ".txt")


def update_requested():
    env = os.environ.get(UPDATE_ENV, "")
    if env.strip().lower() not in ("", "0", "false", "no"):
        return True
    return _ARGV_UPDATE


# ---------------------------------------------------------------------------
# 差异定位：必须说清"哪个令牌变了 / before / after"
# ---------------------------------------------------------------------------
_KV_RE = re.compile(
    r'^\s*(?P<key>"(?:--)?[A-Za-z0-9_.\-]+"|--[A-Za-z0-9_.\-]+)\s*:\s*(?P<val>.*?)\s*$'
)


def _split_sections(text):
    sections = {}
    current = None
    buf = []
    for line in text.splitlines():
        match = _SECTION_RE.match(line)
        if match:
            if current is not None:
                sections[current] = buf
            current = match.group("name")
            buf = []
        elif current is not None:
            buf.append(line)
    if current is not None:
        sections[current] = buf
    return sections


def _kv_map(lines):
    """键 → [(值, 行号), ...]。同名键在 `.ming-theme-dark` / `.ming-care` 里会重复出现，
    因此按**出现顺序**记录全部值 —— 只留最后一个会把 :root 的差异藏起来。"""
    out = {}
    for index, line in enumerate(lines):
        match = _KV_RE.match(line)
        if not match:
            continue
        key = match.group("key").strip('"')
        value = match.group("val").rstrip(";").rstrip(",").strip()
        out.setdefault(key, []).append((value, index + 1))
    return out


def describe_differences(expected, actual):
    """返回人可读的差异清单（空列表 = 完全一致）。"""
    if expected == actual:
        return []
    problems = []
    expected_sections = _split_sections(expected)
    actual_sections = _split_sections(actual)

    for name in sorted(set(expected_sections) | set(actual_sections)):
        if name not in actual_sections:
            problems.append("[%s] 实际输出里整段缺失" % name)
            continue
        if name not in expected_sections:
            problems.append("[%s] 实际输出里多出一段（快照里没有）" % name)
            continue

        expected_lines = expected_sections[name]
        actual_lines = actual_sections[name]
        expected_kv = _kv_map(expected_lines)
        actual_kv = _kv_map(actual_lines)

        for key in sorted(set(expected_kv) | set(actual_kv)):
            expected_occurrences = expected_kv.get(key, [])
            actual_occurrences = actual_kv.get(key, [])
            if not actual_occurrences:
                problems.append(
                    "[%s] 令牌 %s 在输出中缺失（快照期望 %s）"
                    % (name, key, expected_occurrences[0][0])
                )
                continue
            if not expected_occurrences:
                problems.append(
                    "[%s] 令牌 %s 是新出现的（实际 %s，快照里没有）"
                    % (name, key, actual_occurrences[0][0])
                )
                continue
            if len(expected_occurrences) != len(actual_occurrences):
                problems.append(
                    "[%s] 令牌 %s 出现次数变了：before=%d 次  after=%d 次"
                    % (name, key, len(expected_occurrences), len(actual_occurrences))
                )
            for occurrence, ((before, before_line), (after, after_line)) in enumerate(
                zip(expected_occurrences, actual_occurrences), start=1
            ):
                if before == after:
                    continue
                suffix = "" if len(expected_occurrences) == 1 else "（第 %d 处）" % occurrence
                problems.append(
                    "[%s] 令牌 %s%s 变了：before=%s  after=%s（快照第 %d 行 / 实际第 %d 行）"
                    % (name, key, suffix, before, after, before_line, after_line)
                )

        # 非键值行（注释、花括号、_meta 列表等）也要能指出差异
        expected_rest = [l for l in expected_lines if not _KV_RE.match(l)]
        actual_rest = [l for l in actual_lines if not _KV_RE.match(l)]
        for index in range(max(len(expected_rest), len(actual_rest))):
            left = expected_rest[index] if index < len(expected_rest) else "<缺行>"
            right = actual_rest[index] if index < len(actual_rest) else "<缺行>"
            if left != right:
                problems.append(
                    "[%s] 结构行不同：before=%r  after=%r" % (name, left, right)
                )
    return problems


# ---------------------------------------------------------------------------
# 契约文档解析器 —— 期望值来自**文档正文**，不手抄常量
# ---------------------------------------------------------------------------
def contract_lines():
    return CONTRACT.read_text(encoding="utf-8").splitlines()


def contract_section(start, end):
    """取 `### start` 到 `### end` 之间的行（不含两端标题行）。"""
    lines = contract_lines()
    begin = None
    for index, line in enumerate(lines):
        if line.strip().startswith("### " + start):
            begin = index
            break
    if begin is None:
        raise AssertionError("契约里找不到章节 ### %s" % start)
    finish = None
    for index in range(begin + 1, len(lines)):
        if lines[index].strip().startswith("### " + end):
            finish = index
            break
    if finish is None:
        raise AssertionError("契约里找不到章节 ### %s（%s 的结束边界）" % (end, start))
    return lines[begin:finish]


def table_rows(segment):
    """把 markdown 表格拆成单元格列表（跳过表头分隔行）。"""
    rows = []
    for line in segment:
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        rows.append(cells)
    return rows


def first_code_span(cell):
    match = re.match(r"`([^`]+)`", cell)
    return match.group(1) if match else None


def contract_color_tokens(dark):
    """§5.2 的颜色令牌表（浅色 3 列 / 深色 2 列）。"""
    tokens = {}
    for cells in table_rows(contract_section("5.2", "5.3")):
        name = first_code_span(cells[0]) if cells else None
        if not name or not name.startswith("color-"):
            continue
        if dark and len(cells) == 2:
            tokens[name] = cells[1].strip("`")
        elif not dark and len(cells) == 3:
            tokens[name] = cells[1].strip("`")
    return tokens


HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def contract_accent_variants():
    """§5.2「强调色变体」表 → {accent: (accent, strong, soft_light, soft_dark)}。

    只收契约里**给了字面色值**的 accent（teal…red）；`custom` 行只有定性描述，
    由调用方单独处理（契约未给可复现算法）。
    """
    variants = {}
    for cells in table_rows(contract_section("5.2", "5.3")):
        if len(cells) != 4:
            continue
        name = first_code_span(cells[0])
        if name not in ("teal", "blue", "green", "purple", "orange", "red", "custom"):
            continue
        accent = cells[1].strip("`")
        strong = cells[2].strip("`")
        if not HEX_RE.match(accent) or not HEX_RE.match(strong):
            continue
        soft_hexes = re.findall(r"#[0-9A-Fa-f]{6}", cells[3])
        if len(soft_hexes) != 2:
            continue
        variants[name] = (accent, strong, soft_hexes[0], soft_hexes[1])
    return variants


def contract_care_literal_overrides():
    """§5.10 覆盖表里**两侧都是字面值**的行 → {token: (正常值, 关怀模式值)}。

    `line-height-*` / `duration-*` / `size-*` 的规则行用通配名（`line-height-*`），
    不是具体令牌，自然落不进这里 —— 那些由规则类断言覆盖。
    """
    overrides = {}
    for cells in table_rows(contract_section("5.10", "5.11")):
        if len(cells) != 4:
            continue
        token = first_code_span(cells[0])
        if not token or not re.fullmatch(r"[a-z0-9-]+", token):
            continue
        values = []
        for cell in cells[1:3]:
            match = re.fullmatch(r"`([^`]+)`", cell)
            values.append(match.group(1) if match else None)
        if values[0] and values[1]:
            overrides[token] = (values[0], values[1])
    return overrides


def contract_care_default(key):
    """从契约 §1.11 的 `care` 默认值表解析某个键的默认值（如 care.text_scale）。"""
    for cells in table_rows(contract_section("1.11", "1.12")):
        name = first_code_span(cells[0]) if cells else None
        if name == key and len(cells) >= 3:
            return cells[2].strip("`")
    raise AssertionError("契约 §1.11 里找不到 %s 的默认值" % key)


def round_half_up(value):
    """契约 §5.10「`round()`」的取整语义（.5 向上，不用 Python 的银行家舍入）。"""
    return int(value + 0.5)


#: 非 CSS 令牌（§5.10 962–965）：只进 tokens.json，不属于 §5.9 规则 1 的 12 个类别
NON_CSS_KEYS = ("cursor_size", "notification_timeout", "double_click_speed", "show_labels")


def _is_css_token(name):
    return name not in NON_CSS_KEYS


CATEGORY_PREFIXES = {
    "color": ("color-",),
    "space": ("space-",),
    "font-size": ("font-size-",),
    "radius": ("radius-",),
    "shadow": ("shadow-",),
    "duration": ("duration-",),
    "ease": ("ease-",),
    "size": ("size-",),
    "border-width": ("border-width",),
    "opacity": ("opacity-",),
    "z": ("z-",),
}


def contract_token_names():
    """从 §5.2–§5.8 的表格里解析出 12 个类别的令牌名清单。

    `line-height-*` 不在表格里单列 —— §5.4 规定「行高按比例同步缩放」，
    因此每个 `font-size-X` 都对应一个 `line-height-X`（契约原文 782–783 行）。
    """
    names = {category: [] for category in T.CATEGORY_ORDER}

    def collect(segment, categories):
        for cells in table_rows(segment):
            name = first_code_span(cells[0]) if cells else None
            if not name:
                continue
            for category in categories:
                prefixes = CATEGORY_PREFIXES[category]
                if any(name == p or name.startswith(p) for p in prefixes):
                    if name not in names[category]:
                        names[category].append(name)
                    break

    collect(contract_section("5.2", "5.3"), ("color",))
    collect(contract_section("5.3", "5.4"), ("space",))
    collect(contract_section("5.4", "5.5"), ("font-size",))
    collect(contract_section("5.5", "5.6"), ("radius",))
    collect(contract_section("5.6", "5.7"), ("shadow",))
    collect(contract_section("5.7", "5.8"), ("duration", "ease"))
    collect(contract_section("5.8", "5.9"), ("size", "border-width", "opacity", "z"))

    names["line-height"] = [
        "line-height-" + name[len("font-size-"):] for name in names["font-size"]
    ]
    return names


# ===========================================================================
# 1) 16 份快照（契约 §5.11 的逐字节比对）
# ===========================================================================
class TokenSnapshotTests(unittest.TestCase):
    """契约 §5.11：16 个组合各一份快照，逐字节比对。"""

    def _check(self, theme, care, accent, animations):
        path = snapshot_path(theme, care, accent, animations)
        actual = render_snapshot(build(theme, care, accent, animations))

        if update_requested():
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(actual)
            return

        if not path.exists():
            self.fail(
                "缺少快照 %s（契约 §5.11 要求 16 份）。"
                "首次生成请跑：%s=1 python3 -m unittest tests.test_de_tokens"
                % (path.name, UPDATE_ENV)
            )

        expected = path.read_text(encoding="utf-8")
        problems = describe_differences(expected, actual)
        if problems:
            head = problems[:40]
            more = "" if len(problems) <= 40 else "\n  …另有 %d 处差异" % (len(problems) - 40)
            self.fail(
                "快照不一致：%s（共 %d 处）\n  %s%s"
                % (path.name, len(problems), "\n  ".join(head), more)
            )

    def test_snapshot_directory_has_exactly_the_16_contract_combinations(self):
        if update_requested():
            self.skipTest("更新模式下不校验清单")
        self.assertTrue(SNAPSHOT_DIR.is_dir(), "快照目录不存在：%s" % SNAPSHOT_DIR)
        expected = {snapshot_path(*combo).name for combo in combos()}
        actual = {p.name for p in SNAPSHOT_DIR.glob("*.txt")}
        self.assertEqual(sorted(expected), sorted(actual), "快照文件集合与契约 §5.11 的 16 个组合不符")


def _make_snapshot_case(theme, care, accent, animations):
    def case(self):
        self._check(theme, care, accent, animations)

    case.__doc__ = "快照：theme=%s care=%s accent=%s animations=%s" % (
        theme,
        "on" if care else "off",
        accent,
        "on" if animations else "off",
    )
    return case


for _combo in combos():
    setattr(
        TokenSnapshotTests,
        "test_snapshot_" + combo_slug(*_combo).replace("-", "_"),
        _make_snapshot_case(*_combo),
    )
del _combo


# ===========================================================================
# 2) 确定性 / 幂等（契约 §5.9 规则 5 + §5.11「输出必须确定」+ §6「令牌确定」）
# ===========================================================================
class DeterminismTests(unittest.TestCase):
    def test_two_generations_are_byte_identical(self):
        for combo in combos():
            with self.subTest(combo=combo_slug(*combo)):
                first = build(*combo)
                second = build(*combo)
                for label, key in ARTIFACTS:
                    self.assertEqual(
                        first[key],
                        second[key],
                        "同输入两次生成 %s 不一致（契约 §5.9 规则 5 / §5.11）" % label,
                    )

    def test_deterministic_across_processes_with_different_hash_seeds(self):
        """跨进程 + 不同 PYTHONHASHSEED：sha256 必须相同（契约 §6「令牌确定」）。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            settings_path = tmp_path / "settings.json"
            settings_path.write_text(
                json.dumps(combo_settings("dark", True, "teal", True), ensure_ascii=False),
                encoding="utf-8",
            )
            digests = []
            for seed in ("0", "12345"):
                out_dir = tmp_path / ("out-" + seed)
                env = dict(os.environ)
                env["PYTHONPATH"] = str(GEN_LIB)
                env["PYTHONHASHSEED"] = seed
                proc = subprocess.run(
                    [
                        sys.executable, "-m", "ming_tokens.cli",
                        "--settings", str(settings_path),
                        "--out-dir", str(out_dir),
                        "--quiet",
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 0, "生成器退出码非 0：%s" % proc.stderr)
                digests.append(
                    {
                        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                        for path in sorted(out_dir.iterdir())
                    }
                )
            self.assertEqual(digests[0], digests[1], "不同 PYTHONHASHSEED 下产物 sha256 不同")

    def test_output_contains_no_timestamp_or_random_id(self):
        """§5.11：不含时间戳、不含随机 ID。"""
        forbidden = (
            re.compile(r"\b20\d\d-\d\d-\d\dT\d\d:\d\d"),   # ISO 时间戳
            re.compile(r"\b\d{10}\b"),                      # unix 秒
            re.compile(r"\b\d{13}\b"),                      # unix 毫秒
            re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"),  # uuid
            re.compile(r"\b[0-9a-f]{32}\b"),                # md5
        )
        for combo in combos():
            built = build(*combo)
            for label, key in ARTIFACTS:
                text = built[key]
                for pattern in forbidden:
                    with self.subTest(combo=combo_slug(*combo), artifact=label):
                        self.assertIsNone(
                            pattern.search(text),
                            "%s 里出现疑似时间戳/随机 ID：%r"
                            % (label, pattern.search(text).group(0) if pattern.search(text) else ""),
                        )

    def test_json_keys_are_sorted(self):
        """§5.11：键按字母序。"""
        for combo in combos():
            built = build(*combo)
            serialized = json.loads(built["json_text"])
            with self.subTest(combo=combo_slug(*combo)):
                self.assertEqual(
                    list(serialized),
                    sorted(serialized),
                    "tokens.json 序列化后的键不是字母序",
                )


# ===========================================================================
# 3) 令牌完整性：98 个 / 12 个类别（契约 §5.9 规则 2）
# ===========================================================================
class TokenCompletenessTests(unittest.TestCase):
    def test_98_css_tokens_across_12_categories(self):
        built = build("light", False, "teal", True)
        meta = built["json"]["_meta"]
        self.assertEqual(meta["css_token_total"], 98, "CSS 令牌总数不是 98")
        self.assertEqual(
            tuple(meta["counts"]),
            T.CATEGORY_ORDER,
            "类别顺序必须与契约 §5.9 规则 1 一致",
        )
        expected = {
            "color": 26, "space": 11, "font-size": 9, "line-height": 9,
            "radius": 6, "shadow": 6, "duration": 5, "ease": 4,
            "size": 11, "border-width": 1, "opacity": 2, "z": 8,
        }
        for category, count in expected.items():
            with self.subTest(category=category):
                self.assertEqual(meta["counts"].get(category), count, "%s 类别计数不对" % category)
        self.assertEqual(sum(expected.values()), 98)

    def test_every_contract_token_name_is_emitted(self):
        """令牌名清单从契约 §5.2–§5.8 解析后逐个核对（不是手抄常量）。"""
        names = contract_token_names()
        declared_total = sum(len(v) for v in names.values())
        self.assertEqual(declared_total, 98, "契约解析出的令牌总数不是 98：%r"
                         % {k: len(v) for k, v in names.items()})

        built = build("light", False, "teal", True)
        css_tokens = [n for n in built["tokens"] if _is_css_token(n)]
        self.assertEqual(len(css_tokens), 98, "CSS 令牌总数不是 98")
        for category in T.CATEGORY_ORDER:
            with self.subTest(category=category):
                emitted = sorted(n for n in css_tokens if T.category_of(n) == category)
                self.assertEqual(
                    emitted,
                    sorted(names[category]),
                    "%s 类别的令牌集合与契约不符" % category,
                )

    def test_all_98_vars_appear_in_css_root_block(self):
        built = build("light", False, "teal", True)
        css = built["css"]
        root = css.split(":root {", 1)[1].split("\n}", 1)[0]
        declared = set(re.findall(r"(--ming-[a-z0-9-]+):", root))
        self.assertEqual(len(declared), 98, "tokens.css 的 :root 块里不是 98 个变量")
        for name in built["tokens"]:
            if not _is_css_token(name):
                continue
            with self.subTest(token=name):
                self.assertIn(T.css_var(name), declared)

    def test_json_is_machine_readable_mirror_of_css(self):
        """§5.9 规则 7：tokens.json 是 tokens.css 的镜像，值必须同源。"""
        for combo in combos():
            built = build(*combo)
            css = built["css"]
            root = css.split(":root {", 1)[1].split("\n}", 1)[0]
            css_values = dict(re.findall(r"(--ming-[a-z0-9-]+):\s*([^;]+);", root))
            payload = built["json"]
            for name, value in css_values.items():
                with self.subTest(combo=combo_slug(*combo), token=name):
                    self.assertEqual(payload.get(name), value.strip(),
                                     "%s 在 tokens.json 与 tokens.css 里不一致" % name)


# ===========================================================================
# 4) 契约一致性：accent 6 色从 §5.2 正文解析后比对
# ===========================================================================
class ContractAccentTests(unittest.TestCase):
    def test_six_accent_variants_light_match_contract_5_2(self):
        variants = contract_accent_variants()
        self.assertEqual(
            set(variants),
            {"teal", "blue", "green", "purple", "orange", "red"},
            "契约 §5.2 的强调色变体表解析不全（应为 6 个 accent）",
        )
        for accent, (expected, expected_strong, expected_soft_light, _) in variants.items():
            built = build("light", False, accent, True)
            with self.subTest(accent=accent, token="color-accent"):
                self.assertEqual(built["tokens"]["color-accent"], expected,
                                 "accent=%s 的 --ming-color-accent 与契约 §5.2 不符" % accent)
            with self.subTest(accent=accent, token="color-accent-strong"):
                self.assertEqual(built["tokens"]["color-accent-strong"], expected_strong,
                                 "accent=%s 的 --ming-color-accent-strong 与契约 §5.2 不符" % accent)
            with self.subTest(accent=accent, token="color-accent-soft"):
                self.assertEqual(built["tokens"]["color-accent-soft"], expected_soft_light,
                                 "accent=%s 的浅色 --ming-color-accent-soft 与契约 §5.2 不符" % accent)

    def test_six_accent_variants_dark_soft_match_contract_5_2(self):
        """§5.2 变体表第三列斜杠后是**深色** soft 值。"""
        variants = contract_accent_variants()
        for accent, (_, _, _, expected_soft_dark) in variants.items():
            built = build("dark", False, accent, True)
            with self.subTest(accent=accent):
                self.assertEqual(built["tokens"]["color-accent-soft"], expected_soft_dark,
                                 "accent=%s 的深色 --ming-color-accent-soft 与契约 §5.2 不符" % accent)

    def test_teal_dark_accent_matches_contract_dark_palette(self):
        """§5.2 深色表：teal 的 accent / strong / soft 有冻结值。"""
        dark_palette = contract_color_tokens(dark=True)
        self.assertEqual(len(dark_palette), 26, "契约 §5.2 深色表解析出的令牌数不是 26")
        built = build("dark", False, "teal", True)
        for name in ("color-accent", "color-accent-strong", "color-accent-soft"):
            with self.subTest(token=name):
                self.assertEqual(built["tokens"][name], dark_palette[name],
                                 "深色 teal 的 %s 与契约 §5.2 深色表不符" % name)

    def test_light_palette_matches_contract_5_2(self):
        light_palette = contract_color_tokens(dark=False)
        self.assertEqual(len(light_palette), 26, "契约 §5.2 浅色表解析出的令牌数不是 26")
        built = build("light", False, "teal", True)
        for name, expected in light_palette.items():
            with self.subTest(token=name):
                self.assertEqual(built["tokens"][name], expected,
                                 "--ming-%s 与契约 §5.2 浅色表不符" % name)

    def test_custom_accent_falls_back_to_teal_and_records_gap(self):
        """契约 §5.2 的 custom 行只有定性描述 → 生成器回退 teal 并记 gap（不发明值）。"""
        built = build("light", False, "custom", True)
        self.assertEqual(built["tokens"]["color-accent"], T.ACCENT_VARIANTS["teal"][0])
        self.assertTrue(
            any("custom" in gap for gap in built["gaps"]),
            "accent=custom 回退 teal 必须在 gaps 里留痕，否则是静默降级",
        )


# ===========================================================================
# 5) 关怀模式覆盖：与 §5.10 表格逐值核对
# ===========================================================================
class ContractCareModeTests(unittest.TestCase):
    #: 契约 §5.10 表里必须逐值核对的关键覆盖（≥10 条，覆盖字号/图标/控件/间距/边框/透明度/颜色）
    KEY_OVERRIDES = (
        "font-size-body",
        "font-size-title",
        "size-icon-sm",
        "size-icon-xl",
        "size-dock-item",
        "size-control-height",
        "size-control-height-lg",
        "size-hit-target-min",
        "size-focus-ring",
        "space-1",
        "space-4",
        "border-width",
        "opacity-disabled",
        "opacity-muted",
        "color-text",
        "color-text-muted",
        "color-border",
        "color-focus",
        "color-danger",
        "color-success",
    )

    def test_key_care_overrides_match_contract_5_10_row_by_row(self):
        overrides = contract_care_literal_overrides()
        self.assertEqual(
            len(overrides), 29,
            "契约 §5.10 覆盖表解析出的字面值行数不是 29：%d" % len(overrides),
        )
        for token in self.KEY_OVERRIDES:
            self.assertIn(token, overrides, "契约 §5.10 里没有 %s 的字面值行" % token)

        care_off = build("light", False, "teal", True)["tokens"]
        care_on = build("light", True, "teal", True)["tokens"]
        for token in self.KEY_OVERRIDES:
            expected_normal, expected_care = overrides[token]
            with self.subTest(token=token, side="normal"):
                self.assertEqual(
                    care_off[token], expected_normal,
                    "%s 的正常值与契约 §5.10 不符" % token,
                )
            with self.subTest(token=token, side="care"):
                self.assertEqual(
                    care_on[token], expected_care,
                    "%s 的关怀模式值与契约 §5.10 不符" % token,
                )

    def test_all_literal_care_overrides_match_contract_5_10(self):
        overrides = contract_care_literal_overrides()
        care_off = build("light", False, "teal", True)["tokens"]
        care_on = build("light", True, "teal", True)["tokens"]
        for token, (expected_normal, expected_care) in overrides.items():
            with self.subTest(token=token):
                self.assertEqual(care_off[token], expected_normal,
                                 "%s 正常值与契约不符" % token)
                self.assertEqual(care_on[token], expected_care,
                                 "%s 关怀模式值与契约不符" % token)

    def test_rule_based_care_overrides_match_contract_5_10_rules(self):
        """§5.10 的**规则类**行：字号/行高同倍率、duration 归零、space-5+ 不变。"""
        care_on = build("light", True, "teal", True)["tokens"]
        care_off = build("light", False, "teal", True)["tokens"]

        # 倍率来自契约 §1.11 的 care.text_scale 默认值，不手抄 1.25
        text_scale = float(contract_care_default("care.text_scale"))
        self.assertEqual(text_scale, 1.25)

        # 930–936 + 937：字号与行高用同一个倍率、同一取整规则
        for name, value in care_off.items():
            if not name.startswith(("font-size-", "line-height-")):
                continue
            with self.subTest(token=name):
                self.assertEqual(
                    care_on[name],
                    "%dpx" % round_half_up(int(value[:-2]) * text_scale),
                    "%s 未按 §5.10（×care.text_scale，round()）缩放" % name,
                )

        # 938–942：图标类用 care.icon_scale
        icon_scale = float(contract_care_default("care.icon_scale"))
        for name in T.CARE_ICON_SCALED:
            with self.subTest(token=name):
                self.assertEqual(
                    care_on[name],
                    "%dpx" % round_half_up(int(care_off[name][:-2]) * icon_scale),
                    "%s 未按 §5.10（×care.icon_scale）缩放" % name,
                )

        # 953：care.motion != normal → 全部 duration 归零
        for name in care_off:
            if not name.startswith("duration-"):
                continue
            with self.subTest(token=name):
                self.assertEqual(care_on[name], "0ms",
                                 "%s 在关怀模式下必须归零（§5.10 953）" % name)

        # 951：space-5 及以上不变
        for name, value in care_off.items():
            if not name.startswith("space-"):
                continue
            if name in ("space-1", "space-2", "space-3", "space-4"):
                continue
            with self.subTest(token=name):
                self.assertEqual(care_on[name], value,
                                 "%s 在关怀模式下必须保持不变（§5.10 951）" % name)

    def test_care_mode_does_not_change_radius(self):
        """§5.10 未规定 radius 覆盖 → 关怀模式下不变，且必须留 gap 记录。"""
        care_off = build("light", False, "teal", True)
        care_on = build("light", True, "teal", True)
        for name in care_off["tokens"]:
            if not name.startswith("radius-"):
                continue
            with self.subTest(token=name):
                self.assertEqual(care_on["tokens"][name], care_off["tokens"][name])
        self.assertTrue(
            any("radius" in gap for gap in care_on["gaps"]),
            "radius 在 §5.10 未定义，必须在 gaps 里显式记一条",
        )

    def test_non_css_care_tokens_match_contract_5_10(self):
        """§5.10 962–965：光标 36 / 通知 8000 / 双击 600 / dock 标签显示。"""
        care_on = build("light", True, "teal", True)["tokens"]
        self.assertEqual(care_on["cursor_size"], 36)
        self.assertEqual(care_on["notification_timeout"], 8000)
        self.assertEqual(care_on["double_click_speed"], 600)
        self.assertIs(care_on["show_labels"], True)


# ===========================================================================
# 6) 曾经的契约/实现不一致（已修复，用例留作回归防线）
# ===========================================================================
class KnownContractDeviationsTests(unittest.TestCase):
    """这里记录"代码与契约曾经不一致"的地方，避免悄悄漂移回去。

    本类原有一条 `@unittest.expectedFailure`（深色块 accent 恒为 teal）；该缺陷
    已修复，标记随之删除，用例变成正常断言。**不要**再把 expectedFailure 加回来。
    """

    def test_dark_theme_class_keeps_selected_accent_variant(self):
        """深色块 accent 三件套 == 该 accent 在契约 §5.2 里的深色值，且 != 浅色值。"""
        variants = contract_accent_variants()
        self.assertEqual(len(variants), 6, "契约 §5.2 的强调色变体表解析不全")
        for accent, (light_accent, _, _, _) in variants.items():
            built = build("light", False, accent, True)
            block = built["css"].split(".ming-theme-dark {", 1)[1].split("\n}", 1)[0]
            values = dict(re.findall(r"(--ming-[a-z0-9-]+):\s*([^;]+);", block))
            dark_tokens = build("dark", False, accent, True)["tokens"]
            with self.subTest(accent=accent, token="color-accent"):
                self.assertEqual(
                    values["--ming-color-accent"],
                    dark_tokens["color-accent"],
                    "accent=%s：.ming-theme-dark 块里的强调色没有跟随 accent 变体" % accent,
                )
            with self.subTest(accent=accent, token="color-accent"):
                self.assertNotEqual(
                    values["--ming-color-accent"], light_accent,
                    "accent=%s：深色块的强调色与浅色值相同，深底对比度不足（§5.2 745）" % accent,
                )
            for token in ("--ming-color-accent-strong", "--ming-color-accent-soft"):
                with self.subTest(accent=accent, token=token):
                    self.assertEqual(
                        values[token], dark_tokens[token[len("--ming-"):]],
                        "accent=%s：深色块的 %s 没有跟随 accent 变体" % (accent, token),
                    )



# ---------------------------------------------------------------------------
# 直接运行本文件时支持 --update（unittest 自己的 argv 解析不认这个开关）
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    unittest.main(argv=[a for a in sys.argv if a not in UPDATE_FLAGS])

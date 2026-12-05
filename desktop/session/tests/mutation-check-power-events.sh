#!/bin/bash
# 变异测试：把 B22 的五条关键约束改错，确认 test-power-events 一定 FAIL。
#
# 用法（在仓库根或任意目录跑）：
#   bash desktop/session/tests/mutation-check-power-events.sh
#
# 为什么需要它：gpuhome（唯一 Linux 构建机）停机，C 单测只能在 macOS 上跑。
# 光有"31 条全 PASS"不能证明用例真的钉住了行为（把断言删掉也能全 PASS）。
# 这里对 session-power-events.c 的**临时副本**注入 5 个"看起来合理"的错误，
# 每一个都必须让套件变红；基线（未变异）必须绿。
#
# 范式照 desktop/shell/tests/mutation_check_launcher.py：自备份、自还原、
# 任何一步失败都以非 0 退出。本脚本**从不修改仓库里的源文件** ——
# 变异只发生在 mktemp 出来的副本上，所以中断也不会留下脏文件。
#
# 变异列表：
#   m1 收到 Lock 信号 → 忽略（不锁屏）            ← B22 的原始缺陷形态
#   m2 去掉幂等（重复 Lock 每次都接受）            ← 会 spawn 多个 ming-lock
#   m3 去掉锁屏失败的 D13 兜底（返回 NONE）        ← 失败后静默
#   m4 PrepareForSleep(true) → 不锁屏              ← 带着未锁的屏幕休眠
#   m5 电源键 ask 在 shell 不可用时降级为 shutdown ← 误关机
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$(cd "$HERE/../src" && pwd)"
TEST="$HERE/test-power-events.c"
EVENTS="$SRC/session-power-events.c"
CMK_TARBALL="${CMK_TARBALL:-$HOME/pm-hub/toolchains/src/cmocka-1.1.7.tar.xz}"

WORK="$(mktemp -d "${TMPDIR:-/tmp}/ming-mut-power.XXXXXX")"
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT INT TERM

# ---- 准备 cmocka 1.1.7（头与库**必须同版本**，见 toolchains/README-cmocka-trap.md）----
CMK="$WORK/cmocka"
mkdir -p "$CMK"
if ! tar xf "$CMK_TARBALL" -C "$CMK" 2>/dev/null; then
  echo "❌ 找不到 cmocka 1.1.7 源码：$CMK_TARBALL" >&2
  echo "   （可用 CMK_TARBALL=<路径> 指定；或先跑 pm-hub/toolchains/README.md 的重建步骤）" >&2
  exit 2
fi
CMKSRC="$CMK/cmocka-1.1.7"
# cmocka.c 只在定义了 HAVE_CONFIG_H 时才 include config.h；这里不定义，
# 让它走内置兜底，因此不需要 cmake（Mac 上没装 cmake）。
if ! clang -std=c11 -O1 -D_GNU_SOURCE -I"$CMKSRC/include" -c "$CMKSRC/src/cmocka.c" \
      -o "$WORK/cmocka.o" 2>"$WORK/cmocka.build"; then
  echo "❌ cmocka 编译失败："; cat "$WORK/cmocka.build"; exit 2
fi
ar rcs "$WORK/libcmocka.a" "$WORK/cmocka.o" || exit 2
CMOCKA_INC="$CMKSRC/include"
CMOCKA_LIB="$WORK/libcmocka.a"

build_and_run() {  # $1=源码文件 $2=输出名 → 打印 PASSED/FAILED 摘要，返回测试退出码
  local file="$1" bin="$WORK/t-$2"
  if ! clang -std=c11 -O1 -I"$CMOCKA_INC" -I"$SRC" "$TEST" "$file" \
        "$CMOCKA_LIB" -o "$bin" 2>"$WORK/$2.build"; then
    echo "  ⚠️  编译失败（变异引入语法错误，不算有效变异）"; return 99
  fi
  "$bin" 2>&1 | grep -E '^\[==========\]|^\[  PASSED  \]|^\[  FAILED  \]' | tr '\n' ' '
  # PIPESTATUS 必须**紧跟**管道取：后面任何一条命令都会把它冲成 0。
  local rc=${PIPESTATUS[0]}
  echo
  return "$rc"
}

mutate() {  # $1=名字 → 在 $WORK/$1.c 生成变异副本
  python3 - "$EVENTS" "$WORK/$1.c" "$1" <<'PY'
import sys
src, dst, mode = sys.argv[1], sys.argv[2], sys.argv[3]
text = open(src).read()
MUT = {
 "m1": ('''        return accept_lock(st, "lock-signal");''',
        '''        return ignore("lock-signal");'''),
 "m2": ('''        if (st->lock_requested)
            return suppress_lock(st, "duplicate-lock-signal");
        return accept_lock(st, "lock-signal");''',
        '''        return accept_lock(st, "lock-signal");'''),
 "m3": ('''    return MING_POWER_FALLBACK_LOGINCTL;''',
        '''    return MING_POWER_FALLBACK_NONE;'''),
 "m4": ('''        return accept_lock(st, "prepare-for-sleep");''',
        '''        return ignore("prepare-for-sleep");'''),
 "m5": ('''        return MING_POWER_KEY_NONE; /* 宁可电源键不响应，也不误关机 */''',
        '''        return MING_POWER_KEY_SHUTDOWN;'''),
}
old, new = MUT[mode]
if old not in text:
    sys.exit("mutation anchor not found: " + mode)
open(dst, "w").write(text.replace(old, new, 1))
PY
}

echo "== 基线（未变异，必须 PASS）=="
cp "$EVENTS" "$WORK/base.c"
build_and_run "$WORK/base.c" base; base_rc=$?
if [ "$base_rc" -ne 0 ]; then echo "❌ 基线不绿（exit=${base_rc}），后面的结论无效"; exit 2; fi
echo "  ✅ 基线 PASS"
echo

caught=0
for m in m1 m2 m3 m4 m5; do
  case "$m" in
    m1) label="收到 Lock 信号 → 忽略（不锁屏）" ;;
    m2) label="去掉幂等（重复 Lock 每次都接受）" ;;
    m3) label="去掉锁屏失败的 D13 兜底（返回 NONE）" ;;
    m4) label="PrepareForSleep(true) → 不锁屏" ;;
    m5) label="电源键 ask 在 shell 不可用时降级为 shutdown（误关机）" ;;
  esac
  echo "== ${m}: ${label} =="
  if ! mutate "$m"; then echo "  ❌ 变异未生效"; continue; fi
  build_and_run "$WORK/$m.c" "$m"; rc=$?
  if [ "$rc" -eq 99 ]; then continue; fi
  if [ "$rc" -ne 0 ]; then
    echo "  ✅ 变异被抓住（exit=${rc}）"; caught=$((caught + 1))
  else
    echo "  ❌ 变异存活（exit=0）—— 用例没钉住这条行为"
  fi
  echo
done

echo "== 汇总：${caught}/5 个变异被抓住 =="
[ "$caught" -eq 5 ] || exit 1

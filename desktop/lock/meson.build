# 职责：ming-lock 的构建定义 —— 会话锁屏（Session1.Lock 拉起）。
#       override-redirect 全屏 + 抓键盘/指针 + 时钟 + PAM 密码输入。
# 契约：docs/design/ming-desktop-dbus-api.md（§2.1 Lock）
# 状态：DE-MING-2650（PAM 接入替换 M2 桩；M6 换 xcb + tokens 视觉）
# 负责人：ming-shell（锁屏层）

x11_dep = dependency('x11')
pam_dep = dependency('pam')

ming_lock = executable(
  'ming-lock',
  files('src/main.c', 'src/auth.c'),
  dependencies: [x11_dep, pam_dep],
  install: true,
  install_dir: get_option('bindir'),
)

summary({
  'ming-lock': 'M2: override-redirect fullscreen + grab + clock + PAM password',
}, section: 'ming-lock')

# 认证核心单测（DE-MING-2650）：不依赖 X11，直接编译源文件。
test_auth = executable(
  'test-lock-auth',
  files('tests/test-auth.c', 'src/auth.c'),
  dependencies: [pam_dep],
)

test('lock-auth-tri-state', test_auth,
  args: ['root', 'definitely-wrong-password'],
  should_fail: true,
)

test('lock-auth-backoff', test_auth,
  args: ['--backoff'],
)

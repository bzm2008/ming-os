# 职责：ming-lock 的构建定义 —— 会话锁屏（Session1.Lock 拉起）。
#       override-redirect 全屏 + 抓键盘/指针 + 时钟 + PAM 密码输入。
# 契约：docs/design/ming-desktop-dbus-api.md（§2.1 Lock）
# 状态：DE-MING-2650（PAM 接入替换 M2 桩；M6 换 xcb + tokens 视觉）
# 负责人：ming-shell（锁屏层）

x11_dep = dependency('x11')
pam_dep = dependency('pam')
# 文字渲染：cairo + Pango（cairo-xlib surface）。Xlib core font 是 8-bit 编码，
# 画不了中文；锁屏文案全是中文，必须走 Pango。
cairo_dep = dependency('cairo')
pango_dep = dependency('pango')
pangocairo_dep = dependency('pangocairo')

ming_lock = executable(
  'ming-lock',
  files('src/main.c', 'src/auth.c', 'src/lock-visual.c'),
  dependencies: [x11_dep, pam_dep, cairo_dep, pango_dep, pangocairo_dep, dependency('xkbcommon')],
  install: true,
  install_dir: get_option('bindir'),
)

summary({
  'ming-lock': 'M2: override-redirect fullscreen + grab + clock + PAM password (cairo/pango text)',
}, section: 'ming-lock')

# PAM 配置模板（DE-MING-2650）：装到 /etc/pam.d/ming-lock，属主 root:root 0644。
# 缺这个文件时 ming-lock 一律拒绝解锁（fail-closed），所以必须随包安装。
# 注意用**绝对路径** /etc/pam.d，不用 get_option('sysconfdir')：libpam 的配置目录
# 是编译期硬编码的 /etc/pam.d，而本工程 prefix 默认 /usr/local，
# 走 sysconfdir 会装到 /usr/local/etc/pam.d —— 那里 libpam 根本不读。
install_data(
  'pam.d/ming-lock',
  install_dir: '/etc/pam.d',
  install_mode: 'rw-r--r--',
)

# 认证核心单测（DE-MING-2650）：不依赖 X11，直接编译源文件。
test_auth = executable(
  'test-lock-auth',
  files('tests/test-auth.c', 'src/auth.c'),
  dependencies: [pam_dep],
)

# ① 空口令/空用户必须一律拒绝（绝不能返回 1）。
test('lock-auth-nullcases', test_auth,
  args: ['--nullcases'],
)

# ② 错误口令 → 0（不得为 1；PAM 配置缺失时为 -1，同样算拒绝）。
#    这里只断言"不是通过"：容器内 PAM 配置可能缺失，-1 也是合法拒绝。
test('lock-auth-wrong-password', test_auth,
  args: ['root', 'definitely-wrong-password'],
  should_fail: true,
)

# ③ 失败计数与指数退避：0/0/2/4/8/16/30/30。
test('lock-auth-backoff', test_auth,
  args: ['--backoff'],
)

# Offscreen rendering only. No X11 connection, grab, PAM or session required.
test_lock_render = executable(
  'test-lock-render',
  files('tests/test-render.c', 'src/lock-visual.c'),
  include_directories: include_directories('src'),
  dependencies: [cairo_dep, pango_dep, pangocairo_dep],
  install: false,
)
test('lock-render', test_lock_render,
  args: [meson.project_source_root() / 'design/wallpapers/terrace.png'],
)

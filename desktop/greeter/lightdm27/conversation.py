"""UI state for a single LightDM conversation. Only LightDM evaluates credentials."""

SESSION = "ming-session"


class Conversation:
    def __init__(self, greeter, view, secret_type, errors, schedule=None):
        self.schedule = schedule
        self.cancellation = None
        self.greeter = greeter
        self.view = view
        self.secret_type = secret_type
        self.errors = errors
        self.phase = "idle"
        self.user = None
        self.language = None
        self.queued = None
        self.responded = False
        self.notice = ""
        greeter.connect("show-prompt", self._prompt)
        greeter.connect("show-message", self._message)
        greeter.connect("authentication-complete", self._complete)

    def _fail(self, message):
        self.phase = "retry"
        self.view.clear()
        self.view.notify(message, True)
        self.view.retry()

    def select(self, username):
        self.view.clear()
        if not username or self.phase == "starting":
            return
        if self.phase == "prompt" and self.user == username:
            # Choosing the already active account must not cancel its pending
            # challenge. Discard any input and return focus to the cleared field.
            self.view.back()
            return
        self.queued = username
        if self.phase == "cancelling":
            return
        self.notice = ""
        try:
            if self.greeter.get_in_authentication():
                self.phase = "cancelling"
                request = self.cancellation = object()
                self.view.busy("正在切换用户…")
                if not self.greeter.cancel_authentication():
                    self._fail("无法切换用户，请重试。")
                elif self.phase == "cancelling" and self.schedule:
                    self.schedule(1800, self._finish_switch, request)
                return
        except self.errors:
            self._fail("无法取消验证，请重试。")
            return
        self._begin()

    def _finish_switch(self, request):
        # A cancel request need not result in a completion signal. A new
        # LightDM authenticate() starts its own numbered conversation. Never
        # replay an answer or promote the previous user's completion.
        if self.phase == "cancelling" and request is self.cancellation and self.queued:
            self._begin()
        return False

    def _begin(self):
        self.cancellation = None
        self.user, self.queued = self.queued or self.user, None
        self.responded = False
        self.phase = "waiting"
        self.view.select_user(self.user)
        self.view.busy("正在准备登录…")
        try:
            if not self.greeter.authenticate(self.user):
                self._fail("无法开始验证，请重试。")
        except self.errors:
            self._fail("无法连接登录服务，请重试。")

    def _message(self, _greeter, message, _kind):
        if self.phase in ("waiting", "prompt"):
            self.notice = message or ""
            self.view.notify(self.notice, False)

    def _prompt(self, _greeter, prompt, prompt_type):
        if self.phase not in ("waiting", "prompt"):
            return
        self.phase = "prompt"
        self.view.clear()
        self.view.prompt(prompt, prompt_type == self.secret_type)
        if self.notice:
            self.view.notify(self.notice, True)

    def submit(self):
        if self.phase == "retry":
            self.select(self.queued or self.user)
        elif self.phase == "ready":
            self._start()
        elif self.phase == "prompt":
            self.responded = True
            self.phase = "waiting"
            self.notice = ""
            try:
                # take_response clears the widget before calling LightDM.
                # Never cache the answer on this object or replay it on retry.
                self.view.busy("正在验证…")
                if not self.greeter.respond(self.view.take_response()):
                    self._fail("验证请求未送达，请重试。")
            except self.errors:
                self._fail("登录服务没有响应，请重试。")

    def _complete(self, _greeter):
        self.view.clear()
        if self.phase == "cancelling":
            self._begin()
            return
        if self.phase not in ("waiting", "prompt"):
            return
        if not self.greeter.get_is_authenticated():
            if self.responded:
                self.notice = "验证失败，请检查输入后重试。"
                self._begin()
            else:
                self._fail("无法验证此账户，请重试或切换用户。")
            return
        self.phase = "ready"
        if self.responded:
            self._start()
        else:
            # Even with non-interactive PAM, wait for the user's intent.
            self.view.retry()
            self.view.notify("验证已通过，按回车进入桌面。", False)

    def _start(self):
        if self.phase != "ready":
            return
        if (not self.greeter.get_is_authenticated()
                or self.greeter.get_authentication_user() != self.user):
            self._fail("登录用户已变化，请重新验证。")
            return
        self.phase = "starting"
        self.view.busy("正在进入桌面…")
        try:
            if self.language and not self.greeter.set_language(self.language):
                self._fail("无法设置会话语言，请重新选择。")
                return
            if not self.greeter.start_session_sync(SESSION):
                self._fail("无法启动 Ming 桌面，请重新登录。")
        except self.errors:
            self._fail("无法启动 Ming 桌面，请重新登录。")

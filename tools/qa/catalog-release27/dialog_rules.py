"""Pure semantic safety rules for ordinary synthetic setup and quit dialogs."""
import unicodedata

FORBIDDEN = ('license', 'agreement', 'termsandconditions', 'signin', 'login', 'payment', 'purchase',
             '许可', '协议', '登录', '付款', '购买', 'privacy', '隐私')
SETUP_PACKAGES = {'krusader', 'noblenote', 'kphotoalbum', 'minizinc-ide', 'wiredpanda', 'gtkterm'}
YES = {'yes', 'yesy', '是', '是y'}
OK = {'ok', 'oko', '确定', '确定o', '确认', '确认o'}
NO = {'no', 'non', '否', '否n'}
CANCEL = {'cancel', '取消'}


def button_name(value):
    return normalized(value).strip('.')


def normalized(value):
    text = unicodedata.normalize('NFKC', str(value or '')).casefold()
    return ''.join(character for character in text if character.isalnum() or character in '/.')


def decision(package, phase, title, text, buttons):
    """Return a semantic button choice only for a verified, safe local action."""
    title = normalized(title)
    text = normalized(text)
    combined = title + text
    buttons = set(buttons)
    if any(word in combined for word in FORBIDDEN if not (package == 'minizinc-ide' and phase == 'setup' and word in {'privacy', '隐私'})):
        return None
    if phase == 'setup':
        if package == 'krusader' and 'krusader' in title and ('information' in title or '信息' in title):
            if ('konfigurator' in text and 'krusader' in text and ('首次运行' in text or 'firsttime' in text)
                    and ('欢迎' in text or 'welcome' in text) and buttons & OK):
                return 'acknowledge-known-Krusader-local-tool-setup', OK
        elif package == 'noblenote' and 'welcometonoblenote' in title:
            if all(word in text for word in ('welcometonoblenote', 'directory', '/home/catalogfixture/noblenote')) and buttons & OK:
                return 'choose-synthetic-default-nobleNote-directory', OK
        elif package == 'kphotoalbum' and 'kphotoalbum' in title:
            choices = {'createmyowndatabase', '创建我的数据库'}
            if 'welcometokphotoalbum' in text and 'createmyowndatabase' in text and buttons & choices:
                return 'open-local-KPhotoAlbum-database-selection', choices
        elif package == 'wiredpanda' and 'wiredpanda' in title:
            if ('thisversionisnot100compatiblewithpreviousversionsofwiredpanda' in text
                    and 'newprojects' in text and buttons & OK):
                return 'acknowledge-WiRedPanda-local-file-compatibility-notice', OK
        elif package == 'gtkterm':
            if 'cannotopen/dev/ttys0' in text and 'nosuchfileordirectory' in text and buttons & OK:
                return 'acknowledge-unavailable-default-serial-device', OK
            if ('/home/catalogfixture/.config/.gtktermrc' in text and 'default' in text
                    and ('配置文件' in text or 'configurationfile' in text) and buttons & OK):
                return 'acknowledge-synthetic-local-serial-configuration-created', OK
        elif package == 'minizinc-ide' and 'automaticcheckforupdates' in title:
            # This explicit choice declines the documented optional telemetry;
            # it never agrees to collection or an account/license prompt.
            if all(word in text for word in ('minizincide', 'googleanalytics', 'automaticupdatecheck')) and buttons & NO and buttons & YES:
                return 'decline-MiniZinc-optional-update-telemetry', NO
        return None
    if phase != 'quit':
        return None
    if package == 'gworldclock' and 'saveyourmodifiedzonelist' in text and buttons & YES and buttons & (NO | CANCEL):
        return 'save-synthetic-local-timezone-list-and-quit', YES
    # Standard, visibly explicit exit confirmations need no per-app coordinates.
    # A generic question is accepted only with an unambiguous exit/quit title.
    explicit = any(word in text for word in ('areyousureyouwanttoquit',
                                            'areyousureyouwanttoexit', 'doyouwanttoquit',
                                            '确定要退出', '确认退出'))
    titled = any(word in title for word in ('exit', 'quit', '退出')) and ('areyousure' in text or '你确定' in text)
    if (explicit or titled) and buttons & YES and buttons & (CANCEL | NO):
        return 'confirm-normal-application-exit', YES
    return None



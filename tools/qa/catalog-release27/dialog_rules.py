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




# Reviewed, repeatable 100%-scale synthetic fixture crops from actual CI:
# 52522153249/catalog-release27-66-2g, initial-1-{setup,quit}-2.png; the
# missing ttyS0 alert is from 52517667901 and the quit confirmation from
# 52512973372. These exact RGB crop digests contain only known local setup or
# exit actions. They are deliberately not generalized to other screenshots.
REVIEWED_LOCAL_DIALOGS = {
    ('gtkterm', 'setup', (399, 124), '1ad218e5afdddb86e78469a6b993745c0cd7ed234497dc3090af5a57456ce4b7'):
        ('acknowledge-synthetic-local-serial-configuration-created', (199, 107), ()),
    ('gtkterm', 'setup', (372, 104), '96bb0329862b42cb93840a313a6fd6fecd294150cb0b2dcc831f7a52465a6701'):
        ('acknowledge-unavailable-default-serial-device', (186, 87), ()),
    ('gtkterm', 'quit', (372, 104), '96bb0329862b42cb93840a313a6fd6fecd294150cb0b2dcc831f7a52465a6701'):
        ('acknowledge-unavailable-default-serial-device', (186, 87), ()),
    ('gworldclock', 'quit', (373, 130), '09bf65f8e16a4d56fdcddd6b38fa3051773d1e4f80be310b210a3e5bc135641e'):
        ('save-synthetic-local-timezone-list-and-quit', (228, 101), ()),
    ('krusader', 'setup', (316, 138), 'a2d74ff84644012e952a5c91a27159ff149e5035de11398612f361cf11169357'):
        ('acknowledge-known-Krusader-local-tool-setup', (265, 114), ('krusader',)),
    ('noblenote', 'setup', (421, 220), 'ebdf235622ec677f08b2e6aac8111a4c31212e95d9889e5cac03c3e91faa85b6'):
        ('choose-synthetic-default-nobleNote-directory', (284, 196), ('welcometonoblenote',)),
    ('wiredpanda', 'setup', (500, 231), 'f55be6298dc1940065ac6db4cb312cee3d88ec582c3c951f2e31a4d50e5d769f'):
        ('acknowledge-WiRedPanda-local-file-compatibility-notice', (449, 207), ('wiredpanda',)),
    ('wiredpanda', 'quit', (188, 86), '9a32825dc55579a165e4011395407725cda2b8af8041ea62492b94101e267cff'):
        ('confirm-normal-application-exit', (50, 63), ('exit', 'wiredpanda')),
}


def reviewed_local_dialog(package, phase, title, size, pixel_digest):
    result = REVIEWED_LOCAL_DIALOGS.get((package, phase, size, pixel_digest))
    if result is None:
        return None
    action, point, title_tokens = result
    name = normalized(title)
    if any(word in name for word in FORBIDDEN) or not all(token in name for token in title_tokens):
        return None
    return action, point

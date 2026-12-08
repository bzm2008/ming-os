"""Strict, side-effect-free screen gates for the disposable Ming OS install harness."""
from collections import defaultdict
import csv
from dataclasses import dataclass
import io
import re


def norm(text):
    # Chinese OCR often inserts spaces inside labels.
    return re.sub(r'\s+', '', text).casefold()


@dataclass(frozen=True)
class TextLine:
    text: str
    bounds: tuple[int, int, int, int]  # left, top, right, bottom
    minimum_confidence: float


def tsv_lines(tsv, words=False):
    groups = defaultdict(list)
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t'):
        if row.get('level') != '5' or not row.get('text', '').strip():
            continue
        try:
            x, y, w, h = (int(row[key]) for key in ('left','top','width','height'))
            conf = float(row['conf'])
        except (ValueError, KeyError, TypeError):
            continue
        if w <= 0 or h <= 0 or conf < 0:
            continue
        key = tuple(row[key] for key in ('page_num', 'block_num','par_num','line_num'))
        groups[key].append((x, y, x+w, y+h, conf, row['text']))
    if words:
        return [TextLine(word, (x1,y1,x2,y2),conf)
                for group in groups.values() for x1,y1,x2,y2,conf,word in group]
    return [
        TextLine(' '.join(p[5] for p in group),
                 (min(p[0] for p in group), min(p[1] for p in group),
                  max(p[2] for p in group), max(p[3] for p in group)),
                 min(p[4] for p in group))
        for group in groups.values()
    ]


class AmbiguousControl(ValueError):
    pass


def button_label(text):
    return re.sub(r'[(（][a-z][)）]$', '', norm(text))


def unique_control(lines, labels, width, height, anchor_y=0, transform=None):
    canonical = set(map(button_label, labels))
    matches = []
    for line in lines:
        x1,y1,x2,y2 = transform(line.bounds) if transform else line.bounds
        if (button_label(line.text) in canonical and line.minimum_confidence >= 45
                and 0 <= x1 < x2 <= width and anchor_y <= y1 < y2 <= height):
            matches.append(((x1+x2)/2, (y1+y2)/2))
    if len(matches) > 1:
        raise AmbiguousControl(f'expected one on-screen control, found {len(matches)}')
    if not matches:
        raise ValueError('no matching on-screen control')
    x,y = matches[0]
    return round(x*32767/(width-1)), round(y*32767/(height-1))


def summary_button_tokens(lines, words):
    # If the borders/mnemonic confused the OCR segmenter, require the
    # exact action word in the actual button row, between Back and Cancel.
    back=[line for line in lines if button_label(line.text) in {'后退','返回','back'}
          and line.minimum_confidence>=45]
    cancel=[line for line in lines if button_label(line.text) in {'取消','cancel'}
            and line.minimum_confidence>=45]
    if len(back)!=1 or len(cancel)!=1:
        return []
    b,c=back[0].bounds,cancel[0].bounds
    mid=lambda bounds:(bounds[1]+bounds[3])/2
    slack=max(b[3]-b[1],c[3]-c[1])
    if abs(mid(b)-mid(c))>slack/2:
        return []
    return [word for word in words if b[2]<word.bounds[0]<word.bounds[2]<c[0]
            and abs(mid(word.bounds)-mid(b))<=slack/2 and abs(mid(word.bounds)-mid(c))<=slack/2]


def summary_mnemonic_row(lines, lines_width, height, transform=None, words=()):
    # Calamares 3.3.14 supplies Alt+I for Install. Require the observed
    # ordered footer (including its exact action word) and one common-row
    # box, rather than inferring the button from a neighboring Cancel.
    yes=r'(?:后退|返回|back)[(（]b[)）](?:安装|install)[a-z0-9()（）由]{0,4}(?:取消|cancel)[(（]c[)）][_—.]*'
    found=[]
    for line in lines:
        x1,y1,x2,y2 = transform(line.bounds) if transform else line.bounds
        lx,ly,rx,ry=line.bounds
        usable=any(word.minimum_confidence>=35 and button_label(word.text) in {'安装','install'}
                   and lx<=word.bounds[0]<word.bounds[2]<=rx and ly<=word.bounds[1]<word.bounds[3]<=ry
                   for word in words)
        if (re.fullmatch(yes,norm(line.text)) and (line.minimum_confidence>=30 or usable)
                and 0<=x1<x2<=lines_width and height*.45<=y1<y2<=height
                and y2-y1<=height*.09):
            found.append(line)
    return len(found)==1


CONFIRM_LABELS=('现在开始安装','现在安装','立即安装','Install now')


def confirmation_page(raw):
    t=norm(raw)
    if reject_during_error(raw):
        return False
    action=any(norm(label) in t for label in CONFIRM_LABELS)
    warning=any(msg in t for msg in ('无法还原这些更改','这些更改无法撤销',
                                   'youwillnotbeabletoundothesechanges'))
    back=any(msg in t for msg in ('返回', '取消', 'goback', 'cancel'))
    return action and warning and back and 'mingos' in t


def reject_during_error(text):
    return any(marker in norm(text) for marker in (
        '安装失败','无法安装','错误详情','installationfailed','gnugrub','uefiinteractiveshell'
    ))


def mode_chooser(text):
    t=norm(text)
    return (not reject_during_error(text) and '选择安装模式' in t and '使用整块磁盘' in t
            and '继续安装' in t)


def foreign_disk(text):
    # The localized summary mixed /dev/vda with OCR's /devjvda for the same
    # control. Treat either spelling as a disk reference when rejecting other
    # targets; never allow the noisy spelling to prove the selected disk.
    return re.search(r'/dev[/j](?:vd[b-z]|sd[a-z]|nvme[0-9]|mmcblk[0-9])', text) is not None


def target_partition_page(text):
    t=norm(text)
    return (not reject_during_error(text) and '/dev/vda' in t
            and re.search(r'36(?:[.,]0{1,2})?(?:gib|gb)',t) is not None
            and not foreign_disk(t)
            and ('分区' in t or 'partition' in t)
            and ('下一步' in t or 'next' in t))


def target_summary(text):
    t = norm(text).translate(str.maketrans({'—': '-', '–': '-', '−': '-'}))
    # The GTK plan wraps/kerning can swallow the separator before the slot.
    # Accept only the two known renderings; both slots must still be proved.
    slots = all(re.search(r'ming-root-?' + slot + r'(?=ming-|[^a-z]|$)', t) for slot in 'ab')
    return (not reject_during_error(text) and '/dev/vda' in t
            and not foreign_disk(t)
            and all(label in t for label in ('ming-esp', 'ming-boot', 'ming-home'))
            and slots
            and ('总览' in t or '概览' in t or '概要' in t or '摘要' in t or 'summary' in t))

def stock_erase_summary(raw):
    # The full-disk summary may OCR "Erase /dev/vda (vda)" as
    # "Erase [dev|vda (vda)". Only allow that specific glyph pair with
    # the repeated exact device. target_summary separately requires a
    # clean /dev/vda, the ESP, boot, both root slots and home.
    if not target_summary(raw) or confirmation_page(raw):
        return False
    text = raw.casefold()
    if re.search(r'(?:/dev/|\[dev\|)\s*(?:vd(?!a\b)[a-z][a-z]*|sd[a-z]|nvme\d|mmcblk\d)', text):
        return False
    return re.search(
        r'\berase\s+(?:disk\s*)?(?:/dev/vda(?:\s*\(vda\))?|\[dev\|vda\s*\(vda\))'
        r'\s+and\s+install\s+ming\s*os\s+\d+(?:\.\d+){1,3}\b',
        text,
    ) is not None


def installation_in_progress(raw):
    t=norm(raw)
    # Require actual executor UI plus a live disk/job verb, not preview.
    if reject_during_error(raw) or target_summary(raw) or confirmation_page(raw):
        return False
    indicator=any(x in t for x in ('togglelog','切换日志','显示日志','安装日志'))
    job=any(x in t for x in ('正在/devvda','正在/dev/vda','正在/devjvda',
                             '正在解包','正在解压','unpackfilesystem','unpackingtheimage',
                             'creatinganewpartitionon/dev/vda'))
    # Stock Calamares can hide its log toggle while showing this job.
    filling='fillingupfiles' in t and '安装' in t and ('取消' in t or 'cancel' in t)
    return (indicator and job) or filling


def install_phase_after_action(raw):
    if installation_finished(raw):
        return 'complete'
    if confirmation_page(raw):
        return 'confirm'
    if installation_in_progress(raw):
        return 'writing'
    return None


def installation_finished(text):
    t=norm(text)
    if reject_during_error(text):
        return False
    # Actual Calamares stock zh_CN finish page; require all three parts so
    # an installer slide or a successful sub-job cannot count.
    stock=('安装成功' in t and 'mingos' in t and
           '已安装在您的电脑上' in t and '重新启动到新系统' in t)
    other=(any(x in t for x in ('安装完成','安装已完成','安装完毕','installationhasfinished'))
           and any(x in t for x in ('重新启动','现在重启','restartnow','reboot','done')))
    return stock or other


def installed_account_intro(raw):
    t = norm(raw)
    return (all(marker in t for marker in (
        '系统安全窗口创建本机管理员密码', '显示名称', '开机仍会自动进入',
    )) and any(marker in t for marker in ('ming设置', 'ming文件', 'cancelok', '取消确定')))


def installed_terminal_identity(raw):
    t = norm(raw)
    if reject_during_error(raw) or any(marker in t for marker in (
        '当前为live模式', '系统安全窗口创建本机管理员密码', 'gnugrub',
        'uefiinteractiveshell', 'kernelpanic', 'rebootandselectproperbootdevice',
    )):
        return None
    # Keep the leading token boundary. "otheruser" or a foreign root/user
    # prompt beside a stock one must not authorize typing.
    prompts = re.findall(r'(?<![\w.@/-])([\w.-]+)\s*@\s*([\w.-]+)\s*:\s*(\S*?)\s*([$#])',
                         raw.casefold())
    if not prompts or len(set(prompts)) != 1:
        return None
    user, host, cwd, sigil = prompts[0]
    if user in ('user', 'ming') and (host, cwd, sigil) == ('ming-os', '~', '$'):
        return f'{user}@{host}:~$'
    return None


def idle_prompt_rows(lines, labels):
    allowed={norm(label) for label in labels if label in ('user@ming-os:~$','ming@ming-os:~$')}
    clean=[]
    for line in lines:
        label=norm(line.text).strip('|│┃')
        if label in allowed and line.minimum_confidence>=45:
            clean.append(TextLine(label,line.bounds,line.minimum_confidence))
    return clean


def installed_terminal_prompt(raw):
    return installed_terminal_identity(raw) is not None and 'mingterminal' in norm(raw)


class WorkloadEntryGate:
    """Called once for each separate framebuffer capture, never per OCR pass."""

    def __init__(self):
        self.previous = None
        self.state = None

    def __call__(self, raw):
        self.state = None
        if installed_account_intro(raw):
            self.previous = None
            self.state = 'account'
            return True
        identity = installed_terminal_identity(raw)
        if identity and (installed_terminal_prompt(raw) or identity == self.previous):
            self.state = 'terminal'
        self.previous = identity
        return self.state is not None


def installed_desktop_ready(raw):
    t = norm(raw)
    if reject_during_error(raw) or any(marker in t for marker in (
        '当前为live模式', '请先选择安装方式', 'gnugrub', 'uefiinteractiveshell',
        'kernelpanic', 'rebootandselectproperbootdevice',
    )):
        return False
    return installed_account_intro(raw) or (
        ('登录密码' in t and ('设置' in t or '首次' in t))
        or all(marker in t for marker in ('设置账户', '显示名称', '本机管理员密码'))
        or ('欢迎使用mingos' in t and '开始设置' in t)
        or (('文件管理器' in t or 'filemanager' in t)
            and any(marker in t for marker in ('回收站', 'trash', '用户主目录')))
    )


def native_disk_boot(serial):
    # A positive firmware 'starting' message is required. Merely finding an
    # entry in NVRAM or reaching an ISO boot menu is not native disk proof.
    return re.search(r'(?im)BdsDxe:\s+starting\s+Boot[0-9A-F]{4}\s+"Ming OS[^"]*"',serial) is not None


if __name__ == '__main__':
    assert mode_chooser('选择安装模式\n使用整块磁盘\n继续安装')
    assert not mode_chooser('选择安装模式\n安装失败\n使用整块磁盘\n继续安装')
    assert target_partition_page('分区\n QEMU HARDDISK /dev/vda 36.00 GiB\n下一步')
    assert not target_partition_page('分区\n /dev/vda 36.00 GiB\n/dev/vdb\n下一步')
    assert target_summary('概览 /dev/vda MING-ESP MING-BOOT MING-ROOT-A MING-ROOT-B MING-HOME')
    assert not target_summary('概览 /dev/vda MING-ESP MING-BOOT MING-ROOT-A MING-HOME')
    assert not target_summary('概览 /dev/vda MING-ESP MING-BOOT MING-ROOT-A MING-ROOT-B MING-HOME /dev/sda')
    assert installation_finished('安装完成\n现在重启')
    assert not installation_finished('安装完成\n错误详情')
    assert native_disk_boot('BdsDxe: starting Boot0004 "Ming OS" from PciRoot(0)')
    assert not native_disk_boot('BdsDxe: loading Boot0004 "Ming OS" from PciRoot(0)')
    assert not native_disk_boot('BdsDxe: starting Boot0001 "UEFI QEMU DVD-ROM"')
    button=TextLine('继 续 安 装',(746,670,830,700),95)
    assert unique_control([button],['继续安装'],1024,768,530)==(25240,29264)
    for controls in ([button,button],[TextLine('继续安装',(10,10,25,25),99)]):
        try:
            unique_control(controls,['继续安装'],1024,768,530)
        except ValueError:
            pass
        else:
            raise AssertionError('ambiguous or misplaced control was accepted')
    actual = '概览 Erase disk /dev/vda MING-ESP MING-BooT MING-ROOTA MING-ROOTB MING-HOME'
    assert target_summary(actual)
    assert not target_summary(actual.replace('MING-ROOTB', 'MING-ROOTBR'))
    assert not target_summary(actual.replace('MING-ESP', ''))
    assert not target_summary(actual + ' /devjvdb')
    assert not target_summary(actual.replace('/dev/vda', '/devjvda'))
    assert button_label('安 装（I）') == '安装'
    assert button_label('Install(I)') == 'install'
    assert button_label('安装 (12)') != '安装'
    button_scaled=TextLine('安 装 (I)', (120,100,180,140),94)
    assert unique_control([button_scaled], ['安装'], 1024,768,400,
                          lambda b: (b[0]//2,b[1]//2+500,b[2]//2,b[3]//2+500)) == (2402,23924)
    back = TextLine('后退(B)', (100,100,140,130),95)
    cancel = TextLine('取消(C)', (220,100,260,130),95)
    same_row = TextLine('安装', (160,100,200,130),95)
    unrelated = TextLine('安装', (160,70,195,99),95)
    assert summary_button_tokens([back,cancel],[same_row,unrelated]) == [same_row]
    assert summary_button_tokens([cancel],[same_row]) == []
    assert summary_button_tokens([back,cancel,cancel],[same_row]) == []
    row=TextLine('后 退 (B) 安装 由 取消 (C) _—',(580,590,920,623),60)
    assert summary_mnemonic_row([row],1024,768)
    assert not summary_mnemonic_row([row,row],1024,768)
    assert not summary_mnemonic_row([TextLine('后退(B) 取消(C)',row.bounds,94)],1024,768)
    msg='继续安装？ Ming OS 安装程序将在您的磁盘上做出更改。您将无法还原这些更改。 返回(B) 现在开始安装(I)'
    assert confirmation_page(msg)
    assert not confirmation_page(msg.replace('无法还原这些更改','还原这些更改'))
    assert not confirmation_page(msg.replace('现在开始安装','退出'))
    assert installation_finished('安装完成。请拔出 U 盘或安装介质，然后重新启动。')
    assert not installation_finished('在安装完成后，您可以在设置中修改此选项。')
    faded=TextLine(row.text,row.bounds,4)
    action_word=TextLine('安装',(700,594,730,620),70)
    assert summary_mnemonic_row([faded],1024,768,words=[action_word])
    assert not summary_mnemonic_row([faded],1024,768)
    real='至 @ 安装 [E 9? Toggle log. 正在/devvda 上创建新的 MING-ROOT-A 3K 取消(c)'
    assert install_phase_after_action(real) == 'writing'
    assert install_phase_after_action(msg) == 'confirm'
    assert install_phase_after_action('安装完成。请拔出 U 盘或安装介质，然后重新启动。') == 'complete'
    assert install_phase_after_action('正在/devvda 上创建新的 MING-ROOT-A') is None
    assert install_phase_after_action(real+' 安装失败') is None
    assert install_phase_after_action(actual) is None
    assert install_phase_after_action('安装   Filling up files 取消(C)') == 'writing'
    assert install_phase_after_action('Filling up files') is None
    assert install_phase_after_action('安装完成') is None
    stock_final='结束 安装成功! Ming OS 26.4.2 已安装在您的电脑上了。 您现在可以重新启动到新系统，或是继续使用 Ming OS Live 环境。'
    assert installation_finished(stock_final)
    assert not installation_finished(stock_final.replace('已安装在您的电脑上',''))
    assert not installation_finished(stock_final.replace('重新启动到新系统',''))
    assert not installation_finished(stock_final+' 安装失败')
    print('50 stock installer proof-gate fixtures passed')

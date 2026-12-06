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

def installation_finished(text):
    t=norm(text)
    return (not reject_during_error(text)
            and any(marker in t for marker in ('安装完成','安装完毕','installationhasfinished'))
            and any(marker in t for marker in ('完成','现在重启','reboot','done')))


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
    print('27 stock installer proof-gate fixtures passed')

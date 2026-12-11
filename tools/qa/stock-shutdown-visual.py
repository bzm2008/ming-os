#!/usr/bin/env python3
"""Normal desktop shutdown proof for the disposable 1280x800 offline 4 GiB guest."""
import subprocess
import time


def menu_tip(norm, raw):
    return 'ming菜单' in norm(raw) or 'mingmenu' in norm(raw)


def action_menu(norm, raw):
    text = norm(raw)
    return all(s in text for s in ('应用库', '文件', '更新', '电源', '用键盘操作任务栏'))


def logout_dialog(norm, raw):
    text = norm(raw)
    if any(x in text for x in ('更新并关机', 'updateandshutdown', '急救', '认证失败', '拒绝')):
        return False
    return (all(x in text for x in ('注销', '关机', '取消'))
            and any(x in text for x in ('重启','重新启动'))) or all(
                x in text for x in ('logout', 'restart', 'shutdown', 'cancel'))


def dock_candidates(width, height):
    # Shipped QA stock taskbar geometry; hover is non-destructive. This
    # geometry can suggest a candidate but never authorize a click.
    if (width, height) != (1280, 800):
        raise ValueError('Uncalibrated desktop resolution')
    taskbar = min(width-16, 820, max(620, int(width*.78)))
    left = (width-taskbar)//2
    y = height-56-10+28
    return [(left+offset, y) for offset in (36, 28, 44)]


def planned_click(watch, hover, click, key_menu, dimensions, desktop, reject, norm, timeout_error):
    """Callback interface separates exact UI gating from the transport."""
    if not desktop(watch('stock-shutdown-desktop', desktop, 20)):
        raise RuntimeError('Unknown desktop surface')
    width,height = dimensions()
    for x,y in dock_candidates(width,height):
        if dimensions() != (width,height):
            raise RuntimeError('Screen resized before hover')
        hover(x,y)
        eligible = lambda raw: desktop(raw) and not reject(raw) and menu_tip(norm,raw)
        try:
            if not eligible(watch('stock-shutdown-tip',eligible,8)):
                continue
        except timeout_error:
            continue
        # Re-observe the same held pointer on the known fresh desktop.
        if not eligible(watch('stock-shutdown-tip-fresh',eligible,7)) or dimensions() != (width,height):
            raise RuntimeError('Taskbar tooltip changed before planned action')
        key_menu(x,y)
        break
    else:
        raise RuntimeError('No unique Ming menu tooltip at the documented taskbar position')
    surface = lambda raw: not reject(raw) and action_menu(norm,raw)
    if not surface(watch('stock-shutdown-menu',surface,15)):
        raise RuntimeError('Unknown menu; no shutdown action sent')
    click('stock-shutdown-menu', ('电源',))
    dialog = lambda raw: not reject(raw) and logout_dialog(norm,raw)
    if not dialog(watch('stock-shutdown-dialog',dialog,30)):
        raise RuntimeError('Unknown shutdown prompt; no selection sent')
    click('stock-shutdown-dialog',('关机','关机(_D)','Shut Down'))


class Events:
    """Remember only QMP shutdown metadata, even if a query consumes the event."""
    def __init__(self):
        self.guest_shutdown = False
        self.other_shutdown = False

    def observe(self, packet):
        if packet.get('event') != 'SHUTDOWN':
            return
        data = packet.get('data',{})
        if data.get('guest') is True and data.get('reason') == 'guest-shutdown':
            self.guest_shutdown = True
        else:
            self.other_shutdown = True

    def verified(self, exit_code):
        return exit_code == 0 and self.guest_shutdown and not self.other_shutdown


def consume_orderly_exit(qmp, proc, event_tracker, seconds=100):
    deadline = time.monotonic()+seconds
    while not event_tracker.guest_shutdown and not event_tracker.other_shutdown:
        try:
            event_tracker.observe(qmp.read(deadline))
        except (TimeoutError,RuntimeError):
            break
    try:
        rc = proc.wait(timeout=max(0,deadline-time.monotonic()))
    except subprocess.TimeoutExpired:
        return False
    return event_tracker.verified(rc)

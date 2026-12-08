#!/usr/bin/env python3
"""Read real browser AT-SPI focus for local component QA; not a stock VM."""
from collections import deque
import ctypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

ROOT='/org/a11y/atspi/accessible/root'
REGISTRY=('org.a11y.atspi.Registry',ROOT)
ACCESSIBLE='org.a11y.atspi.Accessible'
BUS=('org.freedesktop.DBus','/org/freedesktop/DBus')
TITLE='铭系统无障碍验收样页'
SKIP='跳到验收内容'
MAIN='验收主内容'
NOTE='本地验收备注'
DISCLOSURE='显示测试说明'
HERE=Path(__file__).resolve().parent


def walk(children, root, limit=900):
    seen=set()
    queue=deque([root])
    while queue:
        node=queue.popleft()
        if node in seen or not node[0] or node[1]=='/org/a11y/atspi/null':
            continue
        if len(seen)>=limit:
            raise RuntimeError('Accessible traversal limit')
        seen.add(node)
        yield node
        queue.extend(children(node))


def focused(state_words):
    # GetState returns a bitmap split into two unsigned words, not a list of
    # the enum values. ATSPI_STATE_FOCUSED has bit index 12.
    return bool(state_words and state_words[0] & (1 << 12))


def poll(read, timeout, message):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        result=read()
        if result is not None and result is not False:
            return result
        time.sleep(.25)
    raise RuntimeError(message)


class Tree:
    def __init__(self):
        from gi.repository import Gio, GLib
        self.Gio,self.GLib=Gio,GLib
        session=Gio.bus_get_sync(Gio.BusType.SESSION)
        address=self._call(session,('org.a11y.Bus','/org/a11y/bus'),'org.a11y.Bus',
                           'GetAddress',None,'(s)')[0]
        if not re.fullmatch(r'unix:[^;]+',address):
            raise RuntimeError('Only the guest local accessibility bus is allowed')
        flags=Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT|Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        self.conn=Gio.DBusConnection.new_for_address_sync(address,flags,None,None)

    def _call(self, conn, node, interface, method, params, result):
        return conn.call_sync(*node,interface,method,params,self.GLib.VariantType.new(result),
                              self.Gio.DBusCallFlags.NONE,5500,None).unpack()

    def call(self,*args):
        return self._call(self.conn,*args)

    def children(self,node):
        return self.call(node,ACCESSIBLE,'GetChildren',None,'(a(so))')[0]

    def app_pid(self,app):
        params=self.GLib.Variant('(s)',(app[0],))
        return self.call(BUS,BUS[0],'GetConnectionUnixProcessID',params,'(u)')[0]

    def name(self,node):
        params=self.GLib.Variant('(ss)',(ACCESSIBLE,'Name'))
        return self.call(node,'org.freedesktop.DBus.Properties','Get',params,'(v)')[0]

    def role(self,node):
        return self.call(node,ACCESSIBLE,'GetRoleName',None,'(s)')[0]

    def focused(self,node):
        return focused(self.call(node,ACCESSIBLE,'GetState',None,'(au)')[0])

    def attributes(self,node):
        return self.call(node,ACCESSIBLE,'GetAttributes',None,'(a{ss})')[0]

    def action_names(self,node):
        actions=self.call(node,'org.a11y.atspi.Action','GetActions',None,'(a(sss))')[0]
        return {name.strip().lower() for name, _, _ in actions}



def base_probe():
    spec=importlib.util.spec_from_file_location('installed_workload',HERE/'run-installed-workload.py')
    base=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=base
    spec.loader.exec_module(base)
    return base


def run(out):
    base=base_probe()
    if (os.getuid()!=65534 or Path('/sys/fs/cgroup/memory.max').read_text().strip()!='4294967296'
            or sorted(p.name for p in Path('/sys/class/net').iterdir())!=['lo']):
        raise RuntimeError('expected isolated 4 GiB browser container')
    build=base.PRODUCT
    if os.environ.get('XDG_SESSION_TYPE')!='x11' or os.environ.get('WAYLAND_DISPLAY'):
        raise RuntimeError('Need the isolated X11 component session')
    out.mkdir(mode=0o700)
    profile=out/'profile'
    profile.mkdir(mode=0o700)
    (profile/'user.js').write_text('user_pref("browser.aboutwelcome.enabled", false);\n'
        'user_pref("browser.startup.homepage_override.mstone", "ignore");\n'
        'user_pref("browser.shell.checkDefaultBrowser", false);\n')
    page=out/'qa-accessibility.html'
    shutil.copyfile(HERE/'a11y-page.html',page)
    # Linux Gecko enables AT-SPI when assistive technology is requested.
    # This switches it on only for the isolated browser process, not the desktop.
    browser_env={**os.environ,'GNOME_ACCESSIBILITY':'1'}
    ctypes.CDLL('libatk-bridge-2.0.so.0')
    tree=Tree()
    browser=None
    try:
        with (out/'browser.log').open('w') as log:
            browser=subprocess.Popen([base.BROWSER,'--no-remote','--profile',str(profile),
                                       '--new-window',page.as_uri()],stdout=log,stderr=log,env=browser_env)
        def window():
            for line in base.cmd('wmctrl','-lp').splitlines():
                p=line.split(None,4)
                if (len(p)==5 and re.fullmatch(r'0x[0-9a-f]+',p[0],re.I) and p[2].isdigit()
                        and TITLE in p[4] and base.process_ancestry(int(p[2]),browser.pid)):
                    return p[0]
        target=poll(window,100,'Synthetic browser test window absent')
        base.cmd('wmctrl','-i','-a',target)
        expected_id=int(target,16)
        def active():
            value=re.search(r'0x[0-9a-f]+',base.cmd('xprop','-root','_NET_ACTIVE_WINDOW'),re.I)
            return value is not None and int(value.group(0),16)==expected_id
        poll(active,10,'Synthetic browser did not become active')
        # Managed first-start can open the branded tab after the synthetic
        # test window title was seen. Do not suppress it in browser policy.
        # Wait briefly, then explicitly navigate the same owned, foreground
        # window to the same fabricated URL before measuring focus.
        time.sleep(4)
        if not active():
            raise RuntimeError('First-launch browser window lost foreground')
        if window()!=target:
            base.cmd('xdotool','key','--clearmodifiers','ctrl+l')
            if not active():
                raise RuntimeError('Browser no longer foreground before local URL entry')
            base.cmd('xdotool','type','--clearmodifiers','--',page.as_uri())
            if not active():
                raise RuntimeError('Browser no longer foreground before local navigation')
            base.cmd('xdotool','key','--clearmodifiers','Return')
        poll(lambda: window()==target,15,'Could not return to the synthetic tab')

        def browse_app():
            for node in tree.children(REGISTRY):
                try:
                    if base.process_ancestry(tree.app_pid(node),browser.pid):
                        return node
                except tree.GLib.Error:
                    continue
        app=poll(browse_app,65,'No AT-SPI application from the synthetic browser process')
        print('MING QA ACCESS BRIDGE OK',flush=True)
        # Browser chrome may contain remote subtrees. One stalled object must
        # not hide a responsive document in a different tab or chrome branch.
        # After we find the exact synthetic document, every required control
        # is still evaluated strictly; failures there cannot count as a pass.
        search_errors={}
        search_deadline=time.monotonic()+84
        def note_error(method, exc):
            code=(method,exc.code)
            search_errors[code]=search_errors.get(code,0)+1
        def children_for_discovery(node):
            if time.monotonic()>=search_deadline:
                return []
            try:
                return tree.children(node)
            except tree.GLib.Error as exc:
                note_error('children',exc)
                return []
        def find_doc():
            for node in walk(children_for_discovery,app,620):
                if time.monotonic()>=search_deadline:
                    break
                try:
                    role=tree.role(node)
                    if role in {'document web','document frame'} and tree.name(node)==TITLE:
                        return node
                except tree.GLib.Error as exc:
                    note_error('role-or-name',exc)
            return None
        doc=None
        while time.monotonic()<search_deadline and doc is None:
            doc=find_doc()
            if doc is None:
                time.sleep(.35)
        if doc is None:
            errors=' '.join(f'{method}:{code}x{count}' for (method,code),count in sorted(search_errors.items()))
            raise RuntimeError('Synthetic AT-SPI document unavailable; discovery '+(errors or 'no transport errors'))
        print('MING QA ACCESS DOC OK',flush=True)
        matches={}
        # Gecko ESR maps native HTML summary to ATK_ROLE_PUSH_BUTTON.
        # Keep the exact name, role and expand/collapse action as independent
        # assertions; a matching generic text or ID cannot count as a pass.
        expected={SKIP:{'link'},MAIN:{'landmark','section','panel'},NOTE:{'entry','text'},
                  DISCLOSURE:{'button','push button'}}
        disclosure_diagnostics=[]
        for node in walk(tree.children,doc,120):
            try:
                name=tree.name(node)
                disclosure_id=(name not in expected and tree.attributes(node).get('id')=='qa-disclosure')
                role=tree.role(node) if name in expected or disclosure_id else None
            except tree.GLib.Error as exc:
                raise RuntimeError(f'Synthetic AT-SPI document control read failed ({exc.code})') from exc
            if name==DISCLOSURE or disclosure_id:
                # Print no arbitrary accessibility content, even though
                # this walk is limited to the synthesized document.
                safe_role=role if role in {'button','push button','toggle button','summary','label','text','section','unknown'} else 'other'
                disclosure_diagnostics.append(f'{safe_role}:name-{int(name==DISCLOSURE)}')
            if name in expected and role in expected[name]:
                if name in matches:
                    raise RuntimeError('Duplicate accessible control in synthetic document')
                matches[name]=node
        if not {SKIP,MAIN,NOTE}<=matches.keys():
            raise RuntimeError('Core semantics absent: '+','.join(name for name in (SKIP,MAIN,NOTE) if name not in matches))
        print('MING QA ACCESS CORE TREE OK',flush=True)
        def press(key):
            if not active() or window()!=target:
                raise RuntimeError('Synthetic document lost foreground; refused keyboard input')
            base.cmd('xdotool','key','--clearmodifiers',key)
        # If a browser chrome control initially holds focus, F6 is the
        # regular keyboard method to cycle panes before trying Tab again.
        # Never focus the expected control by an accessibility API.
        reached = False
        for retry in range(3):
            if retry:
                press('F6')
                time.sleep(.25)
            for _ in range(30):
                if tree.focused(matches[SKIP]):
                    reached = True
                    break
                press('Tab')
                time.sleep(.18)
            if reached:
                break
        if not reached:
            raise RuntimeError('Tab did not reach the local skip link after browser pane cycling')
        states=[SKIP]
        def focus_to(destination):
            def focus_check():
                try:
                    return tree.focused(matches[destination])
                except tree.GLib.Error as exc:
                    raise RuntimeError(f'Synthetic AT-SPI focus-state read failed ({exc.code})') from exc
            poll(focus_check,7,'Focus did not reach '+destination)
            states.append(destination)
        for key,destination in [('Return',MAIN),('Tab',NOTE)]:
            press(key)
            focus_to(destination)
        print('MING QA ACCESS CORE FOCUS OK',flush=True)
        if DISCLOSURE not in matches:
            detail=' '.join(disclosure_diagnostics[:5]) or 'not exposed'
            raise RuntimeError('Disclosure semantics unavailable: '+detail)
        print('MING QA ACCESS TREE OK',flush=True)
        press('Tab')
        focus_to(DISCLOSURE)
        def actions():
            try:
                return tree.action_names(matches[DISCLOSURE])
            except tree.GLib.Error:
                return set()
        # The UI is tested with real keyboard, not the programmatic Action
        # call; verify actual expansion and collapse rather than an action name.
        initial_actions = actions()
        print('MING QA ACCESS DISCLOSURE ACTIONS '+json.dumps(sorted(initial_actions),ensure_ascii=False),flush=True)
        def text_visible():
            for child in walk(tree.children,doc,150):
                if '此页面不发送内容' in tree.name(child):
                    return True
                if tree.role(child) not in {'text','paragraph','static'}:
                    continue
                try:
                    coords=tree.GLib.Variant('(ii)',(0,-1))
                    raw=tree.call(child,'org.a11y.atspi.Text','GetText',coords,'(s)')[0]
                except tree.GLib.Error:
                    continue
                if '此页面不发送内容' in raw:
                    return True
            return False
        def expanded():
            words=tree.call(matches[DISCLOSURE],ACCESSIBLE,'GetState',None,'(au)')[0]
            return bool(words and words[0] & (1 << 10))
        if expanded() or text_visible():
            raise RuntimeError('Expected a closed disclosure at first focus')
        press('Return')
        poll(lambda: expanded() or text_visible() or 'collapse' in actions(),8,'Keyboard did not expand the disclosure')
        press('Return')
        poll(lambda: not expanded() and not text_visible() and 'collapse' not in actions(),8,'Keyboard did not collapse the disclosure')
        print('MING QA ACCESS DISCLOSURE OK',flush=True)
        press('Shift+Tab')
        focus_to(NOTE)
        (out/'receipt.json').write_text(json.dumps({
            'source_commit':build,'source_sha256':hashlib.sha256(page.read_bytes()).hexdigest(),
            'scope':'Debian 13 component, not installed VM; local document AT-SPI roles and X11 keyboard focus with accessibility enabled only for the test process; no screen-reader speech',
            'verified_focus_order':states,
            'disclosure_open_and_closed':True,
        },ensure_ascii=False)+'\n')
    finally:
        base.stop(browser)
    print('MING QA ACCESS KEYBOARD OK',flush=True)


if __name__=='__main__':
    try:
        if len(sys.argv)!=2:
            raise ValueError('expected new result directory')
        run(Path(sys.argv[1]).resolve())
    except Exception as exc:
        print(f'MING QA ACCESS ERROR {type(exc).__name__}: {" ".join(str(exc).split())[-250:]}',flush=True)
        sys.exit(1)

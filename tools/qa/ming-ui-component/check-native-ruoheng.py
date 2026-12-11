#!/usr/bin/env python3
"""Offline Debian ESR startup with the real installed Ruoheng policy; not a stock desktop proof."""
from collections import deque
import ctypes
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

TITLE = "若蘅浏览器 · 起始页"
REQUIRED = {"搜索网页", "常用网站", "个人收藏"}
CHROME = re.compile(r"0x[0-9a-f]+",re.I)


def read_window(data, pid):
    for line in data.splitlines():
        fields=line.split(None,4)
        if len(fields)==5 and CHROME.fullmatch(fields[0]) and fields[2].isdigit() and int(fields[2])==pid:
            yield fields[0], fields[4]


def walk_tree(tree, node, max_nodes=320):
    todo=deque([node])
    seen=set()
    while todo and len(seen)<max_nodes:
        item=todo.popleft()
        if item in seen or not item[0] or item[1].endswith('/null'):
            continue
        seen.add(item)
        try:
            role=tree.role(item)
            name=tree.name(item)
            todo.extend(tree.children(item))
        except tree.GLib.Error:
            continue
        yield item, role, name


def document_has_headings(tree, app, title, required):
    for node, role, name in walk_tree(tree,app):
        if not role.startswith('document') or name.strip() != title:
            continue
        found={child_name for _, child_role, child_name in walk_tree(tree,node)
               if child_role=='heading' and child_name in required}
        if found==required:
            return True
    return False


def extension_state(home):
    rows=list((home/'.mozilla/firefox').glob('*/extensions.json'))
    if len(rows)!=1:
        return {"record": "unavailable"}
    try:
        records=json.loads(rows[0].read_text()).get("addons",[])
    except (OSError,ValueError):
        return {"record": "unavailable"}
    found=[x for x in records if x.get("id")=="ming-browser@ming-os"]
    if len(found)!=1:
        return {"record":"absent" if not found else "ambiguous"}
    x=found[0]
    return {"record":"present", **{k:x[k] for k in ("active","appDisabled","userDisabled")
                                     if type(x.get(k)) is bool}}


def main():
    if os.getuid()==0 or set(os.listdir('/sys/class/net'))!={'lo'}:
        raise SystemExit('Run only in an unprivileged networkless disposable container')
    if Path('/sys/fs/cgroup/memory.max').read_text().strip()!='4294967296':
        raise SystemExit('4 GiB memory cap not applied')
    spec=importlib.util.spec_from_file_location('installed_a11y',Path(sys.argv[1]))
    probe=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    home=Path(os.environ["HOME"])
    if not home.is_dir() or any(home.iterdir()):
        raise SystemExit("Need a clean disposable HOME")
    def cmd(*args):
        return subprocess.check_output(args,text=True,timeout=8)
    ctypes.CDLL('libatk-bridge-2.0.so.0')
    with (home/'qa-browser.log').open('w') as log:
        with subprocess.Popen(['openbox'],stdout=log,stderr=log) as wm:
            with subprocess.Popen(['/usr/bin/firefox-esr','--new-instance'],
                                  stdout=log,stderr=log,env={**os.environ,'GNOME_ACCESSIBILITY':'1'}) as browser:
                try:
                    tree=probe.Tree()
                    def active():
                        for wid,title in read_window(cmd('wmctrl','-lp'),browser.pid):
                            if int(cmd('xdotool','getactivewindow').strip())==int(wid,16):
                                return title
                    def title_ready():
                        try:
                            return active()
                        except subprocess.CalledProcessError:
                            return None
                    probe.poll(title_ready,65,'No foreground ESR window belonging to the launched browser')
                    def browse_app():
                        for node in tree.children(probe.REGISTRY):
                            try:
                                if tree.app_pid(node)==browser.pid:
                                    return node
                            except tree.GLib.Error:
                                pass
                    app=probe.poll(browse_app,30,'No local Firefox accessibility application')
                    def is_start():
                        t=title_ready()
                        return bool(t and TITLE in t and document_has_headings(tree,app,TITLE,REQUIRED))
                    def mark(name, check, timeout=28):
                        try:
                            probe.poll(check,timeout,name)
                        except RuntimeError:
                            print('MING_QA_NATIVE_START '+json.dumps({"phase":name,"branded_headings":False}),flush=True)
                            return False
                        print('MING_QA_NATIVE_START '+json.dumps({"phase":name,"branded_headings":True}),flush=True)
                        return True
                    # A fixture HTML title is deterministic across ESR locale
                    # packs and distinct between the two keyboard gestures.
                    def load_control(phase):
                        if not title_ready():
                            raise RuntimeError('Unverified foreground window')
                        title='Ming QA routing control ' + phase
                        path=home/('route-control-' + phase + '.html')
                        path.write_text('<!doctype html><html lang="en"><meta charset="UTF-8">'
                                        '<title>'+title+'</title><h1>'+title+'</h1>',encoding='utf-8')
                        cmd('xdotool','key','--clearmodifiers','ctrl+l')
                        time.sleep(.30)
                        cmd('xdotool','key','--clearmodifiers','ctrl+a')
                        cmd('xdotool','type','--clearmodifiers','--delay','18',path.as_uri())
                        time.sleep(.20)
                        cmd('xdotool','key','Return')
                        def check():
                            observed=title_ready()
                            return bool(observed and title in observed
                                        and document_has_headings(tree,app,title,{title}))
                        try:
                            probe.poll(check,15,'Distinct offline control page was not recognized')
                        except RuntimeError:
                            observed=title_ready()
                            print('MING_QA_NATIVE_CONTROL '+json.dumps({
                                "phase":phase, "verified":False, "active":bool(observed),
                                "branded_title_still_active":bool(observed and TITLE in observed),
                                "control_title_visible":bool(observed and title in observed),
                            },sort_keys=True),flush=True)
                            return False
                        print('MING_QA_NATIVE_CONTROL '+json.dumps({"phase":phase,"verified":True}),flush=True)
                        return True
                    first=mark('launch',is_start)
                    results=[first]
                    for name, key in (('new-tab','ctrl+t'),('home','alt+Home')):
                        if not load_control(name):
                            results.append(False)
                            continue
                        cmd('xdotool','key','--clearmodifiers',key)
                        results.append(mark(name,is_start))
                    if not all(results):
                        raise SystemExit('One or more native browser entrances are not branded')
                finally:
                    print('MING_QA_NATIVE_EXTENSION '+json.dumps(extension_state(home),sort_keys=True),flush=True)
                    if browser.poll() is None:
                        browser.terminate()
                    if wm.poll() is None:
                        wm.terminate()


if __name__=='__main__':
    main()

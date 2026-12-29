"""Bounded, local GUI lab. Do not run on a desktop or with real HOME/DISPLAY."""
import json
import os
from pathlib import Path
import sys
import time


def start(case):
    global target, GLib
    variant = sys.argv[1]
    assert (sys.flags.isolated and sys.platform == 'linux' and os.getuid() >= 1000
            and os.getuid() == os.geteuid() and Path('/.dockerenv').is_file()
            and set(os.listdir('/sys/class/net')) == {'lo'}
            and os.getenv('MING_LIST_LAB') == 'disposable'
            and Path.home().parent == Path('/tmp') and Path.home().stat().st_uid == os.getuid()
            and os.environ['DISPLAY'].startswith(':') and variant in ('old', 'new'))
    import gi
    gi.require_version('Gtk', '4.0' if case == 'files' else '3.0')
    from gi.repository import GLib
    target = Path('/out') / (case + '-' + variant + '.json')
    tick = Heartbeat()
    GLib.timeout_add(8, tick.sample)
    return variant, time.monotonic(), tick, wait_for, settle


class Heartbeat:
    def __init__(self):
        self.reset()

    def reset(self):
        self.previous = time.monotonic()
        self.peak = 0

    def sample(self):
        now = time.monotonic()
        self.peak = max(self.peak, now - self.previous)
        self.previous = now
        return True

    def gap(self):
        self.sample()
        return round(1000*self.peak, 3)


def wait_for(predicate, timeout=18):
    end = time.monotonic() + timeout
    context = GLib.MainContext.default()
    while not predicate():
        assert time.monotonic() < end, 'UI condition timed out'
        if not context.iteration(False):
            time.sleep(.001)


def settle(seconds):
    end = time.monotonic() + seconds
    wait_for(lambda: time.monotonic() >= end)


def save(result):
    with target.open('x') as stream:
        json.dump(result, stream, indent=2)
    print(target.name, json.dumps(result), flush=True)

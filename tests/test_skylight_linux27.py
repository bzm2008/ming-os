"""Offline contracts only, never start a keyring, VM or user session from the test suite."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace
import runpy
import sys
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools/vm27'))
try:
    import skylight_probe as probe
finally:
    sys.path.pop(0)

COMMIT = '49a7523fac54e09456107caeb4c2c6de1ddf2771'
DIGEST = '8db5408854addf65c3e75434d38b3f05a10a1108155be10250281576e1af8f9b'
PIN = '52501223408 ' + COMMIT + ' ' + DIGEST + ' 1869017088'
BUILD = dict(version='27.0.0', profile='release-candidate', source_commit=COMMIT, iso_size=1869017088,
             iso_sha256=DIGEST, build_id='2700-release-49a7523fac54-20261229T102902Z', architecture='amd64',
             release_eligible=True, xiahai_included=False)


def test_installed_account_accepts_only_exact_release():
    assert probe.pin(PIN+'\n',BUILD)['iso_size']==1869017088
    for field, value in [('version','27.0.0-rc.3'),('profile','beta-candidate'),('release_eligible',False),
                         ('source_commit','0'*40),('iso_size',1869017089),('architecture','arm64'),
                         ('iso_sha256','a'*64),('xiahai_included',True),('build_id','2700-release-other')]:
        with pytest.raises(RuntimeError):
            probe.pin(PIN,dict(BUILD,**{field:value}))
    for text in (PIN+'\n'+PIN,PIN.rsplit(' ',1)[0],PIN+' ',PIN.replace('52501223408','bad')):
        with pytest.raises(RuntimeError):
            probe.pin(text,BUILD)


def test_installed_account_rejects_extra_fields_and_missing_evidence():
    result = dict.fromkeys(probe.guest.RESULTS,True)
    result.update(extension=probe.PRODUCT[probe.guest.XPI],keyring_step='ok')
    assert probe.checked(result)==result
    for changed in (dict(token='bad'),dict(keyring_step='private message'),dict(extension='0'*64),
                    dict(keyring=False),dict(dbus=1),dict(firefox=False)):
        with pytest.raises(RuntimeError):
            probe.checked(dict(result,**changed))
    assert probe.checked(dict(result,keyring=False,keyring_step='offline'))['keyring'] is False


def test_disposable_linux_scope_and_report():
    lab = runpy.run_path(str(probe.SOURCES['keyring']))
    assert set(lab['CHECKS']) <= set(probe.STEPS)
    assert lab['UI_STAGES'] == probe.UI_STAGES and len(probe.UI_STAGES) == 32
    assert set(lab['UI_FAILURES']) <= set(probe.STEPS)
    assert set(lab['UI_FAILURES']).isdisjoint(lab['CHECKS'])
    assert set(probe.SOURCES)==set(probe.guest.SOURCES)
    assert all(path.is_file() for path in probe.SOURCES.values())
    workflow = (ROOT/'.github/workflows/ming-27-skylight.yml').read_text()
    for item in ('codex/ming-os-27-release','sudo unshare --net','private-keyring','ming27-release-$commit',
                 'skylight-results/report.json','release-candidate','-nolisten tcp','persist-credentials: false'):
        assert item in workflow
    assert workflow.count('actions/upload-artifact@')==1
    assert 'workflow_dispatch' not in workflow and 'pull_request' not in workflow


def test_reader_preflight_failures_have_closed_categories(capsys):
    ui = runpy.run_path(str(probe.SOURCES['reader_ui']))
    errors = runpy.run_path(str(ROOT / 'assets/ming_sca_settings.py'))['ACCOUNT_ERRORS']
    cases = [
        ([], 'panel'), (['unexpected'], 'unavailable'), ([errors['auth']], 'auth'),
        ([errors['broker_unavailable']], 'broker-unavailable'), ([errors['expired']], 'expired'),
        ([errors['chat_unavailable']], 'premature-404'), (['无法启动 Ming 账户服务。'], 'launch'),
        (['未能连接 Ming 账户或读取回答，请稍后重试。'], 'helper'), (['暂时无法获取要点。'], 'finish'),
    ]
    for contents, label in cases:
        code = ui['error_stage'](contents, errors, [])
        assert probe.UI_STAGES[code - 10] == 'reader-' + label
    assert capsys.readouterr() == ('', '')


def test_reader_observe_actual_completion_without_accepting_or_exporting_failures(capsys):
    class IOErrorStub(Exception):
        def matches(self, domain, code):
            return (domain, code) == ('gio', self.args[0])

    ui = runpy.run_path(str(probe.SOURCES['reader_ui']))
    errors = runpy.run_path(str(ROOT / 'assets/ming_sca_settings.py'))['ACCOUNT_ERRORS']
    # Exercise the original nested callback without loading GTK or starting any process.
    path = ROOT / 'apps/ming-reader/main.py'
    method, = (node for node in ast.walk(ast.parse(path.read_text()))
               if isinstance(node, ast.FunctionDef) and node.name == 'broker')
    gio = SimpleNamespace(io_error_quark=lambda: 'gio', IOErrorEnum=SimpleNamespace(BROKEN_PIPE='pipe'),
                          SubprocessFlags=SimpleNamespace(STDIN_PIPE=1, STDOUT_PIPE=2, STDERR_SILENCE=4))
    glib = SimpleNamespace(Error=IOErrorStub)
    scope = dict(Gio=gio, GLib=glib, json=json, sys=sys, HERE=path.parent)
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'), scope)
    broker = scope['broker']
    for value, label in ((IOErrorStub('pipe'), 'broken-pipe'), (IOErrorStub('other'), 'io'),
                         ('invalid', 'json'), ('null', 'shape')):
        observed, panel, replies = [], [], []
        window = SimpleNamespace(ai_error=panel.append)

        def finish(_):
            if isinstance(value, Exception):
                raise value
            return True, value, None

        process = SimpleNamespace(communicate_utf8_finish=finish,
                                  communicate_utf8_async=lambda data, cancel, callback: callback(process, None))
        gio.Subprocess = SimpleNamespace(new=lambda argv, flags: process)
        previous = sys.gettrace()
        try:
            sys.settrace(ui['reply_trace'](broker, gio, glib, observed))
            broker(window, 'account', {}, replies.append)
        finally:
            sys.settrace(previous)
        assert not replies and panel == ['暂时无法获取要点。']
        code = ui['error_stage'](panel, errors, observed)
        assert observed == [code] and probe.UI_STAGES[code - 10] == 'reader-' + label
    assert capsys.readouterr() == ('', '')


def test_reader_only_opens_stdin_for_the_selection_after_confirmation():
    path = ROOT / 'apps/ming-reader/main.py'
    import hashlib
    # The historical 27.0.0 VM probe remains bound to its original media.
    # Independently pin the 27.0.2 working tree and the unchanged method
    # extracted from the reviewed 27.0.0 file (ccc6fb10).
    assert probe.PRODUCT['/usr/local/lib/ming-os/ming-reader/main.py'] == (
        'd0a06a613198490df86addb4c261f002f0db754fa00ad1a81eb4c805febbac13')
    assert hashlib.sha256(path.read_bytes()).hexdigest() == (
        'b44caed5e885a812681197f9a43b7bc64b3a8a56b046ac9a45a4fe4ff7dcd459')
    method, = (node for node in ast.walk(ast.parse(path.read_text()))
               if isinstance(node, ast.FunctionDef) and node.name == 'broker')
    assert hashlib.sha256(ast.get_source_segment(path.read_text(), method).encode()).hexdigest() == (
        'c2677f0aa123ad904937824cb6f51e6f5968b5f9b65fa063984eb492b43a60b7')
    starts, payloads = [], []
    def spawn(argv, flags):
        starts.append((argv[-1],flags))
        return SimpleNamespace(communicate_utf8_async=lambda data, *_:payloads.append(data))
    gio = SimpleNamespace(SubprocessFlags=SimpleNamespace(STDIN_PIPE=1, STDOUT_PIPE=2, STDERR_SILENCE=4),
                          Subprocess=SimpleNamespace(new=spawn))
    scope = dict(Gio=gio, GLib=SimpleNamespace(Error=OSError),json=json,sys=sys,HERE=path.parent)
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'), scope)
    broker,win=scope['broker'],SimpleNamespace()
    request=dict(confirmed="仅合成选段",revision="0"*64)
    broker(win,'account',request,lambda _:None)
    assert starts == [('account', 6)] and payloads == [None]
    broker(win,'send',request,lambda _:None)
    assert starts[-1] == ('send', 7) and json.loads(payloads[-1]) == request
    with pytest.raises(ValueError):
        broker(win,'unexpected',request,lambda _:None)
    assert len(starts)==2

"""Read-only request and installed managed identity validation."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('installed_catalog_selection', ROOT / 'tools/qa/catalog-installed27/selection.py')
select = importlib.util.module_from_spec(spec)
spec.loader.exec_module(select)


class InstalledCatalogTests(unittest.TestCase):
    def test_supplement_only_accepts_exact_signed_offline_archives(self):
        archives = [dict(package=name, version='2:3.1', size=42, architecture='amd64', sha256=digest*64)
                    for name, digest in (('treesheets','c'), ('sample-lib','d'))]
        primary, dep = [dict(name=r['package'],version=r['version'],architecture=r['architecture'],
                             source='Debian trixie main',archive_bytes=r['size'],sha256=r['sha256'],
                             cached=True,previous_version=None,download_bytes=0) for r in archives]
        plan = dict(app='treesheets',archives=archives)
        preview = dict(primary=primary,dependencies=[dep],ok=True,needs_network=False,
                       digest='e'*64,download_bytes=0)
        self.assertTrue(select.exact_cached_preview(plan, preview))
        for change in (dict(ok=False), dict(needs_network=True), dict(download_bytes=1), dict(digest='missing'),
                       dict(primary=dep,dependencies=[primary]),dict(dependencies=[]),
                       dict(dependencies=[dep,dep]),dict(dependencies=[primary])):
            self.assertFalse(select.exact_cached_preview(plan,dict(preview,**change)))
        for change in (dict(cached=False), dict(previous_version="1"), dict(download_bytes=1),
                       dict(source='Debian trixie main / Other'),dict(source='本地 DEB'),
                       dict(sha256='f'*64),dict(version='4'),dict(architecture='all'),dict(archive_bytes=6)):
            self.assertFalse(select.exact_cached_preview(plan,dict(preview,dependencies=[dict(dep,**change)])))

    def test_exact_request_and_reject_unapproved_app(self):
        with tempfile.TemporaryDirectory() as directory:
            request = Path(directory) / 'request.json'
            data = {'image': '123456 ' + 'a' * 40 + ' ' + 'b' * 64 + ' 1234567890',
                    'apps': ['ukui-notebook', 'dde-calendar'], 'attempt': 1}
            request.write_text(json.dumps(data))
            self.assertEqual(select.selection(request), data)
            for bad in (['curl'], ['ukui-notebook', 'ukui-notebook'], ['../../etc']):
                changed = dict(data, apps=bad)
                request.write_text(json.dumps(changed))
                with self.assertRaises(RuntimeError):
                    select.selection(request)

    def test_open_button_runs_on_later_event_loop_ticks(self):
        path = ROOT / 'tools/qa/catalog-installed27/guest.py'
        guest_spec = importlib.util.spec_from_file_location('catalog_installed_guest', path)
        guest = importlib.util.module_from_spec(guest_spec)
        guest_spec.loader.exec_module(guest)
        events = []

        class Main:
            def is_active(self):
                return True

        class Launch:
            def __init__(self, button, label):
                self.label = label
                events.append(('click', label))

            def step(self):
                events.append(('observe', self.label))
                return True

        session = guest.Session.__new__(guest.Session)
        with patch.object(guest, 'ui', {'button': lambda main, label: object()}, create=True),                 patch.object(guest, 'Launch', Launch), patch.object(guest, 'finish', lambda state: events.append(('finish', state))):
            session.schedule_launch('first-window')
            session.advance_launch(Main())
            self.assertEqual(events, [('click', 'first-window')])
            session.advance_launch(Main())
            self.assertEqual(events[-1], ('observe', 'first-window'))
            session.advance_launch(Main())
            self.assertEqual(events[-1], ('click', 'reopened'))
            session.advance_launch(Main())
            self.assertEqual(events[-2:], [('observe', 'reopened'), ('finish', 'done')])

    def test_installed_search_opens_detail_before_remove(self):
        path = ROOT / 'tools/qa/catalog-installed27/guest.py'
        guest_spec = importlib.util.spec_from_file_location('catalog_installed_guest', path)
        guest = importlib.util.module_from_spec(guest_spec)
        guest_spec.loader.exec_module(guest)

        class Button:
            def has_css_class(self, name):
                return name == 'store-shortcut'

            def get_parent(self):
                return self

        class Gtk:
            pass

        Gtk.Button = Button
        row = Button()
        clicks = []
        available = []

        def button(parent, label):
            available.append(label)
            return row if label == '打开' else None

        widgets = {'labels': lambda unused: ['麒麟便签'], 'mapped': lambda unused: [row],
                   'button': button, 'activate': lambda widget: clicks.append(widget)}
        session = guest.Session.__new__(guest.Session)
        session.search, session.detail = True, False
        with patch.object(guest, 'Gtk', Gtk, create=True), patch.object(guest, 'ui', widgets, create=True),                 patch.object(guest, 'phase', 'remove', create=True), patch.object(guest, 'plan', {'name': '麒麟便签'}, create=True),                 patch.object(guest, 'data', {}, create=True):
            self.assertIsNone(session.detail_button(row))
            self.assertEqual(available, ['打开'])
            self.assertEqual(clicks, [row])
            self.assertTrue(session.detail)

    def test_remove_requires_explicit_null_only_for_curated_debian_request(self):
        plan = {'app': 'ukui-notebook', 'version': '3.1.1-1+b3', 'remove_expected_version': None}
        payload = {'schema': 'ming.store.transaction.v1', 'request_id': 'a'*32, 'uid': 1000,
                   'action': 'remove', 'provider': 'debian-apt', 'app_id': plan['app'],
                   'expected_version': None, 'created_at': '2026-12-29T13:00:00Z'}
        self.assertTrue(select.matching_transaction(payload, plan, 'remove', 1000, 'a'*32))
        for changed in (dict(payload, expected_version=plan['version']), dict(payload, uid=0),
                        dict(payload, app_id='treesheets'), dict(payload, request_id='b'*32),
                        {key: value for key, value in payload.items() if key != 'expected_version'}):
            self.assertFalse(select.matching_transaction(changed, plan, 'remove', 1000, 'a'*32))
        self.assertFalse(select.matching_transaction(dict(payload, action='install'), plan, 'install', 1000, 'a'*32))
        self.assertTrue(select.matching_transaction(dict(payload, action='install', expected_version=plan['version']),
                                                    plan, 'install', 1000, 'a'*32))

    def test_source_identity_requires_curated_enabled_package(self):
        catalog = json.loads((ROOT / 'assets/ming-store-catalog/debian-apt.json').read_text())
        for package in select.APPS:
            item = next(row for row in catalog['applications'] if row['app_id'] == package)
            self.assertEqual(select.catalog_entry({'applications': [item]}, package)['app'], package)
            for modification in ({'origin': 'spark-public'}, {'enabled': False}, {'protected': True},
                                 {'identity': {'type': 'unverified', 'required': False}}):
                with self.assertRaises(RuntimeError):
                    select.catalog_entry({'applications': [dict(item, **modification)]}, package)


if __name__ == '__main__':
    unittest.main()

"""The named priority products stay searchable without overstating rights or ABI."""
import importlib.util
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('priority_store19', ROOT/'assets/ming-store.py')
store = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store)
market = store.MARKET
BLENDER_XML = ('<components><component type="desktop-application"><id>blender.desktop</id>'
               '<name>Blender</name><pkgname>blender</pkgname><summary>3D modelling</summary>'
               '<categories><category>Graphics</category></categories></component></components>')


class PriorityCatalog19Tests(unittest.TestCase):
    def setUp(self):
        self.controller = store.StoreController()
        self.registry = self.controller.catalog.registry
        self.vendor = self.registry.get('vendor-official')
        self.apt = self.registry.get('debian-apt')
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        appstream = Path(folder.name)/'apps.xml'
        appstream.write_text(BLENDER_XML)
        self.apt.appstream_paths = (appstream,)
        self.apt.runner = mock.Mock(return_value=(1,'',''))
        self.registry.get('spark-public').cache_root = ROOT/'tests'/'missing-spark-cache'
        for patcher in (mock.patch.object(store, '_store_packages', return_value={}),
                        mock.patch.object(type(self.apt), '_debian_main_cache', return_value=None),
                        mock.patch.object(store.subprocess, 'run', side_effect=AssertionError('no real subprocess')),
                        mock.patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('no network'))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_named_products_search_and_category(self):
        choices = (
            ('tencent-video','vendor-official',market.MEDIA,('腾讯视频','txsp','腾讯影视')),
            ('iqiyi','vendor-official',market.MEDIA,('爱奇艺','aqy','aiqiyi')),
            ('netease-cloud-music','vendor-official',market.MEDIA,('网易云音乐','wyy','网易云')),
            ('douyin','vendor-official',market.MEDIA,('抖音','douyin','短视频')),
            ('steam-installer','debian-apt',market.GAME,('Steam','游戏平台','游戏库')),
            ('blender','debian-apt',market.DESIGN,('Blender','三维建模','3D建模')),
            ('meitu','vendor-official',market.DESIGN,('美图秀秀','mtxx','修图')),
            ('pixso','vendor-official',market.DESIGN,('Pixso','协同设计','界面设计')),
            ('zwcad','vendor-official',market.DESIGN,('中望CAD','zwcad','工程制图')),
            ('vscode','vendor-official',market.DEV,('VS Code','vscode','代码编辑器','微软编程')),
        )
        for app, src, category, queries in choices:
            provider=self.registry.get(src)
            for term in queries:
                with self.subTest(app=app,query=term):
                    rows=store._store_inventory(self.controller,term,src)['items']
                    hits=[r for r in rows if r['app_id']==app]
                    self.assertEqual(len(hits),1)
                    self.assertIn(category,market.groups(hits[0]))
                    self.assertRegex(market.title(hits[0]), '[一-鿿]')
            featured=[row for row in self.controller.featured_apps(category=category)
                      if [src,app] in row.get('sources',[])]
            self.assertEqual(len(featured),1,app)
            self.assertEqual(provider.get(app)['app_id'],app)

    def test_websites_and_holds_are_noninstallable(self):
        for app in ('tencent-video','iqiyi','netease-cloud-music','douyin','meitu','pixso','zwcad'):
            with self.subTest(app=app):
                row=self.vendor.get(app)
                self.assertFalse(row['enabled'])
                self.assertTrue(row['protected'])
                self.assertEqual('website',row['installation_mode'])
                self.assertEqual('',row['package_name'])
                self.assertTrue(store.official_link(row))
                self.assertFalse(row.get('download_url'))
                with self.assertRaises(self.controller.core.ProviderUnavailable):
                    self.vendor.resolve(app)
                raw=dict(row); raw.pop('source_id'); raw.pop('installation_note')
                with self.assertRaises(self.controller.core.InvalidCatalog):
                    self.vendor._validate_item(dict(raw,vendor_homepage='https://untrusted.example/'))
                with self.assertRaises(self.controller.core.InvalidCatalog):
                    self.vendor._validate_item(dict(raw,package_name='untrusted',enabled=True))
        self.assertEqual('官方网页版',store.channel_caption(self.vendor.get('douyin')))
        self.assertEqual('官方网页版',store.channel_caption(self.vendor.get('pixso')))
        self.assertEqual('hold',self.vendor.get('zwcad')['availability'])

    def test_blender_is_debian_main_and_appstream_does_not_duplicate(self):
        row=self.apt.get('blender')
        self.assertEqual(('blender','blender','debian-main'),(row['package_name'],row['source_package'],row['origin']))
        self.assertEqual(['blender.desktop'],row['desktop_ids'])
        self.assertTrue(row['identity']['required'])
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'apps.xml';p.write_text(BLENDER_XML.replace('<name>Blender</name>','<name>Untrusted display label</name>'))
            self.apt.appstream_paths=(*self.apt.appstream_paths,p)
            rows=[r for r in self.apt.refresh_catalog() if r['package_name']=='blender']
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]['name'],'Blender')
            self.assertEqual(rows[0]['origin'],'debian-main')
        self.apt.appstream_paths=()
        self.apt.refresh_catalog()
        with self.assertRaises(KeyError):self.apt.get('blender')

    def test_steam_trust_is_exact_contrib_installer_only(self):
        row=self.apt.get('steam-installer')
        self.assertEqual('debian-contrib',row['origin'])
        self.assertEqual('steam-installer',row['source_package'])
        origin=types.SimpleNamespace(archive='stable',trusted=True,origin='Debian',label='Debian',codename='trixie',component='contrib')
        candidate=types.SimpleNamespace(version='1:1.0.0.83~ds-3',source_name='steam-installer',record={'SHA256':'a'*64},origins=[origin])
        cache={'steam-installer':types.SimpleNamespace(candidate=candidate)}
        self.assertTrue(self.apt._debian_contrib_candidate(row,candidate.version,cache))
        for field,wrong in (('trusted',False),('origin','Other'),('component','main'),('codename','sid')):
            previous=getattr(origin,field);setattr(origin,field,wrong)
            self.assertFalse(self.apt._debian_contrib_candidate(row,candidate.version,cache));setattr(origin,field,previous)
        self.assertFalse(self.apt._debian_contrib_candidate(dict(row,app_id='other'),candidate.version,cache))
        self.assertIn('32 位',row['installation_note'])
        self.assertIn('安装器',store.channel_caption(row))
        # Explicitly absent multiarch dependencies do not request silent changes.
        self.apt.runner=mock.Mock(return_value=(1,'','steam-libs-i386'))
        with mock.patch.object(self.apt,'resolve',return_value={'apt_target':'steam-installer=1:1.0.0.83~ds-3'}):
            ok,info=self.apt.install_plan('steam-installer')
        self.assertFalse(ok)
        self.assertIn('不会自动添加',info)

    def test_steam_catalog_and_resolver_fail_closed(self):
        row=self.apt.get('steam-installer')
        raw=dict(row); raw.pop('source_id')
        for mutant in (dict(raw,origin='debian-main'),dict(raw,identity={'type':'apt-repository-signature','required':False}),
                       dict(raw,app_id='other',package_name='other',source_package='other')):
            with self.subTest(mutant=mutant),self.assertRaises(self.controller.core.InvalidCatalog):
                self.apt._validate_item(mutant)
        version='1:1.0.0.83~ds-3'
        policy=('steam-installer:\n  Installed: (none)\n  Candidate: '+version+'\n  Version table:\n     '+version+
                ' 500\n        500 https://deb.debian.org/debian trixie/contrib amd64 Packages\n')
        def fixture(command,timeout=15):
            if command[:2]==['apt-cache','policy']:
                return 0,policy,''
            if command==['dpkg','--print-architecture']:
                return 0,'amd64\n',''
            raise AssertionError(command)
        self.apt.runner=fixture
        origin=types.SimpleNamespace(archive='stable',trusted=True,origin='Debian',label='Debian',codename='trixie',component='contrib')
        candidate=types.SimpleNamespace(version=version,source_name='steam-installer',record={'SHA256':'a'*64},origins=[origin])
        cache=mock.MagicMock();cache.__getitem__.return_value=types.SimpleNamespace(candidate=candidate)
        with mock.patch.object(self.apt,'_debian_main_cache',return_value=cache):
            self.assertEqual('steam-installer='+version,self.apt.resolve('steam-installer')['apt_target'])
            item=dict(row);self.apt.availability([item]);self.assertTrue(item['enabled']);self.assertEqual('Debian 官方 contrib',item['repository'])
            origin.trusted=False
            with self.assertRaises(self.controller.core.ProviderUnavailable):self.apt.resolve('steam-installer')
            item=dict(row);self.apt.availability([item]);self.assertFalse(item['enabled'])

    def test_vscode_remains_official_user_artifact_not_auto_install(self):
        row=self.vendor.resolve('vscode')
        self.assertTrue(row['requires_user_artifact'])
        self.assertEqual('https://code.visualstudio.com/Download',store.official_link(row))
        self.assertNotIn('download_url',row)
        self.assertIsNone(row['identity']['sha256'])
        self.assertIn('软件源',row['installation_note'])
        self.assertIn('受管升级',row['installation_note'])


if __name__=='__main__': unittest.main()

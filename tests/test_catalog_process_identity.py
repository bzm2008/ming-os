"""No application execution; check exact file-based process attribution."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1] / 'tools/qa/catalog-release27/process_identity.py'
spec = importlib.util.spec_from_file_location('catalog_process_identity', SOURCE)
identity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(identity)


class ProcessIdentityTests(unittest.TestCase):
    def test_relative_script_and_java_classpath(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            script = root / 'app.py'
            jar = root / 'client.jar'
            script.write_text('')
            jar.write_text('')
            owned = {str(script), str(jar)}
            self.assertTrue(identity.owned_launch_paths('/usr/bin/python3', ['python3', 'app.py'], str(root), owned))
            self.assertTrue(identity.owned_launch_paths('/usr/bin/java', ['java', '-cp', 'client.jar:/usr/share/java/unrelated.jar', 'app.Main'], str(root), owned))
            self.assertTrue(identity.owned_launch_paths('/usr/bin/java', ['java', '-Djava.class.path=client.jar', 'app.Main'], str(root), owned))

    def test_diagnostic_arguments_require_exact_owned_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            executable = root / 'app'
            executable.write_text('')
            executable.chmod(0o700)
            desktop = root / 'app.desktop'
            fixture = root / 'sample file.pdf'
            entry = {'Exec': str(executable) + ' --open %U %i %%', 'Icon': 'my-icon'}
            self.assertEqual(identity.diagnostic_arguments(entry, desktop, fixture, {str(executable)}),
                             [str(executable), '--open', fixture.as_uri(), '--icon', 'my-icon', '%'])
            self.assertIsNone(identity.diagnostic_arguments(entry, desktop, fixture, {str(root)}))
            entry['Exec'] = str(executable) + ' --open=%U'
            self.assertIsNone(identity.diagnostic_arguments(entry, desktop, fixture, {str(executable)}))
            self.assertIsNone(identity.diagnostic_arguments({'Exec': '/bin/sh -c true'}, desktop, None, {'/bin/sh'}))

    def test_bounded_technical_error_categories(self):
        message = ("ImportError: No module named 'example_1'\n"
                   'java.lang.ClassNotFoundException: org.example.Test\n'
                   "Settings schema 'org.example.Style' is not installed\n"
                   'The name org.example.Bus was not provided by any .service files\n'
                   'libexample.so.1: cannot open shared object file')
        result = identity.application_error_details(message)
        self.assertEqual(result['missing_python_modules'], ['example_1'])
        self.assertEqual(result['missing_java_classes'], ['org.example.Test'])
        self.assertEqual(result['missing_gsettings_schemas'], ['org.example.Style'])
        self.assertEqual(result['unavailable_dbus_services'], ['org.example.Bus'])
        self.assertEqual(result['missing_shared_libraries'], ['libexample.so.1'])

    def test_shared_directory_or_wildcard_cannot_prove_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            jar = root / 'client.jar'
            jar.write_text('')
            self.assertFalse(identity.owned_launch_paths('/usr/bin/java', ['java', '-cp', str(root) + '/*'], str(root), {str(root), str(jar)}))
            self.assertFalse(identity.owned_launch_paths('/usr/bin/python3', ['python3', str(root)], str(root), {str(root)}))
            self.assertFalse(identity.owned_launch_paths('/usr/bin/python3', ['python3', 'client.jar'], str(root), set()))
            data = root / 'icon.png'
            data.write_text('')
            self.assertFalse(identity.owned_launch_paths('/usr/bin/python3', ['python3', str(data)], str(root), {str(data)}))


if __name__ == '__main__':
    unittest.main()

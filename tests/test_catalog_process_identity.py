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

    def test_shared_directory_or_wildcard_cannot_prove_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            jar = root / 'client.jar'
            jar.write_text('')
            self.assertFalse(identity.owned_launch_paths('/usr/bin/java', ['java', '-cp', str(root) + '/*'], str(root), {str(root), str(jar)}))
            self.assertFalse(identity.owned_launch_paths('/usr/bin/python3', ['python3', str(root)], str(root), {str(root)}))
            self.assertFalse(identity.owned_launch_paths('/usr/bin/python3', ['python3', 'client.jar'], str(root), set()))


if __name__ == '__main__':
    unittest.main()

"""Backup reads during Config initialization must not initialize services."""
import importlib
import importlib.abc
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
import uuid
import zipfile

SRC = Path(__file__).resolve().parents[1] / 'src'


class BackupStartupTests(unittest.TestCase):
    def setUp(self):
        self.package = 'backup_startup_' + uuid.uuid4().hex
        for suffix, path in [('', SRC), ('.utils', SRC / 'utils')]:
            module = types.ModuleType(self.package + suffix)
            module.__path__ = [str(path)]
            sys.modules[module.__name__] = module
        # Model context.py while Config(mw) is still constructing config.
        context = types.ModuleType(self.package + '.context')
        sys.modules[context.__name__] = context
        prefix = self.package + '.service'
        class NoServices(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == prefix or fullname.startswith(prefix + '.'):
                    raise AssertionError('Backup startup attempted to initialize services')
        self.guard = NoServices()
        sys.meta_path.insert(0, self.guard)
        self.backup = importlib.import_module(self.package + '.utils.backup_store')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def tearDown(self):
        sys.meta_path.remove(self.guard)
        for name in list(sys.modules):
            if name == self.package or name.startswith(self.package + '.'):
                del sys.modules[name]

    def bundle(self, scripts):
        target = self.root / '_fastcm_backup.zip'
        with zipfile.ZipFile(target, 'w') as archive:
            archive.writestr('settings.json', json.dumps({'ui_language': 'en'}))
            archive.writestr('manifest.json', json.dumps({'scripts_initialized': bool(scripts)}))
            for name, source in scripts.items():
                archive.writestr('scripts/' + name, source)
        return target

    def test_missing_backup(self):
        self.assertIsNone(self.backup.read_bundle(self.root / '_fastcm_backup.zip'))

    def test_shared_configuration_with_backup_during_startup(self):
        for scripts in ({}, {'dictionary.py': 'value = 1'}):
            with self.subTest(scripts=scripts):
                target = self.bundle(scripts)
                result = self.backup.shared_configuration(self.root / '_fastcmcfg.json')
                self.assertEqual(result['ui_language'], 'en')
                self.assertEqual(set(self.backup.read_bundle(target)['scripts']), set(scripts))
                self.assertNotIn(self.package + '.service', sys.modules)

    def test_invalid_script_still_rejected(self):
        for scripts in ({'../escape.py': 'value = 1'}, {'broken.py': 'def invalid('}):
            with self.subTest(scripts=scripts):
                target = self.bundle(scripts)
                before = target.read_bytes()
                with self.assertRaises(ValueError):
                    self.backup.read_bundle(target)
                self.assertEqual(target.read_bytes(), before)

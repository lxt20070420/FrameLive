"""Run from the project root with python -m unittest discover -s tests."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'src'))
import library_files
import model_catalog
from model_panel import import_model
from profiles import import_profile, read_profile


class LibraryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.models = self.root/'models'
        self.folder = self.root/'profiles'
        self.enterContext(patch.object(model_catalog, 'MODELS', self.models))
        self.config = self.root/'我的配置.json'
        self.data = dict(game='custom', inputWidth=640, conf=35, headConf=40,
                         profileName='原名', modelFile='sample.onnx')

    def test_profile_snapshot(self):
        self.config.write_text(json.dumps(self.data), encoding='utf-8-sig')
        saved = import_profile(self.config, self.folder)
        self.assertEqual(read_profile(saved), dict(self.data, profileName=self.config.stem))
        self.assertEqual(json.loads(self.config.read_text('utf-8-sig')), self.data)
        self.assertEqual(import_profile(saved, self.folder), saved)
        before = saved.read_bytes()
        self.config.write_text(json.dumps(dict(self.data, conf=50)), encoding='utf8')
        with self.assertRaises(ValueError):
            import_profile(self.config, self.folder)
        self.assertEqual(saved.read_bytes(), before)

    def test_invalid_profile(self):
        for text in ('{', '[]', '{}', json.dumps(dict(self.data, conf=True)),
                     json.dumps(dict(self.data, video=[]))):
            with self.subTest(text=text):
                self.config.write_text(text, encoding='utf8')
                with self.assertRaises(ValueError):
                    import_profile(self.config, self.folder)
                self.assertFalse((self.folder/self.config.name).exists())

    def test_model_duplicate(self):
        source = self.root/'sample.onnx'
        source.write_bytes(b'first')
        with patch.object(model_catalog, 'inspect_model'):
            self.assertEqual(import_model(source), source.name)
            target = self.models/source.name
            self.assertEqual(import_model(target), target.name)
            source.write_bytes(b'second')
            with self.assertRaises(ValueError):
                import_model(source)
            self.assertEqual(target.read_bytes(), b'first')

    def test_invalid_model(self):
        source = self.root/'broken.onnx'
        source.write_bytes(b'broken')
        with self.assertRaises(ValueError):
            import_model(source)
        self.assertFalse((self.models/source.name).exists())
        self.assertEqual(source.read_bytes(), b'broken')

    def test_failed_write(self):
        def fail(stream):
            stream.write(b'partial')
            raise OSError('disk full')
        with self.assertRaises(OSError):
            library_files.create_file(self.config, fail)
        self.assertFalse(self.config.exists())

    def test_open_missing_directory(self):
        with patch.object(library_files.QDesktopServices, 'openUrl', return_value=True) as opened:
            library_files.open_folder(None, self.folder)
            self.assertTrue(self.folder.is_dir())
            self.assertEqual(Path(opened.call_args.args[0].toLocalFile()), self.folder)

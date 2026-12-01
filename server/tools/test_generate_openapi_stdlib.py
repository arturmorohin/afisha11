"""Самостоятельные тесты сериализации и режима --check; FastAPI и БД не нужны.

python3 -m unittest discover -s server/tools -p 'test_generate_openapi_stdlib.py'
Эти тесты не выполняют настоящую генерацию схемы приложения.
"""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('generate_openapi', Path(__file__).with_name('generate_openapi.py'))
generator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generator)


class GeneratorCliTest(unittest.TestCase):
    def test_canonical_is_deterministic_and_preserves_unicode(self):
        a = {'z': {'б': 'Афиша'}, 'a': [2, 1]}
        b = {'a': [2, 1], 'z': {'б': 'Афиша'}}
        self.assertEqual(generator.canonical(a), generator.canonical(b))
        self.assertTrue(generator.canonical(a).endswith(b'\n'))
        self.assertIn('Афиша', generator.canonical(a).decode('utf-8'))
        self.assertEqual(json.loads(generator.canonical(a)), a)

    def test_output_and_check_use_semantic_comparison(self):
        schema = {'openapi': '3.1.0', 'paths': {}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(generator, 'generate', return_value=generator.canonical(schema)):
            out = Path(tmp) / 'openapi.json'
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(generator.main(['--output', str(out)]), 0)
                self.assertEqual(json.loads(out.read_bytes()), schema)
                out.write_text(json.dumps(schema), encoding='utf8')
                before = out.read_bytes()
                self.assertEqual(generator.main(['--check', str(out)]), 0)
                self.assertEqual(out.read_bytes(), before)
                out.write_text('{}', encoding='utf8')
                self.assertEqual(generator.main(['--check', str(out)]), 1)
                self.assertEqual(generator.main(['--check', str(out.parent / 'missing')]), 1)

    def test_invalid_float_is_rejected(self):
        with self.assertRaises(ValueError):
            generator.canonical({'value': float('nan')})


if __name__ == '__main__':
    unittest.main()

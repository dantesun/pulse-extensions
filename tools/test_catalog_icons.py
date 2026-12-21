"""Tests for pre-install store icon generation."""
import hashlib
import json
import unittest
import catalog_icons


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def digest(data):
    return hashlib.sha256(data).hexdigest()


class CatalogIcons(unittest.TestCase):
    def setUp(self):
        self.icon = {'id': 'terminal', 'viewBox': 24, 'layers': [{'path': 'M1 2 L4 5', 'strokeWidth': 1.25}]}
        self.manifest = {'id': 'sample.shell', 'name': '测试', 'showcase': {'icon': 'terminal'},
                         'contributes': {'icons': [self.icon]}}

    def pack(self, raw, expected=None):
        index = encode({'extensions': [{'id': 'sample.shell', 'versions': [
            {'manifestSha256': digest(raw if expected is None else expected)},
            {'manifestSha256': digest(b'old')}]}]})
        result = json.loads(catalog_icons.build(index, {'sample.shell': raw}))
        self.assertEqual(result['catalogSha256'], digest(index))
        return result['manifests']

    def test_exact_bytes(self):
        raw = encode(self.manifest)
        self.assertEqual(self.pack(raw)['sample.shell'].encode('utf-8'), raw)

    def test_builtin(self):
        self.manifest['showcase']['icon'] = 'folder'
        self.assertEqual(self.pack(encode(self.manifest)), {})

    def test_absent(self):
        del self.manifest['showcase']
        self.assertEqual(self.pack(encode(self.manifest)), {})

    def test_wrong_revision(self):
        raw = encode(self.manifest)
        with self.assertRaises(ValueError):
            self.pack(raw + b' ', raw)

    def test_wrong_package(self):
        self.manifest['id'] = 'sample.other'
        with self.assertRaises(ValueError):
            self.pack(encode(self.manifest))

    def test_duplicate(self):
        self.manifest['contributes']['icons'].append(self.icon)
        with self.assertRaises(ValueError):
            self.pack(encode(self.manifest))

    def test_budget(self):
        with self.assertRaises(ValueError):
            self.pack(b' ' * 65537)

    def test_layer_count(self):
        self.icon['layers'] *= 33
        with self.assertRaises(ValueError):
            self.pack(encode(self.manifest))


if __name__ == '__main__':
    unittest.main()

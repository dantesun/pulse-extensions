import contextlib
import io
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import catalog
import pulse_sign


def fake_public_key():
    # Minimal syntactically valid 2048-bit RSAPUBLICBLOB for metadata tests.
    header = struct.pack('<6I', 0x31415352, 2048, 3, 256, 0, 0)
    return (header + b'\x01\x00\x01' + b'\x02' * 256).hex()


def publisher(pin, public_key, official=None):
    data = {'formatVersion': 1, 'id': pin, 'name': 'Store', 'publicKey': public_key}
    if official is not None:
        data['official'] = official
    return data


def extension(pin, ext_id='example.demo', package_url=None, signature_url=None):
    return {
        'formatVersion': 1,
        'id': ext_id,
        'publisher': pin,
        'name': {'zh': '演示', 'en': 'Demo'},
        'summary': {'zh': '演示', 'en': 'Demo'},
        'description': {'zh': '演示扩展', 'en': 'Demo extension'},
        'category': 'tools',
        'icon': {'glyph': 'puzzle', 'color': '#112233'},
        'license': 'MIT',
        'versions': [{
            'version': '1.0.0',
            'released': '2026-12-21',
            'minPulse': '1.0.62',
            'sdkPreview': 3,
            'manifestSha256': 'a' * 64,
            'resources': [],
            'package': {
                'url': package_url or 'https://store.example.com/extensions/demo-1.0.0.pulse-ext',
                'size': 10,
                'sha256': 'b' * 64,
            },
            'signature': {
                'url': signature_url or 'https://store.example.com/extensions/demo-1.0.0.pulse-ext.sig.json',
                'size': 10,
                'sha256': 'c' * 64,
            },
            'notes': {'zh': '演示', 'en': 'Demo'},
        }],
    }


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='pulse-catalog-test-')
        self.root = Path(self._tmp.name)
        self._old_root = catalog.ROOT
        catalog.ROOT = self.root
        (self.root / 'publishers').mkdir()
        (self.root / 'extensions').mkdir()

    def tearDown(self):
        catalog.ROOT = self._old_root
        self._tmp.cleanup()

    def write_tree(self, pin, public_key, official=False, ext=None):
        (self.root / 'publishers' / (pin + '.json')).write_text(
            json.dumps(publisher(pin, public_key, official)), encoding='utf-8')
        ext = ext or extension(pin)
        folder = self.root / 'extensions' / ext['id']
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'extension.json').write_text(json.dumps(ext), encoding='utf-8')

    def test_https_asset_url_rules(self):
        for url in (
            'https://store.example.com/pulse-extensions/demo-1.0.0.pulse-ext',
            'https://github.com/owner/repo/releases/download/v1/demo-1.0.0.pulse-ext',
            'https://cdn.example.com/a/b/c.sig.json',
        ):
            self.assertTrue(catalog.valid_asset_url(url, '.sig.json' if url.endswith('.sig.json') else '.pulse-ext'), url)
        for url in (
            'http://store.example.com/a.pulse-ext',
            'https://store.example.com/a.pulse-ext?x=1',
            'https://store.example.com/a.pulse-ext#fragment',
            'https://user:pass@store.example.com/a.pulse-ext',
            'https://store.example.com/a.pulse-ext\n',
            'https://store.example.com/../a.pulse-ext',
            'https://store.example.com/a.zip',
            'https://localhost/a.pulse-ext',
            'https://127.0.0.1/a.pulse-ext',
        ):
            self.assertFalse(catalog.valid_asset_url(url, '.pulse-ext'), url)

    def test_custom_https_assets_and_non_official_publisher(self):
        public_key = fake_public_key()
        pin = pulse_sign.fingerprint(pulse_sign.hex_bytes(public_key))
        self.write_tree(pin, public_key, official=False)
        publishers = catalog.load_publishers()
        self.assertFalse(publishers[pin].get('official', False))
        extensions = catalog.load_extensions(publishers)
        self.assertEqual(extensions[0]['id'], 'example.demo')
        self.assertEqual(extensions[0]['versions'][0]['package']['url'],
                         'https://store.example.com/extensions/demo-1.0.0.pulse-ext')
        index = catalog.build_index(publishers, extensions)
        self.assertEqual(index['publishers'][0]['official'], False)
        self.assertEqual(index['extensions'][0]['id'], 'example.demo')

    def test_invalid_asset_url_and_official_type_rejected(self):
        public_key = fake_public_key()
        pin = pulse_sign.fingerprint(pulse_sign.hex_bytes(public_key))
        self.write_tree(pin, public_key, official=False, ext=extension(
            pin, package_url='https://store.example.com/demo.pulse-ext?token=x'))
        with self.assertRaises(catalog.CatalogError):
            catalog.load_extensions(catalog.load_publishers())
        (self.root / 'publishers' / (pin + '.json')).write_text(
            json.dumps(publisher(pin, public_key, official='yes')), encoding='utf-8')
        with self.assertRaises(catalog.CatalogError):
            catalog.load_publishers()

    def test_sdk_preview_zero_and_bounds(self):
        public_key = fake_public_key()
        pin = pulse_sign.fingerprint(pulse_sign.hex_bytes(public_key))
        ext = extension(pin)
        ext['versions'][0]['sdkPreview'] = 0
        self.write_tree(pin, public_key, official=False, ext=ext)
        extensions = catalog.load_extensions(catalog.load_publishers())
        self.assertEqual(extensions[0]['versions'][0]['sdkPreview'], 0)
        for invalid in (100, -1, True):
            ext['versions'][0]['sdkPreview'] = invalid
            folder = self.root / 'extensions' / ext['id'] / 'extension.json'
            folder.write_text(json.dumps(ext), encoding='utf-8')
            with self.assertRaises(catalog.CatalogError):
                catalog.load_extensions(catalog.load_publishers())

    def test_build_catalog_sequence_and_expires(self):
        public_key = fake_public_key()
        pin = pulse_sign.fingerprint(pulse_sign.hex_bytes(public_key))
        self.write_tree(pin, public_key, official=False)
        output = self.root / 'out'
        code = catalog.main(['build', '--output', str(output), '--generated', '2026-12-21T00:00:00Z',
                             '--expires-days', '30', '--sequence', '5'])
        self.assertEqual(code, 0)
        index = json.loads((output / 'index.json').read_text(encoding='utf-8'))
        self.assertEqual(index['generated'], '2026-12-21T00:00:00Z')
        self.assertEqual(index['expires'], '2027-01-20T00:00:00Z')
        self.assertEqual(index['sequence'], 5)
        next_output = self.root / 'next'
        code = catalog.main(['build', '--output', str(next_output), '--generated', '2026-12-21T01:00:00Z',
                             '--previous-index', str(output / 'index.json'), '--expires-days', '1'])
        self.assertEqual(code, 0)
        next_index = json.loads((next_output / 'index.json').read_text(encoding='utf-8'))
        self.assertEqual(next_index['sequence'], 6)
        self.assertEqual(next_index['expires'], '2026-12-22T01:00:00Z')
        bad_output = self.root / 'bad'
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = catalog.main(['build', '--output', str(bad_output),
                                 '--previous-index', str(output / 'index.json'), '--sequence', '5'])
        self.assertEqual(code, 1)
        self.assertFalse((bad_output / 'index.json').exists())
        self.assertIn('sequence', stderr.getvalue())

    @unittest.skipUnless(os.name == 'nt', 'Windows CNG is required for catalog signing')
    def test_publish_writes_signed_catalog_without_github_upload(self):
        keys = self.root / 'keys'
        info = pulse_sign.keygen(keys, 2048)
        self.write_tree(info['publisher'], info['publicKey'], official=False)
        output = self.root / 'dist' / 'store'
        with mock.patch.object(catalog, 'check_download', lambda *args: None):
            code = catalog.main(['publish', '--private-key', info['private'], '--output', str(output)])
            self.assertEqual(code, 0)
            self.assertTrue((output / 'index.json').is_file())
            self.assertTrue((output / 'index.sig.json').is_file())
            index = (output / 'index.json').read_bytes()
            signature = json.loads((output / 'index.sig.json').read_text(encoding='utf-8'))
            pulse_sign.verify(pulse_sign.CATALOG_PREFIX, index, signature,
                              pulse_sign.hex_bytes(info['publicKey']))
            self.assertEqual(signature['publisher'], info['publisher'])
            dry_output = self.root / 'dist' / 'dry'
            self.assertEqual(catalog.main(['publish', '--private-key', info['private'],
                                           '--dry-run', '--output', str(dry_output)]), 0)
            self.assertFalse(dry_output.exists())
            missing_output = self.root / 'dist' / 'missing'
            self.assertEqual(catalog.main(['publish', '--private-key', info['private']]), 1)
            self.assertFalse(missing_output.exists())

        other_keys = self.root / 'other-keys'
        other = pulse_sign.keygen(other_keys, 2048)
        stderr = io.StringIO()
        with mock.patch.object(catalog, 'check_download', lambda *args: None), \
                contextlib.redirect_stderr(stderr):
            self.assertEqual(catalog.main(['publish', '--private-key', other['private'],
                                           '--output', str(self.root / 'dist' / 'rogue')]), 1)
        self.assertIn('not a declared publisher', stderr.getvalue())
        self.assertFalse((self.root / 'dist' / 'rogue').exists())


if __name__ == '__main__':
    unittest.main()

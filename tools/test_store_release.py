import hashlib
import io
import json
import os
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import catalog
import pulse_sign
import store_release
import visual_package


def fake_public_key():
    header = struct.pack('<6I', 0x31415352, 2048, 3, 256, 0, 0)
    return (header + b'\x01\x00\x01' + b'\x02' * 256).hex()


def fake_signature(pin):
    return {'formatVersion': 1, 'algorithm': 'RSA-PKCS1-SHA256', 'publisher': pin, 'signature': '00' * 256}


def layout_manifest(ext_id='example.simple'):
    return {
        'apiVersion': 1,
        'id': ext_id,
        'name': 'Example',
        'showcase': {'version': '1.0.0'},
        'contributes': {
            'layouts': [{'id': 'simple', 'name': 'Simple', 'profile': {'pulseUiProfile': 1}}],
        },
    }


def visual_manifest(ext_id='example.theme'):
    return {
        'apiVersion': 1,
        'id': ext_id,
        'name': 'Theme',
        'showcase': {'version': '2.0.0', 'icon': 'sample'},
        'contributes': {
            'themes': [{'id': 'sample', 'name': 'Sample', 'base': 'dark', 'wallpaper': 'wall/sample.jpg'}],
            'iconThemes': [{'id': 'sample-icons', 'name': 'Sample icons', 'defaultFolder': 'icons/folder.svg'}],
        },
    }


def fake_pe64():
    return b'MZ' + b'\x00' * 0x3a + (0x40).to_bytes(4, 'little') + b'PE\x00\x00' + (0x8664).to_bytes(2, 'little') + b'\x00' * 64


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


class StoreReleaseTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='pulse-store-release-')
        self.root = Path(self._tmp.name)
        self.pin = pulse_sign.fingerprint(pulse_sign.hex_bytes(fake_public_key()))
        self.key = b'private-key-bytes'
        self.sign = lambda prefix, data, key: fake_signature(self.pin)
        self.base = 'https://store.example.com'

    def tearDown(self):
        self._tmp.cleanup()

    def read_package(self, result):
        archive_path = Path(result['archive'])
        with zipfile.ZipFile(archive_path) as archive:
            return archive, {name: archive.read(name) for name in archive.namelist()}

    def test_build_layout_package_is_reproducible(self):
        source = self.root / 'sources' / 'demo'
        write_json(source / 'manifest.json', layout_manifest())
        first = store_release.build_package(
            source_dir=source, manifest_path=source / 'manifest.json', private_key=self.key,
            base_url=self.base + '/', output_dir=self.root / 'out1', signer=self.sign,
            notes={'zh': '初版', 'en': 'First release'})
        second = store_release.build_package(
            source_dir=source, manifest_path=source / 'manifest.json', private_key=self.key,
            base_url=self.base, output_dir=self.root / 'out2', signer=self.sign,
            notes={'zh': '初版', 'en': 'First release'})
        self.assertEqual(first['id'], 'example.simple')
        self.assertEqual(first['version'], '1.0.0')
        self.assertEqual(first['publisher'], self.pin)
        self.assertEqual(Path(first['archive']).read_bytes(), Path(second['archive']).read_bytes())
        archive, members = self.read_package(first)
        manifest = json.loads(members['manifest.json'])
        metadata = json.loads(members['package.json'])
        self.assertEqual(set(members), {'manifest.json', 'package.json'})
        self.assertEqual(manifest['showcase']['version'], '1.0.0')
        self.assertEqual(metadata['formatVersion'], 1)
        self.assertEqual(metadata['manifestSha256'], hashlib.sha256(members['manifest.json']).hexdigest())
        entry = json.loads(Path(first['output'], 'release-entry.json').read_text(encoding='utf-8'))
        self.assertEqual(entry['version'], '1.0.0')
        self.assertEqual(entry['resources'], [])
        self.assertEqual(entry['package']['url'],
                         self.base + '/example.simple/1.0.0/example.simple-1.0.0.pulse-ext')
        self.assertEqual(entry['package']['size'], Path(first['archive']).stat().st_size)
        self.assertEqual(entry['package']['sha256'], hashlib.sha256(Path(first['archive']).read_bytes()).hexdigest())
        self.assertEqual(entry['signature']['url'],
                         self.base + '/example.simple/1.0.0/example.simple-1.0.0.pulse-ext.sig.json')
        self.assertTrue(Path(first['output'], 'example.simple-1.0.0.pulse-ext.sha256').is_file())

    def test_build_visual_package_and_non_official_catalog_check(self):
        source = self.root / 'sources' / 'theme'
        write_json(source / 'manifest.json', visual_manifest())
        (source / 'icons').mkdir(parents=True)
        (source / 'wall').mkdir(parents=True)
        (source / 'icons' / 'folder.svg').write_bytes(
            b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="M2 2L4 4" stroke="#123456"/></svg>')
        (source / 'wall' / 'sample.jpg').write_bytes(b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\xff\xd9')
        result = store_release.build_package(
            source_dir=source, manifest_path=source / 'manifest.json', private_key=self.key,
            base_url=self.base, output_dir=self.root / 'out', signer=self.sign)
        archive, members = self.read_package(result)
        metadata = json.loads(members['package.json'])
        self.assertEqual(metadata['formatVersion'], 3)
        self.assertEqual([item['path'] for item in metadata['assets']], ['icons/folder.svg', 'wall/sample.jpg'])
        with zipfile.ZipFile(Path(result['archive'])) as reopened:
            visual_package.verify(reopened, members['manifest.json'])
        entry = result['entry']
        publishers = {self.pin: {'id': self.pin, 'name': 'Store', 'publicKey': fake_public_key(), 'official': False}}
        payloads = {entry['package']['url']: Path(result['archive']).read_bytes(),
                    entry['signature']['url']: Path(result['signature']).read_bytes()}
        with mock.patch.object(catalog, 'fetch', lambda url, limit: payloads[url]), \
                mock.patch.object(pulse_sign, 'verify', lambda prefix, data, signature, public: None):
            catalog.check_download({'id': 'example.theme', 'publisher': self.pin}, entry, publishers)

    def test_build_native_package_with_library(self):
        source = self.root / 'sources' / 'native'
        manifest = {
            'apiVersion': 1, 'id': 'example.native', 'name': 'Native',
            'resources': ['settings.own'], 'contributes': {},
            'showcase': {'version': '1.2.3'},
        }
        write_json(source / 'manifest.json', manifest)
        native_dir = self.root / 'build'
        native_dir.mkdir()
        library = native_dir / 'plugin.dll'
        library.write_bytes(fake_pe64())
        sidecar = native_dir / 'helper.dat'
        sidecar.write_bytes(b'helper')
        result = store_release.build_package(
            source_dir=source, manifest_path=source / 'manifest.json', private_key=self.key,
            base_url=self.base, output_dir=self.root / 'out', library_path=library,
            extra_files=[sidecar], signer=self.sign)
        _, members = self.read_package(result)
        manifest_bytes = members['manifest.json']
        manifest = json.loads(manifest_bytes)
        metadata = json.loads(members['package.json'])
        self.assertEqual(metadata['formatVersion'], 2)
        self.assertEqual(manifest['native']['library'], 'plugin.dll')
        self.assertEqual(manifest['native']['sha256'], hashlib.sha256(fake_pe64()).hexdigest())
        self.assertEqual(manifest['native']['files'][0]['path'], 'helper.dat')
        self.assertEqual(metadata['manifestSha256'], hashlib.sha256(manifest_bytes).hexdigest())
        self.assertEqual(set(members), {'manifest.json', 'package.json', 'plugin.dll', 'helper.dat'})
        self.assertEqual(result['entry']['resources'], ['settings.own'])

    def test_reject_manifest_version_mismatch_and_bad_visual_package(self):
        source = self.root / 'sources' / 'bad'
        write_json(source / 'manifest.json', layout_manifest())
        with self.assertRaises(store_release.ReleaseError):
            store_release.build_package(
                source_dir=source, manifest_path=source / 'manifest.json', version='2.0.0',
                private_key=self.key, base_url=self.base, output_dir=self.root / 'out', signer=self.sign)
        manifest = layout_manifest('example.commands')
        manifest['contributes'] = {'commands': [{'id': 'run', 'title': 'Run', 'kinds': ['files'], 'minSelection': 1, 'maxSelection': 1}]}
        write_json(source / 'manifest.json', manifest)
        with self.assertRaises(store_release.ReleaseError):
            store_release.build_package(
                source_dir=source, manifest_path=source / 'manifest.json', private_key=self.key,
                base_url=self.base, output_dir=self.root / 'out', signer=self.sign)

    def test_build_archive_resign_keeps_package_bytes(self):
        source = self.root / 'sources' / 'demo'
        write_json(source / 'manifest.json', layout_manifest())
        first = store_release.build_package(
            source_dir=source, manifest_path=source / 'manifest.json', private_key=self.key,
            base_url=self.base, output_dir=self.root / 'out1', signer=self.sign)
        second = store_release.build_package(
            archive_path=first['archive'], private_key=self.key, base_url=self.base,
            output_dir=self.root / 'out2', signer=self.sign)
        self.assertEqual(Path(first['archive']).read_bytes(), Path(second['archive']).read_bytes())
        self.assertEqual(second['entry']['package']['sha256'], first['entry']['package']['sha256'])

    @unittest.skipUnless(os.name == 'nt', 'Windows CNG is required for publisher key derivation')
    def test_sync_sources_with_real_publisher_key(self):
        info = pulse_sign.keygen(self.root / 'keys', 2048)
        write_json(self.root / 'publishers' / (info['publisher'] + '.json'), {
            'formatVersion': 1, 'id': info['publisher'], 'name': 'Store', 'publicKey': info['publicKey'],
            'official': False,
        })
        write_json(self.root / 'sources' / 'demo' / 'manifest.json', layout_manifest('example.real'))
        write_json(self.root / 'extensions' / 'example.real' / 'extension.json', {
            'formatVersion': 1, 'id': 'example.real', 'publisher': info['publisher'],
            'name': {'zh': '示例', 'en': 'Example'},
            'summary': {'zh': '示例', 'en': 'Example'},
            'description': {'zh': '示例', 'en': 'Example'},
            'category': 'tools', 'icon': {'glyph': 'puzzle', 'color': '#112233'},
            'license': 'MIT',
            'versions': [{
                'version': '1.0.0', 'released': '2026-12-21', 'minPulse': '1.0.65', 'sdkPreview': 0,
                'manifestSha256': '0' * 64, 'resources': [], 'notes': {'zh': '初版', 'en': 'First'},
                'package': {'url': 'https://old.example.com/old.pulse-ext', 'size': 1, 'sha256': '0' * 64},
                'signature': {'url': 'https://old.example.com/old.pulse-ext.sig.json', 'size': 1, 'sha256': '0' * 64},
            }],
        })
        built = store_release.sync_sources(
            root=self.root, publisher_key=Path(info['private']).read_bytes(), base_url=self.base,
            output_root=self.root / 'dist' / 'packages')
        self.assertEqual(built[0]['id'], 'example.real')
        archive = Path(built[0]['archive'])
        signature = json.loads(Path(built[0]['signature']).read_text(encoding='utf-8'))
        self.assertEqual(signature['publisher'], info['publisher'])
        with zipfile.ZipFile(archive) as package:
            manifest_bytes = package.read('manifest.json')
        pulse_sign.verify(pulse_sign.MANIFEST_PREFIX, manifest_bytes, signature,
                          pulse_sign.hex_bytes(info['publicKey']))
        wrong = pulse_sign.keygen(self.root / 'other-keys', 2048)
        write_json(self.root / 'publishers' / (info['publisher'] + '.json'), {
            'formatVersion': 1, 'id': info['publisher'], 'name': 'Store', 'publicKey': wrong['publicKey'],
        })
        with self.assertRaises(store_release.ReleaseError):
            store_release.sync_sources(
                root=self.root, publisher_key=Path(info['private']).read_bytes(), base_url=self.base,
                output_root=self.root / 'dist' / 'wrong')

    def test_sync_sources_uses_library_map_from_build(self):
        write_json(self.root / 'publishers' / (self.pin + '.json'), {
            'formatVersion': 1, 'id': self.pin, 'name': 'Store', 'publicKey': fake_public_key(),
        })
        manifest = {
            'apiVersion': 1, 'id': 'example.native', 'name': 'Native',
            'resources': ['settings.own'], 'contributes': {},
            'showcase': {'version': '1.0.0'},
        }
        write_json(self.root / 'sources' / 'native' / 'manifest.json', manifest)
        (self.root / 'sources' / 'native' / 'CMakeLists.txt').write_text('project(native)\n', encoding='utf-8')
        write_json(self.root / 'extensions' / 'example.native' / 'extension.json', {
            'formatVersion': 1, 'id': 'example.native', 'publisher': self.pin,
            'name': {'zh': '示例', 'en': 'Example'},
            'summary': {'zh': '示例', 'en': 'Example'},
            'description': {'zh': '示例', 'en': 'Example'},
            'category': 'tools', 'icon': {'glyph': 'puzzle', 'color': '#112233'},
            'license': 'MIT',
            'versions': [{
                'version': '1.0.0', 'released': '2026-12-21', 'minPulse': '1.0.65', 'sdkPreview': 0,
                'manifestSha256': '0' * 64, 'resources': ['settings.own'], 'notes': {'zh': '初版', 'en': 'First'},
                'package': {'url': 'https://old.example.com/old.pulse-ext', 'size': 1, 'sha256': '0' * 64},
                'signature': {'url': 'https://old.example.com/old.pulse-ext.sig.json', 'size': 1, 'sha256': '0' * 64},
            }],
        })
        libraries_path = self.root / 'dist' / 'source-builds' / 'libraries.json'
        built_dll = self.root / 'dist' / 'source-builds' / 'native' / 'pulse_native.dll'
        built_dll.parent.mkdir(parents=True, exist_ok=True)
        built_dll.write_bytes(fake_pe64())
        write_json(libraries_path, {'example.native': {'library': 'native/pulse_native.dll', 'files': []}})
        libraries = store_release.load_library_map(libraries_path)
        self.assertEqual(libraries['example.native']['library'], built_dll.resolve())
        built = store_release.sync_sources(
            root=self.root, publisher_key=self.key, base_url=self.base,
            output_root=self.root / 'dist' / 'packages', identity=(self.pin, None),
            signer=self.sign, libraries=libraries)
        self.assertEqual(built[0]['id'], 'example.native')
        _, members = self.read_package(built[0])
        self.assertIn('pulse_native.dll', members)
        updated = json.loads((self.root / 'extensions' / 'example.native' / 'extension.json').read_text(encoding='utf-8'))
        self.assertEqual(updated['versions'][0]['manifestSha256'], built[0]['entry']['manifestSha256'])
        self.assertEqual(updated['versions'][0]['resources'], ['settings.own'])

    def test_sync_sources_from_pulse_repository_allows_version_stamp(self):
        write_json(self.root / 'publishers' / (self.pin + '.json'), {
            'formatVersion': 1, 'id': self.pin, 'name': 'Store', 'publicKey': fake_public_key(),
            'official': True,
        })
        pulse = self.root / 'pulse'
        manifest = {
            'apiVersion': 1, 'id': 'pulse.7zip', 'name': '7-Zip',
            'resources': ['settings.own'], 'contributes': {},
            'showcase': {'version': '1.1.7'},
        }
        write_json(pulse / 'extensions' / '7zip' / 'manifest.json', manifest)
        write_json(self.root / 'extensions' / 'pulse.7zip' / 'extension.json', {
            'formatVersion': 1, 'id': 'pulse.7zip', 'publisher': self.pin,
            'name': {'zh': '7-Zip', 'en': '7-Zip'},
            'summary': {'zh': '压缩', 'en': 'Archives'},
            'description': {'zh': '压缩', 'en': 'Archives'},
            'category': 'tools', 'icon': {'glyph': 'archive', 'color': '#A16207'},
            'license': 'LGPL-2.1-or-later',
            'versions': [{
                'version': '1.1.11', 'released': '2026-12-21', 'minPulse': '1.0.65', 'sdkPreview': 0,
                'manifestSha256': '0' * 64, 'resources': ['settings.own'], 'notes': {'zh': '更新', 'en': 'Update'},
                'package': {'url': 'https://old.example.com/old.pulse-ext', 'size': 1, 'sha256': '0' * 64},
                'signature': {'url': 'https://old.example.com/old.pulse-ext.sig.json', 'size': 1, 'sha256': '0' * 64},
            }],
        })
        libraries_path = self.root / 'dist' / 'source-builds' / 'libraries.json'
        built_dll = self.root / 'dist' / 'source-builds' / 'pulse' / '7zip' / 'pulse_7zip.dll'
        built_dll.parent.mkdir(parents=True, exist_ok=True)
        built_dll.write_bytes(fake_pe64())
        write_json(libraries_path, {'pulse.7zip': {'library': 'pulse/7zip/pulse_7zip.dll', 'files': []}})
        libraries = store_release.load_library_map(libraries_path)
        built = store_release.sync_sources(
            root=self.root, publisher_key=self.key, base_url=self.base,
            output_root=self.root / 'dist' / 'packages', identity=(self.pin, None),
            signer=self.sign, libraries=libraries, pulse_root=pulse)
        self.assertEqual(built[0]['id'], 'pulse.7zip')
        self.assertEqual(built[0]['version'], '1.1.11')
        with zipfile.ZipFile(built[0]['archive']) as package:
            package_manifest = json.loads(package.read('manifest.json'))
        self.assertEqual(package_manifest['showcase']['version'], '1.1.11')
        updated = json.loads((self.root / 'extensions' / 'pulse.7zip' / 'extension.json').read_text(encoding='utf-8'))
        self.assertEqual(updated['versions'][0]['version'], '1.1.11')
        self.assertEqual(updated['versions'][0]['package']['url'],
                         self.base + '/pulse.7zip/1.1.11/pulse.7zip-1.1.11.pulse-ext')

    def test_load_library_map_rejects_missing_and_invalid_entries(self):
        libraries_path = self.root / 'libraries.json'
        write_json(libraries_path, {'example.native': {'library': 'missing.dll', 'files': []}})
        with self.assertRaises(store_release.ReleaseError):
            store_release.load_library_map(libraries_path)
        write_json(libraries_path, {'Bad Id': {'library': 'x.dll'}})
        with self.assertRaises(store_release.ReleaseError):
            store_release.load_library_map(libraries_path)

    def test_sync_sources_updates_matching_publisher_only(self):
        other_pin = 'f' * 64
        write_json(self.root / 'publishers' / (self.pin + '.json'), {
            'formatVersion': 1, 'id': self.pin, 'name': 'Store', 'publicKey': fake_public_key(),
        })
        write_json(self.root / 'publishers' / (other_pin + '.json'), {
            'formatVersion': 1, 'id': other_pin, 'name': 'Other', 'publicKey': fake_public_key(),
        })
        write_json(self.root / 'sources' / 'demo' / 'manifest.json', layout_manifest())
        write_json(self.root / 'extensions' / 'example.simple' / 'extension.json', {
            'formatVersion': 1, 'id': 'example.simple', 'publisher': self.pin,
            'name': {'zh': '示例', 'en': 'Example'},
            'summary': {'zh': '示例', 'en': 'Example'},
            'description': {'zh': '示例', 'en': 'Example'},
            'category': 'tools', 'icon': {'glyph': 'puzzle', 'color': '#112233'},
            'license': 'MIT',
            'versions': [{
                'version': '1.0.0', 'released': '2026-12-21', 'minPulse': '1.0.65', 'sdkPreview': 0,
                'manifestSha256': '0' * 64, 'resources': [], 'notes': {'zh': '初版', 'en': 'First'},
                'package': {'url': 'https://old.example.com/old.pulse-ext', 'size': 1, 'sha256': '0' * 64},
                'signature': {'url': 'https://old.example.com/old.pulse-ext.sig.json', 'size': 1, 'sha256': '0' * 64},
            }],
        })
        write_json(self.root / 'sources' / 'other' / 'manifest.json', layout_manifest('example.other'))
        write_json(self.root / 'extensions' / 'example.other' / 'extension.json', {
            'formatVersion': 1, 'id': 'example.other', 'publisher': other_pin,
            'name': {'zh': '其他', 'en': 'Other'},
            'summary': {'zh': '其他', 'en': 'Other'},
            'description': {'zh': '其他', 'en': 'Other'},
            'category': 'tools', 'icon': {'glyph': 'puzzle', 'color': '#112233'},
            'license': 'MIT',
            'versions': [{
                'version': '1.0.0', 'released': '2026-12-21', 'minPulse': '1.0.65', 'sdkPreview': 0,
                'manifestSha256': '0' * 64, 'resources': [], 'notes': {'zh': '其他', 'en': 'Other'},
                'package': {'url': 'https://old.example.com/other.pulse-ext', 'size': 1, 'sha256': '0' * 64},
                'signature': {'url': 'https://old.example.com/other.pulse-ext.sig.json', 'size': 1, 'sha256': '0' * 64},
            }],
        })
        built = store_release.sync_sources(
            root=self.root, publisher_key=self.key, base_url=self.base,
            output_root=self.root / 'dist' / 'packages', identity=(self.pin, None), signer=self.sign)
        self.assertEqual([(item['id'], item['version']) for item in built], [('example.simple', '1.0.0')])
        updated = json.loads((self.root / 'extensions' / 'example.simple' / 'extension.json').read_text(encoding='utf-8'))
        release = updated['versions'][0]
        self.assertEqual(release['package']['url'],
                         self.base + '/example.simple/1.0.0/example.simple-1.0.0.pulse-ext')
        self.assertEqual(release['package']['size'],
                         (self.root / 'dist' / 'packages' / 'example.simple' / '1.0.0' / 'example.simple-1.0.0.pulse-ext').stat().st_size)
        self.assertEqual(release['manifestSha256'], built[0]['entry']['manifestSha256'])
        self.assertEqual(release['package']['sha256'], built[0]['entry']['package']['sha256'])
        self.assertEqual(release['notes'], {'zh': '初版', 'en': 'First'})
        other = json.loads((self.root / 'extensions' / 'example.other' / 'extension.json').read_text(encoding='utf-8'))
        self.assertEqual(other['versions'][0]['package']['url'], 'https://old.example.com/other.pulse-ext')
        self.assertFalse((self.root / 'dist' / 'packages' / 'example.other').exists())
        with self.assertRaises(store_release.ReleaseError):
            store_release.sync_sources(
                root=self.root, publisher_key=self.key, base_url=self.base,
                output_root=self.root / 'dist' / 'other', only=['example.other'],
                identity=(self.pin, None), signer=self.sign)
        other_pin_source = self.root / 'publishers' / (other_pin + '.json')
        other_pin_source.unlink()
        with self.assertRaises(store_release.ReleaseError):
            store_release.sync_sources(
                root=self.root, publisher_key=self.key, base_url=self.base,
                output_root=self.root / 'dist' / 'missing',
                identity=(other_pin, None), signer=self.sign)


if __name__ == '__main__':
    unittest.main()

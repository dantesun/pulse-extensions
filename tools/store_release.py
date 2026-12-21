"""Build, sign and stage versioned extension packages for a self-hosted store.

  python tools/store_release.py build --manifest sources/demo/manifest.json \
      --version 1.0.0 --private-key tools/publisher.private.blob \
      --base-url https://store.example.com --output dist/packages/demo/1.0.0
  python tools/store_release.py build --archive dist/inbox/demo-1.0.0.pulse-ext \
      --private-key tools/publisher.private.blob --base-url https://store.example.com \
      --output dist/packages/demo/1.0.0
  python tools/store_release.py sync --publisher-key tools/publisher.private.blob \
      --base-url https://store.example.com --output dist/packages

`build` writes a `.pulse-ext`, its detached `.sig.json`, `.sha256` and a
`release-entry.json` using the versioned layout
`<extension-id>/<version>/<extension-id>-<version>.pulse-ext`.
`sync` scans `sources/**/manifest.json`, builds packages for extensions whose
`extensions/<id>/extension.json` publisher matches the supplied private key,
and updates the newest catalog release entry in the workspace with the exact
package URLs, sizes and hashes.
"""
import argparse
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import catalog  # noqa: E402
import pulse_sign  # noqa: E402
import visual_package  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MAX_LIBRARY = 64 * 1024 * 1024
MAX_PACKAGE = catalog.MAX_PACKAGE
ID = catalog.ID
VERSION = catalog.VERSION
PULSE_VERSION = catalog.PULSE_VERSION
DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
SAFE_FLAT = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,123}$')
ALLOWED_ARCHIVE_MEMBERS = {'manifest.json', 'package.json'}


class ReleaseError(ValueError):
    pass


def fail(message):
    raise ReleaseError(message)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_strict_json(path, limit=262144):
    try:
        raw = Path(path).read_bytes()
    except OSError as error:
        fail('cannot read %s: %s' % (path, error))
    if len(raw) > limit:
        fail('%s exceeds %d bytes' % (path, limit))

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                fail('%s has duplicate field %r' % (path, key))
            result[key] = value
        return result

    try:
        return json.loads(raw.decode('utf-8'), object_pairs_hook=pairs)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        fail('%s is not valid UTF-8 JSON: %s' % (path, error))


def serialize(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def valid_semver(value):
    return isinstance(value, str) and VERSION.fullmatch(value) is not None


def validate_pe64(raw, name):
    if len(raw) < 0x40 or raw[:2] != b'MZ':
        fail('%s is not a PE image' % name)
    offset = int.from_bytes(raw[0x3c:0x40], 'little')
    if offset + 6 > len(raw) or raw[offset:offset + 4] != b'PE\0\0':
        fail('%s has no PE header' % name)
    if int.from_bytes(raw[offset + 4:offset + 6], 'little') != 0x8664:
        fail('%s must be an x64 PE image' % name)


def read_native_file(source_dir, name):
    if not isinstance(name, str) or not SAFE_FLAT.fullmatch(name) or '/' in name or '\\' in name:
        fail('native member must be a flat safe file name: %r' % (name,))
    path = Path(source_dir) / name
    if not path.is_file():
        fail('native member %s was not found in %s' % (name, source_dir))
    data = path.read_bytes()
    if not data:
        fail('native member %s is empty' % name)
    if len(data) > MAX_LIBRARY:
        fail('native member %s exceeds 64 MiB' % name)
    return data


def native_from_manifest(manifest, source_dir):
    native = manifest.get('native')
    if native is None:
        return None, {}
    if not isinstance(native, dict):
        fail('manifest native must be an object')
    if set(native) - {'version', 'architecture', 'library', 'sha256', 'files'} or not {'version', 'architecture', 'library', 'sha256'} <= set(native):
        fail('manifest native has missing or unknown fields')
    if native.get('version') != 1 or native.get('architecture') != 'windows-x64':
        fail('manifest native must be version 1 for windows-x64')
    library_name = native.get('library')
    if not isinstance(library_name, str) or not library_name.lower().endswith('.dll'):
        fail('manifest native library must be a .dll file name')
    members = {}
    library_bytes = read_native_file(source_dir, library_name)
    validate_pe64(library_bytes, library_name)
    if sha256(library_bytes) != native.get('sha256'):
        fail('manifest native library sha256 does not match %s' % library_name)
    members[library_name] = library_bytes
    names = {library_name.lower()}
    files = native.get('files', [])
    if not isinstance(files, list) or len(files) > 63:
        fail('manifest native files must be a list of at most 63 items')
    for item in files:
        if not isinstance(item, dict) or set(item) != {'path', 'sha256'}:
            fail('manifest native file entry must contain path and sha256')
        name = item.get('path')
        if not isinstance(name, str) or name.lower() in names:
            fail('manifest native file names must be unique: %r' % (name,))
        data = read_native_file(source_dir, name)
        if sha256(data) != item.get('sha256'):
            fail('manifest native file sha256 does not match %s' % name)
        names.add(name.lower())
        members[name] = data
    return native, members


def native_from_options(library_path, extra_files, source_dir):
    if library_path is None:
        if extra_files:
            fail('--file requires --library')
        return None, {}
    library_path = Path(library_path).resolve()
    name = library_path.name
    if not name.lower().endswith('.dll'):
        fail('--library must name a .dll file')
    data = library_path.read_bytes()
    if not data:
        fail('--library is empty')
    if len(data) > MAX_LIBRARY:
        fail('--library exceeds 64 MiB')
    validate_pe64(data, name)
    members = {name: data}
    names = {name.lower()}
    declaration = {'version': 1, 'architecture': 'windows-x64', 'library': name, 'sha256': sha256(data)}
    if extra_files:
        declaration['files'] = []
        for item in extra_files:
            path = Path(item).resolve()
            member = path.name
            if not SAFE_FLAT.fullmatch(member) or member.lower() in names:
                fail('duplicate or invalid native sidecar file name: %s' % member)
            content = path.read_bytes()
            if not content or len(content) > MAX_LIBRARY:
                fail('native sidecar %s must be between 1 byte and 64 MiB' % member)
            names.add(member.lower())
            members[member] = content
            declaration['files'].append({'path': member, 'sha256': sha256(content)})
    return declaration, members


def collect_visual_assets(manifest, source_dir):
    contributes = manifest.get('contributes')
    if not isinstance(contributes, dict):
        return {}
    icon_themes = contributes.get('iconThemes') or []
    themes = contributes.get('themes') or []
    if not isinstance(icon_themes, list) or not isinstance(themes, list):
        fail('manifest contributes.iconThemes and contributes.themes must be lists')
    try:
        icons = visual_package._collect_icons(icon_themes)
        wallpapers = visual_package._collect_wallpapers(themes)
    except (TypeError, ValueError, AttributeError, KeyError) as error:
        fail('invalid visual asset references: %s' % error)
    if icons & wallpapers:
        fail('overlapping icon and wallpaper asset paths')
    wanted = icons | wallpapers
    if not wanted:
        return {}
    root = Path(source_dir).resolve()
    assets = {}
    for name in sorted(wanted):
        target = (root / name).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            fail('visual asset escapes package source directory: %s' % name)
        if not target.is_file():
            fail('visual asset file was not found: %s' % name)
        data = target.read_bytes()
        limit = visual_package.MAX_ICON_BYTES if name in icons else visual_package.MAX_WALLPAPER_BYTES
        if not data or len(data) > limit:
            fail('visual asset %s exceeds its size limit' % name)
        assets[name] = data
    if sum(len(data) for data in assets.values()) > visual_package.MAX_TOTAL_VISUAL_BYTES:
        fail('visual assets exceed 64 MiB')
    return assets


def zip_member(name, data):
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o600 << 16
    return info, data


def package_bytes(manifest, source_dir, *, version, library_path=None, extra_files=(),
                  allow_version_override=False):
    """Return (manifest_bytes, archive_bytes, manifest_dict)."""
    if not isinstance(manifest, dict):
        fail('manifest must be a JSON object')
    if manifest.get('apiVersion') != 1:
        fail('manifest apiVersion must be 1')
    ext_id = manifest.get('id')
    if not isinstance(ext_id, str) or ID.fullmatch(ext_id) is None:
        fail('manifest id must be a dotted lowercase extension id')
    showcase = manifest.get('showcase')
    if showcase is None:
        manifest['showcase'] = {'version': version}
    elif not isinstance(showcase, dict):
        fail('manifest showcase must be an object')
    elif 'version' not in showcase:
        showcase['version'] = version
    elif showcase.get('version') != version:
        if not allow_version_override:
            fail('manifest showcase.version %r does not match release version %r' % (showcase.get('version'), version))
        showcase['version'] = version
    if library_path is not None and manifest.get('native') is not None:
        fail('manifest already declares native; omit --library')
    native, native_members = (native_from_manifest(manifest, source_dir) if manifest.get('native') is not None
                              else native_from_options(library_path, extra_files, source_dir))
    if native is not None and library_path is not None:
        manifest['native'] = native
    assets = collect_visual_assets(manifest, source_dir)
    if native is not None and assets:
        fail('native packages with external visual assets are not supported by the catalog validator')
    manifest_bytes = serialize(manifest)
    if len(manifest_bytes) > 65536:
        fail('manifest exceeds 64 KiB')
    manifest_sha = sha256(manifest_bytes)
    metadata = {
        'format': 'pulse-extension-local',
        'formatVersion': 2 if native is not None else (3 if assets else 1),
        'apiVersion': manifest['apiVersion'],
        'id': ext_id,
        'manifestSha256': manifest_sha,
    }
    if assets:
        metadata['assets'] = [{'path': name, 'sha256': sha256(data)} for name, data in sorted(assets.items())]
    if native is not None:
        metadata['native'] = {'library': native['library'], 'sha256': native['sha256']}
        if native.get('files'):
            metadata['native']['files'] = native['files']
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED, allowZip64=False) as archive:
        for name, data in (('manifest.json', manifest_bytes), ('package.json', serialize(metadata))):
            info, content = zip_member(name, data)
            archive.writestr(info, content)
        for name, data in native_members.items():
            info, content = zip_member(name, data)
            archive.writestr(info, content)
        for name, data in assets.items():
            info, content = zip_member(name, data)
            archive.writestr(info, content)
    archive_bytes = buffer.getvalue()
    if len(archive_bytes) > MAX_PACKAGE:
        fail('package exceeds the 256 MiB store limit')
    if native is None:
        try:
            with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
                visual_package.verify(archive, manifest_bytes)
        except (ValueError, KeyError, TypeError, visual_package.ET.ParseError, zipfile.BadZipFile) as error:
            fail('non-native packages must be valid declarative visual packages: %s' % error)
    return manifest_bytes, archive_bytes, manifest


def build_package(*, source_dir=None, manifest_path=None, archive_path=None, version=None, private_key,
                  base_url, output_dir, released=None, min_pulse='1.0.65', sdk_preview=0,
                  notes=None, library_path=None, extra_files=(), signer=None,
                  allow_version_override=False):
    base = base_url.rstrip('/') if isinstance(base_url, str) else ''
    if not base or not catalog.valid_https_url(base):
        fail('base URL must be a valid https URL without query or fragment')
    if not isinstance(private_key, (bytes, bytearray)) or not private_key:
        fail('publisher private key is empty')
    stamp_date = released or datetime.now(timezone.utc).strftime('%Y-%m-%d')
    if not isinstance(stamp_date, str) or DATE.fullmatch(stamp_date) is None:
        fail('released must be YYYY-MM-DD')
    try:
        datetime.strptime(stamp_date, '%Y-%m-%d')
    except ValueError:
        fail('released must be a valid calendar date')
    if not isinstance(min_pulse, str) or PULSE_VERSION.fullmatch(min_pulse) is None:
        fail('minPulse must look like 1.0.65')
    if type(sdk_preview) is not int or not 0 <= sdk_preview <= 99:
        fail('sdkPreview must be an integer in [0, 99]')

    if archive_path is not None:
        if manifest_path is not None or library_path is not None or extra_files:
            fail('--archive cannot be combined with --manifest, --library or --file')
        archive_path = Path(archive_path).resolve()
        try:
            archive_bytes = archive_path.read_bytes()
        except OSError as error:
            fail('cannot read archive %s: %s' % (archive_path, error))
        if len(archive_bytes) > MAX_PACKAGE:
            fail('archive exceeds the 256 MiB store limit')
        try:
            with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
                names = archive.namelist()
                if 'manifest.json' not in names or 'package.json' not in names:
                    fail('archive lacks manifest.json or package.json')
                if not 0 < archive.getinfo('manifest.json').file_size <= 65536:
                    fail('archive manifest size is out of range')
                manifest_bytes = archive.read('manifest.json')
        except zipfile.BadZipFile as error:
            fail('invalid archive: %s' % error)
        try:
            manifest = json.loads(manifest_bytes.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            fail('archive manifest is invalid JSON: %s' % error)
        if not isinstance(manifest, dict):
            fail('archive manifest must be an object')
        if version is None:
            version = (manifest.get('showcase') or {}).get('version')
        if not valid_semver(version):
            fail('version must be MAJOR.MINOR.PATCH')
        if (manifest.get('showcase') or {}).get('version') != version:
            fail('archive manifest showcase.version must equal version')
    else:
        if manifest_path is None:
            fail('provide --manifest or --archive')
        manifest_path = Path(manifest_path).resolve()
        source_dir = Path(source_dir or manifest_path.parent).resolve()
        manifest = read_strict_json(manifest_path, 65536)
        if version is None:
            version = (manifest.get('showcase') or {}).get('version') if isinstance(manifest, dict) else None
        if not valid_semver(version):
            fail('version must be MAJOR.MINOR.PATCH or present in showcase.version')
        manifest_bytes, archive_bytes, manifest = package_bytes(
            manifest, source_dir, version=version, library_path=library_path, extra_files=extra_files,
            allow_version_override=allow_version_override)
    if not valid_semver(version):
        fail('version must be MAJOR.MINOR.PATCH')
    localized_notes = notes or {'zh': '版本 %s' % version, 'en': 'Release %s' % version}
    if not isinstance(localized_notes, dict) or not {'zh', 'en'} <= set(localized_notes) or set(localized_notes) - {'zh', 'en', 'tw'}:
        fail('notes must contain zh and en, with optional tw')
    for locale, value in localized_notes.items():
        if not isinstance(value, str) or not value.strip() or len(value) > 600:
            fail('notes.%s must be non-empty text of at most 600 characters' % locale)
    ext_id = manifest.get('id')
    if not isinstance(ext_id, str) or ID.fullmatch(ext_id) is None:
        fail('manifest id must be a dotted lowercase extension id')
    resources = manifest.get('resources', [])
    if (not isinstance(resources, list) or len(resources) > len(catalog.RESOURCES) or
            len(set(resources)) != len(resources) or any(item not in catalog.RESOURCES for item in resources)):
        fail('manifest resources contain unknown or duplicate declarations')

    signer = signer or pulse_sign.sign
    signature = signer(pulse_sign.MANIFEST_PREFIX, manifest_bytes, bytes(private_key))
    if (not isinstance(signature, dict) or not isinstance(signature.get('publisher'), str) or
            any(ch not in '0123456789abcdef' for ch in signature['publisher']) or
            len(signature['publisher']) != 64):
        fail('publisher signature did not include a valid publisher fingerprint')
    signature_bytes = serialize(signature)

    package_name = '%s-%s.pulse-ext' % (ext_id, version)
    signature_name = package_name + '.sig.json'
    package_url = '%s/%s/%s/%s' % (base, ext_id, version, package_name)
    signature_url = '%s/%s/%s/%s' % (base, ext_id, version, signature_name)
    if not catalog.valid_asset_url(package_url, '.pulse-ext'):
        fail('resolved package URL is not a valid https asset URL')
    if not catalog.valid_asset_url(signature_url, '.sig.json'):
        fail('resolved signature URL is not a valid https asset URL')

    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    (output / package_name).write_bytes(archive_bytes)
    (output / signature_name).write_bytes(signature_bytes)
    (output / (package_name + '.sha256')).write_text(
        '%s  %s\n' % (sha256(archive_bytes), package_name), encoding='utf-8')
    entry = {
        'version': version,
        'released': stamp_date,
        'minPulse': min_pulse,
        'sdkPreview': sdk_preview,
        'manifestSha256': sha256(manifest_bytes),
        'resources': resources,
        'package': {'url': package_url, 'size': len(archive_bytes), 'sha256': sha256(archive_bytes)},
        'signature': {'url': signature_url, 'size': len(signature_bytes), 'sha256': sha256(signature_bytes)},
        'notes': localized_notes,
    }
    (output / 'release-entry.json').write_bytes(serialize(entry))
    return {'id': ext_id, 'version': version, 'publisher': signature['publisher'],
            'output': str(output), 'entry': entry, 'archive': str(output / package_name),
            'signature': str(output / signature_name)}


def _publisher_identity(private_key):
    with pulse_sign.Cng() as cng:
        cng.import_key(private_key, True)
        public = cng.export()
    pin = pulse_sign.fingerprint(public)
    return pin, public.hex()


def _check_declared_publisher(root, publisher_id, public_hex=None):
    path = Path(root) / 'publishers' / (publisher_id + '.json')
    if not path.is_file():
        fail('publisher %s has no publishers/%s.json declaration' % (publisher_id, publisher_id))
    data = read_strict_json(path)
    if data.get('id') != publisher_id:
        fail('%s id does not match publisher fingerprint %s' % (path, publisher_id))
    if public_hex is not None and str(data.get('publicKey', '')).lower() != public_hex.lower():
        fail('%s publicKey does not match the configured publisher private key' % path)
    return data


def _source_manifests(root):
    sources = Path(root) / 'sources'
    if not sources.is_dir():
        return []
    found = []
    for path in sorted(sources.rglob('manifest.json')):
        relative = path.relative_to(sources)
        if any(part.startswith('.') or part.lower() in ('build', 'dist', 'out', 'node_modules') for part in relative.parts[:-1]):
            continue
        found.append(path)
    return found


def source_manifest_entries(root, pulse_root=None):
    """Return (manifest_path, is_pulse_checkout) for local and Pulse repo sources."""
    entries = [(path, False) for path in _source_manifests(root)]
    if pulse_root is not None:
        extensions = Path(pulse_root) / 'extensions'
        if extensions.is_dir():
            for path in sorted(extensions.glob('*/manifest.json')):
                entries.append((path, True))
    return entries


def load_library_map(path):
    """Load libraries.json produced by build_sources.py (paths relative to that file)."""
    path = Path(path).resolve()
    data = read_strict_json(path, 262144)
    if not isinstance(data, dict):
        fail('%s must map extension IDs to build outputs' % path)
    result = {}
    for ext_id, item in data.items():
        if not isinstance(ext_id, str) or ID.fullmatch(ext_id) is None:
            fail('%s has an invalid extension id %r' % (path, ext_id))
        if not isinstance(item, dict) or set(item) - {'library', 'files'} or 'library' not in item:
            fail('%s entry %s must contain library and optional files' % (path, ext_id))
        library = item.get('library')
        if not isinstance(library, str) or not library:
            fail('%s entry %s library must be a non-empty path' % (path, ext_id))
        library_path = (path.parent / library).resolve()
        if not library_path.is_file():
            fail('%s entry %s library does not exist: %s' % (path, ext_id, library))
        files = item.get('files', [])
        if not isinstance(files, list) or any(not isinstance(name, str) or not name for name in files):
            fail('%s entry %s files must be a list of paths' % (path, ext_id))
        file_paths = []
        for name in files:
            candidate = (path.parent / name).resolve()
            if not candidate.is_file():
                fail('%s entry %s file does not exist: %s' % (path, ext_id, name))
            file_paths.append(candidate)
        result[ext_id] = {'library': library_path, 'files': tuple(file_paths)}
    return result


def sync_sources(*, root, publisher_key, base_url, output_root, only=None, signer=None, identity=None,
                 libraries=None, pulse_root=None):
    root = Path(root)
    base = base_url.rstrip('/') if isinstance(base_url, str) else ''
    if not base or not catalog.valid_https_url(base):
        fail('base URL must be a valid https URL without query or fragment')
    if not isinstance(publisher_key, (bytes, bytearray)) or not publisher_key:
        fail('publisher private key is empty')
    if identity is None:
        publisher_id, public_hex = _publisher_identity(bytes(publisher_key))
    else:
        publisher_id, public_hex = identity
        if public_hex is not None:
            public_hex = str(public_hex).lower()
    _check_declared_publisher(root, publisher_id, public_hex)
    signer = signer or pulse_sign.sign
    only_set = set(only or [])
    built = []
    seen_ids = set()
    entries = source_manifest_entries(root, pulse_root)
    for manifest_path, is_pulse_checkout in entries:
        manifest = read_strict_json(manifest_path, 65536)
        ext_id = manifest.get('id') if isinstance(manifest, dict) else None
        if not isinstance(ext_id, str):
            fail('%s must have a string id' % manifest_path)
        if ext_id in seen_ids:
            fail('duplicate source manifest for extension %s' % ext_id)
        seen_ids.add(ext_id)
        if only_set and ext_id not in only_set:
            continue
        extension_path = root / 'extensions' / ext_id / 'extension.json'
        if not extension_path.is_file():
            continue
        extension_data = read_strict_json(extension_path)
        if extension_data.get('publisher') != publisher_id:
            continue
        versions = extension_data.get('versions')
        if not isinstance(versions, list) or not versions or not isinstance(versions[0], dict):
            fail('%s must list at least one release' % extension_path)
        newest = versions[0]
        if ext_id.startswith('pulse.'):
            declared = _check_declared_publisher(root, publisher_id)
            if not declared.get('official'):
                fail('the pulse.* namespace is reserved for official extensions')
        version = newest.get('version')
        if not valid_semver(version):
            fail('%s newest release version must be MAJOR.MINOR.PATCH' % extension_path)
        override = (libraries or {}).get(ext_id)
        library_path = None
        extra_files = []
        if override is not None:
            library_path = Path(override['library']).resolve()
            extra_files = [Path(item).resolve() for item in override.get('files', ())]
        else:
            publish_config_path = manifest_path.parent / 'publish.json'
            if publish_config_path.is_file():
                config = read_strict_json(publish_config_path)
                if not isinstance(config, dict) or set(config) - {'library', 'files'}:
                    fail('%s may only contain library and files' % publish_config_path)
                if 'library' in config:
                    library = config['library']
                    if not isinstance(library, str):
                        fail('%s library must be a path string' % publish_config_path)
                    library_path = (manifest_path.parent / library).resolve()
                files = config.get('files', [])
                if not isinstance(files, list) or any(not isinstance(item, str) for item in files):
                    fail('%s files must be a list of path strings' % publish_config_path)
                extra_files = [(manifest_path.parent / item).resolve() for item in files]
        result = build_package(
            source_dir=manifest_path.parent, manifest_path=manifest_path, version=version,
            private_key=bytes(publisher_key), base_url=base,
            output_dir=Path(output_root) / ext_id / version,
            released=newest.get('released'), min_pulse=newest.get('minPulse', '1.0.65'),
            sdk_preview=newest.get('sdkPreview', 0), notes=newest.get('notes'),
            library_path=library_path, extra_files=extra_files, signer=signer,
            allow_version_override=is_pulse_checkout)
        if result['publisher'] != publisher_id:
            fail('signed package publisher %s does not match configured publisher %s' %
                 (result['publisher'], publisher_id))
        entry = result['entry']
        newest['manifestSha256'] = entry['manifestSha256']
        newest['resources'] = entry['resources']
        newest['package'] = entry['package']
        newest['signature'] = entry['signature']
        _atomic_write(extension_path, serialize(extension_data))
        built.append(result)
    if only_set:
        found = {item['id'] for item in built}
        missing = sorted(only_set - found)
        if missing:
            fail('no matching source and extension for publisher: %s' % ', '.join(missing))
    return built


def _atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.store-release-', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    build = commands.add_parser('build', help='package and sign one version from a manifest or archive')
    source = build.add_mutually_exclusive_group(required=True)
    source.add_argument('--manifest', type=Path, help='path to manifest.json in the package source directory')
    source.add_argument('--archive', type=Path, help='existing .pulse-ext archive to re-sign and stage')
    build.add_argument('--version', help='release MAJOR.MINOR.PATCH (defaults to showcase.version)')
    build.add_argument('--private-key', type=Path, required=True, help='publisher RSAFULLPRIVATEBLOB file')
    build.add_argument('--base-url', default=os.environ.get('STORE_PUBLIC_BASE_URL'),
                       help='public HTTPS base URL of the store')
    build.add_argument('--output', type=Path, help='output directory (default: dist/packages/<id>/<version>)')
    build.add_argument('--library', type=Path, help='compiled x64 DLL to declare as native.library')
    build.add_argument('--file', action='append', default=[], type=Path, help='native sidecar file (repeatable)')
    build.add_argument('--released', help='release date YYYY-MM-DD')
    build.add_argument('--min-pulse', default='1.0.65', help='minimum host version (default: 1.0.65)')
    build.add_argument('--sdk-preview', type=int, default=0, help='host sdkPreview value (default: 0)')
    build.add_argument('--notes-zh')
    build.add_argument('--notes-en')
    build.add_argument('--notes-tw')
    sync = commands.add_parser('sync', help='build all source packages for a publisher and update extension.json')
    sync.add_argument('--publisher-key', type=Path, required=True, help='publisher RSAFULLPRIVATEBLOB file')
    sync.add_argument('--base-url', default=os.environ.get('STORE_PUBLIC_BASE_URL'),
                      help='public HTTPS base URL of the store')
    sync.add_argument('--output', type=Path, default=Path('dist/packages'), help='output root (default: dist/packages)')
    sync.add_argument('--only', action='append', default=[], help='extension id to build (repeatable)')
    sync.add_argument('--libraries', type=Path, help='libraries.json from build_sources.py (relative library paths)')
    sync.add_argument('--pulse-root', type=Path, help='checkout of the Pulse repository for its extensions/* sources')
    args = parser.parse_args(argv)
    try:
        if args.command == 'build':
            if args.base_url is None:
                fail('--base-url or STORE_PUBLIC_BASE_URL is required')
            notes = None
            if args.notes_zh is not None or args.notes_en is not None or args.notes_tw is not None:
                if args.notes_zh is None or args.notes_en is None:
                    fail('--notes-zh and --notes-en must be provided together')
                notes = {'zh': args.notes_zh, 'en': args.notes_en}
                if args.notes_tw is not None:
                    notes['tw'] = args.notes_tw
            private_key = args.private_key.read_bytes()
            if args.manifest is not None:
                manifest_data = read_strict_json(args.manifest, 65536)
                manifest_id = manifest_data.get('id') if isinstance(manifest_data, dict) else None
                version = args.version or ((manifest_data.get('showcase') or {}).get('version')
                                           if isinstance(manifest_data, dict) else None)
                output = args.output or Path('dist/packages') / str(manifest_id) / str(version)
            else:
                output = args.output
                if output is None:
                    fail('--output is required with --archive')
            result = build_package(
                source_dir=args.manifest.parent if args.manifest else None,
                manifest_path=args.manifest, archive_path=args.archive, version=args.version,
                private_key=private_key, base_url=args.base_url, output_dir=output,
                released=args.released, min_pulse=args.min_pulse, sdk_preview=args.sdk_preview,
                notes=notes, library_path=args.library, extra_files=args.file)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.base_url is None:
            fail('--base-url or STORE_PUBLIC_BASE_URL is required')
        libraries = load_library_map(args.libraries) if args.libraries is not None else None
        built = sync_sources(
            root=ROOT, publisher_key=args.publisher_key.read_bytes(), base_url=args.base_url,
            output_root=args.output, only=args.only, libraries=libraries, pulse_root=args.pulse_root)
        if not built:
            print('no source packages matched the configured publisher')
        else:
            print('built %d package(s): %s' % (
                len(built), ', '.join('%s %s' % (item['id'], item['version']) for item in built)))
        return 0
    except (ReleaseError, catalog.CatalogError, OSError, ValueError) as error:
        print('error: %s' % error, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())

"""Compile native extension sources and create preview packages for the store.

  python tools/build_sources.py build --sdk-include path/to/sdk/native/include \
      --output dist/source-builds
  python tools/build_sources.py pack --libraries dist/source-builds/libraries.json \
      --private-key publisher.private.blob --base-url https://store.example.com \
      --output dist/preview-packages

`build` discovers `sources/**/CMakeLists.txt` beside a `manifest.json`, configures
and builds each project with CMake/Ninja against the supplied public Pulse SDK
headers, runs CTest when present, copies the entry DLL (and optional sidecars) to
the output directory, and writes `libraries.json` that `store_release.py sync`
accepts via `--libraries`.

An optional `sources/<id>/build.json` next to the manifest may contain:
  library      relative path of the entry DLL inside the CMake build directory
               (default: discover the single DLL exporting PulsePluginEntryV1
               and PulsePluginSdkPreview)
  files        sidecar paths relative to the CMake build directory
  cmake_args   extra CMake configure arguments, for example ["-DPULSE_X=ON"]
  target       CMake build target (default: build all targets)
  skip_tests   skip CTest even when the project registers tests

`pack` builds local .pulse-ext/.sig.json previews for every source, using the
compiled libraries where a source has a CMake project. It does not update the
catalog or upload anything.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import catalog  # noqa: E402
import store_release  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
EXPORT_MARKERS = (b'PulsePluginEntryV1', b'PulsePluginSdkPreview')
BUILD_CONFIG_FIELDS = {'library', 'files', 'cmake_args', 'target', 'skip_tests'}
IGNORED_PARTS = {'build', 'dist', 'out', 'node_modules'}
PULSE_EXTENSION_BUILDS = {
    'pulse.desktop': {
        'target': 'pulse_desktop',
        'library': 'pulse_desktop.dll',
        'files': ['pulse_desktop_host.exe', 'pulse_wallpaper_transcoder.exe', 'lumatext.dll'],
    },
    'pulse.7zip': {
        'target': 'pulse_7zip',
        'library': 'pulse_7zip.dll',
        'files': ['pulse_7zip_worker.exe', '7z.dll', 'License.txt', 'NOTICE.txt'],
    },
}


class BuildError(ValueError):
    pass


def fail(message):
    raise BuildError(message)


def _source_dirs(root):
    sources = Path(root) / 'sources'
    if not sources.is_dir():
        return []
    found = []
    for cmake in sorted(sources.rglob('CMakeLists.txt')):
        relative = cmake.relative_to(sources)
        if any(part.startswith('.') or part.lower() in IGNORED_PARTS for part in relative.parts[:-1]):
            continue
        manifest = cmake.parent / 'manifest.json'
        if manifest.is_file():
            found.append((cmake.parent, manifest))
    return found


def _manifest_id(path):
    manifest = store_release.read_strict_json(path, 65536)
    if not isinstance(manifest, dict) or not isinstance(manifest.get('id'), str):
        fail('%s must have a string id' % path)
    ext_id = manifest['id']
    if store_release.ID.fullmatch(ext_id) is None:
        fail('%s id must be a dotted lowercase extension id' % path)
    return ext_id


def _build_config(source_dir):
    path = Path(source_dir) / 'build.json'
    if not path.is_file():
        return {}
    config = store_release.read_strict_json(path)
    if not isinstance(config, dict) or set(config) - BUILD_CONFIG_FIELDS:
        fail('%s may only contain %s' % (path, ', '.join(sorted(BUILD_CONFIG_FIELDS))))
    if 'library' in config and (not isinstance(config['library'], str) or not config['library']):
        fail('%s library must be a non-empty relative path' % path)
    files = config.get('files', [])
    if not isinstance(files, list) or any(not isinstance(item, str) or not item for item in files):
        fail('%s files must be a list of relative paths' % path)
    args = config.get('cmake_args', [])
    if not isinstance(args, list) or any(not isinstance(item, str) for item in args):
        fail('%s cmake_args must be a list of strings' % path)
    if 'target' in config and (not isinstance(config['target'], str) or not config['target']):
        fail('%s target must be a non-empty string' % path)
    if 'skip_tests' in config and type(config['skip_tests']) is not bool:
        fail('%s skip_tests must be a boolean' % path)
    return config


def _run(command, runner=None, cwd=None):
    runner = runner or subprocess.run
    result = runner([str(item) for item in command], cwd=str(cwd) if cwd else None)
    code = getattr(result, 'returncode', 1)
    if code != 0:
        fail('command failed with exit code %s: %s' % (code, ' '.join(str(item) for item in command)))
    return result


def _inside(path, base, what):
    path = Path(path).resolve()
    base = Path(base).resolve()
    try:
        path.relative_to(base)
    except ValueError:
        fail('%s escapes its directory: %s' % (what, path))
    return path


def _find_entry_dll(build_dir):
    candidates = []
    for path in sorted(Path(build_dir).rglob('*.dll')):
        try:
            data = path.read_bytes()
        except OSError as error:
            fail('cannot read built DLL %s: %s' % (path, error))
        if all(marker in data for marker in EXPORT_MARKERS):
            candidates.append(path)
    if not candidates:
        fail('no DLL under %s exports PulsePluginEntryV1 and PulsePluginSdkPreview' % build_dir)
    if len(candidates) > 1:
        fail('multiple entry DLL candidates under %s: %s' % (
            build_dir, ', '.join(str(path.relative_to(build_dir)) for path in candidates)))
    return candidates[0]


def _copy_artifact(source, destination_dir, used_names):
    source = Path(source)
    name = source.name
    if not store_release.SAFE_FLAT.fullmatch(name) or name.lower() in used_names:
        fail('invalid or duplicate native artifact name: %s' % name)
    used_names.add(name.lower())
    destination_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination_dir / name)


def _build_projects(root, sdk_include, pulse_root, pulse_7zip_dir):
    projects = []
    for source_dir, manifest_path in _source_dirs(root):
        ext_id = _manifest_id(manifest_path)
        relative = source_dir.resolve().relative_to(root / 'sources')
        projects.append({
            'id': ext_id,
            'source_dir': source_dir,
            'manifest_path': manifest_path,
            'namespace': relative.as_posix(),
            'source_label': (Path('sources') / relative).as_posix(),
            'build_dir': None,
            'sdk_include': sdk_include,
            'build_config': _build_config(source_dir),
            'file_overrides': {},
        })
    if pulse_root is not None:
        pulse_root = Path(pulse_root).resolve()
        pulse_sdk = pulse_root / 'sdk' / 'native' / 'include'
        if not (pulse_sdk / 'pulse' / 'abi.h').is_file():
            fail('pulse repository checkout is missing sdk/native/include/pulse/abi.h')
        extensions = pulse_root / 'extensions'
        if extensions.is_dir():
            for manifest_path in sorted(extensions.glob('*/manifest.json')):
                ext_id = _manifest_id(manifest_path)
                template = PULSE_EXTENSION_BUILDS.get(ext_id)
                if template is None:
                    continue
                source_dir = manifest_path.parent
                slug = source_dir.name
                extra_args = []
                overrides = {}
                if ext_id == 'pulse.7zip':
                    if pulse_7zip_dir is None:
                        fail('--pulse-7zip-dir is required to build pulse.7zip from the Pulse checkout')
                    engine_dir = Path(pulse_7zip_dir).resolve()
                    for name in ('7z.dll', 'License.txt'):
                        if not (engine_dir / name).is_file():
                            fail('--pulse-7zip-dir must contain %s' % name)
                    extra_args = ['-DPULSE_7ZIP_RUST=ON', '-DPULSE_7ZIP_TESTS=OFF',
                                  '-DPULSE_7ZIP_DIR=%s' % engine_dir]
                else:
                    overrides['lumatext.dll'] = pulse_root / 'third_party' / 'lumatext' / 'bin' / 'lumatext.dll'
                projects.append({
                    'id': ext_id,
                    'source_dir': source_dir,
                    'manifest_path': manifest_path,
                    'namespace': 'pulse/' + slug,
                    'source_label': 'pulse/' + source_dir.relative_to(pulse_root).as_posix(),
                    'build_dir': None,
                    'sdk_include': pulse_sdk,
                    'build_config': {
                        'library': template['library'],
                        'files': list(template['files']),
                        'target': template['target'],
                        'skip_tests': True,
                        'cmake_args': extra_args,
                    },
                    'file_overrides': overrides,
                })
    return projects


def build_sources(*, root=ROOT, sdk_include, output, config='Release', build_root=None,
                  only=None, jobs=None, runner=None, cmake='cmake', ctest='ctest',
                  pulse_root=None, pulse_7zip_dir=None):
    root = Path(root).resolve()
    sdk_include = Path(sdk_include).resolve()
    if not (sdk_include / 'pulse' / 'abi.h').is_file():
        fail('--sdk-include must point at the Pulse SDK include directory containing pulse/abi.h')
    output = Path(output).resolve()
    build_root = Path(build_root).resolve() if build_root else root / 'build' / 'source-builds'
    output.mkdir(parents=True, exist_ok=True)
    only_set = set(only or [])
    projects = _build_projects(root, sdk_include, pulse_root, pulse_7zip_dir)
    libraries = {}
    built = []
    matched_only = set()
    for project in projects:
        ext_id = project['id']
        if only_set and ext_id not in only_set:
            continue
        matched_only.add(ext_id)
        if ext_id in libraries:
            fail('duplicate source manifest for extension %s' % ext_id)
        build_config = project['build_config']
        namespace = project['namespace']
        build_dir = build_root / namespace
        configure = [cmake, '-S', str(project['source_dir']), '-B', str(build_dir), '-G', 'Ninja',
                     '-DCMAKE_BUILD_TYPE=%s' % config,
                     '-DPULSE_SDK_INCLUDE=%s' % project['sdk_include']]
        configure.extend(build_config.get('cmake_args', []))
        _run(configure, runner=runner, cwd=root)
        build_command = [cmake, '--build', str(build_dir),
                         '--parallel', str(jobs or max(1, min(4, os.cpu_count() or 1)))]
        if build_config.get('target'):
            build_command.extend(['--target', build_config['target']])
        _run(build_command, runner=runner, cwd=root)
        tests_run = False
        if not build_config.get('skip_tests') and (build_dir / 'CTestTestfile.cmake').is_file():
            _run([ctest, '--test-dir', str(build_dir), '--output-on-failure'], runner=runner, cwd=root)
            tests_run = True
        if build_config.get('library'):
            library = _inside(build_dir / build_config['library'], build_dir, 'library')
            if not library.is_file():
                fail('configured library was not built: %s' % library)
        else:
            library = _find_entry_dll(build_dir)
        extras = []
        overrides = project.get('file_overrides', {})
        for item in build_config.get('files', []):
            if item in overrides:
                extra = Path(overrides[item]).resolve()
            else:
                extra = _inside(build_dir / item, build_dir, 'native sidecar')
            if not extra.is_file():
                fail('configured native sidecar was not built: %s' % extra)
            extras.append(extra)
        artifact_dir = output / namespace
        if artifact_dir.exists():
            shutil.rmtree(artifact_dir)
        used_names = set()
        _copy_artifact(library, artifact_dir, used_names)
        for extra in extras:
            _copy_artifact(extra, artifact_dir, used_names)
        library_rel = (Path(namespace) / library.name).as_posix()
        files_rel = [(Path(namespace) / extra.name).as_posix() for extra in extras]
        libraries[ext_id] = {'library': library_rel, 'files': files_rel}
        built.append({
            'id': ext_id,
            'source': project['source_label'],
            'library': library_rel,
            'files': files_rel,
            'tests': tests_run,
        })
    if only_set:
        missing = sorted(only_set - matched_only)
        if missing:
            fail('no CMake source found for: %s' % ', '.join(missing))
    if not built:
        print('no CMake extension sources found under %s' % (root / 'sources'))
    libraries_path = output / 'libraries.json'
    libraries_path.write_text(
        json.dumps(libraries, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return {'libraries': str(libraries_path), 'entries': libraries, 'built': built,
            'sdkInclude': str(sdk_include)}


def pack_sources(*, root=ROOT, libraries_path, private_key, base_url, output_root, signer=None,
                 pulse_root=None):
    root = Path(root).resolve()
    output_root = Path(output_root).resolve()
    libraries = store_release.load_library_map(libraries_path)
    manifests = {}
    for manifest_path, is_pulse_checkout in store_release.source_manifest_entries(root, pulse_root):
        data = store_release.read_strict_json(manifest_path, 65536)
        if not isinstance(data, dict) or not isinstance(data.get('id'), str):
            fail('%s must have a string id' % manifest_path)
        ext_id = data['id']
        if store_release.ID.fullmatch(ext_id) is None:
            fail('%s id must be a dotted lowercase extension id' % manifest_path)
        if ext_id in manifests:
            fail('duplicate source manifest for extension %s' % ext_id)
        has_cmake = (manifest_path.parent / 'CMakeLists.txt').is_file()
        if has_cmake and ext_id not in libraries:
            fail('extension %s has CMakeLists.txt but no compiled library in %s' % (ext_id, libraries_path))
        manifests[ext_id] = (manifest_path, data, has_cmake, is_pulse_checkout)
    if not manifests:
        fail('no extension source manifests found under %s' % (root / 'sources'))
    extra_libraries = sorted(set(libraries) - set(manifests))
    if extra_libraries:
        fail('libraries.json lists unknown source extensions: %s' % ', '.join(extra_libraries))
    built = []
    for ext_id, (manifest_path, manifest_data, has_cmake, is_pulse_checkout) in sorted(manifests.items()):
        extension_path = root / 'extensions' / ext_id / 'extension.json'
        version = (manifest_data.get('showcase') or {}).get('version') if isinstance(manifest_data.get('showcase'), dict) else None
        released = None
        min_pulse = '1.0.65'
        sdk_preview = 0
        notes = None
        if extension_path.is_file():
            extension = store_release.read_strict_json(extension_path)
            versions = extension.get('versions') if isinstance(extension, dict) else None
            if not isinstance(versions, list) or not versions or not isinstance(versions[0], dict):
                fail('%s must list at least one release' % extension_path)
            newest = versions[0]
            version = newest.get('version') or version
            released = newest.get('released')
            min_pulse = newest.get('minPulse', min_pulse)
            sdk_preview = newest.get('sdkPreview', sdk_preview)
            notes = newest.get('notes')
        library_path = None
        extra_files = ()
        if has_cmake:
            mapping = libraries[ext_id]
            library_path = mapping['library']
            extra_files = mapping.get('files', ())
        result = store_release.build_package(
            source_dir=manifest_path.parent, manifest_path=manifest_path, version=version,
            private_key=bytes(private_key), base_url=base_url,
            output_dir=output_root / ext_id, released=released, min_pulse=min_pulse,
            sdk_preview=sdk_preview, notes=notes, library_path=library_path,
            extra_files=extra_files, signer=signer, allow_version_override=is_pulse_checkout)
        built.append(result)
    return built


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    build = commands.add_parser('build', help='compile CMake extension sources and write libraries.json')
    build.add_argument('--sdk-include', type=Path, required=True, help='path containing pulse/abi.h')
    build.add_argument('--output', type=Path, default=Path('dist/source-builds'), help='artifact output directory')
    build.add_argument('--build-root', type=Path, help='CMake build tree root (default: build/source-builds)')
    build.add_argument('--config', default='Release', help='CMake build type (default: Release)')
    build.add_argument('--only', action='append', default=[], help='extension id to build (repeatable)')
    build.add_argument('--jobs', type=int, help='parallel build jobs')
    build.add_argument('--pulse-root', type=Path, help='checkout of the Pulse repository for extensions/desktop and extensions/7zip')
    build.add_argument('--pulse-7zip-dir', type=Path, help='directory with 7z.dll and License.txt for pulse.7zip')
    pack = commands.add_parser('pack', help='build local preview packages from source and libraries.json')
    pack.add_argument('--libraries', type=Path, required=True, help='libraries.json from build')
    pack.add_argument('--private-key', type=Path, required=True, help='publisher RSAFULLPRIVATEBLOB file')
    pack.add_argument('--base-url', default=os.environ.get('STORE_PUBLIC_BASE_URL'),
                      help='public HTTPS base URL used in preview release entries')
    pack.add_argument('--output', type=Path, default=Path('dist/preview-packages'), help='preview output root')
    pack.add_argument('--pulse-root', type=Path, help='checkout of the Pulse repository for its extensions/* sources')
    args = parser.parse_args(argv)
    try:
        if args.command == 'build':
            if args.jobs is not None and args.jobs < 1:
                fail('--jobs must be positive')
            result = build_sources(
                root=ROOT, sdk_include=args.sdk_include, output=args.output,
                config=args.config, build_root=args.build_root, only=args.only, jobs=args.jobs,
                pulse_root=args.pulse_root, pulse_7zip_dir=args.pulse_7zip_dir)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.base_url is None:
            fail('--base-url or STORE_PUBLIC_BASE_URL is required')
        built = pack_sources(
            root=ROOT, libraries_path=args.libraries, private_key=args.private_key.read_bytes(),
            base_url=args.base_url, output_root=args.output, pulse_root=args.pulse_root)
        print(json.dumps([{'id': item['id'], 'version': item['version'], 'archive': item['archive'],
                           'signature': item['signature']} for item in built],
                         ensure_ascii=False, indent=2))
        return 0
    except (BuildError, store_release.ReleaseError, catalog.CatalogError, OSError, ValueError) as error:
        print('error: %s' % error, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())

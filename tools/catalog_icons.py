"""Build optional pre-install icons from the exact, verified newest package manifests."""
import hashlib
import json

MAX_BYTES = 2 * 1024 * 1024


def build(index_bytes, manifests):
    index = json.loads(index_bytes)
    result = {'formatVersion': 1, 'catalogSha256': hashlib.sha256(index_bytes).hexdigest(), 'manifests': {}}
    for entry in index['extensions']:
        name = entry['id']
        raw = manifests.get(name)
        if raw is None:
            continue
        if not 0 < len(raw) <= 65536 or hashlib.sha256(raw).hexdigest() != entry['versions'][0]['manifestSha256']:
            raise ValueError(f'{name} artwork manifest does not match the catalog')
        manifest = json.loads(raw.decode('utf-8'))
        if manifest.get('id') != name:
            raise ValueError(f'{name} artwork manifest has another package ID')
        token = (manifest.get('showcase') or {}).get('icon')
        if not token:
            continue
        icons = (manifest.get('contributes') or {}).get('icons') or []
        if not isinstance(icons, list):
            raise ValueError(f'{name} icons must be a list')
        matches = [icon for icon in icons if isinstance(icon, dict) and icon.get('id') == token]
        if not matches:
            continue  # built-in icon
        if len(matches) != 1 or not isinstance(matches[0].get('layers'), list) or not 1 <= len(matches[0]['layers']) <= 32:
            raise ValueError(f'{name} has an invalid showcase icon')
        result['manifests'][name] = raw.decode('utf-8')
    data = (json.dumps(result, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')
    if len(data) > MAX_BYTES:
        raise ValueError('icons.json exceeds 2 MiB')
    return data

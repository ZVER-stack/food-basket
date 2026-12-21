"""Download pinned public team exports. Does not read .env or contact shops/AI."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import urllib.request

MANIFEST = Path(__file__).resolve().parents[1] / 'fixtures/team_sources_2026-12-02.json'


def matches(path, item):
    if not path.is_file() or path.stat().st_size != item['size']:
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == item['sha256']


def verify_sources(root):
    root = Path(root)
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    for item in manifest:
        if not matches(root / item['name'], item):
            raise ValueError('Missing or changed pinned source: ' + item['name'])
    return manifest


def expand_snapshot(root):
    root = Path(root)
    zipped = root / 'snapshot_10_zones.sqlite.gz'
    target = root / 'snapshot_10_zones.sqlite'
    # Verify a pre-existing decompressed file too, rather than assuming it is
    # the same database as the checked compressed release asset.
    with gzip.open(zipped, 'rb') as source:
        expected = hashlib.file_digest(source, 'sha256').hexdigest()
    if target.is_file():
        with target.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() == expected:
                return target
    temporary = root / 'snapshot_10_zones.sqlite.tmp'
    with gzip.open(zipped, 'rb') as source, temporary.open('wb') as out:
        shutil.copyfileobj(source, out)
    with temporary.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
            raise ValueError('Decompressed snapshot checksum mismatch')
    temporary.replace(target)
    return target


def fetch(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    for item in manifest:
        if Path(item['name']).name != item['name']:
            raise ValueError('Unsafe source filename')
        target = root / item['name']
        if not matches(target, item):
            temporary = target.with_suffix(target.suffix + '.part')
            request = urllib.request.Request(item['url'], headers={'User-Agent': 'FoodAI-catalog-import'})
            with urllib.request.urlopen(request, timeout=90) as response, temporary.open('wb') as out:
                shutil.copyfileobj(response, out)
            if not matches(temporary, item):
                raise ValueError('Downloaded source checksum mismatch: ' + item['name'])
            temporary.replace(target)
        print('Verified: ' + item['name'], flush=True)
    (root / 'download_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    expand_snapshot(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default='data/team_sources/2026-12-02')
    parser.add_argument('--check-only', action='store_true')
    args = parser.parse_args()
    if args.check_only:
        verify_sources(args.output)
        expand_snapshot(args.output)
        print('All pinned sources verified')
    else:
        fetch(args.output)


if __name__ == '__main__':
    main()

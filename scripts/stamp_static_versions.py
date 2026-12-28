#!/usr/bin/env python3
"""Stamp deterministic content hashes (?v=<8hex>) into the board's static files.

Hash JS/CSS/SVG for lazy.js, then stamp the web manifest's PNG icons. Use the
rendered bytes of both files to stamp index.html in the same pass. Run with
--check to report stale files without modifying them.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATIC = REPO_ROOT / 'server' / 'lyra_server' / 'static'

MAP_RE = re.compile(
  r'(/\* LYRA_ASSET_VERSIONS_START \*/\n).*?(  /\* LYRA_ASSET_VERSIONS_END \*/)',
  re.S,
)
INDEX_STATIC_RE = re.compile(
  r'((?:href|src)="/static/)([A-Za-z0-9_./-]+?)(?:\?v=[0-9a-f]+)?(")'
)
STAMPED_EXTS = {'.js', '.css', '.svg'}


def sha256_8(data: bytes) -> str:
  return hashlib.sha256(data).hexdigest()[:8]


def iter_static_assets(static_dir: Path):
  for path in sorted(static_dir.rglob('*')):
    if not path.is_file():
      continue
    rel = path.relative_to(static_dir).as_posix()
    if rel in ('index.html', 'lazy.js'):
      continue
    if path.suffix.lower() not in STAMPED_EXTS:
      continue
    yield rel, path


def compute_versions(static_dir: Path) -> dict[str, str]:
  return {rel: sha256_8(path.read_bytes()) for rel, path in iter_static_assets(static_dir)}


def render_lazy_js(src: str, versions: dict[str, str]) -> str:
  if not MAP_RE.search(src):
    raise ValueError('lazy.js is missing LYRA_ASSET_VERSIONS_START/END markers')
  lines = ['  var VERSIONS = {']
  items = sorted(versions.items())
  for idx, (rel, digest) in enumerate(items):
    comma = ',' if idx < len(items) - 1 else ''
    lines.append(f'    {json.dumps(rel)}: {json.dumps(digest)}{comma}')
  lines.append('  };')
  block = '\n'.join(lines) + '\n'
  return MAP_RE.sub(lambda m: m.group(1) + block + m.group(2), src, count=1)


def render_index_html(src: str, versions: dict[str, str]) -> str:
  missing = []

  def repl(m):
    rel = m.group(2)
    digest = versions.get(rel)
    if not digest:
      missing.append(rel)
      return m.group(0)
    return f'{m.group(1)}{rel}?v={digest}{m.group(3)}'

  out = INDEX_STATIC_RE.sub(repl, src)
  if missing:
    raise ValueError(f'index.html references unhashed static assets: {sorted(set(missing))}')
  return out


def stamp_static(static_dir: Path = DEFAULT_STATIC, check: bool = False) -> tuple[bool, list[str]]:
  lazy_path = static_dir / 'lazy.js'
  index_path = static_dir / 'index.html'
  versions = compute_versions(static_dir)

  old_lazy_bytes = lazy_path.read_bytes()
  old_lazy = old_lazy_bytes.decode('utf-8').replace('\r\n', '\n')
  new_lazy = render_lazy_js(old_lazy, versions)
  new_lazy_bytes = new_lazy.encode('utf-8')
  outputs = [(lazy_path, old_lazy_bytes, new_lazy_bytes)]

  # Installation assets are referenced directly, never by the lazy loader.
  # Only top-level PNGs are app icons. Exclude avatars and vendor assets.
  versions['lazy.js'] = sha256_8(new_lazy_bytes)
  for icon in static_dir.glob('*.png'):
    versions[icon.name] = sha256_8(icon.read_bytes())

  manifest_path = static_dir / 'manifest.webmanifest'
  if manifest_path.is_file():
    old_manifest = manifest_path.read_bytes()
    manifest = json.loads(old_manifest)
    for icon in manifest['icons']:
      src = icon['src'].split('?')[0]
      rel = src.removeprefix('/static/')
      if not src.startswith('/static/') or rel not in versions:
        raise ValueError(f'Unknown static manifest icon: {src}')
      icon['src'] = f'{src}?v={versions[rel]}'
    new_manifest = (json.dumps(manifest, indent=2) + '\n').encode('utf-8')
    versions[manifest_path.name] = sha256_8(new_manifest)
    outputs.append((manifest_path, old_manifest, new_manifest))

  old_index_bytes = index_path.read_bytes()
  old_index = old_index_bytes.decode('utf-8').replace('\r\n', '\n')
  new_index = render_index_html(old_index, versions)
  outputs.append((index_path, old_index_bytes, new_index.encode('utf-8')))

  changed = []
  for path, old, new in outputs:
    if old != new:
      changed.append(path.name)
      if not check:
        path.write_bytes(new)
  return (not changed), changed


def main(argv=None) -> int:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('--static-dir', type=Path, default=DEFAULT_STATIC)
  parser.add_argument('--check', action='store_true', help='Verify stamps without modifying files')
  args = parser.parse_args(argv)
  ok, changed = stamp_static(args.static_dir, check=args.check)
  if args.check:
    if ok:
      print('Static asset version stamps are up to date.')
      return 0
    print(f'Stale static asset version stamps in: {", ".join(changed)}. Run scripts/stamp_static_versions.py.',
          file=sys.stderr)
    return 1
  if changed:
    print(f'Stamped static asset versions in: {", ".join(changed)}.')
  else:
    print('Static asset versions already up to date.')
  return 0


if __name__ == '__main__':
  sys.exit(main())

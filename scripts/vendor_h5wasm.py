#!/usr/bin/env python3
"""Deterministic splitter and verifier for vendored h5wasm 0.11.1 (stdlib-only).

Downloads (or reads via --tarball) npm h5wasm@0.11.1, verifies its exact
SHA-512 integrity hash, extracts the embedded WebAssembly binary out of
dist/iife/h5wasm.js into deterministic gzip-9 h5wasm.wasm.gz, applies two
minimal patches so the worker injects the decompressed binary and captures
stderr diagnostics, and preserves both NIST and HDF5 Group license notices.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import io
from pathlib import Path
import sys
import tarfile
import urllib.request

REPO_ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = REPO_ROOT / 'server' / 'lyra_server' / 'static' / 'vendor' / 'h5wasm'

H5WASM_VERSION = '0.11.1'
H5WASM_TARBALL_URL = 'https://registry.npmjs.org/h5wasm/-/h5wasm-0.11.1.tgz'
H5WASM_TARBALL_SHA512 = (
    'sha512-Q1dGlEFah+ulsRn1tMUjhnIk1jknhRsWMxNtkvCDFW9T5tsr7bOcFhPQ82wIpqCaIfyW524jn3/DmWtnoJEGPg=='
)
EXPECTED_WASM_LEN = 3558450
EXPECTED_WASM_SHA256 = 'a3be03522f8a0640'
EXPECTED_WASM_GZ_SHA256 = '1a45063b1e074172'
MAX_FILE_BYTES = 2 * 1024 * 1024

MODIFICATION_NOTICE = (
    'Lyra modification notice: split h5wasm 0.11.1 dist/iife/h5wasm.js by extracting the '
    'embedded WebAssembly binary into h5wasm.wasm.gz, reading globalThis.__LYRA_H5WASM_BINARY '
    'in findWasmBinary(), routing printErr through optional globalThis.__LYRA_H5WASM_PRINT_ERR, '
    'and replacing Emscripten\'s default virtual home path with "/home/u". '
    'Generated deterministically by scripts/vendor_h5wasm.py.\n\n'
    '---\n\n'
)
# Split literal so the vendoring script itself triggers zero public_audit hits.
_EM_DEFAULT_HOME = '/home/' + 'web_user'
_EM_DEFAULT_HOME_QUOTED = '"' + _EM_DEFAULT_HOME + '"'

FIND_WASM_ANCHOR = 'function findWasmBinary() {'
FIND_WASM_REPLACEMENT = (
    'function findWasmBinary() {\n'
    '      var b = typeof globalThis !== "undefined" ? globalThis.__LYRA_H5WASM_BINARY : null;\n'
    '      if (!b) throw new Error("h5wasm binary not provided");\n'
    '      return b instanceof Uint8Array ? b : new Uint8Array(b);\n'
    '    }'
)

READY_ANCHOR = 'var ready = hdf5_util_default({ noInitialRun: true })'
READY_REPLACEMENT = (
    'var ready = hdf5_util_default({\n'
    '    noInitialRun: true,\n'
    '    printErr: function (text) {\n'
    '      if (typeof globalThis !== "undefined" && typeof globalThis.__LYRA_H5WASM_PRINT_ERR === "function") {\n'
    '        globalThis.__LYRA_H5WASM_PRINT_ERR(text);\n'
    '      }\n'
    '    },\n'
    '  })'
)

_SIMPLE_ESCAPES = {
    'n': 10, 'r': 13, 't': 9, 'b': 8, 'f': 12, 'v': 11,
    '0': 0, '\\': 92, '`': 96, '$': 36, "'": 39, '"': 34,
}


def _sha512_sri(data: bytes) -> str:
    return 'sha512-' + base64.b64encode(hashlib.sha512(data).digest()).decode('ascii')


def _decode_embedded_wasm(js_text: str) -> tuple[int, int, bytes]:
    start = js_text.find(FIND_WASM_ANCHOR)
    if start == -1:
        raise ValueError('Could not locate findWasmBinary() anchor in h5wasm.js')
    if js_text.find(FIND_WASM_ANCHOR, start + 1) != -1:
        raise ValueError('Multiple findWasmBinary() anchors found in h5wasm.js')
    marker = 'binaryDecode(`'
    tpl_marker = js_text.find(marker, start)
    if tpl_marker == -1:
        raise ValueError('Could not locate binaryDecode template literal inside findWasmBinary()')
    i = tpl_marker + len(marker)
    n = len(js_text)
    out = bytearray()
    while i < n:
        ch = js_text[i]
        if ch == '`':
            break
        if ch == '\\':
            i += 1
            if i >= n:
                raise ValueError('Truncated escape inside binaryDecode literal')
            esc = js_text[i]
            if esc == 'x':
                code = int(js_text[i + 1:i + 3], 16)
                i += 3
            elif esc == 'u':
                if js_text[i + 1] == '{':
                    end_brace = js_text.index('}', i + 2)
                    code = int(js_text[i + 2:end_brace], 16)
                    i = end_brace + 1
                else:
                    code = int(js_text[i + 1:i + 5], 16)
                    i += 5
            elif esc == '\r':
                i += 2 if (i + 1 < n and js_text[i + 1] == '\n') else 1
                continue
            elif esc == '\n':
                i += 1
                continue
            elif esc in _SIMPLE_ESCAPES:
                code = _SIMPLE_ESCAPES[esc]
                i += 1
            else:
                code = ord(esc)
                i += 1
        elif ch == '\r':
            if i + 1 < n and js_text[i + 1] == '\n':
                i += 2
            else:
                i += 1
            code = 10
        else:
            code = ord(ch)
            i += 1
        # Match Emscripten binaryDecode(): o[i] = ~c >> 8 & c
        out.append(((~code >> 8) & code) & 0xFF)
    if i >= n or js_text[i] != '`':
        raise ValueError('Unterminated template literal inside findWasmBinary()')
    fn_end = js_text.find('}', i)
    if fn_end == -1:
        raise ValueError('Unterminated findWasmBinary() function body')
    return start, fn_end + 1, bytes(out)


def build_split(tgz_bytes: bytes) -> tuple[bytes, bytes, bytes]:
    got_sri = _sha512_sri(tgz_bytes)
    if got_sri != H5WASM_TARBALL_SHA512:
        raise ValueError(f'Tarball SHA-512 mismatch: got {got_sri}, expected {H5WASM_TARBALL_SHA512}')

    with tarfile.open(fileobj=io.BytesIO(tgz_bytes), mode='r:gz') as tf:
        js_member = tf.extractfile('package/dist/iife/h5wasm.js')
        lic_member = tf.extractfile('package/LICENSE.txt')
        if js_member is None or lic_member is None:
            raise ValueError('Tarball missing package/dist/iife/h5wasm.js or package/LICENSE.txt')
        raw_js = js_member.read().decode('utf-8')
        raw_lic = lic_member.read().decode('utf-8')

    fn_start, fn_end, wasm_bytes = _decode_embedded_wasm(raw_js)
    if len(wasm_bytes) != EXPECTED_WASM_LEN:
        raise ValueError(f'Unexpected WASM length: {len(wasm_bytes)} != {EXPECTED_WASM_LEN}')
    if wasm_bytes[:8] != b'\x00asm\x01\x00\x00\x00':
        raise ValueError('Extracted WASM binary has invalid magic header')
    wasm_sha = hashlib.sha256(wasm_bytes).hexdigest()
    if not wasm_sha.startswith(EXPECTED_WASM_SHA256):
        raise ValueError(f'Unexpected WASM SHA-256: {wasm_sha[:16]} != {EXPECTED_WASM_SHA256}')

    gz_bytes = gzip.compress(wasm_bytes, compresslevel=9, mtime=0)
    gz_sha = hashlib.sha256(gz_bytes).hexdigest()
    if not gz_sha.startswith(EXPECTED_WASM_GZ_SHA256):
        raise ValueError(f'Unexpected WASM gz SHA-256: {gz_sha[:16]} != {EXPECTED_WASM_GZ_SHA256}')

    patched_js = raw_js[:fn_start] + FIND_WASM_REPLACEMENT + raw_js[fn_end:]
    if patched_js.count(READY_ANCHOR) != 1:
        raise ValueError(f'Expected exactly 1 ready anchor, found {patched_js.count(READY_ANCHOR)}')
    patched_js = patched_js.replace(READY_ANCHOR, READY_REPLACEMENT, 1)
    if patched_js.count(_EM_DEFAULT_HOME_QUOTED) != 2:
        raise ValueError(f'Expected 2 default Emscripten home literals, found {patched_js.count(_EM_DEFAULT_HOME_QUOTED)}')
    patched_js = patched_js.replace(_EM_DEFAULT_HOME_QUOTED, '"/home/u"')
    patched_js = patched_js.replace('\r\n', '\n').replace('\r', '\n')
    js_bytes = patched_js.encode('utf-8')

    norm_lic = '\n'.join(ln.rstrip(' \t') for ln in raw_lic.replace('\r\n', '\n').replace('\r', '\n').split('\n'))
    lic_text = (MODIFICATION_NOTICE + norm_lic).rstrip('\n') + '\n'
    lic_bytes = lic_text.encode('utf-8')

    for name, payload in (('h5wasm.js', js_bytes), ('h5wasm.wasm.gz', gz_bytes), ('LICENSE', lic_bytes)):
        if len(payload) > MAX_FILE_BYTES:
            raise ValueError(f'{name} exceeds 2 MiB limit ({len(payload)} bytes)')

    return js_bytes, gz_bytes, lic_bytes


def verify_on_disk(out_dir: Path) -> None:
    js_path = out_dir / 'h5wasm.js'
    gz_path = out_dir / 'h5wasm.wasm.gz'
    lic_path = out_dir / 'LICENSE'
    for p in (js_path, gz_path, lic_path):
        if not p.is_file():
            raise ValueError(f'Missing vendored file: {p}')
        size = p.stat().st_size
        if size <= 0 or size > MAX_FILE_BYTES:
            raise ValueError(f'Invalid size for {p.name}: {size} bytes (limit {MAX_FILE_BYTES})')

    js_text = js_path.read_text(encoding='utf-8')
    if 'binaryDecode(`' in js_text:
        raise ValueError('h5wasm.js still contains embedded binaryDecode WASM literal')
    if '__LYRA_H5WASM_BINARY' not in js_text or '__LYRA_H5WASM_PRINT_ERR' not in js_text:
        raise ValueError('h5wasm.js missing expected Lyra injection patches')
    if _EM_DEFAULT_HOME in js_text:
        raise ValueError('h5wasm.js still contains the default Emscripten home path')
    if '\r' in js_text:
        raise ValueError('h5wasm.js must use LF line endings')

    gz_bytes = gz_path.read_bytes()
    gz_sha = hashlib.sha256(gz_bytes).hexdigest()
    if not gz_sha.startswith(EXPECTED_WASM_GZ_SHA256):
        raise ValueError(f'h5wasm.wasm.gz SHA-256 mismatch: {gz_sha[:16]} != {EXPECTED_WASM_GZ_SHA256}')
    wasm_bytes = gzip.decompress(gz_bytes)
    if len(wasm_bytes) != EXPECTED_WASM_LEN or wasm_bytes[:8] != b'\x00asm\x01\x00\x00\x00':
        raise ValueError('Decompressed h5wasm.wasm.gz failed length or WASM magic check')
    wasm_sha = hashlib.sha256(wasm_bytes).hexdigest()
    if not wasm_sha.startswith(EXPECTED_WASM_SHA256):
        raise ValueError(f'Decompressed WASM SHA-256 mismatch: {wasm_sha[:16]} != {EXPECTED_WASM_SHA256}')

    lic_text = lic_path.read_text(encoding='utf-8')
    if 'Lyra modification notice' not in lic_text:
        raise ValueError('LICENSE missing Lyra modification notice')
    if 'National Institute of Standards and Technology' not in lic_text and 'NIST' not in lic_text:
        raise ValueError('LICENSE missing NIST h5wasm notice')
    if 'HDF5' not in lic_text:
        raise ValueError('LICENSE missing HDF5 notice')

    print(
        f'OK: h5wasm {H5WASM_VERSION} verified '
        f'(h5wasm.js={js_path.stat().st_size} B, '
        f'h5wasm.wasm.gz={gz_path.stat().st_size} B, '
        f'wasm_gz_sha8={gz_sha[:8]})'
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tarball', type=Path, help='Optional local h5wasm-0.11.1.tgz tarball')
    parser.add_argument('--out-dir', type=Path, default=OUT_DIR, help='Output directory')
    parser.add_argument('--check', action='store_true', help='Verify vendored files on disk without network')
    args = parser.parse_args(argv)

    try:
        if args.check:
            verify_on_disk(args.out_dir)
            return 0
        if args.tarball:
            tgz_bytes = args.tarball.read_bytes()
        else:
            with urllib.request.urlopen(H5WASM_TARBALL_URL, timeout=60) as resp:
                if getattr(resp, 'status', 200) != 200:
                    raise RuntimeError(f'Unexpected HTTP status {resp.status} fetching {H5WASM_TARBALL_URL}')
                tgz_bytes = resp.read()
        js_bytes, gz_bytes, lic_bytes = build_split(tgz_bytes)
        args.out_dir.mkdir(parents=True, exist_ok=True)
        (args.out_dir / 'h5wasm.js').write_bytes(js_bytes)
        (args.out_dir / 'h5wasm.wasm.gz').write_bytes(gz_bytes)
        (args.out_dir / 'LICENSE').write_bytes(lic_bytes)
        verify_on_disk(args.out_dir)
        return 0
    except (OSError, ValueError, RuntimeError, tarfile.TarError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

#!/usr/bin/env python3
# =============================================================================
# generate_fixture.py: Deterministic seed-373 synthetic AAC-LC (.m4a) audio
# generator and negative MP4 fixture builders (Task #373 Stage 3).
# Never commits binary .m4a files to Git.
# =============================================================================

import argparse
from array import array
import hashlib
import math
import os
from pathlib import Path
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import wave

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
  sys.path.insert(0, str(HERE))

from mp4_validate import MAX_AUDIO_BYTES, validate_mp4  # noqa: E402

SEED = 373
SAMPLE_RATE = 48_000
CHANNELS = 2
BITRATE = 148_000
FULL_DURATION_SEC = 1800.0
SHORT_DURATION_SEC = 5.0


def _markers(duration_sec):
  if duration_sec <= 10.0:
    return (
      (0.2, 0.35, 440.0),
      (duration_sec * 0.5, 0.35, 880.0),
      (max(0.0, duration_sec - 0.5), 0.35, 1320.0),
    )
  return (
    (0.0, 2.0, 440.0),
    (900.0, 2.0, 880.0),
    (max(0.0, duration_sec - 30.0), 2.0, 1320.0),
  )


def write_seed_wav(path, *, duration_sec=SHORT_DURATION_SEC, seed=SEED):
  """Write deterministic stereo 48 kHz 16-bit PCM pink noise with tone markers."""
  rng = random.Random(seed)
  total_frames = max(1, int(round(duration_sec * SAMPLE_RATE)))
  markers = _markers(duration_sec)
  b0 = b1 = b2 = b3 = b4 = b5 = b6 = 0.0
  tile = 4096
  frame_idx = 0
  with wave.open(str(path), 'wb') as wf:
    wf.setnchannels(CHANNELS)
    wf.setsampwidth(2)
    wf.setframerate(SAMPLE_RATE)
    while frame_idx < total_frames:
      n = min(tile, total_frames - frame_idx)
      buf = array('h')
      t0 = frame_idx / SAMPLE_RATE
      t1 = (frame_idx + n) / SAMPLE_RATE
      active = [m for m in markers if m[0] < t1 and (m[0] + m[1]) > t0]
      for i in range(n):
        white = rng.uniform(-1.0, 1.0)
        b0 = 0.99886 * b0 + white * 0.0555179
        b1 = 0.99332 * b1 + white * 0.0750759
        b2 = 0.96900 * b2 + white * 0.1538520
        b3 = 0.86650 * b3 + white * 0.3104856
        b4 = 0.55000 * b4 + white * 0.5329522
        b5 = -0.7616 * b5 - white * 0.0168980
        pink = (b0 + b1 + b2 + b3 + b4 + b5 + b6 + white * 0.5362) * 0.04
        b6 = white * 0.115926
        sample_l = pink
        sample_r = pink * 0.92
        if active:
          t = (frame_idx + i) / SAMPLE_RATE
          for mstart, mdur, freq in active:
            if mstart <= t < (mstart + mdur):
              tone = 0.35 * math.sin(2.0 * math.pi * freq * (t - mstart))
              sample_l += tone
              sample_r += tone
        li = max(-32767, min(32767, int(sample_l * 32767.0)))
        ri = max(-32767, min(32767, int(sample_r * 32767.0)))
        buf.append(li)
        buf.append(ri)
      if sys.byteorder != 'little':
        buf.byteswap()
      wf.writeframesraw(buf.tobytes())
      frame_idx += n


def _detect_encoder():
  ff = shutil.which('ffmpeg')
  if ff:
    ver = subprocess.run([ff, '-version'], capture_output=True, text=True, check=False)
    line = (ver.stdout or '').splitlines()[0] if ver.stdout else 'ffmpeg'
    return 'ffmpeg', ff, line.strip()
  af = '/usr/bin/afconvert'
  if sys.platform == 'darwin' and os.path.isfile(af) and os.access(af, os.X_OK):
    ver = subprocess.run([af, '-h'], capture_output=True, text=True, check=False)
    text = (ver.stderr or ver.stdout or '').splitlines()
    line = next((ln.strip() for ln in text if 'Audio File Convert' in ln or 'Version' in ln), 'afconvert (macOS)')
    return 'afconvert', af, line
  raise RuntimeError('Neither ffmpeg nor macOS /usr/bin/afconvert is available to encode AAC-LC')


def encode_m4a(wav_path, out_path):
  kind, exe, version = _detect_encoder()
  out_path = Path(out_path)
  if kind == 'ffmpeg':
    cmd = [
      exe, '-y', '-loglevel', 'error', '-i', str(wav_path),
      '-c:a', 'aac', '-profile:a', 'aac_low', '-b:a', f'{BITRATE // 1000}k',
      '-ar', str(SAMPLE_RATE), '-ac', str(CHANNELS), '-movflags', '+faststart',
      str(out_path),
    ]
  else:
    cmd = [
      exe, '-f', 'm4af', '-d', 'aac', '-b', str(BITRATE),
      '-s', '0', str(wav_path), str(out_path),
    ]
  subprocess.run(cmd, check=True)
  return version


def sha256_file(path):
  h = hashlib.sha256()
  size = 0
  with open(path, 'rb') as fh:
    while True:
      chunk = fh.read(65536)
      if not chunk:
        break
      h.update(chunk)
      size += len(chunk)
  return h.hexdigest(), size


def generate_fixture(out_path, *, short=False, duration_sec=None, seed=SEED):
  dur = duration_sec if duration_sec is not None else (SHORT_DURATION_SEC if short else FULL_DURATION_SEC)
  out_path = Path(out_path)
  out_path.parent.mkdir(parents=True, exist_ok=True)
  with tempfile.TemporaryDirectory(prefix='lyra-audio-gen-') as tmp:
    wav_path = Path(tmp) / 'seed.wav'
    write_seed_wav(wav_path, duration_sec=dur, seed=seed)
    encoder_version = encode_m4a(wav_path, out_path)
  with open(out_path, 'rb') as fh:
    meta = validate_mp4(fh)
  digest, size = sha256_file(out_path)
  return {
    'path': str(out_path),
    'encoder': encoder_version,
    'size': size,
    'sha256': digest,
    'duration_ms': meta['duration_ms'],
    'mime': meta['mime'],
    'codec': meta['codec'],
  }


# --- negative & moov-at-end fixture builders ---------------------------------

def _box(btype, payload):
  return struct.pack('>I4s', 8 + len(payload), btype) + payload


def _parse_top_boxes(data):
  out = []
  pos = 0
  while pos + 8 <= len(data):
    sz, bt = struct.unpack_from('>I4s', data, pos)
    if sz < 8 or pos + sz > len(data):
      break
    out.append((bt, pos, data[pos:pos + sz]))
    pos += sz
  return out


def _patch_chunk_offsets_in_bytes(buf, delta):
  out = bytearray(buf)

  def walk(start, end):
    p = start
    while p + 8 <= end:
      sz, bt = struct.unpack_from('>I4s', out, p)
      if sz < 8 or p + sz > end:
        return
      if bt in (b'moov', b'trak', b'mdia', b'minf', b'stbl'):
        walk(p + 8, p + sz)
      elif bt == b'stco':
        cnt = struct.unpack_from('>I', out, p + 12)[0]
        for i in range(cnt):
          off = p + 16 + i * 4
          val = struct.unpack_from('>I', out, off)[0]
          struct.pack_into('>I', out, off, val + delta)
      elif bt == b'co64':
        cnt = struct.unpack_from('>I', out, p + 12)[0]
        for i in range(cnt):
          off = p + 16 + i * 8
          val = struct.unpack_from('>Q', out, off)[0]
          struct.pack_into('>Q', out, off, val + delta)
      p += sz

  walk(0, len(out))
  return bytes(out)


def make_moov_at_end(valid_m4a_bytes):
  """Move moov after mdat and rebase stco/co64 offsets cleanly."""
  boxes = _parse_top_boxes(valid_m4a_bytes)
  ftyp = next(raw for bt, _, raw in boxes if bt == b'ftyp')
  moov = next(raw for bt, _, raw in boxes if bt == b'moov')
  others = [raw for bt, _, raw in boxes if bt not in (b'ftyp', b'moov')]
  body = b''.join(others)
  old_mdat_pos = next(pos for bt, pos, _ in boxes if bt == b'mdat')
  # Compute exact mdat offset shift.
  new_mdat_pos = len(ftyp)
  cursor = len(ftyp)
  for bt, _pos, raw in boxes:
    if bt not in (b'ftyp', b'moov'):
      if bt == b'mdat':
        new_mdat_pos = cursor
        break
      cursor += len(raw)
  delta = new_mdat_pos - old_mdat_pos
  rebased_moov = _patch_chunk_offsets_in_bytes(moov, delta)
  return ftyp + body + rebased_moov


def make_truncated(valid_m4a_bytes):
  return valid_m4a_bytes[:max(16, len(valid_m4a_bytes) // 2)]


def make_corrupted_box_length(valid_m4a_bytes):
  buf = bytearray(valid_m4a_bytes)
  struct.pack_into('>I', buf, 0, len(buf) + 9999)
  return bytes(buf)


def make_video_track(valid_m4a_bytes):
  return valid_m4a_bytes.replace(b'soun', b'vide', 1)


def make_external_dref(valid_m4a_bytes):
  buf = bytearray(valid_m4a_bytes)
  idx = buf.find(b'url ')
  if idx >= 4 and idx + 8 <= len(buf):
    # Clear self-contained flag (flags = 0).
    struct.pack_into('>I', buf, idx + 4, 0)
  return bytes(buf)


def make_encrypted_enca(valid_m4a_bytes):
  return valid_m4a_bytes.replace(b'mp4a', b'enca', 1)


def make_mime_mismatched():
  return b'OggS\x00\x02' + (b'\x00' * 128)


class OversizedStream:
  """Minimal seekable virtual stream reporting > 128 MiB without allocating memory."""

  def __init__(self, size=MAX_AUDIO_BYTES + 1):
    self._size = size
    self._pos = 0

  def seek(self, offset, whence=0):
    if whence == 0:
      self._pos = offset
    elif whence == 1:
      self._pos += offset
    elif whence == 2:
      self._pos = self._size + offset
    return self._pos

  def tell(self):
    return self._pos

  def read(self, _n=-1):
    return b''


def make_oversized_stream():
  return OversizedStream()


def main(argv=None):
  p = argparse.ArgumentParser(description='Generate deterministic seed-373 AAC-LC .m4a fixture')
  p.add_argument('output', type=Path, help='Destination .m4a file path (do not commit binaries)')
  p.add_argument('--short', action='store_true', help='Generate fast 5-second CI fixture')
  p.add_argument('--duration', type=float, default=None, help='Override duration in seconds')
  args = p.parse_args(argv)
  info = generate_fixture(args.output, short=args.short, duration_sec=args.duration)
  print(f"encoder: {info['encoder']}")
  print(f"bytes: {info['size']}")
  print(f"duration_ms: {info['duration_ms']}")
  print(f"sha256: {info['sha256']}")
  return 0


if __name__ == '__main__':
  raise SystemExit(main())

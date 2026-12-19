# =============================================================================
# mp4_validate.py: Pure-stdlib structural MP4 / AAC-LC (audio/mp4, mp4a.40.2)
# validator and duration extractor (Task #373 Stage 3).
# Never loads mdat payloads into memory.
# =============================================================================

import io
import struct

MAX_AUDIO_BYTES = 128 * 1024 * 1024
MAX_DURATION_MS = 86_400_000
MAX_BOX_DEPTH = 12
MAX_BOX_COUNT = 10_000
ALLOWED_BRANDS = frozenset((b'M4A ', b'M4B ', b'mp42', b'mp41', b'isom', b'iso2', b'iso5', b'iso6'))
FORBIDDEN_BOXES = frozenset((b'pssh', b'sinf', b'schm', b'schi', b'enca', b'encv', b'drmi'))
CONTAINER_BOXES = frozenset((b'moov', b'trak', b'mdia', b'minf', b'dinf', b'stbl', b'edts', b'udta', b'meta'))


class MP4ValidationError(ValueError):
  """Raised when an MP4/M4A file fails structural audio-only AAC-LC validation."""


def _read_exact(stream, n):
  data = stream.read(n)
  if len(data) != n:
    raise MP4ValidationError('unexpected end of file')
  return data


def _iter_boxes(stream, start, end, *, count_state, depth=0):
  if depth > MAX_BOX_DEPTH:
    raise MP4ValidationError('box nesting exceeds limit')
  pos = start
  while pos < end:
    count_state[0] += 1
    if count_state[0] > MAX_BOX_COUNT:
      raise MP4ValidationError('box count exceeds limit')
    if end - pos < 8:
      raise MP4ValidationError('truncated box header')
    stream.seek(pos)
    header = _read_exact(stream, 8)
    size32, btype = struct.unpack('>I4s', header)
    hdr_size = 8
    if size32 == 1:
      if end - pos < 16:
        raise MP4ValidationError('truncated extended box header')
      size = struct.unpack('>Q', _read_exact(stream, 8))[0]
      hdr_size = 16
      if size < 16:
        raise MP4ValidationError('invalid extended box size')
    elif size32 == 0:
      size = end - pos
    else:
      size = size32
      if size < 8:
        raise MP4ValidationError('invalid box size')
    box_end = pos + size
    if box_end > end:
      raise MP4ValidationError('box extends past parent boundary')
    yield btype, pos, pos + hdr_size, box_end
    pos = box_end


def _read_box_payload(stream, payload_start, box_end, limit=4 * 1024 * 1024):
  n = box_end - payload_start
  if n < 0 or n > limit:
    raise MP4ValidationError('metadata box exceeds safe size limit')
  stream.seek(payload_start)
  return _read_exact(stream, n)


def _read_descr_header(buf, pos, end):
  if pos >= end:
    raise MP4ValidationError('truncated descriptor tag in esds')
  tag = buf[pos]
  pos += 1
  length = 0
  for _ in range(4):
    if pos >= end:
      raise MP4ValidationError('truncated descriptor length in esds')
    b = buf[pos]
    pos += 1
    length = (length << 7) | (b & 0x7F)
    if not (b & 0x80):
      break
  else:
    raise MP4ValidationError('invalid descriptor length in esds')
  if pos + length > end:
    raise MP4ValidationError('descriptor extends past esds boundary')
  return tag, pos, pos + length


def _parse_esds_aac_lc(payload):
  if len(payload) < 4:
    raise MP4ValidationError('truncated esds box')
  pos = 4
  end = len(payload)
  tag, dstart, dend = _read_descr_header(payload, pos, end)
  if tag != 0x03:
    raise MP4ValidationError('esds missing ES_Descriptor')
  p = dstart + 2
  if p >= dend:
    raise MP4ValidationError('truncated ES_Descriptor header')
  flags = payload[p]
  p += 1
  if flags & 0x80:
    p += 2
  if flags & 0x40:
    if p >= dend:
      raise MP4ValidationError('truncated ES_Descriptor URL')
    p += 1 + payload[p]
  if flags & 0x20:
    p += 2
  if p > dend:
    raise MP4ValidationError('ES_Descriptor flags overflow')
  found_dec = False
  found_aac_lc = False
  while p < dend:
    ctag, cstart, cend = _read_descr_header(payload, p, dend)
    p = cend
    if ctag == 0x04:
      if cend - cstart < 13:
        raise MP4ValidationError('truncated DecoderConfigDescriptor')
      obj_type = payload[cstart]
      if obj_type != 0x40:
        raise MP4ValidationError('unsupported MPEG-4 objectTypeIndication (expected 0x40 AAC)')
      found_dec = True
      sp = cstart + 13
      while sp < cend:
        stag, sstart, send = _read_descr_header(payload, sp, cend)
        sp = send
        if stag == 0x05:
          if send - sstart < 2:
            raise MP4ValidationError('truncated AudioSpecificConfig')
          b0 = payload[sstart]
          aot = (b0 >> 3) & 0x1F
          if aot == 31:
            if send - sstart < 2:
              raise MP4ValidationError('truncated extended AudioObjectType')
            b1 = payload[sstart + 1]
            aot = 32 + (((b0 & 0x07) << 3) | (b1 >> 5))
          if aot != 2:
            raise MP4ValidationError('unsupported AAC AudioObjectType (expected 2 AAC-LC)')
          found_aac_lc = True
  if not found_dec or not found_aac_lc:
    raise MP4ValidationError('esds missing AAC-LC (mp4a.40.2) DecoderSpecificInfo')


def _parse_timescale_duration(payload, box_name):
  if len(payload) < 4:
    raise MP4ValidationError(f'truncated {box_name}')
  ver = payload[0]
  if ver == 0:
    if len(payload) < 20:
      raise MP4ValidationError(f'truncated {box_name} v0')
    timescale, duration = struct.unpack_from('>II', payload, 12)
  elif ver == 1:
    if len(payload) < 32:
      raise MP4ValidationError(f'truncated {box_name} v1')
    timescale, duration = struct.unpack_from('>IQ', payload, 20)
  else:
    raise MP4ValidationError(f'unsupported {box_name} version')
  if timescale <= 0:
    raise MP4ValidationError(f'invalid {box_name} timescale')
  return int((duration * 1000) // timescale) if duration > 0 else 0


def _parse_dref(payload):
  if len(payload) < 8:
    raise MP4ValidationError('truncated dref box')
  entry_count = struct.unpack_from('>I', payload, 4)[0]
  if entry_count < 1:
    raise MP4ValidationError('dref has no entries')
  pos = 8
  for _ in range(entry_count):
    if pos + 8 > len(payload):
      raise MP4ValidationError('truncated dref entry')
    size32, etype = struct.unpack_from('>I4s', payload, pos)
    if size32 < 12 or pos + size32 > len(payload):
      raise MP4ValidationError('invalid dref entry size')
    eflags = struct.unpack_from('>I', payload, pos + 8)[0] & 0x00FFFFFF
    if etype not in (b'url ', b'urn ') or not (eflags & 0x01):
      raise MP4ValidationError('external data references are forbidden')
    if etype == b'url ' and size32 > 12:
      raise MP4ValidationError('external URL data reference is forbidden')
    pos += size32


def _parse_stsd_mp4a(payload):
  if len(payload) < 8:
    raise MP4ValidationError('truncated stsd box')
  entry_count = struct.unpack_from('>I', payload, 4)[0]
  if entry_count != 1:
    raise MP4ValidationError('stsd must contain strictly one mp4a entry')
  pos = 8
  if pos + 8 > len(payload):
    raise MP4ValidationError('truncated stsd entry')
  esize, etype = struct.unpack_from('>I4s', payload, pos)
  if esize < 36 or pos + esize > len(payload):
    raise MP4ValidationError('invalid stsd entry size')
  if etype in FORBIDDEN_BOXES:
    raise MP4ValidationError('encrypted audio tracks are forbidden')
  if etype != b'mp4a':
    raise MP4ValidationError('unsupported audio sample entry (expected mp4a)')
  entry = payload[pos + 8:pos + esize]
  if len(entry) < 28:
    raise MP4ValidationError('truncated mp4a sample entry')
  ver = struct.unpack_from('>H', entry, 8)[0]
  if ver == 0:
    channels = struct.unpack_from('>H', entry, 16)[0]
    sample_rate = struct.unpack_from('>I', entry, 24)[0] >> 16
    child_pos = 28
  elif ver == 1:
    if len(entry) < 44:
      raise MP4ValidationError('truncated mp4a v1 sample entry')
    channels = struct.unpack_from('>H', entry, 16)[0]
    sample_rate = struct.unpack_from('>I', entry, 24)[0] >> 16
    child_pos = 44
  elif ver == 2:
    if len(entry) < 64:
      raise MP4ValidationError('truncated mp4a v2 sample entry')
    sr_float = struct.unpack_from('>d', entry, 36)[0]
    channels = struct.unpack_from('>I', entry, 44)[0]
    sample_rate = int(round(sr_float)) if sr_float > 0 else 0
    child_pos = 64
  else:
    raise MP4ValidationError('unsupported mp4a sample entry version')

  found_esds = False
  p = child_pos
  end = len(entry)
  while p < end:
    if p + 8 > end:
      raise MP4ValidationError('truncated mp4a child box')
    csize, ctype = struct.unpack_from('>I4s', entry, p)
    if csize < 8 or p + csize > end:
      raise MP4ValidationError('invalid mp4a child box size')
    if ctype in FORBIDDEN_BOXES:
      raise MP4ValidationError('encrypted audio metadata is forbidden')
    if ctype == b'esds':
      _parse_esds_aac_lc(entry[p + 8:p + csize])
      found_esds = True
    p += csize
  if not found_esds:
    raise MP4ValidationError('mp4a entry missing esds box')
  return sample_rate, channels


def _parse_stsz(payload):
  if len(payload) < 12:
    raise MP4ValidationError('truncated stsz box')
  sample_size, sample_count = struct.unpack_from('>II', payload, 4)
  if sample_count <= 0:
    raise MP4ValidationError('stsz has zero samples')
  if sample_size > 0:
    return [sample_size] * sample_count
  if len(payload) < 12 + sample_count * 4:
    raise MP4ValidationError('truncated stsz entry table')
  return list(struct.unpack_from(f'>{sample_count}I', payload, 12))


def _parse_stsc(payload):
  if len(payload) < 8:
    raise MP4ValidationError('truncated stsc box')
  count = struct.unpack_from('>I', payload, 4)[0]
  if count <= 0 or len(payload) < 8 + count * 12:
    raise MP4ValidationError('invalid or truncated stsc table')
  entries = []
  prev_first = 0
  for i in range(count):
    first, spc, sdi = struct.unpack_from('>III', payload, 8 + i * 12)
    if first < 1 or first <= prev_first or spc < 1 or sdi < 1:
      raise MP4ValidationError('invalid stsc entry')
    prev_first = first
    entries.append((first, spc))
  return entries


def _parse_chunk_offsets(payload, is_64):
  if len(payload) < 8:
    raise MP4ValidationError('truncated chunk offset box')
  count = struct.unpack_from('>I', payload, 4)[0]
  if count <= 0:
    raise MP4ValidationError('empty chunk offset table')
  width = 8 if is_64 else 4
  if len(payload) < 8 + count * width:
    raise MP4ValidationError('truncated chunk offset table')
  fmt = 'Q' if is_64 else 'I'
  return list(struct.unpack_from(f'>{count}{fmt}', payload, 8))


def _validate_sample_ranges(sample_sizes, stsc, chunk_offsets, mdat_ranges):
  n_chunks = len(chunk_offsets)
  sample_idx = 0
  total_samples = len(sample_sizes)
  for i, (first_chunk, spc) in enumerate(stsc):
    next_first = stsc[i + 1][0] if i + 1 < len(stsc) else n_chunks + 1
    if first_chunk > n_chunks:
      raise MP4ValidationError('stsc references chunk beyond offset table')
    for chunk_idx in range(first_chunk - 1, min(next_first - 1, n_chunks)):
      end_sample = sample_idx + spc
      if end_sample > total_samples:
        raise MP4ValidationError('stsc sample count exceeds stsz')
      chunk_bytes = sum(sample_sizes[sample_idx:end_sample])
      start = chunk_offsets[chunk_idx]
      end = start + chunk_bytes
      if chunk_bytes <= 0 or not any(ms <= start and end <= me for ms, me in mdat_ranges):
        raise MP4ValidationError('sample chunk offset falls outside mdat')
      sample_idx = end_sample
  if sample_idx != total_samples:
    raise MP4ValidationError('stsz sample count does not match stsc/chunk table')


def _scan_forbidden_boxes(stream, start, end, count_state, depth):
  for btype, _bpos, pstart, bend in _iter_boxes(stream, start, end, count_state=count_state, depth=depth):
    if btype in FORBIDDEN_BOXES:
      raise MP4ValidationError(f'forbidden box {btype.decode("ascii", "replace")} detected')
    if btype in CONTAINER_BOXES:
      inner_start = pstart + 4 if btype == b'meta' else pstart
      if inner_start <= bend:
        _scan_forbidden_boxes(stream, inner_start, bend, count_state, depth + 1)


def validate_mp4(source, *, max_bytes=MAX_AUDIO_BYTES):
  """Validate a structural MP4/AAC-LC audio-only stream or bytes object.

  Returns metadata dict with size, mime, codec, duration_ms, sample_count, sample_rate, channels.
  """
  if isinstance(source, (bytes, bytearray, memoryview)):
    stream = io.BytesIO(source)
  else:
    stream = source
  stream.seek(0, io.SEEK_END)
  file_size = stream.tell()
  if file_size <= 0:
    raise MP4ValidationError('empty file')
  if file_size > max_bytes:
    raise MP4ValidationError('file exceeds maximum allowed size')

  count_state = [0]
  top_boxes = list(_iter_boxes(stream, 0, file_size, count_state=count_state, depth=0))
  if not top_boxes or top_boxes[0][0] != b'ftyp':
    raise MP4ValidationError('file must begin with an ftyp box')

  ftyp_payload = _read_box_payload(stream, top_boxes[0][2], top_boxes[0][3], limit=4096)
  if len(ftyp_payload) < 8:
    raise MP4ValidationError('truncated ftyp box')
  major = ftyp_payload[:4]
  compat = [ftyp_payload[i:i + 4] for i in range(8, len(ftyp_payload) - (len(ftyp_payload) % 4), 4)]
  if major not in ALLOWED_BRANDS and not any(b in ALLOWED_BRANDS for b in compat):
    raise MP4ValidationError('unsupported MP4 brand (expected audio/mp4 compatible brand)')

  moov_boxes = []
  mdat_ranges = []
  for btype, _bpos, pstart, bend in top_boxes:
    if btype in FORBIDDEN_BOXES:
      raise MP4ValidationError('encrypted/DRM MP4 content is forbidden')
    if btype == b'moov':
      moov_boxes.append((pstart, bend))
    elif btype == b'mdat':
      if bend > pstart:
        mdat_ranges.append((pstart, bend))
    elif btype in CONTAINER_BOXES:
      _scan_forbidden_boxes(stream, pstart + (4 if btype == b'meta' else 0), bend, count_state, 1)

  if len(moov_boxes) != 1:
    raise MP4ValidationError('file must contain strictly one moov box')
  if not mdat_ranges:
    raise MP4ValidationError('file must contain non-empty mdat box')

  moov_start, moov_end = moov_boxes[0]
  _scan_forbidden_boxes(stream, moov_start, moov_end, count_state, 1)

  mvhd_dur = None
  traks = []
  for btype, _bpos, pstart, bend in _iter_boxes(stream, moov_start, moov_end, count_state=count_state, depth=1):
    if btype == b'mvhd':
      mvhd_dur = _parse_timescale_duration(_read_box_payload(stream, pstart, bend), 'mvhd')
    elif btype == b'trak':
      traks.append((pstart, bend))
  if mvhd_dur is None:
    raise MP4ValidationError('moov missing mvhd box')
  if len(traks) != 1:
    raise MP4ValidationError('file must contain strictly one audio track')

  mdia_list = [
    (ps, be) for bt, _bp, ps, be in _iter_boxes(stream, traks[0][0], traks[0][1], count_state=count_state, depth=2)
    if bt == b'mdia'
  ]
  if len(mdia_list) != 1:
    raise MP4ValidationError('trak must contain strictly one mdia box')

  mdhd_dur = None
  handler = None
  minf_list = []
  for btype, _bpos, pstart, bend in _iter_boxes(stream, mdia_list[0][0], mdia_list[0][1], count_state=count_state, depth=3):
    if btype == b'mdhd':
      mdhd_dur = _parse_timescale_duration(_read_box_payload(stream, pstart, bend), 'mdhd')
    elif btype == b'hdlr':
      hp = _read_box_payload(stream, pstart, bend)
      if len(hp) < 12:
        raise MP4ValidationError('truncated hdlr box')
      handler = hp[8:12]
    elif btype == b'minf':
      minf_list.append((pstart, bend))

  if handler != b'soun':
    raise MP4ValidationError('track handler must be soun (video/data tracks forbidden)')
  if len(minf_list) != 1:
    raise MP4ValidationError('mdia must contain strictly one minf box')

  dinf_list = []
  stbl_list = []
  for btype, _bpos, pstart, bend in _iter_boxes(stream, minf_list[0][0], minf_list[0][1], count_state=count_state, depth=4):
    if btype == b'dinf':
      dinf_list.append((pstart, bend))
    elif btype == b'stbl':
      stbl_list.append((pstart, bend))
  if len(dinf_list) != 1 or len(stbl_list) != 1:
    raise MP4ValidationError('minf must contain strictly one dinf and one stbl box')

  dref_seen = False
  for btype, _bpos, pstart, bend in _iter_boxes(stream, dinf_list[0][0], dinf_list[0][1], count_state=count_state, depth=5):
    if btype == b'dref':
      _parse_dref(_read_box_payload(stream, pstart, bend))
      dref_seen = True
  if not dref_seen:
    raise MP4ValidationError('dinf missing dref box')

  sample_rate = channels = 0
  stsd_seen = False
  sample_sizes = None
  stsc = None
  chunk_offsets = None
  for btype, _bpos, pstart, bend in _iter_boxes(stream, stbl_list[0][0], stbl_list[0][1], count_state=count_state, depth=5):
    if btype == b'stsd':
      sample_rate, channels = _parse_stsd_mp4a(_read_box_payload(stream, pstart, bend))
      stsd_seen = True
    elif btype == b'stsz':
      sample_sizes = _parse_stsz(_read_box_payload(stream, pstart, bend))
    elif btype == b'stsc':
      stsc = _parse_stsc(_read_box_payload(stream, pstart, bend))
    elif btype == b'stco':
      chunk_offsets = _parse_chunk_offsets(_read_box_payload(stream, pstart, bend), False)
    elif btype == b'co64':
      chunk_offsets = _parse_chunk_offsets(_read_box_payload(stream, pstart, bend), True)

  if not stsd_seen or sample_sizes is None or stsc is None or chunk_offsets is None:
    raise MP4ValidationError('stbl missing required sample table boxes')
  _validate_sample_ranges(sample_sizes, stsc, chunk_offsets, mdat_ranges)

  duration_ms = mdhd_dur if (mdhd_dur is not None and mdhd_dur > 0) else mvhd_dur
  if not 1 <= duration_ms <= MAX_DURATION_MS:
    raise MP4ValidationError('audio duration out of range')
  return {
    'size': file_size,
    'mime': 'audio/mp4',
    'codec': 'mp4a.40.2',
    'duration_ms': duration_ms,
    'sample_count': len(sample_sizes),
    'sample_rate': sample_rate,
    'channels': channels,
  }

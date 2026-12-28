// Task #373: lazy host-managed P2P audio transfer, MP4/AAC-LC validation, incremental SHA-256,
// per-account IndexedDB cache, and native .lw-card inline audio strip.
// Loaded only on explicit audio interaction so ordinary widgets incur zero WebRTC/IDB/polling cost.
(function (root) {
  'use strict';

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var MAX_AUDIO_BYTES = 134217728;       // 128 MiB
  var SOFT_CACHE_BUDGET = 268435456;     // 256 MiB per-account soft cap
  var ACK_INTERVAL_BYTES = 524288;       // 512 KiB cumulative ACK step
  var MAX_UNACKED_BYTES = 4194304;       // 4 MiB in-flight ceiling
  var MAX_DATA_FRAME = 16384;            // 16 KiB including 16-byte LYA1 header
  var HEADER_BYTES = 16;
  var MAX_DATA_PAYLOAD = MAX_DATA_FRAME - HEADER_BYTES;
  var CONTROL_MAX_BYTES = 4096;
  var SETUP_TIMEOUT_MS = 24000;
  var DIRECT_GATHER_TIMEOUT_MS = 8000;
  var DIRECT_CONNECT_TIMEOUT_MS = 8000;
  var STALL_TIMEOUT_MS = 30000;
  var BUFFERED_HIGH_WATER = 1048576;     // 1 MiB
  var BUFFERED_LOW_WATER = 262144;       // 256 KiB
  var MAX_ICE_URLS = 8;
  var MAX_TURN_URLS = 4;
  var MAX_SDP_BYTES = 16384;
  var MAX_CANDIDATE_BYTES = 1024;
  var MAX_CANDIDATES = 50;
  var MAX_MP4_BOXES = 256;
  var MAX_MP4_DEPTH = 12;
  var CHANNEL_LABEL = 'lyra-audio-v1';
  var PROTOCOL_VERSION = 1;
  var MAGIC_0 = 0x4c; // L
  var MAGIC_1 = 0x59; // Y
  var MAGIC_2 = 0x41; // A
  var MAGIC_3 = 0x31; // 1
  var IP_NOTICE_PREFIX = 'lyra.audio.ipNotice.v1:';
  var DB_PREFIX = 'lyra-audio-v1-';

  var STATES = Object.freeze({
    UNCACHED: 'uncached',
    CONNECTING: 'connecting',
    TRANSFERRING: 'transferring',
    VERIFYING: 'verifying',
    READY: 'ready',
    CACHED: 'cached',
    SENDER_UNAVAILABLE: 'sender_unavailable',
    DIRECT_FAILED: 'direct_failed',
    ACCESS_DENIED: 'access_denied',
    STORAGE_UNAVAILABLE: 'storage_unavailable',
    UNSUPPORTED_FORMAT: 'unsupported_format',
  });

  var ALLOWED_BRANDS = {
    'M4A ': true, 'M4B ': true, mp41: true, mp42: true,
    isom: true, iso2: true, iso5: true, iso6: true,
  };
  var ENCRYPTED_BOXES = {
    encv: true, enca: true, sinf: true, schm: true, schi: true,
    tenc: true, saiz: true, saio: true, senc: true, pssh: true,
  };
  var FORBIDDEN_MANIFEST_KEYS = {
    filename: true, fileName: true, path: true, filePath: true, file_path: true,
  };
  var ALLOWED_SDP_CAND_TYPES = { host: true, srflx: true };
  var ALLOWED_LIVE_CAND_TYPES = { host: true, srflx: true, prflx: true };
  var RELAY_ELIGIBLE_REASONS = { ice_failed: true, ice_timeout: true };
  var VIEWER_SIGNAL_REASONS = {
    ice_failed: true, ice_timeout: true, dtls_failed: true, answer_timeout: true,
    setup_timeout: true, stall_timeout: true, integrity_failed: true, invalid_mp4: true,
    bad_offer_sdp: true, bad_answer_sdp: true, unexpected_channel: true, protocol_error: true,
    data_error: true, pair_non_direct: true, relay_or_unknown_pair: true, viewer_cancelled: true,
    source_rejected: true, source_offline: true, restart: true, retry: true,
    denied: true, session_failed: true, transfer_aborted: true, sender_cancelled: true,
  };
  var SHA256_RE = /^[0-9a-f]{64}$/;
  var STUN_URL_RE = /^stuns?:(?:\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]+)(?::([1-9][0-9]{0,4}))?$/i;
  var TURN_URL_RE = /^(turns?):(\[[0-9a-fA-F:]+\]|[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)(?::([1-9][0-9]{0,4}))?(?:\?transport=(udp|tcp))?$/i;
  var MDNS_UUID4_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.local$/i;
  var IPV4_RE = /^(?:(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])\.){3}(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])$/;
  var IPV6_RE = /^[0-9a-fA-F:]+$/;

  // ---- UTF-8 helpers (zero external dependencies) ---------------------------------------------
  var enc = typeof TextEncoder !== 'undefined' ? new TextEncoder() : null;
  var dec = typeof TextDecoder !== 'undefined' ? new TextDecoder('utf-8', { fatal: true }) : null;

  function utf8Encode(str) {
    if (enc) return enc.encode(str);
    var out = [];
    for (var i = 0; i < str.length; i++) {
      var c = str.charCodeAt(i);
      if (c < 0x80) out.push(c);
      else if (c < 0x800) out.push(0xc0 | (c >> 6), 0x80 | (c & 0x3f));
      else if (c >= 0xd800 && c <= 0xdbff && i + 1 < str.length) {
        var c2 = str.charCodeAt(++i);
        var cp = 0x10000 + (((c & 0x3ff) << 10) | (c2 & 0x3ff));
        out.push(0xf0 | (cp >> 18), 0x80 | ((cp >> 12) & 0x3f), 0x80 | ((cp >> 6) & 0x3f), 0x80 | (cp & 0x3f));
      } else out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 0x3f), 0x80 | (c & 0x3f));
    }
    return new Uint8Array(out);
  }

  function utf8Decode(u8) {
    if (dec) return dec.decode(u8);
    var s = '';
    for (var i = 0; i < u8.length; i++) {
      var b0 = u8[i];
      if (b0 < 0x80) s += String.fromCharCode(b0);
      else if ((b0 & 0xe0) === 0xc0 && i + 1 < u8.length) {
        s += String.fromCharCode(((b0 & 0x1f) << 6) | (u8[++i] & 0x3f));
      } else if ((b0 & 0xf0) === 0xe0 && i + 2 < u8.length) {
        s += String.fromCharCode(((b0 & 0x0f) << 12) | ((u8[++i] & 0x3f) << 6) | (u8[++i] & 0x3f));
      } else throw new Error('Invalid UTF-8');
    }
    return s;
  }

  function toU8(input) {
    if (input instanceof Uint8Array) return input;
    if (input instanceof ArrayBuffer) return new Uint8Array(input);
    if (ArrayBuffer.isView(input)) return new Uint8Array(input.buffer, input.byteOffset, input.byteLength);
    throw new TypeError('Expected Uint8Array or ArrayBuffer');
  }

  // ---- Pinned local incremental SHA-256 (FIPS 180-4) ------------------------------------------
  var SHA_K = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
  ]);

  function createSha256() {
    var h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a;
    var h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
    var buf = new Uint8Array(64);
    var w = new Uint32Array(64);
    var bufLen = 0;
    var totalLo = 0;
    var totalHi = 0;
    var done = false;
    var cachedHex = null;

    function compress(src, off) {
      var i;
      for (i = 0; i < 16; i++) {
        var j = off + i * 4;
        w[i] = ((src[j] << 24) | (src[j + 1] << 16) | (src[j + 2] << 8) | src[j + 3]) >>> 0;
      }
      for (i = 16; i < 64; i++) {
        var x = w[i - 15], y = w[i - 2];
        var s0 = ((x >>> 7) | (x << 25)) ^ ((x >>> 18) | (x << 14)) ^ (x >>> 3);
        var s1 = ((y >>> 17) | (y << 15)) ^ ((y >>> 19) | (y << 13)) ^ (y >>> 10);
        w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
      }
      var a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
      for (i = 0; i < 64; i++) {
        var S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
        var ch = (e & f) ^ (~e & g);
        var temp1 = (h + S1 + ch + SHA_K[i] + w[i]) >>> 0;
        var S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
        var maj = (a & b) ^ (a & c) ^ (b & c);
        var temp2 = (S0 + maj) >>> 0;
        h = g; g = f; f = e; e = (d + temp1) >>> 0;
        d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
      }
      h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
      h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
    }

    function update(input) {
      if (done) throw new Error('SHA-256 already finalized');
      var data = typeof input === 'string' ? utf8Encode(input) : toU8(input);
      var len = data.length;
      if (!len) return api;
      var newLo = (totalLo + len) >>> 0;
      if (newLo < totalLo) totalHi = (totalHi + 1) >>> 0;
      totalLo = newLo;
      var off = 0;
      if (bufLen > 0) {
        var need = 64 - bufLen;
        if (len < need) {
          buf.set(data, bufLen);
          bufLen += len;
          return api;
        }
        buf.set(data.subarray(0, need), bufLen);
        compress(buf, 0);
        off = need;
        bufLen = 0;
      }
      while (off + 64 <= len) {
        compress(data, off);
        off += 64;
      }
      if (off < len) {
        buf.set(data.subarray(off), 0);
        bufLen = len - off;
      }
      return api;
    }

    function finalize() {
      if (done) return;
      done = true;
      var bitLo = (totalLo << 3) >>> 0;
      var bitHi = ((totalHi << 3) | (totalLo >>> 29)) >>> 0;
      buf[bufLen++] = 0x80;
      if (bufLen > 56) {
        while (bufLen < 64) buf[bufLen++] = 0;
        compress(buf, 0);
        bufLen = 0;
      }
      while (bufLen < 56) buf[bufLen++] = 0;
      buf[56] = (bitHi >>> 24) & 0xff;
      buf[57] = (bitHi >>> 16) & 0xff;
      buf[58] = (bitHi >>> 8) & 0xff;
      buf[59] = bitHi & 0xff;
      buf[60] = (bitLo >>> 24) & 0xff;
      buf[61] = (bitLo >>> 16) & 0xff;
      buf[62] = (bitLo >>> 8) & 0xff;
      buf[63] = bitLo & 0xff;
      compress(buf, 0);
    }

    function hex32(v) {
      return (v >>> 0).toString(16).padStart(8, '0');
    }

    function digestHex() {
      if (cachedHex !== null) return cachedHex;
      finalize();
      cachedHex = hex32(h0) + hex32(h1) + hex32(h2) + hex32(h3) + hex32(h4) + hex32(h5) + hex32(h6) + hex32(h7);
      return cachedHex;
    }

    var api = { update: update, digestHex: digestHex };
    return api;
  }

  function sha256Hex(input) {
    return createSha256().update(input).digestHex();
  }

  // ---- Structural MP4 / AAC-LC validator ------------------------------------------------------
  function u32be(u8, off) {
    return ((u8[off] << 24) | (u8[off + 1] << 16) | (u8[off + 2] << 8) | u8[off + 3]) >>> 0;
  }
  function u16be(u8, off) {
    return ((u8[off] << 8) | u8[off + 1]) >>> 0;
  }
  function u64be(u8, off) {
    var hi = u32be(u8, off);
    var lo = u32be(u8, off + 4);
    if (hi > 0x1fffff) return -1; // Exceeds Number.MAX_SAFE_INTEGER
    return hi * 4294967296 + lo;
  }
  function fourcc(u8, off) {
    return String.fromCharCode(u8[off], u8[off + 1], u8[off + 2], u8[off + 3]);
  }
  function failMp4(code, reason) {
    return { ok: false, code: code, reason: reason };
  }

  function readBoxHeader(u8, pos, end, allowZeroToEnd) {
    if (pos + 8 > end) return null;
    var size = u32be(u8, pos);
    var type = fourcc(u8, pos + 4);
    var hdr = 8;
    var total = size;
    if (size === 1) {
      if (pos + 16 > end) return null;
      total = u64be(u8, pos + 8);
      if (total < 16) return null;
      hdr = 16;
    } else if (size === 0) {
      if (!allowZeroToEnd) return null;
      total = end - pos;
    } else if (size < 8) {
      return null;
    }
    if (total < hdr || pos + total > end) return null;
    return { type: type, start: pos, dataStart: pos + hdr, end: pos + total, size: total, hdr: hdr };
  }

  function readChildren(u8, start, end, state) {
    var list = [];
    var pos = start;
    while (pos < end) {
      if (++state.boxes > MAX_MP4_BOXES) throw { code: 'bad_structure', reason: 'Too many MP4 boxes' };
      var box = readBoxHeader(u8, pos, end, false);
      if (!box) throw { code: 'bad_structure', reason: 'Malformed MP4 box bounds' };
      list.push(box);
      pos = box.end;
    }
    return list;
  }

  function scanForEncrypted(u8, start, end, depth, state) {
    if (depth > MAX_MP4_DEPTH) throw { code: 'bad_structure', reason: 'MP4 nesting too deep' };
    var pos = start;
    while (pos < end) {
      if (++state.boxes > MAX_MP4_BOXES) throw { code: 'bad_structure', reason: 'Too many MP4 boxes' };
      var box = readBoxHeader(u8, pos, end, false);
      if (!box) throw { code: 'bad_structure', reason: 'Malformed MP4 box bounds' };
      if (ENCRYPTED_BOXES[box.type]) throw { code: 'encrypted_track', reason: 'Encrypted MP4 content is not supported' };
      if (box.type === 'sinf' || box.type === 'moof') {
        throw { code: 'encrypted_track', reason: 'Unsupported protected or fragmented box' };
      }
      if (box.type === 'stsd' && box.dataStart + 8 <= box.end) {
        var cnt = u32be(u8, box.dataStart + 4);
        var p = box.dataStart + 8;
        for (var i = 0; i < cnt && p < box.end; i++) {
          var ent = readBoxHeader(u8, p, box.end, false);
          if (!ent) throw { code: 'bad_structure', reason: 'Malformed stsd entry' };
          if (ENCRYPTED_BOXES[ent.type]) throw { code: 'encrypted_track', reason: 'Encrypted sample entry' };
          var bodyOff = (ent.type === 'mp4a' && ent.dataStart + 28 <= ent.end)
            ? (u16be(u8, ent.dataStart + 8) === 1 ? ent.dataStart + 44 : ent.dataStart + 28)
            : ent.end;
          if (bodyOff < ent.end) scanForEncrypted(u8, bodyOff, ent.end, depth + 1, state);
          p = ent.end;
        }
      }
      pos = box.end;
    }
  }

  function readDescLen(u8, pos, end) {
    var val = 0;
    for (var i = 0; i < 4; i++) {
      if (pos >= end) return null;
      var b = u8[pos++];
      val = (val << 7) | (b & 0x7f);
      if ((b & 0x80) === 0) return { len: val, next: pos };
    }
    return null;
  }

  function parseEsdsAacLc(u8, start, end) {
    if (start + 4 > end) return failMp4('bad_structure', 'Truncated esds box');
    var ver = u8[start];
    if (ver !== 0) return failMp4('unsupported_codec', 'Unsupported esds version');
    var pos = start + 4;
    if (pos >= end || u8[pos++] !== 0x03) return failMp4('unsupported_codec', 'Missing ES_Descriptor');
    var esInfo = readDescLen(u8, pos, end);
    if (!esInfo || esInfo.next + esInfo.len > end || esInfo.len < 3) return failMp4('bad_structure', 'Invalid ES_Descriptor length');
    pos = esInfo.next;
    var esEnd = pos + esInfo.len;
    pos += 2; // ES_ID
    var esFlags = u8[pos++];
    if ((esFlags & 0x80) !== 0) pos += 2; // dependsOn_ES_ID
    if ((esFlags & 0x40) !== 0) return failMp4('external_data_ref', 'ES_Descriptor URL flag is forbidden');
    if ((esFlags & 0x20) !== 0) pos += 2; // OCR_ES_Id
    if (pos > esEnd) return failMp4('bad_structure', 'Truncated ES_Descriptor');

    var dcdOk = false;
    var aacOk = false;
    var freqIdx = -1;
    while (pos < esEnd) {
      var tag = u8[pos++];
      var dl = readDescLen(u8, pos, esEnd);
      if (!dl || dl.next + dl.len > esEnd) return failMp4('bad_structure', 'Invalid esds sub-descriptor');
      var dStart = dl.next;
      var dEnd = dStart + dl.len;
      if (tag === 0x04) {
        if (dl.len < 13) return failMp4('bad_structure', 'Truncated DecoderConfigDescriptor');
        var oti = u8[dStart];
        var streamType = u8[dStart + 1] >>> 2;
        if (oti !== 0x40 || streamType !== 0x05) {
          return failMp4('unsupported_codec', 'Only MPEG-4 AAC-LC audio is supported');
        }
        dcdOk = true;
        var sp = dStart + 13;
        while (sp < dEnd) {
          var stag = u8[sp++];
          var sdl = readDescLen(u8, sp, dEnd);
          if (!sdl || sdl.next + sdl.len > dEnd) return failMp4('bad_structure', 'Invalid DecoderSpecificInfo');
          if (stag === 0x05) {
            if (sdl.len < 2) return failMp4('unsupported_codec', 'Truncated AudioSpecificConfig');
            var b0 = u8[sdl.next];
            var b1 = u8[sdl.next + 1];
            var aot = (b0 >>> 3) & 0x1f;
            if (aot !== 2) return failMp4('unsupported_codec', 'Only AAC-LC (audioObjectType 2) is supported');
            freqIdx = ((b0 & 0x07) << 1) | ((b1 >>> 7) & 0x01);
            if (freqIdx > 12 && freqIdx !== 15) return failMp4('unsupported_codec', 'Invalid AAC sampling frequency index');
            if (freqIdx === 15 && sdl.len < 5) return failMp4('bad_structure', 'Truncated explicit AAC sample rate');
            aacOk = true;
          }
          sp = sdl.next + sdl.len;
        }
      }
      pos = dEnd;
    }
    if (!dcdOk || !aacOk) return failMp4('unsupported_codec', 'Missing AAC-LC AudioSpecificConfig');
    return { ok: true, freqIdx: freqIdx };
  }

  function validateMp4Structure(ftypBytes, moovBytes, mdatRanges, fileSize, maxBytes) {
    var limit = typeof maxBytes === 'number' && maxBytes > 0 ? maxBytes : MAX_AUDIO_BYTES;
    if (fileSize > limit) return failMp4('oversized', 'Audio file exceeds the 128 MiB limit');
    if (fileSize < 24 || !ftypBytes || !moovBytes) return failMp4('truncated', 'MP4 file is incomplete');

    // Validate ftyp payload (8 bytes header + >= 8 bytes brand fields, multiple of 4).
    var ftypBox = readBoxHeader(ftypBytes, 0, ftypBytes.length, false);
    if (!ftypBox || ftypBox.type !== 'ftyp') return failMp4('invalid_magic', 'First box must be ftyp');
    var ftypPayload = ftypBox.end - ftypBox.dataStart;
    if (ftypPayload < 8 || (ftypPayload % 4) !== 0) return failMp4('bad_structure', 'Invalid ftyp payload');
    var majorBrand = fourcc(ftypBytes, ftypBox.dataStart);
    var brandOk = !!ALLOWED_BRANDS[majorBrand];
    for (var bi = ftypBox.dataStart + 8; bi + 4 <= ftypBox.end; bi += 4) {
      if (ALLOWED_BRANDS[fourcc(ftypBytes, bi)]) brandOk = true;
    }
    if (!brandOk) return failMp4('unsupported_container', 'Unsupported MP4 brand');

    if (!mdatRanges.length) return failMp4('bad_structure', 'Missing mdat box');
    var totalMdatBytes = 0;
    for (var mi = 0; mi < mdatRanges.length; mi++) {
      var mr = mdatRanges[mi];
      if (mr.end <= mr.start) return failMp4('bad_structure', 'Empty mdat box');
      totalMdatBytes += (mr.end - mr.start);
    }

    var state = { boxes: 0 };
    var moovBox = readBoxHeader(moovBytes, 0, moovBytes.length, false);
    if (!moovBox || moovBox.type !== 'moov') return failMp4('bad_structure', 'Missing moov box');

    var moovKids;
    try { moovKids = readChildren(moovBytes, moovBox.dataStart, moovBox.end, state); }
    catch (err) { return failMp4(err.code || 'bad_structure', err.reason || 'Malformed moov'); }

    var mvhd = null;
    var traks = [];
    for (var ki = 0; ki < moovKids.length; ki++) {
      var mk = moovKids[ki];
      if (ENCRYPTED_BOXES[mk.type]) return failMp4('encrypted_track', 'Encrypted MP4 metadata is not supported');
      if (mk.type === 'mvhd') {
        if (mvhd) return failMp4('bad_structure', 'Multiple mvhd boxes');
        mvhd = mk;
      } else if (mk.type === 'trak') {
        traks.push(mk);
      }
    }
    if (!mvhd) return failMp4('bad_structure', 'Missing mvhd box');
    var mvhdVer = moovBytes[mvhd.dataStart];
    var mvhdTs = 0, mvhdDur = 0;
    if (mvhdVer === 0) {
      if (mvhd.dataStart + 20 > mvhd.end) return failMp4('bad_structure', 'Truncated mvhd box');
      mvhdTs = u32be(moovBytes, mvhd.dataStart + 12);
      mvhdDur = u32be(moovBytes, mvhd.dataStart + 16);
    } else if (mvhdVer === 1) {
      if (mvhd.dataStart + 32 > mvhd.end) return failMp4('bad_structure', 'Truncated mvhd box');
      mvhdTs = u32be(moovBytes, mvhd.dataStart + 20);
      mvhdDur = u64be(moovBytes, mvhd.dataStart + 24);
    } else {
      return failMp4('bad_structure', 'Unsupported mvhd version');
    }
    if (!mvhdTs || mvhdDur < 0) return failMp4('bad_structure', 'Invalid mvhd timescale');
    var durationMs = Math.round((mvhdDur / mvhdTs) * 1000);

    if (traks.length === 0) return failMp4('no_track', 'MP4 has no tracks');
    if (traks.length > 1) return failMp4('multi_track', 'Only single-track audio MP4 files are supported');

    var trakKids, mdia = null;
    try { trakKids = readChildren(moovBytes, traks[0].dataStart, traks[0].end, state); }
    catch (err) { return failMp4(err.code || 'bad_structure', err.reason || 'Malformed trak'); }
    for (var ti = 0; ti < trakKids.length; ti++) {
      if (ENCRYPTED_BOXES[trakKids[ti].type]) return failMp4('encrypted_track', 'Encrypted track box');
      if (trakKids[ti].type === 'mdia') mdia = trakKids[ti];
    }
    if (!mdia) return failMp4('bad_structure', 'Missing mdia box');

    var mdiaKids, hdlr = null, mdhd = null, minf = null;
    try { mdiaKids = readChildren(moovBytes, mdia.dataStart, mdia.end, state); }
    catch (err) { return failMp4(err.code || 'bad_structure', err.reason || 'Malformed mdia'); }
    for (var di = 0; di < mdiaKids.length; di++) {
      var dk = mdiaKids[di];
      if (dk.type === 'hdlr') hdlr = dk;
      else if (dk.type === 'mdhd') mdhd = dk;
      else if (dk.type === 'minf') minf = dk;
    }
    if (!hdlr || hdlr.dataStart + 12 > hdlr.end) return failMp4('bad_structure', 'Missing or truncated hdlr box');
    var handlerType = fourcc(moovBytes, hdlr.dataStart + 8);
    if (handlerType !== 'soun') return failMp4('non_audio_track', 'Only audio-only tracks are allowed');

    if (!mdhd) return failMp4('bad_structure', 'Missing mdhd box');
    var mdhdVer = moovBytes[mdhd.dataStart];
    var mdhdTs = 0, mdhdDur = 0;
    if (mdhdVer === 0) {
      if (mdhd.dataStart + 20 > mdhd.end) return failMp4('bad_structure', 'Truncated mdhd box');
      mdhdTs = u32be(moovBytes, mdhd.dataStart + 12);
      mdhdDur = u32be(moovBytes, mdhd.dataStart + 16);
    } else if (mdhdVer === 1) {
      if (mdhd.dataStart + 32 > mdhd.end) return failMp4('bad_structure', 'Truncated mdhd box');
      mdhdTs = u32be(moovBytes, mdhd.dataStart + 20);
      mdhdDur = u64be(moovBytes, mdhd.dataStart + 24);
    } else {
      return failMp4('bad_structure', 'Unsupported mdhd version');
    }
    if (!mdhdTs || mdhdDur < 0) return failMp4('bad_structure', 'Invalid mdhd timescale');
    if (!durationMs && mdhdDur > 0) durationMs = Math.round((mdhdDur / mdhdTs) * 1000);

    if (!minf) return failMp4('bad_structure', 'Missing minf box');
    var minfKids, dinf = null, stbl = null;
    try { minfKids = readChildren(moovBytes, minf.dataStart, minf.end, state); }
    catch (err) { return failMp4(err.code || 'bad_structure', err.reason || 'Malformed minf'); }
    for (var ni = 0; ni < minfKids.length; ni++) {
      var nk = minfKids[ni];
      if (nk.type === 'vmhd' || nk.type === 'hmhd' || nk.type === 'nmhd') {
        return failMp4('non_audio_track', 'Non-audio media header is forbidden');
      }
      if (nk.type === 'dinf') dinf = nk;
      else if (nk.type === 'stbl') stbl = nk;
    }
    if (!dinf || !stbl) return failMp4('bad_structure', 'Missing dinf or stbl box');

    // Validate dinf -> dref self-contained entries.
    var dinfKids, dref = null;
    try { dinfKids = readChildren(moovBytes, dinf.dataStart, dinf.end, state); }
    catch (err) { return failMp4(err.code || 'bad_structure', err.reason || 'Malformed dinf'); }
    for (var dfi = 0; dfi < dinfKids.length; dfi++) {
      if (dinfKids[dfi].type === 'dref') dref = dinfKids[dfi];
    }
    if (!dref || dref.dataStart + 8 > dref.end) return failMp4('external_data_ref', 'Missing dref box');
    var drefCount = u32be(moovBytes, dref.dataStart + 4);
    if (!drefCount) return failMp4('external_data_ref', 'Empty dref box');
    var dPos = dref.dataStart + 8;
    for (var ri = 0; ri < drefCount; ri++) {
      var rBox = readBoxHeader(moovBytes, dPos, dref.end, false);
      if (!rBox || rBox.dataStart + 4 > rBox.end) return failMp4('external_data_ref', 'Malformed dref entry');
      if (rBox.type !== 'url ' && rBox.type !== 'urn ') return failMp4('external_data_ref', 'External data reference type is forbidden');
      var rFlags = u32be(moovBytes, rBox.dataStart) & 0x00ffffff;
      if ((rFlags & 1) !== 1 || (rBox.end - rBox.dataStart) > 4) {
        return failMp4('external_data_ref', 'External data reference URL is forbidden');
      }
      dPos = rBox.end;
    }
    if (dPos !== dref.end) return failMp4('bad_structure', 'Trailing bytes in dref');

    // Scan stbl for encryption and parse stsd / stsz / stsc / stco | co64.
    try { scanForEncrypted(moovBytes, stbl.dataStart, stbl.end, 3, state); }
    catch (err) { return failMp4(err.code || 'encrypted_track', err.reason || 'Forbidden box in stbl'); }

    var stblKids, stsd = null, stsz = null, stsc = null, stco = null, co64 = null;
    try { stblKids = readChildren(moovBytes, stbl.dataStart, stbl.end, state); }
    catch (err) { return failMp4(err.code || 'bad_structure', err.reason || 'Malformed stbl'); }
    for (var si = 0; si < stblKids.length; si++) {
      var sk = stblKids[si];
      if (sk.type === 'stsd') stsd = sk;
      else if (sk.type === 'stsz') stsz = sk;
      else if (sk.type === 'stsc') stsc = sk;
      else if (sk.type === 'stco') stco = sk;
      else if (sk.type === 'co64') co64 = sk;
    }
    if (!stsd || !stsz || !stsc || (!!stco === !!co64)) {
      return failMp4('bad_structure', 'Missing required sample table boxes');
    }

    // Parse stsd -> single mp4a sample entry -> esds AAC-LC.
    if (stsd.dataStart + 8 > stsd.end) return failMp4('bad_structure', 'Truncated stsd box');
    var stsdCount = u32be(moovBytes, stsd.dataStart + 4);
    if (stsdCount !== 1) return failMp4('unsupported_codec', 'Exactly one sample description is required');
    var entry = readBoxHeader(moovBytes, stsd.dataStart + 8, stsd.end, false);
    if (!entry) return failMp4('bad_structure', 'Malformed sample description');
    if (ENCRYPTED_BOXES[entry.type]) return failMp4('encrypted_track', 'Encrypted audio track is forbidden');
    if (entry.type !== 'mp4a') return failMp4('unsupported_codec', 'Only mp4a sample entries are supported');
    if (entry.dataStart + 28 > entry.end) return failMp4('bad_structure', 'Truncated mp4a entry');
    var dataRefIndex = u16be(moovBytes, entry.dataStart + 6);
    if (dataRefIndex < 1 || dataRefIndex > drefCount) return failMp4('external_data_ref', 'Invalid data_reference_index');
    var entryVer = u16be(moovBytes, entry.dataStart + 8);
    var hdrExtra = 0;
    if (entryVer === 1) hdrExtra = 16;
    else if (entryVer !== 0) return failMp4('unsupported_codec', 'Unsupported mp4a entry version');
    var channels = u16be(moovBytes, entry.dataStart + 16);
    var sampleRate = u32be(moovBytes, entry.dataStart + 24) >>> 16;
    if (channels < 1 || channels > 8 || sampleRate <= 0) return failMp4('unsupported_codec', 'Invalid audio channel or rate metadata');
    var mp4aSubStart = entry.dataStart + 28 + hdrExtra;
    if (mp4aSubStart > entry.end) return failMp4('bad_structure', 'Truncated mp4a v1 header');

    var mp4aKids, esds = null;
    try { mp4aKids = readChildren(moovBytes, mp4aSubStart, entry.end, state); }
    catch (err) { return failMp4(err.code || 'bad_structure', err.reason || 'Malformed mp4a children'); }
    for (var ai = 0; ai < mp4aKids.length; ai++) {
      var ak = mp4aKids[ai];
      if (ENCRYPTED_BOXES[ak.type] || ak.type === 'frma') return failMp4('encrypted_track', 'Protected mp4a box is forbidden');
      if (ak.type === 'esds') esds = ak;
    }
    if (!esds) return failMp4('unsupported_codec', 'Missing esds box');
    var esdsRes = parseEsdsAacLc(moovBytes, esds.dataStart, esds.end);
    if (!esdsRes.ok) return esdsRes;

    // Parse stsz.
    if (stsz.dataStart + 12 > stsz.end) return failMp4('bad_structure', 'Truncated stsz box');
    var fixedSampleSize = u32be(moovBytes, stsz.dataStart + 4);
    var sampleCount = u32be(moovBytes, stsz.dataStart + 8);
    if (!sampleCount) return failMp4('bad_structure', 'MP4 contains zero audio samples');
    var sampleSizesOff = stsz.dataStart + 12;
    var totalSampleBytes = 0;
    if (fixedSampleSize === 0) {
      if (sampleSizesOff + sampleCount * 4 > stsz.end) return failMp4('bad_structure', 'Truncated stsz entries');
      for (var xi = 0; xi < sampleCount; xi++) totalSampleBytes += u32be(moovBytes, sampleSizesOff + xi * 4);
    } else {
      totalSampleBytes = fixedSampleSize * sampleCount;
    }
    if (totalSampleBytes <= 0 || totalSampleBytes > totalMdatBytes) {
      return failMp4('bad_sample_offsets', 'Sample sizes exceed mdat bounds');
    }

    // Parse stsc.
    if (stsc.dataStart + 8 > stsc.end) return failMp4('bad_structure', 'Truncated stsc box');
    var stscCount = u32be(moovBytes, stsc.dataStart + 4);
    if (!stscCount || stsc.dataStart + 8 + stscCount * 12 > stsc.end) {
      return failMp4('bad_structure', 'Invalid stsc table');
    }
    var stscEntries = [];
    for (var ci = 0; ci < stscCount; ci++) {
      var co = stsc.dataStart + 8 + ci * 12;
      var firstChunk = u32be(moovBytes, co);
      var spc = u32be(moovBytes, co + 4);
      var sdi = u32be(moovBytes, co + 8);
      if (firstChunk < 1 || spc < 1 || sdi !== 1) return failMp4('bad_structure', 'Invalid stsc entry');
      if (ci === 0 && firstChunk !== 1) return failMp4('bad_structure', 'stsc must start at chunk 1');
      if (ci > 0 && firstChunk <= stscEntries[ci - 1].firstChunk) return failMp4('bad_structure', 'stsc chunks not ascending');
      stscEntries.push({ firstChunk: firstChunk, spc: spc });
    }

    // Parse stco or co64 and validate every chunk range falls inside an mdat payload interval.
    var chunkTable = stco || co64;
    var is64 = !!co64;
    var entryBytes = is64 ? 8 : 4;
    if (chunkTable.dataStart + 8 > chunkTable.end) return failMp4('bad_structure', 'Truncated chunk offset table');
    var chunkCount = u32be(moovBytes, chunkTable.dataStart + 4);
    if (!chunkCount || chunkTable.dataStart + 8 + chunkCount * entryBytes > chunkTable.end) {
      return failMp4('bad_structure', 'Invalid chunk offset table');
    }
    var sampleIdx = 0;
    var stscIdx = 0;
    for (var chi = 1; chi <= chunkCount; chi++) {
      while (stscIdx + 1 < stscEntries.length && chi >= stscEntries[stscIdx + 1].firstChunk) stscIdx++;
      var countInChunk = stscEntries[stscIdx].spc;
      if (sampleIdx + countInChunk > sampleCount) return failMp4('bad_sample_offsets', 'stsc references beyond stsz');
      var chunkBytes = 0;
      if (fixedSampleSize > 0) {
        chunkBytes = fixedSampleSize * countInChunk;
      } else {
        for (var j = 0; j < countInChunk; j++) chunkBytes += u32be(moovBytes, sampleSizesOff + (sampleIdx + j) * 4);
      }
      sampleIdx += countInChunk;
      var offPos = chunkTable.dataStart + 8 + (chi - 1) * entryBytes;
      var chunkOff = is64 ? u64be(moovBytes, offPos) : u32be(moovBytes, offPos);
      if (chunkOff < 0 || chunkOff + chunkBytes > fileSize) {
        return failMp4('bad_sample_offsets', 'Chunk offset outside file bounds');
      }
      var inMdat = false;
      for (var ri2 = 0; ri2 < mdatRanges.length; ri2++) {
        var r = mdatRanges[ri2];
        if (chunkOff >= r.start && chunkOff + chunkBytes <= r.end) { inMdat = true; break; }
      }
      if (!inMdat) return failMp4('bad_sample_offsets', 'Chunk offset outside mdat payload');
    }
    if (sampleIdx !== sampleCount) return failMp4('bad_sample_offsets', 'Chunk sample count does not match stsz');

    return {
      ok: true,
      mime: 'audio/mp4',
      codec: 'mp4a.40.2',
      size: fileSize,
      durationMs: durationMs,
      sampleRate: sampleRate,
      channels: channels,
      sampleCount: sampleCount,
    };
  }

  function validateMp4Bytes(input, opts) {
    var u8 = toU8(input);
    var maxBytes = (opts && opts.maxBytes) || MAX_AUDIO_BYTES;
    if (u8.length > maxBytes) return failMp4('oversized', 'Audio file exceeds the 128 MiB limit');
    if (u8.length < 24) return failMp4('truncated', 'MP4 file is too small');

    var pos = 0, boxNum = 0, ftypBytes = null, moovBytes = null;
    var mdatRanges = [], moovOffset = -1, firstMdatOffset = -1;
    while (pos < u8.length) {
      if (++boxNum > MAX_MP4_BOXES) return failMp4('bad_structure', 'Too many top-level MP4 boxes');
      if (pos === 0 && (u8.length < 8 || fourcc(u8, 4) !== 'ftyp')) return failMp4('invalid_magic', 'First box must be ftyp');
      var box = readBoxHeader(u8, pos, u8.length, true);
      if (!box) return failMp4('bad_structure', 'Malformed top-level MP4 box');
      if (ENCRYPTED_BOXES[box.type]) return failMp4('encrypted_track', 'Encrypted MP4 box is forbidden');
      if (box.type === 'moof') return failMp4('unsupported_container', 'Fragmented MP4 is not supported in v1');
      if (box.type === 'ftyp') {
        if (ftypBytes) return failMp4('bad_structure', 'Multiple ftyp boxes');
        ftypBytes = u8.subarray(box.start, box.end);
      } else if (box.type === 'moov') {
        if (moovBytes) return failMp4('bad_structure', 'Multiple moov boxes');
        moovOffset = box.start;
        moovBytes = u8.subarray(box.start, box.end);
      } else if (box.type === 'mdat') {
        if (firstMdatOffset < 0) firstMdatOffset = box.start;
        mdatRanges.push({ start: box.dataStart, end: box.end });
      }
      pos = box.end;
    }
    var res = validateMp4Structure(ftypBytes, moovBytes, mdatRanges, u8.length, maxBytes);
    if (!res.ok) return res;
    res.moovOffset = moovOffset;
    res.mdatOffset = firstMdatOffset;
    res.moovAtEnd = moovOffset > firstMdatOffset;
    return res;
  }

  async function validateMp4Blob(blob, opts) {
    if (!blob || typeof blob.size !== 'number' || typeof blob.slice !== 'function') {
      return failMp4('bad_structure', 'Invalid Blob input');
    }
    var maxBytes = (opts && opts.maxBytes) || MAX_AUDIO_BYTES;
    var size = blob.size;
    if (size > maxBytes) return failMp4('oversized', 'Audio file exceeds the 128 MiB limit');
    if (size < 24) return failMp4('truncated', 'MP4 file is too small');

    var pos = 0, boxNum = 0, ftypBytes = null, moovBytes = null;
    var mdatRanges = [], moovOffset = -1, firstMdatOffset = -1;
    var maxMeta = 16 * 1024 * 1024; // cap header/moov read to 16 MiB
    while (pos < size) {
      if (++boxNum > MAX_MP4_BOXES) return failMp4('bad_structure', 'Too many top-level MP4 boxes');
      var hdrLen = Math.min(16, size - pos);
      if (hdrLen < 8) return failMp4('truncated', 'Truncated MP4 box header');
      var hdrBuf = new Uint8Array(await blob.slice(pos, pos + hdrLen).arrayBuffer());
      // Parse top-level box size against full file size without requiring whole box in hdrBuf.
      var bSize = u32be(hdrBuf, 0);
      var bType = fourcc(hdrBuf, 4);
      if (pos === 0 && bType !== 'ftyp') return failMp4('invalid_magic', 'First box must be ftyp');
      var bHdr = 8;
      var bTotal = bSize;
      if (bSize === 1) {
        if (hdrBuf.length < 16) return failMp4('truncated', 'Truncated 64-bit box header');
        bTotal = u64be(hdrBuf, 8);
        if (bTotal < 16) return failMp4('bad_structure', 'Invalid 64-bit box size');
        bHdr = 16;
      } else if (bSize === 0) {
        bTotal = size - pos;
      } else if (bSize < 8) {
        return failMp4('bad_structure', 'Invalid box size');
      }
      if (bTotal < bHdr || pos + bTotal > size) return failMp4('bad_structure', 'MP4 box extends past EOF');
      if (pos === 0 && bType !== 'ftyp') return failMp4('invalid_magic', 'First box must be ftyp');
      if (ENCRYPTED_BOXES[bType]) return failMp4('encrypted_track', 'Encrypted MP4 box is forbidden');
      if (bType === 'moof') return failMp4('unsupported_container', 'Fragmented MP4 is not supported in v1');
      if (bType === 'ftyp') {
        if (ftypBytes || bTotal > 4096) return failMp4('bad_structure', 'Invalid ftyp box');
        ftypBytes = new Uint8Array(await blob.slice(pos, pos + bTotal).arrayBuffer());
      } else if (bType === 'moov') {
        if (moovBytes || bTotal > maxMeta) return failMp4('bad_structure', 'Invalid moov box');
        moovOffset = pos;
        moovBytes = new Uint8Array(await blob.slice(pos, pos + bTotal).arrayBuffer());
      } else if (bType === 'mdat') {
        if (firstMdatOffset < 0) firstMdatOffset = pos;
        mdatRanges.push({ start: pos + bHdr, end: pos + bTotal });
      }
      pos += bTotal;
    }
    var res = validateMp4Structure(ftypBytes, moovBytes, mdatRanges, size, maxBytes);
    if (!res.ok) return res;
    res.moovOffset = moovOffset;
    res.mdatOffset = firstMdatOffset;
    res.moovAtEnd = moovOffset > firstMdatOffset;
    return res;
  }

  // ---- Direct-path ICE & SDP enforcement ------------------------------------------------------
  // Explicit RFC 6890 special-purpose + multicast blocks matching widget_audio.py and lyra_audio_sender.py.
  var IPV4_NON_PUBLIC_NETS = [
    [0x00000000, 0xff000000], // 0.0.0.0/8
    [0x0a000000, 0xff000000], // RFC 1918 class A /8
    [0x64400000, 0xffc00000], // RFC 6598 CGNAT /10
    [0x7f000000, 0xff000000], // 127.0.0.0/8
    [0xa9fe0000, 0xffff0000], // 169.254.0.0/16
    [0xac100000, 0xfff00000], // RFC 1918 class B /12
    [0xc0000000, 0xffffff00], // 192.0.0.0/24
    [0xc0000200, 0xffffff00], // 192.0.2.0/24
    [0xc0a80000, 0xffff0000], // RFC 1918 class C /16
    [0xc6120000, 0xfffe0000], // 198.18.0.0/15
    [0xc6336400, 0xffffff00], // 198.51.100.0/24
    [0xcb007100, 0xffffff00], // 203.0.113.0/24
    [0xe0000000, 0xf0000000], // 224.0.0.0/4 (multicast)
    [0xf0000000, 0xf0000000], // 240.0.0.0/4
  ];
  var IPV6_GUA_NET = [[0x2000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000], 3];
  var IPV6_NON_PUBLIC_NETS = [
    [[0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000], 128], // ::/128
    [[0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0001], 128], // ::1/128
    [[0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0xffff, 0x0000, 0x0000], 96],  // ::ffff:0:0/96
    [[0x0064, 0xff9b, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000], 96],  // 64:ff9b::/96
    [[0x0064, 0xff9b, 0x0001, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000], 48],  // 64:ff9b:1::/48
    [[0x0100, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000], 64],  // 100::/64
    [[0x2001, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000], 23],  // 2001::/23
    [[0x2001, 0x0db8, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000], 32],  // 2001:db8::/32
    [[0x2002, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000], 16],  // 2002::/16
    [[0x3fff, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000], 20],  // 3fff::/20 (RFC 9637)
    [[0x5f00, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000], 16],  // 5f00::/16 (RFC 9602)
    [[0xfc00, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000], 7],   // fc00::/7
    [[0xfe80, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000], 10],  // fe80::/10
    [[0xff00, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000], 8],   // ff00::/8
  ];

  function parseIpv4Octets(addr) {
    if (typeof addr !== 'string' || !IPV4_RE.test(addr)) return null;
    var parts = addr.split('.');
    return [Number(parts[0]), Number(parts[1]), Number(parts[2]), Number(parts[3])];
  }

  function parseIpv6Hextets(addr) {
    if (typeof addr !== 'string' || !addr || addr.length > 64 || addr.indexOf(':') < 0 || addr.indexOf('%') >= 0) return null;
    var halves = addr.split('::');
    if (halves.length > 2) return null;
    function parseSide(side, allowV4Tail) {
      if (!side) return [];
      var toks = side.split(':');
      var out = [];
      for (var i = 0; i < toks.length; i++) {
        var t = toks[i];
        if (!t) return null;
        if (t.indexOf('.') >= 0) {
          if (!allowV4Tail || i !== toks.length - 1) return null;
          var octs = parseIpv4Octets(t);
          if (!octs) return null;
          out.push((octs[0] << 8) | octs[1]);
          out.push((octs[2] << 8) | octs[3]);
        } else {
          if (!/^[0-9a-fA-F]{1,4}$/.test(t)) return null;
          out.push(parseInt(t, 16));
        }
      }
      return out;
    }
    var left = parseSide(halves[0], halves.length === 1);
    var right = halves.length === 2 ? parseSide(halves[1], true) : [];
    if (!left || !right) return null;
    if (halves.length === 1) {
      return left.length === 8 ? left : null;
    }
    var zeros = 8 - (left.length + right.length);
    if (zeros < 1) return null;
    var res = left.slice();
    for (var z = 0; z < zeros; z++) res.push(0);
    for (var r = 0; r < right.length; r++) res.push(right[r]);
    return res.length === 8 ? res : null;
  }

  function matchIpv6Prefix(hextets, prefix, bits) {
    var rem = bits;
    for (var i = 0; i < 8 && rem > 0; i++) {
      if (rem >= 16) {
        if (hextets[i] !== prefix[i]) return false;
        rem -= 16;
      } else {
        var mask = (0xffff << (16 - rem)) & 0xffff;
        if ((hextets[i] & mask) !== (prefix[i] & mask)) return false;
        rem = 0;
      }
    }
    return true;
  }

  function isIpAddressOrScoped(addr) {
    if (typeof addr !== 'string' || !addr) return false;
    if (parseIpv4Octets(addr)) return true;
    var pct = addr.indexOf('%');
    var base = pct >= 0 ? addr.slice(0, pct) : addr;
    return !!parseIpv6Hextets(base);
  }

  function isPublicUnicastIp(addr) {
    var octs = parseIpv4Octets(addr);
    if (octs) {
      var v4 = (((octs[0] << 24) | (octs[1] << 16) | (octs[2] << 8) | octs[3]) >>> 0);
      for (var i = 0; i < IPV4_NON_PUBLIC_NETS.length; i++) {
        var net = IPV4_NON_PUBLIC_NETS[i];
        if (((v4 & net[1]) >>> 0) === net[0]) return false;
      }
      return true;
    }
    var hextets = parseIpv6Hextets(addr);
    if (!hextets) return false;
    if (!matchIpv6Prefix(hextets, IPV6_GUA_NET[0], IPV6_GUA_NET[1])) return false;
    for (var j = 0; j < IPV6_NON_PUBLIC_NETS.length; j++) {
      var n6 = IPV6_NON_PUBLIC_NETS[j];
      if (matchIpv6Prefix(hextets, n6[0], n6[1])) return false;
    }
    return true;
  }

  function isIpv4MappedHextets(h) {
    return h && h.length === 8 && h[0] === 0 && h[1] === 0 && h[2] === 0 && h[3] === 0 && h[4] === 0 && h[5] === 0xffff;
  }

  function formatIpv6Canonical(h) {
    var bestStart = -1, bestLen = 0, curStart = -1, curLen = 0;
    for (var i = 0; i < 8; i++) {
      if (h[i] === 0) {
        if (curStart < 0) { curStart = i; curLen = 1; }
        else curLen++;
        if (curLen > bestLen) { bestStart = curStart; bestLen = curLen; }
      } else {
        curStart = -1; curLen = 0;
      }
    }
    if (bestLen < 2) bestStart = -1;
    var parts = [];
    for (var j = 0; j < 8; j++) {
      if (j === bestStart) {
        parts.push('');
        if (j === 0) parts.push('');
        j += bestLen - 1;
        if (j === 7) parts.push('');
      } else {
        parts.push(h[j].toString(16));
      }
    }
    return parts.join(':');
  }

  function canonicalIp(addr, rejectIpv4Mapped) {
    if (typeof addr !== 'string' || !addr) return null;
    var trimmed = addr.trim();
    var octs = parseIpv4Octets(trimmed);
    if (octs) return octs.join('.');
    var hextets = parseIpv6Hextets(trimmed);
    if (!hextets) return null;
    if (rejectIpv4Mapped && isIpv4MappedHextets(hextets)) return null;
    return formatIpv6Canonical(hextets);
  }

  function normalizeRelayIpSet(list) {
    var out = new Set();
    if (!list) return out;
    var arr = list instanceof Set ? Array.from(list) : (Array.isArray(list) ? list : []);
    for (var i = 0; i < arr.length && out.size < MAX_TURN_URLS; i++) {
      var c = canonicalIp(arr[i], true);
      if (c) out.add(c);
    }
    return out;
  }

  function isValidAddress(addr) {
    if (typeof addr !== 'string' || !addr || addr.length > 128) return false;
    if (IPV4_RE.test(addr)) return true;
    if (MDNS_UUID4_RE.test(addr)) return true;
    return !!parseIpv6Hextets(addr);
  }

  function sanitizeOfferSdp(sdp, opts) {
    if (typeof sdp !== 'string' || !sdp) return sdp;
    if (sdp.replace(/\r\n/g, '\n').indexOf('\r') >= 0) return sdp;
    var relayMode = !!(opts && opts.mode === 'relay_fallback');
    var hadTrailing = /\r?\n$/.test(sdp);
    var lines = sdp.replace(/\r\n/g, '\n').split('\n');
    if (hadTrailing && lines.length && lines[lines.length - 1] === '') lines.pop();
    var out = [];
    for (var i = 0; i < lines.length; i++) {
      var ln = lines[i];
      var cm = /^c=IN (IP4|IP6) \S+$/.exec(ln);
      if (cm) {
        out.push(cm[1] === 'IP4' ? 'c=IN IP4 0.0.0.0' : 'c=IN IP6 ::');
        continue;
      }
      if (ln.indexOf('a=candidate:') === 0) {
        var val = ln.slice('a=candidate:'.length);
        if (/[\t\v\f]/.test(val)) { out.push(ln); continue; }
        var parts = val.split(' ');
        if (parts.length < 8 || parts.some(function (p) { return !p; }) || parts[6].toLowerCase() !== 'typ') {
          out.push(ln);
          continue;
        }
        var addr = parts[4];
        var ctype = parts[7].toLowerCase();
        if (relayMode) {
          if (ctype === 'relay') {
            if ((parts.length - 8) % 2 === 0) {
              var rUnspec = addr.indexOf(':') >= 0 ? '::' : '0.0.0.0';
              var sawRaddr = false, sawRport = false;
              for (var re = 8; re < parts.length; re += 2) {
                var rek = parts[re].toLowerCase();
                if (rek === 'raddr') { parts[re + 1] = rUnspec; sawRaddr = true; }
                else if (rek === 'rport') { parts[re + 1] = '0'; sawRport = true; }
              }
              if (!sawRaddr && !sawRport) {
                parts.push('raddr', rUnspec, 'rport', '0');
              }
              out.push('a=candidate:' + parts.join(' '));
            } else {
              out.push(ln);
            }
            continue;
          }
          // Non-relay candidates in relay_fallback mode stay verbatim so validateSdpForMode / server fails closed.
          out.push(ln);
          continue;
        }
        if (ctype === 'host') {
          if (MDNS_UUID4_RE.test(addr) || isPublicUnicastIp(addr)) {
            out.push(ln);
          } else if (isIpAddressOrScoped(addr)) {
            continue; // Drop private/non-public/scoped host IP so LAN topology never leaves the device.
          } else {
            out.push(ln); // Unknown hostname: keep verbatim so validateSdp / server fails closed.
          }
          continue;
        }
        if (ctype === 'srflx') {
          // Never rewrite the srflx address itself; scrub only raddr/rport if extension pairs are well-formed.
          if ((parts.length - 8) % 2 === 0) {
            var unspec = addr.indexOf(':') >= 0 ? '::' : '0.0.0.0';
            for (var e = 8; e < parts.length; e += 2) {
              var ek = parts[e].toLowerCase();
              if (ek === 'raddr') parts[e + 1] = unspec;
              else if (ek === 'rport') parts[e + 1] = '0';
            }
            out.push('a=candidate:' + parts.join(' '));
          } else {
            out.push(ln);
          }
          continue;
        }
        // Keep relay, prflx, and unknown candidate types verbatim so validateSdp / server fails closed.
        out.push(ln);
        continue;
      }
      out.push(ln);
    }
    return out.join('\r\n') + (hadTrailing ? '\r\n' : '');
  }

  function countSdpCandidateTypes(sdp) {
    var counts = { host: 0, srflx: 0 };
    var relay = 0;
    if (typeof sdp !== 'string' || !sdp) return counts;
    var lines = sdp.replace(/\r\n/g, '\n').split('\n');
    for (var i = 0; i < lines.length; i++) {
      var ln = lines[i];
      if (ln.indexOf('a=candidate:') !== 0) continue;
      var parts = ln.slice('a=candidate:'.length).trim().split(/\s+/);
      if (parts.length < 8 || parts[6].toLowerCase() !== 'typ') continue;
      var ctype = parts[7].toLowerCase();
      if (ctype === 'host') counts.host++;
      else if (ctype === 'srflx') counts.srflx++;
      else if (ctype === 'relay') relay++;
    }
    if (relay > 0) counts.relay = relay;
    return counts;
  }

  function sanitizeIceServers(list) {
    if (!Array.isArray(list)) return [];
    var out = [];
    var seen = 0;
    for (var i = 0; i < list.length && seen < MAX_ICE_URLS; i++) {
      var item = list[i];
      if (!item || typeof item !== 'object') continue;
      if (item.username != null || item.credential != null || item.credentialType != null) continue;
      var rawUrls = Array.isArray(item.urls) ? item.urls : (typeof item.urls === 'string' ? [item.urls] : []);
      var kept = [];
      for (var j = 0; j < rawUrls.length && seen < MAX_ICE_URLS; j++) {
        var u = rawUrls[j];
        if (typeof u !== 'string') continue;
        u = u.trim();
        var m = STUN_URL_RE.exec(u);
        if (!m) continue;
        if (m[1]) {
          var port = Number(m[1]);
          if (!Number.isInteger(port) || port < 1 || port > 65535) continue;
        }
        kept.push(u);
        seen++;
      }
      if (kept.length) out.push({ urls: kept });
    }
    return out;
  }

  function sanitizeRelayIceServers(list) {
    if (!Array.isArray(list)) return [];
    var out = [];
    var seen = 0;
    for (var i = 0; i < list.length && seen < MAX_TURN_URLS; i++) {
      var item = list[i];
      if (!item || typeof item !== 'object') continue;
      var username = typeof item.username === 'string' ? item.username : '';
      var credential = typeof item.credential === 'string' ? item.credential : '';
      if (!username || !credential || username.length > 256 || credential.length > 256) continue;
      if (/[\r\n\x00-\x1f\x7f]/.test(username) || /[\r\n\x00-\x1f\x7f]/.test(credential)) continue;
      var rawUrls = Array.isArray(item.urls) ? item.urls : (typeof item.urls === 'string' ? [item.urls] : []);
      var kept = [];
      for (var j = 0; j < rawUrls.length && seen < MAX_TURN_URLS; j++) {
        var u = rawUrls[j];
        if (typeof u !== 'string') continue;
        u = u.trim();
        var m = TURN_URL_RE.exec(u);
        if (!m) continue;
        var scheme = m[1].toLowerCase();
        var hostPart = m[2];
        var portStr = m[3];
        var transport = m[4] ? m[4].toLowerCase() : '';
        if (hostPart.charAt(0) === '[') {
          if (!canonicalIp(hostPart.slice(1, -1), true)) continue;
        } else if (hostPart.indexOf('..') >= 0) {
          continue;
        }
        if (scheme === 'turns' && transport === 'udp') continue;
        if (portStr) {
          var port = Number(portStr);
          if (!Number.isInteger(port) || port < 1 || port > 65535) continue;
        }
        kept.push(u);
        seen++;
      }
      if (kept.length) out.push({ urls: kept, username: username, credential: credential });
    }
    return out;
  }

  function validateSdpForMode(sdp, opts) {
    if (!opts || (opts.mode !== 'direct' && opts.mode !== 'relay_fallback')) {
      return { ok: false, reason: 'Missing or invalid SDP mode' };
    }
    var mode = opts.mode;
    var relaySet = null;
    var portMin = 61000;
    var portMax = 61031;
    if (mode === 'relay_fallback') {
      relaySet = normalizeRelayIpSet(opts.allowedRelayIps);
      if (!relaySet.size) return { ok: false, reason: 'Relay SDP validation requires allowedRelayIps' };
      if (opts.relayPortMin != null) portMin = Number(opts.relayPortMin);
      if (opts.relayPortMax != null) portMax = Number(opts.relayPortMax);
      if (!Number.isInteger(portMin) || !Number.isInteger(portMax) || portMin < 1 || portMax > 65535 || portMin > portMax) {
        return { ok: false, reason: 'Invalid relay port range' };
      }
    }
    if (typeof sdp !== 'string' || !sdp) return { ok: false, reason: 'SDP is empty' };
    var bytes = utf8Encode(sdp);
    if (bytes.length > MAX_SDP_BYTES) return { ok: false, reason: 'SDP exceeds 16 KiB' };
    var lines = sdp.replace(/\r\n/g, '\n').split('\n');
    var hasV = false, hasO = false, hasS = false, hasT = false;
    var hasFp = false, hasSctpPort = false;
    var mLines = 0, candCount = 0;
    var cLineIp = null;
    var admittedIps = new Set();
    for (var i = 0; i < lines.length; i++) {
      var ln = lines[i];
      if (!ln) continue;
      if (ln === 'v=0') hasV = true;
      else if (ln.indexOf('o=') === 0) hasO = true;
      else if (ln.indexOf('s=') === 0) hasS = true;
      else if (ln.indexOf('t=') === 0) hasT = true;
      else if (ln.indexOf('c=') === 0) {
        var cm = /^c=IN (IP4|IP6) (\S+)$/.exec(ln);
        if (!cm) return { ok: false, reason: 'Invalid c= line' };
        var cCanon = canonicalIp(cm[2], true);
        if (!cCanon) return { ok: false, reason: 'Disallowed c= address' };
        if (cm[1] === 'IP4' && cCanon.indexOf(':') >= 0) return { ok: false, reason: 'c= address family mismatch' };
        if (cm[1] === 'IP6' && cCanon.indexOf(':') < 0) return { ok: false, reason: 'c= address family mismatch' };
        cLineIp = cCanon;
      } else if (ln.indexOf('m=') === 0) {
        mLines++;
        var mm = /^m=application\s+(\d{1,5})\s+UDP\/DTLS\/SCTP\s+webrtc-datachannel$/.exec(ln);
        if (!mm) return { ok: false, reason: 'Only UDP/DTLS/SCTP webrtc-datachannel media section is allowed' };
        var mp = Number(mm[1]);
        if (mp < 1 || mp > 65535) return { ok: false, reason: 'Invalid m=application port' };
      } else if (ln.indexOf('a=fingerprint:') === 0) {
        var fm = /^a=fingerprint:sha-256\s+([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){31})$/.exec(ln);
        if (fm) hasFp = true;
      } else if (ln.indexOf('a=sctp-port:') === 0) {
        var sm = /^a=sctp-port:(\d{1,5})$/.exec(ln);
        if (!sm) return { ok: false, reason: 'Invalid a=sctp-port' };
        var sp = Number(sm[1]);
        if (sp < 1 || sp > 65535) return { ok: false, reason: 'SCTP port out of range' };
        hasSctpPort = true;
      } else if (ln.indexOf('a=candidate:') === 0) {
        candCount++;
        if (candCount > MAX_CANDIDATES) return { ok: false, reason: 'Too many ICE candidates' };
        if (utf8Encode(ln).length > MAX_CANDIDATE_BYTES) return { ok: false, reason: 'ICE candidate line too large' };
        var parts = ln.slice('a=candidate:'.length).trim().split(/\s+/);
        // foundation component protocol priority addr port typ type ...
        if (parts.length < 8 || parts[6].toLowerCase() !== 'typ') return { ok: false, reason: 'Malformed ICE candidate' };
        var addr = parts[4];
        var cPort = Number(parts[5]);
        var cType = parts[7].toLowerCase();
        if (!Number.isInteger(cPort) || cPort < 1 || cPort > 65535) return { ok: false, reason: 'Invalid ICE candidate port' };
        if (mode === 'direct') {
          if (!ALLOWED_SDP_CAND_TYPES[cType]) return { ok: false, reason: 'Forbidden ICE candidate type: ' + cType };
          if (!isValidAddress(addr)) return { ok: false, reason: 'Invalid ICE candidate address' };
          var dc = canonicalIp(addr, true);
          if (dc) admittedIps.add(dc);
        } else {
          if (cType !== 'relay') return { ok: false, reason: 'Relay offer allows only typ relay candidates' };
          var rc = canonicalIp(addr, true);
          if (!rc || !relaySet.has(rc)) return { ok: false, reason: 'Relay candidate IP outside allowed set' };
          if (cPort < portMin || cPort > portMax) return { ok: false, reason: 'Relay candidate port outside allowed range' };
          var ext = parts.slice(8);
          if (ext.length % 2 !== 0) return { ok: false, reason: 'Malformed relay candidate attributes' };
          var expectedUnspec = rc.indexOf(':') >= 0 ? '::' : '0.0.0.0';
          var gotRaddr = null, gotRport = null;
          for (var e = 0; e < ext.length; e += 2) {
            var ek = ext[e].toLowerCase();
            if (ek === 'raddr') gotRaddr = ext[e + 1];
            else if (ek === 'rport') gotRport = ext[e + 1];
          }
          if (gotRaddr !== expectedUnspec || gotRport !== '0') {
            return { ok: false, reason: 'Relay candidate must carry zeroed raddr and rport' };
          }
          admittedIps.add(rc);
        }
      }
    }
    if (!hasV || !hasO || !hasS || !hasT) return { ok: false, reason: 'Missing required SDP session lines' };
    if (mLines !== 1) return { ok: false, reason: 'Expected exactly one m=application section' };
    if (!hasFp || !hasSctpPort) return { ok: false, reason: 'Missing DTLS fingerprint or SCTP port' };
    if (mode === 'relay_fallback') {
      if (candCount < 1) return { ok: false, reason: 'Relay offer must include at least one relay candidate' };
      if (cLineIp && cLineIp !== '0.0.0.0' && cLineIp !== '::' && !admittedIps.has(cLineIp)) {
        return { ok: false, reason: 'Relay offer c= address does not match an admitted relay candidate' };
      }
    }
    return { ok: true, candidates: candCount };
  }

  function validateSdp(sdp) {
    return validateSdpForMode(sdp, { mode: 'direct' });
  }

  function collectStatsPairs(stats) {
    var byId = new Map();
    var transports = [];
    var selectedPairs = [];
    var nominatedPairs = [];
    function ingest(rep) {
      if (!rep || !rep.id) return;
      byId.set(rep.id, rep);
      if (rep.type === 'transport' && rep.selectedCandidatePairId) transports.push(rep);
      else if (rep.type === 'candidate-pair') {
        if (rep.selected === true) selectedPairs.push(rep);
        if (rep.nominated === true && rep.state === 'succeeded') nominatedPairs.push(rep);
      }
    }
    if (typeof stats.forEach === 'function') {
      stats.forEach(function (v) { ingest(v); });
    } else if (Array.isArray(stats)) {
      for (var i = 0; i < stats.length; i++) ingest(stats[i]);
    } else if (typeof stats === 'object') {
      Object.keys(stats).forEach(function (k) { ingest(stats[k]); });
    }
    return { byId: byId, transports: transports, selectedPairs: selectedPairs, nominatedPairs: nominatedPairs };
  }

  function evalThreeTierStats(stats, checkPair) {
    if (!stats) return { ok: false, reason: 'Missing WebRTC stats report' };
    var col = collectStatsPairs(stats);
    var byId = col.byId;
    // Tier 1: transport.selectedCandidatePairId (fail closed immediately if present but broken/disallowed).
    if (col.transports.length) {
      var tFirst = null;
      for (var t = 0; t < col.transports.length; t++) {
        var tPid = col.transports[t].selectedCandidatePairId;
        var tRes = checkPair(byId, byId.get(tPid), tPid);
        if (!tRes.ok) return tRes;
        if (!tFirst) tFirst = tRes;
      }
      return tFirst;
    }
    // Tier 2: WebKit candidate-pair.selected === true fallback (reject if any selected pair is disallowed).
    if (col.selectedPairs.length) {
      var sFirst = null;
      for (var s = 0; s < col.selectedPairs.length; s++) {
        var sRes = checkPair(byId, col.selectedPairs[s], col.selectedPairs[s].id);
        if (!sRes.ok) return sRes;
        if (!sFirst) sFirst = sRes;
      }
      return sFirst;
    }
    // Tier 3: WebKit nominated && succeeded fallback (reject if ANY pair is disallowed; pick highest traffic).
    if (col.nominatedPairs.length) {
      var bestPair = null;
      var bestRes = null;
      var bestBytes = -1;
      var bestTs = -1;
      for (var n = 0; n < col.nominatedPairs.length; n++) {
        var np = col.nominatedPairs[n];
        var nRes = checkPair(byId, np, np.id);
        if (!nRes.ok) return nRes;
        var bytes = (Number(np.bytesReceived) || 0) + (Number(np.bytesSent) || 0);
        var ts = Number(np.lastPacketReceivedTimestamp) || 0;
        if (!bestPair || bytes > bestBytes || (bytes === bestBytes && ts > bestTs)) {
          bestPair = np;
          bestRes = nRes;
          bestBytes = bytes;
          bestTs = ts;
        }
      }
      return bestRes;
    }
    return { ok: false, reason: 'No transport selected candidate pair found' };
  }

  function inspectDirectStats(stats) {
    return evalThreeTierStats(stats, function (byId, pair, pairId) {
      if (!pair) return { ok: false, reason: 'Selected candidate pair missing from stats' };
      var local = byId.get(pair.localCandidateId);
      var remote = byId.get(pair.remoteCandidateId);
      if (!local || !remote) return { ok: false, reason: 'Candidate records missing from stats' };
      var lt = String(local.candidateType || '');
      var rt = String(remote.candidateType || '');
      if (!ALLOWED_LIVE_CAND_TYPES[lt] || !ALLOWED_LIVE_CAND_TYPES[rt]) {
        return { ok: false, reason: 'Non-direct ICE candidate pair rejected (' + lt + ' / ' + rt + ')', localType: lt, remoteType: rt };
      }
      return { ok: true, localType: lt, remoteType: rt, pairId: pairId };
    });
  }

  function inspectRelayStats(stats, allowedRelayIps) {
    var relaySet = normalizeRelayIpSet(allowedRelayIps);
    if (!relaySet.size) {
      return { ok: false, reason: 'No allowed relay IPs configured' };
    }
    return evalThreeTierStats(stats, function (byId, pair, pairId) {
      if (!pair) return { ok: false, reason: 'Selected candidate pair missing from stats' };
      var local = byId.get(pair.localCandidateId);
      var remote = byId.get(pair.remoteCandidateId);
      if (!local || !remote) return { ok: false, reason: 'Candidate records missing from stats' };
      var lt = String(local.candidateType || '');
      var rt = String(remote.candidateType || '');
      if (lt !== 'relay') {
        return { ok: false, reason: 'Relay fallback requires local relay candidate (got ' + lt + ')', localType: lt, remoteType: rt };
      }
      var localRawAddr = local.address || local.ip || '';
      var localAddr = canonicalIp(localRawAddr, true);
      if (!localAddr || !relaySet.has(localAddr)) {
        return { ok: false, reason: 'Local relay candidate IP outside allowed relay set', localType: lt, remoteType: rt };
      }
      if (!ALLOWED_LIVE_CAND_TYPES[rt]) {
        return { ok: false, reason: 'Relay fallback requires direct remote candidate (got ' + rt + ')', localType: lt, remoteType: rt };
      }
      return { ok: true, localType: lt, remoteType: rt, localAddress: localAddr, pairId: pairId };
    });
  }

  // ---- LYA1 DataChannel framing & receiver state machine --------------------------------------
  function encodeDataFrame(seq, offset, payload) {
    var data = toU8(payload);
    if (!Number.isInteger(seq) || seq < 0 || seq > 0xffffffff) throw new RangeError('Invalid seq');
    if (!Number.isInteger(offset) || offset < 0 || offset > 0xffffffff) throw new RangeError('Invalid offset');
    if (data.length < 1 || data.length > MAX_DATA_PAYLOAD) throw new RangeError('Invalid payload length');
    var out = new Uint8Array(HEADER_BYTES + data.length);
    out[0] = MAGIC_0; out[1] = MAGIC_1; out[2] = MAGIC_2; out[3] = MAGIC_3;
    var dv = new DataView(out.buffer);
    dv.setUint32(4, seq, false);
    dv.setUint32(8, offset, false);
    dv.setUint32(12, data.length, false);
    out.set(data, HEADER_BYTES);
    return out;
  }

  function decodeDataFrame(buf) {
    var u8 = toU8(buf);
    if (u8.length < HEADER_BYTES + 1 || u8.length > MAX_DATA_FRAME) {
      return { ok: false, reason: 'DATA frame length out of bounds' };
    }
    if (u8[0] !== MAGIC_0 || u8[1] !== MAGIC_1 || u8[2] !== MAGIC_2 || u8[3] !== MAGIC_3) {
      return { ok: false, reason: 'Invalid LYA1 frame magic' };
    }
    var dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
    var seq = dv.getUint32(4, false);
    var offset = dv.getUint32(8, false);
    var len = dv.getUint32(12, false);
    if (len < 1 || len > MAX_DATA_PAYLOAD || HEADER_BYTES + len !== u8.length) {
      return { ok: false, reason: 'DATA frame length header mismatch' };
    }
    return { ok: true, seq: seq, offset: offset, len: len, payload: u8.subarray(HEADER_BYTES) };
  }

  function createReceiverMachine(opts) {
    var expectedTransferId = String(opts.expectedTransferId || '');
    var exp = opts.expectedAsset || {};
    var expectedAssetId = Number(exp.id);
    var expectedSha = String(exp.sha256 || '').toLowerCase();
    var expectedSize = Number(exp.size);
    var expectedMime = String(exp.mime || 'audio/mp4');
    var expectedCodec = String(exp.codec || 'mp4a.40.2');
    var ackInterval = Number(opts.ackInterval) || ACK_INTERVAL_BYTES;
    var maxUnacked = Number(opts.maxUnacked) || MAX_UNACKED_BYTES;
    var onControl = opts.onControl || function () {};
    var onStageBatch = opts.onStageBatch || function () { return Promise.resolve(); };
    var onProgress = opts.onProgress || function () {};

    var state = 'init';
    var failReason = null;
    var chunkSize = 0;
    var chunkCount = 0;
    var expectedSeq = 0;
    var receivedBytes = 0;
    var ackedBytes = 0;
    var ackedSeq = -1;
    var hasher = createSha256();
    var batchParts = [];
    var batchBytes = 0;
    var batchIndex = 0;
    var pendingCommits = Promise.resolve();
    var stageError = null;
    var endMsg = null;

    function fail(reason) {
      if (state === 'failed' || state === 'cancelled') return { ok: false, reason: failReason || reason };
      state = 'failed';
      failReason = String(reason || 'Protocol error');
      return { ok: false, reason: failReason };
    }

    function sendCtrl(obj) {
      var raw = JSON.stringify(obj);
      if (utf8Encode(raw).length > CONTROL_MAX_BYTES) return fail('Control message exceeds 4 KiB');
      onControl(raw, obj);
      return { ok: true };
    }

    function start() {
      if (state !== 'init') return fail('Receiver already started');
      if (!expectedTransferId || !Number.isInteger(expectedAssetId) || expectedAssetId <= 0) {
        return fail('Invalid transfer identity');
      }
      if (!SHA256_RE.test(expectedSha) || !Number.isInteger(expectedSize) || expectedSize < 1 || expectedSize > MAX_AUDIO_BYTES) {
        return fail('Invalid expected asset commitment');
      }
      state = 'ready_sent';
      return sendCtrl({
        type: 'READY',
        v: PROTOCOL_VERSION,
        transfer_id: expectedTransferId,
        asset_id: expectedAssetId,
      });
    }

    function flushStage(finalFlush) {
      if (!batchBytes) return;
      var total = batchBytes;
      var merged = new Uint8Array(total);
      var off = 0;
      for (var i = 0; i < batchParts.length; i++) {
        merged.set(batchParts[i], off);
        off += batchParts[i].length;
      }
      batchParts = [];
      batchBytes = 0;
      var idx = batchIndex++;
      var commitBytes = receivedBytes;
      var commitSeq = expectedSeq - 1;
      pendingCommits = pendingCommits.then(function () {
        if (stageError || state === 'failed' || state === 'cancelled') return;
        return Promise.resolve(onStageBatch(idx, merged, commitBytes, commitSeq)).then(function () {
          if (state === 'failed' || state === 'cancelled') return;
          ackedBytes = commitBytes;
          ackedSeq = commitSeq;
          sendCtrl({
            type: 'ACK',
            v: PROTOCOL_VERSION,
            transfer_id: expectedTransferId,
            ack_seq: ackedSeq,
            ack_bytes: ackedBytes,
          });
        }, function (err) {
          stageError = err || new Error('Stage commit failed');
        });
      });
      void finalFlush;
    }

    function handleControl(raw) {
      if (state === 'failed' || state === 'cancelled') return { ok: false, reason: failReason || 'Closed' };
      if (typeof raw !== 'string') return fail('Control message must be text');
      if (utf8Encode(raw).length > CONTROL_MAX_BYTES) return fail('Control message exceeds 4 KiB');
      var msg;
      try { msg = JSON.parse(raw); } catch (_e) { return fail('Malformed control JSON'); }
      if (!msg || typeof msg !== 'object' || Array.isArray(msg)) return fail('Invalid control payload');
      if (msg.v !== PROTOCOL_VERSION) return fail('Unsupported protocol version');
      if (msg.transfer_id !== expectedTransferId) return fail('Mismatched transfer_id');

      if (msg.type === 'MANIFEST') {
        if (state !== 'ready_sent') return fail('Unexpected MANIFEST');
        var mKeys = Object.keys(msg);
        for (var i = 0; i < mKeys.length; i++) {
          if (FORBIDDEN_MANIFEST_KEYS[mKeys[i]]) return fail('Forbidden path field in MANIFEST');
        }
        if (Number(msg.asset_id) !== expectedAssetId) return fail('MANIFEST asset_id mismatch');
        if (String(msg.sha256 || '').toLowerCase() !== expectedSha) return fail('MANIFEST sha256 mismatch');
        if (Number(msg.size) !== expectedSize) return fail('MANIFEST size mismatch');
        if (msg.mime !== expectedMime || msg.codec !== expectedCodec) return fail('MANIFEST format mismatch');
        var cs = Number(msg.chunk_size);
        var cc = Number(msg.chunk_count);
        if (!Number.isInteger(cs) || cs < 1 || cs > MAX_DATA_PAYLOAD) return fail('Invalid MANIFEST chunk_size');
        if (!Number.isInteger(cc) || cc !== Math.ceil(expectedSize / cs)) return fail('Invalid MANIFEST chunk_count');
        chunkSize = cs;
        chunkCount = cc;
        state = 'accepted';
        sendCtrl({
          type: 'ACCEPT',
          v: PROTOCOL_VERSION,
          transfer_id: expectedTransferId,
          asset_id: expectedAssetId,
        });
        return { ok: true, state: state };
      }

      if (msg.type === 'END') {
        if (state !== 'receiving' && state !== 'accepted') return fail('Unexpected END');
        if (receivedBytes !== expectedSize || expectedSeq !== chunkCount) {
          return fail('Truncated transfer at END');
        }
        if (String(msg.sha256 || '').toLowerCase() !== expectedSha || Number(msg.size) !== expectedSize ||
            Number(msg.chunk_count) !== chunkCount) {
          return fail('END metadata mismatch');
        }
        endMsg = msg;
        state = 'ended';
        flushStage(true);
        return { ok: true, state: state };
      }

      if (msg.type === 'CANCEL' || msg.type === 'ERROR') {
        state = 'cancelled';
        failReason = String(msg.reason || msg.code || 'Sender cancelled transfer').slice(0, 160);
        return { ok: false, cancelled: true, reason: failReason };
      }

      return fail('Unknown control message type');
    }

    function handleData(buf) {
      if (state === 'failed' || state === 'cancelled') return { ok: false, reason: failReason || 'Closed' };
      if (state !== 'accepted' && state !== 'receiving') return fail('Unexpected DATA frame');
      var frame = decodeDataFrame(buf);
      if (!frame.ok) return fail(frame.reason);
      if (frame.seq !== expectedSeq) return fail('Out-of-order or duplicate DATA seq');
      if (frame.offset !== receivedBytes) return fail('DATA offset gap or overlap');
      if (frame.len > chunkSize) return fail('DATA chunk exceeds manifest chunk_size');
      if (frame.offset + frame.len > expectedSize) return fail('DATA exceeds manifest size');
      if ((receivedBytes + frame.len - ackedBytes) > maxUnacked) {
        return fail('Unacknowledged data exceeded 4 MiB cap');
      }
      state = 'receiving';
      // Copy payload bytes out of potentially reused DataChannel buffer.
      var copy = new Uint8Array(frame.len);
      copy.set(frame.payload);
      hasher.update(copy);
      expectedSeq++;
      receivedBytes += frame.len;
      batchParts.push(copy);
      batchBytes += frame.len;
      if (batchBytes >= ackInterval) flushStage(false);
      onProgress(receivedBytes, expectedSize);
      return { ok: true, receivedBytes: receivedBytes, seq: frame.seq };
    }

    async function verify() {
      if (state !== 'ended' || !endMsg) return fail('Transfer not ready for verification');
      await pendingCommits;
      if (stageError) return fail(stageError.message || 'Failed to stage audio chunks');
      if (receivedBytes !== expectedSize || expectedSeq !== chunkCount) {
        return fail('Incomplete transfer');
      }
      var digest = hasher.digestHex();
      if (digest !== expectedSha) return fail('SHA-256 verification failed');
      state = 'verified';
      return { ok: true, sha256: digest, size: receivedBytes, chunkCount: expectedSeq };
    }

    function sendVerified() {
      if (state !== 'verified') return fail('Cannot send VERIFIED before digest check');
      return sendCtrl({
        type: 'VERIFIED',
        v: PROTOCOL_VERSION,
        transfer_id: expectedTransferId,
        asset_id: expectedAssetId,
        sha256: expectedSha,
        size: expectedSize,
      });
    }

    function cancel(reason) {
      if (state === 'verified' || state === 'cancelled') return;
      state = 'cancelled';
      failReason = String(reason || 'Cancelled');
    }

    return {
      start: start,
      handleControl: handleControl,
      handleData: handleData,
      verify: verify,
      sendVerified: sendVerified,
      cancel: cancel,
      getState: function () { return state; },
      getReceivedBytes: function () { return receivedBytes; },
      getAckedBytes: function () { return ackedBytes; },
      getFailure: function () { return failReason; },
    };
  }

  // ---- Per-account IndexedDB cache ------------------------------------------------------------
  function dbNameFor(origin, principalId) {
    var safeOrg = String(origin || 'http://localhost');
    var safePid = String(principalId == null ? '' : principalId).replace(/[^A-Za-z0-9_-]/g, '');
    return DB_PREFIX + sha256Hex(safeOrg).slice(0, 16) + '-' + safePid;
  }

  function cacheKeyFor(parts) {
    return [
      String(parts.org || ''),
      String(parts.principalId || ''),
      String(parts.convId || ''),
      String(parts.messageId || ''),
      String(parts.assetId || ''),
      String(parts.sha256 || '').toLowerCase(),
    ].join('|');
  }

  function reqPromise(req) {
    return new Promise(function (resolve, reject) {
      req.onsuccess = function () { resolve(req.result); };
      req.onerror = function () { reject(req.error || new Error('IndexedDB request failed')); };
    });
  }

  function txDone(tx) {
    return new Promise(function (resolve, reject) {
      tx.oncomplete = function () { resolve(); };
      tx.onabort = function () { reject(tx.error || new Error('IndexedDB transaction aborted')); };
      tx.onerror = function () { reject(tx.error || new Error('IndexedDB transaction error')); };
    });
  }

  function isQuotaError(err) {
    if (!err) return false;
    return err.name === 'QuotaExceededError' || err.name === 'NS_ERROR_DOM_QUOTA_REACHED' ||
      /quota/i.test(String(err.message || ''));
  }

  var localCacheLocks = new Map();
  function withLocalCacheLock(lockName, fn) {
    var prev = localCacheLocks.get(lockName) || Promise.resolve();
    var run = prev.then(function () { return fn(); }, function () { return fn(); });
    var cleanup = run.then(function () {
      if (localCacheLocks.get(lockName) === cleanup) localCacheLocks.delete(lockName);
    }, function () {
      if (localCacheLocks.get(lockName) === cleanup) localCacheLocks.delete(lockName);
    });
    localCacheLocks.set(lockName, cleanup);
    return run;
  }

  function withCacheLock(dbName, fn, locksApi) {
    var lockName = 'lyra-audio-cache-' + dbName;
    if (locksApi && typeof locksApi.request === 'function') {
      var entered = false;
      try {
        return Promise.resolve(locksApi.request(lockName, { mode: 'exclusive' }, function () {
          entered = true;
          return fn();
        })).catch(function (err) {
          if (entered) throw err;
          return withLocalCacheLock(lockName, fn);
        });
      } catch (err) {
        if (entered) throw err;
        return withLocalCacheLock(lockName, fn);
      }
    }
    return withLocalCacheLock(lockName, fn);
  }

  function makeTabId() {
    if (typeof root !== 'undefined' && root.crypto && typeof root.crypto.getRandomValues === 'function') {
      var a = new Uint8Array(8);
      root.crypto.getRandomValues(a);
      var out = '';
      for (var i = 0; i < a.length; i++) out += a[i].toString(16).padStart(2, '0');
      return out;
    }
    return Math.random().toString(16).slice(2) + Date.now().toString(16);
  }

  function createCacheStore(opts) {
    var idb = opts.indexedDB !== undefined ? opts.indexedDB : (typeof root.indexedDB !== 'undefined' ? root.indexedDB : null);
    var locksApi = opts.locks !== undefined ? opts.locks : (typeof navigator !== 'undefined' && navigator && navigator.locks ? navigator.locks : null);
    var origin = opts.origin || (root.location ? root.location.origin : 'http://localhost');
    var principalId = opts.principalId;
    var budgetBytes = Number(opts.budgetBytes) || SOFT_CACHE_BUDGET;
    var orphanTtlMs = Number(opts.orphanTtlMs) || 60000;
    var tabId = opts.tabId ? String(opts.tabId) : makeTabId();
    var dbName = dbNameFor(origin, principalId);
    var onDbOpen = opts.onDbOpen || null;
    var onWidgetChange = opts.onWidgetChange || null;
    var storage = null;
    if (opts.storage !== undefined) {
      storage = opts.storage;
    } else {
      try { storage = (typeof root !== 'undefined' && root.localStorage) ? root.localStorage : null; }
      catch (_e) { storage = null; }
    }
    var lruStorageKey = 'lyra.audio.lru.v1:' + String(principalId);
    var lruMap = new Map();
    var lastLruTs = 0;
    var activeTransfers = new Map();
    var dbPromise = null;
    var openDb = null;
    var closed = false;
    var unavailable = !idb;

    function nextLruTs(ts) {
      var base = (typeof ts === 'number' && Number.isFinite(ts) && ts > 0) ? ts : Date.now();
      lastLruTs = Math.max(base, lastLruTs + 1);
      return lastLruTs;
    }

    function readLruMap() {
      var map = new Map();
      lruMap.forEach(function (v, k) {
        if (typeof v === 'number' && Number.isFinite(v) && v > 0) map.set(k, v);
      });
      if (storage && typeof storage.getItem === 'function') {
        try {
          var raw = storage.getItem(lruStorageKey);
          if (raw) {
            var parsed = JSON.parse(raw);
            if (parsed && typeof parsed === 'object') {
              var keys = Object.keys(parsed);
              for (var i = 0; i < keys.length; i++) {
                var k = keys[i];
                var v = Number(parsed[k]);
                if (Number.isFinite(v) && v > 0) {
                  var prev = map.get(k) || 0;
                  if (v > prev) map.set(k, v);
                  if (v > lastLruTs) lastLruTs = v;
                }
              }
            }
          }
        } catch (_e) { /* best effort */ }
      }
      return map;
    }

    function persistLruMap(map) {
      if (unavailable || closed) return;
      lruMap = new Map();
      if (!map || !map.size) {
        if (storage && typeof storage.removeItem === 'function') {
          try { storage.removeItem(lruStorageKey); } catch (_e) { /* best effort */ }
        }
        return;
      }
      var entries = Array.from(map.entries());
      if (entries.length > 256) {
        entries.sort(function (a, b) { return b[1] - a[1]; });
        entries = entries.slice(0, 256);
      }
      var obj = {};
      for (var i = 0; i < entries.length; i++) {
        lruMap.set(entries[i][0], entries[i][1]);
        obj[entries[i][0]] = entries[i][1];
      }
      if (storage && typeof storage.setItem === 'function') {
        try { storage.setItem(lruStorageKey, JSON.stringify(obj)); } catch (_e) { /* best effort */ }
      }
    }

    function touchLru(key, ts) {
      if (unavailable || closed) return 0;
      var now = nextLruTs(ts);
      var map = readLruMap();
      map.set(String(key), now);
      persistLruMap(map);
      return now;
    }

    function dropLruKeys(keys) {
      if (unavailable || closed || !keys || !keys.length) return;
      var map = readLruMap();
      var changed = false;
      for (var i = 0; i < keys.length; i++) {
        if (map.delete(String(keys[i]))) changed = true;
      }
      if (changed) persistLruMap(map);
    }

    function clearLru() {
      lruMap = new Map();
      if (storage && typeof storage.removeItem === 'function') {
        try { storage.removeItem(lruStorageKey); } catch (_e) { /* best effort */ }
      }
    }

    function effectiveLastPlayed(row, map) {
      var mem = map ? (map.get(row.key) || 0) : 0;
      var recTs = Number(row.lastPlayedAt) || 0;
      return mem > recTs ? mem : recTs;
    }

    function concatChunksToBuffer(chunks) {
      var total = 0;
      for (var i = 0; i < chunks.length; i++) total += chunks[i].byteLength;
      var merged = new Uint8Array(total);
      var off = 0;
      for (var j = 0; j < chunks.length; j++) {
        var part = chunks[j] instanceof Uint8Array
          ? chunks[j]
          : new Uint8Array(chunks[j].buffer, chunks[j].byteOffset, chunks[j].byteLength);
        merged.set(part, off);
        off += part.byteLength;
      }
      return merged.buffer;
    }

    async function extractArrayBuffer(entry) {
      if (!entry) return null;
      if (entry.bytes instanceof ArrayBuffer) return entry.bytes;
      if (entry.bytes && ArrayBuffer.isView(entry.bytes)) {
        var v = entry.bytes;
        if (v.byteOffset === 0 && v.byteLength === v.buffer.byteLength) return v.buffer;
        return v.buffer.slice(v.byteOffset, v.byteOffset + v.byteLength);
      }
      if (Array.isArray(entry.chunks)) return concatChunksToBuffer(entry.chunks);
      if (entry.blob && typeof entry.blob.arrayBuffer === 'function') {
        return await entry.blob.arrayBuffer();
      }
      return null;
    }

    async function materializeRecord(rec) {
      if (!rec) return { ok: false };
      var expectedSize = Number(rec.size);
      if (!Number.isFinite(expectedSize) || expectedSize <= 0) return { ok: false };
      var mime = (typeof rec.mime === 'string' && rec.mime.trim()) ? rec.mime.trim() : 'audio/mp4';
      if (rec.bytes instanceof ArrayBuffer || (rec.bytes && ArrayBuffer.isView(rec.bytes))) {
        if (rec.bytes.byteLength !== expectedSize) return { ok: false };
        var fresh = new Blob([rec.bytes], { type: mime });
        if (fresh.size !== expectedSize) return { ok: false };
        return { ok: true, blob: fresh };
      }
      if (rec.blob && typeof rec.blob.arrayBuffer === 'function') {
        var legacyBuf;
        try { legacyBuf = await rec.blob.arrayBuffer(); }
        catch (_e) { return { ok: false }; }
        if (!legacyBuf || legacyBuf.byteLength !== expectedSize) return { ok: false };
        var freshLegacy = new Blob([legacyBuf], { type: mime });
        if (freshLegacy.size !== expectedSize) return { ok: false };
        return { ok: true, blob: freshLegacy };
      }
      return { ok: false };
    }

    async function deleteCorruptKey(key, messageId) {
      if (unavailable || closed) return;
      await withCacheLock(dbName, async function () {
        if (unavailable || closed) return;
        var curDb;
        try { curDb = await open(); } catch (_e) { return; }
        if (unavailable || closed) return;
        var tx = curDb.transaction(['assets'], 'readwrite');
        tx.objectStore('assets').delete(key);
        await txDone(tx);
        if (unavailable || closed) return;
        dropLruKeys([key]);
        if (!closed && !unavailable && onWidgetChange && messageId != null) {
          var left = await listForWidget(String(messageId));
          if (!closed && !unavailable && onWidgetChange) onWidgetChange(principalId, messageId, left.length > 0);
        }
      }, locksApi);
    }

    function stageLockName(transferId) {
      return 'lyra-audio-stage:' + dbName + ':' + String(transferId);
    }

    function acquireTransferStage(transferId) {
      var tid = String(transferId || '');
      if (!tid || unavailable || closed) return Promise.resolve();
      var existing = activeTransfers.get(tid);
      if (existing) return existing.ready;
      var releaseHold = null;
      var hold = new Promise(function (resolve) { releaseHold = resolve; });
      var entry = {
        released: false,
        lockHeld: false,
        release: function () {
          if (entry.released) return;
          entry.released = true;
          if (releaseHold) releaseHold();
        },
        ready: Promise.resolve(),
      };
      activeTransfers.set(tid, entry);
      if (locksApi && typeof locksApi.request === 'function') {
        entry.ready = new Promise(function (resolveReady) {
          var settledReady = false;
          var doneReady = function () {
            if (!settledReady) { settledReady = true; resolveReady(); }
          };
          try {
            var p = locksApi.request(stageLockName(tid), { mode: 'exclusive' }, function (lock) {
              if (lock !== null && !entry.released) entry.lockHeld = true;
              doneReady();
              if (entry.released) return undefined;
              return hold;
            });
            if (p && typeof p.then === 'function') {
              p.then(doneReady, doneReady);
            } else {
              doneReady();
            }
          } catch (_e) {
            doneReady();
          }
        });
      }
      return entry.ready;
    }

    function releaseTransferStage(transferId) {
      var tid = String(transferId || '');
      if (!tid) return;
      var entry = activeTransfers.get(tid);
      if (!entry) return;
      activeTransfers.delete(tid);
      entry.release();
    }

    function releaseAllTransferStages() {
      activeTransfers.forEach(function (entry) { entry.release(); });
      activeTransfers.clear();
    }

    function open() {
      if (unavailable) return Promise.reject(new Error('IndexedDB unavailable'));
      if (closed) return Promise.reject(new Error('Cache store closed'));
      if (dbPromise) return dbPromise;
      dbPromise = new Promise(function (resolve, reject) {
        var req;
        try { req = idb.open(dbName, 1); }
        catch (err) { unavailable = true; reject(err); return; }
        req.onupgradeneeded = function () {
          var db = req.result;
          if (!db.objectStoreNames.contains('assets')) {
            var assets = db.createObjectStore('assets', { keyPath: 'key' });
            assets.createIndex('by_widget', 'widgetKey', { unique: false });
            assets.createIndex('by_asset', 'assetKey', { unique: false });
            assets.createIndex('by_last_played', 'lastPlayedAt', { unique: false });
          }
          if (!db.objectStoreNames.contains('staging')) {
            var staging = db.createObjectStore('staging', { keyPath: 'stageKey' });
            staging.createIndex('by_transfer', 'transferId', { unique: false });
          }
        };
        req.onsuccess = function () {
          var db = req.result;
          if (closed) { try { db.close(); } catch (_e) { /* ignored */ } reject(new Error('Cache closed')); return; }
          openDb = db;
          db.onversionchange = function () {
            try { db.close(); } catch (_e) { /* ignored */ }
            openDb = null;
            dbPromise = null;
          };
          if (onDbOpen) { try { onDbOpen(principalId, dbName); } catch (_e) { /* ignored */ } }
          sweepOrphanStaging(db).then(function () { resolve(db); }, function () { resolve(db); });
        };
        req.onerror = function () {
          dbPromise = null;
          reject(req.error || new Error('IndexedDB open failed'));
        };
        req.onblocked = function () {
          dbPromise = null;
          reject(new Error('IndexedDB open blocked'));
        };
      });
      return dbPromise;
    }

    async function deleteGroupIfUnchanged(db, tid, seenMax) {
      var tx = db.transaction(['staging'], 'readwrite');
      var store = tx.objectStore('staging');
      var groupRows = tid
        ? await reqPromise(store.index('by_transfer').getAll(tid))
        : (await reqPromise(store.getAll())).filter(function (r) { return !r || !r.transferId; });
      if (!Array.isArray(groupRows) || !groupRows.length) {
        await txDone(tx);
        return 0;
      }
      for (var i = 0; i < groupRows.length; i++) {
        if ((Number(groupRows[i].updatedAt) || 0) > seenMax) {
          await txDone(tx);
          return 0;
        }
      }
      for (var j = 0; j < groupRows.length; j++) store.delete(groupRows[j].stageKey);
      await txDone(tx);
      return groupRows.length;
    }

    async function sweepOrphanStaging(db, sweepOpts) {
      var targetDb = db;
      if (!targetDb) {
        if (unavailable || closed) return { removed: 0, kept: 0 };
        try { targetDb = await open(); } catch (_e) { return { removed: 0, kept: 0 }; }
      }
      var so = sweepOpts || {};
      var now = typeof so.now === 'number' ? so.now : Date.now();
      var ttlMs = typeof so.ttlMs === 'number' ? so.ttlMs : orphanTtlMs;
      var rows;
      try {
        var rtx = targetDb.transaction(['staging'], 'readonly');
        rows = await reqPromise(rtx.objectStore('staging').getAll());
      } catch (_e) {
        return { removed: 0, kept: 0 };
      }
      if (!Array.isArray(rows) || !rows.length) return { removed: 0, kept: 0 };

      var groups = new Map();
      for (var i = 0; i < rows.length; i++) {
        var r = rows[i];
        var tid = r && r.transferId != null ? String(r.transferId) : '';
        var upd = r ? (Number(r.updatedAt) || 0) : 0;
        var g = groups.get(tid);
        if (!g) {
          g = { maxUpdatedAt: upd, owners: new Set(), count: 0, hasTtlLease: false };
          groups.set(tid, g);
        }
        if (upd > g.maxUpdatedAt) g.maxUpdatedAt = upd;
        if (r && r.ownerTabId) g.owners.add(String(r.ownerTabId));
        if (r && r.leaseMode === 'ttl') g.hasTtlLease = true;
        g.count++;
      }

      var removed = 0;
      var kept = 0;
      var entries = Array.from(groups.entries());
      for (var e = 0; e < entries.length; e++) {
        var groupTid = entries[e][0];
        var info = entries[e][1];
        if (groupTid && activeTransfers.has(groupTid)) {
          kept += info.count;
          continue;
        }
        var ownDead = info.owners.size === 1 && info.owners.has(tabId) && !activeTransfers.has(groupTid);
        var handledByLock = false;
        if (groupTid && !info.hasTtlLease && locksApi && typeof locksApi.request === 'function') {
          var entered = false;
          try {
            var lockRes = await Promise.resolve(locksApi.request(
              stageLockName(groupTid),
              { mode: 'exclusive', ifAvailable: true },
              async function (lock) {
                entered = true;
                if (lock === null) return { kept: info.count, removed: 0 };
                var del = await deleteGroupIfUnchanged(targetDb, groupTid, info.maxUpdatedAt);
                return { kept: del ? 0 : info.count, removed: del };
              }
            ));
            if (entered && lockRes) {
              handledByLock = true;
              removed += lockRes.removed;
              kept += lockRes.kept;
            }
          } catch (_err) {
            handledByLock = false;
          }
        }
        if (!handledByLock) {
          if (ownDead || (now - info.maxUpdatedAt) > ttlMs) {
            try {
              var n = await deleteGroupIfUnchanged(targetDb, groupTid, info.maxUpdatedAt);
              removed += n;
              if (!n) kept += info.count;
            } catch (_e2) {
              kept += info.count;
            }
          } else {
            kept += info.count;
          }
        }
      }
      return { removed: removed, kept: kept };
    }

    async function putStageChunk(transferId, batchIdx, bytes) {
      var tid = String(transferId);
      await acquireTransferStage(tid);
      var entry = activeTransfers.get(tid);
      var leaseMode = (entry && entry.lockHeld) ? 'web_lock' : 'ttl';
      var db = await open();
      var tx = db.transaction(['staging'], 'readwrite');
      tx.objectStore('staging').put({
        stageKey: tid + ':' + String(batchIdx).padStart(6, '0'),
        transferId: tid,
        batchIdx: batchIdx,
        bytes: bytes,
        updatedAt: Date.now(),
        ownerTabId: tabId,
        leaseMode: leaseMode,
      });
      await txDone(tx);
    }

    async function clearStage(transferId) {
      var tid = String(transferId || '');
      try {
        if (!unavailable && !closed && tid) {
          var db = await open();
          var tx = db.transaction(['staging'], 'readwrite');
          var idx = tx.objectStore('staging').index('by_transfer');
          var keys = await reqPromise(idx.getAllKeys(tid));
          for (var i = 0; i < keys.length; i++) tx.objectStore('staging').delete(keys[i]);
          await txDone(tx);
        }
      } catch (_e) { /* best effort cleanup */ }
      finally {
        if (tid) releaseTransferStage(tid);
      }
    }

    async function listAllAssets(db) {
      var tx = db.transaction(['assets'], 'readonly');
      var rows = await reqPromise(tx.objectStore('assets').getAll());
      return Array.isArray(rows) ? rows : [];
    }

    async function evictForSpace(db, neededBytes, activeKeys, aggressive, isStale) {
      if (isStale && isStale()) return false;
      var rows = await listAllAssets(db);
      if (isStale && isStale()) return false;
      var total = 0;
      for (var i = 0; i < rows.length; i++) total += Number(rows[i].size) || 0;
      var target = aggressive ? 0 : (budgetBytes - neededBytes);
      if (!aggressive && total <= target) return true;
      var activeSet = activeKeys || new Set();
      var lru = readLruMap();
      rows.sort(function (a, b) {
        var aAct = activeSet.has(a.key) ? 1 : 0;
        var bAct = activeSet.has(b.key) ? 1 : 0;
        if (aAct !== bAct) return aAct - bAct;
        return effectiveLastPlayed(a, lru) - effectiveLastPlayed(b, lru);
      });
      var toDrop = [];
      for (var j = 0; j < rows.length; j++) {
        if (!aggressive && total <= target) break;
        if (aggressive && activeSet.has(rows[j].key)) continue;
        toDrop.push(rows[j]);
        total -= Number(rows[j].size) || 0;
      }
      if (!toDrop.length) return true;
      if (isStale && isStale()) return false;
      var tx = db.transaction(['assets'], 'readwrite');
      var store = tx.objectStore('assets');
      var droppedKeys = [];
      for (var k = 0; k < toDrop.length; k++) {
        store.delete(toDrop[k].key);
        droppedKeys.push(toDrop[k].key);
      }
      await txDone(tx);
      if (unavailable || closed || (isStale && isStale())) return false;
      dropLruKeys(droppedKeys);
      if (!closed && !unavailable && onWidgetChange) {
        var touched = new Set();
        for (var t = 0; t < toDrop.length; t++) touched.add(toDrop[t].messageId);
        touched.forEach(function (mid) {
          listForWidget(String(mid)).then(function (left) {
            if (!closed && !unavailable && onWidgetChange) onWidgetChange(principalId, mid, left.length > 0);
          }).catch(function () {});
        });
      }
      return true;
    }

    async function commitVerified(entry) {
      var isStale = entry && typeof entry.isStale === 'function' ? entry.isStale : null;
      var cancelled = function () { return !!(isStale && isStale()); };
      var tid = String(entry && entry.transferId || '');
      try {
        if (cancelled()) return { stored: false, cancelled: true };
        return await withCacheLock(dbName, async function () {
          var meta = entry.meta;
          var transferId = tid;
          var activeKeys = entry.activeKeys || null;
          if (cancelled()) return { stored: false, cancelled: true };
          if (unavailable || closed) return { stored: false, quotaFallback: true };
          var buf;
          try { buf = await extractArrayBuffer(entry); }
          catch (_e) { return { stored: false, quotaFallback: true }; }
          if (!buf) return { stored: false, quotaFallback: true };
          if (cancelled()) return { stored: false, cancelled: true };
          if (unavailable || closed) return { stored: false, quotaFallback: true };
          var db;
          try { db = await open(); }
          catch (_e) { return { stored: false, quotaFallback: true }; }
          if (cancelled()) return { stored: false, cancelled: true };
          if (unavailable || closed) return { stored: false, quotaFallback: true };

          var key = cacheKeyFor(meta);
          var widgetKey = String(meta.messageId);
          var assetKey = String(meta.messageId) + '|' + String(meta.assetId);
          var now = nextLruTs();
          var record = {
            key: key,
            widgetKey: widgetKey,
            assetKey: assetKey,
            org: String(meta.org || ''),
            principalId: String(meta.principalId || principalId || ''),
            convId: String(meta.convId || ''),
            messageId: Number(meta.messageId),
            assetId: Number(meta.assetId),
            sha256: String(meta.sha256 || '').toLowerCase(),
            title: String(meta.title || 'Audio recording'),
            mime: String(meta.mime || 'audio/mp4'),
            codec: String(meta.codec || 'mp4a.40.2'),
            size: Number(buf.byteLength),
            durationMs: Number(meta.durationMs) || 0,
            completedAt: now,
            lastPlayedAt: now,
            bytes: buf,
          };

          async function writeAtomic() {
            if (cancelled() || unavailable || closed) return false;
            var tx = db.transaction(['assets', 'staging'], 'readwrite');
            tx.objectStore('assets').put(record);
            if (transferId) {
              var sIdx = tx.objectStore('staging').index('by_transfer');
              var sReq = sIdx.getAllKeys(transferId);
              sReq.onsuccess = function () {
                var sKeys = sReq.result || [];
                var ss = tx.objectStore('staging');
                for (var i = 0; i < sKeys.length; i++) ss.delete(sKeys[i]);
              };
            }
            await txDone(tx);
            return true;
          }

          try {
            if (cancelled()) return { stored: false, cancelled: true };
            var evicted = await evictForSpace(db, buf.byteLength, activeKeys, false, isStale);
            if (evicted === false || cancelled()) return { stored: false, cancelled: true };
            if (unavailable || closed) return { stored: false, quotaFallback: true };
            var wrote = await writeAtomic();
            if (!wrote || cancelled() || unavailable || closed) return { stored: false, cancelled: true };
            touchLru(key, now);
            if (!closed && !unavailable && onWidgetChange) onWidgetChange(principalId, meta.messageId, true);
            return { stored: true, key: key, record: record };
          } catch (err) {
            if (cancelled() || unavailable || closed) return { stored: false, cancelled: true };
            if (isQuotaError(err)) {
              try {
                if (cancelled() || unavailable || closed) return { stored: false, cancelled: true };
                var evictedAgg = await evictForSpace(db, buf.byteLength, activeKeys, true, isStale);
                if (evictedAgg === false || cancelled()) return { stored: false, cancelled: true };
                if (unavailable || closed) return { stored: false, quotaFallback: true };
                var wroteRetry = await writeAtomic();
                if (!wroteRetry || cancelled() || unavailable || closed) return { stored: false, cancelled: true };
                touchLru(key, now);
                if (!closed && !unavailable && onWidgetChange) onWidgetChange(principalId, meta.messageId, true);
                return { stored: true, key: key, record: record };
              } catch (_e2) {
                if (cancelled() || unavailable || closed) return { stored: false, cancelled: true };
                await clearStage(transferId);
                return { stored: false, quotaFallback: true };
              }
            }
            await clearStage(transferId);
            return { stored: false, quotaFallback: true };
          }
        }, locksApi);
      } finally {
        if (tid) releaseTransferStage(tid);
      }
    }

    async function getVerified(parts) {
      if (unavailable || closed) return { hit: false };
      var db;
      try { db = await open(); } catch (_e) { return { hit: false }; }
      if (unavailable || closed) return { hit: false };
      var key = cacheKeyFor(parts);
      var rec;
      try {
        var tx = db.transaction(['assets'], 'readonly');
        rec = await reqPromise(tx.objectStore('assets').get(key));
        await txDone(tx);
      } catch (err) {
        if (unavailable || closed) return { hit: false };
        throw err;
      }
      if (unavailable || closed) return { hit: false };
      if (!rec) return { hit: false };
      var expectedSha = String(parts.sha256 || '').toLowerCase();
      var metaValid = rec.sha256 === expectedSha &&
        (parts.size == null || Number(rec.size) === Number(parts.size));
      var mat = metaValid ? await materializeRecord(rec) : { ok: false };
      if (unavailable || closed) return { hit: false };
      if (!mat.ok) {
        await deleteCorruptKey(key, rec.messageId != null ? rec.messageId : parts.messageId);
        return { hit: false, corrupt: true };
      }
      var now = touchLru(key);
      var out = Object.assign({}, rec, { lastPlayedAt: now, blob: mat.blob });
      delete out.bytes;
      return { hit: true, record: out };
    }

    async function getOfflineForAsset(messageId, assetId) {
      if (unavailable || closed) return { hit: false };
      var db;
      try { db = await open(); } catch (_e) { return { hit: false }; }
      if (unavailable || closed) return { hit: false };
      var assetKey = String(messageId) + '|' + String(assetId);
      var rows;
      try {
        var tx = db.transaction(['assets'], 'readonly');
        rows = await reqPromise(tx.objectStore('assets').index('by_asset').getAll(assetKey));
        await txDone(tx);
      } catch (err) {
        if (unavailable || closed) return { hit: false };
        throw err;
      }
      if (unavailable || closed) return { hit: false };
      if (!rows || !rows.length) return { hit: false };
      rows.sort(function (a, b) { return (b.completedAt || 0) - (a.completedAt || 0); });
      var rec = rows[0];
      var mat = await materializeRecord(rec);
      if (unavailable || closed) return { hit: false };
      if (!mat.ok) {
        await deleteCorruptKey(rec.key, rec.messageId != null ? rec.messageId : messageId);
        return { hit: false, corrupt: true };
      }
      var now = touchLru(rec.key);
      var out = Object.assign({}, rec, { lastPlayedAt: now, blob: mat.blob });
      delete out.bytes;
      return { hit: true, record: out };
    }

    async function listForWidget(widgetKey) {
      if (unavailable || closed) return [];
      var db;
      try { db = await open(); } catch (_e) { return []; }
      if (unavailable || closed) return [];
      var tx = db.transaction(['assets'], 'readonly');
      var rows = await reqPromise(tx.objectStore('assets').index('by_widget').getAll(String(widgetKey)));
      return Array.isArray(rows) ? rows : [];
    }

    async function totalBytes() {
      if (unavailable || closed) return 0;
      var db;
      try { db = await open(); } catch (_e) { return 0; }
      if (unavailable || closed) return 0;
      var rows = await listAllAssets(db);
      var sum = 0;
      for (var i = 0; i < rows.length; i++) sum += Number(rows[i].size) || 0;
      return sum;
    }

    async function deleteByKey(key, messageId) {
      if (unavailable || closed) return;
      await withCacheLock(dbName, async function () {
        if (unavailable || closed) return;
        var db;
        try { db = await open(); } catch (_e) { return; }
        if (unavailable || closed) return;
        var tx = db.transaction(['assets'], 'readwrite');
        tx.objectStore('assets').delete(key);
        await txDone(tx);
        if (unavailable || closed) return;
        dropLruKeys([key]);
        if (!closed && !unavailable && onWidgetChange && messageId != null) {
          var left = await listForWidget(String(messageId));
          if (!closed && !unavailable && onWidgetChange) onWidgetChange(principalId, messageId, left.length > 0);
        }
      }, locksApi);
    }

    async function deleteForWidget(messageId) {
      if (unavailable || closed) return 0;
      var db;
      try { db = await open(); } catch (_e) { return 0; }
      if (unavailable || closed) return 0;
      var tx = db.transaction(['assets'], 'readwrite');
      var store = tx.objectStore('assets');
      var keys = await reqPromise(store.index('by_widget').getAllKeys(String(messageId)));
      if (unavailable || closed) return 0;
      for (var i = 0; i < keys.length; i++) store.delete(keys[i]);
      await txDone(tx);
      if (unavailable || closed) return keys.length;
      dropLruKeys(keys);
      if (!closed && !unavailable && onWidgetChange) onWidgetChange(principalId, messageId, false);
      return keys.length;
    }

    async function deleteForAsset(messageId, assetId, keepSha256) {
      if (unavailable || closed) return 0;
      var db;
      try { db = await open(); } catch (_e) { return 0; }
      if (unavailable || closed) return 0;
      var tx = db.transaction(['assets'], 'readwrite');
      var store = tx.objectStore('assets');
      var rows = await reqPromise(store.index('by_asset').getAll(String(messageId) + '|' + String(assetId)));
      if (unavailable || closed) return 0;
      var dropped = [];
      for (var i = 0; i < rows.length; i++) {
        if (keepSha256 && rows[i].sha256 === String(keepSha256).toLowerCase()) continue;
        store.delete(rows[i].key);
        dropped.push(rows[i].key);
      }
      await txDone(tx);
      if (unavailable || closed) return dropped.length;
      dropLruKeys(dropped);
      if (dropped.length && !closed && !unavailable && onWidgetChange) {
        var left = await listForWidget(String(messageId));
        if (!closed && !unavailable && onWidgetChange) onWidgetChange(principalId, messageId, left.length > 0);
      }
      return dropped.length;
    }

    function close() {
      closed = true;
      releaseAllTransferStages();
      if (openDb) {
        try { openDb.close(); } catch (_e) { /* ignored */ }
        openDb = null;
      }
      dbPromise = null;
    }

    function purgeDatabase() {
      close();
      clearLru();
      if (!idb) return Promise.resolve();
      return new Promise(function (resolve) {
        var req;
        try { req = idb.deleteDatabase(dbName); } catch (_e) { resolve(); return; }
        req.onsuccess = function () { resolve(); };
        req.onerror = function () { resolve(); };
        req.onblocked = function () { resolve(); };
      });
    }

    return {
      dbName: dbName,
      tabId: tabId,
      open: open,
      acquireTransferStage: acquireTransferStage,
      releaseTransferStage: releaseTransferStage,
      sweepOrphanStaging: sweepOrphanStaging,
      putStageChunk: putStageChunk,
      clearStage: clearStage,
      commitVerified: commitVerified,
      getVerified: getVerified,
      getOfflineForAsset: getOfflineForAsset,
      listForWidget: listForWidget,
      totalBytes: totalBytes,
      deleteByKey: deleteByKey,
      deleteForWidget: deleteForWidget,
      deleteForAsset: deleteForAsset,
      clearLru: clearLru,
      close: close,
      purgeDatabase: purgeDatabase,
    };
  }

  // ---- DOM helpers (zero HTML-string sinks) ---------------------------------------------------
  function mkEl(tag, attrs) {
    var n = document.createElement(tag);
    if (attrs) {
      var keys = Object.keys(attrs);
      for (var i = 0; i < keys.length; i++) {
        var k = keys[i], v = attrs[k];
        if (v == null || v === false) continue;
        if (k === 'class') n.className = v;
        else if (k === 'text') n.textContent = v;
        else if (k.indexOf('on') === 0 && typeof v === 'function') n.addEventListener(k.slice(2), v);
        else n.setAttribute(k, v === true ? '' : String(v));
      }
    }
    for (var j = 2; j < arguments.length; j++) {
      var kid = arguments[j];
      if (kid == null || kid === false) continue;
      if (Array.isArray(kid)) {
        for (var a = 0; a < kid.length; a++) if (kid[a] != null && kid[a] !== false) n.append(kid[a]);
      } else {
        n.append(kid);
      }
    }
    return n;
  }

  function svgIcon(paths, size) {
    var s = document.createElementNS(SVG_NS, 'svg');
    var sz = size || 16;
    s.setAttribute('viewBox', '0 0 16 16');
    s.setAttribute('width', String(sz));
    s.setAttribute('height', String(sz));
    s.setAttribute('aria-hidden', 'true');
    s.setAttribute('class', 'lw-i');
    for (var i = 0; i < paths.length; i++) {
      var p = document.createElementNS(SVG_NS, 'path');
      p.setAttribute('d', paths[i]);
      p.setAttribute('fill', 'none');
      p.setAttribute('stroke', 'currentColor');
      p.setAttribute('stroke-width', '1.5');
      p.setAttribute('stroke-linecap', 'round');
      p.setAttribute('stroke-linejoin', 'round');
      s.append(p);
    }
    return s;
  }

  var ICONS = {
    note: ['M6.5 11.5V4l6-1.5v7.5', 'M4.5 13a2 2 0 1 1 0-4 2 2 0 0 1 0 4zM10.5 11.5a2 2 0 1 1 0-4 2 2 0 0 1 0 4z'],
    play: ['M5 3.5l8 4.5-8 4.5z'],
    pause: ['M5 3.5h2.2v9H5zM8.8 3.5H11v9H8.8z'],
    more: ['M3.5 8h.01M8 8h.01M12.5 8h.01'],
    close: ['m4 4 8 8M12 4l-8 8'],
  };

  function fmtBytes(n) {
    var v = Number(n) || 0;
    if (v >= 1048576) return (v / 1048576).toFixed(v >= 10485760 ? 0 : 1) + ' MB';
    if (v >= 1024) return Math.round(v / 1024) + ' KB';
    return v + ' B';
  }

  function fmtTime(sec) {
    if (!Number.isFinite(sec) || sec < 0) return '00:00';
    var s = Math.floor(sec);
    var m = Math.floor(s / 60);
    var h = Math.floor(m / 60);
    var ss = String(s % 60).padStart(2, '0');
    var mm = String(m % 60).padStart(2, '0');
    return h > 0 ? (h + ':' + mm + ':' + ss) : (mm + ':' + ss);
  }

  function canPlayAacLc() {
    if (typeof document === 'undefined') return true;
    var a = document.createElement('audio');
    if (!a || typeof a.canPlayType !== 'function') return false;
    var res = a.canPlayType('audio/mp4; codecs="mp4a.40.2"');
    return res === 'probably' || res === 'maybe';
  }

  function sleep(ms, signal) {
    return new Promise(function (resolve, reject) {
      if (signal && signal.aborted) { reject(new Error('Aborted')); return; }
      var t = setTimeout(function () {
        if (signal) signal.removeEventListener('abort', onAbort);
        resolve();
      }, ms);
      function onAbort() {
        clearTimeout(t);
        reject(new Error('Aborted'));
      }
      if (signal) signal.addEventListener('abort', onAbort, { once: true });
    });
  }

  function errStatus(e) { return e && typeof e.status === 'number' ? e.status : 0; }
  function errCode(e) { return (e && e.data && (e.data.error || e.data.code)) || (e && e.error) || ''; }
  var OUTCOME_MAP = {
    verified: 'verified',
    completed: 'completed',
    cancelled: 'cancelled',
    leave: 'cancelled',
    removed: 'cancelled',
    retry: 'cancelled',
    restart: 'cancelled',
    replaced: 'cancelled',
    purged: 'cancelled',
    sign_out: 'cancelled',
    detached: 'cancelled',
    widget_swapped: 'cancelled',
    widget_ended: 'cancelled',
    rejected: 'rejected',
    sender_cancelled: 'rejected',
    source_offline: 'rejected',
    denied: 'rejected',
    timeout: 'timeout',
    setup_timeout: 'timeout',
    stall_timeout: 'timeout',
    answer_timeout: 'timeout',
    ice_timeout: 'timeout',
    dropped: 'dropped',
    failed: 'failed',
    ice_failed: 'failed',
    dtls_failed: 'failed',
  };
  function normOutcome(raw) {
    var key = String(raw || '').toLowerCase();
    return Object.prototype.hasOwnProperty.call(OUTCOME_MAP, key) ? OUTCOME_MAP[key] : 'failed';
  }
  function normViewerReason(raw) {
    var key = String(raw || '').toLowerCase();
    if (Object.prototype.hasOwnProperty.call(VIEWER_SIGNAL_REASONS, key)) return key;
    if (key === 'pair_changed_non_direct') return 'pair_non_direct';
    if (key === 'cancelled' || key === 'leave' || key === 'removed' || key === 'replaced' ||
        key === 'purged' || key === 'sign_out' || key === 'detached' ||
        key === 'widget_swapped' || key === 'widget_ended') return 'viewer_cancelled';
    if (key === 'dc_error' || key === 'dc_closed' || key === 'connection_failed' || key === 'exception') {
      return 'transfer_aborted';
    }
    return null;
  }

  // ---- Runtime controller factory -------------------------------------------------------------
  function create(host) {
    var controllers = new Map(); // widgetKey -> controller
    var caches = new Map();      // principalId -> CacheStore
    var openDialogs = new Map(); // widgetKey -> { dlg, pid, W, closeBtn, skipFocus }
    var changeSubs = new Set();  // Stage 3 subscribers: (widgetKey, snapshotOrNull)
    var dlgSeq = 0;
    var globalAudibleSeq = 0;
    var activeAudibleKey = null;

    function posInt(v) { return Number.isSafeInteger(v) && v > 0 ? v : null; }
    function toKeySet(exemptKeys) {
      if (!exemptKeys) return null;
      if (exemptKeys instanceof Set) return exemptKeys;
      var s = new Set();
      if (typeof exemptKeys[Symbol.iterator] === 'function') {
        for (var k of exemptKeys) s.add(k);
      }
      return s;
    }
    function notifySubs(widgetKey, snap) {
      if (typeof host.onAudioChange === 'function') {
        try { host.onAudioChange(widgetKey, snap); } catch (_e) { /* ignored */ }
      }
      changeSubs.forEach(function (cb) {
        try { cb(widgetKey, snap); } catch (_e) { /* ignored */ }
      });
    }
    function clearAudibleIf(widgetKey) {
      if (activeAudibleKey === widgetKey) activeAudibleKey = null;
    }
    function pauseOthers(exceptKey) {
      controllers.forEach(function (other, k) {
        if (k === exceptKey) return;
        var isActive = other.playing || (other.audio && !other.audio.paused) || other.wantPlay || !!other.transferAutoPlay;
        if (!isActive) return;
        other.playIntentSeq++;
        other.wantPlay = false;
        other.transferAutoPlay = null;
        other.playing = false;
        try { other.audio.pause(); } catch (_e) { /* ignored */ }
        updatePlayBtn(other);
        emitState(other);
      });
    }
    function canAutoPlayIntent(c, wantAuto, intentSeq, pageSeq) {
      return !!(wantAuto && c.wantPlay && c.playIntentSeq === intentSeq &&
        activeAudibleKey === c.key && globalAudibleSeq === pageSeq);
    }
    function clearPlayIntent(c) {
      c.playIntentSeq++;
      c.wantPlay = false;
      c.transferAutoPlay = null;
      clearAudibleIf(c.key);
    }
    function pauseController(c) {
      clearPlayIntent(c);
      var wasPlaying = c.playing;
      c.playing = false;
      try { c.audio.pause(); } catch (_e) { /* ignored */ }
      if (wasPlaying || c.playBtn) updatePlayBtn(c);
      emitState(c);
    }
    function canonicalConvFor(W) {
      return posInt(W && W.convId) || (W && W.m && posInt(W.m.conversation_id)) ||
        (W && W.staged ? null : (typeof host.convId === 'function' ? host.convId() : null));
    }

    function isVisibleFocusTarget(el) {
      if (!el || !el.isConnected || el.disabled || typeof el.focus !== 'function') return false;
      return typeof el.getClientRects === 'function' ? el.getClientRects().length > 0 : true;
    }

    function closeTrackedDialog(widgetKey, skipFocus) {
      var rec = openDialogs.get(widgetKey);
      if (!rec) return;
      if (skipFocus) rec.skipFocus = true;
      openDialogs.delete(widgetKey);
      if (rec.dlg && rec.dlg.open) {
        try { rec.dlg.close(); } catch (_e) { /* ignored */ }
      } else if (rec.dlg && rec.dlg.parentNode) {
        try { rec.dlg.remove(); } catch (_e) { /* ignored */ }
      }
    }

    function closeAllTrackedDialogs(pidFilter, skipFocus) {
      var target = pidFilter == null ? null : String(pidFilter);
      Array.from(openDialogs.entries()).forEach(function (pair) {
        var k = pair[0], rec = pair[1];
        if (target === null || String(rec.pid) === target) closeTrackedDialog(k, skipFocus);
      });
    }

    function currentPid() {
      return typeof host.viewerId === 'function' ? host.viewerId() : null;
    }
    function currentGen() {
      return typeof host.accountGen === 'function' ? host.accountGen() : 0;
    }
    function currentOrg() {
      return typeof host.orgKey === 'function' ? host.orgKey() : (root.location ? root.location.origin : 'local');
    }
    function cacheFor(pid) {
      if (pid == null) return null;
      var k = String(pid);
      if (caches.has(k)) return caches.get(k);
      var store = createCacheStore({
        origin: root.location ? root.location.origin : 'http://localhost',
        principalId: k,
        budgetBytes: SOFT_CACHE_BUDGET,
        onDbOpen: host.recordDb,
        onWidgetChange: host.recordWidgetHint,
      });
      caches.set(k, store);
      return store;
    }

    function noticeSeen(pid) {
      try { return root.localStorage && root.localStorage.getItem(IP_NOTICE_PREFIX + pid) === '1'; }
      catch (_e) { return false; }
    }
    function markNoticeSeen(pid) {
      try { if (root.localStorage) root.localStorage.setItem(IP_NOTICE_PREFIX + pid, '1'); }
      catch (_e) { /* private mode */ }
    }

    function activeCacheKeys() {
      var s = new Set();
      controllers.forEach(function (c) { if (c.cacheKey) s.add(c.cacheKey); });
      return s;
    }

    function getOrCreate(W) {
      var c = controllers.get(W.key);
      var conv = canonicalConvFor(W);
      if (c) {
        c.W = W;
        c.mid = W.mid;
        if (conv != null) c.convId = conv;
        return c;
      }
      var audio = document.createElement('audio');
      audio.preload = 'metadata';
      audio.className = 'lw-audio-el';
      audio.playsInline = true;
      if (typeof audio.setAttribute === 'function') {
        audio.setAttribute('playsinline', '');
        audio.setAttribute('webkit-playsinline', '');
        audio.setAttribute('aria-hidden', 'true');
      }
      audio.hidden = true;
      var strip = mkEl('div', { class: 'lw-audio', 'data-audio-state': 'loading' });
      var liveEl = mkEl('div', { class: 'sr-only lw-audio-live', role: 'status', 'aria-live': 'polite' });
      c = {
        key: W.key,
        W: W,
        mid: W.mid,
        convId: conv,
        pid: currentPid(),
        acctGen: currentGen(),
        assetId: null,
        asset: null,
        iceServers: [],
        allowGuestAudio: false,
        canTransfer: true,
        relayFallbackAvailable: false,
        transport: null,
        lastAttemptMode: null,
        state: STATES.UNCACHED,
        detail: '',
        received: 0,
        total: 0,
        audio: audio,
        blobUrl: null,
        cacheKey: null,
        stored: false,
        fromCache: false,
        mediaSeq: 0,
        cspSeq: 0,
        onAudioError: null,
        onCspViolation: null,
        cspBlocked: false,
        cspReloadNeeded: false,
        playbackRetryable: false,
        playbackRetryCount: 0,
        lastErrorCode: 0,
        sessionBlob: null,
        playBlocked: false,
        playing: false,
        wantPlay: false,
        playIntentSeq: 0,
        transferAutoPlay: null,
        currentTime: 0,
        duration: 0,
        strip: strip,
        liveEl: liveEl,
        pc: null,
        dc: null,
        abortCtl: null,
        transferId: null,
        sessionId: null,
        setupTimer: 0,
        directConnectTimer: 0,
        stallTimer: 0,
        statsTimer: 0,
        seeking: false,
        opSeq: 0,
        presentSeq: 0,
        transferOp: 0,
        transferAssetId: null,
        transferSha256: null,
        loadedAssetId: null,
        loadedSha256: null,
        pendingSeek: null,
        pendingTransferSeek: null,
        suspended: false,
        lastAnnounce: '',
        seekInput: null,
        timeEl: null,
        playBtn: null,
        barFill: null,
        progText: null,
      };
      audio.addEventListener('loadedmetadata', function () {
        if (controllers.get(c.key) !== c) return;
        clearCspListener(c);
        c.cspBlocked = false;
        c.cspReloadNeeded = false;
        c.playbackRetryable = false;
        c.playbackRetryCount = 0;
        c.lastErrorCode = 0;
        c.sessionBlob = null;
        if (Number.isFinite(audio.duration) && audio.duration > 0) c.duration = audio.duration;
        if (c.pendingSeek !== null) {
          var target = c.pendingSeek;
          c.pendingSeek = null;
          if (c.duration > 0) target = Math.min(target, c.duration);
          c.currentTime = target;
          try { audio.currentTime = target; } catch (_e) { /* ignored */ }
        }
        updateTimeDom(c);
        emitState(c);
      });
      audio.addEventListener('timeupdate', function () {
        if (controllers.get(c.key) !== c) return;
        if (!c.seeking && c.pendingSeek === null) c.currentTime = audio.currentTime || 0;
        if (Number.isFinite(audio.duration) && audio.duration > 0) c.duration = audio.duration;
        updateTimeDom(c);
        emitState(c);
      });
      audio.addEventListener('play', function () {
        if (controllers.get(c.key) !== c) return;
        if (c.audio.paused) return;
        if (!c.wantPlay || activeAudibleKey !== c.key) {
          try { c.audio.pause(); } catch (_e) { /* ignored */ }
          c.playing = false;
          updatePlayBtn(c);
          emitState(c);
          return;
        }
        c.playing = true;
        c.playBlocked = false;
        updatePlayBtn(c);
        emitState(c);
      });
      audio.addEventListener('pause', function () {
        if (controllers.get(c.key) !== c) return;
        if (!c.audio.paused) return;
        c.playing = false;
        if (!c.wantPlay) clearAudibleIf(c.key);
        updatePlayBtn(c);
        emitState(c);
      });
      audio.addEventListener('ended', function () {
        if (controllers.get(c.key) !== c) return;
        c.playing = false;
        c.wantPlay = false;
        clearAudibleIf(c.key);
        c.currentTime = c.duration || 0;
        updateTimeDom(c);
        updatePlayBtn(c);
        emitState(c);
      });
      audio.addEventListener('seeked', function () {
        if (controllers.get(c.key) !== c) return;
        c.currentTime = audio.currentTime || 0;
        updateTimeDom(c);
        emitState(c);
      });
      controllers.set(W.key, c);
      return c;
    }

    function snapshot(c) {
      return {
        assetId: c.assetId,
        state: c.state,
        cached: c.state === STATES.CACHED,
        playing: c.playing,
        wantPlay: !!c.wantPlay,
        audible: activeAudibleKey === c.key && !!c.playing,
        playBlocked: c.playBlocked,
        currentTime: c.currentTime,
        duration: c.duration || (c.asset && c.asset.duration_ms ? c.asset.duration_ms / 1000 : 0),
        transferred: c.received,
        total: c.total || (c.asset ? c.asset.size : 0),
        transport: c.transport || null,
        error: c.state === STATES.ACCESS_DENIED || c.state === STATES.DIRECT_FAILED ||
          c.state === STATES.SENDER_UNAVAILABLE || c.state === STATES.UNSUPPORTED_FORMAT ? c.detail : null,
      };
    }

    function emitState(c) {
      var snap = snapshot(c);
      var W = c.W;
      if (W && W.port && c.assetId != null) {
        try { W.port.postMessage({ type: 'lw:audio-state', state: snap }); } catch (_e) { /* closed */ }
      }
      notifySubs(c.key, snap);
    }

    function announce(c, text) {
      if (!text || text === c.lastAnnounce) return;
      c.lastAnnounce = text;
      c.liveEl.textContent = text;
    }

    function notifyResize(c) {
      var W = c.W;
      if (W && typeof host.onStripResize === 'function') host.onStripResize(W);
    }

    // Never suppress transfer consent, recovery, access or storage messages.
    function canEmbedPlayer(W) {
      var c = controllers.get(W.key);
      return !!(c && c.W === W && W.port && W.frame && W.ready && !c.suspended &&
        !(W.ended || (W.state ? W.state.ended : W.m && W.m.widget && W.m.widget.ended)) &&
        W.embeddedAudioId && W.embeddedAudioId === c.assetId && c.loadedAssetId === c.assetId &&
        c.blobUrl && !c.playBlocked && (c.state === STATES.CACHED || c.state === STATES.READY));
    }

    function syncPlayer(W, hadFocus) {
      var c = controllers.get(W.key);
      if (!c || c.W !== W || !W.audioHost || c.strip.parentNode !== W.audioHost) return;
      var hidden = !W.showPlayer && canEmbedPlayer(W);
      if (W.audioHost.hidden === hidden) return;
      // A render may already have replaced the focused control.
      if (hidden && (hadFocus || c.strip.contains(document.activeElement))) W.moreBtn?.focus({ preventScroll: true });
      W.audioHost.hidden = hidden;
      notifyResize(c);
    }

    function attachStrip(c, hadFocus) {
      var W = c.W;
      if (!W || !W.audioHost) return;
      if (c.strip.parentNode !== W.audioHost) {
        W.audioHost.replaceChildren(c.strip, c.audio);
      } else if (c.audio.parentNode !== W.audioHost && typeof W.audioHost.append === 'function') {
        W.audioHost.append(c.audio);
      }
      W.audioPresented = true;
      syncPlayer(W, hadFocus);
    }

    // One automatic reload per tab. An extension or a proxy can keep blocking blob: media after the reload, and a
    // widget may show its player on every load, so later blocks only offer the Reload button. A tab that cannot
    // keep the note never reloads by itself.
    var CSP_RELOAD_KEY = 'lyra.audio.cspReloadAt';
    function canAutoReloadForCsp() {
      try {
        if (sessionStorage.getItem(CSP_RELOAD_KEY)) return false;
        sessionStorage.setItem(CSP_RELOAD_KEY, String(Date.now()));
        return !!sessionStorage.getItem(CSP_RELOAD_KEY);
      } catch (_e) {
        return false;
      }
    }

    function clearCspListener(c) {
      c.cspSeq = (c.cspSeq || 0) + 1;
      if (c.onCspViolation && typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
        try { document.removeEventListener('securitypolicyviolation', c.onCspViolation); } catch (_e) { /* ignored */ }
      }
      c.onCspViolation = null;
    }

    function scheduleCspCleanup(c, token) {
      setTimeout(function () {
        if (controllers.get(c.key) === c && c.cspSeq === token) clearCspListener(c);
      }, 0);
    }

    function formatAudioErrorDetail(mediaErr) {
      var code = mediaErr && typeof mediaErr.code === 'number' ? mediaErr.code : 0;
      return code > 0 ? ('Playback failed (code ' + code + ')') : 'Playback failed';
    }

    function releaseMedia(c, skipEmptyLoad, keepCsp) {
      c.mediaSeq = (c.mediaSeq || 0) + 1;
      if (!keepCsp) clearCspListener(c);
      if (c.onAudioError && typeof c.audio.removeEventListener === 'function') {
        try { c.audio.removeEventListener('error', c.onAudioError); } catch (_e) { /* ignored */ }
      }
      c.onAudioError = null;
      var oldUrl = c.blobUrl;
      c.blobUrl = null;
      c.cacheKey = null;
      c.stored = false;
      c.fromCache = false;
      c.loadedAssetId = null;
      c.loadedSha256 = null;
      c.pendingSeek = null;
      c.cspBlocked = false;
      c.cspReloadNeeded = false;
      c.playbackRetryable = false;
      c.lastErrorCode = 0;
      c.sessionBlob = null;
      try { c.audio.pause(); } catch (_e) { /* ignored */ }
      c.playing = false;
      c.currentTime = 0;
      c.duration = 0;
      c.playBlocked = false;
      if (!skipEmptyLoad && (oldUrl || c.audio.src)) {
        c.audio.removeAttribute('src');
        try { c.audio.load(); } catch (_e) { /* ignored */ }
      }
      if (oldUrl) {
        try { URL.revokeObjectURL(oldUrl); } catch (_e) { /* ignored */ }
      }
    }

    function clearAssetMeta(c) {
      c.asset = null;
      c.assetId = null;
      c.total = 0;
      c.relayFallbackAvailable = false;
      c.transport = null;
      c.lastAttemptMode = null;
    }

    function cardConnected(c) {
      return !!(c && c.W && c.W.card && c.W.card.isConnected);
    }

    function clearTimers(c) {
      if (c.setupTimer) { clearTimeout(c.setupTimer); c.setupTimer = 0; }
      if (c.directConnectTimer) { clearTimeout(c.directConnectTimer); c.directConnectTimer = 0; }
      if (c.stallTimer) { clearTimeout(c.stallTimer); c.stallTimer = 0; }
      if (c.statsTimer) { clearInterval(c.statsTimer); c.statsTimer = 0; }
    }

    function isTransferActive(c) {
      return c.transferOp > 0 && c.transferOp === c.opSeq &&
        (c.state === STATES.CONNECTING || c.state === STATES.TRANSFERRING || c.state === STATES.VERIFYING);
    }

    function applySeekOrDefer(c, seekSec) {
      if (typeof seekSec !== 'number' || !Number.isFinite(seekSec) || seekSec < 0) return;
      var target = seekSec;
      var maxDur = c.duration || (Number.isFinite(c.audio.duration) && c.audio.duration > 0 ? c.audio.duration : 0);
      if (maxDur > 0) target = Math.min(target, maxDur);
      c.currentTime = target;
      if (c.blobUrl && c.audio.readyState >= 1) {
        c.pendingSeek = null;
        try { c.audio.currentTime = target; } catch (_e) { /* ignored */ }
      } else {
        c.pendingSeek = target;
        if (c.blobUrl) {
          try { c.audio.currentTime = target; } catch (_e) { /* applied on loadedmetadata */ }
        }
      }
      updateTimeDom(c);
    }

    function bestEffortSignalCancel(c, outcome, bytes, reason) {
      var sid = c.sessionId;
      var mid = c.mid;
      if (!sid || !mid) return;
      c.sessionId = null;
      var body = {
        type: 'cancel',
        outcome: normOutcome(outcome || 'cancelled'),
        bytes_transferred: Number(bytes) || 0,
      };
      var cleanReason = normViewerReason(reason || outcome);
      if (cleanReason) body.reason = cleanReason;
      try {
        host.api('POST', '/api/v1/messages/' + mid + '/widget/audio/sessions/' + encodeURIComponent(sid) + '/signal', body).catch(function () {});
      } catch (_e) { /* ignore */ }
    }

    function disposeTransfer(c, outcome, notifyServer, reason) {
      clearTimers(c);
      c.transferOp = 0;
      c.transferAssetId = null;
      c.transferSha256 = null;
      c.pendingTransferSeek = null;
      if (c.abortCtl) {
        try { c.abortCtl.abort(); } catch (_e) { /* ignored */ }
        c.abortCtl = null;
      }
      if (c.dc) {
        try { c.dc.onmessage = null; c.dc.onopen = null; c.dc.onclose = null; c.dc.onerror = null; c.dc.close(); } catch (_e) { /* ignored */ }
        c.dc = null;
      }
      if (c.pc) {
        try {
          c.pc.ondatachannel = null;
          c.pc.onconnectionstatechange = null;
          c.pc.oniceconnectionstatechange = null;
          c.pc.close();
        } catch (_e) { /* ignored */ }
        c.pc = null;
      }
      var tid = c.transferId;
      c.transferId = null;
      var stageDone = Promise.resolve();
      if (tid) {
        var cs = cacheFor(c.pid);
        if (cs) stageDone = cs.clearStage(tid).catch(function () {});
      }
      if (notifyServer && c.sessionId) bestEffortSignalCancel(c, outcome || 'cancelled', c.received, reason || outcome);
      else c.sessionId = null;
      return stageDone;
    }

    function updateTimeDom(c) {
      var dur = c.duration || (c.asset && c.asset.duration_ms ? c.asset.duration_ms / 1000 : 0);
      if (c.timeEl) c.timeEl.textContent = fmtTime(c.currentTime) + ' / ' + fmtTime(dur);
      if (c.seekInput && !c.seeking) {
        var ratio = dur > 0 ? Math.min(1000, Math.max(0, Math.round((c.currentTime / dur) * 1000))) : 0;
        c.seekInput.value = String(ratio);
      }
    }

    function updatePlayBtn(c) {
      if (!c.playBtn) return;
      c.playBtn.replaceChildren(svgIcon(c.playing ? ICONS.pause : ICONS.play, 15));
      c.playBtn.setAttribute('aria-label', c.playing ? 'Pause audio' : 'Play audio');
    }

    function updateProgressDom(c) {
      var pct = c.total > 0 ? Math.min(100, Math.max(0, Math.round((c.received / c.total) * 100))) : 0;
      if (c.barFill) c.barFill.style.width = pct + '%';
      if (c.barFill && c.barFill.parentNode) c.barFill.parentNode.setAttribute('aria-valuenow', String(pct));
      if (c.progText) c.progText.textContent = fmtBytes(c.received) + ' / ' + fmtBytes(c.total);
    }

    function setState(c, nextState, detail, skipRender) {
      c.state = nextState;
      c.detail = detail || '';
      c.strip.setAttribute('data-audio-state', nextState);
      if (!skipRender) renderStrip(c);
      var msgMap = {};
      msgMap[STATES.CONNECTING] = c.transport === 'attachment' ? 'Loading recording' : c.transport === 'relay' ? 'Connecting via relay' : 'Connecting directly to audio source';
      msgMap[STATES.VERIFYING] = 'Checking recording integrity';
      msgMap[STATES.READY] = 'Audio ready to play';
      msgMap[STATES.CACHED] = 'Audio cached on this device';
      msgMap[STATES.SENDER_UNAVAILABLE] = 'Sender offline';
      msgMap[STATES.DIRECT_FAILED] = c.transport === 'attachment' ? 'Could not load recording' : c.lastAttemptMode === 'relay_fallback' ? 'Could not connect to audio source' : 'Could not connect directly';
      msgMap[STATES.ACCESS_DENIED] = 'Audio unavailable';
      msgMap[STATES.STORAGE_UNAVAILABLE] = 'Play for this session, will not be saved';
      msgMap[STATES.UNSUPPORTED_FORMAT] = c.detail || 'This browser cannot play this recording';
      if (msgMap[nextState]) announce(c, msgMap[nextState]);
      emitState(c);
    }

    function renderStrip(c) {
      var active = typeof document !== 'undefined' ? document.activeElement : null;
      var focusIntent = null;
      if (active && c.strip.contains(active)) {
        if (active.classList && active.classList.contains('lw-audio-more')) focusIntent = 'more';
        else if (active.classList && active.classList.contains('lw-audio-seek')) focusIntent = 'seek';
        else if (active.classList && active.classList.contains('lw-audio-play')) focusIntent = 'play';
        else focusIntent = 'action';
      }

      c.seekInput = null;
      c.timeEl = null;
      c.playBtn = null;
      c.barFill = null;
      c.progText = null;

      var title = (c.asset && c.asset.title) || 'Audio recording';
      var sizeTxt = c.asset && c.asset.size ? fmtBytes(c.asset.size) : '';
      var moreBtn = mkEl('button', {
        type: 'button',
        class: 'lw-audio-more',
        'aria-label': 'Audio on this device',
        'data-tip': 'Audio on this device',
        onclick: function () { if (c.W) openCacheDialog(c.W); },
      }, svgIcon(ICONS.more, 15));
      var top = mkEl('div', { class: 'lw-audio-top' },
        svgIcon(ICONS.note, 15),
        mkEl('span', { class: 'lw-audio-title', text: title }),
        sizeTxt ? mkEl('span', { class: 'lw-audio-size tnum', text: sizeTxt }) : null,
        moreBtn
      );

      var primaryBtn = null;
      var kids = [top];
      var st = c.state;
      var pid = currentPid();

      if (st === STATES.UNCACHED) {
        if (!hasAttachment(c.asset) && !noticeSeen(pid)) {
          kids.push(mkEl('p', {
            class: 'lw-audio-notice',
            text: 'Direct transfer shares your network address with the audio source.',
          }));
        }
        primaryBtn = mkEl('button', {
          type: 'button',
          class: 'lw-audio-btn lw-audio-primary ctl-face',
          text: sizeTxt ? ('Get audio \u00b7 ' + sizeTxt) : 'Get audio',
          onclick: function () { startTransfer(c, true); },
        });
        kids.push(mkEl('div', { class: 'lw-audio-controls' }, primaryBtn));
      } else if (st === STATES.CONNECTING || st === STATES.VERIFYING) {
        var label = st === STATES.CONNECTING
          ? (c.transport === 'attachment' ? 'Loading recording…' : c.transport === 'relay' ? 'Connecting via relay\u2026' : 'Connecting directly\u2026')
          : 'Checking recording\u2026';
        primaryBtn = mkEl('button', {
          type: 'button',
          class: 'lw-audio-btn ctl-face',
          text: 'Cancel',
          onclick: function () { cancelTransfer(c); },
        });
        kids.push(mkEl('div', { class: 'lw-audio-controls' },
          mkEl('div', { class: 'lw-audio-bar is-indeterminate', role: 'progressbar', 'aria-label': label },
            mkEl('div', { class: 'lw-audio-bar-fill' })),
          mkEl('span', { class: 'lw-audio-meta', text: label }),
          primaryBtn
        ));
      } else if (st === STATES.TRANSFERRING) {
        var pct = c.total > 0 ? Math.min(100, Math.max(0, Math.round((c.received / c.total) * 100))) : 0;
        c.barFill = mkEl('div', { class: 'lw-audio-bar-fill' });
        c.barFill.style.width = pct + '%';
        c.progText = mkEl('span', { class: 'lw-audio-meta tnum', text: fmtBytes(c.received) + ' / ' + fmtBytes(c.total) });
        primaryBtn = mkEl('button', {
          type: 'button',
          class: 'lw-audio-btn ctl-face',
          text: 'Cancel',
          onclick: function () { cancelTransfer(c); },
        });
        kids.push(mkEl('div', { class: 'lw-audio-controls' },
          mkEl('div', {
            class: 'lw-audio-bar',
            role: 'progressbar',
            'aria-valuemin': '0',
            'aria-valuemax': '100',
            'aria-valuenow': String(pct),
            'aria-label': 'Audio transfer progress',
          }, c.barFill),
          c.progText,
          primaryBtn
        ));
      } else if (st === STATES.READY || st === STATES.CACHED || st === STATES.STORAGE_UNAVAILABLE) {
        c.playBtn = mkEl('button', {
          type: 'button',
          class: 'lw-audio-btn lw-audio-play ctl-face is-icon',
          'aria-label': c.playing ? 'Pause audio' : 'Play audio',
          onclick: function () { togglePlay(c); },
        }, svgIcon(c.playing ? ICONS.pause : ICONS.play, 15));
        primaryBtn = c.playBtn;
        var dur = c.duration || (c.asset && c.asset.duration_ms ? c.asset.duration_ms / 1000 : 0);
        var ratio = dur > 0 ? Math.min(1000, Math.max(0, Math.round((c.currentTime / dur) * 1000))) : 0;
        c.seekInput = mkEl('input', {
          type: 'range',
          class: 'lw-audio-seek',
          min: '0',
          max: '1000',
          step: '1',
          value: String(ratio),
          'aria-label': 'Seek audio',
          oninput: function () { c.seeking = true; },
          onchange: function () {
            c.seeking = false;
            var d = c.duration || (c.audio.duration || 0);
            if (d > 0) seekController(c, (Number(c.seekInput.value) / 1000) * d);
          },
        });
        c.timeEl = mkEl('span', { class: 'lw-audio-time tnum', text: fmtTime(c.currentTime) + ' / ' + fmtTime(dur) });
        kids.push(mkEl('div', { class: 'lw-audio-controls' }, c.playBtn, c.seekInput, c.timeEl));
        var subText = '';
        if (st === STATES.CACHED) subText = 'Cached on this device';
        else if (st === STATES.STORAGE_UNAVAILABLE) subText = "Play for this session \u00b7 won't be saved";
        if (c.playBlocked) subText = (subText ? subText + ' \u00b7 ' : '') + 'Press Play to listen';
        if (subText) kids.push(mkEl('div', { class: 'lw-audio-sub', text: subText }));
      } else if (st === STATES.SENDER_UNAVAILABLE) {
        primaryBtn = mkEl('button', {
          type: 'button',
          class: 'lw-audio-btn ctl-face',
          text: 'Retry',
          onclick: function () { retry(c); },
        });
        kids.push(mkEl('div', { class: 'lw-audio-controls' },
          mkEl('span', { class: 'lw-audio-meta is-warn', text: 'Sender offline' }),
          primaryBtn
        ));
      } else if (st === STATES.DIRECT_FAILED) {
        primaryBtn = mkEl('button', {
          type: 'button',
          class: 'lw-audio-btn ctl-face',
          text: 'Retry',
          onclick: function () { retry(c); },
        });
        kids.push(mkEl('div', { class: 'lw-audio-controls' },
          mkEl('span', { class: 'lw-audio-meta is-bad', text: c.transport === 'attachment' ? 'Could not load recording' : c.lastAttemptMode === 'relay_fallback' ? 'Couldn\u2019t connect' : 'Couldn\u2019t connect directly' }),
          primaryBtn
        ));
      } else if (st === STATES.ACCESS_DENIED) {
        kids.push(mkEl('div', { class: 'lw-audio-controls' },
          mkEl('span', { class: 'lw-audio-meta is-bad', text: 'Audio unavailable' })
        ));
      } else if (st === STATES.UNSUPPORTED_FORMAT) {
        var unsupText = c.detail || 'This browser cannot play this recording';
        if (c.playbackRetryable) {
          primaryBtn = mkEl('button', {
            type: 'button',
            class: 'lw-audio-btn ctl-face',
            text: c.cspReloadNeeded ? 'Reload' : 'Retry',
            onclick: function () {
              if (c.cspReloadNeeded && typeof host.reloadForCsp === 'function') host.reloadForCsp();
              else retryPlayback(c);
            },
          });
          kids.push(mkEl('div', { class: 'lw-audio-controls' },
            mkEl('span', { class: 'lw-audio-meta is-warn', text: unsupText }),
            primaryBtn
          ));
        } else {
          kids.push(mkEl('div', { class: 'lw-audio-controls' },
            mkEl('span', { class: 'lw-audio-meta is-warn', text: unsupText })
          ));
        }
      }

      kids.push(c.liveEl);
      c.strip.replaceChildren.apply(c.strip, kids);
      attachStrip(c, !!focusIntent);
      if (focusIntent && !c.W.audioHost.hidden) {
        var nextFocus = null;
        if (focusIntent === 'more') nextFocus = moreBtn;
        else if (focusIntent === 'seek') nextFocus = c.seekInput || c.playBtn || primaryBtn || moreBtn;
        else if (focusIntent === 'play') nextFocus = c.playBtn || primaryBtn || moreBtn;
        else nextFocus = primaryBtn || c.playBtn || moreBtn;
        if (isVisibleFocusTarget(nextFocus)) nextFocus.focus({ preventScroll: true });
      }
      notifyResize(c);
    }

    function bindBlobPlayback(c, blob, cacheKey, stored, nextState, assetId, sha256, initialSeek, fromCache, opts) {
      releaseMedia(c, true);
      var mySeq = ++c.mediaSeq;
      var bindToken = ++c.cspSeq;
      var retryCount = (opts && typeof opts.retryCount === 'number') ? opts.retryCount : 0;
      c.playbackRetryCount = retryCount;
      var mime = (c.asset && c.asset.mime) || 'audio/mp4';
      var playBlob = (blob && typeof blob.type === 'string' && blob.type) ? blob : new Blob([blob], { type: mime });
      var url = URL.createObjectURL(playBlob);
      // Release raw JS Blob references immediately when persisted in IDB to minimize WebKit RAM spikes.
      var fallbackBlob = stored ? null : playBlob;
      blob = null;
      playBlob = null;
      c.blobUrl = url;
      c.cacheKey = cacheKey || null;
      c.stored = !!stored;
      c.fromCache = fromCache === undefined ? (!!stored && !!cacheKey) : !!fromCache;
      c.loadedAssetId = assetId != null ? Number(assetId) : c.assetId;
      c.loadedSha256 = sha256 ? String(sha256).toLowerCase() : (c.asset && c.asset.sha256 ? String(c.asset.sha256).toLowerCase() : null);
      if (typeof initialSeek === 'number' && Number.isFinite(initialSeek) && initialSeek >= 0) {
        c.pendingSeek = initialSeek;
        c.currentTime = initialSeek;
      }

      function handleCspBlocked() {
        if (controllers.get(c.key) !== c || bindToken !== c.cspSeq) return;
        c.opSeq++;
        clearPlayIntent(c);
        releaseMedia(c);
        // Never wipe a verified IndexedDB entry when CSP media-src blocked blob: playback.
        c.playbackRetryable = true;
        c.cspReloadNeeded = true;
        c.lastErrorCode = 4;
        setState(c, STATES.UNSUPPORTED_FORMAT, 'Playback blocked by security policy — reload required');
        if (typeof host.reloadForCsp === 'function' && canAutoReloadForCsp()) {
          host.reloadForCsp();
        }
      }

      c.onCspViolation = function (ev) {
        if (controllers.get(c.key) !== c || bindToken !== c.cspSeq) return;
        var dir = String((ev && (ev.effectiveDirective || ev.violatedDirective)) || '').toLowerCase();
        if (dir.indexOf('media-src') !== 0) return;
        var blocked = String((ev && ev.blockedURI) || '');
        var evTarget = ev && ev.target;
        if (evTarget && String(evTarget.tagName || '').toUpperCase() === 'AUDIO' && evTarget !== c.audio && blocked !== url) return;
        var matchesTarget = (evTarget === c.audio) ||
          blocked === 'blob' || blocked === url || blocked.indexOf('blob:') === 0;
        if (!matchesTarget) return;
        c.cspBlocked = true;
        handleCspBlocked();
      };
      if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
        document.addEventListener('securitypolicyviolation', c.onCspViolation);
      }

      c.onAudioError = function () {
        if (controllers.get(c.key) !== c || !c.blobUrl || mySeq !== c.mediaSeq) return;
        if (c.audio.src && c.audio.src !== c.blobUrl) return;
        if (c.cspBlocked) {
          handleCspBlocked();
          return;
        }
        var mediaErr = c.audio && c.audio.error ? c.audio.error : null;
        var errCode = mediaErr && typeof mediaErr.code === 'number' ? mediaErr.code : 0;
        var errMsg = mediaErr && typeof mediaErr.message === 'string' ? mediaErr.message.trim() : '';
        var isTransient = (errCode === 1 || errCode === 2);
        var keepCsp = (errCode === 4);
        var wasFromCache = !!c.fromCache;
        var wasStored = !!c.stored;
        var brokenKey = c.cacheKey;
        var brokenMid = c.mid;
        var brokenPid = c.pid;
        var brokenAssetId = c.loadedAssetId;
        var brokenSha = c.loadedSha256;
        var savedSeek = c.pendingSeek !== null ? c.pendingSeek : (c.currentTime > 0 ? c.currentTime : undefined);
        var savedWantPlay = !!(c.wantPlay && (!activeAudibleKey || activeAudibleKey === c.key));
        var savedNextState = c.state;
        var offlineSender = senderUnavailable(c.asset);
        if (typeof console !== 'undefined' && typeof console.warn === 'function') {
          console.warn('[lyra-audio] playback error code=' + errCode + ' stored=' + wasStored +
            ' fromCache=' + wasFromCache + ' retry=' + retryCount + (errMsg ? (' msg=' + errMsg) : ''));
        }
        clearPlayIntent(c);
        // Only keep the CSP listener across code === 4 (MEDIA_ERR_SRC_NOT_SUPPORTED) so a late
        // securitypolicyviolation arriving on the tick after error is still caught without leaking listeners.
        releaseMedia(c, false, keepCsp);

        // Previously cached entry with non-transient decode/corrupt error: auto-evict and recover to uncached (Task #399).
        // When code === 4 (MEDIA_ERR_SRC_NOT_SUPPORTED), defer one tick so a late securitypolicyviolation
        // on media-src blob: can cancel eviction and preserve the verified IDB entry.
        if (wasFromCache && brokenKey && !isTransient) {
          var evictCached = function () {
            clearCspListener(c);
            var cs = cacheFor(brokenPid);
            if (cs) cs.deleteByKey(brokenKey, brokenMid).catch(function () {});
            setState(c, offlineSender ? STATES.SENDER_UNAVAILABLE : STATES.UNCACHED);
          };
          if (errCode === 4) {
            var evictOp = ++c.opSeq;
            var evictGen = currentGen();
            setTimeout(function () {
              if (c.cspBlocked || evictOp !== c.opSeq || currentGen() !== evictGen || controllers.get(c.key) !== c || c.suspended) {
                if (controllers.get(c.key) === c && c.cspSeq === bindToken) clearCspListener(c);
                return;
              }
              evictCached();
            }, 0);
            return;
          }
          evictCached();
          return;
        }

        // Freshly SHA-256 + MP4-verified transfer (or transient ABORTED/NETWORK error): NEVER delete the verified IDB cache.
        // Retry once by binding a fresh blob: URL (reading from IDB when stored so WebKit gets a fresh Blob).
        if (retryCount < 1 && ((wasStored && brokenKey && brokenAssetId != null && brokenSha) || fallbackBlob)) {
          var retryOp = ++c.opSeq;
          var retryGen = currentGen();
          var retryIntentSeq = 0;
          var retryPageSeq = 0;
          if (savedWantPlay) {
            retryIntentSeq = ++c.playIntentSeq;
            c.wantPlay = true;
            retryPageSeq = ++globalAudibleSeq;
            activeAudibleKey = c.key;
          }
          var retryStale = function () {
            return retryOp !== c.opSeq || currentGen() !== retryGen || controllers.get(c.key) !== c || c.suspended;
          };
          if (wasStored && brokenKey && brokenAssetId != null && brokenSha) {
            var csRetry = cacheFor(brokenPid);
            if (csRetry) {
              csRetry.getVerified({
                org: currentOrg(),
                principalId: brokenPid,
                convId: c.convId,
                messageId: brokenMid,
                assetId: brokenAssetId,
                sha256: brokenSha,
              }).then(function (fresh) {
                if (retryStale()) {
                  if (keepCsp && controllers.get(c.key) === c && c.cspSeq === bindToken) clearCspListener(c);
                  return;
                }
                if (fresh && fresh.hit) {
                  bindBlobPlayback(c, fresh.record.blob, fresh.record.key, true, STATES.CACHED,
                    brokenAssetId, brokenSha, savedSeek, wasFromCache, { retryCount: retryCount + 1 });
                  if (savedWantPlay && canAutoPlayIntent(c, true, retryIntentSeq, retryPageSeq)) {
                    attemptAutoPlay(c, savedSeek, retryIntentSeq, retryPageSeq);
                  }
                  return;
                }
                if (savedWantPlay && c.playIntentSeq === retryIntentSeq) clearPlayIntent(c);
                c.playbackRetryable = true;
                c.lastErrorCode = errCode;
                setState(c, STATES.UNSUPPORTED_FORMAT, formatAudioErrorDetail(mediaErr));
                if (keepCsp) scheduleCspCleanup(c, bindToken);
              }, function () {
                if (retryStale()) {
                  if (keepCsp && controllers.get(c.key) === c && c.cspSeq === bindToken) clearCspListener(c);
                  return;
                }
                if (savedWantPlay && c.playIntentSeq === retryIntentSeq) clearPlayIntent(c);
                c.playbackRetryable = true;
                c.lastErrorCode = errCode;
                setState(c, STATES.UNSUPPORTED_FORMAT, formatAudioErrorDetail(mediaErr));
                if (keepCsp) scheduleCspCleanup(c, bindToken);
              });
              return;
            }
          }
          if (fallbackBlob) {
            bindBlobPlayback(c, fallbackBlob, null, false, savedNextState || STATES.STORAGE_UNAVAILABLE,
              brokenAssetId, brokenSha, savedSeek, false, { retryCount: retryCount + 1 });
            if (savedWantPlay && canAutoPlayIntent(c, true, retryIntentSeq, retryPageSeq)) {
              attemptAutoPlay(c, savedSeek, retryIntentSeq, retryPageSeq);
            }
            return;
          }
          if (savedWantPlay && c.playIntentSeq === retryIntentSeq) clearPlayIntent(c);
        }

        // After retry exhaustion (or unstored error): keep verified IDB cache intact and show diagnostic code + Retry.
        if (!wasStored && fallbackBlob) c.sessionBlob = fallbackBlob;
        c.playbackRetryable = true;
        c.lastErrorCode = errCode;
        setState(c, STATES.UNSUPPORTED_FORMAT, formatAudioErrorDetail(mediaErr));
        if (keepCsp) scheduleCspCleanup(c, bindToken);
      };
      c.audio.addEventListener('error', c.onAudioError);
      c.audio.src = c.blobUrl;
      setState(c, nextState || (stored ? STATES.CACHED : STATES.READY));
    }

    function attemptAutoPlay(c, seekSec, expectedIntentSeq, expectedPageSeq) {
      if (typeof seekSec === 'number' && Number.isFinite(seekSec) && seekSec >= 0) {
        applySeekOrDefer(c, seekSec);
      }
      var intentSeq = expectedIntentSeq;
      var pageSeq = expectedPageSeq;
      if (intentSeq == null) {
        intentSeq = ++c.playIntentSeq;
        c.wantPlay = true;
        pageSeq = ++globalAudibleSeq;
        activeAudibleKey = c.key;
        pauseOthers(c.key);
      } else if (!canAutoPlayIntent(c, true, intentSeq, pageSeq)) {
        return;
      }
      var op0 = c.opSeq;
      var p;
      try { p = c.audio.play(); } catch (_e) { p = Promise.reject(_e); }
      if (p && typeof p.then === 'function') {
        p.then(function () {
          if (controllers.get(c.key) !== c || c.opSeq !== op0 || !c.blobUrl) return;
          if (!canAutoPlayIntent(c, true, intentSeq, pageSeq)) {
            if (!c.wantPlay || activeAudibleKey !== c.key) {
              try { c.audio.pause(); } catch (_e) { /* ignored */ }
              c.playing = false;
              updatePlayBtn(c);
              emitState(c);
            }
            return;
          }
          c.playBlocked = false;
          c.playing = true;
          updatePlayBtn(c);
          emitState(c);
        }, function () {
          if (controllers.get(c.key) !== c || c.opSeq !== op0 || !c.blobUrl) return;
          if (!canAutoPlayIntent(c, true, intentSeq, pageSeq)) return;
          c.playBlocked = true;
          c.playing = false;
          renderStrip(c);
          emitState(c);
        });
      }
    }

    function togglePlay(c) {
      if (controllers.get(c.key) !== c) return;
      if (!c.blobUrl) {
        if (isTransferActive(c) && c.wantPlay) pauseController(c);
        else startTransfer(c, true);
        return;
      }
      if (c.audio.paused) attemptAutoPlay(c);
      else pauseController(c);
    }

    function seekController(c, seconds) {
      if (controllers.get(c.key) !== c) return;
      var target = Number(seconds);
      if (!Number.isFinite(target) || target < 0) return;
      applySeekOrDefer(c, target);
      emitState(c);
    }

    function hasAttachment(asset) {
      return !!asset && Number.isSafeInteger(asset.attachment_id) && asset.attachment_id > 0;
    }
    function senderUnavailable(asset) {
      return !!asset && asset.source_online === false && !hasAttachment(asset);
    }

    function cancelTransfer(c) {
      if (controllers.get(c.key) !== c) return;
      c.opSeq++;
      clearPlayIntent(c);
      disposeTransfer(c, 'cancelled', true);
      if (senderUnavailable(c.asset)) setState(c, STATES.SENDER_UNAVAILABLE);
      else setState(c, STATES.UNCACHED);
    }

    async function fetchAssetsMeta(c) {
      return host.api('GET', '/api/v1/messages/' + c.mid + '/widget/audio/assets');
    }

    async function revalidateAndLoad(c, assetId) {
      var id = Number(assetId);
      var pid = currentPid();
      var gen = currentGen();
      var myPresent = ++c.presentSeq;
      var startOp = c.opSeq;
      var cs = cacheFor(pid);
      var org = currentOrg();
      var preStale = function () {
        return myPresent !== c.presentSeq || c.opSeq !== startOp || currentGen() !== gen || controllers.get(c.key) !== c || c.suspended;
      };
      var failRes = function (code) { return { ok: false, code: code, state: snapshot(c), presentSeq: myPresent }; };
      var okRes = function () { return { ok: true, code: null, state: snapshot(c), presentSeq: myPresent }; };

      var meta;
      try {
        meta = await fetchAssetsMeta(c);
      } catch (err) {
        if (preStale()) return failRes('superseded');
        var st = errStatus(err);
        if (st === 403 || st === 404) {
          var denyOp = ++c.opSeq;
          var denyStale = function () { return myPresent !== c.presentSeq || denyOp !== c.opSeq || currentGen() !== gen || controllers.get(c.key) !== c || c.suspended; };
          await disposeTransfer(c, 'denied', true);
          clearPlayIntent(c);
          releaseMedia(c);
          if (cs) await cs.deleteForWidget(c.mid);
          if (denyStale()) return failRes('superseded');
          clearAssetMeta(c);
          setState(c, STATES.ACCESS_DENIED);
          return failRes('access_denied');
        }
        // Offline / transient failure: keep unchanged active transfer or loaded media alive; otherwise serve offline cache.
        if ((c.blobUrl && c.loadedAssetId === id) || (isTransferActive(c) && c.transferAssetId === id)) {
          return okRes();
        }
        var offOp = ++c.opSeq;
        var offStale = function () { return myPresent !== c.presentSeq || offOp !== c.opSeq || currentGen() !== gen || controllers.get(c.key) !== c || c.suspended; };
        await disposeTransfer(c, 'replaced', true);
        if (offStale()) return failRes('superseded');
        c.pid = pid;
        c.acctGen = gen;
        c.assetId = id;
        if (cs) {
          var off = await cs.getOfflineForAsset(c.mid, id);
          if (offStale()) return failRes('superseded');
          if (off.hit) {
            c.asset = {
              id: off.record.assetId,
              sha256: off.record.sha256,
              size: off.record.size,
              mime: off.record.mime,
              codec: off.record.codec,
              duration_ms: off.record.durationMs,
              title: off.record.title,
              source_online: false,
            };
            bindBlobPlayback(c, off.record.blob, off.record.key, true, STATES.CACHED, off.record.assetId, off.record.sha256, undefined, true);
            return okRes();
          }
        }
        clearPlayIntent(c);
        releaseMedia(c);
        setState(c, STATES.DIRECT_FAILED);
        return failRes('direct_failed');
      }

      if (preStale()) return failRes('superseded');
      var nextIce = sanitizeIceServers(meta && meta.ice_servers);
      var nextAllowGuest = !!(meta && meta.allow_guest_audio);
      var nextCanTransfer = meta && meta.can_transfer !== undefined ? !!meta.can_transfer : true;
      var guestViewer = typeof host.isGuest === 'function' ? !!host.isGuest() : false;
      var list = Array.isArray(meta && meta.assets) ? meta.assets : [];
      var found = null;
      for (var i = 0; i < list.length; i++) {
        if (Number(list[i].id) === id) { found = list[i]; break; }
      }
      var nextRelayAvail = !!(found && found.relay_fallback_available !== undefined
        ? found.relay_fallback_available
        : (meta && meta.relay_fallback_available));
      if (!found || (guestViewer && !nextAllowGuest)) {
        var blockOp = ++c.opSeq;
        var blockStale = function () { return myPresent !== c.presentSeq || blockOp !== c.opSeq || currentGen() !== gen || controllers.get(c.key) !== c || c.suspended; };
        c.iceServers = nextIce;
        c.allowGuestAudio = nextAllowGuest;
        c.canTransfer = nextCanTransfer;
        c.relayFallbackAvailable = false;
        await disposeTransfer(c, 'denied', true);
        clearPlayIntent(c);
        releaseMedia(c);
        if (cs) {
          if (guestViewer && !nextAllowGuest) await cs.deleteForWidget(c.mid);
          else await cs.deleteForAsset(c.mid, id, null);
        }
        if (blockStale()) return failRes('superseded');
        clearAssetMeta(c);
        setState(c, STATES.ACCESS_DENIED);
        return failRes('access_denied');
      }

      var foundSha = String(found.sha256 || '').toLowerCase();
      if (found.mime !== 'audio/mp4' || found.codec !== 'mp4a.40.2' ||
          Number(found.size) < 1 || Number(found.size) > MAX_AUDIO_BYTES || !canPlayAacLc()) {
        var badOp = ++c.opSeq;
        var badStale = function () { return myPresent !== c.presentSeq || badOp !== c.opSeq || currentGen() !== gen || controllers.get(c.key) !== c || c.suspended; };
        await disposeTransfer(c, 'failed', true);
        if (badStale()) return failRes('superseded');
        clearPlayIntent(c);
        releaseMedia(c);
        c.pid = pid;
        c.acctGen = gen;
        c.assetId = id;
        c.iceServers = nextIce;
        c.allowGuestAudio = nextAllowGuest;
        c.canTransfer = nextCanTransfer;
        c.relayFallbackAvailable = nextRelayAvail;
        c.asset = found;
        c.total = Number(found.size) || 0;
        setState(c, STATES.UNSUPPORTED_FORMAT);
        return failRes('unsupported_format');
      }

      // Idempotent repeat present(): keep active transfer on the same (assetId, sha256) untouched.
      if (isTransferActive(c) && c.transferAssetId === id && (!c.transferSha256 || c.transferSha256 === foundSha) && nextCanTransfer) {
        c.iceServers = nextIce;
        c.allowGuestAudio = nextAllowGuest;
        c.canTransfer = nextCanTransfer;
        c.relayFallbackAvailable = nextRelayAvail;
        c.asset = found;
        c.total = Number(found.size) || 0;
        return okRes();
      }

      // Idempotent repeat present(): keep cached or session-only loaded media for the same (assetId, sha256) untouched.
      if (c.blobUrl && c.loadedAssetId === id && c.loadedSha256 === foundSha) {
        c.iceServers = nextIce;
        c.allowGuestAudio = nextAllowGuest;
        c.canTransfer = nextCanTransfer;
        c.relayFallbackAvailable = nextRelayAvail;
        c.assetId = id;
        c.asset = found;
        c.total = Number(found.size) || 0;
        return okRes();
      }

      // Genuine replacement or fresh load: dispose any superseded PC/DC/timers/staging first.
      var myOp = ++c.opSeq;
      var stale = function () { return myPresent !== c.presentSeq || myOp !== c.opSeq || currentGen() !== gen || controllers.get(c.key) !== c || c.suspended; };
      await disposeTransfer(c, 'replaced', true);
      if (stale()) return failRes('superseded');

      c.pid = pid;
      c.acctGen = gen;
      c.assetId = id;
      c.iceServers = nextIce;
      c.allowGuestAudio = nextAllowGuest;
      c.canTransfer = nextCanTransfer;
      c.relayFallbackAvailable = nextRelayAvail;
      c.asset = found;
      c.total = Number(found.size) || 0;

      if (cs) {
        await cs.deleteForAsset(c.mid, id, found.sha256);
        var cached = await cs.getVerified({
          org: org,
          principalId: pid,
          convId: c.convId,
          messageId: c.mid,
          assetId: id,
          sha256: found.sha256,
        });
        if (stale()) return failRes('superseded');
        if (cached.hit) {
          bindBlobPlayback(c, cached.record.blob, cached.record.key, true, STATES.CACHED, id, found.sha256, undefined, true);
          return okRes();
        }
      }

      releaseMedia(c);
      if (!c.canTransfer) {
        clearPlayIntent(c);
        clearAssetMeta(c);
        setState(c, STATES.ACCESS_DENIED);
        return failRes('access_denied');
      }
      if (senderUnavailable(found)) {
        clearPlayIntent(c);
        setState(c, STATES.SENDER_UNAVAILABLE);
        return failRes('sender_unavailable');
      }
      setState(c, STATES.UNCACHED);
      return okRes();
    }

    async function waitIceComplete(pc, deadlineMs, signal, minFloorMs) {
      if (pc.iceGatheringState === 'complete') return;
      await new Promise(function (resolve, reject) {
        var floor = (typeof minFloorMs === 'number' && minFloorMs > 0) ? minFloorMs : 250;
        var left = Math.max(floor, deadlineMs - Date.now());
        var done = false;
        var t = setTimeout(finish, left);
        function cleanup() {
          clearTimeout(t);
          pc.removeEventListener('icegatheringstatechange', onState);
          pc.removeEventListener('icecandidate', onCand);
          if (signal) signal.removeEventListener('abort', onAbort);
        }
        function finish() {
          if (done) return;
          done = true;
          cleanup();
          resolve();
        }
        function onState() {
          if (pc.iceGatheringState === 'complete') finish();
        }
        function onCand(ev) {
          if (!ev || !ev.candidate) finish();
        }
        function onAbort() {
          if (done) return;
          done = true;
          cleanup();
          reject(new Error('Aborted'));
        }
        pc.addEventListener('icegatheringstatechange', onState);
        pc.addEventListener('icecandidate', onCand);
        if (signal) signal.addEventListener('abort', onAbort, { once: true });
      });
    }

    async function verifyLivePair(pc, attempts, shouldStop, signal, mode, allowedRelayIps) {
      var tries = attempts || 1;
      var last = { ok: false, reason: 'No selected candidate pair' };
      var isRelay = mode === 'relay_fallback';
      for (var i = 0; i < tries; i++) {
        if (shouldStop && shouldStop()) return { ok: false, reason: 'Aborted' };
        var stats = await pc.getStats();
        if (shouldStop && shouldStop()) return { ok: false, reason: 'Aborted' };
        last = isRelay ? inspectRelayStats(stats, allowedRelayIps) : inspectDirectStats(stats);
        if (last.ok) return last;
        if (!isRelay && (last.localType === 'relay' || last.remoteType === 'relay')) return last;
        if (isRelay && last.remoteType === 'relay') return last;
        if (i + 1 < tries) await sleep(50, signal);
      }
      return last;
    }

    function isDtlsFailure(pc, iceConnected) {
      if (iceConnected) return true;
      var ics = pc && pc.iceConnectionState;
      if (ics === 'connected' || ics === 'completed') return true;
      var dtlsT = pc && pc.sctp && pc.sctp.transport;
      if (dtlsT && dtlsT.state === 'failed') return true;
      var iceT = dtlsT && dtlsT.iceTransport;
      if (iceT && (iceT.state === 'connected' || iceT.state === 'completed')) return true;
      return false;
    }

    async function retryPlayback(c, seekSec, expectedIntentSeq, expectedPageSeq) {
      if (controllers.get(c.key) !== c || c.suspended || !cardConnected(c)) return snapshot(c);
      var initialSeek = (typeof seekSec === 'number' && Number.isFinite(seekSec) && seekSec >= 0) ? seekSec : undefined;
      var savedSessionBlob = c.sessionBlob;
      var targetAssetId = c.assetId;
      var targetSha = (c.asset && c.asset.sha256) ? String(c.asset.sha256).toLowerCase() : null;
      var pid = currentPid();
      var gen = currentGen();
      var cs = cacheFor(pid);
      var myOp = ++c.opSeq;
      clearCspListener(c);
      var retryIntentSeq = expectedIntentSeq;
      var retryPageSeq = expectedPageSeq;
      if (retryIntentSeq == null) {
        retryIntentSeq = ++c.playIntentSeq;
        c.wantPlay = true;
        retryPageSeq = ++globalAudibleSeq;
        activeAudibleKey = c.key;
        pauseOthers(c.key);
      }
      var stale = function () {
        return myOp !== c.opSeq || currentGen() !== gen || controllers.get(c.key) !== c || c.suspended || !cardConnected(c);
      };
      if (cs && targetAssetId != null && targetSha) {
        try {
          var cached = await cs.getVerified({
            org: currentOrg(),
            principalId: pid,
            convId: c.convId,
            messageId: c.mid,
            assetId: targetAssetId,
            sha256: targetSha,
          });
          if (stale()) return snapshot(c);
          if (cached && cached.hit) {
            bindBlobPlayback(c, cached.record.blob, cached.record.key, true, STATES.CACHED,
              targetAssetId, targetSha, initialSeek, false, { retryCount: 0 });
            if (canAutoPlayIntent(c, true, retryIntentSeq, retryPageSeq)) {
              attemptAutoPlay(c, initialSeek, retryIntentSeq, retryPageSeq);
            }
            return snapshot(c);
          }
        } catch (_e) { /* fall through to session blob or fresh transfer */ }
      }
      if (stale()) return snapshot(c);
      var stillWant = canAutoPlayIntent(c, true, retryIntentSeq, retryPageSeq);
      if (savedSessionBlob) {
        bindBlobPlayback(c, savedSessionBlob, null, false, STATES.STORAGE_UNAVAILABLE,
          targetAssetId, targetSha, initialSeek, false, { retryCount: 0 });
        if (stillWant) attemptAutoPlay(c, initialSeek, retryIntentSeq, retryPageSeq);
        return snapshot(c);
      }
      return startTransfer(c, stillWant, initialSeek);
    }

    async function retry(c) {
      if (controllers.get(c.key) !== c) return snapshot(c);
      disposeTransfer(c, 'retry', false);
      await startTransfer(c, true);
    }

    // Only the trusted host sees the attachment ID. Require the registered bytes
    // and the same server-side binding again before publishing anything locally.
    async function readRecording(c, asset, ctl, stale) {
      var timer;
      function arm() {
        clearTimeout(timer);
        timer = setTimeout(function () { ctl.abort(); }, STALL_TIMEOUT_MS);
      }
      arm();
      try {
        var res = await root.fetch('/api/v1/attachments/' + asset.attachment_id, {
          credentials: 'same-origin', mode: 'same-origin', redirect: 'error', cache: 'no-store', signal: ctl.signal,
        });
        if (stale() || res.status !== 200 || (res.headers.get('Content-Type') || '').split(';')[0] !== asset.mime ||
            !res.body || (res.headers.has('Content-Length') && Number(res.headers.get('Content-Length')) !== asset.size)) return null;
        var buf = new Uint8Array(asset.size), hash = createSha256(), reader = res.body.getReader();
        var offset = 0, last = 0;
        setState(c, STATES.TRANSFERRING);
        while (true) {
          var part = await reader.read();
          if (stale()) return null;
          if (part.done) break;
          var bytes = part.value;
          if (!bytes.byteLength || offset + bytes.byteLength > buf.length) return null;
          arm();
          buf.set(bytes, offset);
          hash.update(bytes);
          offset += bytes.byteLength;
          if (offset === buf.length || offset - last >= 256 * 1024) {
            c.received = last = offset;
            updateProgressDom(c);
            emitState(c);
          }
        }
        clearTimeout(timer);
        setState(c, STATES.VERIFYING);
        if (offset !== asset.size || hash.digestHex() !== asset.sha256) return null;
        var mp4 = validateMp4Bytes(buf, { maxBytes: MAX_AUDIO_BYTES });
        if (!mp4.ok) return null;
        var fresh = await fetchAssetsMeta(c);
        if (stale() || !fresh.can_transfer || !fresh.assets.some(function (a) {
          return a.id === asset.id && a.attachment_id === asset.attachment_id && a.sha256 === asset.sha256 &&
            a.size === asset.size && a.mime === asset.mime && a.codec === asset.codec;
        })) return null;
        return { bytes: buf.buffer, durationMs: mp4.durationMs };
      } finally {
        clearTimeout(timer);
        ctl.abort();
        if (c.abortCtl === ctl) c.abortCtl = null;
      }
    }

    async function startTransfer(c, autoPlay, seekSec) {
      if (controllers.get(c.key) !== c || c.suspended || !cardConnected(c)) return snapshot(c);
      var initialSeek = (typeof seekSec === 'number' && Number.isFinite(seekSec) && seekSec >= 0) ? seekSec : null;
      var pid = currentPid();
      var gen = currentGen();
      var fromAttachment = hasAttachment(c.asset);

      if (c.blobUrl) {
        if (autoPlay) attemptAutoPlay(c, initialSeek);
        else if (initialSeek !== null) applySeekOrDefer(c, initialSeek);
        return snapshot(c);
      }
      if (!c.assetId) return snapshot(c);

      disposeTransfer(c, 'restart', true);
      var myOp = ++c.opSeq;
      var abortCtl = null;
      var startIntentSeq = 0;
      var startPageSeq = 0;
      if (autoPlay) {
        startIntentSeq = ++c.playIntentSeq;
        c.wantPlay = true;
        startPageSeq = ++globalAudibleSeq;
        activeAudibleKey = c.key;
        pauseOthers(c.key);
        c.transferAutoPlay = { intentSeq: startIntentSeq, pageSeq: startPageSeq };
      } else {
        c.transferAutoPlay = null;
      }
      c.transferOp = myOp;
      c.transferAssetId = c.assetId;
      c.transferSha256 = (c.asset && c.asset.sha256) ? String(c.asset.sha256).toLowerCase() : null;
      c.pendingTransferSeek = initialSeek;
      var stale = function () {
        return myOp !== c.opSeq || currentGen() !== gen || controllers.get(c.key) !== c ||
          c.suspended || !cardConnected(c) || !!(abortCtl && abortCtl.signal.aborted);
      };
      function tryAutoPlayFromTransfer(seekAt) {
        var ap = c.transferAutoPlay;
        c.transferAutoPlay = null;
        if (ap && canAutoPlayIntent(c, true, ap.intentSeq, ap.pageSeq)) {
          attemptAutoPlay(c, seekAt, ap.intentSeq, ap.pageSeq);
        }
      }
      async function saveRecording(bytes, durationMs, cancelled) {
        if (!cs) return { stored: false };
        return cs.commitVerified({
          meta: {
            org: currentOrg(),
            principalId: pid,
            convId: c.convId,
            messageId: c.mid,
            assetId: c.assetId,
            sha256: found.sha256,
            title: found.title || 'Audio recording',
            mime: 'audio/mp4',
            codec: 'mp4a.40.2',
            durationMs: durationMs || Number(found.duration_ms) || 0,
          },
          bytes: bytes,
          transferId: c.transferId,
          activeKeys: activeCacheKeys(),
          isStale: cancelled,
        });
      }
      function clearActiveTransferMeta() {
        if (c.transferOp === myOp) {
          c.transferOp = 0;
          c.transferAssetId = null;
          c.transferSha256 = null;
          c.pendingTransferSeek = null;
        }
      }

      // Revalidate fresh authorization, asset commitment, and STUN-only ICE config before connecting.
      c.transport = fromAttachment ? 'attachment' : 'direct';
      c.lastAttemptMode = c.transport;
      setState(c, STATES.CONNECTING);
      c.received = 0;
      var cs = cacheFor(pid);
      var meta;
      try { meta = await fetchAssetsMeta(c); }
      catch (err) {
        if (stale()) return snapshot(c);
        var s = errStatus(err);
        if (s === 403 || s === 404) {
          clearPlayIntent(c);
          clearActiveTransferMeta();
          if (cs) await cs.deleteForWidget(c.mid);
          if (stale()) return snapshot(c);
          clearAssetMeta(c);
          setState(c, STATES.ACCESS_DENIED);
        } else {
          if (cs) {
            var off = await cs.getOfflineForAsset(c.mid, c.assetId);
            if (stale()) return snapshot(c);
            if (off.hit) {
              clearActiveTransferMeta();
              c.transport = null;
              c.asset = {
                id: off.record.assetId,
                sha256: off.record.sha256,
                size: off.record.size,
                mime: off.record.mime,
                codec: off.record.codec,
                duration_ms: off.record.durationMs,
                title: off.record.title,
                source_online: false,
              };
              bindBlobPlayback(c, off.record.blob, off.record.key, true, STATES.CACHED, off.record.assetId, off.record.sha256, initialSeek, true);
              tryAutoPlayFromTransfer(initialSeek);
              return snapshot(c);
            }
          }
          clearPlayIntent(c);
          clearActiveTransferMeta();
          setState(c, STATES.DIRECT_FAILED);
        }
        return snapshot(c);
      }
      if (stale()) return snapshot(c);

      c.iceServers = sanitizeIceServers(meta && meta.ice_servers);
      c.allowGuestAudio = !!(meta && meta.allow_guest_audio);
      c.canTransfer = meta && meta.can_transfer !== undefined ? !!meta.can_transfer : true;
      var guestViewer2 = typeof host.isGuest === 'function' ? !!host.isGuest() : false;
      var found = null;
      var assets = Array.isArray(meta && meta.assets) ? meta.assets : [];
      for (var i = 0; i < assets.length; i++) {
        if (Number(assets[i].id) === c.assetId) { found = assets[i]; break; }
      }
      c.relayFallbackAvailable = !!(found && found.relay_fallback_available !== undefined
        ? found.relay_fallback_available
        : (meta && meta.relay_fallback_available));
      if (!found || (guestViewer2 && !c.allowGuestAudio)) {
        clearPlayIntent(c);
        clearActiveTransferMeta();
        if (cs) {
          if (guestViewer2 && !c.allowGuestAudio) await cs.deleteForWidget(c.mid);
          else await cs.deleteForAsset(c.mid, c.assetId, null);
        }
        if (stale()) return snapshot(c);
        clearAssetMeta(c);
        setState(c, STATES.ACCESS_DENIED);
        return snapshot(c);
      }
      c.asset = found;
      c.total = Number(found.size) || 0;
      c.transferSha256 = String(found.sha256 || '').toLowerCase();
      if (found.mime !== 'audio/mp4' || found.codec !== 'mp4a.40.2' ||
          Number(found.size) < 1 || Number(found.size) > MAX_AUDIO_BYTES || !canPlayAacLc()) {
        clearPlayIntent(c);
        clearActiveTransferMeta();
        setState(c, STATES.UNSUPPORTED_FORMAT);
        return snapshot(c);
      }

      // Check cache hit again before opening any RTCPeerConnection.
      if (cs) {
        var hit = await cs.getVerified({
          org: currentOrg(),
          principalId: pid,
          convId: c.convId,
          messageId: c.mid,
          assetId: c.assetId,
          sha256: found.sha256,
        });
        if (stale()) return snapshot(c);
        if (hit.hit) {
          clearActiveTransferMeta();
          c.transport = null;
          bindBlobPlayback(c, hit.record.blob, hit.record.key, true, STATES.CACHED, found.id, found.sha256, initialSeek, true);
          tryAutoPlayFromTransfer(initialSeek);
          return snapshot(c);
        }
      }

      if (!c.canTransfer) {
        clearPlayIntent(c);
        clearActiveTransferMeta();
        clearAssetMeta(c);
        setState(c, STATES.ACCESS_DENIED);
        return snapshot(c);
      }
      if (hasAttachment(found) || fromAttachment) {
        c.transport = c.lastAttemptMode = 'attachment';
        var recording = null;
        // A failed hosted download must never silently start a peer connection.
        if (hasAttachment(found) && !guestViewer2) {
          c.abortCtl = new AbortController();
          try { recording = await readRecording(c, found, c.abortCtl, stale); }
          catch (_e) { /* aborted, offline or no longer accessible */ }
        }
        if (stale()) return snapshot(c);
        if (!recording) {
          clearPlayIntent(c);
          clearActiveTransferMeta();
          setState(c, STATES.DIRECT_FAILED, 'Could not load recording');
          return snapshot(c);
        }
        var saved = await saveRecording(recording.bytes, recording.durationMs, stale);
        if (stale() || saved.cancelled) return snapshot(c);
        var at = c.pendingTransferSeek !== null ? c.pendingTransferSeek : initialSeek;
        clearActiveTransferMeta();
        bindBlobPlayback(c, new Blob([recording.bytes], { type: found.mime }), saved.key || null, !!saved.stored,
          saved.stored ? STATES.CACHED : STATES.STORAGE_UNAVAILABLE, found.id, found.sha256, at, false);
        tryAutoPlayFromTransfer(at);
        return snapshot(c);
      }
      markNoticeSeen(pid);
      if (found.source_online === false) {
        clearPlayIntent(c);
        clearActiveTransferMeta();
        setState(c, STATES.SENDER_UNAVAILABLE);
        return snapshot(c);
      }

      if (typeof root.RTCPeerConnection !== 'function') {
        clearPlayIntent(c);
        clearActiveTransferMeta();
        setState(c, STATES.DIRECT_FAILED);
        return snapshot(c);
      }

      abortCtl = new AbortController();
      c.abortCtl = abortCtl;

      var setupTimeoutMs = (typeof host.setupTimeoutMs === 'number' && host.setupTimeoutMs > 0)
        ? host.setupTimeoutMs : SETUP_TIMEOUT_MS;
      var directGatherTimeoutMs = (typeof host.directGatherTimeoutMs === 'number' && host.directGatherTimeoutMs > 0)
        ? host.directGatherTimeoutMs : DIRECT_GATHER_TIMEOUT_MS;
      var directConnectTimeoutMs = (typeof host.directConnectTimeoutMs === 'number' && host.directConnectTimeoutMs > 0)
        ? host.directConnectTimeoutMs : DIRECT_CONNECT_TIMEOUT_MS;

      async function runAttempt(opts) {
        var attemptMode = opts.mode; // 'direct' | 'relay_fallback'
        var isRelay = attemptMode === 'relay_fallback';
        var allowFallback = !isRelay && !!opts.allowFallback;
        var allowedRelayIps = isRelay ? (opts.allowedRelayIps || []) : null;
        var relayPortMin = isRelay ? opts.relayPortMin : 61000;
        var relayPortMax = isRelay ? opts.relayPortMax : 61031;

        c.transport = isRelay ? 'relay' : 'direct';
        c.lastAttemptMode = attemptMode;
        c.received = 0;

        var setupDeadline = Date.now() + setupTimeoutMs;
        var pc = null;
        var dc = null;
        var dtlsT = null;
        var onDtlsState = null;
        var machine = null;
        var chunks = [];
        var stagingFailed = false;
        var completed = false;
        var reportedFail = false;
        var answerApplied = false;
        var iceConnected = false;
        var dtlsFailed = false;
        var dcOpened = false;
        var candDiag = { local: { host: 0, srflx: 0 }, remote: { host: 0, srflx: 0 } };
        var msgChain = Promise.resolve();
        var resolveAttempt = null;
        var attemptPromise = new Promise(function (resolve) { resolveAttempt = resolve; });
        var fallbackTrigger = null;

        function onAbortAttempt() {
          settleAttempt({ fallback: false });
        }
        if (abortCtl && abortCtl.signal) {
          abortCtl.signal.addEventListener('abort', onAbortAttempt, { once: true });
        }

        function settleAttempt(res) {
          if (abortCtl && abortCtl.signal) {
            try { abortCtl.signal.removeEventListener('abort', onAbortAttempt); } catch (_e) { /* ignored */ }
          }
          if (resolveAttempt) {
            var fn = resolveAttempt;
            resolveAttempt = null;
            fn(res || { fallback: false });
          }
        }

        function cleanupAttemptPeersOnly() {
          clearTimers(c);
          if (dtlsT && onDtlsState && typeof dtlsT.removeEventListener === 'function') {
            try { dtlsT.removeEventListener('statechange', onDtlsState); } catch (_e) { /* ignored */ }
          }
          dtlsT = null;
          onDtlsState = null;
          if (dc) {
            try { dc.onmessage = null; dc.onopen = null; dc.onclose = null; dc.onerror = null; dc.close(); } catch (_e) { /* ignored */ }
            if (c.dc === dc) c.dc = null;
            dc = null;
          }
          if (pc) {
            try {
              pc.ondatachannel = null;
              pc.onconnectionstatechange = null;
              pc.oniceconnectionstatechange = null;
              pc.close();
            } catch (_e) { /* ignored */ }
            if (c.pc === pc) c.pc = null;
            pc = null;
          }
          var oldTid = c.transferId;
          c.transferId = null;
          if (oldTid && cs) {
            cs.clearStage(oldTid).catch(function () {});
          }
        }

        var peerDead = function () {
          return stale() || reportedFail || completed || c.pc !== pc || c.dc !== dc ||
            !pc || pc.connectionState === 'closed' || pc.signalingState === 'closed' ||
            !dc || dc.readyState !== 'open';
        };

        function formatDiag(detailText) {
          var loc = candDiag.local;
          var rem = candDiag.remote;
          var locPart = 'local host=' + loc.host + ' srflx=' + loc.srflx + (loc.relay ? ' relay=' + loc.relay : '');
          var remPart = 'remote host=' + rem.host + ' srflx=' + rem.srflx + (rem.relay ? ' relay=' + rem.relay : '');
          var diag = locPart + ', ' + remPart;
          return { text: (detailText ? detailText + ' ' : '') + '[' + diag + ']', diag: diag };
        }

        function failAttempt(nextState, outcome, reasonText, signalReason) {
          if (reportedFail || completed || stale()) {
            settleAttempt(fallbackTrigger || { fallback: false });
            return;
          }
          var effReason = signalReason || outcome || 'failed';
          // Automatic viewer-only 1-leg relay fallback triggers ONLY for eligible ICE failures
          // after direct signaling succeeded (answerApplied) and before DataChannel open.
          if (allowFallback && !dcOpened && answerApplied && !dtlsFailed &&
              RELAY_ELIGIBLE_REASONS[effReason] && c.sessionId) {
            reportedFail = true;
            chunks = [];
            if (machine) machine.cancel(reasonText || effReason);
            var directSid = c.sessionId;
            c.sessionId = null;
            cleanupAttemptPeersOnly();
            fallbackTrigger = {
              fallback: true,
              reason: effReason,
              directSid: directSid,
              detail: formatDiag(reasonText || effReason).text,
            };
            settleAttempt(fallbackTrigger);
            return;
          }

          reportedFail = true;
          clearPlayIntent(c);
          chunks = [];
          if (machine) machine.cancel(reasonText || effReason);
          if (dtlsT && onDtlsState && typeof dtlsT.removeEventListener === 'function') {
            try { dtlsT.removeEventListener('statechange', onDtlsState); } catch (_e) { /* ignored */ }
          }
          dtlsT = null;
          onDtlsState = null;
          disposeTransfer(c, normOutcome(outcome || 'failed'), true, effReason);
          if (nextState === STATES.ACCESS_DENIED) clearAssetMeta(c);
          var detail = reasonText || '';
          if ((nextState || STATES.DIRECT_FAILED) === STATES.DIRECT_FAILED) {
            var fd = formatDiag(detail);
            detail = fd.text;
            if (typeof console !== 'undefined' && typeof console.debug === 'function') {
              try { console.debug('[lyra-audio]', effReason, fd.diag); } catch (_e) { /* ignored */ }
            }
          }
          setState(c, nextState || STATES.DIRECT_FAILED, detail);
          settleAttempt({ fallback: false });
        }

        function armStall() {
          if (c.stallTimer) clearTimeout(c.stallTimer);
          c.stallTimer = setTimeout(function () {
            failAttempt(STATES.DIRECT_FAILED, 'stall_timeout', 'Transfer stalled', 'stall_timeout');
          }, STALL_TIMEOUT_MS);
        }

        c.setupTimer = setTimeout(function () {
          if (dtlsFailed || isDtlsFailure(pc, iceConnected)) {
            failAttempt(STATES.DIRECT_FAILED, 'dtls_failed', 'DTLS handshake failed', 'dtls_failed');
          } else {
            failAttempt(STATES.DIRECT_FAILED, 'setup_timeout', 'Connection timed out', 'setup_timeout');
          }
        }, setupTimeoutMs);

        try {
          var pcConfig = isRelay
            ? { iceServers: sanitizeRelayIceServers(opts.iceServers), iceTransportPolicy: 'relay' }
            : { iceServers: sanitizeIceServers(opts.iceServers), iceTransportPolicy: 'all' };
          pc = new root.RTCPeerConnection(pcConfig);
          c.pc = pc;
          pc.ondatachannel = function (ev) {
            if (ev && ev.channel) {
              try { ev.channel.binaryType = 'arraybuffer'; } catch (_e) { /* ignored */ }
              try { ev.channel.close(); } catch (_e) { /* ignored */ }
            }
            failAttempt(STATES.DIRECT_FAILED, 'unexpected_channel', 'Unexpected DataChannel', 'unexpected_channel');
          };
          pc.oniceconnectionstatechange = function () {
            if (stale() || completed || reportedFail || c.pc !== pc) return;
            var ics = pc.iceConnectionState;
            if (ics === 'connected' || ics === 'completed') {
              iceConnected = true;
              return;
            }
            if (ics === 'failed') {
              if (dtlsFailed || isDtlsFailure(pc, iceConnected)) {
                failAttempt(STATES.DIRECT_FAILED, 'dtls_failed', 'DTLS handshake failed', 'dtls_failed');
              } else if (!dcOpened && answerApplied) {
                failAttempt(STATES.DIRECT_FAILED, 'ice_failed', 'Direct ICE failed', 'ice_failed');
              } else {
                failAttempt(STATES.DIRECT_FAILED, 'connection_failed', 'ICE connection failed', 'transfer_aborted');
              }
            }
          };
          pc.onconnectionstatechange = function () {
            if (stale() || completed || reportedFail || c.pc !== pc) return;
            var csState = pc.connectionState;
            if (csState === 'failed') {
              if (dtlsFailed || isDtlsFailure(pc, iceConnected)) {
                dtlsFailed = true;
                failAttempt(STATES.DIRECT_FAILED, 'dtls_failed', 'DTLS handshake failed', 'dtls_failed');
              } else if (!dcOpened && answerApplied && pc.iceConnectionState === 'failed') {
                failAttempt(STATES.DIRECT_FAILED, 'ice_failed', 'Direct ICE failed', 'ice_failed');
              } else {
                failAttempt(STATES.DIRECT_FAILED, 'connection_failed', 'Connection failed', 'transfer_aborted');
              }
            } else if (csState === 'closed') {
              if (!completed) failAttempt(STATES.DIRECT_FAILED, 'connection_failed', 'Connection closed', 'transfer_aborted');
            }
          };
          dc = pc.createDataChannel(CHANNEL_LABEL, { ordered: true });
          dc.binaryType = 'arraybuffer';
          c.dc = dc;

          var offer = await pc.createOffer();
          if (stale() || c.pc !== pc) { settleAttempt({ fallback: false }); return attemptPromise; }
          await pc.setLocalDescription(offer);
          if (stale() || c.pc !== pc) { settleAttempt({ fallback: false }); return attemptPromise; }
          var gatherBudget = isRelay ? 8000 : directGatherTimeoutMs;
          var gatherFloor = (!isRelay && typeof host.directGatherTimeoutMs === 'number' && host.directGatherTimeoutMs > 0 && host.directGatherTimeoutMs < 250)
            ? Math.max(20, host.directGatherTimeoutMs) : 250;
          await waitIceComplete(pc, Math.min(setupDeadline, Date.now() + gatherBudget), abortCtl.signal, gatherFloor);
          if (stale() || c.pc !== pc) { settleAttempt({ fallback: false }); return attemptPromise; }

          var rawOfferSdp = pc.localDescription && pc.localDescription.sdp || '';
          var offerSdp = sanitizeOfferSdp(rawOfferSdp, { mode: attemptMode });
          candDiag.local = countSdpCandidateTypes(offerSdp);
          var offerCheck = isRelay
            ? validateSdpForMode(offerSdp, {
                mode: 'relay_fallback',
                allowedRelayIps: allowedRelayIps,
                relayPortMin: relayPortMin,
                relayPortMax: relayPortMax,
              })
            : validateSdpForMode(offerSdp, { mode: 'direct' });
          if (!offerCheck.ok) {
            failAttempt(STATES.DIRECT_FAILED, 'bad_offer_sdp', offerCheck.reason, 'bad_offer_sdp');
            return attemptPromise;
          }

          var sessPayload = {
            asset_id: c.assetId,
            offer_sdp: offerSdp,
          };
          if (isRelay) {
            sessPayload.mode = 'relay_fallback';
            sessPayload.fallback_token = opts.fallbackToken;
          }
          var sess;
          try {
            sess = await host.api('POST', '/api/v1/messages/' + c.mid + '/widget/audio/sessions', sessPayload, abortCtl.signal);
          } catch (err) {
            if (stale()) { settleAttempt({ fallback: false }); return attemptPromise; }
            var st = errStatus(err);
            var ec = errCode(err);
            if (st === 409 && ec === 'source_offline') {
              failAttempt(STATES.SENDER_UNAVAILABLE, 'source_offline', 'Sender offline', 'source_offline');
            } else if (st === 403 || st === 404) {
              if (cs) await cs.deleteForWidget(c.mid);
              if (stale()) { settleAttempt({ fallback: false }); return attemptPromise; }
              failAttempt(STATES.ACCESS_DENIED, 'denied', 'Audio unavailable', 'denied');
            } else {
              failAttempt(STATES.DIRECT_FAILED, 'session_failed', 'Could not start session', 'session_failed');
            }
            return attemptPromise;
          }
          if (stale() || c.pc !== pc) { settleAttempt({ fallback: false }); return attemptPromise; }

          c.sessionId = sess.session_id;
          c.transferId = sess.transfer_id;
          if (cs && c.transferId) {
            cs.acquireTransferStage(c.transferId).catch(function () {});
          }

          machine = createReceiverMachine({
            expectedTransferId: sess.transfer_id,
            expectedAsset: {
              id: found.id,
              sha256: found.sha256,
              size: found.size,
              mime: found.mime,
              codec: found.codec,
            },
            onControl: function (raw) {
              if (dc && dc.readyState === 'open') dc.send(raw);
            },
            onStageBatch: function (idx, batchBytes) {
              if (stagingFailed || !cs || stale() || reportedFail || completed || !c.transferId) return Promise.resolve();
              return cs.putStageChunk(c.transferId, idx, batchBytes).catch(function () {
                stagingFailed = true;
              });
            },
            onProgress: function (recv, total) {
              if (stale() || reportedFail || completed) return;
              c.received = recv;
              c.total = total;
              armStall();
              updateProgressDom(c);
              emitState(c);
            },
          });

          dc.onopen = async function () {
            if (peerDead()) { settleAttempt({ fallback: false }); return; }
            dcOpened = true;
            if (c.setupTimer) { clearTimeout(c.setupTimer); c.setupTimer = 0; }
            if (c.directConnectTimer) { clearTimeout(c.directConnectTimer); c.directConnectTimer = 0; }
            var check;
            try { check = await verifyLivePair(pc, 10, peerDead, abortCtl.signal, attemptMode, allowedRelayIps); }
            catch (err) {
              if (!stale() && !reportedFail && !completed && c.pc === pc) {
                failAttempt(STATES.DIRECT_FAILED, 'exception', String(err && err.message || 'Pair verification error'), 'transfer_aborted');
              }
              settleAttempt({ fallback: false });
              return;
            }
            if (peerDead()) { settleAttempt({ fallback: false }); return; }
            if (!check.ok) {
              failAttempt(STATES.DIRECT_FAILED, 'relay_or_unknown_pair', check.reason, 'relay_or_unknown_pair');
              return;
            }
            var iceT = pc.sctp && pc.sctp.transport && pc.sctp.transport.iceTransport;
            if (iceT && typeof iceT.addEventListener === 'function') {
              iceT.addEventListener('selectedcandidatepairchange', function () {
                if (peerDead()) return;
                verifyLivePair(pc, 1, peerDead, abortCtl.signal, attemptMode, allowedRelayIps).then(function (r) {
                  if (peerDead()) return;
                  if (!r.ok) failAttempt(STATES.DIRECT_FAILED, 'pair_changed_non_direct', r.reason, 'pair_non_direct');
                }).catch(function () {});
              });
            }
            c.statsTimer = setInterval(function () {
              if (peerDead()) return;
              verifyLivePair(pc, 1, peerDead, abortCtl.signal, attemptMode, allowedRelayIps).then(function (r) {
                if (peerDead()) return;
                if (!r.ok) failAttempt(STATES.DIRECT_FAILED, 'pair_non_direct', r.reason, 'pair_non_direct');
              }).catch(function () {});
            }, 2000);
            armStall();
            setState(c, STATES.TRANSFERRING);
            var startRes = machine.start();
            if (!startRes.ok) failAttempt(STATES.DIRECT_FAILED, 'protocol_error', startRes.reason, 'protocol_error');
            settleAttempt({ fallback: false });
          };
          dc.onerror = function () {
            if (!completed) failAttempt(STATES.DIRECT_FAILED, 'dc_error', 'DataChannel error', 'transfer_aborted');
          };
          dc.onclose = function () {
            if (!completed && !reportedFail) failAttempt(STATES.DIRECT_FAILED, 'dc_closed', 'DataChannel closed', 'transfer_aborted');
          };
          dc.onmessage = function (ev) {
            var d = ev && ev.data;
            // Serialize all frames/controls (including Blob->ArrayBuffer conversion) so order cannot drift.
            msgChain = msgChain.then(async function () {
              if (stale() || reportedFail || completed) return;
              if (typeof d === 'string') {
                var cr = machine.handleControl(d);
                if (!cr.ok) {
                  failAttempt(STATES.DIRECT_FAILED, cr.cancelled ? 'sender_cancelled' : 'protocol_error',
                    cr.reason, cr.cancelled ? 'sender_cancelled' : 'protocol_error');
                  return;
                }
                if (machine.getState() === 'ended') {
                  clearTimers(c);
                  setState(c, STATES.VERIFYING);
                  var preEndPair = await verifyLivePair(pc, 1, function () {
                    return stale() || reportedFail || completed || c.pc !== pc;
                  }, abortCtl.signal, attemptMode, allowedRelayIps);
                  if (stale() || reportedFail || completed || c.pc !== pc) return;
                  if (!preEndPair.ok) {
                    failAttempt(STATES.DIRECT_FAILED, 'pair_non_direct', preEndPair.reason, 'pair_non_direct');
                    return;
                  }
                  var vres = await machine.verify();
                  if (stale() || reportedFail) return;
                  if (!vres.ok) {
                    failAttempt(STATES.DIRECT_FAILED, 'integrity_failed', vres.reason, 'integrity_failed');
                    return;
                  }
                  var totalLen = 0;
                  for (var ci = 0; ci < chunks.length; ci++) totalLen += chunks[ci].byteLength;
                  var merged = new Uint8Array(totalLen);
                  var coff = 0;
                  for (var cj = 0; cj < chunks.length; cj++) {
                    merged.set(chunks[cj], coff);
                    coff += chunks[cj].byteLength;
                  }
                  chunks = [];
                  var mp4 = validateMp4Bytes(merged, { maxBytes: MAX_AUDIO_BYTES });
                  if (stale() || reportedFail) return;
                  if (!mp4.ok) {
                    failAttempt(STATES.UNSUPPORTED_FORMAT, 'invalid_mp4', mp4.reason, 'invalid_mp4');
                    return;
                  }
                  var audioBuf = merged.buffer;
                  var audioByteLen = audioBuf.byteLength;
                  merged = null;
                  var storedRes = { stored: false, quotaFallback: true };
                  if (cs && !stagingFailed) {
                    storedRes = await saveRecording(audioBuf, mp4.durationMs, function () {
                      return stale() || reportedFail || completed;
                    });
                  } else if (cs) {
                    await cs.clearStage(c.transferId);
                  }
                  if (storedRes && storedRes.record) storedRes.record = null;
                  if (stale() || reportedFail || (storedRes && storedRes.cancelled)) {
                    audioBuf = null;
                    return;
                  }
                  // Final renomination check immediately before VERIFIED / complete.
                  var preVerifyPair = await verifyLivePair(pc, 1, function () {
                    return stale() || reportedFail || completed || c.pc !== pc;
                  }, abortCtl.signal, attemptMode, allowedRelayIps);
                  if (stale() || reportedFail || completed || c.pc !== pc) {
                    audioBuf = null;
                    return;
                  }
                  if (!preVerifyPair.ok) {
                    audioBuf = null;
                    if (storedRes && storedRes.stored && storedRes.key && cs) {
                      await cs.deleteByKey(storedRes.key, c.mid).catch(function () {});
                    }
                    failAttempt(STATES.DIRECT_FAILED, 'pair_non_direct', preVerifyPair.reason, 'pair_non_direct');
                    return;
                  }
                  machine.sendVerified();
                  completed = true;
                  var sidDone = c.sessionId;
                  c.sessionId = null;
                  if (sidDone) {
                    host.api('POST', '/api/v1/messages/' + c.mid + '/widget/audio/sessions/' + encodeURIComponent(sidDone) + '/signal', {
                      type: 'complete',
                      outcome: 'verified',
                      bytes_transferred: audioByteLen,
                    }).catch(function () {});
                  }
                  var finalSeek = c.pendingTransferSeek !== null ? c.pendingTransferSeek : initialSeek;
                  if (dtlsT && onDtlsState && typeof dtlsT.removeEventListener === 'function') {
                    try { dtlsT.removeEventListener('statechange', onDtlsState); } catch (_e) { /* ignored */ }
                  }
                  dtlsT = null;
                  onDtlsState = null;
                  disposeTransfer(c, 'verified', false);
                  var targetState = storedRes.stored ? STATES.CACHED : STATES.STORAGE_UNAVAILABLE;
                  var playBlob = new Blob([audioBuf], { type: 'audio/mp4' });
                  audioBuf = null;
                  bindBlobPlayback(c, playBlob, storedRes.key || null, !!storedRes.stored, targetState, found.id, found.sha256, finalSeek, false);
                  playBlob = null;
                  tryAutoPlayFromTransfer(finalSeek);
                }
              } else {
                var bin = d;
                if (typeof Blob !== 'undefined' && bin instanceof Blob) {
                  if (typeof bin.size !== 'number' || bin.size < HEADER_BYTES + 1 || bin.size > MAX_DATA_FRAME) {
                    failAttempt(STATES.DIRECT_FAILED, 'data_error', 'DATA frame length out of bounds', 'data_error');
                    return;
                  }
                  try { bin = await bin.arrayBuffer(); }
                  catch (_e) {
                    failAttempt(STATES.DIRECT_FAILED, 'data_error', 'Blob read failed', 'data_error');
                    return;
                  }
                  if (stale() || reportedFail || completed) return;
                }
                if (bin instanceof ArrayBuffer || ArrayBuffer.isView(bin)) {
                  var dr = machine.handleData(bin);
                  if (!dr.ok) {
                    failAttempt(STATES.DIRECT_FAILED, 'data_error', dr.reason, 'data_error');
                    return;
                  }
                  var frame = decodeDataFrame(bin);
                  if (frame.ok) {
                    var part = new Uint8Array(frame.len);
                    part.set(frame.payload);
                    chunks.push(part);
                  }
                }
              }
            }).catch(function (err) {
              if (!stale() && !completed && !reportedFail) {
                failAttempt(STATES.DIRECT_FAILED, 'data_error', String(err && err.message || 'Transfer error'), 'data_error');
              }
            });
          };

          // Long-poll signaling channel until we receive answer_sdp (or reject/cancel/timeout).
          var answerSdp = null;
          while (!answerSdp && !stale() && !reportedFail && Date.now() < setupDeadline) {
            var waitSec = Math.max(1, Math.min(20, Math.ceil((setupDeadline - Date.now()) / 1000)));
            var sig;
            try {
              sig = await host.api('GET',
                '/api/v1/messages/' + c.mid + '/widget/audio/sessions/' + encodeURIComponent(c.sessionId) + '/signal?wait=' + waitSec,
                undefined,
                abortCtl.signal);
            } catch (err) {
              if (stale() || reportedFail) { settleAttempt({ fallback: false }); return attemptPromise; }
              var st2 = errStatus(err);
              var ec2 = errCode(err);
              if (st2 === 403 || (st2 === 404 && ec2 !== 'no_audio_session')) {
                if (cs) await cs.deleteForWidget(c.mid);
                if (stale() || reportedFail) { settleAttempt({ fallback: false }); return attemptPromise; }
                failAttempt(STATES.ACCESS_DENIED, 'rejected', 'Audio unavailable', 'denied');
              } else {
                failAttempt(STATES.DIRECT_FAILED, 'failed', 'Signaling failed', 'session_failed');
              }
              return attemptPromise;
            }
            if (stale() || reportedFail) { settleAttempt({ fallback: false }); return attemptPromise; }
            if (!sig) continue;
            if (sig.status === 'answered' && typeof sig.answer_sdp === 'string') {
              answerSdp = sig.answer_sdp;
            } else if (sig.status === 'rejected' || sig.status === 'cancelled' || sig.status === 'expired') {
              failAttempt(sig.reason === 'source_offline' ? STATES.SENDER_UNAVAILABLE : STATES.DIRECT_FAILED,
                sig.status === 'expired' ? 'timeout' : (sig.status === 'cancelled' ? 'cancelled' : 'rejected'),
                'Source rejected session',
                sig.reason === 'source_offline' ? 'source_offline' : 'source_rejected');
              return attemptPromise;
            } else if (sig.signal) {
              var sObj = sig.signal;
              if (sObj.type === 'answer' && typeof sObj.sdp === 'string') {
                answerSdp = sObj.sdp;
              } else if (sObj.type === 'reject' || sObj.type === 'cancel') {
                failAttempt(sObj.reason === 'source_offline' ? STATES.SENDER_UNAVAILABLE : STATES.DIRECT_FAILED,
                  sObj.type === 'cancel' ? 'cancelled' : 'rejected',
                  'Source rejected session',
                  sObj.reason === 'source_offline' ? 'source_offline' : 'source_rejected');
                return attemptPromise;
              }
            }
          }
          if (stale() || reportedFail) { settleAttempt({ fallback: false }); return attemptPromise; }
          if (!answerSdp) {
            failAttempt(STATES.DIRECT_FAILED, 'answer_timeout', 'No answer from source', 'answer_timeout');
            return attemptPromise;
          }
          candDiag.remote = countSdpCandidateTypes(answerSdp);
          // Sender stays strictly direct (host/srflx only) in BOTH direct and relay_fallback modes.
          var ansCheck = validateSdpForMode(answerSdp, { mode: 'direct' });
          if (!ansCheck.ok) {
            failAttempt(STATES.DIRECT_FAILED, 'bad_answer_sdp', ansCheck.reason, 'bad_answer_sdp');
            return attemptPromise;
          }
          await pc.setRemoteDescription({ type: 'answer', sdp: answerSdp });
          if (stale() || reportedFail || c.pc !== pc) { settleAttempt({ fallback: false }); return attemptPromise; }
          answerApplied = true;
          // Measure post-answer connect timeout strictly from answerApplied (never attempt start).
          if (c.setupTimer) { clearTimeout(c.setupTimer); c.setupTimer = 0; }
          if (isRelay && !dcOpened && !reportedFail && !completed) {
            c.setupTimer = setTimeout(function () {
              if (stale() || completed || reportedFail || dcOpened || c.pc !== pc) return;
              if (dtlsFailed || isDtlsFailure(pc, iceConnected)) {
                failAttempt(STATES.DIRECT_FAILED, 'dtls_failed', 'DTLS handshake failed', 'dtls_failed');
              } else {
                failAttempt(STATES.DIRECT_FAILED, 'setup_timeout', 'Relay connection timed out', 'setup_timeout');
              }
            }, setupTimeoutMs);
          }

          // Monitor DTLS transport state so fingerprint mismatches fail closed as dtls_failed (zero fallback).
          dtlsT = pc.sctp && pc.sctp.transport;
          if (dtlsT) {
            if (dtlsT.state === 'failed') {
              dtlsFailed = true;
              failAttempt(STATES.DIRECT_FAILED, 'dtls_failed', 'DTLS handshake failed', 'dtls_failed');
              return attemptPromise;
            }
            if (typeof dtlsT.addEventListener === 'function') {
              onDtlsState = function () {
                if (stale() || completed || reportedFail || c.pc !== pc) return;
                if (dtlsT && dtlsT.state === 'failed') {
                  dtlsFailed = true;
                  failAttempt(STATES.DIRECT_FAILED, 'dtls_failed', 'DTLS handshake failed', 'dtls_failed');
                }
              };
              dtlsT.addEventListener('statechange', onDtlsState);
            }
          }

          if (!isRelay && !dcOpened && !reportedFail && !completed) {
            c.directConnectTimer = setTimeout(function () {
              if (stale() || completed || reportedFail || dcOpened || c.pc !== pc) return;
              if (dtlsFailed || isDtlsFailure(pc, iceConnected)) {
                failAttempt(STATES.DIRECT_FAILED, 'dtls_failed', 'DTLS handshake failed', 'dtls_failed');
              } else {
                failAttempt(STATES.DIRECT_FAILED, 'ice_timeout', 'Direct ICE timed out', 'ice_timeout');
              }
            }, directConnectTimeoutMs);
          }

          return await attemptPromise;
        } catch (err) {
          if (!stale() && !completed && !reportedFail) {
            failAttempt(STATES.DIRECT_FAILED, 'exception', String(err && err.message || 'Transfer error'), 'transfer_aborted');
          } else {
            settleAttempt({ fallback: false });
          }
          return attemptPromise;
        }
      }

      // Attempt 1: unconditional direct P2P first (zero TURN credentials).
      var firstRes = await runAttempt({
        mode: 'direct',
        iceServers: c.iceServers,
        allowFallback: c.relayFallbackAvailable,
      });
      if (stale() || !firstRes || !firstRes.fallback) {
        return snapshot(c);
      }

      // Attempt 2 (at most once): mint short-lived viewer-only TURN grant and connect via 1-leg relay.
      var grant;
      try {
        grant = await host.api(
          'POST',
          '/api/v1/messages/' + c.mid + '/widget/audio/sessions/' + encodeURIComponent(firstRes.directSid) + '/relay',
          { reason: firstRes.reason },
          abortCtl.signal
        );
      } catch (err) {
        if (stale()) return snapshot(c);
        var mst = errStatus(err);
        var mec = errCode(err);
        c.sessionId = firstRes.directSid;
        clearPlayIntent(c);
        if (mst === 403 || (mst === 404 && mec !== 'no_audio_session')) {
          if (cs) await cs.deleteForWidget(c.mid);
          if (stale()) return snapshot(c);
          disposeTransfer(c, 'denied', true, 'denied');
          clearAssetMeta(c);
          setState(c, STATES.ACCESS_DENIED, 'Audio unavailable');
        } else if (mst === 409 && mec === 'source_offline') {
          disposeTransfer(c, 'source_offline', true, 'source_offline');
          setState(c, STATES.SENDER_UNAVAILABLE, 'Sender offline');
        } else {
          disposeTransfer(c, normOutcome(firstRes.reason), mst !== 404, firstRes.reason);
          setState(c, STATES.DIRECT_FAILED, firstRes.detail || 'Could not connect directly');
        }
        return snapshot(c);
      }
      if (stale()) return snapshot(c);

      var relayIce = sanitizeRelayIceServers(grant && grant.ice_servers);
      var allowedIps = Array.from(normalizeRelayIpSet(grant && grant.allowed_relay_ips));
      var relayToken = (grant && typeof grant.fallback_token === 'string') ? grant.fallback_token : '';
      var portMin = grant && Number.isInteger(Number(grant.relay_port_min)) ? Number(grant.relay_port_min) : 61000;
      var portMax = grant && Number.isInteger(Number(grant.relay_port_max)) ? Number(grant.relay_port_max) : 61031;
      if (!relayIce.length || !allowedIps.length || !relayToken) {
        clearPlayIntent(c);
        disposeTransfer(c, 'failed', false, 'session_failed');
        setState(c, STATES.DIRECT_FAILED, 'Relay configuration invalid');
        return snapshot(c);
      }

      c.transport = 'relay';
      c.lastAttemptMode = 'relay_fallback';
      setState(c, STATES.CONNECTING);
      await runAttempt({
        mode: 'relay_fallback',
        iceServers: relayIce,
        fallbackToken: relayToken,
        allowedRelayIps: allowedIps,
        relayPortMin: portMin,
        relayPortMax: portMax,
        allowFallback: false,
      });
      return snapshot(c);
    }

    // ---- Cache management dialog (More -> Audio on this device) -------------------------------
    async function openCacheDialog(W) {
      var pid = currentPid();
      var gen = currentGen();
      var cs = cacheFor(pid);
      var wKey = W.key;
      var existing = openDialogs.get(wKey);
      if (existing && existing.dlg && existing.dlg.open) {
        existing.W = W;
        var focusEl = isVisibleFocusTarget(existing.closeBtn) ? existing.closeBtn : existing.dlg;
        if (focusEl && typeof focusEl.focus === 'function') focusEl.focus({ preventScroll: true });
        return;
      }
      if (existing) openDialogs.delete(wKey);
      var back = document.activeElement;
      var id = 'lw-audio-dlg-' + (++dlgSeq);
      var closeBtn = mkEl('button', { type: 'button', class: 'lw-dlg-x', 'aria-label': 'Close', onclick: function () { dlg.close(); } },
        svgIcon(ICONS.close, 16));
      var summaryEl = mkEl('p', { class: 'lw-dlg-sub', text: 'Loading\u2026' });
      var body = mkEl('div', { class: 'lw-dlg-body' });
      var removeAllBtn = mkEl('button', { type: 'button', class: 'danger lw-audio-rm-all ctl-face', text: 'Remove all for this widget', disabled: true });
      var doneBtn = mkEl('button', { type: 'button', class: 'quiet', text: 'Close', onclick: function () { dlg.close(); } });
      var foot = mkEl('div', { class: 'lw-dlg-foot' }, removeAllBtn, doneBtn);
      var dlg = mkEl('dialog', { class: 'lw-dlg lw-audio-dlg', tabindex: '-1', 'aria-labelledby': id + '-t' },
        mkEl('div', { class: 'lw-dlg-head' },
          mkEl('div', { class: 'lw-dlg-titles' },
            mkEl('h2', { class: 'lw-dlg-title', id: id + '-t', text: 'Audio on this device' }),
            summaryEl),
          closeBtn),
        body, foot);
      var dlgRec = { dlg: dlg, pid: pid == null ? null : String(pid), W: W, closeBtn: closeBtn, skipFocus: false };
      dlg.addEventListener('close', function () {
        dlg.remove();
        if (openDialogs.get(wKey) === dlgRec) openDialogs.delete(wKey);
        if (dlgRec.skipFocus) return;
        var liveC = controllers.get(wKey);
        var liveW = (liveC && liveC.W) || dlgRec.W;
        var stripMore = liveC && liveC.strip ? liveC.strip.querySelector('.lw-audio-more') : null;
        var target = isVisibleFocusTarget(back) ? back
          : isVisibleFocusTarget(stripMore) ? stripMore
          : (liveW && isVisibleFocusTarget(liveW.moreBtn)) ? liveW.moreBtn : null;
        if (target) target.focus({ preventScroll: true });
      });
      openDialogs.set(wKey, dlgRec);
      document.body.append(dlg);
      if (typeof dlg.showModal === 'function') dlg.showModal();
      else dlg.open = true;

      async function paintList() {
        if (!dlg.open || currentGen() !== gen) return;
        var focusInBody = typeof document !== 'undefined' && body.contains(document.activeElement);
        if (!cs) {
          summaryEl.textContent = 'Device storage unavailable';
          body.replaceChildren(mkEl('p', { class: 'lw-dlg-empty', text: 'Cached audio is unavailable in this browser context.' }));
          removeAllBtn.disabled = true;
          if (focusInBody && isVisibleFocusTarget(doneBtn)) doneBtn.focus({ preventScroll: true });
          return;
        }
        var rows = await cs.listForWidget(String(W.mid));
        var total = await cs.totalBytes();
        if (!dlg.open || currentGen() !== gen) return;
        focusInBody = typeof document !== 'undefined' && body.contains(document.activeElement);
        var widgetTotal = 0;
        for (var i = 0; i < rows.length; i++) widgetTotal += Number(rows[i].size) || 0;
        summaryEl.textContent = 'This widget: ' + fmtBytes(widgetTotal) + ' \u00b7 Account total: ' +
          fmtBytes(total) + ' / ' + fmtBytes(SOFT_CACHE_BUDGET);
        removeAllBtn.disabled = rows.length === 0;
        if (!rows.length) {
          body.replaceChildren(mkEl('p', { class: 'lw-dlg-empty', text: 'No cached recordings for this widget.' }));
          if (focusInBody && isVisibleFocusTarget(doneBtn)) doneBtn.focus({ preventScroll: true });
          return;
        }
        var ul = mkEl('ul', { class: 'lw-audio-list' });
        for (var j = 0; j < rows.length; j++) {
          (function (row) {
            var rm = mkEl('button', {
              type: 'button',
              class: 'quiet lw-audio-rm ctl-face',
              text: 'Remove',
              onclick: async function () {
                await cs.deleteByKey(row.key, W.mid);
                var liveC = controllers.get(wKey);
                if (liveC && (liveC.cacheKey === row.key || Number(liveC.assetId) === Number(row.assetId))) {
                  disposeTransfer(liveC, 'removed', true);
                  clearPlayIntent(liveC);
                  releaseMedia(liveC);
                  if (senderUnavailable(liveC.asset)) setState(liveC, STATES.SENDER_UNAVAILABLE);
                  else setState(liveC, STATES.UNCACHED);
                }
                await paintList();
              },
            });
            ul.append(mkEl('li', { class: 'lw-audio-row' },
              mkEl('div', { class: 'lw-audio-row-meta' },
                mkEl('span', { class: 'lw-audio-row-title', text: row.title || 'Audio recording' }),
                mkEl('span', { class: 'lw-audio-row-size tnum', text: fmtBytes(row.size) })),
              rm));
          })(rows[j]);
        }
        body.replaceChildren(ul);
        if (focusInBody) {
          var fallback = !removeAllBtn.disabled ? removeAllBtn : doneBtn;
          if (isVisibleFocusTarget(fallback)) fallback.focus({ preventScroll: true });
        }
      }

      removeAllBtn.onclick = async function () {
        if (!cs) return;
        await cs.deleteForWidget(W.mid);
        var liveC = controllers.get(wKey);
        if (liveC) {
          disposeTransfer(liveC, 'removed', true);
          clearPlayIntent(liveC);
          releaseMedia(liveC);
          if (senderUnavailable(liveC.asset)) setState(liveC, STATES.SENDER_UNAVAILABLE);
          else setState(liveC, STATES.UNCACHED);
        }
        await paintList();
      };

      await paintList();
    }

    // ---- Public controller API called by widgets.js ---------------------------------------------
    return {
      STATES: STATES,
      present: async function (W, assetId) {
        var id = Number(assetId);
        if (!Number.isSafeInteger(id) || id <= 0) return { ok: false, code: 'bad_asset_id' };
        var c = getOrCreate(W);
        attachStrip(c);
        var res = await revalidateAndLoad(c, id);
        return { ok: true, state: res.state };
      },
      play: async function (W, assetId, opts) {
        var id = Number(assetId);
        if (!Number.isSafeInteger(id) || id <= 0) return { ok: false, code: 'bad_asset_id' };
        var seekSec = opts && typeof opts.at === 'number' && Number.isFinite(opts.at) && opts.at >= 0 ? opts.at : undefined;
        var startGen = currentGen();
        var c = getOrCreate(W);
        if (c.suspended || !cardConnected(c)) return { ok: false, code: 'inactive', state: snapshot(c) };
        attachStrip(c);
        if (isTransferActive(c) && c.transferAssetId === id) {
          if (seekSec !== undefined) c.pendingTransferSeek = seekSec;
          var reIntent = ++c.playIntentSeq;
          c.wantPlay = true;
          var rePage = ++globalAudibleSeq;
          activeAudibleKey = c.key;
          pauseOthers(c.key);
          c.transferAutoPlay = { intentSeq: reIntent, pageSeq: rePage };
          return { ok: true, state: snapshot(c) };
        }
        var expectedPresentSeq = c.presentSeq;
        var playIntent = ++c.playIntentSeq;
        c.wantPlay = true;
        if (c.assetId !== id) {
          var res = await revalidateAndLoad(c, id);
          if (!res || !res.ok) {
            if (c.playIntentSeq === playIntent) c.wantPlay = false;
            return { ok: false, code: (res && res.code) || 'unavailable', state: snapshot(c) };
          }
          expectedPresentSeq = res.presentSeq;
        }
        if (controllers.get(W.key) !== c || currentGen() !== startGen || c.suspended || !cardConnected(c) ||
            c.assetId !== id || c.presentSeq !== expectedPresentSeq) {
          return { ok: false, code: 'superseded', state: snapshot(c) };
        }
        if (!c.wantPlay || c.playIntentSeq !== playIntent) {
          return { ok: true, state: snapshot(c) };
        }
        var playPage = ++globalAudibleSeq;
        activeAudibleKey = c.key;
        pauseOthers(c.key);
        if (c.blobUrl) {
          if (c.loadedAssetId !== id) return { ok: false, code: 'superseded', state: snapshot(c) };
          attemptAutoPlay(c, seekSec, playIntent, playPage);
          return { ok: true, state: snapshot(c) };
        }
        if (c.state === STATES.UNSUPPORTED_FORMAT && c.playbackRetryable) {
          if (c.cspReloadNeeded && typeof host.reloadForCsp === 'function') {
            host.reloadForCsp();
            return { ok: true, reloading: true };
          }
          var retrySnap = await retryPlayback(c, seekSec, playIntent, playPage);
          return { ok: true, state: retrySnap };
        }
        var snap = await startTransfer(c, true, seekSec);
        return { ok: true, state: snap };
      },
      pause: function (W, assetId) {
        var c = controllers.get(W.key);
        if (!c || (assetId != null && Number(assetId) !== c.assetId)) return { ok: false, code: 'not_found' };
        pauseController(c);
        return { ok: true, state: snapshot(c) };
      },
      seek: function (W, assetId, seconds) {
        var c = controllers.get(W.key);
        if (!c || (assetId != null && Number(assetId) !== c.assetId)) return { ok: false, code: 'not_found' };
        seekController(c, seconds);
        return { ok: true, state: snapshot(c) };
      },
      canEmbedPlayer: canEmbedPlayer,
      syncPlayer: syncPlayer,
      attachCard: function (W) {
        var dRec = openDialogs.get(W.key);
        if (dRec) dRec.W = W;
        var c = controllers.get(W.key);
        if (!c) return;
        c.W = W;
        attachStrip(c);
      },
      onWidgetSwap: function (widgetKey) {
        var c = controllers.get(widgetKey);
        if (!c) return;
        c.opSeq++;
        disposeTransfer(c, 'widget_swapped', true);
      },
      onWidgetEnded: function (widgetKey) {
        var c = controllers.get(widgetKey);
        if (!c) return;
        c.opSeq++;
        clearPlayIntent(c);
        disposeTransfer(c, 'widget_ended', true);
        syncPlayer(c.W);
      },
      detachWidget: function (widgetKey, forget) {
        if (forget) closeTrackedDialog(widgetKey, true);
        var c = controllers.get(widgetKey);
        if (!c) return;
        if (forget) {
          c.opSeq++;
          clearPlayIntent(c);
          disposeTransfer(c, 'detached', true);
          releaseMedia(c);
          controllers.delete(widgetKey);
          notifySubs(widgetKey, null);
        }
      },
      stopAllPlayback: function (reason, exemptKeys) {
        var exempt = toKeySet(exemptKeys);
        Array.from(openDialogs.entries()).forEach(function (pair) {
          var dk = pair[0];
          if (exempt && exempt.has(dk)) return;
          closeTrackedDialog(dk, true);
        });
        Array.from(controllers.entries()).forEach(function (pair) {
          var k = pair[0], c = pair[1];
          if (exempt && exempt.has(k)) return;
          c.opSeq++;
          clearPlayIntent(c);
          disposeTransfer(c, reason || 'leave', true);
          releaseMedia(c);
          if (!c.W || !c.W.card || !c.W.card.isConnected) {
            if (c.W && c.W.audioHost) {
              c.W.audioHost.hidden = true;
              c.W.audioHost.replaceChildren();
              c.W.audioPresented = false;
            }
            controllers.delete(k);
            notifySubs(k, null);
          } else {
            c.suspended = true;
            if (c.state === STATES.CONNECTING || c.state === STATES.TRANSFERRING || c.state === STATES.VERIFYING) {
              if (senderUnavailable(c.asset)) setState(c, STATES.SENDER_UNAVAILABLE);
              else setState(c, STATES.UNCACHED);
            } else {
              updatePlayBtn(c);
              updateTimeDom(c);
              syncPlayer(c.W);
              emitState(c);
            }
          }
        });
      },
      resumeCards: function (exemptKeys) {
        var exempt = toKeySet(exemptKeys);
        Array.from(controllers.entries()).forEach(function (pair) {
          var k = pair[0], c = pair[1];
          if (exempt && exempt.has(k)) return;
          if (!c.W || !c.W.card || !c.W.card.isConnected) {
            c.opSeq++;
            clearPlayIntent(c);
            disposeTransfer(c, 'detached', false);
            releaseMedia(c);
            controllers.delete(k);
            notifySubs(k, null);
            return;
          }
          if (c.suspended) {
            c.suspended = false;
            if (c.assetId != null) revalidateAndLoad(c, c.assetId).catch(function () {});
          }
        });
      },
      dropAccount: function () {
        closeAllTrackedDialogs(null, true);
        var dropped = Array.from(controllers.keys());
        controllers.forEach(function (c) {
          c.opSeq++;
          clearPlayIntent(c);
          disposeTransfer(c, 'sign_out', false);
          releaseMedia(c);
          if (c.W && c.W.audioHost) {
            c.W.audioHost.hidden = true;
            c.W.audioHost.replaceChildren();
            c.W.audioPresented = false;
          }
        });
        activeAudibleKey = null;
        controllers.clear();
        dropped.forEach(function (k) { notifySubs(k, null); });
        caches.forEach(function (store) { store.close(); });
        caches.clear();
      },
      onPurgeSignal: function (pid) {
        var target = pid == null ? null : String(pid);
        closeAllTrackedDialogs(target, true);
        var dropped = [];
        controllers.forEach(function (c, k) {
          if (target === null || String(c.pid) === target) {
            c.opSeq++;
            clearPlayIntent(c);
            disposeTransfer(c, 'purged', false);
            releaseMedia(c);
            if (c.W && c.W.audioHost) {
              c.W.audioHost.hidden = true;
              c.W.audioHost.replaceChildren();
              c.W.audioPresented = false;
            }
            controllers.delete(k);
            dropped.push(k);
          }
        });
        dropped.forEach(function (k) { notifySubs(k, null); });
        if (target === null) {
          caches.forEach(function (store) {
            store.close();
            if (typeof store.clearLru === 'function') store.clearLru();
          });
          caches.clear();
        } else if (caches.has(target)) {
          var targetStore = caches.get(target);
          targetStore.close();
          if (typeof targetStore.clearLru === 'function') targetStore.clearLru();
          caches.delete(target);
        }
      },
      purgeWidgetCache: async function (mid) {
        var pid = currentPid();
        var cs = cacheFor(pid);
        if (!cs || mid == null) return 0;
        return cs.deleteForWidget(mid);
      },
      togglePlayback: function (widgetKey) {
        var c = controllers.get(widgetKey);
        if (!c) return null;
        if (c.playing || (isTransferActive(c) && c.wantPlay)) pauseController(c);
        else if (c.blobUrl) attemptAutoPlay(c);
        else if (c.state === STATES.UNSUPPORTED_FORMAT && c.playbackRetryable) {
          if (c.cspReloadNeeded && typeof host.reloadForCsp === 'function') host.reloadForCsp();
          else retryPlayback(c);
        } else startTransfer(c, true);
        return snapshot(c);
      },
      pauseWidget: function (widgetKey) {
        var c = controllers.get(widgetKey);
        if (!c) return null;
        pauseController(c);
        return snapshot(c);
      },
      getAudibleKey: function () {
        if (!activeAudibleKey) return null;
        var c = controllers.get(activeAudibleKey);
        return (c && c.playing) ? activeAudibleKey : null;
      },
      listControllers: function () {
        var out = {};
        controllers.forEach(function (c, k) { out[k] = snapshot(c); });
        return out;
      },
      onControllerChange: function (cb) {
        if (typeof cb !== 'function') return function () {};
        changeSubs.add(cb);
        return function () { changeSubs.delete(cb); };
      },
      openCacheDialog: openCacheDialog,
      getControllerState: function (widgetKey) {
        var c = controllers.get(widgetKey);
        return c ? snapshot(c) : null;
      },
    };
  }

  root.LyraWidgetP2P = {
    MAX_AUDIO_BYTES: MAX_AUDIO_BYTES,
    SOFT_CACHE_BUDGET: SOFT_CACHE_BUDGET,
    ACK_INTERVAL_BYTES: ACK_INTERVAL_BYTES,
    MAX_UNACKED_BYTES: MAX_UNACKED_BYTES,
    MAX_DATA_FRAME: MAX_DATA_FRAME,
    HEADER_BYTES: HEADER_BYTES,
    MAX_DATA_PAYLOAD: MAX_DATA_PAYLOAD,
    CONTROL_MAX_BYTES: CONTROL_MAX_BYTES,
    SETUP_TIMEOUT_MS: SETUP_TIMEOUT_MS,
    DIRECT_GATHER_TIMEOUT_MS: DIRECT_GATHER_TIMEOUT_MS,
    DIRECT_CONNECT_TIMEOUT_MS: DIRECT_CONNECT_TIMEOUT_MS,
    STALL_TIMEOUT_MS: STALL_TIMEOUT_MS,
    BUFFERED_HIGH_WATER: BUFFERED_HIGH_WATER,
    BUFFERED_LOW_WATER: BUFFERED_LOW_WATER,
    CHANNEL_LABEL: CHANNEL_LABEL,
    STATES: STATES,
    createSha256: createSha256,
    sha256Hex: sha256Hex,
    validateMp4Bytes: validateMp4Bytes,
    validateMp4Blob: validateMp4Blob,
    encodeDataFrame: encodeDataFrame,
    decodeDataFrame: decodeDataFrame,
    createReceiverMachine: createReceiverMachine,
    sanitizeIceServers: sanitizeIceServers,
    sanitizeRelayIceServers: sanitizeRelayIceServers,
    isPublicUnicastIp: isPublicUnicastIp,
    canonicalIp: canonicalIp,
    sanitizeOfferSdp: sanitizeOfferSdp,
    countSdpCandidateTypes: countSdpCandidateTypes,
    validateSdp: validateSdp,
    validateSdpForMode: validateSdpForMode,
    inspectDirectStats: inspectDirectStats,
    inspectRelayStats: inspectRelayStats,
    dbNameFor: dbNameFor,
    cacheKeyFor: cacheKeyFor,
    normOutcome: normOutcome,
    createCacheStore: createCacheStore,
    create: create,
  };
})(typeof window !== 'undefined' ? window : globalThis);

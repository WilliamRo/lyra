// Task #373 Stage 2 unit tests (Node):
// - Incremental SHA-256 vs Node crypto.createHash('sha256')
// - Real structural MP4/AAC-LC box validator (valid + rejection matrix + moov-at-end + co64)
// - LYA1 DataChannel framing & receiver state machine (ACK cadence, unacked cap, mismatch/order/truncation)
// - Direct-path ICE server sanitization, SDP validator, getStats selectedCandidatePairId inspector
// - Per-account IndexedDB cache store (mock IDB): DB naming, staging cleanup, atomic commit, LRU eviction,
//   QuotaExceededError fallback, corrupt recovery, per-item/widget delete, purgeDatabase
'use strict';

const assert = require('assert');
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const SRC = path.resolve(__dirname, '../lyra_server/static/widget-p2p.js');
vm.runInThisContext(fs.readFileSync(SRC, 'utf8'), { filename: SRC });
const P2P = globalThis.LyraWidgetP2P;
assert.ok(P2P, 'LyraWidgetP2P exported');

// ---- Pure JS ISO BMFF fixture builder -----------------------------------------------------------
function be32(n) {
  const b = Buffer.alloc(4);
  b.writeUInt32BE(n >>> 0, 0);
  return b;
}
function be16(n) {
  const b = Buffer.alloc(2);
  b.writeUInt16BE(n & 0xffff, 0);
  return b;
}
function be64(n) {
  const b = Buffer.alloc(8);
  b.writeUInt32BE(Math.floor(n / 4294967296), 0);
  b.writeUInt32BE(n >>> 0, 4);
  return b;
}
function box(type, ...parts) {
  const body = Buffer.concat(parts);
  return Buffer.concat([be32(8 + body.length), Buffer.from(type, 'ascii'), body]);
}
function fullbox(type, ver, flags, ...parts) {
  const vf = ((ver & 0xff) << 24) | (flags & 0xffffff);
  return box(type, be32(vf), ...parts);
}
function desc(tag, payload) {
  return Buffer.concat([Buffer.from([tag, payload.length]), payload]);
}
function buildEsds({ oti = 0x40, streamType = 0x15, aot = 2, freqIdx = 3, chans = 2, esFlags = 0 } = {}) {
  const asc0 = ((aot & 0x1f) << 3) | ((freqIdx >> 1) & 0x07);
  const asc1 = ((freqIdx & 0x01) << 7) | ((chans & 0x0f) << 3);
  const dsi = desc(0x05, Buffer.from([asc0, asc1]));
  const dcdBody = Buffer.concat([
    Buffer.from([oti, streamType]),
    Buffer.alloc(11), // bufferSizeDB(3) + maxBitrate(4) + avgBitrate(4)
    dsi,
  ]);
  const dcd = desc(0x04, dcdBody);
  const extraUrl = (esFlags & 0x40) ? Buffer.from([4, 104, 116, 116, 112]) : Buffer.alloc(0);
  const esd = desc(0x03, Buffer.concat([be16(1), Buffer.from([esFlags]), extraUrl, dcd]));
  return fullbox('esds', 0, 0, esd);
}
function buildMp4({
  brand = 'M4A ',
  handler = 'soun',
  moovAtEnd = false,
  useCo64 = false,
  drefFlags = 1,
  drefType = 'url ',
  drefExtra = Buffer.alloc(0),
  sampleEntryType = 'mp4a',
  esdsOpts = {},
  extraTracks = 0,
  extraMoovBox = null,
  extraStblBox = null,
  extraTopBox = null,
  badChunkOffset = false,
  sampleSizes = [100, 120, 80, 90],
  chunkSpc = 2,
  includeUdta = false,
  includeMdat = true,
  fragmented = false,
  timescale = 48000,
  duration = 4096,
} = {}) {
  const ftyp = box('ftyp', Buffer.from(brand, 'ascii'), be32(0), Buffer.from('isom', 'ascii'), Buffer.from('mp42', 'ascii'));
  const mdatPayload = Buffer.alloc(sampleSizes.reduce((a, b) => a + b, 0), 0x21);
  const mdat = box('mdat', mdatPayload);

  function buildMoov(chunkOffsets) {
    const mvhd = fullbox('mvhd', 0, 0,
      be32(0), be32(0), be32(timescale), be32(duration),
      Buffer.alloc(76));
    const makeTrak = (h) => {
      const mdhd = fullbox('mdhd', 0, 0, be32(0), be32(0), be32(timescale), be32(duration), Buffer.alloc(4));
      const hdlr = fullbox('hdlr', 0, 0, be32(0), Buffer.from(h, 'ascii'), Buffer.alloc(12), Buffer.from('Sound\0', 'ascii'));
      const mediaHdr = h === 'vide' ? fullbox('vmhd', 0, 1, Buffer.alloc(8)) : fullbox('smhd', 0, 0, Buffer.alloc(4));
      const ref = fullbox(drefType, 0, drefFlags, drefExtra);
      const dref = fullbox('dref', 0, 0, be32(1), ref);
      const dinf = box('dinf', dref);
      const esds = buildEsds(esdsOpts);
      const mp4aHead = Buffer.concat([
        Buffer.alloc(6), be16(1), // reserved + data_ref_idx
        be16(0), be16(0), be32(0), // version 0
        be16(2), be16(16), be16(0), be16(0), // channels, sampleSize, pre_defined, reserved
        be32(timescale << 16), // 16.16 sample rate
      ]);
      const entry = box(sampleEntryType, mp4aHead, esds);
      const stsd = fullbox('stsd', 0, 0, be32(1), entry);
      const stsz = fullbox('stsz', 0, 0, be32(0), be32(sampleSizes.length), ...sampleSizes.map(be32));
      const stsc = fullbox('stsc', 0, 0, be32(1), be32(1), be32(chunkSpc), be32(1));
      const co = useCo64
        ? fullbox('co64', 0, 0, be32(chunkOffsets.length), ...chunkOffsets.map(be64))
        : fullbox('stco', 0, 0, be32(chunkOffsets.length), ...chunkOffsets.map(be32));
      const stblParts = [stsd, stsz, stsc, co];
      if (extraStblBox) stblParts.push(extraStblBox);
      const stbl = box('stbl', ...stblParts);
      const minf = box('minf', mediaHdr, dinf, stbl);
      const mdia = box('mdia', mdhd, hdlr, minf);
      return box('trak', mdia);
    };
    const parts = [mvhd, makeTrak(handler)];
    for (let i = 0; i < extraTracks; i++) parts.push(makeTrak('soun'));
    if (includeUdta) parts.push(box('udta', box('meta', Buffer.alloc(12))));
    if (extraMoovBox) parts.push(extraMoovBox);
    return box('moov', ...parts);
  }

  const chunkCount = Math.ceil(sampleSizes.length / chunkSpc);
  const placeholder = buildMoov(new Array(chunkCount).fill(0));
  const mdatDataStart = moovAtEnd ? (ftyp.length + 8) : (ftyp.length + placeholder.length + 8);
  const offsets = [];
  let cursor = 0;
  for (let c = 0; c < chunkCount; c++) {
    offsets.push(badChunkOffset ? mdatDataStart + mdatPayload.length + 64 : mdatDataStart + cursor);
    for (let j = 0; j < chunkSpc && c * chunkSpc + j < sampleSizes.length; j++) cursor += sampleSizes[c * chunkSpc + j];
  }
  const moov = buildMoov(offsets);
  const top = [ftyp];
  if (extraTopBox) top.push(extraTopBox);
  if (fragmented) top.push(box('moof', Buffer.alloc(8)));
  if (moovAtEnd) {
    if (includeMdat) top.push(mdat);
    top.push(moov);
  } else {
    top.push(moov);
    if (includeMdat) top.push(mdat);
  }
  return Buffer.concat(top);
}

// ---- Minimal in-memory IndexedDB mock -----------------------------------------------------------
function createMockIDB({ quotaBytes = Infinity, failOpen = false } = {}) {
  const dbs = new Map();
  let deleted = [];
  function makeReq(run) {
    const req = { result: undefined, error: null, onsuccess: null, onerror: null, onupgradeneeded: null, onblocked: null };
    queueMicrotask(() => run(req));
    return req;
  }
  function totalStored(dbState) {
    let sum = 0;
    for (const v of dbState.stores.get('assets').data.values()) sum += (v.blob && v.blob.size) || v.size || 0;
    return sum;
  }
  return {
    deleted: () => deleted,
    hasDb: (name) => dbs.has(name),
    open(name) {
      return makeReq((req) => {
        if (failOpen) { req.error = new Error('IDB blocked'); req.onerror && req.onerror(); return; }
        let dbState = dbs.get(name);
        const needUpgrade = !dbState;
        if (!dbState) dbState = { name, stores: new Map(), closed: false };
        dbs.set(name, dbState);
        const dbObj = {
          objectStoreNames: { contains: (s) => dbState.stores.has(s) },
          onversionchange: null,
          close() { dbState.closed = true; },
          createObjectStore(sname, { keyPath }) {
            const st = { name: sname, keyPath, data: new Map(), indexes: new Map() };
            dbState.stores.set(sname, st);
            return {
              createIndex(iname, ipath) { st.indexes.set(iname, ipath); },
            };
          },
          transaction(names, _mode) {
            const tx = { oncomplete: null, onabort: null, onerror: null, error: null };
            const snapshots = new Map();
            for (const n of names) snapshots.set(n, new Map(dbState.stores.get(n).data));
            let pending = 0;
            let failed = false;
            const maybeDone = () => {
              if (!failed && pending === 0) queueMicrotask(() => { if (!failed && tx.oncomplete) tx.oncomplete(); });
            };
            const abortWith = (err) => {
              if (failed) return;
              failed = true;
              for (const [n, snap] of snapshots.entries()) dbState.stores.get(n).data = snap;
              tx.error = err;
              queueMicrotask(() => {
                if (tx.onerror) tx.onerror();
                if (tx.onabort) tx.onabort();
              });
            };
            tx.objectStore = (sname) => {
              const st = dbState.stores.get(sname);
              const wrap = (fn) => {
                pending++;
                const r = { result: undefined, error: null, onsuccess: null, onerror: null };
                queueMicrotask(() => {
                  try {
                    if (failed) return;
                    r.result = fn();
                    r.onsuccess && r.onsuccess();
                  } catch (e) {
                    r.error = e;
                    r.onerror && r.onerror();
                    abortWith(e);
                  } finally {
                    pending--;
                    maybeDone();
                  }
                });
                return r;
              };
              const idxObj = (ipath) => ({
                getAll(q) { return wrap(() => [...st.data.values()].filter((v) => q === undefined || v[ipath] === q)); },
                getAllKeys(q) { return wrap(() => [...st.data.values()].filter((v) => q === undefined || v[ipath] === q).map((v) => v[st.keyPath])); },
              });
              return {
                put(val) {
                  return wrap(() => {
                    if (sname === 'assets') {
                      const prev = st.data.get(val[st.keyPath]);
                      const prevSz = prev ? ((prev.blob && prev.blob.size) || prev.size || 0) : 0;
                      const nextSz = (val.blob && val.blob.size) || val.size || 0;
                      if (totalStored(dbState) - prevSz + nextSz > quotaBytes) {
                        const err = new Error('Quota exceeded');
                        err.name = 'QuotaExceededError';
                        throw err;
                      }
                    }
                    st.data.set(val[st.keyPath], val);
                    return val[st.keyPath];
                  });
                },
                get(k) { return wrap(() => st.data.get(k)); },
                getAll() { return wrap(() => [...st.data.values()]); },
                delete(k) { return wrap(() => { st.data.delete(k); }); },
                clear() { return wrap(() => { st.data.clear(); }); },
                index(iname) { return idxObj(st.indexes.get(iname)); },
              };
            };
            queueMicrotask(maybeDone);
            return tx;
          },
        };
        req.result = dbObj;
        if (needUpgrade && req.onupgradeneeded) req.onupgradeneeded();
        req.onsuccess && req.onsuccess();
      });
    },
    deleteDatabase(name) {
      return makeReq((req) => {
        deleted.push(name);
        dbs.delete(name);
        req.onsuccess && req.onsuccess();
      });
    },
    getRawStore(name, store) {
      return dbs.get(name)?.stores.get(store)?.data || null;
    },
  };
}

// ---- Test runner --------------------------------------------------------------------------------
const tests = [];
function test(name, fn) { tests.push({ name, fn }); }

test('incremental SHA-256 matches Node crypto across empty, boundaries, arbitrary chunks, and multi-MB', () => {
  const cases = [
    Buffer.alloc(0),
    Buffer.from('abc', 'utf8'),
    Buffer.alloc(55, 0x61),
    Buffer.alloc(56, 0x62),
    Buffer.alloc(63, 0x63),
    Buffer.alloc(64, 0x64),
    Buffer.alloc(65, 0x65),
    crypto.randomBytes(2 * 1024 * 1024 + 137),
  ];
  for (const buf of cases) {
    const expected = crypto.createHash('sha256').update(buf).digest('hex');
    assert.strictEqual(P2P.sha256Hex(new Uint8Array(buf)), expected);
    const h = P2P.createSha256();
    let off = 0;
    let step = 1;
    while (off < buf.length) {
      const end = Math.min(buf.length, off + step);
      h.update(new Uint8Array(buf.subarray(off, end)));
      off = end;
      step = (step * 7 + 13) % 16384 + 1;
    }
    assert.strictEqual(h.digestHex(), expected);
    assert.strictEqual(h.digestHex(), expected); // idempotent
    assert.throws(() => h.update(new Uint8Array([1])));
  }
});

test('MP4 validator accepts valid AAC-LC M4A (moov-first, moov-at-end, co64, udta)', async () => {
  const f1 = buildMp4({ includeUdta: true });
  const r1 = P2P.validateMp4Bytes(f1);
  assert.strictEqual(r1.ok, true, r1.reason);
  assert.strictEqual(r1.mime, 'audio/mp4');
  assert.strictEqual(r1.codec, 'mp4a.40.2');
  assert.strictEqual(r1.moovAtEnd, false);

  const f2 = buildMp4({ moovAtEnd: true });
  const r2 = P2P.validateMp4Bytes(f2);
  assert.strictEqual(r2.ok, true, r2.reason);
  assert.strictEqual(r2.moovAtEnd, true);

  const f3 = buildMp4({ useCo64: true });
  const r3 = P2P.validateMp4Bytes(f3);
  assert.strictEqual(r3.ok, true, r3.reason);

  // Blob slice validator matches byte validator.
  const b2 = new Blob([f2], { type: 'audio/mp4' });
  const rb2 = await P2P.validateMp4Blob(b2);
  assert.strictEqual(rb2.ok, true, rb2.reason);
  assert.strictEqual(rb2.moovAtEnd, true);
});

test('MP4 validator rejects video, multi-track, encrypted, external refs, non-AAC-LC, truncated, bad offsets, oversized, bad magic', () => {
  assert.strictEqual(P2P.validateMp4Bytes(buildMp4({ handler: 'vide' })).code, 'non_audio_track');
  assert.strictEqual(P2P.validateMp4Bytes(buildMp4({ extraTracks: 1 })).code, 'multi_track');
  assert.strictEqual(P2P.validateMp4Bytes(buildMp4({ sampleEntryType: 'enca' })).code, 'encrypted_track');
  assert.strictEqual(P2P.validateMp4Bytes(buildMp4({ extraStblBox: box('sinf', Buffer.alloc(4)) })).code, 'encrypted_track');
  assert.strictEqual(P2P.validateMp4Bytes(buildMp4({ extraTopBox: box('pssh', Buffer.alloc(8)) })).code, 'encrypted_track');
  assert.strictEqual(P2P.validateMp4Bytes(buildMp4({ drefFlags: 0 })).code, 'external_data_ref');
  assert.strictEqual(P2P.validateMp4Bytes(buildMp4({ drefType: 'alis' })).code, 'external_data_ref');
  assert.strictEqual(P2P.validateMp4Bytes(buildMp4({ drefExtra: Buffer.from('http://evil\0') })).code, 'external_data_ref');
  assert.strictEqual(P2P.validateMp4Bytes(buildMp4({ esdsOpts: { esFlags: 0x40 } })).code, 'external_data_ref');
  assert.strictEqual(P2P.validateMp4Bytes(buildMp4({ esdsOpts: { oti: 0x6b } })).code, 'unsupported_codec'); // MP3
  assert.strictEqual(P2P.validateMp4Bytes(buildMp4({ esdsOpts: { aot: 5 } })).code, 'unsupported_codec');    // HE-AAC SBR
  assert.strictEqual(P2P.validateMp4Bytes(buildMp4({ badChunkOffset: true })).code, 'bad_sample_offsets');
  assert.strictEqual(P2P.validateMp4Bytes(buildMp4({ fragmented: true })).code, 'unsupported_container');
  assert.strictEqual(P2P.validateMp4Bytes(buildMp4({ includeMdat: false })).code, 'bad_structure');
  const full = buildMp4();
  assert.strictEqual(P2P.validateMp4Bytes(full.subarray(0, full.length - 10)).ok, false);
  assert.strictEqual(P2P.validateMp4Bytes(Buffer.from('ID3\x03\x00\x00\x00\x00\x00\x00' + 'x'.repeat(32))).code, 'invalid_magic');
  assert.strictEqual(P2P.validateMp4Bytes(Buffer.alloc(16)).code, 'truncated');
  assert.strictEqual(P2P.validateMp4Bytes(full, { maxBytes: full.length - 1 }).code, 'oversized');
});

test('LYA1 framing & receiver machine enforce ACK cadence, commitment match, ordering, truncation, 4 KiB control & 4 MiB unacked cap', async () => {
  const payload = crypto.randomBytes(1200 * 1024); // > 2 x 512 KiB ACK intervals
  const sha = crypto.createHash('sha256').update(payload).digest('hex');
  const chunkSize = P2P.MAX_DATA_PAYLOAD;
  const chunkCount = Math.ceil(payload.length / chunkSize);

  const sent = [];
  const staged = [];
  const rx = P2P.createReceiverMachine({
    expectedTransferId: 't-1',
    expectedAsset: { id: 7, sha256: sha, size: payload.length, mime: 'audio/mp4', codec: 'mp4a.40.2' },
    onControl: (_raw, obj) => sent.push(obj),
    onStageBatch: async (idx, bytes) => { staged.push({ idx, len: bytes.length }); },
  });
  assert.strictEqual(rx.start().ok, true);
  assert.strictEqual(sent[0].type, 'READY');
  assert.strictEqual(rx.handleControl(JSON.stringify({
    type: 'MANIFEST', v: 1, transfer_id: 't-1', asset_id: 7,
    sha256: sha, size: payload.length, mime: 'audio/mp4', codec: 'mp4a.40.2',
    chunk_size: chunkSize, chunk_count: chunkCount,
  })).ok, true);
  assert.strictEqual(sent[1].type, 'ACCEPT');

  for (let seq = 0; seq < chunkCount; seq++) {
    const off = seq * chunkSize;
    const part = payload.subarray(off, Math.min(payload.length, off + chunkSize));
    const frame = P2P.encodeDataFrame(seq, off, part);
    const decoded = P2P.decodeDataFrame(frame);
    assert.strictEqual(decoded.ok, true);
    assert.strictEqual(decoded.seq, seq);
    assert.strictEqual(decoded.offset, off);
    assert.strictEqual(rx.handleData(frame).ok, true);
  }
  assert.strictEqual(rx.handleControl(JSON.stringify({
    type: 'END', v: 1, transfer_id: 't-1', sha256: sha, size: payload.length, chunk_count: chunkCount,
  })).ok, true);
  const vr = await rx.verify();
  assert.strictEqual(vr.ok, true, vr.reason);
  assert.strictEqual(vr.sha256, sha);
  assert.strictEqual(rx.sendVerified().ok, true);
  const acks = sent.filter((m) => m.type === 'ACK');
  assert.ok(acks.length >= 3, 'expected >= 3 cumulative ACKs (2 x 512 KiB + final)');
  assert.strictEqual(acks[acks.length - 1].ack_bytes, payload.length);
  assert.strictEqual(sent[sent.length - 1].type, 'VERIFIED');
  assert.strictEqual(staged.reduce((a, b) => a + b.len, 0), payload.length);

  // Reject duplicate/gap/overflow/forbidden path/oversized control/bad digest.
  const makeRx = (opts = {}) => P2P.createReceiverMachine(Object.assign({
    expectedTransferId: 't-2',
    expectedAsset: { id: 9, sha256: sha, size: 1000, mime: 'audio/mp4', codec: 'mp4a.40.2' },
    onStageBatch: () => new Promise(() => {}), // never ack
  }, opts));

  const rxBadCtrl = makeRx();
  rxBadCtrl.start();
  assert.strictEqual(rxBadCtrl.handleControl('{"pad":"' + 'x'.repeat(4100) + '"}').ok, false);

  const rxPath = makeRx();
  rxPath.start();
  assert.strictEqual(rxPath.handleControl(JSON.stringify({
    type: 'MANIFEST', v: 1, transfer_id: 't-2', asset_id: 9, sha256: sha, size: 1000,
    mime: 'audio/mp4', codec: 'mp4a.40.2', chunk_size: 500, chunk_count: 2, filename: '/etc/passwd',
  })).ok, false);

  const rxOrder = makeRx();
  rxOrder.start();
  rxOrder.handleControl(JSON.stringify({
    type: 'MANIFEST', v: 1, transfer_id: 't-2', asset_id: 9, sha256: sha, size: 1000,
    mime: 'audio/mp4', codec: 'mp4a.40.2', chunk_size: 500, chunk_count: 2,
  }));
  assert.strictEqual(rxOrder.handleData(P2P.encodeDataFrame(1, 500, new Uint8Array(500))).ok, false);

  // Unacked 4 MiB ceiling test.
  const bigSize = 5 * 1024 * 1024;
  const rxCap = makeRx({
    expectedAsset: { id: 9, sha256: sha, size: bigSize, mime: 'audio/mp4', codec: 'mp4a.40.2' },
  });
  rxCap.start();
  rxCap.handleControl(JSON.stringify({
    type: 'MANIFEST', v: 1, transfer_id: 't-2', asset_id: 9, sha256: sha, size: bigSize,
    mime: 'audio/mp4', codec: 'mp4a.40.2', chunk_size: 16368, chunk_count: Math.ceil(bigSize / 16368),
  }));
  let hitCap = false;
  for (let s = 0; s * 16368 < bigSize; s++) {
    const off = s * 16368;
    const len = Math.min(16368, bigSize - off);
    const res = rxCap.handleData(P2P.encodeDataFrame(s, off, new Uint8Array(len)));
    if (!res.ok) { hitCap = /4 MiB/.test(res.reason); break; }
  }
  assert.strictEqual(hitCap, true, 'must reject exceeding 4 MiB unacked cap');

  // Bad magic rejected.
  const badMagic = P2P.encodeDataFrame(0, 0, new Uint8Array(10));
  badMagic[0] = 0x00;
  assert.strictEqual(P2P.decodeDataFrame(badMagic).ok, false);
});

test('ICE sanitizer, SDP validator, and getStats direct-pair inspector enforce no-TURN rules', () => {
  const ice = P2P.sanitizeIceServers([
    { urls: ['stun:stun.example:3478', 'turn:relay.example:3478', 'turns:relay.example:5349', 'stuns:s.example'] },
    { urls: 'stun:cred.example:3478', username: 'u', credential: 'p' },
    { urls: 'stun:user@bad.example:3478' },
  ]);
  assert.deepStrictEqual(ice, [{ urls: ['stun:stun.example:3478', 'stuns:s.example'] }]);

  const fp = Array(32).fill('AA').join(':');
  const uuidLocal = '550e8400-e29b-41d4-a716-446655440000.local';
  const baseSdp = (extra = '') => [
    'v=0',
    'o=- 1 2 IN IP4 127.0.0.1',
    's=-',
    't=0 0',
    'm=application 9 UDP/DTLS/SCTP webrtc-datachannel',
    'a=fingerprint:sha-256 ' + fp,
    'a=sctp-port:5000',
    'a=candidate:1 1 udp 2122260223 ' + uuidLocal + ' 54321 typ host',
    'a=candidate:2 1 udp 1686052607 203.0.113.10 54322 typ srflx raddr 192.0.2.2 rport 54321',
    extra,
  ].filter(Boolean).join('\r\n') + '\r\n';

  assert.strictEqual(P2P.validateSdp(baseSdp()).ok, true);
  assert.strictEqual(P2P.validateSdp(baseSdp('a=candidate:3 1 udp 16777215 198.51.100.1 9999 typ relay')).ok, false);
  assert.strictEqual(P2P.validateSdp(baseSdp('a=candidate:3 1 udp 16777215 198.51.100.1 9999 typ prflx')).ok, false);
  assert.strictEqual(P2P.validateSdp(baseSdp('m=audio 9 UDP/TLS/RTP/SAVPF 111')).ok, false);
  assert.strictEqual(P2P.validateSdp(baseSdp('m=video 9 UDP/TLS/RTP/SAVPF 96')).ok, false);
  assert.strictEqual(P2P.validateSdp(baseSdp('a=x:' + 'z'.repeat(17000))).ok, false);

  const mkStats = (lt, rt) => new Map([
    ['t1', { id: 't1', type: 'transport', selectedCandidatePairId: 'p1' }],
    ['p1', { id: 'p1', type: 'candidate-pair', localCandidateId: 'l1', remoteCandidateId: 'r1' }],
    ['l1', { id: 'l1', type: 'local-candidate', candidateType: lt }],
    ['r1', { id: 'r1', type: 'remote-candidate', candidateType: rt }],
  ]);
  assert.strictEqual(P2P.inspectDirectStats(mkStats('host', 'host')).ok, true);
  assert.strictEqual(P2P.inspectDirectStats(mkStats('srflx', 'prflx')).ok, true);
  assert.strictEqual(P2P.inspectDirectStats(mkStats('relay', 'host')).ok, false);
  assert.strictEqual(P2P.inspectDirectStats(mkStats('host', 'relay')).ok, false);
  assert.strictEqual(P2P.inspectDirectStats(mkStats('unknown', 'host')).ok, false);
  assert.strictEqual(P2P.inspectDirectStats(new Map()).ok, false);
});

test('normOutcome maps internal labels strictly onto Stage 1 AUDIO_SIGNAL_OUTCOMES', () => {
  const allowed = new Set(['verified', 'cancelled', 'rejected', 'timeout', 'failed', 'dropped', 'completed']);
  for (const raw of ['verified', 'completed', 'cancelled', 'leave', 'removed', 'retry', 'restart', 'purged',
    'sign_out', 'detached', 'widget_swapped', 'widget_ended', 'rejected', 'sender_cancelled', 'source_offline',
    'denied', 'timeout', 'setup_timeout', 'stall_timeout', 'answer_timeout', 'dropped', 'failed', 'unexpected_xyz']) {
    const out = P2P.normOutcome(raw);
    assert.ok(allowed.has(out), `${raw} -> ${out}`);
  }
  assert.strictEqual(P2P.normOutcome('setup_timeout'), 'timeout');
  assert.strictEqual(P2P.normOutcome('retry'), 'cancelled');
  assert.strictEqual(P2P.normOutcome('sender_cancelled'), 'rejected');
  assert.strictEqual(P2P.normOutcome('unexpected_xyz'), 'failed');
});

test('IndexedDB cache handles naming, orphan staging cleanup, atomic commit, LRU budget, quota fallback, corruption, delete & purge', async () => {
  const idb = createMockIDB({ quotaBytes: 2500 });
  const hints = [];
  const store = P2P.createCacheStore({
    indexedDB: idb,
    origin: 'http://127.0.0.1:8080',
    principalId: 42,
    budgetBytes: 1800,
    onWidgetChange: (_pid, mid, on) => hints.push([mid, on]),
  });
  assert.match(store.dbName, /^lyra-audio-v1-[0-9a-f]{16}-42$/);
  const otherDb = P2P.dbNameFor('http://127.0.0.1:8080', 99);
  assert.notStrictEqual(store.dbName, otherDb);

  const shaA = P2P.sha256Hex('aaa');
  const shaB = P2P.sha256Hex('bbb');
  const metaA = { org: 'o', principalId: 42, convId: 1, messageId: 10, assetId: 1, sha256: shaA, title: 'A' };
  const metaB = { org: 'o', principalId: 42, convId: 1, messageId: 11, assetId: 2, sha256: shaB, title: 'B' };

  await store.putStageChunk('tr-1', 0, new Uint8Array(100));
  assert.strictEqual(idb.getRawStore(store.dbName, 'staging').size, 1);

  const c1 = await store.commitVerified({ meta: metaA, blob: new Blob([new Uint8Array(1000)], { type: 'audio/mp4' }), transferId: 'tr-1' });
  assert.strictEqual(c1.stored, true);
  assert.strictEqual(idb.getRawStore(store.dbName, 'staging').size, 0, 'staging swept atomically on commit');

  const hitA = await store.getVerified({ ...metaA, size: 1000 });
  assert.strictEqual(hitA.hit, true);

  // Committing B (1000 B) exceeds 1800 B budget -> evicts A.
  const c2 = await store.commitVerified({ meta: metaB, blob: new Blob([new Uint8Array(1000)], { type: 'audio/mp4' }), transferId: 'tr-2' });
  assert.strictEqual(c2.stored, true);
  assert.strictEqual((await store.getVerified(metaA)).hit, false, 'LRU evicted A');
  assert.strictEqual((await store.getVerified(metaB)).hit, true);

  // Corrupt entry is detected and deleted.
  const rawAssets = idb.getRawStore(store.dbName, 'assets');
  rawAssets.get(c2.key).size = 9999;
  const badHit = await store.getVerified(metaB);
  assert.strictEqual(badHit.hit, false);
  assert.strictEqual(badHit.corrupt, true);
  assert.strictEqual(rawAssets.size, 0);

  // Quota exceeded fallback returns stored:false, quotaFallback:true.
  const big = await store.commitVerified({
    meta: metaA,
    blob: new Blob([new Uint8Array(3000)], { type: 'audio/mp4' }),
    transferId: 'tr-3',
  });
  assert.strictEqual(big.stored, false);
  assert.strictEqual(big.quotaFallback, true);

  // Delete for widget & purgeDatabase.
  await store.commitVerified({ meta: metaA, blob: new Blob([new Uint8Array(400)]), transferId: 'tr-4' });
  assert.strictEqual(await store.totalBytes(), 400);
  await store.deleteForWidget(10);
  assert.strictEqual(await store.totalBytes(), 0);
  await store.purgeDatabase();
  assert.ok(idb.deleted().includes(store.dbName));
  assert.ok(hints.length > 0);

  // Unavailable IndexedDB fallback.
  const noIdbStore = P2P.createCacheStore({ indexedDB: null, origin: 'http://x', principalId: 1 });
  const fb = await noIdbStore.commitVerified({ meta: metaA, blob: new Blob([new Uint8Array(10)]), transferId: 'tr-5' });
  assert.strictEqual(fb.stored, false);
  assert.strictEqual(fb.quotaFallback, true);
});

test('commitVerified serializes soft cache budget checks via navigator.locks and local queue fallback', async () => {
  const mkLockQueue = () => {
    const chains = new Map();
    const calls = [];
    let inFlight = 0;
    let maxInFlight = 0;
    return {
      calls,
      getMaxInFlight: () => maxInFlight,
      request: async (name, opts, fn) => {
        calls.push({ name, mode: opts && opts.mode });
        const prev = chains.get(name) || Promise.resolve();
        let release;
        const gate = new Promise((r) => { release = r; });
        chains.set(name, prev.then(() => gate));
        await prev;
        inFlight++;
        if (inFlight > maxInFlight) maxInFlight = inFlight;
        try {
          return await fn();
        } finally {
          inFlight--;
          release();
        }
      },
    };
  };

  // 1. Exclusive lock prevents two simultaneous 960 B commits + 960 B existing from exceeding 2560 B budget.
  const idb1 = createMockIDB();
  const locks = mkLockQueue();
  const storeA = P2P.createCacheStore({ indexedDB: idb1, origin: 'http://127.0.0.1:8080', principalId: 7, budgetBytes: 2560, locks });
  const storeB = P2P.createCacheStore({ indexedDB: idb1, origin: 'http://127.0.0.1:8080', principalId: 7, budgetBytes: 2560, locks });
  const mkMeta = (mid, id, tag) => ({ org: 'o', principalId: 7, convId: 1, messageId: mid, assetId: id, sha256: P2P.sha256Hex(tag), title: tag });
  const mkBlob = () => new Blob([new Uint8Array(960)], { type: 'audio/mp4' });
  await storeA.commitVerified({ meta: mkMeta(1, 1, 'pre'), blob: mkBlob(), transferId: 'p0' });
  await Promise.all([
    storeA.commitVerified({ meta: mkMeta(2, 2, 'c1'), blob: mkBlob(), transferId: 'p1' }),
    storeB.commitVerified({ meta: mkMeta(3, 3, 'c2'), blob: mkBlob(), transferId: 'p2' }),
  ]);
  assert.strictEqual(await storeA.totalBytes(), 1920);
  assert.strictEqual(locks.getMaxInFlight(), 1);
  assert.ok(locks.calls.every((c) => c.name === 'lyra-audio-cache-' + storeA.dbName && c.mode === 'exclusive'));

  // 2. Fallback local queue when navigator.locks is unavailable.
  const idb2 = createMockIDB();
  const fbA = P2P.createCacheStore({ indexedDB: idb2, origin: 'http://127.0.0.1:8080', principalId: 8, budgetBytes: 2560, locks: null });
  const fbB = P2P.createCacheStore({ indexedDB: idb2, origin: 'http://127.0.0.1:8080', principalId: 8, budgetBytes: 2560, locks: null });
  const mkMeta8 = (mid, id, tag) => ({ org: 'o', principalId: 8, convId: 1, messageId: mid, assetId: id, sha256: P2P.sha256Hex(tag), title: tag });
  await fbA.commitVerified({ meta: mkMeta8(1, 1, 'pre8'), blob: mkBlob(), transferId: 'q0' });
  await Promise.all([
    fbA.commitVerified({ meta: mkMeta8(2, 2, 'c18'), blob: mkBlob(), transferId: 'q1' }),
    fbB.commitVerified({ meta: mkMeta8(3, 3, 'c28'), blob: mkBlob(), transferId: 'q2' }),
  ]);
  assert.strictEqual(await fbA.totalBytes(), 1920);

  // 3. Fallback local queue when locks.request rejects before running callback (e.g. SecurityError).
  const idb3 = createMockIDB();
  const denyLocks = { request: () => Promise.reject(Object.assign(new Error('denied'), { name: 'SecurityError' })) };
  const rejA = P2P.createCacheStore({ indexedDB: idb3, origin: 'http://127.0.0.1:8080', principalId: 9, budgetBytes: 2560, locks: denyLocks });
  const rejB = P2P.createCacheStore({ indexedDB: idb3, origin: 'http://127.0.0.1:8080', principalId: 9, budgetBytes: 2560, locks: denyLocks });
  const mkMeta9 = (mid, id, tag) => ({ org: 'o', principalId: 9, convId: 1, messageId: mid, assetId: id, sha256: P2P.sha256Hex(tag), title: tag });
  await rejA.commitVerified({ meta: mkMeta9(1, 1, 'pre9'), blob: mkBlob(), transferId: 'r0' });
  await Promise.all([
    rejA.commitVerified({ meta: mkMeta9(2, 2, 'c19'), blob: mkBlob(), transferId: 'r1' }),
    rejB.commitVerified({ meta: mkMeta9(3, 3, 'c29'), blob: mkBlob(), transferId: 'r2' }),
  ]);
  assert.strictEqual(await rejA.totalBytes(), 1920);
});

test('commitVerified aborts cancelled/replaced writes queued behind Web Locks or local queue fallback without evicting or writing', async () => {
  const mkBlob = (n = 960) => new Blob([new Uint8Array(n)], { type: 'audio/mp4' });
  const mkMeta = (pid, mid, id, tag) => ({
    org: 'o', principalId: pid, convId: 1, messageId: mid, assetId: id, sha256: P2P.sha256Hex(tag), title: tag,
  });

  // 9a. Web Locks: cancelled write queued behind held exclusive lock neither evicts nor writes.
  const idbA = createMockIDB();
  const hintsA = [];
  let releaseGateA;
  let lockEnteredA;
  const lockReadyA = new Promise((r) => { lockEnteredA = r; });
  const gateA = new Promise((r) => { releaseGateA = r; });
  const chainsA = new Map();
  const locksA = {
    request: async (name, _opts, fn) => {
      const prev = chainsA.get(name) || Promise.resolve();
      let rel;
      const mine = new Promise((r) => { rel = r; });
      chainsA.set(name, prev.then(() => mine));
      await prev;
      try { return await fn(); } finally { rel(); }
    },
  };
  const storeA = P2P.createCacheStore({
    indexedDB: idbA, origin: 'http://127.0.0.1:8080', principalId: 11, budgetBytes: 1500, locks: locksA,
    onWidgetChange: (_pid, mid, on) => hintsA.push([mid, on]),
  });
  const mA1 = mkMeta(11, 1, 1, 'keepA');
  const mA2 = mkMeta(11, 2, 2, 'dropA');
  await storeA.commitVerified({ meta: mA1, blob: mkBlob(960), transferId: 'a1' });
  const holdA = locksA.request('lyra-audio-cache-' + storeA.dbName, { mode: 'exclusive' }, async () => {
    lockEnteredA();
    await gateA;
  });
  await lockReadyA;
  let staleA2 = false;
  const queuedA2 = storeA.commitVerified({ meta: mA2, blob: mkBlob(960), transferId: 'a2', isStale: () => staleA2 });
  staleA2 = true;
  releaseGateA();
  await holdA;
  const resA2 = await queuedA2;
  assert.deepStrictEqual(resA2, { stored: false, cancelled: true });
  assert.strictEqual((await storeA.getVerified(mA1)).hit, true, 'existing cached asset must not be evicted');
  assert.strictEqual((await storeA.getVerified(mA2)).hit, false, 'cancelled write must not be stored');
  assert.strictEqual(hintsA.some(([mid]) => mid === 2), false, 'onWidgetChange must not fire for cancelled write');

  // Fresh store with open() spy: cancelling while queued behind Web Lock never calls idb.open().
  let openCalls = 0;
  const baseIdb = createMockIDB();
  const spyIdb = { ...baseIdb, open: (...args) => { openCalls++; return baseIdb.open(...args); } };
  let relSpy;
  let spyEntered;
  const spyReady = new Promise((r) => { spyEntered = r; });
  const spyGate = new Promise((r) => { relSpy = r; });
  const chainsSpy = new Map();
  const locksSpy = {
    request: async (name, _opts, fn) => {
      const prev = chainsSpy.get(name) || Promise.resolve();
      let rel;
      const mine = new Promise((r) => { rel = r; });
      chainsSpy.set(name, prev.then(() => mine));
      await prev;
      try { return await fn(); } finally { rel(); }
    },
  };
  const storeSpy = P2P.createCacheStore({ indexedDB: spyIdb, origin: 'http://127.0.0.1:8080', principalId: 12, budgetBytes: 1500, locks: locksSpy });
  const holdSpy = locksSpy.request('lyra-audio-cache-' + storeSpy.dbName, { mode: 'exclusive' }, async () => {
    spyEntered();
    await spyGate;
  });
  await spyReady;
  let staleSpy = false;
  const qSpy = storeSpy.commitVerified({ meta: mkMeta(12, 5, 5, 'neverOpen'), blob: mkBlob(100), transferId: 's1', isStale: () => staleSpy });
  staleSpy = true;
  relSpy();
  await holdSpy;
  assert.deepStrictEqual(await qSpy, { stored: false, cancelled: true });
  assert.strictEqual(openCalls, 0, 'cancelled queued commit must not call indexedDB.open()');

  const attachOnSuccess = (req, wrapFn) => {
    let userFn = null;
    Object.defineProperty(req, 'onsuccess', {
      configurable: true,
      get: () => userFn ? () => wrapFn(req, userFn) : null,
      set: (fn) => { userFn = fn; },
    });
  };

  // 9b. Local promise-queue fallback (locks: null): pause commit 1 mid-IDB write, cancel commit 2 while queued.
  const baseIdbB = createMockIDB();
  let pauseNextAssetsPut = false;
  let releasePutB;
  let putEnteredB;
  const putReadyB = new Promise((r) => { putEnteredB = r; });
  const putGateB = new Promise((r) => { releasePutB = r; });
  const pausedIdbB = {
    ...baseIdbB,
    open(name) {
      const req = baseIdbB.open(name);
      attachOnSuccess(req, (rq, userFn) => {
        const db = rq.result;
        const origTx = db.transaction.bind(db);
        db.transaction = (names, mode) => {
          const tx = origTx(names, mode);
          const origStore = tx.objectStore.bind(tx);
          tx.objectStore = (sname) => {
            const st = origStore(sname);
            if (sname === 'assets' && pauseNextAssetsPut) {
              const origPut = st.put.bind(st);
              st.put = (val) => {
                if (pauseNextAssetsPut) {
                  pauseNextAssetsPut = false;
                  const r = { result: undefined, error: null, onsuccess: null, onerror: null };
                  putEnteredB();
                  putGateB.then(() => {
                    const inner = origPut(val);
                    inner.onsuccess = () => { r.result = inner.result; r.onsuccess && r.onsuccess(); };
                    inner.onerror = () => { r.error = inner.error; r.onerror && r.onerror(); };
                  });
                  return r;
                }
                return origPut(val);
              };
            }
            return st;
          };
          return tx;
        };
        userFn && userFn();
      });
      return req;
    },
  };
  const fb1 = P2P.createCacheStore({ indexedDB: pausedIdbB, origin: 'http://127.0.0.1:8080', principalId: 13, budgetBytes: 1500, locks: null });
  const fb2 = P2P.createCacheStore({ indexedDB: pausedIdbB, origin: 'http://127.0.0.1:8080', principalId: 13, budgetBytes: 1500, locks: null });
  const mB1 = mkMeta(13, 1, 1, 'fbKeep');
  const mB2 = mkMeta(13, 2, 2, 'fbDrop');
  // Pre-open fb1 so open() succeeds before pausing put.
  await fb1.totalBytes();
  pauseNextAssetsPut = true;
  const cB1 = fb1.commitVerified({ meta: mB1, blob: mkBlob(960), transferId: 'b1' });
  await putReadyB;
  let staleB2 = false;
  const cB2 = fb2.commitVerified({ meta: mB2, blob: mkBlob(960), transferId: 'b2', isStale: () => staleB2 });
  staleB2 = true;
  releasePutB();
  const rB1 = await cB1;
  const rB2 = await cB2;
  assert.strictEqual(rB1.stored, true);
  assert.deepStrictEqual(rB2, { stored: false, cancelled: true });
  assert.strictEqual((await fb1.getVerified(mB1)).hit, true, 'fallback commit 1 must stay cached');
  assert.strictEqual((await fb1.getVerified(mB2)).hit, false, 'cancelled fallback commit 2 must not be stored');

  // 9c. Quota-retry cancellation: flip isStale inside first QuotaExceededError so aggressive retry aborts without evicting.
  const baseIdbC = createMockIDB({ quotaBytes: 1500 });
  let staleC2 = false;
  let injectedQuota = false;
  const quotaIdbC = {
    ...baseIdbC,
    open(name) {
      const req = baseIdbC.open(name);
      attachOnSuccess(req, (rq, userFn) => {
        const db = rq.result;
        const origTx = db.transaction.bind(db);
        db.transaction = (names, mode) => {
          const tx = origTx(names, mode);
          const origStore = tx.objectStore.bind(tx);
          tx.objectStore = (sname) => {
            const st = origStore(sname);
            if (sname === 'assets' && injectedQuota) {
              const origPut = st.put.bind(st);
              st.put = (val) => {
                if (injectedQuota) {
                  injectedQuota = false;
                  staleC2 = true;
                  const err = new Error('Quota exceeded');
                  err.name = 'QuotaExceededError';
                  const r = { result: undefined, error: err, onsuccess: null, onerror: null };
                  queueMicrotask(() => {
                    r.onerror && r.onerror();
                    tx.error = err;
                    tx.onerror && tx.onerror();
                    tx.onabort && tx.onabort();
                  });
                  return r;
                }
                return origPut(val);
              };
            }
            return st;
          };
          return tx;
        };
        userFn && userFn();
      });
      return req;
    },
  };
  const storeC = P2P.createCacheStore({ indexedDB: quotaIdbC, origin: 'http://127.0.0.1:8080', principalId: 14, budgetBytes: 2500, locks: null });
  const mC1 = mkMeta(14, 1, 1, 'qKeep');
  const mC2 = mkMeta(14, 2, 2, 'qDrop');
  await storeC.commitVerified({ meta: mC1, blob: mkBlob(960), transferId: 'c1' });
  injectedQuota = true;
  const rC2 = await storeC.commitVerified({ meta: mC2, blob: mkBlob(960), transferId: 'c2', isStale: () => staleC2 });
  assert.deepStrictEqual(rC2, { stored: false, cancelled: true });
  assert.strictEqual((await storeC.getVerified(mC1)).hit, true, 'quota retry must not evict existing asset when cancelled');
  assert.strictEqual((await storeC.getVerified(mC2)).hit, false, 'cancelled quota retry must not write asset');
});

test('Task #377 Stage 2: transfer-scoped orphan staging cleanup preserves active cross-tab transfers (Web Locks & TTL fallback)', async () => {
  // 1. Web Locks path: Tab A holds exclusive stage lock on tx-live while tx-orphan is unowned.
  const idb1 = createMockIDB();
  const heldLocks = new Set();
  const mkLocks = () => ({
    request: async (name, opts, fn) => {
      if (opts && opts.ifAvailable) {
        if (heldLocks.has(name)) return fn(null);
        heldLocks.add(name);
        try { return await fn({ name }); }
        finally { heldLocks.delete(name); }
      }
      if (heldLocks.has(name)) return undefined;
      heldLocks.add(name);
      try { return await fn({ name }); }
      finally { heldLocks.delete(name); }
    },
  });
  const tabA = P2P.createCacheStore({ indexedDB: idb1, origin: 'http://127.0.0.1:8080', principalId: 77, locks: mkLocks(), tabId: 'tab-a' });
  const tabB = P2P.createCacheStore({ indexedDB: idb1, origin: 'http://127.0.0.1:8080', principalId: 77, locks: mkLocks(), tabId: 'tab-b' });

  await tabA.putStageChunk('tx-live', 0, new Uint8Array(64));
  // Seed an unowned orphan row (simulating a crashed tab whose lock was released).
  const stagingMap = idb1.getRawStore(tabA.dbName, 'staging');
  stagingMap.set('tx-orphan:000000', {
    stageKey: 'tx-orphan:000000',
    transferId: 'tx-orphan',
    batchIdx: 0,
    bytes: new Uint8Array(32),
    updatedAt: Date.now() - 1000,
    ownerTabId: 'tab-dead',
  });
  assert.strictEqual(stagingMap.size, 2);

  // Tab B opens DB (runs sweepOrphanStaging) -> tx-orphan removed, tx-live preserved intact!
  await tabB.open();
  assert.strictEqual(stagingMap.size, 1, 'Tab B open must only remove unowned orphan staging rows');
  assert.ok(stagingMap.has('tx-live:000000'), 'Tab A active staging row must survive Tab B open');

  // Committing tx-live cleans its own staging row and releases its stage lock.
  const meta = { org: 'o', principalId: 77, convId: 1, messageId: 100, assetId: 1, sha256: P2P.sha256Hex('live'), title: 'Live' };
  const cr = await tabA.commitVerified({ meta, blob: new Blob([new Uint8Array(64)], { type: 'audio/mp4' }), transferId: 'tx-live' });
  assert.strictEqual(cr.stored, true);
  assert.strictEqual(stagingMap.size, 0);
  assert.strictEqual(heldLocks.size, 0, 'stage lock must be released after commit');

  // 2. Fallback path without Web Locks: TTL preserves fresh foreign transfer, cleans stale orphan & dead own-tab row.
  const idb2 = createMockIDB();
  const fbA = P2P.createCacheStore({ indexedDB: idb2, origin: 'http://127.0.0.1:8080', principalId: 88, locks: null, tabId: 'fb-a', orphanTtlMs: 5000 });
  const fbB = P2P.createCacheStore({ indexedDB: idb2, origin: 'http://127.0.0.1:8080', principalId: 88, locks: null, tabId: 'fb-b', orphanTtlMs: 5000 });
  await fbA.open();
  const fbStage = idb2.getRawStore(fbA.dbName, 'staging');
  const now = Date.now();
  fbStage.set('tx-fresh:000000', { stageKey: 'tx-fresh:000000', transferId: 'tx-fresh', batchIdx: 0, bytes: new Uint8Array(8), updatedAt: now - 500, ownerTabId: 'fb-a' });
  fbStage.set('tx-stale:000000', { stageKey: 'tx-stale:000000', transferId: 'tx-stale', batchIdx: 0, bytes: new Uint8Array(8), updatedAt: now - 9000, ownerTabId: 'fb-c' });
  fbStage.set('tx-own-dead:000000', { stageKey: 'tx-own-dead:000000', transferId: 'tx-own-dead', batchIdx: 0, bytes: new Uint8Array(8), updatedAt: now - 100, ownerTabId: 'fb-b' });
  await fbB.open();
  assert.deepStrictEqual(Array.from(fbStage.keys()), ['tx-fresh:000000'], 'TTL fallback keeps fresh cross-tab transfer and removes stale & dead own-tab rows');

  // 3. Mixed mode (Task #377 R2 #3669): Tab A falls back after locks.request rejects; Tab B opens with working Web Locks.
  const idb3 = createMockIDB();
  const mixedHeld = new Set();
  const rejectingLocks = { request: async () => { throw new Error('locks rejected'); } };
  const workingLocks = {
    request: async (name, opts, fn) => {
      if (opts && opts.ifAvailable) {
        if (mixedHeld.has(name)) return fn(null);
        mixedHeld.add(name);
        try { return await fn({ name }); }
        finally { mixedHeld.delete(name); }
      }
      if (mixedHeld.has(name)) return undefined;
      mixedHeld.add(name);
      try { return await fn({ name }); }
      finally { mixedHeld.delete(name); }
    },
  };
  const mixA = P2P.createCacheStore({ indexedDB: idb3, origin: 'http://127.0.0.1:8080', principalId: 99, locks: rejectingLocks, tabId: 'mix-a', orphanTtlMs: 5000 });
  const mixB = P2P.createCacheStore({ indexedDB: idb3, origin: 'http://127.0.0.1:8080', principalId: 99, locks: workingLocks, tabId: 'mix-b', orphanTtlMs: 5000 });
  await mixA.putStageChunk('tx-fb-fresh', 0, new Uint8Array(24));
  const mixStage = idb3.getRawStore(mixA.dbName, 'staging');
  assert.strictEqual(mixStage.get('tx-fb-fresh:000000').leaseMode, 'ttl', 'rejected lock writer records ttl leaseMode');
  const mNow = Date.now();
  mixStage.set('tx-fb-stale:000000', { stageKey: 'tx-fb-stale:000000', transferId: 'tx-fb-stale', batchIdx: 0, bytes: new Uint8Array(8), updatedAt: mNow - 9000, ownerTabId: 'mix-dead', leaseMode: 'ttl' });
  mixStage.set('tx-wl-orphan:000000', { stageKey: 'tx-wl-orphan:000000', transferId: 'tx-wl-orphan', batchIdx: 0, bytes: new Uint8Array(8), updatedAt: mNow - 200, ownerTabId: 'mix-dead', leaseMode: 'web_lock' });
  await mixB.open();
  assert.deepStrictEqual(Array.from(mixStage.keys()), ['tx-fb-fresh:000000'], 'Web Locks sweep must preserve fresh fallback ttl lease while sweeping stale ttl and unheld web_lock rows');
});

test('Task #377 Stage 2: scoped stopAllPlayback/resumeCards, single audible player, and playback intent fence', async () => {
  // Minimal DOM + Audio mock inside Node to exercise LyraWidgetP2P.create() directly.
  const mkEl = (tag) => {
    const kids = [];
    const listeners = new Map();
    const attrs = {};
    const node = {
      tagName: String(tag || 'DIV').toUpperCase(),
      isConnected: true,
      hidden: false,
      disabled: false,
      dataset: {},
      style: {},
      classList: {
        _s: new Set(),
        add(...xs) { xs.forEach((x) => this._s.add(x)); },
        remove(...xs) { xs.forEach((x) => this._s.delete(x)); },
        contains(x) { return this._s.has(x); },
      },
      className: '',
      textContent: '',
      parentNode: null,
      paused: true,
      currentTime: 0,
      duration: 60,
      readyState: 2,
      preload: '',
      src: '',
      append(...xs) { xs.forEach((x) => { if (x) { x.parentNode = node; kids.push(x); } }); },
      replaceChildren(...xs) { kids.length = 0; this.append(...xs); },
      setAttribute(k, v) { attrs[k] = String(v); },
      getAttribute(k) { return attrs[k]; },
      removeAttribute(k) { delete attrs[k]; if (k === 'src') node.src = ''; },
      addEventListener(t, fn) { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
      removeEventListener() {},
      dispatchEvent(ev) { (listeners.get(ev.type) || []).forEach((fn) => fn(ev)); },
      contains(target) { return target === node || kids.some((k) => k && k.contains && k.contains(target)); },
      querySelector() { return null; },
      canPlayType() { return 'probably'; },
      load() {},
      play() {
        node.paused = false;
        if (globalThis.__deferNextPlay) {
          const fn = globalThis.__deferNextPlay;
          globalThis.__deferNextPlay = null;
          return new Promise((resolve) => { fn(resolve, node); });
        }
        node.dispatchEvent({ type: 'play' });
        return Promise.resolve();
      },
      pause() { const was = !node.paused; node.paused = true; if (was) node.dispatchEvent({ type: 'pause' }); },
      getClientRects() { return [{ width: 10, height: 10 }]; },
    };
    return node;
  };
  const prevDoc = globalThis.document;
  const prevUrl = globalThis.URL;
  const prevLoc = globalThis.location;
  let blobSeq = 0;
  globalThis.document = {
    activeElement: null,
    createElement: (t) => mkEl(t),
    createElementNS: (_ns, t) => mkEl(t),
  };
  globalThis.location = { origin: 'http://127.0.0.1:8080' };
  globalThis.URL = {
    createObjectURL: () => 'blob:mock/' + (++blobSeq),
    revokeObjectURL: () => {},
  };
  const origIndexedDB = globalThis.indexedDB;
  const mockIdb = createMockIDB();
  globalThis.indexedDB = mockIdb;
  const sha1 = P2P.sha256Hex('asset-1');
  const sha2 = P2P.sha256Hex('asset-2');
  let holdMeta2;
  const meta2Gate = new Promise((r) => { holdMeta2 = r; });
  const events = [];
  let apiCalls = 0;
  try {
    const ui = P2P.create({
      viewerId: () => 5,
      convId: () => 99,
      orgKey: () => 'http://127.0.0.1:8080',
      isGuest: () => false,
      accountGen: () => 1,
      onAudioChange: (k, snap) => events.push([k, snap ? snap.playing : null, snap ? snap.state : null]),
      api: async (_m, path) => {
        apiCalls++;
        if (path.includes('/messages/10/')) {
          return { ice_servers: [], can_transfer: true, assets: [{ id: 1, sha256: sha1, size: 120, mime: 'audio/mp4', codec: 'mp4a.40.2', duration_ms: 60000, title: 'One', source_online: true }] };
        }
        if (path.includes('/messages/20/')) {
          await meta2Gate;
          return { ice_servers: [], can_transfer: true, assets: [{ id: 2, sha256: sha2, size: 120, mime: 'audio/mp4', codec: 'mp4a.40.2', duration_ms: 60000, title: 'Two', source_online: true }] };
        }
        if (path.includes('/messages/30/')) {
          return { ice_servers: [], can_transfer: true, assets: [{ id: 3, sha256: sha1, size: 120, mime: 'audio/mp4', codec: 'mp4a.40.2', duration_ms: 60000, title: 'Inline', source_online: true }] };
        }
        throw new Error('unexpected path ' + path);
      },
    });
    const mkW = (mid, convId, staged) => ({ key: 'local:' + mid, mid, convId, staged, m: { conversation_id: convId }, card: mkEl('div'), audioHost: mkEl('div') });
    const w1 = mkW(10, 11, true);
    const w2 = mkW(20, 12, true);
    const w3 = mkW(30, 99, false);

    // Pre-seed caches for w1, w2, and w3 so play resolves via cache hit cleanly.
    const cs = P2P.createCacheStore({ indexedDB: mockIdb, origin: 'http://127.0.0.1:8080', principalId: 5 });
    await cs.commitVerified({ meta: { org: 'http://127.0.0.1:8080', principalId: 5, convId: 11, messageId: 10, assetId: 1, sha256: sha1, title: 'One' }, blob: new Blob([new Uint8Array(120)], { type: 'audio/mp4' }), transferId: 's1' });
    await cs.commitVerified({ meta: { org: 'http://127.0.0.1:8080', principalId: 5, convId: 12, messageId: 20, assetId: 2, sha256: sha2, title: 'Two' }, blob: new Blob([new Uint8Array(120)], { type: 'audio/mp4' }), transferId: 's2' });
    await cs.commitVerified({ meta: { org: 'http://127.0.0.1:8080', principalId: 5, convId: 99, messageId: 30, assetId: 3, sha256: sha1, title: 'Inline' }, blob: new Blob([new Uint8Array(120)], { type: 'audio/mp4' }), transferId: 's3' });

    await ui.present(w1, 1);
    await ui.present(w3, 3);
    await ui.play(w1, 1);
    assert.strictEqual(ui.getAudibleKey(), 'local:10');
    assert.strictEqual(ui.getControllerState('local:10').playing, true);

    // Scoped leave exempts staged local:10 while suspending inline local:30.
    ui.stopAllPlayback('leave', new Set(['local:10', 'local:20']));
    assert.strictEqual(ui.getControllerState('local:10').playing, true, 'staged w1 keeps playing on leave');
    assert.strictEqual(ui.getControllerState('local:30').playing, false, 'inline w3 suspends on leave');

    // resumeCards with exempt skips staged w1 (no extra API call) and resumes inline w3.
    const callsBeforeResume = apiCalls;
    ui.resumeCards(new Set(['local:10', 'local:20']));
    await new Promise((r) => setTimeout(r, 10));
    assert.strictEqual(apiCalls, callsBeforeResume + 1, 'only non-exempt inline card revalidates on resume');

    // Advance w1 time, start w2 (gated), then pause w2 BEFORE gate releases -> w2 caches WITHOUT auto-playing!
    await ui.seek(w1, 1, 17);
    const w2PlayP = ui.play(w2, 2);
    // Allow present(w2, 2) to start and register controller; pause w2 before metadata resolves.
    await new Promise((r) => setTimeout(r, 5));
    ui.pauseWidget('local:20');
    holdMeta2();
    await w2PlayP;
    assert.strictEqual(ui.getControllerState('local:20').playing, false, 'paused delayed start must not auto-play');
    assert.strictEqual(ui.getControllerState('local:10').currentTime, 17, 'w1 playback position preserved');

    // Now play w2 explicitly -> pauses w1 (single audible player per page) keeping w1 currentTime=17.
    await ui.play(w1, 1);
    assert.strictEqual(ui.getAudibleKey(), 'local:10');
    await ui.play(w2, 2);
    assert.strictEqual(ui.getAudibleKey(), 'local:20');
    assert.strictEqual(ui.getControllerState('local:10').playing, false, 'starting w2 pauses w1');
    assert.strictEqual(ui.getControllerState('local:10').currentTime, 17, 'paused w1 keeps playback time');
    assert.ok(events.length > 0, 'host onAudioChange received state updates');

    // Task #377 R2 (#3669): capture audio elements created per controller so we can fire stale queued play/pause events.
    ui.pauseWidget('local:20');
    const audioBySrc = new Map();
    const origCreateEl = globalThis.document.createElement;
    globalThis.document.createElement = (tag) => {
      const n = origCreateEl(tag);
      if (String(tag).toLowerCase() === 'audio') {
        const origPlay = n.play.bind(n);
        n.play = () => { if (n.src) audioBySrc.set(n.src, n); return origPlay(); };
      }
      return n;
    };
    const wA = mkW(40, 14, true);
    const wB = mkW(50, 15, true);
    const sha4 = P2P.sha256Hex('asset-4');
    const sha5 = P2P.sha256Hex('asset-5');
    await cs.commitVerified({ meta: { org: 'http://127.0.0.1:8080', principalId: 5, convId: 14, messageId: 40, assetId: 4, sha256: sha4, title: 'A' }, blob: new Blob([new Uint8Array(120)], { type: 'audio/mp4' }), transferId: 's4' });
    await cs.commitVerified({ meta: { org: 'http://127.0.0.1:8080', principalId: 5, convId: 15, messageId: 50, assetId: 5, sha256: sha5, title: 'B' }, blob: new Blob([new Uint8Array(120)], { type: 'audio/mp4' }), transferId: 's5' });
    const origApiFn = ui;
    void origApiFn;
    globalThis.__r2Meta = new Map([
      [40, { id: 4, sha256: sha4, title: 'A' }],
      [50, { id: 5, sha256: sha5, title: 'B' }],
    ]);
    const ui2 = P2P.create({
      viewerId: () => 5,
      convId: () => 99,
      orgKey: () => 'http://127.0.0.1:8080',
      isGuest: () => false,
      accountGen: () => 1,
      api: async (_m, path) => {
        const m = path.match(/\/messages\/(\d+)\//);
        const rec = m && globalThis.__r2Meta.get(Number(m[1]));
        if (!rec) throw new Error('unexpected path ' + path);
        return { ice_servers: [], can_transfer: true, assets: [{ id: rec.id, sha256: rec.sha256, size: 120, mime: 'audio/mp4', codec: 'mp4a.40.2', duration_ms: 60000, title: rec.title, source_online: true }] };
      },
    });
    await ui2.present(wA, 4);
    await ui2.present(wB, 5);

    // Case 1: rapid togglePlayback(A) -> togglePlayback(B) with stale A 'play' event firing while A.paused === true.
    ui2.togglePlayback('local:40');
    const audioA = Array.from(audioBySrc.values())[0];
    ui2.togglePlayback('local:50');
    assert.strictEqual(ui2.getAudibleKey(), 'local:50');
    assert.strictEqual(audioA.paused, true);
    audioA.dispatchEvent({ type: 'play' });
    assert.strictEqual(ui2.getAudibleKey(), 'local:50', 'stale A play event must not steal audible key from B');
    assert.strictEqual(ui2.getControllerState('local:40').playing, false, 'A remains paused after stale play event');
    assert.strictEqual(ui2.getControllerState('local:50').wantPlay, true, 'B wantPlay must stay intact');

    // Case 2: stale A play event firing even if A.paused were false must pause A without clearing B.wantPlay.
    audioA.paused = false;
    audioA.dispatchEvent({ type: 'play' });
    assert.strictEqual(audioA.paused, true, 'unexpected play on non-audible A must pause A');
    assert.strictEqual(ui2.getAudibleKey(), 'local:50', 'B stays audible');
    assert.strictEqual(ui2.getControllerState('local:50').wantPlay, true, 'B wantPlay untouched');

    // Case 3: rapid play(A) -> pause(A) -> play(A) where first play() promise resolves late must NOT pause newer play on A.
    ui2.pauseWidget('local:50');
    let resolveFirstPlay;
    globalThis.__deferNextPlay = (res) => { resolveFirstPlay = res; };
    await ui2.play(wA, 4);
    ui2.pauseWidget('local:40');
    await ui2.play(wA, 4);
    assert.strictEqual(ui2.getAudibleKey(), 'local:40');
    resolveFirstPlay();
    await new Promise((r) => setTimeout(r, 10));
    assert.strictEqual(ui2.getControllerState('local:40').playing, true, 'late stale play promise must not pause newer play on same controller');
    assert.strictEqual(ui2.getAudibleKey(), 'local:40');
    delete globalThis.__r2Meta;
    globalThis.document.createElement = origCreateEl;
  } finally {
    globalThis.document = prevDoc;
    globalThis.URL = prevUrl;
    globalThis.location = prevLoc;
    globalThis.indexedDB = origIndexedDB;
  }
});

(async () => {
  let failed = 0;
  for (const t of tests) {
    try {
      await t.fn();
      console.log('PASS:', t.name);
    } catch (err) {
      failed++;
      console.error('FAIL:', t.name, err);
    }
  }
  console.log(`\n${tests.length - failed}/${tests.length} passed`);
  if (failed) process.exit(1);
})();

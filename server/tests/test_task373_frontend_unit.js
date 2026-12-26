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
  let txLog = [];
  let putLog = [];
  function makeReq(run) {
    const req = { result: undefined, error: null, onsuccess: null, onerror: null, onupgradeneeded: null, onblocked: null };
    queueMicrotask(() => run(req));
    return req;
  }
  function entrySize(v) {
    if (!v) return 0;
    if (v.bytes && typeof v.bytes.byteLength === 'number') return v.bytes.byteLength;
    if (v.blob && typeof v.blob.size === 'number') return v.blob.size;
    return v.size || 0;
  }
  function totalStored(dbState) {
    let sum = 0;
    for (const v of dbState.stores.get('assets').data.values()) sum += entrySize(v);
    return sum;
  }
  return {
    deleted: () => deleted,
    hasDb: (name) => dbs.has(name),
    txLog: () => txLog,
    putLog: () => putLog,
    clearLogs: () => { txLog = []; putLog = []; },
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
          transaction(names, mode) {
            txLog.push({ names: [...names], mode: mode || 'readonly' });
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
                    putLog.push({ store: sname, key: val && val[st.keyPath] });
                    if (sname === 'assets') {
                      const prev = st.data.get(val[st.keyPath]);
                      const prevSz = entrySize(prev);
                      const nextSz = entrySize(val);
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

test('Task #384: shared RFC 6890 IP classifier, offer SDP sanitizer, 3-tier fail-closed inspectDirectStats & candidate counts', () => {
  assert.strictEqual(P2P.SETUP_TIMEOUT_MS, 24000);

  // Exact shared RFC 6890 + multicast vector table (mirrors test_task373_audio_signaling.py).
  const j4 = (...p) => p.join('.');
  const vectors = [
    [j4(0, 1, 2, 3), false],
    [j4(10, 0, 0, 5), false],
    [j4(100, 64, 0, 1), false],
    [j4(100, 127, 255, 254), false],
    [j4(127, 0, 0, 1), false],
    [j4(169, 254, 1, 2), false],
    [j4(172, 16, 0, 1), false],
    [j4(172, 31, 255, 254), false],
    [j4(192, 0, 0, 1), false],
    [j4(192, 0, 2, 1), false],
    [j4(192, 168, 1, 42), false],
    [j4(198, 18, 0, 1), false],
    [j4(198, 19, 255, 254), false],
    [j4(198, 51, 100, 1), false],
    [j4(203, 0, 113, 1), false],
    [j4(224, 0, 0, 1), false],
    [j4(239, 255, 255, 250), false],
    [j4(240, 0, 0, 1), false],
    [j4(255, 255, 255, 255), false],
    [j4(1, 1, 1, 1), true],
    [j4(8, 8, 8, 8), true],
    [j4(93, 184, 216, 34), true],
    [j4(100, 63, 255, 255), true],
    [j4(100, 128, 0, 1), true],
    [j4(172, 15, 255, 255), true],
    [j4(172, 32, 0, 1), true],
    [j4(198, 17, 255, 255), true],
    [j4(198, 20, 0, 1), true],
    [j4(223, 255, 255, 254), true],
    ['::', false],
    ['::1', false],
    ['::ffff:8.8.8.8', false],
    ['::ffff:' + j4(192, 168, 1, 1), false],
    ['64:ff9b::8.8.8.8', false],
    ['64:ff9b:1::1', false],
    ['100::1', false],
    ['2001::1', false],
    ['2001:1ff::1', false],
    ['2001:db8::1', false],
    ['2002:c000:0201::1', false],
    ['fc00::1', false],
    ['fd12:3456::1', false],
    ['fe80::1', false],
    ['ff02::1', false],
    ['2001:200::1', true],
    ['2606:4700:4700::1111', true],
    ['2001:4860:4860::8888', true],
  ];
  for (const [addr, expected] of vectors) {
    assert.strictEqual(P2P.isPublicUnicastIp(addr), expected, `isPublicUnicastIp(${addr})`);
  }

  // sanitizeOfferSdp: drops private/non-public/scoped host, keeps .local & public host,
  // scrubs srflx raddr/rport, normalizes c=, keeps relay/prflx/unknown hostnames verbatim.
  const fp = Array(32).fill('AB').join(':');
  const uuidLocal = '550e8400-e29b-41d4-a716-446655440000.local';
  const privV4 = j4(192, 168, 1, 42);
  const cgnatV4 = j4(100, 64, 12, 34);
  const rawOffer = [
    'v=0',
    'o=- 1 2 IN IP4 127.0.0.1',
    's=-',
    't=0 0',
    'm=application 50000 UDP/DTLS/SCTP webrtc-datachannel',
    'c=IN IP4 ' + privV4,
    'a=candidate:1 1 udp 2122260223 ' + privV4 + ' 50000 typ host',
    'a=candidate:2 1 udp 2122260223 ' + cgnatV4 + ' 50001 typ host',
    'a=candidate:3 1 udp 2122260223 fd12:3456::1 50002 typ host',
    'a=candidate:4 1 udp 2122260223 64:ff9b::8.8.8.8 50003 typ host',
    'a=candidate:5 1 udp 2122260223 fe80::1%en0 50004 typ host',
    'a=candidate:6 1 udp 2122260223 ' + uuidLocal + ' 50005 typ host',
    'a=candidate:7 1 udp 2122260223 93.184.216.34 50006 typ host',
    'a=candidate:8 1 udp 1686052607 8.8.8.8 50007 typ srflx raddr ' + privV4 + ' rport 50007 generation 0',
    'a=candidate:9 1 udp 1686052607 2606:4700:4700::1111 50008 typ srflx raddr fe80::1 rport 50008',
    'a=ice-options:trickle renomination',
    'a=fingerprint:sha-256 ' + fp,
    'a=sctp-port:5000',
  ].join('\r\n') + '\r\n';
  const sanOffer = P2P.sanitizeOfferSdp(rawOffer);
  assert.ok(sanOffer.includes('c=IN IP4 0.0.0.0\r\n'));
  for (const leaked of [privV4, cgnatV4, 'fd12:3456::1', '64:ff9b::8.8.8.8', 'fe80::1%en0', 'raddr fe80::1']) {
    assert.ok(!sanOffer.includes(leaked), `leaked ${leaked}`);
  }
  assert.ok(sanOffer.includes(uuidLocal));
  assert.ok(sanOffer.includes('93.184.216.34'));
  assert.ok(sanOffer.includes('8.8.8.8 50007 typ srflx raddr 0.0.0.0 rport 0 generation 0'));
  assert.ok(sanOffer.includes('2606:4700:4700::1111 50008 typ srflx raddr :: rport 0'));
  assert.ok(sanOffer.includes('a=ice-options:trickle renomination\r\n'));
  assert.strictEqual(P2P.validateSdp(sanOffer).ok, true);
  assert.deepStrictEqual(P2P.countSdpCandidateTypes(sanOffer), { host: 2, srflx: 2 });

  // Relay, prflx, unknown hostname, and malformed lines MUST remain verbatim so validateSdp fails closed.
  for (const badCand of [
    'a=candidate:1 1 udp 100 8.8.8.8 50000 typ relay raddr ' + privV4 + ' rport 50000',
    'a=candidate:1 1 udp 100 8.8.8.8 50000 typ prflx',
    'a=candidate:1 1 udp 2122260223 mybox.local 50000 typ host',
    'a=candidate:1 1 udp bad',
  ]) {
    const s = [
      'v=0', 'o=- 1 2 IN IP4 127.0.0.1', 's=-', 't=0 0',
      'm=application 50000 UDP/DTLS/SCTP webrtc-datachannel',
      'c=IN IP4 0.0.0.0', badCand, 'a=fingerprint:sha-256 ' + fp, 'a=sctp-port:5000',
    ].join('\r\n') + '\r\n';
    const san = P2P.sanitizeOfferSdp(s);
    assert.ok(san.includes(badCand), `must not strip ${badCand}`);
    assert.strictEqual(P2P.validateSdp(san).ok, false, `must reject ${badCand}`);
  }

  // 3-tier fail-closed inspectDirectStats:
  // Tier 1 present but broken MUST NOT fall through to Tier 2/3.
  const brokenT1WithValidT2T3 = new Map([
    ['t1', { id: 't1', type: 'transport', selectedCandidatePairId: 'missing-pair' }],
    ['p2', { id: 'p2', type: 'candidate-pair', selected: true, nominated: true, state: 'succeeded', localCandidateId: 'l1', remoteCandidateId: 'r1', bytesReceived: 100, bytesSent: 50 }],
    ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'host' }],
    ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'host' }],
  ]);
  assert.strictEqual(P2P.inspectDirectStats(brokenT1WithValidT2T3).ok, false, 'Tier 1 missing pair must not fall through');

  const brokenT1MissingCand = new Map([
    ['t1', { id: 't1', type: 'transport', selectedCandidatePairId: 'p_bad' }],
    ['p_bad', { id: 'p_bad', type: 'candidate-pair', localCandidateId: 'missing_l', remoteCandidateId: 'r1' }],
    ['p2', { id: 'p2', type: 'candidate-pair', selected: true, nominated: true, state: 'succeeded', localCandidateId: 'l1', remoteCandidateId: 'r1' }],
    ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'host' }],
    ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'host' }],
  ]);
  assert.strictEqual(P2P.inspectDirectStats(brokenT1MissingCand).ok, false, 'Tier 1 missing candidate must not fall through');

  // Tier 2: candidate-pair.selected === true (accept direct; reject if ANY selected is relay).
  const t2Ok = new Map([
    ['p1', { id: 'p1', type: 'candidate-pair', selected: true, localCandidateId: 'l1', remoteCandidateId: 'r1' }],
    ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'host' }],
    ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'srflx' }],
  ]);
  assert.strictEqual(P2P.inspectDirectStats(t2Ok).pairId, 'p1');
  const t2Relay = new Map([
    ['p1', { id: 'p1', type: 'candidate-pair', selected: true, localCandidateId: 'l1', remoteCandidateId: 'r1' }],
    ['p2', { id: 'p2', type: 'candidate-pair', selected: true, localCandidateId: 'l2', remoteCandidateId: 'r1' }],
    ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'host' }],
    ['l2', { id: 'l2', type: 'local-candidate', candidateType: 'relay' }],
    ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'host' }],
  ]);
  assert.strictEqual(P2P.inspectDirectStats(t2Relay).ok, false, 'Tier 2 must reject if any selected pair is relay');

  // Tier 3 (WebKit 26.4 shape: no transport.selectedCandidatePairId, no .selected):
  // picks highest bytesReceived + bytesSent (tie-break lastPacketReceivedTimestamp).
  const t3Pick = new Map([
    ['p_low', { id: 'p_low', type: 'candidate-pair', nominated: true, state: 'succeeded', localCandidateId: 'l1', remoteCandidateId: 'r1', bytesReceived: 100, bytesSent: 100, lastPacketReceivedTimestamp: 10 }],
    ['p_tie_old', { id: 'p_tie_old', type: 'candidate-pair', nominated: true, state: 'succeeded', localCandidateId: 'l1', remoteCandidateId: 'r2', bytesReceived: 300, bytesSent: 200, lastPacketReceivedTimestamp: 20 }],
    ['p_tie_new', { id: 'p_tie_new', type: 'candidate-pair', nominated: true, state: 'succeeded', localCandidateId: 'l1', remoteCandidateId: 'r2', bytesReceived: 300, bytesSent: 200, lastPacketReceivedTimestamp: 50 }],
    ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'host' }],
    ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'host' }],
    ['r2', { id: 'r2', type: 'remote-candidate', candidateType: 'srflx' }],
  ]);
  assert.strictEqual(P2P.inspectDirectStats(t3Pick).pairId, 'p_tie_new');

  // Tier 3: a coexisting relay nominated+succeeded pair MUST reject even with higher-traffic direct pair.
  const t3Relay = new Map([
    ['p_dir', { id: 'p_dir', type: 'candidate-pair', nominated: true, state: 'succeeded', localCandidateId: 'l1', remoteCandidateId: 'r1', bytesReceived: 9999, bytesSent: 9999 }],
    ['p_rel', { id: 'p_rel', type: 'candidate-pair', nominated: true, state: 'succeeded', localCandidateId: 'l_rel', remoteCandidateId: 'r1', bytesReceived: 1, bytesSent: 0 }],
    ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'host' }],
    ['l_rel', { id: 'l_rel', type: 'local-candidate', candidateType: 'relay' }],
    ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'host' }],
  ]);
  assert.strictEqual(P2P.inspectDirectStats(t3Relay).ok, false, 'Tier 3 must reject if any nominated+succeeded pair is relay');
});

test('Task #388: RFC 9637/9602 IPv6, relay ICE sanitizer, explicit-mode SDP validator, and 3-tier inspectRelayStats', () => {
  const RELAY_V4 = '93.184.216.34';
  const RELAY_V4_ALT = '93.184.216.35';
  const RELAY_V6 = '2606:2800:220:1:248:1893:25c8:1946';

  // IPv6 RFC 9637 (3fff::/20), RFC 9602 (5f00::/16), and outside 2000::/3 MUST be non-public.
  assert.strictEqual(P2P.isPublicUnicastIp(RELAY_V4), true);
  assert.strictEqual(P2P.isPublicUnicastIp(RELAY_V6), true);
  for (const badV6 of ['3fff::1', '3fff:fff::1', '5f00::1', '8000::1', '1000::1', '::ffff:' + RELAY_V4]) {
    assert.strictEqual(P2P.isPublicUnicastIp(badV6), false, `must reject non-public IPv6 ${badV6}`);
  }
  assert.strictEqual(P2P.canonicalIp('2606:2800:0220:0001:0248:1893:25c8:1946', true), RELAY_V6);
  assert.strictEqual(P2P.canonicalIp('::ffff:' + RELAY_V4, true), null, 'must reject IPv4-mapped');

  // sanitizeRelayIceServers: allows valid turn/turns with credentials; rejects stun, turns+udp, @, >4 URLs.
  const relIce = P2P.sanitizeRelayIceServers([
    { urls: ['stun:stun.example.invalid:3478'], username: 'u', credential: 'c' },
    { urls: ['turns:turn.example.invalid:5349?transport=udp'], username: 'u', credential: 'c' },
    { urls: ['turn:u:p@turn.example.invalid:3479'], username: 'u', credential: 'c' },
    { urls: ['turn:turn.example.invalid:3479?transport=udp'] }, // missing creds
    { urls: ['turn:turn.example.invalid:3479?transport=udp', 'turns:turn.example.invalid:5349?transport=tcp'], username: '1700000120:abcdef', credential: 'sig123=' },
  ]);
  assert.deepStrictEqual(relIce, [{
    urls: ['turn:turn.example.invalid:3479?transport=udp', 'turns:turn.example.invalid:5349?transport=tcp'],
    username: '1700000120:abcdef',
    credential: 'sig123=',
  }]);
  // Direct STUN sanitizer still strips TURN entries completely.
  assert.deepStrictEqual(P2P.sanitizeIceServers(relIce), []);

  // sanitizeOfferSdp in relay_fallback mode zeros raddr/rport and c=, keeping non-relay lines verbatim to fail closed.
  const fp = 'sha-256 ' + Array.from({ length: 32 }, (_, i) => i.toString(16).padStart(2, '0')).join(':');
  const mkRelaySdp = (cands, cLine = 'c=IN IP4 198.51.101.9') => [
    'v=0',
    'o=- 1 2 IN IP4 127.0.0.1',
    's=-',
    't=0 0',
    'm=application 9 UDP/DTLS/SCTP webrtc-datachannel',
    cLine,
    ...cands,
    'a=ice-ufrag:ufrag1',
    'a=ice-pwd:SecretIcePwdToken123456',
    'a=fingerprint:' + fp,
    'a=setup:actpass',
    'a=mid:0',
    'a=sctp-port:5000',
  ].join('\r\n') + '\r\n';

  const rawRelay = mkRelaySdp([
    `a=candidate:r1 1 udp 16777215 ${RELAY_V4} 61005 typ relay raddr 198.51.101.9 rport 54321`,
  ]);
  const sanRelay = P2P.sanitizeOfferSdp(rawRelay, { mode: 'relay_fallback' });
  assert.ok(sanRelay.includes('c=IN IP4 0.0.0.0'));
  assert.ok(sanRelay.includes(`${RELAY_V4} 61005 typ relay raddr 0.0.0.0 rport 0`));
  assert.ok(!sanRelay.includes('198.51.101.9'));
  assert.ok(!sanRelay.includes('54321'));

  // Explicit mode required (no default).
  assert.strictEqual(P2P.validateSdpForMode(sanRelay).ok, false);
  assert.strictEqual(P2P.validateSdpForMode(sanRelay, { mode: 'direct' }).ok, false);
  assert.strictEqual(P2P.validateSdpForMode(sanRelay, {
    mode: 'relay_fallback', allowedRelayIps: [RELAY_V4], relayPortMin: 61000, relayPortMax: 61031,
  }).ok, true);

  // Rejects host/srflx, wrong IP, out-of-range port, non-zero raddr, empty candidates.
  const badRelayOffers = [
    mkRelaySdp([], 'c=IN IP4 0.0.0.0'),
    mkRelaySdp([
      `a=candidate:r1 1 udp 16777215 ${RELAY_V4} 61005 typ relay raddr 0.0.0.0 rport 0`,
      `a=candidate:h1 1 udp 2122260223 11111111-1111-4111-8111-111111111111.local 50000 typ host`,
    ], 'c=IN IP4 0.0.0.0'),
    mkRelaySdp([`a=candidate:r1 1 udp 16777215 ${RELAY_V4_ALT} 61005 typ relay raddr 0.0.0.0 rport 0`], 'c=IN IP4 0.0.0.0'),
    mkRelaySdp([`a=candidate:r1 1 udp 16777215 ${RELAY_V4} 60999 typ relay raddr 0.0.0.0 rport 0`], 'c=IN IP4 0.0.0.0'),
    mkRelaySdp([`a=candidate:r1 1 udp 16777215 ${RELAY_V4} 61032 typ relay raddr 0.0.0.0 rport 0`], 'c=IN IP4 0.0.0.0'),
    mkRelaySdp([`a=candidate:r1 1 udp 16777215 ${RELAY_V4} 61005 typ relay raddr ${RELAY_V4} rport 0`], 'c=IN IP4 0.0.0.0'),
    mkRelaySdp([`a=candidate:r1 1 udp 16777215 ::ffff:${RELAY_V4} 61005 typ relay raddr :: rport 0`], 'c=IN IP6 ::'),
  ];
  for (const bad of badRelayOffers) {
    assert.strictEqual(P2P.validateSdpForMode(bad, {
      mode: 'relay_fallback', allowedRelayIps: [RELAY_V4], relayPortMin: 61000, relayPortMax: 61031,
    }).ok, false);
  }

  // inspectRelayStats: local MUST be relay@allowedIP, remote MUST be host/srflx/prflx (NEVER relay).
  const mkRelayStats = (lt, lAddr, rt) => new Map([
    ['t1', { id: 't1', type: 'transport', selectedCandidatePairId: 'p1' }],
    ['p1', { id: 'p1', type: 'candidate-pair', localCandidateId: 'l1', remoteCandidateId: 'r1' }],
    ['l1', { id: 'l1', type: 'local-candidate', candidateType: lt, address: lAddr }],
    ['r1', { id: 'r1', type: 'remote-candidate', candidateType: rt }],
  ]);
  assert.strictEqual(P2P.inspectRelayStats(mkRelayStats('relay', RELAY_V4, 'srflx'), [RELAY_V4]).ok, true);
  assert.strictEqual(P2P.inspectRelayStats(mkRelayStats('relay', RELAY_V4, 'prflx'), [RELAY_V4]).ok, true);
  assert.strictEqual(P2P.inspectRelayStats(mkRelayStats('relay', RELAY_V4, 'host'), [RELAY_V4]).ok, true);
  assert.strictEqual(P2P.inspectRelayStats(mkRelayStats('relay', RELAY_V4_ALT, 'srflx'), [RELAY_V4]).ok, false, 'wrong relay IP');
  assert.strictEqual(P2P.inspectRelayStats(mkRelayStats('relay', RELAY_V4, 'relay'), [RELAY_V4]).ok, false, 'remote relay forbidden');
  assert.strictEqual(P2P.inspectRelayStats(mkRelayStats('host', RELAY_V4, 'srflx'), [RELAY_V4]).ok, false, 'local host forbidden in relay mode');
  assert.strictEqual(P2P.inspectRelayStats(mkRelayStats('relay', RELAY_V4, 'srflx'), []).ok, false, 'empty allowlist fails closed');

  // R2: Relay stats Tiers 2 (candidate-pair.selected) and 3 (WebKit nominated && succeeded).
  assert.strictEqual(P2P.DIRECT_GATHER_TIMEOUT_MS, 8000);
  assert.strictEqual(P2P.DIRECT_CONNECT_TIMEOUT_MS, 8000);
  const t2RelOk = new Map([
    ['p1', { id: 'p1', type: 'candidate-pair', selected: true, localCandidateId: 'l1', remoteCandidateId: 'r1' }],
    ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'relay', address: RELAY_V4 }],
    ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'prflx' }],
  ]);
  assert.strictEqual(P2P.inspectRelayStats(t2RelOk, [RELAY_V4]).pairId, 'p1');
  const t2RelBad = new Map([
    ['p1', { id: 'p1', type: 'candidate-pair', selected: true, localCandidateId: 'l1', remoteCandidateId: 'r1' }],
    ['p2', { id: 'p2', type: 'candidate-pair', selected: true, localCandidateId: 'l2', remoteCandidateId: 'r1' }],
    ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'relay', address: RELAY_V4 }],
    ['l2', { id: 'l2', type: 'local-candidate', candidateType: 'relay', address: RELAY_V4_ALT }],
    ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'srflx' }],
  ]);
  assert.strictEqual(P2P.inspectRelayStats(t2RelBad, [RELAY_V4]).ok, false, 'Tier 2 must reject unpinned relay IP');
  const t3RelPick = new Map([
    ['p_low', { id: 'p_low', type: 'candidate-pair', nominated: true, state: 'succeeded', localCandidateId: 'l1', remoteCandidateId: 'r1', bytesReceived: 50, bytesSent: 50, lastPacketReceivedTimestamp: 10 }],
    ['p_hi', { id: 'p_hi', type: 'candidate-pair', nominated: true, state: 'succeeded', localCandidateId: 'l1', remoteCandidateId: 'r2', bytesReceived: 500, bytesSent: 200, lastPacketReceivedTimestamp: 20 }],
    ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'relay', address: RELAY_V4 }],
    ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'host' }],
    ['r2', { id: 'r2', type: 'remote-candidate', candidateType: 'prflx' }],
  ]);
  assert.strictEqual(P2P.inspectRelayStats(t3RelPick, [RELAY_V4]).pairId, 'p_hi');
  const t3RelBad = new Map([
    ['p_ok', { id: 'p_ok', type: 'candidate-pair', nominated: true, state: 'succeeded', localCandidateId: 'l1', remoteCandidateId: 'r1', bytesReceived: 9999, bytesSent: 9999 }],
    ['p_rem_rel', { id: 'p_rem_rel', type: 'candidate-pair', nominated: true, state: 'succeeded', localCandidateId: 'l1', remoteCandidateId: 'r_rel', bytesReceived: 1, bytesSent: 0 }],
    ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'relay', address: RELAY_V4 }],
    ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'srflx' }],
    ['r_rel', { id: 'r_rel', type: 'remote-candidate', candidateType: 'relay' }],
  ]);
  assert.strictEqual(P2P.inspectRelayStats(t3RelBad, [RELAY_V4]).ok, false, 'Tier 3 must reject coexisting remote relay');
});

test('Task #388: controller direct-first, auto 1-leg relay on ice_failed/ice_timeout, zero fallback on dtls_failed/denied, cache + seek preservation', async () => {
  const RELAY_V4 = '93.184.216.34';
  const m4aBytes = buildMp4({ durationMs: 30000 });
  const m4aSha = P2P.sha256Hex(m4aBytes);
  const fp = 'sha-256 ' + Array.from({ length: 32 }, (_, i) => i.toString(16).padStart(2, '0')).join(':');
  const directOfferSdp = [
    'v=0', 'o=- 1 2 IN IP4 127.0.0.1', 's=-', 't=0 0',
    'm=application 9 UDP/DTLS/SCTP webrtc-datachannel', 'c=IN IP4 0.0.0.0',
    'a=candidate:h1 1 udp 2122260223 11111111-1111-4111-8111-111111111111.local 50000 typ host',
    'a=ice-ufrag:u1', 'a=ice-pwd:SecretIcePwdToken123456', 'a=fingerprint:' + fp, 'a=setup:actpass', 'a=mid:0', 'a=sctp-port:5000',
  ].join('\r\n') + '\r\n';
  const relayOfferSdp = [
    'v=0', 'o=- 1 2 IN IP4 127.0.0.1', 's=-', 't=0 0',
    'm=application 9 UDP/DTLS/SCTP webrtc-datachannel', 'c=IN IP4 0.0.0.0',
    `a=candidate:r1 1 udp 16777215 ${RELAY_V4} 61005 typ relay raddr 198.51.101.9 rport 44444`,
    'a=ice-ufrag:u2', 'a=ice-pwd:SecretIcePwdToken654321', 'a=fingerprint:' + fp, 'a=setup:actpass', 'a=mid:0', 'a=sctp-port:5000',
  ].join('\r\n') + '\r\n';
  const directAnswerSdp = [
    'v=0', 'o=- 2 2 IN IP4 127.0.0.1', 's=-', 't=0 0',
    'm=application 9 UDP/DTLS/SCTP webrtc-datachannel', 'c=IN IP4 0.0.0.0',
    'a=candidate:h2 1 udp 2122260223 22222222-2222-4222-8222-222222222222.local 51000 typ host',
    'a=ice-ufrag:a1', 'a=ice-pwd:AnswerIcePwdToken123456', 'a=fingerprint:' + fp, 'a=setup:active', 'a=mid:0', 'a=sctp-port:5000',
  ].join('\r\n') + '\r\n';

  const mkEl = (tag) => {
    const kids = [];
    const listeners = new Map();
    const attrs = {};
    const node = {
      tagName: String(tag || 'DIV').toUpperCase(),
      isConnected: true, hidden: false, disabled: false, dataset: {}, style: {},
      classList: { _s: new Set(), add(...xs) { xs.forEach((x) => this._s.add(x)); }, remove(...xs) { xs.forEach((x) => this._s.delete(x)); }, contains(x) { return this._s.has(x); } },
      className: '', textContent: '', parentNode: null, paused: true, currentTime: 0, duration: 30, readyState: 2, preload: '', src: '',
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
      play() { node.paused = false; node.dispatchEvent({ type: 'play' }); return Promise.resolve(); },
      pause() { const was = !node.paused; node.paused = true; if (was) node.dispatchEvent({ type: 'pause' }); },
      getClientRects() { return [{ width: 10, height: 10 }]; },
    };
    return node;
  };

  async function runScenario(scenario) {
    const prevDoc = globalThis.document;
    const prevUrl = globalThis.URL;
    const prevLoc = globalThis.location;
    const prevIdb = globalThis.indexedDB;
    const prevPc = globalThis.RTCPeerConnection;
    const mockIdb = createMockIDB();
    const apiLog = [];
    const pcConfigs = [];
    let blobSeq = 0;
    let sessSeq = 0;
    let offline = false;

    globalThis.document = { activeElement: null, createElement: (t) => mkEl(t), createElementNS: (_ns, t) => mkEl(t) };
    globalThis.location = { origin: 'http://127.0.0.1:8080' };
    globalThis.URL = { createObjectURL: () => 'blob:mock388/' + (++blobSeq), revokeObjectURL: () => {} };
    globalThis.indexedDB = mockIdb;

    class MockPC {
      constructor(cfg) {
        this.cfg = cfg;
        pcConfigs.push(cfg);
        this.iceGatheringState = 'complete';
        this.iceConnectionState = 'new';
        this.connectionState = 'new';
        this.signalingState = 'stable';
        this.localDescription = null;
        this.sctp = { transport: { state: 'new', _l: [], addEventListener(t, fn) { this._l.push([t, fn]); }, removeEventListener() {}, iceTransport: { state: 'new', addEventListener() {} } } };
        this._dc = null;
      }
      addEventListener() {}
      removeEventListener() {}
      createDataChannel(label) {
        const dc = {
          label, readyState: 'connecting', binaryType: 'arraybuffer',
          send: (raw) => {
            const msg = JSON.parse(raw);
            if (msg.type === 'READY') {
              dc.onmessage({ data: JSON.stringify({
                type: 'MANIFEST', v: 1, transfer_id: msg.transfer_id, asset_id: 1,
                sha256: m4aSha, size: m4aBytes.length, mime: 'audio/mp4', codec: 'mp4a.40.2',
                chunk_size: P2P.MAX_DATA_PAYLOAD, chunk_count: 1,
              }) });
            } else if (msg.type === 'ACCEPT') {
              const frame = P2P.encodeDataFrame(0, 0, m4aBytes);
              dc.onmessage({ data: frame.buffer.slice(frame.byteOffset, frame.byteOffset + frame.byteLength) });
              dc.onmessage({ data: JSON.stringify({
                type: 'END', v: 1, transfer_id: msg.transfer_id, sha256: m4aSha, size: m4aBytes.length, chunk_count: 1,
              }) });
            }
          },
          close() { dc.readyState = 'closed'; },
        };
        this._dc = dc;
        return dc;
      }
      async createOffer() { return { type: 'offer', sdp: this.cfg.iceTransportPolicy === 'relay' ? relayOfferSdp : directOfferSdp }; }
      async setLocalDescription(d) { this.localDescription = d; }
      async getStats() {
        if (this.cfg.iceTransportPolicy === 'relay') {
          return new Map([
            ['t1', { id: 't1', type: 'transport', selectedCandidatePairId: 'p1' }],
            ['p1', { id: 'p1', type: 'candidate-pair', localCandidateId: 'l1', remoteCandidateId: 'r1' }],
            ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'relay', address: RELAY_V4 }],
            ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'srflx' }],
          ]);
        }
        return new Map([
          ['t1', { id: 't1', type: 'transport', selectedCandidatePairId: 'p1' }],
          ['p1', { id: 'p1', type: 'candidate-pair', localCandidateId: 'l1', remoteCandidateId: 'r1' }],
          ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'host' }],
          ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'host' }],
        ]);
      }
      async setRemoteDescription() {
        const isRelay = this.cfg.iceTransportPolicy === 'relay';
        setTimeout(() => {
          if (this.connectionState === 'closed') return;
          if (!isRelay && (scenario === 'ice_failed' || scenario === 'ice_failed_no_relay' || scenario === 'both_fail')) {
            this.iceConnectionState = 'failed';
            if (this.oniceconnectionstatechange) this.oniceconnectionstatechange();
            return;
          }
          if (!isRelay && scenario === 'ice_timeout') {
            // Stay checking until directConnectTimeoutMs triggers ice_timeout.
            this.iceConnectionState = 'checking';
            return;
          }
          if (!isRelay && scenario === 'dtls_failed') {
            this.iceConnectionState = 'connected';
            if (this.oniceconnectionstatechange) this.oniceconnectionstatechange();
            this.sctp.transport.state = 'failed';
            this.connectionState = 'failed';
            if (this.onconnectionstatechange) this.onconnectionstatechange();
            return;
          }
          if (isRelay && scenario === 'both_fail') {
            this.iceConnectionState = 'failed';
            if (this.oniceconnectionstatechange) this.oniceconnectionstatechange();
            return;
          }
          this.iceConnectionState = 'connected';
          this.connectionState = 'connected';
          this._dc.readyState = 'open';
          if (this._dc.onopen) this._dc.onopen();
        }, 5);
      }
      close() { this.connectionState = 'closed'; }
    }
    globalThis.RTCPeerConnection = MockPC;

    try {
      const ui = P2P.create({
        viewerId: () => 9,
        convId: () => 50,
        orgKey: () => 'http://127.0.0.1:8080',
        isGuest: () => false,
        accountGen: () => 1,
        directGatherTimeoutMs: 50,
        directConnectTimeoutMs: 40,
        setupTimeoutMs: 2000,
        api: async (method, path, body) => {
          apiLog.push({ method, path, body });
          if (offline) throw new Error('network offline');
          if (path.endsWith('/audio/assets')) {
            return {
              ice_servers: [{ urls: ['stun:stun.example.invalid:3478'] }],
              allow_guest_audio: false,
              can_transfer: true,
              relay_fallback_available: scenario !== 'ice_failed_no_relay',
              assets: [{
                id: 1, sha256: m4aSha, size: m4aBytes.length, mime: 'audio/mp4', codec: 'mp4a.40.2',
                duration_ms: 30000, title: 'Fallback Fixture', source_online: true,
                relay_fallback_available: scenario !== 'ice_failed_no_relay',
              }],
            };
          }
          if (path.endsWith('/audio/sessions')) {
            sessSeq++;
            return { session_id: 'sid_' + sessSeq + '_0123456789abcdef', transfer_id: 'tid_' + sessSeq, mode: (body && body.mode) || 'direct' };
          }
          if (path.endsWith('/relay')) {
            return {
              fallback_token: 'ftok_single_use_388',
              mode: 'relay_fallback',
              fallback_of: 'tid_1',
              cred_ttl_sec: 120,
              ice_servers: [{ urls: ['turn:turn.example.invalid:3479?transport=udp'], username: '1700000120:aabbccddeeff001122334455', credential: 'hmacsig=' }],
              allowed_relay_ips: [RELAY_V4],
              relay_port_min: 61000,
              relay_port_max: 61031,
            };
          }
          if (path.includes('/signal?wait=')) {
            return { status: 'answered', answer_sdp: directAnswerSdp };
          }
          if (path.endsWith('/signal')) {
            return { ok: true };
          }
          throw new Error('unexpected api call ' + method + ' ' + path);
        },
      });
      const W = { key: 'local:88', mid: 88, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
      await ui.present(W, 1);
      await ui.play(W, 1, { at: 7.5 });
      // Wait for async dc.onmessage / commitVerified / fallback settle.
      for (let i = 0; i < 60; i++) {
        const s = ui.getControllerState(W.key);
        if (s && (s.state === P2P.STATES.CACHED || s.state === P2P.STATES.DIRECT_FAILED)) break;
        await new Promise((r) => setTimeout(r, 15));
      }
      const stateAfter = ui.getControllerState(W.key);
      let offlineState = null;
      if (stateAfter && stateAfter.state === P2P.STATES.CACHED) {
        // Prove cached offline replay works after relay fallback!
        offline = true;
        const W2 = { key: 'local:88', mid: 88, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
        ui.detachWidget(W.key, true);
        await ui.present(W2, 1);
        offlineState = ui.getControllerState(W2.key);
      }
      return { apiLog, pcConfigs, stateAfter, offlineState };
    } finally {
      globalThis.document = prevDoc;
      globalThis.URL = prevUrl;
      globalThis.location = prevLoc;
      globalThis.indexedDB = prevIdb;
      globalThis.RTCPeerConnection = prevPc;
    }
  }

  // 1. Working direct path -> ZERO /relay call, cached & verified.
  const rDirect = await runScenario('direct_ok');
  assert.strictEqual(rDirect.stateAfter.state, P2P.STATES.CACHED);
  assert.strictEqual(rDirect.stateAfter.transport, 'direct');
  assert.strictEqual(rDirect.apiLog.filter((a) => a.path.endsWith('/relay')).length, 0);
  assert.strictEqual(rDirect.pcConfigs.length, 1);
  assert.strictEqual(rDirect.pcConfigs[0].iceTransportPolicy, 'all');

  // 2. Direct ice_failed -> 1 automatic /relay mint + relay PC, preserves playing & seek (7.5s), commits cache & replays offline!
  const rFail = await runScenario('ice_failed');
  const relayCallsFail = rFail.apiLog.filter((a) => a.path.endsWith('/relay'));
  assert.strictEqual(relayCallsFail.length, 1);
  assert.deepStrictEqual(relayCallsFail[0].body, { reason: 'ice_failed' });
  assert.strictEqual(rFail.pcConfigs.length, 2);
  assert.strictEqual(rFail.pcConfigs[0].iceTransportPolicy, 'all');
  assert.strictEqual(rFail.pcConfigs[1].iceTransportPolicy, 'relay');
  assert.strictEqual(rFail.stateAfter.state, P2P.STATES.CACHED);
  assert.strictEqual(rFail.stateAfter.transport, 'relay');
  assert.strictEqual(rFail.stateAfter.playing, true, 'must preserve autoPlay across fallback');
  assert.strictEqual(rFail.stateAfter.currentTime, 7.5, 'must preserve seek across fallback');
  assert.strictEqual(rFail.offlineState.state, P2P.STATES.CACHED, 'must replay offline from IDB cache');

  // 3. Direct ice_timeout -> 1 automatic /relay mint with reason='ice_timeout' -> completes & caches!
  const rTimeout = await runScenario('ice_timeout');
  const relayCallsTo = rTimeout.apiLog.filter((a) => a.path.endsWith('/relay'));
  assert.strictEqual(relayCallsTo.length, 1);
  assert.deepStrictEqual(relayCallsTo[0].body, { reason: 'ice_timeout' });
  assert.strictEqual(rTimeout.stateAfter.state, P2P.STATES.CACHED);
  assert.strictEqual(rTimeout.stateAfter.transport, 'relay');

  // 4. DTLS failure (dtls_failed) -> ZERO /relay call, lands in DIRECT_FAILED!
  const rDtls = await runScenario('dtls_failed');
  assert.strictEqual(rDtls.apiLog.filter((a) => a.path.endsWith('/relay')).length, 0, 'dtls_failed MUST NEVER trigger relay');
  assert.strictEqual(rDtls.stateAfter.state, P2P.STATES.DIRECT_FAILED);
  const dtlsCancel = rDtls.apiLog.find((a) => a.method === 'POST' && a.path.endsWith('/signal') && a.body && a.body.type === 'cancel');
  assert.ok(dtlsCancel && dtlsCancel.body.reason === 'dtls_failed', 'must report closed dtls_failed reason');

  // 5. relay_fallback_available === false on ice_failed -> ZERO /relay call, lands in DIRECT_FAILED.
  const rUnavail = await runScenario('ice_failed_no_relay');
  assert.strictEqual(rUnavail.apiLog.filter((a) => a.path.endsWith('/relay')).length, 0);
  assert.strictEqual(rUnavail.pcConfigs.length, 1);
  assert.strictEqual(rUnavail.stateAfter.state, P2P.STATES.DIRECT_FAILED);

  // 6. Direct fails AND relay fallback also fails -> at most ONE /relay call (never loops), lands in DIRECT_FAILED.
  const rDouble = await runScenario('both_fail');
  assert.strictEqual(rDouble.apiLog.filter((a) => a.path.endsWith('/relay')).length, 1);
  assert.strictEqual(rDouble.pcConfigs.length, 2);
  assert.strictEqual(rDouble.stateAfter.state, P2P.STATES.DIRECT_FAILED);
});

test('Task #388 R2: /relay 404 no_audio_session preserves cache, late answer timer, no-fallback guards, and mid-transfer relay pair change', async () => {
  const RELAY_V4 = '93.184.216.34';
  const RELAY_V4_ALT = '93.184.216.35';
  const m4aBytes = buildMp4({ durationMs: 30000 });
  const m4aSha = P2P.sha256Hex(m4aBytes);
  const m4aSha2 = P2P.sha256Hex(new Uint8Array([...m4aBytes, 1]));
  const fp = 'sha-256 ' + Array.from({ length: 32 }, (_, i) => i.toString(16).padStart(2, '0')).join(':');
  const directOfferSdp = [
    'v=0', 'o=- 1 2 IN IP4 127.0.0.1', 's=-', 't=0 0',
    'm=application 9 UDP/DTLS/SCTP webrtc-datachannel', 'c=IN IP4 0.0.0.0',
    'a=candidate:h1 1 udp 2122260223 11111111-1111-4111-8111-111111111111.local 50000 typ host',
    'a=ice-ufrag:u1', 'a=ice-pwd:SecretIcePwdToken123456', 'a=fingerprint:' + fp, 'a=setup:actpass', 'a=mid:0', 'a=sctp-port:5000',
  ].join('\r\n') + '\r\n';
  const relayOfferSdp = [
    'v=0', 'o=- 1 2 IN IP4 127.0.0.1', 's=-', 't=0 0',
    'm=application 9 UDP/DTLS/SCTP webrtc-datachannel', 'c=IN IP4 0.0.0.0',
    `a=candidate:r1 1 udp 16777215 ${RELAY_V4} 61005 typ relay raddr 198.51.101.9 rport 44444`,
    'a=ice-ufrag:u2', 'a=ice-pwd:SecretIcePwdToken654321', 'a=fingerprint:' + fp, 'a=setup:actpass', 'a=mid:0', 'a=sctp-port:5000',
  ].join('\r\n') + '\r\n';
  const directAnswerSdp = [
    'v=0', 'o=- 2 2 IN IP4 127.0.0.1', 's=-', 't=0 0',
    'm=application 9 UDP/DTLS/SCTP webrtc-datachannel', 'c=IN IP4 0.0.0.0',
    'a=candidate:h2 1 udp 2122260223 22222222-2222-4222-8222-222222222222.local 51000 typ host',
    'a=ice-ufrag:a1', 'a=ice-pwd:AnswerIcePwdToken123456', 'a=fingerprint:' + fp, 'a=setup:active', 'a=mid:0', 'a=sctp-port:5000',
  ].join('\r\n') + '\r\n';

  const mkEl = (tag) => {
    const kids = [];
    const listeners = new Map();
    const attrs = {};
    const node = {
      tagName: String(tag || 'DIV').toUpperCase(),
      isConnected: true, hidden: false, disabled: false, dataset: {}, style: {},
      classList: { _s: new Set(), add(...xs) { xs.forEach((x) => this._s.add(x)); }, remove(...xs) { xs.forEach((x) => this._s.delete(x)); }, contains(x) { return this._s.has(x); } },
      className: '', textContent: '', parentNode: null, paused: true, currentTime: 0, duration: 30, readyState: 2, preload: '', src: '',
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
      play() { node.paused = false; node.dispatchEvent({ type: 'play' }); return Promise.resolve(); },
      pause() { const was = !node.paused; node.paused = true; if (was) node.dispatchEvent({ type: 'pause' }); },
      getClientRects() { return [{ width: 10, height: 10 }]; },
    };
    return node;
  };
  const apiErr = (status, code) => { const e = new Error(code); e.status = status; e.data = { error: code }; return e; };

  async function runCase(kind) {
    const prevDoc = globalThis.document, prevUrl = globalThis.URL, prevLoc = globalThis.location;
    const prevIdb = globalThis.indexedDB, prevPc = globalThis.RTCPeerConnection;
    const mockIdb = createMockIDB();
    const apiLog = [];
    const pcConfigs = [];
    let blobSeq = 0, sessSeq = 0;

    globalThis.document = { activeElement: null, createElement: (t) => mkEl(t), createElementNS: (_ns, t) => mkEl(t) };
    globalThis.location = { origin: 'http://127.0.0.1:8080' };
    globalThis.URL = { createObjectURL: () => 'blob:mock388r2/' + (++blobSeq), revokeObjectURL: () => {} };
    globalThis.indexedDB = mockIdb;

    // Pre-seed a verified cached sibling asset (#2) on widget #88 to verify cache survival vs wipe!
    const seedStore = P2P.createCacheStore({ indexedDB: mockIdb, origin: 'http://127.0.0.1:8080', principalId: 9 });
    await seedStore.commitVerified({
      meta: { org: 'http://127.0.0.1:8080', principalId: 9, convId: 50, messageId: 88, assetId: 2, sha256: m4aSha2, title: 'Verified Track 2' },
      blob: new Blob([m4aBytes], { type: 'audio/mp4' }), transferId: 'seed-t2',
    });

    let relayAddr = RELAY_V4;
    let lastIceT = null;

    class MockPC {
      constructor(cfg) {
        this.cfg = cfg;
        pcConfigs.push(cfg);
        this.iceGatheringState = 'complete';
        this.iceConnectionState = 'new';
        this.connectionState = 'new';
        this.signalingState = 'stable';
        this.localDescription = null;
        this._iceLs = [];
        const iceT = {
          state: 'new',
          addEventListener: (t, fn) => { if (t === 'selectedcandidatepairchange') this._iceLs.push(fn); },
          firePairChange: () => { this._iceLs.forEach((fn) => fn()); },
        };
        lastIceT = iceT;
        this.sctp = { transport: { state: 'new', addEventListener() {}, removeEventListener() {}, iceTransport: iceT } };
        this._dc = null;
      }
      addEventListener() {}
      removeEventListener() {}
      createDataChannel(label) {
        const dc = {
          label, readyState: 'connecting', binaryType: 'arraybuffer',
          send: (raw) => {
            const msg = JSON.parse(raw);
            if (msg.type === 'READY') {
              if (kind === 'error_after_open') {
                setTimeout(() => { if (dc.onerror) dc.onerror(); }, 5);
                return;
              }
              dc.onmessage({ data: JSON.stringify({
                type: 'MANIFEST', v: 1, transfer_id: msg.transfer_id, asset_id: 1,
                sha256: m4aSha, size: m4aBytes.length, mime: 'audio/mp4', codec: 'mp4a.40.2',
                chunk_size: P2P.MAX_DATA_PAYLOAD, chunk_count: 1,
              }) });
            } else if (msg.type === 'ACCEPT') {
              if (kind === 'relay_pair_change') {
                relayAddr = RELAY_V4_ALT;
                if (lastIceT) lastIceT.firePairChange();
                return;
              }
              const payload = kind === 'integrity_failed'
                ? new Uint8Array(m4aBytes.map((b, idx) => (idx === 0 ? b ^ 0xff : b)))
                : m4aBytes;
              const frame = P2P.encodeDataFrame(0, 0, payload);
              dc.onmessage({ data: frame.buffer.slice(frame.byteOffset, frame.byteOffset + frame.byteLength) });
              dc.onmessage({ data: JSON.stringify({
                type: 'END', v: 1, transfer_id: msg.transfer_id, sha256: m4aSha, size: m4aBytes.length, chunk_count: 1,
              }) });
            }
          },
          close() { dc.readyState = 'closed'; },
        };
        this._dc = dc;
        return dc;
      }
      async createOffer() { return { type: 'offer', sdp: this.cfg.iceTransportPolicy === 'relay' ? relayOfferSdp : directOfferSdp }; }
      async setLocalDescription(d) { this.localDescription = d; }
      async getStats() {
        if (this.cfg.iceTransportPolicy === 'relay') {
          return new Map([
            ['t1', { id: 't1', type: 'transport', selectedCandidatePairId: 'p1' }],
            ['p1', { id: 'p1', type: 'candidate-pair', localCandidateId: 'l1', remoteCandidateId: 'r1' }],
            ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'relay', address: relayAddr }],
            ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'srflx' }],
          ]);
        }
        return new Map([
          ['t1', { id: 't1', type: 'transport', selectedCandidatePairId: 'p1' }],
          ['p1', { id: 'p1', type: 'candidate-pair', localCandidateId: 'l1', remoteCandidateId: 'r1' }],
          ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'host' }],
          ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'host' }],
        ]);
      }
      async setRemoteDescription() {
        const isRelay = this.cfg.iceTransportPolicy === 'relay';
        const delay = kind === 'late_answer_connect' ? 60 : 5;
        setTimeout(() => {
          if (this.connectionState === 'closed') return;
          if (!isRelay && (kind === 'relay_404_no_session' || kind === 'relay_403_denied' || kind === 'relay_429_quota' || kind === 'relay_bad_grant' || kind === 'relay_pair_change')) {
            this.iceConnectionState = 'failed';
            if (this.oniceconnectionstatechange) this.oniceconnectionstatechange();
            return;
          }
          this.iceConnectionState = 'connected';
          this.connectionState = 'connected';
          this._dc.readyState = 'open';
          if (this._dc.onopen) this._dc.onopen();
        }, delay);
      }
      close() { this.connectionState = 'closed'; }
    }
    globalThis.RTCPeerConnection = MockPC;

    try {
      const ui = P2P.create({
        viewerId: () => 9, convId: () => 50, orgKey: () => 'http://127.0.0.1:8080',
        isGuest: () => false, accountGen: () => 1,
        directGatherTimeoutMs: 40,
        directConnectTimeoutMs: kind === 'late_answer_connect' ? 140 : 60,
        setupTimeoutMs: kind === 'answer_timeout' ? 60 : (kind === 'late_answer_connect' ? 120 : 2000),
        api: async (method, path, body) => {
          apiLog.push({ method, path, body });
          if (path.endsWith('/audio/assets')) {
            return {
              ice_servers: [{ urls: ['stun:stun.example.invalid:3478'] }],
              allow_guest_audio: false, can_transfer: true, relay_fallback_available: true,
              assets: [{
                id: 1, sha256: m4aSha, size: m4aBytes.length, mime: 'audio/mp4', codec: 'mp4a.40.2',
                duration_ms: 30000, title: 'R2 Track', source_online: true, relay_fallback_available: true,
              }],
            };
          }
          if (path.endsWith('/audio/sessions')) {
            if (kind === 'sessions_403') throw apiErr(403, 'guest_audio_disabled');
            if (kind === 'sessions_409_offline') throw apiErr(409, 'source_offline');
            sessSeq++;
            return { session_id: 'sid_' + sessSeq + '_0123456789abcdef', transfer_id: 'tid_' + sessSeq, mode: (body && body.mode) || 'direct' };
          }
          if (path.endsWith('/relay')) {
            if (kind === 'relay_404_no_session') throw apiErr(404, 'no_audio_session');
            if (kind === 'relay_403_denied') throw apiErr(403, 'viewer_revoked');
            if (kind === 'relay_429_quota') throw apiErr(429, 'audio_relay_viewer_busy');
            if (kind === 'relay_bad_grant') return { fallback_token: '', ice_servers: [], allowed_relay_ips: [] };
            return {
              fallback_token: 'ftok_r2_388', mode: 'relay_fallback', fallback_of: 'tid_1', cred_ttl_sec: 120,
              ice_servers: [{ urls: ['turn:turn.example.invalid:3479?transport=udp'], username: '1700000120:aabbccddeeff001122334455', credential: 'hmacsig=' }],
              allowed_relay_ips: [RELAY_V4], relay_port_min: 61000, relay_port_max: 61031,
            };
          }
          if (path.includes('/signal?wait=')) {
            if (kind === 'answer_timeout') {
              await new Promise((r) => setTimeout(r, 15));
              return { status: 'pending' };
            }
            if (kind === 'late_answer_connect') {
              await new Promise((r) => setTimeout(r, 90)); // arrives 30ms before 120ms setupTimeout!
            }
            return { status: 'answered', answer_sdp: directAnswerSdp };
          }
          if (path.endsWith('/signal')) return { ok: true };
          throw new Error('unexpected api call ' + method + ' ' + path);
        },
      });
      const W = { key: 'local:88', mid: 88, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
      await ui.present(W, 1);
      await ui.play(W, 1);
      for (let i = 0; i < 80; i++) {
        const s = ui.getControllerState(W.key);
        if (s && (s.state === P2P.STATES.CACHED || s.state === P2P.STATES.DIRECT_FAILED ||
                  s.state === P2P.STATES.ACCESS_DENIED || s.state === P2P.STATES.SENDER_UNAVAILABLE)) break;
        await new Promise((r) => setTimeout(r, 15));
      }
      const stateAfter = ui.getControllerState(W.key);
      const cachedTrack2 = await seedStore.getOfflineForAsset(88, 2);
      return { apiLog, pcConfigs, stateAfter, track2StillCached: !!cachedTrack2.hit };
    } finally {
      globalThis.document = prevDoc; globalThis.URL = prevUrl; globalThis.location = prevLoc;
      globalThis.indexedDB = prevIdb; globalThis.RTCPeerConnection = prevPc;
    }
  }

  // Must-Fix #4: /relay 404 no_audio_session MUST land in DIRECT_FAILED and PRESERVE verified cache!
  const r404 = await runCase('relay_404_no_session');
  assert.strictEqual(r404.stateAfter.state, P2P.STATES.DIRECT_FAILED);
  assert.strictEqual(r404.track2StillCached, true, '404 no_audio_session must NOT wipe widget verified cache');

  // Contrast: /relay 403 viewer_revoked lands in ACCESS_DENIED and DOES wipe widget cache.
  const r403 = await runCase('relay_403_denied');
  assert.strictEqual(r403.stateAfter.state, P2P.STATES.ACCESS_DENIED);
  assert.strictEqual(r403.track2StillCached, false, '403 revocation must wipe widget cache');

  // /relay 429 quota & invalid grant land in DIRECT_FAILED, preserve cache, zero relay PC.
  const r429 = await runCase('relay_429_quota');
  assert.strictEqual(r429.stateAfter.state, P2P.STATES.DIRECT_FAILED);
  assert.strictEqual(r429.track2StillCached, true);
  assert.strictEqual(r429.pcConfigs.length, 1);

  const rBadGrant = await runCase('relay_bad_grant');
  assert.strictEqual(rBadGrant.stateAfter.state, P2P.STATES.DIRECT_FAILED);
  assert.strictEqual(rBadGrant.track2StillCached, true);
  assert.strictEqual(rBadGrant.pcConfigs.length, 1);

  // Late answer arriving near setupTimeoutMs gets full post-answer directConnectTimeoutMs and succeeds directly!
  const rLate = await runCase('late_answer_connect');
  assert.strictEqual(rLate.stateAfter.state, P2P.STATES.CACHED, 'late answer must get full connect budget from answerApplied');
  assert.strictEqual(rLate.apiLog.filter((a) => a.path.endsWith('/relay')).length, 0);

  // No-fallback guards even when relay_fallback_available === true:
  for (const [kind, expState] of [
    ['answer_timeout', P2P.STATES.DIRECT_FAILED],
    ['sessions_403', P2P.STATES.ACCESS_DENIED],
    ['sessions_409_offline', P2P.STATES.SENDER_UNAVAILABLE],
    ['error_after_open', P2P.STATES.DIRECT_FAILED],
    ['integrity_failed', P2P.STATES.DIRECT_FAILED],
  ]) {
    const res = await runCase(kind);
    assert.strictEqual(res.stateAfter.state, expState, `unexpected state for ${kind}`);
    assert.strictEqual(res.apiLog.filter((a) => a.path.endsWith('/relay')).length, 0, `${kind} must NEVER trigger /relay`);
  }

  // Mid-transfer relay pair switch to unpinned IP aborts to DIRECT_FAILED with strictly 1 /relay call.
  const rPairChg = await runCase('relay_pair_change');
  assert.strictEqual(rPairChg.apiLog.filter((a) => a.path.endsWith('/relay')).length, 1);
  assert.strictEqual(rPairChg.stateAfter.state, P2P.STATES.DIRECT_FAILED);
});

test('Task #399: ArrayBuffer IDB storage, readonly reads with zero put, out-of-band LRU & legacy Blob compatibility', async () => {
  const mkStorage = () => {
    const m = new Map();
    return {
      _map: m,
      getItem: (k) => (m.has(k) ? m.get(k) : null),
      setItem: (k, v) => { m.set(String(k), String(v)); },
      removeItem: (k) => { m.delete(String(k)); },
    };
  };
  const idb = createMockIDB();
  const storage = mkStorage();
  const store1 = P2P.createCacheStore({
    indexedDB: idb, storage, origin: 'http://127.0.0.1:8080', principalId: 77, budgetBytes: 2200,
  });
  const payloadA = crypto.randomBytes(1000);
  const payloadB = crypto.randomBytes(1000);
  const payloadC = crypto.randomBytes(1000);
  const mkMeta = (mid, id, bytes) => ({
    org: 'o', principalId: 77, convId: 5, messageId: mid, assetId: id,
    sha256: P2P.sha256Hex(new Uint8Array(bytes)), title: 'T' + mid, mime: 'audio/mp4',
  });
  const mA = mkMeta(101, 1, payloadA);
  const mB = mkMeta(102, 2, payloadB);
  const mC = mkMeta(103, 3, payloadC);

  // Commit A from Blob (verifies Blob -> ArrayBuffer before tx) and B from raw bytes.
  const cA = await store1.commitVerified({ meta: mA, blob: new Blob([payloadA], { type: 'audio/mp4' }), transferId: 'tA' });
  const cB = await store1.commitVerified({ meta: mB, bytes: payloadB.buffer.slice(payloadB.byteOffset, payloadB.byteOffset + payloadB.byteLength), transferId: 'tB' });
  assert.strictEqual(cA.stored, true);
  assert.strictEqual(cB.stored, true);
  const rawAssets = idb.getRawStore(store1.dbName, 'assets');
  assert.ok(rawAssets.get(cA.key).bytes instanceof ArrayBuffer, 'must store ArrayBuffer bytes');
  assert.strictEqual(rawAssets.get(cA.key).blob, undefined, 'must not store Blob on new records');
  assert.ok(rawAssets.get(cB.key).bytes instanceof ArrayBuffer);
  assert.strictEqual(rawAssets.get(cB.key).blob, undefined);

  // getVerified and getOfflineForAsset MUST use readonly tx and zero put calls, returning fresh Blob instances.
  idb.clearLogs();
  const h1 = await store1.getVerified({ ...mA, size: 1000 });
  const h2 = await store1.getOfflineForAsset(101, 1);
  assert.strictEqual(h1.hit, true);
  assert.strictEqual(h2.hit, true);
  assert.strictEqual(idb.putLog().filter((p) => p.store === 'assets').length, 0, 'reads must never put to assets');
  assert.ok(idb.txLog().every((t) => t.mode === 'readonly'), 'reads must open readonly tx only');
  assert.ok(h1.record.blob instanceof Blob && h1.record.blob.type === 'audio/mp4');
  assert.ok(h2.record.blob instanceof Blob && h2.record.blob.type === 'audio/mp4');
  assert.notStrictEqual(h1.record.blob, h2.record.blob, 'each read must materialize a fresh Blob');
  assert.strictEqual(h1.record.bytes, undefined, 'returned record exposes blob, not raw bytes');
  assert.deepStrictEqual(Buffer.from(await h1.record.blob.arrayBuffer()), payloadA);

  // Reopen fresh store sharing storage -> LRU remembers A was played after B, so committing C evicts B and keeps A.
  const store2 = P2P.createCacheStore({
    indexedDB: idb, storage, origin: 'http://127.0.0.1:8080', principalId: 77, budgetBytes: 2200,
  });
  const cC = await store2.commitVerified({ meta: mC, blob: new Blob([payloadC], { type: 'audio/mp4' }), transferId: 'tC' });
  assert.strictEqual(cC.stored, true);
  assert.strictEqual((await store2.getVerified(mA)).hit, true, 'recently read A must survive LRU eviction');
  assert.strictEqual((await store2.getVerified(mB)).hit, false, 'older B must be evicted');
  assert.strictEqual((await store2.getVerified(mC)).hit, true);

  // Delete cleans out-of-band LRU key.
  const lruKey = 'lyra.audio.lru.v1:77';
  await store2.deleteByKey(cC.key, 103);
  const parsedAfterDel = JSON.parse(storage.getItem(lruKey) || '{}');
  assert.strictEqual(parsedAfterDel[cC.key], undefined, 'deleteByKey must clear LRU entry');

  // Legacy rec.blob record materializes via arrayBuffer() with zero put on assets.
  const legacyBytes = crypto.randomBytes(512);
  const legacyMeta = mkMeta(201, 1, legacyBytes);
  const legacyKey = P2P.cacheKeyFor(legacyMeta);
  rawAssets.set(legacyKey, {
    key: legacyKey, widgetKey: '201', assetKey: '201|1', org: 'o', principalId: '77', convId: '5',
    messageId: 201, assetId: 1, sha256: legacyMeta.sha256, title: 'Legacy', mime: 'audio/mp4', codec: 'mp4a.40.2',
    size: 512, durationMs: 1000, completedAt: 1, lastPlayedAt: 1, blob: new Blob([legacyBytes]),
  });
  idb.clearLogs();
  const legHit = await store2.getVerified(legacyMeta);
  const legOff = await store2.getOfflineForAsset(201, 1);
  assert.strictEqual(legHit.hit, true);
  assert.strictEqual(legOff.hit, true);
  assert.strictEqual(legHit.record.blob.type, 'audio/mp4');
  assert.strictEqual(idb.putLog().filter((p) => p.store === 'assets').length, 0);
  assert.deepStrictEqual(Buffer.from(await legHit.record.blob.arrayBuffer()), legacyBytes);

  // Legacy blob whose arrayBuffer() rejects -> auto-evict in separate readwrite tx and return { hit: false, corrupt: true }.
  rawAssets.get(legacyKey).blob = { size: 512, arrayBuffer: () => Promise.reject(new Error('NotReadableError')) };
  const badRej = await store2.getVerified(legacyMeta);
  assert.deepStrictEqual(badRej, { hit: false, corrupt: true });
  assert.strictEqual(rawAssets.has(legacyKey), false);

  // Legacy blob with mismatched byteLength -> auto-evict via getOfflineForAsset.
  rawAssets.set(legacyKey, {
    key: legacyKey, widgetKey: '201', assetKey: '201|1', org: 'o', principalId: '77', convId: '5',
    messageId: 201, assetId: 1, sha256: legacyMeta.sha256, title: 'LegacyBad', mime: 'audio/mp4', codec: 'mp4a.40.2',
    size: 512, durationMs: 1000, completedAt: 1, lastPlayedAt: 1, blob: new Blob([new Uint8Array(100)]),
  });
  const badLen = await store2.getOfflineForAsset(201, 1);
  assert.deepStrictEqual(badLen, { hit: false, corrupt: true });
  assert.strictEqual(rawAssets.has(legacyKey), false);

  await store2.purgeDatabase();
  assert.strictEqual(storage.getItem(lruKey), null, 'purgeDatabase must clear LRU storage');
});

test('Task #399 R2: throwing localStorage getter safe, clearLru & onPurgeSignal clear LRU, deletes hold cache lock', async () => {
  // 1. Throwing localStorage getter (SecurityError) never throws in createCacheStore.
  const prevLsDesc = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    get() {
      const err = new Error('Storage denied');
      err.name = 'SecurityError';
      throw err;
    },
  });
  try {
    const idb = createMockIDB();
    const lockCalls = [];
    const locks = {
      request: async (name, opts, fn) => {
        lockCalls.push({ name, mode: opts && opts.mode });
        return await fn();
      },
    };
    const st = P2P.createCacheStore({
      indexedDB: idb, locks, origin: 'http://127.0.0.1:8080', principalId: 55, budgetBytes: 4000,
    });
    const b1 = crypto.randomBytes(256);
    const m1 = { org: 'o', principalId: 55, convId: 1, messageId: 1, assetId: 1, sha256: P2P.sha256Hex(new Uint8Array(b1)), title: 'S1', mime: 'audio/mp4' };
    const r1 = await st.commitVerified({ meta: m1, bytes: b1.buffer.slice(b1.byteOffset, b1.byteOffset + b1.byteLength), transferId: 'ls1' });
    assert.strictEqual(r1.stored, true);
    assert.strictEqual((await st.getVerified(m1)).hit, true);

    // deleteByKey acquires the exclusive cache lock.
    lockCalls.length = 0;
    await st.deleteByKey(r1.key, 1);
    assert.deepStrictEqual(lockCalls, [{ name: 'lyra-audio-cache-' + st.dbName, mode: 'exclusive' }]);

    // Corrupt record eviction (deleteCorruptKey) acquires the exclusive cache lock.
    const rawAssets = idb.getRawStore(st.dbName, 'assets');
    rawAssets.set(r1.key, {
      key: r1.key, widgetKey: '1', assetKey: '1|1', org: 'o', principalId: '55', convId: '1',
      messageId: 1, assetId: 1, sha256: m1.sha256, title: 'Bad', mime: 'audio/mp4', codec: 'mp4a.40.2',
      size: 256, durationMs: 1000, completedAt: 1, lastPlayedAt: 1,
      blob: { size: 256, arrayBuffer: () => Promise.reject(new Error('corrupt')) },
    });
    lockCalls.length = 0;
    assert.deepStrictEqual(await st.getVerified(m1), { hit: false, corrupt: true });
    assert.deepStrictEqual(lockCalls, [{ name: 'lyra-audio-cache-' + st.dbName, mode: 'exclusive' }]);
    assert.strictEqual(rawAssets.has(r1.key), false);
    await st.purgeDatabase();
  } finally {
    if (prevLsDesc) Object.defineProperty(globalThis, 'localStorage', prevLsDesc);
    else delete globalThis.localStorage;
  }

  // 2. clearLru() and onPurgeSignal(pid) clear persisted lyra.audio.lru.v1:<pid> and in-memory LRU.
  const prevDoc = globalThis.document;
  const prevLoc = globalThis.location;
  const prevIdb = globalThis.indexedDB;
  const lsMap = new Map();
  const mockLs = {
    getItem: (k) => (lsMap.has(k) ? lsMap.get(k) : null),
    setItem: (k, v) => { lsMap.set(String(k), String(v)); },
    removeItem: (k) => { lsMap.delete(String(k)); },
  };
  const prevLsDesc2 = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: mockLs });
  const idb2 = createMockIDB();
  const mkEl = (tag) => ({
    tagName: String(tag).toUpperCase(), isConnected: true, hidden: false, disabled: false, dataset: {}, style: {},
    classList: { add() {}, remove() {}, contains() { return false; } },
    className: '', textContent: '', parentNode: null, paused: true, currentTime: 0, duration: 10, readyState: 2, preload: '', src: '',
    append() {}, replaceChildren() {}, setAttribute() {}, getAttribute() {}, removeAttribute() {},
    addEventListener() {}, removeEventListener() {}, dispatchEvent() {}, contains() { return false; },
    querySelector() { return null; }, canPlayType() { return 'probably'; }, load() {}, play() { return Promise.resolve(); }, pause() {},
  });
  globalThis.document = { createElement: mkEl, createElementNS: (_n, t) => mkEl(t), activeElement: null, body: mkEl('body'), getElementById: () => null, addEventListener() {}, removeEventListener() {} };
  globalThis.location = { origin: 'http://127.0.0.1:8080' };
  globalThis.indexedDB = idb2;
  try {
    const st2 = P2P.createCacheStore({ indexedDB: idb2, storage: mockLs, origin: 'http://127.0.0.1:8080', principalId: 88, budgetBytes: 4000 });
    const b2 = crypto.randomBytes(128);
    const m2 = { org: 'o', principalId: 88, convId: 1, messageId: 10, assetId: 1, sha256: P2P.sha256Hex(new Uint8Array(b2)), title: 'P2', mime: 'audio/mp4' };
    await st2.commitVerified({ meta: m2, bytes: b2.buffer.slice(b2.byteOffset, b2.byteOffset + b2.byteLength), transferId: 'p2' });
    assert.ok(lsMap.has('lyra.audio.lru.v1:88'));
    st2.clearLru();
    assert.strictEqual(lsMap.has('lyra.audio.lru.v1:88'), false);
    await st2.getVerified(m2);
    assert.ok(lsMap.has('lyra.audio.lru.v1:88'));
    // ui.onPurgeSignal clears both persisted and in-memory LRU before closing.
    const ui = P2P.create({
      viewerId: () => 88, convId: () => 1, orgKey: () => 'http://127.0.0.1:8080',
      isGuest: () => false, accountGen: () => 1, api: async () => ({ assets: [] }),
    });
    const W = { key: 'local:10', mid: 10, convId: 1, staged: false, m: { conversation_id: 1 }, card: mkEl('div'), audioHost: mkEl('div') };
    await ui.present(W, 1);
    ui.onPurgeSignal(88);
    assert.strictEqual(lsMap.has('lyra.audio.lru.v1:88'), false, 'onPurgeSignal must clear lyra.audio.lru.v1:<pid>');
  } finally {
    if (prevLsDesc2) Object.defineProperty(globalThis, 'localStorage', prevLsDesc2);
    else delete globalThis.localStorage;
    globalThis.document = prevDoc; globalThis.location = prevLoc; globalThis.indexedDB = prevIdb;
  }
});

test('Task #399: cached <audio> error evicts & recovers, fresh error stays UNSUPPORTED_FORMAT, stale releaseMedia ignored', async () => {
  const prevDoc = globalThis.document;
  const prevUrl = globalThis.URL;
  const prevLoc = globalThis.location;
  const prevIdb = globalThis.indexedDB;
  const prevPc = globalThis.RTCPeerConnection;

  const createdAudios = [];
  const revokedUrls = [];
  let urlSeq = 0;
  let fireErrorOnLoad = false;

  const mkEl = (tag) => {
    const attrs = {};
    const kids = [];
    const listeners = new Map();
    const node = {
      tagName: String(tag || 'DIV').toUpperCase(),
      isConnected: true, hidden: false, disabled: false, dataset: {}, style: {},
      classList: { _s: new Set(), add(...xs) { xs.forEach((x) => this._s.add(x)); }, remove(...xs) { xs.forEach((x) => this._s.delete(x)); }, contains(x) { return this._s.has(x); } },
      className: '', textContent: '', parentNode: null, paused: true, currentTime: 0, duration: 30, readyState: 2, preload: '', src: '',
      append(...xs) { xs.forEach((x) => { if (x) { x.parentNode = node; kids.push(x); } }); },
      replaceChildren(...xs) { kids.length = 0; this.append(...xs); },
      setAttribute(k, v) { attrs[k] = String(v); },
      getAttribute(k) { return attrs[k]; },
      removeAttribute(k) { delete attrs[k]; if (k === 'src') node.src = ''; },
      addEventListener(t, fn) { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
      removeEventListener(t, fn) { if (!listeners.has(t)) return; listeners.set(t, listeners.get(t).filter((x) => x !== fn)); },
      dispatchEvent(ev) { [...(listeners.get(ev.type) || [])].forEach((fn) => fn(ev)); },
      getListeners(t) { return [...(listeners.get(t) || [])]; },
      contains(target) { return target === node || kids.some((k) => k && k.contains && k.contains(target)); },
      querySelector() { return null; },
      canPlayType() { return 'probably'; },
      load() { if (fireErrorOnLoad) node.dispatchEvent({ type: 'error' }); },
      play() { node.paused = false; node.dispatchEvent({ type: 'play' }); return Promise.resolve(); },
      pause() { node.paused = true; },
    };
    if (tag === 'audio') createdAudios.push(node);
    return node;
  };

  const m4aBytes = buildMp4();
  const m4aSha = P2P.sha256Hex(new Uint8Array(m4aBytes));
  const idb = createMockIDB();
  let sourceOnline = true;
  const directOfferSdp = 'v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\na=fingerprint:sha-256 ' + Array(32).fill('AA').join(':') + '\r\na=sctp-port:5000\r\na=candidate:1 1 udp 2122260223 192.0.2.10 50000 typ host\r\n';
  const directAnswerSdp = 'v=0\r\no=- 2 2 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\na=fingerprint:sha-256 ' + Array(32).fill('BB').join(':') + '\r\na=sctp-port:5000\r\na=candidate:1 1 udp 2122260223 192.0.2.20 50001 typ host\r\n';

  class MockPC {
    constructor() { this.connectionState = 'new'; this.iceConnectionState = 'new'; this.iceGatheringState = 'complete'; }
    createDataChannel() {
      const dc = {
        readyState: 'connecting', bufferedAmount: 0, onopen: null, onmessage: null, onerror: null, onclose: null,
        send(raw) {
          const msg = JSON.parse(raw);
          if (msg.type === 'READY') {
            dc.onmessage({ data: JSON.stringify({ type: 'MANIFEST', v: 1, transfer_id: msg.transfer_id, asset_id: 1, sha256: m4aSha, size: m4aBytes.length, mime: 'audio/mp4', codec: 'mp4a.40.2', chunk_size: m4aBytes.length, chunk_count: 1 }) });
          } else if (msg.type === 'ACCEPT') {
            dc.onmessage({ data: P2P.encodeDataFrame(0, 0, new Uint8Array(m4aBytes)) });
            dc.onmessage({ data: JSON.stringify({ type: 'END', v: 1, transfer_id: msg.transfer_id, sha256: m4aSha, size: m4aBytes.length, chunk_count: 1 }) });
          }
        },
        close() { dc.readyState = 'closed'; },
      };
      this._dc = dc;
      return dc;
    }
    async createOffer() { return { type: 'offer', sdp: directOfferSdp }; }
    async setLocalDescription(d) { this.localDescription = d; }
    async setRemoteDescription() {
      setTimeout(() => {
        if (this.connectionState === 'closed') return;
        this.iceConnectionState = 'connected';
        this.connectionState = 'connected';
        this._dc.readyState = 'open';
        this._dc.onopen && this._dc.onopen();
      }, 5);
    }
    async getStats() {
      return new Map([
        ['t1', { id: 't1', type: 'transport', selectedCandidatePairId: 'p1' }],
        ['p1', { id: 'p1', type: 'candidate-pair', localCandidateId: 'l1', remoteCandidateId: 'r1' }],
        ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'host' }],
        ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'host' }],
      ]);
    }
    close() { this.connectionState = 'closed'; }
  }

  globalThis.document = { createElement: mkEl, createElementNS: (_ns, t) => mkEl(t), activeElement: null, body: mkEl('body'), getElementById: () => null, addEventListener() {}, removeEventListener() {} };
  globalThis.URL = { createObjectURL: () => 'blob:http://127.0.0.1:8080/u-' + (++urlSeq), revokeObjectURL: (u) => revokedUrls.push(u) };
  globalThis.location = { origin: 'http://127.0.0.1:8080' };
  globalThis.indexedDB = idb;
  globalThis.RTCPeerConnection = MockPC;

  try {
    const seedStore = P2P.createCacheStore({ indexedDB: idb, origin: 'http://127.0.0.1:8080', principalId: 12 });
    const seedMeta = { org: 'http://127.0.0.1:8080', principalId: 12, convId: 60, messageId: 91, assetId: 1, sha256: m4aSha, title: 'Cached Track', mime: 'audio/mp4' };
    await seedStore.commitVerified({ meta: seedMeta, blob: new Blob([m4aBytes], { type: 'audio/mp4' }), transferId: 'seed1' });

    const ui = P2P.create({
      viewerId: () => 12, convId: () => 60, orgKey: () => 'http://127.0.0.1:8080',
      isGuest: () => false, accountGen: () => 1,
      api: async (_m, path) => {
        if (path.endsWith('/audio/assets')) {
          return {
            ice_servers: [{ urls: ['stun:stun.example.invalid:3478'] }], allow_guest_audio: false, can_transfer: true,
            assets: [{ id: 1, sha256: m4aSha, size: m4aBytes.length, mime: 'audio/mp4', codec: 'mp4a.40.2', duration_ms: 1000, title: 'Cached Track', source_online: sourceOnline }],
          };
        }
        if (path.endsWith('/audio/sessions')) return { session_id: 'sid_fresh_0123456789abcdef', transfer_id: 'tid_fresh', mode: 'direct' };
        if (path.includes('/signal?wait=')) return { status: 'answered', answer_sdp: directAnswerSdp };
        return { ok: true };
      },
    });

    // 1. Cached playback error (sender online) -> evicts broken key & recovers to UNCACHED.
    const W1 = { key: 'local:91', mid: 91, convId: 60, staged: false, m: { conversation_id: 60 }, card: mkEl('div'), audioHost: mkEl('div') };
    await ui.present(W1, 1);
    assert.strictEqual(ui.getControllerState(W1.key).state, P2P.STATES.CACHED);
    const a1 = createdAudios.find((a) => a.src);
    assert.ok(a1, 'expected W1 audio element with bound blob src');
    const staleErrFn = a1.getListeners('error')[0];
    a1.dispatchEvent({ type: 'error' });
    await new Promise((r) => setTimeout(r, 20));
    assert.strictEqual(ui.getControllerState(W1.key).state, P2P.STATES.UNCACHED, 'cached error must recover to UNCACHED');
    assert.strictEqual(idb.getRawStore(seedStore.dbName, 'assets').size, 0, 'cached error must evict broken IDB entry');

    // 2. Cached playback error (sender offline) -> evicts & recovers to SENDER_UNAVAILABLE.
    await seedStore.commitVerified({ meta: seedMeta, blob: new Blob([m4aBytes], { type: 'audio/mp4' }), transferId: 'seed2' });
    sourceOnline = false;
    await ui.present(W1, 1);
    assert.strictEqual(ui.getControllerState(W1.key).state, P2P.STATES.CACHED);
    a1.dispatchEvent({ type: 'error' });
    await new Promise((r) => setTimeout(r, 20));
    assert.strictEqual(ui.getControllerState(W1.key).state, P2P.STATES.SENDER_UNAVAILABLE);
    assert.strictEqual(idb.getRawStore(seedStore.dbName, 'assets').size, 0);

    // 3. Stale releaseMedia (audio.load() fires synchronous error + old listener invoked) NEVER triggers UNSUPPORTED_FORMAT.
    sourceOnline = true;
    await seedStore.commitVerified({ meta: seedMeta, blob: new Blob([m4aBytes], { type: 'audio/mp4' }), transferId: 'seed3' });
    await ui.present(W1, 1);
    assert.strictEqual(ui.getControllerState(W1.key).state, P2P.STATES.CACHED);
    fireErrorOnLoad = true;
    ui.detachWidget(W1.key, true);
    staleErrFn({ type: 'error' });
    fireErrorOnLoad = false;
    assert.notStrictEqual(ui.getControllerState(W1.key)?.state, P2P.STATES.UNSUPPORTED_FORMAT);

    // 4. Fresh P2P transfer playback error (Task #507): first error preserves verified IDB cache and retries once from IDB;
    //    second error after retry exhausts reports UNSUPPORTED_FORMAT while still keeping the verified IDB entry intact.
    const W2 = { key: 'local:92', mid: 92, convId: 60, staged: false, m: { conversation_id: 60 }, card: mkEl('div'), audioHost: mkEl('div') };
    await ui.present(W2, 1);
    await ui.play(W2, 1);
    for (let i = 0; i < 60; i++) {
      if (ui.getControllerState(W2.key)?.state === P2P.STATES.CACHED) break;
      await new Promise((r) => setTimeout(r, 15));
    }
    assert.strictEqual(ui.getControllerState(W2.key).state, P2P.STATES.CACHED);
    const a2 = [...createdAudios].reverse().find((a) => a.src && a !== a1);
    assert.ok(a2, 'expected W2 audio element with bound blob src');
    const firstUrl = a2.src;
    const assetsBeforeErr = idb.getRawStore(seedStore.dbName, 'assets').size;
    assert.ok(assetsBeforeErr >= 1, 'expected W2 verified entry in IDB');
    a2.error = { code: 4, message: 'MEDIA_ERR_SRC_NOT_SUPPORTED' };
    a2.dispatchEvent({ type: 'error' });
    await new Promise((r) => setTimeout(r, 30));
    assert.strictEqual(ui.getControllerState(W2.key).state, P2P.STATES.CACHED, 'first fresh transfer error must retry once from verified IDB');
    assert.notStrictEqual(a2.src, firstUrl, 'retry must bind a fresh blob: URL');
    assert.strictEqual(idb.getRawStore(seedStore.dbName, 'assets').size, assetsBeforeErr, 'verified IDB entry must not be wiped on first error');
    a2.dispatchEvent({ type: 'error' });
    await new Promise((r) => setTimeout(r, 30));
    assert.strictEqual(ui.getControllerState(W2.key).state, P2P.STATES.UNSUPPORTED_FORMAT, 'repeated fresh transfer error must report UNSUPPORTED_FORMAT');
    assert.ok(String(ui.getControllerState(W2.key).error || '').includes('code 4'), 'diagnostic MediaError code must be reported');
    assert.strictEqual(idb.getRawStore(seedStore.dbName, 'assets').size, assetsBeforeErr, 'verified IDB entry must remain preserved after repeated playback error');
  } finally {
    globalThis.document = prevDoc; globalThis.URL = prevUrl; globalThis.location = prevLoc;
    globalThis.indexedDB = prevIdb; globalThis.RTCPeerConnection = prevPc;
  }
});

test('Task #399 R3: closed/purged store blocks post-await LRU recreation and widget hints', async () => {
  const mkStorage = () => {
    const m = new Map();
    return {
      getItem: (k) => (m.has(k) ? m.get(k) : null),
      setItem: (k, v) => { m.set(String(k), String(v)); },
      removeItem: (k) => { m.delete(String(k)); },
      has: (k) => m.has(k),
    };
  };
  const attachOnSuccess = (req, wrapFn) => {
    let userFn = null;
    Object.defineProperty(req, 'onsuccess', {
      configurable: true,
      get: () => (userFn ? () => wrapFn(req, userFn) : null),
      set: (fn) => { userFn = fn; },
    });
  };
  const mkPausedIdb = (baseIdb, hook) => ({
    ...baseIdb,
    open(name) {
      const req = baseIdb.open(name);
      attachOnSuccess(req, (rq, userFn) => {
        const db = rq.result;
        const origTx = db.transaction.bind(db);
        db.transaction = (names, mode) => {
          const tx = origTx(names, mode);
          const origStore = tx.objectStore.bind(tx);
          tx.objectStore = (sname) => {
            const st = origStore(sname);
            if (hook && hook.store === sname) {
              if (hook.op === 'get') {
                const orig = st.get.bind(st);
                st.get = (...args) => hook.intercept(orig, args);
              } else if (hook.op === 'put') {
                const orig = st.put.bind(st);
                st.put = (...args) => hook.intercept(orig, args);
              } else if (hook.op === 'indexGetAll') {
                const origIndex = st.index.bind(st);
                st.index = (iname) => {
                  const idx = origIndex(iname);
                  const orig = idx.getAll.bind(idx);
                  idx.getAll = (...args) => hook.intercept(orig, args);
                  return idx;
                };
              }
            }
            return st;
          };
          return tx;
        };
        userFn && userFn();
      });
      return req;
    },
  });
  const mkDeferredReq = (orig, args, onEnter, gate) => {
    const r = { result: undefined, error: null, onsuccess: null, onerror: null };
    onEnter();
    gate.then(() => {
      const inner = orig(...args);
      inner.onsuccess = () => { r.result = inner.result; r.onsuccess && r.onsuccess(); };
      inner.onerror = () => { r.error = inner.error; r.onerror && r.onerror(); };
    });
    return r;
  };
  const bytes = crypto.randomBytes(256);
  const bytesAb = () => bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
  const sha = P2P.sha256Hex(new Uint8Array(bytes));
  const mkRecMeta = (pid, mid) => ({
    org: 'http://127.0.0.1:8080', principalId: pid, convId: 1, messageId: mid,
    assetId: 1, sha256: sha, title: 'Race', mime: 'audio/mp4', size: bytes.length,
  });

  // 1a. Pending getVerified on legacy rec.blob (deferred arrayBuffer resolves valid) interrupted by close+clearLru.
  {
    const idb = createMockIDB();
    const storage = mkStorage();
    const hints = [];
    const lruKey = 'lyra.audio.lru.v1:901';
    const meta = mkRecMeta(901, 1);
    const st = P2P.createCacheStore({
      indexedDB: idb, storage, origin: meta.org, principalId: 901,
      onWidgetChange: (...a) => hints.push(a),
    });
    const key = P2P.cacheKeyFor(meta);
    await st.open();
    let resAb;
    idb.getRawStore(st.dbName, 'assets').set(key, {
      key, widgetKey: '1', assetKey: '1|1', org: meta.org, principalId: '901', convId: '1',
      messageId: 1, assetId: 1, sha256: sha, title: 'LegacyValid', mime: 'audio/mp4', codec: 'mp4a.40.2',
      size: bytes.length, durationMs: 1000, completedAt: 1, lastPlayedAt: 1,
      blob: { size: bytes.length, arrayBuffer: () => new Promise((r) => { resAb = r; }) },
    });
    const p = st.getVerified(meta);
    await new Promise((r) => setTimeout(r, 10));
    assert.strictEqual(typeof resAb, 'function');
    st.close();
    st.clearLru();
    hints.length = 0;
    resAb(bytesAb());
    assert.deepStrictEqual(await p, { hit: false });
    assert.strictEqual(storage.getItem(lruKey), null);
    assert.strictEqual(hints.length, 0);
  }

  // 1b. Pending getVerified on legacy rec.blob (deferred arrayBuffer rejects) must NOT deleteCorruptKey or emit hints.
  {
    const idb = createMockIDB();
    const storage = mkStorage();
    const hints = [];
    const lruKey = 'lyra.audio.lru.v1:902';
    const meta = mkRecMeta(902, 2);
    const st = P2P.createCacheStore({
      indexedDB: idb, storage, origin: meta.org, principalId: 902,
      onWidgetChange: (...a) => hints.push(a),
    });
    const key = P2P.cacheKeyFor(meta);
    await st.open();
    let rejAb;
    const rawAssets = idb.getRawStore(st.dbName, 'assets');
    rawAssets.set(key, {
      key, widgetKey: '2', assetKey: '2|1', org: meta.org, principalId: '902', convId: '1',
      messageId: 2, assetId: 1, sha256: sha, title: 'LegacyRej', mime: 'audio/mp4', codec: 'mp4a.40.2',
      size: bytes.length, durationMs: 1000, completedAt: 1, lastPlayedAt: 1,
      blob: { size: bytes.length, arrayBuffer: () => new Promise((_r, rej) => { rejAb = rej; }) },
    });
    const p = st.getVerified(meta);
    await new Promise((r) => setTimeout(r, 10));
    assert.strictEqual(typeof rejAb, 'function');
    st.close();
    st.clearLru();
    hints.length = 0;
    rejAb(new Error('NotReadableError'));
    assert.deepStrictEqual(await p, { hit: false });
    assert.strictEqual(rawAssets.has(key), true, 'closed store must not run deleteCorruptKey');
    assert.strictEqual(storage.getItem(lruKey), null);
    assert.strictEqual(hints.length, 0);
  }

  // 2. Pending getVerified on current rec.bytes paused on assets.get() interrupted by close+clearLru.
  {
    const baseIdb = createMockIDB();
    let armed = false, entered, release;
    const ready = new Promise((r) => { entered = r; });
    const gate = new Promise((r) => { release = r; });
    const idb = mkPausedIdb(baseIdb, {
      store: 'assets', op: 'get',
      intercept(orig, args) {
        if (armed) { armed = false; return mkDeferredReq(orig, args, entered, gate); }
        return orig(...args);
      },
    });
    const storage = mkStorage();
    const hints = [];
    const lruKey = 'lyra.audio.lru.v1:903';
    const meta = mkRecMeta(903, 3);
    const st = P2P.createCacheStore({
      indexedDB: idb, storage, origin: meta.org, principalId: 903,
      onWidgetChange: (...a) => hints.push(a),
    });
    assert.strictEqual((await st.commitVerified({ meta, bytes: bytesAb(), transferId: 'r903' })).stored, true);
    hints.length = 0;
    armed = true;
    const p = st.getVerified(meta);
    await ready;
    st.close();
    st.clearLru();
    release();
    assert.deepStrictEqual(await p, { hit: false });
    assert.strictEqual(storage.getItem(lruKey), null);
    assert.strictEqual(hints.length, 0);
  }

  // 3a. Pending getOfflineForAsset on current rec.bytes paused on by_asset.getAll().
  {
    const baseIdb = createMockIDB();
    let armed = false, entered, release;
    const ready = new Promise((r) => { entered = r; });
    const gate = new Promise((r) => { release = r; });
    const idb = mkPausedIdb(baseIdb, {
      store: 'assets', op: 'indexGetAll',
      intercept(orig, args) {
        if (armed) { armed = false; return mkDeferredReq(orig, args, entered, gate); }
        return orig(...args);
      },
    });
    const storage = mkStorage();
    const hints = [];
    const lruKey = 'lyra.audio.lru.v1:904';
    const meta = mkRecMeta(904, 4);
    const st = P2P.createCacheStore({
      indexedDB: idb, storage, origin: meta.org, principalId: 904,
      onWidgetChange: (...a) => hints.push(a),
    });
    assert.strictEqual((await st.commitVerified({ meta, bytes: bytesAb(), transferId: 'r904' })).stored, true);
    hints.length = 0;
    armed = true;
    const p = st.getOfflineForAsset(4, 1);
    await ready;
    st.close();
    st.clearLru();
    release();
    assert.deepStrictEqual(await p, { hit: false });
    assert.strictEqual(storage.getItem(lruKey), null);
    assert.strictEqual(hints.length, 0);
  }

  // 3b. Pending getOfflineForAsset on legacy rec.blob paused on arrayBuffer().
  {
    const idb = createMockIDB();
    const storage = mkStorage();
    const hints = [];
    const lruKey = 'lyra.audio.lru.v1:905';
    const meta = mkRecMeta(905, 5);
    const st = P2P.createCacheStore({
      indexedDB: idb, storage, origin: meta.org, principalId: 905,
      onWidgetChange: (...a) => hints.push(a),
    });
    const key = P2P.cacheKeyFor(meta);
    await st.open();
    let resAb;
    idb.getRawStore(st.dbName, 'assets').set(key, {
      key, widgetKey: '5', assetKey: '5|1', org: meta.org, principalId: '905', convId: '1',
      messageId: 5, assetId: 1, sha256: sha, title: 'OffLegacy', mime: 'audio/mp4', codec: 'mp4a.40.2',
      size: bytes.length, durationMs: 1000, completedAt: 1, lastPlayedAt: 1,
      blob: { size: bytes.length, arrayBuffer: () => new Promise((r) => { resAb = r; }) },
    });
    const p = st.getOfflineForAsset(5, 1);
    await new Promise((r) => setTimeout(r, 10));
    assert.strictEqual(typeof resAb, 'function');
    st.close();
    st.clearLru();
    hints.length = 0;
    resAb(bytesAb());
    assert.deepStrictEqual(await p, { hit: false });
    assert.strictEqual(storage.getItem(lruKey), null);
    assert.strictEqual(hints.length, 0);
  }

  // 4. Pending commitVerified paused mid-writeAtomic() (assets.put) interrupted by close+clearLru.
  {
    const baseIdb = createMockIDB();
    let armed = false, entered, release;
    const ready = new Promise((r) => { entered = r; });
    const gate = new Promise((r) => { release = r; });
    const idb = mkPausedIdb(baseIdb, {
      store: 'assets', op: 'put',
      intercept(orig, args) {
        if (armed) { armed = false; return mkDeferredReq(orig, args, entered, gate); }
        return orig(...args);
      },
    });
    const storage = mkStorage();
    const hints = [];
    const lruKey = 'lyra.audio.lru.v1:906';
    const meta = mkRecMeta(906, 6);
    const st = P2P.createCacheStore({
      indexedDB: idb, storage, origin: meta.org, principalId: 906,
      onWidgetChange: (...a) => hints.push(a),
    });
    await st.totalBytes();
    armed = true;
    const p = st.commitVerified({ meta, bytes: bytesAb(), transferId: 'r906' });
    await ready;
    st.close();
    st.clearLru();
    release();
    assert.deepStrictEqual(await p, { stored: false, cancelled: true });
    assert.strictEqual(storage.getItem(lruKey), null);
    assert.strictEqual(hints.length, 0);
  }

  // 5. onPurgeSignal(pid) closes store synchronously before clearing LRU and blocks in-flight getVerified.
  {
    const prevDoc = globalThis.document;
    const prevLoc = globalThis.location;
    const prevIdb = globalThis.indexedDB;
    const prevLsDesc = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
    const lsMap = new Map();
    const mockLs = {
      getItem: (k) => (lsMap.has(k) ? lsMap.get(k) : null),
      setItem: (k, v) => { lsMap.set(String(k), String(v)); },
      removeItem: (k) => { lsMap.delete(String(k)); },
    };
    const idb = createMockIDB();
    const mkEl = (tag) => ({
      tagName: String(tag).toUpperCase(), isConnected: true, hidden: false, disabled: false, dataset: {}, style: {},
      classList: { add() {}, remove() {}, contains() { return false; } },
      className: '', textContent: '', parentNode: null, paused: true, currentTime: 0, duration: 10, readyState: 2, preload: '', src: '',
      append() {}, replaceChildren() {}, setAttribute() {}, getAttribute() {}, removeAttribute() {},
      addEventListener() {}, removeEventListener() {}, dispatchEvent() {}, contains() { return false; },
      querySelector() { return null; }, canPlayType() { return 'probably'; }, load() {}, play() { return Promise.resolve(); }, pause() {},
    });
    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: mockLs });
    globalThis.document = { createElement: mkEl, createElementNS: (_n, t) => mkEl(t), activeElement: null, body: mkEl('body'), getElementById: () => null, addEventListener() {}, removeEventListener() {} };
    globalThis.location = { origin: 'http://127.0.0.1:8080' };
    globalThis.indexedDB = idb;
    try {
      const meta = mkRecMeta(907, 7);
      const lruKey = 'lyra.audio.lru.v1:907';
      const dbName = P2P.dbNameFor(meta.org, 907);
      const key = P2P.cacheKeyFor(meta);
      const seed = P2P.createCacheStore({ indexedDB: idb, storage: mockLs, origin: meta.org, principalId: 907 });
      await seed.open();
      let resAb;
      idb.getRawStore(dbName, 'assets').set(key, {
        key, widgetKey: '7', assetKey: '7|1', org: meta.org, principalId: '907', convId: '1',
        messageId: 7, assetId: 1, sha256: sha, title: 'PurgeRace', mime: 'audio/mp4', codec: 'mp4a.40.2',
        size: bytes.length, durationMs: 1000, completedAt: 1, lastPlayedAt: 1,
        blob: { size: bytes.length, arrayBuffer: () => new Promise((r) => { resAb = r; }) },
      });
      // Seed LRU key to verify removeItem happens during onPurgeSignal while store is already closed.
      let sawSetAfterRemove = false;
      const origSet = mockLs.setItem;
      mockLs.setItem = (k, v) => { if (k === lruKey && !lsMap.has(lruKey)) sawSetAfterRemove = true; return origSet(k, v); };
      const ui = P2P.create({
        viewerId: () => 907, convId: () => 1, orgKey: () => meta.org,
        isGuest: () => false, accountGen: () => 1,
        api: async () => ({
          allow_guest_audio: false, can_transfer: true,
          assets: [{ id: 1, sha256: sha, size: bytes.length, mime: 'audio/mp4', codec: 'mp4a.40.2', duration_ms: 1000, title: 'PurgeRace', source_online: false }],
        }),
      });
      const W = { key: 'local:7', mid: 7, convId: 1, staged: false, m: { conversation_id: 1 }, card: mkEl('div'), audioHost: mkEl('div') };
      const pres = ui.present(W, 1);
      for (let i = 0; i < 30 && typeof resAb !== 'function'; i++) await new Promise((r) => setTimeout(r, 5));
      assert.strictEqual(typeof resAb, 'function', 'present must reach legacy blob arrayBuffer()');
      const liveStore = P2P.createCacheStore({ indexedDB: idb, storage: mockLs, origin: meta.org, principalId: 907 });
      assert.strictEqual(liveStore.dbName, dbName);
      // Confirm removeItem happens on purge and resuming the deferred read never writes LRU.
      let removeOrder = 0;
      mockLs.removeItem = (k) => { if (k === lruKey) removeOrder++; lsMap.delete(String(k)); };
      ui.onPurgeSignal(907);
      resAb(bytesAb());
      await pres.catch(() => {});
      await new Promise((r) => setTimeout(r, 15));
      assert.ok(removeOrder >= 1, 'onPurgeSignal must clear LRU key');
      assert.strictEqual(lsMap.has(lruKey), false, 'in-flight read must not recreate LRU key after onPurgeSignal');
      assert.strictEqual(sawSetAfterRemove, false, 'no LRU setItem may occur after purge removeItem');
    } finally {
      if (prevLsDesc) Object.defineProperty(globalThis, 'localStorage', prevLsDesc);
      else delete globalThis.localStorage;
      globalThis.document = prevDoc; globalThis.location = prevLoc; globalThis.indexedDB = prevIdb;
    }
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

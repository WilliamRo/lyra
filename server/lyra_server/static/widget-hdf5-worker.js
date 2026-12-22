// Sandboxed Web Worker for read-only HDF5 inspection via split h5wasm 0.11.1 (Task #422 Phase 2).
'use strict';

(function (self) {
  const SLICE_MAX_BYTES = 32 * 1024 * 1024;
  const CHUNK_MAX_BYTES = 64 * 1024 * 1024;
  const SLICE_CHUNK_BUDGET = 128 * 1024 * 1024;
  const GROUP_MAX_CHILDREN = 20000;
  const LIST_DEFAULT_LIMIT = 500;
  const LIST_MAX_LIMIT = 500;
  const ATTR_MAX_BYTES = 4 * 1024 * 1024;
  const ATTR_TOTAL_MAX_BYTES = 8 * 1024 * 1024;
  const ATTR_MAX_COUNT = 2048;
  // Built-in filters confirmed working in h5wasm 0.11.1: deflate, shuffle, fletcher32, nbit, scaleoffset.
  const SUPPORTED_FILTER_IDS = new Set([1, 2, 3, 5, 6]);
  const H5WASM_URL_RE = /^\/static\/vendor\/h5wasm\/h5wasm\.js(?:\?v=[0-9a-f]{8})?$/;
  const CURSOR_RE = /^\d+$/;
  const CTRL_RE = /[\x00-\x1f\x7f]/;

  const diagLines = [];
  const openFiles = new Map();
  let mod = null;
  let initPromise = null;
  let mountSeq = 0;

  function mkErr(code, message) {
    const err = new Error(message);
    err.code = code;
    return err;
  }

  function normErr(err) {
    if (err && typeof err.code === 'string' && typeof err.message === 'string') {
      return { code: err.code, message: err.message };
    }
    return { code: 'bad_format', message: 'HDF5 operation failed.' };
  }

  function parseHdf5Path(raw, allowEmptyRoot) {
    if (allowEmptyRoot && (raw === undefined || raw === null || raw === '')) return '/';
    if (typeof raw !== 'string' || raw.length > 2048) {
      throw mkErr('bad_path', 'Invalid HDF5 path.');
    }
    if (!raw.startsWith('/') || raw.includes('\0') || raw.includes('\\') || CTRL_RE.test(raw)) {
      throw mkErr('bad_path', 'Invalid HDF5 path.');
    }
    if (raw === '/') return '/';
    let p = raw;
    if (p.endsWith('/')) p = p.slice(0, -1);
    if (!p || p.includes('//')) throw mkErr('bad_path', 'Invalid HDF5 path.');
    const parts = p.slice(1).split('/');
    if (!parts.length || parts.length > 64) throw mkErr('bad_path', 'Invalid HDF5 path.');
    for (let i = 0; i < parts.length; i++) {
      const seg = parts[i];
      if (!seg || seg === '.' || seg === '..') throw mkErr('bad_path', 'Invalid HDF5 path.');
    }
    return '/' + parts.join('/');
  }

  function isH5pyBoolEnum(meta) {
    if (!meta || !meta.enum_type || !meta.enum_type.members) return false;
    const m = meta.enum_type.members;
    const keys = Object.keys(m);
    return keys.length === 2 && m.FALSE === 0 && m.TRUE === 1;
  }

  function formatDtype(meta) {
    const tc = mod.H5T_class_t;
    const t = meta.type;
    const size = Number(meta.size);
    if (t === tc.H5T_FLOAT.value) {
      if (size === 2) return meta.ieee_float16 ? '<f2' : 'bfloat16';
      if (size === 4) return '<f4';
      if (size === 8) return '<f8';
      return 'float' + (size * 8);
    }
    if (t === tc.H5T_INTEGER.value) {
      if (size === 1) return meta.signed ? '|i1' : '|u1';
      if (size === 2) return meta.signed ? '<i2' : '<u2';
      if (size === 4) return meta.signed ? '<i4' : '<u4';
      if (size === 8) return meta.signed ? '<i8' : '<u8';
      return 'int' + (size * 8);
    }
    if (t === tc.H5T_STRING.value) {
      const prefix = meta.cset === 0 ? 'A' : 'S';
      return meta.vlen ? prefix : prefix + String(size);
    }
    if (t === tc.H5T_ENUM.value) {
      if (isH5pyBoolEnum(meta)) return 'bool';
      const base = meta.enum_type ? { type: meta.enum_type.type, size: meta.size, signed: meta.signed } : null;
      if (base && base.type === tc.H5T_INTEGER.value) return formatDtype(base);
      return 'enum';
    }
    if (tc.H5T_COMPOUND && t === tc.H5T_COMPOUND.value) return 'compound';
    if (tc.H5T_ARRAY && t === tc.H5T_ARRAY.value) return 'array';
    if (tc.H5T_VLEN && t === tc.H5T_VLEN.value) return 'vlen';
    if (tc.H5T_REFERENCE && t === tc.H5T_REFERENCE.value) return 'reference';
    return 'unknown';
  }

  function decodeFloat16(bits) {
    const sign = (bits & 0x8000) ? -1 : 1;
    const exp = (bits >> 10) & 0x1f;
    const frac = bits & 0x03ff;
    if (exp === 0) {
      return frac === 0 ? sign * 0 : sign * Math.pow(2, -14) * (frac / 1024);
    }
    if (exp === 31) {
      return frac === 0 ? sign * Infinity : NaN;
    }
    return sign * Math.pow(2, exp - 15) * (1 + frac / 1024);
  }

  function nestArray(flat, shape) {
    if (!shape || shape.length <= 1) return flat;
    let out = flat;
    for (let d = shape.length - 1; d >= 1; d--) {
      const dim = shape[d];
      const next = [];
      for (let i = 0; i < out.length; i += dim) next.push(out.slice(i, i + dim));
      out = next;
    }
    return out;
  }

  function decodeFixedStrings(rawBytes, itemSize, cset) {
    const decoder = new TextDecoder(cset === 1 ? 'utf-8' : 'ascii');
    const n = itemSize > 0 ? Math.floor(rawBytes.byteLength / itemSize) : 0;
    const out = new Array(n);
    for (let i = 0; i < n; i++) {
      let chunk = rawBytes.subarray(i * itemSize, (i + 1) * itemSize);
      const z = chunk.indexOf(0);
      if (z >= 0) chunk = chunk.subarray(0, z);
      out[i] = decoder.decode(chunk);
    }
    return out;
  }

  function decodeVlenStrings(rawBytes, cset, maxTotalBytes) {
    const reader = cset === 1 ? mod.UTF8ToString : mod.AsciiToString;
    const ptrs = new Uint32Array(rawBytes.buffer, rawBytes.byteOffset, Math.floor(rawBytes.byteLength / 4));
    const out = new Array(ptrs.length);
    let total = 0;
    for (let i = 0; i < ptrs.length; i++) {
      const s = ptrs[i] ? String(reader(ptrs[i])) : '';
      if (maxTotalBytes) {
        total += s.length;
        if (total > maxTotalBytes) throw mkErr('too_large', 'Decoded string data exceeds the 32 MiB limit.');
      }
      out[i] = s;
    }
    return out;
  }

  function intTypedArrayCtor(size, signed) {
    if (size === 1) return signed ? Int8Array : Uint8Array;
    if (size === 2) return signed ? Int16Array : Uint16Array;
    if (size === 4) return signed ? Int32Array : Uint32Array;
    if (size === 8) return signed ? BigInt64Array : BigUint64Array;
    return null;
  }

  function decodeAttrValue(raw, am) {
    const tc = mod.H5T_class_t;
    const shape = Array.isArray(am.shape) ? am.shape.map(Number) : [];
    const t = am.type;
    let vals = null;
    if (t === tc.H5T_STRING.value) {
      vals = am.vlen
        ? decodeVlenStrings(raw, am.cset, ATTR_MAX_BYTES)
        : decodeFixedStrings(raw, Number(am.size), am.cset);
    } else if (t === tc.H5T_FLOAT.value) {
      const size = Number(am.size);
      if (size === 2) {
        if (!am.ieee_float16) return null;
        const u16 = new Uint16Array(raw.buffer, raw.byteOffset, Math.floor(raw.byteLength / 2));
        vals = new Array(u16.length);
        for (let i = 0; i < u16.length; i++) vals[i] = decodeFloat16(u16[i]);
      } else if (size === 4) {
        vals = Array.from(new Float32Array(raw.buffer, raw.byteOffset, Math.floor(raw.byteLength / 4)));
      } else if (size === 8) {
        vals = Array.from(new Float64Array(raw.buffer, raw.byteOffset, Math.floor(raw.byteLength / 8)));
      } else {
        return null;
      }
    } else if (t === tc.H5T_INTEGER.value) {
      const Ctor = intTypedArrayCtor(Number(am.size), !!am.signed);
      if (!Ctor) return null;
      const view = new Ctor(raw.buffer, raw.byteOffset, Math.floor(raw.byteLength / Number(am.size)));
      vals = Array.from(view, (v) => (typeof v === 'bigint' ? Number(v) : v));
    } else if (t === tc.H5T_ENUM.value && isH5pyBoolEnum(am)) {
      const Ctor = intTypedArrayCtor(Number(am.size), !!am.signed);
      if (!Ctor) return null;
      const view = new Ctor(raw.buffer, raw.byteOffset, Math.floor(raw.byteLength / Number(am.size)));
      vals = Array.from(view, (v) => !!v);
    } else {
      return null;
    }
    if (shape.length === 0) return vals.length ? vals[0] : null;
    if (shape.length === 1) return vals;
    return nestArray(vals, shape);
  }

  function readAttrs(fileId, path) {
    const out = {};
    const names = mod.get_attribute_names(fileId, path) || [];
    const limit = Math.min(names.length, ATTR_MAX_COUNT);
    let totalBytes = 0;
    for (let i = 0; i < limit; i++) {
      const name = String(names[i]);
      let value = null;
      try {
        const am = mod.get_attribute_metadata(fileId, path, name);
        if (am && Array.isArray(am.shape)) {
          const nbytes = Number(am.size) * Number(am.total_size);
          if (Number.isFinite(nbytes) && nbytes >= 0 && nbytes <= ATTR_MAX_BYTES && totalBytes + nbytes <= ATTR_TOTAL_MAX_BYTES) {
            totalBytes += nbytes;
            if (nbytes === 0) {
              value = decodeAttrValue(new Uint8Array(0), am);
            } else {
              const ptr = mod._malloc(nbytes);
              if (ptr !== 0) {
                let st = -1;
                try {
                  st = mod.get_attribute_data(fileId, path, name, BigInt(ptr));
                  if (st >= 0) {
                    const raw = mod.HEAPU8.slice(ptr, ptr + nbytes);
                    // Decode vlen pointers before reclaiming HDF5-allocated memory.
                    value = decodeAttrValue(raw, am);
                  }
                } finally {
                  if (am.vlen && st >= 0) {
                    try { mod.reclaim_vlen_memory(fileId, path, name, BigInt(ptr)); } catch (_e) { /* ignore */ }
                  }
                  mod._free(ptr);
                }
              }
            }
          }
        }
      } catch (_e) {
        value = null;
      }
      Object.defineProperty(out, name, { value, enumerable: true, writable: true, configurable: true });
    }
    return out;
  }

  function unmountDir(dir) {
    try { mod.FS.unmount(dir); } catch (_e) { /* ignore */ }
    try { mod.FS.rmdir(dir); } catch (_e) { /* ignore */ }
  }

  function closeRecord(h5) {
    const rec = openFiles.get(h5);
    if (!rec) return;
    openFiles.delete(h5);
    try { mod.close_file(rec.fileId); } catch (_e) { /* ignore */ }
    unmountDir(rec.dir);
  }

  function getOpen(h5) {
    const rec = typeof h5 === 'string' ? openFiles.get(h5) : null;
    if (!rec) throw mkErr('bad_handle', 'Unknown or closed HDF5 handle.');
    return rec;
  }

  function doInit(msg) {
    if (initPromise) return initPromise;
    if (typeof msg.h5wasmUrl !== 'string' || !H5WASM_URL_RE.test(msg.h5wasmUrl)) {
      return Promise.reject(mkErr('bad_format', 'Invalid h5wasm script URL.'));
    }
    if (!(msg.wasmBytes instanceof ArrayBuffer) || msg.wasmBytes.byteLength < 8) {
      return Promise.reject(mkErr('bad_format', 'Invalid h5wasm binary payload.'));
    }
    initPromise = (async () => {
      self.__LYRA_H5WASM_PRINT_ERR = (text) => {
        if (diagLines.length < 32) diagLines.push(String(text));
      };
      self.__LYRA_H5WASM_BINARY = new Uint8Array(msg.wasmBytes);
      importScripts(msg.h5wasmUrl);
      if (!self.h5wasm || !self.h5wasm.ready) {
        throw mkErr('bad_format', 'h5wasm failed to initialize.');
      }
      mod = await self.h5wasm.ready;
      try { delete self.__LYRA_H5WASM_BINARY; } catch (_e) { self.__LYRA_H5WASM_BINARY = null; }
      return { ready: true };
    })();
    return initPromise;
  }

  function doOpen(msg) {
    const file = msg.file;
    if (!file || (typeof Blob === 'function' && !(file instanceof Blob))) {
      throw mkErr('bad_format', 'Invalid file object.');
    }
    if (typeof msg.h5 !== 'string' || !msg.h5) throw mkErr('bad_handle', 'Invalid HDF5 handle.');
    if (openFiles.has(msg.h5)) closeRecord(msg.h5);
    const dir = '/m' + String(++mountSeq);
    const wrapped = typeof File === 'function'
      ? new File([file], 'f.h5', { lastModified: Number(file.lastModified) || 0 })
      : file;
    mod.FS.mkdir(dir);
    try {
      mod.FS.mount(mod.FS.filesystems.WORKERFS, { files: [wrapped] }, dir);
    } catch (_e) {
      unmountDir(dir);
      throw mkErr('read_failed', 'Could not mount local HDF5 file.');
    }
    let fileId = -1n;
    try {
      diagLines.length = 0;
      fileId = mod.open(dir + '/f.h5', mod.H5F_ACC_RDONLY, false, -1, -1);
      if (fileId == null || fileId < 0) {
        throw mkErr('bad_format', 'Not a valid HDF5 file.');
      }
      if (mod.get_type(fileId, '/') !== mod.H5G_GROUP) {
        throw mkErr('bad_format', 'Not a valid HDF5 file.');
      }
    } catch (err) {
      if (fileId != null && fileId >= 0) {
        try { mod.close_file(fileId); } catch (_ce) { /* ignore */ }
      }
      unmountDir(dir);
      throw (err && err.code) ? err : mkErr('bad_format', 'Not a valid HDF5 file.');
    }
    openFiles.set(msg.h5, { fileId, dir });
    return { size: Number(file.size) || 0 };
  }

  function doList(msg) {
    const rec = getOpen(msg.h5);
    const hpath = parseHdf5Path(msg.path, true);
    let limit = LIST_DEFAULT_LIMIT;
    if (msg.limit !== undefined && msg.limit !== null) {
      if (!Number.isSafeInteger(msg.limit) || msg.limit < 1) throw mkErr('bad_path', 'Invalid page limit.');
      limit = Math.min(LIST_MAX_LIMIT, msg.limit);
    }
    let offset = 0;
    if (msg.cursor !== undefined && msg.cursor !== null && msg.cursor !== '') {
      if (typeof msg.cursor !== 'string' || !CURSOR_RE.test(msg.cursor)) throw mkErr('bad_path', 'Invalid cursor.');
      offset = Number(msg.cursor);
      if (!Number.isSafeInteger(offset) || offset < 0) throw mkErr('bad_path', 'Invalid cursor.');
    }
    const objType = mod.get_type(rec.fileId, hpath);
    if (objType < 0) throw mkErr('not_found', 'HDF5 path not found.');
    if (objType !== mod.H5G_GROUP) throw mkErr('wrong_kind', 'HDF5 path is not a group.');
    const rawNames = mod.get_names(rec.fileId, hpath, false) || [];
    if (rawNames.length > GROUP_MAX_CHILDREN) {
      throw mkErr('too_large', 'HDF5 group exceeds the 20,000-entry limit.');
    }
    const names = rawNames.slice().sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
    const pageNames = names.slice(offset, offset + limit);
    const entries = new Array(pageNames.length);
    for (let i = 0; i < pageNames.length; i++) {
      const n = String(pageNames[i]);
      const childPath = hpath === '/' ? '/' + n : hpath + '/' + n;
      const t = mod.get_type(rec.fileId, childPath);
      const kind = t === mod.H5G_GROUP ? 'group' : t === mod.H5G_DATASET ? 'dataset' : 'other';
      entries[i] = { name: n, kind };
    }
    const cursor = offset + limit < names.length ? String(offset + limit) : null;
    return { entries, cursor };
  }

  function doMeta(msg) {
    const rec = getOpen(msg.h5);
    const hpath = parseHdf5Path(msg.path, false);
    const objType = mod.get_type(rec.fileId, hpath);
    if (objType < 0) throw mkErr('not_found', 'HDF5 path not found.');
    if (objType === mod.H5G_GROUP) {
      return {
        kind: 'group',
        shape: null,
        dtype: null,
        chunks: null,
        filters: [],
        attrs: readAttrs(rec.fileId, hpath),
      };
    }
    if (objType === mod.H5G_DATASET) {
      const dm = mod.get_dataset_metadata(rec.fileId, hpath);
      const rawFilters = mod.get_dataset_filters(rec.fileId, hpath) || [];
      const filters = rawFilters.map((f) => ({
        id: Number(f.id),
        name: String(f.name || ''),
        cd_values: Array.isArray(f.cd_values) ? f.cd_values.map(Number) : [],
      }));
      return {
        kind: 'dataset',
        shape: Array.isArray(dm.shape) ? dm.shape.map(Number) : null,
        dtype: formatDtype(dm),
        chunks: Array.isArray(dm.chunks) ? dm.chunks.map(Number) : null,
        filters,
        attrs: readAttrs(rec.fileId, hpath),
      };
    }
    return { kind: 'other', shape: null, dtype: null, chunks: null, filters: [], attrs: {} };
  }

  function resolveSliceSpec(dm) {
    const tc = mod.H5T_class_t;
    const t = dm.type;
    const size = Number(dm.size);
    if (t === tc.H5T_FLOAT.value) {
      if (size === 2) {
        if (!dm.ieee_float16) {
          throw mkErr('bad_format', '2-byte float dataset is not IEEE 754 binary16 (bfloat16 is unsupported).');
        }
        return { kind: 'numeric', Ctor: Uint16Array, dtype: '<f2' };
      }
      if (size === 4) return { kind: 'numeric', Ctor: Float32Array, dtype: '<f4' };
      if (size === 8) return { kind: 'numeric', Ctor: Float64Array, dtype: '<f8' };
      throw mkErr('bad_format', 'Unsupported HDF5 float width.');
    }
    if (t === tc.H5T_INTEGER.value) {
      const Ctor = intTypedArrayCtor(size, !!dm.signed);
      if (!Ctor) throw mkErr('bad_format', 'Unsupported HDF5 integer width.');
      return { kind: 'numeric', Ctor, dtype: formatDtype(dm) };
    }
    if (t === tc.H5T_ENUM.value && isH5pyBoolEnum(dm) && size === 1) {
      return { kind: 'numeric', Ctor: Uint8Array, dtype: 'bool' };
    }
    if (t === tc.H5T_STRING.value) {
      return { kind: 'string', Ctor: null, dtype: formatDtype(dm) };
    }
    throw mkErr('bad_format', 'Unsupported HDF5 dataset type.');
  }

  function doSlice(msg) {
    const rec = getOpen(msg.h5);
    const hpath = parseHdf5Path(msg.path, false);
    const objType = mod.get_type(rec.fileId, hpath);
    if (objType < 0) throw mkErr('not_found', 'HDF5 path not found.');
    if (objType !== mod.H5G_DATASET) throw mkErr('wrong_kind', 'HDF5 path is not a dataset.');
    const dm = mod.get_dataset_metadata(rec.fileId, hpath);
    if (!dm || !Array.isArray(dm.shape)) {
      throw mkErr('bad_format', 'Dataset has an empty or unsupported dataspace.');
    }
    const shape = dm.shape.map(Number);
    const selection = msg.selection;
    if (!Array.isArray(selection) || selection.length !== shape.length) {
      throw mkErr('bad_selection', 'Slice selection rank does not match dataset.');
    }
    const outShape = new Array(shape.length);
    let totalElems = 1n;
    for (let i = 0; i < shape.length; i++) {
      const pair = selection[i];
      if (!Array.isArray(pair) || pair.length !== 2) {
        throw mkErr('bad_selection', 'Each slice dimension must be [start, stop].');
      }
      const start = pair[0], stop = pair[1];
      if (!Number.isSafeInteger(start) || !Number.isSafeInteger(stop) || start < 0 || stop < start || stop > shape[i]) {
        throw mkErr('bad_selection', 'Slice selection is out of bounds.');
      }
      const len = stop - start;
      outShape[i] = len;
      totalElems *= BigInt(len);
    }

    const spec = resolveSliceSpec(dm);
    const elemSize = BigInt(Number(dm.size));
    const outBytesBig = totalElems * elemSize;
    if (outBytesBig > BigInt(SLICE_MAX_BYTES)) {
      throw mkErr('too_large', 'Slice exceeds the 32 MiB output limit.');
    }

    const rawFilters = mod.get_dataset_filters(rec.fileId, hpath) || [];
    for (let i = 0; i < rawFilters.length; i++) {
      const fid = Number(rawFilters[i].id);
      if (!SUPPORTED_FILTER_IDS.has(fid)) {
        const fname = rawFilters[i].name ? String(rawFilters[i].name) : ('id ' + String(fid));
        throw mkErr('filter_unavailable', 'Dataset uses an unavailable HDF5 filter (' + fname + ').');
      }
    }

    if (Array.isArray(dm.chunks) && dm.chunks.length === shape.length && shape.length > 0) {
      const chunks = dm.chunks.map(Number);
      let chunkElems = 1n;
      for (let d = 0; d < chunks.length; d++) {
        if (!Number.isFinite(chunks[d]) || chunks[d] <= 0) {
          throw mkErr('bad_format', 'Invalid HDF5 chunk dimensions.');
        }
        chunkElems *= BigInt(chunks[d]);
      }
      const chunkBytes = chunkElems * elemSize;
      if (chunkBytes > BigInt(CHUNK_MAX_BYTES)) {
        throw mkErr('chunk_too_large', 'Dataset chunk size exceeds the 64 MiB limit.');
      }
      if (totalElems > 0n) {
        let touched = 1n;
        for (let d = 0; d < chunks.length; d++) {
          const c = BigInt(chunks[d]);
          const first = BigInt(selection[d][0]) / c;
          const last = BigInt(selection[d][1] - 1) / c;
          touched *= (last - first + 1n);
        }
        if (touched * chunkBytes > BigInt(SLICE_CHUNK_BUDGET)) {
          throw mkErr('chunk_too_large', 'Slice touches more than 128 MiB of chunks.');
        }
      }
    }

    if (totalElems === 0n) {
      if (spec.kind === 'string') {
        return { result: { data: [], shape: outShape, dtype: spec.dtype }, transfer: null };
      }
      const empty = new spec.Ctor(0);
      return { result: { data: empty, shape: outShape, dtype: spec.dtype }, transfer: [empty.buffer] };
    }

    const nbytes = Number(outBytesBig);
    const ptr = mod._malloc(nbytes);
    if (ptr === 0) throw mkErr('too_large', 'Insufficient memory for HDF5 slice.');
    const count = shape.length > 0 ? outShape.map(BigInt) : null;
    const offset = shape.length > 0 ? selection.map((p) => BigInt(p[0])) : null;
    const strides = shape.length > 0 ? outShape.map(() => 1n) : null;
    let st = -1;
    let raw = null;
    let strings = null;
    try {
      diagLines.length = 0;
      st = mod.get_dataset_data(rec.fileId, hpath, count, offset, strides, BigInt(ptr));
      if (st < 0) {
        const diag = diagLines.join('\n');
        if (/H5Z|filter/i.test(diag)) {
          throw mkErr('filter_unavailable', 'Dataset filter is unavailable.');
        }
        throw mkErr('bad_format', 'Could not read dataset slice; the file may be corrupt or truncated.');
      }
      raw = mod.HEAPU8.slice(ptr, ptr + nbytes);
      if (spec.kind === 'string') {
        // Decode vlen pointers before reclaiming HDF5-allocated memory.
        strings = dm.vlen
          ? decodeVlenStrings(raw, dm.cset, SLICE_MAX_BYTES)
          : decodeFixedStrings(raw, Number(dm.size), dm.cset);
      }
    } finally {
      if (dm.vlen && st >= 0) {
        try {
          if (shape.length > 0) mod.reclaim_vlen_memory_count(rec.fileId, hpath, '', BigInt(ptr), count);
          else mod.reclaim_vlen_memory(rec.fileId, hpath, '', BigInt(ptr));
        } catch (_e) { /* ignore */ }
      }
      mod._free(ptr);
    }

    if (spec.kind === 'string') {
      return { result: { data: strings, shape: outShape, dtype: spec.dtype }, transfer: null };
    }
    const view = new spec.Ctor(raw.buffer);
    return { result: { data: view, shape: outShape, dtype: spec.dtype }, transfer: [view.buffer] };
  }

  self.onmessage = async function (ev) {
    const msg = ev && ev.data;
    if (!msg || typeof msg !== 'object') return;
    const id = msg.id;
    try {
      if (msg.type === 'init') {
        const res = await doInit(msg);
        self.postMessage({ id, ok: true, result: res });
        return;
      }
      if (!mod) throw mkErr('not_ready', 'HDF5 worker is not initialized.');
      if (msg.type === 'open') {
        self.postMessage({ id, ok: true, result: doOpen(msg) });
      } else if (msg.type === 'list') {
        self.postMessage({ id, ok: true, result: doList(msg) });
      } else if (msg.type === 'meta') {
        self.postMessage({ id, ok: true, result: doMeta(msg) });
      } else if (msg.type === 'slice') {
        const out = doSlice(msg);
        if (out.transfer) self.postMessage({ id, ok: true, result: out.result }, out.transfer);
        else self.postMessage({ id, ok: true, result: out.result });
      } else if (msg.type === 'close') {
        closeRecord(msg.h5);
        self.postMessage({ id, ok: true, result: null });
      } else {
        throw mkErr('not_allowed', 'Unsupported HDF5 command.');
      }
    } catch (err) {
      self.postMessage({ id, ok: false, error: normErr(err) });
    }
  };
})(typeof self !== 'undefined' ? self : globalThis);

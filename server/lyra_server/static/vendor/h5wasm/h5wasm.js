var h5wasm = (() => {
  var __defProp = Object.defineProperty;
  var __getOwnPropDesc = Object.getOwnPropertyDescriptor;
  var __getOwnPropNames = Object.getOwnPropertyNames;
  var __hasOwnProp = Object.prototype.hasOwnProperty;
  var __export = (target, all) => {
    for (var name in all)
      __defProp(target, name, { get: all[name], enumerable: true });
  };
  var __copyProps = (to, from, except, desc) => {
    if (from && typeof from === "object" || typeof from === "function") {
      for (let key of __getOwnPropNames(from))
        if (!__hasOwnProp.call(to, key) && key !== except)
          __defProp(to, key, { get: () => from[key], enumerable: !(desc = __getOwnPropDesc(from, key)) || desc.enumerable });
    }
    return to;
  };
  var __toCommonJS = (mod) => __copyProps(__defProp({}, "__esModule", { value: true }), mod);

  // dist/esm/hdf5_hl.js
  var hdf5_hl_exports = {};
  __export(hdf5_hl_exports, {
    ACCESS_MODES: () => ACCESS_MODES,
    Attribute: () => Attribute,
    BrokenSoftLink: () => BrokenSoftLink,
    Dataset: () => Dataset,
    DatasetRegion: () => DatasetRegion,
    Datatype: () => Datatype,
    ExternalLink: () => ExternalLink,
    FS: () => FS,
    File: () => File,
    Group: () => Group,
    LIBVER_BOUNDS_MAP: () => LIBVER_BOUNDS_MAP,
    Module: () => Module2,
    Reference: () => Reference,
    RegionReference: () => RegionReference,
    convertToLibverString: () => convertToLibverString,
    default: () => hdf5_hl_default,
    dtype_to_metadata: () => dtype_to_metadata,
    guess_metadata: () => guess_metadata,
    h5wasm: () => h5wasm,
    ready: () => ready
  });

  // dist/esm/hdf5_util.js
  var import_meta = {};
  async function Module(moduleArg = {}) {
    var Module3 = moduleArg;
    var ENVIRONMENT_IS_WEB = !!globalThis.window;
    var ENVIRONMENT_IS_WORKER = !!globalThis.WorkerGlobalScope;
    globalThis.process?.versions?.node && globalThis.process;
    var programArgs = [];
    var thisProgram = "./this.program";
    var quit_ = (status, toThrow) => {
      throw toThrow;
    };
    var _scriptName = import_meta.url;
    var scriptDirectory = "";
    function locateFile(path) {
      if (Module3["locateFile"]) return Module3["locateFile"](path, scriptDirectory);
      return scriptDirectory + path;
    }
    var readAsync, readBinary;
    if (ENVIRONMENT_IS_WEB || ENVIRONMENT_IS_WORKER) {
      try {
        scriptDirectory = new URL(".", _scriptName).href;
      } catch {
      }
      if (ENVIRONMENT_IS_WORKER) readBinary = (url) => {
        var xhr = new XMLHttpRequest();
        xhr.open("GET", url, false);
        xhr.responseType = "arraybuffer";
        xhr.send(null);
        return new Uint8Array(xhr.response);
      };
      readAsync = async (url) => {
        var response = await fetch(url, { credentials: "same-origin" });
        if (response.ok) return response.arrayBuffer();
        throw new Error(response.status + " : " + response.url);
      };
    }
    var out = console.log.bind(console);
    var err = console.error.bind(console);
    var dynamicLibraries = [];
    var ABORT = false;
    var EXITSTATUS;
    function assert(condition, text) {
      if (!condition) abort(text);
    }
    class EmscriptenEH {
    }
    function binaryDecode(bin) {
      for (var c, i = 0, l = bin.length, o = new Uint8Array(l); i < l; ++i) {
        c = bin.charCodeAt(i);
        o[i] = ~c >> 8 & c;
      }
      return o;
    }
    var runtimeInitialized = false;
    function getMemoryBuffer() {
      return wasmMemory.buffer;
    }
    function updateMemoryViews() {
      if (HEAP8?.buffer?.resizable) return;
      var b = getMemoryBuffer();
      HEAP8 = new Int8Array(b);
      HEAP16 = new Int16Array(b);
      Module3["HEAPU8"] = HEAPU8 = new Uint8Array(b);
      HEAPU16 = new Uint16Array(b);
      HEAP32 = new Int32Array(b);
      HEAPU32 = new Uint32Array(b);
      HEAPF32 = new Float32Array(b);
      HEAPF64 = new Float64Array(b);
      HEAP64 = new BigInt64Array(b);
      HEAPU64 = new BigUint64Array(b);
    }
    var __RELOC_FUNCS__ = [];
    function preRun() {
      var preRun2 = Module3["preRun"];
      if (preRun2) {
        if (typeof preRun2 === "function") preRun2 = [preRun2];
        onPreRuns.push(...preRun2);
      }
      callRuntimeCallbacks(onPreRuns);
    }
    function initRuntime() {
      runtimeInitialized = true;
      callRuntimeCallbacks(__RELOC_FUNCS__);
      if (!Module3["noFSInit"] && !FS2.initialized) FS2.init();
      TTY.init();
      wasmExports["__wasm_call_ctors"]();
      callRuntimeCallbacks(onPostCtors);
      FS2.ignorePermissions = false;
    }
    function postRun() {
      var postRun2 = Module3["postRun"];
      if (postRun2) {
        if (typeof postRun2 === "function") postRun2 = [postRun2];
        onPostRuns.push(...postRun2);
      }
      callRuntimeCallbacks(onPostRuns);
    }
    function abort(what) {
      Module3["onAbort"]?.(what);
      what = `Aborted(${what})`;
      err(what);
      ABORT = true;
      what += ". Build with -sASSERTIONS for more info.";
      throw new WebAssembly.RuntimeError(what);
    }
    var wasmBinaryFile;
    function findWasmBinary() {
      var b = typeof globalThis !== "undefined" ? globalThis.__LYRA_H5WASM_BINARY : null;
      if (!b) throw new Error("h5wasm binary not provided");
      return b instanceof Uint8Array ? b : new Uint8Array(b);
    }
    function getBinarySync(file) {
      return file;
    }
    async function getWasmBinary(binaryFile) {
      return getBinarySync(binaryFile);
    }
    async function instantiateArrayBuffer(binaryFile, imports) {
      try {
        var binary = await getWasmBinary(binaryFile);
        var instance = await WebAssembly.instantiate(binary, imports);
        return instance;
      } catch (reason) {
        err(`failed to asynchronously prepare wasm: ${reason}`);
        abort(reason);
      }
    }
    async function instantiateAsync(binary, binaryFile, imports) {
      return instantiateArrayBuffer(binaryFile, imports);
    }
    function getWasmImports() {
      var GOTProxyHandler = new Proxy(/* @__PURE__ */ new Set([]), GOTHandler);
      var imports = { env: wasmImports, wasi_snapshot_preview1: wasmImports, "GOT.mem": GOTProxyHandler, "GOT.func": GOTProxyHandler };
      return imports;
    }
    class ExitStatus {
      name = "ExitStatus";
      constructor(status) {
        this.message = `Program terminated with exit(${status})`;
        this.status = status;
      }
    }
    var GOT = {};
    var GOTHandler = { get(weakImports, symName) {
      var rtn = GOT[symName];
      if (!rtn) rtn = GOT[symName] = new WebAssembly.Global({ value: "i32", mutable: true }, -1);
      if (!weakImports.has(symName)) rtn.required = true;
      return rtn;
    } };
    var HEAP16;
    var HEAP32;
    var HEAP64;
    var HEAP8;
    var HEAPF32;
    var HEAPF64;
    var HEAPU16;
    var HEAPU32;
    var HEAPU64;
    var HEAPU8;
    var callRuntimeCallbacks = (callbacks) => {
      while (callbacks.length > 0) callbacks.shift()(Module3);
    };
    var onPostRuns = [];
    var onPreRuns = [];
    var UTF8Decoder = globalThis.TextDecoder && new TextDecoder();
    var findStringEnd = (heapOrArray, idx, maxBytesToRead, ignoreNul) => {
      var maxIdx = idx + maxBytesToRead;
      if (ignoreNul) return maxIdx;
      while (heapOrArray[idx] && !(idx >= maxIdx)) ++idx;
      return idx;
    };
    var UTF8ArrayToString = (heapOrArray, idx = 0, maxBytesToRead, ignoreNul) => {
      var endPtr = findStringEnd(heapOrArray, idx, maxBytesToRead, ignoreNul);
      if (endPtr - idx > 16 && heapOrArray.buffer && UTF8Decoder) return UTF8Decoder.decode(heapOrArray.subarray(idx, endPtr));
      var str = "";
      while (idx < endPtr) {
        var u0 = heapOrArray[idx++];
        if (!(u0 & 128)) {
          str += String.fromCharCode(u0);
          continue;
        }
        var u1 = heapOrArray[idx++] & 63;
        if ((u0 & 224) == 192) {
          str += String.fromCharCode((u0 & 31) << 6 | u1);
          continue;
        }
        var u2 = heapOrArray[idx++] & 63;
        if ((u0 & 240) == 224) u0 = (u0 & 15) << 12 | u1 << 6 | u2;
        else u0 = (u0 & 7) << 18 | u1 << 12 | u2 << 6 | heapOrArray[idx++] & 63;
        if (u0 < 65536) str += String.fromCharCode(u0);
        else {
          var ch = u0 - 65536;
          str += String.fromCharCode(55296 | ch >> 10, 56320 | ch & 1023);
        }
      }
      return str;
    };
    var getDylinkMetadata = (binary) => {
      var offset = 0;
      var end = 0;
      function getU8() {
        return binary[offset++];
      }
      function getLEB() {
        var ret = 0;
        var mul = 1;
        while (1) {
          var byte = binary[offset++];
          ret += (byte & 127) * mul;
          mul *= 128;
          if (!(byte & 128)) break;
        }
        return ret;
      }
      function getString() {
        var len = getLEB();
        offset += len;
        return UTF8ArrayToString(binary, offset - len, len);
      }
      function getStringList() {
        var count2 = getLEB();
        var rtn = [];
        while (count2--) rtn.push(getString());
        return rtn;
      }
      function failIf(condition, message) {
        if (condition) throw new Error(message);
      }
      if (binary instanceof WebAssembly.Module) {
        var dylinkSection = WebAssembly.Module.customSections(binary, "dylink.0");
        failIf(!dylinkSection.length, "need dylink section");
        binary = new Uint8Array(dylinkSection[0]);
        end = binary.length;
      } else {
        var int32View = new Uint32Array(new Uint8Array(binary.subarray(0, 24)).buffer);
        var magicNumberFound = int32View[0] == 1836278016;
        failIf(!magicNumberFound, "need to see wasm magic number");
        failIf(binary[8], "need the dylink section to be first");
        offset = 9;
        var section_size = getLEB();
        end = offset + section_size;
        var name = getString();
        failIf(name !== "dylink.0");
      }
      var customSection = { neededDynlibs: [], tlsExports: /* @__PURE__ */ new Set(), weakImports: /* @__PURE__ */ new Set(), runtimePaths: [] };
      while (offset < end) {
        var subsectionType = getU8();
        var subsectionSize = getLEB();
        if (subsectionType === 1) {
          customSection.memorySize = getLEB();
          customSection.memoryAlign = getLEB();
          customSection.tableSize = getLEB();
          customSection.tableAlign = getLEB();
        } else if (subsectionType === 2) customSection.neededDynlibs = getStringList();
        else if (subsectionType === 3) {
          var count = getLEB();
          while (count--) {
            var symname = getString();
            var flags = getLEB();
            if (flags & 256) customSection.tlsExports.add(symname);
          }
        } else if (subsectionType === 4) {
          count = getLEB();
          while (count--) {
            getString();
            symname = getString();
            flags = getLEB();
            if ((flags & 3) == 1) customSection.weakImports.add(symname);
          }
        } else if (subsectionType === 5) customSection.runtimePaths = getStringList();
        else if (subsectionType === 6) {
          var arch = getString();
          failIf(arch !== "wasm32", `incorrect architecture (${arch} vs wasm32)`);
        } else offset += subsectionSize;
      }
      return customSection;
    };
    var FS_createDataFile = (...args) => FS2.createDataFile(...args);
    var preloadPlugins = [];
    var FS_handledByPreloadPlugin = async (byteArray, fullname) => {
      if (typeof Browser !== "undefined") Browser.init();
      for (var plugin of preloadPlugins) if (plugin["canHandle"](fullname)) return plugin["handle"](byteArray, fullname);
      return byteArray;
    };
    var PATH = { isAbs: (path) => path.charAt(0) === "/", splitPath: (filename) => /^(\/?|)([\s\S]*?)((?:\.{1,2}|[^\/]+?|)(\.[^.\/]*|))(?:[\/]*)$/.exec(filename).slice(1), normalizeArray: (parts, allowAboveRoot) => {
      var up = 0;
      for (var i = parts.length - 1; i >= 0; i--) {
        var last = parts[i];
        if (last === ".") parts.splice(i, 1);
        else if (last === "..") {
          parts.splice(i, 1);
          up++;
        } else if (up) {
          parts.splice(i, 1);
          up--;
        }
      }
      if (allowAboveRoot) for (; up; up--) parts.unshift("..");
      return parts;
    }, normalize: (path) => {
      var isAbsolute = PATH.isAbs(path), trailingSlash = path.slice(-1) === "/";
      path = PATH.normalizeArray(path.split("/").filter((p) => !!p), !isAbsolute).join("/");
      if (!path && !isAbsolute) path = ".";
      if (path && trailingSlash) path += "/";
      return (isAbsolute ? "/" : "") + path;
    }, dirname: (path) => {
      var result = PATH.splitPath(path), root = result[0], dir = result[1];
      if (!root && !dir) return ".";
      if (dir) dir = dir.slice(0, -1);
      return root + dir;
    }, basename: (path) => path && path.match(/([^\/]+|\/)\/*$/)[1], join: (...paths) => PATH.normalize(paths.join("/")), join2: (l, r) => PATH.normalize(l + "/" + r) };
    var PATH_FS = { resolve: (...args) => {
      var resolvedPath = "", resolvedAbsolute = false;
      for (var i = args.length - 1; i >= -1 && !resolvedAbsolute; i--) {
        var path = i >= 0 ? args[i] : FS2.cwd();
        if (typeof path !== "string") throw new TypeError("Arguments to path.resolve must be strings");
        else if (!path) return "";
        resolvedPath = path + "/" + resolvedPath;
        resolvedAbsolute = PATH.isAbs(path);
      }
      resolvedPath = PATH.normalizeArray(resolvedPath.split("/").filter((p) => !!p), !resolvedAbsolute).join("/");
      return (resolvedAbsolute ? "/" : "") + resolvedPath || ".";
    }, relative: (from, to) => {
      from = PATH_FS.resolve(from).slice(1);
      to = PATH_FS.resolve(to).slice(1);
      function trim(arr) {
        var start = 0;
        for (; start < arr.length; start++) if (arr[start] !== "") break;
        var end = arr.length - 1;
        for (; end >= 0; end--) if (arr[end] !== "") break;
        if (start > end) return [];
        return arr.slice(start, end - start + 1);
      }
      var fromParts = trim(from.split("/"));
      var toParts = trim(to.split("/"));
      var length = Math.min(fromParts.length, toParts.length);
      var samePartsLength = length;
      for (var i = 0; i < length; i++) if (fromParts[i] !== toParts[i]) {
        samePartsLength = i;
        break;
      }
      var outputParts = [];
      for (i = samePartsLength; i < fromParts.length; i++) outputParts.push("..");
      outputParts = outputParts.concat(toParts.slice(samePartsLength));
      return outputParts.join("/");
    } };
    var dependenciesPromise = null;
    var dependenciesPromiseResolve = null;
    var resolveRunDependencies = async () => dependenciesPromise;
    var runDependencies = 0;
    var removeRunDependency = () => {
      runDependencies--;
      Module3["monitorRunDependencies"]?.(runDependencies);
      if (!runDependencies) dependenciesPromiseResolve();
    };
    var addRunDependency = () => {
      if (!runDependencies) dependenciesPromise = new Promise((resolve) => dependenciesPromiseResolve = resolve);
      runDependencies++;
      Module3["monitorRunDependencies"]?.(runDependencies);
    };
    var asyncLoad = async (url) => {
      var arrayBuffer = await readAsync(url);
      return new Uint8Array(arrayBuffer);
    };
    var getUniqueRunDependency = (id) => id;
    var FS_preloadFile = async (parent, name, url, canRead, canWrite, dontCreateFile, canOwn, preFinish) => {
      var fullname = name ? PATH_FS.resolve(PATH.join2(parent, name)) : parent;
      getUniqueRunDependency(`cp ${fullname}`);
      addRunDependency();
      try {
        var byteArray = url;
        if (typeof url === "string") byteArray = await asyncLoad(url);
        byteArray = await FS_handledByPreloadPlugin(byteArray, fullname);
        preFinish?.();
        if (!dontCreateFile) FS_createDataFile(parent, name, byteArray, canRead, canWrite, canOwn);
      } finally {
        removeRunDependency();
      }
    };
    var lengthBytesUTF8 = (str) => {
      var len = 0;
      for (var i = 0; i < str.length; ++i) {
        var u = str.codePointAt(i);
        if (u <= 127) len++;
        else if (u <= 2047) len += 2;
        else if (u <= 65535) len += 3;
        else {
          len += 4;
          i++;
        }
      }
      return len;
    };
    var stringToUTF8Array = (str, heap, outIdx, maxBytesToWrite) => {
      if (!(maxBytesToWrite > 0)) return 0;
      var startIdx = outIdx;
      var endIdx = outIdx + maxBytesToWrite - 1;
      for (var i = 0; i < str.length; ++i) {
        var u = str.codePointAt(i);
        if (u <= 127) {
          if (outIdx >= endIdx) break;
          heap[outIdx++] = u;
        } else if (u <= 2047) {
          if (outIdx + 1 >= endIdx) break;
          heap[outIdx++] = 192 | u >> 6;
          heap[outIdx++] = 128 | u & 63;
        } else if (u <= 65535) {
          if (outIdx + 2 >= endIdx) break;
          heap[outIdx++] = 224 | u >> 12;
          heap[outIdx++] = 128 | u >> 6 & 63;
          heap[outIdx++] = 128 | u & 63;
        } else {
          if (outIdx + 3 >= endIdx) break;
          heap[outIdx++] = 240 | u >> 18;
          heap[outIdx++] = 128 | u >> 12 & 63;
          heap[outIdx++] = 128 | u >> 6 & 63;
          heap[outIdx++] = 128 | u & 63;
          i++;
        }
      }
      heap[outIdx] = 0;
      return outIdx - startIdx;
    };
    var intArrayFromString = (stringy, dontAddNull, length) => {
      var len = length > 0 ? length : lengthBytesUTF8(stringy) + 1;
      var u8array = new Array(len);
      var numBytesWritten = stringToUTF8Array(stringy, u8array, 0, u8array.length);
      if (dontAddNull) u8array.length = numBytesWritten;
      return u8array;
    };
    var FS_fileDataToTypedArray = (data) => {
      if (typeof data === "string") data = intArrayFromString(data, true);
      if (!data.subarray) data = new Uint8Array(data);
      return data;
    };
    var FS_getMode = (canRead, canWrite) => {
      var mode = 0;
      if (canRead) mode |= 365;
      if (canWrite) mode |= 146;
      return mode;
    };
    var FS_modeStringToFlags = (str) => {
      if (typeof str !== "string") return str;
      var flagModes = { r: 0, "r+": 2, w: 577, "w+": 578, a: 1089, "a+": 1090 };
      var flags = flagModes[str];
      if (typeof flags === "undefined") throw new Error(`Unknown file open mode: ${str}`);
      return flags;
    };
    var mmapAlloc = () => {
      abort();
    };
    var MEMFS = { ops_table: null, mount(mount) {
      return MEMFS.createNode(null, "/", 16895, 0);
    }, createNode(parent, name, mode, dev) {
      if (FS2.isBlkdev(mode) || FS2.isFIFO(mode)) throw new FS2.ErrnoError(63);
      MEMFS.ops_table ||= { dir: { node: { getattr: MEMFS.node_ops.getattr, setattr: MEMFS.node_ops.setattr, lookup: MEMFS.node_ops.lookup, mknod: MEMFS.node_ops.mknod, rename: MEMFS.node_ops.rename, unlink: MEMFS.node_ops.unlink, rmdir: MEMFS.node_ops.rmdir, readdir: MEMFS.node_ops.readdir, symlink: MEMFS.node_ops.symlink }, stream: { llseek: MEMFS.stream_ops.llseek } }, file: { node: { getattr: MEMFS.node_ops.getattr, setattr: MEMFS.node_ops.setattr }, stream: { llseek: MEMFS.stream_ops.llseek, read: MEMFS.stream_ops.read, write: MEMFS.stream_ops.write, mmap: MEMFS.stream_ops.mmap, msync: MEMFS.stream_ops.msync } }, link: { node: { getattr: MEMFS.node_ops.getattr, setattr: MEMFS.node_ops.setattr, readlink: MEMFS.node_ops.readlink }, stream: {} }, chrdev: { node: { getattr: MEMFS.node_ops.getattr, setattr: MEMFS.node_ops.setattr }, stream: FS2.chrdev_stream_ops } };
      var node = FS2.createNode(parent, name, mode, dev);
      if (FS2.isDir(node.mode)) {
        node.node_ops = MEMFS.ops_table.dir.node;
        node.stream_ops = MEMFS.ops_table.dir.stream;
        node.contents = {};
      } else if (FS2.isFile(node.mode)) {
        node.node_ops = MEMFS.ops_table.file.node;
        node.stream_ops = MEMFS.ops_table.file.stream;
        node.usedBytes = 0;
        node.contents = MEMFS.emptyFileContents ??= new Uint8Array(0);
      } else if (FS2.isLink(node.mode)) {
        node.node_ops = MEMFS.ops_table.link.node;
        node.stream_ops = MEMFS.ops_table.link.stream;
      } else if (FS2.isChrdev(node.mode)) {
        node.node_ops = MEMFS.ops_table.chrdev.node;
        node.stream_ops = MEMFS.ops_table.chrdev.stream;
      }
      node.atime = node.mtime = node.ctime = Date.now();
      if (parent) {
        parent.contents[name] = node;
        parent.atime = parent.mtime = parent.ctime = node.atime;
      }
      return node;
    }, getFileDataAsTypedArray(node) {
      return node.contents.subarray(0, node.usedBytes);
    }, expandFileStorage(node, newCapacity) {
      var prevCapacity = node.contents.length;
      if (prevCapacity >= newCapacity) return;
      newCapacity = Math.max(newCapacity, prevCapacity * (prevCapacity < 1048576 ? 2 : 1.125) >>> 0);
      if (prevCapacity) newCapacity = Math.max(newCapacity, 256);
      var oldContents = MEMFS.getFileDataAsTypedArray(node);
      node.contents = new Uint8Array(newCapacity);
      node.contents.set(oldContents);
    }, resizeFileStorage(node, newSize) {
      if (node.usedBytes == newSize) return;
      var oldContents = node.contents;
      node.contents = new Uint8Array(newSize);
      node.contents.set(oldContents.subarray(0, Math.min(newSize, node.usedBytes)));
      node.usedBytes = newSize;
    }, node_ops: { getattr(node) {
      var attr = {};
      attr.dev = FS2.isChrdev(node.mode) ? node.id : 1;
      attr.ino = node.id;
      attr.mode = node.mode;
      attr.nlink = 1;
      attr.uid = 0;
      attr.gid = 0;
      attr.rdev = node.rdev;
      if (FS2.isDir(node.mode)) attr.size = 4096;
      else if (FS2.isFile(node.mode)) attr.size = node.usedBytes;
      else if (FS2.isLink(node.mode)) attr.size = node.link.length;
      else attr.size = 0;
      attr.atime = new Date(node.atime);
      attr.mtime = new Date(node.mtime);
      attr.ctime = new Date(node.ctime);
      attr.blksize = 4096;
      attr.blocks = Math.ceil(attr.size / attr.blksize);
      return attr;
    }, setattr(node, attr) {
      for (const key of ["mode", "atime", "mtime", "ctime"]) if (attr[key] != null) node[key] = attr[key];
      if (attr.size !== void 0) MEMFS.resizeFileStorage(node, attr.size);
    }, lookup(parent, name) {
      if (!MEMFS.doesNotExistError) {
        MEMFS.doesNotExistError = new FS2.ErrnoError(44);
        MEMFS.doesNotExistError.stack = "<generic error, no stack>";
      }
      throw MEMFS.doesNotExistError;
    }, mknod(parent, name, mode, dev) {
      return MEMFS.createNode(parent, name, mode, dev);
    }, rename(old_node, new_dir, new_name) {
      var new_node;
      try {
        new_node = FS2.lookupNode(new_dir, new_name);
      } catch (e) {
      }
      if (new_node && FS2.isDir(old_node.mode)) for (var i in new_node.contents) throw new FS2.ErrnoError(55);
      delete old_node.parent.contents[old_node.name];
      new_dir.contents[new_name] = old_node;
      old_node.name = new_name;
      new_dir.ctime = new_dir.mtime = old_node.parent.ctime = old_node.parent.mtime = Date.now();
    }, unlink(parent, name) {
      delete parent.contents[name];
      parent.ctime = parent.mtime = Date.now();
    }, rmdir(parent, name) {
      var node = FS2.lookupNode(parent, name);
      for (var i in node.contents) throw new FS2.ErrnoError(55);
      delete parent.contents[name];
      parent.ctime = parent.mtime = Date.now();
    }, readdir(node) {
      return [".", "..", ...Object.keys(node.contents)];
    }, symlink(parent, newname, oldpath) {
      var node = MEMFS.createNode(parent, newname, 41471, 0);
      node.link = oldpath;
      return node;
    }, readlink(node) {
      if (!FS2.isLink(node.mode)) throw new FS2.ErrnoError(28);
      return node.link;
    } }, stream_ops: { read(stream, buffer, offset, length, position) {
      var contents = stream.node.contents;
      if (position >= stream.node.usedBytes) return 0;
      var size = Math.min(stream.node.usedBytes - position, length);
      buffer.set(contents.subarray(position, position + size), offset);
      return size;
    }, write(stream, buffer, offset, length, position, canOwn) {
      if (buffer.buffer === HEAP8.buffer) canOwn = false;
      if (!length) return 0;
      var node = stream.node;
      node.mtime = node.ctime = Date.now();
      if (canOwn) {
        node.contents = buffer.subarray(offset, offset + length);
        node.usedBytes = length;
      } else if (!node.usedBytes && !position) {
        node.contents = buffer.slice(offset, offset + length);
        node.usedBytes = length;
      } else {
        MEMFS.expandFileStorage(node, position + length);
        node.contents.set(buffer.subarray(offset, offset + length), position);
        node.usedBytes = Math.max(node.usedBytes, position + length);
      }
      return length;
    }, llseek(stream, offset, whence) {
      var position = offset;
      if (whence === 1) position += stream.position;
      else if (whence === 2) {
        if (FS2.isFile(stream.node.mode)) position += stream.node.usedBytes;
      }
      if (position < 0) throw new FS2.ErrnoError(28);
      return position;
    }, mmap(stream, length, position, prot, flags) {
      if (!FS2.isFile(stream.node.mode)) throw new FS2.ErrnoError(43);
      var ptr;
      var allocated;
      var contents = stream.node.contents;
      if (!(flags & 2) && contents.buffer === HEAP8.buffer) {
        allocated = false;
        ptr = contents.byteOffset;
      } else {
        allocated = true;
        ptr = mmapAlloc();
        if (!ptr) throw new FS2.ErrnoError(48);
        if (contents) {
          if (position > 0 || position + length < contents.length) if (contents.subarray) contents = contents.subarray(position, position + length);
          else contents = contents.slice(position, position + length);
          HEAP8.set(contents, ptr);
        }
      }
      return { ptr, allocated };
    }, msync(stream, buffer, offset, length, mmapFlags) {
      MEMFS.stream_ops.write(stream, buffer, 0, length, offset, false);
      return 0;
    } } };
    var IDBFS = { dbs: /* @__PURE__ */ new Map(), indexedDB: () => indexedDB, queuePersist: (mount) => {
      function onPersistComplete() {
        if (mount.idbPersistState === "again") startPersist();
        else {
          mount.idbPersistState = 0;
          IDBFS.onAutoPersistStateChanged?.(false);
        }
      }
      function startPersist() {
        mount.idbPersistState = "idb";
        IDBFS.onAutoPersistStateChanged?.(true);
        IDBFS.syncfs(mount, false, onPersistComplete);
      }
      if (!mount.idbPersistState) mount.idbPersistState = setTimeout(startPersist, 0);
      else if (mount.idbPersistState === "idb") mount.idbPersistState = "again";
    }, mount: (mount) => {
      var mnt = MEMFS.mount(mount);
      if (mount?.opts?.autoPersist) {
        mount.idbPersistState = 0;
        var memfs_node_ops = mnt.node_ops;
        mnt.node_ops = { ...mnt.node_ops };
        mnt.node_ops.mknod = (parent, name, mode, dev) => {
          var node = memfs_node_ops.mknod(parent, name, mode, dev);
          node.node_ops = mnt.node_ops;
          node.idbfs_mount = mnt.mount;
          node.memfs_stream_ops = node.stream_ops;
          node.stream_ops = { ...node.stream_ops };
          node.stream_ops.write = (stream, buffer, offset, length, position, canOwn) => {
            stream.node.isModified = true;
            return node.memfs_stream_ops.write(stream, buffer, offset, length, position, canOwn);
          };
          node.stream_ops.close = (stream) => {
            var n = stream.node;
            if (n.isModified) {
              IDBFS.queuePersist(n.idbfs_mount);
              n.isModified = false;
            }
            if (n.memfs_stream_ops.close) return n.memfs_stream_ops.close(stream);
          };
          IDBFS.queuePersist(mnt.mount);
          return node;
        };
        mnt.node_ops.rmdir = (...args) => (IDBFS.queuePersist(mnt.mount), memfs_node_ops.rmdir(...args));
        mnt.node_ops.symlink = (...args) => (IDBFS.queuePersist(mnt.mount), memfs_node_ops.symlink(...args));
        mnt.node_ops.unlink = (...args) => (IDBFS.queuePersist(mnt.mount), memfs_node_ops.unlink(...args));
        mnt.node_ops.rename = (...args) => (IDBFS.queuePersist(mnt.mount), memfs_node_ops.rename(...args));
      }
      return mnt;
    }, syncfs: (mount, populate, callback) => {
      IDBFS.getLocalSet(mount, (err2, local) => {
        if (err2) return callback(err2);
        IDBFS.getRemoteSet(mount, (err3, remote) => {
          if (err3) return callback(err3);
          var src = populate ? remote : local;
          var dst = populate ? local : remote;
          IDBFS.reconcile(src, dst, callback);
        });
      });
    }, quit: () => {
      for (var value of IDBFS.dbs.values()) value.close();
      IDBFS.dbs.clear();
    }, getDB: (name, callback) => {
      var db = IDBFS.dbs.get(name);
      if (db) return callback(null, db);
      var req;
      try {
        req = IDBFS.indexedDB().open(name, 21);
      } catch (e) {
        return callback(e);
      }
      if (!req) return callback("Unable to connect to IndexedDB");
      req.onupgradeneeded = (e) => {
        var db2 = e.target.result;
        var transaction = e.target.transaction;
        var fileStore;
        if (db2.objectStoreNames.contains("FILE_DATA")) fileStore = transaction.objectStore("FILE_DATA");
        else fileStore = db2.createObjectStore("FILE_DATA");
        if (!fileStore.indexNames.contains("timestamp")) fileStore.createIndex("timestamp", "timestamp", { unique: false });
      };
      req.onsuccess = () => {
        db = req.result;
        IDBFS.dbs.set(name, db);
        callback(null, db);
      };
      req.onerror = (e) => {
        callback(e.target.error);
        e.preventDefault();
      };
    }, getLocalSet: (mount, callback) => {
      var entries = /* @__PURE__ */ new Map();
      function isRealDir(p) {
        return p !== "." && p !== "..";
      }
      function toAbsolute(root) {
        return (p) => PATH.join2(root, p);
      }
      var check = FS2.readdir(mount.mountpoint).filter(isRealDir).map(toAbsolute(mount.mountpoint));
      while (check.length) {
        var path = check.pop();
        var stat;
        try {
          stat = FS2.lstat(path);
        } catch (e) {
          return callback(e);
        }
        if (FS2.isDir(stat.mode)) check.push(...FS2.readdir(path).filter(isRealDir).map(toAbsolute(path)));
        entries.set(path, { timestamp: stat.mtime });
      }
      return callback(null, { type: "local", entries });
    }, getRemoteSet: (mount, callback) => {
      var entries = /* @__PURE__ */ new Map();
      IDBFS.getDB(mount.mountpoint, (err2, db) => {
        if (err2) return callback(err2);
        try {
          var transaction = db.transaction(["FILE_DATA"], "readonly");
          transaction.onerror = (e) => {
            callback(e.target.error);
            e.preventDefault();
          };
          var store = transaction.objectStore("FILE_DATA");
          var index = store.index("timestamp");
          index.openKeyCursor().onsuccess = (event) => {
            var cursor = event.target.result;
            if (!cursor) return callback(null, { type: "remote", db, entries });
            entries.set(cursor.primaryKey, { timestamp: cursor.key });
            cursor.continue();
          };
        } catch (e) {
          return callback(e);
        }
      });
    }, loadLocalEntry: (path, callback) => {
      var stat, node;
      try {
        var lookup = FS2.lookupPath(path);
        node = lookup.node;
        stat = FS2.lstat(path);
      } catch (e) {
        return callback(e);
      }
      if (FS2.isDir(stat.mode)) return callback(null, { timestamp: stat.mtime, mode: stat.mode });
      else if (FS2.isLink(stat.mode)) return callback(null, { timestamp: stat.mtime, mode: stat.mode, link: node.link });
      else if (FS2.isFile(stat.mode)) {
        node.contents = MEMFS.getFileDataAsTypedArray(node);
        return callback(null, { timestamp: stat.mtime, mode: stat.mode, contents: node.contents });
      } else return callback(new Error("node type not supported"));
    }, storeLocalEntry: (path, entry, callback) => {
      try {
        if (FS2.isDir(entry["mode"])) FS2.mkdirTree(path, entry["mode"]);
        else if (FS2.isLink(entry["mode"])) FS2.symlink(entry["link"], path);
        else if (FS2.isFile(entry["mode"])) FS2.writeFile(path, entry["contents"], { canOwn: true });
        else return callback(new Error("node type not supported"));
        FS2.chmod(path, entry["mode"]);
        FS2.utime(path, entry["timestamp"], entry["timestamp"]);
      } catch (e) {
        return callback(e);
      }
      callback(null);
    }, removeLocalEntry: (path, callback) => {
      try {
        var stat = FS2.lstat(path);
        if (FS2.isDir(stat.mode)) FS2.rmdir(path);
        else FS2.unlink(path);
      } catch (e) {
        return callback(e);
      }
      callback(null);
    }, loadRemoteEntry: (store, path, callback) => {
      var req = store.get(path);
      req.onsuccess = (event) => callback(null, event.target.result);
      req.onerror = (e) => {
        callback(e.target.error);
        e.preventDefault();
      };
    }, storeRemoteEntry: (store, path, entry, callback) => {
      try {
        var req = store.put(entry, path);
      } catch (e) {
        callback(e);
        return;
      }
      req.onsuccess = () => callback();
      req.onerror = (e) => {
        callback(e.target.error);
        e.preventDefault();
      };
    }, removeRemoteEntry: (store, path, callback) => {
      var req = store.delete(path);
      req.onsuccess = () => callback();
      req.onerror = (e) => {
        callback(e.target.error);
        e.preventDefault();
      };
    }, reconcile: (src, dst, callback) => {
      var total = 0;
      var create = [];
      for (var [key, e] of src.entries) {
        var e2 = dst.entries.get(key);
        if (!e2 || e["timestamp"].getTime() != e2["timestamp"].getTime()) {
          create.push(key);
          total++;
        }
      }
      var remove = [];
      for (var key of dst.entries.keys()) if (!src.entries.has(key)) {
        remove.push(key);
        total++;
      }
      if (!total) return callback(null);
      var errored = false;
      var db = src.type === "remote" ? src.db : dst.db;
      var transaction = db.transaction(["FILE_DATA"], "readwrite");
      var store = transaction.objectStore("FILE_DATA");
      function done(err2) {
        if (err2 && !errored) {
          errored = true;
          return callback(err2);
        }
      }
      transaction.onerror = transaction.onabort = (e3) => {
        done(e3.target.error);
        e3.preventDefault();
      };
      transaction.oncomplete = () => {
        if (!errored) callback(null);
      };
      for (const path2 of create.sort()) if (dst.type === "local") IDBFS.loadRemoteEntry(store, path2, (err2, entry) => {
        if (err2) return done(err2);
        IDBFS.storeLocalEntry(path2, entry, done);
      });
      else IDBFS.loadLocalEntry(path2, (err2, entry) => {
        if (err2) return done(err2);
        IDBFS.storeRemoteEntry(store, path2, entry, done);
      });
      for (var path of remove.sort().reverse()) if (dst.type === "local") IDBFS.removeLocalEntry(path, done);
      else IDBFS.removeRemoteEntry(store, path, done);
    } };
    var FS_stdin_getChar_buffer = [];
    var FS_stdin_getChar = () => {
      if (!FS_stdin_getChar_buffer.length) {
        var result = null;
        if (globalThis.window?.prompt) {
          result = window.prompt("Input: ");
          if (result !== null) result += "\n";
        }
        if (!result) return null;
        FS_stdin_getChar_buffer = intArrayFromString(result, true);
      }
      return FS_stdin_getChar_buffer.shift();
    };
    var TTY = { ttys: [], init() {
    }, shutdown() {
    }, register(dev, ops) {
      TTY.ttys[dev] = { input: [], output: [], ops };
      FS2.registerDevice(dev, TTY.stream_ops);
    }, stream_ops: { open(stream) {
      var tty = TTY.ttys[stream.node.rdev];
      if (!tty) throw new FS2.ErrnoError(43);
      stream.tty = tty;
      stream.seekable = false;
    }, close(stream) {
      stream.tty.ops.fsync(stream.tty);
    }, fsync(stream) {
      stream.tty.ops.fsync(stream.tty);
    }, read(stream, buffer, offset, length, pos) {
      if (!stream.tty || !stream.tty.ops.get_char) throw new FS2.ErrnoError(60);
      var bytesRead = 0;
      for (var i = 0; i < length; i++) {
        var result;
        try {
          result = stream.tty.ops.get_char(stream.tty);
        } catch (e) {
          throw new FS2.ErrnoError(29);
        }
        if (result === void 0 && !bytesRead) throw new FS2.ErrnoError(6);
        if (result === null || result === void 0) break;
        bytesRead++;
        buffer[offset + i] = result;
        if (result === 10) break;
      }
      if (bytesRead) stream.node.atime = Date.now();
      return bytesRead;
    }, write(stream, buffer, offset, length, pos) {
      if (!stream.tty || !stream.tty.ops.put_char) throw new FS2.ErrnoError(60);
      try {
        for (var i = 0; i < length; i++) stream.tty.ops.put_char(stream.tty, buffer[offset + i]);
      } catch (e) {
        throw new FS2.ErrnoError(29);
      }
      if (length) stream.node.mtime = stream.node.ctime = Date.now();
      return i;
    } }, default_tty_ops: { get_char(tty) {
      return FS_stdin_getChar();
    }, put_char(tty, val) {
      if (val === null || val === 10) {
        out(UTF8ArrayToString(tty.output));
        tty.output = [];
      } else if (val != 0) tty.output.push(val);
    }, fsync(tty) {
      if (tty.output?.length > 0) {
        out(UTF8ArrayToString(tty.output));
        tty.output = [];
      }
    }, ioctl_tcgets(tty) {
      return { c_iflag: 25856, c_oflag: 5, c_cflag: 191, c_lflag: 35387, c_cc: [3, 28, 127, 21, 4, 0, 1, 0, 17, 19, 26, 0, 18, 15, 23, 22, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0] };
    }, ioctl_tcsets(tty, optional_actions, data) {
      return 0;
    }, ioctl_tiocgwinsz(tty) {
      return [24, 80];
    } }, default_tty1_ops: { put_char(tty, val) {
      if (val === null || val === 10) {
        err(UTF8ArrayToString(tty.output));
        tty.output = [];
      } else if (val != 0) tty.output.push(val);
    }, fsync(tty) {
      if (tty.output?.length > 0) {
        err(UTF8ArrayToString(tty.output));
        tty.output = [];
      }
    } } };
    var WORKERFS = { reader: null, mount(mount) {
      assert(ENVIRONMENT_IS_WORKER);
      WORKERFS.reader ??= new FileReaderSync();
      var root = WORKERFS.createNode(null, "/", 16895, 0);
      var createdParents = {};
      function ensureParent(path) {
        var parts = path.split("/");
        var parent = root;
        for (var i = 0; i < parts.length - 1; i++) {
          var curr = parts.slice(0, i + 1).join("/");
          createdParents[curr] ||= WORKERFS.createNode(parent, parts[i], 16895, 0);
          parent = createdParents[curr];
        }
        return parent;
      }
      function base(path) {
        var parts = path.split("/");
        return parts[parts.length - 1];
      }
      for (var file of mount.opts["files"] || []) WORKERFS.createNode(ensureParent(file.name), base(file.name), 33279, 0, file, file.lastModifiedDate);
      for (var obj of mount.opts["blobs"] || []) WORKERFS.createNode(ensureParent(obj["name"]), base(obj["name"]), 33279, 0, obj["data"]);
      for (var pack of mount.opts["packages"] || []) for (var file of pack["metadata"].files) {
        var name = file.filename.slice(1);
        WORKERFS.createNode(ensureParent(name), base(name), 33279, 0, pack["blob"].slice(file.start, file.end));
      }
      return root;
    }, createNode(parent, name, mode, dev, contents, mtime) {
      var node = FS2.createNode(parent, name, mode);
      node.mode = mode;
      node.node_ops = WORKERFS.node_ops;
      node.stream_ops = WORKERFS.stream_ops;
      node.atime = node.mtime = node.ctime = (mtime || /* @__PURE__ */ new Date()).getTime();
      assert(true);
      if (mode === 33279) {
        node.size = contents.size;
        node.contents = contents;
      } else {
        node.size = 4096;
        node.contents = {};
      }
      if (parent) parent.contents[name] = node;
      return node;
    }, node_ops: { getattr(node) {
      return { dev: 1, ino: node.id, mode: node.mode, nlink: 1, uid: 0, gid: 0, rdev: 0, size: node.size, atime: new Date(node.atime), mtime: new Date(node.mtime), ctime: new Date(node.ctime), blksize: 4096, blocks: Math.ceil(node.size / 4096) };
    }, setattr(node, attr) {
      for (const key of ["mode", "atime", "mtime", "ctime"]) if (attr[key] != null) node[key] = attr[key];
    }, lookup(parent, name) {
      throw new FS2.ErrnoError(44);
    }, mknod(parent, name, mode, dev) {
      throw new FS2.ErrnoError(63);
    }, rename(oldNode, newDir, newName) {
      throw new FS2.ErrnoError(63);
    }, unlink(parent, name) {
      throw new FS2.ErrnoError(63);
    }, rmdir(parent, name) {
      throw new FS2.ErrnoError(63);
    }, readdir(node) {
      var entries = [".", ".."];
      for (var key of Object.keys(node.contents)) entries.push(key);
      return entries;
    }, symlink(parent, newName, oldPath) {
      throw new FS2.ErrnoError(63);
    } }, stream_ops: { read(stream, buffer, offset, length, position) {
      if (position >= stream.node.size) return 0;
      var chunk = stream.node.contents.slice(position, position + length);
      var ab = WORKERFS.reader.readAsArrayBuffer(chunk);
      buffer.set(new Uint8Array(ab), offset);
      return chunk.size;
    }, write(stream, buffer, offset, length, position) {
      throw new FS2.ErrnoError(29);
    }, llseek(stream, offset, whence) {
      var position = offset;
      if (whence === 1) position += stream.position;
      else if (whence === 2) {
        if (FS2.isFile(stream.node.mode)) position += stream.node.size;
      }
      if (position < 0) throw new FS2.ErrnoError(28);
      return position;
    } } };
    var initRandomFill = () => (view) => (crypto.getRandomValues(view), 0);
    var randomFill = (view) => (randomFill = initRandomFill())(view);
    var FS2 = { root: null, mounts: [], devices: {}, streams: [], nextInode: 1, nameTable: [], currentPath: "/", initialized: false, ignorePermissions: true, syncFSRequests: 0, ErrnoError: class {
      name = "ErrnoError";
      constructor(errno) {
        this.errno = errno;
      }
    }, FSStream: class {
      shared = {};
      get object() {
        return this.node;
      }
      set object(val) {
        this.node = val;
      }
      get isRead() {
        return (this.flags & 2097155) !== 1;
      }
      get isWrite() {
        return (this.flags & 2097155) !== 0;
      }
      get isAppend() {
        return this.flags & 1024;
      }
      get flags() {
        return this.shared.flags;
      }
      set flags(val) {
        this.shared.flags = val;
      }
      get position() {
        return this.shared.position;
      }
      set position(val) {
        this.shared.position = val;
      }
    }, FSNode: class {
      node_ops = {};
      stream_ops = {};
      readMode = 365;
      writeMode = 146;
      mounted = null;
      constructor(parent, name, mode, rdev) {
        if (!parent) parent = this;
        this.parent = parent;
        this.mount = parent.mount;
        this.id = FS2.nextInode++;
        this.name = name;
        this.mode = mode;
        this.rdev = rdev;
        this.atime = this.mtime = this.ctime = Date.now();
      }
      get read() {
        return (this.mode & this.readMode) === this.readMode;
      }
      set read(val) {
        val ? this.mode |= this.readMode : this.mode &= ~this.readMode;
      }
      get write() {
        return (this.mode & this.writeMode) === this.writeMode;
      }
      set write(val) {
        val ? this.mode |= this.writeMode : this.mode &= ~this.writeMode;
      }
      get isFolder() {
        return FS2.isDir(this.mode);
      }
      get isDevice() {
        return FS2.isChrdev(this.mode);
      }
      addListener(cb, exclusive = false) {
        var entry = { cb, exclusive };
        var listeners = this.listeners ??= /* @__PURE__ */ new Set();
        listeners.add(entry);
        return { listeners, entry };
      }
      notifyListeners(flags) {
        if (!this.listeners) return;
        var excl;
        for (var entry of this.listeners) if (entry.exclusive) (excl ||= []).push(entry);
        else entry.cb(flags);
        if (excl) {
          var i = (this.exclTurn || 0) % excl.length;
          this.exclTurn = i + 1;
          excl[i].cb(flags);
        }
      }
    }, lookupPath(path, opts = {}) {
      if (!path) throw new FS2.ErrnoError(44);
      opts.follow_mount ??= true;
      if (!PATH.isAbs(path)) path = FS2.cwd() + "/" + path;
      linkloop: for (var nlinks = 0; nlinks < 40; nlinks++) {
        var parts = path.split("/").filter((p) => !!p);
        var current = FS2.root;
        var current_path = "/";
        for (var i = 0; i < parts.length; i++) {
          var islast = i === parts.length - 1;
          if (islast && opts.parent) break;
          if (parts[i] === ".") continue;
          if (parts[i] === "..") {
            current_path = PATH.dirname(current_path);
            if (FS2.isRoot(current)) {
              path = current_path + "/" + parts.slice(i + 1).join("/");
              nlinks--;
              continue linkloop;
            } else current = current.parent;
            continue;
          }
          current_path = PATH.join2(current_path, parts[i]);
          try {
            current = FS2.lookupNode(current, parts[i]);
          } catch (e) {
            if (e?.errno === 44 && islast && opts.noent_okay) return { path: current_path };
            throw e;
          }
          if (FS2.isMountpoint(current) && (!islast || opts.follow_mount)) current = current.mounted.root;
          if (FS2.isLink(current.mode) && (!islast || opts.follow)) {
            if (!current.node_ops.readlink) throw new FS2.ErrnoError(52);
            var link = current.node_ops.readlink(current);
            if (!PATH.isAbs(link)) link = PATH.dirname(current_path) + "/" + link;
            path = link + "/" + parts.slice(i + 1).join("/");
            continue linkloop;
          }
        }
        return { path: current_path, node: current };
      }
      throw new FS2.ErrnoError(32);
    }, getPath(node) {
      var path;
      while (true) {
        if (FS2.isRoot(node)) {
          var mount = node.mount.mountpoint;
          if (!path) return mount;
          return mount[mount.length - 1] !== "/" ? `${mount}/${path}` : mount + path;
        }
        path = path ? `${node.name}/${path}` : node.name;
        node = node.parent;
      }
    }, hashName(parentid, name) {
      var hash = 0;
      for (var i = 0; i < name.length; i++) hash = (hash << 5) - hash + name.charCodeAt(i) | 0;
      return (parentid + hash >>> 0) % FS2.nameTable.length;
    }, hashAddNode(node) {
      var hash = FS2.hashName(node.parent.id, node.name);
      node.name_next = FS2.nameTable[hash];
      FS2.nameTable[hash] = node;
    }, hashRemoveNode(node) {
      var hash = FS2.hashName(node.parent.id, node.name);
      if (FS2.nameTable[hash] === node) FS2.nameTable[hash] = node.name_next;
      else {
        var current = FS2.nameTable[hash];
        while (current) {
          if (current.name_next === node) {
            current.name_next = node.name_next;
            break;
          }
          current = current.name_next;
        }
      }
    }, lookupNode(parent, name) {
      var errCode = FS2.mayLookup(parent);
      if (errCode) throw new FS2.ErrnoError(errCode);
      var hash = FS2.hashName(parent.id, name);
      for (var node = FS2.nameTable[hash]; node; node = node.name_next) {
        var nodeName = node.name;
        if (node.parent.id === parent.id && nodeName === name) return node;
      }
      return FS2.lookup(parent, name);
    }, createNode(parent, name, mode, rdev) {
      var node = new FS2.FSNode(parent, name, mode, rdev);
      FS2.hashAddNode(node);
      return node;
    }, destroyNode(node) {
      FS2.hashRemoveNode(node);
    }, isRoot(node) {
      return node === node.parent;
    }, isMountpoint(node) {
      return !!node.mounted;
    }, isFile(mode) {
      return (mode & 61440) === 32768;
    }, isDir(mode) {
      return (mode & 61440) === 16384;
    }, isLink(mode) {
      return (mode & 61440) === 40960;
    }, isChrdev(mode) {
      return (mode & 61440) === 8192;
    }, isBlkdev(mode) {
      return (mode & 61440) === 24576;
    }, isFIFO(mode) {
      return (mode & 61440) === 4096;
    }, isSocket(mode) {
      return (mode & 49152) === 49152;
    }, flagsToPermissionString(flag) {
      var perms = ["r", "w", "rw"][flag & 3];
      if (flag & 512) perms += "w";
      return perms;
    }, nodePermissions(node, perms) {
      if (FS2.ignorePermissions) return 0;
      if (perms.includes("r") && !(node.mode & 292)) return 2;
      if (perms.includes("w") && !(node.mode & 146)) return 2;
      if (perms.includes("x") && !(node.mode & 73)) return 2;
      return 0;
    }, mayLookup(dir) {
      if (!FS2.isDir(dir.mode)) return 54;
      var errCode = FS2.nodePermissions(dir, "x");
      if (errCode) return errCode;
      if (!dir.node_ops.lookup) return 2;
      return 0;
    }, mayCreate(dir, name) {
      if (!FS2.isDir(dir.mode)) return 54;
      try {
        FS2.lookupNode(dir, name);
        return 20;
      } catch (e) {
      }
      return FS2.nodePermissions(dir, "wx");
    }, mayDelete(dir, name, isdir) {
      var node;
      try {
        node = FS2.lookupNode(dir, name);
      } catch (e) {
        return e.errno;
      }
      var errCode = FS2.nodePermissions(dir, "wx");
      if (errCode) return errCode;
      if (isdir) {
        if (!FS2.isDir(node.mode)) return 54;
        if (FS2.isRoot(node) || FS2.getPath(node) === FS2.cwd()) return 10;
      } else if (FS2.isDir(node.mode)) return 31;
      return 0;
    }, mayOpen(node, flags) {
      if (!node) return 44;
      if (FS2.isLink(node.mode)) return 32;
      var mode = FS2.flagsToPermissionString(flags);
      if (FS2.isDir(node.mode)) {
        if (mode !== "r" || flags & 576) return 31;
      }
      return FS2.nodePermissions(node, mode);
    }, checkOpExists(op, err2) {
      if (!op) throw new FS2.ErrnoError(err2);
      return op;
    }, nextfd() {
      for (var fd = 0; fd <= 4096; fd++) if (!FS2.streams[fd]) return fd;
      throw new FS2.ErrnoError(33);
    }, getStreamChecked(fd) {
      var stream = FS2.getStream(fd);
      if (!stream) throw new FS2.ErrnoError(8);
      return stream;
    }, getStream: (fd) => FS2.streams[fd], createStream(stream, fd = -1) {
      stream = Object.assign(new FS2.FSStream(), stream);
      if (fd == -1) fd = FS2.nextfd();
      stream.fd = fd;
      FS2.streams[fd] = stream;
      return stream;
    }, closeStream(fd) {
      FS2.streams[fd] = null;
    }, dupStream(origStream, fd = -1) {
      var stream = FS2.createStream(origStream, fd);
      stream.stream_ops?.dup?.(stream);
      return stream;
    }, doSetAttr(stream, node, attr) {
      var setattr = stream?.stream_ops.setattr;
      var arg = setattr ? stream : node;
      setattr ??= node.node_ops.setattr;
      FS2.checkOpExists(setattr, 63);
      try {
        setattr(arg, attr);
      } catch (e) {
        if (e instanceof RangeError) throw new FS2.ErrnoError(22);
        throw e;
      }
    }, chrdev_stream_ops: { open(stream) {
      var device = FS2.getDevice(stream.node.rdev);
      stream.stream_ops = device.stream_ops;
      stream.stream_ops.open?.(stream);
    }, llseek() {
      throw new FS2.ErrnoError(70);
    } }, major: (dev) => dev >> 8, minor: (dev) => dev & 255, makedev: (ma, mi) => ma << 8 | mi, registerDevice(dev, ops) {
      FS2.devices[dev] = { stream_ops: ops };
    }, getDevice: (dev) => FS2.devices[dev], getMounts(mount) {
      var mounts = [];
      var check = [mount];
      while (check.length) {
        var m = check.pop();
        mounts.push(m);
        check.push(...m.mounts);
      }
      return mounts;
    }, syncfs(populate, callback) {
      if (typeof populate === "function") {
        callback = populate;
        populate = false;
      }
      FS2.syncFSRequests++;
      if (FS2.syncFSRequests > 1) err(`warning: ${FS2.syncFSRequests} FS.syncfs operations in flight at once, probably just doing extra work`);
      var mounts = FS2.getMounts(FS2.root.mount);
      var completed = 0;
      function doCallback(errCode) {
        FS2.syncFSRequests--;
        return callback(errCode);
      }
      function done(errCode) {
        if (errCode) {
          if (!done.errored) {
            done.errored = true;
            return doCallback(errCode);
          }
          return;
        }
        if (++completed >= mounts.length) doCallback(null);
      }
      for (var mount of mounts) if (mount.type.syncfs) mount.type.syncfs(mount, populate, done);
      else done(null);
    }, mount(type, opts, mountpoint) {
      var root = mountpoint === "/";
      var pseudo = !mountpoint;
      var node;
      if (root && FS2.root) throw new FS2.ErrnoError(10);
      else if (!root && !pseudo) {
        var lookup = FS2.lookupPath(mountpoint, { follow_mount: false });
        mountpoint = lookup.path;
        node = lookup.node;
        if (FS2.isMountpoint(node)) throw new FS2.ErrnoError(10);
        if (!FS2.isDir(node.mode)) throw new FS2.ErrnoError(54);
      }
      var mount = { type, opts, mountpoint, mounts: [] };
      var mountRoot = type.mount(mount);
      mountRoot.mount = mount;
      mount.root = mountRoot;
      if (root) FS2.root = mountRoot;
      else if (node) {
        node.mounted = mount;
        if (node.mount) node.mount.mounts.push(mount);
      }
      return mountRoot;
    }, unmount(mountpoint) {
      var lookup = FS2.lookupPath(mountpoint, { follow_mount: false });
      if (!FS2.isMountpoint(lookup.node)) throw new FS2.ErrnoError(28);
      var node = lookup.node;
      var mount = node.mounted;
      var mounts = FS2.getMounts(mount);
      for (var [hash, current] of Object.entries(FS2.nameTable)) while (current) {
        var next = current.name_next;
        if (mounts.includes(current.mount)) FS2.destroyNode(current);
        current = next;
      }
      node.mounted = null;
      var idx = node.mount.mounts.indexOf(mount);
      node.mount.mounts.splice(idx, 1);
    }, lookup(parent, name) {
      return parent.node_ops.lookup(parent, name);
    }, mknod(path, mode, dev) {
      var lookup = FS2.lookupPath(path, { parent: true });
      var parent = lookup.node;
      var name = PATH.basename(path);
      if (!name) throw new FS2.ErrnoError(28);
      if (name === "." || name === "..") throw new FS2.ErrnoError(20);
      var errCode = FS2.mayCreate(parent, name);
      if (errCode) throw new FS2.ErrnoError(errCode);
      if (!parent.node_ops.mknod) throw new FS2.ErrnoError(63);
      return parent.node_ops.mknod(parent, name, mode, dev);
    }, statfs(path) {
      return FS2.statfsNode(FS2.lookupPath(path, { follow: true }).node);
    }, statfsStream(stream) {
      return FS2.statfsNode(stream.node);
    }, statfsNode(node) {
      var rtn = { bsize: 4096, frsize: 4096, blocks: 1e6, bfree: 5e5, bavail: 5e5, files: FS2.nextInode, ffree: FS2.nextInode - 1, fsid: 42, flags: 2, namelen: 255 };
      if (node.node_ops.statfs) Object.assign(rtn, node.node_ops.statfs(node.mount.opts.root));
      return rtn;
    }, create(path, mode = 438) {
      mode &= 4095;
      mode |= 32768;
      return FS2.mknod(path, mode, 0);
    }, mkdir(path, mode = 511) {
      mode &= 1023;
      mode |= 16384;
      return FS2.mknod(path, mode, 0);
    }, mkdirTree(path, mode = 511) {
      var dirs = path.split("/");
      var d = "";
      for (var dir of dirs) {
        if (!dir) continue;
        if (d || PATH.isAbs(path)) d += "/";
        d += dir;
        try {
          FS2.mkdir(d, mode);
        } catch (e) {
          if (e.errno != 20) throw e;
        }
      }
    }, mkdev(path, mode, dev) {
      if (typeof dev === "undefined") {
        dev = mode;
        mode = 438;
      }
      mode |= 8192;
      return FS2.mknod(path, mode, dev);
    }, symlink(oldpath, newpath) {
      if (!PATH_FS.resolve(oldpath)) throw new FS2.ErrnoError(44);
      var lookup = FS2.lookupPath(newpath, { parent: true });
      var parent = lookup.node;
      if (!parent) throw new FS2.ErrnoError(44);
      var newname = PATH.basename(newpath);
      var errCode = FS2.mayCreate(parent, newname);
      if (errCode) throw new FS2.ErrnoError(errCode);
      if (!parent.node_ops.symlink) throw new FS2.ErrnoError(63);
      return parent.node_ops.symlink(parent, newname, oldpath);
    }, link(oldpath, newpath, flags) {
      var lookup = FS2.lookupPath(newpath, { parent: true });
      var parent = lookup.node;
      if (!parent) throw new FS2.ErrnoError(44);
      var newname = PATH.basename(newpath);
      var errCode = FS2.mayCreate(parent, newname);
      if (errCode) throw new FS2.ErrnoError(errCode);
      if (!parent.node_ops.link) throw new FS2.ErrnoError(34);
      return parent.node_ops.link(parent, newname, oldpath, flags);
    }, rename(old_path, new_path) {
      var old_dirname = PATH.dirname(old_path);
      var new_dirname = PATH.dirname(new_path);
      var old_name = PATH.basename(old_path);
      var new_name = PATH.basename(new_path);
      var lookup, old_dir, new_dir;
      lookup = FS2.lookupPath(old_path, { parent: true });
      old_dir = lookup.node;
      lookup = FS2.lookupPath(new_path, { parent: true });
      new_dir = lookup.node;
      if (!old_dir || !new_dir) throw new FS2.ErrnoError(44);
      if (old_dir.mount !== new_dir.mount) throw new FS2.ErrnoError(75);
      var old_node = FS2.lookupNode(old_dir, old_name);
      var relative = PATH_FS.relative(old_path, new_dirname);
      if (relative.charAt(0) !== ".") throw new FS2.ErrnoError(28);
      relative = PATH_FS.relative(new_path, old_dirname);
      if (relative.charAt(0) !== ".") throw new FS2.ErrnoError(55);
      var new_node;
      try {
        new_node = FS2.lookupNode(new_dir, new_name);
      } catch (e) {
      }
      if (old_node === new_node) return;
      var isdir = FS2.isDir(old_node.mode);
      var errCode = FS2.mayDelete(old_dir, old_name, isdir);
      if (errCode) throw new FS2.ErrnoError(errCode);
      errCode = new_node ? FS2.mayDelete(new_dir, new_name, isdir) : FS2.mayCreate(new_dir, new_name);
      if (errCode) throw new FS2.ErrnoError(errCode);
      if (!old_dir.node_ops.rename) throw new FS2.ErrnoError(63);
      if (FS2.isMountpoint(old_node) || new_node && FS2.isMountpoint(new_node)) throw new FS2.ErrnoError(10);
      if (new_dir !== old_dir) {
        errCode = FS2.nodePermissions(old_dir, "w");
        if (errCode) throw new FS2.ErrnoError(errCode);
      }
      FS2.hashRemoveNode(old_node);
      try {
        old_dir.node_ops.rename(old_node, new_dir, new_name);
        if (new_node) FS2.hashRemoveNode(new_node);
        old_node.parent = new_dir;
      } catch (e) {
        throw e;
      } finally {
        FS2.hashAddNode(old_node);
      }
    }, rmdir(path) {
      var lookup = FS2.lookupPath(path, { parent: true });
      var parent = lookup.node;
      var name = PATH.basename(path);
      var node = FS2.lookupNode(parent, name);
      var errCode = FS2.mayDelete(parent, name, true);
      if (errCode) throw new FS2.ErrnoError(errCode);
      if (!parent.node_ops.rmdir) throw new FS2.ErrnoError(63);
      if (FS2.isMountpoint(node)) throw new FS2.ErrnoError(10);
      parent.node_ops.rmdir(parent, name);
      FS2.destroyNode(node);
    }, readdir(path) {
      var lookup = FS2.lookupPath(path, { follow: true });
      var node = lookup.node;
      var readdir = FS2.checkOpExists(node.node_ops.readdir, 54);
      return readdir(node);
    }, unlink(path) {
      var lookup = FS2.lookupPath(path, { parent: true });
      var parent = lookup.node;
      if (!parent) throw new FS2.ErrnoError(44);
      var name = PATH.basename(path);
      var node = FS2.lookupNode(parent, name);
      var errCode = FS2.mayDelete(parent, name, false);
      if (errCode) throw new FS2.ErrnoError(errCode);
      if (!parent.node_ops.unlink) throw new FS2.ErrnoError(63);
      if (FS2.isMountpoint(node)) throw new FS2.ErrnoError(10);
      parent.node_ops.unlink(parent, name);
      FS2.destroyNode(node);
    }, readlink(path) {
      var lookup = FS2.lookupPath(path);
      var link = lookup.node;
      if (!link) throw new FS2.ErrnoError(44);
      if (!link.node_ops.readlink) throw new FS2.ErrnoError(28);
      return link.node_ops.readlink(link);
    }, stat(path, dontFollow = false) {
      var lookup = FS2.lookupPath(path, { follow: !dontFollow });
      var node = lookup.node;
      var getattr = FS2.checkOpExists(node.node_ops.getattr, 63);
      return getattr(node);
    }, fstat(fd) {
      var stream = FS2.getStreamChecked(fd);
      var node = stream.node;
      var getattr = stream.stream_ops.getattr;
      var arg = getattr ? stream : node;
      getattr ??= node.node_ops.getattr;
      FS2.checkOpExists(getattr, 63);
      return getattr(arg);
    }, lstat(path) {
      return FS2.stat(path, true);
    }, doChmod(stream, node, mode, dontFollow = false) {
      FS2.doSetAttr(stream, node, { mode: mode & 4095 | node.mode & -4096, ctime: Date.now(), dontFollow });
    }, chmod(path, mode, dontFollow = false) {
      var node;
      if (typeof path === "string") {
        var lookup = FS2.lookupPath(path, { follow: !dontFollow });
        node = lookup.node;
      } else node = path;
      FS2.doChmod(null, node, mode, dontFollow);
    }, lchmod(path, mode) {
      FS2.chmod(path, mode, true);
    }, fchmod(fd, mode) {
      var stream = FS2.getStreamChecked(fd);
      FS2.doChmod(stream, stream.node, mode, false);
    }, doChown(stream, node, dontFollow = false) {
      FS2.doSetAttr(stream, node, { timestamp: Date.now(), dontFollow });
    }, chown(path, uid, gid, dontFollow = false) {
      var node;
      if (typeof path === "string") {
        var lookup = FS2.lookupPath(path, { follow: !dontFollow });
        node = lookup.node;
      } else node = path;
      FS2.doChown(null, node, dontFollow);
    }, lchown(path, uid, gid) {
      FS2.chown(path, uid, gid, true);
    }, fchown(fd, uid, gid) {
      var stream = FS2.getStreamChecked(fd);
      FS2.doChown(stream, stream.node, false);
    }, doTruncate(stream, node, len) {
      if (FS2.isDir(node.mode)) throw new FS2.ErrnoError(31);
      if (!FS2.isFile(node.mode)) throw new FS2.ErrnoError(28);
      var errCode = FS2.nodePermissions(node, "w");
      if (errCode) throw new FS2.ErrnoError(errCode);
      FS2.doSetAttr(stream, node, { size: len, timestamp: Date.now() });
    }, truncate(path, len) {
      if (len < 0) throw new FS2.ErrnoError(28);
      var node;
      if (typeof path === "string") {
        var lookup = FS2.lookupPath(path, { follow: true });
        node = lookup.node;
      } else node = path;
      FS2.doTruncate(null, node, len);
    }, ftruncate(fd, len) {
      var stream = FS2.getStreamChecked(fd);
      if (len < 0 || (stream.flags & 2097155) === 0) throw new FS2.ErrnoError(28);
      FS2.doTruncate(stream, stream.node, len);
    }, utime(path, atime, mtime, dontFollow = false) {
      var lookup = FS2.lookupPath(path, { follow: !dontFollow });
      FS2.doSetAttr(null, lookup.node, { atime, mtime, dontFollow });
    }, open(path, flags, mode = 438) {
      if (path === "") throw new FS2.ErrnoError(44);
      flags = FS_modeStringToFlags(flags);
      if (flags & 64) mode = mode & 4095 | 32768;
      else mode = 0;
      var node;
      var isDirPath;
      if (typeof path === "object") node = path;
      else {
        isDirPath = path.endsWith("/");
        var lookup = FS2.lookupPath(path, { follow: !(flags & 131072), noent_okay: true });
        node = lookup.node;
        path = lookup.path;
      }
      var created = false;
      if (flags & 64) if (node) {
        if (flags & 128) throw new FS2.ErrnoError(20);
      } else if (isDirPath) throw new FS2.ErrnoError(31);
      else {
        node = FS2.mknod(path, mode | 511, 0);
        created = true;
      }
      if (!node) throw new FS2.ErrnoError(44);
      if (FS2.isChrdev(node.mode)) flags &= -513;
      if (flags & 65536 && !FS2.isDir(node.mode)) throw new FS2.ErrnoError(54);
      if (!created) {
        var errCode = FS2.mayOpen(node, flags);
        if (errCode) throw new FS2.ErrnoError(errCode);
      }
      if (flags & 512 && !created) FS2.truncate(node, 0);
      flags &= -131713;
      var stream = FS2.createStream({ node, path: FS2.getPath(node), flags, seekable: true, position: 0, stream_ops: node.stream_ops, ungotten: [], error: false });
      if (stream.stream_ops.open) stream.stream_ops.open(stream);
      if (created) FS2.chmod(node, mode & 511);
      return stream;
    }, close(stream) {
      if (FS2.isClosed(stream)) throw new FS2.ErrnoError(8);
      if (stream.getdents) stream.getdents = null;
      stream.node?.notifyListeners(32);
      try {
        if (stream.stream_ops.close) stream.stream_ops.close(stream);
      } catch (e) {
        throw e;
      } finally {
        FS2.closeStream(stream.fd);
      }
      stream.fd = null;
    }, isClosed(stream) {
      return stream.fd === null;
    }, llseek(stream, offset, whence) {
      if (FS2.isClosed(stream)) throw new FS2.ErrnoError(8);
      if (!stream.seekable || !stream.stream_ops.llseek) throw new FS2.ErrnoError(70);
      if (whence != 0 && whence != 1 && whence != 2) throw new FS2.ErrnoError(28);
      stream.position = stream.stream_ops.llseek(stream, offset, whence);
      stream.ungotten = [];
      return stream.position;
    }, read(stream, buffer, offset, length, position) {
      if (length < 0 || position < 0) throw new FS2.ErrnoError(28);
      if (FS2.isClosed(stream)) throw new FS2.ErrnoError(8);
      if ((stream.flags & 2097155) === 1) throw new FS2.ErrnoError(8);
      if (FS2.isDir(stream.node.mode)) throw new FS2.ErrnoError(31);
      if (!stream.stream_ops.read) throw new FS2.ErrnoError(28);
      var seeking = typeof position !== "undefined";
      if (!seeking) position = stream.position;
      else if (!stream.seekable) throw new FS2.ErrnoError(70);
      var bytesRead = stream.stream_ops.read(stream, buffer, offset, length, position);
      if (!seeking) stream.position += bytesRead;
      return bytesRead;
    }, write(stream, buffer, offset, length, position, canOwn) {
      if (length < 0 || position < 0) throw new FS2.ErrnoError(28);
      if (FS2.isClosed(stream)) throw new FS2.ErrnoError(8);
      if ((stream.flags & 2097155) === 0) throw new FS2.ErrnoError(8);
      if (FS2.isDir(stream.node.mode)) throw new FS2.ErrnoError(31);
      if (!stream.stream_ops.write) throw new FS2.ErrnoError(28);
      if (stream.seekable && stream.flags & 1024) FS2.llseek(stream, 0, 2);
      var seeking = typeof position !== "undefined";
      if (!seeking) position = stream.position;
      else if (!stream.seekable) throw new FS2.ErrnoError(70);
      var bytesWritten = stream.stream_ops.write(stream, buffer, offset, length, position, canOwn);
      if (!seeking) stream.position += bytesWritten;
      return bytesWritten;
    }, mmap(stream, length, position, prot, flags) {
      if (prot & 2 && !(flags & 2) && (stream.flags & 2097155) !== 2) throw new FS2.ErrnoError(2);
      if ((stream.flags & 2097155) === 1) throw new FS2.ErrnoError(2);
      if (!stream.stream_ops.mmap) throw new FS2.ErrnoError(43);
      if (!length) throw new FS2.ErrnoError(28);
      return stream.stream_ops.mmap(stream, length, position, prot, flags);
    }, msync(stream, buffer, offset, length, mmapFlags) {
      if (!stream.stream_ops.msync) return 0;
      return stream.stream_ops.msync(stream, buffer, offset, length, mmapFlags);
    }, ioctl(stream, cmd, arg) {
      if (!stream.stream_ops.ioctl) throw new FS2.ErrnoError(59);
      return stream.stream_ops.ioctl(stream, cmd, arg);
    }, readFile(path, opts = {}) {
      opts.flags ??= 0;
      opts.encoding ??= "binary";
      if (opts.encoding !== "utf8" && opts.encoding !== "binary") abort(`Invalid encoding type "${opts.encoding}"`);
      var stream = FS2.open(path, opts.flags);
      var stat = FS2.stat(path);
      var length = stat.size;
      var buf = new Uint8Array(length);
      FS2.read(stream, buf, 0, length, 0);
      if (opts.encoding === "utf8") buf = UTF8ArrayToString(buf);
      FS2.close(stream);
      return buf;
    }, writeFile(path, data, opts = {}) {
      opts.flags ??= 577;
      var stream = FS2.open(path, opts.flags, opts.mode);
      data = FS_fileDataToTypedArray(data);
      FS2.write(stream, data, 0, data.byteLength, void 0, opts.canOwn);
      FS2.close(stream);
    }, cwd: () => FS2.currentPath, chdir(path) {
      var lookup = FS2.lookupPath(path, { follow: true });
      if (lookup.node === null) throw new FS2.ErrnoError(44);
      if (!FS2.isDir(lookup.node.mode)) throw new FS2.ErrnoError(54);
      var errCode = FS2.nodePermissions(lookup.node, "x");
      if (errCode) throw new FS2.ErrnoError(errCode);
      FS2.currentPath = lookup.path;
    }, createDefaultDirectories() {
      FS2.mkdir("/tmp");
      FS2.mkdir("/home");
      FS2.mkdir("/home/u");
    }, createDefaultDevices() {
      FS2.mkdir("/dev");
      FS2.registerDevice(FS2.makedev(1, 3), { read: () => 0, write: (stream, buffer, offset, length) => length, llseek: () => 0 });
      FS2.mkdev("/dev/null", FS2.makedev(1, 3));
      TTY.register(FS2.makedev(5, 0), TTY.default_tty_ops);
      TTY.register(FS2.makedev(6, 0), TTY.default_tty1_ops);
      FS2.mkdev("/dev/tty", FS2.makedev(5, 0));
      FS2.mkdev("/dev/tty1", FS2.makedev(6, 0));
      var randomBuffer = new Uint8Array(1024), randomLeft = 0;
      var randomByte = () => {
        if (!randomLeft) {
          randomFill(randomBuffer);
          randomLeft = randomBuffer.byteLength;
        }
        return randomBuffer[--randomLeft];
      };
      FS2.createDevice("/dev", "random", randomByte);
      FS2.createDevice("/dev", "urandom", randomByte);
      FS2.mkdir("/dev/shm");
      FS2.mkdir("/dev/shm/tmp");
    }, createSpecialDirectories() {
      FS2.mkdir("/proc");
      var proc_self = FS2.mkdir("/proc/self");
      FS2.mkdir("/proc/self/fd");
      FS2.mount({ mount() {
        var node = FS2.createNode(proc_self, "fd", 16895, 73);
        node.stream_ops = { llseek: MEMFS.stream_ops.llseek };
        node.node_ops = { lookup(parent, name) {
          var fd = +name;
          var stream = FS2.getStreamChecked(fd);
          var ret = { parent: null, mount: { mountpoint: "fake" }, node_ops: { readlink: () => stream.path }, id: fd + 1 };
          ret.parent = ret;
          return ret;
        }, readdir() {
          return Array.from(FS2.streams.entries()).filter(([k, v]) => v).map(([k, v]) => k.toString());
        } };
        return node;
      } }, {}, "/proc/self/fd");
    }, createStandardStreams(input, output, error) {
      if (input) FS2.createDevice("/dev", "stdin", input);
      else FS2.symlink("/dev/tty", "/dev/stdin");
      if (output) FS2.createDevice("/dev", "stdout", null, output);
      else FS2.symlink("/dev/tty", "/dev/stdout");
      if (error) FS2.createDevice("/dev", "stderr", null, error);
      else FS2.symlink("/dev/tty1", "/dev/stderr");
      FS2.open("/dev/stdin", 0);
      FS2.open("/dev/stdout", 1);
      FS2.open("/dev/stderr", 1);
    }, staticInit() {
      FS2.nameTable.length = 4096;
      FS2.mount(MEMFS, {}, "/");
      FS2.createDefaultDirectories();
      FS2.createDefaultDevices();
      FS2.createSpecialDirectories();
    }, init(input, output, error) {
      FS2.initialized = true;
      input ??= Module3["stdin"];
      output ??= Module3["stdout"];
      error ??= Module3["stderr"];
      FS2.createStandardStreams(input, output, error);
    }, quit() {
      FS2.initialized = false;
      for (var stream of FS2.streams) if (stream) FS2.close(stream);
    }, analyzePath(path, dontResolveLastLink = false) {
      try {
        var lookup = FS2.lookupPath(path, { follow: !dontResolveLastLink });
        path = lookup.path;
      } catch (e) {
      }
      var ret = { isRoot: false, exists: false, error: 0, name: null, path: null, object: null, parentExists: false, parentPath: null, parentObject: null };
      try {
        lookup = FS2.lookupPath(path, { parent: true });
        ret.parentExists = true;
        ret.parentPath = lookup.path;
        ret.parentObject = lookup.node;
        ret.name = PATH.basename(path);
        lookup = FS2.lookupPath(path, { follow: !dontResolveLastLink });
        ret.exists = true;
        ret.path = lookup.path;
        ret.object = lookup.node;
        ret.name = lookup.node.name;
        ret.isRoot = lookup.path === "/";
      } catch (e) {
        ret.error = e.errno;
      }
      return ret;
    }, createPath(parent, path, canRead, canWrite) {
      parent = typeof parent === "string" ? parent : FS2.getPath(parent);
      var parts = path.split("/").reverse();
      while (parts.length) {
        var part = parts.pop();
        if (!part) continue;
        var current = PATH.join2(parent, part);
        try {
          FS2.mkdir(current);
        } catch (e) {
          if (e.errno != 20) throw e;
        }
        parent = current;
      }
      return current;
    }, createFile(parent, name, properties, canRead, canWrite) {
      var path = PATH.join2(typeof parent === "string" ? parent : FS2.getPath(parent), name);
      var mode = FS_getMode(canRead, canWrite);
      return FS2.create(path, mode);
    }, createDataFile(parent, name, data, canRead, canWrite, canOwn) {
      var path = name;
      if (parent) {
        parent = typeof parent === "string" ? parent : FS2.getPath(parent);
        path = name ? PATH.join2(parent, name) : parent;
      }
      var mode = FS_getMode(canRead, canWrite);
      var node = FS2.create(path, mode);
      if (data) {
        data = FS_fileDataToTypedArray(data);
        FS2.chmod(node, mode | 146);
        var stream = FS2.open(node, 577);
        FS2.write(stream, data, 0, data.length, 0, canOwn);
        FS2.close(stream);
        FS2.chmod(node, mode);
      }
    }, createDevice(parent, name, input, output) {
      var path = PATH.join2(typeof parent === "string" ? parent : FS2.getPath(parent), name);
      var mode = FS_getMode(!!input, !!output);
      FS2.createDevice.major ??= 64;
      var dev = FS2.makedev(FS2.createDevice.major++, 0);
      FS2.registerDevice(dev, { open(stream) {
        stream.seekable = false;
      }, close(stream) {
        if (output?.buffer?.length) output(10);
      }, read(stream, buffer, offset, length, pos) {
        var bytesRead = 0;
        for (var i = 0; i < length; i++) {
          var result;
          try {
            result = input();
          } catch (e) {
            throw new FS2.ErrnoError(29);
          }
          if (result === void 0 && !bytesRead) throw new FS2.ErrnoError(6);
          if (result === null || result === void 0) break;
          bytesRead++;
          buffer[offset + i] = result;
        }
        if (bytesRead) stream.node.atime = Date.now();
        return bytesRead;
      }, write(stream, buffer, offset, length, pos) {
        for (var i = 0; i < length; i++) try {
          output(buffer[offset + i]);
        } catch (e) {
          throw new FS2.ErrnoError(29);
        }
        if (length) stream.node.mtime = stream.node.ctime = Date.now();
        return i;
      } });
      return FS2.mkdev(path, mode, dev);
    }, forceLoadFile(obj) {
      if (obj.isDevice || obj.isFolder || obj.link || obj.contents) return true;
      if (globalThis.XMLHttpRequest) abort("Lazy loading should have been performed (contents set) in createLazyFile, but it was not. Lazy loading only works in web workers. Use --embed-file or --preload-file in emcc on the main thread.");
      else try {
        obj.contents = readBinary(obj.url);
      } catch (e) {
        throw new FS2.ErrnoError(29);
      }
    }, createLazyFile(parent, name, url, canRead, canWrite) {
      class LazyUint8Array {
        lengthKnown = false;
        chunks = [];
        get(idx) {
          if (idx > this.length - 1 || idx < 0) return;
          var chunkOffset = idx % this.chunkSize;
          var chunkNum = idx / this.chunkSize | 0;
          return this.getter(chunkNum)[chunkOffset];
        }
        setDataGetter(getter) {
          this.getter = getter;
        }
        cacheLength() {
          var xhr = new XMLHttpRequest();
          xhr.open("HEAD", url, false);
          xhr.send(null);
          if (!(xhr.status >= 200 && xhr.status < 300 || xhr.status === 304)) abort(`Couldn't load ${url}. Status: ${xhr.status}`);
          var datalength = Number(xhr.getResponseHeader("Content-length"));
          var header;
          var hasByteServing = (header = xhr.getResponseHeader("Accept-Ranges")) && header === "bytes";
          var usesGzip = (header = xhr.getResponseHeader("Content-Encoding")) && header === "gzip";
          var chunkSize = 1048576;
          if (!hasByteServing) chunkSize = datalength;
          var doXHR = (from, to) => {
            if (from > to) abort(`invalid range (${from}, ${to}) or no bytes requested!`);
            if (to > datalength - 1) abort(`only ${datalength} bytes available! programmer error!`);
            var xhr2 = new XMLHttpRequest();
            xhr2.open("GET", url, false);
            if (datalength !== chunkSize) xhr2.setRequestHeader("Range", `bytes=${from}-${to}`);
            xhr2.responseType = "arraybuffer";
            if (xhr2.overrideMimeType) xhr2.overrideMimeType("text/plain; charset=x-user-defined");
            xhr2.send(null);
            if (!(xhr2.status >= 200 && xhr2.status < 300 || xhr2.status === 304)) abort(`Couldn't load ${url}. Status: ${xhr2.status}`);
            if (xhr2.response !== void 0) return new Uint8Array(xhr2.response || []);
            return intArrayFromString(xhr2.responseText ?? "", true);
          };
          var lazyArray2 = this;
          lazyArray2.setDataGetter((chunkNum) => {
            var start = chunkNum * chunkSize;
            var end = (chunkNum + 1) * chunkSize - 1;
            end = Math.min(end, datalength - 1);
            if (typeof lazyArray2.chunks[chunkNum] === "undefined") lazyArray2.chunks[chunkNum] = doXHR(start, end);
            if (typeof lazyArray2.chunks[chunkNum] === "undefined") abort("doXHR failed!");
            return lazyArray2.chunks[chunkNum];
          });
          if (usesGzip || !datalength) {
            chunkSize = datalength = 1;
            datalength = this.getter(0).length;
            chunkSize = datalength;
            out("LazyFiles on gzip forces download of the whole file when length is accessed");
          }
          this._length = datalength;
          this._chunkSize = chunkSize;
          this.lengthKnown = true;
        }
        get length() {
          if (!this.lengthKnown) this.cacheLength();
          return this._length;
        }
        get chunkSize() {
          if (!this.lengthKnown) this.cacheLength();
          return this._chunkSize;
        }
      }
      if (globalThis.XMLHttpRequest) {
        if (!ENVIRONMENT_IS_WORKER) abort("Cannot do synchronous binary XHRs outside webworkers in modern browsers. Use --embed-file or --preload-file in emcc");
        var lazyArray = new LazyUint8Array();
        var properties = { isDevice: false, contents: lazyArray };
      } else properties = { isDevice: false, url };
      var node = FS2.createFile(parent, name, properties, canRead, canWrite);
      if (properties.contents) node.contents = properties.contents;
      else if (properties.url) {
        node.contents = null;
        node.url = properties.url;
      }
      Object.defineProperties(node, { usedBytes: { get: function() {
        return this.contents.length;
      } } });
      var stream_ops = {};
      for (const [key, fn] of Object.entries(node.stream_ops)) stream_ops[key] = (...args) => {
        FS2.forceLoadFile(node);
        return fn(...args);
      };
      function writeChunks(stream, buffer, offset, length, position) {
        var contents = stream.node.contents;
        if (position >= contents.length) return 0;
        var size = Math.min(contents.length - position, length);
        if (contents.slice) for (var i = 0; i < size; i++) buffer[offset + i] = contents[position + i];
        else for (i = 0; i < size; i++) buffer[offset + i] = contents.get(position + i);
        return size;
      }
      stream_ops.read = (stream, buffer, offset, length, position) => {
        FS2.forceLoadFile(node);
        return writeChunks(stream, buffer, offset, length, position);
      };
      stream_ops.mmap = (stream, length, position) => {
        FS2.forceLoadFile(node);
        var ptr = mmapAlloc();
        if (!ptr) throw new FS2.ErrnoError(48);
        writeChunks(stream, HEAP8, ptr, length, position);
        return { ptr, allocated: true };
      };
      node.stream_ops = stream_ops;
      return node;
    } };
    var newDSO = (name, handle, syms) => {
      var dso = { refcount: 1 / 0, name, exports: syms, global: true };
      LDSO.loadedLibsByName[name] = dso;
      if (handle != void 0) LDSO.loadedLibsByHandle[handle] = dso;
      return dso;
    };
    var LDSO = { loadedLibsByName: {}, loadedLibsByHandle: {}, init() {
      newDSO("__main__", 0, wasmImports);
    } };
    var UTF8ToString_cache = {};
    var UTF8ToString = (ptr, maxBytesToRead, ignoreNul) => {
      var useCache = maxBytesToRead == null && ptr >= 1024 && ptr < 363644;
      if (useCache) {
        var rtn = UTF8ToString_cache[ptr];
        if (rtn != null) return rtn;
      }
      rtn = ptr ? UTF8ArrayToString(HEAPU8, ptr, maxBytesToRead, ignoreNul) : "";
      if (useCache) UTF8ToString_cache[ptr] = rtn;
      return rtn;
    };
    var replaceORIGIN = (parentLibName, rpath) => {
      if (rpath.startsWith("$ORIGIN")) {
        var origin = PATH.dirname(parentLibName);
        return rpath.replace("$ORIGIN", origin);
      }
      return rpath;
    };
    var stackAlloc = (sz) => __emscripten_stack_alloc(sz);
    var stringToUTF8 = (str, outPtr, maxBytesToWrite) => stringToUTF8Array(str, HEAPU8, outPtr, maxBytesToWrite);
    var stringToUTF8OnStack = (str) => {
      var size = lengthBytesUTF8(str) + 1;
      var ret = stackAlloc(size);
      stringToUTF8(str, ret, size);
      return ret;
    };
    var stackRestore = (val) => __emscripten_stack_restore(val);
    var stackSave = () => _emscripten_stack_get_current();
    var withStackSave = (f) => {
      var stack = stackSave();
      var ret = f();
      stackRestore(stack);
      return ret;
    };
    var findLibraryFS = (libName, rpath) => {
      if (!runtimeInitialized) return;
      if (PATH.isAbs(libName)) try {
        FS2.lookupPath(libName);
        return libName;
      } catch (e) {
        return;
      }
      var rpathResolved = (rpath?.paths || []).map((p) => replaceORIGIN(rpath?.parentLibPath, p));
      return withStackSave(() => {
        var buf = stackAlloc(512);
        var rpathC = stringToUTF8OnStack(rpathResolved.join(":"));
        var libNameC = stringToUTF8OnStack(libName);
        var resLibNameC = __emscripten_find_dylib(buf, rpathC, libNameC, 512);
        return resLibNameC ? UTF8ToString(resLibNameC) : void 0;
      });
    };
    var addEmAsm = (addr, body) => {
      var args = [];
      for (var arity = 0; ; arity++) {
        var argName = "$" + arity;
        if (!body.includes(argName)) break;
        args.push(argName);
      }
      args = args.join();
      abort("DYNAMIC_EXECUTION=0 was set, cannot eval");
    };
    var addEmJs = (cSig) => {
      var jsArgs = [];
      cSig = cSig.slice(1, -1);
      if (cSig != "void") {
        cSig = cSig.split(",");
        for (var arg of cSig) {
          var jsArg = arg.split(" ").pop();
          jsArgs.push(jsArg.replaceAll("*", ""));
        }
      }
      abort("DYNAMIC_EXECUTION=0 was set, cannot eval");
    };
    var onPostCtors = [];
    var addOnPostCtor = (cb) => {
      onPostCtors.push(cb);
    };
    var alignMemory = (size, alignment) => Math.ceil(size / alignment) * alignment;
    var getMemory = (size) => {
      if (runtimeInitialized) return _calloc(size, 1);
      var ret = ___heap_base;
      var end = ret + alignMemory(size, 16);
      ___heap_base = end;
      var sbrk_ptr = _emscripten_get_sbrk_ptr();
      HEAPU32[sbrk_ptr >> 2] = end;
      return ret;
    };
    var isImmutableGlobal = (val) => {
      if (val instanceof WebAssembly.Global) try {
        val.value = val.value;
      } catch {
        return true;
      }
      return false;
    };
    var relocateExports = (exports, memoryBase = 0) => {
      function relocateExport(name, value) {
        if (isImmutableGlobal(value)) return new WebAssembly.Global({ value: "i32" }, value.value + memoryBase);
        return value;
      }
      var relocated = {};
      for (var e in exports) relocated[e] = relocateExport(0, exports[e]);
      return relocated;
    };
    var uleb128EncodeWithLen = (arr) => {
      const n = arr.length;
      return [n % 128 | 128, n >> 7, ...arr];
    };
    var wasmTypeCodes = { i: 127, p: 127, j: 126, f: 125, d: 124, e: 111 };
    var generateTypePack = (types) => uleb128EncodeWithLen(Array.from(types, (type) => {
      var code = wasmTypeCodes[type];
      return code;
    }));
    var wrapperModuleCache = {};
    var convertJsFunctionToWasm = (func, sig) => {
      var module = wrapperModuleCache[sig];
      if (!module) {
        var bytes = Uint8Array.of(0, 97, 115, 109, 1, 0, 0, 0, 1, ...uleb128EncodeWithLen([1, 96, ...generateTypePack(sig.slice(1)), ...generateTypePack(sig[0] === "v" ? "" : sig[0])]), 2, 7, 1, 1, 101, 1, 102, 0, 0, 7, 5, 1, 1, 102, 0, 0);
        module = wrapperModuleCache[sig] = new WebAssembly.Module(bytes);
      }
      var instance = new WebAssembly.Instance(module, { e: { f: func } });
      var wrappedFunc = instance.exports["f"];
      return wrappedFunc;
    };
    var functionsInTableMap;
    var freeTableIndexes = [];
    var getEmptyTableSlot = () => {
      if (freeTableIndexes.length) return freeTableIndexes.pop();
      return wasmTable["grow"](1);
    };
    var wasmTableMirror = [];
    var getWasmTableEntry = (funcPtr) => {
      var func = wasmTableMirror[funcPtr];
      if (!func) wasmTableMirror[funcPtr] = func = wasmTable.get(funcPtr);
      return func;
    };
    var updateTableMap = (offset, count) => {
      if (functionsInTableMap) for (var i = offset; i < offset + count; i++) {
        var item = getWasmTableEntry(i);
        if (item) functionsInTableMap.set(item, i);
      }
    };
    var getFunctionAddress = (func) => {
      if (!functionsInTableMap) {
        functionsInTableMap = /* @__PURE__ */ new WeakMap();
        updateTableMap(0, wasmTable.length);
      }
      return functionsInTableMap.get(func) || 0;
    };
    var setWasmTableEntry = (idx, func) => {
      wasmTable.set(idx, func);
      wasmTableMirror[idx] = wasmTable.get(idx);
    };
    var addFunctionInternal = (func, sig) => {
      var rtn = getFunctionAddress(func);
      if (rtn) return rtn;
      var ret = getEmptyTableSlot();
      try {
        setWasmTableEntry(ret, func);
      } catch (err2) {
        if (!(err2 instanceof TypeError)) throw err2;
        var wrapped = convertJsFunctionToWasm(func, sig);
        setWasmTableEntry(ret, wrapped);
      }
      functionsInTableMap.set(func, ret);
      return ret;
    };
    var dynCall = (sig, ptr, args = []) => {
      var func = getWasmTableEntry(ptr);
      var rtn = func(...args);
      return /* @__PURE__ */ (function(rtn2) {
        return rtn2;
      })(rtn);
    };
    var createInvokeFunction = (sig) => (ptr, ...args) => {
      var sp = stackSave();
      try {
        return dynCall(0, ptr, args);
      } catch (e) {
        stackRestore(sp);
        if (!(e instanceof EmscriptenEH)) throw e;
        _setThrew(1, 0);
        if (sig[0] == "j") return 0n;
      }
    };
    var createNamedFunction = (name, func) => Object.defineProperty(func, "name", { value: name });
    var isSymbolDefined = (symName) => {
      var existing = wasmImports[symName];
      if (!existing || existing.stub) return false;
      return true;
    };
    var resolveGlobalSymbol = (symName) => {
      var sym;
      if (isSymbolDefined(symName)) sym = wasmImports[symName];
      else if (symName.startsWith("invoke_")) sym = wasmImports[symName] = createNamedFunction(symName, createInvokeFunction(symName.split("_")[1]));
      return { sym, name: symName };
    };
    var reportUndefinedSymbols = () => {
      for (var [symName, entry] of Object.entries(GOT)) if (entry.value == -1) {
        var value = resolveGlobalSymbol(symName).sym;
        if (!value && !entry.required) {
          entry.value = 0;
          continue;
        }
        if (typeof value === "function") entry.value = addFunctionInternal(value, value.sig);
        else if (typeof value === "number") entry.value = value;
        else if (typeof value.value === "number") entry.value = value;
        else throw new Error(`bad export type for '${symName}': ${typeof value} (${value})`);
      }
    };
    var isInternalSym = (symName) => ["memory", "__memory_base", "__table_base", "__stack_pointer", "__indirect_function_table", "__cpp_exception", "__c_longjmp", "__wasm_apply_data_relocs", "__dso_handle", "__tls_size", "__tls_align", "__set_stack_limits", "_emscripten_tls_init", "__wasm_init_tls", "__wasm_call_ctors", "__start_em_asm", "__stop_em_asm", "__start_em_js", "__stop_em_js", "__start_em_embind", "__stop_em_embind", "__rodata_end", "__rodata_start"].includes(symName) || symName.startsWith("__em_js__");
    var updateGOT = (exports, replace) => {
      for (var symName in exports) {
        if (isInternalSym(symName)) continue;
        var value = exports[symName];
        var existingEntry = GOT[symName] && GOT[symName].value != -1;
        if (replace || !existingEntry) {
          var newValue;
          if (typeof value === "function") newValue = addFunctionInternal(value);
          else if (typeof value.value === "number") newValue = value;
          else continue;
          GOT[symName] ??= new WebAssembly.Global({ value: "i32", mutable: true });
          GOT[symName].value = newValue;
        }
      }
    };
    var instantiateModule = (binary, metadata, flags, libName, localScope, handle) => {
      var memAlign = 2 ** metadata.memoryAlign;
      var memoryBase = metadata.memorySize ? alignMemory(getMemory(metadata.memorySize + memAlign), memAlign) : 0;
      var tableBase = metadata.tableSize ? wasmTable.length : 0;
      if (handle) {
        HEAP8[handle + 8] = 1;
        HEAPU32[handle + 12 >> 2] = memoryBase;
        HEAP32[handle + 16 >> 2] = metadata.memorySize;
        HEAPU32[handle + 20 >> 2] = tableBase;
        HEAP32[handle + 24 >> 2] = metadata.tableSize;
      }
      if (metadata.tableSize) wasmTable.grow(metadata.tableSize);
      var moduleExports;
      function resolveSymbol(sym) {
        var resolved = resolveGlobalSymbol(sym).sym;
        if (!resolved && localScope) resolved = localScope[sym];
        if (!resolved) resolved = moduleExports[sym];
        return resolved;
      }
      var proxyHandler = { get(stubs, prop) {
        switch (prop) {
          case "__memory_base":
            return memoryBase;
          case "__table_base":
            return tableBase;
        }
        if (prop in wasmImports && !wasmImports[prop].stub) {
          var res = wasmImports[prop];
          return res;
        }
        if (!(prop in stubs)) {
          var resolved;
          stubs[prop] = (...args) => {
            resolved ||= resolveSymbol(prop);
            return resolved(...args);
          };
        }
        return stubs[prop];
      } };
      var proxy = new Proxy({}, proxyHandler);
      var GOTProxy = new Proxy(metadata.weakImports, GOTHandler);
      var info = { "GOT.mem": GOTProxy, "GOT.func": GOTProxy, env: proxy, wasi_snapshot_preview1: proxy };
      function postInstantiation(module2, instance2) {
        updateTableMap(tableBase, metadata.tableSize);
        moduleExports = relocateExports(instance2.exports, memoryBase);
        updateGOT(moduleExports);
        if (!flags.allowUndefined) reportUndefinedSymbols();
        if ("__start_em_asm" in moduleExports) {
          var start = moduleExports["__start_em_asm"].value;
          var stop = moduleExports["__stop_em_asm"].value;
          while (start < stop) {
            var jsString = UTF8ToString(start);
            addEmAsm(0, jsString);
            start = HEAPU8.indexOf(0, start) + 1;
          }
        }
        for (var name in moduleExports) if (name.startsWith("__em_js__")) {
          start = moduleExports[name].value;
          jsString = UTF8ToString(start);
          var [sig, body] = jsString.split("<::>");
          moduleExports[name.replace("__em_js__", "")] = addEmJs(sig);
          delete moduleExports[name];
        }
        var applyRelocs = moduleExports["__wasm_apply_data_relocs"];
        if (applyRelocs) if (runtimeInitialized) applyRelocs();
        else __RELOC_FUNCS__.push(applyRelocs);
        var init = moduleExports["__wasm_call_ctors"];
        if (init) if (runtimeInitialized) init();
        else addOnPostCtor(init);
        return moduleExports;
      }
      if (flags.loadAsync) {
        if (binary instanceof WebAssembly.Module) {
          var instance = new WebAssembly.Instance(binary, info);
          return Promise.resolve(postInstantiation(0, instance));
        }
        return WebAssembly.instantiate(binary, info).then(({ module: module2, instance: instance2 }) => postInstantiation(0, instance2));
      }
      var module = binary instanceof WebAssembly.Module ? binary : new WebAssembly.Module(binary);
      instance = new WebAssembly.Instance(module, info);
      return postInstantiation(0, instance);
    };
    var loadWebAssemblyModule = (binary, flags, libName, localScope, handle) => {
      var metadata = getDylinkMetadata(binary);
      flags = { ...flags, rpath: { parentLibPath: libName, paths: metadata.runtimePaths } };
      if (flags.loadAsync) return metadata.neededDynlibs.reduce((chain, needed2) => chain.then(() => {
        needed2 = findLibraryFS(needed2, flags.rpath) ?? needed2;
        return loadDynamicLibrary(needed2, flags, localScope);
      }), Promise.resolve()).then(() => instantiateModule(binary, metadata, flags, 0, localScope, handle));
      for (var needed of metadata.neededDynlibs) {
        needed = findLibraryFS(needed, flags.rpath) ?? needed;
        loadDynamicLibrary(needed, flags, localScope);
      }
      return instantiateModule(binary, metadata, flags, 0, localScope, handle);
    };
    var mergeLibSymbols = (exports) => {
      for (var [sym, exp] of Object.entries(exports)) {
        const setImport = (target) => {
          if (!isSymbolDefined(target)) wasmImports[target] = exp;
        };
        setImport(sym);
        const main_alias = "__main_argc_argv";
        if (sym == "main") setImport(main_alias);
        if (sym == main_alias) setImport("main");
      }
    };
    var preloadedWasm = {};
    function loadDynamicLibrary(libName, flags = { global: true, nodelete: true }, localScope, handle) {
      var dso = LDSO.loadedLibsByName[libName];
      if (dso) {
        if (!flags.global) {
          if (localScope) Object.assign(localScope, dso.exports);
        } else if (!dso.global) {
          dso.global = true;
          mergeLibSymbols(dso.exports, libName);
        }
        if (flags.nodelete && dso.refcount !== 1 / 0) dso.refcount = 1 / 0;
        dso.refcount++;
        if (handle) LDSO.loadedLibsByHandle[handle] = dso;
        return flags.loadAsync ? Promise.resolve(true) : true;
      }
      dso = newDSO(libName, handle, "loading");
      dso.refcount = flags.nodelete ? 1 / 0 : 1;
      dso.global = flags.global;
      function loadLibData() {
        if (handle) {
          var data = HEAPU32[handle + 28 >> 2];
          var dataSize = HEAPU32[handle + 32 >> 2];
          if (data && dataSize) {
            var libData = HEAP8.slice(data, data + dataSize);
            return flags.loadAsync ? Promise.resolve(libData) : libData;
          }
        }
        var f = findLibraryFS(libName, flags.rpath);
        if (f) {
          libData = FS2.readFile(f, { encoding: "binary" });
          return flags.loadAsync ? Promise.resolve(libData) : libData;
        }
        var libFile = locateFile(libName);
        if (flags.loadAsync) return asyncLoad(libFile);
        if (!readBinary) throw new Error(`${libFile}: file not found, and synchronous loading of external files is not available`);
        return readBinary(libFile);
      }
      function getExports() {
        var preloaded = preloadedWasm[libName];
        if (preloaded) return flags.loadAsync ? Promise.resolve(preloaded) : preloaded;
        if (flags.loadAsync) return loadLibData().then((libData) => loadWebAssemblyModule(libData, flags, libName, localScope, handle));
        return loadWebAssemblyModule(loadLibData(), flags, libName, localScope, handle);
      }
      function moduleLoaded(exports) {
        if (dso.global) mergeLibSymbols(exports, libName);
        else if (localScope) Object.assign(localScope, exports);
        dso.exports = exports;
      }
      if (flags.loadAsync) return getExports().then((exports) => {
        moduleLoaded(exports);
        return true;
      });
      moduleLoaded(getExports());
      return true;
    }
    var loadDylibs = async () => {
      if (!dynamicLibraries.length) {
        reportUndefinedSymbols();
        return;
      }
      for (var lib of dynamicLibraries) await loadDynamicLibrary(lib, { loadAsync: true, global: true, nodelete: true, allowUndefined: true });
      reportUndefinedSymbols();
    };
    var noExitRuntime = true;
    class ExceptionInfo {
      constructor(excPtr) {
        this.excPtr = excPtr;
        this.ptr = excPtr - 24;
      }
      set_type(type) {
        HEAPU32[this.ptr + 4 >> 2] = type;
      }
      get_type() {
        return HEAPU32[this.ptr + 4 >> 2];
      }
      set_destructor(destructor) {
        HEAPU32[this.ptr + 8 >> 2] = destructor;
      }
      get_destructor() {
        return HEAPU32[this.ptr + 8 >> 2];
      }
      set_caught(caught) {
        caught = caught ? 1 : 0;
        HEAP8[this.ptr + 12] = caught;
      }
      get_caught() {
        return HEAP8[this.ptr + 12] != 0;
      }
      set_rethrown(rethrown) {
        rethrown = rethrown ? 1 : 0;
        HEAP8[this.ptr + 13] = rethrown;
      }
      get_rethrown() {
        return HEAP8[this.ptr + 13] != 0;
      }
      init(type, destructor) {
        this.set_adjusted_ptr(0);
        this.set_type(type);
        this.set_destructor(destructor);
      }
      set_adjusted_ptr(adjustedPtr) {
        HEAPU32[this.ptr + 16 >> 2] = adjustedPtr;
      }
      get_adjusted_ptr() {
        return HEAPU32[this.ptr + 16 >> 2];
      }
    }
    var uncaughtExceptionCount = 0;
    var __Unwind_RaiseException = () => {
      abort();
    };
    var ___cxa_throw = (ptr, type, destructor) => {
      var info = new ExceptionInfo(ptr);
      info.init(type, destructor);
      uncaughtExceptionCount++;
      __Unwind_RaiseException();
    };
    ___cxa_throw.sig = "vppp";
    var SYSCALLS = { currentUmask: 18, calculateAt(dirfd, path, allowEmpty = false) {
      if (PATH.isAbs(path)) return path;
      var dir;
      if (dirfd === -100) dir = FS2.cwd();
      else {
        var dirstream = SYSCALLS.getStreamFromFD(dirfd);
        dir = dirstream.path;
      }
      if (path.length == 0) {
        if (!allowEmpty) throw new FS2.ErrnoError(44);
        return dir;
      }
      return dir + "/" + path;
    }, writeStat(buf, stat) {
      HEAPU32[buf >> 2] = stat.dev;
      HEAPU32[buf + 4 >> 2] = stat.mode;
      HEAPU32[buf + 8 >> 2] = stat.nlink;
      HEAPU32[buf + 12 >> 2] = stat.uid;
      HEAPU32[buf + 16 >> 2] = stat.gid;
      HEAPU32[buf + 20 >> 2] = stat.rdev;
      HEAP64[buf + 24 >> 3] = BigInt(stat.size);
      HEAP32[buf + 32 >> 2] = 4096;
      HEAP32[buf + 36 >> 2] = stat.blocks;
      var atime = stat.atime.getTime();
      var mtime = stat.mtime.getTime();
      var ctime = stat.ctime.getTime();
      HEAP64[buf + 40 >> 3] = BigInt(Math.floor(atime / 1e3));
      HEAPU32[buf + 48 >> 2] = atime % 1e3 * 1e3 * 1e3;
      HEAP64[buf + 56 >> 3] = BigInt(Math.floor(mtime / 1e3));
      HEAPU32[buf + 64 >> 2] = mtime % 1e3 * 1e3 * 1e3;
      HEAP64[buf + 72 >> 3] = BigInt(Math.floor(ctime / 1e3));
      HEAPU32[buf + 80 >> 2] = ctime % 1e3 * 1e3 * 1e3;
      HEAP64[buf + 88 >> 3] = BigInt(stat.ino);
      return 0;
    }, writeStatFs(buf, stats) {
      HEAPU32[buf + 4 >> 2] = stats.bsize;
      HEAPU32[buf + 60 >> 2] = stats.bsize;
      HEAP64[buf + 8 >> 3] = BigInt(stats.blocks);
      HEAP64[buf + 16 >> 3] = BigInt(stats.bfree);
      HEAP64[buf + 24 >> 3] = BigInt(stats.bavail);
      HEAP64[buf + 32 >> 3] = BigInt(stats.files);
      HEAP64[buf + 40 >> 3] = BigInt(stats.ffree);
      HEAPU32[buf + 48 >> 2] = stats.fsid;
      HEAPU32[buf + 64 >> 2] = stats.flags;
      HEAPU32[buf + 56 >> 2] = stats.namelen;
    }, doMsync(addr, stream, len, flags, offset) {
      if (!FS2.isFile(stream.node.mode)) throw new FS2.ErrnoError(43);
      if (flags & 2) return 0;
      var buffer = HEAPU8.subarray(addr, addr + len);
      FS2.msync(stream, buffer, offset, len, flags);
    }, getStreamFromFD(fd) {
      var stream = FS2.getStreamChecked(fd);
      return stream;
    }, varargs: void 0, getStr(ptr) {
      var ret = UTF8ToString(ptr);
      return ret;
    } };
    function ___syscall_dup3(fd, newfd, flags) {
      try {
        if (fd === newfd) return -28;
        if (flags & -524289) return -28;
        var old = SYSCALLS.getStreamFromFD(fd);
        if (newfd < 0 || newfd >= 4096) return -8;
        var existing = FS2.getStream(newfd);
        if (existing) FS2.close(existing);
        var stream = FS2.dupStream(old, newfd);
        if (flags & 524288) stream.flags |= 524288;
        return stream.fd;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_dup3.sig = "iiii";
    function ___syscall_faccessat(dirfd, path, amode) {
      try {
        path = SYSCALLS.getStr(path);
        path = SYSCALLS.calculateAt(dirfd, path);
        if (amode & -8) return -28;
        var lookup = FS2.lookupPath(path, { follow: true });
        var node = lookup.node;
        if (!node) return -44;
        var perms = "";
        if (amode & 4) perms += "r";
        if (amode & 2) perms += "w";
        if (amode & 1) perms += "x";
        if (perms && FS2.nodePermissions(node, perms)) return -2;
        return 0;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_faccessat.sig = "iipii";
    var syscallGetVarargI = () => {
      var ret = HEAP32[+SYSCALLS.varargs >> 2];
      SYSCALLS.varargs += 4;
      return ret;
    };
    function ___syscall_fcntl64(fd, cmd, varargs) {
      SYSCALLS.varargs = varargs;
      try {
        var stream = SYSCALLS.getStreamFromFD(fd);
        switch (cmd) {
          case 0:
            var arg = syscallGetVarargI();
            if (arg < 0) return -28;
            while (FS2.streams[arg]) arg++;
            var newStream;
            newStream = FS2.dupStream(stream, arg);
            return newStream.fd;
          case 1:
          case 2:
            return 0;
          case 3:
            return stream.flags;
          case 4:
            arg = syscallGetVarargI();
            stream.flags = stream.flags & -289793 | arg & 289792;
            return 0;
          case 12:
            arg = syscallGetVarargP();
            HEAP16[arg + 0 >> 1] = 2;
            return 0;
          case 13:
          case 14:
            return 0;
        }
        return -28;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_fcntl64.sig = "iiip";
    function ___syscall_fstat64(fd, buf) {
      try {
        return SYSCALLS.writeStat(buf, FS2.fstat(fd));
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_fstat64.sig = "iip";
    var bigintToI53Checked = (num) => num < -9007199254740992 || num > 9007199254740992 ? NaN : Number(num);
    function ___syscall_ftruncate64(fd, length) {
      length = bigintToI53Checked(length);
      try {
        if (isNaN(length)) return -22;
        FS2.ftruncate(fd, length);
        return 0;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_ftruncate64.sig = "iij";
    function ___syscall_getcwd(buf, size) {
      try {
        if (!size) return -28;
        var cwd = FS2.cwd();
        var cwdLengthInBytes = lengthBytesUTF8(cwd) + 1;
        if (size < cwdLengthInBytes) return -68;
        stringToUTF8(cwd, buf, size);
        return cwdLengthInBytes;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_getcwd.sig = "ipp";
    function ___syscall_getdents64(fd, dirp, count) {
      try {
        var stream = SYSCALLS.getStreamFromFD(fd);
        stream.getdents ||= FS2.readdir(stream.path);
        var pos = 0;
        var off = FS2.llseek(stream, 0, 1);
        var startIdx = Math.floor(off / 280);
        var endIdx = Math.min(stream.getdents.length, startIdx + Math.floor(count / 280));
        for (var idx = startIdx; idx < endIdx; idx++) {
          var id;
          var type;
          var name = stream.getdents[idx];
          if (name === ".") {
            id = stream.node.id;
            type = 4;
          } else if (name === "..") {
            var lookup = FS2.lookupPath(stream.path, { parent: true });
            id = lookup.node.id;
            type = 4;
          } else {
            var child;
            try {
              child = FS2.lookupNode(stream.node, name);
            } catch (e) {
              if (e?.errno === 28) continue;
              throw e;
            }
            id = child.id;
            type = FS2.isChrdev(child.mode) ? 2 : FS2.isDir(child.mode) ? 4 : FS2.isLink(child.mode) ? 10 : 8;
          }
          HEAP64[dirp + pos >> 3] = BigInt(id);
          HEAP64[dirp + pos + 8 >> 3] = BigInt((idx + 1) * 280);
          HEAP16[dirp + pos + 16 >> 1] = 280;
          HEAP8[dirp + pos + 18] = type;
          stringToUTF8(name, dirp + pos + 19, 256);
          pos += 280;
        }
        FS2.llseek(stream, idx * 280, 0);
        return pos;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_getdents64.sig = "iipp";
    function ___syscall_ioctl(fd, op, varargs) {
      SYSCALLS.varargs = varargs;
      try {
        var stream = SYSCALLS.getStreamFromFD(fd);
        switch (op) {
          case 21509:
            if (!stream.tty) return -59;
            return 0;
          case 21505:
            if (!stream.tty) return -59;
            if (stream.tty.ops.ioctl_tcgets) {
              var termios = stream.tty.ops.ioctl_tcgets(stream);
              var argp = syscallGetVarargP();
              HEAP32[argp >> 2] = termios.c_iflag || 0;
              HEAP32[argp + 4 >> 2] = termios.c_oflag || 0;
              HEAP32[argp + 8 >> 2] = termios.c_cflag || 0;
              HEAP32[argp + 12 >> 2] = termios.c_lflag || 0;
              for (var i = 0; i < 32; i++) HEAP8[argp + i + 17] = termios.c_cc[i] || 0;
              return 0;
            }
            return 0;
          case 21510:
          case 21511:
          case 21512:
            if (!stream.tty) return -59;
            return 0;
          case 21506:
          case 21507:
          case 21508:
            if (!stream.tty) return -59;
            if (stream.tty.ops.ioctl_tcsets) {
              argp = syscallGetVarargP();
              var c_iflag = HEAP32[argp >> 2];
              var c_oflag = HEAP32[argp + 4 >> 2];
              var c_cflag = HEAP32[argp + 8 >> 2];
              var c_lflag = HEAP32[argp + 12 >> 2];
              var c_cc = [];
              for (i = 0; i < 32; i++) c_cc.push(HEAP8[argp + i + 17]);
              return stream.tty.ops.ioctl_tcsets(stream.tty, op, { c_iflag, c_oflag, c_cflag, c_lflag, c_cc });
            }
            return 0;
          case 21519:
            if (!stream.tty) return -59;
            argp = syscallGetVarargP();
            HEAP32[argp >> 2] = 0;
            return 0;
          case 21520:
            if (!stream.tty) return -59;
            return -28;
          case 21537:
          case 21531:
            argp = syscallGetVarargP();
            return FS2.ioctl(stream, op, argp);
          case 21523:
            if (!stream.tty) return -59;
            if (stream.tty.ops.ioctl_tiocgwinsz) {
              var winsize = stream.tty.ops.ioctl_tiocgwinsz(stream.tty);
              argp = syscallGetVarargP();
              HEAP16[argp >> 1] = winsize[0];
              HEAP16[argp + 2 >> 1] = winsize[1];
            }
            return 0;
          case 21524:
            if (!stream.tty) return -59;
            return 0;
          case 21515:
            if (!stream.tty) return -59;
            return 0;
          default:
            return -28;
        }
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_ioctl.sig = "iiip";
    function ___syscall_lstat64(path, buf) {
      try {
        path = SYSCALLS.getStr(path);
        return SYSCALLS.writeStat(buf, FS2.lstat(path));
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_lstat64.sig = "ipp";
    function ___syscall_newfstatat(dirfd, path, buf, flags) {
      try {
        path = SYSCALLS.getStr(path);
        var nofollow = flags & 256;
        var allowEmpty = flags & 4096;
        flags &= -6401;
        path = SYSCALLS.calculateAt(dirfd, path, allowEmpty);
        return SYSCALLS.writeStat(buf, nofollow ? FS2.lstat(path) : FS2.stat(path));
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_newfstatat.sig = "iippi";
    function ___syscall_openat(dirfd, path, flags, varargs) {
      SYSCALLS.varargs = varargs;
      try {
        path = SYSCALLS.getStr(path);
        path = SYSCALLS.calculateAt(dirfd, path);
        var mode = varargs ? syscallGetVarargI() : 0;
        if (flags & 64) mode &= ~SYSCALLS.currentUmask;
        return FS2.open(path, flags, mode).fd;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_openat.sig = "iipip";
    function ___syscall_readlinkat(dirfd, path, buf, bufsize) {
      try {
        path = SYSCALLS.getStr(path);
        path = SYSCALLS.calculateAt(dirfd, path);
        if (bufsize <= 0) return -28;
        var ret = FS2.readlink(path);
        var len = Math.min(bufsize, lengthBytesUTF8(ret));
        var endChar = HEAP8[buf + len];
        stringToUTF8(ret, buf, bufsize + 1);
        HEAP8[buf + len] = endChar;
        return len;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_readlinkat.sig = "iippp";
    function ___syscall_rmdir(path) {
      try {
        path = SYSCALLS.getStr(path);
        FS2.rmdir(path);
        return 0;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_rmdir.sig = "ip";
    function ___syscall_stat64(path, buf) {
      try {
        path = SYSCALLS.getStr(path);
        return SYSCALLS.writeStat(buf, FS2.stat(path));
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_stat64.sig = "ipp";
    function ___syscall_unlinkat(dirfd, path, flags) {
      try {
        path = SYSCALLS.getStr(path);
        path = SYSCALLS.calculateAt(dirfd, path);
        if (!flags) FS2.unlink(path);
        else if (flags === 512) FS2.rmdir(path);
        else return -28;
        return 0;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return -e.errno;
      }
    }
    ___syscall_unlinkat.sig = "iipi";
    var __abort_js = () => abort("");
    __abort_js.sig = "v";
    var dlSetError = (msg) => {
      var sp = stackSave();
      var cmsg = stringToUTF8OnStack(msg);
      ___dl_seterr(cmsg, 0);
      stackRestore(sp);
    };
    var dlopenInternal = (handle, jsflags) => {
      var filename = UTF8ToString(handle + 36);
      var flags = HEAP32[handle + 4 >> 2];
      filename = PATH.normalize(filename);
      var global = Boolean(flags & 256);
      var localScope = global ? null : {};
      var combinedFlags = { global, nodelete: Boolean(flags & 4096), loadAsync: jsflags.loadAsync };
      if (jsflags.loadAsync) return loadDynamicLibrary(filename, combinedFlags, localScope, handle);
      try {
        return loadDynamicLibrary(filename, combinedFlags, localScope, handle);
      } catch (e) {
        dlSetError(`could not load dynamic lib: ${filename}
${e}`);
        return 0;
      }
    };
    var __dlopen_js = (handle) => dlopenInternal(handle, { loadAsync: false });
    __dlopen_js.sig = "pp";
    var hasOwn = Object.hasOwn;
    var __dlsym_js = (handle, symbol, symbolIndex) => {
      symbol = UTF8ToString(symbol);
      var lib = LDSO.loadedLibsByHandle[handle];
      if (!hasOwn(lib.exports, symbol) || lib.exports[symbol].stub) {
        dlSetError(`Tried to lookup unknown symbol "${symbol}" in dynamic lib: ${lib.name}`);
        return 0;
      }
      var exportName = symbol;
      var result = lib.exports[exportName];
      if (typeof result === "function") {
        var addr = getFunctionAddress(result);
        if (addr) result = addr;
        else {
          result = addFunctionInternal(result, result.sig);
          var newSymIndex = Object.keys(lib.exports).indexOf(exportName);
          HEAPU32[symbolIndex >> 2] = newSymIndex;
        }
      }
      return result;
    };
    __dlsym_js.sig = "pppp";
    var AsciiToString_cache = {};
    var AsciiToString = (ptr) => {
      var origPtr = ptr;
      var useCache = ptr >= 1024 && ptr < 363644;
      if (useCache) {
        var rtn = AsciiToString_cache[origPtr];
        if (rtn != null) return rtn;
      }
      var str = "";
      while (1) {
        var ch = HEAPU8[ptr++];
        if (!ch) break;
        str += String.fromCharCode(ch);
      }
      if (useCache) AsciiToString_cache[origPtr] = str;
      return str;
    };
    var integerReadValueFromPointer = (name, width, signed) => {
      switch (width) {
        case 1:
          return signed ? (pointer) => HEAP8[pointer] : (pointer) => HEAPU8[pointer];
        case 2:
          return signed ? (pointer) => HEAP16[pointer >> 1] : (pointer) => HEAPU16[pointer >> 1];
        case 4:
          return signed ? (pointer) => HEAP32[pointer >> 2] : (pointer) => HEAPU32[pointer >> 2];
        case 8:
          return signed ? (pointer) => HEAP64[pointer >> 3] : (pointer) => HEAPU64[pointer >> 3];
        default:
          throw new TypeError(`invalid integer width (${width}): ${name}`);
      }
    };
    var awaitingDependencies = {};
    var registeredTypes = {};
    class BindingError extends Error {
      constructor(message) {
        super(message);
        this.name = "BindingError";
      }
    }
    var throwBindingError = (message) => {
      throw new BindingError(message);
    };
    var typeDependencies = {};
    function sharedRegisterType(typeID, registeredInstance, options = {}) {
      var name = registeredInstance.name;
      if (!typeID) throwBindingError(`type "${name}" must have a positive integer typeid pointer`);
      if (registeredTypes[typeID]) if (options.ignoreDuplicateRegistrations) return;
      else throwBindingError(`Cannot register type '${name}' twice`);
      registeredTypes[typeID] = registeredInstance;
      delete typeDependencies[typeID];
      if (awaitingDependencies[typeID]) {
        var callbacks = awaitingDependencies[typeID];
        delete awaitingDependencies[typeID];
        callbacks.forEach((cb) => cb());
      }
    }
    function registerType(typeID, registeredInstance, options = {}) {
      return sharedRegisterType(typeID, registeredInstance, options);
    }
    var __embind_register_bigint = (typeID, name, size, minRange, maxRange) => {
      name = AsciiToString(name);
      const isUnsignedType = minRange === 0n;
      let fromWireType = (value) => value;
      if (isUnsignedType) {
        const bitSize = size * 8;
        fromWireType = (value) => BigInt.asUintN(bitSize, value);
        maxRange = fromWireType(maxRange);
      }
      registerType(typeID, { name, fromWireType, toWireType: (destructors, value) => {
        if (typeof value === "number") value = BigInt(value);
        return value;
      }, readValueFromPointer: integerReadValueFromPointer(name, size, !isUnsignedType) });
    };
    __embind_register_bigint.sig = "vpppjj";
    var __embind_register_bool = (typeID, name, trueValue, falseValue) => {
      name = AsciiToString(name);
      registerType(typeID, { name, fromWireType: function(wt) {
        return !!wt;
      }, toWireType: function(destructors, o) {
        return o ? trueValue : falseValue;
      }, readValueFromPointer: function(pointer) {
        return this.fromWireType(HEAPU8[pointer]);
      } });
    };
    __embind_register_bool.sig = "vppii";
    var finalizationRegistry = false;
    var detachFinalizer = () => {
    };
    var runDestructor = ($$) => {
      if ($$.smartPtr) $$.smartPtrType.rawDestructor($$.smartPtr);
      else $$.ptrType.registeredClass.rawDestructor($$.ptr);
    };
    var releaseClassHandle = ($$) => {
      $$.count.value -= 1;
      var toDelete = 0 === $$.count.value;
      if (toDelete) runDestructor($$);
    };
    var attachFinalizer = (handle) => {
      if (!globalThis.FinalizationRegistry) {
        attachFinalizer = (handle2) => handle2;
        return handle;
      }
      finalizationRegistry = new FinalizationRegistry((info) => {
        releaseClassHandle(info.$$);
      });
      attachFinalizer = (handle2) => {
        var $$ = handle2.$$;
        var hasSmartPtr = !!$$.smartPtr;
        if (hasSmartPtr) {
          var info = { $$ };
          finalizationRegistry.register(handle2, info, handle2);
        }
        return handle2;
      };
      detachFinalizer = (handle2) => finalizationRegistry.unregister(handle2);
      return attachFinalizer(handle);
    };
    var deletionQueue = [];
    var flushPendingDeletes = () => {
      while (deletionQueue.length) {
        var obj = deletionQueue.pop();
        obj.$$.deleteScheduled = false;
        obj["delete"]();
      }
    };
    var shallowCopyInternalPointer = (o) => ({ count: o.count, deleteScheduled: o.deleteScheduled, preservePointerOnDelete: o.preservePointerOnDelete, ptr: o.ptr, ptrType: o.ptrType, smartPtr: o.smartPtr, smartPtrType: o.smartPtrType });
    var throwInstanceAlreadyDeleted = (obj) => {
      throwBindingError((function(handle) {
        return handle.$$.ptrType.registeredClass.name;
      })(obj) + " instance already deleted");
    };
    function ClassHandle() {
    }
    function RegisteredClass(name, constructor, instancePrototype, rawDestructor, baseClass, getActualType, upcast, downcast) {
      this.name = name;
      this.constructor = constructor;
      this.instancePrototype = instancePrototype;
      this.rawDestructor = rawDestructor;
      this.baseClass = baseClass;
      this.getActualType = getActualType;
      this.upcast = upcast;
      this.downcast = downcast;
      this.pureVirtualFunctions = [];
    }
    var embindRepr = (v) => {
      if (v === null) return "null";
      var t = typeof v;
      if (t === "object" || t === "array" || t === "function") return v.toString();
      else return "" + v;
    };
    var upcastPointer = (ptr, ptrClass, desiredClass) => {
      while (ptrClass !== desiredClass) {
        if (!ptrClass.upcast) throwBindingError(`Expected null or instance of ${desiredClass.name}, got an instance of ${ptrClass.name}`);
        ptr = ptrClass.upcast(ptr);
        ptrClass = ptrClass.baseClass;
      }
      return ptr;
    };
    function constNoSmartPtrRawPointerToWireType(destructors, handle) {
      if (handle === null) {
        if (this.isReference) throwBindingError(`null is not a valid ${this.name}`);
        return 0;
      }
      if (!handle.$$) throwBindingError(`Cannot pass "${embindRepr(handle)}" as a ${this.name}`);
      if (!handle.$$.ptr) throwBindingError(`Cannot pass deleted object as a pointer of type ${this.name}`);
      var handleClass = handle.$$.ptrType.registeredClass;
      var ptr = upcastPointer(handle.$$.ptr, handleClass, this.registeredClass);
      return ptr;
    }
    var emval_freelist = [];
    var emval_handles = [0, 1, , 1, null, 1, true, 1, false, 1];
    var Emval = { toValue: (handle) => {
      if (!handle) throwBindingError(`Cannot use deleted val. handle = ${handle}`);
      return emval_handles[handle];
    }, toHandle: (value) => {
      switch (value) {
        case void 0:
          return 2;
        case null:
          return 4;
        case true:
          return 6;
        case false:
          return 8;
        default: {
          const handle = emval_freelist.pop() || emval_handles.length;
          emval_handles[handle] = value;
          emval_handles[handle + 1] = 1;
          return handle;
        }
      }
    } };
    function genericPointerToWireType(destructors, handle) {
      var ptr;
      if (handle === null) {
        if (this.isReference) throwBindingError(`null is not a valid ${this.name}`);
        if (this.isSmartPointer) {
          ptr = this.rawConstructor();
          if (destructors !== null) destructors.push(this.rawDestructor, ptr);
          return ptr;
        } else return 0;
      }
      if (!handle || !handle.$$) throwBindingError(`Cannot pass "${embindRepr(handle)}" as a ${this.name}`);
      if (!handle.$$.ptr) throwBindingError(`Cannot pass deleted object as a pointer of type ${this.name}`);
      if (!this.isConst && handle.$$.ptrType.isConst) throwBindingError(`Cannot convert argument of type ${handle.$$.smartPtrType ? handle.$$.smartPtrType.name : handle.$$.ptrType.name} to parameter type ${this.name}`);
      var handleClass = handle.$$.ptrType.registeredClass;
      ptr = upcastPointer(handle.$$.ptr, handleClass, this.registeredClass);
      if (this.isSmartPointer) {
        if (void 0 === handle.$$.smartPtr) throwBindingError("Passing raw pointer to smart pointer is illegal");
        switch (this.sharingPolicy) {
          case 0:
            if (handle.$$.smartPtrType === this) ptr = handle.$$.smartPtr;
            else throwBindingError(`Cannot convert argument of type ${handle.$$.smartPtrType ? handle.$$.smartPtrType.name : handle.$$.ptrType.name} to parameter type ${this.name}`);
            break;
          case 1:
            ptr = handle.$$.smartPtr;
            break;
          case 2:
            if (handle.$$.smartPtrType === this) ptr = handle.$$.smartPtr;
            else {
              var clonedHandle = handle["clone"]();
              ptr = this.rawShare(ptr, Emval.toHandle(() => clonedHandle["delete"]()));
              if (destructors !== null) destructors.push(this.rawDestructor, ptr);
            }
            break;
          default:
            throwBindingError("Unsupported sharing policy");
        }
      }
      return ptr;
    }
    var downcastPointer = (ptr, ptrClass, desiredClass) => {
      if (ptrClass === desiredClass) return ptr;
      if (void 0 === desiredClass.baseClass) return null;
      var rv = downcastPointer(ptr, ptrClass, desiredClass.baseClass);
      if (rv === null) return null;
      return desiredClass.downcast(rv);
    };
    var getBasestPointer = (class_, ptr) => {
      if (ptr === void 0) throwBindingError("ptr should not be undefined");
      while (class_.baseClass) {
        ptr = class_.upcast(ptr);
        class_ = class_.baseClass;
      }
      return ptr;
    };
    var registeredInstances = /* @__PURE__ */ new Map();
    var getInheritedInstance = (class_, ptr) => {
      ptr = getBasestPointer(class_, ptr);
      return registeredInstances.get(ptr);
    };
    class InternalError extends Error {
      constructor(message) {
        super(message);
        this.name = "InternalError";
      }
    }
    var throwInternalError = (message) => {
      throw new InternalError(message);
    };
    var makeClassHandle = (prototype, record) => {
      if (!record.ptrType || !record.ptr) throwInternalError("makeClassHandle requires ptr and ptrType");
      var hasSmartPtrType = !!record.smartPtrType;
      var hasSmartPtr = !!record.smartPtr;
      if (hasSmartPtrType !== hasSmartPtr) throwInternalError("Both smartPtrType and smartPtr must be specified");
      record.count = { value: 1 };
      return attachFinalizer(Object.create(prototype, { $$: { value: record, writable: true } }));
    };
    var registeredPointers = {};
    function RegisteredPointer_fromWireType(ptr) {
      var rawPointer = this.getPointee(ptr);
      if (!rawPointer) {
        this.destructor(ptr);
        return null;
      }
      var registeredInstance = getInheritedInstance(this.registeredClass, rawPointer);
      if (void 0 !== registeredInstance) if (0 === registeredInstance.$$.count.value) {
        registeredInstance.$$.ptr = rawPointer;
        registeredInstance.$$.smartPtr = ptr;
        return registeredInstance["clone"]();
      } else {
        var rv = registeredInstance["clone"]();
        this.destructor(ptr);
        return rv;
      }
      function makeDefaultHandle() {
        if (this.isSmartPointer) return makeClassHandle(this.registeredClass.instancePrototype, { ptrType: this.pointeeType, ptr: rawPointer, smartPtrType: this, smartPtr: ptr });
        else return makeClassHandle(this.registeredClass.instancePrototype, { ptrType: this, ptr });
      }
      var actualType = this.registeredClass.getActualType(rawPointer);
      var registeredPointerRecord = registeredPointers[actualType];
      if (!registeredPointerRecord) return makeDefaultHandle.call(this);
      var toType;
      if (this.isConst) toType = registeredPointerRecord.constPointerType;
      else toType = registeredPointerRecord.pointerType;
      var dp = downcastPointer(rawPointer, this.registeredClass, toType.registeredClass);
      if (dp === null) return makeDefaultHandle.call(this);
      if (this.isSmartPointer) return makeClassHandle(toType.registeredClass.instancePrototype, { ptrType: toType, ptr: dp, smartPtrType: this, smartPtr: ptr });
      else return makeClassHandle(toType.registeredClass.instancePrototype, { ptrType: toType, ptr: dp });
    }
    function readPointer(pointer) {
      return this.fromWireType(HEAPU32[pointer >> 2]);
    }
    function nonConstNoSmartPtrRawPointerToWireType(destructors, handle) {
      if (handle === null) {
        if (this.isReference) throwBindingError(`null is not a valid ${this.name}`);
        return 0;
      }
      if (!handle.$$) throwBindingError(`Cannot pass "${embindRepr(handle)}" as a ${this.name}`);
      if (!handle.$$.ptr) throwBindingError(`Cannot pass deleted object as a pointer of type ${this.name}`);
      if (handle.$$.ptrType.isConst) throwBindingError(`Cannot convert argument of type ${handle.$$.ptrType.name} to parameter type ${this.name}`);
      var handleClass = handle.$$.ptrType.registeredClass;
      var ptr = upcastPointer(handle.$$.ptr, handleClass, this.registeredClass);
      return ptr;
    }
    function RegisteredPointer(name, registeredClass, isReference, isConst, isSmartPointer, pointeeType, sharingPolicy, rawGetPointee, rawConstructor, rawShare, rawDestructor) {
      this.name = name;
      this.registeredClass = registeredClass;
      this.isReference = isReference;
      this.isConst = isConst;
      this.isSmartPointer = isSmartPointer;
      this.pointeeType = pointeeType;
      this.sharingPolicy = sharingPolicy;
      this.rawGetPointee = rawGetPointee;
      this.rawConstructor = rawConstructor;
      this.rawShare = rawShare;
      this.rawDestructor = rawDestructor;
      if (!isSmartPointer && registeredClass.baseClass === void 0) if (isConst) this.toWireType = constNoSmartPtrRawPointerToWireType;
      else this.toWireType = nonConstNoSmartPtrRawPointerToWireType;
      else {
        this.toWireType = genericPointerToWireType;
        if (isSmartPointer) this.usesDestructor = true;
      }
    }
    var embind__requireFunction = (signature, rawFunction) => {
      signature = AsciiToString(signature);
      var fp = (function() {
        var rtn = getWasmTableEntry(rawFunction);
        return rtn;
      })();
      if (typeof fp !== "function") throwBindingError(`unknown function pointer with signature ${signature}: ${rawFunction}`);
      return fp;
    };
    var ensureOverloadTable = (proto, methodName, humanName) => {
      if (void 0 === proto[methodName].overloadTable) {
        var prevFunc = proto[methodName];
        proto[methodName] = function(...args) {
          if (!proto[methodName].overloadTable[args.length]) throwBindingError(`Function '${humanName}' called with an invalid number of arguments (${args.length}) - expects one of (${proto[methodName].overloadTable})!`);
          return proto[methodName].overloadTable[args.length].apply(this, args);
        };
        proto[methodName].overloadTable = [];
        proto[methodName].overloadTable[prevFunc.argCount] = prevFunc;
      }
    };
    var exposePublicSymbol = (name, value, numArguments) => {
      if (hasOwn(Module3, name)) {
        if (void 0 === numArguments || void 0 !== Module3[name].overloadTable && void 0 !== Module3[name].overloadTable[numArguments]) throwBindingError(`Cannot register public name '${name}' twice`);
        ensureOverloadTable(Module3, name, name);
        if (Module3[name].overloadTable[numArguments]) throwBindingError(`Cannot register multiple overloads of a function with the same number of arguments (${numArguments})!`);
        Module3[name].overloadTable[numArguments] = value;
      } else {
        Module3[name] = value;
        Module3[name].argCount = numArguments;
      }
    };
    var makeLegalFunctionName = (name) => {
      name = name.replace(/[^a-zA-Z0-9_]/g, "$");
      var f = name.charCodeAt(0);
      if (f >= 48 && f <= 57) return `_${name}`;
      return name;
    };
    var replacePublicSymbol = (name, value, numArguments) => {
      if (!hasOwn(Module3, name)) throwInternalError("Replacing nonexistent public symbol");
      if (void 0 !== Module3[name].overloadTable && void 0 !== numArguments) Module3[name].overloadTable[numArguments] = value;
      else {
        Module3[name] = value;
        Module3[name].argCount = numArguments;
      }
    };
    class UnboundTypeError extends Error {
    }
    var getTypeName = (typeID) => {
      var ptr = ___getTypeName(typeID);
      var rv = AsciiToString(ptr);
      _free(ptr);
      return rv;
    };
    var throwUnboundTypeError = (message, types) => {
      var unboundTypes = [];
      var seen = {};
      types.forEach(function visit(type) {
        if (seen[type]) return;
        if (registeredTypes[type]) return;
        if (typeDependencies[type]) {
          typeDependencies[type].forEach(visit);
          return;
        }
        unboundTypes.push(type);
        seen[type] = true;
      });
      throw new UnboundTypeError(`${message}: ` + unboundTypes.map(getTypeName).join([", "]));
    };
    var whenDependentTypesAreResolved = (myTypes, dependentTypes, getTypeConverters) => {
      myTypes.forEach((type) => typeDependencies[type] = dependentTypes);
      function onComplete(typeConverters2) {
        var myTypeConverters = getTypeConverters(typeConverters2);
        if (myTypeConverters.length !== myTypes.length) throwInternalError("Mismatched type converter count");
        for (var i = 0; i < myTypes.length; ++i) registerType(myTypes[i], myTypeConverters[i]);
      }
      var typeConverters = new Array(dependentTypes.length);
      var unregisteredTypes = [];
      var registered = 0;
      for (let [i, dt] of dependentTypes.entries()) if (registeredTypes[dt]) typeConverters[i] = registeredTypes[dt];
      else {
        unregisteredTypes.push(dt);
        (awaitingDependencies[dt] ??= []).push(() => {
          typeConverters[i] = registeredTypes[dt];
          ++registered;
          if (registered === unregisteredTypes.length) onComplete(typeConverters);
        });
      }
      if (0 === unregisteredTypes.length) onComplete(typeConverters);
    };
    var __embind_register_class = (typeID, pointerTypeID, constPointerTypeID, baseClassTypeID, getActualTypeSignature, getActualType, upcastSignature, upcast, downcastSignature, downcast, name, destructorSignature, rawDestructor) => {
      name = AsciiToString(name);
      getActualType = embind__requireFunction(getActualTypeSignature, getActualType);
      upcast &&= embind__requireFunction(upcastSignature, upcast);
      downcast &&= embind__requireFunction(downcastSignature, downcast);
      rawDestructor = embind__requireFunction(destructorSignature, rawDestructor);
      var legalFunctionName = makeLegalFunctionName(name);
      exposePublicSymbol(legalFunctionName, function() {
        throwUnboundTypeError(`Cannot construct ${name} due to unbound types`, [baseClassTypeID]);
      });
      whenDependentTypesAreResolved([typeID, pointerTypeID, constPointerTypeID], baseClassTypeID ? [baseClassTypeID] : [], (base) => {
        base = base[0];
        var baseClass;
        var basePrototype;
        if (baseClassTypeID) {
          baseClass = base.registeredClass;
          basePrototype = baseClass.instancePrototype;
        } else basePrototype = ClassHandle.prototype;
        var constructor = createNamedFunction(name, function(...args) {
          if (Object.getPrototypeOf(this) !== instancePrototype) throw new BindingError(`Use 'new' to construct ${name}`);
          if (void 0 === registeredClass.constructor_body) throw new BindingError(`${name} has no accessible constructor`);
          var body = registeredClass.constructor_body[args.length];
          if (void 0 === body) throw new BindingError(`Tried to invoke ctor of ${name} with invalid number of parameters (${args.length}) - expected (${Object.keys(registeredClass.constructor_body).toString()}) parameters instead!`);
          return body.apply(this, args);
        });
        var instancePrototype = Object.create(basePrototype, { constructor: { value: constructor } });
        constructor.prototype = instancePrototype;
        var registeredClass = new RegisteredClass(name, constructor, instancePrototype, rawDestructor, baseClass, getActualType, upcast, downcast);
        if (registeredClass.baseClass) {
          registeredClass.baseClass.__derivedClasses ??= [];
          registeredClass.baseClass.__derivedClasses.push(registeredClass);
        }
        var referenceConverter = new RegisteredPointer(name, registeredClass, true, false, false);
        var pointerConverter = new RegisteredPointer(name + "*", registeredClass, false, false, false);
        var constPointerConverter = new RegisteredPointer(name + " const*", registeredClass, false, true, false);
        registeredPointers[typeID] = { pointerType: pointerConverter, constPointerType: constPointerConverter };
        replacePublicSymbol(legalFunctionName, constructor);
        return [referenceConverter, pointerConverter, constPointerConverter];
      });
    };
    __embind_register_class.sig = "vppppppppppppp";
    function argsUseStackAlloc(argTypes) {
      for (var i = 1; i < argTypes.length; ++i) if (argTypes[i] !== null && argTypes[i].argStackAlloc) return true;
      return false;
    }
    var runDestructors = (destructors) => {
      while (destructors.length) {
        var ptr = destructors.pop();
        var del = destructors.pop();
        del(ptr);
      }
    };
    var invokerFunctions = { ftfn0: function(humanName, throwBindingError2, invoker, fn, runDestructors2, fromRetWire) {
      return function() {
        var rv = invoker(fn);
        var ret = fromRetWire(rv);
        return ret;
      };
    }, ftfn1: function(humanName, throwBindingError2, invoker, fn, runDestructors2, fromRetWire, toClassParamWire, toArg0Wire) {
      return function(arg0) {
        var arg0Wired = toArg0Wire(null, arg0);
        var rv = invoker(fn, arg0Wired);
        var ret = fromRetWire(rv);
        return ret;
      };
    }, ftfn2: function(humanName, throwBindingError2, invoker, fn, runDestructors2, fromRetWire, toClassParamWire, toArg0Wire, toArg1Wire) {
      return function(arg0, arg1) {
        var arg0Wired = toArg0Wire(null, arg0);
        var arg1Wired = toArg1Wire(null, arg1);
        var rv = invoker(fn, arg0Wired, arg1Wired);
        var ret = fromRetWire(rv);
        return ret;
      };
    }, ftfn3: function(humanName, throwBindingError2, invoker, fn, runDestructors2, fromRetWire, toClassParamWire, toArg0Wire, toArg1Wire, toArg2Wire) {
      return function(arg0, arg1, arg2) {
        var arg0Wired = toArg0Wire(null, arg0);
        var arg1Wired = toArg1Wire(null, arg1);
        var arg2Wired = toArg2Wire(null, arg2);
        var rv = invoker(fn, arg0Wired, arg1Wired, arg2Wired);
        var ret = fromRetWire(rv);
        return ret;
      };
    }, ftfn4: function(humanName, throwBindingError2, invoker, fn, runDestructors2, fromRetWire, toClassParamWire, toArg0Wire, toArg1Wire, toArg2Wire, toArg3Wire) {
      return function(arg0, arg1, arg2, arg3) {
        var arg0Wired = toArg0Wire(null, arg0);
        var arg1Wired = toArg1Wire(null, arg1);
        var arg2Wired = toArg2Wire(null, arg2);
        var arg3Wired = toArg3Wire(null, arg3);
        var rv = invoker(fn, arg0Wired, arg1Wired, arg2Wired, arg3Wired);
        var ret = fromRetWire(rv);
        return ret;
      };
    }, ftfn5: function(humanName, throwBindingError2, invoker, fn, runDestructors2, fromRetWire, toClassParamWire, toArg0Wire, toArg1Wire, toArg2Wire, toArg3Wire, toArg4Wire) {
      return function(arg0, arg1, arg2, arg3, arg4) {
        var arg0Wired = toArg0Wire(null, arg0);
        var arg1Wired = toArg1Wire(null, arg1);
        var arg2Wired = toArg2Wire(null, arg2);
        var arg3Wired = toArg3Wire(null, arg3);
        var arg4Wired = toArg4Wire(null, arg4);
        var rv = invoker(fn, arg0Wired, arg1Wired, arg2Wired, arg3Wired, arg4Wired);
        var ret = fromRetWire(rv);
        return ret;
      };
    }, ftfn6: function(humanName, throwBindingError2, invoker, fn, runDestructors2, fromRetWire, toClassParamWire, toArg0Wire, toArg1Wire, toArg2Wire, toArg3Wire, toArg4Wire, toArg5Wire) {
      return function(arg0, arg1, arg2, arg3, arg4, arg5) {
        var arg0Wired = toArg0Wire(null, arg0);
        var arg1Wired = toArg1Wire(null, arg1);
        var arg2Wired = toArg2Wire(null, arg2);
        var arg3Wired = toArg3Wire(null, arg3);
        var arg4Wired = toArg4Wire(null, arg4);
        var arg5Wired = toArg5Wire(null, arg5);
        var rv = invoker(fn, arg0Wired, arg1Wired, arg2Wired, arg3Wired, arg4Wired, arg5Wired);
        var ret = fromRetWire(rv);
        return ret;
      };
    }, tffn1: function(humanName, throwBindingError2, invoker, fn, runDestructors2, fromRetWire, toClassParamWire, toArg0Wire) {
      return function(arg0) {
        var thisWired = toClassParamWire(null, this);
        var arg0Wired = toArg0Wire(null, arg0);
        invoker(fn, thisWired, arg0Wired);
      };
    }, tffn2: function(humanName, throwBindingError2, invoker, fn, runDestructors2, fromRetWire, toClassParamWire, toArg0Wire, toArg1Wire) {
      return function(arg0, arg1) {
        var thisWired = toClassParamWire(null, this);
        var arg0Wired = toArg0Wire(null, arg0);
        var arg1Wired = toArg1Wire(null, arg1);
        invoker(fn, thisWired, arg0Wired, arg1Wired);
      };
    }, ttfn0: function(humanName, throwBindingError2, invoker, fn, runDestructors2, fromRetWire, toClassParamWire) {
      return function() {
        var thisWired = toClassParamWire(null, this);
        var rv = invoker(fn, thisWired);
        var ret = fromRetWire(rv);
        return ret;
      };
    }, ttfn1: function(humanName, throwBindingError2, invoker, fn, runDestructors2, fromRetWire, toClassParamWire, toArg0Wire) {
      return function(arg0) {
        var thisWired = toClassParamWire(null, this);
        var arg0Wired = toArg0Wire(null, arg0);
        var rv = invoker(fn, thisWired, arg0Wired);
        var ret = fromRetWire(rv);
        return ret;
      };
    }, ttfn2: function(humanName, throwBindingError2, invoker, fn, runDestructors2, fromRetWire, toClassParamWire, toArg0Wire, toArg1Wire) {
      return function(arg0, arg1) {
        var thisWired = toClassParamWire(null, this);
        var arg0Wired = toArg0Wire(null, arg0);
        var arg1Wired = toArg1Wire(null, arg1);
        var rv = invoker(fn, thisWired, arg0Wired, arg1Wired);
        var ret = fromRetWire(rv);
        return ret;
      };
    } };
    function usesDestructorStack(argTypes) {
      for (var i = 1; i < argTypes.length; ++i) if (argTypes[i]?.usesDestructor) return true;
      return false;
    }
    function craftInvokerFunction(humanName, argTypes, classType, cppInvokerFunc, cppTargetFunc, isAsync) {
      var argCount = argTypes.length;
      if (argCount < 2) throwBindingError("argTypes array size mismatch! Must at least get return value and receiver (this) types!");
      var isClassMethodFunc = argTypes[1] !== null && classType !== null;
      var needsDestructorStack = usesDestructorStack(argTypes);
      var argsNeedStack = argsUseStackAlloc(argTypes);
      var useStackFrame = argsNeedStack && !isAsync && !needsDestructorStack;
      if (argsNeedStack && !useStackFrame) needsDestructorStack = true;
      var returns = !argTypes[0].isVoid;
      var expectedArgCount = argCount - 2;
      var retType = argTypes[0];
      var instType = argTypes[1];
      var closureArgs = [humanName, throwBindingError, cppInvokerFunc, cppTargetFunc, runDestructors, retType.fromWireType.bind(retType), instType?.toWireType.bind(instType)];
      if (useStackFrame) closureArgs.push(stackSave, stackRestore);
      for (var i = 2; i < argCount; ++i) {
        var argType = argTypes[i];
        closureArgs.push(argType.toWireType.bind(argType));
      }
      var cleanupMode = useStackFrame ? "s" : needsDestructorStack ? "d" : "n";
      var signature = `${isClassMethodFunc ? "t" : "f"}${returns ? "t" : "f"}${isAsync ? "t" : "f"}${cleanupMode}${expectedArgCount}`;
      var invokerFactory = invokerFunctions[signature];
      if (!invokerFactory) abort("DYNAMIC_EXECUTION=0 was set, cannot eval");
      var invokerFn = invokerFactory(...closureArgs);
      return createNamedFunction(humanName, invokerFn);
    }
    var heap32VectorToArray = (count, firstElement) => {
      var array = [];
      for (var i = 0; i < count; i++) array.push(HEAPU32[firstElement + i * 4 >> 2]);
      return array;
    };
    var __embind_register_class_constructor = (classTypeID, argCount, rawArgTypesAddr, invokerSignature, invoker, rawConstructor) => {
      var argTypeIDs = heap32VectorToArray(argCount, rawArgTypesAddr);
      invoker = embind__requireFunction(invokerSignature, invoker);
      whenDependentTypesAreResolved([], [classTypeID], (classType) => {
        classType = classType[0];
        var humanName = `constructor ${classType.name}`;
        if (void 0 === classType.registeredClass.constructor_body) classType.registeredClass.constructor_body = [];
        if (void 0 !== classType.registeredClass.constructor_body[argCount - 1]) throw new BindingError(`Cannot register multiple constructors with identical number of parameters (${argCount - 1}) for class '${classType.name}'! Overload resolution is currently only performed using the parameter count, not actual type info!`);
        classType.registeredClass.constructor_body[argCount - 1] = () => {
          throwUnboundTypeError(`Cannot construct ${classType.name} due to unbound types`, argTypeIDs);
        };
        whenDependentTypesAreResolved([], argTypeIDs, (argTypes) => {
          argTypes.splice(1, 0, null);
          classType.registeredClass.constructor_body[argCount - 1] = craftInvokerFunction(humanName, argTypes, null, invoker, rawConstructor);
          return [];
        });
        return [];
      });
    };
    __embind_register_class_constructor.sig = "vpipppp";
    var getFunctionName = (signature) => {
      signature = signature.trim();
      const argsIndex = signature.indexOf("(");
      if (argsIndex === -1) return signature;
      return signature.slice(0, argsIndex);
    };
    var __embind_register_class_function = (classTypeID, methodName, argCount, rawArgTypesAddr, invokerSignature, rawInvoker, context, isPureVirtual, isAsync) => {
      var argTypeIDs = heap32VectorToArray(argCount, rawArgTypesAddr);
      methodName = AsciiToString(methodName);
      methodName = getFunctionName(methodName);
      rawInvoker = embind__requireFunction(invokerSignature, rawInvoker);
      whenDependentTypesAreResolved([], [classTypeID], (classType) => {
        classType = classType[0];
        var humanName = `${classType.name}.${methodName}`;
        if (methodName.startsWith("@@")) methodName = Symbol[methodName.substring(2)];
        if (isPureVirtual) classType.registeredClass.pureVirtualFunctions.push(methodName);
        function unboundTypesHandler() {
          throwUnboundTypeError(`Cannot call ${humanName} due to unbound types`, argTypeIDs);
        }
        var proto = classType.registeredClass.instancePrototype;
        var method = proto[methodName];
        if (void 0 === method || void 0 === method.overloadTable && method.className !== classType.name && method.argCount === argCount - 2) {
          unboundTypesHandler.argCount = argCount - 2;
          unboundTypesHandler.className = classType.name;
          proto[methodName] = unboundTypesHandler;
        } else {
          ensureOverloadTable(proto, methodName, humanName);
          proto[methodName].overloadTable[argCount - 2] = unboundTypesHandler;
        }
        whenDependentTypesAreResolved([], argTypeIDs, (argTypes) => {
          var memberFunction = craftInvokerFunction(humanName, argTypes, classType, rawInvoker, context, isAsync);
          if (void 0 === proto[methodName].overloadTable) {
            memberFunction.argCount = argCount - 2;
            proto[methodName] = memberFunction;
          } else proto[methodName].overloadTable[argCount - 2] = memberFunction;
          return [];
        });
        return [];
      });
    };
    __embind_register_class_function.sig = "vppippppiii";
    var validateThis = (this_, classType, humanName) => {
      if (!(this_ instanceof Object)) throwBindingError(`${humanName} with invalid "this": ${this_}`);
      if (!(this_ instanceof classType.registeredClass.constructor)) throwBindingError(`${humanName} incompatible with "this" of type ${this_.constructor.name}`);
      if (!this_.$$.ptr) throwBindingError(`cannot call emscripten binding method ${humanName} on deleted object`);
      return upcastPointer(this_.$$.ptr, this_.$$.ptrType.registeredClass, classType.registeredClass);
    };
    var __embind_register_class_property = (classTypeID, fieldName, getterReturnTypeID, getterSignature, getter, getterContext, setterArgumentTypeID, setterSignature, setter, setterContext) => {
      fieldName = AsciiToString(fieldName);
      getter = embind__requireFunction(getterSignature, getter);
      whenDependentTypesAreResolved([], [classTypeID], (classType) => {
        classType = classType[0];
        var humanName = `${classType.name}.${fieldName}`;
        var desc = { get() {
          throwUnboundTypeError(`Cannot access ${humanName} due to unbound types`, [getterReturnTypeID, setterArgumentTypeID]);
        }, enumerable: true, configurable: true };
        if (setter) desc.set = () => throwUnboundTypeError(`Cannot access ${humanName} due to unbound types`, [getterReturnTypeID, setterArgumentTypeID]);
        else desc.set = () => throwBindingError(humanName + " is a read-only property");
        Object.defineProperty(classType.registeredClass.instancePrototype, fieldName, desc);
        whenDependentTypesAreResolved([], setter ? [getterReturnTypeID, setterArgumentTypeID] : [getterReturnTypeID], (types) => {
          var getterReturnType = types[0];
          var desc2 = { get() {
            var ptr = validateThis(this, classType, humanName + " getter");
            return getterReturnType.fromWireType(getter(getterContext, ptr));
          }, enumerable: true };
          if (setter) {
            setter = embind__requireFunction(setterSignature, setter);
            var setterArgumentType = types[1];
            desc2.set = function(v) {
              var ptr = validateThis(this, classType, humanName + " setter");
              var destructors = [];
              setter(setterContext, ptr, setterArgumentType.toWireType(destructors, v));
              runDestructors(destructors);
            };
          }
          Object.defineProperty(classType.registeredClass.instancePrototype, fieldName, desc2);
          return [];
        });
        return [];
      });
    };
    __embind_register_class_property.sig = "vpppppppppp";
    var __embind_register_constant = (name, typeID, value) => {
      name = AsciiToString(name);
      whenDependentTypesAreResolved([], [typeID], (type) => {
        type = type[0];
        Module3[name] = type.fromWireType(value);
        return [];
      });
    };
    __embind_register_constant.sig = "vppd";
    var __emval_decref = (handle) => {
      if (handle > 9 && 0 === --emval_handles[handle + 1]) {
        emval_handles[handle];
        emval_handles[handle] = void 0;
        emval_freelist.push(handle);
      }
    };
    __emval_decref.sig = "vp";
    var EmValType = { name: "emscripten::val", fromWireType: (handle) => {
      var rv = Emval.toValue(handle);
      __emval_decref(handle);
      return rv;
    }, toWireType: (destructors, value) => Emval.toHandle(value), readValueFromPointer: readPointer };
    var __embind_register_emval = (typeID) => registerType(typeID, EmValType);
    __embind_register_emval.sig = "vp";
    var enumReadValueFromPointer = (name, width, signed) => {
      switch (width) {
        case 1:
          return signed ? function(pointer) {
            return this.fromWireType(HEAP8[pointer]);
          } : function(pointer) {
            return this.fromWireType(HEAPU8[pointer]);
          };
        case 2:
          return signed ? function(pointer) {
            return this.fromWireType(HEAP16[pointer >> 1]);
          } : function(pointer) {
            return this.fromWireType(HEAPU16[pointer >> 1]);
          };
        case 4:
          return signed ? function(pointer) {
            return this.fromWireType(HEAP32[pointer >> 2]);
          } : function(pointer) {
            return this.fromWireType(HEAPU32[pointer >> 2]);
          };
        default:
          throw new TypeError(`invalid integer width (${width}): ${name}`);
      }
    };
    function getEnumValueType(rawValueType) {
      return !rawValueType ? "object" : rawValueType === 1 ? "number" : "string";
    }
    var __embind_register_enum = (typeID, name, size, isSigned, rawValueType) => {
      name = AsciiToString(name);
      const valueType = getEnumValueType(rawValueType);
      switch (valueType) {
        case "object": {
          let ctor = function() {
          };
          ctor.values = {};
          registerType(typeID, { name, constructor: ctor, valueType, fromWireType: function(c) {
            return this.constructor.values[c];
          }, toWireType: (destructors, c) => c.value, readValueFromPointer: enumReadValueFromPointer(name, size, isSigned) });
          exposePublicSymbol(name, ctor);
          break;
        }
        case "number":
          var keysMap = {};
          registerType(typeID, { name, keysMap, valueType, fromWireType: (c) => c, toWireType: (destructors, c) => c, readValueFromPointer: enumReadValueFromPointer(name, size, isSigned) });
          exposePublicSymbol(name, keysMap);
          delete Module3[name].argCount;
          break;
        case "string":
          keysMap = {};
          registerType(typeID, { name, valuesMap: {}, reverseMap: {}, keysMap, valueType, fromWireType: function(c) {
            return this.reverseMap[c];
          }, toWireType: function(destructors, c) {
            return this.valuesMap[c];
          }, readValueFromPointer: enumReadValueFromPointer(name, size, isSigned) });
          exposePublicSymbol(name, keysMap);
          delete Module3[name].argCount;
          break;
      }
    };
    __embind_register_enum.sig = "vpppii";
    var requireRegisteredType = (typeID, humanName) => {
      var impl = registeredTypes[typeID];
      if (void 0 === impl) throwBindingError(`${humanName} has unknown type ${getTypeName(typeID)}`);
      return impl;
    };
    var __embind_register_enum_value = (enumTypeID, name, enumValue) => {
      var enumType = requireRegisteredType(enumTypeID, "enum");
      name = AsciiToString(name);
      switch (enumType.valueType) {
        case "object":
          var Enum = enumType.constructor;
          var Value = Object.create(enumType.constructor.prototype, { value: { value: enumValue }, constructor: { value: createNamedFunction(`${enumType.name}_${name}`, function() {
          }) } });
          Enum.values[enumValue] = Value;
          Enum[name] = Value;
          break;
        case "number":
          enumType.keysMap[name] = enumValue;
          break;
        case "string":
          enumType.valuesMap[name] = enumValue;
          enumType.reverseMap[enumValue] = name;
          enumType.keysMap[name] = name;
          break;
      }
    };
    __embind_register_enum_value.sig = "vppi";
    var floatReadValueFromPointer = (name, width) => {
      switch (width) {
        case 4:
          return function(pointer) {
            return this.fromWireType(HEAPF32[pointer >> 2]);
          };
        case 8:
          return function(pointer) {
            return this.fromWireType(HEAPF64[pointer >> 3]);
          };
        default:
          throw new TypeError(`invalid float width (${width}): ${name}`);
      }
    };
    var __embind_register_float = (typeID, name, size) => {
      name = AsciiToString(name);
      registerType(typeID, { name, fromWireType: (value) => value, toWireType: (destructors, value) => value, readValueFromPointer: floatReadValueFromPointer(name, size) });
    };
    __embind_register_float.sig = "vppp";
    var __embind_register_function = (name, argCount, rawArgTypesAddr, signature, rawInvoker, fn, isAsync) => {
      var argTypeIDs = heap32VectorToArray(argCount, rawArgTypesAddr);
      name = AsciiToString(name);
      name = getFunctionName(name);
      rawInvoker = embind__requireFunction(signature, rawInvoker);
      exposePublicSymbol(name, function() {
        throwUnboundTypeError(`Cannot call ${name} due to unbound types`, argTypeIDs);
      }, argCount - 1);
      whenDependentTypesAreResolved([], argTypeIDs, (argTypes) => {
        var invokerArgsArray = [argTypes[0], null].concat(argTypes.slice(1));
        replacePublicSymbol(name, craftInvokerFunction(name, invokerArgsArray, null, rawInvoker, fn, isAsync), argCount - 1);
        return [];
      });
    };
    __embind_register_function.sig = "vpippppii";
    var __embind_register_integer = (typeID, name, size, minRange, maxRange) => {
      name = AsciiToString(name);
      const isUnsignedType = minRange === 0;
      let fromWireType = (value) => value;
      if (isUnsignedType) {
        var bitshift = 32 - 8 * size;
        fromWireType = (value) => value << bitshift >>> bitshift;
        maxRange = fromWireType(maxRange);
      }
      registerType(typeID, { name, fromWireType, toWireType: (destructors, value) => value, readValueFromPointer: integerReadValueFromPointer(name, size, minRange !== 0) });
    };
    __embind_register_integer.sig = "vpppii";
    var installIndexedIterator = (proto, sizeMethodName, getMethodName) => {
      const makeIterator = (size, getValue) => {
        let index = 0;
        return { next() {
          if (index >= size) return { done: true };
          const current = index;
          index++;
          const value = getValue(current);
          return { value, done: false };
        }, [Symbol.iterator]() {
          return this;
        } };
      };
      if (!proto[Symbol.iterator]) proto[Symbol.iterator] = function() {
        const size = this[sizeMethodName]();
        return makeIterator(size, (i) => this[getMethodName](i));
      };
    };
    var __embind_register_iterable = (classTypeID, elementTypeID, sizeMethodName, getMethodName) => {
      sizeMethodName = AsciiToString(sizeMethodName);
      getMethodName = AsciiToString(getMethodName);
      whenDependentTypesAreResolved([], [classTypeID, elementTypeID], (types) => {
        const classType = types[0];
        installIndexedIterator(classType.registeredClass.instancePrototype, sizeMethodName, getMethodName);
        return [];
      });
    };
    __embind_register_iterable.sig = "vpppp";
    var __embind_register_memory_view = (typeID, dataTypeIndex, name) => {
      var typeMapping = [Int8Array, Uint8Array, Int16Array, Uint16Array, Int32Array, Uint32Array, Float32Array, Float64Array, Uint8ClampedArray, BigInt64Array, BigUint64Array];
      var TA = typeMapping[dataTypeIndex];
      function decodeMemoryView(handle) {
        var size = HEAPU32[handle >> 2];
        var data = HEAPU32[handle + 4 >> 2];
        return new TA(HEAP8.buffer, data, size);
      }
      name = AsciiToString(name);
      registerType(typeID, { name, fromWireType: decodeMemoryView, readValueFromPointer: decodeMemoryView }, { ignoreDuplicateRegistrations: true });
    };
    __embind_register_memory_view.sig = "vpip";
    var EmValOptionalType = Object.assign({ optional: true }, EmValType);
    var __embind_register_optional = (optionalTypeID) => {
      registerType(optionalTypeID, EmValOptionalType);
    };
    __embind_register_optional.sig = "vpp";
    var __embind_register_std_string = (typeID, name) => {
      name = AsciiToString(name);
      registerType(typeID, { name, fromWireType(value) {
        var length = HEAPU32[value >> 2];
        var payload = value + 4;
        var str;
        if (true) str = UTF8ToString(payload, length, true);
        else {
          str = "";
          for (var i = 0; i < length; ++i) str += String.fromCharCode(HEAPU8[payload + i]);
        }
        _free(value);
        return str;
      }, toWireType(destructors, value) {
        if (value instanceof ArrayBuffer) value = new Uint8Array(value);
        var length;
        var valueIsOfTypeString = typeof value === "string";
        if (!(valueIsOfTypeString || ArrayBuffer.isView(value) && value.BYTES_PER_ELEMENT == 1)) throwBindingError("Cannot pass non-string to std::string");
        if (true, valueIsOfTypeString) length = lengthBytesUTF8(value);
        else length = value.length;
        var base = _malloc(4 + length + 1);
        var ptr = base + 4;
        HEAPU32[base >> 2] = length;
        if (valueIsOfTypeString) if (true) stringToUTF8(value, ptr, length + 1);
        else for (var i = 0; i < length; ++i) {
          var charCode = value.charCodeAt(i);
          if (charCode > 255) {
            _free(base);
            throwBindingError("String has UTF-16 code units that do not fit in 8 bits");
          }
          HEAPU8[ptr + i] = charCode;
        }
        else HEAPU8.set(value, ptr);
        return base;
      }, readValueFromPointer: readPointer });
    };
    __embind_register_std_string.sig = "vpp";
    var UTF16Decoder = globalThis.TextDecoder ? new TextDecoder("utf-16le") : void 0;
    var UTF16ToString = (ptr, maxBytesToRead, ignoreNul) => {
      var idx = ptr >> 1;
      var endIdx = findStringEnd(HEAPU16, idx, maxBytesToRead / 2, ignoreNul);
      if (endIdx - idx > 16 && UTF16Decoder) return UTF16Decoder.decode(HEAPU16.subarray(idx, endIdx));
      var str = "";
      for (var i = idx; i < endIdx; ++i) {
        var codeUnit = HEAPU16[i];
        str += String.fromCharCode(codeUnit);
      }
      return str;
    };
    var UTF32ToString = (ptr, maxBytesToRead, ignoreNul) => {
      var str = "";
      var startIdx = ptr >> 2;
      for (var i = 0; !(i >= maxBytesToRead / 4); i++) {
        var utf32 = HEAPU32[startIdx + i];
        if (!utf32 && !ignoreNul) break;
        str += String.fromCodePoint(utf32);
      }
      return str;
    };
    var lengthBytesUTF16 = (str) => str.length * 2;
    var lengthBytesUTF32 = (str) => {
      var len = 0;
      for (var i = 0; i < str.length; ++i) {
        var codePoint = str.codePointAt(i);
        if (codePoint > 65535) i++;
        len += 4;
      }
      return len;
    };
    var stringToUTF16 = (str, outPtr, maxBytesToWrite = 2147483647) => {
      if (maxBytesToWrite < 2) return 0;
      maxBytesToWrite -= 2;
      var startPtr = outPtr;
      var numCharsToWrite = maxBytesToWrite < str.length * 2 ? maxBytesToWrite / 2 : str.length;
      for (var i = 0; i < numCharsToWrite; ++i) {
        var codeUnit = str.charCodeAt(i);
        HEAP16[outPtr >> 1] = codeUnit;
        outPtr += 2;
      }
      HEAP16[outPtr >> 1] = 0;
      return outPtr - startPtr;
    };
    var stringToUTF32 = (str, outPtr, maxBytesToWrite = 2147483647) => {
      if (maxBytesToWrite < 4) return 0;
      var startPtr = outPtr;
      var endPtr = startPtr + maxBytesToWrite - 4;
      for (var i = 0; i < str.length; ++i) {
        var codePoint = str.codePointAt(i);
        if (codePoint > 65535) i++;
        HEAP32[outPtr >> 2] = codePoint;
        outPtr += 4;
        if (outPtr + 4 > endPtr) break;
      }
      HEAP32[outPtr >> 2] = 0;
      return outPtr - startPtr;
    };
    var __embind_register_std_wstring = (typeID, charSize, name) => {
      name = AsciiToString(name);
      var decodeString, encodeString, lengthBytesUTF;
      if (charSize === 2) {
        decodeString = UTF16ToString;
        encodeString = stringToUTF16;
        lengthBytesUTF = lengthBytesUTF16;
      } else {
        decodeString = UTF32ToString;
        encodeString = stringToUTF32;
        lengthBytesUTF = lengthBytesUTF32;
      }
      registerType(typeID, { name, fromWireType: (value) => {
        var length = HEAPU32[value >> 2];
        var str = decodeString(value + 4, length * charSize, true);
        _free(value);
        return str;
      }, toWireType: (destructors, value) => {
        if (!(typeof value === "string")) throwBindingError(`Cannot pass non-string to C++ string type ${name}`);
        var length = lengthBytesUTF(value);
        var ptr = _malloc(4 + length + charSize);
        HEAPU32[ptr >> 2] = length / charSize;
        encodeString(value, ptr + 4, length + charSize);
        return ptr;
      }, readValueFromPointer: readPointer });
    };
    __embind_register_std_wstring.sig = "vppp";
    var __embind_register_void = (typeID, name) => {
      name = AsciiToString(name);
      registerType(typeID, { isVoid: true, name, fromWireType: () => {
      }, toWireType: () => {
      } });
    };
    __embind_register_void.sig = "vpp";
    var __emval_array_to_memory_view = (dst, src) => {
      dst = Emval.toValue(dst);
      src = Emval.toValue(src);
      dst.set(src);
    };
    __emval_array_to_memory_view.sig = "vpp";
    var emval_methodCallers = [];
    var emval_addMethodCaller = (caller) => {
      var id = emval_methodCallers.length;
      emval_methodCallers.push(caller);
      return id;
    };
    var emval_returnValue = (toReturnWire, destructorsRef, handle) => {
      var destructors = [];
      var result = toReturnWire(destructors, handle);
      if (destructors.length) HEAPU32[destructorsRef >> 2] = Emval.toHandle(destructors);
      return result;
    };
    var emval_invokerFunctions = { "3t1": (toReturnWire, argFromPtr0) => (handle, methodName, destructorsRef, args) => emval_returnValue(toReturnWire, destructorsRef, argFromPtr0(args)) };
    var emval_lookupTypes = (argCount, argTypes) => {
      var a = new Array(argCount);
      for (var i = 0; i < argCount; ++i) a[i] = requireRegisteredType(HEAPU32[argTypes + i * 4 >> 2], `parameter ${i}`);
      return a;
    };
    var __emval_create_invoker = (argCount, argTypesPtr, kind) => {
      var [retType, ...argTypes] = emval_lookupTypes(argCount, argTypesPtr);
      var argFromPtr = argTypes.map((type) => type.readValueFromPointer.bind(type));
      argCount--;
      var signature = `${kind}${retType.isVoid ? "f" : "t"}${argCount}`;
      var invokerFactory = emval_invokerFunctions[signature];
      if (!invokerFactory) abort("DYNAMIC_EXECUTION=0 was set, cannot eval");
      var closureArgs = retType.isVoid ? argFromPtr : [retType.toWireType.bind(retType), ...argFromPtr];
      var invokerFunction = invokerFactory(...closureArgs);
      var functionName = `methodCaller<(${argTypes.map((t) => t.name)}) => ${retType.name}>`;
      return emval_addMethodCaller(createNamedFunction(functionName, invokerFunction));
    };
    __emval_create_invoker.sig = "pipi";
    var __emval_equals = (first, second) => {
      first = Emval.toValue(first);
      second = Emval.toValue(second);
      return first == second;
    };
    __emval_equals.sig = "ipp";
    var __emval_get_property = (handle, key) => {
      handle = Emval.toValue(handle);
      key = Emval.toValue(key);
      return Emval.toHandle(handle[key]);
    };
    __emval_get_property.sig = "ppp";
    var __emval_incref = (handle) => {
      if (handle > 9) emval_handles[handle + 1] += 1;
    };
    __emval_incref.sig = "vp";
    var __emval_invoke = (caller, handle, methodName, destructorsRef, args) => emval_methodCallers[caller](handle, methodName, destructorsRef, args);
    __emval_invoke.sig = "dppppp";
    var __emval_invoke_i64 = (a1, a2, a3, a4, a5) => __emval_invoke(a1, a2, a3, a4, a5);
    __emval_invoke_i64.sig = "jppppp";
    var __emval_new_array = () => Emval.toHandle([]);
    __emval_new_array.sig = "p";
    var __emval_new_array_from_memory_view = (view) => {
      view = Emval.toValue(view);
      var a = new Array(view.length);
      for (var i = 0; i < view.length; i++) a[i] = view[i];
      return Emval.toHandle(a);
    };
    __emval_new_array_from_memory_view.sig = "pp";
    var emval_symbols = {};
    var getStringOrSymbol = (address) => {
      var symbol = emval_symbols[address];
      if (symbol === void 0) return AsciiToString(address);
      return symbol;
    };
    var __emval_new_cstring = (v) => Emval.toHandle(getStringOrSymbol(v));
    __emval_new_cstring.sig = "pp";
    var __emval_new_object = () => Emval.toHandle({});
    __emval_new_object.sig = "p";
    var __emval_new_u8string = (v) => Emval.toHandle(UTF8ToString(v));
    __emval_new_u8string.sig = "pp";
    var __emval_run_destructors = (handle) => {
      var destructors = Emval.toValue(handle);
      runDestructors(destructors);
      __emval_decref(handle);
    };
    __emval_run_destructors.sig = "vp";
    var __emval_set_property = (handle, key, value) => {
      handle = Emval.toValue(handle);
      key = Emval.toValue(key);
      value = Emval.toValue(value);
      handle[key] = value;
    };
    __emval_set_property.sig = "vppp";
    function __gmtime_js(time, tmPtr) {
      time = bigintToI53Checked(time);
      var date = new Date(time * 1e3);
      if (isNaN(date.getTime())) return 1;
      HEAP32[tmPtr >> 2] = date.getUTCSeconds();
      HEAP32[tmPtr + 4 >> 2] = date.getUTCMinutes();
      HEAP32[tmPtr + 8 >> 2] = date.getUTCHours();
      HEAP32[tmPtr + 12 >> 2] = date.getUTCDate();
      HEAP32[tmPtr + 16 >> 2] = date.getUTCMonth();
      HEAP32[tmPtr + 20 >> 2] = date.getUTCFullYear() - 1900;
      HEAP32[tmPtr + 24 >> 2] = date.getUTCDay();
      var start = Date.UTC(date.getUTCFullYear(), 0, 1, 0, 0, 0, 0);
      var yday = (date.getTime() - start) / 864e5 | 0;
      HEAP32[tmPtr + 28 >> 2] = yday;
      return 0;
    }
    __gmtime_js.sig = "ijp";
    var MONTH_DAYS_LEAP_CUMULATIVE = [0, 31, 60, 91, 121, 152, 182, 213, 244, 274, 305, 335];
    var MONTH_DAYS_REGULAR_CUMULATIVE = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
    var isLeapYear = (year) => year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
    var ydayFromDate = (date) => {
      var leap = isLeapYear(date.getFullYear());
      var monthDaysCumulative = leap ? MONTH_DAYS_LEAP_CUMULATIVE : MONTH_DAYS_REGULAR_CUMULATIVE;
      var yday = monthDaysCumulative[date.getMonth()] + date.getDate() - 1;
      return yday;
    };
    function __localtime_js(time, tmPtr) {
      time = bigintToI53Checked(time);
      var date = new Date(time * 1e3);
      if (isNaN(date.getTime())) return 1;
      HEAP32[tmPtr >> 2] = date.getSeconds();
      HEAP32[tmPtr + 4 >> 2] = date.getMinutes();
      HEAP32[tmPtr + 8 >> 2] = date.getHours();
      HEAP32[tmPtr + 12 >> 2] = date.getDate();
      HEAP32[tmPtr + 16 >> 2] = date.getMonth();
      HEAP32[tmPtr + 20 >> 2] = date.getFullYear() - 1900;
      HEAP32[tmPtr + 24 >> 2] = date.getDay();
      var yday = ydayFromDate(date) | 0;
      HEAP32[tmPtr + 28 >> 2] = yday;
      HEAP32[tmPtr + 36 >> 2] = -date.getTimezoneOffset() * 60;
      var start = new Date(date.getFullYear(), 0, 1);
      var summerOffset = new Date(date.getFullYear(), 6, 1).getTimezoneOffset();
      var winterOffset = start.getTimezoneOffset();
      var dst = (summerOffset != winterOffset && date.getTimezoneOffset() == Math.min(winterOffset, summerOffset)) | 0;
      HEAP32[tmPtr + 32 >> 2] = dst;
      return 0;
    }
    __localtime_js.sig = "ijp";
    function __mktime_js(tmPtr) {
      var ret = (() => {
        var date = new Date(HEAP32[tmPtr + 20 >> 2] + 1900, HEAP32[tmPtr + 16 >> 2], HEAP32[tmPtr + 12 >> 2], HEAP32[tmPtr + 8 >> 2], HEAP32[tmPtr + 4 >> 2], HEAP32[tmPtr >> 2], 0);
        if (isNaN(date.getTime())) return -1;
        var dst = HEAP32[tmPtr + 32 >> 2];
        var guessedOffset = date.getTimezoneOffset();
        var start = new Date(date.getFullYear(), 0, 1);
        var summerOffset = new Date(date.getFullYear(), 6, 1).getTimezoneOffset();
        var winterOffset = start.getTimezoneOffset();
        var dstOffset = Math.min(winterOffset, summerOffset);
        if (dst < 0) dst = Number(summerOffset != winterOffset && dstOffset == guessedOffset);
        else if (dst > 0 != (dstOffset == guessedOffset)) {
          var nonDstOffset = Math.max(winterOffset, summerOffset);
          var trueOffset = dst > 0 ? dstOffset : nonDstOffset;
          date.setTime(date.getTime() + 6e4 * (trueOffset - guessedOffset));
          if (isNaN(date.getTime())) return -1;
        }
        HEAP32[tmPtr + 32 >> 2] = dst;
        HEAP32[tmPtr + 24 >> 2] = date.getDay();
        var yday = ydayFromDate(date) | 0;
        HEAP32[tmPtr + 28 >> 2] = yday;
        HEAP32[tmPtr >> 2] = date.getSeconds();
        HEAP32[tmPtr + 4 >> 2] = date.getMinutes();
        HEAP32[tmPtr + 8 >> 2] = date.getHours();
        HEAP32[tmPtr + 12 >> 2] = date.getDate();
        HEAP32[tmPtr + 16 >> 2] = date.getMonth();
        HEAP32[tmPtr + 20 >> 2] = date.getYear();
        return date.getTime() / 1e3;
      })();
      return BigInt(ret);
    }
    __mktime_js.sig = "jp";
    var __tzset_js = (timezone, daylight, std_name, dst_name) => {
      var currentYear = (/* @__PURE__ */ new Date()).getFullYear();
      var winter = new Date(currentYear, 0, 1);
      var summer = new Date(currentYear, 6, 1);
      var winterOffset = winter.getTimezoneOffset();
      var summerOffset = summer.getTimezoneOffset();
      var stdTimezoneOffset = Math.max(winterOffset, summerOffset);
      HEAPU32[timezone >> 2] = stdTimezoneOffset * 60;
      HEAP32[daylight >> 2] = Number(winterOffset != summerOffset);
      var extractZone = (timezoneOffset) => {
        var sign = timezoneOffset >= 0 ? "-" : "+";
        var absOffset = Math.abs(timezoneOffset);
        var hours = String(Math.floor(absOffset / 60)).padStart(2, "0");
        var minutes = String(absOffset % 60).padStart(2, "0");
        return `UTC${sign}${hours}${minutes}`;
      };
      var winterName = extractZone(winterOffset);
      var summerName = extractZone(summerOffset);
      if (summerOffset < winterOffset) {
        stringToUTF8(winterName, std_name, 17);
        stringToUTF8(summerName, dst_name, 17);
      } else {
        stringToUTF8(winterName, dst_name, 17);
        stringToUTF8(summerName, std_name, 17);
      }
    };
    __tzset_js.sig = "vpppp";
    var checkWasiClock = (clock_id) => clock_id >= 0 && clock_id <= 3;
    var _emscripten_date_now = () => Date.now();
    _emscripten_date_now.sig = "d";
    var _emscripten_get_now = () => performance.now();
    _emscripten_get_now.sig = "d";
    function _clock_time_get(clk_id, ignored_precision, ptime) {
      ignored_precision = bigintToI53Checked(ignored_precision);
      if (!checkWasiClock(clk_id)) return 28;
      var now;
      if (clk_id === 0) now = _emscripten_date_now();
      else if (1) now = _emscripten_get_now();
      else return 52;
      var nsec = Math.round(now * 1e6);
      HEAP64[ptime >> 3] = BigInt(nsec);
      return 0;
    }
    _clock_time_get.sig = "iijp";
    var getHeapMax = () => 2147483648;
    var _emscripten_get_heap_max = () => getHeapMax();
    _emscripten_get_heap_max.sig = "p";
    var growMemory = (size) => {
      var oldHeapSize = wasmMemory.buffer.byteLength;
      var pages = (size - oldHeapSize + 65535) / 65536 | 0;
      try {
        wasmMemory.grow(pages);
        updateMemoryViews();
        return 1;
      } catch (e) {
      }
    };
    var _emscripten_resize_heap = (requestedSize) => {
      var oldSize = HEAPU8.length;
      requestedSize >>>= 0;
      var maxHeapSize = getHeapMax();
      if (requestedSize > maxHeapSize) return false;
      for (var cutDown = 1; cutDown <= 4; cutDown *= 2) {
        var overGrownHeapSize = oldSize * (1 + 0.2 / cutDown);
        overGrownHeapSize = Math.min(overGrownHeapSize, requestedSize + 100663296);
        var newSize = Math.min(maxHeapSize, alignMemory(Math.max(requestedSize, overGrownHeapSize), 65536));
        var replacement = growMemory(newSize);
        if (replacement) return true;
      }
      return false;
    };
    _emscripten_resize_heap.sig = "ip";
    var ENV = {};
    var getExecutableName = () => thisProgram;
    var getEnvStrings = () => {
      if (!getEnvStrings.strings) {
        var lang = (globalThis.navigator?.language ?? "C").replace("-", "_") + ".UTF-8";
        var env = { USER: "web_user", LOGNAME: "web_user", PATH: "/", PWD: "/", HOME: "/home/u", LANG: lang, _: getExecutableName() };
        for (var x in ENV) if (ENV[x] === void 0) delete env[x];
        else env[x] = ENV[x];
        var strings = [];
        for (var x in env) strings.push(`${x}=${env[x]}`);
        getEnvStrings.strings = strings;
      }
      return getEnvStrings.strings;
    };
    var _environ_get = (__environ, environ_buf) => {
      var bufSize = 0;
      var envp = 0;
      for (var string of getEnvStrings()) {
        var ptr = environ_buf + bufSize;
        HEAPU32[__environ + envp >> 2] = ptr;
        bufSize += stringToUTF8(string, ptr, 1 / 0) + 1;
        envp += 4;
      }
      return 0;
    };
    _environ_get.sig = "ipp";
    var _environ_sizes_get = (penviron_count, penviron_buf_size) => {
      var strings = getEnvStrings();
      HEAPU32[penviron_count >> 2] = strings.length;
      var bufSize = 0;
      for (var string of strings) bufSize += lengthBytesUTF8(string) + 1;
      HEAPU32[penviron_buf_size >> 2] = bufSize;
      return 0;
    };
    _environ_sizes_get.sig = "ipp";
    var keepRuntimeAlive = () => noExitRuntime || 0 > 0;
    var _proc_exit = (code) => {
      EXITSTATUS = code;
      if (!keepRuntimeAlive()) {
        Module3["onExit"]?.(code);
        ABORT = true;
      }
      quit_(0, new ExitStatus(code));
    };
    _proc_exit.sig = "vi";
    var exitJS = (status) => {
      EXITSTATUS = status;
      _proc_exit(status);
    };
    function _fd_close(fd) {
      try {
        var stream = SYSCALLS.getStreamFromFD(fd);
        FS2.close(stream);
        return 0;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return e.errno;
      }
    }
    _fd_close.sig = "ii";
    var doReadv = (stream, iov, iovcnt, offset) => {
      var ret = 0;
      for (var i = 0; i < iovcnt; i++) {
        var ptr = HEAPU32[iov >> 2];
        var len = HEAPU32[iov + 4 >> 2];
        iov += 8;
        try {
          var curr = FS2.read(stream, HEAP8, ptr, len, offset);
        } catch (e) {
          if (ret > 0 && e instanceof FS2.ErrnoError && (e.errno == 6 || e.errno == 6)) break;
          throw e;
        }
        if (curr < 0) return -1;
        ret += curr;
        if (curr < len) break;
        if (typeof offset !== "undefined") offset += curr;
      }
      return ret;
    };
    function _fd_pread(fd, iov, iovcnt, offset, pnum) {
      offset = bigintToI53Checked(offset);
      try {
        if (isNaN(offset)) return 22;
        var stream = SYSCALLS.getStreamFromFD(fd);
        var num = doReadv(stream, iov, iovcnt, offset);
        HEAPU32[pnum >> 2] = num;
        return 0;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return e.errno;
      }
    }
    _fd_pread.sig = "iippjp";
    var doWritev = (stream, iov, iovcnt, offset) => {
      if (iovcnt == 1) return FS2.write(stream, HEAP8, HEAPU32[iov >> 2], HEAPU32[iov + 4 >> 2], offset);
      var total = 0;
      for (var i = 0, p = iov; i < iovcnt; i++, p += 8) total += HEAPU32[p + 4 >> 2];
      var view = new Uint8Array(total);
      var voff = 0;
      for (i = 0; i < iovcnt; i++, iov += 8) {
        var ptr = HEAPU32[iov >> 2];
        var len = HEAPU32[iov + 4 >> 2];
        view.set(HEAPU8.subarray(ptr, ptr + len), voff);
        voff += len;
      }
      return FS2.write(stream, view, 0, total, offset);
    };
    function _fd_pwrite(fd, iov, iovcnt, offset, pnum) {
      offset = bigintToI53Checked(offset);
      try {
        if (isNaN(offset)) return 22;
        var stream = SYSCALLS.getStreamFromFD(fd);
        var num = doWritev(stream, iov, iovcnt, offset);
        HEAPU32[pnum >> 2] = num;
        return 0;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return e.errno;
      }
    }
    _fd_pwrite.sig = "iippjp";
    function _fd_read(fd, iov, iovcnt, pnum) {
      try {
        var stream = SYSCALLS.getStreamFromFD(fd);
        var num = doReadv(stream, iov, iovcnt);
        HEAPU32[pnum >> 2] = num;
        return 0;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return e.errno;
      }
    }
    _fd_read.sig = "iippp";
    function _fd_seek(fd, offset, whence, newOffset) {
      offset = bigintToI53Checked(offset);
      try {
        if (isNaN(offset)) return 22;
        var stream = SYSCALLS.getStreamFromFD(fd);
        FS2.llseek(stream, offset, whence);
        HEAP64[newOffset >> 3] = BigInt(stream.position);
        if (stream.getdents && !offset && whence === 0) stream.getdents = null;
        return 0;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return e.errno;
      }
    }
    _fd_seek.sig = "iijip";
    function _fd_write(fd, iov, iovcnt, pnum) {
      try {
        var stream = SYSCALLS.getStreamFromFD(fd);
        var num = doWritev(stream, iov, iovcnt);
        HEAPU32[pnum >> 2] = num;
        return 0;
      } catch (e) {
        if (typeof FS2 === "undefined" || !(e.name === "ErrnoError")) throw e;
        return e.errno;
      }
    }
    _fd_write.sig = "iippp";
    var handleException = (e) => {
      if (e instanceof ExitStatus || e == "unwind") return EXITSTATUS;
      quit_(0, e);
    };
    var getCFunc = (ident) => {
      var func = Module3["_" + ident];
      return func;
    };
    var writeArrayToMemory = (array, buffer) => {
      HEAP8.set(array, buffer);
    };
    var ccall = (ident, returnType, argTypes, args) => {
      var toC = { string: (str) => {
        var ret2 = 0;
        if (str !== null && str !== void 0 && str !== 0) ret2 = stringToUTF8OnStack(str);
        return ret2;
      }, array: (arr) => {
        var ret2 = stackAlloc(arr.length);
        writeArrayToMemory(arr, ret2);
        return ret2;
      } };
      function convertReturnValue(ret2) {
        if (returnType === "string") return UTF8ToString(ret2);
        if (returnType === "boolean") return Boolean(ret2);
        return ret2;
      }
      var func = getCFunc(ident);
      var cArgs = [];
      var stack = 0;
      if (args) for (var i = 0; i < args.length; i++) {
        var converter = toC[argTypes[i]];
        if (converter) {
          if (!stack) stack = stackSave();
          cArgs[i] = converter(args[i]);
        } else cArgs[i] = args[i];
      }
      var ret = func(...cArgs);
      ret = (function(ret2) {
        if (stack) stackRestore(stack);
        return convertReturnValue(ret2);
      })(ret);
      return ret;
    };
    var syscallGetVarargP = syscallGetVarargI;
    var _exit = exitJS;
    _exit.sig = "vi";
    var _getTempRet0 = () => __emscripten_tempret_get();
    FS2.createPreloadedFile = (parent, name, url, canRead, canWrite, onload, onerror, dontCreateFile, canOwn, preFinish) => {
      FS_preloadFile(parent, name, url, canRead, canWrite, dontCreateFile, canOwn, preFinish).then(onload).catch(onerror);
    };
    FS2.preloadFile = FS_preloadFile;
    FS2.staticInit();
    (() => {
      var wasmPlugin = { canHandle: (name) => !Module3["noWasmDecoding"] && name.endsWith(".so"), handle: async (byteArray, name) => {
        try {
          var exports = await loadWebAssemblyModule(byteArray, { loadAsync: true, nodelete: true }, name, {});
        } catch (error) {
          throw new Error(`failed to instantiate wasm: ${name}: ${error}`);
        }
        preloadedWasm[name] = exports;
        return byteArray;
      } };
      preloadPlugins.push(wasmPlugin);
    })();
    (() => {
      let proto = ClassHandle.prototype;
      Object.assign(proto, { isAliasOf(other) {
        if (!(this instanceof ClassHandle)) return false;
        if (!(other instanceof ClassHandle)) return false;
        var leftClass = this.$$.ptrType.registeredClass;
        var left = this.$$.ptr;
        other.$$ = other.$$;
        var rightClass = other.$$.ptrType.registeredClass;
        var right = other.$$.ptr;
        while (leftClass.baseClass) {
          left = leftClass.upcast(left);
          leftClass = leftClass.baseClass;
        }
        while (rightClass.baseClass) {
          right = rightClass.upcast(right);
          rightClass = rightClass.baseClass;
        }
        return leftClass === rightClass && left === right;
      }, clone() {
        if (!this.$$.ptr) throwInstanceAlreadyDeleted(this);
        if (this.$$.preservePointerOnDelete) {
          this.$$.count.value += 1;
          return this;
        } else {
          var clone = attachFinalizer(Object.create(Object.getPrototypeOf(this), { $$: { value: shallowCopyInternalPointer(this.$$) } }));
          clone.$$.count.value += 1;
          clone.$$.deleteScheduled = false;
          return clone;
        }
      }, delete() {
        if (!this.$$.ptr) throwInstanceAlreadyDeleted(this);
        if (this.$$.deleteScheduled && !this.$$.preservePointerOnDelete) throwBindingError("Object already scheduled for deletion");
        detachFinalizer(this);
        releaseClassHandle(this.$$);
        if (!this.$$.preservePointerOnDelete) {
          this.$$.smartPtr = void 0;
          this.$$.ptr = void 0;
        }
      }, isDeleted() {
        return !this.$$.ptr;
      }, deleteLater() {
        if (!this.$$.ptr) throwInstanceAlreadyDeleted(this);
        if (this.$$.deleteScheduled && !this.$$.preservePointerOnDelete) throwBindingError("Object already scheduled for deletion");
        deletionQueue.push(this);
        if (deletionQueue.length === 1 && void 0) (void 0)(flushPendingDeletes);
        this.$$.deleteScheduled = true;
        return this;
      } });
      const symbolDispose = Symbol.dispose;
      if (symbolDispose) proto[symbolDispose] = proto["delete"];
    })();
    (() => {
      Object.assign(RegisteredPointer.prototype, { getPointee(ptr) {
        if (this.rawGetPointee) ptr = this.rawGetPointee(ptr);
        return ptr;
      }, destructor(ptr) {
        this.rawDestructor?.(ptr);
      }, readValueFromPointer: readPointer, fromWireType: RegisteredPointer_fromWireType });
    })();
    if (Module3["noExitRuntime"]) noExitRuntime = Module3["noExitRuntime"];
    if (Module3["print"]) out = Module3["print"];
    if (Module3["printErr"]) err = Module3["printErr"];
    if (Module3["dynamicLibraries"]) dynamicLibraries = Module3["dynamicLibraries"];
    if (Module3["arguments"]) programArgs = Module3["arguments"];
    if (Module3["thisProgram"]) thisProgram = Module3["thisProgram"];
    var preInit = Module3["preInit"];
    if (preInit) {
      if (typeof preInit === "function") Module3["preInit"] = preInit = [preInit];
      while (preInit.length > 0) preInit.shift()();
    }
    Module3["addRunDependency"] = addRunDependency;
    Module3["removeRunDependency"] = removeRunDependency;
    Module3["ccall"] = ccall;
    Module3["cwrap"] = (ident, returnType, argTypes, opts) => {
      var numericArgs = !argTypes || argTypes.every((type) => type === "number" || type === "boolean");
      var numericRet = returnType !== "string";
      if (numericRet && numericArgs && !opts) return getCFunc(ident);
      return (...args) => ccall(ident, returnType, argTypes, args);
    };
    Module3["UTF8ToString"] = UTF8ToString;
    Module3["AsciiToString"] = AsciiToString;
    Module3["FS_preloadFile"] = FS_preloadFile;
    Module3["FS_unlink"] = (...args) => FS2.unlink(...args);
    Module3["FS_createPath"] = (...args) => FS2.createPath(...args);
    Module3["FS_createDevice"] = (...args) => FS2.createDevice(...args);
    Module3["FS"] = FS2;
    Module3["FS_createDataFile"] = FS_createDataFile;
    Module3["FS_createLazyFile"] = (...args) => FS2.createLazyFile(...args);
    Module3["MEMFS"] = MEMFS;
    Module3["IDBFS"] = IDBFS;
    Module3["WORKERFS"] = WORKERFS;
    Module3["_getTempRet0"] = _getTempRet0;
    function throw_error(string_error) {
      throw new Error(UTF8ToString(string_error));
    }
    throw_error.sig = "vi";
    var ___getTypeName, _malloc, _free, _calloc, ___dl_seterr, __emscripten_find_dylib, _emscripten_get_sbrk_ptr, _setThrew, __emscripten_tempret_get, __emscripten_stack_restore, __emscripten_stack_alloc, _emscripten_stack_get_current, ___heap_base, wasmTable, wasmMemory;
    function assignWasmExports(wasmExports2) {
      ___getTypeName = wasmExports2["__getTypeName"];
      Module3["_H5open"] = wasmExports2["H5open"];
      Module3["_H5Fcreate"] = wasmExports2["H5Fcreate"];
      Module3["_H5Fopen"] = wasmExports2["H5Fopen"];
      Module3["_H5Fclose"] = wasmExports2["H5Fclose"];
      _malloc = Module3["_malloc"] = wasmExports2["malloc"];
      _free = Module3["_free"] = wasmExports2["free"];
      Module3["_H5Tget_class"] = wasmExports2["H5Tget_class"];
      Module3["_H5Tget_size"] = wasmExports2["H5Tget_size"];
      Module3["_H5Tget_order"] = wasmExports2["H5Tget_order"];
      Module3["_H5free_memory"] = wasmExports2["H5free_memory"];
      Module3["_H5Sget_simple_extent_dims"] = wasmExports2["H5Sget_simple_extent_dims"];
      Module3["_H5Pget_chunk"] = wasmExports2["H5Pget_chunk"];
      Module3["_strdup"] = wasmExports2["strdup"];
      Module3["_strlen"] = wasmExports2["strlen"];
      _calloc = Module3["_calloc"] = wasmExports2["calloc"];
      Module3["_realloc"] = wasmExports2["realloc"];
      Module3["_H5Tget_native_type"] = wasmExports2["H5Tget_native_type"];
      Module3["_strcmp"] = wasmExports2["strcmp"];
      Module3["_snprintf"] = wasmExports2["snprintf"];
      Module3["_H5Epush2"] = wasmExports2["H5Epush2"];
      Module3["_iprintf"] = wasmExports2["iprintf"];
      Module3["_getenv"] = wasmExports2["getenv"];
      Module3["_siprintf"] = wasmExports2["siprintf"];
      Module3["_H5allocate_memory"] = wasmExports2["H5allocate_memory"];
      Module3["_clock_gettime"] = wasmExports2["clock_gettime"];
      Module3["_log10"] = wasmExports2["log10"];
      Module3["_strcpy"] = wasmExports2["strcpy"];
      Module3["_H5Pexist"] = wasmExports2["H5Pexist"];
      Module3["_H5Pfill_value_defined"] = wasmExports2["H5Pfill_value_defined"];
      Module3["_H5Pmodify_filter"] = wasmExports2["H5Pmodify_filter"];
      Module3["_H5Pget_filter_by_id2"] = wasmExports2["H5Pget_filter_by_id2"];
      Module3["_H5Sis_simple"] = wasmExports2["H5Sis_simple"];
      Module3["_sscanf"] = wasmExports2["sscanf"];
      Module3["_memset"] = wasmExports2["memset"];
      ___dl_seterr = wasmExports2["__dl_seterr"];
      __emscripten_find_dylib = wasmExports2["_emscripten_find_dylib"];
      Module3["_memcpy"] = wasmExports2["memcpy"];
      Module3["_memmove"] = wasmExports2["memmove"];
      Module3["_frexp"] = wasmExports2["frexp"];
      Module3["_frexpf"] = wasmExports2["frexpf"];
      Module3["_htonl"] = wasmExports2["htonl"];
      Module3["_htons"] = wasmExports2["htons"];
      Module3["_ldexpf"] = wasmExports2["ldexpf"];
      Module3["_pthread_mutex_init"] = wasmExports2["pthread_mutex_init"];
      Module3["_pthread_barrier_init"] = wasmExports2["pthread_barrier_init"];
      Module3["_pthread_cond_init"] = wasmExports2["pthread_cond_init"];
      Module3["_pthread_atfork"] = wasmExports2["pthread_atfork"];
      Module3["_pthread_mutex_lock"] = wasmExports2["pthread_mutex_lock"];
      Module3["_pthread_mutex_unlock"] = wasmExports2["pthread_mutex_unlock"];
      Module3["_pthread_create"] = wasmExports2["pthread_create"];
      Module3["_pthread_once"] = wasmExports2["pthread_once"];
      Module3["_ntohl"] = wasmExports2["ntohl"];
      Module3["_ntohs"] = wasmExports2["ntohs"];
      Module3["_pthread_attr_init"] = wasmExports2["pthread_attr_init"];
      Module3["_pthread_attr_setdetachstate"] = wasmExports2["pthread_attr_setdetachstate"];
      Module3["_posix_memalign"] = wasmExports2["posix_memalign"];
      _emscripten_get_sbrk_ptr = wasmExports2["emscripten_get_sbrk_ptr"];
      _setThrew = wasmExports2["setThrew"];
      Module3["___wasm_setjmp"] = wasmExports2["__wasm_setjmp"];
      __emscripten_tempret_get = wasmExports2["_emscripten_tempret_get"];
      __emscripten_stack_restore = wasmExports2["_emscripten_stack_restore"];
      __emscripten_stack_alloc = wasmExports2["_emscripten_stack_alloc"];
      _emscripten_stack_get_current = wasmExports2["emscripten_stack_get_current"];
      wasmMemory = wasmExports2["memory"];
      wasmExports2["__stack_pointer"];
      Module3["_H5_libinit_g"] = wasmExports2["H5_libinit_g"].value;
      Module3["_H5_libterm_g"] = wasmExports2["H5_libterm_g"].value;
      Module3["_H5P_CLS_DATASET_CREATE_ID_g"] = wasmExports2["H5P_CLS_DATASET_CREATE_ID_g"].value;
      wasmTable = wasmExports2["__indirect_function_table"];
      Module3["_H5T_NATIVE_UINT_g"] = wasmExports2["H5T_NATIVE_UINT_g"].value;
      Module3["_stderr"] = wasmExports2["stderr"].value;
      Module3["_H5E_ERR_CLS_g"] = wasmExports2["H5E_ERR_CLS_g"].value;
      Module3["_H5E_RESOURCE_g"] = wasmExports2["H5E_RESOURCE_g"].value;
      Module3["_H5E_NOSPACE_g"] = wasmExports2["H5E_NOSPACE_g"].value;
      Module3["_H5T_STD_U32BE_g"] = wasmExports2["H5T_STD_U32BE_g"].value;
      Module3["_H5T_STD_U32LE_g"] = wasmExports2["H5T_STD_U32LE_g"].value;
      Module3["_H5T_STD_U64BE_g"] = wasmExports2["H5T_STD_U64BE_g"].value;
      Module3["_H5T_STD_U64LE_g"] = wasmExports2["H5T_STD_U64LE_g"].value;
      Module3["_stdin"] = wasmExports2["stdin"].value;
      Module3["_stdout"] = wasmExports2["stdout"].value;
      Module3["_H5E_CANTINIT_g"] = wasmExports2["H5E_CANTINIT_g"].value;
      Module3["_H5E_CANTGET_g"] = wasmExports2["H5E_CANTGET_g"].value;
      Module3["_H5E_BADVALUE_g"] = wasmExports2["H5E_BADVALUE_g"].value;
      Module3["_H5E_ARGS_g"] = wasmExports2["H5E_ARGS_g"].value;
      Module3["_H5E_BADTYPE_g"] = wasmExports2["H5E_BADTYPE_g"].value;
      Module3["_H5E_READERROR_g"] = wasmExports2["H5E_READERROR_g"].value;
      Module3["_H5E_CANTREGISTER_g"] = wasmExports2["H5E_CANTREGISTER_g"].value;
      Module3["_H5E_OVERFLOW_g"] = wasmExports2["H5E_OVERFLOW_g"].value;
      Module3["_H5E_CALLBACK_g"] = wasmExports2["H5E_CALLBACK_g"].value;
      Module3["_H5E_CANTFILTER_g"] = wasmExports2["H5E_CANTFILTER_g"].value;
      Module3["_H5E_PLINE_g"] = wasmExports2["H5E_PLINE_g"].value;
      Module3["_H5T_NATIVE_UINT32_g"] = wasmExports2["H5T_NATIVE_UINT32_g"].value;
      Module3["_H5T_NATIVE_UINT64_g"] = wasmExports2["H5T_NATIVE_UINT64_g"].value;
      ___heap_base = wasmExports2["__heap_base"].value;
      Module3["___THREW__"] = wasmExports2["__THREW__"].value;
      Module3["___threwValue"] = wasmExports2["__threwValue"].value;
    }
    var wasmImports = { __cxa_throw: ___cxa_throw, __syscall_dup3: ___syscall_dup3, __syscall_faccessat: ___syscall_faccessat, __syscall_fcntl64: ___syscall_fcntl64, __syscall_fstat64: ___syscall_fstat64, __syscall_ftruncate64: ___syscall_ftruncate64, __syscall_getcwd: ___syscall_getcwd, __syscall_getdents64: ___syscall_getdents64, __syscall_ioctl: ___syscall_ioctl, __syscall_lstat64: ___syscall_lstat64, __syscall_newfstatat: ___syscall_newfstatat, __syscall_openat: ___syscall_openat, __syscall_readlinkat: ___syscall_readlinkat, __syscall_rmdir: ___syscall_rmdir, __syscall_stat64: ___syscall_stat64, __syscall_unlinkat: ___syscall_unlinkat, _abort_js: __abort_js, _dlopen_js: __dlopen_js, _dlsym_js: __dlsym_js, _embind_register_bigint: __embind_register_bigint, _embind_register_bool: __embind_register_bool, _embind_register_class: __embind_register_class, _embind_register_class_constructor: __embind_register_class_constructor, _embind_register_class_function: __embind_register_class_function, _embind_register_class_property: __embind_register_class_property, _embind_register_constant: __embind_register_constant, _embind_register_emval: __embind_register_emval, _embind_register_enum: __embind_register_enum, _embind_register_enum_value: __embind_register_enum_value, _embind_register_float: __embind_register_float, _embind_register_function: __embind_register_function, _embind_register_integer: __embind_register_integer, _embind_register_iterable: __embind_register_iterable, _embind_register_memory_view: __embind_register_memory_view, _embind_register_optional: __embind_register_optional, _embind_register_std_string: __embind_register_std_string, _embind_register_std_wstring: __embind_register_std_wstring, _embind_register_void: __embind_register_void, _emval_array_to_memory_view: __emval_array_to_memory_view, _emval_create_invoker: __emval_create_invoker, _emval_decref: __emval_decref, _emval_equals: __emval_equals, _emval_get_property: __emval_get_property, _emval_incref: __emval_incref, _emval_invoke: __emval_invoke, _emval_invoke_i64: __emval_invoke_i64, _emval_new_array: __emval_new_array, _emval_new_array_from_memory_view: __emval_new_array_from_memory_view, _emval_new_cstring: __emval_new_cstring, _emval_new_object: __emval_new_object, _emval_new_u8string: __emval_new_u8string, _emval_run_destructors: __emval_run_destructors, _emval_set_property: __emval_set_property, _gmtime_js: __gmtime_js, _localtime_js: __localtime_js, _mktime_js: __mktime_js, _tzset_js: __tzset_js, clock_time_get: _clock_time_get, emscripten_date_now: _emscripten_date_now, emscripten_get_heap_max: _emscripten_get_heap_max, emscripten_get_now: _emscripten_get_now, emscripten_resize_heap: _emscripten_resize_heap, environ_get: _environ_get, environ_sizes_get: _environ_sizes_get, exit: _exit, fd_close: _fd_close, fd_pread: _fd_pread, fd_pwrite: _fd_pwrite, fd_read: _fd_read, fd_seek: _fd_seek, fd_write: _fd_write, getTempRet0: _getTempRet0, throw_error };
    function callMain(args = []) {
      var entryFunction = resolveGlobalSymbol("main").sym;
      if (!entryFunction) return;
      args.unshift(thisProgram);
      var argc = args.length;
      var argv = stackAlloc((argc + 1) * 4);
      var argv_ptr = argv;
      for (var arg of args) {
        HEAPU32[argv_ptr >> 2] = stringToUTF8OnStack(arg);
        argv_ptr += 4;
      }
      HEAPU32[argv_ptr >> 2] = 0;
      try {
        var ret = entryFunction(argc, argv);
        exitJS(ret);
        return ret;
      } catch (e) {
        return handleException(e);
      }
    }
    var wasmExports;
    wasmExports = await (async function() {
      async function receiveInstance(instance, module) {
        wasmExports = instance.exports;
        var origExports = wasmExports;
        mergeLibSymbols(wasmExports, "main");
        var metadata = getDylinkMetadata(module);
        if (metadata.neededDynlibs) dynamicLibraries = metadata.neededDynlibs.concat(dynamicLibraries);
        assignWasmExports(wasmExports);
        updateGOT(origExports);
        updateMemoryViews();
        LDSO.init();
        await loadDylibs();
        return wasmExports;
      }
      var info = getWasmImports();
      var instantiateWasm = Module3["instantiateWasm"];
      if (instantiateWasm) return new Promise((resolve) => {
        instantiateWasm(info, (inst, mod) => resolve(receiveInstance(inst, mod)));
      });
      wasmBinaryFile ??= findWasmBinary();
      var result = await instantiateAsync(0, wasmBinaryFile, info);
      var exports = await (function(result2) {
        return receiveInstance(result2["instance"], result2["module"]);
      })(result);
      return exports;
    })();
    await (async function(args = programArgs) {
      preRun();
      if (runDependencies) await resolveRunDependencies();
      var setStatus = Module3["setStatus"];
      if (setStatus) {
        setStatus("Running...");
        await new Promise((resolve) => setTimeout(resolve, 1));
        setTimeout(setStatus, 1, "");
      }
      if (ABORT) return;
      initRuntime();
      Module3["onRuntimeInitialized"]?.();
      var noInitialRun = Module3["noInitialRun"] || false;
      if (!noInitialRun) callMain(args);
      postRun();
    })();
    ;
    return Module3;
  }
  var hdf5_util_default = Module;

  // dist/esm/hdf5_hl.js
  var Module2;
  var FS = null;
  var ready = hdf5_util_default({
    noInitialRun: true,
    printErr: function (text) {
      if (typeof globalThis !== "undefined" && typeof globalThis.__LYRA_H5WASM_PRINT_ERR === "function") {
        globalThis.__LYRA_H5WASM_PRINT_ERR(text);
      }
    },
  }).then((result) => {
    var _a;
    Module2 = result;
    FS = Module2.FS;
    const { MEMFS, IDBFS, WORKERFS } = Module2;
    (_a = Module2.FS).filesystems ?? (_a.filesystems = { MEMFS, IDBFS, WORKERFS });
    return Module2;
  });
  var ACCESS_MODES = {
    "r": "H5F_ACC_RDONLY",
    "a": "H5F_ACC_RDWR",
    "w": "H5F_ACC_TRUNC",
    "x": "H5F_ACC_EXCL",
    "Sa": "ACC_SWMR_APPEND",
    "Sr": "H5F_ACC_SWMR_READ"
  };
  var LIBVER_BOUNDS_MAP = {
    "earliest": "H5F_LIBVER_EARLIEST",
    "v108": "H5F_LIBVER_V18",
    "v110": "H5F_LIBVER_V110",
    "v112": "H5F_LIBVER_V112",
    "v114": "H5F_LIBVER_V114",
    "v200": "H5F_LIBVER_V200",
    "latest": "H5F_LIBVER_LATEST"
  };
  function normalizePath(path) {
    if (path == "/") {
      return path;
    }
    path = path.replace(/\/(\/)+/g, "/");
    path = path.replace(/(\/)+$/, "");
    return path;
  }
  function dirname(path) {
    const sep = "/";
    const sep_index = path.lastIndexOf(sep) + 1;
    let head = path.slice(0, sep_index);
    if (head && head !== sep.repeat(head.length)) {
      head = head.replace(/(\/)+$/, "");
    }
    return head;
  }
  function convertToLibverString(value) {
    for (const [key, constantName] of Object.entries(LIBVER_BOUNDS_MAP)) {
      const moduleValue = Module2[constantName];
      if (moduleValue === value) {
        return key;
      }
    }
    throw new Error(`No matching libver string found for value: ${value}`);
  }
  function parseLibverString(s) {
    const normalized = s.trim().toLowerCase();
    const constant_name = LIBVER_BOUNDS_MAP[normalized];
    if (!constant_name) {
      throw new Error(`Invalid libver value: "${s}". Use: ${Object.keys(LIBVER_BOUNDS_MAP).join(", ")}`);
    }
    const value = Module2[constant_name];
    if (value === void 0) {
      throw new Error(`Module constant ${constant_name} is not defined`);
    }
    return value;
  }
  function check_malloc(nbytes) {
    const max_memory = Module2.MAXIMUM_MEMORY;
    if (nbytes > max_memory) {
      throw new Error(`Requested allocation of ${nbytes} bytes exceeds maximum memory of ${max_memory} bytes`);
    }
    const safe_nbytes = Number(nbytes);
    const ptr = Module2._malloc(safe_nbytes);
    if (ptr === 0) {
      throw new Error(`Memory allocation of ${safe_nbytes} bytes failed`);
    }
    return ptr;
  }
  function get_attr(file_id, obj_name, attr_name, json_compatible = false) {
    let metadata = Module2.get_attribute_metadata(file_id, obj_name, attr_name);
    if (!metadata.shape) {
      return null;
    }
    const nbytes = metadata.size * metadata.total_size;
    let data_ptr = check_malloc(nbytes);
    var processed;
    try {
      Module2.get_attribute_data(file_id, obj_name, attr_name, BigInt(data_ptr));
      let data = Module2.HEAPU8.slice(data_ptr, data_ptr + nbytes);
      processed = process_data(data, metadata, json_compatible);
    } finally {
      if (metadata.vlen) {
        Module2.reclaim_vlen_memory(file_id, obj_name, attr_name, BigInt(data_ptr));
      }
      Module2._free(data_ptr);
    }
    if (json_compatible) {
      return processed;
    }
    return processed;
  }
  function getAccessor(type, size, signed, ieee_float16) {
    if (type === 0) {
      if (size === 8) {
        return signed ? BigInt64Array : BigUint64Array;
      } else if (size === 4) {
        return signed ? Int32Array : Uint32Array;
      } else if (size === 2) {
        return signed ? Int16Array : Uint16Array;
      } else {
        return signed ? Int8Array : Uint8Array;
      }
    } else {
      if (size === 8) {
        return Float64Array;
      } else if (size === 4) {
        return Float32Array;
      } else if (size === 2) {
        if (!ieee_float16) {
          return "2-byte float is not IEEE binary16 (bfloat16 is not supported)";
        }
        const ctor = globalThis.Float16Array;
        if (ctor === void 0) {
          return "float16 requires Float16Array, missing in this runtime";
        }
        return ctor;
      } else {
        return `Float${size * 8} not supported`;
      }
    }
  }
  function isComplex(metadata) {
    return metadata.type === Module2.H5T_class_t.H5T_COMPLEX.value;
  }
  function isNumericType(type) {
    return type === Module2.H5T_class_t.H5T_INTEGER.value || type === Module2.H5T_class_t.H5T_FLOAT.value || type === Module2.H5T_class_t.H5T_COMPLEX.value;
  }
  function getNumericAccessor(metadata) {
    const { type, size, signed, ieee_float16 } = metadata;
    return isComplex(metadata) ? getAccessor(Module2.H5T_class_t.H5T_FLOAT.value, size / 2, signed, ieee_float16) : getAccessor(type, size, signed, ieee_float16);
  }
  function componentsPerElement(metadata) {
    return isComplex(metadata) ? 2 : 1;
  }
  function nestingShape(metadata) {
    const shape = metadata.shape;
    return isComplex(metadata) ? [...shape, 2] : shape;
  }
  function process_data(data, metadata, json_compatible = false) {
    let output_data;
    let { shape, type } = metadata;
    let known_type = true;
    if (type === Module2.H5T_class_t.H5T_STRING.value) {
      if (metadata.vlen) {
        let output = [];
        let reader = metadata.cset == 1 ? Module2.UTF8ToString : Module2.AsciiToString;
        let ptrs = new Uint32Array(data.buffer);
        for (let ptr of ptrs) {
          output.push(reader(ptr));
        }
        output_data = output;
      } else {
        let encoding = metadata.cset == 1 ? "utf-8" : "ascii";
        let decoder = new TextDecoder(encoding);
        let size = metadata.size;
        let n = Math.floor(data.byteLength / size);
        let output = [];
        for (let i = 0; i < n; i++) {
          let bytes = data.slice(i * size, (i + 1) * size);
          const zero_match = bytes.findIndex((b) => b === 0);
          if (zero_match > -1) {
            bytes = bytes.slice(0, zero_match);
          }
          output.push(decoder.decode(bytes));
        }
        output_data = output;
      }
    } else if (isNumericType(type)) {
      const accessor = getNumericAccessor(metadata);
      if (typeof accessor === "string") {
        console.warn(`${accessor}: returning the raw bytes`);
        known_type = false;
        output_data = data;
      } else {
        output_data = new accessor(data.buffer);
        if (json_compatible) {
          output_data = [...output_data];
          if (accessor === BigInt64Array || accessor === BigUint64Array) {
            output_data = output_data.map(Number);
          }
        }
      }
    } else if (type === Module2.H5T_class_t.H5T_COMPOUND.value) {
      const { size, compound_type } = metadata;
      let n = Math.floor(data.byteLength / size);
      let output = [];
      for (let i = 0; i < n; i++) {
        let row = [];
        let row_data = data.slice(i * size, (i + 1) * size);
        for (let member of compound_type.members) {
          let member_data = row_data.slice(member.offset, member.offset + member.size);
          row.push(process_data(member_data, member, json_compatible));
        }
        output.push(row);
      }
      output_data = output;
    } else if (type === Module2.H5T_class_t.H5T_ARRAY.value) {
      const { array_type } = metadata;
      shape = shape.concat(array_type.shape);
      array_type.shape = shape;
      output_data = process_data(data, array_type, true);
      if (isIterable(output_data) && typeof output_data !== "string") {
        output_data = create_nested_array(output_data, array_type.shape);
      }
    } else if (type === Module2.H5T_class_t.H5T_ENUM.value) {
      const base_metadata = { ...metadata };
      base_metadata.type = base_metadata.enum_type.type;
      output_data = process_data(data, base_metadata, json_compatible);
      if (json_compatible && isH5PYBooleanEnum(metadata.enum_type)) {
        if (isIterable(output_data)) {
          output_data = [...output_data].map((x) => !!x);
        } else {
          output_data = !!output_data;
        }
      }
    } else if (type === Module2.H5T_class_t.H5T_REFERENCE.value) {
      const { ref_type, size } = metadata;
      const cls = ref_type === "object" ? Reference : RegionReference;
      output_data = Array.from({ length: metadata.total_size }).map((_, i) => {
        const ref_data = data.slice(i * size, (i + 1) * size);
        return new cls(ref_data);
      });
      return output_data;
    } else if (type === Module2.H5T_class_t.H5T_VLEN.value) {
      const ptr_pairs = new Uint32Array(data.buffer);
      const ptr_pairs_length = ptr_pairs.length;
      const vlen_type = metadata.vlen_type;
      const { size } = vlen_type;
      let output = [];
      for (let p = 0; p < ptr_pairs_length; p += 2) {
        const length = ptr_pairs[p];
        const data_ptr = ptr_pairs[p + 1];
        const data_nbytes = length * size;
        const data2 = Module2.HEAPU8.slice(data_ptr, data_ptr + data_nbytes);
        output.push(process_data(data2, { ...vlen_type, shape: [length], total_size: length }, json_compatible));
      }
      output_data = output;
    } else {
      known_type = false;
      output_data = data;
    }
    if (known_type && !shape?.length && (Array.isArray(output_data) || ArrayBuffer.isView(output_data)) && output_data.length === 1) {
      output_data = output_data[0];
    }
    if (json_compatible) {
      return output_data;
    }
    return output_data;
  }
  function isIterable(x) {
    return typeof x === "object" && x !== null && Symbol.iterator in x;
  }
  function isH5PYBooleanEnum(enum_type) {
    return Object.keys(enum_type.members).length === 2 && enum_type.members["FALSE"] === 0 && enum_type.members["TRUE"] === 1;
  }
  var H5S_UNLIMITED = 18446744073709551615n;
  function prepare_data(data, metadata, shape, maxshape) {
    let final_shape;
    let final_maxshape;
    if (shape === void 0 || shape === null) {
      if (data instanceof Map) {
        let guessed_len = 1;
        for (const col of data.values()) {
          if (col && col.length !== void 0 && !(typeof col === "string")) {
            guessed_len = col.length;
            break;
          }
        }
        final_shape = [BigInt(guessed_len)];
      } else if (data != null && data.length != null && !(typeof data === "string")) {
        final_shape = [BigInt(data.length / componentsPerElement(metadata))];
      } else {
        final_shape = [];
      }
    } else {
      final_shape = shape.map(BigInt);
    }
    if (maxshape === void 0 || maxshape === null) {
      final_maxshape = final_shape;
    } else {
      final_maxshape = maxshape.map((dim) => dim === null ? H5S_UNLIMITED : BigInt(dim));
    }
    data = Array.isArray(data) || ArrayBuffer.isView(data) || data instanceof Map ? data : [data];
    let total_size = Number(final_shape.reduce((previous, current) => current * previous, 1n));
    if (!(data instanceof Map)) {
      if (data.length / componentsPerElement(metadata) != total_size) {
        throw new Error(`Error: shape ${final_shape} does not match number of elements in data`);
      }
    }
    let output;
    if (metadata.type === Module2.H5T_class_t.H5T_STRING.value) {
      if (!metadata.vlen) {
        output = new Uint8Array(total_size * metadata.size);
        let encoder = new TextEncoder();
        output.fill(0);
        let offset = 0;
        for (let s of data) {
          let encoded = encoder.encode(s);
          output.set(encoded.slice(0, metadata.size), offset);
          offset += metadata.size;
        }
      } else {
        output = data;
      }
    } else if (isNumericType(metadata.type)) {
      const accessor = getNumericAccessor(metadata);
      if (typeof accessor === "string") {
        throw new Error(accessor);
      }
      let typed_array;
      if (data instanceof accessor) {
        typed_array = data;
      } else {
        if (metadata.size > 4 && metadata.type === Module2.H5T_class_t.H5T_INTEGER.value) {
          data = data.map(BigInt);
        }
        typed_array = new accessor(data);
      }
      output = new Uint8Array(typed_array.buffer, typed_array.byteOffset, typed_array.byteLength);
    } else if (metadata.type === Module2.H5T_class_t.H5T_REFERENCE.value) {
      output = new Uint8Array(metadata.size * total_size);
      data.forEach((r, i) => output.set(r.ref_data, i * metadata.size));
    } else if (metadata.type === Module2.H5T_class_t.H5T_COMPOUND.value) {
      const { size, compound_type } = metadata;
      output = new Uint8Array(total_size * size);
      const member_buffers = /* @__PURE__ */ new Map();
      const map_data = data;
      for (const member of compound_type.members) {
        if (member.vlen) {
          throw new Error(`Writing VLEN strings inside compound types requires pointers in Wasm heap and is not currently supported.`);
        }
        const column_data = map_data.get(member.name);
        const prepared = prepare_data(column_data, member, shape, maxshape);
        member_buffers.set(member.name, prepared.data);
      }
      for (let i = 0; i < total_size; i++) {
        const row_offset = i * size;
        for (const member of compound_type.members) {
          const col_buf = member_buffers.get(member.name);
          const m_size = member.size;
          const element_bytes = col_buf.subarray(i * m_size, (i + 1) * m_size);
          output.set(element_bytes, row_offset + member.offset);
        }
      }
    } else {
      throw new Error(`data with type ${metadata.type} can not be prepared for write`);
    }
    return { data: output, shape: final_shape, maxshape: final_maxshape };
  }
  function map_reverse(map) {
    return new Map(Array.from(map.entries()).map(([k, v]) => [v, k]));
  }
  var int_fmts = /* @__PURE__ */ new Map([[1, "b"], [2, "h"], [4, "i"], [8, "q"]]);
  var float_fmts = /* @__PURE__ */ new Map([[2, "e"], [4, "f"], [8, "d"]]);
  var fmts_float = map_reverse(float_fmts);
  var fmts_int = map_reverse(int_fmts);
  function metadata_to_dtype(metadata) {
    const { type, size, littleEndian, signed, compound_type, array_type, vlen } = metadata;
    if (type == Module2.H5T_class_t.H5T_STRING.value) {
      let length_str = vlen ? "" : String(size);
      const prefix = metadata.cset === 0 ? "A" : "S";
      return `${prefix}${length_str}`;
    } else if (type == Module2.H5T_class_t.H5T_INTEGER.value) {
      let fmt = int_fmts.get(size);
      if (fmt === void 0) {
        throw new Error(`int of size ${size} unsupported`);
      }
      if (!signed) {
        fmt = fmt.toUpperCase();
      }
      return (littleEndian ? "<" : ">") + fmt;
    } else if (type == Module2.H5T_class_t.H5T_FLOAT.value) {
      let fmt = float_fmts.get(size);
      return (littleEndian ? "<" : ">") + fmt;
    } else if (type === Module2.H5T_class_t.H5T_COMPLEX.value) {
      return (littleEndian ? "<" : ">") + "c" + String(size);
    } else if (type == Module2.H5T_class_t.H5T_COMPOUND.value) {
      const ct = compound_type;
      return ct.members.map((member) => {
        if (member.type === Module2.H5T_class_t.H5T_ARRAY.value && member.array_type) {
          return [member.name, metadata_to_dtype(member.array_type), member.array_type.shape];
        }
        return [member.name, metadata_to_dtype(member)];
      });
    } else if (type === Module2.H5T_class_t.H5T_ARRAY.value) {
      const at = array_type;
      return [metadata_to_dtype(at), at.shape];
    } else if (type === Module2.H5T_class_t.H5T_REFERENCE.value) {
      return metadata.ref_type === "object" ? "Reference" : "RegionReference";
    } else {
      return "unknown";
    }
  }
  function dtype_to_metadata(dtype) {
    let metadata = { vlen: false, signed: false, littleEndian: true };
    if (typeof dtype === "string") {
      if (dtype === "Reference" || dtype === "RegionReference") {
        metadata.type = Module2.H5T_class_t.H5T_REFERENCE.value;
        metadata.size = dtype === "Reference" ? Module2.SIZEOF_OBJ_REF : Module2.SIZEOF_DSET_REGION_REF;
      } else {
        const match = dtype.match(/^([<>|]?)([bhiqefdcsBHIQSaA])([0-9]*)$/);
        if (match == null) {
          throw dtype + " is not a recognized dtype";
        }
        const [, endianness, typestr, length] = match;
        metadata.littleEndian = endianness != ">";
        if (fmts_int.has(typestr.toLowerCase())) {
          metadata.type = Module2.H5T_class_t.H5T_INTEGER.value;
          metadata.size = fmts_int.get(typestr.toLowerCase());
          metadata.signed = typestr.toLowerCase() == typestr;
        } else if (fmts_float.has(typestr)) {
          metadata.type = Module2.H5T_class_t.H5T_FLOAT.value;
          metadata.size = fmts_float.get(typestr);
          if (metadata.size === 2) {
            metadata.ieee_float16 = true;
          }
        } else if (typestr === "c") {
          metadata.type = Module2.H5T_class_t.H5T_COMPLEX.value;
          metadata.size = parseInt(length, 10);
          if (![4, 8, 16].includes(metadata.size)) {
            throw new Error(`${dtype} is not a recognized dtype: complex must be c4, c8 or c16`);
          }
          metadata.ieee_float16 = metadata.size === 4;
        } else if (typestr.toUpperCase() === "S" || typestr.toUpperCase() === "A") {
          metadata.type = Module2.H5T_class_t.H5T_STRING.value;
          metadata.size = length == "" ? 4 : parseInt(length, 10);
          metadata.vlen = length == "";
          metadata.cset = typestr.toUpperCase() === "A" ? 0 : 1;
        } else {
          throw "should never happen";
        }
      }
    } else if (Array.isArray(dtype)) {
      if (Array.isArray(dtype[0])) {
        const compound = dtype;
        let offset = 0;
        const members = compound.map(([name, memberDtype, arrayShape]) => {
          let memberMeta;
          if (arrayShape !== void 0) {
            const baseMeta = dtype_to_metadata(memberDtype);
            const nelems = arrayShape.reduce((a, b) => a * b, 1);
            memberMeta = {
              ...baseMeta,
              type: Module2.H5T_class_t.H5T_ARRAY.value,
              array_type: baseMeta,
              shape: arrayShape,
              size: baseMeta.size * nelems
            };
          } else {
            memberMeta = dtype_to_metadata(memberDtype);
          }
          const member = { ...memberMeta, name, offset };
          offset += memberMeta.size;
          return member;
        });
        metadata.type = Module2.H5T_class_t.H5T_COMPOUND.value;
        metadata.compound_type = { members, nmembers: members.length };
        metadata.size = offset;
      } else {
        const [base_dtype_str, shape] = dtype;
        const baseMeta = dtype_to_metadata(base_dtype_str);
        const nelems = shape.reduce((a, b) => a * b, 1);
        metadata.type = Module2.H5T_class_t.H5T_ARRAY.value;
        metadata.array_type = baseMeta;
        metadata.shape = shape;
        metadata.size = baseMeta.size * nelems;
      }
    } else {
      if ("compound_type" in dtype) {
        const ct = dtype.compound_type;
        metadata.type = Module2.H5T_class_t.H5T_COMPOUND.value;
        metadata.compound_type = ct;
        metadata.size = ct.members.reduce((sum, m) => Math.max(sum, m.offset + m.size), 0);
      } else {
        const at = dtype.array_type;
        const shape = at.shape;
        const nelems = shape.reduce((a, b) => a * b, 1);
        metadata.type = Module2.H5T_class_t.H5T_ARRAY.value;
        metadata.array_type = at;
        metadata.shape = shape;
        metadata.size = at.size * nelems;
      }
    }
    return metadata;
  }
  function guess_metadata(data) {
    const baseMeta = { vlen: false, signed: false, littleEndian: true };
    if (data instanceof Map) {
      let offset = 0;
      const members = [];
      for (const [name, value] of data.entries()) {
        const memberMeta = guess_metadata(value);
        members.push({
          ...memberMeta,
          name,
          offset
        });
        offset += memberMeta.size;
      }
      return {
        ...baseMeta,
        type: Module2.H5T_class_t.H5T_COMPOUND.value,
        compound_type: { members, nmembers: members.length },
        size: offset
        // Total size of the packed compound element
      };
    }
    if (ArrayBuffer.isView(data)) {
      const cname = data.constructor.name;
      switch (cname) {
        case "Float16Array":
          return { ...baseMeta, type: Module2.H5T_class_t.H5T_FLOAT.value, size: 2, ieee_float16: true };
        case "Float32Array":
          return { ...baseMeta, type: Module2.H5T_class_t.H5T_FLOAT.value, size: 4 };
        case "Float64Array":
          return { ...baseMeta, type: Module2.H5T_class_t.H5T_FLOAT.value, size: 8 };
        case "Int8Array":
          return { ...baseMeta, type: Module2.H5T_class_t.H5T_INTEGER.value, size: 1, signed: true };
        case "Int16Array":
          return { ...baseMeta, type: Module2.H5T_class_t.H5T_INTEGER.value, size: 2, signed: true };
        case "Int32Array":
          return { ...baseMeta, type: Module2.H5T_class_t.H5T_INTEGER.value, size: 4, signed: true };
        case "BigInt64Array":
          return { ...baseMeta, type: Module2.H5T_class_t.H5T_INTEGER.value, size: 8, signed: true };
        case "Uint8Array":
        case "Uint8ClampedArray":
          return { ...baseMeta, type: Module2.H5T_class_t.H5T_INTEGER.value, size: 1 };
        case "Uint16Array":
          return { ...baseMeta, type: Module2.H5T_class_t.H5T_INTEGER.value, size: 2 };
        case "Uint32Array":
          return { ...baseMeta, type: Module2.H5T_class_t.H5T_INTEGER.value, size: 4 };
        case "BigUint64Array":
          return { ...baseMeta, type: Module2.H5T_class_t.H5T_INTEGER.value, size: 8 };
        default:
          throw new Error("DataView not supported directly for write");
      }
    } else {
      const arr_data = Array.isArray(data) ? data : [data];
      if (arr_data.every(Number.isInteger)) {
        return { ...baseMeta, type: Module2.H5T_class_t.H5T_INTEGER.value, size: 4, signed: true };
      } else if (arr_data.every((d) => typeof d == "number")) {
        return { ...baseMeta, type: Module2.H5T_class_t.H5T_FLOAT.value, size: 8 };
      } else if (arr_data.every((d) => typeof d == "string")) {
        return { ...baseMeta, type: Module2.H5T_class_t.H5T_STRING.value, size: 4, vlen: true };
      } else if (arr_data.every((d) => d instanceof RegionReference)) {
        return { ...baseMeta, type: Module2.H5T_class_t.H5T_REFERENCE.value, size: Module2.SIZEOF_DSET_REGION_REF };
      } else if (arr_data.every((d) => d instanceof Reference)) {
        return { ...baseMeta, type: Module2.H5T_class_t.H5T_REFERENCE.value, size: Module2.SIZEOF_OBJ_REF };
      }
    }
    throw new Error("unguessable type for data");
  }
  var OBJECT_TYPE;
  (function(OBJECT_TYPE2) {
    OBJECT_TYPE2["DATASET"] = "Dataset";
    OBJECT_TYPE2["GROUP"] = "Group";
    OBJECT_TYPE2["BROKEN_SOFT_LINK"] = "BrokenSoftLink";
    OBJECT_TYPE2["EXTERNAL_LINK"] = "ExternalLink";
    OBJECT_TYPE2["DATATYPE"] = "Datatype";
    OBJECT_TYPE2["REFERENCE"] = "Reference";
    OBJECT_TYPE2["REGION_REFERENCE"] = "RegionReference";
  })(OBJECT_TYPE || (OBJECT_TYPE = {}));
  var BrokenSoftLink = class {
    constructor(target) {
      this.type = OBJECT_TYPE.BROKEN_SOFT_LINK;
      this.target = target;
    }
  };
  var ExternalLink = class {
    constructor(filename, obj_path) {
      this.type = OBJECT_TYPE.EXTERNAL_LINK;
      this.filename = filename;
      this.obj_path = obj_path;
    }
  };
  var Reference = class {
    constructor(ref_data) {
      this.ref_data = ref_data;
    }
  };
  var RegionReference = class extends Reference {
  };
  var Attribute = class {
    constructor(file_id, path, name) {
      this.file_id = file_id;
      this.path = path;
      this.name = name;
      const metadata = Module2.get_attribute_metadata(file_id, path, name);
      this.metadata = metadata;
      this.dtype = metadata_to_dtype(metadata);
      this.shape = metadata.shape;
    }
    get value() {
      if (typeof this._value === "undefined") {
        this._value = get_attr(this.file_id, this.path, this.name, false);
      }
      return this._value;
    }
    get json_value() {
      if (typeof this._json_value === "undefined") {
        this._json_value = get_attr(this.file_id, this.path, this.name, true);
      }
      return this._json_value;
    }
    to_array() {
      const { json_value, metadata } = this;
      const { shape } = metadata;
      if (!isIterable(json_value) || typeof json_value === "string" || shape === null) {
        return json_value;
      }
      return create_nested_array(json_value, nestingShape(metadata));
    }
  };
  var HasAttrs = class {
    get attrs() {
      let attr_names = Module2.get_attribute_names(this.file_id, this.path);
      let attrs = {};
      const { file_id, path } = this;
      for (let name of attr_names) {
        Object.defineProperty(attrs, name, {
          get: () => new Attribute(file_id, path, name),
          enumerable: true
        });
      }
      return attrs;
    }
    get root() {
      return new Group(this.file_id, "/");
    }
    get parent() {
      return this.root.get(dirname(this.path));
    }
    get_attribute(name, json_compatible = false) {
      return get_attr(this.file_id, this.path, name, json_compatible);
    }
    create_attribute(name, data, shape, dtype) {
      let metadata = dtype ? dtype_to_metadata(dtype) : guess_metadata(data);
      if (!metadata.littleEndian) {
        throw new Error("create_attribute with big-endian dtype is not supported");
      }
      const { data: prepared_data, shape: guessed_shape } = prepare_data(data, metadata, shape, shape);
      const final_shape = shape?.map(BigInt) ?? guessed_shape;
      const attr_metadata = {
        ...metadata,
        shape: final_shape,
        maxshape: final_shape
        // setup_dataset handles maxshape; attributes can just mirror shape
      };
      if (metadata.vlen) {
        Module2.create_vlen_str_attribute(this.file_id, this.path, name, prepared_data, attr_metadata);
      } else {
        let data_ptr = check_malloc(prepared_data.byteLength);
        try {
          Module2.HEAPU8.set(prepared_data, data_ptr);
          Module2.create_attribute(this.file_id, this.path, name, BigInt(data_ptr), attr_metadata);
        } finally {
          Module2._free(data_ptr);
        }
      }
    }
    delete_attribute(name) {
      return Module2.delete_attribute(this.file_id, this.path, name);
    }
    create_reference() {
      const ref_data = Module2.create_object_reference(this.file_id, this.path);
      return new Reference(ref_data);
    }
    dereference(ref) {
      const is_region = ref instanceof RegionReference;
      const name = Module2.get_referenced_name(this.file_id, ref.ref_data, !is_region);
      const target = this.root.get(name);
      return is_region ? new DatasetRegion(target, ref) : target;
    }
  };
  var Datatype = class extends HasAttrs {
    constructor(file_id, path) {
      super();
      this.file_id = file_id;
      this.path = path;
      this.type = OBJECT_TYPE.DATATYPE;
    }
    get metadata() {
      return Module2.get_datatype_metadata(this.file_id, this.path);
    }
  };
  var Group = class _Group extends HasAttrs {
    constructor(file_id, path) {
      super();
      this.path = path;
      this.file_id = file_id;
      this.type = OBJECT_TYPE.GROUP;
    }
    keys() {
      return Module2.get_names(this.file_id, this.path, false);
    }
    *values() {
      for (let name of this.keys()) {
        yield this.get(name);
      }
      return;
    }
    *items() {
      for (let name of this.keys()) {
        yield [name, this.get(name)];
      }
      return;
    }
    get_type(obj_path) {
      return Module2.get_type(this.file_id, obj_path);
    }
    get_link(obj_path) {
      return Module2.get_symbolic_link(this.file_id, obj_path);
    }
    get_external_link(obj_path) {
      return Module2.get_external_link(this.file_id, obj_path);
    }
    get(obj_name) {
      let fullpath = /^\//.test(obj_name) ? obj_name : this.path + "/" + obj_name;
      fullpath = normalizePath(fullpath);
      let type = this.get_type(fullpath);
      if (type === Module2.H5G_GROUP) {
        return new _Group(this.file_id, fullpath);
      } else if (type === Module2.H5G_DATASET) {
        return new Dataset(this.file_id, fullpath);
      } else if (type === Module2.H5G_LINK) {
        let target = this.get_link(fullpath);
        return new BrokenSoftLink(target);
      } else if (type === Module2.H5G_UDLINK) {
        let { filename, obj_path } = this.get_external_link(fullpath);
        return new ExternalLink(filename, obj_path);
      } else if (type === Module2.H5G_TYPE) {
        return new Datatype(this.file_id, fullpath);
      }
      return null;
    }
    create_group(name, track_order = false) {
      Module2.create_group(this.file_id, this.path + "/" + name, track_order);
      return this.get(name);
    }
    create_dataset(args) {
      const { name, data, shape, dtype, maxshape, chunks, compression, compression_opts, track_order } = args;
      let metadata = dtype ? dtype_to_metadata(dtype) : guess_metadata(data);
      if (compression && !chunks) {
        throw new Error("cannot specify compression without chunks");
      }
      if (compression && metadata.vlen) {
        throw new Error("cannot specify compression with VLEN data");
      }
      if (!metadata.littleEndian) {
        throw new Error("create_dataset with big-endian dtype is not supported");
      }
      const { data: prepared_data, shape: guessed_shape, maxshape: final_maxshape } = prepare_data(data, metadata, shape, maxshape);
      const final_shape = shape?.map(BigInt) ?? guessed_shape;
      const final_chunks = chunks ? chunks.map(BigInt) : null;
      let compression_opts_out;
      let compression_id = 0;
      if (compression && typeof compression === "number") {
        if (typeof compression_opts === "undefined") {
          compression_id = 1;
          compression_opts_out = [compression];
        } else {
          compression_id = compression;
          compression_opts_out = typeof compression_opts === "number" ? [compression_opts] : compression_opts;
        }
      } else if (compression === "gzip") {
        compression_id = 1;
        if (compression_opts === void 0) {
          compression_opts_out = [4];
        } else {
          compression_opts_out = typeof compression_opts === "number" ? [compression_opts] : compression_opts;
        }
      } else {
        compression_id = 0;
        compression_opts_out = [];
      }
      const ds_metadata = {
        ...metadata,
        shape: final_shape,
        maxshape: final_maxshape,
        chunks: final_chunks,
        compression: compression_id,
        compression_opts: compression_opts_out,
        track_order: track_order ?? false
      };
      if (metadata.vlen) {
        Module2.create_vlen_str_dataset(this.file_id, this.path + "/" + name, prepared_data, ds_metadata);
      } else {
        let data_ptr = check_malloc(prepared_data.byteLength);
        try {
          Module2.HEAPU8.set(prepared_data, data_ptr);
          Module2.create_dataset(this.file_id, this.path + "/" + name, BigInt(data_ptr), ds_metadata);
        } finally {
          Module2._free(data_ptr);
        }
      }
      return this.get(name);
    }
    create_soft_link(target, name) {
      const link_name = this.path + "/" + name;
      return Module2.create_soft_link(this.file_id, target, link_name);
    }
    create_hard_link(target, name) {
      const link_name = this.path + "/" + name;
      return Module2.create_hard_link(this.file_id, target, link_name);
    }
    create_external_link(file_name, target, name) {
      const link_name = this.path + "/" + name;
      return Module2.create_external_link(this.file_id, file_name, target, link_name);
    }
    toString() {
      return `Group(file_id=${this.file_id}, path=${this.path})`;
    }
    paths() {
      return Module2.get_names(this.file_id, this.path, true);
    }
  };
  var File = class extends Group {
    constructor(filename, mode = "r", optionsOrTrackOrder = false) {
      let track_order;
      let libver;
      if (optionsOrTrackOrder !== null && typeof optionsOrTrackOrder === "object") {
        track_order = optionsOrTrackOrder.track_order ?? false;
        libver = optionsOrTrackOrder.libver;
      } else {
        track_order = optionsOrTrackOrder ?? false;
      }
      const access_mode = ACCESS_MODES[mode];
      const h5_mode = Module2[access_mode];
      let libver_low = -1;
      let libver_high = -1;
      if (libver) {
        if (Array.isArray(libver)) {
          libver_low = parseLibverString(libver[0]);
          libver_high = parseLibverString(libver[1]);
        } else {
          const ver = parseLibverString(libver);
          libver_low = ver;
          libver_high = ver;
        }
      }
      const file_id = Module2.open(filename, h5_mode, track_order, libver_low, libver_high);
      super(file_id, "/");
      this.filename = filename;
      this.mode = mode;
    }
    get libver() {
      const bounds = Module2.get_libver_bounds(this.file_id);
      return [convertToLibverString(bounds.low), convertToLibverString(bounds.high)];
    }
    flush() {
      Module2.flush(this.file_id);
    }
    start_swmr_write() {
      return Module2.H5Fstart_swmr_write(this.file_id);
    }
    close() {
      return Module2.close_file(this.file_id);
    }
  };
  var calculateHyperslabParams = (shape, ranges) => {
    const strides = shape.map((s, i) => BigInt(ranges?.[i]?.[2] ?? 1));
    const count = shape.map((s, i) => {
      const range_upper = ranges?.[i]?.[1] ?? s;
      const range_lower = ranges?.[i]?.[0] ?? 0;
      const high = range_upper < s ? range_upper : s;
      const low = range_lower > 0 ? range_lower : 0;
      const N = BigInt(high - low);
      const st = strides[i];
      return BigInt(N / st + (N % st + st - 1n) / st);
    });
    const offset = shape.map((s, i) => {
      const range_lower = ranges?.[i]?.[0] ?? 0;
      const low = range_lower > 0 ? range_lower : 0;
      return BigInt(s < low ? s : low);
    });
    return { strides, count, offset };
  };
  var Dataset = class extends HasAttrs {
    constructor(file_id, path) {
      super();
      this.path = path;
      this.file_id = file_id;
      this.type = OBJECT_TYPE.DATASET;
    }
    refresh() {
      const status = Module2.refresh_dataset(this.file_id, this.path);
      if (status < 0) {
        throw new Error(`Could not refresh. Error code: ${status}`);
      }
      delete this._metadata;
    }
    get metadata() {
      if (typeof this._metadata === "undefined") {
        this._metadata = Module2.get_dataset_metadata(this.file_id, this.path);
      }
      return this._metadata;
    }
    get dtype() {
      return metadata_to_dtype(this.metadata);
    }
    get shape() {
      return this.metadata.shape;
    }
    get filters() {
      return Module2.get_dataset_filters(this.file_id, this.path);
    }
    get value() {
      return this._value_getter(false);
    }
    get json_value() {
      return this._value_getter(true);
    }
    slice(ranges) {
      const metadata = this.metadata;
      const { shape } = metadata;
      if (!shape) {
        return null;
      }
      const { strides, count, offset } = calculateHyperslabParams(shape, ranges);
      const total_size = count.reduce((previous, current) => current * previous, 1n);
      const nbytes = metadata.size * Number(total_size);
      const data_ptr = check_malloc(nbytes);
      let processed;
      try {
        Module2.get_dataset_data(this.file_id, this.path, count, offset, strides, BigInt(data_ptr));
        let data = Module2.HEAPU8.slice(data_ptr, data_ptr + nbytes);
        processed = process_data(data, metadata, false);
      } finally {
        if (metadata.vlen || metadata.type === Module2.H5T_class_t.H5T_VLEN.value) {
          Module2.reclaim_vlen_memory_count(this.file_id, this.path, "", BigInt(data_ptr), count);
        }
        Module2._free(data_ptr);
      }
      return processed;
    }
    write_slice(ranges, data) {
      let metadata = this.metadata;
      if (!metadata.shape) {
        throw new Error("cannot write to a slice of an empty dataset");
      }
      if (metadata.vlen) {
        throw new Error("writing to a slice of vlen dtype is not implemented");
      }
      const { shape } = metadata;
      const { strides, count, offset } = calculateHyperslabParams(shape, ranges);
      const { data: prepared_data } = prepare_data(data, metadata, count);
      let data_ptr = check_malloc(prepared_data.byteLength);
      Module2.HEAPU8.set(prepared_data, data_ptr);
      try {
        Module2.set_dataset_data(this.file_id, this.path, count, offset, strides, BigInt(data_ptr));
      } finally {
        Module2._free(data_ptr);
      }
    }
    create_region_reference(ranges) {
      const metadata = this.metadata;
      if (!metadata.shape) {
        throw new Error("cannot create region reference from empty dataset");
      }
      const { shape } = metadata;
      const { strides, count, offset } = calculateHyperslabParams(shape, ranges);
      const ref_data = Module2.create_region_reference(this.file_id, this.path, count, offset, strides);
      return new RegionReference(ref_data);
    }
    to_array() {
      const { json_value, metadata } = this;
      const { shape } = metadata;
      if (!isIterable(json_value) || typeof json_value === "string" || shape === null) {
        return json_value;
      }
      let nested = create_nested_array(json_value, nestingShape(metadata));
      return nested;
    }
    resize(new_shape) {
      const result = Module2.resize_dataset(this.file_id, this.path, new_shape.map(BigInt));
      this._metadata = void 0;
      return result;
    }
    make_scale(scale_name = "") {
      Module2.set_scale(this.file_id, this.path, scale_name);
    }
    attach_scale(index, scale_dset_path) {
      Module2.attach_scale(this.file_id, this.path, scale_dset_path, index);
    }
    detach_scale(index, scale_dset_path) {
      Module2.detach_scale(this.file_id, this.path, scale_dset_path, index);
    }
    get_attached_scales(index) {
      return Module2.get_attached_scales(this.file_id, this.path, index);
    }
    get_scale_name() {
      return Module2.get_scale_name(this.file_id, this.path);
    }
    set_dimension_label(index, label) {
      Module2.set_dimension_label(this.file_id, this.path, index, label);
    }
    get_dimension_labels() {
      return Module2.get_dimension_labels(this.file_id, this.path);
    }
    _value_getter(json_compatible = false) {
      let metadata = this.metadata;
      if (!metadata.shape) {
        return null;
      }
      let nbytes = metadata.size * metadata.total_size;
      let data_ptr = check_malloc(nbytes);
      let processed;
      try {
        Module2.get_dataset_data(this.file_id, this.path, null, null, null, BigInt(data_ptr));
        let data = Module2.HEAPU8.slice(data_ptr, data_ptr + nbytes);
        processed = process_data(data, metadata, json_compatible);
      } finally {
        if (metadata.vlen) {
          Module2.reclaim_vlen_memory(this.file_id, this.path, "", BigInt(data_ptr));
        }
        Module2._free(data_ptr);
      }
      return processed;
    }
  };
  var DatasetRegion = class {
    constructor(source_dataset, region_reference) {
      this.source_dataset = source_dataset;
      this.region_reference = region_reference;
    }
    get metadata() {
      if (typeof this._metadata === "undefined") {
        this._metadata = Module2.get_region_metadata(this.source_dataset.file_id, this.region_reference.ref_data);
      }
      return this._metadata;
    }
    get value() {
      return this._value_getter(false);
    }
    _value_getter(json_compatible = false) {
      let metadata = this.metadata;
      if (!metadata.shape) {
        return null;
      }
      let nbytes = metadata.size * metadata.total_size;
      let data_ptr = check_malloc(nbytes);
      let processed;
      try {
        Module2.get_region_data(this.source_dataset.file_id, this.region_reference.ref_data, BigInt(data_ptr));
        let data = Module2.HEAPU8.slice(data_ptr, data_ptr + nbytes);
        processed = process_data(data, metadata, json_compatible);
      } finally {
        if (metadata.vlen) {
          Module2.reclaim_vlen_memory(this.source_dataset.file_id, this.source_dataset.path, "", BigInt(data_ptr));
        }
        Module2._free(data_ptr);
      }
      return processed;
    }
  };
  function create_nested_array(value, shape) {
    const total_length = value.length;
    const dims_product = shape.reduce((previous, current) => previous * current, 1);
    if (total_length !== dims_product) {
      console.warn(`shape product: ${dims_product} does not match length of flattened array: ${total_length}`);
    }
    let output = value;
    const subdims = shape.slice(1).reverse();
    for (let dim of subdims) {
      const new_output = [];
      const { length } = output;
      let cursor = 0;
      while (cursor < length) {
        new_output.push(output.slice(cursor, cursor += dim));
      }
      output = new_output;
    }
    return output;
  }
  var h5wasm = {
    File,
    Group,
    Dataset,
    Datatype,
    DatasetRegion,
    ready,
    ACCESS_MODES
  };
  var hdf5_hl_default = h5wasm;
  return __toCommonJS(hdf5_hl_exports);
})();

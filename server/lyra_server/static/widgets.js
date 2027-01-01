// Task #351: message widgets. Lazy: loaded only when a thread shows a widget message.
// The board draws the chrome (header, receipt strip, full view) outside the frame, so a widget cannot fake it. The
// author's HTML runs in widget-frame.html inside iframe sandbox="allow-scripts": an opaque origin, Lyra's frame CSP
// (no network, no forms, inline code only) and the board's frame-src 'self' (it cannot navigate itself away).
// Everything it learns or asks goes over one MessagePort handed over after a nonce handshake.
(function (root) {
  'use strict';

  const SVG = 'http://www.w3.org/2000/svg';
  const READY_MS = 5000;           // no hello by then: "This widget didn't start"
  const SLOW_MS = 30000;           // a pending action with no answer: offer Withdraw
  const APPLIED_MS = 6000;         // the Applied receipt fades back to the routing line
  const LOCAL_MAX = 8192;
  const UPDATING = 'This widget is updating. Try again in a moment.';          // saveLocal bytes kept per widget, in memory only
  const COLLAPSE_KEY = 'lyra.widgets.collapsed';
  // Task #356: float (desktop picture-in-picture, phone top dock), the Option A stage and the bridge's v2 parts.
  const FLOAT_RECT_PREFIX = 'lyra.widgets.floatRect.v1:'; // Task #396: per-widget floating rects in localStorage
  const FLOAT_RECT_LOCK = 'lyra.widgets.floatRect.v1';    // exclusive cross-tab lock & BroadcastChannel name
  const FLOAT_RECT_SEQ_KEY = 'lyra.widgets.floatRectSeq.v1'; // StorageArea visibility fence (not under FLOAT_RECT_PREFIX)
  const FLOAT_RECTS_MAX = 200;                            // bounded MRU entries across tabs
  const FLOAT_MIN = { w: 300, h: 200 };
  const DOCK_SHARE = 0.44;                    // the phone dock's share of the screen height
  const HEAD_INTERACTIVE_SEL = 'button, a, input, select, textarea, [role="button"], [role="menu"], [role="menuitem"], .lw-menu';
  const AV_PX = 64;                           // avatars reach a frame as 64 x 64 data: URIs only
  const CHAT_MAX = 300;                       // characters in one silent chat line
  // Task #382: host-proxied widget media transfer limits (aligned with settings.max_attachment_bytes).
  const MEDIA_MAX_ITEM = 10 * 1024 * 1024;
  const MEDIA_CONC = 4;
  const MEDIA_QUEUE_MAX = 32;
  const MEDIA_MIMES = new Set(['image/webp', 'image/png', 'image/jpeg', 'image/gif']);
  // Task #447: the shell's own digest (v) lets the browser keep it instead of asking on every open. It is kept with its
  // headers, so the policy it is served under is part of the address too (p): a change to either must be a new address.
  // test_task447_e2e.py names the right value when one of them changes.
  const SHELL_QUERY = '?v=7bbc85b5&p=e2a3dc94';
  // Verified bundles kept across reloads, per viewer.
  const BUNDLE_DB = 'lyra-widget-bundles-v1-';
  const BUNDLE_KEEP = { count: 32, bytes: 8 * 1024 * 1024, waitMs: 250 };
  // Task #454: what widgets save in this browser. One JSON map per viewer and widget; the total is over all of them.
  const STORE_PREFIX = 'lyra:wstore:v1:';
  const ISLAND_MAX = { json: 147456, calls: 20, callsMs: 10000, waitMs: 10000 };
  const STORE_MAX = { keyLength: 64, keys: 64, bytes: 64 * 1024, total: 1024 * 1024, calls: 300, callsMs: 10000 };
  const STORE_RESERVED = new Set(['__proto__', 'constructor', 'prototype']);
  const FRAME_CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; " +
    "font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'";
  // Chart tokens (validated: blue/red diverging pair against Lyra's card surface, both themes).
  const CHART = {
    light: { 'div-neg': '#ec4647', 'div-pos': '#257de0', 'div-mid': '#efefef',
      'seq-100': '#cce3fd', 'seq-200': '#9dc8f7', 'seq-300': '#6aabf1', 'seq-400': '#338ced', 'seq-500': '#2370cd', 'seq-600': '#1757ac', 'seq-700': '#0e3d7e' },
    dark: { 'div-neg': '#eb6263', 'div-pos': '#338ced', 'div-mid': '#383838',
      'seq-100': '#0e3d7e', 'seq-200': '#1757ac', 'seq-300': '#2370cd', 'seq-400': '#338ced', 'seq-500': '#519ced', 'seq-600': '#84b9f3', 'seq-700': '#cce3fd' },
  };
  // --lw-* name -> the board token it resolves from.
  const TOKENS = { bg: '--bg', surface: '--card', raised: '--raised', text: '--text', muted: '--muted', line: '--line',
    'line-strong': '--line-strong', accent: '--accent', 'accent-text': '--accent-text', 'primary-bg': '--btn-primary-bg',
    'primary-line': '--btn-primary-border', solid: '--btn-solid-bg', 'solid-text': '--btn-solid-text', ok: '--ok', warn: '--warn',
    bad: '--bad', focus: '--focus' };

  // The widget kit: optional classes an agent-written widget can use to look native. Values come from --lw-*.
  const KIT_CSS = [
    ':root{color-scheme:light dark}:root[data-capped="1"]{overflow:hidden}',
    '*,*::before,*::after{box-sizing:border-box}html,body{margin:0;background:transparent}',
    'body{font:14px/1.4 var(--lw-font);color:var(--lw-text);-webkit-font-smoothing:antialiased}',
    ':focus-visible,.lw-kbd-focus:focus{outline:2px solid var(--lw-focus);outline-offset:2px}body:focus,body:focus-visible{outline:none}.tnum{font-variant-numeric:tabular-nums}.muted{color:var(--lw-muted)}',
    '.lw-btn{font:inherit;font-size:.84rem;font-weight:600;min-height:32px;padding:0 .8rem;border-radius:var(--lw-radius);border:1px solid var(--lw-line-strong);',
    'background:var(--lw-raised);color:var(--lw-text);cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:.35rem;white-space:nowrap}',
    '.lw-btn:hover{background:color-mix(in srgb,var(--lw-text) 6%,var(--lw-raised))}',
    '.lw-btn.primary{background:var(--lw-primary-bg);border-color:var(--lw-primary-line);color:var(--lw-accent)}',
    '.lw-btn.solid{background:var(--lw-solid);border-color:transparent;color:var(--lw-solid-text)}',
    '.lw-btn[aria-busy="true"]{cursor:progress}.lw-btn[aria-busy="true"]::before{content:"";width:12px;height:12px;border-radius:50%;',
    'border:2px solid currentColor;border-right-color:transparent;animation:lw-spin .8s linear infinite}',
    '.lw-btn:disabled:not([aria-busy="true"]){opacity:.5;cursor:not-allowed}[data-pointer="coarse"] .lw-btn{min-height:44px}',
    '@keyframes lw-spin{to{transform:rotate(360deg)}}@media (prefers-reduced-motion:reduce){*{animation-duration:0s!important}}',
    '.lw-pills{display:flex;gap:.3rem;flex-wrap:wrap}',
    '.lw-pill{font:inherit;font-size:.78rem;font-weight:600;min-height:28px;padding:0 .65rem;border-radius:999px;border:1px solid var(--lw-line-strong);',
    'background:transparent;color:var(--lw-muted);cursor:pointer;white-space:nowrap}',
    '.lw-pill[aria-pressed="true"]{background:var(--lw-primary-bg);border-color:var(--lw-primary-line);color:var(--lw-accent)}',
    '[data-pointer="coarse"] .lw-pill{min-height:36px}',
    '.lw-input{font:inherit;font-size:.84rem;min-height:30px;padding:0 .6rem;border-radius:var(--lw-radius);border:1px solid var(--lw-line-strong);',
    'background:var(--lw-bg);color:var(--lw-text)}.lw-input::placeholder{color:var(--lw-muted)}',
    'input[type="range"].lw-range{-webkit-appearance:none;appearance:none;height:28px;background:transparent;margin:0}',
    '.lw-range::-webkit-slider-runnable-track{height:4px;border-radius:2px;background:linear-gradient(to right,var(--lw-accent) var(--fill,50%),var(--lw-line-strong) var(--fill,50%))}',
    '.lw-range::-webkit-slider-thumb{-webkit-appearance:none;width:18px;height:18px;margin-top:-7px;border-radius:50%;background:var(--lw-raised);',
    'border:2px solid var(--lw-accent);box-shadow:0 1px 2px rgba(0,0,0,.25)}',
    '.lw-range::-moz-range-track{height:4px;border-radius:2px;background:var(--lw-line-strong)}.lw-range::-moz-range-progress{height:4px;background:var(--lw-accent)}',
    '.lw-range::-moz-range-thumb{width:16px;height:16px;border-radius:50%;background:var(--lw-raised);border:2px solid var(--lw-accent)}',
    '[data-pointer="coarse"] .lw-range::-webkit-slider-thumb{width:26px;height:26px;margin-top:-11px}',
    '.lw-table{border-collapse:separate;border-spacing:0;width:100%;font-size:.84rem}',
    '.lw-table th{text-align:left;font-size:.74rem;font-weight:650;color:var(--lw-muted);padding:.35rem .5rem;border-bottom:1px solid var(--lw-line-strong);white-space:nowrap}',
    '.lw-table td{padding:.32rem .5rem;border-bottom:1px solid var(--lw-line)}.lw-table .num{text-align:right;font-variant-numeric:tabular-nums}',
    'html.lw-panning,html.lw-panning *{cursor:grabbing!important;user-select:none!important}',
    ':root{--comment-amber:light-dark(#FFEDAF,#51411B);--comment-peach:light-dark(#FFDDC2,#5B3924);--comment-rose:light-dark(#FAD8E4,#593044);--comment-lilac:light-dark(#E5DEFF,#43355E);--comment-sky:light-dark(#D0E9FF,#234463);--comment-mint:light-dark(#CAEFDD,#1E483D);--comment-amber-bar:light-dark(#D89A00,#F0B429);--comment-peach-bar:light-dark(#E07A3C,#F59E6B);--comment-rose-bar:light-dark(#D6457A,#F07AA0);--comment-lilac-bar:light-dark(#7C5CE6,#A996FF);--comment-sky-bar:light-dark(#2F7FD6,#6CB4F5);--comment-mint-bar:light-dark(#22946B,#4FC79A)}',
    ...['amber','peach','rose','lilac','sky','mint'].flatMap((c) => [
      `::highlight(lyra-comment-${c}){background-color:var(--comment-${c});color:var(--lw-text);text-decoration:underline solid var(--comment-${c}-bar) 1.5px;text-underline-offset:2px}`,
      `::highlight(lyra-comment-${c}-deep){background-color:color-mix(in srgb,var(--comment-${c}),var(--comment-${c}-bar) 16%);color:var(--lw-text);text-decoration:underline solid var(--comment-${c}-bar) 1.5px;text-underline-offset:2px}`,
      `::highlight(lyra-comment-${c}-hover){background-color:color-mix(in srgb,var(--comment-${c}),var(--comment-${c}-bar) 16%);color:var(--lw-text);text-decoration:underline solid var(--comment-${c}-bar) 2px;text-underline-offset:2px}`,
      `::highlight(lyra-comment-${c}-active){background-color:color-mix(in srgb,var(--comment-${c}),var(--comment-${c}-bar) 26%);color:var(--lw-text);text-decoration:underline solid var(--comment-${c}-bar) 2px;text-underline-offset:2px}`,
      `::highlight(lyra-comment-${c}-draft){background-color:color-mix(in srgb,var(--comment-${c}),var(--comment-${c}-bar) 26%);color:var(--lw-text);text-decoration:underline dashed var(--comment-${c}-bar) 2px;text-underline-offset:2px}`,
      `::highlight(lyra-comment-${c}-under){text-decoration:underline solid var(--comment-${c}-bar) 1.5px;text-underline-offset:2px}`,
      `a::highlight(lyra-comment-${c}){color:var(--lw-accent)}`,
      `svg ::highlight(lyra-comment-${c}),svg ::highlight(lyra-comment-${c}-deep),svg ::highlight(lyra-comment-${c}-hover),svg ::highlight(lyra-comment-${c}-active),svg ::highlight(lyra-comment-${c}-draft),svg ::highlight(lyra-comment-${c}-under){text-decoration:none}`,
    ]),
  ].join('');

  // The bridge runs first inside the frame (its source is injected as text, with the nonce as its argument). Before any
  // author code runs it takes its own references to every built-in it relies on, so author code that runs later can
  // neither intercept the handshake, borrow the port, fake a gesture nor read the nonce:
  //  - the handshake listener is registered first, in the capture phase, and stops the event reaching anyone else;
  //  - events, ports and messages are read through cached getters and called with a cached Reflect.apply;
  //  - its own <script> element is removed before the author's HTML is parsed.
  // It never sees another viewer's private state: the host only ever has this viewer's.
  // Task #356: FEAT says which v2 parts this host offers this frame ({ avatars, chat, float }); author code feature-detects
  // LyraWidget.avatars and LyraWidget.chat, which exist only when offered.
  function bridge(NONCE, FEAT) {
    'use strict';
    const apply = Reflect.apply;
    const desc = (proto, name) => Object.getOwnPropertyDescriptor(proto, name);
    const descWalk = (proto, name) => {
      let cur = proto;
      while (cur) { const d = desc(cur, name); if (d) return d; cur = Object.getPrototypeOf(cur); }
      return null;
    };
    const on = EventTarget.prototype.addEventListener, off = EventTarget.prototype.removeEventListener;
    const stopNow = Event.prototype.stopImmediatePropagation, prevent = Event.prototype.preventDefault;
    const evSource = desc(MessageEvent.prototype, 'source').get, evData = desc(MessageEvent.prototype, 'data').get;
    const evPorts = desc(MessageEvent.prototype, 'ports').get;
    const evKey = desc(KeyboardEvent.prototype, 'key').get, evTarget = desc(Event.prototype, 'target').get;
    const evType = desc(Event.prototype, 'type').get;
    const evCode = desc(KeyboardEvent.prototype, 'code').get, evAlt = desc(KeyboardEvent.prototype, 'altKey').get;
    const evMeta = desc(KeyboardEvent.prototype, 'metaKey').get, evCtrl = desc(KeyboardEvent.prototype, 'ctrlKey').get;
    const evShift = desc(KeyboardEvent.prototype, 'shiftKey').get, evComp = desc(KeyboardEvent.prototype, 'isComposing').get;
    const evRep = desc(KeyboardEvent.prototype, 'repeat').get;
    const evKeyCode = (descWalk(KeyboardEvent.prototype, 'keyCode') || {}).get;
    const symIter = typeof Symbol === 'function' ? Symbol.iterator : null;
    const evButton = desc(MouseEvent.prototype, 'button').get;
    const meMeta = (desc(MouseEvent.prototype, 'metaKey') || {}).get, meCtrl = (desc(MouseEvent.prototype, 'ctrlKey') || {}).get;
    const evButtons = desc(MouseEvent.prototype, 'buttons').get;
    const evScreenX = desc(MouseEvent.prototype, 'screenX').get;
    const evScreenY = desc(MouseEvent.prototype, 'screenY').get;
    const evClientX = desc(MouseEvent.prototype, 'clientX').get;
    const evClientY = desc(MouseEvent.prototype, 'clientY').get;
    const abs = Math.abs;
    const peProto = typeof PointerEvent === 'function' ? PointerEvent.prototype : MouseEvent.prototype;
    const evPointerId = (desc(peProto, 'pointerId') || {}).get;
    const evPointerType = (desc(peProto, 'pointerType') || {}).get;
    const setCap = Element.prototype.setPointerCapture;
    const relCap = Element.prototype.releasePointerCapture;
    const nodeType = (desc(Node.prototype, 'nodeType') || {}).get;
    const parentEl = (desc(Node.prototype, 'parentElement') || {}).get;
    const clAdd = DOMTokenList.prototype.add, clRem = DOMTokenList.prototype.remove;
    const elClassList = (desc(Element.prototype, 'classList') || {}).get;
    const docHidden = (desc(Document.prototype, 'hidden') || {}).get;
    const evPrevented = desc(Event.prototype, 'defaultPrevented').get;
    const evInit = Event.prototype.initEvent, evNew = Document.prototype.createEvent, dispatch = EventTarget.prototype.dispatchEvent;
    const post = MessagePort.prototype.postMessage, start = MessagePort.prototype.start;
    const up = window.parent, upPost = up.postMessage.bind(up);
    const ua = navigator.userActivation || null;
    const uaGet = ua && (desc(Object.getPrototypeOf(ua), 'isActive') || {}).get;
    const RO = ResizeObserver, raf = requestAnimationFrame.bind(window), caf = cancelAnimationFrame.bind(window);
    const isFiniteNum = Number.isFinite, isSafeInt = Number.isSafeInteger, freeze = Object.freeze, parse = JSON.parse, stringify = JSON.stringify;
    const nowMs = Date.now;
    const BlobCtor = window.Blob;
    const createObjUrl = URL.createObjectURL.bind(URL), revokeObjUrl = URL.revokeObjectURL.bind(URL);
    const ArrayBuf = ArrayBuffer;
    const abByteLen = (desc(ArrayBuf.prototype, 'byteLength') || {}).get;
    const docActiveEl = (desc(Document.prototype, 'activeElement') || {}).get;
    const elShadowRoot = (descWalk(Element.prototype, 'shadowRoot') || {}).get;
    const srProto = typeof ShadowRoot === 'function' ? ShadowRoot.prototype : null;
    const srActiveEl = srProto ? (descWalk(srProto, 'activeElement') || {}).get : null;
    const isProtoOf = Object.prototype.isPrototypeOf;
    const htmlProto = typeof HTMLElement === 'function' ? HTMLElement.prototype : null;
    const svgProto = typeof SVGElement === 'function' ? SVGElement.prototype : null;
    const mathProto = typeof MathMLElement === 'function' ? MathMLElement.prototype : null;
    const htmlFocus = htmlProto ? htmlProto.focus : null;
    const htmlBlur = htmlProto ? htmlProto.blur : null;
    const svgFocus = svgProto ? svgProto.focus : null;
    const mathFocus = mathProto ? mathProto.focus : null;
    const winFocus = typeof window.focus === 'function' ? window.focus.bind(window) : null;
    const elClosest = Element.prototype.closest;
    const docQuery = Document.prototype.querySelector;
    const docQueryAll = Document.prototype.querySelectorAll;
    const docById = Document.prototype.getElementById, nodeHas = Node.prototype.contains;
    const getCS = typeof window.getComputedStyle === 'function' ? window.getComputedStyle.bind(window) : null;
    const elRects = Element.prototype.getClientRects, elRect = Element.prototype.getBoundingClientRect;
    const elGetAttr = Element.prototype.getAttribute;
    const elMatches = Element.prototype.matches;
    const docCreateEl = Document.prototype.createElement;
    const nodeAppend = Node.prototype.appendChild;
    const nodeRemoveChild = Node.prototype.removeChild;
    const nodeTextDesc = desc(Node.prototype, 'textContent');
    const nodeTextGet = nodeTextDesc && nodeTextDesc.get;
    const nodeTextSet = nodeTextDesc && nodeTextDesc.set;
    const nodeParentGet = (desc(Node.prototype, 'parentNode') || {}).get;
    const elLastChildGet = (desc(Element.prototype, 'lastElementChild') || {}).get;
    const elSetAttr = Element.prototype.setAttribute;
    const elRemAttr = Element.prototype.removeAttribute;
    const elRemove = Element.prototype.remove;
    const htmlStyleGet = htmlProto ? (desc(htmlProto, 'style') || {}).get : null;
    const svgStyleGet = svgProto ? (desc(svgProto, 'style') || {}).get : null;
    const mathStyleGet = mathProto ? (desc(mathProto, 'style') || {}).get : null;
    const styleProto = typeof HTMLStyleElement === 'function' ? HTMLStyleElement.prototype : null;
    const styleDisDesc = styleProto ? desc(styleProto, 'disabled') : null;
    const styleDisGet = styleDisDesc && styleDisDesc.get, styleDisSet = styleDisDesc && styleDisDesc.set;
    const cssProto = typeof CSSStyleDeclaration === 'function' ? CSSStyleDeclaration.prototype : null;
    const cssGetVal = cssProto ? cssProto.getPropertyValue : null;
    const cssGetPri = cssProto ? cssProto.getPropertyPriority : null;
    const cssSetProp = cssProto ? cssProto.setProperty : null;
    const cssRemProp = cssProto ? cssProto.removeProperty : null;
    const cssItem = cssProto ? cssProto.item : null;
    const cssLenGet = cssProto ? (desc(cssProto, 'length') || {}).get : null;
    const MO = typeof MutationObserver === 'function' ? MutationObserver : null;
    const moObserve = MO ? MO.prototype.observe : null;
    const moDisconnect = MO ? MO.prototype.disconnect : null;
    const moTakeRecords = MO ? MO.prototype.takeRecords : null;
    const mrProto = typeof MutationRecord === 'function' ? MutationRecord.prototype : null;
    const mrTypeGet = mrProto ? (desc(mrProto, 'type') || {}).get : null;
    const mrTargetGet = mrProto ? (desc(mrProto, 'target') || {}).get : null;
    const arrSort = Array.prototype.sort;
    const docCmpPos = Node.prototype.compareDocumentPosition;
    const inputProto = typeof HTMLInputElement === 'function' ? HTMLInputElement.prototype : null;
    const inputFormGet = inputProto ? (desc(inputProto, 'form') || {}).get : null;
    const inputCheckedGet = inputProto ? (desc(inputProto, 'checked') || {}).get : null;
    const htmlTabDesc = htmlProto ? desc(htmlProto, 'tabIndex') : null;
    const htmlTabGet = htmlTabDesc && htmlTabDesc.get, htmlTabSet = htmlTabDesc && htmlTabDesc.set;
    const svgTabDesc = svgProto ? desc(svgProto, 'tabIndex') : null;
    const svgTabGet = svgTabDesc && svgTabDesc.get;
    const mathTabDesc = mathProto ? desc(mathProto, 'tabIndex') : null;
    const mathTabGet = mathTabDesc && mathTabDesc.get;
    const htmlEditableGet = htmlProto ? (desc(htmlProto, 'isContentEditable') || {}).get : null;
    const INT_RE = /^\s*[+-]?\d+/;
    const mapGet = Map.prototype.get, mapSet = Map.prototype.set, mapDel = Map.prototype.delete;
    const mapKeys = Map.prototype.keys, mapClear = Map.prototype.clear;
    const mapSize = (desc(Map.prototype, 'size') || {}).get;
    const iterNext = Object.getPrototypeOf(new Map().keys()).next;
    const arrIsArray = Array.isArray, reTest = RegExp.prototype.test;
    const objAssign = Object.assign;
    const strSlice = String.prototype.slice, strTrim = String.prototype.trim;
    const arrPush = Array.prototype.push, arrShift = Array.prototype.shift;
    const arrIndexOf = Array.prototype.indexOf, arrSplice = Array.prototype.splice;
    const Prom = Promise, promThen = Prom.prototype.then;
    const promResolve = Prom.resolve.bind(Prom), promReject = Prom.reject.bind(Prom);
    const setTimer = typeof window.setTimeout === 'function' ? window.setTimeout.bind(window) : null;
    const clearTimer = typeof window.clearTimeout === 'function' ? window.clearTimeout.bind(window) : null;
    const docGetSel = typeof document.getSelection === 'function' ? document.getSelection.bind(document) : null;
    const docCreateTW = typeof document.createTreeWalker === 'function' ? document.createTreeWalker.bind(document) : null;
    const docCreateRange = typeof document.createRange === 'function' ? document.createRange.bind(document) : null;
    const docCaretPos = typeof document.caretPositionFromPoint === 'function' ? document.caretPositionFromPoint.bind(document) : null;
    const docCaretRange = typeof document.caretRangeFromPoint === 'function' ? document.caretRangeFromPoint.bind(document) : null;
    const selProto = typeof Selection === 'function' ? Selection.prototype : null;
    const selRangeCount = selProto ? (desc(selProto, 'rangeCount') || {}).get : null;
    const selCollapsed = selProto ? (desc(selProto, 'isCollapsed') || {}).get : null;
    const selGetRange = selProto ? selProto.getRangeAt : null;
    const rngProto = typeof Range === 'function' ? Range.prototype : null;
    const rngStartC = rngProto ? (descWalk(rngProto, 'startContainer') || {}).get : null;
    const rngEndC = rngProto ? (descWalk(rngProto, 'endContainer') || {}).get : null;
    const rngStartO = rngProto ? (descWalk(rngProto, 'startOffset') || {}).get : null;
    const rngEndO = rngProto ? (descWalk(rngProto, 'endOffset') || {}).get : null;
    const rngCollapsed = rngProto ? (descWalk(rngProto, 'collapsed') || {}).get : null;
    const rngSetStart = rngProto ? rngProto.setStart : null;
    const rngSetEnd = rngProto ? rngProto.setEnd : null;
    const rngClone = rngProto ? rngProto.cloneRange : null;
    const rngCloneContents = rngProto ? rngProto.cloneContents : null;
    const rngRect = rngProto ? rngProto.getBoundingClientRect : null;
    const rngRects = rngProto ? rngProto.getClientRects : null;
    const rngInRange = rngProto ? rngProto.isPointInRange : null;
    const twNext = typeof TreeWalker === 'function' ? TreeWalker.prototype.nextNode : null;
    const nodeValGet = (desc(Node.prototype, 'nodeValue') || {}).get;
    const nodeConnGet = (desc(Node.prototype, 'isConnected') || {}).get;
    const elPrevSibGet = (desc(Element.prototype, 'previousElementSibling') || {}).get;
    const elQuery = Element.prototype.querySelector;
    const elIntoView = Element.prototype.scrollIntoView;
    const htmlClick = htmlProto ? htmlProto.click : null;
    const fragQueryAll = typeof DocumentFragment === 'function' ? DocumentFragment.prototype.querySelectorAll : null;
    const CSS_HL = (window.CSS && window.CSS.highlights) || null;
    const HL_Ctor = typeof window.Highlight === 'function' ? window.Highlight : null;
    const hlAdd = HL_Ctor ? HL_Ctor.prototype.add : null;
    const hlPriSet = HL_Ctor ? (desc(HL_Ctor.prototype, 'priority') || {}).set : null;
    const hlMapSet = CSS_HL && typeof CSS_HL.set === 'function' ? CSS_HL.set.bind(CSS_HL) : null;
    const hlMapDel = CSS_HL && typeof CSS_HL.delete === 'function' ? CSS_HL.delete.bind(CSS_HL) : null;
    const strReplace = String.prototype.replace, strIdxOf = String.prototype.indexOf;
    const strLower = String.prototype.toLowerCase;
    const arrFrom = Array.from, arrJoin = Array.prototype.join;
    const setAdd = Set.prototype.add, setHas = Set.prototype.has, setDel = Set.prototype.delete, setClear = Set.prototype.clear;
    const setForEach = Set.prototype.forEach;
    const setSize = (desc(Set.prototype, 'size') || {}).get;
    const MapCtor = Map, SetCtor = Set;
    const cmtColors = freeze(['amber', 'peach', 'rose', 'lilac', 'sky', 'mint']);
    const cmtColorSet = new Set(cmtColors);
    const EXCL_SEL = 'input,textarea,select,option,canvas,[contenteditable]:not([contenteditable="false"])';
    const SKIP_SEL = 'script,style,noscript,template,title,.katex-mathml,' + EXCL_SEL;
    const INTERACTIVE_SEL = 'a[href],button,input,select,textarea,summary,label,[role="button"],[role="link"],[role="tab"],[role="menuitem"],[role="option"]';
    const BLOCK_RE = /^(?:P|DIV|LI|TR|TD|TH|DT|DD|H[1-6]|SECTION|ARTICLE|HEADER|FOOTER|NAV|ASIDE|MAIN|BLOCKQUOTE|PRE|FIGCAPTION|CAPTION|SUMMARY|DETAILS|HR|BR|TEXT|TSPAN)$/;
    const WS_RE = /\s+/g;
    const WS_ONE_RE = /\s/;
    const MAX_Q = 500, MAX_CTX = 32, MAX_SEC = 80;
    const cmtElOf = (n) => (!n ? null : (apply(nodeType, n, []) === 1 ? n : (parentEl ? apply(parentEl, n, []) : n.parentElement)));
    const cmtTag = (el) => (el && el.tagName ? String(el.tagName) : '');
    const cmtNorm = (s) => apply(strTrim, apply(strReplace, String(s == null ? '' : s), [WS_RE, ' ']), []);
    const cmtIsConn = (n) => !!(n && (!nodeConnGet || apply(nodeConnGet, n, [])));
    const cmtCleanQuote = (s) => {
      const t = cmtNorm(s);
      if (!t) return '';
      return t.length <= MAX_Q ? t : apply(strTrim, apply(strSlice, t, [0, MAX_Q]), []);
    };
    const cmtRectJson = (r) => ({ left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height });
    const cmtDetectSection = (el) => {
      let cur = el;
      let steps = 0;
      while (cur && cur !== document.body && cur !== document.documentElement && steps++ < 40) {
        if (elMatches && apply(elMatches, cur, ['[role="tabpanel"]'])) {
          const lb = elGetAttr && apply(elGetAttr, cur, ['aria-labelledby']);
          if (lb && docQuery) {
            const ids = lb.split(/\s+/);
            const parts = [];
            for (let i = 0; i < ids.length; i++) {
              if (!ids[i]) continue;
              const lblEl = document.getElementById(ids[i]);
              if (lblEl) apply(arrPush, parts, [cmtNorm(nodeTextGet ? apply(nodeTextGet, lblEl, []) : lblEl.textContent)]);
            }
            const joined = cmtNorm(apply(arrJoin, parts, [' ']));
            if (joined) return apply(strSlice, joined, [0, MAX_SEC]);
          }
          const al = elGetAttr && apply(elGetAttr, cur, ['aria-label']);
          if (al && cmtNorm(al)) return apply(strSlice, cmtNorm(al), [0, MAX_SEC]);
          const pid = elGetAttr && apply(elGetAttr, cur, ['id']);
          if (pid && docQuery) {
            try {
              const tab = apply(docQuery, document, ['[role="tab"][aria-controls="' + pid.replace(/"/g, '\\"') + '"]']);
              if (tab) {
                const tt = cmtNorm(nodeTextGet ? apply(nodeTextGet, tab, []) : tab.textContent);
                if (tt) return apply(strSlice, tt, [0, MAX_SEC]);
              }
            } catch (_e) {}
          }
        }
        const tag = cmtTag(cur);
        if (tag === 'DETAILS' && elQuery) {
          const sum = apply(elQuery, cur, [':scope > summary']);
          if (sum) {
            const st = cmtNorm(nodeTextGet ? apply(nodeTextGet, sum, []) : sum.textContent);
            if (st) return apply(strSlice, st, [0, MAX_SEC]);
          }
        }
        if ((tag === 'SECTION' || tag === 'ARTICLE' || (elGetAttr && (apply(elGetAttr, cur, ['data-tab']) != null || apply(elGetAttr, cur, ['data-panel']) != null || apply(elGetAttr, cur, ['data-section']) != null)))) {
          const dataLbl = elGetAttr && (apply(elGetAttr, cur, ['aria-label']) || apply(elGetAttr, cur, ['data-section']) || apply(elGetAttr, cur, ['data-tab']) || apply(elGetAttr, cur, ['data-panel']));
          if (elQuery) {
            const hd = apply(elQuery, cur, ['h1,h2,h3,h4']);
            if (hd) {
              const ht = cmtNorm(nodeTextGet ? apply(nodeTextGet, hd, []) : hd.textContent);
              if (ht) return apply(strSlice, ht, [0, MAX_SEC]);
            }
          }
          if (dataLbl && cmtNorm(dataLbl)) return apply(strSlice, cmtNorm(dataLbl), [0, MAX_SEC]);
        }
        cur = parentEl ? apply(parentEl, cur, []) : cur.parentElement;
      }
      if (el && elPrevSibGet) {
        let p = el;
        let upSteps = 0;
        while (p && p !== document.body && upSteps++ < 12) {
          let sib = apply(elPrevSibGet, p, []);
          let sSteps = 0;
          while (sib && sSteps++ < 24) {
            if (elMatches && apply(elMatches, sib, ['h1,h2,h3,h4'])) {
              const st = cmtNorm(nodeTextGet ? apply(nodeTextGet, sib, []) : sib.textContent);
              if (st) return apply(strSlice, st, [0, MAX_SEC]);
            }
            sib = apply(elPrevSibGet, sib, []);
          }
          p = parentEl ? apply(parentEl, p, []) : p.parentElement;
        }
      }
      return null;
    };
    const cmtBlockOf = (n) => {
      let cur = cmtElOf(n);
      while (cur && cur !== document.body) {
        if (apply(reTest, BLOCK_RE, [cmtTag(cur)])) return cur;
        cur = parentEl ? apply(parentEl, cur, []) : cur.parentElement;
      }
      return document.body;
    };
    const cmtBuildIndex = () => {
      const nodes = [], offsets = [], chars = [], seps = [];
      if (!document.body || !docCreateTW) return { full: '', nodes, offsets, seps };
      const tw = docCreateTW(document.body, 4 /* SHOW_TEXT */);
      let prevBlock = null, lastSp = true;
      let nd;
      while ((nd = apply(twNext, tw, []))) {
        const val = nodeValGet ? apply(nodeValGet, nd, []) : nd.nodeValue;
        if (!val) continue;
        const p = parentEl ? apply(parentEl, nd, []) : nd.parentElement;
        if (p && elClosest && apply(elClosest, p, [SKIP_SEL])) continue;
        const blk = cmtBlockOf(nd);
        if (prevBlock && blk !== prevBlock && !lastSp) {
          apply(arrPush, chars, [' ']);
          apply(arrPush, nodes, [nd]);
          apply(arrPush, offsets, [0]);
          apply(arrPush, seps, [true]);
          lastSp = true;
        }
        prevBlock = blk;
        for (let i = 0; i < val.length; i++) {
          const ch = val[i];
          if (apply(reTest, WS_ONE_RE, [ch])) {
            if (!lastSp) {
              apply(arrPush, chars, [' ']);
              apply(arrPush, nodes, [nd]);
              apply(arrPush, offsets, [i]);
              apply(arrPush, seps, [false]);
              lastSp = true;
            }
          } else {
            apply(arrPush, chars, [ch]);
            apply(arrPush, nodes, [nd]);
            apply(arrPush, offsets, [i]);
            apply(arrPush, seps, [false]);
            lastSp = false;
          }
        }
      }
      while (chars.length && seps[chars.length - 1]) {
        chars.pop(); nodes.pop(); offsets.pop(); seps.pop();
      }
      return { full: apply(arrJoin, chars, ['']), nodes, offsets, seps };
    };
    const cmtAnchorIndex = (full, q, data) => {
      if (!q) return -1;
      const before = cmtNorm(data && data.quote_prefix);
      const after = cmtNorm(data && data.quote_suffix);
      let best = -1, hits = [], nth = 0;
      for (let i = apply(strIdxOf, full, [q]); i >= 0; i = apply(strIdxOf, full, [q, i + 1])) {
        let l = 0, r = 0;
        while (l < before.length && before[before.length - 1 - l] === full[i - 1 - l]) l++;
        while (r < after.length && after[r] === full[i + q.length + r]) r++;
        if (l + r > best) { best = l + r; hits = []; }
        if (l + r === best) apply(arrPush, hits, [{ i, nth }]);
        nth++;
      }
      if (hits.length === 1) return hits[0].i;
      const occ = data && data.quote_occurrence;
      if (isSafeInt(occ)) {
        for (let k = 0; k < hits.length; k++) if (hits[k].nth === occ) return hits[k].i;
      }
      return -1;
    };
    const cmtRangeFromIndex = (idxObj, from, len) => {
      if (!docCreateRange || from < 0 || len <= 0 || from + len > idxObj.nodes.length) return null;
      let s = from, e = from + len - 1;
      while (s <= e && idxObj.seps[s]) s++;
      while (e >= s && idxObj.seps[e]) e--;
      if (s > e) return null;
      const sn = idxObj.nodes[s], so = idxObj.offsets[s];
      const en = idxObj.nodes[e], eo = idxObj.offsets[e] + 1;
      if (!cmtIsConn(sn) || !cmtIsConn(en)) return null;
      const rng = docCreateRange();
      try {
        apply(rngSetStart, rng, [sn, so]);
        apply(rngSetEnd, rng, [en, eo]);
      } catch (_e) { return null; }
      rng.from = s; rng.to = e + 1;
      return rng;
    };
    const cmtExtractSel = () => {
      if (!docGetSel || !selRangeCount || !selCollapsed || !selGetRange) return null;
      const sel = docGetSel();
      if (!sel || apply(selCollapsed, sel, []) || apply(selRangeCount, sel, []) < 1) return null;
      let rng;
      try { rng = apply(selGetRange, sel, [0]); } catch (_e) { return null; }
      if (!rng || (rngCollapsed && apply(rngCollapsed, rng, []))) return null;
      const sc = apply(rngStartC, rng, []), ec = apply(rngEndC, rng, []);
      const sEl = cmtElOf(sc), eEl = cmtElOf(ec);
      if (!sEl || !eEl) return null;
      if (elClosest && (apply(elClosest, sEl, [EXCL_SEL]) || apply(elClosest, eEl, [EXCL_SEL]))) return null;
      let txt = '';
      if (rngCloneContents) {
        try {
          const frag = apply(rngCloneContents, rng, []);
          if (frag && fragQueryAll) {
            const bad = apply(fragQueryAll, frag, ['script,style,.katex-mathml']);
            for (let i = 0; i < bad.length; i++) if (bad[i].remove) bad[i].remove();
          }
          txt = cmtCleanQuote(nodeTextGet ? apply(nodeTextGet, frag, []) : frag.textContent);
        } catch (_e) { txt = cmtCleanQuote(String(rng)); }
      } else {
        txt = cmtCleanQuote(String(rng));
      }
      if (!txt) return null;
      let prefix = '', suffix = '', occurrence = 0;
      const idxObj = cmtBuildIndex();
      let at = cmtAnchorIndex(idxObj.full, txt, {});
      if (at < 0) {
        // Compute exact character offset of selection start in normalized text index.
        const so = apply(rngStartO, rng, []);
        let est = 0;
        for (let k = 0; k < idxObj.nodes.length; k++) {
          if (idxObj.nodes[k] === sc && idxObj.offsets[k] >= so) { est = k; break; }
        }
        const tryAt = apply(strIdxOf, idxObj.full, [txt, Math.max(0, est - 2)]);
        at = tryAt >= 0 ? tryAt : est;
      } else {
        const so = apply(rngStartO, rng, []);
        let est = -1;
        for (let k = 0; k < idxObj.nodes.length; k++) {
          if (idxObj.nodes[k] === sc && idxObj.offsets[k] >= so) { est = k; break; }
        }
        if (est >= 0) {
          const near = apply(strIdxOf, idxObj.full, [txt, Math.max(0, est - 2)]);
          if (near >= 0) at = near;
        }
      }
      if (at >= 0) {
        prefix = apply(strSlice, idxObj.full, [Math.max(0, at - MAX_CTX), at]);
        suffix = apply(strSlice, idxObj.full, [at + txt.length, at + txt.length + MAX_CTX]);
        occurrence = 0;
        for (let i = apply(strIdxOf, idxObj.full, [txt]); i >= 0 && i < at; i = apply(strIdxOf, idxObj.full, [txt, i + 1])) occurrence++;
      }
      const r = apply(rngRect, rng, []);
      const rawRects = apply(arrFrom, Array, [apply(rngRects, rng, [])]);
      const rs = [];
      for (let i = 0; i < rawRects.length; i++) {
        const b = rawRects[i];
        if (b.width > 0 || b.height > 0) apply(arrPush, rs, [cmtRectJson(b)]);
      }
      return {
        quote: txt, prefix, suffix, occurrence,
        section: cmtDetectSection(sEl),
        rect: cmtRectJson(r),
        rects: rs,
      };
    };
    let cmtItems = [], cmtRanges = new Map(), cmtPainted = new Set(), cmtHover = null;
    let cmtStatesSig = '', cmtMO = null, cmtMoTimer = 0, cmtMoDelay = 150, cmtSelTimer = 0, cmtHadSel = false, cmtLastSelSig = '';
    let cmtHoverTimer = 0;
    const cmtSize = (m) => m.range.to - m.range.from;
    const cmtInner = (a, b) => cmtSize(a) - cmtSize(b) || b.n - a.n;
    const cmtVis = (rng) => {
      if (!rng || !cmtIsConn(apply(rngStartC, rng, [])) || (rngCollapsed && apply(rngCollapsed, rng, []))) return 'missing';
      const rects = apply(rngRects, rng, []);
      let any = false;
      for (let i = 0; i < rects.length; i++) {
        if (rects[i].width > 0 && rects[i].height > 0) { any = true; break; }
      }
      if (!any) return 'hidden';
      const el = cmtElOf(apply(rngStartC, rng, []));
      if (el && getCS) {
        const cs = getCS(el);
        if (cs && cs.visibility === 'hidden') return 'hidden';
      }
      return 'shown';
    };
    const cmtEmitStates = () => {
      const states = Object.create(null);
      const parts = [];
      for (let i = 0; i < cmtItems.length; i++) {
        const it = cmtItems[i];
        if (it.draft) continue;
        const st = cmtVis(apply(mapGet, cmtRanges, [it.n]));
        states[String(it.n)] = st;
        apply(arrPush, parts, [it.n + ':' + st]);
      }
      const sig = apply(arrJoin, parts, [',']);
      if (sig !== cmtStatesSig) {
        cmtStatesSig = sig;
        if (port) send({ type: 'lw:comments-at', states });
      }
    };
    const cmtPaint = () => {
      if (!CSS_HL || !HL_Ctor || !hlMapSet || !hlMapDel) return;
      const list = [];
      for (let i = 0; i < cmtItems.length; i++) {
        const it = cmtItems[i];
        const rng = apply(mapGet, cmtRanges, [it.n]);
        if (!rng || !cmtIsConn(apply(rngStartC, rng, [])) || (rngCollapsed && apply(rngCollapsed, rng, []))) continue;
        apply(arrPush, list, [{ n: it.n, range: rng, color: it.color, on: it.on || '' }]);
      }
      apply(arrSort, list, [(a, b) => (b.on ? 1 : 0) - (a.on ? 1 : 0) || cmtInner(a, b)]);
      const cuts = new Map();
      for (let i = 0; i < list.length; i++) {
        const r = list[i].range;
        apply(mapSet, cuts, [r.from, [apply(rngStartC, r, []), apply(rngStartO, r, [])]]);
        apply(mapSet, cuts, [r.to, [apply(rngEndC, r, []), apply(rngEndO, r, [])]]);
      }
      const at = apply(arrFrom, Array, [apply(mapKeys, cuts, [])]);
      apply(arrSort, at, [(a, b) => a - b]);
      const groups = new Map();
      const put = (name, rng, pri) => {
        let h = apply(mapGet, groups, [name]);
        if (!h) {
          h = new HL_Ctor();
          if (hlPriSet) apply(hlPriSet, h, [pri]);
          apply(mapSet, groups, [name, h]);
        }
        if (hlAdd) apply(hlAdd, h, [rng]);
      };
      for (let i = 1; i < at.length; i++) {
        const a = at[i - 1], b = at[i];
        const activeList = [];
        for (let j = 0; j < list.length; j++) {
          if (list[j].range.from <= a && list[j].range.to >= b) apply(arrPush, activeList, [list[j]]);
        }
        if (!activeList.length) continue;
        const top = activeList[0];
        const seg = apply(rngClone, top.range, []);
        const sp = apply(mapGet, cuts, [a]), ep = apply(mapGet, cuts, [b]);
        try {
          apply(rngSetStart, seg, [sp[0], sp[1]]);
          apply(rngSetEnd, seg, [ep[0], ep[1]]);
        } catch (_e) { continue; }
        let sameCol = false, under = null;
        for (let j = 1; j < activeList.length; j++) {
          if (activeList[j].color === top.color) sameCol = true;
          else if (!under) under = activeList[j];
        }
        const st = top.on || (top.n === cmtHover ? 'hover' : (sameCol ? 'deep' : ''));
        put('lyra-comment-' + top.color + (st ? '-' + st : ''), seg, 0);
        if (under && !top.on && top.n !== cmtHover) put('lyra-comment-' + under.color + '-under', seg, 1);
      }
      apply(setForEach, cmtPainted, [(name) => {
        if (!apply(mapGet, groups, [name])) hlMapDel(name);
      }]);
      const gKeys = apply(arrFrom, Array, [apply(mapKeys, groups, [])]);
      for (let i = 0; i < gKeys.length; i++) hlMapSet(gKeys[i], apply(mapGet, groups, [gKeys[i]]));
      apply(setClear, cmtPainted, []);
      for (let i = 0; i < gKeys.length; i++) apply(setAdd, cmtPainted, [gKeys[i]]);
    };
    const cmtAnchorAll = (onlyBroken) => {
      if (!cmtItems.length) {
        apply(mapClear, cmtRanges, []);
        cmtPaint();
        cmtEmitStates();
        return 0;
      }
      let needIdx = !onlyBroken;
      if (onlyBroken) {
        for (let i = 0; i < cmtItems.length; i++) {
          const rng = apply(mapGet, cmtRanges, [cmtItems[i].n]);
          if (!rng || !cmtIsConn(apply(rngStartC, rng, [])) || (rngCollapsed && apply(rngCollapsed, rng, []))) { needIdx = true; break; }
        }
      }
      let recovered = 0;
      if (needIdx) {
        const idxObj = cmtBuildIndex();
        for (let i = 0; i < cmtItems.length; i++) {
          const it = cmtItems[i];
          const prev = apply(mapGet, cmtRanges, [it.n]);
          const okPrev = !!(prev && cmtIsConn(apply(rngStartC, prev, [])) && (!rngCollapsed || !apply(rngCollapsed, prev, [])));
          if (onlyBroken && okPrev) continue;
          const q = cmtCleanQuote(it.quote);
          const at = cmtAnchorIndex(idxObj.full, q, it);
          const rng = at >= 0 ? cmtRangeFromIndex(idxObj, at, q.length) : null;
          if (rng) {
            if (!okPrev) recovered++;
            apply(mapSet, cmtRanges, [it.n, rng]);
          } else {
            apply(mapDel, cmtRanges, [it.n]);
          }
        }
      }
      cmtPaint();
      cmtEmitStates();
      return recovered;
    };
    const cmtHasMissing = () => {
      for (let i = 0; i < cmtItems.length; i++) {
        if (cmtItems[i].draft) continue;
        const rng = apply(mapGet, cmtRanges, [cmtItems[i].n]);
        if (!rng || !cmtIsConn(apply(rngStartC, rng, []))) return true;
      }
      return false;
    };
    const cmtScheduleMO = () => {
      if (cmtMoTimer || !setTimer) return;
      cmtMoTimer = setTimer(() => {
        cmtMoTimer = 0;
        if (!cmtItems.length) return;
        const rec = cmtAnchorAll(true);
        if (cmtHasMissing() && rec === 0) cmtMoDelay = Math.min(2400, cmtMoDelay * 4);
        else cmtMoDelay = 150;
      }, cmtMoDelay);
    };
    const cmtResetMO = () => {
      cmtMoDelay = 150;
      if (cmtMoTimer && clearTimer) { clearTimer(cmtMoTimer); cmtMoTimer = 0; cmtScheduleMO(); }
    };
    const cmtSyncMO = () => {
      if (!cmtItems.length || !MO) {
        if (cmtMO && moDisconnect) { apply(moDisconnect, cmtMO, []); cmtMO = null; }
        if (cmtMoTimer && clearTimer) { clearTimer(cmtMoTimer); cmtMoTimer = 0; }
        cmtMoDelay = 150;
        return;
      }
      if (!cmtMO && document.body && moObserve) {
        cmtMO = new MO(cmtScheduleMO);
        apply(moObserve, cmtMO, [document.body, {
          childList: true, subtree: true, characterData: true, attributes: true,
          attributeFilter: ['hidden', 'class', 'style', 'aria-hidden'],
        }]);
      }
    };
    const cmtHits = (x, y) => {
      if (!cmtItems.length) return [];
      const pos = docCaretPos ? docCaretPos(x, y) : (docCaretRange ? docCaretRange(x, y) : null);
      if (!pos) return [];
      const nd = pos.offsetNode || pos.startContainer;
      const offVal = pos.offset != null ? pos.offset : pos.startOffset;
      const out = [];
      for (let i = 0; i < cmtItems.length; i++) {
        const it = cmtItems[i];
        if (it.draft) continue;
        const rng = apply(mapGet, cmtRanges, [it.n]);
        if (!rng || !cmtIsConn(apply(rngStartC, rng, []))) continue;
        let inR = false;
        try { inR = apply(rngInRange, rng, [nd, offVal]); } catch (_e) { inR = false; }
        if (!inR) continue;
        const rects = apply(rngRects, rng, []);
        let boxHit = false;
        for (let j = 0; j < rects.length; j++) {
          const r = rects[j];
          if (x >= r.left && x < r.right && y >= r.top && y < r.bottom) { boxHit = true; break; }
        }
        if (boxHit) apply(arrPush, out, [{ n: it.n, range: rng }]);
      }
      apply(arrSort, out, [cmtInner]);
      return out;
    };
    const cmtIsInteractive = (el) => {
      let cur = el;
      let steps = 0;
      while (cur && cur !== document.body && steps++ < 25) {
        if (elMatches && apply(elMatches, cur, [INTERACTIVE_SEL])) return true;
        if (elGetAttr && apply(elGetAttr, cur, ['onclick']) != null) return true;
        if (getCS) {
          const cs = getCS(cur);
          if (cs && cs.cursor === 'pointer') return true;
        }
        cur = parentEl ? apply(parentEl, cur, []) : cur.parentElement;
      }
      return false;
    };
    const cmtShowTarget = (n, section, retried) => {
      let rng = apply(mapGet, cmtRanges, [n]);
      let el = rng && cmtIsConn(apply(rngStartC, rng, [])) ? cmtElOf(apply(rngStartC, rng, [])) : null;
      let clickedTab = false;
      if (el && elClosest) {
        const det = apply(elClosest, el, ['details:not([open])']);
        if (det) { det.open = true; clickedTab = true; }
        const tp = apply(elClosest, el, ['[role="tabpanel"][id]']);
        if (tp && cmtVis(rng) === 'hidden' && docQuery) {
          const pid = elGetAttr && apply(elGetAttr, tp, ['id']);
          if (pid) {
            try {
              const tab = apply(docQuery, document, ['[role="tab"][aria-controls="' + pid.replace(/"/g, '\\"') + '"]']);
              if (tab && htmlClick && htmlProto && apply(isProtoOf, htmlProto, [tab])) {
                apply(htmlClick, tab, []);
                clickedTab = true;
              }
            } catch (_e) {}
          }
        }
      }
      if ((!el || cmtVis(rng) !== 'shown') && section && docQueryAll && !retried) {
        const want = apply(strLower, cmtNorm(section), []);
        const tabs = apply(docQueryAll, document, ['[role="tab"],button,[data-tab]']);
        for (let i = 0; i < tabs.length; i++) {
          const t = tabs[i];
          const lbl = apply(strLower, cmtNorm(nodeTextGet ? apply(nodeTextGet, t, []) : t.textContent), []);
          if (lbl && lbl === want && htmlClick && htmlProto && apply(isProtoOf, htmlProto, [t])) {
            apply(htmlClick, t, []);
            clickedTab = true;
            break;
          }
        }
      }
      if (clickedTab && !retried && setTimer) {
        setTimer(() => { cmtAnchorAll(false); cmtShowTarget(n, section, true); }, 180);
        return;
      }
      if (el && elIntoView) {
        try { apply(elIntoView, el, [{ block: 'center', behavior: 'smooth' }]); } catch (_e) {}
      }
      cmtHover = n;
      cmtPaint();
      if (cmtHoverTimer && clearTimer) clearTimer(cmtHoverTimer);
      if (setTimer) {
        cmtHoverTimer = setTimer(() => {
          cmtHoverTimer = 0;
          if (cmtHover === n) { cmtHover = null; cmtPaint(); }
        }, 1400);
      }
    };
    const cmtEmitSel = (force) => {
      if (cmtSelTimer && clearTimer) { clearTimer(cmtSelTimer); cmtSelTimer = 0; }
      if (!port) return;
      const info = cmtExtractSel();
      if (info) {
        const sig = info.quote + '\0' + info.prefix + '\0' + info.suffix + '\0' + info.occurrence
          + '\0' + Math.round(info.rect.left) + ',' + Math.round(info.rect.top);
        if (!force && cmtHadSel && sig === cmtLastSelSig) return;
        cmtHadSel = true;
        cmtLastSelSig = sig;
        send({
          type: 'lw:select', hasSel: true, quote: info.quote, prefix: info.prefix,
          suffix: info.suffix, occurrence: info.occurrence, section: info.section, rect: info.rect,
        });
      } else if (cmtHadSel) {
        cmtHadSel = false;
        cmtLastSelSig = '';
        send({ type: 'lw:select', hasSel: false });
      }
    };
    const cmtQueueSel = () => {
      if (cmtSelTimer && clearTimer) clearTimer(cmtSelTimer);
      if (setTimer) cmtSelTimer = setTimer(() => { cmtSelTimer = 0; cmtEmitSel(false); }, 60);
    };
    const PRE_MEDIA_CAP = 16, PRE_STORE_CAP = 64, PRE_MEDIA_TIMEOUT_MS = 5000;
    const MEDIA_ID_RE = /^[1-9][0-9]{0,15}$/;
    const FILE_ID_RE = /^[0-9a-f]{32}$/;
    const FILE_SLICE_MAX = 16 * 1024 * 1024;
    const MEDIA_MIMES_OK = freeze(Object.assign(Object.create(null), { 'image/webp': 1, 'image/png': 1, 'image/jpeg': 1, 'image/gif': 1 }));
    const MEDIA_MAX_ENTRIES = 32, MEDIA_MAX_BYTES = 32 * 1024 * 1024, MEDIA_MAX_ITEM_BYTES = 10 * 1024 * 1024;
    const nav = navigator;
    const isMac = /mac|iphone|ipad|ipod/i.test((nav.userAgentData && nav.userAgentData.platform) || nav.platform || nav.userAgent || '');
    const active = () => !isLed() && (!ua || !uaGet || apply(uaGet, ua, []));
    const listen = (target, type, fn, opts) => apply(on, target, [type, fn, typeof opts === 'object' && opts ? opts : !!opts]);
    const unlisten = (target, type, fn, opts) => apply(off, target, [type, fn, typeof opts === 'object' && opts ? opts : !!opts]);
    const me = document.currentScript;
    if (me) me.remove();
    const subs = { state: [], theme: [], viewport: [], restore: [], chat: [], avatars: [], audio: [], records: [], runway: [] };
    const pending = new Map();
    const calls = new Map();                     // chat, avatar, audio and media requests waiting for the host's answer
    const faces = Object.create(null);           // principal id -> data: URI (or null) the host has given
    const mediaCache = new Map();                // "<id>:<size>" -> { url, bytes, id, size } (LRU order)
    const mediaInflight = new Map();             // "<id>:<size>" -> Promise<string|null>
    const mediaKeyGen = new Map();               // "<id>:<size>" -> revocation counter
    let mediaBytes = 0, mediaGlobalGen = 0, lastLightboxFocus = null;
    const preMediaQueue = [];
    let bridgeClosed = false;
    let port = null, ctx = null, seq = 0, cseq = 0, lastH = -1, manualH = 0, trapTab = false, lastInnerFocus = null, kbdFocusEl = null, zoomArmed = false, altArmed = false, lastArmAt = 0, zoomable = false, zoomed = false, zoomScale = 1, spaceHeld = false, spacePan = false;
    const capturedDigits = new Set();
    let captureKeysPending = false;
    const readCapturedList = () => {
      const out = [];
      apply(setForEach, capturedDigits, [(d) => apply(arrPush, out, [d])]);
      apply(arrSort, out, []);
      return out;
    };
    const normCaptureDigit = (v) => {
      if (typeof v === 'string') {
        const s = apply(strTrim, v, []);
        return s.length === 1 && s >= '0' && s <= '9' ? s : '';
      }
      if (typeof v === 'number' && isSafeInt(v) && v >= 0 && v <= 9) return String(v);
      return '';
    };
    const setCapturedDigits = (keys) => {
      apply(setClear, capturedDigits, []);
      if (keys != null) {
        try {
          if (arrIsArray(keys) || typeof keys === 'string') {
            for (let i = 0; i < keys.length && i < 64; i++) {
              const d = normCaptureDigit(keys[i]);
              if (d) apply(setAdd, capturedDigits, [d]);
            }
          } else if (symIter && typeof keys === 'object' && typeof keys[symIter] === 'function') {
            const it = apply(keys[symIter], keys, []);
            let n = 0;
            while (it && typeof it.next === 'function' && n++ < 64) {
              const step = apply(it.next, it, []);
              if (!step || step.done) break;
              const d = normCaptureDigit(step.value);
              if (d) apply(setAdd, capturedDigits, [d]);
            }
          }
        } catch (_e) { /* invalid iterable */ }
      }
      const out = readCapturedList();
      if (port) {
        send({ type: 'lw:capture-keys', keys: out });
        captureKeysPending = false;
      } else {
        captureKeysPending = true;
      }
      return freeze(out);
    };
    let panActive = false, panPid = null, panType = '', panStartX = 0, panStartY = 0, panStartCX = 0, panStartCY = 0, panScaleMode = 0, panMoved = false, panCapEl = null, panDx = 0, panDy = 0, panDirty = false, panRaf = 0, suppressAuxUntil = 0, pendingCancelledAux = false, cancelReleaseBound = false;
    const PREVIEW_LOCK_CSS = [
      'style[data-lw-preview-lock="1"]{display:none!important}',
      ':root[data-preview="1"],:root[data-preview="1"] body{overflow:hidden!important;overscroll-behavior:auto!important;touch-action:pan-y pinch-zoom!important;pointer-events:none!important;-webkit-overflow-scrolling:auto!important}',
      ':root[data-preview="1"] *{overscroll-behavior:auto!important;touch-action:pan-y pinch-zoom!important;pointer-events:none!important;-webkit-overflow-scrolling:auto!important}',
      ':root[data-preview="1"] [data-lw-scroll-lock="1"]{overflow:hidden!important}',
    ].join('');
    const SCROLL_OV_RE = /^(?:auto|scroll|overlay)$/;
    const lockedScrollEls = new Map();
    const pendingOverflow = new Map();
    let isPreview = false, previewStyleEl = null, previewMO = null, previewLockRaf = 0;
    const feat = freeze({
      avatars: !!(FEAT && FEAT.avatars), chat: !!(FEAT && FEAT.chat), float: !!(FEAT && FEAT.float),
      audio: !!(FEAT && FEAT.audio), media: !!(FEAT && FEAT.media),
      files: !!(FEAT && FEAT.files), hdf5: !!(FEAT && FEAT.files && FEAT.hdf5), records: !!(FEAT && FEAT.records),
      open: !!(FEAT && FEAT.open), openTask: !!(FEAT && FEAT.open), storage: !!(FEAT && FEAT.storage),
      island: !!(FEAT && FEAT.island), islandMeter: !!(FEAT && FEAT.island), stackedHeaderLine: !!(FEAT && FEAT.island), headerRunway: FEAT && FEAT.island ? 5 : false, watch: !!(FEAT && FEAT.watch),
    });
    // Task #561: whose work runs in here, once an agent has opened a view. What its press sets off may not save, neither at
    // once nor later, and what the viewer does may. So the cause goes along, through timers, frames and the board's answers.
    // true: the agent's. false: the viewer's, or begun before the agent came. null: nobody can tell (a transition has ended, a
    // place has come into view), and that may not save until the viewer has pressed in here and ten seconds have passed.
    let led = null, ledAt = 0, locked = false, edited = false, fading = false;
    const isLed = () => ledAt > 0 && (led === null ? locked || nowMs() - ledAt < 10000 : led);
    // It lasts as long as one callback and the promises that go on from there. An event has more listeners to come, and what
    // the browser does after them, so there it lasts until the next task.
    const fade = (n) => { apply(promThen, promResolve(), [() => { if (n) fade(n - 1); else led = null; }]); };
    const cause = (whose, event) => {
      if (!ledAt) return;
      led = whose;
      if (!event) fade(100);
      else if (!fading) { fading = true; setTimer(() => { fading = false; led = null; }, 0); }
    };
    const lead = () => { ledAt = nowMs(); edited = false; cause(true); };
    // A loop that began with the agent's press would never save what the viewer then writes in that view. So it is the
    // viewer's once they have changed something in here.
    const carry = (fn, loop) => {
      let whose = isLed() && !(led && edited);
      return function () {
        if (loop && edited) whose = false;
        cause(whose);
        return apply(fn, this, arguments);
      };
    };
    // Many widgets save when they are left: that is the viewer's as well, once they have changed something in here.
    const leaving = (event) => { if (led === null && edited) cause(false, event); };
    if (FEAT && FEAT.agent) {
      for (const name of ['setTimeout', 'setInterval', 'requestAnimationFrame', 'requestIdleCallback']) {
        const real = window[name];
        if (typeof real === 'function') window[name] = function (fn) {
          if (typeof fn === 'function') arguments[0] = carry(fn, name === 'setInterval');
          return apply(real, this, arguments);
        };
      }
      const heard = (types, fn) => { for (const type of types) listen(window, type, (ev) => { if (ev && ev.isTrusted === true) fn(ev, type); }, { capture: true, passive: true }); };
      // Only a hand brings these about.
      let downX = 0, downY = 0;
      heard(['pointerdown', 'pointerup', 'mousedown', 'mouseup', 'touchstart', 'touchend', 'keydown', 'keyup'], (ev, type) => {
        cause(false, true);
        if (type !== 'pointerdown' && type !== 'pointerup') return;
        const x = apply(evClientX, ev, []), y = apply(evClientY, ev, []);
        if (type === 'pointerdown') { downX = x; downY = y; } else if (abs(x - downX) + abs(y - downY) > 5) edited = true;
      });
      // These come with every frame, right before other work of it. So their last listener ends it.
      const over = () => { led = null; };
      heard(['pointermove', 'mousemove', 'touchmove', 'wheel'], (ev, type) => {
        if (type !== 'touchmove' && type !== 'wheel' && !apply(evButtons, ev, [])) return;
        cause(false, true);
        listen(window, type, over, { once: true, passive: true });
      });
      // A script can bring these about as well: there a cause that is known stays. A hand that ticks a box has pressed first.
      heard(['contextmenu', 'beforeinput', 'input', 'change', 'paste', 'cut', 'drop'], (ev, type) => {
        if (led === null && !((type === 'input' || type === 'change') && is(apply(evTarget, ev, []), 'input[type="checkbox"], input[type="radio"]'))) cause(false, true);
        if (led === false && (type === 'input' || type === 'drop')) edited = true;
      });
      heard(['blur', 'visibilitychange', 'pagehide'], (_ev, type) => { if (type !== 'blur' || !document.hasFocus()) leaving(true); });
      // A fold or a dialog tells only later that it has opened or closed. Whose doing it was shows when it happens.
      const flips = new WeakMap(), flipGet = WeakMap.prototype.get, flipSet = WeakMap.prototype.set;
      if (MO) apply(moObserve, new MO((list) => {
        for (let i = 0; i < list.length; i++) apply(flipSet, flips, [apply(mrTargetGet, list[i], []), isLed()]);
      }), [document, { subtree: true, attributes: true, attributeFilter: ['open'] }]);
      heard(['toggle', 'close'], (ev) => cause(apply(flipGet, flips, [apply(evTarget, ev, [])]) ?? null, true));
    }
    let unsaved = false, checkSaved = null;          // below
    const send = (msg) => {
      if (unsaved && !msg.led) checkSaved(msg);      // what the board refuses is not saved
      if (port) apply(post, port, [msg]);
    };
    const onCancelledRelease = (ev) => {
      if (!ev || ev.isTrusted !== true) return;
      const t = apply(evType, ev, []);
      if (t !== 'pointercancel' && apply(evButton, ev, []) !== 1) return;
      clearCancelledAux();
      if (t !== 'pointercancel') suppressAuxUntil = nowMs() + 400;
    };
    const clearCancelledAux = () => {
      pendingCancelledAux = false;
      if (cancelReleaseBound) {
        cancelReleaseBound = false;
        unlisten(window, 'pointerup', onCancelledRelease, true);
        unlisten(window, 'mouseup', onCancelledRelease, true);
        unlisten(window, 'pointercancel', onCancelledRelease, true);
      }
    };
    const armCancelledAux = () => {
      pendingCancelledAux = true;
      if (!cancelReleaseBound) {
        cancelReleaseBound = true;
        listen(window, 'pointerup', onCancelledRelease, true);
        listen(window, 'mouseup', onCancelledRelease, true);
        listen(window, 'pointercancel', onCancelledRelease, true);
      }
    };
    const panDelta = (sx, sy, cx, cy) => {
      const dsx = sx - panStartX, dsy = sy - panStartY;
      const dcx = cx - panStartCX, dcy = cy - panStartCY;
      if (!panMoved && !panScaleMode && zoomScale > 1.05 && (dcx * dcx + dcy * dcy) >= 1) {
        const errBug = abs(dsx - dcx) + abs(dsy - dcy);
        const errSpec = abs(dsx - dcx * zoomScale) + abs(dsy - dcy * zoomScale);
        panScaleMode = errBug <= errSpec ? 1 : -1;
      }
      const k = panScaleMode === 1 ? (zoomScale - 1) : 0;
      return [dsx + k * dcx, dsy + k * dcy];
    };
    const flushPan = () => {
      panRaf = 0;
      if (!panActive || !panDirty) return;
      panDirty = false;
      send({ type: 'lw:pan-move', dx: panDx, dy: panDy });
    };
    const onPanMove = (ev) => {
      if (!panActive || !ev || ev.isTrusted !== true) return;
      if (panPid != null && evPointerId && apply(evPointerId, ev, []) !== panPid) return;
      if (!zoomed || !zoomable) { stopPan(true); return; }
      if (panType === 'mouse' && evButtons) {
        const b = apply(evButtons, ev, []);
        if (typeof b === 'number' && (b & 4) === 0) { stopPan(true); return; }
      }
      const sx = apply(evScreenX, ev, []), sy = apply(evScreenY, ev, []);
      const cx = apply(evClientX, ev, []), cy = apply(evClientY, ev, []);
      if (!isFiniteNum(sx) || !isFiniteNum(sy) || !isFiniteNum(cx) || !isFiniteNum(cy)) return;
      const [dx, dy] = panDelta(sx, sy, cx, cy);
      if (!panMoved) {
        if (dx * dx + dy * dy < 25) return;
        panMoved = true;
        if (setCap && panPid != null && panCapEl !== document.documentElement) {
          try {
            apply(setCap, document.documentElement, [panPid]);
            panCapEl = document.documentElement;
          } catch (_e) { /* keep existing panCapEl */ }
        }
        try { apply(clAdd, document.documentElement.classList, ['lw-panning']); } catch (_e) { /* ignore */ }
      }
      apply(prevent, ev, []);
      panDx = dx;
      panDy = dy;
      panDirty = true;
      if (!panRaf) panRaf = raf(flushPan);
    };
    const onPanUp = (ev) => {
      if (!panActive || !ev || ev.isTrusted !== true) return;
      if (panPid != null && evPointerId && apply(evPointerId, ev, []) !== panPid) return;
      if (panMoved) {
        const sx = apply(evScreenX, ev, []), sy = apply(evScreenY, ev, []);
        const cx = apply(evClientX, ev, []), cy = apply(evClientY, ev, []);
        if (isFiniteNum(sx) && isFiniteNum(sy) && isFiniteNum(cx) && isFiniteNum(cy)) {
          const [dx, dy] = panDelta(sx, sy, cx, cy);
          panDx = dx;
          panDy = dy;
          panDirty = true;
        }
      }
      stopPan(false);
    };
    const onPanCancel = (ev) => {
      if (!panActive) return;
      if (panPid != null && evPointerId && ev && apply(evPointerId, ev, []) !== panPid) return;
      stopPan(true);
    };
    const stopPan = (cancel, fromHost) => {
      if (!panActive) return;
      unlisten(window, 'pointermove', onPanMove, true);
      unlisten(window, 'pointerup', onPanUp, true);
      unlisten(window, 'pointercancel', onPanCancel, true);
      if (panRaf) { caf(panRaf); panRaf = 0; }
      if (!cancel && panMoved && panDirty) {
        panDirty = false;
        send({ type: 'lw:pan-move', dx: panDx, dy: panDy });
      }
      const pid = panPid;
      const wasMoved = panMoved;
      const capEl = panCapEl;
      panActive = false;
      panPid = null;
      panType = '';
      panMoved = false;
      panCapEl = null;
      panDirty = false;
      try { if (capEl && relCap && pid != null) apply(relCap, capEl, [pid]); } catch (_e) { /* ignore */ }
      try { apply(clRem, document.documentElement.classList, ['lw-panning']); } catch (_e) { /* ignore */ }
      if (wasMoved) {
        if (cancel) armCancelledAux();
        else suppressAuxUntil = nowMs() + 400;
      }
      if (!fromHost) send({ type: 'lw:pan-end', cancel: !!cancel });
    };
    const setZoomArm = (next) => {
      next = !!next;
      if (next && !zoomable) return;
      if (next === zoomArmed) return;
      zoomArmed = next;
      if (next) lastArmAt = nowMs();
      send({ type: 'lw:zoom-arm', on: next });
    };
    function spaceOff(keyup) {
      spaceHeld = false;
      if (!spacePan) return;
      spacePan = false;
      send(keyup ? { type: 'lw:space-arm', on: false, keyup: true } : { type: 'lw:space-arm', on: false });
    }
    const applyZoomable = (next) => {
      const prev = zoomable;
      zoomable = next !== false;
      if (!zoomable && prev) setZoomArm(false);
      if (!zoomable && panActive) stopPan(true, true);
      if (!zoomable) spaceOff(false);
    };
    const applyZoomed = (next, scale) => {
      zoomed = next === true;
      const s = Number(scale);
      zoomScale = zoomed && isFiniteNum(s) && s > 1 ? s : 1;
      if (!zoomed && panActive) stopPan(true, true);
      if (!zoomed) spaceOff(false);
    };
    const report = (e) => send({ type: 'lw:error', message: String((e && e.message) || e).slice(0, 300) });
    const emit = (kind, value) => subs[kind].slice().forEach((cb) => { try { cb(value); } catch (e) { report(e); } });
    function applyTheme(t) {
      const r = document.documentElement;
      r.dataset.theme = t.scheme;
      r.style.colorScheme = t.scheme;
      for (const k of Object.keys(t.tokens)) r.style.setProperty('--lw-' + k, t.tokens[k]);
    }
    function applyViewport(v) {
      const r = document.documentElement;
      r.dataset.mode = v.mode;
      r.dataset.pointer = v.pointer;
      r.dataset.capped = v.capped ? '1' : '0';
      r.dataset.preview = v.preview ? '1' : '0';
      r.dataset.minimized = v.mode === 'minimized' ? '1' : '0';
      syncPreviewScrollLocks(!!v.preview);
      if (v.mode === 'minimized' && panActive) stopPan(true, true);
      r.style.setProperty('--lw-full-h', typeof v.availableHeight === 'number' ? v.availableHeight + 'px' : 'auto');
    }
    const call = (type, data) => new Prom((resolve, reject) => {
      if (!port) { reject({ code: 'not_ready', message: 'The widget is still starting.' }); return; }
      const id = 'c' + (++cseq);
      apply(mapSet, calls, [id, { resolve, reject, led: isLed() }]);
      send(objAssign({ type, id }, data, isLed() && { led: true }));
    });
    const clearPreMedia = (message) => {
      const err = { code: 'not_ready', message: message || 'The widget is closing.' };
      while (preMediaQueue.length) {
        const entry = apply(arrShift, preMediaQueue, []);
        if (entry.timer != null && clearTimer) clearTimer(entry.timer);
        entry.reject(err);
      }
    };
    const callMedia = (type, data) => {
      if (port) return call(type, data);
      if (bridgeClosed) return promReject({ code: 'not_ready', message: 'The widget is closing.' });
      // Saved values are often all read at once while the page loads: they queue apart, and crowd out nothing else.
      const store = type === 'lw:storage';
      let waiting = 0;
      for (let i = 0; i < preMediaQueue.length; i++) if ((preMediaQueue[i].type === 'lw:storage') === store) waiting++;
      if (waiting >= (store ? PRE_STORE_CAP : PRE_MEDIA_CAP)) {
        return promReject({ code: 'not_ready', message: `Too many ${store ? 'storage' : 'media'} requests before startup finished.` });
      }
      return new Prom((resolve, reject) => {
        const entry = { type, data, resolve, reject, timer: null };
        if (setTimer) {
          entry.timer = setTimer(() => {
            entry.timer = null;
            const idx = apply(arrIndexOf, preMediaQueue, [entry]);
            if (idx >= 0) apply(arrSplice, preMediaQueue, [idx, 1]);
            reject({ code: 'not_ready', message: 'The widget did not finish starting in time.' });
          }, PRE_MEDIA_TIMEOUT_MS);
        }
        apply(arrPush, preMediaQueue, [entry]);
      });
    };
    const keepFaces = (map) => {
      const out = {};
      for (const k of Object.keys(map || {})) { const v = map[k]; faces[k] = out[k] = typeof v === 'string' ? v : null; }
      return out;
    };
    function reportHeight(h) {
      if (port && h !== lastH) { lastH = h; send({ type: 'lw:resize', height: h }); }
    }
    function measure() {
      if (ctx && ctx.viewport && ctx.viewport.mode === 'minimized') return;
      if (isPreview) reconcilePreviewLocks();
      if (manualH > 0) return;
      reportHeight(Math.ceil(document.documentElement.getBoundingClientRect().height));
    }
    listen(document, 'focusin', (ev) => {
      const t = apply(evTarget, ev, []);
      lastInnerFocus = (t && t !== document.body && t !== document.documentElement) ? t : null;
    }, true);
    listen(document, 'click', (ev) => {
      const t = apply(evTarget, ev, []);
      const el = t && t.closest && t.closest('[data-lw-act]');
      if (!el || el.disabled) return;
      let payload = {};
      try { payload = parse(el.dataset.lwPayload || '{}'); } catch (_e) { payload = {}; }
      api.act(el.dataset.lwAct, payload, el).catch(() => {});
    }, true);
    const focusNode = (n) => {
      if (!n) return;
      const fn = (htmlProto && apply(isProtoOf, htmlProto, [n])) ? htmlFocus
        : (svgProto && apply(isProtoOf, svgProto, [n])) ? svgFocus
        : (mathProto && apply(isProtoOf, mathProto, [n])) ? mathFocus : null;
      if (!fn) return;
      try { apply(fn, n, [{ preventScroll: true }]); } catch (_e) { try { apply(fn, n, []); } catch (_e2) { /* ignore */ } }
    };
    const clearInnerKbdFocus = (el) => {
      const t = el || kbdFocusEl;
      if (!t) return;
      try {
        const cl = elClassList ? apply(elClassList, t, []) : t.classList;
        if (cl) apply(clRem, cl, ['lw-kbd-focus']);
      } catch (_e) { /* ignore */ }
      if (t === kbdFocusEl) kbdFocusEl = null;
    };
    const markInnerKbdFocus = (t) => {
      clearInnerKbdFocus();
      if (!t || t === document.body || t === document.documentElement) return;
      const cur = docActiveEl ? apply(docActiveEl, document, []) : document.activeElement;
      if (cur !== t) return;
      try {
        const cl = elClassList ? apply(elClassList, t, []) : t.classList;
        if (cl) apply(clAdd, cl, ['lw-kbd-focus']);
        kbdFocusEl = t;
      } catch (_e) { /* ignore */ }
    };
    listen(document, 'blur', (ev) => {
      const t = apply(evTarget, ev, []);
      if (t && t === kbdFocusEl) clearInnerKbdFocus(t);
    }, true);
    listen(window, 'blur', () => clearInnerKbdFocus(), false);
    listen(document, 'pointerdown', () => clearInnerKbdFocus(), true);
    const isEditable = (n) => !!(n && htmlProto && apply(isProtoOf, htmlProto, [n]) && htmlEditableGet && apply(htmlEditableGet, n, []));
    const isEditingHost = (n) => {
      if (!isEditable(n) || n === document.body || n === document.documentElement) return false;
      const p = parentEl ? apply(parentEl, n, []) : n.parentElement;
      return !isEditable(p);
    };
    const getElStyle = (n) => {
      if (!n) return null;
      if (htmlProto && apply(isProtoOf, htmlProto, [n])) return htmlStyleGet ? apply(htmlStyleGet, n, []) : n.style;
      if (svgProto && apply(isProtoOf, svgProto, [n])) return svgStyleGet ? apply(svgStyleGet, n, []) : n.style;
      if (mathProto && apply(isProtoOf, mathProto, [n])) return mathStyleGet ? apply(mathStyleGet, n, []) : n.style;
      return null;
    };
    const isSentinel = (st, prop) => !!(st && cssGetVal && cssGetPri
      && apply(cssGetVal, st, [prop]) === 'hidden' && apply(cssGetPri, st, [prop]) === 'important');
    const hasDecl = (st, prop) => {
      if (!st || !cssItem) return false;
      const len = cssLenGet ? apply(cssLenGet, st, []) : st.length;
      for (let i = 0; i < len; i++) if (apply(cssItem, st, [i]) === prop) return true;
      return false;
    };
    const restoreAxis = (st, prop, val, pri) => {
      if (!st || !cssGetVal || !cssGetPri || !cssSetProp || !cssRemProp) return;
      // Only revert axes that still hold our sentinel lock; preserve any author mutation made while locked.
      if (!isSentinel(st, prop)) return;
      if (val) apply(cssSetProp, st, [prop, val, pri || '']);
      else apply(cssRemProp, st, [prop]);
    };
    const unlockScrollEl = (n, saved) => {
      if (!n) return;
      if (elRemAttr) apply(elRemAttr, n, ['data-lw-scroll-lock']);
      if (!saved) return;
      const st = getElStyle(n);
      if (!st) { apply(mapDel, pendingOverflow, [n]); return; }
      const xSent = isSentinel(st, 'overflow-x');
      const ySent = isSentinel(st, 'overflow-y');
      if (!xSent && !ySent) {
        // Author overwrote both axes or set a new shorthand while locked; preserve verbatim and drop carried state.
        apply(mapDel, pendingOverflow, [n]);
        return;
      }
      const nextXPending = !!(xSent && saved.xPending);
      const nextYPending = !!(ySent && saved.yPending);
      if ((nextXPending || nextYPending) && saved.shVal && cssSetProp && cssRemProp) {
        const expXVal = nextXPending ? '' : (xSent ? saved.xVal : (cssGetVal ? apply(cssGetVal, st, ['overflow-x']) : ''));
        const expXPri = nextXPending ? '' : (xSent ? saved.xPri : (cssGetPri ? apply(cssGetPri, st, ['overflow-x']) : ''));
        const expYVal = nextYPending ? '' : (ySent ? saved.yVal : (cssGetVal ? apply(cssGetVal, st, ['overflow-y']) : ''));
        const expYPri = nextYPending ? '' : (ySent ? saved.yPri : (cssGetPri ? apply(cssGetPri, st, ['overflow-y']) : ''));
        apply(cssRemProp, st, ['overflow-x']);
        apply(cssRemProp, st, ['overflow-y']);
        apply(cssSetProp, st, ['overflow', saved.shVal, saved.shPri || '']);
        if (!nextXPending) {
          if (expXVal) apply(cssSetProp, st, ['overflow-x', expXVal, expXPri || '']);
          else apply(cssRemProp, st, ['overflow-x']);
        }
        if (!nextYPending) {
          if (expYVal) apply(cssSetProp, st, ['overflow-y', expYVal, expYPri || '']);
          else apply(cssRemProp, st, ['overflow-y']);
        }
        apply(mapSet, pendingOverflow, [n, { shVal: saved.shVal, shPri: saved.shPri, xPending: nextXPending, yPending: nextYPending }]);
        return;
      }
      apply(mapDel, pendingOverflow, [n]);
      restoreAxis(st, 'overflow-x', saved.xVal, saved.xPri);
      restoreAxis(st, 'overflow-y', saved.yVal, saved.yPri);
      if (!saved.hadStyleAttr && elRemAttr) {
        const len = cssLenGet ? apply(cssLenGet, st, []) : st.length;
        if (len === 0) {
          // Synchronize Blink's style_attribute_is_dirty_ flag before removing the empty attribute.
          if (elGetAttr) apply(elGetAttr, n, ['style']);
          apply(elRemAttr, n, ['style']);
        }
      }
    };
    const restoreAllLocked = () => {
      const it = apply(mapKeys, lockedScrollEls, []);
      for (let step = apply(iterNext, it, []); !step.done; step = apply(iterNext, it, [])) {
        const n = step.value;
        unlockScrollEl(n, apply(mapGet, lockedScrollEls, [n]));
      }
      apply(mapClear, lockedScrollEls, []);
      if (docQueryAll && elRemAttr) {
        const stray = apply(docQueryAll, document, ['[data-lw-scroll-lock]']);
        for (let i = 0; i < stray.length; i++) apply(elRemAttr, stray[i], ['data-lw-scroll-lock']);
      }
    };
    const detachPreviewLockStyle = () => {
      if (!previewStyleEl) return;
      const p = nodeParentGet ? apply(nodeParentGet, previewStyleEl, []) : previewStyleEl.parentNode;
      if (p && nodeRemoveChild) apply(nodeRemoveChild, p, [previewStyleEl]);
      else if (elRemove && p) apply(elRemove, previewStyleEl, []);
    };
    const ensurePreviewLockStyle = () => {
      const r = document.documentElement;
      if (!r || !docCreateEl || !nodeAppend || !elSetAttr) return;
      if (elGetAttr && apply(elGetAttr, r, ['data-preview']) !== '1') apply(elSetAttr, r, ['data-preview', '1']);
      if (!previewStyleEl) previewStyleEl = apply(docCreateEl, document, ['style']);
      if (!elGetAttr || apply(elGetAttr, previewStyleEl, ['data-lw-preview-lock']) !== '1') {
        apply(elSetAttr, previewStyleEl, ['data-lw-preview-lock', '1']);
      }
      const curText = nodeTextGet ? apply(nodeTextGet, previewStyleEl, []) : previewStyleEl.textContent;
      if (curText !== PREVIEW_LOCK_CSS) {
        if (nodeTextSet) apply(nodeTextSet, previewStyleEl, [PREVIEW_LOCK_CSS]);
        else previewStyleEl.textContent = PREVIEW_LOCK_CSS;
      }
      if (styleDisGet && styleDisSet && apply(styleDisGet, previewStyleEl, [])) {
        apply(styleDisSet, previewStyleEl, [false]);
      }
      const curParent = nodeParentGet ? apply(nodeParentGet, previewStyleEl, []) : previewStyleEl.parentNode;
      const lastChild = elLastChildGet ? apply(elLastChildGet, r, []) : r.lastElementChild;
      if (curParent !== r || lastChild !== previewStyleEl) apply(nodeAppend, r, [previewStyleEl]);
    };
    const needsScrollLock = (n) => {
      if (!n || n === document.documentElement || n === document.body || n === previewStyleEl) return false;
      if (elMatches && apply(elMatches, n, ['textarea, select[multiple], select[size]:not([size="1"])'])) return true;
      if (isEditingHost(n)) return true;
      if (!getCS) return false;
      const cs = getCS(n);
      return !!(cs && (apply(reTest, SCROLL_OV_RE, [cs.overflowX || '']) || apply(reTest, SCROLL_OV_RE, [cs.overflowY || ''])));
    };
    // Note: stylesheet and querySelectorAll('*') lock scope excludes shadow-DOM descendants;
    // for shadow roots, the host .lw-preview-shield boundary remains the input shield.
    const reconcilePreviewLocks = () => {
      if (!isPreview) return;
      restoreAllLocked();
      const pit = apply(mapKeys, pendingOverflow, []);
      const stalePend = [];
      for (let step = apply(iterNext, pit, []); !step.done; step = apply(iterNext, pit, [])) {
        const pn = step.value;
        if (!pn || !pn.isConnected || (elGetAttr && apply(elGetAttr, pn, ['style']) === null)) apply(arrPush, stalePend, [pn]);
      }
      for (let i = 0; i < stalePend.length; i++) apply(mapDel, pendingOverflow, [stalePend[i]]);
      ensurePreviewLockStyle();
      if (docQueryAll && elSetAttr) {
        const nodes = apply(docQueryAll, document, ['*']);
        for (let i = 0; i < nodes.length; i++) {
          const n = nodes[i];
          if (!needsScrollLock(n)) continue;
          const st = getElStyle(n);
          const hadStyleAttr = !!(elGetAttr && apply(elGetAttr, n, ['style']) !== null);
          const shVal = st && cssGetVal ? apply(cssGetVal, st, ['overflow']) : '';
          const shPri = st && cssGetPri ? apply(cssGetPri, st, ['overflow']) : '';
          const xVal = st && cssGetVal ? apply(cssGetVal, st, ['overflow-x']) : '';
          const xPri = st && cssGetPri ? apply(cssGetPri, st, ['overflow-x']) : '';
          const yVal = st && cssGetVal ? apply(cssGetVal, st, ['overflow-y']) : '';
          const yPri = st && cssGetPri ? apply(cssGetPri, st, ['overflow-y']) : '';
          const prevPend = hadStyleAttr ? apply(mapGet, pendingOverflow, [n]) : null;
          let lockShVal = shVal, lockShPri = shPri;
          let xPending = !!(shVal && !xVal && !yVal);
          let yPending = xPending;
          if (!shVal && prevPend) {
            const px = !!(prevPend.xPending && !xVal && hasDecl(st, 'overflow-x'));
            const py = !!(prevPend.yPending && !yVal && hasDecl(st, 'overflow-y'));
            if (px || py) {
              lockShVal = prevPend.shVal;
              lockShPri = prevPend.shPri;
              xPending = px;
              yPending = py;
            }
          }
          if (xPending || yPending) {
            apply(mapSet, pendingOverflow, [n, { shVal: lockShVal, shPri: lockShPri, xPending, yPending }]);
          } else if (prevPend) {
            apply(mapDel, pendingOverflow, [n]);
          }
          apply(mapSet, lockedScrollEls, [n, { hadStyleAttr, shVal: lockShVal, shPri: lockShPri, xPending, yPending, xVal, xPri, yVal, yPri }]);
          apply(elSetAttr, n, ['data-lw-scroll-lock', '1']);
          if (st && cssSetProp) {
            apply(cssSetProp, st, ['overflow-x', 'hidden', 'important']);
            apply(cssSetProp, st, ['overflow-y', 'hidden', 'important']);
          }
        }
      }
      if (previewMO && moTakeRecords) apply(moTakeRecords, previewMO, []);
    };
    const schedulePreviewLock = () => {
      if (!isPreview || previewLockRaf) return;
      previewLockRaf = raf(() => { previewLockRaf = 0; reconcilePreviewLocks(); });
    };
    const syncPreviewScrollLocks = (on) => {
      isPreview = !!on;
      if (isPreview) {
        reconcilePreviewLocks();
        if (MO && moObserve && !previewMO && document.documentElement) {
          previewMO = new MO((recs) => {
            let urgent = false, needReconcile = false;
            for (let i = 0; i < recs.length; i++) {
              const rec = recs[i];
              const rt = mrTypeGet ? apply(mrTypeGet, rec, []) : rec.type;
              const tg = mrTargetGet ? apply(mrTargetGet, rec, []) : rec.target;
              if (rt === 'characterData') {
                const p = tg && (nodeParentGet ? apply(nodeParentGet, tg, []) : tg.parentNode);
                if (p === previewStyleEl) { urgent = true; break; }
                continue;
              }
              needReconcile = true;
              if (tg === previewStyleEl || (rt === 'attributes' && tg === document.documentElement)) {
                urgent = true;
                break;
              }
              if (rt === 'childList' && previewStyleEl) {
                const p = nodeParentGet ? apply(nodeParentGet, previewStyleEl, []) : previewStyleEl.parentNode;
                const r = document.documentElement;
                const last = r && (elLastChildGet ? apply(elLastChildGet, r, []) : r.lastElementChild);
                if (p !== r || last !== previewStyleEl) { urgent = true; break; }
              }
            }
            if (urgent) {
              ensurePreviewLockStyle();
              if (previewMO && moTakeRecords) apply(moTakeRecords, previewMO, []);
            }
            if (urgent || needReconcile) schedulePreviewLock();
          });
          apply(moObserve, previewMO, [document.documentElement, {
            childList: true, subtree: true, characterData: true, attributes: true,
            attributeFilter: ['style', 'class', 'contenteditable', 'data-lw-preview-lock', 'data-preview'],
          }]);
          if (moTakeRecords) apply(moTakeRecords, previewMO, []);
        }
      } else {
        if (previewMO) {
          if (moDisconnect) apply(moDisconnect, previewMO, []);
          previewMO = null;
        }
        if (previewLockRaf) { caf(previewLockRaf); previewLockRaf = 0; }
        restoreAllLocked();
        detachPreviewLockStyle();
      }
    };
    const getRawTabIndex = (n) => {
      if (!n) return -1;
      if (htmlProto && apply(isProtoOf, htmlProto, [n])) return htmlTabGet ? apply(htmlTabGet, n, []) : n.tabIndex;
      if (svgProto && apply(isProtoOf, svgProto, [n])) return svgTabGet ? apply(svgTabGet, n, []) : n.tabIndex;
      if (mathProto && apply(isProtoOf, mathProto, [n])) return mathTabGet ? apply(mathTabGet, n, []) : n.tabIndex;
      return -1;
    };
    const getEffectiveTabIndex = (n) => {
      const ti = getRawTabIndex(n);
      if (typeof ti === 'number' && ti >= 0) return ti;
      if (!isEditingHost(n)) return -1;
      const raw = elGetAttr ? apply(elGetAttr, n, ['tabindex']) : null;
      if (raw !== null && apply(reTest, INT_RE, [raw])) return -1;
      return 0;
    };
    const TAB_SEL = 'a[href], area[href], button, input, select, textarea, iframe, summary, [tabindex], [contenteditable]';
    const isTabbable = (n) => {
      if (!n || !n.isConnected) return false;
      if (elMatches) {
        try {
          if (apply(elMatches, n, ['input[type="hidden"], details, [hidden], [inert], :disabled'])) return false;
          const hasTi = elGetAttr && apply(elGetAttr, n, ['tabindex']) !== null;
          if (apply(elMatches, n, ['summary']) && !hasTi) {
            const p = parentEl ? apply(parentEl, n, []) : n.parentElement;
            if (!p || !apply(elMatches, p, ['details']) || !apply(elMatches, n, ['summary:first-of-type'])) return false;
          }
        } catch (_e) { /* ignore invalid selector */ }
      }
      if (elClosest && apply(elClosest, n, ['[hidden], [inert]'])) return false;
      const ti = getEffectiveTabIndex(n);
      if (typeof ti !== 'number' || ti < 0) return false;
      if (elRects && !apply(elRects, n, []).length) return false;
      if (getCS) {
        const cs = getCS(n);
        if (cs && (cs.display === 'none' || cs.visibility === 'hidden')) return false;
      }
      return true;
    };
    const tabbables = () => {
      const nodes = docQueryAll ? apply(docQueryAll, document, [TAB_SEL]) : [];
      const activeEl = docActiveEl ? apply(docActiveEl, document, []) : document.activeElement;
      const items = [];
      const radioByForm = new Map();
      const radioGroups = [];
      for (let i = 0; i < nodes.length; i++) {
        const n = nodes[i];
        if (!isTabbable(n)) continue;
        const isNamedRadio = elMatches && elGetAttr && apply(elMatches, n, ['input[type="radio"][name]']);
        const rName = isNamedRadio ? apply(elGetAttr, n, ['name']) : '';
        if (isNamedRadio && rName) {
          const fm = inputFormGet ? apply(inputFormGet, n, []) : null;
          let gm = apply(mapGet, radioByForm, [fm]);
          if (!gm) { gm = new Map(); apply(mapSet, radioByForm, [fm, gm]); }
          let grp = apply(mapGet, gm, [rName]);
          if (!grp) { grp = []; apply(mapSet, gm, [rName, grp]); apply(arrPush, radioGroups, [grp]); }
          apply(arrPush, grp, [n]);
          continue;
        }
        const ti = getEffectiveTabIndex(n);
        apply(arrPush, items, [{ el: n, ti: ti > 0 ? ti : 0, i }]);
      }
      for (let g = 0; g < radioGroups.length; g++) {
        const grp = radioGroups[g];
        let pick = null, act = null;
        for (let j = 0; j < grp.length; j++) {
          const r = grp[j];
          if (inputCheckedGet ? apply(inputCheckedGet, r, []) : r.checked) { pick = r; break; }
          if (r === activeEl) act = r;
        }
        const chosen = pick || act || grp[0];
        const ti = getEffectiveTabIndex(chosen);
        const idx = apply(arrIndexOf, nodes, [chosen]);
        apply(arrPush, items, [{ el: chosen, ti: ti > 0 ? ti : 0, i: idx >= 0 ? idx : nodes.length + g }]);
      }
      apply(arrSort, items, [(a, b) => (a.ti > 0 ? a.ti : 1e9) - (b.ti > 0 ? b.ti : 1e9) || a.i - b.i]);
      const out = [];
      for (let i = 0; i < items.length; i++) apply(arrPush, out, [items[i].el]);
      return out;
    };
    const deepActiveElement = () => {
      let cur = docActiveEl ? apply(docActiveEl, document, []) : document.activeElement;
      let depth = 0;
      while (cur && depth++ < 16) {
        let sr = null;
        try { sr = elShadowRoot ? apply(elShadowRoot, cur, []) : null; } catch (_e) { sr = null; }
        if (!sr) break;
        let next = null;
        try { next = srActiveEl ? apply(srActiveEl, sr, []) : sr.activeElement; } catch (_e) { next = null; }
        if (!next || next === cur) break;
        cur = next;
      }
      return cur;
    };
    // Task #561: while an agent may control this tab, the board hears that its viewer typed, pressed or scrolled in
    // here (at most once a second each) and never what. Ctrl+Shift+. ends that control from inside a widget too.
    let watched = false;
    const told = Object.create(null);
    const tell = (via) => {
      if (via !== 'move') locked = false;            // the board lets go of it as well
      const t = nowMs();
      if (told[via] && t - told[via] < 1000) return;
      told[via] = t;
      send({ type: 'lw:input', via });
    };
    listen(window, 'keydown', (ev) => {
      if (!watched || !ev || ev.isTrusted !== true) return;
      const code = apply(evCode, ev, []), ctrl = apply(evCtrl, ev, []), meta = apply(evMeta, ev, []), shift = apply(evShift, ev, []), alt = apply(evAlt, ev, []);
      if (code === 'Period' && ctrl && shift) {
        apply(prevent, ev, []);
        apply(stopNow, ev, []);
        send({ type: 'lw:agent-stop' });
      } else if ((meta || ctrl) && !shift && !alt && !apply(evComp, ev, []) && (code === 'KeyZ' || apply(evKey, ev, []) === 'z' || apply(evKey, ev, []) === 'Z')) {
        const n = deepActiveElement();
        if (!n || (!apply(elMatches, n, ['input, textarea']) && !isEditable(n))) send({ type: 'lw:input', via: 'undo' });
        else tell('key');
      } else tell('key');
    }, true);
    // Text typed in here is gone once the board opens another chat, so the board is told that there is some. A field
    // counts until the widget has saved that very text or its viewer has emptied it. A few characters in a one-line
    // field don't count: they are soon typed again.
    const ONE_LINE = 'input:not([type]), input[type="text"], input[type="email"], input[type="url"], input[type="tel"]';
    const SAVES = new SetCtor(['lw:act', 'lw:local', 'lw:records', 'lw:storage', 'lw:chat-send']);
    const fields = new SetCtor(), plain = (n) => apply(elMatches, n, ['input, textarea']);
    // Boxes ticked and choices made count from the third on: fewer are a filter, or soon made again. What is as the widget
    // gave it and an earlier choice in the same group don't count, and any save covers them all.
    const TICKS = 'input[type="checkbox"], input[type="radio"], input[type="number"], input[type="date"], input[type="time"], select';
    const ticks = new SetCtor();
    let acted = false, lastOwn = 0;                  // the viewer has done something in here, and when last
    let gone = null;                                 // sees when the widget takes such a field away, after "Cancel" say
    const tellUnsaved = (again) => {
      for (const all of [fields, ticks]) apply(setForEach, all, [(n) => { if (!apply(nodeConnGet, n, [])) apply(setDel, all, [n]); }]);
      const next = apply(setSize, fields, []) > 0 || apply(setSize, ticks, []) > 2;
      if (next === unsaved && again !== true) return;
      if (next !== unsaved && MO) {
        if (next) apply(moObserve, gone = new MO(tellUnsaved), [document, { childList: true, subtree: true }]);
        else apply(moDisconnect, gone, []);
      }
      if (next && !unsaved && setTimer) setTimer(recount, 1000);
      unsaved = next;
      if (watched) send({ type: 'lw:input', via: next ? 'unsaved' : 'saved' });
    };
    const textOf = (n) => apply(strTrim, String((plain(n) ? n.value : apply(nodeTextGet, n, [])) || ''), []);
    const begun = (n) => textOf(n).length > (apply(elMatches, n, [ONE_LINE]) ? 9 : 0);
    const asGiven = (n) => (n.type === 'checkbox' ? n.checked === n.defaultChecked : n.type === 'radio' ? !n.checked
      : n.selectedIndex === 0 || !n.value || n.value === n.defaultValue);
    // The widget's own "Clear" empties a field, and nothing tells us. So what is left is counted again while there is some.
    const recount = () => {
      if (!unsaved) return;
      apply(setForEach, fields, [(n) => { if (!begun(n)) apply(setDel, fields, [n]); }]);
      apply(setForEach, ticks, [(n) => { if (asGiven(n)) apply(setDel, ticks, [n]); }]);
      tellUnsaved();
      if (unsaved) setTimer(recount, 1000);
    };
    listen(window, 'reset', (ev) => {                // comes before the form is as it was given
      if (!ev || ev.isTrusted !== true || !setTimer) return;
      const form = apply(evTarget, ev, []);
      setTimer(() => {
        if (apply(evPrevented, ev, [])) return;
        for (const all of [fields, ticks]) apply(setForEach, all, [(n) => { if (n.form === form) apply(setDel, all, [n]); }]);
        tellUnsaved();
      }, 0);
    }, true);
    checkSaved = (msg) => {
      if (!apply(setHas, SAVES, [msg.type])) return;
      let json;
      try { json = stringify(msg, (_k, v) => (ArrayBuffer.isView(v) ? undefined : v)); } catch (_e) { return; }
      apply(setForEach, fields, [(n) => {
        let at = 0;                                  // piece by piece: JSON and HTML write some characters differently
        apply(strReplace, String((plain(n) ? n.value : n.innerText) || ''), [/[^"\\<>&\n\r\t\u00a0]+/g, (part) => {
          if (at >= 0) at = apply(strIdxOf, json, [apply(strTrim, part, []), at]);
          return '';
        }]);
        if (at >= 0) apply(setDel, fields, [n]);
      }]);
      apply(setClear, ticks, []);
      tellUnsaved();
    };
    listen(window, 'input', (ev) => {
      if (!ev || ev.isTrusted !== true) return;
      const tick = cmtElOf(apply(evTarget, ev, []));
      if (tick && apply(elMatches, tick, [TICKS])) {
        const { type, name, form } = tick;
        if (type === 'radio') apply(setForEach, ticks, [(x) => { if (x.type === type && x.name === name && x.form === form) apply(setDel, ticks, [x]); }]);
        apply(asGiven(tick) ? setDel : setAdd, ticks, [tick]);
        tellUnsaved();
        return;
      }
      if (watched) tell('key');
      const n = deepActiveElement();
      if (!n || !(apply(elMatches, n, [ONE_LINE + ', textarea']) || (!plain(n) && isEditable(n)))) return;
      apply(begun(n) ? setAdd : setDel, fields, [n]);
      tellUnsaved();
    }, true);
    // A finger that goes down may only be about to scroll: it counts as a press once it is lifted.
    let lastHover = 0, hoverTimer = 0, hoverPos = null, tapAt = null;
    const onPress = (ev) => {
      if (!watched || !ev || ev.isTrusted !== true) return;
      const type = apply(evType, ev, []), touch = !!evPointerType && apply(evPointerType, ev, []) === 'touch';
      if (type === 'pointermove' && !touch) {
        const t = nowMs(), x = apply(evClientX, ev, []), y = apply(evClientY, ev, []);
        if (t - lastHover >= 40) {
          lastHover = t; hoverPos = null;
          if (hoverTimer && clearTimer) { clearTimer(hoverTimer); hoverTimer = 0; }
          send({ type: 'lw:input', via: 'hover', x, y });
        } else if (setTimer) {
          hoverPos = [x, y];
          if (!hoverTimer) hoverTimer = setTimer(() => {
            hoverTimer = 0;
            if (watched && hoverPos) { lastHover = nowMs(); const p = hoverPos; hoverPos = null; send({ type: 'lw:input', via: 'hover', x: p[0], y: p[1] }); }
          }, 45);
        }
      } else if (touch && type === 'pointerdown') {
        tapAt = [evPointerId ? apply(evPointerId, ev, []) : 0, apply(evClientX, ev, []), apply(evClientY, ev, [])];
      } else if (touch && type === 'pointerup' && tapAt) {
        const pid = evPointerId ? apply(evPointerId, ev, []) : 0, x = apply(evClientX, ev, []), y = apply(evClientY, ev, []);
        if (pid === tapAt[0] && abs(x - tapAt[1]) + abs(y - tapAt[2]) <= 16) send({ type: 'lw:input', via: 'tap', x, y });
        tapAt = null;
      }
      if (type === 'pointermove' ? apply(evButtons, ev, []) && !touch : touch === (type === 'pointerup')) tell('press');
    };
    for (const type of ['pointerdown', 'pointermove', 'pointerup']) listen(window, type, onPress, { capture: true, passive: true });
    listen(document, 'mouseleave', () => {
      hoverPos = null;
      if (hoverTimer && clearTimer) { clearTimer(hoverTimer); hoverTimer = 0; }
      if (watched) send({ type: 'lw:input', via: 'leave' });
    }, { passive: true });
    for (const type of ['pointerdown', 'pointerup', 'keydown']) listen(window, type, (ev) => {
      if (ev && ev.isTrusted === true) { acted = true; lastOwn = nowMs(); }
    }, { capture: true, passive: true });
    // Only the widget knows of other work in here, a drawing say. When an agent is about to lead its viewer away it is asked
    // as any web page is, by "beforeunload".
    const stays = () => {
      if (!acted) return false;
      leaving();
      try {
        const ev = apply(evNew, document, ['BeforeUnloadEvent']);
        apply(evInit, ev, ['beforeunload', false, true]);
        apply(dispatch, window, [ev]);
        return apply(evPrevented, ev, []) || !!ev.returnValue;
      } catch (_e) { return false; }
    };
    for (const type of ['wheel', 'touchmove']) listen(window, type, (ev) => {
      if (watched && ev && ev.isTrusted === true) tell('move');
    }, { capture: true, passive: true });
    // What an agent may open in here: a deck's slides (S2), their tabs (S2T1), other tabs and folds (v1), and figures
    // (fig-1). Only these numbers leave the frame, never a name or a text, and once a local file has been read all are
    // plain v1, v2. No other control is ever pressed.
    const QUIET = 5000, SLIDE = '.hpt-viewer .hpt-slide', KINDS = SLIDE + ', [role="tab"][aria-controls], details, figure, input[type="password"]';
    const seen = (n) => apply(elRects, n, []).length > 0;
    const is = (n, sel) => apply(elMatches, n, [sel]);
    const nextFrame = () => new Prom((done) => { raf(done); setTimer(done, 60); });     // frames stand still off screen
    const listViews = (plainIds) => {
      const nodes = apply(docQueryAll, document, [KINDS]), all = [];
      let deck = null, at = 0, slides = 0, v = 0, figs = 0, secret = false;
      for (let i = 0; i < nodes.length && i < 4000; i++) {
        const n = nodes[i], x = { el: n, tab: null, slide: 0, on: false, kind: '', id: '' };
        if (is(n, 'input')) { secret = secret || seen(n); continue; }
        if (is(n, SLIDE)) { x.kind = 'slide'; deck = { el: n, n: ++slides, tabs: 0 }; }
        else if (is(n, 'figure')) x.kind = 'figure';
        else if (is(n, 'details')) x.kind = 'fold';
        else {
          x.kind = 'tab';
          x.tab = n;
          x.el = apply(docById, document, [apply(elGetAttr, n, ['aria-controls'])]);
          if (!x.el || apply(nodeHas, x.el, [n]) || !apply(isProtoOf, htmlProto, [n]) || is(n, ':disabled')) continue;
        }
        if (deck && apply(nodeHas, deck.el, [n])) x.slide = deck.n;
        x.on = x.kind === 'fold' ? apply(elGetAttr, n, ['open']) != null : seen(x.el);
        if (x.kind === 'slide' && x.on && !at) at = deck.n;
        const no = plainIds || (x.kind === 'fold') || (x.kind === 'tab' && !x.slide) ? ++v : x.kind === 'figure' ? ++figs : x.kind === 'tab' ? ++deck.tabs : deck.n;
        if (no > 999 || slides > 999) continue;
        x.id = plainIds || x.kind === 'fold' || (x.kind === 'tab' && !x.slide) ? 'v' + no : x.kind === 'figure' ? 'fig-' + no
          : 'S' + deck.n + (x.kind === 'tab' ? 'T' + no : '');
        apply(arrPush, all, [x]);
      }
      return { all, at: at || 1, secret };
    };
    // The nearest ones, if there are more than the board takes: all tabs of the open slide, slides before the tabs in them.
    const nearViews = ({ all, at }) => {
      const far = (x) => { const d = x.slide ? abs(x.slide - at) : x.on ? 0 : 1; return x.kind === 'slide' ? d * 0.34 : d + (x.kind === 'tab' ? 0 : x.kind === 'figure' ? 0.2 : 0.4); };
      const list = [];
      for (let i = 0; i < all.length; i++) apply(arrPush, list, [{ x: all[i], d: far(all[i]), i }]);
      apply(arrSort, list, [(a, b) => a.d - b.d || a.i - b.i]);
      const out = [];
      for (let i = 0; i < list.length && i < 24; i++) {
        const { x } = list[i], r = seen(x.el) ? apply(elRect, x.el, []) : null;
        apply(arrPush, out, [[x.id, x.kind === 'fold' ? (x.on ? 'open' : 'closed') : !x.on ? 'closed' : x.kind === 'tab' ? 'selected' : x.kind === 'slide' ? 'active' : 'visible',
          r && [r.left, r.top, r.right, r.bottom]]]);
      }
      return out;
    };
    // A link would lead the whole widget away: it is never pressed, nor anything in one.
    const LINK = ':any-link:not([href^="#"])';
    const press = (n) => { if (n && apply(isProtoOf, htmlProto, [n]) && !is(n, LINK + ', ' + LINK + ' *')) { lead(); apply(htmlClick, n, []); } };
    const until = async (ok) => { for (let i = 0; i < 12 && !ok(); i++) await nextFrame(); return ok(); };
    // From the outside in: a slide, the tab on it, a fold in that.
    const openView = async (id, plainIds, end) => {
      const { all } = listViews(plainIds), since = nowMs();
      locked = true;                                 // as the board has it
      let want = null;
      for (let i = 0; i < all.length; i++) if (all[i].id === id) want = all[i];
      if (!want) return false;
      for (let i = 0; i < all.length; i++) {
        const x = all[i];
        if (x.kind === 'figure' || !(x === want || apply(nodeHas, x.el, [want.tab || want.el]))) continue;
        if (x.kind === 'fold') { lead(); apply(elSetAttr, x.el, ['open', '']); }
        else if (x.kind === 'tab') { if (!seen(x.el)) press(x.tab); }
        else for (let d = x.slide - listViews(false).at; d; ) {
          press(apply(elQuery, apply(elClosest, x.el, ['.hpt-viewer']), [d > 0 ? '[data-hpt="next"]' : '[data-hpt="previous"]']));
          let now = d;
          await until(() => (now = x.slide - listViews(false).at) !== d);
          if (abs(now) >= abs(d) || nowMs() > end || lastOwn >= since) return false;      // the viewer has the widget again
          d = now;
        }
        if (!await until(() => seen(x.el))) return false;
      }
      lead();
      try { apply(elIntoView, want.el, [{ block: want.kind === 'figure' ? 'center' : 'nearest', inline: 'nearest', behavior: 'instant' }]); } catch (_e) { /* an old browser */ }
      await nextFrame();
      return seen(want.el);
    };
    // Ink lies on some of them, or ("*") somewhere in here: while they move, the board hears where they are, once a frame.
    let followed = [], inked = false, stirring = 0, told2 = '', followMO = null;
    const stir = () => { if (followed.length && !stirring) { stirring = 1; raf(whereNow); } };
    // A place that scrolls inside itself does not move. So the board hears what has scrolled, and which places hold it.
    const slid = (ev) => {
      stir();
      if (!inked) return;
      try {
        const at = apply(evTarget, ev, []), r = at === document ? null : apply(elRect, at, []), inside = [];
        for (let i = 0; r && i < followed.length; i++) if (apply(nodeHas, followed[i].el, [at])) apply(arrPush, inside, [followed[i].id]);
        send({ type: 'lw:moved', slid: r ? [r.left, r.top, r.right, r.bottom] : [0, 0, window.innerWidth, window.innerHeight], inside });
      } catch (_e) { /* an event of the widget's own making */ }
    };
    const whereNow = () => {
      const boxes = [];
      for (let i = 0; i < followed.length; i++) {
        const { id, el } = followed[i], r = cmtIsConn(el) && seen(el) ? apply(elRect, el, []) : null;
        apply(arrPush, boxes, [[id, r && [r.left, r.top, r.right, r.bottom]]]);
      }
      const now = stringify(boxes);
      if (now !== told2) { told2 = now; stirring = 1; send({ type: 'lw:moved', boxes }); }
      if (followed.length && stirring++ < 9) raf(whereNow); else stirring = 0;
    };
    const follow = (ids, plainIds) => {
      inked = ids.length > 0;
      if (inked && !followMO && MO) {
        followMO = new MO(stir);
        for (const type of ['scroll', 'resize', 'load', 'transitionend', 'animationend']) listen(window, type, type === 'scroll' ? slid : stir, { capture: true, passive: true });
      }
      if (followMO) apply(moDisconnect, followMO, []);
      const next = [], { all } = ids.length ? listViews(plainIds) : { all: [] };
      for (let i = 0; i < all.length; i++) if (apply(arrIndexOf, ids, [all[i].id]) >= 0) apply(arrPush, next, [all[i]]);
      followed = next;
      told2 = '';
      if (next.length) apply(moObserve, followMO, [document, { childList: true, subtree: true, attributes: true, characterData: true }]);
      stir();
    };
    const onViews = async (m) => {
      const say = (ok) => {
        const list = listViews(m.plain);
        send({ type: 'lw:views', id: m.id, ok, busy: nowMs() - lastOwn < QUIET, secret: list.secret, size: [window.innerWidth, window.innerHeight], views: nearViews(list) });
      };
      try {                                          // no answer is one too: the board waits only so long
        if (arrIsArray(m.follow)) follow(m.follow, m.plain);
        if (typeof m.open !== 'string') say(true);
        else say(nowMs() - lastOwn >= QUIET && await openView(m.open, m.plain, nowMs() + 3500));
      } catch (_e) { /* the widget is in the middle of something */ }
    };
    // Wave A allowlisted widget navigation/game keys (Task #567). Strictly keeps c6bb8a4a causal isolation intact.
    const AGENT_KEY_CODES = {
      ArrowUp: 'ArrowUp', ArrowDown: 'ArrowDown', ArrowLeft: 'ArrowLeft', ArrowRight: 'ArrowRight',
      Home: 'Home', End: 'End', PageUp: 'PageUp', PageDown: 'PageDown',
      ' ': 'Space', Escape: 'Escape',
      a: 'KeyA', A: 'KeyA', d: 'KeyD', D: 'KeyD',
      '0': 'Digit0', '1': 'Digit1', '2': 'Digit2', '3': 'Digit3', '4': 'Digit4',
      '5': 'Digit5', '6': 'Digit6', '7': 'Digit7', '8': 'Digit8', '9': 'Digit9',
    };
    const onAgentKey = (m) => {
      const out = { type: 'lw:key-result', id: m.id, ok: false, busy: false, secret: false };
      try {
        const k = typeof m.key === 'string' ? m.key : '';
        const code = Object.prototype.hasOwnProperty.call(AGENT_KEY_CODES, k) ? AGENT_KEY_CODES[k] : '';
        if (!code || m.ctrlKey || m.metaKey || m.altKey || m.shiftKey) { send(out); return; }
        if (listViews(true).secret) { out.secret = true; send(out); return; }
        if (nowMs() - lastOwn < QUIET) { out.busy = true; send(out); return; }
        const ae = deepActiveElement();
        if (k !== 'Escape' && ae && (isEditable(ae) || (elMatches && apply(elMatches, ae, ['input,textarea,select'])))) {
          out.busy = true;
          send(out);
          return;
        }
        locked = true;
        lead();
        const target = (ae && ae !== document.body && ae !== document.documentElement && cmtIsConn(ae))
          ? ae : (document.body || document.documentElement || window);
        const dispatchKey = k === 'A' ? 'a' : k === 'D' ? 'd' : k === 'Space' ? ' ' : k;
        const init = { key: dispatchKey, code, shiftKey: false, ctrlKey: false, altKey: false, metaKey: false, bubbles: true, cancelable: true, composed: true };
        apply(dispatch, target, [new KeyboardEvent('keydown', init)]);
        apply(dispatch, target, [new KeyboardEvent('keyup', init)]);
        out.ok = true;
      } catch (_e) { /* leave ok=false */ }
      send(out);
    };
    // The part the viewer has circled for an agent, painted out of this page. The painter comes with the question
    // (screen-paint.js), and what goes back are plain pixels and the words in the circle.
    const onPaint = async (m) => {
      const out = { type: 'lw:picture', id: m.id, ok: false }, moves = [], s = apply(docCreateEl, document, ['script']);
      try {
        const root = apply(docQuery, document, [':root']);
        apply(nodeTextSet, s, ['document.currentScript.paint=' + m.source]);
        apply(nodeAppend, root, [s]);
        apply(elRemove, s, []);
        if (!listViews(true).secret) {
          const { canvas, quote } = await s.paint(objAssign({}, m.what, { roots: [{ el: root }] }));
          out.pixels = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data.buffer;
          out.quote = quote;
          out.ok = true;
          apply(arrPush, moves, [out.pixels]);
        }
      } catch (_e) { /* the board says that there is no picture */ }
      if (port) apply(post, port, [out, moves]);
    };
    listen(window, 'keydown', (ev) => {
      const k = apply(evKey, ev, []);
      if (k === 'Escape' && !apply(evPrevented, ev, [])) {
        const check = () => { if (!apply(evPrevented, ev, [])) send({ type: 'lw:escape' }); };
        if (setTimer) setTimer(check, 0);
        else apply(promThen, promResolve(), [check]);
        return;
      }
      const code = apply(evCode, ev, []);
      const kc = evKeyCode ? apply(evKeyCode, ev, []) : 0;
      const alt = apply(evAlt, ev, []), ctrl = apply(evCtrl, ev, []);
      const meta = apply(evMeta, ev, []), shift = apply(evShift, ev, []);
      const comp = apply(evComp, ev, []), rep = apply(evRep, ev, []);
      if (ev.isTrusted === true && !apply(evPrevented, ev, []) && !comp && kc !== 229
          && !alt && !ctrl && !meta && !shift && !rep
          && (code === 'Backquote' || k === '`')) {
        const ae = deepActiveElement();
        if (ae && (isEditable(ae) || (elMatches && apply(elMatches, ae, ['input,textarea,select,[role="menu"],[role="listbox"],[role="combobox"]'])))) return;
        const check = () => { if (!apply(evPrevented, ev, [])) send({ type: 'lw:close-shortcut' }); };
        if (setTimer) setTimer(check, 0);
        else apply(promThen, promResolve(), [check]);
        return;
      }
      if (k >= '0' && k <= '9' && ev.isTrusted === true && !apply(evPrevented, ev, [])
          && !alt && !ctrl && !meta && !shift && !comp && kc !== 229 && !rep
          && !apply(setHas, capturedDigits, [k])) {
        const ae = deepActiveElement();
        if (ae && (isEditable(ae) || (elMatches && apply(elMatches, ae, ['input,textarea,select,[role="menu"],[role="listbox"],[role="combobox"]'])))) return;
        const check = () => { if (!apply(evPrevented, ev, []) && !apply(setHas, capturedDigits, [k])) send({ type: 'lw:hotkey', key: k }); };
        if (setTimer) setTimer(check, 0);
        else apply(promThen, promResolve(), [check]);
      }
    });
    // Task #440: on a zoomed board, Space held in a widget that leaves Space alone pans the board, as it does over the
    // rest of Lyra. Controls that use Space keep it, and a widget that calls preventDefault on Space (a game, a
    // player) keeps it too: the check runs after the widget's own handlers. While armed, held Space never scrolls
    // the frame; any other key, a blur or a hidden page lets go.
    const SPACE_KEEP = 'input,textarea,select,button,a[href],summary,[contenteditable]:not([contenteditable="false"]),'
      + '[role="textbox"],[role="searchbox"],[role="combobox"],[role="listbox"],[role="menu"],[role="menuitem"],'
      + '[role="menuitemcheckbox"],[role="menuitemradio"],[role="checkbox"],[role="radio"],[role="switch"],'
      + '[role="slider"],[role="spinbutton"],[role="button"]';
    const isSpaceKey = (ev) => apply(evCode, ev, []) === 'Space' || apply(evKey, ev, []) === ' ';
    const keepsSpace = (n) => {
      if (!n) return false;
      if (isEditable(n)) return true;
      try { return !!(elMatches && apply(elMatches, n, [SPACE_KEEP])); } catch (_e) { return false; }
    };
    listen(window, 'keydown', (ev) => {
      if (!isSpaceKey(ev)) { if (spaceHeld || spacePan) spaceOff(false); return; }
      if (spacePan) { apply(prevent, ev, []); return; }
      if (ev.isTrusted !== true || !zoomed || !zoomable || apply(evRep, ev, [])) return;
      if (apply(evAlt, ev, []) || apply(evCtrl, ev, []) || apply(evMeta, ev, []) || apply(evShift, ev, []) || apply(evComp, ev, [])) return;
      if (evKeyCode && apply(evKeyCode, ev, []) === 229) return;
      if (keepsSpace(deepActiveElement()) || keepsSpace(apply(evTarget, ev, []))) return;
      spaceHeld = true;
      const check = () => {
        if (!spaceHeld || spacePan || apply(evPrevented, ev, []) || !zoomed || !zoomable) return;
        spacePan = true;
        send({ type: 'lw:space-arm', on: true });
      };
      if (setTimer) setTimer(check, 0);
      else apply(promThen, promResolve(), [check]);
    });
    listen(window, 'keyup', (ev) => {
      if (!isSpaceKey(ev)) return;
      if (spacePan) apply(prevent, ev, []);
      spaceOff(true);
    });
    listen(window, 'blur', () => spaceOff(false));
    listen(document, 'visibilitychange', () => { if (docHidden && apply(docHidden, document, [])) spaceOff(false); });
    listen(window, 'keydown', (ev) => {
      if (!trapTab || !ev || apply(evPrevented, ev, [])) return;
      if (apply(evKey, ev, []) !== 'Tab') return;
      if (apply(evAlt, ev, []) || apply(evCtrl, ev, []) || apply(evMeta, ev, []) || apply(evComp, ev, [])) return;
      const shift = !!apply(evShift, ev, []);
      const list = tabbables();
      const activeEl = docActiveEl ? apply(docActiveEl, document, []) : document.activeElement;
      if (!list.length) {
        apply(prevent, ev, []);
        send({ type: 'lw:tab-out', dir: shift ? -1 : 1 });
        return;
      }
      const idx = apply(arrIndexOf, list, [activeEl]);
      if (!shift) {
        let atEnd = idx === list.length - 1;
        if (!atEnd && idx < 0 && activeEl && activeEl !== document.body && activeEl !== document.documentElement && docCmpPos) {
          const last = list[list.length - 1];
          const lastTi = getEffectiveTabIndex(last);
          if (!lastTi && (apply(docCmpPos, last, [activeEl]) & 4)) atEnd = true;
        }
        if (atEnd) {
          apply(prevent, ev, []);
          send({ type: 'lw:tab-out', dir: 1 });
        }
      } else {
        let atStart = !activeEl || activeEl === document.body || activeEl === document.documentElement || idx === 0;
        if (!atStart && idx < 0 && activeEl && docCmpPos) {
          const first = list[0];
          const firstTi = getEffectiveTabIndex(first);
          if (!firstTi && (apply(docCmpPos, activeEl, [first]) & 4)) atStart = true;
        }
        if (atStart) {
          apply(prevent, ev, []);
          send({ type: 'lw:tab-out', dir: -1 });
        }
      }
    });
    listen(window, 'keydown', (ev) => {
      if (!ev || ev.isTrusted !== true || !zoomable) return;
      const k = apply(evKey, ev, []), code = apply(evCode, ev, []);
      const alt = apply(evAlt, ev, []), meta = apply(evMeta, ev, []);
      const ctrl = apply(evCtrl, ev, []), shift = apply(evShift, ev, []), comp = apply(evComp, ev, []);
      if (!comp && !ctrl && !shift && (k === '0' || code === 'Digit0' || code === 'Numpad0') &&
          (isMac ? ((meta && !alt) || (alt && !meta)) : (alt && !meta))) {
        apply(prevent, ev, []);
        if (alt) altArmed = true;
        zoomArmed = false;
        send({ type: 'lw:zoom-reset' });
        return;
      }
      if (k === 'Alt' || (isMac && k === 'Meta')) {
        const a = alt || k === 'Alt', m = meta || k === 'Meta';
        const ok = !comp && !ctrl && !shift && (isMac ? ((a && !m) || (m && !a)) : (a && !m));
        if (ok) {
          if (a) altArmed = true;
          const now = nowMs();
          if (!zoomArmed || (!apply(evRep, ev, []) && now - lastArmAt > 400) || now - lastArmAt > 800) {
            lastArmAt = now;
            zoomArmed = true;
            send({ type: 'lw:zoom-arm', on: true });
          }
        } else {
          setZoomArm(false);
        }
      } else if (zoomArmed || altArmed) {
        altArmed = false;
        setZoomArm(false);
      }
    }, true);
    listen(window, 'keyup', (ev) => {
      if (!ev || ev.isTrusted !== true) return;
      const k = apply(evKey, ev, []);
      if (k === 'Alt') {
        const was = altArmed;
        altArmed = false;
        if (was && zoomable) apply(prevent, ev, []);
        if (was) { zoomArmed = false; send({ type: 'lw:zoom-arm', on: false, altReleased: true }); }
        else setZoomArm(false);
      } else if (isMac && k === 'Meta') {
        setZoomArm(false);
      }
    }, true);
    listen(window, 'mousedown', (ev) => {
      if (ev && ev.isTrusted === true && zoomed && zoomable && apply(evButton, ev, []) === 1) {
        apply(prevent, ev, []);
      }
    }, true);
    let suppressingFocusActivate = 0;
    listen(window, 'focus', (ev) => {
      if (ev && ev.isTrusted === true && !suppressingFocusActivate) send({ type: 'lw:activate', via: 'focus' });
    });
    listen(window, 'pointerdown', (ev) => {
      if (!ev || ev.isTrusted !== true) return;
      send({ type: 'lw:activate', via: 'pointer' });
      const btn = apply(evButton, ev, []);
      if (btn !== 1) {
        if (btn === 0 && winFocus) {
          const raw = apply(evTarget, ev, []);
          const el = raw && nodeType && apply(nodeType, raw, []) === 1 ? raw : (raw && parentEl ? apply(parentEl, raw, []) : null);
          if (!el || !elClosest || !apply(elClosest, el, ['input, textarea, select, button, a, [contenteditable], [tabindex]'])) {
            lastInnerFocus = null;
            try { winFocus(); } catch (_e) { /* ignore */ }
          }
        }
        return;
      }
      clearCancelledAux();
      suppressAuxUntil = 0;
      if (!zoomed || !zoomable) return;
      const pt = evPointerType ? apply(evPointerType, ev, []) : 'mouse';
      if (pt && pt !== 'mouse' && pt !== 'pen') return;
      const sx = apply(evScreenX, ev, []), sy = apply(evScreenY, ev, []);
      const cx = apply(evClientX, ev, []), cy = apply(evClientY, ev, []);
      if (!isFiniteNum(sx) || !isFiniteNum(sy) || !isFiniteNum(cx) || !isFiniteNum(cy)) return;
      if (panActive) stopPan(true);
      panActive = true;
      panPid = evPointerId ? apply(evPointerId, ev, []) : null;
      panType = pt || 'mouse';
      panStartX = sx;
      panStartY = sy;
      panStartCX = cx;
      panStartCY = cy;
      panScaleMode = 0;
      panMoved = false;
      panCapEl = null;
      panDx = 0;
      panDy = 0;
      panDirty = false;
      if (setCap && panPid != null) {
        const raw = evTarget ? apply(evTarget, ev, []) : null;
        const nt = raw ? (nodeType ? apply(nodeType, raw, []) : raw.nodeType) : 0;
        const capEl = (nt === 1 ? raw : (raw && (parentEl ? apply(parentEl, raw, []) : raw.parentElement))) || document.documentElement;
        try {
          apply(setCap, capEl, [panPid]);
          panCapEl = capEl;
        } catch (_e) { /* ignore */ }
      }
      listen(window, 'pointermove', onPanMove, { passive: false, capture: true });
      listen(window, 'pointerup', onPanUp, true);
      listen(window, 'pointercancel', onPanCancel, true);
      send({ type: 'lw:pan-start' });
    }, true);
    listen(window, 'auxclick', (ev) => {
      if (ev && ev.isTrusted === true && apply(evButton, ev, []) === 1 && (pendingCancelledAux || nowMs() < suppressAuxUntil)) {
        clearCancelledAux();
        suppressAuxUntil = 0;
        apply(prevent, ev, []);
        apply(stopNow, ev, []);
      }
    }, true);
    listen(window, 'blur', () => { altArmed = false; setZoomArm(false); if (panActive) stopPan(true); });
    listen(document, 'visibilitychange', () => {
      if (docHidden ? apply(docHidden, document, []) : document.hidden) { altArmed = false; setZoomArm(false); if (panActive) stopPan(true); }
    });
    const api = {
      version: 1,
      get viewer() { return ctx && ctx.viewer; },
      get state() { return ctx && ctx.state; },
      get viewport() { return ctx && ctx.viewport; },
      onState(cb) { subs.state.push(cb); if (ctx) cb(ctx.state); },
      onTheme(cb) { subs.theme.push(cb); if (ctx) cb(ctx.theme); },
      onViewport(cb) { subs.viewport.push(cb); if (ctx) cb(ctx.viewport); },
      onRestore(cb) { subs.restore.push(cb); if (ctx && ctx.local) cb(ctx.local); },
      act(name, payload, el) {
        if (!port) return Promise.reject({ code: 'not_ready', message: 'The widget is still starting.' });
        if (!active()) return Promise.reject({ code: 'no_gesture', message: 'Actions need a click or a key press.' });
        if (pending.size) return Promise.reject({ code: 'busy', message: 'The last action is still on its way.' });
        const id = NONCE.slice(0, 8) + '-' + Date.now().toString(36) + '-' + (++seq);
        if (el) { el.setAttribute('aria-busy', 'true'); el.disabled = true; }
        send({ type: 'lw:act', id, name: String(name), payload: payload === undefined ? {} : payload });
        return new Promise((resolve, reject) => pending.set(id, { resolve, reject, el }));
      },
      resize(height) {
        if (!height) { manualH = 0; measure(); return; }
        const next = Math.ceil(Number(height));
        if (Number.isFinite(next) && next > 0) {
          manualH = next;
          reportHeight(next);
        }
      },
      expand() { if (active()) send({ type: 'lw:expand' }); },
      saveLocal(obj) { send({ type: 'lw:local', data: obj, led: isLed() }); },
      announce(text) { send({ type: 'lw:announce', text: String(text).slice(0, 200) }); },
      captureKeys(keys) { return setCapturedDigits(keys); },
      features: feat,
    };
    // The host answers only for people this viewer can already see in this chat or org, always as data: URIs.
    if (feat.avatars) {
      api.avatars = freeze({
        get(ids) {
          const list = (Array.isArray(ids) ? ids : [ids]).slice(0, 64).map(String).filter((x) => /^[0-9]{1,19}$/.test(x));
          return call('lw:avatars', { ids: list }).then(keepFaces);
        },
        url(id) { const v = faces[String(id)]; return typeof v === 'string' ? v : null; },
        onChange(cb) { subs.avatars.push(cb); },
      });
    }
    // Silent chat (live widgets): lines go to this widget's timeline, never to the conversation or an agent's turn.
    if (feat.chat) {
      api.chat = freeze({
        list(opts) {
          const o = opts || {};
          return call('lw:chat-list', { afterId: o.afterId == null ? o.after_id : o.afterId, limit: o.limit });
        },
        send(body) {
          const text = typeof body === 'string' ? body.trim() : '';
          const n = Array.from(text).length;
          if (!n || n > 300) return Promise.reject({ code: 'bad_body', message: 'A chat line takes 1 to 300 characters.' });
          if (!active()) return Promise.reject({ code: 'no_gesture', message: 'Sending needs a click or a key press.' });
          return call('lw:chat-send', { body: text });
        },
        onMessage(cb) { subs.chat.push(cb); },
        onChat(cb) { subs.chat.push(cb); },
      });
    }
    // One real press buys one use: author code can neither forge a trusted event nor turn one click into many. Each caller
    // counts its own, so a click on a link that also saves an open edit still does both.
    const pressMeter = () => {
      let pressAt = 0, downAt = 0;
      const press = (ev) => {
        if (!ev || ev.isTrusted !== true) return;
        const t = nowMs(), type = apply(evType, ev, []);
        if (type === 'click') { if (t - downAt > 1500) pressAt = t; return; }   // its own press counted already
        if (type === 'keydown' && evRep && apply(evRep, ev, [])) return;        // a held key is one press
        pressAt = downAt = t;
      };
      listen(window, 'pointerdown', press, true);
      listen(window, 'keydown', press, true);
      listen(window, 'click', press, true);
      return () => {
        if (!active() || !pressAt || nowMs() - pressAt > 5000) return false;
        pressAt = 0;
        return true;
      };
    };
    // Records (Task #437): entries, replies and reactions the server keeps with this widget. Reads need nothing. Every
    // write spends one real press.
    if (feat.records) {
      const spend = pressMeter();
      const ask = (op, args) => callMedia('lw:records', { op, args: args === undefined || args === null ? {} : args });   // waits for the start
      const write = (op, args) => {
        if (!spend()) return promReject({ code: 'no_gesture', message: 'Each change needs its own click or key press.' });
        return ask(op, args);
      };
      const withId = (id, args) => objAssign({}, args, { id });
      api.records = freeze({
        list(opts) { return ask('list', opts); },
        get(id, opts) { return ask('get', withId(id, opts)); },
        search(opts) { return ask('search', opts); },
        inbox(opts) { return ask('inbox', opts); },
        create(entry) { return write('create', entry); },
        edit(id, changes) { return write('edit', withId(id, changes)); },
        remove(id) { return write('remove', { id }); },
        moderate(id, opts) { return write('moderate', withId(id, opts)); },
        markRead(opts) { return ask('markRead', opts); },
        markInboxRead() { return ask('markInboxRead'); },
        export() { return write('export'); },                          // the board saves the file: a frame cannot
        onChange(cb) {
          if (typeof cb !== 'function') return () => {};
          subs.records.push(cb);
          return () => { const i = subs.records.indexOf(cb); if (i >= 0) subs.records.splice(i, 1); };
        },
      });
      api.react = (id, value) => write('react', { id, value });
    }
    // Tasks #442 and #485: a press on a link takes the viewer to a message (or opens the widget it carries), or to a task's
    // chat. The widget says which of the two it means. It resolves to undefined before anything is looked up: the frame never
    // hears whether the target exists or who may see it.
    if (feat.open) {
      const spend = pressMeter();
      api.open = (target) => {
        const t = target && typeof target === 'object' ? target : {}, message = t.message ?? null, task = t.task ?? null;
        const id = task === null ? message : task;
        if ((message !== null && task !== null) || !isSafeInt(id) || id <= 0) {
          return promReject({ code: 'bad_args', message: 'Pass { message: id } or { task: id }, with a number.' });
        }
        if (!spend()) return promReject({ code: 'no_gesture', message: 'Each link needs its own click or key press.' });
        return call('lw:host', task === null ? { action: 'message.open', args: { message, chat: t.chat === true } }
          : { action: 'task.open', args: { task } });
      };
    }
    // Storage (Task #454): small personal data the board keeps for this viewer and this widget, in this browser only.
    // A value travels as JSON text made at the moment of the call, so a later change to it is not saved.
    if (feat.storage) {
      const ask = (op, key, json) => callMedia('lw:storage', { op, key, json });                 // waits for the start
      const withKey = (op, key, json) => (typeof key === 'string' ? ask(op, key, json)
        : promReject({ code: 'bad_key', message: 'A storage key is text of 1 to 64 characters.' }));
      api.storage = freeze({
        get(key) { return apply(promThen, withKey('get', key), [(json) => (typeof json === 'string' ? parse(json) : null)]); },
        set(key, value) {
          let json;
          try { json = stringify(value); } catch (_e) { /* circular, a BigInt, or a toJSON that throws */ }
          return typeof json === 'string' ? withKey('set', key, json)
            : promReject({ code: 'bad_value', message: 'Only a value that JSON can hold can be saved.' });
        },
        remove(key) { return withKey('remove', key); },
        clear() { return ask('clear'); },
        keys() { return ask('keys'); },
      });
    }
    // Header line (Task #461): a short text the board shows in the Owner's header, also while the widget is closed.
    // The widget describes it as data; only the Owner turns it on. set() resolves to { on }.
    let runwayNow = null;
    if (feat.island) {
      api.island = freeze({
        set(line) {
          let json;
          try { json = stringify(line); } catch (_e) { /* circular, a BigInt, or a toJSON that throws */ }
          return typeof json === 'string' ? callMedia('lw:island', { json })
            : promReject({ code: 'bad_line', message: 'A header line is an object that JSON can hold.' });
        },
        clear() { return callMedia('lw:island', { json: null }); },
        // Task #514: how the widget's runway stands in this window: { on, mobile, state, width, taken, mode, label }. Known once
        // set() has given one, and told again whenever it changes.
        onRunway(cb) {
          if (typeof cb !== 'function') return () => {};
          subs.runway.push(cb);
          if (runwayNow) { try { cb(runwayNow); } catch (e) { report(e); } }
          return () => {
            const idx = subs.runway.indexOf(cb);
            if (idx >= 0) subs.runway.splice(idx, 1);
          };
        },
      });
    }
    // Task #505: read-only cross-widget public state reads and live subscriptions (viewer ACL authoritative on server).
    const watchSubs = new MapCtor();
    const watchLatest = new MapCtor();
    const watchClone = (v) => (v == null ? null : parse(stringify(v)));
    if (feat.watch) {
      listen(window, 'pagehide', () => {
        bridgeClosed = true;
        clearPreMedia('The widget is closing.');
        apply(mapClear, watchSubs, []);
        apply(mapClear, watchLatest, []);
      }, false);
      api.readPublic = (messageId) => {
        if (!isSafeInt(messageId) || messageId <= 0) {
          return promReject({ code: 'bad_args', message: 'Message ID must be a positive integer.' });
        }
        return callMedia('lw:watch-read', { messageId });
      };
      api.watch = (messageId, cb) => {
        if (typeof cb !== 'function') return () => {};
        if (!isSafeInt(messageId) || messageId <= 0) {
          apply(promThen, promResolve(), [() => {
            try { cb(null, { code: 'bad_args', message: 'Message ID must be a positive integer.' }); } catch (e) { report(e); }
          }]);
          return () => {};
        }
        let set = apply(mapGet, watchSubs, [messageId]);
        const first = !set || !(setSize ? apply(setSize, set, []) : set.size);
        if (!set) { set = new SetCtor(); apply(mapSet, watchSubs, [messageId, set]); }
        apply(setAdd, set, [cb]);
        let activeSub = true;
        if (first) {
          apply(promThen, callMedia('lw:watch-sub', { messageId }), [
            () => {},
            (err) => {
              const curSet = apply(mapGet, watchSubs, [messageId]);
              if (curSet !== set || !(setSize ? apply(setSize, curSet, []) : curSet.size)) return;
              apply(mapDel, watchSubs, [messageId]);
              apply(mapDel, watchLatest, [messageId]);
              const eObj = err && typeof err === 'object'
                ? objAssign({}, err)
                : { code: 'unavailable', message: 'Widget state is not available.' };
              const list = [];
              apply(setForEach, curSet, [(fn) => apply(arrPush, list, [fn])]);
              for (let i = 0; i < list.length; i++) {
                try { list[i](null, objAssign({}, eObj)); } catch (e) { report(e); }
              }
            },
          ]);
        } else {
          const cached = apply(mapGet, watchLatest, [messageId]);
          if (cached) {
            apply(promThen, promResolve(), [() => {
              if (!activeSub) return;
              try {
                cb(cached.ok ? watchClone(cached.snap) : null, cached.ok ? null : objAssign({}, cached.err));
              } catch (e) { report(e); }
            }]);
          }
        }
        return () => {
          if (!activeSub) return;
          activeSub = false;
          const curSet = apply(mapGet, watchSubs, [messageId]);
          if (!curSet) return;
          apply(setDel, curSet, [cb]);
          if (!(setSize ? apply(setSize, curSet, []) : curSet.size)) {
            apply(mapDel, watchSubs, [messageId]);
            apply(mapDel, watchLatest, [messageId]);
            if (port) {
              send({ type: 'lw:watch-unsub', messageId });
            } else {
              for (let i = preMediaQueue.length - 1; i >= 0; i--) {
                const q = preMediaQueue[i];
                if (q.type === 'lw:watch-sub' && q.data && q.data.messageId === messageId) {
                  if (q.timer != null && clearTimer) clearTimer(q.timer);
                  apply(arrSplice, preMediaQueue, [i, 1]);
                  q.resolve(undefined);
                }
              }
            }
          }
        };
      };
    }
    // Host-managed P2P audio (asset IDs only; URLs, Blobs, WebRTC and cache stay in the parent board).
    if (feat.audio) {
      const okAsset = (id) => typeof id === 'number' && Number.isSafeInteger(id) && id > 0;
      api.audio = freeze({
        present(assetId, opts) {
          if (!okAsset(assetId)) return Promise.reject({ code: 'bad_asset_id', message: 'Asset ID must be a positive integer.' });
          return call('lw:audio-present', { assetId, embedded: !!opts && opts.controls === 'embedded' });
        },
        play(assetId, opts) {
          if (!okAsset(assetId)) return Promise.reject({ code: 'bad_asset_id', message: 'Asset ID must be a positive integer.' });
          if (!active()) return Promise.reject({ code: 'no_gesture', message: 'Playback needs a click or a key press.' });
          const at = opts && typeof opts.at === 'number' && isFiniteNum(opts.at) && opts.at >= 0 ? opts.at : undefined;
          return call('lw:audio-play', { assetId, at });
        },
        pause(assetId) {
          if (!okAsset(assetId)) return Promise.reject({ code: 'bad_asset_id', message: 'Asset ID must be a positive integer.' });
          return call('lw:audio-pause', { assetId });
        },
        seek(assetId, seconds) {
          if (!okAsset(assetId) || typeof seconds !== 'number' || !isFiniteNum(seconds) || seconds < 0) {
            return Promise.reject({ code: 'bad_seek', message: 'Seek requires a valid asset ID and time.' });
          }
          return call('lw:audio-seek', { assetId, seconds });
        },
        onChange(cb) {
          if (typeof cb !== 'function') return () => {};
          subs.audio.push(cb);
          return () => {
            const idx = subs.audio.indexOf(cb);
            if (idx >= 0) subs.audio.splice(idx, 1);
          };
        },
      });
    }
    // Task #382: host-proxied image media bridge. Bytes transfer zero-copy over MessagePort; frame owns blob:null URLs.
    const normMediaId = (id) => {
      if (typeof id === 'number') return isSafeInt(id) && id > 0 ? id : null;
      if (typeof id === 'string' && apply(reTest, MEDIA_ID_RE, [id])) {
        const n = Number(id);
        return isSafeInt(n) && n > 0 ? n : null;
      }
      return null;
    };
    const normMediaSize = (opts) => {
      if (opts === undefined || opts === null) return 'view';
      if (typeof opts === 'object' && !arrIsArray(opts)) {
        const s = opts.size;
        return s === undefined ? 'view' : (s === 'thumb' || s === 'view' ? s : null);
      }
      return null;
    };
    const normUrlSize = (opts) => {
      if (opts === undefined || opts === null) return 'view';
      if (typeof opts === 'string') return opts === 'thumb' || opts === 'view' ? opts : null;
      return normMediaSize(opts);
    };
    const mediaTouch = (k) => {
      const e = apply(mapGet, mediaCache, [k]);
      if (!e) return null;
      apply(mapDel, mediaCache, [k]);
      apply(mapSet, mediaCache, [k, e]);
      return e;
    };
    const mediaEvictOne = (k) => {
      const prevGen = apply(mapGet, mediaKeyGen, [k]) || 0;
      apply(mapSet, mediaKeyGen, [k, prevGen + 1]);
      apply(mapDel, mediaInflight, [k]);
      const e = apply(mapGet, mediaCache, [k]);
      if (!e) return;
      apply(mapDel, mediaCache, [k]);
      mediaBytes -= e.bytes;
      try { revokeObjUrl(e.url); } catch (_e) { /* ignore */ }
    };
    const mediaEvictId = (nid, size) => {
      if (size === 'thumb' || size === 'view') mediaEvictOne(nid + ':' + size);
      else { mediaEvictOne(nid + ':thumb'); mediaEvictOne(nid + ':view'); }
    };
    const mediaClearAll = () => {
      mediaGlobalGen += 1;
      apply(mapClear, mediaInflight, []);
      const it = apply(mapKeys, mediaCache, []);
      for (;;) {
        const step = apply(iterNext, it, []);
        if (step.done) break;
        const e = apply(mapGet, mediaCache, [step.value]);
        if (e) { try { revokeObjUrl(e.url); } catch (_e) { /* ignore */ } }
      }
      apply(mapClear, mediaCache, []);
      mediaBytes = 0;
    };
    const mediaPut = (k, id, size, url, bytes) => {
      const existing = apply(mapGet, mediaCache, [k]);
      if (existing) {
        apply(mapDel, mediaCache, [k]);
        mediaBytes -= existing.bytes;
        try { revokeObjUrl(existing.url); } catch (_e) { /* ignore */ }
      }
      while (apply(mapSize, mediaCache, []) >= MEDIA_MAX_ENTRIES || (apply(mapSize, mediaCache, []) > 0 && mediaBytes + bytes > MEDIA_MAX_BYTES)) {
        const first = apply(iterNext, apply(mapKeys, mediaCache, []), []);
        if (first.done) break;
        const victim = apply(mapGet, mediaCache, [first.value]);
        apply(mapDel, mediaCache, [first.value]);
        if (victim) {
          mediaBytes -= victim.bytes;
          try { revokeObjUrl(victim.url); } catch (_e) { /* ignore */ }
        }
      }
      apply(mapSet, mediaCache, [k, { url, bytes, id, size }]);
      mediaBytes += bytes;
      return url;
    };
    if (feat.media) {
      listen(window, 'pagehide', () => {
        bridgeClosed = true;
        clearPreMedia('The widget is closing.');
        mediaClearAll();
      }, false);
      api.media = freeze({
        get(id, opts) {
          const size = normMediaSize(opts);
          if (!size) return promReject({ code: 'bad_size', message: 'Media size must be "thumb" or "view".' });
          const nid = normMediaId(id);
          if (!nid) return promResolve(null);
          const k = nid + ':' + size;
          const hit = mediaTouch(k);
          if (hit) return promResolve(hit.url);
          const inf = apply(mapGet, mediaInflight, [k]);
          if (inf) return inf;
          const g0 = mediaGlobalGen, kg0 = apply(mapGet, mediaKeyGen, [k]) || 0;
          const p = callMedia('lw:media-get', { mediaId: nid, size }).then((res) => {
            if (apply(mapGet, mediaInflight, [k]) === p) apply(mapDel, mediaInflight, [k]);
            if (mediaGlobalGen !== g0 || (apply(mapGet, mediaKeyGen, [k]) || 0) !== kg0) return null;
            if (!res || typeof res !== 'object' || !(res.buf instanceof ArrayBuf)) return null;
            const mime = typeof res.mime === 'string' && MEDIA_MIMES_OK[res.mime] ? res.mime : null;
            const bytes = abByteLen ? apply(abByteLen, res.buf, []) : res.buf.byteLength;
            if (!mime || !(bytes > 0 && bytes <= MEDIA_MAX_ITEM_BYTES)) return null;
            const url = createObjUrl(new BlobCtor([res.buf], { type: mime }));
            return mediaPut(k, nid, size, url, bytes);
          }, (err) => {
            if (apply(mapGet, mediaInflight, [k]) === p) apply(mapDel, mediaInflight, [k]);
            throw err;
          });
          apply(mapSet, mediaInflight, [k, p]);
          return p;
        },
        url(id, opts) {
          const nid = normMediaId(id);
          if (!nid) return null;
          const size = normUrlSize(opts);
          if (!size) return null;
          const hit = mediaTouch(nid + ':' + size);
          return hit ? hit.url : null;
        },
        list() {
          return callMedia('lw:media-list', {});
        },
        revoke(id, size) {
          const nid = normMediaId(id);
          if (!nid) return;
          if (size === undefined || size === null) { mediaEvictId(nid); return; }
          const s = typeof size === 'string' ? size : (size && typeof size === 'object' ? size.size : null);
          if (s === 'thumb' || s === 'view') mediaEvictId(nid, s);
        },
        open(id, opts) {
          const nid = normMediaId(id);
          if (!nid) return promReject({ code: 'bad_id', message: 'Media ID must be a positive integer.' });
          if (!active()) return promReject({ code: 'no_gesture', message: 'Opening an image needs a click or a key press.' });
          const o = opts && typeof opts === 'object' && !arrIsArray(opts) ? opts : {};
          const alt = typeof o.alt === 'string' ? o.alt.slice(0, 300) : '';
          let gallery = null;
          if (o.gallery === true) {
            gallery = true;
          } else if (arrIsArray(o.gallery)) {
            gallery = [];
            for (let i = 0; i < o.gallery.length && gallery.length < 32; i++) {
              const raw = o.gallery[i];
              if (raw && typeof raw === 'object') {
                const gid = normMediaId(raw.id);
                if (gid) gallery.push({ id: gid, alt: typeof raw.alt === 'string' ? raw.alt.slice(0, 300) : '' });
              } else {
                const gid = normMediaId(raw);
                if (gid) gallery.push({ id: gid, alt: '' });
              }
            }
          }
          lastLightboxFocus = docActiveEl ? apply(docActiveEl, document, []) : document.activeElement;
          return call('lw:media-open', { mediaId: nid, alt, gallery });
        },
      });
    }
    const normFileId = (id) => (typeof id === 'string' && apply(reTest, FILE_ID_RE, [id]) ? id : null);
    if (feat.files) {
      const normFileNote = (n) => (typeof n === 'string' ? apply(strSlice, apply(strTrim, n, []), [0, 200]) : '');
      const normFileAccept = (a) => {
        if (typeof a === 'string') {
          const s = apply(strSlice, apply(strTrim, a, []), [0, 64]);
          return s ? [s] : null;
        }
        if (arrIsArray(a)) {
          const out = [];
          for (let i = 0; i < a.length && out.length < 16; i++) {
            if (typeof a[i] !== 'string') continue;
            const s = apply(strSlice, apply(strTrim, a[i], []), [0, 64]);
            if (s) apply(arrPush, out, [s]);
          }
          return out.length ? out : null;
        }
        return null;
      };
      api.files = freeze({
        pick(opts) {
          const o = opts && typeof opts === 'object' && !arrIsArray(opts) ? opts : {};
          const kind = o.kind === undefined ? 'file' : o.kind;
          if (kind !== 'file' && kind !== 'folder') return promReject({ code: 'not_allowed', message: 'Kind must be "file" or "folder".' });
          if (!port) return promReject({ code: 'not_ready', message: 'The widget is still starting.' });
          if (!active()) return promReject({ code: 'no_gesture', message: 'Opening a file needs a click or a key press.' });
          return call('lw:files-pick', { kind, accept: normFileAccept(o.accept), note: normFileNote(o.note) });
        },
        pickDir(opts) {
          const o = opts && typeof opts === 'object' && !arrIsArray(opts) ? opts : {};
          if (!port) return promReject({ code: 'not_ready', message: 'The widget is still starting.' });
          if (!active()) return promReject({ code: 'no_gesture', message: 'Opening a folder needs a click or a key press.' });
          return call('lw:files-pick', { kind: 'folder', accept: null, note: normFileNote(o.note) });
        },
        recent() {
          return call('lw:files-recent', {});
        },
        reopen(token) {
          if (typeof token !== 'string' || !token || token.length > 128) return promReject({ code: 'bad_handle', message: 'Invalid remembered file token.' });
          if (!port) return promReject({ code: 'not_ready', message: 'The widget is still starting.' });
          if (!active()) return promReject({ code: 'no_gesture', message: 'Reopening a file needs a click or a key press.' });
          return call('lw:files-reopen', { token });
        },
        listDir(id, opts) {
          const hid = normFileId(id);
          if (!hid) return promReject({ code: 'bad_handle', message: 'Unknown or closed file handle.' });
          const o = opts && typeof opts === 'object' && !arrIsArray(opts) ? opts : {};
          return call('lw:files-list', { handleId: hid, path: o.path, cursor: o.cursor, limit: o.limit });
        },
        stat(id, opts) {
          const hid = normFileId(id);
          if (!hid) return promReject({ code: 'bad_handle', message: 'Unknown or closed file handle.' });
          const o = opts && typeof opts === 'object' && !arrIsArray(opts) ? opts : null;
          return call('lw:files-stat', { handleId: hid, path: o ? o.path : undefined });
        },
        readText(id, opts) {
          const hid = normFileId(id);
          if (!hid) return promReject({ code: 'bad_handle', message: 'Unknown or closed file handle.' });
          const o = opts && typeof opts === 'object' && !arrIsArray(opts) ? opts : null;
          return call('lw:files-read-text', { handleId: hid, path: o ? o.path : undefined });
        },
        readSlice(id, opts) {
          const hid = normFileId(id);
          if (!hid) return promReject({ code: 'bad_handle', message: 'Unknown or closed file handle.' });
          const o = opts && typeof opts === 'object' && !arrIsArray(opts) ? opts : null;
          if (!o || !isSafeInt(o.start) || !isSafeInt(o.end) || o.start < 0 || o.end < o.start) {
            return promReject({ code: 'bad_range', message: 'Invalid byte range.' });
          }
          if (o.end - o.start > FILE_SLICE_MAX) {
            return promReject({ code: 'too_large', message: 'Slice exceeds the 16 MiB limit.' });
          }
          return call('lw:files-read-slice', { handleId: hid, path: o.path, start: o.start, end: o.end });
        },
        close(id) {
          const hid = normFileId(id);
          if (!hid) return promReject({ code: 'bad_handle', message: 'Unknown or closed file handle.' });
          return call('lw:files-close', { handleId: hid });
        },
      });
    }
    if (feat.files && feat.hdf5) {
      api.hdf5 = freeze({
        open(id, opts) {
          const hid = normFileId(id);
          if (!hid) return promReject({ code: 'bad_handle', message: 'Unknown or closed file handle.' });
          const o = opts && typeof opts === 'object' && !arrIsArray(opts) ? opts : null;
          return call('lw:hdf5-open', { handleId: hid, path: o ? o.path : undefined });
        },
        list(h5, opts) {
          const hid = normFileId(h5);
          if (!hid) return promReject({ code: 'bad_handle', message: 'Unknown or closed HDF5 handle.' });
          const o = opts && typeof opts === 'object' && !arrIsArray(opts) ? opts : {};
          return call('lw:hdf5-list', { h5: hid, path: o.path, cursor: o.cursor, limit: o.limit });
        },
        meta(h5, path) {
          const hid = normFileId(h5);
          if (!hid) return promReject({ code: 'bad_handle', message: 'Unknown or closed HDF5 handle.' });
          if (typeof path !== 'string') return promReject({ code: 'bad_path', message: 'Invalid HDF5 path.' });
          return call('lw:hdf5-meta', { h5: hid, path });
        },
        slice(h5, path, selection) {
          const hid = normFileId(h5);
          if (!hid) return promReject({ code: 'bad_handle', message: 'Unknown or closed HDF5 handle.' });
          if (typeof path !== 'string') return promReject({ code: 'bad_path', message: 'Invalid HDF5 path.' });
          if (!arrIsArray(selection) || selection.length > 32) {
            return promReject({ code: 'bad_selection', message: 'Slice selection must be an array of [start, stop] pairs.' });
          }
          const sel = [];
          for (let i = 0; i < selection.length; i++) {
            const pair = selection[i];
            if (!arrIsArray(pair) || pair.length !== 2) {
              return promReject({ code: 'bad_selection', message: 'Each slice dimension must be [start, stop].' });
            }
            const start = pair[0], stop = pair[1];
            if (!isSafeInt(start) || !isSafeInt(stop) || start < 0 || stop < start) {
              return promReject({ code: 'bad_selection', message: 'Slice selection bounds must be non-negative safe integers.' });
            }
            apply(arrPush, sel, [[start, stop]]);
          }
          return call('lw:hdf5-slice', { h5: hid, path, selection: sel });
        },
        close(h5) {
          const hid = normFileId(h5);
          if (!hid) return promReject({ code: 'bad_handle', message: 'Unknown or closed HDF5 handle.' });
          return call('lw:hdf5-close', { h5: hid });
        },
      });
    }
    Object.defineProperty(window, 'LyraWidget', { value: freeze(api), enumerable: true });
    function onPort(ev) {
      const m = apply(evData, ev, []);
      if (!m || typeof m !== 'object') return;
      led = null;
      if (m.type === 'lw:state') { ctx.state = m.state; emit('state', m.state); if (isPreview) reconcilePreviewLocks(); }
      else if (m.type === 'lw:theme') { ctx.theme = m.theme; applyTheme(m.theme); emit('theme', m.theme); }
      else if (m.type === 'lw:viewport') {
        const prevMode = ctx.viewport && ctx.viewport.mode;
        if (m.viewport && prevMode !== m.viewport.mode) lastH = -1;
        ctx.viewport = m.viewport;
        if (typeof m.trapTab === 'boolean') trapTab = m.trapTab;
        if (m.viewport && prevMode && prevMode !== m.viewport.mode && panActive) stopPan(true, true);
        applyZoomable(m.zoomable);
        if (typeof m.zoomed === 'boolean') applyZoomed(m.zoomed, m.zoomScale);
        applyViewport(m.viewport); emit('viewport', m.viewport); measure();
      } else if (m.type === 'lw:zoom-state') {
        applyZoomed(m.zoomed, m.zoomScale);
      } else if (m.type === 'lw:pan-cancel') {
        stopPan(true, true);
      } else if (m.type === 'lw:watched') {
        watched = m.on === true;
        if (!watched) {
          hoverPos = null;
          if (hoverTimer && clearTimer) { clearTimer(hoverTimer); hoverTimer = 0; }
        }
        tellUnsaved(true);
      } else if (m.type === 'lw:leaving') send({ type: 'lw:input', via: stays() ? 'stays' : 'goes' });
      else if (m.type === 'lw:views') onViews(m);
      else if (m.type === 'lw:paint') onPaint(m);
      else if (m.type === 'lw:key') onAgentKey(m);
      else if (m.type === 'lw:act-result') {
        const p = pending.get(m.id);
        if (!p) return;
        pending.delete(m.id);
        cause(false);                                // only the viewer can act
        if (p.el && p.el.isConnected) { p.el.removeAttribute('aria-busy'); p.el.disabled = false; }
        if (m.ok) p.resolve(m.result); else p.reject(m.error);
      } else if (m.type === 'lw:call-result') {
        const c = apply(mapGet, calls, [m.id]);
        if (!c) return;
        apply(mapDel, calls, [m.id]);
        cause(c.led);
        if (m.ok) c.resolve(m.result); else c.reject(m.error);
      } else if (m.type === 'lw:chat') {
        if (feat.chat && m.message) emit('chat', m.message);
      } else if (m.type === 'lw:avatars') {
        if (feat.avatars) emit('avatars', keepFaces(m.avatars));
      } else if (m.type === 'lw:audio-state') {
        if (feat.audio && m.state) emit('audio', m.state);
      } else if (m.type === 'lw:runway') {
        if (feat.island && m.state) { runwayNow = freeze(m.state); emit('runway', runwayNow); }
      } else if (m.type === 'lw:records') {
        if (feat.records) emit('records', { rev: m.rev });
      } else if (m.type === 'lw:watch') {
        if (feat.watch && isSafeInt(m.messageId) && m.messageId > 0) {
          const curSet = apply(mapGet, watchSubs, [m.messageId]);
          if (curSet && (setSize ? apply(setSize, curSet, []) : curSet.size)) {
            const ok = m.ok === true && m.snapshot && typeof m.snapshot === 'object';
            const snap = ok ? m.snapshot : null;
            const err = ok ? null : (m.error && typeof m.error === 'object'
              ? m.error : { code: 'unavailable', message: 'Widget state is not available.' });
            apply(mapSet, watchLatest, [m.messageId, { ok, snap, err }]);
            const list = [];
            apply(setForEach, curSet, [(fn) => apply(arrPush, list, [fn])]);
            for (let i = 0; i < list.length; i++) {
              try { list[i](ok ? watchClone(snap) : null, ok ? null : objAssign({}, err)); } catch (e) { report(e); }
            }
          }
        }
      } else if (m.type === 'lw:media-revoke') {
        if (feat.media) {
          if (m.all === true) mediaClearAll();
          else if (arrIsArray(m.ids)) {
            for (let i = 0; i < m.ids.length; i++) {
              const nid = normMediaId(m.ids[i]);
              if (nid) mediaEvictId(nid);
            }
          }
        }
      } else if (m.type === 'lw:media-lightbox-closed') {
        if (feat.media) {
          const t = lastLightboxFocus;
          lastLightboxFocus = null;
          if (t && t.isConnected) focusNode(t);
        }
      } else if (m.type === 'lw:comments') {
        const next = [];
        if (arrIsArray(m.items)) {
          for (let i = 0; i < m.items.length && i < 100; i++) {
            const raw = m.items[i];
            if (!raw || typeof raw !== 'object') continue;
            const n = raw.n;
            if (!isSafeInt(n) || n <= 0) continue;
            const q = cmtCleanQuote(raw.quote);
            if (!q) continue;
            const color = apply(setHas, cmtColorSet, [raw.color]) ? raw.color : 'amber';
            const on = (raw.state === 'active' || raw.state === 'draft') ? raw.state : '';
            apply(arrPush, next, [{
              n, quote: q,
              quote_prefix: typeof raw.prefix === 'string' ? apply(strSlice, raw.prefix, [0, MAX_CTX]) : '',
              quote_suffix: typeof raw.suffix === 'string' ? apply(strSlice, raw.suffix, [0, MAX_CTX]) : '',
              quote_occurrence: isSafeInt(raw.occurrence) && raw.occurrence >= 0 ? raw.occurrence : null,
              color, on, draft: raw.draft === true,
            }]);
          }
        }
        cmtItems = next;
        cmtMoDelay = 150;
        cmtAnchorAll(false);
        cmtSyncMO();
      } else if (m.type === 'lw:comment-show') {
        if (isSafeInt(m.n) && m.n > 0) {
          cmtShowTarget(m.n, typeof m.section === 'string' ? apply(strSlice, m.section, [0, MAX_SEC]) : null, false);
        }
      } else if (m.type === 'lw:focus') {
        suppressingFocusActivate++;
        const releaseSuppress = () => { if (suppressingFocusActivate > 0) suppressingFocusActivate--; };
        try {
          const focusBody = () => {
            if (!document.body) return;
            if (htmlTabGet && htmlTabSet && apply(htmlTabGet, document.body, []) < 0) apply(htmlTabSet, document.body, [-1]);
            focusNode(document.body);
          };
          if (m.edge === 'first' || m.edge === 'last') {
            const list = tabbables();
            const t = list.length ? (m.edge === 'last' ? list[list.length - 1] : list[0]) : null;
            if (t) { focusNode(t); markInnerKbdFocus(t); }
            else { clearInnerKbdFocus(); focusBody(); }
          } else if (m.preserve) {
            clearInnerKbdFocus();
            const cur = docActiveEl ? apply(docActiveEl, document, []) : document.activeElement;
            if (!cur || !cur.isConnected || cur === document.body || cur === document.documentElement) {
              const lf = lastInnerFocus;
              const lfOk = !!(lf && lf.isConnected && lf !== document.body && lf !== document.documentElement
                && (!elMatches || !apply(elMatches, lf, [':disabled']))
                && (!elClosest || !apply(elClosest, lf, ['[hidden], [inert]'])));
              if (lfOk) focusNode(lf);
              else focusBody();
            }
          } else {
            clearInnerKbdFocus();
            lastInnerFocus = null;
            focusBody();
          }
          if (winFocus) { try { winFocus(); } catch (_e) { /* ignore */ } }
        } finally {
          if (setTimer) setTimer(releaseSuppress, 0);
          else releaseSuppress();
        }
      }
    }
    function init(ev) {
      if (bridgeClosed) return;
      const data = apply(evData, ev, []);
      if (apply(evSource, ev, []) !== up || !data || data.type !== 'lw:init' || data.nonce !== NONCE) return;
      const ports = apply(evPorts, ev, []);
      if (!ports || !ports[0] || port) return;
      apply(stopNow, ev, []);                      // nobody else sees the port
      apply(off, window, ['message', init, true]);
      port = ports[0];
      apply(on, port, ['message', onPort, false]);
      apply(start, port, []);
      if (captureKeysPending) {
        send({ type: 'lw:capture-keys', keys: readCapturedList() });
        captureKeysPending = false;
      }
      while (preMediaQueue.length) {
        const entry = apply(arrShift, preMediaQueue, []);
        if (entry.timer != null && clearTimer) clearTimer(entry.timer);
        apply(promThen, call(entry.type, entry.data), [entry.resolve, entry.reject]);
      }
      ctx = data;
      trapTab = data.trapTab === true;
      applyZoomable(ctx.zoomable);
      applyZoomed(ctx.zoomed, ctx.zoomScale);
      applyTheme(ctx.theme);
      applyViewport(ctx.viewport);
      const go = () => {
        stripAutofocus();
        emit('theme', ctx.theme); emit('viewport', ctx.viewport); emit('state', ctx.state);
        if (ctx.local) emit('restore', ctx.local);
        if (isPreview) syncPreviewScrollLocks(true);
        if (manualH) reportHeight(manualH);  // the author may have sized the frame before the port opened
        new RO(measure).observe(document.documentElement);
        send({ type: 'lw:ready' });
        listen(document, 'selectionchange', cmtQueueSel);
        listen(document, 'mouseup', () => cmtEmitSel(true));
        listen(document, 'keyup', () => { cmtResetMO(); cmtQueueSel(); });
        listen(document, 'touchend', cmtQueueSel, true);
        // A native collapse may only affect the focused control, without document selectionchange.
        const recheckSelection = () => { if (cmtHadSel) cmtQueueSel(); };
        listen(document, 'pointerup', recheckSelection, true);
        listen(document, 'focusin', recheckSelection, true);
        listen(document, 'visibilitychange', recheckSelection);
        listen(window, 'blur', recheckSelection);
        listen(window, 'resize', recheckSelection);
        listen(document, 'scroll', () => {
          if (cmtSelTimer && clearTimer) { clearTimer(cmtSelTimer); cmtSelTimer = 0; }
          if (cmtHadSel) { cmtHadSel = false; cmtLastSelSig = ''; send({ type: 'lw:select', hasSel: false }); }
        }, true);
        listen(document, 'contextmenu', (ev) => {
          if (apply(evPrevented, ev, [])) return;
          const info = cmtExtractSel();
          if (!info) return;
          const cx = apply(evClientX, ev, []), cy = apply(evClientY, ev, []);
          let hit = false;
          for (let i = 0; i < info.rects.length; i++) {
            const b = info.rects[i];
            if (cx >= b.left - 4 && cx <= b.right + 4 && cy >= b.top - 4 && cy <= b.bottom + 4) { hit = true; break; }
          }
          if (!hit && cx >= info.rect.left - 4 && cx <= info.rect.right + 4 && cy >= info.rect.top - 4 && cy <= info.rect.bottom + 4) hit = true;
          if (!hit) return;
          apply(prevent, ev, []);
          send({
            type: 'lw:select-menu', x: cx, y: cy,
            quote: info.quote, prefix: info.prefix, suffix: info.suffix,
            occurrence: info.occurrence, section: info.section, rect: info.rect,
          });
        });
        listen(document, 'pointermove', (ev) => {
          if (!cmtItems.length) return;
          const cx = apply(evClientX, ev, []), cy = apply(evClientY, ev, []);
          const list = cmtHits(cx, cy);
          const tEl = cmtElOf(apply(evTarget, ev, []));
          const next = list.length && !cmtIsInteractive(tEl) ? list[0].n : null;
          if (next !== cmtHover) { cmtHover = next; cmtPaint(); }
        });
        listen(document, 'pointerleave', () => {
          if (cmtHover !== null) { cmtHover = null; cmtPaint(); }
        });
        listen(document, 'click', (ev) => {
          cmtResetMO();
          if (!cmtItems.length || apply(evPrevented, ev, [])) return;
          if (apply(evButton, ev, []) !== 0 || (meCtrl && apply(meCtrl, ev, [])) || (meMeta && apply(meMeta, ev, []))) return;
          if (docGetSel && selCollapsed) {
            const sel = docGetSel();
            if (sel && !apply(selCollapsed, sel, [])) return;
          }
          const tEl = cmtElOf(apply(evTarget, ev, []));
          if (cmtIsInteractive(tEl)) return;
          const cx = apply(evClientX, ev, []), cy = apply(evClientY, ev, []);
          const list = cmtHits(cx, cy);
          if (!list.length) return;
          apply(prevent, ev, []);
          const ids = [];
          for (let i = 0; i < list.length && i < 20; i++) apply(arrPush, ids, [list[i].n]);
          send({ type: 'lw:comment-open', ids, x: cx, y: cy });
        });
        raf(measure);
      };
      if (document.readyState === 'loading') apply(on, document, ['DOMContentLoaded', go, { once: true }]); else go();
    }
    function stripAutofocus() {
      const afNodes = docQueryAll ? apply(docQueryAll, document, ['[autofocus]']) : [];
      const curAf = docActiveEl ? apply(docActiveEl, document, []) : document.activeElement;
      let blurAf = false;
      for (let i = 0; i < afNodes.length; i++) {
        const an = afNodes[i];
        if (an === curAf) blurAf = true;
        if (elRemAttr) apply(elRemAttr, an, ['autofocus']);
      }
      if (blurAf && curAf && htmlBlur && htmlProto && apply(isProtoOf, htmlProto, [curAf])) {
        lastInnerFocus = null;
        try { apply(htmlBlur, curAf, []); } catch (_e) { /* ignore */ }
      }
    }
    if (document.readyState === 'loading') apply(on, document, ['DOMContentLoaded', stripAutofocus, { once: true }]);
    else stripAutofocus();
    listen(window, 'message', (ev) => {
      const src = apply(evSource, ev, []);
      if (src !== up && src !== window) apply(stopNow, ev, []);
    }, true);
    listen(window, 'message', init, true);
    listen(window, 'resize', schedulePreviewLock);
    listen(window, 'error', (e) => report(e.error || e.message));
    upPost({ type: 'lw:hello', nonce: NONCE }, '*');
  }

  // --- small helpers ---------------------------------------------------------------------------
  function el(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === 'class') n.className = v;
      else if (k === 'text') n.textContent = v;
      else if (k.startsWith('on') && typeof v === 'function') n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? '' : String(v));
    }
    for (const kid of kids.flat()) if (kid != null && kid !== false) n.append(kid);
    return n;
  }
  const PATHS = {
    widget: ['M1.75 4.45a2.2 2.2 0 0 1 2.2-2.2h8.1a2.2 2.2 0 0 1 2.2 2.2v7.1a2.2 2.2 0 0 1-2.2 2.2h-8.1a2.2 2.2 0 0 1-2.2-2.2zM1.75 5.5h12.5',
      'm6.4 8 1.7 1.6-1.7 1.6M9.4 11.2h1.6'],
    lock: ['M5 7V5.6a3 3 0 0 1 6 0V7M3.8 7h8.4v6.2H3.8z'],
    expand: ['M9.5 2.5h4v4M6.5 13.5h-4v-4M13.5 2.5 9 7M2.5 13.5 7 9'],
    float: ['M13.25 7.25v-3a1.5 1.5 0 0 0-1.5-1.5h-8a1.5 1.5 0 0 0-1.5 1.5v6.5a1.5 1.5 0 0 0 1.5 1.5h2.5', 'M8.75 9.25h5v4h-5z'],
    webapp: ['M7 2.75H3.75a1.5 1.5 0 0 0-1.5 1.5v8a1.5 1.5 0 0 0 1.5 1.5h8a1.5 1.5 0 0 0 1.5-1.5V9', 'M9.75 2.25h4v4M13.5 2.5 8 8'],
    // Task #357: back into the frame (an arrow ending inside it), unlike float's pop-out and close's cross.
    dock: ['M7 2.75h5.25a1.5 1.5 0 0 1 1.5 1.5v7.5a1.5 1.5 0 0 1-1.5 1.5h-8a1.5 1.5 0 0 1-1.5-1.5V9', 'M2.25 2.25 7.75 7.75M7.75 4.25v3.5h-3.5'],
    list: ['M4.25 2.75h7.5v10.5L8 10.25l-3.75 3z'],      // Task #456: in the chat's Widgets list (filled) or not
    pin: ['M6 2.7h4l-.7 3.3 2 2H4.7l2-2L6 2.7z', 'M8 10v3.3'],      // Task #361: the board's pin, at 16 px
    reload: ['M13 8a5 5 0 1 1-1.6-3.7M13 2.5v3h-3'],
    save: ['M8 2.5v7.25M4.75 6.75 8 10l3.25-3.25M2.75 13.25h10.5'],
    collapse: ['m4 10 4-4 4 4'],
    open: ['m4 6 4 4 4-4'],
    more: ['M3.5 8h.01M8 8h.01M12.5 8h.01'],
    close: ['m4 4 8 8M12 4l-8 8'],
    minimize: ['M3.5 11.5h9'],
    route: ['M2.5 8h9M8.5 4.5 12 8l-3.5 3.5'],
    ok: ['m3 8.5 3 3 7-7'],
    info: ['M8 1.8a6.2 6.2 0 1 1 0 12.4A6.2 6.2 0 0 1 8 1.8zM8 7.2v3.6M8 5v.2'],
    warn: ['M8 2 15 14H1zM8 6.5V10M8 12v.2'],
    err: ['M8 1.8a6.2 6.2 0 1 1 0 12.4A6.2 6.2 0 0 1 8 1.8zM8 4.8v4M8 11v.2'],
    trash: ['M2.8 4.4h10.4M6.2 4.4V2.6h3.6v1.8M4.2 4.4l.7 9h6.2l.7-9M6.7 7v3.8M9.3 7v3.8'],
    clock: ['M8 1.8a6.2 6.2 0 1 1 0 12.4A6.2 6.2 0 0 1 8 1.8zM8 4.5V8l2.5 1.5'],
    text: ['M3 4.25h10M3 8h10M3 11.75h6.5'],
    comment: ['M2.5 3.5h11v8H7l-3 2.5V11.5H2.5z'],
    header: ['M2.25 3h11.5v10H2.25z', 'M2.25 6.5h11.5', 'M9.25 4.75h2.5'],
    phone: ['M6 1.9h4a1.5 1.5 0 0 1 1.5 1.5v9.2a1.5 1.5 0 0 1-1.5 1.5H6a1.5 1.5 0 0 1-1.5-1.5V3.4A1.5 1.5 0 0 1 6 1.9z', 'M7.3 11.9h1.4'],
    atrium: ['M2.75 2.75h4.25v4.25H2.75z', 'M9 2.75h4.25v4.25H9z', 'M2.75 9h4.25v4.25H2.75z', 'M9 9h4.25v4.25H9z'],
    rename: ['M11.2 2.6 13.4 4.8 5.6 12.6 2.8 13.2 3.4 10.4 11.2 2.6z', 'M9.6 4.2 11.8 6.4'],
    edit: ['M2.75 13.25h10.5', 'M9.9 2.6 12.4 5.1 6.1 11.4 3 12l.6-3.1z'],
    reopen: ['M3 8a5 5 0 1 1 1.5 3.6M3 13V9.5h3.5'],
    unlink: ['M5.5 6.5 4.1 7.9a2.5 2.5 0 0 0 3.5 3.5L9 10', 'M10.5 9.5 11.9 8.1a2.5 2.5 0 0 0-3.5-3.5L7 6', 'M3 3l10 10'],
    link: ['M6.5 9.5 9.5 6.5', 'M5.5 6.5 4.1 7.9a2.5 2.5 0 0 0 3.5 3.5L9 10', 'M10.5 9.5 11.9 8.1a2.5 2.5 0 0 0-3.5-3.5L7 6'],
    users: ['M6 7.5a2.25 2.25 0 1 0 0-4.5 2.25 2.25 0 0 0 0 4.5z', 'M2.25 13.25a3.75 3.75 0 0 1 7.5 0', 'M11.25 7.25a1.75 1.75 0 1 0 0-3.5', 'M11.5 9.75a3 3 0 0 1 2.25 3.5'],
    audio: ['M2.75 6.5h2.5l3.25-2.75v8.5L5.25 9.5h-2.5z', 'M10.75 6a3 3 0 0 1 0 4', 'M12.5 4.25a5.5 5.5 0 0 1 0 7.5'],
    prev: ['M10 3.5 5.5 8 10 12.5'],
    next: ['M6 3.5 10.5 8 6 12.5'],
  };
  function ico(name, size) {
    const s = document.createElementNS(SVG, 'svg');
    s.setAttribute('viewBox', '0 0 16 16'); s.setAttribute('width', size || 16); s.setAttribute('height', size || 16);
    s.setAttribute('aria-hidden', 'true'); s.setAttribute('class', 'lw-i'); s.setAttribute('data-icon', name);
    if (name === 'bot') {
      const add = (tag, attrs) => {
        const n = document.createElementNS(SVG, tag);
        for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
        s.append(n);
      };
      add('circle', { cx: '8', cy: '2', r: '1.05', fill: 'currentColor' });
      add('path', { d: 'M8 2.9v1.85', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.4', 'stroke-linecap': 'round' });
      add('rect', { x: '2.75', y: '4.75', width: '10.5', height: '8.5', rx: '2.25', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.4' });
      add('path', { d: 'M1.4 8v2M14.6 8v2', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.4', 'stroke-linecap': 'round' });
      add('circle', { cx: '6.1', cy: '8.6', r: '1.05', fill: 'currentColor' });
      add('circle', { cx: '9.9', cy: '8.6', r: '1.05', fill: 'currentColor' });
      add('path', { d: 'M6.25 11.15h3.5', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.3', 'stroke-linecap': 'round' });
      return s;
    }
    for (const d of PATHS[name]) {
      const p = document.createElementNS(SVG, 'path');
      p.setAttribute('d', d);
      p.setAttribute('fill', 'none'); p.setAttribute('stroke', 'currentColor');
      p.setAttribute('stroke-width', name === 'more' ? '2.6' : '1.5');
      p.setAttribute('stroke-linecap', 'round'); p.setAttribute('stroke-linejoin', 'round');
      s.append(p);
    }
    return s;
  }
  const TL_PATHS = {
    close: { stroke: true, d: ['M1.8 1.8 6.2 6.2', 'M6.2 1.8 1.8 6.2'] },
    dock: { stroke: true, d: ['M4 1.2v3.6', 'M2.4 3.4 4 5.0 5.6 3.4', 'M1.4 5.6v1.1h5.2V5.6'] },
    min: { stroke: true, d: ['M1.5 4h5'] },
    expand: { stroke: false, d: ['M3.2 1.3h3.5v3.5z', 'M4.8 6.7H1.3V3.2z'] },
    unexpand: { stroke: false, d: ['M4.4 3.6V0.9L7.1 3.6z', 'M3.6 4.4V7.1L0.9 4.4z'] },
  };
  function tlIco(name) {
    const spec = TL_PATHS[name];
    const s = document.createElementNS(SVG, 'svg');
    s.setAttribute('viewBox', '0 0 8 8'); s.setAttribute('width', '8'); s.setAttribute('height', '8');
    s.setAttribute('aria-hidden', 'true'); s.setAttribute('class', 'lw-tl-g'); s.setAttribute('data-tl-glyph', name);
    for (const d of spec.d) {
      const p = document.createElementNS(SVG, 'path');
      p.setAttribute('d', d);
      if (spec.stroke) {
        p.setAttribute('fill', 'none'); p.setAttribute('stroke', 'currentColor');
        p.setAttribute('stroke-width', '1.4'); p.setAttribute('stroke-linecap', 'round');
        p.setAttribute('stroke-linejoin', 'round'); p.setAttribute('vector-effect', 'non-scaling-stroke');
      } else {
        p.setAttribute('fill', 'currentColor'); p.setAttribute('stroke', 'none');
      }
      s.append(p);
    }
    return s;
  }
  function nonce() {
    const a = new Uint8Array(16);
    root.crypto.getRandomValues(a);
    return Array.from(a, (b) => b.toString(16).padStart(2, '0')).join('');
  }
  // A height hint is the author's (or a joined org's) number: never text that reaches a style attribute.
  function heightHint(v) {
    const n = typeof v === 'number' ? v : Number.NaN;
    return Number.isFinite(n) ? Math.min(640, Math.max(96, Math.round(n))) : 240;
  }
  // The viewer's own transient activation (a click or key in a frame activates the board too).
  function gesture() { const u = navigator.userActivation; return !u || u.isActive; }
  function errorCode(e) { return (e && e.data && (e.data.error || e.data.code)) || (e && e.error) || null; }
  function errorText(e, fallback) { return (e && e.data && e.data.message) || (e && e.message) || fallback; }

  // --- Task #356: the host avatar bridge --------------------------------------------------------------
  // A frame never sees an avatar URL: a preset becomes an inline SVG, a picture a 64 x 64 copy drawn offscreen.
  function faceSpec(p) {
    const AV = root.LyraAvatar;
    if (AV && typeof AV.spec === 'function') return AV.spec(p);
    const name = String((p && (p.display_name || p.handle)) || '?');
    return { bg: '#475569', fg: '#ffffff', text: Array.from(name)[0].toUpperCase(), image: null };
  }
  function presetSvg(s) {
    const esc = (t) => String(t).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;' })[c]);
    const hex = (v, d) => (/^#[0-9a-fA-F]{6}$/.test(v || '') ? v : d);
    const fs = Array.from(String(s.text || '')).length > 1 ? 26 : 30;
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${AV_PX}" height="${AV_PX}" viewBox="0 0 64 64">` +
      `<rect width="64" height="64" fill="${hex(s.bg, '#475569')}"/><text x="32" y="32" dy=".35em" text-anchor="middle" ` +
      `font-family="system-ui,-apple-system,'Segoe UI',sans-serif" font-size="${fs}" font-weight="600" fill="${hex(s.fg, '#ffffff')}">` +
      `${esc(s.text || '?')}</text></svg>`;
    return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
  }
  // Only the board's own avatar paths or a joined org's worker-made blob: URL are ever drawn (never a remote URL).
  async function downscale(src) {
    const url = await src;
    if (typeof url !== 'string' || !(/^\/(?:static|api\/v1)\/avatars\/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}$/.test(url) || /^blob:/.test(url))) return null;
    const img = new Image();
    img.decoding = 'async';
    img.src = url;
    await img.decode();
    const w = img.naturalWidth, h = img.naturalHeight, side = Math.min(w, h);
    if (!side) return null;
    const c = document.createElement('canvas');
    c.width = c.height = AV_PX;
    const g = c.getContext('2d');
    g.imageSmoothingQuality = 'high';
    g.drawImage(img, (w - side) / 2, (h - side) / 2, side, side, 0, 0, AV_PX, AV_PX);
    const out = c.toDataURL('image/webp', 0.86);
    return /^data:image\/(?:webp|png);base64,/.test(out) ? out : null;
  }
  function chatCount(text) { return Array.from(text).length; }

  // SHA-256 of the UTF-8 text. SubtleCrypto needs a secure context; a LAN board on plain HTTP uses this small fallback.
  const K256 = new Uint32Array([0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
    0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
    0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb,
    0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f,
    0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2]);
  function sha256Bytes(bytes) {
    const n = bytes.length, words = ((n + 9 + 63) >> 6) << 4, w = new Uint32Array(words);
    for (let i = 0; i < n; i++) w[i >> 2] |= bytes[i] << (24 - (i & 3) * 8);
    w[n >> 2] |= 0x80 << (24 - (n & 3) * 8);
    w[words - 1] = n * 8; w[words - 2] = Math.floor(n / 0x20000000);
    const H = new Uint32Array([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19]);
    const W = new Uint32Array(64);
    const rot = (x, r) => (x >>> r) | (x << (32 - r));
    for (let o = 0; o < words; o += 16) {
      for (let t = 0; t < 64; t++) {
        W[t] = t < 16 ? w[o + t] : (rot(W[t - 2], 17) ^ rot(W[t - 2], 19) ^ (W[t - 2] >>> 10)) + W[t - 7] +
          (rot(W[t - 15], 7) ^ rot(W[t - 15], 18) ^ (W[t - 15] >>> 3)) + W[t - 16];
      }
      let [a, b, c, d, e, f, g, h] = H;
      for (let t = 0; t < 64; t++) {
        const t1 = (h + (rot(e, 6) ^ rot(e, 11) ^ rot(e, 25)) + ((e & f) ^ (~e & g)) + K256[t] + W[t]) >>> 0;
        const t2 = ((rot(a, 2) ^ rot(a, 13) ^ rot(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
        h = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      H[0] += a; H[1] += b; H[2] += c; H[3] += d; H[4] += e; H[5] += f; H[6] += g; H[7] += h;
    }
    return Array.from(H, (x) => x.toString(16).padStart(8, '0')).join('');
  }
  async function sha256Hex(text) {
    const bytes = new TextEncoder().encode(text);
    if (root.isSecureContext && root.crypto && root.crypto.subtle) {
      const buf = await root.crypto.subtle.digest('SHA-256', bytes);
      return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, '0')).join('');
    }
    return sha256Bytes(bytes);
  }

  // --- theme ------------------------------------------------------------------------------------
  function resolveTheme() {
    const probe = el('span', { class: 'lw-probe', 'aria-hidden': 'true' });
    document.body.append(probe);
    const tokens = {};
    for (const [name, v] of Object.entries(TOKENS)) {
      probe.style.color = 'var(' + v + ')';
      tokens[name] = getComputedStyle(probe).color;
    }
    probe.style.color = 'light-dark(rgb(0, 0, 0), rgb(255, 255, 255))';
    const scheme = getComputedStyle(probe).color === 'rgb(255, 255, 255)' ? 'dark' : 'light';
    probe.remove();
    const cs = getComputedStyle(document.documentElement);
    Object.assign(tokens, CHART[scheme], { font: cs.getPropertyValue('--font-ui').trim() || 'system-ui, sans-serif',
      mono: cs.getPropertyValue('--font-mono').trim() || 'ui-monospace, monospace', radius: '8px' });
    return { scheme, tokens };
  }

  function readCollapsed() {
    try { return new Set(JSON.parse(root.localStorage.getItem(COLLAPSE_KEY) || '[]')); } catch (_e) { return new Set(); }
  }
  function writeCollapsed(set) {
    try { root.localStorage.setItem(COLLAPSE_KEY, JSON.stringify(Array.from(set).slice(-300))); } catch (_e) { /* private mode */ }
  }
  // Task #381: scrub legacy personal localStorage banner key once; never migrate into shared conversation pins.
  function posInt(v) { return Number.isSafeInteger(v) && v > 0 ? v : null; }
  function scrubLegacyBannerPin() {
    try { root.localStorage.removeItem('lyra.widget.bannerPin.v1'); } catch (_e) { /* private mode */ }
  }
  let lastFloatRectTs = 0, floatRectGen = 0, knownFloatRectSeq = 0, floatRectBc = null;
  const pendingFloatRects = new Map();
  try {
    if (typeof root.BroadcastChannel === 'function') {
      floatRectBc = new root.BroadcastChannel(FLOAT_RECT_LOCK);
      floatRectBc.onmessage = (ev) => {
        const d = ev && ev.data;
        const seq = typeof d === 'number' ? d : (d && typeof d.seq === 'number' ? d.seq : 0);
        if (Number.isSafeInteger(seq) && seq > knownFloatRectSeq) knownFloatRectSeq = seq;
        if (d && typeof d.ts === 'number' && Number.isFinite(d.ts) && d.ts > lastFloatRectTs) lastFloatRectTs = d.ts;
      };
    }
  } catch (_e) { floatRectBc = null; }
  try {
    root.addEventListener('storage', (ev) => {
      if (!ev) return;
      if (ev.key === null) { knownFloatRectSeq = 0; return; }
      if (ev.key === FLOAT_RECT_SEQ_KEY && ev.newValue) {
        const n = Number(ev.newValue);
        if (Number.isSafeInteger(n) && n > knownFloatRectSeq) knownFloatRectSeq = n;
      }
    });
  } catch (_e) { /* non-window env */ }
  function validFloatRect(r) {
    if (!r || typeof r !== 'object' || Array.isArray(r)) return null;
    const { x, y, w, h } = r;
    if (![x, y, w, h].every((v) => typeof v === 'number' && Number.isFinite(v))) return null;
    if (!(w > 0 && h > 0)) return null;
    return { x, y, w, h };
  }
  function readFloatRectSeq() {
    try {
      const raw = root.localStorage.getItem(FLOAT_RECT_SEQ_KEY);
      if (!raw) return 0;
      const n = Number(raw);
      return Number.isSafeInteger(n) && n >= 0 ? n : 0;
    } catch (_e) {
      return knownFloatRectSeq;
    }
  }
  function waitFloatRectSeq(target) {
    if (readFloatRectSeq() >= target) return Promise.resolve();
    return new Promise((resolve) => {
      let done = false;
      let timer = 0;
      const finish = () => {
        if (done) return;
        done = true;
        if (timer) clearTimeout(timer);
        try { root.removeEventListener('storage', onStorage); } catch (_e) { /* non-window */ }
        resolve();
      };
      const onStorage = (ev) => {
        if (!ev || ev.key === null || ev.key === FLOAT_RECT_SEQ_KEY) {
          if (readFloatRectSeq() >= target) finish();
        }
      };
      try {
        root.addEventListener('storage', onStorage);
      } catch (_e) {
        finish();
        return;
      }
      if (readFloatRectSeq() >= target) { finish(); return; }
      timer = setTimeout(finish, 100);
    });
  }
  function readFloatRect(widgetKey) {
    if (!widgetKey) return null;
    const k = String(widgetKey);
    const pend = pendingFloatRects.get(k);
    if (pend) return { ...pend.rect };
    try {
      const raw = root.localStorage.getItem(FLOAT_RECT_PREFIX + k);
      if (!raw) return null;
      return validFloatRect(JSON.parse(raw));
    } catch (_e) { return null; }
  }
  function evictFloatRects(keepKey) {
    let storage;
    const matching = [];
    try {
      storage = root.localStorage;
      const n = storage.length;
      for (let i = 0; i < n; i++) {
        const ek = storage.key(i);
        if (typeof ek === 'string' && ek.startsWith(FLOAT_RECT_PREFIX)) matching.push(ek);
      }
    } catch (_e) { return; }
    if (matching.length <= FLOAT_RECTS_MAX) return;
    const keepFull = FLOAT_RECT_PREFIX + keepKey;
    const candidates = [];
    for (const ek of matching) {
      if (ek === keepFull) continue;
      let raw;
      try {
        raw = storage.getItem(ek);
      } catch (_e) {
        // Storage access error: abort eviction immediately without removing anything.
        return;
      }
      if (raw === null) continue;
      let t = -1;
      try {
        const parsed = JSON.parse(raw);
        if (validFloatRect(parsed)) {
          t = (typeof parsed.t === 'number' && Number.isFinite(parsed.t) && parsed.t >= 0) ? parsed.t : 0;
        }
      } catch (_e) {
        t = -1;
      }
      candidates.push({ ek, t });
    }
    const keptCount = matching.includes(keepFull) ? 1 : 0;
    const toDrop = candidates.length + keptCount - FLOAT_RECTS_MAX;
    if (toDrop <= 0) return;
    candidates.sort((a, b) => (a.t - b.t) || (a.ek < b.ek ? -1 : a.ek > b.ek ? 1 : 0));
    for (let i = 0; i < toDrop && i < candidates.length; i++) {
      try { storage.removeItem(candidates[i].ek); } catch (_e) { return; }
    }
  }
  function commitFloatRect(k, clean) {
    const t = lastFloatRectTs = Math.max(Date.now(), lastFloatRectTs + 1);
    try {
      root.localStorage.setItem(FLOAT_RECT_PREFIX + k, JSON.stringify({ ...clean, t }));
    } catch (_e) {
      return false;
    }
    evictFloatRects(k);
    return true;
  }
  function writeFloatRect(widgetKey, r) {
    const clean = validFloatRect(r);
    if (!widgetKey || !clean) return;
    const k = String(widgetKey);
    const gen = ++floatRectGen;
    pendingFloatRects.set(k, { rect: clean, gen });
    const clearPending = () => {
      const cur = pendingFloatRects.get(k);
      if (cur && cur.gen === gen) pendingFloatRects.delete(k);
    };
    const locks = root.navigator && root.navigator.locks;
    if (locks && typeof locks.request === 'function') {
      try {
        const p = locks.request(FLOAT_RECT_LOCK, async () => {
          try {
            if (knownFloatRectSeq > 0) await waitFloatRectSeq(knownFloatRectSeq);
            const curSeq = readFloatRectSeq();
            if (commitFloatRect(k, clean)) {
              const nextSeq = Math.max(curSeq, knownFloatRectSeq) + 1;
              try { root.localStorage.setItem(FLOAT_RECT_SEQ_KEY, String(nextSeq)); } catch (_e) { /* private mode or quota */ }
              knownFloatRectSeq = nextSeq;
              if (floatRectBc) {
                try { floatRectBc.postMessage({ seq: nextSeq, ts: lastFloatRectTs }); } catch (_e) { /* closed */ }
              }
            }
          } finally {
            clearPending();
          }
        });
        if (p && typeof p.catch === 'function') p.catch(() => { clearPending(); });
        return;
      } catch (_e) { /* fall through to sync commit */ }
    }
    try {
      commitFloatRect(k, clean);
    } finally {
      clearPending();
    }
  }

  // --- the manager ------------------------------------------------------------------------------
  function create(host) {
    // host: { api(method, path, body), copyText(text), toast(text), isPhone(), connected(), messagesBox(), jump(mid),
    //         person(id, convId) (Task #356: a principal this viewer can see there, else null), composer() }
    // A joined org's env brings its own api, person and resolveImage, and v2 when that org serves widget chat.
    const cards = new Map();            // key -> W (key = scope + ':' + message id)
    const bundles = new Map();          // sha256 -> verified html (content addressed, so shared across scopes)
    const trusted = new Set();          // remote widget keys the viewer chose to run this session
    const collapsed = host.standalone ? new Set() : readCollapsed();
    scrubLegacyBannerPin();
    const faceCache = new Map();        // scope -> Map(picture path or preset -> Promise<data: URI>), dropped with the scope
    let theme = resolveTheme();
    let mountedOrder = [];
    let minTrayEl = null;               // Task #381: reachable Restore tray for minimized Guest widgets (no Atrium launcher)
    let liveMenu = null;                // Task #381: blank-space / keyboard live-widget list popover state
    const quickListing = new Set();     // Task #456: widgets whose place in the list is being changed
    let activeMenuW = null;             // Task #381: card owning the open More overflow menu
    let activeMenuAnchor = null;        // Task #392: trigger button owning aria-expanded for open More menu
    let activeMenuCleanup = null;       // Task #385 R2/R3: wheel/resize listeners closing top-layer More menu
    let activeMenuSync = null;          // Task #413 R3: update open More menu when parent archive state changes
    let lastFloatFocusW = null;         // Task #385 R3: inline card whose Float/Dock tool last owned focus
    // Task #424: universal inline widget comments (host-side state, bridge sync, selection chip/menu).
    let commentsMod = null, commentsPromise = null, commentStateUnsub = null;
    let selBtnEl = null, selBtnW = null, selBtnCtx = null;
    let selMenuEl = null, selMenuW = null, selMenuCleanup = null;
    let selPill = null;
    function dismissSelBtn() {
      selBtnW = null; selBtnCtx = null;
      if (selBtnEl) {
        if (selBtnEl.matches && selBtnEl.matches(':popover-open')) { try { selBtnEl.hidePopover(); } catch (_e) {} }
        selBtnEl.hidden = true;
      }
    }
    function dismissSelMenu() {
      if (selMenuCleanup) { try { selMenuCleanup(); } catch (_e) {} selMenuCleanup = null; }
      selMenuW = null;
      if (selMenuEl) {
        if (selMenuEl.matches && selMenuEl.matches(':popover-open')) { try { selMenuEl.hidePopover(); } catch (_e) {} }
        selMenuEl.remove();
        selMenuEl = null;
      }
    }
    function dismissSelUI(W) {
      if (!W || selBtnW === W) dismissSelBtn();
      if (!W || selMenuW === W) dismissSelMenu();
      if (W) W.pendingSelection = null;
      // A joined or standalone widget can own the pill through a different comment controller.
      if (selPill && (!W || selPill.widget === W)) {
        if (document.getElementById('comment-pill')?.dataset.widgetPill) selPill.ui.hidePill();
        selPill = null;
      }
    }
    function widgetConvMeta(W) {
      if (W.remote) return W.env && typeof W.env.getConvMeta === 'function' ? W.env.getConvMeta() : null;
      const cid = convOf(W);
      return cid != null && commentsMod && typeof commentsMod.getConvMeta === 'function' ? commentsMod.getConvMeta(cid) : null;
    }
    function canCommentWidget(W) {
      if (!W || isEnded(W)) return false;
      if (W.remote) return !!(W.env && W.env.commentsWidget === true && W.env.canComment === true);
      if (!commentsMod) return false;
      const conv = widgetConvMeta(W);
      if (!conv) return false;
      return !!(typeof commentsMod.canWriteConv === 'function' && commentsMod.canWriteConv(conv));
    }
    function hasUnreadComments(W) {
      const list = W && W.commentThreads || [];
      if (!list.length) return false;
      const vid = W.remote ? (W.env && W.env.viewerId) : viewerIdNow();
      const cid = convOf(W);
      const inOpenChat = W.remote ? !!(W.env && W.env.getCommentsUI && W.env.getCommentsUI()) : (cid != null && currentConvId() === cid);
      const convMeta = widgetConvMeta(W);
      const seen = inOpenChat
        ? Math.max(Number(convMeta && convMeta.last_read_message_id || 0), Number(W.seenCommentId || 0))
        : Number(W.seenCommentId || 0);
      if (!inOpenChat && W.seenCommentId == null && convMeta) {
        W.seenCommentId = Number(convMeta.last_read_message_id || 0);
        return list.some((t) => t && t.dismissed_at == null && t.latest_message_id
          && Number(t.latest_message_id) > W.seenCommentId
          && !(vid != null && t.latest_sender && Number(t.latest_sender.id) === Number(vid)));
      }
      return list.some((t) => t && t.dismissed_at == null && t.latest_message_id
        && Number(t.latest_message_id) > seen
        && !(vid != null && t.latest_sender && Number(t.latest_sender.id) === Number(vid)));
    }
    function markWidgetCommentSeen(W, thread) {
      if (!W || !thread || !thread.latest_message_id) return;
      const next = Number(thread.latest_message_id);
      if (next > Number(W.seenCommentId || 0)) {
        W.seenCommentId = next;
        syncCommentChrome(W);
        notifyRuntimes();
      }
    }
    // Task #449: the open chat's own widget, for that chat's comments. Its message may be outside the loaded page.
    function widgetForComments(mid, where) {
      const id = posInt(Number(mid)), cid = currentConvId();
      if (!id || !cid || !where || where.scope !== 'home' || Number(where.convId) !== cid) return null;
      const W = cards.get(key('local', id));
      return W && !W.remote && convOf(W) === cid ? W : null;
    }
    function commentMsg(W) { return Object.assign({}, W.m, { comment_threads: W.commentThreads || [] }); }
    function putThread(list, thread) {
      const idx = list.findIndex((t) => t && t.id === thread.id);
      if (idx < 0) list.push(thread);
      else list[idx] = Object.assign({}, list[idx], thread);
    }
    function setWidgetThreads(W, list) {
      W.commentThreads = list.sort((a, b) => (a.id || 0) - (b.id || 0));
      if (W.m) W.m.comment_threads = W.commentThreads;
      syncFrameComments(W);
      syncCommentChrome(W);
      notifyRuntimes();
    }
    function noteWidgetThread(W, thread) {
      const list = Array.isArray(W.commentThreads) ? W.commentThreads.slice() : [];
      putThread(list, thread);
      for (const read of W.commentReads || []) read.notes.push(thread);
      setWidgetThreads(W, list);
    }
    // The chat drew this widget's message again. If its comments differ, the newer ones show at once and a read settles it.
    function noteMessageThreads(W, m) {
      const mine = W.commentThreads || [], list = Array.isArray(m.comment_threads) ? m.comment_threads.slice() : [];
      const sig = (l) => l.map((t) => [t.id, t.dismissed_at == null, t.latest_message_id].join()).sort().join(' ');
      const last = (l) => Math.max(0, ...l.map((t) => Number(t.latest_message_id) || 0));
      if (sig(list) === sig(mine)) return;
      if (last(list) > last(mine)) setWidgetThreads(W, list);
      fetchWidgetComments(W);
    }
    function ensureCommentBridge() {
      if (commentsMod) return Promise.resolve(commentsMod);
      if (commentsPromise) return commentsPromise;
      if (typeof host.comments !== 'function') return Promise.resolve(null);
      commentsPromise = Promise.resolve(host.comments()).then((ui) => {
        if (!ui) return null;
        commentsMod = ui;
        if (typeof ui.setWidgetBridge === 'function') {
          ui.setWidgetBridge({
            getMsg: (mid, where) => {
              const W = widgetForComments(mid, where);
              return W ? commentMsg(W) : null;
            },
            updateParentThread: (mid, thread, where) => {
              const W = thread && widgetForComments(mid, where);
              if (W) noteWidgetThread(W, thread);
            },
            status: (parentMsg, thread) => {
              if (!parentMsg || !thread) return null;
              for (const W of cards.values()) {
                if (Number(W.mid) === Number(parentMsg.id) && W.card && W.card.isConnected) {
                  return {
                    state: (W.commentStates && W.commentStates.get(thread.id)) || (W.port ? 'unknown' : 'unknown'),
                    frameSha: W.frameSha || W.sha || null,
                  };
                }
              }
              return null;
            },
            jump: (parentMsg, thread) => {
              if (!parentMsg || !thread) return;
              for (const W of cards.values()) {
                if (Number(W.mid) !== Number(parentMsg.id) || !W.card || !W.card.isConnected) continue;
                if (W.minimized) restoreRuntime(W.key, { focus: false });
                if (!W.floating && !W.expanded && typeof W.card.scrollIntoView === 'function') {
                  W.card.scrollIntoView({ block: 'center', behavior: 'smooth' });
                }
                const num = W.commentTidToNum && W.commentTidToNum.get(thread.id);
                if (W.port && num) {
                  W.port.postMessage({ type: 'lw:comment-show', n: num, section: thread.anchor_section || null });
                }
                return;
              }
            },
          });
        }
        if (typeof ui.onWidgetState === 'function' && !commentStateUnsub) {
          commentStateUnsub = ui.onWidgetState((info) => {
            if (!info || info.mid == null) {
              for (const W of cards.values()) if (W.port && (W.commentHadActive || W.commentHadDraft)) syncFrameComments(W);
              return;
            }
            for (const W of cards.values()) {
              const wScope = W.remote ? W.scope : 'home';
              if (Number(W.mid) === Number(info.mid) && (wScope === info.scope || !info.scope)) {
                syncFrameComments(W);
              }
            }
          });
        }
        for (const W of cards.values()) {
          if (W.card && W.card.isConnected) { syncCommentChrome(W); syncFrameComments(W); }
        }
        return ui;
      }, () => { commentsPromise = null; return null; });
      return commentsPromise;
    }
    function controllerForWidget(W) {
      if (!W || !commentsMod) return null;
      const cid = convOf(W);
      if (W.remote) {
        const extUi = W.env && typeof W.env.getCommentsUI === 'function' ? W.env.getCommentsUI() : null;
        if (extUi) return extUi;
      } else if (cid != null && currentConvId() === cid) {
        return commentsMod;
      }
      if (!W.standaloneComments && typeof commentsMod.fork === 'function') {
        const myScope = W.remote ? W.scope : 'home';
        const myMid = Number(W.mid);
        W.standaloneComments = commentsMod.fork({
          scope: myScope,
          api: (method, path, body) => W.api(method, path, body),
          passiveRead: (path, passive) => passive ? path + (path.indexOf('?') >= 0 ? '&' : '?') + 'passive=1' : path,
          threadReadable: () => false,
          markConvRead: null,
          getConv: () => widgetConvMeta(W) || (cid != null ? { id: cid, kind: 'owner_agent', read_only: true } : null),
          getConvMeta: (id) => id === cid ? widgetConvMeta(W) : commentsMod.getConvMeta(id),
          getMsg: (mid) => Number(mid) === myMid ? commentMsg(W) : null,
          getMsgNode: () => null,
          onThreadOpened: (thread) => markWidgetCommentSeen(W, thread),
          updateParentThread: (parentMid, thread) => {
            if (Number(parentMid) === myMid && thread) noteWidgetThread(W, thread);
          },
        });
      }
      return W.standaloneComments || commentsMod;
    }
    function syncFrameComments(W) {
      if (!W || !W.port) return;
      const list = Array.isArray(W.commentThreads) ? W.commentThreads : [];
      const activeUi = controllerForWidget(W);
      const hl = activeUi && typeof activeUi.getWidgetHighlights === 'function' ? activeUi.getWidgetHighlights(W.mid) : { activeTid: null, pending: null };
      const numToTid = new Map();
      const tidToNum = new Map();
      const items = [];
      let n = 1;
      for (const t of list) {
        if (!t || t.dismissed_at != null || t.anchor_kind !== 'widget') continue;
        const num = n++;
        numToTid.set(num, t.id);
        tidToNum.set(t.id, num);
        items.push({
          n: num,
          quote: t.quote_text,
          prefix: t.quote_prefix || '',
          suffix: t.quote_suffix || '',
          occurrence: t.quote_occurrence,
          color: t.highlight_color || 'amber',
          state: hl.activeTid === t.id ? 'active' : '',
        });
      }
      W.commentNumToTid = numToTid;
      W.commentTidToNum = tidToNum;
      W.commentHadActive = hl.activeTid != null;
      W.commentHadDraft = !!(hl.pending && hl.pending.quote_text);
      if (hl.pending && hl.pending.quote_text) {
        items.push({
          n: n,
          quote: hl.pending.quote_text,
          prefix: hl.pending.quote_prefix || '',
          suffix: hl.pending.quote_suffix || '',
          occurrence: hl.pending.quote_occurrence,
          color: hl.pending.highlight_color || 'amber',
          state: 'draft',
          draft: true,
        });
      }
      W.port.postMessage({ type: 'lw:comments', items });
    }
    function syncCommentChrome(W, knownW) {
      if (!W || !W.commentBtn) return;
      const threads = Array.isArray(W.commentThreads) ? W.commentThreads : [];
      const liveCount = threads.filter((t) => t && t.dismissed_at == null).length;
      const total = threads.length;
      const unread = hasUnreadComments(W);
      const isStageView = !!(W.floating || W.expanded);
      const cardW = knownW || (W.card ? W.card.offsetWidth : 0);
      const narrowCard = (cardW > 0 && cardW < 380) || (host.isPhone() && W.floating && W.dockMode);
      W.commentBtn.hidden = !isStageView || total === 0 || narrowCard;
      syncQuickList(W, !!narrowCard);
      if (W.commentNum) W.commentNum.textContent = String(liveCount || total);
      if (W.commentDot) W.commentDot.hidden = !unread;
      const lbl = (liveCount ? `${liveCount} ${liveCount === 1 ? 'comment' : 'comments'}` : `${total} dismissed ${total === 1 ? 'comment' : 'comments'}`) + (unread ? ', unread' : '');
      W.commentBtn.setAttribute('aria-label', lbl);
      W.commentBtn.dataset.tip = lbl;
    }
    // Task #486: reads may overlap, so an answer older than the one on screen is dropped, and a thread this browser changed
    // since the read began stays on top of its answer. The newest read is repeated a few times when it fails; after that
    // the next comment, reconnect or message asks again.
    const COMMENT_RETRY_MS = [1500, 5000, 15000, 45000];
    function commentReadMayPass(e) {
      const s = Number(e && e.status) || 0;
      return errorCode(e) !== 'not_allowed' && (s === 0 || s === 408 || s === 429 || s >= 500);
    }
    function fetchWidgetComments(W, tries) {
      const cid = convOf(W);
      if (!W || !cid || !W.api) return;
      clearTimeout(W.commentRetry);
      const read = { seq: (W.commentSeq || 0) + 1, notes: [] }, n = tries || 0;
      W.commentSeq = read.seq;
      if (!W.commentReads) W.commentReads = new Set();
      W.commentReads.add(read);
      readWidgetComments(W, cid, read).catch((e) => {
        if (read.seq !== W.commentSeq || n >= COMMENT_RETRY_MS.length || !commentReadMayPass(e)) return;
        W.commentRetry = setTimeout(() => { if (cards.get(W.key) === W) fetchWidgetComments(W, n + 1); }, COMMENT_RETRY_MS[n]);
      }).then(() => W.commentReads.delete(read));
    }
    function readWidgetComments(W, cid, read) {
      const myMid = W.mid;
      return W.api('GET', `/api/v1/conversations/${cid}/messages?around=${myMid}&limit=1`).then((res) => {
        if (cards.get(W.key) !== W || read.seq < (W.commentShown || 0)) return;
        const rows = (res && res.messages) || [];
        const hit = rows.find((x) => x && Number(x.id) === Number(myMid));
        if (!hit) return;
        W.commentShown = read.seq;
        // A widget opened from the Atrium starts without its message's sender, whom a comment goes to by default.
        if (W.m && !W.m.sender && hit.sender) W.m.sender = hit.sender;
        const list = Array.isArray(hit.comment_threads) ? hit.comment_threads.slice() : [];
        for (const t of read.notes) putThread(list, t);
        setWidgetThreads(W, list);
        if (W.standaloneComments && typeof W.standaloneComments.refreshWidgetStatus === 'function') {
          W.standaloneComments.refreshWidgetStatus(myMid);
        }
        if (commentsMod && typeof commentsMod.refreshWidgetStatus === 'function') {
          commentsMod.refreshWidgetStatus(myMid);
        }
      });
    }
    function visibleFrameBounds(W) {
      if (!W || !W.frame || !W.card) return null;
      const fr = W.frame.getBoundingClientRect();
      const cr = W.card.getBoundingClientRect();
      let left = Math.max(fr.left, cr.left, 4);
      let top = Math.max(fr.top, cr.top, 4);
      let right = Math.min(fr.right, cr.right, root.innerWidth - 4);
      let bottom = Math.min(fr.bottom, cr.bottom, root.innerHeight - 4);
      if (!W.floating && !W.expanded && typeof host.messagesBox === 'function') {
        const mb = host.messagesBox();
        if (mb) {
          const mr = mb.getBoundingClientRect();
          left = Math.max(left, mr.left + 4);
          top = Math.max(top, mr.top + 4);
          right = Math.min(right, mr.right - 4);
          bottom = Math.min(bottom, mr.bottom - 4);
        }
      }
      if (right <= left || bottom <= top) return null;
      return { fr, left, top, right, bottom };
    }
    function framePointToPage(W, fx, fy) {
      const b = visibleFrameBounds(W);
      if (!b || !Number.isFinite(fx) || !Number.isFinite(fy)) return null;
      const ow = W.frame.offsetWidth || b.fr.width || 1;
      const oh = W.frame.offsetHeight || b.fr.height || 1;
      if (fx < -16 || fy < -16 || fx > ow + 16 || fy > oh + 16) return null;
      return {
        x: b.fr.left + fx * (b.fr.width / ow),
        y: b.fr.top + fy * (b.fr.height / oh),
        bounds: b,
      };
    }
    function frameRectToPage(W, r) {
      if (!r || typeof r !== 'object') return null;
      const p1 = framePointToPage(W, r.left, r.top);
      const p2 = framePointToPage(W, r.right, r.bottom);
      if (!p1 || !p2) return null;
      return { left: p1.x, top: p1.y, right: p2.x, bottom: p2.y, bounds: p1.bounds };
    }
    function sanitizeWidgetSelect(W, m) {
      const q = typeof m.quote === 'string' ? m.quote.replace(/\r\n?/g, '\n').replace(/\s+/g, ' ').trim().slice(0, 500).trim() : '';
      if (!q) return null;
      const prefix = typeof m.prefix === 'string' ? m.prefix.slice(0, 32) : '';
      const suffix = typeof m.suffix === 'string' ? m.suffix.slice(0, 32) : '';
      const occurrence = Number.isSafeInteger(m.occurrence) && m.occurrence >= 0 && m.occurrence < 2147483648 ? m.occurrence : 0;
      const section = typeof m.section === 'string' ? m.section.replace(/\s+/g, ' ').trim().slice(0, 80) || null : null;
      const pg = frameRectToPage(W, m.rect);
      if (!pg) return null;
      const mine = W.state ? W.state.private != null : !!(W.m && W.m.widget && W.m.widget.has_private);
      return {
        messageId: W.mid,
        anchorKind: 'widget',
        quoteText: q,
        coords: { quote_prefix: prefix, quote_suffix: suffix, quote_occurrence: occurrence },
        anchorSection: section,
        parentBodySha: W.frameSha || W.sha || null,
        hasPrivate: mine,
        parentMsg: commentMsg(W),
        anchorRect: { left: pg.left, top: pg.top, right: pg.right, bottom: pg.bottom },
        bounds: pg.bounds,
      };
    }
    function showSelBtn(W, ctx) {
      if (!canCommentWidget(W)) { dismissSelBtn(); return; }
      if (!selBtnEl || !selBtnEl.isConnected) {
        selBtnEl = el('button', {
          type: 'button', class: 'lw-sel-btn', popover: 'manual', hidden: true,
          'aria-label': 'Comment on selection',
        }, ico('comment', 13), el('span', { text: 'Comment' }));
        selBtnEl.addEventListener('pointerdown', (ev) => ev.preventDefault());
        selBtnEl.addEventListener('click', () => {
          const curW = selBtnW, curCtx = selBtnCtx;
          dismissSelBtn();
          if (!curW || !curCtx) return;
          ensureCommentBridge().then(() => {
            const ui = controllerForWidget(curW);
            if (ui && canCommentWidget(curW)) ui.openCreate(curCtx);
          });
        });
        document.body.append(selBtnEl);
      }
      selBtnW = W; selBtnCtx = ctx;
      selBtnEl.hidden = false;
      if (typeof selBtnEl.showPopover === 'function') {
        if (selBtnEl.matches(':popover-open')) { try { selBtnEl.hidePopover(); } catch (_e) {} }
        try { selBtnEl.showPopover(); } catch (_e) {}
      }
      const bw = selBtnEl.offsetWidth || 96, bh = selBtnEl.offsetHeight || 30;
      const b = ctx.bounds;
      const maxX = Math.max(b.left, b.right - bw);
      const maxY = Math.max(b.top, b.bottom - bh);
      const rawX = ctx.anchorRect.right - bw / 2;
      const rawY = ctx.anchorRect.top - bh - 6 >= b.top ? ctx.anchorRect.top - bh - 6 : ctx.anchorRect.bottom + 6;
      selBtnEl.style.left = Math.max(b.left, Math.min(rawX, maxX)) + 'px';
      selBtnEl.style.top = Math.max(b.top, Math.min(rawY, maxY)) + 'px';
    }
    function showSelMenu(W, ctx, px, py) {
      dismissSelBtn();
      dismissSelMenu();
      const menu = el('div', { class: 'ctx-menu lw-sel-menu', role: 'menu', popover: 'manual' });
      const copyBtn = el('button', {
        type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'copy-widget-sel',
        onclick: () => { dismissSelMenu(); if (typeof host.copyText === 'function') host.copyText(ctx.quoteText); },
      }, el('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, ico('text', 15)), el('span', { class: 'ctx-label', text: 'Copy' }));
      menu.append(copyBtn);
      if (canCommentWidget(W)) {
        menu.append(el('button', {
          type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'comment-widget-sel',
          onclick: () => {
            dismissSelMenu();
            ensureCommentBridge().then(() => {
              const ui = controllerForWidget(W);
              if (ui && canCommentWidget(W)) ui.openCreate(ctx);
            });
          },
        }, el('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, ico('comment', 15)), el('span', { class: 'ctx-label', text: 'Comment\u2026' })));
      }
      document.body.append(menu);
      selMenuEl = menu; selMenuW = W;
      if (typeof menu.showPopover === 'function') {
        try { menu.showPopover(); } catch (_e) {}
      }
      const b = ctx.bounds;
      const mw = menu.offsetWidth || 160, mh = menu.offsetHeight || 72;
      menu.style.left = Math.max(b.left, Math.min(px, Math.max(b.left, b.right - mw))) + 'px';
      menu.style.top = Math.max(b.top, Math.min(py, Math.max(b.top, b.bottom - mh))) + 'px';
      const onDown = (ev) => { if (!menu.contains(ev.target)) dismissSelMenu(); };
      const onKeyMenu = (ev) => {
        if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); dismissSelMenu(); }
        else if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
          ev.preventDefault();
          const items = Array.from(menu.querySelectorAll('[role="menuitem"]'));
          const i = items.indexOf(document.activeElement);
          if (items.length) items[(i + (ev.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length].focus();
        }
      };
      document.addEventListener('pointerdown', onDown, true);
      document.addEventListener('keydown', onKeyMenu, true);
      selMenuCleanup = () => {
        document.removeEventListener('pointerdown', onDown, true);
        document.removeEventListener('keydown', onKeyMenu, true);
      };
      copyBtn.focus({ preventScroll: true });
    }
    function openWidgetCommentList(W, orderedTids, anchorEl, rect) {
      ensureCommentBridge().then(() => {
        const ui = controllerForWidget(W);
        if (!ui) return;
        const all = Array.isArray(W.commentThreads) ? W.commentThreads : [];
        const picked = orderedTids
          ? orderedTids.map((id) => all.find((t) => t && t.id === id)).filter(Boolean)
          : all;
        if (!picked.length) return;
        const msgObj = commentMsg(W);
        if (picked.length === 1) markWidgetCommentSeen(W, picked[0]);
        ui.openList(msgObj, picked, anchorEl || W.commentBtn || W.moreBtn, rect || null);
      });
    }
    document.addEventListener('focusin', (ev) => {
      const btn = ev.target && ev.target.closest ? ev.target.closest('.lw-tool.float') : null;
      const card = btn && btn.closest('.lw-card');
      lastFloatFocusW = (card && card._lw && !card._lw.floating && !card._lw.expanded && card._lw.floatBtn === btn) ? card._lw : null;
    }, true);
    // Task #448: iOS can drop the click of a tap if new controls appear between its press and that click, and raising a window
    // redraws the Atrium. So a touch press on a header control changes nothing: its click raises the window, then acts.
    let headTapAt = 0;
    const headTapHeld = () => headTapAt > 0 && performance.now() - headTapAt < 1000;
    const activateOwnerOf = (node) => {
      const owner = owningWidgetWindow(node);
      if (owner) {
        if (focusedWidget !== owner || !isCardTopmost(owner)) activateWidgetWindow(owner, { fromPointer: true });
      } else {
        setFrameFocused(null);
        if (focusedWidget) setFocusedWidget(null);
      }
    };
    document.addEventListener('pointerdown', (ev) => {
      pointerDownPrevFocused.set(ev, focusedWidget);
      if (!ev.target || !ev.target.closest || !ev.target.closest('.lw-tool.float')) lastFloatFocusW = null;
      headTapAt = (ev.pointerType === 'touch' || ev.pointerType === 'pen') && ev.target?.closest?.('.lw-head')
        && ev.target.closest(HEAD_INTERACTIVE_SEL) ? performance.now() : 0;
      if (!suppressingFocusClear && !headTapAt) activateOwnerOf(ev.target);
    }, true);
    document.addEventListener('pointercancel', () => { headTapAt = 0; }, true);
    document.addEventListener('click', (ev) => {
      if (!headTapAt) return;
      headTapAt = 0;
      if (activeMenuW) closeOnOutside(ev);
      activateOwnerOf(ev.target);
    }, true);
    document.addEventListener('focusin', (ev) => {
      if (suppressingFocusClear) return;
      const owner = owningWidgetWindow(ev.target);
      if (owner && ev.target !== owner.frame && owner.frameFocused) owner.frameFocused = false;
      if (!headTapHeld()) activateOwnerOf(ev.target);
    }, true);
    root.addEventListener('blur', () => {
      if (suppressingFocusClear) return;
      const ae = document.activeElement;
      if (!ae || ae.tagName !== 'IFRAME') return;
      for (const W of cards.values()) {
        if (W.frame === ae) {
          if (isDesktopWindowCard(W)) activateWidgetWindow(W, { fromFrame: true, preserveFrame: true });
          else if (focusedWidget) setFocusedWidget(null);
          break;
        }
      }
    });
    document.addEventListener('scroll', (ev) => {
      if (!selBtnW && !selMenuW) return;
      if (selMenuEl && ev.target && selMenuEl.contains(ev.target)) return;
      dismissSelUI();
    }, true);
    root.addEventListener('resize', () => {
      if (selBtnW || selMenuW) dismissSelUI();
      const W = lastFloatFocusW;
      if (!W) return;
      if (!W.card || !W.card.isConnected || W.floating || W.expanded) { lastFloatFocusW = null; return; }
      const ae = document.activeElement;
      const floatHidden = !W.floatBtn || W.floatBtn.hidden || !W.floatBtn.getClientRects().length;
      if (floatHidden && (ae === document.body || ae === W.floatBtn)) {
        lastFloatFocusW = null;
        focusInlineReturn(W);
      }
    });
    if (root.visualViewport) root.visualViewport.addEventListener('resize', () => { if (selBtnW || selMenuW) dismissSelUI(); });
    let floatW = null;                  // the one floating card
    let snapKey = null;                 // Task #479: the one widget snapped over the side rails (a key: it outlives a reopen)
    let snapRO = null, snapEl = null;   // its watch on the live chat seam, and the preview shown while dragging
    let panW = null;                    // the one card driving an external middle-drag pan
    let activeTrack = null;             // the active drag/resize cancel handler across all floating cards
    let audioMod = null;                // Task #373: lazy P2P audio controller, loaded only on interaction
    let audioLoadPromise = null;
    let filesMod = null;                // Task #422 Phase 1: lazy local file/folder bridge
    let filesLoadPromise = null;
    let hdf5Mod = null;                 // Task #422 Phase 2: lazy sandboxed HDF5 worker controller
    let hdf5LoadPromise = null;
    let imgPopMod = null;               // Task #382: lazy native lightbox, loaded only on interaction
    let imgPopLoadPromise = null;
    let lightboxOwner = null;           // { W, port, ids: Set<number>, seq, dlg, onClose }
    let lightboxSeq = 0;
    let leaveEpoch = 0;                 // monotonic counter bumped on leave() to cancel pending inline media.open()
    // Task #377 Stage 2: persistent #widget-stage inside #main, caps, focus z-order, fallback inline anchors, and Stage 3 hooks.
    let stageEl = null;
    let focusSeq = 0;
    let focusedWidget = null;
    const pointerDownPrevFocused = new WeakMap();
    function prevFocusedForEvent(ev) {
      return (ev && pointerDownPrevFocused.has(ev)) ? pointerDownPrevFocused.get(ev) : focusedWidget;
    }
    let suppressingFocusClear = 0;
    let stageSessionGen = 0;
    let chooserDlg = null;
    const mqNarrowPhone = typeof root.matchMedia === 'function' ? root.matchMedia('(width < 640px)') : null;
    const isNarrowPhone = () => (mqNarrowPhone ? mqNarrowPhone.matches : (root.innerWidth || document.documentElement.clientWidth || 1024) < 640);
    let lastPhone = host.isPhone();
    let lastNarrow = isNarrowPhone();
    const pendingLaunches = new Map();  // runtime key ('local:<mid>' | 'org:<orgId>:<mid>') -> slot reservation token
    const isPendingLive = (tok) => !!(tok && !tok.ended && !(typeof tok.isCancelled === 'function' && tok.isCancelled()));
    const runtimeSubs = new Set();      // Stage 3 subscribers
    let launcherHooks = {};
    const curSessionGen = () => (typeof host.sessionGen === 'function' ? host.sessionGen() : 0);
    const curAccountGen = () => (typeof host.accountGen === 'function' ? host.accountGen() : 0);
    const curOrgKey = () => (typeof host.orgKey === 'function' ? host.orgKey() : (root.location ? root.location.origin : 'local'));
    const supportsMoveBefore = () => !(root.__LYRA_FORCE_NO_MOVE_BEFORE || host.disableMoveBefore)
      && typeof Element !== 'undefined' && typeof Element.prototype.moveBefore === 'function';
    const useStageInlineFallback = (scope, remote) => scope === 'local' && !remote && !supportsMoveBefore() && !isNarrowPhone();
    const canStage = (W) => !!(W && !isEnded(W) && ((W.scope === 'local' && !W.remote)
      || (W.remote && typeof host.atrium === 'function' && host.atrium('can', true))));
    const cssEsc = (s) => (root.CSS && typeof root.CSS.escape === 'function' ? root.CSS.escape(String(s)) : String(s).replace(/["\\]/g, '\\$&'));
    const resolveRuntimeKey = (idOrKey, scope) => {
      if (idOrKey && typeof idOrKey === 'object') return idOrKey.key || null;
      if (typeof idOrKey === 'string' && (idOrKey.startsWith('local:') || idOrKey.startsWith('org:'))) return idOrKey;
      const num = posInt(Number(idOrKey));
      return num ? key(scope || 'local', num) : null;
    };
    const cardOfRuntime = (idOrKey) => {
      if (idOrKey && typeof idOrKey === 'object') return idOrKey;
      const k = resolveRuntimeKey(idOrKey);
      return k ? (cards.get(k) || null) : null;
    };
    const isWidgetConnected = (W) => (W && W.remote && W.env && typeof W.env.connected === 'function'
      ? !!W.env.connected() : !!host.connected());
    const visibleCap = () => (host.isPhone() ? 1 : 3);
    const persistentCap = () => (host.isPhone() ? 2 : 4);
    const mountedCap = () => (host.isPhone() ? 3 : 6);
    const REVOKED_CODES = new Set(['not_member', 'forbidden', 'no_widget', 'no_message', 'widget_bundle_unavailable']);
    const isRevokedError = (e) => !!(e && (e.status === 403 || e.status === 404 || REVOKED_CODES.has(errorCode(e))));
    function ensureStage() {
      if (stageEl && stageEl.isConnected) return stageEl;
      const hostRoot = (typeof host.stageRoot === 'function' && host.stageRoot()) || document.getElementById('main') || document.body;
      stageEl = el('div', { id: 'widget-stage', class: 'lw-stage' });
      hostRoot.append(stageEl);
      return stageEl;
    }
    function maybeRemoveStage() {
      if (!stageEl) return;
      for (const W of cards.values()) {
        if (W.staged || W.stageInline) return;
      }
      if (stageEl.childElementCount === 0) {
        stageEl.remove();
        stageEl = null;
      }
    }
    function stagedCards() {
      const out = [];
      for (const W of cards.values()) if (W.staged) out.push(W);
      return out;
    }
    function isDesktopWindowCard(W) {
      return !!(W && !W.minimized && (W.expanded || (W.floating && !W.dockMode)) && W.card && W.card.isConnected && cards.get(W.key) === W);
    }
    function hasExpanded() {
      for (const W of cards.values()) {
        if (W.expanded && !W.minimized && W.card && W.card.isConnected) return true;
      }
      return false;
    }
    function visibleWindowCards() {
      const out = [];
      for (const W of cards.values()) {
        if (!W.minimized && (W.expanded || W.floating) && W.card && W.card.isConnected) out.push(W);
      }
      return out;
    }
    function topVisibleWindowCard(excludeW) {
      const vis = visibleWindowCards().filter((x) => x !== excludeW && !x.dockMode);
      if (!vis.length) return null;
      vis.sort((a, b) => (a.lastFocusedAt || 0) - (b.lastFocusedAt || 0));
      return vis[vis.length - 1];
    }
    function isCardTopmost(W) {
      if (!W || W.minimized || !(W.expanded || W.floating) || !W.card || !W.card.isConnected) return false;
      const vis = visibleWindowCards();
      if (!vis.includes(W)) return false;
      return vis.length === 1
        ? (W.lastFocusedAt || 0) > 0
        : vis.every((x) => x === W || (W.lastFocusedAt || 0) > (x.lastFocusedAt || 0));
    }
    function owningWidgetWindow(node) {
      if (!node || !node.closest) return null;
      const card = node.closest('.lw-card');
      if (card && card._lw && card._lw.card === card && isDesktopWindowCard(card._lw)) return card._lw;
      if (node.closest('.lw-menu') && isDesktopWindowCard(activeMenuW)) return activeMenuW;
      if (node.closest('.lw-sel-btn') && isDesktopWindowCard(selBtnW)) return selBtnW;
      if (node.closest('.lw-sel-menu') && isDesktopWindowCard(selMenuW)) return selMenuW;
      return null;
    }
    function repopOverlay(node) {
      if (!node || !node.isConnected || !node.matches || !node.matches(':popover-open')) return;
      const ae = node.contains(document.activeElement) ? document.activeElement : null;
      suppressingFocusClear++;
      try {
        node.hidePopover();
        node.showPopover();
      } catch (_e) { /* ignored */ }
      finally { suppressingFocusClear--; }
      if (ae && ae.isConnected && document.activeElement !== ae && typeof ae.focus === 'function') {
        try { ae.focus({ preventScroll: true }); } catch (_e) { /* ignored */ }
      }
    }
    function resyncHigherTopLayerOverlays() {
      for (const fs of document.querySelectorAll('.float-shell:popover-open')) {
        repopOverlay(fs);
        for (const sub of fs.querySelectorAll('[role="menu"]:popover-open, [role="listbox"]:popover-open, #comment-mention-list:popover-open')) {
          repopOverlay(sub);
        }
      }
      for (const m of document.querySelectorAll('.lw-menu:popover-open')) repopOverlay(m);
      for (const sb of document.querySelectorAll('.lw-sel-btn:popover-open')) repopOverlay(sb);
      for (const sm of document.querySelectorAll('.lw-sel-menu:popover-open')) repopOverlay(sm);
      for (const tl of document.querySelectorAll('.lw-toasts:popover-open')) repopOverlay(tl);
      root.dispatchEvent(new Event('lyra:top-layer-sync'));
    }
    function ensureFloatsInTopLayer(excludeW) {
      if (isNarrowPhone()) return false;
      const floats = [];
      for (const W of cards.values()) {
        if (W !== excludeW && W.floating && !W.minimized && !W.dockMode && W.card && W.card.isConnected) {
          floats.push(W);
        }
      }
      floats.sort((a, b) => (a.lastFocusedAt || 0) - (b.lastFocusedAt || 0));
      let promoted = false;
      for (const F of floats) {
        if (typeof F.card.showPopover !== 'function') continue;
        if (!F.card.matches(':popover-open')) {
          suppressingFocusClear++;
          try {
            F.card.popover = 'manual';
            F.card.showPopover();
            promoted = true;
          } catch (_e) { /* ignored */ }
          finally { suppressingFocusClear--; }
        }
      }
      return promoted;
    }
    function demoteStagedFloatsFromTopLayer() {
      const allNonExp = stagedCards().filter((W) => !W.expanded && W.card && W.card.isConnected);
      for (const F of allNonExp) {
        const isPopOpen = !!(F.card.matches && F.card.matches(':popover-open'));
        if (isPopOpen || F.card.hasAttribute('popover')) {
          const hadFrameFocus = !!(F.frame && !F.minimized && document.activeElement === F.frame);
          if (isPopOpen) {
            suppressingFocusClear++;
            try { F.card.hidePopover(); } catch (_e) { /* ignored */ }
            finally { suppressingFocusClear--; }
          }
          F.card.removeAttribute('popover');
          if (hadFrameFocus && F.port && F.ready) enterFrame(F, { preserve: true });
        }
      }
      const visibleFloats = allNonExp
        .filter((W) => W.floating && !W.minimized)
        .sort((a, b) => (a.lastFocusedAt || 0) - (b.lastFocusedAt || 0));
      for (let i = 0; i < visibleFloats.length; i++) {
        const nextZ = String(i + 1);
        if (visibleFloats[i].card.style.zIndex !== nextZ) {
          visibleFloats[i].card.style.zIndex = nextZ;
        }
      }
      root.dispatchEvent(new Event('lyra:top-layer-sync'));
    }
    function raiseTopLayer(W, opts) {
      if (!W || !W.card || !W.card.isConnected || W.minimized) return { raised: false, didRepopover: false };
      if (hasExpanded() && !isNarrowPhone() && (W.expanded || (W.floating && !W.dockMode))) {
        const promotedOthers = ensureFloatsInTopLayer(W);
        const alreadyTop = isCardTopmost(W) && W.card.matches && W.card.matches(':popover-open') && !promotedOthers;
        if (alreadyTop) return { raised: false, didRepopover: false };
        W.lastFocusedAt = ++focusSeq;
        let didRepopover = false;
        if (typeof W.card.showPopover === 'function') {
          suppressingFocusClear++;
          try {
            if (W.card.matches && W.card.matches(':popover-open')) {
              try { W.card.hidePopover(); } catch (_e) { /* ignored */ }
            }
            W.card.popover = 'manual';
            W.card.showPopover();
            didRepopover = true;
          } catch (_e) { /* ignored */ }
          finally { suppressingFocusClear--; }
        }
        resyncHigherTopLayerOverlays();
        if (didRepopover && opts && opts.preserveFrame && !W.minimized && W.frame && W.port && W.ready) {
          enterFrame(W, { preserve: true });
        }
        return { raised: true, didRepopover };
      }
      if (!hasExpanded() && W.staged && W.floating && W.card && ((W.card.matches && W.card.matches(':popover-open')) || W.card.hasAttribute('popover'))) {
        if (W.card.matches && W.card.matches(':popover-open')) {
          suppressingFocusClear++;
          try { W.card.hidePopover(); } catch (_e) { /* ignored */ }
          finally { suppressingFocusClear--; }
        }
        W.card.removeAttribute('popover');
      }
      const vis = visibleStagedCards().filter((x) => x.floating && !x.expanded);
      const alreadyTop = W.staged
        ? (isCardTopmost(W) && (W.expanded || !W.card || W.card.style.zIndex === String(vis.length)))
        : isCardTopmost(W);
      if (alreadyTop) return { raised: false, didRepopover: false };
      W.lastFocusedAt = ++focusSeq;
      const list = vis.sort((a, b) => (a.lastFocusedAt || 0) - (b.lastFocusedAt || 0));
      for (let i = 0; i < list.length; i++) {
        const nextZ = String(i + 1);
        if (list[i].card && !list[i].expanded && list[i].card.style.zIndex !== nextZ) {
          list[i].card.style.zIndex = nextZ;
        }
      }
      if (!W.staged && W.floating && !W.dockMode && typeof W.card.showPopover === 'function') {
        suppressingFocusClear++;
        try {
          if (W.card.matches && W.card.matches(':popover-open')) {
            try { W.card.hidePopover(); } catch (_e) { /* ignored */ }
          }
          W.card.popover = 'manual';
          W.card.showPopover();
        } catch (_e) { /* ignored */ }
        finally { suppressingFocusClear--; }
        resyncHigherTopLayerOverlays();
      }
      return { raised: true, didRepopover: false };
    }
    function setFrameFocused(W) {
      for (const C of cards.values()) C.frameFocused = (C === W);
    }
    function setFocusedWidget(W) {
      const next = isDesktopWindowCard(W) ? W : null;
      if (!next || focusedWidget !== next) setFrameFocused(null);
      if (focusedWidget === next) return;
      focusedWidget = next;
      syncTopStageCard();
    }
    function activateWidgetWindow(W, opts) {
      if (!isDesktopWindowCard(W)) return false;
      const o = opts || {};
      const res = raiseTopLayer(W, { preserveFrame: !!o.preserveFrame });
      const focusChanged = focusedWidget !== W;
      focusedWidget = W;
      if (o.fromFrame) setFrameFocused(W);
      else if (focusChanged) setFrameFocused(null);
      if (res.raised || focusChanged) syncTopStageCard();
      if (o.focus && !W.minimized) focusWidgetNeutral(W, { preserve: !!o.preserveFrame });
      if (res.raised && W.staged) {
        if (o.fromPointer || o.fromFrame) setTimeout(() => notifyRuntimes(), 0);
        else notifyRuntimes();
      }
      return true;
    }
    let lastClosedWidget = null;
    let reopenSeq = 0;
    const PERMANENT_REOPEN_FAILS = new Set(['revoked', 'ended', 'unauthorized', 'invalid_id', 'no_conversation', 'owner_only', 'missing_env']);
    function clearLastClosedWidget(match) {
      if (!lastClosedWidget) return;
      if (match) {
        if (match.key && lastClosedWidget.key !== match.key) return;
        if (match.scope && match.scope !== 'local' && lastClosedWidget.scope !== match.scope) return;
        if (match.onlyStagedOrFloat && !lastClosedWidget.staged && lastClosedWidget.mode !== 'floating') return;
      }
      lastClosedWidget = null;
      reopenSeq += 1;
      syncWidgetKeyShield();
    }
    function captureLastClosed(W) {
      if (!W || !isDesktopWindowCard(W)) return null;
      const orgId = W.remote && typeof W.scope === 'string' && W.scope.startsWith('org:')
        ? posInt(Number(W.scope.slice(4))) : null;
      return {
        key: W.key,
        mid: W.mid,
        scope: W.scope,
        convId: convOf(W),
        title: widgetDisplayName(W) || widgetAuthoredTitle(W) || ('Widget #' + W.mid),
        mode: W.expanded ? 'expanded' : 'floating',
        snapped: snapKey === W.key,
        staged: !!W.staged,
        remote: !!W.remote,
        orgId,
        env: W.remote ? W.env : null,
      };
    }
    function closeFocusedWidget(W) {
      if (!W || !isDesktopWindowCard(W)) return false;
      const snap = captureLastClosed(W);
      const prev = lastClosedWidget;
      if (snap) {
        lastClosedWidget = snap;
        reopenSeq += 1;
      }
      let closed = false;
      if (W.staged) closed = !!closeRuntime(W.key, { reason: 'close' });
      else if (W.expanded) { closeFromFullView(W); closed = true; }
      else if (W.floating) { dock(W); closed = true; }
      if (!closed && snap) lastClosedWidget = prev;
      syncWidgetKeyShield();
      return closed;
    }
    async function reopenLastClosedWidget() {
      const rec = lastClosedWidget;
      if (!rec || isNarrowPhone() || host.isPhone()) return false;
      const inflight = pendingLaunches.get(rec.key);
      if (inflight && isPendingLive(inflight)) return false;
      const mySeq = ++reopenSeq;
      const sess0 = curSessionGen(), stage0 = stageSessionGen, acct0 = curAccountGen();
      const stale = () => reopenSeq !== mySeq || curSessionGen() !== sess0 || stageSessionGen !== stage0
        || curAccountGen() !== acct0 || isNarrowPhone() || host.isPhone();
      const existing = cards.get(rec.key);
      if (existing && existing.m && existing.m.state === 'cancelled') {
        clearLastClosedWidget({ key: rec.key });
        return false;
      }
      if (existing && existing.staged) {
        if (isEnded(existing)) {
          clearLastClosedWidget({ key: rec.key });
          return false;
        }
        if (existing.minimized) {
          return !!restoreRuntime(existing.key, { focus: true, keepAtriumOpen: !!existing.remote });
        }
        if (isDesktopWindowCard(existing)) {
          return !!focusRuntime(existing, { focus: true });
        }
      }
      if (existing && !existing.staged && isDesktopWindowCard(existing)) {
        return !!activateWidgetWindow(existing, { focus: true });
      }
      // Task #479: closed while snapped, it comes back snapped unless another widget took the place meanwhile.
      const resnap = () => { if (rec.snapped && !snapKey) setSnap(rec.key); };
      const unsnap = () => { const now = cards.get(rec.key); if (snapKey === rec.key && !(now && (now.floating || now.expanded || now.staged))) setSnap(null); };
      if (!rec.staged && existing && !existing.staged && cardLiveConnected(existing)) {
        if (rec.mode === 'expanded') {
          if (collapsed.has(existing.key)) {
            collapsed.delete(existing.key);
            writeCollapsed(collapsed);
            teardownFrame(existing);
            existing.body.replaceChildren();
            delete existing.card.dataset.state;
            paint(existing);
          }
          expand(existing, { focus: true });
          return !!existing.expanded;
        }
        if (isEnded(existing)) {
          clearLastClosedWidget({ key: rec.key });
          return false;
        }
        resnap();
        float(existing, { focus: true, animateEnter: true, remote: !!rec.remote });
        unsnap();
        return !!(existing.floating && !existing.minimized);
      }
      const canRemoteLaunch = !!(rec.remote && rec.orgId && rec.env && typeof rec.env.api === 'function'
        && typeof host.atrium === 'function' && host.atrium('can', true));
      if (rec.remote && !canRemoteLaunch) {
        clearLastClosedWidget({ key: rec.key });
        return false;
      }
      let res = null;
      resnap();
      try {
        res = await openRuntime(rec.remote ? rec.key : rec.mid, rec.remote ? {
          remote: true,
          orgId: rec.orgId,
          convId: rec.convId,
          env: rec.env,
          title: rec.title,
          focus: true,
          expand: rec.mode === 'expanded',
          isCancelled: stale,
        } : {
          convId: rec.convId,
          title: rec.title,
          focus: true,
          expand: rec.mode === 'expanded',
          isCancelled: stale,
        });
      } catch (_e) {
        return false;
      } finally { unsnap(); }
      if (stale()) return false;
      if (!res || !res.ok) {
        if (res && PERMANENT_REOPEN_FAILS.has(res.reason)) clearLastClosedWidget({ key: rec.key });
        return false;
      }
      return true;
    }
    function capturesKey(digit) {
      return !!(focusedWidget && isDesktopWindowCard(focusedWidget) && focusedWidget.captureKeys && focusedWidget.captureKeys.has(String(digit)));
    }
    function visibleStagedCards() {
      return stagedCards().filter((W) => !W.minimized && (W.floating || W.expanded));
    }
    function stagedKeys() {
      const s = new Set();
      for (const W of cards.values()) if (W.staged) s.add(W.key);
      return s;
    }
    function reservedPersistentCount(excludeKey) {
      const staged = stagedKeys();
      let n = staged.size;
      const ex = excludeKey == null ? null : (typeof excludeKey === 'string' ? excludeKey : key('local', Number(excludeKey)));
      for (const [pk, tok] of pendingLaunches.entries()) {
        if (!isPendingLive(tok)) continue;
        if ((!ex || pk !== ex) && !staged.has(pk)) n++;
      }
      return n;
    }
    function lruVisibleStaged(exceptW) {
      const all = visibleStagedCards().filter((x) => x !== exceptW);
      if (!all.length) return null;
      const nonExp = (host.isPhone() || isNarrowPhone()) ? all : all.filter((x) => !x.expanded);
      const list = nonExp.length ? nonExp : all;
      list.sort((a, b) => (a.lastFocusedAt || 0) - (b.lastFocusedAt || 0));
      return list[0];
    }
    function widgetCustomName(W) {
      if (!W) return null;
      if (W.state && 'custom_name' in W.state) return W.state.custom_name || null;
      if (W.m && W.m.widget && 'custom_name' in W.m.widget) return W.m.widget.custom_name || null;
      return null;
    }
    function widgetAuthoredTitle(W) {
      if (!W) return '';
      return String((W.state && W.state.title) || (W.m && W.m.widget && W.m.widget.title) || '').trim();
    }
    function widgetDisplayName(W) {
      if (!W) return '';
      const raw = (W.state && (W.state.display_name || W.state.custom_name || W.state.title))
        || (W.m && W.m.widget && (W.m.widget.display_name || W.m.widget.custom_name || W.m.widget.title)) || '';
      return String(raw).trim();
    }
    function syncWidgetDisplayName(W) {
      if (!W) return;
      const shown = widgetDisplayName(W);
      const authored = widgetAuthoredTitle(W);
      if (W.title && W.title.textContent !== shown) W.title.textContent = shown;
      if (W.title) {
        if (shown && authored && shown !== authored) W.title.title = `${shown} (original title: ${authored})`;
        else W.title.removeAttribute('title');
      }
      if (W.box) W.box.setAttribute('aria-label', `${shown || authored || 'Widget'}. Enter to use the widget, Escape to leave it.`);
    }
    function hasAtriumLauncher() {
      return Boolean(typeof host.atrium === 'function' && host.atrium('can'));
    }
    function syncGuestMinTray() {
      const mins = hasAtriumLauncher() ? []
        : stagedCards().filter((W) => W.minimized && !isEnded(W)).sort((a, b) => (a.launchedAt || 0) - (b.launchedAt || 0));
      if (!mins.length) {
        if (minTrayEl) { minTrayEl.remove(); minTrayEl = null; }
        return;
      }
      const rootStage = ensureStage();
      const prevFocused = minTrayEl && document.activeElement && minTrayEl.contains(document.activeElement)
        ? { mid: document.activeElement.dataset.mid, kind: document.activeElement.classList.contains('lw-min-close') ? 'close' : 'restore' }
        : null;
      if (!minTrayEl || !minTrayEl.isConnected) {
        minTrayEl = el('div', { class: 'lw-min-tray', role: 'region', 'aria-label': 'Minimized widgets' });
        rootStage.append(minTrayEl);
      }
      const pills = mins.map((W) => {
        const label = widgetDisplayName(W) || ('Widget #' + W.mid);
        const restoreBtn = el('button', {
          type: 'button', class: 'lw-min-restore ctl-face', 'data-mid': String(W.mid),
          'aria-label': `Restore ${label}`, title: `Restore ${label}`,
          onclick: () => restoreRuntime(W.key, { focus: true }),
        }, ico('float', 13), el('span', { class: 'lw-min-name', text: label }), el('span', { class: 'lw-min-act', text: 'Restore' }));
        const closeBtn = el('button', {
          type: 'button', class: 'lw-min-close ctl-face is-icon', 'data-mid': String(W.mid),
          'aria-label': `Close ${label}`, title: `Close ${label}`,
          onclick: () => closeRuntime(W.key),
        }, ico('close', 12));
        return el('div', { class: 'lw-min-pill', 'data-mid': String(W.mid) },
          hasUnreadComments(W) ? el('span', { class: 'lw-min-dot', 'aria-hidden': 'true' }) : null,
          restoreBtn, closeBtn);
      });
      minTrayEl.replaceChildren(...pills);
      if (prevFocused) {
        const sel = `.lw-min-${prevFocused.kind}[data-mid="${prevFocused.mid}"]`;
        const target = minTrayEl.querySelector(sel) || minTrayEl.querySelector('.lw-min-restore');
        if (target) target.focus({ preventScroll: true });
      }
    }
    function runtimeSnapshot(W) {
      const aSnap = audioMod && typeof audioMod.getControllerState === 'function' ? audioMod.getControllerState(W.key) : null;
      return {
        key: W.key,
        scope: W.scope,
        remote: !!W.remote,
        orgId: (W.remote && W.env && W.env.orgId != null) ? Number(W.env.orgId) : null,
        orgName: (W.remote && W.env && W.env.orgName) || null,
        mid: W.mid,
        convId: convOf(W),
        title: widgetDisplayName(W),
        mode: (W.m && W.m.widget && W.m.widget.mode) || 'static',
        listed: !!(W.m && W.m.widget && (W.m.widget.mode === 'live' || W.m.widget.quick_listed)),
        staged: !!W.staged,
        visible: !!(W.staged && !W.minimized && (W.floating || W.expanded)),
        minimized: !!W.minimized,
        expanded: !!W.expanded,
        ended: isEnded(W),
        reconnecting: !!W.reconnecting,
        grandfathered: !!W.grandfathered,
        hasAudio: hasWidgetAudio(W) || !!aSnap,
        audioPlaying: !!(aSnap && aSnap.playing),
        audioState: aSnap ? aSnap.state : null,
        isGuestAuthor: Boolean((W.state && 'is_guest_author' in W.state) ? W.state.is_guest_author : (W.m && W.m.widget && W.m.widget.is_guest_author)),
        needsYou: Boolean((W.state && W.state.needs_attention) || (W.receipt && W.receipt.status === 'error') || hasUnreadComments(W)),
        unreadComments: hasUnreadComments(W),
        lastFocusedAt: W.lastFocusedAt || 0,
        gen: W.gen || 0,
        hasPort: !!W.port,
        hasFrame: !!W.frame,
        zIndex: W.card ? (Number(W.card.style.zIndex) || 0) : 0,
      };
    }
    function getRuntimes() {
      return stagedCards()
        .sort((a, b) => (a.launchedAt || 0) - (b.launchedAt || 0))
        .map(runtimeSnapshot);
    }
    function getRuntime(midOrKey) {
      const k = resolveRuntimeKey(midOrKey);
      const W = k ? cards.get(k) : null;
      return W && W.staged ? runtimeSnapshot(W) : null;
    }
    function notifyRuntimes() {
      syncGuestMinTray();
      const list = getRuntimes();
      runtimeSubs.forEach((cb) => { try { cb(list); } catch (_e) { /* ignored */ } });
      if (typeof host.atrium === 'function') { try { host.atrium('rt', list); } catch (_e) { /* ignored */ } }
    }
    function syncTopStageCard() {
      if (focusedWidget && !isDesktopWindowCard(focusedWidget)) focusedWidget = null;
      const visWin = visibleWindowCards().filter((W) => !W.dockMode);
      const top = visWin.length
        ? visWin.slice().sort((a, b) => (a.lastFocusedAt || 0) - (b.lastFocusedAt || 0))[visWin.length - 1]
        : null;
      for (const W of cards.values()) {
        if (!W.card) continue;
        const isDesktopWin = Boolean(!W.minimized && (W.expanded || (W.floating && !W.dockMode)) && W.card.isConnected);
        const isTop = Boolean(isDesktopWin && W === top);
        // Full view on a phone is the only window there: it always looks active, so a tap never repaints its header.
        const isFoc = Boolean(isDesktopWin && (W === focusedWidget || (W.expanded && host.isPhone())));
        W.card.classList.toggle('is-top-card', isTop);
        W.card.classList.toggle('is-focused', isFoc);
        W.card.classList.toggle('is-unfocused', Boolean(isDesktopWin && !isFoc));
      }
      syncWidgetKeyShield();
    }
    function reducedMotion() {
      return typeof root.matchMedia === 'function' && root.matchMedia('(prefers-reduced-motion: reduce)').matches;
    }
    function floatAnimOrigin(W) {
      if (!W || !W.card || document.documentElement.dataset.kb === '1') return 'top center';
      const bar = document.getElementById('atrium-bar');
      if (!bar || !bar.isConnected || !bar.getClientRects().length) return 'top center';
      const target = bar.querySelector(`[data-at-rtkey="${cssEsc(W.key)}"]`)
        || (!W.remote ? bar.querySelector(`[data-at-mid="${W.mid}"]`) : null)
        || bar.querySelector('[data-at-overflow="1"]') || bar;
      const lr = target.getBoundingClientRect();
      const cr = W.card.getBoundingClientRect();
      if (!(lr.width > 0 && lr.height > 0 && cr.width > 0 && cr.height > 0)) return 'top center';
      const lx = lr.left + lr.width / 2;
      const ly = lr.top + lr.height / 2;
      const px = Math.max(0, Math.min(100, Math.round(((lx - cr.left) / cr.width) * 100)));
      const py = Math.max(0, Math.min(100, Math.round(((ly - cr.top) / cr.height) * 100)));
      return `${px}% ${py}%`;
    }
    function cancelFloatAnim(W) {
      if (!W) return;
      const a = W.floatAnim;
      W.floatAnim = null;
      W.floatAnimKind = null;
      if (a) { try { a.cancel(); } catch (_e) {} }
      if (W.card) {
        W.card.classList.remove('is-minimizing');
        W.card.style.transformOrigin = '';
      }
    }
    function finishFloatAnim(W) {
      if (!W || !W.floatAnim) return;
      const a = W.floatAnim;
      const kind = W.floatAnimKind;
      W.floatAnim = null;
      W.floatAnimKind = null;
      if (kind === 'enter') {
        try { a.finish(); } catch (_e) { try { a.cancel(); } catch (_e2) {} }
        if (W.card) W.card.style.transformOrigin = '';
      } else {
        try { a.cancel(); } catch (_e) {}
        if (W.card) {
          W.card.classList.remove('is-minimizing');
          W.card.style.transformOrigin = '';
        }
      }
    }
    function playFloatEnter(W) {
      if (!W || !W.card || !W.floating || W.dockMode || W.minimized || W.expanded) return;
      cancelFloatAnim(W);
      if (reducedMotion() || typeof W.card.animate !== 'function') return;
      W.card.style.transformOrigin = floatAnimOrigin(W);
      const anim = W.card.animate(
        [
          { opacity: 0, transform: 'translateY(6px) scale(.97)' },
          { opacity: 1, transform: 'none' },
        ],
        { duration: 200, easing: 'cubic-bezier(.2,.8,.2,1)', fill: 'none' }
      );
      W.floatAnim = anim;
      W.floatAnimKind = 'enter';
      const clear = () => {
        if (W.floatAnim === anim) {
          W.floatAnim = null;
          W.floatAnimKind = null;
          if (W.card) W.card.style.transformOrigin = '';
        }
      };
      anim.onfinish = clear;
      anim.oncancel = clear;
    }
    function trustFocusTarget(W) {
      if (!W || !W.card || W.card.dataset.state !== 'trust') return null;
      const run = W.card.querySelector('.lw-trust .lw-run');
      if (isFocusableVisible(run)) return run;
      const btn = W.card.querySelector('.lw-trust button');
      return isFocusableVisible(btn) ? btn : null;
    }
    function captureBoxFocus(W) {
      if (!W || !W.card || !W.card.isConnected || W.minimized) return null;
      const ae = document.activeElement;
      const inBox = !!((W.box && W.box.contains(ae)) || (W.frame && ae === W.frame));
      if (!inBox) return null;
      if (ae && ae.matches?.('.lw-trust .lw-run')) return 'run';
      if (ae && ae.matches?.('.lw-trust .lw-retry')) return 'retry';
      if (ae && ae.matches?.('.lw-trust .lw-text-btn')) return 'text';
      if (ae && ae.matches?.('.lw-trust')) return 'trust';
      return 'run';
    }
    function restoreTrustFocus(W, kind) {
      if (!kind || !W || !W.card || !W.card.isConnected || W.minimized || W.card.dataset.state !== 'trust') return false;
      if (kind === 'trust') {
        const box = W.card.querySelector('.lw-trust');
        const t = isFocusableVisible(box) ? box : W.card;
        if (t && typeof t.focus === 'function') { t.focus({ preventScroll: true }); return true; }
        return false;
      }
      const sel = kind === 'retry' ? '.lw-trust .lw-retry'
        : kind === 'text' ? '.lw-trust .lw-text-btn'
        : '.lw-trust .lw-run';
      let target = W.card.querySelector(sel);
      if (!isFocusableVisible(target)) target = trustFocusTarget(W);
      if (target && typeof target.focus === 'function') { target.focus({ preventScroll: true }); return true; }
      return false;
    }
    let kbdFocusEl = null;
    function clearKbdFocus(el) {
      const target = el || kbdFocusEl;
      if (target) {
        target.classList.remove('lw-kbd-focus');
        if (target === kbdFocusEl) kbdFocusEl = null;
      }
    }
    function focusFromKeyboard(el) {
      clearKbdFocus();
      if (!el || typeof el.focus !== 'function') return;
      el.focus({ preventScroll: true });
      if (document.activeElement === el) {
        el.classList.add('lw-kbd-focus');
        kbdFocusEl = el;
        el.addEventListener('blur', () => clearKbdFocus(el), { once: true });
      }
    }
    function focusOverlaySurface(W) {
      clearKbdFocus();
      if (!W || !W.card || !W.card.isConnected || W.minimized) return false;
      const st = W.card.dataset.state;
      const target = st === 'trust' ? W.card.querySelector('.lw-trust')
        : st === 'error' ? W.card.querySelector('.lw-dead') : null;
      if (target && isFocusableVisible(target) && typeof target.focus === 'function') {
        target.focus({ preventScroll: true });
        return true;
      }
      return false;
    }
    function focusCardSurface(W, opts) {
      clearKbdFocus();
      if (!W || !W.card || !W.card.isConnected || W.minimized) return false;
      setFrameFocused(null);
      const noZoomPan = !!(opts && opts.noZoomPan);
      const force = !!(opts && opts.force);
      const runFocus = (target) => {
        if (!target || typeof target.focus !== 'function') return false;
        if (noZoomPan && W.card.classList) W.card.classList.add('lw-no-zoom-pan');
        suppressingFocusClear++;
        try {
          if (force && document.activeElement === target && typeof target.blur === 'function') {
            target.blur();
          }
          target.focus({ preventScroll: true });
        } finally {
          suppressingFocusClear--;
          if (noZoomPan && W.card.classList) W.card.classList.remove('lw-no-zoom-pan');
        }
        return true;
      };
      const st = W.card.dataset.state;
      const overlay = st === 'trust' ? W.card.querySelector('.lw-trust')
        : st === 'error' ? W.card.querySelector('.lw-dead') : null;
      if (overlay && isFocusableVisible(overlay)) return runFocus(overlay);
      return runFocus(W.card);
    }
    function focusWidgetNeutral(W, opts) {
      clearKbdFocus();
      if (!W || !W.card || !W.card.isConnected || W.minimized) return false;
      if (isDesktopWindowCard(W)) setFocusedWidget(W);
      if (focusOverlaySurface(W)) {
        W.pendingFrameFocus = false;
        return true;
      }
      if (!isInlinePreview(W) && W.frame && W.port && W.ready) {
        W.pendingFrameFocus = false;
        enterFrame(W, opts && opts.preserve ? { preserve: true } : { body: true });
        return true;
      }
      const st = W.card.dataset.state;
      W.pendingFrameFocus = !isInlinePreview(W) && !collapsed.has(W.key) && st !== 'trust' && st !== 'error';
      if (typeof W.card.focus === 'function') { W.card.focus({ preventScroll: true }); return true; }
      return false;
    }
    function isRuntimeTopmost(W) {
      if (typeof W === 'number' || typeof W === 'string') W = cardOfRuntime(W);
      if (!W || !W.staged || W.minimized) return false;
      return isCardTopmost(W);
    }
    function focusRuntime(W, opts) {
      cancelDeferredFocusRestore();
      if (typeof W === 'number' || typeof W === 'string') W = cardOfRuntime(W);
      if (!W || !W.staged) return false;
      if (isDesktopWindowCard(W)) return activateWidgetWindow(W, opts);
      const vis = visibleStagedCards();
      const alreadyTop = isRuntimeTopmost(W) && (!W.card || W.expanded || W.card.style.zIndex === String(vis.length));
      if (alreadyTop) {
        syncTopStageCard();
        if (opts && opts.focus && !W.minimized) focusWidgetNeutral(W);
        return true;
      }
      W.lastFocusedAt = ++focusSeq;
      const list = vis.sort((a, b) => (a.lastFocusedAt || 0) - (b.lastFocusedAt || 0));
      for (let i = 0; i < list.length; i++) {
        const nextZ = String(i + 1);
        if (list[i].card && !list[i].expanded && list[i].card.style.zIndex !== nextZ) {
          list[i].card.style.zIndex = nextZ;
        }
      }
      syncTopStageCard();
      if (opts && opts.focus && !W.minimized) focusWidgetNeutral(W);
      // Never synchronously mutate Atrium DOM inside a tap's pointerdown/focusin (iOS Safari cancels click synthesis).
      if (opts && opts.fromPointer) setTimeout(() => notifyRuntimes(), 0);
      else notifyRuntimes();
      return true;
    }
    function buildAtriumPlaceholder(W) {
      const h = W.heldH || heightHint(W.m && W.m.widget && W.m.widget.height_hint);
      const label = hasAtriumLauncher() ? 'Active in Atrium' : (W.minimized ? 'Minimized widget' : 'Floating widget');
      return el('div', { class: 'lw-held lw-atrium-held', 'data-widget-held': String(W.mid), 'data-widget-scope': W.scope, style: `height:${h}px` },
        ico('float', 14),
        el('span', { text: label }),
        el('button', { type: 'button', class: 'lw-act ctl-face', onclick: () => restoreRuntime(W.key, { focus: true }) }, 'Restore'));
    }
    function screenToStageWorld(rect) {
      const st = ensureStage().getBoundingClientRect();
      const s = zoomScale();
      return {
        left: (rect.left - st.left) / s,
        top: (rect.top - st.top) / s,
        right: (rect.right - st.left) / s,
        bottom: (rect.bottom - st.top) / s,
        width: rect.width / s,
        height: rect.height / s,
      };
    }
    function syncStageInline(W) {
      if (!W || !W.stageInline || W.staged || W.expanded || !W.card || !W.inlineAnchor) return;
      if (!W.inlineAnchor.isConnected) return;
      const box = W.inlineAnchor.closest('#messages, .ext-thread-scroll');
      if (!box || !box.clientHeight) {
        W.card.classList.add('is-clipped-out');
        return;
      }
      const ar = W.inlineAnchor.getBoundingClientRect();
      const br = box.getBoundingClientRect();
      const vw = root.innerWidth || document.documentElement.clientWidth || 0;
      const visLeft = Math.max(br.left, 0);
      const visRight = vw > 0 ? Math.min(br.right, vw) : br.right;
      if (ar.width <= 0 || ar.bottom <= br.top + 1 || ar.top >= br.bottom - 1
          || ar.right <= visLeft + 1 || ar.left >= visRight - 1) {
        W.card.classList.add('is-clipped-out');
        return;
      }
      const s = zoomScale();
      const wa = screenToStageWorld(ar);
      const st = W.card.style;
      st.left = Math.round(wa.left * 100) / 100 + 'px';
      st.top = Math.round(wa.top * 100) / 100 + 'px';
      st.width = Math.round(wa.width * 100) / 100 + 'px';
      const cardH = Math.round(W.card.offsetHeight);
      let anchorResized = false;
      if (cardH > 0) {
        const curH = parseFloat(W.inlineAnchor.style.height) || 0;
        if (Math.abs(curH - cardH) >= 1) { W.inlineAnchor.style.height = cardH + 'px'; anchorResized = true; }
      }
      const clipTop = Math.max(0, Math.ceil((br.top - ar.top) / s));
      const clipBottom = Math.max(0, Math.ceil((ar.bottom - br.bottom) / s));
      const clipLeft = Math.max(0, Math.ceil((visLeft - ar.left) / s));
      const clipRight = Math.max(0, Math.ceil((ar.right - visRight) / s));
      st.clipPath = (clipTop || clipBottom || clipLeft || clipRight)
        ? `inset(${clipTop}px ${clipRight}px ${clipBottom}px ${clipLeft}px)` : '';
      W.card.classList.remove('is-clipped-out');
      if (anchorResized) scheduleStageInlineSync();
    }
    let stageInlineRaf = 0;
    function syncAllStageInline(exceptW) {
      for (const x of cards.values()) {
        if (x !== exceptW && x.stageInline && !x.staged && !x.expanded) syncStageInline(x);
      }
    }
    function scheduleStageInlineSync() {
      if (stageInlineRaf) return;
      stageInlineRaf = requestAnimationFrame(() => {
        stageInlineRaf = 0;
        syncAllStageInline(null);
      });
    }
    function stopStageInline(W) {
      if (!W) return;
      if (W.inlineSync) {
        if (W.inlineScrollBox) W.inlineScrollBox.removeEventListener('scroll', W.inlineSync);
        root.removeEventListener('resize', W.inlineSync);
        root.removeEventListener('lyra:zoom-change', W.inlineSync);
        W.inlineSync = null;
        W.inlineScrollBox = null;
      }
      if (W.inlineRO) { W.inlineRO.disconnect(); W.inlineRO = null; }
      if (W.card) {
        W.card.classList.remove('is-clipped-out');
        W.card.style.clipPath = '';
      }
    }
    function startStageInline(W) {
      stopStageInline(W);
      if (!W || !W.stageInline || !W.inlineAnchor) return;
      const box = W.inlineAnchor.closest('#messages, .ext-thread-scroll');
      const sync = () => syncStageInline(W);
      W.inlineSync = sync;
      W.inlineScrollBox = box;
      if (box) box.addEventListener('scroll', sync, { passive: true });
      root.addEventListener('resize', sync);
      root.addEventListener('lyra:zoom-change', sync);
      if (typeof ResizeObserver === 'function') {
        W.inlineRO = new ResizeObserver(sync);
        W.inlineRO.observe(W.inlineAnchor);
        if (W.card) W.inlineRO.observe(W.card);
      }
      sync();
    }
    function isFocusableVisible(el) {
      if (!el || !el.isConnected || el.disabled || typeof el.focus !== 'function') return false;
      if (typeof el.closest === 'function' && el.closest('[hidden], [inert], [aria-hidden="true"]')) return false;
      if (typeof el.getClientRects === 'function' && !el.getClientRects().length) return false;
      if (typeof root.getComputedStyle === 'function') {
        const cs = root.getComputedStyle(el);
        if (cs && (cs.display === 'none' || cs.visibility === 'hidden')) return false;
      }
      return true;
    }
    function focusLandedOutside(W) {
      const a = document.activeElement;
      return !!(a && a !== document.body && a !== document.documentElement && (!W.card || !W.card.contains(a)));
    }
    function tryFocusOutside(W, target, allowTabindex) {
      if (!isFocusableVisible(target)) return false;
      if (allowTabindex && !target.hasAttribute('tabindex')) target.setAttribute('tabindex', '-1');
      try { target.focus({ preventScroll: true }); } catch (_e) { return false; }
      return focusLandedOutside(W);
    }
    // Task #440: a closing widget never hands focus to the Atrium or the top bar, so no tile is left highlighted.
    function inAtrium(node) {
      return !!(node && typeof node.closest === 'function' && node.closest('#atrium-bar, .atrium-bar, .atrium-pop'));
    }
    // Focus rests on the chat (or the page) with no ring, as a click on empty space would leave it.
    function focusNeutral(W) {
      for (const t of [host.messagesBox(), document.getElementById('main')]) {
        if (!isFocusableVisible(t)) continue;
        t.setAttribute('data-lw-neutral-focus', '');
        if (tryFocusOutside(W, t, true)) {
          t.addEventListener('blur', () => t.removeAttribute('data-lw-neutral-focus'), { once: true });
          return true;
        }
        t.removeAttribute('data-lw-neutral-focus');
      }
      return false;
    }
    function rescueFocusFrom(W, explicitTarget, force) {
      if (!W || (!force && (!W.card || !W.card.contains(document.activeElement)))) return;
      if (!inAtrium(explicitTarget) && tryFocusOutside(W, explicitTarget, false)) return;
      const restoreBtn = W.placeholder && W.placeholder.isConnected ? W.placeholder.querySelector('button') : null;
      if (tryFocusOutside(W, restoreBtn, false)) return;
      focusNeutral(W);
    }
    function closeChooser() {
      if (chooserDlg && chooserDlg.open) {
        try { chooserDlg.close(); } catch (_e) { /* ignored */ }
      }
      if (chooserDlg) { chooserDlg.remove(); chooserDlg = null; }
    }
    function openCloseChooser(opts) {
      cancelDeferredFocusRestore();
      closeChooser();
      const o = opts || {};
      const back = o.triggerEl || document.activeElement;
      const list = stagedCards().sort((a, b) => (a.lastFocusedAt || 0) - (b.lastFocusedAt || 0));
      let freed = false;
      const dlg = el('dialog', { class: 'lw-dlg lw-chooser-dlg', 'aria-labelledby': 'lw-chooser-title' });
      const closeX = el('button', { type: 'button', class: 'lw-dlg-x ctl-face is-icon', 'aria-label': 'Close', onclick: () => dlg.close() }, ico('close'));
      const ul = el('ul', { class: 'lw-chooser-list', 'aria-label': 'Open Atrium widgets' });
      for (const item of list) {
        const snap = runtimeSnapshot(item);
        const mid = item.mid;
        const rKey = item.key;
        const row = el('li', { class: 'lw-chooser-row', 'data-chooser-mid': String(mid), 'data-chooser-key': rKey },
          el('div', { class: 'lw-chooser-meta' },
            el('span', { class: 'lw-chooser-title', text: snap.title || ('Widget #' + mid) }),
            snap.orgName ? el('span', { class: 'lw-chooser-chip', text: snap.orgName }) : null,
            el('span', { class: 'lw-chooser-chip', text: snap.minimized ? 'Minimized' : 'Visible' }),
            snap.audioPlaying ? el('span', { class: 'lw-chooser-chip is-audio', text: 'Playing' }) : null),
          el('button', { type: 'button', class: 'danger lw-chooser-close ctl-face', onclick: () => {
            freed = true;
            closeRuntime(rKey, { reason: 'chooser' });
            dlg.close();
            if (typeof o.onFreed === 'function') o.onFreed();
          } }, 'Close'));
        ul.append(row);
      }
      const sub = o.targetTitle
        ? `At most ${persistentCap()} widgets can stay open. Close one to open "${o.targetTitle}".`
        : `At most ${persistentCap()} widgets can stay open. Close one to continue.`;
      const body = el('div', { class: 'lw-dlg-body' }, ul);
      const cancelBtn = el('button', { type: 'button', class: 'quiet ctl-face', text: 'Cancel', onclick: () => dlg.close() });
      const foot = el('div', { class: 'lw-dlg-foot' }, cancelBtn);
      dlg.append(el('div', { class: 'lw-dlg-head' },
        el('div', { class: 'lw-dlg-titles' },
          el('h2', { class: 'lw-dlg-title', id: 'lw-chooser-title', text: 'Choose a widget to close' }),
          el('p', { class: 'lw-dlg-sub', text: sub })),
        closeX), body, foot);
      dlg.addEventListener('close', () => {
        if (chooserDlg === dlg) chooserDlg = null;
        dlg.remove();
        if (!freed && typeof o.onCancel === 'function') o.onCancel();
        if (back && back.isConnected && typeof back.focus === 'function' && (!document.activeElement || document.activeElement === document.body)) {
          back.focus({ preventScroll: true });
        }
      });
      chooserDlg = dlg;
      document.body.append(dlg);
      if (typeof dlg.showModal === 'function') dlg.showModal();
      else dlg.open = true;
      const firstBtn = ul.querySelector('button') || cancelBtn;
      firstBtn.focus({ preventScroll: true });
    }
    function audioEligible(W) { return W.scope === 'local' && !W.remote && typeof host.loadAudio === 'function'; }
    function hasWidgetAudio(W) {
      return audioEligible(W) && !!(W.audioPresented || (W.m.widget && W.m.widget.has_audio)
        || (W.state && W.state.has_audio) || (typeof host.hasAudioHint === 'function' && host.hasAudioHint(W.mid)));
    }
    function loadAudio() {
      if (audioMod) return Promise.resolve(audioMod);
      if (typeof host.loadAudio !== 'function') return Promise.resolve(null);
      if (!audioLoadPromise) {
        audioLoadPromise = Promise.resolve(host.loadAudio()).then((mod) => {
          audioMod = mod || null;
          return audioMod;
        }, (err) => {
          audioLoadPromise = null;
          throw err;
        });
      }
      return audioLoadPromise;
    }
    async function purgeRevokedAudioCache(mid) {
      const id = posInt(Number(mid));
      if (!id) return;
      const acct0 = curAccountGen();
      try {
        let mod = audioMod;
        if (!mod && typeof host.loadAudio === 'function') mod = await loadAudio();
        if (curAccountGen() !== acct0) return;
        if (mod && typeof mod.purgeWidgetCache === 'function') await mod.purgeWidgetCache(id);
      } catch (_e) { /* best-effort revocation cleanup */ }
    }
    function isGuestAuthored(W) {
      if (!W || !W.m || !W.m.widget) return true;
      const w = W.m.widget, st = W.state, ev = W.authorEvent;
      let guest = !!w.is_guest_author, rev = Number(w.rev) || 0;
      if (st && 'is_guest_author' in st && !(Number(st.rev) < rev)) {
        guest = !!st.is_guest_author;
        rev = Number(st.rev) || 0;
      }
      if (ev && !(ev.rev < rev)) guest = !!ev.guest;
      return guest;
    }
    function filesEligible(W) {
      return !!(W && W.scope === 'local' && !W.remote && !isGuestAuthored(W));
    }
    function deleteFilesDbDirect(pid) {
      if (pid == null || pid === '' || typeof root.indexedDB === 'undefined') return;
      if (filesMod && typeof filesMod.onAuthPurge === 'function') { filesMod.onAuthPurge(pid); return; }
      try { root.indexedDB.deleteDatabase('lyra-files-v1-' + String(pid)); } catch (_e) { /* ignore */ }
    }
    function loadFiles() {
      if (filesMod) return Promise.resolve(filesMod);
      if (!filesLoadPromise) {
        const loader = root.LyraLazy && typeof root.LyraLazy.load === 'function'
          ? root.LyraLazy.load('widget-files')
          : Promise.resolve();
        filesLoadPromise = Promise.resolve(loader).then(() => {
          if (!root.LyraWidgetFiles || typeof root.LyraWidgetFiles.create !== 'function') return null;
          filesMod = filesMod || root.LyraWidgetFiles.create({
            widgetTitle: (W) => widgetDisplayName(W) || widgetAuthoredTitle(W),
            controllerName,
            openDialog: widgetDialog,
            answer,
            paint,
            viewerId: viewerIdNow,
            accountGen: curAccountGen,
            toast: (t) => host.toast && host.toast(t),
            announce,
            isConnected: isWidgetConnected,
            hdf5OpenCount: (W) => (hdf5Mod ? hdf5Mod.openCount(W) : 0),
            onStop: (W) => { if (hdf5Mod) hdf5Mod.terminateWidget(W); },
            onRevoke: (W) => { if (hdf5Mod) hdf5Mod.terminateWidget(W); },
          });
          return filesMod;
        }, (err) => {
          filesLoadPromise = null;
          throw err;
        });
      }
      return filesLoadPromise;
    }
    function loadHdf5() {
      if (hdf5Mod) return Promise.resolve(hdf5Mod);
      if (!hdf5LoadPromise) {
        const loader = root.LyraLazy && typeof root.LyraLazy.load === 'function'
          ? root.LyraLazy.load('widget-hdf5')
          : Promise.resolve();
        hdf5LoadPromise = Promise.resolve(loader).then(() => {
          if (!root.LyraWidgetHdf5 || typeof root.LyraWidgetHdf5.create !== 'function') return null;
          hdf5Mod = hdf5Mod || root.LyraWidgetHdf5.create({
            answer,
            paint,
            accountGen: curAccountGen,
            assetUrl: (rel) => (root.LyraLazy && typeof root.LyraLazy.assetUrl === 'function'
              ? root.LyraLazy.assetUrl(rel)
              : ('/static/' + rel)),
            resolveFileForHdf5: async (W, port, hid, path) => {
              const fm = await loadFiles();
              if (!fm || typeof fm.resolveFileForHdf5 !== 'function') {
                throw { code: 'read_failed', message: 'Local file bridge unavailable.' };
              }
              return fm.resolveFileForHdf5(W, port, hid, path);
            },
            markLocalRead: (W, port) => { if (filesMod) filesMod.markLocalRead(W, port); },
            openFileCount: (W) => (filesMod ? filesMod.openCount(W) : 0),
          });
          return hdf5Mod;
        }, (err) => {
          hdf5LoadPromise = null;
          throw err;
        });
      }
      return hdf5LoadPromise;
    }
    async function purgeRevokedFilesRemembered(mid) {
      const id = posInt(Number(mid)), pid = viewerIdNow();
      if (!id || pid == null || pid === '') return;
      const acct0 = curAccountGen();
      try {
        let mod = filesMod;
        if (!mod && typeof root.indexedDB !== 'undefined' && root.indexedDB.databases) {
          const dbs = await root.indexedDB.databases().catch(() => []);
          if (!Array.isArray(dbs) || !dbs.some((x) => x && x.name === 'lyra-files-v1-' + String(pid))) return;
          mod = await loadFiles();
        }
        if (curAccountGen() !== acct0) return;
        if (mod && typeof mod.purgeWidgetRemembered === 'function') await mod.purgeWidgetRemembered(id, pid);
      } catch (_e) { /* best-effort revocation cleanup */ }
    }
    const zoomScale = () => {
      const s = typeof host.viewportScale === 'function' ? Number(host.viewportScale()) : 1;
      return Number.isFinite(s) && s > 1 ? s : 1;
    };
    const isZoomed = () => zoomScale() > 1;
    let lastZoomScale = zoomScale();
    function clearPanCard(W, notifyFrame) {
      if (W && W.card) W.card.classList.remove('is-lw-panning');
      if (panW === W) panW = null;
      if (notifyFrame && W && W.port) {
        try { W.port.postMessage({ type: 'lw:pan-cancel' }); } catch (_e) { /* closed */ }
      }
    }
    function endCardPan(W, cancel, fromFrame = false) {
      const active = panW === W;
      clearPanCard(W, !fromFrame && !!cancel && active);
      if (active && typeof host.endExternalPan === 'function') host.endExternalPan(!!cancel);
    }
    root.addEventListener('lyra:zoom-change', () => {
      const nextScale = zoomScale(), next = nextScale > 1;
      if (!next && panW) endCardPan(panW, true);
      if (nextScale !== lastZoomScale) {
        lastZoomScale = nextScale;
        for (const W of cards.values()) {
          if (W.zoomed !== next || W.zoomScale !== nextScale) {
            W.zoomed = next;
            W.zoomScale = nextScale;
            if (W.port) W.port.postMessage({ type: 'lw:zoom-state', zoomed: next, zoomScale: nextScale });
          }
        }
      }
    });

    // Mount within one screen of the thread's scroller, unmount beyond three. The observers are rooted on that scroller
    // (Home #messages or a joined org's thread): a viewport root would count every clipped card as far away.
    const observers = new Map();
    function observersFor(rootEl) {
      let o = observers.get(rootEl);
      if (o) return o;
      o = {
        near: new IntersectionObserver((entries) => {
          for (const en of entries) {
            const W = en.target._lw;
            if (!W) continue;
            W.near = en.isIntersecting;
            if (en.isIntersecting) { touch(W); if (W.want && !W.frame && !W.failed) load(W); }
          }
        }, { root: rootEl, rootMargin: '100% 0px' }),
        far: new IntersectionObserver((entries) => {
          for (const en of entries) {
            const W = en.target._lw;
            if (W && !en.isIntersecting && W.frame && !W.expanded && !W.floating && !W.staged && !W.card.contains(document.activeElement)) unload(W);
          }
        }, { root: rootEl, rootMargin: '300% 0px' }),
        seen: new IntersectionObserver((entries) => {
          for (const en of entries) {
            const W = en.target._lw;
            if (!W) continue;
            W.visible = en.isIntersecting;
            if (W.visible) { touch(W); if (W.want && !W.frame && !W.failed) load(W); }
          }
        }, { root: rootEl, threshold: 0.15 }),
      };
      observers.set(rootEl, o);
      return o;
    }
    function anchorNodeOf(W) {
      if (!W) return null;
      if (W.stageInline) return W.inlineAnchor;
      if (W.phoneStagedFull && W.held) return W.held;
      return W.card;
    }
    function cardLiveConnected(W) {
      if (!W || !W.card) return false;
      if (W.staged) return !!W.card.isConnected;
      if (W.stageInline) return !!(W.inlineAnchor && W.inlineAnchor.isConnected && W.card.isConnected);
      if (W.phoneStagedFull) return !!(W.held && W.held.isConnected && W.card.isConnected);
      return !!W.card.isConnected;
    }
    function observe(W, tries) {
      if (cards.get(W.key) !== W || !W.card || W.staged) return;
      const target = anchorNodeOf(W);
      if (!target || !target.isConnected) {         // the row is still being built: try again next frame
        if ((tries || 0) < 120) requestAnimationFrame(() => observe(W, (tries || 0) + 1));
        return;
      }
      const o = W.obs = observersFor(target.closest('#messages, .ext-thread-scroll') || null);
      o.near.observe(target); o.far.observe(target); o.seen.observe(target);
      if (W.stageInline) startStageInline(W);
      watchThread(target.closest('#ext-thread-view, #messages'));
    }
    // R4: a card whose thread goes away (a chat switch, a joined thread closed or rebuilt) gives up its frame, its port and
    // any load or swap still out, at once. What it knew (local UI state, receipt, state, dismissals) stays on W for its next
    // mount. The thread containers persist, so one observer on each sees every row leave.
    const DIALOG_GRACE_MS = 1500;                   // Task #366: how long a detached card's dialogs wait for a remount
    const threadRoots = new Set();
    const detachWatch = new MutationObserver((records) => { if (records.some((r) => r.removedNodes.length)) retireDetached(); });
    function watchThread(box) {
      if (!box || threadRoots.has(box)) return;
      threadRoots.add(box);
      detachWatch.observe(box, { childList: true, subtree: true });
    }
    function retireDetached() {
      for (const W of cards.values()) {
        // Staged runtimes survive transcript rebuilds & chat switches; release only the detached placeholder anchor.
        if (W.staged) {
          if (W.placeholder && !W.placeholder.isConnected) {
            W.placeholder = null;
            if (W.card && W.floating) floatLabel(W, true);
          }
          continue;
        }
        const liveNode = anchorNodeOf(W);
        // The viewer lost the chat: no dialog outlives the card. A re-render removes the row before it mounts the new
        // card, which adopts the dialogs; so wait a moment and close only if nothing took them over.
        if (liveNode && !liveNode.isConnected && W.dialogs && !W.dialogExpiry) {
          W.dialogExpiry = setTimeout(() => {
            W.dialogExpiry = 0;
            const cur = anchorNodeOf(W);
            if (W.dialogs && (!cur || !cur.isConnected)) closeDialogs(W);
          }, DIALOG_GRACE_MS);
        }
        if (!liveNode || liveNode.isConnected || !(W.frame || W.loading || W.swapToken || W.stageInline || W.phoneStagedFull)) continue;
        if (W.expanded) collapseFull(W, false);
        if (W.floating) dock(W, false, false);
        if (W.stageInline) {
          stopStageInline(W);
          W.stageInline = false;
          if (W.card) { W.card.classList.remove('is-stage-inline', 'is-clipped-out'); W.card.remove(); }
          W.inlineAnchor = null;
          maybeRemoveStage();
        }
        teardownFrame(W);                            // closes the port and moves the generation on: late reads build nothing
        if (W.obs) { W.obs.near.unobserve(liveNode); W.obs.far.unobserve(liveNode); W.obs.seen.unobserve(liveNode); }
        if (W.card) W.card.dataset.state = 'unmounted';
      }
    }

    function touch(W) { mountedOrder = mountedOrder.filter((x) => x !== W); mountedOrder.push(W); }
    function cap() { return mountedCap(); }
    function stagedMountedCount(excludeW) {
      let n = 0;
      const exKey = excludeW ? excludeW.key : null;
      for (const [pk, tok] of pendingLaunches.entries()) {
        if (!isPendingLive(tok)) continue;
        if (exKey != null && pk === exKey) continue;
        const existing = cards.get(pk);
        if (existing && existing.staged && (existing.frame || existing.loading)) continue;
        n++;
      }
      for (const x of cards.values()) {
        if (x !== excludeW && x.staged && (x.frame || x.loading)) n++;
      }
      return n;
    }
    // Frames are capped. Staged runtimes count toward the total budget, but are NEVER silently evicted here.
    function others(W) { return mountedOrder.filter((x) => x !== W && (x.frame || x.loading) && !x.expanded && !x.floating && !x.staged); }
    function hasRoom(W) {
      if (W.staged) return true;
      const inlineBudget = cap() - stagedMountedCount(W);
      if (inlineBudget <= 0) return false;
      if (W.floating || W.expanded) return true;
      const o = others(W);
      return o.length < inlineBudget || o.some((x) => !inView(x)) || inView(W);
    }
    // visible: whether W is on screen (R3 #3191: settle() passes its own reading; the observer's may still say no).
    // R5 (#3216): where a card is now, against its thread's scroller. A load that completes before the observer has
    // reported a card back on screen never takes it for off-screen. W.visible stays the observer's own.
    function inView(W) {
      const target = anchorNodeOf(W);
      if (!target || !target.isConnected) return false;
      const box = target.closest('#messages, .ext-thread-scroll');
      const r = target.getBoundingClientRect(), b = box ? box.getBoundingClientRect() : { top: 0, bottom: innerHeight };
      return r.height > 0 && r.bottom > b.top && r.top < b.bottom;
    }
    // R6 (#3223): a card holding the keyboard, or just back inline (keepUntil), goes last within its group. An observer
    // batch that touches cards in DOM order can make the returning card the least recently seen; it is still never the
    // first to lose its frame (and a draft in it) while a visible peer could give one up.
    function isKept(x, now) { return !!((x.card && x.card.contains(document.activeElement)) || (x.keepUntil && x.keepUntil > now)); }
    function makeRoom(W, visible = inView(W)) {
      const o = others(W), reserved = stagedMountedCount(W), now = Date.now(), seen = new Map(o.map((x) => [x, inView(x)]));
      const order = (list) => list.filter((x) => !isKept(x, now)).concat(list.filter((x) => isKept(x, now)));
      const victims = order(o.filter((x) => !seen.get(x))).concat(visible || W.floating || W.expanded || W.staged ? order(o.filter((x) => seen.get(x))) : []);
      for (let over = o.length + reserved + 1 - cap(); over > 0 && victims.length; over--) unload(victims.shift());
    }
    function trimInlineToCap() {
      const idx = (x) => { const i = mountedOrder.indexOf(x); return i < 0 ? 1e9 : i; };
      const inlineCards = [];
      for (const x of cards.values()) {
        if ((x.frame || x.loading) && !x.expanded && !x.floating && !x.staged) inlineCards.push(x);
      }
      let over = inlineCards.length + stagedMountedCount(null) - cap();
      if (over <= 0) return;
      inlineCards.sort((a, b) => idx(a) - idx(b));
      const now = Date.now(), seen = new Map(inlineCards.map((x) => [x, inView(x)]));
      const order = (list) => list.filter((x) => !isKept(x, now)).concat(list.filter((x) => isKept(x, now)));
      const victims = order(inlineCards.filter((x) => !seen.get(x))).concat(order(inlineCards.filter((x) => seen.get(x))));
      for (; over > 0 && victims.length; over--) unload(victims.shift());
    }
    function layoutHeight() { return Math.max(innerHeight, document.documentElement.clientHeight || 0); }
    function heightCap() {
      if (isNarrowPhone()) return Math.max(180, Math.min(340, Math.round(layoutHeight() * 0.42)));
      return Math.min(640, Math.round(layoutHeight() * (host.isPhone() ? 0.6 : 0.7)));
    }

    // Retheme every mounted frame when the board's theme changes.
    const retheme = () => {
      theme = resolveTheme();
      for (const W of cards.values()) if (W.port) W.port.postMessage({ type: 'lw:theme', theme });
    };
    new MutationObserver(retheme).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'class'] });
    root.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', retheme);

    // Frames say hello and shell-ready on the window; the source must be a frame we made.
    root.addEventListener('message', (ev) => {
      const d = ev.data;
      if (ev.origin !== 'null' || !d || (d.type !== 'lw:shell' && d.type !== 'lw:hello')) return;
      for (const W of cards.values()) {
        if (W.shell && ev.source === W.shell.frame.contentWindow) {
          if (d.type === 'lw:shell') W.shell.ready = ev.source;
          return;
        }
        if (!W.frame || ev.source !== W.frame.contentWindow) continue;
        if (d.type === 'lw:shell' && W.html && !W.booted) {
          boot(W);
        } else if (d.type === 'lw:hello' && d.nonce === W.nonce && !W.port) {
          connect(W);
        }
        return;
      }
    });

    function key(scope, mid) { return scope + ':' + mid; }
    // A remote widget runs only with the viewer's approval for exactly this bundle: a new digest asks again.
    function trustKey(W) { return W.key + '|' + (W.env.viewerId == null ? '' : W.env.viewerId) + '|' + W.sha; }
    const SHA_RE = /^[0-9a-f]{64}$/;
    // The summary goes with W.sha: mount takes it from the message (or keeps a newer one), and every state read or
    // event that moves the revision brings its own. It never falls back to an older state's text.
    function liveSummary(W) { return W.summaryUnknown ? '' : W.summaryNow || ''; }
    const UNKNOWN_SUMMARY = 'The summary of this version could not be loaded.';
    function shownSummary(W) { return W.summaryUnknown ? UNKNOWN_SUMMARY : liveSummary(W); }
    // The author's text: the server appends the widget summary to the message body (the same rule as the bubble).
    function authorText(m) {
      const sum = m.widget.summary || '', body = m.body || '';
      return sum && body.endsWith(sum) ? body.slice(0, -sum.length).trim() : body;
    }
    // The newest revision seen (events, state reads, the message). A read older than that is superseded.
    function seenRev(W, rev) { if (typeof rev === 'number' && !(W.knownRev >= rev)) W.knownRev = rev; }
    // Older than what this card knows: an older revision, or at that revision another digest than one a 409 named
    // since (a 409 carries no revision, so W.shaAhead marks a digest newer than W.knownRev).
    function behind(W, rev, sha) { return W.knownRev > rev || (!!W.shaAhead && W.knownRev === rev && sha !== W.sha); }
    // A summary only ever moves forward by revision: a late read never brings back an older description.
    function noteSummary(W, text, rev, opts) {
      if (typeof text !== 'string' || !text) return;
      if (typeof rev === 'number') {
        if (W.summaryRev > rev) return;
        W.summaryRev = rev;
      }
      const wasUnknown = W.summaryUnknown;
      W.summaryUnknown = false;
      if (text === W.summaryNow && !wasUnknown) return;
      W.summaryNow = text;
      if (W.summary) W.summary.textContent = text;
      if (wasUnknown && W.card && W.card.dataset.state === 'trust' && !(opts && opts.skipTrustRender)) showTrust(W);
      else if (W.trustSum) W.trustSum.textContent = text;
      if (isPhoneCard(W)) syncPhoneCard(W);
      paintText(W);
    }
    function unknownSummary(W) {
      W.summaryUnknown = true;
      if (W.summary) W.summary.textContent = UNKNOWN_SUMMARY;
      if (isPhoneCard(W)) syncPhoneCard(W);
      paintText(W);
    }

    // ---- building a card ----
    function applyBotMeta(W, prev, w) {
      const msgBotSeq = Number.isSafeInteger(w.bot_event_seq) ? w.bot_event_seq : 0;
      if (!prev) {
        W.botRev = Number(w.rev) || 0;
        W.botEventSeq = msgBotSeq;
        W.botLifeSeq = 0;
        W.botSeqFloor = 0;
      } else {
        if (W.botRev === undefined) W.botRev = Number(w.rev) || 0;
        if (W.botSeqFloor === undefined) W.botSeqFloor = 0;
        if (W.botEventSeq === undefined) W.botEventSeq = 0;
        if (W.botLifeSeq === undefined) W.botLifeSeq = 0;
        if (msgBotSeq > botFloor(W)) {
          const prevBot = botOf(W);
          const prevKey = botKey(prevBot), prevRev = W.botRev || 0;
          const prevId = W.botId ?? (prevBot && prevBot.id != null ? prevBot.id : null);
          W.botEventSeq = msgBotSeq;
          W.botSeqFloor = 0;
          W.botRev = Math.max(W.botRev || 0, Number(w.rev) || 0);
          if ('bot' in w) {
            W.bot = w.bot && typeof w.bot === 'object' ? w.bot : null;
            if (!W.bot) W.botId = null;
            else if (W.bot.id != null) W.botId = W.bot.id;
          }
          if (botKey(botOf(W)) !== prevKey || (Number(w.rev) || 0) === prevRev
            || (prevId != null && (W.botId ?? null) != null && prevId !== W.botId)) {
            W.botLifeSeq = (W.botLifeSeq || 0) + 1;
          }
        }
      }
    }
    function mount(slot, m, env) {
      if (!slot || !slot.isConnected) return null;
      const scope = env && env.scope || 'local';
      const k = key(scope, m.id);
      const prev = cards.get(k);
      const w = m.widget;
      const canonicalConv = posInt(m.conversation_id) || posInt(env && env.convId) || (prev && prev.convId) || null;
      // Task #377 Stage 2 / #401 Part 2: single-instance invariant — never tear down an active staged runtime when its transcript remounts.
      if (prev && prev.staged && prev.scope === scope) {
        prev.m = m;
        if (canonicalConv) prev.convId = canonicalConv;
        applyBotMeta(prev, prev, w);
        if (!behind(prev, w.rev, w.bundle_sha256)) {
          prev.knownRev = Math.max(prev.knownRev || 0, w.rev);
          noteSummary(prev, w.summary, w.rev);
          syncMediaManifest(prev, w.media_ids, w.media, w.rev);
        }
        prev.placeholder = buildAtriumPlaceholder(prev);
        slot.replaceWith(prev.placeholder);
        watchThread(prev.placeholder.closest('#ext-thread-view, #messages'));
        if (prev.card && prev.floating) floatLabel(prev, true);
        noteMessageThreads(prev, m);
        if (w.mode === 'live' && (w.ended || isEnded(prev))) {
          closeRuntime(prev.key, { ended: true, reason: 'ended' });
          return null;
        }
        if ('custom_name' in w || 'display_name' in w || 'can_rename' in w) {
          prev.m = m;
          if (prev.state) {
            if ('custom_name' in w) prev.state.custom_name = w.custom_name;
            if ('display_name' in w) prev.state.display_name = w.display_name;
            if ('can_rename' in w) prev.state.can_rename = w.can_rename;
          }
          syncWidgetDisplayName(prev);
          syncQuickList(prev);
        }
        return prev.placeholder;
      }
      const dialogs = prev && prev.dialogs;
      if (prev) { prev.dialogs = null; teardown(prev, false); }
      const W = Object.assign(prev ? { local: prev.local, receipt: prev.receipt, state: prev.state, dismissed: prev.dismissed,
        contentH: prev.contentH, audioPresented: prev.audioPresented, bot: prev.bot, botId: prev.botId, botRev: prev.botRev, botSeq: prev.botSeq,
        botEventSeq: prev.botEventSeq, botLifeSeq: prev.botLifeSeq, botSeqFloor: prev.botSeqFloor, quietEvent: prev.quietEvent } : {}, {
        key: k, scope, mid: m.id, convId: canonicalConv, m, env: env || {}, remote: !!(env && env.remote), want: true,
        runtimeId: {
          org: (env && env.remote) ? scope : curOrgKey(),
          principal: (env && env.remote) ? (env.viewerId ?? null) : viewerIdNow(),
          sessionGen: curSessionGen(),
          mid: m.id,
        },
      });
      // A joined org's widget talks to its own org through that org's worker; a Home widget through the board.
      W.api = (method, path, body) => (W.env.api || host.api)(method, path, body);
      applyBotMeta(W, prev, w);
      if (prev && behind(prev, w.rev, w.bundle_sha256)) {
        for (const f of ['sha', 'shaAhead', 'knownRev', 'summaryRev', 'summaryNow', 'summaryUnknown',
          'mediaIds', 'mediaIdSet', 'mediaRev', 'mediaManifest', 'mediaRevokeSeq']) W[f] = prev[f];
      } else {
        W.sha = w.bundle_sha256;
        W.shaAhead = false;
        W.knownRev = W.summaryRev = w.rev;
        W.summaryNow = w.summary || '';
        W.summaryUnknown = false;
        syncMediaManifest(W, w.media_ids, w.media, w.rev);
      }
      W.commentThreads = Array.isArray(m.comment_threads) ? m.comment_threads.slice() : [];
      if (W.commentThreads.length) ensureCommentBridge();
      cards.set(k, W);
      if (dialogs) W.dialogs = dialogs;
      W.card = build(W);
      W.card._lw = W;
      if (!host.standalone && useStageInlineFallback(scope, W.remote)) {
        // Fallback when Element.prototype.moveBefore is unavailable: mount card inside #widget-stage from start.
        W.stageInline = true;
        W.inlineAnchor = el('div', { class: 'lw-inline-anchor', 'data-widget-anchor': String(W.mid) });
        W.inlineAnchor._lw = W;
        W.card.classList.add('is-stage-inline');
        ensureStage().append(W.card);
        slot.replaceWith(W.inlineAnchor);
        if (audioMod) audioMod.attachCard(W);
        if (dialogs) { if (dialogs.hist) dialogs.hist.restart(); if (dialogs.collab) dialogs.collab.reload(); if (dialogs.bot) dialogs.bot.reload(true); }
        observe(W, 0);
        return W.inlineAnchor;
      }
      slot.replaceWith(W.card);
      if (audioMod) audioMod.attachCard(W);
      // A remount (the thread re-rendered, e.g. after a scope change) keeps open dialogs; they read again for this card.
      if (dialogs) { if (dialogs.hist) dialogs.hist.restart(); if (dialogs.collab) dialogs.collab.reload(); if (dialogs.bot) dialogs.bot.reload(true); }
      observe(W, 0);
      return W.card;
    }

    function build(W) {
      const w = W.m.widget, live = w.mode === 'live';
      W.badge = el('span', { class: 'lw-badge' });
      W.priv = el('span', { class: 'lw-private', role: 'img', 'aria-label': 'Private to you',
        'data-tip': 'Part of this widget is sent only to you', hidden: true }, ico('lock', 12));
      W.title = el('span', { class: 'lw-title', text: widgetDisplayName(W) });
      const tool = (name, label, fn, cls) => el('button', { type: 'button', class: 'lw-tool ctl-face is-icon' + (cls ? ' ' + cls : ''), 'aria-label': label,
        'data-tip': label, onclick: fn }, ico(name));
      W.expandBtn = tool('expand', 'Open full view', () => (W.expanded ? collapseFull(W) : expand(W)));
      W.reloadBtn = tool('reload', 'Reload widget', () => reload(W), 'desk');
      W.collapseBtn = tool(collapsed.has(W.key) ? 'open' : 'collapse', collapsed.has(W.key) ? 'Expand widget' : 'Collapse widget',
        () => toggleCollapse(W), 'desk');
      W.moreBtn = tool('more', 'More', (ev) => {
        if (activeMenuW === W) { closeMenus(); return; }
        openMore(W, ev.currentTarget);
      });
      W.moreBtn.setAttribute('aria-haspopup', 'menu');
      W.moreBtn.setAttribute('aria-expanded', 'false');
      W.moreBtn.addEventListener('keydown', (ev) => {
        if (ev.key === 'ArrowDown' && !ev.altKey && !ev.ctrlKey && !ev.metaKey) {
          ev.preventDefault();
          if (activeMenuW !== W) openMore(W, W.moreBtn);
        }
      });
      W.closeBtn = tool('close', 'Close full view', () => closeFromFullView(W), 'close');
      W.closeBtn.hidden = true;
      // Task #356 / #392: Float (desktop picture-in-picture, phone top dock); macOS traffic lights on desktop float/full view.
      W.minBtn = tool('minimize', 'Minimize widget', () => {
        if (W.minBtn.getAttribute('aria-disabled') === 'true') return;
        if (W.expanded) minimizeFromFullView(W);
        else if (W.staged) minimizeRuntime(W);
      }, 'min');
      W.minBtn.hidden = true;
      W.floatBtn = tool('float', 'Float widget', () => {
        const hasAnchor = !!(W.placeholder && W.placeholder.isConnected);
        if (W.staged && W.expanded) {
          if (host.isPhone()) { collapseFull(W); return; }
          if (hasAnchor) { collapseFull(W, false); dock(W); }
          else closeRuntime(W.key);
        } else if (W.staged && W.floating && !hasAnchor) {
          closeRuntime(W.key);
        } else {
          toggleFloat(W);
        }
      }, 'float');
      W.floatBtn.setAttribute('aria-pressed', 'false');
      W.dockBtn = tool('collapse', 'Collapse dock', () => toggleDockMin(W), 'dockt');
      W.dockBtn.hidden = true;
      W.tl = el('div', { class: 'lw-tl', hidden: true });
      W.commentNum = el('span', { class: 'lw-comment-num tnum', text: '0' });
      W.commentDot = el('span', { class: 'lw-comment-dot', 'aria-hidden': 'true', hidden: true });
      W.commentBtn = el('button', {
        type: 'button', class: 'lw-tool lw-comment-btn ctl-face', hidden: true,
        'aria-label': 'Comments', 'data-tip': 'Comments',
        onclick: () => openWidgetCommentList(W, null, W.commentBtn, null),
      }, ico('comment', 14), W.commentNum, W.commentDot);
      W.listBtn = tool('list', 'Show in chat widgets', () => setQuickListed(W.mid, !W.m.widget.quick_listed, W), 'lw-list-btn');
      W.listBtn.hidden = true;
      W.tools = el('div', { class: 'lw-tools' }, W.commentBtn, W.listBtn, W.dockBtn, W.minBtn, W.expandBtn, W.floatBtn, W.reloadBtn, W.collapseBtn, W.moreBtn, W.closeBtn, W.tl);
      // Task #365: "by <name> · Guest" on a widget a Guest authored (text only; it follows swaps live).
      W.authorName = el('span', { class: 'lw-author-name' });
      W.author = el('span', { class: 'lw-author', hidden: true }, W.authorName, el('span', { class: 'lw-author-kind', text: ' · Guest' }));
      // Task #368 / #402: the widget's bot pill — robot glyph + compact label (full semantics in aria-label / tooltip).
      W.botIco = ico('bot', 12);
      W.botIco.classList.add('lw-bot-ico');
      W.botName = el('span', { class: 'lw-bot-name' });
      W.botBadge = el('span', { class: 'lw-bot', role: 'note', hidden: true }, W.botIco, W.botName);
      W.headIco = ico('widget');
      W.headIco.classList.add('lw-head-ico');
      W.head = el('div', { class: 'lw-head' }, W.headIco, W.title, W.author, W.badge, W.botBadge, W.priv, W.tools);
      W.head.addEventListener('pointerdown', (ev) => startDrag(W, ev));
      W.head.addEventListener('dblclick', (ev) => onHeadDblClick(W, ev));
      W.head.addEventListener('dragstart', (ev) => { if (W.floating && !W.dockMode) ev.preventDefault(); });
      W.filesBar = el('div', { class: 'lw-files-bar', hidden: true, role: 'region', 'aria-label': 'Local file access' });
      W.body = el('div', { class: 'lw-body' });
      W.body.style.height = Math.min(heightHint(w.height_hint), heightCap()) + 'px';
      W.box = el('div', { class: 'lw-frame-box', tabindex: '-1', role: 'group',
        'aria-label': `${widgetDisplayName(W) || w.title}. Enter to use the widget, Escape to leave it.` });
      W.hint = el('span', { class: 'lw-hint', text: live ? 'Enter to play · Esc to leave' : 'Enter to use · Esc to leave' });
      W.box.append(W.body, W.hint);
      // Task #475: native phone inline card body (zero inline iframe on < 640px).
      W.phoneSum = el('div', { class: 'lw-phone-sum' });
      W.phoneMeta = el('div', { class: 'lw-phone-meta', hidden: true });
      W.phoneOpenLbl = el('span', { text: 'Open' });
      W.phoneOpen = el('button', { type: 'button', class: 'lw-phone-open ctl-face',
        onclick: (ev) => { ev.stopPropagation(); openPhoneCard(W, ev.currentTarget); } }, ico('expand', 14), W.phoneOpenLbl);
      W.phoneCard = el('div', { class: 'lw-phone-card', hidden: true },
        el('div', { class: 'lw-phone-copy' }, W.phoneSum, W.phoneMeta), W.phoneOpen);
      W.phoneCard.addEventListener('click', (ev) => {
        if (ev.target && ev.target.closest && ev.target.closest('button, a, input, select, textarea, .lw-menu')) return;
        if (!isPhoneCard(W) || W.phoneOpen.hidden) return;
        openPhoneCard(W, W.phoneOpen);
      });
      // Task #373: host-owned audio strip sits directly below the sandboxed widget frame.
      W.audioHost = el('div', { class: 'lw-audio-host', hidden: true });
      W.text = el('div', { class: 'lw-text', hidden: true });
      // Task #366: who last edited the state (text only, never markup), so a collaborator cannot pass as the controller.
      W.strip = live ? el('div', { class: 'lw-strip', role: 'status', hidden: true }) : null;
      W.statusLive = live ? el('span', { class: 'sr-only lw-status-live', role: 'status', 'aria-live': 'polite', 'aria-atomic': 'true' }) : null;
      W.summary = el('div', { class: 'lw-summary', hidden: true });
      W.grip = el('div', { class: 'lw-grip', 'aria-hidden': 'true' });
      W.grip.addEventListener('pointerdown', (ev) => startResize(W, ev));
      W.grip.addEventListener('dragstart', (ev) => ev.preventDefault());
      const card = el('div', { class: 'lw-card' + (live ? ' is-live' : ''), 'data-widget-mid': W.mid, 'data-lw-scope': W.scope, tabindex: '-1' },
        W.head, W.filesBar, W.summary, W.phoneCard, W.box, W.audioHost, W.text, W.strip, W.statusLive, W.grip);
      // Ending the opening glide moves the card, so a press on a button waits for its click: ended at once, the button
      // slips from under the pointer and the click is lost (Task #447).
      card.addEventListener('click', () => { if (W.floatAnimKind === 'enter') finishFloatAnim(W); }, true);
      card.addEventListener('pointerdown', (ev) => {
        if (W.floatAnimKind === 'enter' && !(ev.target.closest && ev.target.closest('button'))) finishFloatAnim(W);
        if (isDesktopWindowCard(W) && !headTapAt) {
          const prevFocused = prevFocusedForEvent(ev);
          const wasAlreadyFocused = prevFocused === W && (!!W.frameFocused || !!(W.card && W.card.contains(document.activeElement)));
          activateWidgetWindow(W, { fromPointer: true });
          if (W.expanded && !wasAlreadyFocused
              && !(ev.target && ev.target.closest?.(HEAD_INTERACTIVE_SEL))
              && !document.body.classList.contains('is-viewport-pan-ready')
              && !document.body.classList.contains('is-viewport-panning')) {
            focusCardSurface(W, { noZoomPan: true, force: true });
          }
        }
      }, true);
      card.addEventListener('focusin', (ev) => {
        if (suppressingFocusClear) return;
        if (ev.target !== W.frame && W.frameFocused) W.frameFocused = false;
        if (isDesktopWindowCard(W) && !headTapHeld()) activateWidgetWindow(W, { fromPointer: true });
      }, true);
      card.addEventListener('keydown', (ev) => onKey(W, ev));
      W.box.addEventListener('keydown', (ev) => {
        if ((ev.key === 'Enter' || ev.key === ' ') && ev.target === W.box) {
          ev.preventDefault();
          if (isInlinePreview(W)) return;
          enterFrame(W);
        }
      });
      W.card = card;
      card.dataset.state = collapsed.has(W.key) ? 'collapsed' : 'waiting';
      paint(W);
      return card;
    }

    function paint(W, opts) {
      const w = W.m.widget, st = W.state, live = w.mode === 'live';
      const ended = st ? st.ended : w.ended;
      const offline = live && !ended && (!isWidgetConnected(W) || !!W.reconnecting);
      let cls = 'lw-badge', label = 'Static';
      if (W.failed) { cls += ' bad'; label = 'Error'; }
      else if (live && ended) { cls += ' ended'; label = 'Ended'; }
      else if (offline) { cls += ' warn'; label = 'Reconnecting'; }
      else if (live) { cls += ' live'; label = 'Live'; }
      const isLiveDot = host.isPhone() && (!!W.floating || !!W.expanded) && cls === 'lw-badge live';
      const badgeCls = isLiveDot ? cls + ' is-dot' : cls;
      const badgeTxt = isLiveDot ? '' : label;
      if (W.badge.className !== badgeCls) W.badge.className = badgeCls;
      if (W.badge.textContent !== badgeTxt) W.badge.textContent = badgeTxt;
      W.title.textContent = (st && st.title) || w.title;
      paintAuthor(W);
      paintEdited(W);
      paintBot(W, ended);
      const mine = st ? st.private != null : !!w.has_private;
      W.priv.hidden = !mine || !!ended;
      syncCommentChrome(W);
      syncWidgetDisplayName(W);
      const isCollapsed = collapsed.has(W.key);
      W.card.classList.toggle('is-collapsed', isCollapsed);
      W.box.hidden = isCollapsed;
      W.summary.hidden = !isCollapsed;
      W.summary.textContent = shownSummary(W);
      W.collapseBtn.replaceChildren(ico(isCollapsed ? 'open' : 'collapse'));
      W.collapseBtn.setAttribute('aria-label', isCollapsed ? 'Expand widget' : 'Collapse widget');
      W.collapseBtn.dataset.tip = isCollapsed ? 'Expand widget' : 'Collapse widget';
      floatLabel(W, (opts && typeof opts === 'object') ? opts : !!W.floating);                   // Task #356: 'Float widget' on a desktop, 'Dock at the top' on a phone
      syncInlinePreview(W);
      paintFilesBar(W);
      if (W.strip) paintStrip(W, offline, ended, mine);
    }

    // The newest of the message, the last state read and the last event decides who authored the current bundle. An
    // event names only the author's id: a different id waits for the state read that follows it to bring the name.
    function paintAuthor(W) {
      const w = W.m.widget, st = W.state, ev = W.authorEvent;
      let guest = !!w.is_guest_author, who = w.author || null, rev = Number(w.rev) || 0;
      if (st && 'is_guest_author' in st && !(Number(st.rev) < rev)) { guest = !!st.is_guest_author; who = st.author || null; rev = Number(st.rev) || 0; }
      if (ev && !(ev.rev < rev)) {
        if (!who || who.id !== ev.id) who = null;
        guest = ev.guest;
      }
      const name = who && (who.display_name || who.handle);
      const by = guest ? `by ${name || 'a guest'}` : '';
      W.author.hidden = !guest;
      if (W.authorName.textContent !== by) W.authorName.textContent = by;
      if (guest) W.author.dataset.tip = by + ' · Guest'; else delete W.author.dataset.tip;
    }

    // ---- Task #368: the widget's bot (ephemeral lywb_ token). Its lifecycle moves without a revision (issue, offline,
    // reconnect, expiry, revoke all keep the rev), so an event that names it always counts; a state read counts only if
    // it is newer, or no bot event arrived while it was out. ----
    function botOf(W) { return W.bot === undefined ? ((W.state && W.state.bot) || W.m.widget.bot || null) : W.bot; }
    function botKey(b) {
      return b && typeof b === 'object' && typeof b.status === 'string' ? b.status + '\0' + (b.label || '') : '';
    }
    function botFloor(W) { return Math.max(W.botEventSeq || 0, W.botSeqFloor || 0); }
    function noteBotEvent(W, d) {
      const evRev = Number(d.rev) || 0, hasSeq = Number.isSafeInteger(d.bot_event_seq);
      const curRev = W.botRev || 0, curSeq = W.botEventSeq || 0, floor = botFloor(W);
      if (evRev < curRev) return false;                                         // older revision replay
      if (hasSeq && d.bot_event_seq < floor) return false;                      // older event sequence or revoked floor
      if (evRev === curRev && hasSeq && d.bot_event_seq === curSeq && W.bot !== undefined) return false;  // exact duplicate
      const bot = d.bot;
      W.bot = bot && typeof bot === 'object' && typeof bot.status === 'string' ? bot : null;
      if (!W.bot) W.botId = null;
      W.botRev = evRev;
      if (hasSeq && d.bot_event_seq > curSeq) W.botEventSeq = d.bot_event_seq;
      if (hasSeq && d.bot_event_seq >= (W.botSeqFloor || 0)) W.botSeqFloor = 0;
      W.botSeq = (W.botSeq || 0) + 1;
      return true;
    }
    function noteBotState(W, st, seqAtRead) {
      if (!st) return st;
      const stRev = Number(st.rev) || 0, hasSeq = Number.isSafeInteger(st.bot_event_seq), stSeq = hasSeq ? st.bot_event_seq : -1;
      const curRev = W.botRev || 0, floor = botFloor(W);
      const stale = (hasSeq && stSeq < floor) || stRev < curRev
        || (W.bot !== undefined && (W.botSeq || 0) !== seqAtRead && !(stRev > curRev) && !(hasSeq && stSeq > floor));
      if (!stale) {
        const beforeBot = botOf(W);
        const beforeKey = botKey(beforeBot), beforeSeq = W.botEventSeq || 0;
        const beforeId = W.botId ?? (beforeBot && beforeBot.id != null ? beforeBot.id : null);
        if ('bot' in st) {
          W.bot = st.bot && typeof st.bot === 'object' ? st.bot : null;
          if (!W.bot) W.botId = null;
          else if (W.bot.id != null) W.botId = W.bot.id;
        }
        W.botRev = Math.max(curRev, stRev);
        if (hasSeq && stSeq > (W.botEventSeq || 0)) W.botEventSeq = stSeq;
        if (hasSeq && stSeq >= (W.botSeqFloor || 0)) W.botSeqFloor = 0;
        if (W.quietEvent && (stRev > W.quietEvent.rev || (hasSeq && stSeq > W.quietEvent.seq))) W.quietEvent = null;
        const afterId = W.botId ?? null;
        const botChanged = botKey(botOf(W)) !== beforeKey
          || (stRev === curRev && hasSeq && stSeq > beforeSeq)
          || (beforeId != null && afterId != null && beforeId !== afterId);
        if (botChanged) {
          W.botLifeSeq = (W.botLifeSeq || 0) + 1;
          if (W.dialogs && W.dialogs.bot && W.dialogs.bot.dlg.open) W.dialogs.bot.reload(true);
        }
        return st;
      }
      const merged = Object.assign({}, st, { bot: botOf(W), bot_event_seq: W.botEventSeq || 0 });
      const prev = W.state;
      const prevSeq = prev && Number.isSafeInteger(prev.bot_event_seq) ? prev.bot_event_seq : -1;
      const prevRev = prev ? (Number(prev.rev) || 0) : -1;
      if (prev && (prevSeq > stSeq || prevRev > stRev || (W.botSeq || 0) !== seqAtRead)) {
        for (const f of ['quiet_actions', 'allow_collab_with_bot', 'quiet_action_count']) {
          if (f in prev) merged[f] = prev[f];
        }
      }
      const qe = W.quietEvent;
      if (qe && (qe.rev > stRev || qe.seq > stSeq || (W.botSeq || 0) !== seqAtRead)) {
        for (const f of ['quiet_actions', 'allow_collab_with_bot', 'quiet_action_count']) {
          if (f in qe) merged[f] = qe[f];
        }
      }
      return merged;
    }
    function botLabel(W, fallback) {
      const b = botOf(W);
      return (b && typeof b.label === 'string' && b.label) || fallback || 'Widget Bot';
    }
    const BOT_STATUS_TEXT = { active: '', offline: ' · offline', expired: ' · expired' };
    function paintBot(W, ended) {
      if (!W.botBadge) return;
      const b = botOf(W);
      const show = !!b && !ended && b.status in BOT_STATUS_TEXT;
      const label = show ? botLabel(W) : '';
      const text = show ? `${label}${BOT_STATUS_TEXT[b.status]}` : '';
      W.botBadge.hidden = !show;
      if (W.botName.textContent !== text) W.botName.textContent = text;
      W.botBadge.className = 'lw-bot' + (show && b.status !== 'active' ? ' is-' + b.status : '');
      if (show) {
        W.botBadge.setAttribute('aria-label', `${label} (bot${BOT_STATUS_TEXT[b.status]})`);
        W.botBadge.dataset.tip = b.status === 'active' ? `${label} is this widget's bot`
          : b.status === 'offline' ? `${label} (this widget's bot) is offline` : `${label} (this widget's bot) has expired`;
      } else {
        W.botBadge.removeAttribute('aria-label');
        delete W.botBadge.dataset.tip;
      }
    }

    function editedInfoOf(W) {
      const st = W.state, ev = W.editEvent;
      let by = st && 'last_edited_by' in st ? st.last_edited_by : null, at = st ? st.last_edited_at : null;
      const stRev = st ? Number(st.rev) || 0 : -1;
      if (ev && !(ev.rev < stRev)) { by = ev.by; at = ev.at; }
      const isBot = !!by && by.kind === 'bot';
      const name = by && (isBot ? (by.label || by.display_name || 'Widget Bot') : (by.display_name || by.handle));
      const text = !name ? '' : isBot ? `Updated by ${name} (bot)` : 'Edited by ' + name;
      return { text, at };
    }
    function quietCountOf(W) {
      const st = W.state, qe = W.quietEvent;
      const qOn = st && typeof st.quiet_actions === 'boolean' ? st.quiet_actions
        : qe && typeof qe.quiet_actions === 'boolean' ? qe.quiet_actions : !!W.m.widget.quiet_actions;
      const qCount = st && Number.isSafeInteger(st.quiet_action_count) ? st.quiet_action_count
        : qe && Number.isSafeInteger(qe.quiet_action_count) ? qe.quiet_action_count
        : Number.isSafeInteger(W.m.widget.quiet_action_count) ? W.m.widget.quiet_action_count : null;
      return qOn && qCount != null ? qCount : null;
    }

    // The newer of the last state read and the last event names the last editor (an event may name only a masked "Member").
    // Task #440: cards no longer show an "Edited by" line. Details and History still name the editor, and an open
    // History reads page 1 again when the editor's projection changes (a Guest's scope moved).
    function paintEdited(W) {
      const { text } = editedInfoOf(W);
      const prev = W.editedText;
      W.editedText = text || '';
      if (prev !== undefined && prev !== W.editedText && W.dialogs && W.dialogs.hist && W.card && W.card.isConnected) W.dialogs.hist.restart();
    }

    function controllerName(W) {
      const c = (W.state && W.state.controller) || W.m.widget.controller;
      return c ? (c.display_name || c.handle || 'the controller') : 'the controller';
    }

    function syncStripPlacement(W) {
      if (!W || !W.card || !W.strip) return;
      const s = W.strip;
      const isInline = !W.expanded && !W.floating && !collapsed.has(W.key) && !W.card.classList.contains('is-collapsed');
      if (s.hidden || !isInline) {
        W.card.classList.remove('is-strip-flow');
        W.card.style.removeProperty('--lw-strip-top');
        return;
      }
      const headH = (W.head ? W.head.offsetHeight : 0) + (W.filesBar && !W.filesBar.hidden ? W.filesBar.offsetHeight : 0);
      W.card.style.setProperty('--lw-strip-top', headH + 'px');
      const bodyVisible = !!(W.box && !W.box.hidden && W.body && !W.body.hidden && !W.body.classList.contains('is-msg'));
      const targetBodyH = W.body && W.body.style.height ? parseFloat(W.body.style.height) : NaN;
      const measBodyH = bodyVisible ? W.body.offsetHeight : 0;
      const bodyH = bodyVisible
        ? (Number.isFinite(targetBodyH) && targetBodyH > 0 ? Math.min(measBodyH || targetBodyH, targetBodyH) : measBodyH)
        : 0;
      const hasShowAll = !!(W.more && W.more.isConnected && !W.more.hidden && W.showAllBtn && W.showAllBtn.getClientRects().length);
      const stripH = s.offsetHeight;
      const minNeed = hasShowAll ? (stripH + Math.max(56, (W.showAllBtn.offsetHeight || 34) + 16)) : (stripH + 8);
      W.card.classList.toggle('is-strip-flow', !bodyVisible || bodyH < minNeed);
    }

    function paintStrip(W, offline, ended) {
      const s = W.strip, who = controllerName(W), r = W.receipt;
      const prevH = s.hidden ? 0 : s.offsetHeight;
      let cls = 'lw-strip', parts = [], liveMsg = '';
      if (!ended && offline) {
        cls = 'lw-strip warn';
        parts = [ico('warn', 13), el('span', { text: `Offline · actions to ${who} are paused until Lyra reconnects` })];
      } else if (!ended && r && r.status === 'pending' && W.slow) {
        cls = 'lw-strip warn';
        const to = r.waiting_for_bot ? `${r.bot_label || botLabel(W)} (bot)` : who;
        parts = [ico('clock', 13), el('span', { text: `Delivered to ${to}, no answer yet` }),
          el('button', { type: 'button', class: 'lw-act r ctl-face', onclick: () => withdraw(W) }, 'Withdraw')];
      } else if (!ended && r && r.status === 'rejected' && W.dismissed !== r.id) {
        cls = 'lw-strip error';
        parts = [ico('err', 13), el('span', { text: `${who} didn't apply it${r.reason ? ': ' + r.reason : '.'}` }),
          el('button', { type: 'button', class: 'lw-act r ctl-face', onclick: () => { W.dismissed = r.id; paint(W); } }, 'Dismiss')];
      } else if (!ended && W.problem) {
        cls = 'lw-strip error';
        parts = [ico('err', 13), el('span', { text: `${W.problem} · ${who}` }),
          el('button', { type: 'button', class: 'lw-act r ctl-face', onclick: () => { W.problem = null; paint(W); } }, 'Dismiss')];
      } else {
        if (W.sending) liveMsg = `Sent ${W.sending} to ${who}`;
        else if (r && r.status === 'pending') {
          const to = r.waiting_for_bot ? `${r.bot_label || botLabel(W)} (bot)` : who;
          liveMsg = `Sent ${r.action} to ${to}`;
        } else if (r && r.status === 'applied' && W.fresh) {
          liveMsg = `Your ${r.action} was applied${r.applied_rev ? ', rev ' + r.applied_rev : ''}`;
        }
      }
      s.className = cls;
      if (parts.length) {
        s.hidden = false;
        s.replaceChildren(...parts);
        W.lastLiveStatus = '';
        if (W.statusLive) W.statusLive.textContent = '';
      } else {
        s.hidden = true;
        s.replaceChildren();
        if (W.statusLive && liveMsg !== (W.lastLiveStatus || '')) {
          W.lastLiveStatus = liveMsg;
          W.statusLive.textContent = liveMsg;
        }
      }
      syncStripPlacement(W);
      const nextH = s.hidden ? 0 : s.offsetHeight;
      if ((W.expanded || W.floating) && nextH !== prevH) fit(W);
    }
    function ago(at) {
      const s = Math.max(0, Math.round(Date.now() / 1000 - at));
      return 'Updated ' + (s < 60 ? s + ' s' : s < 3600 ? Math.round(s / 60) + ' min' : Math.round(s / 3600) + ' h') + ' ago';
    }
    setInterval(() => {
      for (const n of document.querySelectorAll('.lw-ago[data-at]')) n.textContent = ago(Number(n.dataset.at));
    }, 15000);

    // Task #475: native phone cards never fetch HTML bundles or mount inline iframes, but home-org
    // cards read lightweight JSON state so More menu items (Collaborators, Widget Bot, History) and
    // live summaries / pending action strips stay current before opening Full View.
    async function syncPhoneCardState(W) {
      if (!W || W.state || W.phoneStateLoading || W.remote || W.env.supported === false || collapsed.has(W.key)) return;
      if (!isInlineCard(W) || !isNarrowPhone() || !cardLiveConnected(W)) return;
      W.phoneStateLoading = true;
      const gen = W.gen || 0;
      const botSeq0 = W.botSeq || 0;
      let st = null;
      try { st = await fetchState(W); } catch (_e) { st = null; }
      W.phoneStateLoading = false;
      if (!st || gen !== (W.gen || 0) || cards.get(W.key) !== W || !cardLiveConnected(W)) return;
      seenRev(W, st.rev);
      noteSummary(W, st.summary, st.rev);
      st = noteBotState(W, st, botSeq0);
      if (st.bundle_sha256 && st.bundle_sha256 !== W.sha) adopt(W, st.bundle_sha256);
      W.state = newest(W.state, st);
      W.updatedAt = st.updated_at;
      syncMediaManifest(W, st.media_ids, st.media, st.rev);
      mergeReceipt(W, st.my_action);
      armSlow(W);
      paint(W);
    }

    // ---- loading a frame ----
    // initialState: the state a launch has just read (Task #447), so the same answer is not asked for twice.
    async function load(W, { initialState = null } = {}) {
      if (W.loading || W.frame || collapsed.has(W.key)) return;
      if (isInlineCard(W) && isNarrowPhone()) { syncPhoneCardState(W); return; }
      if (W.remote && !trusted.has(trustKey(W))) { showTrust(W); return; }
      if (W.env.supported === false) { showFailure(W, `${W.env.orgName || 'This org'} runs an older Lyra without widgets.`, false); return; }
      if (!hasRoom(W)) return;                    // an overscan card waits until it is on screen
      W.loading = true;
      W.failed = false;
      W.failText = '';
      W.failRetry = false;
      W.card.dataset.state = 'loading';
      const gen = W.gen = (W.gen || 0) + 1;
      // Both reads are for one digest. If the state, a 409 or an event names another one meanwhile, this HTML is
      // never run: the load starts again for the newer digest (or asks again, for a joined org's widget).
      const reqSha = W.sha;
      const botSeq0 = W.botSeq || 0;
      const stateRead = initialState ? Promise.resolve(initialState) : fetchState(W);
      stateRead.catch(() => {});
      const shell = mountShell(W);
      let html = null, state = null, changed = null, failure = null;
      try { html = await bundle(W, reqSha); } catch (e) { if (e && e.changed) changed = e.changed; else failure = e; }
      try { state = await stateRead; } catch (e) { if (!failure && !changed) failure = e; }
      if (gen !== W.gen || cards.get(W.key) !== W) { dropShell(W, shell); return; }
      W.loading = false;
      // An event may have brought a newer state (or patched this one) while the bundle was read.
      if (initialState && W.state && W.state !== initialState && W.state.rev >= initialState.rev) state = W.state;
      if (state) { seenRev(W, state.rev); noteSummary(W, state.summary, state.rev); state = noteBotState(W, state, botSeq0); }
      const moved = state && state.bundle_sha256 && state.bundle_sha256 !== reqSha ? state.bundle_sha256 : null;
      const target = moved || changed || (W.sha !== reqSha ? W.sha : null);
      if (target || failure || !cardLiveConnected(W) || !hasRoom(W)) dropShell(W, shell);   // nothing will run in it
      if (target) {
        adopt(W, target, !moved);                 // without a moved state, a 409 named it (or an event already did)
        if (W.remote && !trusted.has(trustKey(W))) {
          // The approval names what will run: take the summary that goes with the new digest first.
          // Until a read for it answers, this digest's summary is unknown: the old version's text is not it, and a
          // remount while the read is out (which voids it) keeps saying so, with Retry.
          if (!state || state.bundle_sha256 !== W.sha) {
            unknownSummary(W);
            try {
              const now = await fetchState(W);
              if (gen === W.gen && cards.get(W.key) === W && now.bundle_sha256 === W.sha) {
                seenRev(W, now.rev);
                noteSummary(W, now.summary, now.rev);
              }
            } catch (_e) { /* it stays unknown (Retry) */ }
            if (gen !== W.gen || cards.get(W.key) !== W) return;
          }
          showTrust(W);
        } else if (spend(W)) load(W);
        else showFailure(W, "This widget didn't start.", true);
        return;
      }
      if (failure) {
        if (W.staged && isRevokedError(failure)) {
          closeRuntime(W.key, { purgeAudio: !W.remote, reason: 'revoked' });
          return;
        }
        showFailure(W, failure.integrity ? 'This widget failed its integrity check and was not run.'
          : errorCode(failure) === 'widget_bundle_unavailable' ? 'This widget is no longer available.' : "This widget didn't start.", !failure.integrity);
        return;
      }
      if (!cardLiveConnected(W)) {          // R4: the thread moved on while the bundle was read: build nothing
        if (W.card) W.card.dataset.state = 'unmounted';
        return;
      }
      if (!hasRoom(W)) {
        if (W.card) W.card.dataset.state = 'unmounted';
        return;
      }
      W.state = newest(W.state, state);
      if (W.staged && isEnded(W)) {
        dropShell(W, shell);
        closeRuntime(W.key, { ended: true, reason: 'ended' });
        return;
      }
      W.updatedAt = state.updated_at;
      syncMediaManifest(W, state.media_ids, state.media, state.rev);
      mergeReceipt(W, state.my_action);
      armSlow(W);
      paint(W);
      frame(W, html, reqSha, state);
    }

    // Bundles are content addressed: the read names the digest it expects (cacheable while it matches), and a
    // 409 bundle_changed says which digest is current now. Nothing runs unless its bytes hash to the digest.
    async function bundle(W, sha) {
      sha = sha || W.sha;
      if (bundles.has(sha)) return bundles.get(sha);
      const keep = keepsBundle(W), acct0 = curAccountGen(), sess0 = curSessionGen();
      const mine = () => curAccountGen() === acct0 && curSessionGen() === sess0;
      const kept = keep ? await keptBundle(sha) : null;
      if (kept != null) { if (mine()) bundles.set(sha, kept); return kept; }
      let res;
      try {
        res = await W.api('GET', `/api/v1/messages/${W.mid}/widget/bundle?sha256=${sha}`);
      } catch (e) {
        const cur = e && e.data && e.data.error === 'bundle_changed' ? String(e.data.current_sha256 || '') : '';
        if (SHA_RE.test(cur) && cur !== sha) throw { changed: cur };
        throw e;
      }
      if (!res || res.sha256 !== sha || typeof res.html !== 'string' || await sha256Hex(res.html) !== sha) {
        throw { integrity: true };
      }
      if (mine()) {                                // read for someone who has signed out since: kept nowhere
        bundles.set(sha, res.html);
        if (keep) keepBundle(sha, res.html);
      }
      return res.html;
    }

    // ---- Task #447: bundles kept across reloads ----
    // Only the Owner's browser keeps one, and only of this Lyra's own widgets: the server answers everyone else no-store,
    // and nothing of a joined org is stored here. The copy saves the download, never the permission check: load() still
    // needs a state read that names this digest, and the bytes are hashed again before they run.
    // One database per viewer. app.js drops every 'lyra-…-<viewer id>' at sign-out, also when this file never loaded.
    let bundleDb = null;                           // { pid, db, open: Promise<IDBDatabase | null> }
    function keepsBundle(W) { return W.scope === 'local' && !W.remote && !viewerIsGuest() && viewerIdNow() != null; }
    function closeBundleDb(slot) {
      if (!slot) return;
      if (bundleDb === slot) bundleDb = null;
      if (slot.db) { try { slot.db.close(); } catch (_e) { /* closed */ } slot.db = null; }
    }
    function openBundleDb() {
      const pid = viewerIdNow();
      if (pid == null || !root.indexedDB) return Promise.resolve(null);
      if (bundleDb && bundleDb.pid === pid) return bundleDb.open;
      closeBundleDb(bundleDb);
      const slot = bundleDb = { pid, db: null, open: null };
      slot.open = new Promise((resolve) => {
        const none = () => { closeBundleDb(slot); resolve(null); };
        let req;
        try { req = root.indexedDB.open(BUNDLE_DB + pid, 1); } catch (_e) { none(); return; }
        req.onupgradeneeded = () => { req.result.createObjectStore('html'); req.result.createObjectStore('used'); };
        req.onerror = none;
        req.onsuccess = () => {
          slot.db = req.result;
          if (bundleDb !== slot) { none(); return; }              // purged while it opened
          slot.db.onversionchange = slot.db.onclose = () => closeBundleDb(slot);   // a purge from another tab
          resolve(slot.db);
        };
      });
      return slot.open;
    }
    const idbDone = (req) => new Promise((resolve, reject) => { req.onsuccess = () => resolve(req.result); req.onerror = () => reject(req.error); });
    async function keptBundle(sha) {
      const read = async () => {
        const db = await openBundleDb();
        if (!db) return null;
        const html = await idbDone(db.transaction('html').objectStore('html').get(sha));
        if (html === undefined) return null;
        const good = typeof html === 'string' && await sha256Hex(html) === sha;
        const tx = db.transaction(['html', 'used'], 'readwrite'), used = tx.objectStore('used');
        if (good) used.get(sha).onsuccess = (ev) => { used.put({ at: Date.now(), bytes: (ev.target.result || {}).bytes || html.length }, sha); };
        else { tx.objectStore('html').delete(sha); used.delete(sha); }
        return good ? html : null;
      };
      // A store that is blocked, broken or slow never holds a widget back: it is read from the server instead.
      let timer;
      const late = new Promise((resolve) => { timer = setTimeout(resolve, BUNDLE_KEEP.waitMs, null); });
      try { return await Promise.race([read().catch(() => null), late]); } finally { clearTimeout(timer); }
    }
    async function keepBundle(sha, html) {
      try {
        const bytes = new TextEncoder().encode(html).length, db = await openBundleDb();
        if (!db || bytes > BUNDLE_KEEP.bytes) return;
        const tx = db.transaction(['html', 'used'], 'readwrite'), store = tx.objectStore('html'), used = tx.objectStore('used');
        store.put(html, sha);
        used.put({ at: Date.now(), bytes }, sha);
        const [keys, rows] = await Promise.all([idbDone(used.getAllKeys()), idbDone(used.getAll())]);
        const old = keys.map((k, i) => ({ k, at: rows[i].at, bytes: rows[i].bytes })).filter((x) => x.k !== sha).sort((a, b) => b.at - a.at);
        let count = 1, total = bytes;
        for (const x of old) {
          if (++count <= BUNDLE_KEEP.count && (total += x.bytes) <= BUNDLE_KEEP.bytes) continue;
          store.delete(x.k); used.delete(x.k);
        }
      } catch (_e) { /* full, private or gone: the next load reads it from the server */ }
    }
    function purgeBundles(pid) {
      bundles.clear();
      const who = pid != null && pid !== '' ? pid : (bundleDb && bundleDb.pid);
      closeBundleDb(bundleDb);
      if (who == null || !root.indexedDB) return;
      try { root.indexedDB.deleteDatabase(BUNDLE_DB + who); } catch (_e) { /* ignore */ }
    }

    // ahead: the digest came from a 409, which names no revision (it is newer than W.knownRev).
    function adopt(W, sha, ahead) {
      if (!SHA_RE.test(sha) || sha === W.sha) return false;
      W.sha = sha;
      W.shaAhead = !!ahead;
      return true;
    }

    // A 409 bundle_changed is followed at most twice per operation (a load, a swap); a frame that starts resets it.
    function spend(W) { return (W.follows = (W.follows || 0) + 1) <= 2; }
    function newest(a, b) { return !a ? b : !b ? a : (b.rev >= a.rev ? b : a); }
    function mergeReceipt(W, r) {
      // A settled receipt never goes back to pending, and an older action never replaces a newer one.
      const cur = W.receipt;
      if (!r || (cur && (r.id < cur.id || (r.id === cur.id && cur.status !== 'pending' && r.status === 'pending')))) return false;
      W.receipt = r;
      return true;
    }

    // The controller replaced a live widget's HTML. Home: stage the verified bundle and a state read for that digest
    // together while the old frame keeps running on its own state, then swap frames in place with the newest matching
    // state and the widget's saved UI state. A joined org's widget is unmounted and asks to run again: the viewer
    // approved the old bundle, not this one.
    async function swap(W, sha, ahead) {
      if (!adopt(W, sha, ahead)) return;
      if (audioMod) audioMod.onWidgetSwap(W.key);
      if (W.remote) {
        // Its callers note the summary that came with this digest first; a digest from a 409 comes without one.
        if (ahead) unknownSummary(W);
        if (W.staged) {
          const prevFocus = captureBoxFocus(W);
          teardownFrame(W);
          if (!collapsed.has(W.key)) showTrust(W, prevFocus);
          if (W.floating && !W.minimized) fit(W, true);
          return;
        }
        if (W.expanded) collapseFull(W);
        if (W.floating) dock(W, false);
        const prevFocus = captureBoxFocus(W);
        teardownFrame(W);
        if (!collapsed.has(W.key)) showTrust(W, prevFocus);
        return;
      }
      if (!W.frame || collapsed.has(W.key)) return;           // the next mount reads the new digest
      const token = W.swapToken = {}, gen = W.gen, botSeq0 = W.botSeq || 0;
      let html, st;
      try {
        [html, st] = await Promise.all([bundle(W, sha), fetchState(W)]);
      } catch (e) {
        if (W.swapToken !== token || W.gen !== gen) return;
        W.swapToken = null;
        if (e && e.changed && spend(W)) { swap(W, e.changed, true); return; }
        if (W.staged && isRevokedError(e)) { closeRuntime(W.key, { purgeAudio: !W.remote, reason: 'revoked' }); return; }
        showFailure(W, e && e.integrity ? 'This widget failed its integrity check and was not run.' : "This widget didn't start.", true);
        return;
      }
      if (W.swapToken !== token || W.gen !== gen || cards.get(W.key) !== W || !W.frame) return;
      if (!cardLiveConnected(W)) {                 // R3: the thread moved on: retire the old frame, build none
        teardownFrame(W);
        if (W.card) W.card.dataset.state = 'unmounted';
        return;
      }
      W.swapToken = null;
      if (st.bundle_sha256 && st.bundle_sha256 !== sha) {     // swapped again meanwhile: follow, within the budget
        if (spend(W)) swap(W, st.bundle_sha256);
        else showFailure(W, "This widget didn't start.", true);
        return;
      }
      st = noteBotState(W, st, botSeq0);
      W.state = newest(W.state, st);
      const boot = W.state && (!W.state.bundle_sha256 || W.state.bundle_sha256 === sha) ? W.state : st;
      seenRev(W, st.rev);
      noteSummary(W, st.summary, st.rev);
      syncMediaManifest(W, boot.media_ids, boot.media, boot.rev);
      mergeReceipt(W, st.my_action);
      const keepH = W.body.style.height;
      teardownFrame(W, true);
      W.body.style.height = keepH;
      frame(W, html, sha, boot);
    }

    function fetchState(W) {
      return W.api('GET', `/api/v1/messages/${W.mid}/widget`).then((st) => { W.readAt = Date.now(); noteRecords(W, st.records_rev); return st; });
    }

    // ---- Task #447: the shell ----
    // While the board and server are of different builds the plain address always answers; a digest from the old one would not.
    function shellUrl() {
      const url = host.assetUrl('widget-frame.html'), lazy = root.LyraLazy;
      return url.includes('?') || !lazy || typeof lazy.isSkewed !== 'function' || lazy.isSkewed() ? url : url + SHELL_QUERY;
    }
    // The empty shell loads beside the bundle read instead of after it. It holds nothing until frame() adopts it, and a
    // load that ends any other way drops it. It is W.shell, not W.frame, so nothing takes it for a running widget.
    function mountShell(W) {
      dropShell(W);
      const f = el('iframe', { class: 'lw-shell', sandbox: 'allow-scripts', referrerpolicy: 'no-referrer', loading: 'eager',
        'aria-hidden': 'true', tabindex: '-1', scrolling: isInlinePreview(W) ? 'no' : null });
      const shell = W.shell = { frame: f, ready: null };
      W.body.append(f);
      f.src = shellUrl();
      return shell;
    }
    function dropShell(W, only) {
      const shell = W.shell;
      if (!shell || (only && shell !== only)) return;
      W.shell = null;
      shell.frame.remove();
    }
    function boot(W) {
      W.booted = true;
      W.frame.contentWindow.postMessage({ type: 'lw:boot', html: W.html }, '*');
    }
    // One hidden shell, once, so that the first real one comes from the browser's cache (only a frame fills that cache).
    let shellWarm = false;
    function warmShell() {
      if (shellWarm) return;
      shellWarm = true;
      if (viewerIdNow() != null && !viewerIsGuest()) openBundleDb();
      const url = shellUrl();
      if (mountedOrder.length || !url.includes('?')) return;
      const f = el('iframe', { sandbox: 'allow-scripts', referrerpolicy: 'no-referrer', 'aria-hidden': 'true', tabindex: '-1',
        style: 'position:fixed;width:1px;height:1px;border:0;visibility:hidden;pointer-events:none' });
      f.onload = () => f.remove();
      f.src = url;                                 // first: an empty frame reports itself loaded as soon as it is added
      document.body.append(f);
    }
    let bootHead = null;                           // the kit and the bridge are the same for every widget
    let frameGen = 0;                              // counts every frame of every widget: no number comes twice in a page

    function frame(W, html, sha, state) {
      if (isInlineCard(W) && isNarrowPhone()) { dropShell(W); return; }
      W.frameSha = sha || W.sha;
      W.frameGen = ++frameGen;
      W.frameState = state || W.state;
      W.nonce = nonce();
      W.booted = false;
      W.port = null;
      bootHead = bootHead || '<!doctype html><html><head><meta charset="utf-8">' +
        `<meta http-equiv="Content-Security-Policy" content="${FRAME_CSP}">` +
        '<style>' + KIT_CSS + (host.standalone ? '@media(pointer:coarse){.lw-input{font-size:16px}}' : '') +
        '</style><script>(' + bridge.toString() + ')(';
      const offered = features(W);
      W.storageOffered = offered.storage;
      W.islandOffered = offered.island;
      W.watchOffered = offered.watch;
      W.knowsWhose = offered.agent;
      W.html = bootHead + JSON.stringify(W.nonce) + ',' + JSON.stringify(offered) + ');</' + 'script></head>' + html;
      W.body.classList.remove('is-msg');
      if (!W.shell || W.shell.frame.parentNode !== W.body) mountShell(W);      // a hot swap, or the body was rebuilt meanwhile
      const shell = W.shell;
      W.shell = null;
      W.frame = shell.frame;
      W.frame.className = 'lw-frame';
      W.frame.title = W.m.widget.title;
      W.frame.removeAttribute('aria-hidden');
      W.frame.removeAttribute('tabindex');
      W.frame.style.height = W.body.style.height;
      for (const n of Array.from(W.body.childNodes)) if (n !== W.frame) n.remove();   // the frame itself never moves: that reloads it
      // Moving the card can restart its shell, and the window that said it was ready is then gone: wait for the new one.
      if (shell.ready && shell.ready === W.frame.contentWindow) boot(W);
      clearTimeout(W.readyTimer);
      W.readyTimer = setTimeout(() => { if (!W.ready) showFailure(W, "This widget didn't start.", true); }, READY_MS);
      syncInlinePreview(W);
      touch(W);
      makeRoom(W);
    }

    // mode stays 'expanded' for full view (the v1 contract widgets already read); Task #356 adds 'float' and the frame's
    // height outside inline (availableHeight, also --lw-full-h inside the frame).
    function viewport(W) {
      if (host.standalone) return { mode: 'expanded', pointer: host.isPhone() ? 'coarse' : 'fine',
        capped: false, preview: false, visible: !!W.visible, availableHeight: W.body.clientHeight };
      const mode = W.minimized ? 'minimized' : W.floating ? 'float' : W.expanded ? 'expanded' : 'inline';
      return { mode, pointer: host.isPhone() ? 'coarse' : 'fine', capped: !!W.capped && mode === 'inline',
        preview: isInlinePreview(W),
        visible: W.minimized ? false : (!!W.visible || !!W.floating),
        availableHeight: (mode === 'inline' || mode === 'minimized') ? null : (W.availH || null) };
    }
    function isZoomable(W) {
      return !W.minimized && !(W.floating && W.dockMode) && (typeof host.zoomEligible === 'function'
        ? !!host.zoomEligible()
        : (typeof host.canViewportZoom !== 'function' || !!host.canViewportZoom()));
    }
    function postViewport(W) {
      const z = isZoomable(W), zs = zoomScale(), zd = zs > 1;
      const tt = !!((W.expanded && !W.fullFocusEnd) || (W.floating && !W.minimized));
      W.zoomable = z;
      W.zoomed = zd;
      W.zoomScale = zs;
      const vp = viewport(W);
      if (vp.mode !== 'inline') resetInlineSize(W);
      W.inPreview = !!vp.preview;
      if (W.port) W.port.postMessage({ type: 'lw:viewport', viewport: vp, zoomable: z, zoomed: zd, zoomScale: zs, trapTab: tt });
    }
    function syncZoomable() {
      for (const W of cards.values()) {
        const z = isZoomable(W);
        if (z !== W.zoomable) {
          W.zoomable = z;
          postViewport(W);
          if (!z && panW === W) endCardPan(W, true);
          if (!z && W.zoomArmed) {
            W.zoomArmed = false;
            if (typeof host.setZoomArm === 'function') host.setZoomArm(false);
          }
        }
      }
    }
    function chatOn(W) { return W.m.widget.mode === 'live' && (!W.remote || W.env.v2 === true); }
    function faceSource(W) { return typeof (W.env.person || host.person) === 'function'; }
    function viewerIsGuest() { return typeof host.isGuest === 'function' && !!host.isGuest(); }
    function mediaEligible(W) { return !!(W && !W.remote); }
    function paintFilesBar(W) {
      if (!W || !W.filesBar) return;
      const bar = W.filesBar;
      const prevActive = document.activeElement;
      const hadFocus = !!(prevActive && bar.contains(prevActive));
      const restoreBarFocus = () => {
        if (!hadFocus) return;
        const cur = document.activeElement;
        if (cur && cur !== document.body && bar.contains(cur)) return;
        const next = (!bar.hidden && (
          bar.querySelector('[data-lw-files-close-all]')
          || bar.querySelector('[data-lw-files-manage]')
          || bar.querySelector('button:not(:disabled)')
        )) || null;
        if (next && typeof next.focus === 'function') { next.focus({ preventScroll: true }); return; }
        if (W.moreBtn && isFocusableVisible(W.moreBtn)) { W.moreBtn.focus({ preventScroll: true }); return; }
        if (typeof focusCardSurface === 'function') { focusCardSurface(W); return; }
        if (W.box && typeof W.box.focus === 'function') W.box.focus({ preventScroll: true });
      };
      const prevH = bar.hidden ? 0 : bar.offsetHeight;
      const st = filesMod && !collapsed.has(W.key) ? filesMod.getBarState(W) : null;
      if (!st) {
        if (!bar.hidden) { bar.hidden = true; bar.replaceChildren(); }
        restoreBarFocus();
        if ((W.expanded || W.floating) && prevH !== 0) fit(W);
        return;
      }
      const parts = [ico('lock', 13)];
      const label = st.sendApproved
        ? (st.openCount > 0 ? `Local files (${st.openCount} open) · Sending allowed` : 'Local files read · Sending allowed')
        : st.sendStopped
          ? (st.openCount > 0 ? `Local files (${st.openCount} open) · Sending stopped` : 'Local files · Sending stopped')
          : (!st.localRead && st.openCount === 0 && st.hasRemembered)
            ? 'Remembered local files'
            : (st.openCount > 0 ? `Local files (${st.openCount} open · read-only)` : 'Local files read (read-only)');
      parts.push(el('span', { class: 'lw-files-bar-txt', text: label }));
      const actions = el('span', { class: 'lw-files-bar-acts' });
      if (st.sendApproved) {
        actions.append(el('button', {
          type: 'button',
          class: 'lw-act lw-files-stop ctl-face',
          'data-lw-files-stop': '1',
          onclick: () => filesMod && filesMod.stopSending(W),
        }, 'Stop'));
      }
      if (st.openCount > 0 && !st.sendApproved) {
        actions.append(el('button', {
          type: 'button',
          class: 'lw-act ctl-face',
          'data-lw-files-close-all': '1',
          onclick: () => filesMod && filesMod.revokeOpenHandles(W),
        }, 'Close files'));
      }
      if (st.hasRemembered) {
        actions.append(el('button', {
          type: 'button',
          class: 'lw-act ctl-face',
          'data-lw-files-manage': '1',
          onclick: () => filesMod && filesMod.openManageDialog(W),
        }, 'Forget'));
      }
      parts.push(actions);
      bar.className = 'lw-files-bar' + (st.sendApproved ? ' is-sending' : st.sendStopped ? ' is-stopped' : '');
      bar.hidden = false;
      bar.replaceChildren(...parts);
      restoreBarFocus();
      const nextH = bar.hidden ? 0 : bar.offsetHeight;
      if ((W.expanded || W.floating) && nextH !== prevH) fit(W);
    }
    function features(W) { return { avatars: faceSource(W), chat: chatOn(W), float: !host.standalone, audio: audioEligible(W), media: mediaEligible(W), files: filesEligible(W), hdf5: filesEligible(W), records: recordsOn(W), open: openOn(W), storage: storageOn(W), island: islandOn(W), watch: watchOn(W), agent: !!host.agentMay?.() }; }
    // A frame only ever hears state for the bundle it runs: the newest such state, else the state it booted with.
    function frameState(W) {
      const s = W.state;
      return s && (!s.bundle_sha256 || s.bundle_sha256 === W.frameSha) ? s : W.frameState;
    }
    function postState(W) {
      if (W.port && frameState(W) === W.state) W.port.postMessage({ type: 'lw:state', state: stateFor(W) });
    }
    function stateFor(W) {
      const s = frameState(W) || {};
      return { rev: s.rev, mode: s.mode || W.m.widget.mode, title: s.title, summary: s.summary, ended: !!s.ended,
        public: s.public == null ? {} : s.public, private: s.private == null ? null : s.private,
        my_action: s.my_action == null ? null : s.my_action,
        recent_chat: chatOn(W) && Array.isArray(s.recent_chat) ? s.recent_chat.map((x) => chatLine(W, x)).filter(Boolean) : [] };
    }
    // One silent chat line as a frame sees it: plain fields only (the frame renders text, never markup).
    function chatLine(W, d) {
      const id = Number(d && (d.id != null ? d.id : d.chat_id));
      if (!Number.isSafeInteger(id) || id <= 0 || typeof d.body !== 'string') return null;
      const s = d.sender && typeof d.sender === 'object' ? d.sender : {};
      const str = (v) => (typeof v === 'string' ? v : '');
      if (s.kind === 'bot' || d.sender_kind === 'bot') {
        // Task #368: a bot's line names the bot, and its issuer where the server says (Home); a Guest sees "(bot)" only.
        const label = str(s.label) || str(d.bot_label) || str(s.display_name) || 'Widget Bot';
        const issuer = str(s.issuer_display_name);
        return { id, widget_message_id: W.mid, body: d.body, created_at: Number(d.created_at) || 0,
          sender: { id: null, handle: '', display_name: issuer ? `${label} (bot · ${issuer})` : `${label} (bot)`, kind: 'bot' } };
      }
      return { id, widget_message_id: W.mid, body: d.body, created_at: Number(d.created_at) || 0,
        sender: { id: Number.isSafeInteger(s.id) ? s.id : null, handle: str(s.handle), display_name: str(s.display_name), kind: str(s.kind) } };
    }

    function connect(W) {
      const ch = new MessageChannel();
      const port = W.port = ch.port1;
      port.onmessage = ({ data }) => { if (W.port === port) onPort(W, data, port); };
      const v = W.state && W.state.viewer || {};
      const state = stateFor(W);
      const z = isZoomable(W), zs = zoomScale(), zd = zs > 1;
      W.zoomable = z;
      W.zoomed = zd;
      W.zoomScale = zs;
      const vp = viewport(W);
      if (vp.mode !== 'inline') resetInlineSize(W);
      W.inPreview = !!vp.preview;
      W.frame.contentWindow.postMessage({ type: 'lw:init', version: 1, nonce: W.nonce,
        viewer: { id: v.id, name: v.display_name || v.handle, kind: v.kind, isController: !!v.is_controller },
        theme, viewport: vp, zoomable: z, zoomed: zd, zoomScale: zs, trapTab: !!((W.expanded && !W.fullFocusEnd) || (W.floating && !W.minimized)), state, local: W.local || null }, '*', [ch.port2]);
      // Chat lines the boot state already holds are not sent again; lines that came while the frame started follow it.
      W.chatIds = new Set(state.recent_chat.map((x) => x.id));
      W.chatFloor = state.recent_chat.reduce((a, x) => Math.max(a, x.id), 0);
      const queued = W.chatQueue || [];
      W.chatQueue = null;
      for (const line of queued) pushChat(W, line);
      if (typeof host.agentWatch === 'function' && host.agentWatch()) port.postMessage({ type: 'lw:watched', on: true });
    }
    function watchInput(on) {
      for (const W of cards.values()) {
        if (!on) W.unsaved = false;
        if (W.port) W.port.postMessage({ type: 'lw:watched', on: !!on || !!W.locked });
      }
    }
    // An agent opens a view in a widget by pressing its tab. Nothing that sets off may change data: until the viewer's next own
    // press or key in that frame it can only read. (A frame says its own presses in "lw:input"; the widget cannot.) Later on
    // the frame marks what still comes from the agent's press ("led"), and that is refused for good.
    const READS = new Set(['ready', 'resize', 'error', 'input', 'agent-stop', 'views', 'moved', 'picture', 'key-result', 'escape', 'tab-out', 'activate', 'avatars', 'chat-list',
      'media-get', 'media-list', 'watch-read', 'watch-sub', 'watch-unsub', 'comments-at', 'files-list', 'files-stat', 'files-read-text',
      'files-read-slice', 'files-close', 'hdf5-list', 'hdf5-meta', 'hdf5-slice', 'hdf5-close', 'pan-end'].map((t) => 'lw:' + t));
    const READ_OPS = new Set(['get', 'keys', 'list', 'search', 'inbox']);
    function refused(W, m, port) {
      if (!(W.locked || m.led === true) || READS.has(m.type) || (READ_OPS.has(m.op) && ['lw:records', 'lw:storage'].includes(m.type))) return false;
      if (m.id != null && W.port === port) port.postMessage({ type: m.type === 'lw:act' ? 'lw:act-result' : 'lw:call-result', id: m.id, ok: false,
        error: { code: 'no_gesture', message: 'An agent opened a view in here, so this was not done. Press again to do it yourself.' } });
      return true;
    }
    function unlock(W) {
      if (!W.locked) return;
      W.locked = false;
      if (W.port && !host.agentWatch?.()) W.port.postMessage({ type: 'lw:watched', on: false });
    }
    // The code really running in a frame, and which life of it. Names of local files stay in here.
    function agentFrame(card) {
      const W = card && card._lw;
      if (!W || !W.port || !W.ready || !W.frame || W.remote || W.minimized || W.m.sender?.kind === 'guest') return null;
      const files = filesMod && filesMod.getBarState(W), b = visibleFrameBounds(W), r = W.frame.getBoundingClientRect();
      return { conv_id: convOf(W), msg_id: W.mid, bundle_sha256: W.frameSha, frame_gen: W.frameGen,
        local_files: !!(files && (files.localRead || files.openCount)), left: r.left, top: r.top, scale: r.width / (W.frame.offsetWidth || 1),
        clip: b && { left: b.left, top: b.top, right: b.right, bottom: b.bottom } };
    }
    // What can be opened in it. ask.open goes to one of them, ask.follow lists those whose place moved() hears about.
    const VIEW_ID = /^(?:v|fig-|S(?:[1-9]\d{0,2}T)?)[1-9]\d{0,2}$/, VIEW_STATES = ['open', 'closed', 'active', 'selected', 'visible'];
    const rectOf = (r) => (Array.isArray(r) && r.length === 4 && r.every(Number.isFinite) ? r : null);
    let viewAsk = 0;
    function agentViews(card, ask) {
      const now = agentFrame(card), W = card && card._lw;
      if (!now || (ask.open && !W.knowsWhose)) return Promise.resolve(null);       // a frame from before this could be turned on
      const id = ++viewAsk, asks = W.viewAsks || (W.viewAsks = new Map());
      if (ask.moved) W.moved = ask.moved;
      if (ask.open) W.locked = true;
      return new Promise((done) => {
        const timer = setTimeout(done, ask.wait, null);
        asks.set(id, (m) => {
          clearTimeout(timer);
          const list = Array.isArray(m.views) ? m.views.slice(0, 24) : [];
          // A frame that has just been given another size may still tell the places of before.
          const size = [W.frame.clientWidth, W.frame.clientHeight, ...(Array.isArray(m.size) ? m.size : [])], fits = Math.abs(size[2] - size[0]) < 2 && Math.abs(size[3] - size[1]) < 2;
          done({ ok: m.ok === true, busy: m.busy === true, secret: m.secret !== false, fits, size: size.join(), views: list.filter((v) => Array.isArray(v) && VIEW_ID.test(v[0])
            && (!now.local_files || v[0][0] === 'v') && VIEW_STATES.includes(v[1])).map(([view, state, box]) => ({ id: view, state, box: rectOf(box) })) });
        });
        W.port.postMessage({ type: 'lw:views', id, plain: now.local_files, open: ask.open, follow: ask.follow });
      }).finally(() => asks.delete(id));
    }
    // What the viewer has circled in it for an agent, painted in there. Names of local files stay private.
    function agentPicture(card, source, what, wait = 5000) {
      const now = agentFrame(card), W = card && card._lw;
      if (!now || now.local_files) return Promise.resolve(null);
      const id = ++viewAsk, asks = W.viewAsks || (W.viewAsks = new Map());
      return new Promise((done) => {
        const timer = setTimeout(done, wait, null);
        asks.set(id, (m) => {
          clearTimeout(timer);
          const { pixels, quote } = m, right = m.ok === true && pixels instanceof ArrayBuffer && pixels.byteLength === 4 * what.width * what.height;
          done(right ? { pixels, quote: String(quote || '').slice(0, 600) } : null);
        });
        W.port.postMessage({ type: 'lw:paint', id, source, what });
      }).finally(() => asks.delete(id));
    }
    // Task #567 Wave A: allowlisted navigation/game keys inside a verified visible local widget (c6bb8a4a stays intact).
    function agentKey(card, spec) {
      const now = agentFrame(card), W = card && card._lw;
      if (!now || now.local_files || !W.knowsWhose) return Promise.resolve(null);
      const key = typeof spec?.key === 'string' ? spec.key : '';
      if (!key) return Promise.resolve(null);
      const id = ++viewAsk, asks = W.viewAsks || (W.viewAsks = new Map());
      W.locked = true;
      return new Promise((done) => {
        const timer = setTimeout(done, 2000, null);
        asks.set(id, (m) => {
          clearTimeout(timer);
          done({ ok: m.ok === true, busy: m.busy === true, secret: m.secret === true });
        });
        W.port.postMessage({ type: 'lw:key', id, key });
      }).finally(() => asks.delete(id));
    }
    // Task #567 Wave A: floating window geometry control (move / resize / center / maximize / restore).
    // Strictly clamps below top bar & Stop capsule (including under board magnification) and returns unsupported on phones.
    function clampAgentFloatRect(r, resizing, minY) {
      const box = clampBox();
      const topFloor = Math.max(8, Math.min(Math.round(minY || 8), Math.max(8, box.ih - FLOAT_MIN.h - 8)));
      const maxH = Math.max(FLOAT_MIN.h, box.ih - topFloor - 8);
      let { x, y, w, h } = r;
      if (resizing) w = Math.min(w, box.iw - 8 - x);
      w = Math.max(box.minW, Math.min(w, box.iw - 16));
      x = Math.min(Math.max(8, x), Math.max(8, box.iw - w - 8));
      if (resizing) h = Math.min(h, box.ih - 8 - y);
      h = Math.max(FLOAT_MIN.h, Math.min(h, maxH));
      y = Math.min(Math.max(topFloor, y), Math.max(topFloor, box.ih - h - 8));
      return { x: Math.round(x), y: Math.round(y), w: Math.round(w), h: Math.round(h) };
    }
    function windowStateOf(W) {
      if (W.expanded) return 'maximized';
      if (W.minimized) return 'minimized';
      if (W.floating) return W.dockMode ? 'docked' : 'floating';
      return 'inline';
    }
    function normWindowRect(W) {
      const r = W.card && W.card.getClientRects().length ? W.card.getBoundingClientRect() : null;
      if (!r || !innerWidth || !innerHeight) return null;
      const x1 = Math.max(0, Math.min(innerWidth, r.left)), y1 = Math.max(0, Math.min(innerHeight, r.top));
      const x2 = Math.max(x1, Math.min(innerWidth, r.right)), y2 = Math.max(y1, Math.min(innerHeight, r.bottom));
      const w = (x2 - x1) / innerWidth, h = (y2 - y1) / innerHeight;
      if (w <= 0 || h <= 0) return null;
      return [x1 / innerWidth, y1 / innerHeight, w, h].map((v) => Math.floor(1e5 * v) / 1e5);
    }
    function agentWindow(card, spec) {
      const W = card && card._lw;
      if (!W || W.remote || W.m.sender?.kind === 'guest' || isCancelled(W)) return { ok: false, reason: 'unavailable' };
      const verb = spec && typeof spec.verb === 'string' ? spec.verb : '';
      if (!['move', 'resize', 'center', 'maximize', 'restore'].includes(verb)) return { ok: false, reason: 'unsupported' };
      const phone = host.isPhone() || isNarrowPhone();
      if (verb === 'maximize') {
        if (W.minimized) restoreRuntime(W.key, { focus: false });
        if (!W.expanded) expand(W, { focus: false });
        resyncHigherTopLayerOverlays();
        const rect = normWindowRect(W);
        return rect ? { ok: true, state: windowStateOf(W), rect } : { ok: false, reason: 'unavailable' };
      }
      if (verb === 'restore') {
        if (phone) return { ok: false, reason: 'unsupported' };
        if (W.expanded) {
          if (W.staged) W.returnToStage = true;
          collapseFull(W, false);
        } else if (W.minimized) restoreRuntime(W.key, { focus: false });
        else if (W.floating && snapKey === W.key) { dropSnap(W); placeFloat(W); }
        else if (!W.floating) {
          if (isEnded(W)) return { ok: false, reason: 'unavailable' };
          float(W, { focus: false });
        }
        resyncHigherTopLayerOverlays();
        const rect = normWindowRect(W);
        return rect ? { ok: true, state: windowStateOf(W), rect } : { ok: false, reason: 'unavailable' };
      }
      if (phone) return { ok: false, reason: 'unsupported' };
      if (W.expanded) collapseFull(W, false);
      else if (W.minimized) {
        restoreRuntime(W.key, { focus: false });
        if (W.expanded) collapseFull(W, false);
      }
      if (!W.floating) {
        if (isEnded(W)) return { ok: false, reason: 'unavailable' };
        float(W, { focus: false });
      }
      if (!W.floating || W.dockMode) return { ok: false, reason: 'unsupported' };
      dropSnap(W);
      const vs = typeof host.viewportState === 'function' ? host.viewportState() : null;
      const sc = vs && vs.scale > 1 ? vs.scale : 1;
      const cap = document.getElementById('screen-capsule')?.getBoundingClientRect();
      const capBottom = cap && cap.height && cap.top < innerHeight / 2 ? Math.ceil(cap.bottom + 8) : 0;
      const safeTopScreen = Math.max(8, Number(spec.safeTop) || 0, capBottom);
      const minBoardY = Math.max(8, Math.ceil(boardPoint(0, safeTopScreen).y));
      const cur = W.placedRect || W.floatRect || initialFloatRect(W);
      let next;
      if (verb === 'center') {
        const tl = boardPoint(8, safeTopScreen), br = boardPoint(innerWidth - 8, innerHeight - 8);
        const cx = (tl.x + br.x) / 2, cy = (tl.y + br.y) / 2;
        next = clampAgentFloatRect({ x: cx - cur.w / 2, y: cy - cur.h / 2, w: cur.w, h: cur.h }, false, minBoardY);
      } else {
        const nr = Array.isArray(spec.rect) && spec.rect.length === 4 && spec.rect.every(Number.isFinite) ? spec.rect : null;
        if (!nr) return { ok: false, reason: 'unavailable' };
        const pt = boardPoint(nr[0] * innerWidth, nr[1] * innerHeight);
        if (verb === 'move') {
          next = clampAgentFloatRect({ x: pt.x, y: pt.y, w: cur.w, h: cur.h }, false, minBoardY);
        } else {
          const w = nr[2] > 0 ? (nr[2] * innerWidth) / sc : cur.w;
          const h = nr[3] > 0 ? (nr[3] * innerHeight) / sc : cur.h;
          const x = nr[0] >= 0 ? pt.x : cur.x;
          const y = nr[1] >= 0 ? pt.y : cur.y;
          next = clampAgentFloatRect({ x, y, w, h }, true, minBoardY);
        }
      }
      W.floatRect = next;
      focusRuntime(W, { focus: false });
      placeFloat(W);
      writeFloatRect(W.key, W.placedRect || W.floatRect);
      resyncHigherTopLayerOverlays();
      const rect = normWindowRect(W);
      return rect ? { ok: true, state: windowStateOf(W), rect } : { ok: false, reason: 'unavailable' };
    }
    // Would the viewer lose text if everything in this box went? And does any widget in it say that it holds other work?
    const holdsText = (box) => [...cards.values()].some((W) => W.unsaved && box.contains(W.card));
    const mayLeave = (box) => Promise.all([...cards.values()].filter((W) => W.port && box.contains(W.card)).map((W) => new Promise((done) => {
      W.leaving = done;
      setTimeout(done, 300, true);
      W.port.postMessage({ type: 'lw:leaving' });
    }))).then((all) => all.every(Boolean));

    // ---- Task #356: silent chat and avatars through the port ----
    function deliverChatLine(W, line) {
      if (!line || !W.port) return;
      if (!W.chatIds) W.chatIds = new Set();
      if (line.id <= (W.chatFloor || 0) || W.chatIds.has(line.id)) return;
      W.chatIds.add(line.id);
      if (line.id > (W.chatFloor || 0)) W.chatFloor = line.id;
      if (W.chatIds.size > 400) W.chatIds = new Set(Array.from(W.chatIds).slice(-200));
      W.port.postMessage({ type: 'lw:chat', message: line });
    }
    function drainChatRecoverQueue(W, collected) {
      const liveBuf = W.chatRecoverQueue || [];
      W.chatRecoverQueue = [];
      const merged = new Map();
      if (collected) for (const l of collected) if (l && l.id != null) merged.set(l.id, l);
      for (const l of liveBuf) if (l && l.id != null) merged.set(l.id, l);
      const sorted = Array.from(merged.values()).sort((a, b) => a.id - b.id);
      for (const l of sorted) deliverChatLine(W, l);
    }
    function pushChat(W, line) {
      if (!line || !chatOn(W)) return;
      // R3: while a frame is being made (a cold load after its state read, a hot swap, a frame still starting) lines wait
      // for it; its boot state's recent_chat and floor then decide which of them it has not seen.
      if (W.loading || W.swapToken || (W.frame && !W.port)) {
        (W.chatQueue || (W.chatQueue = [])).push(line);
        if (W.chatQueue.length > 100) W.chatQueue.shift();
        return;
      }
      if (W.chatRecovering || W.chatGapPending) {
        (W.chatRecoverQueue || (W.chatRecoverQueue = [])).push(line);
        if (W.chatRecoverQueue.length > 200) W.chatRecoverQueue.shift();
        return;
      }
      deliverChatLine(W, line);
    }
    function answer(W, port, id, ok, extra, transfer) {
      if (!port || W.port !== port) return;
      const msg = Object.assign({ type: 'lw:call-result', id, ok }, extra);
      if (transfer && transfer.length) port.postMessage(msg, transfer);
      else port.postMessage(msg);
    }
    const CHAT_ERRORS = { widget_chat_rate: ['rate_limited', 'Too many chat lines. Wait a few seconds.'],
      rate_limited: ['rate_limited', 'Too many messages. Wait a moment.'], widget_ended: ['ended', 'This widget has ended.'],
      widget_not_live: ['not_allowed', 'This widget takes no chat.'], not_member: ['not_allowed', 'You can’t chat in this widget.'],
      forbidden: ['not_allowed', 'You can’t chat in this widget.'], guest_token_read_only: ['not_allowed', 'You can’t chat in this widget.'],
      guest_dm_one_way: ['not_allowed', 'You can’t chat in this widget.'], credential_rejected: ['rejected', 'Lyra does not send a line that looks like a secret.'] };
    async function chatSend(W, m) {
      const port = W.port, fail = (code, message) => answer(W, port, m.id, false, { error: { code, message } });
      if (W.minimized) return fail('minimized', 'Restore the widget to chat.');
      const st = frameState(W);
      if (!chatOn(W)) return fail('not_allowed', 'This widget takes no chat.');
      if (st && st.ended) return fail('ended', 'This widget has ended.');
      if (!isWidgetConnected(W)) return fail('offline', W.remote ? `${W.env.orgName || 'This org'} is offline.` : 'Lyra is offline.');
      // Like an action: the click or key happened in this frame, which holds focus.
      if (document.activeElement !== W.frame || !gesture()) return fail('no_gesture', 'Sending needs a click or a key press.');
      const body = typeof m.body === 'string' ? m.body.trim() : '';
      if (!body || chatCount(body) > CHAT_MAX) return fail('bad_body', 'A chat line takes 1 to 300 characters.');
      if (W.chatSending || W.sendGatePending) return fail('busy', 'The last line is still on its way.');
      if (filesMod && filesMod.needsSendApproval(W)) {
        const gen0 = W.gen;
        W.sendGatePending = true;
        let approved = false;
        try {
          approved = await filesMod.requestSendApproval(W, { kind: 'chat', body });
        } finally {
          W.sendGatePending = false;
        }
        if (W.port !== port || W.gen !== gen0 || cards.get(W.key) !== W) return;
        if (!approved) return fail('denied', 'Sending was not approved.');
        const stNow = frameState(W);
        if (!chatOn(W) || (stNow && stNow.ended)) return fail('ended', 'This widget has ended.');
        if (!isWidgetConnected(W)) return fail('offline', W.remote ? `${W.env.orgName || 'This org'} is offline.` : 'Lyra is offline.');
      }
      W.chatSending = true;
      try {
        const res = await W.api('POST', `/api/v1/messages/${W.mid}/widget/chat`, { body });
        const line = chatLine(W, res && res.message);
        answer(W, port, m.id, true, { result: line });
        if (W.port === port) pushChat(W, line);
      } catch (e) {
        const cur = cards.get(W.key);
        if (cur === W && W.port === port && W.staged && isRevokedError(e)) { closeRuntime(W.key, { purgeAudio: !W.remote, revoked: true, reason: 'revoked' }); return; }
        if (cur && cur.staged && isRevokedError(e)) { refresh(cur); return; }
        const [code, text] = CHAT_ERRORS[errorCode(e)] || ['rejected', errorText(e, 'The line was not sent.')];
        fail(code, text);
      } finally {
        W.chatSending = false;
      }
    }
    // ---- records (Task #437) ----
    // The server decides who may read, write and moderate, and reports records_rev only to a viewer who may use records.
    function recordsOn(W) { return !W.remote && !viewerIsGuest() && Number.isSafeInteger(W.recordsRev); }
    function noteRecords(W, rev) {
      if (W.remote || !Number.isSafeInteger(rev) || rev < 0) return;
      const prev = W.recordsRev;
      if (rev <= prev) return;
      W.recordsRev = rev;
      if (!Number.isSafeInteger(prev) || W.recordsTimer) return;       // the first read is not a change; bursts are one notice
      W.recordsTimer = setTimeout(() => {
        W.recordsTimer = 0;
        if (W.port && recordsOn(W)) W.port.postMessage({ type: 'lw:records', rev: W.recordsRev });
      }, 200);
    }
    // Everything else follows from the HTTP status; the server's own sentence always travels with the code.
    const RECORD_ERRORS = { guest_code_no_records: 'not_allowed', widget_ended: 'ended', record_gone: 'gone', record_locked: 'locked' };
    const RECORD_STATUS = { 400: 'bad_args', 403: 'not_allowed', 404: 'not_found', 409: 'conflict', 410: 'gone', 413: 'too_large', 422: 'rejected', 429: 'rate_limited' };
    // The frame is untrusted: only known fields of the right type ever reach a URL or a body.
    function recordsRequest(W, op, args) {
      const a = args && typeof args === 'object' && !Array.isArray(args) ? args : {};
      const base = `/api/v1/messages/${W.mid}/widget/records`, q = new URLSearchParams(), body = {};
      const bad = (what) => { throw { bad: `Invalid ${what}.` }; };
      const id = (v, what) => (Number.isSafeInteger(v) && v > 0 ? v : bad(what || 'id'));
      const text = (v, max, what) => (typeof v === 'string' && v.length <= max ? v : bad(what));
      const has = (k) => a[k] !== undefined && a[k] !== null;
      const query = (k, check) => { if (has(k) && a[k] !== '') q.set(k, String(check(a[k]))); };
      const count = (max) => (v) => (Number.isSafeInteger(v) && v >= 1 && v <= max ? v : bad('limit'));
      const topic = (v) => text(v, 200, 'topic'), cursor = (v) => text(v, 1000, 'cursor');
      const fields = () => {
        for (const [k, max] of [['title', 2000], ['body', 200000]]) if (has(k)) body[k] = text(a[k], max, k);
        if (has('meta')) body.meta = typeof a.meta === 'object' && !Array.isArray(a.meta) ? a.meta : bad('meta');
        if (W.frameSha) body.bundle_sha256 = W.frameSha;                 // the code really running in this tab; null is refused
      };
      const get = (path) => ({ method: 'GET', path: base + path + (q.size ? '?' + q : '') });
      switch (op) {
        case 'list':
          query('topic', topic); query('sort', (v) => (['hot', 'new', 'top', 'best'].includes(v) ? v : bad('sort')));
          query('cursor', cursor); query('limit', count(100));
          if (a.removed === true) q.set('removed', '1');                 // what moderators removed, for moderators
          return get('');
        case 'search':
          q.set('q', text(a.q, 500, 'q')); query('topic', topic); query('cursor', cursor); query('limit', count(100));
          return get('/search');
        case 'inbox':
          if (has('unread_only') && typeof a.unread_only !== 'boolean') bad('unread_only');
          if (a.unread_only === true) q.set('unread_only', '1');
          query('cursor', cursor); query('limit', count(100));
          return get('/inbox');
        case 'get':
          query('comment_limit', count(200)); query('comment_cursor', cursor);
          return get('/' + id(a.id));
        case 'create':
          if (has('topic')) body.topic = topic(a.topic);
          if (has('parent_id')) body.parent_id = id(a.parent_id, 'parent_id');
          fields();
          body.client_id = has('client_id') ? (/^[A-Za-z0-9_.-]{1,64}$/.test(a.client_id) ? String(a.client_id) : bad('client_id')) : nonce();
          return { method: 'POST', path: base, body, write: true };
        case 'edit': fields(); return { method: 'PATCH', path: `${base}/${id(a.id)}`, body, write: true };
        case 'remove': return { method: 'DELETE', path: `${base}/${id(a.id)}`, write: true };
        case 'moderate':
          if (!['pin', 'unpin', 'lock', 'unlock', 'remove', 'restore', 'meta'].includes(a.action)) bad('action');
          body.action = a.action;
          if (has('reason')) body.reason = text(a.reason, 300, 'reason');
          if (a.action === 'meta') body.meta = has('meta') && Object.prototype.toString.call(a.meta) === '[object Object]' ? a.meta : bad('meta');
          else if (a.meta !== undefined) bad('meta');
          return { method: 'POST', path: `${base}/${id(a.id)}/moderate`, body, write: true };
        case 'react':
          if (a.value !== 1 && a.value !== -1 && a.value !== 0) bad('value');
          return { method: 'PUT', path: `${base}/${id(a.id)}/reaction`, body: { value: a.value }, write: true };
        case 'markRead': return { method: 'POST', path: `${base}/${id(a.record_id, 'record_id')}/read` };
        case 'markInboxRead': return { method: 'POST', path: `${base}/inbox/read` };
        case 'export': return { write: true, save: true };
        default: return bad('request');
      }
    }
    async function recordsCall(W, m) {
      const port = W.port, fail = (code, message) => answer(W, port, m.id, false, { error: { code, message } });
      if (!recordsOn(W)) return fail('not_allowed', 'Saved entries are not available here.');
      let req;
      try {
        req = recordsRequest(W, m.op, m.args);
        if (req.body && JSON.stringify(req.body).length > 262144) return fail('too_large', 'That is too long to save.');
      } catch (e) { return fail('bad_args', (e && e.bad) || 'Invalid request.'); }
      const blocked = () => {
        const st = frameState(W);
        if (!recordsOn(W)) return ['not_allowed', 'Saved entries are not available here.'];
        if (!isWidgetConnected(W)) return ['offline', 'Lyra is offline.'];
        if (!req.write || req.save) return null;
        if (st && st.ended) return ['ended', 'This widget has ended.'];
        return W.swapToken || W.frameSha !== W.sha ? ['updating', UPDATING] : null;
      };
      const no = blocked();
      if (no) return fail(...no);
      if (req.write) {
        if (W.minimized) return fail('minimized', 'Restore the widget to make changes.');
        // Like an action: the press happened in this frame, which holds focus. (The bridge spends one press per change.)
        if (document.activeElement !== W.frame || !gesture()) return fail('no_gesture', 'Each change needs its own click or key press.');
        const now = Date.now(), recent = W.recordWrites = (W.recordWrites || []).filter((t) => now - t < 10000);
        if (recent.length >= 20) return fail('rate_limited', 'Too many changes. Wait a few seconds.');
        if (W.sendGatePending || (W.recordsPending || 0) >= 4) return fail('busy', 'The last change is still on its way.');
        recent.push(now);
        if (!req.save && filesMod && filesMod.needsSendApproval(W)) {     // a widget that read local files asks before it shares
          const gen0 = W.gen;
          W.sendGatePending = true;
          let approved = false;
          try { approved = await filesMod.requestSendApproval(W, { kind: 'record', op: m.op, payload: req.body || { id: m.args && m.args.id } }); } finally { W.sendGatePending = false; }
          if (W.port !== port || W.gen !== gen0 || cards.get(W.key) !== W) return;
          if (!approved) return fail('denied', 'Sending was not approved.');
          const late = blocked();
          if (late) return fail(...late);
        }
      } else if ((W.recordsReads || 0) >= 8) return fail('busy', 'Too many reads at once.');
      const slot = req.write ? 'recordsPending' : 'recordsReads';
      W[slot] = (W[slot] || 0) + 1;
      // Changes go out one at a time, in the order they were made; reads run side by side.
      const run = () => (req.save ? saveRecords(W) : W.api(req.method, req.path, req.body));
      const job = req.write ? (W.recordsChain || Promise.resolve()).then(run) : run();
      if (req.write) W.recordsChain = job.catch(() => {});
      try {
        const res = await job;
        answer(W, port, m.id, true, { result: res === undefined ? null : res });
      } catch (e) {
        const cur = cards.get(W.key);
        if (cur === W && W.port === port && W.staged && isRevokedError(e)) { closeRuntime(W.key, { purgeAudio: !W.remote, revoked: true, reason: 'revoked' }); return; }
        const status = e && e.status;
        fail(RECORD_ERRORS[errorCode(e)] || (status ? RECORD_STATUS[status] || 'failed' : 'offline'),
          status ? errorText(e, 'Lyra could not do that.') : 'Lyra did not answer. Try again.');
      } finally {
        W[slot] -= 1;
      }
    }
    // LyraWidget.open (Task #442, tasks and Guests since Task #485): in this org's own widgets, and never in one a Guest wrote.
    // It adds no rights. The server and the viewer's own board decide what opens, as they do for a link in a chat.
    function openOn(W) {
      return !!(W && W.scope === 'local' && !W.remote && !isGuestAuthored(W) && typeof host.jump === 'function');
    }
    // Everything a widget may ask for with lw:host. It names an action and gives plain values, never an address or an API
    // call, and a name that is not in this table is refused.
    const HOST_ACTIONS = new Map([
      ['message.open', { on: openOn, id: (a) => a.message, run: (W, id, a) => { openTarget(W, id, a.chat === true).catch(() => {}); } }],
      ['task.open', { on: openOn, id: (a) => a.task, run: openTask }],
    ]);
    function hostCall(W, port, m) {
      const fail = (code, message) => answer(W, port, m.id, false, { error: { code, message } });
      const act = HOST_ACTIONS.get(m.action);
      if (!act) return fail('bad_args', 'Lyra has no such action.');
      if (!act.on(W)) return fail('not_allowed', 'This widget can’t open messages or tasks here.');
      const args = m.args && typeof m.args === 'object' ? m.args : {}, id = posInt(act.id(args));
      if (!id) return fail('bad_args', 'Pass { message: id } or { task: id }, with a number.');
      if (W.minimized) return fail('minimized', 'Restore the widget to follow its links.');
      if (document.activeElement !== W.frame || !gesture()) return fail('no_gesture', 'Each link needs its own click or key press.');
      if (!isWidgetConnected(W)) return fail('offline', 'Lyra is offline.');
      const now = Date.now(), recent = W.openCalls = (W.openCalls || []).filter((t) => now - t < 10000);
      if (recent.length >= 10) return fail('rate_limited', 'Too many links at once. Wait a few seconds.');
      recent.push(now);
      answer(W, port, m.id, true);                   // before the lookup: the frame learns nothing about the target
      act.run(W, id, args);
    }
    let openSeq = 0;                                 // the latest press wins over a slower lookup
    // The viewer's board already holds every task they may see. No request goes out, and a hidden task reads like no task.
    function openTask(W, id) {
      openSeq += 1;
      if (W.expanded) collapseFull(W, false);
      host.task(id, `Task #${id} is not available.`);
    }
    async function openTarget(W, id, chat) {
      const seq = ++openSeq, conv = currentConvId(), sess = curSessionGen(), acct = curAccountGen();
      const here = () => cards.get(W.key) === W && !W.minimized;
      if (!chat && id !== W.mid) {                   // a link to the widget itself shows it in its chat
        const r = await openRuntime(id, { probe: true, isCancelled: () => seq !== openSeq, onChooserFreed: () => openTarget(W, id, false) });
        if (r.ok) {
          // Phones show one widget: the full view this press came from does not stay open underneath.
          if (here() && W.expanded && host.isPhone()) collapseFull(W, false);
          return;
        }
        if (r.chooser || r.reason === 'launching' || r.reason === 'cancelled') return;
      }
      // Not a widget that can open: show the message, unless the viewer has moved on. Every failure reads the same.
      if (seq !== openSeq || !here() || currentConvId() !== conv || curSessionGen() !== sess || curAccountGen() !== acct) return;
      if (W.expanded) collapseFull(W, false);
      await host.jump(id, null, `Message #${id} is not available.`);
    }
    // A sandboxed frame cannot download, so the board writes the file.
    async function saveRecords(W) {
      const data = await W.api('GET', `/api/v1/messages/${W.mid}/widget/records/export`);
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
      const name = (widgetDisplayName(W) || 'widget').replace(/[^\p{L}\p{N}]+/gu, '-').replace(/^-+|-+$/g, '').slice(0, 60) || 'widget';
      const a = el('a', { href: url, download: `${name}-entries.json`, hidden: true });
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      return { saved: true };
    }
    // Task #454: LyraWidget.storage, for this org's own static widgets and never for a Guest, or for code a Guest wrote.
    // It never leaves this browser. It outlives a sign-out: the account is part of its name, so only that account reads it.
    function storageOn(W) {
      if (!W || W.scope !== 'local' || W.remote || isGuestAuthored(W) || viewerIsGuest()) return false;
      if (W.m.widget.mode !== 'static' || (W.state && W.state.mode && W.state.mode !== 'static')) return false;
      const me = viewerIdNow();
      return me != null && !!W.runtimeId && W.runtimeId.principal === me;
    }
    const storeName = (W) => `${STORE_PREFIX}${viewerIdNow()}:${W.mid}`;
    function hasSaved(W) {
      try { return storageOn(W) && root.localStorage.getItem(storeName(W)) != null; } catch (_e) { return false; }
    }
    // Task #486: the viewer clears what a widget saved here. A running one starts again: it would save what it still holds.
    async function clearSaved(W) {
      const key = W.key;
      if (!await root.confirmDialog('clear-saved', { id: W.mid, display_name: widgetDisplayName(W) })) return;
      const w = liveCard(key);
      if (!w || !storageOn(w)) return;
      try { root.localStorage.removeItem(storeName(w)); } catch (_e) { showToast(w, 'This browser does not let Lyra change saved data.'); return; }
      if (w.frame || w.loading) reload(w);
      showToast(w, 'Saved data cleared.');
    }
    // The frame is untrusted, so everything is checked here. Throws { code, message }; anything else is a browser refusal.
    function storageOp(W, op, key, json) {
      const no = (code, message) => { throw { code, message }; };
      const bytes = (text) => new TextEncoder().encode(text).length;
      if (!['get', 'set', 'remove', 'clear', 'keys'].includes(op)) no('bad_args', 'Unknown storage request.');
      if (op === 'get' || op === 'set' || op === 'remove') {
        if (typeof key !== 'string' || !key || key.length > STORE_MAX.keyLength) no('bad_key', 'A storage key is text of 1 to 64 characters.');
        if (STORE_RESERVED.has(key)) no('bad_key', 'That storage key is reserved.');
      }
      // What a widget reads from local files ends with that run (as saveLocal does): kept here, the next run could send it
      // without asking. That goes for removals too, since which keys are left can also carry a message.
      const files = op !== 'get' && op !== 'keys' && filesMod && filesMod.getBarState(W);
      if (files && files.localRead) no('not_allowed', 'This widget has read local files, so it can’t change saved data until it is opened again.');
      const ls = root.localStorage, name = storeName(W);
      const raw = ls.getItem(name);                // read every time: another tab may have saved since
      let map = null;
      try { map = JSON.parse(raw); } catch (_e) { /* damaged: start again */ }
      if (!map || typeof map !== 'object' || Array.isArray(map)) map = {};
      const has = Object.prototype.hasOwnProperty.call(map, key);
      if (op === 'keys') return Object.keys(map);
      if (op === 'get') return has ? JSON.stringify(map[key]) : null;
      if (op === 'clear') { ls.removeItem(name); return undefined; }
      if (op === 'remove') {
        if (!has) return undefined;
        delete map[key];
      } else {
        const tooLarge = 'A widget can save up to 64 KB.';
        if (typeof json !== 'string') no('bad_value', 'Only a value that JSON can hold can be saved.');
        if (json.length > STORE_MAX.bytes) no('too_large', tooLarge);
        if (!has && Object.keys(map).length >= STORE_MAX.keys) no('too_many_keys', 'A widget can save up to 64 keys.');
        try { map[key] = JSON.parse(json); } catch (_e) { no('bad_value', 'Only a value that JSON can hold can be saved.'); }
        json = JSON.stringify(map);
        const size = bytes(json);
        if (size > STORE_MAX.bytes) no('too_large', tooLarge);
        if (size > bytes(raw || '')) {             // growing: is there room among everything widgets saved in this browser?
          let total = size;
          for (let i = 0; i < ls.length; i++) {
            const k = ls.key(i);
            if (k && k !== name && k.startsWith(STORE_PREFIX)) total += bytes(ls.getItem(k) || '');
          }
          if (total > STORE_MAX.total) no('quota', 'Saved widget data is full in this browser.');
        }
        ls.setItem(name, json);
        return undefined;
      }
      if (Object.keys(map).length) ls.setItem(name, JSON.stringify(map)); else ls.removeItem(name);
      return undefined;
    }
    function storageCall(W, port, m) {
      const fail = (code, message) => answer(W, port, m.id, false, { error: { code, message } });
      if (!W.storageOffered || !storageOn(W)) return fail('not_allowed', 'This widget can’t save data here.');
      const now = Date.now();
      if (!W.storageCalls || now - W.storageCalls.at >= STORE_MAX.callsMs || now < W.storageCalls.at) W.storageCalls = { at: now, n: 0 };
      if (++W.storageCalls.n > STORE_MAX.calls) return fail('rate_limited', 'Too many storage requests. Wait a few seconds.');
      let result;
      try { result = storageOp(W, m.op, m.key, m.json); } catch (e) {
        if (e && typeof e.code === 'string') return fail(e.code, e.message);
        if (e instanceof RangeError) return fail('bad_value', 'That value is nested too deeply to save.');
        // A DOMException (its code is a number): the browser's own storage is full, or switched off.
        return e && e.name === 'QuotaExceededError' ? fail('quota', 'This browser has no room left to save data.')
          : fail('unavailable', 'This browser does not let Lyra save data.');
      }
      answer(W, port, m.id, true, { result });
    }
    // Task #461: the Owner's own widgets, on any screen: what a phone sends shows in the header at the desk, and on the phone
    // itself if the Owner wants it there (Task #526). atrium.js checks the line, shows it and has it saved.
    function islandOn(W) { return openOn(W) && typeof host.atrium === 'function' && !!host.atrium('can', true); }
    function islandCall(W, port, m) {
      const fail = (code, message) => answer(W, port, m.id, false, { error: { code, message } });
      if (!W.islandOffered || !islandOn(W)) return fail('not_allowed', 'This widget can’t show a line in the header.');
      const now = Date.now();
      if (!W.islandCalls || now - W.islandCalls.at >= ISLAND_MAX.callsMs || now < W.islandCalls.at) W.islandCalls = { at: now, n: 0 };
      if (++W.islandCalls.n > ISLAND_MAX.calls) return fail('rate_limited', 'Too many header updates. Wait a few seconds.');
      const json = m.json === null ? null : m.json;
      if (json !== null && typeof json !== 'string') return fail('bad_line', 'A header line is an object that JSON can hold.');
      if (json && json.length > ISLAND_MAX.json) return fail('too_large', 'A header line holds up to 4 KB, and 128 KB more for a runway.');
      // What a widget reads from local files ends with that run, as with storage: such a line stays in this tab.
      const files = filesMod && filesMod.getBarState(W);
      let timer = setTimeout(() => { timer = null; fail('offline', 'Lyra could not load the header bar.'); }, ISLAND_MAX.waitMs);
      host.atrium('line', {
        mid: W.mid, json, taint: !!(files && files.localRead), over: () => W.port !== port,
        tell: (state) => { if (W.port === port) port.postMessage({ type: 'lw:runway', state }); },
        reply: (ok, result) => {
          if (timer == null) return;
          clearTimeout(timer);
          timer = null;
          if (ok && json) W.lineSent = true;
          answer(W, port, m.id, ok, ok ? { result } : { error: result });
        },
      });
    }
    async function chatList(W, m) {
      const port = W.port, q = [];
      if (!chatOn(W)) return answer(W, port, m.id, false, { error: { code: 'not_allowed', message: 'This widget takes no chat.' } });
      if (W.chatListing) return answer(W, port, m.id, false, { error: { code: 'busy', message: 'The last read is still on its way.' } });
      W.chatListing = true;
      if (Number.isSafeInteger(m.afterId) && m.afterId >= 0) q.push('after_id=' + m.afterId);
      if (Number.isSafeInteger(m.limit) && m.limit >= 1 && m.limit <= 100) q.push('limit=' + m.limit);
      try {
        const res = await W.api('GET', `/api/v1/messages/${W.mid}/widget/chat` + (q.length ? '?' + q.join('&') : ''));
        answer(W, port, m.id, true, { result: (res && Array.isArray(res.messages) ? res.messages : []).map((x) => chatLine(W, x)).filter(Boolean) });
      } catch (e) {
        const cur = cards.get(W.key);
        if (cur === W && W.port === port && W.staged && isRevokedError(e)) { closeRuntime(W.key, { purgeAudio: !W.remote, revoked: true, reason: 'revoked' }); return; }
        if (cur && cur.staged && isRevokedError(e)) { refresh(cur); return; }
        answer(W, port, m.id, false, { error: { code: 'rejected', message: errorText(e, 'The chat could not be read.') } });
      } finally {
        W.chatListing = false;
      }
    }
    async function recoverChat(W) {
      if (!W || (!W.staged && !W.chatGapPending) || !W.port || !chatOn(W)) return;
      if (W.chatRecovering) { W.chatRecoverAgain = true; return; }
      const gen = W.gen;
      W.chatRecovering = true;
      W.chatGapPending = true;
      W.chatRecoverQueue = W.chatRecoverQueue || [];
      let recovered = false;
      try {
        do {
          W.chatRecoverAgain = false;
          let cursor = Number.isSafeInteger(W.chatFloor) && W.chatFloor >= 0 ? W.chatFloor : 0;
          const collected = [];
          for (let page = 0; page < 20; page++) {
            const res = await W.api('GET', `/api/v1/messages/${W.mid}/widget/chat?after_id=${cursor}&limit=100`);
            if (cards.get(W.key) !== W || W.gen !== gen || (!W.staged && !W.chatGapPending) || !W.port) return;
            const batch = res && Array.isArray(res.messages) ? res.messages : [];
            let maxId = cursor;
            for (const raw of batch) {
              const line = chatLine(W, raw);
              if (line) {
                collected.push(line);
                if (line.id > maxId) maxId = line.id;
              }
            }
            if (batch.length < 100 || maxId <= cursor) break;
            cursor = maxId;
          }
          drainChatRecoverQueue(W, collected);
          if (!W.chatRecoverAgain) recovered = true;
        } while (W.chatRecoverAgain && cards.get(W.key) === W && W.gen === gen && (W.staged || W.chatGapPending) && W.port);
      } catch (e) {
        const cur = cards.get(W.key);
        if (cur !== W || W.gen !== gen) {
          if (cur && cur.staged && isRevokedError(e)) refresh(cur);
          return;
        }
        if (W.staged && isRevokedError(e)) {
          closeRuntime(W.key, { purgeAudio: !W.remote, revoked: true, reason: 'revoked' });
          return;
        }
      } finally {
        if (cards.get(W.key) === W && W.gen === gen) {
          W.chatRecovering = false;
          W.chatRecoverAgain = false;
          if (recovered) {
            W.chatGapPending = false;
            if (W.port && W.chatRecoverQueue && W.chatRecoverQueue.length) {
              drainChatRecoverQueue(W, null);
            }
            W.chatRecoverQueue = null;
          }
        }
      }
    }
    // Task #505: read-only cross-widget public state reads & live subscriptions.
    // Enabled only for this org's own local, non-remote, non-Guest-authored widgets (static or live, including minimized).
    // Server ACL is authoritative; every failure collapses to one opaque unavailable error.
    const MAX_WATCH_TARGETS = 8;
    const WATCH_RATE_MAX = 10;
    const WATCH_RATE_MS = 10000;
    const WATCH_UNAVAILABLE = Object.freeze({ code: 'unavailable', message: 'Widget state is not available.' });
    // Keyed by `${targetMid}:${askingMid}` so distinct asking widgets never share cached snapshots across different author ACLs.
    const watchHub = new Map(); // wk -> { key, mid, byMid, subs: Set<W>, inflight: Promise|null, refetch: boolean, last: { ok, snapshot?, error? }|null }
    let watchHubGen = 0;
    function watchKey(mid, byMid) {
      return `${mid}:${byMid}`;
    }
    function watchOn(W) {
      return !!(W && W.scope === 'local' && !W.remote && !isGuestAuthored(W));
    }
    function watchAllowLookup(W) {
      const now = Date.now();
      const recent = W.watchCalls = (W.watchCalls || []).filter((t) => now - t < WATCH_RATE_MS && now >= t);
      if (recent.length >= WATCH_RATE_MAX) return false;
      recent.push(now);
      return true;
    }
    function watchNormalizeSnapshot(res, mid) {
      if (!res || typeof res !== 'object' || Number(res.message_id) !== mid) return null;
      return {
        message_id: mid,
        rev: Number.isSafeInteger(res.rev) ? res.rev : 0,
        mode: typeof res.mode === 'string' ? res.mode : 'live',
        title: typeof res.title === 'string' ? res.title : '',
        display_name: typeof res.display_name === 'string' ? res.display_name : (typeof res.title === 'string' ? res.title : ''),
        ended: !!res.ended,
        updated_at: typeof res.updated_at === 'number' ? res.updated_at : 0,
        public: res.public && typeof res.public === 'object' ? res.public : {},
      };
    }
    function watchPushTo(W, mid, entryLast) {
      if (!W || !W.port || !W.watchOffered || !watchOn(W) || !W.watchMids || !W.watchMids.has(mid) || !entryLast) return;
      try {
        if (entryLast.ok) W.port.postMessage({ type: 'lw:watch', messageId: mid, ok: true, snapshot: entryLast.snapshot });
        else W.port.postMessage({ type: 'lw:watch', messageId: mid, ok: false, error: { code: WATCH_UNAVAILABLE.code, message: WATCH_UNAVAILABLE.message } });
      } catch (_e) { /* port closed */ }
    }
    function watchFetchUrl(mid, byMid, background) {
      return `/api/v1/messages/${mid}/widget/public?by=${byMid}` + (background && viewerIsGuest() ? '&passive=1' : '');
    }
    function fetchWatchTarget(wk, background) {
      const entry = watchHub.get(wk);
      if (!entry || !entry.subs.size) return Promise.resolve(null);
      if (entry.inflight) { entry.refetch = true; return entry.inflight; }
      const sess0 = curSessionGen(), acct0 = curAccountGen(), hubGen = watchHubGen;
      const p = host.api('GET', watchFetchUrl(entry.mid, entry.byMid, !!background)).then((res) => {
        if (sess0 !== curSessionGen() || acct0 !== curAccountGen() || hubGen !== watchHubGen) return null;
        const cur = watchHub.get(wk);
        if (cur !== entry || !entry.subs.size) return null;
        const snap = watchNormalizeSnapshot(res, entry.mid);
        entry.last = snap ? { ok: true, snapshot: snap } : { ok: false, error: WATCH_UNAVAILABLE };
        for (const subW of Array.from(entry.subs)) watchPushTo(subW, entry.mid, entry.last);
        return entry.last;
      }, () => {
        if (sess0 !== curSessionGen() || acct0 !== curAccountGen() || hubGen !== watchHubGen) return null;
        const cur = watchHub.get(wk);
        if (cur !== entry || !entry.subs.size) return null;
        entry.last = { ok: false, error: WATCH_UNAVAILABLE };
        for (const subW of Array.from(entry.subs)) watchPushTo(subW, entry.mid, entry.last);
        return entry.last;
      }).finally(() => {
        if (entry.inflight === p) entry.inflight = null;
        if (entry.refetch && watchHub.get(wk) === entry && entry.subs.size
            && sess0 === curSessionGen() && acct0 === curAccountGen() && hubGen === watchHubGen) {
          entry.refetch = false;
          fetchWatchTarget(wk, true);
        } else {
          entry.refetch = false;
        }
      });
      entry.inflight = p;
      return p;
    }
    function refreshWatchMatching(evMid) {
      if (!evMid || !watchHub.size) return;
      for (const entry of Array.from(watchHub.values())) {
        if (entry.mid === evMid || entry.byMid === evMid) fetchWatchTarget(entry.key, true);
      }
    }
    function refreshAllWatches() {
      if (!watchHub.size) return;
      for (const wk of Array.from(watchHub.keys())) fetchWatchTarget(wk, true);
    }
    function clearWidgetWatches(W) {
      if (!W) return;
      const byMid = posInt(W.mid);
      if (W.watchMids) {
        for (const mid of Array.from(W.watchMids)) {
          const entry = byMid ? watchHub.get(watchKey(mid, byMid)) : null;
          if (entry) {
            entry.subs.delete(W);
            if (!entry.subs.size) watchHub.delete(entry.key);
          }
        }
        W.watchMids.clear();
      }
      W.watchCalls = null;
    }
    function clearAllWatches() {
      watchHubGen += 1;
      for (const entry of watchHub.values()) {
        for (const W of entry.subs) {
          if (W && W.watchMids) W.watchMids.clear();
        }
      }
      watchHub.clear();
    }
    async function watchReadCall(W, port, m) {
      const fail = (code, message) => answer(W, port, m.id, false, { error: { code, message } });
      const byMid = posInt(W && W.mid);
      if (!byMid || !W.watchOffered || !watchOn(W)) return fail('not_allowed', 'This widget cannot watch other widgets here.');
      const mid = posInt(m.messageId);
      if (!mid) return fail('bad_args', 'Message ID must be a positive integer.');
      if (!watchAllowLookup(W)) return fail('rate_limited', 'Too many watch lookups at once. Wait a few seconds.');
      const gen = W.gen, sess0 = curSessionGen(), acct0 = curAccountGen();
      const stale = () => !port || W.port !== port || W.gen !== gen || cards.get(W.key) !== W
        || sess0 !== curSessionGen() || acct0 !== curAccountGen() || !watchOn(W);
      try {
        const res = await host.api('GET', watchFetchUrl(mid, byMid, false));
        if (stale()) return;
        const snap = watchNormalizeSnapshot(res, mid);
        if (!snap) { fail(WATCH_UNAVAILABLE.code, WATCH_UNAVAILABLE.message); return; }
        answer(W, port, m.id, true, { result: snap });
      } catch (_e) {
        if (!stale()) fail(WATCH_UNAVAILABLE.code, WATCH_UNAVAILABLE.message);
      }
    }
    function watchSubCall(W, port, m) {
      const fail = (code, message) => answer(W, port, m.id, false, { error: { code, message } });
      const byMid = posInt(W && W.mid);
      if (!byMid || !W.watchOffered || !watchOn(W)) return fail('not_allowed', 'This widget cannot watch other widgets here.');
      const mid = posInt(m.messageId);
      if (!mid) return fail('bad_args', 'Message ID must be a positive integer.');
      const wk = watchKey(mid, byMid);
      if (!W.watchMids) W.watchMids = new Set();
      if (W.watchMids.has(mid)) {
        answer(W, port, m.id, true, { result: { message_id: mid } });
        const existing = watchHub.get(wk);
        if (existing && existing.last) watchPushTo(W, mid, existing.last);
        return;
      }
      if (W.watchMids.size >= MAX_WATCH_TARGETS) {
        return fail('limit_reached', `A widget can watch up to ${MAX_WATCH_TARGETS} targets.`);
      }
      if (!watchAllowLookup(W)) return fail('rate_limited', 'Too many watch lookups at once. Wait a few seconds.');
      W.watchMids.add(mid);
      let entry = watchHub.get(wk);
      const isNew = !entry;
      if (!entry) {
        entry = { key: wk, mid, byMid, subs: new Set(), inflight: null, refetch: false, last: null };
        watchHub.set(wk, entry);
      }
      entry.subs.add(W);
      answer(W, port, m.id, true, { result: { message_id: mid } });
      if (!isNew && entry.last && entry.last.ok) {
        watchPushTo(W, mid, entry.last);
        if (!entry.inflight) return;
      }
      if (!entry.inflight) fetchWatchTarget(wk, false);
    }
    function watchUnsubCall(W, m) {
      const mid = posInt(m && m.messageId);
      const byMid = posInt(W && W.mid);
      if (!mid || !byMid || !W || !W.watchMids || !W.watchMids.has(mid)) return;
      W.watchMids.delete(mid);
      const entry = watchHub.get(watchKey(mid, byMid));
      if (entry) {
        entry.subs.delete(W);
        if (!entry.subs.size) watchHub.delete(entry.key);
      }
    }
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('visibilitychange', () => {
        if (!document.hidden && watchHub.size) refreshAllWatches();
      });
    }
    // Only people the host already shows this viewer there (conversation, org); anyone else is null, like an unknown id.
    function faceFor(W, p) {
      let cache = faceCache.get(W.scope);
      if (!cache) faceCache.set(W.scope, cache = new Map());
      const s = faceSpec(p), preset = 'p|' + s.bg + '|' + s.fg + '|' + s.text;
      const k = s.image ? 'i|' + s.image + '|' + preset : preset;
      if (cache.has(k)) return cache.get(k);
      const svg = presetSvg(s), resolve = W.env.resolveImage || host.resolveImage;
      const job = s.image
        ? downscale(typeof resolve === 'function' ? resolve(s.image) : s.image).then((d) => d || svg, () => svg)
        : Promise.resolve(svg);
      cache.set(k, job);
      if (cache.size > 300) cache.delete(cache.keys().next().value);
      return job;
    }
    async function facesFor(W, ids) {
      const person = W.env.person || host.person, out = {};
      const cid = convOf(W) != null ? convOf(W) : W.env.convId;
      const list = (Array.isArray(ids) ? ids : []).slice(0, 64).map(String).filter((x) => /^[0-9]{1,19}$/.test(x));
      await Promise.all(list.map(async (id) => {
        let p = null;
        try { p = typeof person === 'function' ? person(Number(id), cid) : null; } catch (_e) { p = null; }
        out[id] = p ? await faceFor(W, p).catch(() => null) : null;
      }));
      return out;
    }
    // R3: the ids a frame asked for (at most 64, the newest kept), each with the newest resolve started for it. Ids are
    // registered before any await, an older resolve (a picture still decoding) never overwrites a newer face, and nothing
    // is kept for a frame that has gone. W.faces holds what the frame was last given.
    function watchFaces(W, ids) {
      const list = (Array.isArray(ids) ? ids : []).slice(0, 64).map(String).filter((x) => /^[0-9]{1,19}$/.test(x));
      if (!W.faceIds) W.faceIds = new Map();
      for (const id of list) { W.faceIds.delete(id); W.faceIds.set(id, 0); }
      while (W.faceIds.size > 64) {
        const old = W.faceIds.keys().next().value;
        W.faceIds.delete(old);
        if (W.faces) delete W.faces[old];
      }
      return list;
    }
    async function resolveFaces(W, list) {
      const port = W.port, seq = W.faceSeq = (W.faceSeq || 0) + 1;
      for (const id of list) if (W.faceIds && W.faceIds.has(id)) W.faceIds.set(id, seq);
      const got = await facesFor(W, list);
      if (!port || W.port !== port || !W.faceIds) return null;
      if (!W.faces) W.faces = {};
      return { port, got, newest: new Set(list.filter((id) => W.faceIds.get(id) === seq)) };
    }
    async function faces(W, m) {
      const list = watchFaces(W, m.ids), r = await resolveFaces(W, list);
      if (!r) return;
      const out = {};
      for (const id of list) {
        if (r.newest.has(id)) out[id] = W.faces[id] = r.got[id];
        else out[id] = Object.prototype.hasOwnProperty.call(W.faces, id) ? W.faces[id] : r.got[id];   // a newer resolve owns it
      }
      answer(W, r.port, m.id, true, { result: out });
    }
    // A person's avatar changed (or someone became visible): frames hear only the ids they asked for.
    async function avatarsChanged(scope) {
      for (const W of Array.from(cards.values())) {
        if ((scope && W.scope !== scope) || !W.port || !W.faceIds || !W.faceIds.size) continue;
        const r = await resolveFaces(W, Array.from(W.faceIds.keys()));
        if (!r) continue;
        const diff = {};
        for (const id of r.newest) if (r.got[id] !== W.faces[id]) diff[id] = W.faces[id] = r.got[id];
        if (Object.keys(diff).length) r.port.postMessage({ type: 'lw:avatars', avatars: diff });
      }
    }

    // ---- Task #382: host-proxied widget media bridge & native lightbox ----
    function normMediaId(v) {
      if (typeof v === 'number') return posInt(v);
      if (typeof v === 'string' && ID_RE.test(v)) return posInt(Number(v));
      return null;
    }
    function normMediaIdList(list) {
      if (!Array.isArray(list)) return null;
      const out = [], seen = new Set();
      for (const x of list) {
        const n = normMediaId(x);
        if (n && !seen.has(n)) { seen.add(n); out.push(n); }
      }
      return out;
    }
    function projectMediaList(items) {
      if (!Array.isArray(items)) return null;
      const out = [];
      for (let i = 0; i < items.length; i++) {
        const it = items[i];
        const id = normMediaId(it && it.id);
        if (!id) continue;
        const pos = Number(it.position);
        const sz = Number(it.size_bytes);
        out.push({
          id,
          position: Number.isSafeInteger(pos) && pos >= 0 ? pos : i,
          filename: typeof it.filename === 'string' ? it.filename : '',
          mime_type: typeof it.mime_type === 'string' ? it.mime_type : '',
          size_bytes: Number.isFinite(sz) && sz >= 0 ? sz : 0,
        });
      }
      return out;
    }
    function loadImgPop() {
      if (imgPopMod) return Promise.resolve(imgPopMod);
      if (typeof host.loadImgPop !== 'function') return Promise.resolve(null);
      if (!imgPopLoadPromise) {
        imgPopLoadPromise = Promise.resolve(host.loadImgPop()).then((m) => {
          imgPopMod = m || null;
          imgPopLoadPromise = null;
          return imgPopMod;
        }, (e) => {
          imgPopLoadPromise = null;
          throw e;
        });
      }
      return imgPopLoadPromise;
    }
    function closeWidgetLightbox(W, onlyIfIds) {
      if (!lightboxOwner) return;
      if (W && lightboxOwner.W !== W) return;
      if (onlyIfIds && !onlyIfIds.some((id) => lightboxOwner.ids.has(id))) return;
      const owner = lightboxOwner;
      lightboxOwner = null;
      if (owner.dlg && owner.onClose) owner.dlg.removeEventListener('close', owner.onClose);
      if (imgPopMod && typeof imgPopMod.close === 'function') {
        try { imgPopMod.close(); } catch (_e) { /* ignore */ }
      } else if (owner.dlg && owner.dlg.open) {
        try { owner.dlg.close(); } catch (_e) { /* ignore */ }
      }
    }
    function resolveMediaWaiters(W, waiters, ok, extra, transfer) {
      for (const w of waiters) {
        if (!w.port || W.port !== w.port) continue;
        if (transfer) w.port.postMessage(Object.assign({ type: 'lw:call-result', id: w.callId, ok }, extra), transfer);
        else w.port.postMessage(Object.assign({ type: 'lw:call-result', id: w.callId, ok }, extra));
      }
    }
    function abortMediaIds(W, idSet) {
      if (!W || !idSet || !idSet.size) return;
      if (W.mediaQueue && W.mediaQueue.length) {
        const kept = [];
        for (const job of W.mediaQueue) {
          if (idSet.has(job.mediaId)) {
            job.aborted = true;
            if (W.mediaJobs && W.mediaJobs.get(job.key) === job) W.mediaJobs.delete(job.key);
            const ws = job.waiters.splice(0);
            resolveMediaWaiters(W, ws, true, { result: null });
          } else kept.push(job);
        }
        W.mediaQueue = kept;
      }
      if (W.mediaJobs && W.mediaJobs.size) {
        for (const [k, job] of Array.from(W.mediaJobs.entries())) {
          if (!idSet.has(job.mediaId)) continue;
          job.aborted = true;
          W.mediaJobs.delete(k);
          const ws = job.waiters.splice(0);
          resolveMediaWaiters(W, ws, true, { result: null });
          try { job.ac.abort(); } catch (_e) { /* ignore */ }
        }
      }
    }
    function abortAllMedia(W) {
      if (!W) return;
      W.mediaGen = (W.mediaGen || 0) + 1;
      if (W.mediaQueue) {
        for (const job of W.mediaQueue) { job.aborted = true; job.waiters.length = 0; }
        W.mediaQueue = [];
      }
      if (W.mediaJobs) {
        for (const job of W.mediaJobs.values()) {
          job.aborted = true;
          job.waiters.length = 0;
          try { job.ac.abort(); } catch (_e) { /* ignore */ }
        }
        W.mediaJobs.clear();
      }
      W.mediaActive = 0;
    }
    function syncMediaManifest(W, rawIds, rawItems, rawRev) {
      if (!W || !mediaEligible(W)) return;
      const rev = Number.isFinite(Number(rawRev)) ? Number(rawRev) : 0;
      if (W.mediaRev != null && rev > 0 && rev < W.mediaRev) return;
      const items = projectMediaList(rawItems);
      const ids = normMediaIdList(rawIds) || (items ? items.map((x) => x.id) : null);
      if (!ids) return;
      const nextSet = new Set(ids);
      const removed = [];
      const checkPrev = new Set();
      if (W.mediaIdSet) for (const id of W.mediaIdSet) checkPrev.add(id);
      if (W.mediaSeenIds) for (const id of W.mediaSeenIds) checkPrev.add(id);
      for (const oldId of checkPrev) {
        if (!nextSet.has(oldId)) removed.push(oldId);
      }
      const changed = !W.mediaIds || W.mediaIds.length !== ids.length || ids.some((x, i) => W.mediaIds[i] !== x);
      W.mediaIds = ids;
      W.mediaIdSet = nextSet;
      if (rev >= (W.mediaRev || 0)) W.mediaRev = rev;
      if (items) W.mediaManifest = { rev: W.mediaRev || rev, items };
      else if (changed) W.mediaManifest = null;
      if (removed.length) {
        if (!W.mediaRevokeSeq) W.mediaRevokeSeq = new Map();
        const remSet = new Set(removed);
        for (const id of removed) {
          W.mediaRevokeSeq.set(id, (W.mediaRevokeSeq.get(id) || 0) + 1);
          if (W.mediaSeenIds) W.mediaSeenIds.delete(id);
        }
        abortMediaIds(W, remSet);
        if (W.port) W.port.postMessage({ type: 'lw:media-revoke', ids: removed, rev: W.mediaRev || 0 });
        closeWidgetLightbox(W, removed);
      }
    }
    function latestMediaRev(W) {
      return Math.max(W.state ? (Number(W.state.rev) || 0) : 0, W.knownRev || 0, W.mediaRev || 0);
    }
    function filterByActiveMedia(W, items) {
      if (!Array.isArray(items)) return [];
      if (!W.mediaIdSet) return items;
      return items.filter((it) => it && W.mediaIdSet.has(it.id));
    }
    function cardVisible(W) {
      if (!W || !W.card || !W.card.isConnected || W.failed || W.minimized) return false;
      if (W.card.inert || W.card.hidden || W.card.closest('[hidden]')) return false;
      if (typeof W.card.getClientRects === 'function' && W.card.getClientRects().length === 0) return false;
      return true;
    }
    function cancelPendingOpens(W, code, message) {
      if (!W || !W.pendingOpens || !W.pendingOpens.size) return;
      for (const req of Array.from(W.pendingOpens)) req.cancel(code, message);
      W.pendingOpens.clear();
    }
    async function ensureMediaManifest(W, forceRefresh) {
      if (!mediaEligible(W)) return null;
      const gen = W.gen, sessGen = curSessionGen();
      let lastItems = [];
      for (let attempt = 0; attempt < 3; attempt++) {
        const curRev = latestMediaRev(W);
        if (!forceRefresh && attempt === 0 && W.mediaManifest && W.mediaManifest.rev >= curRev) {
          return filterByActiveMedia(W, W.mediaManifest.items);
        }
        if (!forceRefresh && attempt === 0 && W.state && Array.isArray(W.state.media) && (Number(W.state.rev) || 0) >= curRev) {
          syncMediaManifest(W, W.state.media_ids, W.state.media, W.state.rev);
          if (W.mediaManifest && W.mediaManifest.rev >= latestMediaRev(W)) {
            return filterByActiveMedia(W, W.mediaManifest.items);
          }
        }
        const path = `/api/v1/messages/${W.mid}/widget/media` + (viewerIsGuest() ? '?passive=1' : '');
        const res = await W.api('GET', path);
        if (W.gen !== gen || curSessionGen() !== sessGen || cards.get(W.key) !== W) return null;
        const items = projectMediaList(res && res.media) || [];
        lastItems = items;
        const hasResRev = res && res.rev != null && Number.isFinite(Number(res.rev));
        const rev = hasResRev ? Number(res.rev) : curRev;
        const latestRev = latestMediaRev(W);
        if (rev >= latestRev) {
          syncMediaManifest(W, items.map((x) => x.id), items, rev);
          return filterByActiveMedia(W, items);
        }
        // Delayed response carried an older rev than a newer SSE/state revision: never return stale items.
        if (W.mediaManifest && W.mediaManifest.rev >= latestRev) {
          return filterByActiveMedia(W, W.mediaManifest.items);
        }
      }
      const latestRev = latestMediaRev(W);
      if (W.mediaManifest && W.mediaManifest.rev >= latestRev) {
        return filterByActiveMedia(W, W.mediaManifest.items);
      }
      return filterByActiveMedia(W, lastItems);
    }
    async function mediaList(W, port, m) {
      if (!mediaEligible(W)) return answer(W, port, m.id, false, { error: { code: 'not_allowed', message: 'Widget media is not available.' } });
      const gen = W.gen, sessGen = curSessionGen();
      try {
        const items = await ensureMediaManifest(W, false);
        if (!port || W.port !== port || W.gen !== gen || curSessionGen() !== sessGen || cards.get(W.key) !== W) return;
        answer(W, port, m.id, true, { result: filterByActiveMedia(W, items) });
      } catch (e) {
        if (!port || W.port !== port || W.gen !== gen || curSessionGen() !== sessGen || cards.get(W.key) !== W) return;
        if (!isWidgetConnected(W)) return answer(W, port, m.id, false, { error: { code: 'offline', message: W.remote ? `${W.env.orgName || 'This org'} is offline.` : 'Lyra is offline.' } });
        answer(W, port, m.id, true, { result: [] });
      }
    }
    function drainMediaQueue(W) {
      if (!W || !W.mediaQueue) return;
      while ((W.mediaActive || 0) < MEDIA_CONC && W.mediaQueue.length) {
        const job = W.mediaQueue.shift();
        if (job.aborted) continue;
        runMediaJob(W, job);
      }
    }
    async function runMediaJob(W, job) {
      job.started = true;
      W.mediaActive = (W.mediaActive || 0) + 1;
      const guest = viewerIsGuest();
      const qs = (job.size === 'thumb' ? 'thumb=1' : 'view=1') + (guest ? '&passive=1' : '');
      const url = `/api/v1/messages/${W.mid}/widget/media/${job.mediaId}?${qs}`;
      const stale = () => job.aborted || W.gen !== job.gen || (W.mediaGen || 0) !== job.mediaGen
        || curSessionGen() !== job.sessGen || cards.get(W.key) !== W
        || ((W.mediaRevokeSeq && W.mediaRevokeSeq.get(job.mediaId)) || 0) !== job.revokeSeq
        || ((W.mediaRev || 0) > job.startRev && W.mediaIdSet && !W.mediaIdSet.has(job.mediaId));
      try {
        const res = await fetch(url, { credentials: 'same-origin', cache: guest ? 'no-store' : 'default', signal: job.ac.signal });
        if (stale()) {
          resolveMediaWaiters(W, job.waiters.splice(0), true, { result: null });
          return;
        }
        if (!res.ok) {
          if (res.status === 429) {
            resolveMediaWaiters(W, job.waiters.splice(0), false, { error: { code: 'rate_limited', message: 'Too many media requests.' } });
          } else if (res.status >= 500) {
            resolveMediaWaiters(W, job.waiters.splice(0), false, { error: { code: 'fetch_failed', message: 'Media could not be loaded.' } });
          } else {
            // Strict non-oracle null for 401/403/404/413/415/422.
            resolveMediaWaiters(W, job.waiters.splice(0), true, { result: null });
          }
          return;
        }
        const mime = String(res.headers.get('content-type') || '').split(';')[0].trim().toLowerCase();
        const cl = Number(res.headers.get('content-length'));
        if (!MEDIA_MIMES.has(mime) || (Number.isFinite(cl) && cl > MEDIA_MAX_ITEM)) {
          try { job.ac.abort(); } catch (_e) { /* ignore */ }
          resolveMediaWaiters(W, job.waiters.splice(0), true, { result: null });
          return;
        }
        const buf = await res.arrayBuffer();
        if (stale() || !buf || buf.byteLength <= 0 || buf.byteLength > MEDIA_MAX_ITEM) {
          resolveMediaWaiters(W, job.waiters.splice(0), true, { result: null });
          return;
        }
        if (!W.mediaSeenIds) W.mediaSeenIds = new Set();
        W.mediaSeenIds.add(job.mediaId);
        const liveWaiters = job.waiters.splice(0).filter((w) => w.port && W.port === w.port);
        for (let i = 0; i < liveWaiters.length; i++) {
          const w = liveWaiters[i];
          const outBuf = i === liveWaiters.length - 1 ? buf : buf.slice(0);
          w.port.postMessage({ type: 'lw:call-result', id: w.callId, ok: true, result: { buf: outBuf, mime } }, [outBuf]);
        }
      } catch (e) {
        if (job.aborted || (e && e.name === 'AbortError')) {
          resolveMediaWaiters(W, job.waiters.splice(0), true, { result: null });
        } else {
          const code = !isWidgetConnected(W) ? 'offline' : 'fetch_failed';
          const msg = code === 'offline' ? 'Lyra is offline.' : 'Media could not be loaded.';
          resolveMediaWaiters(W, job.waiters.splice(0), false, { error: { code, message: msg } });
        }
      } finally {
        if (W.mediaJobs && W.mediaJobs.get(job.key) === job) W.mediaJobs.delete(job.key);
        if ((W.mediaGen || 0) === job.mediaGen) {
          W.mediaActive = Math.max(0, (W.mediaActive || 0) - 1);
          drainMediaQueue(W);
        }
      }
    }
    function mediaGet(W, port, m) {
      if (!mediaEligible(W)) return answer(W, port, m.id, false, { error: { code: 'not_allowed', message: 'Widget media is not available.' } });
      const size = m.size === 'thumb' || m.size === 'view' ? m.size : null;
      if (!size) return answer(W, port, m.id, false, { error: { code: 'bad_size', message: 'Media size must be "thumb" or "view".' } });
      const mediaId = normMediaId(m.mediaId);
      if (!mediaId) return answer(W, port, m.id, true, { result: null });
      if (!host.connected()) return answer(W, port, m.id, false, { error: { code: 'offline', message: 'Lyra is offline.' } });
      if (!W.mediaJobs) W.mediaJobs = new Map();
      if (!W.mediaQueue) W.mediaQueue = [];
      const k = mediaId + ':' + size;
      const existing = W.mediaJobs.get(k);
      if (existing && !existing.aborted) {
        existing.waiters.push({ port, callId: m.id });
        return;
      }
      if ((W.mediaActive || 0) >= MEDIA_CONC && W.mediaQueue.length >= MEDIA_QUEUE_MAX) {
        return answer(W, port, m.id, false, { error: { code: 'busy', message: 'Too many media requests in flight.' } });
      }
      const job = {
        key: k, mediaId, size,
        ac: new AbortController(),
        gen: W.gen, mediaGen: W.mediaGen || 0, sessGen: curSessionGen(),
        startRev: W.mediaRev || 0,
        revokeSeq: (W.mediaRevokeSeq && W.mediaRevokeSeq.get(mediaId)) || 0,
        started: false, aborted: false,
        waiters: [{ port, callId: m.id }],
      };
      W.mediaJobs.set(k, job);
      if ((W.mediaActive || 0) < MEDIA_CONC) runMediaJob(W, job);
      else W.mediaQueue.push(job);
    }
    async function mediaOpen(W, port, m) {
      let settled = false;
      const settleOk = () => {
        if (settled) return;
        settled = true;
        answer(W, port, m.id, true, { result: true });
      };
      const fail = (code, message) => {
        if (settled) return;
        settled = true;
        answer(W, port, m.id, false, { error: { code, message } });
      };
      if (!mediaEligible(W)) return fail('not_allowed', 'Widget media is not available.');
      if (W.minimized) return fail('minimized', 'Restore the widget to open images.');
      if (!cardVisible(W)) return fail('cancelled', 'Widget is no longer visible.');
      if (document.activeElement !== W.frame || !gesture()) {
        return fail('no_gesture', 'Opening an image needs a click or a key press.');
      }
      const mediaId = normMediaId(m.mediaId);
      if (!mediaId) return fail('bad_id', 'Invalid media ID.');
      const gen = W.gen, sessGen = curSessionGen();
      const openEpoch = W.openEpoch || 0, leaveGen = leaveEpoch;
      const transportGone = () => !port || W.port !== port || W.gen !== gen || curSessionGen() !== sessGen || cards.get(W.key) !== W;
      const cancelReason = () => {
        if (W.minimized) return ['minimized', 'Restore the widget to open images.'];
        if ((W.openEpoch || 0) !== openEpoch || (!W.staged && leaveEpoch !== leaveGen) || !cardVisible(W)) {
          return ['cancelled', 'Image viewer request was cancelled.'];
        }
        return null;
      };
      const abortIfNeeded = () => {
        if (settled || transportGone()) return true;
        const cr = cancelReason();
        if (cr) { fail(cr[0], cr[1]); return true; }
        return false;
      };
      const req = {
        cancel(code, message) {
          if (transportGone()) { settled = true; return; }
          fail(code, message);
        },
      };
      if (!W.pendingOpens) W.pendingOpens = new Set();
      W.pendingOpens.add(req);
      try {
        let manifest;
        try {
          manifest = await ensureMediaManifest(W, false);
          if (abortIfNeeded()) return;
          if (!manifest || !manifest.some((it) => it.id === mediaId)) {
            manifest = await ensureMediaManifest(W, true);
            if (abortIfNeeded()) return;
          }
        } catch (_e) {
          if (!abortIfNeeded()) fail('not_found', 'Image is not attached to this widget.');
          return;
        }
        const byId = new Map((manifest || []).map((it) => [it.id, it]));
        if (!byId.has(mediaId)) return fail('not_found', 'Image is not attached to this widget.');
        const alt0 = typeof m.alt === 'string' ? m.alt.slice(0, 300) : '';
        const rawEntries = [];
        const seenIds = new Set();
        if (m.gallery === true) {
          for (const it of manifest) {
            if (rawEntries.length >= 32) break;
            if (!seenIds.has(it.id)) {
              seenIds.add(it.id);
              rawEntries.push({ id: it.id, alt: it.id === mediaId && alt0 ? alt0 : '' });
            }
          }
        } else if (Array.isArray(m.gallery) && m.gallery.length) {
          for (const g of m.gallery) {
            if (rawEntries.length >= 32) break;
            const gid = g && typeof g === 'object' ? normMediaId(g.id) : normMediaId(g);
            if (!gid || !byId.has(gid) || seenIds.has(gid)) continue;
            seenIds.add(gid);
            const ga = g && typeof g === 'object' && typeof g.alt === 'string' ? g.alt.slice(0, 300) : '';
            rawEntries.push({ id: gid, alt: ga || (gid === mediaId ? alt0 : '') });
          }
          if (!seenIds.has(mediaId)) rawEntries.unshift({ id: mediaId, alt: alt0 });
        } else {
          rawEntries.push({ id: mediaId, alt: alt0 });
        }
        let pop;
        try { pop = await loadImgPop(); } catch (_e) { pop = null; }
        if (abortIfNeeded()) return;
        if (!pop || typeof pop.open !== 'function') return fail('load_failed', 'Image viewer is unavailable.');
        // Re-check against latest manifest in case a revoke arrived while loading imgpop.
        const activeEntries = rawEntries.filter((e) => !W.mediaIdSet || W.mediaIdSet.has(e.id));
        const startIndex = activeEntries.findIndex((e) => e.id === mediaId);
        if (startIndex < 0) return fail('not_found', 'Image is no longer attached to this widget.');
        const guest = viewerIsGuest();
        const qView = 'view=1' + (guest ? '&passive=1' : '');
        const qThumb = 'thumb=1' + (guest ? '&passive=1' : '');
        const items = activeEntries.map((e) => {
          const meta = byId.get(e.id);
          const base = `/api/v1/messages/${W.mid}/widget/media/${e.id}`;
          return {
            src: `${base}?${qView}`,
            thumbSrc: `${base}?${qThumb}`,
            alt: e.alt || (meta && meta.filename) || '',
            href: guest ? false : base,
            trigger: W.frame,
          };
        });
        if (abortIfNeeded()) return;
        if (lightboxOwner && lightboxOwner.dlg && lightboxOwner.onClose) {
          lightboxOwner.dlg.removeEventListener('close', lightboxOwner.onClose);
        }
        lightboxOwner = null;
        const opened = pop.open(items[startIndex].src, { items, index: startIndex, trigger: W.frame });
        if (!opened) return fail('load_failed', 'Could not open image viewer.');
        const dlg = document.getElementById('imgpop-dialog');
        const seq = ++lightboxSeq;
        const onClose = () => {
          if (!lightboxOwner || lightboxOwner.seq !== seq) return;
          const owner = lightboxOwner;
          lightboxOwner = null;
          if (owner.W.port === owner.port && owner.W.frame && owner.W.frame.isConnected && cardVisible(owner.W)) {
            try { owner.W.frame.focus({ preventScroll: true }); } catch (_e) { try { owner.W.frame.focus(); } catch (_e2) { /* ignore */ } }
            try { owner.port.postMessage({ type: 'lw:media-lightbox-closed' }); } catch (_e) { /* closed */ }
          } else if (cardVisible(owner.W)) {
            const fb = owner.W.expanded ? fullViewFocusTarget(owner.W) : owner.W.box;
            if (fb && typeof fb.focus === 'function') fb.focus({ preventScroll: true });
          }
        };
        lightboxOwner = { W, port, ids: new Set(activeEntries.map((e) => e.id)), seq, dlg, onClose };
        if (dlg) dlg.addEventListener('close', onClose, { once: true });
        settleOk();
      } finally {
        if (W.pendingOpens) W.pendingOpens.delete(req);
      }
    }

    function allowZoomMsg(W) {
      const t = Date.now(), q = (W.zoomHits || (W.zoomHits = []));
      while (q.length && t - q[0] >= 1000) q.shift();
      if (q.length >= 10) return false;
      q.push(t);
      return true;
    }

    function onPort(W, m, port) {
      if (!m || typeof m.type !== 'string' || refused(W, m, port)) return;
      if (m.type === 'lw:ready') {
        W.ready = true;
        clearTimeout(W.readyTimer);
        W.failed = false;
        W.follows = 0;
        if (W.problem === UPDATING) W.problem = null;      // the new version is running: act again
        W.card.dataset.state = 'ready';
        if (W.embeddedAudioId) audioMod?.syncPlayer(W);
        syncFrameComments(W);
        paint(W);
        if (W.pendingFrameFocus) {
          W.pendingFrameFocus = false;
          if ((W.expanded || W.floating) && !W.minimized && !isInlinePreview(W) && !activeMenuW
              && document.activeElement === W.card
              && !document.querySelector('dialog[open], #imgpop-dialog[open], .atrium-pop')) {
            enterFrame(W, { body: true });
          }
        } else if (host.standalone && !host.isPhone() && document.activeElement === document.body) enterFrame(W, { body: true });   // keys work at once
      } else if (m.type === 'lw:resize') {
        if (!W.minimized) size(W, Number(m.height) || 0);
      } else if (m.type === 'lw:act') {
        if (W.minimized) { if (W.port) W.port.postMessage({ type: 'lw:act-result', id: m.id, ok: false, error: { code: 'minimized', message: 'Restore the widget to act.' } }); return; }
        act(W, m);
      } else if (m.type === 'lw:chat-send') {
        chatSend(W, m);
      } else if (m.type === 'lw:chat-list') {
        chatList(W, m);
      } else if (m.type === 'lw:records') {
        recordsCall(W, m);
      } else if (m.type === 'lw:host') {
        hostCall(W, port, m);
      } else if (m.type === 'lw:storage') {
        storageCall(W, port, m);
      } else if (m.type === 'lw:island') {
        islandCall(W, port, m);
      } else if (m.type === 'lw:watch-read') {
        watchReadCall(W, port, m);
      } else if (m.type === 'lw:watch-sub') {
        watchSubCall(W, port, m);
      } else if (m.type === 'lw:watch-unsub') {
        watchUnsubCall(W, m);
      } else if (m.type === 'lw:avatars') {
        if (faceSource(W)) faces(W, m); else answer(W, W.port, m.id, true, { result: {} });
      } else if (m.type === 'lw:audio-present' || m.type === 'lw:audio-play' || m.type === 'lw:audio-pause' || m.type === 'lw:audio-seek') {
        if (W.minimized && m.type === 'lw:audio-play') { answer(W, port, m.id, false, { error: { code: 'minimized', message: 'Restore the widget to play audio.' } }); return; }
        audioCall(W, port, m);
      } else if (m.type === 'lw:media-get') {
        mediaGet(W, port, m);
      } else if (m.type === 'lw:media-list') {
        mediaList(W, port, m);
      } else if (m.type === 'lw:media-open') {
        mediaOpen(W, port, m);
      } else if (m.type === 'lw:files-pick' || m.type === 'lw:files-recent' || m.type === 'lw:files-reopen'
        || m.type === 'lw:files-list' || m.type === 'lw:files-stat' || m.type === 'lw:files-read-text'
        || m.type === 'lw:files-read-slice' || m.type === 'lw:files-close') {
        filesCall(W, port, m);
      } else if (m.type === 'lw:hdf5-open' || m.type === 'lw:hdf5-list' || m.type === 'lw:hdf5-meta'
        || m.type === 'lw:hdf5-slice' || m.type === 'lw:hdf5-close') {
        hdf5Call(W, port, m);
      } else if (m.type === 'lw:hotkey' && typeof m.key === 'string' && /^[0-9]$/.test(m.key)) {
        if ((W.floating || W.expanded) && !W.dockMode && !W.minimized && !isNarrowPhone()
            && W === focusedWidget && (document.activeElement === W.frame || W.frameFocused) && gesture()
            && !(W.captureKeys && W.captureKeys.has(m.key))
            && typeof host.atrium === 'function') {
          host.atrium('hotkey', m.key);
        }
      } else if (m.type === 'lw:input' || m.type === 'lw:agent-stop') {
        // Task #561: a key or a press in a frame activates the board as well. Stop is never questioned.
        const via = m.type === 'lw:input' ? m.via : 'stop';
        if (via === 'unsaved' || via === 'saved') W.unsaved = via === 'unsaved';
        else if (via === 'stays' || via === 'goes') W.leaving?.(via === 'goes');
        else if (via === 'hover' || via === 'tap' || via === 'leave') {
          if (typeof host.agentChalk === 'function' && host.agentWatch?.() && W.frame && !W.minimized) {
            if (via === 'leave') host.agentChalk('leave');
            else if (Number.isFinite(m.x) && Number.isFinite(m.y)) {
              const r = W.frame.getBoundingClientRect(), s = r.width / (W.frame.offsetWidth || 1);
              host.agentChalk(via, { x: r.left + s * m.x, y: r.top + s * m.y });
            }
          }
        } else if (via === 'undo') {
          if (gesture()) {
            if (typeof host.agentChalk === 'function' && host.agentWatch?.()) host.agentChalk('undo');
            if (typeof host.agentInput === 'function') host.agentInput('key', W.card);
            unlock(W);
          }
        } else if (typeof host.agentInput === 'function' && (via === 'stop' || via === 'move'
            || ((via === 'key' || via === 'press') && gesture()))) {
          host.agentInput(via, W.card);
          if (via === 'key' || via === 'press') unlock(W);
        }
      } else if (m.type === 'lw:views' || m.type === 'lw:picture' || m.type === 'lw:key-result') {
        W.viewAsks?.get(m.id)?.(m);
      } else if (m.type === 'lw:moved') {
        if (Array.isArray(m.boxes)) W.moved?.(m.boxes.filter((b) => Array.isArray(b) && VIEW_ID.test(b[0])).map(([id, box]) => [id, rectOf(box)]));
        else if (rectOf(m.slid) && Array.isArray(m.inside)) W.moved?.([], m.slid, m.inside.slice(0, 40));
      } else if (m.type === 'lw:capture-keys') {
        const next = new Set();
        if (Array.isArray(m.keys)) {
          for (let i = 0; i < m.keys.length && i < 64; i++) {
            const k = m.keys[i];
            if (typeof k === 'string' && k.length === 1 && k >= '0' && k <= '9') next.add(k);
          }
        }
        W.captureKeys = next.size ? next : null;
      } else if (m.type === 'lw:activate') {
        const allowed = m.via === 'pointer' ? (document.activeElement === W.frame || gesture()) : (document.activeElement === W.frame);
        if (!document.querySelector('dialog[open], #imgpop-dialog[open]') && allowed) {
          if (isDesktopWindowCard(W)) activateWidgetWindow(W, { fromFrame: true, preserveFrame: true });
          else if (focusedWidget) setFocusedWidget(null);
        }
      } else if (m.type === 'lw:close-shortcut') {
        if (!isNarrowPhone() && !host.isPhone() && gesture()
            && !activeTrack && !activeMenuW && !(liveMenu && liveMenu.el && liveMenu.el.isConnected)
            && !document.querySelector('dialog[open], #imgpop-dialog[open], .atrium-pop, .ctx-menu:not([hidden]):not(.lw-sel-menu), .lw-sel-menu:popover-open')) {
          if (W === focusedWidget && isDesktopWindowCard(W)
              && (document.activeElement === W.frame || W.frameFocused)
              && !otherPopoverOpen(W)) {
            closeFocusedWidget(W);
          } else if (!isDesktopWindowCard(focusedWidget) && lastClosedWidget
              && document.activeElement === W.frame && !otherPopoverOpen(null)) {
            reopenLastClosedWidget();
          }
        }
      } else if (m.type === 'lw:escape') {
        if (document.querySelector('#imgpop-dialog[open]')) return;
        if (activeTrack) { activeTrack(true); return; }
        if (W.minimized || host.standalone) return;   // on its own page there is nothing else to go to
        W.frameFocused = false;
        if (W.floating) {
          const t = (!W.box.hidden && W.box.isConnected && !W.dockMin) ? W.box
            : ((W.floatBtn && !W.floatBtn.hidden && isFocusableVisible(W.floatBtn)) ? W.floatBtn
            : (W.moreBtn && isFocusableVisible(W.moreBtn) ? W.moreBtn : W.box));
          if (t && typeof t.focus === 'function') t.focus({ preventScroll: true });
        } else if (W.expanded) {
          if (W.box && !W.box.hidden && W.box.isConnected && !W.body.classList.contains('is-msg')) W.box.focus({ preventScroll: true });
          else focusCardSurface(W);
        } else {
          W.box.focus();
        }
      } else if (m.type === 'lw:tab-out') {
        if ((!W.expanded && !W.floating) || W.minimized || otherPopoverOpen(W)) return;
        const dir = m.dir === -1 ? -1 : 1;
        const stops = fullViewFocusables(W);
        if (!stops.length) return;
        const idx = stops.indexOf(W.frame);
        const next = idx < 0
          ? (dir > 0 ? 0 : stops.length - 1)
          : (idx + dir + stops.length) % stops.length;
        if (W.expanded) W.fullFocusArmed = true;
        if (stops[next] === W.frame) enterFrame(W, { edge: dir > 0 ? 'first' : 'last' });
        else { W.frameFocused = false; focusFromKeyboard(stops[next]); }
      } else if (m.type === 'lw:expand') {
        if (!W.minimized && document.activeElement === W.frame && gesture()) expand(W);
      } else if (m.type === 'lw:zoom-arm' || m.type === 'lw:zoom-reset') {
        const isAltRelease = m.type === 'lw:zoom-arm' && m.on === false && m.altReleased === true;
        if (W.minimized && !isAltRelease) return;
        if (!port || W.port !== port || !W.card || !W.card.isConnected || !W.frame || ((W.floating && W.dockMode) && !isAltRelease)) return;
        if (!isAltRelease && typeof host.canViewportZoom === 'function' && !host.canViewportZoom()) return;
        const isActiveDisarm = m.type === 'lw:zoom-arm' && m.on === false && (!!W.zoomArmed || isAltRelease);
        if (!isActiveDisarm && !allowZoomMsg(W)) return;
        if (m.type === 'lw:zoom-arm') {
          if (typeof m.on !== 'boolean') return;
          W.zoomArmed = m.on;
          if (typeof host.setZoomArm === 'function') host.setZoomArm(m.on, { altReleased: m.altReleased === true });
        } else {
          W.zoomArmed = false;
          if (typeof host.setZoomArm === 'function') host.setZoomArm(false);
          if (typeof host.resetViewportZoom === 'function') host.resetViewportZoom();
        }
      } else if (m.type === 'lw:space-arm') {
        // Task #440: Space held in a zoomed widget that leaves Space alone pans the board (as lw:zoom-arm/lw:pan-start).
        if (!port || W.port !== port) return;
        if (m.on === true) {
          if (W.minimized || !W.card || !W.card.isConnected || !W.frame || (W.floating && W.dockMode)) return;
          if (!isZoomed() || (typeof host.canViewportZoom === 'function' && !host.canViewportZoom())) return;
          W.spaceArmed = spaceArmVZ(true, { frame: W.frame }) === true;
        } else if (W.spaceArmed) {
          W.spaceArmed = false;
          spaceArmVZ(false, { frame: W.frame, keyup: m.keyup === true });
        }
      } else if (m.type === 'lw:pan-start') {
        if (W.minimized || !port || W.port !== port || !W.card || !W.card.isConnected || !W.frame || (W.floating && W.dockMode)) return;
        if (!isZoomed() || (typeof host.canViewportZoom === 'function' && !host.canViewportZoom())) return;
        if (panW && panW !== W) endCardPan(panW, true);
        if (typeof host.beginExternalPan === 'function' && host.beginExternalPan((cancelled) => clearPanCard(W, !!cancelled && panW === W))) {
          panW = W;
          W.card.classList.add('is-lw-panning');
        }
      } else if (m.type === 'lw:pan-move') {
        if (!port || W.port !== port || panW !== W) return;
        if (!Number.isFinite(m.dx) || !Number.isFinite(m.dy)) return;
        if (typeof host.moveExternalPan === 'function') host.moveExternalPan(m.dx, m.dy);
      } else if (m.type === 'lw:pan-end') {
        if (!port || W.port !== port || panW !== W) return;
        endCardPan(W, m.cancel === true, true);
      } else if (m.type === 'lw:local') {
        try { const raw = JSON.stringify(m.data); if (raw && raw.length <= LOCAL_MAX) W.local = JSON.parse(raw); } catch (_e) { /* ignore */ }
      } else if (m.type === 'lw:announce') {
        if (W.minimized) return;
        const now = Date.now();
        if (!W.lastAnnounce || now - W.lastAnnounce > 2000) { W.lastAnnounce = now; announce(String(m.text || '').slice(0, 200)); }
      } else if (m.type === 'lw:select') {
        if (!port || W.port !== port || !W.frame || !W.frame.isConnected || W.minimized) return;
        if (m.hasSel !== true) { dismissSelUI(W); return; }
        if (document.activeElement !== W.frame || !gesture()) return;
        const ctx = sanitizeWidgetSelect(W, m);
        if (!ctx) { dismissSelUI(W); return; }
        W.pendingSelection = ctx;
        ensureCommentBridge().then(() => {
          if (W.pendingSelection !== ctx) return;
          W.pendingSelection = null;
          if (W.port !== port || !W.frame || !W.frame.isConnected || W.minimized) return;
          if (!canCommentWidget(W)) { dismissSelUI(W); return; }
          if (host.isPhone() && W.expanded) {
            const ui = controllerForWidget(W);
            if (ui && typeof ui.showWidgetPill === 'function' && document.activeElement === W.frame) {
              selPill = { widget: W, ui };
              ui.showWidgetPill(ctx, true);
            }
          } else if (!host.isPhone()) {
            showSelBtn(W, ctx);
          }
        });
      } else if (m.type === 'lw:select-menu') {
        if (!port || W.port !== port || !W.frame || !W.frame.isConnected || W.minimized) return;
        if (host.isPhone() || document.activeElement !== W.frame || !gesture()) return;
        const ctx = sanitizeWidgetSelect(W, m);
        const pt = framePointToPage(W, m.x, m.y);
        if (!ctx || !pt) return;
        ensureCommentBridge().then(() => {
          if (W.port !== port || !W.frame || !W.frame.isConnected || W.minimized) return;
          showSelMenu(W, ctx, pt.x, pt.y);
        });
      } else if (m.type === 'lw:comment-open') {
        if (!port || W.port !== port || !W.frame || !W.frame.isConnected || W.minimized) return;
        if (document.activeElement !== W.frame || !gesture() || !Array.isArray(m.ids) || !W.commentNumToTid) return;
        const tids = [];
        for (const rawId of m.ids) {
          if (!Number.isSafeInteger(rawId)) continue;
          const tid = W.commentNumToTid.get(rawId);
          if (tid != null && !tids.includes(tid)) tids.push(tid);
        }
        if (!tids.length) return;
        const pt = framePointToPage(W, m.x, m.y);
        const rect = pt ? { left: pt.x, right: pt.x, top: pt.y, bottom: pt.y } : null;
        openWidgetCommentList(W, tids, W.commentBtn || W.box, rect);
      } else if (m.type === 'lw:comments-at') {
        if (!port || W.port !== port || !W.commentNumToTid || !m.states || typeof m.states !== 'object') return;
        const next = new Map();
        for (const [k, v] of Object.entries(m.states)) {
          const n = Number(k);
          if (!Number.isSafeInteger(n) || (v !== 'shown' && v !== 'hidden' && v !== 'missing')) continue;
          const tid = W.commentNumToTid.get(n);
          if (tid != null) next.set(tid, v);
        }
        W.commentStates = next;
        if (commentsMod && typeof commentsMod.refreshWidgetStatus === 'function') commentsMod.refreshWidgetStatus(W.mid);
        if (W.standaloneComments && typeof W.standaloneComments.refreshWidgetStatus === 'function') W.standaloneComments.refreshWidgetStatus(W.mid);
      } else if (m.type === 'lw:error') {
        W.errors = (W.errors || 0) + 1;

      }
    }

    function isInlineCard(W) {
      return !host.standalone && !!(W && W.card && !W.expanded && !W.floating && !W.staged && !W.minimized);
    }
    function isPhoneCard(W) {
      return isInlineCard(W) && isNarrowPhone() && !collapsed.has(W.key);
    }
    function isInlinePreview(W) {
      return isPhoneCard(W);
    }
    function openPhoneCard(W, triggerEl) {
      if (!W || !W.card || !cardLiveConnected(W) || W.env.supported === false) return;
      if (W.failed) {
        if (!W.failRetry) return;
        W.failed = false;
        W.failText = '';
        W.failRetry = false;
        W.follows = 0;
        W.body.classList.remove('is-msg');
        W.body.replaceChildren();
      }
      expand(W, { triggerEl: triggerEl || W.phoneOpen });
    }
    function syncPhoneCard(W) {
      if (!W || !W.phoneCard) return;
      const w = W.m.widget, live = w.mode === 'live', ended = isEnded(W);
      const rawSum = shownSummary(W);
      const fallback = live
        ? (ended ? 'Ended live widget · Tap to view' : 'Interactive live widget · Tap to open')
        : 'Interactive widget · Tap to open';
      W.phoneSum.textContent = rawSum || fallback;
      W.phoneSum.classList.toggle('is-fallback', !rawSum || !!W.summaryUnknown);

      let meta = '', metaBad = false;
      const unsupported = W.env.supported === false;
      if (unsupported) {
        meta = `${W.env.orgName || 'This org'} runs an older Lyra without widgets.`;
      } else if (W.failed) {
        meta = W.failText || "This widget didn't start.";
        metaBad = true;
      } else if (W.remote && !trusted.has(trustKey(W))) {
        meta = `From ${W.env.orgName || 'a joined org'} · Runs sandboxed when opened`;
      } else if (w.has_audio) {
        meta = 'Includes audio';
      }
      W.phoneMeta.textContent = meta;
      W.phoneMeta.hidden = !meta;
      W.phoneMeta.classList.toggle('is-bad', metaBad);

      const canOpen = !unsupported && (!W.failed || !!W.failRetry);
      W.phoneOpen.hidden = !canOpen;
      W.phoneOpen.classList.toggle('is-retry', !!(W.failed && W.failRetry));
      const openText = (W.failed && W.failRetry) ? 'Retry' : 'Open';
      if (W.phoneOpenLbl.textContent !== openText) W.phoneOpenLbl.textContent = openText;
      W.phoneOpen.setAttribute('aria-label', `${openText} ${widgetDisplayName(W) || w.title || 'widget'}`);
      W.phoneCard.classList.toggle('is-inert', !canOpen);
    }
    function clearPhoneInlineBody(W) {
      if (W.frame || W.loading || W.shell) teardownFrame(W);
      W.contentH = 0;
      W.capped = null;
      W.body.style.height = '';
      if (!W.failed) {
        W.body.classList.remove('is-msg');
        W.body.replaceChildren();
      }
    }
    function syncInlinePreview(W) {
      if (!W || !W.card || !W.box) return;
      const phoneCard = isPhoneCard(W);
      const prevPreview = W.inPreview;
      W.inPreview = phoneCard;
      W.card.classList.toggle('is-phone-preview', phoneCard);
      W.card.classList.toggle('is-phone-card', phoneCard);
      if (phoneCard) {
        if (W.phoneCard) {
          W.phoneCard.hidden = false;
          syncPhoneCard(W);
        }
        if (W.phoneOpen) W.phoneOpen.classList.add('lw-showall');
        W.box.hidden = true;
        W.body.style.height = '';
        if (W.more) {
          W.more.remove();
          W.more = null;
        }
        W.showAllBtn = (W.phoneOpen && !W.phoneOpen.hidden) ? W.phoneOpen : null;
        W.card.dataset.state = (W.failed || W.env.supported === false) ? 'error' : 'card';
        if (W.port && prevPreview !== phoneCard) postViewport(W);
        syncStripPlacement(W);
        return;
      }
      const hadPhoneFocus = !!(document.activeElement && W.phoneCard && W.phoneCard.contains(document.activeElement));
      if (W.phoneCard) W.phoneCard.hidden = true;
      if (W.phoneOpen) W.phoneOpen.classList.remove('lw-showall');
      if (W.showAllBtn === W.phoneOpen) W.showAllBtn = null;
      if (hadPhoneFocus && W.card && W.card.isConnected && !W.expanded) {
        syncHeaderChrome(W);
        const fb = isFocusableVisible(W.expandBtn) ? W.expandBtn : (isFocusableVisible(W.moreBtn) ? W.moreBtn : null);
        if (fb) fb.focus({ preventScroll: true });
      }
      W.box.hidden = collapsed.has(W.key);
      if (W.frame) {
        W.frame.removeAttribute('tabindex');
        W.frame.removeAttribute('aria-hidden');
        W.frame.removeAttribute('scrolling');
        W.frame.inert = false;
      }
      if (W.port && prevPreview !== phoneCard) postViewport(W);
      const wantMore = isInlineCard(W) && !collapsed.has(W.key) && !W.failed
        && W.card.dataset.state !== 'trust' && W.card.dataset.state !== 'error'
        && !!W.capped;
      if (wantMore) {
        if (!W.more || !W.more.isConnected) {
          W.showAllBtn = el('button', { type: 'button', class: 'lw-showall ctl-face', onclick: () => expand(W) },
            ico('expand', 14), 'Show all');
          W.more = el('div', { class: 'lw-more' }, W.showAllBtn);
          W.box.append(W.more);
        }
      } else if (W.more) {
        const hadMoreFocus = !!(document.activeElement && W.more.contains(document.activeElement));
        W.more.remove();
        W.more = null;
        W.showAllBtn = null;
        if (hadMoreFocus && W.card && W.card.isConnected && !W.expanded) {
          syncHeaderChrome(W);
          const fb = isFocusableVisible(W.expandBtn) ? W.expandBtn : (isFocusableVisible(W.moreBtn) ? W.moreBtn : null);
          if (fb) fb.focus({ preventScroll: true });
        }
      }
      syncStripPlacement(W);
    }

    function resetInlineSize(W) {
      const r = W.inlineSize;
      if (!r) return;
      clearTimeout(r.timer);
      if (r.ro) r.ro.disconnect();
      W.inlineSize = null;
    }

    // Track requests, not the interpolated frame rect. A width or cap change starts a new layout.
    function inlineSize(W, h, width, limit) {
      let r = W.inlineSize;
      let shown = Math.max(96, Math.min(h, limit)), capped = h > limit;
      if (!r || Math.abs(width - r.width) > 1 || limit !== r.limit) {
        resetInlineSize(W);
        r = W.inlineSize = { width, limit, capped, shown, turns: [] };
      }
      const now = performance.now();
      if (capped !== r.capped) {
        if (!capped && !r.pin) r.echo = h;
        // Only a return to the cap is feedback. A quick expand then collapse must shrink.
        if (capped && now - r.flip <= 1000) r.pin = true;
        r.flip = now;
        r.capped = capped;
      }
      const dir = Math.sign(shown - r.shown);
      if (dir && r.dir && dir !== r.dir && !r.hold) {
        r.turns = r.turns.filter(t => now - t <= 800);
        r.turns.push(now);
        if (r.turns.length >= 3) r.hold = Math.max(shown, r.shown);
      }
      if (dir) r.dir = dir;
      r.shown = shown;
      if (r.pin || r.hold) {
        // A deduplicated widget may never send another height when its column changes.
        if (!r.ro && typeof ResizeObserver === 'function') {
          r.ro = new ResizeObserver(() => {
            if (W.inlineSize === r && Math.abs(W.card.getBoundingClientRect().width - r.width) > 1) size(W, W.contentH);
          });
          r.ro.observe(W.card);
        }
        clearTimeout(r.timer);
        r.timer = setTimeout(() => {
          if (W.inlineSize !== r) return;
          resetInlineSize(W);
          // Deliver a final shrink, but never replay the cap-dependent reading that started the loop.
          if (h !== r.echo || !r.pin) size(W, h);
        }, r.pin ? 1500 : 600);
        if (r.pin) return { shown: limit, capped: true };
        shown = r.hold = Math.max(shown, r.hold);
      }
      return { shown, capped };
    }

    function size(W, h) {
      if (host.standalone) return;
      if (!W.frame || !Number.isFinite(h) || h <= 0) return;
      // R5 (#3216): a stage height (full view, float) never becomes the inline content height snapInline() returns to.
      if (W.expanded || W.floating) { fit(W); return; }
      W.contentH = h;
      const before = W.card.getBoundingClientRect();
      const { shown, capped } = inlineSize(W, h, before.width, heightCap());
      W.frame.style.height = shown + 'px';
      W.body.style.height = shown + 'px';
      if (capped !== !!W.capped) {
        W.capped = capped;
        postViewport(W);
      }
      syncInlinePreview(W);
      // Keep the reader in place when a widget above them changes height (browsers without scroll anchoring).
      const box = host.messagesBox();
      if (box && !CSS.supports('overflow-anchor', 'auto')) {
        const after = W.card.getBoundingClientRect(), top = box.getBoundingClientRect().top;
        if (before.bottom <= top + 1) box.scrollTop += after.height - before.height;
      }
    }

    function unload(W) {
      if (!W.frame && !W.loading) return;            // R6: a load still out counts against the cap, so it can be cancelled
      if (W.unsaved) return;                         // Task #561: an agent led to another view, and the viewer's text waits here
      if (W.frame) W.body.style.height = W.body.offsetHeight + 'px';    // hold the space in unscaled layout px
      teardownFrame(W);
      W.card.dataset.state = 'unmounted';
      W.body.replaceChildren(el('div', { class: 'lw-skel', 'aria-hidden': 'true' }));
    }
    // keepChat: a hot swap hands the lines that came while it staged to the frame it builds next.
    // Task #440: hand a widget frame's Space to the board's zoom (lazy viewport-zoom.js; app.js stays untouched).
    function spaceArmVZ(on, opts) {
      const vz = root.LyraViewportZoom;
      return vz && typeof vz.setExternalSpaceArm === 'function' ? vz.setExternalSpaceArm(on, opts) : false;
    }
    function dropSpaceArm(W) {
      if (!W || !W.spaceArmed) return;
      W.spaceArmed = false;
      spaceArmVZ(false, { frame: W.frame });
    }
    function teardownFrame(W, keepChat) {
      resetInlineSize(W);
      dropSpaceArm(W);
      clearTimeout(W.readyTimer); clearTimeout(W.slowTimer);
      dismissSelUI(W);
      W.commentStates = null;
      W.captureKeys = null;
      W.unsaved = W.locked = false;
      W.moved?.(null);
      W.moved = null;
      W.pendingFrameFocus = false;
      W.frameFocused = false;
      W.sendGatePending = false;
      if (hdf5Mod) hdf5Mod.onFrameTeardown(W);
      if (filesMod) {
        const fRes = filesMod.onFrameTeardown(W);
        if (fRes && fRes.hadLocalRead) W.local = null;
      }
      if (W.islandCalls) { W.lineSent = false; W.islandCalls = null; host.atrium('line', { mid: W.mid, gone: true }); }
      clearWidgetWatches(W);
      if (W.filesBar && !W.filesBar.hidden) { W.filesBar.hidden = true; W.filesBar.replaceChildren(); }
      if (panW === W) endCardPan(W, true);
      if (W.zoomArmed) {
        W.zoomArmed = false;
        if (typeof host.setZoomArm === 'function') host.setZoomArm(false);
      }
      W.zoomHits = null;
      abortAllMedia(W);
      if (W.pendingOpens) W.pendingOpens.clear();
      closeWidgetLightbox(W);
      W.mediaSeenIds = null;
      if (W.port) { try { W.port.close(); } catch (_e) { /* closed */ } }
      if (W.embeddedAudioId) {
        W.embeddedAudioId = null;
        audioMod?.syncPlayer(W);
      }
      W.port = null; W.ready = false; W.booted = false; W.html = null; W.swapToken = null; W.faces = null; W.faceIds = null;
      W.chatRecovering = false;
      W.chatRecoverAgain = false;
      W.chatGapPending = false;
      if (!keepChat) {
        W.chatQueue = null;
        W.chatRecoverQueue = null;
      } else if (W.chatRecoverQueue && W.chatRecoverQueue.length) {
        W.chatQueue = (W.chatQueue || []).concat(W.chatRecoverQueue);
        W.chatRecoverQueue = null;
      }
      dropShell(W);
      if (W.frame) W.frame.remove();
      W.frame = null;
      W.gen = (W.gen || 0) + 1;
      W.loading = false;
      mountedOrder = mountedOrder.filter((x) => x !== W);
    }
    async function filesCall(W, port, m) {
      const fail = (code, message) => answer(W, port, m.id, false, { error: { code, message } });
      if (!filesEligible(W)) return fail('not_allowed', 'Local files are not available on this widget.');
      if (m.type === 'lw:files-pick' || m.type === 'lw:files-reopen') {
        if (W.minimized) return fail('minimized', 'Restore the widget to open local files.');
        if (document.activeElement !== W.frame || !gesture()) {
          return fail('no_gesture', 'Opening a file needs a click or a key press.');
        }
      }
      const gen = W.gen, acct0 = curAccountGen();
      const stale = () => !port || W.port !== port || W.gen !== gen || cards.get(W.key) !== W
        || curAccountGen() !== acct0 || !filesEligible(W);
      let mod;
      try { mod = await loadFiles(); }
      catch (_e) { if (!stale()) fail('read_failed', 'Could not load local file bridge.'); return; }
      if (stale() || !mod) {
        if (port && W.port === port && W.gen === gen && !filesEligible(W)) fail('not_allowed', 'Local files are not available on this widget.');
        return;
      }
      mod.handle(W, port, m);
    }
    async function hdf5Call(W, port, m) {
      const fail = (code, message) => answer(W, port, m.id, false, { error: { code, message } });
      if (!filesEligible(W)) return fail('not_allowed', 'HDF5 reading is not available on this widget.');
      const gen = W.gen, acct0 = curAccountGen();
      const stale = () => !port || W.port !== port || W.gen !== gen || cards.get(W.key) !== W
        || curAccountGen() !== acct0 || !filesEligible(W);
      let mod;
      try { mod = await loadHdf5(); }
      catch (_e) { if (!stale()) fail('read_failed', 'Could not load HDF5 reader.'); return; }
      if (stale() || !mod) {
        if (port && W.port === port && W.gen === gen && !filesEligible(W)) fail('not_allowed', 'HDF5 reading is not available on this widget.');
        return;
      }
      mod.handle(W, port, m);
    }
    async function audioCall(W, port, m) {
      const fail = (code, message) => answer(W, port, m.id, false, { error: { code, message } });
      if (!audioEligible(W)) return fail('not_allowed', 'Audio is not available on this widget.');
      const assetId = posInt(m.assetId);
      if (!assetId) return fail('bad_asset_id', 'Invalid audio asset ID.');
      if (m.type === 'lw:audio-play' && (document.activeElement !== W.frame || !gesture())) {
        return fail('no_gesture', 'Playback needs a click or a key press.');
      }
      const gen = W.gen, acctGen = typeof host.accountGen === 'function' ? host.accountGen() : 0;
      const stale = () => !port || W.port !== port || W.gen !== gen || cards.get(W.key) !== W
        || (typeof host.accountGen === 'function' && host.accountGen() !== acctGen);
      let mod;
      try { mod = await loadAudio(); }
      catch (_e) { if (!stale()) fail('load_failed', 'Could not load audio player.'); return; }
      if (stale() || !mod) return;
      try {
        let res;
        if (m.type === 'lw:audio-present') {
          // This is a display preference for one loaded asset. The host still owns the audio.
          W.embeddedAudioId = m.embedded === true && W.state?.viewer?.kind === 'owner'
            && !W.state.is_guest_author && !W.m.widget.is_guest_author ? assetId : null;
          res = await mod.present(W, assetId);
        }
        else if (m.type === 'lw:audio-play') res = await mod.play(W, assetId, { at: m.at });
        else if (m.type === 'lw:audio-pause') res = mod.pause(W, assetId);
        else res = mod.seek(W, assetId, Number(m.seconds));
        if (stale()) return;
        if (res && res.ok === false) fail(res.code || 'audio_error', 'Audio request failed.');
        else answer(W, port, m.id, true, { result: res && res.state ? res.state : null });
      } catch (_e) {
        if (!stale()) fail('audio_error', 'Audio request failed.');
      }
    }
    async function openAudioStorage(W) {
      if (!audioEligible(W)) return;
      const acctGen = typeof host.accountGen === 'function' ? host.accountGen() : 0;
      let mod;
      try { mod = await loadAudio(); } catch (_e) { host.toast?.('Could not load audio storage.'); return; }
      if (!mod || (typeof host.accountGen === 'function' && host.accountGen() !== acctGen)) return;
      mod.openCacheDialog(W);
    }

    function teardown(W, forget) {
      if (W.renameAbort) { try { W.renameAbort.abort(); } catch (_e) {} W.renameAbort = null; }
      if (activeMenuW === W) closeMenus();
      if (W.dialogs) closeDialogs(W);
      if (W.stopTrack) W.stopTrack(true);
      if (W.expanded) { W.returnToFloat = false; collapseFull(W, false); }
      if (W.staged && forget) { closeRuntime(W.key, { silent: true, fromTeardown: true }); return; }
      if (W.floating) dock(W, false, false);
      if (W.stageInline) {
        stopStageInline(W);
        W.stageInline = false;
        if (W.card) { W.card.classList.remove('is-stage-inline', 'is-clipped-out'); W.card.remove(); }
        if (W.inlineAnchor) { W.inlineAnchor._lw = null; W.inlineAnchor = null; }
        maybeRemoveStage();
      }
      clearTimeout(W.freshTimer);
      if (W.onDocKey) document.removeEventListener('keydown', W.onDocKey, true);
      teardownFrame(W);
      const obsNode = anchorNodeOf(W);
      if (obsNode && W.obs) { W.obs.near.unobserve(obsNode); W.obs.far.unobserve(obsNode); W.obs.seen.unobserve(obsNode); }
      if (W.card) W.card._lw = null;
      if (forget) {
        clearLastClosedWidget({ key: W.key });
        if (audioMod) audioMod.detachWidget(W.key, true);
        W.mediaManifest = null; W.mediaIds = null; W.mediaIdSet = null; W.mediaRevokeSeq = null;
        cards.delete(W.key);
      }
    }

    function reload(W) {
      if (isPhoneCard(W)) { openPhoneCard(W); return; }
      teardownFrame(W);
      W.failed = false;
      W.failText = '';
      W.failRetry = false;
      W.follows = 0;
      W.body.replaceChildren();
      paint(W);
      load(W);
    }

    let overlayA11ySeq = 0;
    function showFailure(W, text, retry) {
      const wasCardFocus = !!(W.card && document.activeElement === W.card);
      teardownFrame(W);
      W.failed = true;
      W.failText = text;
      W.failRetry = !!retry;
      W.card.dataset.state = 'error';
      W.body.classList.add('is-msg');
      const msgId = 'lw-dead-msg-' + (++overlayA11ySeq);
      W.body.replaceChildren(el('div', { class: 'lw-dead', tabindex: '-1', role: 'region', 'aria-label': 'Widget error', 'aria-describedby': msgId }, el('span', { id: msgId, text }),
        el('span', { class: 'lw-btns' }, retry ? el('button', { type: 'button', class: 'quiet ctl-face', onclick: () => reload(W) }, 'Reload') : null,
          el('button', { type: 'button', class: 'quiet ctl-face', onclick: () => toggleText(W, true) }, 'View as text'))));
      syncInlinePreview(W);
      paint(W);
      if (wasCardFocus) focusOverlaySurface(W);
    }

    function showTrust(W, savedFocus) {
      const wasCardFocus = !!(W.card && document.activeElement === W.card);
      const wantFocus = savedFocus !== undefined ? savedFocus : captureBoxFocus(W);
      W.pendingFrameFocus = false;
      W.card.dataset.state = 'trust';
      W.body.style.height = '';
      W.body.classList.add('is-msg');
      const org = W.env.orgName || 'a joined org';
      const tid = 'lw-trust-' + (++overlayA11ySeq);
      const titleId = tid + '-h', sumId = tid + '-s', noteId = tid + '-n';
      W.body.replaceChildren(el('div', { class: 'lw-trust', tabindex: '-1', role: 'region', 'aria-labelledby': titleId, 'aria-describedby': `${sumId} ${noteId}` },
        el('b', { id: titleId, text: `Widget from ${org}` }),
        (W.trustSum = el('span', { id: sumId, class: 'lw-trust-sum' + (W.summaryUnknown ? ' muted' : ''),
          text: shownSummary(W) })),
        el('span', { id: noteId, class: 'muted', text: 'It runs sandboxed: no network, no access to your Lyra session.' }),
        el('span', { class: 'lw-btns' }, el('button', { type: 'button', class: 'lw-run ctl-face', onclick: () => {
          const hadFocus = !!(document.activeElement && W.box && W.box.contains(document.activeElement));
          trusted.add(trustKey(W));
          if (hadFocus && W.box && typeof W.box.focus === 'function') W.box.focus({ preventScroll: true });
          W.body.replaceChildren();
          load(W);
        } }, 'Run widget'),
          W.summaryUnknown ? el('button', { type: 'button', class: 'quiet lw-retry ctl-face', onclick: () => retrySummary(W) }, 'Retry') : null,
          el('button', { type: 'button', class: 'quiet lw-text-btn ctl-face', onclick: () => toggleText(W, true) }, 'View as text'))));
      syncInlinePreview(W);
      if (wantFocus) restoreTrustFocus(W, wantFocus);
      else if (wasCardFocus) focusOverlaySurface(W);
    }

    async function retrySummary(W) {
      const gen = W.gen;
      let st = null;
      try { st = await fetchState(W); } catch (_e) { st = null; }
      if (cards.get(W.key) !== W || gen !== W.gen || W.card.dataset.state !== 'trust') return;
      if (!st) { if (W.trustSum) W.trustSum.textContent = 'Still unavailable. Try again later.'; return; }
      const prevFocus = captureBoxFocus(W);
      seenRev(W, st.rev);
      if (st.bundle_sha256 && st.bundle_sha256 !== W.sha) adopt(W, st.bundle_sha256);    // moved on again: still gated
      noteSummary(W, st.summary, st.rev, { skipTrustRender: true });
      showTrust(W, prevFocus);
    }

    function toggleText(W, show) {
      const on = show === undefined ? W.text.hidden : show;
      W.text.hidden = !on;
      paintText(W);
      fit(W);                                        // R3: full view and float give the frame what the text view leaves
    }
    // The text view says what the card says now: the current summary (or that it could not be loaded), then the
    // author's text without the summary the server appended when the message was sent.
    function paintText(W) {
      if (!W.text || W.text.hidden) return;
      const author = authorText(W.m);
      W.text.replaceChildren(el('p', { class: 'lw-text-sum' + (W.summaryUnknown ? ' muted' : ''), text: shownSummary(W) }),
        author ? el('p', { class: 'muted', text: author }) : null);
      fit(W);                                        // a longer summary arriving live never pushes the strip out
    }

    // ---- actions ----
    async function act(W, m) {
      const port = W.port;
      const reply = (ok, extra) => port && W.port === port && port.postMessage(Object.assign({ type: 'lw:act-result', id: m.id, ok }, extra));
      const fail = (code, message) => reply(false, { error: { code, message } });
      const st = frameState(W);                       // the revision this frame has shown, not one it has not seen
      if (!st || W.m.widget.mode !== 'live') return fail('static', 'This widget takes no actions.');
      if (W.swapToken || W.frameSha !== W.sha) {
        W.problem = UPDATING;
        paint(W);
        return fail('updating', UPDATING);
      }
      if (st.ended) return fail('ended', 'This widget has ended.');
      if (!isWidgetConnected(W)) return fail('offline', W.remote ? `${W.env.orgName || 'This org'} is offline.` : 'Lyra is offline.');
      // The click happened in this frame: it holds focus. (The bridge also checks the frame's own user activation.)
      if (document.activeElement !== W.frame || !gesture()) return fail('no_gesture', 'Actions need a click or a key press.');
      if (W.sending || W.sendGatePending || (W.receipt && W.receipt.status === 'pending')) return fail('busy', 'The last action is still on its way.');
      if (typeof m.name !== 'string' || !/^[A-Za-z0-9_.-]{1,64}$/.test(m.name)) return fail('not_allowed', 'Unknown action.');
      if (filesMod && filesMod.needsSendApproval(W)) {
        const gen0 = W.gen;
        W.sendGatePending = true;
        let approved = false;
        try {
          approved = await filesMod.requestSendApproval(W, {
            kind: 'act',
            action: m.name,
            payload: m.payload == null ? {} : m.payload,
            quiet: !!(st.quiet_actions || (W.quietEvent && W.quietEvent.quiet_actions) || W.m.widget.quiet_actions),
          });
        } finally {
          W.sendGatePending = false;
        }
        if (W.port !== port || W.gen !== gen0 || cards.get(W.key) !== W) return;
        if (!approved) return fail('denied', 'Sending was not approved.');
        if (W.swapToken || W.frameSha !== W.sha) { W.problem = UPDATING; paint(W); return fail('updating', UPDATING); }
        const stNow = frameState(W);
        if (!stNow || stNow.ended) return fail('ended', 'This widget has ended.');
        if (!isWidgetConnected(W)) return fail('offline', W.remote ? `${W.env.orgName || 'This org'} is offline.` : 'Lyra is offline.');
      }
      W.sending = m.name;
      W.settled = false;
      W.problem = null;
      paint(W);
      try {
        const res = await W.api('POST', `/api/v1/messages/${W.mid}/widget/actions`,
          { expected_rev: st.rev, action: m.name, payload: m.payload == null ? {} : m.payload, client_action_id: String(m.id).slice(0, 128) });
        W.sending = null;
        if (mergeReceipt(W, res.action)) W.dismissed = null;
        armSlow(W);
        paint(W);
        reply(true, { result: { action_id: res.action.id, status: res.action.status } });
        // The controller may have answered before this 202 arrived: read the settled receipt.
        if (W.settled || res.action.status !== 'pending') refresh(W);
      } catch (e) {
        W.sending = null;
        const cur = cards.get(W.key);
        if (cur === W && W.port === port && W.staged && isRevokedError(e)) { fail('revoked', 'Access to this widget was revoked.'); closeRuntime(W.key, { purgeAudio: !W.remote, revoked: true, reason: 'revoked' }); return; }
        if (cur && cur.staged && isRevokedError(e)) { fail('revoked', 'Access to this widget was revoked.'); refresh(cur); return; }
        const code = errorCode(e);
        const map = { stale_rev: ['stale_rev', 'The widget changed. Try again.'], action_busy: ['busy', 'Your last action is still pending.'],
          widget_ended: ['ended', 'This widget has ended.'], widget_action_rate: ['rate_limited', 'Too many actions. Wait a few seconds.'],
          guest_agent_disabled: ['not_allowed', 'You can’t act on this widget.'], not_member: ['not_allowed', 'You can’t act on this widget.'],
          controller_unavailable: ['not_allowed', `${controllerName(W)} can’t take actions right now.`],
          bot_offline: ['offline', "The widget's bot is offline."],
          bot_managed: ['not_allowed', 'Public state is currently managed by an active widget bot.'],
          widget_state_too_large: ['too_large', 'That action is too large.'] };
        const [c, text] = map[code] || ['rejected', errorText(e, 'The action was not sent.')];
        W.fresh = false;
        clearTimeout(W.freshTimer);
        W.problem = text;
        paint(W);
        fail(c, text);
        if (code === 'stale_rev') refresh(W);
      }
    }

    function armSlow(W) {
      clearTimeout(W.slowTimer);
      W.slow = false;
      if (W.receipt && W.receipt.status === 'pending') {
        const age = Date.now() / 1000 - (W.receipt.created_at || Date.now() / 1000);
        W.slowTimer = setTimeout(() => { W.slow = true; paint(W); }, Math.max(0, SLOW_MS - age * 1000));
      }
    }

    async function withdraw(W) {
      const r = W.receipt;
      if (!r || r.status !== 'pending') return;
      try {
        const res = await W.api('DELETE', `/api/v1/messages/${W.mid}/widget/actions/${r.id}`);
        W.receipt = res.action;
      } catch (e) {
        W.problem = errorCode(e) === 'already_resolved' ? null : errorText(e, 'Could not withdraw the action.');
      }
      armSlow(W);
      paint(W);
      refresh(W);
    }

    // Coalesced: one read in flight per widget; a newer event while it runs asks for one more.
    async function refresh(W) {
      if (W.refreshing) { W.again = true; return; }
      W.refreshing = true;
      try {
        do {
          W.again = false;
          const gen = W.gen, botSeq0 = W.botSeq || 0, listSeq0 = W.listSeq || 0;
          let st;
          try { st = await fetchState(W); } catch (e) {
            const cur = cards.get(W.key);
            if (cur !== W) {
              if (cur && cur.staged && isRevokedError(e)) refresh(cur);
              return;
            }
            if (W.gen !== gen) {
              if (cur.staged && isRevokedError(e)) W.again = true;
              continue;
            }
            if (W.staged) {
              if (isRevokedError(e)) {
                closeRuntime(W.key, { purgeAudio: !W.remote, revoked: true, reason: 'revoked' });
                return;
              }
              W.reconnecting = true;
              if (W.card) paint(W);
              notifyRuntimes();
            }
            if (host.standalone && W.again) continue; // A reconnect queued a fresh read while this one stalled.
            break;
          }
          if (cards.get(W.key) !== W) return;
          if (W.reconnecting) { W.reconnecting = false; notifyRuntimes(); }
          // Superseded: the frame was replaced or a joined org's widget re-gated since this read left, or a newer
          // revision or digest is already known. Nothing from it is committed (the newer read or the swap owns it).
          if (gen !== W.gen || behind(W, st.rev, st.bundle_sha256)) continue;
          seenRev(W, st.rev);
          st = noteBotState(W, st, botSeq0);
          // With no frame (asking to run, unloaded, failed) the digest moves with the summary: the approval names both.
          if (!W.frame && st.bundle_sha256) adopt(W, st.bundle_sha256);
          noteSummary(W, st.summary, st.rev);
          if (W.m && W.m.widget && 'quick_listed' in st && listSeq0 === (W.listSeq || 0)) {
            W.m.widget.quick_listed = !!st.quick_listed;         // paint() below shows it
            W.m.widget.can_quick_list = !W.remote && !!st.can_quick_list;
          }
          const prev = W.receipt;
          if (mergeReceipt(W, st.my_action) && st.my_action.status === 'applied' && (!prev || prev.status !== 'applied' || prev.id !== st.my_action.id)) {
            W.fresh = true;
            clearTimeout(W.freshTimer);
            W.freshTimer = setTimeout(() => { W.fresh = false; paint(W); }, APPLIED_MS);
          }
          armSlow(W);
          if (!W.state || st.rev >= W.state.rev) {                  // never step back to an older revision
            W.state = st;
            if (W.m && W.m.widget && 'can_reopen' in st) W.m.widget.can_reopen = Boolean(st.can_reopen);
            W.updatedAt = st.updated_at;
            syncMediaManifest(W, st.media_ids, st.media, st.rev);
            if (st.ended) audioMod?.syncPlayer(W);
            if (st.ended && W.staged) {
              closeRuntime(W.key, { ended: true, reason: 'ended' });
              return;
            }
            // New HTML: the swap stages it with its own state. The running frame only hears state for its bundle.
            if (W.frame && st.bundle_sha256 && st.bundle_sha256 !== W.frameSha) { if (!W.swapToken) swap(W, st.bundle_sha256); }
            else if (gen === W.gen) postState(W);
          }
          paint(W);
          if (activeMenuW === W && activeMenuSync) activeMenuSync(st);
        } while (W.again);
      } finally {
        W.refreshing = false;
      }
    }

    async function refetchWidgetName(W) {
      if (!W || W.scope !== 'local' || W.remote) return;
      const seq = (W.renameSeq = (W.renameSeq || 0) + 1);
      if (W.renameAbort) { try { W.renameAbort.abort(); } catch (_e) {} }
      const ctl = new AbortController();
      W.renameAbort = ctl;
      const sess0 = curSessionGen(), acct0 = curAccountGen();
      try {
        const st = await host.api('GET', `/api/v1/messages/${W.mid}/widget`, undefined, ctl.signal);
        if (!st || seq !== W.renameSeq || curSessionGen() !== sess0 || curAccountGen() !== acct0 || cards.get(W.key) !== W) return;
        const custom = 'custom_name' in st ? (st.custom_name || null) : null;
        const shown = st.display_name || custom || widgetAuthoredTitle(W);
        const canRen = 'can_rename' in st ? Boolean(st.can_rename) : Boolean(W.m && W.m.widget && W.m.widget.can_rename);
        if (W.m && W.m.widget) {
          W.m.widget.custom_name = custom;
          W.m.widget.display_name = shown;
          W.m.widget.can_rename = canRen;
        }
        if (W.state) {
          W.state = Object.assign({}, W.state, { custom_name: custom, display_name: shown, can_rename: canRen });
        }
        syncWidgetDisplayName(W);
        notifyRuntimes();
        if (W.dialogs && W.dialogs.hist && W.dialogs.hist.dlg && W.dialogs.hist.dlg.open) W.dialogs.hist.restart();
        if (typeof host.onWidgetMetaChange === 'function') {
          host.onWidgetMetaChange(convOf(W), W.mid, { custom_name: custom, display_name: shown, can_rename: canRen, fromEvent: true });
        }
      } catch (_e) { /* ignored: reconciled on next load */ } finally {
        if (W.renameAbort === ctl) W.renameAbort = null;
      }
    }

    function onEvent(type, d, scope) {
      const evScope = scope || 'local';
      if (type === 'message_state') {
        if (d && d.state === 'cancelled') {
          const cMid = posInt(Number(d.id ?? d.message_id));
          if (cMid) {
            const cKey = key(evScope, cMid);
            clearLastClosedWidget({ key: cKey });
            if (pendingLaunches.has(cKey)) pendingLaunches.get(cKey).stale = true;
            const Wc = cards.get(cKey);
            if (Wc) {
              if (Wc.m) Wc.m = Object.assign({}, Wc.m, { state: 'cancelled' });
              if (Wc.state) Wc.state = Object.assign({}, Wc.state, { cancelled: true });
            }
            if (evScope === 'local') refreshWatchMatching(cMid);
            // Only forward to an already-loaded, rendered Atrium bar (never eagerly lazy-load atrium.js on empty Atrium).
            if (evScope === 'local' && root.LyraAtrium && typeof document !== 'undefined' && document.getElementById('atrium-line')
                && typeof host.atrium === 'function' && host.atrium('can', true)) {
              host.atrium('widget', { message_id: cMid, cancelled: true });
            }
          }
        }
        return;
      }
      if (type === 'comment') {
        const pMid = posInt(Number(d && d.parent_message_id));
        if (pMid) {
          const Wc = cards.get(key(evScope, pMid));
          if (Wc && Wc.card && Wc.card.isConnected) fetchWidgetComments(Wc);
        }
        return;
      }
      const evId = posInt(Number(d.message_id));
      const evKey = evId ? key(evScope, evId) : null;
      if (evKey && pendingLaunches.has(evKey)) pendingLaunches.get(evKey).stale = true;   // Task #447: news while its state is read
      if (type === 'widget_lease') {
        if (evScope === 'local' && root.LyraWidgetEditor && typeof root.LyraWidgetEditor.onLeaseEvent === 'function') {
          root.LyraWidgetEditor.onLeaseEvent(d);
        }
        const Wl = evKey ? cards.get(evKey) : null;
        if (Wl && Wl.state) {
          Wl.state.edit_lease = d.action === 'released' ? null
            : { holder: d.holder || null, expires_at: d.expires_at || null, scope: d.scope || null };
        }
        return;
      }
      // Task #437: someone changed this widget's records. Its code, state and revision are the same: tell the frame, only.
      // (It also carries `ended`, which here only describes the widget: entries of a closed one can still be deleted.)
      if (type === 'widget' && d.record_op) {
        const Wr = evKey ? cards.get(evKey) : null;
        if (Wr) noteRecords(Wr, d.records_rev);
        return;
      }
      if (type === 'widget' && typeof d.quick_listed === 'boolean') {     // Task #456: nothing else about the widget changed
        if (evScope !== 'local') return;
        noteQuickListed(evId, d.quick_listed, Number(d.conversation_id));
        if (liveMenu && liveMenu.convId === Number(d.conversation_id)) liveMenu.reload();
        return;
      }
      if (type === 'widget' && evScope === 'local' && root.LyraWidgetEditor && typeof root.LyraWidgetEditor.onWidgetUpdate === 'function') {
        root.LyraWidgetEditor.onWidgetUpdate(d);
      }
      if (type === 'widget' && d.ended && evKey) {
        clearLastClosedWidget({ key: evKey, onlyStagedOrFloat: true });
        const tok = pendingLaunches.get(evKey);
        if (tok) {
          tok.ended = true;
          pendingLaunches.delete(evKey);
          notifyRuntimes();
        }
      }
      if (type === 'widget' && evScope === 'local' && evId) {
        refreshWatchMatching(evId);
      }
      const W = evKey ? cards.get(evKey) : cards.get(key(evScope, d.message_id));
      if (!W) return;
      if (type === 'widget') {
        if (typeof d.is_guest_author === 'boolean') {
          const r = Number(d.rev) || 0;
          if (!W.authorEvent || !(r < W.authorEvent.rev)) W.authorEvent = { id: d.author_principal_id, guest: d.is_guest_author, rev: r };
          if (hdf5Mod && !filesEligible(W)) hdf5Mod.terminateWidget(W);
          if (filesMod && !filesEligible(W)) filesMod.revokeOpenHandles(W);
          if (!watchOn(W)) clearWidgetWatches(W);
          if (W.card) paintAuthor(W);
        }
        if ('last_edited_by' in d) {
          const r = Number(d.rev) || 0;
          if (!W.editEvent || !(r < W.editEvent.rev)) W.editEvent = { by: d.last_edited_by || null, at: d.last_edited_at || null, rev: r };
          if (W.card) paintEdited(W);
        }
        // Task #366: a collaborator change keeps the revision; read the state so can_edit_state follows without a reload.
        if (d.collaborators_changed) { refresh(W); if (W.dialogs && W.dialogs.collab) W.dialogs.collab.reload(); }
        // Task #368: the bot's lifecycle (issue, offline, reconnect, expiry, revoke) arrives at the same revision.
        if ('bot' in d) {
          const beforeKey = botKey(botOf(W));
          if (noteBotEvent(W, d)) {
            const qe = Object.assign({}, W.quietEvent || {}, {
              rev: Number(d.rev) || 0,
              seq: Number.isSafeInteger(d.bot_event_seq) ? d.bot_event_seq : (W.botEventSeq || 0),
            });
            const patch = { bot: W.bot, bot_event_seq: W.botEventSeq || 0 };
            if (typeof d.quiet_actions === 'boolean') qe.quiet_actions = patch.quiet_actions = d.quiet_actions;
            if (typeof d.allow_collab_with_bot === 'boolean') qe.allow_collab_with_bot = patch.allow_collab_with_bot = d.allow_collab_with_bot;
            if (Number.isSafeInteger(d.quiet_action_count)) qe.quiet_action_count = patch.quiet_action_count = d.quiet_action_count;
            W.quietEvent = qe;
            if (W.state) W.state = Object.assign({}, W.state, patch);
            if (W.card) paint(W);
            if (d.bot_lifecycle === true || beforeKey !== botKey(botOf(W))) {
              W.botLifeSeq = (W.botLifeSeq || 0) + 1;
              if (W.dialogs && W.dialogs.bot && W.dialogs.bot.dlg.open) W.dialogs.bot.reload(true);
            }
          } else if (d.bot_lifecycle === true && W.dialogs && W.dialogs.bot && W.dialogs.bot.dlg.open) {
            if (!Number.isSafeInteger(d.bot_event_seq) || d.bot_event_seq > W.dialogs.bot.loadedSeq()) {
              W.botLifeSeq = (W.botLifeSeq || 0) + 1;
              W.dialogs.bot.reload(true);
            }
          }
        }
        if (d.reopened) {
          const wasEnded = isEnded(W);
          W.ended = false;
          if (W.m && W.m.widget) W.m.widget.ended = false;
          if (W.state) { W.state.ended = false; W.state.can_reopen = false; }
          W.failed = false;
          seenRev(W, d.rev);
          if (wasEnded && !collapsed.has(W.key)) reload(W);
          else {
            if (W.card) paint(W);
            refresh(W);
          }
          return;
        }
        if (d.ended) {
          W.ended = true;
          if (W.staged) {
            closeRuntime(W.key, { ended: true, reason: 'ended' });
            return;
          }
          if (audioMod) audioMod.onWidgetEnded(W.key);
          if (activeMenuW === W) closeMenus();
          if (W.dialogs && W.dialogs.bot && W.dialogs.bot.dlg.open) W.dialogs.bot.dlg.close();   // Task #368: no bot to manage
        }
        // Task #381 (Claude Lock #4 / Peter #5): rename SSE carries IDs + rev only (no name) and does not bump rev.
        // Handle BEFORE the same-rev drop below and refetch masked projections without remounting the frame.
        if (d.renamed && W.scope === 'local' && !W.remote) {
          refetchWidgetName(W);
          if (!d.ended) return;
        }
        // An event older than what the card knows (a replay after a newer read, or before a digest a 409 named)
        // changes neither the summary nor the digest: a swap never adopts a digest without its own summary.
        const old = behind(W, d.rev, d.bundle_sha256);
        seenRev(W, d.rev);
        if (!old) noteSummary(W, d.summary, d.rev, { skipTrustRender: !!(W.remote && d.bundle_sha256 && d.bundle_sha256 !== W.sha) });
        if (!old && Array.isArray(d.media_ids)) syncMediaManifest(W, d.media_ids, null, d.rev);
        if (!old && d.bundle_sha256 && d.bundle_sha256 !== W.sha) {
          if (W.dialogs && W.dialogs.hist) W.dialogs.hist.restart();
          swap(W, d.bundle_sha256);
          if (W.swapToken || W.remote) return;       // the swap reads the state itself (a second read would chase 409s)
        }
        if (W.state && d.rev <= W.state.rev && !d.ended) return;
        if (!W.frame && !W.strip) return;
        if (inlinePublic(W, d)) return;
        refresh(W);
      } else if (type === 'widget_action') {
        // Only our own receipt changes what we show (the transcript row is the board's). An action may settle before
        // its 202 arrives: while one is being sent, any settlement is read.
        if (W.sending) { W.settled = true; refresh(W); }
        else if (W.receipt && W.receipt.id === d.action_id) refresh(W);
      } else if (type === 'widget_chat') {
        pushChat(W, chatLine(W, d));            // Task #356: a silent line, to a running frame only (never a turn)
      }
    }

    // Task #368: a bot's PATCH carries its public state inline. With nothing private to this viewer, the same digest, and no
    // receipt of ours being settled, it is applied in memory and posted to the frame without another state read.
    function inlinePublic(W, d) {
      const st = W.state;
      if (d.public === undefined || !st || d.ended || W.m.widget.has_private || st.private != null) return false;
      if (!(Number(d.rev) > Number(st.rev)) || (d.bundle_sha256 && d.bundle_sha256 !== W.sha) || W.swapToken || W.sending) return false;
      if (Number.isSafeInteger(d.bot_event_seq) && d.bot_event_seq < botFloor(W)) return false;
      const r = W.receipt, settled = [].concat(d.acked_actions || [], d.rejected_actions || []);
      if (r && settled.includes(r.id)) return false;
      const next = Object.assign({}, st, { rev: d.rev, public: d.public, updated_at: Math.floor(Date.now() / 1000) });
      if (typeof d.summary === 'string') next.summary = d.summary;
      if ('bot' in d) next.bot = d.bot || null;
      if (Number.isSafeInteger(d.bot_event_seq)) next.bot_event_seq = d.bot_event_seq;
      if (typeof d.quiet_actions === 'boolean') next.quiet_actions = d.quiet_actions;
      if (typeof d.allow_collab_with_bot === 'boolean') next.allow_collab_with_bot = d.allow_collab_with_bot;
      if (Number.isSafeInteger(d.quiet_action_count)) next.quiet_action_count = d.quiet_action_count;
      if (Array.isArray(d.media_ids)) { next.media_ids = d.media_ids; delete next.media; }
      for (const f of ['last_edited_by', 'last_edited_by_kind', 'last_edited_by_bot_label', 'last_edited_at']) if (f in d) next[f] = d[f];
      W.state = next;
      W.updatedAt = next.updated_at;
      if (W.frame) postState(W);
      paint(W);
      return true;
    }

    function refreshScope(scope) {
      if (!scope) return;
      for (const [k, tok] of pendingLaunches) if (k.startsWith(scope + ':')) tok.stale = true;
      for (const W of Array.from(cards.values())) {
        if (!W.staged || W.scope !== scope) continue;
        if (W.card) paint(W);
        refresh(W);
        fetchWidgetComments(W);
        if (W.port && chatOn(W)) recoverChat(W);
      }
    }
    function refreshStaged() {
      for (const tok of pendingLaunches.values()) tok.stale = true;
      refreshAllWatches();
      for (const W of Array.from(cards.values())) {
        if (!W.staged || W.remote) continue;
        if (W.card) paint(W);
        refresh(W);
        fetchWidgetComments(W);
        if (W.port && chatOn(W)) recoverChat(W);
        if (W.dialogs && W.dialogs.bot && W.dialogs.bot.dlg.open) W.dialogs.bot.reload(true, true);
      }
    }
    function onArchiveChange() {
      if (activeMenuW && activeMenuSync) activeMenuSync();
      for (const W of Array.from(cards.values())) {
        if (W.scope === 'local' && !W.remote && W.m && W.m.widget && W.m.widget.mode === 'live' && isEnded(W)) {
          refresh(W);
        }
      }
    }
    function connection(up) {
      if (root.LyraWidgetEditor && typeof root.LyraWidgetEditor.onConnectionChange === 'function') {
        root.LyraWidgetEditor.onConnectionChange(up);
      }
      if (up) refreshAllWatches();
      for (const W of cards.values()) {
        if (W.remote) continue;
        if (W.staged) {
          paint(W);
          if (up) {
            refresh(W);
            fetchWidgetComments(W);
            if (W.port && chatOn(W)) recoverChat(W);
            if (W.dialogs && W.dialogs.bot && W.dialogs.bot.dlg.open) W.dialogs.bot.reload(true, true);
          }
          continue;
        }
        // A standalone page has no thread to refresh static cards or replay missed chat.
        if ((W.m.widget.mode !== 'live' && !host.standalone) || !cardLiveConnected(W)) continue;
        if (!up && host.standalone && W.port && chatOn(W)) W.chatGapPending = true;
        paint(W);
        if (up) {
          refresh(W);
          if (W.chatGapPending && W.port && chatOn(W)) recoverChat(W);
          if (W.dialogs && W.dialogs.bot && W.dialogs.bot.dlg.open) W.dialogs.bot.reload(true, true);
        }
      }
    }

    // Leaving a thread: staged runtimes & their audio survive intact; only non-staged cards/popovers leave.
    function leave() {
      cancelDeferredFocusRestore();
      leaveEpoch += 1;
      for (const W of cards.values()) {
        if (!W.staged) {
          W.openEpoch = (W.openEpoch || 0) + 1;
          cancelPendingOpens(W, 'cancelled', 'Image viewer request was cancelled.');
        }
      }
      if (lightboxOwner && !lightboxOwner.W.staged) closeWidgetLightbox(lightboxOwner.W);
      if (panW && !panW.staged) endCardPan(panW, true);
      for (const W of cards.values()) {
        if (!W.expanded) continue;
        W.returnToFloat = false;
        if (W.staged && isNarrowPhone()) minimizeRuntime(W, { auto: true, skipAnim: true });
        else collapseFull(W, false);
      }
      if (floatW && !floatW.staged) dock(floatW, false);
      const exempt = stagedKeys();
      if (audioMod) audioMod.stopAllPlayback('leave', exempt);
      for (const W of cards.values()) {
        if (W.staged && W.floating && W.dockMode && !W.minimized) placeFloat(W);
      }
      clearToasts();                                 // R2: no widget toast outlives the thread
      closeMenus();
      closeLiveListMenu(false);
      syncWidgetKeyShield();
    }
    // The thread is on screen again (back from another tab, the phone's list or a joined chat).
    function resume() {
      if (audioMod && typeof audioMod.resumeCards === 'function') audioMod.resumeCards(stagedKeys());
      for (const W of cards.values()) {
        if (W.stageInline) syncStageInline(W);
        if (W.staged && W.floating && W.dockMode && !W.minimized) placeFloat(W);
      }
    }

    function clearWidgetEditorDrafts(pid) {
      if (root.LyraWidgetEditor && typeof root.LyraWidgetEditor.clearDraftsForSignOut === 'function') {
        root.LyraWidgetEditor.clearDraftsForSignOut(pid);
        return;
      }
      try {
        const pref = 'lyra.widgetEditorDraft.v1:';
        const want = pid == null ? null : encodeURIComponent(String(pid));
        const drop = [];
        for (let i = 0; i < localStorage.length; i++) {
          const k = localStorage.key(i);
          if (!k || !k.startsWith(pref)) continue;
          if (want == null) drop.push(k);
          else {
            const parts = k.slice(pref.length).split(':');
            if (parts.length >= 4 && parts[1] === want) drop.push(k);
          }
        }
        for (const k of drop) localStorage.removeItem(k);
      } catch (_e) { /* private */ }
    }
    function dropScope(scope) {
      clearLastClosedWidget({ scope });
      if (lightboxOwner && lightboxOwner.W.scope === scope) closeWidgetLightbox(lightboxOwner.W);
      if (scope === 'local') {
        clearAllWatches();
        clearWidgetEditorDrafts(viewerIdNow());
        stageSessionGen += 1;
        pendingLaunches.clear();
        pinFetches.clear();
        closeChooser();
        closeMenus();
        closeLiveListMenu(false);
        if (audioMod) audioMod.dropAccount();
      } else {
        const prefix = scope + ':';
        for (const pk of Array.from(pendingLaunches.keys())) {
          if (pk.startsWith(prefix)) pendingLaunches.delete(pk);
        }
      }
      let closedAnyStaged = false;
      for (const W of Array.from(cards.values())) {
        if (W.scope !== scope) continue;
        if (W.renameAbort) { try { W.renameAbort.abort(); } catch (_e) {} W.renameAbort = null; }
        if (W.staged) {
          closedAnyStaged = true;
          closeRuntime(W.key, { silent: true, fromTeardown: true });
        } else teardown(W, true);
      }
      if (scope === 'local') {
        if (minTrayEl) { minTrayEl.remove(); minTrayEl = null; }
        deleteFilesDbDirect(viewerIdNow());
        purgeBundles(viewerIdNow());
        maybeRemoveStage();
        notifyRuntimes();
      } else if (closedAnyStaged) {
        maybeRemoveStage();
        notifyRuntimes();
      }
      for (const k of Array.from(trusted)) if (k.startsWith(scope + ':')) trusted.delete(k);
      faceCache.delete(scope);                     // Task #356: no avatar copy outlives its scope (sign-out, removal)
      if (scope === 'local') clearToasts();          // R2: nor a widget toast
      syncWidgetKeyShield();
    }
    function onAuthPurge(pid) {
      clearWidgetEditorDrafts(pid);
      cancelDeferredFocusRestore();
      const me = viewerIdNow();
      if (pid != null && me != null && String(pid) !== String(me)) return;
      clearAllWatches();
      clearLastClosedWidget();
      if (lightboxOwner && lightboxOwner.W.scope === 'local') closeWidgetLightbox(lightboxOwner.W);
      stageSessionGen += 1;
      pendingLaunches.clear();
      pinFetches.clear();
      closeChooser();
      closeMenus();
      closeLiveListMenu(false);
      for (const W of stagedCards()) closeRuntime(W.key, { silent: true, fromTeardown: true });
      if (hdf5Mod) hdf5Mod.onAuthPurge();
      if (filesMod) {
        for (const W of cards.values()) if (W.scope === 'local') filesMod.onFrameTeardown(W);
      }
      deleteFilesDbDirect(pid);
      purgeBundles(pid);
      if (minTrayEl) { minTrayEl.remove(); minTrayEl = null; }
      maybeRemoveStage();
      syncWidgetKeyShield();
      notifyRuntimes();
    }
    function onAudioChange() {
      if (stagedCards().length) notifyRuntimes();
    }

    // ---- collapse, full view, more ----
    function toggleCollapse(W) {
      if (W.expanded) { W.returnToFloat = false; collapseFull(W, false); }
      if (W.floating) dock(W, false);
      if (collapsed.has(W.key)) collapsed.delete(W.key); else collapsed.add(W.key);
      writeCollapsed(collapsed);
      // Either way any read still out is void: a collapsed card mounts nothing, a reopened one starts afresh.
      teardownFrame(W);
      W.body.replaceChildren();
      if (collapsed.has(W.key)) W.card.dataset.state = 'collapsed';
      paint(W);
      if (!collapsed.has(W.key)) load(W);
      (host.isPhone() ? W.moreBtn : W.collapseBtn).focus();
    }

    function fullViewFocusTarget(W) {
      const tf = trustFocusTarget(W);
      if (tf) return tf;
      if (W.tl && !W.tl.hidden) return (W.returnToStage && W.staged) ? W.expandBtn : W.closeBtn;
      if (isNarrowPhone() && W.minBtn && !W.minBtn.hidden) return W.minBtn;
      return W.closeBtn;
    }
    function fullViewFocusables(W) {
      if (!W || !W.card) return [];
      const sel = 'button:not([disabled]):not([tabindex="-1"]), a[href]:not([tabindex="-1"]), input:not([disabled]):not([tabindex="-1"]), select:not([disabled]):not([tabindex="-1"]), textarea:not([disabled]):not([tabindex="-1"]), iframe:not([tabindex="-1"]), [tabindex]:not([tabindex="-1"])';
      return Array.from(W.card.querySelectorAll(sel)).filter((n) => isFocusableVisible(n) && !n.closest('.lw-menu'));
    }
    let focusRestoreGen = 0;
    let pendingFocusRaf = 0;
    function cancelDeferredFocusRestore() {
      focusRestoreGen += 1;
      if (pendingFocusRaf) {
        cancelAnimationFrame(pendingFocusRaf);
        pendingFocusRaf = 0;
      }
    }
    function scheduleDeferredFocusRestore(fn) {
      cancelDeferredFocusRestore();
      const gen = focusRestoreGen;
      pendingFocusRaf = requestAnimationFrame(() => {
        pendingFocusRaf = 0;
        if (gen !== focusRestoreGen) return;
        if (activeMenuW || document.querySelector('dialog[open], #imgpop-dialog[open]')) return;
        for (const c of cards.values()) if (c.expanded) return;
        fn();
      });
    }
    function syncFullFocusEnd(W) {
      if (!W) return;
      const hadEnd = !!W.fullFocusEnd;
      const want = !!(W.expanded && isNarrowPhone() && W.card && W.card.isConnected);
      if (want) {
        if (!W.fullFocusEnd || W.fullFocusEnd.parentNode !== W.card) {
          if (W.fullFocusEnd) W.fullFocusEnd.remove();
          W.fullFocusEnd = el('span', { class: 'sr-only', tabindex: '0', 'aria-hidden': 'true' });
          W.card.append(W.fullFocusEnd);
        } else if (W.card.lastElementChild !== W.fullFocusEnd) {
          W.card.append(W.fullFocusEnd);
        }
      } else if (W.fullFocusEnd) {
        W.fullFocusEnd.remove();
        W.fullFocusEnd = null;
      }
      if (hadEnd !== !!W.fullFocusEnd && W.port) postViewport(W);
    }
    function otherPopoverOpen(W) {
      if (activeMenuW || document.querySelector('dialog[open], #imgpop-dialog[open], .atrium-pop')) return true;
      for (const p of document.querySelectorAll(':popover-open')) {
        if (p === (W && W.card) || p.id === 'zoom-hud' || p.id === 'lyra-tip' || p.getAttribute('role') === 'tooltip' || p.classList.contains('lw-toasts') || p.classList.contains('lw-sel-btn')) continue;
        if (p.classList.contains('lw-card')) continue;
        return true;
      }
      return false;
    }
    function nextFocusStop(stops, ae, shift) {
      if (!stops.length) return -1;
      const cur = stops.indexOf(ae);
      if (cur >= 0) return (cur + (shift ? -1 : 1) + stops.length) % stops.length;
      if (ae && typeof ae.compareDocumentPosition === 'function') {
        if (!shift) {
          for (let i = 0; i < stops.length; i++) {
            if (ae.compareDocumentPosition(stops[i]) & 4) return i;
          }
        } else {
          for (let i = stops.length - 1; i >= 0; i--) {
            const pos = ae.compareDocumentPosition(stops[i]);
            if ((pos & 2) && !(pos & 16)) return i;
          }
        }
      }
      return shift ? stops.length - 1 : 0;
    }
    let widgetKeyShieldOn = false;
    function onWidgetKeyShield(ev) {
      if (ev.isComposing || ev.keyCode === 229 || activeTrack || document.querySelector('dialog[open], #imgpop-dialog[open]')) return;
      const isCloseCombo = !ev.defaultPrevented && !isNarrowPhone() && !host.isPhone()
        && !ev.altKey && !ev.ctrlKey && !ev.metaKey && !ev.shiftKey && !ev.repeat
        && (ev.code === 'Backquote' || ev.key === '`');
      if (isCloseCombo) {
        const path0 = typeof ev.composedPath === 'function' ? ev.composedPath()[0] : null;
        const t = (path0 && path0.nodeType === 1) ? path0 : (ev.target && ev.target.nodeType === 1 ? ev.target : null);
        let ae = document.activeElement;
        while (ae && ae.shadowRoot && ae.shadowRoot.activeElement) ae = ae.shadowRoot.activeElement;
        const editSel = 'input, textarea, select, [contenteditable]:not([contenteditable="false"])';
        const blockSel = '.lw-menu, .lw-dlg, .ctx-menu, .atrium-pop, .float-shell, [role="menu"], [role="listbox"], [role="combobox"]';
        const isEdit = (n) => {
          let cur = n;
          while (cur) {
            if (cur.nodeType === 1 && (cur.isContentEditable || (cur.closest && cur.closest(editSel)))) return true;
            const rn = cur.getRootNode ? cur.getRootNode() : null;
            cur = rn && rn.host ? rn.host : null;
          }
          return false;
        };
        const isBlocked = (n) => {
          let cur = n;
          while (cur) {
            if (cur.nodeType === 1 && cur.closest && cur.closest(blockSel)) return true;
            const rn = cur.getRootNode ? cur.getRootNode() : null;
            cur = rn && rn.host ? rn.host : null;
          }
          return false;
        };
        const W = focusedWidget;
        const canRun = !isEdit(t) && !isEdit(ae) && !isBlocked(t) && !isBlocked(ae) && !activeMenuW
          && !(liveMenu && liveMenu.el && liveMenu.el.isConnected)
          && !document.querySelector('.atrium-pop, .ctx-menu:not([hidden]):not(.lw-sel-menu), .lw-sel-menu:popover-open');
        if (canRun && isDesktopWindowCard(W) && !otherPopoverOpen(W)) {
          ev.preventDefault();
          ev.stopPropagation();
          closeFocusedWidget(W);
          return;
        }
        if (canRun && !isDesktopWindowCard(W) && lastClosedWidget && !otherPopoverOpen(null)) {
          ev.preventDefault();
          ev.stopPropagation();
          reopenLastClosedWidget();
          return;
        }
      }
      const isCaptureCandidate = !ev.defaultPrevented && !ev.altKey && !ev.ctrlKey && !ev.metaKey && !ev.shiftKey && !ev.repeat
        && ev.key >= '0' && ev.key <= '9'
        && !(ev.target && ev.target.closest?.('input, textarea, select, [contenteditable]:not([contenteditable="false"]), .lw-menu, .lw-dlg, [role="menu"], [role="listbox"]'));
      const fc = ev.target && ev.target.closest ? ev.target.closest('.lw-card.is-floating') : null;
      if (fc) {
        const floatCardW = fc._lw;
        if (floatCardW && floatCardW.card === fc && floatCardW.floating && !floatCardW.minimized) {
          if (isCaptureCandidate && capturesKey(ev.key)) {
            ev.preventDefault();
            ev.stopPropagation();
            return;
          }
          if (ev.key === 'Tab' && !ev.altKey && !ev.ctrlKey && !ev.metaKey && !ev.defaultPrevented
              && !ev.target.closest('.lw-menu, .lw-dlg, [role="menu"], [role="listbox"]')
              && !otherPopoverOpen(floatCardW)) {
            const stops = fullViewFocusables(floatCardW);
            ev.preventDefault();
            ev.stopPropagation();
            if (!stops.length) return;
            const next = nextFocusStop(stops, document.activeElement, ev.shiftKey);
            if (stops[next] === floatCardW.frame) {
              enterFrame(floatCardW, { edge: ev.shiftKey ? 'last' : 'first' });
            } else {
              focusFromKeyboard(stops[next]);
            }
          }
          return;
        }
      }
      let expW = null;
      for (const W of cards.values()) {
        if (!W.expanded || W.minimized || !W.card || !W.card.isConnected) continue;
        if (!expW) { expW = W; continue; }
        const wt = W.lastFocusedAt || 0;
        const et = expW.lastFocusedAt || 0;
        if (wt > et || (wt === et && W === focusedWidget)) expW = W;
      }
      if (expW) {
        if (otherPopoverOpen(expW)) return;
        if (ev.target && ev.target.closest?.('.lw-menu, .lw-dlg, [role="menu"], [role="listbox"]')) return;
        if (isCaptureCandidate && expW.card.contains(ev.target) && capturesKey(ev.key)) {
          ev.preventDefault();
          ev.stopPropagation();
          return;
        }
        if (ev.key === 'Tab' && !ev.altKey && !ev.ctrlKey && !ev.metaKey && !ev.defaultPrevented) {
          const inExp = expW.card.contains(ev.target);
          const inOverlay = !inExp && !!ev.target?.closest?.('.lw-card.is-floating, .float-shell, #comment-sheet, .lw-sel-btn, .lw-sel-menu');
          if (!inOverlay) {
            const tabW = inExp ? expW : (topVisibleWindowCard() || expW);
            const stops = fullViewFocusables(tabW);
            ev.preventDefault();
            ev.stopPropagation();
            if (!stops.length) return;
            const next = nextFocusStop(stops, document.activeElement, ev.shiftKey);
            if (tabW.expanded) tabW.fullFocusArmed = true;
            if (stops[next] === tabW.frame && (!tabW.expanded || !tabW.fullFocusEnd)) {
              enterFrame(tabW, { edge: ev.shiftKey ? 'last' : 'first' });
            } else if (stops[next] === tabW.frame) {
              stops[next].focus({ preventScroll: true });
            } else {
              focusFromKeyboard(stops[next]);
            }
            return;
          }
        }
        if (!expW.card.contains(ev.target) && !ev.target?.closest?.('.lw-card.is-floating, #zoom-hud, .lw-toasts, .float-shell, #comment-sheet, .lw-sel-btn, .lw-sel-menu') && ev.key !== 'Escape') {
          const isZoomKey = ev.key === 'Alt' || ev.key === 'Meta'
            || ((ev.key === '0' || ev.code === 'Digit0' || ev.code === 'Numpad0') && (ev.altKey || ev.metaKey) && !ev.ctrlKey && !ev.shiftKey);
          const isAtriumDigit = !ev.altKey && !ev.ctrlKey && !ev.metaKey && !ev.shiftKey && !ev.repeat
            && ev.key >= '0' && ev.key <= '9' && !capturesKey(ev.key);
          if (!isZoomKey && !isAtriumDigit) {
            ev.preventDefault();
            ev.stopPropagation();
          }
        }
        return;
      }
    }
    function syncWidgetKeyShield() {
      let want = !!lastClosedWidget;
      if (!want) {
        for (const W of cards.values()) {
          if (W.expanded || (W.floating && !W.minimized)) { want = true; break; }
        }
      }
      if (want && !widgetKeyShieldOn) {
        widgetKeyShieldOn = true;
        root.addEventListener('keydown', onWidgetKeyShield, true);
      } else if (!want && widgetKeyShieldOn) {
        widgetKeyShieldOn = false;
        root.removeEventListener('keydown', onWidgetKeyShield, true);
      }
    }
    function exitFullLayer(W) {
      W.expanded = false;
      W.autoPromotedFull = false;
      W.fullFocusArmed = false;
      W.pendingFrameFocus = false;
      syncFullFocusEnd(W);
      if (W.onDocKey) { document.removeEventListener('keydown', W.onDocKey, true); W.onDocKey = null; }
      if (W.onFullFocusIn) { document.removeEventListener('focusin', W.onFullFocusIn, true); W.onFullFocusIn = null; }
      if (W.onStageResize) {
        root.removeEventListener('resize', W.onStageResize);
        root.removeEventListener('lyra:kb', W.onStageResize);
        if (root.visualViewport) root.visualViewport.removeEventListener('resize', W.onStageResize);
        W.onStageResize = null;
      }
      if (W.card.matches(':popover-open')) {
        suppressingFocusClear++;
        try { W.card.hidePopover(); } catch (_e) { /* ignored */ }
        finally { suppressingFocusClear--; }
      }
      W.card.removeAttribute('popover');
      W.card.classList.remove('is-expanded');
      W.card.style.transform = '';
      W.card.style.transformOrigin = '';
      if (W.phoneStagedFull) {
        W.phoneStagedFull = false;
        const held = W.held;
        W.held = null;
        if (isNarrowPhone()) clearPhoneInlineBody(W);
        if (held && held.isConnected) {
          if (useStageInlineFallback(W.scope, W.remote)) {
            W.stageInline = true;
            W.inlineAnchor = el('div', { class: 'lw-inline-anchor', 'data-widget-anchor': String(W.mid) });
            W.inlineAnchor._lw = W;
            W.card.classList.add('is-stage-inline');
            held.replaceWith(W.inlineAnchor);
            observe(W, 0);
          } else {
            held.replaceWith(W.card);
            observe(W, 0);
            maybeRemoveStage();
          }
        } else {
          W.card.remove();
          maybeRemoveStage();
        }
      } else {
        W.held && W.held.remove();
        W.held = null;
      }
      if (!hasExpanded()) demoteStagedFloatsFromTopLayer();
      syncWidgetKeyShield();
    }
    function promoteExpandedToStaged(W, opts) {
      if (!W || W.staged || !canStage(W)) return false;
      if (reservedPersistentCount(W.key) >= persistentCap()) {
        openCloseChooser({
          targetTitle: widgetDisplayName(W) || ('Widget #' + W.mid),
          triggerEl: W.minBtn,
          onFreed: () => minimizeFromFullView(W, opts),
        });
        return false;
      }
      W.heldH = (W.held && W.held.offsetHeight) || heightHint(W.m && W.m.widget && W.m.widget.height_hint);
      W.placeholder = buildAtriumPlaceholder(W);
      if (W.stageInline) {
        stopStageInline(W);
        if (W.inlineAnchor && W.inlineAnchor.isConnected) {
          if (W.obs) { W.obs.near.unobserve(W.inlineAnchor); W.obs.far.unobserve(W.inlineAnchor); W.obs.seen.unobserve(W.inlineAnchor); W.obs = null; }
          W.inlineAnchor._lw = null;
          W.inlineAnchor.replaceWith(W.placeholder);
          W.inlineAnchor = null;
        } else if (W.held && W.held.isConnected) {
          W.held.replaceWith(W.placeholder);
          W.held = null;
        }
        W.stageInline = false;
        W.card.classList.remove('is-stage-inline', 'is-clipped-out');
        for (const p of ['left', 'top', 'width', 'clip-path']) W.card.style.removeProperty(p);
        if (W.held && W.held.isConnected) W.held.remove();
        W.held = null;
      } else if (W.phoneStagedFull) {
        W.phoneStagedFull = false;
        const held = W.held;
        W.held = null;
        if (held && held.isConnected) held.replaceWith(W.placeholder);
      } else {
        if (W.obs) { W.obs.near.unobserve(W.card); W.obs.far.unobserve(W.card); W.obs.seen.unobserve(W.card); W.obs = null; }
        const held = W.held;
        W.held = null;
        if (W.card.matches(':popover-open')) W.card.hidePopover();
        W.card.removeAttribute('popover');
        if (held && held.isConnected) held.replaceWith(W.placeholder);
        else if (W.card.isConnected) W.card.after(W.placeholder);
        if (supportsMoveBefore()) ensureStage().moveBefore(W.card, null);
        else ensureStage().append(W.card);
      }
      syncAllStageInline(W);
      scheduleStageInlineSync();
      pendingLaunches.delete(W.key);
      W.staged = true;
      W.floating = false;
      W.dockMode = false;
      W.dockMin = false;
      W.minimized = false;
      W.grandfathered = false;
      W.launchedAt = Date.now() + Math.random();
      if (!W.floatRect) W.floatRect = initialFloatRect(W);
      W.card.classList.add('is-staged');
      trimInlineToCap();
      if (!W.remote) ensureConvPins(convOf(W));
      return true;
    }
    function minimizeFromFullView(W, opts) {
      if (!W) return false;
      if (!W.staged) {
        if (!canStage(W)) return false;
        if (!promoteExpandedToStaged(W, opts)) return false;
      }
      return minimizeRuntime(W, opts);
    }
    function closeFromFullView(W) {
      if (!W) return;
      if (isNarrowPhone() && W.staged) {
        const hadFocus = !!(W.card && W.card.contains(document.activeElement));
        const rtKey = W.key;
        const hadPh = !!(W.placeholder && W.placeholder.isConnected);
        closeRuntime(rtKey, { reason: 'close' });
        if (hadFocus) {
          const focusBack = () => {
            const remounted = cards.get(rtKey);
            if (hadPh && remounted && remounted.showAllBtn && isFocusableVisible(remounted.showAllBtn)) {
              remounted.showAllBtn.focus({ preventScroll: true });
              return;
            }
            const a = document.activeElement;
            if (!a || a === document.body || inAtrium(a)) focusNeutral(W);
          };
          focusBack();
          scheduleDeferredFocusRestore(focusBack);
        }
        return;
      }
      if (isNarrowPhone() && !W.staged) {
        if (audioMod && typeof audioMod.pause === 'function') audioMod.pause(W);
      }
      collapseFull(W, true);
    }

    function expand(W, opts) {
      if (host.standalone) return;
      const o = opts || {};
      if (W.expanded || collapsed.has(W.key)) return;
      dismissSelUI(W);
      cancelDeferredFocusRestore();
      cancelFloatAnim(W);
      if (!W.frame && !W.staged && stagedMountedCount(W) >= cap()) {
        if (stagedCards().length) {
          openCloseChooser({
            targetTitle: (W.state && W.state.title) || W.m.widget.title,
            triggerEl: o.triggerEl || W.showAllBtn || W.expandBtn,
            onFreed: () => { if (cardLiveConnected(W) && !W.expanded && !collapsed.has(W.key)) expand(W, o); },
          });
        } else if (typeof host.toast === 'function') {
          host.toast('Close a running widget to open full view.');
        }
        return;
      }
      if (W.staged && W.minimized) {
        W.restoreExpanded = false;                   // this call opens full view itself, with its own focus options
        restoreRuntime(W.key, { skipAnim: true, focus: false });
        if (W.expanded) return;
      }
      // Full view and float never both: no reload either way. Staged cards return to the stage on close.
      const fromStage = !!W.staged;
      const fromFloat = !fromStage && !!W.floating;
      if (fromStage) {
        W.returnToFloat = false;
        W.returnToStage = !isNarrowPhone() || !!o.returnToStage;
        if (W.stopTrack) W.stopTrack(true);
        if (panW === W) endCardPan(W, true);
        W.floating = false;
        W.card.classList.remove('is-floating', 'is-dock', 'is-min', 'is-snapped', 'is-top-card', 'is-unfocused');
        for (const p of ['left', 'top', 'width', 'height', 'z-index']) W.card.style.removeProperty(p);
        unwatchComposer(W);
        if (W.dockBox) { W.dockBox.classList.remove('lw-dock-pad'); W.dockBox.style.removeProperty('--lw-dock-h'); }
        document.removeEventListener('keydown', W.onFloatKey, true);
        root.removeEventListener('resize', W.onFloatResize);
      } else {
        W.returnToFloat = fromFloat && !isNarrowPhone();
        const snapped = W.returnToFloat && snapKey === W.key;
        if (W.floating) dock(W, false, false);
        if (snapped) setSnap(W.key);
        if (W.stageInline) {
          stopStageInline(W);
          W.card.classList.remove('is-stage-inline', 'is-clipped-out');
          for (const p of ['left', 'top', 'width', 'clip-path']) W.card.style.removeProperty(p);
        }
      }
      const ae0 = document.activeElement;
      W.returnToKind = (!fromStage && isNarrowPhone() && (ae0 === W.showAllBtn || !W.expandBtn || W.expandBtn.hidden)) ? 'showall' : null;
      W.returnTo = (o.triggerEl && !inAtrium(o.triggerEl) ? o.triggerEl : null) || (ae0 && W.card.contains(ae0) ? ae0 : (isNarrowPhone() && W.showAllBtn && !W.showAllBtn.hidden ? W.showAllBtn : W.expandBtn));
      W.expanded = true;                             // R5 (#3217): first, so the load below always has room (as float)
      const heldH = !fromStage ? Math.round(W.card.offsetHeight) : 0;
      if (!fromStage) {
        W.held = el('div', { class: 'lw-held', style: `height:${heldH}px` }, ico('expand', 14), el('span', { text: 'Open in full view' }));
        if (isNarrowPhone() && !supportsMoveBefore() && !W.frame && !W.stageInline && W.card.isConnected) {
          // Task #475: on Safari (!moveBefore), stage W.card before mounting the iframe so Minimize keeps audio/state alive with zero reload.
          if (W.obs) { W.obs.near.unobserve(W.card); W.obs.far.unobserve(W.card); W.obs.seen.unobserve(W.card); W.obs = null; }
          W.phoneStagedFull = true;
          W.card.replaceWith(W.held);
          ensureStage().append(W.card);
        } else {
          const anchor = W.stageInline ? W.inlineAnchor : W.card;
          if (anchor && anchor.isConnected) { anchor.after(W.held); syncAllStageInline(W); scheduleStageInlineSync(); }
        }
      }
      if (!W.frame) { makeRoom(W, true); load(W, { initialState: o.initialState }); }
      W.card.classList.add('is-expanded');
      syncInlinePreview(W);
      syncHeaderChrome(W, { skipFocusKeep: true });
      paintDockBtn(W);
      // The same element goes to the top layer: the frame is never moved, so it never reloads.
      closeMenus();
      closeLiveListMenu(false);
      if (!o.keepAtriumOpen && document.querySelector('.atrium-pop') && typeof host.atrium === 'function') {
        try { host.atrium('close', false); } catch (_e) { /* ignored */ }
      }
      if (!isNarrowPhone()) ensureFloatsInTopLayer(W);
      W.lastFocusedAt = ++focusSeq;
      if (typeof W.card.showPopover === 'function') {
        suppressingFocusClear++;
        try {
          if (W.card.matches && W.card.matches(':popover-open')) {
            try { W.card.hidePopover(); } catch (_e) { /* ignored */ }
          }
          W.card.popover = 'manual';
          W.card.showPopover();
        } catch (_e) { /* ignored */ }
        finally { suppressingFocusClear--; }
      }
      resyncHigherTopLayerOverlays();
      if (o.focus !== false && !isNarrowPhone()) focusedWidget = W;
      syncTopStageCard();
      W.onDocKey = (ev) => {
        if (ev.defaultPrevented || activeTrack || !isCardTopmost(W) || otherPopoverOpen(W) || ev.target.closest?.('.lw-card.is-floating, .lw-menu, .lw-dlg') || document.querySelector('dialog.lw-dlg[open], #imgpop-dialog[open]')) return;
        if (ev.key === 'Escape') {
          ev.preventDefault();
          ev.stopPropagation();
          if (isNarrowPhone()) {
            if (W.staged || canStage(W)) minimizeFromFullView(W);
            else closeFromFullView(W);
          } else {
            collapseFull(W);
          }
        }
      };
      W.fullFocusArmed = o.focus !== false;
      syncFullFocusEnd(W);
      W.onFullFocusIn = (ev) => {
        if (!W.expanded || suppressingFocusClear || !isCardTopmost(W) || otherPopoverOpen(W)) return;
        if (!ev.target || ev.target.closest?.('.lw-card.is-floating, .lw-menu, .lw-dlg, .lw-toasts, .float-shell, #comment-sheet, .lw-sel-btn, .lw-sel-menu, #imgpop-dialog, #zoom-hud')) return;
        if (W.fullFocusEnd && ev.target === W.fullFocusEnd) {
          W.fullFocusArmed = true;
          const target = fullViewFocusables(W)[0] || fullViewFocusTarget(W);
          if (target && isFocusableVisible(target)) target.focus({ preventScroll: true });
          return;
        }
        if (W.card && W.card.contains(ev.target)) { W.fullFocusArmed = true; return; }
        if (!W.fullFocusArmed) return;
        if (W.card && !W.card.contains(ev.target)) {
          const target = fullViewFocusables(W)[0] || fullViewFocusTarget(W);
          if (target && isFocusableVisible(target)) target.focus({ preventScroll: true });
        }
      };
      syncWidgetKeyShield();
      document.addEventListener('keydown', W.onDocKey, true);
      document.addEventListener('focusin', W.onFullFocusIn, true);
      W.onStageResize = () => requestAnimationFrame(() => { if (W.expanded) fit(W); });
      root.addEventListener('resize', W.onStageResize);
      root.addEventListener('lyra:kb', W.onStageResize);
      if (root.visualViewport) root.visualViewport.addEventListener('resize', W.onStageResize);
      fit(W, true);
      root.dispatchEvent(new Event('lyra:top-layer-sync'));
      if (o.focus !== false) {
        if (o.preserveFrame && W.frame && W.port && W.ready) {
          W.pendingFrameFocus = false;
          enterFrame(W, { preserve: true });
        } else if (o.surfaceOnly) {
          W.pendingFrameFocus = false;
          focusCardSurface(W);
        } else {
          focusWidgetNeutral(W);
        }
      }
      if (fromStage) notifyRuntimes();
    }

    // R4 (#3203): back inline at once, without the 160 ms height transition. Shrinking from the stage over 160 ms moved the
    // peers below out of view and back, and a peer that loaded again then took this card's frame (and a draft in it).
    function snapInline(W) {
      resetInlineSize(W);
      W.body.style.transition = 'none';
      if (W.frame) W.frame.style.transition = 'none';
      W.capped = null;
      if (W.frame && W.contentH) size(W, W.contentH);
      else {
        const h = Math.min(heightHint(W.m.widget.height_hint), heightCap()) + 'px';
        W.body.style.height = h;
        if (W.frame) W.frame.style.height = h;
      }
      void W.card.offsetHeight;                      // apply the height before the transition comes back
      W.body.style.transition = '';
      if (W.frame) W.frame.style.transition = '';
      syncInlinePreview(W);
    }

    function collapseFull(W, refocus = true, opts = null) {
      if (!W.expanded) return;
      const forMinimize = !!(opts && opts.forMinimize);
      if (!forMinimize) W.restoreExpanded = false;
      dismissSelUI(W);
      cancelFloatAnim(W);
      if (panW === W) endCardPan(W, true);
      const returnKind = W.returnToKind;
      W.returnToKind = null;
      const returnFloat = !!W.returnToFloat;
      W.returnToFloat = false;
      exitFullLayer(W);
      W.frameFocused = false;
      if (W.returnToStage && W.staged && !isNarrowPhone()) {
        W.returnToStage = false;
        W.floating = true;
        W.dockMode = host.isPhone();
        W.card.classList.add('is-floating');
        W.card.classList.toggle('is-dock', W.dockMode);
        paint(W);
        paintDockBtn(W);
        bindFloatListeners(W);
        watchComposer(W);
        if (forMinimize) return;
        focusRuntime(W);
        placeFloat(W);
        fit(W, true);
        syncWidgetKeyShield();
        root.dispatchEvent(new Event('lyra:top-layer-sync'));
        if (refocus && W.card.isConnected) {
          const ret = (W.returnTo && W.card.contains(W.returnTo) && isFocusableVisible(W.returnTo)) ? W.returnTo
            : (isFocusableVisible(W.expandBtn) ? W.expandBtn : W.moreBtn);
          if (ret === W.frame) enterFrame(W, { preserve: true });
          else if (ret && typeof ret.focus === 'function') ret.focus({ preventScroll: true });
        }
        return;
      }
      if (returnFloat && !W.staged && !isNarrowPhone() && !isEnded(W) && cardLiveConnected(W)) {
        float(W, { focus: false });
        if (refocus && W.card.isConnected) {
          const ret = (W.returnTo && W.card.contains(W.returnTo) && isFocusableVisible(W.returnTo)) ? W.returnTo
            : (isFocusableVisible(W.expandBtn) ? W.expandBtn : W.moreBtn);
          if (ret === W.frame) enterFrame(W, { preserve: true });
          else if (ret && typeof ret.focus === 'function') ret.focus({ preventScroll: true });
        }
        return;
      }
      if (W.staged && isNarrowPhone()) {
        minimizeRuntime(W, { focusTarget: W.returnTo });
        return;
      }
      W.returnToStage = false;
      dropSnap(W);
      if (focusedWidget === W) focusedWidget = null;
      if (isNarrowPhone()) {
        // Task #475: closing Full View on phone tears down the iframe so zero ghost iframe returns to #messages.
        clearPhoneInlineBody(W);
        paint(W);
        syncHeaderChrome(W);
        syncTopStageCard();
        root.dispatchEvent(new Event('lyra:top-layer-sync'));
      } else {
        syncInlinePreview(W);
        syncHeaderChrome(W);
        syncTopStageCard();
        if (W.stageInline) {
          W.card.classList.add('is-stage-inline');
          startStageInline(W);
        }
        postViewport(W);
        // Back to the inline size of its content (a fixed-height widget reports no new height), Show all recomputed.
        snapInline(W);
        syncAllStageInline(W);
        scheduleStageInlineSync();
        root.dispatchEvent(new Event('lyra:top-layer-sync'));
      }
      if (!refocus) return;
      const cand = returnKind === 'showall' && W.showAllBtn && isFocusableVisible(W.showAllBtn) ? W.showAllBtn
        : (W.returnTo && isFocusableVisible(W.returnTo) ? W.returnTo
        : (W.showAllBtn && isFocusableVisible(W.showAllBtn) ? W.showAllBtn
        : (W.expandBtn && isFocusableVisible(W.expandBtn) ? W.expandBtn : W.moreBtn)));
      if (cand === W.frame && !isInlinePreview(W)) enterFrame(W, { preserve: true });
      else if (cand && typeof cand.focus === 'function') cand.focus({ preventScroll: true });
      // Closing a popover may restore focus on its own afterwards; the keyboard goes back to where full view began.
      scheduleDeferredFocusRestore(() => {
        if (!W.expanded && cand && cand.isConnected && isFocusableVisible(cand) && document.activeElement !== cand) {
          cand.focus({ preventScroll: true });
        }
      });
      if (!isNarrowPhone()) {
        W.keepUntil = Date.now() + 2000;               // R6: just back inline, it gives up its frame last
        settle(W);                                     // R4: back inline, the distance and cap rules apply again
      }
    }

    // ---- Task #356: the Option A stage and float ----
    // Outside inline the frame fills what its stage leaves after the header, the live strip and an open text view, so
    // a widget at height: 100vh (or var(--lw-full-h)) never runs under the strip.
    function chrome(W) {
      return W.head.offsetHeight
        + (W.filesBar && !W.filesBar.hidden ? W.filesBar.offsetHeight : 0)
        + (W.audioHost && !W.audioHost.hidden ? W.audioHost.offsetHeight : 0)
        + (W.strip && !W.strip.hidden ? W.strip.offsetHeight : 0) + (W.text.hidden ? 0 : W.text.offsetHeight);
    }
    function dockHeight() { return Math.round(layoutHeight() * DOCK_SHARE); }
    function fit(W, force) {
      if ((!W.expanded && !W.floating) || W.minimized) return;
      const kbOpen = document.documentElement.dataset.kb === '1';
      const kbH = parseFloat(document.documentElement.style.getPropertyValue('--app-h')) || (root.visualViewport ? root.visualViewport.height : layoutHeight());
      let stage, border = 2;
      if (W.floating && W.dockMode) { stage = dockHeight(); border = 1; }
      else if (W.floating) stage = (W.placedRect || W.floatRect) ? (W.placedRect || W.floatRect).h : FLOAT_MIN.h;
      else { stage = kbOpen ? kbH : ((W.card && W.card.clientHeight) || layoutHeight()); border = 0; }
      const m = W.motion;
      const avail = Math.max(0, Math.round(stage - border - (m && m.chrome != null ? m.chrome : chrome(W))));
      if (W.frame) W.frame.style.height = avail + 'px';
      W.body.style.height = avail + 'px';
      if (!m) syncCommentChrome(W);
      else if (W.placedRect && m.narrow !== (W.placedRect.w < 380)) { m.narrow = W.placedRect.w < 380; syncCommentChrome(W, W.placedRect.w); }
      if (force || avail !== W.availH) { W.availH = avail; postViewport(W); }
    }
    function composerTop(x, w) {
      const c = typeof host.composer === 'function' ? host.composer() : null;
      const raw = c && c.getClientRects().length ? c.getBoundingClientRect() : null;
      if (!raw || !raw.height) return innerHeight;
      const zs = typeof host.viewportState === 'function' ? host.viewportState() : null;
      const sc = zs && zs.scale > 1 ? zs.scale : 1;
      const tx = sc > 1 ? (Number(zs.tx) || 0) : 0;
      const ty = sc > 1 ? (Number(zs.ty) || 0) : 0;
      const r = sc > 1
        ? { left: (raw.left - tx) / sc, right: (raw.right - tx) / sc, top: (raw.top - ty) / sc, bottom: (raw.bottom - ty) / sc, height: raw.height / sc }
        : raw;
      if (r.bottom <= 0 || r.top >= innerHeight || r.right <= 0 || r.left >= innerWidth) return innerHeight;
      if (typeof x === 'number' && typeof w === 'number' && (r.right <= x || r.left >= x + w)) return innerHeight;
      return Math.min(innerHeight, r.top);
    }
    function floatMinW() {
      return (typeof root.matchMedia === 'function' && root.matchMedia('(width >= 640px) and (pointer: coarse)').matches) ? 360 : FLOAT_MIN.w;
    }
    function clampBox() { return { minW: floatMinW(), iw: innerWidth, ih: innerHeight }; }
    // Task #447: a floating card on the move. Reading the window or the card's own parts mid-gesture forces a layout in
    // every frame, so a gesture reads them once and again only after a resize (box) or when a part changes size (chrome).
    // A drag leaves left/top where they were and carries the card with a transform: the compositor moves one finished
    // picture and nothing is laid out or painted. The real place is written once, when the gesture ends.
    function beginMotion(W, resizing) {
      cancelFloatAnim(W);
      const m = W.motion = { base: W.placedRect || W.floatRect, box: null, chrome: null, ro: null };
      if (resizing) {
        m.chrome = chrome(W);
        if (typeof ResizeObserver === 'function') {
          m.ro = new ResizeObserver(() => { if (W.motion === m) { m.chrome = chrome(W); fit(W); } });
          for (const n of [W.head, W.filesBar, W.audioHost, W.strip, W.text]) if (n) m.ro.observe(n);
        }
      }
      W.card.classList.add(resizing ? 'is-resizing' : 'is-dragging');
      return m;
    }
    function motionBox(W) { return W.motion.box || (W.motion.box = clampBox()); }
    function endMotion(W) {
      const m = W.motion;
      if (!m) return;
      W.motion = null;
      if (m.ro) m.ro.disconnect();
      if (!W.card) return;
      W.card.style.transform = '';
      if (W.floating && !W.minimized) placeFloat(W);
      void W.card.offsetHeight;                    // settle the last height while transitions are still off
      W.card.classList.remove('is-dragging', 'is-resizing');
    }
    // ---- Task #479: snap to the left edge ----
    // A widget dragged to the far-left edge takes the place of the Agents and Conversations rails, and the chat beside
    // them stays usable. Its own floatRect keeps the place it had before, so leaving the snap brings that back.
    const SNAP = { edge: 36, hold: 48, rebound: 96, latchMs: 140, push: 64, tear: 12, minW: 240 };
    function boardPoint(cx, cy) {
      const v = typeof host.viewportState === 'function' ? host.viewportState() : null, s = v && v.scale > 1 ? v.scale : 1;
      return s > 1 ? { x: (cx - (Number(v.tx) || 0)) / s, y: (cy - (Number(v.ty) || 0)) / s } : { x: cx, y: cy };
    }
    function snapPanes() {
      const pane = document.getElementById('pane-chats');
      return { agents: document.getElementById('pane-agents'), list: pane && pane.querySelector('.conv-list-wrap'), view: pane && pane.querySelector('.conv-view') };
    }
    // The rails as they are now, or null where they are not beside the chat: a narrow window, or another page.
    function snapRect() {
      if (host.isPhone() || isNarrowPhone()) return null;
      const box = (n) => { const r = n && n.getClientRects().length ? n.getBoundingClientRect() : null; return r && r.width > 0 && r.height > 0 ? r : null; };
      const p = snapPanes(), list = box(p.list), view = box(p.view);
      if (!list || !view || list.right > view.left + 1) return null;
      const agents = box(p.agents), first = agents && agents.right <= list.left + 1 ? agents : list;
      const a = boardPoint(first.left, list.top), b = boardPoint(list.right, list.bottom), seam = boardPoint(view.left, 0).x;
      const x = Math.round(a.x), y = Math.round(a.y);
      const w = Math.round(Math.min(Math.max(b.x, a.x + SNAP.minW), seam - 4)) - x, h = Math.round(b.y) - y;
      return w >= SNAP.minW && h >= FLOAT_MIN.h ? { x, y, w, h } : null;
    }
    function setSnap(k) {
      if (snapRO) { snapRO.disconnect(); snapRO = null; }
      snapKey = k || null;
      if (!snapKey || typeof ResizeObserver !== 'function') return;
      let raf = 0;
      const ro = snapRO = new ResizeObserver(() => {
        if (!raf) raf = requestAnimationFrame(() => { raf = 0; if (snapRO === ro) placeSnapped(); });
      });
      const p = snapPanes();
      for (const n of [p.agents, p.list, p.view]) if (n) ro.observe(n);
    }
    function dropSnap(W) { if (W && snapKey === W.key) setSnap(null); }
    function placeSnapped() { const W = snapKey && cards.get(snapKey); if (W) placeFloat(W); }
    // One slot: the widget that was there goes back to its own floating place first.
    function takeSnap(W) {
      const prev = snapKey && snapKey !== W.key ? cards.get(snapKey) : null;
      setSnap(null);
      if (prev) placeFloat(prev);
      setSnap(W.key);
    }
    // Right under the dragged widget and over everything else, a widget that is snapped there already included.
    function showSnapPreview(r, W) {
      if (!r) { if (snapEl) { snapEl.remove(); snapEl = null; maybeRemoveStage(); } return; }
      if (!snapEl) snapEl = el('div', { class: 'lw-snap', 'aria-hidden': 'true' });
      for (const [p, v] of [['left', r.x], ['top', r.y], ['width', r.w], ['height', r.h]]) snapEl.style[p] = v + 'px';
      const stage = ensureStage(), staged = W.card.parentNode === stage;
      snapEl.style.zIndex = (staged && W.card.style.zIndex) || '30';
      if (!snapEl.isConnected) stage.insertBefore(snapEl, staged ? W.card : null);
    }
    // Inside the window, and free to cover the composer (Task #440). A resize keeps the corner it started from, a drag
    // keeps the size. A first placement (default or cascaded, polite) still lands above the composer.
    function clampRect(r, resize, polite, box = clampBox()) {
      const { minW, iw, ih } = box;
      let { x, y, w, h } = r;
      if (resize) w = Math.min(w, iw - 8 - x);
      w = Math.max(minW, Math.min(w, iw - 16));
      x = Math.min(Math.max(8, x), Math.max(8, iw - w - 8));
      const floor = polite ? composerTop(x, w) - 8 : ih - 8;
      if (resize) h = Math.min(h, floor - y);
      h = Math.max(FLOAT_MIN.h, Math.min(h, floor - 8));
      y = Math.min(Math.max(8, y), Math.max(8, floor - h));
      return { x: Math.round(x), y: Math.round(y), w: Math.round(w), h: Math.round(h) };
    }
    function defaultRect() {
      const w = Math.min(480, Math.max(floatMinW(), Math.round(innerWidth * 0.34)));
      const h = Math.min(400, Math.max(FLOAT_MIN.h, Math.round(innerHeight * 0.42)));
      const x = innerWidth - w - 24;
      return { x, y: composerTop(x, w) - h - 16, w, h };
    }
    function cascadeRect(forW) {
      const def = defaultRect();
      const peers = visibleStagedCards().filter((x) => x !== forW && x.floating && x.key !== snapKey && (x.placedRect || x.floatRect));
      if (!peers.length) return clampRect(def, false, true);
      const top = peers[peers.length - 1];
      const base = top.placedRect || top.floatRect || def;
      return clampRect({ x: base.x + 28, y: base.y + 28, w: def.w, h: def.h }, false, true);
    }
    function initialFloatRect(W) {
      const saved = readFloatRect(W.key);
      return saved ? clampRect(saved) : (W.staged ? cascadeRect(W) : clampRect(defaultRect(), false, true));
    }
    function placeFloat(W) {
      if (!W.floating || W.minimized || isNarrowPhone()) return;
      if (selBtnW === W || selMenuW === W) dismissSelUI(W);
      if (host.isPhone() !== W.dockMode) switchMode(W);       // R3: crossing 640 px moves between the dock and the float
      const s = W.card.style;
      let turned = false;
      if (W.dockMode) {
        W.placedRect = null;
        // R3: a thread that is not on screen (another tab, the list) has no top to dock to. Staged widgets stay alive
        // at the top below .topbar; legacy non-staged floats dock back inline.
        const box = W.dockBox && W.dockBox.isConnected && W.dockBox.getClientRects().length ? W.dockBox : null;
        if (!box) {
          if (W.staged) {
            if (W.dockBox) { W.dockBox.classList.remove('lw-dock-pad'); W.dockBox.style.removeProperty('--lw-dock-h'); W.dockBox = null; }
            const tb = document.querySelector('.topbar');
            s.top = Math.max(0, Math.round(tb ? tb.offsetHeight : 0)) + 'px';
            s.left = '0px';
            s.width = '100%';
            s.height = W.dockMin ? 'auto' : dockHeight() + 'px';
          } else {
            dock(W, false);
            return;
          }
        } else {
          const zs = zoomScale();
          const stTop = W.staged ? ensureStage().getBoundingClientRect().top : 0;
          s.top = Math.max(0, Math.round((box.getBoundingClientRect().top - stTop) / zs)) + 'px';
          s.left = '0px';
          s.width = '100%';
          s.height = W.dockMin ? 'auto' : dockHeight() + 'px';
          box.style.setProperty('--lw-dock-h', (W.dockMin ? W.head.offsetHeight + 1 : dockHeight()) + 'px');
        }
      } else {
        if (!W.floatRect) W.floatRect = initialFloatRect(W);
        const snap = snapKey === W.key ? snapRect() : null;
        const rect = snap || clampRect(W.floatRect, false, false, W.motion ? motionBox(W) : undefined);
        W.placedRect = rect;
        turned = W.card.classList.contains('is-snapped') !== !!snap;
        W.card.classList.toggle('is-snapped', !!snap);
        s.left = rect.x + 'px'; s.top = rect.y + 'px'; s.width = rect.w + 'px'; s.height = rect.h + 'px';
        // Something else placed the card mid-drag (the window or the composer changed): carry on from here.
        if (W.motion) { W.motion.base = rect; s.transform = ''; }
      }
      fit(W, turned);
      if (!W.dockMode && !W.staged) root.dispatchEvent(new Event('lyra:top-layer-sync'));
    }
    function toggleFloat(W, opts) { if (W.floating) dock(W); else if (!isEnded(W)) float(W, opts); }
    function moveNode(parent, node, before) {
      if (node.parentNode === parent && node.nextSibling === (before || null)) return;
      if (typeof parent.moveBefore === 'function' && node.isConnected && parent.isConnected) {
        try { parent.moveBefore(node, before || null); return; } catch (_e) {}
      }
      parent.insertBefore(node, before || null);
    }
    function syncChildrenOrder(parent, desired) {
      for (let i = 0; i < desired.length; i++) {
        const node = desired[i];
        const ref = parent.children[i] || null;
        if (ref !== node) moveNode(parent, node, ref);
      }
      while (parent.children.length > desired.length) parent.lastElementChild.remove();
    }
    function setTlGlyph(btn, keyName, glyph) {
      const prev = btn.dataset.tlState || '';
      if (prev === keyName) return;
      btn.dataset.tlState = keyName;
      if (glyph) btn.replaceChildren(tlIco(glyph));
      else btn.replaceChildren();
    }
    function syncMoreIcon(W, isDesk) {
      if (!W || !W.moreBtn) return;
      const defSize = isDesk ? 15 : 16;
      const defKey = 'def:' + defSize;
      const showDefault = () => {
        if (W.moreIconKey !== defKey || W.moreBtn.querySelector('.lw-more-icon')) {
          W.moreIconKey = defKey;
          W.moreBtn.replaceChildren(ico('widget', defSize));
        }
      };
      const canAtrium = typeof host.atrium === 'function'
        && (W.remote ? host.atrium('can', true) : host.atrium('can'));
      const pin = canAtrium ? host.atrium('icon', W.key) : null;
      let info = pin && pin.kind === 'custom' && typeof pin.url === 'string' ? pin : null;
      if (!info && pin && pin.icon_ref && root.LyraAtrium && typeof root.LyraAtrium.parseIconRef === 'function') {
        const parsed = root.LyraAtrium.parseIconRef(pin.icon_ref, W.mid, widgetDisplayName(W), pin.icon_fit || null);
        if (parsed && parsed.kind === 'custom' && typeof parsed.url === 'string') info = parsed;
      }
      if (!info) {
        W.moreIconSeq = (W.moreIconSeq || 0) + 1;
        W.moreIconPending = null;
        showDefault();
        return;
      }
      const fitMode = info.fit === 'contain' ? 'contain' : 'cover';
      const customKey = `${info.ref || info.icon_ref || info.url}|${fitMode}`;
      if (W.moreIconKey === customKey && W.moreBtn.querySelector('.lw-more-icon')) return;
      if (W.moreIconPending === customKey) {
        if (!W.moreBtn.querySelector('svg[data-icon="widget"]')) showDefault();
        return;
      }
      const seq = (W.moreIconSeq = (W.moreIconSeq || 0) + 1);
      W.moreIconPending = customKey;
      showDefault();
      const img = el('img', { class: 'lw-more-icon-img', src: info.url, alt: '', decoding: 'async', draggable: 'false' });
      const mount = () => {
        if (W.moreIconSeq !== seq || !W.moreBtn || !W.moreBtn.isConnected) return;
        W.moreIconPending = null;
        W.moreIconKey = customKey;
        W.moreBtn.replaceChildren(el('span', { class: 'lw-more-icon', 'data-fit': fitMode, 'aria-hidden': 'true' }, img));
      };
      img.addEventListener('load', mount, { once: true });
      img.addEventListener('error', () => {
        if (W.moreIconSeq !== seq) return;
        W.moreIconPending = null;
        showDefault();
      }, { once: true });
      if (img.complete && img.naturalWidth > 0) mount();
    }
    // Task #392 / #394 / #409: single-node header chrome sync (desktop macOS traffic lights + phone Proposal A + Atrium icon).
    function syncHeaderChrome(W, opts) {
      if (!W || !W.head || !W.tools) return;
      const ae = document.activeElement;
      const keepFocus = !(opts && opts.skipFocusKeep) && !!(ae && W.head.contains(ae));
      const phone = host.isPhone();
      const isDesk = !phone;
      const on = !!W.floating;
      const isTL = isDesk && ((on && !W.dockMode) || !!W.expanded);
      const hasAnchor = !!(W.placeholder && W.placeholder.isConnected);

      W.head.classList.toggle('has-left-menu', isDesk);
      W.head.classList.toggle('has-phone-menu', phone);
      W.headIco.classList.add('is-hidden');
      W.moreBtn.classList.toggle('is-head-left', isDesk);
      W.moreBtn.classList.toggle('is-phone-menu', phone);
      W.moreBtn.setAttribute('aria-label', 'More');
      W.moreBtn.dataset.tip = isDesk ? 'Widget menu' : 'More';
      W.moreBtn.setAttribute('aria-expanded', activeMenuW === W ? 'true' : 'false');
      syncMoreIcon(W, isDesk);
      if (W.moreBtn.parentNode !== W.head || W.head.firstChild !== W.moreBtn) moveNode(W.head, W.moreBtn, W.head.firstChild);

      if (W.badge) {
        const isLive = W.badge.classList.contains('live');
        const isLiveDot = phone && (on || !!W.expanded) && isLive;
        W.badge.classList.toggle('is-dot', isLiveDot);
        if (isLiveDot) {
          if (W.badge.textContent) W.badge.textContent = '';
          W.badge.setAttribute('role', 'img');
          W.badge.setAttribute('aria-label', 'Live');
        } else {
          if (isLive && !W.badge.textContent) W.badge.textContent = 'Live';
          W.badge.removeAttribute('role');
          W.badge.removeAttribute('aria-label');
        }
      }

      const clearTL = (btn) => {
        btn.classList.remove('is-tl', 'is-tl-red', 'is-tl-yellow', 'is-tl-green');
        btn.removeAttribute('aria-disabled');
        btn.removeAttribute('aria-keyshortcuts');
        delete btn.dataset.tlState;
      };

      if (isTL) {
        W.tl.hidden = false;
        W.dockBtn.hidden = true;
        W.reloadBtn.hidden = true;
        W.collapseBtn.hidden = true;
        let redBtn;
        if (W.expanded && !(W.returnToStage && W.staged)) {
          redBtn = W.closeBtn;
          clearTL(W.floatBtn);
          W.floatBtn.hidden = true;
          W.floatBtn.classList.remove('is-pill');
          W.floatFace = null;
          W.closeBtn.hidden = false;
          W.closeBtn.disabled = false;
          W.closeBtn.classList.add('is-tl', 'is-tl-red');
          W.closeBtn.classList.remove('is-tl-yellow', 'is-tl-green');
          W.closeBtn.removeAttribute('aria-disabled');
          W.closeBtn.setAttribute('aria-label', 'Close full view');
          W.closeBtn.dataset.tip = 'Exit full view';
          W.closeBtn.setAttribute('aria-keyshortcuts', 'Escape');
          setTlGlyph(W.closeBtn, 'tl:close', 'close');
          W.closeFace = null;
        } else {
          redBtn = W.floatBtn;
          clearTL(W.closeBtn);
          W.closeBtn.hidden = true;
          W.closeFace = null;
          const isClose = W.staged && !hasAnchor;
          const isDockEsc = on && !W.expanded && !isClose;
          W.floatBtn.hidden = false;
          W.floatBtn.disabled = false;
          W.floatBtn.classList.remove('is-pill', 'is-tl-yellow', 'is-tl-green');
          W.floatBtn.classList.add('is-tl', 'is-tl-red');
          W.floatBtn.removeAttribute('aria-disabled');
          W.floatBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
          W.floatBtn.setAttribute('aria-label', isClose ? 'Close widget' : 'Dock widget');
          W.floatBtn.dataset.tip = isClose ? 'Close widget' : (isDockEsc ? 'Dock back into the chat (Esc)' : 'Dock back into the chat');
          if (isDockEsc) W.floatBtn.setAttribute('aria-keyshortcuts', 'Escape');
          else W.floatBtn.removeAttribute('aria-keyshortcuts');
          setTlGlyph(W.floatBtn, isClose ? 'tl:close' : 'tl:dock', isClose ? 'close' : 'dock');
          W.floatFace = null;
        }

        W.minBtn.hidden = false;
        W.minBtn.disabled = false;
        W.minBtn.classList.add('is-tl', 'is-tl-yellow');
        W.minBtn.classList.remove('is-tl-red', 'is-tl-green');
        W.minBtn.setAttribute('aria-label', 'Minimize widget');
        W.minBtn.removeAttribute('aria-keyshortcuts');
        if (W.staged) {
          W.minBtn.removeAttribute('aria-disabled');
          W.minBtn.dataset.tip = 'Minimize';
          setTlGlyph(W.minBtn, 'tl:min', 'min');
        } else {
          W.minBtn.setAttribute('aria-disabled', 'true');
          W.minBtn.dataset.tip = 'Minimize is unavailable here';
          setTlGlyph(W.minBtn, 'tl:min-off', '');
        }
        W.minFace = null;

        W.expandBtn.hidden = false;
        W.expandBtn.disabled = false;
        W.expandBtn.classList.add('is-tl', 'is-tl-green');
        W.expandBtn.classList.remove('is-tl-red', 'is-tl-yellow');
        W.expandBtn.removeAttribute('aria-disabled');
        if (W.expanded) {
          W.expandBtn.setAttribute('aria-label', 'Exit full view');
          W.expandBtn.dataset.tip = 'Exit full view';
          W.expandBtn.setAttribute('aria-keyshortcuts', 'Escape');
          setTlGlyph(W.expandBtn, 'tl:unexpand', 'unexpand');
        } else {
          W.expandBtn.setAttribute('aria-label', 'Open full view');
          W.expandBtn.dataset.tip = 'Open full view';
          W.expandBtn.removeAttribute('aria-keyshortcuts');
          setTlGlyph(W.expandBtn, 'tl:expand', 'expand');
        }
        W.expandFace = null;

        syncChildrenOrder(W.tl, [redBtn, W.minBtn, W.expandBtn]);
        const rest = [W.commentBtn, W.listBtn, W.dockBtn, W.reloadBtn, W.collapseBtn, redBtn === W.floatBtn ? W.closeBtn : W.floatBtn, W.tl];
        syncChildrenOrder(W.tools, rest);
      } else {
        W.tl.hidden = true;
        clearTL(W.floatBtn);
        clearTL(W.closeBtn);
        clearTL(W.minBtn);
        clearTL(W.expandBtn);
        const toolOrder = phone
          ? [W.commentBtn, W.listBtn, W.dockBtn, W.minBtn, W.floatBtn, W.expandBtn, W.reloadBtn, W.collapseBtn, W.closeBtn, W.tl]
          : [W.commentBtn, W.listBtn, W.dockBtn, W.minBtn, W.expandBtn, W.floatBtn, W.reloadBtn, W.collapseBtn, W.closeBtn, W.tl];
        syncChildrenOrder(W.tools, toolOrder);

        W.expandBtn.hidden = !!W.expanded || (phone && on) || (isNarrowPhone() && !W.expanded);
        W.expandBtn.setAttribute('aria-label', 'Open full view');
        W.expandBtn.dataset.tip = 'Open full view';
        if (W.expandFace !== 'expand') { W.expandFace = 'expand'; W.expandBtn.replaceChildren(ico('expand')); }

        const isNarrowFull = isNarrowPhone() && !!W.expanded;
        W.closeBtn.hidden = !W.expanded;
        const closeLbl = (isNarrowFull && W.staged) ? 'Close widget' : 'Close full view';
        W.closeBtn.setAttribute('aria-label', closeLbl);
        W.closeBtn.dataset.tip = closeLbl;
        if (W.closeFace !== 'close') { W.closeFace = 'close'; W.closeBtn.replaceChildren(ico('close')); }

        W.minBtn.hidden = isNarrowFull ? !(W.staged || canStage(W)) : !(on && W.staged && !W.dockMode && !W.expanded);
        W.minBtn.setAttribute('aria-label', 'Minimize widget');
        W.minBtn.dataset.tip = 'Minimize widget';
        if (W.minFace !== 'minimize') { W.minFace = 'minimize'; W.minBtn.replaceChildren(ico('minimize')); }

        const face = !on ? 'float'
          : W.dockMode ? (W.staged && !hasAnchor ? 'close-dock' : 'dock')
          : (W.staged && !hasAnchor) ? 'close-stage' : 'pill';
        const label = face === 'pill' ? 'Dock widget'
          : (face === 'close-stage' || face === 'close-dock') ? 'Close widget'
          : face === 'dock' ? 'Put back in the chat'
          : phone ? 'Dock at the top' : 'Float widget';
        const hideFloat = isNarrowPhone() || (phone && !!W.expanded) || (!on && isEnded(W));
        W.floatBtn.hidden = hideFloat;
        W.floatBtn.disabled = hideFloat;
        W.floatBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
        W.floatBtn.setAttribute('aria-label', label);
        W.floatBtn.dataset.tip = face === 'pill' ? 'Dock back into the chat (Esc)' : label;
        if (W.floatFace !== face) {
          W.floatFace = face;
          W.floatBtn.classList.toggle('is-pill', face === 'pill' || face === 'close-stage');
          const ic = face === 'float' ? 'float' : (face === 'close-stage' || face === 'close-dock') ? 'close' : 'dock';
          const txt = face === 'pill' ? 'Dock' : face === 'close-stage' ? 'Close' : null;
          W.floatBtn.replaceChildren(...[ico(ic), txt ? el('span', { text: txt }) : null].filter(Boolean));
        }
        W.reloadBtn.hidden = W.collapseBtn.hidden = phone || on || !!W.expanded;
      }
      syncCommentChrome(W);
      if (keepFocus && ae) {
        const aeGone = !ae.isConnected || ae.hidden || !ae.getClientRects().length;
        if (aeGone) {
          const fb = W.expanded ? fullViewFocusTarget(W) : W.moreBtn;
          if (fb && fb.isConnected && !fb.hidden && fb.getClientRects().length) fb.focus({ preventScroll: true });
        } else if (document.activeElement !== ae && (!W.floating || W.dockMode || W.placedRect)) {
          ae.focus({ preventScroll: true });
        }
      }
    }
    function floatLabel(W, opts) { syncHeaderChrome(W, (opts && typeof opts === 'object') ? opts : undefined); }
    // One painter for the dock's collapse button, from float, dock, a collapse and a breakpoint switch.
    function paintDockBtn(W) {
      const label = W.dockMin ? 'Expand dock' : 'Collapse dock';
      W.dockBtn.replaceChildren(ico(W.dockMin ? 'open' : 'collapse'));
      W.dockBtn.setAttribute('aria-label', label);
      W.dockBtn.dataset.tip = label;
      W.dockBtn.hidden = !(W.floating && W.dockMode);
    }
    // Desktop float stays above a composer that grows (a long draft) as well as one that moves.
    function unwatchComposer(W) {
      if (W.composerRO) { W.composerRO.disconnect(); W.composerRO = null; }
    }
    function watchComposer(W) {
      unwatchComposer(W);
      if (!W.floating || W.dockMode) return;
      const c = typeof host.composer === 'function' ? host.composer() : null;
      if (!c || typeof ResizeObserver !== 'function') return;
      W.composerRO = new ResizeObserver(() => requestAnimationFrame(() => placeFloat(W)));
      W.composerRO.observe(c);
    }
    function heldLabels(W) {
      if (W.heldText) W.heldText.textContent = W.dockMode ? 'Docked at the top' : 'Floating';
      if (W.heldBtn) W.heldBtn.textContent = W.dockMode ? 'Put back here' : 'Dock here';
    }
    function switchMode(W) {
      cancelFloatAnim(W);
      if (W.motion) { const m = W.motion; W.motion = null; if (m.ro) m.ro.disconnect(); W.card.classList.remove('is-dragging', 'is-resizing'); }
      if (panW === W) endCardPan(W, true);
      dropSpaceArm(W);
      W.dockMode = host.isPhone();
      W.dockMin = false;
      W.card.classList.toggle('is-dock', W.dockMode);
      W.card.classList.remove('is-min');
      for (const p of ['left', 'top', 'width', 'height']) W.card.style.removeProperty(p);
      if (W.dockMode) {
        W.card.style.transform = '';
        W.card.style.transformOrigin = '';
        W.card.classList.remove('is-top-card', 'is-unfocused');
      }
      if (W.dockBox) {
        W.dockBox.classList.toggle('lw-dock-pad', W.dockMode);
        if (!W.dockMode) W.dockBox.style.removeProperty('--lw-dock-h');
      }
      heldLabels(W);
      floatLabel(W, true);
      paintDockBtn(W);
      syncTopStageCard();
      watchComposer(W);
      postViewport(W);
      root.dispatchEvent(new Event('lyra:top-layer-sync'));
    }
    function bindFloatListeners(W) {
      if (W.onFloatKey) document.removeEventListener('keydown', W.onFloatKey, true);
      if (W.onFloatResize) root.removeEventListener('resize', W.onFloatResize);
      W.onFloatKey = (ev) => {
        if (ev.key !== 'Escape' || ev.defaultPrevented || activeTrack || !W.card.contains(ev.target) || ev.target.closest?.('.lw-menu') || document.querySelector('dialog.lw-dlg[open], #imgpop-dialog[open]')) return;
        ev.preventDefault();
        ev.stopPropagation();
        if (W.staged && (!W.placeholder || !W.placeholder.isConnected)) minimizeRuntime(W);
        else dock(W);
      };
      document.addEventListener('keydown', W.onFloatKey, true);
      W.onFloatResize = () => {
        if (W.motion) { W.motion.box = null; W.motion.snap = undefined; }
        requestAnimationFrame(() => { if (W.floating && !W.minimized) placeFloat(W); });
      };
      root.addEventListener('resize', W.onFloatResize);
    }
    // Promote Home widgets into the persistent #widget-stage (zero iframe reload via moveBefore or stable stage parent).
    // Joined-org (remote) widgets keep the legacy manual-popover isolation lifecycle.
    function float(W, opts) {
      if (host.standalone) return;
      if (!W || isEnded(W)) return;
      cancelDeferredFocusRestore();
      const o = opts || {};
      if (W.staged) {
        if (W.minimized) restoreRuntime(W.key, { focus: o.focus, skipAnim: o.skipAnim, keepAtriumOpen: !!o.remote });
        else if (isNarrowPhone() && !W.expanded) expand(W, { triggerEl: o.triggerEl, focus: o.focus !== false, keepAtriumOpen: !!o.remote });
        else focusRuntime(W, { focus: o.focus === true });
        return;
      }
      if (isNarrowPhone()) {
        if (!cardLiveConnected(W)) return;
        if (collapsed.has(W.key)) {
          collapsed.delete(W.key);
          writeCollapsed(collapsed);
          teardownFrame(W);
          W.body.replaceChildren();
          delete W.card.dataset.state;
          paint(W);
        }
        if (canStage(W)) {
          if (reservedPersistentCount(W.key) >= persistentCap()) {
            openCloseChooser({
              targetTitle: widgetDisplayName(W) || ('Widget #' + W.mid),
              triggerEl: o.triggerEl || W.showAllBtn || W.expandBtn,
              onFreed: () => (typeof o.onChooserFreed === 'function' ? o.onChooserFreed() : float(W, o)),
              onCancel: typeof o.onChooserCancel === 'function' ? o.onChooserCancel : null,
            });
            return;
          }
          while (visibleStagedCards().length >= visibleCap()) {
            const victim = lruVisibleStaged(W);
            if (!victim) break;
            minimizeRuntime(victim, { auto: true, skipAnim: true });
          }
          W.heldH = Math.round(W.card.offsetHeight) || heightHint(W.m.widget.height_hint);
          W.placeholder = buildAtriumPlaceholder(W);
          if (W.stageInline) {
            stopStageInline(W);
            if (W.obs) { W.obs.near.unobserve(W.inlineAnchor); W.obs.far.unobserve(W.inlineAnchor); W.obs.seen.unobserve(W.inlineAnchor); W.obs = null; }
            W.inlineAnchor._lw = null;
            W.inlineAnchor.replaceWith(W.placeholder);
            W.inlineAnchor = null;
            W.stageInline = false;
            W.card.classList.remove('is-stage-inline', 'is-clipped-out');
            for (const p of ['left', 'top', 'width', 'clip-path']) W.card.style.removeProperty(p);
          } else {
            if (W.obs) { W.obs.near.unobserve(W.card); W.obs.far.unobserve(W.card); W.obs.seen.unobserve(W.card); W.obs = null; }
            W.card.after(W.placeholder);
            if (supportsMoveBefore()) ensureStage().moveBefore(W.card, null);
            else ensureStage().append(W.card);
          }
          syncAllStageInline(W);
          scheduleStageInlineSync();
          pendingLaunches.delete(W.key);
          W.staged = true;
          W.floating = false;
          W.minimized = false;
          W.grandfathered = false;
          W.launchedAt = Date.now() + Math.random();
          W.dockMode = false;
          W.dockMin = false;
          W.floatRect = initialFloatRect(W);
          W.card.classList.add('is-staged');
          trimInlineToCap();
          paint(W);
          ensureConvPins(convOf(W));
        }
        expand(W, { triggerEl: o.triggerEl, focus: o.focus !== false, keepAtriumOpen: !!o.remote });
        return;
      }
      if (W.floating || !cardLiveConnected(W)) return;
      // Task #381 (Peter #22781): expand collapsed cards before promotion instead of bailing out.
      if (collapsed.has(W.key)) {
        collapsed.delete(W.key);
        writeCollapsed(collapsed);
        teardownFrame(W);
        W.body.replaceChildren();
        delete W.card.dataset.state;
        paint(W);
      }
      if (canStage(W)) {
        if (reservedPersistentCount(W.key) >= persistentCap()) {
          openCloseChooser({
            targetTitle: widgetDisplayName(W) || ('Widget #' + W.mid),
            triggerEl: o.triggerEl || W.floatBtn,
            onFreed: () => (typeof o.onChooserFreed === 'function' ? o.onChooserFreed() : float(W, o)),
            onCancel: typeof o.onChooserCancel === 'function' ? o.onChooserCancel : null,
          });
          return;
        }
        if (W.expanded) collapseFull(W, false);
        while (visibleStagedCards().length >= visibleCap()) {
          const victim = lruVisibleStaged(W);
          if (!victim) break;
          minimizeRuntime(victim, { auto: true });
        }
        W.heldH = Math.round(W.card.offsetHeight) || heightHint(W.m.widget.height_hint);
        W.placeholder = buildAtriumPlaceholder(W);
        if (W.stageInline) {
          stopStageInline(W);
          W.dockBox = W.inlineAnchor.closest('#messages, .ext-thread-scroll');
          const obsNode = W.inlineAnchor;
          if (W.obs) { W.obs.near.unobserve(obsNode); W.obs.far.unobserve(obsNode); W.obs.seen.unobserve(obsNode); W.obs = null; }
          W.inlineAnchor._lw = null;
          W.inlineAnchor.replaceWith(W.placeholder);
          W.inlineAnchor = null;
          W.stageInline = false;
          W.card.classList.remove('is-stage-inline', 'is-clipped-out');
          for (const p of ['left', 'top', 'width', 'clip-path']) W.card.style.removeProperty(p);
        } else {
          W.dockBox = W.card.closest('#messages, .ext-thread-scroll');
          if (W.obs) { W.obs.near.unobserve(W.card); W.obs.far.unobserve(W.card); W.obs.seen.unobserve(W.card); W.obs = null; }
          W.card.after(W.placeholder);
          if (supportsMoveBefore()) ensureStage().moveBefore(W.card, null);
          else ensureStage().append(W.card);
        }
        syncAllStageInline(W);
        scheduleStageInlineSync();
        pendingLaunches.delete(W.key);
        W.staged = true;
        W.floating = true;
        W.minimized = false;
        W.grandfathered = false;
        W.launchedAt = Date.now() + Math.random();
        W.dockMode = host.isPhone();
        W.dockMin = false;
        W.floatRect = initialFloatRect(W);
        W.card.classList.add('is-staged', 'is-floating');
        W.card.classList.toggle('is-dock', W.dockMode);
        if (W.dockMode && W.dockBox) W.dockBox.classList.add('lw-dock-pad');
        if (!W.frame) { makeRoom(W, true); load(W); }
        trimInlineToCap();
        paint(W, { skipFocusKeep: true });
        paintDockBtn(W);
        bindFloatListeners(W);
        watchComposer(W);
        focusRuntime(W);
        placeFloat(W);
        if (W.floating && !W.minimized) fit(W, true);
        if (o.focus !== false && W.floating && !W.minimized) focusWidgetNeutral(W);
        if (o.animateEnter && !o.skipAnim && !W.dockMode) playFloatEnter(W);
        if (!W.remote) ensureConvPins(convOf(W));
        syncWidgetKeyShield();
        notifyRuntimes();
        return;
      }
      if (typeof W.card.showPopover !== 'function') return;
      if (floatW && floatW !== W) dock(floatW, false);
      if (W.expanded) { W.returnToFloat = false; collapseFull(W, false); }
      const heldH = Math.round(W.card.offsetHeight);
      W.floating = true;
      floatW = W;
      if (!W.frame) load(W);                                   // a floating card always has room for its frame
      W.dockMode = host.isPhone();
      W.dockMin = false;
      W.floatRect = initialFloatRect(W);
      W.heldText = el('span');
      W.heldBtn = el('button', { type: 'button', class: 'lw-act ctl-face', onclick: () => dock(W) });
      W.held = el('div', { class: 'lw-held', style: `height:${heldH}px` }, ico('float', 14), W.heldText, W.heldBtn);
      heldLabels(W);
      W.card.after(W.held);
      W.dockBox = W.held.closest('#messages, .ext-thread-scroll');
      W.card.classList.add('is-floating');
      W.card.classList.toggle('is-dock', W.dockMode);
      if (W.dockMode && W.dockBox) W.dockBox.classList.add('lw-dock-pad');
      W.card.popover = 'manual';
      W.card.showPopover();
      W.lastFocusedAt = ++focusSeq;
      if (o.focus !== false && !W.dockMode) focusedWidget = W;
      resyncHigherTopLayerOverlays();
      paint(W, { skipFocusKeep: true });                                                // the Dock face, and the private chip moves into the strip
      paintDockBtn(W);
      bindFloatListeners(W);
      watchComposer(W);
      placeFloat(W);
      if (W.floating) fit(W, true);
      if (o.focus !== false && W.floating) focusWidgetNeutral(W);
      syncTopStageCard();
      if (W.floating && !W.dockMode) root.dispatchEvent(new Event('lyra:top-layer-sync'));
    }
    // settle false: the card is being torn down (no distance or cap check for a frame that goes anyway).
    function dock(W, refocus = true, settleAfter = true) {
      if (!W.floating) return;
      W.restoreExpanded = false;
      dismissSelUI(W);
      cancelFloatAnim(W);
      if (panW === W) endCardPan(W, true);
      if (W.staged && (!W.placeholder || !W.placeholder.isConnected)) {
        closeRuntime(W.key, { reason: 'close' });
        return;
      }
      const wasFocused = focusedWidget === W;
      W.floating = false;
      W.pendingFrameFocus = false;
      W.frameFocused = false;
      if (W.stopTrack) W.stopTrack(true);
      dropSnap(W);
      W.card.classList.remove('is-snapped');
      if (floatW === W) floatW = null;
      document.removeEventListener('keydown', W.onFloatKey, true);
      root.removeEventListener('resize', W.onFloatResize);
      unwatchComposer(W);
      W.placedRect = null;
      if (W.dockBox) { W.dockBox.classList.remove('lw-dock-pad'); W.dockBox.style.removeProperty('--lw-dock-h'); }
      W.dockBox = null;
      W.dockMode = W.dockMin = false;
      if (W.staged) {
        if (W.card.matches && W.card.matches(':popover-open')) {
          suppressingFocusClear++;
          try { W.card.hidePopover(); } catch (_e) { /* ignored */ }
          finally { suppressingFocusClear--; }
        }
        W.card.removeAttribute('popover');
        W.card.inert = false;
        W.card.removeAttribute('aria-hidden');
        W.card.classList.remove('is-staged', 'is-floating', 'is-dock', 'is-min', 'is-minimized', 'is-minimizing', 'is-top-card', 'is-focused', 'is-unfocused');
        for (const p of ['left', 'top', 'width', 'height', 'z-index']) W.card.style.removeProperty(p);
        W.card.style.transform = '';
        W.card.style.transformOrigin = '';
        W.staged = false;
        W.minimized = false;
        W.grandfathered = false;
        if (wasFocused) focusedWidget = null;
        syncTopStageCard();
        const ph = W.placeholder;
        W.placeholder = null;
        if (useStageInlineFallback(W.scope, W.remote)) {
          W.stageInline = true;
          W.inlineAnchor = el('div', { class: 'lw-inline-anchor', 'data-widget-anchor': String(W.mid) });
          W.inlineAnchor._lw = W;
          W.card.classList.add('is-stage-inline');
          ph.replaceWith(W.inlineAnchor);
        } else if (supportsMoveBefore()) {
          ph.parentNode.moveBefore(W.card, ph);
          ph.remove();
          maybeRemoveStage();
        } else {
          ph.replaceWith(W.card);
          maybeRemoveStage();
        }
        if (isNarrowPhone()) clearPhoneInlineBody(W);
        observe(W, 0);
        paintDockBtn(W);
        paint(W);
        if (!isNarrowPhone()) {
          postViewport(W);
          snapInline(W);
        }
        if (W.stageInline) startStageInline(W);
        syncAllStageInline(W);
        scheduleStageInlineSync();
        if (refocus && W.card.isConnected) focusInlineReturn(W);
        if (settleAfter && !isNarrowPhone()) {
          W.keepUntil = Date.now() + 2000;
          settle(W);
        }
        if (W.chatGapPending && W.port && chatOn(W)) recoverChat(W);
        notifyRuntimes();
        return;
      }
      if (W.card.matches(':popover-open')) {
        suppressingFocusClear++;
        try { W.card.hidePopover(); } catch (_e) { /* ignored */ }
        finally { suppressingFocusClear--; }
      }
      W.card.removeAttribute('popover');
      W.card.classList.remove('is-floating', 'is-dock', 'is-min', 'is-top-card', 'is-focused', 'is-unfocused');
      for (const p of ['left', 'top', 'width', 'height']) W.card.style.removeProperty(p);
      W.card.style.transform = '';
      W.card.style.transformOrigin = '';
      if (wasFocused) focusedWidget = null;
      if (isNarrowPhone()) clearPhoneInlineBody(W);
      paintDockBtn(W);
      paint(W);                                                // back to Float, with Reload and Collapse
      syncInlinePreview(W);
      W.held && W.held.remove();
      W.held = W.heldText = W.heldBtn = null;
      syncTopStageCard();
      if (!isNarrowPhone()) {
        postViewport(W);
        snapInline(W);
      }
      syncAllStageInline(W);
      scheduleStageInlineSync();
      root.dispatchEvent(new Event('lyra:top-layer-sync'));
      if (refocus && W.card.isConnected) focusInlineReturn(W);
      if (settleAfter && !isNarrowPhone()) {
        W.keepUntil = Date.now() + 2000;             // R6: just back inline, it gives up its frame last
        settle(W);
      }
    }
    function focusInlineReturn(W) {
      const ft = (W.floatBtn && !W.floatBtn.hidden && W.floatBtn.getClientRects().length) ? W.floatBtn
        : ((W.moreBtn && !W.moreBtn.hidden && W.moreBtn.getClientRects().length) ? W.moreBtn : W.expandBtn);
      if (!ft || !ft.isConnected) return;
      ft.focus({ preventScroll: true });
      requestAnimationFrame(() => {
        if (!W.floating && ft.isConnected && document.activeElement === document.body) ft.focus({ preventScroll: true });
      });
    }
    // R3: back inline, a docked card follows the frame rules again: beyond three screens from the reader it unloads
    // (unless the keyboard is inside its frame), and it never keeps a frame past the cap.
    function settle(W) {
      const target = anchorNodeOf(W);
      if (!W.frame || !target || !target.isConnected) return;
      const box = target.closest('#messages, .ext-thread-scroll');
      const b = box ? box.getBoundingClientRect() : { top: 0, bottom: innerHeight, height: innerHeight };
      const r = target.getBoundingClientRect(), h = b.height || innerHeight;
      const visible = inView(W);
      if ((r.bottom < b.top - 3 * h || r.top > b.bottom + 3 * h) && !W.box.contains(document.activeElement)) { unload(W); return; }
      if (!W.staged && !W.floating && !W.expanded && stagedMountedCount(W) >= cap()) { unload(W); return; }
      const o = others(W);
      if (o.length + stagedMountedCount(W) >= cap()) {
        if (visible) touch(W);
        if (visible || o.some((x) => !inView(x))) makeRoom(W, visible);
        else unload(W);
      }
    }
    function toggleDockMin(W) {
      if (!W.floating || !W.dockMode) return;
      W.dockMin = !W.dockMin;
      W.card.classList.toggle('is-min', W.dockMin);
      paintDockBtn(W);
      placeFloat(W);
    }
    function onHeadDblClick(W, ev) {
      if (ev.button !== 0 || ev.ctrlKey || ev.metaKey || ev.altKey || ev.shiftKey) return;
      if (ev.sourceCapabilities && ev.sourceCapabilities.firesTouchEvents) return;
      const isCoarse = typeof root.matchMedia === 'function' && root.matchMedia('(hover: none), (pointer: coarse)').matches;
      if (isNarrowPhone() || isCoarse || W.dockMode) return;
      if (ev.target && ev.target.closest && ev.target.closest(HEAD_INTERACTIVE_SEL)) return;
      if (collapsed.has(W.key) || W.minimized || activeMenuW === W || document.querySelector('dialog[open]')) return;
      ev.preventDefault();
      if (W.expanded) collapseFull(W);
      else expand(W);
    }
    function track(W, ev, move, onCancel, opts) {
      if (activeTrack) activeTrack(false, true);
      const o = opts || {};
      const deadzone = Number(o.deadzone) || 0;
      const requireMove = !!o.requireMove || deadzone > 0;
      const sx = typeof o.startX === 'number' ? o.startX : ev.clientX;
      const sy = typeof o.startY === 'number' ? o.startY : ev.clientY;
      const t = ev.currentTarget;
      const pid = ev.pointerId;
      let captured = false, moved = !requireMove;
      const beginCapture = () => {
        if (captured) return;
        captured = true;
        document.body.classList.add('is-lw-dragging');
      };
      // From the press, not from the first move: a quick hand's first move can land on this or a neighbor's frame,
      // which would steal it and every move after it (Task #447 / #470).
      document.body.classList.add('is-lw-tracking');
      try { t.setPointerCapture(pid); } catch (_e) { /* the pointer is gone */ }
      if (!requireMove) beginCapture();
      let raf = 0, lostTimer = 0, last = null, finished = false;
      const noteMove = (e, fromMove) => {
        if (!moved) {
          const dist = Math.hypot(e.clientX - sx, e.clientY - sy);
          if (deadzone > 0 ? dist < deadzone : dist <= 0) return false;
          moved = true;
          beginCapture();
        }
        last = e;
        if (fromMove && typeof o.onSample === 'function') o.onSample(e);
        return true;
      };
      const onMove = (e) => {
        if (e.pointerId !== pid) return;
        if (e.pointerType === 'mouse' && (e.buttons & 1) === 0) { done(false, 'released'); return; }
        if (lostTimer) { clearTimeout(lostTimer); lostTimer = 0; }
        if (!noteMove(e, true)) return;
        if (!raf) raf = requestAnimationFrame(() => { raf = 0; if (!finished && last && W.floating && !W.minimized) move(last, false); });
      };
      const onEsc = (e) => {
        if (e.key !== 'Escape') return;
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
        done(true);
      };
      const onBlur = () => done(false, 'abort');
      const onCancelEv = (e) => {
        if (e.pointerId !== pid) return;
        done(false, 'abort');
      };
      const onLost = (e) => {
        if (e.pointerId !== pid) return;
        if ((e.buttons & 1) !== 0) return;
        if (!lostTimer) lostTimer = root.setTimeout(() => { lostTimer = 0; done(false, 'released'); }, 0);
      };
      // The release counts as a move: before the shield is drawn (one frame), a neighbor's frame still takes the moves that
      // land on it, and a quick hand may have no others (Task #486).
      const onUp = (e) => {
        if (e.pointerId !== pid) return;
        noteMove(e, false);
        done(false);
      };
      // lost: the pointer went away without a pointerup ('abort': blur, pointercancel, re-entrant track; 'released':
      // lostpointercapture or mouse pointermove with buttons === 0 after an off-window release). An ordinary drag or resize
      // keeps the place it reached (Task #390); one that owns o.lost decides whether to restore or commit (Task #479/#513).
      const done = (cancelled, lost) => {
        if (finished) return;
        finished = true;
        if (lostTimer) { clearTimeout(lostTimer); lostTimer = 0; }
        root.removeEventListener('pointermove', onMove, true);
        root.removeEventListener('pointerup', onUp, true);
        root.removeEventListener('pointercancel', onCancelEv, true);
        t.removeEventListener('lostpointercapture', onLost);
        root.removeEventListener('blur', onBlur);
        document.removeEventListener('keydown', onEsc, true);
        try {
          if (typeof t.releasePointerCapture === 'function' && (typeof t.hasPointerCapture !== 'function' || t.hasPointerCapture(pid))) {
            t.releasePointerCapture(pid);
          }
        } catch (_e) { /* already released */ }
        cancelAnimationFrame(raf);
        const releasing = !cancelled && (!lost || lost === 'released');
        try {
          if (!cancelled && moved && last && W.floating && !W.minimized) move(last, releasing);
          if (!cancelled && moved && lost && typeof o.lost === 'function') cancelled = !!o.lost(lost);
          if (cancelled) {
            if (moved && typeof onCancel === 'function') onCancel();
          } else if (moved && typeof o.commit === 'function') o.commit();
        } finally {                                    // whatever happens above, no widget stays shielded
          document.body.classList.remove('is-lw-tracking', 'is-lw-dragging');
          if (W.stopTrack === done) W.stopTrack = null;
          if (activeTrack === done) activeTrack = null;
        }
        if (!cancelled && moved && W.floating && !W.dockMode && W.floatRect) writeFloatRect(W.key, W.floatRect);
        if (typeof o.onEnd === 'function') o.onEnd(cancelled, moved);
      };
      W.stopTrack = done;
      activeTrack = done;
      root.addEventListener('pointermove', onMove, true);
      root.addEventListener('pointerup', onUp, true);
      root.addEventListener('pointercancel', onCancelEv, true);
      t.addEventListener('lostpointercapture', onLost);
      root.addEventListener('blur', onBlur);
      document.addEventListener('keydown', onEsc, true);
    }
    function startDrag(W, ev) {
      if (!W.floating || W.dockMode || W.minimized || ev.button !== 0 || ev.target.closest(HEAD_INTERACTIVE_SEL)) return;
      if (document.body.classList.contains('is-viewport-pan-ready') || document.body.classList.contains('is-viewport-panning')) return;
      ev.preventDefault();
      dismissSelUI();
      const prevFocused = prevFocusedForEvent(ev);
      const wasAlreadyFocused = prevFocused === W && (!!W.frameFocused || !!(W.card && W.card.contains(document.activeElement)));
      const hadFrameFocus = wasAlreadyFocused && !!(W.frame && (document.activeElement === W.frame || W.frameFocused));
      if (W.staged) focusRuntime(W);
      else if (isDesktopWindowCard(W)) activateWidgetWindow(W, { fromPointer: true });
      if (!wasAlreadyFocused && W.card && W.card.isConnected) {
        focusCardSurface(W, { noZoomPan: true, force: true });
      }
      const sx = ev.clientX, sy = ev.clientY;
      let r0 = Object.assign({}, W.placedRect || W.floatRect || defaultRect());
      // Task #479: held = it owns the snap (torn: and shows it now), home = the floating place a snap or a cancel keeps.
      const held = snapKey === W.key, torn = held && W.card.classList.contains('is-snapped');
      const home = torn ? W.floatRect : r0, from = boardPoint(sx, sy).x, edge = Math.min(SNAP.edge, from - 8);
      const tearR0 = torn ? (() => {
        const { w, h } = clampRect(home);
        return { x: from - (from - r0.x) / r0.w * w, y: r0.y, w, h };
      })() : r0;
      let snap = null, lastSnapAt = 0;
      const inSnapBand = (px, pushed, k, pushLimit) => px <= edge + k || pushed <= pushLimit;
      const resolveSnap = () => {
        const m = W.motion;
        if (m.snap === undefined) m.snap = hasExpanded() ? null : snapRect();
        return m.snap;
      };
      // At the edge means the pointer reached it, or the widget was pushed well past it. Once shown, the preview holds
      // through small pointer jitter (SNAP.hold), and a quick finger-lift rebound on release still commits (Task #513).
      const snapFor = (e, dx, releasing) => {
        const px = boardPoint(e.clientX, 0).x, pushed = Math.max(0, r0.x) + dx, now = performance.now();
        const k = snap ? SNAP.hold : 0;
        if (inSnapBand(px, pushed, k, k - SNAP.push)) {
          const target = resolveSnap();
          if (target) lastSnapAt = now;
          return target;
        }
        if (releasing && lastSnapAt && now - lastSnapAt <= SNAP.latchMs && inSnapBand(px, pushed, SNAP.rebound, 0)) {
          return resolveSnap();
        }
        if (!inSnapBand(px, pushed, SNAP.rebound, 0)) lastSnapAt = 0;
        return null;
      };
      track(W, ev, (e, releasing) => {
        if (W.dockMode) return;
        const fresh = !W.motion, m = W.motion || beginMotion(W, false), sc = zoomScale();
        if (fresh && held) {
          setSnap(null);
          if (torn) {
            // The floating size comes back under the pointer, held at the same share of the header.
            r0 = Object.assign({}, tearR0);
            W.floatRect = r0;
            placeFloat(W);
          }
        }
        const next = snapFor(e, (e.clientX - sx) / sc, !!releasing);
        if (next !== snap) { snap = next; showSnapPreview(snap, W); }
        const r = W.floatRect = W.placedRect = clampRect({ x: r0.x + (e.clientX - sx) / sc, y: r0.y + (e.clientY - sy) / sc, w: r0.w, h: r0.h },
          false, false, motionBox(W));
        W.card.style.transform = `translate3d(${r.x - m.base.x}px, ${r.y - m.base.y}px, 0)`;
      }, () => { W.floatRect = home; if (held && !snapKey) setSnap(W.key); }, {
        deadzone: torn ? SNAP.tear : 4,
        startX: sx,
        startY: sy,
        onSample: (e) => {
          const sc = zoomScale(), px = boardPoint(e.clientX, 0).x;
          const base = W.motion ? r0 : tearR0;
          const pushed = Math.max(0, base.x) + (e.clientX - sx) / sc;
          if (inSnapBand(px, pushed, 0, -SNAP.push)) {
            if (!hasExpanded() && (W.motion && W.motion.snap !== undefined ? W.motion.snap : snapRect())) {
              lastSnapAt = performance.now();
            }
          } else if (!inSnapBand(px, pushed, SNAP.rebound, 0)) {
            lastSnapAt = 0;
          }
        },
        lost: (why) => (why === 'released' && !!snap && !torn) ? false : (!!snap || torn),
        commit: () => { if (snap && snapRect()) { W.floatRect = home; takeSnap(W); } },
        onEnd: (cancelled, moved) => {
          snap = null;
          showSnapPreview(null);
          endMotion(W);
          if (!cancelled && moved && hadFrameFocus && W.floating && !W.minimized && !W.expanded && W.frame && W.frame.isConnected) {
            enterFrame(W, { preserve: true });
          }
        },
      });
    }
    function startResize(W, ev) {
      if (!W.floating || W.dockMode || W.minimized || ev.button !== 0 || W.card.classList.contains('is-snapped')) return;
      if (document.body.classList.contains('is-viewport-pan-ready') || document.body.classList.contains('is-viewport-panning')) return;
      ev.preventDefault();
      ev.stopPropagation();
      dismissSelUI();
      const prevFocused = prevFocusedForEvent(ev);
      const wasAlreadyFocused = prevFocused === W && (!!W.frameFocused || !!(W.card && W.card.contains(document.activeElement)));
      if (W.staged) focusRuntime(W);
      else if (isDesktopWindowCard(W)) activateWidgetWindow(W, { fromPointer: true });
      if (!wasAlreadyFocused && W.card && W.card.isConnected) {
        focusCardSurface(W, { noZoomPan: true, force: true });
      }
      const sx = ev.clientX, sy = ev.clientY, r0 = Object.assign({}, W.placedRect || W.floatRect || defaultRect()), held = snapKey === W.key;
      track(W, ev, (e) => {
        if (W.dockMode) return;
        if (!W.motion) { beginMotion(W, true); dropSnap(W); }
        const sc = zoomScale();
        W.floatRect = clampRect({ x: r0.x, y: r0.y, w: r0.w + (e.clientX - sx) / sc, h: r0.h + (e.clientY - sy) / sc }, true, false, motionBox(W));
        placeFloat(W);
      }, () => { W.floatRect = r0; if (held && !snapKey) setSnap(W.key); }, { deadzone: 0, requireMove: true, startX: sx, startY: sy, onEnd: () => endMotion(W) });
    }
    function minimizeRuntime(W, opts) {
      if (typeof W === 'number' || typeof W === 'string') W = cardOfRuntime(W);
      if (!W || !W.staged || W.minimized) return false;
      dropSpaceArm(W);
      const wasFocused = focusedWidget === W;
      const hadFocus = !!(W.frameFocused || (W.card && W.card.contains(document.activeElement)));
      const wasExpanded = !!W.expanded;
      W.restoreExpanded = wasExpanded && !isNarrowPhone();   // Task #430: a phone opens everything in full view anyway
      const wantFade = !W.dockMode && !wasExpanded && !isNarrowPhone() && !(opts && (opts.auto || opts.skipAnim))
        && !reducedMotion() && W.card && W.card.isConnected && typeof W.card.animate === 'function';
      cancelFloatAnim(W);
      W.pendingFrameFocus = false;
      W.frameFocused = false;
      if (W.stopTrack) W.stopTrack(true);
      if (panW === W) endCardPan(W, true);
      if (W.expanded) {
        W.returnToFloat = false;
        if (isNarrowPhone()) { exitFullLayer(W); W.returnToStage = false; }
        else collapseFull(W, false, { forMinimize: true });
      }
      if (isNarrowPhone()) {
        W.floating = false;
        W.dockMode = false;
        W.dockMin = false;
        W.card.classList.remove('is-floating', 'is-dock', 'is-min');
        for (const p of ['left', 'top', 'width', 'height', 'z-index']) W.card.style.removeProperty(p);
      }
      W.openEpoch = (W.openEpoch || 0) + 1;
      cancelPendingOpens(W, 'minimized', 'Restore the widget to open images.');
      closeWidgetLightbox(W);
      if (activeMenuW === W) closeMenus();
      if (W.onFloatKey) document.removeEventListener('keydown', W.onFloatKey, true);
      unwatchComposer(W);
      if (W.onFloatResize) root.removeEventListener('resize', W.onFloatResize);
      if (W.dockBox) { W.dockBox.classList.remove('lw-dock-pad'); W.dockBox.style.removeProperty('--lw-dock-h'); }
      W.minimized = true;
      dismissSelUI(W);
      W.card.inert = true;
      W.card.setAttribute('aria-hidden', 'true');
      const nextVis = (wasFocused && !isNarrowPhone() && !(opts && opts.auto)) ? topVisibleWindowCard(W) : null;
      if (wasFocused) focusedWidget = nextVis;
      syncTopStageCard();
      postViewport(W);
      notifyRuntimes();
      if (wasFocused && nextVis && !(opts && opts.focusTarget)) {
        focusWidgetNeutral(nextVis, { preserve: true });
      } else if (hadFocus) {
        rescueFocusFrom(W, opts && opts.focusTarget, true);
      }
      const demoteCardPopover = () => {
        if ((W.minimized || !hasExpanded()) && W.card && ((W.card.matches && W.card.matches(':popover-open')) || W.card.hasAttribute('popover'))) {
          if (W.card.matches && W.card.matches(':popover-open')) {
            suppressingFocusClear++;
            try { W.card.hidePopover(); } catch (_e) { /* ignored */ }
            finally { suppressingFocusClear--; }
          }
          W.card.removeAttribute('popover');
        }
      };
      if (wantFade) {
        W.card.classList.add('is-minimizing');
        W.card.style.transformOrigin = floatAnimOrigin(W);
        const anim = W.card.animate(
          [
            { opacity: 1, transform: 'none' },
            { opacity: 0, transform: 'translateY(4px) scale(.98)' },
          ],
          { duration: 140, easing: 'cubic-bezier(.4,0,1,1)', fill: 'forwards' }
        );
        W.floatAnim = anim;
        W.floatAnimKind = 'exit';
        anim.onfinish = () => {
          if (W.floatAnim !== anim) return;
          W.floatAnim = null;
          W.floatAnimKind = null;
          if (W.card) {
            W.card.classList.remove('is-minimizing');
            if (W.minimized) W.card.classList.add('is-minimized');
            W.card.style.transformOrigin = '';
          }
          demoteCardPopover();
          try { anim.cancel(); } catch (_e) {}
        };
        anim.oncancel = () => {
          if (W.floatAnim === anim) {
            W.floatAnim = null;
            W.floatAnimKind = null;
            if (W.card) {
              W.card.classList.remove('is-minimizing');
              W.card.style.transformOrigin = '';
            }
            demoteCardPopover();
          }
        };
      } else {
        W.card.classList.add('is-minimized');
        demoteCardPopover();
      }
      return true;
    }
    function restoreRuntime(midOrKey, opts) {
      cancelDeferredFocusRestore();
      const W = cardOfRuntime(midOrKey);
      if (!W || !W.staged || isEnded(W)) return false;
      const narrow = isNarrowPhone();
      if (!W.minimized) {
        if (narrow && !W.expanded) { expand(W, { focus: !(opts && opts.focus === false), keepAtriumOpen: !!(opts && opts.keepAtriumOpen) }); return true; }
        focusRuntime(W, { focus: !(opts && opts.focus === false), preserveFrame: true });
        return true;
      }
      cancelFloatAnim(W);
      const wantExpanded = !!W.restoreExpanded && !narrow && !collapsed.has(W.key);
      W.restoreExpanded = false;
      while (visibleStagedCards().length >= visibleCap()) {
        const victim = lruVisibleStaged(W);
        if (!victim) break;
        minimizeRuntime(victim, { auto: true, skipAnim: true });
      }
      W.minimized = false;
      W.card.inert = false;
      W.card.removeAttribute('aria-hidden');
      W.card.classList.remove('is-minimized', 'is-minimizing');
      if (narrow) {
        W.floating = false;
        W.dockMode = false;
        W.dockMin = false;
        W.card.classList.remove('is-floating', 'is-dock', 'is-min');
        for (const p of ['left', 'top', 'width', 'height', 'z-index']) W.card.style.removeProperty(p);
        expand(W, { focus: !(opts && opts.focus === false), keepAtriumOpen: !!(opts && opts.keepAtriumOpen) });
        return true;
      }
      // Minimized from full view: straight back to it, with no floating step. Exit full view returns to the saved rect.
      if (wantExpanded) {
        expand(W, { focus: !(opts && opts.focus === false), keepAtriumOpen: !!(opts && opts.keepAtriumOpen) });
        return true;
      }
      const wantDock = host.isPhone();
      if (!W.floating || W.dockMode !== wantDock) {
        W.floating = true;
        W.dockMode = wantDock;
        W.dockMin = false;
        W.card.classList.add('is-floating');
        W.card.classList.toggle('is-dock', W.dockMode);
        W.card.classList.remove('is-min');
        for (const p of ['left', 'top', 'width', 'height']) W.card.style.removeProperty(p);
      }
      paint(W);
      paintDockBtn(W);
      bindFloatListeners(W);
      watchComposer(W);
      focusRuntime(W);
      placeFloat(W);
      fit(W, true);
      postViewport(W);
      if (opts && opts.focus && W.card.isConnected) {
        focusWidgetNeutral(W);
      }
      notifyRuntimes();
      if (!(opts && opts.skipAnim) && !W.dockMode) playFloatEnter(W);
      return true;
    }
    function closeRuntime(midOrKey, opts) {
      const W = cardOfRuntime(midOrKey);
      if (!W) return false;
      cancelFloatAnim(W);
      dropSpaceArm(W);
      W.restoreExpanded = false;
      W.pendingFrameFocus = false;
      const o = opts || {};
      const wasFocused = focusedWidget === W;
      const hadFocus = !o.silent && !!(W.card && W.card.contains(document.activeElement));
      if (W.stopTrack) W.stopTrack(true);
      if (W.renameAbort) { try { W.renameAbort.abort(); } catch (_e) {} W.renameAbort = null; }
      if (activeMenuW === W) closeMenus();
      if (W.dialogs) closeDialogs(W);
      if (W.expanded) { W.returnToFloat = false; exitFullLayer(W); W.returnToStage = false; }
      if (W.card && W.card.matches && W.card.matches(':popover-open')) {
        suppressingFocusClear++;
        try { W.card.hidePopover(); } catch (_e) { /* ignored */ }
        finally { suppressingFocusClear--; }
        W.card.removeAttribute('popover');
      }
      if (panW === W) endCardPan(W, true);
      if (W.onFloatKey) document.removeEventListener('keydown', W.onFloatKey, true);
      if (W.onFloatResize) root.removeEventListener('resize', W.onFloatResize);
      if (W.onDocKey) document.removeEventListener('keydown', W.onDocKey, true);
      if (W.fullFocusEnd) { W.fullFocusEnd.remove(); W.fullFocusEnd = null; }
      if (W.onFullFocusIn) document.removeEventListener('focusin', W.onFullFocusIn, true);
      if (W.onStageResize) root.removeEventListener('resize', W.onStageResize);
      unwatchComposer(W);
      stopStageInline(W);
      if (W.dockBox) { W.dockBox.classList.remove('lw-dock-pad'); W.dockBox.style.removeProperty('--lw-dock-h'); W.dockBox = null; }
      clearTimeout(W.freshTimer);
      dismissSelUI(W);
      if (W.standaloneComments) { try { W.standaloneComments.resetConv(); } catch (_e) {} W.standaloneComments = null; }
      teardownFrame(W);
      const obsNode = anchorNodeOf(W);
      if (obsNode && W.obs) { W.obs.near.unobserve(obsNode); W.obs.far.unobserve(obsNode); W.obs.seen.unobserve(obsNode); }
      if (W.card) { W.card._lw = null; W.card.remove(); }
      if (audioMod && !W.remote) audioMod.detachWidget(W.key, true);
      if (o.purgeAudio && !W.remote && W.scope === 'local') purgeRevokedAudioCache(W.mid);
      if ((o.revoked || o.reason === 'revoked') && !W.remote && W.scope === 'local') purgeRevokedFilesRemembered(W.mid);
      if (o.revoked || o.reason === 'revoked' || o.ended || o.reason === 'ended' || o.fromTeardown) {
        clearLastClosedWidget({ key: W.key });
      }
      const ph = W.placeholder;
      const savedM = W.m;
      const savedEnv = W.env;
      W.placeholder = null;
      W.phoneStagedFull = false;
      W.staged = false;
      W.floating = false;
      W.minimized = false;
      W.grandfathered = false;
      if (floatW === W) floatW = null;
      cards.delete(W.key);
      dropSnap(W);
      const nextVis = (!o.silent && !o.focusTarget && !isNarrowPhone() && wasFocused) ? topVisibleWindowCard(W) : null;
      if (wasFocused) focusedWidget = nextVis;
      syncTopStageCard();
      maybeRemoveStage();
      if (nextVis) focusWidgetNeutral(nextVis, { preserve: true });
      else if (hadFocus) rescueFocusFrom(W, o.focusTarget, true);
      if (ph && ph.isConnected) {
        if (o.revoked || o.reason === 'revoked' || o.fromTeardown) {
          ph.remove();
          syncAllStageInline(null);
          scheduleStageInlineSync();
        } else if (savedM) {
          const freshSlot = el('div', { class: 'lw-slot' });
          ph.replaceWith(freshSlot);
          const nextM = o.ended
            ? Object.assign({}, savedM, { widget: Object.assign({}, savedM.widget, { ended: true }) })
            : savedM;
          mount(freshSlot, nextM, savedEnv);
          syncAllStageInline(null);
          scheduleStageInlineSync();
        } else {
          ph.remove();
          syncAllStageInline(null);
          scheduleStageInlineSync();
        }
      }
      if (!o.silent) notifyRuntimes();
      return true;
    }
    async function openRuntime(midOrKey, opts) {
      cancelDeferredFocusRestore();
      const o = opts || {};
      const cancelled = () => typeof o.isCancelled === 'function' && !!o.isCancelled();
      const isRemote = !!o.remote;
      let scope = 'local';
      let orgId = null;
      let id = null;
      if (isRemote) {
        orgId = posInt(Number(o.orgId));
        if (typeof midOrKey === 'string' && midOrKey.startsWith('org:')) {
          const parts = midOrKey.split(':');
          if (!orgId) orgId = posInt(Number(parts[1]));
          id = posInt(Number(parts[2]));
        } else {
          id = posInt(Number(midOrKey));
        }
        if (!orgId || !id) return { ok: false, reason: 'invalid_id' };
        if (!o.env || typeof o.env.api !== 'function') return { ok: false, reason: 'missing_env' };
        if (!(typeof host.atrium === 'function' && host.atrium('can', true))) return { ok: false, reason: 'owner_only' };
        scope = 'org:' + orgId;
      } else {
        id = posInt(Number(midOrKey));
        if (!id) return { ok: false, reason: 'invalid_id' };
      }
      const k = key(scope, id);
      if (cancelled()) return { ok: false, reason: 'cancelled', key: k };
      const existing = cards.get(k);
      if (existing && isEnded(existing)) {
        if (existing.staged) closeRuntime(k, { ended: true, reason: 'ended' });
        return { ok: false, reason: 'ended', key: k };
      }
      if (existing && existing.staged) {
        if (o.windowed && !isNarrowPhone()) {
          existing.restoreExpanded = false;
          if (existing.expanded) {
            existing.returnToStage = true;
            collapseFull(existing, false);
          }
        }
        if (existing.minimized) {
          if (o.expand && !isNarrowPhone()) existing.restoreExpanded = true;
          restoreRuntime(k, { focus: o.focus !== false, skipAnim: o.skipAnim, keepAtriumOpen: isRemote });
        } else if (o.expand && !existing.expanded && !collapsed.has(existing.key)) {
          expand(existing, { focus: o.focus !== false, keepAtriumOpen: isRemote });
        } else {
          focusRuntime(existing, { focus: o.focus !== false });
        }
        return { ok: true, reused: true, key: k };
      }
      if (o.probe && existing && isCancelled(existing)) return { ok: false, reason: 'ended', key: k };
      if (existing && cardLiveConnected(existing)) {
        const floatOpts = Object.assign({}, o, {
          animateEnter: !o.skipAnim && !o.expand,
          focus: o.expand ? false : o.focus,
        });
        if (o.expand && typeof floatOpts.onChooserFreed !== 'function') {
          floatOpts.onChooserFreed = () => openRuntime(isRemote ? k : id, o);
        }
        float(existing, floatOpts);
        const chooser = !existing.staged && reservedPersistentCount(k) >= persistentCap();
        if (existing.staged && o.expand && !existing.expanded && !collapsed.has(existing.key)) {
          expand(existing, { focus: o.focus !== false, keepAtriumOpen: isRemote });
        }
        return { ok: !!existing.staged, promoted: !!existing.staged, chooser, key: k };
      }
      const prevTok = pendingLaunches.get(k);
      if (prevTok) {
        if (isPendingLive(prevTok)) return { ok: false, reason: 'launching', key: k };
        pendingLaunches.delete(k);
      }
      const noRoom = (title) => {
        if (reservedPersistentCount(k) < persistentCap()) return null;
        openCloseChooser({
          targetTitle: title || ('Widget #' + id),
          triggerEl: o.triggerEl,
          onFreed: () => (typeof o.onChooserFreed === 'function' ? o.onChooserFreed() : openRuntime(isRemote ? k : id, o)),
          onCancel: typeof o.onChooserCancel === 'function' ? o.onChooserCancel : null,
        });
        return { ok: false, reason: 'capacity', chooser: true, key: k };
      };
      // A link may name a plain message, which needs no room: a probe asks only once it knows this is a widget.
      const full = o.probe ? null : noRoom(o.title);
      if (full) return full;
      const token = { isCancelled: cancelled, ended: false, stale: false };
      const sess0 = curSessionGen(), stage0 = stageSessionGen, acct0 = curAccountGen();
      const staleLaunch = () => cancelled() || pendingLaunches.get(k) !== token || curSessionGen() !== sess0 ||
        stageSessionGen !== stage0 || curAccountGen() !== acct0;
      const stateApi = isRemote ? o.env.api : host.api;
      pendingLaunches.set(k, token);
      notifyRuntimes();
      try {
        let st, readAt = 0;
        try { st = await stateApi('GET', `/api/v1/messages/${id}/widget`); readAt = Date.now(); }
        catch (e) {
          if (token.ended) return { ok: false, reason: 'ended', key: k };
          if (staleLaunch()) return { ok: false, reason: 'cancelled', key: k };
          if (isRevokedError(e)) {
            // A link may name a plain message, and a Guest gets the same answer for that as for a hidden or missing one. The
            // jump never waits for the audio module, which loads only if this browser has saved audio of that widget.
            if (!o.probe) { if (!isRemote) await purgeRevokedAudioCache(id); }
            else if (typeof host.hasAudioHint === 'function' && host.hasAudioHint(id)) purgeRevokedAudioCache(id);
            return { ok: false, reason: 'revoked', code: errorCode(e), status: e && e.status, key: k };
          }
          if (isRemote && (e && (e.status === 401 || errorCode(e) === 'session_changed'))) {
            return { ok: false, reason: 'unauthorized', key: k };
          }
          if (isRemote && e && e.status === 0) {
            return { ok: false, reason: 'unreachable', key: k };
          }
          return { ok: false, reason: 'error', key: k };
        }
        if (token.ended) return { ok: false, reason: 'ended', key: k };
        if (staleLaunch()) return { ok: false, reason: 'cancelled', key: k };
        // A link to a widget whose message was cancelled shows its row in the chat, like a link to one that has ended.
        if (!st || (o.probe && st.cancelled) || (st.mode !== 'static' && st.ended)) return { ok: false, reason: 'ended', key: k };
        let convId = posInt(o.convId) || posInt(st.conversation_id) || posInt(isRemote && o.env.convId) || null;
        if (!convId && !isRemote) {
          try {
            const loc = await host.api('GET', `/api/v1/messages/${id}/location`);
            if (token.ended) return { ok: false, reason: 'ended', key: k };
            if (staleLaunch()) return { ok: false, reason: 'cancelled', key: k };
            convId = posInt(loc && loc.conversation_id);
          } catch (e) {
            if (token.ended) return { ok: false, reason: 'ended', key: k };
            if (staleLaunch()) return { ok: false, reason: 'cancelled', key: k };
            if (isRevokedError(e)) {
              await purgeRevokedAudioCache(id);
              return { ok: false, reason: 'revoked', key: k };
            }
          }
        }
        if (!convId) return { ok: false, reason: 'no_conversation', key: k };
        const raced = cards.get(k);
        if (raced && isEnded(raced)) {
          if (raced.staged) closeRuntime(k, { ended: true, reason: 'ended' });
          return { ok: false, reason: 'ended', key: k };
        }
        if (raced && raced.staged) {
          if (raced.minimized) {
            if (o.expand && !isNarrowPhone()) raced.restoreExpanded = true;
            restoreRuntime(k, { focus: o.focus !== false, skipAnim: o.skipAnim, keepAtriumOpen: isRemote });
          } else if (o.expand && !raced.expanded && !collapsed.has(raced.key)) {
            expand(raced, { focus: o.focus !== false, keepAtriumOpen: isRemote });
          } else {
            focusRuntime(raced, { focus: o.focus !== false });
          }
          return { ok: true, reused: true, key: k };
        }
        if (raced && cardLiveConnected(raced)) {
          if (pendingLaunches.get(k) === token) pendingLaunches.delete(k);
          const floatOpts = Object.assign({}, o, {
            animateEnter: !o.skipAnim && !o.expand,
            focus: o.expand ? false : o.focus,
          });
          if (o.expand && typeof floatOpts.onChooserFreed !== 'function') {
            floatOpts.onChooserFreed = () => openRuntime(isRemote ? k : id, o);
          }
          float(raced, floatOpts);
          const chooser = !raced.staged && reservedPersistentCount(k) >= persistentCap();
          if (raced.staged && o.expand && !raced.expanded && !collapsed.has(raced.key)) {
            expand(raced, { focus: o.focus !== false, keepAtriumOpen: isRemote });
          }
          return { ok: !!raced.staged, promoted: !!raced.staged, chooser, key: k };
        }
        const lateFull = o.probe ? noRoom(st.display_name || st.custom_name || st.title) : null;
        if (lateFull) return lateFull;
        if (raced) teardown(raced, false);
        while (visibleStagedCards().length >= visibleCap()) {
          const victim = lruVisibleStaged(null);
          if (!victim) break;
          minimizeRuntime(victim, { auto: true });
        }
        const m = {
          id,
          conversation_id: convId,
          body: st.summary || '',
          widget: {
            mode: st.mode || 'live',
            rev: st.rev || 0,
            bundle_sha256: st.bundle_sha256,
            title: st.title || o.title || ('Widget #' + id),
            custom_name: 'custom_name' in st ? (st.custom_name || null) : null,
            display_name: st.display_name || st.custom_name || st.title || o.title || ('Widget #' + id),
            can_rename: isRemote ? false : Boolean(st.can_rename),
            quick_listed: !!st.quick_listed,
            can_quick_list: isRemote ? false : !!st.can_quick_list,
            summary: st.summary || '',
            ended: st.mode === 'static' ? false : !!st.ended,
            height_hint: st.height_hint || 280,
            has_private: st.private != null,
            has_audio: isRemote ? false : !!st.has_audio,
            is_guest_author: !!st.is_guest_author,
            author: st.author || null,
            controller: st.controller || null,
            bot: st.bot || null,
            bot_event_seq: st.bot_event_seq || 0,
            quiet_actions: !!st.quiet_actions,
            quiet_action_count: st.quiet_action_count,
            allow_collab_with_bot: st.allow_collab_with_bot,
          },
        };
        const narrow = isNarrowPhone();
        const W = {
          key: k,
          scope,
          mid: id,
          convId,
          m,
          env: isRemote ? o.env : { scope: 'local', convId },
          remote: isRemote,
          want: true,
          staged: true,
          floating: !narrow,
          minimized: false,
          grandfathered: false,
          launchedAt: Date.now() + Math.random(),
          dockMode: !narrow && host.isPhone(),
          dockMin: false,
          sha: m.widget.bundle_sha256,
          shaAhead: false,
          knownRev: m.widget.rev,
          summaryRev: m.widget.rev,
          summaryNow: m.widget.summary,
          summaryUnknown: false,
          state: st,
          updatedAt: st.updated_at,
          runtimeId: {
            org: isRemote ? scope : curOrgKey(),
            principal: isRemote ? (o.env.viewerId ?? null) : viewerIdNow(),
            sessionGen: sess0,
            mid: id,
          },
        };
        W.api = (method, path, body) => (isRemote ? W.env.api(method, path, body) : host.api(method, path, body));
        if (token.ended) return { ok: false, reason: 'ended', key: k };
        if (staleLaunch()) return { ok: false, reason: 'cancelled', key: k };
        // Task #447: this read is also the one the load needs, unless an event or a reconnect came in while it was out.
        const initialState = token.stale ? null : st;
        if (initialState) { W.readAt = readAt; noteRecords(W, st.records_rev); }
        applyBotMeta(W, null, m.widget);
        syncMediaManifest(W, st.media_ids, st.media, st.rev);
        cards.set(k, W);
        W.card = build(W);
        W.card._lw = W;
        W.floatRect = initialFloatRect(W);
        if (narrow || o.expand) {
          W.floating = false;
          W.dockMode = false;
          W.card.classList.add('is-staged');
          ensureStage().append(W.card);
          if (audioMod && !isRemote) audioMod.attachCard(W);
          paint(W);
          expand(W, { triggerEl: o.triggerEl, focus: o.focus !== false, keepAtriumOpen: isRemote, initialState });
          fetchWidgetComments(W);
          if (!isRemote) ensureConvPins(convId);
          return { ok: true, key: k };
        }
        W.card.classList.add('is-staged', 'is-floating');
        W.card.classList.toggle('is-dock', W.dockMode);
        ensureStage().append(W.card);
        if (audioMod && !isRemote) audioMod.attachCard(W);
        bindFloatListeners(W);
        watchComposer(W);
        focusRuntime(W);
        placeFloat(W);
        fit(W, true);
        paint(W);
        paintDockBtn(W);
        if (!o.skipAnim && !W.dockMode) playFloatEnter(W);
        makeRoom(W, true);
        load(W, { initialState });
        fetchWidgetComments(W);
        if (o.focus !== false) focusWidgetNeutral(W);
        if (!isRemote) ensureConvPins(convId);
        return { ok: true, key: k };
      } finally {
        if (pendingLaunches.get(k) === token) {
          pendingLaunches.delete(k);
          notifyRuntimes();
        }
      }
    }
    function onViewportBreakpoint() {
      const nowPhone = host.isPhone();
      const nowNarrow = isNarrowPhone();
      if (nowPhone === lastPhone && nowNarrow === lastNarrow) return;
      const wasPhone = lastPhone;
      const wasNarrow = lastNarrow;
      lastPhone = nowPhone;
      lastNarrow = nowNarrow;
      const all = stagedCards();
      for (const W of all) if (W.stopTrack) W.stopTrack(true);
      if (nowNarrow && !wasNarrow) {
        if (floatW && !floatW.staged) dock(floatW, false);
        const vis = visibleStagedCards().sort((a, b) => (b.lastFocusedAt || 0) - (a.lastFocusedAt || 0));
        for (let i = 1; i < vis.length; i++) minimizeRuntime(vis[i], { auto: true, skipAnim: true });
        if (vis[0]) {
          if (vis[0].floating && !vis[0].expanded) {
            const ae0 = document.activeElement;
            const hadFocus = !!(vis[0].card && vis[0].card.contains(ae0));
            vis[0].autoPromotedFull = true;
            expand(vis[0], {
              focus: hadFocus,
              preserveFrame: hadFocus && ae0 === vis[0].frame,
              surfaceOnly: hadFocus && ae0 !== vis[0].frame,
            });
          } else if (vis[0].expanded) {
            fit(vis[0], true);
          }
        }
        const byFocus = all.slice().sort((a, b) => (b.lastFocusedAt || 0) - (a.lastFocusedAt || 0));
        const pCap = persistentCap();
        for (let i = 0; i < byFocus.length; i++) byFocus[i].grandfathered = i >= pCap;
        trimInlineToCap();
        for (const W of cards.values()) {
          if (!W.staged && !W.expanded && W.card) {
            const ae = document.activeElement;
            const inHiddenAudio = !!(W.audioHost && ae && W.audioHost.contains(ae));
            const inPreviewFrame = !!(W.frame && ae === W.frame);
            const inBody = !!(W.box && ae && W.box.contains(ae));
            if (W.stageInline) {
              stopStageInline(W);
              const anc = W.inlineAnchor;
              if (anc && W.obs) { W.obs.near.unobserve(anc); W.obs.far.unobserve(anc); W.obs.seen.unobserve(anc); W.obs = null; }
              W.stageInline = false;
              W.card.classList.remove('is-stage-inline', 'is-clipped-out');
              for (const p of ['left', 'top', 'width', 'clip-path']) W.card.style.removeProperty(p);
              if (anc && anc.isConnected) {
                anc._lw = null;
                anc.replaceWith(W.card);
              }
              W.inlineAnchor = null;
              observe(W, 0);
            }
            clearPhoneInlineBody(W);
            paint(W);
            if ((inHiddenAudio || inPreviewFrame || inBody) && W.showAllBtn && isFocusableVisible(W.showAllBtn)) {
              W.showAllBtn.focus({ preventScroll: true });
            } else if (inHiddenAudio || inPreviewFrame || inBody) {
              W.moreBtn?.focus({ preventScroll: true });
            }
          }
        }
        maybeRemoveStage();
      } else if (!nowNarrow && wasNarrow) {
        for (const W of all) {
          W.grandfathered = false;
          if (W.expanded && W.autoPromotedFull) {
            exitFullLayer(W);
            W.returnToStage = false;
            W.floating = true;
            W.dockMode = nowPhone;
            W.dockMin = false;
            W.card.classList.add('is-floating');
            W.card.classList.toggle('is-dock', W.dockMode);
            paint(W);
            paintDockBtn(W);
            bindFloatListeners(W);
            watchComposer(W);
            focusRuntime(W);
            placeFloat(W);
            fit(W, true);
            postViewport(W);
          } else if (W.expanded) {
            W.returnToStage = true;
            fit(W, true);
            postViewport(W);
          } else if (W.floating && !W.minimized) {
            switchMode(W);
            placeFloat(W);
          }
        }
        for (const W of cards.values()) {
          if (!W.staged && W.card) {
            if (!W.expanded) {
              if (useStageInlineFallback(W.scope, W.remote) && !W.stageInline && W.card.isConnected) {
                if (W.obs) { W.obs.near.unobserve(W.card); W.obs.far.unobserve(W.card); W.obs.seen.unobserve(W.card); W.obs = null; }
                W.stageInline = true;
                W.inlineAnchor = el('div', { class: 'lw-inline-anchor', 'data-widget-anchor': String(W.mid) });
                W.inlineAnchor._lw = W;
                W.card.classList.add('is-stage-inline');
                W.card.replaceWith(W.inlineAnchor);
                ensureStage().append(W.card);
                observe(W, 0);
              }
              if (W.frame && W.contentH) size(W, W.contentH);
              else {
                W.body.style.height = Math.min(heightHint(W.m.widget.height_hint), heightCap()) + 'px';
                paint(W);
              }
            } else {
              syncInlinePreview(W);
            }
            if (audioMod && W.audioHost) audioMod.syncPlayer(W);
          }
          if (!W.staged && !W.frame && !W.loading && !W.failed && W.want && !collapsed.has(W.key) && cardLiveConnected(W) && inView(W)) {
            load(W);
          }
        }
      } else if (nowPhone !== wasPhone) {
        if (nowPhone) {
          const vis = visibleStagedCards().sort((a, b) => (b.lastFocusedAt || 0) - (a.lastFocusedAt || 0));
          for (let i = 1; i < vis.length; i++) minimizeRuntime(vis[i], { auto: true });
          if (vis[0] && vis[0].floating && !vis[0].expanded) { switchMode(vis[0]); placeFloat(vis[0]); }
          const byFocus = all.slice().sort((a, b) => (b.lastFocusedAt || 0) - (a.lastFocusedAt || 0));
          const pCap = persistentCap();
          for (let i = 0; i < byFocus.length; i++) byFocus[i].grandfathered = i >= pCap;
          trimInlineToCap();
        } else {
          for (const W of all) {
            W.grandfathered = false;
            if (W.floating && !W.minimized) { switchMode(W); placeFloat(W); }
          }
          for (const W of cards.values()) {
            if (!W.staged && !W.frame && !W.loading && !W.failed && W.want && !collapsed.has(W.key) && cardLiveConnected(W) && inView(W)) {
              load(W);
            }
          }
        }
      }
      for (const W of cards.values()) if (W.card) {
        syncInlinePreview(W);
        syncHeaderChrome(W);
        syncFullFocusEnd(W);
        if (nowNarrow !== wasNarrow && W.expanded) fit(W, true);
      }
      syncTopStageCard();
      notifyRuntimes();
    }
    root.addEventListener('resize', onViewportBreakpoint);
    // Capture before app.js's document-capture Tab blocker so desktop/inline trust prompts can Tab across Run widget, Retry, View as text & header controls.
    root.addEventListener('keydown', (ev) => {
      if (ev.key !== 'Tab' || ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing || ev.keyCode === 229) return;
      if (ev.defaultPrevented || activeTrack || activeMenuW || document.querySelector('dialog[open], #imgpop-dialog[open], .atrium-pop')) return;
      const t = ev.target && ev.target.closest ? ev.target : null;
      if (!t || t.closest('.lw-menu, .lw-dlg, [role="menu"], [role="listbox"]')) return;
      const card = t.closest('.lw-card[data-state="trust"]');
      const W = card && card._lw;
      if (!W || (W.expanded && isNarrowPhone())) return;
      if (otherPopoverOpen(W)) return;
      const stops = fullViewFocusables(W);
      if (!stops.length) return;
      ev.preventDefault();
      ev.stopPropagation();
      const next = nextFocusStop(stops, document.activeElement, ev.shiftKey);
      focusFromKeyboard(stops[next]);
    }, true);
    if (mqNarrowPhone && typeof mqNarrowPhone.addEventListener === 'function') mqNarrowPhone.addEventListener('change', onViewportBreakpoint);
    document.addEventListener('pointerdown', () => { clearKbdFocus(); if (pendingFocusRaf) cancelDeferredFocusRestore(); }, true);
    document.addEventListener('keydown', () => { if (pendingFocusRaf) cancelDeferredFocusRestore(); }, true);
    root.addEventListener('lyra:fed-org-state', (ev) => {
      const det = ev && ev.detail;
      if (det && det.orgId != null && det.status === 'signed_in') refreshScope('org:' + det.orgId);
    });
    root.addEventListener('lyra:atrium-layout', () => {
      const isDesk = !host.isPhone();
      for (const W of cards.values()) if (W.card && W.moreBtn) syncMoreIcon(W, isDesk);
    });

    const pinFetches = new Map();
    function canPinIn(cid) {
      if (cid == null) return false;
      if (typeof host.pins === 'function') return !!host.pins('can', cid);
      return typeof host.canPin === 'function' && !!host.canPin(cid);
    }
    function isConvReadOnlyIn(cid) {
      if (typeof host.pins === 'function') return !!host.pins('ro', cid);
      return typeof host.convReadOnly === 'function' && !!host.convReadOnly(cid);
    }
    function pinsEntryOf(cid) {
      if (cid == null) return null;
      if (typeof host.pins === 'function') return host.pins('get', cid);
      return typeof host.pinsOf === 'function' ? host.pinsOf(cid) : null;
    }
    function isMsgPinnedIn(mid, cid) {
      if (typeof host.isPinned === 'function') return !!host.isPinned(mid, cid);
      const e = pinsEntryOf(cid);
      return !!(e && Array.isArray(e.pins) && e.pins.some((p) => Number(p.message_id) === Number(mid)));
    }
    function isPinsAtCapIn(cid) {
      if (typeof host.pinAtCap === 'function') return !!host.pinAtCap(cid);
      const e = pinsEntryOf(cid);
      return !!(e && Array.isArray(e.pins) && e.pins.length >= (Number(e.limit) > 0 ? Number(e.limit) : 20));
    }
    function hasCachedPins(cid) {
      if (typeof host.hasPins === 'function') return !!host.hasPins(cid);
      return (typeof host.pins === 'function' || typeof host.pinsOf === 'function') ? !!pinsEntryOf(cid) : true;
    }
    function setMsgPinnedIn(mid, on, cid) {
      if (typeof host.pins === 'function') host.pins('set', cid, mid, on);
      else if (typeof host.setPinned === 'function') host.setPinned(mid, on, cid);
    }
    function ensureConvPins(cid) {
      const id = posInt(cid);
      if (!id || (typeof host.isGuest === 'function' && host.isGuest())) return Promise.resolve(false);
      if (hasCachedPins(id)) return Promise.resolve(true);
      if (pinFetches.has(id)) return pinFetches.get(id);
      const sess0 = curSessionGen(), acct0 = curAccountGen();
      const p = host.api('GET', `/api/v1/conversations/${id}/pins`).then((r) => {
        if (curSessionGen() !== sess0 || curAccountGen() !== acct0) return false;
        if (r) {
          if (typeof host.pins === 'function') host.pins('put', id, r);
          else if (typeof host.cachePins === 'function') host.cachePins(id, r);
        }
        return true;
      }, () => false).finally(() => { if (pinFetches.get(id) === p) pinFetches.delete(id); });
      pinFetches.set(id, p);
      return p;
    }

    function canEditWidget(W) {
      if (!W || W.scope !== 'local' || W.remote || isEnded(W) || isConvReadOnlyIn(convOf(W))) return false;
      if (W.state && 'can_edit' in W.state) return Boolean(W.state.can_edit);
      return Boolean(W.m && W.m.widget && W.m.widget.can_edit);
    }
    function canShareWeb(W) {
      return W.scope === 'local' && !W.remote && !viewerIsGuest() &&
        (W.state ? W.state.viewer?.kind === 'owner' : host.isOwner?.() === true);
    }
    async function openShareWeb(W) {
      try {
        await root.LyraLazy.load('widget-share-ui');
        if (liveCard(W.key) !== W || !canShareWeb(W)) return;
        root.LyraWidgetShare.open(widgetDialog(W, 'Share to Web', widgetAuthoredTitle(W), 'share-web'),
          { mid: W.mid, api: W.api });
      } catch (_) { showToast(W, 'Could not open sharing.'); }
    }
    async function openVersions(W) {
      try {
        await root.LyraLazy.load('widget-history-modal');
        if (liveCard(W.key) !== W) return;
        root.LyraWidgetHistory.open(widgetDialog(W, 'Version history', widgetAuthoredTitle(W), 'versions'),
          { mid: W.mid, api: W.api, shell: host.assetUrl('widget-frame.html'), css: KIT_CSS, csp: FRAME_CSP,
            resolveTheme, restored() {
              const card = liveCard(W.key);
              if (card) refresh(card);
              showToast(W, 'Version restored.');
            } });
      } catch (_) { showToast(W, 'Could not open version history.'); }
    }
    function canReopenWidget(W) {
      if (!W || W.scope !== 'local' || W.remote || !W.m || !W.m.widget || W.m.widget.mode !== 'live' || !isEnded(W)) return false;
      if (isConvReadOnlyIn(convOf(W))) return false;
      if (W.state && 'can_reopen' in W.state) return Boolean(W.state.can_reopen);
      return Boolean(W.m.widget.can_reopen);
    }
    function loadWidgetEditor(W, fn) {
      const run = () => {
        if (root.LyraWidgetEditor) fn(root.LyraWidgetEditor);
      };
      if (root.LyraWidgetEditor) { run(); return; }
      if (root.LyraLazy && typeof root.LyraLazy.load === 'function') {
        root.LyraLazy.load('widget-editor').then(run, () => showToast(W, 'Could not load editor.'));
      }
    }
    function editorCtx() {
      return {
        ico,
        orgKey: curOrgKey,
        viewerId: viewerIdNow,
        isConnected: () => !!host.connected(),
        copyText: (t) => host.copyText(t),
        toast: (t) => host.toast(t),
        openCollaborators: (w) => openCollaborators(w),
        afterSave: (w, res) => {
          if (!w || !res) return;
          seenRev(w, res.rev);
          noteSummary(w, res.summary, res.rev);
          if (res.bundle_sha256 && res.bundle_sha256 !== w.sha) {
            swap(w, res.bundle_sha256);
          } else {
            refresh(w);
          }
        },
        afterReopen: (w, res) => {
          if (!w || !res) return;
          const wasEnded = isEnded(w);
          w.ended = false;
          if (w.m && w.m.widget) w.m.widget.ended = false;
          if (w.state) { w.state.ended = false; w.state.can_reopen = false; w.state.rev = res.rev; }
          w.failed = false;
          seenRev(w, res.rev);
          if (wasEnded && !collapsed.has(w.key)) reload(w);
          else {
            if (w.card) paint(w);
            refresh(w);
          }
          if (typeof host.atrium === 'function') {
            try { host.atrium('on', 'widget', { message_id: w.mid, reopened: true, ended: false, rev: res.rev }); } catch (_e) { /* ignore */ }
          }
        },
        convReadOnly: (cid) => isConvReadOnlyIn(cid),
        convId: (w) => convOf(w),
        controllerId: (w) => { const c = (w.state && w.state.controller) || w.m.widget.controller; return c ? posInt(Number(c.id)) : null; },
        displayName: (w) => widgetDisplayName(w) || widgetAuthoredTitle(w),
        // Sharing changed without a new revision (link, stop sharing), or with one (sync: the swap reads the state itself).
        afterShared: (w0, res) => {
          const w = cards.get(w0.key) || w0;
          w.codeInfo = null;
          if (res && res.bundle_sha256 && res.bundle_sha256 !== w.sha) { seenRev(w, res.rev); swap(w, res.bundle_sha256); }
          else refresh(w);
          if (w.dialogs && w.dialogs.hist) w.dialogs.hist.restart();
        },
        onReopenError: (w, e) => {
          if (e && e.data && (e.data.error === 'stale_rev' || e.data.error === 'legacy_guest_widget_permanent' || e.data.error === 'conversation_archived')) {
            refresh(w);
          }
        },
      };
    }
    function openEdit(W) {
      loadWidgetEditor(W, (ed) => ed.openEdit(W, editorCtx()));
    }
    // ---- Task #433: one stored bundle used in several chats. Its dialogs live in the lazy editor bundle. ----
    // A menu reads the sharing afresh without touching W.state, so the running frame is not posted its state again.
    function codeInfo(W) {
      const a = W.codeInfo, b = W.state;
      return a && (!b || !(a.rev < b.rev)) ? a : b;
    }
    function canShareCode(W) {
      const st = codeInfo(W);
      return !!(st && st.can_edit_code) && canEditWidget(W) && !viewerIsGuest();
    }
    function sharedCodeActs(W) {
      if (!canShareCode(W)) return { main: [], more: [] };
      const sc = codeInfo(W).shared_code || null, all = !!(sc && sc.can_update_shared);
      return {
        main: [
          !isGuestAuthored(W) && (!sc || (all && !sc.behind)) ? ['link', 'widget', 'Use in another chat…'] : null,
          sc && sc.behind ? ['sync', 'reload', 'Sync shared code'] : null,
        ].filter(Boolean),
        more: [
          sc ? ['detach', 'unlink', 'Stop sharing this copy'] : null,
          all ? ['detach_all', 'unlink', 'Stop sharing all copies…'] : null,
        ].filter(Boolean),
      };
    }
    function runSharedCode(W, act) {
      loadWidgetEditor(W, (ed) => (act === 'link' ? ed.openLink(W, editorCtx()) : ed.sharedCodeOp(W, editorCtx(), act)));
    }
    function openReopen(W) {
      loadWidgetEditor(W, (ed) => ed.openReopen(W, editorCtx()));
    }
    function canRenameWidget(W) {
      if (!W || W.scope !== 'local' || W.remote) return false;
      if (typeof host.isGuest === 'function' && host.isGuest()) return false;
      const cid = convOf(W);
      if (isConvReadOnlyIn(cid)) return false;
      if (W.state && 'can_rename' in W.state) return Boolean(W.state.can_rename);
      return Boolean(W.m && W.m.widget && W.m.widget.can_rename);
    }

    function positionViewportMenu(menu, rectOrPt, preferRight) {
      const vw = root.innerWidth || document.documentElement.clientWidth || 1024;
      const vh = root.innerHeight || document.documentElement.clientHeight || 768;
      const pad = 8;
      menu.style.maxHeight = Math.max(120, vh - pad * 2) + 'px';
      const w = Math.min(menu.offsetWidth || 240, vw - pad * 2);
      const h = Math.min(menu.offsetHeight || 160, vh - pad * 2);
      let left, top;
      if (rectOrPt && typeof rectOrPt.bottom === 'number') {
        left = preferRight ? (rectOrPt.right - w) : rectOrPt.left;
        const spaceBelow = vh - rectOrPt.bottom - pad - 4;
        const spaceAbove = rectOrPt.top - pad - 4;
        if (spaceBelow >= h || spaceBelow >= spaceAbove) {
          top = rectOrPt.bottom + 4;
        } else {
          top = rectOrPt.top - h - 4;
        }
      } else {
        const px = rectOrPt && Number.isFinite(rectOrPt.x) ? rectOrPt.x : pad;
        const py = rectOrPt && Number.isFinite(rectOrPt.y) ? rectOrPt.y : pad;
        left = px;
        top = py;
      }
      left = Math.max(pad, Math.min(left, vw - w - pad));
      top = Math.max(pad, Math.min(top, vh - h - pad));
      menu.style.left = Math.round(left) + 'px';
      menu.style.top = Math.round(top) + 'px';
    }

    let menuDetailSeq = 0;
    function openMore(W, anchor) {
      cancelDeferredFocusRestore();
      closeMenus();
      closeLiveListMenu(false);
      // R2 (#3136): the item goes with the menu, so the keyboard returns to More first (inside the card: Escape still docks).
      const item = (iconName, label, fn, opts) => {
        const o = opts || {};
        const cls = 'ctx-item' + (o.danger ? ' is-danger' : '') + (o.active ? ' is-active' : '');
        const iconSpan = el('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, ico(iconName, 15));
        const labelSpan = el('span', { class: 'ctx-label', text: label });
        if (o.disabled) {
          return el('span', { class: 'ctx-disabled-tip', role: 'none', 'data-tip': o.tip || null },
            el('button', { type: 'button', role: 'menuitem', class: cls, disabled: true,
              'aria-disabled': 'true', 'aria-label': o.tip ? `${label}. ${o.tip}` : label }, iconSpan, labelSpan));
        }
        const flips = typeof o.checked === 'boolean';
        return el('button', { type: 'button', role: flips ? 'menuitemcheckbox' : 'menuitem', 'aria-checked': flips ? String(o.checked) : null,
          class: cls, 'data-lw-act': o.act || null, onclick: () => {
          closeMenus(!!o.noAnchorFocus);
          if (!o.noAnchorFocus && anchor && anchor.isConnected) anchor.focus({ preventScroll: true });
          fn();
          if (o.noAnchorFocus && anchor && anchor.isConnected && !W.expanded && !W.floating && (!document.activeElement || document.activeElement === document.body)) {
            anchor.focus({ preventScroll: true });
          }
        } }, iconSpan, labelSpan, flips ? el('span', { class: 'notify-switch', 'aria-hidden': 'true' }) : null);
      };
      const cid = convOf(W);
      const atriumOk = typeof host.atrium === 'function' && (W.remote
        ? Boolean(W.env && W.env.orgId && cid != null && host.atrium('can', true))
        : (W.scope === 'local' && host.atrium('can')));
      const atriumPinArg = W.remote ? { orgId: W.env.orgId, convId: cid, mid: W.mid } : W.mid;
      const inAtrium = atriumOk && !!host.atrium('pin', atriumPinArg);
      // Only once the widget has something for the header, or to take it away again. On any screen, as a phone may show it too.
      const lineItems = () => {
        const on = islandOn(W) && host.atrium('pin', { line: W.mid }), mobile = on && host.atrium('pin', { mobile: W.mid });
        if (!on && !(islandOn(W) && W.lineSent && !ended)) return [];
        return [
          on ? item('phone', 'Show on mobile', () => host.atrium('act', 'mobile', { mid: W.mid, on: !mobile }), { act: 'line-mobile', checked: mobile }) : null,
          item('header', on ? 'Remove from header bar' : 'Show in header bar',
            () => host.atrium('act', 'line', { mid: W.mid, on: !on }), { act: 'line', danger: on }),
        ];
      };
      const jumpToChat = () => {
        if (W.remote) { if (W.env && typeof W.env.jump === 'function') W.env.jump(W.mid, cid); }
        else if (typeof host.jump === 'function') host.jump(W.mid, cid);
      };
      const hasAnchor = !!(W.placeholder && W.placeholder.isConnected);
      const canJumpChat = W.staged && cid && !hasAnchor && (W.remote ? (W.env && typeof W.env.jump === 'function') : (typeof host.jump === 'function'));
      const buildPinItem = (loadingPins) => {
        const canPinMsg = W.scope === 'local' && !W.remote && cid != null && canPinIn(cid);
        if (!canPinMsg) return null;
        if (loadingPins) return item('pin', 'Pin message', null, { disabled: true, tip: 'Checking pins…' });
        const isMsgPinned = isMsgPinnedIn(W.mid, cid);
        const pinAtCap = !isMsgPinned && isPinsAtCapIn(cid);
        return pinAtCap
          ? item('pin', 'Pin message', null, { disabled: true, tip: '20 messages are pinned here. Unpin one first.' })
          : item('pin', isMsgPinned ? 'Unpin message' : 'Pin message', () => setMsgPinnedIn(W.mid, !isMsgPinned, cid), { active: isMsgPinned });
      };
      const needPinFetch = W.scope === 'local' && !W.remote && cid != null
        && !(typeof host.isGuest === 'function' && host.isGuest())
        && !hasCachedPins(cid);
      let pinNode = buildPinItem(needPinFetch);

      const phone = host.isPhone();
      const narrow = isNarrowPhone();
      const ended = isEnded(W);
      const mine = W.state ? W.state.private != null : !!W.m.widget.has_private;
      const canDockInChat = (W.floating && !W.dockMode && (!W.staged || hasAnchor))
        || (W.expanded && W.returnToStage && W.staged && hasAnchor);
      const showReopen = canReopenWidget(W);
      const shareItems = (list) => list.map(([act, iconName, label]) => item(iconName, label, () => runSharedCode(W, act), { act: 'code-' + act }));
      const shareMain = el('div', { class: 'lw-menu-code', role: 'none' }), shareMore = el('div', { class: 'lw-menu-code', role: 'none' });
      let shareSig = '';
      const paintShare = () => {
        const acts = sharedCodeActs(W), sig = JSON.stringify(acts);
        if (sig === shareSig) return false;
        shareSig = sig;
        shareMain.replaceChildren(...shareItems(acts.main));
        shareMore.replaceChildren(...shareItems(acts.more));
        return true;
      };
      paintShare();
      let reopenNode = showReopen ? item('reopen', 'Reopen widget…', () => openReopen(W)) : null;
      const audioNode = W.embeddedAudioId && audioMod?.canEmbedPlayer(W)
        ? item('audio', W.showPlayer ? 'Hide Lyra player' : 'Show Lyra player', () => {
          W.showPlayer = !W.showPlayer;
          audioMod.syncPlayer(W);
        }) : null;
      const primaryGroup = [
        ...(narrow ? [
          W.expanded && (W.staged || canStage(W)) ? item('minimize', 'Minimize', () => minimizeFromFullView(W), { act: 'minimize' }) : null,
          !W.floating && !W.expanded ? item(collapsed.has(W.key) ? 'open' : 'collapse',
            collapsed.has(W.key) ? 'Expand widget' : 'Collapse widget', () => toggleCollapse(W)) : null,
        ] : phone ? [
          !W.floating && !W.expanded && W.floatBtn && !W.floatBtn.hidden && !W.floatBtn.offsetWidth
            ? item('float', 'Dock at the top', () => toggleFloat(W, { triggerEl: anchor }), { act: 'float', noAnchorFocus: true }) : null,
          W.floating && !W.expanded && !collapsed.has(W.key)
            ? item('expand', 'Open full view', () => expand(W, { triggerEl: anchor }), { act: 'expand', noAnchorFocus: true }) : null,
          W.expanded && W.returnToStage && W.staged
            ? item('expand', 'Exit full view', () => collapseFull(W), { act: 'unexpand' }) : null,
          W.expanded && !W.returnToStage && !W.staged && !ended
            ? item('float', 'Dock at the top', () => { collapseFull(W, false); float(W, { triggerEl: anchor }); }, { act: 'float', noAnchorFocus: true }) : null,
          W.expanded && W.returnToStage && W.staged && hasAnchor
            ? item('dock', 'Put back in the chat', () => { collapseFull(W, false); dock(W); }, { act: 'dock' }) : null,
          !W.floating && !W.expanded ? item(collapsed.has(W.key) ? 'open' : 'collapse',
            collapsed.has(W.key) ? 'Expand widget' : 'Collapse widget', () => toggleCollapse(W)) : null,
          W.staged && !W.minimized ? item('minimize', 'Minimize', () => minimizeRuntime(W)) : null,
        ] : [
          W.expanded
            ? item('expand', 'Exit full view', () => collapseFull(W), { act: 'unexpand' })
            : (!collapsed.has(W.key) ? item('expand', 'Open full view', () => expand(W, { triggerEl: anchor }), { act: 'expand', noAnchorFocus: true }) : null),
          canDockInChat
            ? item('dock', 'Dock in chat', () => { if (W.expanded) collapseFull(W, false); dock(W); }, { act: 'dock' }) : null,
          !W.floating && !W.expanded && !ended
            ? item('float', 'Float widget', () => toggleFloat(W, { triggerEl: anchor }), { act: 'float', noAnchorFocus: true }) : null,
          W.staged && !W.minimized ? item('minimize', 'Minimize', () => minimizeRuntime(W), { act: 'minimize' }) : null,
        ]),
        (W.floating || W.expanded) && W.commentBtn && W.commentBtn.hidden && (W.commentThreads || []).length > 0
          ? item('comment', `Comments (${W.commentThreads.filter((t) => t && t.dismissed_at == null).length || W.commentThreads.length})${hasUnreadComments(W) ? ' \u00b7 unread' : ''}`,
            () => openWidgetCommentList(W, null, anchor, null)) : null,
        canJumpChat ? item('route', 'Jump to chat', jumpToChat) : null,
        atriumOk && (inAtrium || !ended)
          ? item('atrium', inAtrium ? 'Remove from Atrium' : 'Pin to Atrium', () => host.atrium('act', inAtrium ? 'unpin' : 'pin', W.remote ? {
            remote: true,
            orgId: W.env.orgId,
            orgName: W.env.orgName || '',
            convId: cid,
            mid: W.mid,
            title: widgetDisplayName(W) || widgetAuthoredTitle(W),
            anchor,
          } : {
            mid: W.mid,
            convId: cid,
            title: widgetDisplayName(W) || widgetAuthoredTitle(W),
            isGuestAuthor: Boolean((W.state && 'is_guest_author' in W.state) ? W.state.is_guest_author : W.m.widget.is_guest_author),
            anchor,
          }), { danger: inAtrium }) : null,
        ...lineItems(),
        canShareWeb(W) ? item('link', 'Share to Web', () => openShareWeb(W), { act: 'share-web' }) : null,
        W.scope === 'local' && !W.remote ? item('webapp', 'Open as Web App',
          () => root.open('/app/widget/' + W.mid + '#install', '_blank', 'noopener'), { act: 'webapp' }) : null,
        canQuickList(W) ? item('list', W.m.widget.quick_listed ? 'Remove from chat widgets' : 'Add to chat widgets',
          () => setQuickListed(W.mid, !W.m.widget.quick_listed, W), { act: 'quick-list', active: !!W.m.widget.quick_listed }) : null,
        canRenameWidget(W) ? item('rename', 'Rename…', () => openRename(W)) : null,
        canEditWidget(W) ? item('edit', 'Edit…', () => openEdit(W)) : null,
        W.scope === 'local' && !W.remote && !viewerIsGuest() &&
          (canEditWidget(W) || W.state?.viewer?.kind === 'owner' || W.state?.can_view_history || canReopenWidget(W))
          ? item('clock', 'Version history', () => openVersions(W), { act: 'versions' }) : null,
        shareMain,
        reopenNode,
        audioNode,
      ].filter(Boolean);

      const who = controllerName(W);
      const quiet = quietCountOf(W);
      const edInfo = editedInfoOf(W);
      const metaRows = [];
      if (W.m.widget.mode === 'live') {
        metaRows.push(ended
          ? el('div', { class: 'lw-menu-meta-row', text: `${who} ended this widget` })
          : el('div', { class: 'lw-menu-meta-row' }, 'Actions go to ', el('b', { text: who })));
      }
      if (mine && !ended) {
        metaRows.push(el('div', { class: 'lw-menu-meta-row', text: 'Private to you · part of this widget is sent only to you' }));
      }
      if (W.updatedAt) {
        metaRows.push(el('div', { class: 'lw-menu-meta-row' },
          el('span', { class: 'lw-ago tnum', 'data-at': W.updatedAt, text: ago(W.updatedAt) })));
      }
      if (quiet != null) {
        metaRows.push(el('div', { class: 'lw-menu-meta-row tnum',
          text: `${quiet} response${quiet === 1 ? '' : 's'} · responses stay private` }));
      }
      if (edInfo.text) {
        metaRows.push(el('div', { class: 'lw-menu-meta-row', text: edInfo.text }));
      }

      const secItems = [
        (!isPhoneCard(W) || W.failed) ? item('reload', 'Reload widget', () => reload(W), { act: 'reload' }) : null,
        pinNode,
        item('link', 'Copy link', () => host.copyText('#' + W.mid)),
        canManageCollab(W) ? item('users', 'Collaborators…', () => openCollaborators(W)) : null,
        canManageBot(W) ? item('bot', 'Widget Bot…', () => openBot(W)) : null,
        shareMore,
        W.state && W.state.can_view_audit ? item('clock', 'History', () => openHistory(W)) : null,
        item('text', W.text.hidden ? 'View as text' : 'Hide text', () => toggleText(W)),
        recordsOn(W) && W.recordsRev > 0 && W.state && W.state.can_edit_code
          ? item('save', 'Download entries', () => saveRecords(W).catch((e) => showToast(W, errorText(e, 'Could not download the entries.'))), { act: 'records-save' }) : null,
        hasWidgetAudio(W) ? item('audio', 'Audio on this device', () => openAudioStorage(W)) : null,
        filesMod && filesMod.hasActivity(W) ? item('info', 'Local files…', () => filesMod.openManageDialog(W)) : null,
        hasSaved(W) ? item('trash', 'Clear saved data…', () => clearSaved(W), { act: 'saved', danger: true }) : null,
      ].filter(Boolean);

      const detailsId = 'lw-menu-details-' + (++menuDetailSeq);
      const metaId = detailsId + '-meta';
      let detailsOpen = false;
      const metaBox = metaRows.length ? el('div', { id: metaId, class: 'lw-menu-meta', 'aria-hidden': 'true' }, metaRows) : null;
      const secBox = el('div', { class: 'lw-menu-sec', role: 'none' }, secItems);
      const detailsPanel = el('div', { id: detailsId, class: 'lw-menu-details', role: 'group', 'aria-label': 'Details', hidden: true }, metaBox, secBox);
      const detailsBtn = el('button', {
        type: 'button', role: 'menuitem', class: 'ctx-item lw-menu-details-btn',
        'data-lw-act': 'details', 'aria-expanded': 'false', 'aria-controls': detailsId,
        'aria-describedby': metaBox ? metaId : null,
      }, el('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, ico('info', 15)),
        el('span', { class: 'ctx-label', text: 'Details' }),
        el('span', { class: 'lw-menu-chev', 'aria-hidden': 'true', text: '▸' }));

      const closeItem = W.staged ? item('close', 'Close widget', () => closeRuntime(W.key), { danger: true }) : null;

      let primarySep = primaryGroup.some((n) => n !== shareMain) || shareMain.childElementCount ? el('div', { class: 'ctx-sep', role: 'separator' }) : null;
      const children = [];
      children.push(...primaryGroup, primarySep);
      children.push(detailsBtn, detailsPanel);
      if (closeItem) children.push(el('div', { class: 'ctx-sep', role: 'separator' }), closeItem);

      const menu = el('div', { class: 'lw-menu ctx-menu', role: 'menu', 'aria-label': 'Widget actions' }, children.filter(Boolean));
      activeMenuW = W;
      activeMenuAnchor = anchor || null;
      if (activeMenuAnchor && activeMenuAnchor.setAttribute) activeMenuAnchor.setAttribute('aria-expanded', 'true');
      W.card.append(menu);
      W.card.classList.add('has-menu');
      const useTop = typeof menu.showPopover === 'function';
      if (useTop) {
        menu.popover = 'manual';
        menu.classList.add('is-top');
        menu.showPopover();
      }
      const placeMenu = () => {
        menu.style.maxHeight = '';
        const r = anchor.getBoundingClientRect(), c = W.card.getBoundingClientRect();
        const rawScale = W.card.offsetWidth > 0 ? (c.width / W.card.offsetWidth) : 1;
        const scale = useTop ? 1 : (rawScale > 0.05 ? rawScale : 1);
        const vw = root.innerWidth || document.documentElement.clientWidth || 1024;
        const vh = root.innerHeight || document.documentElement.clientHeight || 768;
        const pad = 8;
        const spaceBelow = vh - r.bottom - pad - 4;
        const spaceAbove = r.top - pad - 4;
        const naturalH = menu.scrollHeight || menu.offsetHeight || 200;
        const flipUp = spaceBelow < naturalH && spaceAbove > spaceBelow;
        const availH = Math.max(120, Math.floor((flipUp ? spaceAbove : spaceBelow) / scale));
        menu.style.maxHeight = availH + 'px';
        const renderedH = Math.min(naturalH, availH) * scale;
        let topPx = flipUp ? (r.top - 4 - renderedH) : (r.bottom + 4);
        topPx = Math.max(pad, Math.min(topPx, vh - renderedH - pad));
        const leftAligned = !!(anchor && anchor.parentNode === W.head);
        const menuW = (menu.offsetWidth || 264) * scale;
        if (leftAligned) {
          let leftEdge = r.left;
          if (leftEdge + menuW > vw - pad) leftEdge = Math.max(pad, vw - pad - menuW);
          if (leftEdge < pad) leftEdge = pad;
          if (useTop) {
            menu.style.top = Math.round(topPx) + 'px';
            menu.style.left = Math.round(leftEdge) + 'px';
          } else {
            menu.style.top = Math.round((topPx - c.top) / scale) + 'px';
            menu.style.left = Math.round((leftEdge - c.left) / scale) + 'px';
          }
        } else {
          let rightEdge = r.right;
          if (rightEdge - menuW < pad) rightEdge = Math.min(vw - pad, pad + menuW);
          if (rightEdge > vw - pad) rightEdge = vw - pad;
          if (useTop) {
            menu.style.top = Math.round(topPx) + 'px';
            menu.style.left = Math.round(Math.max(pad, rightEdge - menuW)) + 'px';
          } else {
            menu.style.top = Math.round((topPx - c.top) / scale) + 'px';
            menu.style.right = Math.round((c.right - rightEdge) / scale) + 'px';
          }
        }
      };
      const revealMenuItem = (targetEl) => {
        if (!targetEl || !menu.contains(targetEl)) return;
        const margin = 4;
        const mr = menu.getBoundingClientRect();
        const er = targetEl.getBoundingClientRect();
        const scale = menu.offsetHeight > 0 && mr.height > 0 ? (mr.height / menu.offsetHeight) : 1;
        if (er.top < mr.top + margin) {
          menu.scrollTop = Math.max(0, menu.scrollTop - Math.ceil((mr.top + margin - er.top) / scale));
        } else if (er.bottom > mr.bottom - margin) {
          menu.scrollTop += Math.ceil((er.bottom - (mr.bottom - margin)) / scale);
        }
      };
      const setDetails = (open) => {
        detailsOpen = !!open;
        detailsBtn.setAttribute('aria-expanded', String(detailsOpen));
        detailsPanel.hidden = !detailsOpen;
        placeMenu();
        if (detailsOpen) {
          revealMenuItem(detailsBtn);
          const peek = (metaBox && metaBox.firstElementChild) || secBox.firstElementChild;
          if (peek) {
            const mr = menu.getBoundingClientRect();
            const dr = detailsBtn.getBoundingClientRect();
            const pr = peek.getBoundingClientRect();
            const scale = menu.offsetHeight > 0 && mr.height > 0 ? (mr.height / menu.offsetHeight) : 1;
            if (pr.bottom > mr.bottom - 4) {
              const need = Math.ceil((pr.bottom - (mr.bottom - 4)) / scale);
              const room = Math.max(0, Math.floor((dr.top - (mr.top + 4)) / scale));
              if (need > 0 && room > 0) menu.scrollTop += Math.min(need, room);
            }
          }
        }
      };
      detailsBtn.onclick = () => setDetails(!detailsOpen);
      placeMenu();
      const scrollHosts = [...new Set([
        W.card.closest('#messages, .ext-messages, .lw-stage'),
        W.inlineAnchor && W.inlineAnchor.closest('#messages, .ext-messages'),
        W.placeholder && W.placeholder.closest('#messages, .ext-messages'),
      ].filter(Boolean))];
      const restoreMenuFocus = (preferDock) => {
        if (!W.card || !W.card.isConnected) return;
        const canFloat = !!(preferDock && W.floatBtn && !W.floatBtn.hidden && W.floatBtn.getClientRects().length);
        const target = canFloat ? W.floatBtn
          : (anchor && anchor.isConnected && !anchor.hidden && anchor.getClientRects().length ? anchor
            : (W.moreBtn && W.moreBtn.isConnected && !W.moreBtn.hidden && W.moreBtn.getClientRects().length ? W.moreBtn : W.expandBtn));
        if (!target || !target.isConnected) return;
        target.focus({ preventScroll: true });
        requestAnimationFrame(() => {
          if (target.isConnected && document.activeElement === document.body) target.focus({ preventScroll: true });
        });
      };
      const onDrop = (ev) => {
        if (ev && ev.type === 'wheel' && menu.contains(ev.target)) return;
        const ae = document.activeElement;
        const hadFocus = menu.contains(ae);
        const dockFocused = !!(hadFocus && ae && ae.closest && ae.closest('[data-lw-act="float"]'));
        closeMenus();
        if (hadFocus) restoreMenuFocus(ev && ev.type === 'resize' && dockFocused);
      };
      root.addEventListener('resize', onDrop);
      for (const sh of scrollHosts) sh.addEventListener('wheel', onDrop, { passive: true });
      activeMenuCleanup = () => {
        root.removeEventListener('resize', onDrop);
        for (const sh of scrollHosts) sh.removeEventListener('wheel', onDrop);
      };
      const navItems = () => Array.from(menu.querySelectorAll('button:is([role="menuitem"], [role="menuitemcheckbox"]):not(:disabled)'))
        .filter((b) => !b.closest('[hidden]'));
      const syncPrimarySep = () => {
        if (!primarySep && shareMain.childElementCount) detailsBtn.before(primarySep = el('div', { class: 'ctx-sep', role: 'separator' }));
        if (primarySep) primarySep.hidden = !navItems().some((b) => b.compareDocumentPosition(primarySep) & 4);
      };
      const syncOpenMenuReopen = (freshState) => {
        if (activeMenuW !== W || !menu.isConnected) return;
        const localEndedLive = !!(W.scope === 'local' && !W.remote && W.m && W.m.widget && W.m.widget.mode === 'live' && isEnded(W));
        const allow = (freshState && 'can_reopen' in freshState)
          ? Boolean(localEndedLive && freshState.can_reopen)
          : canReopenWidget(W);
        if (!allow && reopenNode && reopenNode.isConnected) {
          const hadFocus = reopenNode.contains(document.activeElement);
          const items = navItems();
          const idx = items.indexOf(reopenNode);
          const nextTarget = idx >= 0 ? (items[idx + 1] || items[idx - 1] || null) : (items[0] || null);
          reopenNode.remove();
          reopenNode = null;
          syncPrimarySep();
          placeMenu();
          if (hadFocus) {
            const target = nextTarget || (anchor && anchor.isConnected ? anchor : W.moreBtn);
            if (target && target.isConnected) {
              target.focus({ preventScroll: true });
              if (menu.contains(target)) revealMenuItem(target);
            }
          }
        } else if (allow && (!reopenNode || !reopenNode.isConnected)) {
          reopenNode = item('reopen', 'Reopen widget…', () => openReopen(W));
          if (!primarySep) {
            primarySep = el('div', { class: 'ctx-sep', role: 'separator' });
            detailsBtn.before(reopenNode, primarySep);
          } else {
            primarySep.hidden = false;
            const beforeNode = (audioNode && audioNode.isConnected) ? audioNode : primarySep;
            beforeNode.before(reopenNode);
          }
          placeMenu();
        }
      };
      const syncOpenMenuShare = () => {
        if (activeMenuW !== W || !menu.isConnected) return;
        const at = document.activeElement, had = shareMain.contains(at) || shareMore.contains(at), act = at && at.dataset.lwAct;
        if (!paintShare()) return;
        syncPrimarySep();
        placeMenu();
        if (!had) return;
        const target = navItems().find((b) => b.dataset.lwAct === act) || navItems()[0];
        if (target) { target.focus({ preventScroll: true }); revealMenuItem(target); }
      };
      activeMenuSync = (st) => { syncOpenMenuReopen(st); syncOpenMenuShare(); };
      const firstBtn = navItems()[0];
      if (firstBtn) firstBtn.focus({ preventScroll: true });
      menu.addEventListener('keydown', (ev) => {
        const items = navItems();
        if (!items.length) return;
        const i = items.indexOf(document.activeElement);
        if (ev.key === 'ArrowRight') {
          ev.preventDefault(); ev.stopPropagation();
          if (document.activeElement === detailsBtn && !detailsOpen) setDetails(true);
        } else if (ev.key === 'ArrowLeft') {
          ev.preventDefault(); ev.stopPropagation();
          if (detailsOpen && (document.activeElement === detailsBtn || detailsPanel.contains(document.activeElement))) {
            setDetails(false);
            detailsBtn.focus({ preventScroll: true });
            revealMenuItem(detailsBtn);
          }
        } else if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
          ev.preventDefault(); ev.stopPropagation();
          const next = i < 0 ? 0 : (i + (ev.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length;
          items[next].focus({ preventScroll: true });
          revealMenuItem(items[next]);
        } else if (ev.key === 'Home') {
          ev.preventDefault(); ev.stopPropagation();
          items[0].focus({ preventScroll: true });
          revealMenuItem(items[0]);
        } else if (ev.key === 'End') {
          ev.preventDefault(); ev.stopPropagation();
          items[items.length - 1].focus({ preventScroll: true });
          revealMenuItem(items[items.length - 1]);
        } else if (ev.key === 'Escape') {
          ev.preventDefault(); ev.stopPropagation();
          if (detailsOpen) {
            setDetails(false);
            detailsBtn.focus({ preventScroll: true });
            revealMenuItem(detailsBtn);
          } else {
            closeMenus();
            if (anchor && anchor.isConnected) anchor.focus({ preventScroll: true });
          }
        }
      });
      setTimeout(() => document.addEventListener('pointerdown', closeOnOutside, true), 0);
      if (showReopen || (W.scope === 'local' && !W.remote && W.m && W.m.widget && W.m.widget.mode === 'live' && isEnded(W) && !W.failed)) {
        fetchState(W).then((st) => {
          if (!st || cards.get(W.key) !== W) return;
          if (!W.state || st.rev >= W.state.rev) W.state = st;
          else if ('can_reopen' in st) W.state.can_reopen = !!st.can_reopen;
          if (W.m && W.m.widget && 'can_reopen' in st) W.m.widget.can_reopen = Boolean(st.can_reopen);
          syncOpenMenuReopen(st);
        }, () => {});
      } else if (canEditWidget(W) && !viewerIsGuest() && !(Date.now() - W.readAt < 30000)) {
        // Sharing can change with no event here: an agent linking this widget elsewhere, or the last other copy stopping.
        fetchState(W).then((st) => {
          if (!st || cards.get(W.key) !== W) return;
          W.codeInfo = { rev: st.rev, can_edit_code: st.can_edit_code, shared_code: st.shared_code };
          syncOpenMenuShare();
        }, () => {});
      }
      if (needPinFetch) {
        ensureConvPins(cid).then((ok) => {
          if (!ok || activeMenuW !== W || !menu.isConnected) return;
          const nextPin = buildPinItem(false);
          const hadFocus = !!(pinNode && pinNode.contains(document.activeElement));
          if (pinNode && pinNode.isConnected) {
            if (nextPin) pinNode.replaceWith(nextPin);
            else pinNode.remove();
          } else if (nextPin) {
            const firstSec = secBox.firstElementChild;
            if (firstSec) firstSec.before(nextPin);
            else secBox.append(nextPin);
          }
          pinNode = nextPin;
          if (detailsOpen) placeMenu();
          if (hadFocus) {
            const target = (pinNode && pinNode.matches('button:not(:disabled)') ? pinNode : null)
              || navItems()[0];
            if (target) {
              target.focus({ preventScroll: true });
              revealMenuItem(target);
            }
          }
        });
      }
    }

    function openRename(W) {
      if (!canRenameWidget(W)) return;
      const authored = widgetAuthoredTitle(W);
      const expectedName = widgetCustomName(W);
      const sub = authored
        ? `Unique across Lyra. Original title: "${authored}".`
        : 'Unique across Lyra. Shown in chat, pins, Atrium and Ctrl+K.';
      const d = widgetDialog(W, 'Rename widget', sub, 'rename');
      d.dlg.classList.add('lw-rename-dlg');
      const inputId = 'lw-rename-in-' + dlgSerial;
      const errId = 'lw-rename-err-' + dlgSerial;
      const form = el('form', { class: 'lw-rename-form', novalidate: true });
      const label = el('label', { class: 'lw-rename-label', for: inputId, text: 'Widget name' });
      const input = el('input', {
        type: 'text', id: inputId, class: 'lw-input lw-rename-input', maxlength: '80',
        autocomplete: 'off', spellcheck: 'false',
        placeholder: authored || 'Enter a unique widget name',
        value: expectedName || '',
      });
      const count = el('span', { class: 'lw-rename-count tnum', text: `${(expectedName || '').length}/80` });
      const meta = el('div', { class: 'lw-rename-meta' }, label, count);
      const err = el('p', { id: errId, class: 'lw-dlg-err', role: 'alert', hidden: true });
      form.append(meta, input, err);
      d.body.append(form);

      let busy = false;
      const saveBtn = el('button', { type: 'submit', class: 'primary lw-rename-save ctl-face', text: 'Save' });
      const cancelBtn = el('button', { type: 'button', class: 'quiet ctl-face', text: 'Cancel', onclick: () => d.dlg.close() });
      const clearBtn = expectedName != null
        ? el('button', { type: 'button', class: 'quiet lw-rename-clear ctl-face', text: 'Clear name' })
        : null;
      if (clearBtn) d.foot.append(clearBtn);
      d.foot.append(cancelBtn, saveBtn);

      const showErr = (msg) => {
        err.textContent = msg;
        err.hidden = false;
        input.setAttribute('aria-invalid', 'true');
        input.setAttribute('aria-describedby', errId);
      };
      const clearErr = () => {
        err.textContent = '';
        err.hidden = true;
        input.removeAttribute('aria-invalid');
        input.removeAttribute('aria-describedby');
      };
      const setBusy = (on) => {
        busy = on;
        input.disabled = on;
        saveBtn.disabled = on;
        saveBtn.setAttribute('aria-busy', on ? 'true' : 'false');
        if (clearBtn) clearBtn.disabled = on;
      };
      const submitName = async (nextName) => {
        if (busy) return;
        clearErr();
        if (nextName === expectedName) { d.dlg.close(); return; }
        setBusy(true);
        const sess0 = curSessionGen(), acct0 = curAccountGen();
        try {
          const res = await host.api('PUT', `/api/v1/messages/${W.mid}/widget/name`, {
            name: nextName,
            expected_name: expectedName,
          });
          if (curSessionGen() !== sess0 || curAccountGen() !== acct0) return;
          const custom = res && 'custom_name' in res ? (res.custom_name || null) : nextName;
          const shown = (res && res.display_name) || custom || authored;
          const cur = liveCard(W.key) || W;
          if (cur.m && cur.m.widget) {
            cur.m.widget.custom_name = custom;
            cur.m.widget.display_name = shown;
          }
          if (cur.state) {
            cur.state = Object.assign({}, cur.state, { custom_name: custom, display_name: shown });
          }
          syncWidgetDisplayName(cur);
          notifyRuntimes();
          if (typeof host.onWidgetMetaChange === 'function') {
            host.onWidgetMetaChange(convOf(cur), cur.mid, { custom_name: custom, display_name: shown, title: authored });
          }
          d.dlg.close();
          showToast(cur, custom ? 'Widget renamed' : 'Custom name cleared');
        } catch (e) {
          if (curSessionGen() !== sess0 || curAccountGen() !== acct0) return;
          setBusy(false);
          const code = errorCode(e);
          const msg = code === 'widget_name_taken'
            ? (errorText(e, 'That widget name is already in use.'))
            : code === 'widget_name_conflict'
              ? (errorText(e, 'This widget was renamed elsewhere. Close and reopen Rename to refresh.'))
              : errorText(e, 'Could not rename widget.');
          showErr(msg);
          input.focus({ preventScroll: true });
          input.select();
        }
      };

      input.addEventListener('input', () => {
        count.textContent = `${input.value.length}/80`;
        if (!err.hidden) clearErr();
      });
      form.addEventListener('submit', (ev) => {
        ev.preventDefault();
        const norm = input.value.trim().replace(/\s+/g, ' ');
        if (!norm) {
          showErr(expectedName != null ? 'Enter a widget name, or choose Clear name.' : 'Widget name cannot be empty.');
          input.focus({ preventScroll: true });
          return;
        }
        if (norm.length > 80) {
          showErr('Widget name must be 80 characters or fewer.');
          input.focus({ preventScroll: true });
          return;
        }
        submitName(norm);
      });
      saveBtn.addEventListener('click', (ev) => {
        ev.preventDefault();
        form.requestSubmit();
      });
      if (clearBtn) {
        clearBtn.addEventListener('click', () => submitName(null));
      }
      // Capture before app.js's global document Tab blocker so Tab / Shift+Tab reach Clear name, Cancel, Save & Close.
      const onRenameTab = (ev) => {
        if (!d.dlg.open || !d.dlg.isConnected) { root.removeEventListener('keydown', onRenameTab, true); return; }
        if (ev.key !== 'Tab' || ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing || ev.keyCode === 229) return;
        const stops = Array.from(d.dlg.querySelectorAll('button:not(:disabled), input:not(:disabled), [tabindex]:not([tabindex="-1"])')).filter(visible);
        if (!stops.length) return;
        ev.preventDefault();
        ev.stopPropagation();
        const cur = stops.indexOf(document.activeElement);
        const next = cur < 0 ? (ev.shiftKey ? stops.length - 1 : 0) : (cur + (ev.shiftKey ? -1 : 1) + stops.length) % stops.length;
        stops[next].focus({ preventScroll: true });
      };
      root.addEventListener('keydown', onRenameTab, true);
      d.dlg.addEventListener('close', () => root.removeEventListener('keydown', onRenameTab, true), { once: true });
      input.focus({ preventScroll: true });
      input.select();
    }
    // ---- Task #366: Collaborators and History dialogs (native modal dialogs: focus stays inside, Escape closes) ----
    function canManageCollab(W) {
      return !!(W.state && W.state.can_manage_collaborators) && W.scope === 'local' && !W.remote && W.m.widget.mode === 'live';
    }
    let dlgSerial = 0;
    function closeDialogs(W) {
      const ds = W.dialogs;
      W.dialogs = null;
      for (const d of Object.values(ds || {})) if (d && d.dlg && d.dlg.open) d.dlg.close();
    }
    // The card currently mounted for this widget (a remount replaces W), or null once it is gone or detached.
    function liveCard(key) {
      const w = cards.get(key);
      return w && w.card && w.card.isConnected ? w : null;
    }
    function visible(n) { return !!(n && n.isConnected && n.getClientRects().length); }
    function widgetDialog(W, title, sub, kind) {
      const back = document.activeElement, key = W.key;
      const id = 'lw-dlg-' + (++dlgSerial);
      const dlg = el('dialog', { class: 'lw-dlg', 'aria-labelledby': id + '-t' });
      const close = el('button', { type: 'button', class: 'lw-dlg-x ctl-face is-icon', 'aria-label': 'Close', onclick: () => dlg.close() }, ico('close'));
      const body = el('div', { class: 'lw-dlg-body' });
      const foot = el('div', { class: 'lw-dlg-foot' });
      dlg.append(el('div', { class: 'lw-dlg-head' },
        el('div', { class: 'lw-dlg-titles' }, el('h2', { class: 'lw-dlg-title', id: id + '-t', text: title }),
          sub ? el('p', { class: 'lw-dlg-sub', text: sub }) : null), close), body, foot);
      const entry = { dlg, body, foot, close };
      dlg.addEventListener('close', () => {
        dlg.remove();
        const w = cards.get(key);
        if (w && w.dialogs && w.dialogs[kind] === entry) delete w.dialogs[kind];
        const target = visible(back) ? back : w && visible(w.moreBtn) ? w.moreBtn : null;
        if (target && typeof target.focus === 'function') target.focus({ preventScroll: true });
      });
      W.dialogs = W.dialogs || {};
      if (W.dialogs[kind] && W.dialogs[kind].dlg.open) W.dialogs[kind].dlg.close();
      W.dialogs[kind] = entry;
      document.body.append(dlg);
      dlg.showModal();
      return entry;
    }
    function personName(W, p, fallbackId) {
      if (p && (p.display_name || p.handle)) return p.display_name || p.handle;
      const id = p && p.id != null ? p.id : fallbackId;
      try {
        const look = W.env.person || host.person;
        const q = typeof look === 'function' && id != null ? look(Number(id), W.m.conversation_id) : null;
        if (q && (q.display_name || q.handle)) return q.display_name || q.handle;
      } catch (_e) { /* fall through */ }
      return id != null ? 'Member #' + id : 'Member';
    }
    const GUEST_REASONS = {
      guest_edit_disabled: "Widget edits are off for this guest's account.",
      scope_edit_disabled: "This guest's access doesn't allow widget edits in this chat.",
    };

    function openCollaborators(W) {
      const d = widgetDialog(W, 'Collaborators', 'Who may edit this widget. Owner, Consuls, Senators, and the controller can always edit.', 'collab');
      const key = W.key, mid = W.mid;
      let seq = 0, everyoneTouched = false;
      const err = el('p', { class: 'lw-dlg-err', role: 'alert', hidden: true });
      const save = el('button', { type: 'button', class: 'primary ctl-face', text: 'Save' });
      const cancel = el('button', { type: 'button', class: 'quiet ctl-face', text: 'Cancel', onclick: () => d.dlg.close() });
      d.foot.append(err, cancel, save);
      let data = null, draftEveryone = false;
      const draft = new Map();                       // principal_id -> '' | 'deny' | 'allow' | 'allow:code'
      const grantKey = (eff, sc) => (eff === 'allow' ? (sc === 'code' ? 'allow:code' : 'allow') : (eff === 'deny' ? 'deny' : ''));
      const render = () => {
        d.body.replaceChildren();
        if (!data) { d.body.append(el('p', { class: 'lw-dlg-empty', text: 'Loading…' })); save.disabled = true; return; }
        const everyone = el('button', {
          type: 'button', role: 'switch', class: 'lw-collab-all lw-collab-everyone',
          'aria-checked': String(!!draftEveryone),
          onclick: () => {
            draftEveryone = !draftEveryone;
            everyone.setAttribute('aria-checked', String(draftEveryone));
            everyoneTouched = draftEveryone !== !!data.everyone;
            sync();
          },
        }, el('span', { class: 'lw-collab-all-label', text: 'Everyone in this chat can edit state' }),
          el('span', { class: 'notify-switch', 'aria-hidden': 'true' }));
        d.body.append(everyone);
        const list = el('ul', { class: 'lw-collab-list', 'aria-label': 'People' });
        for (const m of data.members || []) {
          const name = personName(liveCard(key) || W, m);
          const row = el('li', { class: 'lw-collab-row' + (m.always_allowed ? ' is-locked' : '') + (m.layer1_allowed === false ? ' is-off' : '') });
          const roleLbl = m.is_controller ? 'Controller' : m.kind === 'owner' ? 'Owner'
            : m.role === 'consul' ? 'Consul' : m.role === 'senator' ? 'Senator'
              : m.kind === 'guest' ? 'Guest' : m.kind === 'agent' ? 'Agent' : 'Member';
          const who = el('div', { class: 'lw-collab-who' }, el('span', { class: 'lw-collab-name', text: name }),
            el('span', { class: 'lw-collab-kind', text: roleLbl }));
          if (m.layer1_allowed === false && m.disabled_reason) who.append(el('span', { class: 'lw-collab-why', text: GUEST_REASONS[m.disabled_reason] || 'Cannot edit here.' }));
          row.append(who);
          if (m.always_allowed) {
            row.append(el('span', { class: 'lw-collab-lock', text: roleLbl === 'Controller' || roleLbl === 'Owner' ? 'Always allowed' : `${roleLbl} · Always allowed` }));
          } else {
            const sel = el('select', { class: 'lw-collab-effect', 'aria-label': 'Edit access for ' + name });
            const opts = [['', 'Default'], ['deny', 'None'], ['allow', 'State']];
            if (m.kind !== 'guest' && m.can_grant_code !== false) opts.push(['allow:code', 'Code + State']);
            for (const [v, t] of opts) sel.append(el('option', { value: v, text: t }));
            const baseVal = grantKey(m.effect, m.scope);
            sel.value = draft.has(m.id) ? draft.get(m.id) : baseVal;
            sel.disabled = m.layer1_allowed === false;
            sel.onchange = () => {
              const v = sel.value || '';
              if (v === baseVal) draft.delete(m.id); else draft.set(m.id, v);
              sync();
            };
            row.append(sel);
          }
          list.append(row);
        }
        if (!(data.members || []).length) list.append(el('li', { class: 'lw-dlg-empty', text: 'No one else is in this chat.' }));
        d.body.append(list);
        sync();
      };
      const changes = () => {
        const body = {};
        if (data && draftEveryone !== !!data.everyone) body.everyone = draftEveryone;
        const out = [];
        for (const m of (data && data.members) || []) {
          if (m.always_allowed || !draft.has(m.id)) continue;
          const want = draft.get(m.id), had = grantKey(m.effect, m.scope);
          if (want === had) continue;
          if (!want) out.push({ principal_id: m.id, effect: 'remove' });
          else if (want === 'deny') out.push({ principal_id: m.id, effect: 'deny' });
          else if (want === 'allow:code') out.push({ principal_id: m.id, effect: 'allow', scope: 'code' });
          else out.push({ principal_id: m.id, effect: 'allow' });
        }
        if (out.length) body.collaborators = out;
        return body;
      };
      const sync = () => { save.disabled = !data || !Object.keys(changes()).length; };
      const load = async () => {
        const my = ++seq, w = liveCard(key);
        if (!w) return;
        let got;
        try { got = await w.api('GET', `/api/v1/messages/${mid}/widget/collaborators`); }
        catch (e) {
          if (my !== seq || !d.dlg.open) return;
          err.textContent = (e && e.message) || 'Could not load collaborators.'; err.hidden = false; return;
        }
        if (my !== seq || !d.dlg.open) return;
        data = got; err.hidden = true;
        if (everyoneTouched && draftEveryone === !!data.everyone) everyoneTouched = false;
        if (!everyoneTouched) draftEveryone = !!data.everyone;
        const editable = new Map((data.members || []).filter((m) => !m.always_allowed && m.layer1_allowed !== false)
          .map((m) => [m.id, grantKey(m.effect, m.scope)]));
        for (const [id, v] of Array.from(draft)) if (!editable.has(id) || editable.get(id) === v) draft.delete(id);
        render();
      };
      save.onclick = async () => {
        const body = changes();
        if (!Object.keys(body).length) return;
        save.disabled = true;
        const w = liveCard(key);
        if (!w) { d.dlg.close(); return; }
        seq += 1;
        try {
          data = await w.api('PUT', `/api/v1/messages/${mid}/widget/collaborators`, body);
          d.dlg.close();
          showToast(w, 'Collaborators saved.');
          refresh(w);
        } catch (e) {
          err.textContent = (e && e.message) || 'Could not save collaborators.'; err.hidden = false; sync();
        }
      };
      const onCollabTab = (ev) => {
        if (!d.dlg.open || !d.dlg.isConnected) { root.removeEventListener('keydown', onCollabTab, true); return; }
        const openDlgs = document.querySelectorAll('dialog[open]');
        if (!openDlgs.length || openDlgs[openDlgs.length - 1] !== d.dlg) return;
        if (ev.key !== 'Tab' || ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing || ev.keyCode === 229) return;
        const isTabbable = (n) => visible(n)
          && !n.disabled
          && n.getAttribute('aria-disabled') !== 'true'
          && n.getAttribute('aria-hidden') !== 'true'
          && !n.closest('[aria-hidden="true"], [inert], [hidden]')
          && n.tabIndex >= 0
          && getComputedStyle(n).visibility !== 'hidden';
        const stops = Array.from(d.dlg.querySelectorAll('button, input, select, textarea, [tabindex]')).filter(isTabbable);
        if (!stops.length) return;
        ev.preventDefault();
        ev.stopPropagation();
        const cur = stops.indexOf(document.activeElement);
        const next = cur < 0 ? (ev.shiftKey ? stops.length - 1 : 0) : (cur + (ev.shiftKey ? -1 : 1) + stops.length) % stops.length;
        stops[next].focus({ preventScroll: true });
      };
      root.addEventListener('keydown', onCollabTab, true);
      d.dlg.addEventListener('close', () => root.removeEventListener('keydown', onCollabTab, true), { once: true });
      d.reload = () => { if (d.dlg.open) load(); };
      render();
      load();
    }

    function shortValue(v) {
      let t;
      try { t = typeof v === 'string' ? v : JSON.stringify(v); } catch (_e) { t = String(v); }
      if (t === undefined) t = '—';
      return t.length > 80 ? t.slice(0, 79) + '…' : t;
    }
    function openHistory(W) {
      const d = widgetDialog(W, 'History', 'State, code and collaborator changes, newest first.', 'hist');
      const key = W.key, mid = W.mid;
      const list = el('ol', { class: 'lw-hist-list', 'aria-label': 'Widget history' });
      const more = el('button', { type: 'button', class: 'quiet lw-hist-more ctl-face', text: 'Load more', hidden: true });
      const err = el('p', { class: 'lw-dlg-err', role: 'alert', hidden: true });
      const lcBox = el('ol', { class: 'lw-hist-list lw-hist-lc', 'aria-label': 'Lifecycle events', hidden: true });
      const codeList = el('ol', { class: 'lw-hist-list', 'aria-label': 'Code changes' });
      const codeBox = el('section', { class: 'lw-hist-code', hidden: true }, el('h3', { class: 'lw-hist-sec', text: 'Code' }), codeList);
      const empty = el('p', { class: 'lw-dlg-empty', text: 'Loading…' });
      d.body.append(empty, list, codeBox, lcBox, err);
      d.foot.append(more, el('button', { type: 'button', class: 'quiet ctl-face', text: 'Close', onclick: () => d.dlg.close() }));
      let next = null, busy = false, count = 0, seq = 0;
      const collabLine = (x) => {
        const who = personName(liveCard(key) || W, x.person, x.principal_id);
        return x.effect ? `${who}: ${x.effect === 'allow' ? 'Allow' : 'Deny'}` : `${who}: Default`;
      };
      const entry = (e) => {
        const li = el('li', { class: 'lw-hist-item' });
        const when = e.created_at ? new Date(Number(e.created_at) * 1000).toLocaleString('en-GB',
          { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '';
        const isRename = e.event_kind === 'state_edit' && e.rev == null && Array.isArray(e.fields) && e.fields.includes('name');
        const kind = e.event_kind === 'collaborator_change' ? 'Collaborators' : (isRename ? 'Renamed' : 'State edit');
        // Task #368: a bot's edit is the bot's, never its issuer's or the controller's.
        const isBot = e.actor_kind === 'bot' || !!(e.actor && e.actor.kind === 'bot');
        const who = isBot ? `${e.bot_label || (e.actor && (e.actor.label || e.actor.display_name)) || 'Widget Bot'} (bot)`
          : personName(liveCard(key) || W, e.actor);
        li.append(el('div', { class: 'lw-hist-head' },
          el('span', { class: 'lw-hist-who', text: who }),
          el('span', { class: 'lw-hist-kind', text: kind }),
          e.rev != null ? el('span', { class: 'lw-hist-rev tnum', text: 'rev ' + e.rev }) : null,
          el('span', { class: 'lw-hist-when', text: when })));
        const fields = Array.isArray(e.fields) ? e.fields : Object.keys((e.after && typeof e.after === 'object') ? e.after : {});
        if (fields.length) li.append(el('div', { class: 'lw-hist-fields' }, fields.map((f) => el('span', { class: 'lw-hist-field', text: String(f) }))));
        const lines = el('ul', { class: 'lw-hist-diff' });
        const before = (e.before && typeof e.before === 'object') ? e.before : {}, after = (e.after && typeof e.after === 'object') ? e.after : {};
        if (e.event_kind === 'collaborator_change') {
          if ('everyone' in after) lines.append(el('li', { text: `Everyone: ${before.everyone ? 'on' : 'off'} → ${after.everyone ? 'on' : 'off'}` }));
          for (const x of after.collaborators || []) {
            const prev = (before.collaborators || []).find((b) => (b.principal_id != null && b.principal_id === x.principal_id) || (b.person && x.person && b.person === x.person));
            lines.append(el('li', { text: (prev ? collabLine(prev) + ' → ' : '') + collabLine(x) }));
          }
        } else {
          for (const f of fields.slice(0, 8)) {
            if (!(f in before) && !(f in after)) continue;
            const fmtVal = (has, val) => (isRename && f === 'name' && (val == null || val === '')) ? 'Original title' : (has ? shortValue(val) : '—');
            lines.append(el('li', { text: `${f}: ${fmtVal(f in before, before[f])} → ${fmtVal(f in after, after[f])}` }));
          }
        }
        if (lines.childElementCount) li.append(lines);
        return li;
      };
      // A null actor is someone outside this chat: say what happened, never who or where.
      const codeEntry = (e) => {
        const images = e.change === 'images', what = images ? 'Images' : 'Code', k = e.event_kind;
        const text = k === 'link' ? 'Linked shared code' : k === 'detach' ? 'Stopped sharing code'
          : k === 'publish' ? (images ? 'Updated images in every copy' : 'Updated code in every copy')
            : e.actor ? (k === 'sync' ? `Synced shared ${what.toLowerCase()}` : `${what} updated`) : `${what} updated from the original`;
        return el('li', { class: 'lw-hist-item' }, el('div', { class: 'lw-hist-head' },
          el('span', { class: 'lw-hist-who', text: e.actor ? personName(liveCard(key) || W, e.actor) : text }),
          e.actor ? el('span', { class: 'lw-hist-kind', text }) : null,
          e.rev != null ? el('span', { class: 'lw-hist-rev tnum', text: 'rev ' + e.rev }) : null,
          el('span', { class: 'lw-hist-when', text: botWhen(e.created_at) })));
      };
      const page = async () => {
        if (busy) return;
        const my = seq, w = liveCard(key);
        if (!w) { d.dlg.close(); return; }
        busy = true; more.disabled = true; err.hidden = true;
        try {
          const q = new URLSearchParams({ limit: '20' });
          if (next != null) q.set('before_id', String(next));
          const res = await w.api('GET', `/api/v1/messages/${mid}/widget/audit?${q}`);
          if (my !== seq || !d.dlg.open) return;     // superseded by a restart (a scope change), or closed
          for (const e of res.entries || []) { list.append(entry(e)); count += 1; }
          if (Array.isArray(res.lifecycle_events) && !lcBox.childElementCount && res.lifecycle_events.length) {
            for (const le of res.lifecycle_events) {
              const when = le.created_at ? new Date(Number(le.created_at) * 1000).toLocaleString('en-GB',
                { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '';
              const label = le.event_kind === 'reopen' ? 'Reopened'
                : le.event_kind === 'lease_takeover' ? 'Lease taken over'
                  : le.event_kind === 'end' ? 'Ended' : String(le.event_kind);
              lcBox.append(el('li', { class: 'lw-hist-item' },
                el('div', { class: 'lw-hist-head' },
                  el('span', { class: 'lw-hist-who', text: personName(liveCard(key) || W, le.actor) }),
                  el('span', { class: 'lw-hist-kind', text: label }),
                  le.rev != null ? el('span', { class: 'lw-hist-rev tnum', text: 'rev ' + le.rev }) : null,
                  el('span', { class: 'lw-hist-when', text: when }))));
              count += 1;
            }
            lcBox.hidden = false;
          }
          if (Array.isArray(res.code_events) && !codeList.childElementCount && res.code_events.length) {
            codeList.append(...res.code_events.map(codeEntry));
            count += res.code_events.length;
            codeBox.hidden = false;
          }
          next = res.has_more ? res.next_before_id : null;
          more.hidden = next == null;
          empty.hidden = count > 0;
          if (!count) empty.textContent = 'No edits yet.';
        } catch (e) {
          if (my !== seq || !d.dlg.open) return;
          empty.hidden = count > 0;
          if (!count) empty.textContent = '';
          err.textContent = (e && e.message) || 'Could not load history.'; err.hidden = false;
        } finally {
          if (my === seq) { busy = false; more.disabled = false; }
        }
      };
      d.restart = () => {
        if (!d.dlg.open) return;
        seq += 1; busy = false; next = null; count = 0;
        list.replaceChildren(); lcBox.replaceChildren(); lcBox.hidden = true; codeList.replaceChildren(); codeBox.hidden = true; more.hidden = true; err.hidden = true;
        empty.hidden = false; empty.textContent = 'Loading…';
        page();
      };
      more.onclick = () => page();
      page();
    }

    // ---- Task #368: Widget Bot (Home Owner or controller, on a live Home-authored widget). Reads are sequenced: only the
    // newest answer lands; the dialog follows bot events while open and closes when the widget ends. ----
    function canManageBot(W) {
      const st = W.state, v = st && st.viewer;
      return !!v && canManageCollab(W) && !st.ended && !W.ended
        && !st.is_guest_author && (v.kind === 'owner' || !!v.is_controller);
    }
    const BOT_SCOPE_NAMES = { read_state: 'Read state', write_public: 'Write public state', write_private: 'Write private state',
      checkpoint: 'Checkpoint', consume_actions: 'Answer actions', widget_chat: 'Widget chat', wake_agents: 'Wake agents',
      escalate_actions: 'Escalate actions', audio_source: 'Audio source' };
    const BOT_ACCESS_LOST = new Set(['not_member', 'no_widget', 'no_message', 'forbidden', 'not_controller']);
    function isBotAccessLost(e) { return BOT_ACCESS_LOST.has(errorCode(e)) || !!(e && (e.status === 403 || e.status === 404)); }
    function botWhen(at) {
      return at ? new Date(Number(at) * 1000).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—';
    }
    function openBot(W) {
      const d = widgetDialog(W, 'Widget Bot', 'A short-lived token that runs this widget for its controller.', 'bot');
      const key = W.key, mid = W.mid;
      let seq = 0, data = null, busy = false, syncing = false, loadedSeq = -1, loading = false, loadingLife = -1;
      const err = el('p', { class: 'lw-dlg-err', role: 'alert', hidden: true });
      const revoke = el('button', { type: 'button', class: 'danger lw-bot-revoke ctl-face', text: 'Revoke bot', hidden: true });
      const closeBtn = el('button', { type: 'button', class: 'quiet ctl-face', text: 'Close', onclick: () => d.dlg.close() });
      d.foot.append(err, revoke, closeBtn);
      const rescueFocus = () => {
        if (d.dlg.open && (revoke.hidden || revoke.disabled) && (document.activeElement === revoke || !d.dlg.contains(document.activeElement))) {
          closeBtn.focus({ preventScroll: true });
        }
      };
      const row = (k, v) => [el('dt', { text: k }), el('dd', { text: v })];
      const render = () => {
        d.body.replaceChildren();
        if (!data) { d.body.append(el('p', { class: 'lw-dlg-empty', text: 'Loading…' })); revoke.hidden = true; rescueFocus(); return; }
        const b = data.bot;
        if (!b) {
          d.body.append(el('p', { class: 'lw-dlg-empty lw-bot-none', text: 'No active bot.' }));
          revoke.hidden = true;
          rescueFocus();
          return;
        }
        const status = { active: 'Active', offline: 'Offline', expired: 'Expired' }[b.status] || 'No active bot';
        d.body.append(el('dl', { class: 'lw-bot-facts' },
          ...row('Bot', `${b.label || 'Widget Bot'} (bot)`),
          ...row('Status', status),
          ...row('Token', b.token_prefix ? b.token_prefix + '…' : '—'),
          ...row('Delivery', b.delivery_mode === 'bot_fallback' ? 'Fallback' : 'Strict'),
          ...row('Expires', botWhen(b.expires_at)),
          ...row('Last seen', b.last_seen_at ? botWhen(b.last_seen_at) : 'Never')));
        const on = Object.keys(BOT_SCOPE_NAMES).filter((k) => b.scopes && b.scopes[k]);
        d.body.append(el('div', { class: 'lw-bot-scopes', role: 'list', 'aria-label': 'Scopes' },
          ...(on.length ? on.map((k) => el('span', { class: 'lw-bot-scope', role: 'listitem', text: BOT_SCOPE_NAMES[k] }))
            : [el('span', { class: 'lw-dlg-empty', text: 'No scopes.' })])));
        d.body.append(el('p', { class: 'lw-bot-locked', text: 'A bot can never change the HTML or bundle, or end the widget.' }));
        revoke.hidden = !(b.status === 'active' || b.status === 'offline');
        revoke.disabled = busy || syncing;
        rescueFocus();
      };
      const load = async () => {
        const my = ++seq, w = liveCard(key);
        if (!w) { loading = false; return; }
        const startSeq = w.botEventSeq || 0, startLife = w.botLifeSeq || 0;
        loading = true;
        loadingLife = startLife;
        let got;
        try { got = await w.api('GET', `/api/v1/messages/${mid}/widget/bot`); }
        catch (e) {
          if (my !== seq) return;
          loading = false;
          if (!d.dlg.open) return;
          // The viewer lost the widget or the right to manage its bot: the dialog goes, nothing stale stays on screen.
          if (isBotAccessLost(e)) { d.dlg.close(); const wNow = liveCard(key); if (wNow) refresh(wNow); return; }
          err.textContent = errorText(e, 'Could not load the widget bot.'); err.hidden = false;
          revoke.disabled = busy || syncing; rescueFocus();
          return;
        }
        if (my !== seq) return;
        loading = false;
        if (!d.dlg.open) return;
        syncing = false;
        loadedSeq = Math.max(loadedSeq, startSeq);
        data = got || { bot: null }; err.hidden = true;
        render();
        if ((liveCard(key)?.botLifeSeq || 0) > startLife) load();
      };
      revoke.onclick = async () => {
        const w = liveCard(key);
        if (!w || busy || syncing) return;
        const seq0 = w.botEventSeq || 0, rev0 = (w.state && w.state.rev) || w.botRev || 0, botSeq0 = w.botSeq || 0;
        busy = true; revoke.disabled = true; rescueFocus(); err.hidden = true;
        seq += 1; loading = false;                   // a read still out is older than this revoke
        try {
          const res = await w.api('DELETE', `/api/v1/messages/${mid}/widget/bot`);
          busy = false;
          const wNow = liveCard(key);
          if (!wNow) return;
          const moved = (wNow.botSeq || 0) !== botSeq0 || (wNow.botEventSeq || 0) > seq0
            || ((wNow.state && wNow.state.rev) || wNow.botRev || 0) > rev0;
          if (moved) {
            if (res && res.revoked) showToast(wNow, 'Widget bot revoked.');
            if (d.dlg.open) load();
            return;
          }
          if (res && res.revoked) {
            wNow.bot = null;
            wNow.botId = null;
            wNow.botSeqFloor = Math.max(wNow.botSeqFloor || 0, seq0 + 1);
            wNow.botSeq = (wNow.botSeq || 0) + 1;
            wNow.botLifeSeq = (wNow.botLifeSeq || 0) + 1;
            if (wNow.state) wNow.state = Object.assign({}, wNow.state, { bot: null });
            paint(wNow);
            showToast(wNow, 'Widget bot revoked.');
            refresh(wNow);
            if (d.dlg.open) { data = { bot: null }; render(); load(); }
          } else {
            refresh(wNow);
            if (d.dlg.open) load();
          }
        } catch (e) {
          busy = false;
          if (isBotAccessLost(e)) {
            if (d.dlg.open) d.dlg.close();
            const wNow = liveCard(key);
            if (wNow) refresh(wNow);
            return;
          }
          if (!d.dlg.open) return;
          err.textContent = errorText(e, 'Could not revoke the widget bot.'); err.hidden = false;
          revoke.disabled = syncing; rescueFocus();
        }
      };
      d.loadedSeq = () => loadedSeq;
      d.reload = (stale, coalesce) => {
        if (!d.dlg.open) return;
        const w = liveCard(key);
        if (stale) {
          syncing = true;
          revoke.disabled = true;
          rescueFocus();
        }
        if (coalesce && loading && w && loadingLife === (w.botLifeSeq || 0)) return;
        load();
      };
      render();
      load();
    }

    function closeOnOutside(ev) {
      if (headTapAt || ev.target.closest('.lw-menu')) return;
      if (activeMenuAnchor && activeMenuAnchor.contains(ev.target)) return;
      closeMenus();
    }
    function closeMenus(skipPopoverFocus) {
      document.removeEventListener('pointerdown', closeOnOutside, true);
      if (activeMenuCleanup) { activeMenuCleanup(); activeMenuCleanup = null; }
      activeMenuSync = null;
      if (activeMenuAnchor && activeMenuAnchor.setAttribute) activeMenuAnchor.setAttribute('aria-expanded', 'false');
      activeMenuAnchor = null;
      activeMenuW = null;
      for (const m of document.querySelectorAll('.lw-menu')) {
        if (!skipPopoverFocus && m.matches && m.matches(':popover-open')) { try { m.hidePopover(); } catch (_e) {} }
        m.remove();
      }
      for (const c of document.querySelectorAll('.lw-card.has-menu')) c.classList.remove('has-menu');
    }

    function liveRowTile(w, label) {
      const canAtrium = typeof host.atrium === 'function' && !!host.atrium('can');
      const pin = canAtrium ? host.atrium('icon', 'local:' + w.message_id) : null;
      const LA = root.LyraAtrium;
      const fallback = () => el('span', { class: 'lw-sub-tile is-default', 'aria-hidden': 'true' }, ico('widget', 13));
      if (!pin) return fallback();
      const info = pin.kind ? pin : (LA && typeof LA.parseIconRef === 'function'
        ? LA.parseIconRef(pin.icon_ref, w.message_id, label, pin.icon_fit || null) : null);
      if (!info) return fallback();
      if (info.kind === 'custom' && typeof info.url === 'string') {
        const img = el('img', { src: info.url, alt: '', decoding: 'async', draggable: 'false' });
        const tile = el('span', { class: 'lw-sub-tile is-custom', 'data-fit': info.fit === 'contain' ? 'contain' : 'cover', 'aria-hidden': 'true' }, img);
        img.addEventListener('error', () => { tile.replaceWith(fallback()); }, { once: true });
        return tile;
      }
      const glyph = (LA.GLYPHS && LA.GLYPHS[info && info.glyph]) || (LA.GLYPHS && LA.GLYPHS.spark);
      if (!glyph) return fallback();
      const s = document.createElementNS(SVG, 'svg');
      s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('width', '13'); s.setAttribute('height', '13');
      s.setAttribute('fill', 'none'); s.setAttribute('stroke', 'currentColor');
      s.setAttribute('stroke-width', '2.2'); s.setAttribute('stroke-linecap', 'round');
      s.setAttribute('stroke-linejoin', 'round'); s.setAttribute('aria-hidden', 'true');
      for (const [tag, attrs] of glyph) {
        const n = document.createElementNS(SVG, tag);
        for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
        s.append(n);
      }
      return el('span', { class: 'lw-sub-tile', 'data-tone': (info && info.tone) || 'graphite', 'aria-hidden': 'true' }, s);
    }

    function liveRowState(w) {
      const rt = getRuntime(w.message_id);
      if (w.ended) return { label: 'Ended', cls: 'ended' };
      if (rt && rt.minimized) return { label: 'Minimized', cls: 'min' };
      if (rt) return { label: 'Floating', cls: 'float' };
      return w.mode === 'static' ? { label: 'Static', cls: 'static' } : { label: 'Live', cls: 'live' };
    }

    function liveRowBadge(w) {
      const st = liveRowState(w);
      return el('span', { class: 'lw-sub-state is-' + st.cls },
        el('span', { text: st.label }),
        el('span', { class: 'lw-sub-dot', 'aria-hidden': 'true' }));
    }

    // Task #456: live widgets are always in their chat's Widgets list. A static one is only there if someone put it there.
    function canQuickList(W) {
      if (!W || W.scope !== 'local' || W.remote || !(W.m && W.m.widget) || W.m.widget.mode !== 'static') return false;
      return !!W.m.widget.can_quick_list && !isGuestViewer() && !isConvReadOnlyIn(convOf(W));
    }
    function isGuestViewer() { return typeof host.isGuest === 'function' && host.isGuest(); }
    function noteQuickListed(mid, listed, cid) {
      if (typeof host.onWidgetMetaChange === 'function') host.onWidgetMetaChange(cid, mid, { quick_listed: listed, fromEvent: true });   // the board's copy
      const W = cards.get(key('local', mid));
      if (!W || !(W.m && W.m.widget)) return;
      W.listSeq = (W.listSeq || 0) + 1;                    // an answer or a state read that left before this one is older
      W.m.widget.quick_listed = listed;
      syncQuickList(W);
    }
    async function setQuickListed(mid, listed, W) {
      if (quickListing.has(mid)) return false;
      const card = () => cards.get(key('local', mid)) || null;
      const seq = (card() || {}).listSeq || 0, sess = curSessionGen(), acct = curAccountGen();
      quickListing.add(mid);
      try {
        const res = await host.api('POST', `/api/v1/messages/${mid}/widget/quick-list`, { listed });
        if (curSessionGen() !== sess || curAccountGen() !== acct) return false;
        if (((card() || {}).listSeq || 0) === seq) noteQuickListed(mid, !!res.quick_listed, res.conversation_id);
        showToast(W, res.quick_listed ? 'Added to chat widgets' : 'Removed from chat widgets');
        return true;
      } catch (e) {
        if (curSessionGen() === sess && curAccountGen() === acct) showToast(W, errorText(e, 'Could not change the chat widgets list.'));
        return false;
      } finally { quickListing.delete(mid); }
    }
    function syncQuickList(W, narrow) {
      if (!W.listBtn) return;
      const on = !!W.m.widget.quick_listed;
      if (narrow !== undefined) W.listBtn.hidden = narrow || host.isPhone() || !canQuickList(W);   // the menu has it at any width
      W.listBtn.setAttribute('aria-pressed', String(on));
      W.listBtn.dataset.tip = on ? 'Remove from chat widgets' : 'Add to chat widgets';
    }

    // What an empty list says: how to fill it, to someone who can.
    function emptyListText(cid) {
      return ['No widgets listed here yet', isGuestViewer() || isConvReadOnlyIn(cid) ? 'Widgets listed in this chat will appear here.'
        : 'Live widgets are listed automatically. To list a static one, choose \u201cAdd to chat widgets\u201d in its menu.'];
    }

    function positionSubmenu(menu, anchorEl, parentMenu) {
      const vw = root.innerWidth || document.documentElement.clientWidth || 1024;
      const vh = root.innerHeight || document.documentElement.clientHeight || 768;
      const pad = 8;
      const ar = anchorEl && anchorEl.getBoundingClientRect ? anchorEl.getBoundingClientRect() : { top: pad, left: pad, right: pad };
      const pr = parentMenu && parentMenu.getBoundingClientRect ? parentMenu.getBoundingClientRect() : ar;
      const w = menu.offsetWidth || 250;
      const h = menu.offsetHeight || 120;
      let left = pr.right - 2;
      let side = 'right';
      if (left + w + pad > vw) {
        left = Math.max(pad, pr.left - w + 2);
        side = 'left';
      }
      const top = Math.max(pad, Math.min(ar.top - 4, vh - h - pad));
      menu.style.left = Math.round(left) + 'px';
      menu.style.top = Math.round(top) + 'px';
      menu.dataset.side = side;
    }

    function focusLiveListSubmenu() {
      if (!liveMenu || !liveMenu.submenu || !liveMenu.el) return false;
      liveMenu.focusOnLoad = true;
      const target = liveMenu.el.querySelector('[role="menuitem"]:not([disabled]):not([aria-disabled="true"])')
        || liveMenu.el.querySelector('[role="menuitem"]:not([disabled])');
      if (target) { target.focus({ preventScroll: true }); return true; }
      return false;
    }

    function closeLiveListMenu(restoreFocus) {
      if (!liveMenu) return;
      const m = liveMenu;
      liveMenu = null;
      if (m.abort) { try { m.abort.abort(); } catch (_e) {} }
      if (m.onOutside) document.removeEventListener('pointerdown', m.onOutside, true);
      if (m.onResize) root.removeEventListener('resize', m.onResize);
      if (m.scrollBox && m.onWheel) m.scrollBox.removeEventListener('wheel', m.onWheel);
      if (m.el) m.el.remove();
      if (m.anchor && (m.submenu || (m.anchor.classList && m.anchor.classList.contains('conv-widgets-btn')))) {
        m.anchor.setAttribute('aria-expanded', 'false');
      }
      if (restoreFocus && m.back && m.back.isConnected && typeof m.back.focus === 'function') {
        m.back.focus({ preventScroll: true });
      }
    }

    function openLiveListMenu(target, convId, opts) {
      const cid = posInt(Number(convId));
      if (!cid) return;
      const o = opts || {};
      const isSub = !!o.submenu;
      const anchorEl = target instanceof Element ? target : (o.anchor instanceof Element ? o.anchor : null);
      if (liveMenu && anchorEl && liveMenu.anchor === anchorEl && liveMenu.convId === cid && o.toggle) {
        closeLiveListMenu(true);
        return;
      }
      closeMenus();
      closeLiveListMenu(false);
      const back = o.triggerEl || anchorEl || (document.activeElement && document.activeElement !== document.body ? document.activeElement : null);
      const box = host.messagesBox();
      const menu = el('div', isSub
        ? { id: 'lw-widgets-submenu', class: 'lw-live-menu ctx-menu is-submenu', role: 'menu', 'aria-label': 'Widgets in this chat', 'aria-busy': 'true' }
        : { class: 'lw-live-menu ctx-menu', role: 'dialog', 'aria-label': 'Widgets in this chat', tabindex: '-1' });
      const headCount = el('span', { class: 'lw-live-count tnum muted' });
      const head = el('div', { class: 'lw-live-head' }, el('span', { class: 'lw-live-title', text: 'Widgets' }), headCount);
      const body = el('div', { class: 'lw-live-body' }, el('p', { class: 'lw-live-empty', role: 'status', text: 'Loading widgets…' }));
      const foot = el('div', { class: 'lw-live-foot', hidden: true });
      const setSubLoading = () => menu.replaceChildren(
        el('button', { type: 'button', role: 'menuitem', class: 'ctx-item lw-sub-loading', 'aria-disabled': 'true' },
          el('span', { class: 'lw-sub-spin', 'aria-hidden': 'true' }),
          el('span', { text: 'Loading widgets…' })));
      if (isSub) setSubLoading();
      else menu.append(head, body, foot);
      document.body.append(menu);

      const m = liveMenu = {
        el: menu, convId: cid, page: 1, totalPages: 1, totalCount: 0,
        anchor: anchorEl, pt: anchorEl ? null : target, back,
        submenu: isSub, focusOnLoad: !!o.focusOnLoad, parentMenu: o.parentMenu || null,
        parentAnchor: o.parentAnchor || null, onCount: o.onCount || null,
        onReturnToParent: o.onReturnToParent || null, onCloseAll: o.onCloseAll || null,
        abort: null, seq: 0, sess: curSessionGen(), acct: curAccountGen(), org: curOrgKey(),
        scrollBox: box, scrollTop: box ? box.scrollTop : 0, scrollLeft: box ? box.scrollLeft : 0,
      };
      if (anchorEl && (isSub || (anchorEl.classList && anchorEl.classList.contains('conv-widgets-btn')))) {
        anchorEl.setAttribute('aria-expanded', 'true');
      }

      const reposition = () => {
        if (liveMenu !== m || !menu.isConnected) return;
        if (isSub) { positionSubmenu(menu, m.anchor, m.parentMenu); return; }
        const posTarget = m.anchor && m.anchor.isConnected ? m.anchor.getBoundingClientRect() : m.pt;
        positionViewportMenu(menu, posTarget, !!m.anchor);
      };
      reposition();

      // After the rows are gone: is the reader working in some other place? Then a reload leaves the focus there.
      const elsewhere = () => !!document.activeElement && document.activeElement !== document.body && !menu.contains(document.activeElement);
      const loadPage = async (nextPage, focusHint) => {
        if (liveMenu !== m) return;
        const seq = ++m.seq;
        if (m.abort) { try { m.abort.abort(); } catch (_e) {} }
        const ctl = new AbortController();
        m.abort = ctl;
        m.page = Math.max(1, Number(nextPage) || 1);
        try {
          // The server puts the live ones first, then the static ones in the list, each kind newest first.
          const res = await host.api('GET', `/api/v1/conversations/${cid}/widgets?page=${m.page}&limit=5&mode=all&active=1&listed=1`, undefined, ctl.signal);
          if (liveMenu !== m || seq !== m.seq || curSessionGen() !== m.sess || curAccountGen() !== m.acct || curOrgKey() !== m.org) return;
          const list = Array.isArray(res && res.widgets) ? res.widgets : [];
          const lives = list.filter((w) => w.mode === 'live'), statics = list.filter((w) => w.mode !== 'live');
          m.totalCount = Math.max(list.length, Number(res && res.total_count) || 0);
          m.totalPages = Math.max(1, Math.ceil(m.totalCount / 5));
          if (m.page > m.totalPages) { loadPage(m.totalPages, focusHint); return; }   // the last page emptied meanwhile

          if (isSub) {
            menu.removeAttribute('aria-busy');
            if (typeof m.onCount === 'function') m.onCount(m.totalCount);
            const kids = [];
            if (!list.length) {
              const [title, sub] = emptyListText(cid);
              kids.push(el('div', { class: 'lw-sub-empty', role: 'menuitem', 'aria-disabled': 'true' },
                el('span', { class: 'lw-sub-empty-title', text: title }), el('span', { class: 'lw-sub-empty-sub', text: sub })));
            } else {
              list.forEach((w, i) => {
                const label = String(w.display_name || w.custom_name || w.title || ('Widget #' + w.message_id)).trim();
                if (i && i === lives.length) kids.push(el('div', { class: 'ctx-sep', role: 'separator' }));
                const row = el('button', {
                  type: 'button', role: 'menuitem', class: 'ctx-item lw-sub-item', 'data-mid': String(w.message_id),
                  title: label,
                  onclick: () => {
                    const pa = m.parentAnchor || m.back;
                    if (typeof m.onCloseAll === 'function') m.onCloseAll(false);
                    else closeLiveListMenu(false);
                    if (w.ended && typeof host.jump === 'function') host.jump(w.message_id, w.conversation_id || cid);
                    else openRuntime(w.message_id, { convId: w.conversation_id || cid, title: label, triggerEl: pa, focus: true });
                  },
                }, liveRowTile(w, label),
                  el('span', { class: 'lw-sub-name', text: label }),
                  liveRowBadge(w));
                row.addEventListener('keydown', (ev) => {
                  if (ev.key === 'Enter' && ev.shiftKey && typeof host.jump === 'function') {
                    ev.preventDefault(); ev.stopPropagation();
                    if (typeof m.onCloseAll === 'function') m.onCloseAll(false);
                    else closeLiveListMenu(false);
                    host.jump(w.message_id, w.conversation_id || cid);
                  }
                });
                kids.push(row);
              });
            }
            kids.push(el('div', { class: 'ctx-sep', role: 'separator' }));
            kids.push(el('button', {
              type: 'button', role: 'menuitem', class: 'ctx-item lw-sub-all', 'data-act': 'all-widgets',
              onclick: () => {
                const pa = m.parentAnchor || m.back;
                if (typeof m.onCloseAll === 'function') m.onCloseAll(false);
                else closeLiveListMenu(false);
                openLiveListMenu(pa, cid, { triggerEl: pa });
              },
            }, el('span', { text: m.totalCount > 5 ? `All widgets (${m.totalCount})…` : 'All widgets' }),
              el('kbd', { class: 'ctx-hint', text: 'W' })));
            const items = () => Array.from(menu.querySelectorAll('[role="menuitem"]:not([disabled]):not([aria-disabled="true"])'));
            const on = document.activeElement, was = items().indexOf(on), wasMid = was >= 0 ? on.dataset.mid : null;
            menu.replaceChildren(...kids);
            reposition();
            if (focusHint === 'keep') {                      // the list changed under an open menu: stay where the reader was
              const now = items();
              if (was >= 0) (now.find((n) => wasMid && n.dataset.mid === wasMid) || now[Math.min(was, now.length - 1)]).focus({ preventScroll: true });
            } else if (m.focusOnLoad || was >= 0) items()[0].focus({ preventScroll: true });
            return;
          }

          headCount.textContent = m.totalCount ? String(m.totalCount) : '';

          if (!list.length) {
            const [title, sub] = emptyListText(cid);
            body.replaceChildren(el('div', { class: 'lw-live-empty', role: 'status' }, el('p', { text: title }), el('p', { text: sub })));
            foot.hidden = true;
            foot.replaceChildren();
            reposition();
            if (!menu.contains(document.activeElement) && !(focusHint === 'keep' && elsewhere())) menu.focus({ preventScroll: true });
            return;
          }

          const rowOf = (w) => {
            const label = String(w.display_name || w.custom_name || w.title || ('Widget #' + w.message_id)).trim();
            const rt = getRuntime(w.message_id);
            const authorName = w.author && (w.author.display_name || w.author.handle);
            const floatBtn = el('button', {
              type: 'button', class: 'ctx-item lw-live-item', 'data-mid': String(w.message_id),
              title: label,
              onclick: () => {
                closeLiveListMenu(false);
                openRuntime(w.message_id, { convId: w.conversation_id || cid, title: label, triggerEl: m.back, focus: true });
              },
            },
              el('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, ico(rt ? 'float' : 'widget', 15)),
              el('span', { class: 'lw-live-text' },
                el('span', { class: 'lw-live-name', text: label }),
                authorName ? el('span', { class: 'lw-live-sub', text: authorName }) : null),
              liveRowBadge(w));
            floatBtn.addEventListener('keydown', (ev) => {
              if (ev.key === 'Enter' && ev.shiftKey && typeof host.jump === 'function') {
                ev.preventDefault(); ev.stopPropagation();
                closeLiveListMenu(false);
                host.jump(w.message_id, w.conversation_id || cid);
              }
            });
            const jumpBtn = typeof host.jump === 'function' ? el('button', {
              type: 'button', class: 'lw-live-jump ctl-face is-icon', 'data-mid': String(w.message_id),
              'aria-label': `Jump to ${label} in chat`, title: 'Jump to chat',
              onclick: (ev) => {
                ev.stopPropagation();
                closeLiveListMenu(false);
                host.jump(w.message_id, w.conversation_id || cid);
              },
            }, ico('route', 14)) : null;
            const unlistBtn = w.mode === 'static' && w.can_quick_list && !isConvReadOnlyIn(cid) ? el('button', {
              type: 'button', class: 'lw-live-jump lw-live-unlist ctl-face is-icon', 'data-mid': String(w.message_id),
              'aria-label': `Remove ${label} from this list`, title: 'Remove from list',
              onclick: async (ev) => {
                ev.stopPropagation();
                if (await setQuickListed(w.message_id, false, null) && liveMenu === m) m.reload();
              },
            }, ico('list', 14)) : null;
            return el('li', { class: 'lw-live-row' }, floatBtn, unlistBtn, jumpBtn);
          };
          // Headings only where a chat has both kinds; each says how many there are on all pages.
          const liveCount = Number(res.live_count) || 0, staticCount = m.totalCount - liveCount;
          const both = liveCount > 0 && staticCount > 0;
          // Read just before the rows go: what the keyboard was on, so a list that changed under it keeps the place.
          const at = document.activeElement, atRow = at && at.closest && menu.contains(at) ? at.closest('.lw-live-row') : null;
          const place = atRow && { mid: at.dataset.mid, unlist: at.classList.contains('lw-live-unlist'), jump: at.classList.contains('lw-live-jump'),
            i: Array.from(body.querySelectorAll('.lw-live-row')).indexOf(atRow) };
          body.replaceChildren(...[['Live', lives, liveCount], ['Static', statics, staticCount]]
            .filter(([, rows]) => rows.length).flatMap(([name, rows, n]) => [
              both ? el('div', { class: 'lw-live-sec', 'aria-hidden': 'true' }, el('span', { text: name }), el('span', { class: 'tnum', text: String(n) })) : null,
              el('ul', { class: 'lw-live-list', 'aria-label': `${name} widgets` }, ...rows.map(rowOf)),
            ]).filter(Boolean));

          if (m.totalPages > 1) {
            const prevBtn = el('button', {
              type: 'button', class: 'quiet lw-live-pg ctl-face', 'data-dir': 'prev',
              disabled: m.page <= 1, 'aria-label': 'Previous page',
              onclick: () => loadPage(m.page - 1, 'prev'),
            }, ico('prev', 14), el('span', { text: 'Prev' }));
            const nextBtn = el('button', {
              type: 'button', class: 'quiet lw-live-pg ctl-face', 'data-dir': 'next',
              disabled: m.page >= m.totalPages, 'aria-label': 'Next page',
              onclick: () => loadPage(m.page + 1, 'next'),
            }, el('span', { text: 'Next' }), ico('next', 14));
            const info = el('span', { class: 'lw-live-page tnum', text: `${m.page} / ${m.totalPages}` });
            foot.replaceChildren(prevBtn, info, nextBtn);
            foot.hidden = false;
          } else {
            foot.hidden = true;
            foot.replaceChildren();
          }
          reposition();
          if (focusHint === 'prev' || focusHint === 'next') {
            const want = foot.querySelector(`.lw-live-pg[data-dir="${focusHint}"]:not(:disabled)`)
              || foot.querySelector('.lw-live-pg:not(:disabled)')
              || body.querySelector('.lw-live-item');
            if (want) want.focus({ preventScroll: true });
          } else if (focusHint === 'keep') {
            if (place) {
              const rows = Array.from(body.querySelectorAll('.lw-live-row'));
              const same = rows.find((r) => r.querySelector('.lw-live-item').dataset.mid === place.mid);
              const row = same || rows[Math.min(place.i, rows.length - 1)];
              const want = (same && place.unlist && row.querySelector('.lw-live-unlist'))
                || (same && place.jump && row.querySelector('.lw-live-jump:not(.lw-live-unlist)')) || row.querySelector('.lw-live-item');
              want.focus({ preventScroll: true });
            } else if (!menu.contains(document.activeElement) && !elsewhere()) menu.focus({ preventScroll: true });
          } else {
            const first = body.querySelector('.lw-live-item');
            if (first) first.focus({ preventScroll: true });
          }
        } catch (e) {
          if (liveMenu !== m || seq !== m.seq || (e && e.name === 'AbortError')) return;
          if (curSessionGen() !== m.sess || curAccountGen() !== m.acct || curOrgKey() !== m.org) return;
          if (isSub) {
            menu.removeAttribute('aria-busy');
            const retryBtn = el('button', {
              type: 'button', role: 'menuitem', class: 'ctx-item lw-sub-retry', 'data-act': 'retry',
              onclick: () => {
                m.focusOnLoad = true;
                menu.setAttribute('aria-busy', 'true');
                setSubLoading();
                loadPage(1);
              },
            }, el('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, ico('reload', 14)),
              el('span', { text: 'Retry loading widgets' }));
            menu.replaceChildren(
              el('button', { type: 'button', role: 'menuitem', class: 'ctx-item lw-sub-err-msg', 'aria-disabled': 'true', text: "Couldn't load widgets" }),
              retryBtn);
            reposition();
            if (m.focusOnLoad || menu.contains(document.activeElement)) retryBtn.focus({ preventScroll: true });
            return;
          }
          const retryBtn = el('button', { type: 'button', class: 'quiet lw-live-retry ctl-face', text: 'Retry', onclick: () => loadPage(m.page) });
          body.replaceChildren(el('div', { class: 'lw-live-err', role: 'alert' }, el('span', { text: 'Could not load widgets.' }), retryBtn));
          foot.hidden = true;
          reposition();
          if (!(focusHint === 'keep' && elsewhere())) retryBtn.focus({ preventScroll: true });
        } finally {
          if (m.abort === ctl) m.abort = null;
        }
      };
      m.reload = () => loadPage(m.page, 'keep');

      menu.addEventListener('keydown', (ev) => {
        if (isSub) {
          if (ev.key === 'Escape' || ev.key === 'ArrowLeft') {
            ev.preventDefault(); ev.stopPropagation();
            closeLiveListMenu(false);
            if (typeof m.onReturnToParent === 'function') m.onReturnToParent();
            return;
          }
          if (ev.key === 'Tab') {
            closeLiveListMenu(false);
            if (typeof m.onCloseAll === 'function') m.onCloseAll(false);
            return;
          }
          const items = Array.from(menu.querySelectorAll('[role="menuitem"]:not([disabled]):not([aria-disabled="true"])'));
          if (!items.length) return;
          const idx = items.indexOf(document.activeElement);
          if (ev.key === 'ArrowDown') { ev.preventDefault(); ev.stopPropagation(); items[idx < 0 ? 0 : (idx + 1) % items.length].focus({ preventScroll: true }); }
          else if (ev.key === 'ArrowUp') { ev.preventDefault(); ev.stopPropagation(); items[idx < 0 ? items.length - 1 : (idx - 1 + items.length) % items.length].focus({ preventScroll: true }); }
          else if (ev.key === 'Home') { ev.preventDefault(); ev.stopPropagation(); items[0].focus({ preventScroll: true }); }
          else if (ev.key === 'End') { ev.preventDefault(); ev.stopPropagation(); items[items.length - 1].focus({ preventScroll: true }); }
          return;
        }
        if (ev.key === 'Escape') {
          ev.preventDefault(); ev.stopPropagation();
          closeLiveListMenu(true);
          return;
        }
        const rows = Array.from(menu.querySelectorAll('.lw-live-item'));
        const ae = document.activeElement;
        const rowEl = ae && ae.closest ? ae.closest('.lw-live-row') : null;
        const rowMain = rowEl ? rowEl.querySelector('.lw-live-item') : null;
        const rowBtns = rowEl ? Array.from(rowEl.querySelectorAll('button')) : [], col = rowBtns.indexOf(ae);
        const idx = rowMain ? rows.indexOf(rowMain) : -1;
        if (ev.key === 'ArrowDown' && rows.length) {
          ev.preventDefault();
          rows[idx < 0 ? 0 : (idx + 1) % rows.length].focus();
        } else if (ev.key === 'ArrowUp' && rows.length) {
          ev.preventDefault();
          rows[idx < 0 ? rows.length - 1 : (idx - 1 + rows.length) % rows.length].focus();
        } else if (ev.key === 'Home' && rows.length) {
          ev.preventDefault(); rows[0].focus();
        } else if (ev.key === 'End' && rows.length) {
          ev.preventDefault(); rows[rows.length - 1].focus();
        } else if (ev.key === 'ArrowRight' && col >= 0 && rowBtns[col + 1]) {
          ev.preventDefault(); rowBtns[col + 1].focus();
        } else if (ev.key === 'ArrowLeft' && col > 0) {
          ev.preventDefault(); rowBtns[col - 1].focus();
        } else if (ev.key === 'PageDown' && m.page < m.totalPages) {
          ev.preventDefault(); loadPage(m.page + 1, 'next');
        } else if (ev.key === 'PageUp' && m.page > 1) {
          ev.preventDefault(); loadPage(m.page - 1, 'prev');
        }
      });

      m.onOutside = (ev) => {
        if (menu.contains(ev.target)) return;
        if (m.anchor && m.anchor.contains(ev.target)) return;
        if (isSub && m.parentMenu && m.parentMenu.contains(ev.target)) return;
        closeLiveListMenu(false);
      };
      m.onResize = () => closeLiveListMenu(false);
      m.onWheel = () => {
        const hadFocus = isSub && menu.contains(document.activeElement);
        closeLiveListMenu(false);
        if (hadFocus && typeof m.onReturnToParent === 'function') m.onReturnToParent();
      };
      setTimeout(() => { if (liveMenu === m) document.addEventListener('pointerdown', m.onOutside, true); }, 0);
      root.addEventListener('resize', m.onResize);
      if (box) box.addEventListener('wheel', m.onWheel, { passive: true });
      if (isSub) {
        menu.addEventListener('pointerenter', () => {
          if (typeof o.onSubmenuEnter === 'function') o.onSubmenuEnter();
        });
        menu.addEventListener('pointerleave', (ev) => {
          if (ev.pointerType !== 'touch' && typeof o.onSubmenuLeave === 'function') o.onSubmenuLeave();
        });
      }
      if (!isSub) menu.focus({ preventScroll: true });
      loadPage(1);
    }

    // ---- keyboard: the board's row keys reach the header tools (they are bubble buttons); the arrows go on from the
    // last tool to the frame and back. Enter on the frame goes in, Esc inside it comes back out to the frame. ----
    function tools(W) { return [...W.tools.querySelectorAll('button')].filter((b) => !b.hidden && b.getClientRects().length > 0); }
    function stops(W) {
      if (isInlinePreview(W)) {
        return tools(W).concat(W.showAllBtn && isFocusableVisible(W.showAllBtn) ? [W.showAllBtn] : []);
      }
      return tools(W).concat(W.box.hidden || W.body.classList.contains('is-msg') ? [...W.body.querySelectorAll('button')] : [W.box]);
    }
    function onKey(W, ev) {
      const inMenuOrDlg = !!ev.target.closest?.('.lw-menu, dialog.lw-dlg');
      const shield = (W.floating || W.expanded) && !inMenuOrDlg;
      if (!ev.defaultPrevented && !ev.altKey && !ev.ctrlKey && !ev.metaKey && !inMenuOrDlg) {
        const list = tools(W), canEnter = !isInlinePreview(W) && !W.box.hidden && !W.body.classList.contains('is-msg');
        if (ev.target === list[list.length - 1] && ev.key === 'ArrowRight' && canEnter) {
          ev.preventDefault(); ev.stopPropagation(); W.box.focus();
        } else if (ev.target === W.box && (ev.key === 'ArrowLeft' || ev.key === 'ArrowUp') && list.length) {
          ev.preventDefault(); ev.stopPropagation(); list[list.length - 1].focus();
        } else if (ev.target === W.box && ev.key === 'Escape') {
          const anchor = anchorNodeOf(W);
          const row = anchor && anchor.closest ? anchor.closest('.msg') : null;
          if (row) { ev.preventDefault(); ev.stopPropagation(); row.focus(); }
        }
      }
      const isAtriumDigit = (W.floating || W.expanded) && !W.dockMode && !ev.defaultPrevented
        && !ev.altKey && !ev.ctrlKey && !ev.metaKey && !ev.shiftKey && !ev.repeat
        && ev.key >= '0' && ev.key <= '9'
        && !(focusedWidget === W && W.captureKeys && W.captureKeys.has(ev.key));
      if (shield && !ev.isComposing && ev.keyCode !== 229 && (ev.key !== 'Escape' || ev.defaultPrevented) && !isAtriumDigit) {
        ev.stopPropagation();
      }
    }
    function enterFrame(W, opts) {
      clearKbdFocus();
      if (!W.frame || isInlinePreview(W)) return;
      W.frame.focus({ preventScroll: true });
      setFrameFocused(W);
      if (!W.port) return;
      const o = opts || {};
      const msg = { type: 'lw:focus' };
      if (o.preserve) msg.preserve = true;
      if (o.body) msg.body = true;
      if (o.edge === 'first' || o.edge === 'last') msg.edge = o.edge;
      W.port.postMessage(msg);
    }
    function focusFirst(cardEl) {
      const W = cardEl && cardEl._lw;
      if (!W) return false;
      const list = stops(W);
      if (!list.length) return false;
      list[0].focus();
      return true;
    }

    function viewerIdNow() { return posInt(typeof host.viewerId === 'function' ? host.viewerId() : null); }
    function currentConvId() { return posInt(typeof host.convId === 'function' ? host.convId() : null); }
    function isEnded(W) {
      if (W && W.m && W.m.widget && W.m.widget.mode === 'static') return false;
      return Boolean(W.ended || (W.state ? W.state.ended : W.m && W.m.widget && W.m.widget.ended));
    }
    function isCancelled(W) { return !!((W.m && W.m.state === 'cancelled') || (W.state && W.state.cancelled)); }
    function convOf(W) {
      return posInt(W && W.convId) || posInt(W && W.m && W.m.conversation_id) || (W && W.staged ? null : currentConvId());
    }
    // R2 (#3179): a card in full view or floating sits in the top layer, above the board's toasts. Its confirmation goes to
    // a top-layer stack of its own, raised above the card (no aria-live: announce() already speaks it). Inline, it is the
    // board's own toast.
    let toastLayer = null;
    function dropToast(t) {
      t.remove();
      if (toastLayer && !toastLayer.children.length && toastLayer.matches(':popover-open')) toastLayer.hidePopover();
    }
    function clearToasts() {
      if (!toastLayer) return;
      toastLayer.replaceChildren();
      if (toastLayer.matches(':popover-open')) toastLayer.hidePopover();
    }
    function showToast(W, text) {
      if (typeof host.toast !== 'function') return;
      if (!(W && (W.expanded || W.floating)) || typeof HTMLElement.prototype.showPopover !== 'function') { host.toast(text); return; }
      if (!toastLayer || !toastLayer.isConnected) {
        toastLayer = el('div', { class: 'toasts lw-toasts', popover: 'manual' });
        document.body.append(toastLayer);
      }
      const t = el('div', { class: 'toast' }, el('span', { class: 'toast-text', text }),
        el('button', { type: 'button', class: 'toast-close ctl-face is-icon', 'aria-label': 'Dismiss', onclick: () => dropToast(t) }, '×'));
      toastLayer.append(t);
      while (toastLayer.children.length > 3) toastLayer.firstChild.remove();
      if (toastLayer.matches(':popover-open')) toastLayer.hidePopover();
      toastLayer.showPopover();                      // shown last: above the card in the top layer
      setTimeout(() => { t.classList.add('is-leaving'); setTimeout(() => dropToast(t), 200); }, 3200);
    }

    let live = null;
    function announce(text) {
      if (!live) { live = el('div', { class: 'sr-only', 'aria-live': 'polite' }); document.body.append(live); }
      live.textContent = text;
    }

    async function floatById(mid, opts) {
      const o = opts || {};
      const res = await openRuntime(mid, o);
      if (res && !res.ok && !res.chooser && res.reason !== 'launching' && res.reason !== 'cancelled') {
        if (res.reason === 'ended') {
          showToast(null, 'This widget has ended.');
          if (o.convId != null && typeof host.onWidgetMetaChange === 'function') host.onWidgetMetaChange(o.convId, Number(mid), { ended: true, fromEvent: true });
        } else if (res.reason === 'revoked') {
          if (typeof host.toast === 'function') host.toast('You no longer have access to this widget.', 'bad');
        } else if (res.reason === 'error' || res.reason === 'no_conversation') {
          if (typeof host.toast === 'function') host.toast('Could not float this widget.', 'bad');
        }
      }
      return res;
    }

    function resizeStandalone() {
      if (host.standalone) for (const W of cards.values()) if (W.port) postViewport(W);
    }
    return { mount, resizeStandalone, onEvent, connection, dropScope, leave, resume, focusFirst, retheme, avatarsChanged, syncZoomable,
      syncAudioChrome: (W) => { if (W && (W.expanded || W.floating)) fit(W); },
      openRuntime, floatById, minimizeRuntime, restoreRuntime, closeRuntime, focusRuntime, isRuntimeTopmost, watchInput, holdsText, mayLeave,
      agentFrame, agentViews, agentPicture, agentKey, agentWindow,
      // Back to where the card was before its full view, without taking the focus.
      leaveFullView: () => { for (const W of cards.values()) if (W.expanded) collapseFull(W, false); },
      capturesKey, getFocusedKey: () => (focusedWidget && isDesktopWindowCard(focusedWidget) ? focusedWidget.key : null),
      openLiveListMenu, closeLiveListMenu, closeMenus,
      isLiveListOpen: () => !!(liveMenu && liveMenu.el && liveMenu.el.isConnected),
      isLiveListSubmenu: () => !!(liveMenu && liveMenu.submenu && liveMenu.el && liveMenu.el.isConnected),
      focusLiveListSubmenu,
      getRuntimes, getRuntime,
      subscribeRuntimes: (cb) => { if (typeof cb !== 'function') return () => {}; runtimeSubs.add(cb); return () => runtimeSubs.delete(cb); },
      setLauncherHooks: (h) => { launcherHooks = h && typeof h === 'object' ? h : {}; },
      refreshStaged, refreshScope, onArchiveChange, onAuthPurge, onAudioChange, stagedKeys, warmShell,
      count: () => cards.size,
      frames: () => Array.from(cards.values()).filter((W) => W.frame).length };
  }

  root.LyraWidgets = { create, sha256Hex, _sha256Bytes: sha256Bytes, _bridge: bridge };
})(window);

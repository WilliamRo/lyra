// Lyra brand.js: the Fu hexagram mark, provider marks and theme bootstrapping.
// Loaded without defer in <head> so a stored theme applies before first paint.
//
//   LyraBrand.logo(size, {document, title})        -> <svg class="lyra-logo">
//   LyraBrand.provider(key, size, {document, title}) -> <span class="prov prov-<key>"> with an inline mark
//   LyraBrand.providerName(key)                    -> "Anthropic", "OpenAI", ...
//   LyraBrand.applyTheme('dark' | 'light' | null)  -> effective theme; null follows the system
// Provider marks are the brands' own single-path glyphs, inlined as SVG data (no external URLs):
// Anthropic, Google, Google Gemini, Meta and Moonshot AI from Simple Icons (CC0-1.0); OpenAI, DeepSeek, xAI and Qwen from
// LobeHub lobe-icons (MIT). They identify the provider an account belongs to.
(function (root) {
  'use strict';

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var GOLD = '#facc15';
  var VIEW_KEY = 'lyra.ui.v2.state';
  var logoSeq = 0;

  var MARKS = {
    anthropic: { name: 'Anthropic', color: '#d97757', d: "M17.3041 3.541h-3.6718l6.696 16.918H24Zm-10.6082 0L0 20.459h3.7442l1.3693-3.5527h7.0052l1.3693 3.5528h3.7442L10.5363 3.5409Zm-.3712 10.2232 2.2914-5.9456 2.2914 5.9456Z" },
    openai: { name: 'OpenAI', color: null, d: "M9.205 8.658v-2.26c0-.19.072-.333.238-.428l4.543-2.616c.619-.357 1.356-.523 2.117-.523 2.854 0 4.662 2.212 4.662 4.566 0 .167 0 .357-.024.547l-4.71-2.759a.797.797 0 00-.856 0l-5.97 3.473zm10.609 8.8V12.06c0-.333-.143-.57-.429-.737l-5.97-3.473 1.95-1.118a.433.433 0 01.476 0l4.543 2.617c1.309.76 2.189 2.378 2.189 3.948 0 1.808-1.07 3.473-2.76 4.163zM7.802 12.703l-1.95-1.142c-.167-.095-.239-.238-.239-.428V5.899c0-2.545 1.95-4.472 4.591-4.472 1 0 1.927.333 2.712.928L8.23 5.067c-.285.166-.428.404-.428.737v6.898zM12 15.128l-2.795-1.57v-3.33L12 8.658l2.795 1.57v3.33L12 15.128zm1.796 7.23c-1 0-1.927-.332-2.712-.927l4.686-2.712c.285-.166.428-.404.428-.737v-6.898l1.974 1.142c.167.095.238.238.238.428v5.233c0 2.545-1.974 4.472-4.614 4.472zm-5.637-5.303l-4.544-2.617c-1.308-.761-2.188-2.378-2.188-3.948A4.482 4.482 0 014.21 6.327v5.423c0 .333.143.571.428.738l5.947 3.449-1.95 1.118a.432.432 0 01-.476 0zm-.262 3.9c-2.688 0-4.662-2.021-4.662-4.519 0-.19.024-.38.047-.57l4.686 2.71c.286.167.571.167.856 0l5.97-3.448v2.26c0 .19-.07.333-.237.428l-4.543 2.616c-.619.357-1.356.523-2.117.523zm5.899 2.83a5.947 5.947 0 005.827-4.756C22.287 18.339 24 15.84 24 13.296c0-1.665-.713-3.282-1.998-4.448.119-.5.19-.999.19-1.498 0-3.401-2.759-5.947-5.946-5.947-.642 0-1.26.095-1.88.31A5.962 5.962 0 0010.205 0a5.947 5.947 0 00-5.827 4.757C1.713 5.447 0 7.945 0 10.49c0 1.666.713 3.283 1.998 4.448-.119.5-.19 1-.19 1.499 0 3.401 2.759 5.946 5.946 5.946.642 0 1.26-.095 1.88-.309a5.96 5.96 0 004.162 1.713z", evenodd: true },
    google: { name: 'Google', color: '#4285f4', d: "M12.48 10.92v3.28h7.84c-.24 1.84-.853 3.187-1.787 4.133-1.147 1.147-2.933 2.4-6.053 2.4-4.827 0-8.6-3.893-8.6-8.72s3.773-8.72 8.6-8.72c2.6 0 4.507 1.027 5.907 2.347l2.307-2.307C18.747 1.44 16.133 0 12.48 0 5.867 0 .307 5.387.307 12s5.56 12 12.173 12c3.573 0 6.267-1.173 8.373-3.36 2.16-2.16 2.84-5.213 2.84-7.667 0-.76-.053-1.467-.173-2.053H12.48z" },
    gemini: { name: 'Google Gemini', color: '#4285f4', d: "M11.04 19.32Q12 21.51 12 24q0-2.49.93-4.68.96-2.19 2.58-3.81t3.81-2.55Q21.51 12 24 12q-2.49 0-4.68-.93a12.3 12.3 0 0 1-3.81-2.58 12.3 12.3 0 0 1-2.58-3.81Q12 2.49 12 0q0 2.49-.96 4.68-.93 2.19-2.55 3.81a12.3 12.3 0 0 1-3.81 2.58Q2.49 12 0 12q2.49 0 4.68.96 2.19.93 3.81 2.55t2.55 3.81" },
    meta: { name: 'Meta', color: '#0081FB', d: "M6.915 4.03c-1.968 0-3.683 1.28-4.871 3.113C.704 9.208 0 11.883 0 14.449c0 .706.07 1.369.21 1.973a6.624 6.624 0 0 0 .265.86 5.297 5.297 0 0 0 .371.761c.696 1.159 1.818 1.927 3.593 1.927 1.497 0 2.633-.671 3.965-2.444.76-1.012 1.144-1.626 2.663-4.32l.756-1.339.186-.325c.061.1.121.196.183.3l2.152 3.595c.724 1.21 1.665 2.556 2.47 3.314 1.046.987 1.992 1.22 3.06 1.22 1.075 0 1.876-.355 2.455-.843a3.743 3.743 0 0 0 .81-.973c.542-.939.861-2.127.861-3.745 0-2.72-.681-5.357-2.084-7.45-1.282-1.912-2.957-2.93-4.716-2.93-1.047 0-2.088.467-3.053 1.308-.652.57-1.257 1.29-1.82 2.05-.69-.875-1.335-1.547-1.958-2.056-1.182-.966-2.315-1.303-3.454-1.303zm10.16 2.053c1.147 0 2.188.758 2.992 1.999 1.132 1.748 1.647 4.195 1.647 6.4 0 1.548-.368 2.9-1.839 2.9-.58 0-1.027-.23-1.664-1.004-.496-.601-1.343-1.878-2.832-4.358l-.617-1.028a44.908 44.908 0 0 0-1.255-1.98c.07-.109.141-.224.211-.327 1.12-1.667 2.118-2.602 3.358-2.602zm-10.201.553c1.265 0 2.058.791 2.675 1.446.307.327.737.871 1.234 1.579l-1.02 1.566c-.757 1.163-1.882 3.017-2.837 4.338-1.191 1.649-1.81 1.817-2.486 1.817-.524 0-1.038-.237-1.383-.794-.263-.426-.464-1.13-.464-2.046 0-2.221.63-4.535 1.66-6.088.454-.687.964-1.226 1.533-1.533a2.264 2.264 0 0 1 1.088-.285z" },
    moonshot: { name: 'Moonshot AI', color: null, d: "m1.053 16.91 9.538 2.55a21 20.981 0 0 0 .06 2.031l5.956 1.592a12 11.99 0 0 1-15.554-6.172m-1.02-5.79 11.352 3.035a21 20.981 0 0 0-.469 2.01l10.817 2.89a12 11.99 0 0 1-1.845 2.004L.658 15.918a12 11.99 0 0 1-.625-4.796m1.593-5.146L13.573 9.17a21 20.981 0 0 0-1.01 1.874l11.297 3.02a21 20.981 0 0 1-.67 2.362l-11.55-3.087L.125 10.26a12 11.99 0 0 1 1.499-4.285ZM6.067 1.58l11.285 3.016a21 20.981 0 0 0-1.688 1.719l7.824 2.091a21 20.981 0 0 1 .513 2.664L2.107 5.218a12 11.99 0 0 1 3.96-3.638M21.68 4.866 7.222 1.003A12 11.99 0 0 1 21.68 4.866" },
    deepseek: { name: 'DeepSeek', color: '#4D6BFE', evenodd: true, d: "M23.748 4.482c-.254-.124-.364.113-.512.234-.051.039-.094.09-.137.136-.372.397-.806.657-1.373.626-.829-.046-1.537.214-2.163.848-.133-.782-.575-1.248-1.247-1.548-.352-.156-.708-.311-.955-.65-.172-.241-.219-.51-.305-.774-.055-.16-.11-.323-.293-.35-.2-.031-.278.136-.356.276-.313.572-.434 1.202-.422 1.84.027 1.436.633 2.58 1.838 3.393.137.093.172.187.129.323-.082.28-.18.552-.266.833-.055.179-.137.217-.329.14a5.526 5.526 0 01-1.736-1.18c-.857-.828-1.631-1.742-2.597-2.458a11.365 11.365 0 00-.689-.471c-.985-.957.13-1.743.388-1.836.27-.098.093-.432-.779-.428-.872.004-1.67.295-2.687.684a3.055 3.055 0 01-.465.137 9.597 9.597 0 00-2.883-.102c-1.885.21-3.39 1.102-4.497 2.623C.082 8.606-.231 10.684.152 12.85c.403 2.284 1.569 4.175 3.36 5.653 1.858 1.533 3.997 2.284 6.438 2.14 1.482-.085 3.133-.284 4.994-1.86.47.234.962.327 1.78.397.63.059 1.236-.03 1.705-.128.735-.156.684-.837.419-.961-2.155-1.004-1.682-.595-2.113-.926 1.096-1.296 2.746-2.642 3.392-7.003.05-.347.007-.565 0-.845-.004-.17.035-.237.23-.256a4.173 4.173 0 001.545-.475c1.396-.763 1.96-2.015 2.093-3.517.02-.23-.004-.467-.247-.588zM11.581 18c-2.089-1.642-3.102-2.183-3.52-2.16-.392.024-.321.471-.235.763.09.288.207.486.371.739.114.167.192.416-.113.603-.673.416-1.842-.14-1.897-.167-1.361-.802-2.5-1.86-3.301-3.307-.774-1.393-1.224-2.887-1.298-4.482-.02-.386.093-.522.477-.592a4.696 4.696 0 011.529-.039c2.132.312 3.946 1.265 5.468 2.774.868.86 1.525 1.887 2.202 2.891.72 1.066 1.494 2.082 2.48 2.914.348.292.625.514.891.677-.802.09-2.14.11-3.054-.614zm1-6.44a.306.306 0 01.415-.287.302.302 0 01.2.288.306.306 0 01-.31.307.303.303 0 01-.304-.308zm3.11 1.596c-.2.081-.399.151-.59.16a1.245 1.245 0 01-.798-.254c-.274-.23-.47-.358-.552-.758a1.73 1.73 0 01.016-.588c.07-.327-.008-.537-.239-.727-.187-.156-.426-.199-.688-.199a.559.559 0 01-.254-.078c-.11-.054-.2-.19-.114-.358.028-.054.16-.186.192-.21.356-.202.767-.136 1.146.016.352.144.618.408 1.001.782.391.451.462.576.685.914.176.265.336.537.445.848.067.195-.019.354-.25.452z" },
    xai: { name: 'xAI', color: null, evenodd: true, d: "M9.27 15.29l7.978-5.897c.391-.29.95-.177 1.137.272.98 2.369.542 5.215-1.41 7.169-1.951 1.954-4.667 2.382-7.149 1.406l-2.711 1.257c3.889 2.661 8.611 2.003 11.562-.953 2.341-2.344 3.066-5.539 2.388-8.42l.006.007c-.983-4.232.242-5.924 2.75-9.383.06-.082.12-.164.179-.248l-3.301 3.305v-.01L9.267 15.292M7.623 16.723c-2.792-2.67-2.31-6.801.071-9.184 1.761-1.763 4.647-2.483 7.166-1.425l2.705-1.25a7.808 7.808 0 00-1.829-1A8.975 8.975 0 005.984 5.83c-2.533 2.536-3.33 6.436-1.962 9.764 1.022 2.487-.653 4.246-2.34 6.022-.599.63-1.199 1.259-1.682 1.925l7.62-6.815" },
    qwen: { name: 'Qwen', color: '#615CED', evenodd: true, d: "M19.713 2.825h-5.907c0-.251-.066-.503-.196-.728L12.819.728A1.46 1.46 0 0 0 11.559 0h-1.58c-.52 0-1 .275-1.26.728l-2.42 4.19a1.45 1.45 0 0 0 0 1.453l.791 1.37c.26.448.74.727 1.26.727h11.36c.52 0 1-.275 1.26-.728l.79-1.37a1.45 1.45 0 0 0 0-1.451l-.79-1.37a1.46 1.46 0 0 0-1.26-.728zM.195 9.905l2.951 5.115a1.46 1.46 0 0 0-.531.531l-.791 1.37a1.45 1.45 0 0 0 0 1.452l.79 1.37c.26.448.74.727 1.26.727h4.84c.52 0 1-.275 1.26-.728l.79-1.37a1.45 1.45 0 0 0 0-1.451L5.086 7.083a1.46 1.46 0 0 0-1.26-.728h-1.58c-.52 0-1 .276-1.26.728l-.79 1.37a1.45 1.45 0 0 0 0 1.452m15.888 13.367 2.951-5.115c.217.125.469.196.728.196h1.582c.52 0 1-.275 1.26-.728l.79-1.37a1.45 1.45 0 0 0 0-1.451l-2.42-4.191a1.46 1.46 0 0 0-1.259-.728h-1.582c-.52 0-1 .276-1.259.728l-5.678 9.838a1.45 1.45 0 0 0 0 1.452l.79 1.37c.26.448.74.727 1.26.727h1.582c.52 0 1-.275 1.26-.728z" },
  };
  var ALIASES = { claude: 'anthropic', 'openai-codex': 'openai', codex: 'openai', chatgpt: 'openai',
                  'google-gemini': 'gemini', agy: 'google', antigravity: 'google',
                  muse: 'meta', 'meta-ai': 'meta', metaai: 'meta',
                  kimi: 'moonshot', moonshotai: 'moonshot', grok: 'xai',
                  'qwen-code': 'qwen', qwen4: 'qwen', tongyi: 'qwen', 'alibaba-qwen': 'qwen' };
  var NAMES = { mistral: 'Mistral', lyra: 'Lyra', mcp: 'Remote MCP', other: 'Other' };
  // Fallback for providers without a mark: a neutral hexagon with a core.
  var FALLBACK = 'M12 2.5l8.25 4.75v9.5L12 21.5l-8.25-4.75v-9.5L12 2.5zm0 6.25a3.25 3.25 0 100 6.5 3.25 3.25 0 000-6.5z';

  function key(name) {
    var k = String(name || '').trim().toLowerCase();
    if (Object.hasOwn(MARKS, k)) return k;
    return Object.hasOwn(ALIASES, k) ? ALIASES[k] : k || 'other';
  }

  function providerName(name) {
    var k = key(name);
    if (Object.hasOwn(MARKS, k)) return MARKS[k].name;
    if (Object.hasOwn(NAMES, k)) return NAMES[k];
    var s = String(name || 'Other');
    return s.charAt(0).toUpperCase() + s.slice(1);
  }

  function svg(doc, viewBox, size) {
    var el = doc.createElementNS(SVG_NS, 'svg');
    el.setAttribute('viewBox', viewBox);
    el.setAttribute('width', String(size));
    el.setAttribute('height', String(size));
    el.setAttribute('focusable', 'false');
    return el;
  }

  function path(doc, d, attrs) {
    var p = doc.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', d);
    for (var k in attrs) if (Object.prototype.hasOwnProperty.call(attrs, k)) p.setAttribute(k, attrs[k]);
    return p;
  }

  function label(el, title) {
    if (title) {
      el.setAttribute('role', 'img');
      el.setAttribute('aria-label', title);
    } else {
      el.setAttribute('aria-hidden', 'true');
    }
    return el;
  }

  function provider(name, size, options) {
    var o = options || {};
    var doc = o.document || root.document;
    var k = key(name);
    var mark = Object.hasOwn(MARKS, k) && MARKS[k];
    var wrap = doc.createElement('span');
    wrap.className = 'prov prov-' + (mark ? k : 'other');
    var el = svg(doc, '0 0 24 24', size || 16);
    var attrs = { fill: 'currentColor' };
    if (mark && mark.evenodd) attrs['fill-rule'] = 'evenodd';
    el.appendChild(path(doc, mark ? mark.d : FALLBACK, mark ? attrs : { fill: 'currentColor', 'fill-rule': 'evenodd' }));
    el.setAttribute('aria-hidden', 'true');
    wrap.appendChild(el);
    if (mark && mark.color) wrap.style.color = mark.color;
    label(wrap, o.title === undefined ? providerName(name) : o.title);
    return wrap;
  }

  function setAttrs(el, attrs) {
    for (var k in attrs) if (Object.prototype.hasOwnProperty.call(attrs, k)) el.setAttribute(k, attrs[k]);
    return el;
  }

  function grad(doc, id, coords, stops) {
    var lg = setAttrs(doc.createElementNS(SVG_NS, 'linearGradient'), Object.assign({ id: id }, coords));
    stops.forEach(function (s) {
      lg.appendChild(setAttrs(doc.createElementNS(SVG_NS, 'stop'), { offset: s[0], 'stop-color': s[1] }));
    });
    return lg;
  }

  function rect(doc, attrs) {
    return setAttrs(doc.createElementNS(SVG_NS, 'rect'), attrs);
  }

  // The Fu hexagram (five split yin lines with ~40% yellow left and graphite right segments, above one solid yellow yang line).
  function logo(size, options) {
    var o = options || {};
    var doc = o.document || root.document;
    var el = svg(doc, '0 0 32 32', size || 28);
    el.setAttribute('class', 'lyra-logo');
    var prefix = 'lyra-fu-' + (++logoSeq) + '-';
    var bgId = prefix + 'bg', auId = prefix + 'au', grId = prefix + 'gr';
    var defs = doc.createElementNS(SVG_NS, 'defs');
    defs.appendChild(grad(doc, bgId, { x1: '0', y1: '0', x2: '1', y2: '1' }, [['0%', '#262120'], ['100%', '#141213']]));
    defs.appendChild(grad(doc, auId, { x1: '0', y1: '0', x2: '0', y2: '1' }, [['0%', GOLD], ['55%', '#f4a507'], ['100%', '#de8d04']]));
    defs.appendChild(grad(doc, grId, { x1: '0', y1: '0', x2: '0', y2: '1' }, [['0%', '#8a8480'], ['55%', '#706a66'], ['100%', '#5b5653']]));
    el.appendChild(defs);
    el.appendChild(rect(doc, {
      'class': 'lyra-tile', x: '.5', y: '.5', width: '31', height: '31', rx: '7.5',
      fill: 'url(#' + bgId + ')', stroke: 'rgba(250, 204, 21, .28)', 'stroke-width': '1',
    }));
    ['4.4', '8.4', '12.4', '16.4', '20.4'].forEach(function (y) {
      el.appendChild(rect(doc, {
        'class': 'lyra-yao lyra-yao-gold', x: '4', y: y, width: '9.4', height: '2.4', rx: '0.55',
        fill: 'url(#' + auId + ')',
      }));
      el.appendChild(rect(doc, {
        'class': 'lyra-yao lyra-yao-grey', x: '15.6', y: y, width: '12.4', height: '2.4', rx: '0.55',
        fill: 'url(#' + grId + ')',
      }));
    });
    el.appendChild(rect(doc, {
      'class': 'lyra-yao lyra-yao-gold lyra-yao-yang', x: '4', y: '24.4', width: '24', height: '2.8', rx: '0.6',
      fill: 'url(#' + auId + ')',
    }));
    return label(el, o.title === undefined ? null : o.title);
  }

  function systemTheme() {
    try { return root.matchMedia && root.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'; }
    catch (_e) { return 'light'; }
  }

  var THEME_COLORS = { light: '#eef0f3', dark: '#18191c' };   // the topbar color of each theme

  function applyTheme(theme) {
    var doc = root.document;
    var html = doc && doc.documentElement;
    var t = theme === 'dark' || theme === 'light' ? theme : null;
    if (html) {
      if (t) html.setAttribute('data-theme', t); else html.removeAttribute('data-theme');
      // Browser chrome follows the board: a pinned theme colors both meta tags, none restores the defaults.
      var metas = doc.querySelectorAll('meta[name="theme-color"]');
      for (var i = 0; i < metas.length; i++) {
        var media = metas[i].getAttribute('media') || '';
        var natural = media.indexOf('dark') !== -1 ? 'dark' : 'light';
        metas[i].setAttribute('content', THEME_COLORS[t || natural]);
      }
    }
    return t || systemTheme();
  }

  function storedView() {
    try {
      var raw = root.localStorage && root.localStorage.getItem(VIEW_KEY);
      var v = raw ? JSON.parse(raw) : null;
      return v && typeof v === 'object' ? v : null;
    } catch (_e) { return null; }
  }

  function storedTheme(v) {
    if (v === undefined) v = storedView();
    return v && (v.theme === 'dark' || v.theme === 'light') ? v.theme : null;
  }

  // Task #340: the boot shell gets the stored pane widths and sidebar state before first paint, clamped
  // like app.js sidebarMax()/convMax() (42vw, a 240px list and a 460px thread at 1200px+) so nothing jumps.
  function clampN(n, lo, hi) { n = Number(n); return isFinite(n) ? Math.min(hi, Math.max(lo, Math.round(n))) : lo; }
  var GUEST_CONV_KEY = 'lyra.guest.convW';   // the signed-in guest's list width only (app.js); never the owner's view
  function applyStoredLayout(v, path) {
    var html = root.document.documentElement, rem = 15, w = html.clientWidth || root.innerWidth || 0;
    if (path === '/guest') {
      var g = null;
      try { g = root.localStorage && root.localStorage.getItem(GUEST_CONV_KEY); } catch (_e) { g = null; }
      v = g == null ? null : { convListWidth: g };
    }
    var collapsed = path === '/guest' || !!(v && v.sidebarCollapsed === true), tab = v && v.activeTab;
    var sw = v && v.sidebarWidth != null ? clampN(v.sidebarWidth, 280, 560) : 360;
    var cw = v && v.convListWidth != null ? clampN(v.convListWidth, 240, 440) : 290;
    if (w >= 960) {
      var max = Math.min(560, Math.floor((root.innerWidth || w) * 0.42));          // rem: app.css :root is 15px
      if (w >= 1200 && (!tab || tab === 'chats' || tab === 'projects')) max = Math.min(max, Math.floor(w - 3.2 * rem - 700));
      sw = Math.min(sw, Math.max(280, max));
      var list = w - 2.4 * rem - (collapsed ? 0 : sw + 0.8 * rem) - 460;
      if (w >= 1200) cw = Math.min(cw, Math.max(240, Math.min(440, Math.floor(list))));
    }
    html.style.setProperty('--sidebar-w', sw + 'px');
    html.style.setProperty('--conv-w', cw + 'px');
    if (collapsed) html.setAttribute('data-boot-sidebar', 'collapsed');
  }

  // Task #340: sign-in, sign-out and identity changes bump this epoch (localStorage + BroadcastChannel). A
  // preload started under an older epoch is aborted and never rendered: another tab may have switched accounts.
  var AUTH_KEY = 'lyra.auth.epoch', authBC = null, authLocal = 0;
  function authEpoch() {
    var stored = '';
    try { stored = (root.localStorage && root.localStorage.getItem(AUTH_KEY)) || ''; } catch (_e) { /* private mode */ }
    return stored + '/' + authLocal;
  }
  function authChanged() {
    authLocal++;
    var pre = root.__lyraBootPreload;
    if (pre && !pre.stale) { pre.stale = true; try { pre.controller.abort(); } catch (_e) { /* already settled */ } }
  }
  function bumpAuth() {
    try {
      root.localStorage.setItem(AUTH_KEY, Date.now().toString(36) + Math.random().toString(36).slice(2, 6));
      root.localStorage.removeItem(GUEST_CONV_KEY);
    } catch (_e) { /* BC still carries it */ }
    try { if (authBC) authBC.postMessage(1); } catch (_e) { /* closed */ }
    authChanged();
  }
  // Browser pages only: under Node a BroadcastChannel would keep the process alive. A null key is localStorage.clear().
  if (root.document && root.addEventListener) {
    root.addEventListener('storage', function (e) { if (e.key === AUTH_KEY || e.key === null) authChanged(); });
  }
  try { if (root.document && root.BroadcastChannel) { authBC = new root.BroadcastChannel('lyra-auth'); authBC.onmessage = authChanged; } } catch (_e) { authBC = null; }

  // Task #340: start the board's first read while app.js downloads. app.js takes it over (same path) or aborts it.
  function bootPreload(v, path) {
    if (!root.fetch || !root.AbortController || !root.performance) return;
    var q = '', conv = path !== '/guest' && v && v.selectedConvId != null ? v.selectedConvId : null, ids = [];
    if (conv != null) q = '&conv_id=' + encodeURIComponent(conv) + '&compact_runs=1';
    if (path !== '/guest') {
      try {
        var tabs = JSON.parse(root.localStorage.getItem('lyra.ui.v2.chatTabs') || '[]'), seen = {}, n = 0;
        for (var i = 0; Array.isArray(tabs) && i < tabs.length && n < 8; i++) {
          var t = tabs[i], id = t ? Number(t.id) : 0, k = t && t.type + ':' + id;
          if (!t || typeof t.type !== 'string' || !(id > 0) || seen[k]) continue;
          seen[k] = 1; n++;
          if (t.type === 'conv' && (conv == null || id !== Number(conv))) ids.push(id);
        }
      } catch (_e) { ids = []; }
    }
    if (ids.length) q += '&tab_ids=' + encodeURIComponent(ids.join(','));
    var ctl = new AbortController(), pre = { path: '/api/v1/bootstrap?compact=1' + q, startedAt: root.performance.now(), controller: ctl,
      authEpoch: authEpoch(), stale: false };
    pre.promise = root.fetch(pre.path, { method: 'GET', credentials: 'same-origin', headers: {}, signal: ctl.signal }).then(function (res) {
      pre.build = res.headers.get('X-Lyra-Build');
      return res.json().catch(function (e) { if (e && e.name === 'AbortError') throw e; return {}; }).then(function (data) {
        return { status: res.status, ok: res.ok, build: pre.build, data: data };
      });
    });
    pre.promise.catch(function () {});     // app.js reads the outcome; this only keeps an unread failure quiet
    root.__lyraBootPreload = pre;
  }

  root.LyraBrand = {
    version: '1.0.0',
    GOLD: GOLD,
    PROVIDERS: Object.keys(MARKS),
    key: key,
    logo: logo,
    provider: provider,
    providerName: providerName,
    applyTheme: applyTheme,
    THEME_COLORS: THEME_COLORS,
    systemTheme: systemTheme,
    storedTheme: storedTheme,
    authEpoch: authEpoch,
    bumpAuth: bumpAuth,
  };

  if (root.document && root.document.documentElement) {
    var bootView = storedView(), bootPath = root.location && root.location.pathname;
    applyTheme(storedTheme(bootView));
    if (bootPath === '/' || bootPath === '/guest' || bootPath === '/index.html') {
      applyStoredLayout(bootView, bootPath);
      // A post-sign-in reload boots fresh in app.js (fromSignin), so a preload would only be thrown away.
      var hs = root.history && root.history.state;
      if (!(hs && hs.lyraSigninReload === true)) bootPreload(bootView, bootPath);
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);

// Lyra avatar.js: deterministic, contrast-checked agent avatars (zero dependencies).
//
//   LyraAvatar.spec(principal)                -> { bg, fg, text, custom }
//   LyraAvatar.el(principal, size, options)   -> <span class="avatar avatar-md"> (DOM); options.shape
//                                                'square' draws a rounded square (projects, Task #24)
//   LyraAvatar.roleLabel('consul')            -> 'Consul' ('Senator' for 'senator', '' for anything else)
//   LyraAvatar.contrast('#ffffff', '#3730a3') -> WCAG contrast ratio
// principal.avatar follows the server (schema v4): a preset string (an icon token such as
// "star", a short emoji, or initials) or an object { icon, color } where color is a hex value
// or a palette name. The older { bg, fg } form is also accepted. Colours are validated and
// applied through the CSSOM, never as markup. Schema v5 adds { image: "/static/avatars/<file>" } (and
// Stage 5C uploads, "/api/v1/avatars/<hash>.<ext>"):
// the picture is cropped to the circle and falls back to the icon or initials if it fails to load.
// Anything with a name and a stable key renders the same way: a project passes { id: 'project-<id>',
// display_name: <name>, avatar } with shape 'square' and gets its initials and a stable colour.
// Task #27: principal.role ('consul' or 'senator'; options.role overrides it) adds the role mark, a small
// coin on the top-left corner (the presence dot keeps the bottom-right), and puts the role in the
// avatar's accessible name: "Consul" beside a visible name, or "<options.label>, Consul".
(function (root) {
  'use strict';

  // Ten hues that each keep at least 4.5:1 contrast with white text.
  var PALETTE = [
    { name: 'indigo', bg: '#3f37c9' },
    { name: 'teal', bg: '#0f6e66' },
    { name: 'crimson', bg: '#b4233c' },
    { name: 'emerald', bg: '#08704f' },
    { name: 'cobalt', bg: '#1d4fd8' },
    { name: 'plum', bg: '#7b2cbf' },
    { name: 'umber', bg: '#8a4b08' },
    { name: 'slate', bg: '#475569' },
    { name: 'rose', bg: '#be185d' },
    { name: 'petrol', bg: '#0b6584' },
  ];
  var ICONS = { spark: '✦', star: '★', moon: '☾', sun: '☀', bolt: 'ϟ',
                gem: '◆', orbit: '◎', leaf: '❦', wave: '∿', key: '⚷' };
  var SIZES = { '2xs': 'avatar-2xs', xs: 'avatar-xs', sm: 'avatar-sm', md: 'avatar-md', lg: 'avatar-lg' };
  // Task #27: the roles with a mark, each glyph drawn in a 12 x 12 box: a crown for the Consul, a portico
  // (the Senate's columns) for a Senator. Colours live in avatar.css.
  var ROLES = {
    owner: { label: 'Owner', glyph: 'key' },
    guest: { label: 'Guest', glyph: 'ticket' },
    consul: { label: 'Consul', glyph: 'crown' },
    senator: { label: 'Senator', glyph: 'portico' },
  };
  var BADGE_PATHS = {
    key: 'M4 1a3 3 0 0 0-.7 5.92L6 9.6V11h2V9.6h1.6V8h1.3V6.7L7 3.1A3 3 0 0 0 4 1Zm0 1.5a1 1 0 1 1 0 2 1 1 0 0 1 0-2Z',
    ticket: 'M1 2.4h10v2.2a1.5 1.5 0 0 0 0 3v2H1v-2a1.5 1.5 0 0 0 0-3Zm6 1v1.2h1V3.4Zm0 2v1.2h1V5.4Zm0 2v1.2h1V7.4Z',
    crown: 'M1.2 3.4 4 5.9 6 2.1l2 3.8 2.8-2.5-.8 6.5H2z',
    portico: 'M6 1.3 11 4.3H1zM2.2 5.2h1.7v3.5H2.2zm2.95 0h1.7v3.5h-1.7zm2.95 0h1.7v3.5H8.1zM1.3 9.4h9.4v1.5H1.3z',
    star: 'M6 .7 7.6 4l3.6.5-2.6 2.6.6 3.6L6 9l-3.2 1.7.6-3.6L.8 4.5 4.4 4z',
    shield: 'M6 .8 10.5 2.4v3.1c0 2.8-2.1 4.7-4.5 5.8-2.4-1.1-4.5-3-4.5-5.8V2.4z',
  };
  var roleBadges = {};
  var SVG_NS = 'http://www.w3.org/2000/svg';
  var HEX_RE = /^#[0-9a-fA-F]{6}$/;
  // The same rule as the server (registry.AVATAR_IMAGE_RE): shipped pictures under /static/avatars/ and
  // Stage 5C uploads under /api/v1/avatars/<content hash>.<ext>, whose name changes with the picture,
  // so a new upload is a new URL and never a stale cached image.
  var IMAGE_RE = /^\/(?:static|api\/v1)\/avatars\/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}$/;

  function imagePath(v) {
    return typeof v === 'string' && IMAGE_RE.test(v) && v.indexOf('..') === -1 ? v : null;
  }

  function resolvedImageSrc(v) {
    if (typeof v !== 'string') return null;
    if (imagePath(v)) return v;
    return /^blob:[^\s"'<>]+$/i.test(v) ? v : null;
  }
  var NAMED = { red: '#b4233c', orange: '#a23d05', amber: '#8a4b08', yellow: '#ffd60a', gold: '#c98a12',
                green: '#08704f', blue: '#1d4fd8', navy: '#1e2f6b', purple: '#7b2cbf', pink: '#be185d',
                gray: '#475569', grey: '#475569', black: '#0f1626', white: '#ffffff' };
  var INK = '#0f1626';

  function fnv1a(str) {
    var h = 0x811c9dc5;
    for (var i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 0x01000193) >>> 0;
    }
    return h >>> 0;
  }

  function channel(c) {
    var v = c / 255;
    return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  }

  function luminance(hex) {
    var n = parseInt(hex.slice(1), 16);
    return 0.2126 * channel((n >> 16) & 255) + 0.7152 * channel((n >> 8) & 255) + 0.0722 * channel(n & 255);
  }

  function contrast(a, b) {
    var la = luminance(a);
    var lb = luminance(b);
    var hi = Math.max(la, lb);
    var lo = Math.min(la, lb);
    return (hi + 0.05) / (lo + 0.05);
  }

  // One letter per word, at most two; the first code point keeps CJK and emoji intact.
  function initials(name, handle) {
    var src = String(name || '').trim() || String(handle || '').replace(/^@/, '').trim();
    if (!src) return '?';
    var words = src.split(/[\s._-]+/).filter(function (w) { return /[\p{L}\p{N}]/u.test(w); });
    if (!words.length) return Array.from(src)[0].toUpperCase();
    var first = Array.from(words[0]).find(function (ch) { return /[\p{L}\p{N}]/u.test(ch); }) || '';
    if (words.length === 1) return first.toUpperCase();
    var last = Array.from(words[words.length - 1]).find(function (ch) { return /[\p{L}\p{N}]/u.test(ch); }) || '';
    return (first + last).toUpperCase();
  }

  function pick(principal) {
    var key = String((principal && (principal.handle || principal.id)) || '?');
    return PALETTE[fnv1a(key) % PALETTE.length];
  }

  // '#abc', '#abcd', '#aabbcc', '#aabbccdd' or a palette / basic colour name -> '#aabbcc'.
  function color(value) {
    var v = String(value || '').trim().toLowerCase();
    if (/^#[0-9a-f]{3,4}$/.test(v)) return '#' + v[1] + v[1] + v[2] + v[2] + v[3] + v[3];
    if (/^#[0-9a-f]{6}([0-9a-f]{2})?$/.test(v)) return v.slice(0, 7);
    for (var i = 0; i < PALETTE.length; i++) if (PALETTE[i].name === v) return PALETTE[i].bg;
    return Object.prototype.hasOwnProperty.call(NAMED, v) ? NAMED[v] : null;
  }

  function glyph(icon) {
    var t = String(icon || '').trim();
    if (!t || t === 'initials') return null;
    if (Object.prototype.hasOwnProperty.call(ICONS, t.toLowerCase())) return ICONS[t.toLowerCase()];
    var chars = Array.from(t);
    if (chars.length <= 2 && !/[<>=$]/.test(t)) return /^[a-z]+$/i.test(t) ? t.toUpperCase() : t;
    if (/\p{Extended_Pictographic}/u.test(t) && t.length <= 16) return t;   // emoji with joiners
    return null;
  }

  function roleKey(principal, options) {
    var o = options || {};
    if (Object.prototype.hasOwnProperty.call(o, 'role')) {
      return typeof o.role === 'string' && Object.prototype.hasOwnProperty.call(ROLES, o.role) ? o.role : null;
    }
    if (principal && (principal.kind === 'owner' || principal.kind === 'guest')) return principal.kind;
    var r = o.consul ? 'consul' : principal && principal.role;      // the older { consul: true } still works
    return typeof r === 'string' && Object.prototype.hasOwnProperty.call(ROLES, r) ? r : null;
  }

  function roleLabel(role) {
    return typeof role === 'string' && Object.prototype.hasOwnProperty.call(ROLES, role) ? ROLES[role].label : '';
  }

  // The coin: decorative inside the avatar (the avatar's own name carries the role), with a tooltip.
  function paintBadge(mark, role, badge) {
    var cfg = badge || {};
    var glyph = Object.prototype.hasOwnProperty.call(BADGE_PATHS, cfg.glyph) ? cfg.glyph : ROLES[role].glyph;
    mark.querySelector('path').setAttribute('d', BADGE_PATHS[glyph]);
    var bronze = mark.classList.contains('is-bronze');
    ['face', 'ink', 'rim'].forEach(function (key) {
      var prop = '--role-' + key;
      if (!bronze && typeof cfg[key] === 'string' && HEX_RE.test(cfg[key])) mark.style.setProperty(prop, cfg[key]);
      else mark.style.removeProperty(prop);
    });
  }

  function setRoleBadges(badges, doc) {
    badges = badges || {};
    if (JSON.stringify(badges) === JSON.stringify(roleBadges)) return;
    roleBadges = badges;
    (doc || root.document).querySelectorAll('[data-role-badge]').forEach(function (mark) {
      var role = mark.getAttribute('data-role-badge');
      paintBadge(mark, role, roleBadges[role]);
    });
  }

  function roleMark(doc, role, preview, bronze) {
    var mark = doc.createElement('span');
    mark.className = 'avatar-role is-' + role + (bronze ? ' is-bronze' : '');
    mark.dataset.tip = ROLES[role].label + (bronze ? ' · reads only its own chats' : '');
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 12 12');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var path = doc.createElementNS(SVG_NS, 'path');
    path.setAttribute('fill', 'currentColor');
    svg.appendChild(path);
    mark.appendChild(svg);
    if (!preview) mark.setAttribute('data-role-badge', role);
    paintBadge(mark, role, preview || roleBadges[role]);
    return mark;
  }

  function spec(principal) {
    var p = principal || {};
    var base = pick(p);
    var bg = base.bg;
    var fg = '#ffffff';
    var custom = false;
    var a = p.avatar;
    if (typeof a === 'string') a = { icon: a };
    if (!a || typeof a !== 'object') a = null;
    var c = a ? color(a.color || a.bg) : null;
    if (c) {
      bg = c;
      custom = true;
      if (HEX_RE.test(a.fg || '') && contrast(a.fg, bg) >= 4.5) fg = a.fg.toLowerCase();
      else fg = contrast('#ffffff', bg) >= contrast(INK, bg) ? '#ffffff' : INK;
    }
    var text = initials(p.display_name, p.handle);
    var g = a ? glyph(a.icon) : null;
    if (g) { text = g; custom = true; }
    return { bg: bg, fg: fg, text: text, custom: custom, hue: c ? null : base.name,
             image: a ? imagePath(a.image) : null };
  }

  function isRetired(principal, options) {
    var o = options || {};
    if (Object.prototype.hasOwnProperty.call(o, 'retired')) return !!o.retired;
    return !!(principal && principal.status === 'revoked');
  }

  function el(principal, size, options) {
    var o = options || {};
    var doc = o.document || root.document;
    var s = spec(principal);
    var retired = isRetired(principal, o);
    var n = doc.createElement('span');
    n.className = 'avatar ' + (SIZES[size] || SIZES.md);
    if (o.shape === 'square') n.classList.add('is-square');
    if (o.inline) n.classList.add('is-inline');
    if (retired) {
      n.classList.add('is-retired');
      n.setAttribute('data-retired', 'true');
    }
    var role = roleKey(principal, o);
    var paint = function () { n.style.backgroundColor = s.bg; n.style.color = s.fg; };
    var label = doc.createElement('span');
    label.className = 'avatar-text';
    if (o.inline) label.setAttribute('data-glyph', s.text);
    else label.textContent = s.text;
    n.appendChild(label);
    var attachImage = function (src) {
      var safeSrc = resolvedImageSrc(src);
      if (!safeSrc) return;
      var img = doc.createElement('img');
      img.className = 'avatar-img';
      img.alt = '';
      img.decoding = 'async';
      img.draggable = false;
      img.addEventListener('error', function () {      // missing or blocked file: icon or initials
        var host = img.parentNode;                    // the wrapper it now sits in (a reconciler may have moved it)
        if (host) host.removeChild(img);
        n.classList.remove('has-image');
        if (host && host !== n && host.classList) host.classList.remove('has-image');
        paint();
      });
      img.src = safeSrc;
      n.classList.add('has-image');
      n.insertBefore(img, label.nextSibling);
    };
    if (s.image) {
      if (typeof o.resolveImage === 'function') {
        paint();
        try {
          var resolved = o.resolveImage(s.image);
          if (typeof resolved === 'string') {
            attachImage(resolved);
          } else if (resolved && typeof resolved.then === 'function') {
            resolved.then(function (url) { if (n.isConnected) attachImage(url); }, function () {});
          }
        } catch (_e) {}
      } else {
        attachImage(s.image);
      }
    } else {
      paint();
    }
    // Retired agents never render a live presence dot.
    // 'detached': checking in, but no consumer takes its messages (a hollow amber ring, never green).
    if (!retired && ['on', 'off', 'detached', 'on-demand'].includes(o.status)) {
      var dot = doc.createElement('span');
      dot.className = 'avatar-status is-' + o.status;
      n.appendChild(dot);
    }
    if (role) {
      n.setAttribute('data-role', role);
      n.appendChild(roleMark(doc, role, o.badgePreview, !!o.bronze && (role === 'senator' || role === 'consul')));
    }
    var who = String((principal && (principal.display_name || principal.handle)) || '').trim();
    if (retired) n.dataset.tip = o.title || (who ? who + ' (Retired)' : 'Retired');
    else if (o.title) n.dataset.tip = o.title;
    var name = (o.inline && !o.label) ? '' : (role ? (o.label ? o.label + ', ' : '') + ROLES[role].label : o.label);
    if (retired) name = name ? name + ', Retired' : (who ? who + ', Retired' : 'Retired');
    if (name) {
      n.setAttribute('role', 'img');
      n.setAttribute('aria-label', name);
    } else {
      n.setAttribute('aria-hidden', 'true');
    }
    return n;
  }

  // Overlapping pair for agent-to-agent threads.
  function stack(principals, size, options) {
    var o = options || {};
    var doc = o.document || root.document;
    var wrap = doc.createElement('span');
    wrap.className = 'avatar-stack';
    var shown = (principals || []).slice(0, 2);
    var roles = [];
    shown.forEach(function (p) {
      var extra = typeof o.optsFor === 'function' ? o.optsFor(p) : null;
      var baseOpts = typeof o.resolveImage === 'function' ? { document: doc, resolveImage: o.resolveImage } : { document: doc };
      var face = el(p, size || 'xs', extra ? Object.assign({}, baseOpts, extra) : baseOpts);
      face.setAttribute('aria-hidden', 'true');               // named once on the stack, below
      face.removeAttribute('role');
      face.removeAttribute('aria-label');
      wrap.appendChild(face);
      var r = roleKey(p, {});
      if (r) roles.push(((p && (p.display_name || p.handle)) || '') + ', ' + ROLES[r].label);
    });
    // Task #27: the people are named beside the stack (the chat title); a role is only on the coin, so the
    // stack carries it for screen readers ("Gem, Consul"). Without a role the stack stays decorative.
    if (roles.length) {
      wrap.setAttribute('role', 'img');
      wrap.setAttribute('aria-label', roles.join('; '));
    } else {
      wrap.setAttribute('aria-hidden', 'true');
    }
    return wrap;
  }

  root.LyraAvatar = {
    version: '3.3.0',
    PALETTE: PALETTE.map(function (p) { return Object.assign({}, p); }),
    ICONS: Object.assign({}, ICONS),
    spec: spec,
    el: el,
    stack: stack,
    initials: initials,
    contrast: contrast,
    color: color,
    hash: fnv1a,
    imagePath: imagePath,
    roleLabel: roleLabel,
    setRoleBadges: setRoleBadges,
    // Task #77: a standalone role coin (the Senate count badges); it repaints with setRoleBadges like any coin.
    roleMark: function (role) { return Object.prototype.hasOwnProperty.call(ROLES, role) ? roleMark(root.document, role) : null; },
    badgeGlyphs: Object.keys(BADGE_PATHS).filter(function (key) { return key !== 'key' && key !== 'ticket'; }),
    isRetired: isRetired,
  };
})(typeof window !== 'undefined' ? window : globalThis);

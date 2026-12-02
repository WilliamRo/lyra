// Browser tests: real DOM, vendored KaTeX, <dialog>, pointer and wheel events.
(function () {
  'use strict';
  var M = window.LyraMarkdown;
  var I = window.LyraImgPop;
  var A = window.LyraAvatar;
  var L = window.LyraLifecycle;
  var S = window.LyraStore;

  function stage() {
    var el = document.getElementById('stage');
    while (el.firstChild) el.removeChild(el.firstChild);
    el.removeAttribute('style');
    return el;
  }
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function until(fn, ms) {
    var t0 = Date.now();
    return new Promise(function (resolve, reject) {
      (function poll() {
        if (fn()) return resolve();
        if (Date.now() - t0 > (ms || 3000)) return reject(new Error('timed out'));
        setTimeout(poll, 20);
      })();
    });
  }
  function allElements(root) { return Array.prototype.slice.call(root.querySelectorAll('*')); }

  // ---------------------------------------------------------------------------
  // markdown.js render stage
  // ---------------------------------------------------------------------------

  test('dom markdown: XSS payloads render as inert text', function () {
    var el = stage();
    var payload = '<img src=x onerror=alert(1)>\n<script>alert(1)</script>\n[x](javascript:alert(1)) ' +
      '==red:<svg onload=alert(1)>== [y](https://ok.example/"onmouseover="alert(1))';
    M.renderInto(el, payload);
    assert.eq(el.querySelectorAll('script, img, svg, iframe, object, embed').length, 0, 'no active elements');
    allElements(el).forEach(function (n) {
      Array.prototype.forEach.call(n.attributes, function (a) {
        assert.ok(!/^on/i.test(a.name), 'event attribute ' + a.name);
        assert.ok(!/^\s*javascript:/i.test(a.value), 'javascript URL in ' + a.name);
      });
    });
    assert.ok(el.textContent.indexOf('<script>alert(1)</script>') !== -1, 'source text visible');
    Array.prototype.forEach.call(el.querySelectorAll('a'), function (a) {
      assert.ok(/^https:\/\/[^"'<>\s]+$/.test(a.getAttribute('href')), 'anchor href ' + a.getAttribute('href'));
    });
    assert.eq(el.querySelector('.md-color-red').textContent, '<svg onload=alert(1)>');
  });

  test('dom markdown: structure, tables, code copy, links', function () {
    var el = stage();
    M.renderInto(el, '## Plan\n\n| a | n |\n| --- | ---: |\n| x | 1 |\n\n```python\nprint(1)\n```\n' +
      'See [docs](https://lyra.example/docs) and ==green:PASS==');
    assert.ok(el.querySelector('h4.md-h2'), 'level 2 heading renders as h4 in bubbles');
    var wrap = el.querySelector('.md-table-wrap');
    assert.eq(wrap.getAttribute('role'), 'region');
    assert.eq(wrap.querySelector('th').getAttribute('scope'), 'col');
    assert.ok(wrap.querySelector('td.ta-r'), 'right alignment class');
    var btn = el.querySelector('.md-code-copy');
    assert.eq(btn.getAttribute('type'), 'button');
    assert.eq(el.querySelector('pre code').className, 'language-python');
    var a = el.querySelector('a.md-link');
    assert.eq(a.getAttribute('rel'), 'noopener noreferrer');
    assert.eq(a.getAttribute('target'), '_blank');
    assert.ok(el.querySelector('.md-color.md-color-green'));
  });

  test('dom markdown: vendored KaTeX renders inline and display math, currency stays text', function () {
    var el = stage();
    assert.ok(window.katex && typeof window.katex.render === 'function', 'KaTeX loaded from /static/vendor');
    M.renderInto(el, 'Inline $x_t = \\alpha + \\beta_i$ here.\n\n$$\\sum_{i=1}^n x_i^2$$\n\nBroken $\\broken{$ and Price is $5 to $10');
    assert.ok(el.querySelector('.md-math-inline .katex'), 'inline KaTeX');
    assert.ok(el.querySelector('.md-math-block .katex-display'), 'display KaTeX');
    assert.ok(el.textContent.indexOf('Price is $5 to $10') !== -1, 'currency text intact');
    assert.eq(el.querySelectorAll('.md-math-inline').length, 2, 'currency is not math');
  });

  test('dom markdown: missing KaTeX falls back to source text', function () {
    var el = stage();
    var span = document.createElement('span');
    el.appendChild(span);
    M.renderKatex('a^2', span, false, { render: function () { throw new Error('boom'); } });
    assert.eq(span.textContent, '$a^2$');
    assert.ok(span.classList.contains('md-math-fallback'));
  });

  test('dom markdown: wide table scrolls inside its wrapper on a 390px screen', function () {
    var el = stage();
    el.style.width = '390px';
    var row = '| ' + ['alpha_long_column', 'beta_long_column', 'gamma_long_column', 'delta_long', 'epsilon_long'].join(' | ') + ' |';
    M.renderInto(el, row + '\n| --- | --- | --- | --- | --- |\n' + row);
    var wrap = el.querySelector('.md-table-wrap');
    assert.ok(wrap.scrollWidth > wrap.clientWidth, 'table scrolls horizontally');
    assert.ok(el.scrollWidth <= el.clientWidth + 1, 'container does not widen');
  });

  // ---------------------------------------------------------------------------
  // imgpop.js in a real <dialog>
  // ---------------------------------------------------------------------------

  // Same-origin fixture (blue with a light centre block, the picture the old canvas data URL
  // drew), so this suite does not depend on img-src allowing data: URLs.
  function testImage(w, h) {
    return 'fixtures/imgpop-' + w + 'x' + h + '.png';
  }

  function centre(el) {
    var r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  }

  function pe(type, id, x, y, kind) {
    return new PointerEvent(type, { pointerId: id, pointerType: kind || 'mouse', clientX: x, clientY: y,
                                    button: 0, buttons: type === 'pointerup' ? 0 : 1, bubbles: true, cancelable: true });
  }

  var thumb = null;
  function openViewer() {
    var el = stage();
    var src = testImage(1600, 800);
    var strip = document.createElement('div');
    strip.className = 'image-strip';
    var a = document.createElement('a');
    a.href = src;
    thumb = document.createElement('img');
    thumb.src = src;
    thumb.alt = 'Test chart';
    thumb.width = 160;
    thumb.height = 80;
    a.appendChild(thumb);
    strip.appendChild(a);
    el.appendChild(strip);
    I.bind(el);
    assert.eq(thumb.getAttribute('role'), 'button');
    assert.eq(thumb.getAttribute('aria-haspopup'), 'dialog');
    thumb.click();
    return until(function () { return I.isOpen() && I.state().baseW > 0; });
  }

  test('dom imgpop: opens fitted inside the rounded frame', function () {
    return openViewer().then(function () {
      var d = document.getElementById('imgpop-dialog');
      var r = d.getBoundingClientRect();
      var margin = window.innerWidth >= 960 ? 64 : 16;   // desktop card vs near-fullscreen mobile frame
      assert.near(r.width, window.innerWidth - margin, 1.5, 'frame width calc(100vw - ' + margin + 'px)');
      var st = I.state();
      var fillsW = Math.abs(st.baseW - st.vpW) < 1;
      var fillsH = Math.abs(st.baseH - st.vpH) < 1;
      assert.ok(fillsW || fillsH, 'one axis fills the frame');
      assert.eq(d.querySelector('.lyra-imgpop-zoom').textContent, '100%');
      assert.ok(d.querySelector('.lyra-imgpop-reset').disabled, '1:1 disabled at 100%');
    });
  });

  test('dom imgpop: wheel zoom keeps the hovered pixel fixed', function () {
    var vp = document.querySelector('.lyra-imgpop-viewport');
    var c = centre(vp);
    var before = I.state();
    var ev = new WheelEvent('wheel', { deltaY: -400, clientX: c.x + 120, clientY: c.y + 60,
                                       bubbles: true, cancelable: true });
    var p = { x: ev.clientX - c.x, y: ev.clientY - c.y };   // init values are truncated to integers
    vp.dispatchEvent(ev);
    var after = I.state();
    assert.ok(after.zoom > 1.5, 'zoomed in to ' + after.zoom);
    // The hovered pixel stays put on every axis where the zoomed image overflows the frame;
    // on an axis where it still fits, the image stays centred (pan clamps to 0).
    [['x', 'baseW', 'vpW'], ['y', 'baseH', 'vpH']].forEach(function (k) {
      var pan = k[0] === 'x' ? 'panX' : 'panY';
      if (after[k[1]] * after.zoom > after[k[2]] + 1) {
        assert.near((p[k[0]] - after[pan]) / after.zoom, (p[k[0]] - before[pan]) / before.zoom, 0.01, k[0] + ' anchor');
      } else {
        assert.near(after[pan], 0, 1e-9, k[0] + ' stays centred while it fits');
      }
    });
    assert.ok(!document.querySelector('.lyra-imgpop-reset').disabled, '1:1 enabled when zoomed');
  });

  test('dom imgpop: drag pans with clamping, dblclick toggles, keys zoom', function () {
    var vp = document.querySelector('.lyra-imgpop-viewport');
    var c = centre(vp);
    var st0 = I.state();
    vp.dispatchEvent(pe('pointerdown', 7, c.x, c.y));
    vp.dispatchEvent(pe('pointermove', 7, c.x + 60, c.y + 30));
    vp.dispatchEvent(pe('pointerup', 7, c.x + 60, c.y + 30));
    var st1 = I.state();
    assert.ok(st1.panX > st0.panX || st1.panX === Math.max(0, (st1.baseW * st1.zoom - st1.vpW) / 2), 'panned right');
    vp.dispatchEvent(pe('pointerdown', 8, c.x, c.y));
    vp.dispatchEvent(pe('pointermove', 8, c.x + 99999, c.y + 99999));
    vp.dispatchEvent(pe('pointerup', 8, c.x + 99999, c.y + 99999));
    var st2 = I.state();
    assert.near(st2.panX, Math.max(0, (st2.baseW * st2.zoom - st2.vpW) / 2), 0.01, 'clamped to the edge');
    vp.dispatchEvent(new MouseEvent('dblclick', { clientX: c.x, clientY: c.y, bubbles: true }));
    assert.eq(I.state().zoom, 1, 'dblclick returns to 100%');
    vp.dispatchEvent(new MouseEvent('dblclick', { clientX: c.x, clientY: c.y, bubbles: true }));
    assert.eq(I.state().zoom, 2.5, 'dblclick toggles to 250%');
    var d = document.getElementById('imgpop-dialog');
    d.dispatchEvent(new KeyboardEvent('keydown', { key: '0', bubbles: true }));
    assert.eq(I.state().zoom, 1);
    d.dispatchEvent(new KeyboardEvent('keydown', { key: '+', bubbles: true }));
    assert.near(I.state().zoom, 1.25, 1e-9);
    d.dispatchEvent(new KeyboardEvent('keydown', { key: '0', bubbles: true }));
  });

  test('dom imgpop: two-finger pinch zooms and double-tap toggles', function () {
    var vp = document.querySelector('.lyra-imgpop-viewport');
    var c = centre(vp);
    vp.dispatchEvent(pe('pointerdown', 21, c.x - 20, c.y, 'touch'));
    vp.dispatchEvent(pe('pointerdown', 22, c.x + 20, c.y, 'touch'));
    vp.dispatchEvent(pe('pointermove', 21, c.x - 60, c.y, 'touch'));
    vp.dispatchEvent(pe('pointermove', 22, c.x + 60, c.y, 'touch'));
    vp.dispatchEvent(pe('pointerup', 21, c.x - 60, c.y, 'touch'));
    vp.dispatchEvent(pe('pointerup', 22, c.x + 60, c.y, 'touch'));
    var z = I.state().zoom;
    assert.ok(z > 2.5 && z <= 8, 'pinch zoom ' + z);
    return wait(30).then(function () {
      document.getElementById('imgpop-dialog').dispatchEvent(new KeyboardEvent('keydown', { key: '0', bubbles: true }));
      vp.dispatchEvent(pe('pointerdown', 31, c.x, c.y, 'touch'));
      vp.dispatchEvent(pe('pointerup', 31, c.x, c.y, 'touch'));
      vp.dispatchEvent(pe('pointerdown', 32, c.x + 3, c.y + 2, 'touch'));
      vp.dispatchEvent(pe('pointerup', 32, c.x + 3, c.y + 2, 'touch'));
      assert.eq(I.state().zoom, 2.5, 'double-tap toggles to 250%');
    });
  });

  test('dom imgpop: close resets zoom and returns focus; backdrop and keyboard open work', function () {
    var d = document.getElementById('imgpop-dialog');
    d.querySelector('.lyra-imgpop-close').click();
    return wait(20).then(function () {
      assert.eq(I.isOpen(), false);
      assert.eq(I.state().zoom, 1);
      assert.eq(document.activeElement, thumb, 'focus restored to the thumbnail');
      thumb.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      return until(function () { return I.isOpen(); });
    }).then(function () {
      d.dispatchEvent(new MouseEvent('click', { bubbles: true }));   // target is the dialog: backdrop
      return wait(20);
    }).then(function () {
      assert.eq(I.isOpen(), false, 'backdrop click closes');
    });
  });

  // ---------------------------------------------------------------------------
  // avatar.js, lifecycle.js, store.js with real browser APIs
  // ---------------------------------------------------------------------------

  test('dom avatar: colours via CSSOM, status dot, hidden from assistive tech', function () {
    var el = stage();
    var av = A.el({ handle: 'dario', display_name: 'Dario' }, 'md', { status: 'on' });
    el.appendChild(av);
    assert.ok(av.classList.contains('avatar-md'));
    assert.ok(getComputedStyle(av).backgroundColor.indexOf('rgb') === 0);
    assert.eq(av.getAttribute('aria-hidden'), 'true');
    assert.ok(av.querySelector('.avatar-status.is-on'));
    assert.eq(av.querySelector('.avatar-role'), null, 'no role, no badge');
    assert.eq(av.getBoundingClientRect().width, 32);
  });

  // 'rgb(240, 180, 41)' -> '#f0b429'
  function hex(rgb) {
    return '#' + rgb.match(/\d+/g).slice(0, 3).map(function (n) { return ('0' + Number(n).toString(16)).slice(-2); }).join('');
  }

  test('dom avatar: the role badge sits on the top-left, scales, leaves at 20 px and names the role (Task #27)', function () {
    var el = stage();
    var gem = A.el({ handle: 'gem', display_name: 'Gem', role: 'consul' }, 'md', { status: 'on' });
    var kimi = A.el({ handle: 'kimi', display_name: 'Kimi', role: 'senator' }, 'lg', { label: 'Kimi' });
    var echo = A.el({ handle: 'echo', display_name: 'Echo', role: 'senator' }, 'xs', { label: 'Working now: Echo' });
    var dario = A.el({ handle: 'dario', display_name: 'Dario', role: null }, 'md', { status: 'on' });
    var other = A.el({ handle: 'x', display_name: 'X', role: 'admin' }, 'md');
    var tiny = A.el({ handle: 'gem', display_name: 'Gem', role: 'consul' }, 'sm');
    var pic = A.el({ handle: 'gem', display_name: 'Gem', role: 'consul', avatar: { image: '/static/avatars/gem.png' } }, 'md');
    tiny.style.width = '20px';          // the phone's message avatar is drawn at 20 px
    tiny.style.height = '20px';
    [gem, kimi, echo, dario, other, tiny, pic].forEach(function (a) { el.appendChild(a); });
    // Consul: a gold coin with a crown on the top-left quarter; the presence dot keeps the bottom-right.
    var mark = gem.querySelector('.avatar-role');
    assert.ok(mark && mark.classList.contains('is-consul') && mark.querySelector('svg path'), 'consul coin');
    assert.eq(gem.getAttribute('data-role'), 'consul');
    var r = gem.getBoundingClientRect(), m = mark.getBoundingClientRect();
    var d = gem.querySelector('.avatar-status').getBoundingClientRect();
    assert.ok(m.left < r.left + r.width / 4 && m.top < r.top + r.height / 4, 'top-left');
    assert.ok(m.right < r.left + r.width * 0.6 && m.bottom < r.top + r.height * 0.6, 'inside the top-left corner');
    assert.ok(d.left > r.left + r.width / 2 && d.top > r.top + r.height / 2, 'the dot stays bottom-right');
    assert.eq(getComputedStyle(gem).boxShadow, 'none', 'no ring: the badge is the one role mark');
    assert.eq(gem.textContent, 'G', 'the badge adds no text');
    assert.eq(mark.dataset.tip, 'Consul', 'tooltip');
    // The name: the role alone beside a visible name, "<label>, <role>" when the caller names the avatar.
    assert.eq(gem.getAttribute('role'), 'img');
    assert.eq(gem.getAttribute('aria-label'), 'Consul');
    assert.eq(gem.getAttribute('aria-hidden'), null);
    assert.eq(kimi.getAttribute('aria-label'), 'Kimi, Senator');
    assert.eq(echo.getAttribute('aria-label'), 'Working now: Echo, Senator');
    // Senator: the quieter silver coin with its own glyph.
    var sm = kimi.querySelector('.avatar-role');
    assert.ok(sm.classList.contains('is-senator') && !sm.classList.contains('is-consul'), 'senator coin');
    assert.ok(sm.querySelector('path').getAttribute('d') !== mark.querySelector('path').getAttribute('d'), 'its own glyph');
    // Glyph on coin: 7:1 or better for both roles.
    [mark, sm].forEach(function (c) {
      var cs = getComputedStyle(c);
      assert.ok(A.contrast(hex(cs.color), hex(cs.backgroundColor)) >= 7, 'glyph contrast ' + cs.color + ' on ' + cs.backgroundColor);
    });
    // No role (or an unknown one): no badge, still decorative.
    [dario, other].forEach(function (a) {
      assert.eq(a.querySelector('.avatar-role'), null);
      assert.eq(a.getAttribute('aria-hidden'), 'true');
      assert.eq(a.getAttribute('data-role'), null);
    });
    // Scales with the avatar: about 40%, at least 10 px, at most 18 px.
    assert.near(m.width, 13.1, 0.6, 'md badge ' + m.width);
    assert.near(sm.getBoundingClientRect().width, 18, 0.6, 'lg badge');
    assert.near(echo.querySelector('.avatar-role').getBoundingClientRect().width, 10, 0.6, 'xs badge');
    // 20 px and below: the badge is left out, the role stays in the name.
    assert.eq(getComputedStyle(tiny.querySelector('.avatar-role')).display, 'none', 'no badge at 20 px');
    assert.eq(tiny.getAttribute('aria-label'), 'Consul');
    tiny.style.width = '21px';
    assert.ok(getComputedStyle(tiny.querySelector('.avatar-role')).display !== 'none', 'back above 20 px');
    // A picture never covers the badge.
    var pm = pic.querySelector('.avatar-role').getBoundingClientRect();
    var hit = document.elementFromPoint(pm.left + pm.width / 2, pm.top + pm.height / 2);
    assert.ok(hit && pic.querySelector('.avatar-role').contains(hit), 'the badge is on top of the picture: ' + (hit && hit.tagName));
    // options.role overrides the principal; the older { consul: true } still works.
    assert.eq(A.el({ handle: 'gem', role: 'consul' }, 'md', { role: null }).querySelector('.avatar-role'), null);
    assert.ok(A.el({ handle: 'dario' }, 'md', { consul: true }).querySelector('.avatar-role.is-consul'));
    assert.eq(A.roleLabel('consul'), 'Consul');
    assert.eq(A.roleLabel('senator'), 'Senator');
    assert.eq(A.roleLabel('constructor'), '');
    assert.eq(A.roleLabel(null), '');
    // A stack names its role holders once (the chat title names the people); each face inside is hidden.
    var pair = A.stack([{ handle: 'codex', display_name: 'Codex' }, { handle: 'gem', display_name: 'Gem', role: 'consul' }], 'xs');
    assert.eq(pair.getAttribute('role'), 'img');
    assert.eq(pair.getAttribute('aria-label'), 'Gem, Consul');
    assert.eq(pair.getAttribute('aria-hidden'), null);
    assert.ok(Array.prototype.every.call(pair.children, function (f) { return f.getAttribute('aria-hidden') === 'true' && !f.getAttribute('aria-label'); }));
    assert.ok(pair.querySelector('.avatar-role.is-consul'), 'the coin still shows');
    var both = A.stack([{ display_name: 'Kimi', role: 'senator' }, { display_name: 'Gem', role: 'consul' }], 'xs');
    assert.eq(both.getAttribute('aria-label'), 'Kimi, Senator; Gem, Consul');
    var plain = A.stack([{ display_name: 'Codex' }, { display_name: 'Echo' }], 'xs');
    assert.eq(plain.getAttribute('aria-hidden'), 'true');
    assert.eq(plain.getAttribute('role'), null);
  });

  test('dom lifecycle: receipts with checks and actions; live bubble caps bullets', function () {
    var el = stage();
    var calls = [];
    var base = { id: 3, conversation_id: 1, recipient: { id: 2 } };
    var rc = L.renderReceipt(Object.assign({ state: 'waiting' }, base), {}, { onCancel: function (m) { calls.push('cancel:' + m.id); } });
    el.appendChild(rc);
    assert.eq(rc.getAttribute('data-kind'), 'server');
    assert.eq(rc.querySelectorAll('.rc-checks path').length, 1);
    rc.querySelector('.rc-btn').click();
    L.updateReceipt(rc, Object.assign({ state: 'delivered', delivered_at: 1 }, base), {}, { onDetails: function (m) { calls.push('details:' + m.id); } });
    assert.eq(rc.querySelector('.rc-label').textContent, 'Agent read');
    assert.eq(rc.querySelectorAll('.rc-checks path').length, 3, 'double check');
    rc.querySelector('.rc-btn').click();
    L.updateReceipt(rc, Object.assign({ state: 'unconfirmed' }, base), {}, { onRetryDelivery: function (m) { calls.push('retry:' + m.id); } });
    rc.querySelector('.rc-btn').click();
    assert.deep(calls, ['cancel:3', 'details:3', 'retry:3']);
    var bullets = [];
    for (var i = 0; i < 9; i++) bullets.push({ text: 'Step ' + i, state: i < 5 ? 'done' : i === 5 ? 'active' : 'pending' });
    var msg = Object.assign({ state: 'delivered', delivered_at: 1,
                              progress: { phase: 'working', summary: 'Auditing routes', bullets: bullets } }, base);
    var live = L.renderLive(msg, { now: 76 });
    el.appendChild(live);
    assert.eq(live.getAttribute('data-phase'), 'working');
    assert.eq(live.querySelectorAll('.work-bullet').length, 6);
    assert.ok(live.querySelector('.work-bullet.is-active'));
    assert.eq(live.querySelector('.live-timer').textContent, '1:15');
    assert.ok(live.querySelector('.thinking-dots'));
    L.updateLive(live, msg, { replied: true });
    assert.eq(live.hidden, true);
  });

  test('dom brand: gold-graphite Fu logo and provider marks are inline SVG', function () {
    var el = stage();
    var logo = window.LyraBrand.logo(28);
    el.appendChild(logo);
    assert.eq(logo.tagName.toLowerCase(), 'svg');
    assert.eq(logo.querySelectorAll('.lyra-yao-gold').length, 6);
    assert.eq(logo.querySelectorAll('.lyra-yao-grey').length, 5);
    assert.eq(logo.querySelector('.lyra-yao-yang').getAttribute('width'), '24');
    assert.ok(logo.querySelector('stop[stop-color="#facc15"]'));
    assert.eq(logo.getAttribute('aria-hidden'), 'true');
    var a = window.LyraBrand.provider('anthropic', 16);
    el.appendChild(a);
    assert.eq(a.getAttribute('aria-label'), 'Anthropic');
    assert.ok(a.querySelector('svg path').getAttribute('d').length > 50);
    var other = window.LyraBrand.provider('acme', 16, { title: null });
    assert.ok(other.classList.contains('prov-other'));
    assert.eq(other.getAttribute('aria-hidden'), 'true');
  });

  test('dom avatar: image avatars crop to the circle and fall back on error', function () {
    var el = stage();
    var av = A.el({ handle: 'gem', display_name: 'Gem', avatar: { image: '/static/avatars/gem.png', icon: 'gem' } }, 'md');
    el.appendChild(av);
    var img = av.querySelector('img.avatar-img');
    assert.ok(img && av.classList.contains('has-image'));
    assert.eq(getComputedStyle(img).borderRadius, '50%');
    img.dispatchEvent(new Event('error'));
    assert.eq(av.querySelector('img'), null, 'broken image is removed');
    assert.ok(!av.classList.contains('has-image'));
    assert.eq(av.querySelector('.avatar-text').textContent, '\u25c6', 'falls back to the icon');
    assert.ok(av.style.backgroundColor !== '');
  });

  test('dom avatar: a project is a rounded square with its initials and a stable color (Task #24)', function () {
    var el = stage();
    var face = { id: 'project-7', display_name: 'Route audit', avatar: null };
    var av = A.el(face, 'md', { shape: 'square' });
    el.appendChild(av);
    assert.ok(av.classList.contains('is-square') && av.classList.contains('avatar-md'));
    assert.eq(getComputedStyle(av).borderRadius, '28%');
    assert.eq(av.querySelector('.avatar-text').textContent, 'RA');
    assert.eq(av.getAttribute('aria-hidden'), 'true');
    assert.eq(A.spec(face).bg, A.spec({ id: 'project-7', display_name: 'Renamed' }).bg, 'renaming keeps the color');
    var round = A.el({ handle: 'gem', display_name: 'Gem' }, 'md');
    el.appendChild(round);
    assert.ok(!round.classList.contains('is-square'));
    assert.eq(getComputedStyle(round).borderRadius, '50%', 'people stay round');
    var pic = A.el({ id: 'project-7', display_name: 'Route audit', avatar: { image: '/static/avatars/route.png', icon: 'gem' } },
      'lg', { shape: 'square' });
    el.appendChild(pic);
    assert.eq(getComputedStyle(pic.querySelector('img.avatar-img')).borderRadius, '28%', 'the picture crops to the square');
  });

  test('dom avatar: 2xs inline glyph avoids textContent noise and retired omits presence dot (Task #46)', function () {
    var el = stage();
    var p = document.createElement('p');
    el.appendChild(p);
    var active = { id: 6, handle: 'gem', display_name: 'Gem', role: 'consul', status: 'admitted',
      avatar: { icon: 'gem', color: 'indigo' } };
    var av = A.el(active, '2xs', { inline: true, status: 'on' });
    p.appendChild(av);
    p.appendChild(document.createTextNode('Gem'));
    assert.ok(av.classList.contains('avatar-2xs') && av.classList.contains('is-inline'));
    assert.eq(av.querySelector('.avatar-text').getAttribute('data-glyph'), '\u25c6');
    assert.eq(p.textContent, 'Gem', 'inline glyph keeps DOM textContent clean');
    assert.eq(av.getAttribute('aria-hidden'), 'true', 'active inline glyph leaves reading to adjacent text');

    var retired = { id: 8, handle: 'old', display_name: 'Old helper', status: 'revoked',
      avatar: { icon: 'leaf', color: 'emerald' } };
    var rav = A.el(retired, '2xs', { inline: true, status: 'on' });
    el.appendChild(rav);
    assert.ok(rav.classList.contains('is-retired') && rav.getAttribute('data-retired') === 'true');
    assert.eq(rav.querySelector('.avatar-status'), null, 'retired agent never shows a live status dot');
    assert.eq(rav.dataset.tip, 'Old helper (Retired)');
    assert.eq(rav.getAttribute('aria-label'), 'Old helper, Retired');
  });

  test('dom board: middle-click acts on auxclick and suppresses autoscroll; left click does not', function () {
    var el = stage();
    var btn = document.createElement('button');
    el.appendChild(btn);
    var hits = 0;
    window.LyraBoard.bindMiddleClick(btn, function () { hits += 1; });
    var down = new MouseEvent('mousedown', { button: 1, bubbles: true, cancelable: true });
    btn.dispatchEvent(down);
    assert.ok(down.defaultPrevented, 'autoscroll suppressed');
    var left = new MouseEvent('mousedown', { button: 0, bubbles: true, cancelable: true });
    btn.dispatchEvent(left);
    assert.ok(!left.defaultPrevented, 'left press untouched');
    btn.dispatchEvent(new MouseEvent('auxclick', { button: 2, bubbles: true, cancelable: true }));
    assert.eq(hits, 0, 'right button ignored');
    var aux = new MouseEvent('auxclick', { button: 1, bubbles: true, cancelable: true });
    btn.dispatchEvent(aux);
    assert.eq(hits, 1);
    assert.ok(aux.defaultPrevented);
  });

  test('dom board: a reference lands at the caret or over the selection, caret after it', function () {
    var el = stage();
    var ta = document.createElement('textarea');
    el.appendChild(ta);
    ta.value = 'See  for details';
    ta.setSelectionRange(4, 4);
    var caret = window.LyraBoard.insertAtSelection(ta, '[Attachment #7: plot.png]');
    assert.eq(ta.value, 'See [Attachment #7: plot.png] for details');
    assert.eq(caret, 29);
    assert.eq(ta.selectionStart, 29);
    assert.eq(document.activeElement, ta);
    ta.setSelectionRange(0, 3);
    window.LyraBoard.insertAtSelection(ta, 'Check');
    assert.eq(ta.value.indexOf('Check [Attachment #7'), 0, 'selection replaced');
  });

  test('dom board: textarea growth never collapses a hidden draft', function () {
    var el = stage();
    var ta = document.createElement('textarea');
    ta.style.width = '200px';
    ta.style.boxSizing = 'border-box';
    el.appendChild(ta);
    ta.value = 'one\ntwo\nthree\nfour\nfive\nsix';
    assert.ok(window.LyraBoard.growTextarea(ta, 400, 40));
    var grown = ta.style.height;
    assert.ok(parseFloat(grown) > 60, 'grew to ' + grown);
    el.style.display = 'none';
    assert.eq(window.LyraBoard.growTextarea(ta, 400, 40), false, 'hidden: no measurement');
    assert.eq(ta.style.height, grown, 'height kept while hidden');
    el.style.display = '';
  });

  test('dom store: drafts persist in real localStorage across instances', function () {
    var a = S.create(undefined, { namespace: 'test' });
    var key = a.drafts.key({ convId: 77 });
    a.drafts.save(key, { text: 'keep me', replyToId: 5 });
    var b = S.create(undefined, { namespace: 'test' });
    assert.eq(b.drafts.load(key).text, 'keep me');
    b.drafts.clear(key);
    assert.eq(a.drafts.load(key), null);
  });

  // ---------------------------------------------------------------------------
  // Wave 2: typography, callouts, question cards, mentions, detached dot, world map
  // ---------------------------------------------------------------------------

  var WM = window.LyraWorldMap;
  function key(target, k, extra) {
    target.dispatchEvent(new KeyboardEvent('keydown', Object.assign({ key: k, bubbles: true, cancelable: true }, extra || {})));
  }
  function card(spec, cfg) {
    var el = stage();
    var calls = [];
    M.renderInto(el, 'Before:\n\n```lyra-questions\n' + JSON.stringify(spec) + '\n```', {
      questions: function (s, index) { calls.push(index); return cfg ? cfg(s, index) : null; } });
    return { el: el, card: el.querySelector('.md-q'), calls: calls };
  }

  test('dom markdown: a clear heading scale with an h1 rule; callouts follow the color scheme', function () {
    var el = stage();
    el.style.fontSize = '20px';
    M.renderInto(el, '# One\n\n## Two\n\n### Three\n\n#### Four\n\nBody text\n\n> [!WARNING]\n> Careful\n\n> [!TIP]\n> Nice');
    var fs = function (s) { return parseFloat(getComputedStyle(el.querySelector(s)).fontSize); };
    assert.near(fs('.md-h1') / 20, 1.36, 0.01, 'h1'); assert.near(fs('.md-h2') / 20, 1.18, 0.01, 'h2');
    assert.near(fs('.md-h3') / 20, 1.04, 0.01, 'h3'); assert.near(fs('.md-h4') / 20, 0.92, 0.01, 'h4');
    var h1 = getComputedStyle(el.querySelector('.md-h1'));
    assert.eq(h1.borderBottomStyle, 'solid'); assert.eq(h1.borderBottomWidth, '1px'); assert.eq(h1.fontWeight, '740');
    assert.ok(fs('.md-h1') > fs('.md-h2') && fs('.md-h2') > fs('.md-h3') && fs('.md-h3') > fs('.md-p'), 'descending sizes');
    var warn = el.querySelector('.md-callout-warning');
    var tip = el.querySelector('.md-callout-tip');
    assert.eq(warn.getAttribute('role'), 'note');
    assert.eq(warn.querySelector('.md-callout-title').textContent, 'Warning');
    assert.ok(warn.querySelector('.md-callout-title svg[aria-hidden="true"]'), 'icon is decorative');
    assert.eq(getComputedStyle(warn).borderLeftWidth, '3px');
    assert.ok(getComputedStyle(warn).borderLeftColor !== getComputedStyle(tip).borderLeftColor, 'kinds differ');
    el.style.colorScheme = 'light';
    var light = getComputedStyle(warn).borderLeftColor;
    el.style.colorScheme = 'dark';
    assert.ok(getComputedStyle(warn).borderLeftColor !== light, 'light-dark() follows the scheme');
  });

  test('dom markdown: @mentions highlight only known handles, never inside code or emails', function () {
    var el = stage();
    M.renderInto(el, 'Hi @Gem and @kimi, mail a@gem.example, `@gem` and **@dario**', { mentions: ['gem', 'DARIO'] });
    var m = Array.prototype.map.call(el.querySelectorAll('.md-mention'), function (s) { return s.textContent; });
    assert.deep(m, ['@Gem', '@dario']);
    assert.eq(el.querySelector('.md-mention').getAttribute('data-handle'), 'gem');
    assert.eq(el.querySelector('code').textContent, '@gem');
    M.renderInto(el, 'Hi @gem');
    assert.eq(el.querySelectorAll('.md-mention').length, 0, 'off unless asked');
  });

  test('dom question card: pills, Other, text, keyboard, validation and the submitted summary', function () {
    var sent = null;
    var changes = 0;
    var answers = null;
    var spec = { title: 'Setup', questions: [
      { id: 'split', label: 'Which split?', type: 'choice', options: ['Val', 'Test'], allow_other: true, required: true },
      { id: 'm', label: 'Metrics', type: 'multi', options: ['Acc', 'F1'] },
      { id: 'n', label: 'Notes', placeholder: 'Optional' }] };
    var r = card(spec, function (s) {
      answers = answers || M.initialAnswers(s);
      return { state: 'active', answers: answers, onChange: function () { changes += 1; },
        onSubmit: function (a, md) { sent = md; return Promise.resolve(); } };
    });
    var c = r.card;
    assert.eq(c.querySelector('.md-q-title').textContent, 'Setup');
    assert.eq(c.querySelectorAll('.md-q-row').length, 3);
    var radios = c.querySelectorAll('[role="radio"]');
    assert.eq(radios.length, 3, 'two options and Other');
    assert.eq(c.querySelector('[role="radiogroup"]').getAttribute('aria-labelledby'), c.querySelector('.md-q-label').id);
    assert.eq(radios[0].tabIndex, 0); assert.eq(radios[1].tabIndex, -1);
    c.querySelector('.md-q-submit').click();
    assert.ok(c.querySelector('.md-q-row').classList.contains('is-invalid'), 'required');
    assert.eq(c.querySelector('.md-q-error').textContent, 'Answer question 1.');
    assert.eq(document.activeElement, radios[0], 'focus on the first invalid question');
    key(radios[0], 'ArrowRight');
    assert.eq(radios[1].getAttribute('aria-checked'), 'true'); assert.eq(document.activeElement, radios[1]);
    assert.ok(!c.querySelector('.is-invalid') && c.querySelector('.md-q-error').textContent === '', 'clears');
    radios[2].click();
    var other = c.querySelector('.md-q-other');
    assert.ok(!other.hidden && document.activeElement === other, 'Other opens its input');
    assert.eq(radios[1].getAttribute('aria-checked'), 'false', 'single choice');
    other.value = 'Holdout'; other.dispatchEvent(new Event('input', { bubbles: true }));
    var checks = c.querySelectorAll('[role="checkbox"]');
    checks[1].click(); checks[0].click(); checks[1].click();
    assert.deep([checks[0].getAttribute('aria-checked'), checks[1].getAttribute('aria-checked')], ['true', 'false'], 'toggles');
    key(other, 'Enter');
    assert.eq(document.activeElement, c.querySelector('.md-q-row:nth-child(2) [role="checkbox"]'), 'Enter moves to the next question');
    var text = c.querySelector('.md-q-input[data-focus="n:text"]');
    text.value = 'All good'; text.dispatchEvent(new Event('input', { bubbles: true }));
    key(text, 'Enter');
    assert.eq(document.activeElement, c.querySelector('.md-q-submit'), 'then to Submit');
    assert.ok(changes >= 5, 'every change reported');
    c.querySelector('.md-q-submit').click();
    return wait(0).then(function () {
      assert.eq(sent, '**Answers: Setup**\n- **Which split?** Holdout\n- **Metrics:** Acc\n- **Notes:** All good');
      assert.eq(c.querySelector('.md-q-submit').textContent, 'Submitting…');
      assert.eq(c.getAttribute('aria-busy'), 'true');
    });
  });

  test('dom question card: a wrapped option on a phone is a rounded box; every line clears the check', function () {
    var spec = { questions: [{ id: 'm', label: 'Pick', type: 'multi',
      options: ['Ship the static path checks first, then the KaTeX font MIME types, then the CSP rollout', 'B'] }] };
    var r = card(spec, function (sp) { return { state: 'active', answers: M.initialAnswers(sp), onChange: function () {}, onSubmit: function () { return Promise.resolve(); } }; });
    r.el.style.width = '240px';
    var opt = r.card.querySelector('.md-q-opt');
    opt.click();
    assert.eq(opt.getAttribute('aria-checked'), 'true');
    var cs = getComputedStyle(opt);
    assert.eq(cs.borderTopLeftRadius, '14px', 'a fixed radius, not a pill');
    assert.ok(/flex$/.test(cs.display), 'a flex box (blockified inside the options row): ' + cs.display);
    var before = getComputedStyle(opt, '::before');
    assert.ok(before.content !== 'none' && before.display === 'block' && before.flexShrink === '0', 'the check is its own item');
    var text = Array.prototype.filter.call(opt.childNodes, function (n) { return n.nodeType === 3; })[0];
    var range = document.createRange();
    range.selectNodeContents(text);
    var lines = Array.prototype.filter.call(range.getClientRects(), function (x) { return x.width > 1; });
    assert.ok(lines.length >= 2, 'the option wraps: ' + lines.length + ' lines');
    var o = opt.getBoundingClientRect();
    var pad = parseFloat(cs.paddingLeft);
    lines.forEach(function (ln) {
      assert.ok(ln.left >= o.left + pad + 6, 'every line starts after the check');
      assert.ok(Math.abs(ln.left - lines[0].left) <= 1, 'lines share one left edge');
    });
  });

  test('dom lifecycle: a working agent with quiet progress gets calm dots and a muted note', function () {
    var msg = { id: 9, state: 'delivered', delivered_at: 1000,
      progress: { phase: 'working', summary: 'Auditing', updated_at: 1000, stale: true, bullets: [] } };
    var calm = L.renderLive(msg, { now: 1300, agentStatus: 'working' });
    assert.ok(!calm.classList.contains('is-stale') && calm.querySelector('.thinking-dots'), 'calm');
    assert.eq(calm.querySelector('.live-label').textContent, 'Auditing');
    assert.eq(calm.querySelector('.live-note').textContent, 'Last update 5 min ago');
    var early = L.renderLive(msg, { now: 1060, agentStatus: 'working' });
    var slot = early.querySelector('.live-note');
    assert.ok(slot && slot.hidden && slot.getAttribute('data-updated') === '1000' && slot.getAttribute('data-stale-sec') === '120',
      'before it goes quiet: an empty note the timer can fill');
    var amber = L.renderLive(msg, { now: 1300, agentStatus: 'stale' });
    assert.ok(amber.classList.contains('is-stale') && !amber.querySelector('.live-note') && !amber.querySelector('.thinking-dots'), 'amber');
  });

  test('dom question card: defer validates, guards concurrent sends and keeps the note on failure', function () {
    var sent = [];
    var result = card({questions: [{label: 'Which build?'}]}, function () {
      return {state: 'active', onSubmit: function () {}, onDefer: function (summary) {
        sent.push(summary);
        return Promise.reject(new Error('offline'));
      }};
    });
    var field = result.card.querySelector('.md-q-defer-input');
    var defer = result.card.querySelector('.md-q-defer-btn');
    var submit = result.card.querySelector('.md-q-submit');
    field.value = '   ';
    field.dispatchEvent(new Event('input'));
    assert.ok(defer.disabled);
    field.value = ' Need a build ID. ';
    field.dispatchEvent(new Event('input'));
    field.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', isComposing: true}));
    assert.ok(!defer.disabled && !submit.disabled);
    field.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter'}));
    defer.click();
    assert.ok(defer.disabled && submit.disabled && defer.textContent === 'Deferring...');
    return wait(0).then(function () {
      assert.deep(sent, ['**Deferred: Which build?**\nNeed a build ID.']);
      assert.eq(field.value, ' Need a build ID. ');
      assert.eq(result.card.querySelector('.md-q-error').textContent, 'Not sent: offline. Your note is kept.');
      assert.ok(!defer.disabled && !submit.disabled);
    });
  });

  test('dom question card: a failed submit keeps the answers and says why', function () {
    var spec = { questions: [{ id: 'a', label: 'Pick', type: 'choice', options: ['X', 'Y'] }] };
    var r = card(spec, function (s) {
      return { state: 'active', answers: M.initialAnswers(s), onSubmit: function () { return Promise.reject(new Error('offline')); } };
    });
    r.card.querySelector('[role="radio"]').click();
    r.card.querySelector('.md-q-submit').click();
    return wait(0).then(function () { return wait(0); }).then(function () {
      var b = r.card.querySelector('.md-q-submit');
      assert.ok(!b.disabled && b.textContent === 'Submit answers', 'button back');
      assert.eq(r.card.querySelector('.md-q-error').textContent, 'Not sent: offline. Your answers are kept.');
      assert.eq(r.card.querySelector('[role="radio"]').getAttribute('aria-checked'), 'true');
    });
  });

  test('dom question card: read-only states, static preview and inert labels', function () {
    var spec = { questions: [{ id: 'a', label: '<img src=x onerror=alert(1)> **Pick**', type: 'choice', options: ['X', '<b>Y</b>'] },
      { id: 'b', label: 'Say', required: true }] };
    var states = {
      answered: { state: 'answered', shown: { a: 'X', b: '' } },
      submitted: { state: 'submitted', answers: { a: { picks: ['<b>Y</b>'], other: '', otherOn: false, text: '' },
        b: { picks: [], other: '', otherOn: false, text: 'ok' } } },
      readonly: { state: 'readonly' },
    };
    Object.keys(states).forEach(function (k) {
      var r = card(spec, function () { return states[k]; });
      var c = r.card;
      assert.ok(c.classList.contains('is-' + k), k);
      assert.eq(c.querySelectorAll('button, input').length, 0, k + ' is read only');
      assert.eq(c.querySelectorAll('img, b').length, 0, k + ': labels and options stay text');
      assert.ok(c.querySelector('.md-q-label strong'), 'inline Markdown in labels');
      if (k === 'answered') {
        assert.eq(c.querySelector('.md-q-state').textContent, 'Answered');
        assert.deep(Array.prototype.map.call(c.querySelectorAll('.md-q-answer'), function (x) { return x.textContent; }), ['X', 'No answer']);
      } else if (k === 'submitted') {
        assert.eq(c.querySelector('.md-q-state').textContent, 'Submitted');
        assert.eq(c.querySelector('.md-q-answer').textContent, '<b>Y</b>');
      } else {
        assert.eq(c.querySelector('.md-q-meta').textContent, '2 questions');
        assert.eq(c.querySelectorAll('.md-q-chip').length, 2, 'options shown as chips');
      }
      Array.prototype.forEach.call(c.querySelectorAll('*'), function (n) {
        Array.prototype.forEach.call(n.attributes, function (a) { assert.ok(!/^on/i.test(a.name), 'handler attribute ' + a.name); });
      });
    });
    var none = stage();
    M.renderInto(none, '```lyra-questions\n' + JSON.stringify(spec) + '\n```');
    assert.ok(none.querySelector('.md-q.is-readonly'), 'without a callback the card is a static preview');
    M.renderInto(none, '```lyra-questions\n{broken\n```');
    assert.ok(!none.querySelector('.md-q') && none.querySelector('.md-code-lang').textContent === 'lyra-questions', 'fallback');
    assert.eq(M.readAnswers({ questions: [{ id: 'x', label: 'X' }] }, '- **constructor** bad'), null);
  });

  test('dom avatar: a detached agent gets a hollow amber ring, not the online dot', function () {
    var el = stage();
    var av = A.el({ handle: 'iris', display_name: 'Iris' }, 'md', { status: 'detached' });
    el.appendChild(av);
    var dot = av.querySelector('.avatar-status');
    assert.ok(dot.classList.contains('is-detached') && !dot.classList.contains('is-on'));
    assert.ok(getComputedStyle(dot).boxShadow.indexOf('inset') !== -1, 'inset ring');
    var on = A.el({ handle: 'x' }, 'md', { status: 'on' });
    el.appendChild(on);
    assert.ok(getComputedStyle(dot).backgroundColor !== getComputedStyle(on.querySelector('.avatar-status')).backgroundColor);
  });

  test('dom worldmap: offline SVG, pins as positioned buttons, select, hover and mark', function () {
    var el = stage();
    var picked = [];
    var hovered = [];
    var nodes = [{ id: 1, name: 'Aurora edge', slug: 'aurora-sg-01', status: 'active', lat: 1.35, lon: 103.82, city: 'Singapore' },
      { id: 2, name: 'Dune archive', slug: 'dune', status: 'offline', lat: -33.87, lon: 151.21 },
      { id: 3, name: 'Fjord bastion', slug: 'fjord', status: 'active', lat: null, lon: null }];
    var map = WM.render(document, { nodes: nodes, selectedId: 2, label: 'Servers',
      onSelect: function (n) { picked.push(n.id); }, onHover: function (n) { hovered.push(n ? n.id : null); } });
    el.appendChild(map);
    assert.eq(map.getAttribute('role'), 'group'); assert.eq(map.getAttribute('aria-label'), 'Servers');
    assert.ok(map.querySelector('svg path.wmap-land[fill-rule="evenodd"]'), 'land outline');
    assert.eq(map.querySelector('svg').getAttribute('aria-hidden'), 'true');
    assert.eq(map.querySelectorAll('[href], [src], img, image, foreignObject').length, 0, 'nothing to fetch');
    var pins = map.querySelectorAll('button.wmap-pin');
    assert.eq(pins.length, 2, 'nodes without coordinates get no pin');
    assert.eq(pins[0].style.left, (100 * 283.82 / 360).toFixed(3) + '%');
    assert.eq(pins[0].style.top, (100 * 82.65 / 142).toFixed(3) + '%');
    assert.eq(pins[0].getAttribute('aria-label'), 'Aurora edge, active, Singapore');
    assert.ok(pins[1].classList.contains('is-offline') && pins[1].classList.contains('is-selected'));
    assert.eq(pins[1].getAttribute('aria-pressed'), 'true');
    pins[0].click();
    pins[0].dispatchEvent(new PointerEvent('pointerenter'));
    pins[0].dispatchEvent(new PointerEvent('pointerleave'));
    assert.deep(picked, [1]); assert.deep(hovered, [1, null]);
    WM.mark(map, { selectedId: 1, hoverId: 2 });
    assert.ok(pins[0].classList.contains('is-selected') && !pins[1].classList.contains('is-selected'));
    assert.ok(pins[1].classList.contains('is-hover'));
    assert.eq(pins[0].getAttribute('aria-pressed'), 'true');
  });

  // ---------------------------------------------------------------------------
  // Stage 4F: message reference chips
  // ---------------------------------------------------------------------------

  test('dom markdown: "#id" chips are buttons that report the id; never in code, links, headings or labels', function () {
    var el = stage();
    var got = [];
    var src = '## Heading #5\n\nRun 17 matches #11; table in #15 (colour #2563eb).\n\n`#99` and [l #6](https://lyra.example/#6)\n\n' +
      '- item #8\n\n```lyra-questions\n{"title": "T", "questions": [{"id": "a", "label": "Like #4?", "type": "text"}]}\n```';
    M.renderInto(el, src, { onJumpMessage: function (id, ev) { got.push([id, ev.type]); } });
    var chips = Array.prototype.slice.call(el.querySelectorAll('.md-msg-ref'));
    assert.deep(chips.map(function (c) { return c.getAttribute('data-msg-id'); }), ['11', '15', '8']);
    chips.forEach(function (c) {
      assert.eq(c.tagName, 'BUTTON');
      assert.eq(c.getAttribute('type'), 'button');
      assert.eq(c.querySelector('.md-msg-ref-id').textContent, '#' + c.getAttribute('data-msg-id'));
      assert.ok(c.querySelector('svg.md-msg-ref-arrow[aria-hidden="true"]'), 'a decorative arrow');
      assert.eq(c.getAttribute('aria-label'), 'Jump to message #' + c.getAttribute('data-msg-id'));
    });
    assert.ok(el.querySelector('.md-h2').textContent === 'Heading #5' && !el.querySelector('.md-h2 .md-msg-ref'), 'heading text');
    assert.ok(el.textContent.indexOf('colour #2563eb') !== -1, 'hex colour stays text');
    assert.eq(el.querySelector('code.md-code').textContent, '#99');
    assert.ok(!el.querySelector('a .md-msg-ref') && !el.querySelector('.md-q .md-msg-ref'), 'no chips in links or question labels');
    var outer = 0;
    el.addEventListener('click', function () { outer += 1; });
    chips[1].click();
    assert.deep(got, [[15, 'click']]);
    assert.eq(outer, 0, 'the click stays on the chip');
    // Inline flow: chips never make their line taller than the same text without them.
    var line = 'Run 17 matches #11; table in #15.';
    var withChips = stage();
    M.renderInto(withChips, line, { onJumpMessage: function () {} });
    var h1 = withChips.querySelector('p').getBoundingClientRect().height;
    var plainText = stage();
    M.renderInto(plainText, line);
    var h2 = plainText.querySelector('p').getBoundingClientRect().height;
    assert.ok(h1 <= h2 + 1, 'line height with chips ' + h1 + ' vs ' + h2);
  });

  test('dom markdown: "Task #12" is a task chip; a bare "#12" stays a message chip (Task #28)', function () {
    var el = stage();
    var tasks = [], msgs = [];
    var src = 'Done in Task #15, see #1033. Also task #7; subtask #3 and Tasks #9 stay as they are.\n\n## Task #4 heading\n\n`Task #5`';
    M.renderInto(el, src, { onJumpMessage: function (id) { msgs.push(id); }, onJumpTask: function (id) { tasks.push(id); } });
    var tchips = Array.prototype.slice.call(el.querySelectorAll('.md-task-ref'));
    assert.deep(tchips.map(function (c) { return c.getAttribute('data-task-id'); }), ['15', '7']);
    assert.deep(tchips.map(function (c) { return c.querySelector('.md-msg-ref-id').textContent; }), ['Task #15', 'task #7']);
    tchips.forEach(function (c) {
      assert.eq(c.tagName, 'BUTTON');
      assert.eq(c.getAttribute('aria-label'), 'Open task #' + c.getAttribute('data-task-id'));
      assert.ok(!c.hasAttribute('data-msg-id'), 'a task chip is not a message chip');
    });
    var mchips = Array.prototype.slice.call(el.querySelectorAll('.md-msg-ref:not(.md-task-ref)'));
    assert.deep(mchips.map(function (c) { return c.getAttribute('data-msg-id'); }), ['1033', '3', '9']);
    assert.ok(el.querySelector('.md-h2').textContent === 'Task #4 heading' && !el.querySelector('.md-h2 button'), 'heading text');
    assert.eq(el.querySelector('code.md-code').textContent, 'Task #5');
    tchips[0].click();
    assert.deep([tasks, msgs], [[15], []]);
    // An @handle that ends in "task" stays a whole mention, and its "#3" stays a message chip (Peter's review).
    ['@task #3', '@qa-task #3'].forEach(function (line) {
      var m = stage();
      var handle = line.split(' ')[0];
      M.renderInto(m, line, { mentions: ['task', 'qa-task'], onJumpMessage: function () {}, onJumpTask: function () {} });
      assert.eq(m.querySelector('.md-mention') && m.querySelector('.md-mention').textContent, handle, line + ': whole mention');
      assert.ok(!m.querySelector('.md-task-ref'), line + ': no task chip');
      assert.eq(m.querySelector('.md-msg-ref') && m.querySelector('.md-msg-ref').getAttribute('data-msg-id'), '3', line + ': message chip');
    });
    // Without onJumpTask (previews, excerpts): plain text, and its "#15" is not a message chip either.
    var plain = stage();
    M.renderInto(plain, 'Task #15', { onJumpMessage: function () {} });
    assert.eq(plain.querySelectorAll('button').length, 0);
    assert.eq(plain.textContent, 'Task #15');
  });

  test('dom markdown: without onJumpMessage, "#id" stays plain text (previews, excerpts)', function () {
    var el = stage();
    M.renderInto(el, 'see #11 and @dario', { mentions: ['dario'] });
    assert.eq(el.querySelectorAll('button').length, 0);
    assert.eq(el.textContent, 'see #11 and @dario');
    assert.ok(el.querySelector('.md-mention'), 'mentions still highlight');
    var frag = M.renderInline('ref #3', { document: document, onJumpMessage: function () {} });
    var host = stage();
    host.appendChild(frag);
    assert.eq(host.querySelectorAll('.md-msg-ref').length, 1, 'renderInline supports chips too');
  });

  // ---------------------------------------------------------------------------
  // reactions.js (Stage 5E)
  // ---------------------------------------------------------------------------

  var R = window.LyraReactions;
  var UP = '👍', PARTY = '🎉';
  function bubbleFixture() {
    var msg = document.createElement('div');
    msg.className = 'msg';
    var b = document.createElement('div');
    b.className = 'bubble';
    var body = document.createElement('div');
    body.className = 'msg-body';
    body.textContent = 'Ablation log 3';
    var foot = document.createElement('div');
    foot.className = 'msg-foot';
    b.appendChild(body); b.appendChild(foot); msg.appendChild(b);
    stage().appendChild(msg);
    return { msg: msg, bubble: b, foot: foot };
  }
  function kids(el) { return Array.prototype.map.call(el.children, function (c) { return c.className; }); }

  test('dom reactions: pills only where reactions exist, pressed for the viewer, a click toggles', function () {
    assert.eq(R.row([], { viewerId: 1, canReact: true }), null, 'no reactions: no row at all');
    assert.eq(R.row(null, { viewerId: 1, canReact: true }), null);
    var f = bubbleFixture();
    var toggled = [];
    var rx = [{ emoji: UP, by: 2, by_name: 'Kimi' }, { emoji: UP, by: 1, by_name: 'Owner' }, { emoji: PARTY, by: 2, by_name: 'Kimi' }];
    var row = R.row(rx, { viewerId: 1, canReact: true, onToggle: function (e) { toggled.push(e); } });
    R.paint(f.bubble, row, R.tools({ canReact: true, mine: true, emoji: UP }));
    assert.deep(kids(f.bubble), ['msg-body', 'rx-row', 'msg-foot', 'msg-tools'], 'the row sits above the footer');
    assert.eq(row.getAttribute('role'), 'group');
    assert.eq(row.getAttribute('aria-label'), 'Reactions');
    var pills = row.querySelectorAll('button.rx-pill');
    assert.eq(pills.length, 2);
    assert.eq(pills[0].type, 'button', 'a native button: Enter and Space toggle it');
    assert.eq(pills[0].textContent, UP + '2');
    assert.eq(pills[0].getAttribute('aria-pressed'), 'true');
    assert.ok(pills[0].classList.contains('is-mine'));
    assert.eq(pills[0].dataset.tip, UP + ' Kimi, You', 'the tooltip lists who reacted');
    assert.eq(pills[0].getAttribute('aria-label'), UP + ' 2 reactions, from Kimi, You. Press to remove yours');
    assert.eq(pills[1].getAttribute('aria-pressed'), 'false');
    assert.eq(pills[1].getAttribute('aria-disabled'), null);
    pills[1].click();
    pills[0].click();
    assert.deep(toggled, [PARTY, UP]);
    assert.eq(getComputedStyle(row).flexWrap, 'wrap', 'many reactions wrap inside the bubble');
    assert.eq(getComputedStyle(pills[0]).alignItems, 'center');
  });

  test('dom reactions: read-only threads show pills that cannot toggle and no quick actions', function () {
    var f = bubbleFixture();
    var toggled = [];
    var row = R.row([{ emoji: UP, by: 2, by_name: 'Kimi' }], { viewerId: 1, canReact: false, onToggle: function (e) { toggled.push(e); } });
    assert.eq(R.tools({ canReact: false }), null);
    R.paint(f.bubble, row, null);
    var pill = f.bubble.querySelector('.rx-pill');
    assert.eq(pill.getAttribute('aria-disabled'), 'true');
    assert.eq(pill.getAttribute('aria-label'), UP + ' 1, from Kimi', 'no "press to" hint where pressing does nothing');
    assert.ok(pill.dataset.tip, 'the tooltip still names who reacted');
    pill.click();
    assert.deep(toggled, []);
    assert.eq(getComputedStyle(pill).cursor, 'default');
    assert.eq(f.bubble.querySelector('.msg-tools'), null);
  });

  test('dom reactions: quick actions name their state and show on focus or a tap (.is-tools)', function () {
    var f = bubbleFixture();
    var quick = 0, more = null;
    var tools = R.tools({ canReact: true, mine: false, emoji: UP, onQuick: function () { quick += 1; },
      onMore: function (ev) { more = ev.type; } });
    R.paint(f.bubble, null, tools);
    assert.deep(kids(f.bubble), ['msg-body', 'msg-foot', 'msg-tools'], 'no reactions: tools only, no empty row');
    var q = tools.querySelector('.rx-quick');
    var m = tools.querySelector('.msg-more');
    assert.eq(q.getAttribute('aria-label'), 'React with ' + UP);
    assert.eq(q.getAttribute('aria-pressed'), 'false');
    assert.eq(m.getAttribute('aria-label'), 'Message actions');
    assert.eq(m.getAttribute('aria-haspopup'), 'menu');
    assert.eq(m.getAttribute('aria-expanded'), 'false');
    q.click(); m.click();
    assert.eq(quick, 1);
    assert.eq(more, 'click');
    var mine = R.tools({ canReact: true, mine: true, emoji: UP }).querySelector('.rx-quick');
    assert.eq(mine.getAttribute('aria-label'), 'Remove your ' + UP);
    assert.eq(mine.getAttribute('aria-pressed'), 'true');
    // Hidden until hover, focus or a tap. With a mouse they float on the bubble's edge (pointer-events flips
    // at once, opacity fades); on touch screens they are a row in the bubble that exists only after a tap.
    var touch = matchMedia('(hover: none), (pointer: coarse)').matches;
    function shown() { var cs = getComputedStyle(tools); return cs.display !== 'none' && cs.pointerEvents !== 'none'; }
    assert.ok(!shown(), 'hidden at rest');
    assert.eq(getComputedStyle(tools).position, touch ? 'static' : 'absolute');
    f.msg.classList.add('is-tools');
    assert.ok(shown(), 'a tap on touch screens shows them');
    f.msg.classList.remove('is-tools');
    q.focus();
    assert.ok(shown(), 'keyboard focus inside the message shows them');
    q.blur();
    assert.ok(!shown(), 'hidden again');
  });

  test('dom reactions: repainting keeps focus on the same pill, then on the quick action when it goes', function () {
    var f = bubbleFixture();
    var opts = { viewerId: 1, canReact: true, onToggle: function () {} };
    var one = [{ emoji: UP, by: 1, by_name: 'Owner' }, { emoji: PARTY, by: 2, by_name: 'Kimi' }];
    R.paint(f.bubble, R.row(one, opts), R.tools({ canReact: true, mine: true, emoji: UP }));
    f.bubble.querySelector('.rx-pill[data-emoji="' + UP + '"]').focus();
    // The viewer's toggle lands: UP goes to Kimi only, still a pill.
    var two = [{ emoji: UP, by: 2, by_name: 'Kimi' }, { emoji: PARTY, by: 2, by_name: 'Kimi' }];
    var got = R.paint(f.bubble, R.row(two, opts), R.tools({ canReact: true, mine: false, emoji: UP }));
    assert.eq(document.activeElement, got);
    assert.eq(got.getAttribute('data-emoji'), UP);
    assert.eq(got.getAttribute('aria-pressed'), 'false');
    assert.eq(f.bubble.querySelectorAll('.rx-row').length, 1, 'the row is replaced, never duplicated');
    // The last reaction goes away: no row, and the focus moves to the quick action.
    got = R.paint(f.bubble, null, R.tools({ canReact: true, mine: false, emoji: UP }));
    assert.eq(f.bubble.querySelector('.rx-row'), null);
    assert.eq(document.activeElement, got);
    assert.ok(got.classList.contains('rx-quick'));
    // A toggle from the quick action keeps the focus on it.
    got = R.paint(f.bubble, R.row([{ emoji: UP, by: 1 }], opts), R.tools({ canReact: true, mine: true, emoji: UP }));
    assert.ok(got && got.classList.contains('rx-quick') && document.activeElement === got);
    assert.deep(kids(f.bubble), ['msg-body', 'rx-row', 'msg-foot', 'msg-tools']);
    got.blur();
  });

  test('dom reactions: a read-only message with a menu gets only "Message actions" (Task #17)', function () {
    assert.eq(R.tools({ canReact: false }), null, 'no menu and no reacting: nothing');
    var opened = null;
    var only = R.tools({ canReact: false, menu: true, onMore: function (ev) { opened = ev.type; } });
    assert.deep(Array.prototype.map.call(only.querySelectorAll('button'), function (b) { return b.getAttribute('data-act'); }), ['more']);
    assert.eq(only.querySelector('.msg-more').getAttribute('aria-haspopup'), 'menu');
    only.querySelector('.msg-more').click();
    assert.eq(opened, 'click');
    var both = R.tools({ canReact: true, menu: true, emoji: UP });
    assert.deep(Array.prototype.map.call(both.querySelectorAll('button'), function (b) { return b.getAttribute('data-act'); }), ['react', 'more']);
  });

  test('dom markdown: question cards are programmatically focusable with sequential data-q-index', function () {
    var src = [
      '```lyra-questions',
      JSON.stringify({ title: 'First card', questions: [{ id: 'q1', label: 'Notes?' }] }),
      '```',
      '',
      '```lyra-questions',
      JSON.stringify({ title: 'Second card', questions: [{ id: 'q2', label: 'Choice?', type: 'choice', options: ['A', 'B'] }] }),
      '```',
    ].join('\n');
    var root = document.createElement('div');
    document.body.appendChild(root);
    try {
      M.renderInto(root, src, { questions: function () { return { state: 'active' }; } });
      var cards = root.querySelectorAll('.md-q');
      assert.eq(cards.length, 2);
      assert.eq(cards[0].getAttribute('data-q-index'), '0');
      assert.eq(cards[1].getAttribute('data-q-index'), '1');
      assert.eq(cards[0].getAttribute('tabindex'), '-1');
      assert.eq(cards[1].getAttribute('tabindex'), '-1');
      cards[1].focus();
      assert.eq(document.activeElement, cards[1], 'focus lands on card container, not an input control');
    } finally {
      root.remove();
    }
  });
})();

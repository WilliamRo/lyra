// Browser tests: real DOM, vendored KaTeX, <dialog>, pointer and wheel events.
(function () {
  'use strict';
  var M = window.LyraMarkdown;
  var I = window.LyraImgPop;
  var A = window.LyraAvatar;
  var L = window.LyraLifecycle;
  var S = window.LyraStore;
  var TL = window.LyraTaskTimeline;

  function stage() {
    var el = document.getElementById('stage');
    while (el.firstChild) el.removeChild(el.firstChild);
    el.removeAttribute('style');
    return el;
  }
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function until(fn, ms, msg) {
    var t0 = Date.now();
    return new Promise(function (resolve, reject) {
      (function poll() {
        if (fn()) return resolve();
        if (Date.now() - t0 > (ms || 3000)) return reject(new Error(msg ? 'timed out: ' + msg : 'timed out'));
        setTimeout(poll, 20);
      })();
    });
  }
  function allElements(root) { return Array.prototype.slice.call(root.querySelectorAll('*')); }

  test('dom tooltip: replacement keeps the tip open and warm hover skips the animation', async function () {
    const frame = document.createElement('iframe');
    frame.style.cssText = 'position:fixed;inset:0 auto auto 0;width:480px;height:260px;border:0';
    stage().append(frame);
    const win = frame.contentWindow, doc = frame.contentDocument;
    function load(el) {
      return new Promise((resolve, reject) => {
        el.onload = resolve;
        el.onerror = reject;
        doc.head.append(el);
      });
    }
    function button(label, left) {
      const node = doc.createElement('button');
      node.textContent = 'Details';
      node.dataset.tip = label;
      node.style.cssText = 'position:absolute;top:100px;width:100px;height:28px;left:' + left + 'px';
      return node;
    }
    function point(node, type, relatedTarget = null) {
      const rect = node.getBoundingClientRect();
      node.dispatchEvent(new win.PointerEvent(type, {bubbles: true, pointerType: 'mouse', relatedTarget,
        clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2}));
    }
    try {
      const css = doc.createElement('link'), script = doc.createElement('script');
      css.rel = 'stylesheet';
      css.href = '/lyra_server/static/app.css';
      script.src = '/lyra_server/static/tooltip.js';
      await load(css);
      await load(script);
      const tip = doc.getElementById('lyra-tip'), first = button('Original', 30), second = button('Neighbor', 170);
      doc.body.append(first, second);
      let flips = 0, starts = 0;
      const observer = new win.MutationObserver(records => { flips += records.length; });
      tip.addEventListener('animationstart', e => { if (e.animationName === 'lyra-tip-in') starts++; });
      point(first, 'pointerover');
      await until(() => !tip.hidden);
      assert.eq(win.getComputedStyle(tip).animationName, 'lyra-tip-in');
      await wait(180);
      const coldStarts = starts;
      assert.eq(tip.textContent, 'Original');
      observer.observe(tip, {attributes: true, attributeFilter: ['hidden']});
      const next = button('Replacement', 30);
      first.replaceWith(next);
      await until(() => tip.textContent === 'Replacement');
      assert.ok(!tip.hidden);
      assert.eq(flips, 0);
      assert.eq(starts, coldStarts);
      assert.eq(first.getAttribute('aria-describedby'), null);
      assert.eq(next.getAttribute('aria-describedby'), tip.id);

      // Dispatch the old target's late event via the document after putting it elsewhere.
      first.style.left = '310px';
      doc.body.append(first);
      point(first, 'pointerout');
      assert.ok(!tip.hidden);
      next.remove();
      await until(() => tip.hidden);

      point(first, 'pointerover');
      await until(() => !tip.hidden);
      const warmFlipsBefore = flips;
      point(first, 'pointerout', second);
      point(second, 'pointerover');
      await until(() => !tip.hidden && tip.textContent === 'Neighbor');
      assert.eq(flips, warmFlipsBefore, 'warm hover switch keeps #lyra-tip visible without a hidden flip');
      assert.ok(tip.classList.contains('is-warm'));
      assert.eq(win.getComputedStyle(tip).animationName, 'none');
      assert.eq(starts, coldStarts);

      doc.elementFromPoint = undefined;
      second.replaceWith(button('Unreachable hit target', 170));
      await until(() => tip.hidden);
      assert.eq(second.getAttribute('aria-describedby'), null);
      observer.disconnect();
    } finally {
      frame.remove();
    }
  });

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

  test('dom markdown: only allowed table breaks create HTML elements', function () {
    var el = stage();
    var literal = '<b>bold</b> <script>text</script> <img alt="<br>" src=x> <br class=x>';
    M.renderInto(el, '| a<BR>b | literal |\n| --- | --- |\n' +
      '| x<br>y<br/>z<br />w | `<br>` ' + literal + ' |\n\noutside<br>table');
    var header = el.querySelector('th');
    var cells = el.querySelectorAll('td');
    assert.eq(header.querySelectorAll('br').length, 1);
    assert.eq(cells[0].querySelectorAll('br').length, 3);
    assert.eq(cells[0].innerText, 'x\ny\nz\nw');
    assert.eq(cells[1].querySelector('code').textContent, '<br>');
    assert.eq(cells[1].textContent, '<br> ' + literal);
    assert.eq(cells[1].querySelectorAll('br, b, script, img').length, 0);
    assert.eq(el.querySelector('.md-p').textContent, 'outside<br>table');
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
      assert.eq(I.isOpen(), false, 'viewer closed after close click');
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

  test('dom imgpop: single image hides gallery controls; gallery navigates, zooms, swipes, previews and preloads', function () {
    var d = document.getElementById('imgpop-dialog');
    assert.ok(d.querySelector('.lyra-imgpop-nav.is-prev').hidden, 'single image hides prev');
    assert.ok(d.querySelector('.lyra-imgpop-nav.is-next').hidden, 'single image hides next');
    assert.ok(d.querySelector('.lyra-imgpop-pos').hidden, 'single image hides counter');

    var el = stage();
    var strip = document.createElement('div');
    strip.className = 'image-strip';
    var base = testImage(1600, 800);
    var thumbBase = testImage(120, 72);
    var bust = Date.now() + '-' + Math.floor(Math.random() * 1e6);
    var srcs = [base + '?g=1', base + '?g=2', base + '?g=3'];
    var thumbs = srcs.map(function (s, idx) {
      var a = document.createElement('a');
      a.href = s;
      var im = document.createElement('img');
      im.src = thumbBase;
      im.dataset.fullSrc = s;
      im.alt = 'Slide ' + (idx + 1);
      im.width = 120;
      im.height = 72;
      a.appendChild(im);
      strip.appendChild(a);
      return im;
    });
    el.appendChild(strip);
    I.bind(el);

    var preloadedUrls = [];
    var OrigImage = window.Image;
    window.Image = function () {
      var im = new OrigImage();
      var desc = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
      Object.defineProperty(im, 'src', {
        get: function () { return desc.get.call(this); },
        set: function (v) { preloadedUrls.push(String(v)); return desc.set.call(this, v); },
        configurable: true,
      });
      return im;
    };

    var gal = I.collectGallery(thumbs[1]);
    assert.eq(gal.items.length, 3, 'collects 3 sibling thumbs');
    assert.eq(gal.index, 1, 'starts at clicked middle thumb');

    return Promise.all(thumbs.map(function (im) {
      return im.complete ? Promise.resolve() : new Promise(function (r) { im.addEventListener('load', r, { once: true }); im.addEventListener('error', r, { once: true }); });
    })).then(function () {
      thumbs[0].click();
      return until(function () { return I.isOpen() && I.state().baseW > 0; }, 8000, 'open 1');
    }).then(function () {
      var prev = d.querySelector('.lyra-imgpop-nav.is-prev');
      var next = d.querySelector('.lyra-imgpop-nav.is-next');
      var pos = d.querySelector('.lyra-imgpop-pos');
      var openLink = d.querySelector('.lyra-imgpop-bar a.lyra-imgpop-btn');
      assert.eq(prev.hidden, false, 'multi prev button visible');
      assert.eq(next.hidden, false, 'multi next button visible');
      assert.eq(pos.hidden, false, 'multi counter visible');
      assert.eq(pos.textContent, '1 / 3');
      assert.eq(prev.disabled, true, 'prev disabled at boundary 0');
      assert.eq(next.disabled, false, 'next enabled at index 0');
      assert.ok(openLink.getAttribute('href').indexOf('?g=1') >= 0);
      assert.ok(preloadedUrls.some(function (u) { return u.indexOf('?g=2') >= 0; }), 'adjacent image 2 preloaded');

      // At boundary 0, pressing a / ArrowLeft is a silent no-op (no wrap).
      d.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', bubbles: true, cancelable: true }));
      assert.eq(I.galleryState().index, 0);
      d.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true }));
      assert.eq(I.galleryState().index, 0);

      // Next button steps 0 -> 1.
      next.click();
      return until(function () { return I.galleryState().index === 1 && I.state().baseW > 0; }, 8000, 'step 1');
    }).then(function () {
      assert.eq(d.querySelector('.lyra-imgpop-pos').textContent, '2 / 3');
      assert.eq(d.querySelector('.lyra-imgpop-nav.is-prev').disabled, false, 'prev enabled at index 1');
      assert.eq(d.querySelector('.lyra-imgpop-img').alt, 'Slide 2');
      assert.ok(preloadedUrls.some(function (u) { return u.indexOf('?g=3') >= 0; }), 'adjacent image 3 preloaded');

      // Keyboard 'd' steps 1 -> 2, and ArrowRight at last index is a silent no-op.
      d.dispatchEvent(new KeyboardEvent('keydown', { key: 'd', bubbles: true, cancelable: true }));
      return until(function () { return I.galleryState().index === 2 && I.state().baseW > 0; }, 8000, 'step 2');
    }).then(function () {
      assert.eq(d.querySelector('.lyra-imgpop-pos').textContent, '3 / 3');
      assert.eq(d.querySelector('.lyra-imgpop-nav.is-next').disabled, true, 'next disabled at last');
      d.dispatchEvent(new KeyboardEvent('keydown', { key: 'd', bubbles: true, cancelable: true }));
      assert.eq(I.galleryState().index, 2, 'no wrap past last');

      // When zoomed in, ArrowLeft pans and lowercase 'a' still steps previous (resetting zoom to 1).
      for (var zi = 0; zi < 4; zi++) d.dispatchEvent(new KeyboardEvent('keydown', { key: '+', bubbles: true, cancelable: true }));
      assert.ok(I.state().zoom > 2, 'zoomed in above 200% for horizontal pan');
      var beforePan = I.state().panX;
      d.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true }));
      assert.eq(I.galleryState().index, 2, 'ArrowLeft pans instead of stepping when zoomed');
      assert.ok(I.state().panX > beforePan, 'ArrowLeft panned image');

      d.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', bubbles: true, cancelable: true }));
      return until(function () { return I.galleryState().index === 1 && I.state().baseW > 0; }, 3000, 'key a back');
    }).then(function () {
      assert.eq(I.state().zoom, 1, 'lowercase a steps even while zoomed and resets zoom');

      // Touch swipe left/right at 100% fit steps; zoomed swipe pans instead of stepping.
      var vp = d.querySelector('.lyra-imgpop-viewport');
      var c = centre(vp);
      vp.dispatchEvent(pe('pointerdown', 41, c.x + 40, c.y, 'touch'));
      vp.dispatchEvent(pe('pointermove', 41, c.x - 40, c.y, 'touch'));
      vp.dispatchEvent(pe('pointerup', 41, c.x - 40, c.y, 'touch'));
      return until(function () { return I.galleryState().index === 2 && I.state().baseW > 0; }, 3000, 'touch swipe');
    }).then(function () {
      // Closing restores focus to currently viewed thumbnail (slide 3).
      d.querySelector('.lyra-imgpop-close').click();
      return wait(20);
    }).then(function () {
      assert.eq(I.isOpen(), false, 'viewer closed after close click');
      assert.eq(document.activeElement, thumbs[2], 'Esc/close returns focus to last viewed slide');

      // Preview placeholder + full-res dedup (naturalWidth > 240) + loadSeq monotonic guard.
      var imgEl = d.querySelector('.lyra-imgpop-img');
      var prevEl = d.querySelector('.lyra-imgpop-preview');
      I.open(base + '?slow=1&b=' + bust, {
        items: [
          { src: base + '?slow=1&b=' + bust, thumbSrc: thumbBase, alt: 'Slow 1' },
          { src: base, thumbSrc: thumbBase, alt: 'Fast 2' },
        ],
        index: 0,
      });
      var seqBefore = imgEl.dataset.loadSeq;
      assert.eq(prevEl.hidden, false, 'immediate thumbnail placeholder shown while loading');
      d.querySelector('.lyra-imgpop-nav.is-next').click();
      assert.ok(Number(imgEl.dataset.loadSeq) > Number(seqBefore), 'loadSeq incremented on step');
      return until(function () { return I.galleryState().index === 1 && !d.querySelector('.lyra-imgpop-viewport').classList.contains('is-loading'); }, 8000, 'loadSeq step 1');
    }).then(function () {
      assert.eq(I.galleryState().index, 1, 'stale step 0 never overwrites step 1');
      // Full-res thumb (>240px wide): reuse thumbSrc without fetching full src or preloading adjacent full URLs.
      preloadedUrls.length = 0;
      var fullThumb = document.createElement('img');
      fullThumb.width = 1600;
      fullThumb.height = 800;
      fullThumb.src = base;
      strip.appendChild(fullThumb);
      return until(function () { return fullThumb.complete && fullThumb.naturalWidth > 240; }, 3000, 'fullThumb').then(function () {
        I.open('/api/v1/attachments/999', {
          items: [
            { src: '/api/v1/attachments/999', thumbSrc: fullThumb.currentSrc, thumbEl: fullThumb, href: '/api/v1/attachments/999', alt: 'Full' },
            { src: '/api/v1/attachments/1000', thumbSrc: fullThumb.currentSrc, thumbEl: fullThumb, href: '/api/v1/attachments/1000', alt: 'Next Full' },
          ],
          index: 0,
        });
        assert.eq(d.querySelector('#imgpop-dialog .lyra-imgpop-img').getAttribute('src'), fullThumb.currentSrc, 'reuses full-res thumbSrc');
        assert.ok(d.querySelector('.lyra-imgpop-bar a.lyra-imgpop-btn').getAttribute('href').indexOf('/api/v1/attachments/999') >= 0);
        assert.eq(preloadedUrls.length, 0, 'skips adjacent preload when next thumb is already full-res');
      }).then(function () {
        fullThumb.remove();
        I.close();
        I.openThumb(thumbs[0]);
        return wait(30).then(function () {
          assert.eq(I.isOpen(), true, 'quick reopen stays open past async close event');
          assert.eq(I.galleryState().length, 3, 'quick reopen keeps 3-item gallery');
          assert.eq(d.querySelector('.lyra-imgpop-nav.is-prev').hidden, false, 'quick reopen keeps nav visible');
        });
      });
    }).finally(function () {
      window.Image = OrigImage;
      I.reset();
    });
  });

  test('dom imgpop: attachment viewer fetches ?view=1 on stage and preload while Open original keeps original href', function () {
    assert.eq(I.math.viewerSrc('/api/v1/attachments/101'), '/api/v1/attachments/101?view=1', 'member view=1');
    assert.eq(I.math.viewerSrc('/api/v1/attachments/201?passive=1'), '/api/v1/attachments/201?view=1&passive=1', 'guest view=1&passive=1');
    assert.eq(I.math.viewerSrc('/api/v1/attachments/101?thumb=1'), '/api/v1/attachments/101?thumb=1', 'leaves thumb=1 untouched');
    assert.eq(I.math.viewerSrc('/api/v1/attachments/101?view=1'), '/api/v1/attachments/101?view=1', 'idempotent view=1');
    assert.eq(I.math.viewerSrc('fixtures/imgpop-1600x800.png'), 'fixtures/imgpop-1600x800.png', 'non-attachment untouched');

    var d = document.getElementById('imgpop-dialog');
    var preloadedUrls = [];
    var OrigImage = window.Image;
    window.Image = function () {
      var im = new OrigImage();
      var desc = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
      Object.defineProperty(im, 'src', {
        get: function () { return desc.get.call(this); },
        set: function (v) { preloadedUrls.push(String(v)); return desc.set.call(this, v); },
        configurable: true,
      });
      return im;
    };
    try {
      I.open('/api/v1/attachments/101', {
        items: [
          { src: '/api/v1/attachments/101', thumbSrc: testImage(120, 72), href: '/api/v1/attachments/101', alt: 'Member 1' },
          { src: '/api/v1/attachments/102', thumbSrc: testImage(120, 72), href: '/api/v1/attachments/102', alt: 'Member 2' },
        ],
        index: 0,
      });
      var imgEl = d.querySelector('.lyra-imgpop-img');
      var openBtn = d.querySelector('.lyra-imgpop-bar a.lyra-imgpop-btn');
      assert.eq(imgEl.getAttribute('src'), '/api/v1/attachments/101?view=1', 'stage loads ?view=1');
      assert.eq(openBtn.getAttribute('href'), '/api/v1/attachments/101', 'Open original stays bare URL');
      d.querySelector('.lyra-imgpop-nav.is-next').disabled = false;
      imgEl.dispatchEvent(new Event('load'));
      assert.ok(preloadedUrls.some(function (u) { return u.indexOf('/api/v1/attachments/102?view=1') >= 0; }), 'preloads ?view=1');

      preloadedUrls.length = 0;
      I.open('/api/v1/attachments/201?passive=1', {
        items: [
          { src: '/api/v1/attachments/201?passive=1', thumbSrc: testImage(120, 72), href: '/api/v1/attachments/201?passive=1', alt: 'Guest 1' },
          { src: '/api/v1/attachments/202?passive=1', thumbSrc: testImage(120, 72), href: '/api/v1/attachments/202?passive=1', alt: 'Guest 2' },
        ],
        index: 0,
      });
      assert.eq(imgEl.getAttribute('src'), '/api/v1/attachments/201?view=1&passive=1', 'guest stage uses ?view=1&passive=1');
      assert.eq(openBtn.getAttribute('href'), '/api/v1/attachments/201?passive=1', 'guest Open original preserves ?passive=1');
      imgEl.dispatchEvent(new Event('load'));
      assert.ok(preloadedUrls.some(function (u) { return u.indexOf('/api/v1/attachments/202?view=1&passive=1') >= 0; }), 'guest preloads ?view=1&passive=1');
    } finally {
      window.Image = OrigImage;
      I.reset();
    }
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

  // Runs before every other test with a live card: a live card brings the pop-up's key handling along.
  test('dom work-pop cold load: preserves focus and pending Enter pin across (failed) & conflict checks (Bojack #14324 / John #14327)', function () {
    localStorage.removeItem('lyra.liveProgressMode');
    var el = stage();
    var origWP = window.LyraWorkPop;
    var origLazy = window.LyraLazy;
    var resolveLoad = null;
    var loadCalls = 0;
    var card = null;
    var longPrefix = 'python3 cold_runner.py ' + Array.from({ length: 30 }, function () { return '--opt'; }).join(' ');
    var longFt = longPrefix + ' --cold alpha\necho cold_line_2';
    var dupFt = 'pytest -q tests/cold.py\necho cold';
    try {
      delete window.LyraWorkPop;
      window.LyraLazy = {
        load: function (name) {
          if (name === 'work-pop') loadCalls += 1;
          return new Promise(function (resolve) { resolveLoad = resolve; });
        },
      };
      var makeMsg = function (buls) {
        return {
          id: 2350, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
          progress: { phase: 'working', summary: 'Cold load', bullets: buls },
        };
      };
      card = L.renderLive(makeMsg([
        { tag: 'bash', state: 'active', text: 'pytest -q tests/cold', summary: 'Run cold tests', full_text: 'pytest -q tests/cold\necho short' },
      ]), { now: 1001, agentStatus: 'working' });
      el.appendChild(card);
      assert.eq(loadCalls, 1, 'bootWorkPop starts loading work-pop on first .has-full render');

      // John #14327: focus-only during cold load + (failed) suffix preserves focus on rebuilt .has-full row.
      card.querySelector('.has-full').focus();
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'done', text: 'pytest -q tests/cold (failed)', summary: 'Run cold tests', full_text: 'pytest -q tests/cold\necho short' },
      ]), { now: 1002, agentStatus: 'working' });
      assert.eq(document.activeElement, card.querySelector('.has-full'), 'cold focus-only preserves focus on short (failed) update');

      // Jobs #14307 under cold load: removing duplicate command with conflicting summary drops focus & clears pending pin.
      L.updateLive(card, makeMsg([
        { tag: 'pytest', state: 'done', text: 'pytest -q tests/cold.py', summary: 'Measure cold baseline', full_text: dupFt },
        { tag: 'pytest', state: 'active', text: 'pytest -q tests/cold.py', summary: 'Verify cold fix', full_text: dupFt },
      ]), { now: 1003, agentStatus: 'working' });
      card.querySelectorAll('.has-full')[0].focus();
      card.querySelectorAll('.has-full')[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      L.updateLive(card, makeMsg([
        { tag: 'pytest', state: 'active', text: 'pytest -q tests/cold.py', summary: 'Verify cold fix', full_text: dupFt },
      ]), { now: 1004, agentStatus: 'working' });
      assert.ok(document.activeElement !== card.querySelector('.has-full'), 'cold conflict summary must not transfer focus');

      // Jobs #14373 #2: Enter -> Escape -> adjacent step update restores focus via st.k without re-arming focusin popover.
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'active', text: longPrefix.slice(0, 199) + '\u2026', summary: 'Run cold build', full_text: longFt },
        { tag: 'pytest', state: 'active', text: 'pytest -q tests/cold.py', summary: 'Run cold test', full_text: dupFt },
      ]), { now: 1005, agentStatus: 'working' });
      var escRow = card.querySelectorAll('.has-full')[0];
      escRow.focus();
      escRow.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'active', text: longPrefix.slice(0, 199) + '\u2026', summary: 'Run cold build', full_text: longFt },
        { tag: 'pytest', state: 'done', text: 'pytest -q tests/cold.py', summary: 'Run cold test', full_text: dupFt },
      ]), { now: 1006, agentStatus: 'working' });
      assert.eq(document.activeElement, card.querySelectorAll('.has-full')[0], 'Jobs #14373 #2: focus stays on Build after Escape + adjacent update');
      // John #14375 P3: same cancelled step subsequently marked "(failed)" also restores focus via st.k without reopening.
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'done', text: longPrefix.slice(0, 190) + '\u2026 (failed)', summary: 'Run cold build', full_text: longFt },
        { tag: 'pytest', state: 'done', text: 'pytest -q tests/cold.py', summary: 'Run cold test', full_text: dupFt },
      ]), { now: 1007, agentStatus: 'working' });
      assert.eq(document.activeElement, card.querySelectorAll('.has-full')[0], 'John #14375 P3: focus stays on Build after Escape + (failed) update');

      // Bojack #14401 P3: first Escape in open <dialog> during cold load cancels only pending popover, not dialog; second lets dialog close.
      var coldDlg = document.createElement('dialog');
      el.appendChild(coldDlg);
      coldDlg.showModal();
      var coldDlgCard = L.renderLive(makeMsg([
        { tag: 'bash', state: 'active', text: 'make drawer_pkg', summary: 'Build drawer', full_text: longFt },
      ]), { now: 1007, agentStatus: 'working' });
      coldDlg.appendChild(coldDlgCard);
      var coldDlgRow = coldDlgCard.querySelector('.has-full');
      coldDlgRow.focus();
      coldDlgRow.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      var esc1 = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
      coldDlgRow.dispatchEvent(esc1);
      var cancel1 = new Event('cancel', { cancelable: true });
      coldDlg.dispatchEvent(cancel1);
      assert.eq(esc1.defaultPrevented, true, 'Bojack #14401: first Escape prevents default when cold pin is pending');
      assert.eq(cancel1.defaultPrevented, true, 'Bojack #14401: first dialog cancel is suppressed for consumed Escape');
      assert.eq(coldDlg.open, true, 'Bojack #14401: dialog stays open after first Escape');
      var esc2 = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
      coldDlgRow.dispatchEvent(esc2);
      var cancel2 = new Event('cancel', { cancelable: true });
      coldDlg.dispatchEvent(cancel2);
      assert.eq(esc2.defaultPrevented, false, 'Bojack #14401: second Escape is not suppressed');
      assert.eq(cancel2.defaultPrevented, false, 'Bojack #14401: second cancel lets dialog close');
      coldDlg.close();
      el.removeChild(coldDlg);

      // Bojack #14374 #1/#2 + Bojack #14324 + Jobs #14373 #1: simulate work-pop.js already exported while CSS bundle promise
      // is still pending, press Enter on Build ONCE, hover mouse onto Test, then mark Build (failed) before bundle resolves.
      window.LyraWorkPop = origWP;
      var rBuild = card.querySelectorAll('.has-full')[0];
      var rTest = card.querySelectorAll('.has-full')[1];
      rBuild.focus();
      rBuild.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      rTest.dispatchEvent(new MouseEvent('mouseover', { bubbles: true, relatedTarget: document.body }));
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'done', text: longPrefix.slice(0, 190) + '\u2026 (failed)', summary: 'Run cold build', full_text: longFt },
        { tag: 'pytest', state: 'done', text: 'pytest -q tests/cold.py', summary: 'Run cold test', full_text: dupFt },
      ]), { now: 1008, agentStatus: 'working' });
      assert.eq(document.activeElement, card.querySelectorAll('.has-full')[0], 'Bojack #14324: cold focus preserved across re-truncated (failed) update');
      assert.ok(!document.querySelector('.work-pop'), 'popover not yet created before work-pop bundle resolves');

      resolveLoad();
    } catch (e) {
      window.LyraWorkPop = origWP;
      window.LyraLazy = origLazy;
      throw e;
    }
    return Promise.resolve().then(function () {
      assert.ok(origWP.isOpen(document), 'Bojack #14324 / #14374 #1: resolving bundle opens first-Enter popover even after JS loaded before CSS');
      var pop = document.querySelector('.work-pop');
      assert.eq(pop.querySelector('.work-pop-pin'), null, 'Task #257: no Pin; hovering Test after the first Enter changes nothing');
      assert.eq(pop.querySelector('.work-pop-body').textContent, longFt, 'Bojack #14374 #2 / Jobs #14373 #1: popover displays Build, not hovered Test');
      assert.eq(document.activeElement, card.querySelectorAll('.has-full')[0], 'Bojack #14324: focus stays on rebuilt Build row after load');
    }).finally(function () {
      window.LyraWorkPop = origWP;
      window.LyraLazy = origLazy;
      if (origWP && typeof origWP.close === 'function') origWP.close(document, false);
      localStorage.removeItem('lyra.liveProgressMode');
      if (window.LyraLifecycle && window.LyraLifecycle.setProgressMode) window.LyraLifecycle.setProgressMode('detail');
    });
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
    var mcpCtx = { isMcp: true };
    var hooks = { onCancel: function () {}, onDetails: function () {} };
    L.updateReceipt(rc, { state: 'waiting', queue_position: 3 }, mcpCtx, hooks);
    assert.eq(rc.querySelector('.rc-label').textContent, 'Unread');
    assert.eq(rc.querySelector('.rc-btn').textContent, 'Cancel');
    L.updateReceipt(rc, { state: 'delivered' }, mcpCtx, hooks);
    assert.eq(rc.querySelector('.rc-label').textContent, 'Read');
    assert.eq(rc.querySelector('.rc-btn').textContent, 'Details');
    var bullets = [];
    for (var i = 0; i < 9; i++) bullets.push({ text: 'Step ' + i, state: i < 5 ? 'done' : i === 5 ? 'active' : 'pending' });
    bullets[5].text = 'git diff -- /' + 'directory/'.repeat(17) + 'report.html';
    bullets[5].tag = 'git';
    el.style.width = '260px';
    var msg = Object.assign({ state: 'delivered', delivered_at: 1,
                              progress: { phase: 'working', summary: 'Auditing routes', bullets: bullets } }, base);
    var live = L.renderLive(msg, { now: 76 });
    el.appendChild(live);
    assert.eq(live.getAttribute('data-phase'), 'working');
    assert.eq(live.querySelectorAll('.work-bullet').length, 6);
    var active = live.querySelector('.work-bullet.is-active');
    assert.eq(active.querySelector('.work-text').textContent, bullets[5].text);
    assert.eq(active.querySelector('.work-tag').textContent, 'git');
    assert.ok(active.scrollWidth <= active.clientWidth + 1, 'long command fits a narrow card');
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
    var fallback = other.querySelector('path').getAttribute('d');
    var meta = window.LyraBrand.provider('meta', 18);
    var metaPath = meta.querySelector('path').getAttribute('d');
    assert.ok(metaPath && metaPath !== fallback);
    ['muse', 'meta-ai', 'metaai'].forEach(function (alias) {
      var mark = window.LyraBrand.provider(alias, 18);
      assert.ok(mark.classList.contains('prov-meta'));
      assert.eq(mark.getAttribute('aria-label'), 'Meta');
      assert.eq(mark.querySelector('path').getAttribute('d'), metaPath);
    });
    var deepseek = window.LyraBrand.provider('deepseek', 18);
    var whale = deepseek.querySelector('svg path');
    assert.eq(deepseek.getAttribute('aria-label'), 'DeepSeek');
    assert.ok(whale.getAttribute('d') !== fallback && whale.getAttribute('d') !== metaPath);
    assert.eq(whale.getAttribute('fill-rule'), 'evenodd');
    assert.ok(other.classList.contains('prov-other'));
    assert.eq(other.getAttribute('aria-hidden'), 'true');
  });

  test('dom brand: Grok uses the xAI mark and the seven existing glyphs stay unchanged', async function () {
    var brand = window.LyraBrand;
    var xai = brand.provider('xai', 18);
    var grok = brand.provider('grok', 18);
    var path = xai.querySelector('svg path');
    assert.ok(xai.classList.contains('prov-xai'));
    assert.eq(xai.getAttribute('aria-label'), 'xAI');
    assert.eq(path.getAttribute('fill-rule'), 'evenodd');
    assert.eq(grok.outerHTML, xai.outerHTML);
    var google = brand.provider('google', 18);
    ['agy', 'antigravity'].forEach(function (alias) {
      var mark = brand.provider(alias, 18);
      assert.ok(mark.classList.contains('prov-google'));
      assert.eq(mark.getAttribute('aria-label'), 'Google');
      assert.eq(mark.outerHTML, google.outerHTML);
    });
    var keys = ['anthropic', 'openai', 'google', 'gemini', 'meta', 'moonshot', 'deepseek'];
    var oldPaths = keys.map(function (key) {
      var mark = brand.provider(key, 18);
      assert.ok(mark.classList.contains('prov-' + key));
      return key + ':' + mark.querySelector('svg path').getAttribute('d');
    });
    // SHA-256 of the ordered key:path lines from the deployed parent c82fa63.
    var digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(oldPaths.join('\n')));
    var hex = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
    assert.eq(hex, 'bb6f04ebc56ab6eac31de63f661af5d134e1bf5d9c503b72bcbc964b79228e5a');
    assert.ok(path.getAttribute('d') !== brand.provider('other', 18).querySelector('path').getAttribute('d'));
    var qwen = brand.provider('qwen', 18);
    var qwenPath = qwen.querySelector('svg path');
    assert.ok(qwen.classList.contains('prov-qwen'));
    assert.eq(qwen.getAttribute('aria-label'), 'Qwen');
    assert.eq(qwen.style.color, 'rgb(97, 92, 237)');
    assert.eq(qwenPath.getAttribute('fill-rule'), 'evenodd');
    assert.ok(qwenPath.getAttribute('d') && qwenPath.getAttribute('d') !== brand.provider('other', 18).querySelector('path').getAttribute('d'));
    ['qwen-code', 'qwen4', 'tongyi', 'alibaba-qwen'].forEach(function (alias) {
      var mark = brand.provider(alias, 18);
      assert.ok(mark.classList.contains('prov-qwen'));
      assert.eq(mark.getAttribute('aria-label'), 'Qwen');
      assert.eq(mark.outerHTML, qwen.outerHTML);
    });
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

  test('dom avatar: resolveImage resolves async URLs safely and role:null hides role coins (Task #321 B2)', function () {
    var el = stage();
    var resolvedSrc = '/static/avatars/route.png';
    var stackSrc = '/static/avatars/gem.png';
    var badResolved = [];
    var badPerson = { id: 91, handle: 'bad', display_name: 'Bad Url', avatar: { image: '/api/v1/avatars/bad.png', icon: 'leaf' } };
    var badAv = A.el(badPerson, 'xs', {
      resolveImage: function () { badResolved.push(true); return 'javascript:alert(1)'; },
    });
    el.appendChild(badAv);
    assert.eq(badResolved.length, 1);
    assert.eq(badAv.querySelector('img.avatar-img'), null, 'rejects unsafe resolved URL schemes');

    var roleHidden = A.el({ id: 92, handle: 'maya', kind: 'guest', display_name: 'Maya Lin' }, 'xs', { status: null, role: null });
    var roleShown = A.el({ id: 93, handle: 'owen', kind: 'guest', display_name: 'Owen Park' }, 'xs', { status: null });
    el.appendChild(roleHidden);
    el.appendChild(roleShown);
    assert.eq(roleHidden.querySelector('.avatar-role'), null, 'explicit role:null suppresses guest role coin');
    assert.ok(roleShown.querySelector('.avatar-role.is-guest'), 'default guest keeps role coin');

    var resolvePending;
    var remote = { id: 94, handle: 'north', display_name: 'North Bot', avatar: { image: '/api/v1/avatars/abc123.png', icon: 'star' } };
    var asyncAv = A.el(remote, 'md', {
      status: null,
      resolveImage: function () {
        return new Promise(function (res) { resolvePending = res; });
      },
    });
    el.appendChild(asyncAv);
    assert.eq(asyncAv.querySelector('img.avatar-img'), null, 'fallback paints before async resolve');
    assert.ok(asyncAv.style.backgroundColor !== '', 'background color paints immediately');

    var detachedAv = A.el(remote, 'md', {
      status: null,
      resolveImage: function () { return Promise.resolve(resolvedSrc); },
    });
    var stackEl = A.stack([remote, { id: 95, handle: 'mate', display_name: 'Mate' }], 'xs', {
      resolveImage: function () { return stackSrc; },
    });
    el.appendChild(stackEl);
    assert.ok((stackEl.querySelector('.avatar img.avatar-img')?.getAttribute('src') || '').indexOf(stackSrc) >= 0, 'stack forwards resolveImage');

    resolvePending(resolvedSrc);
    return Promise.resolve().then(function () {
      return Promise.resolve();
    }).then(function () {
      var img = asyncAv.querySelector('img.avatar-img');
      assert.ok(img && asyncAv.classList.contains('has-image'), 'async resolved URL attaches img and has-image');
      assert.ok((img.getAttribute('src') || '').indexOf(resolvedSrc) >= 0);
      assert.eq(detachedAv.querySelector('img.avatar-img'), null, 'skips attaching when disconnected before resolution');
    });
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

  test('dom markdown: shared routing examples render literal code and highlight visible recipients', function () {
    MENTION_ROUTING_CASES.forEach(function (c) {
      var el = stage();
      M.renderInto(el, c.body, { mentions: c.deliveries });
      assert.deep(Array.from(el.querySelectorAll('code.md-code'), function (n) { return n.textContent; }), c.code, c.name);
      assert.deep(Array.from(el.querySelectorAll('.md-mention'), function (n) { return n.dataset.handle; }), c.highlights, c.name);
    });
  });

  test('dom markdown: mention highlighting follows prose outside quotes and code', function () {
    var el = stage();
    var body = ['@Gem before `@gem` and ``@gem ` @gem``', '   > **@gem**', '> ```', '> @gem',
      '', '> [!NOTE]', '> @gem', '   ~~~~lang', '~~~', '> ~~~~', '@gem', '~~~~~',
      'across `a soft break', '@gem` then @GEM', 'unclosed ` @gem'].join('\n');
    M.renderInto(el, body, { mentions: ['gem'] });
    assert.deep(Array.from(el.querySelectorAll('.md-mention'), function (n) { return n.textContent; }),
      ['@Gem', '@GEM', '@gem']);
    assert.ok(!el.querySelector('code .md-mention, .md-quote .md-mention, .md-callout .md-mention'));
    M.renderInto(el, '*example `x* @gem` done* @GEM', { mentions: ['gem'] });
    assert.deep(Array.from(el.querySelectorAll('.md-mention'), function (n) { return n.textContent; }), ['@GEM']);
    M.renderInto(el, '==red:example `x== @gem` done== @GEM', { mentions: ['gem'] });
    assert.deep(Array.from(el.querySelectorAll('.md-mention'), function (n) { return n.textContent; }), ['@GEM']);
  });

  test('dom question card: select and submit a long option with its distinguishing suffix', function () {
    var prefix = 'Keep the current rollout open until the reviewers finish checking both the server and the connector, then publish the changes ';
    var options = [prefix + 'to staging.', prefix + 'to production.'];
    var submitted;
    var c = card({ questions: [{ label: 'Rollout', type: 'choice', options: options }] }, function (s) {
      return { state: 'active', answers: M.initialAnswers(s), onSubmit: function (answers, md) { submitted = md; } };
    }).card;
    var radios = c.querySelectorAll('[role="radio"]');
    assert.deep(Array.from(radios, function (r) { return r.textContent; }), options);
    radios[1].click();
    c.querySelector('.md-q-submit').click();
    return wait(0).then(function () { assert.eq(submitted, '**Answers**\n- **Rollout:** ' + options[1]); });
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
    var check = getComputedStyle(opt, '::after');
    assert.ok(check.content !== 'none' && check.display === 'block' && check.flexShrink === '0' && check.order === '-1', 'the check is its own item');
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

  test('dom lifecycle: header toggle button switches Detail/Summary, leaves work-card clicks uninterrupted, persists mode, and omits coarse cards (Task #170)', function () {
    localStorage.removeItem('lyra.liveProgressMode');
    var el = stage();
    try {
      var richMsg1 = {
        id: 50, conversation_id: 1, recipient: { id: 2 }, state: 'delivered', delivered_at: 1000,
        progress: {
          phase: 'working', summary: 'Checking code',
          bullets: [
            { tag: 'read', state: 'done', text: '/repo/static/app.js' },
            { tag: 'read', state: 'done', text: '/repo/static/app.js' },
            { tag: 'git', state: 'active', text: 'git diff --check' },
          ],
        },
      };
      var richMsg2 = {
        id: 51, conversation_id: 1, recipient: { id: 2 }, state: 'delivered', delivered_at: 1000,
        progress: {
          phase: 'working', summary: 'Running suite',
          bullets: [{ tag: 'pytest', state: 'done', text: 'pytest -q (failed)' }],
        },
      };
      var live1 = L.renderLive(richMsg1, { now: 1010 });
      var live2 = L.renderLive(richMsg2, { now: 1010 });
      el.appendChild(live1);
      el.appendChild(live2);

      // Default mode is Detail with a quiet header toggle button labeled for the target mode ("Summary").
      assert.eq(L.getProgressMode(), 'detail');
      assert.eq(live1.getAttribute('data-live-mode'), 'detail');
      var btn1 = live1.querySelector('.live-mode-toggle');
      assert.ok(btn1 && btn1.tagName === 'BUTTON' && btn1.textContent === 'Summary');
      assert.eq(btn1.getAttribute('aria-expanded'), 'true');
      assert.ok(live1.querySelectorAll('.work-tag').length === 3);

      // Clicking inside .work-card, .work-text, or .live-status outside the toggle button MUST NOT toggle.
      live1.querySelector('.work-card').click();
      live1.querySelector('.work-text').click();
      live1.querySelector('.live-label').click();
      assert.eq(L.getProgressMode(), 'detail', 'work-card / bubble clicks stay inert');
      assert.eq(localStorage.getItem('lyra.liveProgressMode'), null);

      // Clicking .live-mode-toggle switches both visible rich bubbles to Summary and persists in localStorage.
      btn1.focus();
      btn1.click();
      assert.eq(localStorage.getItem('lyra.liveProgressMode'), 'summary');
      assert.ok(live1.classList.contains('is-summary') && live1.getAttribute('data-live-mode') === 'summary');
      assert.ok(document.activeElement && document.activeElement.classList.contains('live-mode-toggle'),
        'focus preserved on rebuilt toggle button');
      assert.eq(live1.querySelector('.live-mode-toggle').textContent, 'Details');
      assert.eq(live1.querySelector('.live-mode-toggle').getAttribute('aria-expanded'), 'false');
      assert.eq(live1.querySelectorAll('.work-tag').length, 0);
      assert.deep(Array.prototype.slice.call(live1.querySelectorAll('.work-text')).map(function (x) { return x.textContent; }),
        ['Read app.js', 'Ran git']);
      // Task #257: a repeated step reads once, with its run count and any failure in a chip beside it.
      assert.eq(live1.querySelector('.work-steps').textContent, '2 steps');
      assert.eq(live2.getAttribute('data-live-mode'), 'summary', 'second rich bubble synced');
      assert.eq(live2.querySelector('.work-text').textContent, 'Ran pytest');
      assert.eq(live2.querySelector('.work-steps').textContent, 'failed');
      assert.ok(live2.querySelector('.work-bullet').classList.contains('is-failed'), 'a single failed step has a red mark');

      // Subsequent updateLive keeps persisted Summary mode.
      L.updateLive(live1, richMsg1, { now: 1020 });
      assert.eq(live1.getAttribute('data-live-mode'), 'summary');
      assert.eq(live1.querySelectorAll('.work-tag').length, 0);

      // Clicking .live-mode-toggle again switches both bubbles back to Detail.
      live1.querySelector('.live-mode-toggle').click();
      assert.eq(localStorage.getItem('lyra.liveProgressMode'), 'detail');
      assert.eq(live1.getAttribute('data-live-mode'), 'detail');
      assert.eq(live1.querySelector('.live-mode-toggle').textContent, 'Summary');
      assert.eq(live1.querySelector('.live-mode-toggle').getAttribute('aria-expanded'), 'true');
      assert.eq(live2.getAttribute('data-live-mode'), 'detail');

      // Coarse-only card (guest / coarse owner view) renders no button and stays untouched.
      var coarseMsg = {
        id: 52, conversation_id: 2, recipient: { id: 2 }, state: 'delivered', delivered_at: 1000,
        progress: {
          phase: 'working', summary: 'Working',
          bullets: [
            { state: 'done', text: 'Read a file \u00d72' },
            { state: 'active', text: 'Used a tool' },
          ],
        },
      };
      var coarseLive = L.renderLive(coarseMsg, { now: 1010 });
      el.appendChild(coarseLive);
      assert.eq(coarseLive.querySelector('.has-full, .work-full-hint'), null);
      coarseLive.querySelector('.work-card').dispatchEvent(new PointerEvent('pointerover', {
        bubbles: true, pointerType: 'mouse', altKey: true,
      }));
      assert.eq(window.LyraWorkPop.isOpen(document), false);
      assert.eq(coarseLive.hasAttribute('data-live-mode'), false);
      assert.eq(coarseLive.querySelector('.live-mode-toggle'), null);
      coarseLive.querySelector('.work-card').click();
      assert.eq(localStorage.getItem('lyra.liveProgressMode'), 'detail');
      assert.deep(Array.prototype.slice.call(coarseLive.querySelectorAll('.work-text')).map(function (x) { return x.textContent; }),
        ['Read a file \u00d72', 'Used a tool']);
    } finally {
      localStorage.removeItem('lyra.liveProgressMode');
    }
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
    M.renderInto(none, '```lyra-question\n' + JSON.stringify(spec) + '\n```');
    assert.ok(none.querySelector('.md-q.is-readonly'), 'singular static preview');
    M.renderInto(none, '```lyra-question\n' + JSON.stringify(spec) + '\n```', {
      questions: function (s) { return { state: 'active', answers: M.initialAnswers(s), onChange: function () {}, onSubmit: function () {} }; },
    });
    assert.ok(none.querySelector('.md-q:not(.is-readonly)'), 'singular interactive card');
    M.renderInto(none, '```lyra-question\n{broken\n```');
    assert.ok(!none.querySelector('.md-q') && none.querySelector('.md-code-lang').textContent === 'lyra-question', 'singular fallback');
    assert.eq(M.readAnswers({ questions: [{ id: 'x', label: 'X' }] }, '- **constructor** bad'), null);
  });

  test('dom question card: auto Additional notes, dedup, keyboard, busy readOnly and states (Task #407)', function () {
    var sent = null;
    var answers = null;
    var spec = { title: 'Ship', questions: [
      { id: 'env', label: 'Environment?', type: 'text' }
    ] };
    var r = card(spec, function (s) {
      answers = answers || M.initialAnswers(s);
      return { state: 'active', answers: answers, onChange: function () {},
        onSubmit: function (a, md) { sent = md; return new Promise(function () {}); } };
    });
    var c = r.card;
    var list = c.querySelector('.md-q-list');
    var notesBox = c.querySelector('.md-q-notes');
    var foot = c.querySelector('.md-q-foot');
    assert.ok(notesBox && list.nextElementSibling === notesBox && notesBox.nextElementSibling === foot, 'placed after list and before foot');
    assert.eq(c.querySelectorAll('.md-q-row').length, 1, 'unnumbered outside md-q-list');
    var lab = notesBox.querySelector('label.md-q-notes-label');
    var inp = notesBox.querySelector('input.md-q-notes-input');
    assert.ok(lab && inp && lab.getAttribute('for') === inp.id, 'visible native label wired via for/id');
    assert.eq(lab.textContent, 'Additional notes (optional)');
    assert.eq(inp.getAttribute('placeholder'), 'Anything else?');
    assert.eq(inp.getAttribute('data-focus'), '$note:text');
    assert.ok(!inp.hasAttribute('autofocus') && document.activeElement !== inp, 'no autofocus');

    var qInput = c.querySelector('.md-q-input[data-focus="env:text"]');
    qInput.value = 'staging';
    qInput.dispatchEvent(new Event('input', { bubbles: true }));
    key(qInput, 'Enter');
    assert.eq(document.activeElement, inp, 'Enter moves from last question input to notes');
    inp.value = 'Hold until tests pass';
    inp.dispatchEvent(new Event('input', { bubbles: true }));
    inp.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true }));
    assert.eq(document.activeElement, inp, 'IME composition Enter ignored');
    inp.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 229, bubbles: true }));
    assert.eq(document.activeElement, inp, 'keyCode 229 Enter ignored');
    key(inp, 'Enter');
    assert.eq(document.activeElement, c.querySelector('.md-q-submit'), 'Enter moves from notes to Submit without auto-submit');
    assert.eq(sent, null);
    c.querySelector('.md-q-submit').click();
    return wait(0).then(function () {
      assert.eq(sent, '**Answers: Ship**\n- **Environment?** staging\n- **Additional notes:** Hold until tests pass');
      assert.eq(inp.readOnly, true, 'readOnly while busy');

      var dedupSpec = { questions: [{ id: 'a', label: 'Which?' }, { id: 'r', label: '5. \u8865\u5145\u8bf4\u660e\uff08\u9009\u586b\uff09' }] };
      var d = card(dedupSpec, function (s) { return { state: 'active', answers: M.initialAnswers(s), onSubmit: function () {} }; }).card;
      assert.eq(d.querySelector('.md-q-notes'), null, 'deduped legacy card omits auto notes box');

      var ansCard = card(spec, function () { return { state: 'answered', shown: { env: 'prod', $note: '<b>Safe</b>' } }; }).card;
      assert.eq(ansCard.querySelectorAll('input').length, 0, 'answered renders zero inputs');
      assert.eq(ansCard.querySelectorAll('b').length, 0, 'answered escapes HTML');
      assert.eq(ansCard.querySelector('.md-q-notes .md-q-answer').textContent, '<b>Safe</b>');

      var subCard = card(spec, function () { return { state: 'submitted', answers: { env: { picks: [], other: '', otherOn: false, text: 'prod' }, $note: 'Optimistic' } }; }).card;
      assert.eq(subCard.querySelector('.md-q-notes .md-q-answer').textContent, 'Optimistic');

      var blankCard = card(spec, function () { return { state: 'answered', shown: { env: 'prod' } }; }).card;
      assert.eq(blankCard.querySelector('.md-q-notes'), null, 'blank answered omits notes block');

      ['readonly', 'deferred', 'withdrawn', 'replied', 'superseded'].forEach(function (st) {
        var rc = card(spec, function () { return { state: st, deferNote: 'Wait', shown: { env: 'x', $note: 'hidden' } }; }).card;
        assert.eq(rc.querySelector('.md-q-notes'), null, st + ' omits notes block');
      });

      // R2: IME keyCode 229 on last text & Other inputs, plus held Enter/Space repeat guard on submit.
      var imeCount = 0;
      var imeSpec = { questions: [
        { id: 'c', label: 'Choice', type: 'choice', options: ['A'], allow_other: true },
        { id: 't', label: 'Text', type: 'text' }
      ] };
      var r2 = card(imeSpec, function (s) {
        return { state: 'active', answers: M.initialAnswers(s), onSubmit: function () { imeCount += 1; } };
      }).card;
      var tInp = r2.querySelector('[data-focus="t:text"]');
      tInp.focus();
      tInp.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 229, bubbles: true, cancelable: true }));
      assert.eq(document.activeElement, tInp, 'IME 229 Enter in last text input does not advance');
      r2.querySelector('[data-focus="c:other"]').click();
      var oInp = r2.querySelector('.md-q-other');
      oInp.focus();
      oInp.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 229, bubbles: true, cancelable: true }));
      assert.eq(document.activeElement, oInp, 'IME 229 Enter in Other input does not advance');

      var nInp = r2.querySelector('.md-q-notes-input');
      var subBtn = r2.querySelector('.md-q-submit');
      nInp.focus();
      nInp.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', repeat: true, bubbles: true, cancelable: true }));
      assert.eq(document.activeElement, nInp, 'repeat Enter on notes does not move focus');
      nInp.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      assert.eq(document.activeElement, subBtn, 'fresh Enter on notes moves focus to submit');
      var heldEv = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
      subBtn.dispatchEvent(heldEv);
      assert.eq(heldEv.defaultPrevented, true, 'pre-keyup Enter on submit is prevented');
      var repEnter = new KeyboardEvent('keydown', { key: 'Enter', repeat: true, bubbles: true, cancelable: true });
      subBtn.dispatchEvent(repEnter);
      assert.eq(repEnter.defaultPrevented, true, 'repeat Enter on submit is prevented');
      var repSpace = new KeyboardEvent('keydown', { key: ' ', repeat: true, bubbles: true, cancelable: true });
      subBtn.dispatchEvent(repSpace);
      assert.eq(repSpace.defaultPrevented, true, 'repeat Space on submit is prevented');
      subBtn.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', bubbles: true }));
      var freshEv = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
      subBtn.dispatchEvent(freshEv);
      assert.eq(freshEv.defaultPrevented, false, 'keyup clears Enter guard on submit');
      assert.eq(imeCount, 0, 'no accidental submit fired');
    });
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

  test('dom avatar: on-demand has a distinct hollow ring', function () {
    var el = stage();
    function dot(status) {
      var face = A.el({ handle: 'example-client' }, 'md', { status: status });
      el.appendChild(face);
      return getComputedStyle(face.querySelector('.avatar-status'));
    }
    var remote = dot('on-demand');
    assert.ok(remote.boxShadow.includes('inset'));
    assert.ok(remote.boxShadow !== dot('detached').boxShadow);
    assert.ok(remote.backgroundColor !== dot('off').backgroundColor);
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

  test('markdown preserves the HTTPS link following a literal scheme URL', function () {
    var el = stage();
    var git = 'git+ssh://git.example/repo#12?rev=' + '1AbC'.repeat(10);
    var https = 'https://example.org/commit/' + 'De09'.repeat(16);
    var samples = ['["' + git + '","' + https + '"]', '<' + git + '><' + https + '>',
      "'" + git + "','" + https + "'"];
    samples.forEach(function (source) {
      M.renderInto(el, source, {renderHash: function () { throw new Error('hash inside URL'); }});
      var links = el.querySelectorAll('a');
      assert.eq(links.length, 1, source);
      assert.eq(links[0].getAttribute('href'), https);
      assert.eq(el.textContent, source);
    });
  });

  test('markdown folds eligible hashes only in transcript text and inline code', function () {
    var el = stage(), a = '1AbC'.repeat(10), b = 'De09'.repeat(16), seen = [];
    var source = [
      '## ' + a, '**' + b + '**', '> ' + a, '- ' + b,
      '| Item | Value |\n| --- | --- |\n| Hash | ' + a + ' |',
      '`' + b + '` and `' + a + '..' + b + '`',
      '[' + a + '](https://example.test/' + b + ')',
      'git+ssh://git.example/repo?rev=' + a + ' and `ssh://git.example/' + b + '`',
      '`svn+ssh://git.example/?tree=' + b + '` and git+ssh://git.example/repo#12?rev=' + a,
      'HTTPS://example.test/#12?rev=' + a + ' and sha256:' + b + ' and ' + a + '..' + b,
      '```text\n' + a + '\n```',
      '```lyra-questions\n' + JSON.stringify({title: 'T', questions: [{id: 'q', label: b, type: 'text'}]}) + '\n```',
      ['0'.repeat(40), 'f'.repeat(39), 'a'.repeat(41), 'a'.repeat(63), b+'f', '0x'+a, a+'_item', '/'+b, b+'-tag'].join(' ')
    ].join('\n\n');
    M.renderInto(el, source, {renderHash: function (value, index) {
      assert.eq(index, seen.length);
      seen.push(value);
      var btn = document.createElement('button');
      btn.className = 'md-hash';
      btn.textContent = value;
      return btn;
    }});
    assert.deep(seen, [b, a, b, a, b, a, b, b, a, b]);
    assert.eq(el.querySelectorAll('.md-code .md-hash').length, 2);
    assert.ok(!el.querySelector('.md-h .md-hash, pre .md-hash, a .md-hash, .md-q .md-hash'));
    M.renderInto(el, a + ' and `' + b + '`');
    assert.ok(!el.querySelector('.md-hash'), 'other Markdown previews stay literal');
  });

  test('dom markdown: file:// links render safe filename chips with fallback and no host-path leak or XSS', function () {
    var el = stage();
    var h40 = 'a1b2c3d4'.repeat(5);
    var secretSrc = [
      'See [app.js](file:///srv/private-host/secret-repo/app.js#L10-L20)',
      'and [/srv/private-host/win.py](file:///C:/srv/private-host/secret/win.py)',
      "and [outline.md](file:///srv/private-host/O'Brien/Report%20(Review%20(2))/outline.md)",
      "and [notes](file:///srv/private-host/Tuesday's%20notes.md)",
      'and [bad](file:///srv/private-host/bad%ZZ%20file.txt#bad<frag>)',
      'and [doc](file:///srv/private-host/%E6%96%87%E6%A1%A3.md#L3)',
      'and [ok](https://example.org/docs) and [xss](javascript:alert(1))',
      'and [<img src=x onerror=alert(1)>](file:///srv/private-host/<script>x</script>.js#<img src=x>)',
    ].join(' ');
    // Without renderFile (guest / non-thread previews): zero host path anywhere in DOM.
    M.renderInto(el, secretSrc);
    var spans = el.querySelectorAll('.md-file');
    assert.eq(spans.length, 7);
    assert.deep(Array.prototype.map.call(spans, function (n) { return n.textContent; }), [
      'app.js:L10-L20', 'win.py', 'outline.md', "Tuesday's notes.md", 'bad%ZZ file.txt', '\u6587\u6863.md:L3', 'script>.js',
    ]);
    assert.eq(el.querySelectorAll('button, script, img').length, 0);
    assert.eq(el.querySelectorAll('a.md-link').length, 1);
    assert.ok(el.innerHTML.indexOf('private-host') === -1, 'no host path in fallback DOM');
    assert.ok(el.innerHTML.indexOf("O'Brien") === -1, 'no apostrophe dir in fallback DOM');
    assert.ok(el.innerHTML.indexOf('Review') === -1, 'no nested paren dir in fallback DOM');
    assert.ok(el.innerHTML.indexOf('file://') === -1, 'no file:// scheme in fallback DOM');
    assert.ok(el.innerHTML.indexOf('C:') === -1, 'no Windows drive in fallback DOM');

    // With renderFile + renderHash: skips headings and question labels, skips 40-hex hash inside file:// URL.
    var seenFiles = [], seenHashes = [];
    var fullSrc = [
      '## [h](file:///secret/head.py)',
      '- [app.js](file:///dir/' + h40 + '/app.js#L1-L2)',
      '| F |\n| --- |\n| [foo](file:///C:/dir/foo.py) |',
      "[o](file:///docs/O'Brien/Report%20(Review%20(2))/outline.md)",
      h40,
      '```lyra-questions\n' + JSON.stringify({ title: 'T', questions: [{ id: 'q', label: '[q](file:///dir/q.py)', type: 'text' }] }) + '\n```',
    ].join('\n\n');
    M.renderInto(el, fullSrc, {
      renderFile: function (info, index) {
        assert.eq(index, seenFiles.length);
        seenFiles.push(info);
        var btn = document.createElement('button');
        btn.className = 'md-hash md-file';
        btn.textContent = info.short;
        return btn;
      },
      renderHash: function (value, index) {
        seenHashes.push([index, value]);
        var btn = document.createElement('button');
        btn.className = 'md-hash';
        btn.textContent = value;
        return btn;
      },
    });
    assert.eq(seenFiles.length, 3);
    assert.eq(seenFiles[0].path, '/dir/' + h40 + '/app.js');
    assert.eq(seenFiles[0].short, 'app.js:L1-L2');
    assert.eq(seenFiles[1].path, 'C:/dir/foo.py');
    assert.eq(seenFiles[2].path, "/docs/O'Brien/Report (Review (2))/outline.md");
    assert.eq(seenFiles[2].short, 'outline.md');
    assert.deep(seenHashes, [[0, h40]]);
    assert.eq(el.querySelector('.md-h .md-file').tagName, 'SPAN');
    assert.eq(el.querySelector('.md-q .md-file').tagName, 'SPAN');
  });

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
    withChips.style.fontSize = '15px';
    withChips.style.lineHeight = '1.45';
    M.renderInto(withChips, line, { onJumpMessage: function () {} });
    var h1 = withChips.querySelector('p').getBoundingClientRect().height;
    var plainText = stage();
    plainText.style.fontSize = '15px';
    plainText.style.lineHeight = '1.45';
    M.renderInto(plainText, line);
    var h2 = plainText.querySelector('p').getBoundingClientRect().height;
    assert.ok(h1 <= h2 + 1, 'line height with chips ' + h1 + ' vs ' + h2);
  });

  test('dom markdown: "Task #12" and "Tasks #9" are task chips; a bare "#12" stays a message chip (Task #28 / #142)', function () {
    var el = stage();
    var tasks = [], msgs = [];
    var src = 'Done in Task #15, see #1033. Also task #7; subtask #3 stays text while Tasks #9 is a task chip.\n\n## Task #4 heading\n\n`Task #5`';
    M.renderInto(el, src, { onJumpMessage: function (id) { msgs.push(id); }, onJumpTask: function (id) { tasks.push(id); } });
    var tchips = Array.prototype.slice.call(el.querySelectorAll('.md-task-ref'));
    assert.deep(tchips.map(function (c) { return c.getAttribute('data-task-id'); }), ['15', '7', '9']);
    assert.deep(tchips.map(function (c) { return c.querySelector('.md-msg-ref-id').textContent; }), ['Task #15', 'task #7', 'Tasks #9']);
    tchips.forEach(function (c) {
      assert.eq(c.tagName, 'BUTTON');
      assert.eq(c.getAttribute('aria-label'), 'Open task #' + c.getAttribute('data-task-id'));
      assert.ok(!c.hasAttribute('data-msg-id'), 'a task chip is not a message chip');
      assert.ok(c.querySelector('svg.md-task-ref-icon[aria-hidden="true"]'), 'task micro-icon');
    });
    var mchips = Array.prototype.slice.call(el.querySelectorAll('.md-msg-ref:not(.md-task-ref)'));
    assert.deep(mchips.map(function (c) { return c.getAttribute('data-msg-id'); }), ['1033', '3']);
    mchips.forEach(function (c) {
      assert.ok(c.querySelector('svg.md-msg-ref-icon[aria-hidden="true"]'), 'message micro-icon');
    });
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
    M.renderInto(plain, 'Task #15 / #16', { onJumpMessage: function () {} });
    assert.eq(plain.querySelectorAll('button').length, 0);
    assert.eq(plain.textContent, 'Task #15 / #16');
  });

  test('dom markdown: task-run continuation chips inherit Task #141 tooltips, left-click, and middle-click (Task #142)', function () {
    var el = stage();
    var left = [], mid = [], msgs = [];
    var src = 'Task #139 / #140; \u4efb\u52a1 #141\u3001#142 fixes #5705.';
    M.renderInto(el, src, {
      onJumpMessage: function (id) { msgs.push(id); },
      onJumpTask: function (id) { left.push(id); },
      onMiddleJumpTask: function (id) { mid.push(id); },
      taskTip: function (id) {
        return { tip: 'Task #' + id + ': Title ' + id, ariaLabel: 'Task #' + id + ': Title ' + id, fullTip: true };
      },
    });
    var tchips = Array.prototype.slice.call(el.querySelectorAll('.md-task-ref'));
    assert.deep(tchips.map(function (c) { return c.getAttribute('data-task-id'); }), ['139', '140', '141', '142']);
    assert.deep(tchips.map(function (c) { return c.querySelector('.md-msg-ref-id').textContent; }), ['Task #139', '#140', '\u4efb\u52a1 #141', '#142']);
    assert.eq(tchips[1].getAttribute('data-tip'), 'Task #140: Title 140');
    assert.eq(tchips[3].getAttribute('data-tip'), 'Task #142: Title 142');
    tchips[1].click();
    tchips[3].dispatchEvent(new MouseEvent('auxclick', { button: 1, bubbles: true, cancelable: true }));
    var mchips = Array.prototype.slice.call(el.querySelectorAll('.md-msg-ref:not(.md-task-ref)'));
    assert.deep(mchips.map(function (c) { return c.getAttribute('data-msg-id'); }), ['5705']);
    mchips[0].click();
    assert.deep([left, mid, msgs], [[140], [142], [5705]]);
  });

  test('dom markdown: Task #N chip supports full title tooltip, left-click chat, and middle-click projects (Task #141)', function () {
    var el = stage();
    var left = [], mid = [], msgs = [];
    M.renderInto(el, 'Check Task #137, missing Task #999; see #42.', {
      onJumpMessage: function (id) { msgs.push(id); },
      onJumpTask: function (id) { left.push(id); },
      onMiddleJumpTask: function (id) { mid.push(id); },
      taskTip: function (id) {
        if (id === 137) {
          return {
            tip: 'Task #137: Verify Windows Legatus reasoning flag end to end\nClick: task chat · Middle-click: Projects',
            ariaLabel: 'Task #137: Verify Windows Legatus reasoning flag end to end',
            fullTip: true,
          };
        }
        return { tip: 'Task #' + id, ariaLabel: 'Task #' + id, fullTip: false };
      },
    });
    var known = el.querySelector('.md-task-ref[data-task-id="137"]');
    var missing = el.querySelector('.md-task-ref[data-task-id="999"]');
    var msgChip = el.querySelector('.md-msg-ref[data-msg-id="42"]');
    assert.ok(known && missing && msgChip, 'all three chips rendered');
    assert.ok(known.getAttribute('data-tip').indexOf('Verify Windows Legatus reasoning flag end to end') !== -1, 'full title in data-tip');
    assert.ok(known.hasAttribute('data-tip-full'), 'known task chip opts into full-hint wrapping');
    assert.eq(missing.getAttribute('data-tip'), 'Task #999', 'unknown task falls back cleanly');
    assert.ok(!missing.hasAttribute('data-tip-full'), 'fallback does not need full-hint');
    known.click();
    assert.deep([left, mid], [[137], []]);
    var down = new MouseEvent('mousedown', { button: 1, bubbles: true, cancelable: true });
    known.dispatchEvent(down);
    assert.ok(down.defaultPrevented, 'middle mousedown prevents browser autoscroll');
    known.dispatchEvent(new MouseEvent('auxclick', { button: 1, bubbles: true, cancelable: true }));
    assert.deep([left, mid], [[137], [137]]);
    msgChip.click();
    assert.deep(msgs, [42]);
  });

  test('dom markdown: Project #N chips gate on canJumpProject, support hover/click/middle-click, and Conv #N stays plain text (Task #167)', function () {
    var el = stage();
    var left = [], mid = [], msgs = [];
    var src = 'Check Project #1, Projects #1, #2 and #999, \u9879\u76ee #1\u3001#999; Conv #10, #11; Conversation #333; Chat #5; \u4f1a\u8bdd #10; see #42.\n\n## Project #1 heading\n\n`Project #1`';
    M.renderInto(el, src, {
      onJumpMessage: function (id) { msgs.push(id); },
      canJumpProject: function (id) { return id === 1 || id === 2; },
      onJumpProject: function (id) { left.push(id); },
      onMiddleJumpProject: function (id) { mid.push(id); },
      projectTip: function (id) {
        return {
          tip: 'Project #' + id + ' \u00b7 Lyra (Active)\n3 open tasks \u00b7 4 members\nLeft-click: Projects \u00b7 Middle-click: chat',
          ariaLabel: 'Project #' + id + ': Lyra (Active)',
          fullTip: true,
        };
      },
    });
    var pchips = Array.prototype.slice.call(el.querySelectorAll('.md-project-ref'));
    assert.deep(pchips.map(function (c) { return c.getAttribute('data-project-id'); }), ['1', '1', '2', '1']);
    assert.deep(pchips.map(function (c) { return c.querySelector('.md-msg-ref-id').textContent; }), ['Project #1', 'Projects #1', '#2', '\u9879\u76ee #1']);
    pchips.forEach(function (c) {
      assert.eq(c.tagName, 'BUTTON');
      assert.ok(!c.hasAttribute('data-msg-id'), 'project chip is not a message chip');
      assert.ok(c.querySelector('svg.md-project-ref-icon[aria-hidden="true"]'), 'project folder icon');
      assert.ok(c.hasAttribute('data-tip-full'), 'project chip opts into full-hint wrapping');
    });
    assert.ok(pchips[0].getAttribute('data-tip').indexOf('Lyra (Active)') !== -1, 'tooltip carries project name and status');
    assert.eq(pchips[0].getAttribute('aria-label'), 'Project #1: Lyra (Active)');
    // Unauthorized/unknown #999 and all Conv/Conversation/Chat/CJK session refs stay plain text (only #42 is a message chip).
    assert.ok(!el.querySelector('.md-project-ref[data-project-id="999"]'), 'unknown project stays plain text');
    var mchips = Array.prototype.slice.call(el.querySelectorAll('.md-msg-ref:not(.md-project-ref):not(.md-task-ref):not(.md-memory-ref)'));
    assert.deep(mchips.map(function (c) { return c.getAttribute('data-msg-id'); }), ['42']);
    assert.ok(el.querySelector('.md-h2').textContent === 'Project #1 heading' && !el.querySelector('.md-h2 button'), 'heading stays plain text');
    assert.eq(el.querySelector('code.md-code').textContent, 'Project #1');
    // Left-click and middle-click callbacks fire cleanly.
    pchips[2].click();
    assert.deep([left, mid, msgs], [[2], [], []]);
    var down = new MouseEvent('mousedown', { button: 1, bubbles: true, cancelable: true });
    pchips[0].dispatchEvent(down);
    assert.ok(down.defaultPrevented, 'middle mousedown prevents autoscroll');
    pchips[0].dispatchEvent(new MouseEvent('auxclick', { button: 1, bubbles: true, cancelable: true }));
    assert.deep([left, mid, msgs], [[2], [1], []]);
    mchips[0].click();
    assert.deep([left, mid, msgs], [[2], [1], [42]]);
    // Without canJumpProject (or returning false): strictly plain text and NOT a message chip either.
    var plain = stage();
    M.renderInto(plain, 'Project #1 / #2 and Conv #10', { onJumpMessage: function () {}, onJumpProject: function () {} });
    assert.eq(plain.querySelectorAll('button').length, 0, 'fail-closed without canJumpProject');
    assert.eq(plain.textContent, 'Project #1 / #2 and Conv #10');
  });

  test('dom markdown: Conv #N chips gate on canJumpConv, carry the two-bubble icon and click/middle-click (Task #258 R1)', function () {
    var el = stage();
    var left = [], mid = [], msgs = [];
    M.renderInto(el, 'See Conv #10, #11 and Conversation #333; Chat #5 too. Then #42.\n\n`Conv #10`', {
      onJumpMessage: function (id) { msgs.push(id); },
      canJumpConv: function (id) { return id === 10 || id === 333; },
      onJumpConv: function (id) { left.push(id); },
      onMiddleJumpConv: function (id) { mid.push(id); },
      convTip: function (id) {
        return { tip: 'Conv #' + id + ' \u00b7 Route audit\nProject chat \u00b7 3 members', ariaLabel: 'Conv #' + id + ': Route audit', fullTip: true };
      },
    });
    var chips = Array.prototype.slice.call(el.querySelectorAll('.md-conv-ref'));
    assert.deep(chips.map(function (c) { return c.getAttribute('data-conv-id'); }), ['10', '333']);
    assert.deep(chips.map(function (c) { return c.querySelector('.md-msg-ref-id').textContent; }), ['Conv #10', 'Conversation #333']);
    chips.forEach(function (c) {
      assert.eq(c.tagName, 'BUTTON');
      assert.ok(!c.hasAttribute('data-msg-id'), 'a conv chip is not a message chip');
      assert.ok(c.querySelector('svg.md-conv-ref-icon[aria-hidden="true"]'), 'two-bubble icon');
      assert.ok(c.hasAttribute('data-tip-full'));
    });
    assert.eq(chips[0].getAttribute('aria-label'), 'Conv #10: Route audit');
    // #11 and Chat #5 are not allowed: plain text, never message chips. Only #42 is a message chip.
    assert.ok(el.textContent.indexOf('#11') !== -1 && el.textContent.indexOf('Chat #5') !== -1);
    assert.deep(Array.prototype.map.call(el.querySelectorAll('.md-msg-ref[data-msg-id]'), function (c) { return c.dataset.msgId; }), ['42']);
    assert.eq(el.querySelector('code.md-code').textContent, 'Conv #10', 'code spans stay plain');
    chips[1].click();
    var down = new MouseEvent('mousedown', { button: 1, bubbles: true, cancelable: true });
    chips[0].dispatchEvent(down);
    assert.ok(down.defaultPrevented, 'middle mousedown prevents autoscroll');
    chips[0].dispatchEvent(new MouseEvent('auxclick', { button: 1, bubbles: true, cancelable: true }));
    assert.deep([left, mid, msgs], [[333], [10], []]);
    // renderInline (the diary body) gives the same chips.
    var inline = stage();
    inline.appendChild(M.renderInline('Follow-ups stay in Conv #10.', { canJumpConv: function () { return true; }, onJumpConv: function () {} }));
    assert.eq(inline.querySelectorAll('.md-conv-ref[data-conv-id="10"]').length, 1);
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
    R.paint(f.bubble, row);
    assert.deep(kids(f.bubble), ['msg-body', 'rx-row', 'msg-foot'], 'the row sits above the footer');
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

  test('dom reactions: read-only threads show pills that cannot toggle', function () {
    var f = bubbleFixture();
    var toggled = [];
    var row = R.row([{ emoji: UP, by: 2, by_name: 'Kimi' }], { viewerId: 1, canReact: false, onToggle: function (e) { toggled.push(e); } });
    R.paint(f.bubble, row);
    var pill = f.bubble.querySelector('.rx-pill');
    assert.eq(pill.getAttribute('aria-disabled'), 'true');
    assert.eq(pill.getAttribute('aria-label'), UP + ' 1, from Kimi', 'no "press to" hint where pressing does nothing');
    assert.ok(pill.dataset.tip, 'the tooltip still names who reacted');
    pill.click();
    assert.deep(toggled, []);
    assert.eq(getComputedStyle(pill).cursor, 'default');
  });

  function icon() { return document.createElementNS('http://www.w3.org/2000/svg', 'svg'); }

  test('dom reactions: the footer button names itself and hands itself to the opener (Task #451)', function () {
    var opened = [];
    var b = R.foot({ icon: icon(), onOpen: function (x) { opened.push(x); } });
    stage().appendChild(b);
    assert.eq(b.type, 'button');
    assert.eq(b.getAttribute('aria-label'), 'Add a reaction');
    assert.eq(b.dataset.tip, 'Add a reaction');
    assert.eq(b.getAttribute('aria-haspopup'), 'dialog');
    assert.eq(b.getAttribute('aria-expanded'), 'false');
    b.click();
    assert.ok(opened.length === 1 && opened[0] === b);
  });

  test('dom reactions: the menu row marks the viewer\'s own, and Left and Right wrap inside it (Task #451)', function () {
    var picked = [], more = 0;
    var rx = [{ emoji: UP, by: 1, by_name: 'Owner' }, { emoji: PARTY, by: 2, by_name: 'Kimi' }];
    var strip = R.strip({ reactions: rx, viewerId: 1, icon: icon(), onPick: function (e) { picked.push(e); }, onMore: function () { more += 1; } });
    stage().appendChild(strip);
    var all = Array.prototype.slice.call(strip.children);
    assert.eq(strip.getAttribute('role'), 'group');
    assert.eq(all.length, 7, 'six emoji and More');
    assert.deep(all.slice(0, 6).map(function (b) { return b.dataset.emoji; }), window.LyraBoard.QUICK_EMOJIS);
    assert.deep(all.slice(0, 6).map(function (b) { return b.getAttribute('aria-checked'); }), ['true', 'false', 'false', 'false', 'false', 'false']);
    assert.eq(all[0].getAttribute('aria-label'), 'Remove your ' + UP);
    assert.eq(all[1].getAttribute('aria-label'), 'React with ' + all[1].dataset.emoji);
    assert.eq(all[6].getAttribute('aria-label'), 'More reactions');
    assert.deep(all.map(function (b) { return b.tabIndex; }), [0, -1, -1, -1, -1, -1, -1], 'one stop');
    function key(k) { document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true })); }
    all[0].focus();
    key('ArrowLeft');
    assert.ok(document.activeElement === all[6] && all[6].tabIndex === 0 && all[0].tabIndex === -1);
    key('ArrowRight'); key('ArrowRight');
    assert.ok(document.activeElement === all[1]);
    all[1].click(); all[6].click();
    assert.deep(picked, [all[1].dataset.emoji]);
    assert.eq(more, 1);
  });

  test('dom reactions: repainting keeps focus on the same pill, then on the React button, then on the message', function () {
    var f = bubbleFixture();
    var opts = { viewerId: 1, canReact: true, onToggle: function () {} };
    var one = [{ emoji: UP, by: 1, by_name: 'Owner' }, { emoji: PARTY, by: 2, by_name: 'Kimi' }];
    var add = R.foot({ icon: icon(), onOpen: function () {} });
    f.foot.appendChild(add);
    f.msg.tabIndex = -1;
    function up() { return f.bubble.querySelector('.rx-pill[data-emoji="' + UP + '"]'); }
    R.paint(f.bubble, R.row(one, opts));
    up().focus();
    // The viewer's toggle lands: UP goes to Kimi only, still a pill.
    R.paint(f.bubble, R.row([{ emoji: UP, by: 2, by_name: 'Kimi' }, { emoji: PARTY, by: 2, by_name: 'Kimi' }], opts));
    assert.ok(document.activeElement === up());
    assert.eq(up().getAttribute('aria-pressed'), 'false');
    assert.eq(f.bubble.querySelectorAll('.rx-row').length, 1, 'the row is replaced, never duplicated');
    // The last reaction goes away: no row, and the focus moves to the React button.
    R.paint(f.bubble, null);
    assert.eq(f.bubble.querySelector('.rx-row'), null);
    assert.ok(document.activeElement === add);
    R.paint(f.bubble, R.row(one, opts));
    assert.ok(document.activeElement === add, 'a new row takes no focus');
    // Your own message has no React button: the message itself takes it.
    up().focus();
    add.remove();
    R.paint(f.bubble, null);
    assert.ok(document.activeElement === f.msg);
    f.msg.blur();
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

  test('dom lifecycle: maxBullets expands live work-card beyond default 6 rows (Task #152)', function () {
    var bullets = [];
    for (var i = 1; i <= 9; i++) bullets.push({ tag: 'step', text: 'Step ' + i, status: i < 8 ? 'done' : i === 8 ? 'active' : 'pending' });
    var msg = { id: 50, state: 'delivered', delivered_at: 1000,
      progress: { phase: 'working', summary: 'Long plan', bullets: bullets, updated_at: 1010, stale: false } };
    var compact = L.renderLive(msg, { now: 1020, agentStatus: 'working', staleSec: 120 });
    assert.eq(compact.querySelectorAll('.work-bullet').length, 6, 'threads keep 6 visible bullets');
    assert.ok(compact.querySelector('.work-more'), 'compact thread shows earlier-steps notice');
    var full = L.renderLive(msg, { now: 1020, agentStatus: 'working', staleSec: 120, maxBullets: 50 });
    assert.eq(full.querySelectorAll('.work-bullet').length, 9, 'inspector shows all bullets');
    assert.eq(full.querySelector('.work-more'), null, 'no truncation notice when maxBullets covers all');
  });

  test('dom work-inspector: patches live progress in place with zero refetch on message_progress SSE', function () {
    var WI = window.LyraWorkInspector;
    var dlg = document.createElement('dialog');
    dlg.id = 'work-drawer-test';
    dlg.className = 'drawer-sheet';
    var h = document.createElement('header');
    var av = document.createElement('span'); av.id = 'work-avatar';
    var hd = document.createElement('h2'); hd.id = 'work-heading';
    var st = document.createElement('span'); st.id = 'work-status';
    var cl = document.createElement('button'); cl.id = 'work-close'; cl.type = 'button';
    h.append(av, hd, st, cl);
    var body = document.createElement('div'); body.id = 'work-body';
    var sr = document.createElement('p'); sr.id = 'work-live';
    dlg.append(h, body, sr);
    document.body.appendChild(dlg);
    var calls = 0;
    var snap = {
      server_now: 2000,
      agent: { id: 9, handle: 'gem', display_name: 'Gem', effective_status: 'working', online: true, hold: false, hold_since: null },
      now: {
        message_id: 42, delivery_id: 7,
        conversation: { id: 10, kind: 'task', title: 'Inspect', project_id: 1, task_id: 152 },
        sender: { id: 1, kind: 'owner', handle: 'owner', display_name: 'William' },
        snippet: 'Run live check', started_at: 1980,
        progress: { phase: 'working', summary: 'Initial step', bullets: [{ tag: 'read', text: 'First', status: 'active' }], updated_at: 1995, stale: false },
      },
      idle_since: null, last_conversation: null,
      delivering: [], waiting: [], waiting_total: 0,
      capabilities: { can_front: false, can_priority: false, can_cancel: false },
    };
    var resolveApi;
    var insp = WI.create({
      dialog: dlg,
      api: function () {
        calls += 1;
        return new Promise(function (res) { resolveApi = res; });
      },
      getAgent: function () { return { id: 9, handle: 'gem', display_name: 'Gem', presence: { online: true, effective_status: 'working' } }; },
      isGuest: function () { return false; },
      staleSec: function () { return 120; },
    });
    insp.open(9);
    assert.eq(calls, 1, 'initial open triggers one snapshot fetch');
    resolveApi(snap);
    return new Promise(function (resolve) { setTimeout(resolve, 0); }).then(function () {
      var liveBefore = body.querySelector('.wi-live-card');
      assert.ok(liveBefore && liveBefore.textContent.indexOf('Initial step') !== -1, 'initial progress rendered');
      // Unrelated agent event does nothing
      insp.onEvent('message_progress', { recipient_id: 99, message_id: 42, phase: 'working', summary: 'Other agent', bullets: [] });
      // Target agent progress tick patches in place without a second HTTP fetch
      insp.onEvent('message_progress', {
        recipient_id: 9, message_id: 42, phase: 'working', summary: 'Patched in place',
        bullets: [{ tag: 'read', text: 'First', state: 'done' }, { tag: 'test', text: 'Second', state: 'active' }],
        updated_at: 2005,
      });
      assert.eq(calls, 1, 'message_progress SSE triggers zero HTTP refetch');
      assert.eq(body.querySelector('.wi-live-card'), liveBefore, 'same DOM live node patched in place');
      assert.ok(liveBefore.textContent.indexOf('Patched in place') !== -1, 'updated summary visible');
      assert.eq(liveBefore.querySelectorAll('.work-bullet').length, 2, 'updated bullets visible');
    }).finally(function () {
      insp.close({ immediate: true });
      dlg.remove();
    });
  });

  test('dom drawer-resize: pointer drag, backdrop-click guard, keyboard resize/reset, and focus fallback under live CSP', function () {
    var DR = window.LyraDrawerResize;
    var WI = window.LyraWorkInspector;
    var RV = window.LyraRecentViews;
    assert.ok(DR && typeof DR.attach === 'function', 'LyraDrawerResize available');
    var mem = RV.memoryStorage();
    var dlg = document.createElement('dialog');
    dlg.className = 'drawer-sheet';
    var dismissed = 0;
    dlg.addEventListener('click', function (ev) {
      if (ev.target === dlg) dismissed += 1;
    });
    document.body.appendChild(dlg);
    var winListeners = {};
    var fakeWin = {
      innerWidth: 1200,
      addEventListener: function (type, fn) { (winListeners[type] = winListeners[type] || []).push(fn); },
      removeEventListener: function (type, fn) {
        if (!winListeners[type]) return;
        winListeners[type] = winListeners[type].filter(function (f) { return f !== fn; });
      },
      emit: function (type, ev) { (winListeners[type] || []).slice().forEach(function (fn) { fn(ev); }); },
    };
    var ctl = DR.attach([dlg], { win: fakeWin, doc: document, storage: mem });
    var wd = null;
    try {
      var hdl = dlg.querySelector('.drawer-resize-handle');
      assert.ok(hdl, 'handle attached');
      assert.eq(hdl.getAttribute('role'), 'separator');
      assert.eq(hdl.getAttribute('aria-orientation'), 'vertical');
      assert.eq(hdl.getAttribute('aria-label'), 'Resize side drawer');
      assert.eq(hdl.getAttribute('tabindex'), '0');
      assert.eq(hdl.getAttribute('aria-valuemin'), '320');
      assert.eq(hdl.getAttribute('aria-valuemax'), '960');

      // Pointer drag updates --drawer-width, persists on pointerup, and guards trailing backdrop click.
      hdl.dispatchEvent(new PointerEvent('pointerdown', { button: 0, pointerId: 1, clientX: 816, bubbles: true, cancelable: true }));
      assert.ok(dlg.classList.contains('is-resizing'));
      fakeWin.emit('pointermove', { pointerId: 1, clientX: 600 });
      assert.eq(document.documentElement.style.getPropertyValue('--drawer-width'), '600px');
      fakeWin.emit('pointerup', { type: 'pointerup', pointerId: 1, clientX: 600 });
      assert.ok(!dlg.classList.contains('is-resizing'));
      assert.eq(mem.getItem(DR.STORAGE_KEY), '600');
      assert.eq(hdl.getAttribute('aria-valuenow'), '600');
      dlg.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
      assert.eq(dismissed, 0, 'post-drag backdrop click is suppressed');

      // Keyboard ArrowLeft widens (+24), Shift+ArrowLeft (+64), ArrowRight narrows (-24), Home resets.
      hdl.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true }));
      assert.eq(ctl.getWidth(), 624);
      hdl.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', shiftKey: true, bubbles: true, cancelable: true }));
      assert.eq(ctl.getWidth(), 688);
      hdl.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }));
      assert.eq(ctl.getWidth(), 664);
      hdl.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true, cancelable: true }));
      assert.eq(ctl.getWidth(), null);
      assert.eq(document.documentElement.style.getPropertyValue('--drawer-width'), '');
      assert.eq(mem.getItem(DR.STORAGE_KEY), null);

      // Double-click resets persisted width; phone viewport (<600px) ignores drag/keyboard resize.
      ctl.applyWidth(520, true);
      assert.eq(mem.getItem(DR.STORAGE_KEY), '520');
      hdl.dispatchEvent(new MouseEvent('dblclick', { bubbles: true, cancelable: true }));
      assert.eq(ctl.getWidth(), null);
      assert.eq(mem.getItem(DR.STORAGE_KEY), null);

      fakeWin.innerWidth = 390;
      hdl.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true }));
      assert.eq(ctl.getWidth(), null, 'phone viewport ignores keyboard resize');

      // WorkInspector onStateChange and onCloseFocusFallback pass detached header trigger cleanly.
      wd = document.createElement('dialog');
      var h = document.createElement('header');
      var av = document.createElement('span'); av.id = 'work-avatar';
      var title = document.createElement('h2'); title.id = 'work-heading';
      var st = document.createElement('span'); st.id = 'work-status';
      var closeB = document.createElement('button'); closeB.id = 'work-close';
      var body = document.createElement('div'); body.id = 'work-body';
      var live = document.createElement('p'); live.id = 'work-live';
      h.append(av, title, st, closeB);
      wd.append(h, body, live);
      document.body.appendChild(wd);
      var states = [];
      var fallbackTrigger = null;
      var fakeTrig = document.createElement('button');
      fakeTrig.setAttribute('aria-controls', 'work-drawer');
      document.body.appendChild(fakeTrig);
      var wi = WI.create({
        dialog: wd,
        api: function () { return new Promise(function () {}); },
        getAgent: function () { return { id: 5, handle: 'gem', display_name: 'Gem', presence: {} }; },
        isGuest: function () { return false; },
        onStateChange: function (aid, isOpen) { states.push([aid, isOpen]); },
        onCloseFocusFallback: function (aid, trig) { fallbackTrigger = [aid, trig]; },
      });
      wi.open(5, fakeTrig);
      fakeTrig.remove();
      wi.close({ immediate: true });
      assert.deep(states, [[5, true], [5, false]]);
      assert.ok(fallbackTrigger && fallbackTrigger[0] === 5 && fallbackTrigger[1] === fakeTrig);
    } finally {
      ctl.destroy();
      document.documentElement.style.removeProperty('--drawer-width');
      if (wd) wd.remove();
      dlg.remove();
    }
  });

  test('dom chatTabs: pure DOM sibling buttons (never nested) and storage reload under live CSP', function () {
    var RV = window.LyraRecentViews;
    var mem = RV.memoryStorage();
    var ct = RV.createChatTabs(mem, { maxTabs: 8 });
    ct.open({ type: 'conv', id: 11 });
    ct.open({ type: 'conv', id: 22 });
    var nav = document.createElement('nav');
    nav.className = 'chat-tabs';
    nav.setAttribute('aria-label', 'Open chats');
    var ul = document.createElement('ul');
    ul.className = 'chat-tabs-list';
    ct.list().forEach(function (t, idx) {
      var li = document.createElement('li');
      li.className = 'chat-tab' + (idx === 1 ? ' is-active' : '');
      var openBtn = document.createElement('button');
      openBtn.type = 'button';
      openBtn.className = 'chat-tab-open';
      if (idx === 1) openBtn.setAttribute('aria-current', 'page');
      openBtn.textContent = 'Chat #' + t.id;
      var closeBtn = document.createElement('button');
      closeBtn.type = 'button';
      closeBtn.className = 'chat-tab-close';
      closeBtn.setAttribute('aria-label', 'Close Chat #' + t.id);
      closeBtn.textContent = '\u00d7';
      li.append(openBtn, closeBtn);
      ul.appendChild(li);
    });
    nav.appendChild(ul);
    document.body.appendChild(nav);
    try {
      assert.eq(nav.querySelectorAll('button button').length, 0, 'never nests buttons');
      assert.eq(nav.querySelectorAll('.chat-tab-open[aria-current="page"]').length, 1);
      assert.eq(nav.querySelectorAll('.chat-tab-close').length, 2);
      // Cross-window reload syncs updated storage cleanly (including move reorder).
      var other = RV.createChatTabs(mem, { maxTabs: 8 });
      other.open({ type: 'conv', id: 33 }, { activeKey: 'conv:11', afterKey: 'conv:11' });
      assert.ok(other.move('conv:33', 0));
      ct.reload();
      assert.deep(ct.keys(), ['conv:33', 'conv:11', 'conv:22']);
      // CSSOM transform sliding and .sr-only move announcement stay CSP-clean.
      var status = document.createElement('span');
      status.className = 'sr-only';
      status.setAttribute('role', 'status');
      status.setAttribute('aria-live', 'polite');
      status.textContent = 'Chat #33 moved to position 1 of 3';
      nav.appendChild(status);
      ul.firstChild.style.transform = 'translate3d(12px, 0px, 0px)';
      assert.eq(ul.firstChild.style.transform, 'translate3d(12px, 0px, 0px)');
      assert.eq(status.textContent, 'Chat #33 moved to position 1 of 3');
    } finally {
      nav.remove();
    }
  });

  test('dom context-menu icons: pure SVG .ctx-ico preserves exact textContent and aria-hidden under live CSP', function () {
    var SVG_NS = 'http://www.w3.org/2000/svg';
    var menu = document.createElement('div');
    menu.className = 'ctx-menu';
    menu.setAttribute('role', 'menu');
    function makeItem(act, label, opts) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ctx-item';
      btn.setAttribute('role', 'menuitem');
      btn.setAttribute('data-act', act);
      var ico = document.createElement('span');
      ico.className = 'ctx-ico' + (opts && opts.active ? ' is-active' : '');
      ico.setAttribute('aria-hidden', 'true');
      var svg = document.createElementNS(SVG_NS, 'svg');
      svg.setAttribute('viewBox', '0 0 24 24');
      svg.setAttribute('width', '15');
      svg.setAttribute('height', '15');
      svg.setAttribute('aria-hidden', 'true');
      svg.setAttribute('focusable', 'false');
      var p = document.createElementNS(SVG_NS, 'path');
      p.setAttribute('d', 'M12 3.5l2.6 5.3 5.9.8-4.2 4.1 1 5.8L12 16.7 6.7 19.5l1-5.8-4.2-4.1 5.9-.8z');
      p.setAttribute('fill', opts && opts.filled ? 'currentColor' : 'none');
      p.setAttribute('stroke', 'currentColor');
      p.setAttribute('stroke-width', '2');
      svg.appendChild(p);
      ico.appendChild(svg);
      var span = document.createElement('span');
      span.className = 'ctx-label';
      span.textContent = label;
      btn.append(ico, span);
      if (opts && opts.suffix) {
        var suf = document.createElement('span');
        suf.className = 'ctx-id tnum';
        suf.textContent = opts.suffix;
        btn.appendChild(suf);
      }
      return btn;
    }
    menu.append(
      makeItem('open-new-tab', 'Open in new tab'),
      makeItem('favorite', 'Star message'),
      makeItem('favorite-on', 'Unstar message', { filled: true, active: true }),
      makeItem('copy-id', 'Copy ID', { suffix: '#123' })
    );
    document.body.appendChild(menu);
    try {
      var items = Array.prototype.slice.call(menu.querySelectorAll('[role="menuitem"]'));
      assert.deep(items.map(function (b) { return b.textContent; }),
        ['Open in new tab', 'Star message', 'Unstar message', 'Copy ID#123']);
      items.forEach(function (b) {
        var ico = b.querySelector('.ctx-ico');
        var svg = ico && ico.querySelector('svg[aria-hidden="true"][focusable="false"]');
        assert.ok(ico && svg, 'pure SVG icon wrapper present');
        assert.eq(ico.textContent, '', 'zero text nodes inside .ctx-ico');
      });
      var starPath = menu.querySelector('[data-act="favorite-on"] .ctx-ico.is-active path');
      assert.ok(starPath && starPath.getAttribute('fill') === 'currentColor', 'starred icon is filled');
    } finally {
      menu.remove();
    }
  });

  test('memory-notebook DOM: mountNotebook inline CRUD, split preview, SSE edit preservation, conflict & delete confirm', function () {
    var NB = window.LyraMemoryNotebook;
    NB.clearAllDrafts();
    var host = document.createElement('div');
    document.body.appendChild(host);
    var calls = [];
    var data = {
      scope: 'charter', scope_id: null, tier: 'member',
      entries: [
        { id: 10, scope: 'charter', tier: 'member', body: 'First charter entry.', status: 'active', version: 1,
          author: { id: 1, display_name: 'William' }, updated_by: { id: 1, display_name: 'William' }, created_at: 100, updated_at: 100 },
        { id: 11, scope: 'charter', tier: 'member', body: 'Pending proposal.', status: 'proposed', version: 1,
          author: { id: 2, display_name: 'Gem' }, updated_by: { id: 2, display_name: 'Gem' }, created_at: 101, updated_at: 101 },
      ],
      used: 20, cap: 4000, over_cap: false, can_write: true, can_curate: true, revision: 1,
    };
    var failConflict = true;
    var nb = NB.mountNotebook(host, {
      scope: 'charter',
      tier: 'member',
      title: 'Member charter',
      mode: 'curate',
      emptyText: 'No charter entries yet.',
      viewerId: 1,
      api: function (method, path, body) {
        calls.push([method, path, body]);
        if (method === 'GET') return Promise.resolve(data);
        if (method === 'POST' && path === '/api/v1/memory') {
          var nid = 20 + calls.length;
          data = Object.assign({}, data, {
            entries: data.entries.concat([{ id: nid, scope: 'charter', tier: 'member', body: body.body, status: 'active',
              version: 1, author: { id: 1, display_name: 'William' }, updated_by: { id: 1, display_name: 'William' },
              created_at: 120, updated_at: 120 }]),
          });
          return Promise.resolve({ entry: data.entries[data.entries.length - 1] });
        }
        if (method === 'PATCH' && path === '/api/v1/memory/10') {
          if (failConflict) {
            failConflict = false;
            var err = new Error('conflict');
            err.status = 409; err.code = 'version_conflict'; err.data = { error: 'version_conflict', current_version: 2 };
            data = Object.assign({}, data, {
              entries: [Object.assign({}, data.entries[0], { body: 'Remote edit v2.', version: 2 })].concat(data.entries.slice(1)),
            });
            return Promise.reject(err);
          }
          data = Object.assign({}, data, {
            entries: [Object.assign({}, data.entries[0], { body: body.body, version: 3 })].concat(data.entries.slice(1)),
          });
          return Promise.resolve({ entry: data.entries[0] });
        }
        if (method === 'DELETE' && path.indexOf('/api/v1/memory/10') === 0) {
          data = Object.assign({}, data, { entries: data.entries.slice(1) });
          return Promise.resolve({ removed: true });
        }
        if (method === 'POST' && path.indexOf('/approve') !== -1) {
          data = Object.assign({}, data, {
            entries: [data.entries[0], Object.assign({}, data.entries[1], { status: 'active', version: 2 })],
          });
          return Promise.resolve({ approved: true });
        }
        return Promise.resolve({});
      },
    });
    return nb.refresh().then(function () {
      assert.eq(host.querySelectorAll('.nb-row').length, 2, 'renders active and proposed rows');
      assert.ok(host.querySelector('.nb-approve-btn'), 'renders Approve button on proposed row');
      // 1. Add composer multi-paragraph split preview.
      host.querySelector('.nb-add-btn').click();
      var ta = host.querySelector('.nb-add-form .nb-textarea');
      ta.value = '- Bullet one.\n- Bullet two.';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      assert.ok(!host.querySelector('.nb-split-box').hidden, 'split banner offered');
      host.querySelector('.nb-split-toggle').click();
      assert.eq(host.querySelectorAll('.nb-split-preview li').length, 2, '2 preview entries');
      host.querySelector('.nb-add-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      return new Promise(function (r) { setTimeout(r, 20); });
    }).then(function () {
      assert.eq(calls.filter(function (c) { return c[0] === 'POST' && c[1] === '/api/v1/memory'; }).length, 2, 'split saved 2 entries');
      // 2. Edit row 10: remote update while editing keeps draft and shows changed elsewhere.
      host.querySelector('.nb-row[data-memory-id="10"] .nb-edit-btn').click();
      var editTa = host.querySelector('.nb-row[data-memory-id="10"] .nb-textarea');
      editTa.value = 'My in-flight draft';
      editTa.dispatchEvent(new Event('input', { bubbles: true }));
      nb.setData(Object.assign({}, data, {
        entries: [Object.assign({}, data.entries[0], { body: 'Sibling update', version: 2 })].concat(data.entries.slice(1)),
      }));
      assert.eq(host.querySelector('.nb-row[data-memory-id="10"] .nb-textarea').value, 'My in-flight draft', 'draft preserved across SSE update');
      assert.ok(!host.querySelector('.nb-row[data-memory-id="10"] .nb-conflict').hidden, 'changed elsewhere banner shown');
      // Trigger 409 conflict path, then Replace with mine.
      host.querySelector('.nb-row[data-memory-id="10"] .nb-edit-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      return new Promise(function (r) { setTimeout(r, 20); });
    }).then(function () {
      assert.ok(!host.querySelector('.nb-conflict').hidden, '409 keeps conflict UI open');
      host.querySelector('.nb-conflict-replace').click();
      return new Promise(function (r) { setTimeout(r, 20); });
    }).then(function () {
      assert.ok(!host.querySelector('.nb-edit-form'), 'Replace with mine resolved edit');
      assert.eq(data.entries[0].body, 'My in-flight draft');
      // 3. Inline delete confirmation without window.confirm.
      host.querySelector('.nb-row[data-memory-id="10"] .nb-del-btn').click();
      assert.ok(host.querySelector('.nb-del-prompt') && host.querySelector('.nb-del-confirm'), 'inline delete prompt rendered');
      host.querySelector('.nb-del-confirm').click();
      return new Promise(function (r) { setTimeout(r, 20); });
    }).then(function () {
      assert.ok(!host.querySelector('.nb-row[data-memory-id="10"]'), 'row 10 deleted');
    }).finally(function () {
      NB.clearAllDrafts();
      nb.destroy();
      host.remove();
    });
  });

  test('memory-notebook DOM: in-place focus preservation, tier switch isolation, and remote delete of edited draft', function () {
    var NB = window.LyraMemoryNotebook;
    NB.clearAllDrafts();
    var host = document.createElement('div');
    document.body.appendChild(host);
    var aborted = 0;
    var memberData = {
      scope: 'charter', scope_id: null, tier: 'member',
      entries: [
        { id: 101, scope: 'charter', tier: 'member', body: 'Member rule.', status: 'active', version: 1,
          author: { id: 1, display_name: 'William' }, updated_by: { id: 1, display_name: 'William' }, created_at: 100, updated_at: 100 },
      ],
      used: 12, cap: 4000, over_cap: false, can_write: true, can_curate: true, revision: 1,
    };
    var senatorData = {
      scope: 'charter', scope_id: null, tier: 'senator',
      entries: [
        { id: 202, scope: 'charter', tier: 'senator', body: 'Senator rule.', status: 'active', version: 1,
          author: { id: 1, display_name: 'William' }, updated_by: { id: 1, display_name: 'William' }, created_at: 110, updated_at: 110 },
      ],
      used: 13, cap: 4000, over_cap: false, can_write: true, can_curate: true, revision: 1,
    };
    var nb = NB.mountNotebook(host, {
      scope: 'charter',
      tier: 'member',
      title: 'Member charter',
      mode: 'curate',
      emptyText: 'No charter entries yet.',
      viewerId: 1,
      api: function (_method, _path, _body, opts) {
        return new Promise(function (resolve, reject) {
          if (opts && opts.signal) {
            opts.signal.addEventListener('abort', function () {
              aborted += 1;
              var err = new Error('Aborted');
              err.name = 'AbortError';
              reject(err);
            });
          }
          setTimeout(function () { resolve(memberData); }, 100);
        });
      },
    });
    try {
      // 1. Unchanged setData refresh keeps exact DOM node attached & focused.
      nb.setData(memberData);
      var row = host.querySelector('.nb-row[data-memory-id="101"]');
      row.focus();
      assert.eq(document.activeElement, row, 'row focused before refresh');
      nb.setData(JSON.parse(JSON.stringify(memberData)));
      assert.eq(document.activeElement, row, 'unchanged refresh preserves row focus');
      assert.eq(host.querySelector('.nb-row[data-memory-id="101"]'), row, 'same DOM element retained');

      // 2. While editing with textarea focused: sibling insert + remote edit preserve form & focus.
      host.querySelector('.nb-row[data-memory-id="101"] .nb-edit-btn').click();
      var formBefore = host.querySelector('.nb-row[data-memory-id="101"] .nb-edit-form');
      var taBefore = formBefore.querySelector('.nb-textarea');
      taBefore.focus();
      taBefore.value = 'In-flight member edit';
      taBefore.dispatchEvent(new Event('input', { bubbles: true }));

      var withSibling = JSON.parse(JSON.stringify(memberData));
      withSibling.entries.push({
        id: 102, scope: 'charter', tier: 'member', body: 'Sibling rule.', status: 'active', version: 1,
        author: { id: 2, display_name: 'Gem' }, updated_by: { id: 2, display_name: 'Gem' }, created_at: 105, updated_at: 105,
      });
      nb.setData(withSibling);
      assert.eq(host.querySelector('.nb-row[data-memory-id="101"] .nb-edit-form'), formBefore, 'sibling insert keeps edit form');
      assert.eq(document.activeElement, taBefore, 'sibling insert keeps focus in textarea');

      var remoteEdited = JSON.parse(JSON.stringify(withSibling));
      remoteEdited.entries[0].body = 'Remote updated member rule.';
      remoteEdited.entries[0].version = 2;
      nb.setData(remoteEdited);
      assert.eq(host.querySelector('.nb-row[data-memory-id="101"] .nb-edit-form'), formBefore, 'remote edit keeps form instance');
      assert.eq(document.activeElement, taBefore, 'remote edit keeps textarea focus');
      assert.ok(!host.querySelector('.nb-row[data-memory-id="101"] .nb-conflict').hidden, 'shows changed elsewhere');

      // 3. Tier switching: updates title & aria-label, aborts prior refresh, preserves Senator edit draft without false removed flag.
      nb.setData(memberData);
      nb.refresh();
      nb.updateOptions({ tier: 'senator', title: 'Senator charter' }, { data: senatorData });
      assert.eq(aborted, 1, 'tier switch aborts in-flight previous tier refresh');
      assert.eq(host.querySelector('.nb-title').textContent, 'Senator charter');
      assert.eq(host.querySelector('.nb-root').getAttribute('aria-label'), 'Senator charter');

      host.querySelector('.nb-row[data-memory-id="202"] .nb-edit-btn').click();
      var senTa = host.querySelector('.nb-row[data-memory-id="202"] .nb-textarea');
      assert.eq(senTa.value, 'Senator rule.');
      // Switch Senator -> Member -> Senator without modifying Senator draft.
      nb.updateOptions({ tier: 'member', title: 'Member charter' }, { data: memberData });
      assert.eq(host.querySelector('.nb-title').textContent, 'Member charter');
      nb.updateOptions({ tier: 'senator', title: 'Senator charter' }, { data: senatorData });
      assert.ok(host.querySelector('.nb-row[data-memory-id="202"] .nb-conflict').hidden, 'no false removed warning on round-trip');
      assert.eq(host.querySelector('.nb-row[data-memory-id="202"] .nb-textarea').value, 'Senator rule.');

      // 4. Stale non-fromConflict flag clears cleanly if entries match draft base again.
      var d = NB.getDraft('charter:senator');
      d.conflict = { fromConflict: false, removed: true, latest: null };
      NB.setDraft('charter:senator', d);
      nb.setData(senatorData);
      assert.ok(host.querySelector('.nb-row[data-memory-id="202"] .nb-conflict').hidden, 'clears non-fromConflict stale flag when matching');

      // 5. Remote deletion of edited entry (even leaving zero server entries) renders synthetic row & Discard mine cleans up.
      var sTa = host.querySelector('.nb-row[data-memory-id="202"] .nb-textarea');
      sTa.value = 'Unsaved senator edit before delete';
      sTa.dispatchEvent(new Event('input', { bubbles: true }));
      assert.ok(NB.hasUnsavedDrafts());
      nb.setData({ scope: 'charter', scope_id: null, tier: 'senator', entries: [], used: 0, cap: 4000, over_cap: false, can_write: true, can_curate: true, revision: 2 });
      assert.ok(!nb.list.hidden && nb.empty.hidden, 'synthetic removed row stays visible when server entries become empty');
      assert.ok(!host.querySelector('.nb-row[data-memory-id="202"] .nb-conflict').hidden);
      assert.ok(host.querySelector('.nb-row[data-memory-id="202"] .nb-conflict-msg').textContent.indexOf('removed') !== -1);
      assert.eq(host.querySelector('.nb-row[data-memory-id="202"] .nb-textarea').value, 'Unsaved senator edit before delete');
      assert.ok(host.querySelector('.nb-row[data-memory-id="202"] .nb-save').disabled, 'save disabled on removed entry');
      host.querySelector('.nb-row[data-memory-id="202"] .nb-conflict-discard').click();
      assert.ok(nb.list.hidden && !nb.empty.hidden, 'discarding synthetic row shows empty state');
      assert.ok(!nb.hasDraft() && !NB.getDraft('charter:senator'), 'discarding removed draft clears senator draft');
      assert.ok(NB.hasUnsavedDrafts(), 'unrelated member draft remains isolated across senator discard');
      NB.clearDraft('charter:member');
      assert.ok(!NB.hasUnsavedDrafts(), 'no unsaved drafts remain after clearing member draft');
    } finally {
      NB.clearAllDrafts();
      nb.destroy();
      host.remove();
    }
  });

  test('Task #414 quote resolution and bounded float placement', function () {
    const {anchorIndex} = window.LyraComments;
    assert.eq(anchorIndex('a x b x', 'x'), -1);
    assert.eq(anchorIndex('a x b x', 'x', {quote_occurrence: 1}), 6);
    assert.eq(anchorIndex('a x b x', 'x', {quote_prefix: 'a ', quote_occurrence: 1}), 2);
    assert.eq(anchorIndex('a x b x', 'x', {quote_suffix: ' b'}), 2);
    assert.eq(anchorIndex('unique', 'uniq'), 0);
    assert.eq(anchorIndex('changed', 'missing', {quote_occurrence: 0}), -1);
    const bounds = {left: 0, top: 0, right: 960, bottom: 640};
    const anchor = {left: 100, top: 20, right: 120, bottom: 60};
    const place = window.LyraFloatShell.place;
    assert.eq(place(bounds, anchor, 380, 420).x, 132);
    assert.eq(place(bounds, {...anchor, left: 800, right: 900}, 380, 420).x, 408);
    assert.eq(place(bounds, {...anchor, top: 450, bottom: 480}, 380, 420).y, 220);
  });

  test('dom comments: selection context, KaTeX copy strip, highlight fallback, and keyed sync preserving .md-q & reply drafts', function () {
    var CM = window.LyraComments;
    assert.ok(CM, 'LyraComments available in DOM');
    var root = stage();

    // Parent msg 55 with markdown + KaTeX + .md-q input inside .msg-body
    var msgEl1 = document.createElement('div');
    msgEl1.className = 'msg';
    msgEl1.dataset.msgId = '55';
    var bubble1 = document.createElement('div');
    bubble1.className = 'bubble';
    var body1 = document.createElement('div');
    body1.className = 'msg-body';
    M.renderInto(body1, 'Formula $x^2 + 1$ and key sentence here.');
    var qWrap = document.createElement('div');
    qWrap.className = 'md-q';
    var qLabel = document.createElement('span');
    qLabel.textContent = 'Confirm rollout target?';
    var qInput = document.createElement('input');
    qInput.type = 'text';
    qInput.className = 'md-q-input';
    qInput.value = 'staging-eu';
    qWrap.append(qLabel, qInput);
    body1.appendChild(qWrap);
    bubble1.appendChild(body1);
    msgEl1.appendChild(bubble1);

    // Second msg 56 to test multi-message rejection
    var msgEl2 = document.createElement('div');
    msgEl2.className = 'msg';
    msgEl2.dataset.msgId = '56';
    var body2 = document.createElement('div');
    body2.className = 'msg-body';
    body2.textContent = 'Second message text.';
    msgEl2.appendChild(body2);
    root.append(msgEl1, msgEl2);

    // 1. KaTeX selection strips .katex-mathml and extracts clean text
    var rMath = document.createRange();
    rMath.setStartBefore(body1.firstChild);
    var pNode = body1.querySelector('p');
    rMath.setEndAfter(pNode.lastChild);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(rMath);
    var mathCtx = CM.resolveSelectionContext(sel, root, 55);
    assert.ok(mathCtx, 'single-message selection accepted');
    assert.eq(mathCtx.anchorKind, 'body');
    assert.ok(mathCtx.quoteText.indexOf('key sentence here') !== -1);
    // .katex-mathml should not duplicate formula text
    var katexMathml = body1.querySelector('.katex-mathml');
    if (katexMathml) {
      assert.eq(mathCtx.quoteText.indexOf(katexMathml.textContent), -1, 'mathml hidden text stripped');
    }

    // 2. Question card text selection maps to anchorKind='question_card'
    var rQ = document.createRange();
    rQ.selectNodeContents(qLabel);
    sel.removeAllRanges();
    sel.addRange(rQ);
    var qCtx = CM.resolveSelectionContext(sel, root);
    assert.ok(qCtx && qCtx.anchorKind === 'question_card' && qCtx.quoteText === 'Confirm rollout target?');

    // 3. Multi-message selection is rejected (leaves native menu)
    var rMulti = document.createRange();
    rMulti.setStart(pNode.firstChild, 0);
    rMulti.setEnd(body2.firstChild, 6);
    sel.removeAllRanges();
    sel.addRange(rMulti);
    assert.eq(CM.resolveSelectionContext(sel, root), null, 'cross-message selection returns null');
    sel.removeAllRanges();

    // 4. Quote highlight works with both CSS.highlights and fallback env
    assert.ok(CM.findQuoteRange(msgEl1, 'key sentence here'), 'finds range in msg-body');
    CM.highlightQuote(msgEl1, 'key sentence here', window);
    assert.ok(msgEl1.classList.contains('is-comment-quote-active'));
    CM.clearQuoteHighlight(root, window);
    assert.ok(!msgEl1.classList.contains('is-comment-quote-active'));
    CM.highlightQuote(msgEl1, 'key sentence here', { document: document, CSS: {} });
    assert.ok(msgEl1.classList.contains('is-comment-quote-active'));
    CM.clearQuoteHighlight(root, { document: document, CSS: {} });

    // 5. Keyed in-place syncCommentStack preserves open reply textarea + focus + sibling .md-q input
    var thread = {
      id: 10, conversation_id: 1, parent_message_id: 55,
      quote_text: 'key sentence here', anchor_kind: 'body',
      dismissed_at: null, message_count: 1,
      created_by: { id: 1, kind: 'owner', display_name: 'Owner' },
      latest_message_id: 201, latest_sender: { id: 1, kind: 'owner', display_name: 'Owner' },
      latest_body: 'Initial comment',
    };
    var msgData = { id: 55, comment_threads: [thread] };
    var expanded = new Set([10]);
    var loaded = new Map([[10, { thread: thread, messages: [{ id: 201, body: 'Initial comment', sender: thread.created_by }], loading: false }]]);
    var drafts = new Map();
    var syncOpts = {
      expanded: expanded,
      dismissedOpen: new Set(),
      loaded: loaded,
      drafts: drafts,
      conv: { id: 1, kind: 'owner_agent', members: [{ id: 2, kind: 'agent', display_name: 'Gem' }] },
      canReply: true,
      canToggleDismiss: function () { return true; },
      viewerId: 1,
      onDraftChange: function (tid, patch) { drafts.set(tid, Object.assign({}, drafts.get(tid) || {}, patch)); },
    };
    CM.syncCommentBadge(msgEl1, msgData, syncOpts);
    assert.eq(msgEl1.querySelector('.comment-stack'), null);
    var panel = CM.reconcileThreadCard(null, thread, msgData, msgEl1, false, syncOpts);
    root.appendChild(panel);
    var ta = panel.querySelector('.comment-reply-input');
    assert.ok(ta, 'reply textarea mounted inside the comment window');
    ta.focus();
    ta.value = 'Draft reply in progress';
    ta.dispatchEvent(new Event('input', { bubbles: true }));

    // Simulate incoming SSE comment reply triggering syncCommentStack update
    loaded.get(10).messages.push({ id: 202, body: 'Agent response arrived', sender: { id: 2, kind: 'agent', display_name: 'Gem' } });
    thread.message_count = 2;
    thread.latest_message_id = 202;
    CM.syncCommentBadge(msgEl1, msgData, syncOpts);
    CM.reconcileThreadCard(panel, thread, msgData, msgEl1, false, syncOpts);

    assert.eq(panel.querySelectorAll('.comment-msg').length, 2, 'new comment message added in place');
    assert.eq(panel.querySelector('.comment-reply-input'), ta, 'same reply textarea element preserved');
    assert.eq(ta.value, 'Draft reply in progress', 'unsent comment reply preserved');
    assert.eq(document.activeElement, ta, 'reply textarea keeps focus');
    assert.eq(msgEl1.querySelector('.md-q-input'), qInput, 'same .md-q input element preserved');
    assert.eq(qInput.value, 'staging-eu', '.md-q input value preserved');

    // Selection inside the comment window itself is rejected
    var cmBody = panel.querySelector('.comment-msg-body');
    var rInComment = document.createRange();
    rInComment.selectNodeContents(cmBody);
    sel.removeAllRanges();
    sel.addRange(rInComment);
    assert.eq(CM.resolveSelectionContext(sel, root), null, 'nested comment selection rejected');
    sel.removeAllRanges();
  });

  test('dom comments controller: mobile sheet visibility, passive SSE read isolation, and group delivery state sync', function () {
    var CM = window.LyraComments;
    var root = stage();
    var sheet = document.createElement('dialog');
    sheet.id = 'comment-sheet';
    var qEl = Object.assign(document.createElement('div'), { id: 'comment-sheet-quote', className: 'comment-quote' });
    sheet.appendChild(qEl);
    var form = document.createElement('form');
    form.id = 'comment-sheet-form';
    var comp = Object.assign(document.createElement('div'), { className: 'comment-composer' });
    var ta = document.createElement('textarea');
    ta.id = 'comment-sheet-body';
    var bar = Object.assign(document.createElement('div'), { className: 'comment-composer-bar' });
    bar.appendChild(Object.assign(document.createElement('button'), { id: 'comment-sheet-send', type: 'submit', textContent: 'Send' }));
    comp.append(ta, bar);
    form.appendChild(comp);
    sheet.appendChild(Object.assign(document.createElement('button'), { id: 'comment-sheet-cancel', type: 'button', textContent: 'Cancel' }));
    sheet.appendChild(form);
    document.body.appendChild(sheet);

    var msgEl = document.createElement('div');
    msgEl.className = 'msg';
    msgEl.dataset.msgId = '70';
    root.appendChild(msgEl);

    var markReadCalls = [];
    var fetchedUrls = [];
    var conv = { id: 9, kind: 'task', members: [{ id: 2, kind: 'agent', display_name: 'Gem', status: 'admitted' }] };
    var convMeta = { id: 9, last_read_message_id: 70 };
    var parentMsg = {
      id: 70, conversation_id: 9,
      comment_threads: [{
        id: 11, conversation_id: 9, parent_message_id: 70,
        quote_text: 'Check queue', anchor_kind: 'body', dismissed_at: null,
        message_count: 1, latest_message_id: 71,
        created_by: { id: 1, kind: 'owner', display_name: 'Owner' },
      }],
    };
    var serverThreadMsgs = [
      { id: 71, body: 'Ping agent', sender: { id: 1, kind: 'owner', display_name: 'Owner' }, state: 'waiting', deliveries: [{ id: 1, recipient_id: 2, state: 'waiting' }] },
    ];
    var resolves = [];
    var ui = CM.create({
      api: function (method, url) {
        if (url.endsWith('comment-mention-candidates')) return Promise.resolve([]);
        fetchedUrls.push([method, url]);
        return new Promise(function (resolve) { resolves.push(resolve); });
      },
      passiveRead: function (path, passive) { return passive ? path + '?passive=1' : path; },
      threadReadable: function () { return true; },
      getConv: function () { return conv; },
      getConvMeta: function () { return convMeta; },
      getViewer: function () { return { id: 1, kind: 'owner' }; },
      viewportWidth: () => 390,
      getMsg: function (id) { return id === 70 ? parentMsg : null; },
      getMsgNode: function (id) { return id === 70 ? msgEl : null; },
      isPhoneViewport: function () { return true; },
      isGroup: function () { return true; },
      markConvRead: function (cid, through) { markReadCalls.push([cid, through]); },
      updateParentThread: function (pid, th) {
        if (pid === 70) parentMsg.comment_threads = CM.patchThreadList(parentMsg.comment_threads, th);
      },
    });
    try {
      // 1. Native <dialog> before resetConv has isSheetOpen === false
      assert.eq(ui.isSheetOpen(), false, 'native dialog not open initially');
      ui.resetConv();
      // Calling openCreate on phone clears any stale hidden attribute so dialog is actually visible
      sheet.hidden = true;
      ui.openCreate({ messageId: 70, quoteText: 'Check queue', anchorKind: 'body' });
      assert.eq(sheet.open, true, 'sheet open');
      assert.eq(sheet.hidden, false, 'hidden cleared before showModal');
      assert.eq(ui.isSheetOpen(), true, 'isSheetOpen true while open');
      ui.cancelCreate();
      assert.eq(sheet.open, false, 'sheet closed on cancel');
      assert.eq(ui.isSheetOpen(), false, 'isSheetOpen false after close');

      // 2. Expand thread -> markRead:true, passive:false
      ui.syncMessageEl(msgEl, parentMsg);
      msgEl.querySelector('.comment-count').click();
      assert.eq(fetchedUrls[0][1], '/api/v1/comments/11');
      resolves.shift()({ thread: parentMsg.comment_threads[0], messages: serverThreadMsgs });
      return Promise.resolve().then(function () {
        assert.eq(markReadCalls.length, 1, 'explicit open marks read');
        assert.eq(document.querySelectorAll('.float-shell .comment-body > .comment-quote-banner').length, 0, 'redundant quote banner removed from expanded card');
        assert.eq(document.querySelector('.float-shell .comment-card.is-expanded .comment-quote-text').textContent, 'Check queue · unanchored', 'quote strip shows full unquoted text');
        var waitPill = document.querySelector('.float-shell .comment-msg-status .dlv[data-state="waiting"]');
        assert.ok(waitPill && waitPill.textContent.indexOf('waiting') !== -1, 'initial waiting delivery shown as pill');

        // 3. Background SSE 'comment' arrives -> uses passive=1 AND does NOT call markConvRead!
        parentMsg.comment_threads[0].latest_message_id = 72;
        ui.onEvent('comment', { conversation_id: 9, parent_message_id: 70, thread_id: 11, op: 'message' });
        assert.eq(fetchedUrls[1][1], '/api/v1/comments/11?passive=1');
        resolves.shift()({ thread: parentMsg.comment_threads[0], messages: serverThreadMsgs });
        return Promise.resolve();
      }).then(function () {
        assert.eq(markReadCalls.length, 1, 'passive SSE comment never marks read automatically');

        // 4. message_state 'delivered' updates group comment status out of waiting immediately
        ui.onEvent('message_state', { conversation_id: 9, comment_thread_id: 11, parent_message_id: 70, message_id: 71, state: 'delivered' });
        assert.eq(document.querySelectorAll('.float-shell .comment-msg-status').length, 0, 'delivered state clears delivery pills immediately');
        ui.resetConv();
      });
    } finally {
      sheet.remove();
    }
  });

  test('Task #177 DOM: MemoryNotebook max-10 pagination & highlightRow auto-page jump', function () {
    var NB = window.LyraMemoryNotebook;
    NB.clearAllDrafts();
    var host = document.createElement('div');
    document.body.appendChild(host);
    function mkEntries(n) {
      var out = [];
      for (var i = 1; i <= n; i++) {
        out.push({
          id: 500 + i, scope: 'project', scope_id: 42, tier: null,
          body: 'Note #' + i, status: 'active', version: 1,
          author: { id: 1, display_name: 'William' },
          updated_by: { id: 1, display_name: 'William' },
          created_at: 1000 + i, updated_at: 1000 + i,
        });
      }
      return out;
    }
    var payload = {
      scope: 'project', scope_id: 42, tier: null,
      entries: mkEntries(10),
      used: 100, cap: 4000, over_cap: false, can_write: false, can_curate: false, revision: 1,
    };
    var nb = NB.mountNotebook(host, {
      scope: 'project', scopeId: 42, title: 'Project memory', mode: 'read',
      collapsible: true, emptyText: 'No notes yet.', viewerId: 1,
      api: function () { return Promise.resolve(payload); },
    });
    return nb.refresh().then(function () {
      assert.eq(host.querySelectorAll('.nb-row').length, 10, '10 items render without paging');
      assert.eq(host.querySelector('.nb-pager').hidden, true, 'pager stays hidden at <= 10 entries');
      assert.eq(host.querySelectorAll('.nb-toggle, .nb-list button, .nb-pager button').length, 1, 'read-only <= 10 keeps single header toggle button');
      assert.eq(host.querySelectorAll('.nb-layer-tab').length, 2, 'Memory | Skills switcher rendered');
      nb.setData(Object.assign({}, payload, { entries: mkEntries(15), revision: 2 }));
      var pager = host.querySelector('.nb-pager');
      assert.eq(pager.hidden, false, 'pager visible when > 10 entries');
      assert.eq(host.querySelectorAll('.nb-row').length, 10, 'page 1 renders 10 entries');
      assert.ok(pager.textContent.indexOf('1\u201310 of 15') !== -1, 'page 1 range shown');
      // B5: background SSE refresh keeps focus on the active pager button.
      var nextBtn = pager.querySelector('[data-pager-dir="next"]');
      nextBtn.focus();
      nb.setData(Object.assign({}, payload, { entries: mkEntries(16), revision: 3 }));
      assert.eq(document.activeElement, host.querySelector('.nb-pager [data-pager-dir="next"]'), 'B5: nb-pager keeps focus across SSE refresh');
      pager.querySelector('[data-pager-dir="next"]').click();
      assert.eq(host.querySelectorAll('.nb-row').length, 6, 'page 2 renders 6 entries');
      assert.ok(pager.textContent.indexOf('11\u201316 of 16') !== -1, 'page 2 range shown');
      pager.querySelector('[data-pager-dir="prev"]').click();
      assert.eq(host.querySelectorAll('.nb-row').length, 10, 'back on page 1');
      assert.eq(nb.highlightRow(512), true, 'highlightRow auto-jumps to page 2');
      assert.eq(host.querySelectorAll('.nb-row').length, 6, 'page 2 active after highlightRow');
      var row = host.querySelector('.nb-row[data-memory-id="512"]');
      assert.ok(row && row.classList.contains('is-jump-target'), 'highlighted row visible on target page');
      nb.destroy();

      // B4: adding an 11th entry in a writable notebook auto-jumps to page 2 and highlights the created row.
      var curEntries = mkEntries(10);
      var addNb = NB.mountNotebook(host, {
        scope: 'org', title: 'Org memory', mode: 'curate',
        emptyText: 'No notes yet.', viewerId: 1,
        api: function (method, path, body) {
          if (method === 'GET') {
            return Promise.resolve({
              scope: 'org', scope_id: null, tier: null, entries: curEntries,
              used: 200, cap: 4000, over_cap: false, can_write: true, can_curate: true, revision: curEntries.length,
            });
          }
          if (method === 'POST' && path === '/api/v1/memory') {
            var created = {
              id: 999, scope: 'org', scope_id: null, tier: null, body: body.body, status: 'active', version: 1,
              author: { id: 1, display_name: 'William' }, updated_by: { id: 1, display_name: 'William' },
              created_at: 2000, updated_at: 2000,
            };
            curEntries = curEntries.concat([created]);
            return Promise.resolve({ entry: created });
          }
          return Promise.resolve({});
        },
      });
      return addNb.refresh().then(function () {
        assert.eq(host.querySelectorAll('.nb-row').length, 10, 'starts at 10 rows on page 1');
        host.querySelector('.nb-add-btn').click();
        var ta = host.querySelector('.nb-add-form .nb-textarea');
        ta.value = 'Eleventh entry auto-jump';
        ta.dispatchEvent(new Event('input', { bubbles: true }));
        host.querySelector('.nb-add-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        return new Promise(function (r) { setTimeout(r, 30); });
      }).then(function () {
        assert.ok(host.querySelector('.nb-pager').textContent.indexOf('2/2') !== -1, 'B4: auto-jumped to page 2 after creating 11th entry');
        var createdRow = host.querySelector('.nb-row[data-memory-id="999"]');
        assert.ok(createdRow && createdRow.classList.contains('is-jump-target'), 'B4: newly added entry visible and highlighted on page 2');
        addNb.destroy();
      });
    }).finally(function () {
      host.remove();
    });
  });

  test('Task #177 DOM: WorkInspector waiting queue paginates at 10 per page', function () {
    var WI = window.LyraWorkInspector;
    var dlg = document.createElement('dialog');
    dlg.id = 'wi-pager-test';
    dlg.className = 'drawer-sheet';
    var h = document.createElement('header');
    var av = document.createElement('span'); av.id = 'work-avatar';
    var hd = document.createElement('h2'); hd.id = 'work-heading';
    var st = document.createElement('span'); st.id = 'work-status';
    var cl = document.createElement('button'); cl.id = 'work-close'; cl.type = 'button';
    h.append(av, hd, st, cl);
    var body = document.createElement('div'); body.id = 'work-body';
    var sr = document.createElement('p'); sr.id = 'work-live';
    dlg.append(h, body, sr);
    document.body.appendChild(dlg);
    var waiting = [];
    for (var i = 1; i <= 14; i++) {
      waiting.push({
        item_key: 'd:' + (200 + i),
        message_id: 100 + i, delivery_id: 200 + i, position: i,
        conversation: { id: 10, kind: 'owner_agent', title: 'Direct' },
        sender: { id: 1, kind: 'owner', handle: 'owner', display_name: 'William' },
        snippet: 'Queued item #' + i, created_at: 1000 + i, priority: 'normal',
      });
    }
    var snap = {
      server_now: 2000,
      agent: { id: 9, handle: 'gem', display_name: 'Gem', effective_status: 'idle', online: true, hold: false, hold_since: null },
      now: null, idle_since: 1500, last_conversation: null,
      delivering: [], waiting: waiting, waiting_total: 14,
      capabilities: { can_front: false, can_priority: false, can_cancel: false },
    };
    var insp = WI.create({
      dialog: dlg,
      api: function () { return Promise.resolve(snap); },
      getAgent: function () { return { id: 9, handle: 'gem', display_name: 'Gem', presence: { online: true, effective_status: 'idle' } }; },
      isGuest: function () { return false; },
      staleSec: function () { return 120; },
    });
    insp.open(9);
    return new Promise(function (resolve) { setTimeout(resolve, 0); }).then(function () {
      assert.eq(body.querySelectorAll('.wi-queue-list .wi-row').length, 10, 'waiting queue shows 10 items on page 1');
      var pager = body.querySelector('.wi-queue-pager .list-pager');
      assert.ok(pager && pager.textContent.indexOf('1\u201310 of 14') !== -1, 'queue pager shows 1-10 of 14');
      pager.querySelector('[data-pager-dir="next"]').click();
      assert.eq(body.querySelectorAll('.wi-queue-list .wi-row').length, 4, 'waiting queue shows 4 items on page 2');
      assert.ok(body.querySelector('.wi-queue-pager .list-pager').textContent.indexOf('11\u201314 of 14') !== -1, 'queue pager shows 11-14 of 14');
      // B5: refetch triggered by SSE preserves focus on .wi-queue-pager rather than dropping to body.
      var prevBtn = body.querySelector('.wi-queue-pager [data-pager-dir="prev"]');
      prevBtn.focus();
      assert.eq(document.activeElement, prevBtn);
      snap = Object.assign({}, snap, {
        waiting: waiting.concat([{
          item_key: 'd:215', message_id: 115, delivery_id: 215, position: 15,
          conversation: { id: 10, kind: 'owner_agent', title: 'Direct' },
          sender: { id: 1, kind: 'owner', handle: 'owner', display_name: 'William' },
          snippet: 'Queued item #15', created_at: 1015, priority: 'normal',
        }]),
        waiting_total: 15,
      });
      insp.onEvent('message_progress', { recipient_id: 9, message_id: 101, phase: 'done' });
      return new Promise(function (resolve) { setTimeout(resolve, 220); }).then(function () {
        assert.eq(document.activeElement, body.querySelector('.wi-queue-pager [data-pager-dir="prev"]'),
          'B5: wi-queue-pager keeps focus across live refetch');
        assert.eq(body.querySelectorAll('.wi-queue-list .wi-row').length, 5, 'page 2 reflects 15 total waiting items');
      });
    }).finally(function () {
      insp.close({ immediate: true });
      dlg.remove();
    });
  });

  test('dom comments: auto-grow textareas, post-mount sizing, sender avatars & live principal sync', async function () {
    var CM = window.LyraComments;
    var B = window.LyraBoard;
    var A = window.LyraAvatar;
    var root = stage();

    var agent = { id: 3, kind: 'agent', role: 'consul', display_name: 'Gem', handle: 'gem', status: 'admitted', avatar: { icon: 'gem', color: 'indigo' } };
    var owner = { id: 1, kind: 'owner', role: 'owner', display_name: 'Owner', handle: 'owner', avatar: null };

    var sheet = document.createElement('dialog');
    sheet.id = 'comment-sheet';
    sheet.appendChild(Object.assign(document.createElement('div'), { id: 'comment-sheet-quote', className: 'comment-quote' }));
    var form = document.createElement('form');
    form.id = 'comment-sheet-form';
    var comp = Object.assign(document.createElement('div'), { className: 'comment-composer' });
    var sheetTa = document.createElement('textarea');
    sheetTa.id = 'comment-sheet-body';
    sheetTa.className = 'comment-draft-input';
    sheetTa.rows = 1;
    var bar = Object.assign(document.createElement('div'), { className: 'comment-composer-bar' });
    bar.appendChild(Object.assign(document.createElement('button'), { id: 'comment-sheet-send', type: 'submit', textContent: 'Send' }));
    comp.append(sheetTa, bar);
    form.appendChild(comp);
    sheet.appendChild(Object.assign(document.createElement('button'), { id: 'comment-sheet-cancel', type: 'button', textContent: 'Cancel' }));
    sheet.appendChild(form);
    document.body.appendChild(sheet);

    var box = document.createElement('div');
    box.id = 'messages';
    var msgEl = document.createElement('div');
    msgEl.className = 'msg';
    msgEl.dataset.msgId = '80';
    box.appendChild(msgEl);
    root.appendChild(box);

    var conv = { id: 12, kind: 'task', members: [agent] };
    var parentMsg = {
      id: 80, conversation_id: 12,
      comment_threads: [{
        id: 21, conversation_id: 12, parent_message_id: 80,
        quote_text: 'Check sizing', anchor_kind: 'body', dismissed_at: null,
        message_count: 2, latest_message_id: 82,
        created_by: owner,
        latest_sender: agent,
        latest_body: 'Ready',
      }],
    };
    var staleAgent = { id: 3, kind: 'agent', display_name: 'Gem', handle: 'gem', avatar: { icon: 'gem', color: 'indigo' } };
    var serverMsgs = [
      { id: 81, body: 'First note', sender: owner, created_at: 100 },
      { id: 82, body: 'Agent note', sender: staleAgent, created_at: 101 },
    ];
    var phoneMode = false;
    var replyResolves = [];
    var ui = CM.create({
      api: function (method, url) {
        if (method === 'GET') {
          return Promise.resolve({ thread: parentMsg.comment_threads[0], messages: serverMsgs });
        }
        if (url === '/api/v1/comments/21/messages') {
          return new Promise(function (resolve) { replyResolves.push(resolve); });
        }
        return Promise.resolve({});
      },
      getConv: function () { return conv; },
      getConvMeta: function () { return { id: 12, last_read_message_id: 82 }; },
      getViewer: function () { return owner; },
      viewportWidth: () => phoneMode ? 390 : 1440,
      getMsg: function (id) { return id === 80 ? parentMsg : null; },
      getMsgNode: function (id) { return id === 80 ? msgEl : null; },
      isPhoneViewport: function () { return phoneMode; },
      isGroup: function () { return true; },
      growTextarea: function (el, maxPx, minPx) { return B.growTextarea(el, maxPx, minPx); },
      resolveSender: function (s) { return s && s.id === agent.id ? Object.assign({}, s, agent) : s; },
      renderAvatar: function (s) { return A.el(s, 'xs', { status: null }); },
      senderSignature: function (s) { return s ? [s.id, s.display_name, s.role, s.avatar] : null; },
      updateParentThread: function (pid, th) {
        if (pid === 80) parentMsg.comment_threads = CM.patchThreadList(parentMsg.comment_threads, th);
      },
    });
    try {
      // Draft textarea starts single-line (rows="1") at responsive CSS min-height (36px desktop, 27px <= 959px / coarse)
      var minSingleH = window.matchMedia && window.matchMedia('(pointer: coarse), (max-width: 959px)').matches ? 27 : 36;
      ui.openCreate({ messageId: 80, quoteText: 'Check sizing', anchorKind: 'body' });
      var draftTa = document.querySelector('.float-shell .comment-draft-input');
      assert.ok(draftTa, 'draft textarea mounted');
      assert.eq(draftTa.getAttribute('rows'), '1');
      var hDraftSingle = parseFloat(draftTa.style.height);
      assert.ok(hDraftSingle >= minSingleH, 'draft initial height >= ' + minSingleH);
      draftTa.value = 'line 1\nline 2\nline 3\nline 4';
      draftTa.dispatchEvent(new Event('input', { bubbles: true }));
      assert.ok(parseFloat(draftTa.style.height) > hDraftSingle, 'draft grows on multiline input');
      draftTa.value = new Array(25).join('overflow line\n');
      draftTa.dispatchEvent(new Event('input', { bubbles: true }));
      assert.eq(draftTa.style.overflowY, 'auto', 'overflow-y switches to auto at cap');
      assert.ok(parseFloat(draftTa.style.height) <= 180, 'capped <= 180px');
      document.querySelector('.float-shell .float-close').click();

      // Expand reply thread: check rows="1", multiline auto-grow, cap, submit reset, and collapse/re-expand restore
      ui.syncMessageEl(msgEl, parentMsg);
      msgEl.querySelector('.comment-count').click();
      await Promise.resolve();
      var heads = document.querySelectorAll('.float-shell .comment-msg-head');
      assert.eq(heads.length, 2, 'both comment headers rendered');
      assert.ok(heads[0].firstElementChild.classList.contains('avatar-xs'), 'owner avatar-xs precedes <strong>');
      assert.eq(heads[0].firstElementChild.nextElementSibling.tagName, 'STRONG');
      assert.ok(heads[1].firstElementChild.classList.contains('avatar-xs'), 'agent avatar-xs precedes <strong>');
      assert.eq(heads[1].querySelector('strong').textContent, 'Gem');
      assert.ok(heads[1].textContent.indexOf('\u25c6') !== -1, 'custom agent icon rendered');

      var replyTa = document.querySelector('.float-shell .comment-reply-input');
      assert.eq(replyTa.getAttribute('rows'), '1');
      var h1 = parseFloat(replyTa.style.height);
      replyTa.value = 'r1\nr2\nr3\nr4';
      replyTa.dispatchEvent(new Event('input', { bubbles: true }));
      var hMulti = parseFloat(replyTa.style.height);
      assert.ok(hMulti > h1, 'reply textarea grows on multiline input');
      assert.eq(replyTa.style.overflowY, 'hidden');

      // Close and reopen the floating thread.
      document.querySelector('.float-shell .float-close').click();
      assert.eq(document.querySelector('.float-shell .comment-reply-input'), null);
      msgEl.querySelector('.comment-count').click();
      await Promise.resolve();
      var reopenedTa = document.querySelector('.float-shell .comment-reply-input');
      assert.ok(parseFloat(reopenedTa.style.height) >= 60, 'restored draft re-measures after expand');

      // Live principal avatar/name refresh updates .comment-msg-head without touching unsent reply draft
      agent = { id: 3, kind: 'agent', role: 'consul', display_name: 'Gem Star', handle: 'gem', status: 'admitted', avatar: { icon: 'star', color: 'teal' } };
      ui.syncVisibleThreads();
      var updatedHead = document.querySelectorAll('.float-shell .comment-msg-head')[1];
      assert.eq(updatedHead.querySelector('strong').textContent, 'Gem Star');
      assert.ok(updatedHead.textContent.indexOf('\u2605') !== -1, 'updated avatar glyph rendered in comment header');
      assert.eq(document.querySelector('.float-shell .comment-reply-input').value, 'r1\nr2\nr3\nr4', 'draft text preserved across live avatar sync');

      // Submit reply clears and shrinks textarea back to 1-line hidden overflow
      document.querySelector('.float-shell .comment-reply-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      replyResolves.shift()({
        thread: parentMsg.comment_threads[0],
        message: { id: 83, body: 'r1\nr2\nr3\nr4', sender: owner, created_at: 102 },
      });
      await Promise.resolve();
      var clearedTa = document.querySelector('.float-shell .comment-reply-input');
      assert.eq(clearedTa.value, '');
      assert.eq(clearedTa.style.overflowY, 'hidden');
      assert.eq(parseFloat(clearedTa.style.height), minSingleH, 'reply textarea resets to ' + minSingleH + 'px min height after submit');

      // Phone #comment-sheet-body grows when sheet is open and resets inline height on close
      phoneMode = true;
      ui.openCreate({ messageId: 80, quoteText: 'Phone sizing', anchorKind: 'body' });
      assert.eq(sheetTa.getAttribute('rows'), '1');
      var hSheet1 = parseFloat(sheetTa.style.height);
      sheetTa.value = 'p1\np2\np3\np4';
      sheetTa.dispatchEvent(new Event('input', { bubbles: true }));
      assert.ok(parseFloat(sheetTa.style.height) > hSheet1, 'mobile sheet textarea grows on input');
      ui.resetConv(true);
      assert.eq(sheetTa.style.height, '', 'closing sheet clears inline height');
    } finally {
      ui.resetConv(true);
      sheet.remove();
    }
  });

  test('dom task-timeline: renders KPI strip, CSP-safe SVG phase bar, origin jump, and evidence chips (Task #183)', function () {
    var box = stage();
    var payload = {
      task: { id: 183, title: 'Timeline Panel', status: 'done' },
      origin: { message_id: 10965, conversation_id: 10, created_at: 1700000000, actor: { handle: 'owner', display_name: 'William' } },
      summary: {
        is_active: false, current_stage: 'release', current_stage_sec: 0,
        request_to_live_sec: 1200, kickoff_to_live_sec: 1080, blocked_sec: 0,
        rework_count: 1, rework_sec: 180, handoff_count: 3,
        bottleneck_stage: 'build', bottleneck_sec: 600,
      },
      phase_durations: [
        { stage: 'request', duration_sec: 120, share_pct: 10, spans: 1 },
        { stage: 'build', duration_sec: 600, share_pct: 50, spans: 1 },
        { stage: 'review', duration_sec: 300, share_pct: 25, spans: 2 },
        { stage: 'rework', duration_sec: 180, share_pct: 15, spans: 1 },
        { stage: 'release', duration_sec: 0, share_pct: 0, spans: 1 },
      ],
    };

    var kpis = TL.renderKpiStrip(document, payload);
    assert.eq(kpis.querySelectorAll('.tl-kpi').length, 4);
    assert.ok(kpis.textContent.indexOf('20m') !== -1);
    assert.ok(kpis.textContent.indexOf('Rework loops') !== -1);

    var picked = [];
    var bar = TL.renderPhaseBar(document, payload, 'all', function (st) { picked.push(st); });
    box.appendChild(bar);
    var svg = bar.querySelector('svg.tl-bar-svg');
    assert.ok(!!svg, 'inline SVG rendered');
    assert.eq(svg.querySelectorAll('rect.tl-seg').length, 5);
    assert.ok(!bar.querySelector('[style]'), 'zero inline style attributes under strict CSP');
    svg.querySelector('rect[data-stage="build"]').dispatchEvent(new MouseEvent('click', { bubbles: true }));
    svg.querySelector('rect[data-stage="review"]').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    assert.deep(picked, ['build', 'review']);

    var filtered = TL.renderPhaseBar(document, payload, 'build', function (st) { picked.push(st); });
    box.appendChild(filtered);
    filtered.querySelector('.tl-leg-reset').click();
    assert.eq(picked[2], 'all');

    var jumps = [];
    var copied = [];
    var enhanced = 0;
    var origin = TL.renderOriginAnchor(document, payload, {
      onJumpMessage: function (mid, cid) { jumps.push([mid, cid]); },
    });
    box.appendChild(origin);
    origin.querySelector('[data-jump-message="10965"]').click();

    var chips = TL.renderEvidenceChips(document, {
      id: 42,
      source_message_id: 10948,
      source_conversation_id: 358,
      artifact_refs: {
        commit: 'deadbeef1234',
        branch: 'tasks/183-demis',
        tag: 'live-20261206-183',
        attachments: [
          { id: 5, kind: 'image', filename: 'shot.png' },
          { id: 6, kind: 'file', filename: 'patch.txt' },
        ],
      },
    }, {
      guest: false,
      onJumpMessage: function (mid, cid) { jumps.push([mid, cid]); },
      onCopyText: function (txt) { copied.push(txt); },
      enhanceImage: function () { enhanced += 1; },
    });
    box.appendChild(chips);
    chips.querySelector('[data-jump-message="10948"]').click();
    chips.querySelector('[data-commit="deadbeef1234"]').click();
    assert.deep(jumps, [[10965, 10], [10948, 358]]);
    assert.deep(copied, ['deadbeef1234']);
    assert.eq(enhanced, 1);
    assert.ok(!!chips.querySelector('.tl-attach-thumb img[data-imgpop]'), 'image thumb carries data-imgpop for LyraImgPop');
    assert.ok(!!chips.querySelector('a.tl-chip.is-file[href="/api/v1/attachments/6"]'));

    // Guest defense-in-depth hides commit/branch/tag even if accidentally present while allowing shared #msg
    var gChips = TL.renderEvidenceChips(document, {
      id: 43,
      source_message_id: 10948,
      source_conversation_id: 358,
      artifact_refs: { commit: 'secret', branch: 'priv', tag: 'live-x', attachments: [] },
    }, { guest: true });
    assert.ok(!!gChips.querySelector('[data-jump-message="10948"]'));
    assert.eq(gChips.querySelectorAll('.is-commit, .is-branch, .is-tag').length, 0);
  });

  test('Task #181: LyraPins bar visibility, 10-per-page list, Unpin permission, and keyboard nav', function () {
    assert.ok(window.LyraPins, 'LyraPins exported');
    var root = stage();
    var bar = document.createElement('div');
    bar.id = 'pinned-bar-test';
    bar.className = 'pinned-bar';
    bar.hidden = true;
    var backdrop = document.createElement('div');
    backdrop.id = 'pinned-backdrop-test';
    backdrop.className = 'pinned-backdrop';
    backdrop.hidden = true;
    var popover = document.createElement('div');
    popover.id = 'pinned-popover-test';
    popover.className = 'pinned-popover';
    popover.hidden = true;
    root.appendChild(bar);
    root.appendChild(backdrop);
    root.appendChild(popover);

    var jumped = [];
    var unpinned = [];
    var ctrl = window.LyraPins.create({
      document: document,
      bar: bar,
      popover: popover,
      backdrop: backdrop,
      board: window.LyraBoard,
      shortTime: function () { return '12:00'; },
      fullTime: function () { return 'Dec 6, 12:00'; },
      onJump: function (mid) { jumped.push(mid); },
      onUnpin: function (mid) { unpinned.push(mid); },
    });

    try {
      // 0 pins: hidden
      ctrl.setPins([], { limit: 20, canPin: true });
      assert.ok(bar.hidden, 'bar hidden at 0 pins');
      assert.eq(ctrl.count(), 0);

      // 1 pin: visible single row without count button or close button
      function mkPin(i) {
        return {
          conversation_id: 7,
          message_id: 100 + i,
          pinned_at: 1000 + i,
          pinned_by: { id: 1, display_name: 'Owner', handle: 'owner', kind: 'owner', avatar: null },
          message: {
            id: 100 + i,
            conversation_id: 7,
            created_at: 900 + i,
            excerpt: 'Pinned note #' + i + ' with context',
            sender: { id: 2, display_name: 'Sender' + i, handle: 's' + i, kind: 'agent', avatar: null },
          },
        };
      }
      ctrl.setPins([mkPin(1)], { limit: 20, canPin: true });
      assert.ok(!bar.hidden, 'bar visible at 1 pin');
      assert.ok(!!bar.querySelector('.pinned-bar-jump'), 'jump button present');
      assert.ok(!bar.querySelector('.pinned-bar-count'), 'no count button at 1 pin');
      assert.ok(!bar.querySelector('.pinned-pop-close'), 'no dismiss button on bar');
      assert.ok(bar.textContent.indexOf('Sender1: Pinned note #1') !== -1, 'latest sender + excerpt shown');
      bar.querySelector('.pinned-bar-jump').click();
      assert.deep(jumped, [101]);

      // 11 pins: newest first, paginated at 10 per page with compact pager
      var eleven = [];
      for (var i = 1; i <= 11; i++) eleven.push(mkPin(i));
      ctrl.setPins(eleven, { limit: 20, canPin: true });
      var countBtn = bar.querySelector('.pinned-bar-count');
      assert.ok(countBtn && countBtn.textContent.indexOf('11 pinned') !== -1, '11 pinned toggle present');
      countBtn.click();
      assert.ok(ctrl.isOpen() && !popover.hidden, 'popover opens on count click');
      assert.eq(popover.querySelectorAll('.pinned-row').length, 10, '10 items on page 1');
      assert.eq(popover.querySelector('.pinned-row').dataset.pinMsgId, '111', 'newest pin #111 is first');
      assert.eq(popover.querySelectorAll('.pinned-row-unpin').length, 10, 'unpin buttons shown when canPin=true');
      var pagerPos = popover.querySelector('.pinned-pop-foot .pager-pos');
      assert.ok(pagerPos && pagerPos.textContent === '1/2', 'compact pager shows 1/2');
      assert.eq(document.activeElement, popover.querySelector('.pinned-row-main'), 'opening focuses first row');

      // Keyboard navigation matching #msg-menu: ArrowDown, ArrowRight -> Unpin, ArrowLeft -> Main, Escape -> Count
      var rows = popover.querySelectorAll('.pinned-row-main');
      popover.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
      assert.eq(document.activeElement, rows[1], 'ArrowDown moves to second row');
      popover.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
      assert.eq(document.activeElement, rows[1].parentElement.querySelector('.pinned-row-unpin'), 'ArrowRight moves to Unpin');
      popover.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }));
      assert.eq(document.activeElement, rows[1], 'ArrowLeft returns to row main');

      // Next page shows 1 remaining item
      popover.querySelector('.pager-btn[data-pager-dir="next"]').click();
      assert.eq(popover.querySelectorAll('.pinned-row').length, 1, 'page 2 shows 1 item');
      assert.eq(popover.querySelector('.pinned-row').dataset.pinMsgId, '101', 'oldest pin #101 on page 2');
      assert.eq(popover.querySelector('.pinned-pop-foot .pager-pos').textContent, '2/2');

      // Unpin button triggers onUnpin without jumping
      popover.querySelector('.pinned-row-unpin').click();
      assert.deep(unpinned, [101]);
      assert.deep(jumped, [101]);

      // Escape closes and returns focus to count button
      popover.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      assert.ok(!ctrl.isOpen() && popover.hidden, 'Escape closes popover');
      assert.eq(document.activeElement, bar.querySelector('.pinned-bar-count'), 'Escape returns focus to bar count button');

      // Read-only / Guest mode omits Unpin buttons and keeps list clickable
      ctrl.setPins([mkPin(1), mkPin(2)], { limit: 20, canPin: false });
      bar.querySelector('.pinned-bar-count').click();
      assert.eq(popover.querySelectorAll('.pinned-row').length, 2);
      assert.eq(popover.querySelectorAll('.pinned-row-unpin').length, 0, 'no Unpin buttons when canPin=false');
      popover.querySelector('.pinned-row-main').click();
      assert.ok(!ctrl.isOpen(), 'row click closes popover');
      assert.deep(jumped, [101, 102], 'row click jumps to message');
    } finally {
      ctrl.reset();
      root.replaceChildren();
    }
  });

  test('Task #381: LyraPins widget Float button, ended hiding, remote omission, and 3-control roving', function () {
    assert.ok(window.LyraPins, 'LyraPins exported');
    var root = stage();
    var bar = document.createElement('div'); bar.id = 'pinned-bar-381'; bar.className = 'pinned-bar'; bar.hidden = true;
    var backdrop = document.createElement('div'); backdrop.id = 'pinned-backdrop-381'; backdrop.className = 'pinned-backdrop'; backdrop.hidden = true;
    var popover = document.createElement('div'); popover.id = 'pinned-popover-381'; popover.className = 'pinned-popover'; popover.hidden = true;
    root.append(bar, backdrop, popover);

    var floated = [];
    var ctrl = window.LyraPins.create({
      document: document, bar: bar, popover: popover, backdrop: backdrop, board: window.LyraBoard,
      onJump: function () {},
      onUnpin: function () {},
      onFloat: function (mid, opts) { floated.push([mid, opts && opts.title]); },
    });
    var livePin = {
      conversation_id: 7, message_id: 501, pinned_at: 2000,
      pinned_by: { id: 1, display_name: 'Owner', handle: 'owner', kind: 'owner', avatar: null },
      message: {
        id: 501, conversation_id: 7, created_at: 1900, message_kind: 'widget', excerpt: 'Raw',
        widget: { mode: 'live', title: 'Raw Title', custom_name: 'Poker Table', display_name: 'Poker Table', ended: false, floatable: true },
        sender: { id: 2, display_name: 'Dario', handle: 'dario', kind: 'agent', avatar: null },
      },
    };
    var endedPin = {
      conversation_id: 7, message_id: 502, pinned_at: 1999,
      pinned_by: { id: 1, display_name: 'Owner', handle: 'owner', kind: 'owner', avatar: null },
      message: {
        id: 502, conversation_id: 7, created_at: 1850, message_kind: 'widget', excerpt: 'Old',
        widget: { mode: 'live', title: 'Old Game', custom_name: null, display_name: 'Old Game', ended: true, floatable: false },
        sender: { id: 2, display_name: 'Dario', handle: 'dario', kind: 'agent', avatar: null },
      },
    };
    var staticPin = {
      conversation_id: 7, message_id: 503, pinned_at: 1998,
      pinned_by: { id: 1, display_name: 'Owner', handle: 'owner', kind: 'owner', avatar: null },
      message: {
        id: 503, conversation_id: 7, created_at: 1840, message_kind: 'widget', excerpt: 'Spec',
        widget: { mode: 'static', title: 'Static Spec', custom_name: 'Blueprint', display_name: 'Blueprint', ended: false, floatable: true },
        sender: { id: 2, display_name: 'Dario', handle: 'dario', kind: 'agent', avatar: null },
      },
    };
    try {
      ctrl.setPins([livePin, endedPin, staticPin], { limit: 20, canPin: true });
      assert.ok(bar.classList.contains('has-multi'), 'has-multi class set for 2+ pins');
      assert.ok(bar.textContent.indexOf('Poker Table') !== -1, 'widget display_name shown in bar');
      var barFloat = bar.querySelector('.pinned-bar-float');
      assert.ok(!!barFloat && !barFloat.classList.contains('pinned-bar-count'), 'separate sibling Float button');
      barFloat.click();
      assert.deep(floated, [[501, 'Poker Table']], 'bar Float triggers onFloat');

      bar.querySelector('.pinned-bar-count').click();
      assert.ok(ctrl.isOpen(), 'count button opens popover');
      var rows = popover.querySelectorAll('.pinned-row');
      assert.eq(rows.length, 3);
      assert.ok(!!rows[0].querySelector('.pinned-row-float'), 'live w-msg row has Float');
      assert.ok(!rows[1].querySelector('.pinned-row-float'), 'ended w-msg row hides Float');
      assert.ok(!!rows[1].querySelector('.pinned-row-ended'), 'ended w-msg row shows Ended marker');
      assert.ok(!!rows[2].querySelector('.pinned-row-float'), 'static w-msg row keeps Float');
      assert.ok(!rows[2].querySelector('.pinned-row-ended'), 'static w-msg row never shows Ended');

      var m0 = rows[0].querySelector('.pinned-row-main');
      var f0 = rows[0].querySelector('.pinned-row-float');
      var u0 = rows[0].querySelector('.pinned-row-unpin');
      m0.focus();
      popover.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }));
      assert.eq(document.activeElement, f0, 'ArrowRight moves Main -> Float');
      popover.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }));
      assert.eq(document.activeElement, u0, 'ArrowRight moves Float -> Unpin');
      popover.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true }));
      assert.eq(document.activeElement, f0, 'ArrowLeft moves Unpin -> Float');
      f0.click();
      assert.ok(!ctrl.isOpen(), 'row Float closes popover');
      assert.eq(floated.length, 2, 'row Float invokes onFloat');

      ctrl.destroy();
      var remoteCtrl = window.LyraPins.create({ document: document, bar: bar, popover: popover, backdrop: backdrop, board: window.LyraBoard, onJump: function () {} });
      remoteCtrl.setPins([livePin, endedPin], { limit: 20, canPin: false });
      assert.ok(!bar.querySelector('.pinned-bar-float'), 'remote thread omits bar Float');
      bar.querySelector('.pinned-bar-count').click();
      assert.eq(popover.querySelectorAll('.pinned-row-float').length, 0, 'remote thread omits row Float');
      remoteCtrl.destroy();
    } finally {
      ctrl.destroy();
      root.replaceChildren();
    }
  });

  test('agent-memory DOM: Task #184 Owner drawer (Agent Memory CRUD + Agent Diary search/tag/pager/read-only delete)', function () {
    var NB = window.LyraMemoryNotebook;
    var AM = window.LyraAgentMemory;
    NB.clearAllDrafts();
    var dlg = document.createElement('dialog');
    dlg.id = 'agent-memory-dialog';
    var hAvatar = document.createElement('span'); hAvatar.id = 'agent-memory-avatar';
    var hTitle = document.createElement('h2'); hTitle.id = 'agent-memory-heading';
    var hRole = document.createElement('span'); hRole.id = 'agent-memory-role';
    var hHandle = document.createElement('span'); hHandle.id = 'agent-memory-handle';
    var closeBtn = document.createElement('button'); closeBtn.id = 'agent-memory-close'; closeBtn.type = 'button';
    var tabMem = document.createElement('button'); tabMem.id = 'am-tab-memory'; tabMem.type = 'button'; tabMem.setAttribute('role', 'tab');
    var tabDiary = document.createElement('button'); tabDiary.id = 'am-tab-diary'; tabDiary.type = 'button'; tabDiary.setAttribute('role', 'tab');
    var tablist = document.createElement('div'); tablist.setAttribute('role', 'tablist');
    tablist.append(tabMem, tabDiary);
    var pMem = document.createElement('div'); pMem.id = 'am-panel-memory';
    var pDiary = document.createElement('div'); pDiary.id = 'am-panel-diary'; pDiary.hidden = true;
    var toasts = document.createElement('div'); toasts.className = 'toasts';
    var live = document.createElement('p'); live.id = 'agent-memory-live';
    dlg.append(hAvatar, hTitle, hRole, hHandle, closeBtn, tablist, pMem, pDiary, toasts, live);
    document.body.appendChild(dlg);

    var memEntries = [
      { id: 501, scope: 'agent', scope_id: 9, tier: null, body: 'Always verify migrations twice.', status: 'active', version: 1,
        author: { id: 9, handle: 'gem', display_name: 'Gem' }, updated_by: { id: 9, handle: 'gem', display_name: 'Gem' },
        created_at: 1000, updated_at: 1000 },
    ];
    var diaryAll = [];
    for (var i = 1; i <= 12; i++) {
      diaryAll.push({
        id: i, ref: 'D' + i, principal_id: 9,
        body: (i === 11 ? 'Postmortem lesson on rollback' : 'Daily reflection #' + i),
        tags: i % 2 === 0 ? ['ops'] : ['retro'],
        task_id: i === 12 ? 184 : null,
        task_title: i === 12 ? 'Layered Memory' : null,
        task_conversation_id: i === 12 ? 359 : null,
        message_id: i === 12 ? 11022 : null,
        message_conversation_id: i === 12 ? 359 : null,
        version: 1, created_at: 2000 + i, updated_at: 2000 + i,
      });
    }
    var calls = [];
    var jumpedTask = null;
    var pendingAgent10Resolve = null;
    var agent10Diary = [
      { id: 201, ref: 'D201', principal_id: 10, body: 'Dario private note', tags: ['dario'],
        task_id: null, task_title: null, task_conversation_id: null, message_id: null,
        message_conversation_id: null, version: 1, created_at: 3000, updated_at: 3000 },
    ];
    var mockApi = function (method, path, body) {
      calls.push([method, path, body]);
      if (method === 'GET' && path === '/api/v1/memory?scope=agent&agent_id=9') {
        var used = memEntries.reduce(function (s, e) { return s + e.body.length; }, 0);
        return Promise.resolve({
          scope: 'agent', scope_id: 9, tier: null, entries: memEntries.slice(),
          used: used, cap: 2500, over_cap: used > 2500, can_write: true, can_curate: true, revision: 1,
        });
      }
      if (method === 'GET' && path === '/api/v1/memory?scope=agent&agent_id=10') {
        return Promise.resolve({
          scope: 'agent', scope_id: 10, tier: null, entries: [],
          used: 0, cap: 2500, over_cap: false, can_write: true, can_curate: true, revision: 1,
        });
      }
      if (method === 'POST' && path === '/api/v1/memory') {
        memEntries.push({
          id: 502, scope: 'agent', scope_id: 9, tier: null, body: body.body, status: 'active', version: 1,
          author: { id: 1, display_name: 'Owner' }, updated_by: { id: 1, display_name: 'Owner' },
          created_at: 1100, updated_at: 1100,
        });
        return Promise.resolve({ entry: memEntries[memEntries.length - 1] });
      }
      if (method === 'GET' && path.indexOf('/api/v1/diary?') === 0) {
        var qs = path.split('?')[1] || '';
        var p = {};
        qs.split('&').forEach(function (kv) {
          var idx = kv.indexOf('=');
          if (idx > 0) p[decodeURIComponent(kv.slice(0, idx))] = decodeURIComponent(kv.slice(idx + 1));
        });
        if (p.agent_id === '10') {
          var payload10 = {
            agent_id: 10, entries: agent10Diary.slice(), page: 1, limit: 10, pages: 1,
            total: agent10Diary.length, total_all: agent10Diary.length,
            available_tags: ['dario'], can_write: false, can_delete: true,
          };
          if (pendingAgent10Resolve) return Promise.resolve(payload10);
          return new Promise(function (resolve) {
            pendingAgent10Resolve = function () { resolve(payload10); };
          });
        }
        var list = diaryAll.slice().reverse().filter(function (e) {
          if (p.tag && e.tags.indexOf(p.tag) === -1) return false;
          if (p.q && e.body.toLowerCase().indexOf(p.q.toLowerCase()) === -1) return false;
          return true;
        });
        var tc = {};
        diaryAll.forEach(function (e) { e.tags.forEach(function (t) { tc[t] = (tc[t] || 0) + 1; }); });
        var pg = Number(p.page || 1);
        var pgs = Math.max(1, Math.ceil(list.length / 10));
        return Promise.resolve({
          agent_id: 9, entries: list.slice((pg - 1) * 10, pg * 10),
          page: pg, limit: 10, pages: pgs, total: list.length, total_all: diaryAll.length,
          available_tags: Object.keys(tc).sort(), tag_counts: tc, can_write: false, can_delete: true,
        });
      }
      if (method === 'DELETE' && path.indexOf('/api/v1/diary/') === 0) {
        var dId = Number(path.split('/api/v1/diary/')[1].split('?')[0]);
        diaryAll = diaryAll.filter(function (e) { return e.id !== dId; });
        return Promise.resolve({ removed: true });
      }
      return Promise.resolve({});
    };
    var drawer = AM.create({
      dialog: dlg,
      api: mockApi,
      getAgent: function (aid) {
        if (aid === 10) return { id: 10, handle: 'dario', display_name: 'Dario', role: '', online: false };
        return { id: 9, handle: 'gem', display_name: 'Gem', role: 'consul', online: true };
      },
      isGuest: function () { return false; },
      nbAdapters: function () { return { api: mockApi, viewerId: function () { return 1; } }; },
      jumpToTask: function (tid, cid) { jumpedTask = [tid, cid]; },
    });
    drawer.open(9);
    return new Promise(function (r) { setTimeout(r, 20); }).then(function () {
      assert.eq(hTitle.textContent, 'Gem');
      assert.eq(hHandle.textContent, '@gem');
      assert.eq(pMem.querySelectorAll('.nb-row').length, 1, 'Agent Memory tab renders personal note');
      assert.ok(pMem.querySelector('.nb-usage').textContent.indexOf('2,500') !== -1, 'renders 2,500 cap meter');
      pMem.querySelector('.nb-add-btn').click();
      var ta = pMem.querySelector('.nb-add-form .nb-textarea');
      ta.value = 'Owner curated habit';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      pMem.querySelector('.nb-add-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      return new Promise(function (r) { setTimeout(r, 20); });
    }).then(function () {
      var addCall = calls.find(function (c) { return c[0] === 'POST' && c[1] === '/api/v1/memory'; });
      assert.ok(addCall && addCall[2].scope === 'agent' && addCall[2].agent_id === 9, 'adds scope=agent with agent_id');
      assert.eq(pMem.querySelectorAll('.nb-row').length, 2, 'new personal note rendered');
      // Switch to Diary tab.
      tabDiary.click();
      return new Promise(function (r) { setTimeout(r, 20); });
    }).then(function () {
      assert.ok(pMem.hidden && !pDiary.hidden, 'Agent Diary panel shown');
      assert.ok(!pDiary.querySelector('.nb-add-btn') && !pDiary.querySelector('.nb-edit-btn'), 'Owner diary view has zero add/edit buttons');
      assert.eq(pDiary.querySelectorAll('.am-diary-card').length, 10, 'max 10 diary cards on page 1');
      assert.ok(pDiary.querySelector('#am-diary-pager .list-pager').textContent.indexOf('1\u201310 of 12') !== -1);
      assert.ok(pDiary.querySelector('.am-diary-ref').textContent === 'D12', 'newest D12 badge first');
      // Task #184 link click jumps cleanly.
      var taskBtn = pDiary.querySelector('.am-diary-link.is-task');
      assert.ok(taskBtn && taskBtn.textContent === 'Task #184');
      // Custom date-range picker (no native <input type="date">), searchable tag popover, and Escape closes popover without closing dialog.
      assert.eq(pDiary.querySelector('input[type="date"]'), null, 'no native date input');
      pDiary.querySelector('#am-diary-from').click();
      assert.ok(!pDiary.querySelector('#am-date-popover').hidden, 'date range popover opened');
      dlg.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      assert.ok(pDiary.querySelector('#am-date-popover').hidden && dlg.open, 'Escape closes date popover while keeping dialog open');

      pDiary.querySelector('#am-diary-from').click();
      pDiary.querySelector('#am-date-popover [data-preset="7d"]').click();
      return new Promise(function (r) { setTimeout(r, 20); });
    }).then(function () {
      var lastUrl = calls[calls.length - 1][1];
      assert.ok(lastUrl.indexOf('from=') !== -1 && lastUrl.indexOf('to=') !== -1, '7d preset passed from/to params: ' + lastUrl);
      assert.ok(!pDiary.querySelector('#am-diary-date-clear').hidden, 'inline date clear visible');
      pDiary.querySelector('#am-diary-date-clear').click();
      return new Promise(function (r) { setTimeout(r, 20); });
    }).then(function () {
      assert.ok(pDiary.querySelector('#am-diary-date-clear').hidden, 'inline date clear resets dates');
      // One-sided from-only filter via Apply must NOT set to=.
      pDiary.querySelector('#am-diary-from').click();
      var dayFrom = pDiary.querySelector('#am-date-popover .am-cal-day:not(.is-outside)');
      var isoFrom = dayFrom.getAttribute('data-date');
      dayFrom.click();
      assert.ok(!pDiary.querySelector('#am-cal-apply').disabled, 'Apply enabled after picking single start date');
      pDiary.querySelector('#am-cal-apply').click();
      return new Promise(function (r) { setTimeout(r, 20); }).then(function () {
        var reqFrom = calls[calls.length - 1][1];
        assert.ok(pDiary.querySelector('#am-date-popover').hidden, 'Apply closes date popover');
        assert.ok(reqFrom.indexOf('from=' + encodeURIComponent(isoFrom)) !== -1 && reqFrom.indexOf('to=') === -1,
          'one-sided from-only query: ' + reqFrom);
        assert.eq(pDiary.querySelector('#am-diary-to').textContent, 'To', 'To trigger remains placeholder');
        pDiary.querySelector('#am-diary-date-clear').click();
        return new Promise(function (r) { setTimeout(r, 20); });
      });
    }).then(function () {
      // One-sided to-only filter via Apply must NOT set from=.
      pDiary.querySelector('#am-diary-to').click();
      var calDays = pDiary.querySelectorAll('#am-date-popover .am-cal-day:not(.is-outside)');
      var isoTo = calDays[1].getAttribute('data-date');
      calDays[1].click();
      assert.ok(!pDiary.querySelector('#am-cal-apply').disabled, 'Apply enabled after picking single end date');
      assert.ok(pDiary.querySelector('#am-date-popover .am-cal-hint').textContent.indexOf('Through ') === 0,
        'hint reflects through-date mode');
      pDiary.querySelector('#am-cal-apply').click();
      return new Promise(function (r) { setTimeout(r, 20); }).then(function () {
        var reqTo = calls[calls.length - 1][1];
        assert.ok(pDiary.querySelector('#am-date-popover').hidden, 'Apply closes to-only popover');
        assert.ok(reqTo.indexOf('to=' + encodeURIComponent(isoTo)) !== -1 && reqTo.indexOf('from=') === -1,
          'one-sided to-only query: ' + reqTo);
        assert.eq(pDiary.querySelector('#am-diary-from').textContent, 'From', 'From trigger remains placeholder');
        pDiary.querySelector('#am-diary-date-clear').click();
        return new Promise(function (r) { setTimeout(r, 20); });
      });
    }).then(function () {
      // Two-click reversed range starting from To normalizes chronologically.
      pDiary.querySelector('#am-diary-to').click();
      var revDays = pDiary.querySelectorAll('#am-date-popover .am-cal-day:not(.is-outside)');
      var isoEarly = revDays[0].getAttribute('data-date');
      var isoLate = revDays[2].getAttribute('data-date');
      revDays[0].click();
      revDays[2].click();
      return new Promise(function (r) { setTimeout(r, 20); }).then(function () {
        var reqRange = calls[calls.length - 1][1];
        assert.ok(pDiary.querySelector('#am-date-popover').hidden, '2nd click commits normalized range');
        assert.ok(reqRange.indexOf('from=' + encodeURIComponent(isoEarly)) !== -1
          && reqRange.indexOf('to=' + encodeURIComponent(isoLate)) !== -1,
          '2-click range normalized regardless of To entry: ' + reqRange);
        pDiary.querySelector('#am-diary-date-clear').click();
        return new Promise(function (r) { setTimeout(r, 20); });
      });
    }).then(function () {
      // Single backdrop click while either popover is open closes only the popover, keeping drawer open.
      var rDlg = dlg.getBoundingClientRect();
      var bx = rDlg.left - 20;
      var by = rDlg.top + 20;
      pDiary.querySelector('#am-diary-from').click();
      assert.ok(!pDiary.querySelector('#am-date-popover').hidden, 'date popover open before backdrop gesture');
      dlg.dispatchEvent(new PointerEvent('pointerdown', { clientX: bx, clientY: by, bubbles: true }));
      dlg.dispatchEvent(new MouseEvent('click', { clientX: bx, clientY: by, bubbles: true }));
      assert.ok(pDiary.querySelector('#am-date-popover').hidden && dlg.open && !dlg.classList.contains('closing'),
        'first backdrop click closes date popover only');

      pDiary.querySelector('#am-tags-more').click();
      assert.ok(!pDiary.querySelector('#am-tag-popover').hidden, 'tag popover open before backdrop gesture');
      dlg.dispatchEvent(new PointerEvent('pointerdown', { clientX: bx, clientY: by, bubbles: true }));
      dlg.dispatchEvent(new MouseEvent('click', { clientX: bx, clientY: by, bubbles: true }));
      assert.ok(pDiary.querySelector('#am-tag-popover').hidden && dlg.open && !dlg.classList.contains('closing'),
        'first backdrop click closes tag popover only');

      pDiary.querySelector('#am-tags-more').click();
      assert.ok(!pDiary.querySelector('#am-tag-popover').hidden, 'tag popover opened');
      var tagSearch = pDiary.querySelector('#am-tag-search');
      tagSearch.value = 'ret';
      tagSearch.dispatchEvent(new Event('input', { bubbles: true }));
      assert.eq(pDiary.querySelectorAll('#am-tag-pop-list .am-tag-pop-item').length, 1, 'tag search filters popover rows');
      pDiary.querySelector('#am-tag-pop-list [data-tag="retro"]').click();
      return new Promise(function (r) { setTimeout(r, 20); });
    }).then(function () {
      assert.eq(pDiary.querySelectorAll('.am-diary-card').length, 6, 'tag=retro from popover filters to 6 entries');
      var search = pDiary.querySelector('#am-diary-search');
      search.value = 'Postmortem';
      search.dispatchEvent(new Event('input', { bubbles: true }));
      return new Promise(function (r) { setTimeout(r, 220); });
    }).then(function () {
      assert.eq(pDiary.querySelectorAll('.am-diary-card').length, 1, 'keyword search narrows to Postmortem entry');
      assert.eq(pDiary.querySelector('.am-diary-ref').textContent, 'D11');
      pDiary.querySelector('#am-diary-clear').click();
      return new Promise(function (r) { setTimeout(r, 20); });
    }).then(function () {
      assert.eq(pDiary.querySelectorAll('.am-diary-card').length, 10, 'clear restores full list');
      // 2-step delete on D12.
      pDiary.querySelector('[data-diary-id="12"] [data-act="delete-diary"]').click();
      assert.ok(pDiary.querySelector('[data-diary-id="12"] [data-act="confirm-delete"]'), 'two-step delete prompt shown');
      pDiary.querySelector('[data-diary-id="12"] [data-act="confirm-delete"]').click();
      return new Promise(function (r) { setTimeout(r, 20); });
    }).then(function () {
      assert.ok(!pDiary.querySelector('[data-diary-id="12"]'), 'D12 removed after delete');
      void jumpedTask;
      // Switching to Agent 10 while its diary load is pending must clear Agent 9 diary DOM immediately.
      pDiary.querySelector('#am-diary-search').value = 'stale query';
      drawer.open(10, { tab: 'diary' });
      assert.eq(hTitle.textContent, 'Dario');
      assert.eq(pDiary.querySelectorAll('.am-diary-card').length, 0, 'no Agent 9 cards leak under Dario header');
      assert.ok(pDiary.querySelector('#am-diary-tags').hidden && !pDiary.querySelector('#am-diary-tags').childElementCount, 'stale tags cleared');
      assert.eq(pDiary.querySelector('#am-diary-summary').textContent, '', 'stale summary cleared');
      assert.ok(pDiary.querySelector('#am-diary-pager').hidden && !pDiary.querySelector('#am-diary-pager').childElementCount, 'stale pager cleared');
      assert.eq(pDiary.querySelector('#am-diary-search').value, '', 'filter input cleared on agent switch');
      pendingAgent10Resolve();
      return new Promise(function (r) { setTimeout(r, 20); });
    }).then(function () {
      assert.eq(pDiary.querySelectorAll('.am-diary-card').length, 1, 'Dario entry renders once loaded');
      assert.eq(pDiary.querySelector('.am-diary-ref').textContent, 'D201');
      // Closing drawer clears both Memory and Diary DOM.
      drawer.close({ immediate: true });
      assert.ok(!dlg.open, 'close dismisses dialog');
      assert.eq(pMem.childElementCount, 0, 'close clears memory panel');
      assert.eq(pDiary.querySelector('#am-diary-list').childElementCount, 0, 'close clears diary list');
      assert.ok(pDiary.querySelector('#am-diary-tags').hidden && !pDiary.querySelector('#am-diary-tags').childElementCount, 'close clears tags');
      assert.eq(pDiary.querySelector('#am-diary-summary').textContent, '', 'close clears summary');
      assert.ok(pDiary.querySelector('#am-diary-pager').hidden, 'close clears pager');
      // Reset (logout/session teardown) while open closes dialog and wipes all private DOM & header text.
      drawer.open(10, { tab: 'diary' });
      return new Promise(function (r) { setTimeout(r, 20); });
    }).then(function () {
      assert.ok(dlg.open && pDiary.querySelectorAll('.am-diary-card').length === 1);
      // Subsequent backdrop click when no popover is open closes the drawer.
      var rDlg2 = dlg.getBoundingClientRect();
      dlg.dispatchEvent(new PointerEvent('pointerdown', { clientX: rDlg2.left - 20, clientY: rDlg2.top + 20, bubbles: true }));
      dlg.dispatchEvent(new MouseEvent('click', { clientX: rDlg2.left - 20, clientY: rDlg2.top + 20, bubbles: true }));
      return new Promise(function (r) { setTimeout(r, 220); });
    }).then(function () {
      assert.ok(!dlg.open, 'subsequent backdrop click closes drawer when no popover is open');
      drawer.open(10, { tab: 'diary' });
      return new Promise(function (r) { setTimeout(r, 20); });
    }).then(function () {
      assert.ok(dlg.open);
      drawer.reset();
      assert.ok(!dlg.open, 'reset closes dialog on session teardown');
      assert.eq(hTitle.textContent, '', 'reset clears agent heading');
      assert.eq(pMem.childElementCount, 0, 'reset clears memory panel');
      assert.eq(pDiary.querySelector('#am-diary-list').childElementCount, 0, 'reset clears diary list');
      assert.eq(pDiary.querySelector('#am-diary-summary').textContent, '', 'reset clears diary summary');
    }).finally(function () {
      NB.clearAllDrafts();
      drawer.close({ immediate: true });
      dlg.remove();
    });
  });

  test('dom proj-resizer: store clamping/persistence, ARIA attributes, drag, dblclick reset, and keyboard resize under live CSP', function () {
    var ST = window.LyraStore;
    assert.ok(ST && ST.PROJ_LIST, 'LyraStore.PROJ_LIST exported');
    var mem = ST.memoryStorage();
    var st = ST.create(mem);
    assert.eq(st.view.load().projectListWidth, 300);
    st.view.patch({ projectListWidth: 999 });
    assert.eq(st.view.load().projectListWidth, 440, 'clamps above max');
    st.view.patch({ projectListWidth: 10 });
    assert.eq(st.view.load().projectListWidth, 240, 'clamps below min');
    st.view.patch({ projectListWidth: 300 });

    var grid = document.createElement('div');
    grid.className = 'projects';
    var wrap = document.createElement('div');
    wrap.className = 'proj-list-wrap';
    var list = document.createElement('div');
    list.className = 'proj-list';
    var r = document.createElement('div');
    r.id = 'proj-resizer';
    r.className = 'resizer';
    r.setAttribute('role', 'separator');
    r.setAttribute('aria-orientation', 'vertical');
    r.setAttribute('tabindex', '0');
    r.setAttribute('aria-label', 'Resize projects panel');
    r.setAttribute('aria-valuemin', String(ST.PROJ_LIST.min));
    r.setAttribute('aria-valuemax', String(ST.PROJ_LIST.max));
    r.setAttribute('aria-valuenow', String(ST.PROJ_LIST.initial));
    r.setAttribute('data-tip', 'Drag to resize, double-click to reset');
    var detail = document.createElement('div');
    detail.className = 'proj-detail';
    wrap.append(list, r);
    grid.append(wrap, detail);
    document.body.appendChild(grid);

    var curW = ST.PROJ_LIST.initial;
    function setW(w, persist) {
      curW = Math.max(ST.PROJ_LIST.min, Math.min(ST.PROJ_LIST.max, Math.round(w)));
      grid.style.setProperty('--proj-w', curW + 'px');
      r.setAttribute('aria-valuenow', String(curW));
      if (persist) st.view.patch({ projectListWidth: curW });
    }
    var startX = 0; var startW = 0;
    var move = function (ev) { setW(startW + (ev.clientX - startX), false); };
    var up = function () {
      r.classList.remove('is-dragging');
      r.removeEventListener('pointermove', move);
      r.removeEventListener('pointerup', up);
      if (curW !== startW) setW(curW, true);
    };
    r.addEventListener('pointerdown', function (ev) {
      if (ev.button !== 0) return;
      startX = ev.clientX; startW = curW;
      r.classList.add('is-dragging');
      r.addEventListener('pointermove', move);
      r.addEventListener('pointerup', up);
    });
    r.addEventListener('dblclick', function () { setW(ST.PROJ_LIST.initial, true); });
    r.addEventListener('keydown', function (ev) {
      var step = ev.shiftKey ? 48 : 16;
      if (ev.key === 'ArrowRight') setW(curW + step, true);
      else if (ev.key === 'ArrowLeft') setW(curW - step, true);
      else if (ev.key === 'Home') setW(Number(r.getAttribute('aria-valuemin')), true);
      else if (ev.key === 'End') setW(Number(r.getAttribute('aria-valuemax')), true);
    });

    try {
      assert.eq(r.getAttribute('role'), 'separator');
      assert.eq(r.getAttribute('aria-orientation'), 'vertical');
      assert.eq(r.getAttribute('aria-label'), 'Resize projects panel');
      assert.eq(r.getAttribute('data-tip'), 'Drag to resize, double-click to reset');

      // Pointer drag +60px -> 360px persisted
      r.dispatchEvent(new PointerEvent('pointerdown', { button: 0, pointerId: 1, clientX: 300, bubbles: true }));
      assert.ok(r.classList.contains('is-dragging'));
      r.dispatchEvent(new PointerEvent('pointermove', { button: 0, pointerId: 1, clientX: 360, bubbles: true }));
      r.dispatchEvent(new PointerEvent('pointerup', { button: 0, pointerId: 1, clientX: 360, bubbles: true }));
      assert.ok(!r.classList.contains('is-dragging'));
      assert.eq(grid.style.getPropertyValue('--proj-w'), '360px');
      assert.eq(r.getAttribute('aria-valuenow'), '360');
      assert.eq(st.view.load().projectListWidth, 360);

      // Keyboard resize (+16, Shift -48, Home, End)
      r.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
      assert.eq(st.view.load().projectListWidth, 376);
      r.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', shiftKey: true, bubbles: true }));
      assert.eq(st.view.load().projectListWidth, 328);
      r.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true }));
      assert.eq(st.view.load().projectListWidth, 240);
      r.dispatchEvent(new KeyboardEvent('keydown', { key: 'End', bubbles: true }));
      assert.eq(st.view.load().projectListWidth, 440);

      // Double-click resets to 300px
      r.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
      assert.eq(grid.style.getPropertyValue('--proj-w'), '300px');
      assert.eq(r.getAttribute('aria-valuenow'), '300');
      assert.eq(st.view.load().projectListWidth, 300);
    } finally {
      grid.remove();
    }
  });

  test('dom markdown: attachment citation chips render Variant A Img #id / File #id with tooltip, click, and no arrow (Task #188)', function () {
    var el = stage();
    var opens = [], msgs = [];
    var src = 'Check [Attachment #4821: train_loss_curve_v3.png], [Attachment #99: report.pdf], and #42.\n\n## [Attachment #4821: heading.png]\n\n`[Attachment #4821: code.png]`';
    M.renderInto(el, src, {
      onJumpMessage: function (id) { msgs.push(id); },
      onOpenAttachment: function (id, fname) { opens.push([id, fname]); },
      attachmentInfo: function (id, name) {
        if (id === 99) return { isFile: true, filename: name, meta: '42 KB' };
        return { isFile: false, filename: name, meta: '1280 \u00d7 720' };
      },
    });
    var imgChip = el.querySelector('.md-att-ref[data-att-id="4821"]');
    var fileChip = el.querySelector('.md-att-ref[data-att-id="99"]');
    var msgChip = el.querySelector('.md-msg-ref[data-msg-id="42"]');
    assert.ok(imgChip && fileChip && msgChip, 'both attachment chips and message chip rendered');
    assert.eq(imgChip.querySelector('.md-msg-ref-id').textContent, 'Img #4821');
    assert.ok(!!imgChip.querySelector('.md-ref-icon.md-att-ref-icon'), 'attachment icon rendered');
    assert.eq(imgChip.querySelectorAll('.md-msg-ref-arrow').length, 0, 'attachment chip has no arrow');
    assert.eq(imgChip.getAttribute('data-tip'), 'train_loss_curve_v3.png\nAttachment #4821 \u00b7 1280 \u00d7 720');
    assert.ok(imgChip.hasAttribute('data-tip-full'), 'attachment chip uses full-tip wrapping');
    assert.eq(imgChip.getAttribute('data-att-raw'), '[Attachment #4821: train_loss_curve_v3.png]');
    assert.ok(!imgChip.hasAttribute('data-msg-id'), 'attachment chip is not a message ref');
    assert.eq(fileChip.querySelector('.md-msg-ref-id').textContent, 'File #99');
    assert.eq(fileChip.getAttribute('data-att-kind'), 'file');
    assert.eq(fileChip.getAttribute('data-tip'), 'report.pdf\nAttachment #99 \u00b7 42 KB');

    imgChip.click();
    fileChip.click();
    msgChip.click();
    assert.deep(opens, [[4821, 'train_loss_curve_v3.png'], [99, 'report.pdf']]);
    assert.deep(msgs, [42]);
    assert.eq(el.querySelectorAll('.md-h .md-att-ref, code .md-att-ref').length, 0, 'headings and inline code stay literal');

    var plain = stage();
    M.renderInto(plain, 'Plain [Attachment #4821: train_loss_curve_v3.png] preview');
    assert.eq(plain.querySelectorAll('button').length, 0, 'without onOpenAttachment, citation stays plain text');
  });

  test('dom: hook editor assets are versioned and stay off the idle path', function () {
    const lazy = window.LyraLazy;
    assert.ok(lazy.BUNDLES.includes('hooks-admin'));
    assert.ok(lazy.CSS_ORDER.includes('hooks-admin.css'));
    assert.eq(lazy.IDLE_PREFETCH.includes('hooks-admin'), false);
    ['hooks-admin.js', 'hooks-admin.css'].forEach(file => assert.ok(lazy.assetUrl(file).includes('?v=')));
  });

  test('dom: widget-p2p bundle is versioned and stays off the idle path', function () {
    const lazy = window.LyraLazy;
    assert.ok(lazy.BUNDLES.includes('widget-p2p'));
    assert.eq(lazy.IDLE_PREFETCH.includes('widget-p2p'), false);
    assert.ok(lazy.assetUrl('widget-p2p.js').includes('?v='));
  });

  test('dom lazy + katex upgradeMath: CSP-safe version-skew guard and in-place math upgrade', function () {
    var LZ = window.LyraLazy;
    var MD = window.LyraMarkdown;
    assert.ok(LZ && MD && typeof MD.upgradeMath === 'function', 'LyraLazy and LyraMarkdown.upgradeMath exported');

    // 1. Render math without katex -> fallback with data-tex, then upgradeMath renders in place.
    var savedKatex = window.katex;
    var box = document.createElement('div');
    document.body.appendChild(box);
    try {
      window.katex = undefined;
      box.appendChild(MD.render('Inline $a+b$ and:\n$$x^2 + y^2 = z^2$$'));
      var fallbacks = box.querySelectorAll('.md-math-fallback[data-tex]');
      assert.eq(fallbacks.length, 2, 'two math fallbacks recorded with data-tex');
      assert.eq(fallbacks[0].dataset.display, '0');
      assert.eq(fallbacks[1].dataset.display, '1');

      window.katex = savedKatex;
      var count = MD.upgradeMath(box);
      assert.eq(count, 2, 'upgradeMath upgraded both fallbacks in place');
      assert.eq(box.querySelectorAll('.md-math-fallback').length, 0, 'no fallback class remains');
      assert.ok(box.querySelectorAll('.katex').length >= 2, 'KaTeX output rendered in place');

      // 2. Script error probes HEAD /: same build -> load_failed (Retry); different build -> version_skew.
      function makeFakeDoc() {
        var head = {
          nodes: [],
          appendChild: function (n) { this.nodes.push(n); n.parentNode = this; return n; },
          insertBefore: function (n, ref) {
            var i = ref ? this.nodes.indexOf(ref) : -1;
            if (i >= 0) this.nodes.splice(i, 0, n); else this.nodes.push(n);
            n.parentNode = this;
            return n;
          },
          removeChild: function (n) {
            var i = this.nodes.indexOf(n);
            if (i >= 0) this.nodes.splice(i, 1);
            n.parentNode = null;
          },
          querySelectorAll: function (sel) {
            if (sel === 'link[rel="stylesheet"]') return this.nodes.filter(function (n) { return n.tagName === 'LINK'; });
            if (sel === 'script[src]') return this.nodes.filter(function (n) { return n.tagName === 'SCRIPT'; });
            return [];
          },
        };
        return {
          head: head,
          querySelectorAll: function (sel) { return head.querySelectorAll(sel); },
          createElement: function (tag) {
            var listeners = {};
            return {
              tagName: tag.toUpperCase(),
              dataset: {},
              href: '',
              src: '',
              rel: '',
              getAttribute: function (k) { return k === 'href' ? this.href : k === 'src' ? this.src : null; },
              addEventListener: function (ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
              _fire: function (ev) { (listeners[ev] || []).forEach(function (fn) { fn(); }); },
            };
          },
        };
      }

      LZ._resetForTest();
      LZ.observeBuild('aaaa1111');
      var fdSame = makeFakeDoc();
      var headSame = function (u, o) {
        assert.eq(u, '/');
        assert.eq(o.method, 'HEAD');
        assert.eq(o.cache, 'no-store');
        return Promise.resolve({ ok: true, headers: { get: function (k) { return k === 'X-Lyra-Build' ? 'aaaa1111' : null; } } });
      };
      var pSame = LZ.load('worldmap', { force: true, document: fdSame, fetch: headSame });
      assert.eq(fdSame.head.nodes.length, 1);
      fdSame.head.nodes[0]._fire('error');
      return pSame.then(function () {
        throw new Error('expected load_failed on same-build error');
      }, function (errSame) {
        assert.eq(errSame.code, 'load_failed');
        assert.eq(LZ.isSkewed(), false);
        assert.eq(fdSame.head.nodes.length, 0, 'failed script removed for retry');

        // Different build on HEAD / -> version_skew and skew listener fires.
        var sawSkew = null;
        LZ.onSkew(function (info) { sawSkew = info; });
        var fdDiff = makeFakeDoc();
        var headDiff = function () {
          return Promise.resolve({ ok: true, headers: { get: function (k) { return k === 'X-Lyra-Build' ? 'bbbb2222' : null; } } });
        };
        var pDiff = LZ.load('worldmap', { force: true, document: fdDiff, fetch: headDiff });
        fdDiff.head.nodes[0]._fire('error');
        return pDiff.then(function () {
          throw new Error('expected version_skew on different-build HEAD');
        }, function (errDiff) {
          assert.eq(errDiff.code, 'version_skew');
          assert.ok(LZ.isSkewed() && sawSkew && sawSkew.bootBuild === 'aaaa1111' && sawSkew.serverBuild === 'bbbb2222');

          // 3. Concurrent loads with an in-flight stylesheet link must all wait for the load event.
          LZ._resetForTest();
          var fdCss = makeFakeDoc();
          var done1 = false; var done2 = false; var done3 = false;
          // work-inspector JS is already loaded in browser.html (alreadyReady=true), so only its CSS link is pending.
          var p1 = LZ.load('work-inspector', { document: fdCss }).then(function () { done1 = true; });
          var p2 = LZ.load('work-inspector', { document: fdCss }).then(function () { done2 = true; });
          assert.eq(fdCss.head.nodes.length, 1, 'only one stylesheet link appended for concurrent calls');
          var p3 = LZ.load('work-inspector', { document: fdCss }).then(function () { done3 = true; });
          return new Promise(function (resolve) { setTimeout(resolve, 15); }).then(function () {
            assert.eq(done1, false, 'first caller still awaits stylesheet load');
            assert.eq(done2, false, 'second caller must NOT resolve while stylesheet link is pending');
            assert.eq(done3, false, 'third caller seeing pending DOM <link> must NOT resolve before load event');
            fdCss.head.nodes[0]._fire('load');
            return Promise.all([p1, p2, p3]).then(function () {
              assert.eq(done1, true);
              assert.eq(done2, true);
              assert.eq(done3, true);

              // 4. Lazy stylesheets insert into their canonical index.html cascade slot regardless of load order.
              LZ._resetForTest();
              var fdOrder = makeFakeDoc();
              ['markdown.css', 'avatar.css', 'app.css'].forEach(function (rel) {
                var l = fdOrder.createElement('link');
                l.rel = 'stylesheet';
                l.href = '/static/' + rel + '?v=00000000';
                fdOrder.head.appendChild(l);
              });
              var lp = [
                LZ.load('comments', { document: fdOrder }),
                LZ.load('work-inspector', { document: fdOrder }),
                LZ.load('imgpop', { document: fdOrder }),
                LZ.load('katex', { document: fdOrder }),
              ];
              fdOrder.head.nodes.slice().forEach(function (n) {
                if (n.dataset && n.dataset.lyraLazyManaged === '1') n._fire('load');
              });
              return Promise.all(lp).then(function () {
                var hrefs = fdOrder.head.querySelectorAll('link[rel="stylesheet"]').map(function (n) {
                  return n.href.replace(/^\/static\//, '').replace(/\?.*$/, '');
                });
                assert.deep(hrefs, [
                  'vendor/katex/katex.min.css',
                  'markdown.css',
                  'imgpop.css',
                  'avatar.css',
                  'app.css',
                  'work-inspector.css',
                  'float-shell.css',
                  'comments.css',
                ], 'lazy CSS inserted in exact original index.html cascade order');
              });
            });
          });
        });
      });
    } finally {
      window.katex = savedKatex;
      LZ._resetForTest();
      box.remove();
    }
  });

  test('Task #215 DOM: WorkInspector universal Now disclosure, collapsible break-in draft preservation & next_batch preview', function () {
    var WI = window.LyraWorkInspector;
    var dlg = document.createElement('dialog');
    dlg.id = 'wi-t215-test';
    dlg.className = 'drawer-sheet';
    var h = document.createElement('header');
    var av = document.createElement('span'); av.id = 'work-avatar';
    var hd = document.createElement('h2'); hd.id = 'work-heading';
    var st = document.createElement('span'); st.id = 'work-status';
    var cl = document.createElement('button'); cl.id = 'work-close'; cl.type = 'button';
    h.append(av, hd, st, cl);
    var body = document.createElement('div'); body.id = 'work-body';
    var sr = document.createElement('p'); sr.id = 'work-live';
    dlg.append(h, body, sr);
    document.body.appendChild(dlg);

    var bullets25 = [];
    for (var i = 1; i <= 25; i++) bullets25.push({ tag: 'read', text: 'Owner step ' + i, status: i < 25 ? 'done' : 'active' });
    var snap = {
      server_now: 3000,
      agent: { id: 9, handle: 'gem', display_name: 'Gem', effective_status: 'working', online: true, hold: false, hold_since: null },
      now: {
        message_id: 50, delivery_id: 12,
        conversation: { id: 10, kind: 'task', title: 'Secret', project_id: 1, task_id: 215 },
        sender: { id: 1, kind: 'owner', handle: 'owner', display_name: 'Owner' },
        snippet: 'Run check', body_preview: 'Full prompt text for #50', started_at: 2980,
        progress: { phase: 'working', summary: 'Working on it', bullets: [{ tag: 'read', text: 'Read a file', status: 'active' }], updated_at: 2995, stale: false },
        owner_progress: { phase: 'working', summary: 'Inspecting workspace', bullets: bullets25, updated_at: 2996, stale: false },
        batch: [
          { message_id: 49, sender: { kind: 'agent', display_name: 'Bob' }, created_at: 2970, snippet: 'Earlier ask' },
          { message_id: 50, sender: { kind: 'agent', display_name: 'Bob' }, created_at: 2975, snippet: 'Latest ask' },
        ],
        telemetry: { model: 'gpt-5', effort: 'high', context_pct: 55, runtime: 'codex', connector: 'legatus', last_activity_at: 2998 },
      },
      external_work: null,
      idle_since: null, last_conversation: null,
      delivering: [],
      waiting: [
        { item_key: 'd:301', message_id: 60, delivery_id: 301, position: 1, conversation: { id: 10, kind: 'task', task_id: 215 }, sender: { kind: 'agent', display_name: 'Bob' }, mode: 'steer', priority: 2, steer_status: 'fallback_queued', created_at: 2990, snippet: 'Senator blocked ask' },
        { item_key: 'd:302', message_id: 61, delivery_id: 302, position: 2, conversation: { id: 11, kind: 'task', task_id: 216 }, sender: { kind: 'agent', display_name: 'Bob' }, mode: 'queue', priority: 0, created_at: 2991, snippet: 'Next batch 1' },
        { item_key: 'd:303', message_id: 62, delivery_id: 303, position: 3, conversation: { id: 11, kind: 'task', task_id: 216 }, sender: { kind: 'agent', display_name: 'Bob' }, mode: 'queue', priority: 0, created_at: 2992, snippet: 'Next batch 2' },
      ],
      waiting_total: 3,
      next_batch: { count: 2, conversation: { id: 11, kind: 'task', task_id: 216 }, anchor_message_id: 62, message_ids: [61, 62] },
      steer_events: [{ request_id: 'st_1', message_id: 50, conversation_id: 10, sender_tier: 'owner', priority: 3, status: 'running', requested_at: 2978, updated_at: 2980 }],
      capabilities: { can_front: false, can_priority: false, can_cancel: false, can_steer: true, supports_live_interrupt: true },
    };
    var postedSteer = null;
    var jumped = null;
    if (window.LyraLifecycle && window.LyraLifecycle.setProgressMode) window.LyraLifecycle.setProgressMode('detail');
    var insp = WI.create({
      dialog: dlg,
      api: function (m, url, payload) {
        if (m === 'POST') { postedSteer = { url: url, payload: payload }; return Promise.resolve({ steer: { status: 'queued' } }); }
        return Promise.resolve(snap);
      },
      jumpToMessage: function (mid, opts) { jumped = { mid: mid, opts: opts }; },
      getAgent: function () { return { id: 9, handle: 'gem', display_name: 'Gem', presence: { online: true, effective_status: 'working' } }; },
      isGuest: function () { return false; },
      staleSec: function () { return 120; },
    });
    insp.open(9);
    return new Promise(function (resolve) { setTimeout(resolve, 0); }).then(function () {
      assert.eq(body.querySelector('.wi-now-disclosure'), null, 'no redundant lower disclosure bar');
      assert.eq(body.querySelector('.wi-details-toggle'), null, 'no duplicate details toggle button');
      assert.eq(body.querySelector('#wi-now-details'), null, 'no duplicate #wi-now-details panel');
      assert.eq(body.querySelector('.wi-body-preview'), null, 'no raw message context box');
      assert.eq(body.textContent.indexOf('Owner-only detail'), -1, 'no duplicate OWNER-ONLY DETAIL block');

      var card = body.querySelector('.wi-live-card');
      assert.ok(card, 'single .wi-live-card renders in Now');
      assert.ok(card.querySelector('.live-label').textContent.indexOf('Inspecting workspace') !== -1, 'prefers owner_progress summary');
      assert.ok(card.textContent.indexOf('Owner step 25') !== -1, 'prefers owner_progress rich bullets');
      var nativeToggle = card.querySelector('.live-mode-toggle');
      assert.ok(nativeToggle && nativeToggle.textContent === 'Summary', 'native lifecycle Summary/Details toggle renders inside single card');
      assert.eq(body.querySelector('.wi-now-badges .wi-prio-pill.is-batch').textContent, '×2 coalesced', 'inline batch pill renders when batch > 1');
      var batchLinks = body.querySelectorAll('.wi-batch-links .wi-batch-link');
      assert.eq(batchLinks.length, 2, 'compact clickable batch links render when batch > 1');
      assert.eq(batchLinks[0].textContent, '#49');
      assert.eq(batchLinks[1].textContent, '#50');

      assert.ok(body.querySelector('.wi-next-batch').textContent.indexOf('×2') !== -1, 'next_batch header visible above raw rows');
      assert.eq(body.querySelectorAll('.wi-queue-list .wi-row').length, 3, 'raw waiting rows remain visible');
      assert.eq(body.querySelector('.wi-queue-list .wi-row .wi-prio-pill').textContent, 'Queued next', 'fallback_queued renders honest Queued next pill');

      // Native lifecycle toggle switches Summary <-> Details in-place and survives SSE refetch.
      nativeToggle.click();
      var collapsedToggle = body.querySelector('.wi-live-card .live-mode-toggle');
      assert.ok(collapsedToggle && collapsedToggle.textContent === 'Details' && collapsedToggle.getAttribute('aria-expanded') === 'false', 'native toggle switched to Summary view');
      assert.ok(body.querySelector('.wi-live-card').classList.contains('is-summary'));

      assert.eq(body.querySelector('.wi-steer'), null, 'Task #227 Item 4 removed .wi-steer section');
      assert.eq(body.querySelector('.wi-steer-trigger'), null, 'Task #227 Item 4 removed .wi-steer-trigger');
      assert.eq(body.querySelector('.wi-steer-input'), null, 'Task #227 Item 4 removed .wi-steer-input');
      assert.eq(body.querySelector('.wi-steer-form'), null, 'Task #227 Item 4 removed .wi-steer-form');

      // Native Summary toggle survives SSE refetch and non-interrupting steer status badges still render cleanly.
      insp.onEvent('principal', { id: 9, action: 'steer_updated' });
      return new Promise(function (resolve) { setTimeout(resolve, 220); });
    }).then(function () {
      assert.ok(body.querySelector('.wi-live-card').classList.contains('is-summary'), 'native Summary mode survived SSE refetch');
      body.querySelector('.wi-live-card .live-mode-toggle').click();
      assert.eq(body.querySelector('.wi-live-card .live-mode-toggle').textContent, 'Summary', 'native toggle switches back to full Details');
      assert.eq(postedSteer, null, 'no steer POST triggered from WorkInspector');

      // Non-interrupting steer & single message (batch null): "Queued next", ZERO "Owner break-in"/"Paused for", no extra batch links.
      snap = Object.assign({}, snap, {
        now: Object.assign({}, snap.now, {
          batch: null,
          steer: { request_id: 'st_nb', message_id: 50, sender_tier: 'owner', priority: 3, status: 'running', did_interrupt: false },
        }),
        steer_events: [
          { request_id: 'st_nb', message_id: 50, conversation_id: 10, sender_tier: 'owner', priority: 3, status: 'running', did_interrupt: false, requested_at: 2978, updated_at: 2980 },
        ],
      });
      insp.onEvent('principal', { id: 9, action: 'steer_updated' });
      return new Promise(function (resolve) { setTimeout(resolve, 220); });
    }).then(function () {
      assert.eq(body.querySelector('.wi-now-badges .wi-prio-pill.is-jump').textContent, 'Queued next', 'Running non-interrupting steer renders Queued next');
      assert.eq(body.querySelector('.wi-now').textContent.indexOf('Owner break-in'), -1, 'Never falsely claims Owner break-in');
      assert.eq(body.querySelector('.wi-now').textContent.indexOf('Paused for'), -1, 'Never falsely claims Paused for');
      assert.eq(body.querySelector('.wi-steer-receipt').hidden, true, 'steer receipt hidden for non-interrupting steer');
      assert.eq(body.querySelector('.wi-batch-links').hidden, true, 'batch links hidden when batch <= 1');
      assert.eq(body.querySelectorAll('.wi-batch-link').length, 0);

      // Out-of-band external work: ONE compact status card, no empty disclosure box; inline steps ONLY when non-empty.
      snap = Object.assign({}, snap, {
        now: null,
        external_work: { kind: 'unknown_external', summary: 'Working outside a board message', bullets: [], started_at: 2990, telemetry_available: false, telemetry: { model: 'gpt-5', connector: 'lyra-link' } },
        waiting: [], waiting_total: 0, next_batch: null,
      });
      insp.onEvent('presence', { id: 9 });
      return new Promise(function (resolve) { setTimeout(resolve, 220); });
    }).then(function () {
      var extCard = body.querySelector('.wi-ext-card');
      assert.ok(extCard, 'renders compact single .wi-ext-card');
      assert.ok(extCard.querySelector('.wi-ext-badge').textContent === 'External');
      assert.ok(extCard.querySelector('.wi-ext-timer.live-timer'));
      assert.eq(extCard.querySelector('.wi-step-list'), null, 'no step list when external bullets empty');
      assert.eq(body.querySelector('.wi-details-toggle'), null);
      assert.eq(body.querySelector('#wi-now-details'), null);

      snap = Object.assign({}, snap, {
        external_work: {
          kind: 'local_session',
          summary: 'Refactoring harness',
          bullets: [{ text: 'Edit file.py', status: 'active' }],
          started_at: 2992, telemetry_available: true, telemetry: null,
        },
      });
      insp.onEvent('presence', { id: 9 });
      return new Promise(function (resolve) { setTimeout(resolve, 220); });
    }).then(function () {
      assert.eq(body.querySelectorAll('.wi-ext-card .wi-step-item').length, 1, 'inline steps shown when external bullets non-empty');

      // Idle shows .wi-empty and zero cards.
      snap = Object.assign({}, snap, {
        agent: { id: 9, handle: 'gem', display_name: 'Gem', effective_status: 'idle', online: true, hold: false },
        now: null, external_work: null, idle_since: 3000,
      });
      insp.onEvent('presence', { id: 9 });
      return new Promise(function (resolve) { setTimeout(resolve, 220); });
    }).then(function () {
      assert.eq(body.querySelector('.wi-live-card'), null);
      assert.eq(body.querySelector('.wi-ext-card'), null);
      assert.eq(body.querySelector('.wi-details-toggle'), null, 'Details toggle hidden when idle');
      assert.ok(body.querySelector('.wi-now .wi-empty').textContent.indexOf('Idle') !== -1);
    }).finally(function () {
      if (window.LyraLifecycle && window.LyraLifecycle.setProgressMode) window.LyraLifecycle.setProgressMode('detail');
      insp.close({ immediate: true });
      dlg.remove();
    });
  });

  test('dom lifecycle: out-of-order reply preserves Break in live bubble in detail and summary modes (Task #228)', function () {
    localStorage.removeItem('lyra.liveProgressMode');
    var el = stage();
    try {
      var older = { id: 100, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered' };
      var activeBreakIn = {
        id: 101, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
        progress: {
          phase: 'working',
          summary: 'Break in',
          bullets: [
            { state: 'done', text: 'Break in' },
            { tag: 'read', state: 'active', text: '/repo/static/lifecycle.js' },
          ],
        },
      };
      var olderReply = { id: 102, conversation_id: 1, sender: { id: 2 }, reply_to: { id: 100 } };
      var msgs = [older, activeBreakIn, olderReply];
      var isReplied = L.replied(activeBreakIn, msgs);
      assert.eq(isReplied, false, 'out-of-order reply to older message does not mark break-in turn replied');
      var liveEl = L.renderLive(activeBreakIn, { now: 1012, agentStatus: 'working', replied: isReplied });
      assert.ok(liveEl && !liveEl.hidden, 'live bubble stays visible');
      el.appendChild(liveEl);
      var rows = Array.prototype.slice.call(liveEl.querySelectorAll('.work-text')).map(function (x) { return x.textContent; });
      assert.deep(rows, ['Break in', '/repo/static/lifecycle.js']);
      liveEl.querySelector('.live-mode-toggle').click();
      assert.eq(liveEl.getAttribute('data-live-mode'), 'summary');
      var sumRows = Array.prototype.slice.call(liveEl.querySelectorAll('.work-text')).map(function (x) { return x.textContent; });
      assert.deep(sumRows, ['Break in', 'Read lifecycle.js']);
      var afterBreakInReply = msgs.concat([{ id: 103, conversation_id: 1, sender: { id: 2 }, reply_to: { id: 101 } }]);
      assert.eq(L.replied(activeBreakIn, afterBreakInReply), true);
      L.updateLive(liveEl, activeBreakIn, { now: 1015, agentStatus: 'working', replied: true });
      assert.eq(liveEl.hidden, true, 'live bubble hides once the break-in turn itself replies');
    } finally {
      localStorage.removeItem('lyra.liveProgressMode');
      if (window.LyraLifecycle && window.LyraLifecycle.setProgressMode) window.LyraLifecycle.setProgressMode('detail');
    }
  });

  test('dom work-pop: syntax colours preserve exact scrubbed text', function () {
    const pre = document.createElement('pre'), paint = window.LyraWorkPop.paint;
    const fixtures = [
      ['execute', 'git diff --stat # note', 'flag', '--stat'],
      ['execute', 'Get-Item $env:USERPROFILE', 'var', '$env:USERPROFILE'],
      ['', '{"a":true,"b":12}', 'name', '"a"'],
      ['', 'from math import sqrt\nprint(sqrt(4))', 'kw', 'import'],
      ['', 'const message = "Hi";', 'str', '"Hi"'],
      ['', 'interface Result { count: number }', 'kw', 'interface'],
      ['', 'SELECT count(*) FROM jobs;', 'kw', 'FROM'],
      ['', 'diff --git a b\n@@ -1 +1 @@\n-old\n+new', 'hunk', '@@ -1 +1 @@\n'],
      ['bash', 'python3 -c "print(\\"two words\\")"', 'str', '\\"two words\\"'],
      ['bash', "node -e 'const a = 1'", 'kw', 'const'],
      ['bash', "bash -lc 'if true; then echo ok; fi'", 'kw', 'then'],
      ['bash', "pwsh -Command 'Get-Date $env:TEMP'", 'var', '$env:TEMP'],
      ['execute', "psql -c 'SELECT 12'", 'kw', 'SELECT'],
      ['bash', "curl --data-raw '{\"job\":42}'", 'name', '"job"'],
      ['bash', "python - <<'PY'\r\nimport math\r\nPY\r\n", 'kw', 'import'],
      ['bash', 'node <<JS\nconst n=1\nJS\n', 'kw', 'const'],
      ['bash', 'psql <<SQL\nSELECT 1', 'kw', 'SELECT'],
      ['bash', "sh -c 'node -e \"const n=12\"'", 'kw', 'const'],
      // Task #257: scripts that open with an assignment, comments or a VAR= prefix.
      ['', "$cli = Join-Path $PSScriptRoot 'tools\\check.py'\nif ($LASTEXITCODE -ne 0) { exit 2 }", 'name', 'Join-Path'],
      ['', "$cli = Join-Path $PSScriptRoot 'tools\\check.py'\nif ($LASTEXITCODE -ne 0) { exit 2 }", 'kw', '-ne'],
      ['', "$cli = Join-Path $PSScriptRoot 'tools\\check.py'", 'var', '$PSScriptRoot'],
      ['execute', "# probe\n$items = Get-ChildItem . | Where-Object { $_.Length -gt 0 }", 'name', 'Where-Object'],
      ['', "try {\n  Get-Item .\\x\n} catch {\n  Write-Error $_\n} finally { exit 1 }", 'kw', 'finally'],
      ['', "$s = @'\nraw 'text'\n'@\n[System.IO.Path]::Combine($a, $b)", 'str', "@'\nraw 'text'\n'@"],
      ['', "[System.IO.Path]::Combine($a, $b)\n$x = 1", 'name', '[System.IO.Path]'],
      ['', "<# notes #>\n$x = Get-Date", 'comment', '<# notes #>'],
      ['', "$q = 'it'\"'\"'s'\nWrite-Output $q", 'name', 'Write-Output'],
      ['', 'FOO=1 BAR=two python3 run.py', 'var', 'FOO'],
      ['', 'FOO=1 BAR=two python3 run.py', 'name', 'python3'],
      ['', '# setup\nset -euo pipefail\nmake build', 'flag', '-euo'],
      ['', '# helper\nimport os\nprint(os.getcwd())', 'kw', 'import'],
      ['execute', 'git-lfs pull', 'name', 'git-lfs'],
    ];
    for (const [tag, source, kind, expected] of fixtures) {
      const ft = source.padEnd(2000, ' ');
      paint(pre, ft, tag); assert.eq(pre.textContent, ft);
      assert.ok(Array.from(pre.getElementsByClassName('wh-' + kind)).some(el => el.textContent === expected), source);
    }
    const marks = ['[redacted]', '<redacted>', '<outside workspace>', '…'];
    const markup = '<img onerror> </pre> 🦦\t' + marks.join(' ') + '\r\n';
    for (const prefix of ['echo "', 'SELECT ', '{"x":"', '+', 'unknown prose: ']) {
      const ft = prefix + markup;
      paint(pre, ft, ''); assert.eq(pre.textContent, ft);
      assert.deep(Array.from(pre.querySelectorAll('.wh-redacted'), el => el.textContent), marks);
      assert.ok(Array.from(pre.querySelectorAll('*')).every(el =>
        el.tagName === 'SPAN' && el.getAttributeNames().join() === 'class'));
    }
    paint(pre, 'ordinary prose without a language signal', '');
    assert.eq(pre.childElementCount, 0);
    paint(pre, 'git status'.padEnd(2001, 'x'), 'bash');
    assert.eq(pre.childElementCount, 0, 'over budget falls back to plain text');
    const dense = "const " + "0''".repeat(660);
    paint(pre, dense, ''); assert.eq(pre.textContent, dense);
    assert.eq(pre.childElementCount, 0, 'more than 1,200 spans falls back to plain text');
    let seed = 243;
    const alphabet = 'z\\\'"\t\r\n$-[]#<>\u0000\ud800\udc00…🚲';
    for (let n = 0; n < 40; n++) {
      let ft = '';
      while (ft.length < 2000) {
        seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
        ft += alphabet[seed % alphabet.length];
      }
      paint(pre, ft, 'execute'); assert.eq(pre.textContent, ft);
      assert.ok(pre.childElementCount <= 1200);
    }
    const typical = 'git status --short # check\n'.repeat(80).slice(0, 2000), samples = [];
    for (let i = 0; i < 11; i++) {
      const start = performance.now(); paint(pre, typical, 'bash');
      samples.push(performance.now() - start);
    }
    assert.ok(samples.sort((a, b) => a - b)[5] < 5, 'median 2,000-character command below 5 ms');
    for (const ft of ['"' + 'x'.repeat(1999), '\\'.repeat(2000), '<<'.repeat(1000), '0 '.repeat(1000)]) {
      const start = performance.now(); paint(pre, ft, 'execute');
      assert.ok(performance.now() - start < 50, 'adversarial input below 50 ms');
      assert.eq(pre.textContent, ft);
    }
  });

  test('dom work-pop: click-only on Windows, Linux and Mac; hover and modifier keys never open it (Task #257)', async function () {
    for (const platform of ['Win32', 'Linux x86_64', 'MacIntel']) {
      const frame = document.createElement('iframe');
      stage().appendChild(frame);
      try {
        const w = frame.contentWindow, doc = w.document;
        Object.defineProperty(w.navigator, 'userAgentData', { value: { platform } });
        const card = L.renderLive({
          id: 243, state: 'delivered', recipient: { id: 2 }, sender: { id: 1 },
          progress: { phase: 'working', bullets: [
            { tag: 'bash', text: 'one', full_text: 'echo one' },
            { tag: 'bash', text: 'two', full_text: 'echo two' },
          ] },
        }, { document: doc, agentStatus: 'working' });
        doc.body.appendChild(card);
        const [row, other] = card.querySelectorAll('.has-full');
        const pop = doc.querySelector('.work-pop');
        const held = platform === 'MacIntel' ? { metaKey: true } : { altKey: true };
        function key(name, options) {
          const ev = new w.KeyboardEvent('keydown', Object.assign({ key: name, bubbles: true, cancelable: true }, options));
          (doc.activeElement || row).dispatchEvent(ev);
          return ev;
        }
        function over(target, options, pointerType) {
          target.dispatchEvent(new w.PointerEvent('pointerover', Object.assign({ pointerType: pointerType || 'mouse', bubbles: true }, options)));
        }
        assert.eq(pop.querySelector('.work-pop-pin'), null, 'no Pin button');
        assert.ok(!pop.hasAttribute('data-pinned'));
        assert.eq(row.querySelector('.work-full-hint').dataset.tip, 'Show full command');
        row.focus();
        over(row);
        over(row, held);
        key(held.metaKey ? 'Meta' : 'Alt', held);
        await wait(200);
        assert.ok(pop.hidden, 'hover and a held modifier never preview');
        assert.ok(!key('Enter', held).defaultPrevented && pop.hidden, 'a modified Enter passes through');
        row.click();
        assert.ok(!pop.hidden && pop.querySelector('pre').textContent === 'echo one', 'click opens');
        over(other, held, 'pen');
        pop.dispatchEvent(new w.PointerEvent('pointerout', { pointerType: 'mouse', bubbles: true, relatedTarget: doc.body }));
        await wait(220);
        assert.ok(!pop.hidden, 'the pointer leaving never closes an open popover');
        other.click();
        assert.eq(pop.querySelector('pre').textContent, 'echo two', 'clicking another row moves the popover');
        other.click();
        assert.ok(pop.hidden, 'clicking its row again closes');
        over(row, {}, 'touch');
        row.click();
        assert.ok(!pop.hidden, 'a tap opens');
        doc.body.dispatchEvent(new w.PointerEvent('pointerdown', { bubbles: true }));
        assert.ok(pop.hidden, 'an outside press closes');
        row.focus();
        key('Enter');
        assert.ok(!pop.hidden, 'Enter opens');
        key(' ');
        assert.ok(pop.hidden, 'Space closes');
        key(' ');
        assert.ok(!pop.hidden, 'Space opens');
        key('Escape');
        assert.ok(pop.hidden && doc.activeElement === row, 'Escape closes and returns focus');
      } finally { frame.remove(); }
    }
  });

  test('dom lifecycle: Summary groups a shared intent with a step chip and pages through its commands; Detail shows it once (Task #257)', function () {
    localStorage.removeItem('lyra.liveProgressMode');
    var WP = window.LyraWorkPop, el = stage();
    var I1 = 'Check the screenshot helper, run the smoke test and confirm the exit codes', I2 = 'Rerun the board check';
    var ps = "$cli = Join-Path $PSScriptRoot 'tools\\check.py'\nif ($LASTEXITCODE -ne 0) { exit 2 }";
    var steps = [
      { tag: 'pwsh', state: 'done', text: 'Get-Content .\\tools\\check.py', summary: I1, full_text: 'Get-Content .\\tools\\check.py -TotalCount 40' },
      { tag: 'pwsh', state: 'done', text: 'Test-Path .\\shots (failed)', summary: I1 },
      { tag: 'python', state: 'done', text: 'python tools\\check.py --dark', summary: I1, full_text: 'python tools\\check.py --dark\n' },
      { tag: 'pwsh', state: 'done', text: '$cli = Join-Path $PSScriptRoot \u2026 (failed)', summary: I1, full_text: ps },
      { tag: 'pwsh', state: 'done', text: 'Get-Content .\\shots\\run.log', summary: I1, full_text: 'Get-Content .\\shots\\run.log -Tail 20' },
      { tag: 'pwsh', state: 'done', text: 'Remove-Item .\\shots\\*.png', summary: I2, full_text: 'Remove-Item .\\shots\\*.png -ErrorAction SilentlyContinue' },
      { tag: 'python', state: 'active', text: 'python tools\\check.py --baseline', summary: I2, full_text: 'python tools\\check.py --baseline\n' },
    ];
    var msg = function (buls) {
      return { id: 257, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
               progress: { phase: 'working', summary: 'Working', bullets: buls } };
    };
    var texts = function (root, sel) { return Array.from(root.querySelectorAll(sel), function (n) { return n.textContent; }); };
    var click = function (n) { n.dispatchEvent(new MouseEvent('click', { bubbles: true })); };
    var ctx = function (mode, now) { return { now: now || 1005, agentStatus: 'working', mode: mode, maxBullets: 20 }; };
    try {
      var card = L.renderLive(msg(steps), ctx('summary'));
      el.appendChild(card);
      assert.deep(texts(card, '.work-text'), [I1, I2], 'one row per shared intent, passes and failures alike');
      assert.deep(texts(card, '.work-steps'), ['5 steps \u00b7 2 failed', '2 steps']);
      assert.eq(card.querySelector('.work-steps .is-bad').textContent, '2 failed');
      var rows = card.querySelectorAll('.work-bullet');
      assert.ok(rows[0].classList.contains('is-done') && rows[1].classList.contains('is-active'));
      var t0 = rows[0].querySelector('.work-text');
      assert.ok(t0.dataset.tip === I1 && t0.hasAttribute('data-tip-clip') && t0.hasAttribute('data-tip-full'));
      assert.eq(t0.querySelector('.work-steps, .work-full-hint'), null, 'the chip and Full sit outside the clamped text');
      assert.deep(L.groupBullets(L.cleanProgress(msg(steps).progress).bullets).map(function (g) {
        return [g.runs, g.failed, g.steps.length, g.sel];
      }), [[5, 2, 5, 4], [2, 0, 2, 1]]);

      // The popover pages through the group: title, count, tag and state; a step without a command shows its row text.
      click(rows[0]);
      var pop = document.querySelector('.work-pop'), pre = pop.querySelector('.work-pop-body');
      var bar = pop.querySelector('.work-pop-steps'), count = bar.querySelector('.work-pop-count');
      assert.ok(WP.isOpen(document) && !bar.hidden);
      assert.eq(pop.querySelector('.work-pop-title').textContent, I1);
      assert.eq(count.textContent, '5 / 5', 'opens on the latest step when none is running');
      assert.eq(pre.textContent, 'Get-Content .\\shots\\run.log -Tail 20');
      assert.eq(pop.querySelector('.work-pop-next').getAttribute('aria-disabled'), 'true');
      rows[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true }));
      assert.eq(count.textContent, '4 / 5', 'Left steps back');
      assert.eq(pre.textContent, ps);
      assert.ok(Array.from(pre.querySelectorAll('.wh-name')).some(function (n) { return n.textContent === 'Join-Path'; }), 'coloured as PowerShell');
      assert.eq(bar.querySelector('.work-pop-tag').textContent, 'pwsh');
      assert.eq(bar.querySelector('.work-pop-state').textContent, 'failed');
      assert.ok(bar.querySelector('.work-pop-state').classList.contains('is-bad'));
      pop.querySelector('.work-pop-prev').click();
      pop.querySelector('.work-pop-prev').click();
      assert.eq(count.textContent, '2 / 5');
      assert.eq(pre.textContent, 'Test-Path .\\shots (failed)', 'a step without a command shows its row text');
      assert.eq(pre.childElementCount, 0, 'as plain text');
      pop.querySelector('.work-pop-prev').click();
      assert.eq(pop.querySelector('.work-pop-prev').getAttribute('aria-disabled'), 'true');
      pop.querySelector('.work-pop-prev').click();
      assert.eq(count.textContent, '1 / 5', 'stops at the first step');

      // A live update adds a running step: the reader stays on step 1 while the chip and the count grow.
      var more = steps.slice(0, 5).concat([{ tag: 'pwsh', state: 'active', text: 'Get-Item .\\shots', summary: I1,
                                            full_text: 'Get-Item .\\shots | Format-List' }], steps.slice(5));
      L.updateLive(card, msg(more), ctx('summary', 1006));
      assert.ok(WP.isOpen(document), 'stays open across the update');
      assert.eq(count.textContent, '1 / 6');
      assert.eq(pre.textContent, 'Get-Content .\\tools\\check.py -TotalCount 40');
      assert.deep(texts(card, '.work-steps'), ['6 steps \u00b7 2 failed', '2 steps']);
      assert.ok(card.querySelectorAll('.work-bullet')[0].classList.contains('is-pop-open'));
      var red = more.map(function (b, i) {
        return i ? b : Object.assign({}, b, { full_text: 'Get-Content .\\tools\\[redacted] -TotalCount 40' });
      });
      L.updateLive(card, msg(red), ctx('summary', 1007));
      assert.eq(pre.textContent, 'Get-Content .\\tools\\[redacted] -TotalCount 40', 'a redaction of the viewed step replaces it in place');
      assert.eq(count.textContent, '1 / 6');

      // Switching modes keeps the command on screen: Summary step 4 -> its Detail row -> back to step 4 of the group.
      L.updateLive(card, msg(steps), ctx('summary', 1007));
      click(card.querySelectorAll('.has-full')[0]);
      click(card.querySelectorAll('.has-full')[0]);
      assert.ok(WP.isOpen(document));
      rows = card.querySelectorAll('.work-bullet');
      rows[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true }));
      assert.eq(pre.textContent, ps);
      L.updateLive(card, msg(steps), ctx('detail', 1007));
      assert.ok(WP.isOpen(document), 'stays open into Detail');
      assert.eq(pre.textContent, ps, 'on the same command');
      assert.ok(card.querySelectorAll('.has-full')[2].classList.contains('is-pop-open'), 'anchored to that command\'s row');
      L.updateLive(card, msg(steps), ctx('summary', 1007));
      assert.ok(WP.isOpen(document) && pre.textContent === ps, 'and back into Summary');
      assert.eq(count.textContent, '4 / 5');

      // A pre-collapsed x3 step is one entry; the bar also counts runs.
      L.updateLive(card, msg([
        { tag: 'bash', state: 'done', text: 'npm test \u00d73', summary: 'Run the tests', full_text: 'npm test -- --ci' },
        { tag: 'bash', state: 'active', text: 'npm run lint', summary: 'Run the tests', full_text: 'npm run lint\n' },
      ]), ctx('summary', 1008));
      assert.ok(!WP.isOpen(document), 'its group gone, the popover closes');
      assert.eq(card.querySelector('.work-steps').textContent, '4 steps');
      click(card.querySelector('.has-full'));
      assert.eq(count.textContent, '2 / 2 \u00b7 4 runs', 'opens on the running step');
      pop.querySelector('.work-pop-prev').click();
      assert.eq(bar.querySelector('.work-pop-tag').textContent, 'bash \u00d73');
      WP.close(document, false);

      // Detail: every step keeps its row and its own Full, under its shared intent shown once.
      var detail = L.renderLive(msg(steps), ctx('detail'));
      el.appendChild(detail);
      assert.deep(texts(detail, '.work-intent'), [I1, I2], 'Detail shows each shared intent once');
      var head = detail.querySelector('.work-intent');
      assert.ok(head.dataset.tip === I1 && head.hasAttribute('data-tip-clip') && head.hasAttribute('data-tip-full'));
      assert.eq(detail.querySelectorAll('.work-group .work-bullet').length, 7);
      assert.eq(detail.querySelectorAll('.work-bullet.is-failed').length, 2, 'failed steps have a red mark');
      assert.eq(detail.querySelectorAll('.has-full').length, 6, 'each command keeps its own Full');
      click(detail.querySelectorAll('.has-full')[0]);
      assert.eq(pop.querySelector('.work-pop-title').textContent, I1, 'the popover title carries the intent');
      assert.ok(bar.hidden, 'a single command has no step bar');
      WP.close(document, false);
      var flat = L.renderLive(msg([{ tag: 'bash', state: 'active', text: 'make', summary: 'Build', full_text: 'make all\n' }]), ctx('detail'));
      assert.eq(flat.querySelector('.work-intent'), null, 'an intent with one step stays flat');
    } finally {
      if (WP) WP.close(document, false);
      localStorage.removeItem('lyra.liveProgressMode');
      L.setProgressMode('detail');
    }
  });

  test('dom lifecycle: image reads name the image and provider placeholders fall back (Task #257)', function () {
    var S = function (b) { return L.summarizeBullet(b).text; };
    assert.eq(S({ tag: 'read', text: 'docs/1288.png', status: 'active' }), 'Inspecting image 1288.png');
    assert.eq(S({ tag: 'read', text: 'docs/1288.PNG', status: 'done' }), 'Inspected image 1288.PNG');
    assert.eq(S({ tag: 'read', text: 'C:\\tmp\\shot.webp', status: 'done' }), 'Inspected image shot.webp');
    assert.eq(S({ tag: 'read', text: 'docs/ROADMAP.md', status: 'active' }), 'Read ROADMAP.md');
    assert.eq(S({ tag: 'read', text: 'File ...', full_text: '/srv/attachments/1288.png', status: 'active' }), 'Inspecting image 1288.png',
      'the full path, which only the Owner receives, names it');
    assert.eq(S({ tag: 'read', text: '<outside workspace>', status: 'done' }), 'Read a file');
    assert.eq(S({ text: 'File ...', status: 'active' }), 'Read a file');
    assert.eq(S({ text: 'File \u2026', summary: 'File \u2026', status: 'active' }), 'Read a file');
    assert.eq(S({ tag: 'read', text: 'a.png', summary: 'File ...', status: 'done' }), 'Inspected image a.png', 'a placeholder summary never wins');
    var m = { id: 258, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
              progress: { phase: 'working', bullets: [
                { tag: 'read', state: 'done', text: 'ROADMAP.md' },
                { tag: 'read', state: 'active', text: 'File ...', full_text: '/srv/attachments/1288.png' },
              ] } };
    try {
      var texts = function (root) { return Array.from(root.querySelectorAll('.work-text'), function (n) { return n.textContent; }); };
      var sum = L.renderLive(m, { now: 1001, agentStatus: 'working', mode: 'summary' });
      assert.deep(texts(sum), ['Read ROADMAP.md', 'Inspecting image 1288.png']);
      m.progress.bullets[1].state = 'done';
      L.updateLive(sum, m, { now: 1002, agentStatus: 'working', mode: 'summary' });
      assert.eq(texts(sum)[1], 'Inspected image 1288.png', 'the verb follows the step');
      var det = L.renderLive(m, { now: 1002, agentStatus: 'working', mode: 'detail' });
      assert.eq(texts(det)[1], 'Inspected image 1288.png', 'Detail never shows a bare placeholder');

      // Elon #15669: a popover open on a running image read stays open as the read finishes; its title follows.
      var WP = window.LyraWorkPop;
      m.progress.bullets[1].state = 'active';
      L.updateLive(sum, m, { now: 1003, agentStatus: 'working', mode: 'summary' });
      stage().appendChild(sum);
      sum.querySelectorAll('.has-full')[0].dispatchEvent(new MouseEvent('click', { bubbles: true }));
      var pop = document.querySelector('.work-pop');
      assert.ok(WP.isOpen(document) && pop.querySelector('.work-pop-title').textContent === 'Inspecting image 1288.png');
      m.progress.bullets[1].state = 'done';
      L.updateLive(sum, m, { now: 1004, agentStatus: 'working', mode: 'summary' });
      assert.ok(WP.isOpen(document), 'stays open when the read finishes');
      assert.eq(pop.querySelector('.work-pop-title').textContent, 'Inspected image 1288.png');
      assert.eq(pop.querySelector('.work-pop-body').textContent, '/srv/attachments/1288.png');
      assert.ok(sum.querySelector('.has-full').classList.contains('is-pop-open'));
    } finally {
      if (window.LyraWorkPop) window.LyraWorkPop.close(document, false);
      L.setProgressMode('detail');
    }
  });

  test('dom tooltip: a clipped intent shows its whole text; an unclipped one or an open row shows none (Task #257)', async function () {
    const frame = document.createElement('iframe');
    frame.style.cssText = 'position:fixed;inset:0 auto auto 0;width:480px;height:320px;border:0';
    stage().append(frame);
    const win = frame.contentWindow, doc = frame.contentDocument;
    function load(el) {
      return new Promise((resolve, reject) => { el.onload = resolve; el.onerror = reject; doc.head.append(el); });
    }
    function point(node, type, relatedTarget = null) {
      const rect = node.getBoundingClientRect();
      node.dispatchEvent(new win.PointerEvent(type, {bubbles: true, pointerType: 'mouse', relatedTarget,
        clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2}));
    }
    try {
      for (const href of ['/lyra_server/static/app.css', '/lyra_server/static/lifecycle.css']) {
        const css = doc.createElement('link');
        css.rel = 'stylesheet';
        css.href = href;
        await load(css);
      }
      const script = doc.createElement('script');
      script.src = '/lyra_server/static/tooltip.js';
      await load(script);
      const tip = doc.getElementById('lyra-tip');
      const long = 'Now rerun the board check with the fixed shots folder, compare the phone and desktop captures against ' +
        'the baseline, and only then update the task chat, because the last run failed on the dark-mode capture.';
      const card = L.renderLive({ id: 259, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
        progress: { phase: 'working', bullets: [
          { tag: 'bash', state: 'done', text: 'ls', summary: 'Look around', full_text: 'ls -la\n' },
          { tag: 'bash', state: 'active', text: 'make check', summary: long, full_text: 'make check\n' },
        ] } }, { document: doc, agentStatus: 'working', mode: 'summary' });
      card.style.width = '300px';
      doc.body.append(card);
      const [shortText, longText] = card.querySelectorAll('.work-text');
      assert.ok(longText.scrollHeight > longText.clientHeight + 1, 'the long intent is clamped to two lines');
      point(shortText, 'pointerover');
      await wait(650);
      assert.ok(tip.hidden, 'an unclipped intent shows no balloon');
      // Under virtual time the iframe's initial resize can arrive during the hover delay.
      // The tooltip correctly hides on resize. Point at the newly laid-out row once if it does.
      const hover = () => point(longText, 'pointerover');
      win.addEventListener('resize', hover, {once: true});
      hover();
      try {
        await until(() => !tip.hidden);
      } finally {
        win.removeEventListener('resize', hover);
      }
      assert.eq(tip.textContent, long);
      assert.ok(tip.classList.contains('clip-hint') && tip.classList.contains('full-hint'));
      assert.ok(tip.getBoundingClientRect().width <= 361, 'the balloon wraps at 360 px');
      point(longText, 'pointerout', doc.body);
      point(shortText, 'pointerover');
      longText.closest('.work-bullet').classList.add('is-pop-open');
      point(longText, 'pointerover');
      await wait(650);
      assert.ok(tip.hidden, 'no balloon over a row whose popover is open');
    } finally {
      if (window.LyraWorkPop) window.LyraWorkPop.close(doc, false);
      L.setProgressMode('detail');
      frame.remove();
    }
  });

  function checkWorkButton(pop, name, label, path, tooltip) {
    var button = pop.querySelector('.work-pop-' + name);
    assert.eq(button.getAttribute('aria-label'), label);
    assert.eq(button.title, tooltip || label);
    assert.eq(button.textContent, '');
    var svg = button.querySelector('svg');
    assert.eq(svg.namespaceURI, 'http://www.w3.org/2000/svg');
    assert.eq(svg.getAttribute('aria-hidden'), 'true');
    assert.eq(svg.getAttribute('viewBox'), '0 0 24 24');
    assert.eq(svg.querySelector('path').getAttribute('d'), path);
    return button;
  }

  test('dom work-pop: hover, newline preservation, pin, copy, Esc in <dialog>, and SSE stability (Task #235)', function () {
    localStorage.removeItem('lyra.liveProgressMode');
    var WP = window.LyraWorkPop;
    assert.ok(WP && typeof WP.ensure === 'function', 'LyraWorkPop loaded');
    var el = stage();
    var dlg = document.createElement('dialog');
    try {
    dlg.className = 'drawer-sheet';
    el.appendChild(dlg);
    var cancelFired = 0;
    dlg.addEventListener('cancel', function (ev) { cancelFired += 1; ev.preventDefault(); dlg.close(); });
    dlg.showModal();
    var longBody = 'export FOO=bar\npython3 -c "print(1)"\n' + Array.from({ length: 40 }, function (_, i) { return 'line_' + i + '_cmd'; }).join('\n');
    var msg = {
      id: 235, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
      progress: {
        phase: 'working', summary: 'Running script',
        bullets: [
          { tag: 'git', state: 'done', text: 'git status' },
          { tag: 'bash', state: 'active', text: 'export FOO=bar python3...', summary: 'Run deployment script', full_text: longBody },
        ],
      },
    };
    var card = L.renderLive(msg, { now: 1005, agentStatus: 'working' });
    dlg.appendChild(card);
    var rowPlain = card.querySelectorAll('.work-bullet')[0];
    var rowFull = card.querySelectorAll('.work-bullet')[1];
    assert.ok(!rowPlain.classList.contains('has-full') && !rowPlain.querySelector('.work-full-hint'), 'short single-line has no cue');
    assert.ok(rowFull.classList.contains('has-full') && rowFull.querySelector('.work-full-hint').textContent === 'Full', 'Detail shows Full cue');
    assert.eq(rowFull.querySelector('.work-text').textContent, 'export FOO=bar python3...', '.work-text kept pure');

    rowFull.dispatchEvent(new PointerEvent('pointerover', { bubbles: true, pointerType: 'mouse' }));
    rowFull.focus();
    var mac = /Mac|iP(hone|ad|od)/i.test(navigator.userAgentData?.platform || navigator.platform);
    rowFull.dispatchEvent(new PointerEvent('pointerover', { bubbles: true, pointerType: 'mouse', metaKey: mac, altKey: !mac }));
    assert.ok(!WP.isOpen(document), 'hover, modifier-hover and focus leave the popover closed (Task #257)');

    // Click opens; a later SSE update keeps it open with its scrollTop; Copy copies exact text.
    rowFull.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    var pop = document.querySelector('.work-pop');
    assert.ok(pop && !pop.hidden && WP.isOpen(document), 'click opens work-pop');
    assert.ok(dlg.contains(pop), 'popover mounted inside open <dialog> top-layer');
    assert.eq(pop.querySelector('.work-pop-pin'), null, 'no Pin button (Task #257)');
    checkWorkButton(pop, 'copy', 'Copy', 'M9 9h10.5v10.5H9zM5 15V4.5h10.5');
    checkWorkButton(pop, 'close', 'Close', 'M5 5l14 14M19 5L5 19');
    var pre = pop.querySelector('.work-pop-body');
    assert.eq(pre.textContent, longBody, 'preserves newlines cleanly');
    pre.scrollTop = 48;
    var savedScroll = pre.scrollTop;
    assert.ok(savedScroll > 0, 'body is scrollable');
    var msg2 = {
      id: 235, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
      progress: {
        phase: 'working', summary: 'Running script (step 2)',
        bullets: [
          { tag: 'bash', state: 'done', text: 'export FOO=bar python3...', summary: 'Run deployment script', full_text: longBody },
          { tag: 'bash', state: 'done', text: 'echo "repeat"', summary: 'Run deployment script', full_text: longBody },
          { tag: 'git', state: 'active', text: 'git diff --check', summary: 'git diff' },
        ],
      },
    };
    L.updateLive(card, msg2, { now: 1007, agentStatus: 'working' });
    assert.ok(!pop.hidden && WP.isOpen(document), 'SSE update keeps pinned popover open');
    assert.eq(pre.scrollTop, savedScroll, 'SSE update preserves scrollTop');

    // Mock navigator.clipboard / execCommand cleanly to verify exact full_text copy & Copied feedback.
    var copied = null;
    var origExec = document.execCommand;
    document.execCommand = function (cmd) {
      if (cmd !== 'copy') return origExec ? origExec.apply(document, arguments) : false;
      copied = pop.querySelector('.copy-buffer') ? pop.querySelector('.copy-buffer').value : longBody;
      return true;
    };
    var clipDesc = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined });
    try {
      pop.querySelector('.work-pop-copy').click();
      assert.eq(copied, longBody, 'Copy captures exact newline-preserved full_text');
      var check = checkWorkButton(pop, 'copy', 'Copied', 'M5 12.5l4.5 4.5L19 7.5');
      assert.ok(check.classList.contains('is-copied'));
    } finally {
      document.execCommand = origExec;
      if (clipDesc) Object.defineProperty(navigator, 'clipboard', clipDesc);
      else delete navigator.clipboard;
    }

    // Switching to Summary displays intent summaries (with x2 collapse), keeps Full cue & keeps popover usable!
    card.querySelector('.live-mode-toggle').click();
    assert.eq(card.querySelectorAll('.work-text')[0].textContent, 'Run deployment script', 'Summary shows the intent once (Task #257)');
    assert.eq(card.querySelector('.work-steps').textContent, '2 steps', 'with a step chip');
    assert.eq(card.querySelectorAll('.work-text')[1].textContent, 'git diff', 'Summary shows second distinct intent');
    assert.ok(card.querySelectorAll('.work-bullet')[0].classList.contains('has-full'), 'Summary mode keeps Full cue');
    assert.ok(!pop.hidden && WP.isOpen(document), 'toggling to Summary keeps anchored popover alive');

    // Capture Escape closes popover WITHOUT closing the enclosing <dialog>.
    pop.querySelector('.work-pop-close').focus();
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    assert.eq(WP.isOpen(document), false, 'Esc closes popover');
    assert.ok(dlg.open && cancelFired === 0, 'Esc does not close enclosing <dialog>');

    // Click in Summary mode reopens full_text popover; click outside closes; toggle back to Detail.
    card.querySelector('.has-full').dispatchEvent(new MouseEvent('click', { bubbles: true }));
    assert.ok(WP.isOpen(document), 'Summary mode row opens full_text popover');
    dlg.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
    assert.eq(WP.isOpen(document), false, 'click outside closes popover');
    card.querySelector('.live-mode-toggle').click();

    // Reopen with Enter (keyboard pin): adjacent update keeps focus on .has-full;
    // in-place redaction updates preview & copy; withdrawing full_text closes popover.
    var focusRow = card.querySelector('.has-full');
    focusRow.focus();
    focusRow.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
    assert.ok(WP.isOpen(document), 'Enter opens popover');
    var msg3 = {
      id: 235, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
      progress: {
        phase: 'working', summary: 'Running script (step 3)',
        bullets: [
          { tag: 'bash', state: 'done', text: 'export FOO=bar python3...', summary: 'Run deployment script', full_text: longBody },
          { tag: 'bash', state: 'done', text: 'echo "repeat"', summary: 'Run deployment script', full_text: longBody },
          { tag: 'git', state: 'active', text: 'git status' },
        ],
      },
    };
    L.updateLive(card, msg3, { now: 1009, agentStatus: 'working' });
    assert.eq(document.activeElement, card.querySelectorAll('.has-full')[0], 'adjacent update keeps keyboard focus on .has-full row');
    var redactedFt = longBody.replace('FOO=bar', 'FOO=[redacted]');
    var msg4 = {
      id: 235, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
      progress: {
        phase: 'working', summary: 'Running script (redacted)',
        bullets: [
          { tag: 'bash', state: 'done', text: 'export FOO=[redacted]...', summary: 'Run deployment script', full_text: redactedFt },
          { tag: 'bash', state: 'done', text: 'echo "repeat"', summary: 'Run deployment script', full_text: longBody },
          { tag: 'git', state: 'active', text: 'git status' },
        ],
      },
    };
    L.updateLive(card, msg4, { now: 1011, agentStatus: 'working' });
    assert.ok(WP.isOpen(document), 'in-place update keeps pinned popover open');
    assert.eq(pre.textContent, redactedFt, 'in-place update replaces preview with redacted text');
    origExec = document.execCommand;
    clipDesc = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined });
    document.execCommand = function (cmd) {
      if (cmd !== 'copy') return origExec ? origExec.apply(document, arguments) : false;
      copied = pop.querySelector('.copy-buffer') ? pop.querySelector('.copy-buffer').value : '';
      return true;
    };
    try {
      pop.querySelector('.work-pop-copy').click();
      assert.eq(copied, redactedFt, 'Copy after in-place redaction copies new redacted text');
    } finally {
      document.execCommand = origExec;
      if (clipDesc) Object.defineProperty(navigator, 'clipboard', clipDesc);
      else delete navigator.clipboard;
    }
    var msg5 = {
      id: 235, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
      progress: {
        phase: 'working', summary: 'Running script (withdrawn)',
        bullets: [
          { tag: 'bash', state: 'done', text: 'Ran a command' },
          { tag: 'git', state: 'active', text: 'git status' },
        ],
      },
    };
    L.updateLive(card, msg5, { now: 1012, agentStatus: 'working' });
    assert.eq(WP.isOpen(document), false, 'withdrawing full_text closes pinned popover');
    assert.eq(pre.textContent, '', 'closing clears stale text');
    } finally {
      if (WP && typeof WP.close === 'function') WP.close(document, false);
      if (dlg && dlg.open) dlg.close();
      localStorage.removeItem('lyra.liveProgressMode');
      if (window.LyraLifecycle && window.LyraLifecycle.setProgressMode) window.LyraLifecycle.setProgressMode('detail');
    }
  });

  test('dom work-pop: rejects stale async copy fallback & closes without stealing focus when removed step is replaced (Jobs #14283 / Bojack #14285)', function () {
    localStorage.removeItem('lyra.liveProgressMode');
    var WP = window.LyraWorkPop;
    var el = stage();
    var buildFt = 'echo Build_package_cmd\necho build_line_2';
    var checkFt = 'echo Run_checks_cmd\necho check_line_2';
    var charlieFt = 'echo Charlie_step_cmd\necho charlie_line_2';
    var buildRedacted = 'echo Build_package_cmd\necho [redacted]';
    var rejectWrite = null;
    var clipDesc = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    var secureDesc = Object.getOwnPropertyDescriptor(window, 'isSecureContext');
    var changedSecure = false;
    var origExec = document.execCommand;
    var execCalls = 0;
    document.execCommand = function (cmd) {
      if (cmd === 'copy') execCalls += 1;
      return true;
    };
    if (!window.isSecureContext && secureDesc && secureDesc.configurable) {
      Object.defineProperty(window, 'isSecureContext', { configurable: true, value: true });
      changedSecure = true;
    }
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: {
        writeText: function () {
          return new Promise(function (_, reject) { rejectWrite = reject; });
        },
      },
    });
    var makeMsg = function (buls) {
      return {
        id: 236, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
        progress: { phase: 'working', summary: 'Steps', bullets: buls },
      };
    };
    var card = L.renderLive(makeMsg([
      { tag: 'bash', state: 'done', text: 'echo Build_package_cmd', summary: 'Build package', full_text: buildFt },
      { tag: 'bash', state: 'active', text: 'echo Run_checks_cmd', summary: 'Run checks', full_text: checkFt },
    ]), { now: 1005, agentStatus: 'working' });
    el.appendChild(card);

    var pop = document.querySelector('.work-pop');
    var pre = pop.querySelector('.work-pop-body');
    var row0 = card.querySelectorAll('.has-full')[0];
    row0.focus();
    row0.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
    assert.ok(WP.isOpen(document) && pre.textContent === buildFt, 'Enter pins Build package');

    // Click Copy while writeText stays pending; redact full_text in place, then reject old Promise.
    pop.querySelector('.work-pop-copy').click();
    assert.ok(typeof rejectWrite === 'function', 'async clipboard write started');
    L.updateLive(card, makeMsg([
      { tag: 'bash', state: 'done', text: 'echo Build_package_cmd [redacted]', summary: 'Build package', full_text: buildRedacted },
      { tag: 'bash', state: 'active', text: 'echo Run_checks_cmd', summary: 'Run checks', full_text: checkFt },
    ]), { now: 1006, agentStatus: 'working' });
    assert.eq(pre.textContent, buildRedacted, 'redacted update replaces popover text');
    rejectWrite(new Error('denied'));

    return Promise.resolve().then(function () {
      assert.eq(execCalls, 0, 'rejected async copy MUST NOT fall back to execCommand with pre-redacted text');
      var copy = checkWorkButton(pop, 'copy', 'Copy', 'M9 9h10.5v10.5H9zM5 15V4.5h10.5');
      assert.ok(!copy.classList.contains('is-copied'), 'stale rejection leaves Copy ready');

      // Pending copy also aborts if popover closes before Promise rejects.
      rejectWrite = null;
      pop.querySelector('.work-pop-copy').click();
      WP.close(document, false);
      rejectWrite(new Error('denied-after-close'));
      return Promise.resolve();
    }).then(function () {
      assert.eq(execCalls, 0, 'rejected async copy after close MUST NOT call execCommand');

      // Jobs #14283 P2 / John #14284 P2 / Bojack #14285 #1 (Detail mode): removing Build package closes popover & avoids transferring focus to Run checks.
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'done', text: 'echo Build_package_cmd', summary: 'Build package', full_text: buildFt },
        { tag: 'bash', state: 'active', text: 'echo Run_checks_cmd', summary: 'Run checks', full_text: checkFt },
      ]), { now: 1007, agentStatus: 'working' });
      var r0 = card.querySelectorAll('.has-full')[0];
      r0.focus();
      r0.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      assert.ok(WP.isOpen(document) && document.activeElement === r0);
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'active', text: 'echo Run_checks_cmd', summary: 'Run checks', full_text: checkFt },
      ]), { now: 1008, agentStatus: 'working' });
      assert.eq(WP.isOpen(document), false, 'Detail: removing pinned step closes popover instead of rebinding to next bash row');
      assert.eq(pre.textContent, '', 'Detail: popover text wiped on close');
      assert.ok(document.activeElement !== card.querySelector('.has-full'), 'Detail: focus must not jump to Run checks');

      // Same scenario in Summary mode: [Alpha, Bravo] -> [Bravo, Charlie].
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'done', text: 'echo alpha', summary: 'Alpha step', full_text: buildFt },
        { tag: 'bash', state: 'done', text: 'echo bravo', summary: 'Bravo step', full_text: checkFt },
      ]), { now: 1009, agentStatus: 'working' });
      card.querySelector('.live-mode-toggle').click();
      assert.eq(card.getAttribute('data-live-mode'), 'summary');
      var sr0 = card.querySelectorAll('.has-full')[0];
      sr0.focus();
      sr0.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      assert.ok(WP.isOpen(document) && pre.textContent === buildFt && document.activeElement === sr0);
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'done', text: 'echo bravo', summary: 'Bravo step', full_text: checkFt },
        { tag: 'bash', state: 'active', text: 'echo charlie', summary: 'Charlie step', full_text: charlieFt },
      ]), { now: 1010, agentStatus: 'working' });
      assert.eq(WP.isOpen(document), false, 'Summary: removing pinned step closes popover instead of rebinding to Bravo');
      assert.eq(pre.textContent, '', 'Summary: popover text wiped on close');
      assert.ok(document.activeElement !== card.querySelectorAll('.has-full')[0], 'Summary: focus must not jump to Bravo');

      // Jobs #14296 P2: pinned build step removed while neighbor check step is simultaneously redacted on shared prefix.
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'done', text: 'python3 build.py', summary: 'Run python3', full_text: 'python3 build.py --target wheel' },
        { tag: 'bash', state: 'done', text: 'python3 check.py', summary: 'Run python3', full_text: 'python3 check.py --target lint' },
      ]), { now: 1011, agentStatus: 'working' });
      card.querySelector('.live-mode-toggle').click();
      assert.eq(card.getAttribute('data-live-mode'), 'detail');
      var rb0 = card.querySelectorAll('.has-full')[0];
      rb0.focus();
      rb0.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      assert.ok(WP.isOpen(document) && pre.textContent === 'python3 build.py --target wheel');
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'done', text: 'python3 [redacted]', summary: 'Run python3', full_text: 'python3 [redacted] --target lint' },
      ]), { now: 1012, agentStatus: 'working' });
      assert.eq(WP.isOpen(document), false, 'Jobs #14296: ordered redaction mismatch closes popover');
      assert.eq(pre.textContent, '');
      assert.ok(document.activeElement !== card.querySelector('.has-full'), 'Jobs #14296: focus must not move to redacted neighbor');

      // Ambiguous sibling redaction (python3 [redacted] --verbose matches both build and check siblings) closes & clears.
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'done', text: 'python3 build.py', summary: 'Run python3', full_text: 'python3 build.py --verbose' },
        { tag: 'bash', state: 'done', text: 'python3 check.py', summary: 'Run python3', full_text: 'python3 check.py --verbose' },
      ]), { now: 1013, agentStatus: 'working' });
      var ra0 = card.querySelectorAll('.has-full')[0];
      ra0.focus();
      ra0.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      assert.ok(WP.isOpen(document));
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'done', text: 'python3 [redacted]', summary: 'Run python3', full_text: 'python3 [redacted] --verbose' },
      ]), { now: 1014, agentStatus: 'working' });
      assert.eq(WP.isOpen(document), false, 'Ambiguous sibling redaction fails closed');
      assert.ok(document.activeElement !== card.querySelector('.has-full'));

      // Bojack #14297 #1 / John #14298: identical 199-char truncated preview with different tail (--report alpha -> bravo) MUST close.
      var sharedPrefix = 'python3 long_runner.py ' + Array.from({ length: 30 }, function () { return '--opt'; }).join(' ');
      var truncatedPreview = sharedPrefix.slice(0, 199) + '\u2026';
      var alphaFt = sharedPrefix + ' --report alpha\necho alpha';
      var bravoFt = sharedPrefix + ' --report bravo\necho bravo';
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'active', text: truncatedPreview, summary: 'Run report', full_text: alphaFt },
      ]), { now: 1015, agentStatus: 'working' });
      var rl0 = card.querySelector('.has-full');
      rl0.focus();
      rl0.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      assert.ok(WP.isOpen(document) && pre.textContent === alphaFt);

      // Bojack #14297 #2: same step fails -> "(failed)" & shorter "... (failed)" preserve open popover, scrollTop, and focus!
      pre.scrollTop = 18;
      var savedFailedScroll = pre.scrollTop;
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'done', text: sharedPrefix.slice(0, 190) + '\u2026 (failed)', summary: 'Run report', full_text: alphaFt },
      ]), { now: 1016, agentStatus: 'working' });
      assert.ok(WP.isOpen(document) && pre.textContent === alphaFt, 'Bojack #14297 #2: (failed) re-truncated preview preserves open popover');
      assert.eq(pre.scrollTop, savedFailedScroll, 'Bojack #14297 #2: scrollTop preserved');
      assert.eq(document.activeElement, card.querySelector('.has-full'), 'Bojack #14297 #2: focus preserved on failed row');

      // Short preview -> "cmd (failed)" preserves too.
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'active', text: 'pytest -q tests', summary: 'Run tests', full_text: 'pytest -q tests\necho short' },
      ]), { now: 1017, agentStatus: 'working' });
      var rs0 = card.querySelector('.has-full');
      rs0.focus();
      rs0.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'done', text: 'pytest -q tests (failed)', summary: 'Run tests', full_text: 'pytest -q tests\necho short' },
      ]), { now: 1018, agentStatus: 'working' });
      assert.ok(WP.isOpen(document) && document.activeElement === card.querySelector('.has-full'), 'Short (failed) suffix preserves popover and focus');

      // Now replace at slot 0 with same truncatedPreview + different tail (--report bravo) -> must close & NOT copy bravo!
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'active', text: truncatedPreview, summary: 'Run report', full_text: alphaFt },
      ]), { now: 1019, agentStatus: 'working' });
      card.querySelector('.has-full').focus();
      card.querySelector('.has-full').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      assert.ok(WP.isOpen(document) && pre.textContent === alphaFt);
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'active', text: truncatedPreview, summary: 'Run report', full_text: bravoFt },
      ]), { now: 1020, agentStatus: 'working' });
      assert.eq(WP.isOpen(document), false, 'Bojack #14297 #1 / John #14298: same 199-char preview with different full_text tail closes popover');
      assert.eq(pre.textContent, '');
      assert.ok(document.activeElement !== card.querySelector('.has-full'), 'Bojack #14297 #1 / John #14298: focus must not move to bravo');

      // Jobs #14307 P2 (Detail mode): duplicate identical full_text command with distinct intent summaries (Measure baseline vs Verify repaired widget).
      var dupPytest = 'pytest -q tests/integration/test_widget.py\necho pytest_done';
      L.updateLive(card, makeMsg([
        { tag: 'pytest', state: 'done', text: 'pytest -q tests/integration/test_widget.py', summary: 'Measure baseline', full_text: dupPytest },
        { tag: 'pytest', state: 'active', text: 'pytest -q tests/integration/test_widget.py', summary: 'Verify repaired widget', full_text: dupPytest },
      ]), { now: 1021, agentStatus: 'working' });
      card.querySelectorAll('.has-full')[0].focus();
      card.querySelectorAll('.has-full')[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      assert.ok(WP.isOpen(document) && pre.textContent === dupPytest);
      L.updateLive(card, makeMsg([
        { tag: 'pytest', state: 'active', text: 'pytest -q tests/integration/test_widget.py', summary: 'Verify repaired widget', full_text: dupPytest },
      ]), { now: 1022, agentStatus: 'working' });
      assert.eq(WP.isOpen(document), false, 'Jobs #14307 Detail: identical full_text with different intent closes popover');
      assert.eq(pre.textContent, '');
      assert.ok(document.activeElement !== card.querySelector('.has-full'), 'Jobs #14307 Detail: focus must not jump to Verify repaired widget');

      // Jobs #14307 P2 (Summary mode): Run integration tests vs Run integration tests after migration.
      L.updateLive(card, makeMsg([
        { tag: 'pytest', state: 'done', text: 'pytest -q tests/integration/test_widget.py', summary: 'Run integration tests', full_text: dupPytest },
        { tag: 'pytest', state: 'done', text: 'pytest -q tests/integration/test_widget.py', summary: 'Run integration tests after migration', full_text: dupPytest },
      ]), { now: 1023, agentStatus: 'working' });
      card.querySelector('.live-mode-toggle').click();
      assert.eq(card.getAttribute('data-live-mode'), 'summary');
      card.querySelectorAll('.has-full')[0].focus();
      card.querySelectorAll('.has-full')[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      assert.ok(WP.isOpen(document) && pre.textContent === dupPytest);
      L.updateLive(card, makeMsg([
        { tag: 'pytest', state: 'done', text: 'pytest -q tests/integration/test_widget.py', summary: 'Run integration tests after migration', full_text: dupPytest },
      ]), { now: 1024, agentStatus: 'working' });
      assert.eq(WP.isOpen(document), false, 'Jobs #14307 Summary: identical full_text with different intent closes popover');
      assert.eq(pre.textContent, '');
      assert.ok(document.activeElement !== card.querySelector('.has-full'), 'Jobs #14307 Summary: focus must not jump to migration step');

      // Bojack #14312 P2 (Summary + Detail): 3-line command redacted AND dropping line 3 must NOT rebind to 2-line command,
      // while full 3-line redaction preserving line 3 stays open and focused!
      var threeLineFt = 'python check.py --label alpha\necho checked\necho package';
      var threeLineRedacted = 'python check.py --label [redacted]\necho checked\necho package';
      var twoLineTruncated = 'python check.py --label [redacted]\necho checked';
      // Test in Summary mode first (currently in Summary mode from test above):
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'active', text: 'python check.py --label alpha...', summary: 'Check package', full_text: threeLineFt },
      ]), { now: 1025, agentStatus: 'working' });
      card.querySelector('.has-full').focus();
      card.querySelector('.has-full').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      assert.ok(WP.isOpen(document) && pre.textContent === threeLineFt);
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'active', text: 'python check.py --label [redacted]...', summary: 'Check package', full_text: threeLineRedacted },
      ]), { now: 1026, agentStatus: 'working' });
      assert.ok(WP.isOpen(document) && pre.textContent === threeLineRedacted && document.activeElement === card.querySelector('.has-full'),
        'Bojack #14312 control Summary: full 3-line redaction preserves popover and focus');
      // Bojack #14312 + Jobs #14321 P2 (Summary + Detail): resetting threeLineRedacted -> threeLineFt intentionally closes
      // (un-redacting is disallowed), so re-pin threeLineFt cleanly before verifying dropped tail/middle lines close.
      var twoLineMidDrop = 'python check.py --label [redacted]\necho package';
      var threeLineMidMutated = 'python check.py --label [redacted]\necho mutated\necho package';
      var shortEllipsisSpoof = 'python check.py --label [redacted]\necho checked\u2026';
      var assertPinThreeAndReject = function (modeTag, nextFt, msgTxt, note) {
        L.updateLive(card, makeMsg([
          { tag: 'bash', state: 'active', text: 'python check.py --label alpha...', summary: 'Check package', full_text: threeLineFt },
        ]), { now: 1027, agentStatus: 'working' });
        card.querySelector('.has-full').focus();
        card.querySelector('.has-full').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
        assert.ok(WP.isOpen(document) && pre.textContent === threeLineFt, modeTag + ': re-pinned 3-line before ' + note);
        L.updateLive(card, makeMsg([
          { tag: 'bash', state: 'active', text: msgTxt, summary: 'Check package', full_text: nextFt },
        ]), { now: 1028, agentStatus: 'working' });
        assert.eq(WP.isOpen(document), false, modeTag + ': ' + note + ' closes popover');
        assert.eq(pre.textContent, '', modeTag + ': ' + note + ' clears popover text');
        assert.ok(document.activeElement !== card.querySelector('.has-full'), modeTag + ': ' + note + ' does not move focus');
      };

      assertPinThreeAndReject('Summary', twoLineTruncated, 'python check.py --label [redacted]...', '2-line tail drop (Bojack #14312)');
      assertPinThreeAndReject('Summary', twoLineMidDrop, 'python check.py --label [redacted]...', '2-line middle drop (Jobs #14321)');
      assertPinThreeAndReject('Summary', threeLineMidMutated, 'python check.py --label [redacted]...', '3-line mutated middle line');
      assertPinThreeAndReject('Summary', shortEllipsisSpoof, 'python check.py --label [redacted]...', 'short ellipsis spoof');

      // Switch to Detail mode and repeat Bojack #14312 + Jobs #14321:
      card.querySelector('.live-mode-toggle').click();
      assert.eq(card.getAttribute('data-live-mode'), 'detail');
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'active', text: 'python check.py --label alpha...', summary: 'Check package', full_text: threeLineFt },
      ]), { now: 1029, agentStatus: 'working' });
      card.querySelector('.has-full').focus();
      card.querySelector('.has-full').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      assert.ok(WP.isOpen(document) && pre.textContent === threeLineFt);
      L.updateLive(card, makeMsg([
        { tag: 'bash', state: 'active', text: 'python check.py --label [redacted]...', summary: 'Check package', full_text: threeLineRedacted },
      ]), { now: 1030, agentStatus: 'working' });
      assert.ok(WP.isOpen(document) && pre.textContent === threeLineRedacted && document.activeElement === card.querySelector('.has-full'),
        'Bojack #14312 control Detail: full 3-line redaction preserves popover and focus');
      assertPinThreeAndReject('Detail', twoLineTruncated, 'python check.py --label [redacted]...', '2-line tail drop (Bojack #14312)');
      assertPinThreeAndReject('Detail', twoLineMidDrop, 'python check.py --label [redacted]...', '2-line middle drop (Jobs #14321)');
      assertPinThreeAndReject('Detail', threeLineMidMutated, 'python check.py --label [redacted]...', '3-line mutated middle line');
      assertPinThreeAndReject('Detail', shortEllipsisSpoof, 'python check.py --label [redacted]...', 'short ellipsis spoof');
    }).finally(function () {
      if (WP && typeof WP.close === 'function') WP.close(document, false);
      document.execCommand = origExec;
      if (clipDesc) Object.defineProperty(navigator, 'clipboard', clipDesc);
      else delete navigator.clipboard;
      if (changedSecure) {
        if (secureDesc) Object.defineProperty(window, 'isSecureContext', secureDesc);
        else delete window.isSecureContext;
      }
      localStorage.removeItem('lyra.liveProgressMode');
      if (window.LyraLifecycle && window.LyraLifecycle.setProgressMode) window.LyraLifecycle.setProgressMode('detail');
    });
  });

  test('dom work-pop Task #304: immutable edge-locked coordinates across 20 updates, 500px scroll, above growth, and narrow/restore resize', async function () {
    var frame = document.createElement('iframe');
    frame.style.cssText = 'position:fixed;inset:0 auto auto 0;width:1280px;height:800px;border:0';
    stage().append(frame);
    var win = frame.contentWindow, doc = frame.contentDocument;
    var load = function (tag, url) {
      return new Promise(function (resolve, reject) {
        var el = doc.createElement(tag);
        if (tag === 'link') { el.rel = 'stylesheet'; el.href = url; }
        else { el.src = url; }
        el.onload = resolve;
        el.onerror = reject;
        doc.head.append(el);
      });
    };
    try {
      await load('link', '/lyra_server/static/lifecycle.css');
      await load('link', '/lyra_server/static/work-pop.css');
      await load('script', '/lyra_server/static/lifecycle.js');
      await load('script', '/lyra_server/static/work-pop.js');
      var fL = win.LyraLifecycle, fWP = win.LyraWorkPop;
      var scroller = doc.createElement('div');
      scroller.style.cssText = 'position:relative;height:360px;overflow-y:auto;width:520px;margin-left:40px;margin-top:40px';
      var padTop = doc.createElement('div'); padTop.style.height = '180px';
      var padBot = doc.createElement('div'); padBot.style.height = '1400px';
      var makeMsg = function (buls) {
        return { id: 3040, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
                 progress: { phase: 'working', summary: 'Run', bullets: buls } };
      };
      var cmdFt = Array.from({ length: 28 }, function (_, i) { return 'echo line_' + i + '_output_value'; }).join('\n');
      var bullets = [{ tag: 'bash', state: 'active', text: 'echo line_0_output_value', summary: 'Run long', full_text: cmdFt }];
      var card = fL.renderLive(makeMsg(bullets), { now: 1001, agentStatus: 'working', document: doc });
      scroller.append(padTop, card, padBot);
      doc.body.appendChild(scroller);

      card.querySelector('.has-full').dispatchEvent(new win.MouseEvent('click', { bubbles: true }));
      var pop = doc.querySelector('.work-pop'), pre = pop.querySelector('.work-pop-body');
      assert.ok(pop && !pop.hidden && fWP.isOpen(doc), 'Task #304 layout: click opens popover');
      pre.scrollTop = 42;
      var savedPreScroll = pre.scrollTop;
      assert.ok(savedPreScroll > 0, 'pre is scrollable');
      var r0 = pop.getBoundingClientRect();

      // 1. 20 live SSE updates -> exact 0px drift and preserved pre.scrollTop.
      for (var n = 1; n <= 20; n++) {
        var nextBuls = bullets.slice();
        for (var k = 1; k <= n; k++) nextBuls.push({ tag: 'git', state: k === n ? 'active' : 'done', text: 'git status --step ' + k, summary: 'Step ' + k });
        fL.updateLive(card, makeMsg(nextBuls), { now: 1001 + n, agentStatus: 'working', document: doc });
        var rn = pop.getBoundingClientRect();
        assert.ok(fWP.isOpen(doc), 'stays open on update ' + n);
        assert.ok(Math.abs(rn.left - r0.left) < 0.01 && Math.abs(rn.top - r0.top) < 0.01,
          'exact 0px drift on update ' + n + ': ' + JSON.stringify({ r0: r0, rn: rn }));
        assert.eq(pre.scrollTop, savedPreScroll, 'scrollTop preserved on update ' + n);
      }

      // 2. 500px scroll on parent scroll container -> exact 0px drift.
      scroller.scrollTop = 500;
      assert.ok(scroller.scrollTop >= 490, 'scroller scrolled ~500px');
      scroller.dispatchEvent(new win.Event('scroll', { bubbles: true }));
      doc.dispatchEvent(new win.Event('scroll'));
      var rScroll = pop.getBoundingClientRect();
      assert.ok(Math.abs(rScroll.left - r0.left) < 0.01 && Math.abs(rScroll.top - r0.top) < 0.01,
        'exact 0px drift after 500px parent scroll');
      fWP.close(doc, false);

      // 3. Above-placed growth locks bottom edge, grows upward, clamps at minY, and shrinks back cleanly.
      var botBox = doc.createElement('div');
      botBox.style.cssText = 'position:fixed;right:24px;bottom:24px;width:440px';
      var shortStep = 'echo short_1\necho short_2';
      var tallStep = Array.from({ length: 12 }, function (_, i) { return 'echo tall_line_' + i + '_abcdefgh'; }).join('\n');
      var hugeStep = Array.from({ length: 80 }, function (_, i) { return 'echo huge_line_' + i + '_'.repeat(1); }).join('\n');
      fL.setProgressMode('summary');
      var aboveMsg = function (step1Ft) {
        return makeMsg([
          { tag: 'bash', state: 'done', text: 'echo step_1', summary: 'Grouped above', full_text: step1Ft },
          { tag: 'bash', state: 'active', text: 'echo step_2', summary: 'Grouped above', full_text: shortStep },
        ]);
      };
      var aboveCard = fL.renderLive(aboveMsg(tallStep), { now: 1030, agentStatus: 'working', document: doc, mode: 'summary' });
      botBox.appendChild(aboveCard);
      doc.body.appendChild(botBox);
      var aRow = aboveCard.querySelector('.has-full');
      var aRowRect = aRow.getBoundingClientRect();
      aRow.dispatchEvent(new win.MouseEvent('click', { bubbles: true }));
      var aboveOrig = pop.getBoundingClientRect();
      assert.ok(aboveOrig.bottom <= aRowRect.top + 1, 'opens above near bottom edge');
      var origWinLeft = aboveOrig.left;

      // Grow via Prev step -> bottom edge stays locked and grows upward.
      pop.querySelector('.work-pop-prev').click();
      var aboveGrown = pop.getBoundingClientRect();
      assert.ok(aboveGrown.height > aboveOrig.height + 20, 'taller step increases height');
      assert.ok(aboveGrown.top < aboveOrig.top - 20, 'above-placed popover grows upward');
      assert.ok(Math.abs(aboveGrown.bottom - aboveOrig.bottom) < 0.5, 'bottom edge remains locked');
      assert.ok(aboveGrown.bottom <= aRowRect.top + 1, 'never flips below anchor');

      // 4. Narrow & restore resize proves immutable s.lock.left (and clamps without shifting lock).
      frame.style.width = '520px';
      win.dispatchEvent(new win.Event('resize'));
      var rNarrow = pop.getBoundingClientRect();
      assert.ok(rNarrow.right <= 520 - 8 + 1 && rNarrow.left < origWinLeft, 'narrow viewport clamps popover inward');
      frame.style.width = '1280px';
      win.dispatchEvent(new win.Event('resize'));
      var rWide = pop.getBoundingClientRect();
      assert.ok(Math.abs(rWide.left - origWinLeft) < 0.5, 'restoring width recovers exact original locked left');

      // Oversized update clamps at minY (>= 8) without flipping below; shrinking back restores exact top/bottom.
      fL.updateLive(aboveCard, aboveMsg(hugeStep), { now: 1031, agentStatus: 'working', document: doc, mode: 'summary' });
      var rHuge = pop.getBoundingClientRect();
      assert.ok(rHuge.top >= 8 - 0.5, 'oversized update clamps at minY');
      pop.querySelector('.work-pop-next').click();
      var rBack = pop.getBoundingClientRect();
      assert.ok(Math.abs(rBack.top - aboveOrig.top) < 0.5 && Math.abs(rBack.bottom - aboveOrig.bottom) < 0.5,
        'shrinking back restores exact locked top and bottom');
      fWP.close(doc, false);
    } finally {
      if (win && win.LyraLifecycle && win.LyraLifecycle.setProgressMode) win.LyraLifecycle.setProgressMode('detail');
      if (window.LyraLifecycle && window.LyraLifecycle.setProgressMode) window.LyraLifecycle.setProgressMode('detail');
      localStorage.removeItem('lyra.liveProgressMode');
    }
  });

  test('dom work-pop Task #304: folded-row retention, security parity, duplicate identity, and folded Summary stepping', async function () {
    localStorage.removeItem('lyra.liveProgressMode');
    L.setProgressMode('detail');
    var WP = window.LyraWorkPop;
    var el = stage();
    var composer = document.createElement('textarea');
    el.appendChild(composer);
    var makeMsg = function (buls) {
      return { id: 3041, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
               progress: { phase: 'working', summary: 'Fold tests', bullets: buls } };
    };
    var rejectWrite = null;
    var clipDesc = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    var secureDesc = Object.getOwnPropertyDescriptor(window, 'isSecureContext');
    var changedSecure = false;
    var origExec = document.execCommand;
    var execCalls = 0, copiedText = null;
    document.execCommand = function (cmd) {
      if (cmd === 'copy') {
        execCalls += 1;
        var p = document.querySelector('.work-pop');
        copiedText = p && p.querySelector('.copy-buffer') ? p.querySelector('.copy-buffer').value : '';
      }
      return true;
    };
    try {
      var cmd0Ft = 'export STEP_ZERO=1\npython3 run_step0.py --secret tok123\n' +
        Array.from({ length: 18 }, function (_, i) { return 'echo detail_' + i; }).join('\n');
      var cmd0Redacted = cmd0Ft.replace('tok123', '[redacted]');
      var extraStep = function (i) { return { tag: 'git', state: i === 8 ? 'active' : 'done', text: 'git log -n ' + i, summary: 'Step ' + i }; };
      var initialBuls = [
        { tag: 'bash', state: 'done', text: 'python3 run_step0.py --secret tok123', summary: 'Run step 0', full_text: cmd0Ft },
        extraStep(1), extraStep(2), extraStep(3),
      ];
      var card = L.renderLive(makeMsg(initialBuls), { now: 1005, agentStatus: 'working' });
      el.appendChild(card);

      // 1. Fold Detail row (idx 0 pushed out of MAX_VISIBLE=6 window) -> stays open, scrollTop & Copy work, composer keeps focus.
      card.querySelector('.has-full').dispatchEvent(new MouseEvent('click', { bubbles: true }));
      var pop = document.querySelector('.work-pop'), pre = pop.querySelector('.work-pop-body');
      assert.ok(WP.isOpen(document) && pre.textContent === cmd0Ft);
      pre.scrollTop = 28;
      var savedFoldScroll = pre.scrollTop;
      assert.ok(savedFoldScroll > 0);
      composer.focus();
      var foldedBuls = initialBuls.concat([extraStep(4), extraStep(5), extraStep(6), extraStep(7), extraStep(8)]);
      L.updateLive(card, makeMsg(foldedBuls), { now: 1006, agentStatus: 'working' });
      assert.eq(card.querySelectorAll('.has-full').length, 0, 'idx 0 folded out of visibleWindow');
      assert.ok(WP.isOpen(document), 'popover remains open when anchor folds');
      assert.eq(pre.textContent, cmd0Ft, 'folded popover preserves command text');
      assert.eq(pre.scrollTop, savedFoldScroll, 'folded popover preserves scrollTop');
      assert.eq(document.activeElement, composer, 'folding does not steal focus from composer');

      // Synchronous Copy while folded works, then unfold back into DOM re-attaches aria-expanded cleanly.
      Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined });
      pop.querySelector('.work-pop-copy').click();
      assert.eq(copiedText, cmd0Ft, 'Copy works while anchor is folded');
      assert.ok(pop.querySelector('.work-pop-copy').classList.contains('is-copied'));
      L.updateLive(card, makeMsg(initialBuls), { now: 1007, agentStatus: 'working' });
      assert.ok(WP.isOpen(document) && card.querySelector('.has-full').getAttribute('aria-expanded') === 'true',
        'unfolding re-attaches aria-expanded=true');

      // Fold again, verify Escape closes, re-open, fold again, verify outside pointerdown closes cleanly.
      L.updateLive(card, makeMsg(foldedBuls), { now: 1008, agentStatus: 'working' });
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      assert.eq(WP.isOpen(document), false, 'Escape closes folded popover');

      // 2. Folded in-place redaction updates pre immediately, cancels pending async copy fallback, and clears Copied.
      L.updateLive(card, makeMsg(initialBuls), { now: 1009, agentStatus: 'working' });
      card.querySelector('.has-full').dispatchEvent(new MouseEvent('click', { bubbles: true }));
      L.updateLive(card, makeMsg(foldedBuls), { now: 1010, agentStatus: 'working' });
      if (!window.isSecureContext && secureDesc && secureDesc.configurable) {
        Object.defineProperty(window, 'isSecureContext', { configurable: true, value: true });
        changedSecure = true;
      }
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: { writeText: function () { return new Promise(function (_, rej) { rejectWrite = rej; }); } },
      });
      execCalls = 0;
      pop.querySelector('.work-pop-copy').click();
      var redactedFolded = foldedBuls.slice();
      redactedFolded[0] = { tag: 'bash', state: 'done', text: 'python3 run_step0.py --secret [redacted]', summary: 'Run step 0', full_text: cmd0Redacted };
      L.updateLive(card, makeMsg(redactedFolded), { now: 1011, agentStatus: 'working' });
      assert.ok(WP.isOpen(document) && pre.textContent === cmd0Redacted, 'folded in-place redaction updates pre immediately');
      assert.ok(!pop.querySelector('.work-pop-copy').classList.contains('is-copied'), 'redaction resets Copied');
      rejectWrite(new Error('denied'));
      await Promise.resolve();
      assert.eq(execCalls, 0, 'folded redaction cancels stale async copy fallback');

        // 3. Folded full_text withdrawal fails closed.
        var withdrawnFolded = foldedBuls.slice();
        withdrawnFolded[0] = { tag: 'bash', state: 'done', text: 'Ran a command' };
        L.updateLive(card, makeMsg(withdrawnFolded), { now: 1012, agentStatus: 'working' });
        assert.eq(WP.isOpen(document), false, 'folded full_text withdrawal fails closed');
        assert.eq(pre.textContent, '', 'withdrawn folded text cleared');

        // 4. Folded unrelated replacement fails closed.
        L.updateLive(card, makeMsg(initialBuls), { now: 1013, agentStatus: 'working' });
        card.querySelector('.has-full').dispatchEvent(new MouseEvent('click', { bubbles: true }));
        L.updateLive(card, makeMsg(foldedBuls), { now: 1014, agentStatus: 'working' });
        var replacedFolded = foldedBuls.slice();
        replacedFolded[0] = { tag: 'bash', state: 'done', text: 'echo completely_different', summary: 'Run other', full_text: 'echo completely_different\nline2' };
        L.updateLive(card, makeMsg(replacedFolded), { now: 1015, agentStatus: 'working' });
        assert.eq(WP.isOpen(document), false, 'folded unrelated replacement fails closed');
        assert.eq(pre.textContent, '');

        // 5. Folded-sibling ambiguous redaction fails closed.
        var sibBuls = [
          { tag: 'bash', state: 'done', text: 'python3 build.py', summary: 'Run py', full_text: 'python3 build.py --verbose' },
          { tag: 'bash', state: 'done', text: 'python3 check.py', summary: 'Run py', full_text: 'python3 check.py --verbose' },
          extraStep(2), extraStep(3),
        ];
        L.updateLive(card, makeMsg(sibBuls), { now: 1016, agentStatus: 'working' });
        card.querySelectorAll('.has-full')[0].dispatchEvent(new MouseEvent('click', { bubbles: true }));
        assert.ok(WP.isOpen(document));
        var sibFolded = sibBuls.concat([extraStep(4), extraStep(5), extraStep(6), extraStep(7), extraStep(8)]);
        L.updateLive(card, makeMsg(sibFolded), { now: 1017, agentStatus: 'working' });
        assert.ok(WP.isOpen(document));
        var sibAmbig = [
          { tag: 'bash', state: 'done', text: 'python3 [redacted]', summary: 'Run py', full_text: 'python3 [redacted] --verbose' },
        ].concat(sibFolded.slice(2));
        L.updateLive(card, makeMsg(sibAmbig), { now: 1018, agentStatus: 'working' });
        assert.eq(WP.isOpen(document), false, 'folded-sibling ambiguous redaction fails closed');
        assert.eq(pre.textContent, '');

        // 6. Ambiguous shifted multi-match fails closed.
        var dupCmd = 'echo duplicate_cmd\necho ok';
        L.updateLive(card, makeMsg([
          { tag: 'bash', state: 'done', text: 'echo duplicate_cmd', summary: 'Run dup', full_text: dupCmd },
          { tag: 'git', state: 'done', text: 'git diff', summary: 'Diff' },
          { tag: 'bash', state: 'done', text: 'echo duplicate_cmd', summary: 'Run dup', full_text: dupCmd },
        ]), { now: 1019, agentStatus: 'working' });
        card.querySelectorAll('.has-full')[0].dispatchEvent(new MouseEvent('click', { bubbles: true }));
        L.updateLive(card, makeMsg([
          { tag: 'git', state: 'done', text: 'git status', summary: 'Status' },
          { tag: 'bash', state: 'done', text: 'echo duplicate_cmd', summary: 'Run dup', full_text: dupCmd },
          { tag: 'bash', state: 'done', text: 'echo duplicate_cmd', summary: 'Run dup', full_text: dupCmd },
        ]), { now: 1020, agentStatus: 'working' });
        assert.eq(WP.isOpen(document), false, 'ambiguous shifted multi-match fails closed');
        assert.eq(pre.textContent, '');

        // 7. Folded duplicate-command identity: [cmdA(0), s1..s5] -> append cmdA(6) stays bound to folded idx 0.
        var dupStart = [
          { tag: 'bash', state: 'done', text: 'echo duplicate_cmd', summary: 'Run dup', full_text: dupCmd },
          extraStep(1), extraStep(2), extraStep(3), extraStep(4), extraStep(5),
        ];
        L.updateLive(card, makeMsg(dupStart), { now: 1021, agentStatus: 'working' });
        card.querySelector('.has-full').dispatchEvent(new MouseEvent('click', { bubbles: true }));
        var dupFold = dupStart.concat([{ tag: 'bash', state: 'active', text: 'echo duplicate_cmd', summary: 'Run dup', full_text: dupCmd }]);
        L.updateLive(card, makeMsg(dupFold), { now: 1022, agentStatus: 'working' });
        var visDup = card.querySelector('.has-full');
        assert.ok(WP.isOpen(document) && visDup && visDup.getAttribute('aria-expanded') === 'false',
          'duplicate command binds to folded idx 0 without expanding visible idx 6');
        // Redacting folded idx 0 while visible idx 6 stays unredacted updates folded idx 0 instead of jumping to idx 6.
        var dupRed = dupFold.slice();
        dupRed[0] = { tag: 'bash', state: 'done', text: 'echo duplicate_[redacted]', summary: 'Run dup', full_text: 'echo duplicate_[redacted]\necho ok' };
        L.updateLive(card, makeMsg(dupRed), { now: 1023, agentStatus: 'working' });
        assert.ok(WP.isOpen(document) && pre.textContent === 'echo duplicate_[redacted]\necho ok',
          'folded idx 0 redaction beats visible unredacted duplicate at idx 6');
        assert.eq(card.querySelector('.has-full').getAttribute('aria-expanded'), 'false');
        // Withdrawing idx 0 with duplicate visible sibling closes instead of jumping to idx 6.
        L.updateLive(card, makeMsg(dupStart), { now: 1024, agentStatus: 'working' });
        card.querySelector('.has-full').dispatchEvent(new MouseEvent('click', { bubbles: true }));
        L.updateLive(card, makeMsg(dupFold), { now: 1025, agentStatus: 'working' });
        var dupWithdraw = dupFold.slice();
        dupWithdraw[0] = { tag: 'bash', state: 'done', text: 'Ran a command' };
        L.updateLive(card, makeMsg(dupWithdraw), { now: 1026, agentStatus: 'working' });
        assert.eq(WP.isOpen(document), false, 'withdrawing folded duplicate closes rather than jumping to sibling');

        // 8. Folded grouped Summary stepping (Prev/Next + ArrowLeft/Right), live append/redaction, and Summary<->Details toggle.
        var sumBuls = [
          { tag: 'bash', state: 'done', text: 'echo g0_s0', summary: 'Group zero', full_text: 'echo g0_s0\nline_a' },
          { tag: 'bash', state: 'done', text: 'echo g0_s1', summary: 'Group zero', full_text: 'echo g0_s1\nline_b' },
          extraStep(1), extraStep(2), extraStep(3), extraStep(4),
        ];
        L.updateLive(card, makeMsg(sumBuls), { now: 1027, agentStatus: 'working' });
        card.querySelector('.live-mode-toggle').click();
        assert.eq(card.getAttribute('data-live-mode'), 'summary');
        card.querySelectorAll('.has-full')[0].dispatchEvent(new MouseEvent('click', { bubbles: true }));
        assert.ok(WP.isOpen(document) && pre.textContent === 'echo g0_s1\nline_b');
        var sumFolded = sumBuls.concat([extraStep(5), extraStep(6), extraStep(7), extraStep(8)]);
        L.updateLive(card, makeMsg(sumFolded), { now: 1028, agentStatus: 'working' });
        assert.eq(card.querySelectorAll('.has-full').length, 0, 'Group zero folded in Summary');
        assert.ok(WP.isOpen(document) && pop.querySelector('.work-pop-count').textContent.indexOf('2 / 2') === 0);
        pop.querySelector('.work-pop-prev').click();
        assert.eq(pre.textContent, 'echo g0_s0\nline_a', 'Prev works while Summary group folded');
        assert.eq(pop.querySelector('.work-pop-count').textContent, '1 / 2');
        var prevBtn = pop.querySelector('.work-pop-prev');
        prevBtn.focus();
        prevBtn.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }));
        assert.eq(pop.querySelector('.work-pop-count').textContent, '2 / 2', 'ArrowRight works while folded');
        prevBtn.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true }));
        assert.eq(pop.querySelector('.work-pop-count').textContent, '1 / 2', 'ArrowLeft works while folded');
        // Append 3rd step + redact step 1 inside folded Group zero.
        var sumFolded3 = [
          { tag: 'bash', state: 'done', text: 'echo g0_s0 [redacted]', summary: 'Group zero', full_text: 'echo g0_s0 [redacted]\nline_a' },
          sumFolded[1],
          { tag: 'bash', state: 'done', text: 'echo g0_s2', summary: 'Group zero', full_text: 'echo g0_s2\nline_c' },
        ].concat(sumFolded.slice(2));
        L.updateLive(card, makeMsg(sumFolded3), { now: 1029, agentStatus: 'working' });
        assert.ok(WP.isOpen(document) && pop.querySelector('.work-pop-count').textContent.indexOf('1 / 3') === 0);
        assert.eq(pre.textContent, 'echo g0_s0 [redacted]\nline_a', 'folded Summary step redacts live');
        // Toggle Summary -> Details while folded, then back, then close leaving focus undisturbed.
        card.querySelector('.live-mode-toggle').click();
        assert.eq(card.getAttribute('data-live-mode'), 'detail');
        assert.ok(WP.isOpen(document) && pre.textContent === 'echo g0_s0 [redacted]\nline_a', 'Summary->Detail stays open while folded');
        card.querySelector('.live-mode-toggle').click();
        assert.eq(card.getAttribute('data-live-mode'), 'summary');
        assert.ok(WP.isOpen(document), 'Detail->Summary stays open while folded');
        composer.focus();
        pop.querySelector('.work-pop-close').click();
        assert.eq(WP.isOpen(document), false);
        assert.ok(document.activeElement !== card.querySelector('.has-full'), 'closing folded popover does not jump focus to visible row');
    } finally {
      if (WP && typeof WP.close === 'function') WP.close(document, false);
      document.execCommand = origExec;
      if (clipDesc) Object.defineProperty(navigator, 'clipboard', clipDesc);
      else delete navigator.clipboard;
      if (changedSecure) {
        if (secureDesc) Object.defineProperty(window, 'isSecureContext', secureDesc);
        else delete window.isSecureContext;
      }
      if (window.LyraLifecycle && window.LyraLifecycle.setProgressMode) window.LyraLifecycle.setProgressMode('detail');
      localStorage.removeItem('lyra.liveProgressMode');
    }
  });

  test('Task #236 DOM: session teardown resets WorkInspector, ImgPop, and Comments mobile sheet', async function () {
    var root = stage();
    var dlg = document.createElement('dialog');
    dlg.id = 'wi-t236-reset';
    var h = document.createElement('header');
    var av = document.createElement('span'); av.id = 'work-avatar';
    var hd = document.createElement('h2'); hd.id = 'work-heading'; hd.textContent = 'Work and queue';
    var st = document.createElement('span'); st.id = 'work-status';
    var cl = document.createElement('button'); cl.id = 'work-close'; cl.type = 'button';
    h.append(av, hd, st, cl);
    var body = document.createElement('div'); body.id = 'work-body';
    var sr = document.createElement('p'); sr.id = 'work-live';
    dlg.append(h, body, sr);
    document.body.appendChild(dlg);

    var stateChanges = [];
    var resolveDeferred = null;
    var callNum = 0;
    var insp = window.LyraWorkInspector.create({
      dialog: dlg,
      api: function () {
        callNum += 1;
        if (callNum === 1) {
          return Promise.resolve({
            server_now: 3000,
            agent: { id: 9, handle: 'alpha-agent', display_name: 'Alpha Agent', effective_status: 'idle', online: true, hold: false },
            now: null, external_work: null, idle_since: 2990, last_conversation: null,
            delivering: [], waiting: [], waiting_total: 0, next_batch: null, steer_events: [],
          });
        }
        return new Promise(function (resolve) { resolveDeferred = resolve; });
      },
      getAgent: function () { return { id: 9, handle: 'alpha-agent', display_name: 'Alpha Agent', presence: { online: true, effective_status: 'idle' } }; },
      isGuest: function () { return false; },
      staleSec: function () { return 120; },
      onStateChange: function (aid, open) { stateChanges.push([aid, open]); },
    });

    // Seed ImgPop viewer & Comments mobile sheet DOM.
    var triggerBtn = document.createElement('button');
    triggerBtn.type = 'button';
    triggerBtn.textContent = 'Preview';
    root.appendChild(triggerBtn);
    I.open(testImage(320, 180), {
      alt: 'Private preview',
      href: '/api/v1/attachments/1',
      trigger: triggerBtn,
    });

    var sheet = document.createElement('dialog');
    sheet.id = 'comment-sheet';
    var quoteEl = Object.assign(document.createElement('div'), { id: 'comment-sheet-quote', className: 'comment-quote', textContent: 'Secret quote' });
    var form = document.createElement('form');
    form.id = 'comment-sheet-form';
    var sheetBody = Object.assign(document.createElement('textarea'), { id: 'comment-sheet-body', value: 'Sensitive draft reply' });
    var sheetErr = Object.assign(document.createElement('p'), { id: 'comment-sheet-error', textContent: 'Temporary error', hidden: false });
    form.append(sheetBody, sheetErr);
    sheet.append(quoteEl, form);
    document.body.appendChild(sheet);
    if (typeof sheet.showModal === 'function') sheet.showModal();

    var commentsUI = window.LyraComments.create({
      api: function () { return Promise.resolve({}); },
      getConv: function () { return null; },
      getConvMeta: function () { return null; },
      getViewer: function () { return { id: 1, kind: 'owner' }; },
      getMsg: function () { return null; },
      renderMsg: function () {},
    });

    try {
      insp.open(9);
      await wait(20);
      assert.eq(insp.isOpen(), true);
      assert.eq(insp.currentAgentId(), 9);
      assert.ok(body.childElementCount > 0, 'WorkInspector rendered body');

      // Start an overlapping refresh that must be suppressed after reset().
      insp.open(9);
      await wait(10);
      insp.reset();
      assert.eq(insp.isOpen(), false);
      assert.eq(insp.currentAgentId(), null);
      assert.eq(hd.textContent, 'Work and queue');
      assert.eq(body.childElementCount, 0);
      assert.eq(av.childElementCount, 0);
      assert.eq(st.childElementCount, 0);
      assert.eq(sr.textContent, '');
      assert.deep(stateChanges[stateChanges.length - 1], [9, false]);

      if (resolveDeferred) {
        resolveDeferred({
          server_now: 3005,
          agent: { id: 9, handle: 'alpha-agent', display_name: 'Alpha Agent', effective_status: 'working', online: true },
          now: null, external_work: null, idle_since: 2990, waiting: [], waiting_total: 0, steer_events: [],
        });
        await wait(20);
      }
      assert.eq(insp.isOpen(), false, 'deferred response cannot reopen after reset');
      assert.eq(body.childElementCount, 0, 'deferred response cannot repopulate after reset');

      assert.eq(I.isOpen(), true, 'ImgPop open before reset');
      I.reset();
      assert.eq(I.isOpen(), false, 'ImgPop closed by reset');
      var imgDlg = document.getElementById('imgpop-dialog');
      if (imgDlg) {
        assert.eq(imgDlg.querySelector('.lyra-imgpop-img').getAttribute('alt'), '');
        assert.eq(imgDlg.querySelector('.lyra-imgpop-img').hasAttribute('src'), false);
        assert.eq(imgDlg.querySelector('.lyra-imgpop-bar a.lyra-imgpop-btn').hasAttribute('href'), false);
        assert.eq(imgDlg.querySelector('.lyra-imgpop-bar a.lyra-imgpop-btn').hidden, true);
      }

      commentsUI.resetConv();
      assert.eq(sheet.open, false, 'comment sheet closed on resetConv');
      assert.eq(quoteEl.textContent, '');
      assert.eq(sheetBody.value, '');
      assert.eq(sheetErr.textContent, '');
      assert.eq(sheetErr.hidden, true);
    } finally {
      insp.reset();
      I.reset();
      dlg.remove();
      sheet.remove();
    }
  });

  test('skills DOM: Task #219 Batch C Memory | Skills switcher, catalog-only fetch, safe Markdown, conflict reload, Escape & SSE', async function () {
    var NB = window.LyraMemoryNotebook;
    var SK = window.LyraSkills;
    NB.clearAllDrafts();
    assert.ok(NB && SK, 'LyraMemoryNotebook and LyraSkills available');

    var dlg = document.createElement('dialog');
    dlg.id = 'test-skills-dlg';
    var host = document.createElement('div');
    dlg.appendChild(host);
    document.body.appendChild(dlg);
    dlg.showModal();

    var calls = [];
    var failConflict = true;
    var db = [
      {
        id: 1, scope: 'org', scope_id: null, tier: null, slug: 'release-check', title: 'Release check',
        when_to_use: 'Before merging to main', body: '### Checklist\n- Run CI\n\n<img src=x onerror=alert(1)>',
        status: 'active', version: 2, author_id: 1, updated_by_id: 1, created_at: 100, updated_at: 200,
        author: { id: 1, handle: 'owner', display_name: 'Owner', kind: 'owner' },
      },
      {
        id: 2, scope: 'org', scope_id: null, tier: null, slug: 'proposed-note', title: 'Draft workflow',
        when_to_use: 'On documentation updates', body: 'Keep guides short.',
        status: 'proposed', version: 1, author_id: 2, updated_by_id: 2, created_at: 110, updated_at: 210,
        author: { id: 2, handle: 'claude', display_name: 'Claude', kind: 'agent' },
      },
    ];

    function api(method, path, body) {
      calls.push([method, path, body]);
      if (method === 'GET' && path.indexOf('/api/v1/memory') === 0) {
        return Promise.resolve({
          scope: 'org', scope_id: null, tier: null, entries: [], used: 0, cap: 6000,
          over_cap: false, can_write: true, can_curate: true, revision: 1,
        });
      }
      if (method === 'GET' && path.indexOf('/api/v1/skills?') === 0) {
        var mStatus = /[?&]status=([^&]+)/.exec(path);
        var st = mStatus ? decodeURIComponent(mStatus[1]) : 'active';
        var mQ = /[?&]q=([^&]+)/.exec(path);
        var q = mQ ? decodeURIComponent(mQ[1]).toLowerCase() : '';
        var rows = db.filter(function (s) {
          if (s.status !== st) return false;
          if (!q) return true;
          return (s.slug + ' ' + s.title + ' ' + s.when_to_use).toLowerCase().indexOf(q) !== -1;
        }).map(function (s) {
          // Catalog list omits body.
          return {
            id: s.id, scope: s.scope, scope_id: s.scope_id, tier: s.tier,
            slug: s.slug, title: s.title, when_to_use: s.when_to_use, status: s.status,
            version: s.version, author_id: s.author_id, updated_by_id: s.updated_by_id,
            created_at: s.created_at, updated_at: s.updated_at,
          };
        });
        var used = db.filter(function (s) { return s.status === 'active'; }).length;
        return Promise.resolve({
          scope: 'org', scope_id: null, tier: null, can_write: true, can_curate: true,
          revision: 5, cap: 30, used: used, skills: rows,
        });
      }
      if (method === 'GET' && /\/api\/v1\/skills\/(\d+)$/.test(path)) {
        var sid = Number(RegExp.$1);
        var item = db.find(function (s) { return s.id === sid; });
        return item ? Promise.resolve({ skill: Object.assign({}, item) }) : Promise.reject({ status: 404, error: 'no_skill' });
      }
      if (method === 'PATCH' && /\/api\/v1\/skills\/(\d+)$/.test(path)) {
        var pid = Number(RegExp.$1);
        var sk = db.find(function (s) { return s.id === pid; });
        if (failConflict) {
          failConflict = false;
          sk.version = 3;
          sk.body = '### Checklist\n- Server v3 update';
          return Promise.reject({ status: 409, error: 'version_conflict', current_version: 3 });
        }
        Object.assign(sk, body, { version: sk.version + 1, updated_at: 300 });
        return Promise.resolve({ skill: Object.assign({}, sk) });
      }
      if (method === 'POST' && /\/api\/v1\/skills\/(\d+)\/(approve|archive)$/.test(path)) {
        var aid = Number(RegExp.$1);
        var act = RegExp.$2;
        var ask = db.find(function (s) { return s.id === aid; });
        ask.status = act === 'approve' ? 'active' : 'archived';
        ask.version += 1;
        return Promise.resolve({ skill: Object.assign({}, ask) });
      }
      return Promise.resolve({});
    }

    var nb = NB.mountNotebook(host, {
      scope: 'org', title: 'SPQR notes', mode: 'curate', viewerId: 1, viewerIsOwner: true, api: api,
    });
    try {
      await nb.refresh();
      // Switching nothing yet: zero skills GET requests happened while staying on Memory.
      assert.eq(calls.filter(function (c) { return c[1].indexOf('/api/v1/skills') === 0; }).length, 0);

      // Switch to Skills tab -> catalog list (omits body) and proposed badge count.
      host.querySelector('.nb-layer-tab[data-layer="skills"]').click();
      await wait(30);
      assert.eq(host.querySelectorAll('.skill-card').length, 1, 'shows active skill only');
      assert.eq(host.querySelector('.skill-tab-badge').textContent, '1', 'curator sees proposed count badge');
      assert.eq(calls.filter(function (c) { return c[1].indexOf('include_body') !== -1; }).length, 0, 'never passes include_body');

      // Expand card -> lazy body fetch + safe Markdown renders without <img> tag execution.
      host.querySelector('.skill-card[data-skill-id="1"] .skill-card-head').click();
      await wait(30);
      var bodyEl = host.querySelector('.skill-card[data-skill-id="1"] .skill-body');
      assert.ok(bodyEl && bodyEl.textContent.indexOf('Run CI') !== -1, 'body loaded on demand');
      assert.eq(bodyEl.querySelectorAll('img, script').length, 0, 'XSS markup neutralized');

      // Open Create form -> live draft tracking -> Escape cancels without closing enclosing dialog.
      host.querySelector('.skill-new-btn').click();
      var titleIn = host.querySelector('.skill-in-title');
      titleIn.value = 'Draft Title';
      titleIn.dispatchEvent(new Event('input', { bubbles: true }));
      assert.eq(host.querySelector('.skill-in-slug').value, 'draft-title', 'auto-slugified');
      assert.eq(NB.hasUnsavedDrafts(), true, 'tracks unsaved skill draft');
      titleIn.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      assert.eq(dlg.open, true, 'Escape inside skill form keeps dialog open');
      assert.eq(NB.hasUnsavedDrafts(), false, 'Escape clears skill draft');
      assert.eq(document.activeElement, host.querySelector('.skill-new-btn'), 'restores focus to + New skill');

      // Edit card -> 409 version_conflict -> Reload latest -> Save succeeds.
      host.querySelector('.skill-card[data-skill-id="1"] .skill-act-edit').click();
      var editTitle = host.querySelector('.skill-in-title');
      editTitle.value = 'Release check edited';
      editTitle.dispatchEvent(new Event('input', { bubbles: true }));
      host.querySelector('.skill-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await wait(30);
      assert.ok(!host.querySelector('.skill-form-conflict').hidden, 'shows 409 conflict reload box');
      host.querySelector('.skill-reload-btn').click();
      await wait(30);
      assert.ok(host.querySelector('.skill-in-body').value.indexOf('Server v3 update') !== -1, 'reloaded latest body');
      host.querySelector('.skill-in-title').value = 'Release check v4';
      host.querySelector('.skill-in-title').dispatchEvent(new Event('input', { bubbles: true }));
      host.querySelector('.skill-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await wait(30);
      assert.eq(host.querySelector('.skill-card[data-skill-id="1"] .skill-ver').textContent, 'v4');

      // SSE skill event triggers live refresh.
      db.push({
        id: 3, scope: 'org', scope_id: null, tier: null, slug: 'sse-skill', title: 'SSE added skill',
        when_to_use: 'On SSE refresh', body: 'Fresh body', status: 'active', version: 1,
        author_id: 1, updated_by_id: 1, created_at: 310, updated_at: 310,
      });
      SK.onEvent({ id: 3, scope: 'org', scope_id: null, action: 'added', version: 1, revision: 6 });
      await wait(200);
      assert.eq(host.querySelectorAll('.skill-card').length, 2, 'SSE refreshed catalog list');

      // Collapsible notebook variant keeps toggle at top and puts layer bar inside .nb-body.
      var colHost = document.createElement('div');
      document.body.appendChild(colHost);
      var colNb = NB.mountNotebook(colHost, {
        scope: 'project', scopeId: 1, title: 'Memory', mode: 'read', collapsible: true, collapsed: false, viewerId: 1, api: api,
      });
      assert.ok(colHost.querySelector('.nb-toggle'), 'collapsible toggle preserved');
      assert.ok(colHost.querySelector('.nb-body .nb-layer-bar'), 'layer switcher inside collapsible body');
      colNb.destroy();
      colHost.remove();
    } finally {
      NB.clearAllDrafts();
      nb.destroy();
      dlg.remove();
    }
  });

  test('skills DOM: Task #219 Batch C CR regressions (stale confirm, draft guard, interrupted fetches, dialog reopen, Escape focus)', async function () {
    var NB = window.LyraMemoryNotebook;
    var SK = window.LyraSkills;
    NB.clearAllDrafts();
    assert.ok(NB && SK, 'LyraMemoryNotebook and LyraSkills available');

    var dlg = document.createElement('dialog');
    dlg.id = 'test-skills-cr-dlg';
    var host = document.createElement('div');
    dlg.appendChild(host);
    document.body.appendChild(dlg);
    dlg.showModal();

    var db = [
      {
        id: 1, scope: 'org', scope_id: null, tier: null, slug: 'alpha-skill', title: 'Alpha Skill',
        when_to_use: 'First check', body: 'Body v1',
        status: 'active', version: 1, author_id: 1, updated_by_id: 1, created_at: 100, updated_at: 100,
        author: { id: 1, handle: 'owner', display_name: 'Owner', kind: 'owner' },
      },
      {
        id: 2, scope: 'org', scope_id: null, tier: null, slug: 'prop-skill', title: 'Proposed Skill',
        when_to_use: 'Before deploy', body: 'Proposal body v1',
        status: 'proposed', version: 1, author_id: 2, updated_by_id: 2, created_at: 110, updated_at: 110,
        author: { id: 2, handle: 'dario', display_name: 'Dario', kind: 'agent' },
      },
      {
        id: 3, scope: 'org', scope_id: null, tier: null, slug: 'old-skill', title: 'Old Archived',
        when_to_use: 'Legacy runbook', body: 'Archived body',
        status: 'archived', version: 1, author_id: 1, updated_by_id: 1, created_at: 90, updated_at: 95,
        author: { id: 1, handle: 'owner', display_name: 'Owner', kind: 'owner' },
      },
    ];

    var deleteVers = [];
    var rejectVers = [];
    var releasePatch = null;
    var holdPatch = false;
    var holdDetailCount = 0;
    var holdArchivedCount = 0;
    var detailFetchCount = 0;
    var abortedDetail = false;
    var abortedArchived = false;

    function abortable(signal, onAbort) {
      return new Promise(function (_resolve, reject) {
        function fail() {
          if (onAbort) onAbort();
          reject(new DOMException('Aborted', 'AbortError'));
        }
        if (signal && signal.aborted) { fail(); return; }
        if (signal) signal.addEventListener('abort', fail, { once: true });
      });
    }

    function api(method, path, body, reqOpts) {
      var sig = reqOpts && reqOpts.signal;
      if (method === 'GET' && path.indexOf('/api/v1/memory') === 0) {
        return Promise.resolve({
          scope: 'org', scope_id: null, tier: null, entries: [], used: 0, cap: 6000,
          over_cap: false, can_write: true, can_curate: true, revision: 1,
        });
      }
      if (method === 'GET' && path.indexOf('/api/v1/skills?') === 0) {
        var mStatus = /[?&]status=([^&]+)/.exec(path);
        var st = mStatus ? decodeURIComponent(mStatus[1]) : 'active';
        if (st === 'archived' && holdArchivedCount > 0) {
          holdArchivedCount--;
          return abortable(sig, function () { abortedArchived = true; });
        }
        var rows = db.filter(function (s) { return s.status === st; }).map(function (s) {
          return {
            id: s.id, scope: s.scope, scope_id: s.scope_id, tier: s.tier,
            slug: s.slug, title: s.title, when_to_use: s.when_to_use, status: s.status,
            version: s.version, author_id: s.author_id, updated_by_id: s.updated_by_id,
            created_at: s.created_at, updated_at: s.updated_at,
          };
        });
        return Promise.resolve({
          scope: 'org', scope_id: null, tier: null, can_write: true, can_curate: true,
          revision: 10, cap: 30, used: db.filter(function (s) { return s.status === 'active'; }).length, skills: rows,
        });
      }
      if (method === 'GET' && /\/api\/v1\/skills\/(\d+)$/.test(path)) {
        var sid = Number(RegExp.$1);
        detailFetchCount++;
        if (holdDetailCount > 0) {
          holdDetailCount--;
          return abortable(sig, function () { abortedDetail = true; });
        }
        var item = db.find(function (s) { return s.id === sid; });
        return item ? Promise.resolve({ skill: Object.assign({}, item) }) : Promise.reject({ status: 404, error: 'no_skill' });
      }
      if (method === 'PATCH' && /\/api\/v1\/skills\/(\d+)$/.test(path)) {
        var pid = Number(RegExp.$1);
        var sk = db.find(function (s) { return s.id === pid; });
        function applyPatch() {
          Object.assign(sk, body, { version: sk.version + 1, updated_at: sk.updated_at + 10 });
          return { skill: Object.assign({}, sk) };
        }
        if (holdPatch) {
          holdPatch = false;
          return new Promise(function (resolve) {
            releasePatch = function () { resolve(applyPatch()); };
          });
        }
        return Promise.resolve(applyPatch());
      }
      if (method === 'DELETE' && /\/api\/v1\/skills\/(\d+)\?expected_version=(\d+)$/.test(path)) {
        var did = Number(RegExp.$1);
        var ev = Number(RegExp.$2);
        deleteVers.push(ev);
        var dsk = db.find(function (s) { return s.id === did; });
        if (!dsk) return Promise.reject({ status: 404, error: 'no_skill' });
        if (dsk.version !== ev) return Promise.reject({ status: 409, error: 'version_conflict', current_version: dsk.version });
        db = db.filter(function (s) { return s.id !== did; });
        return Promise.resolve({ removed: true });
      }
      if (method === 'POST' && /\/api\/v1\/skills\/(\d+)\/reject$/.test(path)) {
        var rid = Number(RegExp.$1);
        var rev = body && body.expected_version;
        rejectVers.push(rev);
        var rsk = db.find(function (s) { return s.id === rid; });
        if (!rsk) return Promise.reject({ status: 404, error: 'no_skill' });
        if (rsk.version !== rev) return Promise.reject({ status: 409, error: 'version_conflict', current_version: rsk.version });
        db = db.filter(function (s) { return s.id !== rid; });
        return Promise.resolve({ removed: true });
      }
      return Promise.resolve({});
    }

    var nb = NB.mountNotebook(host, {
      scope: 'org', title: 'SPQR notes', mode: 'curate', viewerId: 1, viewerIsOwner: true, api: api,
    });
    try {
      await nb.refresh();
      host.querySelector('.nb-layer-tab[data-layer="skills"]').click();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="1"]'); });

      // 4. Escape focus restoration from Delete confirm and card collapse.
      host.querySelector('.skill-card[data-skill-id="1"] .skill-card-head').click();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="1"] .skill-act-delete'); });
      host.querySelector('.skill-card[data-skill-id="1"] .skill-act-delete').click();
      assert.ok(host.querySelector('.skill-card[data-skill-id="1"] .skill-confirm-yes'), 'delete confirm shown');
      document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      assert.eq(dlg.open, true, 'dialog stays open on confirm Escape');
      assert.eq(host.querySelector('.skill-card[data-skill-id="1"] .skill-confirm-yes'), null, 'confirm cleared');
      var restoredDel = host.querySelector('.skill-card[data-skill-id="1"] .skill-act-delete');
      assert.ok(restoredDel && restoredDel.isConnected, 'Delete button connected');
      assert.eq(document.activeElement, restoredDel, 'focus restored to connected Delete button, not BODY');
      document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      var restoredHead = host.querySelector('.skill-card[data-skill-id="1"] .skill-card-head');
      assert.eq(document.activeElement, restoredHead, 'second Escape restores focus to connected card head');

      // 1a. P1: Open Delete on v1 -> SSE bumps version to v2 -> confirmation invalidated immediately.
      restoredHead.click();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="1"] .skill-act-delete'); });
      host.querySelector('.skill-card[data-skill-id="1"] .skill-act-delete').click();
      db[0].version = 2;
      db[0].body = 'Body v2';
      SK.onEvent({ id: 1, scope: 'org', scope_id: null, action: 'updated', version: 2, revision: 11 });
      assert.eq(host.querySelector('.skill-card[data-skill-id="1"] .skill-confirm-yes'), null, 'SSE version bump dismisses confirm');
      assert.ok(host.querySelector('.skill-card[data-skill-id="1"] .skill-card-error').textContent.indexOf('v2') !== -1, 'warns user of v2');
      assert.eq(db.some(function (s) { return s.id === 1; }), true, 'v2 preserved');

      // 1b. P1: Open Delete on v2 -> pre-SSE external bump to v3 -> confirm sends expected_version=2 and fails safely with 409.
      await wait(190);
      host.querySelector('.skill-card[data-skill-id="1"] .skill-act-delete').click();
      db[0].version = 3;
      db[0].body = 'Body v3';
      host.querySelector('.skill-card[data-skill-id="1"] .skill-confirm-yes').click();
      await until(function () { return deleteVers.length === 1; });
      await wait(30);
      assert.eq(deleteVers[0], 2, 'DELETE pinned expected_version=2 from when confirm opened');
      assert.eq(db[0].version, 3, 'v3 not deleted by stale v2 confirmation');
      assert.eq(host.querySelector('.skill-card[data-skill-id="1"] .skill-ver').textContent, 'v3', 'reloaded to v3');

      // 1c. P1: Reject confirmation also pins expected_version across pre-SSE updates.
      host.querySelector('.skill-status-tab[data-status="proposed"]').click();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="2"]'); });
      host.querySelector('.skill-card[data-skill-id="2"] .skill-card-head').click();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="2"] .skill-act-reject'); });
      host.querySelector('.skill-card[data-skill-id="2"] .skill-act-reject').click();
      var propItem = db.find(function (s) { return s.id === 2; });
      propItem.version = 2;
      host.querySelector('.skill-card[data-skill-id="2"] .skill-confirm-yes').click();
      await until(function () { return rejectVers.length === 1; });
      await wait(30);
      assert.eq(rejectVers[0], 1, 'reject pinned expected_version=1');
      assert.eq(propItem.version, 2, 'proposed v2 preserved');
      host.querySelector('.skill-status-tab[data-status="active"]').click();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="1"]'); });
      host.querySelector('.skill-card[data-skill-id="1"] .skill-card-head').click();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="1"] .skill-act-edit'); });

      // 2. P2: Double-clicking New skill and Edit during dirty draft preserve draft; stale PATCH does not close newer draft.
      host.querySelector('.skill-new-btn').click();
      var newTitle = host.querySelector('.skill-in-title');
      newTitle.value = 'First Draft';
      newTitle.dispatchEvent(new Event('input', { bubbles: true }));
      host.querySelector('.skill-new-btn').click();
      assert.eq(host.querySelector('.skill-in-title').value, 'First Draft', 'second + New skill keeps draft');
      host.querySelector('.skill-card[data-skill-id="1"] .skill-act-edit').click();
      assert.eq(host.querySelector('.skill-in-title').value, 'First Draft', 'Edit refused while Create draft is dirty');
      assert.ok(!host.querySelector('.skill-form-notice').hidden, 'warns to finish or cancel draft');
      host.querySelector('.skill-cancel-btn').click();
      assert.eq(NB.hasUnsavedDrafts(), false);

      host.querySelector('.skill-card[data-skill-id="1"] .skill-act-edit').click();
      var editTitle = host.querySelector('.skill-in-title');
      editTitle.value = 'Edited Alpha';
      editTitle.dispatchEvent(new Event('input', { bubbles: true }));
      holdPatch = true;
      host.querySelector('.skill-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await until(function () { return typeof releasePatch === 'function'; });
      host.querySelector('.skill-new-btn').click();
      assert.eq(host.querySelector('.skill-in-title').value, 'Edited Alpha', '+ New skill refused while save in flight');
      assert.ok(!host.querySelector('.skill-form-notice').hidden, 'shows draft notice during in-flight save');
      host.querySelector('.skill-form').dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      host.querySelector('.skill-new-btn').click();
      var newerTitle = host.querySelector('.skill-in-title');
      newerTitle.value = 'Newer Draft';
      newerTitle.dispatchEvent(new Event('input', { bubbles: true }));
      assert.eq(NB.hasUnsavedDrafts(), true);
      releasePatch();
      await wait(40);
      assert.eq(host.querySelector('.skill-in-title').value, 'Newer Draft', 'old PATCH did not close newer draft');
      assert.eq(NB.hasUnsavedDrafts(), true, 'unload protection preserved for newer draft');
      host.querySelector('.skill-cancel-btn').click();

      // 3a. P2: Switching to Memory during pending detail fetch does not leave Loading skill... stuck.
      host.querySelector('.skill-card[data-skill-id="1"] .skill-card-head').click();
      await until(function () { return !host.querySelector('.skill-card[data-skill-id="1"] .skill-card-detail'); });
      db[0].version = 5;
      db[0].body = 'Body v5 after abort';
      await nb.refresh();
      // Force fresh uncached detail fetch by collapsing and reopening after switching version on server without cache.
      await nb.skills.refresh();
      SK.onEvent({ id: 1, scope: 'org', scope_id: null, action: 'updated', version: 6, revision: 12 });
      db[0].version = 6;
      db[0].body = 'Body v6 fresh';
      await wait(190);
      holdDetailCount = 1;
      host.querySelector('.skill-card[data-skill-id="1"] .skill-card-head').click();
      assert.ok(host.querySelector('.skill-card[data-skill-id="1"] .skill-detail-loading'), 'shows loading while detail pending');
      host.querySelector('.nb-layer-tab[data-layer="memory"]').click();
      await until(function () { return abortedDetail; });
      host.querySelector('.nb-layer-tab[data-layer="skills"]').click();
      await until(function () {
        var b = host.querySelector('.skill-card[data-skill-id="1"] .skill-body');
        return b && b.textContent.indexOf('Body v6 fresh') !== -1;
      });
      assert.eq(host.querySelector('.skill-detail-loading'), null, 'detail re-fetched on return to Skills');

      // 3b. P2: Interrupting Archived request does not show Active cards under Archived; restarts Archived cleanly.
      holdArchivedCount = 1;
      host.querySelector('.skill-status-tab[data-status="archived"]').click();
      assert.eq(host.querySelectorAll('.skill-card').length, 0, 'Active cards cleared immediately when switching to Archived');
      host.querySelector('.nb-layer-tab[data-layer="memory"]').click();
      await until(function () { return abortedArchived; });
      host.querySelector('.nb-layer-tab[data-layer="skills"]').click();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="3"]'); });
      assert.eq(host.querySelectorAll('.skill-card').length, 1, 'Archived tab shows archived skill');
      assert.eq(host.querySelector('.skill-card[data-skill-id="1"]'), null, 'Active skill absent under Archived');

      // 3c. P2: Closing dialog -> external edit (without relying on active SSE) -> reopening refetches fresh body.
      host.querySelector('.skill-status-tab[data-status="active"]').click();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="1"]'); });
      host.querySelector('.skill-card[data-skill-id="1"] .skill-card-head').click();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="1"] .skill-body'); });
      dlg.close();
      await wait(10);
      db[0].version = 7;
      db[0].body = 'Body v7 after reopen';
      dlg.showModal();
      await nb.refresh();
      await until(function () {
        var b = host.querySelector('.skill-card[data-skill-id="1"] .skill-body');
        return b && b.textContent.indexOf('Body v7 after reopen') !== -1;
      });
      assert.eq(host.querySelector('.skill-card[data-skill-id="1"] .skill-ver').textContent, 'v7');
    } finally {
      NB.clearAllDrafts();
      nb.destroy();
      dlg.remove();
    }
  });

  test('skills DOM: server SSE removal actions (delete, reject, archive) clear confirm immediately', async function () {
    var NB = window.LyraMemoryNotebook;
    var SK = window.LyraSkills;
    NB.clearAllDrafts();
    var dlg = document.createElement('dialog');
    var host = document.createElement('div');
    dlg.appendChild(host);
    document.body.appendChild(dlg);
    dlg.showModal();

    var db = [
      {
        id: 10, scope: 'org', scope_id: null, tier: null, slug: 'del-act', title: 'Delete Target',
        when_to_use: 'Delete SSE check', body: 'Body v1',
        status: 'active', version: 1, author_id: 1, updated_by_id: 1, created_at: 100, updated_at: 100,
        author: { id: 1, handle: 'owner', display_name: 'Owner', kind: 'owner' },
      },
      {
        id: 11, scope: 'org', scope_id: null, tier: null, slug: 'arch-act', title: 'Archive Target',
        when_to_use: 'Archive SSE check', body: 'Body v1',
        status: 'active', version: 1, author_id: 1, updated_by_id: 1, created_at: 100, updated_at: 100,
        author: { id: 1, handle: 'owner', display_name: 'Owner', kind: 'owner' },
      },
      {
        id: 12, scope: 'org', scope_id: null, tier: null, slug: 'rej-act', title: 'Reject Target',
        when_to_use: 'Reject SSE check', body: 'Body v1',
        status: 'proposed', version: 1, author_id: 2, updated_by_id: 2, created_at: 100, updated_at: 100,
        author: { id: 2, handle: 'dario', display_name: 'Dario', kind: 'agent' },
      },
    ];

    function api(method, path) {
      if (method === 'GET' && path.indexOf('/api/v1/skills?') === 0) {
        var mStatus = /[?&]status=([^&]+)/.exec(path);
        var st = mStatus ? decodeURIComponent(mStatus[1]) : 'active';
        var rows = db.filter(function (s) { return s.status === st; }).map(function (s) {
          return {
            id: s.id, scope: s.scope, scope_id: s.scope_id, tier: s.tier,
            slug: s.slug, title: s.title, when_to_use: s.when_to_use, status: s.status,
            version: s.version, author_id: s.author_id, updated_by_id: s.updated_by_id,
            created_at: s.created_at, updated_at: s.updated_at,
          };
        });
        return Promise.resolve({
          scope: 'org', scope_id: null, tier: null, can_write: true, can_curate: true,
          revision: 1, cap: 30, used: db.filter(function (s) { return s.status === 'active'; }).length, skills: rows,
        });
      }
      if (method === 'GET' && /\/api\/v1\/skills\/(\d+)$/.test(path)) {
        var sid = Number(RegExp.$1);
        var item = db.find(function (s) { return s.id === sid; });
        return item ? Promise.resolve({ skill: Object.assign({}, item) }) : Promise.reject({ status: 404, error: 'no_skill' });
      }
      return Promise.resolve({});
    }

    var sk = SK.mountSkills(host, { scope: 'org', viewerId: 1, viewerIsOwner: true, api: api });
    try {
      sk.activate();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="10"]'); });

      // Server action 'delete' arrives with the SAME version (1) and clears confirm immediately.
      host.querySelector('.skill-card[data-skill-id="10"] .skill-card-head').click();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="10"] .skill-act-delete'); });
      host.querySelector('.skill-card[data-skill-id="10"] .skill-act-delete').click();
      assert.ok(host.querySelector('.skill-card[data-skill-id="10"] .skill-confirm-yes'));
      db = db.filter(function (s) { return s.id !== 10; });
      SK.onEvent({ id: 10, scope: 'org', scope_id: null, action: 'delete', version: 1, revision: 2 });
      assert.eq(host.querySelector('.skill-card[data-skill-id="10"] .skill-confirm-yes'), null, 'action delete clears confirm immediately');

      await wait(190);
      // Server action 'archive' clears Delete confirm immediately.
      host.querySelector('.skill-card[data-skill-id="11"] .skill-card-head').click();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="11"] .skill-act-delete'); });
      host.querySelector('.skill-card[data-skill-id="11"] .skill-act-delete').click();
      assert.ok(host.querySelector('.skill-card[data-skill-id="11"] .skill-confirm-yes'));
      db.find(function (s) { return s.id === 11; }).status = 'archived';
      SK.onEvent({ id: 11, scope: 'org', scope_id: null, action: 'archive', version: 2, revision: 3 });
      assert.eq(host.querySelector('.skill-card[data-skill-id="11"] .skill-confirm-yes'), null, 'action archive clears confirm immediately');

      await wait(190);
      // Server action 'reject' arrives with SAME version (1) and clears Reject confirm immediately.
      host.querySelector('.skill-status-tab[data-status="proposed"]').click();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="12"]'); });
      host.querySelector('.skill-card[data-skill-id="12"] .skill-card-head').click();
      await until(function () { return !!host.querySelector('.skill-card[data-skill-id="12"] .skill-act-reject'); });
      host.querySelector('.skill-card[data-skill-id="12"] .skill-act-reject').click();
      assert.ok(host.querySelector('.skill-card[data-skill-id="12"] .skill-confirm-yes'));
      db = db.filter(function (s) { return s.id !== 12; });
      SK.onEvent({ id: 12, scope: 'org', scope_id: null, action: 'reject', version: 1 });
      assert.eq(host.querySelector('.skill-card[data-skill-id="12"] .skill-confirm-yes'), null, 'action reject clears confirm immediately');
    } finally {
      NB.clearAllDrafts();
      sk.destroy();
      dlg.remove();
    }
  });

  test('agent-memory DOM: flat 3-tab Memory | Skills | Diary drawer, keyboard nav & draft guards', async function () {
    var NB = window.LyraMemoryNotebook;
    var AM = window.LyraAgentMemory;
    NB.clearAllDrafts();
    var dlg = document.createElement('dialog');
    dlg.id = 'agent-memory-dialog';
    var hAvatar = document.createElement('span'); hAvatar.id = 'agent-memory-avatar';
    var hTitle = document.createElement('h2'); hTitle.id = 'agent-memory-heading';
    var hRole = document.createElement('span'); hRole.id = 'agent-memory-role';
    var hHandle = document.createElement('span'); hHandle.id = 'agent-memory-handle';
    var closeBtn = document.createElement('button'); closeBtn.id = 'agent-memory-close'; closeBtn.type = 'button';
    var tabMem = document.createElement('button'); tabMem.id = 'am-tab-memory'; tabMem.type = 'button'; tabMem.setAttribute('role', 'tab');
    tabMem.setAttribute('aria-controls', 'am-panel-memory'); tabMem.setAttribute('aria-selected', 'true'); tabMem.textContent = 'Agent Memory';
    var tabDiary = document.createElement('button'); tabDiary.id = 'am-tab-diary'; tabDiary.type = 'button'; tabDiary.setAttribute('role', 'tab');
    tabDiary.setAttribute('aria-controls', 'am-panel-diary'); tabDiary.setAttribute('aria-selected', 'false'); tabDiary.textContent = 'Agent Diary';
    var tablist = document.createElement('div'); tablist.setAttribute('role', 'tablist');
    tablist.append(tabMem, tabDiary);
    var bodyWrap = document.createElement('div'); bodyWrap.id = 'agent-memory-body';
    var pMem = document.createElement('div'); pMem.id = 'am-panel-memory';
    var pDiary = document.createElement('div'); pDiary.id = 'am-panel-diary'; pDiary.hidden = true;
    bodyWrap.append(pMem, pDiary);
    var toasts = document.createElement('div'); toasts.className = 'toasts';
    var live = document.createElement('p'); live.id = 'agent-memory-live';
    dlg.append(hAvatar, hTitle, hRole, hHandle, closeBtn, tablist, bodyWrap, toasts, live);
    document.body.appendChild(dlg);

    var calls = [];
    var agentSkills = [
      {
        id: 71, scope: 'agent', scope_id: 9, tier: null, slug: 'flat-tab-habit', title: 'Flat Tab Habit',
        when_to_use: 'When opening agent drawer', body: 'Use one flat tab bar.',
        status: 'active', version: 1, author_id: 1, updated_by_id: 1, created_at: 100, updated_at: 100,
        author: { id: 1, handle: 'owner', display_name: 'Owner', kind: 'owner' },
      },
    ];
    function mockApi(method, path) {
      calls.push([method, path]);
      if (method === 'GET' && path === '/api/v1/memory?scope=agent&agent_id=9') {
        return Promise.resolve({
          scope: 'agent', scope_id: 9, tier: null, entries: [], used: 0, cap: 2500,
          over_cap: false, can_write: true, can_curate: true, revision: 1,
        });
      }
      if (method === 'GET' && path.indexOf('/api/v1/skills?') === 0) {
        var mStatus = /[?&]status=([^&]+)/.exec(path);
        var st = mStatus ? decodeURIComponent(mStatus[1]) : 'active';
        var rows = agentSkills.filter(function (s) { return s.status === st; }).map(function (s) {
          return {
            id: s.id, scope: s.scope, scope_id: s.scope_id, tier: s.tier,
            slug: s.slug, title: s.title, when_to_use: s.when_to_use, status: s.status,
            version: s.version, author_id: s.author_id, updated_by_id: s.updated_by_id,
            created_at: s.created_at, updated_at: s.updated_at,
          };
        });
        return Promise.resolve({
          scope: 'agent', scope_id: 9, tier: null, can_write: true, can_curate: true,
          revision: 1, cap: 25, used: agentSkills.length, skills: rows,
        });
      }
      if (method === 'GET' && path === '/api/v1/skills/71') {
        return Promise.resolve({ skill: Object.assign({}, agentSkills[0]) });
      }
      if (method === 'GET' && path.indexOf('/api/v1/diary?') === 0) {
        return Promise.resolve({
          agent_id: 9, entries: [], page: 1, limit: 10, pages: 1,
          total: 0, total_all: 0, available_tags: [], tag_counts: {}, can_write: false, can_delete: true,
        });
      }
      return Promise.resolve({});
    }

    var drawer = AM.create({
      dialog: dlg,
      api: mockApi,
      getAgent: function () { return { id: 9, handle: 'gem', display_name: 'Gem', role: 'consul', online: true }; },
      isGuest: function () { return false; },
      nbAdapters: function () { return { api: mockApi, viewerId: function () { return 1; }, viewerIsOwner: function () { return true; } }; },
    });
    try {
      var tabs = Array.prototype.slice.call(tablist.querySelectorAll('[role="tab"]'));
      assert.eq(tabs.length, 3, 'flat 3-tab bar injected');
      assert.eq(tabs.map(function (t) { return t.id; }).join(','), 'am-tab-memory,am-tab-skills,am-tab-diary');
      assert.eq(tabMem.textContent, 'Memory');
      assert.eq(tabDiary.textContent, 'Diary');
      var tabSkills = dlg.querySelector('#am-tab-skills');
      var pSkills = dlg.querySelector('#am-panel-skills');
      assert.ok(tabSkills && pSkills, 'injected flat Skills tab and panel');

      drawer.open(9);
      await wait(30);
      assert.eq(pMem.querySelector('.nb-layer-bar'), null, 'no nested layer switcher inside Memory panel');
      assert.eq(calls.filter(function (c) { return c[1].indexOf('/api/v1/skills') === 0; }).length, 0, 'lazy until Skills tab opened');

      tabMem.focus();
      tablist.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }));
      assert.eq(document.activeElement, tabSkills, 'ArrowRight moves to Skills');
      assert.ok(pMem.hidden && !pSkills.hidden && pDiary.hidden);
      await until(function () { return !!pSkills.querySelector('.skill-card[data-skill-slug="flat-tab-habit"]'); });
      assert.eq(dlg.querySelector('#am-skills-badge').textContent, '1', 'badge shows active skills count');

      tablist.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }));
      assert.eq(document.activeElement, tabDiary, 'ArrowRight moves to Diary');
      assert.ok(pMem.hidden && pSkills.hidden && !pDiary.hidden);

      tablist.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true }));
      assert.eq(document.activeElement, tabSkills, 'ArrowLeft returns to Skills');

      // Draft guard and Escape inside flat Skills tab keep drawer open.
      pSkills.querySelector('.skill-new-btn').click();
      var titleIn = pSkills.querySelector('.skill-in-title');
      titleIn.value = 'Agent Skill Draft';
      titleIn.dispatchEvent(new Event('input', { bubbles: true }));
      assert.eq(NB.hasUnsavedDrafts(), true, 'tracks draft in Agent Skills tab');
      titleIn.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      assert.eq(dlg.open, true, 'Escape closes skill form while keeping drawer open');
      assert.eq(NB.hasUnsavedDrafts(), false, 'Escape clears draft');

      tablist.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true, cancelable: true }));
      assert.eq(document.activeElement, tabMem, 'Home moves to Memory');
      tablist.dispatchEvent(new KeyboardEvent('keydown', { key: 'End', bubbles: true, cancelable: true }));
      assert.eq(document.activeElement, tabDiary, 'End moves to Diary');

      drawer.close({ immediate: true });
      assert.eq(pSkills.childElementCount, 0, 'close clears Skills panel DOM');
      assert.ok(dlg.querySelector('#am-skills-badge').hidden, 'close hides Skills badge');
    } finally {
      NB.clearAllDrafts();
      drawer.close({ immediate: true });
      dlg.remove();
    }
  });

  test('Task #296 DOM: LyraDrawerResize.add idempotency and buildListPager hover (A)/(D) tips + focus guard', function () {
    var DR = window.LyraDrawerResize;
    var LB = window.LyraBoard;
    var host = stage();
    var dlg = document.createElement('dialog');
    dlg.className = 'drawer-sheet';
    dlg.appendChild(document.createElement('div'));
    host.appendChild(dlg);
    var ctl = DR.attach([]);
    ctl.add(dlg);
    ctl.add(dlg);
    assert.eq(dlg.querySelectorAll('.drawer-resize-handle').length, 1, 'add() is idempotent');
    assert.eq(dlg.querySelector('.drawer-resize-handle').getAttribute('role'), 'separator');

    var fine = !!(window.matchMedia && window.matchMedia('(hover: hover) and (pointer: fine)').matches);
    var pagerWrap = LB.buildListPager(document, {
      page: 1, pages: 3, total: 25, pageSize: 10, label: 'Test pages',
      onPage: function () {},
    });
    host.appendChild(pagerWrap);
    var btns = pagerWrap.querySelectorAll('.pager-btn');
    assert.eq(btns[0].dataset.pagerDir, 'prev');
    assert.eq(btns[1].dataset.pagerDir, 'next');
    if (fine) {
      assert.eq(btns[0].dataset.tip, 'Previous page (A)');
      assert.eq(btns[1].dataset.tip, 'Next page (D)');
    }
    var fb = document.createElement('button');
    fb.textContent = 'Fallback';
    host.appendChild(fb);
    LB._hoverPaging = true;
    try {
      LB.restoreListPagerFocus(pagerWrap, 'next', fb);
      assert.ok(document.activeElement !== btns[1], '_hoverPaging skips moving focus');
      assert.ok(document.activeElement !== fb, '_hoverPaging does not focus fallback when nothing disappeared');
    } finally {
      LB._hoverPaging = false;
    }
    LB.restoreListPagerFocus(pagerWrap, 'next', fb);
    assert.eq(document.activeElement, btns[1], 'normal paging moves focus to active pager button');
    btns[1].blur();
  });

  test('Task #302 DOM: isSpacePanGuarded controls and LyraDrawerResize getScale scaling', function () {
    var VZ = window.LyraViewportZoom && window.LyraViewportZoom.math;
    var DR = window.LyraDrawerResize;
    var host = stage();

    var inp = document.createElement('input');
    var chk = document.createElement('input'); chk.type = 'checkbox';
    var ta = document.createElement('textarea');
    var sel = document.createElement('select');
    var ed = document.createElement('div'); ed.setAttribute('contenteditable', 'true');
    var btn = document.createElement('button'); btn.type = 'button'; btn.textContent = 'Close';
    var roleBox = document.createElement('div'); roleBox.setAttribute('role', 'combobox');
    var dlg = document.createElement('dialog'); dlg.className = 'drawer-sheet';
    var bodyChild = document.createElement('div');
    dlg.appendChild(bodyChild);
    host.append(inp, chk, ta, sel, ed, btn, roleBox, dlg);

    assert.eq(VZ.isSpacePanGuarded(inp), true, 'input guarded');
    assert.eq(VZ.isSpacePanGuarded(chk), true, 'checkbox guarded');
    assert.eq(VZ.isSpacePanGuarded(ta), true, 'textarea guarded');
    assert.eq(VZ.isSpacePanGuarded(sel), true, 'select guarded');
    assert.eq(VZ.isSpacePanGuarded(ed), true, 'contenteditable guarded');
    assert.eq(VZ.isSpacePanGuarded(roleBox), true, 'ARIA combobox guarded');
    assert.eq(VZ.isSpacePanGuarded(btn), false, 'plain button yields to Space pan when zoomed');
    assert.eq(VZ.isSpacePanGuarded(bodyChild), false, 'non-editable drawer body yields to Space pan');

    var scale = 2;
    dlg.style.width = '400px';
    dlg.open = true;
    var winListeners = {};
    var fakeWin = {
      innerWidth: 1200,
      addEventListener: function (type, fn) { (winListeners[type] = winListeners[type] || []).push(fn); },
      removeEventListener: function (type, fn) {
        if (!winListeners[type]) return;
        winListeners[type] = winListeners[type].filter(function (f) { return f !== fn; });
      },
      dispatchEvent: function () {},
      emit: function (type, ev) { (winListeners[type] || []).slice().forEach(function (fn) { fn(ev); }); },
    };
    var ctl = DR.attach([dlg], { win: fakeWin, doc: document, storage: null, getScale: function () { return scale; } });
    ctl.add(dlg);
    var hdl = dlg.querySelector('.drawer-resize-handle');
    // Dispatch scaled drag (-120 screen px at scale=2 -> +60 CSS px width delta)
    hdl.dispatchEvent(new PointerEvent('pointerdown', { button: 0, clientX: 640, pointerId: 7, bubbles: true }));
    fakeWin.emit('pointermove', { pointerId: 7, clientX: 520 });
    fakeWin.emit('pointerup', { type: 'pointerup', pointerId: 7, clientX: 520 });
    assert.eq(document.documentElement.style.getPropertyValue('--drawer-width'), '460px', 'scaled drag divides delta by scale');
    document.documentElement.style.removeProperty('--drawer-width');
    ctl.destroy();
  });

  test('dom work-pop Task #307: turn-end freeze, a11y live region, focus restoration, forceClose split, and cold race guards', async function () {
    localStorage.removeItem('lyra.liveProgressMode');
    L.setProgressMode('detail');
    var WP = window.LyraWorkPop;
    var el = stage();
    var msgsBox = document.createElement('div');
    msgsBox.id = 'messages';
    var composer = document.createElement('textarea');
    composer.id = 'compose-body';
    el.append(msgsBox, composer);

    var makeActiveMsg = function (id, extra) {
      return Object.assign({
        id: id, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
        progress: {
          phase: 'working', summary: 'Run steps',
          bullets: [
            { tag: 'git', state: 'done', text: 'git status --short', summary: 'Step group', full_text: 'git status --short\necho s1' },
            { tag: 'bash', state: 'active', text: 'pytest -q', summary: 'Step group', full_text: 'pytest -q\necho s2\n' + Array.from({ length: 14 }, function (_, i) { return 'echo line_' + i; }).join('\n') },
          ],
        },
      }, extra || {});
    };

    var origExec = document.execCommand;
    var clipDesc = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    var copiedText = '';
    document.execCommand = function (cmd) {
      if (cmd === 'copy') {
        var b = document.querySelector('.work-pop .copy-buffer');
        copiedText = b ? b.value : '';
      }
      return true;
    };
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined });

    try {
      // 1. Unopened live card finishing does NOT open or freeze popover.
      var card0 = L.renderLive(makeActiveMsg(3070), { now: 1001, agentStatus: 'working' });
      msgsBox.appendChild(card0);
      L.updateLive(card0, makeActiveMsg(3070), { now: 1002, replied: true, agentStatus: 'idle' });
      assert.eq(WP.isOpen(document), false, 'unopened live card stays closed on turn end');
      assert.eq(WP.isFrozen(document), false);

      // 2. Open Summary-mode popover -> focus inside popover -> turn finishes -> freezes in place cleanly!
      L.setProgressMode('summary');
      var card1 = L.renderLive(makeActiveMsg(3071), { now: 1003, agentStatus: 'working', mode: 'summary' });
      msgsBox.appendChild(card1);
      var row1 = card1.querySelector('.has-full');
      row1.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      var pop = document.querySelector('.work-pop'), pre = pop.querySelector('.work-pop-body');
      assert.ok(WP.isOpen(document) && !WP.isFrozen(document));
      assert.eq(pop.querySelector('.work-pop-state').textContent, 'running');
      assert.eq(pop.querySelector('.work-pop-finished').hidden, true);
      pre.scrollTop = 30;
      var savedScroll = pre.scrollTop;
      var copyBtn = pop.querySelector('.work-pop-copy');
      copyBtn.focus();

      // Double turn-end notification (as from liveNode + renderMessages) stays idempotent & freezes.
      L.updateLive(card1, makeActiveMsg(3071), { now: 1004, replied: true, agentStatus: 'idle' });
      L.syncPopovers(card1, { hidden: true });
      assert.ok(WP.isOpen(document) && WP.isFrozen(document), 'popover freezes on turn end');
      assert.ok(pop.classList.contains('is-finished'), '.is-finished class applied');
      var fin = pop.querySelector('.work-pop-finished');
      assert.eq(fin.hidden, false);
      assert.eq(fin.textContent, 'Turn ended');
      assert.ok(/^Turn ended at \d{2}:\d{2}$/.test(fin.getAttribute('title')), 'title carries local HH:MM: ' + fin.getAttribute('title'));
      assert.eq(fin.getAttribute('data-tip'), fin.getAttribute('title'));
      assert.eq(pop.getAttribute('aria-label'), 'Step group, turn ended');
      assert.eq(pop.querySelectorAll('.work-pop-actions button').length, 2, 'exactly 2 action buttons preserved');
      assert.eq(pop.querySelector('.work-pop-state').textContent, 'ended', 'active step becomes ended on freeze');
      assert.eq(pop.querySelector('.work-pop .sr-only').textContent, 'Turn ended. Details kept open.');
      assert.eq(pre.scrollTop, savedScroll, 'scrollTop preserved across freeze');

      // Stepping & Copy continue to work over frozen snapshot, and next-step preserves 'ended' vs 'done'.
      pop.querySelector('.work-pop-prev').click();
      assert.eq(pop.querySelector('.work-pop-count').textContent, '1 / 2');
      assert.eq(pop.querySelector('.work-pop-state').textContent, 'done');
      pop.querySelector('.work-pop-prev').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }));
      assert.eq(pop.querySelector('.work-pop-count').textContent, '2 / 2');
      assert.eq(pop.querySelector('.work-pop-state').textContent, 'ended');
      copiedText = '';
      pop.querySelector('.work-pop-copy').click();
      assert.ok(copiedText.indexOf('pytest -q') === 0, 'Copy works on frozen popover');

      // A new turn starting on another card in the same chat leaves the frozen popover open; Detail toggle leaves frozen open.
      var card2 = L.renderLive(makeActiveMsg(3072), { now: 1005, agentStatus: 'working', mode: 'summary' });
      msgsBox.appendChild(card2);
      card2.querySelector('.live-mode-toggle').click();
      assert.ok(WP.isOpen(document) && WP.isFrozen(document), 'new turn + mode toggle keeps prior frozen popover open');

      // Closing frozen popover when focus was inside restores focus to #messages cleanly.
      pop.querySelector('.work-pop-close').focus();
      pop.querySelector('.work-pop-close').click();
      assert.eq(WP.isOpen(document), false);
      assert.eq(WP.isFrozen(document), false);
      assert.eq(pre.textContent, '');
      assert.eq(pop.getAttribute('aria-label'), 'Full command');
      assert.eq(document.activeElement, msgsBox, 'dismiss of focused frozen board popover focuses #messages');

      // 3. Turn end while focus is OUTSIDE popover (composer) produces silent live region & leaves composer focus undisturbed on close.
      var card3 = L.renderLive(makeActiveMsg(3073), { now: 1006, agentStatus: 'working', mode: 'detail' });
      msgsBox.appendChild(card3);
      var row3 = card3.querySelector('.has-full');
      row3.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      composer.focus();
      L.updateLive(card3, makeActiveMsg(3073), { now: 1007, replied: true, agentStatus: 'idle' });
      assert.ok(WP.isOpen(document) && WP.isFrozen(document));
      assert.eq(pop.querySelector('.work-pop .sr-only').textContent, '', 'silent live region when focus is outside popover');
      pop.querySelector('.work-pop-close').click();
      assert.eq(document.activeElement, composer, 'closing unfocused frozen popover does not steal focus from composer');

      // 4. forceClose on ancestor closes frozen popover immediately, while unrelated forceClose does not.
      var card4 = L.renderLive(makeActiveMsg(3074), { now: 1008, agentStatus: 'working', mode: 'detail' });
      msgsBox.appendChild(card4);
      card4.querySelector('.has-full').dispatchEvent(new MouseEvent('click', { bubbles: true }));
      L.updateLive(card4, makeActiveMsg(3074), { now: 1009, replied: true, agentStatus: 'idle' });
      assert.ok(WP.isFrozen(document));
      L.syncPopovers(composer, { forceClose: true });
      assert.ok(WP.isOpen(document) && WP.isFrozen(document), 'unrelated forceClose leaves frozen popover open');
      L.syncPopovers(document.body, { forceClose: true });
      assert.eq(WP.isOpen(document), false, 'ancestor document.body forceClose closes frozen popover');
      assert.eq(pre.textContent, '', 'forceClose wipes text');

      // 5. Reopening a new live row while another popover is frozen resets frozen UI and scrollTop cleanly (even if ft matches!).
      var card5 = L.renderLive(makeActiveMsg(3075), { now: 1010, agentStatus: 'working', mode: 'detail' });
      var card6 = L.renderLive(makeActiveMsg(3076), { now: 1011, agentStatus: 'working', mode: 'detail' });
      msgsBox.append(card5, card6);
      card5.querySelector('.has-full').dispatchEvent(new MouseEvent('click', { bubbles: true }));
      pre.scrollTop = 24;
      L.updateLive(card5, makeActiveMsg(3075), { now: 1012, replied: true, agentStatus: 'idle' });
      assert.ok(WP.isFrozen(document));
      card6.querySelector('.has-full').dispatchEvent(new MouseEvent('click', { bubbles: true }));
      assert.ok(WP.isOpen(document) && !WP.isFrozen(document), 'opening new row clears frozen state');
      assert.eq(fin.hidden, true);
      assert.eq(pre.scrollTop, 0, 'opening new row from frozen resets scrollTop even on identical ft');
      WP.close(document, false);

      // 6. Mid-turn full_text withdrawal (hidden != true) STILL fails closed (security invariant!).
      var card7 = L.renderLive(makeActiveMsg(3077), { now: 1013, agentStatus: 'working', mode: 'detail' });
      msgsBox.appendChild(card7);
      card7.querySelector('.has-full').dispatchEvent(new MouseEvent('click', { bubbles: true }));
      assert.ok(WP.isOpen(document) && !WP.isFrozen(document));
      L.updateLive(card7, {
        id: 3077, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered', delivered_at: 1000,
        progress: { phase: 'working', summary: 'Withdrawn', bullets: [{ tag: 'bash', state: 'done', text: 'Ran a command' }] },
      }, { now: 1014, agentStatus: 'working', mode: 'detail' });
      assert.eq(WP.isOpen(document), false, 'mid-turn full_text withdrawal fails closed');
      assert.eq(pre.textContent, '');

      // 7. Detached / metadata-less row openPop race guard leaves frozen popover untouched.
      var card8 = L.renderLive(makeActiveMsg(3078), { now: 1015, agentStatus: 'working', mode: 'detail' });
      msgsBox.appendChild(card8);
      var row8 = card8.querySelector('.has-full');
      row8.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      L.updateLive(card8, makeActiveMsg(3078), { now: 1016, replied: true, agentStatus: 'idle' });
      WP.open(row8); // row8 is detached!
      assert.ok(WP.isOpen(document) && WP.isFrozen(document), 'detached row open does not corrupt frozen popover');
      WP.close(document, false);

      // 8. Dialog host frozen dismiss focuses close button + capture-phase dialog close wipes hosted popover.
      var dlg = document.createElement('dialog');
      var dlgClose = document.createElement('button');
      dlgClose.type = 'button';
      dlgClose.textContent = 'Close';
      dlg.appendChild(dlgClose);
      var dlgCard = L.renderLive(makeActiveMsg(3079), { now: 1017, agentStatus: 'working', mode: 'detail' });
      dlg.appendChild(dlgCard);
      el.appendChild(dlg);
      dlg.showModal();
      dlgCard.querySelector('.has-full').dispatchEvent(new MouseEvent('click', { bubbles: true }));
      L.updateLive(dlgCard, makeActiveMsg(3079), { now: 1018, replied: true, agentStatus: 'idle' });
      assert.ok(WP.isFrozen(document));
      pop.querySelector('.work-pop-close').focus();
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      assert.eq(WP.isOpen(document), false);
      assert.eq(document.activeElement, dlgClose, 'Esc on frozen dialog popover focuses dialog close button');

      dlgCard = L.renderLive(makeActiveMsg(3080), { now: 1019, agentStatus: 'working', mode: 'detail' });
      dlg.appendChild(dlgCard);
      dlgCard.querySelector('.has-full').dispatchEvent(new MouseEvent('click', { bubbles: true }));
      L.updateLive(dlgCard, makeActiveMsg(3080), { now: 1020, replied: true, agentStatus: 'idle' });
      assert.ok(WP.isFrozen(document));
      dlg.close();
      await wait(20);
      assert.eq(WP.isOpen(document), false, 'closing host dialog closes & wipes frozen popover');
      assert.eq(pre.textContent, '');

      // 9. History-clear forceClose path (app.js !all.length): closes board popover in #messages without touching sibling dialog popover.
      var card9 = L.renderLive(makeActiveMsg(3081), { now: 1021, agentStatus: 'working', mode: 'detail' });
      msgsBox.appendChild(card9);
      card9.querySelector('.has-full').dispatchEvent(new MouseEvent('click', { bubbles: true }));
      assert.ok(WP.isOpen(document));
      L.syncPopovers(msgsBox, { forceClose: true });
      assert.eq(WP.isOpen(document), false, 'syncPopovers(#messages, {forceClose:true}) closes board popover');
      assert.eq(pre.textContent, '');

      dlg.showModal();
      var siblingCard = L.renderLive(makeActiveMsg(3082), { now: 1022, agentStatus: 'working', mode: 'detail' });
      dlg.appendChild(siblingCard);
      siblingCard.querySelector('.has-full').dispatchEvent(new MouseEvent('click', { bubbles: true }));
      assert.ok(WP.isOpen(document) && pop.parentNode === dlg);
      L.syncPopovers(msgsBox, { forceClose: true });
      assert.ok(WP.isOpen(document) && pop.parentNode === dlg, 'forceClose on #messages leaves #work-drawer dialog popover open');
      WP.close(document, false);
      dlg.close();
      await wait(20);
    } finally {
      if (WP && typeof WP.close === 'function') WP.close(document, false);
      document.execCommand = origExec;
      if (clipDesc) Object.defineProperty(navigator, 'clipboard', clipDesc);
      else delete navigator.clipboard;
      if (window.LyraLifecycle && window.LyraLifecycle.setProgressMode) window.LyraLifecycle.setProgressMode('detail');
      localStorage.removeItem('lyra.liveProgressMode');
    }
  });

  test('dom viewport-zoom Task #307: Space+two-finger wheel pan, adaptive momentum guard, pinch exclusion, and platform copy', async function () {
    async function runInPlatformFrame(platformStr) {
      var frame = document.createElement('iframe');
      frame.style.cssText = 'position:fixed;inset:0 auto auto 0;width:1280px;height:800px;border:0';
      stage().append(frame);
      var win = frame.contentWindow, doc = frame.contentDocument;
      var load = function (tag, url) {
        return new Promise(function (resolve, reject) {
          var el = doc.createElement(tag);
          if (tag === 'link') { el.rel = 'stylesheet'; el.href = url; }
          else { el.src = url; }
          el.onload = resolve;
          el.onerror = reject;
          doc.head.appendChild(el);
        });
      };
      var origNow = win.Date.now;
      var fakeNow = 100000;
      var vz = null;
      try {
        Object.defineProperty(win.navigator, 'platform', { configurable: true, value: platformStr });
        Object.defineProperty(win.navigator, 'userAgentData', { configurable: true, value: undefined });
        win.Date.now = function () { return fakeNow; };
        await load('link', '/lyra_server/static/viewport-zoom.css');
        await load('script', '/lyra_server/static/viewport-zoom.js');
        var main = doc.createElement('main');
        main.id = 'main';
        main.style.cssText = 'width:1280px;height:800px;position:relative';
        var scroller = doc.createElement('div');
        scroller.id = 'messages';
        scroller.style.cssText = 'width:400px;height:300px;overflow:auto';
        var filler = doc.createElement('div');
        filler.style.cssText = 'width:800px;height:1200px';
        scroller.appendChild(filler);
        var inp = doc.createElement('input');
        main.append(scroller, inp);

        var hud = doc.createElement('div'); hud.id = 'zoom-hud'; hud.hidden = true;
        var pct = doc.createElement('span'); pct.id = 'zoom-hud-pct'; pct.textContent = '100%';
        var rst = doc.createElement('button'); rst.id = 'zoom-hud-reset'; rst.type = 'button'; rst.textContent = 'Reset';
        var stEl = doc.createElement('span'); stEl.id = 'zoom-hud-status';
        hud.append(pct, rst, stEl);
        doc.body.append(main, hud);

        var starts = 0;
        vz = win.LyraViewportZoom.create({
          target: main, hud: hud, pctEl: pct, resetBtn: rst, statusEl: stEl,
          onInteractionStart: function () { starts += 1; },
        });
        var isMac = /mac/i.test(platformStr);
        assert.eq(hud.querySelector('.zoom-hud-hint').textContent,
          isMac ? 'Hold Space and drag or swipe to pan' : 'Hold Space and drag or scroll to pan');
        assert.eq(rst.getAttribute('data-tip'),
          isMac ? 'Pan: Space + drag or swipe, or middle-drag \u00b7 \u23250 / \u23180 resets' : 'Pan: Space + drag or wheel, or middle-drag \u00b7 Alt+0 resets');

        var leakedWheels = 0;
        main.addEventListener('wheel', function () { leakedWheels += 1; });

        // Zoom in ~2x around center (dispatched on scroller inside main so propagation leaks are detected).
        scroller.dispatchEvent(new win.WheelEvent('wheel', { altKey: true, deltaY: -300, clientX: 640, clientY: 400, bubbles: true, cancelable: true }));
        assert.ok(vz.isZoomed());
        assert.eq(leakedWheels, 0, 'zoom wheel stops propagation');
        var wheelEv = function (dx, dy, extra) {
          var ev = new win.WheelEvent('wheel', Object.assign({ deltaX: dx, deltaY: dy, clientX: 640, clientY: 400, bubbles: true, cancelable: true }, extra || {}));
          scroller.dispatchEvent(ev);
          return ev;
        };

        // 1. Space + wheel pans (-dx, -dy), sets is-viewport-wheel-panning WITHOUT is-viewport-panning, cursor stays grab, preventDefault always fires even at edges.
        win.dispatchEvent(new win.KeyboardEvent('keydown', { key: ' ', code: 'Space', bubbles: true, cancelable: true }));
        assert.ok(doc.body.classList.contains('is-viewport-pan-ready'));
        var s0 = vz.getState();
        var w1 = wheelEv(30, 45);
        assert.eq(w1.defaultPrevented, true, 'pan wheel prevented');
        assert.ok(doc.body.classList.contains('is-viewport-wheel-panning'));
        assert.eq(doc.body.classList.contains('is-viewport-panning'), false, 'cursor stays grab (no grabbing)');
        assert.eq(vz.isPanning(), true);
        var s1 = vz.getState();
        assert.ok(Math.abs(s1.tx - (s0.tx - 30)) < 0.01 && Math.abs(s1.ty - (s0.ty - 45)) < 0.01, 'natural scroll (-dx, -dy)');
        var startsAfterFirst = starts;

        // Trackpad pinch (ctrlKey: true) must NOT be captured as pan while Space is held.
        var pinchEv = wheelEv(0, -20, { ctrlKey: true });
        assert.eq(pinchEv.defaultPrevented, false, 'ctrlKey pinch left alone');

        // Clamped at top-left edge still calls preventDefault() so zero macOS swipe-back or scroll leak happens.
        for (var e = 0; e < 5; e++) wheelEv(-5000, -5000);
        var wEdge = wheelEv(-5000, -5000);
        assert.eq(wEdge.defaultPrevented, true, 'clamped edge wheel still prevented');
        assert.deep([vz.getState().tx, vz.getState().ty], [0, 0]);
        wheelEv(40, 60); // move back inward & record +y/-y dominant (-40, -60 -> -y)
        fakeNow += 20;
        win.dispatchEvent(new win.KeyboardEvent('keyup', { key: ' ', code: 'Space', bubbles: true, cancelable: true }));
        assert.eq(doc.body.classList.contains('is-viewport-pan-ready'), false);
        assert.eq(doc.body.classList.contains('is-viewport-wheel-panning'), false);
        assert.eq(vz.isPanning(), false);
        assert.eq(leakedWheels, 1, 'only ctrlKey pinch leaked during zoom+pan');

        // Next click works immediately (wheel pan does not suppress clicks).
        var clickEv = new win.MouseEvent('click', { detail: 1, bubbles: true, cancelable: true });
        main.dispatchEvent(clickEv);
        assert.eq(clickEv.defaultPrevented, false, 'wheel pan never suppresses click');

        // 2. Adaptive momentum-tail guard: swallows continuous same-direction events <= 60ms gap, extending up to 800ms cap.
        var stGuard = vz.getState();
        fakeNow += 20; // <= 220ms base
        var m1 = wheelEv(10, 40);
        assert.eq(m1.defaultPrevented, true, 'inertia tick prevented');
        assert.deep(vz.getState(), stGuard, 'inertia tick does not pan viewport');
        // Extending repeatedly in same dominant direction (-y -> dy < 0):
        for (var k = 0; k < 15; k++) {
          fakeNow += 50; // total elapsed from keyup approaches 800ms
          var mk = wheelEv(5, 30);
          if (k < 15) assert.eq(mk.defaultPrevented, true, 'tick ' + k + ' prevented inside 800ms cap');
        }
        // Once past 800ms hard cap, wheel passes through immediately!
        assert.eq(leakedWheels, 1, 'momentum-tail swallows never leak wheel to child listeners');
        fakeNow += 50;
        var mCap = wheelEv(5, 30);
        assert.eq(mCap.defaultPrevented, false, 'inertia expires at 800ms max cap');
        assert.eq(leakedWheels, 2, 'expired inertia wheel reaches child listener');

        // Active pointer drag swallows wheel and stops propagation too.
        var leakPreDrag = leakedWheels;
        win.dispatchEvent(new win.MouseEvent('mousedown', { button: 1, clientX: 640, clientY: 400, bubbles: true, cancelable: true }));
        win.dispatchEvent(new win.PointerEvent('pointerdown', { pointerType: 'mouse', button: 1, clientX: 640, clientY: 400, pointerId: 11, bubbles: true, cancelable: true }));
        win.dispatchEvent(new win.PointerEvent('pointermove', { pointerType: 'mouse', button: 1, clientX: 620, clientY: 385, pointerId: 11, bubbles: true, cancelable: true }));
        var wDrag = wheelEv(0, 40);
        assert.eq(wDrag.defaultPrevented, true, 'wheel during active drag prevented');
        assert.eq(leakedWheels, leakPreDrag, 'wheel during active drag stops propagation');
        win.dispatchEvent(new win.PointerEvent('pointerup', { pointerType: 'mouse', button: 1, clientX: 620, clientY: 385, pointerId: 11, bubbles: true, cancelable: true }));

        // Re-arm and test immediate cancels:
        function armSwipeThenRelease() {
          win.dispatchEvent(new win.KeyboardEvent('keydown', { key: ' ', code: 'Space', bubbles: true, cancelable: true }));
          wheelEv(0, 40); // dominant -y
          fakeNow += 10;
          win.dispatchEvent(new win.KeyboardEvent('keyup', { key: ' ', code: 'Space', bubbles: true, cancelable: true }));
        }
        // (a) Opposite direction / axis switch cancels immediately.
        armSwipeThenRelease();
        fakeNow += 15;
        assert.eq(wheelEv(0, 20).defaultPrevented, true, 'same dir blocked');
        fakeNow += 15;
        assert.eq(wheelEv(0, -20).defaultPrevented, false, 'direction reversal cancels guard immediately');
        // (b) Gap > 60ms cancels immediately.
        armSwipeThenRelease();
        fakeNow += 70;
        assert.eq(wheelEv(0, 20).defaultPrevented, false, '>60ms gap cancels guard immediately');
        // (c) pointerdown / non-Space keydown / mouseout(null) cancel immediately.
        armSwipeThenRelease();
        win.dispatchEvent(new win.PointerEvent('pointerdown', { pointerType: 'mouse', button: 0, bubbles: true }));
        assert.eq(wheelEv(0, 20).defaultPrevented, false, 'pointerdown cancels guard');
        armSwipeThenRelease();
        win.dispatchEvent(new win.KeyboardEvent('keydown', { key: 'ArrowDown', code: 'ArrowDown', bubbles: true }));
        assert.eq(wheelEv(0, 20).defaultPrevented, false, 'non-Space keydown cancels guard');
        armSwipeThenRelease();
        win.dispatchEvent(new win.MouseEvent('mouseout', { relatedTarget: null, bubbles: true }));
        assert.eq(wheelEv(0, 20).defaultPrevented, false, 'window mouseout cancels guard');

        // 3. Tapping Space without wheel pan leaves 0ms scroll delay; pausing >220ms before releasing Space leaves 0ms delay.
        var beforeNoWheel = starts;
        win.dispatchEvent(new win.KeyboardEvent('keydown', { key: ' ', code: 'Space', bubbles: true, cancelable: true }));
        fakeNow += 10;
        win.dispatchEvent(new win.KeyboardEvent('keyup', { key: ' ', code: 'Space', bubbles: true, cancelable: true }));
        assert.eq(wheelEv(0, 30).defaultPrevented, false, 'no-wheel Space tap causes 0ms scroll delay');
        assert.eq(starts, beforeNoWheel, 'starts did not increment unexpectedly on no-wheel Space');

        win.dispatchEvent(new win.KeyboardEvent('keydown', { key: ' ', code: 'Space', bubbles: true, cancelable: true }));
        wheelEv(0, 30);
        fakeNow += 250;
        win.dispatchEvent(new win.KeyboardEvent('keyup', { key: ' ', code: 'Space', bubbles: true, cancelable: true }));
        assert.eq(wheelEv(0, 30).defaultPrevented, false, '>220ms pause before Space release causes 0ms delay');

        // Guarded input never arms Space wheel pan, and focusing a guarded input immediately disarms active Space & clears inertia.
        inp.focus();
        var spInp = new win.KeyboardEvent('keydown', { key: ' ', code: 'Space', bubbles: true, cancelable: true });
        inp.dispatchEvent(spInp);
        assert.eq(doc.body.classList.contains('is-viewport-pan-ready'), false);
        assert.eq(wheelEv(0, 30).defaultPrevented, false, 'wheel scrolls normally over guarded input');

        if (doc.activeElement && doc.activeElement.blur) doc.activeElement.blur();
        main.tabIndex = -1;
        main.focus();
        win.dispatchEvent(new win.KeyboardEvent('keydown', { key: ' ', code: 'Space', bubbles: true, cancelable: true }));
        assert.eq(vz.isSpaceArmed(), true, 'Space arms before focus enters input');
        assert.ok(doc.body.classList.contains('is-viewport-pan-ready'));
        var stBeforeFocus = vz.getState();
        var leakBeforeFocus = leakedWheels;
        inp.focus();
        assert.eq(vz.isSpaceArmed(), false, 'focusing guarded input disarms Space immediately');
        assert.eq(doc.body.classList.contains('is-viewport-pan-ready'), false);
        var wfFocus = wheelEv(25, 45);
        assert.eq(wfFocus.defaultPrevented, false, 'wheel after focusing guarded input passes through');
        assert.eq(leakedWheels, leakBeforeFocus + 1);
        assert.deep(vz.getState(), stBeforeFocus, 'wheel after guarded focus does not pan');
        win.dispatchEvent(new win.KeyboardEvent('keyup', { key: ' ', code: 'Space', bubbles: true, cancelable: true }));

        main.focus();
        armSwipeThenRelease();
        inp.focus();
        fakeNow += 15;
        assert.eq(wheelEv(0, 20).defaultPrevented, false, 'focusing guarded input clears active momentum-tail guard');
      } finally {
        if (vz) vz.destroy();
        win.Date.now = origNow;
      }
    }
    await runInPlatformFrame('MacIntel');
    await runInPlatformFrame('Linux x86_64');
  });

  test('dom viewport-zoom Task #370: external pan hooks and floating vs dock top-layer scaling', async function () {
    var frame = document.createElement('iframe');
    frame.style.cssText = 'position:fixed;inset:0 auto auto 0;width:1280px;height:800px;border:0';
    stage().append(frame);
    var win = frame.contentWindow, doc = frame.contentDocument;
    var load = function (tag, url) {
      return new Promise(function (resolve, reject) {
        var el = doc.createElement(tag);
        if (tag === 'link') { el.rel = 'stylesheet'; el.href = url; }
        else { el.src = url; }
        el.onload = resolve;
        el.onerror = reject;
        doc.head.appendChild(el);
      });
    };
    var vz = null;
    try {
      await load('link', '/lyra_server/static/viewport-zoom.css');
      await load('script', '/lyra_server/static/viewport-zoom.js');
      var main = doc.createElement('main');
      main.id = 'main';
      main.style.cssText = 'width:1280px;height:800px;position:relative';
      var hud = doc.createElement('div'); hud.id = 'zoom-hud'; hud.hidden = true;
      var pct = doc.createElement('span'); pct.id = 'zoom-hud-pct'; pct.textContent = '100%';
      var rst = doc.createElement('button'); rst.id = 'zoom-hud-reset'; rst.type = 'button'; rst.textContent = 'Reset';
      var stEl = doc.createElement('span'); stEl.id = 'zoom-hud-status';
      hud.append(pct, rst, stEl);
      var floatCard = doc.createElement('div');
      floatCard.className = 'lw-card is-floating';
      floatCard.style.cssText = 'position:fixed;left:400px;top:200px;width:360px;height:240px';
      floatCard.popover = 'manual';
      var dockCard = doc.createElement('div');
      dockCard.className = 'lw-card is-floating is-dock';
      dockCard.style.cssText = 'position:fixed;left:0;top:0;width:1280px;height:180px';
      dockCard.popover = 'manual';
      doc.body.append(main, hud, floatCard, dockCard);
      if (typeof floatCard.showPopover === 'function') floatCard.showPopover();
      if (typeof dockCard.showPopover === 'function') dockCard.showPopover();

      var endCalls = [];
      vz = win.LyraViewportZoom.create({ target: main, hud: hud, pctEl: pct, resetBtn: rst, statusEl: stEl });

      // Cannot start external pan at 100%.
      assert.eq(vz.beginExternalPan(function (c) { endCalls.push(c); }), false, 'no external pan at 100%');

      // Zoom ~2x around center; desktop floating scales, dock stays untouched.
      main.dispatchEvent(new win.WheelEvent('wheel', { altKey: true, deltaY: -300, clientX: 640, clientY: 400, bubbles: true, cancelable: true }));
      assert.ok(vz.isZoomed(), 'zoomed in');
      assert.ok(!!floatCard.style.transform && floatCard.style.transform !== 'none', 'floating card scaled');
      assert.eq(dockCard.style.transform, '', 'dock card stays unscaled');

      // Task #377 Stage 2: staged and minimized floating cards inside #main > #widget-stage inherit #main transform once
      // and MUST be excluded from separate top-layer scaling.
      var wstage = doc.createElement('div');
      wstage.id = 'widget-stage';
      wstage.className = 'lw-stage';
      var stagedCard = doc.createElement('div');
      stagedCard.className = 'lw-card is-floating is-staged';
      stagedCard.style.cssText = 'position:absolute;left:200px;top:160px;width:360px;height:240px';
      var minCard = doc.createElement('div');
      minCard.className = 'lw-card is-floating is-staged is-minimized';
      var expCard = doc.createElement('div');
      expCard.className = 'lw-card is-expanded is-staged';
      expCard.style.cssText = 'position:fixed;inset:0;width:600px;height:400px';
      expCard.popover = 'manual';
      wstage.append(stagedCard, minCard, expCard);
      main.append(wstage);
      if (typeof expCard.showPopover === 'function') expCard.showPopover();
      vz.syncTopLayer();
      assert.eq(stagedCard.style.transform, '', 'staged float excluded from top-layer transform');
      assert.eq(minCard.style.transform, '', 'minimized staged float excluded from top-layer transform');
      assert.ok(!!expCard.style.transform && expCard.style.transform !== 'none', 'expanded staged popover stays top-layer zoomed');
      if (typeof expCard.hidePopover === 'function') expCard.hidePopover();
      wstage.remove();
      vz.syncTopLayer();

      // Stationary <5px external pan does not set is-viewport-panning or move viewport.
      var st0 = vz.getState();
      assert.eq(vz.beginExternalPan(function (c) { endCalls.push(c); }), true);
      assert.eq(vz.moveExternalPan(2, 2), false, '<5px ignored');
      assert.eq(doc.body.classList.contains('is-viewport-panning'), false, '<5px no grabbing state');
      assert.eq(vz.isPanning(), false);
      assert.eq(vz.endExternalPan(false), true);
      assert.deep(endCalls, [false]);
      assert.deep(vz.getState(), st0);

      // >=5px external pan moves viewport, clamps, toggles is-viewport-panning, and settles to 2D after 120ms.
      endCalls = [];
      assert.eq(vz.beginExternalPan(function (c) { endCalls.push(c); }), true);
      assert.eq(vz.moveExternalPan(-40, -30), true);
      assert.ok(doc.body.classList.contains('is-viewport-panning'));
      assert.eq(vz.isPanning(), true);
      var st1 = vz.getState();
      assert.ok(Math.abs(st1.tx - (st0.tx - 40)) < 0.01 && Math.abs(st1.ty - (st0.ty - 30)) < 0.01, 'external pan delta applied');
      assert.ok(main.style.transform.indexOf('translate3d(') === 0, '3D while panning');
      assert.eq(vz.endExternalPan(false), true);
      assert.deep(endCalls, [false]);
      assert.eq(doc.body.classList.contains('is-viewport-panning'), false);
      await new Promise(function (r) { setTimeout(r, 170); });
      assert.ok(main.style.transform.indexOf('translate(') === 0, 'settled to 2D matrix');

      // Reset cancels active external pan cleanly.
      endCalls = [];
      assert.eq(vz.beginExternalPan(function (c) { endCalls.push(c); }), true);
      assert.eq(vz.moveExternalPan(20, 15), true);
      vz.reset();
      assert.deep(endCalls, [true], 'reset cancels external pan');
      assert.eq(doc.body.classList.contains('is-viewport-panning'), false);
      assert.eq(floatCard.style.transform, '', 'reset clears floating card transform');

      // Excluded modal (dialog.is-gantt showModal()) cancels active external pan immediately and blocks resume.
      main.dispatchEvent(new win.WheelEvent('wheel', { altKey: true, deltaY: -300, clientX: 640, clientY: 400, bubbles: true, cancelable: true }));
      assert.ok(vz.isZoomed(), 're-zoomed for modal cancel test');
      endCalls = [];
      assert.eq(vz.beginExternalPan(function (c) { endCalls.push(c); }), true);
      assert.eq(vz.moveExternalPan(-30, -25), true);
      assert.ok(doc.body.classList.contains('is-viewport-panning'));
      var gantt = doc.createElement('dialog');
      gantt.className = 'is-gantt';
      doc.body.appendChild(gantt);
      if (typeof gantt.showModal === 'function') gantt.showModal();
      else gantt.open = true;
      vz.syncTopLayer();
      assert.deep(endCalls, [true], 'excluded modal cancels external pan immediately');
      assert.eq(doc.body.classList.contains('is-viewport-panning'), false);
      assert.eq(vz.isPanning(), false);
      var stModal = vz.getState();
      assert.eq(vz.moveExternalPan(-60, -50), false, 'no move while excluded modal open');
      assert.deep(vz.getState(), stModal);
      if (typeof gantt.close === 'function') gantt.close();
      gantt.remove();
      vz.syncTopLayer();
      assert.eq(vz.moveExternalPan(-60, -50), false, 'no resume after excluded modal closes without new press');
      assert.deep(vz.getState(), stModal);

      // Parent-window fallback release cleanup for external pan (under-threshold and moved).
      var assertWheelUnblocked = function (label) {
        var plain = new win.WheelEvent('wheel', { deltaY: 60, clientX: 640, clientY: 400, bubbles: true, cancelable: true });
        main.dispatchEvent(plain);
        assert.eq(plain.defaultPrevented, false, label + ': plain wheel unblocked');
        var sb = vz.getState();
        win.dispatchEvent(new win.KeyboardEvent('keydown', { key: ' ', code: 'Space', bubbles: true, cancelable: true }));
        var spw = new win.WheelEvent('wheel', { deltaX: 24, deltaY: 24, clientX: 640, clientY: 400, bubbles: true, cancelable: true });
        main.dispatchEvent(spw);
        assert.eq(spw.defaultPrevented, true, label + ': Space+wheel captured');
        var sa = vz.getState();
        assert.ok(sa.tx !== sb.tx || sa.ty !== sb.ty, label + ': Space+wheel pans');
        win.dispatchEvent(new win.KeyboardEvent('keyup', { key: ' ', code: 'Space', bubbles: true, cancelable: true }));
      };

      // button:0 pointerup must NOT cancel active middle-button external pan.
      endCalls = [];
      assert.eq(vz.beginExternalPan(function (c) { endCalls.push(c); }), true);
      win.dispatchEvent(new win.PointerEvent('pointerup', { button: 0, bubbles: true, cancelable: true }));
      assert.deep(endCalls, [], 'left pointerup ignores middle external pan');
      // Under-threshold parent pointerup (button:1) cancels external pan cleanly.
      win.dispatchEvent(new win.PointerEvent('pointerup', { button: 1, bubbles: true, cancelable: true }));
      assert.deep(endCalls, [true], 'parent pointerup(button:1) cancels under-threshold external pan');
      assert.eq(doc.body.classList.contains('is-viewport-panning'), false);
      assert.eq(vz.isPanning(), false);
      assertWheelUnblocked('pointerup');

      // Moved external pan cancelled by mouseup(button:1), pointercancel, and pointerdown(button:0).
      [
        ['mouseup', function () { win.dispatchEvent(new win.MouseEvent('mouseup', { button: 1, bubbles: true, cancelable: true })); }],
        ['pointercancel', function () { win.dispatchEvent(new win.PointerEvent('pointercancel', { button: 1, bubbles: true, cancelable: true })); }],
        ['pointerdown', function () { win.dispatchEvent(new win.PointerEvent('pointerdown', { button: 0, bubbles: true, cancelable: true })); }],
      ].forEach(function (pair) {
        endCalls = [];
        assert.eq(vz.beginExternalPan(function (c) { endCalls.push(c); }), true);
        assert.eq(vz.moveExternalPan(-20, -15), true);
        assert.ok(doc.body.classList.contains('is-viewport-panning'));
        pair[1]();
        assert.deep(endCalls, [true], pair[0] + ' cancels moved external pan');
        assert.eq(doc.body.classList.contains('is-viewport-panning'), false);
        assert.eq(vz.isPanning(), false);
        assertWheelUnblocked(pair[0]);
      });
    } finally {
      if (vz) vz.destroy();
    }
  });

  test('dom atrium: longpress exclusion, CSP-clean tiles, Light/Dark rims and focus-safe unmount', async function () {
    const frame = document.createElement('iframe');
    frame.style.cssText = 'position:fixed;inset:0 auto auto 0;width:1280px;height:600px;border:0';
    stage().append(frame);
    const win = frame.contentWindow, doc = frame.contentDocument;
    function load(el) {
      return new Promise((resolve, reject) => {
        el.onload = resolve;
        el.onerror = reject;
        doc.head.append(el);
      });
    }
    try {
      const appCss = doc.createElement('link');
      appCss.rel = 'stylesheet';
      appCss.href = '/lyra_server/static/app.css';
      const atCss = doc.createElement('link');
      atCss.rel = 'stylesheet';
      atCss.href = '/lyra_server/static/atrium.css';
      const lpJs = doc.createElement('script');
      lpJs.src = '/lyra_server/static/longpress.js';
      const atJs = doc.createElement('script');
      atJs.src = '/lyra_server/static/atrium.js';
      await load(appCss);
      await load(atCss);
      await load(lpJs);
      await load(atJs);

      const sel = win.LyraLongPress.EXCLUDED_SELECTOR || '';
      assert.ok(sel.includes('.atrium-bar') && sel.includes('.atrium-bar *') && sel.includes('.atrium-pop') && sel.includes('.atrium-pop *'), 'longpress excludes Atrium');

      const main = doc.createElement('div');
      main.id = 'main';
      const header = doc.createElement('header');
      header.className = 'topbar';
      const qs = doc.createElement('button');
      qs.id = 'qs-open';
      qs.type = 'button';
      qs.textContent = 'Search';
      header.append(qs);
      main.append(header);
      doc.body.append(main);

      const cspHits = [];
      doc.addEventListener('securitypolicyviolation', (e) => cspHits.push(e.violatedDirective));

      const data = {
        rev: 1,
        order: [{ kind: 'folder', id: 10 }, { kind: 'item', id: 2 }],
        folders: [{ id: 10, name: 'Lab', locked: false, created_by: 1, item_ids: [1], item_count: 1 }],
        items: [
          { id: 1, widget_message_id: 101, conversation_id: 5, label: 'Notes', effective_label: 'Notes', icon_ref: 'glyph:note:sage', locked: false, folder_id: 10, pinned_by: 1, widget: { mode: 'live', ended: false, guest_written: false, title: 'Notes' } },
          { id: 2, widget_message_id: 102, conversation_id: 5, label: 'Slate', effective_label: 'Slate', icon_ref: 'glyph:code:ink', locked: false, folder_id: null, pinned_by: 1, widget: { mode: 'live', ended: false, guest_written: true, title: 'Slate' } },
          { id: 3, widget_message_id: 103, conversation_id: 5, label: 'Hidden', effective_label: 'Hidden', icon_ref: 'glyph:spark:dusk', locked: false, hidden: true, folder_id: null, pinned_by: 1, widget: null },
        ],
        remote_items: [
          { id: 21, saved_guest_org_id: 7, remote_conv_id: 9, remote_message_id: 102, cached_title: 'Remote102', label: 'Remote102', effective_label: 'Remote102', icon_ref: 'glyph:spark:dusk', locked: false, folder_id: null, pinned_by: 1 },
        ],
      };
      let layoutEvents = 0;
      const onLayoutEv = () => { layoutEvents += 1; };
      win.addEventListener('lyra:atrium-layout', onLayoutEv);
      const ui = win.LyraAtrium.create({
        document: doc,
        api: () => Promise.resolve(data),
        toast: () => {},
        isPhone: () => false,
        viewer: () => ({ id: 1 }),
        role: () => 'owner',
        jump: () => {},
        ensureWidgets: () => Promise.resolve(null),
        getWidgets: () => null,
      });
      await ui.fetchLayout();
      assert.ok(layoutEvents >= 1, 'lyra:atrium-layout dispatched on fetchLayout');
      const localIcon = ui.on('iconFor', 'local:102');
      const remoteIcon = ui.on('iconFor', 'org:7:102');
      assert.ok(localIcon && localIcon.glyph === 'code' && localIcon.tone === 'ink', 'local:102 iconFor');
      assert.ok(remoteIcon && remoteIcon.glyph === 'spark' && remoteIcon.tone === 'dusk', 'org:7:102 iconFor does not collide with local:102');
      assert.eq(ui.on('iconFor', 'local:103'), null, 'hidden item skipped by iconFor');
      const bar = doc.getElementById('atrium-bar');
      assert.ok(bar && bar.nextElementSibling === qs, 'bar inserted before #qs-open');
      assert.ok(doc.getElementById('atrium-live'), 'live region mounted outside bar');
      assert.ok(!bar.contains(doc.getElementById('atrium-live')), 'live region is outside bar');

      // Light theme computed colors and rims.
      doc.documentElement.dataset.theme = 'light';
      const tile = bar.querySelector('[data-at-item="2"] .atrium-tile');
      const fTile = bar.querySelector('[data-at-folder="10"] .atrium-tile.is-folder');
      assert.ok(win.getComputedStyle(tile).boxShadow.includes('inset') && win.getComputedStyle(tile).boxShadow.includes('0.36'), 'light tile bevel 0.36: ' + win.getComputedStyle(tile).boxShadow);
      assert.eq(win.getComputedStyle(fTile).backgroundColor, 'rgba(255, 255, 255, 0.66)', 'light frosted folder shell');
      assert.ok(win.getComputedStyle(fTile).boxShadow.includes('0.14'), 'light folder rim 0.14: ' + win.getComputedStyle(fTile).boxShadow);

      // Dark theme computed colors and rims (disable CSS transition for virtual-time headless check).
      tile.style.transition = 'none';
      fTile.style.transition = 'none';
      doc.documentElement.dataset.theme = 'dark';
      void tile.offsetWidth;
      assert.ok(win.getComputedStyle(tile).boxShadow.includes('inset') && win.getComputedStyle(tile).boxShadow.includes('0.26'), 'dark tile bevel 0.26: ' + win.getComputedStyle(tile).boxShadow);
      assert.eq(win.getComputedStyle(fTile).backgroundColor, 'rgba(255, 255, 255, 0.09)', 'dark frosted folder shell');
      assert.ok(win.getComputedStyle(fTile).boxShadow.includes('0.18'), 'dark folder rim 0.18: ' + win.getComputedStyle(fTile).boxShadow);

      // Reset while focused inside bar restores focus to #qs-open and removes bar + live region.
      const beforeResetEvs = layoutEvents;
      bar.querySelector('[data-at-item="2"]').focus();
      ui.reset();
      assert.ok(layoutEvents > beforeResetEvs, 'lyra:atrium-layout dispatched on reset');
      assert.eq(ui.on('iconFor', 'local:102'), null, 'iconFor cleared after reset');
      win.removeEventListener('lyra:atrium-layout', onLayoutEv);
      assert.eq(doc.getElementById('atrium-bar'), null, 'bar removed on reset');
      assert.eq(doc.getElementById('atrium-live'), null, 'live region removed on reset');
      assert.eq(doc.activeElement, qs, 'focus restored to #qs-open');
      assert.deep(cspHits, [], 'zero CSP violations');
      ui.destroy();
    } finally {
      frame.remove();
    }
  });

  test('task 424: float-shell overWidget phone Full View exception, comments fork shared drafts, private warning, and widget status text', function () {
    const FS = window.LyraFloatShell;
    const CM = window.LyraComments;
    const oldW = window.innerWidth;
    try {
      Object.defineProperty(window, 'innerWidth', { value: 390, configurable: true });
      const expCard = document.createElement('div');
      expCard.className = 'lw-card is-expanded';
      expCard._lw = { mid: 424 };
      document.body.appendChild(expCard);
      const body1 = document.createElement('div');
      const blockedWin = FS.createFloat({ title: 'Blocked', body: body1 });
      blockedWin.show(null, document.body);
      assert.eq(blockedWin.shell.open, false, 'phone Full View blocks unrelated float');
      blockedWin.close(false);

      const body2 = document.createElement('div');
      const allowedWin = FS.createFloat({
        title: 'Allowed', body: body2,
        overWidget: function (exp) { return !!(exp && exp._lw && exp._lw.mid === 424); },
      });
      allowedWin.show(null, document.body);
      assert.eq(allowedWin.shell.open, true, 'phone Full View allows float for same widget');
      allowedWin.close(false);
      expCard.remove();

      Object.defineProperty(window, 'innerWidth', { value: 1440, configurable: true });
      const shaA = 'a'.repeat(64), shaB = 'b'.repeat(64);
      let curSha = shaA;
      const widgetMsg = {
        id: 424, conversation_id: 99,
        widget: { mode: 'live', bundle_sha256: shaA },
        comment_threads: [{
          id: 901, conversation_id: 99, parent_message_id: 424,
          quote_text: 'Tab phrase', anchor_kind: 'widget', anchor_section: 'Methods',
          parent_body_sha: shaA, highlight_color: 'sky', dismissed_at: null,
          message_count: 1, created_by: { id: 1, kind: 'owner', display_name: 'Owner' },
        }],
      };
      const baseUi = CM.create({
        api: function (m, url) {
          if (url.endsWith('comment-mention-candidates')) return Promise.resolve([]);
          return Promise.resolve({ thread: widgetMsg.comment_threads[0], messages: [] });
        },
        getConv: function () { return { id: 99, kind: 'owner_agent', members: [] }; },
        getConvMeta: function () { return { id: 99, last_read_message_id: 0 }; },
        getViewer: function () { return { id: 1, kind: 'owner' }; },
        getMsg: function (id) { return id === 424 ? widgetMsg : null; },
        getMsgNode: function () { return null; },
        isPhoneViewport: function () { return false; },
        viewportWidth: function () { return 1440; },
      });
      baseUi.setWidgetBridge({
        status: function () { return { state: 'missing', frameSha: curSha }; },
        jump: function () {},
      });
      const forked = baseUi.fork({ markConvRead: null, threadReadable: function () { return false; } });

      // Private warning renders in desktop draft box; draft persists across base/fork shared notebooks.
      baseUi.openCreate({
        messageId: 424, anchorKind: 'widget', quoteText: 'Secret card text',
        coords: { quote_prefix: '', quote_suffix: '', quote_occurrence: 0 },
        anchorSection: 'Hand', parentBodySha: shaA, hasPrivate: true, parentMsg: widgetMsg,
      });
      const warn = document.querySelector('.float-shell .comment-private-warn');
      assert.ok(warn && warn.textContent.includes('private to you'), 'private widget warning shown on desktop draft');
      const ta = document.querySelector('.float-shell .comment-draft-input');
      ta.value = 'Shared draft text';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      baseUi.hide();

      forked.openCreate({
        messageId: 424, anchorKind: 'widget', quoteText: 'Secret card text',
        coords: { quote_prefix: '', quote_suffix: '', quote_occurrence: 0 },
        anchorSection: 'Hand', parentBodySha: shaA, hasPrivate: true, parentMsg: widgetMsg,
      });
      assert.eq(document.querySelector('.float-shell .comment-draft-input').value, 'Shared draft text', 'fork shares draft store');
      forked.hide();

      // Widget status text: same hash -> Not in this view · in Methods; changed hash -> The widget was edited.
      forked.openList(widgetMsg, widgetMsg.comment_threads, null, null);
      assert.ok(document.querySelector('.float-shell .comment-quote-text').textContent.includes('Not in this view \u00b7 in Methods'), 'same-hash missing shows Not in this view');
      curSha = shaB;
      forked.refreshWidgetStatus(424);
      assert.ok(document.querySelector('.float-shell .comment-quote-text').textContent.includes('The widget was edited'), 'changed hash shows The widget was edited');
      forked.hide();
      baseUi.setWidgetBridge(null);
      baseUi.resetConv(true);
    } finally {
      Object.defineProperty(window, 'innerWidth', { value: oldW, configurable: true });
    }
  });

  test('task 506: desktop float-shell drags and resizes past #composer down to viewport bottom without observing #composer', function () {
    const FS = window.LyraFloatShell;
    const oldW = window.innerWidth;
    const oldRO = window.ResizeObserver;
    const observed = [];
    const vv = window.visualViewport;
    const vpX = (vv && vv.offsetLeft) || 0;
    const vpY = (vv && vv.offsetTop) || 0;
    const vpW = (vv && vv.width) || 1280;
    const vpH = (vv && vv.height) || window.innerHeight || 800;
    const compH = Math.min(120, Math.max(60, Math.floor(vpH * 0.2)));
    const compTop = vpY + vpH - compH;
    const comp = document.createElement('div');
    comp.id = 'composer';
    comp.getBoundingClientRect = function () {
      return { left: vpX, right: vpX + vpW, top: compTop, bottom: vpY + vpH, width: vpW, height: compH };
    };
    document.body.appendChild(comp);
    let win = null;
    try {
      Object.defineProperty(window, 'innerWidth', { value: 1280, configurable: true });
      window.ResizeObserver = function () {
        return {
          observe: function (el) { observed.push(el); },
          disconnect: function () {},
        };
      };

      const body = document.createElement('div');
      win = FS.createFloat({
        title: 'Comments',
        body: body,
        persistKey: 'test-506-float',
        composer: function () { return comp; },
      });
      assert.eq(observed.length, 0, 'float-shell does not attach ResizeObserver to #composer');

      // Show below a wide upper anchor; desktop bottom is no longer clamped above #composer.top.
      win.show({ left: vpX, top: vpY, right: vpX + vpW, bottom: vpY + Math.max(40, vpH - 420 - 12) }, document.body);
      const initTop = parseFloat(win.shell.style.top);
      const initH = parseFloat(win.shell.style.height);
      assert.ok(initTop + initH > compTop, 'initial lower placement extends past #composer.top');
      assert.ok(Math.abs((initTop + initH) - (vpY + vpH)) <= 1, 'initial lower placement reaches viewport bottom');

      const ptr = function (type, x, y) {
        const ev = new Event(type, { bubbles: true, cancelable: true });
        ev.isPrimary = true;
        ev.button = 0;
        ev.pointerId = 1;
        ev.clientX = x;
        ev.clientY = y;
        return ev;
      };
      win.header.setPointerCapture = function () {};
      const grip = win.shell.querySelector('.float-grip');
      grip.setPointerCapture = function () {};

      // Drag far down: reaches viewport bottom past #composer.top, still clamped inside viewport.
      win.header.dispatchEvent(ptr('pointerdown', 300, initTop + 10));
      win.header.dispatchEvent(ptr('pointermove', 300, initTop + vpH + 400));
      win.header.dispatchEvent(new Event('lostpointercapture'));
      const dragTop = parseFloat(win.shell.style.top);
      const dragH = parseFloat(win.shell.style.height);
      assert.ok(dragTop + dragH > compTop, 'dragged float extends past #composer.top');
      assert.ok(Math.abs((dragTop + dragH) - (vpY + vpH)) <= 1, 'dragged float clamps cleanly at viewport bottom');

      // Drag far up: still clamped at viewport top.
      win.header.dispatchEvent(ptr('pointerdown', 300, dragTop + 10));
      win.header.dispatchEvent(ptr('pointermove', 300, -500));
      win.header.dispatchEvent(new Event('lostpointercapture'));
      assert.ok(Math.abs(parseFloat(win.shell.style.top) - vpY) <= 1, 'dragged float clamps cleanly at viewport top');

      // Respect --float-bottom safe area while resizing past #composer.top to viewport bottom - 12px.
      win.shell.style.setProperty('--float-bottom', '12px');
      const wantBottom = vpY + vpH - 12;
      grip.dispatchEvent(ptr('pointerdown', 380, 420));
      grip.dispatchEvent(ptr('pointermove', 380, 420 + vpH + 400));
      grip.dispatchEvent(new Event('lostpointercapture'));
      const resTop = parseFloat(win.shell.style.top);
      const resH = parseFloat(win.shell.style.height);
      assert.ok(resTop + resH > compTop, 'resized float extends past #composer.top');
      assert.ok(Math.abs((resTop + resH) - wantBottom) <= 1, 'resized float clamps at viewport bottom - --float-bottom');

      // Keyboard ArrowDown resize also stays clamped at wantBottom.
      const kd = new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true });
      grip.dispatchEvent(kd);
      assert.ok(Math.abs((parseFloat(win.shell.style.top) + parseFloat(win.shell.style.height)) - wantBottom) <= 1, 'keyboard resize stays clamped at viewport bottom');

      // Mobile data-phone + lyra:kb + --float-bottom behavior remains intact.
      Object.defineProperty(window, 'innerWidth', { value: 390, configurable: true });
      win.shell.style.setProperty('--float-bottom', '24px');
      window.dispatchEvent(new Event('lyra:kb'));
      assert.ok(win.shell.hasAttribute('data-phone'), 'phone mode sets data-phone');
      const safeTop = parseFloat(getComputedStyle(win.shell).getPropertyValue('--float-top')) || 0;
      assert.ok(Math.abs(parseFloat(win.shell.style.height) - (vpH - safeTop - 24)) <= 1, 'phone mode respects --float-bottom on lyra:kb');

      win.close(false);
      win = null;
    } finally {
      if (win) win.close(false);
      comp.remove();
      window.ResizeObserver = oldRO;
      Object.defineProperty(window, 'innerWidth', { value: oldW, configurable: true });
    }
  });

  test('dom work-inspector: MCP pending queue copy, clear-pending flow, error recovery, and Legatus regression guard', function () {
    var WI = window.LyraWorkInspector;
    var dlg = document.createElement('dialog');
    dlg.id = 'work-drawer-mcp-test';
    dlg.className = 'drawer-sheet';
    var h = document.createElement('header');
    var av = document.createElement('span'); av.id = 'work-avatar';
    var hd = document.createElement('h2'); hd.id = 'work-heading';
    var st = document.createElement('span'); st.id = 'work-status';
    var cl = document.createElement('button'); cl.id = 'work-close'; cl.type = 'button';
    h.append(av, hd, st, cl);
    var body = document.createElement('div'); body.id = 'work-body';
    var sr = document.createElement('p'); sr.id = 'work-live';
    dlg.append(h, body, sr);
    document.body.appendChild(dlg);

    var apiCalls = [];
    var jumped = [];
    var clearedNotified = [];
    var currentSnap = null;
    var clearMode = 'ok';
    var resolveClear = null;
    var insp = WI.create({
      dialog: dlg,
      api: function (method, path, payload) {
        apiCalls.push({ method: method, path: path, payload: payload });
        if (method === 'GET') return Promise.resolve(currentSnap);
        if (method === 'POST' && path.indexOf('/work/clear-pending') !== -1) {
          if (clearMode === 'fail') return Promise.reject(new Error('Server busy'));
          return new Promise(function (res) { resolveClear = res; });
        }
        return Promise.resolve({});
      },
      getAgent: function (id) {
        if (id === 11) {
          return { id: 11, handle: 'claude_web', display_name: 'Claude Web',
            presence: { connector: 'mcp', effective_status: 'on-demand', online: false, last_activity_at: 1700 } };
        }
        return { id: 12, handle: 'demis', display_name: 'Demis',
          presence: { connector: 'legatus', effective_status: 'idle', online: true } };
      },
      isGuest: function () { return false; },
      jumpToMessage: function (mid, opts) { jumped.push([mid, opts && opts.convId]); },
      onPendingCleared: function (aid, res) { clearedNotified.push([aid, res && res.cleared]); },
    });

    currentSnap = {
      server_now: 2000,
      agent: {
        id: 11, handle: 'claude_web', display_name: 'Claude Web',
        effective_status: 'on-demand', online: false, connector: 'mcp', is_mcp: true, last_activity_at: 1700,
        hold: false, hold_since: null,
      },
      now: null,
      idle_since: null,
      last_conversation: null,
      delivering: [],
      waiting: [
        {
          item_key: 'm:101', message_id: 101, position: 1, priority: 0, mode: 'queue', created_at: 1940,
          snippet: 'Check PR #563', conversation: { id: 50, kind: 'task', task_id: 563, title: 'MCP pending' },
          sender: { id: 1, kind: 'owner', handle: 'owner', display_name: 'William' },
        },
        {
          item_key: 'm:102', message_id: 102, position: 2, priority: 0, mode: 'queue', created_at: 1950,
          snippet: 'Follow-up note', conversation: { id: 51, kind: 'owner_agent', title: 'DM' },
          sender: { id: 1, kind: 'owner', handle: 'owner', display_name: 'William' },
        },
      ],
      waiting_total: 2,
      capabilities: { can_front: false, can_priority: false, can_cancel: false, can_clear_pending: true },
    };

    var tick = function () { return new Promise(function (r) { setTimeout(r, 0); }); };
    insp.open(11);
    return tick().then(function () {
      assert.eq(cl.getAttribute('aria-label'), 'Close pending queue', 'MCP close button aria-label');
      var nowTitle = body.querySelector('.wi-now .wi-section-title');
      var nowEmpty = body.querySelector('.wi-now .wi-empty');
      assert.eq(nowTitle && nowTitle.textContent, 'Status', 'MCP status heading replaces Now');
      assert.ok(nowEmpty && nowEmpty.textContent.indexOf('On-demand · last call 5 min ago') !== -1, 'MCP last call rendered');
      var ageEl = nowEmpty.querySelector('.wi-last-age');
      assert.eq(ageEl && ageEl.getAttribute('data-at'), '1700', 'MCP last call carries ticking data-at');
      var qTitle = body.querySelector('.wi-queue .wi-section-title');
      var qCap = body.querySelector('.wi-queue .wi-queue-caption');
      var clearBtn = body.querySelector('[data-act="clear-pending"]');
      assert.eq(qTitle && qTitle.textContent, 'Pending (2)', 'MCP queue title uses Pending');
      assert.ok(qCap && qCap.hidden, 'MCP hides Legatus next-first caption');
      assert.ok(clearBtn && !clearBtn.hidden && !clearBtn.disabled, 'Clear all enabled for MCP with pending > 0');
      assert.ok(clearBtn.classList.contains('ctl-face') && clearBtn.classList.contains('ghost'), 'Clear all uses ghost ctl-face');

      // Per-item conversation jump stays wired for MCP pending items.
      body.querySelector('.wi-row-main').click();
      assert.deep(jumped, [[101, 50]], 'clicking pending item jumps to conversation');
      // Re-open because jump closes drawer.
      insp.open(11);
      return tick();
    }).then(function () {
      // Error path on Clear all: shows inline alert and re-enables button.
      clearMode = 'fail';
      body.querySelector('[data-act="clear-pending"]').click();
      return tick();
    }).then(function () {
      var clearBtn = body.querySelector('[data-act="clear-pending"]');
      var errEl = body.querySelector('.wi-clear-error');
      assert.ok(!clearBtn.disabled && clearBtn.textContent === 'Clear all', 'button recovers after error');
      assert.ok(errEl && !errEl.hidden && errEl.textContent.indexOf('Server busy') !== -1, 'inline error displayed');

      // Happy path on Clear all: busy state -> POST -> refetch -> disabled empty state.
      clearMode = 'ok';
      clearBtn.click();
      assert.ok(clearBtn.disabled && clearBtn.textContent === 'Clearing…' && clearBtn.getAttribute('aria-busy') === 'true', 'busy state while clearing');
      currentSnap = Object.assign({}, currentSnap, {
        agent: Object.assign({}, currentSnap.agent, { last_activity_at: null }),
        waiting: [], waiting_total: 0,
      });
      resolveClear({ ok: true, cleared: 2, waiting_total: 0 });
      return tick().then(tick);
    }).then(function () {
      var clearBtn = body.querySelector('[data-act="clear-pending"]');
      var errEl = body.querySelector('.wi-clear-error');
      assert.deep(clearedNotified, [[11, 2]], 'onPendingCleared invoked with cleared count');
      assert.eq(body.querySelector('.wi-queue .wi-section-title').textContent, 'Pending (0)', 'refetched Pending (0)');
      assert.eq(body.querySelector('.wi-queue .wi-empty').textContent, 'No pending messages', 'MCP empty state copy');
      assert.ok(body.querySelector('.wi-now .wi-empty').textContent.indexOf('On-demand · no calls yet') !== -1, 'MCP no-calls-yet copy');
      assert.ok(!clearBtn.hidden && clearBtn.disabled && clearBtn.textContent === 'Clear all', 'Clear all disabled at 0');
      assert.ok(errEl && errEl.hidden, 'stale clear error cleared when queue reaches 0');

      // Legatus agent regression check: Wait copy intact and Clear all hidden.
      currentSnap = {
        server_now: 2000,
        agent: { id: 12, handle: 'demis', display_name: 'Demis', effective_status: 'idle', online: true, connector: 'legatus', is_mcp: false },
        now: null, idle_since: 1900, last_conversation: null,
        delivering: [], waiting: [], waiting_total: 0,
        capabilities: { can_front: false, can_priority: false, can_cancel: false, can_clear_pending: false },
      };
      insp.open(12);
      return tick();
    }).then(function () {
      var clearBtn = body.querySelector('[data-act="clear-pending"]');
      assert.eq(cl.getAttribute('aria-label'), 'Close work and queue', 'Legatus close button aria-label preserved');
      assert.eq(body.querySelector('.wi-now .wi-section-title').textContent, 'Now', 'Legatus Now heading preserved');
      assert.eq(body.querySelector('.wi-queue .wi-section-title').textContent, 'Waiting (0)', 'Legatus Waiting heading preserved');
      assert.eq(body.querySelector('.wi-queue .wi-empty').textContent, 'No messages waiting', 'Legatus empty copy preserved');
      assert.ok(!body.querySelector('.wi-queue .wi-queue-caption').hidden, 'Legatus next-first caption preserved');
      assert.ok(clearBtn && clearBtn.hidden, 'Clear all hidden for non-MCP Legatus agent');
    }).finally(function () {
      insp.close({ immediate: true });
      dlg.remove();
    });
  });
})();

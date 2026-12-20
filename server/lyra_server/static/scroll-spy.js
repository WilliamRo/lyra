// Lyra scroll-spy.js: the scroll-spy rail shared by the stacked Senate and Guests pages (Task #323).
// Lazy: it ships in the `senate` and `guest-admin` bundles, ahead of the module that uses it.
//
//   LyraScrollSpy.create(pane, body, nav) -> spy
//     spy.set(links)       links: [{ a, sec, target? }] in page order (a: the nav link, sec: its section,
//                          target: the element spy.go() focuses, by default the link itself)
//     spy.go(link, opts)   scroll a section to the landing line; opts.focus moves focus to link.target
//     spy.sync()           size the end spacer and mark the current link again (after a render)
//     spy.reset()          forget the links (sign-out)
//
// The landing line is where the first section sits before any scrolling: under the pane's padding on a desktop,
// under the sticky chip bar on a phone. The last section whose top has reached that line is current, and its
// link carries aria-current="location". A spacer after the last section is sized so that every section, however
// short, can reach the line: a link always lands on its own section, so no "picked" state is kept.
(function (root) {
  'use strict';

  var KEYS = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1, Home: 'first', End: 'last' };

  // An element's top inside the pane's scrolled content. offsetTop ignores both the scroll position and a
  // transform on an ancestor (the desktop viewport zoom), which getBoundingClientRect() does not.
  function absTop(el) {
    var y = 0;
    for (var n = el; n; n = n.offsetParent) y += n.offsetTop;
    return y;
  }

  function create(pane, body, nav, opts) {
    var doc = root.document;
    var stickyNav = !!(opts && opts.stickyNav);
    var spy = { links: [], current: null };
    var spacer = doc.createElement('div');
    var frame = 0;
    var pending = 0;
    var observer = null;
    var mut = null;
    var landing = null;
    spacer.className = 'gov-spacer';
    spacer.setAttribute('aria-hidden', 'true');

    function isStackedSticky() {
      return stickyNav
        && !!(root.matchMedia && root.matchMedia('(max-width: 959px)').matches)
        && !!nav && nav.getClientRects().length > 0;
    }
    function syncNavVar() {
      if (!stickyNav) return;
      if (isStackedSticky()) pane.style.setProperty('--gov-nav-h', (Math.ceil(nav.getBoundingClientRect().height) + 8) + 'px');
      else pane.style.removeProperty('--gov-nav-h');
    }
    function topOf(el) { return absTop(el) - absTop(pane); }
    function land() {
      if (isStackedSticky()) return Math.ceil(nav.getBoundingClientRect().height) + 8;
      return spy.links.length ? topOf(spy.links[0].sec) : 0;
    }

    function cancelLanding() {
      if (!landing) return;
      clearTimeout(landing.timer);
      landing = null;
    }

    function cancelByUser() {
      if (!landing) return;
      var stop = !landing.settled;
      cancelLanding();
      if (stop) pane.scrollTo({ top: pane.scrollTop, behavior: 'auto' });
    }

    function targetFor(link) {
      if (spy.links.length && link === spy.links[0]) return 0;
      return Math.max(0, topOf(link.sec) - land());
    }

    function maxScroll() {
      return Math.max(0, pane.scrollHeight - pane.clientHeight);
    }

    function armSettle(ms) {
      if (!landing) return;
      clearTimeout(landing.timer);
      landing.timer = root.setTimeout(checkLanding, ms);
    }

    function checkLanding() {
      if (!landing) return;
      if (Date.now() > landing.deadline || !pane.clientHeight || spy.links.indexOf(landing.link) < 0) {
        cancelLanding();
        return;
      }
      size();
      var want = Math.min(targetFor(landing.link), maxScroll());
      var layoutShifted = landing.shifted || Math.abs(want - landing.want) >= 1;
      if (Math.abs(pane.scrollTop - want) < 4) {
        if (!landing.settled) {
          landing.want = want;
          landing.settled = true;
          landing.shifted = false;
          mark();
          armSettle(350);
        } else {
          cancelLanding();
        }
      } else if (layoutShifted) {
        landing.want = want;
        landing.settled = false;
        landing.shifted = false;
        pane.scrollTo({ top: want, behavior: 'auto' });
        landing.lastScrollTop = pane.scrollTop;
        mark();
        armSettle(260);
      } else {
        cancelLanding();
      }
    }

    function keepInView(a) {
      if (!a) return;
      if (nav.scrollHeight > nav.clientHeight + 1) {
        var nr = nav.getBoundingClientRect(), vr = a.getBoundingClientRect();
        if (vr.top < nr.top) nav.scrollTop -= nr.top - vr.top + 8;
        else if (vr.bottom > nr.bottom) nav.scrollTop += vr.bottom - nr.bottom + 8;
      }
      var list = a.parentNode;
      if (list && list.scrollWidth > list.clientWidth + 1) {
        var lr = list.getBoundingClientRect(), ar = a.getBoundingClientRect();
        if (ar.left < lr.left) list.scrollLeft -= lr.left - ar.left + 12;
        else if (ar.right > lr.right) list.scrollLeft += ar.right - lr.right + 12;
      }
    }

    function size() {
      var n = spy.links.length;
      if (!n || !pane.clientHeight) return;
      syncNavVar();
      if (body.lastElementChild !== spacer) body.append(spacer);
      var need = Math.ceil(topOf(spy.links[n - 1].sec) - land() + pane.clientHeight - topOf(spacer));
      var h = Math.max(0, need) + 'px';
      if (spacer.style.height !== h) spacer.style.height = h;
    }

    function mark() {
      if (!spy.links.length || !pane.clientHeight) return;
      var y = pane.scrollTop + land() + 2;
      var cur = spy.links[0];
      spy.links.forEach(function (l) { if (topOf(l.sec) <= y) cur = l; });
      spy.links.forEach(function (l) {
        if (l === cur) l.a.setAttribute('aria-current', 'location');
        else l.a.removeAttribute('aria-current');
      });
      // On the phone bar a newly current chip scrolls into view. Only on a change: a refresh re-marks the same
      // section and must not pull back a bar the reader is swiping through.
      var changed = spy.current !== cur;
      spy.current = cur;
      if (changed) keepInView(cur.a);
    }

    spy.sync = function () {
      if (landing && landing.settled && Math.abs(pane.scrollTop - landing.want) >= 4) cancelLanding();
      syncNavVar();
      size();
      if (landing) {
        if (Date.now() > landing.deadline || !pane.clientHeight || spy.links.indexOf(landing.link) < 0) {
          cancelLanding();
        } else {
          var fresh = Math.min(targetFor(landing.link), maxScroll());
          if (Math.abs(fresh - landing.want) >= 1) {
            var snap = landing.settled || landing.instant;
            landing.shifted = true;
            landing.want = fresh;
            landing.settled = false;
            pane.scrollTo({ top: fresh, behavior: snap ? 'auto' : 'smooth' });
            landing.lastScrollTop = pane.scrollTop;
            armSettle(180);
          }
        }
      }
      mark();
    };

    spy.set = function (links) {
      spy.links = links || [];
      if (observer) {
        observer.disconnect();
        observer.observe(pane);
        if (stickyNav && nav) observer.observe(nav);
        spy.links.forEach(function (l) { observer.observe(l.sec); });
      }
      if (mut) {
        mut.disconnect();
        if (spy.links.length) {
          mut.observe(spy.links[spy.links.length - 1].sec, {
            childList: true,
            subtree: true,
            characterData: true,
            attributes: true,
            attributeFilter: ['hidden', 'class', 'style'],
          });
        }
      }
      spy.sync();
    };

    spy.go = function (link, opts) {
      if (!link) return;
      cancelLanding();
      syncNavVar();
      size();
      var instant = (opts && opts.instant) || (root.matchMedia && root.matchMedia('(prefers-reduced-motion: reduce)').matches);
      var want = Math.min(targetFor(link), maxScroll());
      landing = { link: link, want: want, instant: !!instant, lastScrollTop: pane.scrollTop, moved: false, shifted: false, startedAt: Date.now(), settled: false, timer: 0, deadline: Date.now() + 2500 };
      pane.scrollTo({ top: want, behavior: instant ? 'auto' : 'smooth' });
      if (instant) { landing.lastScrollTop = pane.scrollTop; landing.settled = true; }
      if (opts && opts.focus) (link.target || link.a).focus({ preventScroll: true });
      armSettle(instant ? 220 : 350);
      mark();
    };

    spy.reset = function () {
      cancelLanding();
      if (observer) observer.disconnect();
      if (mut) mut.disconnect();
      if (stickyNav) pane.style.removeProperty('--gov-nav-h');
      spy.links.forEach(function (l) { l.a.removeAttribute('aria-current'); });
      spy.links = [];
      spy.current = null;
      spacer.remove();
    };

    pane.addEventListener('wheel', cancelByUser, { passive: true });
    pane.addEventListener('touchstart', cancelByUser, { passive: true });
    pane.addEventListener('pointerdown', cancelByUser, { passive: true });
    pane.addEventListener('keydown', function (ev) {
      if (ev.defaultPrevented) return;
      if (/^(Arrow(Up|Down)|Page(Up|Down)|Home|End| )$/.test(ev.key)) cancelByUser();
    });
    pane.addEventListener('scrollend', function () {
      if (landing && (landing.moved || Date.now() - landing.startedAt >= 120)) checkLanding();
    });
    pane.addEventListener('scroll', function () {
      if (landing) {
        var st = pane.scrollTop;
        var goal = landing.want;
        if ((landing.settled && Math.abs(st - goal) >= 4)
            || (!landing.settled && Math.abs(st - goal) > Math.abs(landing.lastScrollTop - goal) + 4)) {
          cancelLanding();
        } else {
          if (st !== landing.lastScrollTop) landing.moved = true;
          landing.lastScrollTop = st;
          if (Math.abs(st - goal) < 2) landing.settled = true;
          armSettle(180);
        }
      }
      if (frame) return;
      frame = root.requestAnimationFrame(function () { frame = 0; mark(); });
    }, { passive: true });
    // A section that grows or shrinks (a late render, a pager, an opened form) moves the ones after it. The spacer
    // is resized on the next frame, never inside the observer's own delivery: a scrollbar that appears there would
    // resize the pane again in the same frame and raise a "ResizeObserver loop" error.
    function later() {
      if (!pending) pending = root.requestAnimationFrame(function () { pending = 0; spy.sync(); });
    }
    if (typeof root.ResizeObserver === 'function') observer = new root.ResizeObserver(later);
    else root.addEventListener('resize', later);
    // Keep .gov-spacer updated in the microtask when the last section changes height so a 1-frame scrollHeight
    // balloon does not shift targets between hit-testing and a click.
    if (typeof root.MutationObserver === 'function') mut = new root.MutationObserver(size);

    // Tab never moves focus on this board: the arrows step along the links, Enter follows one.
    nav.addEventListener('keydown', function (ev) {
      var step = KEYS[ev.key];
      if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
      var at = spy.links.findIndex(function (l) { return l.a === ev.target; });
      if (at < 0) return;
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); ev.target.click(); return; }
      if (step === undefined) return;
      var n = spy.links.length;
      var next = step === 'first' ? 0 : step === 'last' ? n - 1 : (at + step + n) % n;
      ev.preventDefault();
      var a = spy.links[next].a;
      a.focus({ preventScroll: true });
      keepInView(a);
    });

    return spy;
  }

  root.LyraScrollSpy = { create: create };
})(window);

// Task #259 C: the tabs of one browser profile share one event stream, and it sleeps while every tab is hidden.
// Lazy (loaded after first paint) and only where navigator.locks and BroadcastChannel exist; otherwise every tab
// keeps its own stream as before. A classic script: it drives app.js through its globals (S, connectEvents,
// stopEvents, sseEvent, setConn, startResync).
//
//   - Leader: the tab holding the Web Lock "lyra-sse:<principal id>" keeps its EventSource and relays every frame
//     (with its id and the previous id) on the BroadcastChannel of the same name, plus a heartbeat every 10 s.
//   - Followers close their own stream and feed relayed frames into sseEvent(); a relay whose previous id is past
//     their cursor means frames were missed, so they reload (startResync). They queue for the lock. A relayed
//     signed-out is applied whatever its id (EventSource gives it the previous frame's).
//   - Liveness (Task #330): every relayed frame (ticks too) counts as the leader's beat and says live, so throttled
//     timers in a hidden leader starve nobody. A joining follower keeps its dot until the leader answers or the
//     answer window passes; one that hears nothing for the app's watchdog span (60 s for a guest) shows offline.
//   - Failover: a closing leader releases the lock and the next tab takes it at once, reconnecting with resume=2
//     from its own cursor. A leader that freezes releases first; a visible follower that hears nothing for the
//     watchdog span (30 s, 60 s for a guest), or gets no answer within 7 s to the vis it posts on joining or on
//     becoming visible (so a leader busy for a moment keeps the stream), takes the lock with steal: true, and a
//     leader whose lock was stolen becomes a follower. Failed lock requests retry after 250 ms.
//   - Wake: a leader becoming visible drops a stream that has been silent past the watchdog at once, and one
//     waiting out a reconnect backoff reconnects at once.
//   - Sleep: tabs report visibility to the leader. With no tab visible for 60 s the leader closes its stream but
//     keeps the lock (no watchdog runs, no banner shows); the first tab to become visible wakes it, and it
//     reconnects with resume=2, or, with no network, shows offline and waits for 'online'. Browser notifications
//     that are on and allowed keep the stream awake.
//   - Teardown (Task #278): a pagehide that does not keep the page for back/forward stops sharing for good. An
//     unloading document's lock requests fail at once (WebKit: AbortError, then InvalidStateError), and retrying
//     them in a loop stalled Safari reloads. A late grant to a stopped document is returned unused.
(function (root) {
  'use strict';

  function start(pid, ms) {
    const t = Object.assign({ beat: 10000, steal: 0, answer: 7000, retry: 250, sleep: 60000, check: 5000, stale: 0 },
      ms || root.LYRA_SSE_SHARE_MS);
    const span = () => WATCHDOG_MS * (isGuest() ? 2 : 1);    // the app's watchdog: 30 s, 60 s for a guest
    const stale = () => t.stale || span();
    const takeAfter = () => t.steal || span();
    const name = 'lyra-sse:' + pid;
    const tab = Math.random().toString(36).slice(2);
    const ch = new BroadcastChannel(name);
    const tabs = new Map();                  // leader: tab id -> visible
    let leading = false, release = null, queued = null, prev = null, up = false, sleeping = false;
    let heard = Date.now(), awaiting = false, askTimer = 0, beatAt = 0, hiddenSince = null, stopped = false;

    const visible = () => document.visibilityState !== 'hidden';
    const post = (m) => { if (!stopped) ch.postMessage(m); };
    const notifying = () => !!(S.view && S.view.notify) && !!root.Notification && Notification.permission === 'granted';
    const status = () => post({ k: 'st', up, sleeping });
    const unqueue = () => { if (queued) { queued.abort(); queued = null; } };

    // Open the shared stream; with no network, show offline on the slow backoff instead, and app.js's 'online'
    // wake opens it (Task #330).
    function open() {
      if (navigator.onLine !== false) return connectEvents();
      S.conn.wasDown = true;
      if (S.conn.downSince == null) S.conn.downSince = Date.now();
      planReconnect();                           // sets retryAt before lostNow() paints the countdown
      lostNow();                                 // offline here, and st { up: false } to the followers
    }

    function lead() {
      leading = true;
      api.following = false;
      unqueue();
      tabs.clear();
      if (!S.es && !sleeping) open();            // a promoted follower opens its own stream from its cursor
      up = !!S.es && S.es.readyState === 1;      // a boot stream may have opened before sharing started
      post({ k: 'who' });                        // every other tab reports whether it is visible
      status();
      return new Promise((res) => { release = res; });
    }

    function follow() {
      leading = false;
      release = null;
      api.following = true;
      sleeping = false;
      stopEvents();                              // the dot keeps its state until the leader answers (Task #330)
      heard = Date.now();
      ask();
    }

    // A visible follower's vis is a question: a live leader (even a sleeping one, or one whose own stream is down)
    // answers at once with st. No answer within t.answer means a frozen or gone leader: say offline, take over.
    function ask() {
      clearTimeout(askTimer);
      awaiting = visible();
      if (awaiting) {
        askTimer = setTimeout(() => {
          if (stopped || !api.following || !visible() || !awaiting) return;
          setConn(false);
          take();
        }, t.answer);
      }
      post({ k: 'vis', tab, vis: visible() });
    }

    function take() {
      heard = Date.now();
      awaiting = false;
      claim(true);                               // the leader went quiet (frozen or gone): take over
    }

    // Queue for the lock (or take it with steal). A request this tab cancels on purpose ends quietly; a lock
    // taken from this tab makes it follow and queue again.
    function claim(steal) {
      if (stopped) return;
      let ctl = null;
      if (!steal) { unqueue(); ctl = queued = new AbortController(); }
      // A granted request leaves the queue first, so lead() cancels only another pending one.
      const granted = () => {
        if (queued === ctl) queued = null;
        return stopped ? null : lead();          // returning at once releases the lock again
      };
      navigator.locks.request(name, steal ? { steal: true } : { signal: ctl.signal }, granted).catch(() => {
        if (stopped || (ctl && ctl.signal.aborted)) return;
        if (leading) follow();
        setTimeout(() => claim(false), t.retry);  // never a tight loop, whatever the rejection
      });
    }

    function sleepOrWake() {
      if (!leading) return;
      if (visible() || [...tabs.values()].some(Boolean) || notifying()) {
        hiddenSince = null;
        if (sleeping) { sleeping = false; open(); status(); }
        return;
      }
      if (hiddenSince == null) hiddenSince = Date.now();
      if (!sleeping && Date.now() - hiddenSince >= t.sleep) {
        sleeping = true;
        stopEvents();                            // the stream closes; the lock stays here
        status();
      }
    }

    ch.onmessage = ({ data: m }) => {
      if (!m || stopped) return;
      if (leading) {
        if (m.k === 'vis') { tabs.set(m.tab, m.vis); sleepOrWake(); status(); }
        else if (m.k === 'bye') { tabs.delete(m.tab); sleepOrWake(); }
        return;
      }
      if (m.k === 'vis' || m.k === 'bye') return;   // another follower: not a sign of a live leader
      heard = Date.now();
      awaiting = false;
      if (m.k === 'who') {
        post({ k: 'vis', tab, vis: visible() });
      } else if (m.k === 'st' || m.k === 'hb') {
        setConn(m.up || m.sleeping);
      } else if (m.k === 'ev') {
        // EventSource carries the last numbered ID forward on unnumbered pokes.
        if (m.t === 'signed-out' || (m.t.startsWith('screen_') && m.t !== 'screen_draft')) {
          return sseEvent(m.t, { lastEventId: m.id, data: m.data });
        }
        if (!S.conn.up) setConn(true);                                  // a relayed frame: the leader is live
        const mine = Number(S.seenEventId || S.lastEventId || 0);
        if (m.id && Number(m.id) <= mine) return;                       // already applied
        if (m.prev && mine && Number(m.prev) > mine) startResync(null);   // frames were missed: reload
        sseEvent(m.t, { lastEventId: m.id, data: m.data });
      }
    };

    const onVis = () => {
      if (!leading) return ask();
      // Waking after a suspension: a stream silent past the watchdog is dropped now, not at the next 5 s check.
      if (visible() && S.es && Date.now() - S.conn.lastBeat > WATCHDOG_MS * (isGuest() ? 2 : 1)) dropConnection(S.es);
      else if (visible()) wake();                // waiting out a backoff: reconnect now (app.js decides)
      sleepOrWake();
    };
    const onFreeze = () => {
      unqueue();
      if (!leading) return;
      if (release) release();                    // a frozen tab must not hold the stream
      leading = false;
      release = null;
      stopEvents();
    };
    const onResume = () => { if (!leading && !api.following) { follow(); claim(false); } };
    // A page kept for back/forward only leaves the visibility map; any other pagehide ends sharing here.
    const onHide = (ev) => { if (ev && ev.persisted) post({ k: 'bye', tab }); else api.stop(); };
    document.addEventListener('visibilitychange', onVis);
    document.addEventListener('freeze', onFreeze);
    document.addEventListener('resume', onResume);
    root.addEventListener('pagehide', onHide);

    const timer = setInterval(() => {
      if (leading) {
        if (Date.now() - beatAt >= t.beat) { beatAt = Date.now(); post({ k: 'hb', up, sleeping }); }
        sleepOrWake();
      } else if (api.following) {
        // No relay, status or beat for the watchdog span: nothing is flowing, so the dot must not stay green.
        if (Date.now() - heard > stale()) setConn(false);
        if (visible() && Date.now() - heard > takeAfter()) take();
      }
    }, Math.min(t.beat, t.check));

    const api = {
      following: false,
      // The leader's stream frames and connection state, from app.js.
      relay(type, ev) {
        if (!leading) return;
        post({ k: 'ev', t: type, id: ev.lastEventId || '', data: ev.data, prev });
        beatAt = Date.now();                     // the frame is the beat (Task #330)
        if (ev.lastEventId) prev = ev.lastEventId;
      },
      state(isUp) { up = isUp; if (leading) status(); },
      isLeader: () => leading,
      isSleeping: () => sleeping,
      ms: t,                                     // the timings and the follower's offline span (read by tests)
      staleMs: stale,
      stealMs: takeAfter,
      stop() {
        if (stopped) return;
        post({ k: 'bye', tab });
        stopped = true;
        clearInterval(timer);
        clearTimeout(askTimer);
        unqueue();
        if (release) release();
        release = null;
        leading = false;
        api.following = false;
        ch.close();
        document.removeEventListener('visibilitychange', onVis);
        document.removeEventListener('freeze', onFreeze);
        document.removeEventListener('resume', onResume);
        root.removeEventListener('pagehide', onHide);
      },
    };

    // A free lock makes this tab the leader (it keeps the stream it opened at boot); a held one makes it a follower.
    navigator.locks.request(name, { ifAvailable: true }, (lock) => {
      if (stopped) return null;
      if (lock) return lead();
      follow();
      claim(false);
      return null;
    }).catch(() => { if (!stopped && leading) { follow(); claim(false); } });
    return api;
  }

  root.LyraSseShare = { start };
})(typeof window !== 'undefined' ? window : globalThis);

// Task #259 C: the tabs of one browser profile share one event stream, and it sleeps while every tab is hidden.
// Lazy (loaded after first paint) and only where navigator.locks and BroadcastChannel exist; otherwise every tab
// keeps its own stream as before. A classic script: it drives app.js through its globals (S, connectEvents,
// stopEvents, sseEvent, setConn, startResync).
//
//   - Leader: the tab holding the Web Lock "lyra-sse:<principal id>" keeps its EventSource and relays every frame
//     (with its id and the previous id) on the BroadcastChannel of the same name, plus a heartbeat every 10 s.
//   - Followers close their own stream and feed relayed frames into sseEvent(); a relay whose previous id is past
//     their cursor means frames were missed, so they reload (startResync). They queue for the lock.
//   - Failover: a closing leader releases the lock and the next tab takes it at once, reconnecting with resume=2
//     from its own cursor. A leader that freezes releases first; a visible follower that hears nothing for 30 s
//     takes the lock with steal: true, and a leader whose lock was stolen becomes a follower.
//   - Sleep: tabs report visibility to the leader. With no tab visible for 60 s the leader closes its stream but
//     keeps the lock (no watchdog runs, no banner shows); the first tab to become visible wakes it, and it
//     reconnects with resume=2. Browser notifications that are on and allowed keep the stream awake.
(function (root) {
  'use strict';

  function start(pid, ms) {
    const t = Object.assign({ beat: 10000, steal: 30000, sleep: 60000, check: 5000 }, ms || root.LYRA_SSE_SHARE_MS);
    const name = 'lyra-sse:' + pid;
    const tab = Math.random().toString(36).slice(2);
    const ch = new BroadcastChannel(name);
    const tabs = new Map();                  // leader: tab id -> visible
    let leading = false, release = null, queued = null, prev = null, up = false, sleeping = false;
    let heard = Date.now(), beatAt = 0, hiddenSince = null, stopped = false;

    const visible = () => document.visibilityState !== 'hidden';
    const post = (m) => { if (!stopped) ch.postMessage(m); };
    const notifying = () => !!(S.view && S.view.notify) && !!root.Notification && Notification.permission === 'granted';
    const status = () => post({ k: 'st', up, sleeping });
    const unqueue = () => { if (queued) { queued.abort(); queued = null; } };

    function lead() {
      leading = true;
      api.following = false;
      unqueue();
      tabs.clear();
      if (!S.es && !sleeping) connectEvents();   // a promoted follower opens its own stream from its cursor
      post({ k: 'who' });                        // every other tab reports whether it is visible
      status();
      return new Promise((res) => { release = res; });
    }

    function follow() {
      leading = false;
      release = null;
      api.following = true;
      sleeping = false;
      stopEvents();
      heard = Date.now();
      post({ k: 'vis', tab, vis: visible() });
    }

    // Queue for the lock (or take it with steal). A request this tab cancels on purpose ends quietly; a lock
    // taken from this tab makes it follow and queue again.
    function claim(steal) {
      let ctl = null;
      if (!steal) { unqueue(); ctl = queued = new AbortController(); }
      // A granted request leaves the queue first, so lead() cancels only another pending one.
      const granted = () => { if (queued === ctl) queued = null; return lead(); };
      navigator.locks.request(name, steal ? { steal: true } : { signal: ctl.signal }, granted).catch(() => {
        if (stopped || (ctl && ctl.signal.aborted)) return;
        if (leading) follow();
        claim(false);
      });
    }

    function sleepOrWake() {
      if (!leading) return;
      if (visible() || [...tabs.values()].some(Boolean) || notifying()) {
        hiddenSince = null;
        if (sleeping) { sleeping = false; connectEvents(); status(); }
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
      heard = Date.now();
      if (m.k === 'who') {
        post({ k: 'vis', tab, vis: visible() });
      } else if (m.k === 'st' || m.k === 'hb') {
        setConn(m.up || m.sleeping);
      } else if (m.k === 'ev') {
        const mine = Number(S.seenEventId || S.lastEventId || 0);
        if (m.id && Number(m.id) <= mine) return;                       // already applied
        if (m.prev && mine && Number(m.prev) > mine) startResync(null);   // frames were missed: reload
        sseEvent(m.t, { lastEventId: m.id, data: m.data });
      }
    };

    const onVis = () => { if (leading) sleepOrWake(); else post({ k: 'vis', tab, vis: visible() }); };
    const onFreeze = () => {
      unqueue();
      if (!leading) return;
      if (release) release();                    // a frozen tab must not hold the stream
      leading = false;
      release = null;
      stopEvents();
    };
    const onResume = () => { if (!leading && !api.following) { follow(); claim(false); } };
    const onHide = () => post({ k: 'bye', tab });
    document.addEventListener('visibilitychange', onVis);
    document.addEventListener('freeze', onFreeze);
    document.addEventListener('resume', onResume);
    root.addEventListener('pagehide', onHide);

    const timer = setInterval(() => {
      if (leading) {
        if (Date.now() - beatAt >= t.beat) { beatAt = Date.now(); post({ k: 'hb', up, sleeping }); }
        sleepOrWake();
      } else if (api.following && visible() && Date.now() - heard > t.steal) {
        heard = Date.now();
        claim(true);                             // the leader went quiet (frozen or gone): take over
      }
    }, Math.min(t.beat, t.check));

    const api = {
      following: false,
      // The leader's stream frames and connection state, from app.js.
      relay(type, ev) {
        if (!leading) return;
        post({ k: 'ev', t: type, id: ev.lastEventId || '', data: ev.data, prev });
        if (ev.lastEventId) prev = ev.lastEventId;
      },
      state(isUp) { up = isUp; if (leading) status(); },
      isLeader: () => leading,
      isSleeping: () => sleeping,
      stop() {
        if (stopped) return;
        post({ k: 'bye', tab });
        stopped = true;
        clearInterval(timer);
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
      if (lock) return lead();
      follow();
      claim(false);
      return null;
    }).catch(() => { if (!stopped && leading) { follow(); claim(false); } });
    return api;
  }

  root.LyraSseShare = { start };
})(window);

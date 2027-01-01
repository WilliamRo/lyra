// One browser identity, one document, one existing Calendar or widget runtime.
(() => {
  'use strict';
  const login = document.getElementById('wa-login');
  const app = document.getElementById('wa-app');
  const switchAccount = document.getElementById('wa-switch');
  if (!login && !app && !switchAccount) return;
  const mid = Number(app?.dataset.mid), cid = Number(app?.dataset.cid);
  const viewer = Number(app?.dataset.viewer), guest = app?.dataset.guest === '1';
  const path = '/api/v1/messages/' + mid + '/widget';
  const epoch = LyraBrand.authEpoch();
  let stream, widgets, audio, connected = false, leaving = false, noticeTimer, checking, retry, beat, opened = 0;
  const back = () => guest ? '/guest' : '/';
  const isPhone = () => matchMedia('(max-width: 639px)').matches;

  function reset() {
    if (leaving) return;
    leaving = true;
    stream?.close();
    clearTimeout(retry);
    try {
      audio?.onPurgeSignal(viewer);
      widgets?.dropScope('local');
      window.LyraCalendar?.reset?.();
    } catch { /* A failed teardown must not block the sign-in page. */ }
    document.title = 'Lyra';
    document.body.replaceChildren();
    location.reload();   // Re-enter the *same* route with the current cookie and CSP.
  }

  async function api(method, url, body, signalOrHeaders, extra) {
    if (leaving || (app && LyraBrand.authEpoch() !== epoch)) {
      reset();
      throw new DOMException('Session changed', 'AbortError');
    }
    // Calendar passes upload headers as the fourth argument. Keep the file
    // intact and apply the same session checks as for JSON requests.
    const file = body instanceof File;
    const options = { method, credentials: 'same-origin', signal: extra ? extra.signal : file ? undefined : signalOrHeaders };
    if (file) {
      options.headers = signalOrHeaders;
      options.body = body;
    } else if (body !== undefined) {
      options.headers = { 'Content-Type': 'application/json' };
      options.body = JSON.stringify(body);
    }
    const widgetRead = method === 'GET' && url === path;
    // A request from before sleep must not hold the widget refresh queue forever.
    if (method === 'GET' && !options.signal && AbortSignal.timeout) options.signal = AbortSignal.timeout(15000);
    const res = await fetch(url, options);
    if (app && (res.status === 401 ||
        ([403, 404].includes(res.status) && (url === path || url.startsWith('/api/v1/calendar?'))))) reset();
    const data = await res.json();
    if (leaving || (app && LyraBrand.authEpoch() !== epoch) ||
        (widgetRead && res.ok && (data.viewer?.id !== viewer || data.cancelled))) {
      reset();
      throw new DOMException('Session changed', 'AbortError');
    }
    if (!res.ok) throw Object.assign(new Error(data.message || data.error), { status: res.status, data });
    return data;
  }

  const vv = window.visualViewport;
  if (vv) {
    for (const type of ['resize', 'scroll']) vv.addEventListener(type, fitKeyboard);
    for (const type of ['focusin', 'focusout']) addEventListener(type, fitKeyboard);
  }

  if (switchAccount) {
    switchAccount.onclick = async () => {
      if (LyraBrand.authEpoch() !== epoch) return location.reload();
      const error = document.getElementById('login-error');
      switchAccount.disabled = true;
      error.hidden = true;
      try {
        await api('POST', '/api/v1/auth/logout', {}, AbortSignal.timeout(15000));
      } catch (err) {
        if (err.status !== 401) {
          error.textContent = 'Could not sign out. Check your connection and try again.';
          error.hidden = false;
          switchAccount.disabled = false;
          return;
        }
      }
      LyraBrand.bumpAuth();
      location.reload();
    };
    return;
  }

  if (login) {
    const key = 'lyra.webapp.role';
    const links = document.getElementById('login-links');
    const error = login.querySelector('[role=alert]'), submit = login.querySelector('[type=submit]');
    const controls = bindSigninControls(login, value => {
      role = value;
      controls.select(role);
      links.hidden = role !== 'guest';
      error.hidden = true;
      try { localStorage.setItem(key, role); } catch { /* storage unavailable */ }
    });
    let role = 'owner';
    if (links) {
      try { if (localStorage.getItem(key) === 'guest') role = 'guest'; } catch { /* storage unavailable */ }
      controls.select(role);
      links.hidden = role !== 'guest';
    }
    // The board or a recovery link may have signed in on a different tab.
    document.addEventListener('visibilitychange', async () => {
      if (document.hidden || checking || submit.disabled) return;
      checking = true;
      try {
        const { user } = await api('GET', '/api/v1/auth/me?passive=1');
        if (user && !submit.disabled) location.reload();
      } catch { /* Signed out or offline. Keep the form intact. */ }
      finally { checking = false; }
    });
    login.onsubmit = async e => {
      e.preventDefault();
      if (submit.disabled) return;
      controls.busy(true);
      error.hidden = true;
      for (const b of login.querySelectorAll('[data-login-role]')) b.disabled = true;
      const fields = new FormData(login);
      try {
        await api('POST', '/api/v1/auth/' + (role === 'guest' ? 'guest/' : '') + 'login', {
          username: fields.get('username'), password: fields.get('password'), remember: fields.has('remember'),
        }, AbortSignal.timeout(15000));
        LyraBrand.bumpAuth();
        location.reload();
      } catch (err) {
        controls.showError(err);
        controls.busy(false);
        for (const b of login.querySelectorAll('[data-login-role]')) b.disabled = false;
      }
    };
    return;
  }

  function toast(message) {
    const status = document.getElementById('wa-status');
    if (!status) return;
    status.hidden = false;
    status.textContent = message;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { status.hidden = true; }, 3200);
  }

  function element(tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  }

  function guide() {
    const installed = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
    const key = 'lyra.webapp.guide:' + location.pathname;
    let state = '';
    const remember = value => {
      state = value;
      try { sessionStorage.setItem(key, value); } catch { /* private mode */ }
    };
    try { state = sessionStorage.getItem(key) || ''; } catch { /* private mode */ }
    // A page opened from an installed Lyra counts as standalone too (WebKit 250651), so those links ask for the guide.
    // The address stays clean, because it can become the start address of the new app.
    if (location.hash === '#install') {
      history.replaceState(null, '', location.pathname);
      remember('asked');
    }
    if (state === 'closed' || (installed && state !== 'asked')) return;
    const ua = navigator.userAgent;
    const iphone = /iPhone|iPod/.test(ua);
    const ipad = !iphone && (/iPad/.test(ua) || (/Mac/.test(navigator.platform) && navigator.maxTouchPoints > 1));
    const ios = iphone || ipad;
    const safari = /Macintosh/.test(ua) && /Safari/.test(ua) && !/Chrom|Edg|OPR/.test(ua);
    const bar = document.createElement('aside'), text = document.createElement('div');
    bar.id = 'wa-guide';
    bar.classList.toggle('is-asked', installed);
    const instructions = document.createElement('span');
    if (ios) instructions.append(ipad ? 'Tap ' : 'Page menu → Tap ', element('b', 'Share'), ' → ', element('b', 'Add to Home Screen'));
    else if (safari) instructions.append(element('b', 'File'), ' → ', element('b', 'Add to Dock'));
    else instructions.append('Use browser ', element('b', 'Install App / Add to Dock'));
    text.append(element('strong', 'Install as Web App'), instructions);
    bar.append(text);
    if (ios) {
      const copy = element('button', 'Copy link');
      copy.onclick = async () => {
        try { await navigator.clipboard.writeText(location.origin + location.pathname); toast('Link copied'); }
        catch { toast('Copy the link from the address bar.'); }
      };
      bar.append(copy);
    }
    const link = element('a', 'Back to Lyra'), close = element('button', '×');
    link.href = back();
    close.setAttribute('aria-label', 'Dismiss install guide');
    close.onclick = () => { bar.remove(); remember('closed'); };
    bar.append(link, close);
    app.before(bar);
  }

  // Recheck the route as well as the identity. A removed conversation member
  // may no longer receive that conversation's events on the existing stream.
  function validate() {
    if (checking) return checking;
    // A suspended tab can resume with a half-open connection. Bound the shared check.
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    checking = (async () => {
      const { user } = await api('GET', '/api/v1/auth/me?passive=1', undefined, controller.signal);
      if (user.principal_id !== viewer) return reset();
      const result = await fetch(location.pathname + '/manifest.webmanifest', {
        method: 'HEAD', cache: 'no-store', signal: controller.signal,
      });
      if ([401, 403, 404].includes(result.status)) return reset();
      return result.ok;
    })().catch(() => false).finally(() => { clearTimeout(timeout); checking = null; });
    return checking;
  }

  function refresh() {
    if (widgets) widgets.connection(true);
    else {
      window.LyraCalendar?.invalidate();
      window.LyraCalendar?.syncReminders?.();
    }
  }

  function connect() {
    if (leaving) return;
    const es = stream = new EventSource('/api/v1/events?resume=2&passive=1');
    opened = 0;
    beat = Date.now();
    // Tick is sent only on idle streams. Count all board and guest events, including
    // those this app never renders. EventSource has no wildcard listener.
    const heartbeat = () => { if (stream === es) beat = Date.now(); };
    for (const type of ['favorite', 'presence', 'principal', 'guest_scope', 'invite', 'pool', 'host', 'roster_order',
      'project', 'message', 'message_state', 'message_progress', 'queue_reordered', 'reaction', 'question', 'comment',
      'pin', 'conversation', 'server', 'role_badge', 'memory', 'memory_read', 'skill', 'skill_read', 'diary',
      'consul_wake', 'task_work', 'ci', 'wakeup', 'widget', 'widget_action', 'widget_chat', 'widget_lease', 'atrium',
      'calendar', 'calendar_reminder', 'calendar_preferences', 'replay_end', 'reset', 'tick', 'workspace']) es.addEventListener(type, heartbeat);
    es.onopen = async () => {
      heartbeat();
      const valid = await validate();
      if (es !== stream || leaving || es.readyState !== EventSource.OPEN) return;
      if (!valid) return es.onerror();
      connected = true;
      opened = Date.now();
      refresh();
    };
    es.onerror = () => {
      if (es !== stream || leaving) return;
      stream = null;
      es.close();
      // Widgets retry quietly once. Calendar checks its data immediately so it can offer Retry.
      const quick = opened > 0 && Date.now() - opened > 10000;
      opened = 0;
      if (connected && !mid) window.LyraCalendar?.invalidate();
      if (!quick || !mid) connected = false;
      widgets?.connection(false); // Record a chat gap even during a quiet retry.
      validate();
      if (!leaving) retry = setTimeout(connect, quick ? 250 : 3000);
    };
    es.addEventListener('signed-out', reset);
    es.addEventListener('conversation', event => {
      if (!mid || es !== stream) return;
      const data = JSON.parse(event.data);
      if (data.conversation_id !== cid || data.principal_id != null || data.pinned != null) return;
      // Guest read marks and pins retain only the two chat IDs. Membership
      // changes carry a project, a task, or just conversation_id on revocation.
      if (guest && data.id != null && data.project_id == null && data.task_id == null) return;
      validate();
    });
    for (const type of ['workspace', 'reset']) {
      es.addEventListener(type, async () => { if (await validate() && es === stream && connected) refresh(); });
    }
    if (!mid) {
      es.addEventListener('calendar', () => window.LyraCalendar.invalidate());
      es.addEventListener('calendar_preferences', () => window.LyraCalendar.invalidate(true));
      es.addEventListener('calendar_reminder', () => {
        if (leaving || stream !== es) return;
        window.LyraCalendar?.onReminder?.();
      });
      return;
    }
    for (const type of ['widget', 'widget_action', 'widget_chat', 'widget_lease', 'message_state']) {
      es.addEventListener(type, event => {
        if (leaving || stream !== es) return;
        const data = JSON.parse(event.data);
        if (type === 'message_state' && (data.id ?? data.message_id) === mid && data.state === 'cancelled') return reset();
        widgets.onEvent(type, data, 'local');
      });
    }
  }

  // A connection can die without a word, for example while a phone sleeps. The server says something at least every 25 s.
  async function wake(read) {
    if (document.hidden || leaving) return;
    if (stream && Date.now() - beat > 50000) {
      stream.close();
      widgets?.connection(false);
      validate();
      connect();   // onopen refreshes both live and static content
    } else if (await validate() && read && connected) refresh();
  }

  // iOS shrinks the visual viewport while the layout viewport stays full height.
  function fitKeyboard() {
    const root = document.documentElement, base = Math.max(innerHeight, root.clientHeight);
    const typing = !!document.activeElement?.matches('input, textarea, [contenteditable="true"], iframe.lw-frame');
    const open = typing && matchMedia('(pointer: coarse)').matches && Math.abs(vv.scale - 1) < .01 &&
      (base - vv.height >= 40 || (login && isPhone() && vv.height <= 540));
    document.body.classList.toggle('is-typing', open);
    if (!open) return;
    if (scrollX || scrollY) scrollTo(0, 0);
    root.style.setProperty('--app-h', Math.round(vv.height) + 'px');
    root.style.setProperty('--app-top', Math.max(0, Math.round(vv.offsetTop)) + 'px');
  }

  async function start() {
    // WebKit can run deferred scripts before CSS settles. Bound the wait for unrelated resources.
    if (!mid && document.readyState !== 'complete') {
      await new Promise(done => {
        const ready = () => { clearTimeout(timer); removeEventListener('load', ready); done(); };
        const timer = setTimeout(ready, 5000);
        addEventListener('load', ready);
      });
      if (leaving) return;
    }
    guide();
    // The page and first resource read each enforce the ACL. Calendar is Owner-only.
    // Allow the initial media read during the SSE handshake.
    connected = true;
    if (!mid) {
      // A blocked local sheet can still have a CSSStyleSheet object. Offer retry instead of measuring unstyled days.
      for (const link of document.querySelectorAll('link[rel=stylesheet][href^="/static/"]')) {
        if (!link.sheet?.cssRules.length) throw new Error('Calendar styles unavailable');
      }
      const names = new Map(JSON.parse(app.dataset.authors));
      window.LyraCalendar.open({
        container: app, ownerId: viewer, api, toast, isPhone, changed() {},
        copyText: text => navigator.clipboard.writeText(text),
        person(id) {
          const name = names.get(id) || 'Former member';
          return { name, avatar: element('span', name.slice(0, 1)) };
        },
        jump: () => location.assign('/'),
      });
    } else {
      const state = await api('GET', path); // Includes the authenticated viewer on this exact read.
      const slot = document.createElement('div');
      app.append(slot);
      widgets = window.LyraWidgets.create({
        standalone: true, api, toast, isPhone, connected: () => connected,
        assetUrl: rel => LyraLazy.assetUrl(rel), messagesBox: () => null, composer: () => null,
        viewerId: () => viewer, convId: () => cid, isGuest: () => guest, orgKey: () => location.origin,
        copyText: text => navigator.clipboard.writeText(text), zoomEligible: () => false,
        async loadAudio() {
          await LyraLazy.load('widget-p2p');
          if (leaving) return null;
          audio = LyraWidgetP2P.create({
            api, viewerId: () => viewer, convId: () => cid, isGuest: () => guest, orgKey: () => location.origin,
            accountGen: () => leaving ? 1 : 0,
            onAudioChange: (key, state) => widgets.onAudioChange(key, state),
            recordDb(pid, name) {
              try { localStorage.setItem('lyra.audio.db.v1:' + pid, name); } catch { /* private mode */ }
            },
          });
          return audio;
        },
        async loadImgPop() {
          await LyraLazy.load('imgpop');
          LyraImgPop.bind(document.body);
          return LyraImgPop;
        },
      });
      widgets.mount(slot, { id: mid, conversation_id: cid, widget: state }, { convId: cid, viewerId: viewer });
      const sizes = new ResizeObserver(widgets.resizeStandalone);
      for (const node of [app, app.querySelector('.lw-body')]) if (node) sizes.observe(node);   // a notice takes a row of its own
    }
    connect();
  }

  addEventListener('storage', e => {
    if (e.key === 'lyra.audio.purge.v1' && e.newValue) {
      try {
        if (String(JSON.parse(e.newValue).pid) === String(viewer)) audio?.onPurgeSignal(viewer);
      } catch { /* unrelated storage update */ }
    }
    if (e.key === 'lyra.auth.epoch' || e.key === null) reset();
    else if (e.key === 'lyra.ui.v2.state') LyraBrand.applyTheme(LyraBrand.storedTheme());
  });
  addEventListener('pageshow', e => { if (e.persisted) reset(); });
  document.addEventListener('visibilitychange', () => wake(true));
  setInterval(() => wake(false), 60000);
  // Follow the board in the app. Leave native navigation for installation and recovery controls.
  addEventListener('keydown', e => {
    if (e.key !== 'Tab' || e.isComposing || e.keyCode === 229 || e.metaKey || e.altKey || e.ctrlKey) return;
    if (!document.querySelector('#wa-guide, .wa-panel, .lw-strip:not([hidden])')) e.preventDefault();
  }, true);
  start().catch(() => {
    if (leaving) return;
    const retry = element('button', 'Try again');
    retry.onclick = () => location.reload();
    const panel = element('div', 'This app could not start. ');
    panel.className = 'wa-panel';
    panel.append(retry);
    app.replaceChildren(panel);
  });
})();

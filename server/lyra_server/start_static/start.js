// The one-time sign-in link: /start#<token> (Task #462). The token is in the fragment, so it never reaches a log or a Referer.
(async function () {
  'use strict';
  var token = location.hash.slice(1);
  history.replaceState(null, '', '/start');
  try {
    // Default fetch mode on purpose: with `same-origin` and this page's no-referrer policy, browsers send "Origin: null".
    var r = await fetch('/api/v1/auth/link', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: token }) });
    // Opened twice, or from the browser history: whoever is signed in already just goes to the board.
    if (!r.ok && !(await fetch('/api/v1/auth/me?passive=1')).ok) throw new Error();
    var cid = r.ok && (await r.json()).conversation_id, key = 'lyra.ui.v2.state';
    // A browser that has never shown this board starts in the chat it was sent to. Anyone else keeps their place.
    if (cid && !localStorage.getItem(key)) localStorage.setItem(key, JSON.stringify({ version: 1, activeTab: 'chats', selectedConvId: cid, mobileChatView: 'thread' }));
    location.replace('/');
  } catch (_e) {
    document.getElementById('line').textContent = 'This link was already used or has expired.';
    document.getElementById('how').hidden = false;
  }
})();

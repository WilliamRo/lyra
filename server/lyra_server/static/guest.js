'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const base = '/api/v1';
  let user, stream, projects = [], chats = [], selected, reply, oldest, version = 0, transcript = 0, searchVersion = 0;
  let readingEarlier = false;
  const el = (tag, text) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    return node;
  };
  function button(text, handler) {
    const b = el('button', text); b.type = 'button';
    b.onclick = async () => { try { await handler(); } catch (e) { notice(e.message); } };
    return b;
  }
  function notice(text) { $('notice').textContent = text; }
  async function api(method, path, body) {
    const options = {method, credentials:'same-origin', cache:'no-store'};
    if (body instanceof File) {
      options.headers = {'X-Filename':encodeURIComponent(body.name)}; options.body = body;
    } else if (body !== undefined) {
      options.headers = {'Content-Type':'application/json'}; options.body = JSON.stringify(body);
    }
    const response = await fetch(base + path, options);
    if (!response.ok) {
      if (response.status === 401 && user) signedOut();
      const detail = await response.json().catch(() => null);
      const error = Error(detail?.message || detail?.error || ('Request failed (HTTP ' + response.status + ').'));
      error.status = response.status; throw error;
    }
    return response.json();
  }
  const read = path => api('GET', path);
  const passiveUrl = path => path + (path.includes('?') ? '&' : '?') + 'passive=1';
  const backgroundRead = path => read(passiveUrl(path));
  function clearThread() {
    selected = null; reply = null; oldest = null; readingEarlier = false; transcript++;
    $('latest').hidden = true;
    $('messages').replaceChildren(); $('compose').reset(); $('quote').hidden = true;
    $('thread-content').hidden = true; $('mentions').textContent = ''; $('title').textContent = 'Select a chat';
  }
  function signedOut() {
    favorites.reset(); $('fav-open').hidden = true;
    if (stream) stream.close();
    stream = null; user = null; version++; searchVersion++; projects = []; chats = []; clearThread();
    for (const id of ['results','threads','cards']) $(id).replaceChildren();
    $('query').value = ''; $('identity').textContent = 'Guest workspace'; $('out').hidden = true;
    $('workspace').hidden = true; $('auth').hidden = false; notice('');
  }
  function authMode() {
    const m = $('mode').value;
    $('code-label').hidden = m === 'login'; $('code').required = m !== 'login';
    $('name-label').hidden = m === 'reset'; $('username').required = m !== 'reset';
    $('password').autocomplete = m === 'login' ? 'current-password' : 'new-password';
    $('remember-label').hidden = m === 'reset';
    $('auth-go').textContent = {login:'Sign in', signup:'Create guest account', reset:'Reset password'}[m];
  }
  function tab(name) {
    for (const id of ['chats','projects']) {
      $(id).hidden = name !== id;
      if (name === id) $(id + '-tab').setAttribute('aria-current','page');
      else $(id + '-tab').removeAttribute('aria-current');
    }
  }
  async function enter(who) {
    if (who.role !== 'guest') { location.replace('/'); return; }
    $('fav-open').hidden = false;
    user = who; $('identity').textContent = who.display_name + ' · Guest'; $('out').hidden = false;
    $('workspace').hidden = false; $('auth').hidden = true; tab('chats'); notice('');
    if (stream) stream.close();
    stream = new EventSource(base + '/events');
    stream.addEventListener('workspace', () => refresh().catch(e => notice(e.message)));
    stream.addEventListener('signed-out', signedOut);
    stream.addEventListener('favorite', favorites.refresh);
    stream.onerror = () => { if (user) backgroundRead('/auth/me').catch(e => notice(e.message)); };
    await refresh();
  }
  $('mode').onchange = authMode;
  $('auth').onsubmit = async e => {
    e.preventDefault(); const m = $('mode').value; $('auth-go').disabled = true;
    try {
      const data = await api('POST','/auth/guest/' + m,{username:$('username').value,password:$('password').value,
        code:$('code').value,remember:$('remember').checked});
      $('password').value = ''; $('code').value = '';
      if (m === 'reset') { $('mode').value = 'login'; authMode(); notice('Password reset. Sign in with your new password.'); }
      else await enter(data.user);
    } catch (err) { notice(err.message); } finally { $('auth-go').disabled = false; }
  };
  $('out').onclick = async () => { try { await api('POST','/auth/logout'); signedOut(); } catch (e) { notice(e.message); } };
  $('theme').onclick = () => {
    const root = document.documentElement;
    const dark = root.dataset.theme ? root.dataset.theme === 'dark' : matchMedia('(prefers-color-scheme:dark)').matches;
    root.dataset.theme = dark ? 'light' : 'dark';
  };
  $('chats-tab').onclick = () => tab('chats'); $('projects-tab').onclick = () => tab('projects');
  function renderThreads() {
    const list = $('threads'); list.replaceChildren();
    if (!chats.length) list.append(el('p','No chats assigned.'));
    for (const c of chats) {
      const b = button(c.title, () => openChat(c.id)); if (selected === c.id) b.setAttribute('aria-current','true');
      list.append(b);
    }
  }
  function renderProjects() {
    const cards = $('cards'); cards.replaceChildren();
    if (!projects.length) cards.append(el('p','No projects assigned.'));
    for (const p of projects) {
      const card = el('article'); card.className = 'guest-box'; card.append(el('h3',p.name));
      card.dataset.projectId = p.id;
      if (p.conversation_id) card.append(favorites.button('project',p.id,p.name));
      if (p.description) card.append(el('p',p.description));
      if (p.conversation_id) card.append(button('Project chat',() => openChat(p.conversation_id)));
      for (const t of p.tasks) {
        const item = el('section'); item.append(el('h4',t.title), el('span',t.status.replaceAll('_',' ')));
        item.dataset.taskId = t.id; item.append(favorites.button('task',t.id,t.title));
        if (t.description) item.append(el('p',t.description));
        if (t.blocked_reason) item.append(el('p',t.blocked_reason));
        const timeline = el('ol');
        item.append(button('Task chat',() => openChat(t.conversation_id)), button('Task history',async () => {
          const result = await api('GET','/tasks/' + t.id + '/history');
          timeline.replaceChildren(...result.history.map(row => el('li',[row.summary,row.detail].filter(Boolean).join(' · '))));
          if (!result.history.length) timeline.append(el('li','No history yet.'));
        }),timeline); card.append(item);
      }
      cards.append(card);
    }
  }
  async function refresh() {
    if (!user) return;
    const rev = ++version;
    const [board, groups] = await Promise.all([backgroundRead('/board'),backgroundRead('/conversations')]);
    if (rev !== version || !user) return;
    favorites.snapshot(board.favorites);
    projects = board.projects; chats = groups.conversations;
    if (!chats.some(c => c.id === selected)) clearThread();
    renderProjects(); renderThreads();
    if ($('query').value.trim()) await search(backgroundRead); else { searchVersion++; $('results').replaceChildren(); }
    if (selected && !readingEarlier) await loadMessages({readPage: backgroundRead});
  }
  async function openChat(id, around) {
    if (!chats.some(c => c.id === id)) return;
    clearThread(); selected = id; tab('chats'); renderThreads();
    await loadMessages({around}); $('thread').scrollIntoView({block:'nearest'});
  }
  function messageNode(m) {
    const article = el('article'); article.className = 'guest-message'; article.dataset.mid = m.id;
    article.append(el('strong',m.sender.display_name));
    if (m.sender.kind === 'guest') { const badge = el('span','Guest'); badge.className = 'pill'; article.append(' ',badge); }
    if (m.reply_to) article.append(el('blockquote', m.reply_to.sender_name + ' · ' + m.reply_to.excerpt));
    if (m.body) article.append(el('p',m.body));
    for (const a of m.attachments) {
      const link = el('a'); link.href = a.url; link.target = '_blank'; link.rel = 'noopener';
      const img = el('img'); img.src = passiveUrl(a.url); img.alt = a.filename; img.loading = 'lazy'; link.append(img); article.append(link);
    }
    article.append(button('Reply',() => {
      reply = m.id; $('quote').hidden = false; $('quote').replaceChildren('Reply to ' + m.sender.display_name + ' ',
        button('Cancel reply',() => {reply=null; $('quote').hidden=true;})); $('body').focus();
    }));
    const groups = new Map();
    for (const r of m.reactions) groups.set(r.emoji,(groups.get(r.emoji)||0)+1);
    for (const emoji of new Set(['👍','❤️',...groups.keys()])) {
      const mine = m.reactions.some(r => r.emoji === emoji && r.by === user.principal_id);
      const b = button(emoji + (groups.has(emoji) ? ' ' + groups.get(emoji) : ''),async () => {
        await api(mine?'DELETE':'PUT','/messages/'+m.id+'/reactions/'+encodeURIComponent(emoji));
        if (selected === m.conversation_id) await loadMessages(readingEarlier ? {around: m.id} : {});
      }); b.setAttribute('aria-pressed',String(mine)); b.setAttribute('aria-label',(mine?'Remove ':'Add ')+emoji+' reaction');
      article.append(b);
    }
    article.append(favorites.button('message',m.id,'message'), favorites.foot(m.id));
    return article;
  }
  async function loadMessages({before,around,readPage=read}={}) {
    const cid = selected, c = chats.find(x => x.id === cid); if (!c) return;
    if (before || around) readingEarlier = true;
    const seq = ++transcript; const q = new URLSearchParams({limit:'50'});
    if (before) q.set('before',before); if (around) q.set('around',around);
    const page = await readPage('/conversations/'+cid+'/messages?'+q);
    if (seq !== transcript || cid !== selected || !user) return;
    $('thread-content').hidden=false; $('title').textContent=c.title;
    $('mentions').textContent=c.members.filter(p=>p.kind==='agent').map(p=>'@'+p.handle).join('  ');
    const list=$('messages'); const atEnd=list.scrollHeight-list.scrollTop-list.clientHeight<10;
    const rows=page.messages.map(messageNode);
    if (before) { const height=list.scrollHeight; list.prepend(...rows); list.scrollTop+=list.scrollHeight-height; }
    else { list.replaceChildren(...rows); if (!rows.length) list.append(el('p','No messages yet.'));
      if (around) list.querySelector('[data-mid="'+Number(around)+'"]')?.scrollIntoView({block:'center'});
      else if (atEnd) list.scrollTop=list.scrollHeight; }
    oldest = page.oldest_id;
    $('older').hidden = !page.has_more_before;
    $('latest').hidden = !readingEarlier;
  }
  $('latest').onclick = () => {
    readingEarlier = false;
    loadMessages().then(() => { $('messages').scrollTop = $('messages').scrollHeight; }).catch(e => notice(e.message));
  };
  $('older').onclick=()=>loadMessages({before:oldest}).catch(e=>notice(e.message));
  $('compose').onsubmit=async e=>{
    e.preventDefault(); const cid=selected, mid=reply; if (!cid) return; $('send').disabled=true;
    try {
      const file=$('image').files[0], body=$('body').value, ids=[];
      if (!body.trim() && !file) { notice('Write a message or choose an image.'); return; }
      if (file) ids.push((await api('POST','/attachments?conversation_id='+cid,file)).attachment.id);
      await api('POST',mid?'/messages/'+mid+'/reply':'/conversations/'+cid+'/messages',{body,attachment_ids:ids});
      if (cid===selected) {
        $('compose').reset(); reply=null; $('quote').hidden=true; readingEarlier=false; notice('');
        await loadMessages();
        if (cid===selected) $('messages').scrollTop=$('messages').scrollHeight;
      }
    } catch (err) { notice(err.message); } finally { $('send').disabled=false; }
  };
  async function search(readPage=read) {
    const seq=++searchVersion, q=$('query').value.trim(); const list=$('results'); list.replaceChildren();
    if (!q) return;
    const data=await readPage('/messages/search?q='+encodeURIComponent(q));
    if (seq!==searchVersion || !user || q!==$('query').value.trim()) return;
    for (const m of data.results) list.append(button(m.conversation_title+' · '+m.snippet,()=>openChat(m.conversation_id,m.id)));
    if (!data.results.length) list.append(el('p','No matching messages.'));
  }
  $('search-form').onsubmit=e=>{e.preventDefault();search().catch(err=>notice(err.message));};
  const favorites = window.LyraFavorites({
    api:(method,path,body) => method === 'GET' ? backgroundRead(path) : api(method,path,body),
    error:notice,
    visible:f => f.item_type === 'project' ? projects.some(p => p.id === f.item_id && p.conversation_id) :
      chats.some(c => c.id === f.item.conversation_id),
    jump:async f => {
    if (f.item_type === 'message') {
      await openChat(f.item.conversation_id,f.item_id);
      $('messages').querySelector('[data-mid="' + f.item_id + '"]')?.classList.add('is-jump-target');
    } else {
      tab('projects');
      const node = $('cards').querySelector('[data-' + f.item_type + '-id="' + f.item_id + '"]');
      if (!node) throw Error('Item unavailable.');
      node.scrollIntoView({block:'center'}); node.tabIndex = -1; node.focus({preventScroll:true});
    }
  }});
  signedOut(); authMode();
  api('GET','/auth/me').then(r=>enter(r.user)).catch(()=>{});
})();

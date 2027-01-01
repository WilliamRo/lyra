// Pure-logic tests: no DOM required (jsc, node or a browser).
(function (g) {
  'use strict';
  var M = g.LyraMarkdown;
  var P = g.LyraImgPop && g.LyraImgPop.math;
  var S = g.LyraStore;
  var A = g.LyraAvatar;
  var L = g.LyraLifecycle;
  var B = g.LyraBrand;
  var LB = g.LyraBoard;
  var TL = g.LyraTaskTimeline;

  function types(blocks) { return blocks.map(function (b) { return b.type; }); }
  function inl(s) { return M.parseInline(s); }
  function flat(tokens) {
    return tokens.map(function (t) {
      if (t.t === 'text') return t.v;
      if (t.t === 'br') return '\\n';
      if (t.children) return '<' + t.t + (t.c ? ':' + t.c : '') + '>' + flat(t.children) + '</' + t.t + '>';
      return '<' + t.t + (t.href ? ' ' + t.href : '') + '>' + t.v + '</' + t.t + '>';
    }).join('');
  }

  // ---------------------------------------------------------------------------
  // markdown.js parse stage
  // ---------------------------------------------------------------------------

  test('markdown: block precedence and order', function () {
    var b = M.parse('# Title\n\npara one\nline two\n\n```python\nx = "|"\n```\n$$\n\\sum_i x_i\n$$\n> q\n- a\n---');
    assert.deep(types(b), ['heading', 'paragraph', 'code', 'math', 'quote', 'list', 'hr']);
    assert.eq(b[0].level, 1);
    assert.eq(flat(b[1].children), 'para one\\nline two');
    assert.eq(b[2].lang, 'python');
    assert.eq(b[2].text, 'x = "|"');
    assert.eq(b[3].tex, '\\sum_i x_i');
  });

  test('markdown: single-line display math and unterminated fence', function () {
    assert.eq(M.parse('$$ E = mc^2 $$')[0].tex, 'E = mc^2');
    var b = M.parse('```\nno close');
    assert.eq(b[0].type, 'code');
    assert.eq(b[0].text, 'no close');
    assert.eq(M.parse('$$ not closed')[0].type, 'paragraph');
  });

  test('markdown: GFM table with alignment, pipes in code and math, ragged rows', function () {
    var t = M.parse('| a | b | c |\n| :--- | :---: | ---: |\n| `x|y` | $a|b$ | \\| |\n| 1 |')[0];
    assert.eq(t.type, 'table');
    assert.deep(t.align, ['left', 'center', 'right']);
    assert.eq(t.rows.length, 2);
    assert.eq(t.rows[0][0][0].t, 'code');
    assert.eq(t.rows[0][0][0].v, 'x|y');
    assert.eq(t.rows[0][1][0].t, 'math');
    assert.eq(t.rows[0][1][0].v, 'a|b');
    assert.eq(flat(t.rows[0][2]), '|');
    assert.eq(t.rows[1].length, 3, 'short rows are padded');
  });

  test('markdown: table breaks are inline tokens with a narrow HTML allow-list', function () {
    var literal = '<b>bold</b> <script>text</script> <img alt="<br>" src=x> <br class=x> </br>';
    var t = M.parse('| a<BR>b | literal |\n| --- | --- |\n' +
      '| x<br>y<br/>z<br />w **p<Br>q** | `<br>` \\<br> ' + literal + ' |')[0];
    assert.eq(flat(t.head[0]), 'a\\nb');
    assert.eq(flat(t.rows[0][0]), 'x\\ny\\nz\\nw <strong>p\\nq</strong>');
    assert.eq(t.rows[0][1][0].t, 'code');
    assert.eq(t.rows[0][1][0].v, '<br>');
    assert.deep(t.rows[0][1].slice(1), [{ t: 'text', v: ' <br> ' + literal }]);
    assert.deep(inl('outside<br>table'), [{ t: 'text', v: 'outside<br>table' }]);
  });

  test('markdown: lists, nesting, ordered start and task items', function () {
    var b = M.parse('- one\n  - nested\n    - deeper\n- [x] done\n- [ ] todo\n\n3. three\n4. four');
    assert.deep(types(b), ['list', 'list']);
    var ul = b[0];
    assert.eq(ul.items.length, 3);
    assert.ok(ul.items[0].sub && ul.items[0].sub.items[0].sub, 'two nested levels');
    assert.eq(ul.items[1].task, true);
    assert.eq(ul.items[1].checked, true);
    assert.eq(ul.items[2].checked, false);
    assert.eq(b[1].ordered, true);
    assert.eq(b[1].start, 3);
  });

  test('markdown: horizontal rules are not list items', function () {
    assert.deep(types(M.parse('- - -\n***\n___')), ['hr', 'hr', 'hr']);
  });

  test('markdown: blockquote nests and stops at depth limit', function () {
    var b = M.parse('> outer\n> > inner\n> > > deepest');
    assert.eq(b[0].type, 'quote');
    assert.eq(b[0].children[1].type, 'quote');
  });

  test('markdown: inline code shields math and colour tokens', function () {
    assert.eq(flat(inl('`==red:x== and $y$`')), '<code>==red:x== and $y$</code>');
    assert.eq(flat(inl('``a ` b``')), '<code>a ` b</code>');
  });

  test('markdown: inline math and the currency guard', function () {
    assert.eq(flat(inl('Price is $5 to $10')), 'Price is $5 to $10');
    assert.eq(flat(inl('$x_t = \\alpha + \\beta_i$')), '<math>x_t = \\alpha + \\beta_i</math>');
    assert.eq(flat(inl('costs $5 and $x$')), 'costs $5 and <math>x</math>');
    assert.eq(flat(inl('$ x$ and $x $')), '$ x$ and $x $');
    assert.eq(flat(inl('$x$5')), '$x$5');
    assert.eq(flat(inl('\\$x$')), '$x$');
    assert.eq(flat(inl('a $$ b')), 'a $$ b');
  });

  test('markdown: semantic colours use the allow-list only', function () {
    assert.eq(flat(inl('==green:PASS== ==red:FAIL==')), '<color:green>PASS</color> <color:red>FAIL</color>');
    assert.eq(flat(inl('==badtoken:noop==')), '==badtoken:noop==');
    assert.eq(flat(inl('==red:<svg onload=alert(1)>==')), '<color:red><svg onload=alert(1)></color>');
    assert.eq(flat(inl('==blue:**bold** `c`==')), '<color:blue><strong>bold</strong> <code>c</code></color>');
    assert.eq(flat(inl('==green:x = 1==')), '<color:green>x = 1</color>');
  });

  test('markdown: emphasis rules', function () {
    assert.eq(flat(inl('**b** *i* ~~d~~ __u__ _e_')),
      '<strong>b</strong> <em>i</em> <del>d</del> <strong>u</strong> <em>e</em>');
    assert.eq(flat(inl('snake_case_name')), 'snake_case_name');
    assert.eq(flat(inl('2 * 3 * 4')), '2 * 3 * 4');
    assert.eq(flat(inl('**unclosed')), '**unclosed');
    assert.eq(flat(inl('\\*literal\\*')), '*literal*');
  });

  test('markdown: links accept http(s) only', function () {
    assert.eq(flat(inl('[ok](https://a.example/x)')), '<link https://a.example/x>ok</link>');
    assert.eq(flat(inl('[x](javascript:alert(1))')), '[x](javascript:alert(1))');
    assert.eq(flat(inl('[x](data:text/html,hi)')), '[x](data:text/html,hi)');
    assert.eq(flat(inl('see https://a.example/p_(q)). end')),
      'see <link https://a.example/p_(q)>https://a.example/p_(q)</link>). end');
    assert.eq(flat(inl('xhttps://no.example')), 'xhttps://no.example');
  });

  test('markdown: file:// links parse into safe file tokens with line ranges and decoding', function () {
    assert.deep(inl('[app.js](file:///path/to/app.js#L10-L20)'), [
      { t: 'file', path: '/path/to/app.js', short: 'app.js:L10-L20', full: '/path/to/app.js:L10-L20' },
    ]);
    assert.deep(inl('[label](file:///C:/dir/foo.py)'), [
      { t: 'file', path: 'C:/dir/foo.py', short: 'foo.py', full: 'C:/dir/foo.py' },
    ]);
    assert.deep(inl('[win](file:///C%3A/dir/My%20Docs/foo.py#l5)'), [
      { t: 'file', path: 'C:/dir/My Docs/foo.py', short: 'foo.py:L5', full: 'C:/dir/My Docs/foo.py:L5' },
    ]);
    assert.deep(inl('[p](file:///opt/a/My Folder (1)/notes.md?q=1#L2-3)'), [
      { t: 'file', path: '/opt/a/My Folder (1)/notes.md', short: 'notes.md:L2-3', full: '/opt/a/My Folder (1)/notes.md:L2-3' },
    ]);
    assert.deep(inl('[lh](file://localhost/dir/a.py) [unc](file://srv/share/b.py)'), [
      { t: 'file', path: '/dir/a.py', short: 'a.py', full: '/dir/a.py' },
      { t: 'text', v: ' ' },
      { t: 'file', path: '//srv/share/b.py', short: 'b.py', full: '//srv/share/b.py' },
    ]);
    assert.deep(inl('[bad](file:///dir/bad%ZZname%20ok.py)'), [
      { t: 'file', path: '/dir/bad%ZZname ok.py', short: 'bad%ZZname ok.py', full: '/dir/bad%ZZname ok.py' },
    ]);
    assert.deep(inl('[cjk](file:///dir/%E6%96%87%E6%A1%A3.md#L2-L4)'), [
      { t: 'file', path: '/dir/\u6587\u6863.md', short: '\u6587\u6863.md:L2-L4', full: '/dir/\u6587\u6863.md:L2-L4' },
    ]);
    // Literal apostrophes and nested balanced parentheses in file:// URLs.
    assert.deep(inl("[outline.md](file:///docs/O'Brien/outline.md)"), [
      { t: 'file', path: "/docs/O'Brien/outline.md", short: 'outline.md', full: "/docs/O'Brien/outline.md" },
    ]);
    assert.deep(inl("[notes](file:///docs/Tuesday's%20notes.md)"), [
      { t: 'file', path: "/docs/Tuesday's notes.md", short: "Tuesday's notes.md", full: "/docs/Tuesday's notes.md" },
    ]);
    assert.deep(inl('[outline.md](file:///docs/Report%20(Review%20(2))/outline.md)'), [
      { t: 'file', path: '/docs/Report (Review (2))/outline.md', short: 'outline.md', full: '/docs/Report (Review (2))/outline.md' },
    ]);
    assert.deep(inl('([a](file:///docs/Report (Review (2))/a.md#L1-L4)) (note)'), [
      { t: 'text', v: '(' },
      { t: 'file', path: '/docs/Report (Review (2))/a.md', short: 'a.md:L1-L4', full: '/docs/Report (Review (2))/a.md:L1-L4' },
      { t: 'text', v: ') (note)' },
    ]);
    assert.eq(flat(inl('[u](file:///docs/(unclosed/a.md) [q](file:///docs/"x"/a.md)')),
      '[u](file:///docs/(unclosed/a.md) [q](file:///docs/"x"/a.md)');
    // Label containing a host path never leaks into short; control chars and non-file fragments stay clean.
    assert.deep(inl('[/secret/dir/app.js](file:///secret/dir/app.js%00%0a#<script>)'), [
      { t: 'file', path: '/secret/dir/app.js', short: 'app.js', full: '/secret/dir/app.js' },
    ]);
    // Degenerate root/drive links stay literal, and bare file:// stays literal without turning fragments into #refs.
    assert.eq(flat(inl('[root](file:///) [drv](file:///C:/) [host](file://justhost)')),
      '[root](file:///) [drv](file:///C:/) [host](file://justhost)');
    assert.eq(flat(inl('file:///tmp/app.py#12 and `file:///a/b.py`')),
      'file:///tmp/app.py#12 and <code>file:///a/b.py</code>');
    // Bounded 2,048-char destination scan: 2,047-char path + ')' passes; 2,048+ and 8,192+ stay literal.
    var exactCap = '/' + new Array(2042).join('a') + '/b.py';
    assert.eq(exactCap.length, 2047);
    assert.deep(inl('[ok](file://' + exactCap + ')'), [
      { t: 'file', path: exactCap, short: 'b.py', full: exactCap },
    ]);
    var overCap = '/' + new Array(2043).join('a') + '/b.py';
    assert.eq(overCap.length, 2048);
    assert.eq(flat(inl('[over](file://' + overCap + ')')), '[over](file://' + overCap + ')');
    var hugeCap = '/' + new Array(8193).join('a') + '/b.py';
    assert.eq(flat(inl('[huge](file://' + hugeCap + ')')), '[huge](file://' + hugeCap + ')');
  });

  test('markdown: raw HTML stays text', function () {
    var b = M.parse('<img src=x onerror=alert(1)>\n<script>alert(1)</script>');
    assert.eq(flat(b[0].children), '<img src=x onerror=alert(1)>\\n<script>alert(1)</script>');
  });

  test('markdown: pathological input stays fast', function () {
    var t0 = Date.now();
    M.parse(new Array(16001).join('*'));
    M.parse(new Array(8001).join('$a'));
    M.parse(new Array(8001).join('`*'));
    M.parse(new Array(4001).join('[a](') );
    M.parse(new Array(4001).join('[a](file:///('));
    M.parse(new Array(2001).join('[a](file:///') + new Array(8193).join('a'));
    M.parse(new Array(4001).join('==red:'));
    assert.ok(Date.now() - t0 < 1500, 'took ' + (Date.now() - t0) + ' ms');
  });

  // ---------------------------------------------------------------------------
  // imgpop.js geometry
  // ---------------------------------------------------------------------------

  test('imgpop: fit fills one axis', function () {
    var f = P.fit(2000, 1000, 1000, 800);
    assert.near(f.w, 1000);
    assert.near(f.h, 500);
    var g2 = P.fit(100, 400, 1000, 800);
    assert.near(g2.h, 800, 1e-9, 'small images scale up to fill');
    assert.eq(P.fit(0, 0, 10, 10).w, 0);
  });

  test('imgpop: zoom anchors the point under the cursor', function () {
    var st = { zoom: 1, panX: 0, panY: 0, baseW: 1000, baseH: 500, vpW: 1000, vpH: 800 };
    var px = 200; var py = 100;
    var before = { x: (px - st.panX) / st.zoom, y: (py - st.panY) / st.zoom };
    var next = P.zoomAt(st, 3, px, py);
    var after = { x: (px - next.panX) / next.zoom, y: (py - next.panY) / next.zoom };
    assert.near(after.x, before.x, 1e-9);
    assert.near(after.y, before.y, 1e-9);
    assert.eq(next.zoom, 3);
  });

  test('imgpop: zoom and pan clamp to 100% to 800% and to the image edges', function () {
    var st = { zoom: 1, panX: 0, panY: 0, baseW: 1000, baseH: 500, vpW: 1000, vpH: 800 };
    assert.eq(P.zoomAt(st, 20, 0, 0).zoom, 8);
    assert.eq(P.zoomAt(st, 0.1, 0, 0).zoom, 1);
    var z = P.zoomAt(st, 2, 0, 0);
    var far = P.panBy(z, 99999, 99999);
    assert.near(far.panX, (1000 * 2 - 1000) / 2);
    assert.near(far.panY, 100, 1e-9, 'height 1000 exceeds the 800 viewport by 200, so max 100');
    var tall = P.panBy(P.zoomAt(st, 4, 0, 0), 0, 99999);
    assert.near(tall.panY, (500 * 4 - 800) / 2);
    assert.near(P.zoomAt(z, 1, 300, 300).panX, 0, 1e-9, 'back at 100% the pan recentres');
  });

  test('imgpop: wheel normalization and double-click toggle', function () {
    assert.eq(P.wheelDelta({ deltaY: 3, deltaMode: 1 }), 48);
    assert.eq(P.wheelDelta({ deltaY: 1, deltaMode: 2 }), 240);
    assert.ok(P.wheelZoom(1, -100) > 1);
    assert.eq(P.wheelZoom(1, 500), 1);
    assert.eq(P.toggleTarget(1), 2.5);
    assert.eq(P.toggleTarget(3), 1);
  });

  // ---------------------------------------------------------------------------
  // store.js
  // ---------------------------------------------------------------------------

  test('store: view state sanitizing and legacy tab mapping', function () {
    var v = S.sanitizeView({ activeTab: 'usage', agentGroupMode: 'bogus', expandedAgentIds: [1, 2, 2, 'x', {}] },
                           { agentIds: [2] });
    assert.eq(v.activeTab, 'chats');
    assert.eq(v.agentGroupMode, 'machine');
    assert.deep(v.expandedAgentIds, [2]);
    assert.eq(S.sanitizeView({ activeTab: 'admin-senate' }).activeTab, 'senate', 'Stage 2 tab name maps to Senate');
    assert.eq(S.sanitizeView({ activeTab: 'admin' }).activeTab, 'senate');
    assert.eq(S.sanitizeView({ activeTab: 'senate' }).activeTab, 'senate');
    assert.eq(S.sanitizeView({ activeTab: 'agents' }, { desktop: true }).activeTab, 'chats');
    assert.eq(S.sanitizeView({ activeTab: 'agents' }, { desktop: false }).activeTab, 'agents');
    var sel = S.sanitizeView({ selectedConvId: 9, pendingAgentId: 3, mobileChatView: 'thread' },
                             { convIds: [4], agentIds: [3] });
    assert.eq(sel.selectedConvId, null);
    assert.eq(sel.pendingAgentId, 3);
    assert.eq(sel.mobileChatView, 'thread');
  });

  test('store: round trip and soft retention without a snapshot', function () {
    var s = S.create(S.memoryStorage());
    s.view.save({ activeTab: 'projects', expandedPoolIds: [1, 5], projectStatusFilter: 'archived' });
    var v = s.view.load();
    assert.eq(v.activeTab, 'projects');
    assert.deep(v.expandedPoolIds, [1, 5]);
    assert.eq(v.projectStatusFilter, 'archived');
    assert.deep(s.view.load({ poolIds: [5] }).expandedPoolIds, [5]);
  });

  test('store: drafts save, delete when empty, migrate and survive bad JSON', function () {
    var mem = S.memoryStorage();
    var s = S.create(mem, { now: function () { return 1795868193; } });
    var a = s.drafts.key({ convId: 4 });
    var p = s.drafts.key({ agentId: 7 });
    assert.eq(a, 'lyra.ui.v2.draft.conv:4');
    assert.eq(p, 'lyra.ui.v2.draft.pending:7');
    s.drafts.save(a, { text: 'line 1\nline 2', replyToId: 42, mode: 'jump' });
    assert.deep(s.drafts.load(a), { text: 'line 1\nline 2', replyToId: 42, mode: 'jump', attachments: [], updatedAt: 1795868193 });
    s.drafts.save(a, { text: '', replyToId: 42 });
    assert.eq(s.drafts.load(a).replyToId, 42, 'a reply target alone keeps the draft');
    s.drafts.save(a, { text: '' });
    assert.eq(s.drafts.load(a), null);
    s.drafts.save(p, { text: 'first message' });
    s.drafts.migrate(p, s.drafts.key({ convId: 9 }));
    assert.eq(s.drafts.load(p), null);
    mem.setItem('lyra.ui.v2.draft.conv:5', '{not json');
    assert.eq(s.drafts.load('lyra.ui.v2.draft.conv:5'), null);
  });

  test('store: theme, sidebar, notifications and mutes', function () {
    var v = S.sanitizeView({ theme: 'dark', sidebarCollapsed: true, sidebarWidth: 9999, notify: true,
                             mutedAgentIds: [3, 4, 4] }, { agentIds: [3] });
    assert.eq(v.theme, 'dark'); assert.eq(v.sidebarCollapsed, true); assert.eq(v.sidebarWidth, S.SIDEBAR.max);
    assert.eq(v.notify, true); assert.deep(v.mutedAgentIds, [3]);
    var d = S.sanitizeView({ theme: 'sepia', sidebarCollapsed: 'yes', sidebarWidth: 10, notify: 1 });
    assert.eq(d.theme, null); assert.eq(d.sidebarCollapsed, false); assert.eq(d.sidebarWidth, S.SIDEBAR.min);
    assert.eq(d.notify, false);
    assert.eq(S.sanitizeView({}).sidebarWidth, S.SIDEBAR.initial);
    assert.eq(S.sanitizeView({}).convListWidth, 290);
    assert.eq(S.sanitizeView({convListWidth: 999}).convListWidth, 440);
    assert.eq(S.sanitizeView({convListWidth: 0}).convListWidth, 240);
    assert.deep(S.PROJ_LIST, { min: 240, max: 440, initial: 300 });
    assert.eq(S.sanitizeView({}).projectListWidth, 300);
    assert.eq(S.sanitizeView({projectListWidth: 999}).projectListWidth, 440);
    assert.eq(S.sanitizeView({projectListWidth: 0}).projectListWidth, 240);
    assert.eq(S.sanitizeView({projectListWidth: 365.4}).projectListWidth, 365);
    assert.eq(S.sanitizeView({}).revokedExpanded, false);
    assert.eq(S.sanitizeView({revokedExpanded: true}).revokedExpanded, true);
    assert.eq(S.sanitizeView({taskStatusFilter: 'planning'}).taskStatusFilter, 'planning');
    assert.eq(S.sanitizeView({ taskStatusFilter: 'cancelled' }).taskStatusFilter, 'cancelled');
    var view = {activeProjectId: 3, taskStatusFilter: 'done', taskPage: {project: 3, filter: 'done', page: 2}};
    assert.deep(S.sanitizeView(view).taskPage, view.taskPage);
    [null, {project: 9, filter: 'done', page: 2}, {project: 3, filter: 'bad', page: 2},
      {project: 3, filter: 'done', page: -1}].forEach(function (bad) {
      assert.eq(S.sanitizeView(Object.assign({}, view, {taskPage: bad})).taskPage, null);
    });
  });

  test('store: group unread modes survive reload and ignore stale or invalid overrides', function () {
    var mem = S.memoryStorage();
    var view = S.create(mem).view;
    assert.eq(view.load().groupMentionsOnly, true);
    assert.deep(view.load().groupNotificationOverrides, {});
    view.save({ groupMentionsOnly: false, groupNotificationOverrides: { 3: 'mentions', 4: 'all', 5: 'inherit', 6: 'all', x: 'all' } });
    var back = S.create(mem).view.load({ convIds: [3, 4, 5] });
    assert.eq(back.groupMentionsOnly, false);
    assert.deep(back.groupNotificationOverrides, { 3: 'mentions', 4: 'all' });
    assert.eq(view.load({convIds: [3, 4], hasArchivedConvs: true}).groupNotificationOverrides[6], 'all');
    assert.deep(S.sanitizeView({ groupNotificationOverrides: ['all'] }).groupNotificationOverrides, {});
  });

  test('store: conversation groups (DM Between Agents collapsed by default) and hidden conversations', function () {
    assert.deep(S.sanitizeView({}).collapsedConvGroups, ['team']);
    assert.deep(S.sanitizeView({ collapsedConvGroups: [] }).collapsedConvGroups, [], 'an explicit empty list wins');
    assert.deep(S.sanitizeView({ collapsedConvGroups: ['dm', 'bogus', 'dm', 'pinned'] }).collapsedConvGroups, ['dm', 'pinned']);
    assert.deep(S.sanitizeView({ hiddenConvIds: [3, 4, 'x', 3] }, { convIds: [3, 9] }).hiddenConvIds, [3]);
    assert.deep(S.sanitizeView({ hiddenConvIds: 'nope' }).hiddenConvIds, []);
  });

  test('store: draft images survive, with safe metadata only', function () {
    var s = S.create(S.memoryStorage(), { now: function () { return 5; } });
    var k = s.drafts.key({ convId: 3 });
    s.drafts.save(k, { text: '', attachments: [{ id: 7, filename: 'plot.png', mime_type: 'image/png', size_bytes: 900, x: 1 },
                                              { id: 7 }, { id: -1 }, { id: '8' }, { id: 9, mime_type: 'text/html' }] });
    var d = s.drafts.load(k);
    assert.deep(d.attachments, [{ id: 7, filename: 'plot.png', mime_type: 'image/png', size_bytes: 900 },
                                { id: 9, filename: 'image', mime_type: null, size_bytes: null }]);
    var types = ['text/plain', 'application/octet-stream', 'application/pdf', 'video/mp4', 'audio/wav', 'application/xhtml+xml'];
    s.drafts.save(k, { text: '', attachments: types.map(function (t, i) { return { id: i + 1, filename: 'f' + i, mime_type: t }; }) });
    assert.deep(s.drafts.load(k).attachments.map(function (a) { return a.kind + ' ' + a.mime_type; }),
      types.slice(0, 5).map(function (t) { return 'file ' + t; }).concat('undefined null'));
    s.drafts.save(k, { text: '', attachments: [] });
    assert.eq(s.drafts.load(k), null, 'empty text with no images deletes the draft');
  });

  test('store: storage errors never throw', function () {
    var broken = { getItem: function () { throw new Error('SecurityError'); },
                   setItem: function () { throw new Error('QuotaExceededError'); },
                   removeItem: function () { throw new Error('x'); }, key: function () { return null; }, length: 0 };
    var s = S.create(broken);
    assert.eq(s.safe.set('k', 1), false);
    assert.eq(s.safe.get('k', 'fb'), 'fb');
    assert.eq(s.drafts.save(s.drafts.key({ convId: 1 }), { text: 'x' }), false);
    assert.eq(s.view.load().activeTab, 'chats');
  });

  // ---------------------------------------------------------------------------
  // avatar.js
  // ---------------------------------------------------------------------------

  test('avatar: palette keeps 4.5:1 against white', function () {
    A.PALETTE.forEach(function (p) {
      assert.ok(A.contrast('#ffffff', p.bg) >= 4.5, p.name + ' ' + A.contrast('#ffffff', p.bg).toFixed(2));
    });
  });

  test('avatar: deterministic hue, initials, custom colours and icons', function () {
    var a = A.spec({ handle: 'dario', display_name: 'Dario' });
    assert.deep(A.spec({ handle: 'dario', display_name: 'Other' }).bg, a.bg);
    assert.eq(a.text, 'D');
    assert.eq(A.initials('Echo test agent', 'echo'), 'EA');
    assert.eq(A.initials('', '@claude'), 'C');
    assert.eq(A.initials('\u674e\u767d', null), '\u674e');
    var c = A.spec({ handle: 'x', avatar: { bg: '#FFD60A', fg: '#ffffff', icon: 'star' } });
    assert.eq(c.bg, '#ffd60a');
    assert.eq(c.fg, '#0f1626', 'low-contrast custom fg is replaced');
    assert.eq(c.text, '\u2605');
    var bad = A.spec({ handle: 'x', avatar: { bg: 'red;background:url(x)', icon: '<b>' } });
    assert.eq(bad.custom, false);
    assert.eq(bad.text, 'X');
  });

  test('brand: provider keys, aliases and names', function () {
    assert.eq(B.key('Anthropic'), 'anthropic');
    assert.eq(B.key('kimi'), 'moonshot');
    ['xai', 'grok'].forEach(function (key) {
      assert.eq(B.key(key), 'xai');
      assert.eq(B.providerName(key), 'xAI');
    });
    ['google', 'agy', 'antigravity'].forEach(function (key) {
      assert.eq(B.key(key), 'google');
      assert.eq(B.providerName(key), 'Google');
    });
    assert.eq(B.key('codex'), 'openai');
    ['qwen', 'qwen-code', 'qwen4', 'tongyi', 'alibaba-qwen'].forEach(function (key) {
      assert.eq(B.key(key), 'qwen');
      assert.eq(B.providerName(key), 'Qwen');
    });
    assert.eq(B.key(''), 'other');
    assert.eq(B.providerName('openai'), 'OpenAI');
    assert.eq(B.providerName('deepseek'), 'DeepSeek');
    assert.eq(B.providerName('acme'), 'Acme');
    assert.deep(B.PROVIDERS, ['anthropic', 'openai', 'google', 'gemini', 'meta', 'moonshot', 'deepseek', 'xai', 'qwen']);
  });

  test('avatar: Feishu image avatars use safe paths only', function () {
    assert.eq(A.spec({ handle: 'gem', avatar: { image: '/static/avatars/gem.png', icon: 'gem' } }).image, '/static/avatars/gem.png');
    assert.eq(A.spec({ handle: 'x', avatar: { image: '/static/avatars/../app.js' } }).image, null);
    assert.eq(A.spec({ handle: 'x', avatar: { image: 'https://evil.example/a.png' } }).image, null);
    assert.eq(A.spec({ handle: 'x', avatar: { image: '/static/vendor/katex/x.png' } }).image, null);
    assert.eq(A.imagePath('/static/avatars/kimi.png'), '/static/avatars/kimi.png');
  });

  test('avatar: server formats (preset string, icon and colour, emoji, short text)', function () {
    var preset = A.spec({ handle: 'g', avatar: 'gem' });
    assert.eq(preset.text, '\u25c6');
    assert.eq(preset.custom, true);
    var named = A.spec({ handle: 'g', avatar: { icon: 'moon', color: 'navy' } });
    assert.eq(named.bg, '#1e2f6b');
    assert.eq(named.fg, '#ffffff');
    assert.eq(A.spec({ handle: 'g', avatar: { color: '#0a0' } }).bg, '#00aa00', '#rgb expands');
    assert.eq(A.spec({ handle: 'g', avatar: { icon: 'ab' } }).text, 'AB');
    assert.eq(A.spec({ handle: 'g', avatar: { icon: '\ud83e\udd16' } }).text, '\ud83e\udd16');
    assert.eq(A.spec({ handle: 'g', avatar: { icon: 'toolongtext' } }).text, 'G', 'unknown long text falls back');
    assert.eq(A.spec({ handle: 'g', avatar: { color: 'url(x)' } }).custom, false);
  });

  // ---------------------------------------------------------------------------
  // board.js
  // ---------------------------------------------------------------------------

  test('board: only Owner and Consul roles can manage policy hooks', function () {
    ['admin', 'owner', 'consul'].forEach(role => assert.ok(LB.canManageHooks(role)));
    ['guest', 'senator', 'agent', null].forEach(role => assert.eq(LB.canManageHooks(role), false));
  });

  test('board: quota bars pace against the time left in their window (Task #264)', function () {
    var H = 3600, now = 1796000000;
    var at = function (h) { return String(now + h * H); };
    // The window: the server's win first, else a known name.
    assert.eq(LB.windowSec({ name: 'Weekly window', win: 7200 }), 7200);
    [['5-hour window', 18000], ['Gemini 5-hour', 18000], ['Claude/GPT 5-hour', 18000], ['5h', 18000], ['Session', 18000],
     ['Daily window', 86400], ['Weekly window', 604800], ['Gemini Weekly', 604800], ['Monthly window', 2592000],
     ['Overage', 0], ['Claude window', 0], ['Quota', 0]].forEach(function (c) {
      assert.eq(LB.windowSec({ name: c[0] }), c[1], c[0]);
    });
    // Pace: the share of the window still to run, from an epoch string, a number or an ISO date.
    assert.eq(Math.round(LB.paceOf({ name: 'Weekly window', resets_at: at(28) }, now)), 17);
    assert.eq(Math.round(LB.paceOf({ name: 'Gemini 5-hour', resets_at: new Date((now + 3.33 * H) * 1000).toISOString() }, now)), 67);
    assert.eq(Math.round(LB.paceOf({ name: 'Daily window', resets_at: now + 6 * H }, now)), 25);
    assert.eq(Math.round(LB.paceOf({ name: 'Monthly window', resets_at: at(24 * 15) }, now)), 50);
    assert.eq(LB.paceOf({ name: '5-hour window', resets_at: at(5.2) }, now), 100, 'within 5% of a window: clamped to 100');
    // No pace: unknown window, no reset, an elapsed reset, or one more than a window away.
    assert.eq(LB.paceOf({ name: 'Overage', resets_at: at(1) }, now), null);
    assert.eq(LB.paceOf({ name: 'Weekly window' }, now), null);
    assert.eq(LB.paceOf({ name: 'Weekly window', resets_at: at(0) }, now), null);
    assert.eq(LB.paceOf({ name: 'Weekly window', resets_at: at(-1) }, now), null);
    assert.eq(LB.paceOf({ name: '5-hour window', resets_at: at(5.5) }, now), null);
    assert.eq(LB.paceOf({ name: 'Weekly window', resets_at: 'not a date' }, now), null);
    // Colour: under 10% red whatever the pace; amber 5 or more points behind the pace; the old 30% line without one.
    assert.eq(LB.remClass(24, 17), 'ok', 'ahead of the pace: green although under 30%');
    assert.eq(LB.remClass(48, 67), 'warn', 'behind the pace: amber although over 30%');
    assert.eq(LB.remClass(62.5, 67), 'ok', 'inside the 5-point grace');
    assert.eq(LB.remClass(61.9, 67), 'warn');
    assert.eq(LB.remClass(7, 31), 'bad');
    assert.eq(LB.remClass(9, 2), 'bad', 'the 10% floor wins even far ahead of the pace');
    assert.eq(LB.remClass(24, null), 'warn');
    assert.eq(LB.remClass(31, null), 'ok');
    assert.eq(LB.remClass(9, null), 'bad');
    assert.eq(LB.remClass(null, 50), '');
    // quotaBars carries pace and window; a stale pool keeps the old thresholds and has no pace.
    var real = Date.now() / 1000;
    var soon = function (h) { return String(Math.round(real + h * H)); };
    var pool = { usage: { metrics: [
      { name: 'Gemini Weekly', group: 'Gemini', remaining_pct: 24, resets_at: soon(28) },
      { name: 'Gemini 5-hour', group: 'Gemini', remaining_pct: 48, resets_at: soon(3.33) },
      { name: 'Claude/GPT Weekly', group: 'Claude/GPT', remaining_pct: 7, resets_at: soon(52) },
      { name: 'Claude/GPT 5-hour', group: 'Claude/GPT', remaining_pct: 100 },
    ] } };
    assert.deep(LB.quotaBars(pool).map(function (b) { return [b.label, b.cls, b.pace == null ? null : Math.round(b.pace), b.win]; }),
                [['Week', 'ok', 17, 604800], ['5h', 'warn', 67, 18000], ['Week', 'bad', 31, 604800], ['5h', 'ok', null, 18000]]);
    pool.stale = true;
    assert.deep(LB.quotaBars(pool).map(function (b) { return [b.cls, b.pace]; }), [['warn', null], ['ok', null], ['bad', null], ['ok', null]]);
    var served = LB.quotaBars({ usage: { metrics: [{ name: 'Weekly window', remaining_pct: 50, win: 86400, resets_at: soon(12) }] } })[0];
    assert.eq(served.win, 86400, "the server's window wins over the name");
    assert.eq(Math.round(served.pace), 50);
    assert.eq(LB.resetAt(''), null);
    assert.eq(LB.resetAt('1796000000'), 1796000000);
    assert.eq(LB.resetAt('2026-12-11T00:00:00Z'), Date.parse('2026-12-11T00:00:00Z') / 1000);
  });

  test('board: pool cards show the primary and the 5 h window as remaining-quota bars', function () {
    var bars = LB.quotaBars({ usage: { metrics: [{ name: '5-hour window', used_pct: 82 }, { name: 'Weekly window', used_pct: 40 }] } });
    assert.deep(bars.map(function (b) { return [b.label, b.remaining, b.cls, b.short]; }),
                [['Week', 60, 'ok', false], ['5h', 18, 'warn', true]]);
    assert.eq(LB.quotaBars({ usage: { metrics: [{ name: 'Session', remaining_pct: 5 }, { name: 'Monthly', remaining_pct: 50 }] } })
      .map(function (b) { return b.label + ':' + b.cls; }).join(','), 'Monthly:ok,Session:bad');
    assert.eq(LB.quotaBars({ usage: { metrics: [{ name: 'Weekly window', used_pct: 10 }] } }).length, 1);
    assert.eq(LB.quotaBars({ usage: { metrics: [{ name: '5h', used_pct: 50 }] } })[0].label, '5h');
    assert.eq(LB.quotaBars({}).length, 0);
    assert.eq(LB.quotaBars({ usage: { metrics: [{ name: 'Weekly' }] } }).length, 0, 'metrics without numbers are skipped');
    ['5h', '5-hour window', '5 hours', 'Five-hour limit', 'Session'].forEach(function (n) { assert.ok(LB.isShortWindow(n), n); });
    ['15h rolling', 'Weekly window', 'Monthly'].forEach(function (n) { assert.ok(!LB.isShortWindow(n), n); });

    var grouped = LB.quotaBars({
      usage: {
        metrics: [
          { name: 'Gemini Weekly', group: 'Gemini', remaining_pct: 86 },
          { name: 'Gemini 5-hour', group: 'Gemini', remaining_pct: 81 },
          { name: 'Claude/GPT Weekly', group: 'Claude/GPT', remaining_pct: 95 },
          { name: 'Claude/GPT 5-hour', group: 'Claude/GPT', remaining_pct: 100 },
        ],
      },
    });
    assert.deep(grouped.map(function (b) { return [b.group, b.label, b.remaining, b.cls, b.short]; }), [
      ['Gemini', 'Week', 86, 'ok', false],
      ['Gemini', '5h', 81, 'ok', true],
      ['Claude/GPT', 'Week', 95, 'ok', false],
      ['Claude/GPT', '5h', 100, 'ok', true],
    ]);

    var singleGrouped = LB.quotaBars({
      usage: {
        metrics: [
          { name: 'Gemini Weekly', group: 'Gemini', remaining_pct: 60 },
          { name: 'Gemini 5-hour', group: 'Gemini', remaining_pct: 18 },
        ],
      },
    });
    assert.deep(singleGrouped.map(function (b) { return [b.group, b.label, b.remaining, b.cls, b.short]; }), [
      [undefined, 'Week', 60, 'ok', false],
      [undefined, '5h', 18, 'warn', true],
    ]);

    assert.deep(LB.quotaLowInfo({
      usage: {
        metrics: [
          { name: 'Gemini Weekly', group: 'Gemini', remaining_pct: 5 },
          { name: 'Claude/GPT Weekly', group: 'Claude/GPT', remaining_pct: 1 },
        ],
      },
    }), { remaining: 1, group: 'Claude/GPT' });
    assert.deep(LB.quotaLowInfo({
      usage: { metrics: [{ name: 'Gemini Weekly', group: 'Gemini', remaining_pct: 5 }] },
    }), { remaining: 5, group: null });
    assert.deep(LB.quotaLowInfo({
      usage: { metrics: [{ name: 'Weekly window', remaining_pct: 8 }] },
    }), { remaining: 8, group: null });
    assert.eq(LB.quotaLowInfo({ usage: { metrics: [] } }), null);
    var localPool = {
      pool_kind: 'local',
      usage: { metrics: [{ name: '5-hour window', remaining_pct: 1, resets_at: String(Math.round(Date.now() / 1000 + 3600)) }] },
    };
    assert.eq(LB.quotaBars(localPool).length, 0, 'local pools never pace');
    localPool = {
      pool_kind: 'local',
      local_info: { model: 'Qwen4-35B-A3B', quant: 'UD-Q4_K_XL', vram_used_gb: 31.5, vram_total_gb: 31.8 },
      usage: { metrics: [{ name: '5-hour window', remaining_pct: 1 }] },
    };
    assert.eq(LB.isLocalPool(localPool), true);
    assert.eq(LB.isLocalPool({ pool_kind: 'cloud' }), false);
    assert.eq(LB.quotaBars(localPool).length, 0, 'local pools never render cloud quota bars');
    assert.eq(LB.quotaLevels(localPool).length, 0, 'local pools have no quota levels');
    assert.eq(LB.quotaLowInfo(localPool), null, 'local pools never trigger low quota alerts');
    assert.eq(LB.providerPoolCountText([localPool], 1), '1 local, 1 online');
    assert.eq(LB.providerPoolCountText([localPool, localPool], 3), '2 local, 3 online');
    assert.eq(LB.providerPoolCountText([{ pool_kind: 'cloud' }, localPool], 2), '1 account · 1 local, 2 online');
    assert.eq(LB.providerPoolCountText([{ pool_kind: 'cloud' }, { pool_kind: 'cloud' }, localPool], 4), '2 accounts · 1 local, 4 online');
    assert.eq(LB.providerPoolCountText([{ pool_kind: 'cloud' }], 1), '1 account, 1 online');
    assert.eq(LB.providerPoolCountText([], 0), '0 accounts, 0 online');
    assert.eq(LB.providerPoolCountText([], 0, 1), '1 MCP · on-demand');
    assert.eq(LB.providerPoolCountText([{}, {}], 6, 1), '2 accounts · 1 MCP, 6 online');
  });

  test('board: conversation groups, hidden DMs, agent DM paging and owner-only unread', function () {
    var convs = [
      { id: 1, kind: 'owner_agent', pinned: true, unread_count: 2, last: { created_at: 5 } },
      { id: 2, kind: 'owner_agent', unread_count: 1, last: { created_at: 9 } },
      { id: 3, kind: 'owner_agent', last: { created_at: 8 } },
    ];
    for (var i = 0; i < 7; i++) {
      convs.push({ id: 10 + i, kind: 'agent_agent', unread_count: 4, last: { created_at: 100 + i },
                   members: [{ id: 7, kind: 'agent' }, { id: 20 + i, kind: 'agent' }] });
    }
    var g = LB.convGroups(convs, { hiddenIds: [3], page: 1 });
    assert.deep(g.pinned.map(function (c) { return c.id; }), [1]);
    assert.deep(g.dm.map(function (c) { return c.id; }), [2], 'hidden DM excluded');
    assert.deep(g.team.map(function (c) { return c.id; }), [16, 15, 14, 13, 12], 'newest first, five per page');
    assert.eq(g.pages, 2);
    var g2 = LB.convGroups(convs, { page: 9 });
    assert.eq(g2.page, 2);
    assert.deep(g2.team.map(function (c) { return c.id; }), [11, 10]);
    assert.eq(LB.convGroups(convs, { hiddenIds: [1] }).pinned.length, 1, 'pinned cannot be hidden');
    assert.eq(convs.reduce(function (n, c) { return n + LB.ownerUnread(c); }, 0), 3, 'agent-to-agent unread never counts');
    assert.deep(LB.teamDmsWith(convs, 22).map(function (c) { return c.id; }), [12]);
    assert.eq(LB.teamDmsWith(convs, 7).length, 7);
    assert.deep(LB.paginate([1, 2, 3], 0, 5), { items: [1, 2, 3], page: 1, pages: 1 });
  });

  test('board: task page slots keep both ends and seven positions', function () {
    var tasks = Array.from({length: 101}, function (_, i) { return i + 1; });
    assert.deep(LB.paginate(tasks, 12, 10), {items: [101], page: 11, pages: 11});
    assert.deep(LB.pagerSlots(1, 1), [1]);
    assert.deep(LB.pagerSlots(3, 7), [1, 2, 3, 4, 5, 6, 7]);
    assert.deep(LB.pagerSlots(5, 8), [1, 0, 4, 5, 6, 7, 8]);
    [1, 4].forEach(function (page) { assert.deep(LB.pagerSlots(page, 11), [1, 2, 3, 4, 5, 0, 11]); });
    [5, 6, 7].forEach(function (page) { assert.deep(LB.pagerSlots(page, 11), [1, 0, page - 1, page, page + 1, 0, 11]); });
    [8, 11].forEach(function (page) { assert.deep(LB.pagerSlots(page, 11), [1, 0, 7, 8, 9, 10, 11]); });
  });

  test('board: attachment references and the 10 MB cap', function () {
    assert.eq(LB.attachmentRef({ id: 12, filename: 'plot.png' }), '[Attachment #12: plot.png]');
    assert.eq(LB.attachmentRef({ id: 3, filename: 'a]b\nc.png' }), '[Attachment #3: a b c.png]');
    assert.eq(LB.attachmentRef({ id: 4 }, 'fallback.png'), '[Attachment #4: fallback.png]');
    assert.eq(LB.ATTACHMENT_CAP, 10485760);
    assert.eq(LB.attachmentLimit({}), 10485760);
    assert.eq(LB.attachmentLimit({ max_attachment_bytes: 52428800 }), 10485760, 'never above 10 MB');
    assert.eq(LB.attachmentLimit({ max_attachment_bytes: 5242880 }), 5242880);
    assert.eq(LB.mbLabel(10485760), '10 MB');
    assert.eq(LB.mbLabel(5242880), '5 MB');
    assert.eq(LB.mbLabel(1572864), '1.5 MB');
  });

  // ---------------------------------------------------------------------------
  // lifecycle.js
  // ---------------------------------------------------------------------------

  test('lifecycle: compact receipts follow the delivery state', function () {
    var base = { id: 10, conversation_id: 1, recipient: { id: 2 }, state: 'waiting', queue_position: 2 };
    var r = L.receipt({ local: 'sending' });
    assert.eq(r.kind, 'sending'); assert.eq(r.checks, 0); assert.eq(r.label, 'Sending\u2026');
    assert.eq(L.receipt({ local: 'send_failed', local_error: 'offline' }).label, 'Not sent: offline');
    r = L.receipt(base);
    assert.eq(r.kind, 'server'); assert.eq(r.checks, 1); assert.eq(r.label, 'Server, #2 in queue');
    assert.deep(r.actions, ['cancel']);
    assert.eq(L.receipt(Object.assign({}, base, { queue_position: 1 })).label, 'Server');
    var d = Object.assign({}, base, { state: 'delivered', delivered_at: 1000 });
    r = L.receipt(d);
    assert.eq(r.kind, 'read'); assert.eq(r.checks, 2); assert.eq(r.label, 'Agent read'); assert.deep(r.actions, ['details']);
    assert.eq(L.receipt(d, { replied: true }).kind, 'replied');
    assert.deep(L.receipt(base, { isMcp: true }),
      { kind: 'server', checks: 1, label: 'Unread', tone: 'muted', actions: ['cancel'] });
    assert.deep(L.receipt(d, { isMcp: true }),
      { kind: 'read', checks: 2, label: 'Read', tone: 'ok', actions: ['details'] });
    assert.eq(L.receipt(d, { isMcp: true, replied: true }).kind, 'replied');
    r = L.receipt(Object.assign({}, base, { state: 'unconfirmed' }));
    assert.eq(r.tone, 'warn'); assert.deep(r.actions, ['retry', 'details']);
    assert.eq(L.receipt(Object.assign({}, base, { state: 'failed', state_reason: 'timeout' })).label, 'Failed: timeout');
    r = L.receipt(Object.assign({}, base, { state: 'cancelled' }));
    assert.eq(r.label, 'Cancelled'); assert.eq(r.checks, 0);
  });

  test('lifecycle: live bubble only while the agent is on it', function () {
    var d = { id: 10, conversation_id: 1, recipient: { id: 2 }, state: 'delivered', delivered_at: 1000 };
    assert.eq(L.live(d, { now: 1010 }), null, 'no progress, no live bubble');
    var think = Object.assign({}, d, { progress: { phase: 'thinking' } });
    var info = L.live(think, { now: 1065 });
    assert.eq(info.phase, 'thinking'); assert.eq(info.label, 'Thinking'); assert.eq(info.elapsed, 65);
    assert.eq(L.clock(65), '1:05'); assert.eq(L.clock(3725), '1:02:05');
    var work = Object.assign({}, d, { progress: { phase: 'working', summary: 'Auditing', bullets: [{ text: 'a', state: 'done' }] } });
    assert.eq(L.live(work).label, 'Auditing');
    assert.eq(L.live(work, { replied: true }), null, 'the reply replaces the live bubble');
    assert.eq(L.live(Object.assign({}, work, { state: 'waiting' })), null);
    var ask = Object.assign({}, d, { progress: { phase: 'input_required', summary: 'Which branch?' } });
    assert.eq(L.live(ask).label, 'Needs your input: Which branch?');
    assert.eq(L.live(work, { agentStatus: 'stalled', now: 1000 }).stalled, true);
  });

  test('lifecycle: reply detection and progress cleaning', function () {
    var sent = { id: 10, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 } };
    assert.eq(L.replied(sent, [sent]), false);
    assert.eq(L.replied(sent, [sent, { id: 11, conversation_id: 1, sender: { id: 2 } }]), true);
    assert.eq(L.replied(sent, [sent, { id: 12, conversation_id: 1, sender: { id: 1 }, reply_to: { id: 10 } }]), true);
    assert.eq(L.replied(sent, [{ id: 9, conversation_id: 1, sender: { id: 2 } }, sent]), false);
    // Out-of-order reply targeting an earlier message (< msg.id) MUST NOT mark a newer turn as replied!
    var olderTurn = { id: 9, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 } };
    var lateOldReply = { id: 13, conversation_id: 1, sender: { id: 2 }, reply_to: { id: 9 } };
    var workingNew = { id: 10, conversation_id: 1, recipient: { id: 2 }, sender: { id: 1 }, state: 'delivered',
                       progress: { phase: 'working', summary: 'Break in' } };
    assert.eq(L.replied(sent, [olderTurn, sent, lateOldReply]), false, 'explicit reply to older message must not mark newer message replied');
    assert.eq(L.replied(olderTurn, [olderTurn, sent, lateOldReply]), true, 'explicit reply_to still marks its own target replied');
    assert.ok(L.live(workingNew, { replied: L.replied(workingNew, [olderTurn, workingNew, lateOldReply]), agentStatus: 'working' }) !== null,
      'live bubble stays visible while break-in turn executes');
    // Coalesced batch anchor reply (reply_to.id > msg.id) still counts as replied for earlier batch members.
    assert.eq(L.replied(sent, [sent, { id: 11, conversation_id: 1, sender: { id: 1 } }, { id: 14, conversation_id: 1, sender: { id: 2 }, reply_to: { id: 11 } }]), true);
    assert.eq(L.replied(Object.assign({}, sent, { reactions: [{ by: 1, emoji: '👍' }] }), [sent]), false);
    assert.eq(L.replied(Object.assign({}, sent, { recipient: { id: 1 }, reactions: [{ by: 1, emoji: '👍' }] }), [sent]), false);
    assert.eq(L.replied(Object.assign({}, sent, { reactions: [{ by: 2, emoji: '👍' }] }), [sent]), true);
    var c = L.cleanProgress({ phase: 'working', summary: 's', bullets: [{ text: 'x', status: 'weird' }, { text: '' }, 3] });
    assert.deep(c.bullets, [{ text: 'x', status: 'pending' }]);
    assert.eq(L.cleanProgress({ phase: 'hacking' }), null);
    // Optional full_text: keep newlines & tabs, strip other control chars, clip at 2000 with ellipsis, omit when empty or equal to text.
    var over = 'echo start\n\t' + 'a'.repeat(2050);
    var longSum = 'Inspect build output for ' + 'x'.repeat(240);
    var cleanedFt = L.cleanProgress({
      phase: 'working',
      bullets: [
        { text: 'echo a', state: 'done', full_text: 'echo\x00\x07\x1b a' },
        { text: 'empty', state: 'done', full_text: '  \x07\n  ' },
        { text: 'echo multi', state: 'done', full_text: 'echo\r\n\tmulti\x0bline', summary: 'Run\r\n\tmulti\x07  summary' },
        { text: 'long cmd', state: 'active', full_text: over, summary: longSum },
        { text: 'blank sum', state: 'done', summary: '   \x07\n  ' },
      ],
    });
    assert.eq(cleanedFt.bullets[0].full_text, undefined, 'equal after control-char scrub is omitted');
    assert.eq(cleanedFt.bullets[1].full_text, undefined, 'control/whitespace-only full_text is omitted');
    assert.eq(cleanedFt.bullets[2].full_text, 'echo\n\tmultiline', 'preserves newline and tab cleanly');
    assert.eq(cleanedFt.bullets[2].summary, 'Run multi summary', 'normalizes summary to single line without control chars');
    assert.eq(cleanedFt.bullets[3].full_text.length, 2000);
    assert.ok(cleanedFt.bullets[3].full_text.endsWith('\u2026'), 'clips >2000 full_text with trailing ellipsis');
    assert.eq(cleanedFt.bullets[3].summary.length, 240, 'Task #257: two lines of intent, up to 240 characters');
    assert.ok(cleanedFt.bullets[3].summary.endsWith('\u2026'), 'clips >240 summary with trailing ellipsis');
    assert.eq(cleanedFt.bullets[4].summary, undefined, 'whitespace/control-only summary is omitted');
  });

  test('lifecycle: server progress (bullet state, stale flag)', function () {
    var command = 'git diff -- ' + 'directory/'.repeat(17) + 'report.html';
    var longRow = L.cleanProgress({phase:'working', bullets:[{state:'active', tag:'git', text:command}]}).bullets[0];
    assert.deep(longRow, {text:command, status:'active', tag:'git'});
    var p = L.cleanProgress({ phase: 'working', summary: 'Auditing', updated_at: 1000, stale: true,
                              bullets: [{ text: 'a', state: 'done' }, { text: 'b', state: 'active' }, { text: 'c', state: 'pending' }] });
    assert.deep(p.bullets.map(function (b) { return b.status; }), ['done', 'active', 'pending']);
    assert.eq(p.stale, true);
    assert.eq(L.cleanProgress({ phase: 'working', stale: 'yes' }).stale, false, 'only a real true counts');
    assert.eq(L.cleanProgress({ phase: 'input_required' }).phase, 'input_required');
    var m = { id: 10, conversation_id: 1, recipient: { id: 2 }, state: 'delivered', delivered_at: 900,
              progress: { phase: 'working', summary: 'Auditing', updated_at: 1000, stale: true } };
    var info = L.live(m, { now: 1000 + 300 });
    assert.eq(info.phase, 'working');
    assert.eq(info.stale, true);
    assert.eq(info.label, 'No update for 5 min: Auditing');
    var fresh = L.live(Object.assign({}, m, { progress: { phase: 'thinking', updated_at: 1290 } }), { now: 1300 });
    assert.ok(!fresh.stale, 'fresh progress is not stale');
    assert.eq(fresh.label, 'Thinking');
  });

  test('lifecycle: summary mode preference, restricted localStorage fallback, and client summary mapper (Task #170)', function () {
    var origDesc = Object.getOwnPropertyDescriptor(g, 'localStorage');
    try {
      // Restricted environment: throwing localStorage getter must fall back cleanly to in-memory mode.
      Object.defineProperty(g, 'localStorage', {
        configurable: true,
        get: function () { throw new Error('SecurityError'); },
      });
      assert.eq(L.setProgressMode('detail'), 'detail');
      assert.eq(L.getProgressMode(), 'detail');
      assert.eq(L.setProgressMode('summary'), 'summary');
      assert.eq(L.getProgressMode(), 'summary');
      assert.eq(L.setProgressMode('weird'), 'detail');
      assert.eq(L.getProgressMode(), 'detail');
    } finally {
      if (origDesc) Object.defineProperty(g, 'localStorage', origDesc);
      else delete g.localStorage;
    }

    assert.eq(L.hasRichBullets([]), false);
    assert.eq(L.hasRichBullets([
      { text: 'Read a file \u00d72', status: 'done' },
      { text: 'Used a tool', status: 'active' },
      { text: 'Ran a command (failed)', status: 'done' },
    ]), false, 'coarse-only guest/shared bullets stay non-toggleable');
    assert.eq(L.hasRichBullets([{ text: 'Read a file', status: 'done', tag: 'read' }]), true);
    assert.eq(L.hasRichBullets([{ text: 'github / list_prs \u2014 repo=lyra', status: 'active' }]), true);

    var rich = [
      { tag: 'read', status: 'done', text: '/workspace/a/server/static/app.js' },
      { tag: 'read', status: 'done', text: '/workspace/b/server/static/app.js' },
      { tag: 'read', status: 'done', text: 'Read a file' },
      { tag: 'edit', status: 'done', text: 'C:\\repo\\static\\lifecycle.js' },
      { tag: 'edit', status: 'done', text: '<outside workspace>' },
      { tag: 'delete', status: 'done', text: '/tmp/old.log' },
      { tag: 'move', status: 'done', text: '/tmp/old.js \u2192 /tmp/new.js' },
      { tag: 'search', status: 'done', text: 'MODE_KEY \u2014 /workspace/server/static' },
      { tag: 'search', status: 'done', text: 'lyra dark mode contrast' },
      { tag: 'fetch', status: 'done', text: 'https://lyra.example/docs/progress' },
      { tag: 'Get-Date', status: 'done', text: 'Get-Date -Format o' },
      { tag: 'git', status: 'done', text: 'git status' },
      { tag: 'git', status: 'done', text: 'git diff --check' },
      { tag: 'python3', status: 'done', text: 'python3 -m unittest \u00d72' },
      { tag: 'pytest', status: 'done', text: 'pytest -q server/tests (failed)' },
      { tag: 'execute', status: 'done', text: 'ls -la /workspace' },
      { tag: 'bash', status: 'done', text: 'Permission denied (read_only)' },
      { status: 'done', text: 'github / list_prs \u2014 state=open' },
      { status: 'active', text: 'MCP server inspection without delimiter' },
    ];
    assert.deep(L.summarizeBullets(rich), [
      { text: 'Read app.js \u00d72', status: 'done' },
      { text: 'Read a file', status: 'done' },
      { text: 'Edited lifecycle.js', status: 'done' },
      { text: 'Edited a file', status: 'done' },
      { text: 'Deleted old.log', status: 'done' },
      { text: 'Moved new.js', status: 'done' },
      { text: 'Searched files', status: 'done' },
      { text: 'Searched the web', status: 'done' },
      { text: 'Fetched a page', status: 'done' },
      { text: 'Ran Get-Date', status: 'done' },
      { text: 'Ran git \u00d72', status: 'done' },
      { text: 'Ran python3 \u00d72', status: 'done' },
      { text: 'Ran pytest (failed)', status: 'done' },
      { text: 'Ran a command', status: 'done' },
      { text: 'Permission denied', status: 'done' },
      { text: 'github / list_prs', status: 'done' },
      { text: 'MCP server inspection without delimiter', status: 'active' },
    ]);

    var denied = [
      { tag: 'edit', status: 'done', text: 'Permission denied (read-only)' },
      { tag: 'delete', status: 'done', text: 'Permission denied (read-only)' },
      { tag: 'execute', status: 'done', text: 'Permission denied (workspace-only)' },
      { tag: 'search', status: 'done', text: 'Permission denied (no-tools)' },
      { tag: 'read', status: 'done', text: 'Permission denied (no-tools)' },
      { tag: 'move', status: 'done', text: 'Permission denied (read-only)' },
      { tag: 'fetch', status: 'done', text: 'Permission denied (no-tools)' },
    ];
    denied.forEach(function (d) {
      assert.eq(L.summarizeBullet(d).text, 'Permission denied', d.tag + ': denied stays Permission denied');
    });
    assert.deep(L.summarizeBullets(denied), [{ text: 'Permission denied \u00d77', status: 'done' }]);

    // Summary mode prefers bullet.summary over generic Ran <program>, preserves full_text & xN collapse,
    // and keeps Permission denied precedent over summary.
    var intentBullets = [
      { tag: 'python3', status: 'done', text: 'python3 -c "print(1)"', summary: 'Verify config parser', full_text: 'python3 -c\n"print(1)"' },
      { tag: 'python3', status: 'done', text: 'python3 -c "print(2)"', summary: 'Verify config parser', full_text: 'python3 -c\n"print(2)"' },
      { tag: 'bash', status: 'done', text: 'curl -s https://example.com (failed)', summary: 'Check health endpoint' },
      { tag: 'bash', status: 'done', text: 'Permission denied (read_only)', summary: 'Ignored denied intent' },
    ];
    assert.deep(L.summarizeBullets(intentBullets), [
      { text: 'Verify config parser \u00d72', status: 'done', full_text: 'python3 -c\n"print(2)"' },
      { text: 'Check health endpoint (failed)', status: 'done' },
      { text: 'Permission denied', status: 'done' },
    ]);
    assert.eq(L.hasRichBullets([{ text: 'Ran a command', status: 'done', summary: 'Inspect repo' }]), true);
  });

  // ---------------------------------------------------------------------------
  // Wave 2: callouts, question cards, group chats, servers, world map
  // ---------------------------------------------------------------------------

  var W = g.LyraWorldMap;

  function qfence(obj) { return '```lyra-questions\n' + (typeof obj === 'string' ? obj : JSON.stringify(obj)) + '\n```'; }

  test('markdown: GitHub callouts for the five kinds, with nested blocks', function () {
    M.CALLOUTS.forEach(function (k) {
      var b = M.parse('> [!' + k.toUpperCase() + ']\n> Body **bold**');
      assert.eq(b[0].type, 'callout', k);
      assert.eq(b[0].kind, k);
      assert.deep(types(b[0].children), ['paragraph']);
    });
    var mixed = M.parse('> [!tip] Inline start\n> - one\n> - two');
    assert.eq(mixed[0].kind, 'tip', 'case-insensitive marker');
    assert.deep(types(mixed[0].children), ['paragraph', 'list'], 'text after the marker starts the body');
    assert.eq(M.parse('> [!NOTE]')[0].children.length, 0, 'an empty callout keeps its label');
    assert.eq(M.parse('> [!DANGER]\n> x')[0].type, 'quote', 'unknown kinds stay quotes');
    assert.eq(M.parse('> plain\n> [!NOTE]')[0].type, 'quote', 'the marker must open the quote');
  });

  test('markdown: lyra-questions fences become question cards; malformed JSON stays code', function () {
    var spec = { title: 'Setup', questions: [
      { id: 'split', label: 'Which split?', type: 'choice', options: ['Val', 'Test', 'Val'], allow_other: true, required: true },
      { label: 'Metrics', type: 'multi', options: ['Acc', 2] },
      { label: '  Notes \n please ', placeholder: 'Optional' }] };
    var b = M.parse('Intro\n\n' + qfence(spec));
    assert.deep(types(b), ['paragraph', 'questions']);
    var s = b[1].spec;
    assert.eq(s.title, 'Setup');
    assert.deep(s.questions.map(function (q) { return q.id; }), ['split', 'q2', 'q3'], 'ids default to q<n>');
    assert.deep(s.questions.map(function (q) { return q.type; }), ['choice', 'multi', 'text'], 'type defaults to text');
    assert.deep(s.questions[0].options, ['Val', 'Test'], 'options deduplicated');
    assert.deep(s.questions[1].options, ['Acc', '2'], 'numbers become text');
    assert.eq(s.questions[2].label, 'Notes please', 'whitespace collapsed');
    assert.eq(s.questions[0].allowOther, true);
    assert.eq(s.questions[2].allowOther, false, 'text questions never have Other');
    var dup = M.parseQuestions(JSON.stringify({ questions: [{ id: 'a', label: 'x' }, { id: 'a', label: 'y' }] }));
    assert.deep(dup.questions.map(function (q) { return q.id; }), ['a', 'a-2'], 'duplicate ids made unique');
    [
      '{oops',                                                     // not JSON
      '[]', '{}', '{"questions": []}', '{"questions": "x"}',       // wrong shapes
      JSON.stringify({ questions: [{ type: 'text' }] }),           // no label
      JSON.stringify({ questions: [{ label: 'x', type: 'slider' }] }),
      JSON.stringify({ questions: [{ label: 'x', type: 'choice' }] }),                 // choice without options or Other
      JSON.stringify({ questions: [{ label: 'x', type: 'choice', options: [true] }] }),
      JSON.stringify({ title: 3, questions: [{ label: 'x' }] }),
      JSON.stringify({ questions: new Array(13).fill({ label: 'x' }) }),              // more than 12
    ].forEach(function (src) {
      assert.eq(M.parseQuestions(src), null, src.slice(0, 40));
      assert.eq(M.parse(qfence(src))[0].type, 'code', 'falls back to code: ' + src.slice(0, 30));
    });
    var code = M.parse(qfence('{oops'))[0];
    assert.eq(code.lang, 'lyra-questions');
    assert.eq(code.text, '{oops', 'literal text kept');
    assert.eq(M.parse('```json\n' + JSON.stringify(spec) + '\n```')[0].type, 'code', 'only the lyra-questions tag');
    assert.eq(M.QUESTIONS_LANG, 'lyra-questions', 'canonical exported language stays plural');
    assert.eq(M.parse('```lyra-question\n' + JSON.stringify(spec) + '\n```')[0].type, 'questions', 'singular alias');
    assert.eq(M.parse('```Lyra-Question\n' + JSON.stringify(spec) + '\n```')[0].type, 'questions', 'singular alias case-insensitive');
    var badSing = M.parse('```lyra-question\n{oops\n```')[0];
    assert.eq(badSing.type, 'code', 'malformed singular falls back to code');
    assert.eq(badSing.lang, 'lyra-question', 'malformed singular keeps lang');
    assert.eq(M.parse('```lyra-question-cards\n' + JSON.stringify(spec) + '\n```')[0].type, 'code', 'non-alias prefix stays code');
  });

  test('question cards: the shared spec fixture matches the server parser (Task #67)', function () {
    var cases = g.QUESTION_SPEC_CASES || [];
    assert.ok(cases.length >= 20, 'fixture loaded');
    cases.forEach(function (c) {
      var s = M.parseQuestions(c.src);
      assert.eq(!!s, c.valid, 'validity: ' + c.src.slice(0, 60));
      if (!s) return;
      assert.eq(s.title, c.title, 'title: ' + c.src.slice(0, 40));
      assert.eq(s.questions.length, c.count, 'count: ' + c.src.slice(0, 40));
      assert.deep(s.can_answer, c.can_answer, 'can_answer: ' + c.src.slice(0, 40));
    });
  });

  test('question cards: reply classification agrees with the server', function () {
    assert.ok(g.QUESTION_REPLY_CASES.length > 0);
    g.QUESTION_REPLY_CASES.forEach(function (sample) {
      var spec = M.parseQuestions(JSON.stringify({title: sample.title, questions: [{id: 'branch', label: 'Which branch?'}]}));
      var result = M.readQuestionReply(spec, sample.body);
      assert.eq(result ? result.state : null, sample.state, sample.body);
      assert.eq(result && result.state === 'deferred' ? result.note : null, sample.note, sample.body);
    });
    g.QUESTION_REPLY_ORDER_CASES.forEach(function (sample) {
      var spec = M.parseQuestions(JSON.stringify({title: sample.title, questions: [{label: 'Which branch?'}]}));
      var card = {id: 10};
      var replies = sample.bodies.map(function (body, index) {
        return {id: 11 + index, sender: {kind: 'owner', id: 1}, reply_to: card, body: body};
      });
      var first = LB.firstQuestionReply(card, replies.reverse(), 1, spec, M.readQuestionReply);
      assert.eq(first.reply.id, 12);
      assert.eq(first.shown.state, sample.state);
      assert.eq(first.shown.note || null, sample.note);
    });
  });

  test('only permitted historical replies close cards at the inclusive reply boundary', function () {
    var spec = M.parseQuestions(JSON.stringify({title: 'Split', questions: [{label: 'Which?'}]}));
    var card = {id: 8}, owner = {kind: 'owner', id: 1};
    var reply = {id: 12, reply_to: card, body: 'Discussed offline.', sender: owner};
    function match(cutoff) { return LB.firstQuestionReply(card, [reply], 1, spec, M.readQuestionReply, 1, cutoff); }
    assert.eq(match(null), null);
    assert.eq(match(11), null);
    assert.eq(match(12).shown.state, 'replied');
    reply.sender = {kind: 'agent', id: 4};
    assert.eq(match(12), null);
    reply.sender = owner;
    reply.closed_card_indices = [0];
    assert.eq(match(12), null);
    reply.closed_card_indices = [1];
    reply.body = '**Answers: Split**\n- **Which?** Left';
    assert.eq(match(12).shown.state, 'answered');
    reply.body = '**Deferred: Split**\nNeed a figure';
    assert.eq(match(11).shown.state, 'deferred');
  });

  test('question cards: cancelled replies do not count in readAnswers or firstQuestionReply (Task #87)', function () {
    var spec = M.parseQuestions(JSON.stringify({title: 'Reopen', questions: [{label: 'Which?'}]}));
    var owner = {kind: 'owner', id: 1};
    var card = {id: 20, question_replies: {'0': {id: 21, state: 'cancelled', reply_to: {id: 20},
      sender: owner, body: '**Answers: Reopen**\n- **Which?** Cancelled cached'}}};
    var cancelledAnswer = {id: 21, state: 'cancelled', reply_to: card, sender: owner,
      body: '**Answers: Reopen**\n- **Which?** First'};
    var cancelledDefer = {id: 22, state: 'cancelled', reply_to: card, sender: owner,
      body: '**Deferred: Reopen**\nHold on'};
    var validAnswer = {id: 23, state: 'waiting', reply_to: card, sender: owner,
      body: '**Answers: Reopen**\n- **Which?** Final'};
    assert.eq(LB.firstQuestionReply(card, [cancelledAnswer, cancelledDefer], 1, spec, M.readQuestionReply, 0, 25), null);
    assert.eq(LB.questionsAnswered(card, [cancelledAnswer], 1, spec, M.readAnswers), false);
    assert.eq(LB.questionsAnswered(card, [cancelledAnswer, cancelledDefer], 1, spec, M.readQuestionReply), false);
    var picked = LB.firstQuestionReply(card, [cancelledAnswer, cancelledDefer, validAnswer], 1, spec, M.readQuestionReply, 0);
    assert.eq(picked.reply.id, 23);
    assert.eq(picked.shown.state, 'answered');
  });

  test('question cards: long options keep distinct suffixes and round-trip through defaults', function () {
    var prefix = 'a'.repeat(120);
    var first = prefix + 'A';
    var second = prefix + 'B';
    var limit = 'b'.repeat(299) + String.fromCodePoint(0x1f600);
    var spec = M.parseQuestions(JSON.stringify({ questions: [
      { id: 'one', label: 'Pick', type: 'choice', options: [first, second], 'default': second },
      { id: 'many', label: 'Choose', type: 'multi', options: [prefix, limit, limit + 'z'], 'default': [prefix, limit + 'z'] }
    ] }));
    assert.deep(spec.questions[0].options, [first, second]);
    assert.deep(spec.questions[1].options, [prefix, limit]);
    var answers = M.initialAnswers(spec);
    assert.deep(answers.one.picks, [second]);
    assert.deep(answers.many.picks, [prefix, limit]);
    assert.deep(M.readAnswers(spec, M.formatAnswers(spec, answers)), { one: second, many: prefix + ', ' + limit });
  });

  test('question cards: a clipped space still matches both scalar and array defaults', function () {
    var raw = 'word '.repeat(59) + 'last X';
    var expected = raw.slice(0, 300);
    var spec = M.parseQuestions(JSON.stringify({ questions: [
      { id: 'one', label: 'One', type: 'choice', options: [raw], 'default': raw, required: true },
      { id: 'many', label: 'Many', type: 'multi', options: [raw], 'default': [raw], required: true }
    ] }));
    var answers = M.initialAnswers(spec);
    assert.deep(answers.one.picks, [expected]);
    assert.deep(answers.many.picks, [expected]);
    assert.deep(M.validateAnswers(spec, answers), []);
  });

  test('question cards: Other keeps the whole emoji at character 200', function () {
    var expected = 'a'.repeat(199) + String.fromCodePoint(0x1f600);
    var spec = M.parseQuestions(JSON.stringify({ questions: [
      { id: 'note', label: 'Note', type: 'choice', allow_other: true, 'default': expected + 'X' }
    ] }));
    var answers = M.initialAnswers(spec);
    assert.eq(answers.note.other, expected);
    assert.eq(M.formatAnswers(spec, answers), '**Answers**\n- **Note:** ' + expected);
  });

  test('question cards: defaults, answer text, validation', function () {
    var s = M.parseQuestions(JSON.stringify({ questions: [
      { id: 'a', label: 'Pick', type: 'choice', options: ['X', 'Y'], 'default': 'Y', required: true },
      { id: 'b', label: 'Pick other', type: 'choice', options: ['X'], allow_other: true, 'default': 'Z' },
      { id: 'c', label: 'Many', type: 'multi', options: ['P', 'Q', 'R'], allow_other: true, 'default': ['R', 'P', 'nope'] },
      { id: 'd', label: 'Say', 'default': 'hi', required: true },
      { id: 'e', label: 'Ignored default', type: 'multi', options: ['P'], 'default': ['nope'] }] }));
    var a = M.initialAnswers(s);
    assert.deep(a.a.picks, ['Y']);
    assert.eq(a.b.otherOn, true); assert.eq(a.b.other, 'Z', 'unknown default goes to Other when allowed');
    assert.deep(a.c.picks, ['R', 'P']); assert.eq(a.c.otherOn, true); assert.eq(a.c.other, 'nope');
    assert.eq(a.d.text, 'hi');
    assert.deep(a.e.picks, []); assert.eq(a.e.otherOn, false, 'no Other, the unknown default is dropped');
    assert.eq(M.answerText(s.questions[2], a.c), 'P, R, nope', 'multi in option order, Other last');
    assert.eq(M.answerText(s.questions[1], { picks: ['X'], otherOn: true, other: ' Free ' }), 'Free', 'Other wins for a choice');
    assert.deep(M.validateAnswers(s, a), []);
    var empty = M.initialAnswers(M.parseQuestions(JSON.stringify({ questions: [
      { id: 'a', label: 'Pick', type: 'choice', options: ['X'], allow_other: true, required: true },
      { id: 'b', label: 'Optional', type: 'choice', options: ['X'] }] })));
    var spec2 = M.parseQuestions(JSON.stringify({ questions: [
      { id: 'a', label: 'Pick', type: 'choice', options: ['X'], allow_other: true, required: true },
      { id: 'b', label: 'Optional', type: 'choice', options: ['X'] }] }));
    assert.deep(M.validateAnswers(spec2, empty), [{ id: 'a', index: 0, message: 'Answer question 1.' }]);
    empty.a.otherOn = true;
    assert.eq(M.validateAnswers(spec2, empty)[0].message, 'Type your answer for "Other" in question 1.');
  });

  test('question cards: the Markdown summary and reading it back from a reply', function () {
    var s = M.parseQuestions(JSON.stringify({ title: 'CSP *rollout*', questions: [
      { id: 'where', label: 'Where first?', type: 'choice', options: ['Staging', 'Production'] },
      { id: 'rep', label: 'Reports', type: 'multi', options: ['Violations', 'Weekly'] },
      { id: 'n', label: 'Notes_for_me' }] }));
    var a = M.initialAnswers(s);
    a.where.picks = ['Staging'];
    a.rep.picks = ['Weekly', 'Violations'];
    var md = M.formatAnswers(s, a);
    assert.eq(md, '**Answers: CSP \\*rollout\\***\n- **Where first?** Staging\n- **Reports:** Violations, Weekly\n- **Notes\\_for\\_me:** _No answer_');
    var back = M.readAnswers(s, '@gem ' + md);
    assert.deep(back, { where: 'Staging', rep: 'Violations, Weekly', n: '' }, 'round trip, mention prefix ignored');
    assert.eq(M.readAnswers(s, 'Thanks, done.'), null, 'a free-text reply has no answers to read');
    var blocks = M.parse(md);
    assert.deep(types(blocks), ['paragraph', 'list'], 'the summary renders as a heading line and a list');
  });

  test('question cards: built-in Additional notes parity, clipping, Q_MAX and dedup matrix (Task #407)', function () {
    var spec = M.parseQuestions(JSON.stringify({ title: 'Rollout', questions: [
      { id: 'slot', label: 'Which slot?', type: 'choice', options: ['AM', 'PM'] }
    ] }));
    var a = M.initialAnswers(spec);
    assert.eq(Object.prototype.hasOwnProperty.call(a, '$note'), false, 'initialAnswers omits $note');
    a.slot.picks = ['PM'];
    assert.eq(M.formatAnswers(spec, a), '**Answers: Rollout**\n- **Which slot?** PM', 'blank note unchanged');
    assert.deep(M.readAnswers(spec, M.formatAnswers(spec, a)), { slot: 'PM' }, 'readAnswers omits absent $note');

    a.$note = '   Keep  \n  canary   ' + 'x'.repeat(520);
    var expectedNote = ('Keep canary ' + 'x'.repeat(520)).slice(0, 500);
    var md = M.formatAnswers(spec, a);
    assert.eq(md, '**Answers: Rollout**\n- **Which slot?** PM\n- **Additional notes:** ' + expectedNote);
    assert.deep(M.readAnswers(spec, '@asker ' + md), { slot: 'PM', $note: expectedNote });
    assert.deep(M.readAnswers(spec, '**Answers: Rollout**\n- **Which slot?** PM\n- **Additional notes:** _No answer_'),
      { slot: 'PM', $note: '_No answer_' }, 'literal _No answer_ preserved in $note');
    assert.deep(M.readAnswers(spec, '**Answers: Rollout**\n- **Which slot?** PM\n- **Additional notes:** '),
      { slot: 'PM' }, 'blank trailing note omits $note');

    var twelve = M.parseQuestions(JSON.stringify({ title: 'Max', questions: Array.from({ length: 12 }, function (_, i) {
      return { id: 'q' + (i + 1), label: 'Item ' + (i + 1) };
    }) }));
    var twelveAns = M.initialAnswers(twelve);
    twelveAns.q1.text = 'one';
    twelveAns.$note = 'Final check';
    var twelveMd = M.formatAnswers(twelve, twelveAns);
    assert.eq(twelveMd.split('\n').length, 14, 'heading + 12 answers + notes line');
    assert.eq(M.readAnswers(twelve, twelveMd).$note, 'Final check');

    var exactSet = ['note', 'notes', 'remark', 'remarks', 'additional note', 'additional notes',
      'additional remark', 'additional remarks', 'additional notes or preferences',
      'any notes', 'anything else', 'anything to add', 'other comments',
      '\u5907\u6ce8', '\u8865\u5145', '\u8865\u5145\u8bf4\u660e', '\u5176\u4ed6\u8865\u5145',
      '\u8865\u5145\u610f\u89c1', '\u5176\u4ed6\u610f\u89c1', '\u9644\u6ce8'];
    exactSet.concat(['5. \u8865\u5145\u8bf4\u660e\uff08\u9009\u586b\uff09', '5\u3001\u8865\u5145\u8bf4\u660e\uff08\u53ef\u9009\uff09\u3002', 'Additional notes or preferences (optional)',
      'Anything else?', 'Notes', 'REMARKS:']).forEach(function (label) {
      var s = M.parseQuestions(JSON.stringify({ questions: [{ id: 'pick', label: 'Pick?' }, { id: 'r', label: label }] }));
      assert.eq(M.hasNotesQuestion(s), true, 'dedup positive: ' + label);
      var ans = M.initialAnswers(s);
      ans.$note = 'ignored';
      assert.eq(M.formatAnswers(s, ans).indexOf('Additional notes:**'), -1, 'dedup suppresses $note emit: ' + label);
    });

    ['Note for the changelog.', 'Release notes summary', 'Notes_for_me'].forEach(function (label) {
      var s = M.parseQuestions(JSON.stringify({ questions: [{ id: 'x', label: label }] }));
      assert.eq(M.hasNotesQuestion(s), false, 'dedup false-positive guard: ' + label);
    });
    assert.eq(M.hasNotesQuestion(M.parseQuestions(JSON.stringify({ questions: [{ id: 'remark', label: 'Deployment target' }] }))), false, 'no id-only match');
    assert.eq(M.hasNotesQuestion(M.parseQuestions(JSON.stringify({ questions: [{ id: 'n', label: 'Additional notes', required: true }] }))), false, 'required never dedups');
    assert.eq(M.hasNotesQuestion(M.parseQuestions(JSON.stringify({ questions: [{ id: 'n', label: 'Notes', type: 'choice', options: ['None'] }] }))), false, 'non-text never dedups');
    assert.eq(M.hasNotesQuestion(M.parseQuestions(JSON.stringify({ questions: [{ id: 'n', label: 'Notes' }, { id: 'p', label: 'Target?' }] }))), false, 'non-last never dedups');

    // Sibling-card still-open tie-break in board.js:firstQuestionReply (no closed_card_indices).
    var owner = { id: 1, kind: 'owner' };
    ['Same', ''].forEach(function (title) {
      var heading = title ? '**Answers: ' + title + '**' : '**Answers**';
      var s0 = M.parseQuestions(JSON.stringify({ title: title, questions: [{ id: 'q1', label: 'Q1' }] }));
      var s1 = M.parseQuestions(JSON.stringify({ title: title, questions: [{ id: 'q1', label: 'Q1' }, { id: 'n', label: 'Additional notes' }] }));
      var card = { id: 100 };
      var r1 = { id: 101, sender: owner, reply_to: card, body: heading + '\n- **Q1:** A\n- **Additional notes:** hi' };
      var r2 = { id: 102, sender: owner, reply_to: card, body: heading + '\n- **Q1:** B\n- **Additional notes:** for 0' };
      assert.eq(LB.firstQuestionReply(card, [r1], 1, s0, M.readQuestionReply, 0, null, [s0, s1]), null, title + ' r1 skips card 0');
      assert.eq(LB.firstQuestionReply(card, [r1], 1, s1, M.readQuestionReply, 1, null, [s0, s1]).reply.id, 101, title + ' r1 matches exact card 1');
      assert.eq(LB.firstQuestionReply(card, [r1, r2], 1, s0, M.readQuestionReply, 0, null, [s0, s1]).reply.id, 102, title + ' r2 closes still-open card 0');
      assert.eq(LB.firstQuestionReply(card, [r1, r2], 1, s1, M.readQuestionReply, 1, null, [s0, s1]).reply.id, 101, title + ' card 1 keeps r1');

      // Reversed with card 0 superseded: open card 1 matches via +1 notes.
      var revCard = { id: 200, question_states: { 0: 'superseded' } };
      var rr1 = { id: 201, sender: owner, reply_to: revCard, body: heading + '\n- **Q1:** A\n- **Additional notes:** hi' };
      assert.eq(LB.firstQuestionReply(revCard, [rr1], 1, s0, M.readQuestionReply, 1, null, [s1, s0]).reply.id, 201, title + ' superseded card 0 does not steal');
    });

    // Single matching sibling with trailing Additional notes matches unambiguously.
    var u0 = M.parseQuestions(JSON.stringify({ questions: [{ id: 'q1', label: 'Q1' }] }));
    var u1 = M.parseQuestions(JSON.stringify({ questions: [{ id: 'q2', label: 'Q2' }] }));
    var uCard = { id: 300 };
    var ur1 = { id: 301, sender: owner, reply_to: uCard, body: '**Answers**\n- **Q1:** A\n- **Additional notes:** note' };
    assert.eq(LB.firstQuestionReply(uCard, [ur1], 1, u0, M.readQuestionReply, 0, null, [u0, u1]).reply.id, 301, 'single sibling +1 matches');
    assert.eq(LB.firstQuestionReply(uCard, [ur1], 1, u1, M.readQuestionReply, 1, null, [u0, u1]), null, 'non-matching sibling stays null');
  });

  test('board: project and task chats group, page and count for the owner', function () {
    var convs = [
      { id: 1, kind: 'owner_agent', unread_count: 1, last: { created_at: 10 } },
      { id: 2, kind: 'project', unread_count: 2, last: { created_at: 50 }, members: [] },
      { id: 3, kind: 'task', unread_count: 0, last: null },
      { id: 4, kind: 'task', unread_count: 3, last: { created_at: 60 } },
      { id: 5, kind: 'agent_agent', unread_count: 4, last: { created_at: 70 } },
      { id: 6, kind: 'task', pinned: true, unread_count: 0, last: { created_at: 5 } },
    ];
    for (var i = 7; i < 18; i++) convs.push({ id: i, kind: 'task', unread_count: 0, last: { created_at: i } });
    var g = LB.convGroups(convs, { groupPage: 1 });
    assert.deep(g.group.map(function (c) { return c.id; }), [4, 2, 17, 16, 15, 14, 13, 12, 11, 10], 'newest activity first, ten per page');
    assert.eq(g.groupAll.length, 14, 'pinned group chats stay in Pinned');
    assert.eq(g.groupPages, 2);
    assert.deep(LB.convGroups(convs, { groupPage: 2 }).group.map(function (c) { return c.id; }), [9, 8, 7, 3]);
    assert.eq(LB.convGroups(convs, { groupPage: 9 }).groupPage, 2, 'clamped');
    assert.ok(LB.isGroup(convs[1]) && LB.isGroup(convs[2]) && !LB.isGroup(convs[0]) && !LB.isGroup(null));
    assert.eq(convs.reduce(function (n, c) { return n + LB.ownerUnread(c); }, 0), 1, 'only the owner DM counts by default');
    assert.eq(convs.reduce(function (n, c) { return n + LB.ownerUnread(c, { groupMentionsOnly: false }); }, 0), 6);
  });

  test('board: group context finds the task leader, else the project manager', function () {
    var projects = [{ id: 1, pm_principal_id: 10, conversation_id: 100, tasks: [
      { id: 5, conversation_id: 105, leader_principal_id: 11 },
      { id: 6, conversation_id: 106, leader_principal_id: null, leader: { id: 12 } },
      { id: 7, conversation_id: 107, leader_principal_id: null } ] }];
    assert.eq(LB.groupContext({ id: 105, kind: 'task' }, projects).leaderId, 11);
    assert.eq(LB.groupContext({ id: 106, kind: 'task' }, projects).leaderId, 12, 'leader object');
    assert.eq(LB.groupContext({ id: 107, kind: 'task' }, projects).leaderId, 10, 'falls back to the manager');
    var p = LB.groupContext({ id: 100, kind: 'project' }, projects);
    assert.eq(p.leaderId, 10); assert.eq(p.project.id, 1); assert.eq(p.task, null);
    assert.eq(LB.groupContext({ id: 999, kind: 'task', task_id: 7 }, projects).task.id, 7, 'by task_id too');
    assert.eq(LB.groupContext({ id: 1, kind: 'owner_agent' }, projects).leaderId, null);
  });

  test('board: @mentions follow the server rule; the query, candidates and insertion', function () {
    assert.deep(LB.extractMentions('@Gem and @dario, mail a@b.example, x.@no, @dario again, -@no, @ok_1-x.'), ['gem', 'dario', 'ok_1-x']);
    assert.deep(LB.extractMentions('(@kimi) @-no'), ['kimi']);
    assert.deep(LB.extractMentions('@Gem ``@a ` @b``\n   > ``` @c\n> @d\n   ~~~~\n~~~\n@e\n~~~~~\n@F'), ['gem', 'f']);
    assert.deep(LB.extractMentions('unclosed ` @a, then ``@b`` @c'), ['a', 'c']);
    assert.deep(LB.extractMentions('a `soft\n@b` @c'), ['c']);
    assert.deep(LB.extractMentions('| col |\n| --- |\n| `literal |\n| @a` |\n> @b |'), ['a']);
    assert.deep(LB.mentionQuery('Hi @da', 6), { start: 3, end: 6, query: 'da' });
    assert.deep(LB.mentionQuery('@', 1), { start: 0, end: 1, query: '' });
    assert.deep(LB.mentionQuery('Hi @dario now', 5), { start: 3, end: 9, query: 'd' }, 'a caret inside a handle replaces it all');
    assert.eq(LB.mentionQuery('mail a@b', 8), null, 'not after a word character');
    assert.eq(LB.mentionQuery('Hi @da x', 8), null, 'only while typing the handle');
    var members = [{ handle: 'gem', display_name: 'Gem' }, { handle: 'dario', display_name: 'Dario' },
      { handle: 'kd', display_name: 'Kim Dahl' }, { handle: '', display_name: 'No handle' }];
    assert.deep(LB.mentionCandidates(members, '').map(function (p) { return p.handle; }), ['dario', 'gem', 'kd']);
    assert.deep(LB.mentionCandidates(members, 'd').map(function (p) { return p.handle; }), ['dario', 'kd'], 'handle prefix first');
    assert.deep(LB.mentionCandidates(members, 'dah').map(function (p) { return p.handle; }), ['kd'], 'any word of the name');
    assert.eq(LB.mentionCandidates(members, '', 2).length, 2, 'limit');
    // A bare "@" in a big chat lists every member (no cap at six), alphabetically.
    var crowd = ['zed', 'gem', 'iris', 'kimi', 'echo', 'codex', 'claude', 'dario', 'boris'].map(function (h, i) {
      return { id: i + 1, handle: h, display_name: h.charAt(0).toUpperCase() + h.slice(1) };
    });
    assert.deep(LB.mentionCandidates(crowd, '').map(function (p) { return p.handle; }),
      ['boris', 'claude', 'codex', 'dario', 'echo', 'gem', 'iris', 'kimi', 'zed'], 'all nine, sorted');
    assert.eq(LB.mentionCandidates(crowd, 'z')[0].handle, 'zed', 'the last member is reachable by typing too');
    var q = LB.mentionQuery('Ping @da', 8);
    assert.deep(LB.applyMention('Ping @da', q, 'dario'), { text: 'Ping @dario ', caret: 12 });
    var q2 = LB.mentionQuery('Ping @da now', 8);
    assert.deep(LB.applyMention('Ping @da now', q2, 'dario'), { text: 'Ping @dario now', caret: 11 }, 'no double space');

    var loadMembers = [
      { id: 1, kind: 'agent', handle: 'alpha', display_name: 'Alpha', online: true, hold: null, presence: { online: true, effective_status: 'working' }, waiting: 4, active_tasks: 2 },
      { id: 2, kind: 'agent', handle: 'beta', display_name: 'Beta', online: true, hold: null, presence: { online: true, effective_status: 'idle' }, waiting: 0, active_tasks: 1 },
      { id: 3, kind: 'agent', handle: 'gamma', display_name: 'Gamma', online: true, hold: null, presence: { online: true, effective_status: 'idle' }, waiting: 0, active_tasks: 0 },
      { id: 4, kind: 'agent', handle: 'delta', display_name: 'Delta', online: false, hold: null, presence: { online: false, effective_status: 'offline' }, waiting: 0, active_tasks: 0 },
    ];
    assert.eq(LB.agentLoad(loadMembers[0]).hot, true, 'hot queue flagged when waiting >= 3');
    assert.eq(LB.agentLoad({ id: 9, kind: 'owner', handle: 'owner', display_name: 'Owner' }), null, 'non-agents return null load');
    assert.eq(LB.agentLoad({ id: 10, kind: 'agent', online: false, presence: { online: false, effective_status: 'detached' } }).status,
      'detached', 'detached label preserved when offline');
    assert.deep(LB.sortByLoad(loadMembers).map(function (p) { return p.handle; }),
      ['gamma', 'beta', 'alpha', 'delta'], 'sortByLoad puts idle lowest-load first');
    var loadMap = { 1: loadMembers[0], 2: loadMembers[1], 3: loadMembers[2], 4: loadMembers[3] };
    var ownerMember = { id: 9, kind: 'owner', handle: 'owner', display_name: 'Owner' };
    assert.deep(LB.mentionCandidates(loadMembers.concat([ownerMember]), '', null, { agentById: function (id) { return loadMap[id]; } }).map(function (p) { return p.handle; }),
      ['gamma', 'owner', 'beta', 'alpha', 'delta'], 'mentionCandidates keeps non-agents neutral rather than sinking behind busy agents');
  });

  test('board: owner composer routes the shared Markdown examples', function () {
    var members = [{ id: 1, kind: 'agent', handle: 'writer' }, { id: 2, kind: 'agent', handle: 'reader' }];
    MENTION_ROUTING_CASES.forEach(function (c) {
      var route = LB.groupRoute(c.body, members, 1);
      assert.deep(route.targets.map(function (t) { return t.handle; }), c.composer, c.name);
    });
  });

  test('board: group routing mirrors the server (mentions, else the leader, never non-members)', function () {
    var members = [{ id: 1, kind: 'agent', handle: 'dario', status: 'admitted' }, { id: 2, kind: 'agent', handle: 'gem' },
      { id: 3, kind: 'agent', handle: 'old', status: 'revoked' }, { id: 9, kind: 'owner', handle: 'owner' }];
    var r = LB.groupRoute('hello', members, 1);
    assert.eq(r.kind, 'leader'); assert.eq(r.targets[0].handle, 'dario');
    r = LB.groupRoute('@gem and @GEM', members, 1);
    assert.eq(r.kind, 'mentions'); assert.deep(r.targets.map(function (t) { return t.id; }), [2]);
    r = LB.groupRoute('@kimi @old @owner', members, 1);
    assert.eq(r.kind, 'none', 'mentions that match nobody reach nobody');
    assert.deep(r.unknown, ['kimi', 'old', 'owner']);
    assert.eq(LB.groupRoute('hi', members, 3).kind, 'none', 'a revoked leader receives nothing');
    assert.eq(LB.groupRoute('hi', members, null).kind, 'none');
    assert.eq(LB.groupRoute('@constructor @__proto__', members, 1).kind, 'none', 'Object.prototype keys ignored');
    var replyRoute = LB.groupRoute('thanks', members, 1, 'gem');
    assert.eq((replyRoute.targets[0] || {}).handle, 'gem', 'reply without @ routes to reply target');
  });

  test('board: delivery badges, plain excerpts, and answered question detection', function () {
    var b = LB.deliveryBadges([{ handle: 'alpha', display_name: 'Alpha', state: 'delivered' },
      { handle: 'beta', state: 'waiting' }, { handle: 'gamma', state: 'failed', state_reason: 'connector error', attempts: 2 },
      { recipient_id: 7, state: 'weird' }]);
    assert.deep(b.map(function (x) { return x.handle + ' ' + x.label + ' ' + x.cls; }),
      ['alpha delivered ok', 'beta waiting info', 'gamma failed bad', '7 weird ']);
    assert.eq(b[2].title, 'gamma failed: connector error (2 attempts)');
    assert.eq(LB.plainExcerpt('Two choices:\n\n```lyra-questions\n{"title": "CSP rollout", "questions": [{"id"'), 'Two choices: [Questions: CSP rollout]');
    assert.eq(LB.plainExcerpt('```lyra-questions\n{"questions": []}\n``` after'), '[Questions] after');
    assert.eq(LB.plainExcerpt('Two choices:\n\n```lyra-question\n{"title": "CSP rollout", "questions": [{"id"'), 'Two choices: [Questions: CSP rollout]');
    assert.eq(LB.plainExcerpt('```lyra-question\n{"questions": []}\n``` after'), '[Questions] after');
    assert.eq(LB.plainExcerpt('@gem **Answers: X**\n- **Q?** A\n> [!NOTE]\n> hi\n## Head'), '@gem Answers: X Q? A hi Head');
    var q = { id: 10, conversation_id: 1, sender: { id: 2, kind: 'agent' } };
    assert.eq(LB.questionsAnswered(q, [q], 1), false);
    assert.eq(LB.questionsAnswered(q, [q, { id: 11, reply_to: { id: 10 }, sender: { id: 2, kind: 'agent' } }], 1), false, 'agents do not answer');
    assert.eq(LB.questionsAnswered(q, [q, { id: 12, reply_to: { id: 9 }, sender: { id: 1, kind: 'owner' } }], 1), false, 'another message');
    assert.eq(LB.questionsAnswered(q, [q, { id: 13, reply_to: { id: 10 }, sender: { id: 1 } }], 1), true, 'the owner by id');
    assert.eq(LB.questionsAnswered(q, [{ id: 9, reply_to: { id: 10 }, sender: { kind: 'owner' } }], 1), false, 'must come later');
  });

  test('question card audience and the first structured answer are scoped to a single card', function () {
    var spec = function (policy, title) {
      return M.parseQuestions(JSON.stringify({ title: title || 'Schedule', can_answer: policy, questions: [{ label: 'When?' }] }));
    };
    var alice = { id: 7, kind: 'guest', handle: 'alice' }, bob = { id: 8, kind: 'guest', handle: 'bob' };
    var owner = { id: 1, kind: 'owner' }, agent = { id: 2, kind: 'agent', handle: 'alice' };
    var named = spec(['@ALICE', 'alice']);
    assert.deep(named.can_answer, ['alice']);
    [undefined, 'owner', null, {}, ['@Alice', false], ['bad handle'], []].forEach(function (policy) {
      assert.eq(LB.canAnswerQuestions(spec(policy), alice, 1), false);
      assert.eq(LB.canAnswerQuestions(spec(policy), owner, 1), true);
    });
    ['all','guests'].forEach(function (policy) {
      assert.eq(LB.canAnswerQuestions(spec(policy), bob, 1), true);
      assert.eq(LB.canAnswerQuestions(spec(policy), agent, 1), false);
    });
    assert.eq(LB.canAnswerQuestions(named, alice, 1), true);
    assert.eq(LB.canAnswerQuestions(named, bob, 1), false);
    var body = M.formatAnswers(named, M.initialAnswers(named)), card = { id: 9 };
    var reply = function (id, sender, text) { return { id: id, sender: sender, body: text, reply_to: card }; };
    var replies = [reply(10, owner, 'I will check.'), reply(11, bob, body), reply(14, owner, body), reply(12, alice, '@helper ' + body)];
    assert.deep(M.readAnswers(named, '@helper\n' + body), M.readAnswers(named, body), 'mention on its own line');
    assert.eq(LB.firstQuestionReply(card, replies, 1, named, M.readAnswers).reply.id, 12);
    assert.eq(LB.questionsAnswered(card, replies, 1, spec(['alice'], 'Other card'), M.readAnswers), false);
    assert.eq(M.readAnswers(named, 'Suggestion\n- **When?** Soon'), null);
  });

  test('board: server filters, counts and form checks match the server rules', function () {
    var list = [
      { id: 1, slug: 'a', name: 'Aurora', status: 'active', city: 'Singapore', address: '203.0.113.10' },
      { id: 2, slug: 'c', name: 'Cedar', status: 'maintenance', city: 'Ashburn' },
      { id: 3, slug: 'd', name: 'Dune', status: 'offline', region: 'Oceania' },
      { id: 4, slug: 'b', name: 'Boreal', status: 'active', provider: 'Example Cloud' },
      { id: 5, slug: 'e', name: 'Ember', status: 'retired' }];
    assert.deep(LB.filterServers(list, {}).map(function (n) { return n.id; }), [1, 4, 2, 3, 5], 'status order, then name');
    assert.deep(LB.filterServers(list, { text: 'example cloud' }).map(function (n) { return n.id; }), [4], 'every word matches');
    assert.deep(LB.filterServers(list, { text: '203.0.113' }).map(function (n) { return n.id; }), [1], 'by address');
    assert.deep(LB.filterServers(list, { status: 'maintenance' }).map(function (n) { return n.id; }), [2]);
    assert.deep(LB.serverCounts(list), { total: 5, active: 2, maintenance: 1, offline: 1, retired: 1 });
    assert.deep(LB.serverErrors({ slug: 'ok-1', name: 'Ok', lat: '', lon: '' }), {});
    var e = LB.serverErrors({ slug: '-bad', name: ' ', kind: 'laptop', status: 'gone', lat: '91', lon: 'x' });
    assert.deep(Object.keys(e).sort(), ['kind', 'lat', 'lon', 'name', 'slug', 'status']);
    assert.eq(LB.serverErrors({ slug: 'a', name: 'A', lat: '10' }).lon, 'Enter both latitude and longitude, or neither.');
    assert.deep(LB.serverErrors({ slug: 'UPPER', name: 'A', lat: -90, lon: 180 }), {}, 'slugs are lowercased; the edges are valid');
  });

  test('store: Senate tab and the Project & task chats group are remembered', function () {
    assert.eq(S.sanitizeView({}).senateTab, 'governance');
    assert.eq(S.sanitizeView({ senateTab: 'servers' }).senateTab, 'servers');
    assert.eq(S.sanitizeView({ senateTab: 'admin' }).senateTab, 'governance');
    assert.eq(S.sanitizeView({}).convTab, 'dm');
    assert.eq(S.sanitizeView({ convTab: 'group' }).convTab, 'group');
    assert.eq(S.sanitizeView({ convTab: 'bogus' }).convTab, 'dm');
    assert.deep(S.sanitizeView({ collapsedConvGroups: ['group', 'team', 'x'] }).collapsedConvGroups, ['group', 'team']);
    assert.ok(S.CONV_GROUPS.indexOf('group') !== -1);
  });

  test('worldmap: equirectangular projection and offline outlines', function () {
    assert.deep(W.VIEW, { width: 360, height: 142, latTop: 84, latBottom: -58 });
    assert.deep(W.project(0, 0), { x: 180, y: 84 });
    var sg = W.project(1.35, 103.82);
    assert.near(sg.x, 283.82, 1e-9, 'Singapore x');
    assert.near(sg.y, 82.65, 1e-9, 'Singapore y');
    assert.deep(W.project(84, -180), { x: 0, y: 0 });
    assert.eq(W.project(-75, 10).y, 142, 'south of the frame clamps to its edge');
    assert.eq(W.project(null, 5), null);
    assert.eq(W.project('', 5), null);
    assert.eq(W.project('  ', 5), null);
    assert.eq(W.project(91, 0), null);
    assert.eq(W.project(0, 181), null);
    assert.eq(W.project('x', 0), null);
    var d = W.landPath();
    assert.ok(/^M[\d.]+ [\d.]+L/.test(d), 'absolute path data');
    assert.eq((d.match(/Z/g) || []).length, W.LAND_COUNT + 2, 'every outline and both inland seas close');
    assert.ok(!/[a-df-km-y]/i.test(d.replace(/[MLZ]/g, '')), 'no curves or arcs, numbers only');
    var xs = d.match(/[ML](-?[\d.]+) (-?[\d.]+)/g).map(function (s) { return s.slice(1).split(' ').map(Number); });
    assert.ok(xs.every(function (p) { return p[0] >= 0 && p[0] <= 360 && p[1] >= 0 && p[1] <= 142; }), 'inside the frame');
  });

  // ---------------------------------------------------------------------------
  // Stage 4F: message references, windowed transcripts, search, Tab
  // ---------------------------------------------------------------------------

  test('markdown: "#123" message references, never hex colours, fragments, entities or code', function () {
    assert.eq(flat(inl('see #12 and (#3456).')), 'see <ref>#12</ref> and (<ref>#3456</ref>).');
    var ref = inl('#7')[0];
    assert.eq(ref.t, 'ref');
    assert.eq(ref.id, 7);
    assert.eq(ref.v, '#7');
    assert.eq(flat(inl('**#9** done')), '<strong><ref>#9</ref></strong> done', 'inside emphasis');
    assert.eq(flat(inl('#123456 and #1234567')), '<ref>#123456</ref> and #1234567', 'six digits at most');
    [
      'colour #2563eb', 'colour #ABC', 'hex #2563EB;', '#0 and #012', '#1st place', 'issue#12', 'a_#12', 'x/#12',
      '&#123;', '##12', 'C#', '\\#12', '#12_b', '#12a',
    ].forEach(function (src) {
      assert.ok(inl(src).every(function (t) { return t.t !== 'ref'; }), 'no reference in ' + JSON.stringify(src));
    });
    assert.eq(flat(inl('`#12` and #13')), '<code>#12</code> and <ref>#13</ref>', 'inline code stays literal');
    assert.eq(flat(inl('[see #12](https://lyra.example/a#12)')), '<link https://lyra.example/a#12>see #12</link>', 'link label');
    assert.eq(flat(inl('https://lyra.example/x#12 then #4')), '<link https://lyra.example/x#12>https://lyra.example/x#12</link> then <ref>#4</ref>');
    assert.eq(M.parse('#12 is fixed')[0].type, 'paragraph', '"#12" at the start of a line is not a heading');
    assert.eq(M.parse('# 12')[0].type, 'heading');
    // messageRefs: paragraphs, lists, quotes, callouts and tables; never code, headings or links.
    var src = 'see #12, #12 and #7\n\n```\n#99\n```\n\n# Head #5\n\n[l #6](https://example.com)\n\n- item #8\n\n> quoted #9\n\n' +
      '> [!NOTE]\n> note #10\n\n| a |\n| --- |\n| #11 |';
    assert.deep(M.messageRefs(src), [12, 7, 8, 9, 10, 11]);
    assert.deep(M.messageRefs('no refs here, only #abc'), []);
    // Task #28: "Task #15" is a task reference, never a message one; a bare "#20" still is.
    assert.deep(M.messageRefs('Task #15 is done, see #20; task #7 and subtask #3'), [20, 3]);
    // ...but never inside an @handle: "@task #3" and "@qa-task #3" keep "#3" as a message reference (Peter's review).
    assert.deep(M.messageRefs('@task #3'), [3]);
    assert.deep(M.messageRefs('@qa-task #3'), [3]);
    assert.deep(M.messageRefs('ping @dario Task #4 and @task #5'), [5]);

    // Task #142: natural-language task-run continuation ("Task #N", "Tasks #N", CJK task head) and counter-examples.
    function refsOf(src) {
      var out = [];
      (function walk(toks) {
        (toks || []).forEach(function (t) {
          if (t.t === 'taskref' || t.t === 'ref') out.push(t.t + ':' + t.id + ':' + t.v);
          else if (t.children) walk(t.children);
        });
      })(M.parse(src)[0].children);
      return out;
    }
    assert.deep(refsOf('Task #139 / #140'), ['taskref:139:Task #139', 'taskref:140:#140']);
    assert.deep(refsOf('Task #139/#140'), ['taskref:139:Task #139', 'taskref:140:#140']);
    assert.deep(refsOf('Tasks #131, #132, and #133'), [
      'taskref:131:Tasks #131', 'taskref:132:#132', 'taskref:133:#133',
    ]);
    assert.deep(refsOf('Tasks #131\u2013#134'), ['taskref:131:Tasks #131', 'taskref:134:#134'], 'range endpoints only');
    assert.deep(refsOf('Task #131-#134 and #135 + #136 ~ #137 & #138 or #139'), [
      'taskref:131:Task #131', 'taskref:134:#134', 'taskref:135:#135',
      'taskref:136:#136', 'taskref:137:#137', 'taskref:138:#138', 'taskref:139:#139',
    ]);
    assert.deep(refsOf('\u4efb\u52a1 #139\u3001#140'), ['taskref:139:\u4efb\u52a1 #139', 'taskref:140:#140']);
    assert.deep(refsOf('\u4efb\u52a1 #139 \u548c #140'), ['taskref:139:\u4efb\u52a1 #139', 'taskref:140:#140']);
    assert.deep(refsOf('\u5b8c\u6210\u4efb\u52a1#139\u4e0e#140\u6216#141\u53ca#142'), [
      'taskref:139:\u4efb\u52a1#139', 'taskref:140:#140', 'taskref:141:#141', 'taskref:142:#142',
    ]);
    assert.deep(refsOf('Task #139 fixes #5705'), ['taskref:139:Task #139', 'ref:5705:#5705']);
    assert.deep(refsOf('\u6309\u5f53\u524d #5705 \u4ee3\u7801\u5b9e\u73b0'), ['ref:5705:#5705']);
    assert.deep(refsOf('Task #139. #5705; #5706 (#5707)'), [
      'taskref:139:Task #139', 'ref:5705:#5705', 'ref:5706:#5706', 'ref:5707:#5707',
    ], 'clause punctuation stops the task run');
    // CR fixes: full-line match (no 32-char slice split) and horizontal Unicode whitespace (\u3000, \u00a0).
    var pad27 = '                           ';
    assert.deep(refsOf('Tasks #1,' + pad27 + '#123456'), [
      'taskref:1:Tasks #1', 'taskref:123456:#123456',
    ], 'long horizontal spacing never truncates a 6-digit task ID');
    assert.deep(refsOf('Tasks #1,' + pad27 + '#1234567'), [
      'taskref:1:Tasks #1',
    ], '7-digit id stays plain text even after long spacing');
    assert.deep(refsOf('Tasks' + pad27 + '#123456'), [
      'taskref:123456:Tasks' + pad27 + '#123456',
    ], 'long spacing in task head preserves full 6-digit ID');
    assert.deep(refsOf('\u4efb\u52a1\u3000#12\u3001#13'), [
      'taskref:12:\u4efb\u52a1\u3000#12', 'taskref:13:#13',
    ], 'ideographic space in CJK task head');
    assert.deep(refsOf('Task\u00a0#12\u3000/\u3000#13'), [
      'taskref:12:Task\u00a0#12', 'taskref:13:#13',
    ], 'NBSP and ideographic spaces around connector');
    assert.deep(M.messageRefs('Task #139\n#5705'), [5705], 'newline stops a task run');
    assert.deep(M.messageRefs('Task #139 / #140 fixes #5705; \u4efb\u52a1 #141\u3001#142'), [5705]);

    // Task #167: Project #N / Projects #N / CJK project head (\u9879\u76ee) + Conv/Conversation/Chat/\u4f1a\u8bdd guard.
    function allRefsOf(src) {
      var out = [];
      (function walk(toks) {
        (toks || []).forEach(function (t) {
          if (t.t === 'projectref' || t.t === 'taskref' || t.t === 'ref') out.push(t.t + ':' + t.id + ':' + t.v);
          else if (t.children) walk(t.children);
        });
      })(M.parse(src)[0].children);
      return out;
    }
    assert.deep(allRefsOf('Project #1'), ['projectref:1:Project #1']);
    assert.deep(allRefsOf('project #2 and Projects #3, #4 and #5'), [
      'projectref:2:project #2', 'projectref:3:Projects #3', 'projectref:4:#4', 'projectref:5:#5',
    ]);
    assert.deep(allRefsOf('Projects #1/#2, #3\u2013#4'), [
      'projectref:1:Projects #1', 'projectref:2:#2', 'projectref:3:#3', 'projectref:4:#4',
    ]);
    assert.deep(allRefsOf('\u9879\u76ee #1\u3001#2 \u548c #3'), [
      'projectref:1:\u9879\u76ee #1', 'projectref:2:#2', 'projectref:3:#3',
    ]);
    assert.deep(allRefsOf('\u67e5\u770b\u9879\u76ee#1\u3001#2'), [
      'projectref:1:\u9879\u76ee#1', 'projectref:2:#2',
    ]);
    assert.deep(allRefsOf('\u9879\u76ee\u3000#12\u3001#13'), [
      'projectref:12:\u9879\u76ee\u3000#12', 'projectref:13:#13',
    ], 'ideographic space in CJK project head');
    assert.deep(allRefsOf('Project #1 fixes #5705'), ['projectref:1:Project #1', 'ref:5705:#5705']);
    assert.deep(M.messageRefs('Project #1\n#5705'), [5705], 'newline stops a project run');
    // Boundary exclusions keep @handles and compound words out of projectref.
    assert.deep(allRefsOf('@project #3'), ['ref:3:#3']);
    assert.deep(allRefsOf('my-project #4'), ['ref:4:#4']);
    assert.deep(allRefsOf('subproject #5'), ['ref:5:#5']);
    assert.deep(allRefsOf('foo.project #6'), ['ref:6:#6']);
    assert.deep(allRefsOf('Project #1234567'), [], '7-digit project ID stays plain text');
    // Conv / Conversation / Chat / CJK session head (\u4f1a\u8bdd) guard: stays plain text, never a message ref.
    assert.deep(allRefsOf('Conv #10'), []);
    assert.deep(allRefsOf('Convs #10, #11 and #12'), []);
    assert.deep(allRefsOf('Conversation #333 / #334'), []);
    assert.deep(allRefsOf('Chat #5, #6'), []);
    assert.deep(allRefsOf('\u4f1a\u8bdd #10\u3001#11 \u548c #12'), []);
    assert.deep(allRefsOf('\u4f1a\u8bdd#10'), []);
    assert.deep(allRefsOf('Conv #10 see #5705'), ['ref:5705:#5705']);
    assert.deep(allRefsOf('@conv #10'), ['ref:10:#10']);
    assert.deep(allRefsOf('my-chat #5'), ['ref:5:#5']);
    // Task #258 R1: those conversation IDs are convref tokens (the "#" stays required, so "chat 5 times" is text).
    function convRefsOf(src) {
      var out = [];
      (function walk(toks) {
        (toks || []).forEach(function (t) {
          if (t.t === 'convref') out.push(t.id + ':' + t.v);
          else if (t.children) walk(t.children);
        });
      })(M.parse(src)[0].children);
      return out;
    }
    assert.deep(convRefsOf('Conv #10'), ['10:Conv #10']);
    assert.deep(convRefsOf('Convs #10, #11 and #12'), ['10:Convs #10', '11:#11', '12:#12']);
    assert.deep(convRefsOf('Conversation #333 / #334'), ['333:Conversation #333', '334:#334']);
    assert.deep(convRefsOf('Chat #5, #6'), ['5:Chat #5', '6:#6']);
    assert.deep(convRefsOf('\u4f1a\u8bdd #10\u3001#11 \u548c #12'), ['10:\u4f1a\u8bdd #10', '11:#11', '12:#12']);
    assert.deep(convRefsOf('Conv #10 see #5705'), ['10:Conv #10']);
    assert.deep(convRefsOf('chat 5 times, conv 2 and Conversation 3'), [], 'no # means plain text');
    assert.deep(convRefsOf('@conv #10 and my-chat #5'), [], 'handles and compound words stay out');
    assert.deep(convRefsOf('Conv #1234567'), [], '7-digit conversation ID stays plain text');
    // messageRefs() strictly excludes projectref, taskref, guarded conv refs, code, links, and headings.
    assert.deep(
      M.messageRefs('Project #1 / #2; \u9879\u76ee #3; Conv #10, #11; Conversation #333; Chat #5; \u4f1a\u8bdd #12; see #42 and `Project #9` [Project #8](https://example.com)'),
      [42]
    );
  });

  test('board: windowed transcripts merge, page and keep the reader in place', function () {
    var W = LB.WINDOW;
    assert.deep([W.initial, W.page, W.around, W.edge], [25, 30, 30, 80]);
    var w = LB.windowFrom({ has_more_before: true, has_more_after: false, oldest_id: 4, newest_id: 9, total_count: 40,
      messages: [{ id: 4 }, { id: 9 }] });
    assert.deep(w, { hasBefore: true, hasAfter: false, oldestId: 4, newestId: 9, total: 40 });
    assert.deep(LB.windowFrom({ messages: [{ id: 2 }, { id: 5 }] }), { hasBefore: false, hasAfter: false, oldestId: 2, newestId: 5, total: null });
    // merge: ascending, unique, the second list's copy wins; local entries without an id are dropped
    var merged = LB.mergeMessages([{ id: 5, s: 'old' }, { id: 7 }, { id: null }], [{ id: 3 }, { id: 5, s: 'new' }, { id: 9 }]);
    assert.deep(merged.map(function (m) { return m.id; }), [3, 5, 7, 9]);
    assert.eq(merged[1].s, 'new');
    assert.deep(LB.mergeMessages(null, undefined), []);
    // queries
    var msgs = []; for (var i = 1; i <= 40; i++) msgs.push({ id: i * 2 });
    assert.eq(LB.latestQuery(), 'limit=25');
    assert.eq(LB.earlierQuery(17), 'before=17&limit=30');
    assert.eq(LB.laterQuery(80), 'after=80&limit=30');
    assert.eq(LB.aroundQuery(33), 'around=33&limit=30');
    assert.eq(LB.tailQuery([]), 'limit=25', 'nothing loaded: the newest 25');
    assert.eq(LB.tailQuery(msgs), 'after=30&limit=200', 're-read the last 25 loaded (ids 32..80) and anything newer');
    assert.eq(LB.tailQuery(msgs.slice(0, 10)), 'after=1&limit=200', 'a short window re-reads all of it');
    assert.eq(LB.tailQuery(msgs, { keep: 5, limit: 50 }), 'after=70&limit=50');
    assert.eq(LB.windowQuery(msgs.slice(5, 15)), 'before=31&limit=10', 'an older window refreshes exactly its ids');
    assert.eq(LB.windowQuery([]), 'limit=25');
    // scroll anchoring after a prepend: the reader keeps the same message under the eye
    assert.eq(LB.prependScrollTop(0, 2000, 3500), 1500);
    assert.eq(LB.prependScrollTop(40, 2000, 3500), 1540);
    assert.eq(LB.prependScrollTop(0, 2000, 1900), 0, 'never negative');
    assert.ok(LB.atTop({ scrollTop: 80 }) && !LB.atTop({ scrollTop: 81 }) && LB.atTop({ scrollTop: 100 }, 120));
    assert.ok(!LB.atTop(null));
    assert.ok(LB.atBottom({ scrollTop: 920, scrollHeight: 2000, clientHeight: 1000 }), '80 px from the end');
    assert.ok(!LB.atBottom({ scrollTop: 900, scrollHeight: 2000, clientHeight: 1000 }));
    // jumps: scroll when loaded, a window in this chat, open another chat, or ask where it is
    assert.eq(LB.jumpPlan(5, [3, 5, 7], 2, null), 'scroll');
    assert.eq(LB.jumpPlan(5, [3, 5, 7], 2, 2), 'scroll');
    assert.eq(LB.jumpPlan(1, [3, 5, 7], 2, 2), 'around');
    assert.eq(LB.jumpPlan(1, [3, 5, 7], 2, 9), 'open');
    assert.eq(LB.jumpPlan(1, [3, 5, 7], 2, null), 'locate');
    assert.eq(LB.jumpPlan(1, [], null, 4), 'open', 'no chat open yet');
    assert.eq(LB.jumpPlan(1, [], null, null), 'locate');
  });

  test('board: transcript cache keeps the newest 25 of a live tail in an LRU of 8', function () {
    var msgs = [];
    for (var i = 1; i <= 40; i++) msgs.push({ id: i, body: 'm' + i });
    msgs.push({ id: null, local: 'sending', body: 'unsent' });
    var e = LB.cacheEntry(msgs, { hasBefore: false, hasAfter: false, total: 40 });
    assert.eq(e.msgs.length, 25, 'the newest 25');
    assert.eq(e.msgs[0].id, 16);
    assert.eq(e.msgs[24].id, 40, 'unsent entries are not cached');
    assert.ok(e.hasBefore, 'older messages remain on the server');
    assert.eq(e.total, 40);
    assert.ok(!LB.cacheEntry(msgs.slice(0, 10), { hasBefore: false }).hasBefore, 'a short thread is complete');
    assert.eq(LB.cacheEntry(msgs, { hasAfter: true }), null, 'an older window is never cached');
    assert.eq(LB.cacheEntry([], {}), null, 'nothing to cache');
    var map = new Map();
    for (var k = 1; k <= 9; k++) LB.lruPut(map, k, { k: k });
    assert.eq(map.size, 8, 'eight conversations');
    assert.ok(!map.has(1) && map.has(9), 'the least recently used goes first');
    assert.eq(LB.lruGet(map, 2).k, 2);
    LB.lruPut(map, 10, { k: 10 });
    assert.ok(map.has(2) && !map.has(3), 'reading an entry makes it the newest');
    LB.lruPut(map, 2, null);
    assert.ok(!map.has(2), 'putting nothing removes the entry');
    assert.eq(LB.lruGet(map, 99), null);
    // A cached tail re-reads all it shows.
    assert.eq(LB.tailQuery(e.msgs, { keep: e.msgs.length }), 'after=15&limit=200');
    // The reader's place: at the bottom, the newest 25; scrolled up, the window around the anchor.
    var bottom = LB.cacheEntry(msgs, { hasBefore: true }, { atBottom: true, anchorId: 30, offset: 4 });
    assert.ok(bottom.atBottom && bottom.msgs.length === 25 && bottom.anchorId === null, 'at the bottom: the newest 25');
    var near = LB.cacheEntry(msgs, { hasBefore: true }, { atBottom: false, anchorId: 30, offset: -12 });
    assert.ok(!near.atBottom && near.anchorId === 30 && near.offset === -12, 'scrolled up: the anchor and its offset');
    assert.eq(near.msgs[0].id, 16, 'an anchor among the newest 25 keeps the newest 25');
    assert.ok(!near.hasAfter && near.hasBefore, 'still the live tail');
    var up = LB.cacheEntry(msgs, { hasBefore: false }, { atBottom: false, anchorId: 3, offset: 0 });
    assert.eq(up.msgs[0].id, 1, 'from 10 before the anchor');
    assert.eq(up.msgs.length, 40, 'up to the end of what was loaded');
    var long = [];
    for (var n = 1; n <= 300; n++) long.push({ id: n });
    var far = LB.cacheEntry(long, { hasBefore: false }, { atBottom: false, anchorId: 50, offset: 8 });
    assert.ok(far.msgs.length === 100 && far.msgs[0].id === 40 && far.hasAfter && far.hasBefore, 'far from the tail: an older window of 100');
    var older = LB.cacheEntry(msgs.slice(0, 30), { hasAfter: true }, { atBottom: false, anchorId: 12 });
    assert.ok(older.hasAfter && older.anchorId === 12 && older.msgs[0].id === 2, 'an older window is kept around its anchor');
    assert.eq(LB.cacheEntry(msgs.slice(0, 30), { hasAfter: true }, { atBottom: false, anchorId: 999 }), null, 'no anchor in an older window: nothing');
    assert.ok(LB.cacheEntry(msgs, {}, { atBottom: false, anchorId: 999 }).atBottom, 'a lost anchor at the tail: the bottom');
  });

  test('board: project and task chats form a two-level tree of active work', function () {
    function conv(id, kind, at, extra) { return Object.assign({ id: id, kind: kind, unread_count: 0, last: at ? { created_at: at } : null }, extra || {}); }
    var convs = [conv(1, 'project', 10), conv(2, 'task', 50, { unread_count: 2 }), conv(3, 'task', 20), conv(4, 'task', 90),
      conv(5, 'project', 30), conv(6, 'task', 5), conv(7, 'project', 99), conv(8, 'task', 98), conv(9, 'owner_agent', 1)];
    for (var i = 20; i < 27; i++) convs.push(conv(i, 'task', i));
    var projects = [
      { id: 100, status: 'active', conversation_id: 1, tasks: [
        { id: 1, status: 'in_progress', conversation_id: 2 }, { id: 2, status: 'blocked', conversation_id: 3 },
        { id: 3, status: 'done', conversation_id: 4 }] },
      { id: 101, status: 'active', conversation_id: 5, tasks: [{ id: 4, status: 'cancelled', conversation_id: 6 }].concat(
        [20, 21, 22, 23, 24, 25, 26].map(function (c, j) { return { id: 10 + j, status: j % 2 ? 'planning' : 'in_review', conversation_id: c }; })) },
      { id: 102, status: 'paused', conversation_id: 7, tasks: [{ id: 5, status: 'open', conversation_id: 8 }] }];
    var t = LB.projectTree(convs, projects, {});
    var pending = LB.projectTree(convs.map(function (conv) {
      return Object.assign({}, conv, {open_questions: [4, 7, 8, 20].indexOf(conv.id) >= 0 ? 1 : 0});
    }), projects, {});
    assert.deep(pending.nodes.map(function (node) { return node.conv.id; }).sort(), [1, 5, 7, 8]);
    assert.eq(pending.elsewhere, 1);
    [4, 20].forEach(function (id) {
      assert.ok(pending.nodes.some(function (node) { return node.tasks.some(function (task) { return task.id === id; }); }));
    });
    assert.deep(t.nodes.map(function (n) { return n.conv.id; }), [1, 5], 'active projects only, busiest first (by their tasks too)');
    var p1 = t.nodes[0];
    assert.deep(p1.tasks.map(function (c) { return c.id; }), [2, 3], 'active tasks only, busiest first');
    assert.eq(p1.total, 2);
    assert.eq(p1.unread, 0, 'ordinary task messages follow the global mentions-only default');
    assert.eq(LB.projectTree(convs, projects, { view: { groupNotificationOverrides: { 2: 'all' } } }).nodes[0].unread, 2);
    var sharedChats = convs.filter(c => c.id >= 20).map(c => ({ ...c, open_questions: c.id === 20 ? 1 : 0 }));
    var sharedProject = { ...projects[1], access: 'task', conversation_id: null,
      tasks: projects[1].tasks.filter(task => task.conversation_id >= 20) };
    var guestPage = page => LB.projectTree(sharedChats, [sharedProject], { taskPages: { 101: page } }).nodes[0];
    assert.deep(guestPage(1).tasks.map(c => c.id), [20, 26, 25, 24, 23], 'shared tasks with an open question come first');
    assert.deep(guestPage(2).tasks.map(c => c.id), [22, 21], 'remaining grants stay in most-recent order');
    var p2 = t.nodes[1];
    assert.deep(p2.tasks.map(function (c) { return c.id; }), [26, 25, 24, 23, 22], 'at most five');
    assert.eq(p2.taskPages, 2);
    assert.eq(p2.tasksAll.length, 7);
    assert.eq(pending.nodes.find(n => n.conv.id === 5).tasks[0].id, 20, 'outstanding question takes the first slot');
    assert.eq(t.elsewhere, 4, 'a done task, a cancelled task, a paused project and its task');
    var open = LB.projectTree(convs, projects, { activeId: 20 });
    assert.eq(open.nodes.length, 2, 'off-page selection is not duplicated as a standalone row');
    assert.eq(open.nodes[1].tasks.length, 5);
    var page2 = LB.convGroups(convs, { projects: projects, taskPages: { 101: 99 } }).groupTree[1];
    assert.eq(page2.taskPage, 2, 'stale pages clamp to the last page');
    assert.deep(page2.tasks.map(c => c.id), [21, 20]);
    var stray = LB.projectTree(convs, projects, { activeId: 8 });
    assert.ok(stray.nodes.some(function (n) { return n.conv.id === 8 && n.stray; }), 'an open chat of a paused project stays visible');
    var gone = LB.projectTree(convs, projects, { hiddenIds: [1], activeId: 2 });
    assert.ok(!gone.nodes.some(function (n) { return n.conv.id === 2 || n.tasks.some(function (t) { return t.id === 2; }); }),
      'an open task chat of a hidden project is not a stray row');
    assert.deep(gone.suppressed.sort(), ['2', '3', '4'], 'its task chats are suppressed with it');
    assert.deep(LB.convGroups(convs, { projects: projects, hiddenIds: [1] }).suppressedIds.sort(), ['2', '3', '4'],
      'and convGroups reports them, so x and the switcher skip them');
    var hid = LB.projectTree(convs, projects, { hiddenIds: [1, 23] });
    assert.deep(hid.nodes.map(function (n) { return n.conv.id; }), [5], 'hiding a project hides its task chats');
    assert.ok(hid.nodes[0].tasks.every(function (c) { return c.id !== 23; }) && hid.nodes[0].total === 6, 'a hidden task chat leaves');
    var pinned = convs.map(function (c) { return c.id === 1 ? Object.assign({}, c, { pinned: true }) : c; });
    var pt = LB.projectTree(pinned, projects, {});
    assert.ok(pt.pinned[1] && pt.pinned[1].tasks.length === 2 && !pt.nodes.some(function (n) { return n.conv.id === 1; }),
      'a pinned project keeps its task chats under the pinned row');
    var flat = LB.projectTree(convs, null, {});
    assert.eq(flat.nodes.length, 15, 'before the board loads, every group chat is a top-level row');
    var g = LB.convGroups(convs, { projects: projects, hiddenIds: [] });
    assert.deep(g.group.map(function (c) { return c.id; }), [1, 5], 'rows are conversations');
    assert.eq(g.groupNodes.length, 2);
    assert.eq(g.elsewhere, 4);
    assert.ok(LB.convGroups(convs, { projects: projects, hiddenIds: [5] }).group.every(function (c) { return c.id !== 5; }), 'hidden project chats leave the list');
    assert.eq(LB.projectOfTaskConv(3, projects).id, 100);
    assert.eq(LB.projectOfTaskConv(1, projects), null, 'a project chat has no parent');
    var v = S.sanitizeView({ expandedProjectIds: [100, 999, 'x'] }, { projectIds: [100, 101] });
    assert.deep(v.expandedProjectIds, [100], 'expanded projects are validated against the board');
  });

  test('board: threads follow Open/Closed active-chat rules without losing open question cards', function () {
    assert.ok(LB.isThread({ id: 1, kind: 'thread', status: 'open' }));
    assert.ok(!LB.isThread({ id: 2, kind: null, status: 'open' }));
    assert.ok(!LB.isThread({ id: 3, status: 'open' }));
    assert.ok(LB.isActiveTask({ id: 1, kind: 'thread', status: 'open' }));
    assert.ok(!LB.isActiveTask({ id: 2, kind: 'thread', status: 'closed' }));
    assert.ok(LB.isActiveTask({ id: 3, status: 'blocked' }));

    var convs = [
      { id: 1, kind: 'project', project_id: 200, last: { created_at: 5 } },
      { id: 2, kind: 'task', project_id: 200, last: { created_at: 20 } },
      { id: 3, kind: 'task', project_id: 200, last: { created_at: 10 }, open_questions: 0 },
      { id: 4, kind: 'task', project_id: 200, last: { created_at: 15 }, open_questions: 1 },
      { id: 5, kind: 'project', project_id: 201, last: { created_at: 5 } },
      { id: 6, kind: 'task', project_id: 201, last: { created_at: 18 } },
    ];
    var projects = [
      { id: 200, status: 'active', conversation_id: 1, tasks: [
        { id: 10, kind: 'thread', status: 'open', conversation_id: 2 },
        { id: 11, kind: 'thread', status: 'closed', conversation_id: 3 },
        { id: 12, kind: 'thread', status: 'closed', conversation_id: 4 },
      ] },
      { id: 201, status: 'paused', conversation_id: 5, tasks: [
        { id: 13, kind: 'thread', status: 'open', conversation_id: 6 },
      ] },
    ];
    var tree = LB.projectTree(convs, projects, {});
    assert.deep(tree.nodes.map(function (n) { return n.conv.id; }), [1]);
    assert.deep(tree.nodes[0].tasks.map(function (c) { return c.id; }), [4, 2], 'open threads and closed threads with open question cards stay in Chats');
    assert.eq(tree.elsewhere, 3, 'closed thread without questions + paused project and its open thread');

    var selected = LB.projectTree(convs, projects, { activeId: 6 });
    assert.ok(selected.nodes.some(function (n) { return n.conv.id === 6 && n.stray; }), 'selected open thread of paused project stays reachable');

    var guestProjects = [{ id: 200, access: 'task', conversation_id: null, tasks: projects[0].tasks }];
    var guestConvs = convs.filter(function (c) { return c.id >= 2 && c.id <= 4; });
    var guestTree = LB.projectTree(guestConvs, guestProjects, {});
    assert.deep(guestTree.nodes[0].tasks.map(function (c) { return c.id; }), [4, 2], 'guest sees open threads and closed threads with open questions only');
    assert.eq(guestTree.elsewhere, 1, 'guest closed thread without open questions leaves active list');
  });

  test('lifecycle: quiet progress stays calm while presence says the agent is working', function () {
    var base = { id: 1, state: 'delivered', delivered_at: 1000,
      progress: { phase: 'working', summary: 'Auditing', updated_at: 1000, stale: true, bullets: [] } };
    var calm = L.live(base, { now: 1300, agentStatus: 'working' });
    assert.ok(!calm.stale && calm.label === 'Auditing', 'calm: ' + calm.label);
    assert.eq(calm.note, 'Last update 5 min ago');
    var stale = L.live(base, { now: 1300, agentStatus: 'stale' });
    assert.ok(stale.stale && stale.label.indexOf('No update for 5 min') === 0 && !stale.stalled, 'presence agrees: amber');
    assert.eq(stale.note, '', 'an amber bubble carries no calm note');
    var unknown = L.live(base, { now: 1300 });
    assert.ok(unknown.stale, 'no telemetry: the progress flag decides, as before');
    var stalled = L.live(base, { now: 1300, agentStatus: 'stalled' });
    assert.ok(stalled.stale && stalled.stalled && stalled.label.indexOf('Stalled') === 0, 'stalled stays red');
    var unflagged = Object.assign({}, base, { progress: Object.assign({}, base.progress, { stale: false }) });
    var fresh = L.live(unflagged, { now: 1030, agentStatus: 'working' });
    assert.ok(!fresh.stale && fresh.note === '', 'recent progress: no note');
    var aged = L.live(unflagged, { now: 1300, agentStatus: 'working' });
    assert.eq(aged.note, 'Last update 5 min ago', 'the note follows the progress age, not the server flag');
    assert.eq(L.live(unflagged, { now: 1300, agentStatus: 'working', staleSec: 600 }).note, '', 'the server threshold applies');
    assert.eq(L.live(unflagged, { now: 1300, agentStatus: 'working', staleSec: 240 }).note, 'Last update 5 min ago');
    // An agent that reports idle has stopped: leftover progress is not live work; a pending question stays.
    assert.eq(L.live(base, { now: 1300, agentStatus: 'idle' }), null, 'idle: no Working bubble');
    var asking = Object.assign({}, base, { progress: Object.assign({}, base.progress, { phase: 'input_required' }) });
    assert.ok(L.live(asking, { now: 1300, agentStatus: 'idle' }), 'idle with a question: still shown');
    assert.ok(L.live(base, { now: 1300 }), 'no presence: unchanged');
    // The timer's note: empty until the progress record is older than staleSec, then counting minutes.
    assert.eq(L.quietNote(1000, 1100, 120), '');
    assert.eq(L.quietNote(1000, 1130, 120), 'Last update 2 min ago');
    assert.eq(L.quietNote(1000, 1400), 'Last update 7 min ago', '120 s by default');
    assert.eq(L.quietNote(null, 1400, 120), '');
  });

  test('board: avatar uploads are guarded before sending; names and avatars refresh in loaded messages', function () {
    assert.eq(LB.avatarFileProblem({ type: 'image/png', size: 2048 }), '');
    assert.eq(LB.avatarFileProblem({ type: 'image/webp', size: 512 * 1024 }), '', 'exactly 512 KB is fine');
    assert.eq(LB.avatarFileProblem({ type: 'image/jpeg', size: 512 * 1024 + 1 }), 'That image is 513 KB. The limit is 512 KB.');
    assert.eq(LB.avatarFileProblem({ type: 'image/gif', size: 10 }), 'Use a PNG, JPEG or WebP image.');
    assert.eq(LB.avatarFileProblem({ type: 'image/svg+xml', size: 10 }), 'Use a PNG, JPEG or WebP image.', 'no SVG');
    assert.eq(LB.avatarFileProblem({ type: 'image/png', size: 0 }), 'That file is empty.');
    assert.eq(LB.avatarFileProblem(null), 'Choose an image.');
    var people = new Map([[7, { id: 7, handle: 'kimi', display_name: 'Kimi K3', avatar: { image: '/api/v1/avatars/ab12.png' }, role: null }]]);
    var msgs = [
      { id: 1, sender: { id: 7, handle: 'kimi', display_name: 'Kimi', avatar: null }, recipient: { id: 1, display_name: 'You' } },
      { id: 2, sender: { id: 1, display_name: 'You' }, recipient: { id: 7, handle: 'kimi', display_name: 'Kimi', avatar: null } },
      { id: 3, sender: { id: 9, display_name: 'Other' }, recipient: { id: 1 } }];
    assert.eq(LB.refreshPeople(msgs, people), 2, 'two references changed');
    assert.eq(msgs[0].sender.display_name, 'Kimi K3');
    assert.eq(msgs[1].recipient.avatar.image, '/api/v1/avatars/ab12.png');
    assert.eq(msgs[2].sender.display_name, 'Other', 'other people untouched');
    assert.eq(LB.refreshPeople(msgs, people), 0, 'nothing more to change');
    var members = [{ id: 7, kind: 'agent', handle: 'kimi', display_name: 'Kimi' }, { id: 3, kind: 'agent', display_name: 'Gem' }];
    assert.eq(LB.refreshPeople(members, people), 1, 'member lists too');
    assert.eq(members[0].display_name, 'Kimi K3');
  });

  test('avatar: uploaded pictures are accepted by URL shape only', function () {
    var A = g.LyraAvatar;
    assert.eq(A.imagePath('/api/v1/avatars/3f9a0c1d.png'), '/api/v1/avatars/3f9a0c1d.png');
    assert.eq(A.imagePath('/api/v1/avatars/3f9a0c1d.jpeg'), '/api/v1/avatars/3f9a0c1d.jpeg');
    assert.eq(A.imagePath('/api/v1/avatars/3f9a0c1d.webp'), '/api/v1/avatars/3f9a0c1d.webp');
    assert.eq(A.imagePath('/static/avatars/gem.png'), '/static/avatars/gem.png', 'shipped pictures still work');
    assert.eq(A.imagePath('/api/v1/avatars/0123456789abcdef.jpg'), '/api/v1/avatars/0123456789abcdef.jpg', 'the server names: sha256[:16].ext');
    assert.eq(A.imagePath('/api/v1/avatars/../secret.png'), null);
    assert.eq(A.imagePath('/api/v1/avatars/.hidden'), null, 'no leading dot');
    assert.eq(A.imagePath('/api/v1/avatars/' + new Array(70).join('a') + '.png'), null, '64 characters at most');
    assert.eq(A.imagePath('/api/v2/avatars/a.png'), null, 'only the two places');
    assert.eq(A.imagePath('https://example.com/a.png'), null, 'never off-site');
    assert.eq(A.imagePath('data:image/png;base64,AAAA'), null, 'never data: URLs');
    assert.eq(A.spec({ handle: 'kimi', avatar: { image: '/api/v1/avatars/ab12.webp', icon: 'star' } }).image, '/api/v1/avatars/ab12.webp');
  });

  test('board: model catalogs from different providers drive the choices, never a built-in list', function () {
    function agent(catalog, extra) {
      return Object.assign({ id: 1, status: 'admitted', presence: { online: true, model_catalog: catalog, status: {} }, model_config: null }, extra || {});
    }
    var anthropic = { hot_switch: true, source: 'claude-code', updated_at: 10, models: [
      { id: 'claude-opus-5-5', label: 'Opus 5.5', efforts: ['low', 'medium', 'high', 'max'], default_effort: 'high', description: 'Most capable' },
      { id: 'claude-haiku-5-5', label: 'Haiku 5.5', efforts: [], default_effort: null, description: null }] };
    var openai = { hot_switch: true, source: 'codex', updated_at: 11, models: [
      { id: 'gpt-x', label: 'GPT X', efforts: ['minimal', 'low', 'high', 'high', ''], default_effort: 'unknown' },
      { id: '', label: 'nameless' }, { id: 'gpt-x', label: 'duplicate' }] };
    var c = LB.modelCatalog(agent(openai));
    assert.deep(c.models.map(function (m) { return m.id; }), ['gpt-x'], 'models need a unique id');
    // Task #279: rows name the running model by its Model-menu label, else by the reported id.
    var acp = { hot_switch: true, models: [{ id: '["deepseek-official","deepseek-flash"]', label: 'DeepSeek-V4.1-Flash', efforts: [] },
      { id: 'opus', label: 'Opus 5.5', efforts: ['high'] }] };
    var label = function (model, cat) { var m = LB.findModel(LB.modelCatalog(agent(cat)), model); return m ? m.label : model; };
    assert.eq(label('["deepseek-official","deepseek-flash"]', acp), 'DeepSeek-V4.1-Flash', 'opaque ACP id');
    assert.eq(label('opus', acp), 'Opus 5.5', 'shorthand id');
    assert.eq(label('OPUS', acp), 'Opus 5.5', 'case-insensitive');
    assert.eq(label('Opus 5.5', acp), 'Opus 5.5', 'already the label');
    assert.eq(label('gpt-6.3-astra', acp), 'gpt-6.3-astra', 'unmatched: the reported id');
    assert.eq(label('default', null), 'default', 'no catalog: the reported id');
    // An exact id wins over an earlier case-insensitive one (the server accepts case-distinct ids).
    var nova = { hot_switch: true, models: [{ id: 'nova', label: 'Nova Local' }, { id: 'NOVA', label: 'Nova Remote' }] };
    assert.eq(label('NOVA', nova), 'Nova Remote', 'exact id first');
    assert.eq(label('nova', nova), 'Nova Local', 'exact id first, lower case');
    assert.eq(label('Nova', nova), 'Nova Local', 'no exact id: the first case-insensitive one');
    assert.deep(c.models[0].efforts, ['minimal', 'low', 'high'], 'efforts unique and non-empty');
    assert.eq(c.models[0].default_effort, null, 'a default outside the list is ignored');
    assert.eq(LB.modelCatalog(agent(null)), null);
    assert.eq(LB.modelCatalog(agent({ hot_switch: true, models: 'nope' })), null);
    // Effort follows the model: the wanted one if supported, else the default, else the first; none for an empty list.
    var opus = LB.modelCatalog(agent(anthropic)).models[0];
    var haiku = LB.modelCatalog(agent(anthropic)).models[1];
    assert.eq(LB.pickEffort(opus, 'max'), 'max');
    assert.eq(LB.pickEffort(opus, 'minimal'), 'high', 'unsupported: the default');
    assert.eq(LB.pickEffort(c.models[0], 'max'), 'minimal', 'no default: the first');
    assert.eq(LB.pickEffort(haiku, 'high'), null, 'no effort options');
    // Model-only fallback skips Off when another effort exists, while preserving explicit Off.
    var qwenTiered = { id: 'qwen-tiered', label: 'Qwen Tiered', efforts: ['Off', 'Low', 'High'], default_effort: null };
    var qwenToggle = { id: 'qwen-toggle', label: 'Qwen Toggle', efforts: ['Off', 'On'], default_effort: null };
    var qwenOffOnly = { id: 'qwen-off', label: 'Qwen Off', efforts: ['Off'], default_effort: null };
    assert.eq(LB.pickEffort(qwenTiered, 'XHigh'), 'Low', 'unsupported XHigh falls back to first non-Off');
    assert.eq(LB.pickEffort(qwenToggle, 'XHigh'), 'On', 'unsupported XHigh on [Off, On] falls back to On');
    assert.eq(LB.pickEffort(qwenTiered, 'Off'), 'Off', 'explicit Off is preserved on tiered target');
    assert.eq(LB.pickEffort(qwenToggle, 'off'), 'Off', 'explicit Off (case-insensitive) is preserved on toggle target');
    assert.eq(LB.pickEffort(qwenOffOnly, 'XHigh'), 'Off', 'Off-only model still picks Off');
    var qwenCat = { hot_switch: true, models: [
      { id: 'qwen-a', label: 'Qwen A', efforts: ['Off', 'Low', 'XHigh'], default_effort: 'XHigh' },
      qwenTiered, qwenToggle,
    ] };
    var qAgent = agent(qwenCat, { presence: { online: true, model_catalog: qwenCat, status: { model: 'qwen-a', effort: 'XHigh' } } });
    var draftTiered = { model: 'qwen-tiered', effort: LB.pickEffort(qwenTiered, LB.modelSelection(qAgent, null).effort) };
    assert.eq(draftTiered.effort, 'Low', 'drawer displays Low, not Off');
    assert.deep(LB.modelRequest(LB.modelSelection(qAgent, draftTiered), { modelOnly: true }),
      { model: 'qwen-tiered', effort: null, apply_when: 'turn_end' }, 'model-only Apply omits effort (null)');
    var draftToggle = { model: 'qwen-toggle', effort: LB.pickEffort(qwenToggle, LB.modelSelection(qAgent, null).effort) };
    assert.eq(draftToggle.effort, 'On', 'drawer displays On, not Off');
    assert.deep(LB.modelRequest(LB.modelSelection(qAgent, draftToggle), { modelOnly: true }),
      { model: 'qwen-toggle', effort: null, apply_when: 'turn_end' }, 'model-only Apply on [Off, On] omits effort');
    assert.deep(LB.modelRequest(LB.modelSelection(qAgent, { model: 'qwen-toggle', effort: 'Off' }), { modelOnly: false }),
      { model: 'qwen-toggle', effort: 'Off', apply_when: 'turn_end' }, 'explicit Off Apply payload preserved');
    // Pending model-only request (desired_effort: null) preserves reported effort in preview;
    // explicit applied_effort: null is not overwritten by desired_effort.
    var qPending = agent(qwenCat, {
      presence: { online: true, model_catalog: qwenCat, status: { model: 'qwen-xhigh', effort: 'High' } },
      model_config: { status: 'queued', desired_model: 'qwen-tiered', desired_effort: null },
    });
    assert.deep(LB.modelSelection(qPending, null), { model: 'qwen-tiered', effort: 'High' },
      'pending model-only request keeps reported High when target offers it');
    assert.eq(LB.modelStatus({ status: 'applied', desired_model: 'qwen-tiered', desired_effort: 'High',
      applied_model: 'qwen-tiered', applied_effort: null }, qwenCat, { model: 'qwen-tiered' }).detail,
      'Qwen Tiered', 'explicit applied_effort: null does not fall back to desired_effort');
    // Explicitly confirmed null effort on a model with a default keeps Apply enabled for the default too.
    var nullAckCat = { hot_switch: true, models: [
      { id: 'codex-b', label: 'Codex B', efforts: ['Low', 'Medium', 'High'], default_effort: 'Medium' },
    ] };
    var nullAckAgent = agent(nullAckCat, {
      presence: { online: true, model_catalog: nullAckCat, status: { model: 'codex-b', effort: null } },
      model_config: { status: 'applied', desired_model: 'codex-b', desired_effort: 'Medium',
                      applied_model: 'codex-b', applied_effort: null,
                      confirmed_model: 'codex-b', confirmed_effort: null },
    });
    assert.deep(LB.modelSelection(nullAckAgent, null), { model: 'codex-b', effort: 'Medium' },
      'selector suggests default Medium when confirmed effort is null');
    assert.eq(LB.modelStatus(nullAckAgent.model_config, nullAckCat, nullAckAgent.presence.status).detail,
      'Codex B', 'badge shows model alone for confirmed null effort');
    assert.eq(LB.modelChanged(nullAckAgent, null), true,
      'Apply enabled for suggested default when confirmed effort is null');
    assert.eq(LB.modelChanged(nullAckAgent, { model: 'codex-b', effort: 'Medium' }), true,
      'Apply stays enabled after choosing High then Medium when confirmed effort is null');
    // Selection: draft, pending, reported, applied, then the first catalog entry.
    var a = agent(anthropic, { presence: { online: true, model_catalog: anthropic, status: { model: 'Haiku 5.5' } } });
    assert.deep(LB.modelSelection(a, null), { model: 'claude-haiku-5-5', effort: null }, 'the running model, matched by label');
    assert.deep(LB.modelSelection(a, { model: 'claude-opus-5-5', effort: 'low' }), { model: 'claude-opus-5-5', effort: 'low' }, 'the draft wins');
    assert.deep(LB.modelSelection(a, { model: 'gone', effort: 'low' }), { model: 'claude-haiku-5-5', effort: null }, 'a stale draft is ignored');
    a.model_config = { status: 'pending_turn_end', desired_model: 'claude-opus-5-5', desired_effort: 'max' };
    assert.deep(LB.modelSelection(a, null), { model: 'claude-opus-5-5', effort: 'max' }, 'a pending request');
    a.model_config = { status: 'cancelled', desired_model: 'claude-opus-5-5', desired_effort: 'max' };
    assert.deep(LB.modelSelection(a, null), { model: 'claude-haiku-5-5', effort: null }, 'a cancelled request does not count');
    assert.deep(LB.modelSelection(agent(null), null), { model: null, effort: null }, 'no catalog: nothing to show');
    assert.deep(LB.modelRequest({ model: 'claude-opus-5-5', effort: 'max' }), { model: 'claude-opus-5-5', effort: 'max', apply_when: 'turn_end' });
    // Changed: only true when draft differs from baseline model or effort.
    var bAgent = agent(anthropic, { presence: { online: true, model_catalog: anthropic, status: { model: 'Opus 5.5', effort: 'high' } } });
    assert.eq(LB.modelChanged(bAgent, null), false, 'no draft: unchanged');
    assert.eq(LB.modelChanged(bAgent, { model: 'claude-opus-5-5', effort: 'high' }), false, 'matching draft: unchanged');
    assert.eq(LB.modelChanged(bAgent, { model: 'claude-opus-5-5', effort: 'max' }), true, 'different effort: changed');
    assert.eq(LB.modelChanged(bAgent, { model: 'claude-haiku-5-5', effort: null }), true, 'different model: changed');
    assert.eq(LB.modelChanged(agent(null), { model: 'claude-opus-5-5', effort: 'high' }), false, 'no catalog: unchanged');
  });

  test('board: a reported model takes precedence over an earlier applied request', function () {
    var reported = { model: 'Fast', effort: 'high' };
    var applied = { status: 'applied', applied_model: 'balanced', applied_effort: 'low' };
    var a = { presence: { model_catalog: { models: [
      { id: 'fast', label: 'Fast', efforts: ['low', 'high'] },
      { id: 'balanced', label: 'Balanced', efforts: ['low', 'high'] }
    ] }, status: reported }, model_config: applied };
    var live = { model: 'fast', effort: 'high' }, previous = { model: 'balanced', effort: 'low' };
    assert.deep(LB.modelSelection(a), live);
    assert.eq(LB.modelChanged(a, live), false);
    assert.eq(LB.modelChanged(a, previous), true, 'the owner can reapply the old setting');
    ['queued', 'pending_turn_end', 'applying'].forEach(function (status) {
      a.model_config = { status: status, desired_model: 'balanced', desired_effort: 'high' };
      assert.deep(LB.modelSelection(a), { model: 'balanced', effort: 'high' }, status);
      assert.deep(LB.modelSelection(a, previous), previous, 'draft overrides pending');
    });
    a.model_config = applied;
    reported.model = 'outside the catalog';
    assert.deep(LB.modelSelection(a), previous, 'unknown reported model falls back to applied');
    delete reported.model;
    assert.deep(LB.modelSelection(a), previous, 'missing reported model falls back to applied');
  });

  test('board: Confirmed follows the reported model and effort', function () {
    var catalog = { models: [{ id: 'm1', label: 'Model One' }, { id: 'm2', label: 'Model Two' }] };
    var applied = { status: 'applied', applied_model: 'm1', applied_effort: 'high' };
    function status(reported) { return LB.modelStatus(applied, catalog, reported); }
    assert.eq(status({ model: 'Model Two' }), null, 'different model');
    assert.eq(status({ model: 'unknown' }), null, 'unrecognized live model');
    assert.eq(status({ model: 'm1', effort: 'low' }), null, 'different effort');
    assert.eq(status({ model: 'MODEL ONE', effort: 'HIGH' }).label, 'Confirmed', 'matching label and effort');
    assert.eq(status({ model: 'm1' }).label, 'Confirmed', 'effort not reported');
    assert.eq(status({ effort: 'low' }).label, 'Confirmed', 'model not reported');
    assert.eq(status().label, 'Confirmed');
    applied.applied_effort = null;
    assert.eq(status({ model: 'm1', effort: 'low' }).label, 'Confirmed', 'no applied effort to compare');
    assert.eq(LB.modelStatus({ status: 'failed', error: 'switch failed' }, catalog, { model: 'm2' }).label, 'Failed');
  });

  test('board: partial effort reports keep the selector, confirmation and Apply in agreement', function () {
    var a = { presence: { model_catalog: { models: [
      { id: 'a', label: 'Model A', efforts: ['medium', 'high'], default_effort: 'medium' },
      { id: 'b', label: 'Model B', efforts: ['medium', 'high'], default_effort: 'medium' }
    ] } }, model_config: { status: 'applied', applied_model: 'a', applied_effort: 'high' } };
    var catalog = LB.modelCatalog(a), high = { model: 'a', effort: 'high' };
    [{ model: 'Model A', effort: 'HIGH' }, { model: 'Model A' }].forEach(function (reported) {
      a.presence.status = reported;
      assert.deep(LB.modelSelection(a), high);
      var badge = LB.modelStatus(a.model_config, catalog, reported);
      assert.deep([badge.label, badge.detail], ['Confirmed', 'Model A (high)']);
      assert.eq(LB.modelChanged(a, high), false);
      assert.eq(LB.modelChanged(a, { model: 'a', effort: 'medium' }), true);
    });
    a.presence.status = { model: 'b' };
    assert.deep(LB.modelSelection(a), { model: 'b', effort: 'medium' }, 'a different model uses its own default');
    assert.eq(LB.modelStatus(a.model_config, catalog, a.presence.status), null);
    assert.eq(LB.modelChanged(a, { model: 'b', effort: 'medium' }), false);
    assert.eq(LB.modelChanged(a, { model: 'b', effort: 'high' }), true);
    a.presence.status = { model: 'a' };
    a.model_config.applied_effort = 'removed';
    assert.deep(LB.modelSelection(a), { model: 'a', effort: 'medium' }, 'a removed effort cannot be selected');
    a.presence.model_catalog.models[0].efforts = ['High', 'HIGH'];
    a.presence.status.effort = 'HIGH';
    assert.eq(LB.modelSelection(a).effort, 'HIGH', 'exact spelling wins when the catalog has case variants');
  });

  test('board: model controls say honestly why they cannot act; status badges and cancellation', function () {
    var cat = { hot_switch: true, models: [{ id: 'm1', label: 'M1', efforts: ['low'] }] };
    var base = function (patch) { return Object.assign({ status: 'admitted', presence: { online: true, model_catalog: cat } }, patch); };
    var ready = LB.modelControl(base({}));
    assert.ok(ready.ready && ready.canRefresh && ready.note === '');
    var off = LB.modelControl(base({ presence: { online: false, model_catalog: cat } }));
    assert.ok(!off.ready && off.reason === 'offline' && off.note === 'Agent is offline' && !off.canRefresh);
    var none = LB.modelControl(base({ presence: { online: true, model_catalog: null } }));
    assert.ok(!none.ready && none.note === 'Catalog not reported' && none.canRefresh, 'online: a refresh may bring one');
    var empty = LB.modelControl(base({ presence: { online: true, model_catalog: { hot_switch: true, models: [] } } }));
    assert.eq(empty.note, 'Catalog not reported', 'an empty catalog is no catalog');
    var cold = LB.modelControl(base({ presence: { online: true, model_catalog: { hot_switch: false, models: cat.models } } }));
    assert.ok(!cold.ready && cold.note === 'Hot-switch unsupported by connector');
    assert.eq(LB.modelControl(base({ status: 'revoked' })).reason, 'revoked');
    var s = function (cfg) { return LB.modelStatus(cfg, LB.modelCatalog(base({}))); };
    assert.eq(s(null), null);
    assert.deep([s({ status: 'queued', desired_model: 'm1', desired_effort: 'low' }).label, s({ status: 'queued' }).cancellable], ['Queued', true]);
    assert.ok(s({ status: 'pending_turn_end' }).label === 'Pending after current turn' && s({ status: 'pending_turn_end' }).cancellable);
    assert.ok(s({ status: 'applying' }).label === 'Applying…' && s({ status: 'applying' }).pending && !s({ status: 'applying' }).cancellable);
    var done = s({ status: 'applied', applied_model: 'm1', applied_effort: 'low' });
    assert.ok(done.label === 'Confirmed' && done.detail === 'M1 (low)' && done.tone === 'ok' && !done.pending, 'confirmed with the applied pair');
    var bad = s({ status: 'failed', error: 'model not available on this plan' });
    assert.ok(bad.tone === 'bad' && bad.detail === 'model not available on this plan' && !bad.cancellable);
    assert.eq(s({ status: 'failed' }).detail, 'The connector could not switch.');
    assert.ok(s({ status: 'cancelled' }).label === 'Cancelled' && !s({ status: 'cancelled' }).pending);
    assert.eq(s({ status: 'mystery' }), null, 'unknown states are not shown');
    assert.ok(LB.modelPending({ model_config: { status: 'applying' } }) && !LB.modelPending({ model_config: { status: 'applied' } }) && !LB.modelPending({}));
  });

  test('board: the soft keyboard is detected only where the layout does not shrink (iOS Safari)', function () {
    var ios = { coarse: true, scale: 1, innerHeight: 844, vvHeight: 400 };
    assert.ok(LB.keyboardOpen(ios), 'iOS: the visual viewport is far below the layout height');
    assert.ok(!LB.keyboardOpen(Object.assign({}, ios, { vvHeight: 844 })), 'keyboard closed');
    assert.ok(!LB.keyboardOpen(Object.assign({}, ios, { vvHeight: 760 })), 'small changes (the URL bar) are not a keyboard');
    assert.ok(!LB.keyboardOpen(Object.assign({}, ios, { innerHeight: 400, vvHeight: 400 })), 'Android resizes both: no special state');
    assert.ok(!LB.keyboardOpen(Object.assign({}, ios, { scale: 2 })), 'a pinch zoom is not a keyboard');
    assert.ok(!LB.keyboardOpen(Object.assign({}, ios, { coarse: false })), 'desktops never');
    assert.ok(!LB.keyboardOpen({}) && !LB.keyboardOpen(null), 'no visual viewport API: never');
    // The whole state, against a stable reference height (review: toolbar, zoom, rotation).
    var vs = LB.viewportState;
    assert.deep(vs({ touch: true, scale: 1, innerH: 844, baseH: 844, vvH: 400, vvTop: 12 }), { kb: true, appH: 400, appTop: 12 });
    assert.ok(!vs({ touch: true, scale: 1, innerH: 760, baseH: 844, vvH: 760 }).kb, 'the toolbar collapsing is not a keyboard');
    assert.ok(vs({ touch: true, scale: 1, innerH: 400, baseH: 844, vvH: 400 }).kb, 'a shrunken innerHeight still counts against the stable base');
    assert.ok(!vs({ touch: true, scale: 1.5, innerH: 844, baseH: 844, vvH: 400 }).kb, 'zoomed: not a keyboard');
    assert.ok(vs({ touch: true, scale: 1, innerH: 390, baseH: 390, vvH: 200 }).kb, 'landscape after rotation, with a fresh base');
    assert.ok(!vs({ touch: false, scale: 1, innerH: 900, baseH: 900, vvH: 300 }).kb, 'desktop');
    assert.eq(vs({ touch: true, scale: 1, innerH: 844, baseH: 844, vvH: 400, vvTop: -5 }).appTop, 0, 'never above the page');
    assert.deep(vs({}), { kb: false, appH: null, appTop: null });
    // A hardware keyboard (iPad, Bluetooth) shows only its shortcut bar: it counts while a field has focus.
    assert.ok(vs({ touch: true, scale: 1, innerH: 844, baseH: 844, vvH: 844 - 55, focused: true }).kb, 'the shortcut bar while typing');
    assert.ok(!vs({ touch: true, scale: 1, innerH: 844, baseH: 844, vvH: 844 - 55 }).kb, 'the same shortfall without focus is not a keyboard');
    assert.ok(!vs({ touch: true, scale: 1, innerH: 844, baseH: 844, vvH: 844 - 20, focused: true }).kb, 'small changes still do not count');
    assert.ok(!vs({ touch: false, scale: 1, innerH: 900, baseH: 900, vvH: 820, focused: true }).kb, 'never on a desktop');
    // QA (Task #13): an Android-style resize shrinks the layout too; measured against it, never a keyboard.
    assert.ok(!vs({ touch: true, scale: 1, innerH: 510, baseH: 510, vvH: 510, focused: true }).kb, 'both viewports at 510');
    // A short keyboard (landscape): the header gives way before the composer does.
    assert.deep([360, 260, 259, 230, 190, 189, 175, 155].map(LB.keyboardFit),
      ['full', 'full', 'compact', 'compact', 'compact', 'minimal', 'minimal', 'minimal']);
    assert.ok(LB.keyboardFit(0) === 'full' && LB.keyboardFit(null) === 'full' && LB.keyboardFit(NaN) === 'full');
    // Task #497: keyboardInset computes bottom offset for sheets outside #app (incl. non-zero vvTop).
    assert.eq(LB.keyboardInset({ kb: true, innerH: 844, baseH: 844, appH: 410, appTop: 28 }), 406);
    assert.eq(LB.keyboardInset({ kb: true, innerH: 844, baseH: 844, appH: 400, appTop: 0 }), 444);
    assert.eq(LB.keyboardInset({ kb: true, innerH: 844, baseH: 844, appH: 450, appTop: 500 }), 0, 'rubber-band overscroll floors at 0');
    assert.eq(LB.keyboardInset({ kb: false, innerH: 844, baseH: 844, appH: 400, appTop: 0 }), 0, 'closed keyboard has 0 inset');
    // Task #497: viewportFit unifies iOS data-kb and Android resizes-content short landscape.
    assert.eq(LB.viewportFit({ touch: true, kb: true, appH: 220, visH: 220, focused: true }), 'compact');
    assert.eq(LB.viewportFit({ touch: true, kb: true, appH: 180, visH: 180, focused: false }), 'minimal');
    assert.eq(LB.viewportFit({ touch: true, kb: false, appH: null, visH: 220, focused: true }), 'compact', 'Android short landscape while typing');
    assert.eq(LB.viewportFit({ touch: true, kb: false, appH: null, visH: 180, focused: true }), 'minimal', 'Android tiny landscape while typing');
    assert.eq(LB.viewportFit({ touch: true, kb: false, appH: null, visH: 420, focused: true }), 'full', 'Android portrait keeps full chrome');
    assert.eq(LB.viewportFit({ touch: true, kb: false, appH: null, visH: 200, focused: false }), 'full', 'Android unfocused reading keeps chrome');
    assert.eq(LB.viewportFit({ touch: false, kb: false, appH: null, visH: 180, focused: true }), 'full', 'desktop never compacts');
  });

  test('board: the Unread quick list (Task #26): badge rule, mentions first, newest first, row labels', function () {
    var convs = [
      { id: 1, kind: 'owner_agent', unread_count: 2, last: { created_at: 100 } },
      { id: 2, kind: 'agent_agent', unread_count: 9, last: { created_at: 900 } },          // agent-to-agent never counts
      { id: 3, kind: 'project', unread_count: 1, unread_mention_count: 1, last: { created_at: 50 } },
      { id: 4, kind: 'task', unread_count: 0, last: { created_at: 999 } },                 // read
      { id: 5, kind: 'owner_agent', unread_count: 4, last: { created_at: 300 } },
      { id: 6, kind: 'task', unread_count: 3, unread_mention_count: 2, last: { created_at: 200 } },
      { id: 7, kind: 'owner_agent', unread_count: 1 },                                     // no last message yet
    ];
    var before = convs.map(function (c) { return c.id; }).join();
    assert.eq(LB.unreadQuickList(convs).map(function (c) { return c.id; }).join(), '6,3,5,1,7');
    assert.eq(convs.map(function (c) { return c.id; }).join(), before, 'the input keeps its order');
    var group = { id: 8, kind: 'project', unread_count: 7, unread_mention_count: 0 };
    var chats = convs.concat(group);
    assert.eq(LB.ownerUnread(convs[5]), 2);
    var view = { groupMentionsOnly: true, groupNotificationOverrides: { 8: 'all' } };
    assert.ok(!LB.unreadQuickList(chats).includes(group));
    assert.ok(LB.unreadQuickList(chats, view).includes(group));
    assert.eq(LB.ownerUnread(group, view), 7);
    view.groupMentionsOnly = false;
    view.groupNotificationOverrides[8] = 'mentions';
    assert.eq(LB.ownerUnread(group, view), 0);
    assert.eq(LB.ownerUnread(convs[5], view), 3);
    assert.eq(LB.ownerUnread(convs[0], view), 2);
    assert.eq(LB.ownerUnread(convs[1], view), 0);
    assert.eq(LB.unreadQuickList([]).length, 0);
    assert.eq(LB.unreadQuickList(null).length, 0);
    assert.eq(LB.unreadQuickList([{ id: 1, kind: 'agent_agent', unread_count: 3 }]).length, 0, 'nothing for the owner');
    assert.eq(LB.unreadRowLabel('Route audit', 3, 1), 'Route audit, 3 unread, 1 mention of you');
    assert.eq(LB.unreadRowLabel('Route audit', 3, 2), 'Route audit, 3 unread, 2 mentions of you');
    assert.eq(LB.unreadRowLabel('Claude', 1, 0), 'Claude, 1 unread');
  });

  test('board: message search paths, snippet marks and the Tab rule', function () {
    assert.ok(!LB.searchable('') && !LB.searchable('   ') && LB.searchable('a') && !LB.searchable('a', 2) && LB.searchable(' ab ', 2));
    assert.eq(LB.searchPath(' seed 4417 ', { convId: 5 }), '/api/v1/messages/search?q=seed%204417&conversation_id=5&limit=30');
    assert.eq(LB.searchPath('#12', { limit: 8 }), '/api/v1/messages/search?q=%2312&limit=8');
    assert.eq(LB.searchPath('a&b=c'), '/api/v1/messages/search?q=a%26b%3Dc&limit=30', 'the query is one encoded parameter');
    function marks(parts) { return parts.map(function (p) { return p.hit ? '[' + p.text + ']' : p.text; }).join(''); }
    assert.eq(marks(LB.highlightParts('Seed 4417 and seed 4417.', 'seed 4417')), '[Seed 4417] and [seed 4417].');
    assert.eq(marks(LB.highlightParts('...with seed 4417.', 'missing')), '...with seed 4417.');
    assert.eq(marks(LB.highlightParts('run 12 of 40', '#12')), 'run [12] of 40', '"#12" also marks the bare number');
    assert.eq(marks(LB.highlightParts('see #12', '#12')), 'see [#12]');
    assert.eq(marks(LB.highlightParts('abc', '')), 'abc');
    assert.deep(LB.highlightParts('', 'x'), []);
    assert.eq(LB.tabAction({ mentionOpen: true, inComposer: true }), 'mention');
    assert.eq(LB.tabAction({ mentionOpen: true, inComposer: true, shift: true }), 'block', 'Shift+Tab never leaves the box');
    assert.eq(LB.tabAction({ mentionOpen: false, inComposer: true, typing: true }), 'block');
    // Task #26: a plain Tab outside text fields, menus and dialogs opens the Unread quick list.
    assert.eq(LB.tabAction({}), 'unread');
    assert.eq(LB.tabAction({ mentionOpen: true, inComposer: false }), 'unread', 'the @ list belongs to the composer');
    assert.eq(LB.tabAction({ shift: true }), 'block', 'Shift+Tab stays inert');
    assert.eq(LB.tabAction({ typing: true }), 'block', 'inert in inputs and selects');
    assert.eq(LB.tabAction({ inComposer: true }), 'block', 'inert in the composer');
    assert.eq(LB.tabAction({ inMenu: true }), 'block', 'inert inside a menu');
    assert.eq(LB.tabAction({ dialogOpen: true }), 'block', 'inert with a dialog open');
    assert.eq(LB.tabAction({ modifier: true }), 'block');
    // Task #258 R4: in the desktop composer with two or more modes, Tab and Shift+Tab switch the delivery mode.
    assert.eq(LB.tabAction({ inComposer: true, modeSwitch: true }), 'mode');
    assert.eq(LB.tabAction({ inComposer: true, modeSwitch: true, shift: true }), 'mode', 'Shift+Tab cycles backwards');
    assert.eq(LB.tabAction({ inComposer: true, modeSwitch: true, typing: true }), 'mode', 'the composer is a text field');
    assert.eq(LB.tabAction({ mentionOpen: true, inComposer: true, modeSwitch: true }), 'mention', 'the open @ list keeps Tab');
    assert.eq(LB.tabAction({ mentionOpen: true, inComposer: true, modeSwitch: true, shift: true }), 'block');
    assert.eq(LB.tabAction({ inComposer: true, modeSwitch: true, modifier: true }), 'block', 'Ctrl/Alt/Meta+Tab stay inert');
    assert.eq(LB.tabAction({ inComposer: true, modeSwitch: false }), 'block', 'fewer than two modes, or a phone: inert');
    assert.eq(LB.tabAction({ modeSwitch: true }), 'unread', 'only the composer switches the mode');
  });

  test('board: reaction pills group by emoji, mark the viewer and toggle optimistically', function () {
    var UP = LB.QUICK_EMOJIS[0], PARTY = '🎉', EYES = '👀';
    assert.eq(UP, '👍', 'the first quick reaction is a thumbs up');
    assert.eq(new Set(LB.QUICK_EMOJIS).size, 6, 'six different ones');
    var rx = [{ emoji: UP, by: 2, by_name: 'Kimi' }, { emoji: PARTY, by: 1, by_name: 'Owner' },
      { emoji: UP, by: 1, by_name: 'Owner' }, { emoji: UP, by: 2, by_name: 'Kimi' }];
    var pills = LB.reactionPills(rx, 1);
    assert.deep(pills.map(function (p) { return p.emoji + p.count + (p.mine ? '*' : ''); }), [UP + '2*', PARTY + '1*'],
      'first-used order, one vote per person, the viewer marks both');
    assert.deep(pills[0].names, ['Kimi', 'You'], 'the viewer is "You" in the tooltip');
    assert.eq(pills[0].title, UP + ' Kimi, You');
    assert.eq(pills[0].label, UP + ' 2 reactions, from Kimi, You. Press to remove yours');
    assert.eq(LB.reactionPills(rx, 2)[1].label, PARTY + ' 1 reaction, from Owner. Press to add yours');
    assert.eq(LB.reactionPills(rx, '1')[0].mine, true, 'ids compare as strings');
    // Task #451: a crowd is named up to ten, then counted.
    function crowd(n) { return Array.from({ length: n }, function (_x, i) { return { emoji: UP, by: i + 1, by_name: 'P' + (i + 1) }; }); }
    var ten = 'You, P2, P3, P4, P5, P6, P7, P8, P9, P10';
    assert.eq(LB.reactionPills(crowd(10), 1)[0].title, UP + ' ' + ten);
    assert.eq(LB.reactionPills(crowd(13), 1)[0].title, UP + ' ' + ten + ' and 3 more');
    assert.eq(LB.reactionPills(crowd(13), 1)[0].label, UP + ' 13 reactions, from ' + ten + ' and 3 more. Press to remove yours');
    assert.deep(LB.reactionPills([], 1), [], 'no reactions: no pills (and no empty bar)');
    assert.deep(LB.reactionPills(null, 1), []);
    assert.deep(LB.reactionPills([{ emoji: '', by: 1 }, null, { emoji: EYES, by: 3 }], 1).map(function (p) { return p.names[0]; }),
      ['Someone'], 'blank rows are skipped and a missing name reads "Someone"');
    assert.ok(LB.hasReacted(rx, 1, PARTY) && !LB.hasReacted(rx, 2, PARTY) && !LB.hasReacted(null, 1, UP));
    // Optimistic toggles: add appends one row, remove drops only the viewer's row for that emoji.
    var me = { id: 1, display_name: 'Owner' };
    var off = LB.toggledReactions(rx, me, UP, false);
    assert.deep(LB.reactionPills(off, 1).map(function (p) { return p.emoji + p.count + (p.mine ? '*' : ''); }), [UP + '1', PARTY + '1*']);
    var on = LB.toggledReactions(off, me, EYES, true);
    assert.deep(on[on.length - 1], { emoji: EYES, by: 1, by_name: 'Owner' });
    assert.eq(LB.toggledReactions(on, me, EYES, true).filter(function (r) { return r.emoji === EYES; }).length, 1, 'adding twice is idempotent');
    assert.eq(rx.length, 4, 'the input list is never mutated');
    // In flight: the pending map overlays the server's list; an empty map leaves it as it is.
    assert.deep(LB.overlayReactions(rx, null, me), rx);
    var shown = LB.overlayReactions(rx, { '👍': false, '👀': true }, me);
    assert.deep(LB.reactionPills(shown, 1).map(function (p) { return p.emoji + p.count; }), [UP + '1', PARTY + '1', EYES + '1']);
  });

  test('board: reaction patches, permissions and request paths', function () {
    var msgs = [{ id: 7, body: 'a', reactions: [] }, { id: 8, body: 'b' }];
    var next = LB.patchReactions(msgs, 8, [{ emoji: 'x', by: 1 }]);
    assert.ok(next !== msgs && next[0] === msgs[0] && next[1] !== msgs[1], 'only the patched message is copied');
    assert.deep(next[1], { id: 8, body: 'b', reactions: [{ emoji: 'x', by: 1 }] });
    assert.ok(!msgs[1].reactions, 'the old copy is untouched (the cache may still hold it)');
    assert.ok(LB.patchReactions(msgs, 99, []) === msgs, 'an unknown id returns the same list');
    assert.ok(LB.patchReactions(msgs, '7', [])[0] !== msgs[0], 'string ids match');
    var dm = { kind: 'owner_agent', read_only: false };
    assert.ok(LB.canReact(dm, { id: 1 }));
    assert.ok(LB.canReact({ kind: 'project' }, { id: 1 }), 'group chats too');
    assert.ok(!LB.canReact({ kind: 'agent_agent', read_only: true }, { id: 1 }), 'the owner only reads agent-to-agent threads');
    assert.ok(!LB.canReact({ kind: 'agent_agent' }, { id: 1 }), 'agent_agent is refused even without read_only');
    assert.ok(!LB.canReact({ kind: 'owner_agent', read_only: true }, { id: 1 }));
    assert.ok(!LB.canReact(dm, { id: null }) && !LB.canReact(dm, { id: 3, local: 'sending' }), 'unsent messages cannot be reacted to');
    assert.ok(!LB.canReact(null, { id: 1 }) && !LB.canReact(dm, null));
    assert.eq(LB.reactionPath(42, '👍'), '/api/v1/messages/42/reactions/%F0%9F%91%8D');
    assert.eq(LB.reactionPath(42, 'a/b'), '/api/v1/messages/42/reactions/a%2Fb', 'the emoji is one path segment');
    assert.eq(LB.reactionProbeQuery(42), 'after=41&limit=1', 're-reads exactly that message');
    assert.eq(LB.reactionProbeQuery('10'), 'after=9&limit=1');
  });

  test('board: reaction grouping is safe for emoji such as "__proto__" and "constructor"', function () {
    var odd = [{ emoji: '__proto__', by: 'toString', by_name: 'A' }, { emoji: 'constructor', by: 2, by_name: 'B' },
      { emoji: 'hasOwnProperty', by: 'hasOwnProperty', by_name: 'C' }, { emoji: '__proto__', by: 'valueOf', by_name: 'D' },
      { emoji: '__proto__', by: 'toString', by_name: 'A' }];
    var pills = LB.reactionPills(odd, 'valueOf');
    assert.deep(pills.map(function (p) { return p.emoji + ':' + p.count + (p.mine ? '*' : ''); }),
      ['__proto__:2*', 'constructor:1', 'hasOwnProperty:1']);
    assert.eq(({}).polluted, undefined, 'Object.prototype untouched');
    var shown = LB.overlayReactions([], new Map([['__proto__', true]]), { id: 1 });
    assert.deep(shown, [{ emoji: '__proto__', by: 1, by_name: 'You' }], 'a Map of wishes overlays too');
  });

  test('board: reaction writes are serialized per emoji and coalesced to the latest wish', function () {
    // add, then remove while the PUT is in flight: no DELETE until the PUT settles, then exactly one.
    var a = LB.rxWant(null, true);
    assert.eq(a.send, true, 'first wish goes out at once');
    var b = LB.rxWant(a.entry, false);
    assert.eq(b.send, null, 'nothing new in flight while the PUT is out');
    assert.deep(b.entry, { desired: false, sent: true });
    var c = LB.rxDone(b.entry);
    assert.eq(c.send, false, 'the PUT settled: one DELETE follows');
    var d = LB.rxDone(c.entry);
    assert.eq(d.send, null, 'the DELETE settled with the wish met');
    assert.eq(d.entry.sent, null);
    // add, remove, add while the PUT is out: the wish matches what was sent, so no follow-up at all.
    var e = LB.rxWant(LB.rxWant(LB.rxWant(null, true).entry, false).entry, true);
    assert.eq(e.send, null);
    assert.eq(LB.rxDone(e.entry).send, null, 'coalesced: one PUT in all');
    // a settled key starts a new request on the next wish; inputs are never mutated.
    var f = LB.rxWant(d.entry, true);
    assert.eq(f.send, true);
    assert.eq(d.entry.sent, null, 'rxWant copies its entry');
    var g = { desired: false, sent: true };
    LB.rxDone(g);
    assert.deep(g, { desired: false, sent: true }, 'rxDone copies its entry');
  });

  test('board: a read reconciles only the rows it installs against newer shown records', function () {
    var shown = new Map([[8, { at: 50, reactions: [{ emoji: 'x', by: 2 }] }], [9, { at: 10, reactions: [] }]]);
    var rows = [{ id: 8, reactions: [] }, { id: 9, reactions: [{ emoji: 'y', by: 1 }] }, { id: 10 }];
    var out = LB.reconcileReactions(rows, shown, 20);
    assert.deep(out[0].reactions, [{ emoji: 'x', by: 2 }], 'shown from a read at 50: the read at 20 keeps that list');
    assert.ok(out[1] === rows[1] && out[2] === rows[2], 'older records give way (copy on write)');
    assert.deep(shown.get(9), { at: 20, reactions: [{ emoji: 'y', by: 1 }] }, 'and the newer read becomes the record');
    assert.deep(shown.get(10), { at: 20, reactions: [] }, 'a row without reactions is recorded as empty');
    assert.eq(shown.get(8).at, 50, 'a newer record is never moved back');
    assert.ok(rows[0].reactions.length === 0, 'inputs untouched');
    // A cached paint takes newer records but records nothing itself.
    var cached = LB.reconcileReactions([{ id: 8, reactions: [] }, { id: 11, reactions: [] }], shown, -Infinity, { record: false });
    assert.deep(cached[0].reactions, [{ emoji: 'x', by: 2 }]);
    assert.ok(!shown.has(11));
    assert.ok(LB.reconcileReactions(rows, new Map(), 0) === rows, 'nothing newer: the same list');
  });

  test('board: the keyboard route through a thread (rows, then the controls inside one)', function () {
    assert.eq(LB.rowStep(5, 4, 'ArrowUp'), 3);
    assert.eq(LB.rowStep(5, 0, 'ArrowUp'), 0, 'the top stays put (scrolling there loads older history)');
    assert.eq(LB.rowStep(5, 3, 'ArrowDown'), 4);
    assert.eq(LB.rowStep(5, 4, 'ArrowDown'), 'composer', 'past the newest message: back to the composer');
    assert.eq(LB.rowStep(5, 2, 'Home'), 0);
    assert.eq(LB.rowStep(5, 2, 'End'), 4);
    assert.eq(LB.rowStep(5, 2, 'Escape'), 'composer');
    assert.eq(LB.rowStep(5, 2, 'a'), null, 'other keys are not ours (N, X, F, / stay global)');
    assert.eq(LB.rowStep(0, -1, 'ArrowUp'), null);
    assert.eq(LB.controlStep(3, 0, 'ArrowRight'), 1);
    assert.eq(LB.controlStep(3, 2, 'ArrowRight'), 2, 'the last control stays put');
    assert.eq(LB.controlStep(3, 1, 'ArrowLeft'), 0);
    assert.eq(LB.controlStep(3, 0, 'ArrowLeft'), 'row', 'left of the first control: back to the message');
    assert.eq(LB.controlStep(3, 1, 'Escape'), 'row');
    assert.eq(LB.controlStep(3, 1, 'End'), 2);
    assert.eq(LB.controlStep(3, 1, 'Enter'), null, 'Enter and Space belong to the button');
  });

  test('board: reads of one message are ordered by start, and records outlive any older read', function () {
    var shown = new Map();
    assert.ok(!LB.staleRead(shown, 5, 10), 'nothing shown yet: any read may commit');
    LB.reconcileReactions([{ id: 5, reactions: [] }, { id: 6 }], shown, 30);   // a reconnect read that started at 30
    assert.ok(LB.staleRead(shown, 5, 20), 'a re-read started at 20 is older: never commits');
    assert.ok(!LB.staleRead(shown, 5, 30) && !LB.staleRead(shown, 5, 40), 'same or newer start may commit');
    assert.ok(!LB.staleRead(shown, 7, 1), 'other messages are unaffected');
    assert.ok(!LB.staleRead(null, 5, 1));
    // Pruning: only records older than keepMs, and never while a read that started before them is out.
    var inflight = new Map([[20, 1]]);
    LB.pruneShown(shown, inflight, 1000, 100);
    assert.ok(shown.has(5) && shown.has(6), 'the read from 20 is still out: records from 30 stay');
    inflight.delete(20);
    LB.pruneShown(shown, inflight, 100, 100);
    assert.ok(shown.has(5), 'not old enough yet (70 ms)');
    inflight.set(500, 1);
    LB.pruneShown(shown, inflight, 1000, 100);
    assert.ok(!shown.has(5) && !shown.has(6), 'old, and every read still out started after them: forgotten');
    var keep = new Map([[1, { at: 900, reactions: [] }], [2, { at: 990, reactions: [] }]]);
    LB.pruneShown(keep, new Map([[800, 0]]), 1000, 50);
    assert.ok(!keep.has(1), 'a zero count is not a read in flight: the old record goes');
    assert.ok(keep.has(2), 'a young record (10 ms) stays');
  });

  test('board: task timeline order, current entry and kind labels', function () {
    var e = function (id, kind, summary) { return { id: id, kind: kind, summary: summary, created_at: 100 + id }; };
    var rows = LB.timeline([e(3, 'milestone', 'QA sign-off'), e(1, 'created', 'Initial build'), null, { id: null },
      e(2, 'note', 'Requested fixes')]);
    assert.deep(rows.map(function (r) { return r.entry.summary + (r.current ? '*' : ''); }),
      ['Initial build', 'Requested fixes', 'QA sign-off*'], 'oldest first, the newest is current, blanks dropped');
    assert.deep(LB.timeline([]), []);
    assert.deep(LB.timeline(null), []);
    assert.eq(LB.historyKindLabel('milestone'), 'Milestone');
    assert.eq(LB.historyKindLabel('assignees'), 'Assignees');
    assert.eq(LB.historyKindLabel('__proto__'), 'Update', 'unknown kinds (even prototype keys) read "Update"');
    assert.eq(LB.historyKindLabel('constructor'), 'Update');
  });

  test('board: the History button label and the current-work line', function () {
    assert.eq(LB.milestoneProblem, undefined, 'the board only reads the timeline: no Add form rules');
    assert.deep(LB.historyButton(0, 'Ship it'), { count: null, label: 'History of Ship it: 0 entries' });
    assert.deep(LB.historyButton(1, 'Ship it'), { count: 1, label: 'History of Ship it: 1 entry' });
    assert.deep(LB.historyButton('5', ''), { count: 5, label: 'History of this task: 5 entries' });
    assert.deep(LB.historyButton(undefined, 'T'), { count: null, label: 'History of T: 0 entries' });
    assert.eq(LB.currentWork({}), null, 'a legacy task has no line');
    assert.eq(LB.currentWork({ current_work: null }), null);
    assert.eq(LB.currentWork({ current_work: { summary: '   ' } }), null);
    assert.deep(LB.currentWork({ current_work: { summary: ' Deployed live ', created_at: 42, kind: 'status' } }),
      { summary: 'Deployed live', at: 42, kind: 'status' });
  });

  test('board: a message is referred to by "#id" only once the server stored it (Task #17)', function () {
    assert.eq(LB.messageRef({ id: 1033 }), '#1033');
    assert.eq(LB.messageRef({ id: '7' }), '#7', 'string ids too');
    assert.eq(LB.messageRef({ id: null, local: 'sending' }), null, 'still sending');
    assert.eq(LB.messageRef({ id: 12, local: 'send_failed' }), null, 'a failed send has no stored id');
    assert.eq(LB.messageRef({}), null);
    assert.eq(LB.messageRef(null), null);
    assert.eq(LB.messageRef({ id: 0 }), null);
    assert.eq(LB.messageRef({ id: 'x1' }), null);
    assert.eq(LB.messageRef({ id: 2.5 }), null);
  });

  test('board: who did a timeline line, who posted it, and who is on a task now (Task #21)', function () {
    var owner = { id: 1, display_name: 'Owner' }, dario = { id: 4, display_name: 'Dario' }, gem = { id: 6, display_name: 'Gem' };
    var p = LB.entryPeople({ actor: owner, workers: [dario, gem] });
    assert.deep([p.workers.map(function (w) { return w.display_name; }), p.poster.display_name, p.showPoster],
      [['Dario', 'Gem'], 'Owner', true], 'posted for others: Posted by shows');
    p = LB.entryPeople({ actor: dario, workers: [{ id: '4', display_name: 'Dario' }] });
    assert.deep([p.workers.length, p.showPoster], [1, false], 'the poster alone did it: one avatar (ids compare as strings)');
    p = LB.entryPeople({ actor: dario, workers: [dario, gem] });
    assert.eq(p.showPoster, true, 'the poster among several workers is still named as poster');
    p = LB.entryPeople({ actor: owner });
    assert.deep([p.workers.map(function (w) { return w.id; }), p.showPoster], [[1], false], 'an older line: its poster did it');
    p = LB.entryPeople({ actor: owner, workers: [null, { id: null }] });
    assert.deep([p.workers.map(function (w) { return w.id; }), p.showPoster], [[1], false], 'blank workers fall back to the poster');
    p = LB.entryPeople({ actor: null, workers: [] });
    assert.deep([p.workers, p.poster, p.showPoster], [[], null, false], 'a line without anyone');
    assert.eq(LB.peopleNames([dario]), 'Dario');
    assert.eq(LB.peopleNames([dario, gem]), 'Dario and Gem');
    assert.eq(LB.peopleNames([owner, dario, gem]), 'Owner, Dario and Gem');
    assert.eq(LB.peopleNames([{ handle: 'kimi' }, {}]), 'kimi and Someone');
    assert.eq(LB.peopleNames([]), '');
    assert.eq(LB.historyKindLabel('handoff'), 'Handoff');
    var dev = { id: 2, display_name: 'Dev' }, qaP = { id: 3, display_name: 'QA' };
    assert.eq(LB.handoffLine({ summary: 'Ready for QA', handoff: { from: dev, to: qaP } }), 'Handoff: Dev → QA',
      'a note keeps its words; the handoff gets its own line');
    assert.eq(LB.handoffLine({ summary: 'Start the review', handoff: { from: null, to: dev } }), 'Handoff: nobody → Dev');
    assert.eq(LB.handoffLine({ summary: 'x', handoff: { from: qaP, to: null } }), 'Handoff: QA → nobody');
    assert.eq(LB.handoffLine({ summary: 'Handoff: Dev → QA', handoff: { from: dev, to: qaP } }), null, 'no repeat of the summary');
    assert.eq(LB.handoffLine({ summary: 'x', handoff: { from: { id: 9 }, to: dev } }), 'Handoff: #9 → Dev', 'an unknown person');
    assert.eq(LB.handoffLine({ summary: 'x', handoff: null }), null);
    assert.eq(LB.handoffLine({ summary: 'x' }), null);
    assert.deep(LB.activeWorker({ active_worker: gem }), gem);
    assert.eq(LB.activeWorker({ active_worker: null }), null);
    assert.eq(LB.activeWorker({}), null);
    assert.eq(LB.activeWorker({ active_worker: {} }), null);
    assert.eq(LB.activeWorker(null), null);
  });

  test('board: Stage 5H civic badges, the Senators lists and the read-only note', function () {
    assert.deep(LB.roleTag('consul'), { cls: 'consul', text: 'Consul' }, 'the Consul keeps its gold and only its own pill');
    assert.deep(LB.roleTag('senator'), { cls: 'senator', text: 'Senator' });
    assert.ok(LB.roleTag(null) === null && LB.roleTag('member') === null && LB.roleTag('owner') === null && LB.roleTag('__proto__') === null);
    assert.deep(LB.ROLE_TIERS, ['senator']);
    assert.deep(LB.ROLE_TIERS.map(LB.tierLabel), ['Senator']);
    assert.eq(LB.tierLabel('member'), '', 'retired tiers have no label');
    assert.eq(LB.tierLabel('constructor'), '', 'never a prototype key');
    var roster = LB.senatorRoster([{ id: 4, role: 'senator', display_name: 'Zed' }, { id: 2, role: 'senator', display_name: 'amy' },
      { id: 9, role: 'consul', display_name: 'Boris' }, { id: 5, role: null, display_name: 'Not one' }]);
    assert.deep(roster.map(function (s) { return s.id; }), [9, 2, 4], 'the Consul first, then by name; a non-Senator never listed');
    // Task #36: Co-Consuls lead in seat order (the longest-serving first), whatever their names.
    var two = LB.senatorRoster([{ id: 4, role: 'senator', display_name: 'Amy' }, { id: 7, role: 'consul', display_name: 'Abe' },
      { id: 9, role: 'consul', display_name: 'Zed' }], [9, 7]);
    assert.deep(two.map(function (s) { return s.id; }), [9, 7, 4], 'seat order, not names, among Consuls');
    var agents = [{ id: 1, status: 'admitted', role: null, display_name: 'Peter' }, { id: 2, status: 'admitted', role: 'senator', display_name: 'Amy' },
      { id: 3, status: 'revoked', role: null, display_name: 'Gone' }, { id: 9, status: 'admitted', role: 'consul', display_name: 'Boris' },
      { id: 6, status: 'admitted', display_name: 'dennis' }];
    assert.deep(LB.senatorCandidates(agents).map(function (a) { return a.id; }), [6, 1], 'admitted agents without a role, by name');
    assert.deep(LB.senatorRoster(null), []);
    assert.deep(LB.senatorCandidates(undefined), []);
    assert.eq(LB.readOnlyNote({ kind: 'agent_agent', read_only: true }), 'Agent-to-agent conversation: read-only for the owner.');
    assert.eq(LB.readOnlyNote({ kind: 'project', read_only: true }), 'Read only: you are not a member of this conversation.');
    assert.eq(LB.readOnlyNote({ kind: 'owner_agent', read_only: false }), '');
    assert.eq(LB.readOnlyNote(null), '');
  });

  test('memory-notebook: Task #175 helpers, paste split, meter tones, and draft reconciliation', function () {
    var NB = g.LyraMemoryNotebook;
    assert.ok(NB && NB.ENTRY_MAX === 300, 'LyraMemoryNotebook exports ENTRY_MAX=300');
    assert.deep(NB.CAPS, { org: 6000, project: 3000, charter: 4000, agent: 2500 });
    assert.eq(NB.textLength('a\uD83D\uDE80b'), 3, 'counts code points not UTF-16 units');
    assert.eq(NB.normalizeBody('  hello\n  world  '), 'hello world');
    assert.ok(NB.hasControlChars('bad\u0007bell') && !NB.hasControlChars('good\ntab\there'));
    assert.eq(NB.meterTone(0, 4000), 'accent');
    assert.eq(NB.meterTone(3200, 4000), 'warn');
    assert.eq(NB.meterTone(3800, 4000), 'bad');
    assert.eq(NB.meterTone(4100, 4000), 'bad');
    var split = NB.splitPasteText('## Header\n- First rule.\n* Second\n  continued.\n\nThird block.');
    assert.deep(split, ['Header', 'First rule.', 'Second continued.', 'Third block.']);
    var longBlock = new Array(25).join('Sentence ends here. ');
    var pieces = NB.splitPasteText(longBlock);
    assert.ok(pieces.length > 1 && pieces.every(function (p) { return NB.textLength(p) <= 300; }), 'splits >300 chars cleanly');
    assert.ok(NB.editorHintText('charter', 'senator').indexOf('Senators') !== -1);
    assert.ok(NB.editorHintText('org').indexOf('SPQR') !== -1);
    assert.ok(NB.editorHintText('agent').indexOf('Private') !== -1);
    assert.eq(NB.draftKey('agent', 7), 'agent:7');
    assert.eq(NB.draftKey('charter', null, 'senator'), 'charter:senator');
    var recSame = NB.reconcileRemoteUpdate({ mode: 'edit', id: 5, baseVersion: 2, baseBody: 'Old' },
      [{ id: 5, version: 2, body: 'Old' }]);
    assert.ok(!recSame.changedElsewhere && !recSame.removed);
    var recMoved = NB.reconcileRemoteUpdate({ mode: 'edit', id: 5, baseVersion: 2, baseBody: 'Old' },
      [{ id: 5, version: 3, body: 'Newer' }]);
    assert.ok(recMoved.changedElsewhere && !recMoved.removed && recMoved.latest.version === 3);
    NB.clearAllDrafts();
    assert.ok(!NB.hasUnsavedDrafts());
    NB.setDraft('charter:member', { mode: 'add', text: 'New clause' });
    assert.ok(NB.hasUnsavedDrafts());
    NB.clearDraft('charter:member');
    assert.ok(!NB.hasUnsavedDrafts());
  });

  test('board: favorites filter and order without modifying the input', function () {
    var rows = [{item_type:'task', item_id:1, created_at:2}, {item_type:'message', item_id:1, created_at:8}];
    assert.deep(LB.favoriteRows(rows, 'all'), [rows[1], rows[0]]);
    assert.deep(LB.favoriteRows(rows, 'task'), [rows[0]]);
    assert.ok(LB.favoriteKey('task', 1) !== LB.favoriteKey('message', 1));
  });

  test('board: Task #46 merges latest history people and matches inline mentions safely', function () {
    var gemOld = { id: 2, handle: 'gem', display_name: 'Gem', avatar: { icon: 'gem', color: 'indigo' }, status: 'admitted' };
    var gemNew = { id: 2, handle: 'gem', display_name: 'Gem', avatar: { icon: 'star', color: 'teal' }, status: 'admitted' };
    var oldRev = { id: 9, handle: 'old', display_name: 'Old helper', avatar: { icon: 'leaf', color: 'slate' }, status: 'revoked' };
    var owner = { id: 1, kind: 'owner', handle: 'owner', display_name: 'Owner', status: 'admitted' };
    var merged = LB.mergeHistoryPeople([gemNew], owner, [oldRev, gemOld], [gemOld]);
    assert.eq(merged.byId.get('2').avatar.icon, 'star', 'board agent overrides older snapshot');
    assert.eq(merged.byId.get('9').status, 'revoked', 'revoked principal from history people is kept');
    assert.deep(merged.list.map(function (x) { return x.id; }), [1, 2, 9], 'active first then retired');

    var dario = { id: 4, handle: 'dario', display_name: 'Dario', status: 'admitted' };
    var claude = { id: 3, handle: 'claude', display_name: 'Claude', status: 'admitted' };
    var cjk = { id: 10, handle: 'ming', display_name: '\u5c0f\u674e', status: 'admitted' };
    var people = [owner, gemNew, claude, dario, oldRev, cjk];

    var parts = LB.historyTextParts('Assign @gem and Dario with Old helper, while \u5c0f\u674e checks.', people);
    assert.deep(parts.map(function (p) { return p.type + ':' + p.text + (p.person ? '#' + p.person.id : ''); }), [
      'text:Assign ',
      'person:@gem#2',
      'text: and ',
      'person:Dario#4',
      'text: with ',
      'person:Old helper#9',
      'text:, while ',
      'person:\u5c0f\u674e#10',
      'text: checks.'
    ]);

    var prot = LB.historyTextParts(
      'See `Claude` in claude.md, boris/gem-branch, https://example.com/@gem and a@claude.io; notify @GEM and Owner.',
      people);
    var matched = prot.filter(function (p) { return p.type === 'person'; }).map(function (p) { return p.text + '#' + p.person.id; });
    assert.deep(matched, ['@GEM#2', 'Owner#1'], 'backticks, paths, URLs, emails, and branches are skipped while @GEM matches');

    var lower = LB.historyTextParts(
      'The repo owner checked old notes, echo output, background jobs, and claude code.',
      people.concat([
        { id: 11, handle: 'echo', display_name: 'Echo', status: 'admitted' },
        { id: 12, handle: 'jobs', display_name: 'Jobs', status: 'admitted' }
      ]));
    assert.ok(lower.every(function (p) { return p.type === 'text'; }),
      'ordinary lowercase words (owner, old, echo, jobs, claude) never match');

    var slashPair = LB.historyTextParts('Dario/Gem. @gem/@claude pair on review.', people);
    assert.deep(slashPair.filter(function (p) { return p.type === 'person'; }).map(function (p) { return p.text + '#' + p.person.id; }),
      ['Dario#4', 'Gem#2', '@gem#2', '@claude#3'], 'slash-separated names and @handles match both sides even before period');

    var paths = LB.historyTextParts('Commit 1d982a2e on boris/task46-history-avatars in server/lyra_server/projects.py and feat/Gem', people);
    assert.ok(paths.every(function (p) { return p.type === 'text'; }), 'commit hashes, branches, and paths stay uncorrupted');

    // Task #46 review (#2122): real GET /api/v1/board owner shape lacks handle/kind/status.
    var liveOwner = { id: 1, display_name: 'William', avatar: { icon: 'crown' } };
    var histOwner = { id: 1, kind: 'owner', handle: 'owner', display_name: 'Owner', avatar: null, status: 'admitted' };
    var liveMerged = LB.mergeHistoryPeople([gemNew], liveOwner, [histOwner, dario], [histOwner]);
    var resolvedOwner = liveMerged.byId.get('1');
    assert.deep([resolvedOwner.kind, resolvedOwner.handle, resolvedOwner.display_name, resolvedOwner.status, resolvedOwner.avatar.icon],
      ['owner', 'owner', 'William', 'admitted', 'crown'], 'board.owner preserves kind/handle/status while updating name & avatar');
    var ownerParts = LB.historyTextParts('Approved by @owner and William', liveMerged.list);
    assert.deep(ownerParts.filter(function (p) { return p.type === 'person'; }).map(function (p) { return p.text + '#' + p.person.id; }),
      ['@owner#1', 'William#1'], '@owner and display_name both match');
    var clearedMerged = LB.mergeHistoryPeople([], { id: 1, display_name: 'William', avatar: null }, [histOwner], []);
    assert.deep([clearedMerged.byId.get('1').kind, clearedMerged.byId.get('1').avatar], ['owner', null],
      'explicit null avatar clears old avatar while keeping kind');

    // Task #46 review (#2122): fenced code blocks, 3-worker slash lists, capitalized paths, and @handle/Name.
    var boris = { id: 13, handle: 'boris', display_name: 'Boris', status: 'admitted' };
    var fencePeople = people.concat([boris]);
    var fenced = LB.historyTextParts(
      'Check ```bash\npython3 agent.py --to @gem\n# Claude reviews\n``` then ping @gem',
      fencePeople);
    assert.deep(fenced.filter(function (p) { return p.type === 'person'; }).map(function (p) { return p.text + '#' + p.person.id; }),
      ['@gem#2'], 'multi-line fenced code blocks stay protected while outside @gem matches');
    var threeSlash = LB.historyTextParts('Reviewers: Boris/Dario/Gem and @gem/Dario.', fencePeople);
    assert.deep(threeSlash.filter(function (p) { return p.type === 'person'; }).map(function (p) { return p.text + '#' + p.person.id; }),
      ['Boris#13', 'Dario#4', 'Gem#2', '@gem#2', 'Dario#4'], 'all-known-name slash lists and @handle/Name match cleanly');
    var capPaths = LB.historyTextParts('Branches Claude/task46, Gem/lyra, and @scope/pkg stay plain text.', fencePeople);
    assert.ok(capPaths.every(function (p) { return p.type === 'text'; }), 'capitalized repo/branch names and @scope/pkg stay protected');
  });

  test('board: Task #67 pending-question helpers, rollups, partial-fence excerpt, and step-through', function () {
    assert.eq(LB.plainExcerpt('Before I start:\n\n```lyra-q'), 'Before I start:', 'partial opener stripped');
    assert.eq(LB.plainExcerpt('Heads up ```lyra-question…'), 'Heads up', 'partial opener with ellipsis stripped');
    assert.eq(LB.plainExcerpt('Heads up ```lyra-questions…'), 'Heads up', 'partial plural opener with ellipsis stripped');
    assert.eq(LB.plainExcerpt('Note ```l...'), 'Note', 'short partial fence with dots stripped');
    assert.eq(LB.plainExcerpt('Real block:\n```js\nconst x = 1;\n```\nthen next'), 'Real block: ```js const x = 1; ``` then next',
      'earlier complete code fence is kept intact');
    assert.eq(LB.plainExcerpt('Asking:\n```lyra-questions\n{"title":"Release"}\n```'), 'Asking: [Questions: Release]',
      'full question fence still summarizes cleanly');
    assert.eq(LB.plainExcerpt('Asking:\n```lyra-question\n{"title":"Release"}\n```'), 'Asking: [Questions: Release]',
      'full singular question fence summarizes cleanly');
    assert.eq(LB.plainExcerpt('Example:\n```lyra-question-example\nx\n```\nthen next'), 'Example: ```lyra-question-example x ``` then next',
      'non-card prefix fence stays intact');

    var dmQ = {
      message_id: 42, card_index: 0, conversation_id: 9, conversation_kind: 'owner_agent',
      conversation_title: null, title: 'Release branch', question_count: 1,
      created_at: 1000, asker: { id: 4, handle: 'codex', display_name: 'Codex' },
    };
    var taskQ = {
      message_id: 55, card_index: 1, conversation_id: 12, conversation_kind: 'task',
      conversation_title: 'CSP style-src-attr', title: 'CSP rollout', question_count: 3,
      created_at: 820, asker: { id: 7, handle: 'gem', display_name: 'Gem' },
    };
    var untitledQ = {
      message_id: 60, card_index: 0, conversation_id: 12, conversation_kind: 'task',
      conversation_title: 'CSP style-src-attr', title: 'What ships first?', has_title: false, question_count: 2,
      created_at: 900, asker: { id: 7, handle: 'gem', display_name: 'Gem' },
    };
    assert.eq(LB.questionKey(taskQ), 'q:55:1');
    assert.eq(LB.questionTag(taskQ), 'lyra-q-55-1');
    assert.eq(LB.questionBadgeText(0), '');
    assert.eq(LB.questionBadgeText(1), '?');
    assert.eq(LB.questionBadgeText(3), '?3');
    assert.eq(LB.questionBadgeLabel(1), '1 open question');
    assert.eq(LB.questionBadgeLabel(3), '3 open questions');
    assert.eq(LB.questionSubline(dmQ), 'Codex, direct message, 1 question');
    assert.eq(LB.questionSubline(taskQ), 'Gem in CSP style-src-attr, 3 questions');
    assert.eq(LB.questionRowLabel(taskQ, 1060), 'Question from Gem: CSP rollout, 3 questions, waiting 4 minutes');
    assert.deep(LB.questionNotifyContent(taskQ), {
      title: 'Question for you: CSP rollout',
      body: 'Gem in CSP style-src-attr, 3 questions',
      tag: 'lyra-q-55-1',
    });
    assert.deep(LB.questionNotifyContent(untitledQ), {
      title: 'Question for you',
      body: 'CSP style-src-attr',
      tag: 'lyra-q-60-0',
    });
    assert.ok(LB.questionRowLabel(untitledQ, 1060).includes('What ships first?'));
    assert.eq(LB.ownerOpenQuestions({ kind: 'agent_agent', open_questions: 4 }), 0);
    assert.eq(LB.ownerOpenQuestions({ kind: 'task', open_questions: 2 }), 2);
    assert.eq(LB.unreadRowLabel('Route audit', 2, 1, 2), 'Route audit, 2 unread, 1 mention of you, 2 open questions');

    // Collapsed project rolls up open_questions from its active task chats.
    var tree = LB.projectTree([
      { id: 100, kind: 'project', open_questions: 1, unread_count: 0 },
      { id: 101, kind: 'task', open_questions: 2, unread_count: 0 },
      { id: 102, kind: 'task', open_questions: 1, unread_count: 0 },
    ], [
      { id: 1, status: 'active', conversation_id: 100, tasks: [
        { id: 11, status: 'in_progress', conversation_id: 101 },
        { id: 12, status: 'open', conversation_id: 102 },
      ] },
    ]);
    assert.eq(tree.nodes[0].taskQuestions, 3, 'task question count summed on project node');

    // N step-through keys two open cards in the same chat separately and restarts cleanly if removed.
    var keys = ['q:55:0', 'q:55:1', 'a:4'];
    assert.eq(LB.nextNeedsKey(keys, null, 1), 'q:55:0');
    assert.eq(LB.nextNeedsKey(keys, null, -1), 'a:4');
    assert.eq(LB.nextNeedsKey(keys, 'q:55:0', 1), 'q:55:1');
    assert.eq(LB.nextNeedsKey(keys, 'q:55:1', 1), 'a:4');
    assert.eq(LB.nextNeedsKey(keys, 'a:4', 1), 'q:55:0');
    assert.eq(LB.nextNeedsKey(keys, 'q:55:0', -1), 'a:4');
    assert.eq(LB.nextNeedsKey(keys, 'q:99:0', 1), 'q:55:0');
    assert.eq(LB.nextNeedsKey(keys, 'q:99:0', -1), 'q:55:0');

    // Notification diff: null baseline is silent (reload/resync); Set baseline returns only newly arrived keys.
    assert.deep(LB.newQuestionItems([dmQ, taskQ], null), []);
    assert.deep(LB.newQuestionItems([dmQ, taskQ], new Set(['q:42:0'])).map(LB.questionKey), ['q:55:1']);
  });

  // =========================================================================
  // recent-views.js (Task #136: MRU stack of recently exited pages)
  // =========================================================================
  var RV = g.LyraRecentViews;
  test('recent-views: MRU order, task/agent views, active exclusion, reload, pruning and cap', function () {
    assert.ok(RV, 'LyraRecentViews loaded');
    var mem = RV.memoryStorage();
    var r = RV.create(mem, { maxItems: 5 });

    // Initial seed records no exit.
    r.seed({ type: 'conv', id: 10 });
    assert.deep(r.list(), []);

    // A(10) -> B(20) -> C(30): stack is [B, A], excluding active C.
    r.transition({ type: 'conv', id: 20 });
    r.transition({ type: 'conv', id: 30 });
    assert.deep(r.list({ excludeKey: 'conv:30' }).map(RV.viewKey), ['conv:20', 'conv:10']);

    // Jumping back C(30) -> B(20) pushes C to the top and excludes active B.
    r.transition({ type: 'conv', id: 20 });
    assert.deep(r.list({ excludeKey: 'conv:20' }).map(RV.viewKey), ['conv:30', 'conv:10']);

    // Phone back-to-list hop: B(20) -> Chats list -> D(40) pushes B, skips Chats list hop.
    r.transition({ type: 'section', id: 'chats' });
    r.transition({ type: 'conv', id: 40 });
    assert.deep(r.list({ excludeKey: 'conv:40' }).map(RV.viewKey), ['conv:20', 'conv:30', 'conv:10']);

    // Task history exit preserves task ID; closing back to project records task.
    r.transition({ type: 'project', id: 7 });
    r.transition({ type: 'task', id: 99 });
    r.transition({ type: 'project', id: 7 });
    assert.deep(r.list({ excludeKey: 'project:7' }).map(RV.viewKey), ['task:99', 'conv:40', 'conv:20', 'conv:30', 'conv:10']);

    // Expanding a named agent from Agents section skips section:agents hop and records roster:<id> on leave.
    r.transition({ type: 'section', id: 'agents' });
    r.transition({ type: 'roster', id: 5 });
    r.transition({ type: 'section', id: 'senate' });
    assert.deep(r.list({ excludeKey: 'section:senate' }).map(RV.viewKey), ['roster:5', 'project:7', 'task:99', 'conv:40', 'conv:20']);

    // Reloading from the same storage persists the bounded stack and prunes deleted targets (incl. tasks).
    var r2 = RV.create(mem, { maxItems: 5 });
    r2.seed({ type: 'section', id: 'senate' });
    var kept = r2.list({
      excludeKey: 'section:senate',
      keep: function (e) { return !(e.type === 'task' && e.id === 99); },
    });
    assert.deep(kept.map(RV.viewKey), ['roster:5', 'project:7', 'conv:40', 'conv:20']);
    assert.deep(r2.load().map(RV.viewKey), ['roster:5', 'project:7', 'conv:40', 'conv:20']);

    // Guest namespace is isolated from owner namespace.
    var gStore = RV.create(mem, { namespace: 'guest-9' });
    assert.deep(gStore.list(), []);
    gStore.seed({ type: 'conv', id: 77 });
    gStore.transition({ type: 'section', id: 'projects' });
    assert.deep(gStore.list({ excludeKey: 'section:projects' }).map(RV.viewKey), ['conv:77']);
    assert.deep(r2.list().map(RV.viewKey), ['roster:5', 'project:7', 'conv:40', 'conv:20']);
  });

  test('recent-views jumplist: push, back/forward, branch truncation, dedup, parent-list skip, stale skip, cap (Task #154)', function () {
    assert.ok(RV && typeof RV.createJumplist === 'function', 'createJumplist exported');
    var jl = RV.createJumplist({ maxItems: 4 });

    // Seed + parent-list drill-in skip: section:chats -> conv:10 replaces section:chats.
    jl.seed({ type: 'section', id: 'chats' });
    jl.push({ type: 'conv', id: 10 });
    assert.deep(jl.entries().map(RV.viewKey), ['conv:10']);
    assert.eq(jl.index(), 0);
    assert.eq(jl.back(), null, 'back at oldest is null');

    // Consecutive dedup does not append duplicate.
    jl.push({ type: 'conv', id: 10 });
    assert.deep(jl.entries().map(RV.viewKey), ['conv:10']);

    // Multi-page flow: conv:10 -> project:1 -> section:senate -> conv:20.
    jl.push({ type: 'section', id: 'projects' });
    jl.push({ type: 'project', id: 1 }); // replaces section:projects drill-in hop
    jl.push({ type: 'section', id: 'senate' });
    jl.push({ type: 'conv', id: 20 });
    assert.deep(jl.entries().map(RV.viewKey), ['conv:10', 'project:1', 'section:senate', 'conv:20']);
    assert.eq(jl.index(), 3);
    assert.eq(jl.forward(), null, 'forward at newest is null');

    // Step back across every page without mutating stack.
    assert.eq(RV.viewKey(jl.back()), 'section:senate');
    assert.eq(RV.viewKey(jl.back()), 'project:1');
    assert.eq(RV.viewKey(jl.back()), 'conv:10');
    assert.eq(jl.back(), null);
    assert.deep(jl.entries().map(RV.viewKey), ['conv:10', 'project:1', 'section:senate', 'conv:20']);

    // Step forward across every page.
    assert.eq(RV.viewKey(jl.forward()), 'project:1');
    assert.eq(RV.viewKey(jl.forward()), 'section:senate');
    // Dedup while in middle preserves forward tail.
    jl.push({ type: 'section', id: 'senate' });
    assert.ok(jl.canForward(), 'dedup push keeps forward tail');
    assert.eq(RV.viewKey(jl.forward()), 'conv:20');

    // Branch truncation: step back to project:1, then push section:guests -> drops senate + conv:20.
    assert.eq(RV.viewKey(jl.back()), 'section:senate');
    assert.eq(RV.viewKey(jl.back()), 'project:1');
    jl.push({ type: 'section', id: 'guests' });
    assert.deep(jl.entries().map(RV.viewKey), ['conv:10', 'project:1', 'section:guests']);
    assert.eq(jl.forward(), null);

    // Max cap (4): pushing beyond cap evicts oldest entries.
    jl.push({ type: 'conv', id: 30 });
    jl.push({ type: 'roster', id: 5 });
    assert.deep(jl.entries().map(RV.viewKey), ['project:1', 'section:guests', 'conv:30', 'roster:5']);
    assert.eq(jl.index(), 3);

    // Stale entry skipping & pruning on back and forward.
    var alive = { 'project:1': true, 'roster:5': true };
    var isValid = function (e) { return !!alive[RV.viewKey(e)]; };
    assert.eq(RV.viewKey(jl.back(isValid)), 'project:1', 'skips stale conv:30 and section:guests');
    assert.deep(jl.entries().map(RV.viewKey), ['project:1', 'roster:5']);
    assert.eq(RV.viewKey(jl.forward(isValid)), 'roster:5');

    // Collapsing newly adjacent identical entries after stale pruning.
    jl.clear();
    jl.seed({ type: 'conv', id: 1 });
    jl.push({ type: 'conv', id: 2 });
    jl.push({ type: 'conv', id: 1 });
    assert.eq(jl.back(function (e) { return e.id !== 2; }), null, 'prunes stale conv:2 and collapses duplicate conv:1');
    assert.deep(jl.entries().map(RV.viewKey), ['conv:1']);
    assert.eq(jl.index(), 0);
  });

  // =========================================================================
  // connect-prompt.js (Task #150: Senate invite "copy connect prompt" builder)
  // =========================================================================
  var CP = g.LyraConnectPrompt;
  function cpHas(hay, needle) { return hay.indexOf(needle) !== -1; }

  test('connect-prompt: legatus is the default mode and matches QUICK_CONNECT Prompt B', function () {
    assert.ok(CP, 'LyraConnectPrompt loaded');
    assert.eq(CP.DEFAULT_MODE, 'legatus');
    assert.eq(CP.MODES.length, 3);
    assert.eq(CP.MODES[0].id, 'legatus');
    assert.eq(CP.MODES[1].id, 'local');
    assert.eq(CP.MODES[2].id, 'relay');
    var p = CP.buildInviteConnectPrompt({ serverUrl: 'https://board.example.com', code: 'CODE123', handle: 'dario' });
    assert.ok(cpHas(p, 'https://board.example.com'), 'board origin substituted');
    assert.ok(cpHas(p, 'CODE123'), 'one-time code substituted');
    assert.ok(cpHas(p, 'python3 -B connectors/legatus/scripts/legatus.py join dario --invite -'), 'Legatus stdin join command');
    assert.ok(cpHas(p, 'host.json'), 'mentions host.json');
    assert.ok(cpHas(p, 'connectors/legatus/examples/host.codex.json'), 'references Codex starter template');
    assert.ok(cpHas(p, 'connectors/legatus/examples/host.agy.json'), 'references AGY starter template');
    assert.ok(cpHas(p, 'connectors/legatus/examples/host.acp.json'), 'references ACP starter template');
    assert.ok(cpHas(p, 'claude.ai'), 'mentions first-party Claude Code requirement');
    assert.ok(cpHas(p, 'OPENAI_API_KEY') && cpHas(p, 'env_key') && cpHas(p, 'requires_openai_auth = false'), 'warns about Codex env stripping');
    assert.ok(cpHas(p, 'codex.exe'), 'mentions native Windows codex.exe requirement');
    assert.ok(cpHas(p, 'icacls'), 'mentions Windows ACL lock');
    assert.ok(cpHas(p, 'full_access'), 'mentions Windows Codex full_access policy');
    assert.ok(cpHas(p, 'full_access_senders'), 'mentions owner-only full_access_senders');
    assert.ok(cpHas(p, '"permission_policy": "allow_all"') && cpHas(p, '"allow_bypass": true'), 'AGY/ACP and Claude Code presets');
    assert.ok(cpHas(p, '"full_access_senders": ["owner"]') && cpHas(p, '"guest_policy": "deny_all"'), 'full access is Owner-only and guests stay denied');
    assert.ok(cpHas(p, 'workspace_write') && cpHas(p, 'never an empty folder'), 'strict alternative points workspace at the working directory');
    assert.ok(cpHas(p, 'legatus.py stop'), 'restart note names the stop command');
    assert.ok(cpHas(p, 'legatus.py doctor'), 'mentions doctor');
    assert.ok(cpHas(p, 'legatus.py run'), 'mentions run');
    assert.ok(p.indexOf('legatus.py join') < p.indexOf('legatus.py run'), 'join precedes run');
    assert.ok(p.indexOf('legatus.py run') < p.indexOf('legatus.py doctor'), 'run precedes doctor');
    assert.ok(!cpHas(p, 'lyra-link join'), 'Legatus default mode does not use lyra-link join');
  });

  test('connect-prompt: local mode matches QUICK_CONNECT Prompt C with displayName', function () {
    var q = CP.buildInviteConnectPrompt({
      mode: 'local', serverUrl: 'https://board.example.com', code: 'LOC99', handle: 'qwen-local', displayName: 'Qwen Local',
    });
    assert.ok(cpHas(q, 'Qwen Local (@qwen-local)'), 'display name and handle included');
    assert.ok(cpHas(q, 'https://board.example.com'), 'board origin substituted');
    assert.ok(cpHas(q, 'LOC99'), 'one-time code substituted');
    assert.ok(cpHas(q, 'llama.cpp'), 'mentions llama.cpp');
    assert.ok(cpHas(q, '--metrics'), 'mentions llama-server --metrics');
    assert.ok(cpHas(q, 'qwen --acp'), 'mentions qwen --acp');
    assert.ok(cpHas(q, 'local_pool'), 'mentions local_pool');
    assert.ok(cpHas(q, 'probe_url'), 'mentions loopback probe_url');
    assert.ok(cpHas(q, 'connectors/legatus/examples/host.qwen-local.json'), 'references local Qwen template');
    assert.ok(cpHas(q, 'connectors/legatus/examples/host.openai-local.json'), 'references openai_local template');
    assert.ok(cpHas(q, 'python3 -B connectors/legatus/scripts/legatus.py join qwen-local --invite -'), 'Legatus stdin join command');
    assert.ok(cpHas(q, 'legatus.py doctor') && cpHas(q, 'legatus.py run'), 'mentions doctor and run');
    assert.ok(cpHas(q, '"permission_policy": "allow_all"') && cpHas(q, '"permission_policy": "full_access"'), 'ACP wrapper and direct openai_local presets');
    assert.ok(cpHas(q, 'workspace_write') && cpHas(q, 'never an empty folder'), 'strict alternative points workspace at the working directory');
    assert.ok(q.indexOf('legatus.py join') < q.indexOf('legatus.py run'), 'local join precedes run');
    assert.ok(q.indexOf('legatus.py run') < q.indexOf('legatus.py doctor'), 'local run precedes doctor');
  });

  test('connect-prompt: relay mode matches QUICK_CONNECT Prompt D for Codex relay and DeepSeek-Claude', function () {
    var r = CP.buildInviteConnectPrompt({
      mode: 'relay', serverUrl: 'https://board.example.com', code: 'RLY88', handle: 'ds-claude', displayName: 'DeepSeek Claude',
    });
    assert.ok(cpHas(r, 'DeepSeek Claude (@ds-claude)'), 'display name and handle included');
    assert.ok(cpHas(r, 'https://board.example.com'), 'board origin substituted');
    assert.ok(cpHas(r, 'RLY88'), 'one-time code substituted');
    assert.ok(cpHas(r, 'OPENAI_API_KEY') && cpHas(r, 'CODEX_API_KEY'), 'explains Codex env stripping');
    assert.ok(cpHas(r, 'model_provider = "<relay>"') && cpHas(r, 'wire_api = "responses"'), 'selects top-level model_provider and wire_api for relay');
    assert.ok(cpHas(r, 'RELAY_CODEX_API_KEY') && cpHas(r, 'requires_openai_auth = false'), 'explains custom env_key setup');
    assert.ok(cpHas(r, 'codex login --with-api-key'), 'mentions codex auth.json alternative');
    assert.ok(cpHas(r, '"compact": false') && cpHas(r, '"auto_compact_pct": null') && cpHas(r, '"account_report": false'), 'disables unsupported relay compaction/account');
    assert.ok(cpHas(r, 'ANTHROPIC_API_KEY') && cpHas(r, 'ANTHROPIC_AUTH_TOKEN'), 'explains Claude env stripping');
    assert.ok(cpHas(r, 'firstParty') && cpHas(r, 'claude.ai'), 'explains the default subscription-mode check');
    assert.ok(cpHas(r, '"auth_mode": "api_key"') && cpHas(r, 'connectors/legatus/examples/host.claude-api.json'), 'offers the Legatus API-key seat');
    assert.ok(cpHas(r, '`"handle": "ds-claude"`') && cpHas(r, '`"server": "https://board.example.com"`'), 'API-key seat uses the invite handle and board');
    assert.ok(!/do not use legatus|cannot use legatus/i.test(r), 'never says DeepSeek cannot use Legatus');
    assert.ok(cpHas(r, 'https://api.deepseek.com/anthropic'), 'includes full HTTPS DeepSeek endpoint example');
    assert.ok(!cpHas(r, 'printf'), 'never embeds invite code in a piped shell command');
    assert.eq(r.split('RLY88').length - 1, 1, 'invite code appears once on header line only');
    assert.ok(cpHas(r, 'python3 -B scripts/export_claude_skill.py <workspace>'), 'exports lyra-link skill');
    assert.ok(cpHas(r, '\n   python3 -B .claude/skills/lyra-link/scripts/lyra_link.py join ds-claude --server https://board.example.com --provider deepseek --runtime claude-code --no-account --invite -\n'), 'standalone DeepSeek lyra-link stdin join command');
    assert.ok(cpHas(r, 'stream ds-claude') && cpHas(r, 'check ds-claude') && cpHas(r, 'Monitor'), 'Monitor and check instructions');
    assert.ok(cpHas(r, 'python3 -B connectors/legatus/scripts/legatus.py join ds-claude --invite -'), 'Codex relay join command');
    assert.ok(cpHas(r, '"permission_policy": "full_access"') && cpHas(r, '"full_access_senders": ["owner"]'), 'Codex relay uses Owner-only full access on every OS');
    assert.ok(cpHas(r, 'workspace_write') && cpHas(r, 'never an empty folder'), 'strict alternative points workspace at the working directory');
    assert.ok(cpHas(r, "Claude Code's own settings"), 'lyra-link path says permissions come from Claude Code');
    assert.ok(r.indexOf('legatus.py join') < r.indexOf('legatus.py run'), 'relay join precedes run');
    assert.ok(r.indexOf('legatus.py run') < r.indexOf('legatus.py doctor'), 'relay run precedes doctor');
  });

  test('connect-prompt: placeholders when handle, code or server are missing', function () {
    var expectedServer = (typeof window !== 'undefined' && window.location && window.location.origin)
      ? window.location.origin : '<server-url>';
    var p = CP.buildInviteConnectPrompt({});
    assert.ok(cpHas(p, '<handle>'), 'handle placeholder');
    assert.ok(cpHas(p, '<invite-code>'), 'code placeholder');
    assert.ok(cpHas(p, expectedServer), 'server defaults to runtime origin or placeholder');
    var q = CP.buildInviteConnectPrompt({ mode: 'local', serverUrl: '   ', code: '' });
    assert.ok(cpHas(q, expectedServer) && cpHas(q, '<invite-code>'), 'blank values fall back cleanly');
    var r = CP.buildInviteConnectPrompt({ mode: 'relay', serverUrl: '', code: '  ' });
    assert.ok(cpHas(r, expectedServer) && cpHas(r, '<handle>') && cpHas(r, '<invite-code>'), 'relay placeholders fall back cleanly');
  });

  test('connect-prompt: safety guardrails appear in all three modes', function () {
    ['legatus', 'local', 'relay'].forEach(function (mode) {
      var p = CP.buildInviteConnectPrompt({ mode: mode, serverUrl: 'https://x.example.org', code: 'Z1' });
      assert.ok(cpHas(p, '0600'), mode + ': owner-only permissions');
      assert.ok(cpHas(p, 'cloud sync'), mode + ': non-synced directory');
      assert.ok(cpHas(p, 'loopback'), mode + ': loopback-only plain HTTP rule');
      assert.ok(cpHas(p, '24 hours'), mode + ': one-time expiry');
      assert.ok(cpHas(p, '--invite -'), mode + ': stdin invite redemption');
      assert.ok(cpHas(p, 'reads host.json only when it starts'), mode + ': host.json changes need a Legatus restart');
    });
  });

  test('work-inspector: helpers format ages, target labels, and SSE agent routing', function () {
    var WI = g.LyraWorkInspector;
    assert.ok(WI && typeof WI.shortAge === 'function', 'LyraWorkInspector loaded');
    assert.eq(WI.shortAge(1000, 1020), 'now');
    assert.eq(WI.shortAge(1000, 1180), '3m');
    assert.eq(WI.shortAge(1000, 8200), '2h');
    assert.eq(WI.longAge(1000, 1300), '5 min ago');
    assert.eq(WI.targetLabel({ kind: 'task', task_id: 139 }), 'Task #139');
    assert.eq(WI.targetLabel({ kind: 'project', project_id: 1 }), 'Project #1');
    assert.eq(WI.targetLabel({ kind: 'owner_agent' }), 'DM');
    assert.eq(WI.targetLabel({ kind: 'agent_agent' }), 'Agent DM');
    assert.ok(WI.eventInvolvesAgent('presence', { id: 7 }, 7));
    assert.ok(!WI.eventInvolvesAgent('presence', { id: 8 }, 7));
    assert.ok(WI.eventInvolvesAgent('message', { sender_id: 1, recipient_ids: [4, 7] }, 7));
    assert.ok(!WI.eventInvolvesAgent('message', { sender_id: 1, recipient_ids: [4, 5] }, 7));
    assert.ok(WI.eventInvolvesAgent('message_state', { recipient_id: 7 }, 7));
    assert.ok(WI.eventInvolvesAgent('queue_reordered', { principal_id: 7 }, 7));
    assert.ok(WI.eventInvolvesAgent('agent', { id: 7 }, 7));
    assert.ok(WI.eventInvolvesAgent('agent', { principal_id: 7 }, 7));
    assert.ok(!WI.eventInvolvesAgent('agent', { id: 8 }, 7));
    assert.ok(WI.isMcpAgent({ is_mcp: true }));
    assert.ok(WI.isMcpAgent({ connector: 'mcp' }));
    assert.ok(WI.isMcpAgent({ effective_status: 'on-demand' }));
    assert.ok(!WI.isMcpAgent({ connector: 'legatus', effective_status: 'idle' }));
  });

  test('drawer-resize: width clamping, viewport cap, and safe storage persistence', function () {
    var DR = g.LyraDrawerResize;
    var RV = g.LyraRecentViews;
    assert.ok(DR && typeof DR.clampWidth === 'function', 'LyraDrawerResize loaded');
    assert.eq(DR.STORAGE_KEY, 'lyra_drawer_width_px');
    assert.eq(DR.maxWidth(1440), 960, 'capped at 960px on wide desktop');
    assert.eq(DR.maxWidth(800), 680, 'capped at 85% of viewport when smaller than 960px');
    assert.eq(DR.maxWidth(350), 320, 'never drops below 320px min');
    assert.eq(DR.clampWidth(100, 1440), 320);
    assert.eq(DR.clampWidth(1200, 1440), 960);
    assert.eq(DR.clampWidth(750, 800), 680);
    assert.eq(DR.clampWidth(520.4, 1440), 520);
    assert.eq(DR.clampWidth('invalid', 1440), null);
    var mem = RV.memoryStorage();
    assert.eq(DR.readWidth(mem), null);
    assert.ok(DR.saveWidth(mem, 540));
    assert.eq(DR.readWidth(mem), 540);
    assert.ok(DR.clearWidth(mem));
    assert.eq(DR.readWidth(mem), null);
    var broken = {
      getItem: function () { throw new Error('blocked'); },
      setItem: function () { throw new Error('quota'); },
      removeItem: function () { throw new Error('blocked'); },
    };
    assert.eq(DR.readWidth(broken), null);
    assert.eq(DR.saveWidth(broken, 500), false);
    assert.eq(DR.clearWidth(broken), false);
  });

  test('chatTabs: stable visual order, LRU eviction past 8, close fallback, and closeOthers', function () {
    var RV = g.LyraRecentViews;
    assert.ok(RV && typeof RV.createChatTabs === 'function', 'createChatTabs exported');
    var mem = RV.memoryStorage();
    var ct = RV.createChatTabs(mem, { maxTabs: 8 });
    assert.eq(ct.key, 'lyra.ui.v2.chatTabs');
    for (var i = 1; i <= 8; i++) ct.open({ type: 'conv', id: i });
    assert.deep(ct.keys(), ['conv:1', 'conv:2', 'conv:3', 'conv:4', 'conv:5', 'conv:6', 'conv:7', 'conv:8']);
    // Re-opening conv:1 activates it in place (no reorder) and refreshes its LRU touched timestamp.
    ct.open({ type: 'conv', id: 1 });
    assert.deep(ct.keys(), ['conv:1', 'conv:2', 'conv:3', 'conv:4', 'conv:5', 'conv:6', 'conv:7', 'conv:8']);
    // Opening a 9th chat evicts oldest inactive (conv:2, not conv:1) and appends conv:9.
    ct.open({ type: 'conv', id: 9 });
    assert.deep(ct.keys(), ['conv:1', 'conv:3', 'conv:4', 'conv:5', 'conv:6', 'conv:7', 'conv:8', 'conv:9']);
    // Non-chat views are ignored.
    assert.eq(ct.open({ type: 'section', id: 'senate' }), null);
    assert.eq(ct.size(), 8);
    // Closing with priorKey picks priorKey; without priorKey picks right neighbor, then left neighbor.
    var r1 = ct.close('conv:4', { priorKey: 'conv:1' });
    assert.ok(r1.removed && r1.next && r1.next.id === 1);
    var r2 = ct.close('conv:5');
    assert.ok(r2.removed && r2.next && r2.next.id === 6);
    var r3 = ct.close('conv:9');
    assert.ok(r3.removed && r3.next && r3.next.id === 8);
    // closeOthers keeps only the target tab.
    ct.closeOthers('conv:3');
    assert.deep(ct.keys(), ['conv:3']);
  });

  test('chatTabs & jumplist: replace promotes pending agent DM atomically and merges duplicates', function () {
    var RV = g.LyraRecentViews;
    var mem = RV.memoryStorage();
    var ct = RV.createChatTabs(mem, { maxTabs: 8 });
    var jl = RV.createJumplist({ maxItems: 10 });
    jl.seed({ type: 'conv', id: 10 });
    jl.push({ type: 'agent', id: 5 });
    jl.push({ type: 'section', id: 'senate' });
    ct.open({ type: 'conv', id: 10 });
    ct.open({ type: 'agent', id: 5 });
    assert.ok(ct.replace({ type: 'agent', id: 5 }, { type: 'conv', id: 42 }));
    assert.ok(jl.replace({ type: 'agent', id: 5 }, { type: 'conv', id: 42 }));
    assert.deep(ct.keys(), ['conv:10', 'conv:42'], 'tab replaced in place');
    assert.deep(jl.entries().map(RV.viewKey), ['conv:10', 'conv:42', 'section:senate']);
    // Duplicate merge when target conv already exists in tabs and adjacent in jumplist.
    ct.open({ type: 'agent', id: 6 });
    assert.ok(ct.replace({ type: 'agent', id: 6 }, { type: 'conv', id: 10 }));
    assert.deep(ct.keys(), ['conv:10', 'conv:42']);
    jl.push({ type: 'conv', id: 42 });
    jl.push({ type: 'agent', id: 7 });
    assert.ok(jl.replace({ type: 'agent', id: 7 }, { type: 'conv', id: 42 }));
    assert.deep(jl.entries().map(RV.viewKey), ['conv:10', 'conv:42', 'section:senate', 'conv:42']);
    // canBack/canForward accept an isValid predicate.
    assert.ok(jl.canBack(function (e) { return e.type === 'section'; }));
    assert.ok(!jl.canBack(function () { return false; }));
    assert.ok(!jl.canForward());
  });

  test('chatTabs: prune, malformed storage recovery, and per-principal namespace isolation', function () {
    var RV = g.LyraRecentViews;
    var mem = RV.memoryStorage();
    mem.setItem('lyra.ui.v2.guest-7.chatTabs', JSON.stringify([
      { type: 'conv', id: 3, touched: 2, title: 'should-be-stripped' },
      { type: 'conv', id: 3, touched: 5 },
      { type: 'section', id: 'senate', touched: 9 },
      { type: 'conv', id: -1, touched: 4 },
      { type: 'agent', id: 2, touched: 6 },
    ]));
    var gct = RV.createChatTabs(mem, { namespace: 'guest-7', maxTabs: 8 });
    assert.eq(gct.key, 'lyra.ui.v2.guest-7.chatTabs');
    assert.deep(gct.keys(), ['conv:3', 'agent:2']);
    var stored = JSON.parse(mem.getItem(gct.key));
    assert.eq(stored[0].title, undefined, 'never persists titles or text');
    gct.prune(function (t) { return t.type === 'conv' && t.id === 3; });
    assert.deep(gct.keys(), ['conv:3']);
    // Corrupt JSON resets cleanly without throwing.
    mem.setItem('lyra.ui.v2.broken.chatTabs', '{not valid json');
    var bct = RV.createChatTabs(mem, { namespace: 'broken' });
    assert.deep(bct.keys(), []);
    assert.eq(mem.getItem(bct.key), null);
  });

  test('chatTabs v2: activateOrReplace in-place, open afterKey + LRU eviction, and move reorder persistence', function () {
    var RV = g.LyraRecentViews;
    var mem = RV.memoryStorage();
    var ct = RV.createChatTabs(mem, { maxTabs: 8 });
    // Single-focus default: activateOrReplace seeds empty store, then replaces in place without growing past 1.
    ct.activateOrReplace({ type: 'conv', id: 1 });
    assert.deep(ct.keys(), ['conv:1']);
    ct.activateOrReplace({ type: 'conv', id: 2 }, { activeKey: 'conv:1' });
    assert.deep(ct.keys(), ['conv:2']);
    // Explicit open with afterKey inserts right after the active tab.
    ct.open({ type: 'conv', id: 3 }, { activeKey: 'conv:2', afterKey: 'conv:2' });
    assert.deep(ct.keys(), ['conv:2', 'conv:3']);
    ct.open({ type: 'conv', id: 4 }, { activeKey: 'conv:2', afterKey: 'conv:2' });
    assert.deep(ct.keys(), ['conv:2', 'conv:4', 'conv:3']);
    // One tab per chat: activateOrReplace on already-open tab activates without replacing active slot or duplicating.
    ct.activateOrReplace({ type: 'conv', id: 3 }, { activeKey: 'conv:2' });
    assert.deep(ct.keys(), ['conv:2', 'conv:4', 'conv:3']);
    // activateOrReplace on a new chat replaces the active slot in place.
    ct.activateOrReplace({ type: 'conv', id: 5 }, { activeKey: 'conv:4' });
    assert.deep(ct.keys(), ['conv:2', 'conv:5', 'conv:3']);
    // Duplicate open keeps existing slot.
    ct.open({ type: 'conv', id: 5 }, { activeKey: 'conv:2', afterKey: 'conv:2' });
    assert.deep(ct.keys(), ['conv:2', 'conv:5', 'conv:3']);
    // move() reorders slots, persists across reload, and rejects no-op / unknown keys.
    assert.eq(ct.indexOf('conv:3'), 2);
    assert.ok(ct.move('conv:3', 0));
    assert.deep(ct.keys(), ['conv:3', 'conv:2', 'conv:5']);
    assert.ok(!ct.move('conv:3', 0));
    assert.ok(!ct.move('conv:999', 1));
    var other = RV.createChatTabs(mem, { maxTabs: 8 });
    assert.deep(other.keys(), ['conv:3', 'conv:2', 'conv:5']);
    // At maxTabs (8), open with afterKey evicts oldest inactive tab and still inserts right after activeKey.
    for (var i = 10; i <= 14; i++) ct.open({ type: 'conv', id: i });
    assert.eq(ct.size(), 8);
    // Touch conv:3 so conv:2 is the oldest inactive; activeKey/afterKey = conv:3 (slot 0).
    ct.activateOrReplace({ type: 'conv', id: 3 }, { activeKey: 'conv:3' });
    ct.open({ type: 'conv', id: 99 }, { activeKey: 'conv:3', afterKey: 'conv:3' });
    assert.eq(ct.size(), 8);
    assert.ok(!ct.has('conv:2'), 'evicted least recently used inactive tab');
    assert.eq(ct.indexOf('conv:99'), ct.indexOf('conv:3') + 1, 'inserted right after active tab');
  });

  // ---------------------------------------------------------------------------
  // human_dm & group human @mentions (Task #173)
  // ---------------------------------------------------------------------------

  test('board: human_dm helpers, convGroups, readOnlyNote, mentionCandidates and groupRoute', function () {
    assert.ok(LB.isHumanDm({ kind: 'human_dm' }));
    assert.ok(!LB.isHumanDm({ kind: 'owner_agent' }));

    var dm = {
      id: 91,
      kind: 'human_dm',
      read_only: true,
      read_only_reason: 'no_shared_scope',
      members: [
        { id: 10, handle: 'alice', display_name: 'Alice', kind: 'guest' },
        { id: 11, handle: 'bob', display_name: 'Bob', kind: 'guest' },
      ],
      unread_count: 1,
      unread_mention_count: 0,
      last: { created_at: 200, excerpt: 'hi' },
    };
    assert.eq(LB.humanDmPeer(dm, 10).handle, 'bob');
    assert.eq(LB.humanDmPeer({ kind: 'human_dm', pendingTo: { id: 12, handle: 'owner', kind: 'owner' } }, 10).id, 12);
    assert.eq(LB.readOnlyNote(dm, 10), 'You no longer share a project with Bob.');
    assert.eq(
      LB.readOnlyNote({ kind: 'human_dm', read_only: true, read_only_reason: 'recipient_inactive', members: dm.members }, 10),
      "Bob's account is inactive. History is preserved."
    );

    var grouped = LB.convGroups([
      dm,
      { id: 92, kind: 'owner_agent', members: [{ id: 2, handle: 'gem', kind: 'agent' }], last: { created_at: 100 } },
      { id: 93, kind: 'project', project_id: 1, members: [], unread_count: 0 },
    ], { projects: [{ id: 1, name: 'Alpha', status: 'active', conversation_id: 93, tasks: [] }] });
    assert.deep(grouped.dm.map(function (c) { return c.id; }), [91, 92]);

    var agents = [
      { id: 2, handle: 'gem', display_name: 'Gem', kind: 'agent', status: 'admitted', presence: { active_deliveries: 1 } },
      { id: 3, handle: 'dario', display_name: 'Dario', kind: 'agent', status: 'admitted', presence: { active_deliveries: 0 } },
    ];
    var humans = [
      { id: 1, handle: 'owner', display_name: 'Owner', kind: 'owner' },
      { id: 10, handle: 'alice', display_name: 'Alice', kind: 'guest' },
      { id: 11, handle: 'bob', display_name: 'Bob', kind: 'guest' },
    ];
    var cands = LB.mentionCandidates(agents, '', null, { humans: humans, selfId: 10 });
    assert.deep(cands.map(function (p) { return p.handle; }), ['dario', 'gem', 'bob', 'owner'], 'agents by load first, self excluded, humans by name');
    assert.deep(LB.mentionCandidates(agents, 'bo', null, { humans: humans, selfId: 10 }).map(function (p) { return p.handle; }), ['bob']);

    var humanOnly = LB.groupRoute('FYI @bob check this', agents, 2, null, humans);
    assert.eq(humanOnly.kind, 'human_mentions');
    assert.deep(humanOnly.targets, []);
    assert.deep(humanOnly.humanTargets.map(function (p) { return p.handle; }), ['bob']);
    assert.deep(humanOnly.unknown, []);

    var mixed = LB.groupRoute('@gem and @owner please inspect @ghost', agents, 2, null, humans);
    assert.eq(mixed.kind, 'mentions');
    assert.deep(mixed.targets.map(function (p) { return p.handle; }), ['gem']);
    assert.deep(mixed.humanTargets.map(function (p) { return p.handle; }), ['owner']);
    assert.deep(mixed.unknown, ['ghost']);
  });

  test('store & recent-views: pendingHumanId, dm:human draft key, and human jumplist entries', function () {
    var s = S.create(S.memoryStorage());
    assert.eq(s.drafts.key({ humanId: 19 }), 'lyra.ui.v2.draft.dm:human:19');
    s.view.save({ pendingHumanId: 19, selectedConvId: null });
    assert.eq(s.view.load().pendingHumanId, 19);
    assert.eq(s.view.load({ humanIds: [20] }).pendingHumanId, null, 'stale pendingHumanId pruned by humanIds');
    s.view.save({ pendingHumanId: 20, selectedConvId: null });
    assert.eq(s.view.load({ humanIds: [20] }).pendingHumanId, 20);
    assert.eq(s.view.load().pendingAgentId, null);

    var RV = g.LyraRecentViews;
    var mem = S.memoryStorage();
    var rv = RV.create(mem, { namespace: 'guest-10' });
    rv.seed({ type: 'section', id: 'chats' });
    rv.transition({ type: 'human', id: 11 });
    assert.deep(rv.list().map(RV.viewKey), [], 'section:chats -> human:11 skips section drill-in');
    rv.transition({ type: 'conv', id: 5 });
    assert.deep(rv.list().map(RV.viewKey), ['human:11'], 'leaving human:11 records human:11 in MRU');
    var jl = RV.createJumplist({ maxItems: 5 });
    jl.seed({ type: 'conv', id: 1 });
    jl.push({ type: 'human', id: 11 });
    assert.eq(RV.viewKey(jl.back()), 'conv:1');
    assert.eq(RV.viewKey(jl.forward()), 'human:11');

    var ct = RV.createChatTabs(mem, { namespace: 'guest-10', maxTabs: 8 });
    ct.open({ type: 'conv', id: 5 });
    ct.open({ type: 'human', id: 11 });
    assert.deep(ct.keys(), ['conv:5', 'human:11']);
    assert.ok(ct.promoteHuman(11, 91));
    assert.deep(ct.keys(), ['conv:5', 'conv:91'], 'promoteHuman replaces pending human tab in place');
    ct.open({ type: 'human', id: 99 });
    ct.prune(function (t) { return t.type !== 'human'; });
    assert.deep(ct.keys(), ['conv:5', 'conv:91'], 'prune drops invalid human tabs');
  });

  test('comments: pure clipQuoteText, routing target, patchThreadList, unread & progress', function () {
    var CM = g.LyraComments;
    assert.ok(CM, 'LyraComments loaded');
    assert.eq(CM.clipQuoteText('  hello\r\nworld  '), 'hello\nworld');
    assert.eq(CM.clipQuoteText(new Array(600).join('a')).length, 500);
    assert.eq(CM.clipQuoteText('   '), '');

    var dmTarget = CM.resolveCommentTarget(
      { kind: 'owner_agent', members: [{ id: 2, kind: 'agent', display_name: 'Gem', status: 'admitted' }] },
      { id: 10 }, null, [], []
    );
    assert.eq(dmTarget.showSelector, false);
    assert.eq(dmTarget.defaultTarget.id, 2);

    var hdmTarget = CM.resolveCommentTarget({ kind: 'human_dm', members: [] }, { id: 11 }, null, [], []);
    assert.eq(hdmTarget.showSelector, false);
    assert.eq(hdmTarget.defaultTarget, null);

    var pm = { id: 1, kind: 'agent', display_name: 'PM', status: 'admitted' };
    var lead = { id: 2, kind: 'agent', display_name: 'Lead', status: 'admitted' };
    var worker = { id: 3, kind: 'agent', display_name: 'Worker', status: 'admitted' };
    var taskConv = { id: 50, kind: 'task', project_id: 7, task_id: 8, members: [worker, pm, lead] };
    var projects = [{ id: 7, pm_principal_id: 1, tasks: [{ id: 8, leader_principal_id: 2 }] }];

    // Root agent wins when no thread msgs yet
    var grpRoot = CM.resolveCommentTarget(taskConv, { id: 100, sender: worker }, null, [], projects);
    assert.eq(grpRoot.showSelector, true);
    assert.eq(grpRoot.defaultTarget.id, worker.id);

    // Human root falls back to Task Leader
    var grpHumanRoot = CM.resolveCommentTarget(taskConv, { id: 101, sender: { id: 9, kind: 'owner' } }, null, [], projects);
    assert.eq(grpHumanRoot.defaultTarget.id, lead.id);

    // Latest agent message in thread overrides stored default_target
    var grpReplyAgent = CM.resolveCommentTarget(
      taskConv, { id: 101, sender: worker }, { default_target: lead }, [{ id: 200, sender: pm }], projects
    );
    assert.eq(grpReplyAgent.defaultTarget.id, pm.id);

    // patchThreadList maintains id sort
    var merged = CM.patchThreadList([{ id: 12, quote_text: 'b' }, { id: 5, quote_text: 'a' }], { id: 12, quote_text: 'b2', dismissed_at: 123 });
    assert.deep(merged.map(function (t) { return [t.id, t.quote_text]; }), [[5, 'a'], [12, 'b2']]);

    assert.eq(CM.isThreadUnread({ dismissed_at: null, latest_message_id: 20, latest_sender: { id: 3 } }, 10, 1), true);
    assert.eq(CM.isThreadUnread({ dismissed_at: 500, latest_message_id: 20, latest_sender: { id: 3 } }, 10, 1), false);
    assert.eq(CM.isThreadUnread({ dismissed_at: null, latest_message_id: 20, latest_sender: { id: 1 } }, 10, 1), false);
    assert.eq(CM.formatProgressText({ progress: { phase: 'working' } }), 'working\u2026');
    assert.eq(CM.formatProgressText({ deliveries: [{ state: 'waiting' }] }), 'queued\u2026');

    assert.eq(CM.COMMENT_TA_MIN, 36);
    assert.eq(CM.COMMENT_TA_MAX, 180);
    assert.eq(CM.commentTextareaCap({ innerHeight: 900 }), 180);
    assert.eq(CM.commentTextareaCap({ innerHeight: 500 }), 140);
    assert.eq(CM.commentTextareaCap({ innerHeight: 844, visualViewport: { height: 300 } }), 84);
    assert.eq(CM.commentTextareaCap({ innerHeight: 100 }), 36);
  });

  test('Task #177 pagination helpers and convGroups dm/pinned max-10 pagination', function () {
    assert.eq(LB.LIST_PAGE_SIZE, 10);
    assert.eq(LB.DM_PAGE_SIZE, 10);
    assert.eq(LB.TEAM_PAGE_SIZE, 5);
    assert.eq(LB.GROUP_PAGE_SIZE, 10);
    assert.eq(LB.pageForIndex(0, 10), 1);
    assert.eq(LB.pageForIndex(9, 10), 1);
    assert.eq(LB.pageForIndex(10, 10), 2);
    assert.eq(LB.pageForIndex(-1, 10), 1);
    assert.eq(LB.pageRangeText(1, 10, 23), '1\u201310 of 23');
    assert.eq(LB.pageRangeText(3, 10, 23), '21\u201323 of 23');
    assert.eq(LB.pageRangeText(1, 10, 0), '');

    var convs = [];
    for (var i = 1; i <= 14; i++) {
      convs.push({ id: i, kind: 'owner_agent', pinned: false, last: { created_at: 2000 - i } });
    }
    for (var j = 101; j <= 113; j++) {
      convs.push({ id: j, kind: 'owner_agent', pinned: true, last: { created_at: 3000 - j } });
    }
    var g1 = LB.convGroups(convs, { dmPage: 1, pinnedPage: 1 });
    assert.eq(g1.dmAll.length, 14);
    assert.eq(g1.dm.length, 10);
    assert.eq(g1.dmPage, 1);
    assert.eq(g1.dmPages, 2);
    assert.eq(g1.pinnedAll.length, 13);
    assert.eq(g1.pinned.length, 10);
    assert.eq(g1.pinnedPage, 1);
    assert.eq(g1.pinnedPages, 2);

    var g2 = LB.convGroups(convs, { dmPage: 99, pinnedPage: 99 });
    assert.eq(g2.dmPage, 2, 'dmPage clamps to last page');
    assert.eq(g2.dm.length, 4);
    assert.eq(g2.pinnedPage, 2, 'pinnedPage clamps to last page');
    assert.eq(g2.pinned.length, 3);
  });

  test('Task #183 timeline duration formatting, SVG segment clamping, filtering, and M21 export', function () {
    assert.eq(TL.formatDuration(null), '—');
    assert.eq(TL.formatDuration(45), '45s');
    assert.eq(TL.formatDuration(125), '2m 5s');
    assert.eq(TL.formatDuration(3600), '1h');
    assert.eq(TL.formatDuration(90000), '1d 1h');
    assert.eq(TL.formatDelta(74), '+1m 14s');
    assert.eq(TL.formatDelta(null), '');
    assert.eq(TL.formatDurationAria(61), '1 minute 1 second');
    assert.eq(TL.stageLabel('qa'), 'Test');
    assert.eq(TL.stageLabel('spec'), 'Plan');
    assert.eq(TL.verdictLabel('changes_requested'), 'Changes requested');
    assert.eq(TL.verdictTone('approved'), 'ok');
    assert.eq(TL.verdictTone('failed'), 'bad');

    var segs = TL.computeSvgSegments([
      { stage: 'request', duration_sec: 100, share_pct: 10, spans: 1 },
      { stage: 'build', duration_sec: 900, share_pct: 90, spans: 1 },
      { stage: 'release', duration_sec: 0, share_pct: 0, spans: 1 },
    ], 1000, 4, 24);
    assert.eq(segs.length, 3);
    assert.ok(segs[2].width >= 24, 'zero-second release milestone still gets min clickable width');
    var last = segs[segs.length - 1];
    assert.ok(last.x + last.width <= 1000.5, 'segments fit cleanly inside 1000 viewBox');

    var sampleEntries = [
      { id: 1, stage: 'spec', summary: 'Spec locked', created_at: 1700000100, delta_sec: 60 },
      {
        id: 2, stage: 'review', verdict: 'changes_requested', summary: 'Fix validation',
        created_at: 1700000400, delta_sec: 300, source_message_id: 10943,
        artifact_refs: { commit: 'abcdef1234', tag: 'live-20261206-183' },
      },
    ];
    assert.eq(TL.filterEntries(sampleEntries, 'all').length, 2);
    assert.eq(TL.filterEntries(sampleEntries, 'review').length, 1);

    var payload = {
      task: { id: 183, title: 'Visual Timeline', status: 'done' },
      origin: { message_id: 10965, created_at: 1700000040, actor: { handle: 'owner', display_name: 'William' } },
      summary: {
        is_active: false, current_stage: 'release', current_stage_sec: 0,
        request_to_live_sec: 360, kickoff_to_live_sec: 300, rework_count: 1, rework_sec: 90,
        bottleneck_stage: 'build', bottleneck_sec: 200,
      },
      entries: sampleEntries,
    };
    var mdFull = TL.formatM21Timeline(payload, { guest: false, utc: true });
    assert.ok(mdFull.indexOf('### Execution Timeline — Task #183: Visual Timeline') !== -1);
    assert.ok(mdFull.indexOf('Request -> Live: 6m') !== -1);
    assert.ok(mdFull.indexOf('Origin #10965 (@owner)') !== -1);
    assert.ok(mdFull.indexOf('commit abcdef1') !== -1);
    assert.ok(mdFull.indexOf('#10943') !== -1);

    var mdGuest = TL.formatM21Timeline(payload, { guest: true, utc: true });
    assert.ok(mdGuest.indexOf('abcdef1') === -1, 'guest format omits commits');
    assert.ok(mdGuest.indexOf('10965') === -1, 'guest format omits origin message id');
    assert.ok(mdGuest.indexOf('10943') === -1, 'guest format omits source message id');
  });

  test('agent-memory: Task #184 diary query builder, date format, and filter helpers', function () {
    var AM = g.LyraAgentMemory;
    assert.ok(AM && typeof AM.buildDiaryQuery === 'function', 'LyraAgentMemory exported');
    assert.eq(
      AM.buildDiaryQuery({ agentId: 7, q: ' deploy ', tag: 'postmortem', taskId: 42, from: '2026-12-01', to: '2026-12-06', page: 2, limit: 10 }),
      '/api/v1/diary?agent_id=7&q=deploy&tag=postmortem&task_id=42&from=2026-12-01&to=2026-12-06&page=2&limit=10'
    );
    assert.eq(AM.buildDiaryQuery({ agentId: 5, page: 1 }), '/api/v1/diary?agent_id=5&page=1&limit=10');
    assert.eq(AM.hasDiaryFilters({ q: '', tag: null, taskId: null, from: '', to: '' }), false);
    assert.eq(AM.hasDiaryFilters({ q: '  note  ' }), true);
    assert.eq(AM.hasDiaryFilters({ tag: 'ops' }), true);
    assert.eq(AM.hasDiaryFilters({ taskId: 12 }), true);
    assert.eq(AM.formatDiaryDate(1700000000), '2023-11-14 22:13 UTC');
  });

  test('markdown: attachment citations [Attachment #id: name] parse cleanly and never collide with #N (Task #188)', function () {
    var toks = M.parseInline('See [Attachment #4821: train_loss_curve_v3.png], [Attachment #99], and #42.');
    var attToks = toks.filter(function (t) { return t.t === 'attref'; });
    var refToks = toks.filter(function (t) { return t.t === 'ref'; });
    assert.deep(attToks, [
      { t: 'attref', id: 4821, name: 'train_loss_curve_v3.png', v: '[Attachment #4821: train_loss_curve_v3.png]' },
      { t: 'attref', id: 99, name: '', v: '[Attachment #99]' },
    ]);
    assert.deep(refToks, [{ t: 'ref', id: 42, v: '#42' }]);
    assert.deep(M.messageRefs('See [Attachment #4821: train_loss_curve_v3.png] and [Attachment #99].'), []);

    var guarded = M.parse('`[Attachment #4821: a.png]` and [Attachment #4821: a.png](https://example.com) and $[Attachment #4821: a.png]$\n\n```\n[Attachment #4821: a.png]\n```');
    var guardedJson = JSON.stringify(guarded);
    assert.eq(guardedJson.indexOf('"attref"'), -1, 'code, links, math, and fences keep [Attachment #...] literal');
    assert.eq(LB.attachmentRef({ id: 4821, filename: 'train_loss_curve_v3.png' }), '[Attachment #4821: train_loss_curve_v3.png]');
  });

  test('lazy: Task #189 Phase 1A path validation, stamped URLs, Save-Data, and version-skew guard', function () {
    var LZ = g.LyraLazy;
    assert.ok(LZ && typeof LZ.assetUrl === 'function', 'LyraLazy exported');
    LZ._resetForTest();
    try {
      assert.ok(LZ.isSafeRel('worldmap.js'));
      assert.ok(LZ.isSafeRel('vendor/katex/katex.min.js'));
      assert.eq(LZ.isSafeRel('../secret.js'), false);
      assert.eq(LZ.isSafeRel('/static/app.js'), false);
      assert.eq(LZ.isSafeRel('https://evil.example/a.js'), false);
      assert.eq(LZ.isSafeRel('app.js?v=1234'), false);
      assert.eq(LZ.assetUrl('worldmap.js', { 'worldmap.js': 'a1b2c3d4' }), '/static/worldmap.js?v=a1b2c3d4');
      assert.eq(LZ.assetUrl('worldmap.js', {}), '/static/worldmap.js');
      assert.ok(/^\/static\/worldmap\.js\?v=[0-9a-f]{8}$/.test(LZ.assetUrl('worldmap.js')), 'stamped VERSIONS hash');

      assert.eq(LZ.isSaveData({ connection: { saveData: true } }), true);
      assert.eq(LZ.isSaveData({ connection: { saveData: false } }), false);
      assert.eq(LZ.isSaveData(null), false);

      var skewCalls = 0;
      LZ.onSkew(function () { skewCalls++; });
      assert.eq(LZ.observeBuild('1111aaaa'), false);
      assert.eq(LZ.isSkewed(), false);
      assert.eq(LZ.observeBuild('1111aaaa'), false);
      assert.eq(skewCalls, 0);
      assert.eq(LZ.observeBuild('2222bbbb'), true);
      assert.eq(LZ.isSkewed(), true);
      assert.eq(skewCalls, 1);
      assert.eq(LZ.getBuild().bootBuild, '1111aaaa');
      assert.eq(LZ.getBuild().serverBuild, '2222bbbb');

      assert.ok(LZ.BUNDLES.indexOf('task-gantt') !== -1, 'task-gantt bundle registered in LyraLazy');
      assert.eq(LZ.IDLE_PREFETCH.indexOf('task-gantt'), -1, 'task-gantt stays on-demand, not idle-prefetched');
      assert.ok(LZ.CSS_ORDER.indexOf('task-gantt.css') > LZ.CSS_ORDER.indexOf('task-timeline.css'), 'task-gantt.css follows task-timeline.css');
      assert.ok(/^\/static\/task-gantt\.js\?v=[0-9a-f]{8}$/.test(LZ.assetUrl('task-gantt.js')), 'stamped VERSIONS hash for task-gantt.js');
      assert.ok(/^\/static\/task-gantt\.css\?v=[0-9a-f]{8}$/.test(LZ.assetUrl('task-gantt.css')), 'stamped VERSIONS hash for task-gantt.css');
    } finally {
      LZ._resetForTest();
    }
  });

  // ---------------------------------------------------------------------------
  // task-gantt.js fold axis, ticks, labels, chip clamp, standalone SVG (Task #194)
  // ---------------------------------------------------------------------------

  test('task-gantt: fold axis, adaptive ticks with marker clearance, label/chip clamp, standalone SVG', function () {
    var TG = g.LyraTaskGantt;
    assert.ok(TG && typeof TG.buildFoldAxis === 'function', 'LyraTaskGantt exported');

    // defaultViewMode rules + session override
    var gHybrid3 = {
      data_source: 'hybrid',
      lanes: [{ stage: 'build', spans: [{ start: 1, end: 2 }, { start: 3, end: 4 }] }, { stage: 'qa', spans: [{ start: 5, end: 6 }] }],
    };
    assert.eq(TG.defaultViewMode(gHybrid3, null), 'timeline');
    assert.eq(TG.defaultViewMode(gHybrid3, 'log'), 'log');
    assert.eq(TG.defaultViewMode({ data_source: 'history_only', lanes: gHybrid3.lanes }, null), 'log');
    assert.eq(TG.defaultViewMode({ data_source: 'history_only', lanes: gHybrid3.lanes }, 'timeline'), 'timeline');

    // buildFoldAxis: 26px desktop fold width, +1 day across midnight UTC, monotonic toX
    var day0 = 1700080000; // 2023-11-15T20:26:40Z
    var win = {
      start: day0,
      end: day0 + 50000,
      folds: [{ start: day0 + 3600, end: day0 + 46800 }], // crosses UTC midnight
    };
    var axisDesk = TG.buildFoldAxis(win, 760, { phone: false, utc: true });
    assert.eq(axisDesk.foldBoxes.length, 1);
    assert.eq(axisDesk.foldBoxes[0].width, 26);
    assert.eq(axisDesk.foldBoxes[0].dayLabel, '+1 day');
    assert.ok(axisDesk.foldBoxes[0].label.indexOf('idle') !== -1);
    assert.ok(axisDesk.toX(day0) < axisDesk.toX(day0 + 1800));
    assert.ok(axisDesk.toX(day0 + 1800) <= axisDesk.foldBoxes[0].x);
    assert.eq(axisDesk.toX(win.folds[0].end), axisDesk.foldBoxes[0].x + 26);
    assert.ok(axisDesk.toX(win.folds[0].end) < axisDesk.toX(win.end));

    var axisPhone = TG.buildFoldAxis(win, 340, { phone: true, utc: true });
    assert.eq(axisPhone.foldBoxes[0].width, 16);

    // formatDateRange & formatPersonList
    assert.eq(TG.formatDateRange(day0, day0 + 50000, true), '15–16 Nov 2023 · UTC');
    assert.eq(TG.formatPersonList([{ display_name: 'claude' }, { display_name: 'Larry' }]), 'claude / Larry');

    // computeTicks: >= 56px spacing, skips near folds (20px) and markers (24px), multiple ticks across segments
    var markers = [
      { kind: 'open', at: win.start, text: 'Open' },
      { kind: 'live', at: win.end, text: 'Live · v1.4' },
    ];
    var ticks = TG.computeTicks(axisDesk, win, markers, { utc: true });
    assert.ok(ticks.length >= 3, 'multiple ticks rendered across active segments');
    for (var i = 1; i < ticks.length; i++) {
      assert.ok(ticks[i].x - ticks[i - 1].x >= 56, 'ticks spaced >= 56px');
    }
    ticks.forEach(function (tk) {
      var fb = axisDesk.foldBoxes[0];
      assert.ok(tk.x < fb.x - 20 || tk.x > fb.x + fb.width + 20, 'tick skips fold clearance');
      markers.forEach(function (mk) {
        assert.ok(Math.abs(tk.x - axisDesk.toX(mk.at)) >= 20, 'tick clears markers');
      });
    });

    // computeBarLabel + computeChipPlacement (390px trailing chip clamp)
    var lblIn = TG.computeBarLabel({ start: 0, end: 120, label: 'v1' }, 40, 140, 760);
    assert.eq(lblIn.mode, 'inside');
    assert.eq(lblIn.text, 'v1 · 2m');
    var lblOut = TG.computeBarLabel({ start: 0, end: 120, label: 'Server QA' }, 40, 12, 760);
    assert.eq(lblOut.mode, 'outside-right');
    assert.eq(lblOut.text, '2m');

    var chipPhone = TG.computeChipPlacement(325, 18, 44, 354, { pad: 4, prevRight: 100 });
    assert.ok(chipPhone.x >= 4 && chipPhone.x + 44 <= 350, 'phone trailing chip clamped inside track');

    // buildStandaloneSvgString: valid SVG, header/KPI/lanes, footnote, zero href / url( / CSS var(--
    var sampleTimeline = {
      task: { id: 194, project_id: 2, project_name: 'Lyra', title: 'Gantt Chart', conversation_id: 5 },
      gantt: {
        schema_version: 1,
        data_source: 'hybrid',
        window: win,
        status_badge: { tone: 'live', text: 'Shipped' },
        kpis: [
          { key: 'open_to_gate', label: 'Open to release gate', value_sec: 1200, from_ts: day0, to_ts: day0 + 1200, sub: 'Gate opened' },
          { key: 'open_to_live', label: 'Open to live', value_sec: 50000, idle_sec: 43200, sub: '12h idle' },
          { key: 'gate_to_live', label: 'Gate to live', value_sec: 300, sub: 'Deploy by Demis · v1.4', rel_ref: 'v1.4' },
          { key: 'hold_to_pass', label: 'First hold to final pass', value_sec: null, text: 'No holds', sub: 'Clean first pass' },
        ],
        markers: markers,
        lanes: [
          { stage: 'intake', people: [{ id: 1, display_name: 'Owner' }], elapsed_sec: 0, spans: [], dots: [{ at: day0 + 300, mid: 1 }] },
          {
            stage: 'build',
            people: [{ id: 2, display_name: 'Demis' }],
            elapsed_sec: 1800,
            spans: [{ start: day0 + 600, end: day0 + 2400, wait_start: day0 + 540, label: 'v1', verdict: 'approved', inferred: true, live: false, from_mid: 1, to_mid: 2 }],
            dots: [],
          },
        ],
        footnote: null,
        truncated: false,
      },
    };
    var svg = TG.buildStandaloneSvgString(sampleTimeline, { utc: true });
    assert.ok(svg.indexOf('<svg ') === 0 && svg.indexOf('</svg>') !== -1);
    assert.ok(svg.indexOf('Task #194') !== -1);
    assert.ok(svg.indexOf('Open to live') !== -1);
    assert.ok(svg.indexOf('Demis') !== -1);
    assert.ok(svg.indexOf('15–16 Nov 2023 · UTC') !== -1);
    assert.ok(svg.indexOf('Bars run from handoff to reply') !== -1);
    assert.eq(svg.indexOf('href='), -1, 'no external href in exported SVG');
    assert.eq(svg.indexOf('url('), -1, 'no url() in exported SVG');
    assert.eq(svg.indexOf('var(--'), -1, 'resolved colors only in exported SVG');
  });

  test('task-gantt v2: collision solver, zoom/fromX axis, band2 markers, worker tooltip & SVG', function () {
    var rootObj = typeof window !== 'undefined' ? window : globalThis;
    var TG = rootObj.LyraTaskGantt;

    // 1. Attachment #1059 & crowded verdict chips -> 5px pip fallback at 1x, unmasked at 6x zoom
    var wTight = { start: 0, end: 3600, folds: [], is_live: false };
    var axis1 = TG.buildFoldAxis(wTight, 700, { phone: false, utc: true, zoom: 1 });
    var denseLane = {
      id: 'review',
      stage: 'review',
      elapsed_sec: 1200,
      people: [{ id: 2, display_name: 'QA', handle: 'qa', kind: 'agent' }],
      spans: [
        { id: 1, start: 800, end: 841, label: 'R1', verdict: 'changes_requested', actor_id: 2 },
        { id: 2, start: 921, end: 1005, label: 'R2', verdict: 'approved', actor_id: 2 },
        { id: 3, start: 1085, end: 1235, label: 'R3', actor_id: 2 },
        { id: 4, start: 1800, end: 1841, label: 'R4', verdict: 'changes_requested', actor_id: 2 },
        { id: 5, start: 2100, end: 2200, label: 'R5', actor_id: 2 },
      ],
      dots: [],
    };
    var lay1 = TG.computeLaneLayout(denseLane, axis1, { trackH: 36, subtrackH: 28, barH: 22 });
    assert.eq(lay1.rowCount, 1);
    // Chips placed as full chips must NEVER overlap any bar on the same row.
    lay1.items.forEach(function (it) {
      if (it.chip && it.chip.mode === 'chip') {
        lay1.items.forEach(function (other) {
          var overlap = it.chip.x < (other.barX + other.barW) && (it.chip.x + it.chip.w) > other.barX;
          assert.eq(overlap, false, 'verdict chip overlapped bar ' + other.span.label);
        });
      }
    });
    // Priority: tightly sandwiched PASS bar degrades cleanly to 5px docked pip at 1x...
    var tightItem2 = lay1.items.find(function (it) { return it.span.id === 2; });
    assert.eq(tightItem2.chip.mode, 'pip');
    assert.eq(tightItem2.chip.w, 5);
    // ...and dense outside-right durations (41s, 1m 24s, 2m 30s) remain pairwise disjoint.
    var outLbls = lay1.items.filter(function (it) { return it.lbl && it.lbl.mode === 'outside-right'; });
    for (var li = 0; li < outLbls.length; li += 1) {
      for (var lj = li + 1; lj < outLbls.length; lj += 1) {
        var lo = outLbls[li].lbl.x < (outLbls[lj].lbl.x + outLbls[lj].lbl.w) &&
          (outLbls[li].lbl.x + outLbls[li].lbl.w) > outLbls[lj].lbl.x;
        assert.eq(lo, false, 'outside durations must never overlap');
      }
    }
    // Zooming to 6x unmasks crowded chips cleanly.
    var axis6 = TG.buildFoldAxis(wTight, 700 * 6, { phone: false, utc: true, zoom: 6 });
    var lay6 = TG.computeLaneLayout(denseLane, axis6, { trackH: 36, subtrackH: 28, barH: 22 });
    var zoomItem2 = lay6.items.find(function (it) { return it.span.id === 2; });
    assert.eq(zoomItem2.chip.mode, 'chip');

    // The queue-wait lead-in of the next span must never run under a verdict chip (review of a9451e75, P2).
    var waitLane = {
      id: 'review',
      stage: 'review',
      elapsed_sec: 400,
      people: [{ id: 2, display_name: 'QA', handle: 'qa', kind: 'agent' }],
      spans: [
        { id: 20, start: 800, end: 900, label: 'R1', verdict: 'approved', actor_id: 2 },
        { id: 21, start: 1200, end: 1300, wait_start: 900, label: 'R2', actor_id: 2 },
      ],
      dots: [],
    };
    var waitLay = TG.computeLaneLayout(waitLane, axis1, { trackH: 36, subtrackH: 28, barH: 22 });
    waitLay.items.forEach(function (it) {
      if (!it.chip || it.chip.mode !== 'chip') return;
      waitLay.items.forEach(function (other) {
        if (other.waitX == null || other.barX - other.waitX < 2) return;
        var hit = it.chip.x < other.barX && (it.chip.x + it.chip.w) > other.waitX;
        assert.eq(hit, false, 'verdict chip ran across a wait line of ' + other.span.label);
      });
    });

    // Phone ruler: the overnight "+1 day" label never sits on a milestone pill (Quoc's check on a9451e75).
    var pillOpen = { kind: 'open', at: 0, text: 'Open 23:00', anchorX: 21, pillX: 21, pillW: 78, row: 0 };
    var foldNear = { x: 100, width: 16, dayLabel: '+1 day' };
    var dayPos = TG.placePhoneFoldDay(foldNear, [pillOpen], false, [], 358, 50);
    assert.ok(dayPos === null || dayPos.y > 22 || dayPos.x - 20 > pillOpen.pillX + pillOpen.pillW, 'label overlaps the Open pill');
    var foldOver = { x: 30, width: 16, dayLabel: '+1 day' };
    var dayOver = TG.placePhoneFoldDay(foldOver, [pillOpen], true, [], 358, 64);
    assert.eq(dayOver, null, 'no free spot while two pill rows are in use');
    var dayEdge = TG.placePhoneFoldDay({ x: 340, width: 16, dayLabel: '+12 days' }, [], false, [], 358, 50);
    assert.ok(dayEdge.x + 24 <= 358, 'label clipped at the right edge');

    // Overlapping spans split onto distinct subtracks cleanly.
    var ovLay = TG.computeLaneLayout({
      id: 'build',
      stage: 'build',
      elapsed_sec: 500,
      people: [{ id: 1, display_name: 'Dev', kind: 'agent' }],
      spans: [
        { id: 10, start: 800, end: 1100, label: 'Dev' },
        { id: 11, start: 900, end: 1200, label: 'Kimi' },
      ],
    }, axis1, { trackH: 36, subtrackH: 28, barH: 22 });
    assert.eq(ovLay.rowCount, 2);
    assert.ok(ovLay.laneH > 36);
    assert.ok(ovLay.items[0].row !== ovLay.items[1].row);

    // 2. Fold axis zoom uncompression, axis.fromX round-trip, computeMaxZoom & multi-day ticks
    var tBase = 1700000000;
    var wMulti = {
      start: tBase,
      end: tBase + 3 * 86400,
      folds: [{ start: tBase + 1800, end: tBase + 1800 + 21480 }],
      is_live: false,
    };
    var ax1 = TG.buildFoldAxis(wMulti, 760, { phone: false, utc: true, zoom: 1 });
    var axZ = TG.buildFoldAxis(wMulti, 760 * 6, { phone: false, utc: true, zoom: 6 });
    assert.eq(ax1.foldBoxes.length, 1);
    assert.eq(ax1.foldBoxes[0].width, 26);
    assert.ok(axZ.foldBoxes[0].width > 26 && axZ.foldBoxes[0].width <= 72);
    var midFold = ax1.foldBoxes[0].x + ax1.foldBoxes[0].width / 2;
    assert.ok(ax1.foldAtX(midFold) !== null);
    assert.ok(ax1.foldAtX(ax1.padL + 1) === null);
    [ax1.padL + 10, midFold, ax1.padL + ax1.usableW - 10].forEach(function (px) {
      var rt = ax1.toX(ax1.fromX(px));
      assert.ok(Math.abs(rt - px) <= 1.5, 'fromX round-trip failed at ' + px + ': ' + rt);
    });
    assert.ok(TG.computeMaxZoom(wMulti, 760) >= 1 && TG.computeMaxZoom(wMulti, 760) <= TG.MAX_ZOOM);

    // Band 2 separates ruler ticks from fold labels (e.g. 5h 58m).
    var mks = [
      { kind: 'open', at: tBase, text: 'Open' },
      { kind: 'gate', at: tBase + 3 * 86400 - 120, text: 'Gate' },
      { kind: 'live', at: tBase + 3 * 86400, text: 'Live' },
    ];
    var mLay = TG.layoutMarkers(mks, ax1, 760);
    var mOpen = mLay.find(function (m) { return m.kind === 'open'; });
    var mGate = mLay.find(function (m) { return m.kind === 'gate'; });
    var mLive = mLay.find(function (m) { return m.kind === 'live'; });
    assert.ok(mOpen.pillX <= mOpen.anchorX + 1 && mOpen.pillX >= mOpen.anchorX - 1);
    assert.ok(Math.abs((mLive.pillX + mLive.pillW) - mLive.anchorX) <= 1);
    assert.eq(mGate.row, 1);
    var band2 = TG.computeRulerBand2Layout(ax1, wMulti, mks, { utc: true });
    assert.ok(band2.ticks.length >= 2);
    assert.ok(band2.foldLabels.length >= 1);
    band2.ticks.forEach(function (tk) {
      band2.foldLabels.forEach(function (fl) {
        assert.ok(Math.abs(tk.x - fl.x) >= 16, 'band2 tick overlapped fold label');
      });
    });

    // 3. Worker tooltip formatting
    assert.eq(
      TG.formatWorkerTooltip({ display_name: 'Dev', kind: 'agent', provider: 'anthropic', model: 'sonnet-4', effort: 'high' }),
      'Dev · Anthropic · sonnet-4 · effort high'
    );
    assert.eq(
      TG.formatWorkerTooltip({ display_name: 'Dev', kind: 'agent', provider: 'openai', model: 'gpt-5.4' }),
      'Dev · OpenAI · gpt-5.4'
    );
    // Task #279: with a board agent whose catalog knows the model, the tooltip uses its label.
    var priorAgentById = rootObj.agentById;
    rootObj.agentById = function (id) {
      return id === 7 ? { id: 7, presence: { model_catalog: { models: [{ id: 'opus', label: 'Opus 5.5' }] }, status: {} } } : null;
    };
    try {
      assert.eq(TG.formatWorkerTooltip({ id: 7, display_name: 'Dev', kind: 'agent', provider: 'anthropic', model: 'opus', effort: 'high' }),
        'Dev · Anthropic · Opus 5.5 · effort high');
      assert.eq(TG.formatWorkerTooltip({ id: 8, display_name: 'Eve', kind: 'agent', provider: 'anthropic', model: 'opus' }),
        'Eve · Anthropic · opus', 'unknown agent: the reported id');
    } finally { rootObj.agentById = priorAgentById; }
    assert.eq(
      TG.formatWorkerTooltip({ display_name: 'William', kind: 'human', provider: 'anthropic', model: 'should-hide', effort: 'high' }),
      'William'
    );
    assert.eq(
      TG.formatWorkerTooltip({ display_name: 'William', kind: 'owner', provider: 'anthropic', model: 'should-hide' }),
      'William'
    );
    assert.eq(TG.formatWorkerTooltip({ display_name: 'GuestView', kind: 'agent' }), 'GuestView');

    // 4. Standalone SVG v2 multi-domain preset (writing + Done) + resolved concrete hexes + vector fallback
    var svgW = TG.buildStandaloneSvgString({
      task: { id: 210, project_id: 9, title: 'Paper Draft', conversation_id: 42 },
      gantt: {
        schema_version: 2,
        view: {
          preset: 'writing',
          stage_labels: { intake: 'Topic', spec: 'Outline', build: 'Draft', review: 'Peer review', qa: 'Verify', release: 'Submit' },
          has_release: false,
        },
        window: { start: tBase, end: tBase + 3600, folds: [], is_live: false, fold_min_sec: 3600 },
        status_badge: { tone: 'done', text: 'Done' },
        kpis: [
          { key: 'open_to_done', label: 'Open to done', value_sec: 3600, idle_sec: 0, sub: 'Continuous flow' },
          { key: 'creation_work', label: 'Draft time', value_sec: 600, sub: '1 turn' },
        ],
        markers: [{ kind: 'open', at: tBase, text: 'Open' }, { kind: 'done', at: tBase + 3600, text: 'Done' }],
        lanes: [{
          id: 'build',
          stage: 'build',
          label: 'Draft',
          elapsed_sec: 600,
          people: [{ id: 3, display_name: 'Ada Lovelace', handle: 'ada', kind: 'agent', provider: 'openai', model: 'gpt-5.4' }],
          spans: [{ id: 1, start: tBase + 100, end: tBase + 700, label: 'Draft', actor_id: 3 }],
          dots: [],
        }],
        footnote: null,
        truncated: false,
      },
    }, { utc: true });
    assert.ok(svgW.indexOf('Draft time') !== -1);
    assert.ok(svgW.indexOf('>Draft<') !== -1);
    assert.ok(svgW.indexOf('>Done') !== -1 || svgW.indexOf('· Done') !== -1);
    assert.ok(svgW.indexOf('>AL<') !== -1, 'vector initials fallback rendered in SVG');
    assert.ok(svgW.indexOf('>O<') !== -1, 'provider glyph fallback rendered in SVG');
    assert.eq(svgW.indexOf('Shipped'), -1);
    assert.eq(svgW.indexOf('light-dark('), -1);
    assert.eq(svgW.indexOf('color-mix('), -1);
    assert.eq(svgW.indexOf('var(--'), -1);
    assert.eq(svgW.indexOf('href='), -1);
    assert.eq(svgW.indexOf('url('), -1);
  });

  test('task-gantt Task #216: owner dot collision clearance across stacked subtracks and SVG paint order', function () {
    var rootObj = typeof window !== 'undefined' ? window : globalThis;
    var TG = rootObj.LyraTaskGantt;
    var tBase = 1700000000;
    var wTight = { start: tBase, end: tBase + 3600, folds: [], is_live: false };
    var axis1 = TG.buildFoldAxis(wTight, 700, { phone: false, utc: true, zoom: 1 });
    var dotAt = tBase + 1260;
    var dotX = axis1.toX(dotAt);

    // 1. Two-subtrack lane (laneH=64, dotCy=32, subtrack centers 18 and 46): BOTH rows clear the owner dot.
    var twoLay = TG.computeLaneLayout({
      id: 'intake',
      stage: 'intake',
      elapsed_sec: 500,
      people: [{ id: 2, display_name: 'Gem', kind: 'agent' }],
      spans: [
        { id: 1, start: tBase + 800, end: tBase + 1200, label: 'I1', verdict: 'approved', actor_id: 2 },
        { id: 2, start: tBase + 900, end: tBase + 1200, label: 'I2', verdict: 'approved', actor_id: 2 },
      ],
      dots: [{ at: dotAt, mid: 101 }],
    }, axis1, { trackH: 36, subtrackH: 28, barH: 22 });
    assert.eq(twoLay.rowCount, 2);
    assert.eq(twoLay.laneH, 64);
    assert.eq(twoLay.items[0].row, 0);
    assert.eq(twoLay.items[1].row, 1);
    twoLay.items.forEach(function (it) {
      if (it.chip && it.chip.mode === 'chip') {
        var hitsDot = it.chip.x < dotX + 5 && (it.chip.x + it.chip.w) > dotX - 5;
        assert.eq(hitsDot, false, '2-subtrack row ' + it.row + ' chip overlapped owner dot');
      }
    });

    // 2. Three-subtrack lane (laneH=92, dotCy=46, subtrack centers 18, 46, 74):
    // middle row (row 1) clears dotX, while outer rows (0 & 2) remain unblocked on the right.
    var threeLay = TG.computeLaneLayout({
      id: 'intake',
      stage: 'intake',
      elapsed_sec: 500,
      people: [{ id: 2, display_name: 'Gem', kind: 'agent' }],
      spans: [
        { id: 1, start: tBase + 800, end: tBase + 1200, label: 'I1', verdict: 'approved', actor_id: 2 },
        { id: 2, start: tBase + 900, end: tBase + 1200, label: 'I2', verdict: 'approved', actor_id: 2 },
        { id: 3, start: tBase + 950, end: tBase + 1200, label: 'I3', verdict: 'approved', actor_id: 2 },
      ],
      dots: [{ at: dotAt, mid: 101 }],
    }, axis1, { trackH: 36, subtrackH: 28, barH: 22 });
    assert.eq(threeLay.rowCount, 3);
    assert.eq(threeLay.laneH, 92);
    var r0 = threeLay.items.find(function (it) { return it.row === 0; });
    var r1 = threeLay.items.find(function (it) { return it.row === 1; });
    var r2 = threeLay.items.find(function (it) { return it.row === 2; });
    assert.eq(r0.chip.mode, 'chip');
    assert.eq(r0.chip.side, 'right');
    assert.eq(r2.chip.mode, 'chip');
    assert.eq(r2.chip.side, 'right');
    if (r1.chip && r1.chip.mode === 'chip') {
      assert.eq(r1.chip.x < dotX + 5 && (r1.chip.x + r1.chip.w) > dotX - 5, false, 'middle row chip overlapped owner dot');
    }

    // 3. Static export SVG paints tg-owner-dot AFTER overlapping subtrack bars, wait lines, and verdict chips.
    var exportSvg = TG.buildStandaloneSvgString({
      task: { id: 216, project_id: 1, title: 'Owner Dot Z-Order', conversation_id: 99 },
      gantt: {
        schema_version: 2,
        view: {
          preset: 'coding',
          stage_labels: { intake: 'Intake' },
          has_release: false,
        },
        window: { start: tBase, end: tBase + 3600, folds: [], is_live: false, fold_min_sec: 3600 },
        status_badge: { tone: 'done', text: 'Done' },
        kpis: [{ key: 'open_to_done', label: 'Open to done', value_sec: 3600 }],
        markers: [{ kind: 'open', at: tBase, text: 'Open' }, { kind: 'done', at: tBase + 3600, text: 'Done' }],
        lanes: [{
          id: 'intake',
          stage: 'intake',
          label: 'Intake',
          elapsed_sec: 1100,
          people: [
            { id: 2, display_name: 'Gem', handle: 'gem', kind: 'agent', provider: 'google', model: 'gemini-3.1-pro' },
            { id: 1, display_name: 'Owner', handle: 'owner', kind: 'owner' },
          ],
          spans: [
            { id: 1, start: tBase + 200, end: tBase + 1200, wait_start: tBase + 100, label: 'Kickoff 1', verdict: 'changes_requested', actor_id: 2 },
            { id: 2, start: tBase + 300, end: tBase + 1100, wait_start: tBase + 220, label: 'Kickoff 2', verdict: 'approved', actor_id: 2 },
            { id: 3, start: tBase + 400, end: tBase + 1000, label: 'Kickoff 3', actor_id: 2 },
          ],
          dots: [{ at: tBase + 700, mid: 216 }],
        }],
        footnote: null,
        truncated: false,
      },
    }, { utc: true });
    var dotPos = exportSvg.indexOf('class="tg-owner-dot"');
    assert.ok(dotPos !== -1, 'exported SVG contains owner dot');
    assert.ok(dotPos > exportSvg.lastIndexOf('class="tg-bar'), 'owner dot painted after bars');
    assert.ok(dotPos > exportSvg.lastIndexOf('class="tg-wait-line"'), 'owner dot painted after wait lines');
    assert.ok(dotPos > exportSvg.lastIndexOf('class="tg-chip'), 'owner dot painted after verdict chips');
    assert.eq(exportSvg.indexOf('href='), -1);
    assert.eq(exportSvg.indexOf('url('), -1);
    assert.eq(exportSvg.indexOf('var(--'), -1);
    assert.eq(exportSvg.indexOf('light-dark('), -1);
  });

  // ---------------------------------------------------------------------------
  // Task #213: rosterOrder store sanitization & board ordering/commit helpers
  // ---------------------------------------------------------------------------

  test('store: rosterOrder sanitizeView soft retention, dedup, bounds and prototype guard', function () {
    assert.deep(S.sanitizeView({}).rosterOrder, { version: 1, agents: [], hosts: [], providers: [], pools: {} });

    var longHost = new Array(131).join('h');
    var longProv = new Array(67).join('p');
    var poolsRaw = JSON.parse('{"OpenAI":[11,0,11,12],"__proto__":[99],"constructor":[88],"prototype":[77],"empty":[],"anthropic":["bad",-5,21]}');
    var rawPayload = {
      rosterOrder: {
        version: 1,
        agents: [3, 0, -1, 3, '9', 5],
        hosts: ['mac1', '', 'mac1', 'bad\x01', longHost, '__unknown__', 'mac2'],
        providers: ['OpenAI', '', 'bad\x07', longProv, 'anthropic', 'openai'],
        pools: poolsRaw,
      },
    };
    var v = S.sanitizeView(rawPayload, { agentIds: [3], hostNames: ['mac1'], providers: ['openai'] });
    assert.deep(v.rosterOrder.agents, [3, 5], 'soft retention keeps absent agent 5');
    assert.deep(v.rosterOrder.hosts, ['mac1', 'mac2'], 'soft retention keeps absent host and drops __unknown__/control/overlong');
    assert.deep(v.rosterOrder.providers, ['openai', 'anthropic'], 'lowercases, dedups and soft-retains providers');
    assert.deep(Object.keys(v.rosterOrder.pools).sort(), ['anthropic', 'openai']);
    assert.deep(v.rosterOrder.pools.openai, [11, 12]);
    assert.deep(v.rosterOrder.pools.anthropic, [21]);
    assert.eq(Object.prototype.hasOwnProperty.call(v.rosterOrder.pools, '__proto__'), false);
    assert.eq(Object.prototype.hasOwnProperty.call(v.rosterOrder.pools, 'constructor'), false);
    assert.eq(Object.prototype.hasOwnProperty.call(v.rosterOrder.pools, 'prototype'), false);

    // Bounds enforcement (agents <= 500, hosts <= 500, providers <= 500, pools keys <= 100, pool lists <= 500)
    var manyAgents = [];
    var manyHosts = [];
    var manyProvs = [];
    var manyPools = {};
    for (var i = 1; i <= 525; i++) {
      manyAgents.push(i);
      manyHosts.push('host-' + i);
      manyProvs.push('prov-' + i);
    }
    for (var j = 1; j <= 115; j++) manyPools['prov-' + j] = manyAgents.slice();
    var bounded = S.sanitizeRosterOrder({ version: 1, agents: manyAgents, hosts: manyHosts, providers: manyProvs, pools: manyPools });
    assert.eq(bounded.agents.length, 500);
    assert.eq(bounded.hosts.length, 500);
    assert.eq(bounded.providers.length, 500);
    assert.eq(Object.keys(bounded.pools).length, 100);
    assert.eq(bounded.pools['prov-1'].length, 500);

    var mem = S.create(S.memoryStorage());
    var saved = mem.view.patch({ rosterOrder: v.rosterOrder });
    assert.deep(saved.rosterOrder, v.rosterOrder);
    assert.deep(mem.view.load({ agentIds: [] }).rosterOrder, v.rosterOrder);
  });

  test('board: sortWithOrder deterministic fallback across agents, hosts and pools', function () {
    assert.eq(LB.ROSTER_ORDER_MAX, 500);
    assert.eq(LB.hasCustomRosterOrder({ version: 1, agents: [], hosts: [], providers: [], pools: {} }), false);
    assert.eq(LB.hasCustomRosterOrder({ version: 1, agents: [2], hosts: [], providers: [], pools: {} }), true);
    assert.eq(
      LB.isSameRosterOrder(
        { version: 1, agents: [2, 1], hosts: ['b'], providers: ['openai'], pools: { openai: [5] } },
        { version: 1, agents: [2, 1], hosts: ['b'], providers: ['openai'], pools: { openai: [5] } }
      ),
      true
    );
    assert.eq(
      LB.isSameRosterOrder(
        { version: 1, agents: [2, 1], hosts: [], providers: [], pools: {} },
        { version: 1, agents: [1, 2], hosts: [], providers: [], pools: {} }
      ),
      false
    );

    // Offline/online status flips never change fallback agent order
    var a1 = { id: 1, handle: 'alpha', display_name: 'Alpha', online: false, status: 'offline' };
    var a2 = { id: 2, handle: 'beta', display_name: 'Beta', online: true, status: 'busy' };
    var a3 = { id: 3, handle: 'gamma', display_name: 'Gamma', online: true, status: 'online' };
    var flipped = [
      Object.assign({}, a3, { online: false }),
      Object.assign({}, a1, { online: true }),
      Object.assign({}, a2, { online: false }),
    ];
    var ordered1 = LB.sortWithOrder([a3, a1, a2], [], function (a) { return a.id; }, LB.compareAgentFallback);
    var ordered2 = LB.sortWithOrder(flipped, [], function (a) { return a.id; }, LB.compareAgentFallback);
    assert.deep(ordered1.map(function (a) { return a.id; }), [1, 2, 3]);
    assert.deep(ordered2.map(function (a) { return a.id; }), [1, 2, 3]);

    // Custom list pins known items first, then deterministic fallback for new/unlisted items
    var customSorted = LB.sortWithOrder([a1, a2, a3], [99, 3], function (a) { return a.id; }, LB.compareAgentFallback);
    assert.deep(customSorted.map(function (a) { return a.id; }), [3, 1, 2]);

    // Host fallback ignores online_count, sorts by display_name || host case-insensitively then host
    var h1 = { host: 'mac-2', display_name: 'AlphaBox', online_count: 0 };
    var h2 = { host: 'mac-1', display_name: 'alphabox', online_count: 9 };
    var h3 = { host: 'mac-3', online_count: 15 };
    var hostsSorted = LB.sortWithOrder([h3, h1, h2], [], function (h) { return h.host; }, LB.compareHostFallback);
    assert.deep(hostsSorted.map(function (h) { return h.host; }), ['mac-1', 'mac-2', 'mac-3']);
    var hostsFlipped = LB.sortWithOrder(
      [{ host: 'mac-3', online_count: 0 }, { host: 'mac-2', display_name: 'AlphaBox', online_count: 5 }, { host: 'mac-1', display_name: 'alphabox', online_count: 0 }],
      [],
      function (h) { return h.host; },
      LB.compareHostFallback
    );
    assert.deep(hostsFlipped.map(function (h) { return h.host; }), ['mac-1', 'mac-2', 'mac-3']);

    // Pool fallback uses server index map then numeric id
    var poolIdx = new Map([[20, 0], [10, 1]]);
    var pools = [{ id: 30 }, { id: 10 }, { id: 20 }];
    var poolsSorted = LB.sortWithOrder(pools, [], function (p) { return p.id; }, function (x, y) { return LB.comparePoolFallback(x, y, poolIdx); });
    assert.deep(poolsSorted.map(function (p) { return p.id; }), [20, 10, 30]);
  });

  test('board: universal commitRosterMove across all 4 scopes, absent retention, partial append, and 500 cap', function () {
    // 1. Agents scope: retains temporarily absent IDs 99 and 88 while splicing moved key adjacent to target
    var agentsRes = LB.commitRosterMove([99, 30, 10, 88], [30, 10, 20], 20, 30, 'before');
    assert.deep(agentsRes.slice(0, 5), [99, 20, 30, 10, 88], 'absent 99/88 preserved and 20 placed immediately before 30');

    // Moving after target
    var afterRes = LB.commitRosterMove([99, 10, 30], [10, 30, 20], 20, 10, 'after');
    assert.eq(afterRes.indexOf(20), afterRes.indexOf(10) + 1);
    assert.ok(afterRes.indexOf(99) !== -1, 'absent ID retained on after move');

    // 2. Hosts scope
    var hostsRes = LB.commitRosterMove(['mac-offline', 'mac-a', 'mac-b'], ['mac-a', 'mac-b', 'mac-c'], 'mac-c', 'mac-a', 'before');
    assert.eq(hostsRes.indexOf('mac-c') < hostsRes.indexOf('mac-a'), true);
    assert.ok(hostsRes.indexOf('mac-offline') !== -1, 'absent host retained');

    // 3. Providers scope
    var provRes = LB.commitRosterMove(['deepseek', 'anthropic', 'openai'], ['anthropic', 'openai', 'gemini'], 'gemini', 'anthropic', 'after');
    assert.eq(provRes.indexOf('gemini'), provRes.indexOf('anthropic') + 1);
    assert.ok(provRes.indexOf('deepseek') !== -1, 'absent provider retained');

    // 4. Pools scope: partial saved list + server-ordered new pool appended without dropping absent 599
    var poolRes = LB.commitRosterMove([599, 501], [501, 502, 503], 503, 501, 'before');
    assert.ok(poolRes.indexOf(503) < poolRes.indexOf(501));
    assert.ok(poolRes.indexOf(502) !== -1, 'remaining present pool 502 materialized in list');
    assert.ok(poolRes.indexOf(599) !== -1, 'absent pool 599 retained');
    assert.ok(poolRes.indexOf(501) < poolRes.indexOf(502), 'unmoved present pool follows in fallback/server index order');

    // 5. 500-item cap (#12630/#12631 lock): keep every saved ID (including absent IDs) and never append past 500
    var full = [];
    for (var k = 1; k <= 500; k++) full.push(k);
    var capNewIgnored = LB.commitRosterMove(full, [499, 500, 501], 501, 500, 'before', LB.ROSTER_ORDER_MAX);
    assert.deep(capNewIgnored, full, 'unsaved 501 is not appended once saved list is already 500');
    var capSavedMove = LB.commitRosterMove(full, [499, 500, 501], 500, 499, 'before', LB.ROSTER_ORDER_MAX);
    assert.eq(capSavedMove.length, 500);
    assert.eq(capSavedMove[498], 500, 'saved 500 splices before saved 499 while retaining absent 1..498');
    assert.eq(capSavedMove[499], 499);
    assert.eq(capSavedMove[497], 498, 'absent ID 498 retained intact');

    // Full-present 500-item list: never drops move target or tail
    var presentPlusOne = full.concat([501]);
    assert.deep(LB.commitRosterMove(full, presentPlusOne, 501, 500, 'before', LB.ROSTER_ORDER_MAX), full);
    var fullPresentMove = LB.commitRosterMove(full, presentPlusOne, 500, 1, 'before', LB.ROSTER_ORDER_MAX);
    assert.eq(fullPresentMove.length, 500);
    assert.eq(fullPresentMove[0], 500);
    assert.eq(fullPresentMove[499], 499, 'zero saved IDs dropped from full present list');

    // 499 saved items + present [499, 500, 501]: appends 500 to reach 500 cap, ignores 501, then splices
    var almostFull = full.slice(0, 499);
    var roomForOne = LB.commitRosterMove(almostFull, [499, 500, 501], 500, 499, 'before', LB.ROSTER_ORDER_MAX);
    assert.eq(roomForOne.length, 500);
    assert.eq(roomForOne.indexOf(501), -1);
    assert.eq(roomForOne[498], 500);
    assert.eq(roomForOne[499], 499);
  });

  test('chat swipe: direction lock, deliberate distance, flick, reversal and cancellation', function () {
    const step = g.LyraChatSwipe.step;
    const at = (type, x, t, y = 0) => ({
      type, clientX: x, clientY: y, timeStamp: t, pointerType: 'touch', pointerId: 1, isPrimary: true,
    });
    const down = at('pointerdown', 0, 0);
    const start = { ...step(null, down, 1.02), width: 400 };
    const move = (x, t, y) => step(start, at('pointermove', x, t, y));
    const lift = (s, t, reduce) => step(s, at('pointerup', s.dx, t), 1, reduce);
    assert.eq(step(null, down, 1.021), null);
    for (const pointerType of ['mouse', 'pen']) assert.eq(step(null, { ...down, pointerType }), null);
    assert.eq(step(null, { ...down, isPrimary: false }), null);
    assert.eq(move(-10, 20), null);
    assert.eq(move(15, 20, 10), null);
    assert.eq(move(16, 20, 10).locked, true);
    assert.eq(move(9, 20).locked, false);
    assert.eq(move(10, 400).locked, true);
    assert.eq(move(10, 401), null);
    assert.eq(lift(move(39, 30), 31).commit, false);
    assert.eq(lift(move(40, 80), 90).commit, true);
    assert.eq(lift(move(60, 70), 220).commit, false);
    assert.eq(lift(move(60, 180), 181).commit, false);
    assert.eq(lift(move(139, 350), 351).commit, false);
    const locked = move(140, 350);
    const end = lift(locked, 351);
    assert.ok(end.done && end.commit && end.ms === 180);
    assert.eq(lift(end, 352), end);
    assert.eq(lift(locked, 351, true).ms, 0);
    // A slow 60% swipe on a phone can roll back a few pixels on the last move or the lift.
    const peak = step({ ...move(30, 80), width: 390 }, at('pointermove', 234, 600));
    for (const roll of [1, 2, 3, 19]) {
      assert.eq(lift(step(peak, at('pointermove', 234 - roll, 616)), 617).commit, true);
      assert.eq(step(peak, at('pointerup', 234 - roll, 601)).commit, true);
    }
    assert.eq(lift(step(peak, at('pointermove', 214, 616)), 617).commit, false);
    const retreat = step(peak, at('pointermove', 120, 640));
    assert.eq(lift(retreat, 641).commit, false);
    assert.eq(lift(step(retreat, at('pointermove', 122, 642)), 643).commit, false);
    const reversed = step(move(240, 100), at('pointermove', 190, 120));
    assert.eq(lift(reversed, 121).commit, false);
    for (const type of ['pointercancel', 'touchcancel', 'pointerdown']) {
      const cancel = step(locked, { type, pointerId: 2 }, 1, true);
      assert.ok(cancel.done && !cancel.commit && cancel.ms === 0);
      assert.eq(lift(cancel, 400).commit, false);
    }
  });

  test('viewport-zoom: pure math anchor invariance, clamp, snap, pan, and shortcuts', function () {
    var VZ = g.LyraViewportZoom && g.LyraViewportZoom.math;
    assert.ok(VZ, 'LyraViewportZoom.math exported');

    function approx(a, b, tol) {
      assert.ok(Math.abs(a - b) <= (tol || 1e-6), 'expected ' + a + ' ~= ' + b);
    }

    var st0 = VZ.initial();
    assert.deep(st0, { scale: 1, tx: 0, ty: 0 });
    assert.eq(VZ.formatPercent(1.504), '150%');

    // Cursor-anchored zoom keeps world point invariant when unclamped
    var st1 = VZ.zoomAt(st0, 1.8, 480, 320, 1440, 900);
    approx(st1.scale, 1.8);
    approx((480 - st1.tx) / st1.scale, 480, 1e-4);
    approx((320 - st1.ty) / st1.scale, 320, 1e-4);

    var st2 = VZ.zoomAt(st1, 2.6, 620, 410, 1440, 900);
    approx(st2.scale, 2.6);
    var wxBefore = (620 - st1.tx) / st1.scale;
    var wyBefore = (410 - st1.ty) / st1.scale;
    approx((620 - st2.tx) / st2.scale, wxBefore, 1e-4);
    approx((410 - st2.ty) / st2.scale, wyBefore, 1e-4);

    // Clamp scale [1, 3] and snap out <= 1.02 back to exact {1, 0, 0}
    var maxZoom = VZ.zoomAt(st2, 4.5, 720, 450, 1440, 900);
    approx(maxZoom.scale, 3);
    assert.ok(maxZoom.tx <= 0 && maxZoom.tx >= 1440 * (1 - 3));
    assert.ok(maxZoom.ty <= 0 && maxZoom.ty >= 900 * (1 - 3));
    assert.deep(VZ.zoomAt(st1, 1.015, 480, 320, 1440, 900), { scale: 1, tx: 0, ty: 0 });

    // Pan dormant at 100%, strictly clamped across all 4 edges when zoomed
    assert.deep(VZ.panBy(st0, 100, -100, 1440, 900), { scale: 1, tx: 0, ty: 0 });
    var panTL = VZ.panBy({ scale: 2, tx: -300, ty: -200 }, 9999, 9999, 1440, 900);
    assert.deep(panTL, { scale: 2, tx: 0, ty: 0 });
    var panBR = VZ.panBy({ scale: 2, tx: -300, ty: -200 }, -9999, -9999, 1440, 900);
    assert.deep(panBR, { scale: 2, tx: -1440, ty: -900 });

    // wheelDelta normalization & clamp
    assert.eq(VZ.wheelDelta({ deltaY: 120, deltaMode: 0 }), 120);
    assert.eq(VZ.wheelDelta({ deltaY: 3, deltaMode: 1 }), 48);
    assert.eq(VZ.wheelDelta({ deltaY: -1, deltaMode: 2 }), -240);
    assert.eq(VZ.wheelDelta({ deltaY: 5000, deltaMode: 0 }), 240);

    // Cross-platform wheel & reset key predicates (Option+0 on macOS yields key 'º' with code 'Digit0')
    assert.eq(VZ.isZoomWheel({ altKey: true, metaKey: false, ctrlKey: false, shiftKey: false }, false), true);
    assert.eq(VZ.isZoomWheel({ altKey: false, metaKey: true, ctrlKey: false, shiftKey: false }, false), false);
    assert.eq(VZ.isZoomWheel({ altKey: true, metaKey: false, ctrlKey: true, shiftKey: false }, false), false);
    assert.eq(VZ.isZoomWheel({ altKey: false, metaKey: true, ctrlKey: false, shiftKey: false }, true), true);
    assert.eq(VZ.isZoomWheel({ altKey: true, metaKey: false, ctrlKey: false, shiftKey: false }, true), true);
    assert.eq(VZ.isZoomWheel({ altKey: true, metaKey: true, ctrlKey: false, shiftKey: false }, true), false);

    assert.eq(VZ.isResetKey({ altKey: true, key: '0', code: 'Digit0' }, false), true);
    assert.eq(VZ.isResetKey({ altKey: true, key: '0', code: 'Numpad0' }, false), true);
    assert.eq(VZ.isResetKey({ metaKey: true, key: '0', code: 'Digit0' }, false), false);
    assert.eq(VZ.isResetKey({ metaKey: true, key: '0', code: 'Digit0' }, true), true);
    assert.eq(VZ.isResetKey({ altKey: true, key: '\u00ba', code: 'Digit0' }, true), true);
    assert.eq(VZ.isResetKey({ ctrlKey: true, altKey: true, key: '0', code: 'Digit0' }, true), false);

    // Task #302: topLayerTransform viewport-space affine invariance
    var topZ = { scale: 2.25, tx: -340, ty: -180 };
    var L = 420, T = 160;
    var tl = VZ.topLayerTransform(topZ, L, T);
    approx(tl.scale, 2.25);
    approx(tl.tx, topZ.tx + (topZ.scale - 1) * L, 1e-4);
    approx(tl.ty, topZ.ty + (topZ.scale - 1) * T, 1e-4);
    // Point at local offset (dx=50, dy=40) inside top-layer element maps identically to world point (L+dx, T+dy) under #main transform
    approx(L + 50 * tl.scale + (tl.tx - L + L), L * topZ.scale + topZ.tx + 50 * topZ.scale, 1e-4);
    approx(L + tl.tx + 50 * tl.scale, topZ.tx + (L + 50) * topZ.scale, 1e-4);
    approx(T + tl.ty + 40 * tl.scale, topZ.ty + (T + 40) * topZ.scale, 1e-4);

    // screenToWorldRect round-trip against forward affine mapping
    var wr = VZ.screenToWorldRect({ left: -340 + 2.25 * 100, top: -180 + 2.25 * 50, right: -340 + 2.25 * 300, bottom: -180 + 2.25 * 150 }, topZ);
    approx(wr.left, 100, 1e-4);
    approx(wr.top, 50, 1e-4);
    approx(wr.width, 200, 1e-4);
    approx(wr.height, 100, 1e-4);

    // panDeltaForRect: dialog mode skips >=50% visible, pulls off-screen drawer into view; focus mode uses 16px margin
    assert.deep(VZ.panDeltaForRect({ left: 100, top: 100, right: 900, bottom: 700, width: 800, height: 600 }, 1440, 900, 16, 'dialog'), { dx: 0, dy: 0 });
    var pull = VZ.panDeltaForRect({ left: 2112, top: 0, right: 2880, bottom: 1800, width: 768, height: 1800 }, 1440, 900, 16, 'dialog');
    assert.eq(pull.dx, 1424 - 2880);
    assert.eq(pull.dy, 0);
    var foc = VZ.panDeltaForRect({ left: 1410, top: 4, right: 1510, bottom: 44, width: 100, height: 40 }, 1440, 900, 16, 'focus');
    assert.eq(foc.dx, (1440 - 16) - 1510);
    assert.eq(foc.dy, 12);

    // Task #307: Space + two-finger slide pan wheel predicates & delta normalization
    assert.eq(VZ.WHEEL_INERTIA_MS, 220);
    assert.eq(VZ.WHEEL_INERTIA_EXTEND_GAP_MS, 60);
    assert.eq(VZ.WHEEL_INERTIA_MAX_MS, 800);
    assert.eq(VZ.isPanWheel({ altKey: false, metaKey: false, ctrlKey: false }), true);
    assert.eq(VZ.isPanWheel({ altKey: false, metaKey: false, ctrlKey: false, shiftKey: true }), true);
    assert.eq(VZ.isPanWheel({ altKey: true, metaKey: false, ctrlKey: false }), false);
    assert.eq(VZ.isPanWheel({ altKey: false, metaKey: true, ctrlKey: false }), false);
    assert.eq(VZ.isPanWheel({ altKey: false, metaKey: false, ctrlKey: true }), false);
    assert.eq(VZ.isPanWheel(null), false);

    assert.deep(VZ.wheelPanDelta({ deltaX: 25, deltaY: -40, deltaMode: 0 }, 1440, 900), { dx: -25, dy: 40 });
    assert.deep(VZ.wheelPanDelta({ deltaX: -2, deltaY: 3, deltaMode: 1 }, 1440, 900), { dx: 32, dy: -48 });
    assert.deep(VZ.wheelPanDelta({ deltaX: 1, deltaY: -1, deltaMode: 2 }, 1440, 900), { dx: -240, dy: 240 });
    assert.deep(VZ.wheelPanDelta({ deltaX: -5000, deltaY: 5000, deltaMode: 0 }, 1440, 900), { dx: 240, dy: -240 });
    assert.deep(VZ.wheelPanDelta({ deltaX: -0.1, deltaY: 0.2, deltaMode: 2 }, 1000, 500), { dx: 100, dy: -100 });

    assert.eq(VZ.wheelAxisDir(0, 0), '');
    assert.eq(VZ.wheelAxisDir(20, 5), '+x');
    assert.eq(VZ.wheelAxisDir(-20, 5), '-x');
    assert.eq(VZ.wheelAxisDir(5, 20), '+y');
    assert.eq(VZ.wheelAxisDir(5, -20), '-y');
  });

  test('agent-memory: dateMath and sortTagsByCount', function () {
    var AM = g.LyraAgentMemory;
    assert.ok(AM && AM.dateMath && AM.sortTagsByCount, 'LyraAgentMemory helpers exported');
    var DM = AM.dateMath;

    // parseIsoDate validation including leap year vs non-leap year
    assert.deep(DM.parseIsoDate('2026-12-08'), { y: 2026, m: 12, d: 8 });
    assert.deep(DM.parseIsoDate('2024-02-29'), { y: 2024, m: 2, d: 29 });
    assert.eq(DM.parseIsoDate('2025-02-29'), null);
    assert.eq(DM.parseIsoDate('2026-13-01'), null);
    assert.eq(DM.parseIsoDate('not-a-date'), null);

    // addDays & shiftMonth across month/year boundaries
    assert.eq(DM.addDays('2026-03-02', -2), '2026-02-28');
    assert.eq(DM.addDays('2026-12-30', 3), '2027-01-02');
    assert.deep(DM.shiftMonth(2026, 1, -1), { y: 2025, m: 12 });
    assert.deep(DM.shiftMonth(2026, 12, 1), { y: 2027, m: 1 });

    // normalizeRange auto-swaps reversed ranges
    assert.deep(DM.normalizeRange('2026-12-10', '2026-12-02'), { from: '2026-12-02', to: '2026-12-10' });
    assert.deep(DM.normalizeRange('2026-12-02', ''), { from: '2026-12-02', to: '' });

    // presetRange
    assert.deep(DM.presetRange('today', '2026-12-08'), { from: '2026-12-08', to: '2026-12-08' });
    assert.deep(DM.presetRange('7d', '2026-12-08'), { from: '2026-12-02', to: '2026-12-08' });
    assert.deep(DM.presetRange('30d', '2026-12-08'), { from: '2026-11-09', to: '2026-12-08' });
    assert.deep(DM.presetRange('month', '2026-12-08'), { from: '2026-12-01', to: '2026-12-08' });
    assert.deep(DM.presetRange('clear', '2026-12-08'), { from: '', to: '' });

    // monthGrid 42 cells (Dec 2026 starts Tuesday -> Nov 29..Dec 31..Jan 9)
    var grid = DM.monthGrid(2026, 12);
    assert.eq(grid.length, 42);
    assert.deep(grid[0], { iso: '2026-11-29', day: 29, inMonth: false });
    assert.deep(grid[2], { iso: '2026-12-01', day: 1, inMonth: true });
    assert.eq(DM.formatShortDate('2026-12-08', '2026-12-10'), 'Dec 8');
    assert.eq(DM.formatShortDate('2025-12-08', '2026-12-10'), 'Dec 8, 25');

    // sortTagsByCount sorts by frequency descending then alphabetically
    assert.deep(
      AM.sortTagsByCount(['beta', 'alpha', 'gamma', 'beta'], { alpha: 2, beta: 5, gamma: 2 }),
      [
        { tag: 'beta', count: 5 },
        { tag: 'alpha', count: 2 },
        { tag: 'gamma', count: 2 },
      ]
    );
    assert.deep(
      AM.sortTagsByCount(['zeta', 'ops'], null),
      [{ tag: 'ops', count: 0 }, { tag: 'zeta', count: 0 }]
    );
  });

  // ---------------------------------------------------------------------------
  // Task #263: universal wording, provenance, one verdict word per bar, ships that never overlap
  // ---------------------------------------------------------------------------

  test('task-gantt Task #263: verdict words, stage fallbacks, provenance text and the repeated-verdict rule', function () {
    var TG = g.LyraTaskGantt;
    var words = { approved: 'Approved', changes_requested: 'Changes requested', passed: 'Passed', failed: 'Failed', blocked: 'Blocked',
                  rolled_back: 'Rolled back', shipped: 'Shipped' };
    Object.keys(words).forEach(function (k) {
      assert.eq(TG.verdictChipMeta(k).text, words[k], k);
      ['HOLD', 'PASS', 'BLOCKED', 'ROLLED BACK'].forEach(function (old) { assert.ok(TG.verdictChipMeta(k).text !== old, k + ' still says ' + old); });
    });
    assert.eq(TG.verdictChipMeta('unblocked'), null);
    assert.eq(TG.verdictChipMeta('constructor'), null, 'a verdict is looked up as data, never as a property of Object');
    assert.eq(TG.verdictChipMeta(null), null);
    // Fallback stage names are the universal ones; the server's words win, lane by lane.
    assert.eq([TG.stageLabel('spec'), TG.stageLabel('build'), TG.stageLabel('review'), TG.stageLabel('qa'), TG.stageLabel('release')].join(','),
              'Plan,Build,Review,Test,Release');
    assert.eq(TG.stageLabel('qa', { view: { stage_labels: { qa: 'Verify' } } }), 'Verify');
    assert.eq(TG.stageLabel('build', { view: { stage_labels: { build: 'Work' } } }), 'Work');
    assert.eq(TG.stageLabel('nonsense'), 'Other');

    assert.eq(TG.provenanceText({ source: 'record', ref: 'live-20261211-262-1' }), 'Recorded \u00b7 live-20261211-262-1');
    assert.eq(TG.provenanceText({ source: 'ci', ref: 'run #118' }), 'CI \u00b7 run #118');
    assert.eq(TG.provenanceText({ source: 'activity', ref: null }), 'From activity');
    assert.eq(TG.provenanceText({ source: 'text' }), 'Inferred from message text');
    assert.eq(TG.provenanceText({}), '', 'a version 2 payload has no source');
    assert.eq(TG.provenanceText(null), '');
    assert.eq(TG.provenanceText({ source: 'constructor' }), '');
    assert.eq(TG.provenanceText({ source: 'record', ref: 'a\u0000b\nc' }), 'Recorded \u00b7 abc', 'control characters never reach the tooltip');
    assert.eq(TG.provenanceText({ source: 'record', ref: 'x'.repeat(100) }).length, 'Recorded \u00b7 '.length + 40);
    assert.eq(TG.provenanceText({ source: 'record', ref: { tag: 'v1' } }), 'Recorded');

    var passed = TG.verdictChipMeta('passed');
    assert.ok(TG.repeatsVerdict('Passed', passed));
    assert.ok(TG.repeatsVerdict('passed', passed));
    assert.ok(!TG.repeatsVerdict('Test', passed));
    assert.ok(!TG.repeatsVerdict('Passed', null));
    assert.ok(!TG.repeatsVerdict('', passed));
  });

  test('task-gantt Task #263: three releases and the terminal markers clear each other on a desktop and a phone ruler', function () {
    var TG = g.LyraTaskGantt;
    var t0 = 1700080000;
    var win = { start: t0, end: t0 + 12.4 * 3600, folds: [] };
    [760, 330].forEach(function (width) {
      var axis = TG.buildFoldAxis(win, width, { phone: width < 400, utc: true });
      var mks = [
        { kind: 'open', at: t0, text: 'Open 18:53' },
        { kind: 'live', at: t0 + 6.25 * 3600, text: 'Shipped \u00b7 live-20261211-262-1' },
        { kind: 'live', at: t0 + 10.5 * 3600, text: 'Shipped \u00b7 live-20261211-262-2' },
        { kind: 'live', at: t0 + 11.9 * 3600, text: 'Shipped \u00b7 live-20261211-262-3' },
        { kind: 'now', at: t0 + 12.4 * 3600, text: 'Now' },
      ];
      var lay = TG.layoutMarkers(mks, axis, width);
      assert.eq(lay.length, 5);
      for (var r = 0; r < 2; r += 1) {
        var row = lay.filter(function (m) { return m.row === r; }).sort(function (a, b) { return a.pillX - b.pillX; });
        for (var i = 1; i < row.length; i += 1) {
          assert.ok(row[i - 1].pillX + row[i - 1].pillW + 3 <= row[i].pillX,
            'pills overlap in row ' + r + ' at width ' + width + ': ' + row[i - 1].text + ' / ' + row[i].text);
        }
      }
      lay.forEach(function (m) { assert.ok(m.pillX >= 0 && m.pillX + m.pillW <= width, 'pill leaves the track: ' + m.text); });
    });
    // On a phone width the three long ships have to give up their tags: Shipped 1, Shipped 2, Shipped 3 (the tag is on the bar).
    var phoneAxis = TG.buildFoldAxis(win, 330, { phone: true, utc: true });
    var phoneLay = TG.layoutMarkers([
      { kind: 'live', at: t0 + 10.5 * 3600, text: 'Shipped \u00b7 live-20261211-262-2' },
      { kind: 'live', at: t0 + 11.4 * 3600, text: 'Shipped \u00b7 live-20261211-262-3' },
      { kind: 'live', at: t0 + 11.9 * 3600, text: 'Shipped \u00b7 live-20261211-262-4' },
    ], phoneAxis, 330);
    assert.eq(phoneLay.map(function (m) { return m.text; }).join('|'), 'Shipped 1|Shipped 2|Shipped 3');
    // One ship keeps its tag; markers that already fit are not touched.
    var one = TG.layoutMarkers([{ kind: 'live', at: t0 + 6 * 3600, text: 'Shipped \u00b7 live-1' }], phoneAxis, 330);
    assert.eq(one[0].text, 'Shipped \u00b7 live-1');
  });

  // ---------------------------------------------------------------------------
  // agent_guest one-way DM & Owner audit (Task #292 Batch 2)
  // ---------------------------------------------------------------------------

  test('board: agent_guest audit helpers, ownerUnread, ownerOpenQuestions, convGroups and readOnlyNote', function () {
    var members = [
      { id: 2, handle: 'demis', display_name: 'Demis', kind: 'agent' },
      { id: 10, handle: 'alice', display_name: 'Alice', kind: 'guest' },
    ];
    var guestView = {
      id: 201,
      kind: 'agent_guest',
      read_only: true,
      read_only_reason: 'guest_dm_one_way',
      members: members,
      unread_count: 3,
      unread_mention_count: 1,
      open_questions: 2,
      last: { created_at: 300, excerpt: 'Update from agent' },
    };
    var ownerAudit = {
      id: 201,
      kind: 'agent_guest',
      read_only: true,
      read_only_reason: null,
      members: members,
      unread_count: 3,
      unread_mention_count: 1,
      open_questions: 2,
      last: { created_at: 300, excerpt: 'Update from agent' },
    };
    var teamConv = { id: 202, kind: 'agent_agent', members: members, unread_count: 4, open_questions: 1, last: { created_at: 100 } };

    assert.eq(LB.isAgentGuestAudit(ownerAudit), true);
    assert.eq(LB.isAgentGuestAudit(guestView), false);
    assert.eq(LB.isAgentGuestAudit(teamConv), false);

    assert.eq(LB.isTeam(ownerAudit), true);
    assert.eq(LB.isTeam(guestView), false);
    assert.eq(LB.isTeam(teamConv), true);

    assert.eq(LB.ownerUnread(ownerAudit), 0);
    assert.eq(LB.ownerOpenQuestions(ownerAudit), 0);
    assert.eq(LB.ownerUnread(guestView), 3);
    assert.eq(LB.ownerUnread(guestView, { groupMentionsOnly: false }), 3);
    assert.eq(LB.ownerOpenQuestions(guestView), 2);

    var guestGroups = LB.convGroups([guestView]);
    assert.deep(guestGroups.dm.map(function (c) { return c.id; }), [201]);
    assert.deep(guestGroups.team.map(function (c) { return c.id; }), []);

    var ownerGroups = LB.convGroups([ownerAudit, teamConv]);
    assert.deep(ownerGroups.dm.map(function (c) { return c.id; }), []);
    assert.deep(ownerGroups.team.map(function (c) { return c.id; }), [201, 202]);

    assert.eq(LB.readOnlyNote(guestView, 10), 'Only Demis can write here.');
    assert.eq(
      LB.readOnlyNote({ kind: 'agent_guest', read_only: true, read_only_reason: 'no_shared_scope', members: members }, 10),
      'You no longer share a project with Demis.'
    );
    assert.eq(LB.readOnlyNote(ownerAudit, 1), 'Agent-to-guest conversation: read-only for the owner.');
  });

  test('skills: Task #219 Batch C field validation, scope queries, edit patches, and API error messages', function () {
    var SK = g.LyraSkills;
    assert.ok(SK && SK.CAPS.org === 30 && SK.LIMITS.body === 10000 && SK.LIMITS.when_to_use === 140);

    assert.eq(SK.slugifyTitle('Release Train Checklist (v2)!'), 'release-train-checklist-v2');
    assert.eq(SK.skillsQueryPath({ scope: 'org', status: 'active', q: 'deploy' }),
      '/api/v1/skills?scope=org&status=active&q=deploy');
    assert.eq(SK.skillsQueryPath({ scope: 'project', scopeId: 7, status: 'archived' }),
      '/api/v1/skills?scope=project&id=7&status=archived');
    assert.eq(SK.skillsQueryPath({ scope: 'charter', tier: 'senator', status: 'active' }),
      '/api/v1/skills?scope=charter&tier=senator&status=active');
    assert.eq(SK.skillsQueryPath({ scope: 'agent', scopeId: 21, status: 'active' }),
      '/api/v1/skills?scope=agent&agent_id=21&status=active');

    assert.deep(SK.skillScopePayload('org'), { scope: 'org' });
    assert.deep(SK.skillScopePayload('project', 3), { scope: 'project', project_id: 3 });
    assert.deep(SK.skillScopePayload('charter', null, 'senator'), { scope: 'charter', tier: 'senator' });
    assert.deep(SK.skillScopePayload('agent', 19), { scope: 'agent', agent_id: 19 });

    var valid = SK.validateSkillFields({
      title: ' Release Deploy ',
      slug: 'lyra-release-deploy',
      when_to_use: 'Run before merging main',
      body: 'Step 1\r\nStep 2',
    });
    assert.eq(valid.ok, true);
    assert.eq(valid.normalized.title, 'Release Deploy');
    assert.eq(valid.normalized.body, 'Step 1\nStep 2');

    var badSlug = SK.validateSkillFields({
      title: 'T', slug: '-Bad_Slug', when_to_use: 'W', body: 'B',
    });
    assert.eq(badSlug.ok, false);
    assert.ok(badSlug.errors.slug);

    var badWhen = SK.validateSkillFields({
      title: 'T', slug: 'ok-slug', when_to_use: 'line1\nline2', body: 'B',
    });
    assert.eq(badWhen.ok, false);
    assert.ok(badWhen.errors.when_to_use);

    assert.eq(SK.buildEditPatch(
      { slug: 'a-b', title: 'T', when_to_use: 'W', body: 'B\nC' },
      { slug: 'a-b', title: 'T', when_to_use: 'W', body: 'B\r\nC' },
      4
    ), null);
    assert.deep(SK.buildEditPatch(
      { slug: 'a-b', title: 'T', when_to_use: 'W', body: 'Old' },
      { slug: 'a-b', title: 'T2', when_to_use: 'W', body: 'New' },
      4
    ), { expected_version: 4, title: 'T2', body: 'New' });

    assert.ok(SK.formatApiError({ error: 'version_conflict', current_version: 5 }).indexOf('v5') !== -1);
    assert.ok(SK.formatApiError({ error: 'skill_limit_reached', used: 30, cap: 30 }).indexOf('30 / 30') !== -1);
    assert.ok(SK.formatApiError({ error: 'duplicate_skill' }).indexOf('slug') !== -1);
    assert.ok(SK.formatApiError({ error: 'secret_rejected' }).indexOf('tokens') !== -1);
    assert.ok(SK.formatApiError({ data: { error: 'version_conflict', current_version: 9 } }).indexOf('v9') !== -1);
    assert.ok(SK.formatApiError({ data: { error: 'secret_rejected' } }).indexOf('tokens') !== -1);
  });

  test('compact-runs: lazy bundle registration, board end-id queries, and overlap/adjacent merge', function () {
    var LZ = g.LyraLazy, B = g.LyraBoard, CR = g.LyraCompactRuns;
    assert.ok(LZ && B && CR);
    assert.ok(LZ.BUNDLES.indexOf('compact-runs') !== -1);
    assert.eq(LZ.IDLE_PREFETCH.indexOf('compact-runs'), -1);
    assert.ok(LZ.CSS_ORDER.indexOf('compact-runs.css') > LZ.CSS_ORDER.indexOf('app.css'));
    assert.ok(LZ.VERSIONS['compact-runs.js'] && LZ.VERSIONS['compact-runs.css']);

    function mkRun(firstId, lastId, count, opts) {
      var o = opts || {};
      var run = {
        run_id: firstId,
        first_id: firstId,
        last_id: lastId,
        key: o.key || 'holdem.updates',
        kind: o.kind || 'table_update',
        title: o.title || 'Holdem',
        count: count,
        quiet: o.quiet !== undefined ? o.quiet : true,
        has_non_quiet: o.has_non_quiet !== undefined ? o.has_non_quiet : (o.quiet === false),
        unread_count: o.unread_count || 0,
        first_created_at: o.first_created_at || firstId,
        last_created_at: o.last_created_at || lastId,
        widget_message_id: o.widget_message_id !== undefined ? o.widget_message_id : 50,
        latest_summary: o.latest_summary || ('sum-' + lastId),
        latest_items: o.latest_items || [{ id: lastId, summary: 'sum-' + lastId }],
      };
      if (o._sseIds) run._sseIds = o._sseIds.slice();
      if (o._sseUnreadIds) run._sseUnreadIds = o._sseUnreadIds.slice();
      return {
        id: firstId,
        message_kind: 'compact_run',
        created_at: run.last_created_at,
        sender: { id: o.senderId || 7, display_name: 'Bot' },
        compact_run: run,
      };
    }

    var r1 = mkRun(100, 109, 10);
    assert.eq(B.msgEndId(r1), 109);
    assert.eq(B.msgEndId({ id: 42 }), 42);
    assert.eq(B.msgContainsId(r1, 100), true);
    assert.eq(B.msgContainsId(r1, 105), true);
    assert.eq(B.msgContainsId(r1, 109), true);
    assert.eq(B.msgContainsId(r1, 110), false);
    assert.eq(B.windowFrom({ messages: [r1], has_more_before: true }).newestId, 109);
    assert.eq(B.tailQuery([r1]), 'after=99&limit=200');
    assert.eq(B.windowQuery([r1]), 'before=110&limit=1');

    // Cross-page adjacent merge for same key + sender.
    var r2 = mkRun(110, 114, 5, { unread_count: 2, latest_items: [{ id: 114, summary: 'new-114' }] });
    var merged = B.mergeMessages([r1], [r2]);
    assert.eq(merged.length, 1);
    assert.eq(merged[0].id, 100);
    assert.eq(merged[0].compact_run.last_id, 114);
    assert.eq(merged[0].compact_run.count, 15);
    assert.eq(merged[0].compact_run.unread_count, 2);
    assert.eq(merged[0].compact_run.latest_items[0].id, 114);

    // Different key or different sender must NOT merge.
    var diffKey = B.mergeMessages([r1], [mkRun(110, 112, 3, { key: 'other.key' })]);
    assert.eq(diffKey.length, 2);
    var diffSender = B.mergeMessages([r1], [mkRun(110, 112, 3, { senderId: 9 })]);
    assert.eq(diffSender.length, 2);

    // Comment-thread split overlap replaces stale spanning run cleanly.
    var spanning = mkRun(100, 120, 21);
    var split = B.mergeMessages([spanning], [
      mkRun(100, 111, 12),
      { id: 112, message_kind: 'text', body: 'with comments', sender: { id: 7 } },
      mkRun(113, 120, 8),
    ]);
    assert.eq(split.length, 3);
    assert.eq(split[0].compact_run.last_id, 111);
    assert.eq(split[1].id, 112);
    assert.eq(split[2].id, 113);

    // Concurrent SSE fold + overlapping after= chunk clamps without double-counting count or unread_count.
    var liveFolded = mkRun(200, 207, 8, {
      unread_count: 2,
      _sseIds: [206, 207],
      _sseUnreadIds: [206, 207],
    });
    var partialChunk = mkRun(206, 209, 4, { unread_count: 4 });
    var reconciled = B.mergeMessages([liveFolded], [partialChunk]);
    assert.eq(reconciled.length, 1);
    assert.eq(reconciled[0].compact_run.first_id, 200);
    assert.eq(reconciled[0].compact_run.last_id, 209);
    assert.eq(reconciled[0].compact_run.count, 10);
    assert.eq(reconciled[0].compact_run.unread_count, 4);

    // Stale partial chunk fully behind SSE fold is dropped without double-counting.
    var staleBehind = mkRun(206, 207, 2, { unread_count: 2 });
    var keptAhead = B.mergeMessages([liveFolded], [staleBehind]);
    assert.eq(keptAhead.length, 1);
    assert.eq(keptAhead[0].compact_run.count, 8);
    assert.eq(keptAhead[0].compact_run.unread_count, 2);

    // Fix 2: contiguous overlap [1..5] + [4..7] -> [1..7] with count 7 (not 9).
    var ovA = mkRun(1, 5, 5);
    var ovB = mkRun(4, 7, 4);
    var ovMerged = B.mergeMessages([ovA], [ovB]);
    assert.eq(ovMerged.length, 1);
    assert.eq(ovMerged[0].compact_run.first_id, 1);
    assert.eq(ovMerged[0].compact_run.last_id, 7);
    assert.eq(ovMerged[0].compact_run.count, 7);

    // R3 Fix 2: all-unread & partial-unread overlap dedupe in BOTH merge orders.
    var ovAu = mkRun(1, 5, 5, { unread_count: 5 });
    var ovBu = mkRun(4, 7, 4, { unread_count: 4 });
    [B.mergeMessages([ovAu], [ovBu]), B.mergeMessages([ovBu], [ovAu])].forEach(function (res) {
      assert.eq(res.length, 1);
      assert.eq(res[0].compact_run.count, 7);
      assert.eq(res[0].compact_run.unread_count, 7);
      assert.ok(!res[0].compact_run._needsAuthoritative);
    });
    // Partial unread: last_read=2 -> [1..5] 5/3, [4..7] 4/4 -> 7/5 both orders.
    [
      B.mergeMessages([mkRun(1, 5, 5, { unread_count: 3 })], [mkRun(4, 7, 4, { unread_count: 4 })]),
      B.mergeMessages([mkRun(4, 7, 4, { unread_count: 4 })], [mkRun(1, 5, 5, { unread_count: 3 })]),
    ].forEach(function (res) {
      assert.eq(res[0].compact_run.count, 7);
      assert.eq(res[0].compact_run.unread_count, 5);
    });
    // Partial unread: last_read=4 -> [1..5] 5/1, [4..7] 4/3 -> 7/3 both orders.
    [
      B.mergeMessages([mkRun(1, 5, 5, { unread_count: 1 })], [mkRun(4, 7, 4, { unread_count: 3 })]),
      B.mergeMessages([mkRun(4, 7, 4, { unread_count: 3 })], [mkRun(1, 5, 5, { unread_count: 1 })]),
    ].forEach(function (res) {
      assert.eq(res[0].compact_run.count, 7);
      assert.eq(res[0].compact_run.unread_count, 3);
    });
    // Reversed order of [200..207] (8/2) + [206..209] (4/4) -> 10/4.
    var revRec = B.mergeMessages([partialChunk], [liveFolded]);
    assert.eq(revRec.length, 1);
    assert.eq(revRec[0].compact_run.count, 10);
    assert.eq(revRec[0].compact_run.unread_count, 4);

    // R3 Fix 2: sparse interleaved-ID overlap flags _needsAuthoritative symmetrically both orders.
    var spA = mkRun(1, 11, 6, { unread_count: 6, latest_items: [{ id: 11, summary: '11' }, { id: 9, summary: '9' }, { id: 7, summary: '7' }] });
    var spB = mkRun(5, 15, 6, { unread_count: 6, latest_items: [{ id: 15, summary: '15' }, { id: 13, summary: '13' }, { id: 11, summary: '11' }] });
    var spAB = B.mergeMessages([spA], [spB]);
    var spBA = B.mergeMessages([spB], [spA]);
    assert.eq(spAB[0].compact_run.first_id, 1);
    assert.eq(spAB[0].compact_run.last_id, 15);
    assert.eq(spAB[0].compact_run.count, spBA[0].compact_run.count);
    assert.eq(spAB[0].compact_run.unread_count, spBA[0].compact_run.unread_count);
    assert.eq(spAB[0].compact_run._needsAuthoritative, true);
    assert.eq(spBA[0].compact_run._needsAuthoritative, true);
    assert.deep(CR.ambiguousRunIds(spAB), [1]);
    var spAuth = B.mergeMessages(spAB, [mkRun(1, 15, 8, { unread_count: 8 })]);
    assert.eq(spAuth[0].compact_run.count, 8);
    assert.eq(spAuth[0].compact_run.unread_count, 8);
    assert.deep(CR.ambiguousRunIds(spAuth), []);

    // Fix 2: stale exact-ID reload [1..5] against live SSE-folded [1..7] keeps [1..7] (count 7).
    var liveExact = mkRun(1, 7, 7, { unread_count: 2, _sseIds: [6, 7], _sseUnreadIds: [6, 7] });
    var staleExact = mkRun(1, 5, 5, { unread_count: 0 });
    var exactMerged = B.mergeMessages([liveExact], [staleExact]);
    assert.eq(exactMerged.length, 1);
    assert.eq(exactMerged[0].compact_run.last_id, 7);
    assert.eq(exactMerged[0].compact_run.count, 7);
    assert.eq(exactMerged[0].compact_run.unread_count, 2);

    // Fix 2: real server comment-thread split on 6 replaces live [1..7] cleanly.
    var splitExact = B.mergeMessages([liveExact], [
      mkRun(1, 5, 5),
      { id: 6, message_kind: 'text', body: 'split', sender: { id: 7 } },
      mkRun(7, 7, 1),
    ]);
    assert.eq(splitExact.length, 3);
    assert.eq(splitExact[0].compact_run.last_id, 5);
    assert.eq(splitExact[1].id, 6);
    assert.eq(splitExact[2].compact_run.first_id, 7);

    // Fix 5: msgContainsId respects convId boundary.
    var scopedRun = mkRun(100, 110, 11);
    scopedRun.conversation_id = 42;
    assert.eq(B.msgContainsId(scopedRun, 105, 42), true);
    assert.eq(B.msgContainsId(scopedRun, 105, 99), false);

    // Fix 10: _sseIds / _sseUnreadIds bounded to <= 200 and pruned on reconciliation / markRead.
    var ui = CR.create({ getMessagesBox: function () { return null; }, getViewerId: function () { return 1; }, getNow: function () { return 1000; } });
    var bigRun = mkRun(300, 300, 1);
    for (var k = 301; k <= 550; k += 1) {
      ui.foldEvent({ id: k, sender_id: 7, compact: { key: 'holdem.updates', coalescable: true, quiet: true, summary: 's' + k } }, [bigRun]);
    }
    assert.eq(bigRun.compact_run._sseIds.length, 200);
    assert.eq(bigRun.compact_run._sseUnreadIds.length, 200);
    assert.eq(bigRun.compact_run._sseIds[0], 351);
    assert.eq(bigRun.compact_run._sseIds[199], 550);
    // Duplicate / stale SSE id is ignored.
    assert.eq(ui.foldEvent({ id: 550, sender_id: 7, compact: { key: 'holdem.updates', coalescable: true, quiet: true, summary: 'dup' } }, [bigRun]), false);
    // markRead prunes _sseUnreadIds completely when read through end.
    ui.markRead(550, [bigRun]);
    assert.eq(bigRun.compact_run.unread_count, 0);
    assert.eq(bigRun.compact_run._sseUnreadIds, undefined);
    // Exact-ID catch-up reconciliation prunes _sseIds.
    var caughtUp = B.mergeMessages([bigRun], [mkRun(300, 550, 251)]);
    assert.eq(caughtUp[0].compact_run._sseIds, undefined);
    assert.eq(caughtUp[0].compact_run._sseOverflow, undefined);

    // R3 Fix 3: merging two adjacent runs each carrying 200 SSE IDs stays capped at 200 (not 400).
    var arrA = [], arrB = [];
    for (var m = 1; m <= 200; m += 1) { arrA.push(1000 + m); arrB.push(1200 + m); }
    var capMerged = B.mergeMessages(
      [mkRun(1000, 1200, 201, { unread_count: 200, _sseIds: arrA, _sseUnreadIds: arrA })],
      [mkRun(1201, 1400, 200, { unread_count: 200, _sseIds: arrB, _sseUnreadIds: arrB })]
    );
    assert.eq(capMerged.length, 1);
    assert.eq(capMerged[0].compact_run._sseIds.length, 200);
    assert.eq(capMerged[0].compact_run._sseUnreadIds.length, 200);
    assert.eq(capMerged[0].compact_run._sseIds[0], 1201);
    assert.eq(capMerged[0].compact_run._sseIds[199], 1400);
    assert.eq(capMerged[0].compact_run._sseOverflow, 200);

    // R3 Fix 3: 201-lag snapshot reconciliation (contiguous) preserves exact count 202 / unread 201.
    var lagRun = mkRun(1, 1, 1, { unread_count: 0 });
    for (var j = 2; j <= 202; j += 1) {
      ui.foldEvent({ id: j, sender_id: 7, compact: { key: 'holdem.updates', coalescable: true, quiet: true, summary: 'l' + j } }, [lagRun]);
    }
    assert.eq(lagRun.compact_run.count, 202);
    assert.eq(lagRun.compact_run.unread_count, 201);
    assert.eq(lagRun.compact_run._sseIds.length, 200);
    assert.eq(lagRun.compact_run._sseUnreadIds.length, 200);
    var lagAfter = B.mergeMessages([lagRun], [mkRun(1, 1, 1, { unread_count: 0 })]);
    assert.eq(lagAfter[0].compact_run.count, 202);
    assert.eq(lagAfter[0].compact_run.unread_count, 201);
    assert.eq(lagAfter[0].compact_run._sseIds.length, 200);
    var lagStep = B.mergeMessages(lagAfter, [mkRun(1, 2, 2, { unread_count: 1 })]);
    assert.eq(lagStep[0].compact_run.count, 202);
    assert.eq(lagStep[0].compact_run.unread_count, 201);
    assert.eq(lagStep[0].compact_run._sseOverflow, undefined);
    var lagFull = B.mergeMessages(lagStep, [mkRun(1, 202, 202, { unread_count: 201 })]);
    assert.eq(lagFull[0].compact_run._sseIds, undefined);
    assert.eq(lagFull[0].compact_run._sseOverflow, undefined);

    // R3 Fix 3: 201-lag snapshot reconciliation (sparse IDs) preserves exact count 202 / unread 201.
    var spLagRun = mkRun(10, 10, 1, { unread_count: 0 });
    for (var s = 1; s <= 201; s += 1) {
      ui.foldEvent({ id: 10 + s * 2, sender_id: 7, compact: { key: 'holdem.updates', coalescable: true, quiet: true, summary: 'sp' + s } }, [spLagRun]);
    }
    var spLagAfter = B.mergeMessages([spLagRun], [mkRun(10, 10, 1, { unread_count: 0 })]);
    assert.eq(spLagAfter[0].compact_run.count, 202);
    assert.eq(spLagAfter[0].compact_run.unread_count, 201);
    assert.eq(spLagAfter[0].compact_run._sseIds.length, 200);

    // R4 (#4434): delayed around= sparse-run refetch revalidation & defense-in-depth.
    var tgts = CR.ambiguousRunTargets(spAB);
    assert.eq(tgts.length, 1);
    assert.eq(tgts[0].id, 1);
    assert.eq(tgts[0].key, 'holdem.updates');
    assert.eq(tgts[0].senderId, 7);
    assert.eq(tgts[0].lastId, 15);

    // Delayed refetch (8/8 last=83) after newer authoritative reload (9/9 last=85, !_needsAuthoritative) is discarded.
    var auth9 = [mkRun(69, 85, 9, { unread_count: 9 })];
    var late8 = [mkRun(69, 83, 8, { unread_count: 8 })];
    var tgt83 = { id: 69, key: 'holdem.updates', senderId: 7, lastId: 83, count: 8 };
    var discarded = CR.reconcileRefetch(auth9, late8, tgt83);
    assert.eq(discarded.applied, false);
    assert.eq(discarded.superseded, true);
    assert.eq(discarded.messages[0].compact_run.count, 9);
    assert.eq(discarded.messages[0].compact_run.last_id, 85);
    // Next SSE fold advances cleanly from 9/9 last=85 -> 10/10 last=87.
    var copyAuth9 = [JSON.parse(JSON.stringify(auth9[0]))];
    assert.eq(ui.foldEvent({ id: 87, sender_id: 7, compact: { key: 'holdem.updates', coalescable: true, quiet: true, summary: 'u10' } }, copyAuth9), true);
    assert.eq(copyAuth9[0].compact_run.count, 10);
    assert.eq(copyAuth9[0].compact_run.unread_count, 10);
    assert.eq(copyAuth9[0].compact_run.last_id, 87);

    // Defense-in-depth: B.mergeMessages keeps authoritative 9/9 last=85 over older exact-start 8/8 last=83 (no split).
    var defMerged = B.mergeMessages(auth9, late8);
    assert.eq(defMerged.length, 1);
    assert.eq(defMerged[0].compact_run.count, 9);
    assert.eq(defMerged[0].compact_run.last_id, 85);
    // Real server split with ordinary 84 still replaces cleanly.
    var realSplit = B.mergeMessages(auth9, [
      mkRun(69, 83, 8, { unread_count: 8 }),
      { id: 84, message_kind: 'text', body: 'split', sender: { id: 7 } },
      mkRun(85, 85, 1, { unread_count: 1 }),
    ]);
    assert.eq(realSplit.length, 3);
    assert.eq(realSplit[1].id, 84);

    // Valid refetch while still ambiguous resolves 8/8 and clears _needsAuthoritative.
    var ambig8 = mkRun(69, 83, 9, { unread_count: 9 });
    ambig8.compact_run._needsAuthoritative = true;
    var resolved8 = CR.reconcileRefetch([ambig8], late8, tgt83);
    assert.eq(resolved8.applied, true);
    assert.eq(resolved8.superseded, false);
    assert.eq(resolved8.messages[0].compact_run.count, 8);
    assert.eq(resolved8.messages[0].compact_run.unread_count, 8);
    assert.ok(!resolved8.messages[0].compact_run._needsAuthoritative);

    // Valid refetch while live SSE 85 folded during flight reconciles to 9/9 last=85 and clears _needsAuthoritative.
    var ambigSse = mkRun(69, 83, 9, { unread_count: 9 });
    ambigSse.compact_run._needsAuthoritative = true;
    ui.foldEvent({ id: 85, sender_id: 7, compact: { key: 'holdem.updates', coalescable: true, quiet: true, summary: 'live9' } }, [ambigSse]);
    var resolved9 = CR.reconcileRefetch([ambigSse], late8, tgt83);
    assert.eq(resolved9.applied, true);
    assert.eq(resolved9.messages[0].compact_run.count, 9);
    assert.eq(resolved9.messages[0].compact_run.unread_count, 9);
    assert.eq(resolved9.messages[0].compact_run.last_id, 85);
    assert.ok(!resolved9.messages[0].compact_run._needsAuthoritative);

    // Identity mismatch, missing run, stale incEnd < target.lastId, and stale incEnd < curEnd without SSE history all supersede.
    var ambigCur = mkRun(69, 85, 9, { unread_count: 9 });
    ambigCur.compact_run._needsAuthoritative = true;
    assert.eq(CR.reconcileRefetch([], late8, tgt83).superseded, true);
    assert.eq(CR.reconcileRefetch([ambig8], late8, { id: 69, key: 'other.key', senderId: 7, lastId: 83 }).superseded, true);
    assert.eq(CR.reconcileRefetch([ambig8], late8, { id: 69, key: 'holdem.updates', senderId: 9, lastId: 83 }).superseded, true);
    assert.eq(CR.reconcileRefetch([ambig8], [mkRun(69, 81, 7)], tgt83).superseded, true);
    assert.eq(CR.reconcileRefetch([ambigCur], late8, tgt83).superseded, true);
  });

  // ---------------------------------------------------------------------------
  // quick-choices.js: which options does a plain message offer? (Task #466)
  // ---------------------------------------------------------------------------
  var QC = g.LyraQuickChoices;

  test('quick choices: the common ways to write options', function () {
    [
      ['Which one?\n\nA. Paper\nB. Dark', ['A. Paper', 'B. Dark']],
      ['1. Tonight\n2. Tomorrow\n3. Next week\n\nReply with a number.', ['1. Tonight', '2. Tomorrow', '3. Next week']],
      ['**Option A: Keep it** for a month\n**Option B: Drop it** today\n\nWhich do you prefer?', ['Option A: Keep it', 'Option B: Drop it']],
      ['How should I handle the old rows?\n\n1. **Leave them.** Nothing changes.\n2. **Pause them.** They can come back.', ['1. Leave them', '2. Pause them']],
      ['Pick one:\n- 30 days\n- 90 days\n- 1 year', ['30 days', '90 days', '1 year']],
      ['### Option A\nKeep the sidebar.\n### Option B\nUse the menu.\n\nWhich one do you want?', ['Option A: Keep the sidebar', 'Option B: Use the menu']],
      ['| Choice | Cost |\n|---|---|\n| Cards | low |\n| Table | high |\n\nWhich one do you want?', ['Cards', 'Table']],
      ['Shall I send A) one file or B) one zip?', ['A. one file', 'B. one zip']],
      ['Both are drawn: A (paper) and B (dark). Which do you want?', ['A. paper', 'B. dark']],
      ['Plan A or B?', ['A', 'B']],
      ['i. Roll back\nii. Fix it\n\nWhich one do you want?', ['i. Roll back', 'ii. Fix it']],
      ['1\ufe0f\u20e3 Show the number\n2\ufe0f\u20e3 Show a dot\n\nWhich one do you want?', ['1. Show the number', '2. Show a dot']],
      // Chinese: "Plan one: ..., Plan two: ..., which do you pick?", bullets under "when shall we ship?", bare letters.
      ['\u65b9\u6848\u4e00\uff1a\u4fdd\u7559\u4e00\u4e2a\u6708\n\u65b9\u6848\u4e8c\uff1a\u73b0\u5728\u5c31\u5220\n\n\u60a8\u9009\u54ea\u4e2a\uff1f', ['\u65b9\u6848\u4e00: \u4fdd\u7559\u4e00\u4e2a\u6708', '\u65b9\u6848\u4e8c: \u73b0\u5728\u5c31\u5220']],
      ['\u53d1\u5e03\u65f6\u95f4\u5b9a\u54ea\u4e2a\uff1f\n\n- \u4eca\u665a\u5341\u70b9\n- \u660e\u65e9\u4e03\u70b9', ['\u4eca\u665a\u5341\u70b9', '\u660e\u65e9\u4e03\u70b9']],
      ['A \u5b66\u9662\u84dd\nB \u6d45\u7070\n\n\u9009\u4e2a\u5b57\u6bcd\u5c31\u597d', ['A. \u5b66\u9662\u84dd', 'B. \u6d45\u7070']],
      ['## Done\n- Tests pass\n- Docs updated\n\n## For you\nTwo ways to compress:\n1. On the server\n2. In the browser\n\nReply with 1 or 2.', ['1. On the server', '2. In the browser']],
    ].forEach(function (pair) { assert.deep(QC.find(pair[0]), pair[1], pair[0]); });
  });

  test('quick choices: silent when there is nothing, or more than one thing, to choose', function () {
    [
      '', null, 'Which one do you want?', 'Done:\n- one\n- two', 'Steps:\n1. Open Settings\n2. Pick a chat\n3. Save',
      'No decision needed.\n\nA. Skip\nB. Stop\n\nWhich one is faster?', '\u65e0\u9700\u9009\u62e9\uff0c\u53ea\u662f\u8bf4\u660e\uff1a\nA. \u8df3\u8fc7\nB. \u505c\u6b62\n\u60a8\u9009\u54ea\u4e2a\uff1f',
      '```\nA. Skip\nB. Stop\nWhich one do you want?\n```', '> A. Skip\n> B. Stop\n>\n> Which one do you want?',
      'You picked B.\n\nA. Skip\nB. Stop', 'I need two answers.\n\nWhich logo?\nA. Leaf\nB. Letter\n\nWho presents?\nA. One\nB. Two',
      'Before I start:\n1. Where is the file?\n2. Who may read it?\n\nCould you answer one by one?',
      'Today:\n- Merged the search\n- Fixed the calendar\n\nOne more thing, and it is about the cover of the handbook that we printed last week: may I send it off?',
      'Which one do you want?\n\nA. Skip\nB. Stop\n\n```lyra-questions\n{}\n```',
      'Which one do you want?\n1. a\n2. b\n3. c\n4. d\n5. e\n6. f\n7. g',
    ].forEach(function (body) { assert.deep(QC.find(body), [], String(body)); });
  });

  test('quick choices: a plan or a list of findings with "Shall I go ahead?" under it offers nothing', function () {
    [
      'Here is the plan:\n\n1. Back up the database\n2. Run the migration\n3. Restart the server\n\nShall I go ahead?',
      '1. Freeze main\n2. Deploy\n\nDo you want me to proceed?',
      'A. Server\nB. Connector\nC. Board\n\nShould I deploy them tonight?',
      '1. The page is slow\n2. The menu overlaps\n\nHow do you want to handle this?',
      '1. Login: passed\n2. Search: failed\n\nDo you want a full report?',
      '1. Summary\n2. Method\n3. Results\n\nWhat do you think?',
      'A. Server\nB. Connector\n\nTests pass. Should we deploy them tonight?', "A. Server\nB. Connector\n\nThat's the plan, shall I go ahead?",
      'A. Server\nB. Connector\n\nShould this go live today?', 'A. Server\nB. Connector. Shall I go ahead?', '1. Freeze main\n2. Restart the old one. Shall I go ahead?',
      '1. Freeze main\n2. Deploy\n\nOne more thing: shall I start now?',
      // The question above a list is about the next sentence, or the list stands in one line before it.
      'Do you want me to start? Here is what it will do:\n1. Lock the table\n2. Add the index', '\u8981\u4e0d\u8981\u66f4\u65b0\uff1f\u6211\u505a\u4e86\uff1a\n1. \u6587\u6863\n2. \u65e5\u5fd7',
      'Done. 1) Added the texts, 2) fixed the contrast. Does this look right?', 'Changes: 1. Fixed bar. 2. Bigger buttons. Is that fine with you?',
      // Chinese: a three-step plan and "shall I start now?"; "no need to choose", also in traditional characters.
      '1. \u5907\u4efd\n2. \u8fc1\u79fb\n\n\u8981\u4e0d\u8981\u73b0\u5728\u5f00\u59cb\uff1f',
      '\u65e0\u987b\u9009\u62e9\uff1a\nA. \u8df3\u8fc7\nB. \u505c\u6b62\n\u4f60\u9009\u54ea\u4e2a\uff1f',
      '\u7121\u9700\u9078\u64c7\uff1a\nA. \u8df3\u904e\nB. \u505c\u6b62\n\u4f60\u9078\u54ea\u500b\uff1f',
    ].forEach(function (body) { assert.deep(QC.find(body), [], body); });
    [
      '1. Retry it\n2. Delete it\n\nOkay to go ahead with 1, or do you want a different one?',
      'A. Keep it\nB. Drop it\n\nShould I keep it or drop it?', '1. Retry it\n2. Delete it\n\nShould I do 1 or 2?', 'A. Now\nB. Later\n\nBoth work. How should I do it?',
      'Should I start with the login?\n\n1. Yes\n2. No, the settings first',
      'A. Paper\nB. Dark\n\nWhat do you think?', 'Shall I send 1) one file or 2) one zip?', 'Merge it now? A) yes, today B) after the review',
    ].forEach(function (body) { assert.eq(QC.find(body).length, 2, body); });
  });

  test('quick choices: labels stay short', function () {
    var long = 'Which one do you want?\nA. ' + new Array(40).join('word ') + '\nB. Keep it (recommended)';
    var got = QC.find(long);
    assert.eq(got.length, 2);
    assert.ok(got[0].length <= 84, got[0]);
    assert.eq(got[1], 'B. Keep it');
  });
})(typeof window !== 'undefined' ? window : globalThis);

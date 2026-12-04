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
    assert.eq(S.sanitizeView({ taskStatusFilter: 'cancelled' }).taskStatusFilter, 'cancelled');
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
    assert.eq(B.key('codex'), 'openai');
    assert.eq(B.key('grok'), 'xai');
    assert.eq(B.key(''), 'other');
    assert.eq(B.providerName('openai'), 'OpenAI');
    assert.eq(B.providerName('google'), 'Google');
    assert.eq(B.providerName('deepseek'), 'DeepSeek');
    assert.eq(B.providerName('xai'), 'xAI');
    assert.eq(B.providerName('grok'), 'xAI');
    assert.eq(B.providerName('acme'), 'Acme');
    assert.deep(B.PROVIDERS, ['anthropic', 'openai', 'google', 'gemini', 'moonshot', 'xai']);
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
    var c = L.cleanProgress({ phase: 'working', summary: 's', bullets: [{ text: 'x', status: 'weird' }, { text: '' }, 3] });
    assert.deep(c.bullets, [{ text: 'x', status: 'pending' }]);
    assert.eq(L.cleanProgress({ phase: 'hacking' }), null);
  });

  test('lifecycle: server progress (bullet state, stale flag)', function () {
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

  test('board: project and task chats group, page and count for the owner', function () {
    var convs = [
      { id: 1, kind: 'owner_agent', unread_count: 1, last: { created_at: 10 } },
      { id: 2, kind: 'project', unread_count: 2, last: { created_at: 50 }, members: [] },
      { id: 3, kind: 'task', unread_count: 0, last: null },
      { id: 4, kind: 'task', unread_count: 3, last: { created_at: 60 } },
      { id: 5, kind: 'agent_agent', unread_count: 4, last: { created_at: 70 } },
      { id: 6, kind: 'task', pinned: true, unread_count: 0, last: { created_at: 5 } },
    ];
    for (var i = 7; i < 13; i++) convs.push({ id: i, kind: 'task', unread_count: 0, last: { created_at: i } });
    var g = LB.convGroups(convs, { groupPage: 1 });
    assert.deep(g.group.map(function (c) { return c.id; }), [4, 2, 12, 11, 10], 'newest activity first, five per page');
    assert.eq(g.groupAll.length, 9, 'pinned group chats stay in Pinned');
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
        [20, 21, 22, 23, 24, 25, 26].map(function (c, j) { return { id: 10 + j, status: j % 2 ? 'open' : 'in_review', conversation_id: c }; })) },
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
    var p2 = t.nodes[1];
    assert.deep(p2.tasks.map(function (c) { return c.id; }), [26, 25, 24, 23, 22], 'at most five');
    assert.eq(p2.more, 2, 'two more active tasks');
    assert.eq(t.elsewhere, 4, 'a done task, a cancelled task, a paused project and its task');
    var open = LB.projectTree(convs, projects, { activeId: 20 });
    assert.deep(open.nodes[1].tasks.map(function (c) { return c.id; }), [26, 25, 24, 23, 22, 20], 'the open chat is always listed');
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
    // Selection: draft, then a pending request, then the confirmed one, then what the agent runs, then the first.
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
  });

  test('board: reaction pills group by emoji, mark the viewer and toggle optimistically', function () {
    var UP = LB.QUICK_EMOJI, PARTY = '🎉', EYES = '👀';
    assert.eq(UP, '👍', 'the quick reaction is a thumbs up');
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
    assert.deep(LB.ROLE_TIERS, ['member', 'senator', 'consul', 'owner']);
    assert.deep(LB.ROLE_TIERS.map(LB.tierLabel), ['Member', 'Senator', 'Consul', 'Owner']);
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

  test('board: Stage 5H role policies, limits and an edit that survives live updates', function () {
    var all = LB.rolePolicies([{ role: 'senator', info: 'S', charter: 'Sc', updated_at: 10, updated_by_principal_id: 1 },
      { role: 'bogus', info: 'x' }, { role: '__proto__', info: 'y' }]);
    assert.deep(all.map(function (p) { return p.role; }), ['member', 'senator', 'consul', 'owner'], 'every tier, in ladder order');
    assert.deep([all[0].info, all[0].charter, all[0].updated_at], ['', '', null], 'an unwritten tier is empty, never prefilled');
    assert.deep([all[1].info, all[1].charter, all[1].updated_at, all[1].updated_by_principal_id, all[1].label], ['S', 'Sc', 10, 1, 'Senator']);
    assert.eq(all[0].updated_by_principal_id, null);
    var by = LB.rolePolicies([{ role: 'owner', info: 'O', updated_at: 5, updated_by: { id: 1, kind: 'owner', display_name: 'Owner' } }])[3];
    assert.deep([by.updated_by.display_name, by.updated_by_principal_id], ['Owner', 1], 'updated_by also gives the id');
    assert.eq(LB.rolePolicies([{ role: 'owner', updated_by: 'x' }])[3].updated_by, null, 'a non-object updated_by is ignored');
    var keyed = LB.rolePolicies({ consul: { info: 'C', charter: '' }, owner: { info: 7 } });
    assert.deep([keyed[2].info, keyed[3].info], ['C', ''], 'a keyed map works too; a non-string is ignored');
    assert.eq(LB.rolePolicies(null).length, 4);
    var rocket = '🚀';
    assert.eq(LB.POLICY_MAX, 32768);
    assert.eq(LB.policyProblem(new Array(32769).join(rocket), ''), '', '32768 emoji (65536 UTF-16 units) fit');
    assert.eq(LB.policyProblem('', new Array(32770).join('a')), 'Charter is too long (32769 of 32768 characters).');
    assert.eq(LB.policyProblem(new Array(32770).join('a'), 'ok'), 'Info is too long (32769 of 32768 characters).');
    assert.ok(!LB.policyDirty({ info: '', charter: '' }, { info: '', charter: '' }));
    assert.ok(LB.policyDirty({ info: 'a', charter: '' }, { info: '', charter: '' }));
    assert.ok(!LB.policyDirty({}, null), 'missing text counts as empty');
    var base = { info: 'v1', charter: 'c1', updated_at: 10 };
    var other = { info: 'v2', charter: 'c1', updated_at: 20 };
    var got = LB.policySync({ info: 'v1', charter: 'c1' }, base, other);
    assert.deep([got.draft.info, got.base.updated_at, got.stale], ['v2', 20, false], 'an untouched draft follows the new text');
    got = LB.policySync({ info: 'mine', charter: 'c1' }, base, other);
    assert.deep([got.draft.info, got.base.updated_at, got.stale], ['mine', 10, true], 'an edit is kept and flagged');
    got = LB.policySync({ info: 'mine', charter: 'c1' }, base, Object.assign({}, base));
    assert.deep([got.draft.info, got.stale], ['mine', false], 'an unrelated refresh is not a conflict');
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
    assert.eq(LB.plainExcerpt('Note ```l...'), 'Note', 'short partial fence with dots stripped');
    assert.eq(LB.plainExcerpt('Real block:\n```js\nconst x = 1;\n```\nthen next'), 'Real block: ```js const x = 1; ``` then next',
      'earlier complete code fence is kept intact');
    assert.eq(LB.plainExcerpt('Asking:\n```lyra-questions\n{"title":"Release"}\n```'), 'Asking: [Questions: Release]',
      'full question fence still summarizes cleanly');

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
})(typeof window !== 'undefined' ? window : globalThis);

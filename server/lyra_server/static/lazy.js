// Same-origin bundles and build checks.
(function (root) {
  'use strict';

  var SAFE_REL_RE = /^[A-Za-z0-9_-][A-Za-z0-9_.-]*(?:\/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*$/;

  /* LYRA_ASSET_VERSIONS_START */
  var VERSIONS = {
    "agent-details.css": "72434125",
    "agent-details.js": "498859e4",
    "agent-memory.css": "77fedcaa",
    "agent-memory.js": "268cc770",
    "agent-menu.js": "c45f5798",
    "alert-dialog.js": "dcfc7da9",
    "app.css": "9174482f",
    "app.js": "fce74a54",
    "atrium-runway.js": "4353c9c3",
    "atrium.css": "607d1319",
    "atrium.js": "99bf0302",
    "attachments.css": "9bc84b56",
    "attachments.js": "32ac1beb",
    "avatar-editor.css": "99322f61",
    "avatar-editor.js": "eec6b7fe",
    "avatar.css": "dc1b801d",
    "avatar.js": "90051284",
    "board-extra.js": "de033898",
    "board.js": "d3ebd2d0",
    "brand.js": "fdcb0168",
    "calendar.css": "7939c243",
    "calendar.js": "4e942d38",
    "chat-menus.js": "27458066",
    "chat-swipe.css": "e4d32cdb",
    "chat-swipe.js": "617f176b",
    "chat-tabs-drag.js": "885abe7f",
    "comments.css": "991bb03f",
    "comments.js": "01335a7d",
    "compact-runs.css": "a67be6d6",
    "compact-runs.js": "a7a1b48d",
    "composer-extras.css": "0848fa20",
    "composer-extras.js": "2828c38c",
    "connect-prompt.js": "e7f5d4d7",
    "dm-notice.css": "56ef4937",
    "dm-notice.js": "84cff3a9",
    "editor-shell.css": "c33fd6f6",
    "editor-shell.js": "3bb73596",
    "favicon.svg": "8fdc0856",
    "favorites.css": "cdc71db9",
    "favorites.js": "a56e5c17",
    "federation.css": "bad86e65",
    "federation.js": "854bb9e8",
    "float-shell.css": "6b968a11",
    "float-shell.js": "a3c21cbd",
    "gov-layout.css": "812310b4",
    "guest-admin.js": "27beba35",
    "guest-token.js": "b0558eac",
    "guest.css": "cfeeb606",
    "hash-chips.js": "5c0cfefd",
    "hooks-admin.css": "4c55e2c0",
    "hooks-admin.js": "2c9696f9",
    "imgpop.css": "4a10a64c",
    "imgpop.js": "f78b29dc",
    "lazy-hosts.js": "5d233a89",
    "lifecycle.css": "9e511fdd",
    "lifecycle.js": "452c6988",
    "logo-fullscreen.js": "f6f2a83e",
    "longpress.js": "e36b67c0",
    "markdown.css": "ec7bbcdd",
    "markdown.js": "411875cf",
    "members.css": "b1a8e437",
    "members.js": "429ac23e",
    "memory-citations.js": "1d7ceb65",
    "memory-notebook.js": "03ec737c",
    "message-actions.js": "f66d11a5",
    "message-details.css": "fbe3ace6",
    "message-details.js": "355b6cbe",
    "notifications.js": "45d98449",
    "pins.css": "a360cc39",
    "pins.js": "011c3f21",
    "projects-ui.css": "8d888afd",
    "projects-ui.js": "f7786e4f",
    "provider-roster.css": "c2b8975b",
    "provider-roster.js": "91320299",
    "quick-choices.css": "028eb126",
    "quick-choices.js": "c9907fe9",
    "quick-refs.js": "78bc7ec4",
    "quick-switcher.css": "573b16fe",
    "quick-switcher.js": "6aa5dcdb",
    "reaction-picker.css": "e7874ccd",
    "reaction-picker.js": "2a233820",
    "reactions.css": "45e891cc",
    "reactions.js": "605a66ed",
    "recent-views.js": "8b4f83c1",
    "ref-tips.js": "83e4e7c1",
    "roster-reorder.css": "55b77fd5",
    "roster-reorder.js": "5362b6ab",
    "screen-capsule.js": "a2d2f51e",
    "screen-chalk.js": "b7c964b0",
    "screen-composer.js": "05b41c80",
    "screen-control.css": "dbdaf315",
    "screen-control.js": "7b2822b0",
    "screen-interact.js": "4b3b4d86",
    "screen-live.js": "fff0de38",
    "screen-nav.js": "a5516298",
    "screen-paint.js": "c6fbe20b",
    "screen-pen.js": "e73d0c91",
    "screen-scene.js": "e4362a53",
    "screen-start.js": "dc889d46",
    "screen-view.js": "8e2de932",
    "scroll-spy.js": "1151f4cb",
    "select.js": "9e5ccc42",
    "senate-panel.js": "ecaf72f1",
    "senate.css": "63dd2a3d",
    "senate.js": "9adfd615",
    "shared-drafts.js": "5fe36e0e",
    "signin-controls.js": "2566da0d",
    "signin-prompt.css": "09db02f6",
    "signin-prompt.js": "5a257829",
    "skills.css": "bf0d6ab8",
    "skills.js": "beca2b15",
    "spend.css": "24fc665b",
    "spend.js": "0d9413a6",
    "sse-share.js": "df655ad0",
    "store.js": "51e426c6",
    "task-gantt.css": "a7d5b129",
    "task-gantt.js": "4e1a6a11",
    "task-history.js": "8ff9cee3",
    "task-load.js": "17758bc1",
    "task-timeline.css": "92954deb",
    "task-timeline.js": "0c0bfbbc",
    "task-watchdog.css": "5a07900f",
    "task-watchdog.js": "9e888e12",
    "thread-nav.js": "a07caade",
    "thread-search.css": "adc7d5a4",
    "thread-search.js": "d972dca1",
    "tooltip.js": "a7c1c7c0",
    "touch-selection.js": "b4d32d35",
    "vendor/h5wasm/h5wasm.js": "e47ea4b0",
    "vendor/katex/katex.min.css": "717bc9ae",
    "vendor/katex/katex.min.js": "e6bfe5de",
    "viewport-zoom.css": "be3f0829",
    "viewport-zoom.js": "0a9140c6",
    "wakeups-modal.css": "1d0ddf0b",
    "wakeups-modal.js": "0a7909fb",
    "webapp.css": "433d1a93",
    "webapp.js": "5afa8335",
    "widget-editor.js": "84864bac",
    "widget-files.js": "d5dc9863",
    "widget-hdf5-worker.js": "8d57f9b9",
    "widget-hdf5.js": "e1383114",
    "widget-history-modal.css": "b5d2ecb1",
    "widget-history-modal.js": "ef3f8eb3",
    "widget-p2p.js": "8c528c41",
    "widget-share-ui.css": "90ca1f61",
    "widget-share-ui.js": "36f361ad",
    "widget-share.css": "f81d86c1",
    "widget-share.js": "5cfa5b09",
    "widgets.css": "02e23c68",
    "widgets.js": "8608f822",
    "work-inspector.css": "12dc6131",
    "work-inspector.js": "2bb71308",
    "work-pop.css": "87a1bf4d",
    "work-pop.js": "1143fc0f",
    "worldmap.js": "50f87631"
  };
  /* LYRA_ASSET_VERSIONS_END */

  // Scripts are fetched together, needs run first. A needs list (even empty) means order per bundle, none page-wide.
  var BUNDLES = {
    'chat-menus': {
      css: [],
      needs: ['board-extra.js'],
      js: ['chat-menus.js'],
      check: function () { return !!root.LyraChatMenus; },
    },
    'message-details': {
      css: ['message-details.css'],
      needs: [],
      js: ['message-details.js'],
      check: function () { return !!root.LyraMessageDetails && loadedCss['message-details.css']; },
    },
    'agent-details': {
      css: ['provider-roster.css', 'agent-details.css'],
      needs: ['board-extra.js', 'select.js', 'lazy-hosts.js'],
      js: ['agent-details.js'],
      check: function () { return !!root.LyraAgentDetails && !!root.LyraLazyHosts && loadedCss['provider-roster.css'] && loadedCss['agent-details.css']; },
    },
    'editor-shell': {
      css: ['editor-shell.css'],
      needs: ['select.js'],
      js: ['editor-shell.js'],
      check: function () { return typeof root.openEditor === 'function' && loadedCss['editor-shell.css']; },
    },
    'attachments': {
      css: ['attachments.css'],
      needs: ['board-extra.js'],
      js: ['attachments.js'],
      check: function () { return !!root.LyraFiles; },
    },
    'alert-dialog': {
      css: ['float-shell.css'],
      js: ['alert-dialog.js'],
      check: function () { return !!root.LyraAlertDialog && loadedCss['float-shell.css']; },
    },
    'projects-ui': {
      css: ['editor-shell.css', 'projects-ui.css'],
      needs: ['board-extra.js', 'select.js', 'editor-shell.js', 'lazy-hosts.js'],
      js: ['projects-ui.js'],
      check: function () { return typeof root.paintProjects === 'function' && !!root.LyraLazyHosts && loadedCss['editor-shell.css'] && loadedCss['projects-ui.css']; },
    },
    'avatar-editor': {
      css: ['avatar-editor.css'],
      needs: ['board-extra.js', 'select.js'],
      js: ['avatar-editor.js'],
      check: function () { return typeof root.startAvatarDialog === 'function'; },
    },
    'quick-switcher': {
      css: ['quick-switcher.css'],
      needs: ['board-extra.js'],
      js: ['quick-switcher.js'],
      check: function () { return !!root.LyraQuickSwitcher; },
    },
    'signin-prompt': {
      css: ['signin-prompt.css'],
      needs: ['signin-controls.js'],
      js: ['signin-prompt.js'],
      check: function () { return typeof root.showLoginState === 'function' && loadedCss['signin-prompt.css']; },
    },
    'katex': {
      css: ['vendor/katex/katex.min.css'],
      js: ['vendor/katex/katex.min.js'],
      check: function () { return typeof root.katex !== 'undefined'; },
    },
    'hooks-admin': {
      css: ['hooks-admin.css'],
      needs: ['select.js'],
      js: ['hooks-admin.js'],
      check: function () { return !!root.LyraHooksAdmin; },
    },
    'widget-share-ui': {
      css: ['widget-share-ui.css'],
      needs: ['select.js'],
      js: ['widget-share-ui.js'],
      check: function () { return !!root.LyraWidgetShare && loadedCss['widget-share-ui.css']; },
    },
    'widget-history-modal': {
      css: ['widget-history-modal.css'],
      needs: [],
      js: ['widget-history-modal.js'],
      check: function () { return !!root.LyraWidgetHistory && loadedCss['widget-history-modal.css']; },
    },
    'wakeups-modal': {
      css: ['wakeups-modal.css'],
      needs: [],
      js: ['wakeups-modal.js'],
      check: function () { return !!root.LyraWakeupsModal && loadedCss['wakeups-modal.css']; },
    },
    'guest-admin': {
      css: ['gov-layout.css', 'guest.css'],
      needs: ['board-extra.js', 'select.js'],
      js: ['scroll-spy.js', 'guest-admin.js'],
      check: function () { return !!root.LyraGuestAdmin && loadedCss['gov-layout.css']; },
    },
    'guest-token': {
      css: ['gov-layout.css', 'guest.css'],
      js: ['guest-token.js'],
      check: function () { return !!root.LyraGuestToken && loadedCss['gov-layout.css']; },
    },
    'federation': {
      css: ['composer-extras.css', 'gov-layout.css', 'federation.css', 'thread-search.css'],
      needs: ['board-extra.js', 'lazy-hosts.js'],
      js: ['federation.js'],
      check: function () { return !!root.LyraFederation && !!root.LyraLazyHosts && loadedCss['composer-extras.css'] && loadedCss['gov-layout.css'] && loadedCss['federation.css'] && loadedCss['thread-search.css']; },
    },
    'worldmap': {
      css: [],
      js: ['worldmap.js'],
      check: function () { return !!root.LyraWorldMap; },
    },
    'connect-prompt': {
      css: [],
      js: ['connect-prompt.js'],
      check: function () { return !!root.LyraConnectPrompt; },
    },
    'work-inspector': {
      css: ['work-inspector.css'],
      needs: ['board-extra.js', 'lazy-hosts.js'],
      js: ['work-inspector.js'],
      check: function () { return !!root.LyraWorkInspector && !!root.LyraLazyHosts; },
    },
    'agent-menu': {
      css: [],
      needs: ['lazy-hosts.js'],
      js: ['agent-menu.js'],
      check: function () { return !!root.LyraAgentMenu && !!root.LyraLazyHosts; },
    },
    'agent-memory': {
      css: ['agent-memory.css'],
      needs: ['board-extra.js', 'lazy-hosts.js'],
      js: ['agent-memory.js'],
      check: function () { return !!root.LyraAgentMemory && !!root.LyraLazyHosts; },
    },
    'task-timeline': {
      css: ['task-timeline.css'],
      needs: ['board-extra.js'],
      js: ['task-timeline.js', 'task-history.js'],
      check: function () { return !!root.LyraTaskTimeline && typeof root.renderTaskHistory === 'function'; },
    },
    'task-gantt': {
      css: ['task-gantt.css'],
      js: ['task-gantt.js'],
      check: function () { return !!root.LyraTaskGantt; },
    },
    'memory-notebook': {
      css: ['skills.css'],
      needs: ['board-extra.js'],
      js: ['skills.js', 'memory-notebook.js'],
      check: function () { return !!root.LyraMemoryNotebook && !!root.LyraSkills; },
    },
    'task-load': {
      css: ['members.css'],
      needs: ['board-extra.js', 'select.js', 'editor-shell.js', 'lazy-hosts.js'],
      js: ['task-load.js', 'members.js'],
      check: function () { return typeof root.mountTaskAssignment === 'function' && typeof root.initMemberDrawer === 'function'; },
    },
    'task-watchdog': {
      css: ['task-watchdog.css'],
      needs: ['select.js'],
      js: ['task-watchdog.js'],
      check: function () { return !!root.LyraTaskWatchdog; },
    },
    'members': {
      css: ['members.css'],
      needs: ['board-extra.js', 'select.js', 'editor-shell.js', 'lazy-hosts.js'],
      js: ['task-load.js', 'members.js'],
      check: function () { return typeof root.initMemberDrawer === 'function' && typeof root.mountTaskAssignment === 'function'; },
    },
    'imgpop': {
      css: ['imgpop.css'],
      js: ['imgpop.js'],
      check: function () { return !!root.LyraImgPop; },
    },
    'comments': {
      css: ['float-shell.css', 'comments.css'],
      needs: ['lazy-hosts.js'],
      js: ['float-shell.js', 'comments.js'],
      check: function () { return !!root.LyraComments && !!root.LyraLazyHosts; },
    },
    'widgets': {
      css: ['widgets.css'],
      needs: ['select.js', 'lazy-hosts.js'],
      js: ['widgets.js'],
      check: function () { return !!root.LyraWidgets && !!root.LyraLazyHosts; },
    },
    'widget-files': {
      css: [],
      js: ['widget-files.js'],
      check: function () { return !!root.LyraWidgetFiles; },
    },
    'widget-hdf5': {
      css: [],
      js: ['widget-hdf5.js'],
      check: function () { return !!root.LyraWidgetHdf5; },
    },
    'widget-p2p': {
      css: [],
      js: ['widget-p2p.js'],
      check: function () { return !!root.LyraWidgetP2P; },
    },
    'memory-citations': {
      css: [],
      js: ['memory-citations.js'],
      check: function () { return typeof root.refreshMemoryCitations === 'function'; },
    },
    'pins': {
      css: ['pins.css'],
      needs: ['lazy-hosts.js'],
      js: ['pins.js'],
      check: function () { return !!root.LyraPins && !!root.LyraLazyHosts && loadedCss['pins.css']; },
    },
    'sse-share': {
      css: [],
      js: ['sse-share.js'],
      check: function () { return !!root.LyraSseShare; },
    },
    'quick-refs': {
      css: ['composer-extras.css', 'quick-switcher.css'],
      js: ['quick-refs.js'],
      check: function () { return !!root.LyraQuickRefs && loadedCss['composer-extras.css']; },
    },
    'longpress': {
      css: [],
      js: ['longpress.js'],
      check: function () { return !!root.LyraLongPress; },
    },
    'chat-swipe': {
      css: ['chat-swipe.css'],
      js: ['chat-swipe.js'],
      check: function () { return !!root.LyraChatSwipe; },
    },
    'senate': {
      css: ['gov-layout.css', 'provider-roster.css', 'senate.css', 'spend.css'],
      needs: ['board-extra.js', 'select.js', 'lazy-hosts.js'],
      js: ['scroll-spy.js', 'senate-panel.js', 'senate.js', 'spend.js'],
      check: function () { return !!root.LyraSenate && !!root.LyraLazyHosts && loadedCss['gov-layout.css'] && loadedCss['provider-roster.css']; },
    },
    'roster-reorder': {
      css: ['roster-reorder.css'],
      needs: ['board-extra.js'],
      js: ['roster-reorder.js'],
      check: function () { return !!root.LyraRosterReorder && loadedCss['roster-reorder.css']; },
    },
    'viewport-zoom': {
      css: ['viewport-zoom.css'],
      js: ['viewport-zoom.js'],
      check: function () { return !!root.LyraViewportZoom; },
    },
    'work-pop': {
      css: ['work-pop.css'],
      js: ['work-pop.js'],
      check: function () { return !!root.LyraWorkPop; },
    },
    'screen-start': {
      css: [],
      needs: ['select.js'],
      js: ['screen-start.js'],
      check: function () { return !!root.LyraScreenStart; },
    },
    'screen-control': {
      css: ['screen-control.css'],
      needs: ['screen-nav.js', 'screen-composer.js'],
      js: ['screen-control.js'],
      check: function () { return !!root.LyraScreen && loadedCss['screen-control.css']; },
    },
    'screen-live': {
      css: ['screen-control.css'],
      needs: ['screen-nav.js', 'screen-composer.js', 'screen-capsule.js'],
      js: ['screen-live.js'],
      check: function () { return !!root.LyraScreen && loadedCss['screen-control.css']; },
    },
    'screen-pen': {
      css: [],
      needs: ['screen-paint.js'],
      js: ['screen-pen.js'],
      check: function () { return !!root.LyraScreenPen && !!root.LyraScreenPaint; },
    },
    'screen-view': {
      css: [],
      needs: ['screen-paint.js'],
      js: ['screen-view.js'],
      check: function () { return !!root.LyraScreenView && !!root.LyraScreenPaint; },
    },
    'screen-draw': {
      css: [],
      needs: ['screen-scene.js'],
      js: ['screen-chalk.js'],
      check: function () { return !!root.LyraScreenChalk; },
    },
    'screen-interact': {
      css: ['screen-control.css'],
      needs: ['screen-scene.js'],
      js: ['screen-interact.js'],
      check: function () { return !!root.LyraScreenInteract && loadedCss['screen-control.css']; },
    },
    'calendar': {
      css: ['calendar.css'],
      needs: ['select.js'],
      js: ['calendar.js'],
      check: function () { return !!root.LyraCalendar && loadedCss['calendar.css']; },
    },
    'atrium': {
      css: ['atrium.css'],
      js: ['atrium.js'],
      check: function () { return !!root.LyraAtrium; },
    },
    'atrium-runway': {
      css: [],
      js: ['atrium-runway.js'],
      check: function () { return !!root.LyraRunway; },
    },
    'widget-editor': {
      css: [],
      needs: ['select.js'],
      js: ['widget-editor.js'],
      check: function () { return !!root.LyraWidgetEditor; },
    },
    'reaction-picker': {
      css: ['reaction-picker.css'],
      js: ['reaction-picker.js'],
      check: function () { return !!root.LyraReactionPicker; },
    },
    'compact-runs': {
      css: ['compact-runs.css'],
      js: ['compact-runs.js'],
      check: function () { return !!root.LyraCompactRuns; },
    },
    'quick-choices': {
      css: ['quick-choices.css'],
      js: ['quick-choices.js'],
      check: function () { return !!root.LyraQuickChoices; },
    },
    'touch-selection': {
      css: [],
      needs: [],
      js: ['touch-selection.js'],
      check: function () { return !!root.LyraTouchSelection; },
    },
    'ref-tips': {
      css: [],
      needs: [],
      js: ['ref-tips.js'],
      check: function () { return !!root.LyraRefTips; },
    },
    'notifications': {
      css: [],
      needs: ['board-extra.js'],
      js: ['notifications.js'],
      check: function () { return !!root.LyraNotifications; },
    },
    'thread-search': {
      css: ['thread-search.css'],
      needs: ['board-extra.js'],
      js: ['thread-search.js'],
      check: function () { return !!root.LyraThreadSearch && loadedCss['thread-search.css']; },
    },
    'chat-tabs-drag': {
      css: [],
      needs: [],
      js: ['chat-tabs-drag.js'],
      check: function () { return !!root.LyraChatTabsDrag; },
    },
    'dm-notice': {
      css: ['dm-notice.css'],
      needs: [],
      js: ['dm-notice.js'],
      check: function () { return !!root.LyraDmNotice && loadedCss['dm-notice.css']; },
    },
    'favorites': {
      css: ['favorites.css'],
      needs: ['board-extra.js', 'lazy-hosts.js'],
      js: ['favorites.js'],
      check: function () { return typeof root.LyraFavorites === 'function' && !!root.LyraLazyHosts && loadedCss['favorites.css']; },
    },
    'tooltip': {
      css: [],
      needs: [],
      js: ['tooltip.js'],
      check: function () { return !!root.LyraTooltip; },
    },
    'hash-chips': {
      css: [],
      needs: [],
      js: ['hash-chips.js'],
      check: function () { return !!root.LyraHashChips; },
    },
    'logo-fullscreen': {
      css: [],
      needs: [],
      js: ['logo-fullscreen.js'],
      check: function () { return !!root.LyraLogoFullscreen; },
    },
    'thread-nav': {
      css: [],
      needs: ['lazy-hosts.js'],
      js: ['thread-nav.js'],
      check: function () { return !!root.LyraThreadNav && !!root.LyraLazyHosts; },
    },
    'composer-extras': {
      css: ['composer-extras.css'],
      needs: [],
      js: ['composer-extras.js'],
      check: function () { return !!root.LyraComposerExtras && loadedCss['composer-extras.css']; },
    },
    'message-actions': {
      css: [],
      needs: [],
      js: ['message-actions.js'],
      check: function () { return !!root.LyraMessageActions; },
    },
    'lazy-hosts': {
      css: [],
      needs: [],
      js: ['lazy-hosts.js'],
      check: function () { return !!root.LyraLazyHosts; },
    },
    'provider-roster': {
      css: ['provider-roster.css'],
      needs: ['lazy-hosts.js'],
      js: ['provider-roster.js'],
      check: function () { return !!root.LyraProviderRoster && !!root.LyraLazyHosts && loadedCss['provider-roster.css']; },
    },
  };

  var IDLE_PREFETCH = ['chat-menus', 'members', 'editor-shell', 'imgpop', 'comments', 'memory-citations', 'pins', 'roster-reorder', 'viewport-zoom', 'work-pop', 'quick-switcher', 'message-details', 'agent-details', 'thread-search', 'ref-tips', 'notifications', 'chat-tabs-drag', 'dm-notice', 'tooltip', 'hash-chips', 'thread-nav', 'composer-extras', 'message-actions', 'provider-roster'];

  var CSS_ORDER = [
    'vendor/katex/katex.min.css',
    'markdown.css',
    'imgpop.css',
    'avatar.css',
    'lifecycle.css',
    'work-pop.css',
    'reactions.css',
    'app.css', 'composer-extras.css', 'editor-shell.css', 'gov-layout.css', 'provider-roster.css', 'roster-reorder.css', 'signin-prompt.css', 'thread-search.css', 'agent-details.css', 'projects-ui.css', 'pins.css', 'dm-notice.css',
    'message-details.css', 'attachments.css',
    'favorites.css',
    'avatar-editor.css',
    'quick-switcher.css',
    'chat-swipe.css',
    'guest.css',
    'federation.css',
    'members.css',
    'task-watchdog.css',
    'work-inspector.css',
    'agent-memory.css',
    'skills.css',
    'hooks-admin.css',
    'wakeups-modal.css',
    'widget-share-ui.css',
    'widget-history-modal.css',
    'float-shell.css', 'comments.css',
    'widgets.css',
    'compact-runs.css',
    'atrium.css',
    'screen-control.css',
    'calendar.css',
    'task-timeline.css',
    'task-gantt.css',
    'senate.css',
    'spend.css',
    'viewport-zoom.css',
    'reaction-picker.css',
    'quick-choices.css',
  ];

  var inflightCss = {};
  var inflightJs = {};
  var loadedCss = {};
  var loadedJs = {};
  var bootBuild = null;
  var serverBuild = null;
  var skewed = false;
  var skewListeners = [];
  var headProbe = null;
  var myLazyVersion = null;

  function detectSelfVersion() {
    try {
      var cs = root.document && root.document.currentScript;
      var src = cs && cs.getAttribute ? cs.getAttribute('src') : '';
      var m = src && src.match(/[?&]v=([0-9a-f]{8})(?:&|$)/);
      if (m) myLazyVersion = m[1];
    } catch (_e) { /* ignore */ }
  }
  detectSelfVersion();

  function makeError(code, message) {
    var err = new Error(message);
    err.code = code;
    return err;
  }

  function isSafeRel(rel) {
    if (typeof rel !== 'string' || !SAFE_REL_RE.test(rel)) return false;
    var parts = rel.split('/');
    for (var i = 0; i < parts.length; i++) {
      if (parts[i] === '.' || parts[i] === '..') return false;
    }
    return true;
  }

  function assetUrl(rel, versions) {
    if (!isSafeRel(rel)) {
      throw makeError('invalid_asset', 'Unsafe static asset path: ' + String(rel));
    }
    var map = versions || VERSIONS;
    var v = map && Object.prototype.hasOwnProperty.call(map, rel) ? map[rel] : null;
    return '/static/' + rel + (v ? '?v=' + v : '');
  }

  function stripQuery(url) {
    if (typeof url !== 'string') return '';
    var q = url.indexOf('?');
    return q === -1 ? url : url.slice(0, q);
  }

  function isSaveData(nav) {
    var n = nav || (typeof root.navigator !== 'undefined' ? root.navigator : null);
    return !!(n && n.connection && n.connection.saveData === true);
  }

  function revealSkewBanner() {
    try {
      var doc = root.document;
      if (!doc) return;
      var b = doc.getElementById('build-skew-banner');
      if (b) b.hidden = false;
      var main = doc.getElementById('main');
      if (main && main.hidden && b) {
        var login = doc.getElementById('login');
        if (login && !login.hidden && b.parentNode !== login) login.insertBefore(b, login.firstChild);
      }
    } catch (_e) { /* ignore */ }
  }

  function notifySkew() {
    revealSkewBanner();
    var info = { bootBuild: bootBuild, serverBuild: serverBuild };
    for (var i = 0; i < skewListeners.length; i++) {
      try { skewListeners[i](info); } catch (_e) { /* ignore listener errors */ }
    }
  }

  function observeBuild(value) {
    if (typeof value !== 'string') return skewed;
    var clean = value.trim();
    if (!clean) return skewed;
    if (bootBuild === null) {
      bootBuild = clean;
      serverBuild = clean;
      return false;
    }
    if (clean !== bootBuild) {
      serverBuild = clean;
      var first = !skewed;
      skewed = true;
      if (first) notifySkew();
    }
    return skewed;
  }

  function onSkew(fn) {
    if (typeof fn !== 'function') return function () {};
    skewListeners.push(fn);
    if (skewed) {
      try { fn({ bootBuild: bootBuild, serverBuild: serverBuild }); } catch (_e) { /* ignore */ }
    }
    return function () {
      var idx = skewListeners.indexOf(fn);
      if (idx >= 0) skewListeners.splice(idx, 1);
    };
  }

  function findExistingLink(doc, basePath) {
    var links = doc.querySelectorAll('link[rel="stylesheet"]');
    for (var i = 0; i < links.length; i++) {
      var href = links[i].getAttribute('href') || '';
      if (stripQuery(href) === basePath || stripQuery(href).endsWith(basePath)) return links[i];
    }
    return null;
  }

  function findExistingScript(doc, basePath) {
    var scripts = doc.querySelectorAll('script[src]');
    for (var i = 0; i < scripts.length; i++) {
      var src = scripts[i].getAttribute('src') || '';
      if (stripQuery(src) === basePath || stripQuery(src).endsWith(basePath)) return scripts[i];
    }
    return null;
  }

  function checkBuildViaHead(opts) {
    if (skewed) {
      notifySkew();
      return Promise.resolve('version_skew');
    }
    var customFetch = opts && typeof opts.fetch === 'function' ? opts.fetch : null;
    if (!customFetch && headProbe) return headProbe;
    var fetcher = customFetch || (typeof root.fetch === 'function' ? function (u, o) { return root.fetch(u, o); } : null);
    if (!fetcher) return Promise.resolve('load_failed');
    var p = fetcher('/', { method: 'HEAD', cache: 'no-store', credentials: 'same-origin' }).then(function (res) {
      if (!customFetch) headProbe = null;
      if (!res || !res.headers || typeof res.headers.get !== 'function') return 'load_failed';
      var b = res.headers.get('X-Lyra-Build');
      if (b && bootBuild !== null) {
        if (observeBuild(b)) return 'version_skew';
        return 'load_failed';
      }
      var lv = res.headers.get('X-Lyra-Lazy-Version');
      if (lv && myLazyVersion && lv.trim() !== myLazyVersion) {
        serverBuild = (b && b.trim()) || lv.trim();
        skewed = true;
        notifySkew();
        return 'version_skew';
      }
      if (b && bootBuild === null) observeBuild(b);
      return 'load_failed';
    }, function () {
      if (!customFetch) headProbe = null;
      return 'load_failed';
    });
    if (!customFetch) headProbe = p;
    return p;
  }

  function isStaticResourceTarget(el) {
    if (!el || !el.tagName) return false;
    var tag = el.tagName.toUpperCase();
    var raw = '';
    if (tag === 'SCRIPT') raw = el.getAttribute ? (el.getAttribute('src') || '') : '';
    else if (tag === 'LINK' && String(el.rel || '').toLowerCase() === 'stylesheet') {
      raw = el.getAttribute ? (el.getAttribute('href') || '') : '';
    } else return false;
    return raw.indexOf('/static/') === 0;
  }

  if (typeof root.document !== 'undefined' && root.document && typeof root.document.addEventListener === 'function') {
    root.document.addEventListener('error', function (ev) {
      var target = ev && ev.target;
      if (!isStaticResourceTarget(target)) return;
      if (target.dataset && target.dataset.lyraLazyManaged === '1') return;
      checkBuildViaHead();
    }, true);
  }

  function relFromHref(href) {
    var clean = stripQuery(href || '');
    var idx = clean.indexOf('/static/');
    return idx >= 0 ? clean.slice(idx + 8) : '';
  }

  function insertStyleLink(d, rel, link) {
    var slot = CSS_ORDER.indexOf(rel);
    if (slot >= 0 && typeof d.head.insertBefore === 'function' && typeof d.head.querySelectorAll === 'function') {
      var links = d.head.querySelectorAll('link[rel="stylesheet"]');
      for (var i = 0; i < links.length; i++) {
        var other = CSS_ORDER.indexOf(relFromHref(links[i].getAttribute ? links[i].getAttribute('href') : links[i].href));
        if (other > slot && links[i].parentNode === d.head) {
          d.head.insertBefore(link, links[i]);
          return;
        }
      }
    }
    d.head.appendChild(link);
  }

  function loadStyle(rel, doc, opts) {
    var d = doc || root.document;
    var url = assetUrl(rel);
    if (loadedCss[rel]) return Promise.resolve(url);
    if (inflightCss[rel]) return inflightCss[rel];
    if (!d || !d.head) return Promise.reject(makeError('no_document', 'Document unavailable'));
    var existingLink = findExistingLink(d, '/static/' + rel);
    if (existingLink && (!existingLink.dataset || existingLink.dataset.lyraLazyPending !== '1')) {
      loadedCss[rel] = true;
      return Promise.resolve(url);
    }
    inflightCss[rel] = new Promise(function (resolve, reject) {
      var link = d.createElement('link');
      link.rel = 'stylesheet';
      link.href = url;
      link.dataset.lyraLazyManaged = '1';
      link.dataset.lyraLazyPending = '1';
      link.addEventListener('load', function () {
        delete link.dataset.lyraLazyPending;
        loadedCss[rel] = true;
        delete inflightCss[rel];
        resolve(url);
      }, { once: true });
      link.addEventListener('error', function () {
        delete inflightCss[rel];
        if (link.parentNode) link.parentNode.removeChild(link);
        checkBuildViaHead(opts).then(function (kind) {
          if (kind === 'version_skew') reject(makeError('version_skew', 'Lyra was updated. Reload to continue.'));
          else reject(makeError('load_failed', 'Failed to load stylesheet: ' + rel));
        });
      }, { once: true });
      insertStyleLink(d, rel, link);
    });
    return inflightCss[rel];
  }

  function loadScript(rel, doc, opts, free) {
    var d = doc || root.document;
    var url = assetUrl(rel);
    if (loadedJs[rel]) return Promise.resolve(url);
    if (inflightJs[rel]) return inflightJs[rel];
    if (!d || !d.head) return Promise.reject(makeError('no_document', 'Document unavailable'));
    var existing = findExistingScript(d, '/static/' + rel);
    if (existing && existing.dataset && existing.dataset.lyraLazyLoaded === '1') {
      loadedJs[rel] = true;
      return Promise.resolve(url);
    }
    inflightJs[rel] = new Promise(function (resolve, reject) {
      var script = d.createElement('script');
      script.src = url;
      script.async = !!free;
      script.dataset.lyraLazyManaged = '1';
      script.addEventListener('load', function () {
        script.dataset.lyraLazyLoaded = '1';
        loadedJs[rel] = true;
        delete inflightJs[rel];
        resolve(url);
      }, { once: true });
      script.addEventListener('error', function () {
        delete inflightJs[rel];
        if (script.parentNode) script.parentNode.removeChild(script);
        checkBuildViaHead(opts).then(function (kind) {
          if (kind === 'version_skew') reject(makeError('version_skew', 'Lyra was updated. Reload to continue.'));
          else reject(makeError('load_failed', 'Failed to load script: ' + rel));
        });
      }, { once: true });
      d.head.appendChild(script);
    });
    return inflightJs[rel];
  }

  function preloadScript(rel, doc) {
    if (!doc || !doc.head || loadedJs[rel] || inflightJs[rel]) return;
    var link = doc.createElement('link');
    link.rel = 'preload';
    link.as = 'script';
    link.href = assetUrl(rel);
    doc.head.appendChild(link);
  }

  function load(name, opts) {
    var bundle = BUNDLES[name];
    if (!bundle) return Promise.reject(makeError('unknown_bundle', 'Unknown lazy bundle: ' + String(name)));
    var doc = opts && opts.document ? opts.document : root.document;
    var alreadyReady = !(opts && opts.force) && typeof bundle.check === 'function' && bundle.check();
    var allCssReady = bundle.css.every(function (rel) {
      if (inflightCss[rel]) return false;
      if (loadedCss[rel]) return true;
      var el = doc && findExistingLink(doc, '/static/' + rel);
      return !!(el && (!el.dataset || el.dataset.lyraLazyPending !== '1'));
    });
    if (alreadyReady && allCssReady) return Promise.resolve(name);
    if (skewed) {
      notifySkew();
      return Promise.reject(makeError('version_skew', 'Lyra was updated. Reload to continue.'));
    }
    var tasks = [];
    for (var i = 0; i < bundle.css.length; i++) {
      tasks.push(loadStyle(bundle.css[i], doc, opts));
    }
    if (!alreadyReady && bundle.js.length) {
      var free = !!bundle.needs;
      var needs = (bundle.needs || []).filter(function (rel) { return !loadedJs[rel]; });
      if (needs.length) bundle.js.forEach(function (rel) { preloadScript(rel, doc); });
      var jsChain = needs.length
        ? Promise.all(needs.map(function (rel) { return loadScript(rel, doc, opts, free); }))
        : loadScript(bundle.js[0], doc, opts, free);
      for (var j = needs.length ? 0 : 1; j < bundle.js.length; j++) {
        (function (rel) {
          jsChain = jsChain.then(function () { return loadScript(rel, doc, opts, free); });
        })(bundle.js[j]);
      }
      tasks.push(jsChain);
    }
    return Promise.all(tasks).then(function () { return name; });
  }

  function isLoaded(name) {
    var bundle = BUNDLES[name];
    if (!bundle) return false;
    return typeof bundle.check === 'function' && !!bundle.check();
  }

  function resetState() {
    inflightCss = {};
    inflightJs = {};
    loadedCss = {};
    loadedJs = {};
    bootBuild = null;
    serverBuild = null;
    skewed = false;
    skewListeners = [];
    headProbe = null;
  }

  root.LyraLazy = {
    VERSIONS: Object.assign({}, VERSIONS),
    BUNDLES: Object.keys(BUNDLES),
    CSS_ORDER: CSS_ORDER.slice(),
    IDLE_PREFETCH: IDLE_PREFETCH.slice(),
    isSafeRel: isSafeRel,
    assetUrl: assetUrl,
    isSaveData: isSaveData,
    observeBuild: observeBuild,
    onSkew: onSkew,
    isSkewed: function () { return skewed; },
    getBuild: function () { return { bootBuild: bootBuild, serverBuild: serverBuild }; },
    isLoaded: isLoaded,
    load: load,
    loadCss: function (rel, opts) { return loadStyle(rel, opts && opts.document ? opts.document : root.document, opts); },
    _resetForTest: resetState,
  };
})(typeof window !== 'undefined' ? window : globalThis);

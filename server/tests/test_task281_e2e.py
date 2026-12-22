"""Browser coverage for Task #281 Batch B: API spend in each pool's own currency.

Synthetic pools in US dollars, Chinese yuan (switched from USD earlier today), Japanese yen and Kuwaiti dinars, with
synthetic rate cards (not real prices). Pool cards show the server's amount text in the pool currency and a soft cap bar in
it; a warning (a turn that reported no usage) takes its own line and is never cut off. The Spend Sheet keeps each currency
on its own line, shows unknown token counts as "—" (a measured zero stays 0), names seats whose usage is missing, shows the
pool currency and its history, rate cards per currency, the cap and the earlier interval of this month, signed adjustments
and reconciliation in the currency of its period, and changes the currency now or at a future UTC time. The Senate keeps
per-currency subtotals apart, and its period cells wrap two per line on a phone. Viewports: 1440x900 and 390x844, light and
dark.
"""
import os
import re
from pathlib import Path
import sys
import time
import unittest

HERE = Path(__file__).resolve().parent
for p in (HERE, HERE / 'js'):
  if str(p) not in sys.path:
    sys.path.insert(0, str(p))
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import Http, QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402

SHOTS = os.environ.get('LYRA_TASK281_SHOTS')
KEYS = {'anthropic': 'a' * 32, 'deepseek': 'd' * 32, 'moonshot': 'e' * 32, 'qwen': 'f' * 32}
DASH = '\u2014'
SECTION = "[...document.querySelectorAll('#spend-dialog .sp-sec')].find((s) => s.querySelector('h3').firstChild.textContent === %r)"


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task281CurrencyE2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click
  board_key = staticmethod(board_e2e.WiredBoardTests.board_key)

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    b = self.board = SeededBoard()
    self.addCleanup(b.close)
    self.proxy = QAProxy(b)
    self.addCleanup(self.proxy.close)
    seats = [('atlas', 'Atlas', 'anthropic', 'claude-sonnet-5-5'), ('kun', 'K’un', 'deepseek', 'deepseek-chat'),
             ('peng', 'P’eng', 'deepseek', 'deepseek-chat'), ('mika', 'Mika', 'moonshot', 'kimi-k3'),
             ('qadi', 'Qadi', 'qwen', 'qwen3-max')]
    for handle, name, provider, model in seats:
      inv = b.owner.call('POST', '/api/v1/admin/invites', {'display_name': name, 'handle': handle})
      a = Http(b.base)
      j = a.call('POST', '/api/v1/join', {
        'invite_code': inv['code'], 'client_key': f'qa-{handle}-client-key-0123', 'handle': handle, 'host': 'studio',
        'provider': provider, 'runtime': 'claude', 'connector': 'legatus', 'address': f'{provider}://studio/{handle}',
        'modes': ['queue', 'jump'], 'capabilities': {'images': True}})
      a.token, a.pid, a.handle = j['token'], j['principal']['id'], handle
      b.agents[handle], b.ids[handle] = a, a.pid
      a.call('POST', '/api/v1/checkin', {
        'instance_id': f'qa-{handle}', 'modes': ['queue', 'jump'], 'connector': 'legatus', 'runtime': 'claude',
        'capabilities': {'images': True, 'usage_ledger': True}, 'status': {'model': model, 'busy': False}, 'host_metrics': {},
        'billing_mode': 'api', 'api_account': {'provider': provider, 'key': KEYS[provider]}})
    pools = {p['provider']: p['id'] for p in b.owner.call('GET', '/api/v1/board')['pools'] if p.get('pool_kind') == 'api'}
    self.pa, self.pd, self.pm, self.pq = pools['anthropic'], pools['deepseek'], pools['moonshot'], pools['qwen']
    now = self.t0 = time.time()
    own = b.owner
    card = lambda **kw: own.call('POST', '/api/v1/billing/prices', {'effective_from': now - 7200, **kw})
    card(currency='USD', provider='deepseek', model='deepseek-chat', input_mtok='0.27', output_mtok='1.10', cache_read_mtok='0.07')
    card(currency='CNY', provider='deepseek', model='deepseek-chat', pool_id=self.pd, input_mtok='2', output_mtok='8',
         cache_read_mtok='0.5', note='synthetic')
    card(currency='JPY', provider='moonshot', model='kimi-k3', pool_id=self.pm, input_mtok='60', output_mtok='250')
    card(currency='KWD', provider='qwen', model='qwen3-max', pool_id=self.pq, input_mtok='0.12', output_mtok='0.48')
    # Switches are never backdated, so the server clock steps back to schedule them: Moonshot and Qwen settle in JPY
    # and KWD, and DeepSeek moves from USD to CNY a few minutes ago, after one USD turn.
    real = b.app.now
    b.app.now = lambda: now - 3000
    try:
      for code, pid in (('JPY', self.pm), ('KWD', self.pq)):
        own.call('POST', f'/api/v1/billing/pools/{pid}/currency', {'currency': code, 'effective_from': now - 2000, 'reason': 'synthetic'})
      own.call('POST', f'/api/v1/billing/pools/{self.pd}/currency', {'currency': 'CNY', 'effective_from': now - 300,
                                                                    'reason': 'Billed in yuan from today'})
    finally:
      b.app.now = real
    row = lambda turn, model, at, **kw: {'turn_id': turn, 'line_no': 0, 'model': model, 'finished_at': at, **kw}
    b.agents['kun'].call('POST', '/api/v1/usage/turns', {'rows': [
      row('k0', 'deepseek-chat', now - 600, input_tokens=400_000, output_tokens=20_000)]})
    b.agents['kun'].call('POST', '/api/v1/usage/turns', {'rows': [
      row('k1', 'deepseek-chat', now - 120, input_tokens=137_000, cache_read_tokens=103_000, cache_write_tokens=0,
          output_tokens=52_000)]})
    b.agents['peng'].call('POST', '/api/v1/usage/turns', {'rows': [row('p1', 'deepseek-chat', now - 90, usage_missing=True)]})
    b.agents['atlas'].call('POST', '/api/v1/usage/turns', {'rows': [
      row('a1', 'claude-sonnet-5-5', now - 120, input_tokens=1_000_000, cache_read_tokens=1_000_000, output_tokens=50_000)]})
    b.agents['mika'].call('POST', '/api/v1/usage/turns', {'rows': [
      row('m1', 'kimi-k3', now - 120, input_tokens=5_000_000, output_tokens=450_000)]})
    b.agents['qadi'].call('POST', '/api/v1/usage/turns', {'rows': [
      row('q1', 'qwen3-max', now - 120, input_tokens=800_000, output_tokens=85_000)]})
    month = own.call('GET', f'/api/v1/billing/pools/{self.pd}')['month']
    self.assertEqual(month['currency'], 'CNY')
    self.cap = f"{month['spend_nanos'] / 0.86 / 1e9:.2f}"               # about 86% used: the amber "near" state
    own.call('PATCH', f'/api/v1/billing/pools/{self.pd}', {'currency': 'CNY', 'monthly_cap': self.cap})

  # --- helpers ----------------------------------------------------------------------------------------------------

  def shot(self, c, name):
    if SHOTS:
      Path(SHOTS).mkdir(parents=True, exist_ok=True)
      c.screenshot(Path(SHOTS) / f'{name}.png')

  def page(self, width, height, theme='light'):
    c = Chrome().open_page(width, height, mobile=width < 960)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.navigate(self.proxy.base + '/')
    c.wait_for("document.querySelectorAll('#roster .agent').length >= 5", timeout=15)
    return c

  def by_provider(self, c, width):
    if width < 960:
      self.board_click(c, '.tab[data-tab="agents"]')
      c.wait_for("currentTab() === 'agents'", timeout=5)
    c.eval("document.querySelector('.seg-btn[data-group=\"provider\"]').click()")
    c.wait_for(f"!!document.querySelector('.pool-card[data-pool-id=\"{self.pd}\"] .spend')", timeout=8)

  def open_sheet(self, c, pool, period=None):
    self.board_click(c, f'.pool-card[data-pool-id="{pool}"]')
    c.wait_for("document.getElementById('spend-dialog')?.open && !!document.querySelector('#spend-dialog .sp-tiles')", timeout=10)
    if period:
      self.board_click(c, f'#spend-dialog .sp-tab[data-period="{period}"]')
      c.wait_for(f"document.querySelector('#spend-dialog .sp-tab.is-active')?.dataset.period === '{period}' && "
                 "!!document.querySelector('#spend-dialog .sp-tiles')", timeout=6)

  def section(self, c, title, expr='textContent'):
    return c.eval(f"({SECTION % title})?.{expr}")

  def wait_text(self, c, text, timeout=8):
    c.wait_for(f"document.getElementById('spend-dialog')?.textContent.includes({text!r})", timeout=timeout)

  # --- tests ------------------------------------------------------------------------------------------------------

  def test_pool_cards_show_each_currency_and_a_whole_warning_line(self):
    for width, height in ((1440, 900), (390, 844)):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c = self.page(width, height, theme)
          self.by_provider(c, width)
          cards = c.eval("""(() => Object.fromEntries([...document.querySelectorAll('.pool-card[data-pool-id]')].map((card) => {
            const s = card.querySelector('.spend'), w = card.querySelector('.spend-warn'), cap = card.querySelector('.cap-bar');
            const sr = s && s.firstChild ? (() => { const r = document.createRange(); r.selectNode(s.firstChild); return r.getBoundingClientRect(); })() : null;
            const wr = w && w.getBoundingClientRect(), cr = card.getBoundingClientRect();
            return [card.dataset.poolId, { text: s ? s.firstChild.textContent : null, warn: w ? w.textContent : null,
              warnWhole: w ? w.scrollWidth <= w.clientWidth + 1 && wr.left >= cr.left - 1 && wr.right <= cr.right + 1 && wr.height > 0 : null,
              warnOwnLine: w && sr ? wr.top >= sr.bottom - 1 : null,
              fill: cap ? cap.querySelector('.fill').className : null, tip: cap ? cap.dataset.tip : null,
              fits: card.scrollWidth <= card.clientWidth + 1 }];
          })))()""")
          usd, cny, jpy, kwd = (cards[str(p)] for p in (self.pa, self.pd, self.pm, self.pq))
          self.assertRegex(usd['text'], r'^Today ~US\$\d+\.\d\d · \d[\d.]*[KM] tok$')
          # Today on DeepSeek has its USD turn (before the switch, unless that was yesterday) and its CNY turns: never summed.
          self.assertRegex(cny['text'], r'^Today ~CN¥\d+\.\d\d( · ~US\$\d+\.\d\d)? · \d[\d.]*[KM] tok$')
          self.assertEqual((cny['warn'], cny['warnWhole'], cny['warnOwnLine']), ('1 turn without usage', True, True))
          self.assertEqual(cny['fill'], 'fill warn')
          self.assertIn(f'of CN¥{self.cap} cap', cny['tip'])
          self.assertRegex(jpy['text'], r'^Today ~JP¥[\d,]+ · \d[\d.]*[KM] tok$')
          self.assertRegex(kwd['text'], r'^Today ~KWD \d+\.\d{3} · \d[\d.]*[KM] tok$')
          self.assertTrue(all(v['fits'] for v in cards.values()), cards)
          self.assertTrue(all(v['warn'] is None for k, v in cards.items() if k != str(self.pd)), cards)
          self.shot(c, f'281-pools-{width}-{theme}')
          # A seat's Billing row keeps the warning.
          pid = self.board.ids['peng']
          c.eval(f"openRosterAgent({pid})")
          c.wait_for(f"!!document.querySelector('.agent[data-agent-id=\"{pid}\"] .agent-details')", timeout=5)
          billing = c.eval(f"""[...document.querySelectorAll('.agent[data-agent-id="{pid}"] .agent-details dt')]
            .find((dt) => dt.textContent === 'Billing')?.nextElementSibling.textContent""")
          self.assertEqual(billing, f'DeepSeek API · Today {DASH} · 1 turn without usage')

  def test_sheet_keeps_currencies_apart_and_names_missing_usage(self):
    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (390, 844, 'light'), (390, 844, 'dark')):
      with self.subTest(width=width, theme=theme):
        c = self.page(width, height, theme)
        self.by_provider(c, width)
        self.open_sheet(c, self.pd, 'month')
        got = c.eval("""(() => {
          const d = document.getElementById('spend-dialog'), sec = (t) => [...d.querySelectorAll('.sp-sec')].find((s) => s.querySelector('h3').firstChild.textContent === t);
          const seat = (name) => [...sec('Seats').querySelectorAll('.sp-row')].find((r) => r.querySelector('.sp-who b').textContent === name);
          const cells = (r) => [...r.children].map((x) => x.textContent);
          const warn = seat('P’eng').querySelector('.sp-warn'), wr = warn.getBoundingClientRect(), rr = seat('P’eng').getBoundingClientRect();
          const kv = {}; sec('Tokens').querySelectorAll('dt').forEach((dt) => { kv[dt.textContent] = dt.nextElementSibling.textContent; });
          return { sub: d.querySelector('.sp-head .muted').textContent,
            spend: [...d.querySelectorAll('.sp-body > .sp-tiles .sp-tile')[0].querySelectorAll('b > span')].map((s) => s.textContent),
            spendSub: d.querySelector('.sp-body > .sp-tiles .sp-tile small').textContent,
            tiles: [...d.querySelectorAll('.sp-body > .sp-tiles .sp-tile')].map((t) => t.querySelector('b').textContent),
            note: d.querySelector('.sp-body > .sp-note').textContent, kun: cells(seat('K’un')), peng: cells(seat('P’eng')),
            warn: warn.textContent, warnWhole: warn.scrollWidth <= warn.clientWidth + 1 && wr.right <= rr.right + 1 && wr.height > 0,
            kv, tokensNote: sec('Tokens').querySelector('.sp-note')?.textContent,
            currency: sec('Pool currency').textContent, history: sec('Pool currency').querySelectorAll('.sp-trail li').length,
            cap: sec('Monthly cap').textContent, pricing: sec('Pricing').textContent,
            rateCurrency: sec('Pricing').querySelector('select[name="currency"]').value,
            capPlaceholder: sec('Monthly cap').querySelector('input').placeholder,
            inView: (() => { const r = d.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth + 1; })(),
            overflow: (() => { const b = d.querySelector('.sp-body'); return b.scrollWidth - b.clientWidth; })() };
        })()""")
        self.assertTrue(got['sub'].endswith('· 2 seats · CNY'), got['sub'])
        # Month: the USD interval before the switch and the CNY one after, one line each.
        self.assertEqual(len(got['spend']), 2, got['spend'])
        self.assertRegex(got['spend'][0], r'^~CN¥\d+\.\d\d$')
        self.assertRegex(got['spend'][1], r'^~US\$\d+\.\d\d$')
        self.assertEqual(got['spendSub'], '1 turn without usage')
        self.assertIn('Each currency is kept apart; nothing is converted.', got['note'])
        self.assertRegex(got['kun'][1], r'^~CN¥\d+\.\d\d~US\$\d+\.\d\d$')
        self.assertEqual(got['peng'][1:], [DASH, DASH])                          # no usage reported: unknown, not 0
        self.assertEqual((got['warn'], got['warnWhole']), ('usage missing (1 turn)', True))
        self.assertEqual(got['kv']['Cache writes'], '0')                           # measured zero
        self.assertEqual(got['kv']['Thinking'], DASH)                              # never measured
        self.assertEqual(got['tokensNote'], '1 finished turn reported no usage (P’eng). Their tokens are unknown; nothing was estimated.')
        self.assertIn('CNY · Yuan Renminbi, 2 decimals · since', got['currency'])
        self.assertEqual(got['history'], 2)
        self.assertIn('Billed in yuan from today', got['currency'])
        self.assertIn(f'of CN¥{self.cap} this month', got['cap'])
        self.assertIn('Near the cap. A soft warning only: nothing is held.', got['cap'])
        self.assertRegex(got['cap'], r'Before \d{4}-\d\d-\d\d \d\d:\d\d UTC: US\$\d+\.\d\d in USD\.')
        self.assertIn('CNY per MTok: in 2 · out 8 · cache read 0.5 · synthetic', got['pricing'])
        self.assertIn('This pool from ', got['pricing'])
        self.assertIn('USD per MTok: in 0.27 · out 1.1 · cache read 0.07', got['pricing'])
        self.assertEqual((got['rateCurrency'], got['capPlaceholder']), ('CNY', 'Amount in CNY'))
        self.assertTrue(got['inView'])
        self.assertEqual(got['overflow'], 0)
        self.shot(c, f'281-sheet-{width}-{theme}')
        c.eval(f"({SECTION % 'Pool currency'}).scrollIntoView()")
        self.shot(c, f'281-sheet-currency-{width}-{theme}')

  def test_currency_change_cap_adjustment_and_reconciliation(self):
    c = self.page(1440, 900)
    self.by_provider(c, 1440)
    # Switch Moonshot from JPY to EUR now: earlier rows stay in yen, the yen cap would stop at the switch.
    self.open_sheet(c, self.pm, 'month')
    c.eval(f"({SECTION % 'Pool currency'}).querySelector('.sp-actions > button').click()")
    self.assertEqual(c.eval(f"({SECTION % 'Pool currency'}).querySelector('select').value"), '')
    c.eval(f"(() => {{ const f = ({SECTION % 'Pool currency'}).querySelector('form'); f.elements.currency.value = 'EUR'; "
           "f.elements.reason.value = 'Moved to the EU account'; })()")
    self.board_click(c, '#spend-dialog .sp-form:not([hidden]) button[type="submit"]')
    # Nothing is saved before the Owner confirms the switch (Claude #16905: a scheduled switch cannot be cancelled).
    self.assertEqual(self.section(c, 'Pool currency', "querySelector('.sp-confirm').textContent"),
                     'Switch Moonshot API from JPY to EUR now? A scheduled switch cannot be cancelled before it takes effect; '
                     'only a later switch back undoes it.')
    self.assertEqual(self.section(c, 'Pool currency', "querySelector('form button[type=\"submit\"]').textContent"), 'Confirm switch')
    self.assertEqual(self.board.owner.call('GET', f'/api/v1/billing/pools/{self.pm}')['currency'], 'JPY')
    self.board_click(c, '#spend-dialog .sp-form:not([hidden]) button[type="submit"]')
    c.wait_for("document.querySelector('#spend-dialog .sp-head .muted')?.textContent.endsWith('· EUR')", timeout=8)
    self.assertIn('EUR · Euro, 2 decimals · since', self.section(c, 'Pool currency'))
    self.assertRegex(c.eval("document.querySelector('#spend-dialog .sp-body > .sp-tiles .sp-tile b').textContent"), r'^~JP¥[\d,]+$')
    self.assertRegex(self.section(c, 'Monthly cap'), r'No monthly cap in EUR\. This month so far: €?(EUR )?0\.00 \(UTC\)\.')
    self.assertRegex(self.section(c, 'Monthly cap'), r'Before .* UTC: JP¥[\d,]+ in JPY\.')
    # A future switch shows as scheduled.
    c.eval(f"({SECTION % 'Pool currency'}).querySelector('.sp-actions > button').click()")
    c.eval(f"""(() => {{ const f = ({SECTION % 'Pool currency'}).querySelector('form'); f.elements.currency.value = 'USD';
      f.elements.from.value = new Date(Date.now() + 3 * 86400e3).toISOString().slice(0, 10) + 'T00:00'; }})()""")
    self.board_click(c, '#spend-dialog .sp-form:not([hidden]) button[type="submit"]')
    self.assertRegex(self.section(c, 'Pool currency', "querySelector('.sp-confirm').textContent"),
                     r'^Switch Moonshot API from EUR to USD at \d{4}-\d\d-\d\d 00:00 UTC\? ')
    self.board_click(c, '#spend-dialog .sp-form:not([hidden]) button[type="submit"]')
    self.wait_text(c, 'Switches to USD at ')
    self.assertRegex(self.section(c, 'Pool currency'), r'Switches to USD at \d{4}-\d\d-\d\d 00:00 UTC\.')
    self.assertEqual(self.board.owner.call('GET', f'/api/v1/billing/pools/{self.pm}')['currency'], 'EUR')
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('spend-dialog').open", timeout=5)
    # DeepSeek: a signed credit in CNY lowers month spend.
    self.open_sheet(c, self.pd, 'month')
    before = self.board.owner.call('GET', f'/api/v1/billing/pools/{self.pd}')['month']['spend_nanos']
    c.eval(f"({SECTION % 'Adjustments'}).querySelector('.sp-actions > button').click()")
    self.assertEqual(self.section(c, 'Adjustments', "querySelector('form .sp-note').textContent"), 'In CNY, the pool currency on that date.')
    c.eval(f"(() => {{ const f = ({SECTION % 'Adjustments'}).querySelector('form'); f.elements.amount.value = '-1.50'; "
           "f.elements.reason.value = 'Promo credit'; })()")
    self.board_click(c, '#spend-dialog .sp-form:not([hidden]) button[type="submit"]')
    self.wait_text(c, '-CN¥1.50 · Promo credit')
    after = self.board.owner.call('GET', f'/api/v1/billing/pools/{self.pd}')['month']['spend_nanos']
    self.assertEqual(before - after, 1_500_000_000)
    # Reconciliation: days that cross today's switch offer the exact UTC parts on either side; each is billed apart.
    switch_day = time.strftime('%Y-%m-%d', time.gmtime(self.t0 - 300))
    today = time.strftime('%Y-%m-%d', time.gmtime(self.t0))
    recon = lambda expr: self.section(c, 'Reconciliation', expr)
    for i, (code, amount) in enumerate((('CNY', '0.50'), ('USD', '0.10'))):
      c.eval(f"({SECTION % 'Reconciliation'}).querySelector('.sp-actions > button').click()")
      c.eval(f"""(() => {{ const f = ({SECTION % 'Reconciliation'}).querySelector('form'); f.elements.start.value = '{switch_day}';
        f.elements.end.value = '{today}'; f.elements.end.dispatchEvent(new Event('change')); f.elements.official.value = '{amount}'; }})()""")
      parts = c.eval(f"[...({SECTION % 'Reconciliation'}).querySelectorAll('.sp-parts label')].map((l) => l.textContent.trim())")
      self.assertEqual(len(parts), 2, parts)
      self.assertRegex(parts[0], r'^USD · \d{4}-\d\d-\d\d 00:00 UTC to \d{4}-\d\d-\d\d \d\d:\d\d UTC$')
      self.assertRegex(parts[1], r'^CNY · \d{4}-\d\d-\d\d \d\d:\d\d UTC to ')
      self.assertEqual(parts[0].split(' to ')[1], parts[1].split(' · ')[1].split(' to ')[0])     # the switch itself
      if i == 0:
        self.assertEqual(recon("querySelector('input[name=\"official\"]').previousElementSibling.textContent"),
                         'Official bill (choose a part below)')
        self.board_click(c, '#spend-dialog .sp-form:not([hidden]) button[type="submit"]')
        self.wait_text(c, 'Choose which part of the period this bill covers.')
      self.board_click(c, f'#spend-dialog .sp-parts input[value="{1 if code == "CNY" else 0}"]')
      self.assertEqual(recon("querySelector('input[name=\"official\"]').previousElementSibling.textContent"), f'Official bill ({code})')
      self.board_click(c, '#spend-dialog .sp-form:not([hidden]) button[type="submit"]')
      self.wait_text(c, 'Reconciled to ' if i == 0 else 'Earlier entries (1)')
    bills = self.board.owner.call('GET', f'/api/v1/billing/reconciliations?pool={self.pd}')['reconciliations']
    self.assertEqual(sorted((b['currency'], b['official_text']) for b in bills), [('CNY', 'CN¥0.50'), ('USD', 'US$0.10')])
    switch = self.board.owner.call('GET', f'/api/v1/billing/pools/{self.pd}')['history'][-1]['effective_from']
    self.assertEqual(sorted((b['period_start'] == switch, b['period_end'] == switch) for b in bills), [(False, True), (True, False)])
    # The cap in CNY: clear it, and the card loses its bar.
    c.eval(f"[...({SECTION % 'Monthly cap'}).querySelectorAll('button')].find((b) => b.textContent === 'Clear').click()")
    self.wait_text(c, 'No monthly cap in CNY.')
    c.wait_for(f"!document.querySelector('.pool-card[data-pool-id=\"{self.pd}\"] .cap-bar')", timeout=8)
    self.shot(c, '281-sheet-actions-1440-light')

  def test_review_round_two_gaps_prices_failure_correction_and_outgoing_currency(self):
    """Bojack #17004: a prices failure never zeroes usage; unpriced turns are named beside every amount that leaves
    them out; a correction targets the matching bill; a confirm names the currency in effect at the switch time."""
    own, now = self.board.owner, self.t0
    row = lambda turn, model, at, **kw: {'turn_id': turn, 'line_no': 0, 'model': model, 'finished_at': at, **kw}
    # Unpriced turns: one in USD before today's switch, one in CNY after it (no rate card for this model).
    self.board.agents['kun'].call('POST', '/api/v1/usage/turns', {'rows': [
      row('u0', 'deepseek-unpriced', now - 550, input_tokens=500_000, output_tokens=5_000),
      row('u1', 'deepseek-unpriced', now - 100, input_tokens=1_000_000, output_tokens=5_000)]})
    switch = own.call('GET', f'/api/v1/billing/pools/{self.pd}')['history'][-1]['effective_from']
    usd = own.call('POST', '/api/v1/billing/reconciliations', {'pool_id': self.pd, 'currency': 'USD', 'period_start': switch - 3000,
                                                              'period_end': switch, 'official_amount': '2.00'})['reconciliation']
    cny = own.call('POST', '/api/v1/billing/reconciliations', {'pool_id': self.pd, 'currency': 'CNY', 'period_start': switch,
                                                              'period_end': int(time.time()), 'official_amount': '3.00'})['reconciliation']
    # 1. Senate: the prices request fails, the four usage answers still show; nothing reads as zero.
    c = self.page(1440, 900)
    self.proxy.qa.fail_held('/api/v1/billing/prices', 503).set()
    self.board_click(c, '.tab[data-tab="senate"]')
    c.wait_for("!!document.querySelector('#api-spend .spend-foot') && !!document.querySelector('#gov-nav .gov-link[data-section=\"api-spend-title\"]')", timeout=12)
    self.board_click(c, '#gov-nav .gov-link[data-section="api-spend-title"]')
    c.wait_for("!!document.querySelector('#api-spend .spend-row button')?.getClientRects().length", timeout=5)
    cells = c.eval(f"""[...document.querySelectorAll('#api-spend .spend-row[data-pool-id="{self.pm}"] .spend-cell b')].map((b) => b.textContent)""")
    self.assertEqual(cells, ['~JP¥412'] * 4)
    gaps = c.eval(f"""[...document.querySelectorAll('#api-spend .spend-row[data-pool-id="{self.pd}"] .spend-gap')].map((g) => g.textContent)""")
    self.assertEqual(gaps, ['1 missing · 2 unpriced'] * 4)
    # The sheet survives a prices failure as well: amounts stay, the pricing tools say why they are missing.
    self.proxy.qa.fail_held('/api/v1/billing/prices', 503).set()
    self.board_click(c, f'#api-spend .spend-row[data-pool-id="{self.pd}"] button')
    c.wait_for("document.getElementById('spend-dialog')?.open && !!document.querySelector('#spend-dialog .sp-tiles')", timeout=10)
    self.assertIn('Prices could not be loaded.', self.section(c, 'Pricing'))
    self.assertRegex(c.eval("document.querySelector('#spend-dialog .sp-body > .sp-tiles .sp-tile b').textContent"), r'~CN¥')
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('spend-dialog').open", timeout=5)
    # 2. Every amount that leaves unpriced turns out names them: seat and model rows, the earlier interval, the bills.
    c.navigate(self.proxy.base + '/')
    c.wait_for("document.querySelectorAll('#roster .agent').length >= 5", timeout=15)
    self.by_provider(c, 1440)
    self.open_sheet(c, self.pd, 'month')
    got = c.eval("""(() => {
      const d = document.getElementById('spend-dialog'), sec = (t) => [...d.querySelectorAll('.sp-sec')].find((s) => s.querySelector('h3').firstChild.textContent === t);
      const row = (t, name) => [...sec(t).querySelectorAll('.sp-row')].find((r) => r.querySelector('.sp-who b').textContent === name);
      const tiles = [...sec('Reconciliation').querySelectorAll('.sp-tile')].map((x) => x.textContent);
      return { kun: row('Seats', 'K’un').querySelector('.sp-warn')?.textContent, model: row('Models', 'deepseek-unpriced').textContent,
        cap: sec('Monthly cap').textContent, tiles, recon: sec('Reconciliation').textContent };
    })()""")
    self.assertEqual(got['kun'], '2 unpriced turns (1.51M tok) not in the amount')
    self.assertIn('unpriced', got['model'])
    self.assertIn('2 unpriced turns (1.51M tok) not in the amount', got['model'])
    self.assertRegex(got['cap'], r'Before .* UTC: US\$\d+\.\d\d in USD\. Not counted: 1 unpriced turn \(505K tok\)\.')
    self.assertIn('+ 1 unpriced turn (1.00M tok), 1 turn without usage', got['tiles'][1])   # the latest bill is the CNY one
    self.assertIn('The ledger leaves out 1 unpriced turn (1.00M tok) and 1 turn without usage in this period', got['recon'])
    self.assertIn('ledger leaves out 1 unpriced turn (505K tok)', got['recon'])   # the USD bill in the trail
    # 3. Correcting the USD bill targets the USD bill, not the latest (CNY) one.
    switch_day = time.strftime('%Y-%m-%d', time.gmtime(now - 300))
    today = time.strftime('%Y-%m-%d', time.gmtime(now))
    c.eval(f"({SECTION % 'Reconciliation'}).querySelector('.sp-actions > button').click()")
    c.eval(f"""(() => {{ const f = ({SECTION % 'Reconciliation'}).querySelector('form'); f.elements.start.value = '{switch_day}';
      f.elements.end.value = '{today}'; f.elements.end.dispatchEvent(new Event('change')); f.elements.official.value = '2.10'; }})()""")
    self.board_click(c, '#spend-dialog .sp-parts input[value="0"]')
    options = c.eval(f"[...({SECTION % 'Reconciliation'}).querySelectorAll('select[name=\"supersede\"] option')].map((o) => [o.value, o.textContent])")
    self.assertEqual([o[0] for o in options], ['', str(usd['id'])])
    self.assertIn('USD: official US$2.00', options[1][1])
    c.eval(f"(() => {{ const s = ({SECTION % 'Reconciliation'}).querySelector('select[name=\"supersede\"]'); s.value = '{usd['id']}'; }})()")
    self.board_click(c, '#spend-dialog .sp-form:not([hidden]) button[type="submit"]')
    c.wait_for("document.getElementById('spend-dialog')?.textContent.includes('corrected later')", timeout=8)
    bills = {b['id']: b for b in own.call('GET', f'/api/v1/billing/reconciliations?pool={self.pd}')['reconciliations']}
    fixed = next(b for b in bills.values() if b.get('supersedes_id') == usd['id'])
    self.assertEqual((fixed['currency'], fixed['official_text'], bills[cny['id']]['superseded_by']), ('USD', 'US$2.10', None))
    # 4. With CNY -> EUR scheduled, a later return to CNY confirms "from EUR to CNY".
    own.call('POST', f'/api/v1/billing/pools/{self.pd}/currency', {'currency': 'EUR', 'effective_from': time.time() + 86400})
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('spend-dialog').open", timeout=5)
    self.open_sheet(c, self.pd)
    c.eval(f"({SECTION % 'Pool currency'}).querySelector('.sp-actions > button').click()")
    c.eval(f"""(() => {{ const f = ({SECTION % 'Pool currency'}).querySelector('form'); f.elements.currency.value = 'CNY';
      f.elements.from.value = new Date(Date.now() + 5 * 86400e3).toISOString().slice(0, 10) + 'T00:00'; }})()""")
    self.board_click(c, '#spend-dialog .sp-form:not([hidden]) button[type="submit"]')
    self.assertRegex(self.section(c, 'Pool currency', "querySelector('.sp-confirm').textContent"),
                     r'^Switch DeepSeek API from EUR to CNY at \d{4}-\d\d-\d\d 00:00 UTC\? ')
    self.board_click(c, '#spend-dialog .sp-form:not([hidden]) button[type="submit"]')
    c.wait_for(f"document.getElementById('spend-dialog')?.textContent.includes('Currency history (4)')", timeout=8)
    self.shot(c, '281-review2-1440-light')

  def test_review_round_three_exact_cap_token_bills_and_partial_senate(self):
    """Bojack #17014: an unchanged three-decimal cap saves unchanged even when currency precision is unknown; a
    token-only bill never claims unpriced tokens were left out; one failed Senate period blanks only its column."""
    own, now = self.board.owner, self.t0
    own.call('PATCH', f'/api/v1/billing/pools/{self.pq}', {'currency': 'KWD', 'monthly_cap': '0.137'})
    cap = lambda: own.call('GET', f'/api/v1/billing/pools/{self.pq}')['month']['cap_nanos']
    self.assertEqual(cap(), 137_000_000)
    # 1. KWD has three decimals; with /billing/prices failing, the editor still holds 0.137 and saving keeps it.
    c = self.page(1440, 900)
    self.by_provider(c, 1440)
    self.proxy.qa.fail_held('/api/v1/billing/prices', 503).set()
    self.open_sheet(c, self.pq)
    self.assertIn('Prices could not be loaded.', self.section(c, 'Pricing'))
    field = f"({SECTION % 'Monthly cap'}).querySelector('input')"
    self.assertEqual((c.eval(field + '.value'), c.eval(field + '.step')), ('0.137', 'any'))
    c.eval(f"[...({SECTION % 'Monthly cap'}).querySelectorAll('button')].find((b) => b.textContent === 'Save cap').click()")
    c.wait_for("[...document.querySelectorAll('#toasts .toast')].some((t) => t.textContent.includes('Monthly cap saved'))", timeout=8)
    self.assertEqual(cap(), 137_000_000)
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('spend-dialog').open", timeout=5)
    self.open_sheet(c, self.pq)                                    # with precision known, the same exact text
    self.assertEqual((c.eval(field + '.value'), c.eval(field + '.step')), ('0.137', '0.001'))
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('spend-dialog').open", timeout=5)
    # 2. A token-only bill matching a ledger with an unpriced turn: no unpriced warning (tokens were counted).
    row = lambda turn, model, at, **kw: {'turn_id': turn, 'line_no': 0, 'model': model, 'finished_at': at, **kw}
    self.board.agents['kun'].call('POST', '/api/v1/usage/turns', {'rows': [
      row('u1', 'deepseek-unpriced', now - 100, input_tokens=1_000_000, output_tokens=5_000)]})
    switch = own.call('GET', f'/api/v1/billing/pools/{self.pd}')['history'][-1]['effective_from']
    # K’un's priced turn (292K tok) and the unpriced one (1,005K tok); P’eng's turn without counts falls after the end.
    bill = own.call('POST', '/api/v1/billing/reconciliations', {'pool_id': self.pd, 'currency': 'CNY', 'period_start': switch,
                                                               'period_end': now - 95, 'official_tokens': 1_297_000})['reconciliation']
    self.assertEqual((bill['ledger_tokens'], bill['delta_tokens'], bill['ledger_unpriced_turns']), (1_297_000, 0, 1))
    self.open_sheet(c, self.pd)
    recon = self.section(c, 'Reconciliation')
    self.assertNotIn('unpriced', recon)
    self.assertNotIn('leaves out', recon)
    self.assertIn('Difference+0 tok', recon)
    # A token-only bill over P’eng's turn without counts: the note says the token count is incomplete, not overspend.
    own.call('POST', '/api/v1/billing/reconciliations', {'pool_id': self.pd, 'currency': 'CNY', 'period_start': now - 95,
                                                         'period_end': int(time.time()), 'official_tokens': 10})
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('spend-dialog').open", timeout=5)
    self.open_sheet(c, self.pd)
    recon = self.section(c, 'Reconciliation')
    self.assertIn('The ledger leaves out 1 turn without usage in this period, so its token count is incomplete.', recon)
    self.assertNotIn('overspend', recon)
    self.board_key(c, 'Escape', 27)
    c.wait_for("!document.getElementById('spend-dialog').open", timeout=5)
    # 3. Senate: one failed period answer blanks only its own column.
    c2 = self.page(1440, 900)
    self.proxy.qa.fail_held('/api/v1/billing/usage', 503).set()
    self.board_click(c2, '.tab[data-tab="senate"]')
    c2.wait_for("!!document.querySelector('#api-spend .spend-row .spend-cell b') && "
                "!document.querySelector('#api-spend')?.textContent.includes('…')", timeout=12)
    cols = c2.eval("""[...document.querySelectorAll('#api-spend .spend-row')].map((r) =>
      [...r.querySelectorAll('.spend-cell b')].map((b) => b.textContent === '\u2014'))""")
    blank = [i for i in range(4) if all(row[i] for row in cols)]
    self.assertEqual(len(blank), 1, cols)
    self.assertTrue(all(not row[i] for row in cols for i in range(4) if i not in blank), cols)
    self.assertRegex(c2.eval("document.querySelector('#api-spend .error').textContent"),
                     r'^Could not load (Today|7 days|30 days|Month); that column shows —\.$')

  def test_senate_keeps_subtotals_apart_and_wraps_on_the_phone(self):
    for width, height, theme in ((1440, 900, 'light'), (1440, 900, 'dark'), (390, 844, 'light'), (390, 844, 'dark')):
      with self.subTest(width=width, theme=theme):
        c = self.page(width, height, theme)
        self.board_click(c, '.tab[data-tab="senate"]')
        c.wait_for("!!document.querySelector('#api-spend .spend-foot') && !document.querySelector('#api-spend')?.textContent.includes('…')"
                   " && !!document.querySelector('#gov-nav .gov-link[data-section=\"api-spend-title\"]')", timeout=12)
        c.eval("LyraSenate.goToSection('api-spend-title', {focus: false})")
        c.wait_for("!!document.querySelector('#api-spend .spend-row .spend-cell')?.getClientRects().length", timeout=5)
        got = c.eval("""(() => Object.fromEntries([...document.querySelectorAll('#api-spend .spend-row')].map((r) => {
          const cells = [...r.querySelectorAll('.spend-cell')];
          return [r.dataset.poolId, { cells: cells.map((x) => [...x.querySelectorAll('b > span')].map((s) => s.textContent)),
            rows: new Set(cells.map((x) => Math.round(x.getBoundingClientRect().top))).size,
            pill: r.querySelector('.pill')?.textContent || null,
            gaps: cells.map((x) => x.querySelector('.spend-gap')?.textContent || null),
            gapTip: r.querySelector('.spend-gap')?.dataset.tip || null,
            gapsShown: [...r.querySelectorAll('.spend-gap')].every((g) => { const b = g.getBoundingClientRect(); return b.height > 0 && g.scrollWidth <= g.clientWidth + 1; }),
            fits: cells.every((x) => x.scrollWidth <= x.clientWidth + 1) }];
        })))()""")
        foot = c.eval("document.querySelector('#api-spend .spend-foot').textContent")
        cny, jpy, kwd = got[str(self.pd)], got[str(self.pm)], got[str(self.pq)]
        self.assertEqual(len(cny['cells'][3]), 2, cny)                            # Month: CNY and the earlier USD
        self.assertRegex(cny['cells'][3][0], r'^~CN¥\d+\.\d\d$')
        self.assertEqual(cny['pill'], 'Near cap')
        # P’eng's turn without usage is in every period: each affected total says so (Bojack #16963).
        self.assertEqual(cny['gaps'], ['1 missing'] * 4)
        self.assertEqual((cny['gapTip'], cny['gapsShown']), ('1 turn without usage', True))
        self.assertTrue(all(g is None for v in (jpy, kwd) for g in v['gaps']), (jpy, kwd))
        self.assertTrue(all(len(c2) == 1 and c2[0].startswith('~JP¥') for c2 in jpy['cells']), jpy)
        self.assertTrue(all(len(c2) == 1 and c2[0].startswith('~KWD ') for c2 in kwd['cells']), kwd)
        self.assertRegex(foot, r'^This month, all API usage: CN¥[\d.]+ · JP¥[\d,]+ · KWD [\d.]+ · US\$[\d.]+\. '
                               r'Not counted: 1 turn without usage\. Each currency is kept apart; nothing is converted\.$')
        self.assertEqual(c.eval("document.querySelector('#api-spend .spend-foot .warn-text').textContent"),
                         ' Not counted: 1 turn without usage.')
        self.assertTrue(all(v['fits'] for v in got.values()), got)
        if width < 600:
          self.assertTrue(all(v['rows'] == 2 for v in got.values()), got)       # two period cells per line
        else:
          self.assertTrue(all(v['rows'] == 1 for v in got.values()), got)
        c.eval("new Promise((r) => setTimeout(r, 400))")
        self.shot(c, f'281-senate-{width}-{theme}')

  def test_senate_footer_counts_api_key_pools_only(self):
    # Task #435: a subscription seat's own cost and gaps are not API spend.
    b, now = self.board, time.time()
    inv = b.owner.call('POST', '/api/v1/admin/invites', {'display_name': 'Solo', 'handle': 'solo'})
    solo = Http(b.base)
    j = solo.call('POST', '/api/v1/join', {
      'invite_code': inv['code'], 'client_key': 'qa-solo-client-key-0123', 'handle': 'solo', 'host': 'studio',
      'provider': 'anthropic', 'runtime': 'claude', 'connector': 'legatus', 'address': 'anthropic://studio/solo',
      'modes': ['queue', 'jump'], 'capabilities': {'images': True}})
    solo.token = j['token']
    solo.call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-solo', 'modes': ['queue', 'jump'], 'connector': 'legatus', 'runtime': 'claude',
      'capabilities': {'images': True, 'usage_ledger': True}, 'status': {'model': 'claude-opus-5-5', 'busy': False}, 'host_metrics': {},
      'account': {'provider': 'anthropic', 'key': 'c' * 32, 'label': 'Claude Max'}})
    month = lambda: b.owner.call('GET', '/api/v1/billing/usage?period=month')
    before = month()
    solo.call('POST', '/api/v1/usage/turns', {'rows': [
      {'turn_id': 's1', 'line_no': 0, 'model': 'claude-opus-5-5', 'finished_at': now - 60, 'input_tokens': 9000, 'output_tokens': 900,
       'cost_usd': '4321.00', 'cost_verified': True},
      {'turn_id': 's2', 'line_no': 0, 'model': 'no-such-model', 'finished_at': now - 50, 'input_tokens': 700, 'output_tokens': 70},
      {'turn_id': 's3', 'line_no': 0, 'model': 'claude-opus-5-5', 'finished_at': now - 40, 'usage_missing': True}]})
    after = month()
    self.assertEqual((after['unpriced_turns'], after['missing_turns']), (1, 2), after)       # the full ledger does hold them
    self.assertGreater(after['totals']['cost_nusd'], 4321 * 10**9)
    self.assertEqual(after['api_totals'], before['api_totals'])
    usd = before['totals']['usd']                                            # API pools alone, before the subscription turns
    for width, height, theme in ((1440, 900, 'light'), (390, 844, 'dark')):
      with self.subTest(width=width, theme=theme):
        c = self.page(width, height, theme)
        self.board_click(c, '.tab[data-tab="senate"]')
        c.wait_for("!!document.querySelector('#api-spend .spend-foot') && !document.querySelector('#api-spend')?.textContent.includes('…')", timeout=12)
        foot = c.eval("document.querySelector('#api-spend .spend-foot').textContent")
        self.assertRegex(foot, r'^This month, all API usage: CN¥[\d.]+ · JP¥[\d,]+ · KWD [\d.]+ · ' + re.escape(usd) + r'\. '
                               r'Not counted: 1 turn without usage\. Each currency is kept apart; nothing is converted\.$')
        self.shot(c, f'435-footer-{width}-{theme}')


if __name__ == '__main__':
  unittest.main()

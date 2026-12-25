"""Chrome E2E tests for Task #474: Per-turn token & cost audit inside Message Delivery details."""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import PASSWORD, QAProxy, SeededBoard  # noqa: E402
from test_task215_e2e import _contrast_ratio, expected_login_401  # noqa: E402

J = json.dumps

INK = """((sel) => { const e = document.querySelector(sel), layers = [];
  for (let n = e; n; n = n.parentElement) {
    const b = getComputedStyle(n).backgroundColor;
    if (b && b !== 'rgba(0, 0, 0, 0)') layers.push(b);
  }
  return [getComputedStyle(e).color, ...layers]; })"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task474DetailsUsageE2E(unittest.TestCase):

  def setUp(self):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.app.settings.billing_ingest = True
    self.board.seed()
    self.own = self.board.owner
    self.dario = self.board.agents['dario']
    self.gem = self.board.agents['gem']
    convs = self.own.call('GET', '/api/v1/conversations')['conversations']
    self.dm = next(c['id'] for c in convs
                   if c['kind'] == 'owner_agent' and any(m['id'] == self.dario.pid for m in c['members']))
    self.pages = []

  def tearDown(self):
    for c, allow in self.pages:
      errs = [x for x in c.console_problems()
              if '/static/avatars/' not in x and not any(a in x for a in allow) and not expected_login_401(x)]
      self.assertEqual(errs, [])

  def open_owner(self, conv_id, width=1440, height=900, theme='light', mobile=False):
    c = Chrome().open_page(width, height, mobile=mobile)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    name, _, value = self.own.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.board.base + '/')
    c.wait_for('!!S.board', timeout=20)
    c.eval(f'document.documentElement.dataset.theme = {J(theme)}, setTab("chats"), openConv({conv_id}, {{user: true}}), true')
    c.wait_for(f'S.conv?.id === {conv_id} && S.msgsConvId === {conv_id} && S.msgs.length > 0', timeout=15)
    self.pages.append((c, ()))
    return c

  def assert_readable(self, c, *selectors):
    for sel in selectors:
      ink, *layers = c.eval(f'{INK}({J(sel)})')
      under = next((x for x in layers[1:] if not x.startswith('rgba(')), layers[-1])
      self.assertGreaterEqual(_contrast_ratio(ink, layers[0], under), 4.5, (sel, ink, layers))

  def open_ctx_menu(self, c, msg_id):
    c.eval(f"""(() => {{
      const row = document.querySelector('[data-msg-id="{msg_id}"]');
      row.scrollIntoView({{block: 'center'}});
      const r = row.getBoundingClientRect();
      row.dispatchEvent(new MouseEvent('contextmenu', {{bubbles: true, cancelable: true, clientX: r.left + 20, clientY: r.top + 20}}));
      return true;
    }})()""")
    c.wait_for('!document.getElementById("msg-menu").hidden', timeout=5)

  def read_dialog(self, c, msg_id):
    c.wait_for(f'document.getElementById("lifecycle-dialog")?.open && '
               f'document.getElementById("lifecycle-body")?.dataset.messageId === {J(str(msg_id))} && '
               f'!!document.querySelector("#lifecycle-body .dur")', timeout=8)
    return c.eval("""(() => {
      const dlg = document.getElementById('lifecycle-dialog');
      const body = document.getElementById('lifecycle-body');
      const dur = body.querySelector('.dur');
      const usage = body.querySelector('.lc-usage');
      const h3s = [...body.querySelectorAll('h3')].map(e => e.textContent);
      const orderOk = !usage || !!(dur.compareDocumentPosition(usage) & Node.DOCUMENT_POSITION_FOLLOWING);
      const rows = usage ? [...usage.querySelectorAll('.lc-u-row')].map(r => ({
        who: r.querySelector('.lc-u-who')?.textContent || '',
        tot: r.querySelector('.lc-u-tot')?.textContent || '',
        brk: r.querySelector('.lc-u-brk')?.textContent || '',
      })) : [];
      return {
        h3s,
        orderOk,
        rows,
        dlgOverflow: dlg.scrollWidth - dlg.clientWidth,
        pageOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      };
    })()""")

  def close_dialog(self, c):
    c.eval('document.getElementById("lifecycle-dialog").close(), true')
    c.wait_for('!document.getElementById("lifecycle-dialog").open', timeout=4)

  def test_owner_details_usage_light_dark_desktop_mobile_and_reply_menu(self):
    now = time.time()
    while self.board.deliver('dario'):
      pass
    # Triggering prompt with multi-step usage + agent reply; plus a second prompt without usage.
    m_used = self.own.call('POST', '/api/v1/messages', {'to': self.dario.pid, 'body': 'Audit this deployment plan'})['message']
    self.assertIsNotNone(self.board.deliver('dario'))
    self.dario.call('POST', '/api/v1/usage/turns', {'rows': [
      {'turn_id': 'e2e-dm-1', 'line_no': 0, 'message_id': m_used['id'], 'model': 'claude-opus-5-5',
       'input_tokens': 12_000, 'cache_read_tokens': 48_000, 'cache_write_tokens': 4_000,
       'output_tokens': 2_000, 'thinking_tokens': 1_000, 'finished_at': now - 30, 'outcome': 'ok'},
      {'turn_id': 'e2e-dm-1', 'line_no': 1, 'message_id': m_used['id'], 'model': 'claude-opus-5-5',
       'input_tokens': 3_000, 'cache_read_tokens': 12_000, 'output_tokens': 1_500, 'finished_at': now - 10, 'outcome': 'ok'},
    ]})
    rep = self.dario.call('POST', f"/api/v1/messages/{m_used['id']}/reply",
                          {'body': 'Deployment plan looks clean.'})['message']
    m_plain = self.own.call('POST', '/api/v1/messages', {'to': self.dario.pid, 'body': 'Quick hello without usage'})['message']
    self.assertIsNotNone(self.board.deliver('dario'))

    matrix = [
      (1440, 900, 'light', False),
      (1440, 900, 'dark', False),
      (390, 844, 'light', True),
      (390, 844, 'dark', True),
    ]
    for width, height, theme, mobile in matrix:
      with self.subTest(width=width, height=height, theme=theme, mobile=mobile):
        c = self.open_owner(self.dm, width=width, height=height, theme=theme, mobile=mobile)
        # Zero chat bubble clutter.
        self.assertEqual(c.eval('document.querySelectorAll("#messages .lc-usage").length'), 0)

        # 1. Open Delivery details on the triggering prompt via its receipt Details button.
        c.eval(f"""(() => {{
          const row = document.querySelector('[data-msg-id="{m_used["id"]}"]');
          row.scrollIntoView({{block: 'center'}});
          const btn = [...row.querySelectorAll('button')].find(b => b.textContent.trim() === 'Details');
          if (!btn) throw new Error('missing receipt Details button');
          btn.click();
          return true;
        }})()""")
        got_prompt = self.read_dialog(c, m_used['id'])
        self.assertTrue(got_prompt['orderOk'])
        self.assertIn('Token & cost', got_prompt['h3s'])
        self.assertEqual(len(got_prompt['rows']), 1)
        row = got_prompt['rows'][0]
        self.assertIn('Dario', row['who'])
        self.assertIn('claude-opus-5-5', row['who'])
        self.assertIn('84K tok', row['tot'])
        self.assertIn('US$', row['tot'])
        self.assertIn('of 5h pool (est.)', row['tot'])
        self.assertIn('in 15K / cache 60K (76%) / write 4K / out 4K / think 1K', row['brk'])
        self.assertLessEqual(got_prompt['dlgOverflow'], 1)
        self.assertLessEqual(got_prompt['pageOverflow'], 1)
        self.assert_readable(c, '#lifecycle-body .lc-u-tot', '#lifecycle-body .lc-u-brk')
        self.close_dialog(c)

        # 2. Open Delivery details on the agent reply via the Owner context menu ("Details").
        self.open_ctx_menu(c, rep['id'])
        self.assertTrue(c.eval('!!document.querySelector("#msg-menu [data-act=\\"details\\"]")'))
        c.eval('document.querySelector("#msg-menu [data-act=\\"details\\"]").click(), true')
        got_reply = self.read_dialog(c, rep['id'])
        self.assertTrue(got_reply['orderOk'])
        self.assertEqual(got_reply['rows'], got_prompt['rows'])
        self.assertLessEqual(got_reply['dlgOverflow'], 1)
        self.close_dialog(c)

        # 3. Triggering message without usage omits Token & cost cleanly.
        c.eval(f"""(() => {{
          const row = document.querySelector('[data-msg-id="{m_plain["id"]}"]');
          row.scrollIntoView({{block: 'center'}});
          const btn = [...row.querySelectorAll('button')].find(b => b.textContent.trim() === 'Details');
          btn.click();
          return true;
        }})()""")
        got_plain = self.read_dialog(c, m_plain['id'])
        self.assertNotIn('Token & cost', got_plain['h3s'])
        self.assertEqual(got_plain['rows'], [])
        self.close_dialog(c)

  def test_group_multi_agent_owner_and_guest_isolation(self):
    self.board.seed_guests()
    now = time.time()
    conv_id = self.board.task_conv
    ask = self.own.call('POST', f'/api/v1/conversations/{conv_id}/messages', {
      'body': '@dario @gem check the shared task metrics',
    })['message']
    self.dario.call('POST', '/api/v1/usage/turns', {'rows': [{
      'turn_id': 'e2e-grp-dario', 'line_no': 0, 'message_id': ask['id'], 'model': 'claude-opus-5-5',
      'input_tokens': 6_000, 'output_tokens': 900, 'finished_at': now - 25, 'outcome': 'ok',
    }]})
    self.gem.call('POST', '/api/v1/usage/turns', {'rows': [{
      'turn_id': 'e2e-grp-gem', 'line_no': 0, 'message_id': ask['id'], 'model': 'gemini-3-pro',
      'input_tokens': 4_000, 'output_tokens': 700, 'finished_at': now - 15, 'outcome': 'ok',
    }]})
    dario_rep = self.dario.call('POST', f"/api/v1/messages/{ask['id']}/reply",
                                {'body': 'Shared metrics checked by Dario.'})['message']

    # Owner opens Details on the group triggering message -> sees both seats; on Dario's reply -> sees only Dario.
    co = self.open_owner(conv_id, width=1280, height=850, theme='light')
    self.open_ctx_menu(co, ask['id'])
    co.eval('document.querySelector("#msg-menu [data-act=\\"details\\"]").click(), true')
    got_grp = self.read_dialog(co, ask['id'])
    self.assertEqual(len(got_grp['rows']), 2)
    self.assertTrue(any('Dario' in r['who'] for r in got_grp['rows']))
    self.assertTrue(any('Gem' in r['who'] for r in got_grp['rows']))
    self.close_dialog(co)

    self.open_ctx_menu(co, dario_rep['id'])
    co.eval('document.querySelector("#msg-menu [data-act=\\"details\\"]").click(), true')
    got_rep = self.read_dialog(co, dario_rep['id'])
    self.assertEqual(len(got_rep['rows']), 1)
    self.assertIn('Dario', got_rep['rows'][0]['who'])
    self.close_dialog(co)

    # Guest signs in at /guest, opens the shared task chat: zero Details menu item, 403 on /lifecycle with no usage leak.
    gproxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(gproxy.close)
    cg = Chrome().open_page(1280, 800)
    self.addCleanup(cg.close)
    self.pages.append((cg, ('/lifecycle',)))
    cg.navigate(gproxy.base + '/guest')
    cg.wait_for("!document.querySelector('#login').hidden && !!document.querySelector('#login-user')", timeout=10)
    cg.eval(f"document.querySelector('#login-user').value='alice';document.querySelector('#login-pass').value={J(PASSWORD)};"
            "document.querySelector('#login-submit').click()")
    cg.wait_for("document.body?.dataset?.role === 'guest' && !document.querySelector('#main')?.hidden", timeout=10)
    cg.eval(f'setTab("chats"), openConv({conv_id}, {{user: true}}), true')
    cg.wait_for(f'S.conv?.id === {conv_id} && !!document.querySelector(\'[data-msg-id="{dario_rep["id"]}"]\')', timeout=10)

    for mid in (ask['id'], dario_rep['id']):
      self.open_ctx_menu(cg, mid)
      self.assertFalse(cg.eval('!!document.querySelector("#msg-menu [data-act=\\"details\\"]")'))
      cg.eval('document.dispatchEvent(new KeyboardEvent("keydown", {key: "Escape"})), true')

    res = cg.eval(f"fetch('/api/v1/messages/{ask['id']}/lifecycle').then(async r => ({{status: r.status, text: await r.text()}}))")
    self.assertEqual(res['status'], 403)
    self.assertNotIn('usage', res['text'])
    self.assertNotIn('e2e-grp-dario', res['text'])


if __name__ == '__main__':
  unittest.main()

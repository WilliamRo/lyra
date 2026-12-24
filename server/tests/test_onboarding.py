"""Onboarding drift checks and isolated cold-start loopback integration test (Task #187)."""

import html
import http.cookiejar
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

TESTS_DIR = Path(__file__).resolve().parent
SERVER_DIR = TESTS_DIR.parent
REPO_ROOT = SERVER_DIR.parent
LEGATUS_SCRIPTS = REPO_ROOT / 'connectors' / 'legatus' / 'scripts'
EXAMPLES_DIR = REPO_ROOT / 'connectors' / 'legatus' / 'examples'


def _free_port():
  with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
    s.bind(('127.0.0.1', 0))
    return s.getsockname()[1]


def _http_json(opener, url, method='GET', payload=None, origin=None):
  data = json.dumps(payload).encode('utf-8') if payload is not None else None
  headers = {'Content-Type': 'application/json'} if data is not None else {}
  if origin:
    headers['Origin'] = origin
  req = urllib.request.Request(url, data=data, headers=headers, method=method)
  with opener.open(req, timeout=10) as resp:
    return resp.status, json.loads(resp.read().decode('utf-8'))


def _wait_until(predicate, *, timeout=25.0, desc='condition'):
  deadline = time.monotonic() + timeout
  last_err = None
  while time.monotonic() < deadline:
    try:
      val = predicate()
      if val:
        return val
    except Exception as exc:  # noqa: BLE001
      last_err = exc
    time.sleep(0.15)
  raise AssertionError(f'Timed out waiting for {desc} (last_err={last_err!r})')


class OnboardingDriftTests(unittest.TestCase):

  @unittest.skipUnless(shutil.which('node'), 'node is not on PATH')
  def test_prompts_and_starter_configs_stay_in_sync(self):
    index_html = (SERVER_DIR / 'lyra_server' / 'static' / 'index.html').read_text(encoding='utf-8')
    quick_connect = (REPO_ROOT / 'docs' / 'QUICK_CONNECT.md').read_text(encoding='utf-8')
    readme = (REPO_ROOT / 'README.md').read_text(encoding='utf-8')

    m_html = re.search(r'<pre id="selfhost-prompt"[^>]*>(.*?)</pre>', index_html, re.S)
    self.assertIsNotNone(m_html)
    login_prompt = html.unescape(m_html.group(1)).strip()

    m_doc = re.search(r'### Prompt A .*?\n\n.*?```text\n(.*?)\n```', quick_connect, re.S)
    self.assertIsNotNone(m_doc)
    prompt_a = m_doc.group(1).strip()
    m_quick = re.search(r'### Quick Start.*?```text\n(.*?)\n```', quick_connect, re.S)
    self.assertIsNotNone(m_quick)
    self.assertEqual(login_prompt, m_quick.group(1).strip(), 'Login #selfhost-prompt and the QUICK_CONNECT Quick Start prompt must match verbatim')

    node = shutil.which('node')
    js_path = SERVER_DIR / 'lyra_server' / 'static' / 'connect-prompt.js'
    script = (
      f"const cp = require({json.dumps(str(js_path))}); "
      "console.log(JSON.stringify({"
      "modes: cp.MODES.map(m => m.id),"
      "legatus: cp.buildInviteConnectPrompt({mode:'legatus', serverUrl:'http://127.0.0.1:8740', code:'INV1', handle:'codex-agent'}),"
      "local: cp.buildInviteConnectPrompt({mode:'local', serverUrl:'http://127.0.0.1:8740', code:'INV2', handle:'qwen-local'}),"
      "relay: cp.buildInviteConnectPrompt({mode:'relay', serverUrl:'http://127.0.0.1:8740', code:'INV3', handle:'deepseek-agent'})"
      "}));"
    )
    out = subprocess.run([node, '-e', script], capture_output=True, text=True, encoding='utf-8', check=True)
    prompts = json.loads(out.stdout)
    self.assertEqual(prompts['modes'], ['legatus', 'local', 'relay'])

    for token in (
      'host.codex.json', 'host.agy.json', 'host.acp.json',
      'codex.exe', 'icacls', 'full_access', 'full_access_senders',
      'claude.ai', 'OPENAI_API_KEY', 'env_key', 'requires_openai_auth = false',
      'allow_all', 'allow_bypass', 'workspace_write', 'reads host.json only when it starts',
      '--invite -', 'doctor', 'run',
    ):
      self.assertIn(token, prompts['legatus'])
      self.assertIn(token, quick_connect)
    for token in ('host.qwen-local.json', 'host.openai-local.json', 'openai_local', '--metrics', 'local_pool', 'probe_url',
                  'allow_all', 'full_access', 'workspace_write', 'reads host.json only when it starts'):
      self.assertIn(token, prompts['local'])
      self.assertIn(token, quick_connect)
    for token in (
      'OPENAI_API_KEY', 'CODEX_API_KEY', 'RELAY_CODEX_API_KEY',
      'model_provider = "<relay>"', 'wire_api = "responses"', 'requires_openai_auth = false',
      '"compact": false', '"auto_compact_pct": null', '"account_report": false',
      'codex login --with-api-key', 'codex.exe', 'full_access', 'full_access_senders',
      'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'claude.ai', 'firstParty',
      'https://api.deepseek.com/anthropic',
      'scripts/export_claude_skill.py', '/lyra-link',
      'python3 -B .claude/skills/lyra-link/scripts/lyra_link.py join deepseek-agent --server http://127.0.0.1:8740 --provider deepseek --runtime claude-code --no-account --invite -',
      'stream deepseek-agent', 'check deepseek-agent', 'Monitor',
      'legatus.py join deepseek-agent --invite -', 'doctor', 'run',
      'workspace_write', 'reads host.json only when it starts', "Claude Code's own settings",
    ):
      self.assertIn(token, prompts['relay'])
    self.assertEqual(prompts['legatus'].count('INV1'), 1)
    self.assertEqual(prompts['local'].count('INV2'), 1)
    self.assertEqual(prompts['relay'].count('INV3'), 1)
    self.assertNotIn('printf', prompts['relay'])
    for token in (
      'Connector & Auth Compatibility Matrix', 'compact_rejected',
      'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'firstParty',
      'https://api.deepseek.com/anthropic',
      'scripts/export_claude_skill.py', '/lyra-link',
      '--provider deepseek --runtime claude-code --no-account --invite -',
      'requires_openai_auth = false', '"compact": false', '"auto_compact_pct": null', '"account_report": false',
      'codex login --with-api-key',
      'Permission Presets', 'cannot read or open my local files', 'allow_bypass',
    ):
      self.assertIn(token, quick_connect)

    for token in (
      'http://127.0.0.1:8740', '--password-stdin', 'scrypt', '/usr/bin/python3',
      'host.codex.json', 'host.agy.json', 'host.openai-local.json', 'codex.exe',
      'full_access', 'icacls', 'OPENAI_API_KEY', 'CODEX_API_KEY', 'env_key',
      'requires_openai_auth = false', 'ANTHROPIC_AUTH_TOKEN', 'https://api.deepseek.com/anthropic', 'firstParty',
      'scripts/export_claude_skill.py', '--provider deepseek --runtime claude-code --no-account --invite -',
      'Prompt D',
    ):
      self.assertIn(token, readme)
    for token in (
      'scrypt', '/usr/bin/python3', 'codex.exe', 'OPENAI_API_KEY', 'CODEX_API_KEY',
      'requires_openai_auth = false', '"compact": false', 'claude.ai',
      'scripts/export_claude_skill.py', '--provider deepseek --runtime claude-code --no-account --invite -',
      'API Key / Relay',
    ):
      self.assertIn(token, prompt_a)

    # Claude Code with an API key can run under Legatus (auth_mode api_key); no copy may say otherwise (#17096).
    for name, text in (('Prompt A', prompt_a), ('QUICK_CONNECT', quick_connect), ('README', readme),
                       ('connect-prompt legatus', prompts['legatus']), ('connect-prompt relay', prompts['relay'])):
      self.assertNotRegex(text, r'(?i)(?:do not|cannot|can\'t) use Legatus', name)
    for name, text in (('Prompt A', prompt_a), ('QUICK_CONNECT', quick_connect), ('README', readme),
                       ('connect-prompt relay', prompts['relay'])):
      self.assertIn('"auth_mode": "api_key"', text, name)
      self.assertIn('host.claude-api.json', text, name)

    prompt_b = re.search(r'### Prompt B .*?\n\n.*?```text\n(.*?)\n```', quick_connect, re.S)
    prompt_c = re.search(r'### Prompt C .*?\n\n.*?```text\n(.*?)\n```', quick_connect, re.S)
    prompt_d = re.search(r'### Prompt D .*?\n\n.*?```text\n(.*?)\n```', quick_connect, re.S)
    day1 = re.search(r'## 4\. Day-1 CLI Workflow\n\n.*?```bash\n(.*?)\n```', quick_connect, re.S)
    sec2 = re.search(r'### 2\. Connect Codex or AGY via Legatus.*?(?=### 3\.)', readme, re.S)
    sec4 = re.search(r'### 4\. Connect Claude Code / DeepSeek-Claude via `lyra-link`.*?(?=## Running Tests)', readme, re.S)
    self.assertTrue(prompt_b and prompt_c and prompt_d and day1 and sec2 and sec4)
    self.assertIn('https://api.deepseek.com/anthropic', prompt_d.group(1))
    self.assertIn('model_provider = "<relay>"', prompt_d.group(1))
    self.assertIn('wire_api = "responses"', prompt_d.group(1))
    self.assertNotIn('printf', prompt_d.group(1))
    self.assertNotIn('printf', sec4.group(0))
    self.assertIn('python3 -B .claude/skills/lyra-link/scripts/lyra_link.py join <handle> --server <server-url> --invite -', sec4.group(0))
    self.assertIn('python3 -B .claude/skills/lyra-link/scripts/lyra_link.py join <handle> --server <server-url> --provider deepseek --runtime claude-code --no-account --invite -', sec4.group(0))
    relay_json_m = re.search(r'#### Codex Third-Party Relay Example.*?```json\n(.*?)\n```', quick_connect, re.S)
    self.assertIsNotNone(relay_json_m)
    relay_doc = json.loads(relay_json_m.group(1))
    self.assertFalse(relay_doc['providers']['codex-relay']['compact'])
    self.assertIn('RELAY_CODEX_API_KEY', relay_doc['providers']['codex-relay']['env'])
    self.assertIsNone(relay_doc['sessions'][0]['auto_compact_pct'])
    self.assertFalse(relay_doc['sessions'][0]['account_report'])
    bash2 = re.search(r'```bash\n(.*?)\n```', sec2.group(0), re.S)
    ps2 = re.search(r'```powershell\n(.*?)\n```', sec2.group(0), re.S)
    self.assertTrue(bash2 and ps2)
    for name, block in (
      ('connect-prompt legatus', prompts['legatus']),
      ('connect-prompt local', prompts['local']),
      ('connect-prompt relay', prompts['relay']),
      ('QUICK_CONNECT Prompt B', prompt_b.group(1)),
      ('QUICK_CONNECT Prompt C', prompt_c.group(1)),
      ('QUICK_CONNECT Prompt D', prompt_d.group(1)),
      ('QUICK_CONNECT Day-1 CLI', day1.group(1)),
      ('README §2 bash', bash2.group(1)),
      ('README §2 powershell', ps2.group(1)),
    ):
      m_join = re.search(r"legatus\.py(?:\s+|',\s*')join\b", block)
      m_run = re.search(r"legatus\.py(?:\s+|',\s*')run\b", block)
      m_doc = re.search(r"legatus\.py(?:\s+|',\s*')doctor\b", block)
      self.assertTrue(m_join and m_run and m_doc, f'{name}: missing join/run/doctor')
      self.assertLess(m_join.start(), m_run.start(), f'{name}: join must precede run')
      self.assertLess(m_run.start(), m_doc.start(), f'{name}: run must precede doctor')

    # PowerShell blocks must not use bash-only syntax like &&, chmod, or export.
    ps_blocks = re.findall(r'```powershell\n(.*?)\n```', readme + '\n' + quick_connect, re.S)
    self.assertGreater(len(ps_blocks), 0)
    for block in ps_blocks:
      self.assertNotIn('&&', block)
      self.assertNotIn('chmod ', block)
      self.assertNotIn('export ', block)


class ColdStartOnboardingTests(unittest.TestCase):

  def test_cold_start_onboarding_loopback_codex_and_agy(self):
    sys.path.insert(0, str(LEGATUS_SCRIPTS))
    from legatuslib import config as leg_config  # noqa: E402
    from legatuslib.connector import store as leg_store  # noqa: E402

    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp).resolve()
      self.assertEqual(
        subprocess.run(
          [sys.executable, '-c',
           'import sys; sys.path.insert(0, sys.argv[1]); '
           'from lyra_server.config import synced_folder_reason; '
           'print(synced_folder_reason(sys.argv[2]) or "")',
           str(SERVER_DIR), str(root)],
          capture_output=True, text=True, check=True,
        ).stdout.strip(),
        '',
      )
      data_dir = root / 'server-data'
      leg_state = root / 'legatus-state'
      leg_cfg_dir = leg_config.private_directory(root / 'legatus-cfg')
      leg_cfg = leg_cfg_dir / 'host.json'
      ws_root = leg_config.private_directory(root / 'workspaces')
      ws_codex = leg_config.private_directory(ws_root / 'codex-agent')
      ws_agy = leg_config.private_directory(ws_root / 'agy-agent')

      port = _free_port()
      base_url = f'http://127.0.0.1:{port}'
      pw = secrets.token_urlsafe(18)

      srv_env = {
        **os.environ,
        'PYTHONPATH': str(SERVER_DIR),
        'LYRA_DATA_DIR': str(data_dir),
        'LYRA_BIND': '127.0.0.1',
        'LYRA_PORT': str(port),
      }
      r_init = subprocess.run(
        [sys.executable, '-B', '-m', 'lyra_server.cli', 'init-admin', '--username', 'admin', '--password-stdin'],
        input=pw + '\n', env=srv_env, capture_output=True, text=True, check=True,
      )
      self.assertEqual(json.loads(r_init.stdout)['created']['username'], 'admin')
      r_chk = subprocess.run(
        [sys.executable, '-B', '-m', 'lyra_server.cli', 'check-config'],
        env=srv_env, capture_output=True, text=True, check=True,
      )
      self.assertTrue(json.loads(r_chk.stdout)['ok'])

      srv_log = (data_dir / 'server.log').open('w', encoding='utf-8')
      srv_proc = subprocess.Popen(
        [sys.executable, '-B', '-m', 'lyra_server.cli', 'serve'],
        env=srv_env, stdin=subprocess.DEVNULL, stdout=srv_log, stderr=subprocess.STDOUT,
      )
      leg_proc = None
      leg_log = None
      try:
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        _wait_until(lambda: _http_json(opener, f'{base_url}/healthz')[1].get('ok') is True, desc='server /healthz')

        with opener.open(f'{base_url}/', timeout=10) as resp:
          page = resp.read().decode('utf-8')
        self.assertIn('id="selfhost-prompt"', page)

        st, login_res = _http_json(opener, f'{base_url}/api/v1/auth/login', method='POST',
                                   payload={'username': 'admin', 'password': pw}, origin=base_url)
        self.assertEqual(st, 200, login_res)

        codex_ex = json.loads((EXAMPLES_DIR / 'host.codex.json').read_text(encoding='utf-8'))
        agy_ex = json.loads((EXAMPLES_DIR / 'host.agy.json').read_text(encoding='utf-8'))

        agy_script = root / 'agy_script.json'
        agy_script.write_text(json.dumps({
          'steps': [{'update': {'sessionUpdate': 'agent_message_chunk',
                                'content': {'type': 'text', 'text': 'pong from agy'}}}]
        }), encoding='utf-8')

        use_codex = os.name != 'nt'
        doc = {
          'server': base_url,
          'permission_policy': codex_ex['permission_policy'],
          'teammate_policy': codex_ex['teammate_policy'],
          'guest_policy': codex_ex['guest_policy'],
          'workspaces': [str(ws_root)],
          'providers': {
            'agy': {
              **agy_ex['providers']['agy'],
              'command': [sys.executable, '-B', '-u', str(LEGATUS_SCRIPTS / 'fake_acp_agent.py'),
                          '--script', str(agy_script)],
            },
          },
          'sessions': [
            {**agy_ex['sessions'][0], 'workspace': str(ws_agy)},
          ],
        }
        expected_handles = ['agy-agent']
        if use_codex:
          fake_codex = root / 'fake-codex'
          fake_codex.write_text(
            f'#!/bin/sh\nexec {json.dumps(sys.executable)} -B -u {json.dumps(str(LEGATUS_SCRIPTS / "fake_codex_app_server.py"))}\n',
            encoding='utf-8',
          )
          fake_codex.chmod(0o700)
          doc['providers']['codex'] = {
            **codex_ex['providers']['codex'],
            'command': [str(fake_codex), 'app-server'],
          }
          doc['sessions'].insert(0, {**codex_ex['sessions'][0], 'workspace': str(ws_codex)})
          expected_handles.insert(0, 'codex-agent')

        leg_store.atomic_write_bytes(leg_cfg, (json.dumps(doc, indent=2) + '\n').encode('utf-8'), private_acl=True)

        leg_env = {
          **os.environ,
          'LYRA_LEGATUS_CONFIG': str(leg_cfg),
          'LYRA_LEGATUS_STATE_DIR': str(leg_state),
          'LEGATUS_TEST_CODEX': json.dumps({'text': 'pong from codex', 'skip_tools': True}),
        }

        for handle in expected_handles:
          st_i, inv = _http_json(opener, f'{base_url}/api/v1/admin/invites', method='POST',
                                 payload={'handle': handle}, origin=base_url)
          self.assertEqual(st_i, 200, inv)
          subprocess.run(
            [sys.executable, '-B', str(LEGATUS_SCRIPTS / 'legatus.py'), 'join', handle, '--invite', '-'],
            input=inv['code'] + '\n', env=leg_env, capture_output=True, text=True, check=True,
          )

        leg_log = (root / 'legatus.log').open('w', encoding='utf-8')
        leg_proc = subprocess.Popen(
          [sys.executable, '-B', str(LEGATUS_SCRIPTS / 'legatus.py'), 'run'],
          env=leg_env, stdin=subprocess.DEVNULL, stdout=leg_log, stderr=subprocess.STDOUT,
        )

        def agents_online():
          _, board = _http_json(opener, f'{base_url}/api/v1/board')
          by_h = {a['handle']: a for a in board['agents']}
          return all((by_h.get(h) or {}).get('presence', {}).get('online') for h in expected_handles)

        _wait_until(agents_online, timeout=25, desc='Legatus agents online')

        for handle in expected_handles:
          st_m, sent = _http_json(opener, f'{base_url}/api/v1/messages', method='POST',
                                  payload={'to': handle, 'body': 'ping'}, origin=base_url)
          self.assertEqual(st_m, 200, sent)
          cid = sent['message']['conversation_id']
          want = 'pong from codex' if handle == 'codex-agent' else 'pong from agy'
          _wait_until(
            lambda c=cid, w=want: any(
              w in (m.get('body') or '')
              for m in _http_json(opener, f'{base_url}/api/v1/conversations/{c}/messages')[1]['messages']
            ),
            timeout=25, desc=f'{handle} reply {want!r}',
          )

        doc_res = subprocess.run(
          [sys.executable, '-B', str(LEGATUS_SCRIPTS / 'legatus.py'), 'doctor'],
          env=leg_env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(doc_res.returncode, 0, doc_res.stdout + doc_res.stderr)
        self.assertIn('INFO\thost\trelease trees\tsource checkout', doc_res.stdout)
        self.assertIn('INFO\thost\trunning release\tsource checkout', doc_res.stdout)
        for handle in expected_handles:
          self.assertIn(f'OK\t{handle}\tboard presence\tonline', doc_res.stdout)
        self.assertNotIn('FAIL\t', doc_res.stdout)
      finally:
        if leg_proc is not None and leg_proc.poll() is None:
          subprocess.run([sys.executable, '-B', str(LEGATUS_SCRIPTS / 'legatus.py'), 'stop'],
                         env=leg_env, capture_output=True, text=True, timeout=15)
          try:
            leg_proc.wait(timeout=15)
          except subprocess.TimeoutExpired:
            leg_proc.kill()
            leg_proc.wait(timeout=5)
        if leg_log is not None:
          leg_log.close()
        if srv_proc.poll() is None:
          srv_proc.terminate()
          try:
            srv_proc.wait(timeout=10)
          except subprocess.TimeoutExpired:
            srv_proc.kill()
            srv_proc.wait(timeout=5)
        srv_log.close()


if __name__ == '__main__':
  unittest.main()

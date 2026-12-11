"""Reporting to Lyra: build a payload that fits Batch A's contract, and post it with the reporter token."""

import json
import re
import ssl
import urllib.error
import urllib.request

MAX_BODY = 20 * 1024
BUDGET = 18 * 1024            # leave room under the server's 20 KiB cap
MAX_CHECKS = 40
CHECK_NAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9 ._:/+-]*')
RUN_STATES = ('queued', 'running', 'passed', 'failed', 'error', 'cancelled')
CHECK_STATES = ('queued', 'running', 'passed', 'failed', 'skipped', 'flaky', 'error')


def clean_check(check):
  name = re.sub(r'[^A-Za-z0-9 ._:/+-]', ' ', str(check.get('name', '')))[:64].strip() or 'check'
  if not CHECK_NAME_RE.fullmatch(name):
    name = 'check'
  state = check.get('state') if check.get('state') in CHECK_STATES else 'error'
  out = {'name': name, 'state': state}
  ms = check.get('duration_ms')
  if type(ms) is int and 0 <= ms <= 24 * 3600 * 1000:
    out['duration_ms'] = ms
  if check.get('excerpt'):
    out['excerpt'] = check['excerpt']
  return out


def _size(payload):
  return len(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))


def fit(payload):
  """The payload with its checks and excerpts trimmed until it fits under the server's body cap."""
  payload = dict(payload)
  checks = [clean_check(c) for c in payload.get('checks') or []][:MAX_CHECKS]
  if 'checks' in payload:
    payload['checks'] = checks
  if _size(payload) <= BUDGET:
    return payload
  # Halve every excerpt, then keep only the excerpts of failures, then none.
  for step in ('halve', 'failures', 'none'):
    for c in checks:
      text = c.get('excerpt')
      if not text:
        continue
      if step == 'halve':
        c['excerpt'] = text.encode('utf-8')[:max(1, len(text.encode('utf-8')) // 2)].decode('utf-8', 'ignore')
      elif step == 'failures' and c['state'] not in ('failed', 'error'):
        del c['excerpt']
      elif step == 'none':
        del c['excerpt']
    if _size(payload) <= BUDGET:
      return payload
  return payload


class Reporter:
  def __init__(self, base_url, token, timeout=20):
    self.url = base_url.rstrip('/') + '/api/v1/ci/runs'
    self.token, self.timeout = token, timeout

  def post(self, payload):
    """(status, body dict). A network failure raises OSError for the caller's retry policy."""
    data = json.dumps(fit(payload), ensure_ascii=False).encode('utf-8')
    if len(data) > MAX_BODY:
      raise ValueError('the payload is still over 20 KiB after trimming')
    req = urllib.request.Request(self.url, data=data, method='POST', headers={
      'Content-Type': 'application/json', 'Authorization': f'Bearer {self.token}', 'User-Agent': 'lyra-fast-ci'})
    try:
      with urllib.request.urlopen(req, timeout=self.timeout, context=ssl.create_default_context()) as resp:
        return resp.status, json.loads(resp.read() or b'{}')
    except urllib.error.HTTPError as err:
      raw = err.read()
      try:
        return err.code, json.loads(raw or b'{}')
      except ValueError:
        return err.code, {}

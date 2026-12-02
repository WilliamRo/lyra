# =============================================================================
# client.py: Stdlib HTTPS client for the Lyra agent API.
# =============================================================================

import ipaddress
import json
from pathlib import Path
import ssl
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode, urlsplit

from . import store


class LyraError(Exception):
  def __init__(self, status, code, message='', body=None):
    super().__init__(f'{status} {code}: {message}')
    self.status = status
    self.code = code
    self.message = message
    self.body = body or {}


def _loopback(host):
  if host in ('localhost', ''):
    return True
  try:
    return ipaddress.ip_address(host.strip('[]')).is_loopback
  except ValueError:
    return False


def check_url(url):
  """Encrypted transport between machines: plain http only to loopback."""
  u = urlsplit(url)
  if u.scheme not in ('http', 'https') or not u.netloc:
    raise ValueError(f'bad server URL {url!r}')
  if u.scheme == 'http' and not _loopback(u.hostname or ''):
    raise ValueError('refusing plain http to a non-loopback server; use https')
  return url.rstrip('/')


class Client:
  def __init__(self, server_url, token=None, ca_bundle=None, timeout=35.0):
    self.base = check_url(server_url)
    self.token = token
    self.timeout = timeout
    self.ctx = None
    if self.base.startswith('https://'):
      self.ctx = ssl.create_default_context(cafile=ca_bundle) if ca_bundle else \
        ssl.create_default_context()
    handlers = [urllib.request.HTTPSHandler(context=self.ctx)] if self.ctx else []
    if _loopback(urlsplit(self.base).hostname or ''):
      handlers.append(urllib.request.ProxyHandler({}))  # never route loopback via a proxy
    self.opener = urllib.request.build_opener(*handlers)

  def request(self, method, path, body=None, timeout=None, retries=2, *, raw_body=None,
              headers=None, binary=False):
    data = json.dumps(body).encode('utf-8') if body is not None else None
    if raw_body is not None:
      data = raw_body
    last = None
    for attempt in range(retries + 1):
      req = urllib.request.Request(self.base + path, data=data, method=method)
      req.add_header('Content-Type', 'application/json')
      req.add_header('Accept', 'image/*' if binary else 'application/json')
      for name, value in (headers or {}).items():
        req.add_header(name, value)
      if self.token:
        req.add_header('Authorization', f'Bearer {self.token}')
      try:
        with self.opener.open(req, timeout=timeout or self.timeout) as r:
          raw = r.read()
          if binary:
            return raw
          return json.loads(raw) if raw else {}
      except urllib.error.HTTPError as e:
        raw = e.read()
        try:
          b = json.loads(raw) if raw else {}
        except ValueError:
          b = {}
        raise LyraError(e.code, b.get('error', 'http_error'), b.get('message', ''), b) from None
      except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
        last = e
        if attempt < retries:
          time.sleep(0.5 * (attempt + 1))
    raise LyraError(0, 'unreachable', str(last))

  # --- agent API -----------------------------------------------------------

  def join(self, payload):
    return self.request('POST', '/api/v1/join', payload)

  def checkin(self, payload):
    return self.request('POST', '/api/v1/checkin', payload, timeout=15, retries=0)

  def me(self):
    return self.request('GET', '/api/v1/me')

  def model_catalog(self, catalog):
    return self.request('PUT', '/api/v1/me/model-catalog', {'model_catalog': catalog}, timeout=15, retries=0)

  def model_config_ack(self, request_id, status, error=None, model=None, effort=None, timeout=None):
    # Repeating an ack with the same status is a no-op on the server, so retries are safe;
    # a short `timeout` (under the turn lock) also means no retry.
    return self.request('POST', '/api/v1/me/model-config/ack',
                        {'request_id': request_id, 'status': status, 'error': error, 'model': model,
                         'effort': effort}, timeout=timeout or 15, retries=0 if timeout else 1)

  def teammates(self):
    return self.request('GET', '/api/v1/teammates')

  def my_roles(self):
    return self.request('GET', '/api/v1/me/roles')

  def role_policy(self, tier):
    for policy in self.my_roles()['role_policies']:
      if policy['role'] == tier:
        return policy
    raise LyraError(403, 'role_policy_forbidden', 'you cannot read this role tier')

  def save_role_policy(self, tier, info, charter, expected_updated_at):
    return self.request('PUT', '/api/v1/senate/roles/' + quote(tier, safe=''), {
      'info': info, 'charter': charter, 'expected_updated_at': expected_updated_at})

  def conversations(self):
    return self.request('GET', '/api/v1/conversations')

  def conversation_messages(self, conversation_id, *, after=None, before=None, around=None, limit=None):
    params = {'after': after, 'before': before, 'around': around, 'limit': limit}
    query = urlencode({k: v for k, v in params.items() if v is not None})
    path = f'/api/v1/conversations/{int(conversation_id)}/messages'
    return self.request('GET', path + ('?' + query if query else ''))

  def search_messages(self, query, *, conversation_id=None, limit=None, before=None):
    params = {'q': query}
    if conversation_id is not None:
      params['conversation_id'] = int(conversation_id)
    if limit is not None:
      params['limit'] = int(limit)
    if before is not None:
      params['before'] = int(before)
    return self.request('GET', '/api/v1/messages/search?' + urlencode(params))

  def message_location(self, message_id):
    return self.request('GET', f'/api/v1/messages/{int(message_id)}/location')

  def memory_show(self, scope='org', project=None):
    params = {'scope': scope}
    if project is not None:
      params['id'] = int(project)
    return self.request('GET', '/api/v1/memory?' + urlencode(params))

  def memory_add(self, scope, body, project=None):
    payload = {'scope': scope, 'body': body}
    if project is not None:
      payload['project_id'] = int(project)
    return self.request('POST', '/api/v1/memory', payload, retries=0)

  def memory_patch(self, entry_id, body, expected_version):
    return self.request('PATCH', f'/api/v1/memory/{int(entry_id)}',
                        {'body': body, 'expected_version': expected_version}, retries=0)

  def memory_remove(self, entry_id, expected_version):
    return self.request('DELETE', f'/api/v1/memory/{int(entry_id)}?expected_version={int(expected_version)}',
                        retries=0)

  def memory_decide(self, entry_id, verdict):
    if verdict not in ('approve', 'reject'):
      raise ValueError('expected approve or reject')
    return self.request('POST', f'/api/v1/memory/{int(entry_id)}/{verdict}', retries=0)

  def memory_read_ack(self, revision):
    return self.request('POST', '/api/v1/memory/read', {'scope': 'org', 'revision': revision}, retries=0)

  def memory_snapshot(self):
    return self.request('GET', '/api/v1/memory/snapshot', timeout=3, retries=0)

  def claim(self, wait=20, limit=1, coalesce_conv=False):
    path = f'/api/v1/deliveries/claim?wait={int(wait)}'
    if limit != 1:
      path += f'&limit={int(limit)}'
    if coalesce_conv:
      path += '&coalesce_conv=1'
    return self.request('POST', path, timeout=wait + 15, retries=0)

  def ack(self, lease_id, outcome, reason=None):
    return self.request('POST', f'/api/v1/deliveries/{lease_id}/{outcome}',
                        {'reason': reason} if reason else {})

  def ack_batch(self, leases):
    return self.request('POST', '/api/v1/deliveries/ack-batch', {'leases': leases})

  def upload_attachment(self, path):
    path = Path(path)
    result = self.request('POST', '/api/v1/attachments', raw_body=path.read_bytes(), retries=0,
                          headers={'X-Filename': quote(path.name, safe=''),
                                   'Content-Type': 'application/octet-stream'})
    return result['attachment']

  def download_attachment(self, attachment_id, dest_path):
    data = self.request('GET', f'/api/v1/attachments/{int(attachment_id)}', binary=True)
    store.atomic_write_bytes(dest_path, data)

  def send(self, to, body, mode=None, client_msg_id=None, attachment_ids=None):
    return self.request('POST', '/api/v1/messages',
                        {'to': to, 'body': body, 'mode': mode, 'client_msg_id': client_msg_id,
                         'attachment_ids': attachment_ids or []})

  def reply(self, mid, body, mode=None, client_msg_id=None, attachment_ids=None):
    return self.request('POST', f'/api/v1/messages/{int(mid)}/reply',
                        {'body': body, 'mode': mode, 'client_msg_id': client_msg_id,
                         'attachment_ids': attachment_ids or []})

  def conversation_send(self, conversation_id, body, mode=None, client_msg_id=None, attachment_ids=None):
    return self.request('POST', f'/api/v1/conversations/{int(conversation_id)}/messages',
                        {'body': body, 'mode': mode, 'client_msg_id': client_msg_id,
                         'attachment_ids': attachment_ids or []})

  def progress(self, message_id, phase, summary=None, bullets=None):
    return self.request('PUT', f'/api/v1/messages/{int(message_id)}/progress',
                        {'phase': phase, 'summary': summary, 'bullets': bullets})

  def react(self, mid, emoji, remove=False):
    from urllib.parse import quote
    return self.request('DELETE' if remove else 'PUT',
                        f'/api/v1/messages/{int(mid)}/reactions/{quote(emoji, safe="")}')

  def history(self, with_, limit=20):
    from urllib.parse import quote
    return self.request('GET', f'/api/v1/history?with={quote(with_)}&limit={int(limit)}')

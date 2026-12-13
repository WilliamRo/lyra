# =============================================================================
# client.py: Stdlib HTTPS client for the Lyra agent API.
# =============================================================================

import http.client
import ipaddress
import json
import os
import stat
from pathlib import Path
import ssl
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode, urlsplit

from . import store


FILE_TYPES = {'.bundle': 'application/x-git-bundle', '.patch': 'text/x-patch', '.txt': 'text/plain'}
_UNSET = object()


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
              headers=None, binary=False, ensure_ascii=True):
    data = json.dumps(body, ensure_ascii=ensure_ascii).encode('utf-8') if body is not None else None
    if raw_body is not None:
      data = raw_body
    last = None
    for attempt in range(retries + 1):
      req = urllib.request.Request(self.base + path, data=data, method=method)
      req.add_header('Content-Type', 'application/json')
      req.add_header('Accept', '*/*' if binary else 'application/json')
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
      except (urllib.error.URLError, ConnectionError, TimeoutError, OSError, http.client.HTTPException) as e:
        last = e
        if attempt < retries:
          time.sleep(0.5 * (attempt + 1))
    raise LyraError(0, 'unreachable', str(last))

  # --- agent API -----------------------------------------------------------

  def join(self, payload):
    return self.request('POST', '/api/v1/join', payload)

  def checkin(self, payload, *, timeout=15):
    return self.request('POST', '/api/v1/checkin', payload, timeout=timeout, retries=0)

  def me(self, *, timeout=None, retries=2):
    return self.request('GET', '/api/v1/me', timeout=timeout, retries=retries)

  def update_avatar(self, *, icon=None, color=None, image=None, reset=False, target_handle=None):
    preset = {k: v for k, v in (('icon', icon), ('color', color)) if v is not None}
    if sum((bool(preset), image is not None, reset)) != 1:
      raise ValueError('choose --icon and/or --color, --image, or --reset')
    path = '/api/v1/agent/avatar'
    if target_handle is not None:
      path += '?' + urlencode({'target_handle': target_handle})
    if reset:
      return self.request('DELETE', path, retries=0)
    if preset:
      return self.request('PATCH', path, preset, retries=0)
    picture = Path(image)
    if not picture.is_file():
      raise ValueError('choose a regular image file')
    limit = self.request('GET', '/api/v1/attachments/limits').get('max_avatar_bytes', 512 * 1024)
    with picture.open('rb') as source:
      info = os.fstat(source.fileno())
      if not stat.S_ISREG(info.st_mode):
        raise ValueError('choose a regular image file')
      if info.st_size > limit:
        raise ValueError(f'image exceeds the {limit}-byte avatar limit')
      data = source.read(limit + 1)
      if len(data) != info.st_size:
        raise ValueError('avatar changed while reading')
    return self.request('POST', path, raw_body=data, retries=0, headers={'Content-Type': 'application/octet-stream'})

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

  def memory_show(self, scope='org', project=None, tier=None, agent_id=None):
    params = {'scope': scope}
    if project is not None:
      params['id'] = int(project)
    if tier is not None:
      params['tier'] = tier
    if agent_id is not None:
      params['agent_id'] = int(agent_id)
    return self.request('GET', '/api/v1/memory?' + urlencode(params))

  def memory_add(self, scope, body, project=None, tier=None, agent_id=None):
    payload = {'scope': scope, 'body': body}
    if project is not None:
      payload['project_id'] = int(project)
    if tier is not None:
      payload['tier'] = tier
    if agent_id is not None:
      payload['agent_id'] = int(agent_id)
    return self.request('POST', '/api/v1/memory', payload, retries=0)

  def memory_patch(self, entry_id, body, expected_version):
    return self.request('PATCH', f'/api/v1/memory/{int(entry_id)}',
                        {'body': body, 'expected_version': expected_version}, retries=0)

  def memory_remove(self, entry_id, expected_version):
    return self.request('DELETE', f'/api/v1/memory/{int(entry_id)}?expected_version={int(expected_version)}',
                        retries=0)

  def memory_decide(self, entry_id, verdict, expected_version=None):
    if verdict not in ('approve', 'reject'):
      raise ValueError('expected approve or reject')
    if expected_version is not None:
      return self.request('POST', f'/api/v1/memory/{int(entry_id)}/{verdict}',
                          {'expected_version': int(expected_version)}, retries=0)
    return self.request('POST', f'/api/v1/memory/{int(entry_id)}/{verdict}', retries=0)

  def diary_list(self, *, q=None, tag=None, task_id=None, since=None, until=None,
                 page=1, limit=10, agent_id=None):
    params = {
      'q': q, 'tag': tag,
      'task_id': int(task_id) if task_id is not None else None,
      'from': since, 'to': until,
      'page': int(page), 'limit': int(limit),
      'agent_id': int(agent_id) if agent_id is not None else None,
    }
    query = urlencode({k: v for k, v in params.items() if v is not None and v != ''})
    return self.request('GET', '/api/v1/diary' + ('?' + query if query else ''))

  def diary_add(self, body, *, tags=None, task_id=None, message_id=None):
    payload = {'body': body}
    if tags is not None:
      payload['tags'] = list(tags)
    if task_id is not None:
      payload['task_id'] = int(task_id)
    if message_id is not None:
      payload['message_id'] = int(message_id)
    return self.request('POST', '/api/v1/diary', payload, retries=0)

  def diary_edit(self, entry_id, body=None, expected_version=None, *,
                 tags=None, task_id=None, message_id=None):
    if expected_version is None:
      raise ValueError('--expected-version is required')
    payload = {'expected_version': int(expected_version)}
    if body is not None:
      payload['body'] = body
    if tags is not None:
      payload['tags'] = list(tags)
    if task_id is not None:
      payload['task_id'] = int(task_id)
    if message_id is not None:
      payload['message_id'] = int(message_id)
    return self.request('PATCH', f'/api/v1/diary/{int(entry_id)}', payload, retries=0)

  def diary_delete(self, entry_id, expected_version):
    return self.request('DELETE', f'/api/v1/diary/{int(entry_id)}?expected_version={int(expected_version)}',
                        retries=0)

  def withdraw_card(self, message_id, card_index=0):
    return self.request('POST', f'/api/v1/questions/{int(message_id)}/{int(card_index)}/withdraw', {})

  def memory_delta(self, known=None, known_skills=None):
    payload = {} if known is None else {'known': known}
    if known_skills is not None:
      payload['known_skills'] = known_skills
    return self.request('POST', '/api/v1/memory/delta', payload, timeout=3, retries=0)

  def memory_read_ack(self, revision, scope='org', project_id=None, skill_revision=None):
    payload = {'scope': scope, 'revision': revision}
    if project_id is not None:
      payload['project_id'] = project_id
    if skill_revision is not None:
      payload['skill_revision'] = skill_revision
    return self.request('POST', '/api/v1/memory/read', payload, timeout=3, retries=0)

  def memory_snapshot(self):
    return self.request('GET', '/api/v1/memory/snapshot', timeout=3, retries=0)

  def skill_list(self, scope=None, project_id=None, tier=None, agent_id=None,
                 status=None, q=None, include_body=False):
    params = {}
    if scope is not None:
      params['scope'] = scope
    if project_id is not None:
      params['project_id'] = int(project_id)
    if tier is not None:
      params['tier'] = tier
    if agent_id is not None:
      params['agent_id'] = int(agent_id)
    if status is not None:
      params['status'] = status
    if q is not None and q != '':
      params['q'] = q
    if include_body:
      params['include_body'] = '1'
    query = urlencode(params)
    return self.request('GET', '/api/v1/skills' + ('?' + query if query else ''))

  def skill_get(self, skill_id=None, *, scope=None, slug=None,
                project_id=None, tier=None, agent_id=None):
    if skill_id is not None:
      return self.request('GET', f'/api/v1/skills/{int(skill_id)}')
    params = {'scope': scope, 'slug': slug}
    if project_id is not None:
      params['project_id'] = int(project_id)
    if tier is not None:
      params['tier'] = tier
    if agent_id is not None:
      params['agent_id'] = int(agent_id)
    return self.request('GET', '/api/v1/skills/lookup?' + urlencode(params))

  def skill_add(self, scope, slug, title, when_to_use, body,
                project_id=None, tier=None, agent_id=None):
    payload = {'scope': scope, 'slug': slug, 'title': title,
               'when_to_use': when_to_use, 'body': body}
    if project_id is not None:
      payload['project_id'] = int(project_id)
    if tier is not None:
      payload['tier'] = tier
    if agent_id is not None:
      payload['agent_id'] = int(agent_id)
    return self.request('POST', '/api/v1/skills', payload, retries=0, ensure_ascii=False)

  def skill_edit(self, skill_id, expected_version, *, slug=None, title=None,
                 when_to_use=None, body=None):
    payload = {'expected_version': int(expected_version)}
    for key, val in (('slug', slug), ('title', title),
                     ('when_to_use', when_to_use), ('body', body)):
      if val is not None:
        payload[key] = val
    return self.request('PATCH', f'/api/v1/skills/{int(skill_id)}', payload, retries=0,
                        ensure_ascii=False)

  def skill_action(self, skill_id, action, expected_version):
    if action not in ('archive', 'restore', 'approve', 'reject'):
      raise ValueError('expected archive, restore, approve or reject')
    return self.request('POST', f'/api/v1/skills/{int(skill_id)}/{action}',
                        {'expected_version': int(expected_version)}, retries=0)

  def skill_archive(self, skill_id, expected_version):
    return self.skill_action(skill_id, 'archive', expected_version)

  def skill_restore(self, skill_id, expected_version):
    return self.skill_action(skill_id, 'restore', expected_version)

  def skill_approve(self, skill_id, expected_version):
    return self.skill_action(skill_id, 'approve', expected_version)

  def skill_reject(self, skill_id, expected_version):
    return self.skill_action(skill_id, 'reject', expected_version)

  def skill_delete(self, skill_id, expected_version):
    return self.request('DELETE', f'/api/v1/skills/{int(skill_id)}?expected_version={int(expected_version)}',
                        retries=0)

  def claim(self, wait=20, limit=1, coalesce_conv=False):
    path = f'/api/v1/deliveries/claim?wait={int(wait)}'
    if limit != 1:
      path += f'&limit={int(limit)}'
    if coalesce_conv:
      path += '&coalesce_conv=1'
    return self.request('POST', path, timeout=wait + 15, retries=0)

  def ack(self, lease_id, outcome, reason=None, *, timeout=None):
    return self.request('POST', f'/api/v1/deliveries/{lease_id}/{outcome}',
                        {'reason': reason} if reason else {}, timeout=timeout)

  def ack_batch(self, leases, *, anchor_lease_id=None, timeout=None):
    payload = {'leases': leases}
    if anchor_lease_id is not None:
      payload['anchor_lease_id'] = anchor_lease_id
    return self.request('POST', '/api/v1/deliveries/ack-batch', payload, timeout=timeout)

  def control_wait(self, wait=25, cursor=None, *, timeout=None):
    params = {'wait': int(wait)}
    if cursor is not None:
      params['cursor'] = cursor
    return self.request('GET', '/api/v1/me/control/wait?' + urlencode(params),
                        timeout=timeout if timeout is not None else int(wait) + 10, retries=0)

  def steer_ack(self, request_id, status, note=None, *, timeout=None):
    payload = {'request_id': request_id, 'status': status}
    if note is not None:
      payload['note'] = note
    return self.request('POST', '/api/v1/me/steer/ack', payload,
                        timeout=timeout or 10, retries=0 if timeout else 1)

  def upload_attachment(self, path, *, file=False):
    path = Path(path)
    mime = 'application/octet-stream'
    if file:
      mime = FILE_TYPES.get(path.suffix.lower())
      if not mime:
        raise ValueError('Only .bundle, .patch and .txt files')
    limit_key = 'max_file_attachment_bytes' if file else 'max_attachment_bytes'
    try:
      limit = self.request('GET', '/api/v1/attachments/limits')[limit_key]
    except LyraError as e:
      if e.status not in (404, 405):
        raise
      limit = None  # Older servers still enforce their own limit when receiving a stream.
    with path.open('rb') as source:
      info = os.fstat(source.fileno())
      if not stat.S_ISREG(info.st_mode):
        raise ValueError('choose a regular file to upload')
      size = info.st_size
      if limit is not None and size > limit:
        raise ValueError(f'{path.name} exceeds the {limit}-byte attachment limit')
      def chunks():
        remaining = size
        while remaining:
          data = source.read(min(65536, remaining))
          if not data:
            raise ValueError('attachment changed while uploading')
          remaining -= len(data)
          yield data
      result = self.request('POST', '/api/v1/attachments', raw_body=chunks(), retries=0,
                            headers={'X-Filename': quote(path.name, safe=''), 'Content-Type': mime,
                                     'Content-Length': str(size)})
    return result['attachment']

  def download_attachment(self, attachment_id, dest_path):
    path = store.private_attachment_path(dest_path)
    data = self.request('GET', f'/api/v1/attachments/{int(attachment_id)}', binary=True)
    store.atomic_write_bytes(path, data, private_acl=True)

  def send(self, to, body, mode=None, client_msg_id=None, attachment_ids=None):
    return self.request('POST', '/api/v1/messages',
                        {'to': to, 'body': body, 'mode': mode, 'client_msg_id': client_msg_id,
                         'attachment_ids': attachment_ids or []})

  def reply(self, mid, body, mode=None, client_msg_id=None, attachment_ids=None, *, hook_fallback=False):
    payload = {'body': body, 'mode': mode, 'client_msg_id': client_msg_id, 'attachment_ids': attachment_ids or []}
    if hook_fallback:
      payload['hook_fallback'] = True
    return self.request('POST', f'/api/v1/messages/{int(mid)}/reply', payload)

  def conversation_send(self, conversation_id, body, mode=None, client_msg_id=None, attachment_ids=None):
    return self.request('POST', f'/api/v1/conversations/{int(conversation_id)}/messages',
                        {'body': body, 'mode': mode, 'client_msg_id': client_msg_id,
                         'attachment_ids': attachment_ids or []})

  def progress(self, message_id, phase, summary=None, bullets=None, *, owner_progress=None, timeout=None, unless_done=False):
    payload = {'phase': phase, 'summary': summary, 'bullets': bullets}
    if owner_progress is not None:
      payload['owner_progress'] = owner_progress
    if unless_done:
      payload['unless_done'] = True
    return self.request('PUT', f'/api/v1/messages/{int(message_id)}/progress',
                        payload, timeout=timeout, retries=2 if timeout is None else 0)

  def react(self, mid, emoji, remove=False):
    from urllib.parse import quote
    return self.request('DELETE' if remove else 'PUT',
                        f'/api/v1/messages/{int(mid)}/reactions/{quote(emoji, safe="")}')

  def history(self, with_, limit=20):
    from urllib.parse import quote
    return self.request('GET', f'/api/v1/history?with={quote(with_)}&limit={int(limit)}')

  def task_timeline(self, task_id):
    return self.request('GET', f'/api/v1/tasks/{int(task_id)}/timeline')

  def timeline_correct(self, task_id, span_ref, lane, expected_lane, expected_id, reason, evidence_id, idem):
    data = {'action': 'reverse' if lane is None else 'reclassify', 'span_ref': span_ref,
            'expected_from_lane': expected_lane, 'expected_correction_id': expected_id,
            'reason': reason, 'idempotency_key': idem}
    if evidence_id is not None:
      data['evidence_message_id'] = evidence_id
    if lane is not None:
      data['to_lane'] = lane
    return self.request('POST', f'/api/v1/tasks/{int(task_id)}/gantt-corrections', data)

  def ci_runs(self, task_id=None, branch=None, limit=None):
    """Fast-CI runs the caller may read (GET /api/v1/ci/runs): the newest per branch plus recent history."""
    query = []
    if task_id is not None:
      query.append(f'task_id={int(task_id)}')
    if branch is not None:
      query.append('branch=' + quote(str(branch), safe=''))
    if limit is not None:
      query.append(f'limit={int(limit)}')
    return self.request('GET', '/api/v1/ci/runs' + ('?' + '&'.join(query) if query else ''))

  def task_event(self, task_id, summary, *, kind='milestone', stage=None, verdict=None, detail=None,
                 source_message_id=None, artifact_refs=None, visibility=None, handoff_to=_UNSET,
                 worker_ids=None, idempotency_key=None):
    payload = {'summary': summary}
    if kind is not None:
      payload['kind'] = kind
    if stage is not None:
      payload['stage'] = stage
    if verdict is not None:
      payload['verdict'] = verdict
    if detail is not None:
      payload['detail'] = detail
    if source_message_id is not None:
      payload['source_message_id'] = int(source_message_id)
    if artifact_refs is not None:
      payload['artifact_refs'] = artifact_refs
    if visibility is not None:
      payload['visibility'] = visibility
    if handoff_to is not _UNSET:
      payload['handoff_to'] = int(handoff_to) if handoff_to is not None else None
    if worker_ids is not None:
      payload['worker_ids'] = [int(i) for i in worker_ids]
    if idempotency_key is not None:
      payload['idempotency_key'] = idempotency_key
    return self.request('POST', f'/api/v1/tasks/{int(task_id)}/history', payload,
                        retries=2 if idempotency_key else 0)

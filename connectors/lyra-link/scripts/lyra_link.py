# =============================================================================
# lyra_link.py: CLI for the lyra-link Claude Code connector (stdlib only).
# =============================================================================

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lyralib import activity, daemon, echo, link, questions, store, stream, turnstate  # noqa: E402
from lyralib.client import ATTACHMENT_QUERIES, _UNSET, LyraError  # noqa: E402


SCRIPT = Path(__file__).resolve()


def out(obj):
  print(json.dumps(obj, ensure_ascii=False, indent=1))


def _ago(ts, now):
  if not isinstance(ts, (int, float)):
    return 'unknown time'
  secs = max(0, int(now - ts))
  if secs < 90:
    return f'{secs}s ago'
  if secs < 5400:
    return f'{secs // 60}m ago'
  return f'{secs // 3600}h ago' if secs < 172800 else f'{secs // 86400}d ago'


def ci_summary(data, now=None, *, checks=False):
  """A short human reading of GET /api/v1/ci/runs: one line per branch, then the first failure of a red run."""
  now = time.time() if now is None else now
  latest = (data or {}).get('latest') or []
  runs = {r.get('id'): r for r in (data or {}).get('runs') or []}
  if not latest:
    return 'No CI runs.'
  lines = []
  for r in latest:
    full = runs.get(r.get('id')) or {}
    counts = r.get('counts') or {}
    line = (f"{r.get('state', '?').upper():9} {r.get('branch')} @ {str(r.get('commit_sha') or '')[:7]}  "
            f"{counts.get('passed', 0)}/{counts.get('total', 0)} checks passed")
    if counts.get('failed'):
      line += f", {counts['failed']} failed"
    extras = []
    tree_sha = r.get('tree_sha') or full.get('tree_sha')
    base_sha = r.get('base_main_sha') or full.get('base_main_sha')
    if tree_sha:
      extras.append(f"tree {str(tree_sha)[:7]}")
    if base_sha:
      extras.append(f"base {str(base_sha)[:7]}")
    if r.get('cold_gzip_bytes') is not None:
      extras.append(f"cold gzip {r['cold_gzip_bytes']}")
    if r.get('audit_findings') is not None:
      extras.append(f"audit findings {r['audit_findings']}")
    if r.get('tier0_eligible') is not None:
      extras.append('Tier 0 eligible' if r['tier0_eligible'] else 'not Tier 0')
    line += f"  [{', '.join(extras)}]" if extras else ''
    lines.append(f"{line}  ({_ago(r.get('updated_at'), now)})")
    if checks:
      for c in full.get('checks') or []:
        if not isinstance(c, dict):
          continue
        detail = f"    {str(c.get('state') or '?').upper():9} {c.get('name') or '?'}"
        if c.get('duration_ms') is not None:
          detail += f"  {c['duration_ms']} ms"
        excerpt = (c.get('excerpt') or '').strip().splitlines()
        if excerpt:
          detail += f" - {excerpt[0][:160]}"
        lines.append(detail)
    bad = next((c for c in full.get('checks') or [] if c.get('state') in ('failed', 'error')), None)
    if bad:
      first = (bad.get('excerpt') or '').strip().splitlines()[:1]
      lines.append(f"    first failure: {bad.get('name')}" + (f" - {first[0][:160]}" if first else ''))
  return '\n'.join(lines)


def _client_and_meta(handle):
  return daemon.client_for(handle)


def _client(handle):
  c, _cfg, _ = daemon.client_for(handle)
  return c


def _resolve_handoff_target(client, cfg, creds, raw, task_id=None):
  cleaned = str(raw or '').strip()
  if cleaned.startswith('@'):
    cleaned = cleaned[1:].strip()
  if not cleaned:
    raise ValueError('--handoff cannot be empty')
  if cleaned.lower() in ('none', 'clear'):
    return None
  if cleaned.isdigit():
    val = int(cleaned)
    if val <= 0:
      raise ValueError('--handoff principal ID must be positive')
    return val
  low = cleaned.lower()
  self_handle = str(cfg.get('handle') or creds.get('handle') or '').lower()
  if low == self_handle and (creds.get('principal_id') or cfg.get('principal_id')):
    return int(creds.get('principal_id') or cfg.get('principal_id'))

  def _id_from_rows(rows):
    for row in rows or []:
      if not isinstance(row, dict) or str(row.get('handle') or '').lower() != low:
        continue
      val = row.get('id') or row.get('principal_id')
      if val is not None:
        try:
          return int(val)
        except (TypeError, ValueError):
          continue
    return None

  # Live /api/v1/teammates rows may omit `id`/`principal_id`; keep them first for compatibility.
  try:
    data = client.teammates()
    found = _id_from_rows(data.get('teammates') if isinstance(data, dict) else data)
    if found is not None:
      return found
  except (LyraError, AttributeError, TypeError, ValueError, KeyError):
    pass

  # Resolve through project members (and task assignees/leaders exposed in the same view).
  try:
    data = client.projects()
    projects = data.get('projects') if isinstance(data, dict) else data
    for project in projects or []:
      if not isinstance(project, dict):
        continue
      found = _id_from_rows(project.get('members'))
      if found is not None:
        return found
      pm = project.get('pm')
      if isinstance(pm, dict):
        found = _id_from_rows([pm])
        if found is not None:
          return found
      for task in project.get('tasks') or []:
        if not isinstance(task, dict):
          continue
        found = _id_from_rows(task.get('assignees'))
        if found is not None:
          return found
        for key in ('leader', 'active_worker'):
          person = task.get(key)
          if isinstance(person, dict):
            found = _id_from_rows([person])
            if found is not None:
              return found
  except (LyraError, AttributeError, TypeError, ValueError, KeyError):
    pass

  if task_id is not None:
    try:
      timeline = client.task_timeline(task_id)
      if isinstance(timeline, dict):
        found = _id_from_rows(timeline.get('people'))
        if found is not None:
          return found
    except (LyraError, AttributeError, TypeError, ValueError, KeyError):
      pass

  try:
    data = client.conversations()
    conversations = data.get('conversations') if isinstance(data, dict) else data
    for conversation in conversations or []:
      if not isinstance(conversation, dict):
        continue
      found = _id_from_rows(conversation.get('members'))
      if found is not None:
        return found
  except (LyraError, AttributeError, TypeError, ValueError, KeyError):
    pass

  raise ValueError(f'unknown handoff handle: {raw}')


def _resolve(handle):
  if handle:
    return handle
  from lyralib import procwatch
  pid = procwatch.find_owner()
  h = store.linked_handle_for_pid(pid) if pid else None
  if not h:
    raise RuntimeError('no handle given and this session is not linked')
  return h


class AttachmentArgument(argparse.Action):
  def __call__(self, parser, namespace, value, option_string=None):
    parts = list(getattr(namespace, self.dest, None) or [])
    parts.append((option_string, value))
    setattr(namespace, self.dest, parts)


def message_parts(args, client):
  body = sys.stdin.read() if args.stdin else ''
  if not body.strip() and not args.attachments:
    raise ValueError('provide a message with --stdin or attach with --image PATH or --file PATH')
  return body, [client.upload_attachment(path, file=flag == '--file')['id']
                for flag, path in (args.attachments or [])]


def attachment_read(args):
  """Never pass a remote body, filename or exception text through to the CLI."""
  try:
    if args.variant != 'metadata':
      store.attachment_directory_path(args.handle)  # Reject redirected and synced targets before HTTP.
    client, cfg, creds = _client_and_meta(args.handle)
    if creds.get('principal', {}).get('handle') != args.handle:
      raise ValueError('attachment identity mismatch')
    images = cfg.get('supports_images', True) is True
    files = cfg.get('supports_files', images) is True
    allowed = {mime for mime in stream.ATTACHMENT_EXTS
               if (images if mime.startswith('image/') else files)}
    if args.variant != 'metadata' and not allowed:
      raise ValueError('attachments disabled')
    result = client.read_attachment(args.id, args.variant, allowed)
    if args.variant == 'metadata':
      return result
    mime, data = result
    path = store.save_new_attachment(args.handle, stream.ATTACHMENT_EXTS[mime], data)
    return {'id': args.id, 'variant': args.variant, 'mime_type': mime,
            'size_bytes': len(data), 'local_path': str(path)}
  except LyraError as exc:
    raise LyraError(exc.status, 'attachment_read_failed', 'Attachment read failed') from None
  except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
    raise ValueError('Cannot read attachment. Check linked identity, capabilities and private storage.') from None


TURN_READS = {'history', 'conversation-messages', 'search-messages', 'check', 'conversations', 'attachment-read'}
TURN_POSTS = {'send', 'reply', 'ask-owner', 'widget-send', 'widget-action', 'widget-chat'}


def managed_access(args, root):
  if args.cmd not in TURN_READS | TURN_POSTS:
    return None
  access = turnstate.cli_access(root, args.handle)
  if access is None:
    return None
  state = access.state
  conv = getattr(args, 'conversation', None)
  if args.cmd in ('widget-action', 'widget-chat'):
    conv = _client(args.handle).message_location(args.message)['conversation_id']
  if args.cmd == 'reply' or (args.cmd == 'ask-owner' and args.to is not None):
    if args.to in state['message_ids']:
      access.account('active_reply')
    conv = _client(args.handle).message_location(args.to)['conversation_id']
  if args.cmd == 'history' or (args.cmd == 'send' and conv is None):
    peer = args.with_ if args.cmd == 'history' else args.to
    if not turnstate.direct_peer(state, peer):
      return None
  elif conv is not None and conv != state['conversation_id']:
    return None
  if args.cmd in TURN_READS or (args.cmd == 'widget-chat' and args.list):
    access.account('read', vars(args))
    reads = int((access.state or {}).get('reads') or 0)
    remaining = max(0, turnstate.READ_LIMIT - reads)
    print(f'lyra-link: read budget {reads}/{turnstate.READ_LIMIT} used '
          f'({remaining}/{turnstate.READ_LIMIT} remaining)', file=sys.stderr)
    return None
  access.account('post')
  return access


def post_message(args, access):
  """Reserve before upload; release on definite failure, retain uncertain writes."""
  try:
    if args.cmd in ('widget-send', 'widget-action', 'widget-chat'):
      result = widget_command(args, access)
    else:
      result = _dispatch_message(args, access)
  except BaseException as exc:
    if access:
      definite = isinstance(exc, LyraError) and 400 <= exc.status < 500
      access.finish(ambiguous=access.dispatched and not definite)
    raise
  if access:
    access.finish(sent=True)
  return result


def ask_owner_spec(args):
  if not args.stdin:
    return questions.spec_from_flags(args.title, args.question, args.option, args.multi, args.prompt, args.note)
  try:
    return json.loads(sys.stdin.read())
  except ValueError as exc:
    raise ValueError('ask-owner needs valid JSON on stdin: '
                     '{title, evidence, questions:[{id,label,type,options,allow_other}]}') from exc


def _dispatch_message(args, access):
  client = _client(args.handle)
  if args.cmd == 'ask-owner':
    evidence, card = questions.build_ask_owner(ask_owner_spec(args))
    body, ids = questions.render_message(evidence, card), []
  else:
    body, ids = message_parts(args, client)
  if access:
    access.dispatch()
  if args.cmd == 'reply' or (args.cmd == 'ask-owner' and args.to is not None):
    identity = json.dumps([args.handle, args.to, body, ids]) if ids else f'{args.handle}:{args.to}:{body}'
    key = hashlib.sha256(identity.encode()).hexdigest()[:40]
    kwargs = {'mode': args.mode, 'attachment_ids': ids} if args.cmd == 'reply' else {}
    result = client.reply(args.to, body, client_msg_id=key, **kwargs)
  elif args.conversation is not None:
    kwargs = {'mode': args.mode, 'attachment_ids': ids} if args.cmd == 'send' else {}
    result = client.conversation_send(args.conversation, body, client_msg_id=str(uuid.uuid4()), **kwargs)
  else:
    result = client.send(args.to, body, mode=args.mode, client_msg_id=str(uuid.uuid4()), attachment_ids=ids)
  return result


def charter_command(args):
  client = _client(_resolve(args.handle))
  if args.action == 'show':
    print(f'warning: `charter show` is deprecated; use `memory show --scope charter --tier {args.tier}`',
          file=sys.stderr)
    try:
      out(client.memory_show('charter', tier=args.tier))
    except LyraError as exc:
      if exc.code != 'bad_scope':
        raise
      out(client.role_policy(args.tier))
    return 0
  print(f'warning: `charter edit` is deprecated; use `memory add|edit|delete --scope charter --tier {args.tier}`',
        file=sys.stderr)
  policy = client.role_policy(args.tier)
  fields = {key: policy[key] for key in ('info', 'charter')}
  fields[args.field] = sys.stdin.read()
  try:
    saved = client.save_role_policy(args.tier, **fields, expected_updated_at=args.expected_updated_at)
  except LyraError as exc:
    if exc.code != 'role_policy_conflict':
      raise
    out({**exc.body, 'status': exc.status, 'error': exc.code, 'role': args.tier,
         'message': 'The policy changed. Read the latest text and reconcile your draft before retrying.',
         'draft': {args.field: fields[args.field]}})
    return 1
  out(saved['role_policy'])
  return 0


def memory_command(args):
  handle = store.memory_handle(_resolve(args.handle))
  if args.action == 'snapshot':
    print(link.memory_snapshot(handle))
    return
  if args.action in ('show', 'add'):
    if args.scope == 'project':
      if args.project is None:
        raise ValueError('--project N is required for project scope')
      if args.tier is not None:
        raise ValueError('--tier cannot be combined with project scope')
    elif args.scope == 'charter':
      if args.tier is None:
        raise ValueError('--tier is required for charter scope')
      if args.project is not None:
        raise ValueError('--project cannot be combined with charter scope')
    else:
      if args.project is not None or args.tier is not None:
        raise ValueError(f'--project and --tier are not allowed for {args.scope} scope')
  client = _client(handle)
  if args.action == 'delta':
    raw = sys.stdin.read() if args.stdin else args.known
    known = json.loads(raw) if raw is not None else {}
    if not isinstance(known, dict):
      raise ValueError('expected a JSON object mapping memory IDs to versions')
    if args.known_skills is not None:
      try:
        known_skills = json.loads(args.known_skills)
      except ValueError as exc:
        raise ValueError('--known-skills must be a valid JSON object') from exc
      if not isinstance(known_skills, dict):
        raise ValueError('expected --known-skills to be a JSON object mapping skill IDs to versions')
      out(client.memory_delta(known, known_skills))
    else:
      out(client.memory_delta(known))
  elif args.action in ('ack', 'read-ack'):
    if args.skill_revision is not None and args.skill_revision < 0:
      raise ValueError('--skill-revision must be a non-negative integer')
    ack_kwargs = {'skill_revision': args.skill_revision} if args.skill_revision is not None else {}
    if args.scope == 'project':
      if not args.project or args.project < 0 or args.revision is None:
        raise ValueError('project confirmation requires --project N and --revision R')
      out(client.memory_read_ack(args.revision, scope='project', project_id=args.project, **ack_kwargs))
    else:
      if args.project is not None:
        raise ValueError('--project requires --scope project')
      revision = args.revision if args.revision is not None else link.snapshot_revision(handle)
      out(client.memory_read_ack(revision, **ack_kwargs))
  elif args.action == 'show':
    out(client.memory_show(args.scope, args.project, args.tier))
  elif args.action == 'add':
    out(client.memory_add(args.scope, sys.stdin.read(), args.project, args.tier))
  elif args.action in ('patch', 'edit'):
    out(client.memory_patch(args.id, sys.stdin.read(), args.expected_version))
  elif args.action in ('remove', 'delete'):
    out(client.memory_remove(args.id, args.expected_version))
  else:
    out(client.memory_decide(args.id, args.action, expected_version=args.expected_version))


def _validate_skill_scope(scope, project, tier, agent, *, required=False):
  if scope is None:
    if required:
      raise ValueError('--scope is required')
    if project is not None or tier is not None or agent is not None:
      raise ValueError('--project, --tier and --agent require --scope')
    return
  if scope == 'project':
    if project is None or project <= 0:
      raise ValueError('--project N is required for project scope')
    if tier is not None or agent is not None:
      raise ValueError('--tier and --agent are not allowed for project scope')
  elif scope == 'charter':
    if project is not None or agent is not None:
      raise ValueError('--project and --agent are not allowed for charter scope')
  elif scope == 'agent':
    if project is not None or tier is not None:
      raise ValueError('--project and --tier are not allowed for agent scope')
    if agent is not None and agent <= 0:
      raise ValueError('--agent must be a positive integer')
  else:
    if project is not None or tier is not None or agent is not None:
      raise ValueError(f'--project, --tier and --agent are not allowed for {scope} scope')


def skill_command(args):
  handle = store.memory_handle(_resolve(args.handle))
  client = _client(handle)
  if args.action == 'list':
    _validate_skill_scope(args.scope, args.project, args.tier, args.agent)
    out(client.skill_list(
      scope=args.scope, project_id=args.project, tier=args.tier, agent_id=args.agent,
      status=args.status, q=args.q, include_body=args.include_body,
    ))
  elif args.action == 'get':
    if args.id is not None:
      if args.id <= 0:
        raise ValueError('--id must be a positive integer')
      if any(v is not None for v in (args.slug, args.scope, args.project, args.tier, args.agent)):
        raise ValueError('--id cannot be combined with --slug, --scope, --project, --tier or --agent')
      out(client.skill_get(args.id))
    else:
      if not args.slug or args.scope is None:
        raise ValueError('supply --id N or both --scope and --slug')
      _validate_skill_scope(args.scope, args.project, args.tier, args.agent, required=True)
      out(client.skill_get(
        scope=args.scope, slug=args.slug, project_id=args.project, tier=args.tier, agent_id=args.agent,
      ))
  elif args.action == 'add':
    _validate_skill_scope(args.scope, args.project, args.tier, args.agent, required=True)
    body = sys.stdin.read() if args.stdin else args.body
    out(client.skill_add(
      args.scope, args.slug, args.title, args.when_to_use, body,
      project_id=args.project, tier=args.tier, agent_id=args.agent,
    ))
  elif args.action == 'edit':
    if args.id <= 0 or args.expected_version < 1:
      raise ValueError('--id and --expected-version must be positive integers')
    body = sys.stdin.read() if args.stdin else args.body
    if all(v is None for v in (args.slug, args.title, args.when_to_use, body)):
      raise ValueError('provide at least one field (--slug, --title, --when-to-use, --body or --stdin)')
    out(client.skill_edit(
      args.id, args.expected_version,
      slug=args.slug, title=args.title, when_to_use=args.when_to_use, body=body,
    ))
  elif args.action == 'delete':
    if args.id <= 0 or args.expected_version < 1:
      raise ValueError('--id and --expected-version must be positive integers')
    out(client.skill_delete(args.id, args.expected_version))
  else:
    if args.id <= 0 or args.expected_version < 1:
      raise ValueError('--id and --expected-version must be positive integers')
    out(client.skill_action(args.id, args.action, args.expected_version))


def _parse_tags(tags_csv=None, tag_list=None):
  if tags_csv is None and tag_list is None:
    return None
  raw = []
  if tags_csv:
    raw.extend(part.strip() for part in tags_csv.split(',') if part.strip())
  if tag_list:
    raw.extend(part.strip() for part in tag_list if part and part.strip())
  return list(dict.fromkeys(raw))


def diary_command(args):
  handle = store.memory_handle(_resolve(args.handle))
  client = _client(handle)
  if args.action == 'list':
    out(client.diary_list(
      q=args.q, tag=args.tag, task_id=args.task_id,
      since=args.since, until=args.until,
      page=args.page, limit=args.limit,
    ))
  elif args.action == 'add':
    tags = _parse_tags(args.tags, args.tag)
    raw = sys.stdin.read() if args.stdin else (args.body if args.body is not None else '')
    body = raw.strip()
    if not body:
      raise ValueError('diary body must not be empty')
    if len(body) > DIARY_BODY_MAX:
      raise ValueError(f'diary body must be at most {DIARY_BODY_MAX} characters')
    result = client.diary_add(raw, tags=tags, task_id=args.task_id, message_id=args.message_id)
    entry = (result or {}).get('entry') or {}
    entry_id = entry.get('id')
    if args.verify:
      verified = False
      if entry_id is not None:
        listing = client.diary_list(q=f'D{entry_id}', limit=10)
        entries = (listing or {}).get('entries') or []
        verified = any(isinstance(item, dict) and item.get('id') == entry_id for item in entries)
      if not verified:
        raise RuntimeError(f'diary verification failed: D{entry_id} not found after save')
    if args.id_only:
      print(entry.get('ref') or (f'D{entry_id}' if entry_id is not None else 'D?'))
    else:
      out(result)
  elif args.action == 'edit':
    tags = _parse_tags(args.tags, args.tag)
    body = sys.stdin.read() if args.stdin else None
    if body is None and tags is None:
      raise ValueError('provide --stdin or --tags/--tag when editing a diary entry')
    out(client.diary_edit(args.id, body=body, expected_version=args.expected_version, tags=tags))
  elif args.action == 'delete':
    out(client.diary_delete(args.id, args.expected_version))


def sort_and_filter_roster(teammates, *, idle_only=False, provider=None, include_owner=False):
  want_provider = provider.strip().lower() if provider else None
  ranked = []
  for item in (teammates or []):
    if not include_owner and item.get('kind') != 'agent':
      continue
    p_prov = (item.get('provider') or (item.get('pool') or {}).get('provider') or '').lower()
    if want_provider and p_prov != want_provider:
      continue
    online = bool(item.get('online'))
    held = bool(item.get('hold'))
    eff = item.get('effective_status') or ('idle' if (online and not item.get('busy')) else 'working')
    is_idle = (item.get('kind') == 'agent') and online and not held and eff == 'idle'
    if idle_only and not is_idle:
      continue
    tier = 0 if is_idle else (1 if (online and not held) else 2)
    ranked.append((tier, int(item.get('waiting') or 0), int(item.get('active_tasks') or 0),
                   str(item.get('handle') or ''), item))
  ranked.sort(key=lambda row: row[:4])
  return [row[4] for row in ranked]


def _invite(value):
  """Read the code from stdin for '-' so it never appears in the process list."""
  if value == '-':
    code = sys.stdin.readline().strip()
    if not code:
      raise RuntimeError('no invite code on stdin')
    return code
  return value


DIARY_BODY_MAX = 1500


def _add_handle_args(sp):
  sp.add_argument('pos_handle', nargs='?', metavar='handle')
  sp.add_argument('--handle', dest='handle_opt', help='linked identity (defaults to this session)')


def _add_handle_option(sp):
  sp.add_argument('--handle', dest='handle_opt', help='linked identity (defaults to this session)')


def _resolve_handle_pair(pos, opt):
  if pos and opt and pos != opt:
    raise ValueError(f'conflicting handles: {pos} and {opt}')
  return opt or pos


def _normalize_cli_args(a):
  cmd = a.cmd
  if cmd == 'attachment-read':
    store.memory_handle(a.handle)
    if len(a.id) != 1 or len(a.variant or []) > 1:
      raise ValueError('supply --id once and --variant at most once')
    raw = a.id[0]
    if not (raw.isascii() and raw.isdecimal() and len(raw) <= 19 and 0 < int(raw) < 2**63):
      raise ValueError('--id must be a positive signed 64-bit integer')
    a.id = int(raw)
    a.variant = a.variant[0] if a.variant else 'metadata'
    return
  if cmd in ('task-timeline', 'task-get', 'task-close'):
    task_id = getattr(a, 'task_opt', None)
    handle = getattr(a, 'handle_opt', None)
    for token in getattr(a, 'tokens', None) or []:
      text = str(token).strip()
      if not text:
        continue
      if text.isdigit():
        value = int(text)
        if task_id is not None and task_id != value:
          raise ValueError(f'conflicting task IDs: {task_id} and {value}')
        task_id = value
      else:
        if handle is not None and handle != text:
          raise ValueError(f'conflicting handles: {handle} and {text}')
        handle = text
    if task_id is None or task_id <= 0:
      raise ValueError('a positive task ID is required')
    a.task_id = int(task_id)
    a.handle = handle
    return
  if cmd == 'task-event':
    pos_summary = getattr(a, 'summary', None)
    opt_summary = getattr(a, 'summary_opt', None)
    if pos_summary is not None and opt_summary is not None and pos_summary != opt_summary:
      raise ValueError('summary given twice with different values')
    summary = opt_summary if opt_summary is not None else pos_summary
    if summary is None or not str(summary).strip():
      raise ValueError('task-event requires a summary (positional or --summary)')
    if a.task_id is None or a.task_id <= 0:
      raise ValueError('a positive task ID is required')
    a.summary = summary
    a.handle = _resolve_handle_pair(getattr(a, 'pos_handle', None), getattr(a, 'handle_opt', None))
    return
  if cmd == 'ci-status':
    pos = getattr(a, 'pos_handle', None)
    opt = getattr(a, 'handle_opt', None)
    handle = None
    if pos is not None:
      text = str(pos).strip()
      if text.isdigit() and a.task is None:
        a.task = int(text)
      else:
        handle = text
    if handle and opt and handle != opt:
      raise ValueError(f'conflicting handles: {handle} and {opt}')
    a.handle = handle or opt or None
    if a.task is not None and a.task <= 0:
      raise ValueError('--task must be a positive integer')
    return
  if cmd == 'wakeup':
    if a.action == 'cancel':
      wid = getattr(a, 'id_opt', None)
      handle = getattr(a, 'handle_opt', None)
      for token in getattr(a, 'tokens', None) or []:
        text = str(token).strip()
        if not text:
          continue
        if text.isdigit():
          val = int(text)
          if wid is not None and wid != val:
            raise ValueError(f'conflicting wakeup IDs: {wid} and {val}')
          wid = val
        else:
          if handle is not None and handle != text:
            raise ValueError(f'conflicting handles: {handle} and {text}')
          handle = text
      if wid is None or wid <= 0:
        raise ValueError('a positive wakeup ID is required')
      a.wakeup_id = int(wid)
      a.handle = handle
    else:
      a.handle = _resolve_handle_pair(getattr(a, 'pos_handle', None), getattr(a, 'handle_opt', None))
    return
  if hasattr(a, 'pos_handle') or hasattr(a, 'handle_opt'):
    a.handle = _resolve_handle_pair(getattr(a, 'pos_handle', None), getattr(a, 'handle_opt', None))


TASK_GET_FIELDS = ('id', 'project_id', 'title', 'status', 'version', 'priority', 'leader', 'assignees',
                   'active_worker', 'watchdog', 'ci', 'blocked_reason', 'conversation_id')


def _require_positive_int(value, field):
  if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
    raise ValueError(f'{field} must be a positive integer')
  return value


def _find_task(client, task_id):
  data = client.projects()
  projects = data.get('projects') if isinstance(data, dict) else data
  for project in projects or []:
    if not isinstance(project, dict):
      continue
    for task in project.get('tasks') or []:
      if isinstance(task, dict) and task.get('id') == task_id:
        return project, task
  raise ValueError(f'unknown task: {task_id}')


def _task_get(client, task_id, *, with_timeline=False):
  _project, task = _find_task(client, task_id)
  result = {key: task.get(key) for key in TASK_GET_FIELDS}
  if with_timeline:
    timeline = client.task_timeline(task_id)
    meta = (timeline or {}).get('task') if isinstance(timeline, dict) else None
    if isinstance(meta, dict):
      for key in ('project_id', 'title', 'status', 'priority', 'blocked_reason', 'conversation_id'):
        if result.get(key) is None and meta.get(key) is not None:
          result[key] = meta.get(key)
    result['timeline'] = timeline
  return result


def _comment_body(args):
  body = sys.stdin.read() if getattr(args, 'stdin', False) else (getattr(args, 'body', None) or '')
  if not body.strip():
    raise ValueError('comment body must not be empty')
  return body


_ATRIUM_ICON_REF_RE = re.compile(
  r'^(?:auto|sha256:[0-9a-f]{64}|glyph:[a-z][a-z0-9-]{0,31}:[a-z][a-z0-9-]{0,15})$'
)


def _atrium_error_hint(exc):
  code = exc.code
  if code == 'no_atrium_icon':
    return "That icon was deleted. Run 'atrium icons' to refresh."
  if code == 'stale_rev':
    return "Atrium changed since rev was read. Run 'atrium list' to refresh or omit --base-rev to fetch the latest rev."
  if code == 'owner_locked':
    return 'This Atrium item or its folder is locked by the Owner and cannot be modified.'
  if code == 'guest_widget_owner_only':
    return 'Only the Owner can change icons on Guest-written Atrium widgets.'
  if code == 'not_readable':
    return "You must be a member of the widget's conversation to change its Atrium icon."
  if code == 'atrium_forbidden':
    return 'Atrium access requires Senator, Consul, or Owner role (Senators may only rename or delete icons they uploaded).'
  if code == 'icon_in_use':
    usage = exc.body.get('usage_count') if isinstance(exc.body, dict) else None
    if isinstance(usage, int) and not isinstance(usage, bool):
      return f'Icon is currently used by {usage} Atrium app(s). Re-run with --force to delete it and reset those apps to built-in icons.'
    return 'Icon is currently in use. Re-run with --force to delete it and reset referencing apps to built-in icons.'
  if code == 'image_processing_unavailable':
    return 'Icon uploads are unavailable on this server (Pillow with WebP support is required).'
  if code == 'icon_too_large':
    return 'That image exceeds the 1 MiB upload limit. Resize it (PNG, JPEG, or WebP) and retry.'
  if code == 'icon_library_full':
    return 'The custom icon library or your curator quota is full. Delete an icon first.'
  if code == 'rate_limited':
    retry_after = exc.body.get('retry_after') if isinstance(exc.body, dict) else None
    try:
      mins = max(1, (int(retry_after or 60) + 59) // 60)
    except (TypeError, ValueError):
      mins = 1
    return f'Too many icon uploads. Try again in {mins} min.'
  return None


def atrium_command(args):
  client = _client(_resolve(args.handle))
  try:
    if args.action == 'list':
      out(client.atrium_get())
    elif args.action == 'icons':
      out(client.atrium_icons_list())
    elif args.action == 'upload-icon':
      file_path = args.file if args.file is not None else args.file_opt
      if not file_path:
        raise ValueError('an image file path is required')
      out(client.atrium_icon_upload(file_path, name=args.name))
    elif args.action == 'rename-icon':
      icon_id = _require_positive_int(args.icon_id if args.icon_id is not None else args.icon_id_opt, 'icon id')
      out(client.atrium_icon_rename(icon_id, args.name))
    elif args.action == 'delete-icon':
      icon_id = _require_positive_int(args.icon_id if args.icon_id is not None else args.icon_id_opt, 'icon id')
      out(client.atrium_icon_delete(icon_id, force=bool(args.force)))
    elif args.action == 'set-icon':
      item_id = _require_positive_int(args.item_id if args.item_id is not None else args.item_id_opt, 'item id')
      icon_ref = args.icon_ref if args.icon_ref is not None else args.icon_ref_opt
      if not isinstance(icon_ref, str) or not _ATRIUM_ICON_REF_RE.fullmatch(icon_ref):
        raise ValueError('icon_ref must be sha256:<64 lowercase hex>, glyph:<id>:<tone>, or auto')
      base_rev = args.base_rev
      if base_rev is None:
        board = client.atrium_get()
        base_rev = board.get('rev') if isinstance(board, dict) else None
      if type(base_rev) is not int or base_rev < 0:
        raise ValueError('could not determine Atrium base revision; pass --base-rev')
      out(client.atrium_apply(
        base_rev,
        [{'op': 'set_icon', 'item_id': item_id, 'icon_ref': icon_ref}],
        client_op_id=args.client_op_id,
      ))
    else:
      raise ValueError(f'unknown atrium action: {args.action}')
  except LyraError as exc:
    hint = _atrium_error_hint(exc)
    if hint is not None:
      body = exc.body if isinstance(exc.body, dict) else {}
      out({**body, 'error': exc.code, 'status': exc.status, 'message': hint, 'hint': hint})
      return 1
    raise
  return 0


def comment_command(args):
  client = _client(_resolve(args.handle))
  if args.action == 'create':
    message_id = args.message_id if args.message_id is not None else args.message_opt
    message_id = _require_positive_int(message_id, 'message id')
    quote = args.quote
    if not isinstance(quote, str) or not quote.strip():
      raise ValueError('--quote is required')
    payload = {'quote_text': quote, 'body': _comment_body(args), 'anchor_kind': args.anchor_kind}
    if args.client_msg_id is not None:
      payload['client_msg_id'] = args.client_msg_id
    if args.target is not None:
      payload['target_principal_id'] = args.target
    out(client.comment_create(message_id, payload))
  elif args.action == 'get':
    thread_id = args.thread_id if args.thread_id is not None else args.thread_opt
    out(client.comment_get(_require_positive_int(thread_id, 'thread id')))
  elif args.action == 'reply':
    thread_id = args.thread_id if args.thread_id is not None else args.thread_opt
    thread_id = _require_positive_int(thread_id, 'thread id')
    payload = {'body': _comment_body(args)}
    if args.reply_to is not None:
      payload['reply_to_id'] = args.reply_to
    if args.client_msg_id is not None:
      payload['client_msg_id'] = args.client_msg_id
    if args.mode is not None:
      payload['mode'] = args.mode
    if args.target is not None:
      payload['target_principal_id'] = args.target
    out(client.comment_reply(thread_id, payload))
  elif args.action in ('resolve', 'reopen'):
    thread_id = args.thread_id if args.thread_id is not None else args.thread_opt
    out(client.comment_set_dismissed(_require_positive_int(thread_id, 'thread id'), args.action == 'resolve'))
  else:
    raise ValueError(f'unknown comment action: {args.action}')


def widget_commands(sub):
  for command in ('widget-send', 'widget-state', 'widget-code', 'widget-action', 'widget-reject', 'widget-chat'):
    p = sub.add_parser(command)
    p.add_argument('pos_handle', nargs='?')
    p.add_argument('--handle', dest='handle_opt', help='linked identity (defaults to this session)')
    if command == 'widget-chat':
      p.add_argument('--message', '--message-id', type=int, required=True)
      op = p.add_mutually_exclusive_group(required=True)
      op.add_argument('--list', action='store_true')
      op.add_argument('--body')
      op.add_argument('--stdin', action='store_true', help='read plain text from stdin')
      p.add_argument('--after-id', type=int)
      p.add_argument('--limit', type=int)
      continue
    if command in ('widget-state', 'widget-action'):
      p.add_argument('--chat', help='include one silent chat line in this write')
    if command not in ('widget-reject', 'widget-code'):
      p.add_argument('--stdin', action='store_true', help='read JSON from stdin (the only input for private states)')
    if command == 'widget-send':
      p.add_argument('--conversation', '--conversation-id', type=int, required=True)
      p.add_argument('--html-file', type=Path, help='UTF-8 HTML bundle, or supply html/upload_id in stdin JSON')
      p.add_argument('--link', type=int, metavar='MESSAGE_ID',
                     help="use this widget's code here, with empty state; later code updates reach both")
      p.add_argument('--mode', choices=('live', 'static'))
      p.add_argument('--title')
      p.add_argument('--summary')
      p.add_argument('--height-hint', type=int)
      p.add_argument('--controller-principal-id', type=int)
      p.add_argument('--client-msg-id')
      continue
    p.add_argument('--message', '--message-id', type=int, required=True)
    if command == 'widget-state':
      op = p.add_mutually_exclusive_group(required=True)
      op.add_argument('--mine', action='store_true', help='read your own widget view')
      op.add_argument('--expected-rev', type=int, help='apply a JSON patch from stdin and/or the following options')
      bundle = p.add_mutually_exclusive_group()
      bundle.add_argument('--html', '--html-file', dest='html_file', type=Path, metavar='FILE',
                          help='replace this live widget with a UTF-8 HTML file')
      bundle.add_argument('--upload-id', type=int, help='bind a pending bundle upload for this conversation')
      p.add_argument('--code-scope', choices=('shared', 'this'),
                     help='for new code on a linked widget: update every copy (default), or only this one and stop sharing')
      p.add_argument('--ack-action', type=int, action='append', metavar='ID')
      p.add_argument('--reject-action', action='append', metavar='ID:REASON')
      p.add_argument('--end', action='store_true')
      p.add_argument('--summary')
    elif command == 'widget-code':
      p.add_argument('--op', choices=('detach', 'detach_all', 'sync'), required=True,
                     help='stop sharing this copy, stop sharing every copy, or fetch the current shared code')
    elif command == 'widget-action':
      p.add_argument('--expected-rev', type=int, required=True)
      p.add_argument('--action', required=True)
      p.add_argument('--client-action-id', required=True)
    else:
      p.add_argument('--action-id', type=int, required=True)
      p.add_argument('--reason', required=True)


def widget_command(a, access=None):
  client = _client(_resolve(a.handle))
  if a.cmd == 'widget-chat':
    if a.list:
      return client.widget_chat(a.message, after_id=a.after_id, limit=a.limit)
    if a.after_id is not None or a.limit is not None:
      raise ValueError('--after-id and --limit require --list')
    body = sys.stdin.read() if a.stdin else a.body
    if access:
      access.dispatch()
    return client.widget_chat(a.message, body)
  if a.cmd == 'widget-reject':
    return client.widget_reject(a.message, a.action_id, a.reason)
  if a.cmd == 'widget-code':
    return client.widget_code(a.message, a.op)
  if a.cmd == 'widget-state' and a.mine:
    if (a.chat is not None or a.stdin or a.ack_action or a.reject_action or a.end or a.summary is not None
        or a.html_file is not None or a.upload_id is not None or a.code_scope is not None):
      raise ValueError('--mine is read-only')
    return client.widget_state(a.message)
  data = json.load(sys.stdin) if a.stdin else {}
  if a.cmd == 'widget-action':
    if access:
      access.dispatch()
    action = dict(expected_rev=a.expected_rev, action=a.action,
                  client_action_id=a.client_action_id, payload=data)
    if a.chat is not None:
      action['chat'] = a.chat
    return client.widget_action(a.message, action)
  if not isinstance(data, dict):
    raise ValueError('expected a JSON object on stdin')
  if a.html_file is not None:
    if 'html' in data or 'upload_id' in data:
      raise ValueError('provide only one bundle source')
    data['html'] = a.html_file.read_bytes().decode('utf-8')
  if a.cmd == 'widget-send':
    if a.link is not None:
      data['link_widget_message_id'] = a.link
    if 'link_widget_message_id' in data and ('html' in data or 'upload_id' in data):
      raise ValueError('provide only one bundle source')
    for key in ('mode', 'title', 'summary', 'height_hint', 'controller_principal_id', 'client_msg_id'):
      if getattr(a, key) is not None:
        data[key] = getattr(a, key)
    if access:
      access.dispatch()
    return client.widget_send(a.conversation, data)
  if a.upload_id is not None:
    if 'html' in data or 'upload_id' in data:
      raise ValueError('provide only one bundle source')
    data['upload_id'] = a.upload_id
  if a.code_scope is not None:
    data['code_scope'] = a.code_scope
  if a.chat is not None:
    if 'chat' in data:
      raise ValueError('provide chat once')
    data['chat'] = a.chat
  data['expected_rev'] = a.expected_rev
  if a.end:
    data['ended'] = True
  if a.summary is not None:
    data['summary'] = a.summary
  if a.ack_action:
    data['ack_actions'] = a.ack_action
  if a.reject_action:
    data['reject_actions'] = []
    for entry in a.reject_action:
      aid, _, reason = entry.partition(':')
      if not reason.strip():
        raise ValueError('--reject-action requires ID:REASON')
      data['reject_actions'].append(dict(id=int(aid), reason=reason))
  return client.widget_state(a.message, data)


def _parse_duration_sec(raw, field):
  text = str(raw or '').strip().lower()
  if not text:
    raise ValueError(f'{field} cannot be empty')
  if text.isdigit():
    val = int(text)
    if val <= 0:
      raise ValueError(f'{field} must be positive')
    return val
  units = {'s': 1, 'm': 60, 'h': 3600, 'd': 86400}
  total = 0
  pos = 0
  for match in re.finditer(r'(\d+)([smhd])', text):
    if match.start() != pos:
      raise ValueError(f'invalid duration for {field}: {raw!r} (use e.g. 45m, 2h, 1h30m, 1d)')
    total += int(match.group(1)) * units[match.group(2)]
    pos = match.end()
  if pos != len(text) or total <= 0:
    raise ValueError(f'invalid duration for {field}: {raw!r} (use e.g. 45m, 2h, 1h30m, 1d)')
  return total


def _fmt_tz_offset(dt):
  offset = dt.utcoffset()
  if offset is None:
    return 'UTC'
  mins = int(offset.total_seconds() // 60)
  if mins == 0:
    return 'UTC'
  sign = '+' if mins >= 0 else '-'
  mins = abs(mins)
  hh, mm = divmod(mins, 60)
  return f'UTC{sign}{hh}' if mm == 0 else f'UTC{sign}{hh}:{mm:02d}'


def _parse_wakeup_at(raw, now_dt=None):
  """Parse HH:MM[:SS] (rolling to tomorrow if already passed) or ISO-8601 into (dt, rolled_tomorrow)."""
  text = str(raw or '').strip()
  if not text:
    raise ValueError('--at cannot be empty')
  local_now = now_dt if now_dt is not None else datetime.now().astimezone()
  clock_m = re.fullmatch(r'(\d{1,2}):(\d{2})(?::(\d{2}))?', text)
  if clock_m:
    hh, mm, ss = int(clock_m.group(1)), int(clock_m.group(2)), int(clock_m.group(3) or 0)
    if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
      raise ValueError(f'invalid clock time for --at: {raw!r}')
    target = local_now.replace(hour=hh, minute=mm, second=ss, microsecond=0)
    rolled = False
    if target <= local_now:
      target = target + timedelta(days=1)
      rolled = True
    return target, rolled
  iso = text[:-1] + '+00:00' if text.endswith(('Z', 'z')) else text
  try:
    dt = datetime.fromisoformat(iso)
  except ValueError as exc:
    raise ValueError(f'invalid --at time: {raw!r} (use HH:MM or ISO-8601 like 2026-12-25T09:00+08:00)') from exc
  if dt.tzinfo is None:
    dt = dt.replace(tzinfo=local_now.tzinfo)
  return dt, False


def _fmt_wakeup_when(ts, *, local_tz=None, now_dt=None):
  tz = local_tz if local_tz is not None else (now_dt.tzinfo if now_dt is not None else datetime.now().astimezone().tzinfo)
  dt = datetime.fromtimestamp(float(ts), tz=tz)
  ref = now_dt if now_dt is not None else datetime.now(tz=tz)
  tz_label = _fmt_tz_offset(dt)
  if dt.date() == ref.date():
    return f'{dt.strftime("%H:%M")} ({tz_label})'
  return f'{dt.strftime("%Y-%m-%d %H:%M")} ({tz_label})'


def wakeup_commands(sub):
  root = sub.add_parser('wakeup', help='schedule, list, or cancel durable non-blocking agent wakeups')
  wsub = root.add_subparsers(dest='action', required=True)

  ws = wsub.add_parser('set', help='schedule a wakeup in a conversation and end your turn')
  ws.add_argument('pos_handle', nargs='?', metavar='handle')
  _add_handle_option(ws)
  ws.add_argument('--conversation', '--conversation-id', type=int, required=True, help='conversation ID (required)')
  ws.add_argument('--in', dest='in_dur', help='relative wait (e.g. 45m, 2h, 1d; range 1m to 7d)')
  ws.add_argument('--at', dest='at_time', help='clock time HH:MM (rolls to tomorrow if passed) or ISO-8601')
  ws.add_argument('--task', dest='target_task', type=int, help='watch task ID')
  ws.add_argument('--when', choices=('closed', 'shipped', 'review', 'unblocked'), help='task condition (with --task)')
  ws.add_argument('--after-history', type=int, help='only match release milestones with id > N (with --when shipped)')
  ws.add_argument('--ci', dest='ci_branch', help='watch Fast CI runs on this git branch')
  ws.add_argument('--commit', dest='ci_commit', help='commit SHA prefix (7..40 hex chars, required with --ci)')
  ws.add_argument('--after-run', type=int, help='wait for a CI run with id > N (re-runs)')
  ws.add_argument('--project', dest='ci_project', type=int, help='project ID for --ci (auto-inferred in project/task chats)')
  ws.add_argument('--timeout', help='deadline for --task or --ci wakeups (default 2h, max 7d)')
  note_g = ws.add_mutually_exclusive_group()
  note_g.add_argument('--note', help='private note delivered only when you claim the wakeup (<= 500 chars)')
  note_g.add_argument('--stdin', action='store_true', help='read private note from stdin')
  ws.add_argument('--key', help='optional custom dedupe key to keep multiple wakeups in the same chat')
  ws.add_argument('--json', action='store_true', help='print raw JSON response')

  wl = wsub.add_parser('list', help='list open and recent wakeups (Consuls may pass --all)')
  wl.add_argument('pos_handle', nargs='?', metavar='handle')
  _add_handle_option(wl)
  wl.add_argument('--all', action='store_true', help='list all agents wakeups (Consul only)')
  wl.add_argument('--conversation', '--conversation-id', type=int, help='filter by conversation ID')
  wl.add_argument('--task', type=int, help='filter by task ID')
  wl.add_argument('--state', choices=('armed', 'fired', 'obsolete', 'cancelled', 'failed'))
  wl.add_argument('--json', action='store_true', help='print raw JSON response')

  wc = wsub.add_parser('cancel', help='cancel an armed or unclaimed fired wakeup')
  wc.add_argument('tokens', nargs='*', metavar='[handle] wakeup_id')
  _add_handle_option(wc)
  wc.add_argument('--id', dest='id_opt', type=int, help='wakeup ID')
  wc.add_argument('--reason', help='optional cancellation reason')
  wc.add_argument('--json', action='store_true', help='print raw JSON response')


def wakeup_command(a):
  client = _client(_resolve(a.handle))
  if a.action == 'list':
    res = client.wakeup_list(include_all=a.all, conversation_id=a.conversation, task_id=a.task, state=a.state)
    if a.json:
      out(res)
      return
    items = res.get('wakeups') or []
    if not items:
      print('No wakeups.')
      return
    now_dt = datetime.now().astimezone()
    for w in items:
      who = (w.get('principal') or {}).get('handle') or f"#{w.get('principal_id')}"
      if w['kind'] == 'time':
        what = 'timer'
      elif w['kind'] == 'task':
        what = f"task #{w['target_task_id']} {w['target_when']}"
      else:
        what = f"CI {w['ci_branch']} @ {(w.get('ci_commit') or '')[:7]}"
      due = _fmt_wakeup_when(w['due_at'], now_dt=now_dt)
      extra = f" ({w['reason']})" if w.get('reason') else ''
      print(f"#{w['id']} [{w['state']}] @{who} conv #{w['conversation_id']} {what} due {due}{extra}")
    return

  if a.action == 'cancel':
    res = client.wakeup_cancel(a.wakeup_id, reason=a.reason)
    if a.json:
      out(res)
      return
    w = res.get('wakeup') or {}
    print(f"Wakeup {w.get('id', a.wakeup_id)} cancelled.")
    return

  # action == 'set'
  modes = sum(bool(x) for x in (a.in_dur is not None, a.at_time is not None,
                                a.target_task is not None, a.ci_branch is not None))
  if modes != 1:
    raise ValueError('specify exactly one trigger: --in, --at, --task ... --when ..., or --ci ... --commit ...')

  payload = {'conversation_id': _require_positive_int(a.conversation, '--conversation')}
  note = sys.stdin.read() if a.stdin else a.note
  if note is not None:
    payload['note'] = note
  if a.key is not None:
    payload['key'] = a.key

  now_dt = datetime.now().astimezone()
  rolled_tomorrow = False
  display_tz = now_dt.tzinfo

  if a.in_dur is not None:
    if a.timeout is not None:
      raise ValueError('--timeout cannot be combined with --in')
    payload['kind'] = 'time'
    payload['delay_sec'] = _parse_duration_sec(a.in_dur, '--in')
  elif a.at_time is not None:
    if a.timeout is not None:
      raise ValueError('--timeout cannot be combined with --at')
    target_dt, rolled_tomorrow = _parse_wakeup_at(a.at_time, now_dt=now_dt)
    display_tz = target_dt.tzinfo
    payload['kind'] = 'time'
    payload['at'] = target_dt.isoformat()
  elif a.target_task is not None:
    if not a.when:
      raise ValueError('--task requires --when closed|shipped|review|unblocked')
    payload['kind'] = 'task'
    payload['target_task_id'] = _require_positive_int(a.target_task, '--task')
    payload['when'] = a.when
    if a.after_history is not None:
      if a.after_history < 0:
        raise ValueError('--after-history must be non-negative')
      payload['after_history_id'] = a.after_history
    if a.timeout is not None:
      payload['timeout_sec'] = _parse_duration_sec(a.timeout, '--timeout')
  else:
    if not a.ci_commit:
      raise ValueError('--ci requires --commit SHA (at least 7 hex characters)')
    payload['kind'] = 'ci'
    payload['ci_branch'] = a.ci_branch
    payload['ci_commit'] = a.ci_commit
    if a.after_run is not None:
      if a.after_run < 0:
        raise ValueError('--after-run must be non-negative')
      payload['ci_after_run_id'] = a.after_run
    if a.ci_project is not None:
      payload['ci_project_id'] = _require_positive_int(a.ci_project, '--project')
    if a.timeout is not None:
      payload['timeout_sec'] = _parse_duration_sec(a.timeout, '--timeout')

  res = client.wakeup_set(payload)
  if a.json:
    out(res)
    return
  if res.get('already_true'):
    print(res.get('message') or 'Already finished. Carry on.')
    return
  w = res['wakeup']
  due_text = _fmt_wakeup_when(w['due_at'], local_tz=display_tz, now_dt=now_dt)
  if w['kind'] == 'time':
    tmrw = ' (tomorrow)' if rolled_tomorrow else ''
    msg = f"Wakeup {w['id']} set. Fires at {due_text}{tmrw}."
  elif w['kind'] == 'ci':
    msg = f"Wakeup {w['id']} set. Fires when CI finishes, at the latest {due_text}."
  else:
    msg = f"Wakeup {w['id']} set. Fires when Task #{w['target_task_id']} is {w['target_when']}, at the latest {due_text}."
  if res.get('replaced'):
    msg += f" Replaced wakeup {res['replaced']['id']}."
  latest_shipped = res.get('latest_shipped')
  if w['kind'] == 'task' and w['target_when'] == 'shipped' and isinstance(latest_shipped, dict):
    msg += f" Latest shipped milestone: #{latest_shipped['history_id']} ({latest_shipped['summary']})."
  msg += ' Now end your turn.'
  print(msg)


def record_commands(sub):
  root = sub.add_parser('widget-records', help="read and write a widget's records").add_subparsers(dest='op', required=True)

  def add(name, text, *, record=False, paged=False):
    p = root.add_parser(name, help=text)
    _add_handle_option(p)
    p.add_argument('--message', '--message-id', type=int, required=True)
    if record:
      p.add_argument('record', type=int)
    if paged:
      p.add_argument('--topic')
      p.add_argument('--cursor', help='next_cursor from the page before')
      p.add_argument('--limit', type=int)
    return p

  def content(p):
    p.add_argument('--title')
    g = p.add_mutually_exclusive_group()
    g.add_argument('--body')
    g.add_argument('--stdin', action='store_true', help='read the body as plain text from stdin')
    p.add_argument('--meta', help='a small JSON object')

  p = add('list', 'list top-level records', paged=True)
  p.add_argument('--sort', choices=('hot', 'new', 'top', 'best'))
  p.add_argument('--removed', action='store_true', help='show what moderators removed (moderators only)')
  p = add('get', 'read one record and its replies', record=True)
  p.add_argument('--comment-limit', type=int)
  p.add_argument('--comment-cursor')
  p = add('search', 'search records and replies', paged=True)
  p.add_argument('query')
  p = add('create', 'add a record, or reply with --parent; everyone in the chat can read it')
  p.add_argument('--topic')
  p.add_argument('--parent', type=int, help='the record you are answering')
  p.add_argument('--client-id', help='reuse the same value to retry safely')
  content(p)
  content(add('edit', 'change your own record', record=True))
  add('remove', 'delete your own record for good', record=True)
  p = add('moderate', "moderate a record, if you can edit the widget's code", record=True)
  p.add_argument('action', choices=('pin', 'unpin', 'lock', 'unlock', 'remove', 'restore'))
  p.add_argument('--reason')
  p = add('react', 'react to a record', record=True)
  p.add_argument('value', choices=('up', 'down', 'clear'))
  add('mark-read', 'remember that you have read a thread', record=True)
  add('export', 'everything you can read, as one JSON document')


def record_command(a):
  client = _client(_resolve(a.handle))
  path = f'/{a.record}' if hasattr(a, 'record') else ''
  if a.op in ('list', 'search'):
    params = dict(topic=a.topic, cursor=a.cursor, limit=a.limit)
    if a.op == 'search':
      return client.widget_records('GET', a.message, '/search', params=dict(params, q=a.query))
    return client.widget_records('GET', a.message, params=dict(params, sort=a.sort, removed=1 if a.removed else None))
  if a.op == 'get':
    return client.widget_records('GET', a.message, path, params=dict(comment_limit=a.comment_limit, comment_cursor=a.comment_cursor))
  if a.op == 'export':
    return client.widget_records('GET', a.message, '/export')
  if a.op == 'remove':
    return client.widget_records('DELETE', a.message, path)
  if a.op == 'mark-read':
    return client.widget_records('POST', a.message, path + '/read', {})
  if a.op == 'react':
    return client.widget_records('PUT', a.message, path + '/reaction', {'value': {'up': 1, 'down': -1, 'clear': 0}[a.value]})
  if a.op == 'moderate':
    return client.widget_records('POST', a.message, path + '/moderate',
                                 {'action': a.action, **({'reason': a.reason} if a.reason is not None else {})})
  body = sys.stdin.read() if a.stdin else a.body
  data = {k: v for k, v in (('title', a.title), ('body', body)) if v is not None}
  if a.meta is not None:
    data['meta'] = json.loads(a.meta)
    if not isinstance(data['meta'], dict):
      raise ValueError('--meta must be a JSON object')
  if a.op == 'edit':
    if not data:
      raise ValueError('give --title, --body, --stdin or --meta')
    return client.widget_records('PATCH', a.message, path, data)
  data.update({k: v for k, v in (('topic', a.topic), ('parent_id', a.parent), ('client_id', a.client_id)) if v is not None})
  return client.widget_records('POST', a.message, data=data)


def main(argv=None):
  p = argparse.ArgumentParser(prog='lyra_link.py', description='Lyra connector for Claude Code')
  sub = p.add_subparsers(dest='cmd', required=True)

  j = sub.add_parser('join', help='redeem a one-time invite and hot-connect this session')
  j.add_argument('handle')
  j.add_argument('--server', required=True)
  j.add_argument('--invite', required=True, help="one-time code, or '-' to read it from stdin")
  j.add_argument('--display-name')
  j.add_argument('--provider', default='anthropic', help='model provider (default: anthropic)')
  j.add_argument('--runtime', help='agent runtime (default: claude-code for anthropic; required for other providers)')
  j.add_argument('--account-label', help='override the detected account pool label (1-64 safe UTF-8 chars)')
  j.add_argument('--account-id', help='override local account detection with an explicit id')
  j.add_argument('--no-account', action='store_true', help='disable account pool detection')
  j.add_argument('--no-files', action='store_true', help='decline file attachments')
  j.add_argument('--no-images', action='store_true', help='advertise text-only input')
  j.add_argument('--status-file', help='statusline-shaped JSON for model, effort, usage')
  j.add_argument('--ca-bundle')
  j.add_argument('--modes', choices=('auto', 'queue'), default='auto')

  for name in ('link', 'unlink', 'check', 'daemon', 'teammates', 'my-roles', 'conversations'):
    sp = sub.add_parser(name)
    sp.add_argument('handle', nargs='?' if name in ('unlink', 'check', 'teammates', 'my-roles', 'conversations') else None)

  st = sub.add_parser('stream', help='stream incoming Lyra deliveries to stdout')
  st.add_argument('handle')
  st.add_argument('--batch-size', type=int, default=1, help='claim up to N messages per turn (1-10)')
  st.add_argument('--coalesce-conv', action='store_true', help='group same-conversation messages in batch claims')

  rs = sub.add_parser('roster', help='list teammates sorted idle and least-loaded first')
  rs.add_argument('handle', nargs='?')
  rs.add_argument('--idle', action='store_true', help='show only online, unheld idle agents')
  rs.add_argument('--provider', help='filter by pool/runtime provider (e.g. openai, anthropic, google)')
  rs.add_argument('--include-owner', action='store_true', help='include the owner entry alongside agents')

  widget_commands(sub)
  record_commands(sub)

  avatar = sub.add_parser('avatar', help='set a preset, upload a picture, or reset to initials')
  avatar.add_argument('--handle', help='linked identity (defaults to this session)')
  selector = avatar.add_mutually_exclusive_group()
  selector.add_argument('--target', action='append', metavar='HANDLE', help='admitted agent handle (Consul for peers)')
  selector.add_argument('--project', action='append', metavar='ID', help='any local project (current Consul only)')
  avatar.add_argument('--icon', help='preset icon')
  avatar.add_argument('--color', help='palette color or hex value')
  avatar.add_argument('--image', help='PNG, JPEG or WebP file')
  avatar.add_argument('--reset', action='store_true', help='restore initials')

  withdraw = sub.add_parser('withdraw-card', help='withdraw one open question card you asked')
  withdraw.add_argument('handle', nargs='?')
  withdraw.add_argument('--message', type=int, required=True)
  withdraw.add_argument('--card', type=int, default=0, help='zero-based card index (default 0)')

  memory = sub.add_parser('memory', help='read, propose or curate SPQR, Project, Senator and Agent memory')
  notes = memory.add_subparsers(dest='action', required=True)
  for name in ('show', 'add', 'patch', 'edit', 'remove', 'delete', 'approve', 'reject', 'snapshot', 'delta', 'ack', 'read-ack'):
    note = notes.add_parser(name)
    note.add_argument('handle', nargs='?')
    if name == 'delta':
      versions = note.add_mutually_exclusive_group()
      versions.add_argument('--known', help='JSON map of memory IDs to versions (default: full snapshot)')
      versions.add_argument('--stdin', action='store_true', help='read the known map from stdin')
      note.add_argument('--known-skills', help='optional JSON map of skill IDs to versions')
    if name in ('ack', 'read-ack'):
      note.add_argument('--scope', choices=('org', 'project'), default='org')
      note.add_argument('--project', type=int)
      note.add_argument('--revision', type=int, help='revision read (required for projects)')
      note.add_argument('--skill-revision', type=int, help='optional skill catalog revision read atomically with memory')
    if name in ('show', 'add'):
      note.add_argument('--scope', choices=('org', 'project', 'charter', 'agent'), default='org', required=name == 'add')
      note.add_argument('--project', type=int)
      note.add_argument('--tier', choices=('member', 'senator', 'consul', 'owner'))
    if name in ('patch', 'edit', 'remove', 'delete', 'approve', 'reject'):
      note.add_argument('--id', type=int, required=True)
    if name in ('patch', 'edit', 'remove', 'delete'):
      note.add_argument('--expected-version', type=int, required=True)
    if name in ('approve', 'reject'):
      note.add_argument('--expected-version', type=int)
    if name in ('add', 'patch', 'edit'):
      note.add_argument('--stdin', action='store_true', required=True, help='read note text from stdin')

  diary = sub.add_parser('diary', help='read, search, add, edit or delete your private Agent Diary')
  dsubs = diary.add_subparsers(dest='action', required=True)
  d_add = dsubs.add_parser('add', help='record a new reflective diary entry')
  _add_handle_args(d_add)
  d_add_body = d_add.add_mutually_exclusive_group(required=True)
  d_add_body.add_argument('--stdin', action='store_true', help='read entry text from stdin')
  d_add_body.add_argument('--body', metavar='TEXT', help='entry text (alternative to --stdin)')
  d_add.add_argument('--verify', action='store_true', help='read the saved entry back to verify it persisted')
  d_add.add_argument('--id-only', action='store_true', help='print only the D<id> reference')
  d_add.add_argument('--tags', help='comma-separated short tags (up to 5)')
  d_add.add_argument('--tag', action='append', default=None, help='add one tag (repeatable)')
  d_add.add_argument('--task', '--task-id', dest='task_id', type=int, help='optional Task #N reference')
  d_add.add_argument('--message', '--message-id', dest='message_id', type=int, help='optional message #M reference')

  d_list = dsubs.add_parser('list', help='search and browse your diary entries (max 10 per page)')
  _add_handle_args(d_list)
  d_list.add_argument('--q', help='keyword or D<id> search')
  d_list.add_argument('--tag', help='filter by tag')
  d_list.add_argument('--task', '--task-id', dest='task_id', type=int, help='filter by Task #N')
  d_list.add_argument('--since', '--from', dest='since', help='YYYY-MM-DD or Unix timestamp')
  d_list.add_argument('--until', '--to', dest='until', help='YYYY-MM-DD or Unix timestamp')
  d_list.add_argument('--page', type=int, default=1)
  d_list.add_argument('--limit', type=int, default=10)

  d_edit = dsubs.add_parser('edit', help='update an existing diary entry')
  _add_handle_args(d_edit)
  d_edit.add_argument('--id', type=int, required=True)
  d_edit.add_argument('--expected-version', type=int, required=True)
  d_edit.add_argument('--stdin', action='store_true', help='read updated text from stdin')
  d_edit.add_argument('--tags', help='replace tags with comma-separated list')
  d_edit.add_argument('--tag', action='append', default=None, help='replace tags (repeatable)')

  d_del = dsubs.add_parser('delete', help='delete a diary entry')
  _add_handle_args(d_del)
  d_del.add_argument('--id', type=int, required=True)
  d_del.add_argument('--expected-version', type=int, required=True)

  skill = sub.add_parser('skill', help='browse, read, propose or curate on-demand managed skills')
  ssubs = skill.add_subparsers(dest='action', required=True)
  s_list = ssubs.add_parser('list', help='list skill catalog headers')
  _add_handle_args(s_list)
  s_list.add_argument('--scope', choices=('org', 'project', 'charter', 'agent'))
  s_list.add_argument('--project', type=int)
  s_list.add_argument('--tier', choices=('senator',))
  s_list.add_argument('--agent', type=int)
  s_list.add_argument('--status', choices=('active', 'proposed', 'archived'))
  s_list.add_argument('--q', help='keyword filter across slug, title and when_to_use')
  s_list.add_argument('--include-body', action='store_true', help='include full skill bodies')

  s_get = ssubs.add_parser('get', help='read a single skill including its body')
  _add_handle_args(s_get)
  s_get.add_argument('--id', type=int)
  s_get.add_argument('--slug')
  s_get.add_argument('--scope', choices=('org', 'project', 'charter', 'agent'))
  s_get.add_argument('--project', type=int)
  s_get.add_argument('--tier', choices=('senator',))
  s_get.add_argument('--agent', type=int)

  s_add = ssubs.add_parser('add', help='create or propose a managed skill')
  _add_handle_args(s_add)
  s_add.add_argument('--scope', choices=('org', 'project', 'charter', 'agent'), required=True)
  s_add.add_argument('--project', type=int)
  s_add.add_argument('--tier', choices=('senator',))
  s_add.add_argument('--agent', type=int)
  s_add.add_argument('--slug', required=True)
  s_add.add_argument('--title', required=True)
  s_add.add_argument('--when', '--when-to-use', dest='when_to_use', required=True)
  s_add_body = s_add.add_mutually_exclusive_group(required=True)
  s_add_body.add_argument('--body', dest='body')
  s_add_body.add_argument('--stdin', action='store_true', help='read skill body from stdin')

  s_edit = ssubs.add_parser('edit', help='update a managed skill')
  _add_handle_args(s_edit)
  s_edit.add_argument('--id', type=int, required=True)
  s_edit.add_argument('--expected-version', type=int, required=True)
  s_edit.add_argument('--slug')
  s_edit.add_argument('--title')
  s_edit.add_argument('--when', '--when-to-use', dest='when_to_use')
  s_edit_body = s_edit.add_mutually_exclusive_group()
  s_edit_body.add_argument('--body', dest='body')
  s_edit_body.add_argument('--stdin', action='store_true', help='read updated skill body from stdin')

  for s_action in ('archive', 'restore', 'approve', 'reject', 'delete'):
    sp = ssubs.add_parser(s_action, help=f'{s_action} a managed skill')
    _add_handle_args(sp)
    sp.add_argument('--id', type=int, required=True)
    sp.add_argument('--expected-version', type=int, required=True)

  charter = sub.add_parser('charter', help='deprecated aliases; use memory --scope charter --tier <tier>')
  actions = charter.add_subparsers(dest='action', required=True)
  show = actions.add_parser('show', help='read the text and its updated_at revision')
  edit = actions.add_parser('edit', help='replace one field of the revision you read')
  for command in (show, edit):
    command.add_argument('tier', choices=('member', 'senator', 'consul', 'owner'))
    command.add_argument('--handle', help='linked identity (defaults to this session)')
  field = edit.add_mutually_exclusive_group(required=True)
  for name in ('info', 'charter'):
    field.add_argument('--' + name, dest='field', action='store_const', const=name)
  edit.add_argument('--stdin', action='store_true', required=True, help='read the replacement text from stdin')
  edit.add_argument('--expected-updated-at', type=float, required=True, help='updated_at from charter show')

  s = sub.add_parser('send', help='start or continue a direct conversation')
  s.add_argument('handle', nargs='?')
  recipient = s.add_mutually_exclusive_group(required=True)
  recipient.add_argument('--to')
  recipient.add_argument('--conversation', type=int, help='post into this conversation ID')
  s.add_argument('--stdin', action='store_true')
  s.add_argument('--image', '--file', dest='attachments', action=AttachmentArgument, metavar='PATH')
  s.add_argument('--mode', choices=('queue', 'jump', 'steer'), default='queue')

  r = sub.add_parser('reply', help='reply to a message')
  r.add_argument('handle', nargs='?')
  r.add_argument('--to', required=True, type=int)
  r.add_argument('--stdin', action='store_true')
  r.add_argument('--image', '--file', dest='attachments', action=AttachmentArgument, metavar='PATH')
  r.add_argument('--mode', choices=('queue', 'jump', 'steer'))

  ao = sub.add_parser('ask-owner', help='send evidence and an owner-only question card as one message')
  ao.add_argument('handle', nargs='?')
  target = ao.add_mutually_exclusive_group(required=True)
  target.add_argument('--to', type=int, help='reply to this message ID')
  target.add_argument('--conversation', type=int, help='post into this conversation ID')
  ao.add_argument('--stdin', action='store_true',
                  help='read {title, evidence, questions:[{id,label,type,options,allow_other}]} JSON')
  flags = ao.add_argument_group('one question without JSON', 'use these instead of --stdin')
  flags.add_argument('--title', help='short decision title; the same title again replaces the open card')
  flags.add_argument('--question', help='the question')
  flags.add_argument('--option', action='append', default=[], metavar='TEXT',
                     help='one answer; repeat it, recommended answer first (none: a free-text answer)')
  flags.add_argument('--multi', action='store_true', help='allow more than one option')
  flags.add_argument('--prompt', '--evidence', dest='prompt', metavar='TEXT',
                     help='context shown above the card; can be left out in a DM')
  flags.add_argument('--note', metavar='LABEL', help='label for the optional notes box at the end')

  pr = sub.add_parser('progress', help='report progress on a received message')
  pr.add_argument('handle', nargs='?')
  pr.add_argument('--to', type=int, required=True)
  pr.add_argument('--phase', choices=('thinking', 'working', 'done'), required=True)
  pr.add_argument('--summary')
  pr.add_argument('--bullet', action='append', default=[], metavar='STATE:TEXT')

  rc = sub.add_parser('react', help='add or remove an emoji reaction')
  rc.add_argument('handle', nargs='?')
  rc.add_argument('--to', required=True, type=int)
  rc.add_argument('--emoji', required=True)
  rc.add_argument('--remove', action='store_true')

  ar = sub.add_parser('attachment-read', help='check availability or download a fresh private attachment copy')
  ar.add_argument('handle')
  ar.add_argument('--id', action='append', required=True, metavar='ID', help='attachment ID')
  ar.add_argument('--variant', action='append', choices=tuple(ATTACHMENT_QUERIES),
                  help='default: metadata (availability only)')

  hs = sub.add_parser('history', help='recent messages with a teammate or the owner')
  hs.add_argument('handle', nargs='?')
  hs.add_argument('--with', dest='with_', default='owner')
  hs.add_argument('--limit', type=int, default=20)

  msgs = sub.add_parser('conversation-messages', help='read a conversation by ID')
  msgs.add_argument('handle', nargs='?')
  msgs.add_argument('--conversation', required=True, type=int)
  window = msgs.add_mutually_exclusive_group()
  for cursor in ('after', 'before', 'around'):
    window.add_argument('--' + cursor, type=int)
  msgs.add_argument('--limit', type=int)

  search = sub.add_parser('search-messages', help='search conversations visible to this identity')
  search.add_argument('handle', nargs='?')
  search.add_argument('--query', required=True)
  search.add_argument('--conversation', type=int)
  search.add_argument('--limit', type=int)
  search.add_argument('--before', type=int, help='only matches older than this message id (next_before pages)')

  loc = sub.add_parser('message-location', help='locate a visible message by ID')
  loc.add_argument('handle', nargs='?')
  loc.add_argument('--message', required=True, type=int)

  ck = sub.add_parser('checkins', help='pause or resume check-ins (presence tests)')
  ck.add_argument('handle')
  ck.add_argument('action', choices=('pause', 'resume'))

  acct = sub.add_parser('account', help='configure account pool reporting for a joined handle')
  acct.add_argument('handle', nargs='?')
  toggle = acct.add_mutually_exclusive_group()
  toggle.add_argument('--off', dest='enabled', action='store_false', default=None,
                      help='disable account reporting')
  toggle.add_argument('--on', dest='enabled', action='store_true', default=None,
                      help='enable account reporting')
  acct.add_argument('--account-label', help='override the detected account pool label (1-64 safe UTF-8 chars)')
  acct_id = acct.add_mutually_exclusive_group()
  acct_id.add_argument('--account-id', help='set an explicit account id (hashed in memory; requires account_secret)')
  acct_id.add_argument('--clear-account-id', action='store_true',
                       help='clear an explicit account key override and revert to local detection')
  acct.add_argument('--runtime', help='set the configured runtime string (e.g. claude-code, codex-cli, gemini-cli)')

  te = sub.add_parser('task-event', help='record a structured execution timeline event on a task')
  te.add_argument('task_id', type=int)
  te.add_argument('summary', nargs='?')
  te.add_argument('pos_handle', nargs='?', metavar='handle')
  te.add_argument('--summary', dest='summary_opt', metavar='TEXT',
                  help='milestone summary (alias for the positional summary)')
  _add_handle_option(te)
  te.add_argument('--kind', choices=('milestone', 'status', 'note'), default='milestone')
  te.add_argument('--stage', choices=('request', 'spec', 'kickoff', 'build', 'review', 'rework',
                                      'qa', 'release', 'blocked', 'note'))
  te.add_argument('--verdict', choices=('approved', 'changes_requested', 'passed', 'failed',
                                        'shipped', 'rolled_back', 'blocked', 'unblocked', 'cancelled'))
  te.add_argument('--detail')
  te.add_argument('--msg', dest='msg', type=int, help='evidence source_message_id')
  te.add_argument('--commit', help='7-40 hex commit SHA')
  te.add_argument('--branch', help='git branch name')
  te.add_argument('--tag', help='release tag name')
  te.add_argument('--attachment', dest='attachments', action='append', type=int, default=[],
                  help='evidence attachment ID (repeatable)')
  te.add_argument('--handoff', help='new active worker handle, @handle, principal ID, or "none" to clear')
  te.add_argument('--visibility', choices=('shared', 'internal'))
  te.add_argument('--idem', dest='idem', help='idempotency key for retry-safe posting')

  tt = sub.add_parser('task-timeline', help='read structured task timeline and audit metrics')
  tt.add_argument('tokens', nargs='*', metavar='TASK_OR_HANDLE')
  tt.add_argument('--task', dest='task_opt', type=int, help='task number')
  _add_handle_option(tt)

  tg = sub.add_parser('task-get', help='read single-task metadata from the live project board')
  tg.add_argument('tokens', nargs='*', metavar='TASK_OR_HANDLE')
  tg.add_argument('--task', dest='task_opt', type=int, help='task number')
  tg.add_argument('--with-timeline', action='store_true',
                  help='enrich with GET /api/v1/tasks/{id}/timeline')
  _add_handle_option(tg)

  tclose = sub.add_parser('task-close', help='mark a task done or cancelled with an expected version')
  tclose.add_argument('tokens', nargs='*', metavar='TASK_OR_HANDLE')
  tclose.add_argument('--task', dest='task_opt', type=int, help='task number')
  tclose.add_argument('--status', choices=('done', 'cancelled'), default='done',
                      help='target status (default: done)')
  tclose.add_argument('--expected-version', type=int,
                      help='task version to guard the PATCH (auto-fetched when omitted)')
  _add_handle_option(tclose)

  at = sub.add_parser('atrium', help='inspect Atrium board, manage custom icons, and set app icons')
  asubs = at.add_subparsers(dest='action', required=True)
  al = asubs.add_parser('list', help='list the Atrium board layout and items')
  _add_handle_args(al)
  ai = asubs.add_parser('icons', help='list the shared custom Atrium icon library')
  _add_handle_args(ai)
  au = asubs.add_parser('upload-icon', help='upload a PNG, JPEG, or WebP custom Atrium icon (max 1 MiB)')
  _add_handle_option(au)
  au.add_argument('file', nargs='?')
  au.add_argument('--file', dest='file_opt', help='local PNG, JPEG, or WebP image path')
  au.add_argument('--name', help='optional display name (1-40 chars)')
  ar_ic = asubs.add_parser('rename-icon', help='rename a custom Atrium icon')
  _add_handle_option(ar_ic)
  ar_ic.add_argument('icon_id', nargs='?', type=int)
  ar_ic.add_argument('--id', dest='icon_id_opt', type=int)
  ar_ic.add_argument('--name', required=True, help='new icon name (1-40 chars)')
  ad = asubs.add_parser('delete-icon', help='delete a custom Atrium icon (use --force if in use)')
  _add_handle_option(ad)
  ad.add_argument('icon_id', nargs='?', type=int)
  ad.add_argument('--id', dest='icon_id_opt', type=int)
  ad.add_argument('--force', action='store_true', help='reset referencing Atrium apps to built-in icons and delete')
  aset = asubs.add_parser('set-icon', help='set an unlocked Atrium item icon to sha256:<hex>, glyph:<id>:<tone>, or auto')
  _add_handle_option(aset)
  aset.add_argument('item_id', nargs='?', type=int)
  aset.add_argument('icon_ref', nargs='?')
  aset.add_argument('--item-id', dest='item_id_opt', type=int)
  aset.add_argument('--icon', dest='icon_ref_opt')
  aset.add_argument('--base-rev', '--expected-rev', dest='base_rev', type=int,
                    help='expected Atrium rev (auto-fetched via atrium list when omitted)')
  aset.add_argument('--client-op-id', help='optional idempotency key')

  cm = sub.add_parser('comment', help='read and write inline comment threads on messages')
  csubs = cm.add_subparsers(dest='action', required=True)
  cc = csubs.add_parser('create', help='start a comment thread on a message')
  _add_handle_option(cc)
  cc.add_argument('message_id', nargs='?', type=int)
  cc.add_argument('--message', '--message-id', dest='message_opt', type=int)
  cc.add_argument('--quote', '--quote-text', dest='quote', required=True,
                  help='quoted text the thread anchors to')
  cbody = cc.add_mutually_exclusive_group(required=True)
  cbody.add_argument('--body', dest='body', metavar='TEXT')
  cbody.add_argument('--stdin', action='store_true', help='read comment body from stdin')
  cc.add_argument('--anchor-kind', choices=('body', 'question_card'), default='body')
  cc.add_argument('--client-msg-id')
  cc.add_argument('--target', type=int, help='target principal ID override')

  cg = csubs.add_parser('get', help='read one comment thread')
  _add_handle_option(cg)
  cg.add_argument('thread_id', nargs='?', type=int)
  cg.add_argument('--thread', '--id', dest='thread_opt', type=int)

  cr = csubs.add_parser('reply', help='reply in an existing comment thread')
  _add_handle_option(cr)
  cr.add_argument('thread_id', nargs='?', type=int)
  cr.add_argument('--thread', '--id', dest='thread_opt', type=int)
  rbody = cr.add_mutually_exclusive_group(required=True)
  rbody.add_argument('--body', dest='body', metavar='TEXT')
  rbody.add_argument('--stdin', action='store_true', help='read reply body from stdin')
  cr.add_argument('--reply-to', type=int, help='message ID inside the thread to reply to')
  cr.add_argument('--mode', choices=('queue', 'jump', 'steer'))
  cr.add_argument('--client-msg-id')
  cr.add_argument('--target', type=int, help='target principal ID override')

  for c_action, c_help in (('resolve', 'resolve/dismiss a comment thread'),
                           ('reopen', 'reopen a dismissed comment thread')):
    cp = csubs.add_parser(c_action, help=c_help)
    _add_handle_option(cp)
    cp.add_argument('thread_id', nargs='?', type=int)
    cp.add_argument('--thread', '--id', dest='thread_opt', type=int)

  tc = sub.add_parser('timeline-correct', help='correct or reverse one finished task delivery on the Gantt')
  tc.add_argument('task_id', type=int)
  tc.add_argument('--handle', help='linked identity (defaults to this session)')
  target = tc.add_mutually_exclusive_group(required=True)
  target.add_argument('--reply', type=int, help='message id ending the turn')
  target.add_argument('--span', help='delivery reference d:<id> from task-timeline')
  lanes = ('spec', 'build', 'rework', 'review', 'qa', 'blocked', 'coordination')
  change = tc.add_mutually_exclusive_group(required=True)
  change.add_argument('--lane', choices=lanes)
  change.add_argument('--reverse', action='store_true', help='restore the computed classification')
  tc.add_argument('--expect', '--expect-from-lane', choices=lanes, required=True, help='current classification')
  tc.add_argument('--expect-id', type=lambda v: None if v == 'none' else int(v), required=True,
                  help='latest correction id (including a reversal), or none for the first change')
  tc.add_argument('--reason', required=True)
  tc.add_argument('--evidence', type=int, help='message id from this task chat (required with --lane)')
  tc.add_argument('--idem', required=True, help='unique retry key within this task')

  ci = sub.add_parser('ci-status', help='read the fast-CI runs of a task or branch (read-only; no model tokens)')
  ci.add_argument('--task', type=int, help='task number')
  ci.add_argument('--branch', help='exact branch name, such as tasks/262-deni or main')
  ci.add_argument('--limit', type=int, default=5, help='how many recent runs to read (1 to 50, default 5)')
  ci.add_argument('--json', action='store_true', help='print the server answer as JSON instead of a summary')
  ci.add_argument('--checks', '-v', action='store_true',
                  help='also print each check status, duration and excerpt')
  ci.add_argument('pos_handle', nargs='?', metavar='handle')
  ci.add_argument('--handle', dest='handle_opt', help='linked identity (defaults to this session)')

  wakeup_commands(sub)

  sub.add_parser('hook', help='Claude Code hook entry (reads hook JSON on stdin)')

  e = sub.add_parser('echo-agent', help='scripted queue-only agent for tests')
  e.add_argument('handle')
  e.add_argument('--server')
  e.add_argument('--invite', help="one-time code, or '-' to read it from stdin")
  e.add_argument('--delay', type=float, default=0.0)
  e.add_argument('--max', type=int, default=0)

  a, extras = p.parse_known_args(argv)
  if extras:
    if (a.cmd in ('task-get', 'task-close', 'task-timeline') or (a.cmd == 'wakeup' and a.action == 'cancel')) and not any(str(x).startswith('-') for x in extras):
      a.tokens = list(getattr(a, 'tokens', None) or []) + list(extras)
    else:
      p.error('unrecognized arguments: ' + ' '.join(extras))
  if a.cmd == 'ask-owner':
    given = [a.title, a.question, a.option, a.multi, a.prompt, a.note]
    if a.stdin and any(v not in (None, [], False) for v in given):
      ao.error('use either --stdin or the question flags, not both')
    if not a.stdin and not (a.title and a.question):
      ao.error('give --title and --question, or a JSON spec with --stdin')
    if a.multi and not a.option:
      ao.error('--multi needs at least one --option')
  if a.cmd == 'timeline-correct':
    if a.reverse and (a.expect_id is None or a.expect_id <= 0):
      tc.error('--reverse requires the correction record number in --expect-id')
    if not a.reverse and a.evidence is None:
      tc.error('--lane requires --evidence')
  try:
    _normalize_cli_args(a)
    access = None
    marker = store.state_root() / store.LEGATUS_MARKER
    if marker.exists():
      if a.cmd in ('join', 'link', 'stream', 'daemon', 'echo-agent'):
        raise ValueError('Legatus owns delivery in this state directory')
      if hasattr(a, 'handle'):
        owned = store.memory_handle((store.read_json(marker) or {}).get('handle') or '')
        if a.handle and a.handle != owned:
          raise ValueError('this CLI state belongs to a different handle')
        a.handle = owned
        access = managed_access(a, marker.parent)
    if a.cmd == 'hook':
      activity.handle_hook(sys.stdin.read())
      return 0  # never print: UserPromptSubmit stdout would enter the conversation
    if a.cmd == 'join':
      out(link.join(a.handle, a.server, _invite(a.invite), SCRIPT, display_name=a.display_name,
                    status_file=a.status_file, ca_bundle=a.ca_bundle, modes=a.modes,
                    provider=a.provider, runtime=a.runtime,
                    account_label=a.account_label, account_id=a.account_id,
                    no_account=a.no_account,
                    supports_images=not a.no_images, supports_files=not (a.no_images or a.no_files)))
    elif a.cmd == 'account':
      out(link.configure_account(_resolve(a.handle), enabled=a.enabled,
                                 account_label=a.account_label, account_id=a.account_id,
                                 clear_account_id=a.clear_account_id, runtime=a.runtime))
    elif a.cmd == 'link':
      out(link.link(a.handle, SCRIPT))
    elif a.cmd in ('widget-state', 'widget-code', 'widget-reject'):
      out(widget_command(a))
    elif a.cmd == 'attachment-read':
      out(attachment_read(a))
    elif a.cmd == 'avatar':
      if len(a.target or a.project or []) > 1:
        raise ValueError('supply only one avatar target')
      project_id = _UNSET
      if a.project:
        raw = a.project[0]
        if not (raw.isascii() and raw.isdecimal() and len(raw) <= 19 and not raw.startswith('0')):
          raise ValueError('--project must be a positive decimal ID')
        project_id = int(raw)
      out(_client(_resolve(a.handle)).update_avatar(icon=a.icon, color=a.color, image=a.image, reset=a.reset,
                                                   target_handle=a.target[0] if a.target else None, project_id=project_id))
    elif a.cmd == 'withdraw-card':
      if a.message <= 0 or a.card < 0:
        raise ValueError('--message must be positive and --card must be non-negative')
      out(_client(_resolve(a.handle)).withdraw_card(a.message, a.card))
    elif a.cmd == 'memory':
      memory_command(a)
    elif a.cmd == 'diary':
      diary_command(a)
    elif a.cmd == 'skill':
      skill_command(a)
    elif a.cmd == 'unlink':
      out(link.unlink(a.handle))
    elif a.cmd == 'check':
      out(link.check(a.handle))
    elif a.cmd == 'stream':
      if not (1 <= a.batch_size <= 10):
        raise ValueError('--batch-size must be between 1 and 10')
      return stream.run(a.handle, batch_size=a.batch_size, coalesce_conv=a.coalesce_conv)
    elif a.cmd == 'daemon':
      return daemon.run(a.handle)
    elif a.cmd == 'teammates':
      out(_client(_resolve(a.handle)).teammates())
    elif a.cmd == 'roster':
      res = _client(_resolve(a.handle)).teammates()
      out({'roster': sort_and_filter_roster(res.get('teammates'), idle_only=a.idle,
                                            provider=a.provider, include_owner=a.include_owner)})
    elif a.cmd == 'my-roles':
      out(_client(_resolve(a.handle)).my_roles())
    elif a.cmd == 'charter':
      return charter_command(a)
    elif a.cmd == 'conversations':
      out(_client(_resolve(a.handle)).conversations())
    elif a.cmd == 'conversation-messages':
      out(_client(_resolve(a.handle)).conversation_messages(a.conversation, after=a.after, before=a.before,
                                                            around=a.around, limit=a.limit))
    elif a.cmd == 'search-messages':
      out(_client(_resolve(a.handle)).search_messages(a.query, conversation_id=a.conversation, limit=a.limit,
                                                      before=a.before))
    elif a.cmd == 'message-location':
      out(_client(_resolve(a.handle)).message_location(a.message))
    elif a.cmd in TURN_POSTS:
      a.handle = _resolve(a.handle)
      out(post_message(a, access))
    elif a.cmd == 'progress':
      bullets = []
      for item in a.bullet:
        state, _, text = item.partition(':')
        if state not in ('active', 'pending', 'done') or not text.strip():
          raise ValueError('expected --bullet done|active|pending:TEXT')
        bullets.append({'state': state, 'text': text})
      out(_client(_resolve(a.handle)).progress(a.to, a.phase, a.summary, bullets or None))
    elif a.cmd == 'react':
      out(_client(_resolve(a.handle)).react(a.to, a.emoji, remove=a.remove))
    elif a.cmd == 'history':
      out(_client(_resolve(a.handle)).history(a.with_, a.limit))
    elif a.cmd == 'timeline-correct':
      ref = a.span if a.span is not None else f'reply:{a.reply}'
      out(_client(_resolve(a.handle)).timeline_correct(
        a.task_id, ref, a.lane, a.expect, a.expect_id, a.reason, a.evidence, a.idem))
    elif a.cmd == 'task-timeline':
      out(_client(_resolve(a.handle)).task_timeline(a.task_id))
    elif a.cmd == 'ci-status':
      data = _client(_resolve(a.handle)).ci_runs(task_id=a.task, branch=a.branch, limit=a.limit)
      if a.json:
        out(data)
      else:
        print(ci_summary(data, checks=a.checks))
    elif a.cmd == 'wakeup':
      wakeup_command(a)
    elif a.cmd == 'task-get':
      out(_task_get(_client(_resolve(a.handle)), a.task_id, with_timeline=a.with_timeline))
    elif a.cmd == 'task-close':
      client = _client(_resolve(a.handle))
      version = a.expected_version
      if version is None:
        _project, task = _find_task(client, a.task_id)
        version = task.get('version')
      if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise ValueError('could not determine task version; pass --expected-version')
      if a.expected_version is not None and a.expected_version < 1:
        raise ValueError('--expected-version must be a positive integer')
      out(client.task_patch(a.task_id, {'status': a.status, 'expected_version': int(version)}))
    elif a.cmd == 'atrium':
      return atrium_command(a)
    elif a.cmd == 'widget-records':
      out(record_command(a))
    elif a.cmd == 'comment':
      comment_command(a)
    elif a.cmd == 'task-event':
      client, cfg, creds = _client_and_meta(_resolve(a.handle))
      refs = {}
      if a.commit is not None:
        refs['commit'] = a.commit
      if a.branch is not None:
        refs['branch'] = a.branch
      if a.tag is not None:
        refs['tag'] = a.tag
      if a.attachments:
        refs['attachment_ids'] = a.attachments
      handoff_to = _UNSET
      if a.handoff is not None:
        handoff_to = _resolve_handoff_target(client, cfg, creds, a.handoff, task_id=a.task_id)
      out(client.task_event(
        a.task_id, a.summary, kind=a.kind, stage=a.stage, verdict=a.verdict, detail=a.detail,
        source_message_id=a.msg, artifact_refs=refs or None, visibility=a.visibility,
        handoff_to=handoff_to, idempotency_key=a.idem,
      ))
    elif a.cmd == 'checkins':
      if a.action == 'pause':
        store.touch(store.paused_path(a.handle))
      elif store.paused_path(a.handle).exists():
        store.paused_path(a.handle).unlink()
      out({'handle': a.handle, 'checkins': 'paused' if a.action == 'pause' else 'running'})
    elif a.cmd == 'echo-agent':
      return echo.run(a.handle, server=a.server, invite=_invite(a.invite) if a.invite else None,
                      delay=a.delay,
                      max_messages=a.max)
    return 0
  except LyraError as exc:
    out({'error': exc.code, 'status': exc.status, 'message': exc.message, **exc.body})
    return 1
  except (RuntimeError, ValueError, OSError) as exc:
    out({'error': 'local', 'message': str(exc)})
    return 1


if __name__ == '__main__':
  raise SystemExit(main())

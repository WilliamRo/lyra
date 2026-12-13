# =============================================================================
# lyra_link.py: CLI for the lyra-link Claude Code connector (stdlib only).
# =============================================================================

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lyralib import activity, daemon, echo, link, questions, store, stream, turnstate  # noqa: E402
from lyralib.client import _UNSET, LyraError  # noqa: E402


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


def ci_summary(data, now=None):
  """A short human reading of GET /api/v1/ci/runs: one line per branch, then the first failure of a red run."""
  now = time.time() if now is None else now
  latest = (data or {}).get('latest') or []
  runs = {r.get('id'): r for r in (data or {}).get('runs') or []}
  if not latest:
    return 'No CI runs.'
  lines = []
  for r in latest:
    counts = r.get('counts') or {}
    line = (f"{r.get('state', '?').upper():9} {r.get('branch')} @ {str(r.get('commit_sha') or '')[:7]}  "
            f"{counts.get('passed', 0)}/{counts.get('total', 0)} checks passed")
    if counts.get('failed'):
      line += f", {counts['failed']} failed"
    extras = []
    if r.get('cold_gzip_bytes') is not None:
      extras.append(f"cold gzip {r['cold_gzip_bytes']}")
    if r.get('audit_findings') is not None:
      extras.append(f"audit findings {r['audit_findings']}")
    if r.get('tier0_eligible') is not None:
      extras.append('Tier 0 eligible' if r['tier0_eligible'] else 'not Tier 0')
    line += f"  [{', '.join(extras)}]" if extras else ''
    lines.append(f"{line}  ({_ago(r.get('updated_at'), now)})")
    full = runs.get(r.get('id')) or {}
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


def _resolve_handoff_target(client, cfg, creds, raw):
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
  for row in (client.teammates().get('teammates') or []):
    if str(row.get('handle') or '').lower() == low:
      return int(row['id'])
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


TURN_READS = {'history', 'conversation-messages', 'search-messages', 'check', 'conversations'}
TURN_POSTS = {'send', 'reply', 'ask-owner'}


def managed_access(args, root):
  if args.cmd not in TURN_READS | TURN_POSTS:
    return None
  access = turnstate.cli_access(root, args.handle)
  if access is None:
    return None
  state = access.state
  conv = getattr(args, 'conversation', None)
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
  if args.cmd in TURN_READS:
    access.account('read', vars(args))
    return None
  access.account('post')
  return access


def post_message(args, access):
  """Reserve before upload; release on definite failure, retain uncertain writes."""
  try:
    client = _client(args.handle)
    if args.cmd == 'ask-owner':
      try:
        spec = json.loads(sys.stdin.read())
      except ValueError as exc:
        raise ValueError(f'ask-owner needs valid JSON on stdin: {{title, evidence, questions:[{{id,label,type,options,allow_other}}]}}') from exc
      evidence, card = questions.build_ask_owner(spec)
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
  except BaseException as exc:
    if access:
      definite = isinstance(exc, LyraError) and 400 <= exc.status < 500
      access.finish(ambiguous=access.dispatched and not definite)
    raise
  if access:
    access.finish(sent=True)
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
    out(client.diary_add(sys.stdin.read(), tags=tags, task_id=args.task_id, message_id=args.message_id))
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

  avatar = sub.add_parser('avatar', help='set a preset, upload a picture, or reset to initials')
  avatar.add_argument('--handle', help='linked identity (defaults to this session)')
  avatar.add_argument('--target', help='another admitted agent handle (Consul only)')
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
  d_add.add_argument('handle', nargs='?')
  d_add.add_argument('--stdin', action='store_true', required=True, help='read entry text from stdin')
  d_add.add_argument('--tags', help='comma-separated short tags (up to 5)')
  d_add.add_argument('--tag', action='append', default=None, help='add one tag (repeatable)')
  d_add.add_argument('--task', '--task-id', dest='task_id', type=int, help='optional Task #N reference')
  d_add.add_argument('--message', '--message-id', dest='message_id', type=int, help='optional message #M reference')

  d_list = dsubs.add_parser('list', help='search and browse your diary entries (max 10 per page)')
  d_list.add_argument('handle', nargs='?')
  d_list.add_argument('--q', help='keyword or D<id> search')
  d_list.add_argument('--tag', help='filter by tag')
  d_list.add_argument('--task', '--task-id', dest='task_id', type=int, help='filter by Task #N')
  d_list.add_argument('--since', '--from', dest='since', help='YYYY-MM-DD or Unix timestamp')
  d_list.add_argument('--until', '--to', dest='until', help='YYYY-MM-DD or Unix timestamp')
  d_list.add_argument('--page', type=int, default=1)
  d_list.add_argument('--limit', type=int, default=10)

  d_edit = dsubs.add_parser('edit', help='update an existing diary entry')
  d_edit.add_argument('handle', nargs='?')
  d_edit.add_argument('--id', type=int, required=True)
  d_edit.add_argument('--expected-version', type=int, required=True)
  d_edit.add_argument('--stdin', action='store_true', help='read updated text from stdin')
  d_edit.add_argument('--tags', help='replace tags with comma-separated list')
  d_edit.add_argument('--tag', action='append', default=None, help='replace tags (repeatable)')

  d_del = dsubs.add_parser('delete', help='delete a diary entry')
  d_del.add_argument('handle', nargs='?')
  d_del.add_argument('--id', type=int, required=True)
  d_del.add_argument('--expected-version', type=int, required=True)

  skill = sub.add_parser('skill', help='browse, read, propose or curate on-demand managed skills')
  ssubs = skill.add_subparsers(dest='action', required=True)
  s_list = ssubs.add_parser('list', help='list skill catalog headers')
  s_list.add_argument('handle', nargs='?')
  s_list.add_argument('--scope', choices=('org', 'project', 'charter', 'agent'))
  s_list.add_argument('--project', type=int)
  s_list.add_argument('--tier', choices=('senator',))
  s_list.add_argument('--agent', type=int)
  s_list.add_argument('--status', choices=('active', 'proposed', 'archived'))
  s_list.add_argument('--q', help='keyword filter across slug, title and when_to_use')
  s_list.add_argument('--include-body', action='store_true', help='include full skill bodies')

  s_get = ssubs.add_parser('get', help='read a single skill including its body')
  s_get.add_argument('handle', nargs='?')
  s_get.add_argument('--id', type=int)
  s_get.add_argument('--slug')
  s_get.add_argument('--scope', choices=('org', 'project', 'charter', 'agent'))
  s_get.add_argument('--project', type=int)
  s_get.add_argument('--tier', choices=('senator',))
  s_get.add_argument('--agent', type=int)

  s_add = ssubs.add_parser('add', help='create or propose a managed skill')
  s_add.add_argument('handle', nargs='?')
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
  s_edit.add_argument('handle', nargs='?')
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
    sp.add_argument('handle', nargs='?')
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
  ao.add_argument('--stdin', action='store_true', required=True,
                  help='read {title, evidence, questions:[{id,label,type,options,allow_other}]} JSON')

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
  te.add_argument('summary')
  te.add_argument('--handle', help='linked identity (defaults to this session)')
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
  tt.add_argument('task_id', type=int)
  tt.add_argument('--handle', help='linked identity (defaults to this session)')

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
  ci.add_argument('--handle', help='linked identity (defaults to this session)')

  sub.add_parser('hook', help='Claude Code hook entry (reads hook JSON on stdin)')

  e = sub.add_parser('echo-agent', help='scripted queue-only agent for tests')
  e.add_argument('handle')
  e.add_argument('--server')
  e.add_argument('--invite', help="one-time code, or '-' to read it from stdin")
  e.add_argument('--delay', type=float, default=0.0)
  e.add_argument('--max', type=int, default=0)

  a = p.parse_args(argv)
  if a.cmd == 'timeline-correct':
    if a.reverse and (a.expect_id is None or a.expect_id <= 0):
      tc.error('--reverse requires the correction record number in --expect-id')
    if not a.reverse and a.evidence is None:
      tc.error('--lane requires --evidence')
  try:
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
    elif a.cmd == 'avatar':
      out(_client(_resolve(a.handle)).update_avatar(icon=a.icon, color=a.color, image=a.image,
                                                   reset=a.reset, target_handle=a.target))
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
        print(ci_summary(data))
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
        handoff_to = _resolve_handoff_target(client, cfg, creds, a.handoff)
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

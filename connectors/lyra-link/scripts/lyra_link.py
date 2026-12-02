# =============================================================================
# lyra_link.py: CLI for the lyra-link Claude Code connector (stdlib only).
# =============================================================================

import argparse
import hashlib
import json
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lyralib import activity, daemon, echo, link, questions, store, stream  # noqa: E402
from lyralib.client import LyraError  # noqa: E402


SCRIPT = Path(__file__).resolve()


def out(obj):
  print(json.dumps(obj, ensure_ascii=False, indent=1))


def _client(handle):
  c, _cfg, _ = daemon.client_for(handle)
  return c


def _resolve(handle):
  if handle:
    return handle
  from lyralib import procwatch
  pid = procwatch.find_owner()
  h = store.linked_handle_for_pid(pid) if pid else None
  if not h:
    raise RuntimeError('no handle given and this session is not linked')
  return h


def message_parts(args, client):
  body = sys.stdin.read() if args.stdin else ''
  if not body.strip() and not args.image:
    raise ValueError('provide a message with --stdin or an image with --image PATH')
  return body, [client.upload_attachment(path)['id'] for path in args.image]


def charter_command(args):
  client = _client(_resolve(args.handle))
  policy = client.role_policy(args.tier)
  if args.action == 'show':
    out(policy)
    return 0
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
    if (args.scope == 'project') != (args.project is not None):
      raise ValueError('--project N is required only for project scope')
  client = _client(handle)
  if args.action == 'read-ack':
    revision = args.revision if args.revision is not None else link.snapshot_revision(handle)
    out(client.memory_read_ack(revision))
  elif args.action == 'show':
    out(client.memory_show(args.scope, args.project))
  elif args.action == 'add':
    out(client.memory_add(args.scope, sys.stdin.read(), args.project))
  elif args.action == 'patch':
    out(client.memory_patch(args.id, sys.stdin.read(), args.expected_version))
  elif args.action == 'remove':
    out(client.memory_remove(args.id, args.expected_version))
  else:
    out(client.memory_decide(args.id, args.action))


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

  memory = sub.add_parser('memory', help='read, propose or curate shared notes')
  notes = memory.add_subparsers(dest='action', required=True)
  for name in ('show', 'add', 'patch', 'remove', 'approve', 'reject', 'snapshot', 'read-ack'):
    note = notes.add_parser(name)
    note.add_argument('handle', nargs='?')
    if name == 'read-ack':
      note.add_argument('--revision', type=int, help='org revision shown in the snapshot you read')
    if name in ('show', 'add'):
      note.add_argument('--scope', choices=('org', 'project'), default='org', required=name == 'add')
      note.add_argument('--project', type=int)
    if name in ('patch', 'remove', 'approve', 'reject'):
      note.add_argument('--id', type=int, required=True)
    if name in ('patch', 'remove'):
      note.add_argument('--expected-version', type=int, required=True)
    if name in ('add', 'patch'):
      note.add_argument('--stdin', action='store_true', required=True, help='read note text from stdin')

  charter = sub.add_parser('charter', help='read and edit role texts')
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
  s.add_argument('--to', required=True)
  s.add_argument('--stdin', action='store_true')
  s.add_argument('--image', action='append', default=[], metavar='PATH')
  s.add_argument('--mode', choices=('queue', 'jump'), default='queue')

  r = sub.add_parser('reply', help='reply to a message')
  r.add_argument('handle', nargs='?')
  r.add_argument('--to', required=True, type=int)
  r.add_argument('--stdin', action='store_true')
  r.add_argument('--image', action='append', default=[], metavar='PATH')
  r.add_argument('--mode', choices=('queue', 'jump'))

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

  sub.add_parser('hook', help='Claude Code hook entry (reads hook JSON on stdin)')

  e = sub.add_parser('echo-agent', help='scripted queue-only agent for tests')
  e.add_argument('handle')
  e.add_argument('--server')
  e.add_argument('--invite', help="one-time code, or '-' to read it from stdin")
  e.add_argument('--delay', type=float, default=0.0)
  e.add_argument('--max', type=int, default=0)

  a = p.parse_args(argv)
  try:
    if a.cmd == 'hook':
      activity.handle_hook(sys.stdin.read())
      return 0  # never print: UserPromptSubmit stdout would enter the conversation
    if a.cmd == 'join':
      out(link.join(a.handle, a.server, _invite(a.invite), SCRIPT, display_name=a.display_name,
                    status_file=a.status_file, ca_bundle=a.ca_bundle, modes=a.modes,
                    supports_images=not a.no_images))
    elif a.cmd == 'link':
      out(link.link(a.handle, SCRIPT))
    elif a.cmd == 'memory':
      memory_command(a)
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
    elif a.cmd in ('send', 'reply'):
      h = _resolve(a.handle)
      client = _client(h)
      body, ids = message_parts(a, client)
      if a.cmd == 'reply':
        identity = f'{h}:{a.to}:{body}'
        if ids:
          identity = json.dumps([h, a.to, body, ids])
        key = hashlib.sha256(identity.encode()).hexdigest()[:40]
        out(client.reply(a.to, body, mode=a.mode, client_msg_id=key, attachment_ids=ids))
      else:
        out(client.send(a.to, body, mode=a.mode, client_msg_id=str(uuid.uuid4()), attachment_ids=ids))
    elif a.cmd == 'ask-owner':
      h = _resolve(a.handle)
      client = _client(h)
      try:
        spec = json.loads(sys.stdin.read())
      except ValueError as exc:
        raise ValueError(f'ask-owner needs valid JSON on stdin: {exc}') from exc
      evidence, card = questions.build_ask_owner(spec)
      body = questions.render_message(evidence, card)
      if a.to is not None:
        key = hashlib.sha256(f'{h}:{a.to}:{body}'.encode()).hexdigest()[:40]
        out(client.reply(a.to, body, client_msg_id=key))
      else:
        out(client.conversation_send(a.conversation, body, client_msg_id=str(uuid.uuid4())))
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

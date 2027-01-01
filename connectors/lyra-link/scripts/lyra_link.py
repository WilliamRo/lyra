# =============================================================================
# lyra_link.py: CLI for the lyra-link Claude Code connector (stdlib only).
# =============================================================================

import argparse
import base64
from datetime import datetime, timedelta, timezone
import difflib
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
from lyralib.client import (  # noqa: E402
  ATTACHMENT_QUERIES, Client, _UNSET, LyraError, detect_attachment_is_file, validate_attachment_file,
)


SCRIPT = Path(__file__).resolve()
TASK_EVENT_SUMMARY_MAX = 240
TASK_EVENT_DETAIL_MAX = 2000
TASK_EVENT_MAX_ATTACHMENTS = 8
TASK_EVENT_STAGES = ('request', 'spec', 'kickoff', 'build', 'review', 'rework', 'qa', 'release', 'blocked', 'note')
TASK_EVENT_VERDICTS = ('approved', 'changes_requested', 'passed', 'failed',
                       'shipped', 'rolled_back', 'blocked', 'unblocked', 'cancelled')
_HANDLE_TOKEN_RE = re.compile(r'[a-z0-9][a-z0-9_-]{0,31}')
_INVALID_CHOICE_RE = re.compile(r"invalid choice: '([^']+)'")


def tool_version(script_path=None):
  """Identify the installed lyra_link.py release tag or git checkout without spawning subprocesses."""
  base = (Path(script_path) if script_path is not None else SCRIPT).resolve()
  parents = base.parents
  if len(parents) > 3:
    pin_path = parents[3] / 'pin.json'
    try:
      if pin_path.is_file():
        pin = json.loads(pin_path.read_text(encoding='utf-8'))
        if isinstance(pin, dict) and isinstance(pin.get('tag'), str) and pin['tag'].strip():
          tag = pin['tag'].strip()
          tree = pin.get('tree')
          if isinstance(tree, str) and len(tree) >= 8:
            return f'{tag} ({tree[:8]})'
          return tag
    except (OSError, ValueError):
      pass
  if len(parents) > 1:
    ver_path = parents[1] / 'VERSION'
    try:
      if ver_path.is_file():
        first = ver_path.read_text(encoding='utf-8').strip().splitlines()[:1]
        if first and first[0].strip():
          return first[0].strip()
    except OSError:
      pass
  if len(parents) > 3:
    git_entry = parents[3] / '.git'
    try:
      git_dir = None
      if git_entry.is_dir():
        git_dir = git_entry
      elif git_entry.is_file():
        line = git_entry.read_text(encoding='utf-8').strip()
        if line.startswith('gitdir:'):
          raw = Path(line.split(':', 1)[1].strip())
          git_dir = raw if raw.is_absolute() else (git_entry.parent / raw).resolve()
      if git_dir is not None and (git_dir / 'HEAD').is_file():
        head = (git_dir / 'HEAD').read_text(encoding='utf-8').strip()
        if head.startswith('ref:'):
          ref_name = head.split(':', 1)[1].strip()
          sha = None
          ref_file = git_dir / ref_name
          if ref_file.is_file():
            sha = ref_file.read_text(encoding='utf-8').strip()
          else:
            common = git_dir
            cd_file = git_dir / 'commondir'
            if cd_file.is_file():
              rel = Path(cd_file.read_text(encoding='utf-8').strip())
              common = rel if rel.is_absolute() else (git_dir / rel).resolve()
            packed = common / 'packed-refs'
            if packed.is_file():
              for pline in packed.read_text(encoding='utf-8', errors='replace').splitlines():
                if not pline or pline.startswith(('#', '^')):
                  continue
                parts = pline.split(' ', 1)
                if len(parts) == 2 and parts[1].strip() == ref_name:
                  sha = parts[0].strip()
                  break
          branch = ref_name.removeprefix('refs/heads/')
          if sha and len(sha) >= 8:
            return f'git:{sha[:8]} ({branch})'
          return f'git ({branch})'
        if len(head) >= 8:
          return f'git:{head[:8]}'
    except OSError:
      pass
  return 'source'


class _LyraArgumentParser(argparse.ArgumentParser):
  """Show only the invoked subcommand's help on errors, and version hints on unknown commands."""

  _is_root = False
  _subcommand_names = ()

  def error(self, message):
    if self._is_root:
      ver = tool_version()
      match = _INVALID_CHOICE_RE.search(message)
      if match:
        bad = match.group(1)
        sys.stderr.write(f"{self.prog}: error: unknown command '{bad}' (installed tool: {ver})\n")
        close = difflib.get_close_matches(bad, self._subcommand_names, n=3)
        if close:
          sys.stderr.write(f"Did you mean: {', '.join(close)}?\n")
        sys.stderr.write(
          f"Hint: if a doc or skill names '{bad}', this installed copy of lyra_link.py may be older than the docs. "
          f"Run `{self.prog} --help` to see available commands.\n"
        )
        self.exit(2)
      sys.stderr.write(f"usage: {self.prog} [--handle HANDLE] [--version] <command> [args ...]\n")
      sys.stderr.write(f"{self.prog}: error: {message} (installed tool: {ver})\n")
      sys.stderr.write(f"Run `{self.prog} --help` to list available commands.\n")
      self.exit(2)
    sys.stderr.write(self.format_help())
    has_sub = any(isinstance(act, argparse._SubParsersAction) for act in self._actions)
    if has_sub and _INVALID_CHOICE_RE.search(message):
      sys.stderr.write(f"\n{self.prog}: error: {message} (installed tool: {tool_version()})\n")
    else:
      sys.stderr.write(f"\n{self.prog}: error: {message}\n")
    self.exit(2)


def _invoked_parser(parser, namespace):
  cur = parser
  while True:
    found = None
    for action in cur._actions:
      if isinstance(action, argparse._SubParsersAction):
        chosen = getattr(namespace, action.dest, None)
        if chosen and chosen in action.choices:
          found = action.choices[chosen]
        break
    if found is None:
      return cur
    cur = found


def _brief_one_line(text, limit=180):
  flat = ' '.join(str(text or '').split())
  if len(flat) <= limit:
    return flat
  return flat[:max(1, limit - 1)].rstrip() + '\u2026'


def _brief_artifact_refs(refs):
  if not isinstance(refs, dict):
    return ''
  parts = []
  commit = refs.get('commit')
  if isinstance(commit, str) and commit:
    parts.append(commit[:8])
  branch = refs.get('branch')
  if isinstance(branch, str) and branch:
    parts.append(branch)
  tag = refs.get('tag')
  if isinstance(tag, str) and tag:
    parts.append(tag)
  aids = [str(i) for i in (refs.get('attachment_ids') or []) if type(i) is int]
  if aids:
    parts.append(f"att:{','.join(aids)}")
  return f" [{', '.join(parts)}]" if parts else ''


def conversations_brief(data, now=None):
  now = time.time() if now is None else now
  items = data.get('conversations') if isinstance(data, dict) else (data or [])
  if not items:
    return 'No conversations.'
  lines = []
  for c in items:
    if not isinstance(c, dict):
      continue
    cid = c.get('id', '?')
    kind = c.get('kind') or '?'
    title = c.get('title')
    if not title:
      members = [m for m in (c.get('members') or []) if isinstance(m, dict)]
      peers = [f"@{m.get('handle') or m.get('display_name') or '?'}" for m in members[:4]]
      title = ', '.join(peers) if peers else 'untitled'
    else:
      title = _brief_one_line(title, 90)
    extra = []
    if c.get('task_id') is not None:
      extra.append(f"task=#{c['task_id']}")
    elif c.get('project_id') is not None:
      extra.append(f"project=#{c['project_id']}")
    unread = c.get('unread_count')
    if isinstance(unread, int) and unread > 0:
      extra.append(f"unread={unread}")
    last = c.get('last_message') if isinstance(c.get('last_message'), dict) else {}
    last_id = last.get('id') or c.get('last_message_id')
    last_ts = last.get('created_at') if last.get('created_at') is not None else c.get('updated_at')
    tail = []
    if last_id is not None:
      tail.append(f"last=#{last_id}")
    if isinstance(last_ts, (int, float)):
      tail.append(f"({_ago(last_ts, now)})")
    meta = ('  ' + ' '.join(extra)) if extra else ''
    suffix = ('  ' + ' '.join(tail)) if tail else ''
    lines.append(f"#{cid} [{kind}] {title}{meta}{suffix}")
  return '\n'.join(lines) if lines else 'No conversations.'


def messages_brief(data, now=None):
  now = time.time() if now is None else now
  msgs = data.get('messages') if isinstance(data, dict) else (data or [])
  lines = []
  if isinstance(data, dict) and data.get('conversation_id') is not None:
    hdr = f"conv #{data['conversation_id']}"
    if data.get('kind'):
      hdr += f" ({data['kind']})"
    if data.get('task_id') is not None:
      hdr += f" task #{data['task_id']}"
    if data.get('title'):
      hdr += f" - {_brief_one_line(data['title'], 90)}"
    total = data.get('total_count')
    count_txt = f"{len(msgs)} of {total}" if isinstance(total, int) else f"{len(msgs)}"
    lines.append(f"{hdr} [{count_txt} msgs]")
  if not msgs:
    lines.append('No messages.')
    return '\n'.join(lines)
  for m in msgs:
    if not isinstance(m, dict):
      continue
    sender = m.get('sender') if isinstance(m.get('sender'), dict) else {}
    who = sender.get('handle') or sender.get('display_name') or '?'
    parts = [f"#{m.get('id', '?')} @{who} ({_ago(m.get('created_at'), now)})"]
    rep = m.get('reply_to')
    if isinstance(rep, dict) and rep.get('id') is not None:
      parts.append(f"->#{rep['id']}")
    elif isinstance(rep, int):
      parts.append(f"->#{rep}")
    if m.get('comment_thread_id') is not None:
      parts.append(f"[ct#{m['comment_thread_id']}]")
    atts = [str(a.get('id')) for a in (m.get('attachments') or []) if isinstance(a, dict) and a.get('id') is not None]
    if atts:
      parts.append(f"[att:{','.join(atts)}]")
    body = _brief_one_line(m.get('body') or '', 180)
    if not body and m.get('message_kind') and m.get('message_kind') != 'text':
      body = f"[{m['message_kind']}]"
    lines.append(f"{' '.join(parts)}: {body}")
  return '\n'.join(lines)


def task_timeline_brief(data, now=None):
  now = time.time() if now is None else now
  data = data if isinstance(data, dict) else {}
  task = data.get('task') if isinstance(data.get('task'), dict) else {}
  tid = task.get('id', '?')
  status = task.get('status') or '?'
  hdr = f"Task #{tid} [{status}]"
  aw = task.get('active_worker')
  if isinstance(aw, dict) and aw.get('handle'):
    hdr += f" active=@{aw['handle']}"
  if task.get('version') is not None:
    hdr += f" v{task['version']}"
  if task.get('title'):
    hdr += f" - {_brief_one_line(task['title'], 120)}"
  lines = [hdr]
  entries = data.get('entries') or []
  if not entries:
    lines.append('  (no timeline entries)')
    return '\n'.join(lines)
  for e in entries:
    if not isinstance(e, dict):
      continue
    actor = (e.get('actor') or {}).get('handle') or '?'
    stage = e.get('stage') or e.get('kind') or 'event'
    verdict = e.get('verdict')
    tag = f"{stage}/{verdict}" if verdict else stage
    ho = e.get('handoff')
    ho_str = ''
    if isinstance(ho, dict) and 'to' in ho:
      to = ho.get('to')
      if isinstance(to, dict) and to.get('handle'):
        ho_str = f" ->@{to['handle']}"
      elif to is None:
        ho_str = ' ->none'
    ref_str = _brief_artifact_refs(e.get('artifact_refs'))
    summary = _brief_one_line(e.get('summary') or '', 160)
    lines.append(f"  #{e.get('id', '?')} [{tag}] @{actor}{ho_str} ({_ago(e.get('created_at'), now)}){ref_str}: {summary}")
  return '\n'.join(lines)


def roster_brief(rows):
  if not rows:
    return 'No teammates.'
  lines = []
  for item in rows:
    if not isinstance(item, dict):
      continue
    handle = item.get('handle') or '?'
    online = bool(item.get('online'))
    held = bool(item.get('hold'))
    if held:
      status = 'held'
    elif item.get('effective_status'):
      status = str(item['effective_status'])
    elif online:
      status = 'working' if item.get('busy') else 'idle'
    else:
      status = 'offline'
    role = f" ({item['role']})" if item.get('role') else ''
    prov = item.get('provider') or (item.get('pool') or {}).get('provider') or ''
    model = item.get('model') or ''
    tail = ''
    if prov and model:
      tail = f"  {prov}/{model}"
    elif prov:
      tail = f"  {prov}"
    elif model:
      tail = f"  {model}"
    lines.append(
      f"@{handle}{role}  {status}  wait={int(item.get('waiting') or 0)} tasks={int(item.get('active_tasks') or 0)}{tail}"
    )
  return '\n'.join(lines) if lines else 'No teammates.'


def task_event_brief(res):
  res = res if isinstance(res, dict) else {}
  te = res.get('timeline_entry') if isinstance(res.get('timeline_entry'), dict) else (
    res.get('entry') if isinstance(res.get('entry'), dict) else {}
  )
  task = res.get('task') if isinstance(res.get('task'), dict) else {}
  tid = te.get('task_id') or task.get('id') or '?'
  eid = te.get('id', '?')
  stage = te.get('stage') or te.get('kind') or 'milestone'
  verdict = te.get('verdict')
  tag = f"{stage}/{verdict}" if verdict else stage
  actor = (te.get('actor') or {}).get('handle')
  actor_s = f" @{actor}" if actor else ''
  aw_s = ''
  if 'active_worker' in task:
    aw = task.get('active_worker')
    if isinstance(aw, dict) and aw.get('handle'):
      aw_s = f" active=@{aw['handle']}"
    elif aw is None:
      aw_s = ' active=none'
  ref_s = _brief_artifact_refs(te.get('artifact_refs'))
  idem_s = ' (idempotent)' if res.get('idempotent') else ''
  summary = _brief_one_line(te.get('summary') or '', 120)
  return f"Task #{tid} milestone #{eid} [{tag}]{actor_s}{aw_s}{ref_s}{idem_s}: {summary}"


_PROJECT_STATUS_ORDER = ('open', 'in_progress', 'in_review', 'blocked', 'done', 'cancelled')


def _format_bytes(size):
  if not isinstance(size, int) or isinstance(size, bool) or size < 0:
    return None
  if size < 1024:
    return f'{size} B'
  if size < 1024 * 1024:
    return f'{size / 1024:.1f} KiB'
  return f'{size / (1024 * 1024):.1f} MiB'


def attachment_upload_brief(att, *, filename=None, mime=None, size_bytes=None):
  att = att if isinstance(att, dict) else {}
  aid = att.get('id', '?')
  ct = att.get('mime_type') or mime
  sz = att.get('size_bytes') if att.get('size_bytes') is not None else size_bytes
  name = att.get('filename') or filename
  parts = []
  if ct:
    parts.append(str(ct))
  sz_txt = _format_bytes(sz)
  if sz_txt:
    parts.append(sz_txt)
  if name:
    parts.append(str(name))
  return f"attachment #{aid} ({', '.join(parts)})" if parts else f"attachment #{aid}"


def _project_task_counts(project):
  raw = project.get('task_counts') if isinstance(project, dict) else None
  if isinstance(raw, dict):
    counts = {k: int(v) for k, v in raw.items() if isinstance(v, int) and not isinstance(v, bool)}
    if 'total' not in counts:
      counts['total'] = sum(v for k, v in counts.items() if k != 'total')
    return counts
  tasks = project.get('tasks') if isinstance(project, dict) and isinstance(project.get('tasks'), list) else []
  counts = dict.fromkeys(('total', *_PROJECT_STATUS_ORDER), 0)
  for t in tasks:
    if not isinstance(t, dict) or t.get('kind') == 'thread':
      continue
    counts['total'] += 1
    st = str(t.get('status') or 'open')
    counts[st] = counts.get(st, 0) + 1
  return counts


def _project_summary(project):
  members = project.get('members') if isinstance(project.get('members'), list) else []
  tasks = project.get('tasks') if isinstance(project.get('tasks'), list) else []
  counts = _project_task_counts(project)
  pm = project.get('pm') if isinstance(project.get('pm'), dict) else None
  pm_brief = ({k: pm[k] for k in ('id', 'handle', 'display_name', 'role') if k in pm} if pm else None)
  return {
    'id': project.get('id'),
    'name': project.get('name'),
    'description': project.get('description'),
    'pm': pm_brief,
    'conversation_id': project.get('conversation_id'),
    'member_count': len(members),
    'task_count': int(counts.get('total', len(tasks))),
    'task_counts': counts,
  }


def _project_detail(project):
  members = project.get('members') if isinstance(project.get('members'), list) else []
  tasks = project.get('tasks') if isinstance(project.get('tasks'), list) else []
  counts = _project_task_counts(project)
  pm = project.get('pm') if isinstance(project.get('pm'), dict) else None
  return {
    **{k: v for k, v in project.items() if k != 'avatar'},
    'id': project.get('id'),
    'name': project.get('name'),
    'description': project.get('description'),
    'pm': pm,
    'members': members,
    'member_count': len(members),
    'conversation_id': project.get('conversation_id'),
    'task_count': int(counts.get('total', len(tasks))),
    'task_counts': counts,
    'tasks': tasks,
  }


def _task_counts_brief(counts):
  if not isinstance(counts, dict):
    return ''
  ordered = list(_PROJECT_STATUS_ORDER) + [
    k for k in counts if k != 'total' and k not in _PROJECT_STATUS_ORDER
  ]
  parts = [f'{counts[k]} {k}' for k in ordered if isinstance(counts.get(k), int) and counts[k] > 0]
  return ', '.join(parts)


def projects_brief(rows):
  if not rows:
    return 'No projects.'
  lines = []
  for p in rows:
    if not isinstance(p, dict):
      continue
    pid = p.get('id', '?')
    name = _brief_one_line(p.get('name') or 'untitled', 80)
    meta = []
    if p.get('conversation_id') is not None:
      meta.append(f"conv #{p['conversation_id']}")
    pm = p.get('pm') if isinstance(p.get('pm'), dict) else None
    if pm and (pm.get('handle') or pm.get('display_name')):
      meta.append(f"PM @{pm.get('handle') or pm.get('display_name')}")
    meta.append(f"{int(p.get('member_count') or 0)} members")
    total = int(p.get('task_count') or 0)
    breakdown = _task_counts_brief(p.get('task_counts'))
    meta.append(f"{total} tasks: {breakdown}" if breakdown else f"{total} tasks")
    desc = _brief_one_line(p.get('description') or '', 120)
    suffix = f' - {desc}' if desc else ''
    lines.append(f"#{pid} {name} ({', '.join(meta)}){suffix}")
  return '\n'.join(lines) if lines else 'No projects.'


def project_detail_brief(project):
  p = project if isinstance(project, dict) else {}
  pid = p.get('id', '?')
  name = _brief_one_line(p.get('name') or 'untitled', 100)
  hdr_meta = []
  if p.get('conversation_id') is not None:
    hdr_meta.append(f"conv #{p['conversation_id']}")
  pm = p.get('pm') if isinstance(p.get('pm'), dict) else None
  if pm and (pm.get('handle') or pm.get('display_name')):
    hdr_meta.append(f"PM @{pm.get('handle') or pm.get('display_name')}")
  hdr = f"Project #{pid}: {name}" + (f" ({', '.join(hdr_meta)})" if hdr_meta else '')
  lines = [hdr]
  desc = _brief_one_line(p.get('description') or '', 200)
  if desc:
    lines.append(f"Description: {desc}")
  members = [m for m in (p.get('members') or []) if isinstance(m, dict)]
  member_labels = [f"@{m.get('handle') or m.get('display_name') or m.get('id', '?')}" for m in members]
  lines.append(f"Members ({len(members)}): {', '.join(member_labels) if member_labels else 'none'}")
  counts = _project_task_counts(p)
  total = int(counts.get('total', 0))
  breakdown = _task_counts_brief(counts)
  lines.append(f"Tasks ({total}): {breakdown}" if breakdown else f"Tasks ({total})")
  tasks = [t for t in (p.get('tasks') or []) if isinstance(t, dict)]
  if not tasks:
    lines.append('  (no tasks)')
  else:
    for t in tasks:
      tid = t.get('id', '?')
      status = t.get('status') or '?'
      tag = f"thread/{status}" if t.get('kind') == 'thread' else str(status)
      title = _brief_one_line(t.get('title') or 'untitled', 100)
      extra = []
      if t.get('conversation_id') is not None:
        extra.append(f"conv #{t['conversation_id']}")
      aw = t.get('active_worker') if isinstance(t.get('active_worker'), dict) else None
      if aw and aw.get('handle'):
        extra.append(f"active=@{aw['handle']}")
      assignees = [f"@{a.get('handle') or a.get('display_name') or '?'}"
                   for a in (t.get('assignees') or []) if isinstance(a, dict)]
      if assignees:
        extra.append(f"assignees={','.join(assignees)}")
      tail = f" ({', '.join(extra)})" if extra else ''
      lines.append(f"  #{tid} [{tag}] {title}{tail}")
  return '\n'.join(lines)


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


def _format_prior_failure_line(item, full, now, *, extra_older=0):
  rid = item.get('id')
  state = item.get('state') or 'failed'
  branch = item.get('branch') or '?'
  counts = item.get('counts') or {}
  ago = _ago(item.get('updated_at') or item.get('finished_at'), now)
  parts = []
  if counts.get('total'):
    parts.append(f"{counts.get('passed', 0)}/{counts['total']} passed")
    if counts.get('failed'):
      parts.append(f"{counts['failed']} failed")
  parts.append(ago)
  line = f"    prior failure: #{rid} {state} on {branch} ({', '.join(parts)})"
  bad = next((c for c in (full or {}).get('checks') or [] if isinstance(c, dict) and c.get('state') in ('failed', 'error')), None)
  if bad:
    first = (bad.get('excerpt') or '').strip().splitlines()[:1]
    line += f" - {bad.get('name')}" + (f": {first[0][:140]}" if first else '')
  if extra_older > 0:
    line += f"  [+{extra_older} older on commit]"
  return line


def _prior_failure_lines(run, last_failure, prior_n, runs_by_id, now, *, all_priors=False):
  lf_id = last_failure.get('id')
  extra_older = max(0, prior_n - 1) if not all_priors else 0
  lines = [_format_prior_failure_line(last_failure, runs_by_id.get(lf_id), now, extra_older=extra_older)]
  if not all_priors or prior_n <= 1:
    return lines
  target_id = run.get('id')
  target_sha = run.get('commit_sha')
  target_task = run.get('task_id')
  target_branch = run.get('branch')
  target_ts = run.get('updated_at') or 0
  older = []
  for item in runs_by_id.values():
    iid = item.get('id')
    if iid is None or iid == lf_id:
      continue
    if target_id is not None and (item.get('updated_at') or 0, iid) >= (target_ts, target_id):
      continue
    if item.get('commit_sha') != target_sha:
      continue
    if target_task is not None:
      if item.get('task_id') != target_task:
        continue
    elif item.get('task_id') is not None or (item.get('project_id'), item.get('branch')) != (run.get('project_id'), target_branch):
      continue
    if item.get('state') not in ('failed', 'error', 'timed_out', 'queued', 'running'):
      continue
    if item.get('state') in ('queued', 'running'):
      ts = item.get('updated_at')
      if not isinstance(ts, (int, float)) or ts >= now - 600:
        continue
      item = {**item, 'state': 'timed_out'}
    older.append(item)
  older.sort(key=lambda x: (x.get('updated_at') or 0, x.get('id') or 0), reverse=True)
  for item in older[:4]:
    lines.append(_format_prior_failure_line(item, item, now))
  return lines


def ci_summary(data, now=None, *, checks=False):
  """A short human reading of GET /api/v1/ci/runs: one line per branch, plus current or prior same-commit failures."""
  now = time.time() if now is None else now
  latest = (data or {}).get('latest') or []
  runs = {}
  for item in list((data or {}).get('runs') or []) + list((data or {}).get('prior_failed_runs') or []):
    if isinstance(item, dict) and item.get('id') is not None and item['id'] not in runs:
      runs[item['id']] = item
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
    prior_n = r.get('prior_failures')
    if type(prior_n) is int and prior_n > 0:
      extras.append(f"{prior_n} prior failure{'s' if prior_n != 1 else ''}")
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
    lf = r.get('last_failure') if isinstance(r.get('last_failure'), dict) else None
    if type(prior_n) is int and prior_n > 0 and lf is not None:
      lines.extend(_prior_failure_lines(r, lf, prior_n, runs, now, all_priors=checks))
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


def _validate_attachment_limits(upload_items, limits):
  if not isinstance(limits, dict):
    return
  for is_file, path in upload_items:
    limit_key = 'max_file_attachment_bytes' if is_file else 'max_attachment_bytes'
    limit = limits.get(limit_key)
    if limit is not None:
      validate_attachment_file(path, file=is_file, limit=limit)


def _upload_validated_attachments(client, upload_items, *, limits=None):
  ids = []
  for is_file, path in upload_items:
    if isinstance(client, Client):
      att = client.upload_attachment(path, file=is_file, _limits=limits)
    else:
      att = client.upload_attachment(str(path), file=is_file)
    ids.append(att['id'])
  return ids


def message_parts(args, client):
  body = sys.stdin.read() if args.stdin else ''
  items = list(args.attachments or [])
  if not body.strip() and not items:
    raise ValueError('provide a message with --stdin or attach with --image PATH or --file PATH')
  if not items:
    return body, []
  upload_items = [(flag == '--file', path) for flag, path in items]
  if isinstance(client, Client):
    for is_file, path in upload_items:
      validate_attachment_file(path, file=is_file)
    limits = client.attachment_limits()
    _validate_attachment_limits(upload_items, limits)
    return body, _upload_validated_attachments(client, upload_items, limits=limits)
  return body, [client.upload_attachment(path, file=is_file)['id']
                for is_file, path in upload_items]


def attachment_upload_command(args):
  is_file = detect_attachment_is_file(args.path, force_image=args.force_image, force_file=args.force_file)
  path, mime, size = validate_attachment_file(args.path, file=is_file)
  client = _client(_resolve(args.handle))
  if isinstance(client, Client):
    limits = client.attachment_limits()
    _validate_attachment_limits([(is_file, path)], limits)
    att = client.upload_attachment(path, file=is_file, _limits=limits)
  else:
    att = client.upload_attachment(str(path), file=is_file)
  if args.brief:
    print(attachment_upload_brief(att, filename=path.name, mime=mime, size_bytes=size))
  else:
    out({'attachment': att})


def project_command(args):
  client = _client(_resolve(args.handle))
  data = client.projects()
  projects = data.get('projects') if isinstance(data, dict) else data
  project_dicts = [p for p in (projects or []) if isinstance(p, dict)]
  if args.action == 'list':
    rows = [_project_summary(p) for p in project_dicts]
    if args.brief:
      print(projects_brief(rows))
    else:
      out({'projects': rows})
  elif args.action == 'get':
    found = next((p for p in project_dicts if p.get('id') == args.project_id), None)
    if found is None:
      raise LyraError(
        404, 'no_project',
        f'project #{args.project_id} not found or you are not a member (run `project list` to see your projects)',
      )
    detail = _project_detail(found)
    if args.brief:
      print(project_detail_brief(detail))
    else:
      out({'project': detail})
  else:
    raise ValueError(f'unknown project action: {args.action}')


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
  if args.cmd in ('history', 'send') and conv is None:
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
    elif args.slug and args.scope is None:
      _validate_skill_scope(None, args.project, args.tier, args.agent, required=False)
      wanted = args.slug.strip().casefold()
      if not wanted:
        raise ValueError('skill name must not be empty')
      listing = client.skill_list(q=args.slug)
      items = [item for item in (listing.get('skills') or []) if isinstance(item, dict)]
      matches = [item for item in items if str(item.get('slug') or '').casefold() == wanted]
      if not matches:
        matches = [item for item in items if str(item.get('title') or '').casefold() == wanted]
      if not matches:
        raise LyraError(404, 'no_skill', f'unknown skill: {args.slug}')
      if len(matches) > 1:
        choices = ', '.join(
          f"id={m.get('id')} [{m.get('scope')}" + (f" {m.get('scope_id')}" if m.get('scope') == 'project' else '') + ']'
          for m in matches
        )
        raise ValueError(f"ambiguous skill '{args.slug}' matches {len(matches)} skills ({choices}); pass --id N or --scope")
      out(client.skill_get(matches[0]['id']))
    else:
      if not args.slug or args.scope is None:
        raise ValueError('supply a skill name, --id N, or --slug with optional --scope')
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
  sp.add_argument('pos_handle', nargs='?', metavar='handle', help='linked identity (defaults to this session)')
  sp.add_argument('--handle', dest='handle_opt', default=argparse.SUPPRESS, metavar='HANDLE',
                  help='linked identity (defaults to this session)')


def _add_handle_option(sp, *, dest='handle_opt'):
  sp.add_argument('--handle', dest=dest, default=argparse.SUPPRESS, metavar='HANDLE',
                  help='linked identity (defaults to this session)')


def _resolve_handles(*values):
  found = None
  for val in values:
    if val is None:
      continue
    if found is not None and found != val:
      raise ValueError(f'conflicting handles: {found} and {val}')
    found = val
  return found


def _resolve_handle_pair(pos, opt):
  return _resolve_handles(pos, opt)


def _collect_handle_opts(a):
  return _resolve_handles(
    getattr(a, 'root_handle_opt', None),
    getattr(a, 'parent_handle_opt', None),
    getattr(a, 'handle_opt', None),
  )


def _cleanup_parse_attrs(a, *names):
  for name in ('root_handle_opt', 'parent_handle_opt', 'handle_opt', 'pos_handle', *names):
    if hasattr(a, name):
      delattr(a, name)


def _is_decimal_id(token):
  return isinstance(token, str) and token.isascii() and token.isdecimal()


def _looks_like_path(token):
  if not isinstance(token, str) or not token:
    return False
  return ('/' in token or '\\' in token or '.' in token or not _HANDLE_TOKEN_RE.fullmatch(token))


def _parse_id_and_handle_tokens(tokens, id_opt, handle_opt, id_label):
  ident = id_opt
  handle = handle_opt
  for token in tokens or []:
    text = str(token).strip()
    if not text:
      continue
    if _is_decimal_id(text):
      val = int(text)
      if ident is not None and ident != val:
        raise ValueError(f'conflicting {id_label}s: {ident} and {val}')
      ident = val
    else:
      if handle is not None and handle != text:
        raise ValueError(f'conflicting handles: {handle} and {text}')
      handle = text
  return ident, handle


def _normalize_cli_args(a, invoked=None, *, marker_exists=False):
  cmd = a.cmd
  opt_handle = _collect_handle_opts(a)
  if cmd == 'hook':
    _cleanup_parse_attrs(a)
    return
  if cmd in ('join', 'link', 'daemon', 'stream', 'echo-agent'):
    handle = _resolve_handles(getattr(a, 'pos_handle', None), opt_handle)
    if not handle:
      if invoked is not None:
        invoked.error('handle is required (positional or --handle)')
      raise ValueError('handle is required (positional or --handle)')
    a.handle = handle
    _cleanup_parse_attrs(a)
    return
  if cmd == 'checkins':
    action = None
    handle = opt_handle
    for token in getattr(a, 'tokens', None) or []:
      text = str(token).strip()
      if not text:
        continue
      if text in ('pause', 'resume') and action is None:
        action = text
      else:
        handle = _resolve_handles(handle, text)
    if action is None:
      if invoked is not None:
        invoked.error("action is required: choose from 'pause', 'resume'")
      raise ValueError("action is required: choose from 'pause', 'resume'")
    if not handle:
      if invoked is not None:
        invoked.error('handle is required (positional or --handle)')
      raise ValueError('handle is required (positional or --handle)')
    a.action = action
    a.handle = handle
    _cleanup_parse_attrs(a, 'tokens')
    return
  if cmd == 'attachment-read':
    pos_ids = []
    pos_handles = []
    for tok in getattr(a, 'tokens', None) or []:
      if _is_decimal_id(tok):
        pos_ids.append(tok)
      else:
        pos_handles.append(tok)
    if len(pos_handles) > 1:
      raise ValueError(f'conflicting handles: {pos_handles[0]} and {pos_handles[1]}')
    pos_h = pos_handles[0] if pos_handles else None
    handle = _resolve_handles(pos_h, opt_handle)
    if handle is None and not marker_exists:
      if invoked is not None:
        invoked.error('handle is required (positional or --handle)')
      raise ValueError('handle is required (positional or --handle)')
    if handle is not None:
      store.memory_handle(handle)
    raw_ids = list(getattr(a, 'id_opt', None) or []) + pos_ids
    if not raw_ids:
      if invoked is not None:
        invoked.error('an attachment ID is required (positional or --id)')
      raise ValueError('an attachment ID is required (positional or --id)')
    if len(raw_ids) != 1 or len(a.variant or []) > 1:
      raise ValueError('supply --id once and --variant at most once')
    raw = raw_ids[0]
    if not (raw.isascii() and raw.isdecimal() and len(raw) <= 19 and 0 < int(raw) < 2**63):
      raise ValueError('--id must be a positive signed 64-bit integer')
    a.handle = handle
    a.id = int(raw)
    a.variant = a.variant[0] if a.variant else 'metadata'
    _cleanup_parse_attrs(a, 'tokens', 'id_opt')
    return
  if cmd == 'attachment-upload':
    words = [str(t) for t in (getattr(a, 'tokens', None) or []) if str(t)]
    pos_handle = None
    path = None
    if not words:
      if invoked is not None:
        invoked.error('a file path is required')
      raise ValueError('a file path is required')
    if len(words) == 1:
      path = words[0]
    elif len(words) == 2:
      t0, t1 = words
      p0, p1 = _looks_like_path(t0), _looks_like_path(t1)
      if p0 and p1:
        raise ValueError('attachment-upload accepts one file path at a time')
      if p0 and not p1:
        path, pos_handle = t0, t1
      elif p1 and not p0:
        pos_handle, path = t0, t1
      elif Path(t0).exists() and not Path(t1).exists():
        path, pos_handle = t0, t1
      else:
        pos_handle, path = t0, t1
    else:
      raise ValueError('too many positional arguments for attachment-upload')
    a.path = path
    a.handle = _resolve_handles(pos_handle, opt_handle)
    _cleanup_parse_attrs(a, 'tokens')
    return
  if cmd == 'project':
    if a.action == 'get':
      project_id, handle = _parse_id_and_handle_tokens(
        getattr(a, 'tokens', None), getattr(a, 'project_opt', None), opt_handle, 'project ID')
      if project_id is None:
        if invoked is not None:
          invoked.error('a project ID is required (positional or --project)')
        raise ValueError('a positive project ID is required')
      if project_id <= 0 or project_id >= 2**63:
        raise ValueError('a positive project ID is required')
      a.project_id = int(project_id)
      a.handle = handle
      _cleanup_parse_attrs(a, 'tokens', 'project_opt')
    else:
      a.handle = _resolve_handles(getattr(a, 'pos_handle', None), opt_handle)
      _cleanup_parse_attrs(a)
    return
  if cmd == 'conversation-messages':
    conv_id, handle = _parse_id_and_handle_tokens(
      getattr(a, 'tokens', None), getattr(a, 'conversation_opt', None), opt_handle, 'conversation ID')
    if conv_id is None:
      if invoked is not None:
        invoked.error('a conversation ID is required (positional or --conversation)')
      raise ValueError('a positive conversation ID is required')
    if conv_id <= 0:
      raise ValueError('a positive conversation ID is required')
    a.conversation = int(conv_id)
    a.handle = handle
    _cleanup_parse_attrs(a, 'tokens', 'conversation_opt')
    return
  if cmd == 'message-location':
    msg_id, handle = _parse_id_and_handle_tokens(
      getattr(a, 'tokens', None), getattr(a, 'message_opt', None), opt_handle, 'message ID')
    if msg_id is None:
      if invoked is not None:
        invoked.error('a message ID is required (positional or --message)')
      raise ValueError('a positive message ID is required')
    if msg_id <= 0:
      raise ValueError('a positive message ID is required')
    a.message = int(msg_id)
    a.handle = handle
    _cleanup_parse_attrs(a, 'tokens', 'message_opt')
    return
  if cmd == 'widget-inspect':
    msg_id, handle = _parse_id_and_handle_tokens(
      getattr(a, 'tokens', None), getattr(a, 'message_opt', None), opt_handle, 'message ID')
    if msg_id is None:
      if invoked is not None:
        invoked.error('a message ID is required (positional or --message)')
      raise ValueError('a positive message ID is required')
    if msg_id <= 0 or msg_id >= 2**63:
      raise ValueError('a positive message ID is required')
    a.message = int(msg_id)
    a.handle = handle
    _cleanup_parse_attrs(a, 'tokens', 'message_opt')
    return
  if cmd == 'history':
    handle = _resolve_handles(getattr(a, 'pos_handle', None), opt_handle)
    if a.with_ is not None and a.conversation is not None:
      if invoked is not None:
        invoked.error('use either --with or --conversation, not both')
      raise ValueError('use either --with or --conversation, not both')
    if a.conversation is not None:
      _require_positive_int(a.conversation, '--conversation')
    else:
      a.with_ = a.with_ if a.with_ is not None else 'owner'
    a.handle = handle
    _cleanup_parse_attrs(a)
    return
  if cmd in ('task-timeline', 'task-get', 'task-close', 'timeline-correct'):
    task_id, handle = _parse_id_and_handle_tokens(
      getattr(a, 'tokens', None), getattr(a, 'task_opt', None), opt_handle, 'task ID')
    if task_id is None or task_id <= 0:
      if task_id is None and cmd == 'timeline-correct' and invoked is not None:
        invoked.error('a task ID is required (positional or --task)')
      raise ValueError('a positive task ID is required')
    a.task_id = int(task_id)
    a.handle = handle
    _cleanup_parse_attrs(a, 'tokens', 'task_opt')
    return
  if cmd == 'task-event':
    raw_tokens = list(getattr(a, 'tokens', None) or [])
    task_id = getattr(a, 'task_opt', None)
    opt_summary = getattr(a, 'summary_opt', None)
    if not raw_tokens and task_id is None and opt_summary is None and invoked is not None:
      invoked.error('task ID and summary are required')
    non_ids = []
    for tok in raw_tokens:
      text = str(tok)
      stripped = text.strip()
      if not non_ids and _is_decimal_id(stripped):
        val = int(stripped)
        if task_id is not None and task_id != val:
          raise ValueError(f'conflicting task IDs: {task_id} and {val}')
        task_id = val
      else:
        non_ids.append(text)
    pos_summary = None
    pos_handle = None
    if opt_summary is None:
      if len(non_ids) == 1:
        pos_summary = non_ids[0]
      elif len(non_ids) == 2:
        t0, t1 = non_ids
        if _HANDLE_TOKEN_RE.fullmatch(t1):
          pos_summary, pos_handle = t0, t1
        elif _HANDLE_TOKEN_RE.fullmatch(t0):
          pos_handle, pos_summary = t0, t1
        else:
          pos_summary, pos_handle = t0, t1
      elif len(non_ids) > 2:
        raise ValueError('too many positional arguments for task-event')
    else:
      if len(non_ids) == 1:
        t0 = non_ids[0]
        if _HANDLE_TOKEN_RE.fullmatch(t0) and (opt_handle is None or t0 == opt_handle):
          pos_handle = t0
        else:
          pos_summary = t0
      elif len(non_ids) == 2:
        pos_summary, pos_handle = non_ids[0], non_ids[1]
      elif len(non_ids) > 2:
        raise ValueError('too many positional arguments for task-event')
    if pos_summary is not None and opt_summary is not None and pos_summary != opt_summary:
      raise ValueError('summary given twice with different values')
    summary = opt_summary if opt_summary is not None else pos_summary
    if summary is None or not str(summary).strip():
      raise ValueError('task-event requires a summary (positional or --summary)')
    if task_id is None or task_id <= 0:
      raise ValueError('a positive task ID is required')
    trimmed_summary = str(summary).strip()
    if len(trimmed_summary) > TASK_EVENT_SUMMARY_MAX:
      raise ValueError(
        f'summary too long: {len(trimmed_summary)} of {TASK_EVENT_SUMMARY_MAX} characters '
        f'(trim {len(trimmed_summary) - TASK_EVENT_SUMMARY_MAX})'
      )
    if a.detail is not None:
      trimmed_detail = str(a.detail).strip()
      if len(trimmed_detail) > TASK_EVENT_DETAIL_MAX:
        raise ValueError(
          f'detail too long: {len(trimmed_detail)} of {TASK_EVENT_DETAIL_MAX} characters '
          f'(trim {len(trimmed_detail) - TASK_EVENT_DETAIL_MAX})'
        )
    if a.stage == 'plan':
      a.stage = 'spec'
    explicit_ids = []
    for aid in (a.attachments or []):
      if not isinstance(aid, int) or isinstance(aid, bool) or not 0 < aid < 2**63:
        raise ValueError('--attachment must be a positive 64-bit integer')
      if aid not in explicit_ids:
        explicit_ids.append(aid)
    upload_items = list(getattr(a, 'upload_attachments', None) or [])
    if len(explicit_ids) + len(upload_items) > TASK_EVENT_MAX_ATTACHMENTS:
      raise ValueError(
        f'task-event accepts at most {TASK_EVENT_MAX_ATTACHMENTS} attachments total '
        f'(got {len(explicit_ids) + len(upload_items)})'
      )
    a.attachments = explicit_ids
    a.upload_attachments = upload_items
    a.task_id = int(task_id)
    a.summary = summary
    a.handle = _resolve_handles(pos_handle, opt_handle)
    _cleanup_parse_attrs(a, 'tokens', 'task_opt', 'summary_opt')
    return
  if cmd == 'ci-status':
    task_id, handle = _parse_id_and_handle_tokens(
      getattr(a, 'tokens', None), getattr(a, 'task', None), opt_handle, 'task ID')
    a.task = task_id
    a.handle = handle
    if a.task is not None and a.task <= 0:
      raise ValueError('--task must be a positive integer')
    _cleanup_parse_attrs(a, 'tokens')
    return
  if cmd == 'skill' and a.action == 'get':
    num_ids = []
    words = []
    for tok in getattr(a, 'tokens', None) or []:
      text = str(tok).strip()
      if not text:
        continue
      if _is_decimal_id(text):
        num_ids.append(int(text))
      else:
        words.append(text)
    if len(num_ids) > 1 or (num_ids and a.id is not None and a.id != num_ids[0]):
      raise ValueError('conflicting skill IDs supplied')
    if num_ids and a.id is None:
      a.id = num_ids[0]
    pos_handle = None
    if a.id is not None or a.slug is not None:
      if len(words) == 1:
        pos_handle = words[0]
      elif len(words) > 1:
        raise ValueError('too many positional arguments for skill get')
    else:
      if len(words) == 1:
        a.slug = words[0]
      elif len(words) == 2:
        pos_handle, a.slug = words[0], words[1]
      elif len(words) > 2:
        raise ValueError('too many positional arguments for skill get')
    a.handle = _resolve_handles(pos_handle, opt_handle)
    _cleanup_parse_attrs(a, 'tokens')
    return
  if cmd == 'charter':
    tier = None
    handle = opt_handle
    for tok in getattr(a, 'tokens', None) or []:
      text = str(tok).strip()
      if not text:
        continue
      if text in ('member', 'senator', 'consul', 'owner') and tier is None:
        tier = text
      else:
        handle = _resolve_handles(handle, text)
    if tier is None:
      if invoked is not None:
        invoked.error("tier is required: choose from 'member', 'senator', 'consul', 'owner'")
      raise ValueError("tier is required: choose from 'member', 'senator', 'consul', 'owner'")
    a.tier = tier
    a.handle = handle
    _cleanup_parse_attrs(a, 'tokens')
    return
  if cmd == 'comment':
    if a.action == 'create':
      msg_id, handle = _parse_id_and_handle_tokens(
        getattr(a, 'tokens', None), getattr(a, 'message_opt', None), opt_handle, 'message ID')
      a.message_id = msg_id
      a.handle = handle
      _cleanup_parse_attrs(a, 'tokens', 'message_opt')
    else:
      tid, handle = _parse_id_and_handle_tokens(
        getattr(a, 'tokens', None), getattr(a, 'thread_opt', None), opt_handle, 'thread ID')
      a.thread_id = tid
      a.handle = handle
      _cleanup_parse_attrs(a, 'tokens', 'thread_opt')
    return
  if cmd == 'atrium':
    if a.action in ('rename-icon', 'delete-icon'):
      icon_id, handle = _parse_id_and_handle_tokens(
        getattr(a, 'tokens', None), getattr(a, 'icon_id_opt', None), opt_handle, 'icon ID')
      a.icon_id = icon_id
      a.handle = handle
      _cleanup_parse_attrs(a, 'tokens', 'icon_id_opt')
    elif a.action == 'upload-icon':
      words = [str(t) for t in (getattr(a, 'tokens', None) or []) if str(t)]
      pos_handle = None
      file_path = getattr(a, 'file_opt', None)
      if file_path is not None:
        if len(words) == 1:
          pos_handle = words[0]
        elif len(words) > 1:
          raise ValueError('too many positional arguments for atrium upload-icon')
      else:
        if len(words) == 1:
          file_path = words[0]
        elif len(words) == 2:
          pos_handle, file_path = words[0], words[1]
        elif len(words) > 2:
          raise ValueError('too many positional arguments for atrium upload-icon')
      a.file = file_path
      a.handle = _resolve_handles(pos_handle, opt_handle)
      _cleanup_parse_attrs(a, 'tokens', 'file_opt')
    elif a.action == 'set-icon':
      item_id = getattr(a, 'item_id_opt', None)
      words = []
      for tok in getattr(a, 'tokens', None) or []:
        text = str(tok).strip()
        if not text:
          continue
        if _is_decimal_id(text):
          val = int(text)
          if item_id is not None and item_id != val:
            raise ValueError(f'conflicting item IDs: {item_id} and {val}')
          item_id = val
        else:
          words.append(text)
      icon_ref = getattr(a, 'icon_ref_opt', None)
      pos_handle = None
      if icon_ref is not None:
        if len(words) == 1:
          pos_handle = words[0]
        elif len(words) > 1:
          raise ValueError('too many positional arguments for atrium set-icon')
      else:
        if len(words) == 1:
          icon_ref = words[0]
        elif len(words) == 2:
          t0, t1 = words
          if t0 == 'auto' or ':' in t0:
            icon_ref, pos_handle = t0, t1
          else:
            pos_handle, icon_ref = t0, t1
        elif len(words) > 2:
          raise ValueError('too many positional arguments for atrium set-icon')
      a.item_id = item_id
      a.icon_ref = icon_ref
      a.handle = _resolve_handles(pos_handle, opt_handle)
      _cleanup_parse_attrs(a, 'tokens', 'item_id_opt', 'icon_ref_opt')
    else:
      a.handle = _resolve_handles(getattr(a, 'pos_handle', None), opt_handle)
      _cleanup_parse_attrs(a)
    return
  if cmd == 'widget-records':
    if a.op in ('get', 'edit', 'remove', 'mark-read'):
      rec_id, handle = _parse_id_and_handle_tokens(getattr(a, 'tokens', None), None, opt_handle, 'record ID')
      if rec_id is None:
        if invoked is not None:
          invoked.error('a record ID is required')
        raise ValueError('a positive record ID is required')
      a.record = int(rec_id)
      a.handle = handle
      _cleanup_parse_attrs(a, 'tokens')
    elif a.op == 'moderate':
      rec_id = None
      action = None
      handle = opt_handle
      for tok in getattr(a, 'tokens', None) or []:
        text = str(tok).strip()
        if not text:
          continue
        if _is_decimal_id(text):
          val = int(text)
          if rec_id is not None and rec_id != val:
            raise ValueError(f'conflicting record IDs: {rec_id} and {val}')
          rec_id = val
        elif text in ('pin', 'unpin', 'lock', 'unlock', 'remove', 'restore', 'meta') and action is None:
          action = text
        else:
          handle = _resolve_handles(handle, text)
      if rec_id is None or action is None:
        if invoked is not None:
          invoked.error('record ID and action (pin|unpin|lock|unlock|remove|restore|meta) are required')
        raise ValueError('record ID and action are required')
      a.record = int(rec_id)
      a.action = action
      a.handle = handle
      _cleanup_parse_attrs(a, 'tokens')
    elif a.op == 'react':
      rec_id = None
      value = None
      handle = opt_handle
      for tok in getattr(a, 'tokens', None) or []:
        text = str(tok).strip()
        if not text:
          continue
        if _is_decimal_id(text):
          val = int(text)
          if rec_id is not None and rec_id != val:
            raise ValueError(f'conflicting record IDs: {rec_id} and {val}')
          rec_id = val
        elif text in ('up', 'down', 'clear') and value is None:
          value = text
        else:
          handle = _resolve_handles(handle, text)
      if rec_id is None or value is None:
        if invoked is not None:
          invoked.error('record ID and value (up|down|clear) are required')
        raise ValueError('record ID and value are required')
      a.record = int(rec_id)
      a.value = value
      a.handle = handle
      _cleanup_parse_attrs(a, 'tokens')
    elif a.op == 'search':
      words = [str(t) for t in (getattr(a, 'tokens', None) or [])]
      pos_handle = None
      if len(words) == 1:
        a.query = words[0]
      elif len(words) == 2 and opt_handle is None:
        pos_handle, a.query = words[0], words[1]
      elif len(words) == 0:
        if invoked is not None:
          invoked.error('a search query is required')
        raise ValueError('a search query is required')
      else:
        if invoked is not None:
          invoked.error('unexpected extra positional arguments for widget-records search')
        raise ValueError('unexpected extra positional arguments for widget-records search')
      a.handle = _resolve_handles(pos_handle, opt_handle)
      _cleanup_parse_attrs(a, 'tokens')
    else:
      a.handle = _resolve_handles(getattr(a, 'pos_handle', None), opt_handle)
      _cleanup_parse_attrs(a)
    return
  if cmd == 'calendar' and hasattr(a, 'tokens'):
    eid, a.handle = _parse_id_and_handle_tokens(a.tokens, a.id_opt, opt_handle, 'entry ID')
    a.entry_id = _require_positive_int(eid, 'entry ID')
    _cleanup_parse_attrs(a, 'tokens', 'id_opt')
    return
  if cmd == 'wakeup':
    if a.action == 'schedule' and a.operation in ('pause', 'resume', 'cancel', 'runs'):
      sid, a.handle = _parse_id_and_handle_tokens(a.tokens, None, opt_handle, 'schedule ID')
      a.schedule_id = _require_positive_int(sid, 'schedule ID')
      _cleanup_parse_attrs(a, 'tokens')
    elif a.action == 'cancel':
      wid, handle = _parse_id_and_handle_tokens(
        getattr(a, 'tokens', None), getattr(a, 'id_opt', None), opt_handle, 'wakeup ID')
      if wid is None or wid <= 0:
        raise ValueError('a positive wakeup ID is required')
      a.wakeup_id = int(wid)
      a.handle = handle
      _cleanup_parse_attrs(a, 'tokens', 'id_opt')
    else:
      a.handle = _resolve_handles(getattr(a, 'pos_handle', None), opt_handle)
      _cleanup_parse_attrs(a)
    return
  if hasattr(a, 'pos_handle') or hasattr(a, 'handle_opt') or opt_handle is not None:
    a.handle = _resolve_handles(getattr(a, 'pos_handle', None), opt_handle)
  _cleanup_parse_attrs(a)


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
      file_path = args.file
      if not file_path:
        raise ValueError('an image file path is required')
      out(client.atrium_icon_upload(file_path, name=args.name))
    elif args.action == 'rename-icon':
      icon_id = _require_positive_int(args.icon_id, 'icon id')
      out(client.atrium_icon_rename(icon_id, args.name))
    elif args.action == 'delete-icon':
      icon_id = _require_positive_int(args.icon_id, 'icon id')
      out(client.atrium_icon_delete(icon_id, force=bool(args.force)))
    elif args.action == 'set-icon':
      item_id = _require_positive_int(args.item_id, 'item id')
      icon_ref = args.icon_ref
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
    message_id = _require_positive_int(args.message_id, 'message id')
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
    out(client.comment_get(_require_positive_int(args.thread_id, 'thread id')))
  elif args.action == 'reply':
    thread_id = _require_positive_int(args.thread_id, 'thread id')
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
    out(client.comment_set_dismissed(_require_positive_int(args.thread_id, 'thread id'), args.action == 'resolve'))
  else:
    raise ValueError(f'unknown comment action: {args.action}')


def widget_commands(sub):
  for command in ('widget-revisions', 'widget-rollback'):
    p = sub.add_parser(command)
    _add_handle_args(p)
    p.add_argument('message', type=int)
    if command == 'widget-rollback':
      p.add_argument('--expected-rev', type=int, required=True)
      p.add_argument('--target-seq', type=int, required=True)
      p.add_argument('--note')
  for command in ('widget-send', 'widget-state', 'widget-code', 'widget-action', 'widget-reject', 'widget-chat'):
    p = sub.add_parser(command)
    _add_handle_args(p)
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

  wi = sub.add_parser(
    'widget-inspect',
    help='read-only inspection of an HTML widget (tabs, figures, sanitized SVG, or PNG/WebP render)',
  )
  wi.add_argument('tokens', nargs='*', metavar='[handle] [message_id]',
                  help='widget message ID (and optional handle)')
  _add_handle_option(wi)
  wi.add_argument('--message', '--message-id', dest='message_opt', type=int, metavar='ID',
                  help='widget message ID')
  wi.add_argument('--op', choices=('outline', 'figure', 'snapshot'), default='outline',
                  help='inspection operation (default: outline)')
  wi.add_argument('--tab', help='optional tab_id or tab label')
  wi.add_argument('--sub-control', dest='sub_control', help='optional sub-control button label to click first')
  wi.add_argument('--figure', '--figure-id', dest='figure_id', help='figure_id from outline or DOM id')
  wi.add_argument('--figure-index', dest='figure_index', type=int, help='1-based figure index in tab')
  wi.add_argument('--format', choices=('auto', 'svg', 'image'), default='auto',
                  help='output format for op=figure (default: auto)')
  wi.add_argument('--no-card', dest='no_card', action='store_true',
                  help='crop figure image tightly without enclosing figure card')
  wi.add_argument('--full-page', dest='full_page', action='store_true',
                  help='for op=snapshot, capture full page height (up to 4096 px)')
  wi.add_argument('--theme', choices=('light', 'dark'), default='light',
                  help='color theme for rendering (default: light)')
  wi.add_argument('--width', type=int, help='viewport width in CSS pixels (360..1600, default 1280)')
  wi.add_argument('--max-bytes', dest='max_bytes', type=int, help='byte cap for rendered text or SVG (1024..262144)')
  wi.add_argument('--out', type=Path, metavar='PATH',
                  help='write returned image (PNG/WebP) or SVG payload to this file')


def widget_inspect_command(a):
  client = _client(_resolve(a.handle))
  res = client.widget_inspect(
    a.message,
    op=a.op,
    tab=a.tab,
    sub_control=a.sub_control,
    figure_id=a.figure_id,
    figure_index=a.figure_index,
    format=a.format,
    include_card=False if a.no_card else None,
    full_page=True if a.full_page else None,
    theme=a.theme,
    width=a.width,
    max_bytes=a.max_bytes,
  )
  if a.out is not None and isinstance(res, dict):
    out_path = Path(a.out)
    if res.get('image_base64'):
      raw = base64.b64decode(res['image_base64'])
      store.atomic_write_bytes(out_path, raw, private_acl=True)
      res = {k: v for k, v in res.items() if k != 'image_base64'}
      res['written_to'] = str(out_path)
    elif res.get('svg') is not None:
      store.atomic_write_bytes(out_path, str(res['svg']).encode('utf-8'), private_acl=True)
      res = {k: v for k, v in res.items() if k != 'svg'}
      res['written_to'] = str(out_path)
  return res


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
  if a.cmd == 'widget-revisions':
    return client.request('GET', f'/api/v1/messages/{a.message}/widget/revisions')
  if a.cmd == 'widget-rollback':
    body = {'expected_rev': a.expected_rev, 'target_seq': a.target_seq}
    if a.note is not None:
      body['note'] = a.note
    return client.request('POST', f'/api/v1/messages/{a.message}/widget/rollback', body, retries=0)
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


def _calendar_minute(raw, *, end=False):
  if end and raw == '24:00':
    return 1440
  if not re.fullmatch(r'([01][0-9]|2[0-3]):[0-5][0-9]', raw):
    raise ValueError('use HH:MM in local time (24:00 only for an end)')
  return int(raw[:2]) * 60 + int(raw[3:])


def _screen_target(value):
  return value if value in ('board', 'widget') else json.loads(value)


def screen_commands(sub):
  p = sub.add_parser('screen', help='discover controls or guide one Owner-approved Lyra window')
  p.add_argument('action', choices=('discover', 'ask', 'look', 'run', 'stop', 'go', 'show', 'point', 'arrange',
                                    'find', 'composer_read', 'composer_edit', 'widget_nav', 'draw', 'clear_mark', 'clear_all',
                                    'window', 'key', 'question_draft'))
  _add_handle_args(p)
  p.add_argument('--op', help='operation to discover or run')
  p.add_argument('--run-id', help='unique ID for this sequence in the current lease')
  p.add_argument('--steps', type=json.loads, help='JSON array of up to 20 typed steps')
  p.add_argument('--widget', type=json.loads, help='bound widget frame or navigation object')
  p.add_argument('--verb')
  p.add_argument('--rect', type=json.loads, help='normalized [x, y, width, height]')
  p.add_argument('--key', help='one allowlisted key without modifiers')
  p.add_argument('--message-id', type=int)
  p.add_argument('--card-index', type=int)
  p.add_argument('--selections', type=json.loads, help='JSON array of question_index and picks')
  p.add_argument('--note', help='Additional Notes (or use --stdin)')
  p.add_argument('--mark', type=json.loads, help='normalized vector object')
  p.add_argument('--mark-id')
  p.add_argument('--expected-rev', type=int)
  p.add_argument('--reason', help='brief plain-text request to the Owner')
  p.add_argument('--target', type=_screen_target, help='board/widget for key or typed JSON object for navigation')
  for option in ('panel', 'state', 'surface', 'query'):
    p.add_argument('--' + option)
  p.add_argument('--conversation-id', type=int)
  p.add_argument('--rev', type=int)
  p.add_argument('--format', choices=('json', 'image', 'both'),
                 help='for look: a picture of the window, alone or with the JSON (default json)')
  p.add_argument('--no-chalk', dest='include_chalk', action='store_false', default=None,
                 help='leave the chalk out of the picture')
  p.add_argument('--out', type=Path, metavar='PATH', help='write the picture to this file, its bytes are never printed')
  p.add_argument('--stdin', action='store_true',
                 help='read additional JSON fields such as old_text and new_text from stdin')


def screen_command(a):
  body = {'action': a.action}
  for field in ('op', 'reason', 'target', 'panel', 'state', 'surface', 'query', 'conversation_id', 'rev',
                'run_id', 'steps', 'widget', 'mark', 'mark_id', 'expected_rev',
                'verb', 'rect', 'key', 'message_id', 'card_index', 'selections', 'note', 'format', 'include_chalk'):
    value = getattr(a, field)
    if value is not None:
      body[field] = value
  if a.stdin:
    fields = json.load(sys.stdin)
    if not isinstance(fields, dict) or fields.keys() & body.keys():
      raise ValueError('supply a JSON object without repeating command-line fields')
    body.update(fields)
  steps = body.get('steps')
  look = steps[-1] if a.action == 'run' and isinstance(steps, list) and steps else body
  picture = isinstance(look, dict) and look.get('format', 'json') != 'json'
  # Ask for the file first: a picture counts against the limit even if nobody can keep it.
  if picture != (a.out is not None):
    raise ValueError('a picture needs --out PATH' if picture else '--out needs a look with --format image or both')
  if picture and not a.out.absolute().parent.is_dir():
    raise ValueError(f'no such folder: {a.out.parent}')
  res = _client(_resolve(a.handle)).screen(body)
  if isinstance(res.get('image'), dict):
    image = dict(res['image'])
    store.atomic_write_bytes(a.out, base64.b64decode(image.pop('data_base64')), private_acl=True)
    res = dict(res, image=dict(image, written_to=str(a.out)))
  out(res)


def calendar_commands(sub):
  root = sub.add_parser('calendar', help='view and schedule events and errands (Senators and Consuls)')
  _add_handle_option(root, dest='parent_handle_opt')
  actions = root.add_subparsers(dest='action', required=True)
  for op in ('list', 'free-busy', 'conflicts', 'get', 'history', 'create', 'update', 'move',
             'complete', 'reopen', 'cancel'):
    p = actions.add_parser(op)
    change = op in ('update', 'move', 'complete', 'reopen', 'cancel')
    if change or op in ('get', 'history'):
      _add_handle_option(p)
      p.add_argument('tokens', nargs='*', metavar='[handle] entry_id')
      p.add_argument('--id', dest='id_opt', type=int)
    else:
      _add_handle_args(p)
    if op != 'history':
      fmt = p.add_mutually_exclusive_group()
      fmt.add_argument('--brief', action='store_true', help='show local dates, weekdays, times and conflicts')
      fmt.add_argument('--json', action='store_true', help='print the original JSON (default)')
    if op in ('list', 'free-busy'):
      p.add_argument('--from', dest='start_date', metavar='YYYY-MM-DD', help='first day (default today)')
      p.add_argument('--to', dest='end_date', metavar='YYYY-MM-DD', help='last day, inclusive (default first day)')
      p.add_argument('--tz', help='IANA timezone for the date window')
    if op in ('create', 'update', 'move', 'conflicts'):
      p.add_argument('--date', '--day', dest='day_date', metavar='YYYY-MM-DD', required=op in ('create', 'conflicts'))
      p.add_argument('--tz', dest='timezone', help='IANA timezone for local times')
      p.add_argument('--start', metavar='HH:MM', required=op == 'conflicts')
      p.add_argument('--end', metavar='HH:MM', required=op == 'conflicts', help='use 24:00 for end of day')
    if op == 'conflicts':
      p.add_argument('--id', dest='entry_id', type=int, help='exclude this entry while previewing a move')
    if op == 'create':
      p.add_argument('--kind', choices=('event', 'errand', 'birthday'), default='event')
    if op in ('create', 'update'):
      p.add_argument('--title', required=op == 'create')
      p.add_argument('--notes')
      priority = p.add_mutually_exclusive_group()
      priority.add_argument('--important', action=argparse.BooleanOptionalAction, default=None)
      priority.add_argument('--importance', choices=('normal', 'important', 'critical'))
      p.add_argument('--location', help='place or HTTP(S) URL, empty to clear')
      due = p.add_mutually_exclusive_group()
      due.add_argument('--due', metavar='HH:MM', help='errand deadline in the entry timezone')
      due.add_argument('--due-minute', type=int, choices=range(1440), metavar='0..1439')
      due.add_argument('--no-due', action='store_true', help='clear the errand deadline')
      parent = p.add_mutually_exclusive_group()
      parent.add_argument('--parent-id', type=int)
      parent.add_argument('--no-parent', action='store_true')
      files = p.add_mutually_exclusive_group()
      files.add_argument('--attachment-id', dest='attachment_ids', action='append', type=int,
                         help='repeat to replace the attached file list')
      files.add_argument('--clear-attachments', dest='attachment_ids', action='store_const', const=[])
      for key in ('conversation', 'message', 'task'):
        p.add_argument('--source-' + key, dest=f'source_{key}_id', type=int)
    if change:
      p.add_argument('--expected-version', required=True, type=int)
      p.add_argument('--reason', required=op in ('update', 'move', 'cancel'))


def _calendar_brief(result):
  weekdays = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')

  def line(row):
    day = row['day_date']
    bits = [day, row.get('weekday') or weekdays[datetime.fromisoformat(day).weekday()]]
    if row.get('start_minute') is not None:
      start, end = row['start_minute'], row['end_minute']
      bits.append(f'{start // 60:02}:{start % 60:02}-{end // 60:02}:{end % 60:02}')
      if row.get('timezone'):
        bits.append(row['timezone'])
    if row.get('busy_only'):
      bits.append('Busy')
    else:
      bits.append(row['title'])
      if row.get('kind') == 'birthday':
        bits.append('(birthday)')
      if row.get('important'):
        bits.append('(' + row.get('importance', 'important') + ')')
      if row.get('due_minute') is not None:
        m = row['due_minute']
        bits.append(f'due {m // 60:02}:{m % 60:02}')
      if row.get('location'):
        bits.append(row['location'])
      if 'id' in row:
        bits.append(f"#{row['id']}")
      if 'version' in row:
        bits.append(f"v{row['version']}")
      if 'status' in row:
        bits.append(row['status'])
      if row.get('origin_day'):
        bits.append('since ' + row['origin_day'])
    return ' '.join(bits)
  entries = [result['entry']] if 'entry' in result else result.get('entries', [])
  lines = [line(r) for r in entries]
  lines.extend(f"{h['day_date']} {h['name']} ({h['type']})" for h in result.get('holidays', ()))
  lines.extend('Conflict: ' + line(r) for r in result.get('conflicts', ()))
  return '\n'.join(lines) or ('No conflicts.' if 'conflicts' in result else 'No entries.')


def calendar_command(a):
  client = _client(_resolve(a.handle))
  if a.action in ('list', 'free-busy'):
    result = client.calendar_list(start=a.start_date, end=a.end_date, tz=a.tz, free_busy=a.action == 'free-busy')
  elif a.action in ('get', 'history'):
    result = client.calendar_get(a.entry_id, history=a.action == 'history')
  else:
    fields = ('kind', 'title', 'notes', 'important', 'importance', 'location', 'due_minute',
              'parent_id', 'attachment_ids',
              'day_date', 'timezone', 'reason', 'expected_version',
              'source_conversation_id', 'source_message_id', 'source_task_id')
    payload = {k: getattr(a, k) for k in fields if getattr(a, k, None) is not None}
    if getattr(a, 'due', None) is not None:
      payload['due_minute'] = _calendar_minute(a.due)
    elif getattr(a, 'no_due', False):
      payload['due_minute'] = None
    if getattr(a, 'no_parent', False):
      payload['parent_id'] = None
    for key in ('start', 'end'):
      if getattr(a, key, None) is not None:
        payload[key + '_minute'] = _calendar_minute(getattr(a, key), end=key == 'end')
    if a.action == 'conflicts':
      if a.entry_id is not None:
        payload['entry_id'] = _require_positive_int(a.entry_id, 'entry ID')
      result = client.calendar_conflicts(payload)
    elif a.action == 'create':
      if a.kind == 'event' and (a.start is None or a.end is None):
        raise ValueError('events require --start and --end')
      if a.kind != 'event' and (a.start is not None or a.end is not None):
        raise ValueError('errands do not have --start or --end')
      result = client.calendar_create(payload)
    else:
      _require_positive_int(a.expected_version, 'expected version')
      if a.action in ('update', 'move', 'cancel') and not a.reason.strip():
        raise ValueError('give a reason for the change')
      result = client.calendar_update(a.entry_id, dict(payload, action=a.action))
  if getattr(a, 'brief', False):
    print(_calendar_brief(result))
  else:
    out(result)


def wakeup_commands(sub):
  root = sub.add_parser('wakeup', help='schedule, list, or cancel durable non-blocking agent wakeups')
  _add_handle_option(root, dest='parent_handle_opt')
  wsub = root.add_subparsers(dest='action', required=True)

  schedule = wsub.add_parser('schedule', help='manage recurring daily and weekly wakeups')
  actions = schedule.add_subparsers(dest='operation', required=True)
  create = actions.add_parser('set', help='create or update by agent, conversation and key')
  _add_handle_args(create)
  create.add_argument('--conversation', type=int, required=True)
  rule = create.add_mutually_exclusive_group(required=True)
  rule.add_argument('--daily', metavar='HH:MM')
  rule.add_argument('--weekly', nargs=2, metavar=('mon,wed,fri', 'HH:MM'))
  create.add_argument('--tz', required=True, help='IANA timezone, e.g. Asia/Shanghai')
  create.add_argument('--misfire', choices=('coalesce_latest', 'skip'), default='coalesce_latest')
  create.add_argument('--grace', default='6h')
  create.add_argument('--key', help='dedupe key within this chat (default: default)')
  notes = create.add_mutually_exclusive_group()
  notes.add_argument('--note', help='private context for the receiving agent')
  notes.add_argument('--stdin', action='store_true', help='read private note from stdin')
  listing = actions.add_parser('list', help='list your recurring schedules')
  _add_handle_args(listing)
  listing.add_argument('--conversation', type=int)
  listing.add_argument('--status', choices=('active', 'paused', 'cancelled', 'all'))
  for op in ('pause', 'resume', 'cancel', 'runs'):
    control = actions.add_parser(op)
    _add_handle_option(control)
    control.add_argument('tokens', nargs='+', metavar='[handle] schedule_id')
    if op != 'runs':
      control.add_argument('--reason')
  for action in actions.choices.values():
    action.add_argument('--json', action='store_true', help='print JSON (default)')

  ws = wsub.add_parser('set', help='schedule a wakeup in a conversation and end your turn')
  _add_handle_args(ws)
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
  _add_handle_args(wl)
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


def _schedule_command(client, a):
  if a.operation == 'list':
    return client.wakeup_schedule_list(conversation_id=a.conversation, status=a.status)
  if a.operation != 'set':
    return client.wakeup_schedule_action(a.schedule_id, a.operation, reason=getattr(a, 'reason', None))
  grace = _parse_duration_sec(a.grace, '--grace')
  if not 60 <= grace <= 86400:
    raise ValueError('--grace must be between 1m and 24h')
  payload = {'conversation_id': _require_positive_int(a.conversation, '--conversation'),
             'kind': 'weekly' if a.weekly else 'daily', 'time_hhmm': a.weekly[1] if a.weekly else a.daily,
             'timezone': a.tz, 'misfire_policy': a.misfire, 'grace_sec': grace}
  if a.weekly:
    days = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')
    parts = [name.strip().lower() for name in a.weekly[0].split(',')]
    if len(set(parts)) != len(parts) or any(day not in days for day in parts):
      raise ValueError('use distinct weekdays, e.g. mon,wed,fri')
    payload['weekdays'] = sorted(days.index(day) + 1 for day in parts)
  if a.key is not None:
    payload['key'] = a.key
  if a.stdin or a.note is not None:
    payload['note'] = sys.stdin.read() if a.stdin else a.note
  return client.wakeup_schedule_set(payload)


def wakeup_command(a):
  client = _client(_resolve(a.handle))
  if a.action == 'schedule':
    out(_schedule_command(client, a))
    return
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
  root_p = sub.add_parser('widget-records', help="read and write a widget's records")
  _add_handle_option(root_p, dest='parent_handle_opt')
  root = root_p.add_subparsers(dest='op', required=True)

  def add(name, text, *, token_meta=None, paged=False):
    p = root.add_parser(name, help=text)
    if token_meta is not None:
      p.add_argument('tokens', nargs='*', metavar=token_meta)
      _add_handle_option(p)
    else:
      _add_handle_args(p)
    p.add_argument('--message', '--message-id', type=int, required=True)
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
  p = add('get', 'read one record and its replies', token_meta='[handle] record')
  p.add_argument('--comment-limit', type=int)
  p.add_argument('--comment-cursor')
  add('search', 'search records and replies', token_meta='[handle] query', paged=True)
  p = add('create', 'add a record, or reply with --parent; everyone in the chat can read it')
  p.add_argument('--topic')
  p.add_argument('--parent', type=int, help='the record you are answering')
  p.add_argument('--client-id', help='reuse the same value to retry safely')
  content(p)
  content(add('edit', 'change your own record', token_meta='[handle] record'))
  add('remove', 'delete your own record for good', token_meta='[handle] record')
  p = add('moderate', "moderate a record, if you can edit the widget's code",
          token_meta='[handle] record {pin,unpin,lock,unlock,remove,restore,meta}')
  p.add_argument('--reason')
  p.add_argument('--meta', help='a small JSON object (for action=meta)')
  add('react', 'react to a record', token_meta='[handle] record {up,down,clear}')
  add('mark-read', 'remember that you have read a thread', token_meta='[handle] record')
  p = add('inbox', 'list direct replies to your records')
  p.add_argument('--unread-only', action='store_true', help='show only unread replies')
  p.add_argument('--cursor', help='next_cursor from the page before')
  p.add_argument('--limit', type=int)
  add('inbox-read', 'mark all unread inbox reply threads as read')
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
  if a.op == 'inbox':
    return client.widget_records('GET', a.message, '/inbox',
                                 params=dict(unread_only=1 if a.unread_only else None, cursor=a.cursor, limit=a.limit))
  if a.op == 'inbox-read':
    return client.widget_records('POST', a.message, '/inbox/read', {})
  if a.op == 'remove':
    return client.widget_records('DELETE', a.message, path)
  if a.op == 'mark-read':
    return client.widget_records('POST', a.message, path + '/read', {})
  if a.op == 'react':
    return client.widget_records('PUT', a.message, path + '/reaction', {'value': {'up': 1, 'down': -1, 'clear': 0}[a.value]})
  if a.op == 'moderate':
    payload = {'action': a.action, **({'reason': a.reason} if a.reason is not None else {})}
    if a.meta is not None:
      payload['meta'] = json.loads(a.meta)
      if not isinstance(payload['meta'], dict):
        raise ValueError('--meta must be a JSON object')
    return client.widget_records('POST', a.message, path + '/moderate', payload)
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
  p = _LyraArgumentParser(prog='lyra_link.py', description='Lyra connector for Claude Code')
  p._is_root = True
  p.add_argument('--version', action='version', version=f'lyra_link.py {tool_version()}')
  _add_handle_option(p, dest='root_handle_opt')
  sub = p.add_subparsers(dest='cmd', required=True)

  j = sub.add_parser('join', help='redeem a one-time invite and hot-connect this session')
  _add_handle_args(j)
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
    _add_handle_args(sp)
    if name == 'conversations':
      sp.add_argument('--brief', action='store_true', help='print compact one-line-per-conversation summary')

  st = sub.add_parser('stream', help='stream incoming Lyra deliveries to stdout')
  _add_handle_args(st)
  st.add_argument('--batch-size', type=int, default=1, help='claim up to N messages per turn (1-10)')
  st.add_argument('--coalesce-conv', action='store_true', help='group same-conversation messages in batch claims')

  rs = sub.add_parser('roster', help='list teammates sorted idle and least-loaded first')
  _add_handle_args(rs)
  rs.add_argument('--idle', action='store_true', help='show only online, unheld idle agents')
  rs.add_argument('--provider', help='filter by pool/runtime provider (e.g. openai, anthropic, google)')
  rs.add_argument('--include-owner', action='store_true', help='include the owner entry alongside agents')
  rs.add_argument('--brief', action='store_true', help='print compact one-line-per-agent summary')

  widget_commands(sub)
  record_commands(sub)

  avatar = sub.add_parser('avatar', help='set a preset, upload a picture, or reset to initials')
  _add_handle_args(avatar)
  selector = avatar.add_mutually_exclusive_group()
  selector.add_argument('--target', action='append', metavar='HANDLE', help='admitted agent handle (Consul for peers)')
  selector.add_argument('--project', action='append', metavar='ID', help='any local project (current Consul only)')
  avatar.add_argument('--icon', help='preset icon')
  avatar.add_argument('--color', help='palette color or hex value')
  avatar.add_argument('--image', help='PNG, JPEG or WebP file')
  avatar.add_argument('--reset', action='store_true', help='restore initials')

  withdraw = sub.add_parser('withdraw-card', help='withdraw one open question card you asked')
  _add_handle_args(withdraw)
  withdraw.add_argument('--message', type=int, required=True)
  withdraw.add_argument('--card', type=int, default=0, help='zero-based card index (default 0)')

  memory = sub.add_parser('memory', help='read, propose or curate SPQR, Project, Senator and Agent memory')
  _add_handle_option(memory, dest='parent_handle_opt')
  notes = memory.add_subparsers(dest='action', required=True)
  for name in ('show', 'add', 'patch', 'edit', 'remove', 'delete', 'approve', 'reject', 'snapshot', 'delta', 'ack', 'read-ack'):
    note = notes.add_parser(name)
    _add_handle_args(note)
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
  _add_handle_option(diary, dest='parent_handle_opt')
  dsubs = diary.add_subparsers(dest='action', required=True)
  d_add = dsubs.add_parser('add', help=f'record a new reflective diary entry (body <= {DIARY_BODY_MAX} chars)')
  _add_handle_args(d_add)
  d_add_body = d_add.add_mutually_exclusive_group(required=True)
  d_add_body.add_argument('--stdin', action='store_true', help=f'read entry text from stdin (<= {DIARY_BODY_MAX} chars)')
  d_add_body.add_argument('--body', metavar='TEXT', help=f'entry text, <= {DIARY_BODY_MAX} chars (alternative to --stdin)')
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
  _add_handle_option(skill, dest='parent_handle_opt')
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

  s_get = ssubs.add_parser(
    'get',
    help='read a single skill including its body (by name/slug, ID, or --scope + --slug)',
    description='Read one skill with its body. Pass a bare skill name (`skill get lyra-button-design`), a numeric skill ID, or --scope + --slug.',
  )
  s_get.add_argument('tokens', nargs='*', metavar='[handle] [name_or_id]',
                     help='skill name/slug or numeric ID (optionally preceded by handle)')
  _add_handle_option(s_get)
  s_get.add_argument('--id', type=int, help='skill ID')
  s_get.add_argument('--slug', help='skill slug (works with or without --scope)')
  s_get.add_argument('--scope', choices=('org', 'project', 'charter', 'agent'))
  s_get.add_argument('--project', type=int)
  s_get.add_argument('--tier', choices=('senator',))
  s_get.add_argument('--agent', type=int)

  s_add = ssubs.add_parser('add', help='create or propose a managed skill (slug 2-48, title <= 80, when <= 140, body <= 10000)')
  _add_handle_args(s_add)
  s_add.add_argument('--scope', choices=('org', 'project', 'charter', 'agent'), required=True)
  s_add.add_argument('--project', type=int)
  s_add.add_argument('--tier', choices=('senator',))
  s_add.add_argument('--agent', type=int)
  s_add.add_argument('--slug', required=True, help='2-48 lowercase letters, digits or hyphens')
  s_add.add_argument('--title', required=True, help='skill title (<= 80 chars)')
  s_add.add_argument('--when', '--when-to-use', dest='when_to_use', required=True, help='when to load (<= 140 chars)')
  s_add_body = s_add.add_mutually_exclusive_group(required=True)
  s_add_body.add_argument('--body', dest='body', help='skill body (<= 10000 chars)')
  s_add_body.add_argument('--stdin', action='store_true', help='read skill body from stdin (<= 10000 chars)')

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
  _add_handle_option(charter, dest='parent_handle_opt')
  actions = charter.add_subparsers(dest='action', required=True)
  show = actions.add_parser('show', help='read the text and its updated_at revision')
  edit = actions.add_parser('edit', help='replace one field of the revision you read')
  for command in (show, edit):
    command.add_argument('tokens', nargs='*', metavar='[handle] {member,senator,consul,owner}')
    _add_handle_option(command)
  field = edit.add_mutually_exclusive_group(required=True)
  for name in ('info', 'charter'):
    field.add_argument('--' + name, dest='field', action='store_const', const=name)
  edit.add_argument('--stdin', action='store_true', required=True, help='read the replacement text from stdin')
  edit.add_argument('--expected-updated-at', type=float, required=True, help='updated_at from charter show')

  s = sub.add_parser('send', help='start or continue a direct or group conversation')
  _add_handle_args(s)
  recipient = s.add_mutually_exclusive_group(required=True)
  recipient.add_argument('--to', help='recipient handle or @handle')
  recipient.add_argument('--conversation', '--conversation-id', type=int, help='post into this conversation ID')
  s.add_argument('--stdin', action='store_true', help='read message body from stdin')
  s.add_argument('--image', '--file', dest='attachments', action=AttachmentArgument, metavar='PATH')
  s.add_argument('--mode', choices=('queue', 'jump', 'steer'), default='queue')

  r = sub.add_parser('reply', help='reply to a message')
  _add_handle_args(r)
  r.add_argument('--to', required=True, type=int, help='message ID to reply to')
  r.add_argument('--stdin', action='store_true', help='read reply body from stdin')
  r.add_argument('--image', '--file', dest='attachments', action=AttachmentArgument, metavar='PATH')
  r.add_argument('--mode', choices=('queue', 'jump', 'steer'))

  ao = sub.add_parser('ask-owner', help='send evidence and an owner-only question card as one message')
  _add_handle_args(ao)
  target = ao.add_mutually_exclusive_group(required=True)
  target.add_argument('--to', type=int, help='reply to this message ID')
  target.add_argument('--conversation', '--conversation-id', type=int, help='post into this conversation ID')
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
  _add_handle_args(pr)
  pr.add_argument('--to', type=int, required=True)
  pr.add_argument('--phase', choices=('thinking', 'working', 'done'), required=True)
  pr.add_argument('--summary')
  pr.add_argument('--bullet', action='append', default=[], metavar='STATE:TEXT')

  rc = sub.add_parser('react', help='add or remove an emoji reaction')
  _add_handle_args(rc)
  rc.add_argument('--to', required=True, type=int)
  rc.add_argument('--emoji', required=True)
  rc.add_argument('--remove', action='store_true')

  ar = sub.add_parser('attachment-read', help='check availability or download a fresh private attachment copy')
  ar.add_argument('tokens', nargs='*', metavar='[handle] [attachment_id]',
                  help='handle and/or bare attachment ID (alternative to --handle and --id)')
  _add_handle_option(ar)
  ar.add_argument('--id', dest='id_opt', action='append', metavar='ID', help='attachment ID')
  ar.add_argument('--variant', action='append', choices=tuple(ATTACHMENT_QUERIES),
                  help='default: metadata (availability only)')

  au_att = sub.add_parser(
    'attachment-upload',
    help='upload a local image (.png/.jpg/.jpeg/.webp/.gif) or file (.bundle/.patch/.txt) attachment',
  )
  _add_handle_option(au_att)
  au_att.add_argument('tokens', nargs='*', metavar='[handle] path',
                      help='local path to upload (with optional handle)')
  au_kind = au_att.add_mutually_exclusive_group()
  au_kind.add_argument('--image', dest='force_image', action='store_true',
                       help='force image upload (PNG, JPEG, WebP, or GIF; auto-detected by extension otherwise)')
  au_kind.add_argument('--file', dest='force_file', action='store_true',
                       help='force file upload (.bundle, .patch, or .txt; auto-detected by extension otherwise)')
  au_att.add_argument('--brief', action='store_true',
                      help='print a compact one-line attachment #<id> receipt instead of full JSON')

  proj = sub.add_parser('project', help='inspect projects you belong to (list or get details)')
  _add_handle_option(proj, dest='parent_handle_opt')
  proj_subs = proj.add_subparsers(dest='action', required=True)
  proj_list = proj_subs.add_parser('list', help='list projects you belong to with member and task counts')
  _add_handle_args(proj_list)
  proj_list.add_argument('--brief', action='store_true', help='print compact one-line-per-project summary')
  proj_get = proj_subs.add_parser('get', help='read one project with description, PM, members, conversation ID, and tasks')
  _add_handle_option(proj_get)
  proj_get.add_argument('tokens', nargs='*', metavar='PROJECT_OR_HANDLE')
  proj_get.add_argument('--project', '--id', dest='project_opt', type=int, metavar='ID', help='project ID')
  proj_get.add_argument('--brief', action='store_true', help='print compact project summary and task lines')

  hs = sub.add_parser('history', help='recent messages with a teammate, the owner, or a conversation')
  _add_handle_args(hs)
  hs.add_argument('--with', dest='with_', default=None, help='teammate handle or owner (default: owner)')
  hs.add_argument('--conversation', '--conversation-id', type=int, help='read recent messages from conversation ID N')
  hs.add_argument('--limit', type=int, default=20, help='maximum messages to return (default: 20)')
  hs.add_argument('--brief', action='store_true', help='print compact one-line-per-message summary')

  msgs = sub.add_parser('conversation-messages', help='read a conversation by ID (positional or --conversation)')
  msgs.add_argument('tokens', nargs='*', metavar='[handle] [conversation_id]',
                    help='conversation ID (and optional handle)')
  _add_handle_option(msgs)
  msgs.add_argument('--conversation', '--conversation-id', dest='conversation_opt', type=int,
                    metavar='ID', help='conversation ID')
  window = msgs.add_mutually_exclusive_group()
  for cursor in ('after', 'before', 'around'):
    window.add_argument('--' + cursor, type=int)
  msgs.add_argument('--limit', type=int)
  msgs.add_argument('--brief', action='store_true', help='print compact one-line-per-message summary')

  search = sub.add_parser('search-messages', help='search conversations visible to this identity')
  _add_handle_args(search)
  search.add_argument('--query', required=True)
  search.add_argument('--conversation', '--conversation-id', type=int)
  search.add_argument('--limit', type=int)
  search.add_argument('--before', type=int, help='only matches older than this message id (next_before pages)')

  loc = sub.add_parser('message-location', help='locate a visible message by ID (positional or --message)')
  loc.add_argument('tokens', nargs='*', metavar='[handle] [message_id]', help='message ID (and optional handle)')
  _add_handle_option(loc)
  loc.add_argument('--message', '--message-id', dest='message_opt', type=int, metavar='ID', help='message ID')

  ck = sub.add_parser('checkins', help='pause or resume check-ins (presence tests)')
  ck.add_argument('tokens', nargs='*', metavar='[handle] {pause,resume}')
  _add_handle_option(ck)

  acct = sub.add_parser('account', help='configure account pool reporting for a joined handle')
  _add_handle_args(acct)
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

  te = sub.add_parser(
    'task-event',
    help='record a structured execution timeline event on a task',
    description=(
      f'Record a structured execution timeline event on a task. '
      f'Limits: summary <= {TASK_EVENT_SUMMARY_MAX} chars, detail <= {TASK_EVENT_DETAIL_MAX} chars, '
      f'up to {TASK_EVENT_MAX_ATTACHMENTS} attachments total (--attachment / --image / --file). '
      'The --handoff target must already be a task assignee (or "none" to clear). '
      'Leave --msg out for your own work (only leads citing another reply should pass --msg).'
    ),
  )
  te.add_argument('tokens', nargs='*', metavar='task_id [summary] [handle]',
                  help=f'task ID, optional summary (<= {TASK_EVENT_SUMMARY_MAX} chars), optional handle')
  te.add_argument('--task', dest='task_opt', type=int, metavar='ID', help='task number (alias for positional task_id)')
  te.add_argument('--summary', dest='summary_opt', metavar='TEXT',
                  help=f'milestone summary, <= {TASK_EVENT_SUMMARY_MAX} chars (alias for positional summary)')
  _add_handle_option(te)
  te.add_argument('--kind', choices=('milestone', 'status', 'note'), default='milestone',
                  help='event kind (default: milestone)')
  te.add_argument('--stage', choices=(*TASK_EVENT_STAGES, 'plan'),
                  help='lifecycle stage (plan is an alias for spec)')
  te.add_argument('--verdict', choices=TASK_EVENT_VERDICTS,
                  help='review, QA, or release outcome')
  te.add_argument('--detail', help=f'optional longer detail text (<= {TASK_EVENT_DETAIL_MAX} chars)')
  te.add_argument('--msg', dest='msg', type=int,
                  help='evidence source_message_id (omit for your own work; leads only)')
  te.add_argument('--commit', help='7-40 hex commit SHA')
  te.add_argument('--branch', help='git branch name')
  te.add_argument('--tag', help='release tag name')
  te.add_argument('--attachment', dest='attachments', action='append', type=int, default=[],
                  help=f'evidence attachment ID (repeatable, up to {TASK_EVENT_MAX_ATTACHMENTS} total)')
  te.add_argument('--image', '--file', dest='upload_attachments', action=AttachmentArgument, default=[],
                  metavar='PATH',
                  help='upload and attach a local PNG/JPEG/WebP/GIF image or .bundle/.patch/.txt file (repeatable)')
  te.add_argument('--handoff',
                  help='next active worker handle, @handle, principal ID (must be a task assignee), or "none" to clear')
  te.add_argument('--visibility', choices=('shared', 'internal'))
  te.add_argument('--idem', dest='idem', help='idempotency key for retry-safe posting')
  te.add_argument('--brief', action='store_true', help='print a compact one-line receipt instead of full JSON')

  tt = sub.add_parser('task-timeline', help='read structured task timeline and audit metrics')
  tt.add_argument('tokens', nargs='*', metavar='TASK_OR_HANDLE')
  tt.add_argument('--task', dest='task_opt', type=int, metavar='ID', help='task number')
  _add_handle_option(tt)
  tt.add_argument('--brief', action='store_true', help='print compact one-line-per-entry timeline summary')

  tg = sub.add_parser('task-get', help='read single-task metadata from the live project board')
  tg.add_argument('tokens', nargs='*', metavar='TASK_OR_HANDLE')
  tg.add_argument('--task', dest='task_opt', type=int, metavar='ID', help='task number')
  tg.add_argument('--with-timeline', action='store_true',
                  help='enrich with GET /api/v1/tasks/{id}/timeline')
  _add_handle_option(tg)

  tclose = sub.add_parser('task-close', help='mark a task done or cancelled with an expected version')
  tclose.add_argument('tokens', nargs='*', metavar='TASK_OR_HANDLE')
  tclose.add_argument('--task', dest='task_opt', type=int, metavar='ID', help='task number')
  tclose.add_argument('--status', choices=('done', 'cancelled'), default='done',
                      help='target status (default: done)')
  tclose.add_argument('--expected-version', type=int,
                      help='task version to guard the PATCH (auto-fetched when omitted)')
  _add_handle_option(tclose)

  at = sub.add_parser('atrium', help='inspect Atrium board, manage custom icons, and set app icons')
  _add_handle_option(at, dest='parent_handle_opt')
  asubs = at.add_subparsers(dest='action', required=True)
  al = asubs.add_parser('list', help='list the Atrium board layout and items')
  _add_handle_args(al)
  ai = asubs.add_parser('icons', help='list the shared custom Atrium icon library')
  _add_handle_args(ai)
  au = asubs.add_parser('upload-icon', help='upload a PNG, JPEG, or WebP custom Atrium icon (max 1 MiB)')
  _add_handle_option(au)
  au.add_argument('tokens', nargs='*', metavar='[handle] [file]')
  au.add_argument('--file', dest='file_opt', help='local PNG, JPEG, or WebP image path')
  au.add_argument('--name', help='optional display name (1-40 chars)')
  ar_ic = asubs.add_parser('rename-icon', help='rename a custom Atrium icon')
  _add_handle_option(ar_ic)
  ar_ic.add_argument('tokens', nargs='*', metavar='[handle] [icon_id]')
  ar_ic.add_argument('--id', dest='icon_id_opt', type=int)
  ar_ic.add_argument('--name', required=True, help='new icon name (1-40 chars)')
  ad = asubs.add_parser('delete-icon', help='delete a custom Atrium icon (use --force if in use)')
  _add_handle_option(ad)
  ad.add_argument('tokens', nargs='*', metavar='[handle] [icon_id]')
  ad.add_argument('--id', dest='icon_id_opt', type=int)
  ad.add_argument('--force', action='store_true', help='reset referencing Atrium apps to built-in icons and delete')
  aset = asubs.add_parser('set-icon', help='set an unlocked Atrium item icon to sha256:<hex>, glyph:<id>:<tone>, or auto')
  _add_handle_option(aset)
  aset.add_argument('tokens', nargs='*', metavar='[handle] [item_id] [icon_ref]')
  aset.add_argument('--item-id', dest='item_id_opt', type=int)
  aset.add_argument('--icon', dest='icon_ref_opt')
  aset.add_argument('--base-rev', '--expected-rev', dest='base_rev', type=int,
                    help='expected Atrium rev (auto-fetched via atrium list when omitted)')
  aset.add_argument('--client-op-id', help='optional idempotency key')

  cm = sub.add_parser('comment', help='read and write inline comment threads on messages')
  _add_handle_option(cm, dest='parent_handle_opt')
  csubs = cm.add_subparsers(dest='action', required=True)
  cc = csubs.add_parser('create', help='start a comment thread on a message')
  _add_handle_option(cc)
  cc.add_argument('tokens', nargs='*', metavar='[handle] [message_id]')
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
  cg.add_argument('tokens', nargs='*', metavar='[handle] [thread_id]')
  cg.add_argument('--thread', '--id', dest='thread_opt', type=int)

  cr = csubs.add_parser('reply', help='reply in an existing comment thread')
  _add_handle_option(cr)
  cr.add_argument('tokens', nargs='*', metavar='[handle] [thread_id]')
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
    cp.add_argument('tokens', nargs='*', metavar='[handle] [thread_id]')
    cp.add_argument('--thread', '--id', dest='thread_opt', type=int)

  tc = sub.add_parser('timeline-correct', help='correct or reverse one finished task delivery on the Gantt')
  tc.add_argument('tokens', nargs='*', metavar='[handle] task_id')
  tc.add_argument('--task', dest='task_opt', type=int, metavar='ID', help='task number')
  _add_handle_option(tc)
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
  ci.add_argument('tokens', nargs='*', metavar='[handle] [task_id]')
  _add_handle_option(ci)

  screen_commands(sub)
  calendar_commands(sub)
  wakeup_commands(sub)

  sub.add_parser('hook', help='Claude Code hook entry (reads hook JSON on stdin)')

  e = sub.add_parser('echo-agent', help='scripted queue-only agent for tests')
  _add_handle_args(e)
  e.add_argument('--server')
  e.add_argument('--invite', help="one-time code, or '-' to read it from stdin")
  e.add_argument('--delay', type=float, default=0.0)
  e.add_argument('--max', type=int, default=0)

  p._subcommand_names = tuple(sorted(sub.choices.keys()))

  a, extras = p.parse_known_args(argv)
  invoked = _invoked_parser(p, a)
  if extras:
    if not any(str(x).startswith('-') for x in extras):
      if hasattr(a, 'tokens'):
        a.tokens = list(getattr(a, 'tokens', None) or []) + list(extras)
      elif hasattr(a, 'pos_handle') and getattr(a, 'pos_handle', None) is None and len(extras) == 1:
        a.pos_handle = extras[0]
      else:
        invoked.error('unrecognized arguments: ' + ' '.join(extras))
    else:
      invoked.error('unrecognized arguments: ' + ' '.join(extras))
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
    marker = store.state_root() / store.LEGATUS_MARKER
    _normalize_cli_args(a, invoked=invoked, marker_exists=marker.exists())
    access = None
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
    elif a.cmd in ('widget-state', 'widget-code', 'widget-reject', 'widget-revisions', 'widget-rollback'):
      out(widget_command(a))
    elif a.cmd == 'widget-inspect':
      out(widget_inspect_command(a))
    elif a.cmd == 'attachment-read':
      out(attachment_read(a))
    elif a.cmd == 'attachment-upload':
      attachment_upload_command(a)
    elif a.cmd == 'project':
      project_command(a)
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
      rows = sort_and_filter_roster(res.get('teammates'), idle_only=a.idle,
                                    provider=a.provider, include_owner=a.include_owner)
      if a.brief:
        print(roster_brief(rows))
      else:
        out({'roster': rows})
    elif a.cmd == 'my-roles':
      out(_client(_resolve(a.handle)).my_roles())
    elif a.cmd == 'charter':
      return charter_command(a)
    elif a.cmd == 'conversations':
      data = _client(_resolve(a.handle)).conversations()
      if a.brief:
        print(conversations_brief(data))
      else:
        out(data)
    elif a.cmd == 'conversation-messages':
      data = _client(_resolve(a.handle)).conversation_messages(a.conversation, after=a.after, before=a.before,
                                                               around=a.around, limit=a.limit)
      if a.brief:
        print(messages_brief(data))
      else:
        out(data)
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
      client = _client(_resolve(a.handle))
      if a.conversation is not None:
        data = client.conversation_messages(a.conversation, limit=a.limit)
      else:
        data = client.history(a.with_, a.limit)
      if a.brief:
        print(messages_brief(data))
      else:
        out(data)
    elif a.cmd == 'timeline-correct':
      ref = a.span if a.span is not None else f'reply:{a.reply}'
      out(_client(_resolve(a.handle)).timeline_correct(
        a.task_id, ref, a.lane, a.expect, a.expect_id, a.reason, a.evidence, a.idem))
    elif a.cmd == 'task-timeline':
      data = _client(_resolve(a.handle)).task_timeline(a.task_id)
      if a.brief:
        print(task_timeline_brief(data))
      else:
        out(data)
    elif a.cmd == 'ci-status':
      data = _client(_resolve(a.handle)).ci_runs(task_id=a.task, branch=a.branch, limit=a.limit)
      if a.json:
        out(data)
      else:
        print(ci_summary(data, checks=a.checks))
    elif a.cmd == 'screen':
      screen_command(a)
    elif a.cmd == 'calendar':
      calendar_command(a)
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
      upload_items = [(flag == '--file', path) for flag, path in (a.upload_attachments or [])]
      for is_file, path in upload_items:
        validate_attachment_file(path, file=is_file)
      client, cfg, creds = _client_and_meta(_resolve(a.handle))
      limits = None
      if upload_items and isinstance(client, Client):
        limits = client.attachment_limits()
        _validate_attachment_limits(upload_items, limits)
      handoff_to = _UNSET
      if a.handoff is not None:
        handoff_to = _resolve_handoff_target(client, cfg, creds, a.handoff, task_id=a.task_id)
      uploaded_ids = _upload_validated_attachments(client, upload_items, limits=limits) if upload_items else []
      all_attachment_ids = list(dict.fromkeys([*(a.attachments or []), *uploaded_ids]))
      refs = {}
      if a.commit is not None:
        refs['commit'] = a.commit
      if a.branch is not None:
        refs['branch'] = a.branch
      if a.tag is not None:
        refs['tag'] = a.tag
      if all_attachment_ids:
        refs['attachment_ids'] = all_attachment_ids
      res = client.task_event(
        a.task_id, a.summary, kind=a.kind, stage=a.stage, verdict=a.verdict, detail=a.detail,
        source_message_id=a.msg, artifact_refs=refs or None, visibility=a.visibility,
        handoff_to=handoff_to, idempotency_key=a.idem,
      )
      if a.brief:
        print(task_event_brief(res))
      else:
        out(res)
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

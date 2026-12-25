"""Structured task execution timeline validation, inference, and audit metrics."""

import copy
from datetime import datetime, timezone
import json
import re
import threading

from .db import loads
from .events import ApiError
from .gantt_corrections import apply_corrections
from .registry import can_read_all


TIMELINE_STAGES = (
  'request', 'spec', 'kickoff', 'build', 'review',
  'rework', 'qa', 'release', 'blocked', 'note',
)
TIMELINE_VERDICTS = (
  'approved', 'changes_requested', 'passed', 'failed',
  'shipped', 'rolled_back', 'blocked', 'unblocked', 'cancelled',
)
TIMELINE_VISIBILITIES = ('shared', 'internal')
ARTIFACT_REF_KEYS = frozenset({'commit', 'branch', 'tag', 'attachment_ids'})
ARTIFACT_REFS_MAX_BYTES = 1024
IDEMPOTENCY_KEY_MAX = 128

_COMMIT_RE = re.compile(r'^[0-9a-fA-F]{7,40}$')
_REF_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$')
_IDEM_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$')


def validate_stage(value, *, default=None):
  if value is None:
    return default
  if not isinstance(value, str) or value not in TIMELINE_STAGES:
    raise ApiError(422, 'bad_stage', 'unknown timeline stage')
  return value


def validate_verdict(value):
  if value is None:
    return None
  if not isinstance(value, str) or value not in TIMELINE_VERDICTS:
    raise ApiError(422, 'bad_verdict', 'unknown timeline verdict')
  return value


def validate_visibility(value):
  if value is None:
    return 'shared'
  if not isinstance(value, str) or value not in TIMELINE_VISIBILITIES:
    raise ApiError(422, 'bad_visibility', "visibility must be 'shared' or 'internal'")
  return value


def validate_idempotency_key(value):
  if value is None:
    return None
  if not isinstance(value, str):
    raise ApiError(422, 'bad_idempotency_key', 'idempotency_key must be a string')
  cleaned = value.strip()
  if not cleaned:
    return None
  if len(cleaned) > IDEMPOTENCY_KEY_MAX or not _IDEM_RE.fullmatch(cleaned):
    raise ApiError(422, 'bad_idempotency_key', 'invalid idempotency_key format')
  return cleaned


def validate_message_ref(c, app, caller, admin, value, field='source_message_id', *, allow_read_all=True, task_id=None):
  if value is None:
    return None
  if type(value) is not int or not 0 < value < 2**63:
    raise ApiError(422, 'bad_' + field, f'{field} must be a positive integer')
  row = c.execute(
    'SELECT m.id, m.conversation_id, cv.kind, cv.task_id FROM messages m '
    'JOIN conversations cv ON cv.id=m.conversation_id WHERE m.id=?',
    (value,),
  ).fetchone()
  if not row:
    raise ApiError(404, 'no_message', 'unknown message')
  if row['kind'] == 'agent_guest':
    raise ApiError(403, 'not_member', 'private messages are unavailable as task references')
  if row['kind'] == 'human_dm':
    if caller['kind'] == 'agent' or not app._can_chat(c, row['conversation_id'], caller):
      raise ApiError(403, 'not_member', 'message is outside your conversations')
  elif not ((allow_read_all and can_read_all(caller, admin)) or app._can_chat(c, row['conversation_id'], caller)):
    raise ApiError(403, 'not_member', 'message is outside your conversations')
  if task_id is not None and (row['kind'] != 'task' or row['task_id'] != task_id):
    raise ApiError(422, 'bad_' + field, f'{field} must reference a message in this task conversation')
  return row['id']


def _validate_attachment_ref(c, app, caller, admin, aid):
  row = c.execute(
    'WITH resolved AS ('
    '  SELECT a.id, a.uploader_id, '
    '    COALESCE(m.conversation_id, '
    '      (SELECT wm.conversation_id FROM widget_attachments wa '
    '       JOIN messages wm ON wm.id=wa.widget_message_id '
    '       WHERE wa.attachment_id=a.id ORDER BY wa.widget_message_id ASC LIMIT 1)'
    '    ) AS resolved_cid '
    '  FROM attachments a '
    '  LEFT JOIN message_attachments ma ON ma.attachment_id=a.id '
    '  LEFT JOIN messages m ON m.id=ma.message_id '
    '  WHERE a.id=?'
    ') '
    'SELECT resolved.id, resolved.uploader_id, resolved.resolved_cid AS conversation_id, '
    'cv.kind AS conversation_kind '
    'FROM resolved LEFT JOIN conversations cv ON cv.id=resolved.resolved_cid',
    (aid,),
  ).fetchone()
  if not row:
    raise ApiError(404, 'no_attachment', 'unknown attachment')
  cid = row['conversation_id']
  if cid is None:
    allowed = row['uploader_id'] == caller['id']
  elif row['conversation_kind'] == 'agent_guest':
    allowed = False
  elif row['conversation_kind'] == 'human_dm':
    allowed = caller['kind'] in ('owner', 'guest') and app._is_member(c, cid, caller['id'])
  else:
    allowed = can_read_all(caller, admin) or app._can_chat(c, cid, caller)
  if not allowed:
    raise ApiError(403, 'attachment_forbidden', 'attachment is private')


def _validate_ref_string(value, field):
  if not isinstance(value, str):
    raise ApiError(422, 'bad_artifact_refs', f'{field} must be a string')
  cleaned = value.strip()
  if not cleaned:
    return None
  if '..' in cleaned or '//' in cleaned or cleaned.endswith('/') or not _REF_NAME_RE.fullmatch(cleaned):
    raise ApiError(422, 'bad_artifact_refs', f'invalid artifact_refs.{field}')
  return cleaned


def validate_artifact_refs(c, app, caller, admin, value):
  if value is None:
    return None
  if not isinstance(value, dict):
    raise ApiError(422, 'bad_artifact_refs', 'artifact_refs must be an object')
  extra = set(value) - ARTIFACT_REF_KEYS
  if extra:
    raise ApiError(422, 'bad_artifact_refs', 'unsupported keys in artifact_refs')
  clean = {}
  if value.get('commit') is not None:
    commit = value['commit']
    if not isinstance(commit, str) or not _COMMIT_RE.fullmatch(commit.strip()):
      raise ApiError(422, 'bad_artifact_refs', 'artifact_refs.commit must be 7 to 40 hex characters')
    clean['commit'] = commit.strip().lower()
  for key in ('branch', 'tag'):
    if value.get(key) is not None:
      ref = _validate_ref_string(value[key], key)
      if ref is not None:
        clean[key] = ref
  if value.get('attachment_ids') is not None:
    aids = value['attachment_ids']
    if (not isinstance(aids, list) or len(aids) > 8
        or any(type(i) is not int or not 0 < i < 2**63 for i in aids)
        or len(set(aids)) != len(aids)):
      raise ApiError(422, 'bad_artifact_refs', 'artifact_refs.attachment_ids must list 1-8 unique attachment IDs')
    for aid in aids:
      _validate_attachment_ref(c, app, caller, admin, aid)
    if aids:
      clean['attachment_ids'] = list(aids)
  if not clean:
    return None
  raw = json.dumps(clean, ensure_ascii=False, separators=(',', ':'))
  if len(raw.encode('utf-8')) > ARTIFACT_REFS_MAX_BYTES:
    raise ApiError(422, 'bad_artifact_refs', 'artifact_refs exceeds 1024 bytes')
  return raw


def parse_artifact_refs(raw_json, attachment_views=None):
  if not raw_json:
    return None
  try:
    raw = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
  except ValueError:
    return None
  if not isinstance(raw, dict):
    return None
  aids = [i for i in (raw.get('attachment_ids') or []) if type(i) is int]
  out = {
    'commit': raw.get('commit'),
    'branch': raw.get('branch'),
    'tag': raw.get('tag'),
    'attachment_ids': aids,
  }
  if attachment_views is not None:
    out['attachments'] = [attachment_views[i] for i in aids if i in attachment_views]
  if not any((out['commit'], out['branch'], out['tag'], out['attachment_ids'])):
    return None
  return out


def infer_legacy_stage(kind, status, explicit_stage=None):
  if explicit_stage in TIMELINE_STAGES:
    return explicit_stage, False
  if kind == 'created':
    return 'kickoff', True
  if kind == 'blocked':
    return 'blocked', True
  if status == 'planning':
    return 'spec', True
  if status == 'in_progress':
    return 'build', True
  if status == 'in_review':
    return 'review', True
  if status == 'done':
    return 'release', True
  return 'note', True


def infer_save_stage_verdict(c, tid, old, status, reason_changed, explicit_stage=None, explicit_verdict=None):
  stage = None
  verdict = None
  if old is None:
    if status == 'planning':
      stage = 'spec'
    elif status == 'in_progress':
      stage = 'build'
    elif status == 'blocked':
      stage = 'blocked'
      verdict = 'blocked'
    elif status == 'in_review':
      stage = 'review'
    elif status == 'done':
      stage = 'release'
      verdict = 'shipped'
    else:
      stage = 'kickoff'
  else:
    if old['status'] != status:
      if status == 'planning':
        stage = 'spec'
      elif status == 'in_progress':
        rework = old['status'] == 'in_review'
        if not rework:
          prev = c.execute(
            'SELECT stage, verdict FROM task_history WHERE task_id=? '
            'AND (verdict IS NOT NULL OR stage IN (?, ?)) ORDER BY id DESC LIMIT 1',
            (tid, 'rework', 'release'),
          ).fetchone()
          if prev and prev['verdict'] in ('changes_requested', 'failed'):
            rework = True
        stage = 'rework' if rework else 'build'
      elif status == 'in_review':
        stage = 'review'
      elif status == 'blocked':
        stage = 'blocked'
        verdict = 'blocked'
      elif status == 'done':
        stage = 'release'
        has_shipped = c.execute(
          "SELECT 1 FROM task_history WHERE task_id=? AND verdict='shipped' LIMIT 1",
          (tid,),
        ).fetchone()
        if not has_shipped:
          verdict = 'shipped'
      elif status == 'cancelled':
        stage = 'note'
        verdict = 'cancelled'
      if old['status'] == 'blocked' and status != 'blocked' and verdict is None:
        verdict = 'unblocked'
    elif reason_changed:
      stage = 'blocked'
      verdict = 'blocked'
  if explicit_stage is not None:
    stage = explicit_stage
  if explicit_verdict is not None:
    verdict = explicit_verdict
  return stage, verdict


def default_timeline_summary(stage, verdict):
  if verdict:
    return verdict.replace('_', ' ').capitalize()
  if stage:
    return 'Stage: ' + stage
  return 'Timeline update'


def compute_timeline_metrics(task, origin, entries, now):
  """Compute elapsed deltas, phase durations, rework loops, and handoff edges for a task."""
  ordered = list(entries)
  origin_ts = origin['created_at'] if origin and origin.get('created_at') is not None else None
  task_created = float(task.get('created_at') or 0)

  prev_ts = None
  for idx, entry in enumerate(ordered):
    ts = float(entry.get('created_at') or 0)
    if idx == 0:
      if origin_ts is not None and origin_ts <= ts:
        entry['delta_sec'] = round(max(0.0, ts - origin_ts))
      elif task_created <= ts:
        entry['delta_sec'] = round(max(0.0, ts - task_created))
      else:
        entry['delta_sec'] = None
    else:
      entry['delta_sec'] = round(max(0.0, ts - prev_ts))
    prev_ts = ts

  terminal = task.get('status') in ('done', 'cancelled')
  last_entry_ts = float(ordered[-1]['created_at']) if ordered else None
  completed_at = float(task['completed_at']) if task.get('completed_at') is not None else None
  if terminal:
    if completed_at is not None or last_entry_ts is not None:
      end_ts = max(completed_at or 0.0, last_entry_ts or 0.0, task_created)
    else:
      end_ts = max(float(task.get('updated_at') or task_created), task_created)
  else:
    end_ts = max(float(now), last_entry_ts or task_created, task_created)

  kickoff_start = task_created
  if ordered and float(ordered[0]['created_at']) < kickoff_start:
    kickoff_start = float(ordered[0]['created_at'])
  start_ts = min(origin_ts, kickoff_start) if origin_ts is not None else kickoff_start

  phase_sec = {}
  phase_spans = {}

  def credit(stage_name, dur, *, count_span=False):
    phase_sec[stage_name] = phase_sec.get(stage_name, 0.0) + max(0.0, dur)
    if count_span:
      phase_spans[stage_name] = phase_spans.get(stage_name, 0) + 1
    elif stage_name not in phase_spans:
      phase_spans[stage_name] = 1

  if origin_ts is not None and kickoff_start > origin_ts:
    credit('request', kickoff_start - origin_ts, count_span=True)
  elif origin_ts is not None:
    credit('request', 0.0, count_span=True)

  active_stage = None
  stage_entered_ts = kickoff_start
  cursor_ts = kickoff_start

  if ordered and float(ordered[0]['created_at']) > kickoff_start:
    credit('kickoff', float(ordered[0]['created_at']) - kickoff_start, count_span=True)
    cursor_ts = float(ordered[0]['created_at'])
    active_stage = 'kickoff'
  elif not ordered:
    fallback = 'blocked' if task.get('status') == 'blocked' else ('release' if terminal else 'kickoff')
    credit(fallback, max(0.0, end_ts - kickoff_start), count_span=True)
    active_stage = fallback

  for entry in ordered:
    ts = max(cursor_ts, float(entry.get('created_at') or cursor_ts))
    if active_stage is not None and ts > cursor_ts:
      credit(active_stage, ts - cursor_ts, count_span=False)
    cursor_ts = ts
    st = entry.get('stage') or 'note'
    if st != 'note':
      if st != active_stage:
        credit(st, 0.0, count_span=True)
        active_stage = st
        stage_entered_ts = ts
    elif active_stage is None:
      credit('note', 0.0, count_span=True)
      active_stage = 'note'
      stage_entered_ts = ts

  if ordered:
    if active_stage is None:
      active_stage = 'note'
    credit(active_stage, max(0.0, end_ts - cursor_ts), count_span=False)

  total_span = sum(phase_sec.values())
  stage_order = {name: i for i, name in enumerate(TIMELINE_STAGES)}
  phase_durations = []
  for name in sorted(phase_sec, key=lambda s: stage_order.get(s, 99)):
    sec = round(phase_sec[name])
    share = round((phase_sec[name] / total_span) * 100.0, 1) if total_span > 0 else 0.0
    phase_durations.append({
      'stage': name,
      'duration_sec': sec,
      'share_pct': share,
      'spans': phase_spans.get(name, 1),
    })

  # Rework loops: triggered by changes_requested/failed or an unprompted rework entry; resolved
  # when work returns to review/qa/release (or approves/passes/ships).
  rework_loops = []
  open_loop = None
  for entry in ordered:
    st = entry.get('stage')
    vd = entry.get('verdict')
    ts = float(entry.get('created_at') or 0)
    if open_loop is None:
      if vd in ('changes_requested', 'failed') or st == 'rework':
        open_loop = {
          'loop': len(rework_loops) + 1,
          'triggered_by_entry_id': entry['id'],
          'trigger_ts': ts,
          'rework_ts': ts if st == 'rework' else None,
          'saw_rework': st == 'rework',
          'reason_summary': entry.get('summary') or '',
        }
    else:
      if st == 'rework':
        if not open_loop['saw_rework']:
          open_loop['rework_ts'] = ts
          open_loop['saw_rework'] = True
        continue
      resolves = (
        vd in ('approved', 'passed', 'shipped', 'cancelled')
        or (open_loop['saw_rework'] and st in ('review', 'qa', 'release'))
      )
      if resolves:
        base_ts = open_loop['rework_ts'] if open_loop['rework_ts'] is not None else open_loop['trigger_ts']
        rework_loops.append({
          'loop': open_loop['loop'],
          'triggered_by_entry_id': open_loop['triggered_by_entry_id'],
          'resolved_by_entry_id': entry['id'],
          'duration_sec': round(max(0.0, ts - base_ts)),
          'reason_summary': open_loop['reason_summary'],
        })
        open_loop = None
  if open_loop is not None:
    base_ts = open_loop['rework_ts'] if open_loop['rework_ts'] is not None else open_loop['trigger_ts']
    rework_loops.append({
      'loop': open_loop['loop'],
      'triggered_by_entry_id': open_loop['triggered_by_entry_id'],
      'resolved_by_entry_id': None,
      'duration_sec': round(max(0.0, end_ts - base_ts)),
      'reason_summary': open_loop['reason_summary'],
    })

  # Handoff edges & dwell between consecutive handoffs (ignore fully scrubbed guest handoffs).
  handoff_rows = [
    e for e in ordered
    if e.get('handoff') and (e['handoff'].get('from') is not None or e['handoff'].get('to') is not None)
  ]
  edge_stats = {}
  for idx, entry in enumerate(handoff_rows):
    ho = entry['handoff']
    from_id = (ho.get('from') or {}).get('id')
    to_id = (ho.get('to') or {}).get('id')
    ts = float(entry.get('created_at') or 0)
    next_ts = float(handoff_rows[idx + 1]['created_at']) if idx + 1 < len(handoff_rows) else end_ts
    dwell = max(0.0, next_ts - ts)
    key = (from_id, to_id)
    count, total_dwell = edge_stats.get(key, (0, 0.0))
    edge_stats[key] = (count + 1, total_dwell + dwell)
  handoff_edges = [
    {
      'from_id': key[0],
      'to_id': key[1],
      'count': count,
      'avg_dwell_sec': round(total_dwell / count),
    }
    for key, (count, total_dwell) in edge_stats.items()
  ]

  rework_stage_sec = round(phase_sec.get('rework', 0.0))
  rework_sec = rework_stage_sec if rework_stage_sec > 0 else sum(l['duration_sec'] for l in rework_loops)
  blocked_sec = round(phase_sec.get('blocked', 0.0))
  non_terminal_phases = [p for p in phase_durations if p['stage'] not in ('release', 'request')]
  bottleneck_pool = non_terminal_phases or phase_durations
  bottleneck = max(bottleneck_pool, key=lambda p: (p['duration_sec'], -stage_order.get(p['stage'], 99))) if bottleneck_pool else None
  if bottleneck and bottleneck['duration_sec'] == 0 and not terminal:
    bottleneck = None

  summary = {
    'current_stage': active_stage or 'note',
    'current_stage_sec': round(max(0.0, end_ts - stage_entered_ts)),
    'is_active': not terminal,
    'request_to_live_sec': round(max(0.0, end_ts - origin_ts)) if origin_ts is not None else None,
    'kickoff_to_live_sec': round(max(0.0, end_ts - kickoff_start)),
    'blocked_sec': blocked_sec,
    'rework_sec': rework_sec,
    'rework_count': len(rework_loops),
    'handoff_count': len(handoff_rows),
    'bottleneck_stage': bottleneck['stage'] if bottleneck else None,
    'bottleneck_sec': bottleneck['duration_sec'] if bottleneck else 0,
  }
  return {
    'summary': summary,
    'phase_durations': phase_durations,
    'handoff_edges': handoff_edges,
    'rework_loops': rework_loops,
  }


# --- Visual Execution Gantt Timeline (Task #194 / v2 Task #210) ------------

GANTT_SCHEMA_VERSION = 3
GANTT_MAX_MESSAGES = 500
GANTT_MAX_LANES = 16
GANTT_MAX_SPANS_PER_LANE = 60
GANTT_MERGE_GAP_SEC = 90.0
GANTT_FOLD_MIN_SEC = 3600.0
GANTT_FOLD_THRESHOLDS = (
  (86400.0, 3600.0),       # <= 24h -> 60 min
  (7.0 * 86400.0, 10800.0),  # <= 7d -> 3 h
)
GANTT_FOLD_LONG_SEC = 43200.0  # > 7d -> 12 h
GANTT_CACHE_TTL_SEC = 30.0
_GANTT_CACHE_MAX = 128

GANTT_LANE_ORDER = ('spec', 'build', 'review', 'qa', 'release', 'blocked')
GANTT_REVIEW_STAGES = frozenset({'review', 'qa'})
GANTT_CI_MAX_RUNS = 40
GANTT_COORDINATION_MAX = 60
# Only a stage someone does by hand makes a bar. request, kickoff and note rows are bookkeeping and never do.
GANTT_STAGE_TO_LANE = {
  'spec': 'spec',
  'build': 'build',
  'rework': 'build',
  'review': 'review',
  'qa': 'qa',
  'release': 'release',
  'blocked': 'blocked',
}
# The task's status at the moment a turn starts. done and cancelled name no stage: a turn after them is an update.
GANTT_STATUS_TO_LANE = {
  'open': 'spec',
  'proposed': 'spec',
  'todo': 'spec',
  'planning': 'spec',
  'in_progress': 'build',
  'in_review': 'review',
  'blocked': 'blocked',
}
# Two label sets, chosen by what the task's own facts show (see _fact_template), never by guessing from its words.
GANTT_TEMPLATES = {
  'software': {
    'stage_labels': {'spec': 'Plan', 'build': 'Build', 'review': 'Review', 'qa': 'Test', 'release': 'Release',
                     'blocked': 'Blocked', 'other': 'Other'},
    'build_kpi_label': 'Build time',
    'review_kpi_label': 'Review & test',
    'deploy_kpi_label': 'Deploy time',
    'build_word': 'Build',
  },
  'general': {
    'stage_labels': {'spec': 'Explore', 'build': 'Work', 'review': 'Review', 'blocked': 'Blocked', 'other': 'Other'},
    'build_kpi_label': 'Work time',
    'review_kpi_label': 'Review time',
    'deploy_kpi_label': 'Deploy time',
    'build_word': 'Work',
  },
}
VERDICT_LABELS = {
  'approved': 'Approved',
  'changes_requested': 'Changes requested',
  'passed': 'Passed',
  'failed': 'Failed',
  'shipped': 'Shipped',
  'rolled_back': 'Rolled back',
  'blocked': 'Blocked',
}
# A row posted by someone (task-event, the release tool) rather than written by a status save. The history read calls a
# card move and a posted status line both "status", so entries say which it was in `posted`; this set is the fallback
# for an entry that does not carry the flag.
POSTED_ROW_KINDS = frozenset({'milestone', 'note', 'status'})
# The PM, a Consul or the Owner are hands-on for an explicit build, rework or qa row, and for a plan or review row that
# carries no verdict (they are doing that stage). A row with a verdict is a decision, an approval or a closeout:
# coordination.
COORDINATOR_STAGES = frozenset({'build', 'rework', 'qa'})
COORDINATOR_DECISION_STAGES = frozenset({'spec', 'review'})
PROVENANCE = ('record', 'ci', 'activity', 'text')
_GANTT_STATUS_BADGES = {
  'open': ('muted', 'Open'),
  'planning': ('muted', 'Planning'),
  'in_progress': ('active', 'In progress'),
  'in_review': ('review', 'In review'),
  'blocked': ('bad', 'Blocked'),
  'done': ('done', 'Done'),
  'cancelled': ('muted', 'Cancelled'),
  'closed': ('muted', 'Closed'),
}

# Prose is read only for the opening line of a reply, and only for a verdict. Closed list, English, Chinese, Japanese.
_OPEN_LEAD = (r'^[\s*_`#\[\]()\uff08\uff09\u3010\u3011\u300c\u300d"\']*'
              r'(?:@[\w.\-]+[\s,:\uff1a\uff0c\u3001]*[*_`]*)*')          # then any number of leading @recipients
_OPEN_LABEL = (r'(?:(?:verdict|result|status|conclusion|\u7ed3\u8bba|\u7ed3\u679c|\u5224\u5b9a|\u5224\u65ad|\u7d50\u8ad6|\u7d50\u679c)'
               r'\s*[:\uff1a\-\u2013\u2014]\s*)?[\s*_`#\[\]()\uff08\uff09\u3010\u3011\u300c\u300d]*')


def _opening_rx(words):
  return re.compile(_OPEN_LEAD + _OPEN_LABEL + '(?:' + words + ')', re.I)


_OPEN_CHANGES = _opening_rx(
  r'changes?[\s_]+requested\b|request(?:ed)?[\s_]+changes\b|needs?[\s_]+(?:changes|work|fixes)\b|hold\b|'
  r'\u9700\u8981\u4fee\u6539|\u8bf7\u4fee\u6539|\u8981\u4fee\u6539|\u9700\u4fee\u6539|\u9000\u56de|'
  r'\u4fee\u6b63\u304c\u5fc5\u8981|\u4fee\u6b63\u3057\u3066\u304f\u3060\u3055\u3044|\u5dee\u3057\u623b\u3057')
_OPEN_FAIL = _opening_rx(
  r'fail(?:ed|s)?\b|\u4e0d\u901a\u8fc7|\u672a\u901a\u8fc7|\u6ca1\u901a\u8fc7|\u4e0d\u5408\u683c|\u5931\u8d25|\u5931\u6557')
_OPEN_POSITIVE = _opening_rx(
  r'approved?\b|lgtm\b|pass(?:ed)?\b|\u5df2\u901a\u8fc7|\u5ba1\u6838\u901a\u8fc7|\u901a\u8fc7|\u6279\u51c6|\u540c\u610f|'
  r'\u627f\u8a8d|\u5408\u683c|\u554f\u984c\u3042\u308a\u307e\u305b\u3093|\u554f\u984c\u306a\u3057')
_OPEN_TEST_POSITIVE = _opening_rx(
  r'(?:qa|tests?)[\s_-]*pass(?:ed|es)?\b|\u6d4b\u8bd5(?:\u5df2|\u5168\u90e8)?\u901a\u8fc7|qa\s*\u901a\u8fc7|'
  r'\u30c6\u30b9\u30c8(?:\u306b)?\u5408\u683c|\u30c6\u30b9\u30c8\u901a\u904e|\u30c6\u30b9\u30c8\u30d1\u30b9|qa\s*\u5408\u683c')
_OPEN_TEST_NEGATIVE = _opening_rx(
  r'qa[\s_-]*(?:fail(?:ed|s)?|hold)\b|tests?[\s_-]*fail(?:ed|s)?\b|\u6d4b\u8bd5(?:\u4e0d|\u672a|\u6ca1)\u901a\u8fc7|\u6d4b\u8bd5\u5931\u8d25|'
  r'qa\s*(?:\u4e0d\u901a\u8fc7|\u672a\u901a\u8fc7|\u5931\u8d25)|\u30c6\u30b9\u30c8(?:\u4e0d\u5408\u683c|\u5931\u6557)|qa\s*\u4e0d\u5408\u683c')
_OPEN_HANDOFF = re.compile(
  r'^[\s*_`#\[\]()]*(?:@|hand[\s-]?off\b|handing\s+over\b|\u4ea4\u63a5|\u79fb\u4ea4|\u5f15\u304d\u7d99\u304e)', re.I)

_GANTT_CACHE_LOCK = threading.Lock()
_GANTT_CACHE = {}


def clear_gantt_cache():
  """Clear the in-memory Gantt timeline cache (intended for unit tests)."""
  with _GANTT_CACHE_LOCK:
    _GANTT_CACHE.clear()


def _gantt_fmt_dur(sec):
  total = max(0, round(float(sec or 0)))
  d, rem = divmod(total, 86400)
  h, rem = divmod(rem, 3600)
  m, s = divmod(rem, 60)
  if d > 0:
    return f'{d}d {h}h' if h else f'{d}d'
  if h > 0:
    return f'{h}h {m}m'
  if m > 0:
    return f'{m}m {s:02d}s' if s else f'{m}m'
  return f'{s}s'


def _load_avatar(raw):
  if isinstance(raw, dict):
    return raw
  if isinstance(raw, str) and raw:
    try:
      val = json.loads(raw)
      return val if isinstance(val, dict) else None
    except ValueError:
      return None
  return None


def _norm_meta_str(val, limit=80):
  if not isinstance(val, str):
    return None
  s = ' '.join(val.split()).strip()
  return s[:limit] if s else None


def _extract_worker_meta(row):
  if not isinstance(row, dict) or row.get('kind') != 'agent':
    return None, None, None
  provider = _norm_meta_str(row.get('presence_provider') or row.get('provider'), 40)
  pres_status = row.get('presence_status')
  if isinstance(pres_status, str) and pres_status:
    try:
      pres_status = json.loads(pres_status)
    except ValueError:
      pres_status = None
  if not isinstance(pres_status, dict):
    pres_status = {}
  pres_model = _norm_meta_str(pres_status.get('model'), 80)
  pres_effort = _norm_meta_str(pres_status.get('effort'), 32)
  conf_model = _norm_meta_str(row.get('confirmed_model'), 80)
  conf_effort = _norm_meta_str(row.get('confirmed_effort'), 32)
  app_model = _norm_meta_str(row.get('applied_model'), 80)
  app_effort = _norm_meta_str(row.get('applied_effort'), 32)
  direct_model = _norm_meta_str(row.get('model'), 80)
  direct_effort = _norm_meta_str(row.get('effort'), 32)

  if pres_model is not None:
    model = pres_model
    effort = pres_effort
    if effort is None and conf_model == model:
      effort = conf_effort
    if effort is None and app_model == model:
      effort = app_effort
    if effort is None:
      effort = direct_effort
  elif conf_model is not None:
    model = conf_model
    effort = conf_effort
    if effort is None and app_model == model:
      effort = app_effort
    if effort is None:
      effort = direct_effort
  elif app_model is not None:
    model = app_model
    effort = app_effort if app_effort is not None else direct_effort
  else:
    model = direct_model
    effort = direct_effort

  return provider, model, effort


def _clean_principal(row, *, allow_worker_meta=True):
  if row is None:
    return None
  d = dict(row) if not isinstance(row, dict) else dict(row)
  out = {
    'id': d.get('id'),
    'kind': d.get('kind'),
    'handle': d.get('handle'),
    'display_name': d.get('display_name'),
    'avatar': _load_avatar(d.get('avatar')),
    'status': d.get('status'),
  }
  if allow_worker_meta:
    if d.get('role'):
      out['role'] = d.get('role')
    if d.get('kind') == 'agent':
      provider, model, effort = _extract_worker_meta(d)
      if provider is not None:
        out['provider'] = provider
      if model is not None:
        out['model'] = model
      if effort is not None:
        out['effort'] = effort
  return out


def _merge_intervals(intervals):
  valid = sorted((float(a), float(b)) for a, b in intervals if b is not None and a is not None and b >= a)
  if not valid:
    return []
  merged = [valid[0]]
  for start, end in valid[1:]:
    prev_s, prev_e = merged[-1]
    if start <= prev_e:
      if end > prev_e:
        merged[-1] = (prev_s, end)
    else:
      merged.append((start, end))
  return merged


def _interval_union_sec(intervals):
  return sum(max(0.0, e - s) for s, e in _merge_intervals(intervals))


def _is_posted(e):
  """Somebody wrote this row, as opposed to a save (a card move, an assignee change, a handoff) writing it for them."""
  if 'posted' in e:
    return bool(e['posted'])
  return e.get('kind') in POSTED_ROW_KINDS


def _is_release_record(e, need_ref=True):
  """A real release: the release tool's milestone (stage release, verdict shipped or rolled_back) naming a tag or a
  commit. A status save to done also writes stage release and verdict shipped, but it is a status row, not a record.
  A viewer who is not allowed to see references (a guest) gets those stripped from every entry, so for that viewer
  the milestone itself has to be enough (need_ref=False)."""
  art = e.get('artifact_refs')
  return (e.get('kind') == 'milestone' and e.get('stage') == 'release'
          and e.get('verdict') in ('shipped', 'rolled_back')
          and (not need_ref or (isinstance(art, dict) and bool(art.get('tag') or art.get('commit')))))


def _fact_template(entries, ci_runs, need_ref=True):
  """software when the task itself shows software facts (a release record, a commit, branch or tag reference, a CI
  run); otherwise general. Words in the title or the messages never decide."""
  if ci_runs:
    return 'software'
  for e in entries or ():
    if _is_release_record(e, need_ref):
      return 'software'
    art = e.get('artifact_refs')
    if isinstance(art, dict) and any(art.get(k) for k in ('commit', 'branch', 'tag')):
      return 'software'
  return 'general'


def _opening_line(body):
  """The first non-blank line of a reply, unless it sits in a code fence or a quote."""
  if not body or not isinstance(body, str):
    return ''
  for raw in body.splitlines():
    line = raw.strip()
    if not line:
      continue
    return '' if line.startswith(('```', '~~~', '>')) else line
  return ''


def _opening_declaration(line):
  """(lane, verdict) a reply declares at its very start, or None: a test verdict (QA pass, Tests failed, ...) first,
  then a review verdict (Approved, PASS, HOLD, Changes requested, ...). Never a release."""
  if not line:
    return None
  if _OPEN_TEST_NEGATIVE.match(line):
    return 'qa', 'failed'
  if _OPEN_TEST_POSITIVE.match(line):
    return 'qa', 'passed'
  if _OPEN_CHANGES.match(line) or _OPEN_FAIL.match(line):
    return 'review', 'changes_requested'
  if _OPEN_POSITIVE.match(line):
    return 'review', 'approved'
  return None


def _opening_verdict(line, lane):
  """A verdict declared at the very start of a reply, for a turn already known to be in a lane where one means something."""
  if not line or lane not in ('spec', 'review', 'qa'):
    return None
  if lane == 'qa':
    if _OPEN_TEST_NEGATIVE.match(line):
      return 'failed'
    if _OPEN_TEST_POSITIVE.match(line):
      return 'passed'
  if _OPEN_CHANGES.match(line):
    return 'changes_requested' if lane in ('spec', 'review') else 'failed'
  if _OPEN_FAIL.match(line):
    return 'changes_requested' if lane in ('spec', 'review') else 'failed'
  if _OPEN_POSITIVE.match(line):
    return 'approved' if lane in ('spec', 'review') else 'passed'
  return None


def _fold_threshold_sec(span_sec):
  span = max(0.0, float(span_sec or 0.0))
  for limit, thresh in GANTT_FOLD_THRESHOLDS:
    if span <= limit:
      return thresh
  return GANTT_FOLD_LONG_SEC


def _select_winning_attempt(att_list):
  if not att_list:
    return None
  delivered = [a for a in att_list if a.get('outcome') == 'delivered']
  if delivered:
    return delivered[-1]
  open_att = [a for a in att_list if a.get('outcome') is None]
  if open_att:
    return open_att[-1]
  return att_list[-1]


def _status_at_time(status_events, ts, default_status):
  cur = default_status
  for ev_ts, ev_status in status_events:
    if ev_ts <= ts:
      cur = ev_status
    else:
      break
  return cur


def _fmt_hhmm_utc(ts):
  return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime('%H:%M')


def _bar_label(software, lane, verdict, raw_stage, counts, after_hold):
  """The closed universal vocabulary: a verdict names the bar, otherwise the stage does."""
  if verdict in VERDICT_LABELS:
    return VERDICT_LABELS[verdict]
  if lane == 'spec':
    base = 'Plan' if software else 'Explore'
  elif lane == 'build':
    base = 'Rework' if (raw_stage == 'rework' or after_hold) else ('Build' if software else 'Work')
  elif lane == 'review':
    base = 'Review'
  elif lane == 'qa':
    base = 'Test'
  elif lane == 'release':
    base = 'Release'
  elif lane == 'blocked':
    base = 'Blocked'
  else:
    base = 'Work'
  n = counts[(lane, base)] = counts.get((lane, base), 0) + 1
  return base if n == 1 else f'{base} v{n}'


def compute_gantt_timeline(
  task,
  origin,
  entries,
  metrics,
  now,
  *,
  messages=(),
  deliveries=(),
  attempts=(),
  progress=(),
  reactions=(),
  principals=None,
  msg_truncated=False,
  person_transform=None,
  visible_people_ids=None,
  allow_release_ref=True,
  allow_worker_meta=True,
  ci_runs=(),
  coordinator_ids=(),
  lead_ids=(),
  history_people=None,
  corrections=(),
  turn_sink=None,
):
  """Compute structured Gantt lanes, spans, markers, idle folds, and KPIs.

  A bar's stage, verdict and provenance come from the strongest fact there is, in this order: (1) a release record
  (the release tool's milestone), (2) an explicit stage or verdict row posted by that actor, (3) a CI run (its own
  bar in Test), (4) the actor's recorded activity or the task status when the turn began, (5) the opening line of the
  reply, for a verdict only. Prose never makes a Release bar, `Deploy by`, `Deploy time` or `Shipped`.
  `coordinator_ids` (project PM, Consuls, Owner) are coordinators: their turns without a hands-on record are shown
  in the separate `coordination` block and never count towards the durations.
  `lead_ids` (task leader, Consuls, Owner) may log a teammate's reply; anybody else's row is always their own work.
  `history_people` maps a row id to (poster, named workers) before the viewer's scope hid anyone. It only matches rows
  to turns, so that every viewer sees the same bars, and is never part of the result.
  """
  now_ts = float(now)
  ordered_entries = list(entries or ())
  ci_runs = list(ci_runs or ())
  coordinators = {int(i) for i in (coordinator_ids or ()) if i is not None}
  leads = {int(i) for i in (lead_ids or ()) if i is not None}
  template = _fact_template(ordered_entries, ci_runs, allow_release_ref)
  software = template == 'software'
  tpl = GANTT_TEMPLATES[template]
  stage_labels = dict(tpl['stage_labels'])
  msg_list = sorted((dict(m) for m in messages), key=lambda m: (float(m.get('created_at') or 0), int(m.get('id') or 0)))
  msg_by_id = {m['id']: m for m in msg_list}
  p_map = {
    pid: _clean_principal(p, allow_worker_meta=allow_worker_meta)
    for pid, p in (principals or {}).items()
    if p is not None
  }

  def resolve_person(pid):
    if pid is None:
      return None
    if visible_people_ids is not None and pid not in visible_people_ids:
      return None
    p = p_map.get(pid)
    if p is None:
      return None
    return person_transform(p) if person_transform else p

  # Owner top-level task-chat messages become circle dots on the first lane.
  owner_dots = []
  owner_actor = None
  for m in msg_list:
    sender = p_map.get(m.get('sender_id'))
    if sender and sender.get('kind') == 'owner' and m.get('created_at') is not None:
      owner_dots.append({'at': float(m['created_at']), 'mid': m['id']})
      if owner_actor is None:
        owner_actor = resolve_person(sender['id'])

  # --- the facts ---------------------------------------------------------------------------------------------
  def row_ids(e):
    ids = [w['id'] for w in (e.get('workers') or ()) if w and w.get('id') is not None]
    if not ids and e.get('actor') and e['actor'].get('id') is not None:
      ids.append(e['actor']['id'])
    return list(dict.fromkeys(ids))

  def poster_and_names(e):
    known = (history_people or {}).get(e.get('id'))
    return known if known is not None else ((e.get('actor') or {}).get('id'), row_ids(e))

  def counts_for(pid, stage, verdict=None):
    return (pid not in coordinators or stage in COORDINATOR_STAGES
            or (stage in COORDINATOR_DECISION_STAGES and verdict is None))

  release_records = sorted((e for e in ordered_entries if _is_release_record(e, allow_release_ref)),
                           key=lambda e: (float(e.get('created_at') or 0), e.get('id') or 0))
  hands_rows = []                         # explicit rows: a person's own work, or a teammate's reply a lead logged
  for e in ordered_entries:
    if _is_release_record(e, allow_release_ref) or not _is_posted(e) or e.get('created_at') is None:
      continue
    stage = None if e.get('stage_inferred') else e.get('stage')
    lane = GANTT_STAGE_TO_LANE.get(stage) if stage != 'release' else None
    verdict = e.get('verdict') if e.get('verdict') in VERDICT_LABELS and e.get('verdict') != 'shipped' else None
    if lane is None and verdict is None:
      continue
    hands_rows.append({'e': e, 'lane': lane, 'stage': stage, 'verdict': verdict, 'ids': row_ids(e),
                       'ts': float(e['created_at']), 'used': False})
  status_events = sorted((float(e['created_at']), e['status']) for e in ordered_entries
                         if e.get('created_at') is not None and e.get('status'))

  # --- the turns: an agent's time from its claim of a message to its reply ----------------------------------------
  att_by_key = {}
  att_by_delivery = {}
  for a in attempts:
    ad = dict(a)
    if ad.get('delivery_id') is not None:
      att_by_delivery.setdefault(ad['delivery_id'], []).append(ad)
    if ad.get('recipient_id') is not None:
      att_by_key.setdefault((ad['message_id'], ad['recipient_id']), []).append(ad)

  prog_done = {}
  prog_active = {}
  for p in progress:
    pd = dict(p)
    key = (pd['message_id'], pd['recipient_id'])
    if pd.get('phase') == 'done':
      prog_done[key] = pd
    else:
      prog_active[key] = pd

  rx_by_key = {}
  for r in reactions:
    rd = dict(r)
    rx_by_key.setdefault((rd['message_id'], rd['reactor_id']), []).append(rd)

  msgs_by_sender = {}
  replies_by_parent_sender = {}
  for m in msg_list:
    sid = m.get('sender_id')
    if sid is None:
      continue
    msgs_by_sender.setdefault(sid, []).append(m)
    if m.get('reply_to_id') is not None:
      replies_by_parent_sender.setdefault((m['reply_to_id'], sid), []).append(m)

  deliv_records = []
  for d in deliveries:
    dd = dict(d)
    mid = dd.get('message_id')
    rid = dd.get('recipient_id')
    if mid not in msg_by_id or rid is None:
      continue
    atts = att_by_key.get((mid, rid)) or att_by_delivery.get(dd.get('id')) or []
    win = _select_winning_attempt(atts)
    start = float(win['claimed_at']) if win and win.get('claimed_at') is not None else (
      float(dd['delivered_at']) if dd.get('delivered_at') is not None else None
    )
    if start is None:
      continue
    created_at = float(dd['created_at']) if dd.get('created_at') is not None else None
    wait_start = created_at if (created_at is not None and created_at < start) else None
    deliv_records.append({'d': dd, 'mid': mid, 'rid': rid, 'start': start, 'wait_start': wait_start, 'created_at': created_at})

  deliv_records.sort(key=lambda r: (r['rid'], r['start'], r['mid']))
  next_claim_by_idx = {}
  by_rid = {}
  for idx, rec in enumerate(deliv_records):
    by_rid.setdefault(rec['rid'], []).append(idx)
  for idx_list in by_rid.values():
    for pos, idx in enumerate(idx_list):
      next_claim_by_idx[idx] = deliv_records[idx_list[pos + 1]]['start'] if pos + 1 < len(idx_list) else None

  # Only the task itself being finished ends a turn that never got a reply; a shipped batch does not.
  terminal_task = task.get('completed_at') is not None or task.get('status') in ('done', 'cancelled')
  default_initial_status = status_events[0][1] if status_events else (task.get('status') or 'in_progress')

  def lane_at(ts):
    return GANTT_STATUS_TO_LANE.get(_status_at_time(status_events, ts, default_initial_status))

  used_reply_ids = set()
  turns = []
  for idx, rec in enumerate(deliv_records):
    dd = rec['d']
    mid = rec['mid']
    rid = rec['rid']
    start = rec['start']
    next_claim = next_claim_by_idx[idx]
    min_reply_ts = (rec['created_at'] if rec['created_at'] is not None else start) - 5.0

    reply_msg = None
    for cand in replies_by_parent_sender.get((mid, rid), ()):
      if cand['id'] in used_reply_ids:
        continue
      cts = float(cand.get('created_at') or 0)
      if cts >= min_reply_ts and cand['id'] > mid:
        reply_msg = cand
        break
    if reply_msg is None:
      for cand in msgs_by_sender.get(rid, ()):
        if cand['id'] in used_reply_ids or cand['id'] <= mid:
          continue
        if cand.get('reply_to_id') is not None and cand.get('reply_to_id') != mid:
          continue
        cts = float(cand.get('created_at') or 0)
        if cts < start:
          continue
        if next_claim is not None and cts >= next_claim:
          break
        reply_msg = cand
        break

    live = False
    if reply_msg is not None:
      used_reply_ids.add(reply_msg['id'])
      end = max(start, float(reply_msg['created_at']))
      to_mid = reply_msg['id']
    elif (mid, rid) in prog_done and prog_done[(mid, rid)].get('updated_at') is not None:
      end = max(start, float(prog_done[(mid, rid)]['updated_at']))
      to_mid = mid
    else:
      rxs = [r for r in rx_by_key.get((mid, rid), ()) if r.get('created_at') is not None and float(r['created_at']) >= min_reply_ts]
      if rxs:
        end = max(start, float(rxs[0]['created_at']))
        to_mid = mid
      elif dd.get('state') in ('failed', 'cancelled') and (dd.get('failed_at') or dd.get('cancelled_at')):
        end = max(start, float(dd.get('failed_at') or dd.get('cancelled_at')))
        to_mid = mid
      elif terminal_task and dd.get('state') != 'claimed' and (mid, rid) not in prog_active:
        end = start
        to_mid = mid
      else:
        end = max(start, now_ts)
        to_mid = mid
        live = True
    turns.append({'rec': rec, 'start': start, 'end': end, 'to_mid': to_mid, 'live': live, 'reply': reply_msg})

  # --- whose turn a row records --------------------------------------------------------------------------------------
  # The people a row names did the work (its poster, unless it names somebody). Citing a message is evidence and never
  # moves the work to that message's author. Only a lead can log a teammate's reply without naming them, and a lead cites
  # replies as evidence for their own steps too (a brief, a staging note). So during a turn of their own the row is their
  # step, unless both the row and the opening line of the reply state a verdict. Naming the worker settles it either way.
  def in_turn(e, t):
    return t['start'] <= float(e.get('created_at') or 0) <= t['end'] + 60.0

  turn_by_reply = {t['reply']['id']: t for t in turns if t['reply'] is not None}
  turns_of = {}
  for t in turns:
    turns_of.setdefault(t['rec']['rid'], []).append(t)
  home = {}                               # by object identity: the row -> the one turn it cites
  logged_for = {}                         # by object identity: a lead's row -> the teammate whose reply it logs
  for e in [r['e'] for r in hands_rows] + release_records:
    poster, names = poster_and_names(e)
    src = e.get('source_message_id')
    cited = turn_by_reply.get(src)
    mine = [t for pid in names for t in turns_of.get(pid, ())]
    during = any(in_turn(e, t) for t in mine)
    # The turn that answers the cited request. Its recorded start can be a second claim, later than the worker's own row;
    # a row somebody else posted before the start is only the assignment.
    asked = next((t for t in mine if t['rec']['mid'] == src
                  and (t['rec']['rid'] == poster or t['start'] <= float(e.get('created_at') or 0))), None)
    if cited is not None and cited['rec']['rid'] in names:
      home[id(e)] = cited
    elif cited is not None and poster in leads and names == [poster] and (
        not (during or asked) or (e.get('verdict') and _opening_declaration(_opening_line(cited['reply'].get('body'))))):
      home[id(e)], logged_for[id(e)] = cited, cited['rec']['rid']
    elif asked is not None and (in_turn(e, asked) or not during):       # even when that turn ended early
      home[id(e)] = asked

  actor_main = {}                         # the lane most of a person's explicit rows are in
  for r in hands_rows:
    if r['lane']:
      logged = logged_for.get(id(r['e']))
      for pid in [logged] if logged is not None else poster_and_names(r['e'])[1]:
        if counts_for(pid, r['stage'], r['verdict']):
          actor_main.setdefault(pid, {})
          actor_main[pid][r['lane']] = actor_main[pid].get(r['lane'], 0) + 1

  def fit(e, t):
    """How well a row fits a turn: 0 cites it, 1 posted during it, 2 a lead logged it (a row of one's own comes first), None no."""
    if id(e) in home:
      return None if home[id(e)] is not t else (2 if id(e) in logged_for else 0)
    return 1 if t['rec']['rid'] in poster_and_names(e)[1] and in_turn(e, t) else None

  def match_row(t):
    best = None
    for r in hands_rows:
      if r['used'] or not counts_for(t['rec']['rid'], r['stage'], r['verdict']):
        continue
      rank = fit(r['e'], t)
      if rank is not None and (best is None or (rank, abs(r['ts'] - t['end'])) < best[0]):
        best = ((rank, abs(r['ts'] - t['end'])), r)
    return best[1] if best else None

  used_records = set()                    # by object identity: the caller's entries are never written to

  raw_turns = []
  for t in turns:
    rec, start, end, to_mid, live, reply_msg = t['rec'], t['start'], t['end'], t['to_mid'], t['live'], t['reply']
    dd, mid, rid = rec['d'], rec['mid'], rec['rid']
    reply_body = (reply_msg or {}).get('body') or ''
    base = {'delivery_id': dd.get('id'), 'actor_id': rid, 'start': start, 'end': max(start, end), 'wait_start': rec['wait_start'], 'inferred': False,
            'live': live, 'from_mid': mid, 'to_mid': to_mid, 'verdict': None, 'source': 'activity', 'ref': None}

    # (1) A release record written during this actor's turn: the bar is the turn up to each record.
    recs = [r for r in release_records if id(r) not in used_records and fit(r, t) is not None]
    if recs:
      cursor = start
      for r in recs:
        used_records.add(id(r))
        ts = float(r['created_at'])
        raw_turns.append({**base, 'lane': 'release', 'raw_stage': 'release', 'start': min(cursor, ts), 'end': max(min(cursor, ts), ts),
                          'verdict': r['verdict'], 'source': 'record', 'ref': r, 'live': False, 'wait_start': rec['wait_start'] if cursor == start else None})
        cursor = max(cursor, ts)
      continue

    # (2) An explicit row for this turn.
    row = match_row(t)
    lane = raw_stage = verdict = None
    source, ref, inferred = 'activity', None, False
    if row is not None:
      row['used'] = True
      lane, raw_stage, verdict = row['lane'], row['stage'], row['verdict']
      source, ref = 'record', f"#{row['e'].get('id')}"
    # (4) What the actor usually does, else what the task's status said when the turn began.
    from_status = False
    if lane is None:
      main = actor_main.get(rid)
      if main:
        lane = max(main, key=lambda k: (main[k], -GANTT_LANE_ORDER.index(k)))
      else:
        from_status = row is None and rid not in coordinators
        lane = None if rid in coordinators else lane_at(start)
      raw_stage = raw_stage or lane
      if row is None:
        source = 'activity'
    # (5) The opening line may state a verdict. It leaves the lane alone, with one exception: a turn that has no record
    # of its own and only the task status to go by (a reviewer or tester answering in the chat) is placed by a verdict
    # it declares first thing: Review for an approval or a hold, Test for a QA or test pass or fail.
    opening = _opening_line(reply_body)
    if from_status:
      decl = _opening_declaration(opening)
      if decl:
        lane, verdict = decl
        raw_stage, inferred, source = lane, True, 'text'
    if verdict is None and lane is not None:
      v = _opening_verdict(opening, lane)
      if v:
        verdict, inferred, source = v, True, 'text'
    if lane is None:                      # nothing says what this was: a neutral update, outside the durations
      base['label_hint'] = 'Handoff' if _OPEN_HANDOFF.match(opening or '') else ('Update' if rid in coordinators else 'Work')
      raw_turns.append({**base, 'lane': 'coordination', 'raw_stage': None, 'source': 'activity'})
      continue
    raw_turns.append({**base, 'lane': lane, 'raw_stage': raw_stage, 'verdict': verdict, 'inferred': inferred,
                      'source': source, 'ref': ref})

  # Release records nobody's turn contains (older tasks, another account ran the tool) are points on the lane.
  for r in release_records:
    if id(r) in used_records:
      continue
    ids = row_ids(r)
    ts = float(r['created_at'])
    raw_turns.append({'actor_id': ids[0] if ids else None, 'lane': 'release', 'raw_stage': 'release', 'start': ts, 'end': ts,
                      'wait_start': None, 'verdict': r['verdict'], 'inferred': False, 'live': False, 'from_mid': r.get('source_message_id'),
                      'to_mid': r.get('source_message_id'), 'source': 'record', 'ref': r})

  if turn_sink is not None:
    # A writer needs the computed lane even when the display already has an overlay.
    turn_sink.extend(dict(turn) for turn in raw_turns)
  audit, corrected_count = apply_corrections(raw_turns, corrections, resolve_person, allow_release_ref)

  # Merge like turns less than 90 s apart. Releases and active corrections stay separate.
  merged_turns = []
  by_actor_turns = {}
  for t in sorted(raw_turns, key=lambda x: (x['actor_id'] if x['actor_id'] is not None else -1, x['start'], x['end'])):
    by_actor_turns.setdefault(t['actor_id'], []).append(t)
  for t_list in by_actor_turns.values():
    cur = None
    for t in t_list:
      if (cur is not None and t['lane'] != 'release' and cur['lane'] == t['lane'] and cur['verdict'] == t['verdict']
          and not cur.get('correction') and not t.get('correction')
          and cur['source'] == t['source'] and (t['start'] - cur['end']) < GANTT_MERGE_GAP_SEC):
        if t.get('turns'):
          cur['turns'] = cur.get('turns', []) + t['turns']
        cur['end'] = max(cur['end'], t['end'])
        if t['to_mid'] is not None:
          cur['to_mid'] = t['to_mid']
        cur['live'] = cur['live'] or t['live']
        if t.get('raw_stage') == 'rework':
          cur['raw_stage'] = 'rework'
      else:
        if cur is not None:
          merged_turns.append(cur)
        cur = dict(t)
    if cur is not None:
      merged_turns.append(cur)
  merged_turns.sort(key=lambda x: (x['start'], x['end']))
  spans_source = merged_turns

  # History-only fallback: no agent turns at all (older tasks). Only hands-on rows and release records speak.
  if spans_source:
    data_source = 'hybrid'
  elif ordered_entries:
    data_source = 'history_only'
    cands = [{'ts': r['ts'], 'row': r} for r in hands_rows if r['lane']] + \
            [{'ts': float(r['created_at']), 'rec': r} for r in release_records]
    if not cands:                         # an old task: only its status moves remain, so the phases are all there is
      last_lane = None
      for e in sorted((e for e in ordered_entries if e.get('created_at') is not None), key=lambda e: float(e['created_at'])):
        lane = GANTT_STATUS_TO_LANE.get(e.get('status'))
        if lane and lane != last_lane:
          ids = [i for i in row_ids(e) if i not in coordinators]      # the PM who moved the card did not do the work
          cands.append({'ts': float(e['created_at']), 'row': {'lane': lane, 'stage': lane, 'verdict': None, 'ids': ids, 'e': e}})
          last_lane = lane
    cands.sort(key=lambda c: c['ts'])
    hist_end_bound = float(task['completed_at']) if (terminal_task and task.get('completed_at') is not None) else now_ts
    for i, cd in enumerate(cands):
      nxt = cands[i + 1]['ts'] if i + 1 < len(cands) else max(cd['ts'], hist_end_bound)
      if 'rec' in cd:
        r = cd['rec']
        ids = row_ids(r)
        spans_source.append({'actor_id': ids[0] if ids else None, 'lane': 'release', 'raw_stage': 'release', 'start': cd['ts'], 'end': cd['ts'],
                             'wait_start': None, 'verdict': r['verdict'], 'inferred': False, 'live': False,
                             'from_mid': r.get('source_message_id'), 'to_mid': r.get('source_message_id'), 'source': 'record', 'ref': r})
      else:
        r = cd['row']
        ids = [i2 for i2 in r['ids'] if counts_for(i2, r['stage'], r['verdict'])]
        spans_source.append({'actor_id': ids[0] if ids else None, 'lane': r['lane'], 'raw_stage': r['stage'], 'start': cd['ts'],
                             'end': max(cd['ts'], nxt), 'wait_start': None, 'verdict': r['verdict'], 'inferred': False, 'live': False,
                             'from_mid': r['e'].get('source_message_id'), 'to_mid': r['e'].get('source_message_id'),
                             'source': 'record', 'ref': f"#{r['e'].get('id')}"})
  else:
    data_source = 'empty'

  # CI runs are their own bars in Test (software tasks only: a CI run is a software fact).
  ci_spans = []
  for r in sorted(ci_runs, key=lambda x: (x.get('started_at') or 0, x.get('id') or 0))[-GANTT_CI_MAX_RUNS:]:
    state, s0 = r.get('state'), r.get('started_at')
    if state not in ('passed', 'failed', 'error', 'running') or s0 is None:
      continue
    e0 = now_ts if state == 'running' else (r.get('finished_at') if r.get('finished_at') is not None else s0)
    ci_spans.append({'actor_id': None, 'lane': 'qa', 'raw_stage': 'qa', 'start': float(s0), 'end': max(float(s0), float(e0)),
                     'wait_start': None, 'verdict': 'passed' if state == 'passed' else ('failed' if state == 'failed' else None),
                     'inferred': False, 'live': state == 'running', 'from_mid': None, 'to_mid': None, 'source': 'ci',
                     'ref': f"run #{r.get('id')}", 'label_hint': {'error': 'Error', 'running': 'Running'}.get(state)})
  spans_source = spans_source + ci_spans
  if ci_spans and data_source == 'empty':
    data_source = 'hybrid'

  # Window and marker anchors.
  origin_ts = float(origin['created_at']) if origin and origin.get('created_at') is not None else None
  task_created = float(task.get('created_at') or 0)
  if origin_ts is not None and origin_ts > 0 and (task_created <= 0 or origin_ts < task_created):
    open_ts = origin_ts
  elif task_created > 0:
    open_ts = task_created
  else:
    all_ts = [s['start'] for s in spans_source] + [d['at'] for d in owner_dots]
    open_ts = min(all_ts) if all_ts else now_ts

  shipped_records = [r for r in release_records if r['verdict'] == 'shipped']
  n_ship = len(shipped_records)
  is_done = task.get('status') == 'done'
  if is_done:
    done_entry = next((e for e in reversed(ordered_entries) if e.get('status') == 'done' and e.get('created_at') is not None), None)
    done_ts = float(task['completed_at']) if task.get('completed_at') is not None else (
      float(done_entry['created_at']) if done_entry else float(task.get('updated_at') or now_ts))
  else:
    done_ts = None
  last_ship_ts = max((float(r['created_at']) for r in shipped_records), default=None)

  # --- lanes: stage lanes in fixed order; a stage splits per person ONLY when two people overlap in it ---------
  coord_turns = [s for s in spans_source if s['lane'] == 'coordination']
  lane_of = (lambda s: 'review' if (s['lane'] == 'qa' and not software) else s['lane'])
  hand_spans = [s for s in spans_source if s['lane'] != 'coordination' and (software or s['lane'] != 'release')]
  seen_hold_ts = None
  for s in hand_spans:
    if s.get('verdict') in ('changes_requested', 'failed'):
      seen_hold_ts = s['start'] if seen_hold_ts is None else min(seen_hold_ts, s['start'])

  raw_lanes = []
  for stage in GANTT_LANE_ORDER:
    if stage == 'qa' and not software:
      continue
    if stage == 'release' and not software:
      continue
    st_spans = [s for s in hand_spans if lane_of(s) == stage]
    if not st_spans:
      continue
    overlap_split = False
    for i, a in enumerate(st_spans):
      if overlap_split:
        break
      for b in st_spans[i + 1:]:
        if a['actor_id'] is not None and b['actor_id'] is not None and a['actor_id'] != b['actor_id']:
          if a['start'] < b['end'] and b['start'] < a['end']:
            overlap_split = True
            break
    if overlap_split:
      groups = {}
      for s in st_spans:
        groups.setdefault(s['actor_id'], []).append(s)
      for aid, grp in sorted(groups.items(), key=lambda kv: (kv[1][0]['start'], str(kv[0]))):
        person = resolve_person(aid)
        raw_lanes.append({'stage': stage, 'people': [person] if person is not None else [], 'spans': grp, 'dots': []})
    else:
      seen_aids = []
      for s in st_spans:
        if s['actor_id'] is not None and s['actor_id'] not in seen_aids:
          seen_aids.append(s['actor_id'])
      ppl = [p for p in (resolve_person(aid) for aid in seen_aids) if p is not None]
      raw_lanes.append({'stage': stage, 'people': ppl, 'spans': st_spans, 'dots': []})
  if raw_lanes and owner_dots:
    raw_lanes[0]['dots'] = owner_dots
    if owner_actor is not None and all(p.get('id') != owner_actor.get('id') for p in raw_lanes[0]['people']):
      raw_lanes[0]['people'] = raw_lanes[0]['people'] + [owner_actor]

  truncated = bool(msg_truncated)
  if len(raw_lanes) > GANTT_MAX_LANES:
    truncated = True
    kept = raw_lanes[:GANTT_MAX_LANES - 1]
    overflow_spans = []
    overflow_dots = []
    for extra in raw_lanes[GANTT_MAX_LANES - 1:]:
      overflow_spans.extend(extra['spans'])
      overflow_dots.extend(extra['dots'])
    overflow_spans.sort(key=lambda x: (x['start'], x['end']))
    kept.append({'stage': 'other', 'people': [], 'spans': overflow_spans, 'dots': overflow_dots})
    raw_lanes = kept

  def release_ref_text(r):
    art = r.get('artifact_refs') or {}
    if not allow_release_ref:
      return None
    if art.get('tag'):
      return str(art['tag'])[:24]
    return str(art['commit'])[:7] if art.get('commit') else None

  def out_span(s, label, counts_ref=True):
    aid = s.get('actor_id')
    visible_aid = aid if (aid is not None and (visible_people_ids is None or aid in visible_people_ids)) else None
    ref = s.get('ref')
    if isinstance(ref, dict):
      ref = release_ref_text(ref)
    elif not allow_release_ref:
      ref = None                                  # guests get no reference of any kind
    span = {
      'start': s['start'], 'end': s['end'], 'wait_start': s['wait_start'], 'actor_id': visible_aid, 'label': label,
      'verdict': s['verdict'], 'inferred': bool(s['inferred']), 'live': bool(s['live']), 'from_mid': s['from_mid'],
      'to_mid': s['to_mid'], 'source': s['source'], 'ref': ref,
    }
    if s.get('correction'):
      span['correction'] = s['correction']
      if not allow_release_ref:
        span['from_mid'] = span['to_mid'] = None
    turns = s.get('turns')
    if turns:
      if len(turns) == 1 and not s['live']:
        span.update(turns[0])
      else:
        span['turn_refs'] = [t['span_ref'] for t in turns]
        span['turns'] = turns
    return span

  lanes = []
  all_final_spans = []
  for ln in raw_lanes:
    label_counts = {}
    lane_spans_raw = ln['spans']
    if len(lane_spans_raw) > GANTT_MAX_SPANS_PER_LANE:
      truncated = True
      lane_spans_raw = lane_spans_raw[-GANTT_MAX_SPANS_PER_LANE:]
    out_spans = []
    for s in sorted(lane_spans_raw, key=lambda x: (x['start'], x['end'])):
      label = s.get('label_hint') if s['source'] == 'ci' and s.get('label_hint') else None
      if label is None:
        label = _bar_label(software, ln['stage'] if ln['stage'] != 'other' else s['lane'], s['verdict'], s.get('raw_stage'),
                           label_counts, seen_hold_ts is not None and s['start'] > seen_hold_ts)
      sp = out_span(s, label)
      out_spans.append(sp)
      all_final_spans.append(sp)
    elapsed_sec = round(_interval_union_sec([(sp['start'], sp['end']) for sp in out_spans]))
    lanes.append({'stage': ln['stage'], 'label': stage_labels.get(ln['stage'], 'Other'), 'people': ln['people'],
                  'elapsed_sec': elapsed_sec, 'spans': out_spans, 'dots': ln['dots']})

  coordination = None
  if coord_turns or (corrected_count and allow_release_ref):
    coord_out = []
    for s in sorted(coord_turns, key=lambda x: (x['start'], x['end']))[-GANTT_COORDINATION_MAX:]:
      coord_out.append(out_span(s, s.get('label_hint') or 'Update'))
    ids = list(dict.fromkeys(s['actor_id'] for s in coord_turns if s['actor_id'] is not None))
    coordination = {'people': [p for p in (resolve_person(i) for i in ids) if p is not None], 'count': len(coord_turns),
                    'spans': coord_out}

  # --- window, markers ----------------------------------------------------------------------------------------
  end_candidates = [open_ts + 1.0, done_ts if done_ts is not None else now_ts]
  end_candidates.extend(sp['end'] for sp in all_final_spans)
  end_candidates.extend(d['at'] for ln in lanes for d in ln['dots'])
  end_ts = max(end_candidates)

  markers = [{'kind': 'open', 'at': open_ts, 'text': 'Open'}]
  ship_no = 0
  for r in release_records:
    ref_txt = release_ref_text(r)
    if r['verdict'] == 'shipped':
      ship_no += 1
      text = f'Shipped · {ref_txt}' if ref_txt else (f'Shipped {ship_no}' if n_ship > 1 else 'Shipped')
      markers.append({'kind': 'live', 'at': float(r['created_at']), 'text': text})
    else:
      markers.append({'kind': 'gate', 'at': float(r['created_at']), 'text': f'Rolled back · {ref_txt}' if ref_txt else 'Rolled back'})
  if is_done:
    markers.append({'kind': 'done', 'at': done_ts, 'text': 'Done'})
  else:
    markers.append({'kind': 'now', 'at': max(open_ts, now_ts), 'text': 'Now'})

  fold_min_sec = _fold_threshold_sec(end_ts - open_ts)
  busy = [(open_ts, open_ts), (end_ts, end_ts)]
  for sp in all_final_spans:
    s0 = sp['wait_start'] if sp['wait_start'] is not None else sp['start']
    busy.append((max(open_ts, min(s0, sp['start'])), min(end_ts, sp['end'])))
  for ln in lanes:
    for d in ln['dots']:
      at = min(max(open_ts, float(d['at'])), end_ts)
      busy.append((at, at))
  for mk in markers:
    at = min(max(open_ts, float(mk['at'])), end_ts)
    busy.append((at, at))
  merged_busy = _merge_intervals(busy)
  folds = []
  for (_, a_end), (b_start, _) in zip(merged_busy, merged_busy[1:]):
    if (b_start - a_end) > fold_min_sec:
      folds.append({'start': a_end, 'end': b_start})

  # Changes requested: from the bars and from the explicit rows a person posted.
  hold_events = [sp['end'] for ln in lanes for sp in ln['spans'] if sp['verdict'] in ('changes_requested', 'failed')]
  hold_events += [r['ts'] for r in hands_rows if r['verdict'] in ('changes_requested', 'failed')]
  hold_count = len(set(round(h, 2) for h in hold_events))

  kpi_horizon = (last_ship_ts if (is_done and last_ship_ts is not None) else done_ts) if is_done else now_ts
  idle_sec = sum(max(0.0, min(f['end'], kpi_horizon) - max(f['start'], open_ts)) for f in folds)
  idle_label = f'{_gantt_fmt_dur(idle_sec)} idle' if idle_sec > 0 else 'Continuous flow'

  def lane_union(stages):
    return round(_interval_union_sec([(sp['start'], sp['end']) for ln in lanes if ln['stage'] in stages for sp in ln['spans']]))

  build_spans = [sp for ln in lanes if ln['stage'] == 'build' for sp in ln['spans']]
  review_spans = [sp for ln in lanes if ln['stage'] in GANTT_REVIEW_STAGES for sp in ln['spans']]
  release_spans = [sp for ln in lanes if ln['stage'] == 'release' for sp in ln['spans']]
  if is_done and n_ship:
    headline = {'key': 'open_to_live', 'label': 'Open to live', 'value_sec': round(max(0.0, last_ship_ts - open_ts)),
                'idle_sec': round(idle_sec), 'sub': idle_label}
  elif is_done:
    headline = {'key': 'open_to_done', 'label': 'Open to done', 'value_sec': round(max(0.0, done_ts - open_ts)),
                'idle_sec': round(idle_sec), 'sub': idle_label}
  else:
    headline = {'key': 'open_to_now', 'label': 'Open to now', 'value_sec': round(max(0.0, now_ts - open_ts)),
                'idle_sec': round(idle_sec), 'sub': idle_label}
  kpis = [headline, {
    'key': 'creation_work', 'label': tpl['build_kpi_label'], 'value_sec': lane_union({'build'}),
    'sub': f"{len(build_spans)} turn{'s' if len(build_spans) != 1 else ''}" if build_spans else 'No turns yet',
  }]
  if review_spans or hold_count:
    rev_parts = []
    if review_spans:
      rev_parts.append(f"{len(review_spans)} turn{'s' if len(review_spans) != 1 else ''}")
    if hold_count:
      rev_parts.append(f"{hold_count} change request{'s' if hold_count != 1 else ''}")
    kpis.append({'key': 'review_time', 'label': tpl['review_kpi_label'], 'value_sec': lane_union(GANTT_REVIEW_STAGES),
                 'sub': ' · '.join(rev_parts)})
  release_sec = lane_union({'release'})
  if software and release_sec > 0:
    names = []
    for sp in release_spans:
      p = resolve_person(sp['actor_id']) if sp.get('actor_id') is not None else None
      nm = (p.get('display_name') or p.get('handle')) if p else None
      if nm and nm not in names:
        names.append(nm)
    shown = ' & '.join(names[:3]) + (f' +{len(names) - 3}' if len(names) > 3 else '')
    n_rel = len(release_records)
    sub = (f'Deploy by {shown}' if shown else 'Deployed') + f" · {n_rel} release{'s' if n_rel != 1 else ''}"
    kpis.append({'key': 'gate_to_live', 'label': tpl['deploy_kpi_label'], 'value_sec': release_sec, 'sub': sub})

  if is_done and n_ship:
    tone, status_text = 'live', 'Shipped'
  elif is_done:
    tone, status_text = 'done', 'Done'
  else:
    tone, status_text = _GANTT_STATUS_BADGES.get(task.get('status') or 'open', ('muted', 'Open'))
    if n_ship:
      status_text = f'{status_text} · {n_ship} shipped'

  notes = []
  if data_source == 'history_only':
    notes.append('Built from task history; older tasks have no handoff times.')
  if msg_truncated:
    notes.append('Showing the latest 500 messages.')
  elif truncated:
    notes.append('Showing the newest lanes and spans.')

  out = {
    'schema_version': GANTT_SCHEMA_VERSION,
    'data_source': data_source,
    'view': {
      'preset': template,
      'template': template,
      'stage_labels': stage_labels,
      'has_release': bool(release_records),
    },
    'window': {
      'start': open_ts,
      'end': end_ts,
      'folds': folds,
      'fold_min_sec': int(fold_min_sec),
    },
    'status_badge': {'tone': tone, 'text': status_text},
    'kpis': kpis,
    'markers': markers,
    'lanes': lanes,
    'footnote': ' '.join(notes) if notes else None,
    'truncated': truncated,
  }
  if allow_release_ref:
    out.update(corrections=audit, audit_count=len(audit))
    if coordination is not None:
      coordination['corrected_count'] = corrected_count
  if audit or any(s.get('correction') for s in raw_turns):
    out['stage_elapsed_sec'] = {stage: lane_union({stage}) for stage in dict.fromkeys(ln['stage'] for ln in lanes)}
  if coordination is not None:
    out['coordination'] = coordination
  return out


def _coordinator_ids(c, task_meta):
  """Who coordinates rather than does the work: the project's PM, every Consul, the Owner."""
  ids = set()
  row = c.execute('SELECT pm_principal_id FROM projects WHERE id=?', (task_meta.get('project_id'),)).fetchone()
  if row is not None and row[0] is not None:
    ids.add(row[0])
  for r in c.execute("SELECT id FROM principals WHERE kind='owner' OR role='consul'"):
    ids.add(r[0])
  return ids


def _lead_ids(c, task_meta):
  """Who logs what teammates reply: the task's leader, every Consul, the Owner. The project's PM is not one of them."""
  return {r[0] for r in c.execute(
    "SELECT id FROM principals WHERE kind='owner' OR role='consul' UNION "
    'SELECT leader_principal_id FROM tasks WHERE id=? AND leader_principal_id IS NOT NULL', (task_meta['id'],))}


def _history_people(c, task_id):
  """{row id: (poster, named workers)} as stored. The entries of a guest leave out people that guest cannot see."""
  out = {}
  for r in c.execute('SELECT id, actor_principal_id, worker_ids FROM task_history WHERE task_id=?', (task_id,)):
    ids = loads(r['worker_ids'])
    ids = [i for i in ids if type(i) is int] if isinstance(ids, list) else []
    out[r['id']] = (r['actor_principal_id'], ids or [i for i in (r['actor_principal_id'],) if i is not None])
  return out


def load_gantt_timeline(
  c,
  task_meta,
  origin,
  entries,
  metrics,
  now,
  *,
  conversation_id,
  viewer_scope,
  cache_ns=None,
  person_transform=None,
  visible_people_ids=None,
  allow_release_ref=True,
  allow_worker_meta=True,
  include_ci=False,
  turn_sink=None,
):
  """Load task-chat deliveries/attempts from SQLite (with 30s closed cache) and compute Gantt.

  include_ci says the viewer may read this task's CI runs (the Owner, or a member of the project); a guest never does.
  Without it CI plays no part at all, not even in whether the task counts as a software task.
  """
  now_ts = float(now)
  max_history_id = entries[-1]['id'] if entries else 0
  cache_key = None
  coordinator_ids = _coordinator_ids(c, task_meta)
  lead_ids = _lead_ids(c, task_meta)
  ci_sig = None
  if include_ci:
    ci_sig = tuple(c.execute('SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(updated_at), 0) FROM ci_runs WHERE task_id=?',
                             (task_meta['id'],)).fetchone())
  corrections = []
  if conversation_id is not None:
    corrections = c.execute('SELECT * FROM task_gantt_corrections WHERE task_id=? ORDER BY id',
                            (task_meta['id'],)).fetchall()
  entry_pids = {r[k] for r in corrections for k in ('actor_id', 'corrected_by')} if allow_release_ref else set()
  for e in entries or ():
    act = e.get('actor')
    if act and act.get('id') is not None:
      entry_pids.add(int(act['id']))
    for w in (e.get('workers') or ()):
      if w and w.get('id') is not None:
        entry_pids.add(int(w['id']))

  def _fetch_principals_map(pid_set):
    if not pid_set:
      return {}
    pph = ','.join('?' * len(pid_set))
    prows = c.execute(
      f'SELECT p.id, p.kind, p.handle, p.display_name, p.avatar, p.status, p.role, '
      f'COALESCE(pr.provider, pl.provider) AS presence_provider, '
      f'pr.status AS presence_status, '
      f'amc.confirmed_model, amc.confirmed_effort, '
      f'amc.applied_model, amc.applied_effort '
      f'FROM principals p '
      f'LEFT JOIN presence pr ON pr.principal_id=p.id '
      f'LEFT JOIN pools pl ON pl.id=p.pool_id '
      f'LEFT JOIN agent_model_config amc ON amc.principal_id=p.id '
      f'WHERE p.id IN ({pph}) ORDER BY p.id ASC',
      tuple(sorted(pid_set)),
    ).fetchall()
    return {pr['id']: dict(pr) for pr in prows}

  if conversation_id is None:
    msg_rows = ()
    deliv_rows = ()
    att_rows = ()
    prog_rows = ()
    rx_rows = ()
    principals = _fetch_principals_map(entry_pids)
    msg_truncated = False
    sig_msg = 0
    sig_deliv = (0, 0, 0, 0, 0, 0)
    sig_prog = (0, 0)
    sig_rx = 0
    has_active_live = False
  else:
    sig_msg = c.execute(
      'SELECT COALESCE(MAX(id), 0) FROM messages WHERE conversation_id=? AND comment_thread_id IS NULL',
      (conversation_id,),
    ).fetchone()[0]
    sig_deliv = c.execute(
      'SELECT COUNT(*), COALESCE(MAX(d.id), 0), '
      "SUM(CASE WHEN d.state='claimed' THEN 1 ELSE 0 END), "
      'COALESCE(MAX(d.delivered_at), 0), COALESCE(MAX(d.failed_at), 0), COALESCE(MAX(d.cancelled_at), 0) '
      'FROM message_deliveries d JOIN messages m ON m.id=d.message_id '
      'WHERE m.conversation_id=? AND m.comment_thread_id IS NULL',
      (conversation_id,),
    ).fetchone()
    sig_prog = c.execute(
      "SELECT SUM(CASE WHEN dp.phase != 'done' THEN 1 ELSE 0 END), COALESCE(MAX(dp.updated_at), 0) "
      'FROM delivery_progress dp JOIN messages m ON m.id=dp.message_id '
      'WHERE m.conversation_id=? AND m.comment_thread_id IS NULL',
      (conversation_id,),
    ).fetchone()
    sig_rx = c.execute(
      'SELECT COALESCE(MAX(r.created_at), 0) FROM reactions r JOIN messages m ON m.id=r.message_id '
      'WHERE m.conversation_id=? AND m.comment_thread_id IS NULL',
      (conversation_id,),
    ).fetchone()[0]
    has_active_live = bool((sig_deliv[2] or 0) > 0 or (sig_prog[0] or 0) > 0)

  if cache_ns is not None and turn_sink is None and not has_active_live:
    sig_pids = set(entry_pids)
    if origin and origin.get('actor') and origin['actor'].get('id') is not None:
      sig_pids.add(int(origin['actor']['id']))
    if conversation_id is not None:
      cm_rows = c.execute(
        'SELECT principal_id FROM conversation_members WHERE conversation_id=?',
        (conversation_id,),
      ).fetchall()
      for cm in cm_rows:
        if cm[0] is not None:
          sig_pids.add(int(cm[0]))
      msg_pids = c.execute(
        'SELECT DISTINCT sender_id FROM messages WHERE conversation_id=? AND comment_thread_id IS NULL AND sender_id IS NOT NULL '
        'UNION SELECT DISTINCT recipient_id FROM messages WHERE conversation_id=? AND comment_thread_id IS NULL AND recipient_id IS NOT NULL',
        (conversation_id, conversation_id),
      ).fetchall()
      for mp in msg_pids:
        if mp[0] is not None:
          sig_pids.add(int(mp[0]))
    if visible_people_ids is not None:
      sig_pids |= {int(i) for i in visible_people_ids if i is not None}
    person_sig = ()
    if sig_pids:
      sig_map = _fetch_principals_map(sig_pids)
      if allow_worker_meta:
        person_sig = tuple(
          (pid, sig_map[pid].get('display_name'), sig_map[pid].get('handle'),
           sig_map[pid].get('status'), sig_map[pid].get('role'), sig_map[pid].get('avatar'),
           *_extract_worker_meta(sig_map[pid]))
          for pid in sorted(sig_map)
        )
      else:
        person_sig = tuple(
          (pid, sig_map[pid].get('display_name'), sig_map[pid].get('handle'),
           sig_map[pid].get('status'), sig_map[pid].get('avatar'))
          for pid in sorted(sig_map)
        )
    origin_sig = (
      (origin.get('message_id'), origin.get('conversation_id'), origin.get('created_at'))
      if isinstance(origin, dict) else None
    )
    entry_ref_sig = tuple((e.get('id'), e.get('source_message_id')) for e in (entries or ()))
    vis_sig = tuple(sorted(visible_people_ids)) if visible_people_ids is not None else None
    cache_key = (
      GANTT_SCHEMA_VERSION,
      cache_ns,
      task_meta['id'],
      conversation_id,
      viewer_scope,
      task_meta.get('updated_at'),
      task_meta.get('kind'),
      task_meta.get('status'),
      task_meta.get('title'),
      task_meta.get('project_name'),
      task_meta.get('origin_message_id'),
      origin_sig,
      entry_ref_sig,
      sig_msg,
      max_history_id,
      len(entries),
      tuple(sig_deliv),
      sig_prog[1],
      sig_rx,
      vis_sig,
      person_sig,
      ci_sig,
      (len(corrections), corrections[-1]['id'] if corrections else 0),
      tuple(sorted(coordinator_ids)),
      tuple(sorted(lead_ids)),
    )
    with _GANTT_CACHE_LOCK:
      cached = _GANTT_CACHE.get(cache_key)
      if cached is not None:
        cached_at, cached_live, cached_val = cached
        if not cached_live and (now_ts - cached_at) < GANTT_CACHE_TTL_SEC:
          return copy.deepcopy(cached_val)

  if conversation_id is not None:
    raw_msgs = c.execute(
      'SELECT id, sender_id, recipient_id, body, reply_to_id, created_at '
      'FROM messages WHERE conversation_id=? AND comment_thread_id IS NULL '
      'ORDER BY id DESC LIMIT ?',
      (conversation_id, GANTT_MAX_MESSAGES + 1),
    ).fetchall()
    msg_truncated = len(raw_msgs) > GANTT_MAX_MESSAGES
    msg_rows = list(reversed(raw_msgs[:GANTT_MAX_MESSAGES]))

    if msg_rows:
      mids = tuple(r['id'] for r in msg_rows)
      ph = ','.join('?' * len(mids))
      deliv_rows = c.execute(
        f'SELECT id, message_id, recipient_id, state, created_at, delivered_at, failed_at, cancelled_at '
        f'FROM message_deliveries WHERE message_id IN ({ph})',
        mids,
      ).fetchall()
      att_rows = c.execute(
        f'SELECT id, message_id, claimed_at, outcome, outcome_at, recipient_id, delivery_id '
        f'FROM delivery_attempts WHERE message_id IN ({ph}) ORDER BY id ASC',
        mids,
      ).fetchall()
      prog_rows = c.execute(
        f'SELECT message_id, recipient_id, phase, updated_at '
        f'FROM delivery_progress WHERE message_id IN ({ph})',
        mids,
      ).fetchall()
      rx_rows = c.execute(
        f'SELECT message_id, reactor_id, emoji, created_at '
        f'FROM reactions WHERE message_id IN ({ph}) ORDER BY created_at ASC',
        mids,
      ).fetchall()
      pids = set(entry_pids)
      for r in msg_rows:
        if r['sender_id'] is not None:
          pids.add(r['sender_id'])
        if r['recipient_id'] is not None:
          pids.add(r['recipient_id'])
      for r in deliv_rows:
        if r['recipient_id'] is not None:
          pids.add(r['recipient_id'])
      principals = _fetch_principals_map(pids)
    else:
      deliv_rows = ()
      att_rows = ()
      prog_rows = ()
      rx_rows = ()
      principals = _fetch_principals_map(entry_pids)

  ci_rows = [dict(r) for r in c.execute(
    'SELECT id, state, started_at, finished_at FROM ci_runs WHERE task_id=? ORDER BY id DESC LIMIT ?',
    (task_meta['id'], GANTT_CI_MAX_RUNS * 2))] if include_ci else []
  gantt = compute_gantt_timeline(
    task_meta,
    origin,
    entries,
    metrics,
    now_ts,
    ci_runs=ci_rows,
    coordinator_ids=coordinator_ids,
    lead_ids=lead_ids,
    history_people=_history_people(c, task_meta['id']),
    corrections=corrections,
    turn_sink=turn_sink,
    messages=msg_rows,
    deliveries=deliv_rows,
    attempts=att_rows,
    progress=prog_rows,
    reactions=rx_rows,
    principals=principals,
    msg_truncated=msg_truncated,
    person_transform=person_transform,
    visible_people_ids=visible_people_ids,
    allow_release_ref=allow_release_ref,
    allow_worker_meta=allow_worker_meta,
  )

  has_live_span = any(sp.get('live') for ln in gantt['lanes'] for sp in ln['spans'])
  if cache_key is not None and not has_active_live and not has_live_span:
    with _GANTT_CACHE_LOCK:
      if len(_GANTT_CACHE) >= _GANTT_CACHE_MAX:
        oldest_key = next(iter(_GANTT_CACHE))
        _GANTT_CACHE.pop(oldest_key, None)
      _GANTT_CACHE[cache_key] = (now_ts, False, copy.deepcopy(gantt))
  return gantt

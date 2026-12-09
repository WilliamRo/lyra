"""Structured task execution timeline validation, inference, and audit metrics."""

import copy
from datetime import datetime, timezone
import json
import re
import threading

from .events import ApiError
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


def validate_message_ref(c, app, caller, admin, value, field='source_message_id', *, allow_read_all=True):
  if value is None:
    return None
  if type(value) is not int or not 0 < value < 2**63:
    raise ApiError(422, 'bad_' + field, f'{field} must be a positive integer')
  row = c.execute(
    'SELECT m.id, m.conversation_id, cv.kind FROM messages m '
    'JOIN conversations cv ON cv.id=m.conversation_id WHERE m.id=?',
    (value,),
  ).fetchone()
  if not row:
    raise ApiError(404, 'no_message', 'unknown message')
  if row['kind'] == 'human_dm':
    if caller['kind'] == 'agent' or not app._can_chat(c, row['conversation_id'], caller):
      raise ApiError(403, 'not_member', 'message is outside your conversations')
  elif not ((allow_read_all and can_read_all(caller, admin)) or app._can_chat(c, row['conversation_id'], caller)):
    raise ApiError(403, 'not_member', 'message is outside your conversations')
  return row['id']


def _validate_attachment_ref(c, app, caller, admin, aid):
  row = c.execute(
    'SELECT a.id, a.uploader_id, m.conversation_id, cv.kind AS conversation_kind '
    'FROM attachments a '
    'LEFT JOIN message_attachments ma ON ma.attachment_id=a.id '
    'LEFT JOIN messages m ON m.id=ma.message_id '
    'LEFT JOIN conversations cv ON cv.id=m.conversation_id '
    'WHERE a.id=?',
    (aid,),
  ).fetchone()
  if not row:
    raise ApiError(404, 'no_attachment', 'unknown attachment')
  cid = row['conversation_id']
  if cid is None:
    allowed = row['uploader_id'] == caller['id']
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

GANTT_SCHEMA_VERSION = 2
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

GANTT_LANE_ORDER = ('intake', 'spec', 'build', 'review', 'qa', 'release', 'blocked')
GANTT_CREATION_STAGES = frozenset({'intake', 'spec', 'build'})
GANTT_REVIEW_STAGES = frozenset({'review', 'qa'})
GANTT_STAGE_TO_LANE = {
  'request': 'intake',
  'kickoff': 'intake',
  'spec': 'spec',
  'build': 'build',
  'rework': 'build',
  'review': 'review',
  'qa': 'qa',
  'release': 'release',
  'blocked': 'blocked',
}
GANTT_STATUS_TO_LANE = {
  'open': 'intake',
  'proposed': 'spec',
  'todo': 'spec',
  'planning': 'spec',
  'in_progress': 'build',
  'in_review': 'review',
  'blocked': 'blocked',
  'done': 'release',
  'cancelled': 'blocked',
}
GANTT_LANE_LABELS = {
  'intake': 'Intake',
  'spec': 'Spec',
  'build': 'Build',
  'review': 'Code review',
  'qa': 'QA',
  'release': 'Release',
  'blocked': 'Blocked',
  'other': 'Other',
}
GANTT_VIEW_PRESETS = {
  'coding': {
    'stage_labels': dict(GANTT_LANE_LABELS),
    'creation_kpi_label': 'Build time',
    'review_kpi_label': 'Review time',
    'deploy_kpi_label': 'Deploy time',
    'done_badge': 'Done',
    'done_marker': 'Done',
  },
  'writing': {
    'stage_labels': {
      'intake': 'Topic',
      'spec': 'Outline',
      'build': 'Draft',
      'review': 'Peer review',
      'qa': 'Verify',
      'release': 'Submit',
      'blocked': 'Blocked',
      'other': 'Notes',
    },
    'creation_kpi_label': 'Draft time',
    'review_kpi_label': 'Review time',
    'deploy_kpi_label': 'Submission',
    'done_badge': 'Done',
    'done_marker': 'Done',
  },
  'slides': {
    'stage_labels': {
      'intake': 'Brief',
      'spec': 'Outline',
      'build': 'Authoring',
      'review': 'Review',
      'qa': 'Polish',
      'release': 'Publish',
      'blocked': 'Blocked',
      'other': 'Notes',
    },
    'creation_kpi_label': 'Authoring time',
    'review_kpi_label': 'Review time',
    'deploy_kpi_label': 'Publish time',
    'done_badge': 'Done',
    'done_marker': 'Done',
  },
  'study': {
    'stage_labels': {
      'intake': 'Question',
      'spec': 'Plan',
      'build': 'Research',
      'review': 'Critique',
      'qa': 'Check',
      'release': 'Synthesis',
      'blocked': 'Blocked',
      'other': 'Notes',
    },
    'creation_kpi_label': 'Research time',
    'review_kpi_label': 'Review time',
    'deploy_kpi_label': 'Finalize',
    'done_badge': 'Done',
    'done_marker': 'Done',
  },
  'ops': {
    'stage_labels': {
      'intake': 'Intake',
      'spec': 'Runbook',
      'build': 'Execute',
      'review': 'Peer check',
      'qa': 'Verify',
      'release': 'Cutover',
      'blocked': 'Blocked',
      'other': 'Other',
    },
    'creation_kpi_label': 'Execution time',
    'review_kpi_label': 'Verify time',
    'deploy_kpi_label': 'Cutover time',
    'done_badge': 'Done',
    'done_marker': 'Done',
  },
  'generic': {
    'stage_labels': {
      'intake': 'Intake',
      'spec': 'Plan',
      'build': 'Work',
      'review': 'Review',
      'qa': 'Check',
      'release': 'Finish',
      'blocked': 'Blocked',
      'other': 'Other',
    },
    'creation_kpi_label': 'Work time',
    'review_kpi_label': 'Review time',
    'deploy_kpi_label': 'Finish time',
    'done_badge': 'Done',
    'done_marker': 'Done',
  },
}
_RE_PRESET_SLIDES = re.compile(
  r'\b(?:slides?|deck|hpt|pptx|keynote|presentation|lecture\s+notes|courseware)\b',
  re.I,
)
_RE_PRESET_WRITING = re.compile(
  r'\b(?:papers?|manuscripts?|articles?|literature\s+reviews?|systematic\s+reviews?|'
  r'meta-?analys[ei]s|rebuttals?|arxiv|latex|thesis|dissertations?|whitepapers?|citations?|bibliograph(?:y|ies))\b',
  re.I,
)
_RE_PRESET_STUDY = re.compile(
  r'\b(?:deep\s+research|surveys?|study|curricul(?:um|a)|syllabus|reading\s+notes|literature\s+search)\b',
  re.I,
)
_RE_PRESET_OPS = re.compile(
  r'\b(?:infra|dns|ssl|tls|nginx|systemd|backups?|restores?|runbooks?|incidents?|'
  r'outages?|docker|kubernetes|firewall|bastion|certs?|certificates?)\b',
  re.I,
)
_RE_PRESET_CODING = re.compile(
  r'\b(?:code\s+review|cr\s+(?:pass|hold)|pull\s+requests?|commits?|branch(?:es)?|refactor(?:ing)?|'
  r'bugs?|adapters?|endpoints?|apis?|gantt|css|javascript|python|sql|legatus|connectors?|frontend|backend|'
  r'e2e|unit\s+tests?|server\s+qa|browser\s+qa|phone\s+qa)\b',
  re.I,
)
_GANTT_STATUS_BADGES = {
  'open': ('muted', 'Open'),
  'planning': ('muted', 'Planning'),
  'in_progress': ('active', 'In progress'),
  'in_review': ('review', 'In review'),
  'blocked': ('bad', 'Blocked'),
  'done': ('done', 'Done'),
  'cancelled': ('muted', 'Cancelled'),
}

# Closed verdict/stage patterns matched strictly on reply text when no explicit task_history row exists.
_RE_CHANGES_REQ = re.compile(
  r'(?:\*\*CHANGES[\s_]+REQUESTED\*\*|\bVerdict\s*:\s*CHANGES[\s_]+REQUESTED\b|(?-i:\bCHANGES[\s_]+REQUESTED\b))',
  re.I,
)
_RE_ROLLED_BACK = re.compile(
  r'(?:\*\*ROLLED[\s_]+BACK\*\*|\bVerdict\s*:\s*ROLLED[\s_]+BACK\b|(?-i:\bROLLED[\s_]+BACK\b))',
  re.I,
)
_RE_HOLD = re.compile(
  r'(?:\*\*HOLD\*\*|\bVerdict\s*:\s*HOLD\b|\b(?:CR|QA)\s+HOLD\b|(?-i:\bHOLD\b)(?:\s*[:—\-*]|$))',
  re.I | re.M,
)
_RE_FAIL = re.compile(
  r'(?:\*\*FAIL(?:ED)?\*\*|\bVerdict\s*:\s*FAIL(?:ED)?\b|\bQA\s+FAIL(?:ED)?\b|(?-i:\bFAIL(?:ED)?\b)(?:\s*[:—\-*]|$))',
  re.I | re.M,
)
_RE_BLOCKED = re.compile(
  r'(?:\*\*BLOCKED\*\*|\bVerdict\s*:\s*BLOCKED\b|(?-i:\bBLOCKED\b)(?:\s*[:—\-*]|$))',
  re.I | re.M,
)
_RE_PASS = re.compile(
  r'(?:\*\*(?:PASS(?:ED)?|APPROVED|GO-?AHEAD)\*\*|'
  r'\bVerdict\s*:\s*(?:PASS(?:ED)?|APPROVED|GO-?AHEAD)\b|'
  r'(?-i:\b(?:CR\s+PASS|QA\s+PASS|GO-?AHEAD|APPROVED|PASS(?:ED)?)\b))',
  re.I,
)
_RE_CUE_QA = re.compile(
  r'\b(?:server\s+qa|browser\s+qa|phone\s+qa|e2e\s+qa|live\s+qa|qa\s+(?:pass|hold|fail|sign-?off|gate))\b',
  re.I,
)
_RE_CUE_RELEASE = re.compile(r'\b(?:release\s+gate|deploy(?:ed)?|live\s+tag|shipped)\b', re.I)
_RE_CUE_REVIEW = re.compile(
  r'\b(?:code\s+review|cr\s+(?:pass|hold)|changes[\s_]+requested|review\s+(?:pass|hold)|'
  r'verdict\s*:\s*(?:pass(?:ed)?|hold|approved|changes[\s_]+requested))\b',
  re.I,
)
_RE_CUE_SPEC = re.compile(
  r'\b(?:mock-?ups?|locked\s+build\s+spec|plan\s+(?:pass|review)|go-?ahead|spec\s+(?:pass|ready|frozen|locked))\b',
  re.I,
)
_RE_CUE_PHONE_QA = re.compile(r'\bphone\s+qa\b|\b390\s*px\b', re.I)
_RE_CUE_BROWSER_QA = re.compile(r'\bbrowser\s+qa\b|\be2e\b', re.I)
_RE_CUE_SERVER_QA = re.compile(r'\bserver\s+qa\b', re.I)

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


def _infer_stage_verdict_from_text(body):
  if not body or not isinstance(body, str):
    return None, None
  stage_cue = None
  if _RE_CUE_QA.search(body):
    stage_cue = 'qa'
  elif _RE_CUE_RELEASE.search(body):
    stage_cue = 'release'
  elif _RE_CUE_REVIEW.search(body):
    stage_cue = 'review'
  elif _RE_CUE_SPEC.search(body):
    stage_cue = 'spec'

  verdict = None
  if _RE_ROLLED_BACK.search(body):
    verdict = 'rolled_back'
  elif _RE_CHANGES_REQ.search(body):
    verdict = 'changes_requested'
    stage_cue = stage_cue or 'review'
  elif _RE_BLOCKED.search(body):
    verdict = 'blocked'
    stage_cue = 'blocked'
  elif _RE_FAIL.search(body):
    verdict = 'failed'
    stage_cue = stage_cue or 'qa'
  elif _RE_HOLD.search(body):
    verdict = 'failed' if stage_cue == 'qa' else 'changes_requested'
    stage_cue = stage_cue or 'review'
  elif _RE_PASS.search(body):
    verdict = 'passed' if stage_cue == 'qa' else 'approved'
  return stage_cue, verdict


def _detect_timeline_view(task, entries, spans_source, has_release):
  # Hard evidence of shipping code wins. A bare qa/release stage is only a weak coding hint: a manuscript
  # or a lecture deck can also be checked and delivered, so the domain cues in the text come first.
  if has_release:
    return 'coding'
  for e in entries or ():
    if e.get('verdict') == 'shipped':
      return 'coding'
    art = e.get('artifact_refs')
    if isinstance(art, dict) and any(art.get(k) for k in ('commit', 'branch', 'tag')):
      return 'coding'
  parts = [str((task or {}).get('title') or ''), str((task or {}).get('project_name') or '')]
  for e in entries or ():
    if e.get('summary'):
      parts.append(str(e['summary']))
  for s in spans_source or ():
    if s.get('msg_body'):
      parts.append(str(s['msg_body'])[:200])
  blob = ' '.join(parts)
  if _RE_PRESET_SLIDES.search(blob):
    return 'slides'
  if _RE_PRESET_WRITING.search(blob):
    return 'writing'
  if _RE_PRESET_STUDY.search(blob):
    return 'study'
  if _RE_PRESET_OPS.search(blob):
    return 'ops'
  if _RE_PRESET_CODING.search(blob):
    return 'coding'
  weak = any(e.get('stage') in ('qa', 'release') for e in entries or ()) \
    or any(s.get('stage') in ('qa', 'release') for s in spans_source or ())
  return 'coding' if weak else 'generic'


def _fold_threshold_sec(span_sec):
  span = max(0.0, float(span_sec or 0.0))
  for limit, thresh in GANTT_FOLD_THRESHOLDS:
    if span <= limit:
      return thresh
  return GANTT_FOLD_LONG_SEC


def _choose_bar_label(lane_stage, raw_stage, verdict, idx_in_lane, seen_hold_before, msg_body='', preset_key='coding'):
  if preset_key != 'coding':
    preset = GANTT_VIEW_PRESETS.get(preset_key, GANTT_VIEW_PRESETS['generic'])
    slabels = preset['stage_labels']
    if lane_stage == 'intake':
      first = slabels.get('intake', 'Intake')
      return (first, slabels.get('spec', 'Plan'), 'Triage')[min(idx_in_lane, 2)]
    if lane_stage == 'spec':
      if verdict in ('approved', 'passed'):
        return 'Approved'
      lbl = slabels.get('spec', 'Plan')
      return lbl if idx_in_lane == 0 else f'{lbl} v{idx_in_lane + 1}'
    if lane_stage == 'build':
      lbl = slabels.get('build', 'Work')
      if raw_stage == 'rework' or seen_hold_before:
        return 'Revision' if idx_in_lane == 0 else f'Rev v{idx_in_lane + 1}'
      return lbl if idx_in_lane == 0 else f'{lbl} v{idx_in_lane + 1}'
    if lane_stage == 'review':
      if verdict in ('changes_requested', 'failed'):
        return 'Hold'
      if verdict in ('approved', 'passed'):
        return 'Pass'
      lbl = slabels.get('review', 'Review')
      return lbl if idx_in_lane == 0 else f'{lbl} v{idx_in_lane + 1}'
    if lane_stage == 'qa':
      if verdict == 'failed':
        return 'Hold'
      if verdict == 'passed':
        return 'Pass'
      lbl = slabels.get('qa', 'Check')
      return lbl if idx_in_lane == 0 else f'{lbl} v{idx_in_lane + 1}'
    if lane_stage == 'release':
      lbl = slabels.get('release', 'Finish')
      return lbl if idx_in_lane == 0 else f'{lbl} v{idx_in_lane + 1}'
    if lane_stage == 'blocked':
      return 'Blocked' if idx_in_lane == 0 else f'Blocked v{idx_in_lane + 1}'
    return slabels.get('other', 'Work')

  if lane_stage == 'intake':
    return ('Kickoff', 'Scope', 'Triage')[min(idx_in_lane, 2)]
  if lane_stage == 'spec':
    if verdict in ('approved', 'passed'):
      return 'Go-ahead'
    return 'Spec' if idx_in_lane == 0 else f'Spec v{idx_in_lane + 1}'
  if lane_stage == 'build':
    if raw_stage == 'rework' or seen_hold_before:
      return 'Fix' if idx_in_lane == 0 else f'Fix v{idx_in_lane + 1}'
    return f'v{idx_in_lane + 1}'
  if lane_stage == 'review':
    if verdict in ('changes_requested', 'failed'):
      return 'Hold'
    if verdict in ('approved', 'passed'):
      return 'Pass'
    return 'Review' if idx_in_lane == 0 else f'CR v{idx_in_lane + 1}'
  if lane_stage == 'qa':
    if verdict == 'failed':
      return 'QA Hold'
    if verdict == 'passed':
      return 'QA Pass'
    if _RE_CUE_PHONE_QA.search(msg_body or ''):
      return 'Phone QA'
    if _RE_CUE_BROWSER_QA.search(msg_body or ''):
      return 'Browser QA'
    if _RE_CUE_SERVER_QA.search(msg_body or '') or idx_in_lane == 0:
      return 'Server QA'
    return f'QA v{idx_in_lane + 1}'
  if lane_stage == 'release':
    return 'Gate' if idx_in_lane == 0 and verdict != 'shipped' else 'Deploy'
  if lane_stage == 'blocked':
    return 'Blocked' if idx_in_lane == 0 else f'Blocked v{idx_in_lane + 1}'
  return 'Work'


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


def _extract_release_ref(entries):
  for e in entries:
    if e.get('verdict') != 'shipped' and e.get('stage') != 'release':
      continue
    art = e.get('artifact_refs')
    if not isinstance(art, dict):
      continue
    if art.get('tag'):
      return str(art['tag'])[:24]
    if art.get('commit'):
      return str(art['commit'])[:7]
  return None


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
):
  """Compute structured Gantt lanes, spans, markers, idle folds, and KPIs."""
  now_ts = float(now)
  ordered_entries = list(entries or ())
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

  # Owner top-level task-chat messages become circle dots on Intake.
  owner_dots = []
  owner_actor = None
  for m in msg_list:
    sender = p_map.get(m.get('sender_id'))
    if sender and sender.get('kind') == 'owner' and m.get('created_at') is not None:
      owner_dots.append({'at': float(m['created_at']), 'mid': m['id']})
      if owner_actor is None:
        owner_actor = resolve_person(sender['id'])

  # Pre-index history entries for Tier 1 stage attribution and status walk.
  entry_by_src_mid = {}
  actor_explicit_counts = {}
  status_events = []
  for e in ordered_entries:
    src_mid = e.get('source_message_id')
    if src_mid is not None:
      entry_by_src_mid.setdefault(src_mid, []).append(e)
    st = e.get('stage')
    lane_st = GANTT_STAGE_TO_LANE.get(st) if st else None
    if lane_st:
      actor_ids = [w['id'] for w in (e.get('workers') or ()) if w and w.get('id') is not None]
      if not actor_ids and e.get('actor') and e['actor'].get('id') is not None:
        actor_ids.append(e['actor']['id'])
      for aid in dict.fromkeys(actor_ids):
        actor_explicit_counts.setdefault(aid, {})
        actor_explicit_counts[aid][lane_st] = actor_explicit_counts[aid].get(lane_st, 0) + 1
    if e.get('created_at') is not None and e.get('status'):
      status_events.append((float(e['created_at']), e['status']))
  status_events.sort(key=lambda pair: pair[0])

  # Index deliveries, attempts, progress, reactions.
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

  # First pass over deliveries: compute start timestamp and sort per recipient for next-claim upper bound.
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
    deliv_records.append({
      'd': dd,
      'mid': mid,
      'rid': rid,
      'start': start,
      'wait_start': wait_start,
      'created_at': created_at,
    })

  deliv_records.sort(key=lambda r: (r['rid'], r['start'], r['mid']))
  next_claim_by_idx = {}
  by_rid = {}
  for idx, rec in enumerate(deliv_records):
    by_rid.setdefault(rec['rid'], []).append(idx)
  for idx_list in by_rid.values():
    for pos, idx in enumerate(idx_list):
      if pos + 1 < len(idx_list):
        next_claim_by_idx[idx] = deliv_records[idx_list[pos + 1]]['start']
      else:
        next_claim_by_idx[idx] = None

  terminal_task = (
    task.get('completed_at') is not None
    or task.get('status') in ('done', 'cancelled')
    or any(e.get('verdict') == 'shipped' for e in ordered_entries)
  )
  default_initial_status = status_events[0][1] if status_events else (task.get('status') or 'in_progress')

  used_reply_ids = set()
  raw_turns = []
  for idx, rec in enumerate(deliv_records):
    dd = rec['d']
    mid = rec['mid']
    rid = rec['rid']
    start = rec['start']
    next_claim = next_claim_by_idx[idx]
    min_reply_ts = (rec['created_at'] if rec['created_at'] is not None else start) - 5.0

    # End chain (#11608 final): reply -> progress done -> reaction -> fail/cancel -> now (never outcome_at).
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

    # 4-tier Stage & Verdict inference.
    raw_stage = None
    lane_stage = None
    verdict = None
    inferred = False

    # Tier 1: explicit task_history by source_message_id or same actor in [start, end + 60s].
    matched_entry = None
    if reply_msg is not None and reply_msg['id'] in entry_by_src_mid:
      cands = entry_by_src_mid[reply_msg['id']]
      matched_entry = next((e for e in cands if GANTT_STAGE_TO_LANE.get(e.get('stage'))), cands[0])
    if matched_entry is None:
      best_dt = None
      for e in ordered_entries:
        ets = float(e.get('created_at') or 0)
        if not (start <= ets <= end + 60.0):
          continue
        e_actor = (e.get('actor') or {}).get('id')
        w_ids = [w['id'] for w in (e.get('workers') or ()) if w]
        if rid in w_ids or (not w_ids and e_actor == rid):
          if GANTT_STAGE_TO_LANE.get(e.get('stage')) or e.get('verdict'):
            dt = abs(ets - end)
            if best_dt is None or dt < best_dt:
              best_dt = dt
              matched_entry = e
    if matched_entry is not None:
      if matched_entry.get('verdict'):
        verdict = matched_entry['verdict']
      if GANTT_STAGE_TO_LANE.get(matched_entry.get('stage')):
        raw_stage = matched_entry['stage']
        lane_stage = GANTT_STAGE_TO_LANE[raw_stage]

    # Tier 2: closed tokens in reply body.
    reply_body = (reply_msg or {}).get('body') or ''
    if lane_stage is None or verdict is None:
      cue_stage, cue_verdict = _infer_stage_verdict_from_text(reply_body)
      if verdict is None and cue_verdict is not None:
        verdict = cue_verdict
        inferred = True
      if lane_stage is None and cue_stage is not None:
        lane_stage = cue_stage
        raw_stage = cue_stage

    # Tier 3: actor's most-used explicit stage.
    if lane_stage is None and rid in actor_explicit_counts:
      counts = actor_explicit_counts[rid]
      best_stage = max(
        counts,
        key=lambda s: (counts[s], -GANTT_LANE_ORDER.index(s) if s in GANTT_LANE_ORDER else -99),
      )
      lane_stage = best_stage
      raw_stage = best_stage

    # Tier 4: task status at turn start.
    if lane_stage is None:
      st_at_start = _status_at_time(status_events, start, default_initial_status)
      lane_stage = GANTT_STATUS_TO_LANE.get(st_at_start, 'build')
      raw_stage = lane_stage

    raw_turns.append({
      'actor_id': rid,
      'stage': lane_stage,
      'raw_stage': raw_stage,
      'start': start,
      'end': max(start, end),
      'wait_start': rec['wait_start'],
      'verdict': verdict,
      'inferred': inferred,
      'live': live,
      'from_mid': mid,
      'to_mid': to_mid,
      'msg_body': reply_body,
    })

  # Merge consecutive turns by the same actor and stage < 90s apart when no verdict changes.
  merged_turns = []
  by_actor_turns = {}
  for t in sorted(raw_turns, key=lambda x: (x['actor_id'], x['start'], x['end'])):
    by_actor_turns.setdefault(t['actor_id'], []).append(t)
  for t_list in by_actor_turns.values():
    cur = None
    for t in t_list:
      if (
        cur is not None
        and cur['stage'] == t['stage']
        and (t['start'] - cur['end']) < GANTT_MERGE_GAP_SEC
        and cur['verdict'] == t['verdict']
      ):
        cur['end'] = max(cur['end'], t['end'])
        if t['to_mid'] is not None:
          cur['to_mid'] = t['to_mid']
        cur['live'] = cur['live'] or t['live']
        cur['inferred'] = cur['inferred'] and t['inferred']
        if t['raw_stage'] == 'rework':
          cur['raw_stage'] = 'rework'
        if not cur['msg_body'] and t['msg_body']:
          cur['msg_body'] = t['msg_body']
      else:
        if cur is not None:
          merged_turns.append(cur)
        cur = dict(t)
    if cur is not None:
      merged_turns.append(cur)
  merged_turns.sort(key=lambda x: (x['start'], x['end']))

  # History-only fallback when there are no agent turns from deliveries.
  if merged_turns:
    data_source = 'hybrid'
    spans_source = merged_turns
  elif ordered_entries:
    data_source = 'history_only'
    spans_source = []
    hist_candidates = [e for e in ordered_entries if GANTT_STAGE_TO_LANE.get(e.get('stage'))]
    if not hist_candidates:
      hist_candidates = ordered_entries
    hist_end_bound = float(task['completed_at']) if (terminal_task and task.get('completed_at') is not None) else (
      float(ordered_entries[-1]['created_at']) if (terminal_task and ordered_entries[-1].get('created_at') is not None) else now_ts
    )
    for idx, e in enumerate(hist_candidates):
      st = GANTT_STAGE_TO_LANE.get(e.get('stage')) or GANTT_STATUS_TO_LANE.get(e.get('status') or task.get('status'), 'build')
      s_ts = float(e.get('created_at') or task.get('created_at') or now_ts)
      nxt_ts = float(hist_candidates[idx + 1]['created_at']) if idx + 1 < len(hist_candidates) else max(s_ts, hist_end_bound)
      e_ts = max(s_ts, nxt_ts)
      workers = e.get('workers') or ()
      actor_obj = (workers[0] if workers else e.get('actor')) or {}
      actor_id = actor_obj.get('id')
      if actor_id is not None and actor_id not in p_map:
        p_map[actor_id] = _clean_principal(actor_obj, allow_worker_meta=allow_worker_meta)
      src_mid = e.get('source_message_id')
      spans_source.append({
        'actor_id': actor_id,
        'stage': st,
        'raw_stage': e.get('stage') or st,
        'start': s_ts,
        'end': e_ts,
        'wait_start': None,
        'verdict': e.get('verdict'),
        'inferred': False,
        'live': False,
        'from_mid': src_mid,
        'to_mid': src_mid,
        'msg_body': '',
      })
  else:
    data_source = 'empty'
    spans_source = []

  # Window & marker anchor timestamps.
  origin_ts = float(origin['created_at']) if origin and origin.get('created_at') is not None else None
  task_created = float(task.get('created_at') or 0)
  if origin_ts is not None and origin_ts > 0 and (task_created <= 0 or origin_ts < task_created):
    open_ts = origin_ts
  elif task_created > 0:
    open_ts = task_created
  else:
    all_ts = [s['start'] for s in spans_source] + [d['at'] for d in owner_dots]
    open_ts = min(all_ts) if all_ts else now_ts

  live_entry = next((e for e in ordered_entries if e.get('verdict') == 'shipped'), None)
  is_shipped = bool(live_entry) or task.get('status') == 'done'
  if live_entry and live_entry.get('created_at') is not None:
    live_ts = float(live_entry['created_at'])
  elif is_shipped and task.get('completed_at') is not None:
    live_ts = float(task['completed_at'])
  elif is_shipped:
    live_ts = float(task.get('updated_at') or now_ts)
  else:
    live_ts = None

  gate_candidates = [s['start'] for s in spans_source if s['stage'] == 'release']
  gate_candidates.extend(
    float(e['created_at']) for e in ordered_entries
    if e.get('stage') == 'release' and e.get('created_at') is not None
  )
  gate_ts = min(gate_candidates) if gate_candidates else None

  # Group spans into fixed-order lanes; split a stage per-person ONLY when two people overlap in it.
  seen_hold_ts = None
  for s in spans_source:
    if s.get('verdict') in ('changes_requested', 'failed'):
      seen_hold_ts = s['start'] if seen_hold_ts is None else min(seen_hold_ts, s['start'])
  for e in ordered_entries:
    if e.get('verdict') in ('changes_requested', 'failed') and e.get('created_at') is not None:
      ets = float(e['created_at'])
      seen_hold_ts = ets if seen_hold_ts is None else min(seen_hold_ts, ets)

  raw_lanes = []
  for stage in GANTT_LANE_ORDER:
    st_spans = [s for s in spans_source if s['stage'] == stage]
    st_dots = owner_dots if (stage == 'intake' and spans_source) else []
    if stage == 'blocked' and not st_spans:
      continue
    if not st_spans and not st_dots:
      continue

    # Overlap check between distinct actors in the same stage.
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
      actor_groups = {}
      for s in st_spans:
        actor_groups.setdefault(s['actor_id'], []).append(s)
      sorted_groups = sorted(actor_groups.items(), key=lambda kv: (kv[1][0]['start'], str(kv[0])))
      for idx_g, (aid, grp) in enumerate(sorted_groups):
        person = resolve_person(aid)
        raw_lanes.append({
          'stage': stage,
          'people': [person] if person is not None else [],
          'spans': grp,
          'dots': st_dots if idx_g == 0 else [],
        })
    else:
      seen_aids = []
      for s in st_spans:
        aid = s['actor_id']
        if aid is not None and aid not in seen_aids:
          seen_aids.append(aid)
      ppl = [resolve_person(aid) for aid in seen_aids]
      ppl = [p for p in ppl if p is not None]
      if st_dots and owner_actor is not None and all(p.get('id') != owner_actor.get('id') for p in ppl):
        ppl.append(owner_actor)
      raw_lanes.append({
        'stage': stage,
        'people': ppl,
        'spans': st_spans,
        'dots': st_dots,
      })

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

  rel_ref = _extract_release_ref(ordered_entries) if allow_release_ref else None
  raw_rel_ref = _extract_release_ref(ordered_entries)
  # A release-stage entry is not proof of a code shipment (a manuscript is also "submitted"). Only a shipped
  # verdict or a release ref decides the domain; a bare release stage counts as a release only for coding.
  release_evidence = bool(live_entry) or bool(raw_rel_ref)
  is_done = bool(live_entry) or task.get('status') == 'done'
  preset_key = _detect_timeline_view(task, ordered_entries, spans_source, release_evidence)
  has_release = release_evidence or (gate_ts is not None and preset_key == 'coding')
  preset = GANTT_VIEW_PRESETS.get(preset_key, GANTT_VIEW_PRESETS['generic'])
  stage_labels = dict(preset['stage_labels'])

  lanes = []
  all_final_spans = []
  for ln in raw_lanes:
    lane_spans_raw = ln['spans']
    if len(lane_spans_raw) > GANTT_MAX_SPANS_PER_LANE:
      truncated = True
      lane_spans_raw = lane_spans_raw[-GANTT_MAX_SPANS_PER_LANE:]
    out_spans = []
    for idx_s, s in enumerate(lane_spans_raw):
      label = _choose_bar_label(
        ln['stage'],
        s['raw_stage'],
        s['verdict'],
        idx_s,
        seen_hold_ts is not None and s['start'] > seen_hold_ts,
        s.get('msg_body', ''),
        preset_key=preset_key,
      )
      aid = s.get('actor_id')
      visible_aid = aid if (aid is not None and (visible_people_ids is None or aid in visible_people_ids)) else None
      sp = {
        'start': s['start'],
        'end': s['end'],
        'wait_start': s['wait_start'],
        'actor_id': visible_aid,
        'label': label,
        'verdict': s['verdict'],
        'inferred': bool(s['inferred']),
        'live': bool(s['live']),
        'from_mid': s['from_mid'],
        'to_mid': s['to_mid'],
      }
      out_spans.append(sp)
      all_final_spans.append(sp)
    elapsed_sec = round(_interval_union_sec([(sp['start'], sp['end']) for sp in out_spans]))
    lanes.append({
      'stage': ln['stage'],
      'label': stage_labels.get(ln['stage'], 'Other'),
      'people': ln['people'],
      'elapsed_sec': elapsed_sec,
      'spans': out_spans,
      'dots': ln['dots'],
    })

  # Finalize window bounds and markers.
  end_candidates = [open_ts + 1.0, float(live_ts) if live_ts is not None else now_ts]
  end_candidates.extend(sp['end'] for sp in all_final_spans)
  end_candidates.extend(d['at'] for ln in lanes for d in ln['dots'])
  end_ts = max(end_candidates)

  markers = [{'kind': 'open', 'at': open_ts, 'text': 'Open'}]
  if gate_ts is not None:
    gate_text = 'Release gate' if has_release else stage_labels.get('release', 'Release')
    markers.append({'kind': 'gate', 'at': gate_ts, 'text': gate_text})
  if is_done and has_release and live_ts is not None:
    markers.append({'kind': 'live', 'at': live_ts, 'text': f'Live · {rel_ref}' if rel_ref else 'Live'})
  elif is_done and live_ts is not None:
    markers.append({'kind': 'done', 'at': live_ts, 'text': preset['done_marker']})
  else:
    markers.append({'kind': 'now', 'at': max(open_ts, now_ts), 'text': 'Now'})

  # Adaptive idle folds based on total span duration.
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
  idle_sec = sum(f['end'] - f['start'] for f in folds)

  # Holds (from visible turns + visible entries only -> internal excluded for guests!).
  hold_events = []
  hold_stages = []
  seen_hold_stages = set()
  def _note_hold_stage(raw_st):
    lane_st = GANTT_STAGE_TO_LANE.get(raw_st) or (raw_st if raw_st in stage_labels else None)
    lbl = stage_labels.get(lane_st or '', '')
    if lbl and lbl not in seen_hold_stages:
      seen_hold_stages.add(lbl)
      hold_stages.append(lbl)

  for ln in lanes:
    for sp in ln['spans']:
      if sp['verdict'] in ('changes_requested', 'failed'):
        hold_events.append(sp['end'])
        _note_hold_stage(ln['stage'])
  for e in ordered_entries:
    if e.get('created_at') is None:
      continue
    ets = float(e['created_at'])
    if e.get('verdict') in ('changes_requested', 'failed'):
      hold_events.append(ets)
      _note_hold_stage(e.get('stage'))
  hold_count = len(set(round(h, 2) for h in hold_events))

  release_lane = next((ln for ln in lanes if ln['stage'] == 'release'), None)
  deployer_person = release_lane['people'][-1] if (release_lane and release_lane.get('people')) else None
  if deployer_person is None and live_entry is not None:
    for w in (live_entry.get('workers') or ()):
      if w and w.get('id') is not None:
        deployer_person = resolve_person(w['id'])
        if deployer_person is not None:
          break
    if deployer_person is None and live_entry.get('actor') and live_entry['actor'].get('id') is not None:
      deployer_person = resolve_person(live_entry['actor']['id'])
  deployer_name = ((deployer_person.get('display_name') or deployer_person.get('handle')) if deployer_person else '') or ''

  # Idle time belongs to the headline span only: a chat message long after the ship must not add idle days.
  kpi_horizon = ((live_ts if live_ts is not None else end_ts) if is_done else now_ts)
  idle_sec = sum(
    max(0.0, min(f['end'], kpi_horizon) - max(f['start'], open_ts)) for f in folds
  )

  # Disjoint quiet KPI strip (at most 4 metrics; zero 'No holds' / 'No gate recorded' filler).
  idle_label = f'{_gantt_fmt_dur(idle_sec)} idle' if idle_sec > 0 else 'Continuous flow'
  creation_spans = [sp for ln in lanes if ln['stage'] in GANTT_CREATION_STAGES for sp in ln['spans']]
  review_spans = [sp for ln in lanes if ln['stage'] in GANTT_REVIEW_STAGES for sp in ln['spans']]
  creation_sec = round(_interval_union_sec([(sp['start'], sp['end']) for sp in creation_spans]))
  review_sec = round(_interval_union_sec([(sp['start'], sp['end']) for sp in review_spans]))

  if is_done and has_release:
    headline_kpi = {
      'key': 'open_to_live',
      'label': 'Open to live',
      'value_sec': round(max(0.0, (live_ts if live_ts is not None else end_ts) - open_ts)),
      'idle_sec': round(idle_sec),
      'sub': idle_label,
    }
  elif is_done:
    headline_kpi = {
      'key': 'open_to_done',
      'label': 'Open to done',
      'value_sec': round(max(0.0, (live_ts if live_ts is not None else end_ts) - open_ts)),
      'idle_sec': round(idle_sec),
      'sub': idle_label,
    }
  else:
    headline_kpi = {
      'key': 'open_to_now',
      'label': 'Open to now',
      'value_sec': round(max(0.0, now_ts - open_ts)),
      'idle_sec': round(idle_sec),
      'sub': idle_label,
    }

  phase_parts = []
  for st in ('spec', 'build'):
    st_sec = round(_interval_union_sec([(sp['start'], sp['end']) for ln in lanes if ln['stage'] == st for sp in ln['spans']]))
    if st_sec > 0:
      phase_parts.append(f"{stage_labels.get(st, st.capitalize())} {_gantt_fmt_dur(st_sec)}")
  n_creation = len(creation_spans)
  if len(phase_parts) >= 2:
    creation_sub = ' · '.join(phase_parts)
  elif n_creation:
    creation_sub = f'{n_creation} turn{"s" if n_creation != 1 else ""}'
  else:
    creation_sub = 'No turns yet'

  kpis = [
    headline_kpi,
    {
      'key': 'creation_work',
      'label': preset['creation_kpi_label'],
      'value_sec': creation_sec,
      'sub': creation_sub,
    },
  ]

  if review_spans or hold_count > 0:
    rev_parts = []
    n_rev = len(review_spans)
    if n_rev:
      rev_parts.append(f'{n_rev} turn{"s" if n_rev != 1 else ""}')
    if hold_count > 0:
      hold_str = f'{hold_count} hold{"s" if hold_count != 1 else ""}'
      if not n_rev and hold_stages:
        hold_str += f' · {", ".join(hold_stages[:2])}'
      rev_parts.append(hold_str)
    kpis.append({
      'key': 'review_time',
      'label': preset['review_kpi_label'],
      'value_sec': review_sec,
      'sub': ' · '.join(rev_parts),
    })

  if is_done and has_release and gate_ts is not None and live_ts is not None:
    if deployer_name and rel_ref:
      deploy_sub = f'Deploy by {deployer_name} · {rel_ref}'
    elif deployer_name:
      deploy_sub = f'Deploy by {deployer_name}'
    elif rel_ref:
      deploy_sub = f'Deploy · {rel_ref}'
    else:
      deploy_sub = 'Deployed'
    gate_live_kpi = {
      'key': 'gate_to_live',
      'label': preset['deploy_kpi_label'],
      'value_sec': round(max(0.0, live_ts - gate_ts)),
      'sub': deploy_sub,
    }
    if rel_ref is not None:
      gate_live_kpi['rel_ref'] = rel_ref
    kpis.append(gate_live_kpi)

  if is_done and has_release:
    tone, status_text = 'live', 'Shipped'
  elif is_done:
    tone, status_text = 'done', preset['done_badge']
  else:
    tone, status_text = _GANTT_STATUS_BADGES.get(task.get('status') or 'open', ('muted', 'Open'))

  notes = []
  if data_source == 'history_only':
    notes.append('Built from task history; older tasks have no handoff times.')
  if msg_truncated:
    notes.append('Showing the latest 500 messages.')
  elif truncated:
    notes.append('Showing the newest lanes and spans.')

  return {
    'schema_version': GANTT_SCHEMA_VERSION,
    'data_source': data_source,
    'view': {
      'preset': preset_key,
      'stage_labels': stage_labels,
      'has_release': has_release,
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
):
  """Load task-chat deliveries/attempts from SQLite (with 30s closed cache) and compute Gantt."""
  now_ts = float(now)
  max_history_id = entries[-1]['id'] if entries else 0
  cache_key = None
  entry_pids = set()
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

  if cache_ns is not None and not has_active_live:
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

  gantt = compute_gantt_timeline(
    task_meta,
    origin,
    entries,
    metrics,
    now_ts,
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

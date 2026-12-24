"""Visibility of a message's progress, using the same grants as guest chat access."""

import re
import unicodedata

MAX_BULLET_FULL_TEXT = 2000
MAX_PACKET_FULL_TEXT = 8000
MAX_BULLET_SUMMARY = 240
OWNER_ONLY_BULLET_FIELDS = frozenset(('full_text', 'summary'))


_ASSIGNED_CHATS = """SELECT cv.id,cv.project_id,cv.task_id,cv.kind FROM conversations cv
  JOIN guest_invites i ON i.guest_id IS NOT NULL
  JOIN users u ON u.principal_id=i.guest_id AND u.role='guest'
  WHERE cv.kind IN ('project','task') AND (
    EXISTS (SELECT 1 FROM guest_projects gp WHERE gp.invite_id=i.id AND gp.project_id=cv.project_id)
    OR (cv.kind='task' AND EXISTS (SELECT 1 FROM guest_tasks gt
      WHERE gt.invite_id=i.id AND gt.task_id=cv.task_id AND gt.grant_mode!='inherit_restriction')))"""
GRANTED_CHATS = _ASSIGNED_CHATS + " AND u.status='active'"
ASSIGNED_GUEST_CHATS = _ASSIGNED_CHATS + ' AND i.guest_id=?'
GUEST_CHATS = GRANTED_CHATS + ' AND i.guest_id=?'
AGENT_SHARED_GUESTS = """SELECT DISTINCT p.id FROM principals p
  JOIN users u ON u.principal_id=p.id AND u.role='guest' AND u.status='active'
  JOIN guest_invites i ON i.guest_id=p.id
  JOIN conversations cv ON cv.kind IN ('project','task')
  JOIN conversation_members cm ON cm.conversation_id=cv.id AND cm.principal_id=?
  WHERE p.kind='guest' AND p.status='admitted' AND (
    EXISTS (SELECT 1 FROM guest_projects gp WHERE gp.invite_id=i.id AND gp.project_id=cv.project_id)
    OR (cv.kind='task' AND EXISTS (
      SELECT 1 FROM guest_tasks gt WHERE gt.invite_id=i.id AND gt.task_id=cv.task_id AND gt.grant_mode!='inherit_restriction'))
  )"""
PHASE_LABELS = {'thinking': 'Thinking', 'working': 'Working', 'input_required': 'Needs input', 'done': 'Done'}
ACTION = re.compile(r'(Ran a command|Read a file|Edited a file|Deleted a file|Moved a file|Used a tool|'
                    r'Searched the web|Fetched a page|Plan|Thinking|Permission denied)(?: \(failed\))?(?: ×[1-9][0-9]{0,5})?')


def audience(c, cid, sender_kind):
  """Return 'private' for owner/agent turns so hosts send rich progress directly; keep guest turns 'coarse'.

  A 'system' turn (the Lyra watchdog's nudge, Task #260) is private like an agent's: it is addressed to an agent in
  a task chat and carries no guest authority."""
  return 'private' if sender_kind in ('owner', 'agent', 'system') else 'coarse'


def coarse_progress(phase, bullets):
  rows = None
  if isinstance(bullets, list):
    rows = []
    for row in bullets:
      if not isinstance(row, dict) or row.get('kind') or row.get('state') not in ('done', 'active', 'pending'):
        continue
      label = row.get('text')
      if not isinstance(label, str) or not ACTION.fullmatch(label):
        label = 'Used a tool'
      rows.append({'state': row['state'], 'text': label})
    rows = rows[-12:]                 # after a break-in the steps of the stopped turn come first
  return PHASE_LABELS[phase], rows


def clean_bullet_summary(raw):
  """Sanitize optional bullet summary.

  Returns:
    - None if omitted or empty/whitespace-only
    - False if raw is a non-None, non-str value
    - sanitized single-line str (<= 240 chars with trailing '…' if clipped) otherwise.
  """
  if raw is None:
    return None
  if not isinstance(raw, str):
    return False
  normalized = re.sub(r'[\r\n\t]+', ' ', raw)
  cleaned = ''.join(ch for ch in normalized if unicodedata.category(ch) != 'Cc')
  cleaned = re.sub(r'\s+', ' ', cleaned).strip()
  if not cleaned:
    return None
  if len(cleaned) > MAX_BULLET_SUMMARY:
    cleaned = cleaned[:MAX_BULLET_SUMMARY - 1].rstrip() + '…'
  return cleaned if cleaned.strip() else None


def clean_bullet_full_text(raw, inline_text):
  """Sanitize optional bullet full_text.

  Returns:
    - None if omitted, empty/whitespace-only, or equal to inline_text
    - False if raw is a non-None, non-str value
    - sanitized str (<= 2000 chars with trailing '…' if clipped, keeping \\n and \\t, stripping other control chars) otherwise.
  """
  if raw is None:
    return None
  if not isinstance(raw, str):
    return False
  normalized = raw.replace('\r\n', '\n').replace('\r', '\n')
  cleaned = ''.join(ch for ch in normalized if ch in ('\n', '\t') or unicodedata.category(ch) != 'Cc')
  if len(cleaned) > MAX_BULLET_FULL_TEXT:
    cleaned = cleaned[:MAX_BULLET_FULL_TEXT - 1].rstrip() + '…'
  if not cleaned.strip() or cleaned == inline_text:
    return None
  return cleaned


def enforce_packet_full_text_budget(bullets, max_total=MAX_PACKET_FULL_TEXT):
  """Keep up to max_total chars of full_text per packet, favoring recent active then done steps."""
  if not isinstance(bullets, list) or not bullets:
    return bullets
  active = [i for i in range(len(bullets) - 1, -1, -1)
            if isinstance(bullets[i], dict) and (bullets[i].get('state') or bullets[i].get('status')) == 'active']
  done = [i for i in range(len(bullets) - 1, -1, -1)
          if isinstance(bullets[i], dict) and (bullets[i].get('state') or bullets[i].get('status')) == 'done']
  rest = [i for i in range(len(bullets) - 1, -1, -1)
          if isinstance(bullets[i], dict) and (bullets[i].get('state') or bullets[i].get('status')) not in ('active', 'done')]
  used = 0
  for idx in active + done + rest:
    ft = bullets[idx].get('full_text')
    if not isinstance(ft, str) or not ft:
      continue
    if used + len(ft) <= max_total:
      used += len(ft)
    else:
      bullets[idx].pop('full_text', None)
  return bullets


def strip_owner_bullet_fields(bullets):
  """Return a shallow copy of bullets with owner-only fields removed."""
  if not isinstance(bullets, list):
    return bullets
  return [{k: v for k, v in b.items() if k not in OWNER_ONLY_BULLET_FIELDS}
          for b in bullets if isinstance(b, dict)]


def strip_bullet_full_text(bullets):
  """Return a shallow copy of bullets with any 'full_text' key removed."""
  if not isinstance(bullets, list):
    return bullets
  return [{k: v for k, v in b.items() if k != 'full_text'} for b in bullets if isinstance(b, dict)]

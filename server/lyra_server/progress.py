"""Visibility of a message's progress, using the same grants as guest chat access."""

import re


GRANTED_CHATS = """SELECT cv.id,cv.project_id,cv.task_id,cv.kind FROM conversations cv
  JOIN guest_invites i ON i.guest_id IS NOT NULL
  JOIN users u ON u.principal_id=i.guest_id AND u.role='guest' AND u.status='active'
  WHERE cv.kind IN ('project','task') AND (
    EXISTS (SELECT 1 FROM guest_projects gp WHERE gp.invite_id=i.id AND gp.project_id=cv.project_id)
    OR (cv.kind='task' AND EXISTS (SELECT 1 FROM guest_tasks gt
      WHERE gt.invite_id=i.id AND gt.task_id=cv.task_id)))"""
GUEST_CHATS = GRANTED_CHATS + ' AND i.guest_id=?'
PHASE_LABELS = {'thinking': 'Thinking', 'working': 'Working', 'input_required': 'Needs input', 'done': 'Done'}
ACTION = re.compile(r'(Ran a command|Read a file|Edited a file|Deleted a file|Moved a file|Used a tool|'
                    r'Searched the web|Fetched a page|Plan|Thinking|Permission denied)(?: \(failed\))?(?: ×[1-9][0-9]{0,5})?')


def audience(c, cid, sender_kind):
  if sender_kind not in ('owner', 'agent'):
    return 'coarse'
  shared = c.execute(GRANTED_CHATS + ' AND cv.id=? LIMIT 1', (cid,)).fetchone()
  return 'coarse' if shared else 'private'


def coarse_progress(phase, bullets):
  rows = None
  if isinstance(bullets, list):
    rows = []
    for row in bullets[:12]:
      if not isinstance(row, dict) or row.get('state') not in ('done', 'active', 'pending'):
        continue
      label = row.get('text')
      if not isinstance(label, str) or not ACTION.fullmatch(label):
        label = 'Used a tool'
      rows.append({'state': row['state'], 'text': label})
  return PHASE_LABELS[phase], rows

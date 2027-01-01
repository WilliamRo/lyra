"""Bounded runs. Release exactly one validated instruction per Owner round trip."""
from dataclasses import dataclass, field
import hashlib
import json
import secrets

from . import screen_ops as ops, screen_scene as scene
from .screen_interact import Interaction
from .events import ApiError


def key(s, run_id):
  return f'screen_run:{s.id}:' + hashlib.sha256(run_id.encode()).hexdigest()


def replay(c, s, fields):
  """A durable tombstone prevents re-execution after a crash, even for an unknown outcome.
  Cache only content-free receipts. No target, crop, observation or composer data on disk.
  """
  rid = fields['run_id']
  if not c.execute('SELECT 1 FROM meta WHERE key=?', (key(s, rid),)).fetchone():
    return None
  item = s.lease.receipts.get(rid)
  if not item:
    return dict(status='unknown', run_id=rid, replay=True)
  digest, response = item
  if digest != fingerprint(fields):
    raise ApiError(409, 'run_conflict', 'Choose a new run_id for different steps.')
  return dict(response, replay=True)


def fingerprint(fields):
  return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(',', ':')).encode()).digest()


def receipt(s, run, status):
  result = dict(run_id=run.id, status=status, results=list(run.results))
  s.lease.receipts[run.id] = (run.digest, result)
  if len(s.lease.receipts) > 64:
    s.lease.receipts.popitem(last=False)
  return result


def context(app, c, actor, data, page):
  """Reconcile live shell bindings with the projected scene on every round trip."""
  from .screen import _id, _target
  out = {}
  for key in ('conversation_id', 'comment_thread_id'):
    value = data.get(key, page.get(key))
    if (value is not None and not _id(value)) or (key in page and value != page[key]):
      return None
    if value is not None:
      out[key] = value
  # A projected comment page has no conversation_id. Resolve its real parent,
  # even if the tab also supplied a chat ID. Never infer one from a prior step.
  if 'comment_thread_id' in out:
    target = _target(app, c, actor, dict(kind='comment_thread', comment_thread_id=out['comment_thread_id']))
    if not target or not scene.safe_target(app, c, actor, target[0]):
      return None
    cid = target[0]['conversation_id']
    if out.setdefault('conversation_id', cid) != cid:
      return None
  return out


@dataclass
class Run:
  id: str
  digest: bytes
  steps: list
  results: list = field(default_factory=list)
  sent: dict = None
  frame: dict = None
  interaction: Interaction = None
  # An implicit widget binding is permitted only after this run opened that widget.
  opened: tuple = None

  @property
  def n(self):
    return len(self.results) + 1

  @property
  def current(self):
    return self.steps[self.n - 1]

  @classmethod
  def prepare(cls, app, c, actor, fields, *, standalone=False):
    from .screen import _command
    steps = []
    for spec in fields['steps']:
      name = spec['op']
      args = {k: v for k, v in spec.items() if k != 'op'}
      if name == 'go':
        name = 'show'
      if name in ('point', 'show'):
        args = args['target']
      elif name == 'look':
        args = {}
      if name not in ops.PRESENT and name not in ops.INTERACTIVE and name != 'look' and not ops.OPS[name].composer:
        # Validate syntax and authorization before the first side effect. Resolve
        # again at delivery so a successful preflight never confers authority.
        target = _command(app, c, actor, name, args)
        if not target or not scene.safe_target(app, c, actor, target[0]):
          return None
        if name == 'find':
          args = target[0]
        if name == 'show' and args['kind'] == 'comment_thread':
          args = dict(args, comment_thread_id=target[0]['comment_thread_id'], message_id=target[0]['message_id'])
      if name == 'draw':
        mark_id = secrets.token_urlsafe(12)
        group_id = args['mark'].get('group', mark_id if standalone else fields['run_id'])
        args.update(mark_id=mark_id, group_id=group_id)
      steps.append((name, args))
    return cls(fields['run_id'], fingerprint(fields), steps)

  def issue(self, app, c, actor, data, page, lease, report):
    """Resolve targets live. Only the trusted shell receives these typed fields."""
    from .screen import _command
    name, raw = self.current
    args = raw
    self.frame = None
    self.interaction = None
    if name in ops.INTERACTIVE:
      self.interaction = Interaction(name, args)
      reason = self.interaction.check(app, c, actor, lease, page, report)
      if reason:
        return reason
      if name == 'question_draft':
        args = dict(args, agent_id=actor['id'])
      elif name == 'key' and args['target'] == 'board' and self.interaction.cid is not None:
        args = dict(args, conversation_id=self.interaction.cid)
    elif name in ('draw', 'widget_nav'):
      if page['at'] == 'private':
        return 'unavailable'
      frame = page.get('frame')
      if page['at'] == 'widget':
        if not frame:
          return 'stale'
        self.frame = scene.binding(frame)
        if self.opened and self.opened != (frame['msg_id'], frame['bundle_sha256'], frame['frame_gen']):
          return 'stale'
      if name == 'draw':
        mark = raw['mark']
        anchor = mark.get('anchor')
        if anchor and not any(e['id'] == anchor for e in page.get('elements', ())):
          return 'view_not_found'
        args = dict(raw, agent_id=actor['id'])
        if self.frame:
          args['frame'] = self.frame
      else:
        w = raw['widget']
        if not frame or (w['conv_id'], w['msg_id']) != (frame['conv_id'], frame['msg_id']):
          return 'unavailable'
        if 'frame_gen' in w:
          if scene.binding(w) != self.frame:
            return 'stale'
        elif self.opened != (frame['msg_id'], frame['bundle_sha256'], frame['frame_gen']):
          return 'stale'
        if w.get('view_id') and w['view_id'] not in frame['views']:
          return 'view_not_found'
        args = dict(widget=dict(w, **self.frame))
    elif name not in ops.PRESENT and name != 'look':
      target = _command(app, c, actor, name, raw, data)
      if not target or not scene.safe_target(app, c, actor, target[0]):
        return 'unavailable'
      args = target[0]
      if target[1]:
        app.note_mcp_read_all(actor['id'], target[1], 'screen')
      if name in ('show', 'find'):
        self.opened = None
        if args.get('kind') == 'widget' and args.get('state') != 'close':
          w = scene.widget(app, c, actor, args['message_id'])
          self.opened = (w['message_id'], w['bundle_sha256'], None)
    self.sent = dict(n=self.n, op=name, args=args)

  def confirm(self, app, c, actor, page, context, lease, report):
    """Do not advance on a changed frame, permission loss or replacement target."""
    from .screen import _command
    name, raw = self.current
    if self.interaction:
      return self.interaction.check(app, c, actor, lease, page, report, ack=True)
    if self.frame and (not page.get('frame') or scene.binding(page['frame']) != self.frame):
      return 'stale'
    if name == 'draw' and page['at'] == 'private':
      return 'unavailable'
    if name not in ops.PRESENT and name != 'look':
      sent = self.sent['args']
      target = _command(app, c, actor, name, raw, sent)
      if not target or target[0] != sent or not scene.safe_target(app, c, actor, target[0]):
        return 'unavailable'
      if name in ('arrange', 'find') or name == 'show' and sent.get('kind') in ('chat', 'comment_thread'):
        if 'conversation_id' in sent and context.get('conversation_id') != sent['conversation_id']:
          return 'unavailable'
        # Closing the panel may remove the live thread, but cannot replace it.
        # The original binding above must still resolve (including dismissal).
        closing = sent.get('panel') == 'comment_panel' and sent.get('state') == 'closed'
        if ('comment_thread_id' in sent and not (closing and 'comment_thread_id' not in context)
            and context.get('comment_thread_id') != sent['comment_thread_id']):
          return 'unavailable'
    if self.opened and name == 'show':
      f = page.get('frame')
      if not f or self.opened[:2] != (f['msg_id'], f['bundle_sha256']):
        return 'stale'
      self.opened = (f['msg_id'], f['bundle_sha256'], f['frame_gen'])

  def record(self, status, reason=None, *, result=None):
    step = dict(n=self.n, op=self.current[0], status=status)
    if reason:
      step['blocked_reason'] = reason
    if result:
      step.update(result)
    if status == 'ok' and self.sent and 'mark_id' in self.sent['args']:
      step['mark_id'] = self.sent['args']['mark_id']
      if step['op'] == 'draw':
        step['group_id'] = self.sent['args']['group_id']
    self.results.append(step)
    self.sent = None

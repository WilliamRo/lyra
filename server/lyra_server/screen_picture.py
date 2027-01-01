"""A picture of the whole window, for a look that asks for one (Task #565).
The Owner's page paints it. First it asks here, by ID, what may be in it, and what it sends is checked once more.
The bytes are in memory until the waiting agent has them: never in a receipt, the database or a log.
"""
import base64
from dataclasses import dataclass
import io
import re

from . import screen_access as access, screen_capture as capture, screen_ops as ops, screen_run as runs, screen_scene as scene
from .events import ApiError

PER_MINUTE = 12
APART = 2
TTL = 12
MAX_EDGE = 2000
MAX_IDS = 600
MAX_ASKS = 4
# What the page can say went wrong. The server adds limited and rate_limited.
ERRORS = ('stale', 'unavailable', 'unsupported', 'protected')
LIMITS = dict(per_minute=PER_MINUTE, apart_sec=APART, max_bytes=capture.MAX_BYTES, max_pixels=capture.MAX_PIXELS,
              max_edge=MAX_EDGE, mime_types=['image/png', 'image/jpeg'])
ID = re.compile(r'[bcehmptw]:[1-9][0-9]{0,15}')


def consent(ref):
  """The Owner saw the words about pictures when allowing this grant. An older grant has no such row."""
  return 'screen_picture:' + ref


@dataclass
class Shot:
  """One wanted picture, and why there is none."""
  format: str
  include_chalk: bool
  error: str = None
  asks: int = 0
  uploading: bool = False
  image: dict = None
  ids: list = None
  opened: int = None        # the chat behind, when a dialog or a widget is what the page is about
  reobserve: bool = False

  @property
  def args(self):
    return {} if self.error else dict(format=self.format, include_chalk=self.include_chalk)


def decode(data):
  """CPU work outside the database lock. Keep the pixels alone: one still image with the shape of the window."""
  size = data.get('viewport')
  if not isinstance(size, list) or len(size) != 2 or not all(type(v) is int and 0 < v <= 16384 for v in size):
    raise ValueError('viewport')

  def fits(width, height):
    scale = width / size[0]
    return max(width, height) <= MAX_EDGE and abs(height - size[1]*scale) <= 1

  clean, kind = capture.pixels(data.get('image_b64'), fits)
  # A picture full of photos is much smaller as JPEG. Words stay sharper in PNG.
  for args in [dict(format='PNG')] * (kind == 'PNG') + [dict(format='JPEG', quality=q) for q in (88, 75, 60)]:
    buf = io.BytesIO()
    clean.save(buf, **args)
    if buf.tell() <= capture.MAX_BYTES:
      return dict(width=clean.width, height=clean.height, mime_type='image/' + args['format'].lower(), bytes=buf.tell(),
                  data=buf.getvalue())
  raise ValueError('size')


def clear(app, c, actor, page, ids, opened=None):
  """Which of the IDs the agent may see in the picture, and the chats among them that it has not joined.

  c: a chat by name (joined, or the open one), b: a message in its own place (its decision card stays covered there),
  m: a message's words anywhere else, w: a widget, h: a thread of comments, t: a task, p: a project, e: a calendar entry.
  """
  from .screen import _target
  if (not isinstance(ids, list) or len(ids) > MAX_IDS or
      any(not isinstance(key, str) or not ID.fullmatch(key) for key in ids)):
    raise ApiError(422, 'invalid_params', 'Expected a list of page IDs.')
  kinds = dict(c=('chat', 'conversation_id'), b=('message', 'message_id'), m=('message', 'message_id'),
               w=('widget', 'message_id'), h=('comment_thread', 'comment_thread_id'), t=('task', 'task_id'),
               p=('project', 'project_id'), e=('calendar', 'entry_id'))
  out, reads = [], set()
  for key in dict.fromkeys(ids):
    (kind, field), value = kinds[key[0]], int(key[2:])
    target = {'kind': kind, field: value}
    if kind == 'calendar':
      row = c.execute('SELECT day_date FROM calendar_entries WHERE id=?', (value,)).fetchone()
      target['day'] = row and row[0]
    checked = _target(app, c, actor, target)
    if not checked:
      continue
    target, unjoined = checked
    if kind == 'chat':
      if unjoined and value not in (page.get('conversation_id'), opened):
        continue
    elif kind == 'widget':
      if not scene.widget(app, c, actor, value):
        continue
    elif 'message_id' in target and not scene.message(app, c, actor, target['message_id'], covered=key[0] == 'b'):
      continue
    out.append(key)
    reads |= unjoined
  return out, reads


def rest(result):
  """A REST answer carries the picture as text."""
  if 'image' not in result:
    return result
  image = dict(result['image'])
  image['data_base64'] = base64.b64encode(image.pop('data')).decode('ascii')
  return dict(result, image=image)


def blocks(result):
  """An MCP answer carries it as a block of its own, never in the JSON."""
  if 'image' not in result:
    return result, []
  image = dict(result['image'])
  data = base64.b64encode(image.pop('data')).decode('ascii')
  return dict(result, image=image), [{'type': 'image', 'data': data, 'mimeType': image['mime_type']}]


class Pictures:
  """Used by Screen under the same database lock as everything else there."""

  @staticmethod
  def _picture_gate(s, now):
    """Why this grant gives no picture now, or None."""
    if not s.lease or not s.pictures:
      return 'limited'
    while s.shots and now - s.shots[0] >= ops.WINDOW:
      s.shots.popleft()
    if len(s.shots) >= PER_MINUTE or s.shots and now - s.shots[-1] < APART:
      return 'rate_limited'

  def _wanted(self, s, now, wanted):
    shot = Shot(**wanted, error=self._picture_gate(s, now), reobserve=s.lease.must_reobserve if s.lease else False)
    if not shot.error:
      s.shots.append(now)
    return shot

  def _shooting(self, c, now, auth, data):
    """The look this request belongs to. One that is over, stopped or interrupted gets no picture."""
    if not self._valid(c, auth, now):
      raise ApiError(401, 'login_required', 'Please sign in.')
    s = self.active
    cmd = s.command if s and s.lease else None
    if (not cmd or not cmd.claimed or cmd.interrupted or not cmd.shot or cmd.shot.error or cmd.shot.uploading
        or s.lease.restarting or not s.lease.binding or type(data.get('grant_epoch')) is not int
        or type(data.get('n')) is not int
        or (auth, data.get('tab_id'), data.get('session_id'), data['grant_epoch'], data.get('command_id'), data['n']) !=
           (s.auth, s.tab, s.id, s.lease.epoch, cmd.id, cmd.run.n if cmd.run else 1)
        or cmd.run and (cmd.run.n != len(cmd.run.steps) or not cmd.run.sent)):
      raise ApiError(409, 'stale_command', 'Command unavailable.')
    return s, cmd

  def visible(self, auth, data):
    """Before anything is painted: which of the IDs in view may be in the picture."""
    with self._locked() as (c, now):
      s, cmd = self._shooting(c, now, auth, data)
      cmd.shot.asks += 1
      if cmd.shot.asks > MAX_ASKS:
        raise ApiError(429, 'rate_limited', 'This page changes too often.')
      actor = self.app._principal(c, s.agent)
      page = scene.project(self.app, c, actor, data.get('page'))[0]
      if page['at'] == 'private':
        return dict(now=now, private=True, ids=[])
      return dict(now=now, ids=clear(self.app, c, actor, page, data.get('ids'), data.get('conversation_id'))[0])

  def picture(self, auth, data):
    """The page's answer to the look, with the picture."""
    with self._locked() as (c, now):
      self._shooting(c, now, auth, data)[1].shot.uploading = True
    data = dict(data)
    try:
      image = decode(data)
    except (ValueError, ApiError):
      image, data['image_error'] = None, 'unavailable'
    return self.browser(auth, 'ack', data, image)

  def _take(self, c, s, cmd, page, data, image):
    """Keep the picture if all that is in it may still be seen. Says whether the look has failed without one."""
    shot = cmd.shot
    if not shot or shot.error:
      return False
    if page['at'] == 'private':
      shot.error = 'protected'
    elif not image:
      shot.error = data.get('image_error', 'unsupported')        # a page from before this does not know the word
      if shot.error not in ERRORS:
        shot.error = 'unavailable'
    else:
      cleared, _ = clear(self.app, c, self.app._principal(c, s.agent), page, data.get('ids'), data.get('conversation_id'))
      if set(cleared) != set(data['ids']):
        shot.error = 'unavailable'
      else:
        shot.image, shot.ids, shot.opened = image, cleared, data.get('conversation_id')
    return bool(shot.error) and shot.format == 'image'

  def _deliver(self, c, s, cmd, page):
    """What goes to the agent with this page. Its rights are checked a last time, and reads are noted only here."""
    shot = cmd.shot
    if not shot:
      return page, {}, set()
    reads = set()
    if shot.image:
      cleared, reads = clear(self.app, c, self.app._principal(c, s.agent), page, shot.ids, shot.opened)
      if page['at'] == 'private' or set(cleared) != set(shot.ids):
        shot.error, shot.image, reads = 'unavailable', None, set()
        access.audit(c, self.app.now(), s.agent, cmd.action, s.full.ref, outcome='blocked', reason=shot.error)
        if shot.format == 'image' and not cmd.run:
          s.lease.must_reobserve = s.lease.must_reobserve or shot.reobserve
    if not shot.image:
      return page, dict(image_error=shot.error or 'unavailable'), reads
    if shot.format == 'image':
      page = {k: v for k, v in page.items() if k not in ('elements', 'message_ids', 'composer')}
    return page, dict(image=dict(shot.image, includes_chalk=shot.include_chalk, coord_space='viewport_0_1')), reads

  def _withheld(self, s, run, reason):
    """A run for a picture alone, which was dropped on its way. It ends as if none had come, also when it is asked again."""
    run.results[-1] = dict(n=len(run.results), op='look', status='blocked', blocked_reason=reason)
    return dict(self._denied(s, reason), **runs.receipt(s, run, 'blocked'))

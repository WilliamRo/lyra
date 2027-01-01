# =============================================================================
# core.py: The Lyra service object, board view, and background sweeper.
# =============================================================================

import logging
import shutil
import sqlite3
import stat
import threading
import time

from . import __version__, drafts, calendar_reminders
from .accounts import AccountsMixin
from .screen import Screen
from . import screen_access
from .atrium import AtriumMixin
from .atrium_bar import AtriumBarMixin
from .attachments import AttachmentMixin
from .backup import BackupBusy, prune_backups, shared_files
from .billing import BillingMixin
from .break_in import BreakInMixin
from .calendar import CalendarMixin
from .ci import CiMixin
from .db import Database, SQLITE_MAINTENANCE_INTERVAL_SEC, loads
from .events import ApiError, EventLog
from .external_store import ExternalStoreMixin
from .favorites import FavoritesMixin
from .federation import FederationMixin
from .guests import GuestsMixin
from .large_files import LargeFilesMixin
from .idle_policy import IdlePolicyMixin
from .mcp import McpMixin
from .mcp_events import McpEventsMixin
from .messaging import MessagingMixin
from .stun import StunResponder
from .widget_audio import WidgetAudioMixin
from .widget_inspect import WidgetInspectMixin
from .widgets import WidgetsMixin
from .widget_records import WidgetRecordsMixin
from .widget_sharing import WidgetSharingMixin
from .widget_shares import ACTIVE_SHARE_MEDIA_NOT_EXISTS_SQL, WidgetSharesMixin
from .widget_revisions import WidgetRevisionsMixin
from .registry import RegistryMixin, ROLE_TIERS
from .projects import ProjectsMixin
from .comments import CommentsMixin
from .pins import PinsMixin
from .policy_hooks import PolicyHooksMixin
from .diary import DiaryMixin
from .questions import QuestionsMixin
from .memory import MemoryMixin
from .skills import SkillsMixin
from .security import LoginThrottle
from .watchdog import WatchdogMixin
from .wakeups import WakeupsMixin
from .work_inspector import WorkInspectorMixin


log = logging.getLogger('lyra')


def _file_sizes(paths):
  """The size of every regular file. One that is deleted in the meantime, by a backup or a clean-up, does not count."""
  sizes = []
  for path in paths:
    try:
      info = path.stat()
    except FileNotFoundError:
      continue
    if stat.S_ISREG(info.st_mode):
      sizes.append(info.st_size)
  return sizes


class Lyra(PolicyHooksMixin, CommentsMixin, PinsMixin, FavoritesMixin, FederationMixin, QuestionsMixin, MemoryMixin, SkillsMixin, DiaryMixin, AccountsMixin, GuestsMixin,
           RegistryMixin, BreakInMixin, AtriumMixin, AtriumBarMixin, WidgetAudioMixin, WidgetInspectMixin, WidgetsMixin, WidgetSharingMixin, WidgetSharesMixin, WidgetRevisionsMixin, WidgetRecordsMixin, IdlePolicyMixin, MessagingMixin, LargeFilesMixin, ExternalStoreMixin, AttachmentMixin, ProjectsMixin, WorkInspectorMixin, McpMixin, McpEventsMixin, WatchdogMixin, WakeupsMixin, CalendarMixin, CiMixin, BillingMixin):
  """All business rules; the HTTP layer only authenticates and translates."""

  def __init__(self, settings, clock=time.time):
    self.settings = settings
    self.now = clock
    self.db = Database(settings.db_path, clock=clock, shell_days=settings.guest_shell_remember_days)
    self.events = EventLog(self.db, clock)
    self.screen = Screen(self)
    self.throttle = LoginThrottle(settings.login_max_failures, settings.login_window_sec, clock)
    self._policy_hooks = self._compiled_hooks(self.db.conn)
    self._init_guest_limits()
    self._init_messaging()
    self._init_large_files()
    self._init_external_store()
    self._init_widgets()
    self._init_widget_shares()
    self._init_widget_records()
    self._init_widget_audio()
    self._init_widget_inspect()
    self._init_atrium()
    self._init_atrium_bar()
    self._stun = None
    self._init_registry()
    self._init_break_in()
    self._init_questions()
    self._init_mcp()
    self._init_mcp_events()
    self._init_federation()
    self._init_watchdog()
    self._init_wakeups()
    self._sync_servers_file()
    self._started_at = self.now()
    self._last_sqlite_maintenance_at = self._started_at
    self._stop = threading.Event()
    self._sweeper = None

  # --- background sweeper --------------------------------------------------

  def sweep_once(self, *, maintenance=True):
    """State transitions in one short transaction; then, unless maintenance=False, the housekeeping.

    Task #329 N1: the background loop runs housekeeping on its own slower cadence (sweep_maintenance), so this
    transaction no longer scans or deletes old rows every 2 s while holding the write lock.
    """
    now = self.now()
    with self.db.tx() as c:
      went_offline = self.sweep_presence(c, now)
      reaped_progress = self.sweep_progress(c, now)
      derived_changed = self.sweep_derived_presence(c, now)
      expired, _lapsed = self.sweep_messages(c, now)
      expired_drafts = drafts.expire(self, c, now)
      reminders = calendar_reminders.sweep(self, c, now)
      flushed_guest = self.stage_guest_activity_flush(c, force=False)
    self.ack_guest_activity_flush(flushed_guest)
    self.screen.tick()
    if reminders or went_offline or expired or expired_drafts or reaped_progress or derived_changed:
      self.events.notify()
    try:
      self.sweep_watchdog()                       # one flag test and nothing else while no task has a watchdog on
    except Exception:  # noqa: BLE001 - the stall watchdog must never stop the sweeper
      log.exception('watchdog sweep failed')
    try:
      self.sweep_wakeups()                        # zero SQL when nothing is armed or due/dirty
    except Exception:  # noqa: BLE001 - wakeups must never stop the sweeper
      log.exception('wakeup sweep failed')
    try:
      self.sweep_widget_bots()
    except Exception:  # noqa: BLE001 - widget bot sweep must never stop the sweeper
      log.exception('widget bot sweep failed')
    # i. Lapsed leases become claimable again; wake long-pollers to retry.
    self.delivery_cv_notify()
    self.reap_dead_guest_sse_slots()
    if maintenance:
      self.sweep_maintenance(now=now)
    return {'offline': went_offline, 'expired': expired, 'reaped_progress': reaped_progress,
            'derived_changed': derived_changed}

  def clear_progress_payloads(self, c, before_ts, limit=1000):
    """Drop summary and bullets of finished progress older than before_ts, at most `limit` rows per table.

    The rows stay: timelines read their phase and updated_at for turn timing, and presence checks phase='done'.
    """
    cleared = 0
    for table in ('delivery_progress', 'message_progress'):
      cleared += c.execute(
        f'UPDATE {table} SET summary=NULL, bullets=NULL WHERE rowid IN (SELECT rowid FROM {table} '
        "WHERE phase='done' AND updated_at < ? AND (summary IS NOT NULL OR bullets IS NOT NULL) "
        'ORDER BY updated_at LIMIT ?)',
        (before_ts, int(limit)),
      ).rowcount
    return cleared

  def sweep_maintenance(self, *, now=None, batch_limit=1000):
    """Housekeeping in three short transactions; `more` says a bounded batch was full.

    Once stop() has run, it does nothing more between transactions.
    """
    now = self.now() if now is None else now
    s = self.settings
    out = {'events_pruned': 0, 'progress_cleared': 0, 'more': False}
    if self._stop.is_set():
      return out
    with self.db.tx() as c:
      out['events_pruned'] = self.events.prune(c, now - max(1, int(s.event_retention_days)) * 86400, limit=batch_limit)
    if out['events_pruned']:
      self.events.after_prune()
    if self._stop.is_set():
      return out
    with self.db.tx() as c:
      out['progress_cleared'] = self.clear_progress_payloads(
        c, now - max(0, int(s.progress_payload_retention_sec)), limit=batch_limit)
    if self._stop.is_set():
      return out
    bot_replays_pruned = self.prune_stale_bot_event_replays(now, limit=batch_limit)
    if self._stop.is_set():
      return out
    with self.db.tx() as c:                     # small, unbatched tasks share one transaction
      self.prune_sessions(c, now)
      self.sweep_orphan_attachments(c, now)
      self.sweep_widget_uploads(c, now)
      self.sweep_oauth(c, now)
      self.sweep_mcp_events(c, now)
      self.prune_wakeups(c, now)
      screen_access.prune(c, now)
    if not self._stop.is_set():
      self.sweep_uploads(now)
    if not self._stop.is_set():
      if now < self._last_sqlite_maintenance_at:
        self._last_sqlite_maintenance_at = now
      elif (now - self._last_sqlite_maintenance_at) >= SQLITE_MAINTENANCE_INTERVAL_SEC:
        self._last_sqlite_maintenance_at = now
        try:
          self.db.maintain_sqlite()
        except sqlite3.Error:
          log.exception('sqlite maintenance failed')
    out['more'] = (
      out['events_pruned'] >= batch_limit
      or out['progress_cleared'] >= batch_limit
      or bot_replays_pruned >= batch_limit
    )
    return out

  def start(self, interval=2.0, maintenance_interval=60.0):
    try:
      self.sweep_orphan_atrium_icons()
    except Exception:  # noqa: BLE001 - startup icon cleanup must not block serve
      log.exception('atrium icon startup sweep failed')
    def loop():
      next_maintenance = time.monotonic() + maintenance_interval      # not at start: a fresh server sweeps first
      while not self._stop.wait(interval):
        try:
          self.sweep_once(maintenance=False)
        except Exception:  # noqa: BLE001 - keep sweeping
          log.exception('sweep failed')
        if time.monotonic() < next_maintenance:
          continue
        more = False
        try:
          for _ in range(5):              # a backlog drains in bounded batches, with writers between them
            more = self.sweep_maintenance()['more']
            if not more or self._stop.wait(0.05):
              break
        except Exception:  # noqa: BLE001 - keep sweeping
          log.exception('maintenance sweep failed')
        next_maintenance = time.monotonic() + (interval if more else maintenance_interval)
    self._sweeper = threading.Thread(target=loop, name='lyra-sweeper', daemon=True)
    self._sweeper.start()
    self.start_mcp_events_workers()
    self.start_external_store_worker()
    if self.settings.p2p_stun_port > 0:
      self._stun = StunResponder(self.settings.p2p_stun_bind or '0.0.0.0', self.settings.p2p_stun_port)
      self._stun.start()

  def stop(self):
    self._stop.set()
    self._widget_bot_stopping = True
    self._widget_bot_notify()
    self._stop_widget_audio()
    if self._stun is not None:
      self._stun.stop()
      self._stun = None
    sweeper = self._sweeper
    if sweeper is not None and sweeper is not threading.current_thread():
      sweeper.join(timeout=30)        # no sweep or maintenance runs after stop() returns
    self.stop_mcp_events_workers()
    self.stop_external_store_worker()
    self.flush_guest_activity(force=True)
    self.events.close()
    self.delivery_cv_notify()
    self._notify_control_waiters()

  # --- board ---------------------------------------------------------------

  def owner_principal(self):
    return self.db.one("SELECT * FROM principals WHERE kind='owner' LIMIT 1")

  def active_task_counts(self, pid=None):
    if pid is not None:
      row = self.db.one(
        'SELECT COUNT(*) AS n FROM task_assignees ta '
        'JOIN tasks t ON t.id=ta.task_id '
        'JOIN projects p ON p.id=t.project_id '
        "WHERE ta.principal_id=? AND t.status = 'in_progress' "
        "AND p.status NOT IN ('completed', 'archived')",
        (pid,),
      )
      return int(row['n']) if row else 0
    rows = self.db.all(
      'SELECT ta.principal_id, COUNT(*) AS n FROM task_assignees ta '
      'JOIN tasks t ON t.id=ta.task_id '
      'JOIN projects p ON p.id=t.project_id '
      "WHERE t.status = 'in_progress' "
      "AND p.status NOT IN ('completed', 'archived') "
      'GROUP BY ta.principal_id'
    )
    return {r['principal_id']: int(r['n']) for r in rows}

  def agent_view(self, p, active_tasks_map=None, waiting_map=None):
    pres = self.presence_view(p['id'])
    pool = self.db.one('SELECT id, provider, COALESCE(name, label) AS label, name, label AS detected_label, '
                       'reporter_principal_id FROM pools WHERE id=?',
                       (p['pool_id'],)) if p['pool_id'] else None
    counts = (waiting_map.get(p['id'], {'waiting': 0, 'unconfirmed': 0})
              if waiting_map is not None else self.waiting_counts(p['id']))
    active_tasks = active_tasks_map.get(p['id'], 0) if active_tasks_map is not None else self.active_task_counts(p['id'])
    return {
      'id': p['id'], 'kind': p['kind'], 'handle': p['handle'], 'role': p['role'],
      'mcp_read_all': bool(dict(p).get('mcp_read_all')),
      'display_name': p['display_name'], 'avatar': loads(p['avatar']), 'address': p['address'], 'status': p['status'],
      'hold': ({'reason': p['hold_reason'], 'since': p['hold_since']} if p['hold_since'] is not None else None),
      'admitted_at': p['admitted_at'], 'revoked_at': p['revoked_at'],
      'pool': ({'id': pool['id'], 'provider': pool['provider'], 'label': pool['label'],
                'name': pool['name'], 'detected_label': pool['detected_label'],
                'is_reporter': pool['reporter_principal_id'] == p['id']} if pool else None),
      'presence': pres,
      'control': self._agent_control_view(p['id']),
      'model_config': self.model_config_view(p['id']),
      'compact': self.compact_view(p['id']),
      'waiting': counts.get('waiting', 0), 'unconfirmed': counts.get('unconfirmed', 0),
      'active_tasks': active_tasks,
    }

  def storage_view(self, *, include_external=False):
    db_path = self.settings.db_path
    db_bytes = sum(_file_sizes((
      db_path, db_path.parent / (db_path.name + '-wal'), db_path.parent / (db_path.name + '-shm'),
    )))
    att_root = self.settings.attachments_path
    att_sizes = _file_sizes(att_root.rglob('*') if att_root.is_dir() else ())
    att_bytes, att_count = sum(att_sizes), len(att_sizes)
    thumbs_root = self.settings.thumbs_path
    thumb_sizes = _file_sizes(thumbs_root.glob('*_*.webp') if thumbs_root.is_dir() else ())
    thumbs_bytes, thumbs_count = sum(thumb_sizes), len(thumb_sizes)
    bk_dir = db_path.parent / 'backups'
    bk_sizes = _file_sizes(bk_dir.glob('*.sqlite') if bk_dir.is_dir() else ())
    bk_bytes = sum(bk_sizes) + sum(_file_sizes(bk_dir.glob('*.sqlite.widgets.zip') if bk_dir.is_dir() else ()))
    copies = shared_files(bk_dir)
    copies_bytes = sum(size for _mtime, size in copies.values())
    bk_bytes += copies_bytes
    att_bytes += self.incoming_bytes()                    # files still arriving, on top of the finished ones
    cache_bytes = self.external_cache_bytes()
    with self.db.read() as c:
      now = self.now()
      events_count = c.execute('SELECT COUNT(*) FROM events').fetchone()[0]
      messages_count = c.execute('SELECT COUNT(*) FROM messages').fetchone()[0]
      orphan_row = c.execute(f"""
        SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM attachments a
        WHERE NOT EXISTS (SELECT 1 FROM message_attachments ma WHERE ma.attachment_id=a.id)
          AND NOT EXISTS (SELECT 1 FROM calendar_entry_attachments ca WHERE ca.attachment_id=a.id)
          AND NOT EXISTS (SELECT 1 FROM widget_attachments wa WHERE wa.attachment_id=a.id)
          {ACTIVE_SHARE_MEDIA_NOT_EXISTS_SQL}
      """, (now,)).fetchone()
    total_bytes = db_bytes + att_bytes + thumbs_bytes + bk_bytes + cache_bytes
    quota_bytes = max(1, int(float(self.settings.storage_quota_gb) * (1024 ** 3)))
    used_pct = round(100.0 * total_bytes / quota_bytes, 2)
    try:
      disk = shutil.disk_usage(self.settings.data_path)
      host_disk = {'total_bytes': disk.total, 'free_bytes': disk.free}
    except OSError:
      host_disk = {'total_bytes': None, 'free_bytes': None}
    out = {
      'quota_gb': self.settings.storage_quota_gb,
      'quota_bytes': quota_bytes,
      'total_bytes': total_bytes,
      'free_bytes': max(0, quota_bytes - total_bytes),
      'used_pct': used_pct,
      'db_bytes': db_bytes,
      'attachments_bytes': att_bytes,
      'attachments_count': att_count,
      'thumbs_bytes': thumbs_bytes,
      'thumbs_count': thumbs_count,
      'cache_bytes': cache_bytes,
      'orphan_attachments_count': int(orphan_row[0]),
      'orphan_attachments_bytes': int(orphan_row[1]),
      'backups_bytes': bk_bytes,
      'backups_count': len(bk_sizes),
      'backup_files_bytes': copies_bytes,
      'backup_files_count': len(copies),
      'events_count': int(events_count),
      'messages_count': int(messages_count),
      'data_dir': str(self.settings.data_path),
      'host_disk': host_disk,
      'uptime_sec': round(max(0.0, self.now() - self._started_at), 1),
    }
    if include_external:
      out['external'] = self.external_store_summary()
    return out

  def cleanup_storage(self, action='all', keep_backups=5, event_days=None, orphan_grace_sec=None):
    if action not in ('all', 'sweep_orphans', 'prune_events', 'prune_backups', 'vacuum_wal'):
      raise ApiError(422, 'bad_cleanup_action', 'unknown cleanup action')
    now = self.now()
    cleaned = {'orphans_removed': 0, 'thumbs_removed': 0, 'events_deleted': 0,
               'backups_removed': 0, 'backup_files_removed': 0, 'wal_checkpointed': False}
    if action in ('all', 'sweep_orphans'):
      # i. Same grace as the background sweeper, so a manual cleanup never deletes an
      #    image that a user uploaded but has not sent yet.
      if orphan_grace_sec is None:
        orphan_grace_sec = self.settings.orphan_attachment_ttl_sec
      cutoff = now - max(0, int(orphan_grace_sec))
      with self.db.tx() as c:
        rows = c.execute(
          'SELECT id, storage_relpath FROM attachments a WHERE created_at < ? '
          'AND NOT EXISTS (SELECT 1 FROM message_attachments ma WHERE ma.attachment_id=a.id) '
          'AND NOT EXISTS (SELECT 1 FROM calendar_entry_attachments ca WHERE ca.attachment_id=a.id) '
          'AND NOT EXISTS (SELECT 1 FROM widget_attachments wa WHERE wa.attachment_id=a.id) '
          + ACTIVE_SHARE_MEDIA_NOT_EXISTS_SQL,
          (cutoff, now),
        ).fetchall()
        for row in rows:
          try:
            (self.settings.attachments_path / row['storage_relpath']).unlink(missing_ok=True)
          except OSError:
            pass
          c.execute('DELETE FROM attachments WHERE id=?', (row['id'],))
        self.sweep_widget_uploads(c, now)
        cleaned['orphans_removed'] = len(rows)
        cleaned['thumbs_removed'] = self.prune_orphan_thumbs(c)
      cleaned['orphans_removed'] += self.sweep_uploads(now)
    if action in ('all', 'prune_events'):
      days = self.settings.event_retention_days if event_days is None else event_days
      cutoff = now - max(1, int(days)) * 86400
      with self.db.tx() as c:
        cur = c.execute('DELETE FROM events WHERE ts < ?', (cutoff,))
        cleaned['events_deleted'] = cur.rowcount
      if cleaned['events_deleted']:
        self.events.after_prune()
    if action in ('all', 'prune_backups'):
      try:
        bk_dir = self.settings.db_path.parent / 'backups'
        if self.settings.db_path.name in ('lyra.sqlite', 'lyra.db'):
          gone = prune_backups(bk_dir, keep_backups)
        else:
          gone = prune_backups(bk_dir, keep_backups, db_path=self.settings.db_path)
        cleaned['backups_removed'], cleaned['backup_files_removed'] = gone['removed'], gone['files_removed']
      except BackupBusy:
        if action == 'prune_backups':
          raise ApiError(409, 'backup_running', 'a backup is running; try again in a few minutes') from None
    if action in ('all', 'vacuum_wal'):
      with self.db.lock:
        self.db.conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
      cleaned['wal_checkpointed'] = True
    return {'cleaned': cleaned, 'storage': self.storage_view(include_external=True)}

  def board(self, *, include_storage=True):
    # One read snapshot across every query and latest_id(), so last_event_id never runs ahead of the rows read
    # (Task #329: a read-only WAL snapshot instead of db.lock, so writers keep going meanwhile).
    with self.db.read():
      now = self.now()
      agents = self.db.all("SELECT * FROM principals WHERE kind='agent' ORDER BY status, display_name")
      owner = self.owner_principal()
      guest_faces = self.guest_faces()
      people = self.people_for(owner) if owner else []
      all_invites = self.list_invites()
      aliases = {r['host']: r['display_name'] for r in self.db.all('SELECT host, display_name FROM host_aliases')}
      active_map = self.active_task_counts()
      waiting_map = self.waiting_counts_map()
      agents = [self.agent_view(p, active_tasks_map=active_map, waiting_map=waiting_map) for p in agents]
      org_revision = self._notebook_revision(self.db.conn, None)
      org_reads = {r['principal_id']: r for r in self.db.conn.execute(
        'SELECT principal_id,revision,read_at FROM memory_reads WHERE notebook_id=0')}
      for agent in agents:      # owner board only: which task, project chat or message each working agent is on
        receipt = org_reads.get(agent['id'])
        agent['org_memory_read_revision'] = receipt['revision'] if receipt else None
        agent['org_memory_read_at'] = receipt['read_at'] if receipt else None
        agent['current_work'] = self.current_work(self.db.conn, agent['id'], agent['presence'], now)
      consuls = self.consul_views()        # Task #36: up to two, the longest-serving first
      senators = [agent for agent in agents if agent['status'] == 'admitted' and agent['role'] in ('senator', 'consul')]
      charter_revisions = self.charter_revisions_view()
      charter_counts = self.charter_counts_view()
      charter_notice = self.charter_migration_notice()
      role_badges = self.role_badges()
      projects = self.projects_view(board_agents={a['id']: a['current_work'] for a in agents})
      pools = [pool for provider in self.usage_view(include_account_label=False) for pool in provider['pools']]
      self.owner_billing_projection(self.db.conn, agents, pools, now)     # Task #264: the Owner board only
      needs_you = self.policy_needs_you(owner) if owner else []
      comment_needs = self.owner_comment_needs(self.db.conn, owner['id']) if owner else []
      roster_order = self.roster_order_view(self.db.conn)
      has_saved_orgs = self.has_saved_orgs(self.db.conn)
      atrium_rev, atrium_count = self.atrium_summary(self.db.conn)
      last_event_id = self.events.latest_id()
    hosts = self._hosts_view(agents, aliases)
    return {
      'now': now, 'version': __version__, 'org_memory_revision': org_revision,
      'owner': {'id': owner['id'], 'display_name': owner['display_name'], 'avatar': loads(owner['avatar'])} if owner else None,
      'consul': consuls[0] if consuls else None, 'consuls': consuls, 'senators': senators,
      'charter_revisions': charter_revisions, 'charter_counts': charter_counts,
      'charter_migration_notice': charter_notice,
      'role_badges': role_badges,
      'guest_faces': guest_faces, 'people': people, 'agents': agents, 'hosts': hosts, 'projects': projects,
      'invites': [i for i in all_invites if i['state'] == 'open'],
      'senate_invites': [i for i in all_invites if i.get('issued_by') and i['issued_by']['kind'] == 'agent'],
      'pools': pools,
      'comment_needs': comment_needs, 'needs_you': needs_you,
      'roster_order': roster_order,
      'has_saved_orgs': has_saved_orgs,
      'atrium_rev': atrium_rev,
      'atrium_count': atrium_count,
      'server_storage': self.storage_view(include_external=True) if include_storage else None,
      'settings': {**({'screen_live': True} if self.screen.enabled else {}),
                   'question_legacy_cutoff_id': self.settings.question_legacy_cutoff_id,
                   'max_attachment_bytes': self.settings.max_attachment_bytes,
                   'max_file_attachment_bytes': self.settings.max_file_attachment_bytes,
                   'max_large_file_bytes': self.settings.max_large_file_bytes,
                   'max_attachments_per_message': self.settings.max_attachments_per_message,
                   'checkin_ttl_sec': self.settings.checkin_ttl_sec,
                   'progress_stale_sec': self.settings.progress_stale_sec,
                   'stall_sec': self.settings.stall_sec,
                   'wip_soft_active_tasks': self.settings.wip_soft_active_tasks,
                   'wip_soft_waiting': self.settings.wip_soft_waiting,
                   'quota_spill_pct': self.settings.quota_spill_pct,
                   'quota_hard_pct': self.settings.quota_hard_pct,
                   'storage_quota_gb': self.settings.storage_quota_gb,
                   'message_ttl_sec': self.settings.message_ttl_sec,
                   'invite_ttl_sec': self.settings.invite_ttl_sec},
      'last_event_id': last_event_id,
    }

  @staticmethod
  def _hosts_view(agents, aliases):
    hosts = {}
    metrics_rank = {}
    for agent in agents:
      presence = agent['presence']
      host = presence.get('host')
      if not host or agent['status'] != 'admitted':
        continue
      row = hosts.setdefault(host, {'host': host, 'display_name': aliases.get(host, host),
                                    'online_count': 0, 'agent_ids': [], 'last_seen_at': None,
                                    'metrics': {}, 'metrics_at': None})
      row['agent_ids'].append(agent['id'])
      row['online_count'] += int(presence['online'])
      seen = presence['last_checkin_at']
      if seen is not None:
        row['last_seen_at'] = max(seen, row['last_seen_at'] or seen)
        metrics = presence['host_metrics']
        if metrics:
          rank = (int(bool(presence['online'])), int(bool(metrics.get('gpus'))),
                  int(bool(metrics.get('disk_volumes'))), seen)
          if host not in metrics_rank or rank >= metrics_rank[host]:
            row['metrics'], row['metrics_at'], metrics_rank[host] = metrics, seen, rank
    return [hosts[key] for key in sorted(hosts)]

  def board_slice(self, slice_name):
    """Lightweight owner board slices for activity and presence invalidations."""
    if slice_name not in ('activity', 'presence'):
      raise ApiError(422, 'bad_slice', 'unknown board slice')
    with self.db.read():
      now = self.now()
      owner = self.owner_principal()
      agent_rows = self.db.all("SELECT * FROM principals WHERE kind='agent' ORDER BY status, display_name")
      active_map = self.active_task_counts()
      waiting_map = self.waiting_counts_map()
      pool_rows = ({
        r['id']: {
          'id': r['id'], 'provider': r['provider'], 'label': r['label'],
          'name': r['name'], 'detected_label': r['detected_label'],
          'reporter_principal_id': r['reporter_principal_id'],
        }
        for r in self.db.all(
          'SELECT id, provider, COALESCE(name, label) AS label, name, '
          'label AS detected_label, reporter_principal_id FROM pools'
        )
      } if slice_name == 'presence' else None)
      agents_map = {}
      board_agents = {}
      host_inputs = []
      for p in agent_rows:
        pid = p['id']
        pres = self.presence_view(pid)
        cw = self.current_work(self.db.conn, pid, pres, now)
        counts = waiting_map.get(pid, {'waiting': 0, 'unconfirmed': 0})
        active_tasks = active_map.get(pid, 0)
        board_agents[pid] = cw
        if slice_name == 'activity':
          agents_map[str(pid)] = {
            'waiting': counts.get('waiting', 0),
            'unconfirmed': counts.get('unconfirmed', 0),
            'active_tasks': active_tasks,
            'current_work': cw,
            'presence': {
              'online': pres['online'],
              'effective_status': pres['effective_status'],
              'effective_since': pres['effective_since'],
              'last_checkin_at': pres['last_checkin_at'],
            },
          }
        else:
          p_row = pool_rows.get(p['pool_id']) if p['pool_id'] else None
          pool_view = ({
            'id': p_row['id'], 'provider': p_row['provider'], 'label': p_row['label'],
            'name': p_row['name'], 'detected_label': p_row['detected_label'],
            'is_reporter': p_row['reporter_principal_id'] == pid,
          } if p_row else None)
          agents_map[str(pid)] = {
            'waiting': counts.get('waiting', 0),
            'unconfirmed': counts.get('unconfirmed', 0),
            'active_tasks': active_tasks,
            'current_work': cw,
            'pool': pool_view,
            'presence': pres,
          }
          host_inputs.append({'id': pid, 'status': p['status'], 'presence': pres})
      task_convs = {
        r['task_id']: r['id'] for r in self.db.conn.execute(
          "SELECT id, task_id FROM conversations WHERE kind='task' AND task_id IS NOT NULL"
        )
      }
      live = self.task_now(task_convs, board_agents=board_agents)
      task_work = {str(tid): {'now': workers} for tid, workers in live.items() if workers}
      needs_you = self.policy_needs_you(owner) if owner else []
      comment_needs = self.owner_comment_needs(self.db.conn, owner['id']) if owner else []
      if slice_name == 'presence':
        aliases = {r['host']: r['display_name'] for r in self.db.all('SELECT host, display_name FROM host_aliases')}
        hosts = self._hosts_view(host_inputs, aliases)
        pools = [pool for provider in self.usage_view(include_account_label=False) for pool in provider['pools']]
        # Task #264: the same Owner-only spend and Legatus labels as the full board, so a presence refresh keeps them.
        projected = [dict(entry, id=int(aid)) for aid, entry in agents_map.items()]
        self.owner_billing_projection(self.db.conn, projected, pools, now)
        for a in projected:
          agents_map[str(a['id'])].update({k: a[k] for k in ('spend', 'legatus') if k in a})
      last_event_id = self.events.latest_id()
    out = {
      'slice': slice_name,
      'agents': agents_map,
      'task_work': task_work,
      'comment_needs': comment_needs, 'needs_you': needs_you,
      'last_event_id': last_event_id,
    }
    if slice_name == 'presence':
      out['hosts'] = hosts
      out['pools'] = pools
    return out

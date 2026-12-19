# =============================================================================
# mcp_events.py: MCP Events subscriptions and signed webhook delivery (Task #251).
# =============================================================================
#
# An MCP seat (ChatGPT "Dot") subscribes to `lyra.dm.received` for one conversation it is a member of, with an HTTPS
# callback and a Standard Webhooks signing secret. Lyra then POSTs an ids-only event whenever another member writes
# in that conversation, so the seat can be woken without polling.
#
#   subscribe  -> checks (membership, secret, URL) -> signed verification challenge -> sealed secret stored
#   a message  -> outbox rows written in the SAME transaction as the message (nothing is lost on a crash)
#   workers    -> re-check access, sign, POST through egress.py, retry with the same eventId
#
# Lock discipline: no network call is ever made while holding the database lock.

import base64
import collections
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone

from . import egress, security
from .mcp_tools import JsonRpcError
from .messaging import _extract_mentions

log = logging.getLogger('lyra')

EVENT_NAME = 'lyra.dm.received'
EVENT_MENTION = 'lyra.mention.received'
EVENT_NAMES = (EVENT_NAME, EVENT_MENTION)
SUBSCRIBE_PARAM_KEYS = ('name', 'arguments', 'delivery', 'cursor', 'ttlMs')
BACKOFF_SEC = (10, 60, 300, 1800)
ROTATION_WINDOW_SEC = 300
CALLBACK_ERROR = -32015
VERIFY_BODY_MAX = 4096
LEASE_SEC = 45
BODY_MAX_LOW, BODY_MAX_HIGH = 256, 16384
BURST_MESSAGES_MAX = 20            # a burst's webhook lists at most this many of its newest messages


# === 1. Sealed secrets (stdlib only) ===

class SecretBox:
  """Encrypt-then-MAC with HMAC-SHA256: a counter-mode keystream and a tag bound to the subscription id.

  The standard library has no AEAD cipher and Lyra has no third-party dependencies, so this is the plain,
  well-understood construction: independent keys derived from one master key, a fresh 16-byte nonce per seal, and a
  constant-time tag check before any decryption. A secret is at most 64 bytes, so the keystream is two blocks.
  """

  VERSION = 'v1'

  def __init__(self, master, *, enc_domain=b'lyra/mcp-events/enc/v1', mac_domain=b'lyra/mcp-events/mac/v1'):
    if not isinstance(master, (bytes, bytearray)) or len(master) < 32:
      raise ValueError('master key must be at least 32 bytes')
    self._enc = hmac.new(bytes(master), enc_domain, hashlib.sha256).digest()
    self._mac = hmac.new(bytes(master), mac_domain, hashlib.sha256).digest()

  def _stream(self, nonce, n):
    out = bytearray()
    counter = 0
    while len(out) < n:
      out += hmac.new(self._enc, nonce + counter.to_bytes(8, 'big'), hashlib.sha256).digest()
      counter += 1
    return bytes(out[:n])

  def _tag(self, aad, nonce, ct):
    return hmac.new(self._mac, self.VERSION.encode() + len(aad).to_bytes(4, 'big') + aad + nonce + ct,
                    hashlib.sha256).digest()

  def seal(self, plaintext, aad):
    nonce = secrets.token_bytes(16)
    ct = bytes(a ^ b for a, b in zip(plaintext, self._stream(nonce, len(plaintext))))
    b64 = lambda raw: base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')  # noqa: E731
    return '.'.join((self.VERSION, b64(nonce), b64(ct), b64(self._tag(aad.encode(), nonce, ct))))

  def open(self, token, aad):
    """Return the plaintext, or raise ValueError for a malformed, tampered or foreign-key token."""
    try:
      version, n64, c64, t64 = token.split('.')
      pad = lambda s: s + '=' * (-len(s) % 4)  # noqa: E731
      nonce, ct, tag = (base64.urlsafe_b64decode(pad(x)) for x in (n64, c64, t64))
    except (ValueError, AttributeError):
      raise ValueError('malformed sealed secret') from None
    if version != self.VERSION or len(nonce) != 16 or not hmac.compare_digest(tag, self._tag(aad.encode(), nonce, ct)):
      raise ValueError('sealed secret did not verify')
    return bytes(a ^ b for a, b in zip(ct, self._stream(nonce, len(ct))))


def clip_utf8(text, max_bytes):
  """(text cut to at most max_bytes of UTF-8 without splitting a character, whether anything was cut)."""
  raw = str(text or '').encode('utf-8', 'replace')
  if len(raw) <= max_bytes:
    return raw.decode('utf-8'), False
  return raw[:max(0, max_bytes)].decode('utf-8', 'ignore'), True


def _iso(ts):
  return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def canonical_json(value):
  return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def subscription_id(principal_id, name, arguments_json, url):
  """Deterministic id from the authenticated principal, event name, canonical arguments and callback URL."""
  raw = '\0'.join((str(int(principal_id)), name, arguments_json, url)).encode('utf-8')
  return 'sub_' + hashlib.sha256(raw).hexdigest()[:32]


class _CacheStale(Exception):
  """Raised inside the subscribe transaction when a cached verification no longer holds."""


def _bad(rpc_id, message, tag='invalid_params'):
  exc = JsonRpcError(200, -32602, message, rpc_id)
  exc.diag = tag                      # for the Owner's attempt log only; never sent to the client
  return exc


def _limit(rpc_id, message, tag):
  exc = JsonRpcError(200, -32000, message, rpc_id)
  exc.diag = tag
  return exc


def _is_int(v):
  return type(v) is int


class McpEventsMixin:
  """Subscription lifecycle, outbox enqueue and the delivery workers; mixed into the application."""

  # --- setup ---------------------------------------------------------------------------------------------------

  def _init_mcp_events(self):
    s = self.settings
    self._mcp_events_rl = security.LoginThrottle(s.mcp_events_subscribe_max_per_window, 600, self.now)
    self._mcp_events_verify_slots = threading.BoundedSemaphore(4)
    self._mcp_events_box = None
    self._mcp_events_box_lock = threading.Lock()
    self._mcp_events_stop = threading.Event()
    self._mcp_events_threads = []
    self._mcp_events_post = self._mcp_events_post_default      # tests replace this with a fake transport
    self._mcp_events_attempts = collections.deque(maxlen=50)   # Owner-only, redacted: no URLs, no secrets
    self._mcp_events_tls = threading.local()

  def _mcp_events_secret_box(self):
    with self._mcp_events_box_lock:
      if self._mcp_events_box is None:
        self._mcp_events_box = SecretBox(self._mcp_events_master_key())
      return self._mcp_events_box

  def _mcp_events_master_key(self):
    configured = (self.settings.mcp_events_key or '').strip()
    if configured:
      try:
        raw = bytes.fromhex(configured)
      except ValueError:
        raise RuntimeError('LYRA_MCP_EVENTS_KEY must be hexadecimal') from None
      if len(raw) < 32:
        raise RuntimeError('LYRA_MCP_EVENTS_KEY must be at least 64 hex characters')
      return raw
    path = self.settings.data_path / 'mcp_events.key'
    try:
      fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
      pass
    else:
      with os.fdopen(fd, 'w') as fh:
        fh.write(secrets.token_hex(32) + '\n')
    try:
      os.chmod(path, 0o600)
    except OSError:
      pass
    raw = bytes.fromhex(path.read_text().strip())
    if len(raw) < 32:
      raise RuntimeError('mcp_events.key is damaged')
    return raw

  def _mcp_events_post_default(self, url, body, headers, *, max_response=VERIFY_BODY_MAX):
    return egress.post_json(url, body, headers, connect_timeout=5.0, total_timeout=15.0, max_response=max_response)

  # --- events/list -----------------------------------------------------------------------------------------------

  def _mcp_events_body_budget(self):
    return max(BODY_MAX_LOW, min(BODY_MAX_HIGH, int(self.settings.mcp_events_body_max_bytes)))

  def _mcp_events_list(self, rpc_id):
    events = [dict(self.MCP_EVENT_DM), dict(self.MCP_EVENT_MENTION)]
    if self.settings.mcp_events_include_body:
      # The advertised contract says what the webhook really carries, so a strict receiver accepts it.
      message = {'type': 'object', 'additionalProperties': False, 'required': ['message_id'], 'properties': {
        'message_id': {'type': 'integer'}, 'sender_handle': {'type': 'string'}, 'sender_name': {'type': 'string'},
        'body': {'type': 'string'}, 'body_truncated': {'type': 'boolean'},
        'attachments': {'type': 'array', 'items': {'type': 'object'}}}}
      extra = {'sender_handle': {'type': 'string'}, 'sender_name': {'type': 'string'}, 'body': {'type': 'string'},
               'body_truncated': {'type': 'boolean'}, 'attachments': {'type': 'array', 'items': {'type': 'object'}},
               'messages': {'type': 'array', 'items': message}, 'omitted_count': {'type': 'integer'}}
      for ev in events:
        ev['payloadSchema'] = {**ev['payloadSchema'], 'properties': {**ev['payloadSchema']['properties'], **extra}}
        ev['description'] += (' This server also puts the sender and a bounded copy of the message text, and attachment '
                              'names and sizes, in the payload (a burst lists its newest messages in `messages`).')
    return 200, {}, {'jsonrpc': '2.0', 'id': rpc_id, 'result': {'events': events}}

  # --- events/subscribe --------------------------------------------------------------------------------------------

  def _mcp_events_parse(self, params, rpc_id, *, need_secret):
    """Validate the wire shape. Raises JsonRpcError(-32602); returns plain values."""
    name = params.get('name')
    if not isinstance(name, str) or name not in EVENT_NAMES:
      raise _bad(rpc_id, f'unknown event; supported: {", ".join(EVENT_NAMES)}', 'unknown_event')
    args = params.get('arguments')
    if name == EVENT_MENTION and args is None:
      args = {}
    if not isinstance(args, dict) or not set(args) <= {'conversation_id'} \
        or (name == EVENT_NAME and set(args) != {'conversation_id'}) \
        or ('conversation_id' in args and (not _is_int(args['conversation_id']) or not 1 <= args['conversation_id'] <= 2 ** 53)):
      raise _bad(rpc_id, 'arguments must be {"conversation_id": <positive integer>}' if name == EVENT_NAME
                 else 'arguments must be {} or {"conversation_id": <positive integer>}', 'bad_arguments')
    delivery = params.get('delivery')
    if not isinstance(delivery, dict):
      raise _bad(rpc_id, 'delivery must be an object', 'bad_delivery')
    if delivery.get('mode') != 'webhook':
      raise _bad(rpc_id, 'delivery.mode must be "webhook"', 'bad_delivery')
    try:
      parsed = egress.parse_callback_url(delivery.get('url'))
    except egress.EgressError as exc:
      raise _bad(rpc_id, f'delivery.url rejected: {exc.reason}', 'bad_url_' + exc.reason) from None
    key = None
    if need_secret:
      try:
        key = egress.parse_secret(delivery.get('secret'))
      except ValueError:
        raise _bad(rpc_id, 'delivery.secret must be whsec_ plus base64 that decodes to 24-64 bytes', 'bad_secret') from None
    ttl = 'default'
    for holder in (params, delivery):
      if 'ttlMs' in holder:
        raw = holder['ttlMs']
        if raw is None:
          ttl = 'unbounded'
        elif _is_int(raw) and raw > 0:
          ttl = raw                                   # integer milliseconds; never converted before it is bounded
        else:
          raise _bad(rpc_id, 'ttlMs must be a positive integer or null', 'bad_ttl')
    return {'event': name, 'conversation_id': args.get('conversation_id'), 'url': parsed.canonical, 'key': key,
            'ttl': ttl, 'arguments_json': canonical_json(args), 'cursor': params.get('cursor')}

  def _mcp_events_grant_sec(self, ttl):
    s = self.settings
    if ttl == 'default':
      return float(s.mcp_events_default_ttl_sec)
    if ttl == 'unbounded':
      return float(s.mcp_events_max_ttl_sec)
    bounded_ms = min(ttl, int(s.mcp_events_max_ttl_sec) * 1000)
    return float(max(s.mcp_events_min_ttl_sec, bounded_ms / 1000.0))

  def _mcp_events_check_access(self, c, principal, conversation_id, rpc_id):
    """The seat must be an admitted agent and a live member of the chat; the same test runs again at delivery."""
    p = c.execute('SELECT * FROM principals WHERE id=?', (principal['id'],)).fetchone()
    if not p or p['kind'] != 'agent' or p['status'] != 'admitted':
      raise _bad(rpc_id, 'this seat is not admitted', 'seat_not_admitted')
    if conversation_id is not None and not self._can_chat(c, conversation_id, p):
      raise _bad(rpc_id, 'conversation_id: this seat is not a member of that conversation', 'not_member')
    return p

  def _mcp_events_check_caps(self, c, principal_id, sub_id, now, rpc_id):
    """Admission limits. Called early (to refuse before any network call) and again inside the writing transaction,
    where it is atomic with the insert, so concurrent subscribes cannot slip past the caps."""
    s = self.settings
    here = c.execute("SELECT COUNT(*) FROM mcp_event_subscriptions WHERE principal_id=? AND status='active' "
                     'AND expires_at>? AND id!=?', (principal_id, now, sub_id)).fetchone()[0]
    total = c.execute("SELECT COUNT(*) FROM mcp_event_subscriptions WHERE status='active' AND expires_at>? AND id!=?",
                      (now, sub_id)).fetchone()[0]
    if here >= s.mcp_events_max_per_seat:
      raise _limit(rpc_id, f'subscription limit reached ({s.mcp_events_max_per_seat} per seat); '
                           'unsubscribe from one first', 'seat_limit')
    if total >= s.mcp_events_max_total:
      raise _limit(rpc_id, 'this server has reached its subscription limit', 'server_limit')

  def _mcp_events_subscribe(self, principal, rpc_id, params):
    wait = self._mcp_events_rl.retry_after([('sub', principal['id'])])
    if wait:
      raise _limit(rpc_id, f'too many subscribe calls; retry in {wait}s', 'rate_limited')
    self._mcp_events_rl.fail([('sub', principal['id'])])
    req = self._mcp_events_parse(params, rpc_id, need_secret=True)
    try:
      return self._mcp_events_subscribe_once(principal, rpc_id, req, allow_cache=True)
    except _CacheStale:
      # The proof we meant to rely on was gone by commit time (changed, switched off or past its lifetime): redo it.
      return self._mcp_events_subscribe_once(principal, rpc_id, req, allow_cache=False)

  def _mcp_events_subscribe_once(self, principal, rpc_id, req, *, allow_cache):
    sub_id = subscription_id(principal['id'], req['event'], req['arguments_json'], req['url'])
    s = self.settings
    now = self.now()
    box = self._mcp_events_secret_box()

    def proof_holds(row, at):
      """Is there a successful challenge for this very secret that is still inside the cache lifetime?"""
      if row is None or row['status'] != 'active' or row['expires_at'] <= at or row['verified_at'] is None \
          or at - row['verified_at'] >= s.mcp_events_verify_cache_sec:
        return False
      try:
        return hmac.compare_digest(box.open(row['secret_box'], sub_id), req['key'])
      except ValueError:
        return False

    with self.db.lock:
      c = self.db.conn
      self._mcp_events_check_access(c, principal, req['conversation_id'], rpc_id)
      existing = c.execute('SELECT * FROM mcp_event_subscriptions WHERE id=?', (sub_id,)).fetchone()
      self._mcp_events_check_caps(c, principal['id'], sub_id, now, rpc_id)       # cheap early refusal, before any network
    cached = allow_cache and proof_holds(existing, now)
    diag = getattr(self._mcp_events_tls, 'diag', None)
    if diag is not None:
      diag['ok_reason'] = 'cached' if cached else 'verified'
    if not cached:
      self._mcp_events_verify(sub_id, req['url'], req['key'], rpc_id)
    granted = self._mcp_events_grant_sec(req['ttl'])
    now = self.now()
    new_box = box.seal(req['key'], sub_id)
    with self.db.tx() as c:
      self._mcp_events_check_access(c, principal, req['conversation_id'], rpc_id)
      self._mcp_events_check_caps(c, principal['id'], sub_id, now, rpc_id)       # the binding check: same transaction as the write
      row = c.execute('SELECT * FROM mcp_event_subscriptions WHERE id=?', (sub_id,)).fetchone()
      if cached and not proof_holds(row, now):
        raise _CacheStale()
      expires = now + granted
      rev = self._mcp_events_next_rev(c)           # every accepted subscribe, new or refreshed, gets a fresh generation
      if row is None:
        c.execute(
          'INSERT INTO mcp_event_subscriptions(id, principal_id, event_name, conversation_id, arguments, callback_url, '
          "secret_box, status, created_at, refreshed_at, expires_at, verified_at, generation) "
          "VALUES (?,?,?,?,?,?,?,'active',?,?,?,?,?)",
          (sub_id, principal['id'], req['event'], req['conversation_id'], req['arguments_json'], req['url'], new_box,
           now, now, expires, now, rev))
      else:
        live = row['status'] == 'active' and row['expires_at'] > now
        prev, prev_until = None, None
        if live:
          try:
            same = hmac.compare_digest(box.open(row['secret_box'], sub_id), req['key'])
          except ValueError:
            same = True               # unreadable old secret: nothing worth keeping for the rotation window
          if not same:
            prev, prev_until = row['secret_box'], now + ROTATION_WINDOW_SEC
          elif row['prev_secret_box'] and (row['prev_secret_until'] or 0) > now:
            prev, prev_until = row['prev_secret_box'], row['prev_secret_until']  # an unchanged refresh keeps the grace window
        else:
          # Coming back after a switch-off or expiry: whatever was still queued belongs to the old life.
          c.execute("UPDATE mcp_event_outbox SET state='dropped', last_error='resubscribed', completed_at=? "
                    "WHERE subscription_id=? AND state='pending'", (now, sub_id))
        # verified_at is the time of the last challenge that really succeeded. A cached refresh must not advance it,
        # or repeated refreshes would keep one proof alive for ever.
        verified = row['verified_at'] if cached else now
        c.execute(
          "UPDATE mcp_event_subscriptions SET secret_box=?, prev_secret_box=?, prev_secret_until=?, status='active', "
          'inactive_reason=NULL, refreshed_at=?, expires_at=?, verified_at=?, failed_events=0, generation=? '
          'WHERE id=?',
          (new_box, prev, prev_until, now, expires, verified, rev, sub_id))
    return 200, {}, {'jsonrpc': '2.0', 'id': rpc_id, 'result': {
      'id': sub_id, 'refreshBefore': _iso(expires), 'cursor': None, 'truncated': req['cursor'] is not None}}

  def _mcp_events_verify(self, sub_id, url, key, rpc_id):
    """Send the signed single-use challenge and require a 2xx that echoes it; JSON-RPC -32015 otherwise."""
    def fail(reason, **extra):
      raise JsonRpcError(200, CALLBACK_ERROR, 'CallbackEndpointError', rpc_id, data={'reason': reason, **extra})
    if not self._mcp_events_verify_slots.acquire(timeout=2.0):
      fail('busy')
    try:
      challenge = secrets.token_urlsafe(24)
      body = json.dumps({'type': 'verification', 'challenge': challenge}, separators=(',', ':')).encode('utf-8')
      headers = egress.webhook_headers([key], 'msg_verification_' + secrets.token_hex(8), self.now(), body, sub_id)
      try:
        res = self._mcp_events_post(url, body, headers)
      except egress.EgressError as exc:
        fail({'dns': 'dns_failed', 'resolver_busy': 'busy'}.get(exc.reason, exc.reason))
    finally:
      self._mcp_events_verify_slots.release()
    diag = getattr(self._mcp_events_tls, 'diag', None)
    if diag is not None:
      diag['callback_status'] = res.status
    if 300 <= res.status < 400:
      fail('redirect_not_followed', status=res.status)
    if not 200 <= res.status < 300:
      fail('challenge_failed', status=res.status)
    try:
      echoed = json.loads(res.body.decode('utf-8')).get('challenge')
    except (ValueError, AttributeError, UnicodeDecodeError, RecursionError):
      echoed = None
    # The challenge is ASCII, so anything else (a lone surrogate included) is a mismatch and is never encoded.
    if res.truncated or not isinstance(echoed, str) or not echoed.isascii() \
        or not hmac.compare_digest(echoed.encode('ascii'), challenge.encode('ascii')):
      fail('challenge_failed')

  # --- events/unsubscribe ------------------------------------------------------------------------------------------

  def _mcp_events_unsubscribe(self, principal, rpc_id, params):
    req = self._mcp_events_parse(params, rpc_id, need_secret=False)
    sub_id = subscription_id(principal['id'], req['event'], req['arguments_json'], req['url'])
    with self.db.tx() as c:
      gone = c.execute('DELETE FROM mcp_event_subscriptions WHERE id=? AND principal_id=?', (sub_id, principal['id']))
    diag = getattr(self._mcp_events_tls, 'diag', None)
    if diag is not None:
      diag['ok_reason'] = 'removed' if gone.rowcount else 'not_found'
    return 200, {}, {'jsonrpc': '2.0', 'id': rpc_id, 'result': {}}

  def mcp_events_rpc(self, principal, rpc_id, method, params):
    started = time.monotonic()
    diag = self._mcp_events_tls.diag = {'callback_status': None, 'ok_reason': 'ok'}
    try:
      if method == 'events/list':
        return self._mcp_events_list(rpc_id)
      if method == 'events/subscribe':
        result = self._mcp_events_subscribe(principal, rpc_id, params)
      else:
        result = self._mcp_events_unsubscribe(principal, rpc_id, params)
      self._mcp_events_note_attempt(principal, method, params, started, 'ok', diag['ok_reason'], diag)
      return result
    except JsonRpcError as exc:
      reason = getattr(exc, 'diag', None) or (exc.data or {}).get('reason') or {
        -32015: 'callback_error', -32000: 'limit', -32602: 'invalid_params', -32603: 'internal'}.get(exc.code, str(exc.code))
      self._mcp_events_note_attempt(principal, method, params, started, 'error', reason, diag)
      raise
    except Exception:  # noqa: BLE001 - a bad client value must never become an HTTP 500
      log.exception('mcp events: %s failed', method)
      self._mcp_events_note_attempt(principal, method, params, started, 'error', 'internal', diag)
      raise JsonRpcError(200, -32603, 'internal error', rpc_id) from None
    finally:
      self._mcp_events_tls.diag = None

  def _mcp_events_note_attempt(self, principal, method, params, started, outcome, reason, diag):
    """Owner-only record of a subscribe or unsubscribe: what happened and why, never a URL or a secret."""
    name = params.get('name') if isinstance(params, dict) else None
    args = params.get('arguments') if isinstance(params, dict) else None
    cid = args.get('conversation_id') if isinstance(args, dict) else None
    self._mcp_events_attempts.append({
      'at': self.now(), 'principal_id': principal['id'], 'handle': principal['handle'], 'method': method,
      'event_name': name if name in EVENT_NAMES else None,
      'conversation_id': cid if _is_int(cid) and 0 < cid <= 2 ** 53 else None,
      'outcome': outcome, 'reason': str(reason)[:48], 'callback_status': diag.get('callback_status'),
      'elapsed_ms': int((time.monotonic() - started) * 1000),
    })

  # --- enqueue (inside the message transaction) ----------------------------------------------------------------

  def _mcp_events_enqueue(self, c, conversation_id, message_id, sender_id, now, comment_thread_id):
    """Queue wake-ups for the live subscribers of this chat; called from the same transaction as the message insert.

    A savepoint isolates the feature: if queueing fails, the message is still sent.
    """
    c.execute('SAVEPOINT mcp_events_enqueue')
    try:
      self._mcp_events_enqueue_rows(c, conversation_id, message_id, sender_id, now, comment_thread_id)
    except sqlite3.Error:
      c.execute('ROLLBACK TO mcp_events_enqueue')
      log.exception('mcp events: could not queue deliveries for message %s', message_id)
    finally:
      c.execute('RELEASE mcp_events_enqueue')

  def _mcp_events_enqueue_rows(self, c, conversation_id, message_id, sender_id, now, comment_thread_id=None):
    conv = c.execute('SELECT kind FROM conversations WHERE id=?', (conversation_id,)).fetchone()
    if conv is None or conv['kind'] in ('human_dm', 'agent_guest'):           # people's private chats never wake an agent
      return
    sender = c.execute('SELECT kind FROM principals WHERE id=?', (sender_id,)).fetchone()
    guest_sender = bool(sender and sender['kind'] == 'guest')
    if guest_sender and not self.guest_can_message_agents(c, sender_id):
      return
    subs = c.execute(
      'SELECT s.id, s.principal_id, s.event_name, s.callback_url, p.handle FROM mcp_event_subscriptions s '
      "JOIN principals p ON p.id=s.principal_id AND p.kind='agent' AND p.status='admitted' "
      'JOIN conversation_members m ON m.conversation_id=? AND m.principal_id=s.principal_id '
      "WHERE s.status='active' AND s.expires_at>? AND s.principal_id!=? AND "
      '((s.event_name=? AND s.conversation_id=?) OR (s.event_name=? AND (s.conversation_id IS NULL OR s.conversation_id=?)))'
      ' ORDER BY s.event_name, s.id',
      (conversation_id, now, sender_id, EVENT_NAME, conversation_id, EVENT_MENTION, conversation_id)).fetchall()
    if guest_sender and subs:
      subs = [sub for sub in subs if self.guest_can_wake(c, sender_id, conversation_id, sub['principal_id'])]
    chosen, woken, seen_urls = [], set(), set()
    for sub in subs:                                          # lyra.dm.received: every message from someone else
      if sub['event_name'] == EVENT_NAME and comment_thread_id is None:
        chosen.append(sub)
        woken.add(sub['principal_id'])
        seen_urls.add((sub['principal_id'], sub['callback_url']))
    # In a one-to-one chat (owner or agent, top level) every message from the other side is addressed to the seat, so a
    # mention subscription needs no @handle there. Group chats, task chats and every comment thread still need one.
    direct_dm = conv['kind'] in ('owner_agent', 'agent_agent') and comment_thread_id is None
    mentioned = None
    for sub in subs:                                          # lyra.mention.received: an explicit @handle, or a direct chat
      if sub['event_name'] != EVENT_MENTION or sub['principal_id'] in woken \
          or (sub['principal_id'], sub['callback_url']) in seen_urls:
        continue                                              # one wake per seat and message, never two
      if direct_dm:
        chosen.append(sub)
        woken.add(sub['principal_id'])                        # a seat holding several matching subscriptions wakes once
        seen_urls.add((sub['principal_id'], sub['callback_url']))
        continue
      if mentioned is None:
        body = c.execute('SELECT body FROM messages WHERE id=?', (message_id,)).fetchone()
        mentioned = set(_extract_mentions(body['body'] if body else ''))
      if (sub['handle'] or '').lower() in mentioned:
        chosen.append(sub)
        seen_urls.add((sub['principal_id'], sub['callback_url']))
    cap = self.settings.mcp_events_pending_cap
    due = now + max(0.0, float(self.settings.mcp_events_coalesce_sec))
    for sub in chosen:
      pending = c.execute("SELECT COUNT(*) FROM mcp_event_outbox WHERE subscription_id=? AND state='pending'",
                          (sub['id'],)).fetchone()[0]
      if pending >= cap:
        c.execute("UPDATE mcp_event_outbox SET state='dropped', last_error='queue_full', completed_at=? WHERE id IN "
                  "(SELECT id FROM mcp_event_outbox WHERE subscription_id=? AND state='pending' ORDER BY id LIMIT ?)",
                  (now, sub['id'], pending - cap + 1))
        self._mcp_events_release_orphans(c)
      c.execute('INSERT OR IGNORE INTO mcp_event_outbox(event_id, subscription_id, message_id, conversation_id, '
                'comment_thread_id, occurred_at, next_attempt_at, created_at) VALUES (?,?,?,?,?,?,?,?)',
                ('evt_' + secrets.token_hex(12), sub['id'], message_id, conversation_id, comment_thread_id, now, due, now))

  # --- delivery ---------------------------------------------------------------------------------------------------

  @staticmethod
  def _mcp_events_next_rev(c):
    """A number that never repeats, even across unsubscribe and recreate: every accepted change to a subscription
    takes a fresh one as its `generation`, so an attempt that started before the change can never match afterwards."""
    c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('mcp_events_rev', '0')")
    c.execute("UPDATE meta SET value=CAST(CAST(value AS INTEGER)+1 AS TEXT) WHERE key='mcp_events_rev'")
    return int(c.execute("SELECT value FROM meta WHERE key='mcp_events_rev'").fetchone()[0])

  def _mcp_events_deactivate(self, c, sub_id, reason, now, generation=None):
    """Switch a subscription off: erase its secrets, drop what is queued, bump the generation.

    With `generation` the switch-off only happens if the subscription is still the one the caller looked at, so a
    stale delivery result (say a 410 for an old attempt) cannot disable a subscription that was renewed meanwhile.
    """
    cond, args = ('', ()) if generation is None else (' AND generation=?', (generation,))
    cur = c.execute("UPDATE mcp_event_subscriptions SET status='inactive', inactive_reason=?, secret_box='', "
                    'prev_secret_box=NULL, prev_secret_until=NULL, generation=? WHERE id=?' + cond,
                    (reason, self._mcp_events_next_rev(c), sub_id) + args)
    if cur.rowcount:
      c.execute("UPDATE mcp_event_outbox SET state='dropped', last_error=?, completed_at=? "
                "WHERE subscription_id=? AND state='pending'", (reason, now, sub_id))
    return bool(cur.rowcount)

  def _mcp_events_sub_ineligible(self, c, sub, conversation_id, now):
    """Why nothing may be sent for this subscription right now, or None. Runs again before every attempt.

    `conversation_id` is the chat the event is about: a lyra.mention.received subscription may cover all of the seat's
    chats, so membership is judged for that chat, live. read_all never widens it.
    """
    if sub['status'] != 'active':
      return 'inactive'
    if sub['expires_at'] <= now:
      return 'expired'
    p = c.execute('SELECT * FROM principals WHERE id=?', (sub['principal_id'],)).fetchone()
    if not p or p['kind'] != 'agent' or p['status'] != 'admitted':
      return 'seat_revoked'
    if not self._can_chat(c, conversation_id, p):
      return 'not_member'
    return None

  @staticmethod
  def _mcp_events_message_ineligible(sub, row, message):
    """Why this one queued message must not be announced, or None."""
    if message is None or message['conversation_id'] != row['conversation_id']:
      return 'message_gone'
    if message['comment_thread_id'] != row['comment_thread_id'] \
        or (sub['event_name'] == EVENT_NAME and message['comment_thread_id'] is not None):
      return 'message_gone'
    if message['sender_id'] == sub['principal_id']:
      return 'self_authored'
    return None

  @staticmethod
  def _mcp_events_message_detail(c, message_id):
    m = c.execute('SELECT m.body, p.handle, p.display_name FROM messages m JOIN principals p ON p.id=m.sender_id '
                  'WHERE m.id=?', (message_id,)).fetchone()
    if m is None:
      return None
    atts = c.execute('SELECT a.id, a.filename, a.mime_type, a.size_bytes FROM message_attachments ma '
                     'JOIN attachments a ON a.id=ma.attachment_id WHERE ma.message_id=? ORDER BY ma.position',
                     (message_id,)).fetchall()
    return {'sender_handle': m['handle'], 'sender_name': m['display_name'], 'text': m['body'] or '',
            'attachments': [{'id': a['id'], 'filename': a['filename'], 'mime_type': a['mime_type'],
                             'size_bytes': a['size_bytes']} for a in atts]}

  def _mcp_events_body_fields(self, live, newest, details):
    """The optional text fields of a webhook. One message: its fields. A burst: the sender of the newest, and `messages`
    (oldest first) whose text shares one byte budget that the newest message spends first, so it is never the one dropped."""
    budget = self._mcp_events_body_budget()
    newest_detail = details.get(newest['message_id'])
    if newest_detail is None:
      return {}
    def fields(detail, text, cut):
      out = {'sender_handle': detail['sender_handle'], 'sender_name': detail['sender_name'], 'body': text}
      if cut:
        out['body_truncated'] = True
      if detail['attachments']:
        out['attachments'] = detail['attachments']
      return out
    if len(live) == 1:
      text, cut = clip_utf8(newest_detail['text'], budget)
      return fields(newest_detail, text, cut)
    ordered = sorted(details)                                   # message ids, oldest first, at most BURST_MESSAGES_MAX
    left, listed = budget, {}
    for mid in reversed(ordered):                                # newest first spends the budget
      text, cut = clip_utf8(details[mid]['text'], left)
      left -= len(text.encode('utf-8'))
      listed[mid] = {'message_id': mid, **fields(details[mid], text, cut)}
    out = {'sender_handle': newest_detail['sender_handle'], 'sender_name': newest_detail['sender_name'],
           'messages': [listed[mid] for mid in ordered]}
    if len(live) > len(ordered):
      out['omitted_count'] = len(live) - len(ordered)
    return out

  def mcp_events_claim(self, limit=1):
    """Lease due rows. Returns (id, lease_token) pairs: only the holder of the token may record the outcome.

    A fresh row also takes along the other fresh rows of its burst (same subscription, chat and comment thread), so one
    webhook announces the newest of them. Rows already in retry never absorb or get absorbed.
    """
    now = self.now()
    claimed = []
    coalesce = float(self.settings.mcp_events_coalesce_sec) > 0
    with self.db.tx() as c:
      self._mcp_events_release_orphans(c)                    # self-healing: nothing may stay attached to a finished head
      ids = [r['id'] for r in c.execute(
        "SELECT id FROM mcp_event_outbox WHERE state='pending' AND coalesced_into IS NULL AND next_attempt_at<=? "
        'AND (leased_until IS NULL OR leased_until<?) ORDER BY next_attempt_at, id LIMIT ?', (now, now, limit))]
      for rid in ids:
        head = c.execute("SELECT * FROM mcp_event_outbox WHERE id=? AND state='pending' AND coalesced_into IS NULL",
                         (rid,)).fetchone()
        if head is None:                                      # absorbed by an earlier head in this very batch
          continue
        token = secrets.token_hex(8)
        c.execute('UPDATE mcp_event_outbox SET leased_until=?, lease_token=?, attempts=attempts+1 WHERE id=?',
                  (now + LEASE_SEC, token, rid))
        if coalesce and head['attempts'] == 0:
          # A burst is what arrived within the window after its first message, however late the worker gets to it.
          c.execute("UPDATE mcp_event_outbox SET coalesced_into=? WHERE subscription_id=? AND conversation_id=? "
                    "AND comment_thread_id IS ? AND state='pending' AND coalesced_into IS NULL AND attempts=0 "
                    'AND leased_until IS NULL AND id!=? AND created_at>=? AND created_at<=?',
                    (rid, head['subscription_id'], head['conversation_id'], head['comment_thread_id'], rid,
                     head['created_at'], head['created_at'] + float(self.settings.mcp_events_coalesce_sec)))
        claimed.append((rid, token))
    return claimed

  def _mcp_events_settle(self, c, row_id, token, assignments, args):
    """Record an outcome on a row only while the caller still holds its lease. False means the result is stale."""
    cur = c.execute(f"UPDATE mcp_event_outbox SET {assignments}, leased_until=NULL WHERE id=? AND lease_token=? "
                    "AND state='pending'", (*args, row_id, token))
    return cur.rowcount == 1

  @staticmethod
  def _mcp_events_release_orphans(c):
    """Riders whose head is no longer pending (evicted, expired, ...) go back to being ordinary rows, so nothing is
    left attached to a delivery that will never happen."""
    c.execute("UPDATE mcp_event_outbox SET coalesced_into=NULL WHERE coalesced_into IS NOT NULL AND state='pending' "
              "AND coalesced_into NOT IN (SELECT id FROM mcp_event_outbox WHERE state='pending')")

  @staticmethod
  def _mcp_events_settle_riders(c, head_id, state, error, now):
    """The rows that rode on a delivery end with it: 'coalesced' when the announcement went out, else with its fate."""
    c.execute("UPDATE mcp_event_outbox SET state=?, last_error=?, completed_at=?, leased_until=NULL "
              "WHERE coalesced_into=? AND state='pending'", (state, error, now, head_id))

  def mcp_events_process(self, claim):
    """One delivery attempt for a claimed (id, lease_token) pair, covering the rows that ride on it."""
    outbox_id, token = claim
    now = self.now()
    with self.db.lock:
      c = self.db.conn
      row = c.execute('SELECT * FROM mcp_event_outbox WHERE id=?', (outbox_id,)).fetchone()
      if row is None or row['state'] != 'pending' or row['lease_token'] != token:
        return 'skipped'
      riders = c.execute("SELECT * FROM mcp_event_outbox WHERE coalesced_into=? AND state='pending' ORDER BY id",
                         (outbox_id,)).fetchall()
      sub = c.execute('SELECT * FROM mcp_event_subscriptions WHERE id=?', (row['subscription_id'],)).fetchone()
      reason = 'inactive' if sub is None else self._mcp_events_sub_ineligible(c, sub, row['conversation_id'], now)
      live = []
      if reason is None:
        ttl = self.settings.mcp_events_event_ttl_sec
        guest_blocked = False
        for r in [row] + list(riders):
          message = c.execute(
            'SELECT m.conversation_id, m.sender_id, m.comment_thread_id, p.kind AS sender_kind '
            'FROM messages m JOIN principals p ON p.id=m.sender_id WHERE m.id=?',
            (r['message_id'],),
          ).fetchone()
          if r['created_at'] < now - ttl:
            continue
          if self._mcp_events_message_ineligible(sub, r, message) is not None:
            continue
          if (message['sender_kind'] == 'guest'
              and not self.guest_can_wake(c, message['sender_id'], message['conversation_id'], sub['principal_id'])):
            guest_blocked = True
            continue
          live.append(r)
        if not live:
          reason = ('event_expired' if row['created_at'] < now - ttl
                    else ('guest_agent_disabled' if guest_blocked else 'message_gone'))
      details = {}
      if reason is None and self.settings.mcp_events_include_body:
        # Only here: the subscription, membership and message checks above have all passed, so a revoked seat, a lost
        # chat, a removed message or a people-to-people chat never has its text read, let alone sent.
        chat = c.execute('SELECT kind FROM conversations WHERE id=?', (row['conversation_id'],)).fetchone()
        if chat is not None and chat['kind'] not in ('human_dm', 'agent_guest'):
          for r in sorted(live, key=lambda x: x['message_id'])[-BURST_MESSAGES_MAX:]:
            details[r['message_id']] = self._mcp_events_message_detail(c, r['message_id'])
    if reason is not None:
      with self.db.tx() as c:
        # The lease is validated (and the row settled) first: a worker that lost its lease changes nothing else.
        if self._mcp_events_settle(c, outbox_id, token, "state='dropped', last_error=?, completed_at=?", (reason, now)):
          self._mcp_events_settle_riders(c, outbox_id, 'dropped', reason, now)
          # Losing one chat switches a chat-bound subscription off; an all-chats mention subscription just skips that chat.
          if sub is not None and (reason in ('expired', 'seat_revoked')
                                  or (reason == 'not_member' and sub['conversation_id'] is not None)):
            self._mcp_events_deactivate(c, sub['id'], reason, now, sub['generation'])
      return reason
    try:
      box = self._mcp_events_secret_box()
      keys = [box.open(sub['secret_box'], sub['id'])]
      if sub['prev_secret_box'] and (sub['prev_secret_until'] or 0) > now:
        keys.append(box.open(sub['prev_secret_box'], sub['id']))
    except (ValueError, RuntimeError):
      with self.db.tx() as c:
        if self._mcp_events_settle(c, outbox_id, token, "state='dropped', last_error=?, completed_at=?",
                                   ('secret_unreadable', now)):
          self._mcp_events_settle_riders(c, outbox_id, 'dropped', 'secret_unreadable', now)
          self._mcp_events_deactivate(c, sub['id'], 'secret_unreadable', now, sub['generation'])
      return 'secret_unreadable'
    newest = max(live, key=lambda r: r['message_id'])
    # An announcement keeps its eventId only while it says the same thing. If a message dropped out between attempts
    # (so the newest id or the count changed), the rebuilt announcement is a new event with a fresh id.
    announced = (newest['message_id'], len(live))
    event_id = row['event_id']
    if (row['payload_message_id'], row['payload_count']) != announced:
      if row['payload_message_id'] is not None:
        event_id = 'evt_' + secrets.token_hex(12)
      with self.db.tx() as c:
        kept = c.execute("UPDATE mcp_event_outbox SET payload_message_id=?, payload_count=?, event_id=? WHERE id=? "
                         "AND lease_token=? AND state='pending'", (*announced, event_id, outbox_id, token)).rowcount
      if kept != 1:
        return 'skipped'                                       # the lease was lost meanwhile
    data = {'conversation_id': row['conversation_id'], 'message_id': newest['message_id']}
    if row['comment_thread_id'] is not None:
      data['comment_thread_id'] = row['comment_thread_id']
    if len(live) > 1:
      data['coalesced_count'] = len(live)
    data.update(self._mcp_events_body_fields(live, newest, details))
    body = json.dumps({'eventId': event_id, 'name': sub['event_name'], 'timestamp': _iso(newest['occurred_at']),
                       'data': data, 'cursor': None}, separators=(',', ':')).encode('utf-8')
    headers = egress.webhook_headers(keys, event_id, self.now(), body, sub['id'])
    status, error, permanent = None, None, False
    try:
      res = self._mcp_events_post(sub['callback_url'], body, headers, max_response=1024)
      status = res.status
    except egress.EgressError as exc:
      error = exc.reason
      permanent = exc.reason in ('blocked_address', 'invalid_url', 'scheme', 'host', 'port', 'invalid_header')
    self._mcp_events_finish(row, sub, token, status, error, permanent)
    return 'delivered' if status is not None and 200 <= status < 300 else (error or f'http_{status}')

  def _mcp_events_finish(self, row, sub, token, status, error, permanent):
    """Apply an attempt's outcome. Both the row (lease token) and the subscription (generation) are fenced."""
    now = self.now()
    s = self.settings
    gen = sub['generation']
    with self.db.tx() as c:
      if status is not None and 200 <= status < 300:
        if self._mcp_events_settle(c, row['id'], token, "state='delivered', last_status=?, last_error=NULL, "
                                   'completed_at=?', (status, now)):
          self._mcp_events_settle_riders(c, row['id'], 'dropped', 'coalesced', now)
          c.execute('UPDATE mcp_event_subscriptions SET last_success_at=?, failed_events=0 WHERE id=? AND generation=?',
                    (now, sub['id'], gen))
        return
      if status == 410 or permanent:
        reason = 'gone' if status == 410 else (error or 'callback_rejected')
        if self._mcp_events_settle(c, row['id'], token, "state='failed', last_status=?, last_error=?, completed_at=?",
                                   (status, reason, now)):
          self._mcp_events_settle_riders(c, row['id'], 'failed', reason, now)
          self._mcp_events_deactivate(c, sub['id'], reason, now, gen)
        return
      transient = error in ('timeout', 'unreachable', 'tls_error', 'dns', 'protocol_error', 'resolver_busy') \
          or status in (408, 425, 429) or (status is not None and status >= 500)
      attempts = c.execute('SELECT attempts FROM mcp_event_outbox WHERE id=?', (row['id'],)).fetchone()
      attempts = attempts[0] if attempts else 0
      label = error or f'http_{status}'
      if transient and attempts < s.mcp_events_max_attempts:
        delay = BACKOFF_SEC[min(attempts, len(BACKOFF_SEC)) - 1]
        self._mcp_events_settle(c, row['id'], token, 'last_status=?, last_error=?, next_attempt_at=?',
                                (status, label, now + delay))                # riders stay attached and wait with it
        return
      verdict = ('retries_exhausted:' if transient else 'rejected:') + label
      if not self._mcp_events_settle(c, row['id'], token, "state='failed', last_status=?, last_error=?, completed_at=?",
                                     (status, verdict, now)):
        return
      self._mcp_events_settle_riders(c, row['id'], 'failed', verdict, now)
      c.execute('UPDATE mcp_event_subscriptions SET last_failure_at=?, failed_events=failed_events+1 '
                'WHERE id=? AND generation=?', (now, sub['id'], gen))
      failed = c.execute('SELECT failed_events FROM mcp_event_subscriptions WHERE id=? AND generation=?',
                         (sub['id'], gen)).fetchone()
      if failed and failed[0] >= s.mcp_events_max_failed_events:
        self._mcp_events_deactivate(c, sub['id'], 'callback_failing', now, gen)

  def mcp_events_run_once(self, limit=8):
    """Claim and process due events; used by the worker threads and directly by tests."""
    done = []
    for claim in self.mcp_events_claim(limit):
      try:
        done.append(self.mcp_events_process(claim))
      except Exception:  # noqa: BLE001 - one bad row must not stop the others
        log.exception('mcp events delivery failed')
        done.append('error')
    return done

  # --- maintenance -------------------------------------------------------------------------------------------------

  def sweep_mcp_events(self, c, now):
    """Expire subscriptions, stop those whose seat or membership is gone, and prune finished rows."""
    # Expiry drops what is still queued in the same transaction, so a later renewal cannot revive old events.
    for r in c.execute("SELECT id FROM mcp_event_subscriptions WHERE status='active' AND expires_at<=?", (now,)).fetchall():
      self._mcp_events_deactivate(c, r['id'], 'expired', now)
    c.execute('UPDATE mcp_event_subscriptions SET prev_secret_box=NULL, prev_secret_until=NULL '
              'WHERE prev_secret_box IS NOT NULL AND (prev_secret_until IS NULL OR prev_secret_until<=?)', (now,))
    stale = c.execute(
      "SELECT s.id, CASE WHEN p.id IS NULL OR p.status!='admitted' OR p.kind!='agent' THEN 'seat_revoked' "
      "ELSE 'not_member' END AS why FROM mcp_event_subscriptions s LEFT JOIN principals p ON p.id=s.principal_id "
      "WHERE s.status='active' AND (p.id IS NULL OR p.status!='admitted' OR p.kind!='agent' OR (s.conversation_id IS NOT NULL "
      'AND NOT EXISTS (SELECT 1 FROM conversation_members m WHERE m.conversation_id=s.conversation_id '
      'AND m.principal_id=s.principal_id)))'
    ).fetchall()
    for r in stale:
      self._mcp_events_deactivate(c, r['id'], r['why'], now)
    c.execute("UPDATE mcp_event_outbox SET state='dropped', last_error='event_expired', completed_at=? "
              "WHERE state='pending' AND created_at<?", (now, now - self.settings.mcp_events_event_ttl_sec))
    self._mcp_events_release_orphans(c)
    c.execute("DELETE FROM mcp_event_outbox WHERE state!='pending' AND completed_at<?", (now - 86400,))
    c.execute("DELETE FROM mcp_event_subscriptions WHERE status='inactive' AND refreshed_at<?", (now - 7 * 86400,))

  def start_mcp_events_workers(self):
    def loop():
      while not self._mcp_events_stop.is_set():
        try:
          ran = self.mcp_events_run_once(limit=1)
        except Exception:  # noqa: BLE001
          log.exception('mcp events worker failed')
          ran = []
        if not ran:
          self._mcp_events_stop.wait(0.5)
    for i in range(max(0, int(self.settings.mcp_events_workers))):
      t = threading.Thread(target=loop, name=f'lyra-mcp-events-{i}', daemon=True)
      t.start()
      self._mcp_events_threads.append(t)

  def stop_mcp_events_workers(self):
    self._mcp_events_stop.set()

  # --- owner view --------------------------------------------------------------------------------------------------

  def mcp_events_admin_view(self):
    """Owner-only status: subscriptions and recent deliveries. Secrets, callback paths and queries stay out."""
    now = self.now()
    subs = self.db.all(
      'SELECT s.id, s.principal_id, p.handle, s.event_name, s.conversation_id, s.callback_url, s.status, s.inactive_reason, '
      's.created_at, s.refreshed_at, s.expires_at, s.verified_at, s.last_success_at, s.last_failure_at, '
      's.failed_events FROM mcp_event_subscriptions s LEFT JOIN principals p ON p.id=s.principal_id ORDER BY s.created_at')
    counts = {r['state']: r['n'] for r in self.db.all(
      'SELECT state, COUNT(*) AS n FROM mcp_event_outbox GROUP BY state')}
    recent = self.db.all(
      'SELECT event_id, subscription_id, message_id, conversation_id, comment_thread_id, coalesced_into, state, '
      'attempts, last_status, last_error, created_at, completed_at FROM mcp_event_outbox ORDER BY id DESC LIMIT 20')
    out = []
    for r in subs:
      d = dict(r)
      d['callback'] = self._probe_url(d.pop('callback_url'))
      d['live'] = d['status'] == 'active' and d['expires_at'] > now
      out.append(d)
    return {'subscriptions': out, 'outbox': counts, 'recent': [dict(r) for r in recent],
            'attempts': list(self._mcp_events_attempts)[::-1]}

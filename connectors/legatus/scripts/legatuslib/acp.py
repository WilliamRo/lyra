"""One ACP v1 session. The host persists its id and supplies each new turn."""

import asyncio
from collections import Counter
from pathlib import Path
import re
import time

from .agy_usage import AgyUsage
from . import dsh_usage
from .events import DEFAULT_SHOW_PROGRAM_NAMES, ThoughtHeadline, cancel_reply, normalize
from .guardrails import ActiveTools
from .jsonrpc import Connection, RpcError, TransportError
from .policy import is_user_question, permission_choice, reject_choice
from .verification import VERIFICATION_ERROR_KIND, detect_provider_error_verification
from .versions import Incompatible, token


STOP_REASONS = {'end_turn', 'max_tokens', 'max_turn_requests', 'refusal', 'cancelled'}
KNOWN_UPDATES = {'notice', 'agent_thought_chunk', 'agent_message_chunk', 'tool_call', 'tool_call_update', 'plan',
                 'usage_update', 'config_option_update', 'current_mode_update', 'session_info_update'}
COMPACT_ACK_STARTED = 'Context compaction started'
COMPACT_ACK_RUNNING = 'A context compaction is already running.'
COMPACT_ACK_FAILED = '/compact failed:'
COMPACT_DONE_PREFIX = 'Compaction completed.'
COMPACT_CANCELLED_PREFIX = 'Compaction cancelled.'
COMPACT_BLOCKED_PREFIX = 'Compaction is blocked'
COMPACT_AUTO_PREFIX = 'Compacting conversation context'
COMPACT_SUPPRESS_PREFIXES = (
    COMPACT_ACK_STARTED,
    COMPACT_ACK_RUNNING,
    COMPACT_ACK_FAILED,
    COMPACT_DONE_PREFIX,
    COMPACT_CANCELLED_PREFIX,
    COMPACT_BLOCKED_PREFIX,
    COMPACT_AUTO_PREFIX,
)
COMPACT_STAT_PREFIXES = tuple(newline + '- ' + label + ': '
                              for newline in ('', '\n', '\r\n')
                              for label in ('Messages compacted', 'Tokens before', 'Tokens after'))
COMPACT_STAT_ROW = re.compile('(?:' + '|'.join(map(re.escape, COMPACT_STAT_PREFIXES)) + ')[0-9]+')


class AcpSession:
  CANCEL_GRACE = 10
  TERMINATE_GRACE = 5

  def __init__(self, workspace, on_event, policy='read_only', control_timeout=30, prepare_prompt=None,
               hide_tag=None, env=None, show_program_names=DEFAULT_SHOW_PROGRAM_NAMES, work_steps=None,
               on_config_update=None, required_mode=None, pre_open=None, compact_mode='sync'):
    if compact_mode not in ('sync', 'async'):
      raise ValueError('unknown compact_mode')
    self.workspace = Path(workspace).resolve()
    self.prepare_prompt = prepare_prompt
    self.hide_tag = hide_tag
    self.show_program_names = show_program_names
    self.work_steps = work_steps
    self._thought = ThoughtHeadline()
    self.env = env
    self.on_event = on_event
    self.on_config_update = on_config_update
    self.required_mode = required_mode
    self.pre_open = pre_open
    self.compact_mode = compact_mode
    if policy not in ('read_only', 'deny_all', 'workspace_write', 'allow_all', 'full_access'):
      raise ValueError('unknown permission policy')
    self.policy = policy
    self.control_timeout = control_timeout
    self.connection = None
    self.version = None
    self.protocol = None
    self.probe_observer = None
    self.session_id = None
    self.capabilities = {}
    self.auth_methods = []
    self.models = {}
    self.modes = {}
    self.unknown_updates = Counter()
    self.last_update = None
    self._chunks = None
    self._usage = {}
    self._meter = None
    self._dsh_failed = False  # Only a failed measurement carries over to a replacement connection.
    self._agy_profile = None
    self._live_context_tokens = None
    self._saw_usage_update = False
    self._launch = None
    self._failures = 0
    self._active = False
    self._turn_done = None
    self._local_stop = None
    self.config_options = []
    self._config_options_seq = 0
    self._mode_seq = 0
    self.compact_advertised = None
    self._opening_commands = None
    self._opening_config_options = None
    self._opening_mode = None
    self._awaiting_prompt_after_load = False
    self._tool_calls = {}          # details of every call of the turn, kept after it ends
    self.tools = ActiveTools()     # only the calls that still run
    self._compacting = False
    self._pending_notice = ''
    self._stat_prefix = None
    self._in_stat_count = False
    self._compact_ack_chunks = None
    self._compact_buf = ''
    self._compact_result = None
    self._compact_prompt_done = False

  async def open(self, argv, *, log_path, profile_dir=None, profile_arg='--gemini-dir', resume_id=None):
    if self.connection is not None:
      raise RuntimeError('session already open')
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(arg, str) for arg in argv):
      raise ValueError('command must be a nonempty argv')
    command = list(argv)
    self._agy_profile = profile_dir if profile_arg else (self.env or {}).get('GEMINI_DIR') or profile_dir
    if profile_dir is not None and profile_arg:
      command += [profile_arg, str(Path(profile_dir).expanduser())]
    self._launch = (command, log_path)
    try:
      return await self._connect(resume_id)
    except BaseException:
      self._launch = None
      raise

  async def _connect(self, resume_id):
    if self._launch is None:
      raise TransportError('session_closed')
    if self.pre_open is not None:
      try:
        self.pre_open()
      except ValueError:
        raise TransportError('kimi_profile_unsafe') from None
    command, log_path = self._launch
    self.version = None
    self.protocol = None
    self.compact_advertised = None
    self._opening_commands = {}
    self._opening_config_options = {}
    self._opening_mode = {}
    self._meter = None
    self._awaiting_prompt_after_load = False
    self._tool_calls = {}
    self._live_context_tokens = None
    self._saw_usage_update = False
    self._config_options_seq = 0
    self._mode_seq = 0
    self.connection = await Connection.open(command, self.workspace, log_path, self._notification, self._request,
                                            env=self.env, observer=self.probe_observer)
    try:
      init = await self._control('initialize', {
        'protocolVersion': 1, 'clientCapabilities': {
          'fs': {'readTextFile': False, 'writeTextFile': False}, 'terminal': False, 'session': {'notices': {}}}})
      self.protocol = init.get('protocolVersion')
      if type(self.protocol) is not int or self.protocol != 1:
        label = str(self.protocol) if type(self.protocol) is int else 'unknown'
        raise Incompatible('unsupported_protocol:' + label)
      info = init.get('agentInfo')
      self.version = token(info.get('version')) if isinstance(info, dict) else None
      self.capabilities = init.get('agentCapabilities') or {}
      self.auth_methods = init.get('authMethods') or []
      params = {'cwd': str(self.workspace), 'mcpServers': []}
      dsh = isinstance(info, dict) and info.get('name') == dsh_usage.AGENT
      sessions = self.capabilities.get('sessionCapabilities')
      can_resume = dsh and isinstance(sessions, dict) and isinstance(sessions.get('resume'), dict)
      resumed = resume_id is not None and (can_resume or self.capabilities.get('loadSession') is True)
      if resumed:
        # Some providers deliver load usage just after the reply. It is still
        # replay until the client sends the first ordinary prompt.
        self._awaiting_prompt_after_load = True
        method = 'session/resume' if can_resume else 'session/load'
        info = await self._control(method, dict(params, sessionId=resume_id))
        self.session_id = resume_id
      else:
        info = await self._control('session/new', params)
        self.session_id = info['sessionId']
      if not isinstance(self.session_id, str) or not self.session_id:
        raise TransportError('protocol_error')
      self.compact_advertised = self._opening_commands.get(self.session_id)
      self._opening_commands = None
      self.models = info.get('models') or {}
      self.modes = dict(info.get('modes')) if isinstance(info.get('modes'), dict) else {}
      reply_seq = getattr(self.connection, 'last_response_seq', 0)
      options = info.get('configOptions')
      opening = self._opening_config_options.get(self.session_id)
      # Preserve wire order: a newer config_option_update buffered behind session/new|load in the
      # same pipe read wins over the reply; an omitted reply field retains an earlier update, while
      # an explicitly supplied reply list (including []) overrides an earlier update.
      if opening is not None and (opening[0] > reply_seq or not isinstance(options, list)):
        self.config_options = list(opening[1])
        self._config_options_seq = opening[0]
      elif isinstance(options, list):
        self.config_options = list(options)
        self._config_options_seq = reply_seq
      else:
        self.config_options = []
        self._config_options_seq = reply_seq
      self._opening_config_options = None
      opening_mode = self._opening_mode.get(self.session_id)
      if opening_mode is not None and (opening_mode[0] >= reply_seq or not self.modes.get('currentModeId')):
        self.modes['currentModeId'] = opening_mode[1]
        self._mode_seq = opening_mode[0]
      else:
        self._mode_seq = reply_seq
      self._opening_mode = None
      await self._ensure_required_mode()
      agent = init.get('agentInfo')
      if isinstance(agent, dict) and agent.get('name') == 'Antigravity ACP Server':
        self._meter = await asyncio.to_thread(AgyUsage.detect, self.session_id, self._agy_profile, self.env,
                                              resumed=resumed)
      elif dsh:
        self._meter = await asyncio.to_thread(dsh_usage.DshUsage, self.session_id, self.workspace, self.env,
                                              resumed=resumed, failed=self._dsh_failed)
      self.on_event({'kind': 'session.opened', 'resumed': resumed})
      return self.session_id
    except (RpcError, TransportError, OSError, asyncio.TimeoutError) as exc:
      conn = self.connection
      stderr_cat = None
      if getattr(exc, 'kind', None) != VERIFICATION_ERROR_KIND and conn is not None and hasattr(conn, 'recent_stderr_text'):
        stderr_cat = detect_provider_error_verification(conn.recent_stderr_text())
      await self._disconnect()
      if stderr_cat:
        raise TransportError(VERIFICATION_ERROR_KIND, verification_category=stderr_cat) from exc
      raise
    except BaseException:
      await self._disconnect()
      raise

  async def _control(self, method, params):
    return await self.connection.request(method, params, timeout=self.control_timeout)

  def _has_model_select(self):
    return any(isinstance(option, dict) and option.get('type') == 'select' and option.get('category') == 'model'
               for option in self.config_options)

  def _option_category(self, config_id):
    for option in self.config_options:
      if isinstance(option, dict) and option.get('id') == config_id:
        return option.get('category')
    return None

  def _active_model_id(self):
    for option in self.config_options:
      if isinstance(option, dict) and option.get('type') == 'select' and option.get('category') == 'model':
        current = option.get('currentValue')
        if isinstance(current, str) and current:
          return current
    current = self.models.get('currentModelId')
    return current if isinstance(current, str) and current else None

  @property
  def can_set_model(self):
    return bool(self.models.get('availableModels')) or self._has_model_select()

  async def set_model(self, model_id):
    if not self.models.get('availableModels'):
      raise TransportError('unsupported')
    if self._chunks is not None or self._compacting:
      raise RuntimeError('model switching requires an idle session')
    connection = self.connection
    await self._control('session/set_model', {'sessionId': self.session_id, 'modelId': model_id})
    if self.connection is not connection or connection.closed:
      raise TransportError('model_connection_changed')
    self.models['currentModelId'] = model_id

  async def set_config_option(self, config_id, value):
    if self._chunks is not None or self._compacting:
      raise RuntimeError('model switching requires an idle session')
    if not isinstance(value, str):
      raise TypeError('config option value must be a string')
    connection = self.connection
    category = self._option_category(config_id)
    result = await self._control('session/set_config_option', {
      'sessionId': self.session_id, 'configId': config_id, 'value': value})
    if self.connection is not connection or connection.closed:
      raise TransportError('model_connection_changed')
    reply_seq = getattr(connection, 'last_response_seq', 0)
    if isinstance(result, dict) and isinstance(result.get('configOptions'), list) and reply_seq >= self._config_options_seq:
      self.config_options = list(result['configOptions'])
      self._config_options_seq = reply_seq
    if category == 'model':
      for option in self.config_options:
        if isinstance(option, dict) and option.get('id') == config_id and isinstance(option.get('currentValue'), str):
          self.models['currentModelId'] = option['currentValue']
          break
    return result

  def _mode_option(self):
    for option in self.config_options:
      if isinstance(option, dict) and option.get('type') == 'select' and option.get('category') == 'mode':
        return option
    return None

  def _mode_holds(self, expected):
    modes_id = self.modes.get('currentModeId') if isinstance(self.modes, dict) else None
    opt = self._mode_option()
    opt_id = opt.get('currentValue') if isinstance(opt, dict) else None
    reported = [v for v in (modes_id, opt_id) if isinstance(v, str) and v]
    return bool(reported) and all(v == expected for v in reported)

  async def _ensure_required_mode(self):
    if not self.required_mode or self._mode_holds(self.required_mode):
      return
    conn = self.connection
    if conn is None or conn.closed:
      raise TransportError('unsafe_provider_mode')
    opt = self._mode_option()
    try:
      if isinstance(opt, dict) and isinstance(opt.get('id'), str) and opt['id']:
        res = await self._control('session/set_config_option', {
          'sessionId': self.session_id, 'configId': opt['id'], 'value': self.required_mode})
        if self.connection is conn and not conn.closed:
          reply_seq = getattr(conn, 'last_response_seq', 0)
          if isinstance(res, dict) and isinstance(res.get('configOptions'), list) and reply_seq >= self._config_options_seq:
            self.config_options = list(res['configOptions'])
            self._config_options_seq = reply_seq
          new_opt = self._mode_option()
          if isinstance(new_opt, dict) and new_opt.get('currentValue') == self.required_mode and reply_seq >= self._mode_seq:
            self.modes['currentModeId'] = self.required_mode
            self._mode_seq = reply_seq
      else:
        await self._control('session/set_mode', {'sessionId': self.session_id, 'modeId': self.required_mode})
    except (RpcError, TransportError, OSError, asyncio.TimeoutError):
      raise TransportError('unsafe_provider_mode') from None
    if self.connection is not conn or conn.closed or not self._mode_holds(self.required_mode):
      raise TransportError('unsafe_provider_mode')

  def _cache_tool_call(self, update):
    ident = update.get('toolCallId')
    if not isinstance(ident, str) or not ident:
      return
    entry = self._tool_calls.get(ident)
    if entry is None:
      if len(self._tool_calls) >= 512:
        self._tool_calls.pop(next(iter(self._tool_calls)))
      entry = {}
      self._tool_calls[ident] = entry
    if isinstance(update.get('kind'), str) and update['kind']:
      entry['kind'] = update['kind']
    if update.get('rawInput') is not None:
      entry['rawInput'] = update['rawInput']
    if isinstance(update.get('locations'), list) and update['locations']:
      entry['locations'] = update['locations']
    if isinstance(update.get('title'), str) and update['title']:
      if update['title'] == 'AskUserQuestion':
        entry['user_question'] = True
      entry['title'] = update['title']

  def _request(self, method, params):
    if method != 'session/request_permission':
      raise RpcError(-32601)
    if not self._active or params.get('sessionId') != self.session_id:
      return {'outcome': {'outcome': 'cancelled'}}
    self.last_update = time.monotonic()
    self._flush_reply_text()
    raw_call = params.get('toolCall', {})
    call = dict(raw_call) if isinstance(raw_call, dict) else {}
    ident = call.get('toolCallId')
    cached = self._tool_calls.get(ident) if isinstance(ident, str) and ident else None
    if cached:
      for key in ('kind', 'rawInput', 'locations', 'title'):
        val = call.get(key)
        missing = (val is None) or (key == 'locations' and not val) or (key in ('kind', 'title') and not (isinstance(val, str) and val))
        if missing and key in cached:
          call[key] = cached[key]
    options = params.get('options')
    if (cached and cached.get('user_question')) or is_user_question(call, options):
      return reject_choice(options)
    reply, granted = permission_choice(call, options, self.policy, workspace=self.workspace)
    kind = call.get('kind') if isinstance(call, dict) else None
    if isinstance(ident, str) and ident:
      event = {'kind': 'approval.decided', 'id': ident, 'tool': kind, 'denied': not granted, 'policy': self.policy}
      self.tools.on_event(event)
      self.on_event(event)
    return reply

  def _notification(self, method, params):
    if method != 'session/update':
      return
    update = params.get('update')
    if not isinstance(update, dict):
      return
    kind = update.get('sessionUpdate')
    if not isinstance(kind, str):
      return
    sid = params.get('sessionId')
    if kind == 'available_commands_update' and isinstance(sid, str):
      commands = update.get('availableCommands')
      if isinstance(commands, list):
        compact = any(isinstance(command, dict) and command.get('name') == 'compact' for command in commands)
        if self._opening_commands is not None:
          # new/load may announce its commands before the matching RPC result.
          self._opening_commands[sid] = compact
        elif sid == self.session_id:
          self.compact_advertised = compact
      return
    if kind == 'config_option_update':
      options = update.get('configOptions')
      if isinstance(options, list):
        seq = getattr(self.connection, 'inbound_seq', 0)
        if self._opening_config_options is not None and isinstance(sid, str) and sid:
          self._opening_config_options[sid] = (seq, list(options))
        elif self.session_id and sid == self.session_id:
          self.config_options = list(options)
          self._config_options_seq = seq
          if self.on_config_update is not None:
            self.on_config_update()
      return
    if kind == 'current_mode_update':
      mode_id = update.get('currentModeId')
      if isinstance(mode_id, str) and mode_id:
        seq = getattr(self.connection, 'inbound_seq', 0)
        if self._opening_mode is not None and isinstance(sid, str) and sid:
          self._opening_mode[sid] = (seq, mode_id)
        elif self.session_id and sid == self.session_id:
          self.modes['currentModeId'] = mode_id
          self._mode_seq = seq
      return
    if kind == 'session_info_update':
      return
    if not self.session_id or sid != self.session_id:
      return
    self._note_live_context(params)
    if kind not in KNOWN_UPDATES:
      self.unknown_updates[kind] += 1
      return
    if kind == 'usage_update':
      if self._awaiting_prompt_after_load or self._compacting:
        return
      self._saw_usage_update = True
      for event in normalize(update, self.workspace):
        if event['kind'] == 'usage':
          if self._active:
            self._usage = event['usage']
            self.last_update = time.monotonic()
          self.on_event(event)
      return
    if self._compacting:
      if self.compact_mode == 'async' and kind == 'agent_message_chunk':
        content = update.get('content')
        text = content.get('text') if isinstance(content, dict) and content.get('type') == 'text' else None
        if isinstance(text, str):
          self._observe_compact_chunk(text)
      return
    if not self._active:
      return  # History replayed during session/load belongs to an earlier turn.
    self.last_update = time.monotonic()
    if self.compact_mode == 'async' and kind == 'agent_message_chunk':
      content = update.get('content')
      text = content.get('text') if isinstance(content, dict) and content.get('type') == 'text' else None
      if isinstance(text, str):
        self._async_reply_chunk(text)
        return
    # Metadata and usage updates returned above. A substantive step ends the current text run.
    self._flush_reply_text()
    if kind in ('tool_call', 'tool_call_update'):
      self._cache_tool_call(update)
    self._dispatch_update(update)

  def _dispatch_update(self, update):
    for event in normalize(update, self.workspace, hide_tag=self.hide_tag, thought=self._thought,
                           show_program_names=self.show_program_names,
                           steps=self.work_steps() if self.work_steps else None):
      if event['kind'] == 'message.delta':
        self._chunks.append(event['text'])
      if event['kind'] == 'usage':
        self._usage = event['usage']
      self.tools.on_event(event)
      self.on_event(event)

  def _async_reply_chunk(self, text):
    if self._stat_prefix is not None:
      text = self._strip_compact_stats(text)
    while text:
      combined = self._pending_notice + text
      candidate = combined.lstrip()
      if candidate.startswith(COMPACT_DONE_PREFIX):
        self._pending_notice = ''
        self.on_event({'kind': 'session.compacted'})
        self._stat_prefix = ''
        text = self._strip_compact_stats(candidate[len(COMPACT_DONE_PREFIX):])
      elif candidate.startswith(COMPACT_SUPPRESS_PREFIXES):
        self._pending_notice = ''
        return
      elif candidate and any(prefix.startswith(candidate) for prefix in COMPACT_SUPPRESS_PREFIXES):
        self._pending_notice = combined
        return
      elif self._pending_notice:
        self._emit_reply_text(self._pending_notice)
        self._pending_notice = ''
      else:
        self._emit_reply_text(text)
        return

  def _strip_compact_stats(self, text):
    """After a completion, consume only known numeric rows. Return unmatched reply text verbatim."""
    text = self._stat_prefix + text
    self._stat_prefix = ''
    if self._in_stat_count:
      text = text.lstrip('0123456789')
      if not text:
        return ''
      self._in_stat_count = False
    pos = 0
    while match := COMPACT_STAT_ROW.match(text, pos):
      pos = match.end()
      if pos == len(text):
        # The next chunk can continue this number. No need to store any of its digits.
        self._in_stat_count = True
        return ''
    tail = text[pos:]
    if any(prefix.startswith(tail) for prefix in COMPACT_STAT_PREFIXES):
      self._stat_prefix = tail
      return ''
    self._stat_prefix = None
    return tail

  def _emit_reply_text(self, text):
    self._dispatch_update({'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': text}})

  def _flush_reply_text(self):
    # An incomplete label belongs to the current step. A confirmed count ends here as well.
    if self._pending_notice:
      self._emit_reply_text(self._pending_notice)
    if self._stat_prefix and self._stat_prefix.strip('\r\n'):
      self._emit_reply_text(self._stat_prefix)
    self._pending_notice = ''
    self._stat_prefix = None
    self._in_stat_count = False

  def _context_window(self):
    model_id = self._active_model_id()
    for entry in self.models.get('availableModels') or []:
      if not isinstance(entry, dict) or entry.get('modelId') != model_id:
        continue
      entry_meta = entry.get('_meta')
      if isinstance(entry_meta, dict):
        size = entry_meta.get('totalContextTokens')
        if type(size) is int and size > 0:
          return size
      break
    return None

  def _note_live_context(self, params):
    # Grok puts the current window occupancy on every session/update. The prompt
    # result's usage.totalTokens is the sum of every API call in the turn.
    if self._awaiting_prompt_after_load or self._compacting or not self._active or self._saw_usage_update:
      return
    meta = params.get('_meta') if isinstance(params, dict) else None
    if not isinstance(meta, dict):
      return
    used = meta.get('totalTokens')
    if type(used) is not int or used <= 0 or used == self._live_context_tokens:
      return
    self._live_context_tokens = used
    size = self._context_window()
    self._usage = {'used': used, **({'size': size} if size is not None else {})}
    self.on_event({'kind': 'usage', 'usage': self._usage})

  def _note_prompt_usage(self, result):
    if self._usage or not isinstance(result, dict):
      return
    meta = result.get('_meta')
    if not isinstance(meta, dict):
      return
    usage = meta.get('usage')
    if not isinstance(usage, dict):
      return
    used = usage.get('totalTokens')
    if type(used) is not int or used <= 0:
      return
    size = self._context_window()
    self._usage = {'used': used, **({'size': size} if size is not None else {})}
    self.on_event({'kind': 'usage', 'usage': self._usage})

  def _finish(self, reason):
    cancel_reason = 'interrupt' if self._local_stop is not None and self._local_stop.is_set() else None
    if cancel_reason is not None:
      reply = cancel_reply(cancel_reason)
      reason = 'cancelled'
    else:
      self._flush_reply_text()
      reply = ''.join(self._chunks)
    self.on_event({'kind': 'message.final', 'text': reply})
    self.on_event({'kind': 'turn.finished', 'stop_reason': reason, 'usage': self._usage,
                   'cancel_reason': cancel_reason})

  def _observe_compact_chunk(self, text):
    if self._compact_result is None or self._compact_result.done():
      return
    stripped = text.lstrip()
    if stripped.startswith(COMPACT_DONE_PREFIX):
      self._compact_result.set_result('ok')
      return
    if stripped.startswith(COMPACT_CANCELLED_PREFIX) or stripped.startswith(COMPACT_BLOCKED_PREFIX):
      self._compact_result.set_result('rejected')
      return
    if not self._compact_prompt_done:
      if self._compact_ack_chunks is not None:
        self._compact_ack_chunks.append(text)
      return
    self._compact_buf = (self._compact_buf + text)[-4096:]
    for line in self._compact_buf.splitlines():
      cand = line.lstrip()
      if cand.startswith(COMPACT_DONE_PREFIX):
        self._compact_result.set_result('ok')
        return
      if cand.startswith(COMPACT_CANCELLED_PREFIX) or cand.startswith(COMPACT_BLOCKED_PREFIX):
        self._compact_result.set_result('rejected')
        return

  async def _compact_async(self, conn, params, timeout):
    deadline = time.monotonic() + timeout
    loop = asyncio.get_running_loop()
    result_fut = self._compact_result = loop.create_future()
    self._compact_ack_chunks = []
    self._compact_buf = ''
    self._compact_prompt_done = False
    task = asyncio.create_task(conn.request('session/prompt', params, timeout=None))
    try:
      done, _ = await asyncio.wait((task,), timeout=timeout)
      if not done:
        await self._disconnect()
        raise asyncio.TimeoutError()
      result = task.result()
      if not isinstance(result, dict) or result.get('stopReason') != 'end_turn':
        raise TransportError('compact_rejected')
      ack = ''.join(self._compact_ack_chunks or ()).strip()
      self._compact_prompt_done = True
      if result_fut.done():
        if result_fut.result() == 'ok':
          return
        raise TransportError('compact_rejected')
      if (ack.startswith(COMPACT_ACK_FAILED)
          or ack.startswith(COMPACT_CANCELLED_PREFIX)
          or ack.startswith(COMPACT_BLOCKED_PREFIX)):
        raise TransportError('compact_rejected')
      if ack.startswith(COMPACT_DONE_PREFIX):
        return
      if not (ack.startswith(COMPACT_ACK_STARTED) or ack.startswith(COMPACT_ACK_RUNNING)):
        await self._disconnect()
        raise TransportError('compact_rejected')
      if self.connection is not conn or conn.closed:
        raise TransportError('agent_exited')
      remaining = deadline - time.monotonic()
      if remaining <= 0:
        await self._disconnect()
        raise asyncio.TimeoutError()
      wait_targets = (result_fut, conn._reader) if getattr(conn, '_reader', None) is not None else (result_fut,)
      done_wait, _ = await asyncio.wait(wait_targets, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
      if result_fut in done_wait:
        if result_fut.result() == 'ok':
          return
        raise TransportError('compact_rejected')
      if conn._reader in done_wait:
        raise TransportError('agent_exited')
      await self._disconnect()
      raise asyncio.TimeoutError()
    except asyncio.CancelledError:
      await self._disconnect()
      raise
    finally:
      task.cancel()
      await asyncio.gather(task, return_exceptions=True)
      self._compact_ack_chunks = None
      self._compact_buf = ''
      self._compact_result = None
      self._compact_prompt_done = False

  async def compact(self, timeout):
    # This maintenance turn never enters the normal prompt/event/permission pipeline.
    conn = self.connection
    if not conn or conn.closed:
      raise TransportError('agent_exited')
    if self._turn_done is not None or self._compacting:
      raise RuntimeError('compaction requires an idle session')
    self._compacting = True
    params = {'sessionId': self.session_id, 'prompt': [{'type': 'text', 'text': '/compact'}]}
    try:
      if self.compact_mode == 'async':
        await self._compact_async(conn, params, timeout)
        return
      task = asyncio.create_task(conn.request('session/prompt', params, timeout=None))
      try:
        done, _ = await asyncio.wait((task,), timeout=timeout)
        if not done:
          async def cancel_and_drain():
            if not task.done():
              await conn.notify('session/cancel', {'sessionId': self.session_id})
            await asyncio.shield(task)
          try:
            await asyncio.wait_for(cancel_and_drain(), self.CANCEL_GRACE)
          except (asyncio.TimeoutError, TransportError, RpcError, OSError):
            if not task.done():
              await self._disconnect()
            if not task.done() or task.cancelled() or task.exception() is not None:
              raise asyncio.TimeoutError() from None
        # Cancellation can race a completed command. The original prompt owns the result.
        result = task.result()
        if not isinstance(result, dict) or result.get('stopReason') != 'end_turn':
          if not done:
            raise asyncio.TimeoutError()
          raise TransportError('compact_rejected')
      except asyncio.CancelledError:
        await self._disconnect()
        raise
      finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    finally:
      self._compacting = False

  @property
  def supports_billing(self):
    return self._meter is not None and self._meter.supported

  @property
  def billing_pending(self):
    return (isinstance(self._meter, dsh_usage.DshUsage) and self._meter.state == 'pending'
            and self.connection is not None and not self.connection.closed)

  async def prompt(self, text):
    if self._launch is None or self._turn_done is not None or self._compacting:
      raise RuntimeError('prompt requires an open idle session')
    done = self._turn_done = asyncio.Event()
    self._chunks = []
    self._thought = ThoughtHeadline()
    self._usage = {}
    self._live_context_tokens = None
    self._saw_usage_update = False
    stop = self._local_stop = asyncio.Event()
    try:
      self.on_event({'kind': 'turn.started'})
      # Recover before a *new* turn. A prompt that may have run is never replayed.
      if self.connection is None or self.connection.closed:
        resume = self.session_id
        await self._disconnect()
        delay = min(30, 2 ** min(self._failures, 5))
        try:
          await asyncio.wait_for(stop.wait(), delay)
        except asyncio.TimeoutError:
          if not stop.is_set():
            self._failures += 1
            await self._connect(resume)
      # A stop during backoff or the replacement handshake belongs to this
      # turn. Check immediately before dispatching any user text.
      if stop.is_set():
        return self._stopped()
      self._tool_calls = {}
      await self._ensure_required_mode()
      meter = self._meter
      dsh = isinstance(meter, dsh_usage.DshUsage)
      route = (self._active_model_id(),) if dsh else ()
      before = await asyncio.to_thread(meter.start) if meter else None
      if stop.is_set():
        return self._stopped()
      self._active = True
      self.last_update = time.monotonic()
      if self.prepare_prompt is not None:
        text = self.prepare_prompt(text)
      self._awaiting_prompt_after_load = False
      if self.connection is not None and hasattr(self.connection, 'clear_recent_stderr'):
        self.connection.clear_recent_stderr()
      try:
        result = await self.connection.request('session/prompt', {
          'sessionId': self.session_id, 'prompt': [{'type': 'text', 'text': text}]}, timeout=None)
      finally:
        # One dispatch, one accounting boundary, including errors and cancellation.
        if meter is not None:
          try:
            rows = await asyncio.to_thread(meter.finish, before, *route)
          except asyncio.CancelledError:
            # The prompt ran, but the read was abandoned before any rows could reach the outbox.
            if dsh:
              self._dsh_failed = True
              self.on_event({'kind': 'billing.missing', 'operation': 'prompt'})
            raise
          if dsh:
            self._dsh_failed = meter.state == 'failed'
          if rows:
            self.on_event({'kind': 'billing', 'rows': rows})
          elif dsh and meter.last_missing:
            self.on_event({'kind': 'billing.missing', 'operation': 'prompt'})
      reason = result.get('stopReason') if isinstance(result, dict) else None
      if reason not in STOP_REASONS:
        raise TransportError('protocol_error')
      self._note_prompt_usage(result)
      self._finish(reason)
      self._failures = 0
      return dict(result, stopReason='cancelled') if stop.is_set() else result
    except (RpcError, TransportError, OSError, asyncio.TimeoutError) as exc:
      if stop.is_set():
        return self._stopped()
      ekind = getattr(exc, 'kind', 'rpc_error')
      vcat = getattr(exc, 'verification_category', None)
      vsrc = 'provider_stderr' if (ekind == VERIFICATION_ERROR_KIND and isinstance(exc, TransportError)) else 'provider_error'
      upgraded = False
      if ekind != VERIFICATION_ERROR_KIND and self.connection is not None and hasattr(self.connection, 'recent_stderr_text'):
        stderr_cat = detect_provider_error_verification(self.connection.recent_stderr_text())
        if stderr_cat:
          ekind = VERIFICATION_ERROR_KIND
          vcat = stderr_cat
          vsrc = 'provider_stderr'
          upgraded = True
      ev = {'kind': 'error', 'error_kind': ekind}
      if ekind == VERIFICATION_ERROR_KIND:
        ev['verification_category'] = vcat or 'account_verification'
        ev['verification_source'] = vsrc
      self.on_event(ev)
      if upgraded:
        raise TransportError(VERIFICATION_ERROR_KIND, verification_category=vcat) from exc
      raise
    except asyncio.CancelledError:
      # A locally abandoned request cannot safely share the next turn's stream.
      await self._disconnect()
      raise
    finally:
      # End discovery only after dispatching a normal prompt on this connection.
      if self._active and self.compact_advertised is None:
        self.compact_advertised = False
      self._active = False
      self.tools.clear()
      self._pending_notice = ''
      self._stat_prefix = None
      self._in_stat_count = False
      self._chunks = None
      self._turn_done = self._local_stop = None
      done.set()

  def _stopped(self):
    self._finish('cancelled')
    return {'stopReason': 'cancelled'}

  async def cancel(self):
    done = self._turn_done
    if done is None:
      return
    conn = self.connection if self._active else None
    stop = self._local_stop
    stop.set()

    async def notify_and_wait():
      if conn is not None and self._turn_done is done:
        try:
          await conn.notify('session/cancel', {'sessionId': self.session_id})
        except Exception:
          # A failed notification is not evidence that the turn has stopped.
          # Keep its deadline and treat a subsequent disconnect as cancellation.
          stop.set()
      await done.wait()

    # One grace period covers both pipe backpressure and the turn's response.
    graceful = asyncio.create_task(notify_and_wait())
    try:
      finished, _ = await asyncio.wait((graceful,), timeout=self.CANCEL_GRACE)
      if finished:
        await graceful
      elif self._turn_done is done:
        stop.set()
        if self.connection is not None:
          await self.connection.terminate(self.TERMINATE_GRACE)
        try:
          await asyncio.wait_for(done.wait(), timeout=self.TERMINATE_GRACE)
        except asyncio.TimeoutError:
          await self._disconnect()
    finally:
      graceful.cancel()
      await asyncio.gather(graceful, return_exceptions=True)

  @property
  def stalled(self):
    return self._active and self.tools.unexplained(time.monotonic() - self.last_update) >= 600

  def local_activity(self):
    if self._compacting:
      return {'kind': 'compacting', 'summary': 'Compacting context'}
    if self._active:
      return {'kind': 'local_turn', 'summary': 'Running local ACP turn'}
    return None

  async def _disconnect(self):
    self._meter = None
    self._tool_calls = {}
    self._opening_commands = None
    self._opening_config_options = None
    self._opening_mode = None
    conn = self.connection
    self.connection = None
    self._awaiting_prompt_after_load = False
    if conn is not None:
      await conn.close()

  async def close(self):
    self._launch = None
    await self._disconnect()
    self.session_id = None

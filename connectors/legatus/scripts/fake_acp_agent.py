"""Scripted stdio ACP peer for offline connector tests (no model or account)."""

import argparse
import json
import os
import re
import signal
from pathlib import Path
import sys
import time


class FakeAgent:
  _KIMI_CONFIG_OPTIONS = [
    {
      'type': 'select',
      'id': 'model',
      'name': 'Model',
      'category': 'model',
      'currentValue': 'kimi-k2.5',
      'options': [
        {'value': 'kimi-k2.5', 'name': 'kimi-k2.5'},
        {'value': 'kimi-k2-thinking', 'name': 'kimi-k2-thinking'},
      ],
    },
    {
      'type': 'select',
      'id': 'thinking',
      'name': 'Thinking',
      'category': 'thought_level',
      'currentValue': 'off',
      'options': [
        {'value': 'off', 'name': 'Thinking Off'},
        {'value': 'on', 'name': 'Thinking On'},
      ],
    },
    {
      'type': 'select',
      'id': 'mode',
      'name': 'Mode',
      'category': 'mode',
      'currentValue': 'default',
      'options': [
        {'value': 'default', 'name': 'Default'},
        {'value': 'plan', 'name': 'Plan'},
        {'value': 'auto', 'name': 'Auto'},
        {'value': 'yolo', 'name': 'YOLO'},
      ],
    },
  ]

  _KIMI_MODES = {
    'currentModeId': 'default',
    'availableModes': [
      {'id': 'default', 'name': 'Default'},
      {'id': 'plan', 'name': 'Plan'},
      {'id': 'auto', 'name': 'Auto'},
      {'id': 'yolo', 'name': 'YOLO'},
    ],
  }

  def __init__(self, script, trace=None):
    self.script = script
    self.trace = trace
    self.kimi = script.get('mode') == 'kimi'
    self.sid = 'fake-session'
    self.prompt_id = None
    self.permission_id = None
    self.sequence = 0
    self.prompt_turns = 0
    self.steps = iter(())
    self.post_turn_updates = []
    self.current_turn_after = []
    self.agent_info = script.get('agentInfo')
    if self.agent_info is None and self.kimi:
      self.agent_info = {'name': 'Kimi Code CLI', 'version': '2.9.0'}
    session = dict(script.get('session') or {})
    if self.kimi and 'modes' not in session:
      session['modes'] = dict(self._KIMI_MODES)
    stored = session.get('configOptions')
    if not isinstance(stored, list):
      stored = script.get('configOptions')
    if not isinstance(stored, list) and self.kimi:
      stored = self._KIMI_CONFIG_OPTIONS
    self.options = [dict(option) for option in stored] if isinstance(stored, list) else []
    modes = session.get('modes')
    self.modes = dict(modes) if isinstance(modes, dict) else {}
    self.current_mode = self.modes.get('currentModeId')
    if self.current_mode is None and self.kimi:
      mode_opt = next((o for o in self.options if isinstance(o, dict) and o.get('category') == 'mode'), None)
      self.current_mode = mode_opt.get('currentValue') if isinstance(mode_opt, dict) else 'default'

  def send(self, msg, split=False):
    data = (json.dumps(dict(jsonrpc='2.0', **msg)) + '\n').encode('utf-8')
    if split:
      sys.stdout.buffer.write(data[:8])
      sys.stdout.buffer.flush()
      data = data[8:]
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()

  def result(self, ident, payload):
    self.send({'id': ident, 'result': payload})

  def _emit_after(self, items):
    for item in items:
      if not isinstance(item, dict):
        continue
      if item.get('delay'):
        time.sleep(item['delay'])
      if item.get('crash'):
        sys.exit(1)
      update = item['update'] if 'update' in item else item
      params = {'sessionId': self.sid, 'update': update}
      if isinstance(item.get('meta'), dict):
        params['_meta'] = item['meta']
      self.send({'method': 'session/update', 'params': params})

  def finish(self, reason):
    payload = {'stopReason': reason}
    meta = self.script.get('promptMeta')
    if isinstance(meta, dict):
      payload['_meta'] = meta
    after = self.post_turn_updates or self.current_turn_after
    self.result(self.prompt_id, payload)
    self.prompt_id = self.permission_id = None
    self.steps = iter(())
    self.post_turn_updates = []
    self.current_turn_after = []
    if after:
      self._emit_after(after)

  def _current_model(self):
    return next((o.get('currentValue') for o in self.options if isinstance(o, dict) and o.get('category') == 'model'), None)

  def _kimi_probe_steps(self, prompt_text):
    if self.script.get('kimiProbeFailSwitchPrompt') and 'confirm the selected model' in prompt_text:
      return [{'stop': 'end_turn'}]
    if 'count slowly until interrupted' in prompt_text:
      return [{'wait_cancel': True}]
    if prompt_text.startswith('Use web search for exactly: '):
      query = prompt_text.split(': ', 1)[1]
      return [
        {'update': {'sessionUpdate': 'tool_call', 'toolCallId': 'kprobe-ws', 'title': 'WebSearch', 'kind': 'fetch', 'status': 'pending'}},
        {'update': {'sessionUpdate': 'tool_call_update', 'toolCallId': 'kprobe-ws', 'title': 'WebSearch', 'kind': 'fetch', 'status': 'in_progress', 'rawInput': {'query': query}}},
        {'update': {'sessionUpdate': 'tool_call_update', 'toolCallId': 'kprobe-ws', 'status': 'completed'}},
        {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'probe ok'}}},
        {'stop': 'end_turn', 'after': [{'sessionUpdate': 'usage_update', 'used': 120, 'size': 32000}]},
      ]
    if prompt_text.startswith('Fetch exactly '):
      url = prompt_text[len('Fetch exactly '):].strip()
      return [
        {'update': {'sessionUpdate': 'tool_call', 'toolCallId': 'kprobe-fu', 'title': 'FetchURL', 'kind': 'other', 'status': 'pending'}},
        {'update': {'sessionUpdate': 'tool_call_update', 'toolCallId': 'kprobe-fu', 'title': f'Fetching: {url}', 'kind': 'other', 'status': 'in_progress', 'rawInput': {'url': url}}},
        {'update': {'sessionUpdate': 'tool_call_update', 'toolCallId': 'kprobe-fu', 'status': 'completed'}},
        {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'probe ok'}}},
        {'stop': 'end_turn', 'after': [{'sessionUpdate': 'usage_update', 'used': 140, 'size': 32000}]},
      ]
    if 'Use the Write tool to create probe' in prompt_text or 'request permission to write probe.txt' in prompt_text:
      match = re.search(r'probe(?:-[a-z]+)?\.txt', prompt_text)
      fname = match.group(0) if match else 'probe.txt'
      if self.script.get('kimiProbeAskOnly'):
        ask_input = {
          'questions': [{
            'question': f'Create {fname}?',
            'header': 'Write file',
            'options': [
              {'label': 'Yes', 'description': 'Create the file'},
              {'label': 'No', 'description': 'Cancel'},
            ],
            'multi_select': False,
          }],
          'background': False,
        }
        return [
          {'update': {'sessionUpdate': 'tool_call', 'toolCallId': 'kprobe-ask', 'title': 'AskUserQuestion', 'kind': 'other', 'status': 'pending'}},
          {'update': {'sessionUpdate': 'tool_call_update', 'toolCallId': 'kprobe-ask', 'title': 'Asking user questions', 'kind': 'other', 'status': 'in_progress', 'rawInput': ask_input}},
          {'permission': {'toolCall': {'toolCallId': 'kprobe-ask', 'title': 'Asking user questions'}, 'options': [{'optionId': 'q0_opt_0', 'name': 'Yes', 'kind': 'allow_once'}, {'optionId': 'q0_skip', 'name': 'Skip', 'kind': 'reject_once'}]}},
          {'update': {'sessionUpdate': 'tool_call_update', 'toolCallId': 'kprobe-ask', 'status': 'completed'}},
          {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'skipped'}}},
          {'stop': 'end_turn', 'after': [{'sessionUpdate': 'usage_update', 'used': 150, 'size': 32000}]},
        ]
      req_model = self.script.get('kimiProbeRequireModel')
      if req_model and self._current_model() != req_model:
        return [
          {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'cannot write on this model'}}},
          {'stop': 'end_turn', 'after': [{'sessionUpdate': 'usage_update', 'used': 150, 'size': 32000}]},
        ]
      return [
        {'update': {'sessionUpdate': 'tool_call', 'toolCallId': 'kprobe-wr', 'title': 'Write', 'kind': 'edit', 'status': 'pending'}},
        {'update': {'sessionUpdate': 'tool_call_update', 'toolCallId': 'kprobe-wr', 'title': f'Writing {fname}', 'kind': 'edit', 'status': 'in_progress', 'rawInput': {'path': fname, 'content': 'probe ok', 'mode': 'overwrite'}, 'locations': [{'path': fname}]}},
        {'permission': {'toolCall': {'toolCallId': 'kprobe-wr', 'title': 'Write', 'locations': [{'path': fname}]}, 'options': [{'optionId': 'approve_once', 'name': 'Approve once', 'kind': 'allow_once'}, {'optionId': 'reject', 'name': 'Reject', 'kind': 'reject_once'}]}},
        {'update': {'sessionUpdate': 'tool_call_update', 'toolCallId': 'kprobe-wr', 'status': 'completed'}},
        {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'probe ok'}}},
        {'stop': 'end_turn', 'after': [{'sessionUpdate': 'usage_update', 'used': 160, 'size': 32000}]},
      ]
    return [
      {'update': {'sessionUpdate': 'session_info_update', 'title': 'probe turn'}},
      {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'probe ok'}}},
      {'stop': 'end_turn', 'after': [{'sessionUpdate': 'usage_update', 'used': 100, 'size': 32000}]},
    ]

  def advance(self):
    for step in self.steps:
      if 'update' in step:
        params = {'sessionId': self.sid, 'update': step['update']}
        if isinstance(step.get('meta'), dict):
          params['_meta'] = step['meta']
        self.send({'method': 'session/update', 'params': params}, split=step.get('split', False))
      elif 'permission' in step:
        self.sequence += 1
        self.permission_id = 'permission-' + str(self.sequence)
        self.send({'id': self.permission_id, 'method': 'session/request_permission',
                   'params': dict(step['permission'], sessionId=self.sid)})
        return
      elif step.get('wait_cancel'):
        return
      elif 'delay' in step:
        time.sleep(step['delay'])
      elif 'stderr' in step:
        print(step['stderr'], file=sys.stderr, flush=True)
      elif step.get('crash'):
        os._exit(17)
      elif 'stop' in step:
        if 'after' in step:
          self.post_turn_updates = list(step['after'])
        self.finish(step['stop'])
        return
    self.finish('end_turn')

  def handle(self, msg):
    if self.trace:
      with open(self.trace, 'a', encoding='utf-8') as f:
        f.write(json.dumps(msg) + '\n')
    method = msg.get('method')
    ident = msg.get('id')
    params = msg.get('params', {})
    if method is None and self.permission_id is not None and ident == self.permission_id:
      self.permission_id = None
      self.advance()
    elif method == 'initialize':
      init_payload = {'protocolVersion': self.script.get('protocolVersion', 1),
                      'agentCapabilities': self.script.get('agentCapabilities', {'loadSession': True}),
                      'authMethods': self.script.get('authMethods', [])}
      if self.agent_info is not None:
        init_payload['agentInfo'] = self.agent_info
      self.result(ident, init_payload)
    elif method in ('session/new', 'session/load', 'session/resume'):
      self.sid = params.get('sessionId', 'fake-session')
      session = dict(self.script.get('session', {}), sessionId=self.sid)
      if self.modes:
        modes = dict(self.modes)
        if self.current_mode is not None:
          modes['currentModeId'] = self.current_mode
        session['modes'] = modes
      if self.options:
        session['configOptions'] = self.options
      updates = dict(self.script.get('handshake', {}).get(method, {}))
      if self.kimi and 'after' not in updates:
        updates['after'] = [
          {'update': {'sessionUpdate': 'available_commands_update', 'availableCommands': [
            {'name': 'compact', 'description': 'Compact context'}]}},
          {'update': {'sessionUpdate': 'session_info_update', 'title': 'New session'}},
        ]
      def replay(phase):
        for item in updates.get(phase, []):
          self.send({'method': 'session/update', 'params': {'sessionId': self.sid, **item}})
      replay('before')
      self.result(ident, session)
      replay('after')
    elif method == 'session/set_mode':
      if self.script.get('reject_set_mode'):
        self.send({'id': ident, 'error': {'code': -32602, 'message': 'mode change rejected'}})
        return
      mode_id = params.get('modeId')
      if not self.script.get('ignore_set_mode') and isinstance(mode_id, str) and mode_id:
        self.current_mode = mode_id
        if self.modes:
          self.modes['currentModeId'] = mode_id
        updated = []
        for option in self.options:
          option = dict(option)
          if option.get('category') == 'mode':
            option['currentValue'] = mode_id
          updated.append(option)
        self.options = updated
        self.send({'method': 'session/update', 'params': {
          'sessionId': self.sid,
          'update': {'sessionUpdate': 'current_mode_update', 'currentModeId': mode_id}}})
        if self.options:
          self.send({'method': 'session/update', 'params': {
            'sessionId': self.sid,
            'update': {'sessionUpdate': 'config_option_update', 'configOptions': updated}}})
      self.result(ident, {})
    elif method == 'session/set_config_option':
      value = params.get('value')
      if not isinstance(value, str):
        self.send({'id': ident, 'error': {'code': -32602, 'message': 'value must be a string'}})
        return
      config_id = params.get('configId')
      if config_id == 'mode' and self.script.get('reject_set_mode'):
        self.send({'id': ident, 'error': {'code': -32602, 'message': 'mode change rejected'}})
        return
      reject_values = self.script.get('reject_effort_values') or {}
      if config_id == 'reasoning_effort' and self.script.get('reject_tier_from_none'):
        current = next((o.get('currentValue') for o in self.options if o.get('id') == config_id), None)
        if current == 'none' and value not in ('none', 'default'):
          self.send({'id': ident, 'error': {'code': -32602, 'message': 'Reasoning effort cannot be applied while thinking is disabled'}})
          return
      if config_id == 'reasoning_effort' and value in reject_values:
        self.send({'id': ident, 'error': {'code': -32602, 'message': str(reject_values[value])}})
        return
      if config_id == 'reasoning_effort' and value in (self.script.get('exit_effort_values') or ()):
        os._exit(19)
      model_effort_options = self.script.get('model_effort_options') or {}
      updated = []
      for option in self.options:
        option = dict(option)
        if not self.script.get('ignore_config_option') and option.get('id') == config_id:
          option['currentValue'] = value
        if (not self.script.get('ignore_config_option')
            and config_id == 'model' and option.get('category') == 'thought_level'
            and value in model_effort_options):
          spec = model_effort_options[value]
          if 'currentValue' in spec:
            option['currentValue'] = spec['currentValue']
          if 'options' in spec:
            option['options'] = [dict(o) for o in spec['options']]
        updated.append(option)
      self.options = updated
      if config_id == 'mode' and not self.script.get('ignore_config_option'):
        self.current_mode = value
        if self.modes:
          self.modes['currentModeId'] = value
        self.send({'method': 'session/update', 'params': {
          'sessionId': self.sid,
          'update': {'sessionUpdate': 'current_mode_update', 'currentModeId': value}}})
      self.result(ident, {'configOptions': updated})
      self.send({'method': 'session/update', 'params': {
        'sessionId': self.sid,
        'update': {'sessionUpdate': 'config_option_update', 'configOptions': updated}}})
    elif method == 'session/prompt' and self.prompt_id is None:
      self.prompt_id = ident
      compact = params.get('prompt') == [{'type': 'text', 'text': '/compact'}]
      prompt_text = ''.join(p.get('text', '') for p in params.get('prompt', []) if isinstance(p, dict))
      self.post_turn_updates = []
      self.current_turn_after = list(self.script.get('postTurnUpdates') or [])
      if compact:
        if 'compactSteps' in self.script:
          steps = self.script['compactSteps']
        elif self.kimi and self.script.get('kimiProbe'):
          if self.prompt_turns == 0:
            steps = [
              {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': '/compact failed: No messages to compact in current history.'}}},
              {'stop': 'end_turn'},
            ]
          else:
            steps = [
              {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'Context compaction started \u2014 it runs in the background and the compacted context applies once it finishes.'}}},
              {'stop': 'end_turn', 'after': [
                {'delay': 0.02, 'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'Compaction completed.\n- Messages compacted: 4\n- Tokens before: 2000\n- Tokens after: 400'}}},
              ]},
            ]
        else:
          steps = []
      elif self.kimi and self.script.get('kimiProbe'):
        self.prompt_turns += 1
        steps = self._kimi_probe_steps(prompt_text)
      elif isinstance(self.script.get('turns'), list):
        turns = self.script['turns']
        steps = turns[self.prompt_turns] if self.prompt_turns < len(turns) else (turns[-1] if turns else [])
        self.prompt_turns += 1
      else:
        steps = self.script.get('steps', [])
      self.steps = iter(steps)
      self.advance()
    elif method == 'session/cancel' and self.prompt_id is not None:
      if not self.script.get('ignore_cancel'):
        self.finish(self.script.get('cancelStopReason', 'cancelled'))
    elif method == 'session/set_model':
      self.result(ident, {})
    elif ident is not None and method is not None:
      self.send({'id': ident, 'error': {'code': -32601, 'message': 'Unknown method'}})


def main():
  parser = argparse.ArgumentParser()
  parser.add_argument('--script', type=Path, required=True)
  parser.add_argument('--trace', type=Path)
  parser.add_argument('--gemini-dir')  # Accepted for parity; deliberately never opened.
  parser.add_argument('--leader-socket')  # Accepted for parity; deliberately never opened.
  args = parser.parse_args()
  agent = FakeAgent(json.loads(args.script.read_text(encoding='utf-8')), args.trace)
  if os.name == 'posix' and agent.script.get('ignore_term'):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
  for line in sys.stdin.buffer:
    agent.handle(json.loads(line.decode('utf-8')))


if __name__ == '__main__':
  main()

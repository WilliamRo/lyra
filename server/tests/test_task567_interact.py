"""Wave A through agent MCP/REST and authenticated, bound Owner-page round trips."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_task561_screen as live
from lyra_server import screen


class Interactions(live.UnifiedCase):
  deck = live.Unified.deck
  observe = live.Unified.observe

  def grant(self):
    self.assertEqual(self.start(interaction_version=1)['interaction_version'], 1)

  def step(self, page, args, *, result=None, after=None, blocked=None):
    self.clock.advance(1)
    future, key = self.command(**args)
    claim = self.act('claim', command_id=key, step_ack=True, page=page)
    if claim['next']:
      self.assertEqual(len(claim['steps']), 1)
      if blocked:
        self.act('ack', command_id=key, status='blocked', reason=blocked)
      else:
        self.act('ack', command_id=key, status='ok', page=after or page, result=result)
    return future.result(1)

  def card(self, policy='owner'):
    spec = dict(title='Choose a route', can_answer=policy, questions=[
      dict(label='Direction', type='choice', options=['East', 'West', 'West']),
      dict(label='Stops', type='multi', options=['Lake', 'Hill']),
      dict(label='Details', type='text')])
    body = '\x60\x60\x60lyra-questions\n' + json.dumps(spec) + '\n\x60\x60\x60'
    mid = self.api(self.author, 'POST', self.chat + '/messages', dict(body=body))['message']['id']
    self.assertIn((mid, 0), self.app._questions)
    return (dict(at='chat', protected=False, conversation_id=self.cid, message_ids=[mid]),
            dict(action='question_draft', verb='read', message_id=mid, card_index=0))

  def test_consent_cannot_be_inferred_from_load_ask_or_nested_step(self):
    self.assertEqual(self.status()['interaction_version'], 1)
    self.assertEqual(self.start()['interaction_version'], 0)
    self.act('activity', interaction_version=1)
    for op in screen.ops.INTERACTIVE:
      self.assertFalse(self.check_gate(op, 'consent_required')['granted'])
    step = dict(op='key', target='board', key='H')
    self.assertEqual(self.tool('run', **step)['status'], 'consent_required')
    self.assertEqual(self.tool('run', run_id='nested', steps=[dict(op='look'), step])['status'], 'consent_required')
    self.assertNotIn('command_id', self.status())
    self.restart()
    self.epoch = self.status()['session']['grant_epoch']
    self.observe(dict(at='agents'))
    self.check_gate('key', 'consent_required')
    self.act('start', 422, agent_id=self.pid, mode='unified', interaction_version=True)
    self.api(self.author, 'POST', 'screen/tool', dict(action='ask', interaction_version=1), 422)
    self.act('stop')
    self.assertEqual(self.tool('ask')['status'], 'pending')
    grant = self.act('allow', mode='unified', request_id=self.status()['ask']['id'], interaction_version=1)['session']
    self.session = grant['id']
    self.restart()
    current = self.status()['session']
    self.epoch = current['grant_epoch']
    self.assertEqual(current['interaction_version'], 1)
    self.check_gate('key', 'must_reobserve')
    self.observe(dict(at='agents'))
    self.check_gate('key', None)
    self.start()
    self.check_gate('key', 'consent_required')

  def test_discover_profiles_and_strict_shapes(self):
    self.grant()
    for name in screen.ops.INTERACTIVE:
      item = self.probe(name)['operations'][name]
      self.assertTrue(item['usable_now'])
      self.assertEqual(item['schema']['properties']['action'], {'const': name})
      self.assertFalse(item['schema']['additionalProperties'])
      self.assertIn('oneOf', item['schema'])
      screen.ops.parse(item['example'], True)
    key = dict(action='key', target='board', key='H')
    frame = screen.scene.binding(self.deck()['frame'])
    window = dict(action='window', widget=frame, verb='move')
    card = dict(action='question_draft', verb='patch', expected_rev=0, message_id=1, card_index=0)
    bad = [dict(key, key=k) for k in ['Enter', 'Delete', 'Ctrl+Shift+.', 'Stop', 'Send', 'D', 'a', ['H']]]
    bad += [dict(key, ctrl=True), dict(key, widget=frame), dict(key, target='widget', key='D'),
            dict(key, target='widget', widget=frame, key='Enter'), dict(key, target='widget', widget=frame),
            window, dict(window, verb='close'), dict(window, verb='maximize', rect=[0, 0, .2, .2]),
            dict(window, rect=[0, 0, True, 1]), dict(window, rect=[.9, .1, .5, .5]),
            dict(window, verb='center', widget=dict(frame, local_files=False)),
            dict(window, verb='center', widget=dict(frame, frame_gen=0)),
            card, dict(card, expected_rev=True, note='hey'), dict(card, note='x'*501),
            dict(card, note='\U0001f33f'*251), dict(card, selections=[dict(question_index=0, picks=[1, 1])]),
            dict(card, note='x', submit=True), dict(card, verb='read'), dict(card, note='x', agent_id=1)]
    bad += [dict(card, verb=v) for v in ['submit', 'defer', 'withdraw']]
    for args in bad:
      with self.subTest(args=args):
        self.api(self.author, 'POST', 'screen/tool', args, 422)
        self.api(self.author, 'POST', 'screen/tool', dict(action='run', run_id='no', steps=[
          dict(op='look'), dict(op=args['action'], **{k:v for k,v in args.items() if k != 'action'})]), 422)
    self.assertNotIn('command_id', self.status())

  def test_allowlisted_keys_in_one_run_and_replay(self):
    self.grant()
    page = self.deck()
    frame = screen.scene.binding(page['frame'])
    steps = [dict(op='key', target='widget', widget=frame, key=k) for k in screen.ops.WIDGET_KEYS]
    for part, batch in enumerate((steps[:18], steps[18:])):
      self.clock.advance(1)
      args = dict(action='run', run_id=f'widget_{part}', steps=batch)
      f, key = self.command(**args)
      cmd = self.act('claim', command_id=key, page=page)
      for n, step in enumerate(batch, 1):
        self.assertEqual(cmd['steps'], [dict(op='key', n=n, args=dict(target='widget', widget=frame, key=step['key']))])
        cmd = self.act('ack', command_id=key, n=n, page=page, status='ok')
      self.assertFalse(cmd['next'])
      success = f.result(1)
      self.assertEqual(success['status'], 'ok')
      self.assertTrue(self.api(self.author, 'POST', 'screen/tool', args)['replay'])
    chat = dict(at='chat', conversation_id=self.cid, protected=False)
    for k in ('H', 'W', 'C', 'F', 'Escape'):
      self.assertEqual(self.step(chat, dict(action='key', key=k, target='board'))['status'], 'ok')

  def test_chat_shortcuts_bind_the_visible_joined_chat_on_claim_and_ack(self):
    self.grant()
    page = dict(at='chat', conversation_id=self.cid, protected=False)
    private = dict(at='private', protected=False)
    deck = self.deck()
    for k in ('F', 'W'):
      args = dict(action='key', target='board', key=k)
      self.assertEqual(self.step(deck, args)['blocked_reason'], 'unavailable')
      self.clock.advance(1)
      f, cmd = self.command(**args)
      issued = self.act('claim', command_id=cmd, page=page)
      self.assertEqual(issued['steps'][0]['args']['conversation_id'], self.cid)
      self.act('ack', command_id=cmd, status='ok', page=private, conversation_id=self.cid + 1)
      self.assertEqual(f.result(1)['blocked_reason'], 'unavailable')
      self.assertEqual(self.step(page, args, after=private)['status'], 'ok')
      self.assertEqual(self.step(private, dict(args, key='Escape'))['blocked_reason'], 'unavailable')
    with self.app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', (self.cid, self.pid))
    self.assertEqual(self.step(page, args)['blocked_reason'], 'unavailable')

  def test_window_geometry_and_blocked_phone(self):
    self.grant()
    page = self.deck()
    window = dict(action='window', widget=screen.scene.binding(page['frame']))
    for verb in ('move', 'resize', 'center', 'maximize', 'restore'):
      args = dict(window, verb=verb)
      if verb in ('move', 'resize'):
        args.update(rect=[0, 0, .5, .3])
      result = dict(state='floating', rect=[0, .15, .5, .3])
      out = self.step(page, args, result=dict(result, extra='discard me'))
      self.assertEqual(out['results'], [dict(op='window', n=1, status='ok', **result)])
    args = dict(window, verb='center')
    self.assertEqual(self.step(page, args, blocked='unsupported')['blocked_reason'], 'unsupported')
    for result in (dict(state='delete', rect=[0,0,1,1]), dict(state='floating', rect=[1,1,1,1])):
      self.assertEqual(self.step(page, args, result=result)['blocked_reason'], 'stale')

  def test_key_and_window_require_matching_safe_frame_both_ways(self):
    self.grant()
    page = self.deck()
    frame = screen.scene.binding(page['frame'])
    for args in [dict(action='key', target='widget', widget=frame, key='D'),
                 dict(action='window', widget=frame, verb='maximize')]:
      for changed in [dict(page, frame=dict(page['frame'], frame_gen=3)),
                      dict(page, frame=dict(page['frame'], local_files=True)),
                      dict(page, protected=True), dict(at='private'), dict(page, frame=None)]:
        for before, after in ((changed, page), (page, changed)):
          out = self.step(before, args, after=after, result=dict(rect=[0,0,1,1], state='maximized'))
          self.assertEqual(out['status'], 'blocked', out)

  def test_card_read_patch_and_audit_no_answer_content_or_send(self):
    self.grant()
    page, read = self.card()
    self.assertEqual(self.observe(page)['message_ids'], [])
    total = self.app.db.one('SELECT count(*) FROM messages')[0]
    result = self.step(page, read, result=dict(rev=7, note='Owner secret', choices=[0]))
    self.assertEqual(result['results'][0]['questions'], [dict(type='choice', option_count=2),
                     dict(type='multi', option_count=2), dict(type='text', option_count=0)])
    self.assertNotIn('Owner secret', str(result))
    self.clock.advance(1)
    patch = dict(read, verb='patch', expected_rev=7, note='Review tonight',
                 selections=[dict(question_index=0, picks=[1]), dict(question_index=1, picks=[0,1])])
    future, key = self.command(**patch)
    claim = self.act('claim', command_id=key, page=page)
    self.assertEqual(claim['steps'][0]['args'], dict(agent_id=self.pid, **{k:v for k,v in patch.items() if k != 'action'}))
    self.act('ack', command_id=key, status='ok', page=page, result=dict(rev=8, echoed=patch['note']))
    out = future.result(1)
    self.assertEqual(out['results'][0]['rev'], 8)
    self.assertEqual(out['scene']['message_ids'], [])
    self.assertIn((read['message_id'], 0), self.app._questions)
    self.assertEqual(self.app.db.one('SELECT count(*) FROM messages')[0], total)
    audit = self.history()
    events = [r for r in audit if r['reason'] == 'question_patch']
    self.assertEqual([r['outcome'] for r in events], ['ok', 'issued'])
    self.assertEqual((events[0]['principal_id'],events[0]['conversation_id'],events[0]['revision']), (self.pid,self.cid,8))
    self.assertNotIn(patch['note'], str((audit, out, self.screen.active.lease.receipts, self.screen.pokes)))
    self.assertEqual(self.step(page, patch)['blocked_reason'], 'stale')
    self.assertEqual(self.step(page, dict(patch, expected_rev=8), result={'rev':8})['blocked_reason'], 'stale')

  def test_question_visibility_spec_revocation_and_withdrawal(self):
    self.grant()
    page, read = self.card()
    patch = dict(read, verb='patch', expected_rev=1, note='Draft')
    self.assertEqual(self.step(page, patch)['blocked_reason'], 'stale')
    for p in (dict(page, message_ids=[]), dict(page, protected=True), dict(page, conversation_id=self.cid+99999)):
      self.assertEqual(self.step(p, read)['status'], 'blocked')
    self.assertEqual(self.step(page, read, result={'rev':1})['status'], 'ok')
    for q, picks in ((0,[0,1]),(0,[2]),(1,[2]),(2,[]),(3,[])):
      bad = dict(patch, selections=[dict(question_index=q,picks=picks)])
      self.assertEqual(self.step(page, bad, result={'rev':2})['blocked_reason'], 'unavailable')
    self.assertEqual(self.step(page, patch, blocked='owner_writing')['blocked_reason'], 'owner_writing')
    self.clock.advance(1)
    f, key = self.command(**patch)
    self.assertTrue(self.act('claim', command_id=key, page=page)['next'])
    self.api(self.author, 'POST', f"questions/{read['message_id']}/0/withdraw", {})
    self.act('ack', command_id=key, page=page, status='ok', result={'rev':2})
    self.assertEqual(f.result(1)['blocked_reason'], 'unavailable')
    self.assertEqual(self.step(page, read)['blocked_reason'], 'unavailable')
    guests, guest_card = self.card('guests')
    self.assertEqual(self.step(guests, guest_card)['blocked_reason'], 'unavailable')

  def test_question_reload_interrupt_and_membership_loss(self):
    self.grant()
    page, read = self.card()
    patch = dict(read, verb='patch', expected_rev=1, note='Draft')
    self.step(page, read, result={'rev':1})
    self.load = 'another-document'
    self.epoch = self.status()['session']['grant_epoch']
    self.observe(page)
    self.assertEqual(self.step(page, patch)['blocked_reason'], 'stale')
    self.step(page, read, result={'rev':1})
    self.clock.advance(1)
    f, key = self.command(**patch)
    self.act('claim', command_id=key, page=page)
    self.act('ack', command_id=key, page=page, status='ok', interrupted=True, result={'rev':2})
    self.assertEqual(f.result(1)['status'], 'interrupted')
    self.assertEqual(self.tool(**patch)['status'], 'must_reobserve')
    self.observe(page)
    self.assertEqual(self.step(page, patch)['blocked_reason'], 'stale')
    with self.app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?',(self.cid,self.pid))
    self.assertEqual(self.step(page, read, result={'rev':1})['blocked_reason'], 'unavailable')


if __name__ == '__main__':
  unittest.main()

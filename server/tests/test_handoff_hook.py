"""Task #260 Layer 2: the 'Hand the baton on' rule (handoff_requires_mention) for unmentioned stage verdicts."""
import json
import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(TESTS_DIR), str(TESTS_DIR.parent)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from test_server import ServerCase  # noqa: E402
from lyra_server.policy_hooks import HINTS, ChatText, has_stage_verdict  # noqa: E402


def verdict(text):
  """What the rule sees: the prose of a message, with fenced code already removed."""
  return has_stage_verdict(ChatText(text).markdown[0])

HINT = HINTS['handoff_requires_mention']

VERDICTS = [
  'PASS. Reviewed the diff and the tests.',
  '**PASS** on the new pin.',
  '- PASS: nothing left to fix',
  '1. HOLD until the migration is checked',
  'Verdict: HOLD, needs a fix',
  '**Verdict:** FAIL',
  '__FAIL__ on the second case',
  'BLOCKED on the database backup',
  'Security CR PASS on `abc`, tree `def`.',
  'CR HOLD: two findings',
  'QA passed on the seeded seat.',
  'QA pass.',
  'QA fail: the retry keeps no id.',
  'Deployed live as live-20261211-260.',
  'Released live; the tag is pushed.',
  'It is ready for review.',
  'ready for CR on `tasks/260-a-dario`',
  'Everything is ready for QA now.',
  'Update from the build:\n\nPASS on the full suite.',                       # blank lines do not count
  'Status:\nline two\nline three\nPASS at the fourth non-empty line',
]

NOT_VERDICTS = [
  'We may hold off on that and pass it on later.',                          # lowercase prose
  'Password rotation is done; the compass points north.',                   # tokens inside other words
  'PASSED the first stage, PASSING the second.',                            # not the whole word
  'HOLDING for now',
  'The pass on the code is complete.',
  'pass\nhold\nfail',
  'Status:\nline two\nline three\nline four\nPASS only at the fifth line',  # beyond the first four lines
  'We discussed what QA should do before it is ready.',
  '> PASS quoted from an earlier message',
  '> > CR HOLD nested quote',
  '`PASS` in inline code and `QA passed` too',
  'Run it like this:\n```\nPASS\nQA passed\nDeployed live\n```\nthen look at the output.',
  '~~~\nready for review\n~~~',
  'Plain discussion of the Deployed liveness probe.',
  'Not yet released, live in a week.',
]


class VerdictRecognitionTests(unittest.TestCase):
  def test_verdicts_are_recognised_at_the_top_of_a_message(self):
    for text in VERDICTS:
      self.assertTrue(verdict(text), text)

  def test_casual_text_code_and_quotes_are_not_verdicts(self):
    for text in NOT_VERDICTS:
      self.assertFalse(verdict(text), text)


class HandoffHookTests(ServerCase):
  def setUp(self):
    self.app.throttle.clear('ip:127.0.0.1')
    self.o = self.owner()
    cls = type(self)
    if not hasattr(cls, 'pm'):                         # the agents are made once; every test gets its own task chat
      cls.pm = self.agent(self.o, 'pmhook')
      cls.dev = self.agent(self.o, 'devhook')
      cls.rev = self.agent(self.o, 'revhook')
      cls.outsider = self.agent(self.o, 'outhook')
    self.project = self.api(self.o, 'POST', 'projects', {
      'name': f'Handoff {self._testMethodName}', 'pm_principal_id': self.pm.pid,
      'member_ids': [self.pm.pid, self.dev.pid, self.rev.pid]})['project']
    self.task = self.api(self.o, 'POST', f"projects/{self.project['id']}/tasks", {
      'title': 'Hooked', 'status': 'in_progress', 'assignee_ids': [self.dev.pid, self.rev.pid]})['task']
    self.chat = self.task['conversation_id']

  def say(self, who, body, **extra):
    return self.api(who, 'POST', f'conversations/{self.chat}/messages', {'body': body, **extra})['message']

  def warned(self, message):
    return [w for w in message.get('hook_warnings', []) if w['rule_name'] == 'Hand the baton on']

  def rule(self):
    return next(h for h in self.api(self.o, 'GET', 'hooks')['hooks'] if h['kind'] == 'handoff_requires_mention')

  def set_action(self, action):
    rule = self.rule()
    self.api(self.o, 'PATCH', f"hooks/{rule['id']}", {'action': action})

  def tearDown(self):
    self.set_action('warn')

  # --- the seeded rule and its validation --------------------------------------------------------------------

  def test_the_rule_is_seeded_in_warn_mode_for_task_chats_only(self):
    rule = self.rule()
    self.assertEqual((rule['name'], rule['scope'], rule['action'], rule['enabled']), ('Hand the baton on', 'org', 'warn', True))
    self.assertEqual(rule['chat_kinds'], ['task'])
    self.assertEqual(rule['config_json'], {})

  def test_validation_keeps_it_to_task_chats_and_never_hard_block(self):
    for data in ({'chat_kinds': ['task', 'project']}, {'chat_kinds': ['project']}, {'action': 'hard_block'},
                 {'config_json': {'x': 1}}):
      self.api(self.o, 'POST', 'hooks', {'name': 'Another handoff rule', 'kind': 'handoff_requires_mention',
                                         'chat_kinds': ['task'], **data}, expected=422)
    made = self.api(self.o, 'POST', 'hooks', {'name': 'Second baton rule', 'kind': 'handoff_requires_mention',
                                             'chat_kinds': ['task'], 'action': 'repair_or_mark'})['hook']
    self.addCleanup(self.o.call, 'DELETE', f"/api/v1/hooks/{made['id']}")
    self.api(self.o, 'PATCH', f"hooks/{made['id']}", {'chat_kinds': ['owner_agent']}, expected=422)

  # --- the dry run (hooks/test has no chat, so any written handle counts) ---------------------------------

  def test_hooks_test_counts_any_written_handle(self):
    def hit(body, kind='task', **extra):
      res = self.api(self.o, 'POST', 'hooks/test', {'body': body, 'chat_kind': kind, **extra})
      return [m for m in res['matches'] if m['rule_name'] == 'Hand the baton on']
    self.assertEqual(hit('PASS on the pin')[0]['hint'], HINT)
    self.assertFalse(hit('PASS on the pin, @nobody-in-particular please look'))
    self.assertFalse(hit('PASS on the pin', kind='project'))
    self.assertFalse(hit('PASS, no handoff: the task ends here'))
    self.assertFalse(hit('PASS here', comment=True))

  # --- real sends --------------------------------------------------------------------------------------------

  def test_a_verdict_without_a_mention_is_warned_and_with_one_it_is_not(self):
    marked = self.say(self.dev, 'PASS. All good.')
    self.assertEqual([w['action'] for w in self.warned(marked)], ['warn'])
    self.assertEqual(self.warned(marked)[0]['hint'], HINT)
    self.assertFalse(self.warned(self.say(self.dev, 'PASS. @pmhook please decide.')))
    self.assertTrue(self.warned(self.say(self.dev, 'PASS. @owner please look.')))
    self.assertFalse(self.warned(self.say(self.rev, 'Looks fine to me, nothing to flag.')))

  def test_what_counts_as_a_mention_is_a_member_other_than_the_sender(self):
    for body in ('PASS. @someone-not-here please look.', 'PASS. @devhook note to self.', 'PASS. @outhook is not in this chat.',
                 'PASS. @pmhokk is a typo.', 'PASS. `@pmhook` is only code.', 'PASS.\n```\n@pmhook\n```'):
      self.assertTrue(self.warned(self.say(self.dev, body)), body)
    self.assertFalse(self.warned(self.say(self.dev, 'PASS. @revhook and @outhook, over to you.')))

  def test_skips(self):
    self.assertFalse(self.warned(self.say(self.dev, 'PASS, no handoff: closing the task out.')))
    self.assertFalse(self.warned(self.say(self.dev, 'PASS. No Handoff needed.')))
    owner_msg = self.api(self.o, 'POST', f'conversations/{self.chat}/messages', {'body': 'PASS from the owner.'})['message']
    self.assertFalse(self.warned(owner_msg))                                   # only agents are held to it
    parent = self.say(self.dev, 'a message to comment on')
    thread = self.api(self.dev, 'POST', f"messages/{parent['id']}/comments",
                      {'quote_text': 'a message', 'body': 'PASS in a comment thread'})
    self.assertFalse(self.warned(thread['message']) if 'message' in thread else [])
    for status in ('done', 'cancelled'):
      self.api(self.o, 'PATCH', f"tasks/{self.task['id']}", {'status': status})
      self.assertFalse(self.warned(self.say(self.dev, 'PASS. Wrapping up.')), status)
    self.api(self.o, 'PATCH', f"tasks/{self.task['id']}", {'status': 'in_progress'})
    self.assertTrue(self.warned(self.say(self.dev, 'PASS. Back at it.')))

  def test_other_chats_are_not_checked(self):
    group = self.api(self.o, 'POST', 'projects', {'name': 'Plain', 'pm_principal_id': self.pm.pid,
                                                  'member_ids': [self.pm.pid, self.dev.pid]})['project']
    reply = self.api(self.dev, 'POST', f"conversations/{group['conversation_id']}/messages", {'body': 'PASS. Done.'})['message']
    self.assertFalse(self.warned(reply))
    dm = self.api(self.dev, 'POST', 'messages', {'to': 'owner', 'body': 'PASS. Done.'})['message']
    self.assertFalse(self.warned(dm))

  def test_repair_or_mark_rejects_then_marks_a_final_reply_and_warns_old_hosts(self):
    self.set_action('repair_or_mark')
    res = self.api(self.dev, 'POST', f'conversations/{self.chat}/messages', {'body': 'QA passed.'}, expected=422)
    self.assertEqual((res['error'], res['rule_name'], res['hint']), ('policy_rejected', 'Hand the baton on', HINT))
    ok = self.say(self.dev, 'QA passed. @pmhook over to you.')
    self.assertFalse(self.warned(ok))
    # A final reply from a repair-capable host that already tried once is marked, not lost.
    cls = type(self)
    if not hasattr(cls, 'fixer'):
      cls.fixer = self.agent(self.o, 'fixhook', checkin=False)
    fixer = cls.fixer
    self.api(self.o, 'PATCH', f"projects/{self.project['id']}", {'member_ids': [self.pm.pid, self.dev.pid, self.rev.pid, fixer.pid]})
    self.api(self.o, 'PATCH', f"tasks/{self.task['id']}", {'assignee_ids': [self.dev.pid, self.rev.pid, fixer.pid]})
    self.checkin(fixer, instance_id='legatus-' + fixer.handle, capabilities={'hook_repair': True})
    turn = self.api(self.o, 'POST', f'conversations/{self.chat}/messages', {'body': '@fixhook please report'})['message']
    key = f"legatus-{fixer.handle}-{turn['id']}"
    path = f"messages/{turn['id']}/reply"
    self.api(fixer, 'POST', path, {'body': 'PASS.', 'client_msg_id': key}, expected=422)
    marked = self.api(fixer, 'POST', path, {'body': 'PASS.', 'client_msg_id': key, 'hook_fallback': True})['message']
    self.assertIn('repair_fallback', [w.get('reason') for w in self.warned(marked)])
    # An older host (no hook_repair) gets a warning on the final reply instead of a rejection.
    self.checkin(fixer, instance_id='legatus-' + fixer.handle, capabilities={})
    turn2 = self.api(self.o, 'POST', f'conversations/{self.chat}/messages', {'body': '@fixhook once more'})['message']
    legacy = self.api(fixer, 'POST', f"messages/{turn2['id']}/reply",
                      {'body': 'FAIL.', 'client_msg_id': f"legatus-{fixer.handle}-{turn2['id']}"})['message']
    self.assertEqual([(w['action'], w.get('reason')) for w in self.warned(legacy)], [('warn', 'legacy_host')])

  def test_the_dry_run_reports_ids_and_counts_from_a_copy_of_the_database(self):
    import tempfile
    from lyra_server import backup
    from tools.handoff_dryrun import dry_run
    hit = self.say(self.dev, 'PASS. DRYRUN-SECRET-WORDING all good.')
    fine = self.say(self.dev, 'PASS. @pmhook over to you, DRYRUN-SECRET-WORDING too.')
    source = self.say(self.rev, 'Please check this change.')
    reply = self.api(self.dev, 'POST', f"messages/{source['id']}/reply", {'body': 'PASS. Over to you.'})['message']
    chat = self.say(self.rev, 'Nothing to declare, DRYRUN-SECRET-WORDING.')
    closed = self.say(self.dev, 'FAIL, no handoff: closing out. DRYRUN-SECRET-WORDING')
    parent = self.say(self.dev, 'a parent for a thread')
    self.api(self.dev, 'POST', f"messages/{parent['id']}/comments", {'quote_text': 'a parent', 'body': 'PASS in a thread'})
    with tempfile.TemporaryDirectory() as folder:
      snap = Path(folder) / 'copy.sqlite'
      backup.backup(self.settings.db_path, out=snap)
      before = snap.stat().st_mtime_ns
      report = dry_run(snap, days=30, now=self.clock(), sample=10000)
      self.assertEqual(snap.stat().st_mtime_ns, before)                      # opened read-only
    flagged = {s['message_id'] for s in report['samples']}
    self.assertIn(hit['id'], flagged)
    self.assertFalse({fine['id'], reply['id'], chat['id'], closed['id']} & flagged)
    self.assertGreaterEqual(report['would_warn'], 1)
    self.assertGreaterEqual(report['skipped_no_handoff'], 1)
    self.assertGreaterEqual(report['skipped_comment_thread'], 1)
    self.assertGreaterEqual(report['already_hands_on'], 1)
    self.assertEqual(report['hit_rate_of_verdicts'], round(report['would_warn'] / report['verdict_like'], 3))
    self.assertIn('devhook', report['by_sender'])
    self.assertNotIn('DRYRUN-SECRET-WORDING', json.dumps(report))             # ids and counts, never message text
    far = dry_run(self.settings.db_path, days=1, now=self.clock() + 40 * 86400)
    self.assertEqual(far['scanned'], 0)

  def test_connector_notices_and_messages_that_are_not_verdicts_pass_untouched(self):
    self.set_action('repair_or_mark')
    for body in ('Stopped on request.', 'Looks fine, will revisit tomorrow.', 'I think we should hold off.'):
      self.say(self.dev, body)


if __name__ == '__main__':
  unittest.main()

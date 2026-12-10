#!/usr/bin/env python3
"""Read-only dry run of the 'Hand the baton on' rule over recent task-chat agent messages.

Run it against a COPY of the database (a backup works), never the live file:

    python3 server/tools/handoff_dryrun.py /path/to/lyra.sqlite --days 30

It opens the database read-only and prints counts and message ids, never message text. A hit is a message the rule
would warn about (or repair) once it is on: an agent's top-level task-chat message that opens with a stage verdict and
mentions nobody who can act. Task status is the status now, not when the message was written.
"""
import argparse
import json
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lyra_server.policy_hooks import (  # noqa: E402
  ChatText, SYSTEM_NOTICES, _compile, chat_context, stage_verdict)

RULE = {'id': 0, 'name': 'Hand the baton on', 'kind': 'handoff_requires_mention', 'action': 'warn', 'project_id': None,
        'chat_kinds': ['task'], 'ignore_code_blocks': False, 'config_json': {}}


def dry_run(db_path, days=30, now=None, sample=10):
  now = time.time() if now is None else now
  conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
  conn.row_factory = sqlite3.Row
  try:
    rule = _compile(RULE)
    rows = conn.execute(
      'SELECT m.id, m.body, m.sender_id, m.conversation_id, m.comment_thread_id, p.handle AS sender, '
      'cv.project_id, cv.task_id FROM messages m JOIN conversations cv ON cv.id=m.conversation_id AND cv.kind=\'task\' '
      "JOIN principals p ON p.id=m.sender_id AND p.kind='agent' WHERE m.created_at>=? AND m.state!='cancelled' "
      'ORDER BY m.id', (now - days * 86400,)).fetchall()
    contexts = {}
    counts = Counter(dict.fromkeys(('scanned', 'verdict_like', 'would_warn', 'already_hands_on', 'skipped_connector_notice',
                                    'skipped_comment_thread', 'skipped_task_closed', 'skipped_no_handoff'), 0))
    by_sender, by_verdict, samples = Counter(), Counter(), []
    for row in rows:
      counts['scanned'] += 1
      if row['body'] in SYSTEM_NOTICES:
        counts['skipped_connector_notice'] += 1
        continue
      if row['comment_thread_id'] is not None:
        counts['skipped_comment_thread'] += 1
        continue
      content = ChatText(row['body'])
      token = stage_verdict(content.markdown[0])
      if token is None:
        continue
      counts['verdict_like'] += 1
      key = (row['conversation_id'], row['sender_id'])
      if key not in contexts:
        contexts[key] = chat_context(conn, {'id': row['conversation_id'], 'project_id': row['project_id'],
                                            'task_id': row['task_id']}, row['sender_id'])
      ctx = contexts[key]
      if ctx.task_status in ('done', 'cancelled'):
        counts['skipped_task_closed'] += 1
        continue
      if 'no handoff' in row['body'].lower():
        counts['skipped_no_handoff'] += 1
        continue
      if rule.matches(content, False, False, ctx):
        counts['would_warn'] += 1
        by_sender[row['sender']] += 1
        by_verdict[token] += 1
        if len(samples) < sample:
          samples.append({'message_id': row['id'], 'task_id': row['task_id'], 'sender': row['sender'], 'verdict': token})
      else:
        counts['already_hands_on'] += 1
    verdict_like = counts['verdict_like']
    return {'days': days, **counts, 'hit_rate_of_verdicts': round(counts['would_warn'] / verdict_like, 3) if verdict_like else None,
            'by_sender': dict(by_sender.most_common()), 'by_verdict': dict(by_verdict.most_common()), 'samples': samples}
  finally:
    conn.close()


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument('database', help='path to a COPY of the Lyra SQLite database')
  parser.add_argument('--days', type=int, default=30)
  parser.add_argument('--samples', type=int, default=10, help='how many message ids to list for review')
  args = parser.parse_args(argv)
  print(json.dumps(dry_run(args.database, args.days, sample=args.samples), indent=2))


if __name__ == '__main__':
  main()

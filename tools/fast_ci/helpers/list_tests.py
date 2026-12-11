#!/usr/bin/env python3
"""Print the ids of the tests under a directory as JSON, so a suite can be split across processes (trusted helper).

Usage: list_tests.py START_DIR PATTERN OUT_JSON
"""
import json
import sys
import unittest


def flatten(suite):
  for item in suite:
    if isinstance(item, unittest.TestSuite):
      yield from flatten(item)
    else:
      yield item


def main(argv):
  start, pattern, out = argv[0], argv[1], argv[2]
  suite = unittest.defaultTestLoader.discover(start, pattern=pattern, top_level_dir=start)
  ids, broken = [], []
  for test in flatten(suite):
    name = test.id()
    (broken if name.startswith('unittest.loader._FailedTest.') else ids).append(name)
  with open(out, 'w', encoding='utf-8') as handle:
    json.dump({'ids': ids, 'broken': broken}, handle)
  return 0


if __name__ == '__main__':
  sys.exit(main(sys.argv[1:]))

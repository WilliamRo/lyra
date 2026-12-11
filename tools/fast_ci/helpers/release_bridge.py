#!/usr/bin/env python3
"""Tier 0 eligibility and forbidden ancestors, computed with the pinned install's deploy/release.py (trusted helper).

Run with the run's own checkout as the working directory (it holds the branch and main in full); it never sees the cache.
Usage: release_bridge.py INSTALL_DIR BASE_SHA TIP_SHA
Prints JSON: {"forbidden": [...], "tier0_eligible": bool, "ineligible": [paths, at most 20], "changed": n}
"""
import json
import os
import subprocess
import sys


def main(argv):
  install, base, tip = argv
  sys.path.insert(0, os.path.join(install, 'deploy'))
  import release                                          # the pinned copy, never one from the branch under test
  forbidden = []
  for short in release.BAD:
    full = subprocess.run(['git', '--no-replace-objects', 'rev-parse', '--verify', '--quiet', short + '^{commit}'],
                          capture_output=True, text=True)
    if full.returncode == 0 and subprocess.run(
        ['git', '--no-replace-objects', 'merge-base', '--is-ancestor', full.stdout.strip(), tip]).returncode == 0:
      forbidden.append(short)
  changes = release.classify(base, tip)
  bad = [path for path, ok in changes if not ok]
  json.dump({'forbidden': forbidden, 'tier0_eligible': not bad, 'ineligible': bad[:20], 'changed': len(changes)},
            sys.stdout)
  return 0


if __name__ == '__main__':
  sys.exit(main(sys.argv[1:]))

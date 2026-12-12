#!/usr/bin/env python3
# =============================================================================
# legatus_manifest.py: write server/lyra_server/legatus_manifest.json from Git (Task #264).
#
# The server compares the Legatus subtree each host reports at check-in with this file. Regenerate it only when a
# Legatus release is approved for the fleet (a Tier 1 release), so server-only or static deploys never raise drift:
#
#   python3 scripts/legatus_manifest.py --tag live-YYYYMMDD-NNN [--recommended usage_ledger] [--required ...]
#
# Epochs number the distinct connectors/legatus trees in the order the live-* release tags first carried them; a seat
# on an older epoch is "behind", one on the target is "current", an unknown tree is neither (a local or newer build).
# No network: it reads the local tags only.
# =============================================================================

import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'server' / 'lyra_server' / 'legatus_manifest.json'


def git(*args):
  return subprocess.run(['git', '-C', str(ROOT), *args], check=True, capture_output=True, text=True).stdout.strip()


def subtree(rev):
  try:
    return git('rev-parse', '--verify', '--quiet', f'{rev}:connectors/legatus')
  except subprocess.CalledProcessError:
    return None


def build(tag, required, recommended, min_protocol):
  root_tree = git('rev-parse', f'{tag}^{{tree}}')
  target = subtree(tag)
  if not target:
    raise SystemExit(f'{tag} has no connectors/legatus')
  known, epoch = {}, 0
  for t in git('for-each-ref', '--sort=creatordate', '--format=%(refname:short)', 'refs/tags/live-*').splitlines():
    tree = subtree(t)
    if tree and tree not in known:
      epoch += 1
      known[tree] = {'tag': t, 'epoch': epoch}
  if target not in known:
    epoch += 1
    known[target] = {'tag': tag, 'epoch': epoch}
  return {
    'target_tag': tag, 'root_tree': root_tree, 'legatus_tree': target, 'legatus_epoch': known[target]['epoch'],
    'min_protocol': min_protocol, 'required_capabilities': sorted(required), 'recommended_capabilities': sorted(recommended),
    'known': known,
  }


def main(argv=None):
  ap = argparse.ArgumentParser(description=__doc__)
  ap.add_argument('--tag', required=True, help='the approved live-* tag hosts should run')
  ap.add_argument('--required', action='append', default=[], help='capability a seat must announce (the card floor)')
  ap.add_argument('--recommended', action='append', default=[], help='capability shown as missing, never an alarm')
  ap.add_argument('--min-protocol', type=int, default=1)
  ap.add_argument('--check', action='store_true', help='exit 1 if the file differs instead of writing it')
  a = ap.parse_args(argv)
  text = json.dumps(build(a.tag, a.required, a.recommended, a.min_protocol), indent=1) + '\n'
  if a.check:
    return 0 if OUT.read_text() == text else 1
  OUT.write_text(text)
  print(f'wrote {OUT.relative_to(ROOT)}')
  return 0


if __name__ == '__main__':
  sys.exit(main())

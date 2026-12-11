#!/usr/bin/env python3
"""Parse every .py file under the given directories with the Python 3.9 grammar (trusted helper).

Exit 0 when all parse; 1 with one line per failure otherwise.
"""
import ast
import os
import sys


def main(argv):
  failures, count = [], 0
  for root in argv:
    for base, dirs, files in os.walk(root):
      dirs[:] = [d for d in dirs if d not in ('__pycache__', '.git')]
      for name in sorted(files):
        if not name.endswith('.py'):
          continue
        path = os.path.join(base, name)
        count += 1
        try:
          with open(path, 'rb') as handle:
            ast.parse(handle.read(), filename=path, feature_version=(3, 9))
        except (SyntaxError, ValueError) as exc:
          failures.append(f'{os.path.relpath(path)}:{getattr(exc, "lineno", 0)}: {getattr(exc, "msg", exc)}')
  for line in failures:
    print(line)
  print(f'{count} files parsed, {len(failures)} failed')
  return 1 if failures else 0


if __name__ == '__main__':
  sys.exit(main(sys.argv[1:]))

"""Recognize encoded bundles and large unified diffs in shared chat messages."""

import base64
import binascii
import re


BASE64_RUN = re.compile(r'[A-Za-z0-9+/=]+(?:\n[A-Za-z0-9+/=]+)*')
HEX_RUN = re.compile(r'[0-9a-fA-F]+')
FENCE = re.compile(r'^( {0,3})(`{3,}|~{3,})([^`~]*)$')
BASE64_LIMIT = 2000
DIFF_LIMIT = 200
BUNDLE_HEADER = re.compile(rb'(?m)^# v[23] git bundle\r?$')
HUNK_HEADER = re.compile(r'^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@')
DIFF_METADATA = ('index ', 'old mode ', 'new mode ', 'deleted file mode ', 'new file mode ',
                 'similarity index ', 'dissimilarity index ', 'rename from ', 'rename to ',
                 'copy from ', 'copy to ', '--- ', '+++ ')
GROUP_DUMP_HINT = ('Attach bundles or patches as files in a direct message; '
                   'post only the commit, SHA-256 and test results here.')


def _encoded_dump(token):
  # Hex-only runs include checksum lists, even when wrapping joins many digests.
  if len(token) < 6 or HEX_RUN.fullmatch(token):
    return False
  if len(token) >= BASE64_LIMIT:
    return True
  try:
    data = base64.b64decode(token + '=' * (-len(token) % 4), validate=True)
  except binascii.Error:
    return False
  return bool(BUNDLE_HEADER.search(data) or data.startswith(b'PACK') or b'PACK\x00' in data)


def _chat_lines(body):
  # Ignore fence labels and remove only the Markdown fence's own indentation.
  lines = []
  fence = ''
  indent = 0
  for line in body.splitlines():
    match = FENCE.fullmatch(line)
    if match and not fence:
      spaces, fence, _ = match.groups()
      indent = len(spaces)
      lines.append('')
    elif match and match[2].startswith(fence) and not match[3].strip():
      fence = ''
      indent = 0
      lines.append('')
    else:
      lines.append(line[min(indent, len(line) - len(line.lstrip(' '))):] if indent else line)
  return lines


def _has_encoded_dump(lines):
  text = '\n'.join(lines)
  for match in BASE64_RUN.finditer(text):
    parts = match[0].split('\n')
    if _encoded_dump(''.join(parts)):
      return True
    if len(parts) == 1:
      continue
    if any(_encoded_dump(part) for part in parts):
      return True
    # A word on either side of wrapped data can belong to a sentence. Decode
    # the complete lines separately so those words don't shift the byte alignment.
    first = 1 if match.start() and text[match.start()-1] != '\n' else 0
    stop = len(parts)
    if match.end() < len(text) and text[match.end()] != '\n':
      stop -= 1
    if (first or stop < len(parts)) and _encoded_dump(''.join(parts[first:stop])):
      return True
  return False


def _has_large_diff(lines):
  count = 0
  for i, line in enumerate(lines):
    file_pair = line.startswith('--- ') and i + 1 < len(lines) and lines[i+1].startswith('+++ ')
    if line.startswith('diff --git ') or file_pair or HUNK_HEADER.match(line):
      count += 1
    elif count and (line.startswith((' ', '+', '-', '\\ No newline at end of file'))
                    or line.startswith(DIFF_METADATA)):
      count += 1
    else:
      count = 0
    if count > DIFF_LIMIT:
      return True
  return False


def contains_group_dump(body):
  lines = _chat_lines(body)
  return (any(line.strip() in ('# v2 git bundle', '# v3 git bundle') or line.startswith('PACK\x00')
              for line in lines)
          or _has_encoded_dump(lines) or _has_large_diff(lines))

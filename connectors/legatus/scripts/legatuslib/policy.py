"""Select one offered, single-use ACP permission option."""

from pathlib import Path, PureWindowsPath
import os
import re
import sys

READ_ONLY = frozenset(('read', 'search', 'think'))
_PATH_KEYS = frozenset({
  'path', 'paths', 'filepath', 'filepaths', 'notebookpath', 'source', 'destination',
  'oldpath', 'newpath', 'sourcepath', 'targetpath', 'destinationpath', 'targetfile',
  'filename', 'from', 'to', 'file', 'files',
})
_HOST_PROTECTED_FILENAMES = frozenset({'.mcp.json', 'claude.md', 'claude.local.md'})
USER_QUESTION_OPTION_RE = re.compile(r'q\d+_(?:opt_\d+|skip)')
_MAX_GLOB_EXPANSIONS = 256
_MAX_GLOB_BRACE_DEPTH = 16
_MAX_GLOB_PATTERN_LEN = 1024
_MAX_GLOB_BRACE_GROUPS = 64
_DOT_META_SEG_RE = re.compile(r'^[.*?!+@()\[\]|]+$')


def _expand_and_resolve_path(path, root):
  if not isinstance(path, str) or not path or '\x00' in path:
    return None
  try:
    cand = Path(path).expanduser()
    if str(cand).startswith('~') or (path.startswith('~') and not cand.is_absolute()):
      return None
    if not cand.is_absolute():
      if root is None:
        return None
      cand = root / cand
    return cand.resolve()
  except (OSError, RuntimeError, ValueError):
    return None


def reject_choice(options):
  """Select a offered single-use rejection option, or cancel if none exists."""
  if isinstance(options, list):
    for option in options:
      if isinstance(option, dict) and option.get('kind') == 'reject_once':
        option_id = option.get('optionId')
        if isinstance(option_id, str) and option_id:
          return {'outcome': {'outcome': 'selected', 'optionId': option_id}}
  return {'outcome': {'outcome': 'cancelled'}}


def is_user_question(tool_call, options):
  """Detect interactive AskUserQuestion permission prompts that must never auto-approve."""
  if isinstance(tool_call, dict) and tool_call.get('title') == 'AskUserQuestion':
    return True
  if isinstance(options, list):
    for option in options:
      if isinstance(option, dict):
        option_id = option.get('optionId')
        if isinstance(option_id, str) and USER_QUESTION_OPTION_RE.fullmatch(option_id):
          return True
  return False


def _extract_paths(tool_call, raw, *, ignore_none_path=False):
  locations = tool_call.get('locations')
  if locations is not None:
    if not isinstance(locations, list) or not all(isinstance(loc, dict) for loc in locations):
      return None
    paths = [loc.get('path') for loc in locations]
  else:
    paths = []
  if isinstance(raw, dict):
    for key, value in raw.items():
      if not isinstance(key, str):
        continue
      norm = key.lower().replace('_', '')
      if norm in _PATH_KEYS:
        if ignore_none_path and norm == 'path' and value is None:
          continue
        if isinstance(value, list):
          if not value:
            return None
          paths.extend(value)
        else:
          paths.append(value)
      elif norm == 'edits' and isinstance(value, list):
        for item in value:
          if isinstance(item, dict):
            for ik, iv in item.items():
              if isinstance(ik, str) and ik.lower().replace('_', '') in _PATH_KEYS:
                if isinstance(iv, list):
                  if not iv:
                    return None
                  paths.extend(iv)
                else:
                  paths.append(iv)
  return paths


def _path_matches_entry(target, entry, *, case_insensitive=False):
  if target == entry or target.is_relative_to(entry):
    return True
  if case_insensitive and target.anchor.casefold() == entry.anchor.casefold() and len(target.parts) >= len(entry.parts):
    return [p.casefold() for p in target.parts[:len(entry.parts)]] == [p.casefold() for p in entry.parts]
  return False


def _relative_parts(target, root, *, case_insensitive=False):
  if target.is_relative_to(root):
    return target.relative_to(root).parts
  if case_insensitive and target.anchor.casefold() == root.anchor.casefold() and len(target.parts) >= len(root.parts):
    if [p.casefold() for p in target.parts[:len(root.parts)]] == [p.casefold() for p in root.parts]:
      return target.parts[len(root.parts):]
  return None


def _is_host_protected_workspace_path(target, roots):
  for ws_root in roots:
    rel = _relative_parts(target, ws_root, case_insensitive=True)
    if rel is None:
      continue
    parts = [p.casefold() for p in rel]
    if '.claude' in parts or (parts and parts[-1] in _HOST_PROTECTED_FILENAMES):
      return True
  return False


def _targets_protected_dir(tool_call, kind, workspace, protected_dirs, *, host_protected_workspace=False):
  """Fail closed if a write or non-read path tool targets any protected directory or file."""
  if (not protected_dirs and not host_protected_workspace) or not isinstance(tool_call, dict) or kind in READ_ONLY:
    return False
  raw = tool_call.get('rawInput')
  paths = _extract_paths(tool_call, raw)
  if paths is None:
    return True
  if not paths:
    return kind in ('edit', 'delete', 'move')
  root = Path(workspace).resolve() if workspace is not None else None
  ws_roots = []
  if workspace is not None:
    ws_roots.append(root)
    raw_root = Path(os.path.normpath(str(Path(workspace).expanduser().absolute())))
    if raw_root != root:
      ws_roots.append(raw_root)
  protected = []
  for p in protected_dirs or ():
    try:
      expanded = Path(p).expanduser()
      abs_p = expanded if expanded.is_absolute() else Path(os.path.abspath(str(expanded)))
      protected.append(Path(os.path.normpath(str(abs_p))))
      protected.append(expanded.parent.resolve() / expanded.name)
      protected.append(expanded.resolve())
    except (OSError, RuntimeError, ValueError):
      return True
  case_ins = host_protected_workspace or sys.platform in ('darwin', 'win32')
  for path in paths:
    if not isinstance(path, str) or not path or '\x00' in path:
      return True
    try:
      cand = Path(path).expanduser()
      if str(cand).startswith('~') or (path.startswith('~') and not cand.is_absolute()):
        return True
      if not cand.is_absolute():
        if root is None:
          return True
        lexical_cands = [Path(os.path.normpath(str(r / cand))) for r in ws_roots]
        cand = root / cand
      else:
        lexical_cands = [Path(os.path.normpath(str(cand)))]
      target = cand.resolve()
    except (OSError, RuntimeError, ValueError):
      return True
    targets_to_check = [*lexical_cands, target]
    for candidate in targets_to_check:
      if any(_path_matches_entry(candidate, entry, case_insensitive=case_ins) for entry in protected):
        return True
      if host_protected_workspace and _is_host_protected_workspace_path(candidate, ws_roots):
        return True
  return False


def _workspace_edit(tool_call, kind, workspace):
  root = Path(workspace).resolve()
  locations = tool_call.get('locations')
  if not isinstance(locations, list) or not locations or not all(isinstance(loc, dict) for loc in locations):
    return False
  paths = [loc.get('path') for loc in locations]
  raw = tool_call.get('rawInput')
  if raw is not None:
    if not isinstance(raw, dict):
      return False
    for key, value in raw.items():
      if not isinstance(key, str):
        return False
      norm = key.lower().replace('_', '')
      if norm in _PATH_KEYS:
        if isinstance(value, list):
          if not value:
            return False
          paths.extend(value)
        else:
          paths.append(value)
      elif norm == 'edits':
        if kind != 'edit' or not isinstance(value, list):
          return False
        for item in value:
          if not isinstance(item, dict):
            return False
          for ik, iv in item.items():
            if not isinstance(ik, str):
              return False
            inorm = ik.lower().replace('_', '')
            if inorm not in ('oldstring', 'newstring', 'replaceall') or not isinstance(iv, (str, bool)):
              return False
      elif norm == 'expectedreplacements':
        if kind != 'edit' or type(value) is not int or value < 1:
          return False
      elif norm in ('recordasartifact', 'modifiedbyuser'):
        if kind != 'edit' or type(value) is not bool:
          return False
      elif norm in ('aiproposedcontent', 'newsource', 'editmode', 'cellid', 'celltype'):
        if kind != 'edit' or not isinstance(value, str):
          return False
      elif norm == 'mode':
        if kind != 'edit' or value not in ('overwrite', 'append'):
          return False
      elif norm not in {'text', 'content', 'oldstring', 'newstring',
                        'oldtext', 'newtext', 'replaceall', 'line'}:
        return False
      elif not isinstance(value, (str, bool, int)):
        return False
  targets = set()
  for path in paths:
    target = _expand_and_resolve_path(path, root)
    if target is None:
      return False
    targets.add(target)
  return all(target != root and target.is_relative_to(root) for target in targets) and (kind != 'move' or len(targets) >= 2)


def _unescape_posix_glob(text):
  out = []
  i = 0
  n = len(text)
  while i < n:
    ch = text[i]
    if ch == '\\':
      if i + 1 >= n:
        return None
      out.append(text[i + 1])
      i += 2
    else:
      out.append(ch)
      i += 1
  return ''.join(out)


def _expand_glob_braces(pattern, limit=_MAX_GLOB_EXPANSIONS):
  if len(pattern) > _MAX_GLOB_PATTERN_LEN:
    return None
  depth = 0
  groups = 0
  i = 0
  n = len(pattern)
  while i < n:
    ch = pattern[i]
    if ch == '\\':
      if i + 1 >= n:
        return None
      i += 2
      continue
    if ch == '{':
      depth += 1
      groups += 1
      if depth > _MAX_GLOB_BRACE_DEPTH or groups > _MAX_GLOB_BRACE_GROUPS:
        return None
    elif ch == '}':
      depth -= 1
      if depth < 0:
        return None
    i += 1
  if depth != 0:
    return None

  def _expand(expr, cap):
    first = -1
    idx = 0
    while idx < len(expr):
      if expr[idx] == '\\':
        idx += 2
        continue
      if expr[idx] == '{':
        first = idx
        break
      idx += 1
    if first < 0:
      return [expr]
    d = 0
    splits = []
    match = -1
    idx = first
    while idx < len(expr):
      if expr[idx] == '\\':
        idx += 2
        continue
      if expr[idx] == '{':
        d += 1
      elif expr[idx] == '}':
        d -= 1
        if d == 0:
          match = idx
          break
      elif expr[idx] == ',' and d == 1:
        splits.append(idx)
      idx += 1
    if match < 0:
      return None
    prefix = expr[:first]
    suffix = expr[match + 1:]
    bounds = [first + 1, *splits, match]
    parts = []
    for k in range(len(bounds) - 1):
      start = bounds[k] if k == 0 else bounds[k] + 1
      parts.append(expr[start:bounds[k + 1]])
    suf_vals = _expand(suffix, cap)
    if suf_vals is None:
      return None
    if len(parts) == 1:
      inner_raw = parts[0]
      inner_plain = _unescape_posix_glob(inner_raw)
      if inner_plain is None or '..' in inner_raw or '..' in inner_plain:
        return None
      inner_vals = _expand(inner_raw, cap)
      if inner_vals is None:
        return None
      branch_vals = []
      seen = set()
      for val in inner_vals:
        for form in ('{' + val + '}', val):
          if form not in seen:
            seen.add(form)
            branch_vals.append(form)
            if len(branch_vals) > cap:
              return None
    else:
      branch_vals = []
      for part in parts:
        expanded = _expand(part, cap)
        if expanded is None:
          return None
        if len(branch_vals) + len(expanded) > cap:
          return None
        branch_vals.extend(expanded)
    if len(branch_vals) * len(suf_vals) > cap:
      return None
    return [prefix + b + s for b in branch_vals for s in suf_vals]

  try:
    return _expand(pattern, limit)
  except RecursionError:
    return None


def _is_safe_glob_candidate(cand):
  if (
    not cand
    or '\x00' in cand
    or cand.startswith(('/', '\\', '~'))
    or re.match(r'^[A-Za-z]:', cand)
    or Path(cand).is_absolute()
    or PureWindowsPath(cand).is_absolute()
    or bool(PureWindowsPath(cand).drive)
  ):
    return False
  for seg in re.split(r'[/\\]', cand):
    if seg == '..' or seg.startswith('~') or re.match(r'^[A-Za-z]:', seg):
      return False
    if '.' in seg and seg != '.' and _DOT_META_SEG_RE.fullmatch(seg) and (seg.startswith('.') or '(' in seg or '[' in seg):
      return False
  return True


def _check_glob_candidates(expr):
  cands = _expand_glob_braces(expr)
  if not cands:
    return None
  unescaped = []
  for cand in cands:
    if not _is_safe_glob_candidate(cand):
      return None
    plain = _unescape_posix_glob(cand)
    if plain is None or not _is_safe_glob_candidate(plain):
      return None
    if plain != cand:
      unescaped.append(plain)
  return unescaped


def _is_safe_glob_pattern(pattern):
  if not isinstance(pattern, str) or not pattern or '\x00' in pattern or len(pattern) > _MAX_GLOB_PATTERN_LEN:
    return False
  try:
    extra = _check_glob_candidates(pattern)
    if extra is None:
      return False
    for plain in extra:
      if ('{' in plain or '}' in plain) and _check_glob_candidates(plain) is None:
        return False
  except RecursionError:
    return False
  return True


def _allowed_read(tool_call, workspace, allowed_read_roots, *, tool_name=None):
  if not isinstance(tool_call, dict):
    return False
  try:
    ws_root = Path(workspace).resolve() if workspace is not None else None
    roots = [Path(r).expanduser().resolve() for r in allowed_read_roots]
  except (OSError, RuntimeError, ValueError):
    return False
  if not roots:
    return False
  raw = tool_call.get('rawInput')
  if raw is not None and not isinstance(raw, dict):
    return False
  raw = raw or {}
  effective_tool = tool_name or tool_call.get('toolName')
  if effective_tool in ('Glob', 'Grep'):
    if effective_tool == 'Glob' and not _is_safe_glob_pattern(raw.get('pattern')):
      return False
    if 'path' in raw and raw['path'] is not None and (not isinstance(raw['path'], str) or not raw['path']):
      return False
    paths = _extract_paths(tool_call, raw, ignore_none_path=True)
    if paths is None:
      return False
    if not paths:
      if ws_root is None:
        return False
      paths = [str(ws_root)]
  else:
    paths = _extract_paths(tool_call, raw)
    if not paths:
      return False
  for p in paths:
    target = _expand_and_resolve_path(p, ws_root)
    if target is None:
      return False
    if not any(_path_matches_entry(target, r, case_insensitive=sys.platform in ('darwin', 'win32')) for r in roots):
      return False
  return True


def permission_choice(
    tool_call, options, policy='read_only', *,
    workspace=None, protected_dirs=None,
    host_protected_workspace=False, allowed_read_roots=None, tool_name=None,
):
  """Return the wire reply and whether the host granted this request."""
  if policy not in ('read_only', 'deny_all', 'allow_all', 'workspace_write', 'full_access'):
    raise ValueError('unknown permission policy')
  if is_user_question(tool_call, options):
    return reject_choice(options), False
  kind = tool_call.get('kind') if isinstance(tool_call, dict) else None
  if _targets_protected_dir(tool_call, kind, workspace, protected_dirs,
                            host_protected_workspace=host_protected_workspace):
    allow = False
  else:
    allow = policy in ('allow_all', 'full_access') or (policy == 'read_only' and isinstance(kind, str) and kind in READ_ONLY)
    if policy == 'workspace_write' and isinstance(kind, str):
      allow = kind in READ_ONLY
      if kind in ('edit', 'delete', 'move') and workspace is not None:
        allow = _workspace_edit(tool_call, kind, workspace)
  if allow and allowed_read_roots is not None and kind == 'read':
    allow = _allowed_read(tool_call, workspace, allowed_read_roots, tool_name=tool_name)
  if not allow:
    return reject_choice(options), False
  if isinstance(options, list):
    for option in options:
      if isinstance(option, dict) and option.get('kind') == 'allow_once':
        option_id = option.get('optionId')
        if isinstance(option_id, str) and option_id:
          return {'outcome': {'outcome': 'selected', 'optionId': option_id}}, True
  return reject_choice(options), False


def decide(tool_call, options, policy='read_only'):
  return permission_choice(tool_call, options, policy)[0]


def delivery_tier(message):
    """Only server envelope fields confer authority. A lower tier always wins."""
    if message.get("widget_bot_wake") is not None:
        return "guest"
    sender = (message.get("sender") or {}).get("kind")
    action = message.get("widget_action")
    levels = ("guest", "system", "agent", "owner")
    tiers = [sender]
    for obj in (message, action if isinstance(action, dict) else {}):
        if "authority" in obj:
            tiers.append(obj["authority"])
    return min((tier if tier in levels else "guest" for tier in tiers), key=levels.index)


def turn_policy(cfg, sender_kind, authority=None):
    levels = ("deny_all", "read_only", "workspace_write", "allow_all", "full_access")
    if authority is not None and authority != sender_kind:
        return min(turn_policy(cfg, sender_kind), turn_policy(cfg, authority), key=levels.index)
    host = cfg["permission_policy"]
    if sender_kind == "owner":
        return host
    if sender_kind in ("agent", "system"):
        # Lyra's own watchdog messages (kind "system") get teammate authority at most: never the Owner's, and never
        # the full_access escalation, whatever full_access_senders lists (Task #260).
        teammate = cfg.get("teammate_policy", "allow_all")
        if (sender_kind == "agent" and host == "full_access" and teammate == "full_access"
                and "agent" in cfg.get("full_access_senders", ["owner"])):
            return "full_access"
        ceiling = "workspace_write" if host == "full_access" or cfg.get("kind") == "codex" else "allow_all"
        return min(host, teammate, ceiling, key=levels.index)
    if sender_kind == "guest":
        return min(host, cfg.get("guest_policy", "deny_all"), "read_only", key=levels.index)
    return "deny_all"

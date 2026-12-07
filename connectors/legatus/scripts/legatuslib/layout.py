"""Move legacy per-handle directories without splitting a CLI root from its guard."""
import json
import os
from pathlib import Path

from . import config
from .connector import store


# All other top-level state names (lock files, control endpoints, the launcher
# and temporary directories) contain a dot and already fail memory_handle().
RESERVED = frozenset({"sessions", "roots", "release"})


def session_handle(value):
    if value in RESERVED:
        raise ValueError(f"reserved Legatus session handle: {value}")
    return store.memory_handle(value)


def is_old_session(path):
    return any((path / name).is_file() for name in ("credentials.json", "acp-session.json", "codex-session.json", "ledger.json", "status.json", "join.lock"))


def plain_directory(path):
    if path.resolve() != path or not path.is_dir():
        raise ValueError(f"expected a local directory without redirection: {path}")


def legacy_cli_roots(root):
    found = {}
    for parent in (root / "roots", root / ".legacy-roots"):
        if not os.path.lexists(parent):
            continue
        plain_directory(parent)
        for cli in parent.iterdir():
            marker = cli / store.LEGATUS_MARKER
            if not os.path.lexists(marker):
                continue
            plain_directory(cli)
            config.check_private(marker)
            handle = session_handle(cli.name)
            data = store.read_json(marker)
            if not isinstance(data, dict) or data.get("handle") != handle:
                raise ValueError(f"CLI marker does not match {handle}")
            if handle in found:
                raise ValueError(f"two legacy CLI roots for {handle}")
            found[handle] = cli
    return found


def check(root, configured):
    """Return each pending handle's (state source, CLI source). Raise on conflicting copies."""
    sessions = root / "sessions"
    handles = {session_handle(h) for h in configured}
    if os.path.lexists(sessions):
        plain_directory(sessions)
        config.check_private(sessions, directory=True)
    cli_roots = legacy_cli_roots(root)
    handles.update(cli_roots)
    handles.update(session_handle(p.name) for p in root.iterdir()
                   if p.name not in RESERVED and not p.name.startswith(".") and p.is_dir() and is_old_session(p))
    moves = {}
    for h in sorted(handles):
        old = root / h
        dest = sessions / h
        cli = cli_roots.get(h)
        if os.path.lexists(old):
            if os.path.lexists(dest):
                raise ValueError(f"both old and new state exist for {h}")
            plain_directory(old)
            config.check_private(old, directory=True)
        else:
            old = None
        if old is None and cli is None:
            continue
        if os.path.lexists(dest):
            plain_directory(dest)
        if cli is not None and os.path.lexists((old or dest) / "cli"):
            raise ValueError(f"two CLI roots for {h}")
        moves[h] = (old, cli)
    # Keep legacy state under a reserved name in place for the operator.
    # Check ordinary handles first so a duplicate is reported by its own name.
    for name in sorted(RESERVED):
        if is_old_session(root / name) or is_old_session(root / (".legacy-" + name)):
            raise ValueError(f"legacy state uses reserved Legatus session handle: {name}")
    return moves


def prepare(root, configured, *, migrate):
    moves = check(root, configured)
    sessions = root / "sessions"
    if moves:
        if not migrate:
            raise ValueError("legacy state found; run legatus install or run to migrate it")
        from .host import exclusive
        with exclusive(root / "host.lock"):
            moves = check(root, configured)
            config.private_directory(sessions)
            for h, (old, cli) in moves.items():
                dest = sessions / h
                if old is not None and old.exists():
                    # Rewrite only known absolute runner-file locations. Doing
                    # this before the rename makes an interrupted move retryable.
                    ledger = old / "model_control.json"
                    if ledger.exists():
                        config.check_private(ledger)
                        records = json.loads(ledger.read_text(encoding="utf-8"))
                        changed = False
                        for record in records.values():
                            for field in ("result_path", "confirm_path", "hook_pid_path"):
                                value = record.get(field)
                                original = root / h
                                if isinstance(value, str) and Path(value).is_relative_to(original):
                                    record[field] = str(dest / Path(value).relative_to(original))
                                    changed = True
                        if changed:
                            store.write_json(ledger, records)
                    old.rename(dest)
                if cli is not None:
                    config.private_directory(dest)
                    cli.rename(dest / "cli")  # includes marker and CLI credentials
    else:
        config.private_directory(sessions)

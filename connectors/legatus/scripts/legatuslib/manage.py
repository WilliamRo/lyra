"""Local operator commands for the release and session roster."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

from . import config, host, identity, layout, release
from .connector import check_url, store


COMMANDS = {"install", "upgrade", "add", "remove", "auto-compact"}


def parsers(sub):
    for name in ("install", "upgrade"):
        cmd = sub.add_parser(name, help=f"{name} a pinned local Legatus release")
        cmd.add_argument("--from", dest="source", help="locally staged Git checkout containing the release tag")
        cmd.add_argument("--tag", help="exact local release tag")
        cmd.add_argument("--tree", help="full repository tree ID published by the release gate")
        if name == "upgrade":
            cmd.add_argument("--rollback", action="store_true")
            cmd.add_argument("--status", action="store_true", help="show auto-upgrade status and circuit breaker state")
            cmd.add_argument("--clear-blocked", action="store_true", help="clear blocked auto-upgrade targets and unpause")
    add = sub.add_parser("add", help="configure a session and optionally adopt its existing identity")
    add.add_argument("handle")
    add.add_argument("--from", dest="source", help="existing lyra-link identity approved by the host owner")
    add.add_argument("--workspace")
    add.add_argument("--provider", help="configured provider key (default: agy or the sole provider)")
    add.add_argument("--server", help="Lyra URL for a new host (inferred from --from when supplied)")
    add.add_argument("--ca-bundle")
    remove = sub.add_parser("remove", help="remove a session from host.json")
    remove.add_argument("handle")
    remove.add_argument("--purge", action="store_true", help="also delete the retired session state after confirmation")
    remove.add_argument("--confirm", metavar="HANDLE", help="supply the exact handle to confirm --purge")
    compact = sub.add_parser("auto-compact", help="set the automatic context compaction threshold")
    compact.add_argument("handle")
    compact.add_argument("threshold", metavar="PCT|off")
    sub.add_parser("list", help="show the session status table").set_defaults(command="status")


def save(doc):
    path = config.config_path()
    if not path.parent.exists():
        config.private_directory(path.parent)
    store.atomic_write_bytes(path, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode(), private_acl=True)


def bootstrap(args, handle):
    server = args.server
    if not server and args.source:
        _, link = identity.source_identity(handle, args.source)
        server = link.get("server_url")
    if not server:
        raise ValueError("supply --server or --from when adding the first session on a new host")
    workspace = config.workspace_path(args.workspace) if args.workspace else config.local_path("~/legatus")
    return {"server": check_url(server), "providers": {"agy": {"command": ["agy", "acp"],
            "quota_cmd": ["agy", "-p", "/quota", "--output-format", "json"], "profile_arg": "--gemini-dir"}},
            "workspaces": [str(workspace)], "sessions": []}


def add(root, args):
    h = layout.session_handle(args.handle)
    doc = config.read_host() if config.config_path().exists() else bootstrap(args, h)
    if args.server and check_url(args.server) != check_url(doc["server"]):
        raise ValueError("server differs from host configuration")
    previous = next((row for row in doc["sessions"] if row["handle"] == h), None)
    if previous:
        if args.workspace and config.workspace_path(args.workspace) != config.workspace_path(previous["workspace"]):
            raise ValueError("session already has a different workspace")
        if args.provider and args.provider != previous["provider"]:
            raise ValueError("session already has a different provider")
    else:
        providers = doc["providers"]
        provider = args.provider or ("agy" if "agy" in providers else None)
        if provider is None and len(providers) == 1:
            provider = next(iter(providers))
        if provider not in providers:
            raise ValueError("select a configured provider with --provider")
        workspace = config.workspace_path(args.workspace) if args.workspace else config.local_path("~/legatus") / h
        if workspace != workspace.resolve():
            raise ValueError("redirected default workspace")
        if workspace.is_relative_to(root) or root.is_relative_to(workspace):
            raise ValueError("workspace and Legatus state must be separate")
        if not args.workspace and not any(workspace.is_relative_to(config.workspace_path(p)) for p in doc["workspaces"]):
            doc["workspaces"] = [*doc["workspaces"], str(workspace)]
        if not args.workspace:
            workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not (workspace / ".git").exists():
                subprocess.run(["git", "-C", str(workspace), "init", "--quiet"], stdin=subprocess.DEVNULL, check=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        elif not workspace.is_dir():
            raise ValueError("--workspace must name an existing directory")
        doc["sessions"].append({"handle": h, "provider": provider, "workspace": str(workspace)})
    rows = config.validate(doc)
    layout.prepare(root, rows, migrate=True)
    sessions = root / "sessions"
    directory = sessions / h
    if directory.resolve() != directory:
        raise ValueError("redirected session state")
    os.environ["LYRA_LINK_STATE_DIR"] = str(sessions)
    if not previous and not directory.exists():
        # Keep failed adoption out of the live roster. If the process exits
        # after the rename, a retry verifies the complete retained identity.
        with tempfile.TemporaryDirectory(dir=sessions, prefix=".add-") as tmp:
            staged = config.private_directory(Path(tmp) / h)
            if args.source:
                os.environ["LYRA_LINK_STATE_DIR"] = tmp
                try:
                    identity.adopt(rows[h], args.source, args.ca_bundle)
                finally:
                    os.environ["LYRA_LINK_STATE_DIR"] = str(sessions)
            staged.rename(directory)
            try:
                save(doc)
            except Exception:
                directory.rename(staged)
                raise
    else:
        config.private_directory(directory)
        if args.source:
            identity.adopt(rows[h], args.source, args.ca_bundle, existing_ok=True)
        elif (directory / "credentials.json").exists():
            config.check_private(directory / "credentials.json")
            if (store.read_json(directory / "credentials.json") or {}).get("server") != rows[h]["server"]:
                raise ValueError("retained session belongs to a different server")
        if not previous:
            save(doc)
    print(f"Configured {h}")


def remove(root, args):
    h = store.memory_handle(args.handle)
    if args.confirm is not None and (not args.purge or args.confirm != h):
        raise ValueError("--confirm must match the handle and accompany --purge")
    if args.purge and args.confirm != h:
        if not sys.stdin.isatty() or input(f"Type {h} to purge its session state: ") != h:
            raise ValueError(f"purge requires confirmation: --confirm {h}")
    doc = config.read_host()
    rows = config.validate(doc, allow_empty=True)
    layout.prepare(root, rows, migrate=True)
    directory = root / "sessions" / h
    if directory.resolve() != directory:
        raise ValueError("redirected session state")
    if args.purge:
        # A running worker can still write until it releases its host lock.
        with host.exclusive(root / "host.lock"):
            for cfg in rows.values():
                if cfg["workspace"].is_relative_to(directory):
                    raise ValueError("workspace inside the session directory; relocate it before purge")
            if directory.exists():
                retired = directory / "retained-workspace.json"
                if retired.is_file() and Path(json.loads(retired.read_text(encoding="utf-8"))).expanduser().resolve().is_relative_to(directory):
                    raise ValueError("retained workspace inside session directory")
            trash = config.private_directory(root / ".purge") / h
            if trash.resolve() != trash:
                raise ValueError("redirected purge directory")
            if trash.exists():
                shutil.rmtree(trash)
            remove_row(doc, h)
            if directory.exists():
                directory.rename(trash)
                shutil.rmtree(trash)
    else:
        if h in rows and directory.exists():
            identity.private_json(directory / "retained-workspace.json", str(rows[h]["workspace"]))
        remove_row(doc, h)
    print(f"Removed {h}")


def auto_compact(root, args):
    raw = args.threshold
    if raw != "off" and not (raw.isascii() and raw.isdecimal() and len(raw) == 2):
        raise ValueError("expected 50 to 95, or off")
    pct = config.compact_threshold(None if raw == "off" else int(raw))
    doc = config.read_host()
    row = next((r for r in doc["sessions"] if r["handle"] == args.handle), None)
    if row is None:
        raise ValueError("unknown session handle")
    row.update(auto_compact_pct=pct, auto_compact_revision=uuid.uuid4().hex)
    config.validate(doc)
    save(doc)
    try:
        result = host.request(root, "auto-compact", args.handle)
    except (FileNotFoundError, ConnectionRefusedError):
        result = None
    if result is not None and not result.get("ok"):
        raise ValueError("setting saved, but the running host did not apply it")
    print(f"{args.handle}: automatic compaction " + ("off" if pct is None else f"at {pct}%"))


def remove_row(doc, h):
    remaining = [row for row in doc["sessions"] if row["handle"] != h]
    if len(remaining) != len(doc["sessions"]):
        doc["sessions"] = remaining
        save(doc)


def enroll(args, join):
    layout.session_handle(args.handle)
    root = config.private_directory(config.state_dir())
    with host.exclusive(root / "manage.lock"):
        _, rows = config.load(migrate=True)
        if args.handle not in rows:
            raise ValueError("unknown session handle")
        with host.exclusive(store.hdir(args.handle) / "join.lock"):
            if args.command == "adopt":
                pid = identity.adopt(rows[args.handle], args.source, args.ca_bundle)
                print(f"Adopted {args.handle} (principal_id={pid})")
            else:
                pid = join(rows[args.handle], sys.stdin.readline().strip())
                print(f"Joined {args.handle} (principal_id={pid})")
    return 0


def _upgrade_status(root):
    from . import auto_upgrade
    raw = config.read_host() if config.config_path().exists() else {}
    cfg = config.auto_upgrade_config(raw)
    live = None
    try:
        live = host.request(root, "auto-upgrade")
    except (OSError, ValueError):
        live = None
    summary = auto_upgrade.status_summary(root, cfg, live=live, diagnostics=True)
    print(json.dumps(summary, indent=2, sort_keys=True))


def run(args):
    root = config.state_dir()
    if args.command in ("install", "upgrade"):
        status_flag = getattr(args, "status", False)
        clear_flag = getattr(args, "clear_blocked", False)
        if status_flag or clear_flag:
            if getattr(args, "rollback", False) or any((args.source, args.tag, args.tree)) or (status_flag and clear_flag):
                raise ValueError("--status and --clear-blocked cannot be combined with each other or upgrade pins")
            if status_flag:
                _upgrade_status(root)
                return 0
            config.private_directory(root)
            from . import auto_upgrade
            with host.exclusive(root / "manage.lock"):
                cleared = auto_upgrade.clear_blocked(root)
            print(f"Cleared {cleared} blocked target(s) and unpaused auto-upgrade.")
            return 0
        upgrade_cfg = {}
        if args.command == "upgrade" and config.config_path().exists():
            upgrade_cfg = config.auto_upgrade_config(config.read_host())
        pin = release.change(root, upgrade=args.command == "upgrade", rollback=getattr(args, "rollback", False),
                             source=args.source, tag=args.tag, tree=args.tree,
                             service_name=upgrade_cfg.get("service_name"),
                             systemd_scope=upgrade_cfg.get("systemd_scope", "user"))
        print(f"Active {pin['tag']} {pin['tree']}\nLauncher: {root / 'legatus.py'}")
    else:
        layout.session_handle(args.handle)
        config.private_directory(root)
        with host.exclusive(root / "manage.lock"):
            if args.command == "add":
                add(root, args)
            elif args.command == "auto-compact":
                auto_compact(root, args)
            else:
                remove(root, args)
    return 0

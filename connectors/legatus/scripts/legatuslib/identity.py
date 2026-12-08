"""Adopt a verified identity and prepare its private lyra-link CLI state."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path

from . import config, layout
from .connector import Client, LyraError, account, store, turnstate


CLI = Path(__file__).resolve().parents[3] / "lyra-link" / "scripts" / "lyra_link.py"


def cli_root(handle):
    return store.state_root() / store.memory_handle(handle) / "cli"


@asynccontextmanager
async def cli_turn(handle, anchor, messages):
    root = cli_root(handle)
    opening = asyncio.create_task(asyncio.to_thread(turnstate.start, root, handle, anchor, messages))
    try:
        yield await asyncio.shield(opening)
    finally:
        # Cancellation during a private-file write must wait for the publisher before cleanup.
        turn_id = await opening
        await asyncio.to_thread(turnstate.clear, root, turn_id)


def clear_stale_cli_turn(handle):
    root = cli_root(handle)
    marker = root / store.LEGATUS_MARKER
    if not marker.exists() or not os.path.lexists(root / store.LEGATUS_TURN_FILE):
        return
    if root.resolve() != root or marker.resolve() != marker:
        raise ValueError("redirected managed CLI state")
    config.check_private(root, directory=True)
    config.check_private(marker)
    if (store.read_json(marker) or {}).get("handle") != handle:
        raise ValueError("managed CLI identity mismatch")
    turnstate.clear(root)


def private_json(path, value):
    store.atomic_write_bytes(path, json.dumps(value).encode(), private_acl=True)


def secret_field(data):
    secret = data.get("account_secret")
    return {"account_secret": secret} if account.is_valid_secret(secret) else {}


def capabilities(cfg, saved):
    return {key: cfg.get(key, saved.get(key, True)) for key in ("images", "files")}


def prepare_cli(cfg, token, principal, ca_bundle, caps):
    handle = cfg["handle"]
    root = cli_root(handle)
    for directory in (root.parent, root, root / handle):
        if directory.resolve() != directory:
            raise ValueError("redirected CLI state directory")
        directory.mkdir(mode=0o700, exist_ok=True)
        config.check_private(directory, directory=True)
    marker = root / store.LEGATUS_MARKER
    if not marker.exists():
        private_json(marker, {"handle": handle})
    config.check_private(marker)
    if (store.read_json(marker) or {}).get("handle") != handle:
        raise ValueError("CLI marker does not match its handle")
    private_json(root / handle / "config.json", {"server_url": cfg["server"], "ca_bundle": ca_bundle,
                                                "supports_images": caps["images"], "supports_files": caps["files"]})
    private_json(root / handle / "credentials.json", {"token": token, "principal": principal})


def source_identity(handle, source):
    source = config.local_path(source)
    if not (source / "credentials.json").is_file():
        source = config.local_path(source / handle)
    if source.is_relative_to(config.state_dir()):
        raise ValueError("expected a separate lyra-link source directory")
    config.check_private(source, directory=True)
    credentials = source / "credentials.json"
    settings = source / "config.json"
    config.check_private(credentials)
    old = store.read_json(credentials) or {}
    if os.path.lexists(settings):
        config.check_private(settings)
        link = store.read_json(settings) or {}
    else:
        link = old
    if not isinstance(old, dict) or not isinstance(link, dict):
        raise ValueError("invalid source configuration")
    return old, link


def adopt(cfg, source, ca_bundle=None, *, existing_ok=False):
    handle = layout.session_handle(cfg["handle"])
    dest = store.creds_path(handle)
    if os.path.lexists(dest) and not existing_ok:
        raise ValueError("this handle already has credentials")
    old, link = source_identity(handle, source)
    if not isinstance(link.get("server_url"), str) or link["server_url"].rstrip("/") != cfg["server"]:
        raise ValueError("source and host must use the same Lyra server")
    token = old.get("token")
    if not isinstance(token, str) or not token or not token.isprintable() or not token.isascii() or " " in token:
        raise ValueError("invalid source credential")
    ca = ca_bundle or link.get("ca_bundle") or cfg["ca_bundle"]
    try:
        principal = Client(cfg["server"], token, ca).me()["principal"]
    except LyraError as exc:
        raise ValueError(f"Lyra identity verification failed (HTTP {exc.status})") from None
    if principal.get("handle") != handle:
        raise ValueError("authenticated handle differs from requested handle")
    pid = principal.get("id")
    if type(pid) is not int or pid <= 0:
        raise ValueError("invalid authenticated principal ID")
    if os.path.lexists(dest):
        config.check_private(dest)
        current = store.read_json(dest) or {}
        if (current.get("server"), current.get("token"), current.get("principal_id")) != (cfg["server"], token, pid):
            raise ValueError("existing session credentials belong to a different identity")
        return pid
    saved = {key: link.get("supports_" + key, link.get(key, True)) for key in ("images", "files")}
    if any(type(value) is not bool for value in saved.values()):
        raise ValueError("invalid source capabilities")
    prepare_cli(cfg, token, principal, ca, capabilities(cfg, saved))
    # Publishing the host credential last makes an interrupted import retryable.
    private_json(dest, {"server": cfg["server"], "token": token, "principal_id": pid, "ca_bundle": ca,
                        "capabilities": saved, **secret_field(old)})
    return pid

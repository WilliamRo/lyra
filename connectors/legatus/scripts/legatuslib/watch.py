"""Daily version watch with durable occurrence IDs and ordered retry."""
import time
import uuid

from . import versions
from .connector import Client, LyraError, store


def default_send(root, doc, occurrence):
    credentials = root / "sessions" / occurrence["sender"] / "credentials.json"
    from .config import check_private
    check_private(credentials)
    creds = store.read_json(credentials) or {}
    if creds.get("server") != doc["server"]:
        raise ValueError("watch sender belongs to a different server")
    client = Client(doc["server"], creds["token"], creds.get("ca_bundle") or doc.get("ca_bundle"))
    return client.send(occurrence["recipient"], occurrence["body"], client_msg_id=occurrence["client_msg_id"])


def run(root, doc, configs, *, send=None, clock=time.time, lookup=None):
    from .host import exclusive
    try:
        with exclusive(root / "watch.lock"):
            return _locked(root, doc, configs, send=send, clock=clock, lookup=lookup)
    except ValueError as exc:
        if str(exc) != "another host operation already holds the lock":
            raise
        print("watch: another run holds the lock")
        return 0


def _locked(root, doc, configs, *, send, clock, lookup):
    sender, recipient = doc.get("watch_handle"), doc.get("watch_to")
    if sender not in configs or not isinstance(recipient, str) or not recipient:
        raise ValueError("configure watch_handle and watch_to")
    path = root / "watch-state.json"
    state = store.read_json(path) or {"host": uuid.uuid4().hex, "conditions": {}, "occurrences": []}
    now = clock()
    lookup = lookup or (lambda argv, cfg: versions.command_token(argv, cfg))
    resolved = []
    # A failed lookup changes nothing and sends nothing, including an old backlog.
    for provider, settings in doc["providers"].items():
        cfg = next((c for c in configs.values() if c["provider"] == provider), None)
        if cfg is None or not settings.get("latest_cmd"):
            continue
        latest = lookup(settings["latest_cmd"], cfg)
        installed, _ = versions.current(root, cfg)
        if latest == "unknown" or installed == "unknown":
            print("watch: version lookup failed")
            return 1
        resolved.append((provider, installed, latest, versions.accepted(root, provider).get("accepted")))
    for provider, installed, latest, accepted in resolved:
        for kind, version in (("update_available", latest if latest != installed else None),
                              ("unaccepted_install", installed if installed != accepted else None)):
            key = provider + ":" + kind
            old = state["conditions"].get(key)
            if old and old["version"] == version:
                continue
            if old:
                for occurrence in state["occurrences"]:
                    if occurrence["condition"] == key and occurrence.get("closed_at") is None:
                        occurrence["closed_at"] = now
                del state["conditions"][key]
            if version is None:
                continue
            state["conditions"][key] = {"version": version}
            body = f"Legatus {versions.name(provider)}: {kind}: {version} (installed {installed}, accepted {accepted or 'none'})."
            state["occurrences"].append({"condition": key, "version": version, "sender": sender,
                                         "recipient": recipient, "body": body, "client_msg_id": str(uuid.uuid4()),
                                         "opened_at": now, "closed_at": None, "sent": False})
    state["occurrences"] = [o for o in state["occurrences"] if not
                            (o["sent"] and o.get("closed_at") is not None and now - o["closed_at"] >= 30 * 86400)]
    versions.write(path, state)  # fsync + rename before the first network request
    for occurrence in state["occurrences"]:
        if occurrence["sent"]:
            continue
        try:
            (send or (lambda o: default_send(root, doc, o)))(dict(occurrence))
        except (LyraError, OSError, ValueError, KeyError):
            print("watch: notification pending")
            return 1  # retain order during an outage
        occurrence["sent"] = True
        versions.write(path, state)
    return 0

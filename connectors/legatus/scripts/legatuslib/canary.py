"""Pinned canary runs and resumable command changes through session drain."""
import time

from . import config, probe, versions
from .connector import store


def path(root, provider):
    return root / "canary" / (versions.name(provider) + ".json")


def start(root, doc, provider, run_id, command, *, version_cmd=None, clock=time.time):
    run = probe.checked_run(root, provider, run_id)
    old = probe.baseline(root, provider)
    diff = probe.changes(old, run, doc["providers"][provider].get("kind", "acp"))
    if old and any(c["class"] == "breaking" for c in diff):
        raise ValueError("breaking probe change: an adapter fix is required")
    handle = doc["providers"][provider].get("canary_session")
    row = next((r for r in doc["sessions"] if r["handle"] == handle and r["provider"] == provider), None)
    if row is None:
        raise ValueError("configure a canary_session for this provider")
    previous = store.read_json(path(root, provider)) or {}
    if previous.get("open"):
        raise ValueError("canary already open")
    before = row.get("command", doc["providers"][provider].get("command", config.DEFAULT_PROVIDER_COMMANDS.get(provider)))
    override = {"command": command, **({"version_cmd": version_cmd} if version_cmd is not None else {})}
    trial = {**doc, "sessions": [{**r, **override} if r is row else r for r in doc["sessions"]]}
    cfg = config.validate(trial)[handle]
    installed, _ = versions.installed(cfg)
    fingerprint = versions.fingerprint(cfg)
    if run.get("provider_fingerprint") and run["provider_fingerprint"] != fingerprint:
        raise ValueError("candidate fingerprint differs from reviewed run")
    if run.get("provider_fingerprint") == fingerprint:
        installed = run["version"]
    if installed != run["version"]:
        raise ValueError("canary binary version differs from reviewed run")
    record = {"open": True, "phase": "starting", "session": handle, "provider": provider,
              "version": run["version"], "run_id": run_id, "digest": run["digest"], "started_at": clock(),
              "turns": 0, "command": command, "previous_command": before,
              "version_cmd": version_cmd,
              "previous_version_commands": {r["handle"]: r.get("version_cmd") for r in doc["sessions"] if r["provider"] == provider},
              "previous_overrides": {r["handle"]: r.get("command") for r in doc["sessions"] if r["provider"] == provider}}
    versions.write(path(root, provider), record)  # intent before changing the roster
    return record


def outcome(root, provider, handle, *, failed=False, turn_id=None, clock=time.time):
    record = store.read_json(path(root, provider)) or {}
    if not record.get("open") or record.get("session") != handle or record.get("phase") not in ("starting", "running", "passed", "rolling", "rolled"):
        return
    # Enforce the deadline before a late third turn can promote the record.
    decide(record, clock())
    if failed:
        record["rollback_all"] = record["phase"] in ("rolling", "rolled")
        record.update(phase="rollback", reason="failed turn or adapter exception")
    elif record["phase"] == "running":
        seen = record.setdefault("turn_ids", [])
        if turn_id is None or turn_id not in seen:
            record["turns"] += 1
            if turn_id is not None:
                seen.append(turn_id)
    decide(record, clock())
    versions.write(path(root, provider), record)


def decide(record, now):
    if record["phase"] in ("starting", "running", "passed") and now - record["started_at"] >= 86400 and record["turns"] < 3:
        record.update(phase="rollback", reason="24 hour timeout")
    elif record["phase"] == "running" and record["turns"] >= 3:
        record["phase"] = "passed"


def tick(root, workers, *, clock=time.time):
    """Host loop replays durable intent after a crash; a restart is queued only once."""
    from .manage import save
    from .host import exclusive
    try:
        with exclusive(root / "canary.lock"):
            for file in (root / "canary").glob("*.json"):
                record = store.read_json(file) or {}
                if not record.get("open"):
                    continue
                handle = record["session"]
                worker = workers.get(handle)
                if worker is None:
                    continue
                decide(record, clock())
                if record["phase"] in ("starting", "running", "passed", "rolling", "rolled") and worker.status.get("phase") == "incompatible":
                    record["rollback_all"] = record["phase"] in ("rolling", "rolled")
                    record.update(phase="rollback", reason="incompatible")
                phase = record["phase"]
                if phase not in ("starting", "rollback", "rolling"):
                    if record != store.read_json(file):
                        versions.write(file, record)
                    continue
                # Serialize roster edits with the local operator commands.
                with exclusive(root / "manage.lock"):
                    doc = config.read_host()
                    handles = ([r["handle"] for r in doc["sessions"] if r["provider"] == record["provider"]]
                               if phase == "rolling" or record.get("rollback_all") else [handle])
                    command = record["previous_command"] if phase == "rollback" else record["command"]
                    for row in doc["sessions"]:
                        if row["handle"] in handles:
                            if phase == "rollback":
                                previous = record["previous_overrides"].get(row["handle"])
                                if previous is None:
                                    row.pop("command", None)
                                else:
                                    row["command"] = previous
                                previous_version = record["previous_version_commands"].get(row["handle"])
                                if previous_version is None:
                                    row.pop("version_cmd", None)
                                else:
                                    row["version_cmd"] = previous_version
                            else:
                                row["command"] = command
                                if record.get("version_cmd") is not None:
                                    row["version_cmd"] = record["version_cmd"]
                    configs = config.validate(doc)
                    save(doc)
                drained = True
                for h in handles:
                    target = config.expand_argv(configs[h]["argv"], workers[h].directory)
                    worker_cfg = workers[h]
                    restart_token = record["run_id"] + ":" + phase
                    if worker_cfg.argv != target or worker_cfg.status.get("restart_token") != restart_token or worker_cfg.restart_requested.is_set():
                        if not worker_cfg.restart_requested.is_set():
                            worker_cfg.request_restart(restart_token)
                        drained = False
                    elif phase != "rollback" and worker_cfg.status.get("phase") not in ("idle", "working", "reply_pending"):
                        drained = False
                if drained:
                    if phase == "rollback":
                        record.update(open=False, phase="rolled_back", closed_at=clock())
                        print("canary rolled back; report the outcome in the task chat")
                    else:
                        record["phase"] = "running" if phase == "starting" else "rolled"
                versions.write(file, record)
    except ValueError as exc:
        if str(exc) != "another host operation already holds the lock":
            raise


def roll(root, provider):
    record = store.read_json(path(root, provider)) or {}
    if not record.get("open") or record.get("phase") != "passed":
        raise ValueError("canary has not passed")
    record["phase"] = "rolling"
    versions.write(path(root, provider), record)

"""Install the two connector trees from a locally staged, pinned Git tag."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile
import time

from . import config, host
from .connector import store
from .host import exclusive


COMPONENTS = ("legatus", "lyra-link")
PROTOCOL_FILE = "connectors/legatus/RELEASE_PROTOCOL"
MANAGER_FILE = "connectors/legatus/scripts/legatuslib/release.py"
HEX = re.compile(r"[0-9a-f]{40}")
TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
LAUNCHER = '''#!/usr/bin/env python3
# legatus-managed-launcher
import json, os, runpy, sys
from pathlib import Path
root = Path(__file__).resolve().parent
pointers = json.loads((root / "release" / "active.json").read_text(encoding="utf-8"))
active = pointers["active"]
tag = active["tag"]
if Path(tag).name != tag or tag in ("", ".", ".."):
    raise SystemExit("invalid active release")
script = root / "release" / tag / "connectors" / "legatus" / "scripts" / "legatus.py"
os.environ.setdefault("LYRA_LEGATUS_STATE_DIR", str(root))
sys.dont_write_bytecode = True
sys.path[0] = str(script.parent)
sys.argv[0] = str(script)
selection = (tag, active["tree"], pointers["activation"])
runpy.run_path(str(script), run_name="__main__", init_globals={"_legatus_selection": selection})
'''


def launcher_needs_update(path):
    if not os.path.lexists(path):
        return True
    config.check_private(path)  # must be an owner-only regular file, never a link
    if path.resolve() != path:
        raise ValueError("redirected stable launcher")
    expected = LAUNCHER.encode()
    with path.open("rb") as stream:
        header = stream.readline(256)
        if header.startswith(b"#!"):
            header = stream.readline(256)
        if header.rstrip(b"\r\n") != b"# legatus-managed-launcher":
            raise ValueError("stable launcher path is already occupied")
        stream.seek(0)
        return stream.read(len(expected) + 1) != expected


def valid_tag(tag):
    if not isinstance(tag, str) or not TAG.fullmatch(tag) or tag.endswith(".") or Path(tag).is_reserved():
        raise ValueError("expected a single portable release tag")
    if tag.casefold() == "active.json":
        raise ValueError("reserved release tag")
    return tag


def check_protocol(tag, value):
    if not re.fullmatch(rb"[0-9]+(?:\r?\n)?", value) or not value.rstrip(b"\r\n").lstrip(b"0"):
        raise ValueError(f"release {tag} requires RELEASE_PROTOCOL of at least 1")


def git(source, *args, data=None):
    result = subprocess.run(["git", "--no-replace-objects", "-C", str(source), *args], input=data, capture_output=True,
                            env=config.noninteractive_git_env(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError("staged Git checkout does not contain the requested release")
    return result.stdout


def object_id(kind, data):
    return hashlib.sha1(kind + b" " + str(len(data)).encode() + b"\0" + data).digest()


def tree_children(proof, expected):
    data = base64.b64decode(proof, validate=True)
    if object_id(b"tree", data).hex() != expected:
        raise ValueError("release metadata does not match the published tree")
    result = {}
    pos = 0
    while pos < len(data):
        end = data.index(b"\0", pos)
        mode, name = data[pos:end].split(b" ", 1)
        digest = data[end + 1:end + 21]
        if len(digest) != 20:
            raise ValueError("incomplete Git tree entry")
        if mode == b"40000":
            result[name] = digest.hex()
        pos = end + 21
    return result


def directory_id(path, executable, prefix=""):
    if path.resolve() != path or not path.is_dir():
        raise ValueError("redirected or missing release directory")
    entries = []
    for child in path.iterdir():
        mode = child.lstat().st_mode
        name = os.fsencode(child.name)
        rel = prefix + child.name
        if child.resolve() != child:
            raise ValueError("redirected release entry")
        if stat.S_ISDIR(mode):
            digest = directory_id(child, executable, rel + "/")
            entries.append((name + b"/", b"40000 " + name + b"\0" + digest))
        elif stat.S_ISREG(mode):
            x = rel in executable if os.name == "nt" else bool(mode & 0o100)
            digest = object_id(b"blob", child.read_bytes())
            entries.append((name, (b"100755 " if x else b"100644 ") + name + b"\0" + digest))
        else:
            raise ValueError("unexpected release entry")
    return object_id(b"tree", b"".join(data for _, data in sorted(entries)))


def verify_at(path, pin):
    if not HEX.fullmatch(pin["tree"]) or path.resolve() != path:
        raise ValueError("invalid release metadata")
    if json.loads((path / "pin.json").read_text(encoding="utf-8")) != pin:
        raise ValueError("installed tag has different release metadata")
    top = tree_children(pin["root_proof"], pin["tree"])
    children = tree_children(pin["connectors_proof"], top[b"connectors"])
    for component in COMPONENTS:
        actual = directory_id(path / "connectors" / component, pin["executable"], component + "/").hex()
        if actual != pin[component.replace("-", "_") + "_tree"] or actual != children[component.encode()]:
            raise ValueError(f"installed {component} tree mismatch")
    if not (path / "connectors/legatus/scripts/legatus.py").is_file():
        raise ValueError("missing Legatus entry point")
    if not (path / MANAGER_FILE).is_file() or not (path / PROTOCOL_FILE).is_file():
        raise ValueError(f"release {pin['tag']} lacks the Wave 2 manager or RELEASE_PROTOCOL")
    check_protocol(pin["tag"], (path / PROTOCOL_FILE).read_bytes())
    return pin


def read_pointers(root):
    path = root / "release" / "active.json"
    config.check_private(path)
    return json.loads(path.read_text(encoding="utf-8"))


def verify_active(root):
    pin = read_pointers(root)["active"]
    return verify_at(root / "release" / valid_tag(pin["tag"]), pin)


def announce_serving(root, selection):
    """Called only after the host owns the lock and its control socket is serving."""
    if not (root / "release/active.json").is_file():
        return
    if selection is None:
        # Direct invocation of the installed script, without the stable launcher.
        pointers = read_pointers(root)
        selection = pointers["active"]["tag"], pointers["active"]["tree"], pointers["activation"]
    tag, tree, activation = selection
    installed = root / "release" / valid_tag(tag) / "connectors/legatus/scripts/legatuslib/release.py"
    if installed == Path(__file__).resolve():
        identity = {"activation": activation, "tree": tree, "pid": os.getpid()}
        store.atomic_write_bytes(root / "serving.json", json.dumps(identity).encode(), private_acl=True)
        return identity


def running_release(root, selection):
    """Task #264: {tag, legatus_tree, protocol} of the managed release this process runs, sent at check-in so the Owner
    sees Legatus drift. A source checkout, a missing pin or anything unreadable reports nothing (the board then shows an
    unknown build, never an alarm)."""
    try:
        if not (root / "release/active.json").is_file():
            return None
        if selection is None:
            pointers = read_pointers(root)
            selection = pointers["active"]["tag"], pointers["active"]["tree"], pointers["activation"]
        tag = valid_tag(selection[0])
        base = root / "release" / tag
        if (base / "connectors/legatus/scripts/legatuslib/release.py").resolve() != Path(__file__).resolve():
            return None
        pin = json.loads((base / "pin.json").read_text(encoding="utf-8"))
        tree = pin.get("legatus_tree")
        protocol = int((base / PROTOCOL_FILE).read_bytes().strip() or b"0")
        if not isinstance(tree, str) or not HEX.fullmatch(tree) or protocol < 1:
            return None
        return {"tag": tag, "legatus_tree": tree, "protocol": protocol}
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None


def is_serving(root, pointers):
    from lyralib import procwatch
    receipt = store.read_json(root / "serving.json") or {}
    if not (pointers.get("activation") and receipt.get("activation") == pointers["activation"]
            and receipt.get("tree") == pointers["active"]["tree"] and type(receipt.get("pid")) is int
            and receipt["pid"] > 0 and procwatch.is_alive(receipt["pid"])):
        return False
    try:
        live = host.request(root, "identify")
    except (OSError, ValueError, EOFError):
        return False
    return (isinstance(live, dict) and live.get("ok") is True and
            all(live.get(key) == receipt[key] for key in ("activation", "tree", "pid")))


def restart_service(root, pointers):
    try:
        from .service import restart
    except ImportError as exc:
        raise ValueError("installed service manager is unavailable") from exc
    restart()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if is_serving(root, pointers):
            return
        time.sleep(0.2)
    raise ValueError("the selected release did not report a serving host after restart")


def export_connectors(source, tree, staged, executable):
    entries = git(source, "ls-tree", "-rz", tree, "--", "connectors/legatus", "connectors/lyra-link")
    files = []
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        metadata, path = entry.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        parts = path.decode("utf-8").split("/")
        if (parts[0] != "connectors" or len(parts) < 3 or parts[1] not in COMPONENTS or
                any(not p or p in (".", "..") or "\\" in p or ":" in p or Path(p).is_reserved() for p in parts)):
            raise ValueError("invalid release member path")
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise ValueError("release may contain only directories and regular files")
        files.append((parts, mode, oid))
    objects = io.BytesIO(git(source, "cat-file", "--batch", data=b"".join(oid + b"\n" for _, _, oid in files)))
    for parts, mode, oid in files:
        actual, kind, size = objects.readline().split()
        data = objects.read(int(size))
        if actual != oid or kind != b"blob" or objects.read(1) != b"\n" or object_id(b"blob", data).hex() != oid.decode():
            raise ValueError("invalid Git blob")
        target = staged.joinpath(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as dest:
            dest.write(data)
        if mode == b"100755":
            executable.append("/".join(parts[1:]))
            target.chmod(0o755)


def check_source(source, tag, tree):
    valid_tag(tag)
    if not isinstance(tree, str) or not HEX.fullmatch(tree):
        raise ValueError("--tree requires the full published Git tree ID")
    ref = "refs/tags/" + tag
    actual = git(source, "rev-parse", "--verify", ref + "^{tree}").decode().strip()
    if actual != tree:
        raise ValueError("tag tree differs from the published pin")
    for name in (MANAGER_FILE, PROTOCOL_FILE):
        entry = git(source, "ls-tree", tree, "--", name)
        if not entry.startswith((b"100644 blob ", b"100755 blob ")):
            raise ValueError(f"release {tag} lacks a regular {name}")
    check_protocol(tag, git(source, "cat-file", "blob", tree + ":" + PROTOCOL_FILE))


def stage(source, tag, tree, parent):
    pin = {"tag": tag, "tree": tree, "executable": []}
    for key, refspec in (("root_proof", tree), ("connectors_proof", tree + ":connectors")):
        pin[key] = base64.b64encode(git(source, "cat-file", "tree", refspec)).decode("ascii")
    for component in COMPONENTS:
        key = component.replace("-", "_") + "_tree"
        pin[key] = git(source, "rev-parse", "--verify", tree + ":connectors/" + component).decode().strip()
    destination = parent / tag
    with tempfile.TemporaryDirectory(dir=parent, prefix=".stage-") as tmp:
        staged = Path(tmp) / "payload"
        staged.mkdir()
        export_connectors(source, tree, staged, pin["executable"])
        (staged / "pin.json").write_text(json.dumps(pin), encoding="utf-8")
        verify_at(staged, pin)
        if os.path.lexists(destination):
            verify_at(destination, pin)
        else:
            # Publish a complete directory before changing the active pointer.
            # Seal the final files, including on Windows where mode maps to read-only.
            for file in staged.rglob("*"):
                if file.is_file():
                    file.chmod(0o555 if file.stat().st_mode & 0o100 else 0o444)
            if os.name != "nt":
                for folder in sorted((p for p in staged.rglob("*") if p.is_dir()), reverse=True):
                    folder.chmod(0o555)
            # Changing a directory's parent updates its ".." entry on POSIX.
            # Leave the payload root writable until the rename has completed.
            staged.rename(destination)
        if os.name != "nt":
            # A retry also finishes sealing a release interrupted at the rename.
            destination.chmod(0o555)
    return pin


def write_pointers(root, pointers):
    store.atomic_write_bytes(root / "release" / "active.json", json.dumps(pointers).encode(), private_acl=True)


def finish_restart(root, pending, restart):
    original = pending["before_restart"]
    try:
        if not is_serving(root, pending):
            if restart is None:
                restart_service(root, pending)
            else:
                restart()
    except Exception as exc:
        write_pointers(root, original)
        if pending["was_serving"] and not is_serving(root, original):
            try:
                if restart is None:
                    restart_service(root, original)
                else:
                    restart()
            except Exception as recovery:
                raise ValueError(f"restart failed ({exc}); previous pointer restored, recovery failed ({recovery})") from exc
        raise
    completed = {"active": pending["active"], "previous": pending["previous"], "activation": pending["activation"]}
    write_pointers(root, completed)
    return completed


def change(root, *, upgrade, rollback=False, source=None, tag=None, tree=None, restart=None):
    from . import layout
    if rollback:
        if not upgrade or any((source, tag, tree)):
            raise ValueError("rollback requires no source or pins")
    else:
        if not all((source, tag, tree)):
            raise ValueError("supply --from, --tag and --tree")
        check_source(source, tag, tree)
    config.private_directory(root)
    with exclusive(root / "manage.lock"):
        launcher = root / "legatus.py"
        update_launcher = launcher_needs_update(launcher)
        if layout.is_old_session(root / "release"):
            doc = config.read_host() if config.config_path().exists() else {"sessions": []}
            layout.prepare(root, [row["handle"] for row in doc["sessions"]], migrate=True)
        parent = config.private_directory(root / "release")
        state = read_pointers(root) if os.path.lexists(parent / "active.json") else {}
        if "before_restart" in state:
            # A process exit between pointer publication and service restart.
            verify_active(root)
            retry_rollback = rollback and state["rolling_back"]
            state = finish_restart(root, state, restart)
            if retry_rollback and not any((source, tag, tree)):
                return state["active"]
        active = state.get("active")
        if upgrade and not active:
            raise ValueError("no active release to upgrade")
        if rollback:
            if not state.get("previous"):
                raise ValueError("rollback requires a previous release and no source or pins")
            pin = state["previous"]
            verify_at(parent / valid_tag(pin["tag"]), pin)
        else:
            if active and not upgrade and (active["tag"], active["tree"]) != (tag, tree):
                raise ValueError("use upgrade to change an installed release")
            if active and active["tag"] == tag and active["tree"] != tree:
                raise ValueError("the installed tag has a different tree")
            pin = stage(source, tag, tree, parent)
        doc = config.read_host() if config.config_path().exists() else {"sessions": []}
        layout.prepare(root, [row["handle"] for row in doc["sessions"]], migrate=True)
        if update_launcher:
            store.atomic_write_bytes(launcher, LAUNCHER.encode(), mode=0o700, private_acl=True)
        if pin == active:
            return pin
        new = {"active": pin, "previous": active, "activation": secrets.token_hex(16)}
        if upgrade:
            new.update(before_restart=state, rolling_back=rollback, was_serving=is_serving(root, state))
        write_pointers(root, new)
        if upgrade:
            finish_restart(root, new, restart)
        return pin

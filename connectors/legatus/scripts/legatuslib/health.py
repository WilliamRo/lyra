"""Read-only operator diagnostics. Never create state, check in or start a provider."""
from collections.abc import Mapping
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time

from . import config, host, layout, service
from .connector import Client, LyraError, check_url, store
from .pool import diagnostic
from .quota import local_identity


def inspect_session(root, handle):
    try:
        state = host.request(root, "inspect", handle)
    except (OSError, KeyError, TypeError, ValueError, OverflowError):
        return {}
    return state if isinstance(state, dict) and state.get("ok") else {}


def cell(value):
    if value is None or value == "":
        return "-"
    return "".join(ch if ch.isprintable() else " " for ch in str(value))


def percentage(value):
    return "-" if value is None else f"{value}%"


def print_status(configs):
    root, _ = service.paths()
    print("HANDLE\tPRINCIPAL_ID\tPHASE\tMESSAGE\tMODEL\tLAST ERROR\tSTOP REASON\tEFFORT\tCONTEXT\tUPTIME"
          "\tPOOL REPORTING\tMODEL WARNING\tAUTO COMPACT\tPAUSED\tLAST COMPACTION\tMODE\tVERSION")
    for handle in configs:
        live = inspect_session(root, handle)
        directory = store.hdir(handle)
        saved = store.read_json(directory / "status.json") or {}
        data = live or saved
        creds = directory / "credentials.json"
        row = private_json(creds) if creds.exists() else {}
        phase = data.get("phase", "offline")
        if not live and phase not in ("offline", "stopped", "incompatible"):
            phase = "offline"
        pct = live.get("context_pct")
        uptime = live.get("uptime")
        values = [handle, row.get("principal_id"), phase, data.get("message_id"), data.get("model"),
                  data.get("last_error"), data.get("stop_reason"), data.get("effort"),
                  percentage(pct), f"{uptime}s" if uptime is not None else None,
                  diagnostic(data.get("pool_reporting")), data.get("model_warning")]
        cfg = configs[handle] if isinstance(configs, Mapping) else {}
        compact = live.get("compaction") or (store.read_json(directory / config.session_filename(cfg)) or {}).get("compaction") or {}
        policy = compact.get("policy") or [None, None]
        if isinstance(configs, Mapping):
            cfg = configs[handle]
            policy = [cfg.get("auto_compact_pct"), cfg.get("auto_compact_revision")]
        threshold = policy[0]
        paused = compact.get("paused") and compact.get("policy") == policy
        last = compact.get("last") or {}
        detail = None
        if last:
            before, after = percentage(last["before_pct"]), percentage(last["after_pct"])
            detail = f"{last['origin']} {before} to {after} {last['at']}"
        values.extend(["off" if threshold is None else percentage(threshold), "yes" if paused else "no", detail])
        print("\t".join(map(cell, [*values, cfg.get("permission_policy") or saved.get("mode"), data.get("provider_version", "unknown")])))


def private_path(path, *, directory=False):
    if path.resolve() != path:
        raise ValueError("redirected " + path.name)
    config.check_private(path, directory=directory)


def private_json(path):
    private_path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("invalid " + path.name)
    return data


class _SourceCheckout(Exception):
    """Raised when doctor runs against an uninstalled git checkout of Legatus."""


def _is_source_checkout(root):
    return not any(os.path.lexists(root / name) for name in ("release", "legatus.py", "serving.json"))


def release_pin(root):
    # Provided by the install/layout component. Checking out this component
    # alone must not yield a successful verification.
    if _is_source_checkout(root):
        raise _SourceCheckout("source checkout (no installed release; run legatus.py install before service install)")
    try:
        from .release import verify_active
    except ImportError:
        raise ValueError("installed release verifier unavailable") from None
    pins = verify_active(root)
    return f"{pins['tag']} ({pins['legatus_tree'][:12]}, {pins['lyra_link_tree'][:12]})"


def running_release(root):
    if _is_source_checkout(root):
        raise _SourceCheckout("source checkout (unpinned)")
    from .release import read_pointers

    selected = read_pointers(root)
    live = host.request(root, "identify")
    if not isinstance(live, dict) or live.get("ok") is not True:
        raise ValueError("running host did not identify its release")
    if not selected["activation"] or live.get("activation") != selected["activation"]:
        raise ValueError("running host activation differs from the selected activation")
    if not selected["active"]["tree"] or live.get("tree") != selected["active"]["tree"]:
        raise ValueError("running host tree differs from the selected release tree")
    return "activation and tree match"


def process_commands():
    if sys.platform.startswith("linux"):
        commands = []
        for proc in Path("/proc").iterdir():
            if not proc.name.isdecimal():
                continue
            try:
                if proc.stat().st_uid == os.getuid():
                    raw = (proc / "cmdline").read_bytes()
                    commands.append([os.fsdecode(w) for w in raw.split(b"\0") if w])
            except (FileNotFoundError, ProcessLookupError):
                continue
        return commands
    if sys.platform == "darwin":
        result = service.execute(["ps", "-ww", "-U", str(os.getuid()), "-o", "command="])
        lines = result.stdout.decode(errors="replace").splitlines()
    elif sys.platform == "win32":
        script = """
$ErrorActionPreference='Stop'
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$candidates=Get-CimInstance Win32_Process -Property Name,ProcessId,CommandLine | Where-Object {
  $_.CommandLine -and
    $_.Name -match 'python|node|bash|^sh[.]exe$|powershell|pwsh|lyra|feishu|lark|bridge|waiter|daemon' -and
    $_.CommandLine -match 'lyra|feishu|lark|bridge|daemon|stream|wait'
}
# Windows PowerShell 5.1 lacks ForEach-Object -Parallel. Bound concurrent
# ownership checks so machines with many active bridges fit the doctor timeout.
$pool=[RunspaceFactory]::CreateRunspacePool(1,20)
$jobs=[Collections.Generic.List[object]]::new()
try {
  $pool.Open()
  foreach ($row in $candidates) {
    $ps=[PowerShell]::Create()
    $job=[pscustomobject]@{shell=$ps; pending=$null; row=$row}
    $jobs.Add($job)
    $ps.RunspacePool=$pool
    $null=$ps.AddCommand('Invoke-CimMethod').AddParameters(@{
      InputObject=$row; MethodName='GetOwnerSid'; ErrorAction='SilentlyContinue'
    })
    $job.pending=$ps.BeginInvoke()
  }
  $a=@(foreach ($job in $jobs) {
    $owner=$job.shell.EndInvoke($job.pending)
    if ($owner.Sid -eq $sid) { $job.row.CommandLine }
  })
} finally {
  foreach ($job in $jobs) { $job.shell.Dispose() }
  $pool.Dispose()
}
ConvertTo-Json -Compress -InputObject $a
"""
        result = service.execute(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script])
        lines = json.loads(result.stdout.decode("utf-8-sig"))
    else:
        raise ValueError("process inspection unsupported")
    commands = []
    for line in lines:
        try:
            words = shlex.split(line, posix=False)
        except ValueError:
            words = line.split()
        commands.append([w.strip('"\'') for w in words])
    return commands


def process_roles(handle, commands):
    roles = set()
    for words in commands:
        if not words:
            continue
        names = [re.split(r"[/\\]", w)[-1].lower() for w in words]
        # Only inspect an executable or a script invoked by an interpreter;
        # an example command embedded in an editor, grep or shell is not a worker.
        program = names[0]
        args = words[1:]
        if re.fullmatch(r"(?:pythonw?(?:\d+(?:\.\d+)*)?|node|bash|sh|pwsh|powershell)(?:\.exe)?", program):
            i = 1
            while i < len(words):
                option = words[i]
                if option in ("-X", "-W"):
                    i += 2
                elif option in ("-u", "-B", "-I", "-E", "-s", "-S", "-NoProfile", "-File") or option.startswith(("-X", "-W")):
                    i += 1
                else:
                    break
            if words[i:i + 1] == ["-m"] and words[i + 1:i + 2] in (["agent_lyra"], ["lyra_link"]):
                program, args = words[i + 1] + ".py", words[i + 2:]
            elif i < len(words) and not words[i].startswith("-"):
                program, args = names[i], words[i + 1:]
            else:
                continue
        if not args:
            continue
        named = any(args[i:i+2] in (["--handle", handle], ["--bot", handle], ["--agent", handle])
                    for i in range(len(args))) or any(
                        item in ("--handle=" + handle, "--agent=" + handle, "--bot=" + handle) for item in args)
        if program in ("lyra_link.py", "lyra-link", "agent_lyra.py"):
            if named or args[1:2] == [handle]:
                # The Lyra CLI bridges also check in and claim deliveries.
                if args[0] in ("stream", "wait", "daemon", "agy-bridge", "kimi-bridge"):
                    roles.add("legacy " + args[0])
        elif named or handle in args:
            if "bridge" in program or "feishu" in program or "lark" in program:
                roles.add("bridge")
            elif "waiter" in program or ("checkin" in program and "daemon" in program):
                roles.add("legacy waiter/daemon")
    return roles


def marker_check(directory, handle, credentials, server, *, cli=None):
    if cli is None:
        cli = directory / "cli"
    for path in (cli, cli / handle):
        private_path(path, directory=True)
    marker = private_json(cli / store.LEGATUS_MARKER)
    principal = private_json(cli / handle / "credentials.json")
    link = private_json(cli / handle / "config.json")
    if (type(credentials.get("principal_id")) is not int or credentials["principal_id"] <= 0
            or marker.get("handle") != handle or not isinstance(principal.get("principal"), dict)
            or principal["principal"].get("handle") != handle
            or principal["principal"].get("id") != credentials.get("principal_id")
            or not credentials.get("token") or principal.get("token") != credentials["token"]
            or link.get("server_url") != server or credentials.get("server") != server):
        raise ValueError("CLI root, marker or identity mismatch")
    return "matches session"


def presence_check(raw, credentials, handle, runtime="acp"):
    server = check_url(raw["server"])
    if credentials.get("server") != server or not credentials.get("token"):
        raise ValueError("mismatched credentials")
    client = Client(server, credentials["token"], credentials.get("ca_bundle") or raw.get("ca_bundle"), timeout=5)
    me = client.request("GET", "/api/v1/me", retries=0)
    p, board = me["principal"], me["presence"]
    if p.get("handle") != handle or p.get("id") != credentials.get("principal_id"):
        raise ValueError("board identity mismatch")
    if not (board.get("online") and board.get("instance_id") == "legatus-" + handle
            and board.get("connector") == "legatus" and board.get("runtime") == runtime):
        raise ValueError("board has no online Legatus instance for this handle")
    return "online"


def profile_check(row, raw, live):
    provider = row["provider"]
    if row.get("kind") == "openai_local":
        expected = ""
    elif row.get("kind") == "claude" and row.get("profile") == "host":
        expected = "host"
    else:
        profile = row.get("profile_dir", raw["providers"][provider].get("profile_dir"))
        if profile:
            profile = config.local_path(profile)
            if not profile.is_dir():
                raise ValueError("configured provider profile directory missing")
        expected = str(profile or "")
    if (not live.get("attached") or live.get("provider") != provider
            or live.get("profile") != expected or not live.get("verified_at")):
        raise ValueError("sign-in unverified for this profile in the current ACP connection")
    return "authenticated provider turn at " + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(live["verified_at"]))


def doctor():
    root, settings = service.paths()
    failures = []

    def check(scope, label, operation):
        try:
            value = operation()
        except _SourceCheckout as exc:
            print(f"INFO\t{scope}\t{label}\t{cell(str(exc))}")
            return None
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError, LyraError, subprocess.SubprocessError) as exc:
            # Never echo response bodies, credential contents or raw command lines.
            detail = type(exc).__name__
            if type(exc) is ValueError:
                detail = str(exc)
            elif isinstance(exc, LyraError):
                detail = f"HTTP {exc.status}"
            print(f"FAIL\t{scope}\t{label}\t{cell(detail)}")
            failures.append(label)
            return None
        print(f"OK\t{scope}\t{label}" + (f"\t{cell(value)}" if isinstance(value, str) else ""))
        return value

    raw = check("host", "private host.json", lambda: config.settings_json(settings))
    check("host", "release trees", lambda: release_pin(root))
    if raw is None:
        return 1
    sessions = check("host", "configured sessions", lambda: config.validate(raw))
    if sessions is None:
        return 1
    check("host", "service environment", lambda: service.environment(raw))
    def state_permissions():
        private_path(root, directory=True)
        control = root / ("control.json" if os.name == "nt" else "control.sock")
        if os.path.lexists(control):
            config.check_private(control, control_socket=os.name != "nt")
        return True

    private_root = check("host", "state permissions", state_permissions)
    if not private_root:
        return 1
    check("host", "running release", lambda: running_release(root))
    from . import auto_upgrade
    def _auto_upgrade_check():
        status, detail, warnings = auto_upgrade.doctor_check(root, raw)
        if status == "info":
            return ("INFO", detail, warnings)
        return ("OK", detail, warnings)
    try:
        au_status, au_detail, au_warnings = _auto_upgrade_check()
        print(f"{au_status}\thost\tauto-upgrade\t{cell(au_detail)}")
        for warn in au_warnings:
            print(f"WARN\thost\tauto-upgrade\t{cell(warn)}")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        detail = str(exc) if type(exc) is ValueError else type(exc).__name__
        print(f"FAIL\thost\tauto-upgrade\t{cell(detail)}")
        failures.append("auto-upgrade")
    moves = check("host", "session layout", lambda: layout.check(root, sessions))
    if moves is None:
        return 1
    for handle in moves:
        print(f"INFO\t{handle}\tsession layout\tmigration pending")
    commands = check("host", "process inspection", process_commands)
    from . import versions
    for provider in raw["providers"]:
        rows = [r for r in sessions.values() if r["provider"] == provider]
        if not rows:
            continue
        row = rows[0]
        installed, _ = versions.current(root, row)
        accepted = versions.accepted(root, provider).get("accepted")
        print(f"INFO\t{provider}\tversions\tinstalled={cell(installed)} accepted={cell(accepted)}")
        for warning in versions.warnings(installed, accepted):
            print(f"WARN\t{provider}\tversions\t{warning}")
        for r in rows:
            state = inspect_session(root, r["handle"]) or store.read_json(root / "sessions" / r["handle"] / "status.json") or {}
            if state.get("phase") == "incompatible":
                error = state.get("last_error", "incompatible")
                if error.startswith("unsupported_protocol:"):
                    error = f"provider speaks ACP protocol {error.split(':', 1)[1]}; Legatus supports 1"
                print(f"FAIL\t{r['handle']}\tprovider protocol\t{cell(error)}")
                failures.append("incompatible")
    for handle, row in sessions.items():
        old, cli = moves.get(handle, (None, None))
        directory = old or root / "sessions" / handle
        def credentials():
            private_path(directory, directory=True)
            return private_json(directory / "credentials.json")
        creds = check(handle, "private session credentials", credentials)
        files_ok = False
        if creds is not None:
            check(handle, "CLI root and marker", lambda: marker_check(directory, handle, creds, check_url(raw["server"]), cli=cli))
            check(handle, "board presence", lambda: presence_check(raw, creds, handle, config.runtime(row)))
            def modes():
                names = [config.session_filename(row), "status.json", "ledger.json", "agent.stderr.log", "account-binding.json"]
                if row.get("kind") == "openai_local":
                    names.append("openai-local-history.json")
                for name in names:
                    path = directory / name
                    if os.path.lexists(path):
                        private_path(path)
                return True
            files_ok = check(handle, "session file modes", modes)
        else:
            for label in ("CLI root and marker", "board presence", "session file modes"):
                print(f"SKIP\t{handle}\t{label}\tprivate session credentials unavailable")
        live = inspect_session(root, handle)
        if creds is not None:
            saved = live or store.read_json(directory / "status.json") or {}
            missing = saved.get("usage_missing")
            if type(missing) is int and missing > 0:
                print(f"WARN\t{handle}\tusage\t{missing} operations with missing or incomplete token counts")
            print(f"INFO\t{handle}\tpool reporting\t{diagnostic(saved.get('pool_reporting'))}")
            if row.get("lyra_provider") == "google" and not local_identity(row):
                print(f"INFO\t{handle}\taccount identity\tno readable account email in profile files (possible OS keyring)")
        if files_ok:
            status = live or store.read_json(directory / "status.json") or {}
            if row.get("kind") == "codex":
                print(f"INFO\t{handle}\tCodex version\t{cell(status.get('codex_version'))}")
            if status.get("model_warning"):
                print(f"WARN\t{handle}\tmodel selection\t{cell(status['model_warning'])}")
        if row.get("auth_mode") == "api_key":
            print(f"INFO\t{handle}\tprovider authentication\tapi_key mode")
        check(handle, "provider sign-in", lambda: profile_check(row, raw, live))
        if row.get("kind") == "claude":
            def claude_check():
                from . import claude
                from .jsonrpc import TransportError
                try:
                    saved = store.read_json(directory / config.session_filename(row)) or {}
                    from .session import _session_identity
                    expected_identity = _session_identity(row, config.expand_argv(row["argv"], directory))
                    same_identity = saved.get("identity") == expected_identity
                    has_saved = bool(same_identity and isinstance(saved.get("id"), str) and saved.get("id"))
                    claimed = bool(same_identity and saved.get("host_workspace_claimed") is True)
                    return claude.doctor_preflight(
                        row,
                        host_workspace_claimed=claimed,
                        has_saved_session=has_saved,
                    )
                except TransportError as exc:
                    raise ValueError(exc.kind) from None
            check(handle, "Claude settings and eligibility", claude_check)
        if row.get("kind") == "openai_local":
            def openai_local_check(r=row):
                from . import local_pool
                info = local_pool.probe_http_endpoint(r["base_url"])
                if info.get("runtime_status") == "offline":
                    raise ValueError("local endpoint unreachable")
                ctx = info.get("context_tokens") or r.get("context_tokens")
                detail = f"reachable ({info.get('runtime_status', 'ready')}"
                if ctx:
                    detail += f", n_ctx={ctx}"
                return detail + ")"
            check(handle, "local endpoint", openai_local_check)
        if config.is_kimi(row):
            check(handle, "Kimi profile policy", lambda r=row: config.check_kimi_profile(r))
        try:                               # Task #264: API usage rows not yet accepted by the server
            from .usage_outbox import UsageOutbox
            outbox = UsageOutbox(Path(root) / "sessions" / handle)      # read only: doctor never creates folders
            pending, rejected = outbox.pending_count(), outbox.reject_count()
        except OSError:
            pending = rejected = 0
        if rejected:
            print(f"WARN\t{handle}\tusage outbox\t{pending} pending, {rejected} rejected by the server (usage-rejects.jsonl)")
        elif pending:
            print(f"INFO\t{handle}\tusage outbox\t{pending} pending")
        if commands is not None:
            roles = process_roles(handle, commands)
            legacy = sorted(roles - {"bridge"})
            if legacy:
                print(f"FAIL\t{handle}\told waiter/daemon\t{', '.join(legacy)}")
                failures.append("legacy")
            else:
                print(f"OK\t{handle}\told waiter/daemon\tnone detected")
            print(f"INFO\t{handle}\tsecondary bridges\t" + ("observed" if "bridge" in roles else "none detected"))
    return int(bool(failures))

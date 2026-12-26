"""Legatus phase 1 host. Run with --help for the local operator commands."""
import argparse
import asyncio
import json
import logging
import subprocess
import sys

from legatuslib import config, host, session
from legatuslib import manage as roster_commands
from legatuslib.connector import LyraError, store
from legatuslib.jsonrpc import TransportError


def main(argv=None):
    raw_argv = sys.argv[1:] if argv is None else list(argv)
    if raw_argv and raw_argv[0] == "grok-quota":
        from legatuslib.grok_quota import main as grok_quota_main
        return grok_quota_main(raw_argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    roster_commands.parsers(sub)
    join = sub.add_parser("join")
    join.add_argument("handle")
    join.add_argument("--invite", choices=["-"], required=True, help="read the one-time invite from stdin")
    adopt = sub.add_parser("adopt")
    adopt.add_argument("handle")
    adopt.add_argument("--from", dest="source", required=True, help="existing lyra-link state directory")
    adopt.add_argument("--ca-bundle", help="CA bundle for the existing Lyra server")
    run = sub.add_parser("run")
    run.add_argument("--once", action="store_true", help="claim at most one message per session")
    run.add_argument("--service-paths", nargs=2, metavar=("STATE", "CONFIG"), help=argparse.SUPPRESS)
    sub.add_parser("status")
    sub.add_parser("doctor", help="check release, local state and board presence without changing them",
                   description="Check the active release, file permissions, CLI markers, board presence, "
                               "provider sign-in and old processes. Sign-in is confirmed by a successful provider "
                               "turn on the current local ACP connection. An unverified check returns nonzero.")
    service_parser = sub.add_parser("service", description="Manage the current user's Legatus service. "
                                    "Set service.env in private host.json for supervisor environment overrides. "
                                    "Windows install prints log-on task XML for manual registration.")
    service_parser.add_argument("action", choices=("install", "uninstall", "status"))
    sub.add_parser("interrupt").add_argument("handle")
    sub.add_parser("restart", help="drain a session, then authorize one fresh provider handshake").add_argument("handle")
    probe = sub.add_parser("probe", help="exercise an isolated provider and compare redacted protocol shapes")
    probe.add_argument("provider")
    probe.add_argument("--accept", dest="accept_id", metavar="RUN-ID")
    probe.add_argument("--note", default="")
    probe.add_argument("--show-unknown", action="store_true")
    probe.add_argument("--command-json", help="probe a candidate argv without changing live sessions")
    probe.add_argument("--version-command-json", help="version command for the candidate interpreter or launcher")
    sub.add_parser("watch", help="run the daily version watch once")
    canary = sub.add_parser("canary", help="start or roll the configured canary")
    canary.add_argument("action", choices=("start", "roll"))
    canary.add_argument("provider")
    canary.add_argument("--run", dest="run_id")
    canary.add_argument("--command-json", help="argv for the binary installed next to the current one")
    canary.add_argument("--version-command-json", help="version command used for the candidate probe")
    sub.add_parser("stop")
    sub.add_parser("kimi-quota", help="query Moonshot Pool #3 usage from KIMI_CODE_HOME without consuming tokens")
    sub.add_parser("grok-quota", help="query Grok unified credits from auth.json without starting a turn")
    vsj = sub.add_parser(
        "verify-silent-job",
        help="audit Windows silent-job XML, command, source spawns, or runtime console-flash behavior",
    )
    vsj.add_argument("--xml", help="path to Windows Task Scheduler XML file (or '-' for stdin)")
    vsj.add_argument("--task-name", help="registered Windows Scheduled Task name to query read-only")
    vsj.add_argument("--command-json", help="JSON argv array or command string to audit statically")
    vsj.add_argument("--run-command-json", help="JSON argv array to execute under the Windows runtime monitor")
    vsj.add_argument("--audit-sources", action="store_true", help="AST-audit Legatus subprocess spawns for Windows console safety")
    vsj.add_argument("--scripts-dir", help="override scripts directory for --audit-sources")
    vsj.add_argument("--logon-type", default="InteractiveToken", help="Task Scheduler LogonType for --command-json")
    vsj.add_argument("--creationflags", help="optional integer creationflags (decimal or 0x hex) for direct-spawn checks")
    vsj.add_argument("--hidden-checkbox", action="store_true", help="mark Task Scheduler Settings/Hidden=true for --command-json")
    vsj.add_argument("--timeout", type=float, default=10.0, help="seconds to wait for --run-command-json")
    vsj.add_argument("--settle", type=float, default=0.3, help="post-exit settle window in seconds for --run-command-json")
    ua = sub.add_parser(
        "upgrade-audit",
        help="read-only readiness audit for manual connector upgrade against a target release tag",
    )
    ua.add_argument("--tag", help="target release tag (for example live-20261226-494-1)")
    ua.add_argument("--from", dest="source", help="local Git checkout path (defaults to auto_upgrade.source or current repo)")
    ua.add_argument("--state-dir", help="override Legatus state directory (read-only)")
    ua.add_argument("--config", dest="config_path", help="override host.json path (read-only)")
    ua.add_argument("--json", dest="as_json", action="store_true", help="output machine-readable JSON")
    ua.add_argument("--strict", action="store_true", help="exit nonzero when upgrade blockers are present")
    apply_au = sub.add_parser("_apply-auto-upgrade", help=argparse.SUPPRESS)
    apply_au.add_argument("--state-dir", required=True)
    apply_au.add_argument("--config-path", required=True)
    apply_au.add_argument("--source", required=True)
    apply_au.add_argument("--tag", required=True)
    apply_au.add_argument("--tree", required=True)
    apply_au.add_argument("--legatus-tree", required=True)
    apply_au.add_argument("--epoch", type=int, required=True)
    apply_au.add_argument("--service-name")
    apply_au.add_argument("--systemd-scope", choices=("user", "system"), default="user")
    apply_au.add_argument("--expected-activation")
    apply_au.add_argument("--switch-token")
    args = parser.parse_args(argv)
    if args.command == "_apply-auto-upgrade":
        try:
            from legatuslib.auto_upgrade import cli_apply
            return cli_apply(args)
        except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
            print(f"legatus: {exc}", file=sys.stderr)
            return 1
    if args.command == "kimi-quota":
        from legatuslib.kimi_quota import main as kimi_quota_main
        return kimi_quota_main()
    if args.command == "probe" and args.show_unknown and not (sys.stdout.isatty() and sys.stderr.isatty()):
        return 4
    # Operator reads must precede config.load(), which prepares state for a worker.
    try:
        if args.command == "service":
            from legatuslib.service import manage
            return manage(args.action)
        if args.command == "doctor":
            from legatuslib.health import doctor
            return doctor()
        if args.command == "verify-silent-job":
            from legatuslib.windows_silent_guard import cli_main as verify_silent_main
            return verify_silent_main(args)
        if args.command == "upgrade-audit":
            from legatuslib.upgrade_audit import cli_main as upgrade_audit_main
            return upgrade_audit_main(args)
        if args.command == "run" and args.service_paths:
            from legatuslib.service import configure_run
            configure_run(*(config.local_path(p) for p in args.service_paths))
    except (ValueError, KeyError, OSError, LyraError, subprocess.SubprocessError) as exc:
        print(f"legatus: {exc}", file=sys.stderr)
        return 1
    try:
        if args.command in roster_commands.COMMANDS:
            return roster_commands.run(args)
        if args.command in ("adopt", "join"):
            return roster_commands.enroll(args, session.join)
        if args.command in ("probe", "watch", "canary"):
            from legatuslib import probe, watch, canary
            root = config.private_directory(config.state_dir())
            doc = config.read_host()
            configs = config.validate(doc)
            if args.command == "watch":
                return watch.run(root, doc, configs)
            cfg = next((c for c in configs.values() if c["provider"] == args.provider), None)
            if cfg is None:
                raise ValueError("provider has no configured session")
            if args.command == "probe":
                if args.command_json:
                    candidate = json.loads(args.command_json)
                    if not isinstance(candidate, list) or not candidate or not all(isinstance(a, str) and a for a in candidate):
                        raise ValueError("--command-json requires a nonempty argv")
                    cfg = {**cfg, "argv": candidate}
                if args.version_command_json:
                    candidate_version = json.loads(args.version_command_json)
                    if (not isinstance(candidate_version, list) or not candidate_version or
                            not all(isinstance(a, str) and a and "\x00" not in a for a in candidate_version)):
                        raise ValueError("--version-command-json requires a nonempty argv")
                    cfg = {**cfg, "version_cmd": candidate_version}
                return probe.command(root, cfg, accept_id=args.accept_id, note=args.note, show_unknown=args.show_unknown)
            with host.exclusive(root / "canary.lock"):
                if args.action == "start":
                    if not args.run_id or not args.command_json:
                        raise ValueError("canary start requires --run and --command-json")
                    canary.start(root, doc, args.provider, args.run_id, json.loads(args.command_json),
                                 version_cmd=json.loads(args.version_command_json) if args.version_command_json else None)
                else:
                    canary.roll(root, args.provider)
            return 0
        if args.command in ("interrupt", "restart", "stop"):
            # The running host can still own a worker removed from host.json.
            root = config.state_dir()
            config.check_private(root, directory=True)
            handle = store.memory_handle(args.handle) if args.command in ("interrupt", "restart") else None
        elif args.command == "status" and not config.config_path().exists():
            root, configs = config.state_dir(), {}
        else:
            root, configs = config.load(migrate=args.command == "run", allow_empty=args.command == "status")
        if args.command == "run":
            # Same lines as Python's default handler (warnings, to stderr), with their time.
            logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s")
            return 0 if asyncio.run(host.run(
                root, configs, args.once, globals().get("_legatus_selection"),
                service_managed=bool(args.service_paths),
                watchdog_cancel=globals().get("_legatus_watchdog_cancel"),
            )) else 1
        elif args.command == "status":
            from legatuslib.health import print_status
            print_status(configs)
        else:
            if not host.request(root, args.command, handle)["ok"]:
                raise ValueError("no matching active turn or host operation")
        return 0
    except TransportError as exc:
        print(f"legatus: {exc.kind}", file=sys.stderr)
        return 1
    except (ValueError, KeyError, OSError, LyraError, subprocess.SubprocessError) as exc:
        print(f"legatus: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

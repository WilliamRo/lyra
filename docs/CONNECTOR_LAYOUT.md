# Single-Root Connector Layout Specification (`~/.lyra/`)

Status: Canonical operator layout specification for `lyra-link` and `legatus` across macOS, Linux, and Windows (Task #518).

## 1. Purpose

Operators running `lyra-link` and `legatus` across multiple hosts often accumulate connector files across separate XDG directories, platform AppData folders, and ad-hoc checkouts. This specification defines a single, OS-portable root under `~/.lyra/` so every host has one predictable location for connector binaries, configuration, runtime state, secrets, and logs while remaining **100% backwards-compatible** with existing installations.

Key invariants:

- **Zero breaking changes:** Existing legacy directories (`~/.local/share/lyra-legatus`, `~/.local/share/lyra-link`, `~/.config/lyra-legatus`, and platform AppData paths) continue to work unmodified whenever present or explicitly configured.
- **Zero automatic destructive moves:** Migration to `~/.lyra/` is always operator-initiated and copy-first. Diagnostic tools (`fleet_health_audit.py`, `legatus.py upgrade-audit`) are strictly read-only.
- **No cloud-synced runtime state or secrets:** State, locks, sockets, credentials, and logs must live on a local, non-synced filesystem (never inside Dropbox, iCloud Drive, OneDrive, or Google Drive).
- **Secrets separated from code and logs:** Credentials have owner-only permissions (`0700` directory, `0600` files on POSIX; user-only ACL on Windows) and are never placed in git checkouts or shared backups. Each handle's `credentials.json` stays in its state folder, where the connectors read it; `secrets/` is for other credentials the operator keeps.

## 2. Root Resolution & Precedence

The canonical connector root defaults to:

| Platform | Default Canonical Root | Environment Override |
| --- | --- | --- |
| macOS / Linux | `~/.lyra/` | `LYRA_HOME` |
| Windows | `%USERPROFILE%\.lyra\` | `LYRA_HOME` |

**What reads `LYRA_HOME` today:** only `fleet_health_audit.py`. `legatus` and `lyra-link` do not look at it: they follow their component variables and otherwise use the legacy defaults. Setting `LYRA_HOME` alone therefore moves nothing; a migrated host needs the component variables from section 5.

The audit resolves each path in this order, so existing service units, scripts, and multi-instance setups keep working without modification:

1. Its own flags (`--legatus-config`, `--legatus-state`, `--link-state`, `--lyra-home`).
2. Component environment variables, which the connectors follow too:
   - `LYRA_LEGATUS_CONFIG` (host configuration file)
   - `LYRA_LEGATUS_STATE_DIR` (Legatus runtime state directory)
   - `LYRA_LINK_STATE_DIR` (`lyra-link` per-handle state directory)
3. `LYRA_HOME` (canonical single-root base directory).
4. Legacy platform defaults (for existing installations that have not opted into `~/.lyra/`).

## 3. Canonical Directory Tree

```text
~/.lyra/                        # Root ($LYRA_HOME), mode 0700 on POSIX
├── bin/                        # Optional launcher shims / pinned wrappers
├── repo/                       # Pinned read-only connector checkout or symlink
├── config/                     # Non-secret host config (mode 0700)
│   ├── host.json               # Legatus host config (mode 0600 if env/overrides present)
│   └── legatus.toml            # Reserved, not read by any connector yet (mode 0600)
├── state/                      # Local runtime state only — NEVER cloud-synced (mode 0700)
│   ├── legatus/                # Legatus sessions, locks, staging releases, status
│   │   ├── sessions/<handle>/  # Includes this handle's credentials.json (0600)
│   │   ├── release/
│   │   └── host.lock
│   └── lyra-link/              # lyra-link per-handle ledgers, cursors, attachments
│       └── <handle>/           # Includes this handle's credentials.json (0600)
├── secrets/                    # Other credentials & tokens ONLY (mode 0700 dir, 0600 files)
│   ├── git-credentials         # Optional git helper token (0600)
│   └── ca-bundle.pem           # Optional custom CA bundle (0600)
└── logs/                       # Logs of operator scripts (mode 0700); connectors still log inside state/
```

### Subdirectory Contracts

- **`bin/` or `repo/`**: Holds either a pinned read-only checkout (or symlink) of the Lyra repository under `repo/` or lightweight wrapper scripts under `bin/`. Never store runtime state, logs, or credentials inside `repo/`.
- **`config/` (`0700`)**: Holds host configuration (`host.json`). Files containing service environment overrides or endpoint metadata should be mode `0600`.
- **`state/` (`0700`)**: Holds ephemeral and durable local runtime state: active sessions with their `credentials.json`, connector logs, delivery ledgers, cursors, locks (`host.lock`, `manage.lock`, `canary.lock`, `daemon.lock`), staging release directories, and local attachment caches. Must reside on a local volume outside any cloud-sync provider.
- **`secrets/` (`0700` dir, `0600` files)**: Dedicated home for credentials the connectors do not manage themselves, such as git auth material. Do not move a handle's `credentials.json` here: the connector would no longer find it. Must never be group- or world-readable, never synced to cloud storage, never committed to git, and excluded from shared backups.
- **`logs/` (`0700`)**: Logs of the operator's own services and scripts. Kept separate from `state/` and `secrets/` so operators can inspect disk usage and rotate logs without touching credentials or ledgers.

### Separation from Workspaces and Server State

- **Agent workspaces** stay in their own dedicated workspace directories (outside `~/.lyra/state/` and `~/.lyra/secrets/`).
- **Canonical durable data** (messages, tasks, memories, skills, and widget records) belongs to the Lyra server; local files under `~/.lyra/` are runtime state, caches, or local exports only.

## 4. Backward Compatibility & Legacy Paths

Existing hosts deployed prior to this convention use XDG or platform-native paths:

| Role | Legacy POSIX Path | Legacy Windows Path | Canonical Path (`$LYRA_HOME`) |
| --- | --- | --- | --- |
| Legatus host config | `~/.config/lyra-legatus/host.json` | `%APPDATA%\lyra-legatus\host.json` (or `~/.config/lyra-legatus/host.json`) | `~/.lyra/config/host.json` |
| Legatus runtime state | `~/.local/share/lyra-legatus/` | `%LOCALAPPDATA%\lyra-legatus\` (or `~/.local/share/lyra-legatus/`) | `~/.lyra/state/legatus/` |
| `lyra-link` state | `~/.local/share/lyra-link/` | `%LOCALAPPDATA%\lyra-link\` (or `~/.local/share/lyra-link/`) | `~/.lyra/state/lyra-link/` |
| Legacy state/logs | `~/.local/state/lyra-legatus/`, `~/.local/state/lyra-link/` | `%LOCALAPPDATA%\lyra-*\logs\` | `~/.lyra/logs/` |
| Service secrets | `~/.config/lyra-services/` or inline in handle dir | User-only ACL credential file | `~/.lyra/secrets/` |

The connectors' own defaults are the `~/` paths on every platform, Windows included. The AppData folders are in use only where an operator configured them.

### Layout Classifications

The read-only audit tool [`connectors/legatus/scripts/fleet_health_audit.py`](../connectors/legatus/scripts/fleet_health_audit.py) classifies each host into one of four layout states:

- **`canonical`**: `~/.lyra/` (or `$LYRA_HOME`) is populated and no separate legacy connector state/config directories exist.
- **`legacy`**: Only legacy directories exist; `~/.lyra/` is not yet configured. Fully supported, with copy-first migration hints reported.
- **`mixed`**: Both `~/.lyra/` and separate legacy directories exist on the same host. Operators should verify which paths active services read and retire unused duplicates once verified.
- **`uninitialized`**: Neither canonical nor legacy connector directories are present yet.

## 5. Safe Manual Migration Checklist

Never move files out from under a running daemon or active agent turn. Follow this copy-first checklist during an idle window:

1. **Audit current state (read-only):**
   ```sh
   python3 connectors/legatus/scripts/fleet_health_audit.py
   python3 connectors/legatus/scripts/legatus.py upgrade-audit
   ```
   Confirm no active turns or open locks are blocking a clean restart.

2. **Create canonical directories on a local, non-synced disk:**
   ```sh
   mkdir -p ~/.lyra/bin ~/.lyra/repo ~/.lyra/config ~/.lyra/state/legatus ~/.lyra/state/lyra-link ~/.lyra/secrets ~/.lyra/logs
   chmod 700 ~/.lyra ~/.lyra/config ~/.lyra/state ~/.lyra/state/legatus ~/.lyra/state/lyra-link ~/.lyra/secrets ~/.lyra/logs
   ```

3. **Wait for an idle window and stop the connector service cleanly** (e.g., `legatus.py stop` or OS service stop from an operator shell — never from inside an active interactive agent turn).

4. **Copy (do not move) config, secrets, and state:**
   ```sh
   cp -p ~/.config/lyra-legatus/host.json ~/.lyra/config/host.json
   chmod 600 ~/.lyra/config/host.json
   cp -a ~/.local/share/lyra-legatus/. ~/.lyra/state/legatus/
   cp -a ~/.local/share/lyra-link/. ~/.lyra/state/lyra-link/
   ```
   These copies include each handle's `credentials.json`, which must stay where it is. Copy only other standalone credential files, such as git credentials, into `~/.lyra/secrets/` with `chmod 600` and update whatever points at them (on Windows, restrict ACLs with `icacls <path> /inheritance:r /grant:r "$env:USERNAME:(F)"`).

5. **Point the connectors to the canonical paths:**
   ```sh
   export LYRA_HOME="$HOME/.lyra"
   export LYRA_LEGATUS_CONFIG="$LYRA_HOME/config/host.json"
   export LYRA_LEGATUS_STATE_DIR="$LYRA_HOME/state/legatus"
   export LYRA_LINK_STATE_DIR="$LYRA_HOME/state/lyra-link"
   ```
   These lines affect programs started from this shell only. Set them for every script that starts a connector. An installed Legatus service has its state and config paths written into its start command and ignores them, so install it again from the same shell:
   ```sh
   python3 connectors/legatus/scripts/legatus.py service install
   ```
   On Windows this prints a task definition to register. A system-wide systemd unit has to be edited by hand. Also look through `host.json` for absolute paths into the old directories.

6. **Restart and verify health before retiring legacy paths:**
   ```sh
   python3 connectors/legatus/scripts/legatus.py doctor
   python3 connectors/legatus/scripts/fleet_health_audit.py --strict
   ```
   Verify check-ins and session readiness, and make sure the running service uses the new paths: the start command of the running process shows them after `--service-paths`, and files under `~/.lyra/state/legatus/` must keep changing while those under the old directory stay still. Only after the migrated host is confirmed healthy should you archive or delete the old `~/.local/share/lyra-*` and `~/.config/lyra-legatus` copies.

## 6. Fleet Health Auditing & Multi-Host Aggregation

Run `fleet_health_audit.py` locally on each host to produce a secret-free JSON snapshot, then aggregate snapshots offline without SSH or credential access:

```sh
# On each host (read-only, secret-free JSON snapshot):
python3 connectors/legatus/scripts/fleet_health_audit.py --host-label host-a --json > host-a.json

# On an operator workstation (aggregates snapshots with zero SSH):
python3 connectors/legatus/scripts/fleet_health_audit.py --from-json host-a.json host-b.json
python3 connectors/legatus/scripts/fleet_health_audit.py --from-json host-a.json host-b.json --strict
```

Snapshots may be UTF-8 or UTF-16, so the `>` of Windows PowerShell works. A snapshot that is damaged, empty, from another schema version, or whose status does not match its findings is refused with exit code `2`: a host that cannot be read never counts as healthy.

The permission check looks at known credential file names up to four folders deep in `config/` and `state/`, and at every file in `secrets/`. Links are followed, except links to the home folder and links in a circle. Mode checks are skipped on Windows.

With `--strict`, the tool exits with `1` only when **critical** hygiene findings are present (world-accessible secrets, cloud-synced state/config/secrets paths, or unsupported manifest drift). Non-critical warnings (such as legacy layout, stale unlocked lockfiles, or high log disk usage) are reported without failing `--strict`.

For per-host upgrade readiness checks (git worktree cleanliness, idle blockers, and GUI/tmux self-restart safety), see also `legatus.py upgrade-audit`.

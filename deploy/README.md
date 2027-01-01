# Deploying lyra-server

Lyra runs on any owner-controlled machine with Python 3.11 or newer. Nothing depends on a particular VPN, sync tool or operating-system directory. Production deployment is a separate, owner-approved step; the files here are examples.

## 1. Install

i. Copy `server/` to the host (any method) and install it into its own virtual environment outside synced folders:
   `python3 -m venv /opt/lyra/venv && /opt/lyra/venv/bin/pip install ./server`
ii. Choose a data directory on a local volume (never Dropbox, iCloud, OneDrive or Google Drive; the server refuses to start there).
iii. Create the administrator: `lyra-server init-admin --username <name>` (prompts for a password of at least 10 characters).
iv. Validate: `lyra-server check-config`.

## 2. Configuration

Set `LYRA_*` environment variables or put the same keys (lowercase, without the prefix) in a TOML file named by `LYRA_CONFIG`. Environment variables win.

| Key | Default | Notes |
| --- | --- | --- |
| `LYRA_BIND`, `LYRA_PORT` | `127.0.0.1`, `8740` | Off loopback, built-in TLS is required. |
| `LYRA_PUBLIC_URL` | unset | Required off loopback; the browser origin for cookies and `Origin` checks. Must be `https` unless loopback. |
| `LYRA_DATA_DIR` | platform user data directory | Database, attachments, backups. Unfinished uploads are in its `incoming/` folder. |
| `LYRA_TLS_CERT`, `LYRA_TLS_KEY` | unset | Built-in TLS (TLS 1.2+). |
| `LYRA_TRUST_PROXY_HEADERS` | `0` | Honor `X-Forwarded-Proto` and `X-Forwarded-For` from a loopback proxy only. |
| `LYRA_COOKIE_SECURE` | `auto` | `auto` sets `Secure` whenever TLS or an `https` public URL is configured. |
| `LYRA_HSTS_MAX_AGE` | `31536000` | Host-scoped `Strict-Transport-Security: max-age=...` emitted only on verified HTTPS non-loopback hostname responses; `0` disables. |
| `LYRA_ALLOW_PLAINTEXT_BIND` | `0` | Only for a private container network where TLS terminates at a proxy; never between machines. |
| `LYRA_CHECKIN_INTERVAL_SEC`, `LYRA_CHECKIN_TTL_SEC` | `15`, `45` | Presence. |
| `LYRA_MESSAGE_TTL_SEC` | `86400` | Undelivered messages for non-MCP connectors fail after this interval. |
| `LYRA_MCP_WAITING_TTL_SEC` | `86400` | Positive seconds. Remote MCP deliveries older than this interval without an active lease settle as delivered (`mcp_stale_archived`). This includes fired reminders. |
| `LYRA_INVITE_TTL_SEC` | `86400` | One-time invites expire after 24 hours. |
| `LYRA_MAX_LARGE_FILE_BYTES` | `2147483648` | Largest file the Owner and agents can send; `0` turns large files off. |
| `LYRA_UPLOAD_TTL_SEC` | `7200` | An upload nobody continues for this long is dropped. |
| `LYRA_STORAGE_RESERVE_GB` | `2.0` | Free disk space that uploads never use. |
| `LYRA_BACKUP_KEEP`, `LYRA_BACKUP_RELEASE_KEEP` | `14`, `10` | Nightly backups and backups made by releases to keep; `0` keeps all of that kind. |
| `LYRA_REMEMBER_ME_DAYS`, `LYRA_SESSION_IDLE_HOURS` | `30`, `12` | Browser sessions. |

## 3. Transport Patterns

- **Built-in TLS:** set `LYRA_BIND` to the host address, `LYRA_TLS_CERT` and `LYRA_TLS_KEY`, and `LYRA_PUBLIC_URL=https://<name>:<port>`. Connectors with a private CA use `--ca-bundle`.
- **TLS reverse proxy on the same host** (Caddy, nginx, a tunnel or a VPN's HTTPS front end): keep `LYRA_BIND=127.0.0.1`, set `LYRA_PUBLIC_URL` to the public `https` origin and `LYRA_TRUST_PROXY_HEADERS=1`, and pass `X-Forwarded-Proto` (`proxy_set_header X-Forwarded-Proto $scheme;` in nginx). Disable response buffering for `/api/v1/events` (SSE). Allow request bodies of 9 MB (`client_max_body_size 9m;` in nginx) so that parts of large files get through.
  - **HSTS policy:** When a request arrives over built-in TLS or a trusted loopback proxy with a single `X-Forwarded-Proto: https` header on a non-loopback, non-IP hostname, `lyra-server` emits host-scoped `Strict-Transport-Security: max-age=31536000` (omitting `includeSubDomains` and `preload` so sibling or self-hosted subdomains can be assessed separately, and keeping plain HTTP / `localhost` development unaffected). To avoid duplicate `Strict-Transport-Security` headers when nginx/Caddy injects its own header (including on proxy `502`/`503` pages), either omit `add_header Strict-Transport-Security` in the proxy or set `LYRA_HSTS_MAX_AGE=0`.
- **Loopback only:** for tests; reach it remotely with an SSH tunnel and set `LYRA_PUBLIC_URL` to the tunnel origin if it differs from the bind address.

## 4. Operations

- **Backup:** `lyra-server backup` writes a consistent copy to `<data>/backups/` and keeps the newest 14 nightly backups and the newest 10 made by releases. Schedule it with the host's scheduler.
- **Attachments in backups:** all backups share one copy of each attachment, in `<data>/backups/files/`. To move a backup to another machine, use `lyra-server backup --out <file>`: it writes `<file>` and a folder `<file>.files`, which belong together. Copying only the `.sqlite` file leaves the attachments behind. Every shared copy is read and checked again once a week; the result is in the output of the command.
- Stop the server before restoring. Run `lyra-server restore <file>` into an empty data directory, or add `--force` to move the existing database and its SQLite sidecars aside as `.replaced-<timestamp>`. Restart the server after the restore succeeds. If copies of some attachments are missing, the restore stops and lists them; `--allow-missing-files` restores the rest.
- If the database is empty or unreadable, only WAL/SHM sidecars remain, or citation bookkeeping is damaged, recover a trusted upper bound on every ID ever issued, including deleted notes, from a later intact database or independent allocation records. Run `lyra-server restore <file> --force --memory-id-floor N` with that bound. If retained events contradict the saved mark and older events have expired, the remaining events provide only a lower bound. The restored database reserves at least N and retains any higher value it can still read from the database. The JSON result reports the reserved ID and whether recovery relied on the supplied bound. If the bound is unknown, keep the original files and investigate an isolated copy before resuming memory writes. An older backup or a single surviving citation alone cannot establish the bound.
- Restore checks the snapshot and the database it would replace separately. If an Owner or currently admitted agent wrote a citation such as `M31` above that database's recorded bound, restore stops before replacing files. The error names the database and bound and lists every conflicting citation and message ID, sorted by citation and then by message. The check includes underscore emphasis and raw text in code and links. Inspect the messages and allocation history, then pass `--memory-id-floor N` with a trusted bound at least as high as the recorded bound to acknowledge the discrepancy. Message text alone never raises the next ID. If retention erased all contradictory evidence, a stale mark can still look consistent.
- **One server per data folder:** `serve` locks `<data>/board.lock` while it runs. A restart may overlap: the new server waits up to 10 seconds for the old one to leave. The lock ends with the process, so there is never a stale one to delete.
- **Restoring with external storage:** Never run a second copy of the data folder with external storage switched on. A plain copy carries the same `writer` token in `external_store`, so the storage cannot tell the two servers apart. A restored database starts in `restored` mode (files can be read; nothing is moved or deleted until the Owner chooses **Resume** in Senate, which writes a new `writer` token to the storage marker so any older server stops writing).
- **Password reset:** `lyra-server reset-password --username <name>` also signs out all browser sessions.

## 5. Examples

- [Home Mac mini with launchd](examples/home-mac-mini/README.md)
- [Linux with systemd and a TLS proxy](examples/linux-systemd/README.md)


## 6. Deploy a reviewed train

Run `python deploy/release.py` from the operator's `main` checkout using Python 3.11 or newer. The checkout must already contain both release scripts. Copy `deploy/release.example.toml` **outside** the checkout. Set `LYRA_DEPLOY_CONFIG` to that file or pass `--config`. Git uses the controller's configured remote and credential helper. The target needs its existing server installation, its service configuration, a Python build environment with the wheel backend, and local access to its database and service health endpoint. The controller needs access to the public HTTPS origin.

```sh
python deploy/release.py --ref train/1-1 --commit "$APPROVED_COMMIT" --tree "$APPROVED_TREE" --tag live-20260101-1 --dry-run
```

Supply both full SHA values from the review. The dry run fetches the train, checks its ancestry and tag, probes an atomic push, acquires the target lock, checks the effective worker account and its access to the release paths, and runs the installed server's configuration and local health checks. The controller checks public health and static files against the current installation. The receipt lists the worker account, transport arguments and planned commands, including commands that run under another account. Remove `--dry-run` to deploy. `--json` writes the receipt on one line. `--tier0-static` requests the no-backup path. It requires a baseline manifest matching remote `main` and a nonempty diff of regular static assets or tests. Python under `static/` disqualifies the train. A first deployment uses the full backup path.

### 6.1 Target configuration

Set `[target].build_python` to an interpreter with `setuptools` and `wheel` available for offline builds. If the runtime virtual environment lacks them, use a system Python that has both.

`target_mode` selects a local process or noninteractive SSH. Both use the same target worker. All paths in `[target]` are absolute on the target. The worker runs as the local or SSH operator. Put `lock_path`, `manifest_path`, `releases_dir`, `previous_dir` and external overlay sources under the operator's private state directory (mode `0700` on POSIX). Pre-create the parents of the lock and manifest. The dry run probes each configured state path for write access. A concurrent run reports the lock holder's PID.

The optional `[target].service_prefix` runs configuration checks, backups, backup discovery and read-only database checks as the service account. Fixed probe programs report schema, integrity, foreign-key status and counts of verified attachments and avatars. For a schema change, the service helper copies the verified backup into a file already opened by the operator. The rehearsal runs on that private copy. Single-account targets can use an empty prefix.

Provide non-secret command arguments as TOML arrays. `pid_command` prints one service PID. `env_check` lists required environment key names. On targets without procfs, configure `env_keys_command` to read a PID from stdin and exit successfully only if the listed keys exist. `privilege_prefix` applies to restart, PID checks, environment checks, and backup permissions. `install_prefix` selects the account for installing the wheel, restoring the package and copying validated runtime images. That account needs read access to the staged wheel, retained snapshot and overlay sources, plus write access to the installation. Use the service manager's noninteractive mode. Keep Git and SSH authentication in their native helpers.

Use `local_url` for target-side health and `base_url` for controller-side public HTTPS. A top-level `ca_bundle` names a CA file on the controller. The optional `[target].ca_bundle` names a CA file on the target for local HTTPS. In local mode the controller also uses the target CA when the top-level setting is omitted. `port` optionally overrides the local health port. `[target.overlays]` maps installed static subdirectories to external directories of PNG, JPEG, GIF, or WebP files. Overlay paths must be disjoint from Git-tracked files. Every tracked static file is verified on disk and over HTTPS, including the exact query strings of same-origin resources loaded by the served index. This includes scripts, stylesheets, icons, preload links, manifests, and image or media sources. Navigation links such as `<a href="/guest">` can point to application routes.

### 6.2 Retry and rollback

After a cutover the worker holds its lock and keeps the pending record while the controller verifies public health, the index and tracked assets against the pinned Git blobs. On success the worker commits the manifest, activates the snapshot and clears the pending record. The controller then publishes `main` and the tag in a single atomic push. A failed public check triggers database-checked rollback. The controller verifies the restored public bytes before the worker commits the rollback. If publication fails, resolve the reported Git conflict and rerun with the same pins. The retry verifies the live installation and publishes without another restart.

If the controller disconnects before commit, the target keeps its pending record. On retry, the controller checks remote `main` and the tag. An unpublished cutover recovers and verifies the previous snapshot. Start a fresh pinned invocation to deploy again. If both refs already identify the pending candidate, retry and `rollback` both verify its installed and public bytes and finish committing its metadata in place. A conflicting ref or failed verification leaves the record available for inspection. On POSIX the worker syncs the containing directories before acknowledging metadata changes.

Each commit of a release or a rollback then tidies up on the target. It keeps the newest 5 release attempts in `releases_dir` and the newest 5 package snapshots in `previous_dir`, plus the snapshot that `active.json` names, which failed releases can leave older than those. Only real folders with names the tool gave out are removed; links, files and other folders stay. The database copy of a migration rehearsal is removed as soon as the rehearsal ends, also when it fails: the verified backup it was made from remains. A cleanup that fails prints a warning and never fails the release. The next commit tries again.

Before replacing package files, rollback records the source and destination commits, snapshot and available backup. Recovery reads the live database and checks its integrity, foreign keys and actual schema against the snapshot. Both automatic and explicit rollback reapply current validated image overlays. If rollback stops partway through, fix the reported cause and rerun the rollback command. It uses the recorded snapshot until the service, files and restored manifest pass verification.

Run `python deploy/release.py rollback --dry-run` to inspect recovery of the retained package. Remove `--dry-run` to restore it and verify health and parity. The recovery receipt compares the restored commit with remote `main` and recommends a reviewed revert train when the restored commit is an ancestor of a newer `main`. If the live database fails the rollback checks, the tool retains the pending record and prints operator recovery instructions. Set `stop_command` to include the service-stop command. Inspect writes since the backup before choosing a database recovery point, then rerun rollback with the original config.

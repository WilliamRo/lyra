# Fast CI runner

A zero-token, push-triggered check runner for Lyra (Task #262). It watches the Git remote, runs a short check matrix on
the newest commit of each branch inside a sandbox, and reports green or red to Lyra's `POST /api/v1/ci/runs`. It posts no
chat messages and wakes no agent: the board shows the result on the task (strip row and CI tab), and agents read it with
`lyra_link.py ci-status --task N`.

Everything in this directory and this runbook is generic. Use your own host names, users and paths in the real files and
keep them out of the repository.

## 1. What it does

- Every 20 s it runs `git ls-remote` for `main`, `tasks/*` and `train/*` and ignores every other ref.
- A changed branch is queued; only the newest commit of a branch ever runs. If a newer commit arrives while an older run is
  still going, the old run's process tree is killed and reported as `cancelled` ("superseded by ..."); the newest commit
  then runs. One run at a time: `main` and `train/*` first, then the others, the oldest change first in each group. A
  running check is never stopped for another branch. Over `max_queue`, the oldest waiting `tasks/*` branch is dropped first.
- A run fetches the branch and `main` into a private bare cache, makes a separate checkout of the commit in a throwaway
  directory, and runs the checks below. The result is posted as it goes (queued, running, then passed, failed, error or
  cancelled) with the pins (branch, commit, tree, base main), every check, and a few numbers.
- On start it removes leftover checkouts, closes the run a crash or power cut left open as `error` ("interrupted by a host or
  service restart"), and queues the newest commit of every branch that moved while it was down. The very first start only
  records the current branch tips (`seed_on_first_start`); only later pushes run.

## 2. The checks

Always, on every push:

| Check | Meaning |
| --- | --- |
| `diff check` | `git diff --check` from the merge base with main |
| `behind main` | information only: how far the branch is behind main |
| `forbidden ancestors` | the commits listed in `deploy/release.py` (`BAD`) must not be in the history |
| `static stamps` | `stamp_static_versions.py --check` |
| `cold gzip` | the cold critical static bundle against `cold_gzip_budget` (358,400 B) |
| `public audit` | `public_audit.py --git-ref HEAD --check-history`; any finding fails the run |
| `stray files` | added files that are empty (except `__init__.py`), `.orig`, `.rej`, `.pyc`, `.DS_Store`, or over 2 MiB |
| `static hygiene` | `StaticHygieneTests`; no suite below repeats them |
| `tier 0 eligibility` | information only: would this change ship as Tier 0 |

By changed path (a docs-only change runs none of these):

| Paths | Check |
| --- | --- |
| `scripts/` | `scripts suite` |
| `server/` (not `static/`), `deploy/` | `server suite`: the non-browser tests, split over `shards.server` processes. It leaves out `test_js_modules` when the static js suite runs too |
| `server/lyra_server/static/`, `server/tests/js/` | `static js suite`: the rest of `test_js_modules` (needs `node`) |
| `connectors/legatus/` | `legatus syntax` (Python 3.9 grammar) and `legatus suite`, split over `shards.legatus` processes; a failure confined to tests named in `known_flaky` is retried once and shown as `flaky` |
| `connectors/lyra-link/` | `lyra-link suite` |
| `tools/fast_ci/` | `fast ci suite` |

A suite that already passed is not run again for another push with the same files (tree) on the same `main`, for example a
`train/*` branch at the tested commit of its `tasks/*` branch. The check then reads `reused from <branch> @ <commit> (...)`,
names the run that really executed it, and takes 0 ms. The checks that run on every push are never reused. Only a clean pass
of a passed run counts, not `flaky`, and any new commit on `main` makes every suite run again. The last 64 results
(`passed_cache_limit`) are kept in the state file, also over a restart and an upgrade of the runner. After changing the
runner, `python` or the sandbox, start once with `"passed_cache_limit": 0`: that forgets them, and 0 also turns reuse off.

The 270-test Chrome suite stays a release gate and is not part of fast CI.

The server and Legatus tests are split so that every process should take equally long. `durations.json` holds the measured
seconds. A test that is not in it counts like the others of its class or module, or like the average test, so new tests need
no entry. When the shard times in a report drift apart, measure again on a development computer and commit the file. It takes
effect once the pinned install has it:

```sh
python3 tools/fast_ci/helpers/measure_tests.py
```

## 3. Trust model

Tests are code from the branch, and they run as the same host user as the service. File permissions cannot keep a test
away from the service's own files, so the sandbox does it with a mount namespace instead, and the service proves it at
every start.

- **Pinned code.** The runner and every helper script it executes come from its own **pinned install** (`install_dir`, a
  Git checkout you update on purpose). It never executes anything from `tools/fast_ci/` in the branch under test, and it
  audits the branch with the pinned copies of `public_audit.py`, `stamp_static_versions.py` and `deploy/release.py`. Nothing
  from the branch runs before the `static hygiene` check, so the pinned scripts read the checkout first.
- **What a test can see and write.** Its own checkout (`work_dir`, a fresh repository with its own object copy, not a
  worktree of the cache), a throwaway `HOME` and `TMPDIR`, and the system, read-only by the service unit
  (`ProtectSystem=strict`; only the two state directories are writable, and tests cannot see the first). The pinned install
  is made read-only inside the sandbox as well.
- **What a test cannot see or change.** Inside the sandbox the launcher mounts an empty read-only filesystem over the
  `state_dir` (state file, bare Git cache, the Git configuration the service uses for every `ls-remote` and `fetch`), over
  every folder in `hidden_paths` (`/etc/fast-ci`), over `/run` (sockets of system services), and binds `/dev/null` over the
  reporter token file, the Git credential file and the runner's configuration file. It then drops every capability, forbids
  gaining any (`no_new_privs`, no-root secure bits) and stops child user namespaces from being created. A test therefore
  cannot read the token or the credential, cannot write a Git credential helper or URL rewrite that the next poll would run
  with network access, and cannot unmount a hiding mount; a mount it could copy in a child namespace stays locked. The Git
  configuration files are also rewritten before every git command of the service.
- **Mapped root without capabilities.** Inside the namespace the test user is uid 0 (that is how the service user is
  mapped), but with no capability, so file permission denials behave as for an ordinary owner. Tests that check
  `os.geteuid() == 0` see root; report such a test and fix the test, not the sandbox.
- **No network, no strays.** With `network_isolation: "required"` (the default) a test gets a private network namespace
  with loopback only, and a private process namespace, so ending a run ends everything it started. Output that leaves the
  host is limited to the report.
- **Proved on the host, every start.** The service runs `helpers/sandbox_probe.py` inside the real sandbox before it
  does anything else, with a freshly written canary file in the state folder. It checks that the canary, the state folder,
  the token, the credential and the configuration are invisible and unwritable, that no capability is left, that nothing can
  be mounted or unmounted, that only loopback exists, and that a child user namespace is refused or shows nothing hidden.
  Any difference stops the service with the reason, and `check` prints the same result. A host whose kernel behaves
  differently from this description therefore cannot run tests by accident.
- **Secrets.** The host holds two: a read-only Git credential and the CI reporter token. The token can do one thing, post
  run reports for one project. There are no production credentials, databases or push rights on this host.
- **Scrubbing.** Everything that leaves the host is scrubbed first (work folder, home, user, host name, e-mail addresses,
  private addresses, absolute and UNC paths, `user:password@` in any URL, the patterns of `public_audit.py`, and the token and
  credential values themselves in their plain, percent-encoded, hex and base64 forms), capped at 2 KiB per excerpt and
  20 KiB per report, and scrubbed again by the server.
- **`network_isolation: "off"`** runs tests with none of the above: they can read the token, the credential and the state
  folder. It exists for a throwaway development host that holds no real secrets, needs `"allow_unsandboxed": true` as well,
  and the service prints a warning at every start. Do not use it on a shared build host.

## 4. Set up a build host (Ubuntu 24.04 or similar)

Use a machine that is not production, with outbound HTTPS to Lyra and the Git remote, Python 3.12, Node 18 or later, `git`
and `unshare` (util-linux).

1. A dedicated user and folders:

   ```sh
   sudo useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin fastci
   sudo install -d -o root -g fastci -m 0750 /etc/fast-ci /opt/fast-ci
   ```

2. The pinned install: a checkout of the repository at a release tag (read-only for the service):

   ```sh
   sudo git clone --branch <release-tag> https://lyra.example.org/git/lyra.git /opt/fast-ci/install
   ```

   Clone it in full (no `--depth`): the runner starts its own Git cache from this clone's history, so the first fetch from
   the remote only brings what is new instead of the whole repository, which can take many minutes. A shallow clone, or a
   folder that is not a checkout, is skipped with a line in the log (`cache not pre-seeded: ...`), and the service still
   starts; `"seed_cache_from_install": false` turns this off. It must include Task #262 Batch A (`server/lyra_server/ci.py`). To upgrade the runner, check out a newer tag there and
   restart the service. Nothing else changes the pinned code.

3. The two secrets, readable by the service and hidden from tests (the sandbox hides `/etc/fast-ci`, so keep every secret
   file and the configuration in that one folder):
   - The reporter token: as Owner in the board, or as an admitted Consul through the API, create one for the project
     (`POST /api/v1/admin/ci/reporters` with `{"name": "ci-builder", "project_id": N}`); the token is shown once. Save it as
     `/etc/fast-ci/reporter.token`.
   - A read-only Git credential in `git credential store` format (`https://<user>:<token>@<host>`) saved as
     `/etc/fast-ci/git-credentials`.

   ```sh
   sudo chown root:fastci /etc/fast-ci/reporter.token /etc/fast-ci/git-credentials
   sudo chmod 0640 /etc/fast-ci/reporter.token /etc/fast-ci/git-credentials
   ```

4. `/etc/fast-ci/config.json` from `config.example.json` (keep the owner `root:fastci`, mode `0640`, so the service cannot
   change its own configuration). Keep `state_dir` and `work_dir` as two separate folders (the unit creates both), keep
   `/etc/fast-ci` in `hidden_paths`, and use a system Python in `python` (a virtual environment under a hidden folder would
   be hidden from the tests too). Mode `0640` does not keep a test away from the token, because the test runs as the same
   user; the sandbox does, and step 6 proves it.

5. User namespaces for the sandbox. Ubuntu 24.04 restricts them by default. Either allow them host-wide:

   ```sh
   echo 'kernel.apparmor_restrict_unprivileged_userns = 0' | sudo tee /etc/sysctl.d/60-fast-ci.conf
   sudo sysctl --system
   ```

   or allow only `unshare` with an AppArmor profile (`/etc/apparmor.d/fast-ci-unshare`, then `sudo apparmor_parser -r` it):

   ```
   abi <abi/4.0>,
   include <tunables/global>
   profile fast-ci-unshare /usr/bin/unshare flags=(unconfined) {
     userns,
   }
   ```

   Check it works as the service user: `sudo -u fastci unshare --user --map-root-user --net --pid --fork --mount-proc true`.
   The sandbox also needs to mount inside its namespace (to hide the state folder); both settings above allow that.
   If this host cannot use namespaces and sits behind an egress firewall, `"network_isolation": "off"` runs the tests without
   the private network; that is weaker and should stay a development choice.

6. The service:

   ```sh
   sudo cp /opt/fast-ci/install/tools/fast_ci/fast-ci.service /etc/systemd/system/
   sudo -u fastci env PYTHONPATH=/opt/fast-ci/install/tools python3 -m fast_ci /etc/fast-ci/config.json check
   sudo systemctl enable --now fast-ci
   journalctl -u fast-ci -f
   ```

   `check` verifies the configuration, the token file, the pinned install and the sandbox, and exits. It must print a line like
   `sandbox verified: 4 paths hidden, no capabilities left, child user namespaces refused`. When it prints
   `the sandbox is required but is not safe to use here: ...`, the reason is the host's, not a bug to work around: fix the
   namespace setting of step 5 or leave the host out of service. The service runs the same probe at every start.

## 5. Operating it

- `journalctl -u fast-ci` shows one line per finished run. `python3 -m fast_ci CONFIG once` polls once and runs what is
  queued, then exits (useful when debugging).
- A push to `tasks/<id>-...` or `train/<id>...` shows on that task if the task is in the reporter's project; `main` and other
  names are recorded without a task.
- Revoke a lost token in the board (`POST /api/v1/admin/ci/reporters/{id}/revoke`) and issue a new one.
- The default run limit is 900 s, enough for a branch that needs both large suites. Quick checks and test discovery get
  120 s per step. The server suite gets 420 s and the Legatus suite gets 300 s for their parallel shards after discovery,
  capped by the time left in the run. A timeout is reported as `error`. A limit written in `config.json` wins over the default. For branches that touch several suites, raise `shards` (and CPUs) before raising the limits.
- If Lyra is unreachable the final report is kept and retried for up to 24 hours.
- A git command that runs too long (`fetch_timeout_sec`, default 600 s for a fetch; `ls_remote_timeout_sec`, default 120 s)
  ends together with the helpers it started and shows in the log as `... timed out after Ns`. The poll tries again at the next
  interval and a run that could not fetch is retried up to three times; neither stops the service. An unexpected error in a
  poll or in the worker is logged (`poll failed: ...`, `worker error, carrying on: ...`) and the service keeps going.
- The unit must not set `ProtectKernelTunables=`, `ProtectProc=`, `ProcSubset=`, `RestrictNamespaces=` or `PrivateNetwork=`.
  `ProtectKernelTunables=yes` overmounts paths under `/proc`, and the kernel then refuses the fresh `/proc` that the sandbox
  mounts inside its user namespace (`unshare --mount-proc` fails with `Operation not permitted`); it was found on Ubuntu 24.04.
  The sandbox does not need it: its `/proc` is its own and a test holds no capability to change a kernel setting. A test in
  the suite fails if the unit sets any of them.
- Uninstall: stop and disable the service, remove `/opt/fast-ci`, `/etc/fast-ci`, `/var/lib/fast-ci`, `/var/lib/fast-ci-work` and the user, and
  revoke the reporter token and the Git credential.

## 6. Tests

```sh
python3 -B -m unittest discover -s tools/fast_ci -p "test_*.py" -t tools
```

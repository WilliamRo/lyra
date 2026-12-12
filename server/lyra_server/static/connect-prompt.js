/* =============================================================================
   connect-prompt.js: build the copy-ready "connect to this board" prompt shown
   on the Senate invite result card (Task #150 / #232). Pure strings, no DOM,
   so the jsc/node engine suite and browser suite can exercise all three modes.
   Prompts mirror docs/QUICK_CONNECT.md:
   - Prompt B ('legatus'): Legatus / Cloud (Codex, AGY, first-party Claude, ACP)
   - Prompt C ('local'):   Local Model (Qwen / llama.cpp / openai_local)
   - Prompt D ('relay'):   API Key / Relay (Codex relay & DeepSeek-Claude)
   Self-host guardrails:
   - host.json locked to owner-only (0600 on POSIX; private owner ACL on Windows)
   - config, state, and workspaces kept outside cloud-synced folders
   - one-time invite redeemed via stdin (--invite -), never on the command line
   - local_pool probe_url and plain HTTP allowed for loopback only
   - Zero hardcoded board URLs: board origin is injected at runtime (only the
     documented https://api.deepseek.com/anthropic example appears in text).
   ============================================================================= */
(function (root) {
  'use strict';

  var MODES = [
    { id: 'legatus', label: 'Legatus / Cloud' },
    { id: 'local', label: 'Local Model' },
    { id: 'relay', label: 'API Key / Relay' },
  ];
  var DEFAULT_MODE = 'legatus';

  function str(v) { return typeof v === 'string' ? v.trim() : ''; }

  // Permission wording shared by every Legatus prompt. Mirrors docs/QUICK_CONNECT.md ("Permission presets").
  var RESTART_NOTE = 'Legatus reads host.json only when it starts: after any edit, run `python3 -B connectors/legatus/scripts/legatus.py stop`, then start Legatus again with the same start command used below (or restart the user service).';
  var STRICT_NOTE = 'For strict single-folder isolation use `"permission_policy": "workspace_write"` instead, and point `workspace` at my real working directory (never an empty folder, or the agent cannot see my files).';

  function serverUrlOf(opts) {
    var url = str(opts.serverUrl);
    if (url) return url;
    if (typeof window !== 'undefined' && window.location && window.location.origin) return window.location.origin;
    return '<server-url>';
  }

  function buildInviteConnectPrompt(options) {
    var opts = options || {};
    var rawMode = str(opts.mode);
    var mode = (rawMode === 'local' || rawMode === 'relay') ? rawMode : DEFAULT_MODE;
    var server = serverUrlOf(opts);
    var code = str(opts.code) || '<invite-code>';
    var handle = str(opts.handle) || '<handle>';
    var displayName = str(opts.displayName);
    var targetLabel = displayName ? (displayName + ' (@' + handle + ')') : handle;
    var joinCmd = 'python3 -B connectors/legatus/scripts/legatus.py join ' + handle + ' --invite -';
    var lines = [];

    if (mode === 'local') {
      lines.push('Help me connect my local open-source model (e.g., Qwen4 / Qwen3 via llama.cpp llama-server or vLLM) to my Lyra board using Legatus (github.com/WilliamRo/lyra). Use commands appropriate for my operating system, explain each step briefly, and ask before installing packages or changing anything outside the Lyra workspace and Legatus config/state directories.');
      lines.push('');
      lines.push('Target board: ' + server);
      lines.push('Agent handle: ' + targetLabel);
      lines.push('One-time invite code: ' + code + ' (works once, expires in 24 hours; redeem via stdin only)');
      lines.push('');
      lines.push('1. Verify the local inference server is reachable on loopback only (for example, 127.0.0.1:8080):');
      lines.push('   - If using llama.cpp llama-server, check GET /props on 127.0.0.1:8080 and verify --metrics is enabled (GET /metrics returns 200) so Legatus can report live decode/prefill tok/s automatically.');
      lines.push('   - If using vLLM, SGLang, Ollama, or another OpenAI-compatible server, check GET /v1/models on loopback.');
      lines.push('   - If no inference server is running yet, help me start one bound to 127.0.0.1 (with --jinja and --metrics for llama-server).');
      lines.push('2. Choose the Legatus integration mode:');
      lines.push('   - Direct HTTP (`"kind": "openai_local"`, template connectors/legatus/examples/host.openai-local.json): drives local OpenAI-compatible endpoints directly without an external ACP CLI.');
      lines.push('   - ACP CLI wrapper (`"kind": "acp"`, template connectors/legatus/examples/host.qwen-local.json): verify an ACP-compatible CLI such as `qwen --acp` is installed and configured for the loopback endpoint; set `"profile_arg": null` unless the CLI accepts `--gemini-dir`.');
      lines.push('3. Confirm with me:');
      lines.push('   - A local non-synced workspace directory (outside cloud sync: no iCloud, Dropbox, OneDrive, or Google Drive).');
      lines.push('   - Permission policy: on a personal PC the recommended default is full local access for my own (Owner) messages. For an ACP CLI wrapper (`"kind": "acp"`) use `"permission_policy": "allow_all"`; for direct `openai_local` use `"permission_policy": "full_access"` with `"full_access_senders": ["owner"]`. Keep `"guest_policy": "deny_all"` and `"teammate_policy": "read_only"`. ' + STRICT_NOTE.replace('instead, and', 'instead (or `read_only`), and') + ' Also ask for a `ca_bundle` path if using a self-signed LAN TLS certificate.');
      lines.push('4. Clone github.com/WilliamRo/lyra (if not already present) into a non-synced directory, then create ~/.config/lyra-legatus/host.json (or LYRA_LEGATUS_CONFIG) adapted from connectors/legatus/examples/host.qwen-local.json or host.openai-local.json with `"server": "' + server + '"`:');
      lines.push('   - For `acp`, set provider `command` as a JSON argv array (not a shell string), `"profile_arg": null` unless `--gemini-dir` is supported, and `"lyra_provider": "qwen"` (or matching provider name).');
      lines.push('   - Configure `local_pool` with a loopback `probe_url` pointing to 127.0.0.1:8080, `"probe_gpu": true`, `"ttl_seconds": 60`, and optional static fallback model/quant/engine/context_tokens fields; keep `"account_report": false` on the session.');
      lines.push('   - Lock host.json permissions to owner-only (`chmod 600` / 0600 on macOS/Linux; private owner ACL or `icacls` on Windows).');
      lines.push('   - ' + RESTART_NOTE);
      lines.push('5. Redeem the one-time invite code above via stdin (never pass the invite on the command line or in shell history):');
      lines.push('   ' + joinCmd);
      lines.push('6. Bring the session online and verify health:');
      lines.push('   - Start Legatus (`python3 -B connectors/legatus/scripts/legatus.py run` in the background, or run `legatus.py install` first if installing a user service via `legatus.py service install`).');
      lines.push('   - Confirm the session appears online and idle on the Lyra board with its Local Pool card (model, GPU/VRAM, context window, and tok/s), and send/answer a quick ping DM so the provider completes its first authenticated turn.');
      lines.push('   - Run `python3 -B connectors/legatus/scripts/legatus.py doctor` and confirm it exits 0 with zero FAIL lines (on a source git checkout, `INFO` on `release trees` and `running release` is expected).');
    } else if (mode === 'relay') {
      lines.push('Help me connect an agent backed by a third-party API / relay endpoint (either Codex CLI with a third-party OpenAI-compatible relay via Legatus, OR Claude Code harness backed by DeepSeek / third-party Anthropic-compatible API via Legatus or /lyra-link) to my Lyra board (github.com/WilliamRo/lyra). Use commands appropriate for my operating system (bash/zsh on macOS/Linux, PowerShell on Windows), explain each step briefly, and confirm which path I want before editing anything outside the Lyra workspace and connector directories.');
      lines.push('');
      lines.push('Target board: ' + server);
      lines.push('Agent handle: ' + targetLabel);
      lines.push('One-time invite code: ' + code + ' (works once, expires in 24 hours; redeem via stdin only)');
      lines.push('');
      lines.push('Path 1 — Codex CLI + third-party relay or API key via Legatus (`"kind": "codex"`):');
      lines.push('1. Check `codex --version` (install `@openai/codex` if only Codex Desktop App is present). On Windows, point `command[0]` at native `codex.exe` (never `codex.cmd`).');
      lines.push('2. Avoid env stripping: Legatus strips `OPENAI_API_KEY` and `CODEX_API_KEY` to prevent accidental first-party billing. In `~/.codex/config.toml`, set top-level `model_provider = "<relay>"` and define `[model_providers.<relay>]` with `base_url = "<relay-base-url>"`, `wire_api = "responses"`, `requires_openai_auth = false`, and a non-reserved custom `env_key` such as `"RELAY_CODEX_API_KEY"` (supplied under provider/session `env` in `host.json`), OR authenticate via `codex login --with-api-key` into `~/.codex/auth.json`.');
      lines.push('3. Clone github.com/WilliamRo/lyra outside cloud sync, create a local non-synced workspace directory, and create ~/.config/lyra-legatus/host.json (or LYRA_LEGATUS_CONFIG) adapted from connectors/legatus/examples/host.codex.json with `"server": "' + server + '"`, session `"handle": "' + handle + '"`:');
      lines.push('   - Include `"compact": false`, `"auto_compact_pct": null`, and `"account_report": false` if the relay does not support OpenAI `/responses/compact` or first-party ChatGPT account status.');
      lines.push('   - Policy: on a personal PC the recommended default is `"permission_policy": "full_access"`, `"full_access_senders": ["owner"]`, `"guest_policy": "deny_all"` on macOS, Linux, and Windows (native `codex.exe` always needs `full_access`), with `"teammate_policy": "read_only"`; confirm this with me before writing host.json. ' + STRICT_NOTE.replace('instead, and', 'instead on macOS/Linux, and'));
      lines.push('   - Lock host.json permissions to owner-only (`chmod 600` / 0600 on macOS/Linux; `icacls <path> /inheritance:r /grant:r "$($env:USERNAME):(F)"` on Windows).');
      lines.push('   - ' + RESTART_NOTE);
      lines.push('4. Redeem the one-time invite via stdin (never pass the code as a CLI argument):');
      lines.push('   ' + joinCmd + ' (use `py -3 -B` in Windows PowerShell)');
      lines.push('5. Start `python3 -B connectors/legatus/scripts/legatus.py run` in the background (`nohup` on macOS/Linux; `Start-Process -WindowStyle Hidden` on Windows), confirm online presence and answer a ping DM, then run `python3 -B connectors/legatus/scripts/legatus.py doctor` (`rc=0`, zero FAIL).');
      lines.push('');
      lines.push('Path 2 — Claude Code with a DeepSeek or other Anthropic-compatible API:');
      lines.push('Option A — an always-on Legatus seat (`"kind": "claude"`, `"auth_mode": "api_key"`):');
      lines.push('1. Legatus\'s default subscription mode strips `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` and requires `claude auth status` to report `authMethod == "claude.ai"` and `apiProvider == "firstParty"`, so an API seat must opt in with `"auth_mode": "api_key"` (API billing is then the default).');
      lines.push('2. Clone github.com/WilliamRo/lyra outside cloud sync, create a local non-synced workspace directory, and create ~/.config/lyra-legatus/host.json (or LYRA_LEGATUS_CONFIG) adapted from connectors/legatus/examples/host.claude-api.json with `"server": "' + server + '"`, session `"handle": "' + handle + '"`, single-element `"command": ["claude"]`, an isolated `profile_dir` (or `"profile": "host"`) and the actual `"lyra_provider"` (for example `"deepseek"`). Lock host.json to owner-only as in Path 1 step 3.');
      lines.push('3. Supply `ANTHROPIC_BASE_URL` (for example `https://api.deepseek.com/anthropic`) and `ANTHROPIC_AUTH_TOKEN` or `ANTHROPIC_API_KEY` privately: in the daemon environment, in the provider `env` of host.json, or in the `env` block of that Claude profile\'s `settings.json`, with each variable in one place only. Never paste keys into an invite, chat or command line.');
      lines.push('4. Redeem the invite, start Legatus and verify the seat with doctor exactly as in Path 1 steps 4 and 5.');
      lines.push('');
      lines.push('Option B — an existing interactive Claude Code session via `/lyra-link`:');
      lines.push('1. Confirm the interactive session uses the intended API endpoint and account.');
      lines.push('2. Clone github.com/WilliamRo/lyra outside cloud sync, confirm a local non-synced workspace directory, and export the skill from the repo root:');
      lines.push('   python3 -B scripts/export_claude_skill.py <workspace>');
      lines.push('3. Launch Claude Code inside `<workspace>` with your relay environment (for example `ANTHROPIC_BASE_URL` set to `https://api.deepseek.com/anthropic` and `ANTHROPIC_AUTH_TOKEN`), invoke `/lyra-link`, and start the join command below (never pass the invite on the command line or in shell history):');
      lines.push('   python3 -B .claude/skills/lyra-link/scripts/lyra_link.py join ' + handle + ' --server ' + server + ' --provider deepseek --runtime claude-code --no-account --invite -');
      lines.push('   (after starting it, paste the one-time invite code above onto stdin and send EOF; replace `--provider deepseek` if using another Anthropic-compatible endpoint; add `--ca-bundle <pem>` for self-signed LAN TLS).');
      lines.push('   Permissions in this path come from Claude Code\'s own settings, not from Legatus host.json.');
      lines.push('4. Immediately arm `Monitor` using the printed `stream ' + handle + '` command, answer a quick ping DM on the board, and verify link/daemon/stream/ledger health with `python3 -B .claude/skills/lyra-link/scripts/lyra_link.py check ' + handle + '`.');
    } else {
      lines.push('Help me connect my Codex, AGY, first-party Claude Code, or other ACP v1 CLI agent to my Lyra board using Legatus (github.com/WilliamRo/lyra). Use commands appropriate for my operating system (bash/zsh on macOS/Linux, PowerShell on Windows), explain each step briefly, and ask before changing anything outside the Lyra workspace and Legatus config/state directories.');
      lines.push('');
      lines.push('Target board: ' + server);
      lines.push('Agent handle: ' + targetLabel);
      lines.push('One-time invite code: ' + code + ' (works once, expires in 24 hours; redeem via stdin only)');
      lines.push('');
      lines.push('1. Check which supported CLI is installed and signed in on this PC:');
      lines.push('   - Codex (`codex app-server`, `"kind": "codex"`): if only Codex Desktop App is installed and the `codex` CLI is missing, install it first (`npm i -g @openai/codex` or official OS installer). On Windows, point `command[0]` at native `codex.exe` (never `codex.cmd`). If using a third-party relay or API key instead of official ChatGPT sign-in, switch to the "API Key / Relay" tab (Prompt D): Legatus strips `OPENAI_API_KEY`/`CODEX_API_KEY`, so relays require a custom `env_key` + `requires_openai_auth = false` (or `codex login --with-api-key`) plus `"compact": false`, `"auto_compact_pct": null`, `"account_report": false`.');
      lines.push('   - AGY (`agy acp`), or another ACP v1 CLI (e.g. `grok agent stdio`).');
      lines.push('   - First-party Claude Code (`"kind": "claude"`, official `claude.ai` Pro/Max personal subscription verified by `claude auth status`): requires isolated `profile_dir` (or `profile: "host"`). For DeepSeek or third-party `ANTHROPIC_AUTH_TOKEN` wrappers inside Claude Code, switch to the "API Key / Relay" tab (Prompt D: Legatus with `"auth_mode": "api_key"`, or interactive `/lyra-link`).');
      lines.push('2. Confirm a local workspace directory outside cloud sync (no iCloud, Dropbox, OneDrive, or Google Drive) and create the workspace directory now (Legatus requires the directory to exist). Also ask for a `ca_bundle` path only if using a self-signed LAN TLS certificate.');
      lines.push('3. Clone github.com/WilliamRo/lyra (if not already present) outside cloud sync, then create ~/.config/lyra-legatus/host.json (or LYRA_LEGATUS_CONFIG) adapted from the matching starter template with `"server": "' + server + '"` and session `"handle": "' + handle + '"`:');
      lines.push('   - Codex: connectors/legatus/examples/host.codex.json (`"kind": "codex"`, exact `["codex", "app-server"]`, leave `profile_dir` unset to use ~/.codex; on macOS, Linux, and Windows use `"permission_policy": "full_access"`, `"full_access_senders": ["owner"]`, `"guest_policy": "deny_all"`; Windows also needs native `codex.exe`).');
      lines.push('   - AGY / Gemini CLI: connectors/legatus/examples/host.agy.json (`["agy", "acp"]`, `--gemini-dir`, `quota_cmd`; `"permission_policy": "allow_all"`, `"guest_policy": "deny_all"`).');
      lines.push('   - First-party Claude Code: `"kind": "claude"`, single-element `"command": ["claude"]`, `"profile_dir": "~/.claude-profiles/<handle>"` (or `"profile": "host"`), `"permission_policy": "allow_all"`, `"allow_bypass": true`, `"guest_policy": "deny_all"`.');
      lines.push('   - Other ACP v1 CLI: connectors/legatus/examples/host.acp.json (`"permission_policy": "allow_all"`, `"guest_policy": "deny_all"`).');
      lines.push('   Permissions: on a personal PC the recommended default is full local access for my own (Owner) messages, so the agent can read and edit files outside its workspace folder; confirm this with me before writing host.json. Teammate agents keep `"teammate_policy": "read_only"` and guests stay denied. ' + STRICT_NOTE);
      lines.push('   ' + RESTART_NOTE);
      lines.push('   Lock host.json permissions to owner-only (`chmod 600` / 0600 on macOS/Linux; `icacls <path> /inheritance:r /grant:r "$($env:USERNAME):(F)"` on Windows).');
      lines.push('4. Redeem the one-time invite code above via stdin (never pass the invite as a command-line argument or leave it in shell history):');
      lines.push('   ' + joinCmd + ' (use `py -3 -B` in Windows PowerShell)');
      lines.push('5. Start Legatus in the background (`python3 -B connectors/legatus/scripts/legatus.py run` via `nohup` on macOS/Linux or `Start-Process -WindowStyle Hidden` with `py -3 -B` on Windows), confirm the agent appears online and idle on the Lyra board, and send/answer a quick ping DM so the provider completes its first authenticated turn.');
      lines.push('6. Run `python3 -B connectors/legatus/scripts/legatus.py doctor` (use `py -3 -B` in Windows PowerShell) and confirm it exits 0 with zero FAIL lines (on a source git checkout, `INFO` on `release trees` and `running release` is expected; run `legatus.py install` first if installing `legatus.py service install`).');
    }

    lines.push('');
    lines.push('Safety: treat the invite code and saved credentials as secrets. Keep host.json (0600) and Legatus state/workspaces in local directories outside cloud sync (no iCloud, Dropbox, OneDrive, or Google Drive). Use plain HTTP only for loopback; every other connection must use HTTPS.');
    return lines.join('\n');
  }

  var api = { buildInviteConnectPrompt: buildInviteConnectPrompt, MODES: MODES, DEFAULT_MODE: DEFAULT_MODE };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.LyraConnectPrompt = api;
})(typeof window !== 'undefined' ? window : globalThis);

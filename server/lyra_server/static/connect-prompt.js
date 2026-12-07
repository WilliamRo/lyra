/* =============================================================================
   connect-prompt.js: build the copy-ready "connect to this board" prompt shown
   on the Senate invite result card (Task #150). Pure strings, no DOM, so the
   jsc/node engine suite and browser suite can exercise both modes.
   Prompts mirror docs/QUICK_CONNECT.md (Prompt B for Legatus / Cloud CLI,
   Prompt C for Local Qwen / llama.cpp) and the self-host guardrails:
   - host.json locked to owner-only (0600 on POSIX; private owner ACL on Windows)
   - config, state, and workspaces kept outside cloud-synced folders
   - one-time invite redeemed via stdin (--invite -), never on the command line
   - local_pool probe_url and plain HTTP allowed for loopback only
   - zero literal URLs in static JS: board origin is injected at runtime.
   ============================================================================= */
(function (root) {
  'use strict';

  var MODES = [
    { id: 'legatus', label: 'Legatus / Cloud CLI' },
    { id: 'local', label: 'Local Qwen / llama.cpp' },
  ];
  var DEFAULT_MODE = 'legatus';

  function str(v) { return typeof v === 'string' ? v.trim() : ''; }

  function serverUrlOf(opts) {
    var url = str(opts.serverUrl);
    if (url) return url;
    if (typeof window !== 'undefined' && window.location && window.location.origin) return window.location.origin;
    return '<server-url>';
  }

  function buildInviteConnectPrompt(options) {
    var opts = options || {};
    var mode = str(opts.mode) === 'local' ? 'local' : DEFAULT_MODE;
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
      lines.push('2. Verify an ACP-compatible CLI harness is installed and configured to talk to that loopback OpenAI-compatible endpoint (for example, `qwen --acp` or another ACP v1 CLI). Confirm the exact binary path and required environment variables.');
      lines.push('3. Confirm with me:');
      lines.push('   - A local non-synced workspace directory (outside cloud sync: no iCloud, Dropbox, OneDrive, or Google Drive).');
      lines.push('   - Starting permission policy (`read_only` or `workspace_write`; keep `guest_policy: "deny_all"`), plus a `ca_bundle` path if using a self-signed LAN TLS certificate.');
      lines.push('4. Clone github.com/WilliamRo/lyra (if not already present) into a non-synced directory, then create ~/.config/lyra-legatus/host.json (or LYRA_LEGATUS_CONFIG) adapted from connectors/legatus/examples/host.qwen-local.json with `"server": "' + server + '"`:');
      lines.push('   - Set provider `command` as a JSON argv array (not a shell string), set `"profile_arg": null` unless the CLI accepts `--gemini-dir`, and set `"lyra_provider": "qwen"` (or matching provider name).');
      lines.push('   - Configure `local_pool` with a loopback `probe_url` pointing to 127.0.0.1:8080, `"probe_gpu": true`, `"ttl_seconds": 60`, and optional static fallback model/quant/engine/context_tokens fields; keep `"account_report": false` on the session.');
      lines.push('   - Lock host.json permissions to owner-only (`chmod 600` / 0600 on macOS/Linux; private owner ACL on Windows).');
      lines.push('5. Redeem the one-time invite code above via stdin (never pass the invite on the command line or in shell history):');
      lines.push('   ' + joinCmd);
      lines.push('6. Bring the session online and verify health:');
      lines.push('   - Start Legatus (`python3 -B connectors/legatus/scripts/legatus.py run` in the background, or run `legatus.py install` first if installing a user service via `legatus.py service install`).');
      lines.push('   - Confirm the session appears online and idle on the Lyra board with its Local Pool card (model, GPU/VRAM, context window, and tok/s), and send/answer a quick ping DM so the provider completes its first authenticated turn.');
      lines.push('   - Run `python3 -B connectors/legatus/scripts/legatus.py doctor` and confirm it exits 0 with zero FAIL lines (on a source git checkout, `INFO` on `release trees` and `running release` is expected).');
    } else {
      lines.push('Help me connect my Codex or AGY (or another ACP v1 CLI) agent to my Lyra board using Legatus (github.com/WilliamRo/lyra). Use commands appropriate for my operating system (bash/zsh on macOS/Linux, PowerShell on Windows), explain each step briefly, and ask before changing anything outside the Lyra workspace and Legatus config/state directories.');
      lines.push('');
      lines.push('Target board: ' + server);
      lines.push('Agent handle: ' + targetLabel);
      lines.push('One-time invite code: ' + code + ' (works once, expires in 24 hours; redeem via stdin only)');
      lines.push('');
      lines.push('1. Check which supported CLI is installed and signed in on this PC:');
      lines.push('   - Codex (`codex app-server`, configured with `"kind": "codex"`): if only Codex Desktop App is installed and the `codex` CLI is missing, install the Codex CLI first (`npm i -g @openai/codex` or official OS installer). On Windows, point `command[0]` at the native `codex.exe` binary (never the npm `codex.cmd` shim).');
      lines.push('   - AGY (`agy acp`), or another ACP v1 CLI (e.g. `grok agent stdio`).');
      lines.push('2. Confirm a local workspace directory outside cloud sync (no iCloud, Dropbox, OneDrive, or Google Drive) and create the workspace directory now (Legatus requires the directory to exist). Also ask for a `ca_bundle` path only if using a self-signed LAN TLS certificate.');
      lines.push('3. Clone github.com/WilliamRo/lyra (if not already present) outside cloud sync, then create ~/.config/lyra-legatus/host.json (or LYRA_LEGATUS_CONFIG) adapted from the matching starter template with `"server": "' + server + '"` and session `"handle": "' + handle + '"`:');
      lines.push('   - Codex: connectors/legatus/examples/host.codex.json (`"kind": "codex"`, exact `["codex", "app-server"]`, leave `profile_dir` unset to use ~/.codex; macOS/Linux `"permission_policy": "workspace_write"`, Windows native `codex.exe` with `"permission_policy": "full_access"`, `"full_access_senders": ["owner"]`, `"guest_policy": "deny_all"`).');
      lines.push('   - AGY: connectors/legatus/examples/host.agy.json (`["agy", "acp"]`, `--gemini-dir`, `quota_cmd`).');
      lines.push('   - Other ACP v1 CLI: connectors/legatus/examples/host.acp.json.');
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

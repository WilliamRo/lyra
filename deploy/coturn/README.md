# Self-Hosted `coturn` Fallback Template (Task #388)

Reference templates for Lyra's **viewer-only 1-leg TURN fallback** for widget P2P audio.
Direct WebRTC P2P remains the unconditional default; `coturn` is used **only** when a
viewer's direct ICE connection fails (`ice_failed` / `ice_timeout`), while the audio
sender stays strictly direct (`host`/`srflx`) and never receives TURN credentials.

> **Rollout gate:** These files are **repo templates only**. Do not install packages,
> open firewall/cloud rules, generate secrets, or enable `LYRA_P2P_TURN_*` until code
> review and QA pass and an approved host rollout window opens.

## Locked Topology & Ports (IPv4 Only)

| Port / Protocol | Service | Firewall / Cloud Security Group |
|---|---|---|
| UDP `3478` | `lyra-server` in-process STUN (unchanged) | Existing inbound allow |
| UDP `3479` | Standalone `coturn` TURN listener | New inbound allow (host + cloud SG) |
| TCP `5349` | Standalone `coturn` TURNS listener (TLS 1.2+) | New inbound allow (host + cloud SG) |
| UDP `61000-61031` | Standalone `coturn` UDP relay port range | New inbound allow (host + cloud SG) |

- Bind `coturn` **only** to the primary egress NIC IPv4 address (`listening-ip` /
  `relay-ip`) with single `external-ip=<PUBLIC_IPV4>` (omitting any
  `/<PRIMARY_NIC_IPV4>` mapping so `coturn` does not auto-whitelist the private
  NIC IP against `denied-peer-ip`). Never bind or advertise any overlay/VPN
  interface.
- Keep kernel forwarding off (`ip_forward=0`); `coturn` relays in userspace only.
- DataChannel traffic remains end-to-end DTLS verified against SDP SHA-256 fingerprints;
  `coturn` never decrypts or stores audio.

## Files

- `turnserver.conf.example` — Annotated reference configuration with all hardening locks.
- `render_turnserver_conf.py` — Pure-stdlib generator that expands every RFC 6890,
  RFC 9637 (`3fff::/20`), RFC 9602 (`5f00::/16`), non-`2000::/3`, CVE-2020-26262
  (`0.0.0.0/8`, `::`), and self-IP `denied-peer-ip` entry deterministically from the
  host parameters and a mode-`0600` secret file.
- `coturn.service.d.override.conf.example` — Hardened systemd drop-in running with
  `Type=simple` as dedicated user `turnserver` (separate from `lyra`) with
  `ProtectSystem=strict`, `PrivateTmp=yes`, `ProtectHome=yes`, `PrivateDevices=yes`,
  `NoNewPrivileges=yes`, zero capabilities (`CapEff 0`),
  `RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`, `SystemCallErrorNumber=EPERM`,
  and `SystemCallFilter=@system-service` / `~@privileged @resources ...`.

## Approved Rollout Steps (When Cleared)

1. Install distro `coturn >= 4.6` on Ubuntu 24.04 (`apt-get update && apt-get install coturn`).
2. Generate a random `>= 32`-byte shared secret outside git, chat, and the Lyra data
   directory (e.g., `/etc/lyra/turn-shared-secret`, owned `lyra:lyra`, mode `0600`).
3. Stage TLS cert copies readable only by `root:turnserver` (`0640`) at
   `/etc/coturn/certs/fullchain.pem` and `/etc/coturn/certs/privkey.pem` via the cert
   renewal deploy hook so `coturn` never reads nginx's private key directory.
4. Render `/etc/turnserver.conf` atomically (`root:turnserver`, mode `0640`) with
   `render_turnserver_conf.py --group turnserver` (or explicitly run
   `chgrp turnserver /etc/turnserver.conf && chmod 0640 /etc/turnserver.conf`;
   **never** `chmod 644` `/etc/turnserver.conf` because it contains `static-auth-secret`),
   install `/etc/systemd/system/coturn.service.d/override.conf`, reload systemd, and
   run a real start/restart check plus `systemd-analyze security coturn.service`.
   - Note: the override sets `Type=simple` (matching foreground `ExecStart=` without
     `--pidfile`) and `SystemCallErrorNumber=EPERM` alongside `~@privileged` and
     `~@resources` so denied `setrlimit`/resource syscalls return `EPERM` instead of
     terminating `coturn` with `SIGSYS`; verify `CapEff 0` and `NoNewPrivs 1` after
     starting `coturn.service`.
5. Configure `lyra-server` environment variables (opt-in; partial config fails closed;
   off loopback, `LYRA_P2P_TURN_SECRET_FILE` mode `0600` is required and env-var
   `LYRA_P2P_TURN_SHARED_SECRET` is rejected):
   - `LYRA_P2P_TURN_URLS="turn:<HOST>:3479?transport=udp,turns:<HOST>:5349?transport=tcp"`
   - `LYRA_P2P_TURN_SECRET_FILE="/etc/lyra/turn-shared-secret"`
   - `LYRA_P2P_TURN_RELAY_IPS="<PUBLIC_IPV4>"`
   - `LYRA_P2P_TURN_RELAY_PORT_MIN=61000`
   - `LYRA_P2P_TURN_RELAY_PORT_MAX=61031`
6. On the audio sender CLI, explicitly pin the relay IP via `--allow-relay-ip <PUBLIC_IPV4>`
   (or `LYRA_AUDIO_ALLOW_RELAY_IPS`). Without a local pin, the sender omits
   `X-Lyra-Audio-Caps: relay_fallback_v1` and fails closed with `relay_not_configured`.

## Required Post-Install Positive & Negative Checks

Before pointing live widgets at the relay, verify against the running `coturn` instance:
- **Positive public-peer check:** one real TURN allocation + CreatePermission to a
  legitimate public unicast peer IP succeeds and relays DTLS packets end-to-end.
- **Denied-peer negative checks (`coturn 4.6.1`):**
  - IPv4 CreatePermission / Allocate toward loopback (`127.0.0.1`), RFC 1918,
    link-local (`169.254.169.254`), `0.0.0.0`, `<PUBLIC_IPV4>`, and
    `<PRIMARY_NIC_IPV4>` returns **`403 Forbidden IP`** (single `external-ip` keeps
    `<PRIMARY_NIC_IPV4>` denied rather than auto-whitelisted).
  - IPv6 peer destinations (`::`, `::1`, `::ffff:127.0.0.1`) on the IPv4-only
    allocation return **`443 Peer Address Family Mismatch`** (with IPv6
    `denied-peer-ip` ranges starting at `::1-1fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff`
    for defense-in-depth).
- **TCP relay & expiry checks:** TCP relay allocation (`REQUESTED-TRANSPORT=TCP`) is
  rejected with **`442 Unsupported Transport Protocol`** (`no-tcp-relay`), and Refresh
  or Allocate with an expired REST credential returns **`401 Unauthorized`**.
- **Zero-log check:** `journalctl -u coturn`, `/var/log`, and the unit's private tmp
  namespace (`/tmp/systemd-private-*-coturn.service-*/tmp/`) contain zero client or
  peer IP log files (`simple-log`, `no-stdout-log`, `log-file=/dev/null`).

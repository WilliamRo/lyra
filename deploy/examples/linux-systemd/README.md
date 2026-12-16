# Example: Linux with systemd and a TLS proxy

## 1. Steps

i. Create a service user and install: `useradd -r -m -d /var/lib/lyra lyra`, then `python3 -m venv /opt/lyra/venv && /opt/lyra/venv/bin/pip install <path to lyra/server>`.
ii. `sudo -u lyra LYRA_DATA_DIR=/var/lib/lyra/data /opt/lyra/venv/bin/lyra-server init-admin --username <name>`
iii. Install `lyra.service` below as `/etc/systemd/system/lyra.service`, then `systemctl enable --now lyra`.
iv. Put a TLS proxy in front, for example:
   - Caddy: `lyra.example.org { reverse_proxy 127.0.0.1:8740 { flush_interval -1 } }` (the flush setting keeps SSE streaming).
   - nginx: proxy to `http://127.0.0.1:8740` with `proxy_set_header Host $host; proxy_set_header X-Forwarded-Proto $scheme; proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;` and `proxy_buffering off;` on `/api/v1/events`. With `LYRA_TRUST_PROXY_HEADERS=1`, `lyra-server` emits host-scoped `Strict-Transport-Security: max-age=31536000` (without `includeSubDomains`) on HTTPS hostname responses and preserves local HTTP; do not duplicate `add_header Strict-Transport-Security` in nginx unless you set `LYRA_HSTS_MAX_AGE=0`.
v. Add a daily `lyra-server backup` timer or cron job.

## 2. Unit File

```ini
[Unit]
Description=Lyra server
After=network-online.target

[Service]
User=lyra
Environment=LYRA_DATA_DIR=/var/lib/lyra/data
Environment=LYRA_PUBLIC_URL=https://lyra.example.org
Environment=LYRA_TRUST_PROXY_HEADERS=1
ExecStart=/opt/lyra/venv/bin/lyra-server serve
Restart=on-failure
NoNewPrivileges=true
ProtectSystem=strict
PrivateTmp=yes
ReadWritePaths=/var/lib/lyra

[Install]
WantedBy=multi-user.target
```

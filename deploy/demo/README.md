# Isolated browser demo

This is a deliberately restricted demonstration, not a way to publish your real
Smart Drink Fridge installation. Never mount production data, `.env`, secrets,
Docker sockets, hardware or host directories into the demo web container.

- Six synthetic products; anonymous shared sample data.
- Stock changes and guided stocktakes can be tried. Administration, API tokens,
  uploads, backup/restore, product editing, external lookups and hardware control
  are denied by an endpoint allowlist before application handlers.
- CSRF protection for every permitted POST; small request bodies, proxy rate
  limiting, resource limits, non-root processes and read-only containers.
- The application has `network_mode: none`. The proxy connects through a Unix
  socket; the database lives only in a size-limited tmpfs.
- One Gunicorn worker; startup resets data and invalidates browser sessions.
  The supplied systemd timer restarts it hourly (an active demo is interrupted).
- The proxy binds only to `127.0.0.1:8186`; publish through the existing
  Cloudflare Tunnel using HTTPS. Do not expose the real Flask service.
- No analytics/reporting or application access logs. Cloudflare may process
  request metadata as the reverse proxy. The page warns against personal input.

Build from repository root:

```sh
docker build -f deploy/demo/Dockerfile -t smart-drink-fridge-demo:local .
cd deploy/demo
docker compose -p sdf-demo up -d
```

Install the service/timer after adjusting their WorkingDirectory to the deployed
Compose directory. Configure an existing Cloudflare Tunnel hostname to
`http://127.0.0.1:8186`, validate ingress, create its DNS route and verify HTTPS.
Verify permitted actions, blocked routes, network isolation and a real reset
before announcing the link. Existing tunnel routes must remain unchanged.

The proxy limit is intentionally global: tunnel traffic reaches it from the
local host. It does not trust visitor-supplied forwarding headers.

# Optional usage statistics

Reporting is **off by default**, including on upgrades. It is not enabled by
saving ordinary settings or by setting an environment variable. There is no
popup, feature restriction, third-party analytics SDK, or tracking pixel.

An administrator can open **Settings → Optional usage statistics**, read the
recipient/data description and explicitly opt in. With accounts disabled, the
existing administration/cancellation password is required. The form has its own
CSRF token. Switching off stops future sends and clears the local identifier.
Changing `USAGE_REPORT_URL` invalidates consent to the previous recipient.

The recipient is project maintainer Robin Mueller at
`https://usage.r-mueller.net/v1/report`. Only these fields are accepted:

- `schema`: protocol version 1
- `installation`: random 128-bit identifier created on opt-in
- `week`: Monday date of the last complete UTC week
- `version`: server release version at report time
- `active`: whether at least one non-cancelled booking occurred in that week

No drinks, quantities, names, barcodes, locations, individual booking timestamps,
URLs, credentials, or device identifiers are sent. Stock corrections and reversals
are excluded from the activity flag. Nothing before consent is reported: the
first report covers the first full UTC week after opting in.

These reports are **pseudonymous, not anonymous**: the installation identifier
allows returning installations to be counted. HTTPS necessarily exposes the
connection IP to the receiving infrastructure. The collector stores no IPs and
must be deployed without access logging at the application and reverse proxy.
Use DNS-only Cloudflare records, not its HTTP proxy, for this endpoint.

The private database retains at most 90 days of weekly data (daily cleanup uses
an 89-day cutoff). Disabling does not delete already submitted reports; they
expire within retention. There is no public statistics or identifier endpoint.

A background worker checks hourly and sends at most one successful report per
week. Failed attempts retry no sooner than 24 hours later. Requests time out,
never follow redirects, and do not use environment proxy credentials. Failure
never blocks a booking. The worker starts with `python app.py`, the supported
Compose entrypoint; other WSGI launchers must arrange a single reporting worker.

## Interpreting results

These counts measure **voluntarily reporting server installations**, not people,
app downloads, all installations, or all active users. A missing report can mean
opt-out, downtime, a network failure or non-use. Copies of an already opted-in
database share an identifier; disable/re-enable on independent clones. Re-opting
in creates a new identifier. Do not equate server activity with Android testing
eligibility or claim a representative sample.

## Collector deployment

`deploy/usage/collector.py` is an independent Flask service, not a public route on
the inventory server. Run via Gunicorn on loopback behind HTTPS, with the supplied
systemd service and daily cleanup timer. Dependencies: Flask and Gunicorn.
Database: `/var/lib/sdf-usage/reports.db`, owned by `sdf-usage`, mode restricted by
UMask 0077. Backups must not extend the retention of these reports.

The reverse proxy must disable access logging for this hostname, discard
forwarded client-IP headers before forwarding, limit bodies to 1 KiB (also checked
by Flask), and rate-limit submissions. IP-based rate limiting can use only a
short-lived in-memory table; do not persist it. The public endpoint accepts only
the last complete week and rejects unknown fields. Repeated installation/week
reports do not increase counts. Random IDs are not proof of a real installation:
counts can be forged and must not be used as audited business metrics.

For operator-only totals, on the VPS run the collector script with its database
environment. It prints only reporting and active installation counts per week.
There is no remote management or database browsing endpoint.

Before release, verify DNS, certificate renewal, no-IP logging, rate limits and
an end-to-end synthetic report. Do not enable reporting on existing deployments
on behalf of their administrators.

### HTTPS renewal on the project VPS

The project endpoint uses a DNS-only A record and HAProxy TLS termination. The
collector listens on `127.0.0.1:8098`. Its hostname has access logging disabled;
forwarded IP headers are removed. A volatile IP table expires after 30 seconds
and limits requests to five per ten seconds. Health probes share this limit.

The certificate has an isolated Certbot configuration at
`/etc/letsencrypt-sdf-usage`, work directory `/var/lib/letsencrypt-sdf-usage`, and
log directory `/var/log/letsencrypt-sdf-usage`. Only this hostname's HTTP ACME
challenge path routes to the standalone listener at `127.0.0.1:8099`; other HTTP
requests redirect to HTTPS. This avoids existing global renewal hooks affecting
other services. Do not copy private keys into the repository.

Install `deploy/usage/install-certificate.sh` as
`/usr/local/sbin/sdf-usage-install-certificate` (root-owned, mode 0700), then install
and enable the supplied `sdf-usage-certificate.timer`. The hook expects the initial
HAProxy certificate bundle to exist, replaces it with mode 0600, validates HAProxy
configuration, restores the old bundle on validation failure, and reloads HAProxy.
The timer checks twice daily in the server's timezone. Monitor failed service
runs as well as certificate expiry.

Renewal can be checked without replacing the live certificate:

```sh
sudo certbot renew --config-dir /etc/letsencrypt-sdf-usage \
  --work-dir /var/lib/letsencrypt-sdf-usage \
  --logs-dir /var/log/letsencrypt-sdf-usage \
  --no-directory-hooks --dry-run
```

A successful dry run validates ACME renewal; separately exercise the deploy hook
with the live certificate to check HAProxy installation and reload.

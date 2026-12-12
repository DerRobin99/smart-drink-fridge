# Security Policy

## Supported versions

Security fixes are provided for the latest published release and the current
`main` branch. Older releases may no longer receive security updates. Before
reporting a vulnerability, verify whether it is still present in the latest
version.

| Version | Supported |
|---|---|
| Latest release | Yes |
| `main` | Yes |
| Older releases | No |

## Reporting a vulnerability

Please do **not** disclose security vulnerabilities in a public issue,
discussion, or pull request.

Use GitHub's private vulnerability reporting form instead:

[Report a vulnerability privately](https://github.com/DerRobin99/smart-drink-fridge/security/advisories/new)

Include, where possible:

- the affected version or commit;
- a clear description of the impact;
- reproducible steps or a minimal proof of concept;
- relevant configuration details with all secrets removed; and
- any suggested mitigation or fix.

You should receive an initial acknowledgement within seven days. Status updates
will be provided through the private advisory while the report is investigated.
Please allow time for a fix and coordinated release before publishing details.

## Scope

Reports about authentication, authorization, secret handling, Docker update
permissions, database access, and unintended remote access are welcome. The
project is designed for a trusted private network; exposing its Flask service
directly to the public internet is outside the supported deployment model.


## Browser request protection

Browser writes require a session-bound CSRF token, including first-run setup,
login, administration and installations with user accounts disabled. Local
POST forms receive a hidden `csrf_token` field on the server. JavaScript sends
the token from the page's `csrf-token` meta tag in the `X-CSRF-Token` header.
Login and logout clear the session, invalidating the previous token. Reload
pages opened before an update or a session change before submitting them.

Clients exchanging an authenticated browser session through
`POST /api/mobile/v1/session` must first obtain a token with `GET /api/csrf`
using the same cookie jar, then send it in `X-CSRF-Token`. The bootstrap response
is not cacheable and does not enable cross-origin access. The public demo uses
the token embedded in its HTML; its API allowlist stays closed.

There is no general `/api/` exemption. Only endpoints that authenticate
independently of cookies are explicitly exempt: native password login,
scanner pairing with its pairing secret, and operations protected by scanner
or mobile bearer authentication. Their own authentication remains required.
New browser write endpoints are protected by default. Do not mark an endpoint
exempt if it trusts session cookies or performs unauthenticated browser actions.

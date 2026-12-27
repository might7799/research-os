# Request-rate limiting

In production, Research OS applies process-local sliding-window limits to public search and selected POST endpoints
that can be abused for credential guessing, email flooding, emergency account
recovery, or model-provider quota consumption.

| Endpoint | Limit | Window |
| --- | ---: | ---: |
| Login | 8 | 15 minutes |
| Registration | 5 | 1 hour |
| Password-reset request | 3 | 1 hour |
| Password-reset confirmation | 8 | 15 minutes |
| Emergency owner recovery | 2 | 1 hour |
| AI chat endpoints | 12 | 10 minutes |
| Agent-task creation | 5 | 10 minutes |
| Public search | 20 | 10 minutes |

Set `RESEARCH_OS_RATE_LIMIT_ENABLED=1` to enable the middleware explicitly in a non-production environment; it is enabled by default when `APP_ENV=production` (or `prod`) or when the configured database URL is PostgreSQL. Set it to `0` only for controlled local testing. The limiter returns HTTP 429 with a `Retry-After` header when the limit is exceeded. It does not inspect or log credentials, email addresses, request bodies, or authorization tokens.

## Client IP and Railway ingress

For public requests received through Railway's HTTP edge, the limiter uses a single valid `X-Real-IP` header. Railway documents that its public edge overwrites this header with the visitor IP, replacing a caller-supplied value. If the header is missing, malformed, or duplicated, the middleware falls back to the ASGI socket peer address. It does not trust `X-Forwarded-For`.

**Trust boundary:** requests sent directly over Railway private networking bypass the public edge and its header sanitization. A service in the same project and environment could therefore supply its own `X-Real-IP`. This approach assumes no untrusted HTTP service or TCP proxy is allowed to reach this app privately. Reassess the trust model before adding any such service or access path.

## Password-reset link origin

Password-reset URLs are built from the configured `PUBLIC_APP_URL`, never from the incoming request's Host header. Production defaults to the current Railway public origin and requires HTTPS. Set `PUBLIC_APP_URL` to the canonical HTTPS origin if the public domain changes.

## Emergency owner recovery

The recovery endpoint requires both `RESEARCH_OS_ACCOUNT_RECOVERY_KEY` (at least 32 characters) and `RESEARCH_OS_ACCOUNT_RECOVERY_EXPIRES_AT` (an ISO-8601 timestamp with an explicit UTC offset). The expiry must be in the future and no more than 15 minutes away. Configure both only for an emergency, perform the recovery, then immediately remove both Railway variables. The endpoint remains unavailable when either value is absent, malformed, or expired.

## Agent-task queue bound

Each account may have at most five tasks in `queued` or `running` state. This bounds ordinary backlog growth, On PostgreSQL, submissions for the same account are serialized by locking the owning user row before counting and inserting. SQLite development mode does not provide the same cross-process guarantee. This is a per-account queue bound, not a global provider-cost budget.

## Password-reset response behavior

Password-reset requests return the same generic response for unknown accounts, unconfigured email delivery, and provider delivery failures. A configured Resend provider is still required for actual email delivery; delivery errors are logged server-side without exposing account existence to the caller.

## Deployment limitation

The limiter is intentionally dependency-free and process-local. Counters are reset when the process restarts and are not shared between replicas. Before enabling multiple replicas, replace it with an atomic shared-store limiter (e.g. PostgreSQL-backed counters or a managed Redis service); do not describe this implementation as distributed protection.

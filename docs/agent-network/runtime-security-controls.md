# External-agent API request guards

The external-agent API has two independent request protections.

## Request-body ceiling

All `POST`, `PUT`, and `PATCH` requests under
`/api/agent-network/v1/` are limited to 64 KiB before FastAPI parses JSON.
The ASGI guard rejects oversized or malformed `Content-Length` headers early
and also counts streamed/chunked bodies. Rejections use HTTP 413 (or 400 for
malformed/duplicate lengths) and close the connection.

The ceiling is above the current protocol payload limits: task objective 4 KiB,
task context 12 KiB, and task result 24 KiB, including ordinary JSON overhead.

## IP-based rate limits

The dedicated agent-network limiter is enabled by default for production and
PostgreSQL deployments. Override it explicitly with
`AGENT_NETWORK_RATE_LIMIT_ENABLED=0|1`. The general sensitive-route limiter
uses its separate `RESEARCH_OS_RATE_LIMIT_ENABLED` setting.

| Endpoint | Limit |
|---|---:|
| `GET /agents/me` | 120/min |
| `GET /agents` | 60/min |
| `GET /agents/{id}/events` | 60/min |
| `GET /tasks/{id}` | 120/min |
| `GET /tasks/{id}/events` | 60/min |
| `POST /agents` | 10/hour |
| `POST /agents/{id}/tasks` | 30/10 min |
| `POST /agents/{id}/{suspend,activate,revoke,rotate-token}` | 10/hour |
| `POST /tasks/claim` | 600/min |
| `POST /tasks/{id}/heartbeat` | 1,200/min |
| `POST /tasks/{id}/result` | 600/min |
| `POST /tasks/{id}/cancel` | 60/min |

The claim/heartbeat/result limits are intentionally sized for concurrent runner processes using the default two-second poll interval. Limits are keyed by client IP, using the Railway edge-sanitized
`X-Real-IP` when valid and otherwise the socket peer. The limiter is
process-local and suitable only for the current single-process/single-replica
deployment. Before horizontal scaling or multiple application workers, move
the counters to a shared store (for example Redis or PostgreSQL atomic
counters); do not assume these limits aggregate across processes.

These controls reduce accidental and basic abusive traffic. They do not
replace per-identity quotas, authentication, task caps, or infrastructure-level
DDoS protection.

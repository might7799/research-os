"""Process-local sliding-window limits for sensitive HTTP endpoints.

This is a low-cost first layer for the current single-replica deployment.
It is not a distributed limiter: use a shared store before scaling to multiple
application replicas.
"""
from __future__ import annotations

import ipaddress
import json
import math
import re
import threading
import time
from collections import deque
from typing import Callable


class SlidingWindowLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic, max_keys: int = 20_000):
        self._clock = clock
        self._max_keys = max(100, max_keys)
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = self._clock()
        cutoff = now - window_seconds
        with self._lock:
            events = self._events.setdefault(key, deque())
            while events and events[0] <= cutoff:
                events.popleft()

            if len(events) >= limit:
                retry_after = max(1, math.ceil(events[0] + window_seconds - now))
                return False, retry_after

            events.append(now)
            if len(self._events) > self._max_keys:
                stale_keys = [
                    stored_key for stored_key, timestamps in self._events.items()
                    if not timestamps or timestamps[-1] <= cutoff
                ]
                for stale_key in stale_keys:
                    self._events.pop(stale_key, None)
                while len(self._events) > self._max_keys:
                    self._events.pop(next(iter(self._events)))
            return True, 0


def _client_ip(scope) -> str:
    """Use Railway's edge-sanitized X-Real-IP; otherwise fall back to the socket peer."""
    real_ip_values = [
        value for name, value in scope.get("headers", [])
        if name.lower() == b"x-real-ip"
    ]
    if len(real_ip_values) == 1:
        try:
            candidate = real_ip_values[0].decode("ascii").strip()
            return str(ipaddress.ip_address(candidate))
        except (UnicodeDecodeError, ValueError):
            pass

    client = scope.get("client")
    if client and client[0]:
        return str(client[0])
    return "unknown"


class SensitiveRouteRateLimitMiddleware:
    """Rate-limit selected POST endpoints by the best available client IP."""

    _GET_RULES = (
        (re.compile(r"^/api/search$"), 20, 600),
    )

    _RULES = (
        (re.compile(r"^/api/auth/login$"), 8, 900),
        (re.compile(r"^/api/auth/register$"), 5, 3600),
        (re.compile(r"^/api/auth/password-reset/request$"), 3, 3600),
        (re.compile(r"^/api/auth/password-reset/confirm$"), 8, 900),
        (re.compile(r"^/api/admin/recover-account$"), 2, 3600),
        (re.compile(r"^/api/ai/chat$"), 12, 600),
        (re.compile(r"^/api/ai/sessions/\d+/messages$"), 12, 600),
        (re.compile(r"^/api/agent-tasks$"), 5, 600),
    )

    def __init__(self, app, limiter: SlidingWindowLimiter | None = None):
        self.app = app
        self.limiter = limiter or SlidingWindowLimiter()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method")
        if method not in {"GET", "POST"}:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        rules = self._GET_RULES if method == "GET" else self._RULES
        rule = next((item for item in rules if item[0].fullmatch(path)), None)
        if rule is None:
            await self.app(scope, receive, send)
            return

        route_pattern, limit, window_seconds = rule
        client_ip = _client_ip(scope)
        allowed, retry_after = self.limiter.check(f"{route_pattern.pattern}:{client_ip}", limit, window_seconds)
        if not allowed:
            body = json.dumps(
                {"detail": "Too many requests. Please try again later."}
            ).encode("utf-8")
            headers = [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"retry-after", str(retry_after).encode("ascii")),
                (b"cache-control", b"no-store"),
            ]
            await send({"type": "http.response.start", "status": 429, "headers": headers})
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(scope, receive, send)


class AgentNetworkRateLimitMiddleware(SensitiveRouteRateLimitMiddleware):
    """Always-on IP limits for the external-agent API, independent of global limits."""

    _GET_RULES = (
        (re.compile(r"^/api/agent-network/v1/agents/me$"), 120, 60),
        (re.compile(r"^/api/agent-network/v1/agents$"), 60, 60),
        (re.compile(r"^/api/agent-network/v1/agents/[0-9a-fA-F-]{36}/events$"), 60, 60),
        (re.compile(r"^/api/agent-network/v1/tasks/[0-9a-fA-F-]{36}$"), 120, 60),
        (re.compile(r"^/api/agent-network/v1/tasks/[0-9a-fA-F-]{36}/events$"), 60, 60),
    )

    _RULES = (
        (re.compile(r"^/api/agent-network/v1/agents$"), 10, 3600),
        (re.compile(r"^/api/agent-network/v1/agents/[0-9a-fA-F-]{36}/tasks$"), 30, 600),
        (re.compile(r"^/api/agent-network/v1/agents/[0-9a-fA-F-]{36}/(?:suspend|activate|revoke|rotate-token)$"), 10, 3600),
        (re.compile(r"^/api/agent-network/v1/tasks/claim$"), 600, 60),
        (re.compile(r"^/api/agent-network/v1/tasks/[0-9a-fA-F-]{36}/heartbeat$"), 1200, 60),
        (re.compile(r"^/api/agent-network/v1/tasks/[0-9a-fA-F-]{36}/result$"), 600, 60),
        (re.compile(r"^/api/agent-network/v1/tasks/[0-9a-fA-F-]{36}/cancel$"), 60, 60),
    )


class AgentNetworkBodyLimitMiddleware:
    """Buffer and cap request bodies for the external-agent API."""

    MAX_BODY_BYTES = 64 * 1024
    PREFIX = "/api/agent-network/v1/"

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope.get("type") != "http"
            or scope.get("method") not in {"POST", "PUT", "PATCH"}
            or not scope.get("path", "").startswith(self.PREFIX)
        ):
            await self.app(scope, receive, send)
            return

        content_lengths = [
            value for name, value in scope.get("headers", [])
            if name.lower() == b"content-length"
        ]
        if len(content_lengths) > 1:
            await self._reject(send, 400, "Invalid Content-Length")
            return
        if content_lengths:
            try:
                declared_length = int(content_lengths[0])
            except (TypeError, ValueError):
                await self._reject(send, 400, "Invalid Content-Length")
                return
            if declared_length < 0:
                await self._reject(send, 400, "Invalid Content-Length")
                return
            if declared_length > self.MAX_BODY_BYTES:
                await self._reject(send, 413, "Request body exceeds 64 KB")
                return

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > self.MAX_BODY_BYTES:
                await self._reject(send, 413, "Request body exceeds 64 KB")
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break

        replayed = False

        async def replay_receive():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay_receive, send)

    @staticmethod
    async def _reject(send, status_code: int, detail: str):
        body = json.dumps({"detail": detail}).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status_code,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
                (b"connection", b"close"),
            ],
        })
        await send({"type": "http.response.body", "body": body})

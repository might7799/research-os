import asyncio

from app.request_limits import AgentNetworkRateLimitMiddleware, SensitiveRouteRateLimitMiddleware, SlidingWindowLimiter


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def test_sliding_window_blocks_then_expires():
    clock = FakeClock()
    limiter = SlidingWindowLimiter(clock=clock)

    assert limiter.check("login:127.0.0.1", 2, 10) == (True, 0)
    clock.advance(1)
    assert limiter.check("login:127.0.0.1", 2, 10) == (True, 0)
    assert limiter.check("login:127.0.0.1", 2, 10) == (False, 9)

    clock.advance(10)
    assert limiter.check("login:127.0.0.1", 2, 10) == (True, 0)


def test_rate_limit_keys_are_isolated():
    limiter = SlidingWindowLimiter(clock=FakeClock())
    assert limiter.check("login:127.0.0.1", 1, 60) == (True, 0)
    assert limiter.check("login:127.0.0.1", 1, 60)[0] is False
    assert limiter.check("login:127.0.0.2", 1, 60) == (True, 0)


def test_middleware_limits_only_configured_post_paths():
    class Downstream:
        async def __call__(self, scope, receive, send):
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

    async def scenario():
        middleware = SensitiveRouteRateLimitMiddleware(Downstream())
        middleware._RULES = (
            (middleware._RULES[0][0], 1, 60),
            (middleware._RULES[6][0], 1, 60),
        )

        async def invoke(path, method="POST", headers=None):
            sent = []

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                sent.append(message)

            await middleware(
                {
                    "type": "http",
                    "method": method,
                    "path": path,
                    "client": ("192.0.2.10", 1234),
                    "headers": headers or [],
                },
                receive,
                send,
            )
            return sent

        first = await invoke("/api/auth/login")
        second = await invoke("/api/auth/login")
        dynamic_first = await invoke("/api/ai/sessions/11/messages")
        dynamic_second = await invoke("/api/ai/sessions/12/messages")
        unrelated = await invoke("/api/health")

        assert first[0]["status"] == 204
        assert second[0]["status"] == 429
        assert dict(second[0]["headers"])[b"retry-after"] == b"60"
        assert dynamic_first[0]["status"] == 204
        assert dynamic_second[0]["status"] == 429
        assert unrelated[0]["status"] == 204

    asyncio.run(scenario())


def test_middleware_uses_valid_railway_real_ip_to_separate_clients():
    class Downstream:
        async def __call__(self, scope, receive, send):
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

    async def scenario():
        middleware = SensitiveRouteRateLimitMiddleware(Downstream())
        middleware._RULES = ((middleware._RULES[0][0], 1, 60),)

        async def invoke(real_ip):
            sent = []

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                sent.append(message)

            await middleware(
                {
                    "type": "http",
                    "method": "POST",
                    "path": "/api/auth/login",
                    "client": ("100.64.0.2", 1234),
                    "headers": [(b"x-real-ip", real_ip)],
                },
                receive,
                send,
            )
            return sent[0]["status"]

        assert await invoke(b"198.51.100.10") == 204
        assert await invoke(b"198.51.100.11") == 204
        assert await invoke(b"198.51.100.10") == 429

    asyncio.run(scenario())


def test_invalid_or_duplicate_real_ip_falls_back_to_socket_peer():
    class Downstream:
        async def __call__(self, scope, receive, send):
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

    async def scenario():
        middleware = SensitiveRouteRateLimitMiddleware(Downstream())
        middleware._RULES = ((middleware._RULES[0][0], 1, 60),)

        async def invoke(headers):
            sent = []

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                sent.append(message)

            await middleware(
                {
                    "type": "http",
                    "method": "POST",
                    "path": "/api/auth/login",
                    "client": ("192.0.2.10", 1234),
                    "headers": headers,
                },
                receive,
                send,
            )
            return sent[0]["status"]

        assert await invoke([(b"x-real-ip", b"not-an-ip")]) == 204
        assert await invoke([(b"x-real-ip", b"198.51.100.1"), (b"x-real-ip", b"198.51.100.2")]) == 429

    asyncio.run(scenario())


def test_middleware_limits_search_get_and_agent_task_post_separately():
    class Downstream:
        async def __call__(self, scope, receive, send):
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

    async def scenario():
        middleware = SensitiveRouteRateLimitMiddleware(Downstream())
        middleware._GET_RULES = ((middleware._GET_RULES[0][0], 1, 60),)
        middleware._RULES = ((middleware._RULES[-1][0], 1, 60),)

        async def invoke(path, method):
            sent = []

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                sent.append(message)

            await middleware(
                {
                    "type": "http",
                    "method": method,
                    "path": path,
                    "client": ("192.0.2.30", 1234),
                    "headers": [],
                },
                receive,
                send,
            )
            return sent[0]["status"]

        assert await invoke("/api/search", "GET") == 204
        assert await invoke("/api/search", "GET") == 429
        assert await invoke("/api/agent-tasks", "POST") == 204
        assert await invoke("/api/agent-tasks", "POST") == 429

    asyncio.run(scenario())


def test_agent_network_body_limit_rejects_oversized_content_length_before_read():
    from app.request_limits import AgentNetworkBodyLimitMiddleware

    class Downstream:
        async def __call__(self, scope, receive, send):
            raise AssertionError("oversized request reached downstream")

    async def scenario():
        middleware = AgentNetworkBodyLimitMiddleware(Downstream())
        sent = []
        received = False

        async def receive():
            nonlocal received
            received = True
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        await middleware(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/agent-network/v1/tasks/claim",
                "headers": [(b"content-length", b"65537")],
            },
            receive,
            send,
        )
        assert sent[0]["status"] == 413
        assert received is False

    asyncio.run(scenario())


def test_agent_network_body_limit_counts_chunked_body_and_replays_valid_body():
    from app.request_limits import AgentNetworkBodyLimitMiddleware

    class Downstream:
        async def __call__(self, scope, receive, send):
            message = await receive()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": message["body"]})

    async def scenario():
        middleware = AgentNetworkBodyLimitMiddleware(Downstream())
        sent = []
        messages = [
            {"type": "http.request", "body": b"a" * 40_000, "more_body": True},
            {"type": "http.request", "body": b"b" * 30_000, "more_body": False},
        ]

        async def receive():
            return messages.pop(0)

        async def send(message):
            sent.append(message)

        await middleware(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/agent-network/v1/tasks/claim",
                "headers": [],
            },
            receive,
            send,
        )
        assert sent[0]["status"] == 413

        sent.clear()
        messages = [
            {"type": "http.request", "body": b"valid", "more_body": True},
            {"type": "http.request", "body": b"-body", "more_body": False},
        ]
        await middleware(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/agent-network/v1/tasks/claim",
                "headers": [],
            },
            receive,
            send,
        )
        assert sent[0]["status"] == 200
        assert sent[1]["body"] == b"valid-body"

    asyncio.run(scenario())


def test_external_agent_endpoints_have_ip_rate_limits():
    async def scenario():
        middleware = AgentNetworkRateLimitMiddleware(None)
        claim_rule = next(
            item for item in middleware._RULES
            if item[0].pattern.endswith("/tasks/claim$")
        )
        middleware._RULES = ((claim_rule[0], 1, 60),)

        class Downstream:
            async def __call__(self, scope, receive, send):
                await send({"type": "http.response.start", "status": 204, "headers": []})
                await send({"type": "http.response.body", "body": b""})

        middleware.app = Downstream()

        async def invoke():
            sent = []

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                sent.append(message)

            await middleware(
                {
                    "type": "http",
                    "method": "POST",
                    "path": "/api/agent-network/v1/tasks/claim",
                    "client": ("192.0.2.55", 1234),
                    "headers": [],
                },
                receive,
                send,
            )
            return sent[0]["status"]

        assert await invoke() == 204
        assert await invoke() == 429

    asyncio.run(scenario())

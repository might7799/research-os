"""Small dependency-free HTTP client for Research OS external-agent tasks.

The client intentionally performs no model inference and never logs credentials.
It rejects redirects so a bearer token cannot be forwarded to another origin.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class ExternalAgentClientError(RuntimeError):
    """Sanitized API or transport failure."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ExternalAgentClient:
    """Synchronous client for the v1 pull-based external-agent API."""

    MAX_REQUEST_BYTES = 64 * 1024
    MAX_RESPONSE_BYTES = 32_768

    def __init__(self, base_url: str, token: str, *, timeout: float = 10.0):
        normalized_url = base_url.strip()
        parsed = urllib.parse.urlsplit(normalized_url)
        local_http_hosts = {"localhost", "127.0.0.1", "::1"}
        if parsed.scheme != "https" and not (
            parsed.scheme == "http" and parsed.hostname in local_http_hosts
        ):
            raise ValueError("base_url must use HTTPS (HTTP is allowed only for loopback tests)")
        if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("base_url must be an origin/path without credentials, query, or fragment")
        if not isinstance(token, str) or not re.fullmatch(r"ros_ext_[A-Za-z0-9_-]{43}", token):
            raise ValueError("token is not a valid Research OS external-agent credential")
        if not 1 <= float(timeout) <= 60:
            raise ValueError("timeout must be between 1 and 60 seconds")

        self._base_url = normalized_url.rstrip("/")
        self._token = token
        self._timeout = float(timeout)
        # Do not silently route bearer credentials through proxy environment variables.
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _RejectRedirects()
        )

    def __repr__(self) -> str:
        parsed = urllib.parse.urlsplit(self._base_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        safe_url = origin + ("/<path-redacted>" if parsed.path else "")
        return f"{type(self).__name__}(base_url={safe_url!r}, token=<redacted>)"

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = None if payload is None else json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        if body is not None and len(body) > self.MAX_REQUEST_BYTES:
            raise ExternalAgentClientError("API request body exceeded the client limit")
        request = urllib.request.Request(
            f"{self._base_url}/api/agent-network/v1{path}",
            data=body,
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json",
                **({"Content-Type": "application/json"} if body is not None else {}),
            },
        )
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                raw = response.read(self.MAX_RESPONSE_BYTES)
                if len(raw) >= self.MAX_RESPONSE_BYTES:
                    raise ExternalAgentClientError("API response exceeded the client limit")
        except urllib.error.HTTPError as exc:
            # Do not include request headers, URL query strings, or credentials.
            detail = "API request failed"
            try:
                error_body = json.loads(exc.read(8_192).decode("utf-8"))
                if isinstance(error_body, dict) and isinstance(error_body.get("detail"), str):
                    detail = error_body["detail"][:300]
            except (ValueError, UnicodeDecodeError):
                pass
            raise ExternalAgentClientError(detail, status_code=exc.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ExternalAgentClientError(
                f"API transport failed: {type(exc).__name__}"
            ) from None

        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ExternalAgentClientError("API returned invalid JSON") from None
        if not isinstance(decoded, dict):
            raise ExternalAgentClientError("API returned an unexpected response shape")
        return decoded

    def get_identity(self) -> dict[str, Any]:
        return self._request("GET", "/agents/me")

    def claim_task(self) -> dict[str, Any] | None:
        response = self._request("POST", "/tasks/claim", {})
        task = response.get("task")
        if task is not None and not isinstance(task, dict):
            raise ExternalAgentClientError("API returned an invalid task payload")
        return task

    def heartbeat(self, task_id: str, *, lease_seconds: int = 120) -> None:
        self._request(
            "POST",
            f"/tasks/{urllib.parse.quote(task_id, safe='')}/heartbeat",
            {"lease_seconds": lease_seconds},
        )

    def submit_result(
        self,
        task_id: str,
        result: dict[str, Any],
        *,
        status: str = "succeeded",
        error_code: str | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/tasks/{urllib.parse.quote(task_id, safe='')}/result",
            {"status": status, "result": result, "error_code": error_code},
        )

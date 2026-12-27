"""Gemini adapter. Credentials remain server-side and are never logged."""
from __future__ import annotations

import httpx

from app.providers.base import GenerationResult, ProviderError


class GeminiProvider:
    def __init__(self, api_key: str, model: str, timeout_seconds: float = 60.0,
                 transport: httpx.AsyncBaseTransport | None = None):
        if not api_key or not api_key.strip():
            raise ProviderError("provider_not_configured", "Gemini provider is not configured", False)
        self._api_key = api_key.strip()
        self.model = (model or "gemini-3.5-flash-lite").strip()
        self.timeout_seconds = max(5.0, min(float(timeout_seconds), 90.0))
        self.transport = transport

    async def generate(self, prompt: str, system_instruction: str,
                       max_output_tokens: int = 1200) -> GenerationResult:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        body = {
            "systemInstruction": {"parts": [{"text": system_instruction}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.25,
                "maxOutputTokens": max(128, min(int(max_output_tokens), 2400)),
            },
        }
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout_seconds), transport=self.transport
            ) as client:
                response = await client.post(
                    url,
                    headers={"x-goog-api-key": self._api_key, "Content-Type": "application/json"},
                    json=body,
                )
        except httpx.TimeoutException as exc:
            raise ProviderError("provider_timeout", "Gemini request timed out", True) from exc
        except httpx.RequestError as exc:
            raise ProviderError("provider_network_error", "Gemini network request failed", True) from exc

        if response.status_code == 429:
            raise ProviderError("provider_rate_limited", "Gemini rate limit reached", True)
        if response.status_code in (408, 425) or response.status_code >= 500:
            raise ProviderError("provider_temporarily_unavailable", "Gemini is temporarily unavailable", True)
        if response.status_code in (400, 401, 403, 404):
            raise ProviderError("provider_request_rejected", "Gemini rejected the configured request", False)
        if response.status_code >= 400:
            raise ProviderError("provider_http_error", "Gemini returned an unexpected HTTP error", False)

        try:
            data = response.json()
            answer = "".join(
                part.get("text", "")
                for candidate in data.get("candidates", [])
                for part in candidate.get("content", {}).get("parts", [])
                if isinstance(part, dict)
            ).strip()
        except (ValueError, TypeError, AttributeError) as exc:
            raise ProviderError("provider_invalid_response", "Gemini returned an invalid response", True) from exc
        if not answer:
            raise ProviderError("provider_empty_response", "Gemini returned an empty response", True)

        usage = data.get("usageMetadata") or {}
        return GenerationResult(
            text=answer,
            provider="gemini",
            model=data.get("modelVersion") or self.model,
            input_tokens=usage.get("promptTokenCount"),
            output_tokens=usage.get("candidatesTokenCount"),
            total_tokens=usage.get("totalTokenCount"),
        )

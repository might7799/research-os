"""Provider-neutral contracts for Research OS model adapters."""
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class GenerationResult:
    text: str
    provider: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


class ProviderError(RuntimeError):
    def __init__(self, code: str, message: str, retryable: bool):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class ModelProvider(Protocol):
    async def generate(self, prompt: str, system_instruction: str,
                       max_output_tokens: int = 1200) -> GenerationResult: ...

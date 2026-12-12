"""Provider protocol, scripted test double, and an explicitly enabled SDK adapter."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import logging
import os
import re
from typing import Protocol
from urllib.parse import urlsplit


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class Reply:
    text: str | None = None
    calls: tuple[ToolCall, ...] = ()
    input_tokens: int = 0
    output_tokens: int = 0
    cache_hit_tokens: int | None = None
    cache_miss_tokens: int | None = None
    actual_model: str | None = None
    request_id: str | None = None


class ProviderFailure(RuntimeError):
    def __init__(self, code: str, *, retryable: bool = False, receipt: Reply | None = None,
                 http_status: int | None = None, detail: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.receipt = receipt
        self.http_status = http_status
        self.detail = detail


class Provider(Protocol):
    label: str

    async def complete(self, messages: list[dict], tools: list[dict], *, timeout: float, max_tokens: int) -> Reply: ...

    async def close(self) -> None: ...


class ScriptedProvider:
    label = "Mock"

    def __init__(self, script: Sequence[Reply | ProviderFailure | Callable]) -> None:
        self._script = deque(script)
        self.requests: list[dict] = []

    async def complete(self, messages: list[dict], tools: list[dict], *, timeout: float, max_tokens: int) -> Reply:
        self.requests.append(dict(messages=[m.copy() for m in messages], tools=tools,
                                  timeout=timeout, max_tokens=max_tokens))
        if not self._script:
            raise ProviderFailure("script_exhausted")
        item = self._script.popleft()
        if isinstance(item, ProviderFailure):
            raise item
        return item(messages, tools) if callable(item) else item

    async def close(self) -> None:
        return None


@dataclass(frozen=True)
class Settings:
    model: str
    base_url: str
    key: str = field(repr=False)

    @classmethod
    def from_environment(cls) -> Settings:
        if os.getenv("AGENT_REAL_ENABLED") != "1":
            raise ProviderFailure("real_disabled")
        model = os.getenv("AGENT_MODEL", "deepseek-flash")
        url = os.getenv("AGENT_BASE_URL", "https://api.deepseek.com")
        key = os.getenv("AGENT_API_KEY", "").strip()
        try:
            parsed = urlsplit(url)
            valid_url = (parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username
                         and not parsed.password and not parsed.query and not parsed.fragment
                         and parsed.port in (None, 443) and re.fullmatch(r"[a-zA-Z0-9.-]+", parsed.hostname)
                         and re.fullmatch(r"(?:/[a-zA-Z0-9_-]+)*/?", parsed.path))
        except ValueError:
            valid_url = False
        if not valid_url or not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,100}", model):
            raise ProviderFailure("provider_configuration")
        if not key:
            raise ProviderFailure("missing_key")
        return cls(model, url.rstrip("/"), key)


class OpenAICompatibleProvider:
    external = True

    def __init__(self, settings: Settings, *, request_hook=None) -> None:
        # The offline provider never imports the SDK or constructs the HTTP client.
        import httpx
        import openai

        for name in ("openai", "httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)
        self.label = settings.model
        self._openai = openai
        self._deepseek = urlsplit(settings.base_url).hostname == "api.deepseek.com"
        hooks = {"request": [request_hook]} if request_hook is not None else None
        self._client = openai.AsyncOpenAI(
            api_key=settings.key, base_url=settings.base_url, max_retries=0,
            http_client=httpx.AsyncClient(trust_env=False, follow_redirects=False, event_hooks=hooks),
        )

    async def complete(self, messages: list[dict], tools: list[dict], *, timeout: float, max_tokens: int) -> Reply:
        sdk = self._openai
        try:
            options = {"extra_body": {"thinking": {"type": "disabled"}}} if self._deepseek else {}
            if tools:
                options["tools"] = tools
                options["tool_choice"] = "auto"
            response = await self._client.chat.completions.create(
                model=self.label, messages=messages, response_format={"type": "json_object"},
                max_tokens=max_tokens, timeout=timeout, stream=False, **options,
            )
        except (sdk.AuthenticationError, sdk.PermissionDeniedError) as error:
            raise ProviderFailure("authentication_failed", http_status=error.status_code) from None
        except sdk.APITimeoutError:
            raise ProviderFailure("model_timeout", retryable=True) from None
        except sdk.RateLimitError:
            raise ProviderFailure("rate_limit", retryable=True) from None
        except sdk.APIConnectionError:
            raise ProviderFailure("network_error", retryable=True) from None
        except sdk.APIResponseValidationError:
            raise ProviderFailure("invalid_response") from None
        except sdk.APIStatusError as error:
            if error.status_code == 402:
                raise ProviderFailure("insufficient_balance", http_status=402) from None
            retry = 500 <= error.status_code < 600
            raise ProviderFailure("provider_unavailable" if retry else "provider_rejected", retryable=retry,
                                  http_status=error.status_code,
                                  detail=str(error.body.get("message", ""))[:600] if isinstance(error.body, dict) else None) from None
        usage = getattr(response, "usage", None)
        receipt = Reply(
            input_tokens=getattr(usage, "prompt_tokens", 0), output_tokens=getattr(usage, "completion_tokens", 0),
            cache_hit_tokens=getattr(usage, "prompt_cache_hit_tokens", None),
            cache_miss_tokens=getattr(usage, "prompt_cache_miss_tokens", None),
            actual_model=getattr(response, "model", None), request_id=getattr(response, "_request_id", None),
        )
        try:
            if len(response.choices) != 1:
                raise ProviderFailure("invalid_response", receipt=receipt)
            choice = response.choices[0]
            message = choice.message
            calls = tuple(ToolCall(c.id, c.function.name, c.function.arguments) for c in (message.tool_calls or ())
                          if c.type == "function")
            if len(calls) != len(message.tool_calls or ()) or choice.finish_reason != ("tool_calls" if calls else "stop"):
                raise ProviderFailure("invalid_response", receipt=receipt, detail=str(choice.finish_reason)[:40])
            from dataclasses import replace
            return replace(receipt, text=message.content if not calls else None, calls=calls)
        except (AttributeError, TypeError, ValueError):
            raise ProviderFailure("invalid_response", receipt=receipt) from None

    async def close(self) -> None:
        await self._client.close()

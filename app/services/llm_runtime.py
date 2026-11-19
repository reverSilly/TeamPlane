from __future__ import annotations

import asyncio
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Generic, Sequence, TypeVar

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from app.config import Settings

logger = logging.getLogger(__name__)

T = TypeVar("T")

RETRYABLE_STATUS_CODES = {408, 409, 429, 500, 502, 503, 504}


class LLMRuntimeError(RuntimeError):
    """Typed error distinguishing transport/timeout/validation failures from valid empty results."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind
        self.message = message


@dataclass
class LLMCallOutcome(Generic[T]):
    """Explicit outcome wrapper so callers never mistake an LLM failure for an empty list."""

    ok: bool
    value: T | None = None
    error_kind: str = ""
    error_message: str = ""


class _RetryableHTTPStatusError(Exception):
    def __init__(self, status_code: int, retry_after: float | None = None):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
        self.retry_after = retry_after


class TenacityAsyncHTTPTransport(httpx.AsyncBaseTransport):
    """Single-owner HTTP transport retry layer built on tenacity.

    Handles flaky OpenAI-compatible endpoints (429 with Retry-After, 5xx,
    connection resets, read timeouts) below the model SDK so retries do not
    multiply across layers.
    """

    def __init__(
        self,
        *,
        max_attempts: int = 4,
        wrapped: httpx.AsyncBaseTransport | None = None,
    ):
        self._max_attempts = max(1, max_attempts)
        self._wrapped = wrapped or httpx.AsyncHTTPTransport(
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20)
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(self._max_attempts),
            wait=wait_exponential_jitter(initial=1.0, max=20.0, jitter=1.5),
            retry=retry_if_exception_type(
                (httpx.TransportError, httpx.TimeoutException, _RetryableHTTPStatusError)
            ),
            reraise=True,
        ):
            with attempt:
                response = await self._wrapped.handle_async_request(request)
                if response.status_code in RETRYABLE_STATUS_CODES:
                    retry_after = _parse_retry_after(response.headers.get("retry-after"))
                    await response.aclose()
                    if retry_after is not None and retry_after > 0:
                        await asyncio.sleep(min(retry_after, 30.0))
                    raise _RetryableHTTPStatusError(response.status_code, retry_after)
                return response
        raise LLMRuntimeError("transport", "HTTP retry loop exited unexpectedly")

    async def aclose(self) -> None:
        await self._wrapped.aclose()


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    try:
        return float(header_value.strip())
    except ValueError:
        return None


def _run_coro_sync(coro: Any) -> Any:
    """Safely run an async coroutine from sync FastAPI/BackgroundTasks handlers."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class PydanticAIRuntime:
    """Unified Pydantic AI runtime for all internal TeamPlane agents.

    Design invariants:
    - OpenAI SDK built-in retries are disabled (`max_retries=0`) so the Tenacity
      HTTP transport is the single owner of transport retries.
    - Optional `FallbackModel` routes to a secondary endpoint if configured.
    - Structured outputs & tool calls use Pydantic validation + self-repair retries.
    - Failures always raise `LLMRuntimeError` instead of silently returning empty data.
    """

    def __init__(self, settings: Settings, *, model_override: Any = None):
        self.settings = settings
        if model_override is not None:
            self._model = model_override
        else:
            self._model = self._build_model(settings) if settings.llm_api_key else None

    @property
    def enabled(self) -> bool:
        return self._model is not None

    def _build_single_model(
        self,
        *,
        api_key: str,
        base_url: str,
        model_name: str,
    ) -> Any:
        from openai import AsyncOpenAI
        from pydantic_ai.providers.openai import OpenAIProvider

        try:
            from pydantic_ai.models.openai import OpenAIChatModel as _OpenAIModel
        except ImportError:  # pragma: no cover - pydantic-ai 0.x compatibility
            from pydantic_ai.models.openai import OpenAIModel as _OpenAIModel

        transport = TenacityAsyncHTTPTransport(
            max_attempts=self.settings.llm_max_transport_retries
        )
        http_client = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(
                connect=15.0,
                read=self.settings.llm_timeout_seconds,
                write=30.0,
                pool=15.0,
            ),
        )
        openai_client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            max_retries=0,  # Single retry owner: TenacityAsyncHTTPTransport
            http_client=http_client,
        )
        provider = OpenAIProvider(openai_client=openai_client)
        return _OpenAIModel(model_name, provider=provider)

    def _build_model(self, settings: Settings) -> Any:
        primary = self._build_single_model(
            api_key=settings.llm_api_key or "",
            base_url=settings.llm_base_url,
            model_name=settings.llm_model,
        )
        if settings.llm_fallback_model and (settings.llm_fallback_api_key or settings.llm_api_key):
            from pydantic_ai.models.fallback import FallbackModel

            secondary = self._build_single_model(
                api_key=settings.llm_fallback_api_key or settings.llm_api_key or "",
                base_url=settings.llm_fallback_base_url or settings.llm_base_url,
                model_name=settings.llm_fallback_model,
            )
            return FallbackModel(primary, secondary)
        return primary

    async def run_agent_async(
        self,
        *,
        system: str,
        user: str,
        output_type: type[T],
        tools: Sequence[Callable[..., Any]] | None = None,
        temperature: float = 0.1,
        request_limit: int = 12,
    ) -> T:
        """Run a native Pydantic AI multi-turn tool-calling agent with typed output."""
        if self._model is None:
            raise LLMRuntimeError("disabled", "LLM runtime is not configured")
        from pydantic_ai import Agent, ModelSettings, UsageLimits

        resolved_output: Any = output_type
        if self.settings.llm_output_mode == "prompted" and output_type is not str:
            from pydantic_ai import PromptedOutput

            resolved_output = PromptedOutput(output_type)

        agent = Agent(
            self._model,
            output_type=resolved_output,
            instructions=system,
            retries=self.settings.llm_max_output_retries,
        )
        for fn in tools or []:
            agent.tool_plain(fn, retries=self.settings.llm_max_tool_retries)

        try:
            result = await asyncio.wait_for(
                agent.run(
                    user,
                    model_settings=ModelSettings(temperature=temperature),
                    usage_limits=UsageLimits(request_limit=request_limit),
                ),
                timeout=self.settings.llm_request_timeout_seconds,
            )
            return result.output
        except asyncio.TimeoutError as exc:
            raise LLMRuntimeError(
                "timeout",
                f"LLM agent call exceeded {self.settings.llm_request_timeout_seconds}s deadline",
            ) from exc
        except LLMRuntimeError:
            raise
        except Exception as exc:
            raise LLMRuntimeError("model_error", str(exc)) from exc

    def run_agent(
        self,
        *,
        system: str,
        user: str,
        output_type: type[T],
        tools: Sequence[Callable[..., Any]] | None = None,
        temperature: float = 0.1,
        request_limit: int = 12,
    ) -> T:
        return _run_coro_sync(
            self.run_agent_async(
                system=system,
                user=user,
                output_type=output_type,
                tools=tools,
                temperature=temperature,
                request_limit=request_limit,
            )
        )

    async def run_structured_async(
        self,
        *,
        system: str,
        user: str,
        output_type: type[T],
        temperature: float = 0.1,
        request_limit: int = 8,
    ) -> T:
        return await self.run_agent_async(
            system=system,
            user=user,
            output_type=output_type,
            tools=None,
            temperature=temperature,
            request_limit=request_limit,
        )

    def run_structured(
        self,
        *,
        system: str,
        user: str,
        output_type: type[T],
        temperature: float = 0.1,
        request_limit: int = 8,
    ) -> T:
        return self.run_agent(
            system=system,
            user=user,
            output_type=output_type,
            tools=None,
            temperature=temperature,
            request_limit=request_limit,
        )

    async def run_text_async(
        self,
        *,
        system: str,
        user: str,
        temperature: float = 0.3,
    ) -> str:
        raw = await self.run_agent_async(
            system=system,
            user=user,
            output_type=str,
            tools=None,
            temperature=temperature,
            request_limit=4,
        )
        text = (raw or "").strip()
        if not text:
            raise LLMRuntimeError("empty_output", "Model returned empty text")
        return text

    def run_text(self, *, system: str, user: str, temperature: float = 0.3) -> str:
        return _run_coro_sync(
            self.run_text_async(system=system, user=user, temperature=temperature)
        )

    def run_json(
        self,
        *,
        system: str,
        user: str,
        schema_hint: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run a validated JSON-object call with self-repair retries via Pydantic AI."""
        instruction = system
        if schema_hint:
            instruction += (
                "\n只输出一个合法 JSON 对象，不要 Markdown 代码围栏。"
                f"\n期望结构：{json.dumps(schema_hint, ensure_ascii=False)}"
            )
        last_error = "invalid JSON"
        prompt = user
        for _ in range(max(1, self.settings.llm_max_output_retries)):
            raw = self.run_text(system=instruction, user=prompt, temperature=0.1)
            parsed = extract_json_object(raw)
            if parsed is not None:
                return parsed
            last_error = f"输出不是合法 JSON 对象：{raw[:160]}"
            prompt = f"{user}\n\n上次输出格式校验失败（{last_error}），请严格仅输出合法 JSON 对象。"
        raise LLMRuntimeError("parse_error", last_error)


def extract_json_object(content: str) -> dict[str, Any] | None:
    content = content.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", content, re.S)
    if fenced:
        content = fenced.group(1)
    try:
        value = json.loads(content)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        start, end = content.find("{"), content.rfind("}")
        if start >= 0 and end > start:
            try:
                value = json.loads(content[start : end + 1])
                return value if isinstance(value, dict) else None
            except json.JSONDecodeError:
                return None
    return None

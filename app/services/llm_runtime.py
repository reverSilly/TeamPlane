"""Pydantic AI runtime: retries, fallbacks, streaming and native tool calls.

Every model call in TeamPlane goes through this module. It exists so callers
never have to guess whether a failure was a transport problem, a schema
problem or an empty answer, and so the retry policy lives in exactly one place.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Generic, Sequence, TypeVar

import httpx
from pydantic import BaseModel
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from pydantic_ai import Agent
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    PartDeltaEvent,
    PartStartEvent,
    TextPartDelta,
    ThinkingPartDelta,
)
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import UsageLimits

from app.config import Settings

logger = logging.getLogger(__name__)

T = TypeVar("T")

RETRYABLE_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504}


class LLMRuntimeError(RuntimeError):
    """A model call failed in a way the caller has to report, not swallow."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind
        self.message = message


class _RetryableHTTPStatusError(httpx.HTTPStatusError):
    """Marker so tenacity retries 429/5xx and nothing else."""


@dataclass
class LLMCallOutcome(Generic[T]):
    """A result that says out loud whether the model actually answered."""

    ok: bool
    value: T | None = None
    error_kind: str = ""
    error_message: str = ""


class TenacityAsyncHTTPTransport(httpx.AsyncBaseTransport):
    """Wrap a transport so transport-level failures retry with backoff."""

    def __init__(self, *, max_attempts: int = 4, wrapped: httpx.AsyncBaseTransport | None = None):
        self.max_attempts = max(1, max_attempts)
        self._wrapped = wrapped or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(self.max_attempts),
            wait=wait_exponential_jitter(initial=1.0, max=20.0, jitter=1.5),
            retry=retry_if_exception_type(
                (httpx.TransportError, httpx.TimeoutException, _RetryableHTTPStatusError)
            ),
            reraise=True,
        ):
            with attempt:
                response = await self._wrapped.handle_async_request(request)
                if response.status_code in RETRYABLE_STATUS_CODES:
                    retry_after = response.headers.get("retry-after", "")
                    await response.aread()
                    if retry_after.isdigit():
                        await asyncio.sleep(min(float(retry_after), 30.0))
                    raise _RetryableHTTPStatusError(
                        f"retryable status {response.status_code}", request=request, response=response
                    )
                return response
        raise LLMRuntimeError("transport", "重试次数已用尽")  # pragma: no cover

    async def aclose(self) -> None:
        await self._wrapped.aclose()


@dataclass
class StreamEvent:
    """One normalized streaming event, independent of the provider."""

    type: str  # thinking | text | tool_call | tool_result | final | error
    text: str = ""
    name: str = ""
    args: str = ""
    data: Any = None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"type": self.type}
        if self.text:
            payload["text"] = self.text
        if self.name:
            payload["name"] = self.name
        if self.args:
            payload["args"] = self.args
        if self.data is not None:
            payload["data"] = self.data
        return payload


class PydanticAIRuntime:
    """OpenAI-compatible runtime with a single, explicit retry owner."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._primary = self._build_model(
            settings.llm_model, settings.llm_base_url, settings.llm_api_key
        )
        self._fallback = None
        fallback_model = settings.llm_fallback_model
        if fallback_model:
            self._fallback = self._build_model(
                fallback_model,
                settings.llm_fallback_base_url or settings.llm_base_url,
                settings.llm_fallback_api_key or settings.llm_api_key,
            )

    # ------------------------------------------------------------------ models
    def _build_model(self, name: str, base_url: str, api_key: str | None):
        if not api_key:
            return None
        transport = TenacityAsyncHTTPTransport(
            max_attempts=self.settings.llm_max_transport_retries
        )
        http_client = httpx.AsyncClient(
            transport=transport, timeout=self.settings.llm_timeout_seconds
        )
        provider = OpenAIProvider(
            base_url=base_url, api_key=api_key, http_client=http_client
        )
        return OpenAIChatModel(name, provider=provider)

    @property
    def available(self) -> bool:
        return self._primary is not None

    def model_for(self, name: str | None = None):
        """Return a model handle, optionally for a different model id."""
        if not self._primary:
            return None
        if not name or name == self.settings.llm_model:
            primary = self._primary
        else:
            primary = self._build_model(
                name, self.settings.llm_base_url, self.settings.llm_api_key
            )
            if primary is None:  # pragma: no cover - guarded by config
                return None
        if self._fallback is not None:
            return FallbackModel(primary, self._fallback)
        return primary

    # ------------------------------------------------------------------- agents
    def build_agent(
        self,
        *,
        system: str,
        output_type: Any = str,
        tools: Sequence[Callable[..., Any]] | None = None,
        deps_type: type | None = None,
        model_name: str | None = None,
        retries: int | None = None,
    ) -> Agent:
        model = self.model_for(model_name)
        if model is None:
            raise LLMRuntimeError("not_configured", "当前没有可用的模型配置")
        agent = Agent(
            model,
            output_type=output_type,
            instructions=system,
            deps_type=deps_type or type(None),
            retries=retries if retries is not None else self.settings.llm_max_output_retries,
        )
        for fn in tools or ():
            agent.tool_plain(fn, retries=self.settings.llm_max_tool_retries)
        return agent

    # ---------------------------------------------------------------- execution
    async def run(
        self,
        *,
        system: str,
        user: str | Sequence[Any],
        output_type: Any = str,
        tools: Sequence[Callable[..., Any]] | None = None,
        deps: Any = None,
        deps_type: type | None = None,
        temperature: float = 0.1,
        request_limit: int = 12,
        model_name: str | None = None,
        message_history: Sequence[Any] | None = None,
    ) -> Any:
        agent = self.build_agent(
            system=system,
            output_type=output_type,
            tools=tools,
            deps_type=deps_type,
            model_name=model_name,
        )
        result = await asyncio.wait_for(
            agent.run(
                user,
                deps=deps,
                message_history=message_history,
                model_settings=ModelSettings(temperature=temperature),
                usage_limits=UsageLimits(request_limit=request_limit),
            ),
            timeout=self.settings.llm_request_timeout_seconds,
        )
        return result

    async def stream(
        self,
        *,
        system: str,
        user: str | Sequence[Any],
        output_type: Any = str,
        tools: Sequence[Callable[..., Any]] | None = None,
        deps: Any = None,
        deps_type: type | None = None,
        temperature: float = 0.3,
        request_limit: int = 12,
        model_name: str | None = None,
        message_history: Sequence[Any] | None = None,
        show_thinking: bool = True,
    ) -> AsyncIterator[StreamEvent]:
        """Yield normalized events so the UI can render while the model writes."""
        try:
            agent = self.build_agent(
                system=system,
                output_type=output_type,
                tools=tools,
                deps_type=deps_type,
                model_name=model_name,
            )
        except LLMRuntimeError as exc:
            yield StreamEvent("error", text=exc.message, data={"kind": exc.kind})
            return

        try:
            async with asyncio.timeout(self.settings.llm_request_timeout_seconds):
                async with agent.run_stream_events(
                    user,
                    deps=deps,
                    message_history=message_history,
                    model_settings=ModelSettings(temperature=temperature),
                    usage_limits=UsageLimits(request_limit=request_limit),
                ) as stream:
                    async for event in stream:
                        for item in _normalize_event(event, show_thinking):
                            yield item
        except TimeoutError:
            yield StreamEvent("error", text="模型响应超时", data={"kind": "timeout"})
        except Exception as exc:  # pragma: no cover - external service path
            kind = _classify(exc)
            logger.warning("streaming call failed (%s): %s", kind, exc)
            yield StreamEvent("error", text=str(exc)[:400], data={"kind": kind})

    # ---------------------------------------------------------------- shorthands
    async def structured(
        self,
        *,
        system: str,
        user: str,
        output_type: Any,
        request_limit: int = 8,
        temperature: float = 0.1,
        model_name: str | None = None,
    ) -> Any:
        result = await self.run(
            system=system,
            user=user,
            output_type=output_type,
            temperature=temperature,
            request_limit=request_limit,
            model_name=model_name,
        )
        return result.output

    async def text(
        self, *, system: str, user: str, request_limit: int = 4, temperature: float = 0.3
    ) -> str:
        result = await self.run(
            system=system,
            user=user,
            output_type=str,
            temperature=temperature,
            request_limit=request_limit,
        )
        value = (result.output or "").strip()
        if not value:
            raise LLMRuntimeError("empty_output", "模型返回了空内容")
        return value

    async def json(
        self,
        *,
        system: str,
        user: str,
        schema_hint: dict[str, Any] | None = None,
        attempts: int | None = None,
    ) -> dict[str, Any]:
        limit = attempts or self.settings.llm_max_output_retries
        instruction = system
        if schema_hint:
            instruction += (
                "\n只输出一个合法 JSON 对象，不要 Markdown 代码围栏。"
                f"\n期望结构：{json.dumps(schema_hint, ensure_ascii=False)}"
            )
        prompt = user
        last_error = "模型未返回可解析的 JSON"
        for _ in range(max(1, limit)):
            raw = await self.text(system=instruction, user=prompt, request_limit=2)
            parsed = extract_json_object(raw)
            if parsed is not None:
                return parsed
            prompt = (
                user
                + "\n\n上次输出格式校验失败，无法解析为 JSON 对象。"
                "请严格仅输出一个合法 JSON 对象，不要任何解释文字。"
            )
        raise LLMRuntimeError("parse_error", last_error)

    async def vision(self, *, system: str, prompt: str, image_paths: Sequence[str]) -> str:
        from pydantic_ai import BinaryContent

        content: list[Any] = []
        for path in image_paths:
            try:
                content.append(BinaryContent.from_path(path))
            except Exception as exc:  # pragma: no cover - unreadable file
                raise LLMRuntimeError("unreadable_image", f"无法读取图片 {path}: {exc}") from exc
        content.append(prompt)
        result = await self.run(
            system=system,
            user=content,
            output_type=str,
            temperature=0.1,
            request_limit=4,
            model_name=self.settings.vision_model,
        )
        return (result.output or "").strip()


def _normalize_event(event: Any, show_thinking: bool) -> list[StreamEvent]:
    name = type(event).__name__
    if name == "PartDeltaEvent":
        delta = getattr(event, "delta", None)
        delta_name = type(delta).__name__
        if delta_name == "ThinkingPartDelta":
            if not show_thinking:
                return []
            return [StreamEvent("thinking", text=str(getattr(delta, "content_delta", "") or ""))]
        if delta_name == "TextPartDelta":
            return [StreamEvent("text", text=str(getattr(delta, "content_delta", "") or ""))]
        if delta_name == "ToolCallPartDelta":
            return [
                StreamEvent(
                    "tool_args",
                    args=str(getattr(delta, "args_delta", "") or ""),
                )
            ]
        return []
    if name == "PartStartEvent":
        part = getattr(event, "part", None)
        part_name = type(part).__name__
        if part_name == "ToolCallPart":
            return [
                StreamEvent(
                    "tool_call",
                    name=str(getattr(part, "tool_name", "") or ""),
                    args=str(getattr(part, "args", "") or ""),
                )
            ]
        if part_name == "TextPart":
            content = str(getattr(part, "content", "") or "")
            return [StreamEvent("text", text=content)] if content else []
        if part_name == "ThinkingPart":
            if not show_thinking:
                return []
            content = str(getattr(part, "content", "") or "")
            return [StreamEvent("thinking", text=content)] if content else []
        return []
    if name == "FunctionToolResultEvent":
        part = getattr(event, "part", None)
        return [
            StreamEvent(
                "tool_result",
                name=str(getattr(part, "tool_name", "") or ""),
                text=_short(getattr(part, "content", "")),
                data={"retry": type(part).__name__ == "RetryPromptPart"},
            )
        ]
    if name == "FunctionToolCallEvent":
        part = getattr(event, "part", None)
        return [
            StreamEvent(
                "tool_call",
                name=str(getattr(part, "tool_name", "") or ""),
                args=_short(getattr(part, "args", "")),
            )
        ]
    if name == "FinalResultEvent":
        return []
    if name == "AgentRunResultEvent":
        result = getattr(event, "result", None)
        output = getattr(result, "output", None)
        data = output if isinstance(output, (dict, list, str, int, float, bool, type(None))) else str(output)
        return [StreamEvent("final", data=data)]
    return []


def _short(value: Any, limit: int = 1200) -> str:
    if isinstance(value, str):
        return value[:limit]
    try:
        return json.dumps(value, ensure_ascii=False)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def _classify(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}".lower()
    if "timeout" in text or "timed out" in text:
        return "timeout"
    if "401" in text or "403" in text or "auth" in text or "api key" in text:
        return "auth"
    if "429" in text or "rate" in text:
        return "rate_limit"
    if "connect" in text or "transport" in text or "network" in text:
        return "transport"
    if "validation" in text or "parse" in text:
        return "parse_error"
    if "model" in text and "not found" in text:
        return "unknown_model"
    return "unknown"


_JSON_FENCE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.S)


def extract_json_object(content: str) -> dict[str, Any] | None:
    """Pull one JSON object out of a model answer, fences and prose included."""
    text = (content or "").strip()
    fenced = _JSON_FENCE.search(text)
    if fenced:
        text = fenced.group(1)
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            try:
                value = json.loads(text[start : end + 1])
                return value if isinstance(value, dict) else None
            except json.JSONDecodeError:
                return None
    return None


class _LoopRunner:
    """A private event loop so sync services can await async model calls."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def _ensure(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and self._loop.is_running():
                return self._loop
            loop = asyncio.new_event_loop()
            thread = threading.Thread(
                target=loop.run_forever, name="teamplane-llm-loop", daemon=True
            )
            thread.start()
            self._loop, self._thread = loop, thread
            return loop

    def run(self, coro: Any) -> Any:
        loop = self._ensure()
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        return future.result()


RUNNER = _LoopRunner()


def run_sync(coro: Any) -> Any:
    """Run a coroutine from synchronous code without fighting FastAPI's loop.

    FastAPI runs sync endpoints in a worker thread, so there is usually no
    running loop here; services called from async code go through the private
    loop instead of raising "coroutine was never awaited".
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    return RUNNER.run(coro)

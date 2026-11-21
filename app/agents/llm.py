"""The one model client every service uses.

Two things changed in v0.8.0 and both matter for how the product feels:

* Native tool calling. Agents can now *look things up* (read a task, open a
  source document, inspect a member profile) instead of receiving one flat
  prompt and hoping the relevant facts were in it.
* Streaming. Long answers arrive as they are written, and when the model is a
  reasoning model the thinking is streamed separately from the answer.

The old rule-engine fallbacks are gone on purpose. When no model is available
the caller is told so and a human takes over with the same tools; the system
never pretends to have judged something it did not read.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, Sequence

from pydantic import BaseModel

from app.config import Settings
from app.services.llm_runtime import (
    LLMCallOutcome,
    LLMRuntimeError,
    PydanticAIRuntime,
    StreamEvent,
    extract_json_object,
    run_sync,
)

logger = logging.getLogger(__name__)

__all__ = ["LLMClient", "LLMCallOutcome", "LLMRuntimeError", "StreamEvent", "extract_json_object"]


class LLMClient:
    """OpenAI-compatible client with native tools, streaming and honest failures."""

    def __init__(self, settings: Settings, *, model_override: str | None = None):
        self.settings = settings
        self._override = model_override
        self._runtime: PydanticAIRuntime | None = None
        # Tests swap in a plain JSON stub that cannot call tools. Setting this
        # to True keeps the prompted JSON path so the stub stays authoritative.
        self._prompted_only = settings.llm_output_mode == "prompted"
        if settings.llm_api_key:
            self._runtime = PydanticAIRuntime(settings)

    def reload_runtime(self) -> None:
        """设置页保存后原地重建运行时：只换了网关/Key/模型，不重启进程。

        各个服务持有的都是同一个 LLMClient 实例，所以重建之后所有 agent 立刻
        使用新配置；没有 Key 时运行时为 None，调用方会走「没有模型」的诚实分支。
        """
        self._prompted_only = self.settings.llm_output_mode == "prompted"
        self._runtime = PydanticAIRuntime(self.settings) if self.settings.llm_api_key else None

    # ------------------------------------------------------------------ status
    @property
    def enabled(self) -> bool:
        return self._runtime is not None

    @property
    def supports_native_tools(self) -> bool:
        """True when the configured endpoint can actually call tools."""
        return self._runtime is not None and not self._prompted_only

    def force_prompted_mode(self, enabled: bool = True) -> None:
        """Test seam: route agents through prompted JSON instead of native tools."""
        self._prompted_only = enabled

    @property
    def model_name(self) -> str:
        return self._override or self.settings.llm_model

    def with_model(self, name: str) -> "LLMClient":
        return LLMClient(self.settings, model_override=name)

    # ------------------------------------------------------------------ agents
    def run_agent(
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
        if self._runtime is None:
            raise LLMRuntimeError("not_configured", "当前未配置可用模型")
        return run_sync(
            self._runtime.run(
                system=system,
                user=user,
                output_type=output_type,
                tools=tools,
                deps=deps,
                deps_type=deps_type,
                temperature=temperature,
                request_limit=request_limit,
                model_name=model_name or self._override,
                message_history=message_history,
            )
        )

    async def arun_agent(self, **kwargs: Any) -> Any:
        if self._runtime is None:
            raise LLMRuntimeError("not_configured", "当前未配置可用模型")
        kwargs.setdefault("model_name", self._override)
        return await self._runtime.run(**kwargs)

    def stream(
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
    ):
        """Async iterator of StreamEvent. Await it from an async route."""
        if self._runtime is None:
            async def _empty():
                yield StreamEvent("error", text="当前未配置可用模型", data={"kind": "not_configured"})
            return _empty()
        return self._runtime.stream(
            system=system,
            user=user,
            output_type=output_type,
            tools=tools,
            deps=deps,
            deps_type=deps_type,
            temperature=temperature,
            request_limit=request_limit,
            model_name=model_name or self._override,
            message_history=message_history,
            show_thinking=show_thinking,
        )

    # -------------------------------------------------------------- structured
    def structured(
        self,
        *,
        system: str,
        user: str,
        output_type: type[BaseModel],
        request_limit: int = 8,
        temperature: float = 0.1,
        model_name: str | None = None,
    ) -> BaseModel:
        if self._runtime is None:
            raise LLMRuntimeError("not_configured", "当前未配置可用模型")
        return run_sync(
            self._runtime.structured(
                system=system,
                user=user,
                output_type=output_type,
                request_limit=request_limit,
                temperature=temperature,
                model_name=model_name or self._override,
            )
        )

    def structured_result(self, **kwargs: Any) -> LLMCallOutcome:
        try:
            return LLMCallOutcome(ok=True, value=self.structured(**kwargs))
        except LLMRuntimeError as exc:
            return LLMCallOutcome(ok=False, error_kind=exc.kind, error_message=exc.message)
        except Exception as exc:  # pragma: no cover - external service path
            logger.warning("structured call failed: %s", exc)
            return LLMCallOutcome(ok=False, error_kind="unknown", error_message=str(exc)[:400])

    def json_result(
        self, *, system: str, user: str, schema_hint: dict[str, Any] | None = None
    ) -> LLMCallOutcome:
        if self._runtime is None:
            return LLMCallOutcome(ok=False, error_kind="not_configured", error_message="当前未配置可用模型")
        try:
            value = run_sync(
                self._runtime.json(system=system, user=user, schema_hint=schema_hint)
            )
            return LLMCallOutcome(ok=True, value=value)
        except LLMRuntimeError as exc:
            return LLMCallOutcome(ok=False, error_kind=exc.kind, error_message=exc.message)
        except Exception as exc:  # pragma: no cover - external service path
            logger.warning("json call failed: %s", exc)
            return LLMCallOutcome(ok=False, error_kind="unknown", error_message=str(exc)[:400])

    def json(
        self, *, system: str, user: str, schema_hint: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        outcome = self.json_result(system=system, user=user, schema_hint=schema_hint)
        return outcome.value if outcome.ok else None

    def text(self, *, system: str, user: str) -> str | None:
        if self._runtime is None:
            return None
        try:
            return run_sync(self._runtime.text(system=system, user=user))
        except (LLMRuntimeError, Exception) as exc:  # noqa: B014 - explicit degradation
            logger.warning("text call failed: %s", exc)
            return None

    def vision(self, *, system: str, prompt: str, image_paths: Sequence[str]) -> LLMCallOutcome:
        if self._runtime is None:
            return LLMCallOutcome(ok=False, error_kind="not_configured", error_message="当前未配置可用模型")
        try:
            return LLMCallOutcome(
                ok=True, value=run_sync(self._runtime.vision(system=system, prompt=prompt, image_paths=image_paths))
            )
        except LLMRuntimeError as exc:
            return LLMCallOutcome(ok=False, error_kind=exc.kind, error_message=exc.message)
        except Exception as exc:  # pragma: no cover
            return LLMCallOutcome(ok=False, error_kind="unknown", error_message=str(exc)[:400])

    # --------------------------------------------------------------- test seam
    def use_model(self, model: Any) -> None:
        """Swap in a fake model for tests (see tests/test_pydantic_ai_tools.py)."""
        if self._runtime is None:
            self._runtime = PydanticAIRuntime(self.settings)
        self._runtime._primary = model  # noqa: SLF001 - deliberate test seam
        self._runtime._fallback = None


def extract_json(content: str) -> dict[str, Any] | None:
    """Backwards-compatible alias."""
    return extract_json_object(content)

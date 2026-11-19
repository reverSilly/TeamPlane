from __future__ import annotations

import logging
from typing import Any, Callable, Sequence, TypeVar

from app.config import Settings
from app.services.llm_runtime import (
    LLMCallOutcome,
    LLMRuntimeError,
    PydanticAIRuntime,
    extract_json_object,
)

logger = logging.getLogger(__name__)
T = TypeVar("T")


class LLMClient:
    """Unified internal LLM facade backed by PydanticAIRuntime.

    Exposes:
    - `.run_agent(...)` / `.structured(...)`: native Pydantic AI multi-turn tool-calling
      and strongly-typed Pydantic output loops.
    - `.json_result(...)`: typed outcome wrapper separating failures from empty results.
    - `.enabled`, `.json()`, `.text()`: backwards-compatible hooks for tests/stubs.
    """

    def __init__(self, settings: Settings, *, model_override: Any = None):
        self.settings = settings
        self._runtime: PydanticAIRuntime | None = None
        self._client: Any = None
        if model_override is not None or settings.llm_api_key:
            try:
                self._runtime = PydanticAIRuntime(settings, model_override=model_override)
                self._client = self._runtime
            except Exception as exc:  # pragma: no cover - optional runtime init guard
                logger.warning("Failed to initialize PydanticAIRuntime: %s", exc)
                self._runtime = None
                self._client = None

    @property
    def enabled(self) -> bool:
        return self._client is not None

    @property
    def supports_native_tools(self) -> bool:
        """True when backed by an active PydanticAIRuntime (not a legacy dict stub)."""
        return self._runtime is not None and self._client is self._runtime

    def run_agent(
        self,
        *,
        system: str,
        user: str,
        output_type: type[T],
        tools: Sequence[Callable[..., Any]] | None = None,
        temperature: float = 0.1,
        request_limit: int = 12,
    ) -> LLMCallOutcome[T]:
        if not self.supports_native_tools or self._runtime is None:
            return LLMCallOutcome(
                ok=False,
                error_kind="disabled",
                error_message="Native Pydantic AI runtime is not enabled",
            )
        try:
            value = self._runtime.run_agent(
                system=system,
                user=user,
                output_type=output_type,
                tools=tools,
                temperature=temperature,
                request_limit=request_limit,
            )
            return LLMCallOutcome(ok=True, value=value)
        except LLMRuntimeError as exc:
            logger.warning("LLM agent call failed (%s): %s", exc.kind, exc.message)
            return LLMCallOutcome(
                ok=False,
                error_kind=exc.kind,
                error_message=exc.message,
            )

    def structured(
        self,
        *,
        system: str,
        user: str,
        output_type: type[T],
        temperature: float = 0.1,
        request_limit: int = 8,
    ) -> LLMCallOutcome[T]:
        return self.run_agent(
            system=system,
            user=user,
            output_type=output_type,
            tools=None,
            temperature=temperature,
            request_limit=request_limit,
        )

    def json_result(
        self,
        *,
        system: str,
        user: str,
        schema_hint: dict[str, Any] | None = None,
    ) -> LLMCallOutcome[dict[str, Any]]:
        """Explicitly distinguish call/parse failures from valid empty payloads."""
        if not self.enabled:
            return LLMCallOutcome(
                ok=False,
                error_kind="disabled",
                error_message="LLM is not configured",
            )
        try:
            data = self.json(system=system, user=user, schema_hint=schema_hint)
        except LLMRuntimeError as exc:
            return LLMCallOutcome(
                ok=False,
                error_kind=exc.kind,
                error_message=exc.message,
            )
        except Exception as exc:
            return LLMCallOutcome(
                ok=False,
                error_kind="model_error",
                error_message=str(exc),
            )
        if data is None:
            return LLMCallOutcome(
                ok=False,
                error_kind="empty_or_invalid",
                error_message="Model returned no valid JSON object",
            )
        return LLMCallOutcome(ok=True, value=data)

    def json(
        self,
        *,
        system: str,
        user: str,
        schema_hint: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not self.enabled or self._runtime is None:
            return None
        try:
            return self._runtime.run_json(
                system=system,
                user=user,
                schema_hint=schema_hint,
            )
        except LLMRuntimeError as exc:
            logger.warning("LLM JSON call failed (%s): %s", exc.kind, exc.message)
            return None

    def text(self, *, system: str, user: str) -> str | None:
        if not self.enabled or self._runtime is None:
            return None
        try:
            return self._runtime.run_text(system=system, user=user)
        except LLMRuntimeError as exc:
            logger.warning("LLM text call failed (%s): %s", exc.kind, exc.message)
            return None


_extract_json = extract_json_object

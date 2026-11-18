from __future__ import annotations

import json
import logging
import re
from typing import Any

from openai import OpenAI

from app.config import Settings

logger = logging.getLogger(__name__)


class LLMClient:
    """Thin OpenAI-compatible client.

    TeamPlane treats the model as an optional reasoning component, not as the
    source of truth. All state transitions still go through deterministic
    services, and every method has an offline fallback.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self._client: OpenAI | None = None
        if settings.llm_api_key:
            self._client = OpenAI(
                api_key=settings.llm_api_key,
                base_url=settings.llm_base_url,
                timeout=settings.llm_timeout_seconds,
            )

    @property
    def enabled(self) -> bool:
        return self._client is not None

    def json(
        self,
        *,
        system: str,
        user: str,
        schema_hint: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not self._client:
            return None
        instruction = system
        if schema_hint:
            instruction += (
                "\n只输出一个合法 JSON 对象，不要 Markdown 代码围栏。"
                f"\n期望结构：{json.dumps(schema_hint, ensure_ascii=False)}"
            )
        try:
            response = self._client.chat.completions.create(
                model=self.settings.llm_model,
                temperature=0.1,
                messages=[
                    {"role": "system", "content": instruction},
                    {"role": "user", "content": user},
                ],
            )
            content = response.choices[0].message.content or ""
            return _extract_json(content)
        except Exception as exc:  # pragma: no cover - external service path
            logger.warning("LLM JSON call failed, falling back to rules: %s", exc)
            return None

    def text(self, *, system: str, user: str) -> str | None:
        if not self._client:
            return None
        try:
            response = self._client.chat.completions.create(
                model=self.settings.llm_model,
                temperature=0.3,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            )
            return (response.choices[0].message.content or "").strip() or None
        except Exception as exc:  # pragma: no cover - external service path
            logger.warning("LLM text call failed, falling back to rules: %s", exc)
            return None


def _extract_json(content: str) -> dict[str, Any] | None:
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

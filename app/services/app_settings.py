"""设置中心：把「只读的环境变量」变成「可以在页面里改的配置」。

为什么需要这一层：模型的网关、模型 id、Key 以前只能写在 .env 里，改一次要
重启服务；网页上的偏好（时区、是否默认展示思考过程、是否流式）根本没有降落
点。这里把覆盖值存进 app_settings 表，启动时套用到 Settings 上，保存后立刻
重建模型运行时，所以「改完即生效、重启也还在」。

两条边界：
* 存的是「覆盖值」，不是完整配置。删掉一行就回到 .env / 默认值。
* Key 只回显末四位，而且是只写字段：留空表示保留原值，显式传 null 才清空。
"""

from __future__ import annotations

import json
from typing import Any

from app.utils import iso

# 模型路由：可以改的字段。留空/缺省 = 不改。
MODEL_FIELDS = (
    "llm_base_url",
    "llm_model",
    "llm_fallback_base_url",
    "llm_fallback_model",
    "llm_reasoning_model",
    "llm_vision_model",
)
SECRET_FIELDS = ("llm_api_key", "llm_fallback_api_key")
# 网页偏好：写进同一个表，但套用方式不同（不触发模型重建）。
GENERAL_FIELDS = ("display_timezone", "llm_show_reasoning", "llm_stream")

ALL_FIELDS = MODEL_FIELDS + SECRET_FIELDS + GENERAL_FIELDS


def _mask(secret: str | None) -> str:
    if not secret:
        return ""
    tail = secret[-4:] if len(secret) > 4 else ""
    return f"…{tail}" if tail else "已设置"


class AppSettingsService:
    """Page-editable overrides for model routing and web preferences."""

    def __init__(self, repo, settings, llm=None):
        self.repo = repo
        self.settings = settings
        self.llm = llm
        # .env / 默认值的快照：每次 apply 先回到这里，再叠加库里的覆盖值。
        # 这样「删掉一条覆盖」真的回到原值，而不是把空串写进运行中的配置。
        self._env = {key: getattr(settings, key, None) for key in ALL_FIELDS}

    # ------------------------------------------------------------------ storage
    def raw(self) -> dict[str, Any]:
        rows = self.repo._all("SELECT key, value_json FROM app_settings ORDER BY key")
        out: dict[str, Any] = {}
        for row in rows:
            # repository._decode 已经把 *_json 列解成去掉后缀的键（value_json → value），
            # 所以优先用已经解好的值；没有的话再自己解一次原始列。
            if "value" in row.keys():
                value = row["value"]
            else:
                try:
                    value = json.loads(row["value_json"])
                except (TypeError, ValueError):
                    continue
            if value is not None:
                out[row["key"]] = value
        return out

    def _store(self, values: dict[str, Any]) -> None:
        now = iso()
        with self.repo.database.connect() as connection:
            for key, value in values.items():
                if value is None:
                    connection.execute("DELETE FROM app_settings WHERE key = ?", (key,))
                    continue
                # 值和 .env 原值一样时不落库：界面就显示「跟随默认」，
                # 也不会出现「明明没改却写着有本地覆盖」。
                if key in self._env and self._env[key] == value:
                    connection.execute("DELETE FROM app_settings WHERE key = ?", (key,))
                    continue
                connection.execute(
                    "INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, "
                    "updated_at = excluded.updated_at",
                    (key, json.dumps(value, ensure_ascii=False), now),
                )

    # -------------------------------------------------------------------- apply
    def apply(self) -> dict[str, Any]:
        """Overlay stored values onto Settings (boot + 每次保存后重放一次)。"""
        for key, value in self._env.items():
            try:
                setattr(self.settings, key, value)
            except (TypeError, ValueError):
                continue
        applied = self.raw()
        for key, value in applied.items():
            if key in ALL_FIELDS and value is not None:
                try:
                    setattr(self.settings, key, value)
                except (TypeError, ValueError):
                    continue
        return applied

    def attach(self, llm) -> None:
        self.llm = llm

    def _rebuild(self) -> None:
        reloader = getattr(self.llm, "reload_runtime", None)
        if callable(reloader):
            reloader()

    # --------------------------------------------------------------------- read
    def model_view(self) -> dict[str, Any]:
        settings = self.settings
        stored = self.raw()
        return {
            "base_url": settings.llm_base_url,
            "model": settings.llm_model,
            "key_set": bool(settings.llm_api_key),
            "key_hint": _mask(settings.llm_api_key),
            "fallback": {
                "base_url": settings.llm_fallback_base_url or "",
                "model": settings.llm_fallback_model or "",
                "key_set": bool(settings.llm_fallback_api_key),
                "key_hint": _mask(settings.llm_fallback_api_key),
            },
            "reasoning_model": settings.reasoning_model,
            "vision_model": settings.vision_model,
            "gateway": "sjtu" if settings.is_sjtu_gateway else "custom",
            "enabled": bool(settings.llm_api_key),
            "overridden": sorted(k for k in stored if k in MODEL_FIELDS + SECRET_FIELDS),
        }

    def general_view(self) -> dict[str, Any]:
        settings = self.settings
        stored = self.raw()
        return {
            "display_timezone": getattr(settings, "display_timezone", "Asia/Shanghai"),
            "show_reasoning": bool(getattr(settings, "llm_show_reasoning", True)),
            "stream": bool(getattr(settings, "llm_stream", True)),
            "timezones": [
                "Asia/Shanghai",
                "Asia/Hong_Kong",
                "Asia/Tokyo",
                "Europe/London",
                "America/New_York",
                "UTC",
            ],
            "overridden": sorted(k for k in stored if k in GENERAL_FIELDS),
        }

    def view(self) -> dict[str, Any]:
        return {"model": self.model_view(), "general": self.general_view()}

    # -------------------------------------------------------------------- write
    def save_model(self, payload: dict[str, Any]) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for key in MODEL_FIELDS:
            if key not in payload:
                continue
            raw = payload.get(key)
            if raw is None:
                continue
            text = str(raw).strip()
            if key == "llm_base_url" and text and not text.startswith(("http://", "https://")):
                raise ValueError("网关地址必须以 http:// 或 https:// 开头")
            if key == "llm_model" and not text:
                raise ValueError("模型 id 不能为空")
            values[key] = "" if not text else text
        for key in SECRET_FIELDS:
            if key not in payload:
                continue
            raw = payload.get(key)
            if raw is None:  # 显式清空
                values[key] = ""
            else:
                text = str(raw).strip()
                if text:
                    values[key] = text
        if values:
            self._store(values)
            self.apply()
            self._rebuild()
        return self.model_view()

    def save_general(self, payload: dict[str, Any]) -> dict[str, Any]:
        # 对外返回的是 show_reasoning/stream 这类短名，写回时也接受它们。
        for alias, field in (("show_reasoning", "llm_show_reasoning"), ("stream", "llm_stream")):
            if alias in payload and field not in payload:
                payload = {**payload, field: payload[alias]}
        values: dict[str, Any] = {}
        for key in GENERAL_FIELDS:
            if key not in payload:
                continue
            raw = payload.get(key)
            if key in ("llm_show_reasoning", "llm_stream"):
                values[key] = bool(raw)
            else:
                text = str(raw or "").strip()
                if text:
                    values[key] = text
        if values:
            self._store(values)
            self.apply()
        return self.general_view()

    # --------------------------------------------------------------------- test
    def test_model(self) -> dict[str, Any]:
        if not getattr(self.settings, "llm_api_key", ""):
            return {
                "ok": False,
                "error": "当前没有可用的 API Key，先在上面填一个再测。",
                "model": self.settings.llm_model,
                "base_url": self.settings.llm_base_url,
            }
        if self.llm is None:
            return {"ok": False, "error": "模型客户端还没接上", "model": self.settings.llm_model}
        try:
            answer = self.llm.run_agent(
                system="你是连通性测试助手，只回一个词。",
                user="请只回答：通",
                output_type=str,
                temperature=0.0,
                request_limit=1,
            )
        except Exception as exc:  # noqa: BLE001 - 这里就是要把错误原文给用户看
            return {
                "ok": False,
                "error": str(exc)[:600],
                "model": self.settings.llm_model,
                "base_url": self.settings.llm_base_url,
            }
        # run_agent 返回的是 AgentRunResult，真正的话在 .output 里。
        value = getattr(answer, "output", answer)
        text = str(value or "").strip()
        return {
            "ok": True,
            "sample": text[:80],
            "model": self.settings.llm_model,
            "base_url": self.settings.llm_base_url,
        }

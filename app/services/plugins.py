"""Plugins: the outbound side of TeamPlane, declared instead of hard-coded.

Before v0.8.0 the intervention agent shipped its message through a fixed list
constructed inside `InterventionAgent.__init__`: the web inbox plus every
webhook in settings. That meant "add a delivery channel" was a code change.

A plugin here is a named channel with a config blob. The dispatcher asks the
registry for enabled channel plugins and forwards the intervention to each one,
so adding a channel (a WeCom bot, a mail bridge, a local ntfy topic) is a row in
the settings panel, not a patch. The builtin web inbox stays always-on because
it is the one channel that cannot fail.

The plugin row also carries `status`/`last_error` so the panel can show the
truth about the last dispatch attempt instead of pretending every send worked.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.repository import Repository
from app.utils import iso, utcnow

BUILTIN_PLUGINS: list[dict[str, Any]] = [
    {
        "name": "web_inbox",
        "kind": "channel",
        "label": "站内收件箱",
        "description": "干预消息落在成员自己的收件箱里，永远可用，不可关闭。",
        "config": {},
        "builtin": True,
    },
    {
        "name": "webhook",
        "kind": "channel",
        "label": "Webhook 推送",
        "description": "把成员干预 POST 到 https 地址，按成员名填 endpoint。",
        "config": {"endpoints": {}},
        "builtin": True,
    },
]

# Never allow the always-on inbox to be switched off by a stray API call.
ALWAYS_ON = ("web_inbox",)


class ChannelPlugin:
    """One dispatchable channel, built from a plugin row."""

    def __init__(self, name: str, label: str, config: dict[str, Any]):
        self.name = name
        self.label = label
        self.config = config or {}

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "label": self.label, "config": self._safe_config()}

    def _safe_config(self) -> dict[str, Any]:
        return dict(self.config)

    def deliver(self, intervention: dict[str, Any], member: dict[str, Any] | None) -> bool:
        raise NotImplementedError


class WebhookPlugin(ChannelPlugin):
    def __init__(self, label: str, config: dict[str, Any], timeout: float = 5.0):
        super().__init__("webhook", label, config)
        self.timeout = timeout

    def deliver(self, intervention: dict[str, Any], member: dict[str, Any] | None) -> bool:
        if not member:
            return False
        endpoints = self.config.get("endpoints") or {}
        url = endpoints.get(member.get("name") or "") or endpoints.get(member.get("id") or "")
        if not url or not str(url).startswith("https://"):
            return False
        try:
            response = httpx.post(
                url,
                json={
                    "event": "intervention.delivered",
                    "intervention_id": intervention.get("id"),
                    "member_id": member.get("id"),
                    "channel": self.name,
                },
                timeout=self.timeout,
            )
        except Exception:  # pragma: no cover - network path
            return False
        return 200 <= response.status_code < 300


class PluginService:
    """Catalogue + executor for outbound plugin channels."""

    def __init__(self, repository: Repository):
        self.repo = repository

    # ------------------------------------------------------------- catalogue
    def ensure_builtin(self) -> None:
        for spec in BUILTIN_PLUGINS:
            if self.repo.plugin_by_name(spec["name"]) is not None:
                continue
            self.repo.add_plugin(
                name=spec["name"],
                kind=spec["kind"],
                label=spec["label"],
                description=spec["description"],
                enabled=True,
                config=spec["config"],
                builtin=True,
            )

    def list(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        return [self._view(row) for row in self.repo.list_plugins(enabled_only=enabled_only)]

    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValueError("插件需要一个名字")
        if self.repo.plugin_by_name(name) is not None:
            raise ValueError(f"插件名已存在：{name}")
        row = self.repo.add_plugin(
            name=name,
            kind=str(payload.get("kind") or "channel"),
            label=str(payload.get("label") or name),
            description=str(payload.get("description") or ""),
            enabled=bool(payload.get("enabled", True)),
            config=payload.get("config") or {},
            builtin=False,
        )
        return self._view(row)

    def update(self, plugin_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        row = self.repo.require_plugin(plugin_id)
        if row["name"] in ALWAYS_ON and payload.get("enabled") is False:
            raise PermissionError("站内收件箱是保底通道，不能停用")
        fields = {
            key: payload[key]
            for key in ("label", "description", "enabled", "status", "last_error")
            if key in payload and payload[key] is not None
        }
        if "config" in payload and payload["config"] is not None:
            fields["config_json"] = payload["config"]
        return self._view(self.repo.update_plugin(plugin_id, **fields))

    def delete(self, plugin_id: str) -> None:
        row = self.repo.require_plugin(plugin_id)
        if row.get("builtin"):
            raise PermissionError("内置插件不能删除，可以停用")
        self.repo.delete_plugin(plugin_id)

    def test(self, plugin_id: str, *, member_id: str | None = None) -> dict[str, Any]:
        """Send a probe through one plugin and record the outcome on the row."""
        row = self.repo.require_plugin(plugin_id)
        channel = self._build(row)
        member = None
        if member_id:
            member = self.repo.require_member(member_id)
            member = {"id": member["id"], "name": member["name"]}
        ok = False
        error = ""
        if row["name"] == "web_inbox":
            ok = True
        elif channel is None:
            error = "插件配置不完整或类型不支持投递"
        else:
            try:
                ok = bool(channel.deliver({"id": "probe", "content": "连通性测试"}, member))
                if not ok:
                    error = "投递失败（endpoint 为空或非 https，或对端拒绝）"
            except Exception as exc:  # pragma: no cover - network path
                error = str(exc)[:300]
        self.repo.update_plugin(
            plugin_id,
            status="ok" if ok else "error",
            last_error="" if ok else error,
        )
        return {"ok": ok, "error": error, "checked_at": iso(utcnow())}

    # ------------------------------------------------------------- dispatch
    def channels(self) -> list[ChannelPlugin]:
        """Enabled, deliverable channel plugins (the busy inbox is not one of them)."""
        out: list[ChannelPlugin] = []
        for row in self.repo.list_plugins(enabled_only=True):
            if row.get("kind") != "channel":
                continue
            channel = self._build(row)
            if channel is not None:
                out.append(channel)
        return out

    def _build(self, row: dict[str, Any]) -> ChannelPlugin | None:
        config = row.get("config") or {}
        if isinstance(config, str):
            try:
                config = json.loads(config)
            except ValueError:
                config = {}
        if row["name"] == "webhook":
            return WebhookPlugin(row.get("label") or "Webhook", config)
        return None

    @staticmethod
    def _view(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "kind": row.get("kind", "channel"),
            "label": row.get("label") or row["name"],
            "description": row.get("description", ""),
            "enabled": bool(row.get("enabled")),
            "config": row.get("config") or {},
            "status": row.get("status") or "unknown",
            "last_error": row.get("last_error") or "",
            "builtin": bool(row.get("builtin")),
            "always_on": row["name"] in ALWAYS_ON,
        }

from __future__ import annotations

import logging
from typing import Any, Protocol

import httpx

logger = logging.getLogger(__name__)


class MessageChannel(Protocol):
    """Pluggable delivery channel for member/leader interventions."""

    name: str

    def deliver(self, intervention: dict[str, Any], member: dict[str, Any] | None) -> bool: ...


class WebInboxChannel:
    """Default channel: persisted in SQLite and readable via Web UI and MCP pull."""

    name = "web_inbox"

    def deliver(self, intervention: dict[str, Any], member: dict[str, Any] | None) -> bool:
        return True


class WebhookChannel:
    """Optional push notification for external user agents (event-only, no full body)."""

    name = "webhook"

    def __init__(self, endpoints: dict[str, str], timeout: float = 5.0):
        self.endpoints = endpoints
        self.timeout = timeout

    def deliver(self, intervention, member) -> bool:
        target = self.endpoints.get(member["id"]) if member else None
        if not target or not target.startswith("https://") or intervention["audience"] != "member":
            return False
        try:
            httpx.post(
                target,
                json={
                    "event": "intervention.created",
                    "intervention_id": intervention["id"],
                    "member_id": member["id"],
                    "channel": intervention["channel"],
                },
                timeout=self.timeout, follow_redirects=False,
            ).raise_for_status()
            return True
        except Exception as exc:  # pragma: no cover - external webhook path
            logger.warning("Webhook delivery failed for %s (%s)", member["id"], type(exc).__name__)
            return False


class ChannelDispatcher:
    def __init__(self, channels: list[MessageChannel] | None = None):
        self.channels: list[MessageChannel] = channels or [WebInboxChannel()]

    def dispatch(self, intervention: dict[str, Any], member: dict[str, Any] | None) -> list[str]:
        delivered: list[str] = []
        for channel in self.channels:
            if channel.deliver(intervention, member):
                delivered.append(channel.name)
        return delivered

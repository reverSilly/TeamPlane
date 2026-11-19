from __future__ import annotations

# Interventions that may be shown to the whole team are deliberately disabled
# in the MVP. Public comparison creates shame and destroys signal quality.
ALLOWED_CHANNELS = {"private", "leader_inbox"}
ALLOWED_AUDIENCES = {"member", "leader"}

MEMBER_TONE_GATE_SYSTEM = """你在审核一条即将发给小组成员的私信。

要求：
1. 不能包含指责、居高临下、或对成员态度/能力的评价；
2. 语气必须柔性，先提供具体帮助或低门槛台阶，再约一个很小的下一步。

只返回 JSON：{"pass": true|false, "reason": "不超过40字"}"""


def assert_allowed_route(audience: str, channel: str) -> None:
    if audience not in ALLOWED_AUDIENCES or channel not in ALLOWED_CHANNELS:
        raise ValueError("communication policy violation: unsupported audience/channel")


def disclosure_for_member(*, reason: str, shared_fields: list[str]) -> dict[str, object]:
    """Record exactly what the leader can see; this object is member-visible."""

    return {
        "member_visible": True,
        "shared_with_leader": shared_fields,
        "private_content_shared": False,
        "reason": reason,
        "policy": "private-first; no public ranking; evidence is not intent",
    }

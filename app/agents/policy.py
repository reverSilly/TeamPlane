from __future__ import annotations

import re

FORBIDDEN_PHRASES = [
    "划水",
    "拖延",
    "大家都等你",
    "怎么还没交",
    "不负责任",
    "态度有问题",
    "拖后腿",
    "偷懒",
]

# Interventions that may be shown to the whole team are deliberately disabled
# in the MVP. Public comparison creates shame and destroys signal quality.
ALLOWED_CHANNELS = {"private", "leader_inbox"}
ALLOWED_AUDIENCES = {"member", "leader"}


def assert_safe_message(message: str) -> None:
    lowered = message.lower()
    for phrase in FORBIDDEN_PHRASES:
        if phrase.lower() in lowered:
            raise ValueError(f"communication policy violation: forbidden phrase {phrase!r}")
    if re.search(r"(排名|倒数|绩效)\s*[:：]", message):
        raise ValueError("communication policy violation: public ranking language")


def disclosure_for_member(*, reason: str, shared_fields: list[str]) -> dict[str, object]:
    """Record exactly what the leader can see; this object is member-visible."""

    return {
        "member_visible": True,
        "shared_with_leader": shared_fields,
        "private_content_shared": False,
        "reason": reason,
        "policy": "private-first; no public ranking; evidence is not intent",
    }

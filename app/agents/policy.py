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

# Phrases that judge a person's effort, character, or reliability rather than
# describing an observable artifact or dependency fact. Blocked in both member
# and leader-facing messages.
PERSON_JUDGEMENT_PHRASES = [
    "投入不足",
    "不靠谱",
    "能力不足",
    "态度不端正",
    "不够认真",
    "不积极",
    "摸鱼",
    "敷衍了事",
]

# Interventions that may be shown to the whole team are deliberately disabled
# in the MVP. Public comparison creates shame and destroys signal quality.
ALLOWED_CHANNELS = {"private", "leader_inbox"}
ALLOWED_AUDIENCES = {"member", "leader"}


def assert_no_person_judgement(message: str) -> None:
    lowered = message.lower()
    for phrase in [*FORBIDDEN_PHRASES, *PERSON_JUDGEMENT_PHRASES]:
        if phrase.lower() in lowered:
            raise ValueError(f"communication policy violation: person-judgement phrase {phrase!r}")
    if re.search(r"(排名|倒数|绩效)\s*[:：]", message):
        raise ValueError("communication policy violation: public ranking language")


def assert_safe_message(message: str) -> None:
    assert_no_person_judgement(message)


def disclosure_for_member(*, reason: str, shared_fields: list[str]) -> dict[str, object]:
    """Record exactly what the leader can see; this object is member-visible."""

    return {
        "member_visible": True,
        "shared_with_leader": shared_fields,
        "private_content_shared": False,
        "reason": reason,
        "policy": "private-first; no public ranking; evidence is not intent",
    }

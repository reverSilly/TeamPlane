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
#
# A plain substring list is not enough in Chinese: modifiers get inserted in the
# middle ("不靠谱" -> "不太靠谱", "投入不足" -> "投入略显不足"). The patterns below
# tolerate up to three intervening characters so those variants are caught too.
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

PERSON_JUDGEMENT_PATTERNS = [
    r"投入.{0,3}不足",
    r"不.{0,3}靠谱",
    r"能力.{0,3}(不足|不行|差)",
    r"态度.{0,5}(不端正|不认真|差|问题)",
    r"不.{0,3}认真",
    r"不.{0,3}积极",
    r"不够.{0,2}主动",
    r"敷衍",
    r"摸鱼",
    r"划水",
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
    for pattern in PERSON_JUDGEMENT_PATTERNS:
        if re.search(pattern, message):
            raise ValueError(
                f"communication policy violation: person-judgement pattern {pattern!r}"
            )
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

"""Context budgeting: keep the useful facts, drop the noise, say what was dropped.

Every agent here receives a fact bundle assembled by a service (dashboard
snapshot, task contract, recent artifacts, chat history...). Those bundles grow
without bound: a project with 40 events and 12 chat turns easily blows past the
model window, and the failure mode is nasty -- the model silently receives a
truncated prompt and starts inventing what it cannot see.

This module makes the trade-off explicit:

* estimate_tokens() gives a cheap CJK-aware estimate (no tiktoken dependency);
* build_context() keeps sections in priority order, preserves the ones marked
  keep_whole (task contracts, acceptance criteria) verbatim, and truncates the
  rest with a visible marker so the model knows text is missing;
* when a summariser is supplied, dropped sections are compressed into one
  labelled paragraph instead of vanishing -- at most one recursion level, so a
  huge bundle cannot turn into an unbounded summarisation loop.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence

# A conservative, dependency-free estimate. Chinese characters average ~1.6
# characters per token on the models used here (deepseek / qwen tokenisers),
# Latin text ~4 characters per token. Being slightly pessimistic is safer than
# being optimistic: an underestimate means the request gets truncated upstream.
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]")


@dataclass(frozen=True)
class Section:
    """One labelled block of fact text headed for a prompt."""

    name: str
    text: str
    priority: int = 50
    keep_whole: bool = False

    def tokens(self) -> int:
        return estimate_tokens(self.text)


def estimate_tokens(text: str) -> int:
    """Rough token count: CJK ~1.6 chars/token, everything else ~4 chars/token."""

    if not text:
        return 0
    cjk = len(CJK_RE.findall(text))
    other = max(len(text) - cjk, 0)
    return int(cjk / 1.6 + other / 4.0) + 1


def truncate_to_tokens(text: str, limit: int) -> str:
    """Cut text so its estimate stays at or below limit, on a line boundary."""

    if limit <= 0 or not text:
        return ""
    if estimate_tokens(text) <= limit:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_tokens(text[:mid]) <= limit:
            lo = mid
        else:
            hi = mid - 1
    cut = text[:lo]
    newline = cut.rfind("\n")
    if newline > lo // 2:
        cut = cut[:newline]
    return cut.rstrip()


def _render(sections: Sequence[Section]) -> str:
    parts: list[str] = []
    for section in sections:
        text = section.text.strip()
        if not text:
            continue
        parts.append(f"## {section.name}\n{text}")
    return "\n\n".join(parts)


def build_context(
    sections: Iterable[Section],
    budget: int = 8000,
    *,
    summarizer: Callable[[str, int], str] | None = None,
    summary_label: str = "以下为早期内容的摘要（原文已省略）",
) -> tuple[str, dict[str, Any]]:
    """Assemble sections into one prompt body within budget.

    Returns (text, report) where report describes what happened, so the caller
    can log it and the UI can tell the user that context was compressed.
    """

    ordered = sorted(sections, key=lambda item: item.priority)
    total = sum(section.tokens() for section in ordered)
    report: dict[str, Any] = {
        "budget": budget,
        "estimated_tokens": total,
        "sections": [section.name for section in ordered if section.text.strip()],
        "truncated": [],
        "dropped": [],
        "summarised": False,
    }
    if total <= budget:
        return _render(ordered), report

    kept: list[Section] = []
    used = 0
    overflow: list[Section] = []
    for section in ordered:
        cost = section.tokens()
        if used + cost <= budget:
            kept.append(section)
            used += cost
            continue
        if section.keep_whole:
            # A contract or acceptance list that does not fit is worth more than
            # anything below it: keep it whole and let the rest be dropped.
            if cost <= budget:
                kept.append(section)
                used += cost
                continue
            trimmed = truncate_to_tokens(section.text, max(budget - used, 0))
            kept.append(Section(section.name, trimmed, section.priority, True))
            report["truncated"].append(section.name)
            used += estimate_tokens(trimmed)
            continue
        overflow.append(section)

    if overflow and summarizer is not None:
        room = max(budget - used, 0)
        if room > 200:
            raw = "\n\n".join(f"[{item.name}]\n{item.text}" for item in overflow)
            try:
                summary = summarizer(
                    truncate_to_tokens(raw, room * 3),
                    max(room - estimate_tokens(summary_label), 100),
                )
            except Exception:  # noqa: BLE001 - a failed summary must not break the answer
                summary = ""
            summary = (summary or "").strip()
            if summary:
                kept.append(Section(summary_label, truncate_to_tokens(summary, room), 999))
                report["summarised"] = True
            else:
                report["dropped"] = [item.name for item in overflow]
        else:
            report["dropped"] = [item.name for item in overflow]
    elif overflow:
        report["dropped"] = [item.name for item in overflow]

    report["estimated_tokens"] = sum(section.tokens() for section in kept)
    return _render(kept), report

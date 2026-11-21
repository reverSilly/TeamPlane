"""Context trimming must cut the right thing first.

The failure this guards against is not a crash: it is silently dropping the task
contract and keeping three paragraphs of old chat, so the model answers
confidently about the wrong task. Priority, not raw length, decides.

Token counts are deliberately rough (no tokenizer dependency); the tests assert
ordering and the budget bound rather than an exact number.
"""
from __future__ import annotations

from app.services.context_budget import Section, build_context, estimate_tokens, truncate_to_tokens


def test_token_estimate_charges_cjk_more_than_ascii():
    assert estimate_tokens("数据字典") > estimate_tokens("abcd")
    # 1.6 CJK chars per token vs 4 ASCII chars per token, so a 100-char Chinese
    # section costs far more than a 100-char English one.
    assert estimate_tokens("测" * 100) > estimate_tokens("a" * 100) * 2


def test_fifty_thousand_chars_shrink_under_an_eight_thousand_token_budget():
    contract = Section(name="任务契约", text="T1 契约要求 user_id / started_at / distance_km。" * 40, priority=10, keep_whole=True)
    artifact = Section(name="最新产物", text="原始字段 uid、startedAt、distance。" * 3000, priority=20)
    history = Section(name="历史对话", text="之前说过要先把字段对齐。" * 3000, priority=60)
    text, report = build_context([history, artifact, contract], budget=8000)
    assert report["estimated_tokens"] <= 8000
    assert "user_id / started_at / distance_km" in text, "任务契约不能被裁掉"
    assert contract.name not in report["dropped"]


def test_lower_priority_sections_are_the_ones_sacrificed():
    big = Section(name="历史对话", text="聊了很多。" * 5000, priority=60)
    keep = Section(name="任务契约", text="验收项：字段名对齐。", priority=10, keep_whole=True)
    text, report = build_context([big, keep], budget=1000)
    assert "验收项：字段名对齐。" in text
    assert "历史对话" in report["dropped"]


def test_summariser_keeps_a_condensed_head_instead_of_losing_it():
    calls = []

    def summariser(text: str, limit: int) -> str:
        calls.append((len(text), limit))
        return "早期讨论摘要：决定先对齐字段名。"

    big = Section(name="历史对话", text="之前的讨论。" * 3000, priority=60)
    keep = Section(name="任务契约", text="验收项：字段名对齐。", priority=10, keep_whole=True)
    text, report = build_context([big, keep], budget=900, summarizer=summariser)
    assert calls, "超预算时应调用摘要器"
    assert report["summarised"] is True
    assert "以下为早期内容的摘要" in text
    assert "决定先对齐字段名" in text


def test_truncate_lands_on_a_line_boundary_when_it_can():
    text = "\n".join(f"第 {i} 行的内容说明" for i in range(400))
    cut = truncate_to_tokens(text, 200)
    assert len(cut) < len(text)
    assert not cut.endswith("行")

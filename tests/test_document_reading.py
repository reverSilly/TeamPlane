from __future__ import annotations

import pytest

from app.agents.policy import assert_no_person_judgement


def test_chinese_modifiers_do_not_evade_person_judgement():
    """A substring list misses "不太靠谱" / "投入略显不足". Patterns must catch them."""

    variants = [
        "王博这个人不太靠谱。",
        "陈可这周投入略显不足。",
        "他这段时间不太积极。",
        "这份产出能力有点不足。",
        "感觉态度上有些问题。",
        "这周有点摸鱼。",
    ]
    for text in variants:
        with pytest.raises(ValueError):
            assert_no_person_judgement(text)


def test_artifact_facts_are_still_allowed():
    """Blocking judgements must not block observable statements about work."""

    allowed = [
        "T2 尚未提交符合 C1 契约的 JSON，已影响 T3 联调。",
        "T3 的数据字典还缺异常值处理说明，下游无法复现。",
        "T1 的产物已于昨晚更新到 v3，字段名已与契约对齐。",
    ]
    for text in allowed:
        assert_no_person_judgement(text)


def test_docx_body_is_read_through_markitdown(blank_client, tmp_path):
    """P0: teammates hand in .docx, not .md. The checker must be able to read it."""

    pytest.importorskip("markitdown")
    docx = pytest.importorskip("docx")

    path = tmp_path / "deliverable.docx"
    document = docx.Document()
    document.add_paragraph("字段契约：user_id / started_at / distance_km")
    document.add_paragraph("异常值按三倍标准差剔除，剔除后剩余 4821 条记录。")
    document.save(str(path))

    auditor = blank_client.app_context.workflow.auditor
    text, note = auditor._read_content(
        {"content_path": str(path), "external_uri": None, "filename": path.name}
    )

    assert text is not None, "docx should be readable once markitdown is installed"
    assert "distance_km" in text, "markdown escaping must not distort field names"
    assert "\\_" not in text
    assert "文档转换" in note


def test_missing_binary_parser_degrades_honestly(blank_client, tmp_path, monkeypatch):
    """Without a parser the answer must be 'I cannot read it', never a silent pass."""

    path = tmp_path / "scan.pdf"
    path.write_bytes(b"%PDF-1.4 not really a pdf")

    auditor = blank_client.app_context.workflow.auditor
    monkeypatch.setattr(auditor, "_extract_with_markitdown", staticmethod(lambda _p: None))

    text, note = auditor._read_content(
        {"content_path": str(path), "external_uri": None, "filename": path.name}
    )

    assert text is None
    assert "未启用二进制解析" in note or "无法" in note

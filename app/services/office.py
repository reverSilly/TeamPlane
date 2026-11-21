"""Generate real Office files from a structured spec.

The agent's output is only useful to a student group if it lands in a file they
can hand in. These writers produce .docx/.pptx/.xlsx with python-docx,
python-pptx and openpyxl, and they degrade honestly when a library is missing
instead of pretending a file was written.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.utils import safe_filename

try:  # pragma: no cover - exercised by the import check, not by unit tests
    from docx import Document
    from docx.shared import Pt
except Exception:  # pragma: no cover
    Document = None  # type: ignore[assignment]
    Pt = None  # type: ignore[assignment]

try:  # pragma: no cover
    from pptx import Presentation
    from pptx.util import Inches, Pt as PptPt
except Exception:  # pragma: no cover
    Presentation = None  # type: ignore[assignment]
    Inches = None  # type: ignore[assignment]
    PptPt = None  # type: ignore[assignment]

try:  # pragma: no cover
    from openpyxl import Workbook
    from openpyxl.styles import Font
except Exception:  # pragma: no cover
    Workbook = None  # type: ignore[assignment]
    Font = None  # type: ignore[assignment]


class OfficeUnavailable(RuntimeError):
    """Raised when the requested writer's library is not installed."""


def _target(directory: Path, filename: str, suffix: str) -> Path:
    name = safe_filename(filename or "未命名")
    if not name.lower().endswith(suffix):
        name += suffix
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    index = 2
    while path.exists():
        path = directory / f"{Path(name).stem}-{index}{suffix}"
        index += 1
    return path


_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^\s*[-*]\s+(.*)$")


def _add_markdown(document: Any, body: str) -> None:
    """Very small markdown subset: headings, bullets, blank-line paragraphs."""
    for raw in (body or "").splitlines():
        line = raw.rstrip()
        if not line.strip():
            document.add_paragraph("")
            continue
        heading = _HEADING.match(line)
        if heading:
            level = min(len(heading.group(1)), 4)
            document.add_heading(heading.group(2).strip(), level=level)
            continue
        bullet = _BULLET.match(line)
        if bullet:
            document.add_paragraph(bullet.group(1).strip(), style="List Bullet")
            continue
        paragraph = document.add_paragraph(line.strip())
        if Pt is not None:
            paragraph.paragraph_format.space_after = Pt(6)


def write_document(
    directory: Path,
    *,
    filename: str,
    title: str = "",
    body: str = "",
    author: str = "",
) -> dict[str, Any]:
    """Write a .docx report."""
    if Document is None:
        raise OfficeUnavailable("服务器未安装 python-docx，无法生成 Word 文档")
    path = _target(Path(directory), filename, ".docx")
    document = Document()
    if title:
        document.add_heading(title, level=0)
    if author:
        document.add_paragraph(f"作者：{author}")
    _add_markdown(document, body)
    document.save(path)
    return {"path": str(path), "filename": path.name, "kind": "document", "bytes": path.stat().st_size}


def write_slides(
    directory: Path,
    *,
    filename: str,
    title: str = "",
    slides: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Write a .pptx deck. Each slide is {title, bullets|body}."""
    if Presentation is None:
        raise OfficeUnavailable("服务器未安装 python-pptx，无法生成演示文稿")
    deck = Presentation()
    layout = deck.slide_layouts[1]
    cover = deck.slides.add_slide(deck.slide_layouts[0])
    cover.shapes.title.text = title or filename or "汇报"
    if len(cover.placeholders) > 1:
        cover.placeholders[1].text = ""
    for index, item in enumerate(slides or [], start=1):
        if not isinstance(item, dict):
            continue
        slide = deck.slides.add_slide(layout)
        heading = str(item.get("title") or f"第 {index} 页")
        slide.shapes.title.text = heading
        frame = slide.placeholders[1].text_frame
        frame.clear()
        bullets = item.get("bullets")
        if bullets is None:
            body = str(item.get("body") or "")
            bullets = [line.strip("-* ").strip() for line in body.splitlines() if line.strip()]
        first = True
        for bullet in bullets[:8]:
            paragraph = frame.paragraphs[0] if first else frame.add_paragraph()
            paragraph.text = str(bullet)[:200]
            paragraph.level = 0
            first = False
    path = _target(Path(directory), filename, ".pptx")
    deck.save(path)
    return {"path": str(path), "filename": path.name, "kind": "slides", "bytes": path.stat().st_size}


def write_workbook(
    directory: Path,
    *,
    filename: str,
    sheets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Write a .xlsx workbook. Each sheet is {name, rows|header, rows}."""
    if Workbook is None:
        raise OfficeUnavailable("服务器未安装 openpyxl，无法生成表格")
    book = Workbook()
    default = book.active
    items = [item for item in (sheets or []) if isinstance(item, dict)] or [
        {"name": "Sheet1", "rows": []}
    ]
    for index, item in enumerate(items):
        sheet = default if index == 0 else book.create_sheet()
        sheet.title = str(item.get("name") or f"Sheet{index + 1}")[:31]
        header = item.get("header") or []
        rows = item.get("rows") or []
        if header:
            sheet.append([str(cell) for cell in header])
            if Font is not None:
                for cell in sheet[1]:
                    cell.font = Font(bold=True)
        for row in rows:
            if isinstance(row, (list, tuple)):
                sheet.append([cell if isinstance(cell, (int, float)) else str(cell) for cell in row])
            else:
                sheet.append([str(row)])
    if len(items) > 1 and default.title == "Sheet" and not default["A1"].value:
        book.remove(default)
    path = _target(Path(directory), filename, ".xlsx")
    book.save(path)
    return {"path": str(path), "filename": path.name, "kind": "spreadsheet", "bytes": path.stat().st_size}


WRITERS = {
    "document": write_document,
    "report": write_document,
    "slides": write_slides,
    "presentation": write_slides,
    "spreadsheet": write_workbook,
    "workbook": write_workbook,
}

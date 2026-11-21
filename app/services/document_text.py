"""Extract bounded text excerpts for review. Uploaded files stay intact.

v0.8.0 adds PowerPoint and degrades gracefully when an optional reader is not
installed: the caller then gets "please look at this by hand" instead of an
exception, which is the same contract the checker already understands.
"""
from __future__ import annotations

from itertools import islice
from pathlib import Path
from zipfile import BadZipFile, ZipFile

MAX_CHARS = 14000
OFFICE_FORMATS = {".docx", ".xlsx", ".pdf", ".pptx"}
MAX_BYTES = 16 * 1024**2
MAX_UNPACKED = 64 * 1024**2
MAX_SHEET_ROWS = 2000

try:  # pragma: no cover - optional reader
    from docx import Document
except Exception:  # pragma: no cover
    Document = None

try:  # pragma: no cover
    from openpyxl import load_workbook
except Exception:  # pragma: no cover
    load_workbook = None

try:  # pragma: no cover
    from pypdf import PdfReader
except Exception:  # pragma: no cover
    PdfReader = None

try:  # pragma: no cover
    from pptx import Presentation
except Exception:  # pragma: no cover
    Presentation = None


def _read_pdf(path):
    reader = PdfReader(path)
    pages = reader.pages
    for page in islice(pages, 50):
        yield page.extract_text() or ""
    if len(pages) > 50:
        yield None


def _read_docx(path):
    doc = Document(path)
    for item in doc.iter_inner_content():
        if hasattr(item, "rows"):
            for row in item.rows:
                yield " | ".join(cell.text for cell in row.cells)
        else:
            yield item.text


def _read_xlsx(path):
    book = load_workbook(path, read_only=True, data_only=False)
    try:
        for sheet in book.worksheets:
            yield "[" + str(sheet.title) + "]"
            for row in islice(sheet.values, MAX_SHEET_ROWS + 1):
                yield " | ".join("" if cell is None else str(cell) for cell in row).rstrip(" |")
            if sheet.max_row is not None and sheet.max_row > MAX_SHEET_ROWS:
                yield None
    finally:
        book.close()


def _shape_text(shape):
    """Pull text out of a shape, a table, or a grouped shape."""
    if getattr(shape, "has_text_frame", False):
        text = shape.text_frame.text.strip()
        if text:
            yield text
    if getattr(shape, "has_table", False):
        for row in shape.table.rows:
            yield " | ".join(cell.text for cell in row.cells).rstrip(" |")
    if hasattr(shape, "shapes"):
        for inner in shape.shapes:
            yield from _shape_text(inner)


def _read_pptx(path):
    deck = Presentation(path)
    for index, slide in enumerate(deck.slides, 1):
        yield "[第 " + str(index) + " 页]"
        for shape in slide.shapes:
            yield from _shape_text(shape)
        if getattr(slide, "has_notes_slide", False):
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                yield "（备注）" + notes


READERS = {
    ".pdf": (_read_pdf, PdfReader, "pypdf"),
    ".docx": (_read_docx, Document, "python-docx"),
    ".xlsx": (_read_xlsx, load_workbook, "openpyxl"),
    ".pptx": (_read_pptx, Presentation, "python-pptx"),
}


def extract(path: Path, suffix: str):
    """Return (text, note); text is None when nothing could be extracted."""
    if suffix not in READERS:
        return None, "暂不支持读取 " + suffix + " 文件，请人工查看"
    reader, module, package = READERS[suffix]
    if module is None:
        return None, "服务器未安装 " + package + "，这类文件暂时无法自动读取，请人工查看"
    try:
        if path.stat().st_size > MAX_BYTES:
            return None, "文件超过 16 MiB，请由组长人工审读"
        if suffix != ".pdf":
            try:
                with ZipFile(path) as archive:
                    if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED:
                        return None, "文档展开后超过读取范围，请人工审读"
            except BadZipFile:
                return None, "文件格式不符，请人工查看原件"
        parts = []
        total = 0
        for part in reader(path):
            if part is None:
                return "\n".join(parts) or None, "已截取部分内容，请核对原件"
            chunk = part[: MAX_CHARS + 1 - total]
            parts.append(chunk)
            total += len(chunk) + 1
            if total > MAX_CHARS:
                return "\n".join(parts)[:MAX_CHARS], "已截取部分内容，请核对原件"
        text = "\n".join(parts).strip()
        return (text, "") if text else (None, "未提取到文字，请人工查看原件或提交文字版")
    except Exception:
        return None, "文档可能已加密、损坏或格式不符，请人工查看原件"

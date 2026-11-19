from __future__ import annotations

from itertools import islice
from pathlib import Path
from typing import Protocol
from zipfile import ZipFile

MAX_CHARS = 14000


def resolve_artifact_path(artifact_dir: Path, content_path: str | None) -> Path | None:
    """Resolve a stand-alone relative artifact path (or legacy absolute path) safely."""
    if not content_path:
        return None
    root = Path(artifact_dir).resolve()
    raw = Path(content_path)
    candidate = (root / raw).resolve() if not raw.is_absolute() else raw.resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    return candidate


class ArtifactExtractor(Protocol):
    """Pluggable content extractor for arbitrary artifact formats."""

    name: str

    def supports(self, path: Path, suffix: str) -> bool: ...

    def extract(self, path: Path) -> tuple[str | None, str]: ...


class Utf8TextExtractor:
    name = "utf8_text"

    def supports(self, path: Path, suffix: str) -> bool:
        return suffix not in {".docx", ".xlsx", ".pdf", ".png", ".jpg", ".jpeg", ".zip"}

    def extract(self, path: Path) -> tuple[str | None, str]:
        try:
            text = path.read_text(encoding="utf-8")
            if "\x00" in text:
                return None, "二进制文件，无法按纯文本读取"
            return text[:MAX_CHARS], ("已截取前 14000 字" if len(text) > MAX_CHARS else "")
        except UnicodeDecodeError:
            return None, "非 UTF-8 文本文件"


class OfficePdfExtractor:
    """Native bounded text extraction for .docx, .xlsx, and .pdf when optional libs exist."""

    name = "office_pdf"
    SUPPORTED = {".docx", ".xlsx", ".pdf"}

    def supports(self, path: Path, suffix: str) -> bool:
        return suffix in self.SUPPORTED

    def extract(self, path: Path) -> tuple[str | None, str]:
        suffix = path.suffix.lower()
        try:
            if suffix in {".docx", ".xlsx"}:
                with ZipFile(path) as zf:
                    if sum(i.file_size for i in zf.infolist()) > 64 * 1024 * 1024:
                        return None, "压缩文档展开体积过大，请人工审读原件"

            parts: list[str] = []
            truncated = False
            if suffix == ".pdf":
                from pypdf import PdfReader

                reader = PdfReader(path)
                for page in islice(reader.pages, 50):
                    parts.append(page.extract_text() or "")
                if len(reader.pages) > 50:
                    truncated = True
            elif suffix == ".docx":
                from docx import Document

                doc = Document(path)
                for item in doc.iter_inner_content():
                    if hasattr(item, "rows"):
                        for row in item.rows:
                            parts.append(" | ".join(cell.text for cell in row.cells))
                    else:
                        parts.append(item.text)
            elif suffix == ".xlsx":
                from openpyxl import load_workbook

                book = load_workbook(path, read_only=True, data_only=False)
                try:
                    for sheet in book.worksheets:
                        parts.append(f"[{sheet.title}]")
                        for row in islice(sheet.values, 2000):
                            parts.append(
                                " | ".join("" if c is None else str(c) for c in row).rstrip(" |")
                            )
                        if sheet.max_row is None or sheet.max_row > 2000:
                            truncated = True
                finally:
                    book.close()

            text = "\n".join(p for p in parts if p).strip()
            if not text:
                return None, "未提取到文字，请人工查看原件"
            if len(text) > MAX_CHARS:
                return text[:MAX_CHARS], "已截取部分内容，请核对原件"
            return text, ("已截取部分内容，请核对原件" if truncated else "")
        except ImportError:
            return None, f"未安装 {suffix} 解析库"
        except Exception:
            return None, "文档可能已加密、损坏或格式不符，请人工查看原件"


class MarkItDownExtractor:
    """Optional fallback extractor using markitdown when installed."""

    name = "markitdown"

    def supports(self, path: Path, suffix: str) -> bool:
        return True

    def extract(self, path: Path) -> tuple[str | None, str]:
        try:
            from markitdown import MarkItDown

            result = MarkItDown().convert(str(path))
            text = (result.text_content or "").strip()
            if text:
                return text[:MAX_CHARS], ""
            return None, "markitdown 未提取到有效文本"
        except Exception:
            return None, "二进制文件暂无法自动解析为文本"


class ExtractorRegistry:
    """Extensible registry of artifact extractors; tried in registration order."""

    def __init__(self, extractors: list[ArtifactExtractor] | None = None):
        self._extractors: list[ArtifactExtractor] = list(extractors or [])

    @classmethod
    def default(cls) -> "ExtractorRegistry":
        return cls([OfficePdfExtractor(), Utf8TextExtractor(), MarkItDownExtractor()])

    def register(self, extractor: ArtifactExtractor, *, prepend: bool = False) -> None:
        if prepend:
            self._extractors.insert(0, extractor)
        else:
            self._extractors.append(extractor)

    def extract(self, path: Path) -> tuple[str | None, str]:
        suffix = path.suffix.lower()
        last_reason = "暂不支持解析该文件格式"
        for extractor in self._extractors:
            if not extractor.supports(path, suffix):
                continue
            text, note = extractor.extract(path)
            if text is not None:
                return text, note
            if note:
                last_reason = note
        return None, last_reason

"""Full-text extraction for the Project Compiler module.

v0.8.0 keeps :mod:`app.services.document_text` for the audit path (bounded to
MAX_CHARS because the checker feeds the excerpt straight into a prompt). The
Compiler Agent instead reads documents through an on-demand tool with
offset/limit paging, so it needs the *whole* text and only then slices it.

This module therefore mirrors document_text's readers and safety guards but
never truncates, and keeps a UTF-8 fallback for plain-text sources (.md/.txt/...)
that document_text deliberately refuses.
"""
from __future__ import annotations

from pathlib import Path
from zipfile import BadZipFile, ZipFile

from app.services.document_text import (
    MAX_BYTES,
    MAX_SHEET_ROWS,
    MAX_UNPACKED,
    READERS,
)

PLAIN_SUFFIXES = {
    ".md", ".markdown", ".txt", ".csv", ".json", ".jsonl", ".yaml", ".yml",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".sql", ".toml",
    ".ini", ".cfg", ".log", ".rst", ".tex",
}
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".zip", ".gz", ".tar", ".7z"}
MAX_PLAIN_CHARS = 400_000


def resolve_artifact_path(artifact_dir: Path, content_path: str | None) -> Path | None:
    """Resolve a stored relative path inside the artifact root, refusing escapes."""
    if not content_path:
        return None
    root = Path(artifact_dir).resolve()
    raw = Path(content_path)
    candidate = (root / raw).resolve() if not raw.is_absolute() else raw.resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    return candidate


def _read_office(path: Path, suffix: str) -> tuple[str | None, str]:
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
        parts: list[str] = []
        for part in reader(path):
            if part is None:
                break
            parts.append(part)
        text = "\n".join(parts).strip()
        return (text, "") if text else (None, "未提取到文字，请人工查看原件或提交文字版")
    except Exception:
        return None, "文档可能已加密、损坏或格式不符，请人工查看原件"


def _read_plain(path: Path) -> tuple[str | None, str]:
    try:
        if path.stat().st_size > MAX_BYTES:
            return None, "文件超过 16 MiB，请由组长人工审读"
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None, "非 UTF-8 文本文件，请人工查看"
    except Exception:
        return None, "文件读取失败，请人工查看原件"
    if "\x00" in text:
        return None, "二进制文件，无法按纯文本读取"
    if not text.strip():
        return None, "未提取到文字，请人工查看原件"
    return text[:MAX_PLAIN_CHARS], ""


class ExtractorRegistry:
    """Unbounded text extraction with the same safety guards as document_text."""

    def __init__(self, readers: dict[str, object] | None = None) -> None:
        self._readers = dict(readers or {})

    @classmethod
    def default(cls) -> "ExtractorRegistry":
        return cls()

    def register(self, suffix: str, reader) -> None:
        self._readers[suffix] = reader

    def extract(self, path: Path) -> tuple[str | None, str]:
        suffix = path.suffix.lower()
        custom = self._readers.get(suffix)
        if custom is not None:
            try:
                return custom(path)
            except Exception:
                return None, "文档可能已损坏或格式不符，请人工查看原件"
        if suffix in READERS:
            return _read_office(path, suffix)
        if suffix in BINARY_SUFFIXES:
            return None, "暂不支持解析该文件格式"
        if suffix in PLAIN_SUFFIXES or not suffix:
            return _read_plain(path)
        return _read_plain(path)


__all__ = ["ExtractorRegistry", "resolve_artifact_path"]

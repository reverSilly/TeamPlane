"""对话里的附件：先落盘、按需读正文，Agent 用工具读，不把整份文件塞进提示词。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from app.services.document_text import extract
from app.utils import iso, new_id, safe_filename

PLAIN_SUFFIXES = {".txt", ".md", ".csv", ".tsv", ".json", ".py", ".js", ".ts", ".html", ".css", ".sql", ".yml", ".yaml"}
MAX_BYTES = 16 * 1024**2
MAX_CHARS = 20000


class UploadService:
    """One project's chat attachments, owned by the member who sent them."""

    def __init__(self, repository, artifact_dir: str | Path) -> None:
        self.repo = repository
        self.artifact_dir = Path(artifact_dir)

    def _member(self, project_id: str, member_id: str) -> dict[str, Any]:
        member = self.repo.require_member(member_id)
        if member["project_id"] != project_id:
            raise PermissionError("这个身份不属于当前项目")
        return member

    def _text_of(self, path: Path, filename: str) -> tuple[str, str]:
        suffix = Path(filename).suffix.lower()
        if suffix in PLAIN_SUFFIXES:
            try:
                text = path.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                return "", "文件读不出来"
            text = text.strip()
            if not text:
                return "", "文件是空的"
            if len(text) > MAX_CHARS:
                return text[:MAX_CHARS], "仅保留前 20000 字"
            return text, ""
        text, note = extract(path, suffix)
        text = (text or "").strip()
        if len(text) > MAX_CHARS:
            return text[:MAX_CHARS], (note or "") + "；仅保留前 20000 字"
        return text, note or ""

    def save(self, project_id: str, member_id: str, *, filename: str, raw: bytes) -> dict[str, Any]:
        member = self._member(project_id, member_id)
        if len(raw) > MAX_BYTES:
            raise ValueError("单个文件上限为 16 MiB")
        if not raw:
            raise ValueError("文件是空的")
        name = safe_filename(filename or "附件")
        directory = self.artifact_dir / project_id / "uploads"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{new_id('upl')}_{name}"
        target.write_bytes(raw)
        text, note = self._text_of(target, name)
        row = {
            "id": new_id("upl"),
            "project_id": project_id,
            "owner_id": member["id"],
            "owner_name": member["name"],
            "filename": name,
            "content_path": str(target),
            "content_type": (Path(name).suffix.lower().lstrip(".")) or "bin",
            "size_bytes": len(raw),
            "char_count": len(text),
            "extract_note": note,
            "created_at": iso(),
        }
        self.repo._write(
            """INSERT INTO chat_uploads
               (id,project_id,owner_id,owner_name,filename,content_path,content_type,
                size_bytes,char_count,extract_note,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                row["id"], row["project_id"], row["owner_id"], row["owner_name"],
                row["filename"], row["content_path"], row["content_type"],
                row["size_bytes"], row["char_count"], row["extract_note"], row["created_at"],
            ),
        )
        return self.require(row["id"], project_id=project_id, owner_id=member_id)

    def require(
        self, upload_id: str, *, project_id: str | None = None, owner_id: str | None = None
    ) -> dict[str, Any]:
        row = self.repo._one("SELECT * FROM chat_uploads WHERE id=?", (upload_id,))
        if not row:
            raise KeyError("附件不存在或已被删除")
        if project_id and row["project_id"] != project_id:
            raise PermissionError("这份附件不属于当前项目")
        if owner_id and row["owner_id"] != owner_id:
            raise PermissionError("这份附件不是这个身份上传的")
        return dict(row)

    def list(self, project_id: str, *, owner_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 20), 50))
        if owner_id:
            rows = self.repo._all(
                "SELECT * FROM chat_uploads WHERE project_id=? AND owner_id=? ORDER BY created_at DESC LIMIT ?",
                (project_id, owner_id, limit),
            )
        else:
            rows = self.repo._all(
                "SELECT * FROM chat_uploads WHERE project_id=? ORDER BY created_at DESC LIMIT ?",
                (project_id, limit),
            )
        return [dict(row) for row in rows]

    def path(self, row: dict[str, Any]) -> Path:
        raw = row.get("content_path") or ""
        if not raw:
            raise KeyError("本机没有这份附件的正文")
        path = Path(raw).resolve()
        if not path.is_relative_to(self.artifact_dir.resolve()) or not path.is_file():
            raise KeyError("本机没有这份附件的正文")
        return path

    def read(
        self, upload_id: str, *, offset: int = 0, limit: int = 6000,
        project_id: str | None = None, owner_id: str | None = None,
    ) -> dict[str, Any]:
        row = self.require(upload_id, project_id=project_id, owner_id=owner_id)
        path = self.path(row)
        text, note = self._text_of(path, row["filename"])
        start = max(0, int(offset or 0))
        size = max(200, min(int(limit or 6000), 12000))
        chunk = text[start:start + size]
        return {
            "id": row["id"],
            "filename": row["filename"],
            "text": chunk,
            "total": len(text),
            "offset": start,
            "note": note,
            "has_more": start + len(chunk) < len(text),
        }

    def raw(self, upload_id: str, *, project_id: str | None = None, owner_id: str | None = None) -> tuple[dict[str, Any], bytes]:
        row = self.require(upload_id, project_id=project_id, owner_id=owner_id)
        return row, self.path(row).read_bytes()
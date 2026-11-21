"""文件转发：把一份文件发给组长或组员，并留一条可追溯的记录。

为什么单独一张表：现有的 artifacts 共享范围属于「任务产物」语义，
而这里要转发的是任意文件（对话附件、参考资料、技能产物、票据）。
转发不是复制到对方的工作区，而是让对方在共享对话与收件箱里看到同一个正文，
所以同一批发给多人只落一份文件，每人一条记录。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from app.services.team_chat import TeamChat
from app.utils import iso, new_id, safe_filename

MAX_BYTES = 16 * 1024**2
MAX_NOTE = 1000


class TransferService:
    def __init__(self, repository, artifact_dir: str | Path) -> None:
        self.repo = repository
        self.artifact_dir = Path(artifact_dir)

    # ------------------------------------------------------------ 基础
    def _member(self, project_id: str, member_id: str) -> dict[str, Any]:
        member = self.repo.require_member(member_id)
        if member["project_id"] != project_id:
            raise PermissionError("这个身份不属于当前项目")
        return member

    def _resolve(self, project_id: str, sender_id: str, recipients: Any) -> list[dict[str, Any]]:
        members = self.repo.list_members(project_id)
        by_id = {m["id"]: m for m in members}
        by_name = {m["name"]: m for m in members}
        if isinstance(recipients, str):
            raw = [part for part in recipients.replace("，", ",").replace("、", ",").split(",")]
        else:
            raw = list(recipients or [])
        wanted = [str(item).strip().lstrip("@") for item in raw if str(item).strip()]
        if not wanted or any(item in {"all", "全组", "所有人", "全体", "大家"} for item in wanted):
            return [m for m in members if m["id"] != sender_id]
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in wanted:
            member = by_id.get(item) or by_name.get(item)
            if not member:
                raise ValueError(f"找不到成员：{item}")
            if member["id"] == sender_id:
                continue
            if member["id"] not in seen:
                seen.add(member["id"])
                out.append(member)
        if not out:
            raise ValueError("没有可以发送的对象（不能只发给自己）")
        return out

    def _store(self, project_id: str, batch_id: str, filename: str, raw: bytes) -> Path:
        directory = self.artifact_dir / project_id / "transfers"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{batch_id}_{safe_filename(filename)}"
        target.write_bytes(raw)
        return target

    # ------------------------------------------------------------ 写
    def create(
        self,
        project_id: str,
        sender_id: str,
        recipients: Any,
        *,
        filename: str,
        raw: bytes,
        note: str = "",
        source: str = "upload",
        source_id: str = "",
        notify: bool = True,
    ) -> list[dict[str, Any]]:
        sender = self._member(project_id, sender_id)
        if not raw:
            raise ValueError("这个文件是空的")
        if len(raw) > MAX_BYTES:
            raise ValueError("单个文件上限为 16 MiB")
        people = self._resolve(project_id, sender_id, recipients)
        name = safe_filename(filename or "文件")
        batch_id = new_id("btc")
        path = self._store(project_id, batch_id, name, raw)
        now = iso()
        rows: list[dict[str, Any]] = []
        chat = TeamChat(self.repo)
        for person in people:
            message_id = None
            if notify:
                message_id = new_id("msg")
                body = (note or "").strip() or f"发来一个文件：{name}"
                chat.send(
                    project_id, sender_id, person["id"], body[:3000],
                    via="member", message_id=message_id,
                )
            transfer = {
                "id": new_id("trf"),
                "batch_id": batch_id,
                "project_id": project_id,
                "sender_id": sender["id"],
                "sender_name": sender.get("name") or "",
                "recipient_id": person["id"],
                "recipient_name": person.get("name") or "",
                "filename": name,
                "content_path": str(path),
                "size_bytes": len(raw),
                "note": (note or "").strip()[:MAX_NOTE],
                "source": source[:40],
                "source_id": source_id[:120],
                "message_id": message_id,
                "created_at": now,
            }
            self.repo._write(
                """INSERT INTO file_transfers
                   (id,batch_id,project_id,sender_id,sender_name,recipient_id,recipient_name,
                    filename,content_path,size_bytes,note,source,source_id,message_id,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    transfer["id"], transfer["batch_id"], transfer["project_id"],
                    transfer["sender_id"], transfer["sender_name"], transfer["recipient_id"],
                    transfer["recipient_name"], transfer["filename"], transfer["content_path"],
                    transfer["size_bytes"], transfer["note"], transfer["source"],
                    transfer["source_id"], transfer["message_id"], transfer["created_at"],
                ),
            )
            rows.append(transfer)
        self.repo.add_event(
            project_id=project_id,
            event_type="file.transferred",
            actor=f"human:{sender_id}",
            payload={
                "batch_id": batch_id,
                "filename": name,
                "recipients": [p["id"] for p in people],
                "source": source,
            },
        )
        return rows

    def from_upload(self, project_id: str, sender_id: str, upload_id: str, recipients: Any, *, note: str = "", notify: bool = True) -> list[dict[str, Any]]:
        row = self.repo._one("SELECT * FROM chat_uploads WHERE id=?", (upload_id,))
        if not row or row["project_id"] != project_id:
            raise KeyError("找不到这个附件")
        if row["owner_id"] != sender_id:
            raise PermissionError("只能转发自己上传的附件")
        path = Path(row["content_path"] or "")
        if not path.is_file():
            raise KeyError("这个附件的正文已经不在磁盘上")
        return self.create(
            project_id, sender_id, recipients, filename=row["filename"], raw=path.read_bytes(),
            note=note, source="upload", source_id=upload_id, notify=notify,
        )

    def from_community(
        self, project_id: str, sender_id: str, kind: str, item_id: str, recipients: Any,
        *, version: int = 0, note: str = "", notify: bool = True,
    ) -> list[dict[str, Any]]:
        member = self._member(project_id, sender_id)
        kind = (kind or "").strip().lower()
        if kind in {"doc", "docs", "资料", "参考资料"}:
            row = self.repo._one("SELECT * FROM project_docs WHERE id=? AND project_id=?", (item_id, project_id))
            if not row:
                raise KeyError("找不到这份资料")
            path, filename, source = Path(row["content_path"] or ""), row["filename"], "doc"
        elif kind in {"deliverable", "deliverables", "成果", "成果库"}:
            row = self.repo._one("SELECT * FROM deliverables WHERE id=? AND project_id=?", (item_id, project_id))
            if not row:
                raise KeyError("找不到这份成果")
            if member.get("role") != "leader" and row.get("status") != "approved" and row.get("submitted_by") != sender_id:
                raise PermissionError("这份成果还没入库，暂时只有提交者与组长能转发")
            path, filename, source = Path(row["content_path"] or ""), row["filename"], "deliverable"
        elif kind in {"draft", "drafts", "草稿", "草稿库"}:
            if version:
                row = self.repo._one(
                    "SELECT * FROM draft_versions WHERE draft_id=? AND project_id=? AND version=?",
                    (item_id, project_id, int(version)),
                )
                if not row:
                    raise KeyError("找不到这一版草稿")
                path, filename, source = Path(row["content_path"] or ""), row["filename"], "draft"
            else:
                draft = self.repo._one("SELECT * FROM drafts WHERE id=? AND project_id=?", (item_id, project_id))
                if not draft:
                    raise KeyError("找不到这份草稿")
                latest = self.repo._one(
                    "SELECT * FROM draft_versions WHERE draft_id=? ORDER BY version DESC LIMIT 1", (item_id,),
                )
                if not latest:
                    raise KeyError("这份草稿还没有版本")
                path, filename, source = Path(latest["content_path"] or ""), latest["filename"], "draft"
        elif kind in {"receipt", "receipts", "票据"}:
            row = self.repo._one("SELECT * FROM ledger_receipts WHERE id=? AND project_id=?", (item_id, project_id))
            if not row:
                raise KeyError("找不到这张票据")
            path, filename, source = Path(row["content_path"] or ""), row["filename"], "receipt"
        else:
            raise ValueError("只能转发资料、成果、草稿或票据")
        if not path.is_file():
            raise KeyError("这个文件的正文已经不在磁盘上")
        return self.create(
            project_id, sender_id, recipients, filename=filename, raw=path.read_bytes(),
            note=note, source=source, source_id=item_id, notify=notify,
        )

    def from_skill_output(self, project_id: str, sender_id: str, output_id: str, recipients: Any, *, note: str = "", notify: bool = True) -> list[dict[str, Any]]:
        self._member(project_id, sender_id)
        row = self.repo.require_skill_output(output_id)
        if row.get("project_id") != project_id:
            raise KeyError("这个技能产物不属于当前项目")
        path = Path(row.get("path") or "")
        if not path.is_file():
            raise KeyError("这个技能产物的正文已经不在磁盘上")
        return self.create(
            project_id, sender_id, recipients, filename=row["filename"], raw=path.read_bytes(),
            note=note, source="skill_output", source_id=output_id, notify=notify,
        )

    # ------------------------------------------------------------ 读
    def list(self, project_id: str, member_id: str, *, box: str = "inbox", limit: int = 50) -> list[dict[str, Any]]:
        self._member(project_id, member_id)
        box = (box or "inbox").lower()
        limit = max(1, min(int(limit or 50), 200))
        if box == "sent":
            sql = "SELECT * FROM file_transfers WHERE project_id=? AND sender_id=? ORDER BY created_at DESC LIMIT ?"
            args = (project_id, member_id, limit)
        elif box == "all":
            sql = "SELECT * FROM file_transfers WHERE project_id=? AND (recipient_id=? OR sender_id=?) ORDER BY created_at DESC LIMIT ?"
            args = (project_id, member_id, member_id, limit)
        else:
            sql = "SELECT * FROM file_transfers WHERE project_id=? AND recipient_id=? ORDER BY created_at DESC LIMIT ?"
            args = (project_id, member_id, limit)
        rows = self.repo._all(sql, args)
        for row in rows:
            row["download_url"] = f"/api/transfers/{row.get('id')}/download?member_id={member_id}"
        return rows

    def get(self, transfer_id: str, member_id: str) -> dict[str, Any]:
        row = self.repo._one("SELECT * FROM file_transfers WHERE id=?", (transfer_id,))
        if not row:
            raise KeyError("找不到这次转发")
        member = self._member(row["project_id"], member_id)
        if member.get("role") != "leader" and member_id not in {row["sender_id"], row["recipient_id"]}:
            raise PermissionError("这份文件不是发给你的")
        return row

    def path(self, transfer_id: str, member_id: str) -> tuple[Path, str]:
        row = self.get(transfer_id, member_id)
        path = Path(row["content_path"]).resolve()
        root = (self.artifact_dir / row["project_id"] / "transfers").resolve()
        if not path.is_file() or not path.is_relative_to(root):
            raise KeyError("本机没有这份文件的正文")
        return path, row["filename"]

    def files_for_messages(self, project_id: str, member_id: str, message_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        if not message_ids:
            return {}
        placeholders = ",".join("?" for _ in message_ids)
        rows = self.repo._all(
            f"""SELECT * FROM file_transfers WHERE project_id=? AND recipient_id=?
                AND message_id IN ({placeholders}) ORDER BY created_at ASC""",
            (project_id, member_id, *message_ids),
        )
        out: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            out.setdefault(row["message_id"], []).append(row)
        return out
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.services.artifacts import ArtifactService
from app.services.community import CommunityService
from app.services.uploads import UploadService
from app.utils import iso, new_id, safe_filename

ORGANIZE_SYSTEM = (
    "你在把一份已经通过组长验收的作品整理进项目成果库。只依据提供的作品正文与任务信息，"
    "写一个能让人一眼看懂的标题（不超过 30 字）、一段摘要（不超过 120 字），"
    "再给 2-4 条核对项，说明这份成果为什么可以入库。不要编造正文里没有的内容。"
    "用 JSON 返回：{title, summary, checks}。"
)


class SubmissionService:
    """作品提交链：任务作品 -> 草稿库 -> 组长审阅 -> 成果库。

    一次提交同时做四件事：落 artifacts（任务提交区）、追加草稿库、
    在 submission_links 留一条待审记录、给组长发一条待审通知。
    只有组长验收通过时，promote() 才会由 Agent 整理并写入成果库。
    """

    def __init__(
        self,
        repository,
        artifacts: ArtifactService,
        community: CommunityService,
        uploads: UploadService | None = None,
        llm=None,
    ) -> None:
        self.repo = repository
        self.artifacts = artifacts
        self.community = community
        self.uploads = uploads
        self.llm = llm

    # ---------------------------------------------------------------- submit
    def submit_artifact(
        self,
        *,
        task_id: str,
        member_id: str,
        filename: str,
        kind: str = "document",
        content: str | None = None,
        external_uri: str | None = None,
        metadata: dict[str, Any] | None = None,
        raw: bytes | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        task = self.repo.require_task(task_id)
        project_id = task["project_id"]
        member = self.repo.require_member(member_id)
        if member["project_id"] != project_id:
            raise PermissionError("这个身份不属于当前项目")
        if task.get("owner_id") != member_id:
            raise PermissionError("只能提交自己名下任务的作品")

        meta = dict(metadata or {})
        if note:
            meta["note"] = note
        artifact = self.artifacts.submit(
            task_id=task_id,
            member_id=member_id,
            filename=filename,
            kind=kind,
            content=content,
            external_uri=external_uri,
            metadata=meta,
            raw=raw,
        )

        draft = None
        draft_id = ""
        draft_version = 0
        body = raw if raw is not None else (content.encode("utf-8") if content else None)
        if body:
            previous = self.repo._one(
                "SELECT draft_id FROM submission_links WHERE task_id=? AND member_id=? "
                "AND draft_id<>'' ORDER BY created_at DESC LIMIT 1",
                (task_id, member_id),
            )
            draft_id = previous["draft_id"] if previous else ""
            title = f"{task.get('manifest_key') or task['id']} · {task['title']}"
            try:
                draft = self.community.submit_draft(
                    project_id,
                    member_id,
                    filename=filename,
                    raw=body,
                    title=title[:120],
                    draft_id=draft_id,
                )
            except KeyError:
                draft = self.community.submit_draft(
                    project_id,
                    member_id,
                    filename=filename,
                    raw=body,
                    title=title[:120],
                )
            draft_id = draft["id"]
            draft_version = int(draft.get("current_version") or 0)

        link_id = new_id("sub")
        now = iso()
        self.repo._write(
            "INSERT INTO submission_links "
            "(id, project_id, task_id, member_id, artifact_id, draft_id, draft_version, "
            " deliverable_id, status, created_at, approved_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, '', 'submitted', ?, NULL)",
            (link_id, project_id, task_id, member_id, artifact["id"], draft_id, draft_version, now),
        )
        for leader in self._leaders(project_id):
            self.repo.add_notification(
                project_id=project_id,
                member_id=leader["id"],
                task_id=task_id,
                kind="submission_review",
                level="action",
                title=f"{member['name']} 提交了 {task.get('manifest_key') or task['id']} 的作品",
                body=(
                    f"{artifact['filename']} v{artifact.get('version') or 1} 已进草稿库"
                    f"（v{draft_version or 1}），等待审阅；通过后 Agent 会自动整理进成果库。"
                ),
                dedupe_key=f"submission:{artifact['id']}",
            )
        self.repo.add_event(
            project_id=project_id,
            event_type="submission.drafted",
            actor=f"human:{member_id}",
            payload={
                "summary": f"{member['name']} 提交了 {task.get('manifest_key') or task['id']} 的作品，已进草稿库等待审阅。",
                "task_id": task_id,
                "artifact_id": artifact["id"],
                "draft_id": draft_id,
                "submission_id": link_id,
            },
        )
        return {
            "artifact": artifact,
            "draft": draft,
            "submission": {
                "id": link_id,
                "task_id": task_id,
                "member_id": member_id,
                "draft_id": draft_id,
                "draft_version": draft_version,
                "status": "submitted",
                "created_at": now,
            },
        }

    # ---------------------------------------------------------------- review
    def on_review(
        self,
        task_id: str,
        decision: str,
        *,
        artifact_id: str | None = None,
        reviewer_id: str | None = None,
        note: str = "",
    ) -> dict[str, Any] | None:
        if decision == "accept":
            return self.promote(task_id, artifact_id=artifact_id, reviewer_id=reviewer_id, note=note)
        if decision == "revise":
            link = self._latest_submitted(task_id, artifact_id)
            if not link:
                return None
            self.repo._write(
                "UPDATE submission_links SET status='revision_requested' WHERE id=? AND status='submitted'",
                (link["id"],),
            )
            return {"submission": {**link, "status": "revision_requested"}, "deliverable": None}
        return None

    def promote(
        self,
        task_id: str,
        *,
        artifact_id: str | None = None,
        reviewer_id: str | None = None,
        note: str = "",
    ) -> dict[str, Any] | None:
        link = self._latest_submitted(task_id, artifact_id)
        if not link:
            return None
        artifact = self.repo.require_artifact(link["artifact_id"])
        task = self.repo.require_task(task_id)
        project_id = task["project_id"]
        leader = self._reviewer(project_id, reviewer_id)
        path = Path(artifact["content_path"]) if artifact.get("content_path") else None
        filename = artifact["filename"]
        if path and path.is_file():
            raw = path.read_bytes()
        elif artifact.get("external_uri"):
            raw = (artifact["external_uri"] + "\n").encode("utf-8")
            filename += ".txt"
        else:
            raise KeyError("作品正文不在本机，无法整理进成果库")
        title, summary, checks, model = self._organize(task, artifact, leader, note)
        with self.repo.database.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT status FROM submission_links WHERE id=?", (link["id"],)).fetchone()
            if not current or current["status"] != "submitted":
                return None
            deliverable = self.community.submit_deliverable(
                project_id,
                leader["id"],
                filename=filename,
                connection=conn,
                raw=raw,
                title=title,
                task_id=task_id,
                origin_member_id=link["member_id"],
            )
            conn.execute(
                "UPDATE deliverables SET ai_state='pass', ai_summary=?, ai_checks_json=?, "
                "ai_model=?, review_note=?, reviewed_by=?, reviewed_at=? WHERE id=?",
                (
                    summary,
                    json.dumps(checks, ensure_ascii=False),
                    model,
                    note or f"由 {self._member_name(link['member_id'])} 提交，{leader['name']} 验收通过，Agent 整理入库。",
                    leader["id"],
                    iso(),
                    deliverable["id"],
                ),
            )
            now = iso()
            conn.execute(
                "UPDATE submission_links SET status='approved', deliverable_id=?, approved_at=? WHERE id=?",
                (deliverable["id"], now, link["id"]),
            )
        deliverable = self.community._deliverable(deliverable["id"])
        self.repo.add_event(
            project_id=project_id,
            event_type="submission.promoted",
            actor="agent:submission",
            payload={
                "summary": f"{task.get('manifest_key') or task_id} 验收通过，Agent 已把作品整理进成果库。",
                "task_id": task_id,
                "submission_id": link["id"],
                "deliverable_id": deliverable["id"],
                "title": title,
            },
        )
        return {
            "submission": {**link, "status": "approved", "deliverable_id": deliverable["id"], "approved_at": now},
            "deliverable": {**deliverable, "ai_summary": summary, "ai_checks": checks},
        }

    # ---------------------------------------------------------------- lookup
    def pending(self, project_id: str) -> list[dict[str, Any]]:
        return self.repo._all(
            """
            SELECT s.id AS submission_id, s.project_id, s.task_id, s.member_id,
                   s.artifact_id, s.draft_id, s.draft_version, s.status, s.created_at,
                   t.manifest_key, t.title AS task_title,
                   m.name AS member_name,
                   a.filename, a.version, a.size_bytes
            FROM submission_links s
            JOIN tasks t ON t.id = s.task_id
            JOIN members m ON m.id = s.member_id
            JOIN artifacts a ON a.id = s.artifact_id
            WHERE s.project_id = ? AND s.status = 'submitted' AND s.deliverable_id = ''
            ORDER BY s.created_at DESC
            """,
            (project_id,),
        )

    def latest_submission(self, task_id: str) -> dict[str, Any] | None:
        return self.repo._one(
            "SELECT * FROM submission_links WHERE task_id=? ORDER BY created_at DESC LIMIT 1",
            (task_id,),
        )

    # ---------------------------------------------------------------- helper
    def _latest_submitted(self, task_id: str, artifact_id: str | None) -> dict[str, Any] | None:
        return self.repo._one(
            "SELECT * FROM submission_links WHERE task_id=? AND status='submitted' "
            "AND deliverable_id='' AND artifact_id=COALESCE(?, "
            "(SELECT id FROM artifacts WHERE task_id=? ORDER BY version DESC LIMIT 1))",
            (task_id, artifact_id, task_id),
        )

    def _leaders(self, project_id: str) -> list[dict[str, Any]]:
        return [m for m in self.repo.list_members(project_id) if m.get("role") == "leader"]

    def _reviewer(self, project_id: str, reviewer_id: str | None) -> dict[str, Any]:
        if reviewer_id:
            member = self.repo.require_member(reviewer_id)
            if member["project_id"] != project_id:
                raise PermissionError("审阅人不属于当前项目")
            return member
        leaders = self._leaders(project_id)
        if not leaders:
            raise ValueError("这个项目还没有组长，无法归档成果")
        return leaders[0]

    def _member_name(self, member_id: str) -> str:
        try:
            return self.repo.require_member(member_id)["name"]
        except Exception:
            return member_id

    def _organize(
        self,
        task: dict[str, Any],
        artifact: dict[str, Any],
        leader: dict[str, Any],
        note: str,
    ) -> tuple[str, str, list[str], str]:
        fallback_title = f"{task.get('manifest_key') or task['id']} {task['title']} · {safe_filename(artifact['filename'])}"[:80]
        fallback_summary = (
            f"由 {self._member_name(artifact['member_id'])} 提交、{leader['name']} 验收通过的作品。"
            + (f"审阅意见：{note}" if note else "")
        )
        fallback_checks = ["组长已验收通过", "作品正文已存档"]
        if not self.llm or not getattr(self.llm, "enabled", False):
            return fallback_title, fallback_summary, fallback_checks, "manual"
        text = ""
        try:
            text, _ = self.community.text_of(artifact.get("content_path"), artifact["filename"])
        except Exception:
            text = ""
        payload = {
            "任务": {
                "key": task.get("manifest_key"),
                "标题": task["title"],
                "验收标准": task.get("acceptance_criteria") or [],
            },
            "作品": {"文件名": artifact["filename"], "版本": artifact.get("version"), "正文": (text or "")[:8000]},
            "审阅": {"组长": leader["name"], "意见": note},
        }
        try:
            value = self.llm.json(
                system=ORGANIZE_SYSTEM,
                user=json.dumps(payload, ensure_ascii=False),
                schema_hint={"title": "成果标题", "summary": "一段摘要", "checks": ["核对项"]},
            )
        except Exception:
            value = None
        if isinstance(value, dict):
            title = str(value.get("title") or "").strip()[:80] or fallback_title
            summary = str(value.get("summary") or "").strip()[:300] or fallback_summary
            checks = [str(item).strip()[:120] for item in (value.get("checks") or []) if str(item).strip()][:4]
            return title, summary, checks or fallback_checks, getattr(self.llm, "model", "") or "model"
        return fallback_title, fallback_summary, fallback_checks, "manual"

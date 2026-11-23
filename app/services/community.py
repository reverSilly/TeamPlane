"""公共空间：项目参考资料库 / 产出成果仓库 / 草稿库。

三件东西共用一套「上传 → 落盘 → 记一行元数据」的流程，但准入规则不同：

* 参考资料：任何成员都能传，谁都能看、能下载。
* 成果仓库：组长提交直接入库；成员提交先由 Agent 给出审阅建议，组长点「通过」才进仓库。
* 草稿库：任何成员都能起一份草稿，后续提交自动升版本，并给每个版本写「这一版改了什么」。

Agent 只做建议，不替人做准入决定 —— 与计划草稿、变更预览同一条规矩。
"""
from __future__ import annotations

import difflib
from pathlib import Path
from typing import Any

from app.services.document_text import extract
from app.utils import dumps, iso, loads, new_id, safe_filename

PLAIN_SUFFIXES = {".txt", ".md", ".csv", ".tsv", ".json", ".py", ".js", ".ts", ".html", ".css", ".sql", ".yml", ".yaml"}
MAX_BYTES = 16 * 1024**2
MAX_CHARS = 12000

DELIVERABLE_STATUS = {
    "pending": "待组长确认",
    "approved": "已入库",
    "rejected": "未通过",
}

REVIEW_SYSTEM = (
    "你是课程项目的成果审阅助手。你只根据上传文件的正文片段做判断，"
    "不推测作者投入的时间、态度或能力。缺证据不等于没做事。"
    "输出 JSON：state 取 pass 或 revise，summary 两三句话说明「能验收什么、还缺什么」，"
    "checks 三条以内、每条一句话的具体建议。"
)

NOTE_SYSTEM = (
    "你是版本比对助手。给你同一个草稿的两个版本正文，用两三句话中文说明这一版相对上一版"
    "具体改了什么（新增/删掉了哪些内容、结构如何变化），不要评价好坏，不要编造没出现的内容。"
)


class CommunityService:
    def __init__(self, repository, artifact_dir: str | Path, llm=None) -> None:
        self.repo = repository
        self.artifact_dir = Path(artifact_dir)
        self.llm = llm

    # ------------------------------------------------------------ 基础读写
    def _member(self, project_id: str, member_id: str) -> dict[str, Any]:
        member = self.repo.require_member(member_id)
        if member["project_id"] != project_id:
            raise PermissionError("这个身份不属于当前项目")
        return member

    def _store(self, project_id: str, bucket: str, filename: str, raw: bytes) -> Path:
        directory = self.artifact_dir / project_id / "community" / bucket
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{new_id('f')}_{safe_filename(filename)}"
        target.write_bytes(raw)
        return target

    def _text_of(self, path: Path | None, filename: str) -> tuple[str, str]:
        if path is None or not path.is_file():
            return "", "没有可读正文"
        suffix = Path(filename).suffix.lower()
        if suffix in PLAIN_SUFFIXES:
            try:
                text = path.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                return "", "文件读不出来，请人工查看"
            text = text.strip()
            if not text:
                return "", "文件是空的"
            return text[:MAX_CHARS], "" if len(text) <= MAX_CHARS else "仅取前 12000 字"
        text, note = extract(path, suffix)
        return (text or "")[:MAX_CHARS], note or ""

    def text_of(self, path: str | Path | None, filename: str) -> tuple[str, str]:
        """Public read-only helper for tools that only need the body."""
        return self._text_of(Path(path) if path else None, filename)

    # ------------------------------------------------------------ 参考资料库
    def docs(self, project_id: str) -> list[dict[str, Any]]:
        return self.repo._all(
            "SELECT * FROM project_docs WHERE project_id=? ORDER BY created_at DESC",
            (project_id,),
        )

    def add_doc(
        self,
        project_id: str,
        member_id: str,
        *,
        filename: str,
        raw: bytes,
        title: str = "",
    ) -> dict[str, Any]:
        member = self._member(project_id, member_id)
        if len(raw) > MAX_BYTES:
            raise ValueError("单个文件上限为 16 MiB")
        if not raw:
            raise ValueError("文件是空的")
        name = safe_filename(filename or "资料")
        path = self._store(project_id, "docs", name, raw)
        text, _note = self._text_of(path, name)
        doc = {
            "id": new_id("doc"),
            "project_id": project_id,
            "title": (title or Path(name).stem)[:120],
            "filename": name,
            "content_path": str(path),
            "content_type": (Path(name).suffix.lower().lstrip(".")) or "bin",
            "size_bytes": len(raw),
            "char_count": len(text),
            "uploaded_by": member["id"],
            "uploaded_by_name": member["name"],
            "created_at": iso(),
        }
        self.repo._write(
            """INSERT INTO project_docs
               (id,project_id,title,filename,content_path,content_type,size_bytes,char_count,
                uploaded_by,uploaded_by_name,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                doc["id"],
                doc["project_id"],
                doc["title"],
                doc["filename"],
                doc["content_path"],
                doc["content_type"],
                doc["size_bytes"],
                doc["char_count"],
                doc["uploaded_by"],
                doc["uploaded_by_name"],
                doc["created_at"],
            ),
        )
        return doc

    def update_doc(
        self,
        doc_id: str,
        member_id: str,
        *,
        title: str | None = None,
        filename: str | None = None,
        content: str | None = None,
        raw: bytes | None = None,
    ) -> dict[str, Any]:
        """Edit an existing reference document in place.

        Only the original uploader or the project leader may rewrite it: the
        document is shared by the whole team, so an edit is a visible act, not
        a private draft. A new file is written and the row points at it, which
        keeps the old bytes on disk for whoever already downloaded them.
        """
        row = self.doc_path(doc_id)
        member = self._member(row["project_id"], member_id)
        if member.get("role") != "leader" and row.get("uploaded_by") != member["id"]:
            raise PermissionError("只有上传者本人或组长能改这份资料")
        if raw is None:
            if content is None:
                raise ValueError("没有要保存的内容")
            raw = str(content).encode("utf-8")
        if len(raw) > MAX_BYTES:
            raise ValueError("单个文件上限为 16 MiB")
        if not raw:
            raise ValueError("文件是空的")
        name = safe_filename(filename or row["filename"] or "资料")
        path = self._store(row["project_id"], "docs", name, raw)
        text, _note = self._text_of(path, name)
        new_title = (title if title is not None else row.get("title") or Path(name).stem)[:120]
        self.repo._write(
            """UPDATE project_docs
               SET title=?, filename=?, content_path=?, content_type=?, size_bytes=?, char_count=?
               WHERE id=?""",
            (
                new_title,
                name,
                str(path),
                (Path(name).suffix.lower().lstrip(".")) or "bin",
                len(raw),
                len(text),
                doc_id,
            ),
        )
        self.repo.add_event(
            project_id=row["project_id"],
            event_type="community.doc_updated",
            actor=f"human:{member_id}",
            payload={"doc_id": doc_id, "filename": name, "title": new_title},
        )
        return self.doc_path(doc_id)

    def doc_path(self, doc_id: str) -> dict[str, Any]:
        row = self.repo._one("SELECT * FROM project_docs WHERE id=?", (doc_id,))
        if not row:
            raise KeyError("资料不存在")
        return row

    # ------------------------------------------------------------ 成果仓库
    def _authors_by_task(self, project_id: str) -> dict[str, list[dict[str, str]]]:
        """每个任务提交过草稿的人，按第一次提交时间排序。

        成果最终由组长代归档，`submitted_by` 会变成组长；作者要看
        submission_links 里真实提交过的人，而不是最后按按钮的人。
        """
        rows = self.repo._all(
            """
            SELECT s.task_id, s.member_id, m.name, MIN(s.created_at) AS first_at
              FROM submission_links s
              JOIN members m ON m.id = s.member_id
             WHERE s.project_id=?
             GROUP BY s.task_id, s.member_id
             ORDER BY s.task_id, first_at
            """,
            (project_id,),
        )
        out: dict[str, list[dict[str, str]]] = {}
        for row in rows:
            out.setdefault(row["task_id"], []).append(
                {"id": row["member_id"], "name": row["name"]}
            )
        return out

    def _decorate_authors(
        self,
        row: dict[str, Any],
        authors_by_task: dict[str, list[dict[str, str]]],
    ) -> dict[str, Any]:
        explicit_origin = row.get("origin_member_id") or ""
        found = list(authors_by_task.get(row.get("task_id") or "", []))
        authors: list[dict[str, str]] = []
        seen: set[str] = set()
        if explicit_origin:
            origin_name = (
                row.get("origin_member_name")
                or row.get("submitted_by_name")
                or "成员"
            )
            authors.append({"id": explicit_origin, "name": origin_name})
            seen.add(explicit_origin)
        elif found:
            # 老数据没有 origin 列，但 submission_links 里有真实作者；
            # 不要用后补的 submitted_by（归档时是组长）冒充作者。
            authors.extend(found)
            seen.update(author["id"] for author in found)
        elif row.get("submitted_by"):
            authors.append({
                "id": row["submitted_by"],
                "name": row.get("submitted_by_name") or "成员",
            })
            seen.add(row["submitted_by"])
        for author in found:
            if author["id"] in seen:
                continue
            authors.append(author)
            seen.add(author["id"])
        origin_id = authors[0]["id"] if authors else ""
        origin_name = authors[0]["name"] if authors else "成员"
        row["origin_member_id"] = origin_id
        row["origin_member_name"] = origin_name
        row["authors"] = authors
        row["author_names"] = "、".join(author["name"] for author in authors)
        return row

    def deliverables(self, project_id: str, member_id: str | None = None) -> list[dict[str, Any]]:
        rows = self.repo._all(
            "SELECT * FROM deliverables WHERE project_id=? ORDER BY created_at DESC",
            (project_id,),
        )
        member = self.repo.require_member(member_id) if member_id else None
        authors_by_task = self._authors_by_task(project_id)
        out = []
        for row in rows:
            row = dict(row)
            row["checks"] = loads(row.pop("ai_checks_json", "[]"), []) or []
            row["status_label"] = DELIVERABLE_STATUS.get(row["status"], row["status"])
            row = self._decorate_authors(row, authors_by_task)
            row["can_review"] = bool(member and member["role"] == "leader" and row["status"] == "pending")
            owner_id = row["origin_member_id"] or row["submitted_by"]
            # 成员只看得到已入库的，以及自己那份还在等确认的。
            if member and member["role"] != "leader":
                if row["status"] != "approved" and owner_id != member["id"]:
                    continue
            out.append(row)
        return out

    def submit_deliverable(
        self,
        project_id: str,
        member_id: str,
        *,
        filename: str,
        raw: bytes,
        title: str = "",
        task_id: str = "",
        origin_member_id: str = "",
        connection=None,
    ) -> dict[str, Any]:
        member = self._member(project_id, member_id)
        origin = self._member(project_id, origin_member_id) if origin_member_id else member
        if len(raw) > MAX_BYTES:
            raise ValueError("单个文件上限为 16 MiB")
        if not raw:
            raise ValueError("文件是空的")
        name = safe_filename(filename or "成果")
        path = self._store(project_id, "deliverables", name, raw)
        text, note = self._text_of(path, name)
        is_leader = member["role"] == "leader"
        review = (
            {"state": "pass", "summary": "组长提交，按规则直接进入成果仓库。", "checks": [], "model": ""}
            if is_leader
            else self._review(member, name, text, note)
        )
        row = {
            "id": new_id("dlv"),
            "project_id": project_id,
            "task_id": task_id or None,
            "title": (title or Path(name).stem)[:120],
            "filename": name,
            "content_path": str(path),
            "size_bytes": len(raw),
            "char_count": len(text),
            "submitted_by": member["id"],
            "submitted_by_name": member["name"],
            "origin_member_id": origin["id"],
            "origin_member_name": origin["name"],
            "status": "approved" if is_leader else "pending",
            "ai_state": review["state"],
            "ai_summary": review["summary"],
            "ai_checks_json": dumps(review.get("checks") or []),
            "ai_model": review.get("model") or "",
            "reviewed_by": member["id"] if is_leader else None,
            "reviewed_at": iso() if is_leader else None,
            "review_note": "组长提交，直接入库" if is_leader else "",
            "created_at": iso(),
        }
        write = connection.execute if connection is not None else self.repo._write
        write(
            """INSERT INTO deliverables
               (id,project_id,task_id,title,filename,content_path,size_bytes,char_count,
                submitted_by,submitted_by_name,origin_member_id,origin_member_name,
                status,ai_state,ai_summary,ai_checks_json,ai_model,
                reviewed_by,reviewed_at,review_note,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                row["id"],
                row["project_id"],
                row["task_id"],
                row["title"],
                row["filename"],
                row["content_path"],
                row["size_bytes"],
                row["char_count"],
                row["submitted_by"],
                row["submitted_by_name"],
                row["origin_member_id"],
                row["origin_member_name"],
                row["status"],
                row["ai_state"],
                row["ai_summary"],
                row["ai_checks_json"],
                row["ai_model"],
                row["reviewed_by"],
                row["reviewed_at"],
                row["review_note"],
                row["created_at"],
            ),
        )
        return row if connection is not None else self._deliverable(row["id"])

    def _deliverable(self, deliverable_id: str) -> dict[str, Any]:
        row = self.repo._one("SELECT * FROM deliverables WHERE id=?", (deliverable_id,))
        if not row:
            raise KeyError("成果不存在")
        row = dict(row)
        row["checks"] = loads(row.pop("ai_checks_json", "[]"), []) or []
        row["status_label"] = DELIVERABLE_STATUS.get(row["status"], row["status"])
        return self._decorate_authors(row, self._authors_by_task(row["project_id"]))

    def decide_deliverable(
        self,
        deliverable_id: str,
        member_id: str,
        *,
        approved: bool,
        note: str = "",
    ) -> dict[str, Any]:
        row = self._deliverable(deliverable_id)
        member = self._member(row["project_id"], member_id)
        if member["role"] != "leader":
            raise PermissionError("只有组长可以确认成果入库")
        if row["status"] != "pending":
            raise ValueError("这条成果已经处理过了")
        self.repo._write(
            "UPDATE deliverables SET status=?, reviewed_by=?, reviewed_at=?, review_note=? WHERE id=?",
            ("approved" if approved else "rejected", member["id"], iso(), note.strip(), deliverable_id),
        )
        return self._deliverable(deliverable_id)

    def deliverable_path(self, deliverable_id: str) -> dict[str, Any]:
        return self._deliverable(deliverable_id)

    def _review(self, member, filename: str, text: str, note: str) -> dict[str, Any]:
        if not text:
            return {
                "state": "revise",
                "summary": f"能打开 {filename}，但取不到可读正文（{note or '格式不支持'}），组长需要看原件再决定。",
                "checks": ["补一份可复制文字的版本（docx/pdf/文本）"],
                "model": "",
            }
        if self.llm and getattr(self.llm, "enabled", False):
            payload = self.llm.json(
                system=REVIEW_SYSTEM,
                user=f"提交人：{member['name']}（{member['role']}）\n文件名：{filename}\n正文片段：\n{text[:6000]}",
                schema_hint={"state": "pass|revise", "summary": "string", "checks": ["string"]},
            )
            if isinstance(payload, dict) and payload.get("summary"):
                state = "pass" if str(payload.get("state")) == "pass" else "revise"
                checks = [str(item)[:160] for item in (payload.get("checks") or [])][:3]
                return {
                    "state": state,
                    "summary": str(payload["summary"])[:600],
                    "checks": checks,
                    "model": getattr(self.llm, "model", "") or "llm",
                }
        # 没有模型时的退化：只陈述可核对的事实，不给主观打分。
        return {
            "state": "revise",
            "summary": f"已读取 {filename}，共 {len(text)} 字。这里没有接模型，先按「需要人工看一眼」处理。",
            "checks": ["组长打开原件确认内容是否覆盖任务要求"],
            "model": "",
        }

    # ------------------------------------------------------------ 草稿库
    def drafts(self, project_id: str) -> list[dict[str, Any]]:
        rows = self.repo._all(
            "SELECT * FROM drafts WHERE project_id=? ORDER BY updated_at DESC",
            (project_id,),
        )
        out = []
        for row in rows:
            item = dict(row)
            item["versions"] = [
                dict(version)
                for version in self.repo._all(
                    "SELECT * FROM draft_versions WHERE draft_id=? ORDER BY version DESC",
                    (item["id"],),
                )
            ]
            item["latest"] = item["versions"][0] if item["versions"] else None
            out.append(item)
        return out

    def submit_draft(
        self,
        project_id: str,
        member_id: str,
        *,
        filename: str,
        raw: bytes,
        title: str = "",
        draft_id: str = "",
    ) -> dict[str, Any]:
        member = self._member(project_id, member_id)
        if len(raw) > MAX_BYTES:
            raise ValueError("单个文件上限为 16 MiB")
        if not raw:
            raise ValueError("文件是空的")
        name = safe_filename(filename or "草稿")
        path = self._store(project_id, "drafts", name, raw)
        text, note = self._text_of(path, name)
        now = iso()
        if not draft_id:
            draft = {
                "id": new_id("drf"),
                "project_id": project_id,
                "title": (title or Path(name).stem)[:120],
                "owner_id": member["id"],
                "owner_name": member["name"],
                "current_version": 1,
                "created_at": now,
                "updated_at": now,
            }
            self.repo._write(
                """INSERT INTO drafts (id,project_id,title,owner_id,owner_name,current_version,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    draft["id"],
                    draft["project_id"],
                    draft["title"],
                    draft["owner_id"],
                    draft["owner_name"],
                    draft["current_version"],
                    draft["created_at"],
                    draft["updated_at"],
                ),
            )
            version_note = "初版：首次提交。" + (f"（{note}）" if note else "")
            version = 1
        else:
            draft = self.repo._one("SELECT * FROM drafts WHERE id=?", (draft_id,))
            if not draft or draft["project_id"] != project_id:
                raise KeyError("草稿不存在")
            latest = self.repo._one(
                "SELECT * FROM draft_versions WHERE draft_id=? ORDER BY version DESC LIMIT 1",
                (draft_id,),
            )
            version = int(draft["current_version"]) + 1
            previous_text = ""
            if latest:
                previous_text, _ = self._text_of(
                    Path(latest["content_path"]) if latest.get("content_path") else None,
                    latest["filename"],
                )
            version_note = self._version_note(previous_text, text, name, note)
            self.repo._write(
                "UPDATE drafts SET current_version=?, updated_at=? WHERE id=?",
                (version, now, draft["id"]),
            )
        self.repo._write(
            """INSERT INTO draft_versions
               (id,draft_id,project_id,version,filename,content_path,size_bytes,char_count,note,
                uploaded_by,uploaded_by_name,model,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                new_id("drv"),
                draft["id"],
                project_id,
                version,
                name,
                str(path),
                len(raw),
                len(text),
                version_note,
                member["id"],
                member["name"],
                "llm" if (self.llm and getattr(self.llm, "enabled", False)) else "diff",
                now,
            ),
        )
        return self.draft(draft["id"])

    def draft(self, draft_id: str) -> dict[str, Any]:
        row = self.repo._one("SELECT * FROM drafts WHERE id=?", (draft_id,))
        if not row:
            raise KeyError("草稿不存在")
        item = dict(row)
        item["versions"] = [
            dict(version)
            for version in self.repo._all(
                "SELECT * FROM draft_versions WHERE draft_id=? ORDER BY version DESC",
                (draft_id,),
            )
        ]
        item["latest"] = item["versions"][0] if item["versions"] else None
        return item

    def draft_version(self, draft_id: str, version: int) -> dict[str, Any]:
        row = self.repo._one(
            "SELECT * FROM draft_versions WHERE draft_id=? AND version=?",
            (draft_id, version),
        )
        if not row:
            raise KeyError("这一版不存在")
        return row

    def _version_note(self, previous: str, current: str, filename: str, note: str) -> str:
        if not current:
            return "这一版取不到可读正文，只留了文件本身。"
        if not previous:
            return "这一版没有上一版正文可对比，请人工看一眼改动。" + (f"（{note}）" if note else "")
        if self.llm and getattr(self.llm, "enabled", False):
            payload = self.llm.json(
                system=NOTE_SYSTEM,
                user=f"文件名：{filename}\n\n上一版：\n{previous[:3000]}\n\n这一版：\n{current[:6000]}",
                schema_hint={"note": "string"},
            )
            if isinstance(payload, dict) and payload.get("note"):
                return str(payload["note"])[:500]
        return self._diff_note(previous, current)

    @staticmethod
    def _diff_note(previous: str, current: str) -> str:
        old_lines = previous.splitlines()
        new_lines = current.splitlines()
        added = removed = 0
        samples: list[str] = []
        for line in difflib.unified_diff(old_lines, new_lines, lineterm="", n=0):
            if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
                continue
            if line.startswith("+"):
                added += 1
                if len(samples) < 3:
                    samples.append("新增：" + line[1:].strip()[:60])
            elif line.startswith("-"):
                removed += 1
        delta = f"这一版新增 {added} 行、删掉 {removed} 行（共 {len(new_lines)} 行）。"
        return delta + (" " + "；".join(samples) if samples else "")

    # ------------------------------------------------------------ 示例内容
    def seed_sample(self, project_id: str, member_id: str) -> dict[str, Any]:
        """给空项目灌一小份示例内容，方便演示时一眼看懂三个库怎么用。"""
        member = self._member(project_id, member_id)
        current = self.overview(project_id, member_id)
        if any((current.get("stats") or {}).values()):
            return current
        doc_text = (
            "# 课程大纲与验收要点（示例）\n\n"
            "- 第 5 周：需求与数据契约\n- 第 7 周：核心流程实现\n- 第 9 周：演示与答辩\n\n"
            "验收要求：每条任务都要有可下载的产出物，结论必须能追溯到证据。\n"
        )
        self.add_doc(
            project_id,
            member["id"],
            filename="示例-课程大纲.md",
            raw=doc_text.encode("utf-8"),
            title="课程大纲与验收要点（示例）",
        )
        self.submit_deliverable(
            project_id,
            member["id"],
            filename="示例-需求与验收清单.md",
            raw=(
                "# 需求与验收清单（示例）\n\n"
                "| 模块 | 验收标准 |\n| --- | --- |\n"
                "| 发布 | 能上传图片并保存成功 |\n| 检索 | 关键词 + 类别组合可命中 |\n"
                "| 认领 | 认领后状态可追踪，重复认领被拒 |\n"
            ).encode("utf-8"),
            title="需求与验收清单（示例）",
        )
        first = self.submit_draft(
            project_id,
            member["id"],
            filename="示例-方案草稿_v1.md",
            raw="# 方案草稿（示例）\n\n1. 先用小样本跑通主流程\n2. 再补异常分支\n".encode("utf-8"),
            title="方案草稿（示例）",
        )
        self.submit_draft(
            project_id,
            member["id"],
            filename="示例-方案草稿_v2.md",
            raw=(
                "# 方案草稿（示例）\n\n1. 先用小样本跑通主流程\n2. 再补异常分支\n"
                "3. 补一条回滚方案：数据异常时按日期回滚到上一版\n"
            ).encode("utf-8"),
            title="方案草稿（示例）",
            draft_id=first["id"],
        )
        return self.overview(project_id, member_id)

    # ------------------------------------------------------------ 汇总
    def overview(self, project_id: str, member_id: str | None = None) -> dict[str, Any]:
        self.repo.require_project(project_id)
        docs = self.docs(project_id)
        deliverables = self.deliverables(project_id, member_id)
        drafts = self.drafts(project_id)
        return {
            "docs": docs,
            "deliverables": deliverables,
            "drafts": drafts,
            "stats": {
                "docs": len(docs),
                "approved": sum(item["status"] == "approved" for item in deliverables),
                "pending": sum(item["status"] == "pending" for item in deliverables),
                "drafts": len(drafts),
                "versions": sum(len(item["versions"]) for item in drafts),
            },
        }

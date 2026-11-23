"""计划草稿 → 审批发布。

设计上只有一条规矩：**任何 agent 生成的计划都不能直接改任务板**，它只能写一份
草稿（plan_proposals，status=draft）。人看一眼、改两笔，按「发布」才真正落库，
按「取消」就什么也不发生。这样「agent 自动化」和「人保留最终解释权」不打架。

草稿的 payload 形状固定：

    {"summary": "...",
     "tasks": [{"key": "T1", "title": "...", "description": "...",
                "estimated_hours": 4, "due_at": "2026-11-24T12:00:00+00:00",
                "depends_on": [], "acceptance_checks": ["..."],
                "required_skills": ["..."], "owner_id": "mbr_x" | null}]}
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from app.agents.llm import LLMClient
from app.models import ManifestTask, ProjectManifest, ProjectStatus
from app.utils import UTC, iso, parse_iso, utcnow

GENERIC_PHASES = (
    ("需求与资料梳理", "确认要交付什么、验收标准是什么，把散落的资料收拢成一份可引用的说明。"),
    ("方案设计与拆分", "把目标拆成可执行步骤，定下各步骤的输入输出与依赖关系。"),
    ("主体执行", "按方案真正产出内容：分析、写作、编码或数据处理。"),
    ("整合与自查", "把各部分拼成完整交付物，按验收标准逐条自查并修正。"),
    ("交付与复盘", "打包交付、写清结论与后续建议，记录这次哪里做得好、哪里要改。"),
)

ANALYST_SYSTEM = (
    "你是 TeamPlane 的项目计划分析师。用户会给你一个学生小组项目的说明、截止时间与成员情况。"
    "请把它拆成 3-7 个可验收的任务：每个任务有明确产出物、能在 1-3 天内完成、"
    "任务之间有真实的前后依赖。只输出结构化 JSON，不要解释。"
    "不要虚构成员姓名，不要写对个人的评价。"
)


class PlanLocked(RuntimeError):
    """计划已经产生了产物，不能再被整份计划替换。"""


class PlanProposalService:
    """计划草稿的生成、编辑、发布与取消。"""

    def __init__(self, repo, llm: LLMClient | None = None):
        self.repo = repo
        self.llm = llm

    # ------------------------------------------------------------------ 读取
    def list(self, project_id: str, status: str | None = None) -> list[dict[str, Any]]:
        return self.repo.list_plan_proposals(project_id, status=status)

    def latest_draft(self, project_id: str) -> dict[str, Any] | None:
        drafts = self.repo.list_plan_proposals(project_id, status="draft")
        return drafts[0] if drafts else None

    # ------------------------------------------------------------ 生成草稿
    def analyze(
        self,
        project_id: str,
        *,
        instruction: str = "",
        author: str = "agent:plan-assistant",
        source: str = "agent",
    ) -> dict[str, Any]:
        """让分析师读项目说明，产出「待发布」的计划草稿。"""
        project = self.repo.require_project(project_id)
        members = [
            member
            for member in self.repo.list_members(project_id)
            if member.get("role") != "observer"
        ]
        deadline = parse_iso(project["deadline"]) or (utcnow() + timedelta(days=14))
        payload = self._ask_llm(project, members, deadline, instruction)
        if not payload or not isinstance(payload.get("tasks"), list) or not any(
            isinstance(item, dict) and str(item.get("title") or "").strip()
            for item in payload["tasks"]
        ):
            payload = self._heuristic(project, members, deadline)
            source = "template"
        else:
            payload["tasks"] = [item for item in payload["tasks"] if isinstance(item, dict)]
        tasks = self._normalize_tasks(payload.get("tasks") or [], deadline)
        summary = str(payload.get("summary") or "").strip() or (
            f"按项目说明拆成 {len(tasks)} 个可验收任务，截止 {deadline:%m-%d}。"
        )
        return self.create(
            project_id,
            tasks,
            summary=summary,
            title=f"{project['title']} · 计划草案",
            source=source,
            author=author,
            note=instruction,
        )

    def create(
        self,
        project_id: str,
        tasks: list[dict[str, Any]],
        *,
        title: str = "",
        summary: str = "",
        source: str = "agent",
        author: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        project = self.repo.require_project(project_id)
        # 人工导入也要遵守项目截止时间，否则贴进来的日期可以早于今天、晚于 deadline。
        clean = self._normalize_tasks(tasks, parse_iso(project.get("deadline")))
        if not clean:
            raise ValueError("计划里至少需要一个任务")
        self._supersede_drafts(project_id)
        proposal = self.repo.add_plan_proposal(
            project_id=project_id,
            kind="manifest",
            title=title or "计划草案",
            summary=summary,
            payload={"summary": summary, "tasks": clean},
            source=source,
            author=author,
            note=note,
        )
        self.repo.add_event(
            project_id=project_id,
            event_type="plan.drafted",
            actor=author or "agent:plan-assistant",
            payload={
                "proposal_id": proposal["id"],
                "task_count": len(clean),
                "source": source,
            },
        )
        return proposal

    def _supersede_drafts(self, project_id: str) -> None:
        """新草稿生成时，把旧的待审批草稿标记为已作废。

        否则每次「再分析一次」都会多一张卡片，用户不知道该改哪一份；
        作废而不是删除，是为了让审计里还能查到当时提过什么。
        """
        for stale in self.repo.list_plan_proposals(project_id, status="draft"):
            self.repo.update_plan_proposal(stale["id"], status="superseded")

    def import_text(
        self,
        project_id: str,
        text: str,
        *,
        author: str = "human:leader",
    ) -> dict[str, Any]:
        """人工导入：贴 JSON、贴表格、贴清单都能读。"""
        tasks = self._parse_import(text)
        if not tasks:
            raise ValueError("没有从内容里读出任务，请贴 JSON 或每行一个任务")
        # 「标题｜负责人姓名｜截止」这种写法里负责人是名字，落库前换成成员 id。
        members = {member["name"]: member["id"] for member in self.repo.list_members(project_id)}
        for task in tasks:
            name = str(task.pop("owner_name", "") or "").strip()
            if name and not task.get("owner_id"):
                task["owner_id"] = members.get(name)
        return self.create(
            project_id,
            tasks,
            title="人工导入的计划",
            summary=f"从粘贴内容导入 {len(tasks)} 个任务",
            source="human",
            author=author,
            note=text[:2000],
        )

    def update(self, proposal_id: str, **fields: Any) -> dict[str, Any]:
        row = self.repo.require_plan_proposal(proposal_id)
        if row["status"] != "draft":
            raise ValueError("只有草稿可以修改")
        patch: dict[str, Any] = {}
        if "title" in fields and fields["title"] is not None:
            patch["title"] = str(fields["title"])
        if "summary" in fields and fields["summary"] is not None:
            patch["summary"] = str(fields["summary"])
        if "tasks" in fields and fields["tasks"] is not None:
            tasks = self._normalize_tasks(fields["tasks"], None)
            if not tasks:
                raise ValueError("计划里至少需要一个任务")
            payload = dict(row.get("payload") or {})
            payload["tasks"] = tasks
            payload["summary"] = patch.get("summary", payload.get("summary", ""))
            patch["payload"] = payload
        return self.repo.update_plan_proposal(proposal_id, **patch)

    def cancel(self, proposal_id: str, note: str = "") -> dict[str, Any]:
        row = self.repo.require_plan_proposal(proposal_id)
        if row["status"] != "draft":
            raise ValueError("只有草稿可以取消")
        updated = self.repo.update_plan_proposal(
            proposal_id, status="cancelled", note=note or row.get("note", "")
        )
        self.repo.add_event(
            project_id=row["project_id"],
            event_type="plan.cancelled",
            actor="human:leader",
            payload={"proposal_id": proposal_id, "note": note},
        )
        return updated

    # ------------------------------------------------------------- 发布落库
    def publish(self, proposal_id: str) -> dict[str, Any]:
        row = self.repo.require_plan_proposal(proposal_id)
        if row["status"] != "draft":
            raise ValueError("这份计划已经处理过了")
        project_id = row["project_id"]
        project = self.repo.require_project(project_id)
        existing = self.repo.list_tasks(project_id)
        if any(self.repo.latest_artifact(task["id"]) for task in existing):
            raise PlanLocked("任务已经有产物提交，不能再整份替换计划；请逐条调整任务")
        tasks = (row.get("payload") or {}).get("tasks") or []
        if not tasks:
            raise ValueError("草稿里没有任务")
        deadline = parse_iso(project["deadline"]) or (utcnow() + timedelta(days=14))

        owners = {
            str(task.get("key") or ""): task.get("owner_id")
            for task in tasks
            if task.get("owner_id")
        }
        eligible = {m["id"] for m in self.repo.list_members(project_id) if m["role"] != "observer"}
        if set(owners.values()) - eligible:
            raise ValueError("草稿包含不属于本组的负责人，请修改草稿后再发布")
        manifest = self._manifest(project, tasks, row.get("summary") or "", deadline)
        self.repo.delete_tasks(project_id)
        for spec in manifest.tasks:
            task = self.repo.create_task(
                project_id=project_id,
                manifest_key=spec.id,
                title=spec.title,
                description=spec.description,
                status="proposed",
                dependencies=spec.depends_on,
                required_skills=spec.required_skills,
                acceptance_criteria=spec.acceptance_checks,
                estimated_hours=spec.estimated_hours,
                due_at=iso(spec.due_at) if spec.due_at else None,
                evidence_due_at=iso(spec.evidence_due_at) if spec.evidence_due_at else None,
            )
            owner = owners.get(spec.id)
            if owner:
                self.repo.update_task(task["id"], owner_id=owner, status="assigned")

        tasks_now = self.repo.list_tasks(project_id)
        all_owned = bool(tasks_now) and all(task.get("owner_id") for task in tasks_now)
        self.repo.update_project(
            project_id,
            status=ProjectStatus.ACTIVE.value,
            manifest_json=manifest.model_dump_json(),
            manifest_approved_at=iso(),
            assignment_approved_at=iso() if all_owned else None,
        )
        updated = self.repo.update_plan_proposal(
            proposal_id, status="published", published_at=iso()
        )
        self.repo.add_event(
            project_id=project_id,
            event_type="plan.published",
            actor="human:leader",
            payload={
                "proposal_id": proposal_id,
                "task_count": len(tasks_now),
                "assigned": all_owned,
                "source": row.get("source"),
            },
        )
        return {"proposal": updated, "tasks": tasks_now, "manifest": manifest.model_dump(mode="json")}

    # ------------------------------------------------------------ 内部工具
    def _manifest(
        self, project: dict[str, Any], tasks: list[dict[str, Any]], summary: str, deadline: datetime
    ) -> ProjectManifest:
        specs = []
        for index, task in enumerate(tasks):
            key = str(task.get("key") or f"T{index + 1}")
            due = parse_iso(task.get("due_at")) or (deadline - timedelta(days=max(0, len(tasks) - index - 1)))
            specs.append(
                ManifestTask.model_validate(
                    {
                        "id": key,
                        "title": task["title"],
                        "description": task.get("description") or task["title"],
                        "depends_on": [k for k in task.get("depends_on") or [] if k],
                        "required_skills": task.get("required_skills") or [],
                        "estimated_hours": float(task.get("estimated_hours") or 4.0),
                        "due_at": iso(due),
                        "evidence_due_at": iso(due - timedelta(hours=6)),
                        "acceptance_checks": task.get("acceptance_checks") or [],
                        "deliverables": [],
                        "output_contract_id": None,
                        "release_policy": "leader_gate",
                    }
                )
            )
        try:
            return ProjectManifest(
                title=project["title"],
                course=project.get("course") or "",
                summary=summary,
                deadline=deadline,
                tasks=specs,
            )
        except Exception as exc:  # noqa: BLE001 - 交给上层变成可读的 400
            raise ValueError(f"计划结构有问题：{exc}") from exc

    @staticmethod
    def _clamp_due(due_at: str | None, deadline: datetime | None) -> str | None:
        """把模型给的截止时间夹进「12 小时后 … 项目截止」这一段。

        实测交大网关的模型会把任务排到项目开始之前（甚至过去某天），
        草稿上出现「11/06 截止」这种日期时用户第一反应是不信任整份计划。
        夹一下比在提示词里反复叮嘱更可靠。
        """
        when = parse_iso(due_at) if due_at else None
        if when is None:
            return due_at
        if when.tzinfo is None:  # 「2030-01-20」这种没带时区的写法按 UTC 处理
            when = when.replace(tzinfo=UTC)
        if deadline and deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        floor = utcnow() + timedelta(hours=12)
        if deadline and when > deadline:
            when = deadline
        if when < floor:
            when = min(floor, deadline) if deadline else floor
        return iso(when)

    def _normalize_tasks(
        self, tasks: list[dict[str, Any]], deadline: datetime | None
    ) -> list[dict[str, Any]]:
        clean: list[dict[str, Any]] = []
        seen: set[str] = set()
        for index, raw in enumerate(tasks or []):
            if not isinstance(raw, dict):
                continue
            title = str(raw.get("title") or raw.get("name") or "").strip()
            if not title:
                continue
            key = str(raw.get("key") or raw.get("id") or f"T{index + 1}").strip() or f"T{index + 1}"
            while key in seen:
                key = f"{key}_"
            seen.add(key)
            hours = raw.get("estimated_hours", raw.get("hours"))
            try:
                hours = float(hours) if hours not in (None, "") else 4.0
            except (TypeError, ValueError):
                hours = 4.0
            if hours <= 0:
                hours = 4.0
            depends = [str(dep) for dep in (raw.get("depends_on") or []) if dep]
            checks = [str(item) for item in (raw.get("acceptance_checks") or []) if str(item).strip()]
            skills = [str(item) for item in (raw.get("required_skills") or []) if str(item).strip()]
            due_at = raw.get("due_at")
            if deadline and not due_at:
                now = utcnow()
                span = max((deadline - now).total_seconds(), 3600)
                planned = now + timedelta(seconds=span * (index + 1) / max(len(tasks), 1))
                due_at = iso(min(planned, deadline))
            due_at = self._clamp_due(due_at, deadline)
            clean.append(
                {
                    "key": key,
                    "title": title[:120],
                    "description": str(raw.get("description") or "").strip()[:1000],
                    "estimated_hours": hours,
                    "due_at": due_at,
                    "depends_on": depends,
                    "acceptance_checks": checks,
                    "required_skills": skills,
                    "owner_id": raw.get("owner_id") or None,
                }
            )
        return clean

    def _ask_llm(
        self,
        project: dict[str, Any],
        members: list[dict[str, Any]],
        deadline: datetime,
        instruction: str,
    ) -> dict[str, Any] | None:
        if not self.llm or not getattr(self.llm, "enabled", False):
            return None
        roster = "、".join(
            f"{member['name']}（每周 {member.get('available_hours') or 0} 小时）" for member in members
        ) or "尚未添加成员"
        user = (
            f"项目名称：{project['title']}\n"
            f"课程/场景：{project.get('course') or '未注明'}\n"
            f"最终截止：{iso(deadline)}\n"
            f"成员：{roster}\n"
            f"项目说明：\n{(project.get('brief') or '')[:4000]}\n\n"
            + (f"补充要求：{instruction}\n\n" if instruction else "")
            + "请给出计划草稿。任务 3-7 个，按执行顺序排列，due_at 用 ISO-8601 且不晚于最终截止。"
        )
        payload = self.llm.json(
            system=ANALYST_SYSTEM,
            user=user,
            schema_hint={
                "summary": "string",
                "tasks": [
                    {
                        "key": "T1",
                        "title": "string",
                        "description": "string",
                        "estimated_hours": 4,
                        "due_at": "ISO-8601",
                        "depends_on": [],
                        "acceptance_checks": ["string"],
                        "required_skills": ["python"],
                    }
                ],
            },
        )
        return payload if isinstance(payload, dict) else None

    def _heuristic(
        self, project: dict[str, Any], members: list[dict[str, Any]], deadline: datetime
    ) -> dict[str, Any]:
        """没有模型时的可用退化：按项目说明行 + 通用阶段拼出一份能改的草稿。"""
        lines = [
            line.strip(" -•\t0123456789.、")
            for line in (project.get("brief") or "").splitlines()
            if len(line.strip()) > 6
        ]
        titles: list[tuple[str, str]] = []
        for line in lines[:4]:
            titles.append((line[:40], line[:300]))
        for name, description in GENERIC_PHASES:
            if len(titles) >= 5:
                break
            titles.append((name, description))
        now = utcnow()
        total = max((deadline - now).total_seconds(), 3600)
        tasks = []
        for index, (title, description) in enumerate(titles[:6]):
            tasks.append(
                {
                    "key": f"T{index + 1}",
                    "title": title,
                    "description": description,
                    "estimated_hours": 4.0,
                    "due_at": iso(
                        min(now + timedelta(seconds=total * (index + 1) / len(titles[:6])), deadline)
                    ),
                    "depends_on": [f"T{index}"] if index else [],
                    "acceptance_checks": [
                        "产出物能直接打开阅读，不是一句「已完成」",
                        "覆盖任务说明里要求的每一项内容",
                    ],
                }
            )
        return {
            "summary": f"按项目说明与通用阶段整理出 {len(tasks)} 个任务，等组长确认。",
            "tasks": tasks,
        }

    def _parse_import(self, text: str) -> list[dict[str, Any]]:
        raw = (text or "").strip()
        if not raw:
            return []
        if raw.startswith("{") or raw.startswith("["):
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(f"JSON 解析失败：{exc}") from exc
            if isinstance(data, dict):
                data = data.get("tasks") or data.get("plan") or []
            return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []
        tasks: list[dict[str, Any]] = []
        for line in raw.splitlines():
            stripped = line.strip().lstrip("-*•·0123456789.）、) \t")
            if len(stripped) < 2:
                continue
            parts = [
                part.strip() for part in stripped.replace("｜", "|").replace("\t", "|").split("|")
            ]
            task: dict[str, Any] = {"title": parts[0][:120]}
            if len(parts) > 1 and parts[1]:
                task["owner_name"] = parts[1]
            if len(parts) > 2 and parse_iso(parts[2]):
                task["due_at"] = parts[2]
            if len(parts) > 3:
                try:
                    task["estimated_hours"] = float(parts[3].replace("h", "").replace("小时", ""))
                except ValueError:
                    pass
            if len(parts) > 4 and parts[4]:
                task["acceptance_checks"] = [
                    item.strip() for item in parts[4].split("；") if item.strip()
                ]
            tasks.append(task)
        return tasks

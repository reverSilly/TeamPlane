"""Leader-side manual plan edits: add / adjust / drop a single task.

The publish flow replaces a whole plan at once and is deliberately blocked once
any artifact exists (PlanProposalService.publish -> PlanLocked, whose message
tells the leader to "逐条调整任务" — which had no implementation until now). With
only publish available, fixing one stale task meant discarding the whole plan.

Everything here is a direct human edit: it applies immediately, but it writes a
reconciliation event and bumps spec_revision, so downstream files never drift
silently.
"""
from __future__ import annotations

from typing import Any

from app.models import ProjectManifest
from app.utils import UTC, dumps, iso, loads, parse_iso, utcnow

SPEC_FIELDS = {"title", "description", "depends_on", "acceptance_checks"}
EDITABLE = SPEC_FIELDS | {"due_at", "estimated_hours", "owner_id", "manifest_key"}


class PlanEditor:
    def __init__(self, repo):
        self.repo = repo

    # ------------------------------------------------------------ 权限与校验
    def _leader(self, project_id: str, member_id: str) -> dict[str, Any]:
        member = self.repo.require_member(member_id)
        if member["project_id"] != project_id:
            raise PermissionError("这名成员不属于这个项目")
        if member.get("role") != "leader":
            raise PermissionError("只有组长可以手工调整计划")
        return member

    def _project(self, project_id: str) -> dict[str, Any]:
        return self.repo.require_project(project_id)

    def _deadline(self, project: dict[str, Any]):
        when = parse_iso(project.get("deadline")) or utcnow()
        return when if when.tzinfo else when.replace(tzinfo=UTC)

    def _check_due(self, value: Any, project: dict[str, Any]) -> str | None:
        if value in (None, ""):
            return None
        when = parse_iso(str(value))
        if when is None:
            raise ValueError("截止时间格式看不懂，请用 2026-12-01 这种写法")
        # A date typed as "2030-01-20" arrives naive. It means that calendar day
        # where the project lives, not UTC midnight — otherwise a task due on the
        # deadline day itself looked 8 hours late under a +08:00 project.
        deadline = self._deadline(project)
        if when.tzinfo is None:
            when = when.replace(tzinfo=deadline.tzinfo or UTC)
        # The date picker means "by the end of that day". A task due on the
        # project's own deadline day is therefore fine even though 23:59 is
        # technically a few hours after a mid-day deadline instant.
        same_day = when.astimezone(deadline.tzinfo).date() == deadline.astimezone(
            deadline.tzinfo
        ).date()
        if when > deadline and not same_day:
            raise ValueError("截止时间不能晚于项目截止时间")
        return iso(when)

    def _check_hours(self, value: Any) -> float:
        hours = 4.0 if value in (None, "") else float(value)
        if hours <= 0:
            raise ValueError("预估工时必须大于 0")
        if hours > 200:
            raise ValueError("单条任务工时上限 200 小时，请拆小一点")
        return round(hours, 1)

    def _name(self, value: Any) -> str:
        title = (value or "").strip()
        if not title:
            raise ValueError("任务名称不能为空")
        if len(title) > 120:
            raise ValueError("任务名称请控制在 120 字以内")
        return title

    def _owner(self, project_id: str, owner_id: Any) -> str | None:
        if not owner_id:
            return None
        member = self.repo.require_member(str(owner_id))
        if member["project_id"] != project_id:
            raise ValueError("负责人不是这个项目的成员")
        return member["id"]

    def _keys(self, tasks: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        return {task.get("manifest_key") or task["id"]: task for task in tasks}

    def _next_key(self, tasks: list[dict[str, Any]]) -> str:
        used = {(task.get("manifest_key") or "") for task in tasks}
        index = len(tasks) + 1
        while f"T{index}" in used:
            index += 1
        return f"T{index}"

    def _dependencies(
        self, value: Any, keys: dict[str, dict[str, Any]], *, allow: str = ""
    ) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            items = [part.strip() for part in value.replace("，", ",").split(",")]
        else:
            items = [str(part).strip() for part in value]
        deps = [item for item in dict.fromkeys(items) if item]
        unknown = [item for item in deps if item not in keys and item != allow]
        if unknown:
            raise ValueError(f"依赖的任务不存在：{'、'.join(unknown)}")
        return deps

    def _checks(self, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            text = value.replace("；", ";").replace("\n", ";")
            parts = [part.strip() for part in text.split(";")]
        else:
            parts = [str(part).strip() for part in value]
        return [part for part in parts if part][:12]

    # ----------------------------------------------------------- 清单与规约
    def _manifest(self, project: dict[str, Any], tasks: list[dict[str, Any]]) -> dict[str, Any]:
        """Rebuild the spec from the task board, keeping whatever the project already had."""
        # Repository._decode already turns manifest_json into a decoded dict under
        # "manifest"; only parse when a caller handed us the raw JSON string.
        current = project.get("manifest")
        if current is None:
            current = project.get("manifest_json")
        if isinstance(current, str):
            current = loads(current, {})
        current = dict(current or {})
        try:
            ProjectManifest.model_validate(current)
            base: dict[str, Any] = dict(current)
        except Exception:
            deadline = project.get("deadline") or iso(utcnow())
            # 任务板被清空是合法状态：没有规约比留一份过期规约更诚实。
            base = {
                "schema_version": "0.1",
                "title": project.get("title") or "未命名项目",
                "course": project.get("course") or "",
                "summary": project.get("brief") or "",
                "deadline": deadline,
                "requirements": [],
                "contracts": [],
                "tasks": [],
                "deliverables": [],
            }
        specs: list[dict[str, Any]] = []
        for task in tasks:
            key = task.get("manifest_key") or task["id"]
            previous = next(
                (spec for spec in base.get("tasks") or [] if spec.get("id") == key), {}
            )
            specs.append(
                {
                    **previous,
                    "id": key,
                    "title": task["title"],
                    "description": task.get("description") or "",
                    "release_policy": task.get("release_policy") or "leader_gate",
                    "depends_on": list(task.get("dependencies") or []),
                    "required_skills": list(task.get("required_skills") or []),
                    "estimated_hours": task.get("estimated_hours") or 4.0,
                    "due_at": task.get("due_at"),
                    "evidence_due_at": task.get("evidence_due_at"),
                    "acceptance_checks": list(task.get("acceptance_criteria") or []),
                    "deliverables": previous.get("deliverables") or [],
                    "output_contract_id": task.get("output_contract_id"),
                }
            )
        if not specs:
            return {}
        base["tasks"] = specs
        known = {spec["id"] for spec in specs}
        # A contract naming a task we just dropped would fail validation.
        base["contracts"] = [
            contract
            for contract in base.get("contracts") or []
            if contract.get("producer_task") in known
            and all(item in known for item in contract.get("consumer_tasks") or [])
        ]
        try:
            ProjectManifest.model_validate(base)
        except Exception as exc:
            raise ValueError(f"这次改动会让计划自相矛盾：{exc}") from exc
        return base

    def _save(self, project_id: str, manifest: dict[str, Any]) -> None:
        if not manifest:
            self.repo.update_project(project_id, manifest_json="", manifest_approved_at=None)
            return
        self.repo.update_project(project_id, manifest_json=dumps(manifest))

    # --------------------------------------------------------------- 新增任务
    def add(self, project_id: str, member_id: str, payload: dict[str, Any], *,
            actor: str = "human:leader") -> dict[str, Any]:
        with self.repo.transaction() as repo:
            return PlanEditor(repo)._add(project_id, member_id, payload, actor=actor)

    def _add(self, project_id: str, member_id: str, payload: dict[str, Any], *,
            actor: str = "human:leader") -> dict[str, Any]:
        self._leader(project_id, member_id)
        project = self._project(project_id)
        tasks = self.repo.list_tasks(project_id)
        keys = self._keys(tasks)
        key = (payload.get("manifest_key") or "").strip() or self._next_key(tasks)
        if key in keys:
            raise ValueError(f"任务编号 {key} 已存在")
        owner = self._owner(project_id, payload.get("owner_id"))
        deps = self._dependencies(payload.get("depends_on"), keys)
        task = self.repo.create_task(
            project_id=project_id,
            manifest_key=key,
            title=self._name(payload.get("title")),
            description=(payload.get("description") or "").strip(),
            status="assigned" if owner else "proposed",
            dependencies=deps,
            acceptance_criteria=self._checks(payload.get("acceptance_checks")),
            estimated_hours=self._check_hours(payload.get("estimated_hours")),
            due_at=self._check_due(payload.get("due_at"), project),
        )
        if owner:
            task = self.repo.update_task(task["id"], owner_id=owner)
        self._save(project_id, self._manifest(project, self.repo.list_tasks(project_id)))
        self.repo.add_event(
            project_id=project_id,
            event_type="plan.task_added",
            actor=actor,
            payload={"task_id": task["id"], "key": key, "title": task["title"]},
        )
        return task

    # --------------------------------------------------------------- 修改任务
    def update(self, task_id: str, member_id: str, payload: dict[str, Any], *,
               actor: str = "human:leader") -> dict[str, Any]:
        with self.repo.transaction() as repo:
            return PlanEditor(repo)._update(task_id, member_id, payload, actor=actor)

    def _update(self, task_id: str, member_id: str, payload: dict[str, Any], *,
               actor: str = "human:leader") -> dict[str, Any]:
        task = self.repo.require_task(task_id)
        project_id = task["project_id"]
        self._leader(project_id, member_id)
        project = self._project(project_id)
        tasks = self.repo.list_tasks(project_id)
        keys = self._keys(tasks)
        changes: dict[str, Any] = {}
        touched_spec = False
        if "title" in payload:
            changes["title"] = self._name(payload.get("title"))
            touched_spec = True
        if "description" in payload:
            changes["description"] = (payload.get("description") or "").strip()
            touched_spec = True
        if "acceptance_checks" in payload:
            changes["acceptance_criteria"] = self._checks(payload.get("acceptance_checks"))
            touched_spec = True
        if "depends_on" in payload:
            deps = self._dependencies(
                payload.get("depends_on"), keys, allow=task.get("manifest_key") or ""
            )
            self._check_cycle(tasks, task, deps)
            changes["dependencies"] = deps
            touched_spec = True
        if "due_at" in payload:
            changes["due_at"] = self._check_due(payload.get("due_at"), project)
        if "estimated_hours" in payload:
            changes["estimated_hours"] = self._check_hours(payload.get("estimated_hours"))
        if "owner_id" in payload:
            owner = self._owner(project_id, payload.get("owner_id"))
            changes["owner_id"] = owner
            if owner and task["status"] in {"proposed", "assigned"}:
                changes["status"] = "assigned"
            if not owner and task["status"] == "assigned":
                changes["status"] = "proposed"
        if not changes:
            return task
        if touched_spec and task["status"] == "accepted":
            # The old acceptance no longer covers the new requirement.
            changes["status"] = (
                "evidence_received" if self.repo.latest_artifact(task_id) else "assigned"
            )
        if touched_spec:
            changes["projection_stale"] = int(self.repo.latest_artifact(task_id) is not None)
        self.repo.update_task(task_id, **changes)
        if touched_spec:
            self.repo._write("UPDATE tasks SET spec_revision = spec_revision + 1 WHERE id = ?", (task_id,))
        self._save(project_id, self._manifest(project, self.repo.list_tasks(project_id)))
        self.repo.add_event(
            project_id=project_id,
            event_type="plan.task_updated",
            actor=actor,
            payload={
                "task_id": task_id,
                "key": task.get("manifest_key"),
                "fields": sorted(changes),
            },
        )
        return self.repo.require_task(task_id)

    # --------------------------------------------------------------- 删除任务
    def drop(self, task_id: str, member_id: str, *, actor: str = "human:leader") -> dict[str, Any]:
        with self.repo.transaction() as repo:
            return PlanEditor(repo)._drop(task_id, member_id, actor=actor)

    def _drop(self, task_id: str, member_id: str, *, actor: str = "human:leader") -> dict[str, Any]:
        task = self.repo.require_task(task_id)
        project_id = task["project_id"]
        self._leader(project_id, member_id)
        if self.repo.latest_artifact(task_id) or self.repo.latest_evidence(task_id):
            raise ValueError("这条任务已经有人交了作品或证据，先把东西处理掉再删")
        if task["status"] not in {"proposed", "assigned"}:
            raise ValueError("这条任务已经开始执行了，不能直接删除")
        project = self._project(project_id)
        key = task.get("manifest_key")
        for item in self.repo.list_tasks(project_id):
            if item["id"] == task_id:
                continue
            deps = list(item.get("dependencies") or [])
            if key in deps:
                self.repo.update_task(item["id"], dependencies=[dep for dep in deps if dep != key])
        self.repo._write("DELETE FROM tasks WHERE id = ?", (task_id,))
        self._save(project_id, self._manifest(project, self.repo.list_tasks(project_id)))
        self.repo.add_event(
            project_id=project_id,
            event_type="plan.task_dropped",
            actor=actor,
            payload={"task_id": task_id, "key": key, "title": task.get("title")},
        )
        return {"deleted": task_id, "key": key}

    # ------------------------------------------------------------------ 工具
    def _check_cycle(
        self, tasks: list[dict[str, Any]], task: dict[str, Any], deps: list[str]
    ) -> None:
        key = task.get("manifest_key") or task["id"]
        graph: dict[str, list[str]] = {}
        for item in tasks:
            item_key = item.get("manifest_key") or item["id"]
            graph[item_key] = list(
                deps if item["id"] == task["id"] else (item.get("dependencies") or [])
            )
        stack = list(deps)
        seen: set[str] = set()
        while stack:
            node = stack.pop()
            if node == key:
                raise ValueError("依赖成环：这条任务不能既依赖又前置同一个任务")
            if node in seen:
                continue
            seen.add(node)
            stack.extend(graph.get(node, []))

def upgrade_task_keys(repository):
    """Repair v0.8.1 concurrent inserts before enforcing per-project uniqueness."""
    with repository.transaction() as repo:
        editor = PlanEditor(repo)
        duplicates = repo._all("""
            SELECT project_id, manifest_key FROM tasks WHERE manifest_key != ''
            GROUP BY project_id, manifest_key HAVING count(*) > 1
            ORDER BY project_id, manifest_key
        """)
        affected = set()
        for group in duplicates:
            project_id, original = group["project_id"], group["manifest_key"]
            rows = repo._all("SELECT id FROM tasks WHERE project_id=? AND manifest_key=? ORDER BY created_at, rowid",
                             (project_id, original))
            # Existing dependencies use the key. Keep it on the first task.
            for row in rows[1:]:
                key = editor._next_key(repo.list_tasks(project_id))
                repo._write("UPDATE tasks SET manifest_key=? WHERE id=?", (key, row["id"]))
                repo.add_event(project_id=project_id, event_type="plan.task_renumbered", actor="system:migration",
                               payload={"task_id": row["id"], "old_key": original, "key": key})
            affected.add(project_id)
        for project_id in affected:
            project = repo.require_project(project_id)
            editor._save(project_id, editor._manifest(project, repo.list_tasks(project_id)))
        repo._write("""CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_project_key
                       ON tasks(project_id, manifest_key) WHERE manifest_key != ''""")
        repo._write("""UPDATE tasks SET projection_stale=0 WHERE projection_stale=1
                       AND NOT EXISTS (SELECT 1 FROM artifacts WHERE task_id=tasks.id)""")

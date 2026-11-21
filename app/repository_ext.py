"""v0.8.0 repository extensions.

Kept in a separate module so the v0.7.x storage surface stays untouched and the
new entities (three project kinds, coursework, skills, MCP, streaming, notices)
can grow without editing the original class on every branch.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from app.models import ProjectKind, ProjectStatus, TaskKind, TaskStatus
from app.repository import Repository
from app.utils import dumps, iso, loads, new_id


class RepositoryV08(Repository):
    # ----------------------------------------------------------------- members
    def set_member_role(self, member_id: str, role: str) -> dict[str, Any]:
        self.require_member(member_id)
        self._write("UPDATE members SET role = ? WHERE id = ?", (role, member_id))
        return self.require_member(member_id)

    # ---------------------------------------------------------------- projects
    def create_project(
        self,
        *,
        title: str,
        brief: str,
        course: str,
        deadline: str,
        status: ProjectStatus = ProjectStatus.DRAFT,
        kind: ProjectKind | str = ProjectKind.GROUP_TASK,
        canvas_course_id: str | None = None,
        settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        project_id = new_id("prj")
        now = iso()
        self._write(
            """
            INSERT INTO projects
              (id, title, brief, course, deadline, status, kind,
               canvas_course_id, settings_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                project_id,
                title,
                brief,
                course,
                deadline,
                status.value if isinstance(status, ProjectStatus) else str(status),
                kind.value if isinstance(kind, ProjectKind) else str(kind),
                canvas_course_id,
                dumps(settings or {}),
                now,
                now,
            ),
        )
        return self.require_project(project_id)

    def update_project(self, project_id: str, **fields: Any) -> dict[str, Any]:
        extra = {"kind", "canvas_course_id", "settings_json"}
        plain = {key: value for key, value in fields.items() if key not in extra}
        if plain:
            super().update_project(project_id, **plain)
        patch: dict[str, Any] = {}
        for key in extra:
            if key in fields:
                patch[key] = fields[key]
        if patch:
            patch["updated_at"] = iso()
            assignments = ", ".join(f"{key} = ?" for key in patch)
            self._write(
                f"UPDATE projects SET {assignments} WHERE id = ?",
                (*patch.values(), project_id),
            )
        return self.require_project(project_id)

    def list_projects_by_kind(self, kind: ProjectKind | str) -> list[dict[str, Any]]:
        value = kind.value if isinstance(kind, ProjectKind) else str(kind)
        return self._all(
            "SELECT * FROM projects WHERE kind = ? ORDER BY updated_at DESC", (value,)
        )

    # ------------------------------------------------------------------- tasks
    def create_task(
        self,
        *,
        project_id: str,
        manifest_key: str = "",
        title: str,
        description: str = "",
        status: TaskStatus | str = TaskStatus.PROPOSED,
        dependencies: list[str] | None = None,
        required_skills: list[str] | None = None,
        acceptance_criteria: list[str] | None = None,
        expected_artifacts: list[dict[str, Any]] | None = None,
        output_contract_id: str | None = None,
        estimated_hours: float = 4.0,
        due_at: str | None = None,
        evidence_due_at: str | None = None,
        task_kind: TaskKind | str = TaskKind.GROUP_TASK,
        plan_order: int = 0,
        milestone_at: str | None = None,
    ) -> dict[str, Any]:
        task = super().create_task(
            project_id=project_id,
            manifest_key=manifest_key,
            title=title,
            description=description,
            status=status,
            dependencies=dependencies,
            required_skills=required_skills,
            acceptance_criteria=acceptance_criteria,
            expected_artifacts=expected_artifacts,
            output_contract_id=output_contract_id,
            estimated_hours=estimated_hours,
            due_at=due_at,
            evidence_due_at=evidence_due_at,
        )
        self._write(
            "UPDATE tasks SET task_kind = ?, plan_order = ?, milestone_at = ? WHERE id = ?",
            (
                task_kind.value if isinstance(task_kind, TaskKind) else str(task_kind),
                plan_order,
                milestone_at,
                task["id"],
            ),
        )
        return self.require_task(task["id"])

    def update_task(self, task_id: str, **fields: Any) -> dict[str, Any]:
        extra = {"task_kind", "plan_order", "progress_note", "milestone_at"}
        plain = {key: value for key, value in fields.items() if key not in extra}
        if plain:
            super().update_task(task_id, **plain)
        patch = {key: value for key, value in fields.items() if key in extra}
        if patch:
            patch["updated_at"] = iso()
            assignments = ", ".join(f"{key} = ?" for key in patch)
            self._write(
                f"UPDATE tasks SET {assignments} WHERE id = ?",
                (*patch.values(), task_id),
            )
        return self.require_task(task_id)

    def project_progress(self, project_id: str) -> dict[str, Any]:
        """Plan-bar numbers: derived from evidence states, never self-reported %."""
        tasks = self.list_tasks(project_id)
        total = len(tasks)
        accepted = sum(task["status"] == TaskStatus.ACCEPTED.value for task in tasks)
        blocked = sum(task["status"] == TaskStatus.BLOCKED.value for task in tasks)
        submitted = sum(
            task["status"] in {TaskStatus.EVIDENCE_RECEIVED.value}
            for task in tasks
        )
        return {
            "total": total,
            "accepted": accepted,
            "submitted": submitted,
            "blocked": blocked,
            "percent": round(accepted / total * 100, 1) if total else 0.0,
        }

    # ----------------------------------------------------------- notifications
    # ------------------------------------------------------- submissions
    def latest_submission(self, task_id: str) -> dict[str, Any] | None:
        return self._one(
            "SELECT * FROM submission_links WHERE task_id=? ORDER BY created_at DESC LIMIT 1",
            (task_id,),
        )

    def pending_submissions(self, project_id: str) -> list[dict[str, Any]]:
        return self._all(
            """
            SELECT s.id AS submission_id, s.task_id, s.member_id, s.artifact_id,
                   s.draft_id, s.draft_version, s.status, s.created_at,
                   t.manifest_key, t.title AS task_title,
                   m.name AS member_name,
                   a.filename, a.version
            FROM submission_links s
            JOIN tasks t ON t.id = s.task_id
            JOIN members m ON m.id = s.member_id
            JOIN artifacts a ON a.id = s.artifact_id
            WHERE s.project_id=? AND s.status='submitted' AND s.deliverable_id=''
            ORDER BY s.created_at DESC
            """,
            (project_id,),
        )

    def add_notification(
        self,
        *,
        project_id: str,
        member_id: str | None,
        title: str,
        body: str = "",
        kind: str = "info",
        level: str = "info",
        task_id: str | None = None,
        dedupe_key: str | None = None,
    ) -> dict[str, Any] | None:
        if dedupe_key:
            existing = self._one(
                "SELECT * FROM notifications WHERE dedupe_key = ?", (dedupe_key,)
            )
            if existing:
                return existing
        notice_id = new_id("ntf")
        self._write(
            """
            INSERT INTO notifications
              (id, project_id, member_id, task_id, kind, level, title, body,
               dedupe_key, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'unread', ?)
            """,
            (
                notice_id,
                project_id,
                member_id,
                task_id,
                kind,
                level,
                title,
                body,
                dedupe_key,
                iso(),
            ),
        )
        return self._one("SELECT * FROM notifications WHERE id = ?", (notice_id,))

    def list_notifications(
        self,
        project_id: str,
        member_id: str | None = None,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses = ["project_id = ?"]
        params: list[Any] = [project_id]
        if member_id:
            clauses.append("member_id = ?")
            params.append(member_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        params.append(limit)
        return self._all(
            "SELECT * FROM notifications WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC LIMIT ?",
            params,
        )

    def mark_notification(self, notice_id: str, status: str = "read") -> dict[str, Any]:
        self._write(
            "UPDATE notifications SET status = ? WHERE id = ?", (status, notice_id)
        )
        item = self._one("SELECT * FROM notifications WHERE id = ?", (notice_id,))
        if not item:
            raise KeyError(f"notification not found: {notice_id}")
        return item

    # ------------------------------------------------------------- coursework
    def add_assignment(
        self,
        *,
        project_id: str,
        title: str,
        description: str = "",
        course_name: str = "",
        source: str = "manual",
        canvas_id: str | None = None,
        due_at: str | None = None,
        points: float = 0.0,
        rubric: list[dict[str, Any]] | None = None,
        answer_key: dict[str, Any] | None = None,
        materials: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        assignment_id = new_id("asg")
        now = iso()
        self._write(
            """
            INSERT INTO course_assignments
              (id, project_id, course_name, title, description, source, canvas_id,
               due_at, points, rubric_json, answer_key_json, materials_json,
               created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                assignment_id,
                project_id,
                course_name,
                title,
                description,
                source,
                canvas_id,
                due_at,
                points,
                dumps(rubric or []),
                dumps(answer_key or {}),
                dumps(materials or []),
                now,
                now,
            ),
        )
        return self.require_assignment(assignment_id)

    def require_assignment(self, assignment_id: str) -> dict[str, Any]:
        item = self._one(
            "SELECT * FROM course_assignments WHERE id = ?", (assignment_id,)
        )
        if not item:
            raise KeyError(f"assignment not found: {assignment_id}")
        return item

    def list_assignments(self, project_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM course_assignments WHERE project_id = ? ORDER BY created_at",
            (project_id,),
        )

    def assignment_by_canvas_id(
        self, project_id: str, canvas_id: str
    ) -> dict[str, Any] | None:
        return self._one(
            "SELECT * FROM course_assignments WHERE project_id = ? AND canvas_id = ?",
            (project_id, canvas_id),
        )

    def update_assignment(self, assignment_id: str, **fields: Any) -> dict[str, Any]:
        allowed = {
            "title",
            "description",
            "course_name",
            "due_at",
            "points",
            "rubric_json",
            "answer_key_json",
            "materials_json",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported assignment fields: {sorted(unknown)}")
        for key in ("rubric_json", "answer_key_json", "materials_json"):
            if key in fields and not isinstance(fields[key], str):
                fields[key] = dumps(fields[key])
        if not fields:
            return self.require_assignment(assignment_id)
        fields["updated_at"] = iso()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        self._write(
            f"UPDATE course_assignments SET {assignments} WHERE id = ?",
            (*fields.values(), assignment_id),
        )
        return self.require_assignment(assignment_id)

    def add_submission(
        self,
        *,
        project_id: str,
        assignment_id: str,
        member_id: str,
        body: str = "",
        artifact_id: str | None = None,
        status: str = "submitted",
    ) -> dict[str, Any]:
        submission_id = new_id("sub")
        now = iso()
        self._write(
            """
            INSERT INTO homework_submissions
              (id, project_id, assignment_id, member_id, artifact_id, body, status,
               created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                submission_id,
                project_id,
                assignment_id,
                member_id,
                artifact_id,
                body,
                status,
                now,
                now,
            ),
        )
        return self.require_submission(submission_id)

    def require_submission(self, submission_id: str) -> dict[str, Any]:
        item = self._one(
            "SELECT * FROM homework_submissions WHERE id = ?", (submission_id,)
        )
        if not item:
            raise KeyError(f"submission not found: {submission_id}")
        return item

    def list_submissions(
        self, assignment_id: str, member_id: str | None = None
    ) -> list[dict[str, Any]]:
        if member_id:
            return self._all(
                "SELECT * FROM homework_submissions WHERE assignment_id = ? "
                "AND member_id = ? ORDER BY created_at DESC",
                (assignment_id, member_id),
            )
        return self._all(
            "SELECT * FROM homework_submissions WHERE assignment_id = ? "
            "ORDER BY created_at DESC",
            (assignment_id,),
        )

    def add_grading(
        self,
        *,
        project_id: str,
        assignment_id: str,
        submission_id: str,
        report: str = "",
        score: float | None = None,
        rubric: list[dict[str, Any]] | None = None,
        guidance: str = "",
        similar_problems: list[str] | None = None,
        model: str = "",
        state: str = "draft",
    ) -> dict[str, Any]:
        grading_id = new_id("grd")
        now = iso()
        self._write(
            """
            INSERT INTO grading_records
              (id, project_id, assignment_id, submission_id, state, reference_only,
               score, report, rubric_json, guidance, similar_problems_json,
               teacher_note, model, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, '', ?, ?, ?)
            """,
            (
                grading_id,
                project_id,
                assignment_id,
                submission_id,
                state,
                score,
                report,
                dumps(rubric or []),
                guidance,
                dumps(similar_problems or []),
                model,
                now,
                now,
            ),
        )
        return self.require_grading(grading_id)

    def require_grading(self, grading_id: str) -> dict[str, Any]:
        item = self._one("SELECT * FROM grading_records WHERE id = ?", (grading_id,))
        if not item:
            raise KeyError(f"grading not found: {grading_id}")
        return item

    def latest_grading(self, submission_id: str) -> dict[str, Any] | None:
        return self._one(
            "SELECT * FROM grading_records WHERE submission_id = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (submission_id,),
        )

    def list_gradings(self, assignment_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM grading_records WHERE assignment_id = ? ORDER BY created_at DESC",
            (assignment_id,),
        )

    def update_grading(self, grading_id: str, **fields: Any) -> dict[str, Any]:
        allowed = {
            "state",
            "score",
            "report",
            "rubric_json",
            "guidance",
            "similar_problems_json",
            "teacher_note",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported grading fields: {sorted(unknown)}")
        for key in ("rubric_json", "similar_problems_json"):
            if key in fields and not isinstance(fields[key], str):
                fields[key] = dumps(fields[key])
        if not fields:
            return self.require_grading(grading_id)
        fields["updated_at"] = iso()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        self._write(
            f"UPDATE grading_records SET {assignments} WHERE id = ?",
            (*fields.values(), grading_id),
        )
        return self.require_grading(grading_id)

    # ------------------------------------------------------------------ skills
    def add_skill(
        self,
        *,
        name: str,
        description: str = "",
        kind: str = "text",
        scope: str = "global",
        project_id: str | None = None,
        system_prompt: str = "",
        tools: list[str] | None = None,
        config: dict[str, Any] | None = None,
        enabled: bool = True,
        builtin: bool = True,
    ) -> dict[str, Any]:
        skill_id = new_id("skl")
        now = iso()
        self._write(
            """
            INSERT INTO skills
              (id, name, description, kind, scope, project_id, system_prompt,
               tools_json, config_json, enabled, builtin, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                skill_id,
                name,
                description,
                kind,
                scope,
                project_id,
                system_prompt,
                dumps(tools or []),
                dumps(config or {}),
                1 if enabled else 0,
                1 if builtin else 0,
                now,
                now,
            ),
        )
        return self.require_skill(skill_id)

    def require_skill(self, skill_id: str) -> dict[str, Any]:
        item = self._one("SELECT * FROM skills WHERE id = ?", (skill_id,))
        if not item:
            raise KeyError(f"skill not found: {skill_id}")
        return item

    def list_skills(
        self, project_id: str | None = None, *, enabled_only: bool = False
    ) -> list[dict[str, Any]]:
        clauses = ["(scope = 'global' OR project_id = ?)"]
        params: list[Any] = [project_id]
        if enabled_only:
            clauses.append("enabled = 1")
        return self._all(
            "SELECT * FROM skills WHERE " + " AND ".join(clauses) + " ORDER BY builtin DESC, name",
            params,
        )

    def skill_by_name(self, name: str, project_id: str | None = None) -> dict[str, Any] | None:
        return self._one(
            "SELECT * FROM skills WHERE name = ? AND (scope = 'global' OR project_id = ?) "
            "ORDER BY builtin DESC LIMIT 1",
            (name, project_id),
        )

    def update_skill(self, skill_id: str, **fields: Any) -> dict[str, Any]:
        allowed = {
            "name",
            "description",
            "kind",
            "system_prompt",
            "tools_json",
            "config_json",
            "enabled",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported skill fields: {sorted(unknown)}")
        for key in ("tools_json", "config_json"):
            if key in fields and not isinstance(fields[key], str):
                fields[key] = dumps(fields[key])
        if not fields:
            return self.require_skill(skill_id)
        fields["updated_at"] = iso()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        self._write(
            f"UPDATE skills SET {assignments} WHERE id = ?",
            (*fields.values(), skill_id),
        )
        return self.require_skill(skill_id)

    def delete_skill(self, skill_id: str) -> None:
        self._write("DELETE FROM skills WHERE id = ? AND builtin = 0", (skill_id,))

    # ------------------------------------------------------------- mcp servers
    def add_mcp_server(
        self,
        *,
        name: str,
        zone: str = "custom",
        transport: str = "http",
        url: str = "",
        command: str = "",
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        tool_allowlist: list[str] | None = None,
        enabled: bool = True,
        builtin: bool = False,
    ) -> dict[str, Any]:
        server_id = new_id("mcp")
        now = iso()
        self._write(
            """
            INSERT INTO mcp_servers
              (id, name, zone, transport, url, command, args_json, env_json,
               headers_json, tool_allowlist_json, enabled, status, last_error,
               builtin, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'unknown', '', ?, ?, ?)
            """,
            (
                server_id,
                name,
                zone,
                transport,
                url,
                command,
                dumps(args or []),
                dumps(env or {}),
                dumps(headers or {}),
                dumps(tool_allowlist or []),
                1 if enabled else 0,
                1 if builtin else 0,
                now,
                now,
            ),
        )
        return self.require_mcp_server(server_id)

    def require_mcp_server(self, server_id: str) -> dict[str, Any]:
        item = self._one("SELECT * FROM mcp_servers WHERE id = ?", (server_id,))
        if not item:
            raise KeyError(f"mcp server not found: {server_id}")
        return item

    def mcp_server_by_name(self, name: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM mcp_servers WHERE name = ?", (name,))

    def list_mcp_servers(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        query = "SELECT * FROM mcp_servers"
        if enabled_only:
            query += " WHERE enabled = 1"
        query += " ORDER BY builtin DESC, zone, name"
        return self._all(query)

    def update_mcp_server(self, server_id: str, **fields: Any) -> dict[str, Any]:
        allowed = {
            "name",
            "zone",
            "transport",
            "url",
            "command",
            "args_json",
            "env_json",
            "headers_json",
            "tool_allowlist_json",
            "enabled",
            "status",
            "last_error",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported mcp fields: {sorted(unknown)}")
        for key in ("args_json", "env_json", "headers_json", "tool_allowlist_json"):
            if key in fields and not isinstance(fields[key], str):
                fields[key] = dumps(fields[key])
        if not fields:
            return self.require_mcp_server(server_id)
        fields["updated_at"] = iso()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        self._write(
            f"UPDATE mcp_servers SET {assignments} WHERE id = ?",
            (*fields.values(), server_id),
        )
        return self.require_mcp_server(server_id)

    def delete_mcp_server(self, server_id: str) -> None:
        self._write("DELETE FROM mcp_servers WHERE id = ? AND builtin = 0", (server_id,))

    # ------------------------------------------------------------- credentials
    def set_credential(self, key: str, value: str, label: str = "") -> dict[str, Any]:
        existing = self._one("SELECT * FROM credentials WHERE key = ?", (key,))
        if existing:
            self._write(
                "UPDATE credentials SET value = ?, label = ?, updated_at = ? WHERE key = ?",
                (value, label or existing["label"], iso(), key),
            )
        else:
            self._write(
                "INSERT INTO credentials (id, key, value, label, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (new_id("crd"), key, value, label, iso()),
            )
        item = self._one("SELECT * FROM credentials WHERE key = ?", (key,))
        assert item is not None
        return item

    def get_credential(self, key: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM credentials WHERE key = ?", (key,))

    def delete_credential(self, key: str) -> None:
        self._write("DELETE FROM credentials WHERE key = ?", (key,))

    def credential_keys(self) -> list[str]:
        rows = self._all("SELECT key FROM credentials ORDER BY key")
        return [row["key"] for row in rows]

    # ------------------------------------------------------------ stream runs
    def create_stream_run(
        self,
        *,
        project_id: str,
        owner: str = "",
        kind: str = "copilot",
        request: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        run_id = new_id("srn")
        self._write(
            """
            INSERT INTO stream_runs
              (id, project_id, owner, kind, request_json, events_json, reply,
               status, error, created_at)
            VALUES (?, ?, ?, ?, ?, '[]', '', 'running', '', ?)
            """,
            (run_id, project_id, owner, kind, dumps(request or {}), iso()),
        )
        return self.require_stream_run(run_id)

    def require_stream_run(self, run_id: str) -> dict[str, Any]:
        item = self._one("SELECT * FROM stream_runs WHERE id = ?", (run_id,))
        if not item:
            raise KeyError(f"stream run not found: {run_id}")
        return item

    def append_stream_events(self, run_id: str, events: list[dict[str, Any]]) -> None:
        row = self._one("SELECT * FROM stream_runs WHERE id = ?", (run_id,))
        if row is None:
            raise KeyError(f"stream run not found: {run_id}")
        # _decode() already turned events_json into a decoded "events" list.
        current = list(row.get("events") or [])
        current.extend(events)
        self._write(
            "UPDATE stream_runs SET events_json = ? WHERE id = ?",
            (dumps(current), run_id),
        )

    def finish_stream_run(
        self, run_id: str, *, reply: str = "", status: str = "done", error: str = ""
    ) -> dict[str, Any]:
        self._write(
            "UPDATE stream_runs SET reply = ?, status = ?, error = ?, finished_at = ? "
            "WHERE id = ?",
            (reply, status, error, iso(), run_id),
        )
        return self.require_stream_run(run_id)

    def list_stream_runs(
        self, project_id: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM stream_runs WHERE project_id = ? ORDER BY created_at DESC LIMIT ?",
            (project_id, limit),
        )

    # -------------------------------------------------------- tool invocations
    def add_tool_invocation(
        self,
        *,
        project_id: str,
        tool_name: str,
        args: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
        ok: bool = True,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        invocation_id = new_id("tiv")
        self._write(
            """
            INSERT INTO tool_invocations
              (id, project_id, run_id, tool_name, args_json, result_json, ok, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                invocation_id,
                project_id,
                run_id,
                tool_name,
                dumps(args or {}),
                dumps(result or {}),
                1 if ok else 0,
                iso(),
            ),
        )
        return self._one(
            "SELECT * FROM tool_invocations WHERE id = ?", (invocation_id,)
        )  # type: ignore[return-value]

    def list_tool_invocations(
        self, project_id: str, limit: int = 100
    ) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM tool_invocations WHERE project_id = ? "
            "ORDER BY created_at DESC LIMIT ?",
            (project_id, limit),
        )

    # ------------------------------------------------------------------ plugins
    def add_plugin(
        self,
        *,
        name: str,
        kind: str = "channel",
        label: str = "",
        description: str = "",
        enabled: bool = True,
        config: dict[str, Any] | None = None,
        builtin: bool = False,
    ) -> dict[str, Any]:
        plugin_id = new_id("plg")
        now = iso()
        self._write(
            """
            INSERT INTO plugins
              (id, name, kind, label, description, enabled, config_json, status,
               last_error, builtin, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'unknown', '', ?, ?, ?)
            ON CONFLICT(name) DO NOTHING
            """,
            (
                plugin_id,
                name,
                kind,
                label,
                description,
                1 if enabled else 0,
                dumps(config or {}),
                1 if builtin else 0,
                now,
                now,
            ),
        )
        found = self.plugin_by_name(name)
        assert found is not None
        return found

    def require_plugin(self, plugin_id: str) -> dict[str, Any]:
        item = self._one("SELECT * FROM plugins WHERE id = ?", (plugin_id,))
        if not item:
            raise KeyError(f"plugin not found: {plugin_id}")
        return item

    def plugin_by_name(self, name: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM plugins WHERE name = ?", (name,))

    def list_plugins(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        query = "SELECT * FROM plugins"
        if enabled_only:
            query += " WHERE enabled = 1"
        query += " ORDER BY builtin DESC, kind, name"
        return self._all(query)

    def update_plugin(self, plugin_id: str, **fields: Any) -> dict[str, Any]:
        allowed = {
            "name",
            "kind",
            "label",
            "description",
            "enabled",
            "config_json",
            "status",
            "last_error",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported plugin fields: {sorted(unknown)}")
        if "config_json" in fields and not isinstance(fields["config_json"], str):
            fields["config_json"] = dumps(fields["config_json"])
        if "enabled" in fields:
            fields["enabled"] = 1 if fields["enabled"] else 0
        if not fields:
            return self.require_plugin(plugin_id)
        fields["updated_at"] = iso()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        self._write(
            f"UPDATE plugins SET {assignments} WHERE id = ?",
            (*fields.values(), plugin_id),
        )
        return self.require_plugin(plugin_id)

    def delete_plugin(self, plugin_id: str) -> None:
        self._write("DELETE FROM plugins WHERE id = ? AND builtin = 0", (plugin_id,))

    # ------------------------------------------------------------ skill outputs
    def add_skill_output(
        self,
        *,
        project_id: str | None,
        skill_name: str,
        filename: str,
        kind: str,
        path: str,
        size: int = 0,
    ) -> dict[str, Any]:
        output_id = new_id("sko")
        self._write(
            """
            INSERT INTO skill_outputs
              (id, project_id, skill_name, filename, kind, path, bytes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (output_id, project_id, skill_name, filename, kind, path, size, iso()),
        )
        return self._one("SELECT * FROM skill_outputs WHERE id = ?", (output_id,))  # type: ignore[return-value]

    def list_skill_outputs(
        self, project_id: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        if project_id is None:
            return self._all(
                "SELECT * FROM skill_outputs ORDER BY created_at DESC LIMIT ?", (limit,)
            )
        return self._all(
            "SELECT * FROM skill_outputs WHERE project_id = ? "
            "ORDER BY created_at DESC LIMIT ?",
            (project_id, limit),
        )

    def require_skill_output(self, output_id: str) -> dict[str, Any]:
        item = self._one("SELECT * FROM skill_outputs WHERE id = ?", (output_id,))
        if not item:
            raise KeyError(f"skill output not found: {output_id}")
        return item

    # ----------------------------------------------------------- mcp tool cache
    def cache_mcp_tools(
        self, server_id: str, tools: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        self._write("DELETE FROM mcp_tool_cache WHERE server_id = ?", (server_id,))
        now = iso()
        for tool in tools:
            self._write(
                """
                INSERT INTO mcp_tool_cache
                  (id, server_id, tool_name, description, schema_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id("mcp_t"),
                    server_id,
                    str(tool.get("name") or ""),
                    str(tool.get("description") or ""),
                    dumps(tool.get("input_schema") or tool.get("schema") or {}),
                    now,
                ),
            )
        return self.list_mcp_tools(server_id)

    def list_mcp_tools(self, server_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM mcp_tool_cache WHERE server_id = ? ORDER BY tool_name",
            (server_id,),
        )    # ---------------------------------------------------------- plan proposals
    def add_plan_proposal(
        self,
        *,
        project_id: str,
        kind: str = "manifest",
        title: str = "",
        summary: str = "",
        payload: dict[str, Any] | None = None,
        source: str = "agent",
        author: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        proposal_id = new_id("plan")
        now = iso()
        self._write(
            """
            INSERT INTO plan_proposals
              (id, project_id, kind, title, summary, payload_json, status, source,
               author, note, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?)
            """,
            (
                proposal_id,
                project_id,
                kind,
                title,
                summary,
                dumps(payload or {}),
                source,
                author,
                note,
                now,
                now,
            ),
        )
        return self.require_plan_proposal(proposal_id)

    def _plan_row(self, row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        # 基础仓储的 _decode 已把所有 *_json 列解码成去掉后缀的键（payload_json → payload），
        # 这里只做兜底：兼容传入原始 sqlite3.Row 的情况，并保证 payload 一定是 dict。
        item = dict(row)
        if "payload" not in item:
            item["payload"] = loads(item.pop("payload_json", ""), None) or {}
        else:
            item.pop("payload_json", None)
            item["payload"] = item["payload"] or {}
        return item

    def require_plan_proposal(self, proposal_id: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM plan_proposals WHERE id = ?", (proposal_id,))
        if not row:
            raise KeyError(f"plan proposal not found: {proposal_id}")
        return self._plan_row(row)

    def list_plan_proposals(
        self, project_id: str, status: str | None = None
    ) -> list[dict[str, Any]]:
        if status:
            rows = self._all(
                "SELECT * FROM plan_proposals WHERE project_id = ? AND status = ? ORDER BY created_at DESC",
                (project_id, status),
            )
        else:
            rows = self._all(
                "SELECT * FROM plan_proposals WHERE project_id = ? ORDER BY created_at DESC",
                (project_id,),
            )
        return [self._plan_row(row) for row in rows]

    def update_plan_proposal(self, proposal_id: str, **fields: Any) -> dict[str, Any]:
        self.require_plan_proposal(proposal_id)
        allowed = {"title", "summary", "status", "note", "published_at", "payload_json", "kind"}
        patch = {key: value for key, value in fields.items() if key in allowed}
        if "payload" in fields:
            patch["payload_json"] = dumps(fields["payload"] or {})
        patch["updated_at"] = iso()
        assignments = ", ".join(f"{key} = ?" for key in patch)
        self._write(
            f"UPDATE plan_proposals SET {assignments} WHERE id = ?",
            (*patch.values(), proposal_id),
        )
        return self.require_plan_proposal(proposal_id)

from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager, nullcontext
from collections.abc import Iterable
from typing import Any

from app.db import Database
from app.models import ProjectStatus, TaskStatus
from app.utils import dumps, iso, loads, new_id


class Repository:
    """Small SQLite repository.

    The control plane is intentionally storage-light for the MVP. The interface
    is kept narrow so it can be replaced by Postgres without touching agents.
    """

    def __init__(self, database: Database, connection: sqlite3.Connection | None = None):
        self.database = database
        self._connection = connection

    @contextmanager
    def transaction(self):
        """Reserve the write lock before reading a board that will be edited."""
        if self._connection is not None:
            yield self
            return
        with closing(self.database.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            yield type(self)(self.database, connection)

    def _session(self):
        if self._connection is not None:
            return nullcontext(self._connection)
        return self.database.connect()

    # ------------------------------------------------------------------ utils
    @staticmethod
    def _decode(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        for key in list(item):
            if key.endswith("_json"):
                item[key.removesuffix("_json")] = loads(item.pop(key), None)
        return item

    def _one(self, query: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        with self._session() as connection:
            return self._decode(connection.execute(query, tuple(params)).fetchone())

    def _all(self, query: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._session() as connection:
            rows = connection.execute(query, tuple(params)).fetchall()
        return [self._decode(row) for row in rows if row is not None]  # type: ignore[misc]

    def _write(self, query: str, params: Iterable[Any] = ()) -> None:
        with self._session() as connection:
            connection.execute(query, tuple(params))

    # --------------------------------------------------------------- projects
    def create_project(
        self,
        *,
        title: str,
        brief: str,
        course: str,
        deadline: str,
        status: ProjectStatus = ProjectStatus.DRAFT,
    ) -> dict[str, Any]:
        project_id = new_id("prj")
        now = iso()
        self._write(
            """
            INSERT INTO projects
              (id, title, brief, course, deadline, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (project_id, title, brief, course, deadline, status.value, now, now),
        )
        return self.require_project(project_id)

    def list_projects(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM projects ORDER BY updated_at DESC")

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM projects WHERE id = ?", (project_id,))

    def require_project(self, project_id: str) -> dict[str, Any]:
        project = self.get_project(project_id)
        if not project:
            raise KeyError(f"project not found: {project_id}")
        return project

    def update_project(self, project_id: str, **fields: Any) -> dict[str, Any]:
        allowed = {
            "title",
            "brief",
            "course",
            "deadline",
            "status",
            "manifest_json",
            "manifest_approved_at",
            "assignment_approved_at",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported project fields: {sorted(unknown)}")
        if not fields:
            return self.require_project(project_id)
        fields["updated_at"] = iso()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        self._write(
            f"UPDATE projects SET {assignments} WHERE id = ?",
            (*fields.values(), project_id),
        )
        return self.require_project(project_id)

    # ---------------------------------------------------------------- members
    def add_member(
        self,
        *,
        project_id: str,
        name: str,
        role: str = "member",
        email: str = "",
        skills: list[str] | None = None,
        available_hours: float = 8.0,
        preferences: list[str] | None = None,
        evidence_links: list[str] | None = None,
        busy_windows: list[str] | None = None,
    ) -> dict[str, Any]:
        member_id = new_id("mbr")
        self._write(
            """
            INSERT INTO members
              (id, project_id, name, role, email, skills_json, available_hours,
               preferences_json, evidence_links_json, busy_windows_json, joined_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                member_id,
                project_id,
                name,
                role,
                email,
                dumps(skills or []),
                available_hours,
                dumps(preferences or []),
                dumps(evidence_links or []),
                dumps(busy_windows or []),
                iso(),
            ),
        )
        return self.require_member(member_id)

    def get_member(self, member_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM members WHERE id = ?", (member_id,))

    def require_member(self, member_id: str) -> dict[str, Any]:
        member = self.get_member(member_id)
        if not member:
            raise KeyError(f"member not found: {member_id}")
        return member

    def list_members(self, project_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM members WHERE project_id = ? ORDER BY joined_at", (project_id,)
        )

    # ------------------------------------------------------------------ tasks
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
    ) -> dict[str, Any]:
        task_id = new_id("tsk")
        now = iso()
        self._write(
            """
            INSERT INTO tasks
              (id, project_id, manifest_key, title, description, status, dependencies_json,
               required_skills_json, acceptance_criteria_json, expected_artifacts_json,
               output_contract_id, estimated_hours, due_at, evidence_due_at,
               release_policy, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'leader_gate', ?, ?)
            """,
            (
                task_id,
                project_id,
                manifest_key,
                title,
                description,
                status.value if isinstance(status, TaskStatus) else str(status),
                dumps(dependencies or []),
                dumps(required_skills or []),
                dumps(acceptance_criteria or []),
                dumps(expected_artifacts or []),
                output_contract_id,
                estimated_hours,
                due_at,
                evidence_due_at,
                now,
                now,
            ),
        )
        return self.require_task(task_id)

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM tasks WHERE id = ?", (task_id,))

    def require_task(self, task_id: str) -> dict[str, Any]:
        task = self.get_task(task_id)
        if not task:
            raise KeyError(f"task not found: {task_id}")
        return task

    def list_tasks(self, project_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM tasks WHERE project_id = ? ORDER BY created_at, title", (project_id,)
        )

    def task_by_manifest_key(self, project_id: str, key: str) -> dict[str, Any] | None:
        return self._one(
            "SELECT * FROM tasks WHERE project_id = ? AND manifest_key = ? LIMIT 1",
            (project_id, key),
        )

    JSON_ALIASES = {
        "dependencies": "dependencies_json",
        "upstream_context": "upstream_context_json",
        "required_skills": "required_skills_json",
        "acceptance_criteria": "acceptance_criteria_json",
        "expected_artifacts": "expected_artifacts_json",
    }

    def update_task(self, task_id: str, **fields: Any) -> dict[str, Any]:
        normalized: dict[str, Any] = {}
        for key, value in fields.items():
            column = self.JSON_ALIASES.get(key)
            if column is None:
                normalized[key] = value
            else:
                normalized[column] = value if isinstance(value, str) else dumps(value)
        fields = normalized
        allowed = {
            "title",
            "description",
            "owner_id",
            "proposed_owner_id",
            "status",
            "dependencies_json",
            "upstream_context_json",
            "projection_stale",
            "projected_seq",
            "required_skills_json",
            "acceptance_criteria_json",
            "expected_artifacts_json",
            "output_contract_id",
            "estimated_hours",
            "due_at",
            "evidence_due_at",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported task fields: {sorted(unknown)}")
        if not fields:
            return self.require_task(task_id)
        fields["updated_at"] = iso()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        self._write(
            f"UPDATE tasks SET {assignments} WHERE id = ?",
            (*fields.values(), task_id),
        )
        return self.require_task(task_id)

    def delete_tasks(self, project_id: str) -> None:
        self._write("DELETE FROM tasks WHERE project_id = ?", (project_id,))

    # -------------------------------------------------------------- artifacts
    def add_artifact(
        self,
        *,
        project_id: str,
        task_id: str,
        member_id: str,
        filename: str,
        kind: str,
        content_path: str | None,
        external_uri: str | None,
        sha256: str,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        artifact_id = new_id("art")
        with self._session() as connection:
            connection.execute(
                """
                INSERT INTO artifacts
                  (id, project_id, task_id, member_id, filename, kind, content_path,
                   external_uri, sha256, version, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, (SELECT COALESCE(MAX(version),0)+1 FROM (SELECT version FROM artifacts WHERE task_id=? UNION ALL SELECT version FROM removed_versions WHERE task_id=?)), ?, ?)
                """,
                (
                    artifact_id,
                    project_id,
                    task_id,
                    member_id,
                    filename,
                    kind,
                    content_path,
                    external_uri,
                    sha256,
                    task_id,
                    task_id,
                    dumps(metadata or {}),
                    iso(),
                ),
            )
            connection.execute("""UPDATE tasks SET updated_at=?, status=CASE WHEN status='blocked'
                                  THEN status ELSE 'evidence_received' END WHERE id=?""", (iso(), task_id))
        return self.require_artifact(artifact_id)

    shared_sample_sql = """SELECT * FROM artifacts WHERE task_id = ?
        AND json_extract(metadata_json, '$.share_sample') = 1
        ORDER BY version DESC, rowid DESC LIMIT 1"""

    def latest_shared_sample(self, task_id):
        return self._one(self.shared_sample_sql, (task_id,))

    def handoff_check(self, artifact_id, task_id):
        return self._one("SELECT * FROM handoff_checks WHERE artifact_id=? AND target_id=?",
                         (artifact_id, task_id))

    def require_artifact(self, artifact_id: str) -> dict[str, Any]:
        artifact = self._one("SELECT * FROM artifacts WHERE id = ?", (artifact_id,))
        if not artifact:
            raise KeyError(f"artifact not found: {artifact_id}")
        return artifact

    def list_artifacts(self, task_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM artifacts WHERE task_id = ? ORDER BY version, created_at", (task_id,)
        )

    def latest_artifact(self, task_id: str) -> dict[str, Any] | None:
        return self._one(
            "SELECT * FROM artifacts WHERE task_id = ? ORDER BY version DESC LIMIT 1", (task_id,)
        )

    # --------------------------------------------------------------- evidence
    def add_evidence(
        self,
        *,
        project_id: str,
        task_id: str,
        artifact_id: str,
        state: str,
        summary: str,
        report: str = "",
        recommendation: str = "",
        model: str = "",
        reviews: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        evidence_id = new_id("evd")
        self._write(
            """
            INSERT INTO evidence_records
              (id, project_id, task_id, artifact_id, state, summary, checks_json,
               confidence, report, recommendation, model, reviews_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, '[]', 0.0, ?, ?, ?, ?, ?)
            """,
            (
                evidence_id,
                project_id,
                task_id,
                artifact_id,
                state,
                summary,
                report,
                recommendation,
                model,
                dumps(reviews or []),
                iso(),
            ),
        )
        return self.require_evidence(evidence_id)

    def require_evidence(self, evidence_id: str) -> dict[str, Any]:
        evidence = self._one(
            "SELECT * FROM evidence_records WHERE id = ?", (evidence_id,)
        )
        if not evidence:
            raise KeyError(f"evidence not found: {evidence_id}")
        return evidence

    def latest_evidence(self, task_id: str) -> dict[str, Any] | None:
        return self._one(
            """SELECT e.* FROM evidence_records e JOIN tasks t ON t.id=e.task_id
               WHERE t.id=? AND e.spec_revision=t.spec_revision AND e.artifact_id=(
                   SELECT id FROM artifacts WHERE task_id=t.id ORDER BY version DESC LIMIT 1)
               ORDER BY e.created_at DESC, e.rowid DESC LIMIT 1""",
            (task_id,),
        )

    def list_evidence(self, project_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM evidence_records WHERE project_id = ? ORDER BY created_at DESC",
            (project_id,),
        )

    def set_evidence_state(self, evidence_id: str, state: str) -> dict[str, Any]:
        self._write(
            "UPDATE evidence_records SET state = ? WHERE id = ?", (state, evidence_id)
        )
        return self._one("SELECT * FROM evidence_records WHERE id = ?", (evidence_id,))

    # ------------------------------------------------------------------ risks
    def add_risk(
        self,
        *,
        project_id: str,
        task_id: str | None,
        level: str,
        kind: str,
        summary: str,
        evidence_refs: list[str] | None = None,
        options: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        risk_id = new_id("rsk")
        now = iso()
        self._write(
            """
            INSERT INTO risks
              (id, project_id, task_id, level, kind, summary, evidence_refs_json,
               options_json, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)
            """,
            (
                risk_id,
                project_id,
                task_id,
                level,
                kind,
                summary,
                dumps(evidence_refs or []),
                dumps(options or []),
                now,
                now,
            ),
        )
        return self.require_risk(risk_id)

    def require_risk(self, risk_id: str) -> dict[str, Any]:
        risk = self._one("SELECT * FROM risks WHERE id = ?", (risk_id,))
        if not risk:
            raise KeyError(f"risk not found: {risk_id}")
        return risk

    def open_risk(self, project_id: str, task_id: str | None, kind: str) -> dict[str, Any] | None:
        if task_id is None:
            return self._one(
                "SELECT * FROM risks WHERE project_id = ? AND task_id IS NULL AND kind = ? "
                "AND status = 'open' LIMIT 1",
                (project_id, kind),
            )
        return self._one(
            "SELECT * FROM risks WHERE project_id = ? AND task_id = ? AND kind = ? "
            "AND status = 'open' LIMIT 1",
            (project_id, task_id, kind),
        )

    def list_risks(self, project_id: str, status: str | None = None) -> list[dict[str, Any]]:
        if status:
            return self._all(
                "SELECT * FROM risks WHERE project_id = ? AND status = ? "
                "ORDER BY CASE level WHEN 'critical' THEN 0 WHEN 'high' THEN 1 "
                "WHEN 'watch' THEN 2 ELSE 3 END, created_at DESC",
                (project_id, status),
            )
        return self._all(
            "SELECT * FROM risks WHERE project_id = ? ORDER BY created_at DESC", (project_id,)
        )

    def update_risk(self, risk_id: str, **fields: Any) -> dict[str, Any]:
        allowed = {"level", "summary", "evidence_refs_json", "options_json", "status"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported risk fields: {sorted(unknown)}")
        for key in ("options_json", "evidence_refs_json"):
            if key in fields and not isinstance(fields[key], str):
                fields[key] = dumps(fields[key])
        fields["updated_at"] = iso()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        self._write(
            f"UPDATE risks SET {assignments} WHERE id = ?",
            (*fields.values(), risk_id),
        )
        return self.require_risk(risk_id)

    # ---------------------------------------------------------- interventions
    def add_intervention(
        self,
        *,
        project_id: str,
        risk_id: str,
        member_id: str | None,
        audience: str,
        channel: str,
        ladder_step: int,
        message: str,
        disclosure: dict[str, Any] | None = None,
        status: str = "delivered",
    ) -> dict[str, Any]:
        intervention_id = new_id("itv")
        self._write(
            """
            INSERT INTO interventions
              (id, project_id, risk_id, member_id, audience, channel, ladder_step,
               message, disclosure_json, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                intervention_id,
                project_id,
                risk_id,
                member_id,
                audience,
                channel,
                ladder_step,
                message,
                dumps(disclosure or {}),
                status,
                iso(),
            ),
        )
        return self.require_intervention(intervention_id)

    def require_intervention(self, intervention_id: str) -> dict[str, Any]:
        item = self._one("SELECT * FROM interventions WHERE id = ?", (intervention_id,))
        if not item:
            raise KeyError(f"intervention not found: {intervention_id}")
        return item

    def list_interventions(
        self,
        project_id: str,
        member_id: str | None = None,
        risk_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["project_id = ?"]
        params: list[Any] = [project_id]
        if member_id:
            clauses.append("member_id = ?")
            params.append(member_id)
        if risk_id:
            clauses.append("risk_id = ?")
            params.append(risk_id)
        return self._all(
            "SELECT * FROM interventions WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC",
            params,
        )

    # ------------------------------------------------------------- replanning
    def add_replan(
        self,
        *,
        project_id: str,
        risk_id: str,
        summary: str,
        changes: list[dict[str, Any]],
    ) -> dict[str, Any]:
        proposal_id = new_id("rpl")
        self._write(
            """
            INSERT INTO replan_proposals
              (id, project_id, risk_id, summary, changes_json, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'proposed', ?)
            """,
            (proposal_id, project_id, risk_id, summary, dumps(changes), iso()),
        )
        return self.require_replan(proposal_id)

    def require_replan(self, proposal_id: str) -> dict[str, Any]:
        proposal = self._one("SELECT * FROM replan_proposals WHERE id = ?", (proposal_id,))
        if not proposal:
            raise KeyError(f"replan not found: {proposal_id}")
        return proposal

    def list_replans(self, project_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM replan_proposals WHERE project_id = ? ORDER BY created_at DESC",
            (project_id,),
        )

    def decide_replan(self, proposal_id: str, accepted: bool) -> dict[str, Any]:
        status = "accepted" if accepted else "rejected"
        self._write(
            "UPDATE replan_proposals SET status = ?, decided_at = ? WHERE id = ?",
            (status, iso(), proposal_id),
        )
        return self.require_replan(proposal_id)

    def replan_for_risk(self, risk_id: str) -> dict[str, Any] | None:
        return self._one(
            "SELECT * FROM replan_proposals WHERE risk_id = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (risk_id,),
        )

    # ----------------------------------------------------------------- events
    def add_event(
        self,
        *,
        project_id: str,
        event_type: str,
        actor: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        event_id = new_id("evt")
        self._write(
            """
            INSERT INTO events (id, project_id, seq, type, actor, payload_json, created_at)
            VALUES (?, ?, (SELECT COALESCE(MAX(seq), 0) + 1 FROM events WHERE project_id = ?),
                    ?, ?, ?, ?)
            """,
            (event_id, project_id, project_id, event_type, actor, dumps(payload or {}), iso()),
        )
        return self._one("SELECT * FROM events WHERE id = ?", (event_id,))  # type: ignore[return-value]

    def list_events(self, project_id: str, limit: int = 100) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM events WHERE project_id = ? ORDER BY seq DESC, created_at DESC LIMIT ?",
            (project_id, limit),
        )

    def latest_event_seq(self, project_id: str) -> int:
        row = self._one(
            "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM events WHERE project_id = ?",
            (project_id,),
        )
        return int((row or {}).get("max_seq") or 0)

    # ------------------------------------------------------------ dag previews
    def add_dag_preview(
        self,
        *,
        project_id: str,
        task_id: str,
        action: str,
        reason: str,
        preview: dict[str, Any],
    ) -> dict[str, Any]:
        preview_id = new_id("prev")
        self._write(
            """
            INSERT INTO dag_previews (id, project_id, task_id, action, reason, preview_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (preview_id, project_id, task_id, action, reason, dumps(preview), iso()),
        )
        return self.require_dag_preview(preview_id)

    def require_dag_preview(self, preview_id: str) -> dict[str, Any]:
        item = self._one("SELECT * FROM dag_previews WHERE id = ?", (preview_id,))
        if item is None:
            raise ValueError(f"dag preview not found: {preview_id}")
        return item

    def list_dag_previews(
        self, project_id: str, status: str | None = None
    ) -> list[dict[str, Any]]:
        if status:
            return self._all(
                "SELECT * FROM dag_previews WHERE project_id = ? AND status = ? "
                "ORDER BY created_at DESC, rowid DESC",
                (project_id, status),
            )
        return self._all(
            "SELECT * FROM dag_previews WHERE project_id = ? ORDER BY created_at DESC, rowid DESC",
            (project_id,),
        )

    # -------------------------------------------------------------- agent runs
    def create_agent_run(self, project_id: str) -> dict[str, Any]:
        run_id = new_id("run")
        self._write(
            """
            INSERT INTO agent_runs (id, project_id, status, state_json, started_at)
            VALUES (?, ?, 'running', '{}', ?)
            """,
            (run_id, project_id, iso()),
        )
        return self._one("SELECT * FROM agent_runs WHERE id = ?", (run_id,))  # type: ignore[return-value]

    def finish_agent_run(self, run_id: str, status: str, state: dict[str, Any]) -> None:
        self._write(
            "UPDATE agent_runs SET status = ?, state_json = ?, finished_at = ? WHERE id = ?",
            (status, dumps(state), iso(), run_id),
        )

    def list_agent_runs(self, project_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM agent_runs WHERE project_id = ? ORDER BY started_at DESC",
            (project_id,),
        )

    # --------------------------------------------------------------- reporting
    def project_counts(self, project_id: str) -> dict[str, int]:
        tasks = self.list_tasks(project_id)
        risks = self.list_risks(project_id, status="open")
        return {
            "tasks": len(tasks),
            "accepted": sum(task["status"] == TaskStatus.ACCEPTED.value for task in tasks),
            "blocked": sum(task["status"] == TaskStatus.BLOCKED.value for task in tasks),
            "open_risks": len(risks),
            "critical_risks": sum(risk["level"] == "critical" for risk in risks),
        }

    def touch_project(self, project_id: str) -> None:
        self._write("UPDATE projects SET updated_at = ? WHERE id = ?", (iso(), project_id))


def count_words(text: str) -> int:
    import re

    return len(re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]", text))

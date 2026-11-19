from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from app.models import TaskStatus
from app.repository import Repository
from app.utils import new_id, safe_filename, sha256_text


class ArtifactService:
    def __init__(self, repository: Repository, artifact_dir: Path):
        self.repo = repository
        self.artifact_dir = Path(artifact_dir)

    def submit(
        self,
        *,
        task_id: str,
        member_id: str,
        filename: str,
        kind: str,
        content: str | None = None,
        external_uri: str | None = None,
        metadata: dict[str, Any] | None = None,
        raw_bytes: bytes | None = None,
    ) -> dict[str, Any]:
        task = self.repo.require_task(task_id)
        member = self.repo.require_member(member_id)
        if member["project_id"] != task["project_id"]:
            raise ValueError("member and task belong to different projects")
        if task.get("owner_id") != member_id:
            raise PermissionError("members may only submit artifacts for their own tasks")
        if content is None and raw_bytes is None and not external_uri:
            raise ValueError("either content, file bytes, or external_uri is required")

        filename = safe_filename(filename)
        artifact_id = new_id("art")
        content_path: str | None = None
        if raw_bytes is not None:
            directory = self.artifact_dir / task["project_id"] / task_id
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / f"{artifact_id}_{filename}"
            target.write_bytes(raw_bytes)
            content_path = str(target)
            sha = hashlib.sha256(raw_bytes).hexdigest()
        elif content is not None:
            directory = self.artifact_dir / task["project_id"] / task_id
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / f"{artifact_id}_{filename}"
            target.write_text(content, encoding="utf-8")
            content_path = str(target)
            sha = sha256_text(content)
        else:
            sha = sha256_text(external_uri or "")

        artifact = self.repo.add_artifact(
            project_id=task["project_id"],
            task_id=task_id,
            member_id=member_id,
            filename=filename,
            kind=kind,
            content_path=content_path,
            external_uri=external_uri,
            sha256=sha,
            metadata=metadata or {},
        )
        if task["status"] != TaskStatus.ACCEPTED.value:
            self.repo.update_task(task_id, status=TaskStatus.EVIDENCE_RECEIVED.value)
        self.repo.add_event(
            project_id=task["project_id"],
            event_type="artifact.received",
            actor=f"human:{member_id}",
            payload={
                "artifact_id": artifact["id"],
                "task_id": task_id,
                "filename": filename,
                "version": artifact["version"],
            },
        )
        return artifact

    def request_assistance(
        self, *, task_id: str, member_id: str, summary: str, needs_help_with: str
    ) -> dict[str, Any]:
        task = self.repo.require_task(task_id)
        if task.get("owner_id") != member_id:
            raise PermissionError("members may only report blockers for their own tasks")
        self.repo.update_task(task_id, status=TaskStatus.BLOCKED.value)
        event = self.repo.add_event(
            project_id=task["project_id"],
            event_type="blocker.reported",
            actor=f"human:{member_id}",
            payload={
                "task_id": task_id,
                "summary": summary,
                "needs_help_with": needs_help_with,
                "note": "Member-confirmed blocker; pending agent support.",
            },
        )
        return event

    def accept(
        self, *, task_id: str, actor: str = "human:leader", note: str = ""
    ) -> dict[str, Any]:
        """Record that a person accepted this work."""
        task = self.repo.require_task(task_id)
        evidence = self.repo.latest_evidence(task_id)
        if not evidence:
            raise ValueError("cannot accept a task without an evidence record")
        self.repo.set_evidence_state(evidence["id"], "accepted")
        task = self.repo.update_task(task_id, status=TaskStatus.ACCEPTED.value)
        for risk in self.repo.list_risks(task["project_id"], status="open"):
            if risk["task_id"] == task_id:
                self.repo.update_risk(risk["id"], status="resolved")
        self.repo.add_event(
            project_id=task["project_id"],
            event_type="task.accepted",
            actor=actor,
            payload={
                "task_id": task_id,
                "evidence_id": evidence["id"],
                "note": note,
            },
        )
        return task

    def request_revision(
        self, *, task_id: str, note: str = "", actor: str = "human:leader"
    ) -> dict[str, Any]:
        """Send work back. This is also a human call, never the model's."""
        task = self.repo.require_task(task_id)
        evidence = self.repo.latest_evidence(task_id)
        if not evidence:
            raise ValueError("no evidence has been read yet, nothing to send back")
        self.repo.set_evidence_state(evidence["id"], "revise_requested")
        task = self.repo.update_task(task_id, status=TaskStatus.NEEDS_REVISION.value)
        self.repo.add_event(
            project_id=task["project_id"],
            event_type="task.revision_requested",
            actor=actor,
            payload={"task_id": task_id, "note": note},
        )
        return task

    def task_context(self, task_id: str) -> dict[str, Any]:
        task = self.repo.require_task(task_id)
        project = self.repo.require_project(task["project_id"])
        manifest = project.get("manifest") or {}
        contracts = [
            contract
            for contract in manifest.get("contracts", [])
            if contract.get("id") == task.get("output_contract_id")
            or task.get("manifest_key") in contract.get("consumer_tasks", [])
        ]
        upstream = []
        for dependency in task.get("dependencies", []):
            upstream_task = self.repo.task_by_manifest_key(task["project_id"], dependency)
            if upstream_task:
                artifact = self.repo.latest_artifact(upstream_task["id"])
                upstream.append(
                    {
                        "manifest_key": dependency,
                        "title": upstream_task["title"],
                        "status": upstream_task["status"],
                        "latest_artifact": {
                            "filename": artifact["filename"],
                            "version": artifact["version"],
                            "id": artifact["id"],
                        }
                        if artifact
                        else None,
                    }
                )
        member = self.repo.get_member(task["owner_id"]) if task.get("owner_id") else None
        return {
            "task": {
                "id": task["id"],
                "title": task["title"],
                "description": task["description"],
                "status": task["status"],
                "acceptance_criteria": task["acceptance_criteria"],
                "expected_artifacts": task["expected_artifacts"],
                "due_at": task["due_at"],
                "estimated_hours": task["estimated_hours"],
            },
            "project": {
                "id": project["id"],
                "title": project["title"],
                "course": project["course"],
                "deadline": project["deadline"],
            },
            "member": {"id": member["id"], "name": member["name"]} if member else None,
            "contracts": contracts,
            "upstream": upstream,
            "latest_evidence": self.repo.latest_evidence(task_id),
            "context_policy": "project-transparent: all project tasks and artifacts are visible",
        }

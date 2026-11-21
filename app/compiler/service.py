from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.agents.llm import LLMClient, LLMRuntimeError
from app.compiler.models import (
    CompilerDraftSession,
    CompilerDraftTurn,
    CompilerSourceDoc,
    SpecPatchOperation,
)
from app.models import ManifestTask, ProjectManifest
from app.profiles.service import ProfileService
from app.services.extractors import ExtractorRegistry, resolve_artifact_path
from app.utils import iso, new_id, safe_filename

# v0.8.0 models expose release policy as a Literal, not the A-version enum.
RELEASE_POLICIES = {"leader_gate", "auto_pass"}


class CompilerProposalOutput(BaseModel):
    """Structured output of the Pydantic AI Project Compiler Agent."""

    summary: str = Field(description="一句话概括本轮草稿调整")
    operations: list[SpecPatchOperation] = Field(
        default_factory=list,
        description="待应用的 Spec DAG 局部结构变更操作列表",
    )


class CompilerModuleService:
    """Stand-alone Project Compiler module.

    Decoupled from Core SQLite tables:
    - Manages multi-source input docs (upload / Canvas / LMS / paste) via ExtractorRegistry.
    - Reads member capability profiles via ProfileService (read-only).
    - Uses native Pydantic AI read-only inspection tools (`list_source_docs`,
      `inspect_source_doc`, `get_member_profiles`, `get_current_manifest`) when enabled.
    - Supports multi-turn interactive drafting and partial structural DAG edits
      (including task reassignment, which is strictly a Layer 1 Spec change).
    - Delivers validated ProjectManifest or Layer 1 preview payloads to Core;
      never mutates Core tasks or events directly.
    """

    def __init__(
        self,
        *,
        artifact_dir: Path,
        llm: LLMClient,
        profiles: ProfileService,
        extractors: ExtractorRegistry | None = None,
    ):
        self.artifact_dir = Path(artifact_dir)
        self.llm = llm
        self.profiles = profiles
        self.extractors = extractors or ExtractorRegistry.default()

    # ------------------------------------------------------------ persistence
    def _session_dir(self, project_id: str, session_id: str) -> Path:
        return (
            self.artifact_dir
            / safe_filename(project_id)
            / "compiler"
            / safe_filename(session_id)
        )

    def _session_path(self, project_id: str, session_id: str) -> Path:
        return self._session_dir(project_id, session_id) / "session.json"

    def _save_session(self, session: CompilerDraftSession) -> CompilerDraftSession:
        session.updated_at = iso()
        path = self._session_path(session.project_id, session.id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(session.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return session

    def get_session(self, project_id: str, session_id: str) -> CompilerDraftSession:
        path = self._session_path(project_id, session_id)
        if not path.is_file():
            raise KeyError(f"compiler session not found: {session_id}")
        return CompilerDraftSession.model_validate_json(path.read_text(encoding="utf-8"))

    def list_sessions(self, project_id: str) -> list[CompilerDraftSession]:
        root = self.artifact_dir / safe_filename(project_id) / "compiler"
        if not root.is_dir():
            return []
        sessions: list[CompilerDraftSession] = []
        for path in sorted(root.glob("*/session.json")):
            sessions.append(
                CompilerDraftSession.model_validate_json(path.read_text(encoding="utf-8"))
            )
        return sessions

    # --------------------------------------------------------- session lifecycle
    def create_session(
        self,
        *,
        project_id: str,
        mode: str = "partial_edit",
        base_manifest: dict[str, Any] | None = None,
    ) -> CompilerDraftSession:
        now = iso()
        session = CompilerDraftSession(
            id=new_id("cmp"),
            project_id=project_id,
            mode="initial" if mode == "initial" else "partial_edit",
            candidate_manifest=copy.deepcopy(base_manifest) if base_manifest else None,
            created_at=now,
            updated_at=now,
        )
        return self._save_session(session)

    def add_source_file(
        self,
        *,
        project_id: str,
        session_id: str,
        filename: str,
        channel: str = "upload",
        raw_bytes: bytes | None = None,
        content: str | None = None,
    ) -> CompilerSourceDoc:
        session = self.get_session(project_id, session_id)
        if raw_bytes is None and content is None:
            raise ValueError("either raw_bytes or content is required")

        doc_id = new_id("src")
        clean_name = safe_filename(filename)
        rel_path = f"{safe_filename(project_id)}/compiler/{safe_filename(session_id)}/sources/{doc_id}_{clean_name}"
        target = self.artifact_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        if raw_bytes is not None:
            target.write_bytes(raw_bytes)
        else:
            target.write_text(content or "", encoding="utf-8")

        extracted, note = self.extractors.extract(target)
        doc = CompilerSourceDoc(
            id=doc_id,
            filename=clean_name,
            channel=channel,
            rel_path=rel_path,
            char_count=len(extracted) if extracted else 0,
            extract_note=note,
            uploaded_at=iso(),
        )
        session.source_docs.append(doc)
        self._save_session(session)
        return doc

    def inspect_source_doc(
        self, project_id: str, session_id: str, doc_id: str, *, offset: int = 0, limit: int = 6000
    ) -> dict[str, Any]:
        """Read-only inspection tool used by the Compiler Agent to read uploaded docs on demand."""
        session = self.get_session(project_id, session_id)
        doc = next((d for d in session.source_docs if d.id == doc_id), None)
        if doc is None:
            raise KeyError(f"source document not found: {doc_id}")
        resolved = resolve_artifact_path(self.artifact_dir, doc.rel_path)
        if resolved is None:
            return {"doc_id": doc_id, "filename": doc.filename, "content": None, "note": "文件不存在"}
        text, note = self.extractors.extract(resolved)
        if text is None:
            return {"doc_id": doc_id, "filename": doc.filename, "content": None, "note": note}
        sliced = text[max(0, offset) : max(0, offset) + max(1, limit)]
        return {
            "doc_id": doc_id,
            "filename": doc.filename,
            "total_chars": len(text),
            "offset": offset,
            "content": sliced,
            "note": note,
        }

    # --------------------------------------------------------- draft iteration
    def iterate_draft(
        self,
        *,
        project_id: str,
        session_id: str,
        instruction: str,
        patch_operations: list[SpecPatchOperation],
        members: list[dict[str, Any]],
        project_meta: dict[str, Any],
    ) -> CompilerDraftSession:
        session = self.get_session(project_id, session_id)
        if session.status != "drafting":
            raise ValueError(f"compiler session is already {session.status}")

        member_ids = {m["id"] for m in members}
        ops = list(patch_operations)
        summary = ""

        if not ops and instruction.strip() and self.llm.enabled:
            ops, summary = self._propose_ops_with_llm(
                session=session,
                instruction=instruction.strip(),
                members=members,
                project_meta=project_meta,
            )

        if ops:
            if not isinstance(session.candidate_manifest, dict):
                raise ValueError("session has no base manifest to patch")
            candidate = self._apply_ops_to_manifest(
                session.candidate_manifest,
                ops,
                member_ids=member_ids,
                owner_overrides=session.owner_overrides,
            )
            session.candidate_manifest = candidate
            session.pending_ops.extend(ops)
            if not summary:
                summary = f"已应用 {len(ops)} 项结构变更草稿（待组长提交并批准）。"
        elif not summary:
            summary = "已记录组长意见（未配置模型且未提供结构化变更项）。"

        session.turns.append(
            CompilerDraftTurn(
                turn=len(session.turns) + 1,
                instruction=instruction.strip(),
                summary=summary,
                applied_ops=ops,
                created_at=iso(),
            )
        )
        return self._save_session(session)

    def _apply_ops_to_manifest(
        self,
        manifest_dict: dict[str, Any],
        ops: list[SpecPatchOperation],
        *,
        member_ids: set[str],
        owner_overrides: dict[str, str],
    ) -> dict[str, Any]:
        candidate = copy.deepcopy(manifest_dict)
        tasks_list: list[dict[str, Any]] = list(candidate.get("tasks") or [])

        for op in ops:
            if op.op == "reassign_task":
                if not op.owner_id or op.owner_id not in member_ids:
                    raise ValueError(f"unknown owner_id for reassign_task: {op.owner_id}")
                if not any(t.get("id") == op.task_key for t in tasks_list):
                    raise ValueError(f"unknown task_key for reassign_task: {op.task_key}")
                owner_overrides[op.task_key] = op.owner_id

            elif op.op == "update_task":
                target = next((t for t in tasks_list if t.get("id") == op.task_key), None)
                if target is None:
                    raise ValueError(f"unknown task_key for update_task: {op.task_key}")
                if op.title is not None:
                    target["title"] = op.title
                if op.description is not None:
                    target["description"] = op.description
                if op.depends_on is not None:
                    target["depends_on"] = list(op.depends_on)
                if op.acceptance_checks is not None:
                    target["acceptance_checks"] = list(op.acceptance_checks)
                if op.estimated_hours is not None:
                    target["estimated_hours"] = op.estimated_hours
                if op.release_policy is not None:
                    if op.release_policy not in RELEASE_POLICIES:
                        raise ValueError(f"invalid release_policy: {op.release_policy}")
                    target["release_policy"] = op.release_policy
                if op.owner_id is not None:
                    if op.owner_id not in member_ids:
                        raise ValueError(f"unknown owner_id: {op.owner_id}")
                    owner_overrides[op.task_key] = op.owner_id

            elif op.op == "add_task":
                if any(t.get("id") == op.task_key for t in tasks_list):
                    raise ValueError(f"task_key already exists: {op.task_key}")
                if not op.title:
                    raise ValueError("add_task requires title")
                policy = op.release_policy or "auto_pass"
                if policy not in RELEASE_POLICIES:
                    raise ValueError(f"invalid release_policy: {policy}")
                new_task = ManifestTask(
                    id=op.task_key,
                    title=op.title,
                    description=op.description or "",
                    depends_on=list(op.depends_on or []),
                    acceptance_checks=list(op.acceptance_checks or []),
                    estimated_hours=op.estimated_hours or 4.0,
                    release_policy=policy,
                )
                tasks_list.append(new_task.model_dump(mode="json"))
                if op.owner_id is not None:
                    if op.owner_id not in member_ids:
                        raise ValueError(f"unknown owner_id: {op.owner_id}")
                    owner_overrides[op.task_key] = op.owner_id

            elif op.op == "remove_task":
                before = len(tasks_list)
                tasks_list = [t for t in tasks_list if t.get("id") != op.task_key]
                if len(tasks_list) == before:
                    raise ValueError(f"unknown task_key for remove_task: {op.task_key}")
                owner_overrides.pop(op.task_key, None)

        candidate["tasks"] = tasks_list
        try:
            validated = ProjectManifest.model_validate(candidate)
        except ValidationError as exc:
            raise ValueError(
                f"invalid candidate Spec DAG: {exc.errors()[0]['msg']}"
            ) from exc
        return validated.model_dump(mode="json")

    def _propose_ops_with_llm(
        self,
        *,
        session: CompilerDraftSession,
        instruction: str,
        members: list[dict[str, Any]],
        project_meta: dict[str, Any],
    ) -> tuple[list[SpecPatchOperation], str]:
        if self.llm.supports_native_tools:
            return self._propose_ops_with_pydantic_ai(
                session=session,
                instruction=instruction,
                members=members,
                project_meta=project_meta,
            )

        profiles_summary = self.profiles.summarize_for_compiler(session.project_id, members)
        doc_snippets = []
        for doc in session.source_docs[:6]:
            inspected = self.inspect_source_doc(
                session.project_id, session.id, doc.id, offset=0, limit=2500
            )
            doc_snippets.append(
                {
                    "id": doc.id,
                    "filename": doc.filename,
                    "channel": doc.channel,
                    "excerpt": (inspected.get("content") or "")[:2500],
                }
            )
        outcome = self.llm.json_result(
            system=(
                "你是 TeamPlane 的独立 Project Compiler Agent。你负责根据组长意见、上传资料和成员人物画像，"
                "产出严格合法的 Spec DAG 局部结构变更操作（支持 update_task / reassign_task / add_task / remove_task）。"
                "所有依赖关系不得产生环路或引用不存在的 task_key；负责人必须填写准确的 member_id。"
            ),
            user=json.dumps(
                {
                    "project": project_meta,
                    "instruction": instruction,
                    "current_manifest": session.candidate_manifest,
                    "member_profiles": profiles_summary,
                    "source_docs": doc_snippets,
                    "recent_turns": [t.model_dump(mode="json") for t in session.turns[-5:]],
                },
                ensure_ascii=False,
            ),
            schema_hint={
                "summary": "string，一句话概括本轮草稿调整",
                "operations": [
                    {
                        "op": "update_task | reassign_task | add_task | remove_task",
                        "task_key": "T2",
                        "title": "string | null",
                        "description": "string | null",
                        "owner_id": "mbr_xxx | null",
                        "depends_on": ["T1"],
                        "acceptance_checks": ["string"],
                        "release_policy": "auto_pass | leader_gate | null",
                        "reason": "string",
                    }
                ],
            },
        )
        if not outcome.ok or not outcome.value:
            return [], f"模型未返回有效变更提案（{outcome.error_kind}），请重试或直接提交结构化变更。"
        raw_ops = outcome.value.get("operations") or []
        parsed: list[SpecPatchOperation] = []
        for item in raw_ops:
            if isinstance(item, dict) and item.get("op") and item.get("task_key"):
                parsed.append(SpecPatchOperation.model_validate(item))
        return parsed, str(outcome.value.get("summary") or "")

    def _propose_ops_with_pydantic_ai(
        self,
        *,
        session: CompilerDraftSession,
        instruction: str,
        members: list[dict[str, Any]],
        project_meta: dict[str, Any],
    ) -> tuple[list[SpecPatchOperation], str]:
        """Run native Pydantic AI Compiler Agent with read-only document & profile tools."""

        def list_source_docs() -> list[dict[str, Any]]:
            """列出当前编译会话中已上传或导入的项目资料清单。"""
            return [
                {
                    "doc_id": doc.id,
                    "filename": doc.filename,
                    "channel": doc.channel,
                    "char_count": doc.char_count,
                }
                for doc in session.source_docs
            ]

        def inspect_source_doc(doc_id: str, offset: int = 0, limit: int = 4000) -> dict[str, Any]:
            """按需分段读取指定项目资料的文本内容。"""
            return self.inspect_source_doc(
                session.project_id, session.id, doc_id, offset=offset, limit=limit
            )

        def get_member_profiles() -> list[dict[str, Any]]:
            """从独立人物画像模块获取小组成员的能力标签、偏好角色与每周可用工时。"""
            return self.profiles.summarize_for_compiler(session.project_id, members)

        def get_current_manifest() -> dict[str, Any]:
            """获取当前第一层 Spec DAG 候选清单与负责人覆盖表。"""
            return {
                "manifest": session.candidate_manifest,
                "owner_overrides": session.owner_overrides,
            }

        try:
            run = self.llm.run_agent(
                system=(
                    "你是 TeamPlane 的独立 Project Compiler Agent。你可以调用只读工具按需查阅项目资料、"
                    "成员人物画像和当前第一层 Spec DAG，再输出严格合法的局部结构变更操作（支持 update_task / "
                    "reassign_task / add_task / remove_task）。不得引入依赖环路或未知 task_key，改派负责人必须填写准确的 member_id。"
                ),
                user=json.dumps(
                    {
                        "project": project_meta,
                        "instruction": instruction,
                        "source_doc_count": len(session.source_docs),
                        "recent_turns": [t.model_dump(mode="json") for t in session.turns[-5:]],
                    },
                    ensure_ascii=False,
                ),
                output_type=CompilerProposalOutput,
                tools=[
                    list_source_docs,
                    inspect_source_doc,
                    get_member_profiles,
                    get_current_manifest,
                ],
                temperature=0.1,
                request_limit=12,
            )
            output = getattr(run, "output", None)
            if not isinstance(output, CompilerProposalOutput):
                raise LLMRuntimeError("parse_error", "模型没有返回可用的编译提案")
        except LLMRuntimeError as exc:
            return [], f"Compiler Agent 调用失败（{exc.kind}），请重试或直接提交结构化变更。"
        except Exception as exc:  # endpoint died mid-run, tool schema rejected, etc.
            return [], f"Compiler Agent 调用中断（{type(exc).__name__}），请重试或直接提交结构化变更。"
        return output.operations, output.summary

    # --------------------------------------------------- Core delivery payload
    def build_preview_payload(
        self,
        *,
        project_id: str,
        session_id: str,
        current_tasks: list[dict[str, Any]],
        base_seq: int,
        reason: str = "",
    ) -> tuple[str, dict[str, Any]]:
        """Build a Layer 1 `dag_previews` payload for leader approval (never mutates Core)."""
        session = self.get_session(project_id, session_id)
        if not session.candidate_manifest:
            raise ValueError("compiler session has no candidate manifest to commit")
        validated = ProjectManifest.model_validate(session.candidate_manifest)
        by_key = {(t.get("manifest_key") or t["id"]): t for t in current_tasks}

        node_changes: list[dict[str, Any]] = []
        added_tasks: list[dict[str, Any]] = []
        spec_keys = {spec.id for spec in validated.tasks}
        removed_task_ids = [
            t["id"]
            for key, t in by_key.items()
            if key not in spec_keys
        ]

        primary_task_id = current_tasks[0]["id"] if current_tasks else ""
        for spec in validated.tasks:
            existing = by_key.get(spec.id)
            if existing is None:
                added_tasks.append(
                    {
                        **spec.model_dump(mode="json"),
                        "owner_id": session.owner_overrides.get(spec.id),
                    }
                )
                continue

            change: dict[str, Any] = {
                "task_id": existing["id"],
                "manifest_key": spec.id,
                "title": spec.title,
                "direction": "target",
                "old_status": existing["status"],
                "new_status": existing["status"],
                "reason": reason or "Project Compiler 局部结构变更",
            }
            changed = False
            if spec.title != existing.get("title"):
                change["new_title"] = spec.title
                changed = True
            if spec.description != existing.get("description"):
                change["new_description"] = spec.description
                changed = True
            if list(spec.acceptance_checks) != list(existing.get("acceptance_criteria") or []):
                change["old_criteria"] = existing.get("acceptance_criteria") or []
                change["new_criteria"] = list(spec.acceptance_checks)
                changed = True
            if list(spec.depends_on) != list(existing.get("dependencies") or []):
                change["new_dependencies"] = list(spec.depends_on)
                changed = True
            if spec.release_policy != (existing.get("release_policy") or "auto_pass"):
                change["new_release_policy"] = spec.release_policy
                changed = True
            new_owner = session.owner_overrides.get(spec.id)
            if new_owner and new_owner != existing.get("owner_id"):
                change["old_owner_id"] = existing.get("owner_id")
                change["new_owner_id"] = new_owner
                changed = True
            if changed:
                if not primary_task_id:
                    primary_task_id = existing["id"]
                node_changes.append(change)

        if not node_changes and not added_tasks and not removed_task_ids:
            raise ValueError("compiler draft has no structural changes compared to current DAG")

        if node_changes:
            primary_task_id = node_changes[0]["task_id"]

        session.status = "committed"
        self._save_session(session)

        payload = {
            "project_id": project_id,
            "task_id": primary_task_id,
            "action": "compiler_patch",
            "session_id": session.id,
            "reason": reason or "Project Compiler 局部 DAG 结构改动",
            "base_seq": base_seq,
            "summary": (
                f"Compiler 局部变更预览：修改 {len(node_changes)} 项、新增 {len(added_tasks)} 项、"
                f"移除 {len(removed_task_ids)} 项，等待组长批准后写入第一层 Spec DAG。"
            ),
            "node_changes": node_changes,
            "added_tasks": added_tasks,
            "removed_task_ids": removed_task_ids,
            "candidate_manifest": validated.model_dump(mode="json"),
            "contract_notes": [],
        }
        return primary_task_id, payload

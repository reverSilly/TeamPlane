from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.agents.compiler import load_manifest
from app.agents.llm import LLMClient
from app.agents.prompts import AUDITOR_SYSTEM
from app.models import CheckStatus, EvidenceCheck, EvidenceResult, EvidenceState
from app.repository import Repository, count_words

PLACEHOLDER_PATTERNS = [
    r"\bTODO\b",
    r"\bTBD\b",
    r"\bFIXME\b",
    r"lorem ipsum",
    r"待补充",
    r"稍后完善",
    r"此处省略",
    r"占位",
]
COMMENT_ONLY_LINE = re.compile(r"^\s*(#|//|/\*|\*|<!--)")


class EvidenceAuditor:
    """Turn raw artifacts into explicit, challengeable evidence.

    Deterministic checks run first. A model can add a qualitative rubric check,
    but it cannot erase a failed deterministic result.
    """

    def __init__(self, repository: Repository, artifact_dir: Path, llm: LLMClient):
        self.repo = repository
        self.artifact_dir = artifact_dir
        self.llm = llm

    def audit_latest(self, project_id: str) -> list[dict[str, Any]]:
        project = self.repo.require_project(project_id)
        manifest = load_manifest(project)
        results: list[dict[str, Any]] = []
        for task in self.repo.list_tasks(project_id):
            artifact = self.repo.latest_artifact(task["id"])
            if not artifact:
                continue
            latest = self.repo.latest_evidence(task["id"])
            if latest and latest["artifact_id"] == artifact["id"]:
                results.append(latest)
                continue
            result = self.audit_artifact(project, task, artifact, manifest)
            record = self.repo.add_evidence(
                project_id=project_id,
                task_id=task["id"],
                artifact_id=artifact["id"],
                state=result.state.value,
                summary=result.summary,
                checks=[check.model_dump(mode="json") for check in result.checks],
                confidence=result.confidence,
            )
            if result.state == EvidenceState.FAILED:
                self.repo.update_task(task["id"], status="needs_revision")
            elif result.state in {EvidenceState.PASSED, EvidenceState.NEEDS_REVIEW}:
                self.repo.update_task(task["id"], status="evidence_received")
            self.repo.add_event(
                project_id=project_id,
                event_type="evidence.audited",
                actor="agent:evidence-auditor",
                payload={
                    "task_id": task["id"],
                    "artifact_id": artifact["id"],
                    "state": result.state.value,
                    "confidence": result.confidence,
                    "failed_checks": [
                        check.check_id
                        for check in result.checks
                        if check.status == CheckStatus.FAIL
                    ],
                },
            )
            results.append(record)
        return results

    def audit_artifact(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        artifact: dict[str, Any],
        manifest=None,
    ) -> EvidenceResult:
        content, content_available = self._read_content(artifact)
        checks: list[EvidenceCheck] = [
            EvidenceCheck(
                check_id="artifact.present",
                kind="presence",
                status=CheckStatus.PASS,
                message=f"已收到 {artifact['filename']}（版本 {artifact['version']}）。",
                source_ref=artifact["id"],
            )
        ]

        if not content_available:
            checks.append(
                EvidenceCheck(
                    check_id="artifact.content",
                    kind="content",
                    status=CheckStatus.UNKNOWN,
                    message="产物位于外部链接，当前无法读取内容；需要成员授权访问或补传快照。",
                    source_ref=artifact.get("external_uri"),
                )
            )
        else:
            checks.extend(self._content_checks(content, task, artifact))

        contract = None
        if manifest and task.get("output_contract_id"):
            contract = next(
                (item for item in manifest.contracts if item.id == task["output_contract_id"]),
                None,
            )
        if contract:
            checks.extend(self._contract_checks(content or "", contract))

        if self.llm.enabled and content_available and content:
            qualitative = self._qualitative_check(task, content)
            if qualitative:
                checks.append(qualitative)

        failed = [check for check in checks if check.status == CheckStatus.FAIL]
        unknown = [check for check in checks if check.status == CheckStatus.UNKNOWN]
        if failed:
            state = EvidenceState.FAILED
        elif unknown:
            state = EvidenceState.NEEDS_REVIEW
        else:
            state = EvidenceState.PASSED

        known = len(checks) - len(unknown)
        confidence = max(0.0, min(1.0, known / max(len(checks), 1) * 0.75 + 0.25))
        summary = self._summarize(state, checks, artifact)
        return EvidenceResult(
            artifact_id=artifact["id"],
            task_id=task["id"],
            state=state,
            summary=summary,
            checks=checks,
            confidence=round(confidence, 2),
        )

    def _read_content(self, artifact: dict[str, Any]) -> tuple[str | None, bool]:
        path = artifact.get("content_path")
        if not path:
            return None, False
        file_path = Path(path)
        if not file_path.exists():
            return None, False
        try:
            return file_path.read_text(encoding="utf-8", errors="replace"), True
        except OSError:
            return None, False

    def _content_checks(
        self, content: str, task: dict[str, Any], artifact: dict[str, Any]
    ) -> list[EvidenceCheck]:
        checks: list[EvidenceCheck] = []
        words = count_words(content)
        non_whitespace = len(content.strip())
        min_words = 12 if artifact["kind"] == "document" else 1
        if non_whitespace == 0:
            checks.append(
                EvidenceCheck(
                    check_id="artifact.non_empty",
                    kind="content",
                    status=CheckStatus.FAIL,
                    message="文件为空，无法进行验收。",
                )
            )
        elif artifact["kind"] == "document" and words < min_words:
            checks.append(
                EvidenceCheck(
                    check_id="artifact.substantive",
                    kind="content",
                    status=CheckStatus.FAIL,
                    message=f"正文仅约 {words} 个词，不足以覆盖任务验收项。",
                )
            )
        else:
            checks.append(
                EvidenceCheck(
                    check_id="artifact.non_empty",
                    kind="content",
                    status=CheckStatus.PASS,
                    message=f"产物可读，约 {words} 个词。",
                )
            )

        found = sorted(
            {
                match.group(0)
                for pattern in PLACEHOLDER_PATTERNS
                for match in re.finditer(pattern, content, re.IGNORECASE)
            }
        )
        if found:
            checks.append(
                EvidenceCheck(
                    check_id="artifact.placeholders",
                    kind="content",
                    status=CheckStatus.FAIL,
                    message=f"发现未完成占位内容：{', '.join(found)}。",
                    details={"matches": found},
                )
            )
        else:
            checks.append(
                EvidenceCheck(
                    check_id="artifact.placeholders",
                    kind="content",
                    status=CheckStatus.PASS,
                    message="未发现常见占位符。",
                )
            )

        meaningful_lines = [
            line.strip()
            for line in content.splitlines()
            if line.strip() and not COMMENT_ONLY_LINE.match(line)
        ]
        if len(meaningful_lines) >= 6:
            unique_ratio = len(set(meaningful_lines)) / len(meaningful_lines)
            if unique_ratio < 0.35:
                checks.append(
                    EvidenceCheck(
                        check_id="artifact.repetition",
                        kind="content",
                        status=CheckStatus.FAIL,
                        message="内容重复率过高，疑似模板化填充，不能视为有效增量。",
                        details={"unique_line_ratio": round(unique_ratio, 2)},
                    )
                )
        return checks

    def _contract_checks(self, content: str, contract) -> list[EvidenceCheck]:
        checks: list[EvidenceCheck] = []
        if contract.format == "json":
            try:
                payload = json.loads(content)
            except json.JSONDecodeError:
                checks.append(
                    EvidenceCheck(
                        check_id="contract.valid_json",
                        kind="contract",
                        status=CheckStatus.FAIL,
                        message=f"交付契约 {contract.id} 要求 JSON，但提交内容无法解析为 JSON。",
                        source_ref=contract.id,
                    )
                )
                return checks
            checks.append(
                EvidenceCheck(
                    check_id="contract.valid_json",
                    kind="contract",
                    status=CheckStatus.PASS,
                    message="交付物是合法 JSON。",
                    source_ref=contract.id,
                )
            )
            if isinstance(payload, dict) and "data" in payload and isinstance(payload["data"], list):
                sample = payload["data"][0] if payload["data"] else {}
            else:
                sample = payload[0] if isinstance(payload, list) and payload else payload
            fields = set(sample.keys()) if isinstance(sample, dict) else set()
            missing = [field for field in contract.required_fields if field not in fields]
            if missing:
                checks.append(
                    EvidenceCheck(
                        check_id="contract.required_fields",
                        kind="contract",
                        status=CheckStatus.FAIL,
                        message=(
                            f"缺少下游必需字段：{', '.join(missing)}；"
                            f"当前字段为 {', '.join(sorted(fields)) or '无'}。"
                        ),
                        source_ref=contract.id,
                        details={"missing": missing, "actual": sorted(fields)},
                    )
                )
            else:
                checks.append(
                    EvidenceCheck(
                        check_id="contract.required_fields",
                        kind="contract",
                        status=CheckStatus.PASS,
                        message=f"下游契约字段完整（{', '.join(contract.required_fields)}）。",
                        source_ref=contract.id,
                    )
                )
        return checks

    def _qualitative_check(self, task: dict[str, Any], content: str) -> EvidenceCheck | None:
        payload = self.llm.json(
            system=AUDITOR_SYSTEM,
            user=(
                f"任务：{task['title']}\n验收项：{task.get('acceptance_criteria', [])}\n"
                f"产物节选：\n{content[:8000]}\n\n"
                "判断产物是否实质覆盖验收项。status 只能是 pass/fail/unknown；"
                "message 引用具体内容，不得评价个人。"
            ),
            schema_hint={"status": "pass|fail|unknown", "message": "string"},
        )
        if not payload or payload.get("status") not in {"pass", "fail", "unknown"}:
            return None
        return EvidenceCheck(
            check_id="rubric.qualitative",
            kind="qualitative",
            status=CheckStatus(payload["status"]),
            message=str(payload.get("message", ""))[:500],
            deterministic=False,
            source_ref="task.acceptance_checks",
        )

    @staticmethod
    def _summarize(
        state: EvidenceState, checks: list[EvidenceCheck], artifact: dict[str, Any]
    ) -> str:
        failures = [check for check in checks if check.status == CheckStatus.FAIL]
        unknowns = [check for check in checks if check.status == CheckStatus.UNKNOWN]
        if state == EvidenceState.FAILED:
            return (
                f"对 {artifact['filename']} 的审计未通过："
                + "；".join(check.message for check in failures[:2])
            )
        if state == EvidenceState.NEEDS_REVIEW:
            return (
                f"{artifact['filename']} 已收到，但仍有信息无法验证："
                + "；".join(check.message for check in unknowns[:2])
            )
        return f"{artifact['filename']} 已通过当前确定性检查，等待 Leader 进行里程碑验收。"

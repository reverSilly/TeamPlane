from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.agents.compiler import load_manifest
from app.agents.llm import LLMClient
from app.agents.prompts import CHECKER_SYSTEM
from app.config import Settings
from app.models import (
    CriterionReview,
    CriterionVerdict,
    EvidenceResult,
    EvidenceState,
)
from app.phases import current_phase
from app.repository import Repository

MAX_CHARS = 14000

TEXT_SUFFIXES = {
    ".md", ".markdown", ".txt", ".rst", ".csv", ".json", ".yaml", ".yml",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".vue", ".go", ".java", ".c",
    ".cpp", ".h", ".sql", ".html", ".css", ".sh", ".toml", ".ini",
}

BINARY_FORMATS = {
    ".xlsx": "Excel 表格", ".xls": "Excel 表格", ".docx": "Word 文档",
    ".doc": "Word 文档", ".pptx": "幻灯片", ".pdf": "PDF",
    ".png": "图片", ".jpg": "图片", ".jpeg": "图片", ".zip": "压缩包",
}


class EvidenceChecker:
    """Read an artifact and write a report about it.

    This used to be a rule engine that compared word counts, placeholder
    patterns and JSON field names. That approach broke on everything except
    code: a two-line chart caption is finished work, and a legitimate TODO list
    in a report was scored as an unfinished deliverable.

    Now the checker reads the artifact the way a careful reader would, writes a
    report that quotes what it is responding to, and recommends one of three
    next moves. It never accepts or rejects anything. Acceptance is recorded
    separately, by a person.
    """

    def __init__(
        self, repository: Repository, artifact_dir: Path, llm: LLMClient, settings: Settings
    ):
        self.repo = repository
        self.artifact_dir = artifact_dir
        self.llm = llm
        self.settings = settings

    # ------------------------------------------------------------------ public
    def read_latest(self, project_id: str) -> list[dict[str, Any]]:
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

            result = self.read_artifact(project, task, artifact, manifest)
            record = self.repo.add_evidence(
                project_id=project_id,
                task_id=task["id"],
                artifact_id=artifact["id"],
                state=result.state.value,
                summary=result.summary,
                report=result.report,
                recommendation=result.recommendation,
                model=result.model,
                reviews=[review.model_dump(mode="json") for review in result.reviews],
            )
            if result.state == EvidenceState.REVIEWED:
                self.repo.update_task(task["id"], status="evidence_received")
            self.repo.add_event(
                project_id=project_id,
                event_type="evidence.reported",
                actor="agent:evidence-checker",
                payload={
                    "task_id": task["id"],
                    "artifact_id": artifact["id"],
                    "state": result.state.value,
                    "recommendation": result.recommendation,
                    "model": result.model,
                    "unmet": [
                        review.criterion
                        for review in result.reviews
                        if review.verdict == CriterionVerdict.NOT_MET
                    ],
                },
            )
            results.append(record)
        return results

    def read_artifact(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        artifact: dict[str, Any],
        manifest=None,
    ) -> EvidenceResult:
        content, unreadable_reason = self._read_content(artifact)
        if content is None:
            return EvidenceResult(
                artifact_id=artifact["id"],
                task_id=task["id"],
                state=EvidenceState.RECEIVED,
                summary=f"已收到 {artifact['filename']}，但内容无法读取：{unreadable_reason}",
                report=(
                    f"### 读取情况\n\n{artifact['filename']} 已经收到，但模型读不到里面的内容："
                    f"{unreadable_reason}\n\n"
                    "这不影响该文件作为交付记录存在，只是暂时无法据此写出对照判据的意见。"
                    "如果可以，请补充一份文字说明（做了什么、结论是什么、哪些地方还没做），"
                    "或者把关键内容导出成文本再交一次。"
                ),
                recommendation="need_more_info",
                reviews=[],
                model="",
            )

        prompt = self._build_prompt(project, task, artifact, content, unreadable_reason, manifest)
        payload = self.llm.json(
            system=self._system(),
            user=prompt,
            schema_hint={
                "report": "string，多段自然语言报告，引用产物原文",
                "recommendation": "accept | revise | need_more_info",
                "reviews": [
                    {
                        "criterion": "string，照抄验收项",
                        "verdict": "met | partial | not_met | unclear",
                        "quote": "string，产物中的原文片段",
                        "comment": "string，为什么这样读",
                    }
                ],
            },
        )

        if payload:
            return self._from_payload(project, task, artifact, payload)

        # Model unavailable or unparsable: say so instead of inventing a verdict.
        fallback = self.llm.text(system=self._system(), user=prompt)
        return EvidenceResult(
            artifact_id=artifact["id"],
            task_id=task["id"],
            state=EvidenceState.RECEIVED,
            summary=f"{artifact['filename']} 已收到，尚未生成审读意见。",
            report=fallback
            or (
                "### 尚未生成审读意见\n\n"
                "当前没有可用的模型，所以这份产物还没有被读过。"
                "它既不算通过，也不算不通过——只是还没人（或模型）看过。"
            ),
            recommendation="need_more_info",
            reviews=[],
            model=self.settings.llm_model if self.llm.enabled else "",
        )

    # ----------------------------------------------------------------- helpers
    def _system(self) -> str:
        phase = current_phase(self.settings)
        return f"{CHECKER_SYSTEM}\n\n{phase.briefing()}"

    def _build_prompt(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        artifact: dict[str, Any],
        content: str,
        note: str,
        manifest,
    ) -> str:
        criteria = task.get("acceptance_criteria") or []
        contracts = []
        if manifest and task.get("output_contract_id"):
            contract = next(
                (item for item in manifest.contracts if item.id == task["output_contract_id"]),
                None,
            )
            if contract:
                contracts.append(
                    f"- 契约 {contract.id}（{contract.name}）：下游需要字段 "
                    f"{', '.join(contract.required_fields) or '未指定'}，格式 {contract.format}"
                )

        upstream = task.get("dependencies") or []
        expected = [
            f"{item.get('title', '')}（{item.get('artifact_kind', 'document')}）"
            for item in (task.get("expected_artifacts") or [])
        ]
        submitted = [
            f"{item['filename']} v{item['version']}"
            for item in self.repo.list_artifacts(task["id"])
        ]
        excerpt = content[:MAX_CHARS]
        truncated = len(content) > MAX_CHARS

        return (
            f"## 任务\n{task['title']}\n{task.get('description', '')}\n\n"
            f"## 验收项（逐条回应，不要合并）\n"
            + ("\n".join(f"{index + 1}. {item}" for index, item in enumerate(criteria)) or "（未声明）")
            + "\n\n"
            + (f"## 声明的交付物清单\n{', '.join(expected)}\n" if expected else "")
            + (f"## 已提交产物历史\n{', '.join(submitted)}\n\n" if submitted else "\n")
            + ("## 上下游契约\n" + "\n".join(contracts) + "\n\n" if contracts else "")
            + (f"## 上游任务\n{', '.join(upstream)}\n\n" if upstream else "")
            + f"## 本次审读产物\n文件名：{artifact['filename']}（类型 {artifact['kind']}）\n"
            + (f"读取说明：{note}\n" if note else "")
            + f"\n```\n{excerpt}\n```\n"
            + (f"\n（内容较长，只截取了前 {MAX_CHARS} 字；请说明你的判断可能受此限制。）\n" if truncated else "")
            + "\n## 输出要求\n"
            "- report：写给这位成员看的报告。先说这份产物现在能支撑什么，再说缺什么。"
            "引用原文说明你依据的是哪一段，不要只给结论。\n"
            "- recommendation：accept（可以进入人工确认）/ revise（建议再改一版）/ "
            "need_more_info（信息不足，需要作者补充说明）。\n"
            "- reviews：每条验收项一条，verdict 只能是 met/partial/not_met/unclear，"
            "quote 必须是产物里真实存在的原文，找不到就留空并在 comment 里说明。\n"
            "- 不要评价成员本人，不要猜测他投入了多少时间。"
            "没有找到某条证据，只说“这份产物里没有看到”，不要说“没做”。\n"
        )

    def _from_payload(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        artifact: dict[str, Any],
        payload: dict[str, Any],
    ) -> EvidenceResult:
        raw_reviews = payload.get("reviews") or []
        reviews: list[CriterionReview] = []
        for item in raw_reviews:
            if not isinstance(item, dict) or not item.get("criterion"):
                continue
            verdict_raw = str(item.get("verdict", "unclear")).lower()
            verdict = (
                CriterionVerdict(verdict_raw)
                if verdict_raw in set(CriterionVerdict)
                else CriterionVerdict.UNCLEAR
            )
            reviews.append(
                CriterionReview(
                    criterion=str(item["criterion"])[:300],
                    verdict=verdict,
                    quote=str(item.get("quote", ""))[:500],
                    comment=str(item.get("comment", ""))[:800],
                )
            )

        recommendation = str(payload.get("recommendation", "")).lower()
        if recommendation not in {"accept", "revise", "need_more_info"}:
            recommendation = "need_more_info"

        report = str(payload.get("report", "")).strip()
        if not report:
            report = "模型没有写出报告正文；请人工判断这份产物。"

        return EvidenceResult(
            artifact_id=artifact["id"],
            task_id=task["id"],
            state=EvidenceState.REVIEWED,
            summary=self._summarize(report, recommendation, len(reviews)),
            report=report,
            recommendation=recommendation,
            reviews=reviews,
            model=self.settings.llm_model,
        )

    @staticmethod
    def _summarize(report: str, recommendation: str, review_count: int) -> str:
        head = " ".join(report.replace("\n", " ").split())
        head = head[:110] + ("…" if len(head) > 110 else "")
        label = {
            "accept": "建议确认",
            "revise": "建议再改一版",
            "need_more_info": "需要补充信息",
        }.get(recommendation, recommendation)
        return f"[{label} · {review_count} 条意见] {head}"

    def _read_content(self, artifact: dict[str, Any]) -> tuple[str | None, str]:
        """Return (text, note). ``text`` is None when the model cannot read it."""
        path = artifact.get("content_path")
        if not path:
            uri = artifact.get("external_uri")
            return None, f"这是一个外部链接（{uri}），模型无法访问链接里的内容"

        file_path = Path(path)
        if not file_path.exists():
            return None, "登记的文件已经不在服务器上"

        suffix = file_path.suffix.lower()
        if suffix in BINARY_FORMATS:
            extracted = self._extract_with_markitdown(file_path)
            if extracted:
                return extracted, f"已通过文档转换读取 {BINARY_FORMATS[suffix]}（{suffix}）正文"
            return None, (
                f"这是{BINARY_FORMATS[suffix]}（{suffix}），当前环境未启用二进制解析；"
                "需要导出为文本或补充一段文字说明"
            )
        if suffix and suffix not in TEXT_SUFFIXES:
            return None, f"未知的二进制格式（{suffix}），无法按文本读取"

        try:
            text = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return None, f"读取失败：{exc}"

        if not text.strip():
            return None, "文件是空的"
        return text, ""

    @staticmethod
    def _extract_with_markitdown(file_path: Path) -> str | None:
        try:
            from markitdown import MarkItDown  # type: ignore[import-not-found]
        except ImportError:
            return None
        try:
            result = MarkItDown().convert(str(file_path))
            text = (getattr(result, "text_content", None) or "").strip()
            # markitdown emits Markdown, so "user_id" comes back as "user\_id".
            # Undo the escaping that would otherwise distort quoted field names
            # in the report and look like a rendering bug to the reader.
            for escaped, plain in _MARKDOWN_ESCAPES:
                text = text.replace(escaped, plain)
            return text or None
        except Exception:
            return None


_MARKDOWN_ESCAPES = (("\\_", "_"), ("\\*", "*"), ("\\[", "["), ("\\]", "]"), ("\\#", "#"))


def describe_reviews(reviews: list[dict[str, Any]]) -> str:
    """Render stored reviews as a short text block for the delivery package."""
    if not reviews:
        return "（无逐条意见）"
    lines = []
    for item in reviews:
        lines.append(
            f"- [{item.get('verdict', 'unclear')}] {item.get('criterion', '')}\n"
            f"  {item.get('comment', '')}"
            + (f"\n  引用：{item['quote'][:160]}" if item.get("quote") else "")
        )
    return "\n".join(lines)


def load_reviews(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """Reviews are stored as JSON text; tolerate old rows that only have checks."""
    raw = evidence.get("reviews")
    if isinstance(raw, list):
        return raw
    try:
        return json.loads(evidence.get("reviews_json") or "[]")
    except json.JSONDecodeError:
        return []

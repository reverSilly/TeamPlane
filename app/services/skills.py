"""Skills: reusable, model-backed capabilities that produce real artifacts.

A skill is a named capability an agent (or a person in the workbench) can invoke:
"写周报", "做汇报幻灯片", "整理会议纪要". The point is that the output is a *file*
(docx/pptx/xlsx/md) a student can actually hand in, not a chat paragraph that has
to be copy-pasted somewhere else.

Design rules kept from the rest of TeamPlane:

* no rules pretending to be judgement — if there is no model, running a
  generative skill fails loudly instead of emitting a template;
* every output is recorded so a member can download it later and a leader can
  see what was produced for the project;
* a skill never edits project state. It only produces files and text.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.repository import Repository
from app.services import office
from app.utils import safe_filename

# ---------------------------------------------------------------- builtin specs
# Kept as plain data so the whole catalogue is auditable in one screen.
BUILTIN_SKILLS: list[dict[str, Any]] = [
    {
        "name": "weekly-report",
        "description": "把一组零散进展整理成可提交的中文周报（.docx）",
        "kind": "report",
        "system_prompt": (
            "你在帮一个学生小组写周报。根据给定事实写一份中文周报："
            "本周进展、量化结果、遇到的问题、下一步计划、需要谁配合。"
            "只写事实里出现的内容，不要编造数据。用二级标题分段，控制在 700 字以内。"
        ),
        "config": {"filename": "周报.docx", "title": "本周进展周报"},
    },
    {
        "name": "meeting-notes",
        "description": "把讨论记录整理成决议 / 待办 / 责任人 / 截止时间四要素的纪要（.docx）",
        "kind": "report",
        "system_prompt": (
            "你在整理一份会议纪要。输出四部分：决议、待办、责任人、截止时间。"
            "待办要能直接执行，写清做什么；责任人用原始记录里出现的名字。"
            "没有提到的信息就写「未确定」，不要补全。"
        ),
        "config": {"filename": "会议纪要.docx", "title": "会议纪要"},
    },
    {
        "name": "slide-deck",
        "description": "生成汇报用演示文稿（.pptx），按页给标题与要点",
        "kind": "slides",
        "system_prompt": (
            "你在做一份中文汇报幻灯片。用 JSON 返回这样一张表："
            "'{\"title\": 总标题, \"slides\": [{\"title\": 页标题, \"bullets\": [要点, ...]}]}'。"
            "每页 3-5 个要点，每个要点不超过 40 字，说人话。"
        ),
        "config": {"filename": "汇报.pptx", "title": "项目汇报"},
    },
    {
        "name": "data-table",
        "description": "把结构化内容整理成 Excel 表格（.xlsx），带表头",
        "kind": "spreadsheet",
        "system_prompt": (
            "你在整理一张中文数据表。用 JSON 返回这样一张表："
            "'{\"title\": 表名, \"sheets\": [{\"name\": 工作表名, \"header\": [列名...], \"rows\": [[值...], ...]}]}'。"
            "只使用给定事实里的数据，缺失的格子留空字符串。"
        ),
        "config": {"filename": "数据表.xlsx", "title": "数据表"},
    },
    {
        "name": "project-plan",
        "description": "把目标拆成带负责人与验收标准的计划（文本，可直接粘进任务系统）",
        "kind": "plan",
        "system_prompt": (
            "你在拆解一个学生项目。输出中文计划：每个阶段要做什么、产出物是什么、"
            "验收标准是什么、依赖哪个前置。按顺序编号。不要写激励话术。"
        ),
        "config": {"filename": "项目计划.md", "title": "项目计划"},
    },
    {
        "name": "code-review",
        "description": "审读一段代码，指出可复现的问题与最小修改建议（文本）",
        "kind": "text",
        "system_prompt": (
            "你在审读一段学生写的代码。只指出能复现的问题：报错、边界条件、"
            "明显的性能陷阱、与需求不一致之处。每条给出最小修改建议。"
            "不要评价作者水平，不要重写整份代码。"
        ),
        "config": {"filename": "代码审读.md", "title": "代码审读"},
    },
    {
        "name": "literature-brief",
        "description": "根据给定资料整理综述要点，标注每条结论出自哪份材料（文本）",
        "kind": "research",
        "system_prompt": (
            "你在整理资料综述。按主题分段，每条结论后面用括号标注来自哪份材料的哪一段。"
            "材料里没有的内容不要写。结尾列出「还没弄清楚的问题」。"
        ),
        "config": {"filename": "资料综述.md", "title": "资料综述"},
    },
    {
        "name": "image-brief",
        "description": "读一张图片（截图 / 照片 / 图表），用中文说明内容与可见数值（文本）",
        "kind": "vision",
        "system_prompt": (
            "你在读一张图片。先说画面是什么，再逐条列出能看清的文字与数值，"
            "最后说明哪些地方看不清。不要猜测看不清的内容。"
        ),
        "config": {},
    },
    {
        "name": "project-audit",
        "description": "按计划、证据与风险做一次项目体检，指出真正的卡点与下一步（docx）",
        "kind": "report",
        "system_prompt": (
            "你在给一个学生项目做体检。只依据提供的项目事实：先说当前完成到哪一步，"
            "再按任务逐条指出证据缺口、依赖卡点与风险，最后给三条按优先级排序的下一步。"
            "不要用在线时长、发言次数评价人，也不要编造不存在的证据。"
        ),
        "config": {"filename": "项目体检报告.docx", "title": "项目体检报告"},
    },
    {
        "name": "test-cases",
        "description": "把功能清单整理成可执行的测试用例表，含步骤、预期与结论（xlsx）",
        "kind": "spreadsheet",
        "system_prompt": (
            "你在写测试用例表。表头固定为：用例编号、功能、前置条件、操作步骤、预期结果、实际结果、结论。"
            "每条用例只验证一件事，步骤要能让另一个人照着做；没有实际执行过的行，实际结果与结论留空。"
            "用 JSON 返回：{title, sheets:[{name, headers:[...], rows:[[...]]}]}。"
        ),
        "config": {"filename": "测试用例表.xlsx", "title": "测试用例表"},
    },
    {
        "name": "risk-matrix",
        "description": "把项目风险整理成清单表，含影响、概率、应对与责任人（xlsx）",
        "kind": "spreadsheet",
        "system_prompt": (
            "你在整理风险清单。表头固定为：风险、类别、影响、概率、等级、触发信号、应对动作、责任人。"
            "只写项目事实里能看出来的风险；等级按影响×概率给高/中/低；应对动作要具体到谁在什么时候做什么。"
            "用 JSON 返回：{title, sheets:[{name, headers:[...], rows:[[...]]}]}。"
        ),
        "config": {"filename": "风险清单.xlsx", "title": "风险清单"},
    },
    {
        "name": "interview-outline",
        "description": "为需求调研写一份访谈或问卷提纲，问题按目标分组（docx）",
        "kind": "report",
        "system_prompt": (
            "你在写用户访谈提纲。先写这次想弄清楚的三个问题，再按受访者角色分组列问题："
            "每组 5-8 个开放问题，避免诱导和是非题；最后写追问句式与记录要点。"
            "问题要围绕真实使用场景，不要问「你觉得好不好」这类空泛问题。"
        ),
        "config": {"filename": "访谈提纲.docx", "title": "访谈提纲"},
    },
    {
        "name": "demo-script",
        "description": "把项目成果整理成答辩或演示脚本，按时间轴写清谁说什么（docx）",
        "kind": "report",
        "system_prompt": (
            "你在写演示脚本。按时间轴分段：开场、问题、方案、现场演示、证据、收尾。"
            "每段写清谁来说、说什么、展示哪个文件或页面、大约多少秒；总时长控制在 8 分钟以内。"
            "演示步骤要能照着走，不要写「展示系统」这种空话。"
        ),
        "config": {"filename": "演示脚本.docx", "title": "演示脚本"},
    },
    {
        "name": "handoff-note",
        "description": "为一个任务写交接说明，含现状、文件、未完成项与接手第一步（docx）",
        "kind": "report",
        "system_prompt": (
            "你在写任务交接说明。分四段：现在做到哪、关键文件与入口在哪、哪些还没做完或没验证、"
            "接手的人第一步做什么。只写事实和可执行的下一步，不要评价前一位负责人的能力。"
        ),
        "config": {"filename": "任务交接说明.docx", "title": "任务交接说明"},
    },
]

GENERATIVE_KINDS = ("report", "document", "slides", "presentation", "spreadsheet", "workbook", "plan", "research", "text")


class SkillService:
    """Catalogue + executor for skills."""

    def __init__(self, repository: Repository, llm, artifact_dir: Path, export_dir: Path):
        self.repo = repository
        self.llm = llm
        self.artifact_dir = Path(artifact_dir)
        self.export_dir = Path(export_dir)

    # ------------------------------------------------------------- catalogue
    def ensure_builtin(self) -> None:
        """Insert missing builtin skills once; never overwrite user edits."""
        for spec in BUILTIN_SKILLS:
            if self.repo.skill_by_name(spec["name"]) is not None:
                continue
            self.repo.add_skill(
                name=spec["name"],
                description=spec["description"],
                kind=spec["kind"],
                scope="global",
                system_prompt=spec["system_prompt"],
                tools=[],
                config=spec["config"],
                enabled=True,
                builtin=True,
            )

    def list(self, project_id: str | None = None) -> list[dict[str, Any]]:
        rows = self.repo.list_skills(project_id)
        return [self._view(item) for item in rows]

    def get(self, name: str, project_id: str | None = None) -> dict[str, Any]:
        item = self.repo.skill_by_name(name, project_id)
        if item is None:
            raise KeyError(f"skill not found: {name}")
        return item

    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValueError("技能需要一个名字")
        if self.repo.skill_by_name(name) is not None:
            raise ValueError(f"技能名已存在：{name}")
        item = self.repo.add_skill(
            name=name,
            description=str(payload.get("description") or ""),
            kind=str(payload.get("kind") or "text"),
            scope=str(payload.get("scope") or "global"),
            project_id=payload.get("project_id"),
            system_prompt=str(payload.get("system_prompt") or ""),
            tools=[str(t) for t in (payload.get("tools") or [])],
            config=payload.get("config") or {},
            enabled=bool(payload.get("enabled", True)),
            builtin=False,
        )
        return self._view(item)

    def update(self, skill_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        fields: dict[str, Any] = {}
        for key in ("name", "description", "kind", "system_prompt", "enabled"):
            if key in payload and payload[key] is not None:
                fields[key] = payload[key]
        if "tools" in payload and payload["tools"] is not None:
            fields["tools_json"] = [str(t) for t in payload["tools"]]
        if "config" in payload and payload["config"] is not None:
            fields["config_json"] = payload["config"]
        item = self.repo.update_skill(skill_id, **fields)
        return self._view(item)

    def delete(self, skill_id: str) -> None:
        item = self.repo.require_skill(skill_id)
        if item.get("builtin"):
            raise PermissionError("内置技能不能删除，可以停用")
        self.repo.delete_skill(skill_id)

    @staticmethod
    def _view(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": item["id"],
            "name": item["name"],
            "description": item.get("description", ""),
            "kind": item.get("kind", "text"),
            "scope": item.get("scope", "global"),
            "project_id": item.get("project_id"),
            "system_prompt": item.get("system_prompt", ""),
            "tools": item.get("tools") or [],
            "config": item.get("config") or {},
            "enabled": bool(item.get("enabled")),
            "builtin": bool(item.get("builtin")),
        }

    # -------------------------------------------------------------- executor
    def run(
        self,
        *,
        name: str,
        project_id: str | None = None,
        instruction: str = "",
        member_id: str | None = None,
        image_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        skill = self.get(name, project_id)
        if not skill.get("enabled"):
            raise ValueError(f"技能「{skill['name']}」已停用")
        kind = str(skill.get("kind") or "text")
        facts = self._facts(project_id) if project_id else {}
        question = (instruction or "").strip() or f"请用「{skill['name']}」产出内容。"
        payload = {"技能": skill["name"], "说明": skill.get("description", ""), "要求": question, "项目事实": facts}

        if kind == "vision":
            paths = [str(p) for p in (image_paths or []) if p]
            if not paths:
                raise ValueError("图像识别技能需要至少一张图片")
            outcome = self.llm.vision(
                system=skill.get("system_prompt") or "你在读一张图片。",
                prompt=question,
                image_paths=paths,
            )
            if not outcome.ok or not outcome.value:
                raise ValueError(
                    f"当前未配置可用模型，无法识别图片：{outcome.error_message or outcome.error_kind}"
                )
            text = str(outcome.value)
            written = self._write_text(self._filename(skill, "md"), text)
            return self._record(skill, project_id, written, text=text)

        if not self.llm.enabled:
            raise ValueError("当前未配置可用模型，生成类技能无法执行")

        if kind in ("slides", "presentation"):
            value = self.llm.json(
                system=skill.get("system_prompt") or "",
                user=json.dumps(payload, ensure_ascii=False),
                schema_hint={"title": "总标题", "slides": [{"title": "页标题", "bullets": ["要点"]}]},
            )
            if not isinstance(value, dict):
                raise ValueError("模型没有返回可用的幻灯片结构")
            slides = value.get("slides") or []
            if not slides:
                raise ValueError("模型没有返回任何幻灯片内容")
            written = office.write_slides(
                self.export_dir,
                filename=self._filename(skill, "pptx"),
                title=str(value.get("title") or skill["name"]),
                slides=slides,
            )
            return self._record(skill, project_id, written, text=json.dumps(value, ensure_ascii=False))

        if kind in ("spreadsheet", "workbook"):
            value = self.llm.json(
                system=skill.get("system_prompt") or "",
                user=json.dumps(payload, ensure_ascii=False),
                schema_hint={"title": "表名", "sheets": [{"name": "工作表", "header": ["列"], "rows": [["值"]]}]},
            )
            if not isinstance(value, dict):
                raise ValueError("模型没有返回可用的表格结构")
            sheets = value.get("sheets") or []
            if not sheets:
                raise ValueError("模型没有返回任何表格内容")
            written = office.write_workbook(
                self.export_dir,
                filename=self._filename(skill, "xlsx"),
                sheets=sheets,
            )
            return self._record(skill, project_id, written, text=json.dumps(value, ensure_ascii=False))

        text = self.llm.text(
            system=skill.get("system_prompt") or "",
            user=json.dumps(payload, ensure_ascii=False),
        )
        if not text:
            raise ValueError("模型没有返回内容")

        if kind in ("report", "document"):
            written = office.write_document(
                self.export_dir,
                filename=self._filename(skill, "docx"),
                title=str((skill.get("config") or {}).get("title") or skill["name"]),
                body=text,
            )
            return self._record(skill, project_id, written, text=text)

        written = self._write_text(self._filename(skill, "md"), text)
        return self._record(skill, project_id, written, text=text)

    # --------------------------------------------------------------- helpers
    def _filename(self, skill: dict[str, Any], suffix: str) -> str:
        configured = (skill.get("config") or {}).get("filename")
        base = configured or f"{skill['name']}.{suffix}"
        return safe_filename(base if base.lower().endswith(suffix) else f"{base}.{suffix}")

    def _write_text(self, filename: str, text: str) -> dict[str, Any]:
        self.export_dir.mkdir(parents=True, exist_ok=True)
        target = self.export_dir / safe_filename(filename)
        if target.exists():
            target = self.export_dir / f"{target.stem}-2{target.suffix}"
        target.write_text(text, encoding="utf-8")
        return {
            "path": str(target),
            "filename": target.name,
            "kind": "document",
            "bytes": target.stat().st_size,
        }

    def _save(self, *, skill, project_id, filename, title, body) -> dict[str, Any]:
        written = office.write_document(
            self.export_dir, filename=filename, title=title, body=body
        )
        return self._record(skill, project_id, written, text=body)

    def _record(self, skill, project_id, written, *, text: str) -> dict[str, Any]:
        output = self.repo.add_skill_output(
            project_id=project_id,
            skill_name=skill["name"],
            filename=written["filename"],
            kind=str(written.get("kind") or "document"),
            path=str(written["path"]),
            size=int(written.get("bytes") or 0),
        )
        if project_id:
            self.repo.add_event(
                project_id=project_id,
                event_type="skill.ran",
                actor=f"agent:skill/{skill['name']}",
                payload={
                    "skill": skill["name"],
                    "output_id": output["id"],
                    "filename": written["filename"],
                    "bytes": written.get("bytes") or 0,
                },
            )
        return {
            "skill": skill["name"],
            "kind": written.get("kind"),
            "filename": written["filename"],
            "bytes": written.get("bytes") or 0,
            "output_id": output["id"],
            "download_url": f"/api/skill-outputs/{output['id']}/download",
            "text": text,
        }

    def _facts(self, project_id: str) -> dict[str, Any]:
        project = self.repo.get_project(project_id)
        if project is None:
            return {}
        tasks = self.repo.list_tasks(project_id)
        members = self.repo.list_members(project_id)
        return {
            "项目": {
                "标题": project.get("title"),
                "课程": project.get("course"),
                "截止": project.get("deadline"),
                "状态": project.get("status"),
                "简介": (project.get("brief") or "")[:1200],
            },
            "成员": [{"名字": m.get("name"), "角色": m.get("role"), "技能": m.get("skills")} for m in members],
            "任务": [
                {
                    "标题": t.get("title"),
                    "状态": t.get("status"),
                    "负责人": t.get("owner_id"),
                    "截止": t.get("due_at"),
                    "说明": (t.get("description") or "")[:400],
                }
                for t in tasks
            ],
        }

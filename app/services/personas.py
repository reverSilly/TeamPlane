"""个人画像与 Agent 画像。

两件事放在一个模块，是因为它们服务同一个目的：让 agent 知道「我在跟谁说话」
以及「我应该怎么说话」。

* PersonService —— 每个真实用户一份画像（跨项目共享）。字段分三组：基本信息、
  工作习惯、工作方式。用户可以要求 AI 把画像概括成一段「怎么跟我配合」，
  并且逐字段决定哪些内容允许别人看到；没勾选的字段在别人眼里根本不存在，
  不是显示成星号。
* AgentPersonaService —— 用户给每个 agent 起称呼、定沟通风格和工作原则。
  这些文字会进入该 agent 的提示词，作为它自己承认的工作约束。

两条设计边界：
1) 画像只描述协作方式，不写「态度评价」；摘要提示词明确禁止评价个人表现。
2) 公开与否是逐字段的判断题，不给「全部公开」的批量开关，避免误触。
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.utils import iso

PERSON_FIELDS: tuple[str, ...] = (
    "call_name",
    "identity",
    "bio",
    "availability",
    "habits",
    "style",
    "boundaries",
    "goals",
)

FIELD_LABELS: dict[str, str] = {
    "call_name": "希望怎么称呼",
    "identity": "身份 / 专业",
    "bio": "一句话自我介绍",
    "availability": "作息与可用时间",
    "habits": "工作习惯",
    "style": "希望怎么被配合",
    "boundaries": "不喜欢 / 雷区",
    "goals": "眼下的目标",
}

# 只有称呼默认公开：别人总得知道怎么叫你，其余默认私密。
DEFAULT_VISIBILITY: dict[str, bool] = {"call_name": True}

PERSON_SYSTEM = (
    "你在帮一名学生整理他的协作画像，供团队里的 agent 和同学参考。"
    "只根据给到的字段写，不要编造经历、成绩或评价。"
    "输出中文，两段，每段不超过 80 字："
    "第一段写「这个人怎么工作」（作息、习惯、节奏），"
    "第二段写「怎么跟他配合最省事」（沟通方式、雷区、当前目标）。"
    "不要写性格评判词（如优秀、拖延、内向），只写可操作的事实与偏好。"
)

PLACEHOLDER = "（还没填）"


def person_key_for(name: str, fallback: str) -> str:
    key = re.sub(r"\s+", "", (name or "").strip()).lower()
    return key or fallback


class PersonService:
    """Per-person collaboration profile, shared across projects."""

    def __init__(self, repo, llm=None):
        self.repo = repo
        self.llm = llm

    # ------------------------------------------------------------------ lookup
    def member(self, project_id: str, member_id: str) -> dict[str, Any]:
        member = self.repo.require_member(member_id)
        if member.get("project_id") != project_id:
            raise PermissionError("这名成员不属于该项目")
        return member

    def key_of(self, project_id: str, member_id: str) -> str:
        member = self.member(project_id, member_id)
        return person_key_for(member.get("name") or "", member_id)

    def _row(self, person_key: str) -> dict[str, Any]:
        row = self.repo._one("SELECT * FROM person_profiles WHERE person_key = ?", (person_key,))
        if row is None:
            now = iso()
            self.repo._write(
                "INSERT INTO person_profiles (person_key, member_name, info_json, visibility_json,"
                " summary, summary_model, created_at, updated_at) VALUES (?, ?, ?, ?, '', '', ?, ?)",
                (person_key, "", "{}", json.dumps(DEFAULT_VISIBILITY, ensure_ascii=False), now, now),
            )
            row = self.repo._one("SELECT * FROM person_profiles WHERE person_key = ?", (person_key,))
        return row or {}

    # ------------------------------------------------------------------ public
    def profile(self, person_key: str) -> dict[str, Any]:
        row = self._row(person_key)
        info = row.get("info") if isinstance(row.get("info"), dict) else {}
        visibility = row.get("visibility") if isinstance(row.get("visibility"), dict) else {}
        # 每个字段都给一个明确的布尔值：前端要能画出全部开关，
        # 而「没写过」等于「不公开」，除了称呼。
        merged = {key: False for key in PERSON_FIELDS}
        merged.update(DEFAULT_VISIBILITY)
        merged.update({k: bool(v) for k, v in visibility.items() if k in PERSON_FIELDS})
        return {
            "person_key": person_key,
            "member_name": row.get("member_name") or "",
            "info": {key: str(info.get(key) or "") for key in PERSON_FIELDS},
            "visibility": merged,
            "summary": row.get("summary") or "",
            "summary_model": row.get("summary_model") or "",
            "fields": [{"key": key, "label": FIELD_LABELS[key]} for key in PERSON_FIELDS],
            "updated_at": row.get("updated_at") or "",
        }

    def ensure_member_profile(self, project_id: str, member_id: str) -> dict[str, Any]:
        member = self.member(project_id, member_id)
        key = person_key_for(member.get("name") or "", member_id)
        profile = self.profile(key)
        if member.get("name") and not profile["member_name"]:
            self.repo._write(
                "UPDATE person_profiles SET member_name = ?, updated_at = ? WHERE person_key = ?",
                (member["name"], iso(), key),
            )
            profile = self.profile(key)
        profile["member_id"] = member_id
        return profile

    def save(self, person_key: str, payload: dict[str, Any]) -> dict[str, Any]:
        row = self._row(person_key)
        info = row.get("info") if isinstance(row.get("info"), dict) else {}
        visibility = row.get("visibility") if isinstance(row.get("visibility"), dict) else {}
        incoming = payload.get("info")
        if isinstance(incoming, dict):
            for key, raw in incoming.items():
                if key not in PERSON_FIELDS:
                    continue
                text = str(raw or "").strip()
                if len(text) > 2000:
                    raise ValueError(f"{FIELD_LABELS[key]}最多 2000 字")
                info[key] = text
        flags = payload.get("visibility")
        if isinstance(flags, dict):
            for key, raw in flags.items():
                if key in PERSON_FIELDS:
                    visibility[key] = bool(raw)
        name = str(payload.get("member_name") or row.get("member_name") or "").strip()
        self.repo._write(
            "UPDATE person_profiles SET info_json = ?, visibility_json = ?, member_name = ?,"
            " updated_at = ? WHERE person_key = ?",
            (json.dumps(info, ensure_ascii=False), json.dumps(visibility, ensure_ascii=False),
             name, iso(), person_key),
        )
        return self.profile(person_key)

    # ----------------------------------------------------------------- summary
    def summarize(self, person_key: str) -> dict[str, Any]:
        profile = self.profile(person_key)
        text = self._summary_text(profile)
        summary, model = "", ""
        if self.llm is not None and getattr(self.llm, "enabled", False):
            result = self.llm.json(
                system=PERSON_SYSTEM,
                user=text,
                schema_hint={"summary": "两段中文，每段不超过 80 字"},
            )
            if isinstance(result, dict):
                candidate = str(result.get("summary") or "").strip()
                if candidate:
                    summary = candidate[:1200]
                    model = getattr(getattr(self.llm, "settings", None), "llm_model", "") or "model"
        if not summary:
            summary, model = self._fallback_summary(profile), "manual"
        self.repo._write(
            "UPDATE person_profiles SET summary = ?, summary_model = ?, updated_at = ?"
            " WHERE person_key = ?",
            (summary, model, iso(), person_key),
        )
        return self.profile(person_key)

    @staticmethod
    def _summary_text(profile: dict[str, Any]) -> str:
        lines = [f"{FIELD_LABELS[key]}：{profile['info'].get(key) or PLACEHOLDER}" for key in PERSON_FIELDS]
        return "\n".join(lines)

    @staticmethod
    def _fallback_summary(profile: dict[str, Any]) -> str:
        info = profile["info"]
        works = "、".join(
            part for part in (
                f"可用时间 {info['availability']}" if info.get("availability") else "",
                f"习惯 {info['habits']}" if info.get("habits") else "",
            ) if part
        )
        cooperate = "、".join(
            part for part in (
                f"配合方式 {info['style']}" if info.get("style") else "",
                f"避开 {info['boundaries']}" if info.get("boundaries") else "",
                f"当前目标 {info['goals']}" if info.get("goals") else "",
            ) if part
        )
        first = f"{info.get('call_name') or '这名成员'}：{works or '还没写工作习惯'}。"
        second = f"配合上：{cooperate or '还没写希望被怎么配合'}。"
        return f"{first}\n{second}\n（没有接模型，这是按字段拼出来的摘要。）"

    # --------------------------------------------------------------- visibility
    def public_view(self, person_key: str) -> dict[str, Any]:
        profile = self.profile(person_key)
        visible = {key: value for key, value in profile["info"].items()
                   if profile["visibility"].get(key) and value}
        public = {
            "person_key": person_key,
            "member_name": profile["member_name"],
            "fields": [{"key": key, "label": FIELD_LABELS[key], "value": value}
                       for key, value in visible.items()],
            "summary": profile["summary"] if profile["visibility"].get("summary") else "",
            "hidden": [FIELD_LABELS[key] for key in PERSON_FIELDS
                       if not profile["visibility"].get(key)],
        }
        return public

    def member_prompt_block(self, project_id: str, member_id: str) -> dict[str, Any]:
        """Prompt block for a project member; empty when nothing was filled in."""
        try:
            member = self.member(project_id, member_id)
        except (KeyError, PermissionError):
            return {}
        key = person_key_for(member.get("name") or "", member_id)
        return self.prompt_block(key)

    def member_prompt_block(self, project_id: str, member_id: str) -> dict[str, Any]:
        """Prompt block for a project member; empty when nothing was filled in."""
        try:
            member = self.member(project_id, member_id)
        except (KeyError, PermissionError):
            return {}
        key = person_key_for(member.get("name") or "", member_id)
        return self.prompt_block(key)

    # ------------------------------------------------------------------ prompt
    def prompt_block(self, person_key: str) -> dict[str, Any]:
        profile = self.profile(person_key)
        filled = {FIELD_LABELS[key]: value for key, value in profile["info"].items() if value}
        if not filled and not profile["summary"]:
            return {}
        block: dict[str, Any] = {"画像": filled}
        if profile["summary"]:
            block["AI 概括"] = profile["summary"]
        block["称呼原则"] = "用上面「希望怎么称呼」里的称呼跟他说话；没填就用「你」。"
        return block


class AgentPersonaService:
    """User-defined identity for each built-in agent."""

    def __init__(self, repo):
        self.repo = repo

    def _agents(self) -> list[dict[str, Any]]:
        from app.agents.registry import list_agents as registry_agents

        return registry_agents()

    def list(self) -> list[dict[str, Any]]:
        stored = {row["agent_key"]: row for row in
                  self.repo._all("SELECT * FROM agent_personas ORDER BY agent_key")}
        out: list[dict[str, Any]] = []
        for spec in self._agents():
            row = stored.get(spec["name"], {})
            out.append({
                "agent_key": spec["name"],
                "label": spec["label"],
                "wired": spec["wired"],
                "service": spec["service"],
                "call_name": row.get("call_name") or "",
                "tone": row.get("tone") or "",
                "principles": row.get("principles") or "",
                "updated_at": row.get("updated_at") or "",
            })
        return out

    def get(self, agent_key: str) -> dict[str, Any]:
        for item in self.list():
            if item["agent_key"] == agent_key:
                return item
        raise KeyError(f"未知 agent：{agent_key}")

    def save(self, agent_key: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.get(agent_key)  # 未知 agent 直接 KeyError → 404
        current = self.get(agent_key)
        call_name = str(payload.get("call_name", current["call_name"]) or "").strip()
        tone = str(payload.get("tone", current["tone"]) or "").strip()
        principles = str(payload.get("principles", current["principles"]) or "").strip()
        for label, text in (("称呼", call_name), ("沟通风格", tone), ("工作原则", principles)):
            if len(text) > 2000:
                raise ValueError(f"{label}最多 2000 字")
        self.repo._write(
            "INSERT INTO agent_personas (agent_key, call_name, tone, principles, updated_at)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT(agent_key) DO UPDATE SET"
            " call_name = excluded.call_name, tone = excluded.tone,"
            " principles = excluded.principles, updated_at = excluded.updated_at",
            (agent_key, call_name, tone, principles, iso()),
        )
        return self.get(agent_key)

    def prompt_block(self, agent_key: str) -> dict[str, Any]:
        try:
            item = self.get(agent_key)
        except KeyError:
            return {}
        block: dict[str, Any] = {}
        if item["call_name"]:
            block["用户对你的称呼"] = item["call_name"]
        if item["tone"]:
            block["沟通风格"] = item["tone"]
        if item["principles"]:
            block["工作原则"] = item["principles"]
        if block:
            block["说明"] = "以上是用户为你设定的工作约定，按它说话和做事。"
        return block

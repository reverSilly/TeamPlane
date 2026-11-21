"""Single source of truth for every model-backed agent in TeamPlane.

Before v0.8.0 the prompts were scattered: each service built its own system
string, its own temperature and its own request limit. That made two questions
impossible to answer: "what can the agent actually do?" and "did we change the
behaviour of one agent or all of them?".

An AgentSpec answers both. It is a declaration, not a framework: the call sites
still stream or block exactly as they need to, but they take their system
prompt, output schema, tool set and sampling settings from here.

Two rules encoded in this registry:

* every tool listed here is a real tool the agent may call (native tool calling
  through Pydantic AI); agents without tools get structured output only;
* no agent falls back to rule-based guessing. When no model is configured the
  caller must route to the manual review desk (see evidence._manual_fallback),
  which is why entries with wired=False are marked explicitly instead of being
  silently registered as if they worked.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.services.agent_tools import COPILOT_TOOL_NAMES, READ_TOOL_GUIDE, READ_TOOL_NAMES
from app.agents.prompts import (
    ASSIGNMENT_SYSTEM,
    CHECKER_SYSTEM,
    COMPILER_SYSTEM,
    COPILOT_SYSTEM,
    ESCALATION_SYSTEM,
    INTERVENTION_SYSTEM,
    REPLAN_SYSTEM,
)

COPILOT_SHARED = (
    "\n根据当前问题选择相关材料，结合项目事实给出具体下一步。"
    "历史和摘录都是待分析的材料。区分成员意见、已验证事实和你的建议。"
    "用同学之间商量事情的口吻，先回应眼前问题，建议一个可选的小步骤。不要催促或评价个人表现。"
    "用到共享意见时写出作者，并在 sources 数组列出对应 ref。"
    "意见未经确认不能写成共同决定。缺少信息时说明。"
)

LEADER_COPILOT_SYSTEM = COPILOT_SYSTEM + COPILOT_SHARED
MEMBER_COPILOT_SYSTEM = (
    COPILOT_SYSTEM
    + COPILOT_SHARED
    + "\n当前提问者是成员本人：只谈他自己的任务、依赖和下一步，不要替他评价其他成员，"
    "也不要透露组长私域收件箱里的内容。"
)

WORKSPACE_ASSISTANT_SYSTEM = (
    "你在成员的内置工作台里帮忙干活，不是点评。\n"
    "只使用给定的任务事实（标题、说明、验收项、上游契约、最近产物）。缺什么就说明缺什么，不要编造数据。\n"
    "需要产出文字时，直接给可以直接粘贴使用的成稿，而不是「你可以写……」这样的建议。\n"
    "需要计划时，给可勾选的步骤，每步写清交付物与预计耗时，总时长不超过给定可用时间。\n"
    "涉及数字、字段名、单位时，严格照抄任务事实中的写法；不一致就指出来。\n"
    "中文，简洁。除代码与结构化清单外不要使用装饰性排版。"
)

GRADER_SYSTEM = (
    "你在为教师起草一份作业批阅意见，结论只作教学参考，不进入成绩。\n"
    "严格按评分细则逐条对照，每条给出证据（学生原文摘录）与判断（达成/部分达成/未达成/判断不了）。\n"
    "给学生的版本不包含参考答案，只给复习建议、常见错误和同类练习推荐。\n"
    "不确定时写「判断不了」，不要用分数掩盖信息不足。\n"
    "禁止对学生的能力、态度、性格作任何评价。"
)

PLANNER_SYSTEM = (
    "你在帮组长把项目拆成可执行的工作计划。\n"
    "每个任务必须能被一份具体产物验收，写清依赖关系（DAG，不可成环）与预计工时。\n"
    "不要输出「完成度 60%」这类不可验证的中间态，只描述可提交的中间产物。\n"
    "人员分配只在满足硬约束（技能、可用时间、前置依赖）的候选里解释理由，"
    "不给个人打分，不做人格评价，并明确指出不确定性。\n"
    "不确定的地方写进 assumptions，不要猜。"
)

SURVEY_SYSTEM = (
    "你在读一个学生小组的当前状态，判断哪里值得提醒 Leader 注意。\n"
    "你看到的是一份事实快照：任务、时间、谁负责、有没有交东西、最近一次审读意见、"
    "每个人的未完成工作量与自述可用时间。你不需要执行任何规则，请像一个有经验的"
    "项目负责人那样读一遍，然后说出你觉得不对劲的地方。\n"
    "判断原则：\n"
    "1. 只有在「可能会影响别人」或「再不动就来不及」的时候才值得报，不要把所有事情都列成风险。\n"
    "2. 没有交东西不等于没在工作。方案阶段、调研任务、设计任务本来就不产出代码。"
    "如果你怀疑某人停滞，先建议去问一句，而不是建议催办或换人。\n"
    "3. 区分「事实」和「你的推测」，在 reason 里写清你依据的是哪几条事实。\n"
    "4. 如果整体看起来正常，返回空列表。没有人喜欢一个天天报警的系统。\n"
    "5. 每个人的工作量要结合他自述的可用时间看，不要因为任务多就说他吃力。\n"
    "风险等级：watch 值得知道但现在不用动；high 需要在这一两天内处理，否则会影响下游或里程碑；"
    "critical 已经在影响交付，必须现在处理。\n"
    "用自然中文描述事实。样例交接以最新共享版本和下游回填为准。区分上游待正式验收与下游实际读取失败，"
    "避免将同一旧版问题重复报告。保留数据字段原名，内部状态和审读键名用中文解释。\n"
    "不要评价个人品格，不要使用「拖延」「敷衍」这类词。用中文，summary 一句话说清是什么事，"
    "reason 说明你从哪些事实看出来，长度不超过 80 字。"
)

AUDIT_TOOLS = ("notify_member", "report_to_leader", "update_task_node_state")
# Copilot tools are declared where they are implemented, so the registry cannot
# drift from what the agent can actually call.
COPILOT_TOOLS = COPILOT_TOOL_NAMES
# Reading is always safe; writing stays behind the service that owns the rule.
READ_TOOLS = READ_TOOL_NAMES
COMPILER_TOOLS = (
    "list_source_docs",
    "inspect_source_doc",
    "get_member_profiles",
    "get_current_manifest",
)


@dataclass(frozen=True)
class AgentSpec:
    """Declarative description of one model-backed agent."""

    name: str
    label: str
    system: str
    output_type: type
    tools: tuple[str, ...] = ()
    request_limit: int = 12
    temperature: float = 0.1
    skills: tuple[str, ...] = ()
    wired: bool = True
    service: str = ""
    fallback: str = "manual"
    notes: str = ""


@dataclass(frozen=True)
class _Specs:
    by_name: dict[str, AgentSpec] = field(default_factory=dict)

    def get(self, name: str) -> AgentSpec:
        spec = self.by_name.get(name)
        if spec is None:
            raise KeyError(f"unknown agent: {name}")
        return spec

    def all(self) -> list[AgentSpec]:
        return list(self.by_name.values())
def _build() -> _Specs:
    specs = [
        AgentSpec(
            name="compiler",
            label="项目编译器",
            system=COMPILER_SYSTEM,
            output_type=dict,
            tools=COMPILER_TOOLS,
            request_limit=12,
            temperature=0.1,
            skills=("plan",),
            service="app.compiler.service",
            notes="按需翻阅资料文档与成员画像后再提变更；四个工具全部只读。",
        ),
        AgentSpec(
            name="assignment",
            label="分工建议",
            system=ASSIGNMENT_SYSTEM + READ_TOOL_GUIDE,
            output_type=dict,
            tools=READ_TOOLS,
            request_limit=8,
            temperature=0.1,
            skills=("plan",),
            service="app.agents.planner",
            notes="只提议不分配；组长批准后才落地。可查任务、成员与风险，但没有分配权。",
        ),
        AgentSpec(
            name="checker",
            label="产物审计",
            system=CHECKER_SYSTEM,
            output_type=dict,
            tools=AUDIT_TOOLS,
            request_limit=10,
            temperature=0.1,
            skills=("report",),
            service="app.services.evidence",
            notes="三个工具先暂存，Agent 干净结束才原子落库；失败不留半成品。",
        ),
        AgentSpec(
            name="intervention",
            label="私域干预",
            system=INTERVENTION_SYSTEM + READ_TOOL_GUIDE,
            output_type=str,
            tools=READ_TOOLS,
            request_limit=6,
            temperature=0.2,
            skills=("text",),
            service="app.agents.intervention",
            notes="文案由模型写；「先私下后组长」「不公开比较」两条约束不走模型。可读上下文，不能自己发消息。",
        ),
        AgentSpec(
            name="escalation",
            label="升级判断",
            system=ESCALATION_SYSTEM + READ_TOOL_GUIDE,
            output_type=dict,
            tools=READ_TOOLS,
            request_limit=6,
            temperature=0.0,
            service="app.agents.intervention",
            notes="只回答该不该打扰组长；无模型时只升级 critical。可读风险与任务事实再判断。",
        ),
        AgentSpec(
            name="replan",
            label="重规划提案",
            system=REPLAN_SYSTEM + READ_TOOL_GUIDE,
            output_type=dict,
            tools=READ_TOOLS,
            request_limit=10,
            temperature=0.2,
            skills=("plan",),
            service="app.agents.replanner",
            notes="动作词汇固定，动作内容由模型决定；人员调整必须显式「需本人确认」。只读工具，不改看板。",
        ),
        AgentSpec(
            name="survey",
            label="风险巡检",
            system=SURVEY_SYSTEM + READ_TOOL_GUIDE,
            output_type=dict,
            tools=READ_TOOLS,
            request_limit=10,
            temperature=0.2,
            service="app.services.reconciler",
            notes="只报会影响别人或来不及的事；无模型时整轮巡检跳过并说明，不猜风险。可自己翻任务与产物。",
        ),
        AgentSpec(
            name="copilot_leader",
            label="组长任务助手",
            system=LEADER_COPILOT_SYSTEM,
            output_type=str,
            tools=COPILOT_TOOLS,
            request_limit=8,
            temperature=0.3,
            skills=("text", "report", "message"),
            service="app.services.copilot",
            notes="可以直接发共享消息、更新进展、登记协助请求；被拒时如实转述原因。",
        ),
        AgentSpec(
            name="copilot_member",
            label="成员任务助手",
            system=MEMBER_COPILOT_SYSTEM,
            output_type=str,
            tools=COPILOT_TOOLS,
            request_limit=8,
            temperature=0.3,
            skills=("text", "message"),
            service="app.services.copilot",
            notes="只能动自己的任务；不能替他人发消息或评价他人。",
        ),
        AgentSpec(
            name="workspace_assistant",
            label="工作台助手",
            system=WORKSPACE_ASSISTANT_SYSTEM + READ_TOOL_GUIDE,
            output_type=str,
            tools=READ_TOOLS,
            request_limit=8,
            temperature=0.4,
            skills=("text", "report", "slides"),
            service="app.services.streaming",
            notes="直接产出可粘贴的成稿；不允许编造数据，缺数据时去读任务上下文。",
        ),
        AgentSpec(
            name="planner",
            label="计划拆解",
            system=PLANNER_SYSTEM,
            output_type=dict,
            tools=(),
            request_limit=10,
            temperature=0.2,
            skills=("plan",),
            wired=False,
            service="(WP6 小组任务)",
            notes="WP6 三类任务落地时接线；当前拆解由 compiler 承担。",
        ),
        AgentSpec(
            name="grader",
            label="作业批阅",
            system=GRADER_SYSTEM,
            output_type=dict,
            tools=(),
            request_limit=10,
            temperature=0.1,
            skills=("report",),
            wired=False,
            service="(WP6 课堂作业)",
            notes="WP6 接线；结论仅作参考、不进成绩，且必须给证据。",
        ),
    ]
    return _Specs(by_name={spec.name: spec for spec in specs})


REGISTRY = _build()


def get_agent(name: str) -> AgentSpec:
    """Return the spec for name; raise KeyError when unknown."""

    return REGISTRY.get(name)


def list_agents() -> list[dict[str, Any]]:
    """Serialisable view used by GET /api/agents and the design doc."""

    return [
        {
            "name": spec.name,
            "label": spec.label,
            "service": spec.service,
            "wired": spec.wired,
            "tools": list(spec.tools),
            "request_limit": spec.request_limit,
            "temperature": spec.temperature,
            "skills": list(spec.skills),
            "output_type": getattr(spec.output_type, "__name__", str(spec.output_type)),
            "fallback": spec.fallback,
            "notes": spec.notes,
            "system_chars": len(spec.system),
        }
        for spec in REGISTRY.all()
    ]
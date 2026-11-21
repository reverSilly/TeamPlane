"""Structured outputs for the agents that reason with tools.

Why these exist: pydantic-ai can only combine native tool calling with a
validated output when the output type is a real model. A bare `dict` works for
the prompted-JSON path (where the model just prints JSON) but fails output
validation once tools are in play, because the model ends the run through the
output tool rather than by emitting text.

So each agent that calls tools declares its answer here, and the prompted path
keeps using the same field names inside `schema_hint`, which means one
normalisation block serves both routes.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class AssignmentItem(BaseModel):
    task_key: str = Field(description="照抄任务编号，例如 T2")
    member_name: str = Field(description="照抄成员姓名")
    reason: str = Field(default="", description="为什么是他，引用上文事实")
    uncertainty: str = Field(default="", description="这个安排哪里可能不准")
    alternative: str = Field(default="", description="备选成员姓名，没有就留空")


class AssignmentProposal(BaseModel):
    assignments: list[AssignmentItem] = Field(default_factory=list)


class ReplanItem(BaseModel):
    action: str = Field(description="reduce_scope | split_task | offer_reassignment | add_support | renegotiate_checkpoint | do_nothing_yet")
    detail: str = Field(default="", description="具体做什么，一句话")
    target_member_name: str = Field(default="", description="涉及哪位成员，不涉及就留空")


class ReplanProposal(BaseModel):
    changes: list[ReplanItem] = Field(default_factory=list)
    summary: str = Field(default="", description="一句话说明这个提议的取舍")


class SurveyRisk(BaseModel):
    task_key: str | None = Field(default=None, description="任务编号；项目级问题留空")
    kind: str = Field(default="other", description="blocked | overdue | no_evidence | evidence_unclear | contract_mismatch | upstream_block | workload | scope_drift | other")
    level: str = Field(default="watch", description="watch | high | critical")
    summary: str = Field(default="", description="一句话说清是什么事")
    reason: str = Field(default="", description="依据了哪几条事实")
    options: list[str] = Field(default_factory=list)


class SurveyReport(BaseModel):
    risks: list[SurveyRisk] = Field(default_factory=list)


class EscalationDecision(BaseModel):
    escalate: bool = Field(description="要不要打扰组长")
    reason: str = Field(default="", description="一句话理由，60 字以内")

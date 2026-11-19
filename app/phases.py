from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.config import Settings


@dataclass(frozen=True)
class Phase:
    """A delivery milestone that changes how strictly work should be read."""

    key: str
    label: str
    milestone: str
    days_left: int
    stance: str

    def briefing(self) -> str:
        return (
            f"## 当前项目阶段\n"
            f"- 阶段：{self.label}\n"
            f"- 下一个里程碑：{self.milestone}（剩余 {self.days_left} 天）\n"
            f"- 本阶段的判断立场：{self.stance}\n"
            f"阶段立场只调整你对“充分性”的尺度，不改变事实。"
            f"任何阶段都不得把“没看到证据”说成“没有工作”。"
        )


def current_phase(
    settings: Settings,
    project: dict[str, Any] | None = None,
    today: date | None = None,
) -> Phase:
    zone = ZoneInfo(settings.display_timezone)
    if project and project.get("deadline"):
        due = datetime.fromisoformat(project["deadline"]).astimezone(zone)
        now = datetime.now(zone)
        days = (due.date() - now.date()).days
        milestone = due.strftime("%Y-%m-%d %H:%M")
        if due < now:
            return Phase(
                key="delivered",
                label="已截止（归档与复盘）",
                milestone=milestone,
                days_left=0,
                stance="项目已过截止时间，不再提出新的返工要求，只做归档与复盘。",
            )
        if days > 14:
            return Phase(
                key="proposal",
                label="方案阶段（只交方案，不交成品）",
                milestone=milestone,
                days_left=days,
                stance="这一阶段重点看问题定义、任务拆分、验收判据与接口约定，缺最终代码属于正常。",
            )
        if days > 3:
            return Phase(
                key="build",
                label="实现阶段（允许半成品，但要说清完成到哪）",
                milestone=milestone,
                days_left=days,
                stance="半成品可以接受，重点看主要路径是否可运行、上下游契约字段是否对得上。",
            )
        return Phase(
            key="demo_prep",
            label="冲刺交付阶段（以如期跑通与交付为准）",
            milestone=milestone,
            days_left=max(days, 0),
            stance="临近交付，重点看端到端路径是否顺畅、材料和口径是否一致，缺失交付物要直接点名。",
        )

    today = today or date.today()
    demo = settings.demo_due
    if today <= settings.proposal_due:
        return Phase(
            key="proposal",
            label="方案阶段（只交方案，不交成品）",
            milestone=f"{settings.proposal_due:%Y-%m-%d} 方案提交",
            days_left=max((settings.proposal_due - today).days, 0),
            stance="这一阶段的成果是“说服人的方案”，不是能运行的成品。",
        )
    if today <= settings.build_due:
        return Phase(
            key="build",
            label="实现阶段（允许半成品，但要说清完成到哪）",
            milestone=f"{settings.build_due:%Y-%m-%d} 功能收敛",
            days_left=max((settings.build_due - today).days, 0),
            stance="重点看主要路径是否可运行、上下游字段和接口是否对得上。",
        )
    if today <= demo:
        return Phase(
            key="demo_prep",
            label="演示准备阶段",
            milestone=f"{demo:%Y-%m-%d} 演示",
            days_left=max((demo - today).days, 0),
            stance="重点看演示路径是否顺畅、数据是否就绪、材料和口径是否一致。",
        )
    return Phase(
        key="delivered",
        label="已过演示日期（归档与复盘）",
        milestone=f"{demo:%Y-%m-%d} 演示已结束",
        days_left=0,
        stance="演示已经结束，只做归档、复盘和经验沉淀。",
    )

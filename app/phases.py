from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.config import Settings


@dataclass(frozen=True)
class Phase:
    """A delivery milestone that changes how strictly work should be read.

    Phases are not thresholds for rules. They are context handed to the model so
    that the same artifact can be judged differently in September and in December.
    A plan document in the proposal phase is finished work; the same document in
    the demo phase is a missing deliverable.
    """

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


def current_phase(settings: Settings, today: date | None = None) -> Phase:
    today = today or date.today()
    proposal = settings.proposal_due
    demo = settings.demo_due

    if today <= proposal:
        return Phase(
            key="proposal",
            label="方案阶段（只交方案，不交成品）",
            milestone=f"{proposal:%Y-%m-%d} 方案提交",
            days_left=max((proposal - today).days, 0),
            stance=(
                "这一阶段的成果是“说服人的方案”，不是能运行的成品。"
                "缺少可执行代码、完整数据或最终排版都属于正常，不要因此建议返工。"
                "重点看：问题定义是否清楚、任务拆分是否覆盖了要求、"
                "验收判据是否真的可验证、时间与人力安排是否现实、"
                "有没有把风险提前说出来。"
            ),
        )
    if today <= settings.build_due:
        return Phase(
            key="build",
            label="实现阶段（允许半成品，但要说清完成到哪）",
            milestone=f"{settings.build_due:%Y-%m-%d} 功能收敛",
            days_left=max((settings.build_due - today).days, 0),
            stance=(
                "这一阶段的目标是东西真的能跑起来。"
                "半成品可以接受，前提是作者明确说了哪部分完成、哪部分没做。"
                "重点看：主要路径是否可运行、上下游字段和接口是否对得上、"
                "有没有把未完成的部分藏起来。"
                "对“看起来完成了但其实没接上”的情况要明确指出。"
            ),
        )
    if today <= demo:
        return Phase(
            key="demo_prep",
            label="演示准备阶段（以 12 月 23 日现场演示为准）",
            milestone=f"{demo:%Y-%m-%d} 演示",
            days_left=max((demo - today).days, 0),
            stance=(
                "这一阶段唯一的标准是：12 月 23 日能不能当场跑通并讲清楚。"
                "此时对完整性要求最高，缺失的交付物要直接点名。"
                "重点看：演示路径是否顺畅、数据是否就绪、"
                "失败或异常情况有没有预案、材料和口径是否一致。"
            ),
        )
    return Phase(
        key="delivered",
        label="已过演示日期（归档与复盘）",
        milestone=f"{demo:%Y-%m-%d} 演示已结束",
        days_left=0,
        stance=(
            "演示已经结束，不再提出新的返工要求。"
            "只做归档、复盘和可复用经验的沉淀。"
        ),
    )


def phase_briefing(settings: Settings, today: date | None = None) -> str:
    return current_phase(settings, today).briefing()

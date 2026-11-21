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


def current_phase(settings: Settings, project: dict) -> Phase:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    zone = ZoneInfo(settings.display_timezone)
    due = datetime.fromisoformat(project["deadline"]).astimezone(zone)
    now = datetime.now(zone)
    days = (due.date() - now.date()).days
    label = "已截止" if due < now else "项目交付"
    return Phase("delivery", label, due.strftime("%Y-%m-%d %H:%M"), max(0, days),
                 "结合本项目截止时间、任务依赖和验收要求判断进度。")

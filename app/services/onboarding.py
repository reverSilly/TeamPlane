"""项目入驻自检。

一个项目必须自带组长身份——组长对话的线程归属就是这个成员的 id，
没有它，组长每问一句都无处落库，用户看到的就是「对话被清空」。
新建项目已经会自动建组长；这里负责把历史遗留的空项目补齐，并在启动时跑一次。
"""

from __future__ import annotations

from typing import Any

DEFAULT_LEADER_NAME = "组长"
LEADER_AVAILABLE_HOURS = 6.0


def ensure_project_leaders(repo: Any, name: str = DEFAULT_LEADER_NAME) -> list[str]:
    """给还没有组长成员的项目补一个，返回被补上的项目 id。幂等。"""
    created: list[str] = []
    for project in repo.list_projects():
        members = repo.list_members(project["id"])
        if any(member["role"] == "leader" for member in members):
            continue
        leader = repo.add_member(
            project_id=project["id"],
            name=name,
            role="leader",
            available_hours=LEADER_AVAILABLE_HOURS,
        )
        repo.add_event(
            project_id=project["id"],
            event_type="member.joined",
            actor="system:onboarding",
            payload={
                "member_id": leader["id"],
                "name": leader["name"],
                "role": "leader",
                "reason": "项目缺少组长身份，启动时自动补齐",
            },
        )
        created.append(project["id"])
    return created

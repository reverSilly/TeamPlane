"""组长身份变更。

项目创建者自动就是组长（POST /api/projects 建的第一个成员），但小组的组长会换人：
组长休学、换分工、或者一开始建错了人。这里负责唯一的一条规则——
一个项目里最多一个 leader，换人时旧组长降级为成员，全程留事件。
"""

from __future__ import annotations

from typing import Any

LEADER_ROLE = "leader"
MEMBER_ROLE = "member"


def transfer_leader(repo: Any, project_id: str, member_id: str) -> dict[str, Any]:
    """把 member_id 立为组长，原组长降为成员。返回新的成员列表。"""
    repo.require_project(project_id)
    members = repo.list_members(project_id)
    target = next((m for m in members if m["id"] == member_id), None)
    if target is None:
        raise KeyError(f"member not found in project: {member_id}")
    if target["role"] == LEADER_ROLE:
        return members

    previous = [m for m in members if m["role"] == LEADER_ROLE]
    for member in previous:
        repo.set_member_role(member["id"], MEMBER_ROLE)
        repo.add_event(
            project_id=project_id,
            event_type="member.role_changed",
            actor=f"human:{target['name']}",
            payload={
                "member_id": member["id"],
                "name": member["name"],
                "from": LEADER_ROLE,
                "to": MEMBER_ROLE,
                "reason": f"组长移交给 {target['name']}",
            },
        )
    repo.set_member_role(member_id, LEADER_ROLE)
    repo.add_event(
        project_id=project_id,
        event_type="member.role_changed",
        actor=f"human:{target['name']}",
        payload={"member_id": member_id, "name": target["name"], "from": target["role"], "to": LEADER_ROLE},
    )
    return repo.list_members(project_id)

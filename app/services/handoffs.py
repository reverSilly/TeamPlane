"""Version-specific delivery of a producer's sample to named consumer tasks."""
import json
from pathlib import Path

from app.services import assistance
from app.utils import dumps, iso, new_id


def targets(project, task):
    contracts = (project.get("manifest") or {}).get("contracts", [])
    return {
        key
        for contract in contracts
        if contract["producer_task"] == task["manifest_key"]
        for key in contract.get("consumer_tasks", [])
    }


def sample_text(artifact):
    path = artifact.get("content_path")
    if not path or not Path(path).is_file():
        return None
    with Path(path).open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        return None
    return raw.decode("utf-8-sig", errors="replace")


def check_fields(project, task, artifact):
    contract = next((c for c in (project.get("manifest") or {}).get("contracts", [])
                     if c["id"] == task.get("output_contract_id")), None)
    if not contract or contract.get("format", "").lower() != "json":
        return ""
    try:
        data = json.loads(sample_text(artifact) or "")
    except (ValueError, RecursionError):
        return "请检查 JSON 格式或提交 64 KiB 以内的样例。"
    rows = data if isinstance(data, list) else [data]
    if not rows or not all(isinstance(row, dict) for row in rows):
        return "请提供一条 JSON 对象记录或非空记录数组。"
    missing = [key for key in contract["required_fields"] if any(key not in row for row in rows)]
    if missing:
        return "缺少约定字段：" + "、".join(missing) + "。请核实原字段的含义和单位后再映射。"
    return "样例记录包含全部约定字段。仍需下游验证取值、单位和实际读取结果。"


class Handoffs:
    def __init__(self, repo):
        self.repo = repo

    def entries(self, project, tasks):
        result = []
        by_key = {t["manifest_key"]: t for t in tasks}
        names = {m["id"]: m["name"] for m in self.repo.list_members(project["id"])}
        for task in tasks:
            receivers = targets(project, task)
            if not receivers:
                continue
            artifact = self.repo.latest_shared_sample(task["id"])
            if not artifact:
                continue
            for key in sorted(receivers):
                receiver = by_key.get(key)
                if not receiver:
                    continue
                check = self.repo.handoff_check(artifact["id"], receiver["id"])
                result.append({
                    "source_id": task["id"], "target_id": receiver["id"],
                    "source": task["title"], "target": receiver["title"],
                    "sender": names.get(artifact["member_id"], "提交人"),
                    "recipient": names.get(receiver.get("owner_id"), "未分配"),
                    "artifact_id": artifact["id"], "filename": artifact["filename"],
                    "version": artifact["version"], "fields": check_fields(project, task, artifact),
                    "sample": sample_text(artifact), "check": check,
                })
        return result

    def confirm(self, task_id, artifact_id, member_id, outcome, note, unblock, request_id=None):
        repo = self.repo
        task = repo.require_task(task_id)
        artifact = repo.require_artifact(artifact_id)
        source = repo.require_task(artifact["task_id"])
        project = repo.require_project(task["project_id"])
        if source["project_id"] != project["id"] or task["manifest_key"] not in targets(project, source):
            raise PermissionError("该样例未交给此任务")
        if outcome == "passed" and sample_text(artifact) is None:
            raise ValueError("样例正文不可用，请先让提交人重新共享文件")
        if unblock and outcome != "passed":
            raise ValueError("只有读取通过时才能确认解除阻塞")
        if not note.strip():
            raise ValueError("请填写读取结果")
        with repo.database.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            owner, status = conn.execute("SELECT owner_id,status FROM tasks WHERE id=?", (task_id,)).fetchone()
            if owner != member_id:
                raise PermissionError("请由接收任务负责人验证")
            latest = conn.execute(repo.shared_sample_sql, (source["id"],)).fetchone()
            if not latest or latest["id"] != artifact_id:
                raise ValueError("共享样例版本已更新，请刷新后重新验证")
            now = iso()
            old = conn.execute("SELECT outcome,note FROM handoff_checks WHERE artifact_id=? AND target_id=?",
                               (artifact_id, task_id)).fetchone()
            clear = outcome == "passed" and unblock and status == "blocked"
            if old and tuple(old) == (outcome, note.strip()) and not clear:
                return {"status": outcome}
            conn.execute("""INSERT INTO handoff_checks VALUES (?,?,?,?,?,?)
                ON CONFLICT(artifact_id,target_id) DO UPDATE SET member_id=excluded.member_id,
                outcome=excluded.outcome,note=excluded.note,updated_at=excluded.updated_at""",
                (artifact_id, task_id, member_id, outcome, note.strip(), now))
            if clear:
                current = assistance.active(assistance.cases(conn, project["id"], task_id).get(task_id, []))
                expected = current["id"] if current else ""
                if request_id != expected and (request_id is not None or (current and current["prior_status"])):
                    raise ValueError("协助请求已变化，请刷新并确认当前卡点")
                assistance.restore_task(conn, task_id, current["prior_status"] if current else None)
                if current:
                    assistance.event(conn, project["id"], "blocker.resolved", member_id,
                                     {"task_id": task_id, "request_id": current["id"],
                                      "note": f"验证 {artifact['filename']} v{artifact['version']} 后确认解决：{note.strip()}"})
            payload = {"task_id": task_id, "artifact_id": artifact_id, "version": artifact["version"],
                       "outcome": outcome, "note": note.strip(), "unblocked": clear}
            conn.execute("INSERT INTO events (id,project_id,seq,type,actor,payload_json,created_at) "
                         "VALUES (?,?,(SELECT COALESCE(MAX(seq),0)+1 FROM events WHERE project_id=?),?,?,?,?)",
                         (new_id("evt"), project["id"], project["id"], "handoff.checked",
                          "human:" + member_id, dumps(payload), now))
        return {"status": outcome}

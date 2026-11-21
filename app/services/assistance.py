"""Task assistance and its progress, persisted in the project event history."""
from app.utils import dumps, iso, loads, new_id


def cases(conn, project_id, task_id=None):
    query = """SELECT e.*, t.status AS task_status FROM events e
        JOIN tasks t ON t.id=json_extract(e.payload_json,'$.task_id') AND t.project_id=e.project_id
        WHERE e.project_id=? AND e.type IN
        ('blocker.reported','blocker.progress','blocker.resolved','handoff.checked')"""
    params = [project_id]
    if task_id:
        query += " AND t.id=?"
        params.append(task_id)
    by_task = {}
    for row in conn.execute(query + " ORDER BY e.rowid", params):
        body = loads(row["payload_json"])
        history = by_task.setdefault(body["task_id"], [])
        last = history[-1] if history else None
        kind = row["type"]
        if kind == "blocker.reported":
            if last and last["status"] != "resolved":
                last["status"] = "archived"
            history.append({"id": row["id"], "status": "open", "summary": body["summary"],
                            "needs_help_with": body.get("needs_help_with", ""), "updates": [],
                            "created_at": row["created_at"], "prior_status": body.get("prior_status"),
                            "task_status": row["task_status"]})
        elif last:
            linked = body.get("request_id") == last["id"]
            old_check = kind == "handoff.checked" and body.get("unblocked") and not last["prior_status"]
            if last["status"] == "resolved" or not (linked or old_check):
                continue
            last["updates"].append({"author": body.get("author", "任务负责人"),
                                    "note": body["note"], "created_at": row["created_at"]})
            last["status"] = "in_progress" if kind == "blocker.progress" else "resolved"
    for history in by_task.values():
        if history:
            last = history[-1]
            if not last["prior_status"] and last["task_status"] != "blocked" and last["status"] == "open":
                last["status"] = "archived"
        history.reverse()
    return by_task


def active(history):
    return next((c for c in history if c["status"] in ("open", "in_progress")), None)


def event(conn, project_id, kind, member_id, body):
    entry = {"id": new_id("evt"), "project_id": project_id, "type": kind,
             "actor": "human:" + member_id, "payload": body, "created_at": iso()}
    conn.execute("INSERT INTO events(id,project_id,seq,type,actor,payload_json,created_at) "
                 "VALUES(?,?,(SELECT COALESCE(MAX(seq),0)+1 FROM events WHERE project_id=?),?,?,?,?)",
                 (entry["id"], project_id, project_id, kind, entry["actor"], dumps(body), entry["created_at"]))
    return entry


def restore_task(conn, task_id, prior_status):
    status = prior_status if prior_status in {"needs_revision", "in_progress"} else "assigned"
    if status == "assigned" and conn.execute("SELECT 1 FROM artifacts WHERE task_id=?", (task_id,)).fetchone():
        status = "evidence_received"
    conn.execute("UPDATE tasks SET status=?,updated_at=? WHERE id=? AND status='blocked'", (status, iso(), task_id))
    conn.execute("UPDATE risks SET status='resolved', updated_at=? WHERE task_id=? AND kind='blocked' AND status='open'",
                 (iso(), task_id))


def create(repo, task_id, member_id, summary, needs_help_with):
    if not summary.strip():
        raise ValueError("请填写卡点说明")
    with repo.database.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not task:
            raise KeyError(task_id)
        if task["owner_id"] != member_id:
            raise PermissionError("请由该任务负责人提出协助请求")
        if active(cases(conn, task["project_id"], task_id).get(task_id, [])):
            raise ValueError("此任务已有协助请求，请在请求中补充进展")
        if task["status"] == "accepted":
            raise ValueError("此任务已经验收")
        conn.execute("UPDATE tasks SET status='blocked',updated_at=? WHERE id=?", (iso(), task_id))
        return event(conn, task["project_id"], "blocker.reported", member_id, {
            "task_id": task_id, "summary": summary.strip(), "needs_help_with": needs_help_with.strip(),
            "prior_status": task["status"]})


def update(repo, task_id, request_id, member_id, action, note):
    if not note.strip():
        raise ValueError("请填写进展或解决说明")
    with repo.database.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not task:
            raise KeyError(task_id)
        member = conn.execute("SELECT * FROM members WHERE id=? AND project_id=?",
                              (member_id, task["project_id"])).fetchone()
        owner = task["owner_id"] == member_id
        if not member or (not owner and (member["role"] != "leader" or action == "resolve")):
            raise PermissionError("组长可以跟进，任务负责人可以跟进或确认解决")
        current = active(cases(conn, task["project_id"], task_id).get(task_id, []))
        if not current or current["id"] != request_id:
            raise ValueError("请求状态已变化，请刷新后查看")
        if action == "resolve":
            restore_task(conn, task_id, current["prior_status"])
        return event(conn, task["project_id"], "blocker.resolved" if action == "resolve" else "blocker.progress",
                     member_id, {"task_id": task_id, "request_id": request_id,
                                 "author": member["name"], "note": note.strip()})

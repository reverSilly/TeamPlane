"""Version-aware review decisions and deliveries within one SQLite transaction."""
from app.repository import Repository
from app.services.assistance import active, cases
from app.utils import dumps, iso, new_id

LABELS = {"accepted": "已验收", "needs_revision": "需修订", "in_progress": "进行中",
          "blocked": "受阻", "evidence_received": "待验收"}


def log(conn, project, actor, kind, payload):
    conn.execute("""INSERT INTO events(id,project_id,seq,type,actor,payload_json,created_at)
                    VALUES(?,?,(SELECT COALESCE(MAX(seq),0)+1 FROM events WHERE project_id=?),
                           ?,?,?,?)""",
                 (new_id("evt"), project, project, kind, actor, dumps(payload), iso()))


def task_row(conn, task_id):
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        raise KeyError("找不到任务")
    return Repository._decode(row)


def latest_file(conn, task_id):
    return conn.execute("SELECT * FROM artifacts WHERE task_id=? ORDER BY version DESC LIMIT 1",
                        (task_id,)).fetchone()


def notice(conn, task, member, text):
    if member and text:
        conn.execute("""INSERT INTO review_notices(id,project_id,task_id,member_id,message,created_at)
                        VALUES(?,?,?,?,?,?)""",
                     (new_id("ntc"), task["project_id"], task["id"], member, text, iso()))


def inform_downstream(conn, task, text):
    recipients = conn.execute("""SELECT DISTINCT owner_id FROM tasks t
        WHERE project_id=? AND owner_id IS NOT NULL AND EXISTS
        (SELECT 1 FROM json_each(t.dependencies_json) WHERE value=?)""",
        (task["project_id"], task["manifest_key"]))
    for (member,) in recipients:
        if member != task["owner_id"]:
            notice(conn, task, member, text)


def set_status(conn, task, status, actor, note, *, waiver=False):
    if status == task["status"]:
        return
    if task["status"] == "blocked" and active(cases(conn, task["project_id"], task["id"]).get(task["id"], [])):
        raise ValueError("任务仍有协助请求，请由负责人确认卡点已解决后再更改状态")
    artifact = latest_file(conn, task["id"])
    if status in {"accepted", "evidence_received"} and not artifact and not waiver:
        raise ValueError("此任务尚无作品。特殊情况可通过变更预览申请豁免放行")
    if status == "blocked":
        if not note.strip():
            raise ValueError("请填写卡点说明")
        log(conn, task["project_id"], actor, "blocker.reported",
            {"task_id": task["id"], "summary": note, "prior_status": task["status"]})
    now = iso()
    conn.execute("UPDATE tasks SET status=?,updated_at=? WHERE id=?", (status, now, task["id"]))
    kind = {"accepted": "task.accepted", "needs_revision": "task.revision_requested"}.get(status, "task.status_changed")
    if status == "accepted":
        conn.execute("UPDATE risks SET status='resolved',updated_at=? WHERE task_id=? AND status='open'", (now, task["id"]))
    if artifact and status in {"accepted", "needs_revision"}:
        evidence_state = "accepted" if status == "accepted" else "revise_requested"
        record = conn.execute("""SELECT id FROM evidence_records WHERE artifact_id=? AND spec_revision=?
            ORDER BY created_at DESC,rowid DESC LIMIT 1""", (artifact["id"], task["spec_revision"])).fetchone()
        if record:
            conn.execute("UPDATE evidence_records SET state=? WHERE id=?", (evidence_state, record["id"]))
        else:
            conn.execute("""INSERT INTO evidence_records(id,project_id,task_id,artifact_id,
                state,summary,report,spec_revision,created_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                (new_id("evd"), task["project_id"], task["id"], artifact["id"], evidence_state,
                 note or LABELS[status], note, task["spec_revision"], now))
    if artifact and status in {"in_progress", "evidence_received", "blocked"}:
        conn.execute("""UPDATE evidence_records SET state=CASE WHEN recommendation='' THEN 'received' ELSE 'reviewed' END
                        WHERE artifact_id=? AND state IN ('accepted','revise_requested')""", (artifact["id"],))
    version = f" · {artifact['filename']} v{artifact['version']}" if artifact else ""
    summary = f"{task['manifest_key']} {task['title']}{version} · {LABELS[status]}"
    notice(conn, task, task["owner_id"], summary + (f"。{note}" if note else ""))
    inform_downstream(conn, task, "上游任务更新：" + summary + (f"。豁免原因：{note}" if waiver else ""))
    log(conn, task["project_id"], actor, kind, {"task_id": task["id"], "status": status, "note": note,
        "artifact_id": artifact["id"] if artifact else None, "waiver": waiver})


def manual(repo, task_id, action):
    with repo.database.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        task = task_row(conn, task_id)
        leaders = [r[0] for r in conn.execute("SELECT id FROM members WHERE project_id=? AND role='leader'",
                                             (task["project_id"],))]
        if action.reviewer_id and action.reviewer_id not in leaders:
            raise PermissionError("请使用本项目组长身份")
        artifact = latest_file(conn, task_id)
        artifact_id = artifact["id"] if artifact else None
        if action.expected_artifact_id and action.expected_artifact_id != artifact_id:
            raise ValueError("作品已有新版本，请刷新后重新审读")
        if action.expected_updated_at and action.expected_updated_at != task["updated_at"]:
            raise ValueError("任务或作品版本已更新，请刷新后重新审读")
        actor = "human:" + (action.reviewer_id or "leader")
        actions = []
        if action.new_status:
            set_status(conn, task, action.new_status, actor, action.progress_summary.strip())
            actions.append("update_task_node_state")
        if action.notify_member_message.strip():
            if not task["owner_id"]:
                raise ValueError("任务尚未分配负责人")
            notice(conn, task, task["owner_id"], f"{task['manifest_key']} 组长反馈 · " + action.notify_member_message.strip())
            actions.append("notify_member")
        if action.report_to_leader_message.strip():
            if not leaders:
                raise ValueError("项目尚未设置组长")
            for leader in leaders:
                notice(conn, task, leader, f"{task['manifest_key']} 审读备忘 · " + action.report_to_leader_message.strip())
            actions.append("report_to_leader")
        if not actions and not action.progress_summary.strip():
            raise ValueError("请填写审读意见或选择操作")
        # The human review desk has the same effect as the agent: the projection is
        # recomputed against the event seq this decision was based on.
        conn.execute(
            "UPDATE tasks SET projection_stale=0, projected_seq=? WHERE id=?",
            (conn.execute(
                "SELECT COALESCE(MAX(seq),0) FROM events WHERE project_id=?", (task["project_id"],)
            ).fetchone()[0], task_id),
        )
        log(conn, task["project_id"], actor, "audit.manual",
            {"task_id": task_id, "actions": actions, "note": action.progress_summary.strip()})
        return {"task": task_row(conn, task_id), "actions_taken": actions, "artifact_id": artifact_id}

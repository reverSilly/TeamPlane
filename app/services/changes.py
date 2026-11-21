"""Review and apply an exact, versioned project change."""
from copy import deepcopy
from hashlib import sha256
from typing import Any

from app.models import ProjectManifest
from app.repository import Repository
from app.services.review import inform_downstream, latest_file, log, notice, set_status, task_row
from app.utils import dumps, iso, loads, new_id

FIELDS = {
    "updated_description": ("description", "description"),
    "updated_dependencies": ("dependencies", "depends_on"),
    "updated_criteria": ("acceptance_criteria", "acceptance_checks"),
    "updated_release_policy": ("release_policy", "release_policy"),
}


def graph(conn, task):
    project_id = task["project_id"]
    manifest = loads(conn.execute("SELECT manifest_json FROM projects WHERE id=?", (project_id,)).fetchone()[0])
    tasks = [Repository._decode(row) for row in conn.execute(
        "SELECT * FROM tasks WHERE project_id=? ORDER BY id", (project_id,))]
    current = [(t["id"], t["updated_at"], t["spec_revision"]) for t in tasks]
    artifact = latest_file(conn, task["id"])
    signature = sha256(dumps([manifest, current, artifact["id"] if artifact else None]).encode()).hexdigest()
    return manifest, tasks, signature


def propose_manifest(manifest, task, changes):
    candidate = deepcopy(manifest)
    if not candidate:
        raise ValueError("项目尚未生成任务规约")
    spec = next((s for s in candidate["tasks"] if s["id"] == task["manifest_key"]), None)
    if spec is None:
        raise ValueError("项目规约缺少这个任务")
    for field, value in changes.items():
        if field in FIELDS:
            spec[FIELDS[field][1]] = value
    deps = changes.get("updated_dependencies")
    if deps is not None:
        for contract in candidate.get("contracts", []):
            if task["manifest_key"] in contract.get("consumer_tasks", []) and contract["producer_task"] not in deps:
                raise ValueError(f"请保留交接约定 {contract['id']} 的上游任务 {contract['producer_task']}")
    try:
        ProjectManifest.model_validate(candidate)
    except ValueError as exc:
        raise ValueError("任务依赖含循环、未知任务或无效规约，请检查后重试") from exc
    return candidate


def build(repo, task_id, req, llm=None):
    if not req.reason.strip():
        raise ValueError("请填写变更原因")
    with repo.database.connect() as conn:
        conn.execute("BEGIN")
        task = task_row(conn, task_id)
        manifest, tasks, token = graph(conn, task)
        changes = {key: getattr(req, key) for key in FIELDS if getattr(req, key) is not None}
        if req.action != "update_spec" and changes:
            raise ValueError("修改任务要求请选择调整规约")
        if req.action == "update_spec":
            if "updated_criteria" in changes:
                criteria = [s.strip() for s in changes["updated_criteria"]]
                if not all(criteria) or len(set(criteria)) != len(criteria):
                    raise ValueError("验收项不能留空或重复")
                changes["updated_criteria"] = criteria
            if "updated_dependencies" in changes:
                changes["updated_dependencies"] = list(dict.fromkeys(changes["updated_dependencies"]))
            changes = {k: v for k,v in changes.items() if v != task[FIELDS[k][0]]}
            if not changes:
                raise ValueError("请至少更改一项任务要求")
            propose_manifest(manifest, task, changes)
        elif task["status"] == "blocked":
            raise ValueError("请先由负责人确认协助请求已解决")
        before = {FIELDS[k][0]: task[FIELDS[k][0]] for k in changes}
        after = {FIELDS[k][0]: v for k,v in changes.items()}
        if req.action != "update_spec":
            before["status"] = task["status"]
            after["status"] = "accepted" if req.action == "force_approve" else "needs_revision"
        elif task["status"] == "accepted" and any(k != "updated_release_policy" for k in changes):
            before["status"] = task["status"]
            after["status"] = "evidence_received" if latest_file(conn,task_id) else "assigned"
        nodes = [{"task_key": task["manifest_key"], "direction": "self", "before": before, "after": after}]
        deps = set(task["dependencies"]) | set(changes.get("updated_dependencies", []))
        for t in tasks:
            key = t["manifest_key"]
            if task["manifest_key"] in t["dependencies"]:
                nodes.append({"task_key": key, "task_id": t["id"], "direction": "downstream", "title": t["title"], "old_status": t["status"]})
            elif req.action != "force_approve" and key in deps:
                nodes.append({"task_key": key, "task_id": t["id"], "direction": "upstream", "title": t["title"], "old_status": t["status"]})
    if llm and llm.enabled and req.action != "force_approve" and len(nodes) > 1:
        _impact_suggestions(llm, req, nodes)
    with repo.database.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if graph(conn, task)[2] != token:
            raise ValueError("分析期间项目已更新，请重新生成预览")
        preview_id = new_id("dag")
        detail = {"token": token, "changes": changes, "node_changes": nodes}
        conn.execute("""INSERT INTO dag_previews(id,project_id,task_id,action,reason,preview_json,created_at)
                     VALUES(?,?,?,?,?,?,?)""", (preview_id,task["project_id"],task_id,req.action,req.reason,dumps(detail),iso()))
        return Repository._decode(conn.execute("SELECT * FROM dag_previews WHERE id=?", (preview_id,)).fetchone())


def _impact_suggestions(llm, req, nodes):
    # Accept only suggestions for named neighbours, and show every proposed write.
    payload = llm.json(system="分析任务变更对直接上下游的影响。只建议有依据的状态调整。若无需调整，返回空数组。",
        user=dumps({"action":req.action,"reason":req.reason,"target":nodes[0],"neighbours":nodes[1:]}),
        schema_hint={"impacts":[{"task_key":"任务编号","new_status":"needs_revision | in_progress | blocked",
                                 "reason":"具体影响，简短说明"}]})
    impacts = (payload or {}).get("impacts")
    if not isinstance(impacts,list):
        return
    by_key = {n["task_key"]: n for n in nodes[1:]}
    for item in impacts:
        if not isinstance(item,dict) or not isinstance(item.get("task_key"),str):
            continue
        node = by_key.get(item["task_key"])
        status = item.get("new_status")
        reason = item.get("reason")
        if (node and isinstance(status,str) and status in {"needs_revision","in_progress","blocked"}
            and node["old_status"] not in {"blocked",status} and isinstance(reason,str) and reason.strip()):
            node.update(new_status=status, reason=reason.strip()[:400])


def _apply_compiler_patch(conn, project, p):
    """写入 Project Compiler 的局部 Spec DAG 变更（Layer 1 -> Layer 2 同步）。

    Compiler 预览没有 token 快照（它比的是整份候选规约），陈旧判定改用事件序号
    base_seq：预览生成之后只要项目又发生了任何事件，就要求重新生成预览。
    """
    data = p["preview"]
    base_seq = int(data.get("base_seq") or 0)
    current_seq = conn.execute(
        "SELECT COALESCE(MAX(seq),0) FROM events WHERE project_id=?", (project,)
    ).fetchone()[0]
    if p["action"] == "compiler_patch" and current_seq > base_seq:
        raise ValueError("预览已过期，请放弃旧预览并按最新任务状态重新生成")
    manifest = data.get("candidate_manifest")
    if not isinstance(manifest, dict):
        raise ValueError("这份编译器预览缺少候选任务规约")
    candidate = ProjectManifest.model_validate(manifest)
    now = iso()

    existing = {}
    for row in conn.execute("SELECT * FROM tasks WHERE project_id=?", (project,)):
        item = Repository._decode(row)
        existing[item.get("manifest_key") or item["id"]] = item

    changed_ids: list[str] = []
    for change in data.get("node_changes") or []:
        task = existing.get(change.get("manifest_key") or "")
        if not task or task["id"] != change.get("task_id"):
            continue
        updates: dict[str, Any] = {}
        if change.get("new_title") is not None:
            updates["title"] = change["new_title"]
        if change.get("new_description") is not None:
            updates["description"] = change["new_description"]
        if change.get("new_criteria") is not None:
            updates["acceptance_criteria_json"] = dumps(change["new_criteria"])
        if change.get("new_dependencies") is not None:
            updates["dependencies_json"] = dumps(change["new_dependencies"])
        if change.get("new_release_policy") is not None:
            updates["release_policy"] = change["new_release_policy"]
        if change.get("new_owner_id") is not None:
            updates["owner_id"] = change["new_owner_id"]
        if updates:
            updates["spec_revision"] = int(task.get("spec_revision") or 0) + 1
            updates["updated_at"] = now
            assignments = ", ".join(f"{key}=?" for key in updates)
            conn.execute(
                f"UPDATE tasks SET {assignments} WHERE id=?",
                (*updates.values(), task["id"]),
            )
            changed_ids.append(task["id"])
            if change.get("new_owner_id") and change["new_owner_id"] != task.get("owner_id"):
                notice(conn, task, change["new_owner_id"],
                       f"{task['manifest_key']} {change.get('new_title') or task['title']} "
                       "已由组长通过项目编译器指派给你，请查看最新任务要求。")
        if change.get("new_status") and change["new_status"] != task["status"]:
            set_status(conn, task_row(conn, task["id"]), change["new_status"],
                       "human:leader", change.get("reason") or p["reason"])

    specs = {spec.id: spec for spec in candidate.tasks}

    for tid in data.get("removed_task_ids") or []:
        task = next((item for item in existing.values() if item["id"] == tid), None)
        if task is None:
            continue
        if latest_file(conn, tid) or task["status"] not in {"proposed", "assigned"}:
            raise ValueError(
                f"任务「{task['title']}」已有作品或已开始执行，不能通过编译器预览删除，"
                "请先与负责人确认后单独处理"
            )
        conn.execute("DELETE FROM review_notices WHERE task_id=?", (tid,))
        conn.execute("DELETE FROM tasks WHERE id=?", (tid,))
        existing.pop(task.get("manifest_key") or tid, None)

    for spec in candidate.tasks:
        if spec.id in existing:
            continue
        owner = None
        for item in data.get("added_tasks") or []:
            if item.get("id") == spec.id:
                owner = item.get("owner_id")
                break
        task_id = new_id("tsk")
        conn.execute(
            """
            INSERT INTO tasks
              (id, project_id, manifest_key, title, description, owner_id, status,
               dependencies_json, required_skills_json, acceptance_criteria_json,
               expected_artifacts_json, output_contract_id, estimated_hours,
               due_at, evidence_due_at, release_policy, task_kind, plan_order,
               progress_note, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    'group_task', 0, '', ?, ?)
            """,
            (
                task_id, project, spec.id, spec.title, spec.description, owner,
                "assigned" if owner else "proposed",
                dumps(list(spec.depends_on)), dumps(list(spec.required_skills)),
                dumps(list(spec.acceptance_checks)), dumps(list(spec.deliverables)),
                spec.output_contract_id, spec.estimated_hours,
                spec.due_at, spec.evidence_due_at, spec.release_policy, now, now,
            ),
        )
        changed_ids.append(task_id)

    conn.execute(
        "UPDATE projects SET manifest_json=?, updated_at=? WHERE id=?",
        (dumps(candidate.model_dump(mode="json")), now, project),
    )
    return changed_ids


def decide(repo, project, preview_id, decision):
    with repo.database.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        query = "SELECT * FROM dag_previews WHERE id=? AND project_id=?"
        params = (preview_id, project)
        row = conn.execute(query, params).fetchone()
        if not row:
            raise KeyError("找不到项目中的这份预览")
        p = Repository._decode(row)
        status = "approved" if decision.approved else "rejected"
        if p["status"] == status:
            return p
        if p["status"] != "pending":
            raise ValueError("这份预览已经处理")
        if p["action"] == "compiler_patch":
            if decision.approved:
                changed_ids = _apply_compiler_patch(conn, project, p)
            else:
                changed_ids = []
            conn.execute("UPDATE dag_previews SET status=?, decided_at=? WHERE id=?",
                         (status, iso(), preview_id))
            log(conn, project, "human:leader", "dag." + status,
                {"task_id": p["task_id"], "preview_id": preview_id, "reason": p["reason"],
                 "note": decision.note, "changed_tasks": changed_ids})
            if decision.approved:
                log(conn, project, "human:leader", "dag.preview_approved",
                    {"preview_id": preview_id, "changed_tasks": changed_ids,
                     "session_id": p["preview"].get("session_id"), "note": decision.note})
            return Repository._decode(conn.execute(query, params).fetchone())
        if decision.approved:
            task = task_row(conn, p["task_id"])
            manifest, _, token = graph(conn, task)
            if token != p["preview"].get("token"):
                raise ValueError("预览已过期，请放弃旧预览并按最新任务状态重新生成")
            if p["action"] == "update_spec":
                changes = p["preview"]["changes"]
                candidate = propose_manifest(manifest, task, changes)
                assignments, values = [], []
                for key, value in changes.items():
                    column = FIELDS[key][0]
                    if isinstance(value, list):
                        column += "_json"
                        value = dumps(value)
                    assignments.append(column + "=?")
                    values.append(value)
                if any(k != "updated_release_policy" for k in changes):
                    assignments.append("spec_revision=spec_revision+1")
                    if task["status"] == "accepted":
                        assignments.append("status=?")
                        values.append("evidence_received" if latest_file(conn,task["id"]) else "assigned")
                assignments.append("updated_at=?")
                conn.execute(f"UPDATE tasks SET {', '.join(assignments)} WHERE id=?", (*values,iso(),task["id"]))
                conn.execute("UPDATE projects SET manifest_json=?,updated_at=? WHERE id=?", (dumps(candidate),iso(),project))
                msg = f"{task['manifest_key']} {task['title']} 的任务要求已更新，请查看最新要求。"
                notice(conn, task, task["owner_id"], msg)
                inform_downstream(conn, task, msg)
            else:
                set_status(conn, task, "accepted" if p["action"] == "force_approve" else "needs_revision",
                           "human:leader", p["reason"], waiver=p["action"] == "force_approve")
            for related in p["preview"]["node_changes"]:
                if related["direction"] != "self" and related.get("new_status"):
                    set_status(conn, task_row(conn,related["task_id"]), related["new_status"],
                               "human:leader", related["reason"])
        conn.execute("UPDATE dag_previews SET status=?, decided_at=? WHERE id=?", (status,iso(),preview_id))
        log(conn, project, "human:leader", "dag."+status,
            {"task_id": p["task_id"], "preview_id": preview_id, "reason": p["reason"], "note": decision.note})
        return Repository._decode(conn.execute(query,params).fetchone())

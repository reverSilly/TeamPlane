const POLICY_LABELS = {leader_gate: "组长确认", auto_pass: "按审读结果更新，达标自动放行"};
const CHANGE_LABELS = {update_spec:"调整任务要求", reject:"退回修改", force_approve:"豁免放行",
  compiler_patch:"项目编译器局部变更"};
const FIELD_LABELS = {description:"任务说明", dependencies:"依赖任务", acceptance_criteria:"验收项",
  release_policy:"放行方式", status:"任务状态"};

function selectedReviewTask() {
  return state.leader?.tasks.find(t => t.id === $("#review-task").value);
}

function describeChange(value) {
  if (Array.isArray(value)) return value.join("、") || "无";
  return TASK_LABELS[value] || POLICY_LABELS[value] || value || "无";
}

function bindReview() {
  const dialog = $("#review-dialog");
  $("#review-close").onclick = () => dialog.close();
  $("#review-task").onchange = () => renderReview().catch(e => toast(e.message));
  document.addEventListener("click", e => {
    const opener = e.target.closest("[data-review-open]");
    if (opener && state.view === "leader") openReview(opener.dataset.reviewOpen, opener.dataset.artifactId).catch(err => toast(err.message));
  });
  dialog.addEventListener("click", async e => {
    const button = e.target.closest("[data-review-action]");
    if (!button) return;
    const task = selectedReviewTask(), action = button.dataset.reviewAction;
    button.disabled = true;
    try {
      if (action === "read") {
        const file = {id:button.dataset.artifactId};
        const data = await api(reviewFileUrl(file) + "&preview=true");
        if (task.id === selectedReviewTask()?.id && button.isConnected) {
          $("#review-excerpt").textContent = [data.note, data.text].filter(Boolean).join("\n\n");
        }
        return;
      }
      let patched = false;
      if (action === "audit") {
        await api(`/api/tasks/${task.id}/audit`, {method:"POST"});
      } else {
        const decided = await api(`/api/projects/${state.projectId}/dag/previews/${button.dataset.preview}/decide`,
          {method:"POST", body:JSON.stringify({approved:action === "approve"})});
        patched = action === "approve" && (decided.preview || {}).action === "compiler_patch";
      }
      await refreshReview(task.id);
      // 编译器局部变更可能改了负责人/依赖，任务列表要跟着刷新，否则看着像没生效。
      if (patched) await refreshCurrentView();
    } catch (err) { toast(err.message); } finally { button.disabled = false; }
  });
  dialog.addEventListener("submit", async e => {
    e.preventDefault();
    const form = e.target, task = selectedReviewTask(), f = form.elements;
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      let path, body;
      if (form.id === "review-form") {
        path = "manual-audit";
        body = {reviewer_id:currentSpeaker(), expected_updated_at:form.dataset.updatedAt, expected_artifact_id:form.dataset.artifactId || null, new_status:f.status.value || null,
          progress_summary:f.note.value, notify_member_message:f.feedback.value, report_to_leader_message:f.memo.value};
      } else {
        path = "dag/preview";
        body = {action:f.action.value, reason:f.reason.value};
        if (body.action === "update_spec") {
          body.updated_description = f.description.value;
          body.updated_criteria = f.criteria.value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
          body.updated_dependencies = Array.from(f.dependencies.selectedOptions, option => option.value);
          body.updated_release_policy = f.policy.value;
        }
      }
      await api(`/api/tasks/${task.id}/${path}`, {method:"POST", body:JSON.stringify(body)});
      await refreshReview(task.id);
      if (path === "dag/preview") $("#change-list").scrollIntoView?.({block:"nearest"});
      toast(path === "dag/preview" ? "预览已生成，请核对后决定" : "审读已保存");
    } catch (err) { toast(err.message); } finally { button.disabled = false; }
  });
}

function reviewFileUrl(file) {
  return `/api/files/${encodeURIComponent(file.id)}/review?reviewer_id=${encodeURIComponent(currentSpeaker())}`;
}

async function refreshReview(id) {
  await loadLeader();
  if ($("#review-dialog").open && selectedReviewTask()?.id === id) await openReview(id);
}

async function openReview(id, artifactId) {
  const tasks = state.leader?.tasks || [];
  if (!tasks.length) return;
  const preferred = tasks.find(t=>t.id === id) || tasks.find(t=>t.status === "evidence_received") || tasks[0];
  if (artifactId && preferred.latest_artifact?.id !== artifactId) {
    toast("作品已更新，请刷新待审列表");
    await loadLeader();
    return;
  }
  $("#review-task").innerHTML = tasks.map(t=>`<option value="${esc(t.id)}">${esc(t.manifest_key)} · ${esc(t.title)} · ${esc(TASK_LABELS[t.status] || t.status)}</option>`).join("");
  $("#review-task").value = preferred.id;
  if (!$("#review-dialog").open) $("#review-dialog").showModal();
  await renderReview();
}

function reviewMemberName(id) {
  if (!id) return "";
  const members = (state.bootstrap && state.bootstrap.members) || state.leader?.members || [];
  const hit = members.find(m => m.id === id);
  return hit ? hit.name : id;
}

/* 编译器局部变更预览：一个任务一行，写清哪一项从什么变成什么 */
function compilerPatchCard(p) {
  const detail = p.preview || {};
  const nodes = detail.node_changes || [];
  const ownerChange = (node) => {
    if (!node.new_owner_id) return "";
    const from = node.old_owner_id ? reviewMemberName(node.old_owner_id) : "待分配";
    return `负责人 · ${esc(from)} → ${esc(reviewMemberName(node.new_owner_id))}`;
  };
  const rows = nodes.map((node) => {
    const bits = [];
    if (node.new_title) bits.push(`标题 · ${esc(node.title || "")} → ${esc(node.new_title)}`);
    if (node.new_release_policy) bits.push(`放行方式 · ${esc(POLICY_LABELS[node.new_release_policy] || node.new_release_policy)}`);
    if (node.new_owner_id) bits.push(ownerChange(node));
    if (node.new_dependencies) bits.push(`依赖 · ${esc((node.new_dependencies || []).join("、") || "无")}`);
    if (node.new_criteria) bits.push(`验收项 · ${esc((node.new_criteria || []).join("；") || "无")}`);
    if (node.new_description) bits.push("任务说明已改写");
    if (node.new_status && node.new_status !== node.old_status) {
      bits.push(`状态 · ${esc(describeChange(node.old_status))} → ${esc(describeChange(node.new_status))}`);
    }
    if (!bits.length) return "";
    return `<li><strong>${esc(node.manifest_key || "")} ${esc(node.title || "")}</strong><br>${bits.join("<br>")}</li>`;
  }).filter(Boolean).join("");
  const summary = detail.summary || "编译器局部变更，等待组长批准后写入任务板。";
  return `<article><strong>${esc(CHANGE_LABELS.compiler_patch)}</strong><p>${esc(summary)}</p>${esc(p.reason || "")}
    ${rows ? `<ul>${rows}</ul>` : "<p>这份预览没有具体字段差异。</p>"}
    <button class="button dark tiny" data-review-action="approve" data-preview="${esc(p.id)}">批准应用</button>
    <button class="button subtle tiny" data-review-action="discard" data-preview="${esc(p.id)}">放弃预览</button></article>`;
}

async function renderReview() {
  const task = selectedReviewTask();
  if (!task) return;
  const file = task.latest_artifact;
  const peers = state.leader.tasks.filter(t=>t.id !== task.id);
  const upstream = peers.filter(t=>task.dependencies.includes(t.manifest_key));
  const statuses = ["in_progress","evidence_received","needs_revision","accepted","blocked"];
  $("#review-body").innerHTML = `<div class="review-context">
    <p>${esc(task.owner_name || "待分配")} · ${esc(POLICY_LABELS[task.release_policy] || "组长确认")}</p>
    <h3>验收项</h3><ul>${task.acceptance_criteria.map(s=>`<li>${esc(s)}</li>`).join("") || "<li>尚未设置</li>"}</ul>
    ${upstream.length ? `<p>上游 · ${upstream.map(t=>esc(t.manifest_key)+" "+esc(TASK_LABELS[t.status] || t.status)+(t.latest_artifact ? " · v"+esc(t.latest_artifact.version) : "")).join("；")}</p>` : ""}
    <h3>当前作品</h3>${file ? `<p>${esc(file.filename)} · v${esc(file.version)}</p>
      ${file.content_path ? `<button class="button subtle tiny" data-review-action="read" data-artifact-id="${esc(file.id)}">查看正文摘录</button>
      <a class="button subtle tiny" href="${esc(reviewFileUrl(file))}" download>下载原件</a>` : "<p>此版本登记为外部链接。</p>"}
      <button class="button subtle tiny" data-review-action="audit">审读本版作品</button>
      <pre id="review-excerpt"></pre>` : "<p>尚未提交作品</p>"}
    ${task.latest_evidence ? `<details><summary>本版审读记录</summary>${renderReviews(task.latest_evidence)}</details>` : ""}</div>
    <details open><summary>人工审读</summary><form id="review-form" data-updated-at="${esc(task.updated_at)}" data-artifact-id="${esc(task.latest_artifact?.id || '')}">
      <label>更新状态<select name="status"><option value="">保留当前状态</option>${statuses.map(s=>`<option value="${s}">${TASK_LABELS[s]}</option>`).join("")}</select></label>
      <label>任务记录<textarea name="note" maxlength="3000" rows="2"></textarea></label>
      <label>发给负责人<textarea name="feedback" maxlength="3000" rows="2"></textarea></label>
      <label>组长备忘<textarea name="memo" maxlength="3000" rows="2"></textarea></label>
      <button class="button dark" type="submit">保存审读</button></form></details>
    <details><summary>变更任务要求或申请豁免</summary><form id="spec-form">
      <label>变更类型<select name="action">${Object.entries(CHANGE_LABELS).map(([s,name])=>`<option value="${s}">${name}</option>`).join("")}</select></label>
      <div id="spec-fields">
      <label>任务说明<textarea name="description" rows="2" maxlength="5000">${esc(task.description)}</textarea></label>
      <label>验收项（每行一项）<textarea name="criteria" rows="3">${esc(task.acceptance_criteria.join("\n"))}</textarea></label>
      <label>依赖任务（可多选）<select name="dependencies" multiple>${peers.map(t=>`<option value="${esc(t.manifest_key)}" ${task.dependencies.includes(t.manifest_key)?"selected":""}>${esc(t.manifest_key+" "+t.title)}</option>`).join("")}</select></label>
      <label>放行方式<select name="policy">${Object.entries(POLICY_LABELS).map(([k,v])=>`<option value="${k}" ${k===task.release_policy?"selected":""}>${v}</option>`).join("")}</select></label></div>
      <label>变更原因<textarea name="reason" required maxlength="1500" rows="2"></textarea></label>
      <button class="button dark" type="submit">预览影响</button></form></details>`;
  $("#spec-form").elements.action.onchange = e => { $("#spec-fields").hidden = e.target.value !== "update_spec"; };
  const list = $("#change-list");
  list.textContent = "正在读取变更预览…";
  const {previews} = await api(`/api/projects/${state.projectId}/dag/previews`);
  if (selectedReviewTask()?.id !== task.id) return;
  const pending = previews.filter(p=>p.task_id === task.id && p.status === "pending");
  list.innerHTML = pending.length ? "<h3>待决定的预览</h3>" + pending.map(p=>{
    if (p.action === "compiler_patch") return compilerPatchCard(p);
    const nodes = p.preview.node_changes || [];
    const self = nodes.find(n=>n.direction === "self") || {};
    const delta = Object.entries(self.after || {}).map(([k,v])=>
      `<li>${esc(FIELD_LABELS[k] || k)} · ${esc(describeChange(self.before?.[k]))} → ${esc(describeChange(v))}</li>`).join("");
    const scope = nodes.filter(n=>["upstream","downstream"].includes(n.direction)).map(n=>
      (n.direction === "upstream" ? "上游 " : "下游 ")+[n.task_key,n.title].filter(Boolean).join(" ")).join("、");
    const impacts = nodes.filter(n=>n.new_status && n.direction !== "self").map(n=>
      `<li>${esc(n.task_key)} · ${esc(describeChange(n.old_status))} → ${esc(describeChange(n.new_status))} · ${esc(n.reason)}</li>`).join("");
    return `<article><strong>${esc(CHANGE_LABELS[p.action] || p.action)}</strong><p>${esc(p.reason)}</p>
      <ul>${delta}${impacts}</ul>${scope ? `<p>关联任务 · ${esc(scope)}</p>` : ""}
      <button class="button dark tiny" data-review-action="approve" data-preview="${esc(p.id)}">批准应用</button>
      <button class="button subtle tiny" data-review-action="discard" data-preview="${esc(p.id)}">放弃预览</button></article>`;
  }).join("") : "";
}

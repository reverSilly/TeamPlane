/* TeamPlane v0.8.0 — 项目计划与状态（计划草稿 → 审批发布）
 * 依赖 app.js 暴露的全局：state / api / toast / esc / $$ / switchView / refreshCurrentView
 *
 * 一条规矩：agent 只能写草稿，「发布」才真正改任务板。所以这里只做三件事——
 * 把草稿画成能改的表格、把改动存回草稿、把草稿发布或取消。
 */
const planState = {
  projectId: "",
  draft: null,
  tasks: [],
  byKey: {},
  openImport: false,
  busy: false,
  adjustOpen: false,
  adjustSession: null,
  adjustBusy: false,
  bound: false,
};

const PLAN_SOURCE_LABELS = {
  agent: "Agent 生成",
  human: "人工导入",
  template: "规则模板",
};

function planEl(id) {
  return document.getElementById(id);
}

function planPad(value) {
  return String(value).padStart(2, "0");
}

/* ISO 时间 → <input type=date> 需要的本地日期 */
function planDateValue(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return `${date.getFullYear()}-${planPad(date.getMonth() + 1)}-${planPad(date.getDate())}`;
}

/* <input type=date> → ISO（当天 23:59 本地时间），空值表示不指定 */
function planDueAt(value) {
  if (!value) return null;
  const date = new Date(`${value}T23:59:00`);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

function planHours(value) {
  const hours = Number(value);
  return Number.isFinite(hours) && hours > 0 ? hours : 4;
}

function planDraft() {
  return planState.draft;
}

function planTaskCount() {
  return planState.tasks.length;
}

/* --------------------------------------------------------------- 读取草稿 */
async function planLoad(projectId, options = {}) {
  const id = projectId || state.projectId;
  if (!id) return;
  if (planState.projectId !== id) {
    planState.draft = null;
    planState.tasks = [];
    planState.openImport = false;
    planState.adjustSession = null;
    planState.adjustOpen = false;
  }
  planState.projectId = id;
  try {
    const drafts = await api(`/api/projects/${id}/proposals?status=draft`);
    const draft = Array.isArray(drafts) && drafts.length ? drafts[0] : null;
    planState.draft = draft;
    planState.tasks = draft ? ((draft.payload && draft.payload.tasks) || []) : [];
  } catch (error) {
    planState.draft = null;
    planState.tasks = [];
    if (options.loud) toast(error.message);
  }
  planState.byKey = {};
  planState.tasks.forEach((task) => {
    planState.byKey[String(task.key || "")] = task;
  });
  planRender();
  planRenderAdjust();
  planSyncToolbar();
}

function planSyncToolbar() {
  if (state.view !== "leader") return;
  if (typeof renderPlanToolbar === "function" && state.dashboard) {
    renderPlanToolbar(state.dashboard);
  }
}

/* --------------------------------------------------------------- 画草稿卡片 */
function planRender() {
  const host = planEl("plan-proposal");
  if (!host) return;
  const draft = planState.draft;
  if (!draft) {
    host.classList.add("is-hidden");
    host.innerHTML = "";
    planRenderImport();
    return;
  }
  const tasks = planState.tasks;
  const source = PLAN_SOURCE_LABELS[draft.source] || "Agent 生成";
  const rows = tasks
    .map((task, index) => {
      const key = String(task.key || `T${index + 1}`);
      const checks = (task.acceptance_checks || []).join("；");
      return `
      <div class="proposal-row" data-key="${esc(key)}" data-index="${index}">
        <span class="proposal-key">${esc(key)}</span>
        <input class="proposal-title" maxlength="120" value="${esc(task.title || "")}" placeholder="任务名称" aria-label="任务名称" />
        <input class="proposal-due" type="date" value="${esc(planDateValue(task.due_at))}" aria-label="截止日期" title="截止日期" />
        <input class="proposal-hours" type="number" min="0.5" step="0.5" value="${esc(task.estimated_hours || 4)}" aria-label="预估工时" title="预估工时" />
        <input class="proposal-checks" maxlength="300" value="${esc(checks)}" placeholder="验收标准，用；分隔" aria-label="验收标准" />
        <button type="button" class="button subtle tiny" data-plan-act="drop" data-key="${esc(key)}">移除</button>
      </div>`;
    })
    .join("");
  host.classList.remove("is-hidden");
  host.innerHTML = `
    <div class="proposal-card">
      <div class="proposal-head">
        <div>
          <p class="eyebrow">PLAN DRAFT · 待审批</p>
          <h3>${esc(draft.title || "计划草案")}</h3>
          <p class="muted">${esc(draft.summary || "还没有摘要。")}</p>
        </div>
        <div class="proposal-meta">
          <span class="mode-chip">${esc(source)}</span>
          <span class="mode-chip">${tasks.length} 个任务</span>
        </div>
      </div>
      <div class="proposal-rows">
        ${rows || '<p class="proposal-empty">这份草稿还没有任务，先加一行。</p>'}
      </div>
      <div class="proposal-foot">
        <button type="button" class="button subtle tiny" data-plan-act="add">加一行</button>
        <span class="proposal-hint">发布后才会真正改写任务板；发布前可以直接改标题、截止、工时和验收标准。</span>
        <span class="proposal-actions">
          <button type="button" class="button subtle tiny" data-plan-act="save">保存改动</button>
          <button type="button" class="button subtle tiny" data-plan-act="cancel">取消草稿</button>
          <button type="button" class="button dark tiny" data-plan-act="publish">发布计划</button>
        </span>
      </div>
    </div>`;
  planRenderImport();
}

function planRenderImport() {
  const form = planEl("plan-import-form");
  if (!form) return;
  form.classList.toggle("is-hidden", !planState.openImport);
}

/* --------------------------------------------------------------- 读回表单 */
/* keepEmpty：编辑中的空行也要读回来，否则「加一行」之后没来得及填标题的行会被丢掉，
   表现就是点了几次加一行还是只有一行。保存/发布时仍然只写有标题的行。 */
function planReadTasks(options = {}) {
  const keepEmpty = Boolean(options.keepEmpty);
  const rows = $$("#plan-proposal .proposal-row[data-key]");
  const tasks = [];
  rows.forEach((row, index) => {
    const key = row.dataset.key || "";
    const original = planState.byKey[key] || {};
    const title = row.querySelector(".proposal-title").value.trim();
    if (!title && !keepEmpty) return;
    const due = planDueAt(row.querySelector(".proposal-due").value);
    const hours = planHours(row.querySelector(".proposal-hours").value);
    const checks = row
      .querySelector(".proposal-checks")
      .value.split("；")
      .map((item) => item.trim())
      .filter(Boolean);
    tasks.push({
      key: key || `T${index + 1}`,
      title,
      description: original.description || "",
      estimated_hours: hours,
      due_at: due,
      depends_on: original.depends_on || [],
      acceptance_checks: checks,
      required_skills: original.required_skills || [],
      owner_id: original.owner_id || null,
    });
  });
  return tasks;
}

function planApplyRefs(tasks) {
  planState.tasks = tasks;
  planState.byKey = {};
  tasks.forEach((task) => {
    planState.byKey[String(task.key || "")] = task;
  });
  if (planState.draft) {
    planState.draft.payload = { ...(planState.draft.payload || {}), tasks };
  }
}

/* --------------------------------------------------------------- 写操作 */
async function planSave(options = {}) {
  const draft = planState.draft;
  if (!draft || planState.busy) return false;
  const tasks = planReadTasks();
  const blank = $$("#plan-proposal .proposal-row[data-key]").filter(
    (row) => !row.querySelector(".proposal-title").value.trim()
  ).length;
  if (blank) toast("有 " + blank + " 行还没有任务名称，这次先不保存它们");
  if (!tasks.length) {
    toast("至少填一个任务名称再保存");
    return false;
  }
  planState.busy = true;
  try {
    const updated = await api(`/api/proposals/${draft.id}`, {
      method: "PATCH",
      body: JSON.stringify({ tasks }),
    });
    planState.draft = updated;
    planApplyRefs((updated.payload && updated.payload.tasks) || []);
    planState.byKey = {};
    planState.tasks.forEach((task) => {
      planState.byKey[String(task.key || "")] = task;
    });
    planRender();
    planSyncToolbar();
    if (options.loud) toast("改动已保存到草稿");
    return true;
  } catch (error) {
    toast(error.message);
    return false;
  } finally {
    planState.busy = false;
  }
}

async function planPublish() {
  const draft = planState.draft;
  if (!draft || planState.busy) return;
  const saved = await planSave();
  if (!saved) return;
  planState.busy = true;
  try {
    const result = await api(`/api/proposals/${draft.id}/publish`, { method: "POST" });
    const count = (result.tasks || []).length;
    planEl("plan-feedback").hidden = true;
    toast(`计划已发布：${count} 个任务已写入任务板`);
    await planLoad(state.projectId);
    if (typeof refreshCurrentView === "function") await refreshCurrentView();
  } catch (error) {
    toast(error.message);
  } finally {
    planState.busy = false;
  }
}

async function planCancel() {
  const draft = planState.draft;
  if (!draft || planState.busy) return;
  if (!window.confirm("取消这份草稿？任务板不会发生任何变化。")) return;
  planState.busy = true;
  try {
    await api(`/api/proposals/${draft.id}/cancel`, { method: "POST" });
    planState.draft = null;
    planState.tasks = [];
    planState.byKey = {};
    planEl("plan-feedback").hidden = true;
    toast("草稿已取消");
    planRender();
    planSyncToolbar();
  } catch (error) {
    toast(error.message);
  } finally {
    planState.busy = false;
  }
}

async function planAnalyze(instruction = "") {
  if (!state.projectId || planState.busy) return;
  if (planState.draft && !window.confirm("生成新草稿将替换当前未发布的草稿，继续吗？")) return;
  planState.busy = true;
  const feedback = planEl("plan-feedback");
  feedback.hidden = false;
  feedback.textContent = "正在根据项目说明生成草稿…";
  const buttons = [...document.querySelectorAll('[data-plan-action="analyze"]')];
  buttons.forEach(button => button.disabled = true);
  planRender();
  try {
    const draft = await api(`/api/projects/${state.projectId}/plan/analyze`, {
      method: "POST",
      body: JSON.stringify({ instruction }),
    });
    const count = ((draft.payload && draft.payload.tasks) || []).length;
    feedback.textContent = (draft.source === "template" ? "已使用规则模板" : "模型已生成草稿") + " · " + count + " 项任务，确认后点「发布计划」。";
    toast(`已生成计划草稿（${count} 个任务）：改完按「发布计划」`);
    if (state.view !== "leader" && typeof switchView === "function") {
      await switchView("leader");
    } else {
      planState.draft = draft;
      planApplyRefs(draft.payload.tasks);
      planRender();
      planSyncToolbar();
    }
    planScroll();
  } catch (error) {
    feedback.textContent = "生成失败，可点击「生成计划草稿」重试。" + error.message;
    toast(error.message);
  } finally {
    buttons.forEach(button => button.disabled = false);
    planState.busy = false;
    planRender();
  }
}

/* 新建项目后自动跑一次分析：说明已经填过，让人再点一次按钮是多余的一步。
   只在新项目（没有草稿、任务板为空）时触发，且触发后把 autoplan 从地址栏摘掉，
   这样刷新页面不会又生成一份草稿。 */
async function autoPlan() {
  const params = new URLSearchParams(window.location.search);
  if (params.get("autoplan") !== "1") return;
  params.delete("autoplan");
  const url = new URL(window.location.href);
  url.search = params.toString();
  window.history.replaceState({}, "", url.toString());
  if (planState.draft) {
    toast("这个项目已经有一份待发布的计划草稿，先处理它");
    return;
  }
  const tasks = (state.dashboard && state.dashboard.tasks) || [];
  if (tasks.length) return;
  toast("正在按项目说明生成计划草稿，约 30 秒…");
  await planAnalyze("");
}

async function planImportText(text) {
  if (!state.projectId || !text || !text.trim()) {
    toast("先粘一份计划内容");
    return;
  }
  try {
    const draft = await api(`/api/projects/${state.projectId}/plan/import`, {
      method: "POST",
      body: JSON.stringify({ text }),
    });
    planState.draft = draft;
    planApplyRefs((draft.payload && draft.payload.tasks) || []);
    planState.openImport = false;
    const area = planEl("plan-import-text");
    if (area) area.value = "";
    toast(`已读入 ${planState.tasks.length} 个任务，改完按「发布计划」`);
    planRender();
    planSyncToolbar();
    planScroll();
  } catch (error) {
    toast(error.message);
  }
}

function planScroll() {
  const host = planEl("plan-proposal");
  if (host && !host.classList.contains("is-hidden")) {
    host.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
}

async function planOpenImport() {
  if (state.view !== "leader" && typeof switchView === "function") {
    await switchView("leader");
  }
  planState.openImport = true;
  planRenderImport();
  const area = planEl("plan-import-text");
  if (area) area.focus();
}


/* --------------------------------------------------------- 快速改派 / 结构调整 */
/* 这一块改的是「草稿会话」，不是任务板：先加入变更 → 提交为变更预览 →
   组长在「审读与任务变更」里批准，任务板才真正改写。 */
const PLAN_ADJUST_OPS = {
  reassign_task: "改派负责人",
  update_task: "调整任务字段",
  add_task: "新增任务",
  remove_task: "删除任务",
};

const PLAN_ADJUST_POLICY = [
  ["", "保持不变"],
  ["leader_gate", "组长确认"],
  ["auto_pass", "按审读结果自动放行"],
];

function planAdjustTasks() {
  return (state.dashboard && state.dashboard.tasks) || (state.leader && state.leader.tasks) || [];
}

function planAdjustMembers() {
  return (state.bootstrap && state.bootstrap.members) || [];
}

function planAdjustPolicyLabel(value) {
  const hit = PLAN_ADJUST_POLICY.find(function (pair) { return pair[0] === value; });
  return hit ? hit[1] : value || "";
}

async function planEnsureAdjustSession(force) {
  if (planState.adjustSession && !force) return planState.adjustSession;
  const pid = planState.projectId || state.projectId;
  const data = await api("/api/projects/" + pid + "/compiler/sessions");
  const sessions = (data && data.sessions) || [];
  const drafting = sessions.find(function (item) { return item.status === "drafting"; });
  if (drafting) {
    planState.adjustSession = drafting;
    return drafting;
  }
  const created = await api("/api/projects/" + pid + "/compiler/sessions", {
    method: "POST",
    body: JSON.stringify({ mode: "partial_edit" }),
  });
  planState.adjustSession = created.session;
  return planState.adjustSession;
}

async function planToggleAdjust(force) {
  planState.adjustOpen = typeof force === "boolean" ? force : !planState.adjustOpen;
  planRenderAdjust();
  if (!planState.adjustOpen) return;
  try {
    await planEnsureAdjustSession(false);
    planRenderAdjust();
  } catch (error) {
    toast(error.message);
  }
}

function planRenderAdjust() {
  const host = planEl("plan-adjust");
  if (!host) return;
  if (!planState.adjustOpen) {
    host.classList.add("is-hidden");
    host.innerHTML = "";
    return;
  }
  host.classList.remove("is-hidden");
  const tasks = planAdjustTasks();
  const members = planAdjustMembers();
  const session = planState.adjustSession;
  const pending = (session && session.pending_ops) || [];
  const taskOptions = tasks
    .map(function (task) {
      return '<option value="' + esc(task.manifest_key) + '">' + esc(task.manifest_key + " · " + task.title) + "</option>";
    })
    .join("");
  const ownerOptions =
    '<option value="">保持原负责人</option>' +
    members
      .map(function (member) {
        return (
          '<option value="' + esc(member.id) + '">' +
          esc(member.name + (member.role === "leader" ? "（组长）" : "（成员）")) +
          "</option>"
        );
      })
      .join("");
  const policyOptions = PLAN_ADJUST_POLICY.map(function (pair) {
    return '<option value="' + esc(pair[0]) + '">' + esc(pair[1]) + "</option>";
  }).join("");
  const opRows = pending
    .map(function (op) {
      const owner = op.owner_id ? members.find(function (m) { return m.id === op.owner_id; }) : null;
      const bits = [PLAN_ADJUST_OPS[op.op] || op.op];
      if (owner) bits.push("改派给 " + owner.name);
      if (op.release_policy) bits.push("放行 " + planAdjustPolicyLabel(op.release_policy));
      if (op.reason) bits.push(op.reason);
      return (
        '<li><span class="plan-adjust-op-key">' + esc(op.task_key) + "</span>" + esc(bits.join(" · ")) + "</li>"
      );
    })
    .join("");
  const badge = session
    ? session.id.slice(0, 12) + " · " + (session.status === "drafting" ? "草稿中" : session.status)
    : "正在准备草稿会话…";
  host.innerHTML =
    '<section class="plan-adjust-panel">' +
    '<div class="plan-adjust-head"><div><p class="eyebrow">QUICK REASSIGN · 待审批的局部调整</p><h3>快速改派与结构调整</h3></div>' +
    '<span class="mode-chip">' + esc(badge) + "</span>" +
    '<button type="button" class="button subtle tiny" data-plan-adjust-close>收起</button></div>' +
    '<p class="plan-adjust-hint">这里不会直接改任务板：先把变更加进草稿，再点「提交为变更预览」，然后由你在「审读与任务变更」里批准，任务板才真正改写。</p>' +
    '<div class="plan-adjust-grid">' +
    "<label>目标任务<select id=\"plan-adjust-task\">" + (taskOptions || '<option value="">还没有任务</option>') + "</select></label>" +
    '<label>改派给<select id="plan-adjust-owner">' + ownerOptions + "</select></label>" +
    '<label>放行策略<select id="plan-adjust-policy">' + policyOptions + "</select></label>" +
    '<label>调整原因<input id="plan-adjust-reason" maxlength="200" placeholder="例如：T2 延期，改派给刚做完 T1 的人" /></label>' +
    "</div>" +
    '<div class="plan-adjust-actions"><button type="button" class="button dark tiny" data-plan-adjust="apply">加入草稿变更</button>' +
    '<span class="proposal-hint">负责人和放行策略可以各加一条，连续加也没关系。</span></div>' +
    '<div class="plan-adjust-iterate">' +
    '<input id="plan-adjust-instruction" maxlength="500" placeholder="或者写一句话让 Agent 出变更：把 T2 拆成两段，补上复现步骤作为验收" />' +
    '<button type="button" class="button subtle tiny" data-plan-adjust="iterate">让 Agent 出变更</button></div>' +
    (pending.length ? '<ul class="plan-adjust-ops">' + opRows + "</ul>" : "") +
    '<div class="plan-adjust-foot"><span class="proposal-hint">待提交变更 ' + pending.length + " 条</span>" +
    '<button type="button" class="button dark tiny" data-plan-adjust="commit"' + (pending.length ? "" : " disabled") + ">提交为变更预览</button></div>" +
    "</section>";
}

function planAdjustReason() {
  const input = planEl("plan-adjust-reason");
  return input ? input.value.trim() : "";
}

async function planAdjustApply() {
  if (planState.adjustBusy) return;
  const taskSelect = planEl("plan-adjust-task");
  const ownerSelect = planEl("plan-adjust-owner");
  const policySelect = planEl("plan-adjust-policy");
  const key = taskSelect ? taskSelect.value : "";
  const ownerId = ownerSelect ? ownerSelect.value : "";
  const policy = policySelect ? policySelect.value : "";
  const reason = planAdjustReason();
  if (!key) {
    toast("先选一个任务");
    return;
  }
  if (!ownerId && !policy) {
    toast("改派负责人或调整放行策略，至少选一项");
    return;
  }
  const ops = [];
  if (ownerId) {
    ops.push({
      op: "reassign_task",
      task_key: key,
      owner_id: ownerId,
      reason: reason || "组长把 " + key + " 改派给新负责人",
    });
  }
  if (policy) {
    ops.push({
      op: "update_task",
      task_key: key,
      release_policy: policy,
      reason: reason || "组长把 " + key + " 的放行策略改成" + planAdjustPolicyLabel(policy),
    });
  }
  planState.adjustBusy = true;
  try {
    const session = await planEnsureAdjustSession(false);
    const pid = planState.projectId || state.projectId;
    const data = await api("/api/projects/" + pid + "/compiler/sessions/" + session.id + "/iterate", {
      method: "POST",
      body: JSON.stringify({ instruction: "", patch_operations: ops }),
    });
    planState.adjustSession = data.session;
    toast("已加入草稿：待提交变更 " + ((data.session && data.session.pending_ops) || []).length + " 条");
    planRenderAdjust();
  } catch (error) {
    toast(error.message);
  } finally {
    planState.adjustBusy = false;
  }
}

async function planAdjustIterate() {
  if (planState.adjustBusy) return;
  const input = planEl("plan-adjust-instruction");
  const text = input ? input.value.trim() : "";
  if (!text) {
    toast("先写一句要改什么");
    return;
  }
  planState.adjustBusy = true;
  toast("正在让 Agent 出变更，约 20-40 秒…");
  try {
    const session = await planEnsureAdjustSession(false);
    const pid = planState.projectId || state.projectId;
    const data = await api("/api/projects/" + pid + "/compiler/sessions/" + session.id + "/iterate", {
      method: "POST",
      body: JSON.stringify({ instruction: text, patch_operations: [] }),
    });
    planState.adjustSession = data.session;
    if (input) input.value = "";
    toast("Agent 已给出变更：待提交 " + ((data.session && data.session.pending_ops) || []).length + " 条");
    planRenderAdjust();
  } catch (error) {
    toast(error.message);
  } finally {
    planState.adjustBusy = false;
  }
}

async function planAdjustCommit() {
  if (planState.adjustBusy) return;
  const session = planState.adjustSession;
  if (!session) {
    toast("还没有草稿会话");
    return;
  }
  if (!((session.pending_ops || []).length)) {
    toast("草稿里还没有变更");
    return;
  }
  planState.adjustBusy = true;
  try {
    const pid = planState.projectId || state.projectId;
    const data = await api("/api/projects/" + pid + "/compiler/sessions/" + session.id + "/commit", {
      method: "POST",
      body: JSON.stringify({ reason: planAdjustReason() || "组长在计划面板提交的局部调整" }),
    });
    const preview = (data && data.preview) || {};
    planState.adjustSession = null;
    // 这一批变更已经交出去审批，面板收起，避免看着像还有没提交的草稿。
    planState.adjustOpen = false;
    planRenderAdjust();
    toast("变更预览已生成：在「审读与任务变更」里批准后才生效");
    if (preview.task_id && typeof openReview === "function") {
      await openReview(preview.task_id);
      // 弹窗很长，把「待决定的预览」滚到眼前，否则组长看到的还是审读表单。
      const list = planEl("change-list");
      if (list) list.scrollIntoView({ block: "center" });
    }
  } catch (error) {
    toast(error.message);
  } finally {
    planState.adjustBusy = false;
  }
}

function planCsvCell(value) {
  return '"' + String(value == null ? "" : value).replace(/"/g, '""') + '"';
}

/* 导出计划：浏览器端生成 CSV，不依赖后端导出接口。 */
function planExportCsv() {
  const tasks = planAdjustTasks();
  if (!tasks.length) {
    toast("还没有任务可导出");
    return;
  }
  const head = ["KEY", "任务", "截止时间", "负责人", "状态", "当前进度", "预估工时", "验收标准", "当前成果"];
  const progress = (typeof TASK_PROGRESS === "object" && TASK_PROGRESS) || {};
  const labels = (typeof TASK_LABELS === "object" && TASK_LABELS) || {};
  const rows = tasks.map(function (task) {
    const artifact = task.latest_artifact
      ? task.latest_artifact.filename + " v" + task.latest_artifact.version
      : "";
    const pct = progress[task.status] ? progress[task.status].pct + "%" : "";
    return [
      task.manifest_key,
      task.title,
      planDateValue(task.due_at),
      task.owner_name || "",
      labels[task.status] || task.status,
      pct,
      task.estimated_hours || "",
      (task.acceptance_criteria || []).join("；"),
      artifact,
    ];
  });
  const csv = [head].concat(rows).map(function (row) { return row.map(planCsvCell).join(","); }).join("\r\n");
  const blob = new Blob(["\uFEFF" + csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const project = (state.dashboard && state.dashboard.project) || {};
  const name = (project.title || "project").replace(/[\\/:*?"<>|]/g, "_");
  const link = document.createElement("a");
  link.href = url;
  link.download = "计划-" + name + "-" + planDateValue(new Date().toISOString()) + ".csv";
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
  toast("已导出 " + tasks.length + " 个任务");
}

/* --------------------------------------------------------------- 事件绑定 */
function planBind() {
  if (planState.bound) return;
  planState.bound = true;

  document.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-plan-action]");
    if (chip) {
      const action = chip.dataset.planAction;
      if (action === "analyze") planAnalyze("");
      if (action === "import") planOpenImport();
      return;
    }
    if (event.target.closest("[data-plan-adjust-close]")) {
      planState.adjustOpen = false;
      planRenderAdjust();
      return;
    }
    const adjust = event.target.closest("[data-plan-adjust]");
    if (adjust) {
      const action = adjust.dataset.planAdjust;
      if (action === "apply") planAdjustApply();
      if (action === "iterate") planAdjustIterate();
      if (action === "commit") planAdjustCommit();
      return;
    }
    const act = event.target.closest("[data-plan-act]");
    if (!act) return;
    const action = act.dataset.planAct;
    if (action === "save") planSave({ loud: true });
    if (action === "publish") planPublish();
    if (action === "cancel") planCancel();
    if (action === "add") {
      planApplyRefs(planReadTasks({ keepEmpty: true }));
      const next = planState.tasks.length + 1;
      let key = `T${next}`;
      while (planState.byKey[key]) key = `${key}_`;
      planState.tasks.push({
        key,
        title: "",
        description: "",
        estimated_hours: 4,
        due_at: null,
        depends_on: [],
        acceptance_checks: [],
        required_skills: [],
        owner_id: null,
      });
      planState.byKey[key] = planState.tasks[planState.tasks.length - 1];
      planRender();
      const row = document.querySelector(`#plan-proposal .proposal-row[data-key="${key}"] .proposal-title`);
      if (row) row.focus();
    }
    if (action === "drop") {
      const key = act.dataset.key;
      planApplyRefs(planReadTasks().filter((task) => String(task.key) !== key));
      planRender();
    }
  });

  const form = planEl("plan-import-form");
  if (form) {
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const area = planEl("plan-import-text");
      planImportText(area ? area.value : "");
    });
  }
  const cancel = planEl("plan-import-cancel");
  if (cancel) {
    cancel.addEventListener("click", () => {
      planState.openImport = false;
      planRenderImport();
    });
  }
}

planBind();

window.planUI = {
  load: planLoad,
  render: planRender,
  draft: planDraft,
  taskCount: planTaskCount,
  analyze: planAnalyze,
  autoPlan,
  openImport: planOpenImport,
  importText: planImportText,
  toggleAdjust: planToggleAdjust,
  exportCsv: planExportCsv,
  openEdit: planOpenEdit,
};

/* ---------------------------------------------------------------- 单条任务编辑
 * 计划发布后改一条任务不必再整份替换：这里直接调 /api/projects/{id}/tasks 与
 * /api/tasks/{id}/plan，是组长的人工改动，立即生效并写一条对账事件。
 */
function planMembers() {
  const members = state.leader?.members || state.bootstrap?.members || [];
  return members.filter((member) => member && member.id);
}

function planEditDialog() {
  return planEl("task-edit-dialog");
}

function planOpenEdit(taskId) {
  const task = taskId ? (state.leader?.tasks || []).find((item) => item.id === taskId) : null;
  planState.editId = task ? task.id : "";
  const dialog = planEditDialog();
  if (!dialog) return;
  planEl("task-edit-eyebrow").textContent = task
    ? "EDIT TASK · " + (task.manifest_key || task.id)
    : "NEW TASK";
  planEl("task-edit-heading").textContent = task ? "调整这条任务" : "在计划里加一条任务";
  planEl("task-edit-title").value = task?.title || "";
  planEl("task-edit-due").value = task ? planDateValue(task.due_at) : "";
  planEl("task-edit-hours").value = task?.estimated_hours || 4;
  planEl("task-edit-deps").value = (task?.dependencies || []).join(", ");
  planEl("task-edit-checks").value = (task?.acceptance_criteria || []).join("；");
  planEl("task-edit-desc").value = task?.description || "";
  const owner = planEl("task-edit-owner");
  const current = task?.owner_id || "";
  owner.innerHTML =
    '<option value="">未分配</option>' +
    planMembers()
      .map(
        (member) =>
          '<option value="' + esc(member.id) + '"' + (member.id === current ? " selected" : "") + ">" +
          esc(member.name) + (member.role === "leader" ? "（组长）" : "") +
          "</option>"
      )
      .join("");
  planEl("task-edit-delete").hidden = !task;
  planEl("task-edit-status").textContent = "";
  planEl("task-edit-status").className = "settings-status";
  dialog.showModal();
  planEl("task-edit-title").focus();
}

function planEditPayload() {
  return {
    title: planEl("task-edit-title").value.trim(),
    due_at: planDueAt(planEl("task-edit-due").value),
    estimated_hours: planHours(planEl("task-edit-hours").value),
    owner_id: planEl("task-edit-owner").value || null,
    depends_on: planEl("task-edit-deps")
      .value.split(/[,，\s]+/)
      .map((item) => item.trim())
      .filter(Boolean),
    acceptance_checks: planEl("task-edit-checks").value.trim(),
    description: planEl("task-edit-desc").value.trim(),
  };
}

function planStatus(text, ok) {
  const el = planEl("task-edit-status");
  if (!el) return;
  el.textContent = text;
  el.className = "settings-status" + (ok === true ? " is-ok" : ok === false ? " is-error" : "");
}

function planLeaderId() {
  return (state.bootstrap?.members || []).find((member) => member.role === "leader")?.id || "";
}

async function planSubmitEdit() {
  const payload = planEditPayload();
  if (!payload.title) {
    planStatus("任务名称不能为空。", false);
    return;
  }
  const leader = planLeaderId();
  if (!leader) {
    planStatus("找不到组长身份，无法保存。", false);
    return;
  }
  const editing = Boolean(planState.editId);
  planState.busy = true;
  planEl("task-edit-save").disabled = true;
  try {
    if (editing) {
      await api("/api/tasks/" + planState.editId + "/plan", {
        method: "PATCH",
        body: JSON.stringify({ member_id: leader, ...payload }),
      });
    } else {
      await api("/api/projects/" + state.projectId + "/tasks", {
        method: "POST",
        body: JSON.stringify({ member_id: leader, ...payload }),
      });
    }
    planEditDialog().close();
    toast(editing ? "任务已更新，改动已写进计划。" : "任务已加入计划。");
    await refreshCurrentView();
  } catch (error) {
    planStatus(error.message || "保存失败。", false);
  } finally {
    planState.busy = false;
    planEl("task-edit-save").disabled = false;
  }
}

async function planDropTask() {
  const task = (state.leader?.tasks || []).find((item) => item.id === planState.editId);
  if (!task) return;
  if (!window.confirm("删除「" + task.title + "」？这条任务会从计划里移除。")) return;
  const leader = planLeaderId();
  if (!leader) return;
  planState.busy = true;
  try {
    await api("/api/tasks/" + task.id + "/plan?member_id=" + encodeURIComponent(leader), {
      method: "DELETE",
    });
    planEditDialog().close();
    toast("任务已从计划里移除。");
    await refreshCurrentView();
  } catch (error) {
    planStatus(error.message || "删除失败。", false);
  } finally {
    planState.busy = false;
  }
}

function planBindEdit() {
  planEl("plan-add-task")?.addEventListener("click", () => planOpenEdit(null));
  planEl("task-edit-close")?.addEventListener("click", () => planEditDialog()?.close());
  planEl("task-edit-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    planSubmitEdit();
  });
  planEl("task-edit-delete")?.addEventListener("click", planDropTask);
  document.addEventListener("click", (event) => {
    const trigger = event.target.closest("[data-task-edit]");
    if (!trigger) return;
    planOpenEdit(trigger.dataset.taskEdit);
  });
}


planBindEdit();


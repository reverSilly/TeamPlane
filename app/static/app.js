const state = {
  bootstrap: null,
  projectId: null,
  leader: null,
  member: null,
  selectedMemberId: null,
  view: "leader",
  // 当前身份：组长端 / 成员端。公共空间是两个身份共用的页面，
  // 所以角色不能只由 view 推出来，得单独记一份。
  role: "leader",
  busy: false,
};

const TASK_LABELS = {
  proposed: "待确认",
  assigned: "已分配",
  in_progress: "进行中",
  evidence_received: "待验收",
  needs_revision: "需修订",
  accepted: "已验收",
  blocked: "受阻",
};

const EVIDENCE_LABELS = {
  missing: "尚未提交",
  received: "已收到，未读",
  reviewed: "已有审读意见",
  manual_review_required: "待人工审读",
  accepted: "已确认",
  revise_requested: "已退回修改",
  blocked: "已阻塞",
};

const VERDICT_LABELS = {
  met: "能看到证据",
  partial: "部分看到",
  not_met: "没看到",
  unclear: "证据不足",
  not_applicable: "本次作品不适用",
};

const UI_TERMS = {
  checker:"作品审阅助手",
  blocked: "任务受阻", overdue: "已过截止时间", no_evidence: "尚无提交",
  evidence_unclear: "交付说明待补充", contract_mismatch: "接口字段不一致",
  upstream_block: "上游依赖受阻", workload: "工作量提醒", scope_drift: "任务范围变化",
  other: "其他提醒", critical: "紧急", high: "高风险", watch: "需关注", info: "提示",
  member_note: "成员说明", checker_recommendation: "审读建议", checker_state: "审读状态",
  checker_summary: "审读摘要", blocked_by: "依赖的待验收任务", need_more_info: "需补充信息",
  revise: "建议修订", due: "截止时间", ...TASK_LABELS,
};

function readable(value) {
  return String(value ?? "").replace(/事实[：:]/g,"问题：").replace(/\bchecker\b/gi,"作品审阅助手").replace(/[A-Za-z_][A-Za-z_0-9]*/g, word =>
    Object.hasOwn(UI_TERMS, word) ? UI_TERMS[word] : word);
}

function renderReviews(evidence) {
  if (!evidence) return "";
  const reviews = evidence.reviews || [];
  const report = evidence.report
    ? `<div class="audit-report">${esc(readable(evidence.report)).replace(/\n/g, "<br>")}</div>`
    : "";
  const rows = reviews
    .map(
      (review) =>
        `<div class="audit-check ${esc(review.verdict)}">
          <strong>${esc(review.criterion)}</strong>
          <span class="verdict">${esc(VERDICT_LABELS[review.verdict] || review.verdict)}</span>
          <div>${esc(readable(review.comment))}</div>
          ${review.quote ? `<blockquote>${esc(review.quote)}</blockquote>` : ""}
        </div>`
    )
    .join("");
  return `${report}${rows ? `<div class="audit-checks">${rows}</div>` : ""}`;
}

const PROJECT_LABELS = {
  draft: "草稿",
  manifest_ready: "待批准",
  active: "执行中",
  at_risk: "风险中",
  delivering: "交付中",
  complete: "已完成",
};

const EVENT_LABELS = {
  "handoff.checked": "成员已回填交接结果",
  "project.seeded": "演示项目已加载",
  "manifest.compiled": "任务计划已生成",
  "manifest.approved": "任务计划已批准",
  "assignment.proposed": "分工方案已生成",
  "assignment.approved": "分工已下发",
  "artifact.received": "收到新作品",
  "evidence.reported": "审读报告已生成",
  "risk.detected": "发现风险",
  "risk.resolved": "风险已解除",
  "intervention.created": "已生成沟通动作",
  "replan.proposed": "重规划建议",
  "replan.decided": "重规划已决定",
  "blocker.reported": "成员请求协助",
  "blocker.progress": "协助有新进展",
  "blocker.resolved": "成员确认卡点已解决",
  "task.accepted": "任务已验收",
  "workflow.completed": "项目检查完成",
  "workflow.failed": "项目检查失败",
  "member.joined": "成员加入",
  "assignment.edited": "分工已调整",
  "plan.task_renumbered": "已修复重复的任务编号",
  "project.created": "项目已创建",
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function fmtDate(value) {
  if (!value) return "未设置";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    // 设置中心里选的时区；没取到设置就让浏览器自己决定。
    timeZone: window.tpSettings?.display_timezone || undefined,
  }).format(date);
}

function initials(name) {
  return String(name || "?").slice(-1);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const text = await response.text();
  let payload = null;
  try {
    payload = text ? JSON.parse(text) : null;
  } catch {
    payload = text;
  }
  if (!response.ok) {
    throw new Error(payload?.detail || payload || `请求失败 (${response.status})`);
  }
  return payload;
}

function toast(message) {
  const el = $("#toast");
  el.textContent = message;
  el.classList.add("show");
  window.clearTimeout(toast._timer);
  toast._timer = window.setTimeout(() => el.classList.remove("show"), 2600);
}

function setBusy(busy, text = "运行中…") {
  state.busy = busy;
  const button = $("#run-cycle");
  button.disabled = busy;
  button.innerHTML = busy
    ? `<span class="button-dot"></span>${esc(text)}`
    : '<span class="button-dot"></span>检查项目进展';
}

function renderProjectList() {
  const list = $("#project-list");
  if (!list) return;
  const projects = state.bootstrap?.projects || [];
  if (!projects.length) {
    list.innerHTML = '<p class="rail-empty">还没有项目，点「+ 新建」创建第一个。</p>';
    return;
  }
  list.innerHTML = projects
    .map(
      (project) => `<button class="project-item ${project.id === state.projectId ? "is-active" : ""}" type="button" data-project="${esc(project.id)}">
        <strong>${esc(project.title)}</strong>
        <span class="p-status">${esc(PROJECT_LABELS[project.status] || project.status || "")}</span>
      </button>`
    )
    .join("");
}

const PROJECT_KEY = "teamplane.project";
const OWNER_KEY = "teamplane.owner";

function rememberProject(projectId) {
  try {
    if (projectId) window.localStorage.setItem(PROJECT_KEY, projectId);
    else window.localStorage.removeItem(PROJECT_KEY);
  } catch (error) { /* 隐私模式下写不了本地存储，不影响主流程 */ }
}

function lastProject() {
  try { return window.localStorage.getItem(PROJECT_KEY) || ""; } catch (error) { return ""; }
}

function switchProject(projectId, options = {}) {
  if (!projectId || projectId === state.projectId) return;
  rememberProject(projectId);
  const url = new URL(window.location.href);
  url.searchParams.set("project", projectId);
  url.searchParams.delete("member");
  // 新建项目后直接让 Agent 把说明拆成草稿，用户不用再找按钮。
  if (options.created) url.searchParams.set("view", "leader");
  if (options.autoplan) url.searchParams.set("autoplan", "1");
  else url.searchParams.delete("autoplan");
  window.location.href = url.toString();
}

async function createProject(event) {
  event.preventDefault();
  const form = event.target;
  const button = form.querySelector('[type="submit"]');
  button.disabled = true;
  button.textContent = "创建中…";
  try {
    const title = $("#project-create-title").value.trim();
    if (!title) throw new Error("请填写项目名称");
    const brief = $("#project-create-brief").value.trim();
    if (brief.length < 8) throw new Error("请把要交付什么、谁验收写清楚（至少 8 个字），Agent 要靠它拆任务");
    const deadlineInput = $("#project-create-deadline").value;
    const deadline = deadlineInput
      ? new Date(`${deadlineInput}T23:59:00`).toISOString()
      : new Date(Date.now() + 14 * 864e5).toISOString();
    const ownerName = ($("#project-create-owner")?.value || "").trim();
    if (ownerName) {
      try {
        localStorage.setItem(OWNER_KEY, ownerName);
      } catch (error) {
        /* 隐身模式写入失败不影响创建 */
      }
    }
    const project = await api("/api/projects", {
      method: "POST",
      body: JSON.stringify({
        title,
        brief,
        course: $("#project-create-course").value.trim() || "未命名课程",
        deadline,
        owner_name: ownerName,
      }),
    });
    switchProject(project.id, { created: true, autoplan: $("#project-autoplan").checked });
  } catch (error) {
    toast(error.message);
    button.disabled = false;
    button.textContent = "创建项目";
  }
}

async function init() {
  try {
    const params = new URLSearchParams(window.location.search);
    // 地址栏没带项目时回到上次工作的项目：裸访问不应该被一个新草稿接管。
    const requestedProject = params.get("project") || lastProject();
    state.bootstrap = await api(
      requestedProject ? `/api/bootstrap?project_id=${encodeURIComponent(requestedProject)}` : "/api/bootstrap"
    );
    bindProjectControls();
    if (!state.bootstrap.project_id) {
      document.body.classList.add("no-project");
      $("#empty-project").hidden = false;
      renderProjectList();
      dockInitIfReady();
      return;
    }
    state.projectId = state.bootstrap.project_id;
    rememberProject(state.projectId);
    state.selectedMemberId =
      state.bootstrap.members.find((member) => member.id === params.get("member"))?.id ||
      state.bootstrap.members.find((member) => member.role !== "leader")?.id ||
      state.bootstrap.members[0]?.id;
    $("#download-link").href = `/api/projects/${state.projectId}/delivery.zip`;
    const requested = params.get("view");
    state.view = ["member", ...EXTRA_VIEWS].includes(requested) ? requested : "leader";
    renderProjectList();
    renderMemberSelect();
    rememberView();
    bindEvents();
    syncRoleChrome();
    dockInitIfReady();
    window.dock?.syncView(state.view);
    if (state.view === "leader") {
      await loadLeader();
    } else {
      await switchView(state.view);
    }
  } catch (error) {
    toast(error.message);
  }
}

function dockInitIfReady() {
  window.dock?.init();
}

function bindEvents() {
  bindChat();
  bindReview();
  $("#assignment-review").addEventListener("change", async event => {
    const select = event.target.closest("select[data-assignee]");
    if (!select) return;
    const controls = $$("#assignment-review select, #plan-toolbar button");
    controls.forEach(control => control.disabled = true);
    try {
      const task = await api(`/api/projects/${state.projectId}/assignments/${select.dataset.assignee}`, {
        method: "PATCH", body: JSON.stringify({owner_id: select.value || null})
      });
      const card = state.dashboard.tasks.find(item => item.id === task.id);
      card.proposed_owner_id = task.proposed_owner_id;
      toast("候选负责人已保存");
    } catch (err) {
      toast(err.message);
    } finally {
      renderPlanToolbar(state.dashboard);
    }
  });
  $$(".view-tab").forEach((tab) => {
    tab.addEventListener("click", () => switchView(tab.dataset.view));
  });
  $$(".role-option").forEach((button) => {
    button.addEventListener("click", () => switchRole(button.dataset.role));
  });
  $$("[data-dock-jump]").forEach((button) => {
    button.addEventListener("click", () => {
      if ($("#dock")?.classList.contains("dock-collapsed")) $("#dock-toggle")?.click();
      window.dock?.activate(button.dataset.dockJump);
    });
  });
  $("#member-submit")?.addEventListener("click", openMemberSubmit);
  $("#task-detail-close")?.addEventListener("click", () => $("#task-detail-dialog")?.close());
  document.addEventListener("click", (event) => {
    const row = event.target.closest("[data-task-open]");
    if (!row || event.target.closest("button, a, input, select, summary")) return;
    openTaskDetail(row.dataset.taskOpen);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    const row = event.target.closest?.("[data-task-open]");
    if (!row) return;
    event.preventDefault();
    openTaskDetail(row.dataset.taskOpen);
  });
  $("#run-cycle").addEventListener("click", () => runCycle());
  $("#leader-copilot-form").addEventListener("submit", (event) => {
    event.preventDefault();
    askCopilot("leader");
  });
  $("#member-copilot-form").addEventListener("submit", (event) => {
    event.preventDefault();
    askCopilot("member");
  });
  $("#member-select").addEventListener("change", async (event) => {
    state.selectedMemberId = event.target.value;
    rememberView();
    resetConversation();
    await loadMember();
  });

  document.addEventListener("submit", async (event) => {
    const form = event.target.closest("form.handoff-check");
    if (!form) return;
    event.preventDefault();
    const button = event.submitter || form.querySelector('[type="submit"]');
    button.disabled = true;
    const values = new FormData(form);
    try {
      await api(`/api/tasks/${form.dataset.target}/handoffs/${form.dataset.artifact}/check`, {
        method: "POST",
        body: JSON.stringify({member_id: state.selectedMemberId, outcome: values.get("outcome"),
          note: values.get("note"), unblock: values.has("unblock"), request_id: form.dataset.request})
      });
      toast("验证结果已记录");
      await refreshCurrentView();
    } catch (err) { toast(err.message); }
    finally { button.disabled = false; }
  });
  document.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-action]");
    if (!button) return;
    const action = button.dataset.action;
    if (action === "download-sample") {
      const h = state.member?.handoffs.find(entry => entry.artifact_id === button.dataset.artifact);
      if (!h || h.sample == null) return;
      const url = URL.createObjectURL(new Blob([h.sample], {type: "application/octet-stream"}));
      const link = document.createElement("a");
      link.href = url;
      link.download = h.filename;
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } else if (action === "submit-artifact") {
      openArtifact(button.dataset.taskId, button.dataset.memberId);
    } else if (action === "report-blocker") {
      openBlocker(button.dataset.taskId, button.dataset.memberId);
    } else if (action === "accept-task") {
      await decideTask(button, "accept");
    } else if (action === "revise-task") {
      await decideTask(button, "revise");
    } else if (action === "decide-replan") {
      await decideReplan(button.dataset.replanId, button.dataset.accepted === "true");
    } else if (action === "make-leader") {
      await makeLeader(button.dataset.member, button.dataset.name);
    } else if (action.startsWith("plan-")) {
      await runPlanStep(action.slice(5));
    }
  });

  $("#artifact-file").onchange = e => {
    const file = e.target.files[0];
    $("#artifact-content").disabled = !!file;
    if (file) $("#artifact-filename").value = file.name;
    $("#artifact-filename").readOnly = !!file;
  };
  $("#artifact-close").addEventListener("click", () => $("#artifact-dialog").close());
  $("#artifact-cancel").addEventListener("click", () => $("#artifact-dialog").close());
  $("#artifact-form").addEventListener("submit", submitArtifact);
  $("#blocker-close").addEventListener("click", () => $("#blocker-dialog").close());
  $("#blocker-cancel").addEventListener("click", () => $("#blocker-dialog").close());
  $("#blocker-form").addEventListener("submit", submitBlocker);

  $("#rail-profile")?.addEventListener("click", () => switchView("people"));
  $("#rail-settings")?.addEventListener("click", () => switchView("settings"));
}

function bindProjectControls() {
  $("#start-first").onclick = () => {
    $("#project-create-form").classList.remove("is-hidden");
    $("#project-create-title").focus();
  };
  // 左侧边栏：项目列表 / 新建项目
  $("#rail-new-project")?.addEventListener("click", () => {
    const form = $("#project-create-form");
    form.classList.toggle("is-hidden");
    // 创建者就是组长，名字记住一次，下次建项目不用重复填。
    try {
      const saved = localStorage.getItem(OWNER_KEY);
      const owner = $("#project-create-owner");
      if (saved && owner && !owner.value) owner.value = saved;
    } catch (error) {
      /* 隐身模式读不到 localStorage 就算了 */
    }
    $("#project-create-title")?.focus();
  });
  $("#project-create-cancel")?.addEventListener("click", () => {
    $("#project-create-form").classList.add("is-hidden");
  });
  $("#project-create-form")?.addEventListener("submit", createProject);
  $("#project-list")?.addEventListener("click", (event) => {
    const item = event.target.closest("[data-project]");
    if (item) switchProject(item.dataset.project);
  });
  $(".brand")?.addEventListener("click", (event) => {
    event.preventDefault();
    const url = new URL(window.location.href);
    url.search = state.projectId ? `?project=${encodeURIComponent(state.projectId)}` : "";
    window.location.href = url.toString();
  });
  bindProjectForms();
}

function bindProjectForms() {
  const memberDialog = $("#member-dialog");
  const editDialog = $("#project-edit-dialog");
  $$("[data-open-member]").forEach(button => button.onclick = () => {
    $("#member-form").reset();
    memberDialog.querySelector('[role="status"]').hidden = true;
    memberDialog.showModal();
  });
  $("#edit-project").onclick = async () => {
    try {
      const project = await api("/api/projects/" + state.projectId);
      const fields = $("#project-edit-form").elements;
      for (const key of ["title", "course", "brief"]) fields.namedItem(key).value = project[key] || "";
      editDialog.querySelector('[role="status"]').hidden = true;
      editDialog.showModal();
    } catch (err) { toast(err.message); }
  };
  $$("[data-dismiss]").forEach(button => button.onclick = () => button.closest("dialog").close());
  for (const form of [$("#member-form"), $("#project-edit-form")]) {
    form.onsubmit = async event => {
      event.preventDefault();
      const save = form.querySelector('[type="submit"]');
      if (save.disabled) return;
      save.disabled = true;
      const data = new FormData(form);
      const base = "/api/projects/" + state.projectId;
      const adding = form.id === "member-form";
      try {
        if (adding) {
          const added = await api(base + "/members", {method: "POST", body: JSON.stringify({
            name: data.get("name").trim(), skills: data.get("skills").split(/[，,、；;]/).map(s => s.trim()).filter(Boolean),
            available_hours: Number(data.get("hours"))
          })});
          state.bootstrap.members.push(added);
          renderMemberSelect();
        } else {
          const updated = await api(base, {method: "PATCH", body: JSON.stringify({
            ...Object.fromEntries(data), member_id: planLeaderId()
          })});
          const entry = state.bootstrap.projects.find(item => item.id === updated.id);
          if (entry) entry.title = updated.title;
          $("#project-title").textContent = updated.title;
          state.heroLoadedFor = null;
          renderProjectList();
        }
        form.closest("dialog").close();
        toast(adding ? "组员已加入，可在分工时选择" : "项目信息已保存");
        await refreshCurrentView();
      } catch (err) {
        const info = form.querySelector('[role="status"]');
        info.hidden = false;
        info.textContent = err.message;
        toast(err.message);
      } finally { save.disabled = false; }
    };
  }
}

function rememberView() {
  const url = new URL(window.location.href);
  url.searchParams.set("view", state.view);
  if (state.projectId) url.searchParams.set("project", state.projectId);
  if (state.selectedMemberId) url.searchParams.set("member", state.selectedMemberId);
  history.replaceState(null, "", url);
}

const EXTRA_VIEWS = ["community", "profiles", "settings", "people"];

/* 组长端 / 成员端：同一套页面，两种身份视角，顶部一键切换。
 * compiler / profiles 是组长端的子页面，成员端只有「我的任务」这一页。 */
function roleOf(view) {
  if (view === "member" || view === "leader") return view;
  return state.role || "leader";
}

function syncRoleChrome() {
  const role = roleOf(state.view);
  document.body.dataset.role = role;
  $$(".role-option").forEach((button) => {
    const active = button.dataset.role === role;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-selected", active ? "true" : "false");
  });
  $$(".rail-nav-group").forEach((group) => {
    group.classList.toggle("is-hidden", group.dataset.side !== role);
  });
  const label = $("#rail-nav-label");
  if (label) label.textContent = role === "member" ? "MEMBER SIDE" : "LEADER SIDE";
  const hint = $("#role-hint");
  if (hint) hint.textContent = role === "member" ? "你就是这名成员" : "组长视角 · 可切成员端";
  $("#run-cycle").hidden = role !== "leader";
  $("#download-link").hidden = false;
  const submit = $("#member-submit");
  if (submit) submit.hidden = role !== "member";
}

async function switchRole(role) {
  if (role === "member") {
    if (!state.selectedMemberId && state.bootstrap?.members?.length) {
      const mine = state.bootstrap.members.find((m) => m.role !== "leader") || state.bootstrap.members[0];
      state.selectedMemberId = mine.id;
    }
    if (!state.selectedMemberId) {
      toast("这个项目还没有成员，先去组长端批准分工。");
      return;
    }
    await switchView("member");
    return;
  }
  await switchView("leader");
}

async function switchView(view) {
  state.view = view;
  if (view === "leader" || view === "member") state.role = view;
  rememberView();
  // 对话面板固定在右侧工作台，按身份切换：切页面不换助手，也不清空对话。
  resetConversation();
  $$(".view-tab").forEach((tab) => tab.classList.toggle("is-active", tab.dataset.view === view));
  syncRoleChrome();
  $("#leader-view").classList.toggle("is-hidden", view !== "leader");
  $("#member-view").classList.toggle("is-hidden", view !== "member");
  window.workbench?.syncExtraViews(view);
  window.dock?.syncView(view);
  if (view === "leader") {
    await loadLeader();
  } else if (view === "member") {
    await loadMember();
  } else {
    await ensureHero();
    await window.workbench?.enter(view);
  }
}

// 非组长视图（工作台/编译器/画像）没有自己的项目概览，进入时补一次顶部信息，
// 否则深链接直接打开会一直停在「正在加载项目…」。
async function ensureHero() {
  if (state.heroLoadedFor === state.projectId) return;
  const data = await api(`/api/projects/${state.projectId}/dashboard`);
  renderHeader(data);
  state.heroLoadedFor = state.projectId;
}

function renderSubmissions(items) {
  const host = $("#leader-submissions");
  if (!host) return;
  const rows = Array.isArray(items) ? items : [];
  if (!rows.length) {
    host.innerHTML = "";
    return;
  }
  host.innerHTML = `
    <div class="submission-head">
      <span>待审作品</span>
      <span class="count-badge">${rows.length}</span>
    </div>
    ${rows.map((item) => `
      <article class="submission-card">
        <div class="submission-main">
          <strong>${esc(item.manifest_key || item.task_id)} · ${esc(item.task_title || "")}</strong>
          <span>${esc(item.member_name || "")} 提交 ${esc(item.filename || "")} · v${esc(item.version || 1)} · ${esc(fmtDate(item.created_at))}</span>
        </div>
        <button type="button" class="button subtle tiny" data-review-open="${esc(item.task_id)}" data-artifact-id="${esc(item.artifact_id)}">去审阅</button>
      </article>`).join("")}
  `;
}

async function loadLeader() {
  const data = await api(`/api/projects/${state.projectId}/dashboard`);
  if (state.view !== "leader") return;
  state.leader = data;
  state.heroLoadedFor = state.projectId;
  renderHeader(data);
  showReasons(data.risks.map(r=>({task:"",kind:r.kind,summary:r.summary})));
  state.dashboard = data;
  renderPlanToolbar(data);
  await window.planUI?.load(state.projectId);
  await window.planUI?.autoPlan?.();
  renderDag(data);
  const handoffs = data.handoffs || [];
  const related = new Map(handoffs.map(h => [h, []]));
  const remaining = [];
  for (const risk of data.risks) {
    const matches = handoffs.filter(h =>
      (risk.task_id === h.source_id && risk.kind === "contract_mismatch") ||
      (risk.task_id === h.target_id && ["blocked", "upstream_block", "contract_mismatch"].includes(risk.kind))
    );
    if (matches.length === 1) related.get(matches[0]).push(risk);
    else remaining.push(risk);
  }
  renderSubmissions(data.submissions || []);
  $("#leader-help").innerHTML = leaderHelp(data.tasks);
  $("#leader-handoffs").innerHTML = handoffs.map(h => renderHandoffs([h], [], related.get(h))).join("");
  renderRisks({...data, risks: remaining});
  renderMembers(data);
  renderEvents(data);
  renderReplans(data);
  setupRoom();
  await loadConversation();
}

async function loadMember() {
  if (!state.selectedMemberId) {
    const out = $("#member-copilot-output");
    if (out) out.innerHTML = '<div class="bubble assistant">这个项目还没有成员，先在「组长工作台」跑一次编译并批准分工。</div>';
    return;
  }
  const memberId = state.selectedMemberId;
  const data = await api(
    `/api/projects/${state.projectId}/members/${state.selectedMemberId}/workspace`
  );
  if (memberId !== state.selectedMemberId || state.view !== "member") return;
  state.member = data;
  renderMemberHeader(data.project, data.phase);
  showReasons(data.risk_reasons);
  renderMemberSelect();
  renderMember(data);
  setupRoom();
  await loadConversation();
}

function renderMemberHeader(project, phase) {
  $("#project-title").textContent = project.title;
  $("#project-sub").textContent = project.course || "以可审阅作品替代口头进度，把沟通摩擦交给系统。";
  const status = $("#project-status");
  status.textContent = PROJECT_LABELS[project.status] || project.status;
  status.className = `status-pill ${project.status === "at_risk" ? "at_risk" : ""}`;
  $("#project-deadline").textContent = fmtDate(project.deadline);
  $("#risk-meta-label").textContent = "数据范围";
  $("#risk-count").textContent = "我的任务与交接";
  if (phase) {
    $("#phase-label").textContent =
      `${phase.label} · ${phase.milestone}`;
  }
}

function renderHeader(data) {
  const project = data.project;
  $("#project-title").textContent = project.title;
  $("#project-sub").textContent =
    project.course || "以可审阅作品替代口头进度，把沟通摩擦交给系统。";
  const status = $("#project-status");
  status.textContent = PROJECT_LABELS[project.status] || project.status;
  status.className = `status-pill ${project.status === "at_risk" ? "at_risk" : ""}`;
  $("#project-deadline").textContent = fmtDate(project.deadline);
  $("#risk-meta-label").textContent = "未关闭风险记录";
  $("#risk-count").textContent = data.counts.open_risks;
  if (data.phase) {
    $("#phase-label").textContent =
      `${data.phase.label.split("（")[0]} · 剩 ${data.phase.days_left} 天`;
    $("#phase-label").title = data.phase.stance;
  }
  $("#pending-count").textContent = (data.handoffs || []).length + " 项交接";
  $("#decision-count").textContent = data.pending_replans + " 项方案待决定";
  $("#task-summary").textContent = `共 ${data.counts.tasks} 项 · 已验收 ${data.counts.accepted} 项`;
}

const PLAN_LABELS = {
  approve: "批准任务计划",
  assign: "按画像分配负责人",
  "approve-assign": "确认分工",
  run: "检查项目进展",
  import: "手动导入计划",
  adjust: "快速改派",
  export: "导出计划",
};

function renderAssignmentReview(tasks, members, visible) {
  const panel = $("#assignment-review");
  panel.hidden = !visible;
  if (!visible) { panel.replaceChildren(); return; }
  const rows = orderedTasks(tasks).map(task => {
    const selected = task.proposed_owner_id || task.owner_id;
    const options = members.filter(member => member.role !== "observer").map(member =>
      `<option value="${esc(member.id)}" ${member.id === selected ? "selected" : ""}>${esc(member.name)}</option>`).join("");
    return `<label><span><small>${esc(task.manifest_key)}</small> ${esc(task.title)}</span>
      <select data-assignee="${esc(task.id)}"><option value="">请选择负责人</option>${options}</select></label>`;
  });
  panel.innerHTML = "<h3>分配任务负责人</h3>" + rows.join("");
}

function renderPlanToolbar(data) {
  const bar = $("#plan-toolbar");
  if (!bar) return;
  const project = data.project || {};
  const tasks = data.tasks || [];
  const draft = window.planUI?.draft?.() || null;
  const draftCount = window.planUI?.taskCount?.() || 0;
  const planReady = Boolean(project.manifest_approved_at);
  const assignReady = Boolean(project.assignment_approved_at);
  const proposed = tasks.filter(task => task.proposed_owner_id || task.owner_id).length;
  renderAssignmentReview(tasks, data.members || [], tasks.length > 0 && planReady && !assignReady && !draft);
  let hint = "";
  let steps = [];
  if (draft) {
    hint = `有一份待发布的计划草稿（${draftCount} 个任务）：在下方直接改，按「发布计划」才真正改写任务板。`;
    steps = tasks.length ? ["run", "import"] : ["import"];
  } else if (!tasks.length) {
    hint = "先添加组员，再生成计划草稿或导入已有计划。";
    steps = ["import"];
  } else if (!planReady) {
    hint = `已拆出 ${tasks.length} 个任务，确认无误后批准，任务图才正式生效。`;
    steps = ["approve", "import"];
  } else if (!assignReady) {
    hint = `已选负责人 ${proposed} / ${tasks.length}。可逐项选择，或按画像推荐；核对后点「确认分工」。`;
    steps = proposed === tasks.length ? ["approve-assign", "assign", "import"] : ["assign", "import"];
  } else {
    hint = "计划与分工都已生效，接下来收证据、逐条验收。";
    steps = ["run", "import"];
  }
  if (tasks.length) {
    steps = steps.filter((step) => step !== "import").concat(["export", "adjust", "import"]);
  }
  bar.innerHTML =
    `<span class="plan-hint">${esc(hint)}</span><span class="plan-steps">` +
    steps
      .map(
        (step) =>
          `<button type="button" class="button subtle tiny" data-action="plan-${step}">${esc(
            PLAN_LABELS[step]
          )}</button>`
      )
      .join("") +
    "</span>";
}

async function makeLeader(memberId, name) {
  if (!state.projectId || !memberId) return;
  if (!window.confirm(`把组长身份交给「${name || "该成员"}」？原组长会降为成员。`)) return;
  try {
    const result = await api(`/api/projects/${state.projectId}/leader`, {
      method: "POST",
      body: JSON.stringify({ member_id: memberId }),
    });
    state.leader = result.leader;
    state.selectedMemberId = result.leader?.id || state.selectedMemberId;
    toast(`组长已交给 ${name || result.leader?.name || "该成员"}`);
    await refreshCurrentView();
    if (state.view === "member" || state.view === "leader") resetConversation();
  } catch (error) {
    toast(error.message);
  }
}

const PLAN_STEPS = {
  compile: {
    path: "compile",
    done: (result) => `已拆出 ${(result.tasks || []).length} 个任务`,
  },
  approve: { path: "approve-manifest", done: () => "任务计划已批准" },
  assign: {
    path: "assign",
    done: (result) => `已生成 ${(result.assignments || []).length} 条分工建议`,
  },
  "approve-assign": { path: "approve-assignments", done: () => "分工已确认" },
};

async function runPlanStep(step) {
  if (step === "run") {
    await runCycle();
    return;
  }
  if (step === "import") {
    await window.planUI?.openImport?.();
    return;
  }
  if (step === "export") {
    window.planUI?.exportCsv?.();
    return;
  }
  if (step === "adjust") {
    await window.planUI?.toggleAdjust?.();
    return;
  }
  const meta = PLAN_STEPS[step];
  if (!meta || state.busy) return;
  const button = document.querySelector(`[data-action="plan-${step}"]`);
  if (button) button.disabled = true;
  try {
    const result = await api(`/api/projects/${state.projectId}/${meta.path}`, { method: "POST" });
    toast(meta.done(result));
    await refreshCurrentView();
  } catch (err) {
    toast(err.message);
  } finally {
    if (button) button.disabled = false;
  }
}

const TASK_PROGRESS = {
  proposed: { pct: 10, hint: "方案已生成，尚未排期" },
  assigned: { pct: 25, hint: "已分配，等待提交作品" },
  in_progress: { pct: 45, hint: "负责人推进中" },
  blocked: { pct: 30, hint: "被卡点阻断" },
  evidence_received: { pct: 78, hint: "已交作品，等待审读" },
  needs_revision: { pct: 55, hint: "审读要求修改" },
  accepted: { pct: 100, hint: "证据已验收" },
};

function orderedTasks(tasks) {
  const byKey = new Map(tasks.map((task) => [task.manifest_key, task]));
  const depthCache = new Map();
  const visiting = new Set();

  function depth(task) {
    if (depthCache.has(task.id)) return depthCache.get(task.id);
    if (visiting.has(task.id)) return 0;
    visiting.add(task.id);
    const dependencies = (task.dependencies || [])
      .map((key) => byKey.get(key))
      .filter(Boolean);
    const value = dependencies.length
      ? Math.max(...dependencies.map((dependency) => depth(dependency) + 1))
      : 0;
    visiting.delete(task.id);
    depthCache.set(task.id, value);
    return value;
  }

  return tasks
    .map((task) => ({ task, depth: depth(task) }))
    .sort((a, b) => a.depth - b.depth || String(a.task.manifest_key).localeCompare(String(b.task.manifest_key)))
    .map((entry) => entry.task);
}

function taskProgress(task) {
  return TASK_PROGRESS[task.status] || { pct: 10, hint: "" };
}

function taskOverdue(task) {
  if (!task.due_at || task.status === "accepted") return false;
  const due = new Date(task.due_at);
  return !Number.isNaN(due.getTime()) && due.getTime() < Date.now();
}

function renderDag(data) {
  const container = $("#task-dag");
  const tasks = orderedTasks(data.tasks || []);
  if (!tasks.length) {
    container.innerHTML =
      '<div class="empty-state"><strong>还没有项目计划</strong>在上方点「生成计划草稿」，确认后即可发布。</div>';
    return;
  }

  container.innerHTML = tasks.map((task) => taskRow(task)).join("");
}

function taskRow(task) {
  const progress = taskProgress(task);
  const evidenceState = task.latest_evidence?.state || "missing";
  const artifact = task.latest_artifact;
  const overdue = taskOverdue(task);
  const reviews = task.latest_evidence?.reviews?.length || 0;

  return `
    <article class="task-row status-${esc(task.status)}${overdue ? " is-overdue" : ""}" data-task-open="${esc(task.id)}" tabindex="0" role="button" aria-label="查看 ${esc(task.title)} 的详情">
      <div class="task-key">${esc(task.manifest_key || task.id)}</div>
      <div class="task-main">
        <h3>${esc(task.title)}</h3>
        <p class="task-sub">
          <span class="tag">${esc(TASK_LABELS[task.status] || task.status)}</span>
          <span>${(task.dependencies || []).length ? `依赖 ${esc(task.dependencies.join("、"))}` : "无上游依赖"}</span>
          ${task.estimated_hours ? `<span>预估 ${esc(task.estimated_hours)}h</span>` : ""}
          ${(task.acceptance_criteria || []).length ? `<span>${task.acceptance_criteria.length} 条验收</span>` : ""}
          ${artifact && task.projection_stale ? '<span class="tag stale" title="请按当前任务要求核对这份作品">作品待复核</span>' : ""}
        </p>
      </div>
      <div class="task-time">
        <span class="task-time-value${overdue ? " is-late" : ""}">${esc(fmtDate(task.due_at))}</span>
        <span class="task-time-hint">${overdue ? "已超期" : dueHint(task.due_at)}</span>
      </div>
      <div class="task-owner">
        <span class="avatar">${esc(initials(task.owner_name || "?"))}</span>
        <span>${esc(task.owner_name || "未分配")}</span>
      </div>
      <div class="task-progress">
        <div class="progress-track" role="img" aria-label="进度 ${esc(progress.pct)}%">
          <span class="progress-fill" style="width:${esc(progress.pct)}%"></span>
        </div>
        <span class="progress-label">${esc(progress.hint || TASK_LABELS[task.status] || "")}</span>
      </div>
      <div class="task-result">
        ${task.submission?.status === "submitted" ? '<span class="tag action">待组长审阅</span>' : ""}
        ${task.submission?.status === "approved" ? '<span class="tag ok">已归档成果库</span>' : ""}
        ${
          artifact
            ? `<strong>${esc(artifact.filename)} · v${esc(artifact.version || 1)}</strong>
               <span>${esc(EVIDENCE_LABELS[evidenceState] || evidenceState)}${reviews ? ` · ${reviews} 条意见` : ""}</span>`
            : `<strong>尚无提交</strong><span>点开可看验收标准与依赖</span>`
        }
      </div>
    </article>`;
}

function dueHint(value) {
  if (!value) return "未设置";
  const due = new Date(value);
  if (Number.isNaN(due.getTime())) return "";
  const days = Math.ceil((due.getTime() - Date.now()) / 86400000);
  if (days > 0) return `剩 ${days} 天`;
  if (days === 0) return "今天截止";
  return `逾期 ${Math.abs(days)} 天`;
}

function openTaskDetail(taskId) {
  const tasks = state.leader?.tasks || [];
  const task = tasks.find((item) => item.id === taskId);
  if (!task) return;
  const progress = taskProgress(task);
  const evidence = task.latest_evidence;
  const artifact = task.latest_artifact;
  const upstream = (task.dependencies || [])
    .map((key) => tasks.find((item) => item.manifest_key === key))
    .filter(Boolean);
  const canAccept = task.status === "evidence_received" && Boolean(evidence);

  $("#task-detail-eyebrow").textContent = `PLAN DETAIL · ${task.manifest_key || task.id}`;
  $("#task-detail-heading").textContent = task.title;
  $("#task-detail-body").innerHTML = `
    <div class="detail-status">
      <span class="tag">${esc(TASK_LABELS[task.status] || task.status)}</span>
      <span class="detail-progress"><span class="progress-track"><span class="progress-fill" style="width:${esc(progress.pct)}%"></span></span></span>
      <span class="detail-hint">${esc(progress.hint || "")}</span>
    </div>
    <dl class="detail-grid">
      <div><dt>负责人</dt><dd>${esc(task.owner_name || "未分配")}</dd></div>
      <div><dt>截止时间</dt><dd>${esc(fmtDate(task.due_at))} · ${esc(dueHint(task.due_at))}</dd></div>
      <div><dt>预估工时</dt><dd>${task.estimated_hours ? esc(task.estimated_hours) + "h" : "未设置"}</dd></div>
      <div><dt>放行方式</dt><dd>${esc(POLICY_LABELS[task.release_policy] || "组长确认")}</dd></div>
      <div class="wide"><dt>上游依赖</dt><dd>${upstream.length ? upstream.map((item) => esc(item.manifest_key + " " + item.title + " · " + (TASK_LABELS[item.status] || item.status))).join("；") : "无"}</dd></div>
      <div class="wide"><dt>任务说明</dt><dd>${esc(task.description || "尚未填写")}</dd></div>
    </dl>
    <div class="detail-actions">
      <button type="button" class="button subtle tiny" data-task-edit="${esc(task.id)}">调整这条任务</button>
      <span class="detail-actions-hint">改完立即生效，会记一条对账事件。</span>
    </div>
    <section class="detail-section">
      <h3>验收标准</h3>
      <ul>${(task.acceptance_criteria || []).map((item) => `<li>${esc(item)}</li>`).join("") || "<li>尚未设置</li>"}</ul>
    </section>
    <section class="detail-section">
      <h3>当前成果</h3>
      ${
        artifact
          ? `<p class="detail-artifact"><strong>${esc(artifact.filename)}</strong> · v${esc(artifact.version || 1)} · ${esc(fmtDate(artifact.created_at))}
              <a class="button subtle tiny" href="${esc(reviewFileUrl(artifact))}" download>下载原件</a></p>`
          : "<p>还没有提交作品。</p>"
      }
      <p class="detail-evidence">${esc(readable(evidence?.summary) || (artifact ? "已收到作品，等待 Agent 审阅。" : "缺失证据不代表没有投入。"))}</p>
      ${evidence?.report || evidence?.reviews?.length ? `<details class="audit-details" open><summary>审读报告</summary>${renderReviews(evidence)}</details>` : ""}
    </section>
    ${
      task.upstream_hook?.length
        ? `<section class="detail-section"><h3>上游变动通知</h3><ul>${task.upstream_hook
            .map((item) => `<li>${esc(item.title)} 状态变为 ${esc(TASK_LABELS[item.status] || item.status)}${item.latest_artifact ? " · " + esc(item.latest_artifact) : ""}${item.note ? "（" + esc(item.note) + "）" : ""}</li>`)
            .join("")}</ul></section>`
        : ""
    }
    ${
      task.top_risk
        ? `<section class="detail-section"><h3>风险</h3><p>${esc(readable(task.top_risk.kind))}</p></section>`
        : ""
    }
    <div class="detail-actions">
      <button type="button" class="button subtle tiny" data-review-open="${esc(task.id)}">审读与变更</button>
      ${
        canAccept
          ? `<button type="button" class="button subtle tiny" data-action="accept-task" data-task-id="${esc(task.id)}" data-artifact-id="${esc(task.latest_artifact?.id || '')}" data-updated-at="${esc(task.updated_at)}">确认通过</button>
             <button type="button" class="button subtle tiny" data-action="revise-task" data-task-id="${esc(task.id)}" data-artifact-id="${esc(task.latest_artifact?.id || '')}" data-updated-at="${esc(task.updated_at)}">退回修改</button>`
          : ""
      }
    </div>`;
  const dialog = $("#task-detail-dialog");
  if (!dialog.open) dialog.showModal();
}

function renderRisks(data) {
  const container = $("#risk-list");
  if (!data.risks.length) {
    container.innerHTML =
      '<div class="empty-state"><strong>暂无其他风险记录</strong>检查项目进展后可查看最新记录。</div>';
    return;
  }
  const groups = new Map();
  for (const risk of data.risks) {
    const key = risk.task_id || "";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(risk);
  }
  container.innerHTML = [...groups.entries()].map(([id, risks]) => {
    const task = data.tasks.find(t => t.id === id);
    return `<details class="risk-group"><summary>${esc(task?.title || "项目整体")} · ${risks.length} 条风险记录</summary>${risks.map(
      (risk) => `
      <article class="risk-card ${esc(risk.level)}">
        <div class="risk-top">
          <span class="risk-level">${esc(readable(risk.level))}</span>
          <span class="risk-kind">${esc(readable(risk.kind))}</span>
        </div>
        <small>最近检查 · ${esc(fmtDate(risk.updated_at || risk.created_at))}</small><p>${esc(readable(risk.summary))}</p>
        <div class="risk-options">
          ${(risk.options || [])
            .slice(0, 3)
            .map((option) => `<span class="chip">${esc(option.label)}</span>`)
            .join("")}
        </div>
      </article>`
    )
    .join("")}</details>`;
  }).join("");
}

function renderMembers(data) {
  $("#member-list").innerHTML = data.members
    .map((member) => {
      const ratio = Math.min(member.assigned_hours / Math.max(member.available_hours, 0.1), 1);
      const over = member.assigned_hours > member.available_hours;
      return `
        <div class="member-row">
          <span class="avatar">${esc(initials(member.name))}</span>
          <div>
            <div class="member-name">${esc(member.name)} <span class="member-meta">/ ${esc(member.role === "leader" ? "组长" : member.role === "member" ? "成员" : member.role)}</span></div>
            <div class="load-track"><div class="load-fill ${over ? "over" : ""}" style="width:${ratio * 100}%"></div></div>
          </div>
          <div class="load-number">${member.assigned_hours}/${member.available_hours}h</div>
          ${member.role === "leader" ? "" : `<button class="button ghost tiny member-leader" type="button" data-action="make-leader" data-member="${esc(member.id)}" data-name="${esc(member.name)}">设为组长</button>`}
        </div>`;
    })
    .join("");
}

function renderEvents(data) {
  const container = $("#event-list");
  if (!data.events.length) {
    container.innerHTML = '<div class="empty-state">暂无事件。</div>';
    return;
  }
  container.innerHTML = data.events
    .slice(0, 16)
    .map((event) => {
      const klass = event.type.includes("risk")
        ? "risk"
        : event.type.includes("intervention")
          ? "communication"
          : "";
      return `
        <div class="timeline-item">
          <span class="timeline-dot ${klass}"></span>
          <div>
            <div class="timeline-label">${esc(EVENT_LABELS[event.type] || event.type)}</div>
            <div class="timeline-detail">${esc(eventDetail(event))}</div>
          </div>
          <span class="timeline-time">${esc(fmtDate(event.created_at))}</span>
        </div>`;
    })
    .join("");
}

function eventDetail(event) {
  const payload = event.payload || {};
  if (event.type === "handoff.checked") return `v${payload.version} · ${payload.outcome === "passed" ? "读取通过" : "读取失败"} · ${payload.note}`;
  if (payload.title) return payload.title;
  if (payload.kind) return readable(`${payload.kind} · ${payload.level || ""}`);
  if (payload.filename) return payload.filename;
  if (payload.audits !== undefined) {
    return `audits ${payload.audits} · risks ${payload.risks} · notes ${payload.interventions}`;
  }
  if (payload.task_count) return `${payload.task_count} 个任务`;
  if (payload.name) return payload.name;
  return event.actor;
}

function renderReplans(data) {
  const container = $("#replan-list");
  const proposals = data.replans || [];
  if (!proposals.length) {
    container.innerHTML =
      '<div class="empty-state">暂无已生成的备选方案。可以运行项目检查更新建议。</div>';
    return;
  }
  container.innerHTML = proposals
    .map(
      (proposal) => `
      <article class="replan-card">
        <div class="risk-top">
          <span class="risk-level">${esc(proposal.status)}</span>
          <span class="risk-kind">${esc(fmtDate(proposal.created_at))}</span>
        </div>
        <h3>${esc(proposal.summary)}</h3>
        <div class="replan-changes">
          ${(proposal.changes || [])
            .slice(0, 3)
            .map((change) => `<div class="replan-change">${esc(change.detail)}</div>`)
            .join("")}
        </div>
        ${
          proposal.status === "proposed"
            ? `<div class="replan-actions">
                <button class="button tiny dark" data-action="decide-replan" data-replan-id="${esc(proposal.id)}" data-accepted="true">接受方案</button>
                <button class="button tiny subtle" data-action="decide-replan" data-replan-id="${esc(proposal.id)}" data-accepted="false">暂不处理</button>
              </div>`
            : ""
        }
      </article>`
    )
    .join("");
}

function renderMemberSelect() {
  const select = $("#member-select");
  select.innerHTML = (state.bootstrap?.members || [])
    .map(
      (member) =>
        `<option value="${esc(member.id)}" ${member.id === state.selectedMemberId ? "selected" : ""}>${esc(member.name)} · ${esc(member.role === "leader" ? "组长" : member.role === "member" ? "成员" : member.role)}</option>`
    )
    .join("");
}

function renderMember(data) {
  const container = $("#member-task-list");
  if (!data.tasks.length) {
    container.innerHTML =
      '<div class="panel empty-state"><strong>当前没有任务</strong>如果这与预期不符，请联系 Leader 检查分工。</div>';
  } else {
    container.innerHTML = data.tasks.map((task) => memberTaskCard(task, data.member.id, data.handoffs || [])).join("");
  }

  renderDeliveries(data);

  $("#member-overview").innerHTML = (data.project_tasks || []).map(t =>
    `<p><b>${esc(t.manifest_key)}</b> ${esc(t.title)} · ${esc(TASK_LABELS[t.status] || t.status)}</p>`).join("");
  const transparency = data.transparency;
  $("#transparency-list").innerHTML = `
    <div class="disclosure-list">
      ${transparency.leader_sees.map((item) => `<div class="disclosure-item">✓ ${esc(item)}</div>`).join("")}
      ${transparency.leader_does_not_see
        .map((item) => `<div class="disclosure-item negative">× ${esc(item)}</div>`)
        .join("")}
    </div>`;


  const notices = $("#member-notices");
  if (!data.interventions.length) {
    notices.innerHTML = '<div class="empty-state">目前没有与你有关的提醒。</div>';
  } else {
    notices.innerHTML = data.interventions
      .slice(0, 4)
      .map(
        (item) => `
        <details class="notice-card"><summary>${esc(issueTitle(readable(item.message)))}</summary>
          <span class="notice-meta">${item.audience === "leader" ? "已同步给组长的摘要" : "发给你的帮助"} · ${esc(fmtDate(item.created_at))}</span>
          <div class="notice-text">${esc(readable(item.message)).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")}</div>
        </details>`
      )
      .join("");
  }
}

// 成员端「我的提交」：把每件作品的最新版本留档，不让「我交过什么」只存在于对话里。
function renderDeliveries(data) {
  const box = $("#member-deliveries");
  if (!box) return;
  const rows = (data.tasks || []).map((task) => {
    const artifact = task.latest_artifact;
    const evidence = task.latest_evidence;
    const state = evidence?.state;
    return `<div class="delivery-row">
      <div class="delivery-head">
        <span class="delivery-key">${esc(task.manifest_key || task.id)}</span>
        <span class="delivery-name">${esc(task.title)}</span>
      </div>
      <div class="delivery-meta">
        ${artifact
          ? `<span class="tag">${esc(artifact.filename)} · v${esc(artifact.version)}</span>
             <span class="tiny-label">${esc(fmtDate(artifact.created_at))}</span>`
          : '<span class="tag">还没有提交</span>'}
        ${state ? `<span class="tag">${esc(EVIDENCE_LABELS[state] || state)}</span>` : ""}
      </div>
    </div>`;
  }).join("");
  box.innerHTML = rows || '<div class="empty-state">还没有分到任务，提交后会在这里留档。</div>';
}

function renderHandoffs(entries, tasks, related = []) {
  return (entries || []).map(h => {
    const target = tasks.find(t => t.id === h.target_id);
    const label = !h.check ? "待下游验证" : h.check.outcome === "passed" ? "读取通过" : "读取失败";
    return `<details class="notice-card handoff"><summary>样例交接 · ${esc(h.filename)} · ${esc(label)}</summary>
      <p>${esc(h.source)} → ${esc(h.target)}</p>
      <p><b>${esc(h.filename)} · v${esc(h.version)}</b>　${esc(h.sender)} 提交给 ${esc(h.recipient)}</p>
      ${h.sample == null ? '<p>未找到本版文件正文，请联系提交人重新共享。</p>' :
        `<details ${target && !h.check ? "open" : ""}><summary>文件正文</summary><pre>${esc(h.sample)}</pre></details>
        ${tasks.length ? `<button type="button" class="button subtle tiny" data-action="download-sample" data-artifact="${esc(h.artifact_id)}">下载本版文件</button>` : ""}<p>${esc(h.fields)}</p>`}
      
      ${related.length ? `<details><summary>相关任务的风险记录（${related.length}）</summary>${related.map(r =>
        `<p><small>${esc(fmtDate(r.updated_at || r.created_at))} · ${esc(readable(r.kind))}</small><br>${esc(readable(r.summary))}</p>`).join("")}</details>` : ""}
      ${h.check ? `<p>验证记录 · ${esc(h.check.note)}</p>` : ""}
      ${target && h.check ? `<button class="button subtle tiny" data-undo-check="${esc(h.artifact_id)}" data-task="${esc(h.target_id)}" data-stamp="${esc(h.check.updated_at)}">撤回验证结果</button>` : ""}
      ${target && !h.check ? `<form class="handoff-check" data-request="${esc(pendingHelp(target)?.id || "")}" data-target="${esc(h.target_id)}" data-artifact="${esc(h.artifact_id)}">
        <label>实际读取结果<select name="outcome" required>
        <option value="">请选择</option><option value="passed" ${h.sample == null ? "disabled" : ""}>读取通过</option><option value="failed">读取失败</option></select></label>
        <label>验证说明<input name="note" maxlength="1000" placeholder="例如：已从新版读取距离 3.2 公里" required></label>
        ${target.status === "blocked" ? '<label><input type="checkbox" name="unblock"> 我已验证通过，并确认本任务的卡点已解决（同时关闭当前协助请求）</label>' : ""}
        <button type="submit" class="button dark tiny">保存验证结果</button></form>` : ""}</details>`;
  }).join("");
}

function memberTaskCard(task, memberId, handoffs) {
  const evidence = task.latest_evidence;
  const evidenceState = evidence?.state || "missing";
  return `
    <article class="member-task">
      <div>
        <div class="task-kicker">
          <span class="task-id">${esc(task.manifest_key || task.id)}</span>
          <span class="tag">${esc(TASK_LABELS[task.status] || task.status)}</span>
        </div>
        <h3>${esc(task.title)}</h3>
        <p class="task-desc">${esc(task.description)}</p>
        <div class="task-meta">
          <span class="tag">截止 ${esc(fmtDate(task.due_at))}</span>
          <span class="tag">预估 ${task.estimated_hours}h</span>
          <span class="tag">证据 ${esc(EVIDENCE_LABELS[evidenceState] || evidenceState)}</span>
        </div>
        ${
          task.acceptance_criteria?.length
            ? `<div class="acceptance-list">${task.acceptance_criteria
                .map((item) => `<span class="acceptance-item">${esc(item)}</span>`)
                .join("")}</div>`
            : ""
        }
        ${
          task.upstream_hook?.length
            ? `<div class='upstream-box'><strong>上游变动通知：</strong>${task.upstream_hook
                .map(
                  (item) =>
                    `${esc(item.title)} 状态变为 ${esc(TASK_LABELS[item.status] || item.status)}${
                      item.latest_artifact ? ` · ${esc(item.latest_artifact)}` : ''
                    }${item.note ? `（${esc(item.note)}）` : ''}`
                )
                .join('；')}</div>`
            : ''
        }
        ${
          task.upstream?.length
            ? `<div class="upstream-box"><strong>上游状态：</strong>${task.upstream
                .map(
                  (item) =>
                    `${esc(item.title)} — ${esc(TASK_LABELS[item.status] || item.status)}${
                      item.artifact ? ` · ${esc(item.artifact.filename)} v${item.artifact.version}` : ""
                    }`
                )
                .join("；")}</div>`
            : ""
        }
        ${
          evidence
            ? `<details class="audit-details"><summary>审读意见：${esc(
                EVIDENCE_LABELS[evidenceState] || evidenceState
              )}</summary>${renderReviews(evidence)}</details>`
            : ""
        }
      </div>
      <div class="member-task-actions">
        <button class="button dark" data-action="submit-artifact" data-task-id="${esc(task.id)}" data-member-id="${esc(memberId)}">提交作品</button>
        ${!pendingHelp(task) && task.status !== "accepted" ? `<button class="button subtle" data-action="report-blocker" data-task-id="${esc(task.id)}" data-member-id="${esc(memberId)}">请求协助</button>` : ""}
      </div>
      ${(task.assistance || []).map(item => helpCard(task, item, false)).join("")}
      ${renderHandoffs(handoffs.filter(h => h.target_id === task.id || h.source_id === task.id), [task])}
    </article>`;
}

// 成员端顶部「提交作品」：先选任务，再交作品；没验收的任务排在前面。
function openMemberSubmit() {
  const memberId = state.selectedMemberId;
  if (!memberId) {
    toast("先在成员端选择演示身份。");
    return;
  }
  const tasks = state.member?.tasks || [];
  if (!tasks.length) {
    toast("你名下还没有任务，等组长分派后再交。");
    return;
  }
  const picker = $("#artifact-task-picker");
  if (picker) {
    const ordered = [...tasks].sort((a, b) => (a.status === "accepted" ? 1 : 0) - (b.status === "accepted" ? 1 : 0));
    picker.innerHTML = ordered
      .map((task) => `<option value="${esc(task.id)}">${esc(task.manifest_key || task.id)} · ${esc(task.title)}（${esc(TASK_LABELS[task.status] || task.status)}）</option>`)
      .join("");
    picker.value = ordered[0].id;
  }
  openArtifact(tasks.find((task) => task.status !== "accepted")?.id || tasks[0].id, memberId, { keepPicker: true });
}

function openArtifact(taskId, memberId, options = {}) {
  const task = state.member?.tasks.find((item) => item.id === taskId);
  const pickerWrap = $("#artifact-task-picker-wrap");
  if (pickerWrap) pickerWrap.classList.toggle("is-hidden", !options.keepPicker);
  const picker = $("#artifact-task-picker");
  if (picker && options.keepPicker) {
    picker.onchange = () => {
      const picked = state.member?.tasks.find((item) => item.id === picker.value);
      $("#artifact-task-id").value = picker.value;
      $("#artifact-title").textContent = picked ? `提交：${picked.title}` : "提交中间作品";
      $("#share-sample-label").hidden = !picked?.can_share;
    };
  }
  $("#artifact-title").textContent = task ? `提交：${task.title}` : "提交中间作品";
  $("#artifact-task-id").value = taskId;
  $("#artifact-member-id").value = memberId;
  $("#artifact-filename").value = task?.can_share ? "sample.json" : "progress.md";
  $("#share-sample-label").hidden = !task?.can_share;
  $("#share-sample").checked = false;
  $("#work-recipients").innerHTML = "<legend>同时共享给</legend>" + state.bootstrap.members
    .filter(m=>m.id !== memberId).map(m=>`<label><input type="checkbox" value="${esc(m.id)}"> ${esc(m.name)}</label>`).join("");
  $("#artifact-kind").value = task?.can_share ? "data" : "document";
  $("#artifact-content").value = "";
  $("#artifact-file").value = "";
  $("#artifact-content").disabled = false;
  $("#artifact-filename").readOnly = false;
  $("#artifact-form [type=submit]").disabled = false;
  $("#artifact-dialog").showModal();
}

async function submitArtifact(event) {
  event.preventDefault();
  const taskId = $("#artifact-task-id").value;
  const memberId = $("#artifact-member-id").value;
  const button = event.submitter || event.target.querySelector('[type="submit"]');
  button.disabled = true;
  button.textContent = "提交中…";
  try {
    const recipients = [...document.querySelectorAll("#work-recipients input:checked")].map(i=>i.value);
    const file = $("#artifact-file").files[0];
    if (file) {
      const data = new FormData();
      data.set("member_id",memberId);
      data.set("kind",$("#artifact-kind").value);
      data.set("share_sample",String($("#share-sample").checked));
      recipients.forEach(id=>data.append("recipients",id));
      data.set("file",file);
      const r = await fetch(`/api/tasks/${taskId}/upload`,{method:"POST",body:data});
      if (!r.ok) throw new Error((await r.json()).detail || "上传失败");
    } else {
      await api(`/api/tasks/${taskId}/artifacts`, {
        method: "POST",
        body: JSON.stringify({
          member_id: memberId,
          filename: $("#artifact-filename").value,
          content: $("#artifact-content").value,
          kind: $("#artifact-kind").value,
          metadata: {recipients, share_sample: $("#share-sample").checked},
        }),
      });
    }
    $("#artifact-dialog").close();
    toast("作品已提交，已进草稿库，等组长审阅");
    await runCycle(true);
    await refreshCurrentView();
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
    button.textContent = "提交并审阅";
  }
}

function openBlocker(taskId, memberId) {
  $("#blocker-task-id").value = taskId;
  $("#blocker-member-id").value = memberId;
  $("#blocker-summary").value = "";
  $("#blocker-help").value = "";
  $("#blocker-dialog").showModal();
}

async function submitBlocker(event) {
  event.preventDefault();
  const taskId = $("#blocker-task-id").value;
  const memberId = $("#blocker-member-id").value;
  const button = event.submitter || event.target.querySelector('[type="submit"]');
  button.disabled = true;
  try {
    await api(`/api/tasks/${taskId}/blockers`, {
      method: "POST",
      body: JSON.stringify({
        member_id: memberId,
        summary: $("#blocker-summary").value,
        needs_help_with: $("#blocker-help").value,
      }),
    });
    $("#blocker-dialog").close();
    toast("已提交，组长可在工作台查看协助请求");
    await runCycle(true);
    await refreshCurrentView();
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
}

async function decideTask(button, decision) {
  const {taskId, artifactId, updatedAt} = button.dataset;
  const prompt = decision === "revise" ? "退回原因（可留空，会记进事件日志）" : "确认备注（可留空）";
  const note = window.prompt(prompt, "");
  if (note === null) return;
  try {
    await api(`/api/tasks/${taskId}/review`, {
      method: "POST",
      body: JSON.stringify({ decision, note, expected_updated_at: updatedAt, expected_artifact_id: artifactId || null }),
    });
    toast(decision === "revise" ? "已退回，等成员改完再读一次" : "已确认通过");
    await loadLeader();
    if (state.member) await loadMember();
  } catch (error) {
    toast(error.message);
  }
}

async function decideReplan(replanId, accepted) {
  try {
    await api(`/api/replans/${replanId}/decision`, {
      method: "POST",
      body: JSON.stringify({ accepted }),
    });
    toast(accepted ? "方案已接受，相关人员不会被自动替换" : "方案已暂缓");
    await loadLeader();
  } catch (error) {
    toast(error.message);
  }
}

async function runCycle(silent = false) {
  if (state.busy) return;
  setBusy(true);
  try {
    const result = await api(`/api/projects/${state.projectId}/agent/run`, {
      method: "POST",
    });
    const run = result.run;
    toast(
      `检查完成，${run.audits} 次审阅 · ${run.risks} 个风险 · ${run.interventions} 条沟通`
    );
    if (!silent && state.view === "leader") await loadLeader();
    if (state.view === "member") await loadMember();
  } catch (error) {
    toast(error.message);
  } finally {
    setBusy(false);
  }
}

async function refreshCurrentView() {
  if (state.view === "leader") await loadLeader();
  else if (state.view === "member") await loadMember();
  else await window.workbench?.reload(state.view);
}

init();

function showReasons(reasons) {
  const text = reasons.map(r=>[r.task, readable(r.kind),readable(r.summary)].filter(Boolean).join(" · ")).join("\n") || "当前没有开放风险。";
  $("#risk-reasons").textContent = text;
  $("#project-status").title = text;
  $("#project-status").parentElement.open = false;
}

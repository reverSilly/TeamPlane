const state = {
  bootstrap: null,
  projectId: null,
  leader: null,
  member: null,
  selectedMemberId: null,
  view: "leader",
  busy: false,
};

const TASK_LABELS = {
  proposed: "待确认",
  assigned: "已分配",
  evidence_received: "待验收",
  needs_revision: "需修订",
  accepted: "已验收",
  blocked: "受阻",
};

const EVIDENCE_LABELS = {
  missing: "尚未提交",
  received: "已收到，未读",
  reviewed: "已有审读意见",
  accepted: "已确认",
  revise_requested: "已退回修改",
  blocked: "已阻塞",
};

const VERDICT_LABELS = {
  met: "能看到证据",
  partial: "部分看到",
  not_met: "没看到",
  unclear: "证据不足",
  not_applicable: "本次产物不适用",
};

const UI_TERMS = {
  blocked: "任务受阻", overdue: "已过截止时间", no_evidence: "尚无提交",
  evidence_unclear: "交付说明待补充", contract_mismatch: "接口字段不一致",
  upstream_block: "上游依赖受阻", workload: "工作量提醒", scope_drift: "任务范围变化",
  other: "其他提醒", critical: "紧急", high: "高风险", watch: "需关注", info: "提示",
  member_note: "成员说明", checker_recommendation: "审读建议", checker_state: "审读状态",
  checker_summary: "审读摘要", blocked_by: "依赖的待验收任务", need_more_info: "需补充信息",
  revise: "建议修订", due: "截止时间", ...TASK_LABELS,
};

function readable(value) {
  return String(value ?? "").replace(/[A-Za-z_][A-Za-z_0-9]*/g, word =>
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
  "artifact.received": "收到新产物",
  "evidence.reported": "审读报告已生成",
  "risk.detected": "发现风险",
  "risk.resolved": "风险已解除",
  "intervention.created": "已生成沟通动作",
  "intervention.acknowledged": "成员已确认消息",
  "replan.proposed": "重规划建议",
  "replan.decided": "重规划已决定",
  "blocker.reported": "成员报告阻塞",
  "task.accepted": "任务已验收",
  "workflow.completed": "项目检查完成",
  "workflow.failed": "项目检查失败",
  "member.joined": "成员加入",
  "assignment.edited": "分工已调整",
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

async function init() {
  try {
    state.bootstrap = await api("/api/bootstrap");
    if (!state.bootstrap.demo_project_id) {
      $(".view-panel").innerHTML = '<div class="empty-state">当前没有项目。</div>';
      return;
    }
    state.projectId = state.bootstrap.demo_project_id;
    const params = new URLSearchParams(window.location.search);
    state.selectedMemberId =
      params.get("member") ||
      state.bootstrap.members.find((member) => member.role !== "leader")?.id ||
      state.bootstrap.members[0]?.id;
    $("#download-link").href = `/api/projects/${state.projectId}/delivery.zip`;
    bindEvents();
    if (params.get("view") === "member") {
      await switchView("member");
    } else {
      await loadLeader();
    }
  } catch (error) {
    toast(error.message);
  }
}

function bindEvents() {
  $$(".view-tab").forEach((tab) => {
    tab.addEventListener("click", () => switchView(tab.dataset.view));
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
          note: values.get("note"), unblock: values.has("unblock")})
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
      await decideTask(button.dataset.taskId, "accept");
    } else if (action === "revise-task") {
      await decideTask(button.dataset.taskId, "revise");
    } else if (action === "decide-replan") {
      await decideReplan(button.dataset.replanId, button.dataset.accepted === "true");
    }
  });

  $("#artifact-file").addEventListener("change", async (event) => {
    const picker = event.target;
    const file = picker.files[0];
    if (!file) return;
    const submit = $("#artifact-form [type=submit]");
    submit.disabled = true;
    try {
      const bytes = await file.arrayBuffer();
      if (file !== picker.files[0]) return;
      const content = new TextDecoder("utf-8", {fatal: true}).decode(bytes);
      if (content.includes("\0")) throw new Error();
      $("#artifact-content").value = content;
      $("#artifact-filename").value = file.name;
    } catch {
      if (file === picker.files[0]) {
        picker.value = "";
        $("#artifact-content").value = "";
        toast("无法读取该文件，请选择 UTF-8 文本文件或粘贴正文");
      }
    } finally {
      if (!picker.files[0] || file === picker.files[0]) submit.disabled = false;
    }
  });
  $("#artifact-close").addEventListener("click", () => $("#artifact-dialog").close());
  $("#artifact-cancel").addEventListener("click", () => $("#artifact-dialog").close());
  $("#artifact-form").addEventListener("submit", submitArtifact);
  $("#blocker-close").addEventListener("click", () => $("#blocker-dialog").close());
  $("#blocker-cancel").addEventListener("click", () => $("#blocker-dialog").close());
  $("#blocker-form").addEventListener("submit", submitBlocker);
}

async function switchView(view) {
  state.view = view;
  $("#run-cycle").hidden = $("#download-link").hidden = view === "member";
  $$(".view-tab").forEach((tab) => tab.classList.toggle("is-active", tab.dataset.view === view));
  $("#leader-view").classList.toggle("is-hidden", view !== "leader");
  $("#member-view").classList.toggle("is-hidden", view !== "member");
  if (view === "leader") {
    await loadLeader();
  } else {
    await loadMember();
  }
}

async function loadLeader() {
  const data = await api(`/api/projects/${state.projectId}/dashboard`);
  if (state.view !== "leader") return;
  state.leader = data;
  renderHeader(data);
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
  $("#leader-handoffs").innerHTML = handoffs.map(h => renderHandoffs([h], [], related.get(h))).join("");
  renderRisks({...data, risks: remaining});
  renderMembers(data);
  renderEvents(data);
  renderReplans(data);
}

async function loadMember() {
  if (!state.selectedMemberId) return;
  const memberId = state.selectedMemberId;
  const data = await api(
    `/api/projects/${state.projectId}/members/${state.selectedMemberId}/workspace`
  );
  if (memberId !== state.selectedMemberId || state.view !== "member") return;
  state.member = data;
  renderMemberHeader(data.project, data.phase);
  renderMemberSelect();
  $("#member-copilot-mode").textContent = "待提问";
  $("#member-copilot-output").textContent =
    data.tasks.find(t => t.field_check)?.field_check || "可以询问当前任务的交付要求或上游进展。";
  renderMember(data);
}

function renderMemberHeader(project, phase) {
  $("#project-title").textContent = project.title;
  $("#project-sub").textContent = project.course || "以可审计产物替代口头进度，把沟通摩擦交给系统。";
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
    project.course || "以可审计产物替代口头进度，把沟通摩擦交给系统。";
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

function renderDag(data) {
  const tasks = data.tasks;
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

  const columns = new Map();
  tasks.forEach((task) => {
    const index = depth(task);
    if (!columns.has(index)) columns.set(index, []);
    columns.get(index).push(task);
  });

  const container = $("#task-dag");
  if (!tasks.length) {
    container.innerHTML =
      '<div class="empty-state"><strong>还没有编译 Manifest</strong>上传说明后先编译任务图。</div>';
    return;
  }

  container.innerHTML = [...columns.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(
      ([index, columnTasks]) => `
      <div class="dag-column">
        <div class="dag-column-head">
          <span>STEP ${String(index + 1).padStart(2, "0")}</span>
          <em>${columnTasks.length} 项</em>
        </div>
        ${columnTasks.map((task) => taskCard(task)).join("")}
      </div>`
    )
    .join("");
}

function taskCard(task) {
  const evidence = task.latest_evidence;
  const evidenceState = evidence?.state || "missing";
  const dependencies = (task.dependencies || [])
    .map((key) => state.leader?.tasks.find((item) => item.manifest_key === key))
    .filter(Boolean)
    .map((item) => item.title);
  const risk = task.top_risk;
  const canAccept =
    task.status === "evidence_received" && Boolean(evidence);

  return `
    <article class="task-card status-${esc(task.status)}">
      <div class="task-kicker">
        <span class="task-id">${esc(task.manifest_key || task.id)}</span>
        <span class="tag">${esc(TASK_LABELS[task.status] || task.status)}</span>
      </div>
      <h3>${esc(task.title)}</h3>
      <div class="task-owner">
        <span class="avatar">${esc(initials(task.owner_name || "?"))}</span>
        ${esc(task.owner_name || "未分配")}
        <span class="task-id">· ${task.estimated_hours}h</span>
      </div>
      <div class="task-meta">
        ${dependencies.map((title) => `<span class="tag dep">↳ ${esc(title)}</span>`).join("")}
        ${risk ? `<span class="tag">⚠ ${esc(readable(risk.kind))}</span>` : ""}
      </div>
      <div class="evidence-line">
        <div class="evidence-state ${esc(evidenceState)}">
          <span>${esc(EVIDENCE_LABELS[evidenceState] || evidenceState)}</span>
          <span>${evidence && evidence.reviews ? `${evidence.reviews.length} 条意见` : "—"}</span>
        </div>
        <div class="evidence-summary">${esc(
          readable(evidence?.summary) ||
            (task.latest_artifact
              ? `已收到 ${task.latest_artifact.filename}，等待 Agent 审计。`
              : "尚未收到可审计产物。缺失证据不代表没有投入。")
        )}</div>
        ${
          evidence?.report || evidence?.reviews?.length
            ? `<details class="audit-details"><summary>查看审读报告</summary>
                ${renderReviews(evidence)}</details>`
            : ""
        }
      </div>
      <div class="task-actions">
        ${
          canAccept
            ? `<button class="button subtle tiny" data-action="accept-task" data-task-id="${esc(task.id)}">确认通过</button>
               <button class="button subtle tiny" data-action="revise-task" data-task-id="${esc(task.id)}">退回修改</button>`
            : ""
        }
        <span class="status-label">截止 ${esc(fmtDate(task.due_at))}</span>
      </div>
    </article>`;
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
        <div class="notice-card">
          <span class="notice-meta">${item.audience === "leader" ? "已同步给组长的摘要" : "发给你的帮助"} · ${esc(fmtDate(item.created_at))}</span>
          <div class="notice-text">${esc(readable(item.message)).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")}</div>
        </div>`
      )
      .join("");
  }
}

function renderHandoffs(entries, tasks, related = []) {
  return (entries || []).map(h => {
    const target = tasks.find(t => t.id === h.target_id);
    const label = !h.check ? "待下游验证" : h.check.outcome === "passed" ? "读取通过" : "读取失败";
    return `<article class="notice-card handoff"><strong>样例交接 · ${esc(label)}</strong>
      <p>${esc(h.source)} → ${esc(h.target)}</p>
      <p><b>${esc(h.filename)} · v${esc(h.version)}</b>　${esc(h.sender)} 提交给 ${esc(h.recipient)}</p>
      ${h.sample == null ? '<p>未找到本版文件正文，请联系提交人重新共享。</p>' :
        `<details ${target && !h.check ? "open" : ""}><summary>文件正文</summary><pre>${esc(h.sample)}</pre></details>
        ${tasks.length ? `<button type="button" class="button subtle tiny" data-action="download-sample" data-artifact="${esc(h.artifact_id)}">下载本版文件</button>` : ""}<p>${esc(h.fields)}</p>`}
      
      ${related.length ? `<details><summary>相关任务的风险记录（${related.length}）</summary>${related.map(r =>
        `<p><small>${esc(fmtDate(r.updated_at || r.created_at))} · ${esc(readable(r.kind))}</small><br>${esc(readable(r.summary))}</p>`).join("")}</details>` : ""}
      ${h.check ? `<p>验证记录 · ${esc(h.check.note)}</p>` : ""}
      ${target ? `<form class="handoff-check" data-target="${esc(h.target_id)}" data-artifact="${esc(h.artifact_id)}">
        <label>实际读取结果<select name="outcome" required>
        <option value="">请选择</option><option value="passed" ${h.sample == null ? "disabled" : ""}>读取通过</option><option value="failed">读取失败</option></select></label>
        <label>验证说明<input name="note" maxlength="1000" placeholder="例如：已从新版读取距离 3.2 公里" required></label>
        ${target.status === "blocked" ? '<label><input type="checkbox" name="unblock"> 读取通过后确认本任务的阻塞已解除</label>' : ""}
        <button type="submit" class="button dark tiny">保存验证结果</button></form>` : ""}</article>`;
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
        <button class="button dark" data-action="submit-artifact" data-task-id="${esc(task.id)}" data-member-id="${esc(memberId)}">提交产物</button>
        <button class="button subtle" data-action="report-blocker" data-task-id="${esc(task.id)}" data-member-id="${esc(memberId)}">请求帮助</button>
      </div>
      ${renderHandoffs(handoffs.filter(h => h.target_id === task.id || h.source_id === task.id), [task])}
    </article>`;
}

function openArtifact(taskId, memberId) {
  const task = state.member?.tasks.find((item) => item.id === taskId);
  $("#artifact-title").textContent = task ? `提交：${task.title}` : "提交中间产物";
  $("#artifact-task-id").value = taskId;
  $("#artifact-member-id").value = memberId;
  $("#artifact-filename").value = task?.can_share ? "sample.json" : "progress.md";
  $("#share-sample-label").hidden = !task?.can_share;
  $("#share-sample").checked = false;
  $("#artifact-kind").value = task?.can_share ? "data" : "document";
  $("#artifact-content").value = "";
  $("#artifact-file").value = "";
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
    await api(`/api/tasks/${taskId}/artifacts`, {
      method: "POST",
      body: JSON.stringify({
        member_id: memberId,
        filename: $("#artifact-filename").value,
        content: $("#artifact-content").value,
        kind: $("#artifact-kind").value,
        metadata: {share_sample: $("#share-sample").checked},
      }),
    });
    $("#artifact-dialog").close();
    toast("产物已收到，Agent 正在审计");
    await runCycle(true);
    await refreshCurrentView();
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
    button.textContent = "提交并审计";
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
    toast("阻塞已记录，Agent 会先提供最小帮助");
    await runCycle(true);
    await refreshCurrentView();
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
}

async function decideTask(taskId, decision) {
  const prompt = decision === "revise" ? "退回原因（可留空，会记进事件日志）" : "确认备注（可留空）";
  const note = window.prompt(prompt, "") ?? "";
  try {
    await api(`/api/tasks/${taskId}/review`, {
      method: "POST",
      body: JSON.stringify({ decision, note }),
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
      `检查完成，${run.audits} 次审计 · ${run.risks} 个风险 · ${run.interventions} 条沟通`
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
  else await loadMember();
}

async function askCopilot(kind) {
  const selected = state.selectedMemberId;
  const isLeader = kind === "leader";
  const input = isLeader ? $("#leader-copilot-input") : $("#member-copilot-input");
  const output = isLeader ? $("#leader-copilot-output") : $("#member-copilot-output");
  const mode = isLeader ? $("#leader-copilot-mode") : $("#member-copilot-mode");
  const message = input.value.trim();
  if (!message) return;
  output.textContent = "正在读取任务与交接记录…";
  try {
    const path = isLeader
      ? `/api/projects/${state.projectId}/copilot/leader`
      : `/api/projects/${state.projectId}/members/${state.selectedMemberId}/copilot`;
    const data = await api(path, {
      method: "POST",
      body: JSON.stringify({ message }),
    });
    if (!isLeader && selected !== state.selectedMemberId) return;
    output.textContent = data.reply;
    mode.textContent = data.mode === "llm" ? "模型回答" : "规则回答";
    input.value = "";
  } catch (error) {
    output.textContent = `无法回答：${error.message}`;
  }
}

init();

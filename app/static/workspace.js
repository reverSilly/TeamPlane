/* TeamPlane v0.8.0 — 技能工作台（Skills workbench）
 * 依赖 app.js 暴露的全局：state / api / toast / esc
 * 视图切换由 app.js 的 switchView 调用 window.workspaceUI.syncView / enter。
 * 这里只做浏览、运行与产物下载；技能本身的增删改在「设置」里做（下一步接入）。
 */
const wsState = {
  skills: [],
  selected: null,
  outputs: [],
  running: false,
  bound: false,
};

const WS_KIND_LABELS = {
  report: "文档",
  document: "文档",
  slides: "幻灯片",
  presentation: "幻灯片",
  spreadsheet: "表格",
  workbook: "表格",
  text: "文本",
  plan: "计划",
  research: "调研",
  vision: "识图",
};

function wsEl(id) {
  return document.getElementById(id);
}

function wsBytes(value) {
  const n = Number(value || 0);
  if (n >= 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + " MB";
  if (n >= 1024) return (n / 1024).toFixed(1) + " KB";
  return n + " B";
}

function wsTime(value) {
  if (!value) return "";
  const date = new Date(String(value).replace(" ", "T"));
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
  }).format(date);
}

function wsSyncView() {
  // 技能面板已迁入右侧工作台的「技能」页签，显隐交给 dock.js 控制；
  // 这里保留空实现，避免旧调用方（深链接 / 事件）把面板重新隐藏。
}

async function wsEnter() {
  wsBindEvents();
  wsFillMembers();
  await Promise.all([wsLoadSkills(), wsLoadOutputs()]);
}

async function wsReload() {
  await Promise.all([wsLoadSkills(), wsLoadOutputs()]);
}

// ------------------------------------------------------------------ skills
async function wsLoadSkills() {
  const grid = wsEl("skill-grid");
  if (!grid) return;
  grid.innerHTML = '<p class="muted skill-empty">正在读取技能…</p>';
  try {
    const data = await api("/api/skills?project_id=" + encodeURIComponent(state.projectId || ""));
    wsState.skills = data.skills || [];
    const usable = wsState.skills.filter((s) => s.enabled);
    const badge = wsEl("skill-count-badge");
    if (badge) badge.textContent = usable.length + " 个可用";
    if (!wsState.skills.length) {
      grid.innerHTML = '<p class="muted skill-empty">还没有技能。</p>';
      return;
    }
    const keep = wsState.skills.some((s) => s.name === wsState.selected && s.enabled);
    if (!keep) wsState.selected = usable.length ? usable[0].name : null;
    wsRenderSkills();
    wsFillForm();
  } catch (err) {
    grid.innerHTML = '<p class="muted skill-empty">读取技能失败：' + esc(err.message) + "</p>";
  }
}

function wsRenderSkills() {
  const grid = wsEl("skill-grid");
  if (!grid) return;
  grid.innerHTML = wsState.skills
    .map((skill) => {
      const kind = WS_KIND_LABELS[skill.kind] || skill.kind || "文本";
      const badges = ['<span class="mode-chip">' + esc(kind) + "</span>"];
      if (skill.builtin) badges.push('<span class="mode-chip">内置</span>');
      if (skill.project_id) badges.push('<span class="mode-chip">本项目</span>');
      if (!skill.enabled) badges.push('<span class="mode-chip">已停用</span>');
      const classes = ["skill-card"];
      if (skill.name === wsState.selected) classes.push("is-selected");
      if (!skill.enabled) classes.push("is-disabled");
      return (
        '<button type="button" class="' + classes.join(" ") + '" data-skill="' + esc(skill.name) + '"' +
        (skill.enabled ? "" : " disabled") + ">" +
        "<h4>" + esc(skill.name) + "</h4>" +
        "<p>" + esc(skill.description || "暂无说明") + "</p>" +
        '<div class="skill-meta">' + badges.join("") + "</div>" +
        "</button>"
      );
    })
    .join("");
}

function wsFillForm() {
  const skill = wsState.skills.find((s) => s.name === wsState.selected) || null;
  const nameInput = wsEl("skill-run-name");
  if (nameInput) nameInput.value = skill ? skill.name : "";
  const badge = wsEl("skill-selected-badge");
  if (badge) badge.textContent = skill ? WS_KIND_LABELS[skill.kind] || skill.kind : "未选择";
  const button = wsEl("skill-run-btn");
  if (button && !wsState.running) button.disabled = !skill;
}

function wsFillMembers() {
  const select = wsEl("skill-run-member");
  if (!select) return;
  const members = (state.bootstrap && state.bootstrap.members) || [];
  select.innerHTML =
    '<option value="">不指定</option>' +
    members
      .filter((member) => member.role !== "observer")
      .map((member) => '<option value="' + esc(member.id) + '">' + esc(member.name) + "（" + esc(member.role) + "）</option>")
      .join("");
}

// -------------------------------------------------------------------- run
function wsShowStatus(text, isError) {
  const box = wsEl("skill-run-status");
  if (!box) return;
  box.classList.remove("is-hidden");
  box.classList.toggle("is-error", Boolean(isError));
  box.innerHTML = esc(text).replace(/\n/g, "<br>");
}

function wsShowResult(result) {
  const box = wsEl("skill-run-status");
  if (!box) return;
  box.classList.remove("is-hidden");
  box.classList.remove("is-error");
  const full = String(result.text || "");
  const preview = full.length > 1400 ? full.slice(0, 1400) + "\n…（预览已截断，完整内容在下载文件里）" : full;
  const download = result.download_url
    ? '<a class="button subtle tiny" href="' + esc(result.download_url) + '" download>下载文件</a>'
    : "";
  box.innerHTML =
    '<div class="skill-result">' +
    '<div class="skill-result-head"><strong>' + esc(result.filename || "已生成文件") + "</strong>" +
    '<span class="muted">' + wsBytes(result.bytes) + " · 技能 " + esc(result.skill || "") + "</span>" +
    download +
    "</div>" +
    (preview ? '<pre class="skill-text">' + esc(preview) + "</pre>" : "") +
    "</div>";
}

async function wsRunSkill(event) {
  event.preventDefault();
  if (wsState.running) return;
  const name = wsState.selected;
  if (!name) {
    toast("先从左边的技能列表里选一个");
    return;
  }
  const instruction = (wsEl("skill-run-instruction")?.value || "").trim();
  const memberId = wsEl("skill-run-member")?.value || null;
  const button = wsEl("skill-run-btn");
  wsState.running = true;
  if (button) {
    button.disabled = true;
    button.textContent = "生成中…";
  }
  wsShowStatus("模型正在生成内容，可能要十几秒；完成后这里会出现下载链接。", false);
  try {
    const data = await api("/api/skills/" + encodeURIComponent(name) + "/run", {
      method: "POST",
      body: JSON.stringify({
        project_id: state.projectId,
        instruction: instruction,
        member_id: memberId,
      }),
    });
    wsShowResult(data.result || {});
    toast("已产出 " + ((data.result && data.result.filename) || "文件"));
    await wsLoadOutputs();
  } catch (err) {
    wsShowStatus("运行失败：" + err.message, true);
  } finally {
    wsState.running = false;
    if (button) {
      button.textContent = "运行技能";
      button.disabled = !wsState.selected;
    }
  }
}

// ----------------------------------------------------------------- outputs
async function wsLoadOutputs() {
  const list = wsEl("skill-outputs-list");
  if (!list) return;
  try {
    const data = await api(
      "/api/skill-outputs?project_id=" + encodeURIComponent(state.projectId || "") + "&limit=8"
    );
    const outputs = data.outputs || [];
    if (!outputs.length) {
      list.innerHTML = '<p class="muted skill-empty">还没有产出。运行一次技能后会出现在这里。</p>';
      return;
    }
    list.innerHTML = outputs
      .map((output) => {
        const meta =
          esc(output.skill_name) + " · " + wsBytes(output.bytes) + " · " + esc(wsTime(output.created_at)) +
          (output.exists ? "" : " · 文件已不在磁盘");
        return (
          '<div class="skill-output' + (output.exists ? "" : " is-missing") + '">' +
          '<div style="min-width:0;">' +
          '<div class="skill-output-name" title="' + esc(output.filename) + '">' + esc(output.filename) + "</div>" +
          '<div class="skill-output-meta">' + meta + "</div>" +
          "</div>" +
          (output.exists
            ? '<a class="button subtle tiny" href="' + esc(output.download_url) + '" download>下载</a>'
            : "") +
          "</div>"
        );
      })
      .join("");
  } catch (err) {
    list.innerHTML = '<p class="muted skill-empty">读取产出失败：' + esc(err.message) + "</p>";
  }
}

// ---------------------------------------------------------------- bindings
function wsBindEvents() {
  if (wsState.bound) return;
  wsState.bound = true;
  const grid = wsEl("skill-grid");
  if (grid) {
    grid.addEventListener("click", (event) => {
      const card = event.target.closest("button[data-skill]");
      if (!card || card.disabled) return;
      wsState.selected = card.dataset.skill;
      wsRenderSkills();
      wsFillForm();
    });
  }
  const form = wsEl("skill-run-form");
  if (form) form.addEventListener("submit", wsRunSkill);
  const refresh = wsEl("skill-refresh");
  if (refresh) refresh.addEventListener("click", () => wsLoadSkills());
  const outputsRefresh = wsEl("skill-outputs-refresh");
  if (outputsRefresh) outputsRefresh.addEventListener("click", () => wsLoadOutputs());
}

window.workspaceUI = {
  syncView: wsSyncView,
  enter: wsEnter,
  reload: wsReload,
};

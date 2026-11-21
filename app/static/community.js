/* TeamPlane v0.8.0 — 公共空间：参考资料库 / 产出成果仓库 / 草稿库
 * 组长端与成员端共用同一个页面，身份由 state.role 决定（roleOf(state.view)）。
 * 依赖 app.js 的全局：state / api / toast / esc / fmtDate / currentSpeaker
 */
const communityState = {
  projectId: "",
  tab: "docs",
  data: null,
  tasks: [],
  members: [],
  busy: false,
  bound: false,
  previews: new Map(),
  message: "",
  ledger: null,
  importRows: [],
  importNote: "",
  importUploadId: "",
  transfer: null,
};

const COMMUNITY_TABS = {
  docs: {
    label: "项目参考资料库",
    lead: "课程大纲、评分细则、参考文档都放这里。组长和成员都能上传，所有人可预览、下载。",
    eyebrow: "REFERENCE LIBRARY",
    title: "上传资料",
    hint: "支持 pdf / docx / xlsx / pptx 与纯文本，单个文件 ≤ 16 MiB。",
    submit: "上传资料",
  },
  deliverables: {
    label: "产出成果仓库",
    lead: "所有审阅过的成果集中在这里。组长提交的成果直接入库；成员提交先由 Agent 给建议，组长批阅同意后入仓。",
    eyebrow: "DELIVERABLES",
    title: "提交成果",
    hint: "成果入库后所有成员都能预览、下载。",
    submit: "提交成果",
  },
  ledger: {
    label: "项目流水",
    lead: "项目花钱、报销、经费入账都记在这里：每一笔写清类别、明细、金额、落实人，票据可以随时补传，谁都能看、能下载。",
    eyebrow: "PROJECT LEDGER",
    title: "记一笔",
    hint: "金额按元填写，系统按分入账，汇总不会出现小数点误差。",
    submit: "保存流水",
  },
  drafts: {
    label: "草稿库",
    lead: "草稿可以反复迭代：每一版都会保留，Agent 会附上这一版改了什么，谁都能下载后接着改。",
    eyebrow: "DRAFTS",
    title: "提交草稿",
    hint: "选「新建草稿」开始一份新的；选已有草稿则追加一个新版本。",
    submit: "提交草稿",
  },
};

function communityEl(id) {
  return document.getElementById(id);
}

function communityRole() {
  if (typeof roleOf === "function") return roleOf(state.view);
  return state.view === "member" ? "member" : "leader";
}

function communityMemberId() {
  return typeof currentSpeaker === "function" ? currentSpeaker() : null;
}

function communityBytes(size) {
  const value = Number(size || 0);
  if (value >= 1024 * 1024) return (value / 1024 / 1024).toFixed(1) + " MB";
  if (value >= 1024) return (value / 1024).toFixed(1) + " KB";
  return value + " B";
}

function communityTime(value) {
  return typeof fmtDate === "function" ? fmtDate(value) : String(value || "");
}

/* ------------------------------------------------------------------ 读取 */
async function communityLoad(force = false) {
  const pid = state.projectId;
  if (!pid) return;
  if (!force && communityState.projectId === pid && communityState.data) {
    communityRender();
    return;
  }
  const memberId = communityMemberId();
  const list = communityEl("community-list");
  if (list) list.innerHTML = '<p class="rail-empty">正在读取公共空间…</p>';
  try {
    const query = memberId ? "?member_id=" + encodeURIComponent(memberId) : "";
    const [data, dash, ledger] = await Promise.all([
      api("/api/projects/" + pid + "/community" + query),
      api("/api/projects/" + pid + "/dashboard").catch(() => null),
      api("/api/projects/" + pid + "/ledger" + query).catch(() => null),
    ]);
    communityState.projectId = pid;
    communityState.data = data;
    communityState.ledger = ledger;
    communityState.tasks = (dash && dash.tasks) || [];
    communityState.members = (dash && dash.members) || [];
    communityState.message = "";
    communityRender();
  } catch (error) {
    if (list) list.innerHTML = '<p class="rail-empty">' + esc(error.message) + "</p>";
  }
}

function communityEnter() {
  // 支持 ?community=ledger 这类深链接，方便直接定位到某个分区
  try {
    const wanted = new URLSearchParams(window.location.search).get("community");
    if (wanted && COMMUNITY_TABS[wanted]) communityState.tab = wanted;
  } catch (_) {
    /* 没有 URLSearchParams 就按默认页签 */
  }
  return communityLoad(false);
}

function communityReload() {
  return communityLoad(true);
}

/* ------------------------------------------------------------------ 渲染 */
function communityRender() {
  const data = communityState.data;
  if (!data) return;
  communityRenderTabs();
  communityRenderToolbar();
  const uploadForm = communityEl("community-upload-form");
  const ledgerForm = communityEl("ledger-form");
  const importForm = communityEl("ledger-import-form");
  if (communityState.tab === "ledger") {
    if (uploadForm) uploadForm.classList.add("is-hidden");
    if (ledgerForm) ledgerForm.classList.remove("is-hidden");
    if (importForm) importForm.classList.remove("is-hidden");
    communityRenderLedgerStats();
    communityRenderLedgerImport();
    communityRenderLedgerList();
    communityRenderLedgerForm();
    return;
  }
  if (uploadForm) uploadForm.classList.remove("is-hidden");
  if (ledgerForm) ledgerForm.classList.add("is-hidden");
  if (importForm) importForm.classList.add("is-hidden");
  communityEl("ledger-import-panel")?.classList.add("is-hidden");
  communityRenderStats();
  communityRenderList();
  communityRenderUpload();
}

function communityRenderTabs() {
  document.querySelectorAll("[data-community-tab]").forEach((button) => {
    const active = button.dataset.communityTab === communityState.tab;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-selected", active ? "true" : "false");
  });
  const lead = communityEl("community-lead");
  if (lead) lead.textContent = COMMUNITY_TABS[communityState.tab].lead;
}

function communityRenderStats() {
  const host = communityEl("community-stats");
  if (!host) return;
  const stats = (communityState.data && communityState.data.stats) || {};
  const rows = [
    ["参考资料", stats.docs || 0],
    ["已入库成果", stats.approved || 0],
    ["待确认成果", stats.pending || 0],
    ["草稿", stats.drafts || 0],
    ["草稿版本", stats.versions || 0],
  ];
  host.innerHTML =
    '<p class="eyebrow">AT A GLANCE</p><dl class="community-stat-list">' +
    rows.map(([name, value]) => "<div><dt>" + esc(name) + "</dt><dd>" + esc(value) + "</dd></div>").join("") +
    "</dl>";
}

function communityRenderToolbar() {
  const host = communityEl("community-toolbar");
  if (!host) return;
  const role = communityRole();
  host.innerHTML =
    '<span class="mode-chip">' + (role === "leader" ? "组长端视角" : "成员端视角") + "</span>" +
    '<button type="button" class="button subtle tiny" data-community-refresh>刷新</button>';
}

function communityRenderList() {
  const host = communityEl("community-list");
  if (!host) return;
  const data = communityState.data || {};
  const tab = communityState.tab;
  const items = (tab === "docs" ? data.docs : tab === "deliverables" ? data.deliverables : data.drafts) || [];
  if (!items.length) {
    const stats = data.stats || {};
    const totallyEmpty = !stats.docs && !stats.approved && !stats.pending && !stats.drafts;
    const hint =
      tab === "docs"
        ? "右边「上传资料」传课程大纲、评分细则、数据说明都行；传上来组长和成员都能预览下载，Agent 拆计划时也会引用。"
        : tab === "deliverables"
          ? "右边「提交成果」提交：组长提交直接入库，成员提交先由 Agent 给审阅建议，组长批阅同意后才入仓。"
          : "右边「提交草稿」提交第一版；之后在同一份草稿上提交新版本，每一版都会留着，并附上这一版改了什么。";
    host.innerHTML =
      '<div class="empty-state"><strong>这里还是空的</strong><p>' + esc(hint) + "</p>" +
      (totallyEmpty
        ? '<button type="button" class="button subtle tiny" data-community-sample>放一份示例内容</button>' +
          '<p class="community-hint">会生成 1 份参考资料、1 份成果、1 份两版草稿，随时可以自己删掉换成真的。</p>'
        : "") +
      "</div>";
    return;
  }
  host.innerHTML = items.map((item) => (tab === "docs" ? communityDocCard(item) : tab === "deliverables" ? communityDeliverableCard(item) : communityDraftCard(item))).join("");
  host.querySelectorAll("[data-community-preview]").forEach((button) => {
    const cached = communityState.previews.get(button.dataset.communityPreview);
    if (cached) communityShowPreview(button.dataset.communityPreview, cached);
  });
}

function communityTransferButton(kind, id, version = 0, label = "转发") {
  return '<button type="button" class="button subtle tiny" data-community-transfer="' + esc(kind) + '" data-community-transfer-id="' + esc(id) + '" data-community-transfer-version="' + esc(version) + '">' + esc(label) + "</button>";
}

function communityDocCard(doc) {
  const id = esc(doc.id);
  return '<article class="community-card">' +
    "<header><h3>" + esc(doc.title || doc.filename) + '</h3><span class="mode-chip">' +
    esc(doc.content_type || "文件") + " · " + esc(communityBytes(doc.size_bytes)) +
    (doc.char_count ? " · " + esc(doc.char_count) + " 字" : "") + "</span></header>" +
    '<p class="community-meta">' + esc(doc.uploaded_by_name || "成员") + " · " + esc(communityTime(doc.created_at)) + " · " + esc(doc.filename) + "</p>" +
    '<div class="community-actions">' +
    '<button type="button" class="button subtle tiny" data-community-preview="' + id + '" data-community-kind="docs">预览</button>' +
    '<a class="button subtle tiny" href="/api/community/docs/' + id + '/download" download>下载</a>' +
    communityTransferButton("docs", doc.id) +
    "</div>" +
    '<pre class="community-preview is-hidden" data-community-body="' + id + '"></pre>' +
    "</article>";
}

function communityAuthorLabel(item) {
  const names = (item.authors || []).map((author) => author && author.name).filter(Boolean);
  if (names.length) return names.join("、");
  return item.author_names || item.origin_member_name || item.submitted_by_name || "成员";
}

function communityDeliverableCard(item) {
  const id = esc(item.id);
  const stateLabels = { pending: "待组长确认", approved: "已入库", rejected: "未通过" };
  const statusClass = item.status === "approved" ? "is-approved" : item.status === "rejected" ? "is-rejected" : "is-pending";
  const ai = item.ai_summary
    ? '<div class="community-ai"><p class="eyebrow">AGENT 审阅建议</p><p>' + esc(item.ai_summary) + "</p>" +
      ((item.checks || []).length ? "<ul>" + item.checks.map((check) => "<li>" + esc(check) + "</li>").join("") + "</ul>" : "") +
      (item.ai_model ? '<small>模型：' + esc(item.ai_model) + "</small>" : "") + "</div>"
    : "";
  const review = item.can_review
    ? '<div class="community-review">' +
      '<input class="community-note" data-community-note="' + id + '" placeholder="批阅意见（可留空）" maxlength="500" />' +
      '<button type="button" class="button dark tiny" data-community-decide="' + id + '" data-community-approve="1">同意入库</button>' +
      '<button type="button" class="button subtle tiny" data-community-decide="' + id + '" data-community-approve="0">不入库</button>' +
      "</div>"
    : "";
  const reviewed = item.review_note
    ? '<p class="community-meta">批阅意见：' + esc(item.review_note) + "</p>"
    : "";
  return '<article class="community-card ' + statusClass + '">' +
    "<header><h3>" + esc(item.title || item.filename) + '</h3><span class="status-pill ' + statusClass + '">' + esc(stateLabels[item.status] || item.status) + "</span></header>" +
    '<p class="community-meta">作者 ' + esc(communityAuthorLabel(item)) + " · " + esc(communityTime(item.created_at)) + " · " + esc(item.filename) + " · " + esc(communityBytes(item.size_bytes)) + "</p>" +
    ai + reviewed +
    '<div class="community-actions">' +
    '<button type="button" class="button subtle tiny" data-community-preview="' + id + '" data-community-kind="deliverables">预览</button>' +
    '<a class="button subtle tiny" href="/api/community/deliverables/' + id + '/download" download>下载</a>' +
    communityTransferButton("deliverables", item.id) +
    "</div>" + review +
    '<pre class="community-preview is-hidden" data-community-body="' + id + '"></pre>' +
    "</article>";
}

function communityDraftCard(draft) {
  const id = esc(draft.id);
  const versions = draft.versions || [];
  const rows = versions.map((version) =>
    '<li class="community-version">' +
    '<div class="community-version-head"><strong>v' + esc(version.version) + "</strong>" +
    '<span class="community-meta">' + esc(version.uploaded_by_name || "成员") + " · " + esc(communityTime(version.created_at)) + " · " + esc(version.filename) + "</span></div>" +
    (version.note ? '<p class="community-version-note">' + esc(version.note) + "</p>" : "") +
    '<div class="community-actions">' +
    '<button type="button" class="button subtle tiny" data-community-preview="draft:' + id + ":" + esc(version.version) + '" data-community-kind="drafts" data-community-draft="' + id + '" data-community-version="' + esc(version.version) + '">预览</button>' +
    '<a class="button subtle tiny" href="/api/community/drafts/' + id + "/versions/" + esc(version.version) + '/download" download>下载</a>' +
    "</div>" +
    '<pre class="community-preview is-hidden" data-community-body="draft:' + id + ":" + esc(version.version) + '"></pre>' +
    "</li>"
  ).join("");
  return '<article class="community-card">' +
    "<header><h3>" + esc(draft.title || draft.id) + '</h3><span class="mode-chip">共 ' + esc(draft.current_version || versions.length) + " 版</span></header>" +
    '<p class="community-meta">发起人 ' + esc(draft.owner_name || "成员") + " · 最近更新 " + esc(communityTime(draft.updated_at)) + "</p>" +
    '<ul class="community-versions">' + rows + "</ul>" +
    '<div class="community-actions">' +
    '<button type="button" class="button dark tiny" data-community-newversion="' + id + '">在这份草稿上提交新版本</button>' +
    communityTransferButton("drafts", draft.id) +
    "</div>" +
    "</article>";
}

function communityRenderUpload() {
  const meta = COMMUNITY_TABS[communityState.tab];
  communityEl("community-upload-kind").value = communityState.tab;
  communityEl("community-upload-eyebrow").textContent = meta.eyebrow;
  communityEl("community-upload-title").textContent = meta.title;
  communityEl("community-upload-hint").textContent = communityState.message || meta.hint;
  communityEl("community-upload-submit").textContent = meta.submit;

  const taskWrap = communityEl("community-upload-task-wrap");
  const taskSelect = communityEl("community-upload-task");
  if (communityState.tab === "deliverables") {
    taskWrap.classList.remove("is-hidden");
    const mine = communityState.tasks.filter((task) => {
      const ownerId = task.owner_id || task.owner;
      return !ownerId || ownerId === communityMemberId() || communityRole() === "leader";
    });
    taskSelect.innerHTML = '<option value="">不指定任务</option>' +
      mine.map((task) => '<option value="' + esc(task.id) + '">' + esc(task.manifest_key || "") + " · " + esc(task.title) + "</option>").join("");
  } else {
    taskWrap.classList.add("is-hidden");
  }

  const draftWrap = communityEl("community-upload-draft-wrap");
  const draftSelect = communityEl("community-upload-draft-select");
  if (communityState.tab === "drafts") {
    draftWrap.classList.remove("is-hidden");
    const drafts = (communityState.data && communityState.data.drafts) || [];
    draftSelect.innerHTML = '<option value="">新建草稿</option>' +
      drafts.map((draft) => '<option value="' + esc(draft.id) + '">' + esc(draft.title) + "（当前 v" + esc(draft.current_version) + "）</option>").join("");
    communitySyncDraftMode();
  } else {
    draftWrap.classList.add("is-hidden");
    communityEl("community-upload-draft").value = "";
  }
}

/* 选「新建草稿」时标题可填；选已有草稿时标题自动沿用，不用再填一次。 */
function communitySyncDraftMode() {
  const select = communityEl("community-upload-draft-select");
  const nameWrap = communityEl("community-upload-name-wrap");
  const nameInput = communityEl("community-upload-name");
  if (!select || !nameWrap || !nameInput) return;
  const chosen = select.value;
  communityEl("community-upload-draft").value = chosen;
  const isNew = !chosen;
  nameWrap.classList.toggle("is-hidden", !isNew);
  nameInput.value = "";
  nameInput.placeholder = "例如：需求分析草稿";
}

/* ------------------------------------------------------------------ 操作 */
async function communityUpload(event) {
  event.preventDefault();
  if (communityState.busy) return;
  const pid = state.projectId;
  const memberId = communityMemberId();
  const kind = communityEl("community-upload-kind").value;
  const file = communityEl("community-upload-file").files[0];
  const title = communityEl("community-upload-name").value.trim();
  if (!memberId) {
    toast("还没有识别到你在这儿的身份，先选一次「成员端」或组长端");
    return;
  }
  if (!file) {
    toast("先选一个文件");
    return;
  }
  const body = new FormData();
  body.append("member_id", memberId);
  body.append("file", file);
  if (title && (kind !== "drafts" || !communityEl("community-upload-draft").value)) body.append("title", title);
  if (kind === "deliverables") body.append("task_id", communityEl("community-upload-task").value || "");
  if (kind === "drafts") {
    const draftId = communityEl("community-upload-draft").value;
    if (draftId) body.append("draft_id", draftId);
  }
  const button = communityEl("community-upload-submit");
  communityState.busy = true;
  button.disabled = true;
  try {
    const response = await fetch("/api/projects/" + pid + "/community/" + kind, { method: "POST", body });
    const text = await response.text();
    let payload = null;
    try {
      payload = text ? JSON.parse(text) : null;
    } catch (_) {
      payload = null;
    }
    if (!response.ok) throw new Error((payload && payload.detail) || "HTTP " + response.status);
    communityEl("community-upload-file").value = "";
    communityEl("community-upload-name").value = "";
    if (kind === "deliverables") {
      const item = payload && payload.deliverable;
      if (item && item.status === "approved") await communityLoad(true);
      else if (item) await communityLoad(true);
      communityState.message = "";
      toast(item && item.status === "approved" ? "成果已直接入库" : "成果已提交，等待组长确认入库");
    } else if (kind === "drafts") {
      const draft = payload && payload.draft;
      await communityLoad(true);
      toast(draft ? "草稿已保存到 v" + draft.current_version : "草稿已保存");
    } else {
      await communityLoad(true);
      toast("资料已上传");
    }
    communityState.busy = false;
    button.disabled = false;
    return;
  } catch (error) {
    toast("上传失败：" + error.message);
  } finally {
    communityState.busy = false;
    button.disabled = false;
  }
}

async function communityPreview(key, kind, draftId, version) {
  const body = document.querySelector('[data-community-body="' + key + '"]');
  const cached = communityState.previews.get(key);
  if (cached) {
    communityShowPreview(key, cached);
    return;
  }
  const url = kind === "drafts"
    ? "/api/community/drafts/" + draftId + "/versions/" + version + "/preview"
    : "/api/community/" + kind + "/" + key + "/preview";
  if (body) body.textContent = "正在读取正文…";
  try {
    const data = await api(url);
    const text = [data.note, data.text].filter(Boolean).join("\n\n") || "这个格式取不到正文，点下载看原件。";
    communityState.previews.set(key, text);
    communityShowPreview(key, text);
  } catch (error) {
    if (body) body.textContent = "读取失败：" + error.message;
  }
}

function communityShowPreview(key, text) {
  document.querySelectorAll('[data-community-body="' + key + '"]').forEach((node) => {
    node.textContent = text;
    node.classList.remove("is-hidden");
    const button = document.querySelector('[data-community-preview="' + key + '"]');
    if (button) button.textContent = "收起预览";
  });
}

async function communityDecide(id, approved) {
  const noteNode = document.querySelector('[data-community-note="' + id + '"]');
  const note = noteNode ? noteNode.value.trim() : "";
  try {
    await api("/api/community/deliverables/" + id + "/decide", {
      method: "POST",
      body: JSON.stringify({ member_id: communityMemberId(), approved: approved, note: note }),
    });
    toast(approved ? "已入库，所有成员都能看到" : "已标记为不入库");
    await communityLoad(true);
  } catch (error) {
    toast(error.message);
  }
}

function communityFindItem(kind, id) {
  const data = communityState.data || {};
  if (kind === "docs") return (data.docs || []).find((item) => item.id === id) || null;
  if (kind === "deliverables") return (data.deliverables || []).find((item) => item.id === id) || null;
  return (data.drafts || []).find((item) => item.id === id) || null;
}

function communityOpenTransfer(kind, id, version = 0) {
  const dialog = communityEl("transfer-dialog");
  const item = communityFindItem(kind, id);
  if (!dialog || !item) {
    toast("这条内容还没加载好，刷新一下再试");
    return;
  }
  const me = communityMemberId();
  communityState.transfer = { kind: kind, id: id, version: Number(version) || 0 };
  communityEl("transfer-title").textContent = "转发：" + (item.title || item.filename || "文件");
  const versionRow = kind === "drafts" && version
    ? " · v" + version
    : kind === "drafts" ? " · 最新版 v" + (item.current_version || 1) : "";
  communityEl("transfer-file").textContent = (item.filename || "文件") + versionRow;
  communityEl("transfer-note").value = "";
  const others = (communityState.members || []).filter((member) => member.id !== me);
  communityEl("transfer-members").innerHTML = others.length
    ? others.map((member) =>
        '<label class="transfer-member"><input type="checkbox" value="' + esc(member.id) + '"' +
        (member.role === "leader" ? " checked" : "") + " />" +
        "<span>" + esc(member.name) + (member.role === "leader" ? "（组长）" : "") + "</span></label>").join("")
    : '<p class="community-hint">这个项目还没有其他成员，先把分工批下来再转发。</p>';
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.setAttribute("open", "open");
}

function communityCloseTransfer() {
  const dialog = communityEl("transfer-dialog");
  if (!dialog) return;
  if (typeof dialog.close === "function") dialog.close();
  else dialog.removeAttribute("open");
  communityState.transfer = null;
}

async function communitySendTransfer(event) {
  event.preventDefault();
  const source = communityState.transfer;
  const memberId = communityMemberId();
  const pid = state.projectId;
  if (!source || !memberId || !pid) return;
  const recipients = Array.from(communityEl("transfer-members").querySelectorAll("input:checked"))
    .map((input) => input.value);
  if (!recipients.length) {
    toast("先勾选要发给谁");
    return;
  }
  const button = communityEl("transfer-send");
  button.disabled = true;
  try {
    const result = await api("/api/projects/" + pid + "/transfers/from-community", {
      method: "POST",
      body: JSON.stringify({
        member_id: memberId,
        kind: source.kind,
        item_id: source.id,
        version: source.version,
        recipients: recipients,
        note: communityEl("transfer-note").value.trim(),
      }),
    });
    const count = (result && result.transfers && result.transfers.length) || recipients.length;
    communityCloseTransfer();
    toast("已转发给 " + count + " 位成员，他们会在「沟通记录」里看到");
  } catch (error) {
    toast("转发失败：" + error.message);
  } finally {
    button.disabled = false;
  }
}

async function communitySeedSample() {
  const pid = communityState.projectId;
  const memberId = communityMemberId();
  if (!pid || !memberId) {
    toast("还没有识别到你在这儿的身份，先选一次「成员端」或组长端");
    return;
  }
  try {
    await api("/api/projects/" + pid + "/community/sample", {
      method: "POST",
      body: JSON.stringify({ member_id: memberId }),
    });
    toast("示例内容已放好，可以直接看三个页签");
    await communityLoad(true);
  } catch (error) {
    toast("放示例失败：" + error.message);
  }
}

function communitySetTab(tab) {
  if (!COMMUNITY_TABS[tab]) return;
  communityState.tab = tab;
  communityRender();
}

function communityNewVersion(draftId) {
  if (!communityState.data) return;
  communitySetTab("drafts");
  const select = communityEl("community-upload-draft-select");
  if (select) {
    select.value = draftId;
    communitySyncDraftMode();
  }
  communityEl("community-upload-file")?.focus();
  communityEl("community-upload-form")?.scrollIntoView({ block: "nearest", behavior: "smooth" });
}


/* ------------------------------------------------------------------ 项目流水 */
function communityMoney(cents) {
  const value = Number(cents || 0) / 100;
  return "¥" + value.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function communityLedgerData() {
  return communityState.ledger || { entries: [], categories: { expense: [], income: [] }, summary: {} };
}

function communityRenderLedgerStats() {
  const host = communityEl("community-stats");
  if (!host) return;
  const summary = communityLedgerData().summary || {};
  const rows = [
    ["收入", communityMoney(summary.income_cents)],
    ["支出", communityMoney(summary.expense_cents)],
    ["结余", communityMoney(summary.balance_cents)],
    ["票据", (summary.receipts || 0) + " 张"],
  ];
  const buckets = summary.by_category || [];
  host.innerHTML =
    '<p class="eyebrow">AT A GLANCE</p><dl class="community-stat-list">' +
    rows.map(([name, value]) => "<div><dt>" + esc(name) + "</dt><dd>" + esc(value) + "</dd></div>").join("") +
    "</dl>" +
    (buckets.length
      ? '<p class="eyebrow ledger-subtitle">按分类</p><ul class="ledger-category-list">' +
        buckets
          .map(
            (bucket) =>
              "<li><span>" + esc(bucket.kind_label) + " · " + esc(bucket.category) + "</span><b>" +
              esc(communityMoney(bucket.amount_cents)) + "</b></li>"
          )
          .join("") +
        "</ul>"
      : "");
}

function communityReceiptLinks(entry) {
  const receipts = entry.receipts || [];
  if (!receipts.length) return "";
  return (
    '<div class="ledger-receipts">' +
    receipts
      .map(
        (receipt) =>
          '<span class="ledger-receipt">' +
          '<a href="/api/ledger/receipts/' + encodeURIComponent(receipt.id) + '/download" target="_blank" rel="noopener">' +
          esc(receipt.filename) + "</a>" +
          '<button type="button" class="ledger-receipt-drop" data-ledger-receipt-delete="' + esc(receipt.id) + '" title="删掉这张票据">×</button>' +
          "</span>"
      )
      .join("") +
    "</div>"
  );
}

function communityLedgerCard(entry) {
  const kind = entry.kind === "income" ? "income" : "expense";
  return (
    '<article class="ledger-card is-' + kind + '">' +
    '<div class="ledger-card-head">' +
    '<span class="ledger-kind">' + esc(entry.kind_label || (kind === "income" ? "收入" : "支出")) + "</span>" +
    "<strong>" + esc(entry.title) + "</strong>" +
    '<span class="ledger-amount">' + (kind === "income" ? "+" : "−") + esc(communityMoney(entry.amount_cents)) + "</span>" +
    "</div>" +
    '<p class="ledger-meta">' +
    esc(entry.occurred_on || "") +
    (entry.category ? " · " + esc(entry.category) : "") +
    " · 落实人 " + esc(entry.owner_name || "未指定") +
    (entry.created_by_name && entry.created_by_name !== entry.owner_name ? " · 记账 " + esc(entry.created_by_name) : "") +
    "</p>" +
    (entry.note ? '<p class="ledger-note">' + esc(entry.note) + "</p>" : "") +
    communityReceiptLinks(entry) +
    '<div class="ledger-card-actions">' +
    '<label class="button subtle tiny ledger-attach">补票据<input type="file" data-ledger-attach="' + esc(entry.id) + '" hidden /></label>' +
    '<button type="button" class="button subtle tiny" data-ledger-delete="' + esc(entry.id) + '">删除</button>' +
    "</div>" +
    "</article>"
  );
}

function communityRenderLedgerList() {
  const host = communityEl("community-list");
  if (!host) return;
  const entries = communityLedgerData().entries || [];
  if (!entries.length) {
    host.innerHTML =
      '<div class="empty-state"><strong>还没有记账</strong>' +
      "<p>右边「记一笔流水」填类别、明细、金额和落实人；发票照片、PDF 收据都能一起传上来，之后也能补。</p>" +
      "</div>";
    return;
  }
  host.innerHTML = entries.map(communityLedgerCard).join("");
}

function communityRenderLedgerForm() {
  const ledger = communityLedgerData();
  const kindSelect = communityEl("ledger-kind");
  const categorySelect = communityEl("ledger-category");
  if (kindSelect && categorySelect) {
    const kind = kindSelect.value || "expense";
    const categories = (ledger.categories && ledger.categories[kind]) || [];
    const current = categorySelect.value;
    categorySelect.innerHTML = categories
      .map((category) => '<option value="' + esc(category) + '">' + esc(category) + "</option>")
      .join("");
    if (categories.includes(current)) categorySelect.value = current;
  }
  const dateInput = communityEl("ledger-date");
  if (dateInput && !dateInput.value) {
    const now = new Date();
    dateInput.value = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  }
  const ownerSelect = communityEl("ledger-owner");
  if (ownerSelect) {
    const current = ownerSelect.value;
    const members = communityState.members || [];
    ownerSelect.innerHTML = members
      .map(
        (member) =>
          '<option value="' + esc(member.id) + '">' + esc(member.name) +
          (member.role === "leader" ? "（组长）" : "") + "</option>"
      )
      .join("");
    const me = communityMemberId();
    const preferred = members.some((member) => member.id === current) ? current : me;
    if (members.some((member) => member.id === preferred)) ownerSelect.value = preferred;
  }
}

function communityLedgerStatus(text) {
  const hint = communityEl("ledger-hint");
  if (hint) hint.textContent = text;
}

async function communitySubmitLedger(event) {
  event.preventDefault();
  if (communityState.busy) return;
  const pid = state.projectId;
  const memberId = communityMemberId();
  if (!memberId) {
    toast("还没有识别到你在这儿的身份，先选一次「成员端」或组长端");
    return;
  }
  const payload = {
    member_id: memberId,
    kind: communityEl("ledger-kind").value,
    category: communityEl("ledger-category").value,
    title: communityEl("ledger-title").value.trim(),
    amount: communityEl("ledger-amount").value.trim(),
    occurred_on: communityEl("ledger-date").value,
    owner_id: communityEl("ledger-owner").value,
    note: communityEl("ledger-note").value.trim(),
  };
  if (!payload.title) {
    toast("先写清这笔是什么");
    communityEl("ledger-title").focus();
    return;
  }
  if (!payload.amount) {
    toast("填一下金额");
    communityEl("ledger-amount").focus();
    return;
  }
  const files = Array.from(communityEl("ledger-files").files || []);
  const button = communityEl("ledger-submit");
  communityState.busy = true;
  button.disabled = true;
  communityLedgerStatus("正在记账…");
  try {
    const created = await api("/api/projects/" + pid + "/ledger", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    const entry = (created && created.entry) || null;
    if (entry && files.length) {
      for (let index = 0; index < files.length; index += 1) {
        communityLedgerStatus("正在上传票据 " + (index + 1) + "/" + files.length + "…");
        await communityPostReceipt(entry.id, memberId, files[index]);
      }
    }
    communityEl("ledger-title").value = "";
    communityEl("ledger-amount").value = "";
    communityEl("ledger-note").value = "";
    communityEl("ledger-files").value = "";
    await communityLoad(true);
    toast(files.length ? "已记账，票据也传好了" : "已记账");
    communityLedgerStatus("记好了。金额按分入账，汇总立刻更新。");
  } catch (error) {
    toast("记账失败：" + error.message);
    communityLedgerStatus("记账失败：" + error.message);
  } finally {
    communityState.busy = false;
    button.disabled = false;
  }
}

function communityLedgerImportRow(row, index) {
  const members = communityState.members || [];
  const ownerOptions = '<option value="">未指定</option>' + members.map((member) =>
    '<option value="' + esc(member.id) + '"' + (member.id === row.owner_id ? " selected" : "") + ">" +
    esc(member.name) + (member.role === "leader" ? "（组长）" : "") + "</option>").join("");
  return '<div class="ledger-import-row' + (row.added ? " is-added" : "") + '" data-import-index="' + index + '">' +
    '<select class="ledger-import-kind" data-import-field="kind"><option value="expense"' + (row.kind === "expense" ? " selected" : "") + '>支出</option><option value="income"' + (row.kind === "income" ? " selected" : "") + ">收入</option></select>" +
    '<input class="ledger-import-title" data-import-field="title" maxlength="120" value="' + esc(row.title || "") + '" placeholder="明细" />' +
    '<input class="ledger-import-date" data-import-field="occurred_on" type="date" value="' + esc(row.occurred_on || "") + '" />' +
    '<input class="ledger-import-amount" data-import-field="amount" inputmode="decimal" value="' + esc(row.amount || "") + '" placeholder="金额" />' +
    '<input class="ledger-import-category" data-import-field="category" maxlength="40" value="' + esc(row.category || "") + '" placeholder="分类" />' +
    '<select class="ledger-import-owner" data-import-field="owner_id">' + ownerOptions + "</select>" +
    (row.added
      ? '<span class="ledger-import-done">已入账</span>'
      : '<button type="button" class="button dark tiny ledger-import-add" data-ledger-import-add="' + index + '">确认入账</button>') +
    (row.note ? '<p class="ledger-import-note">' + esc(row.note) + "</p>" : "") +
    "</div>";
}

function communityRenderLedgerImport() {
  const panel = communityEl("ledger-import-panel");
  if (!panel) return;
  const rows = communityState.importRows || [];
  if (!rows.length) {
    panel.classList.add("is-hidden");
    panel.innerHTML = "";
    return;
  }
  const pending = rows.filter((row) => !row.added).length;
  panel.classList.remove("is-hidden");
  panel.innerHTML =
    '<div class="ledger-import-head"><div><p class="eyebrow">IMPORT PREVIEW</p><h3>识别出 ' + rows.length + " 条，待确认 " + pending + ' 条</h3></div>' +
    '<button type="button" class="button subtle tiny" data-ledger-import-clear>清空识别结果</button></div>' +
    (communityState.importNote ? '<p class="community-hint">' + esc(communityState.importNote) + "</p>" : "") +
    '<div class="ledger-import-rows">' + rows.map(communityLedgerImportRow).join("") + "</div>" +
    (pending ? '<div class="ledger-import-actions"><button type="button" class="button dark tiny" data-ledger-import-all>全部确认入账（' + pending + " 条）</button></div>" : "");
}

function communityReadImportRow(index) {
  const host = communityEl("ledger-import-panel");
  const node = host ? host.querySelector('[data-import-index="' + index + '"]') : null;
  if (!node) return null;
  const value = (field) => {
    const input = node.querySelector('[data-import-field="' + field + '"]');
    return input ? String(input.value || "").trim() : "";
  };
  return {
    title: value("title"),
    occurred_on: value("occurred_on"),
    category: value("category"),
    amount: value("amount"),
    kind: value("kind") || "expense",
    owner_id: value("owner_id"),
  };
}

async function communityLedgerImportPreview(event) {
  event.preventDefault();
  if (communityState.busy) return;
  const pid = state.projectId;
  const memberId = communityMemberId();
  const file = communityEl("ledger-import-file")?.files?.[0];
  if (!memberId) {
    toast("还没有识别到你在这儿的身份，先选一次「成员端」或组长端");
    return;
  }
  if (!file) {
    toast("先选一份流水文件");
    return;
  }
  const button = communityEl("ledger-import-preview");
  communityState.busy = true;
  if (button) button.disabled = true;
  communityLedgerStatus("正在识别流水文件…");
  try {
    const body = new FormData();
    body.append("member_id", memberId);
    body.append("file", file);
    const response = await fetch("/api/projects/" + pid + "/ledger/import/preview", { method: "POST", body: body });
    const payload = await response.json().catch(() => null);
    if (!response.ok) throw new Error((payload && payload.detail) || "HTTP " + response.status);
    const rows = (payload && payload.rows) || [];
    communityState.importRows = rows.map((row) => Object.assign({ added: false }, row));
    communityState.importNote = [payload && payload.note, payload && payload.extract_note].filter(Boolean).join(" ");
    communityState.importUploadId = (payload && payload.upload_id) || "";
    communityRenderLedgerImport();
    communityEl("ledger-import-file").value = "";
    communityLedgerStatus(rows.length
      ? "识别出 " + rows.length + " 条，先核对再逐条入账；不确定的可以直接改。"
      : (communityState.importNote || "没识别出条目，换一份 CSV 或表格再试。"));
    if (!rows.length) toast("没识别出可入账的条目");
  } catch (error) {
    toast("识别失败：" + error.message);
    communityLedgerStatus("识别失败：" + error.message);
  } finally {
    communityState.busy = false;
    if (button) button.disabled = false;
  }
}

async function communityLedgerImportAdd(index, quiet = false) {
  const row = (communityState.importRows || [])[index];
  const memberId = communityMemberId();
  if (!row || row.added || !memberId) return false;
  const fields = communityReadImportRow(index);
  if (!fields || !fields.title) {
    toast("这一条还没写明细，先补一下");
    return false;
  }
  if (!fields.amount) {
    toast("这一条还没填金额");
    return false;
  }
  try {
    await api("/api/projects/" + state.projectId + "/ledger", {
      method: "POST",
      body: JSON.stringify({
        member_id: memberId,
        kind: fields.kind,
        category: fields.category,
        title: fields.title,
        amount: fields.amount,
        occurred_on: fields.occurred_on,
        owner_id: fields.owner_id,
        note: row.note || "",
      }),
    });
    row.added = true;
    row.title = fields.title;
    row.amount = fields.amount;
    await communityLoad(true);
    if (!quiet) toast("已入账：¥" + fields.amount);
    return true;
  } catch (error) {
    toast("入账失败：" + error.message);
    return false;
  }
}

async function communityLedgerImportAll() {
  const rows = communityState.importRows || [];
  let done = 0;
  for (let index = 0; index < rows.length; index += 1) {
    if (rows[index].added) continue;
    const ok = await communityLedgerImportAdd(index, true);
    if (ok) done += 1;
  }
  toast(done ? "已入账 " + done + " 条" : "没有需要入账的条目");
}

function communityLedgerImportClear() {
  communityState.importRows = [];
  communityState.importNote = "";
  communityState.importUploadId = "";
  communityRenderLedgerImport();
  communityLedgerStatus("已清空识别结果，没有写入任何流水。");
}

async function communityPostReceipt(entryId, memberId, file) {
  const body = new FormData();
  body.append("member_id", memberId);
  body.append("file", file);
  const response = await fetch("/api/ledger/" + entryId + "/receipts", { method: "POST", body });
  if (!response.ok) {
    let detail = "HTTP " + response.status;
    try {
      const payload = await response.json();
      detail = payload.detail || detail;
    } catch (_) {
      /* 保持状态码提示 */
    }
    throw new Error(detail);
  }
  return response.json();
}

async function communityAttachReceipt(entryId, file) {
  const memberId = communityMemberId();
  if (!memberId || !file) return;
  communityLedgerStatus("正在上传票据…");
  try {
    await communityPostReceipt(entryId, memberId, file);
    await communityLoad(true);
    toast("票据已补上");
  } catch (error) {
    toast("票据上传失败：" + error.message);
  }
}

async function communityDeleteEntry(entryId) {
  const memberId = communityMemberId();
  if (!memberId) return;
  if (!window.confirm("删掉这条流水？票据也会一起删掉，删了不能恢复。")) return;
  try {
    await api("/api/ledger/" + entryId + "?member_id=" + encodeURIComponent(memberId), { method: "DELETE" });
    await communityLoad(true);
    toast("已删除");
  } catch (error) {
    toast("删除失败：" + error.message);
  }
}

async function communityDeleteReceipt(receiptId) {
  const memberId = communityMemberId();
  if (!memberId) return;
  if (!window.confirm("删掉这张票据？")) return;
  try {
    await api("/api/ledger/receipts/" + receiptId + "?member_id=" + encodeURIComponent(memberId), { method: "DELETE" });
    await communityLoad(true);
    toast("票据已删除");
  } catch (error) {
    toast("删除失败：" + error.message);
  }
}

/* ------------------------------------------------------------------ 绑定 */
function communityBind() {
  if (communityState.bound) return;
  communityState.bound = true;
  document.addEventListener("click", (event) => {
    const tab = event.target.closest("[data-community-tab]");
    if (tab) {
      communitySetTab(tab.dataset.communityTab);
      return;
    }
    if (event.target.closest("[data-community-refresh]")) {
      communityLoad(true);
      return;
    }
    const preview = event.target.closest("[data-community-preview]");
    if (preview) {
      communityPreview(
        preview.dataset.communityPreview,
        preview.dataset.communityKind,
        preview.dataset.communityDraft,
        preview.dataset.communityVersion
      );
      return;
    }
    const decide = event.target.closest("[data-community-decide]");
    if (decide) {
      communityDecide(decide.dataset.communityDecide, decide.dataset.communityApprove === "1");
      return;
    }
    if (event.target.closest("[data-community-sample]")) {
      communitySeedSample();
      return;
    }
    const newer = event.target.closest("[data-community-newversion]");
    if (newer) {
      communityNewVersion(newer.dataset.communityNewversion);
      return;
    }
    const transfer = event.target.closest("[data-community-transfer]");
    if (transfer) {
      communityOpenTransfer(
        transfer.dataset.communityTransfer,
        transfer.dataset.communityTransferId,
        transfer.dataset.communityTransferVersion
      );
      return;
    }
    const importAdd = event.target.closest("[data-ledger-import-add]");
    if (importAdd) {
      communityLedgerImportAdd(Number(importAdd.dataset.ledgerImportAdd));
      return;
    }
    if (event.target.closest("[data-ledger-import-all]")) {
      communityLedgerImportAll();
      return;
    }
    if (event.target.closest("[data-ledger-import-clear]")) {
      communityLedgerImportClear();
      return;
    }
    if (event.target.closest("#transfer-cancel")) {
      communityCloseTransfer();
      return;
    }
    const dropEntry = event.target.closest("[data-ledger-delete]");
    if (dropEntry) {
      communityDeleteEntry(dropEntry.dataset.ledgerDelete);
      return;
    }
    const dropReceipt = event.target.closest("[data-ledger-receipt-delete]");
    if (dropReceipt) communityDeleteReceipt(dropReceipt.dataset.ledgerReceiptDelete);
  });
  document.addEventListener("change", (event) => {
    const attach = event.target.closest("[data-ledger-attach]");
    if (attach) {
      const file = attach.files && attach.files[0];
      if (file) communityAttachReceipt(attach.dataset.ledgerAttach, file);
      return;
    }
    if (event.target.closest("#ledger-kind")) communityRenderLedgerForm();
  });
  const ledgerForm = communityEl("ledger-form");
  if (ledgerForm) ledgerForm.addEventListener("submit", communitySubmitLedger);
  const importForm = communityEl("ledger-import-form");
  if (importForm) importForm.addEventListener("submit", communityLedgerImportPreview);
  const transferForm = communityEl("transfer-form");
  if (transferForm) transferForm.addEventListener("submit", communitySendTransfer);
  const form = communityEl("community-upload-form");
  if (form) form.addEventListener("submit", communityUpload);
  const draftSelect = communityEl("community-upload-draft-select");
  if (draftSelect) draftSelect.addEventListener("change", communitySyncDraftMode);
}

communityBind();

window.communityUI = {
  enter: communityEnter,
  reload: communityReload,
  setTab: communitySetTab,
};


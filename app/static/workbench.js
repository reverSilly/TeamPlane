/* TeamPlane v0.8.0 — Project Compiler & Member Profiles 工作台
 * 依赖 app.js 暴露的全局：state / api / toast / esc
 * 通过 window.workbench 与主视图切换联动，不侵入既有 leader/member 渲染。
 */
const wbState = {
  sessionId: null,
  session: null,
  dashboard: null,
};

function wbById(id) {
  return document.getElementById(id);
}

function wbProjectId() {
  return (typeof state !== "undefined" && state.projectId) || null;
}

function wbSyncExtraViews(view) {
  const profEl = wbById("profiles-view");
  const commEl = wbById("community-view");
  const setEl = wbById("settings-view");
  const peopleEl = wbById("people-view");
  if (profEl) profEl.classList.toggle("is-hidden", view !== "profiles");
  if (commEl) commEl.classList.toggle("is-hidden", view !== "community");
  if (setEl) setEl.classList.toggle("is-hidden", view !== "settings");
  if (peopleEl) peopleEl.classList.toggle("is-hidden", view !== "people");
}

async function wbEnter(view) {
  if (view === "profiles") await wbLoadProfilesView();
  if (view === "community") await window.communityUI?.enter();
  if (view === "settings") await window.settingsUI?.enter();
  if (view === "people") await window.peopleUI?.enter();
}

// ------------------------------------------------------- Member Profiles UI
// 别人看到的画像：只渲染对方勾了公开的字段，hidden 只显示条数，不泄露内容。
function wbRenderPublicPeople(people) {
  const host = wbById("people-public-list");
  if (!host) return;
  if (!people.length) {
    host.innerHTML = '<p class="muted">当前项目还没有成员。</p>';
    return;
  }
  host.innerHTML = people
    .map((person) => {
      const rows = (person.fields || [])
        .map((field) => `<div class="people-public-row"><span class="people-public-label">${esc(field.label)}</span><span>${esc(field.value)}</span></div>`)
        .join("");
      const summary = person.summary
        ? `<div class="people-public-row"><span class="people-public-label">AI 概括</span><span>${esc(person.summary)}</span></div>`
        : "";
      const hidden = person.hidden?.length
        ? `<p class="people-hint">还有 ${person.hidden.length} 项没有公开。</p>`
        : '<p class="people-hint">全部字段都已公开。</p>';
      return (
        '<article class="panel-sub">' +
          '<div class="people-field-head"><span>' + esc(person.member_name || person.member_id) + '</span>' +
            '<span class="people-agent-meta">' + esc(person.role === "leader" ? "组长" : "成员") + "</span></div>" +
          (rows || '<p class="people-hint">现在什么都还没公开。</p>') +
          summary + hidden +
        "</article>"
      );
    })
    .join("");
}

async function wbLoadProfilesView() {
  const pid = wbProjectId();
  if (!pid) return;
  try {
    const [dash, profData, peopleData] = await Promise.all([
      api(`/api/projects/${pid}/dashboard`),
      api(`/api/projects/${pid}/profiles`),
      api(`/api/projects/${pid}/people`),
    ]);
    wbRenderPublicPeople(peopleData.people || []);
    wbState.dashboard = dash;
    if (typeof renderHeader === "function") renderHeader(dash);

    const memberSel = wbById("profile-member-select");
    if (memberSel) {
      const members = (dash.members || []).filter((m) => m.role !== "observer");
      memberSel.innerHTML = members
        .map((m) => `<option value="${esc(m.id)}">${esc(m.name)}（${esc(m.role)}）</option>`)
        .join("");
    }

    const listEl = wbById("profiles-list");
    const profiles = profData.profiles || [];
    const byId = new Map(profiles.map((p) => [p.member_id, p]));
    const merged = (dash.members || [])
      .filter((m) => m.role !== "observer")
      .map((m) => byId.get(m.id) || { member_id: m.id, name: m.name, skills: [], preferred_roles: [], available_hours_per_week: m.available_hours });
    if (!merged.length) {
      listEl.innerHTML = '<p class="muted">当前项目还没有成员。</p>';
      return;
    }
    listEl.innerHTML = merged
      .map((p) => {
        const skills = (p.skills || [])
          .map((s) => `<span class="mode-chip" style="margin-right:4px;">${esc(s.skill)} · ${esc(s.source)}</span>`)
          .join("");
        const roles = (p.preferred_roles || []).join("、") || "未填写";
        const gh = p.external_links && p.external_links.github
          ? ` · <a href="${esc(p.external_links.github)}" target="_blank" rel="noopener">GitHub</a>`
          : "";
        return `
          <div class="task-card">
            <h4>${esc(p.name || p.member_id)} <span class="status-pill">${esc(p.available_hours_per_week ?? "?")}h/周</span></h4>
            <p class="muted">偏好角色：${esc(roles)}${gh}</p>
            ${p.bio ? `<p class="muted">${esc(p.bio)}</p>` : ""}
            ${(p.constraints || []).length ? `<p class="muted">约束：${esc(p.constraints.join("、"))}</p>` : ""}
            <div style="margin-top:6px;">${skills || '<span class="muted">暂无技能标签</span>'}</div>
          </div>`;
      })
      .join("");
  } catch (err) {
    toast(`加载成员画像失败：${err.message}`);
  }
}

function wbToggleProfileProviderFields() {
  const provider = wbById("profile-provider-select").value || "survey";
  wbById("profile-standard-fields").classList.toggle("is-hidden", provider === "github");
  wbById("profile-github-fields").classList.toggle("is-hidden", provider !== "github");
}

async function wbHandleProfileIngest(event) {
  event.preventDefault();
  const pid = wbProjectId();
  if (!pid) return;
  try {
    const memberId = wbById("profile-member-select").value;
    const provider = wbById("profile-provider-select").value;
    let payload = {};
    if (provider === "github") {
      payload = {
        username: wbById("profile-github-username").value.trim(),
        fetch_live: Boolean(wbById("profile-github-live").checked),
      };
    } else {
      const split = (id) =>
        (wbById(id).value || "")
          .split(/[,，]/)
          .map((s) => s.trim())
          .filter(Boolean);
      const notes = wbById("profile-notes-input").value.trim();
      payload = {
        skills: split("profile-skills-input"),
        preferred_roles: split("profile-roles-input"),
        available_hours_per_week: Number(wbById("profile-hours-input").value || 8),
        notes,
        bio: notes,
      };
    }
    await api(`/api/projects/${pid}/profiles/${memberId}/ingest`, {
      method: "POST",
      body: JSON.stringify({ provider, payload }),
    });
    toast("成员画像已更新");
    await wbLoadProfilesView();
  } catch (err) {
    toast(`更新画像失败：${err.message}`);
  }
}

// ----------------------------------------------------------------- Bindings
function wbBind() {
  const providerSel = wbById("profile-provider-select");
  if (providerSel) providerSel.addEventListener("change", wbToggleProfileProviderFields);
  const ingestForm = wbById("profile-ingest-form");
  if (ingestForm) ingestForm.addEventListener("submit", wbHandleProfileIngest);
}

function wbReload(view = state.view) {
  if (view === "profiles") return wbLoadProfilesView();
  if (view === "community") return window.communityUI?.reload?.();
  return Promise.resolve();
}

window.workbench = { syncExtraViews: wbSyncExtraViews, enter: wbEnter, reload: wbReload };

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", wbBind);
} else {
  wbBind();
}

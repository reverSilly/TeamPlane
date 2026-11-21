/* 我的画像 / Agent 画像。
 *
 * 两块内容服务同一件事：让 agent 知道「在跟谁说话」和「自己该以什么身份说话」。
 * 后端已经保证只有勾了「公开」的字段才会出现在别人眼里，这一层只负责把开关画出来，
 * 不做「全部公开」这类批量开关，避免误触。
 */
const peopleState = {
  projectId: null,
  memberId: null,
  person: null,
  people: [],
  agents: [],
  selected: "",
  tab: "me",
  loaded: false,
  busy: false,
};

const PEOPLE_HINTS = {
  call_name: "别人和 agent 都用这个称呼叫你",
  identity: "学院 / 专业 / 年级，或你在团队里的角色",
  bio: "一两句话说明你是谁，agent 会拿它调整措辞",
  availability: "例如：周三有实验课，晚上八点后才在线",
  habits: "例如：先自己试半小时再问人；习惯一次性把文档写完",
  style: "例如：先给结论再展开；不要一次给五个选项",
  boundaries: "例如：不接受临期改需求；别在群里 @我",
  goals: "例如：这学期想把原型和文档都做扎实",
};

function peopleEl(id) {
  return document.getElementById(id);
}

function peopleStatus(target, text, kind) {
  const el = peopleEl(target);
  if (!el) return;
  el.textContent = text || "";
  el.className = "settings-status" + (kind ? " is-" + kind : "");
}

async function peopleResolveMember() {
  if (peopleState.memberId) return peopleState.memberId;
  // currentSpeaker() 返回的是 member_id 字符串；bootstrap 里的 members 只覆盖
  // 第一个项目，所以拿不到时回落到该项目的 dashboard。
  const speaker = typeof currentSpeaker === "function" ? currentSpeaker() : "";
  if (speaker) {
    peopleState.memberId = speaker;
    return speaker;
  }
  const data = await api("/api/projects/" + encodeURIComponent(state.projectId) + "/dashboard");
  const role = typeof roleOf === "function" ? roleOf(state.view) : "leader";
  const members = data.members || [];
  const pick = role === "member"
    ? members.find((m) => m.role !== "leader") || members[0]
    : members.find((m) => m.role === "leader") || members[0];
  peopleState.memberId = pick?.id || "";
  return peopleState.memberId;
}

async function peopleLoad(force = false) {
  const projectId = state.projectId;
  if (!projectId) return;
  const memberId = await peopleResolveMember();
  if (!memberId) {
    peopleStatus("people-status", "还没找到你在这个项目里的成员身份。", "error");
    return;
  }
  if (!force && peopleState.loaded && peopleState.projectId === projectId && peopleState.memberId === memberId) {
    return;
  }
  peopleState.projectId = projectId;
  peopleState.busy = true;
  try {
    const base = "/api/projects/" + encodeURIComponent(projectId);
    const [person, people, agents] = await Promise.all([
      api(base + "/members/" + encodeURIComponent(memberId) + "/person"),
      api(base + "/people"),
      api("/api/agents/personas"),
    ]);
    peopleState.person = person.person || null;
    peopleState.people = people.people || [];
    peopleState.agents = agents.agents || [];
    peopleState.loaded = true;
    if (!peopleState.selected && peopleState.agents.length) {
      peopleState.selected = peopleState.agents[0].agent_key;
    }
  } catch (error) {
    peopleStatus("people-status", "读取画像失败：" + error.message, "error");
    return;
  } finally {
    peopleState.busy = false;
  }
  peopleRender();
}

function peopleRender() {
  peopleRenderTabs();
  peopleRenderFields();
  peopleRenderSummary();
  peopleRenderPublic();
  peopleRenderAgents();
  peopleRenderAgentForm();
}

function peopleRenderTabs() {
  document.querySelectorAll("[data-people-tab]").forEach((button) => {
    const active = button.dataset.peopleTab === peopleState.tab;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-selected", active ? "true" : "false");
  });
  document.querySelectorAll("[data-people-pane]").forEach((pane) => {
    pane.classList.toggle("is-hidden", pane.dataset.peoplePane !== peopleState.tab);
  });
}

function peopleRenderFields() {
  const host = peopleEl("people-fields");
  if (!host) return;
  const person = peopleState.person;
  if (!person) {
    host.innerHTML = '<p class="people-hint">还没有读到你的画像，点右上角刷新或稍后再试。</p>';
    return;
  }
  host.innerHTML = person.fields.map((field) => {
    const value = person.info?.[field.key] || "";
    const visible = Boolean(person.visibility?.[field.key]);
    const hint = PEOPLE_HINTS[field.key] || "";
    const multiline = ["habits", "style", "boundaries", "goals", "bio", "identity"].includes(field.key);
    const control = multiline
      ? '<textarea rows="2" maxlength="2000" data-person-input="' + field.key + '" placeholder="' + esc(hint) + '">' + esc(value) + "</textarea>"
      : '<input type="text" maxlength="2000" data-person-input="' + field.key + '" placeholder="' + esc(hint) + '" value="' + esc(value) + '" />';
    return (
      '<div class="people-field">' +
        '<div class="people-field-head">' +
          "<span>" + esc(field.label) + "</span>" +
          '<label class="people-toggle">' +
            '<input type="checkbox" data-person-visible="' + field.key + '"' + (visible ? " checked" : "") + " />" +
            "<span>公开</span>" +
          "</label>" +
        "</div>" +
        control +
      "</div>"
    );
  }).join("");
}

function peopleRenderSummary() {
  const person = peopleState.person;
  const box = peopleEl("people-summary");
  const meta = peopleEl("people-summary-model");
  if (!box) return;
  if (person?.summary) {
    box.textContent = person.summary;
    box.classList.remove("is-empty");
  } else {
    box.textContent = "还没生成。点「用 AI 概括」，让模型读一遍你的画像，写成两段「怎么跟你配合」。";
    box.classList.add("is-empty");
  }
  if (meta) {
    if (!person?.summary) meta.textContent = "";
    else if (person.summary_model === "manual") meta.textContent = "本地拼的摘要（没有接模型），点「用 AI 概括」可以让模型重写。";
    else meta.textContent = "由 " + person.summary_model + " 概括，保存后会随画像一起进提示词。";
  }
}

function peopleRenderPublic() {
  const host = peopleEl("people-public");
  if (!host) return;
  const mine = (peopleState.people || []).find((item) => item.member_id === peopleState.memberId);
  if (!mine) {
    host.innerHTML = '<p class="people-hint">还读不到。</p>';
    return;
  }
  const visible = mine.fields || [];
  const hidden = mine.hidden || [];
  const cards = visible.length
    ? visible.map((item) =>
        '<div class="people-public-row"><span class="people-public-label">' + esc(item.label) + "</span><span>" + esc(item.value) + "</span></div>"
      ).join("")
    : '<p class="people-hint">现在什么都还没公开，别人只能看到你的名字。</p>';
  const summary = mine.summary
    ? '<div class="people-public-row"><span class="people-public-label">AI 概括</span><span>' + esc(mine.summary) + "</span></div>"
    : "";
  const hiddenNote = hidden.length
    ? '<p class="people-hint">还有 ' + hidden.length + " 项没公开：" + esc(hidden.join("、")) + "。</p>"
    : '<p class="people-hint">所有字段都已公开。</p>';
  host.innerHTML = cards + summary + hiddenNote;
}

function peopleRenderAgents() {
  const host = peopleEl("people-agent-list");
  if (!host) return;
  if (!peopleState.agents.length) {
    host.innerHTML = '<p class="people-hint">还没读到 agent 列表。</p>';
    return;
  }
  host.innerHTML = peopleState.agents.map((agent) => {
    const active = agent.agent_key === peopleState.selected;
    const named = agent.call_name || agent.label;
    return (
      '<button type="button" class="people-agent-item' + (active ? " is-active" : "") + '" data-agent-key="' + esc(agent.agent_key) + '">' +
        '<strong>' + esc(named) + "</strong>" +
        '<span class="people-agent-meta">' + esc(agent.call_name ? agent.label : "还没设称呼") + (agent.wired ? "" : " · 未接线") + "</span>" +
        (agent.principles ? '<span class="people-agent-note">已设约定</span>' : "") +
      "</button>"
    );
  }).join("");
}

function peopleAgent() {
  return (peopleState.agents || []).find((item) => item.agent_key === peopleState.selected) || null;
}

function peopleRenderAgentForm() {
  const agent = peopleAgent();
  const nameEl = peopleEl("people-agent-name");
  const eyebrowEl = peopleEl("people-agent-eyebrow");
  if (nameEl) nameEl.textContent = agent ? agent.label : "先选左边的 agent";
  if (eyebrowEl) eyebrowEl.textContent = agent ? agent.agent_key.toUpperCase() : "AGENT";
  const call = peopleEl("people-agent-call");
  const tone = peopleEl("people-agent-tone");
  const principles = peopleEl("people-agent-principles");
  if (call) call.value = agent?.call_name || "";
  if (tone) tone.value = agent?.tone || "";
  if (principles) principles.value = agent?.principles || "";
}

function peopleReadFields() {
  const info = {};
  const visibility = {};
  document.querySelectorAll("[data-person-input]").forEach((input) => {
    info[input.dataset.personInput] = input.value.trim();
  });
  document.querySelectorAll("[data-person-visible]").forEach((box) => {
    visibility[box.dataset.personVisible] = box.checked;
  });
  return { info, visibility };
}

async function peopleSave() {
  if (!peopleState.projectId || !peopleState.memberId || peopleState.busy) return;
  peopleState.busy = true;
  peopleStatus("people-status", "保存中…", "");
  try {
    const { info, visibility } = peopleReadFields();
    const data = await api(
      "/api/projects/" + encodeURIComponent(peopleState.projectId) + "/members/" + encodeURIComponent(peopleState.memberId) + "/person",
      { method: "PATCH", body: JSON.stringify({ info, visibility }) }
    );
    peopleState.person = data.person || peopleState.person;
    const people = await api("/api/projects/" + encodeURIComponent(peopleState.projectId) + "/people");
    peopleState.people = people.people || [];
    peopleStatus("people-status", "已保存。下次提问时 agent 会按这份画像跟你配合。", "ok");
  } catch (error) {
    peopleStatus("people-status", "保存失败：" + error.message, "error");
  } finally {
    peopleState.busy = false;
  }
  peopleRenderSummary();
  peopleRenderPublic();
}

async function peopleSummarize() {
  if (!peopleState.projectId || !peopleState.memberId || peopleState.busy) return;
  peopleState.busy = true;
  peopleStatus("people-status", "先把当前填写保存下来…", "");
  try {
    const { info, visibility } = peopleReadFields();
    const base = "/api/projects/" + encodeURIComponent(peopleState.projectId) + "/members/" + encodeURIComponent(peopleState.memberId);
    await api(base + "/person", { method: "PATCH", body: JSON.stringify({ info, visibility }) });
    peopleStatus("people-status", "模型正在读你的画像…", "");
    const data = await api(base + "/person/summarize", { method: "POST" });
    peopleState.person = data.person || peopleState.person;
    const people = await api("/api/projects/" + encodeURIComponent(peopleState.projectId) + "/people");
    peopleState.people = people.people || [];
    peopleStatus("people-status", "概括好了，看一眼右边；不满意可以改完再生成一次。", "ok");
  } catch (error) {
    peopleStatus("people-status", "概括失败：" + error.message, "error");
  } finally {
    peopleState.busy = false;
  }
  peopleRenderFields();
  peopleRenderSummary();
  peopleRenderPublic();
}

async function peopleSaveAgent() {
  const agent = peopleAgent();
  if (!agent || peopleState.busy) return;
  peopleState.busy = true;
  peopleStatus("people-agent-status", "保存中…", "");
  try {
    const data = await api("/api/agents/personas/" + encodeURIComponent(agent.agent_key), {
      method: "PATCH",
      body: JSON.stringify({
        call_name: peopleEl("people-agent-call")?.value.trim() || "",
        tone: peopleEl("people-agent-tone")?.value.trim() || "",
        principles: peopleEl("people-agent-principles")?.value.trim() || "",
      }),
    });
    peopleState.agents = peopleState.agents.map((item) =>
      item.agent_key === data.agent.agent_key ? data.agent : item
    );
    peopleStatus("people-agent-status", "已保存。下次它接活时就会带上这些约定。", "ok");
  } catch (error) {
    peopleStatus("people-agent-status", "保存失败：" + error.message, "error");
  } finally {
    peopleState.busy = false;
  }
  peopleRenderAgents();
  peopleRenderAgentForm();
}

function peopleSetTab(tab) {
  peopleState.tab = tab === "agents" ? "agents" : "me";
  peopleRender();
}

function peopleBind() {
  document.addEventListener("click", (event) => {
    const tab = event.target.closest?.("[data-people-tab]");
    if (tab) {
      peopleSetTab(tab.dataset.peopleTab);
      return;
    }
    const agentButton = event.target.closest?.("[data-agent-key]");
    if (agentButton) {
      peopleState.selected = agentButton.dataset.agentKey;
      peopleRenderAgents();
      peopleRenderAgentForm();
      peopleStatus("people-agent-status", "", "");
    }
  });
  peopleEl("people-save")?.addEventListener("click", peopleSave);
  peopleEl("people-summarize")?.addEventListener("click", peopleSummarize);
  peopleEl("people-agent-save")?.addEventListener("click", peopleSaveAgent);
}

async function peopleEnter() {
  peopleState.memberId = "";
  // 支持 ?people=agents 直接打开 Agent 画像，方便截图与分享链接。
  const want = new URLSearchParams(window.location.search).get("people");
  if (want === "agents" || want === "me") peopleState.tab = want;
  await peopleLoad(false);
}

window.peopleUI = { enter: peopleEnter, reload: () => peopleLoad(true), setTab: peopleSetTab };

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", peopleBind);
} else {
  peopleBind();
}

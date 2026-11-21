/* 对话里的工具架：把技能、其他 agent、MCP 服务、插件摆到提问框旁边。
 *
 * 为什么放在前端做而不是只在设置里点：用户常常是「问一句话」的当下才知道
 * 要用哪个技能 —— 让他跳去别的页签再回来，问题就凉了。这里的勾选会随这条
 * 提问一起发出去（body.use），后端把它写成一条明确的指令，能调用的必须真调用。
 */
(function () {
  "use strict";

  const STORAGE_KEY = "tp.chat-tools.v1";
  const CATS = [
    {key:"skills", label:"技能", hint:"run_skill", endpoint:"/api/skills", pick:(data) => (data.skills || []).map((s) => ({value:s.name, label:s.name, note:s.kind || ""}))},
    {key:"agents", label:"agent", hint:"ask_agent", endpoint:"/api/agents", pick:(data) => (data.agents || []).filter((a) => a.wired !== false).map((a) => ({value:a.name, label:a.label || a.name, note:a.wired === false ? "未接" : ""}))},
    {key:"mcp", label:"MCP 服务", hint:"call_mcp_tool", endpoint:"/api/mcp/servers", pick:(data) => (data.servers || []).map((s) => ({value:s.name, label:s.name, note:s.tool_count ? s.tool_count + " 个工具" : (s.status || "")}))},
    {key:"plugins", label:"插件", hint:"test_plugin", endpoint:"/api/plugins", pick:(data) => (data.plugins || []).map((p) => ({value:p.name, label:p.label || p.name, note:p.enabled ? "" : "停用"}))},
  ];

  const state = {options:{}, selection:{skills:[], agents:[], mcp:[], plugins:[]}, loaded:false, busy:false};

  function el(id) { return document.getElementById(id); }

  function loadSelection() {
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      const saved = JSON.parse(raw) || {};
      CATS.forEach((cat) => {
        const list = saved[cat.key];
        if (Array.isArray(list)) state.selection[cat.key] = list.filter((x) => typeof x === "string").slice(0, 12);
      });
    } catch (_) { /* 存储损坏就当没选过 */ }
  }

  function saveSelection() {
    try { window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state.selection)); } catch (_) { /* 隐私模式 */ }
  }

  async function load(force) {
    if (state.busy) return;
    if (state.loaded && !force) { render(); return; }
    state.busy = true;
    try {
      const results = await Promise.all(CATS.map((cat) => api(cat.endpoint).catch(() => null)));
      CATS.forEach((cat, index) => {
        const data = results[index];
        state.options[cat.key] = data ? cat.pick(data) : [];
      });
      state.loaded = true;
    } finally {
      state.busy = false;
      render();
    }
  }

  function summary() {
    const parts = [];
    CATS.forEach((cat) => {
      const picked = state.selection[cat.key] || [];
      if (picked.length) parts.push(cat.label + " " + picked.join("、"));
    });
    return parts.length ? "这次点名： " + parts.join("；") : "这次不点名工具，由 Agent 自己判断要不要调";
  }

  function renderOne(rack) {
    const body = rack.querySelector("[data-tool-rack-body]");
    const note = rack.querySelector("[data-tool-rack-summary]");
    if (!body) return;
    if (note) {
      note.textContent = summary();
      note.classList.toggle("is-picked", Object.values(state.selection).some((list) => list.length));
    }
    body.innerHTML = CATS.map((cat) => {
      const options = state.options[cat.key] || [];
      if (!options.length) return "";
      const chips = options.map((item) => {
        const on = state.selection[cat.key].includes(item.value);
        return `<button type="button" class="tool-chip${on ? " is-on" : ""}" data-tool-cat="${esc(cat.key)}" data-tool-value="${esc(item.value)}" title="${esc(cat.hint)}">${esc(item.label)}${item.note ? `<span class="tool-chip-note">${esc(item.note)}</span>` : ""}</button>`;
      }).join("");
      return `<div class="tool-group"><p class="tool-group-head">${esc(cat.label)}<span>${esc(cat.hint)}</span></p><div class="tool-chips">${chips}</div></div>`;
    }).join("") || `<p class="tool-empty">工具清单还没加载出来，点「刷新」再试。</p>`;
  }

  function render() {
    document.querySelectorAll("[data-tool-rack]").forEach(renderOne);
  }

  function toggle(cat, value) {
    if (!CATS.some((item) => item.key === cat)) return;
    const list = state.selection[cat];
    const at = list.indexOf(value);
    if (at >= 0) list.splice(at, 1);
    else if (list.length < 12) list.push(value);
    saveSelection();
    render();
  }

  function clear() {
    CATS.forEach((cat) => { state.selection[cat.key] = []; });
    saveSelection();
    render();
  }

  function current() {
    const use = {};
    let any = false;
    CATS.forEach((cat) => {
      const picked = state.selection[cat.key] || [];
      if (picked.length) { use[cat.key] = picked.slice(); any = true; }
    });
    return any ? use : null;
  }

  function bind() {
    document.addEventListener("click", (event) => {
      const chip = event.target.closest("[data-tool-cat]");
      if (chip) {
        event.preventDefault();
        toggle(chip.dataset.toolCat, chip.dataset.toolValue);
        return;
      }
      const toggleBtn = event.target.closest("[data-tool-rack-toggle]");
      if (toggleBtn) {
        event.preventDefault();
        const rack = toggleBtn.closest("[data-tool-rack]");
        const body = rack && rack.querySelector("[data-tool-rack-body]");
        if (body) {
          body.classList.toggle("is-hidden");
          toggleBtn.textContent = body.classList.contains("is-hidden") ? "选择工具" : "收起";
          if (!body.classList.contains("is-hidden")) load(false);
        }
        return;
      }
      const clearBtn = event.target.closest("[data-tool-rack-clear]");
      if (clearBtn) { event.preventDefault(); clear(); }
    });
  }

  function boot() {
    loadSelection();
    bind();
    render();
    load(false);
  }

  window.addEventListener("load", boot);

  window.chatTools = {load, render, current, summary, clear};
})();

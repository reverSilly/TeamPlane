/* TeamPlane v0.8.0 — 右侧工作台（dock）：对话 / 技能 / 插件 / MCP
 * 依赖 app.js 暴露的全局：state / api / toast / esc
 * 对话区复用 app.js + conversation.js 的组长/成员助手面板（整块 DOM 迁入，id 不变）。
 */
const dockState = {
  tab: "chat",
  plugins: null,
  mcp: null,
  sjtu: null,
  runtime: null,
  bound: false,
  collapsed: false,
  busy: {},
};

const DOCK_VIEW_META = {
  leader: { title: "组长工作台", eyebrow: "LEADER WORKSPACE" },
  member: { title: "成员工作台", eyebrow: "MEMBER WORKSPACE" },
  community: { title: "公共空间", eyebrow: "SHARED SPACE" },
  profiles: { title: "成员画像", eyebrow: "MEMBER PROFILES" },
  settings: { title: "设置", eyebrow: "SETTINGS" },
  people: { title: "我的画像", eyebrow: "MY PROFILE" },
};

function dockEl(id) {
  return document.getElementById(id);
}

function dockActivate(tab) {
  dockState.tab = tab;
  document.querySelectorAll(".dock-tab").forEach((button) => {
    button.classList.toggle("is-active", button.dataset.dock === tab);
  });
  document.querySelectorAll(".dock-pane").forEach((pane) => {
    pane.classList.toggle("is-hidden", pane.dataset.pane !== tab);
  });
  if (tab === "chat") dockSyncChat();
  if (tab === "skills") window.workspaceUI?.enter();
  if (tab === "plugins") {
    dockLoadPlugins();
    dockLoadRuntime();
  }
  if (tab === "mcp") dockLoadMcp();
  if (tab === "sjtu") dockLoadSjtu();
}

function dockCollapse() {
  dockState.collapsed = !dockState.collapsed;
  const dock = dockEl("dock");
  dock.classList.toggle("dock-collapsed", dockState.collapsed);
  const toggle = dockEl("dock-toggle");
  toggle.textContent = dockState.collapsed ? "«" : "»";
  toggle.title = dockState.collapsed ? "展开工作台" : "收起工作台";
}

function dockSyncView(view) {
  const meta = DOCK_VIEW_META[view];
  if (meta) {
    const title = dockEl("topbar-title");
    const eyebrow = dockEl("topbar-eyebrow");
    if (title) title.textContent = meta.title;
    if (eyebrow) eyebrow.textContent = meta.eyebrow;
  }
  dockSyncChat();
}

function dockSyncChat() {
  // 助手跟身份走：组长端所有页面共用组长助手，成员端共用成员助手。
  const role = typeof roleOf === "function" ? roleOf(state.view) : state.view;
  document.querySelectorAll(".dock-copilot").forEach((panel) => {
    panel.classList.toggle("is-hidden", panel.dataset.copilot !== role);
  });
  const empty = dockEl("dock-chat-empty");
  if (empty) {
    empty.classList.add("is-hidden");
    const hint = empty.querySelector("h3");
    if (hint) hint.textContent = role === "member" ? "成员任务助手" : "组长任务助手";
  }
}

/* ------------------------------------------------------------------ plugins */
async function dockLoadPlugins(force = false) {
  const list = dockEl("dock-plugins-list");
  if (!list) return;
  if (dockState.plugins && !force) {
    dockRenderPlugins();
    return;
  }
  list.innerHTML = '<p class="rail-empty">正在读取插件…</p>';
  try {
    const data = await api("/api/plugins");
    dockState.plugins = data.plugins || [];
    dockRenderPlugins();
  } catch (error) {
    list.innerHTML = `<p class="rail-empty">${esc(error.message)}</p>`;
  }
}

function dockRenderPlugins() {
  const list = dockEl("dock-plugins-list");
  const plugins = dockState.plugins || [];
  const cards = plugins
    .map(
      (plugin) => `<article class="dock-card ${plugin.enabled ? "" : "is-off"}">
        <div class="dock-card-top">
          <strong>${esc(plugin.label || plugin.name)}</strong>
          <label class="dock-switch">
            <input type="checkbox" data-dock-toggle="plugin" data-id="${esc(plugin.id)}"
              ${plugin.enabled ? "checked" : ""} ${plugin.always_on ? "disabled" : ""} />
            ${plugin.always_on ? "常开" : plugin.enabled ? "启用" : "停用"}
          </label>
        </div>
        <p>${esc(plugin.description || "还没有说明")}</p>
        <div class="dock-meta">
          <span>${esc(plugin.name)}</span><span>${esc(plugin.kind)}</span>
          <span>状态 ${esc(plugin.status || "unknown")}</span>
          ${plugin.builtin ? "<span>内置</span>" : ""}
        </div>
        ${plugin.last_error ? `<p class="dock-error">${esc(plugin.last_error)}</p>` : ""}
        <button class="button subtle tiny" type="button" data-dock-test="plugin" data-id="${esc(plugin.id)}">测试投递</button>
      </article>`
    )
    .join("");
  list.innerHTML = `
    ${cards || '<p class="rail-empty">还没有插件。</p>'}
    <form class="rail-form" id="dock-plugin-form" style="margin-top:4px">
      <input name="name" placeholder="插件标识（英文，如 wecom_bot）" required />
      <input name="label" placeholder="显示名（如 企业微信群机器人）" />
      <textarea name="description" rows="2" placeholder="这个通道把消息投到哪里"></textarea>
      <input name="config" placeholder='配置 JSON，例如 {"webhook_url": "https://…"}' />
      <div class="rail-form-actions">
        <button type="submit" class="button dark tiny">添加插件</button>
      </div>
    </form>`;
  dockBindPlugins();
}

function dockBindPlugins() {
  const form = dockEl("dock-plugin-form");
  if (!form) return;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = new FormData(form);
    let config = {};
    const raw = String(data.get("config") || "").trim();
    if (raw) {
      try {
        config = JSON.parse(raw);
      } catch {
        toast("配置不是合法 JSON");
        return;
      }
    }
    const button = form.querySelector('[type="submit"]');
    button.disabled = true;
    try {
      await api("/api/plugins", {
        method: "POST",
        body: JSON.stringify({
          name: String(data.get("name") || "").trim(),
          label: String(data.get("label") || "").trim(),
          description: String(data.get("description") || "").trim(),
          kind: "channel",
          config,
        }),
      });
      toast("插件已添加");
      await dockLoadPlugins(true);
    } catch (error) {
      toast(error.message);
    } finally {
      button.disabled = false;
    }
  });
}

/* ---------------------------------------------------------------------- mcp */
async function dockLoadMcp(force = false) {
  const list = dockEl("dock-mcp-list");
  if (!list) return;
  if (dockState.mcp && !force) {
    dockRenderMcp();
    return;
  }
  list.innerHTML = '<p class="rail-empty">正在读取 MCP 服务…</p>';
  try {
    const data = await api("/api/mcp/servers");
    dockState.mcp = data.servers || [];
    dockRenderMcp();
  } catch (error) {
    list.innerHTML = `<p class="rail-empty">${esc(error.message)}</p>`;
  }
}

function dockRenderMcp() {
  const list = dockEl("dock-mcp-list");
  const servers = dockState.mcp || [];
  const cards = servers
    .map((server) => `<article class="dock-card ${server.enabled ? "" : "is-off"}">
      <div class="dock-card-top">
        <strong>${esc(server.name)}</strong>
        <label class="dock-switch">
          <input type="checkbox" data-dock-toggle="mcp" data-id="${esc(server.id)}"
            ${server.enabled ? "checked" : ""} />
          ${server.enabled ? "启用" : "停用"}
        </label>
      </div>
      <div class="dock-meta">
        <span>${esc(server.zone)}</span><span>${esc(server.transport)}</span>
        <span>状态 ${esc(server.status || "unknown")}</span>
        <span>${server.tools?.length || 0} 个工具</span>
      </div>
      <p>${esc(server.url || server.command || "未配置地址")}</p>
      ${server.last_error ? `<p class="dock-error">${esc(server.last_error)}</p>` : ""}
      <div class="dock-card-actions">
        <button class="button subtle tiny" type="button" data-dock-test="mcp" data-id="${esc(server.id)}">连接探测</button>
        ${server.builtin ? "" : `<button class="button subtle tiny" type="button" data-dock-delete="mcp" data-id="${esc(server.id)}">删除</button>`}
      </div>
    </article>`)
    .join("");
  list.innerHTML = `
    ${cards || '<p class="rail-empty">还没有 MCP 服务。交大教学 MCP 在「交大」页签一键接入；这里可以登记任意标准 MCP 服务。</p>'}
    <form class="rail-form" id="dock-mcp-form" style="margin-top:4px">
      <input name="name" placeholder="服务标识（英文，如 sjtu_tools）" required />
      <input name="url" placeholder="https://… 或 stdio 命令" />
      <select name="transport">
        <option value="http">HTTP (streamable)</option>
        <option value="sse">SSE</option>
        <option value="stdio">stdio</option>
      </select>
      <div class="rail-form-actions">
        <button type="submit" class="button dark tiny">登记 MCP 服务</button>
      </div>
    </form>`;
  dockBindMcp();
}

function dockBindMcp() {
  const form = dockEl("dock-mcp-form");
  if (!form) return;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const transport = String(data.get("transport") || "http");
    const location = String(data.get("url") || "").trim();
    const button = form.querySelector('[type="submit"]');
    button.disabled = true;
    try {
      await api("/api/mcp/servers", {
        method: "POST",
        body: JSON.stringify({
          name: String(data.get("name") || "").trim(),
          transport,
          zone: "custom",
          url: transport === "stdio" ? "" : location,
          command: transport === "stdio" ? location : "",
        }),
      });
      toast("MCP 服务已登记，可点「连接探测」验证");
      await dockLoadMcp(true);
    } catch (error) {
      toast(error.message);
    } finally {
      button.disabled = false;
    }
  });
}

/* ------------------------------------------------------------------ actions */
async function dockToggle(kind, id, enabled) {
  try {
    const path = kind === "plugin" ? "/api/plugins/" : "/api/mcp/servers/";
    await api(path + id, { method: "PATCH", body: JSON.stringify({ enabled }) });
    toast(enabled ? "已启用" : "已停用");
    if (kind === "plugin") await dockLoadPlugins(true);
    else await dockLoadMcp(true);
  } catch (error) {
    toast(error.message);
    if (kind === "plugin") await dockLoadPlugins(true);
    else await dockLoadMcp(true);
  }
}

async function dockRunTest(kind, id, button) {
  button.disabled = true;
  const original = button.textContent;
  button.textContent = kind === "plugin" ? "测试中…" : "连接中…";
  try {
    const result =
      kind === "plugin"
        ? await api(`/api/plugins/${id}/test`, { method: "POST" })
        : await api(`/api/mcp/servers/${id}/probe`, { method: "POST" });
    if (kind === "plugin") {
      toast(result.ok ? "投递测试通过" : `投递失败：${result.error || "未知原因"}`);
      await dockLoadPlugins(true);
    } else if (result.ok) {
      toast(`连接成功，发现 ${result.tools?.length || 0} 个工具`);
      await dockLoadMcp(true);
    } else {
      toast(`连接失败：${result.error || "未知原因"}`);
      await dockLoadMcp(true);
    }
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

async function dockDeleteMcp(id) {
  if (!window.confirm("删除这个 MCP 服务？")) return;
  try {
    await api(`/api/mcp/servers/${id}`, { method: "DELETE" });
    toast("已删除");
    await dockLoadMcp(true);
  } catch (error) {
    toast(error.message);
  }
}

async function dockLoadRuntime(force = false) {
  const box = dockEl("dock-runtime");
  if (!box) return;
  if (dockState.runtime && !force) {
    dockRenderRuntime();
    return;
  }
  try {
    const data = await api("/api/runtime");
    dockState.runtime = data.llm || {};
    dockRenderRuntime();
  } catch (error) {
    box.innerHTML = `<p class="rail-empty">${esc(error.message)}</p>`;
  }
}

function dockRenderRuntime() {
  const box = dockEl("dock-runtime");
  const llm = dockState.runtime;
  if (!box || !llm) return;
  const gateway = llm.gateway === "sjtu" ? "交大网关" : "自定义网关";
  const fallback = llm.fallback?.model
    ? `失败时回落 ${esc(llm.fallback.model)}`
    : "无回落（请求只发往上面这个网关）";
  box.innerHTML = `<p class="runtime-title">运行网关</p>
    <ul class="runtime-list">
      <li><span>网关</span><b>${gateway}</b></li>
      <li><span>地址</span><b>${esc(llm.base_url || "未配置")}</b></li>
      <li><span>模型</span><b>${esc(llm.model || "未配置")}</b></li>
      <li><span>Key</span><b>${esc(llm.key_hint || "未配置")}</b></li>
      <li><span>回落</span><b>${fallback}</b></li>
    </ul>`;
}

/* ------------------------------------------------------------- SJTU zone */
async function dockLoadSjtu(force) {
  const box = dockEl("dock-sjtu-status");
  if (!force && dockState.sjtu) dockRenderSjtu();
  try {
    if (box && !dockState.sjtu) box.innerHTML = '<p class="rail-empty">正在读取交大专区…</p>';
    dockState.sjtu = await api("/api/sjtu");
    dockRenderSjtu();
  } catch (error) {
    if (box) box.innerHTML = `<p class="rail-empty">${esc(error.message)}</p>`;
  }
}

function dockSjtuTool(tool) {
  const missing = tool.probed === false;
  const params = (tool.params || [])
    .map(
      (param) => `<label class="sjtu-field">
        <span>${esc(param.label || param.name)}</span>
        <input name="${esc(param.name)}" placeholder="${esc(param.placeholder || "")}" />
      </label>`,
    )
    .join("");
  return `<form class="sjtu-tool ${missing ? "is-off" : ""}" data-tool="${esc(tool.mcp)}" data-write="${tool.write ? "1" : ""}">
    <div class="sjtu-tool-head">
      <strong>${esc(tool.label)}</strong>
      <span class="sjtu-tags">
        <code>${esc(tool.mcp)}</code>
        ${tool.write ? '<span class="sjtu-badge is-write">写操作</span>' : ""}
        ${missing ? '<span class="sjtu-badge">平台未列出</span>' : ""}
      </span>
    </div>
    <p>${esc(tool.desc || "")}</p>
    ${params ? `<div class="sjtu-fields">${params}</div>` : '<p class="sjtu-hint">无需参数。</p>'}
    <div class="sjtu-actions"><button type="submit" class="button subtle tiny">运行</button></div>
    <pre class="sjtu-result is-hidden"></pre>
  </form>`;
}

function dockRenderSjtu() {
  const box = dockEl("dock-sjtu-status");
  const zones = dockEl("dock-sjtu-zones");
  const data = dockState.sjtu;
  if (!box || !zones || !data) return;
  const server = data.server || {};
  const state = data.connected
    ? "已连通"
    : server.status === "error"
      ? "连接失败"
      : data.cookie_set
        ? "尚未探测"
        : "未填写凭据";
  box.innerHTML = `<article class="dock-card">
    <div class="dock-card-top">
      <strong>学校 MCP</strong>
      <span class="sjtu-state ${data.connected ? "is-ok" : ""}">${state}</span>
    </div>
    <div class="dock-meta">
      <span>${esc(server.transport || "http")}</span>
      <span>${esc(server.url || server.command || "未配置地址")}</span>
      <span>凭据 ${data.cookie_set ? esc(data.cookie_hint || "已保存") : "未填写"}</span>
      <span>已探测 ${(data.probed_tools || []).length} 个工具</span>
    </div>
    ${server.last_error ? `<p class="dock-error">${esc(server.last_error)}</p>` : ""}
    <form id="dock-sjtu-cookie-form" class="rail-form">
      <input name="cookie" type="password" placeholder="JAAuthCookie（只存本机，不回显）" />
      <div class="rail-form-actions">
        <button type="submit" class="button dark tiny">保存并探测</button>
        <button type="button" class="button subtle tiny" id="dock-sjtu-probe">重新探测</button>
      </div>
    </form>
    <p class="sjtu-hint">凭据来自登录 my.sjtu.edu.cn 后 Cookie 里的那一段 JAAuthCookie；拿不到也可以先让助手在对话里代查。</p>
  </article>`;

  const cards = (data.zones || [])
    .map((zone) => {
      const tools = (zone.tools || []).map((tool) => dockSjtuTool(tool)).join("");
      return `<div class="sjtu-zone">
        <div class="sjtu-zone-head"><strong>${esc(zone.title)}</strong><span>${esc(zone.note || "")}</span></div>
        ${tools}
      </div>`;
    })
    .join("");
  zones.innerHTML = cards;
  dockBindSjtu();
}

function dockBindSjtu() {
  const cookieForm = dockEl("dock-sjtu-cookie-form");
  if (cookieForm) {
    cookieForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const cookie = String(new FormData(cookieForm).get("cookie") || "").trim();
      if (!cookie) {
        toast("先粘贴 JAAuthCookie");
        return;
      }
      const button = cookieForm.querySelector('[type="submit"]');
      button.disabled = true;
      button.textContent = "探测中…";
      try {
        const data = await api("/api/sjtu/connect", {
          method: "POST",
          body: JSON.stringify({ cookie }),
        });
        dockState.sjtu = data.overview;
        dockRenderSjtu();
        toast(data.probe && data.probe.ok ? "已连通交大 MCP" : `连接失败：${(data.probe && data.probe.error) || "未知原因"}`);
      } catch (error) {
        toast(error.message);
      } finally {
        button.disabled = false;
        button.textContent = "保存并探测";
      }
    });
  }
  const probe = dockEl("dock-sjtu-probe");
  if (probe) {
    probe.addEventListener("click", async () => {
      probe.disabled = true;
      probe.textContent = "探测中…";
      try {
        const data = await api("/api/sjtu/probe", { method: "POST", body: "{}" });
        dockState.sjtu = data.overview;
        dockRenderSjtu();
        const ok = data.probe && data.probe.ok;
        toast(ok ? `连通，共 ${((data.probe && data.probe.tools) || []).length} 个工具` : `连接失败：${(data.probe && data.probe.error) || "未知原因"}`);
      } catch (error) {
        toast(error.message);
      }
    });
  }
}

async function dockRunSjtuTool(form) {
  const output = form.querySelector(".sjtu-result");
  const button = form.querySelector('[type="submit"]');
  const payload = {};
  new FormData(form).forEach((value, key) => {
    const text = String(value || "").trim();
    if (text) payload[key] = text;
  });
  const label = (form.querySelector("strong") || {}).textContent || "工具";
  if (form.dataset.write && !window.confirm(`${label} 会真实提交到学校系统，确认执行？`)) return;
  button.disabled = true;
  button.textContent = "运行中…";
  if (output) {
    output.classList.remove("is-hidden");
    output.classList.remove("is-error");
    output.textContent = "正在调用学校 MCP…";
  }
  try {
    const data = await api("/api/sjtu/call", {
      method: "POST",
      body: JSON.stringify({ tool: form.dataset.tool, arguments: payload }),
    });
    if (output) {
      output.textContent = data.text || JSON.stringify(data.structured || {}, null, 2);
      output.classList.toggle("is-error", Boolean(data.is_error));
    }
  } catch (error) {
    if (output) {
      output.textContent = error.message;
      output.classList.add("is-error");
    }
  } finally {
    button.disabled = false;
    button.textContent = "运行";
  }
}

document.addEventListener("submit", async (event) => {
  const form = event.target.closest ? event.target.closest("form.sjtu-tool") : null;
  if (!form) return;
  event.preventDefault();
  await dockRunSjtuTool(form);
});

/* ------------------------------------------------------------------- wiring */
function dockInit() {
  if (dockState.bound) return;
  dockState.bound = true;
  document.querySelectorAll(".dock-tab").forEach((button) => {
    button.addEventListener("click", () => dockActivate(button.dataset.dock));
  });
  dockEl("dock-toggle")?.addEventListener("click", dockCollapse);
  dockEl("dock-plugins-refresh")?.addEventListener("click", () => {
    dockLoadPlugins(true);
    dockLoadRuntime(true);
  });
  dockEl("dock-mcp-refresh")?.addEventListener("click", () => dockLoadMcp(true));
  dockEl("dock-sjtu-refresh")?.addEventListener("click", () => dockLoadSjtu(true));

  document.addEventListener("change", async (event) => {
    const input = event.target.closest("input[data-dock-toggle]");
    if (!input) return;
    input.disabled = true;
    await dockToggle(input.dataset.dockToggle, input.dataset.id, input.checked);
  });

  document.addEventListener("click", async (event) => {
    const test = event.target.closest("button[data-dock-test]");
    if (test) {
      await dockRunTest(test.dataset.dockTest, test.dataset.id, test);
      return;
    }
    const del = event.target.closest("button[data-dock-delete]");
    if (del) await dockDeleteMcp(del.dataset.id);
  });

  // 深链接：?dock=skills|plugins|mcp|chat 直接落在对应页签（也方便截图核对）
  const requested = new URLSearchParams(window.location.search).get("dock");
  if (requested && ["chat", "skills", "plugins", "mcp", "sjtu"].includes(requested)) dockActivate(requested);
}

window.dock = {
  init: dockInit,
  activate: dockActivate,
  syncView: dockSyncView,
  syncChat: dockSyncChat,
  loadPlugins: dockLoadPlugins,
  loadMcp: dockLoadMcp,
  loadSjtu: dockLoadSjtu,
};

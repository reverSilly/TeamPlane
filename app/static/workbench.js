(() => {
  const wb = {
    sessionId: null,
    session: null,
    dashboard: null,
  };

  function byId(id) {
    return document.getElementById(id);
  }

  function safeEsc(val) {
    return String(val ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  async function req(path, options = {}) {
    const isForm = options.body instanceof FormData;
    const headers = isForm
      ? options.headers || {}
      : { "Content-Type": "application/json", ...(options.headers || {}) };
    const resp = await fetch(path, { ...options, headers });
    const text = await resp.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      data = { detail: text };
    }
    if (!resp.ok) {
      throw new Error(data?.detail || `HTTP ${resp.status}`);
    }
    return data;
  }

  function notify(msg) {
    if (typeof window.toast === "function") {
      window.toast(msg);
      return;
    }
    const el = byId("toast");
    if (!el) return;
    el.textContent = msg;
    el.classList.add("is-visible");
    window.setTimeout(() => el.classList.remove("is-visible"), 2800);
  }

  async function currentProjectId() {
    if (window.state && window.state.projectId) {
      return window.state.projectId;
    }
    const boot = await req("/api/bootstrap");
    return boot.demo_project_id;
  }

  function syncExtraViews(view) {
    const compEl = byId("compiler-view");
    const profEl = byId("profiles-view");
    if (compEl) compEl.classList.toggle("is-hidden", view !== "compiler");
    if (profEl) profEl.classList.toggle("is-hidden", view !== "profiles");
  }

  // ------------------------------------------------------- Member Profiles UI
  async function loadProfilesView() {
    try {
      const pid = await currentProjectId();
      if (!pid) return;
      const [dash, profData] = await Promise.all([
        req(`/api/projects/${pid}/dashboard`),
        req(`/api/projects/${pid}/profiles`),
      ]);
      wb.dashboard = dash;

      const memberSel = byId("profile-member-select");
      if (memberSel) {
        const members = (dash.members || []).filter((m) => m.role !== "observer");
        memberSel.innerHTML = members
          .map((m) => `<option value="${safeEsc(m.id)}">${safeEsc(m.name)}（${safeEsc(m.role)}）</option>`)
          .join("");
      }

      const listEl = byId("profiles-list");
      const profiles = profData.profiles || [];
      if (!profiles.length) {
        listEl.innerHTML = `<p class="muted">暂无成员画像数据，请在左侧录入。</p>`;
        return;
      }
      listEl.innerHTML = profiles
        .map((p) => {
          const skills = (p.skills || [])
            .map(
              (s) =>
                `<span class="mode-chip" style="margin-right:4px;">${safeEsc(s.skill)} · ${safeEsc(s.source)}</span>`
            )
            .join("");
          const roles = (p.preferred_roles || []).join("、") || "未填写";
          const gh = p.external_links?.github
            ? ` · <a href="${safeEsc(p.external_links.github)}" target="_blank" rel="noopener">GitHub</a>`
            : "";
          return `
            <div class="task-card">
              <h4>${safeEsc(p.name || p.member_id)} <span class="status-pill">${safeEsc(p.available_hours_per_week)}h/周</span></h4>
              <p class="muted">偏好角色：${safeEsc(roles)}${gh}</p>
              ${p.bio ? `<p class="muted">${safeEsc(p.bio)}</p>` : ""}
              <div style="margin-top:6px;">${skills || '<span class="muted">暂无技能标签</span>'}</div>
            </div>
          `;
        })
        .join("");
    } catch (err) {
      notify(`加载成员画像失败：${err.message}`);
    }
  }

  function toggleProfileProviderFields() {
    const provider = byId("profile-provider-select")?.value || "survey";
    const std = byId("profile-standard-fields");
    const gh = byId("profile-github-fields");
    if (std) std.classList.toggle("is-hidden", provider === "github");
    if (gh) gh.classList.toggle("is-hidden", provider !== "github");
  }

  async function handleProfileIngest(event) {
    event.preventDefault();
    try {
      const pid = await currentProjectId();
      const memberId = byId("profile-member-select").value;
      const provider = byId("profile-provider-select").value;
      let payload = {};
      if (provider === "github") {
        payload = {
          username: byId("profile-github-username").value.trim(),
          fetch_live: Boolean(byId("profile-github-live").checked),
        };
      } else {
        const split = (id) =>
          (byId(id).value || "")
            .split(/[,，]/)
            .map((s) => s.trim())
            .filter(Boolean);
        payload = {
          skills: split("profile-skills-input"),
          preferred_roles: split("profile-roles-input"),
          available_hours_per_week: Number(byId("profile-hours-input").value || 8),
          notes: byId("profile-notes-input").value.trim(),
          bio: byId("profile-notes-input").value.trim(),
        };
      }
      await req(`/api/projects/${pid}/profiles/${memberId}/ingest`, {
        method: "POST",
        body: JSON.stringify({ provider, payload }),
      });
      notify("成员画像已更新");
      await loadProfilesView();
    } catch (err) {
      notify(`更新画像失败：${err.message}`);
    }
  }

  // ------------------------------------------------------- Project Compiler UI
  async function ensureCompilerSession(pid, forceNew = false) {
    if (!forceNew) {
      const listed = await req(`/api/projects/${pid}/compiler/sessions`);
      const active = (listed.sessions || []).find((s) => s.status === "drafting");
      if (active) {
        wb.sessionId = active.id;
        wb.session = active;
        return active;
      }
    }
    const created = await req(`/api/projects/${pid}/compiler/sessions`, {
      method: "POST",
      body: JSON.stringify({ mode: "partial_edit" }),
    });
    wb.sessionId = created.session.id;
    wb.session = created.session;
    return created.session;
  }

  async function loadCompilerView(forceNew = false) {
    try {
      const pid = await currentProjectId();
      if (!pid) return;
      const [dash, session] = await Promise.all([
        req(`/api/projects/${pid}/dashboard`),
        ensureCompilerSession(pid, forceNew),
      ]);
      wb.dashboard = dash;
      wb.session = session;
      renderCompilerSession(dash, session);
    } catch (err) {
      notify(`加载编译器工作台失败：${err.message}`);
    }
  }

  function renderCompilerSession(dash, session) {
    const badge = byId("compiler-session-badge");
    if (badge) badge.textContent = `草稿会话 ${session.id}（${session.status}）`;

    const taskSel = byId("compiler-task-select");
    if (taskSel) {
      const tasks = (session.candidate_manifest?.tasks || []).length
        ? session.candidate_manifest.tasks
        : (dash.tasks || []).map((t) => ({ id: t.manifest_key || t.id, title: t.title }));
      taskSel.innerHTML = tasks
        .map((t) => `<option value="${safeEsc(t.id)}">${safeEsc(t.id)} · ${safeEsc(t.title)}</option>`)
        .join("");
    }

    const ownerSel = byId("compiler-owner-select");
    if (ownerSel) {
      const members = (dash.members || []).filter((m) => m.role !== "observer");
      ownerSel.innerHTML =
        `<option value="">保持原负责人</option>` +
        members
          .map((m) => `<option value="${safeEsc(m.id)}">${safeEsc(m.name)}（${safeEsc(m.role)}）</option>`)
          .join("");
    }

    const srcEl = byId("compiler-sources-list");
    if (srcEl) {
      const docs = session.source_docs || [];
      srcEl.innerHTML = docs.length
        ? docs
            .map(
              (d) =>
                `<div class="timeline-item"><div><strong>${safeEsc(d.filename)}</strong>（${safeEsc(d.channel)} · ${safeEsc(d.char_count)} 字）</div></div>`
            )
            .join("")
        : `<p class="muted">尚未上传项目资料（支持课程大纲、评分细则、文档等）。</p>`;
    }

    const turnsEl = byId("compiler-turns-list");
    if (turnsEl) {
      const turns = session.turns || [];
      const overrides = Object.entries(session.owner_overrides || {})
        .map(([k, v]) => `${k} → ${v}`)
        .join("，");
      const overrideBanner = overrides
        ? `<div class="notice-card"><strong>待提交的负责人改派：</strong>${safeEsc(overrides)}</div>`
        : "";
      turnsEl.innerHTML =
        overrideBanner +
        (turns.length
          ? turns
              .map(
                (t) => `
              <div class="task-card">
                <strong>第 ${t.turn} 轮：${safeEsc(t.instruction || "结构化调整")}</strong>
                <p class="muted">${safeEsc(t.summary)}</p>
              </div>`
              )
              .join("")
          : `<p class="muted">暂无草稿迭代记录。可以通过上方表单快速改派，或输入自然语言让 Compiler Agent 生成变更提案。</p>`);
    }
  }

  async function handleSourceUpload(event) {
    event.preventDefault();
    try {
      const pid = await currentProjectId();
      if (!wb.sessionId) await ensureCompilerSession(pid);
      const fileInput = byId("compiler-source-file");
      const file = fileInput.files[0];
      if (!file) return;
      const fd = new FormData();
      fd.append("channel", byId("compiler-source-channel").value);
      fd.append("file", file);
      await req(`/api/projects/${pid}/compiler/sessions/${wb.sessionId}/sources`, {
        method: "POST",
        body: fd,
      });
      fileInput.value = "";
      notify(`已导入资料 ${file.name}`);
      await loadCompilerView(false);
    } catch (err) {
      notify(`上传资料失败：${err.message}`);
    }
  }

  async function handleQuickPatch(event) {
    event.preventDefault();
    try {
      const pid = await currentProjectId();
      if (!wb.sessionId) await ensureCompilerSession(pid);
      const taskKey = byId("compiler-task-select").value;
      const ownerId = byId("compiler-owner-select").value;
      const policy = byId("compiler-policy-select").value;
      const reason = byId("compiler-patch-reason").value.trim();
      const ops = [];
      if (ownerId) {
        ops.push({ op: "reassign_task", task_key: taskKey, owner_id: ownerId, reason });
      }
      if (policy) {
        ops.push({ op: "update_task", task_key: taskKey, release_policy: policy, reason });
      }
      if (!ops.length) {
        notify("请至少选择一项改派或策略调整");
        return;
      }
      await req(`/api/projects/${pid}/compiler/sessions/${wb.sessionId}/iterate`, {
        method: "POST",
        body: JSON.stringify({
          instruction: reason || `调整 ${taskKey} 结构`,
          patch_operations: ops,
        }),
      });
      byId("compiler-patch-reason").value = "";
      notify("已写入草稿会话（未影响运行态）");
      await loadCompilerView(false);
    } catch (err) {
      notify(`草稿调整失败：${err.message}`);
    }
  }

  async function handleCompilerIterate(event) {
    event.preventDefault();
    try {
      const pid = await currentProjectId();
      if (!wb.sessionId) await ensureCompilerSession(pid);
      const input = byId("compiler-instruction");
      const instruction = input.value.trim();
      if (!instruction) return;
      await req(`/api/projects/${pid}/compiler/sessions/${wb.sessionId}/iterate`, {
        method: "POST",
        body: JSON.stringify({ instruction, patch_operations: [] }),
      });
      input.value = "";
      notify("Compiler Agent 已完成本轮草稿迭代");
      await loadCompilerView(false);
    } catch (err) {
      notify(`迭代草稿失败：${err.message}`);
    }
  }

  async function handleCompilerCommit() {
    try {
      const pid = await currentProjectId();
      if (!wb.sessionId) {
        notify("请先在草稿会话中添加变更");
        return;
      }
      await req(`/api/projects/${pid}/compiler/sessions/${wb.sessionId}/commit`, {
        method: "POST",
        body: JSON.stringify({ reason: "通过 Project Compiler 工作台提交第一层结构改动" }),
      });
      wb.sessionId = null;
      notify("已生成第一层 DAG 变更预览，请前往组长工作台批准");
      const leaderTab = document.querySelector('.view-tab[data-view="leader"]');
      if (leaderTab) leaderTab.click();
    } catch (err) {
      notify(`提交变更预览失败：${err.message}`);
    }
  }

  // ----------------------------------------------------------------- Bindings
  function initWorkbench() {
    document.querySelectorAll(".view-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        const view = tab.dataset.view;
        syncExtraViews(view);
        if (view === "compiler") loadCompilerView(false);
        if (view === "profiles") loadProfilesView();
      });
    });

    byId("profile-provider-select")?.addEventListener("change", toggleProfileProviderFields);
    byId("profile-ingest-form")?.addEventListener("submit", handleProfileIngest);

    byId("compiler-new-session")?.addEventListener("click", () => loadCompilerView(true));
    byId("compiler-commit-btn")?.addEventListener("click", handleCompilerCommit);
    byId("compiler-source-form")?.addEventListener("submit", handleSourceUpload);
    byId("compiler-patch-form")?.addEventListener("submit", handleQuickPatch);
    byId("compiler-iterate-form")?.addEventListener("submit", handleCompilerIterate);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initWorkbench);
  } else {
    initWorkbench();
  }
})();

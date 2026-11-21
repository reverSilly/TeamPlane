/* 设置中心：模型 API 与网页偏好。
 *
 * 两条设计原则：
 * 1) 只写「被改动的字段」。空输入框代表「保持原值」，所以不能把空串发上去，
 *    否则一次保存会把网关清空。
 * 2) 保存成功后重新拉一次服务端视图，界面显示的是真正生效的配置，
 *    不是刚才输入框里的推测。
 */
const settingsState = { model: null, general: null, loaded: false, busy: false };

function settingsEl(id) {
  return document.getElementById(id);
}

function settingsStatus(id, text, kind) {
  const el = settingsEl(id);
  if (!el) return;
  el.textContent = text || "";
  el.classList.toggle("is-error", kind === "error");
  el.classList.toggle("is-ok", kind === "ok");
}

async function settingsLoad(force = false) {
  if (settingsState.loaded && !force) return settingsState;
  try {
    const data = await api("/api/settings");
    settingsState.model = data.model;
    settingsState.general = data.general;
    settingsState.loaded = true;
    settingsRender();
    window.tpSettings = {
      display_timezone: data.general.display_timezone,
      show_reasoning: data.general.show_reasoning,
      stream: data.general.stream,
    };
    settingsApplyToUi();
  } catch (error) {
    settingsStatus("settings-model-status", error.message, "error");
  }
  return settingsState;
}

// 把「默认是否展示思考过程」应用到对话面板的勾选框（用户仍然可以临时改）。
function settingsApplyToUi() {
  const show = window.tpSettings?.show_reasoning;
  if (typeof show !== "boolean") return;
  document
    .querySelectorAll("#leader-copilot-thinking, #member-copilot-thinking")
    .forEach((box) => { box.checked = show; });
}

function settingsRender() {
  const model = settingsState.model;
  const general = settingsState.general;
  if (model) {
    settingsEl("settings-base-url").value = model.base_url || "";
    settingsEl("settings-model").value = model.model || "";
    settingsEl("settings-key").value = "";
    settingsEl("settings-key").placeholder = model.key_set ? `已保存 ${model.key_hint}，留空保持不变` : "还没填 Key";
    settingsEl("settings-reasoning").value = model.reasoning_model || "";
    settingsEl("settings-vision").value = model.vision_model || "";
    settingsEl("settings-fallback-url").value = model.fallback.base_url || "";
    settingsEl("settings-fallback-model").value = model.fallback.model || "";
    settingsEl("settings-fallback-key").value = "";
    const badge = settingsEl("settings-model-badge");
    if (badge) {
      badge.textContent = model.enabled ? `已启用 · ${model.gateway === "sjtu" ? "交大网关" : "自建网关"}` : "未配置 Key";
    }
  }
  if (general) {
    const select = settingsEl("settings-timezone");
    if (select && !select.options.length) {
      select.innerHTML = (general.timezones || [])
        .map((zone) => `<option value="${esc(zone)}">${esc(zone)}</option>`)
        .join("");
    }
    if (select) select.value = general.display_timezone;
    settingsEl("settings-show-reasoning").checked = !!general.show_reasoning;
    settingsEl("settings-stream").checked = !!general.stream;
    const badge = settingsEl("settings-general-badge");
    if (badge) badge.textContent = general.overridden?.length ? "有本地覆盖" : "跟随默认";
  }
}

async function settingsSaveModel(event) {
  event?.preventDefault?.();
  if (settingsState.busy) return;
  const payload = {
    llm_base_url: settingsEl("settings-base-url").value.trim(),
    llm_model: settingsEl("settings-model").value.trim(),
    llm_reasoning_model: settingsEl("settings-reasoning").value.trim(),
    llm_vision_model: settingsEl("settings-vision").value.trim(),
    llm_fallback_base_url: settingsEl("settings-fallback-url").value.trim(),
    llm_fallback_model: settingsEl("settings-fallback-model").value.trim(),
  };
  const key = settingsEl("settings-key").value.trim();
  if (key) payload.llm_api_key = key;
  const fallbackKey = settingsEl("settings-fallback-key").value.trim();
  if (fallbackKey) payload.llm_fallback_api_key = fallbackKey;
  settingsState.busy = true;
  settingsStatus("settings-model-status", "保存中…");
  try {
    const data = await api("/api/settings/model", { method: "PATCH", body: JSON.stringify(payload) });
    settingsState.model = data.model;
    settingsRender();
    settingsStatus("settings-model-status", "已保存，新的网关配置立即生效。", "ok");
  } catch (error) {
    settingsStatus("settings-model-status", error.message, "error");
  } finally {
    settingsState.busy = false;
  }
}

async function settingsTestModel() {
  settingsStatus("settings-model-status", "正在发一次很小的请求…");
  try {
    const data = await api("/api/settings/model/test", { method: "POST", body: "{}" });
    if (data.ok) {
      settingsStatus("settings-model-status", `连通：${data.model} 回了「${data.sample || ""}」`, "ok");
    } else {
      settingsStatus("settings-model-status", `连不上：${data.error || "未知错误"}`, "error");
    }
  } catch (error) {
    settingsStatus("settings-model-status", error.message, "error");
  }
}

async function settingsClearKey() {
  if (!window.confirm("清空主 Key 之后，所有 agent 都会退回「没有模型」的手动模式。确定？")) return;
  settingsStatus("settings-model-status", "清空中…");
  try {
    const data = await api("/api/settings/model", { method: "PATCH", body: JSON.stringify({ llm_api_key: null }) });
    settingsState.model = data.model;
    settingsRender();
    settingsStatus("settings-model-status", "Key 已清空。填一个新的再保存即可恢复。", "ok");
  } catch (error) {
    settingsStatus("settings-model-status", error.message, "error");
  }
}

async function settingsSaveGeneral(event) {
  event?.preventDefault?.();
  const payload = {
    display_timezone: settingsEl("settings-timezone").value,
    llm_show_reasoning: settingsEl("settings-show-reasoning").checked,
    llm_stream: settingsEl("settings-stream").checked,
  };
  settingsStatus("settings-general-status", "保存中…");
  try {
    const data = await api("/api/settings/general", { method: "PATCH", body: JSON.stringify(payload) });
    settingsState.general = data.general;
    settingsRender();
    window.tpSettings = {
      display_timezone: data.general.display_timezone,
      show_reasoning: data.general.show_reasoning,
      stream: data.general.stream,
    };
    settingsApplyToUi();
    settingsStatus("settings-general-status", "已保存。时间显示会按这个时区渲染。", "ok");
  } catch (error) {
    settingsStatus("settings-general-status", error.message, "error");
  }
}

function settingsBind() {
  settingsEl("settings-model-form")?.addEventListener("submit", settingsSaveModel);
  settingsEl("settings-general-form")?.addEventListener("submit", settingsSaveGeneral);
  settingsEl("settings-test")?.addEventListener("click", settingsTestModel);
  settingsEl("settings-clear-key")?.addEventListener("click", settingsClearKey);
}

async function settingsEnter() {
  await settingsLoad();
  settingsRender();
}

window.settingsUI = { enter: settingsEnter, reload: () => settingsLoad(true), bind: settingsBind };

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", settingsBind);
} else {
  settingsBind();
}
// 时区/思考过程这类偏好会影响全局渲染，页面加载完先取一次（失败不影响主流程）。
window.addEventListener("load", () => {
  settingsLoad();
});

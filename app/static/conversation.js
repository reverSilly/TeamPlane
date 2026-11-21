// Conversation controls are shared by the member and leader views.
const chatUI = {
  person: null, view: null, turns: [], notes: [], loading: 0,
  sending: new Set(), retries: new Map(), sharing: null
};

/* 对话框跟着「身份」走，不跟着「页面」走：组长端的所有页面用同一块组长助手，
   成员端用同一块成员助手。这样切到编译器 / 公共空间 / 成员画像也不会掉对话。 */
function chatRole() {
  if (typeof roleOf === "function") return roleOf(state.view);
  return state.view === "member" ? "member" : "leader";
}

function currentSpeaker() {
  if (chatRole() === "member") return state.selectedMemberId;
  return state.bootstrap?.members.find(p => p.role === "leader")?.id;
}

function conversationUrl(person) {
  return `/api/projects/${state.projectId}/members/${person}/conversation`;
}

function chatHost(view) {
  if (view === "member" || view === "leader") return view;
  return chatRole();
}

function chatPart(name, view = chatRole()) {
  return document.querySelector(`#${chatHost(view)}-copilot-${name}`);
}
/* 对话附件：选中即上传，发送时只带 uploads id；Agent 用 read_upload 读正文。 */
const chatFiles = { leader: [], member: [] };

function renderChatFiles(role) {
  const list = document.getElementById(`${role}-attach-list`);
  if (!list) return;
  list.innerHTML = chatFiles[role].map((item, index) => `<span class="chat-file${item.error ? " is-error" : ""}">
    <span class="chat-file-name">${esc(item.name)}</span>
    <small>${item.error ? esc(item.error) : item.id ? "已就绪" : "上传中…"}</small>
    <button type="button" data-attach-remove="${index}" data-attach-role="${role}" aria-label="移除附件">×</button>
  </span>`).join("");
}

function pendingUploads(role) {
  return chatFiles[role].some(item => !item.id && !item.error);
}

function readyUploadIds(role) {
  return chatFiles[role].filter(item => item.id).map(item => item.id);
}

function clearChatFiles(role) {
  chatFiles[role] = [];
  renderChatFiles(role);
}

async function uploadChatFiles(role, files) {
  if (!files || !files.length) return;
  const person = currentSpeaker();
  if (!person) { toast("还没有可用的身份，先选择项目或成员。"); return; }
  for (const file of files) {
    const item = { name:file.name, id:"", error:"" };
    if (file.size > 16 * 1024 * 1024) item.error = "超过 16 MiB";
    chatFiles[role].push(item);
    renderChatFiles(role);
    if (item.error) continue;
    try {
      const form = new FormData();
      form.append("member_id", person);
      form.append("file", file);
      const res = await fetch(`/api/projects/${state.projectId}/copilot/uploads`, {method:"POST", body:form});
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "上传失败");
      item.id = data.upload.id;
      item.name = data.upload.filename || item.name;
    } catch (err) {
      item.error = err.message;
      toast(`${file.name}：${err.message}`);
    }
    renderChatFiles(role);
    syncChatButton();
  }
  syncChatButton();
}


function resetConversation() {
  const role = chatRole();
  if (!chatPart("output", role)) return;
  if (chatUI.projectId && chatUI.projectId !== state.projectId) {
    clearChatFiles("leader");
    clearChatFiles("member");
  }
  chatUI.projectId = state.projectId;
  const person = currentSpeaker();
  if (person === chatUI.person && role === chatUI.view) return;
  if (chatUI.view) {
    chatPart("output", chatUI.view)?.replaceChildren();
    chatPart("notes", chatUI.view)?.replaceChildren();
    const oldInput = chatPart("input", chatUI.view);
    if (oldInput) oldInput.value = "";
  }
  if (chatUI.person && chatUI.person !== person) clearChatFiles(role);
  chatUI.person = person;
  chatUI.view = role;
  chatUI.turns = [];
  chatUI.notes = [];
  chatUI.loading++;
  $("#share-dialog").close();
  chatUI.sharing = null;
  chatPart("output", role).textContent = "正在读取对话…";
  chatPart("notes", role).replaceChildren();
  chatPart("input", role).value = "";
  renderMemoryHint(role, null);
  syncChatButton();
}

// A skill run leaves a download path in the reply; turn it into a real link so
// the file is one click away instead of a path to copy.
function linkDownloads(text) {
  return esc(text).replace(/(\/api\/skill-outputs\/[\w-]+\/download)/g,
    '<a class="tool-link" href="$1" target="_blank" rel="noopener">$1</a>');
}

function renderMemoryHint(view, memory) {
  const hint = document.getElementById(`${view}-copilot-memory`);
  if (!hint) return;
  const turns = memory?.turns || 0;
  if (!turns) {
    hint.textContent = "记忆：这个项目还没有对话，这句话会被记住。";
    return;
  }
  const covered = memory?.covered || 0;
  hint.textContent = covered
    ? `记忆：本项目已记住 ${turns} 轮，其中较早的 ${covered} 轮压成摘要一起带上。`
    : `记忆：本项目已记住 ${turns} 轮，新问题会自动接上这些内容。`;
}

const SKILL_PROMPTS = {
  "weekly-report": "用「周报」技能，按这个项目本周的进展生成一份可直接提交的周报",
  "slide-deck": "用「汇报幻灯」技能，把当前项目进展做成一页页可演示的幻灯",
  "data-table": "用「数据表」技能，把当前任务、负责人和进度整理成一张表",
  "meeting-notes": "用「会议纪要」技能，把刚才的讨论整理成决议、待办、责任人、截止时间",
};

function fillSkillPrompt(name, view = state.view) {
  const input = chatPart("input", view);
  const prompt = SKILL_PROMPTS[name] || `用「${name}」技能处理当前项目`;
  if (!input) return;
  input.value = prompt + "。";
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
}

function syncChatButton() {
  if (!chatPart("form")) return;
  const uploading = pendingUploads(chatRole());
  const busy = chatUI.sending.has(currentSpeaker()) || uploading;
  chatPart("form").querySelector("button").disabled = busy;
  chatPart("mode").textContent = uploading ? "附件上传中…" : busy ? "正在回答…" : "个人对话";
}

function noteScope(note) {
  if (note.audience === "project") return "全组可见";
  return "共享给 " + note.recipients.map(id =>
    state.bootstrap.members.find(p => p.id === id)?.name || "成员").join("、");
}

async function loadConversation() {
  resetConversation();
  const person = currentSpeaker();
  if (!person) {
    chatPart("output").textContent = "当前项目尚未设置组长身份。";
    return;
  }
  const seq = ++chatUI.loading;
  try {
    const data = await api(conversationUrl(person));
    if (seq !== chatUI.loading || person !== currentSpeaker()) return;
    chatUI.turns = data.turns;
    chatUI.notes = data.notes;
    renderMemoryHint(state.view, data.memory);
    const output = chatPart("output");
    output.innerHTML = data.turns.map(t => `<article class="chat-turn">
      <header>我 <time>${esc(fmtDate(t.created_at))}</time></header>
      <p>${esc(t.question)}</p>
      <button type="button" class="chat-link" data-share-turn="${esc(t.id)}">选择内容与他人共享</button>
      <div class="chat-answer"><header>任务助手 · ${t.mode === "llm" ? "模型回答" : "人工模式"}</header>
      <p>${linkDownloads(t.reply)}</p>${t.sources.map(n => `<details><summary>来源 · ${esc(n.author)} · ${esc(fmtDate(n.created_at))}</summary><p>${esc(n.body)}</p></details>`).join("")}</div>
      </article>`).join("") || "在这里提问，或先记下一条想法，随后可以选择与谁共享。";
    output.scrollTop = output.scrollHeight;
    chatPart("notes").innerHTML = `<summary>我可见的共享意见（${data.notes.length}）</summary>` +
      data.notes.map(n => `<article><b>${esc(n.author)}</b> · ${esc(fmtDate(n.created_at))}<p>${esc(n.body)}</p><small>${esc(noteScope(n))}</small></article>`).join("");
    syncChatButton();
  } catch (err) {
    if (seq === chatUI.loading) chatPart("output").textContent = "读取对话失败，" + err.message;
  }
}

async function askCopilot(view) {
  const role = chatHost(view);
  const person = currentSpeaker();
  const input = chatPart("input", role);
  const message = input.value.trim();
  if (!message || chatUI.sending.has(person)) return;
  if (pendingUploads(role)) { toast("附件还在上传，请稍等一下再发。"); return; }
  const uploads = readyUploadIds(role);
  const prior = chatUI.retries.get(person);
  const requestId = prior?.message === message ? prior.id :
    Array.from(crypto.getRandomValues(new Uint32Array(4)), v => v.toString(16).padStart(8, "0")).join("");
  chatUI.retries.set(person, {message, id:requestId});
  chatUI.sending.add(person);
  syncChatButton();
  const live = liveAnswer(role, person, message);
  try {
    if (live) {
      if (input.value.trim() === message) input.value = "";
      const url = role === "leader" ? `/api/projects/${state.projectId}/copilot/stream` :
        `/api/projects/${state.projectId}/members/${person}/copilot/stream`;
      const options = role === "leader"
        ? {thinking: $("#leader-copilot-thinking"), deep: $("#leader-copilot-deep")}
        : {thinking: $("#member-copilot-thinking"), deep: $("#member-copilot-deep")};
      await streamChat(url, {
        message,
        request_id:requestId,
        show_thinking: options.thinking ? options.thinking.checked : null,
        deep: options.deep ? options.deep.checked : false,
        use: window.chatTools?.current?.() || null,
        uploads: uploads.length ? uploads : null,
      }, event => live.handle(event));
      clearChatFiles(role);
      chatUI.retries.delete(person);
      if (!live.job.done) live.handle({type:"error", message:"连接提前结束，请重试。"});
    } else {
      const url = role === "leader" ? `/api/projects/${state.projectId}/copilot/leader` :
        `/api/projects/${state.projectId}/members/${person}/copilot`;
      const result = await api(url, {method:"POST", body:JSON.stringify({message, request_id:requestId, use:window.chatTools?.current?.() || null, uploads:uploads.length ? uploads : null})});
      clearChatFiles(role);
      chatUI.retries.delete(person);
      if (person !== currentSpeaker()) return;
      if (input.value.trim() === message) input.value = "";
      if (result.turn_id) await loadConversation();
      else chatPart("output").textContent = result.reply;
    }
  } catch (err) {
    const offline = /Failed to fetch|NetworkError|load failed/i.test(err.message || "");
    if (!live && offline) {
      // Some browsers block streaming on http:// origins other than localhost.
      // Falling back to the blocking endpoint keeps the feature usable.
      try {
        const fallbackUrl = role === "leader" ? `/api/projects/${state.projectId}/copilot/leader` :
          `/api/projects/${state.projectId}/members/${person}/copilot`;
        const result = await api(fallbackUrl, {method:"POST", body:JSON.stringify({message, request_id:requestId, use:window.chatTools?.current?.() || null, uploads:uploads.length ? uploads : null})});
        clearChatFiles(role);
        chatUI.retries.delete(person);
        if (result.turn_id) await loadConversation();
        else chatPart("output").textContent = result.reply;
        return;
      } catch (_) { /* fall through to the toast below */ }
    }
    if (live) live.fail(err.message);
    if (person === currentSpeaker()) toast(err.message);
  } finally {
    streamUI.jobs.delete(person);
    chatUI.sending.delete(person);
    syncChatButton();
    // 对话里让 agent 出的计划草稿要立刻出现在计划面板里，否则用户以为它没做。
    if (role === "leader") window.planUI?.load?.(state.projectId);
  }
}

function openChatShare(turn) {
  const selection = {turn, person:currentSpeaker()};
  chatUI.sharing = selection;
  $("#share-preview").value = turn.question;
  $("#share-audience").value = "selected";
  $("#share-people").hidden = false;
  $("#share-people").innerHTML = state.bootstrap.members.filter(m => m.id !== selection.person)
    .map(m => `<label><input type="checkbox" value="${esc(m.id)}">${esc(m.name)}${m.role === "leader" ? "（组长）" : ""}</label>`).join("");
  $("#share-status").textContent = "";
  $("#share-save").disabled = false;
  $("#share-draft").disabled = false;
  $("#share-dialog").showModal();
}

function bindChat() {
  document.addEventListener("click", e => {
    if (e.target.closest("[data-chat-refresh]")) loadConversation();
    const chip = e.target.closest("[data-chat-skill]");
    if (chip) { fillSkillPrompt(chip.dataset.chatSkill); return; }
    const remove = e.target.closest("[data-attach-remove]");
    if (remove) {
      const role = remove.dataset.attachRole;
      chatFiles[role].splice(Number(remove.dataset.attachRemove), 1);
      renderChatFiles(role);
      syncChatButton();
      return;
    }
    const button = e.target.closest("[data-share-turn]");
    if (!button) return;
    const turn = chatUI.turns.find(t => t.id === button.dataset.shareTurn);
    if (turn) openChatShare(turn);
  });
  $$("[data-attach-for]").forEach(btn => {
    btn.onclick = () => document.querySelector(`[data-attach-input="${btn.dataset.attachFor}"]`)?.click();
  });
  $$("[data-attach-input]").forEach(input => {
    input.onchange = async () => {
      const files = Array.from(input.files || []);
      input.value = "";
      await uploadChatFiles(input.dataset.attachInput, files);
    };
  });
  $("#share-dialog").addEventListener("close", () => { chatUI.sharing = null; });
  $("#share-close").onclick = () => $("#share-dialog").close();
  $("#share-audience").onchange = e => { $("#share-people").hidden = e.target.value === "project"; };
  $("#share-draft").onclick = async () => {
    const selected = chatUI.sharing;
    if (!selected) return;
    const before = $("#share-preview").value;
    $("#share-draft").disabled = true;
    try {
      const result = await api(`${conversationUrl(selected.person)}/${selected.turn.id}/summary`, {method:"POST"});
      if (selected !== chatUI.sharing) return;
      if ($("#share-preview").value === before) $("#share-preview").value = result.body;
      $("#share-status").textContent = result.generated ? "请核对摘要和接收人后再共享。" : "当前使用原话，可手动删改为摘要。";
    } catch (err) { if (selected === chatUI.sharing) $("#share-status").textContent = err.message; }
    finally { if (selected === chatUI.sharing) $("#share-draft").disabled = false; }
  };
  $("#share-form").onsubmit = async e => {
    e.preventDefault();
    const selected = chatUI.sharing;
    if (!selected) return;
    const audience = $("#share-audience").value;
    const recipients = audience === "selected" ? $$("#share-people input:checked").map(el => el.value) : [];
    if (audience === "selected" && !recipients.length) {
      $("#share-status").textContent = "请选择至少一位接收人。"; return;
    }
    $("#share-save").disabled = true;
    try {
      await api(`${conversationUrl(selected.person)}/${selected.turn.id}/share`, {
        method:"POST", body:JSON.stringify({audience, recipients, body:$("#share-preview").value})
      });
      if (selected !== chatUI.sharing) return;
      $("#share-dialog").close();
      toast("已共享所选内容");
      await loadConversation();
    } catch (err) {
      if (selected === chatUI.sharing) { $("#share-status").textContent = err.message; $("#share-save").disabled = false; }
    }
  };
}
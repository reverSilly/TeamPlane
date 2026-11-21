let roomGeneration = 0;
let roomOwner = "";
let lastRoomData = "";

function roomBase() {
  return `/api/projects/${state.projectId}/members/${currentSpeaker()}`;
}

function setupRoom() {
  const area = document.getElementById(state.view + "-room");
  const speaker = currentSpeaker();
  const key = state.view + ":" + speaker;
  if (roomOwner === key && area.querySelector("form")) {
    refreshRoom().catch(e=>toast(e.message));
    refreshFiles().catch(e=>toast(e.message));
    return;
  }
  roomGeneration++;
  roomOwner = key;
  lastRoomData = "";
  const people = state.bootstrap.members.filter(m => m.id !== speaker);
  area.innerHTML = `<h2>共享对话</h2><div class="room-log" aria-live="polite"></div>
    <form class="room-send"><label>发给<select required name="recipient"><option value="">选择收件人</option>
    <option value="all">全组成员</option>${people.map(m => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join("")}</select></label>
    <label>消息<input required maxlength="3000" name="body" autocomplete="off"></label><button class="button dark">发送</button></form>
    <details class="work-files"><summary>我提交和收到的作品</summary><button class="chat-link" type="button" data-refresh-files>刷新作品</button><div></div></details>`;
  area.querySelector("form").onsubmit = async e => {
    e.preventDefault();
    const form = e.currentTarget;
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      await api(roomBase() + "/messages", {method:"POST",body:JSON.stringify({
        recipient:form.elements.recipient.value === "all" ? null : form.elements.recipient.value, body:form.elements.body.value})});
      form.elements.body.value = "";
      await refreshRoom();
    } catch (err) { toast(err.message); } finally { button.disabled = false; }
  };
  refreshRoom().catch(e=>toast(e.message));
  refreshFiles().catch(e=>toast(e.message));
}

async function refreshRoom() {
  const generation = roomGeneration, owner = currentSpeaker();
  if (!owner || roomOwner !== state.view + ":" + owner) return;
  const data = await api(roomBase() + "/messages");
  if (generation !== roomGeneration || roomOwner !== state.view + ":" + currentSpeaker()) return;
  const snapshot = JSON.stringify(data);
  if (snapshot === lastRoomData) return;
  if (lastRoomData) {
    const old = JSON.parse(lastRoomData);
    if (data.notices.length > old.notices.length) toast("任务助手发来一条新提醒");
    else if (data.messages.length > old.messages.length && data.messages.at(-1)?.sender !== owner) toast("共享对话收到新消息");
  }
  lastRoomData = snapshot;
  const messages = data.messages.map(m => ({
    who: m.author + (m.via === "agent" ? "（助手代问）" : "") + " → " + (m.recipient_name || "全组"),
    body:m.body, date:m.created_at, reply:m.sender === owner ? m.recipient : m.sender, group:!m.recipient,
    files:m.files || []
  }));
  data.notices.forEach(n=>messages.push({who:"任务助手 → 你",body:readable(n.message),date:n.created_at,notice:true,id:n.id,status:n.status}));
  messages.sort((a,b)=>b.date.localeCompare(a.date));
  const area = document.getElementById(state.view + "-room");
  area.querySelector(".room-log").innerHTML = messages.map(m=>`<article><small>${esc(m.who)} · ${esc(fmtDate(m.date))}</small>
    ${m.notice ? `<details><summary>${esc(issueTitle(m.body))}</summary><p>${esc(m.body)}</p>${m.status==="delivered" ? `<button type="button" class="chat-link" data-ack-notice="${esc(m.id)}">标为已读</button>` : "已读"}</details>` : `<p>${esc(m.body)}</p>${m.files.length ? `<p class="room-files">附件：${m.files.map(f=>`<a href="${esc(f.download_url)}" download>${esc(f.filename)}</a>`).join(" · ")}</p>` : ""}<button type="button" class="chat-link" data-room-reply="${esc(m.group ? "all" : m.reply)}">回复</button>`}
    </article>`).join("") || "暂时没有消息。";
}

function issueTitle(message) {
  const lines = message.replaceAll("**","").split("\n").map(s=>s.trim()).filter(Boolean);
  const fact = lines.find(s=>/^(事实|问题)[：:]/.test(s)) || lines[0] || "项目进展";
  return "问题 · " + fact.replace(/^(事实|问题)[：:]\s*/, "").slice(0,100);
}

async function refreshFiles() {
  const generation = roomGeneration, person = currentSpeaker();
  const files = await api(roomBase() + "/files");
  if (generation !== roomGeneration || person !== currentSpeaker() || roomOwner !== state.view + ":" + person) return;
  const area = document.querySelector("#" + state.view + "-room .work-files div");
  area.innerHTML = files.map(f=>`<article><b>${esc(f.filename)} · v${esc(f.version)}</b>
    <p>${esc(f.author)} · ${esc(f.title)} · <a href="/api/files/${esc(f.id)}/download?member_id=${esc(person)}" download>下载</a></p>
    ${f.member_id === person ? `<form class="file-sharing" data-file="${esc(f.id)}"><label>额外共享给</label>
    ${state.bootstrap.members.filter(m=>m.id!==person).map(m=>`<label><input type="checkbox" value="${esc(m.id)}" ${f.metadata.recipients?.includes(m.id)?"checked":""}> ${esc(m.name)}</label>`).join("")}
    ${f.metadata.share_sample ? "<p>此版也作为样例交给约定的下游负责人。</p>":""}
    <button class="button subtle tiny">保存共享范围</button>
    <button type="button" class="button subtle tiny" data-remove-file="${esc(f.id)}">撤回并删除文件</button></form>`:""}</article>`).join("") || "暂无作品。";
}

document.addEventListener("submit",async e=>{
  const form = e.target.closest(".file-sharing");
  if (!form) return;
  e.preventDefault();
  try {
    await api("/api/files/"+form.dataset.file+"/sharing",{method:"PUT",body:JSON.stringify({
      member_id:currentSpeaker(),recipients:[...form.querySelectorAll("input:checked")].map(i=>i.value)})});
    toast("共享范围已保存");
  } catch(err){toast(err.message);}
});
document.addEventListener("click",async e=>{
  const b=e.target.closest("button");
  if (!b) return;
  try {
    if (b.hasAttribute("data-refresh-files")) { await refreshFiles(); }
    else if (b.dataset.ackNotice) {
      await api("/api/interventions/"+b.dataset.ackNotice+"/ack",{method:"POST",body:JSON.stringify({member_id:currentSpeaker()})});
      await refreshRoom();
    } else if (b.dataset.roomReply) {
      const form=b.closest(".team-room").querySelector("form");
      form.elements.recipient.value=b.dataset.roomReply;form.elements.body.focus();
    } else if (b.dataset.removeFile && confirm("删除这个版本及其验证记录？已下载的副本仍在接收人设备上。")) {
      await api("/api/files/"+b.dataset.removeFile+"?member_id="+currentSpeaker(),{method:"DELETE"});
      await refreshCurrentView();
    } else if (b.dataset.undoCheck && confirm("撤回本版读取结果并重新验证？如任务再次遇到卡点，可重新请求协助。")) {
      await api(`/api/tasks/${b.dataset.task}/handoffs/${b.dataset.undoCheck}/check?member_id=${currentSpeaker()}&updated_at=${encodeURIComponent(b.dataset.stamp)}`,{method:"DELETE"});
      await refreshCurrentView();
    }
  } catch(err){toast(err.message);}
});
setInterval(()=>{if(!document.hidden && roomOwner) refreshRoom().catch(()=>{});},4000);

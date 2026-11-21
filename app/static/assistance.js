const helpLabels = {open: "待跟进", in_progress: "跟进中", resolved: "已解决", archived: "历史记录"};
function pendingHelp(task) {
  return task.assistance?.find(c => ["open", "in_progress"].includes(c.status));
}

function helpCard(task, item, leader) {
  const pending = ["open", "in_progress"].includes(item.status);
  const title = leader ? task.owner_name + " · " + task.title : "我的协助请求";
  const content = `<p><b>卡点</b>　${esc(item.summary)}</p>
    ${item.needs_help_with ? `<p><b>希望获得</b>　${esc(item.needs_help_with)}</p>` : ""}
    ${item.updates.map(u => `<p class="help-update"><strong>${esc(u.author)}</strong> · ${esc(fmtDate(u.created_at))}<br>${esc(u.note)}</p>`).join("")}`;
  if (!pending) return `<details class="notice-card handoff"><summary>${esc(title)} · ${helpLabels[item.status]} · ${esc(fmtDate(item.created_at))}</summary>${content}</details>`;
  return `<details class="notice-card handoff"><summary>${esc(title)} · ${helpLabels[item.status]}</summary>${content}
    <form class="help-update-form" data-task="${esc(task.id)}" data-request="${esc(item.id)}">
    <label>处理说明<input name="note" required maxlength="1000" placeholder="例如：已请王博补充单位，等新版样例后再验证"></label>
    <div><button type="submit" value="progress" class="button subtle tiny">记录进展</button>
    ${leader ? "" : '<button type="submit" value="resolve" class="button dark tiny">确认已解决</button>'}</div>
    </form></details>`;
}

function leaderHelp(tasks) {
  const open = [], history = [];
  for (const task of tasks) {
    for (const item of task.assistance || []) {
      const list = item === pendingHelp(task) ? open : history;
      list.push(helpCard(task, item, true));
    }
  }
  return open.join("") + (history.length ? `<details><summary>历史协助请求（${history.length}）</summary>${history.join("")}</details>` : "");
}

document.addEventListener("submit", async event => {
  const form = event.target.closest(".help-update-form");
  if (!form) return;
  event.preventDefault();
  const buttons = [...form.querySelectorAll("button")];
  if (buttons.some(b => b.disabled)) return;
  const action = event.submitter?.value || "progress";
  buttons.forEach(b => b.disabled = true);
  try {
    await api(`/api/tasks/${form.dataset.task}/blockers/${form.dataset.request}`, {
      method: "POST", body: JSON.stringify({member_id: currentSpeaker(), action, note: form.elements.note.value})
    });
    toast(action === "resolve" ? "已记录解决说明" : "已记录进展");
    await refreshCurrentView();
  } catch (error) { toast(error.message); }
  finally { buttons.forEach(b => b.disabled = false); }
});

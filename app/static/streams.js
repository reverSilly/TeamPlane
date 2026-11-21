// Streaming answers.
//
// EventSource cannot POST, so the SSE stream is read by hand: fetch() gives us a
// ReadableStream and we parse the `data: {...}\n\n` frames ourselves. Text is
// revealed through a small typewriter queue so a fast model does not dump a wall
// of characters in one frame, and a slow one still shows progress immediately.

const streamUI = { jobs: new Map() };

class Typewriter {
  constructor(node) {
    this.node = node;
    this.buffer = "";
    this.timer = null;
    this.finished = false;
  }

  push(text) {
    if (!text) return;
    this.buffer += text;
    this._start();
  }

  _start() {
    if (this.timer) return;
    const step = () => {
      this.timer = null;
      if (!this.buffer) {
        if (this.finished) this._scroll();
        return;
      }
      // Catch up when a big chunk lands at once, drop to a readable pace when
      // the model is barely keeping up.
      const backlog = this.buffer.length;
      const take = backlog > 240 ? Math.ceil(backlog / 12) : backlog > 60 ? 3 : 1;
      this.node.textContent += this.buffer.slice(0, take);
      this.buffer = this.buffer.slice(take);
      this._scroll();
      const delay = backlog > 240 ? 8 : backlog > 60 ? 14 : 22;
      this.timer = setTimeout(step, delay);
    };
    this.timer = setTimeout(step, 18);
  }

  _scroll() {
    const box = this.node.closest(".copilot-output");
    if (box) box.scrollTop = box.scrollHeight;
  }

  finish() {
    this.finished = true;
    if (this.buffer) {
      this.node.textContent += this.buffer;
      this.buffer = "";
    }
    this._scroll();
  }

  stop() {
    clearTimeout(this.timer);
    this.timer = null;
  }
}

async function streamChat(url, body, onEvent) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body)
  });
  if (!response.ok) {
    let detail = `请求失败（${response.status}）`;
    try {
      const data = await response.json();
      if (data && data.detail) detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
    } catch (_) { /* non-JSON error body */ }
    throw new Error(detail);
  }
  if (!response.body) throw new Error("浏览器不支持流式读取，请更换浏览器。");
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let index;
      while ((index = buffer.indexOf("\n\n")) >= 0) {
        const frame = buffer.slice(0, index);
        buffer = buffer.slice(index + 2);
        const line = frame.split("\n").find(part => part.startsWith("data:"));
        if (!line) continue;
        const payload = line.slice(5).trim();
        if (!payload) continue;
        try {
          onEvent(JSON.parse(payload));
        } catch (_) { /* ignore a malformed frame, keep the stream alive */ }
      }
    }
    const tail = buffer.trim();
    if (tail.startsWith("data:")) {
      try { onEvent(JSON.parse(tail.slice(5).trim())); } catch (_) {}
    }
  } finally {
    try { reader.releaseLock(); } catch (_) {}
  }
}

function showSources(container, sources) {
  if (!container || !sources.length) return;
  for (const note of sources) {
    if (!note || !note.author) continue;
    const box = document.createElement("details");
    const head = document.createElement("summary");
    head.textContent = "来源 · " + note.author + " · " + (note.created_at ? String(note.created_at).slice(0, 16).replace("T", " ") : "");
    const body = document.createElement("p");
    body.textContent = note.body || "";
    box.append(head, body);
    container.append(box);
  }
}

function liveAnswer(view, person, message) {
  const host = typeof chatHost === "function" ? chatHost(view) : view;
  const output = chatPart("output", host);
  if (!output) return null;
  if (!chatUI.turns.length && output.dataset.placeholder !== "kept") {
    output.replaceChildren();
  }
  const card = document.createElement("article");
  card.className = "chat-turn chat-live";
  card.innerHTML = `<header>我 <time>刚刚</time></header>
    <p></p>
    <div class="chat-answer">
      <header class="live-mode">任务助手 · 正在连接…</header>
      <details class="live-thinking" hidden><summary>思考过程</summary><p></p></details>
      <p class="live-text"></p>
      <ul class="live-tools" hidden></ul>
    </div>`;
  card.querySelector("p").textContent = message;
  output.append(card);
  output.scrollTop = output.scrollHeight;

  const modeNode = card.querySelector(".live-mode");
  const thinkBox = card.querySelector(".live-thinking");
  const thinkNode = card.querySelector(".live-thinking p");
  const textNode = card.querySelector(".live-text");
  const toolsNode = card.querySelector(".live-tools");
  const typewriter = new Typewriter(textNode);
  const job = { card, typewriter, done: false };
  streamUI.jobs.set(person, job);

  const addTool = (text) => {
    toolsNode.hidden = false;
    const item = document.createElement("li");
    // A skill run ends with a download path; make it clickable instead of
    // making the user copy it out of a log line.
    const match = String(text).match(/(\/api\/skill-outputs\/[\w-]+\/download)/);
    if (match) {
      item.append(document.createTextNode(String(text).replace(match[1], "")));
      const link = document.createElement("a");
      link.href = match[1];
      link.textContent = " 下载文件";
      link.className = "tool-link";
      item.append(link);
    } else {
      item.textContent = text;
    }
    toolsNode.append(item);
    output.scrollTop = output.scrollHeight;
  };

  return {
    job,
    handle(event) {
      switch (event.type) {
        case "start":
          modeNode.textContent = event.mode === "llm" ? "任务助手 · 模型回答（生成中）" : "任务助手 · 人工模式";
          if (event.context && event.context.summarised) {
            modeNode.textContent += " · 已压缩早期上下文";
          }
          if (event.context && event.context.memory) {
            renderMemoryHint(view, event.context.memory);
          }
          break;
        case "thinking":
          // Open on the first reasoning delta: the point of showing it is that
          // the user can watch it happen, not that they can dig for it later.
          if (thinkBox.hidden) thinkBox.open = true;
          thinkBox.hidden = false;
          thinkNode.textContent += event.delta || event.text || "";
          break;
        case "text":
          typewriter.push(event.delta || event.text || "");
          break;
        case "tool_call": {
          // The runtime announces a call once without arguments and again with
          // them; fold the second frame into the first instead of double-listing.
          const previous = toolsNode.lastElementChild;
          const label = `调用工具 ${event.name || ""}`;
          if (event.args && previous && previous.textContent === label) previous.remove();
          addTool(`${label}${event.args ? "（" + event.args + "）" : ""}`);
          break;
        }
        case "tool_result":
          addTool(`工具返回 ${event.name || ""}${event.preview || event.text ? "：" + (event.preview || event.text) : ""}`);
          break;
        case "done":
          job.done = true;
          typewriter.finish();
          modeNode.textContent = event.mode === "llm" ? "任务助手 · 模型回答" : "任务助手 · 人工模式";
          // A streamed turn is saved and re-rendered from history, so the
          // source cards appear through loadConversation. A replayed answer
          // has no run to reload and has to be shown here.
          if (event.turn_id) {
            loadConversation().catch(() => {});
          } else if (Array.isArray(event.sources) && event.sources.length) {
            showSources(card.querySelector(".chat-answer"), event.sources);
          }
          break;
        case "error":
          job.done = true;
          typewriter.stop();
          modeNode.textContent = "任务助手 · 生成失败";
          textNode.textContent = (event.message || "生成中断，请重试。") + "（没有保存半成品）";
          break;
        default:
          break;
      }
    },
    fail(message) {
      job.done = true;
      typewriter.stop();
      modeNode.textContent = "任务助手 · 生成失败";
      textNode.textContent = message || "生成中断，请重试。";
    }
  };
}

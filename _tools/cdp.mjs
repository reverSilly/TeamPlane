// Minimal Chrome DevTools Protocol driver for interaction checks.
// usage: node _tools/cdp.mjs <url> <expr-json-file>
import { readFileSync } from "node:fs";

const port = process.env.CDP_PORT || "9333";
const [url, exprFile] = process.argv.slice(2);
const steps = JSON.parse(readFileSync(exprFile, "utf8"));

async function listTargets() {
  const res = await fetch(`http://127.0.0.1:${port}/json/list`);
  return res.json();
}

const targets = await listTargets();
const page = targets.find((t) => t.type === "page");
if (!page) throw new Error("no page target");
const ws = new WebSocket(page.webSocketDebuggerUrl);
let seq = 0;
const pending = new Map();
ws.addEventListener("message", (ev) => {
  const msg = JSON.parse(ev.data);
  if (msg.id && pending.has(msg.id)) {
    const { resolve, reject } = pending.get(msg.id);
    pending.delete(msg.id);
    if (msg.error) reject(new Error(JSON.stringify(msg.error)));
    else resolve(msg.result);
  }
});
await new Promise((resolve, reject) => {
  ws.addEventListener("open", resolve, { once: true });
  ws.addEventListener("error", reject, { once: true });
});

function send(method, params = {}) {
  const id = ++seq;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((resolve, reject) => pending.set(id, { resolve, reject }));
}

await send("Page.enable");
await send("Runtime.enable");
await send("Page.navigate", { url });
await new Promise((r) => setTimeout(r, 2500));

for (const step of steps) {
  const out = await send("Runtime.evaluate", {
    expression: step.expr,
    awaitPromise: true,
    returnByValue: true,
    userGesture: true,
  });
  if (out.exceptionDetails) {
    console.log("EXC", step.label || step.expr.slice(0, 60), JSON.stringify(out.exceptionDetails.exception?.description || out.exceptionDetails.text));
  } else {
    console.log("OK", step.label || step.expr.slice(0, 60), JSON.stringify(out.result.value));
  }
  if (step.wait) await new Promise((r) => setTimeout(r, step.wait));
}
ws.close();
process.exit(0);

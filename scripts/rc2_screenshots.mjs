// RC2 界面截图：通过 CDP 驱动无头 Edge，逐页截图，并可点击按钮截取关键弹窗。
// 用法：node scripts/rc2_screenshots.mjs <baseUrl> <outDir> <conferenceId>
import fs from "node:fs";
import path from "node:path";

const [base, outDir, cid] = process.argv.slice(2);
const PORT = 9333;
fs.mkdirSync(outDir, { recursive: true });

const list = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
const page = list.find((t) => t.type === "page");
if (!page) throw new Error("no page target");
const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((r) => ws.addEventListener("open", r));

let seq = 0;
const pending = new Map();
ws.addEventListener("message", (ev) => {
  const msg = JSON.parse(ev.data);
  if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); }
});
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++seq;
  pending.set(id, (m) => (m.error ? reject(new Error(method + ": " + JSON.stringify(m.error))) : resolve(m.result)));
  ws.send(JSON.stringify({ id, method, params }));
});
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const waitFor = async (expr, timeout = 15000) => {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    const r = await send("Runtime.evaluate", { expression: expr, returnByValue: true });
    if (r.result?.value) return true;
    await sleep(250);
  }
  return false;
};

await send("Page.enable");
await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride",
  { width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false });

async function shot(name) {
  await sleep(400);
  const { data } = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
  fs.writeFileSync(path.join(outDir, name + ".png"), Buffer.from(data, "base64"));
  console.log("saved", name);
}

async function open(hash, readyExpr = "document.querySelector('#content') && !document.querySelector('#content .empty')") {
  await send("Page.navigate", { url: `${base}/#/${hash}?conference=${cid}` });
  await sleep(1200);
  await waitFor(readyExpr);
  await sleep(500);
}

const click = (sel) => send("Runtime.evaluate", { expression: `document.querySelector(${JSON.stringify(sel)})?.click()` });
const exists = (sel) => `!!document.querySelector(${JSON.stringify(sel)})`;

const pages = [
  ["01-人员总览", "participants"],
  ["02-房源与分房", "lodging"],
  ["03-现场总览-签到与联系", "onsite"],
  ["04-人员信息录入", "intake"],
  ["05-房型与房源录入", "rooms"],
  ["06-专家数据库", "experts"],
  ["07-单位数据库", "orgs"],
  ["08-报表导出", "reports"],
  ["09-工作汇报", "worklog"],
  ["10-变更记录", "events"],
  ["11-会议管理", "conferences"],
  ["12-字段设置", "fields"],
  ["13-数据包交换", "packages"],
  ["14-备份与恢复", "backups"],
  ["15-系统设置", "system"],
  ["16-使用帮助", "help"]
];

for (const [name, hash] of pages) {
  await open(hash);
  await shot(name);
}

// 关键弹窗：新增人员 / 显示字段与排序 / 分房设置 / 释放房源 / 现场待办
const clearOverlays = () => send("Runtime.evaluate", { expression: "document.querySelectorAll('.overlay, .drawer-wrap').forEach(e=>e.remove())" });

await open("participants");
await click("#add");
await waitFor(exists(".overlay .modal"));
await shot("17-新增人员弹窗");
await clearOverlays();

await open("participants");
await click("#cols");
await waitFor(exists(".overlay .modal"));
await shot("18-显示字段与排序");
await clearOverlays();

await open("participants");
await send("Runtime.evaluate", { expression: `document.querySelector('[data-view]')?.click()` });
await sleep(1500);
await shot("22-人员详情抽屉");
await clearOverlays();

await open("lodging");
await send("Runtime.evaluate", { expression: `[...document.querySelectorAll('button')].find(b=>b.textContent.includes('分房设置'))?.click()` });
await sleep(900);
await shot("19-分房设置弹窗");
await clearOverlays();

await open("lodging");
await send("Runtime.evaluate", { expression: `[...document.querySelectorAll('button')].find(b=>b.textContent.includes('释放房源'))?.click()` });
await sleep(1200);
await send("Runtime.evaluate", {
  expression: `(() => { const s = document.querySelector('.overlay [name=room_id]'); if (s) { s.selectedIndex = 0; s.dispatchEvent(new Event('change', {bubbles:true})); } })()`,
});
await sleep(1500);
await shot("20-释放房源弹窗");
await clearOverlays();

await open("onsite");
await send("Runtime.evaluate", { expression: `[...document.querySelectorAll('.tab')].find(b=>b.textContent.includes('待办事项'))?.click()` });
await sleep(1200);
await shot("21-现场待办事项");

ws.close();
console.log("done");

import { api } from "./api.js";
import { esc, openModal, toast, errText } from "./ui.js";
import { conferences, getConferenceId, setConferenceId } from "./session.js";
import * as conferencesPage from "./pages/conferences.js";
import * as experts from "./pages/experts.js";
import * as participants from "./pages/participants.js";
import * as intake from "./pages/intake.js";
import * as rooms from "./pages/rooms.js";
import * as orgs from "./pages/orgs.js";
import * as fields from "./pages/fields.js";
import * as events from "./pages/events.js";
import * as attachments from "./pages/attachments.js";
import * as lodging from "./pages/lodging.js";
import * as onsite from "./pages/onsite.js";
import * as system from "./pages/system.js";
import * as reports from "./pages/reports.js";
import * as historyPage from "./pages/history.js";
import * as worklog from "./pages/worklog.js";
import * as backups from "./pages/backups.js";
import * as packages from "./pages/packages.js";
import * as insight from "./pages/insight.js";
import * as help from "./pages/help.js";

const ROUTES = [
  { path: "", nav: "participants", page: participants },
  { path: "participants", nav: "participants", page: participants },
  { path: "lodging", nav: "lodging", page: lodging },
  { path: "onsite", nav: "onsite", page: onsite },
  { path: "intake", nav: "intake", page: intake },
  { path: "rooms", nav: "rooms", page: rooms },
  { path: "experts", nav: "experts", page: experts },
  { path: "orgs", nav: "orgs", page: orgs },
  { path: "reports", nav: "reports", page: reports },
  { path: "worklog", nav: "worklog", page: worklog },
  { path: "events", nav: "events", page: events },
  { path: "conferences", nav: "conferences", page: conferencesPage },
  { path: "fields", nav: "fields", page: fields },
  { path: "packages", nav: "packages", page: packages },
  { path: "backups", nav: "backups", page: backups },
  { path: "system", nav: "system", page: system },
  { path: "help", nav: "help", page: help },
  { path: "history", nav: "backups", page: historyPage },
  { path: "attachments", nav: "events", page: attachments },
];

const NAV = [
  { id: "overview", label: "总览", items: [["participants", "☰", "人员总览"], ["lodging", "▥", "房源与分房"], ["onsite", "◉", "现场总览"]] },
  { id: "entry", label: "数据录入", items: [["intake", "✎", "人员信息录入"], ["rooms", "⌂", "房型与房源录入"]] },
  { id: "library", label: "资料库", items: [["experts", "◎", "专家数据库"], ["orgs", "⌗", "单位数据库"]] },
  { id: "records", label: "报表与记录", items: [["reports", "▦", "报表导出"], ["worklog", "✎", "工作汇报"], ["events", "◷", "变更记录"]] },
  { id: "admin", label: "系统管理", items: [["conferences", "▤", "会议管理"], ["fields", "≡", "字段设置"], ["packages", "⇄", "数据包交换"], ["backups", "⛁", "备份与恢复"], ["system", "⚙", "系统设置"], ["help", "?", "使用帮助"]] },
];

const GROUP_KEY = "hz_nav_open";
const state = { info: null, page: null };

export async function refreshInfo() {
  try {
    state.info = await api.get("/api/system/info");
  } catch (err) {
    toast("读取系统信息失败：" + errText(err), "err");
    return;
  }
  renderHeader();
}

function renderHeader() {
  const info = state.info;
  if (!info) return;
  const op = info.operator || {};
  const identity = info.identity || {};
  document.querySelector("#tb-op").textContent = op.name || "未设置操作人";
  document.querySelector("#tb-op").title = op.role ? `${op.name}（${op.role}）` : "在系统设置中填写";
  document.querySelector("#tb-device").textContent = info.device_id ? "本机运行" : "本机未注册";
  document.querySelector("#tb-version").textContent = `v${info.app_version}`;
  const dot = document.querySelector("#tb-dot");
  dot.className = "dot" + (identity.pending_decision ? " warn" : "");
  dot.title = identity.pending_decision ? "设备身份待确认" : "本地服务运行正常";
  if (identity.pending_decision) document.querySelector("#tb-alert").style.display = "";
}

function resolveHash() {
  const raw = (location.hash || "").replace(/^#/, "").replace(/%3F/gi, "?");
  const [pathPart, queryPart] = raw.split("?");
  const parts = pathPart.split("/").filter(Boolean);
  const query = new URLSearchParams(queryPart || "");
  if (parts.length === 3 && parts[0] === "conferences" && parts[2] === "overview") {
    return { route: ROUTES.find((r) => r.path === "conferences"), params: { id: parts[1], query } };
  }
  if (parts.length === 2 && parts[0] === "conferences") {
    return { route: ROUTES.find((r) => r.path === "conferences"), params: { id: parts[1], query } };
  }
  const key = parts[0] || "";
  const route = ROUTES.find((r) => r.path === key) || ROUTES[0];
  return { route, params: { query } };
}

function openGroups() {
  try {
    const saved = JSON.parse(localStorage.getItem(GROUP_KEY) || '["overview"]');
    return Array.isArray(saved) && saved.length ? new Set(saved) : new Set(["overview"]);
  } catch { return new Set(["overview"]); }
}

function saveGroups(set) {
  localStorage.setItem(GROUP_KEY, JSON.stringify([...set]));
}

function renderNav(active, activePage = null) {
  const open = openGroups();
  const group = NAV.find((g) => g.items.some(([id]) => id === active));
  if (group && !open.has(group.id)) { open.add(group.id); saveGroups(open); }
  document.querySelector("#nav").innerHTML = NAV.map((g) => `
    <div class="nav-group ${open.has(g.id) ? "open" : ""}" data-group="${g.id}">
      <button class="nav-head" data-toggle="${g.id}"><span class="chev">${open.has(g.id) ? "▾" : "▸"}</span>${esc(g.label)}</button>
      <div class="nav-items">
        ${g.items.map(([nav, ic, label]) => {
          const id = activePage === "conferences" && nav === "conferences" ? "conferences" : nav;
          return `<a href="#/${nav}" data-nav="${nav}" class="${nav === active ? "active" : ""}"><span class="ic">${ic}</span>${esc(label)}</a>`;
        }).join("")}
      </div>
    </div>`).join("");
  document.querySelectorAll("[data-toggle]").forEach((b) => {
    b.onclick = () => {
      const set = openGroups();
      const id = b.dataset.toggle;
      if (set.has(id)) set.delete(id); else set.add(id);
      saveGroups(set);
      renderNav(active, activePage);
    };
  });
}

let renderToken = 0;

async function renderPage() {
  const { route, params } = resolveHash();
  const token = ++renderToken;
  renderNav(route.nav, route.path);
  const content = document.querySelector("#content");
  content.innerHTML = `<div class="empty"><div class="big">···</div>正在加载</div>`;
  try {
    const result = await route.page.mount(content, params);
    if (token !== renderToken) return;
    if (result && result.title) document.querySelector("#page-title").textContent = result.title;
    if (result && result.crumb) document.querySelector("#page-crumb").textContent = result.crumb;
  } catch (err) {
    if (token !== renderToken) return;
    content.innerHTML = `<div class="alert red">页面加载失败：${esc(errText(err))}</div>`;
  }
}

async function renderConferenceSwitch() {
  const items = await conferences();
  const current = getConferenceId();
  const sel = document.querySelector("#nav-conf");
  if (!sel) return;
  sel.innerHTML = items.length
    ? items.map((c) => `<option value="${esc(c.conference_id)}" ${c.conference_id === current ? "selected" : ""}>${esc(c.name)}</option>`).join("")
    : `<option value="">尚未新建会议</option>`;
  sel.onchange = () => {
    setConferenceId(sel.value);
    if (location.hash.replace(/^#\/?/, "") === "" || location.hash === "#/") location.hash = "#/participants";
    renderPage();
  };
}

async function ensureOperatorAndIdentity() {
  const info = state.info;
  if (!info) return;
  const identity = info.identity || {};
  if (identity.pending_decision) {
    const m = openModal({
      title: "检测到数据位于新的电脑",
      html: `<div class="alert" style="margin-bottom:14px">请确认这台电脑上的数据来源：完整迁移会保留原设备标识；复制协作会给本副本生成新的设备标识。</div>
        <dl class="kv"><dt>当前设备</dt><dd class="mono">${esc(identity.device_id)}</dd>
          <dt>登记机器</dt><dd class="mono">${esc(identity.machine_key)}</dd></dl>`,
      footer: `<button class="btn" data-later>暂不处理</button>
        <button class="btn" data-copy>这是复制给他人使用</button>
        <button class="btn primary" data-migrate>这是完整迁移</button>`,
      wide: true,
    });
    const go = async (mode) => {
      try {
        await api.post("/api/system/identity/resolve", { mode });
        toast(mode === "migrate" ? "已确认完整迁移" : "已生成新的设备标识", "ok");
        m.close();
        await refreshInfo();
        renderPage();
      } catch (err) { toast(errText(err), "err"); }
    };
    m.foot.querySelector("[data-migrate]").onclick = () => go("migrate");
    m.foot.querySelector("[data-copy]").onclick = () => go("copy");
    m.foot.querySelector("[data-later]").onclick = m.close;
    return;
  }
  if (!(info.operator && info.operator.name)) {
    const m = openModal({
      title: "设置本机操作人",
      html: `<div class="alert blue" style="margin-bottom:14px">所有正式变更都会记录操作人；多人共用电脑时，交接前请修改为当前使用者。</div>
        <label class="fld"><span>姓名<b>*</b></span><input class="input" name="name" placeholder="例如：桂浩源"></label>
        <label class="fld"><span>角色 / 分工</span><input class="input" name="role" placeholder="例如：会务负责人"></label>`,
      footer: `<button class="btn" data-later>稍后设置</button><button class="btn primary" data-ok>保存</button>`,
    });
    m.foot.querySelector("[data-ok]").onclick = async () => {
      const name = m.body.querySelector('[name="name"]').value.trim();
      const role = m.body.querySelector('[name="role"]').value.trim();
      if (!name) { toast("请填写姓名", "err"); return; }
      try {
        await api.put("/api/system/operator", { name, role });
        m.close();
        toast("操作人已设置", "ok");
        await refreshInfo();
      } catch (err) { toast(errText(err), "err"); }
    };
    m.foot.querySelector("[data-later]").onclick = m.close;
  }
}

function boot() {
  document.body.innerHTML = `
  <div class="layout">
    <aside class="sidebar">
      <div class="brand"><h1>会务住宿管理</h1><small>会议嘉宾与住宿管理系统</small></div>
      <div class="conf-switch"><label>当前会议</label><select class="select" id="nav-conf"></select></div>
      <nav class="nav" id="nav"></nav>
      <footer>数据与程序分离存储<br>所有变更自动留痕 · 离线运行</footer>
    </aside>
    <section class="main">
      <header class="topbar">
        <div><div id="page-title">人员总览</div><div class="crumb" id="page-crumb">按省份分类查看全部会议人员</div></div>
        <div class="spacer"></div>
        <span class="chip" id="tb-device">设备</span>
        <span class="chip" id="tb-version">版本</span>
        <span class="chip"><span class="dot" id="tb-dot"></span><span id="tb-op">操作人</span></span>
        <a class="btn sm" href="#/system" id="tb-alert" style="display:none">身份待确认</a>
      </header>
      <main class="content" id="content"></main>
    </section>
  </div>`;
  window.addEventListener("hashchange", renderPage);
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      const overlays = document.querySelectorAll(".overlay, .drawer-wrap");
      if (overlays.length) overlays[overlays.length - 1].remove();
    }
  });
  refreshInfo().then(async () => {
    await ensureOperatorAndIdentity();
    await renderConferenceSwitch();
    renderPage();
  });
}

boot();

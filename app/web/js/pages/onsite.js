import { api } from "../api.js";
import {
  esc, badge, toast, errText, openDrawer, openModal, auditDialog, field, collect, fmtTime, genderText,
} from "../ui.js";
import { pageConference, currentConference } from "../session.js";
import { openImportWizard } from "./onsite_shared.js";

const ATT = { pending: "待确认", confirmed: "确认参会", declined: "确认不来", alternate: "备选" };
const CONTACT = { not_contacted: "未联系", contacted: "已联系", no_answer: "未接电话", waiting_feedback: "等待反馈" };
const LODGING = { pending: "待安排", arranged: "已安排", await_checkin: "待入住", checked_in: "已入住",
  self: "自行住宿", cancelled: "取消住宿", checked_out: "已退房", none: "无需住宿" };
const PRIORITY = { low: "低", normal: "普通", high: "高", urgent: "紧急" };
const TSTATUS = { pending: "待处理", processing: "处理中", waiting: "等待反馈", done: "已完成", cancelled: "已取消" };
const CATEGORY = { contact: "联系人员", verify: "核实信息", lodging: "住宿协调", room: "房源调整", manual: "其他事项" };

export async function mount(el, params) {
  const conferenceId = pageConference(params);
  if (!conferenceId) {
    el.innerHTML = `<section class="card"><div class="empty">请先在「会议管理」中新建会议</div></section>`;
    return { title: "现场总览", crumb: "尚未选择会议" };
  }
  const conf = await currentConference();
  const state = { conferenceId, tab: "signin", data: null, people: [], tasks: [], filter: "open" };

  el.innerHTML = `<div id="stats"></div>
    <section class="card">
      <div class="tabs" id="tabs">
        <button class="tab active" data-tab="signin">签到与联系</button>
        <button class="tab" data-tab="tasks">待办事项</button>
      </div>
      <div class="bd" id="panel"></div>
    </section>`;

  const loadStats = async () => {
    state.data = await api.get(`/api/conferences/${conferenceId}/onsite/overview`);
    const p = state.data.people;
    const cards = [
      ["登记人数", p.total, "total"],
      ["已签到", p.checked_in, "checked_in"],
      ["未签到", p.not_checked_in_current, "not_checked_in"],
      ["确认不来", p.declined, "declined"],
      ["未接电话", p.no_answer, "no_answer"],
      ["延迟到达", p.delayed, "delayed"],
    ];
    el.querySelector("#stats").innerHTML = `<div class="stat-grid">${cards.map(([k, v, metric]) =>
      `<div class="stat clickable" data-metric="${metric}"><div class="k">${k}</div><div class="v">${v}</div></div>`).join("")}</div>`;
    el.querySelectorAll("[data-metric]").forEach((c) => { c.onclick = () => drill(c.dataset.metric); });
  };

  const load = async () => {
    await loadStats();
    if (state.tab === "signin") {
      const res = await api.get(`/api/conferences/${conferenceId}/checkin/overview`);
      state.people = res.items || [];
      const overview = await api.get(`/api/participants/overview?conference_id=${conferenceId}`);
      const extra = new Map((overview.items || []).map((x) => [x.participant_id, x]));
      state.people.forEach((p) => {
        const e = extra.get(p.participant_id) || {};
        p.note = e.note || "";
        p.phone = p.phone || e.phone || "";
        p.assignment = e.assignment || null;
      });
      drawSignin(el.querySelector("#panel"));
    } else {
      await loadTasks();
    }
  };

  el.querySelectorAll(".tab").forEach((b) => {
    b.onclick = () => {
      state.tab = b.dataset.tab;
      el.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b));
      load();
    };
  });

  const drill = async (metric) => {
    if (metric === "total") {
      openPeopleDrawer(state.people, "登记人员名单");
      return;
    }
    const res = await api.get(`/api/conferences/${conferenceId}/onsite/drill?metric=${metric}`);
    openPeopleDrawer(res.items || [], `${({ checked_in: "已签到", not_checked_in: "未签到", declined: "确认不来", no_answer: "未接电话", delayed: "延迟到达" })[metric] || ""}名单`);
  };

  const drawSignin = (panel) => {
    panel.innerHTML = `<div class="toolbar">
        <input class="input search" id="q" placeholder="搜索姓名 / 单位">
        <select class="select" id="f-sign"><option value="">全部签到情况</option><option value="1">已签到</option><option value="0">未签到</option></select>
        <span class="spacer"></span>
        <button class="btn sm" id="import">导入签到表</button>
        <button class="btn sm" id="records">签到记录 / 撤销</button>
        <button class="btn sm primary" id="batch">批量签到</button>
      </div>
      <div style="max-height:calc(100vh - 330px);overflow:auto">
        <table class="tbl"><thead><tr><th style="width:34px"><input type="checkbox" id="all"></th><th>姓名</th><th>单位</th>
          <th>联系方式</th><th>签到情况</th><th>联系情况</th><th>当前安排房型</th><th>备注</th><th>操作</th></tr></thead>
          <tbody id="body"></tbody></table></div>`;
    const draw = () => {
      const q = panel.querySelector("#q").value.trim().toLowerCase();
      const f = panel.querySelector("#f-sign").value;
      const list = state.people.filter((p) => {
        if (q && ![p.name, p.org_name_snapshot].some((v) => String(v || "").toLowerCase().includes(q))) return false;
        if (f === "1" && p.checkin_status !== "checked_in") return false;
        if (f === "0" && p.checkin_status === "checked_in") return false;
        return true;
      });
      panel.querySelector("#body").innerHTML = list.map((p) => `<tr>
        <td><input type="checkbox" data-check="${esc(p.participant_id)}" ${p.checkin_status === "checked_in" ? "disabled" : ""}></td>
        <td><b>${esc(p.name)}</b>${p.delayed ? ` ${badge("延迟", "amber")}` : ""}</td>
        <td class="small">${esc(p.org_name_snapshot || "—")}<div class="muted">${esc(p.province || "")}</div></td>
        <td class="mono small">${esc(p.phone || "—")}</td>
        <td>${p.checkin_status === "checked_in" ? badge("已签到", "green") : badge("未签到", "gray")}</td>
        <td>${esc(CONTACT[p.contact_status] || p.contact_status || "—")}</td>
        <td>${esc(p.assignment ? `${p.assignment.room_type_name || ""} ${p.assignment.label || ""}`.trim() : (LODGING[p.lodging_status] || "—"))}</td>
        <td class="small" data-col="note">${esc(p.note || "—")}</td>
        <td class="small nowrap">
          ${p.checkin_status === "checked_in" ? "" : `<button class="btn sm" data-in="${esc(p.participant_id)}">签到</button>`}
          <button class="btn sm" data-arr="${esc(p.participant_id)}">到达</button>
          <button class="btn sm" data-con="${esc(p.participant_id)}">联系</button>
          <button class="btn sm" data-dec="${esc(p.participant_id)}">确认不来</button>
        </td></tr>`).join("") || `<tr><td colspan="9"><div class="empty">没有匹配的人员</div></td></tr>`;
      panel.querySelector("#all").onclick = (e) => panel.querySelectorAll("[data-check]:not(:disabled)").forEach((x) => { x.checked = e.target.checked; });
      panel.querySelectorAll("[data-in]").forEach((b) => { b.onclick = () => checkIn(b.dataset.in); });
      panel.querySelectorAll("[data-arr]").forEach((b) => { b.onclick = () => arrivalForm(b.dataset.arr); });
      panel.querySelectorAll("[data-con]").forEach((b) => { b.onclick = () => contactForm(b.dataset.con); });
      panel.querySelectorAll("[data-dec]").forEach((b) => { b.onclick = () => decline(b.dataset.dec); });
    };
    panel.querySelector("#q").oninput = draw;
    panel.querySelector("#f-sign").onchange = draw;
    panel.querySelector("#records").onclick = recordsDrawer;
    panel.querySelector("#import").onclick = () => openImportWizard({ conferenceId, kind: "checkin", onDone: load });
    panel.querySelector("#batch").onclick = () => batchForm(panel);
    draw();
  };

  const checkIn = async (pid) => {
    const a = await auditDialog({ title: "确认现场签到", note: "签到只记录签到时间与签到状态，不改变住宿安排。" });
    if (!a) return;
    try {
      await api.post(`/api/participants/${pid}/checkin`, { method: "manual", source: "现场签到", ...a.audit });
      toast("已签到", "ok");
      load();
    } catch (err) { toast(errText(err), "err"); }
  };

  const batchForm = (panel) => {
    const ids = [...panel.querySelectorAll("[data-check]:checked")].map((x) => x.dataset.check);
    if (!ids.length) { toast("请先勾选人员", "err"); return; }
    const m = openModal({
      title: `批量签到 ${ids.length} 人`,
      html: `${field("签到时间（留空为当前时间）", "checkin_at", { type: "datetime-local" })}
        ${field("备注", "note", { type: "textarea" })}`,
      footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>确认签到</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = m.close;
    m.foot.querySelector("[data-ok]").onclick = async () => {
      const a = await auditDialog({ title: "批量签到说明" });
      if (!a) return;
      try {
        await api.post(`/api/conferences/${conferenceId}/checkin/batch`, { participant_ids: ids, ...collect(m.body), ...a.audit });
        toast("批量签到已写入", "ok");
        m.close();
        load();
      } catch (err) { toast(errText(err), "err"); }
    };
  };

  const recordsDrawer = async () => {
    const d = await api.get(`/api/conferences/${conferenceId}/checkin/records`);
    const items = d.items || [];
    const dr = openDrawer({
      title: "签到记录", subtitle: `共 ${items.length} 条`,
      html: `<table class="tbl"><thead><tr><th>姓名</th><th>签到时间</th><th>方式</th><th>状态</th><th></th></tr></thead><tbody>
        ${items.map((r) => `<tr><td>${esc(r.name)}</td><td class="small">${esc(r.checkin_at || "")}</td>
          <td class="small">${esc({ manual: "现场操作", batch: "批量签到", import: "签到表导入" }[r.method] || "现场操作")}</td>
          <td>${r.status === "active" ? "有效" : "已撤销"}</td>
          <td>${r.status === "active" ? `<button class="btn sm danger" data-rev="${esc(r.checkin_id)}">撤销</button>` : ""}</td></tr>`).join("")}
        </tbody></table>`,
      actions: `<button class="btn" id="close">关闭</button>`,
    });
    dr.foot.querySelector("#close").onclick = dr.close;
    dr.body.querySelectorAll("[data-rev]").forEach((b) => {
      b.onclick = async () => {
        const a = await auditDialog({ title: "撤销错误签到", note: "撤销必须填写原因，签到记录保留为已撤销，可追溯。" });
        if (!a) return;
        try {
          await api.post(`/api/checkin/${b.dataset.rev}/revoke`, { reason: a.audit.description, ...a.audit });
          toast("已撤销签到", "ok");
          dr.close();
          load();
        } catch (err) { toast(errText(err), "err"); }
      };
    });
  };

  const arrivalForm = (pid) => {
    const m = openModal({
      title: "预计到达 / 延迟到达",
      html: `${field("预计到达时间", "expected_at", { type: "datetime-local" })}
        ${field("延迟到达标记", "delayed", { options: [["0", "正常"], ["1", "延迟到达"]], value: "0" })}
        ${field("延迟原因", "delay_reason")}
        ${field("交通 / 车次信息", "transport_note")}`,
      footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>保存</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = m.close;
    m.foot.querySelector("[data-ok]").onclick = async () => {
      const a = await auditDialog({ title: "到达计划变更" });
      if (!a) return;
      const d = collect(m.body);
      try {
        await api.post(`/api/participants/${pid}/arrival-plan`, {
          expected_at: d.expected_at || null, delayed: d.delayed === "1", delay_reason: d.delay_reason,
          transport_note: d.transport_note, ...a.audit,
        });
        toast("到达计划已保存", "ok");
        m.close();
        load();
      } catch (err) { toast(errText(err), "err"); }
    };
  };

  const contactForm = (pid) => {
    const m = openModal({
      title: "联系情况登记",
      html: `${field("联系方式", "channel", { options: ["电话", "微信", "短信", "邮件", "现场"], value: "电话" })}
        ${field("联系结果", "result", { options: [["contacted", "已联系"], ["no_answer", "未接电话"], ["waiting_feedback", "等待反馈"], ["not_contacted", "未联系"]], value: "contacted" })}
        ${field("联系时间（留空为当前）", "contacted_at", { type: "datetime-local" })}
        ${field("备注", "note", { type: "textarea" })}`,
      footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>记录</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = m.close;
    m.foot.querySelector("[data-ok]").onclick = async () => {
      const a = await auditDialog({ title: "联系登记" });
      if (!a) return;
      try {
        await api.post(`/api/participants/${pid}/contact-log`, { ...collect(m.body), ...a.audit });
        toast("联系情况已记录", "ok");
        m.close();
        load();
      } catch (err) { toast(errText(err), "err"); }
    };
  };

  const decline = async (pid) => {
    const a = await auditDialog({ title: "登记确认不来", note: "确认不来只更新参会状态；如仍有住宿安排请到「房源与分房」释放。" });
    if (!a) return;
    try {
      await api.post(`/api/participants/${pid}/status`, { dimension: "attendance", code: "declined", ...a.audit });
      toast("已登记确认不来", "ok");
      load();
    } catch (err) { toast(errText(err), "err"); }
  };

  /* --------------- 待办事项 --------------- */

  const loadTasks = async () => {
    state.tasks = await api.get(`/api/conferences/${conferenceId}/tasks`).then((d) => d.items || []);
    drawTasks(el.querySelector("#panel"));
  };

  const drawTasks = (panel) => {
    const open = state.tasks.filter((t) => !["done", "cancelled"].includes(t.status));
    const done = state.tasks.filter((t) => ["done", "cancelled"].includes(t.status));
    const list = state.filter === "open" ? open : done;
    panel.innerHTML = `<div class="toolbar">
        <select class="select" id="f-status">
          <option value="open" ${state.filter === "open" ? "selected" : ""}>未完成（${open.length}）</option>
          <option value="done" ${state.filter === "done" ? "selected" : ""}>已完成 / 已取消（${done.length}）</option>
        </select>
        <span class="spacer"></span>
        <button class="btn primary" id="new">＋ 新建待办</button>
      </div>
      <table class="tbl"><thead><tr><th>事项</th><th>类别</th><th>优先级</th><th>关联人员 / 房间</th><th>状态</th><th>截止</th><th></th></tr></thead><tbody>
      ${list.map((t) => `<tr>
        <td><b>${esc(t.title)}</b>${t.reason ? `<div class="small muted">${esc(t.reason)}</div>` : ""}</td>
        <td>${esc(CATEGORY[t.category] || t.category || "其他事项")}</td>
        <td>${esc(PRIORITY[t.priority] || t.priority || "普通")}</td>
        <td class="small">${esc(t.related_org_name || (t.related_participant_id ? "相关人员" : "—"))}</td>
        <td>${badge(TSTATUS[t.status] || t.status, t.status === "done" ? "green" : t.status === "urgent" ? "red" : "")}</td>
        <td class="small">${esc(fmtTime(t.due_at) || "—")}</td>
        <td class="small nowrap"><button class="btn sm" data-open="${esc(t.task_id)}">处理</button></td></tr>`).join("")
      || `<tr><td colspan="7"><div class="empty">暂无待办事项</div></td></tr>`}</tbody></table>`;
    panel.querySelector("#f-status").onchange = (e) => { state.filter = e.target.value; drawTasks(panel); };
    panel.querySelector("#new").onclick = () => taskDialog();
    panel.querySelectorAll("[data-open]").forEach((b) => { b.onclick = () => taskDialog(state.tasks.find((t) => t.task_id === b.dataset.open)); });
  };

  const taskDialog = (task = null) => {
    const m = openModal({
      title: task ? `处理待办 · ${task.title}` : "新建待办",
      wide: true,
      html: `<div class="grid c2">
          ${field("事项名称", "title", { value: task?.title || "", required: true, placeholder: "如：联系张老师确认到达时间" })}
          ${field("类别", "category", { options: Object.entries(CATEGORY).map(([v, l]) => ({ value: v, label: l })), value: task?.category || "contact" })}
        </div>
        <div class="grid c3">
          ${field("优先级", "priority", { options: Object.entries(PRIORITY).map(([v, l]) => ({ value: v, label: l })), value: task?.priority || "normal" })}
          ${field("截止时间", "due_at", { type: "datetime-local", value: task?.due_at || "" })}
          ${field("负责人", "assignee", { value: task?.assignee || "" })}
        </div>
        ${field("事项说明", "reason", { type: "textarea", rows: 2, value: task?.reason || "" })}
        ${task ? `<div class="grid c2">${field("处理状态", "status", { options: Object.entries(TSTATUS).map(([v, l]) => ({ value: v, label: l })), value: task.status })}
          ${field("处理结果 / 记录", "note", { type: "textarea", rows: 2 })}</div>` : ""}`,
      footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>${task ? "保存处理" : "创建"}</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = m.close;
    m.foot.querySelector("[data-ok]").onclick = async () => {
      const d = collect(m.body);
      if (!d.title && !task) { toast("请填写事项名称", "err"); return; }
      const a = await auditDialog({ title: task ? "更新待办事项" : "创建待办事项" });
      if (!a) return;
      try {
        if (task) {
          await api.patch(`/api/tasks/${task.task_id}`, {
            status: d.status, result: d.note || null, assignee: d.assignee, due_at: d.due_at || null, ...a.audit,
          });
          if (d.note) await api.post(`/api/tasks/${task.task_id}/log`, { action: "note", note: d.note, status: d.status, ...a.audit });
        } else {
          await api.post(`/api/conferences/${conferenceId}/tasks`, {
            title: d.title, category: d.category, priority: d.priority, reason: d.reason || null,
            assignee: d.assignee || null, due_at: d.due_at || null, source_type: "人工创建", ...a.audit,
          });
        }
        toast("待办已保存", "ok");
        m.close();
        loadTasks();
      } catch (err) { toast(errText(err), "err"); }
    };
  };

  await load();
  return { title: "现场总览", crumb: `${conf?.name || ""} · 签到联系与待办` };
}

function openPeopleDrawer(items, title) {
  const rows = items.map((p) => `<tr><td>${esc(p.name || "")}</td><td class="small">${esc(p.org_name_snapshot || "—")}</td>
    <td class="mono small">${esc(p.phone || "—")}</td><td class="small">${esc(p.province || "—")}</td>
    <td class="small">${esc(p.stay_room_no || p.expected_at || "—")}</td></tr>`).join("");
  const d = openDrawer({
    title, subtitle: `共 ${items.length} 人`,
    html: `<table class="tbl"><thead><tr><th>姓名</th><th>单位</th><th>联系方式</th><th>省份</th><th>备注 / 房间</th></tr></thead><tbody>
      ${rows || `<tr><td colspan="5"><div class="empty">没有人员</div></td></tr>`}</tbody></table>`,
    actions: `<button class="btn" id="close">关闭</button>`,
  });
  d.foot.querySelector("#close").onclick = d.close;
}

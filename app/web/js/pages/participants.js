import { api, qs } from "../api.js";
import {
  esc, badge, toast, errText, openModal, openDrawer, auditDialog, field, optionsHTML,
  genderText, attendanceText, lodgingText,
} from "../ui.js";
import { pageConference, currentConference } from "../session.js";
import { prefForm } from "./pref.js";
import { manualEntryDialog } from "./intake.js";
import { provinceOptions } from "../regions.js";

const COLUMNS_KEY = "hz_people_columns_v2";

// 默认列：与 RC2 确认的十项字段一致
const DEFAULT_KEYS = ["name", "org_name_snapshot", "position", "title", "gender", "phone",
  "preference_text", "room_type", "roommate_names", "note"];

const FIELD_DEFS = [
  ["name", "姓名"], ["org_name_snapshot", "单位"], ["position", "职务"], ["title", "职称"],
  ["gender", "性别"], ["phone", "联系方式"], ["preference_text", "原住宿意愿"],
  ["room_type", "当前安排房型"], ["roommate_names", "合住人员"], ["note", "备注"],
  ["province", "省份"], ["dept_name_snapshot", "部门"], ["level", "职级"], ["age", "年龄"],
  ["attendance_status", "参会状态"], ["contact_status", "联系状态"],
  ["checkin_status", "签到状态"], ["lodging_status", "住宿状态"],
];

const CONTACT_TEXT = { not_contacted: "未联系", contacted: "已联系", no_answer: "未接电话", waiting_feedback: "等待反馈" };
const CHECKIN_TEXT = { checked_in: "已签到", not_checked_in: "未签到" };

function loadColumns() {
  try {
    const saved = JSON.parse(localStorage.getItem(COLUMNS_KEY) || "null");
    if (Array.isArray(saved) && saved.length) return saved;
  } catch { /* ignore */ }
  return DEFAULT_KEYS.map((key) => ({ key, custom: false }));
}

function saveColumns(cols) {
  localStorage.setItem(COLUMNS_KEY, JSON.stringify(cols));
}

export async function mount(el, params) {
  const conferenceId = pageConference(params);
  if (!conferenceId) {
    el.innerHTML = `<section class="card"><div class="empty"><div class="big">▤</div>请先在「会议管理」中新建会议</div></section>`;
    return { title: "人员总览", crumb: "尚未选择会议" };
  }
  const [conf, orgs, fields, roomTypes] = await Promise.all([
    currentConference(), api.get("/api/orgs"),
    api.get(`/api/fields?scope=participant&conference_id=${conferenceId}`),
    api.get(`/api/conferences/${conferenceId}/room-types`),
  ]);
  const customFields = fields.items.filter((f) => f.is_active && f.storage === "json");
  let columns = loadColumns();
  const state = {
    conference_id: conferenceId,
    group_by: "province", sort: "name", order: "asc",
    q: "", province: "", attendance: "", lodging: "", has_note: false,
    selected: new Set(), data: null, collapsed: new Set(),
    fields: fields.items, roomTypes: roomTypes.items || [], conf,
  };

  el.innerHTML = `
    <section class="card">
      <div class="toolbar">
        <input class="input search" id="q" placeholder="搜索姓名 / 单位 / 联系方式 / 备注">
        <select class="select" id="prov">${optionsHTML(orgs.provinces || [], "", "全部省份")}</select>
        <select class="select" id="att">
          <option value="">全部参会状态</option>
          ${Object.entries(attendanceText).map(([v, l]) => `<option value="${v}">${l}</option>`).join("")}
        </select>
        <select class="select" id="lod">
          <option value="">全部住宿状态</option>
          ${Object.entries(lodgingText).map(([v, l]) => `<option value="${v}">${l}</option>`).join("")}
        </select>
        <label class="small" style="display:flex;align-items:center;gap:6px"><input type="checkbox" id="note-only">仅有备注</label>
        <span class="spacer"></span>
        <button class="btn sm" id="cols">显示字段与排序</button>
        <button class="btn sm" id="export">导出当前名单</button>
        <button class="btn sm" id="batch" disabled>批量修改（0）</button>
        <button class="btn primary" id="add">＋ 新增人员</button>
      </div>
      <div class="bd flex wrap small muted" id="stat"></div>
      <div class="bd tight" style="max-height:calc(100vh - 250px);overflow:auto">
        <table class="tbl sticky-name"><thead id="thead"></thead><tbody id="tbody"></tbody></table>
      </div>
    </section>`;

  const colLabel = (col) => col.label || FIELD_DEFS.find(([k]) => k === col.key)?.[1]
    || (customFields.find((f) => f.field_id === col.key)?.label ? `自定义：${customFields.find((f) => f.field_id === col.key).label}` : col.key);

  const reload = async () => {
    const p = { group_by: state.group_by, sort: state.sort, order: state.order, conference_id: state.conference_id };
    if (state.q) p.q = state.q;
    if (state.province) p.province = state.province;
    if (state.attendance) p.attendance_status = state.attendance;
    if (state.lodging) p.lodging_status = state.lodging;
    if (state.has_note) p.has_note = "1";
    state.data = await api.get(`/api/participants/overview${qs(p)}`);
    state.selected.clear();
    draw();
  };

  const cellValue = (p, col) => {
    if (col.custom) {
      const v = (p.custom || {})[col.key];
      if (v == null || v === "") return "—";
      return esc(Array.isArray(v) ? v.join("、") : v);
    }
    switch (col.key) {
      case "name":
        return `<button class="link"><b>${esc(p.name)}</b></button>${p.needs_verification ? ` ${badge("待核实", "amber")}` : ""}`;
      case "gender": return genderText[p.gender] || "未知";
      case "phone": return `<span class="mono">${esc(p.phone || "—")}</span>`;
      case "attendance_status": return badge(attendanceText[p.attendance_status] || p.attendance_status || "—");
      case "lodging_status": return badge(lodgingText[p.lodging_status] || p.lodging_status || "—");
      case "contact_status": return esc(CONTACT_TEXT[p.contact_status] || p.contact_status || "—");
      case "checkin_status": return p.checkin_status === "checked_in" ? badge("已签到", "green") : badge("未签到", "gray");
      case "room_type":
        return p.assignment ? `${esc(p.assignment.room_type_name || "房型未填")}${p.assignment.room_no ? `<div class="small muted">${esc(p.assignment.label)}</div>` : ""}` : "—";
      case "roommate_names":
        return (p.roommate_names || []).length ? esc(p.roommate_names.join("、")) : "—";
      case "note":
        return p.note ? `<span class="note-cell">${esc(p.note)}</span>` : "—";
      case "preference_text": return esc(p.preference_text || "未填写");
      default: return esc(p[col.key] ?? "—");
    }
  };

  const sortedItems = () => {
    const items = [...(state.data?.items || [])];
    const dir = state.order === "desc" ? -1 : 1;
    items.sort((a, b) => {
      const key = state.sort;
      let av = key === "room_type" ? (a.assignment?.room_type_name || "") : a[key];
      let bv = key === "room_type" ? (b.assignment?.room_type_name || "") : b[key];
      if (key === "note") { av = a.note || ""; bv = b.note || ""; }
      if (key === "roommate_names") { av = (a.roommate_names || []).join("、"); bv = (b.roommate_names || []).join("、"); }
      return String(av ?? "").localeCompare(String(bv ?? ""), "zh") * dir;
    });
    return items;
  };

  const draw = () => {
    const d = state.data;
    const items = sortedItems();
    el.querySelector("#thead").innerHTML = `<tr>
      <th style="width:34px"><input type="checkbox" id="all"></th>
      ${columns.map((c) => `<th class="sortable" data-sort="${esc(c.key)}">${esc(colLabel(c))}${state.sort === c.key ? (state.order === "desc" ? " ↓" : " ↑") : ""}</th>`).join("")}
      <th style="width:56px"></th></tr>`;
    el.querySelector("#stat").innerHTML = `<span>共 <b>${d.total}</b> 人</span><span>·</span>
      <span>省份 <b>${d.groups.length}</b> 个</span><span>·</span>
      <span>已选 <b id="seln">0</b> 人</span>`;
    const groups = new Map();
    items.forEach((p) => {
      const key = p[state.group_by === "province" ? "province" : state.group_by] || "未填写";
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(p);
    });
    const ordered = [...groups.entries()].sort((a, b) => a[0].localeCompare(b[0], "zh"));
    const colspan = columns.length + 2;
    el.querySelector("#tbody").innerHTML = items.length ? ordered.map(([key, list]) => {
      const collapsed = state.collapsed.has(key);
      return `<tr class="group-row" data-group="${esc(key)}">
          <td colspan="${colspan}"><span class="group-toggle">${collapsed ? "▸" : "▾"}</span> <b>${esc(key)}</b>
            <span class="badge">${list.length} 人</span></td></tr>
        ${list.map((p) => `<tr data-pid="${esc(p.participant_id)}" data-group-of="${esc(key)}" ${collapsed ? 'style="display:none"' : ""}>
          <td><input type="checkbox" data-check="${esc(p.participant_id)}" ${state.selected.has(p.participant_id) ? "checked" : ""}></td>
          ${columns.map((c) => `<td data-col="${esc(c.key)}">${cellValue(p, c)}</td>`).join("")}
          <td><button class="btn sm" data-view="${esc(p.participant_id)}">编辑</button></td>
        </tr>`).join("")}`;
    }).join("") : `<tr><td colspan="${colspan}"><div class="empty">没有匹配的人员</div></td></tr>`;

    el.querySelector("#all").onclick = (e) => {
      state.selected.clear();
      if (e.target.checked) items.forEach((p) => state.selected.add(p.participant_id));
      el.querySelectorAll("[data-check]").forEach((cb) => {
        if (!cb.closest("tr").dataset.groupOf || !state.collapsed.has(cb.closest("tr").dataset.groupOf)) cb.checked = e.target.checked;
      });
      syncBatch();
    };
    el.querySelectorAll("[data-check]").forEach((cb) => {
      cb.onclick = (e) => {
        e.stopPropagation();
        if (cb.checked) state.selected.add(cb.dataset.check); else state.selected.delete(cb.dataset.check);
        syncBatch();
      };
    });
    el.querySelectorAll(".group-row").forEach((tr) => {
      tr.onclick = () => {
        const key = tr.dataset.group;
        if (state.collapsed.has(key)) state.collapsed.delete(key); else state.collapsed.add(key);
        el.querySelectorAll(`tr[data-group-of="${CSS.escape(key)}"]`).forEach((row) => {
          row.style.display = state.collapsed.has(key) ? "none" : "";
          if (state.collapsed.has(key)) {
            const cb = row.querySelector("[data-check]");
            if (cb && cb.checked) { cb.checked = false; state.selected.delete(cb.dataset.check); }
          }
        });
        tr.querySelector(".group-toggle").textContent = state.collapsed.has(key) ? "▸" : "▾";
        syncBatch();
      };
    });
    el.querySelectorAll("tr[data-pid]").forEach((tr) => {
      tr.onclick = (e) => { if (!e.target.closest("button") && !e.target.closest("input")) openPerson(tr.dataset.pid); };
    });
    el.querySelectorAll("[data-view]").forEach((b) => {
      b.onclick = (e) => { e.stopPropagation(); openPerson(b.dataset.view); };
    });
    el.querySelectorAll(".sortable").forEach((th) => {
      th.onclick = () => {
        const key = th.dataset.sort;
        if (state.sort === key) state.order = state.order === "asc" ? "desc" : "asc";
        else { state.sort = key; state.order = "asc"; }
        draw();
      };
    });
  };

  const syncBatch = () => {
    const n = state.selected.size;
    el.querySelector("#batch").disabled = !n;
    el.querySelector("#batch").textContent = `批量修改（${n}）`;
    const seln = el.querySelector("#seln");
    if (seln) seln.textContent = n;
  };

  el.querySelector("#prov").onchange = (e) => { state.province = e.target.value; reload(); };
  el.querySelector("#att").onchange = (e) => { state.attendance = e.target.value; reload(); };
  el.querySelector("#lod").onchange = (e) => { state.lodging = e.target.value; reload(); };
  el.querySelector("#note-only").onchange = (e) => { state.has_note = e.target.checked; reload(); };
  let timer = null;
  el.querySelector("#q").oninput = (e) => {
    clearTimeout(timer);
    timer = setTimeout(() => { state.q = e.target.value.trim(); reload(); }, 250);
  };
  el.querySelector("#cols").onclick = () => columnsDialog(customFields, (cols) => { columns = cols; saveColumns(cols); draw(); });
  el.querySelector("#export").onclick = () => exportCsv(sortedItems(), columns, colLabel);
  el.querySelector("#batch").onclick = () => batchDialog([...state.selected], sortedItems(), reload);
  el.querySelector("#add").onclick = () => manualEntryDialog({ conferenceId: state.conference_id, onDone: reload });

  const openPerson = async (pid) => {
    const p = await api.get(`/api/participants/${pid}`);
    const row = state.data.items.find((x) => x.participant_id === pid) || {};
    const custom = p.custom || {};
    const drawer = openDrawer({
      title: p.name,
      subtitle: `${p.org_name_snapshot || "未登记单位"} · ${state.conf?.name || ""}`,
      html: `
        <div class="grid c2">
          ${field("姓名", "name", { value: p.name, required: true })}
          ${field("性别", "gender", { options: [["", "未填写"], ["male", "男"], ["female", "女"]], value: p.gender || "" })}
          ${field("联系方式", "phone", { value: p.phone || "" })}
          ${field("单位", "org_name_snapshot", { value: p.org_name_snapshot || "" })}
          ${field("省份", "province", { value: p.province || "", options: provinceOptions(p.province || "") })}
          ${field("职务", "position", { value: p.position || "" })}
          ${field("职称", "title", { value: p.title || "" })}
          ${field("职级", "level", { value: p.level || "" })}
          ${field("年龄", "age", { type: "number", value: p.age ?? "" })}
        </div>
        ${field("备注", "note", { type: "textarea", value: p.note || "", rows: 4, hint: "记录特殊住宿要求、联系情况及其他事项；默认仅属于本次会议。" })}
        ${customFields.length ? `<div class="section-title">自定义字段</div><div class="grid c2">${customFields.map((f) => {
          const v = custom[f.field_id];
          return field(f.label, `custom_${f.field_id}`, { value: Array.isArray(v) ? v.join("、") : (v ?? "") });
        }).join("")}</div>` : ""}
        <div class="section-title">住宿与现场</div>
        <dl class="kv">
          <dt>原住宿意愿</dt><dd>${esc(row.preference_text || "未填写")}</dd>
          <dt>当前安排</dt><dd>${row.assignment ? esc(`${row.assignment.room_type_name || ""} ${row.assignment.label || ""}`.trim() || "已安排") : "尚未安排"}</dd>
          <dt>合住人员</dt><dd>${esc((row.roommate_names || []).join("、") || "无")}</dd>
          <dt>参会 / 签到</dt><dd>${esc(attendanceText[p.attendance_status] || "—")} / ${esc(CHECKIN_TEXT[p.checkin_status] || "—")}</dd>
        </dl>
        <div class="flex wrap" style="gap:8px;margin-top:10px">
          <button class="btn sm" id="pref">修改住宿意愿</button>
          <a class="btn sm" href="#/lodging">去调整分房</a>
          <a class="btn sm" href="#/onsite">去签到 / 联系</a>
        </div>`,
      actions: `<button class="btn" id="close">关闭</button><button class="btn primary" id="save">保存修改</button>`,
    });
    drawer.foot.querySelector("#close").onclick = drawer.close;
    // 单位与单位库一致时自动带出省份，避免逐人手工填写
    const orgInput = drawer.body.querySelector('[name="org_name_snapshot"]');
    const provSelect = drawer.body.querySelector('[name="province"]');
    const fillProvince = () => {
      if (!orgInput || !provSelect || provSelect.value) return;
      const hit = (orgs.items || []).find((o) => o.standard_name === orgInput.value.trim() && o.province);
      if (hit) provSelect.value = hit.province;
    };
    if (orgInput) {
      orgInput.addEventListener("change", fillProvince);
      orgInput.addEventListener("blur", fillProvince);
    }
    drawer.body.querySelector("#pref").onclick = () => prefForm({
      participantId: pid, name: p.name, roomTypes: state.roomTypes,
      onDone: () => { drawer.close(); reload(); },
    });
    drawer.foot.querySelector("#save").onclick = async () => {
      const changes = {};
      for (const [key, label] of [["name", "姓名"], ["gender", "性别"], ["phone", "联系方式"],
        ["org_name_snapshot", "单位"], ["province", "省份"], ["position", "职务"], ["title", "职称"],
        ["level", "职级"], ["note", "备注"]]) {
        const input = drawer.body.querySelector(`[name="${key}"]`);
        if (!input) continue;
        const val = input.value.trim();
        if (val !== String(p[key] ?? "")) changes[key] = val || (key === "note" ? "" : val);
      }
      const ageInput = drawer.body.querySelector('[name="age"]');
      if (ageInput) {
        const val = ageInput.value.trim();
        if (val === "" && p.age != null) changes.age = null;
        else if (val !== "" && Number(val) !== Number(p.age)) changes.age = Number(val);
      }
      const customChanges = {};
      customFields.forEach((f) => {
        const input = drawer.body.querySelector(`[name="custom_${f.field_id}"]`);
        if (!input) return;
        const val = input.value.trim();
        const old = custom[f.field_id];
        if (val !== (Array.isArray(old) ? old.join("、") : (old ?? ""))) customChanges[f.field_id] = val;
      });
      if (Object.keys(customChanges).length) changes.custom = { ...custom, ...customChanges };
      if (!Object.keys(changes).length) { toast("没有需要保存的修改", "err"); return; }
      const a = await auditDialog({ title: `修改人员信息：${p.name}`, note: "修改前后值和说明会一并写入变更记录。" });
      if (!a) return;
      try {
        await api.patch(`/api/participants/${pid}`, { changes, ...a.audit });
        toast("人员信息已更新", "ok");
        drawer.close();
        reload();
      } catch (err) { toast(errText(err), "err"); }
    };
  };

  await reload();
  const crumb = `${state.conf?.name || "会议"} · 按省份分类 · 共 ${state.data?.total || 0} 人`;
  return { title: "人员总览", crumb };
}

function columnsDialog(customFields, after) {
  const m = openModal({
    title: "显示字段与排序",
    wide: true,
    html: `<div class="hint" style="margin-bottom:10px">隐藏、显示与顺序仅保存在本机浏览器，不影响数据库和他人使用。</div><div id="col-list"></div>`,
    footer: `<button class="btn" data-reset>恢复默认</button><span class="spacer"></span><button class="btn" data-no>取消</button><button class="btn primary" data-ok>保存</button>`,
  });
  let cols = loadColumns();
  const optional = [
    ...FIELD_DEFS.filter(([k]) => !DEFAULT_KEYS.includes(k)).map(([key, label]) => ({ key, custom: false, label })),
    ...customFields.map((f) => ({ key: f.field_id, custom: true, label: `自定义：${f.label}` })),
  ];
  const render = () => {
    const chosen = cols.map((c) => `<div class="attach" data-key="${esc(c.key)}"><div class="nm">${esc(c.label || FIELD_DEFS.find(([k]) => k === c.key)?.[1] || c.key)}</div>
      <div class="flex"><button class="btn sm" data-up>↑</button><button class="btn sm" data-down>↓</button><button class="btn sm danger" data-del>隐藏</button></div></div>`).join("");
    const rest = optional.filter((a) => !cols.some((c) => c.key === a.key));
    m.body.querySelector("#col-list").innerHTML = `<div class="section-title">当前显示（按顺序）</div>${chosen || '<div class="muted small">尚未选择字段</div>'}
      <div class="section-title">可添加字段</div><div class="flex wrap">${rest.map((a) => `<button class="btn sm" data-add="${esc(a.key)}">＋ ${esc(a.label)}</button>`).join("") || '<span class="muted small">全部已显示</span>'}</div>`;
    m.body.querySelectorAll("[data-add]").forEach((b) => {
      b.onclick = () => {
        const a = optional.find((x) => x.key === b.dataset.add);
        cols.push({ key: a.key, custom: a.custom, label: a.label });
        render();
      };
    });
    m.body.querySelectorAll("[data-key]").forEach((row) => {
      const key = row.dataset.key;
      row.querySelector("[data-del]").onclick = () => { cols = cols.filter((c) => c.key !== key); render(); };
      row.querySelector("[data-up]").onclick = () => {
        const i = cols.findIndex((c) => c.key === key);
        if (i > 0) { [cols[i - 1], cols[i]] = [cols[i], cols[i - 1]]; render(); }
      };
      row.querySelector("[data-down]").onclick = () => {
        const i = cols.findIndex((c) => c.key === key);
        if (i >= 0 && i < cols.length - 1) { [cols[i + 1], cols[i]] = [cols[i], cols[i + 1]]; render(); }
      };
    });
  };
  render();
  m.foot.querySelector("[data-reset]").onclick = () => { cols = DEFAULT_KEYS.map((key) => ({ key, custom: false })); render(); };
  m.foot.querySelector("[data-no]").onclick = m.close;
  m.foot.querySelector("[data-ok]").onclick = () => { after(cols); m.close(); };
}

function exportCsv(items, columns, colLabel) {
  const header = columns.map((c) => colLabel(c));
  const value = (p, c) => {
    if (c.custom) {
      const v = (p.custom || {})[c.key];
      return Array.isArray(v) ? v.join("、") : (v ?? "");
    }
    switch (c.key) {
      case "gender": return genderText[p.gender] || "未知";
      case "attendance_status": return attendanceText[p.attendance_status] || p.attendance_status || "";
      case "lodging_status": return lodgingText[p.lodging_status] || p.lodging_status || "";
      case "contact_status": return CONTACT_TEXT[p.contact_status] || p.contact_status || "";
      case "checkin_status": return CHECKIN_TEXT[p.checkin_status] || "";
      case "room_type": return p.assignment ? `${p.assignment.room_type_name || ""} ${p.assignment.label || ""}`.trim() : "";
      case "roommate_names": return (p.roommate_names || []).join("、");
      default: return p[c.key] ?? "";
    }
  };
  const escCell = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const lines = [header.map(escCell).join(","), ...items.map((p) => columns.map((c) => escCell(value(p, c))).join(","))];
  const blob = new Blob(["\uFEFF" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `人员总览_${new Date().toISOString().slice(0, 10)}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
  toast("已导出当前筛选结果", "ok");
}

async function batchDialog(ids, items, after) {
  const m = openModal({
    title: `批量修改 ${ids.length} 人`,
    wide: true,
    html: `<div class="hint" style="margin-bottom:10px">只填写需要统一修改的字段，留空表示不修改；提交前先预览差异。</div>
      <div class="form-row">${field("职称", "title", { placeholder: "留空不修改" })}${field("职务", "position", { placeholder: "留空不修改" })}</div>
      <div class="form-row">${field("职级", "level", { placeholder: "留空不修改" })}
        ${field("参会状态", "attendance_status", { options: [{ value: "", label: "不修改" }, ...Object.entries(attendanceText).map(([v, l]) => ({ value: v, label: l }))] })}</div>
      <div class="form-row">${field("住宿状态", "lodging_status", { options: [{ value: "", label: "不修改" }, ...Object.entries(lodgingText).map(([v, l]) => ({ value: v, label: l }))] })}
        ${field("备注（整段替换）", "note", { placeholder: "留空不修改" })}</div>
      <div id="preview"></div>`,
    footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-next>预览差异</button>`,
  });
  const changesFromForm = () => {
    const changes = {};
    ["title", "position", "level", "note"].forEach((k) => {
      const v = m.body.querySelector(`[name="${k}"]`).value.trim();
      if (v) changes[k] = v;
    });
    ["attendance_status", "lodging_status"].forEach((k) => {
      const v = m.body.querySelector(`[name="${k}"]`).value;
      if (v) changes[k] = v;
    });
    return changes;
  };
  m.foot.querySelector("[data-no]").onclick = m.close;
  m.foot.querySelector("[data-next]").onclick = async () => {
    const changes = changesFromForm();
    if (!Object.keys(changes).length) { toast("请至少填写一个要修改的字段", "err"); return; }
    const labels = { title: "职称", position: "职务", level: "职级", note: "备注",
      attendance_status: "参会状态", lodging_status: "住宿状态" };
    const show = (k, v) => {
      if (k === "attendance_status") return attendanceText[v] || v;
      if (k === "lodging_status") return lodgingText[v] || v;
      return v ?? "—";
    };
    const rows = items.filter((p) => ids.includes(p.participant_id)).map((p) => {
      const diffs = Object.keys(changes).filter((k) => String(p[k] ?? "") !== String(changes[k]));
      return { name: p.name, diffs: diffs.map((k) => ({ field: labels[k], before: show(k, p[k]), after: show(k, changes[k]) })) };
    });
    const changed = rows.filter((r) => r.diffs.length).length;
    m.body.querySelector("#preview").innerHTML = `<div class="section-title">修改范围（${changed} / ${ids.length} 人将发生变化）</div>
      <div style="max-height:260px;overflow:auto"><table class="tbl"><thead><tr><th>姓名</th><th>字段</th><th>修改前</th><th>修改后</th></tr></thead><tbody>
      ${rows.map((i) => i.diffs.length ? i.diffs.map((d) => `<tr><td>${esc(i.name)}</td><td>${esc(d.field)}</td><td class="muted">${esc(d.before)}</td><td><b>${esc(d.after)}</b></td></tr>`).join("") : `<tr><td>${esc(i.name)}</td><td colspan="3" class="muted">无变化</td></tr>`).join("")}
      </tbody></table></div>`;
    if (!changed) { toast("所选人员在这些字段上没有变化", "err"); return; }
    m.foot.querySelector("[data-next]").textContent = "确认提交";
    m.foot.querySelector("[data-next]").onclick = async () => {
      const a = await auditDialog({ title: `批量修改 ${ids.length} 人`, note: "一次共同说明，但会为每个受影响人员分别生成变更记录。" });
      if (!a) return;
      try {
        const res = await api.post("/api/participants/batch", { ids, changes, ...a.audit });
        toast(`已修改 ${res.updated ?? ids.length} 人`, "ok");
        m.close();
        after();
      } catch (err) { toast(errText(err), "err"); }
    };
  };
}
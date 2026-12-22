import { api, qs } from "../api.js";
import { esc, toast, errText, openModal, auditDialog, field, collect } from "../ui.js";
import { pageConference } from "../session.js";
import { openImportWizard } from "./imports.js";
import { provinceOptions } from "../regions.js";

const GENDER = [["", "未填写"], ["male", "男"], ["female", "女"]];
const ATT = [["pending", "待确认"], ["confirmed", "确认参会"], ["declined", "确认不来"], ["alternate", "备选"]];
const SINGLE = [["no_preference", "单住无偏好"], ["prefer_single", "优先单住"], ["must_single", "必须单住"]];
const EXPERT_MODE = [
  ["none", "仅加入本次会议（不建档案）"],
  ["create", "同时建立永久专家档案"],
  ["link", "关联已有专家档案"],
];

let ctxData = null;

export async function mount(el, params) {
  const conferenceId = pageConference(params);
  if (!conferenceId) {
    el.innerHTML = `<section class="card"><div class="empty"><div class="big">⇪</div>请先在「会议管理」中新建会议</div></section>`;
    return { title: "人员信息录入", crumb: "尚未选择会议" };
  }
  const [orgs, fields, roomTypes] = await Promise.all([
    api.get("/api/orgs"), api.get(`/api/fields?scope=participant&conference_id=${conferenceId}`),
    api.get(`/api/conferences/${conferenceId}/room-types`),
  ]);
  ctxData = {
    conferenceId, orgs: orgs.items || [], provinces: orgs.provinces || [],
    customFields: fields.items.filter((f) => f.is_active && f.storage === "json"),
    roomTypes: roomTypes.items || [], people: [],
  };
  el.innerHTML = `
    <section class="card">
      <div class="tabs" id="tabs">
        <button class="tab active" data-tab="manual">手动录入</button>
        <button class="tab" data-tab="excel">Excel 批量导入</button>
        <button class="tab" data-tab="library">从专家库添加</button>
      </div>
      <div class="bd" id="panel"></div>
    </section>`;
  const panel = el.querySelector("#panel");
  const show = (tab) => {
    el.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    if (tab === "manual") renderManual(panel, reload);
    if (tab === "excel") renderExcel(panel);
    if (tab === "library") renderLibrary(panel);
  };
  const reload = async () => {
    const data = await api.get(`/api/participants/overview${qs({ conference_id: conferenceId })}`);
    ctxData.people = data.items || [];
  };
  el.querySelectorAll(".tab").forEach((b) => { b.onclick = () => show(b.dataset.tab); });
  await reload();
  show("manual");
  return { title: "人员信息录入", crumb: "手动录入 / Excel 批量导入 / 从专家库添加，三种方式统一判重" };
}

/* ---------------- 手动录入 ---------------- */

function renderManual(panel, reload) {
  const recent = (ctxData.people || []).slice().sort((a, b) => String(b.created_at || "").localeCompare(String(a.created_at || ""))).slice(0, 8);
  panel.innerHTML = `<div class="card-head"><span class="small muted">姓名必填，其余按会议情况填写；录入时自动核查同名同联系方式的人员。</span><span class="spacer"></span>
      <button class="btn primary" id="add-one">＋ 新增人员</button></div>
    <ol class="steps">
      <li><b>填写信息</b><span>姓名必填；联系方式、单位、职务等可按会议情况填写。</li>
      <li><b>住宿意愿</b><span>可暂不填写，稍后在人员总览中补充或调整。</li>
      <li><b>保存</b><span>保存后人员直接进入人员总览，并按所选方式建立或关联专家档案。</li>
    </ol>
    <div class="section-title">最近录入</div>
    <table class="tbl"><thead><tr><th>姓名</th><th>单位</th><th>省份</th><th>联系方式</th><th>备注</th></tr></thead>
      <tbody>${recent.map((p) => `<tr><td><b>${esc(p.name)}</b></td><td class="small">${esc(p.org_name_snapshot || "—")}</td>
        <td>${esc(p.province || "—")}</td><td class="mono small">${esc(p.phone || "—")}</td>
        <td class="small">${p.note ? `<span class="note-cell">${esc(p.note)}</span>` : "—"}</td></tr>`).join("")
        || `<tr><td colspan="5"><div class="empty">尚未录入人员</div></td></tr>`}</tbody></table>
    <div class="small muted" style="margin-top:8px">完整名单、搜索、批量修改与导出请在「总览 · 人员总览」中操作。</div>`;
  panel.querySelector("#add-one").onclick = () => manualEntryDialog({
    conferenceId: ctxData.conferenceId,
    onDone: () => { if (reload) reload(); },
  });
}

export async function manualEntryDialog({ conferenceId, onDone }) {
  const [orgs, fields, roomTypes, overview] = await Promise.all([
    api.get("/api/orgs"), api.get(`/api/fields?scope=participant&conference_id=${conferenceId}`),
    api.get(`/api/conferences/${conferenceId}/room-types`),
    api.get(`/api/participants/overview${qs({ conference_id: conferenceId })}`),
  ]);
  const people = overview.items || [];
  let expertId = "";
  let saving = false;
  const m = openModal({
    title: "新增人员",
    wide: true,
    html: manualForm({
      orgs: orgs.items || [], provinces: orgs.provinces || [], roomTypes: roomTypes.items || [],
      customFields: fields.items.filter((f) => f.is_active && f.storage === "json"), people,
    }),
    footer: `<button class="btn" data-no>取消</button><button class="btn" data-more>保存并继续录入</button><button class="btn primary" data-ok>保存</button>`,
  });
  const body = m.body;
  // 选定已有单位时自动带出省份，不必再手工填写；仍允许手动调整
  const orgInput = body.querySelector('[name="org_name_snapshot"]');
  const provSelect = body.querySelector('[name="province"]');
  const fillProvince = () => {
    if (!orgInput || !provSelect || provSelect.value) return;
    const hit = (orgs.items || []).find((o) => o.standard_name === orgInput.value.trim() && o.province);
    if (hit) provSelect.value = hit.province;
  };
  if (orgInput) {
    orgInput.addEventListener("change", fillProvince);
    orgInput.addEventListener("blur", fillProvince);
  }
  body.querySelector("[data-pick-expert]").onclick = () => expertPicker({
    conferenceId,
    onPick: (items) => {
      expertId = items[0]?.expert_id || "";
      body.querySelector("[name=expert_id]").value = expertId;
      body.querySelector("#expert-picked").textContent = expertId ? `已选择：${items[0].name}（${items[0].org_name || "未填单位"}）` : "未选择专家档案";
    },
  });
  m.foot.querySelector("[data-no]").onclick = m.close;
  const save = async (keepOpen) => {
    if (saving) return;
    const payload = collectForm(body);
    if (!payload.name) { toast("姓名不能为空", "err"); return; }
    if (payload.expert_mode === "link" && !expertId) { toast("请选择要关联的专家档案", "err"); return; }
    const a = await auditDialog({ title: `新增人员：${payload.name}`, note: "提交后生成一条新增变更记录，可追溯录入来源。" });
    if (!a) return;
    saving = true;
    try {
      await api.post(`/api/conferences/${conferenceId}/participants`, {
        manual: true, expert_mode: payload.expert_mode, data: { ...payload.data, expert_id: expertId }, ...a.audit,
      });
      toast(`已新增：${payload.name}`, "ok");
      if (keepOpen) {
        body.querySelectorAll("input[type=text], input[type=number], input[type=date], textarea").forEach((x) => {
          if (x.name !== "expert_mode") x.value = "";
        });
        body.querySelectorAll("input[type=checkbox]").forEach((x) => { x.checked = false; });
        body.querySelector("[name=needs_lodging]").value = "1";
        toast("表单已清空，可继续录入下一位", "ok");
        if (onDone) onDone();
      } else {
        m.close();
        if (onDone) onDone();
      }
    } catch (err) { toast(errText(err), "err"); }
    finally { saving = false; }
  };
  m.foot.querySelector("[data-ok]").onclick = () => save(false);
  m.foot.querySelector("[data-more]").onclick = () => save(true);
}

function manualForm({ orgs, provinces, roomTypes, customFields, people }) {
  return `<div class="grid c3">
      ${field("姓名", "name", { required: true, placeholder: "必填" })}
      ${field("联系方式", "phone")}
      <label class="fld"><span>单位</span><input class="input" name="org_name_snapshot" list="org-options" placeholder="输入或从单位库选择">
        <datalist id="org-options">${orgs.map((o) => `<option value="${esc(o.standard_name)}"></option>`).join("")}</datalist></label>
      ${field("省份", "province", { options: provinceOptions(), hint: "选择单位后自动带出，可再调整" })}
      ${field("性别", "gender", { options: GENDER })}
      ${field("职务", "position")}
      ${field("职称", "title")}
      ${field("职级", "level")}
      ${field("年龄", "age", { type: "number" })}
    </div>
    ${customFields.length ? `<div class="grid c3">${customFields.map((f) => field(f.label, `custom_${f.field_id}`, {
      type: f.data_type === "number" ? "number" : "text",
    })).join("")}</div>` : ""}
    <div class="section-title">住宿意愿（可暂不填写，后续补充）</div>
    <div class="grid c3">
      ${field("是否需要住宿", "needs_lodging", { options: [["1", "需要"], ["0", "不需要"]], value: "1" })}
      ${field("单住要求", "single_preference", { options: SINGLE })}
      ${field("是否接受合住", "accept_share", { options: [["1", "接受"], ["0", "不接受"]], value: "1" })}
    </div>
    <div class="form-row">
      ${field("首选房型", "prio_type", { options: roomTypes.filter((t) => t.is_active).map((t) => ({ value: t.room_type_id, label: t.name })), placeholder: "不指定" })}
      ${field("首选入住方式", "prio_occ", { options: [["single", "单住"], ["shared", "合住"]], value: "single" })}
    </div>
    ${field("指定合住人员（可多选）", "roommates", { type: "select-multi", options: people.slice(0, 200).map((p) => ({ value: p.participant_id, label: `${p.name}（${p.org_name_snapshot || "未填单位"}）` })) })}
    <div class="form-row">
      ${field("专家档案处理", "expert_mode", { options: EXPERT_MODE, value: "none" })}
      <label class="fld"><span>已关联专家</span>
        <div class="flex"><input class="input" name="expert_id" readonly placeholder="未选择">
        <button type="button" class="btn" data-pick-expert>选择</button></div>
        <div class="hint" id="expert-picked">未选择专家档案</div></label>
    </div>
    ${field("备注", "note", { type: "textarea", rows: 3, hint: "记录特殊住宿要求、联系情况及其他事项；默认仅属于本次会议，不同步专家档案。" })}
    ${field("参会状态", "attendance_status", { options: ATT, value: "pending" })}`;
}

function collectForm(root) {
  const data = collect(root);
  const custom = {};
  root.querySelectorAll("[name^=custom_]").forEach((x) => {
    const key = x.name.slice(7);
    if (x.value.trim() !== "") custom[key] = x.value.trim();
  });
  const roommates = [...root.querySelectorAll("[name=roommates] option:checked")].map((o) => o.value).filter(Boolean);
  const preference = {
    needs_lodging: data.needs_lodging === "1",
    single_preference: data.single_preference || "no_preference",
    accept_share: data.accept_share === "1",
    priorities: data.prio_type ? [{ room_type_id: data.prio_type, occupancy: data.prio_occ || "single" }] : [],
    preferred_roommates: roommates,
    special_needs: null,
  };
  return {
    name: (data.name || "").trim(),
    expert_mode: data.expert_mode || "none",
    data: {
      name: (data.name || "").trim(), phone: (data.phone || "").trim() || null,
      org_id: null, org_name_snapshot: (data.org_name_snapshot || "").trim() || null, province: data.province || null,
      gender: data.gender || "unknown", position: (data.position || "").trim() || null,
      title: (data.title || "").trim() || null, level: (data.level || "").trim() || null,
      age: data.age ? Number(data.age) : null, note: (data.note || "").trim() || null,
      attendance_status: data.attendance_status || "pending",
      custom, preference,
    },
  };
}

/* ---------------- 专家选择 ---------------- */

export async function expertPicker({ conferenceId, onPick, multiple = false }) {
  const data = await api.get("/api/experts");
  const items = data.items || [];
  const m = openModal({
    title: multiple ? "从专家库选择多人" : "选择专家档案",
    wide: true,
    html: `<div class="toolbar"><input class="input search" id="eq" placeholder="按姓名 / 单位 / 省份搜索"></div>
      <div style="max-height:400px;overflow:auto"><table class="tbl"><thead><tr><th style="width:34px"></th><th>姓名</th><th>单位</th><th>省份</th><th>职务 / 职称</th></tr></thead>
      <tbody id="elist"></tbody></table></div>`,
    footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>确定</button>`,
  });
  const draw = () => {
    const q = m.body.querySelector("#eq").value.trim().toLowerCase();
    const list = items.filter((e) => !q || [e.name, e.org_name, e.province, e.position, e.title]
      .some((v) => String(v || "").toLowerCase().includes(q)));
    m.body.querySelector("#elist").innerHTML = list.map((e) => `<tr>
      <td><input type="checkbox" data-eid="${esc(e.expert_id)}" ${multiple ? "" : ""}></td>
      <td><b>${esc(e.name)}</b></td><td>${esc(e.org_name || "—")}</td><td>${esc(e.province || "—")}</td>
      <td class="small">${esc(e.position || "—")} / ${esc(e.title || "—")}</td></tr>`).join("")
      || `<tr><td colspan="5"><div class="empty">没有匹配的专家</div></td></tr>`;
  };
  draw();
  m.body.querySelector("#eq").oninput = draw;
  m.foot.querySelector("[data-no]").onclick = m.close;
  m.foot.querySelector("[data-ok]").onclick = () => {
    const ids = [...m.body.querySelectorAll("[data-eid]:checked")].map((x) => x.dataset.eid);
    if (!ids.length) { toast("请选择专家", "err"); return; }
    const chosen = ids.map((id) => items.find((e) => e.expert_id === id));
    m.close();
    onPick(chosen);
  };
}

/* ---------------- Excel 批量导入 ---------------- */

function renderExcel(panel) {
  panel.innerHTML = `<ol class="steps">
      <li><b>上传文件</b><span>选择问卷星下载的 Excel 或其他格式名单。</span></li>
      <li><b>字段匹配</b><span>确认姓名、联系方式、单位、备注等列的对应关系。</span></li>
      <li><b>确认新增</b><span>核对预览后提交，只增量新增，不覆盖已有信息。</span></li>
    </ol>
    <div class="flex wrap" style="gap:8px">
      <button class="btn primary" id="start">上传 Excel 并开始导入</button>
      <button class="btn" id="tpl">下载导入模板</button>
      <span class="small muted">支持工作表选择、多人回执拆分、人员判重与批次回滚；高级选项在向导中默认折叠。</span>
    </div>`;
  panel.querySelector("#start").onclick = async () => {
    const conf = await currentConf();
    openImportWizard(conf, async () => {
      toast("导入完成，可切换到「人员总览」查看新增人员", "ok");
    });
  };
  panel.querySelector("#tpl").onclick = () => {
    const csv = "\uFEFF姓名,手机号,单位,部门,省份,职务,职称,职级,性别,年龄,备注\n";
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "人员导入模板.csv";
    a.click();
    URL.revokeObjectURL(a.href);
  };
}

/* ---------------- 从专家库添加 ---------------- */

function renderLibrary(panel) {
  panel.innerHTML = `<div class="toolbar">
      <input class="input search" id="q" placeholder="搜索专家姓名 / 单位 / 省份">
      <span class="spacer"></span>
      <button class="btn" id="add">添加所选专家（0）</button>
    </div>
    <div style="max-height:calc(100vh - 330px);overflow:auto">
      <table class="tbl"><thead><tr><th style="width:34px"><input type="checkbox" id="all"></th><th>姓名</th><th>单位</th>
        <th>省份</th><th>职务 / 职称</th><th>联系方式</th></tr></thead><tbody id="list"></tbody></table></div>
    <div class="hint" style="margin-top:10px">专家信息自动带出；本次会议的住宿意愿、备注等会议专属信息需重新设置。</div>`;
  let experts = [];
  let selected = new Set();
  const draw = () => {
    const q = panel.querySelector("#q").value.trim().toLowerCase();
    const list = experts.filter((e) => !q || [e.name, e.org_name, e.province, e.position, e.title]
      .some((v) => String(v || "").toLowerCase().includes(q)));
    panel.querySelector("#list").innerHTML = list.map((e) => `<tr>
      <td><input type="checkbox" data-eid="${esc(e.expert_id)}" ${selected.has(e.expert_id) ? "checked" : ""}></td>
      <td><b>${esc(e.name)}</b></td><td>${esc(e.org_name || "—")}</td><td>${esc(e.province || "—")}</td>
      <td class="small">${esc(e.position || "—")} / ${esc(e.title || "—")}</td><td class="mono small">${esc(e.phone || "—")}</td></tr>`)
      .join("") || `<tr><td colspan="6"><div class="empty">没有匹配的专家</div></td></tr>`;
    panel.querySelectorAll("[data-eid]").forEach((cb) => {
      cb.onclick = () => {
        if (cb.checked) selected.add(cb.dataset.eid); else selected.delete(cb.dataset.eid);
        sync();
      };
    });
    sync();
  };
  const sync = () => {
    const btn = panel.querySelector("#add");
    btn.textContent = `添加所选专家（${selected.size}）`;
    btn.disabled = !selected.size;
  };
  panel.querySelector("#q").oninput = draw;
  panel.querySelector("#all").onchange = (e) => {
    selected.clear();
    if (e.target.checked) experts.forEach((x) => selected.add(x.expert_id));
    draw();
  };
  panel.querySelector("#add").onclick = () => addExperts([...selected], () => { selected.clear(); draw(); });
  api.get("/api/experts").then((d) => { experts = d.items || []; draw(); });
}

async function currentConf() {
  const { currentConference } = await import("../session.js");
  return (await currentConference()) || { conference_id: ctxData.conferenceId, name: "本次会议" };
}

function addExperts(ids, after) {
  const roomTypeOptions = ctxData.roomTypes.filter((t) => t.is_active);
  const m = openModal({
    title: `添加 ${ids.length} 位专家到本次会议`,
    wide: true,
    html: `<div class="grid c3">
        ${field("是否需要住宿", "needs_lodging", { options: [["1", "需要"], ["0", "不需要"]], value: "1" })}
        ${field("单住要求", "single_preference", { options: SINGLE })}
        ${field("是否接受合住", "accept_share", { options: [["1", "接受"], ["0", "不接受"]], value: "1" })}
        ${field("首选房型", "prio_type", { options: roomTypeOptions.map((t) => ({ value: t.room_type_id, label: t.name })), placeholder: "不指定" })}
        ${field("参会状态", "attendance_status", { options: ATT, value: "pending" })}
      </div>
      ${field("统一备注（可留空，稍后分别补充）", "note", { type: "textarea", rows: 3 })}`,
    footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>确认添加</button>`,
  });
  m.foot.querySelector("[data-no]").onclick = m.close;
  m.foot.querySelector("[data-ok]").onclick = async () => {
    const d = collect(m.body);
    const a = await auditDialog({ title: "从专家库添加人员", note: "专家档案信息自动带出，住宿意愿与备注仅在本次会议生效。" });
    if (!a) return;
    const preference = {
      needs_lodging: d.needs_lodging === "1", single_preference: d.single_preference || "no_preference",
      accept_share: d.accept_share === "1",
      priorities: d.prio_type ? [{ room_type_id: d.prio_type, occupancy: "single" }] : [],
      preferred_roommates: [], special_needs: null,
    };
    const failed = [];
    for (const expertId of ids) {
      try {
        const res = await api.post(`/api/conferences/${ctxData.conferenceId}/participants`, {
          expert_id: expertId, overrides: { note: d.note || null, attendance_status: d.attendance_status || "pending" },
          ...a.audit,
        });
        const pid = res?.participant_id || res?.participant?.participant_id;
        if (pid) {
          await api.put(`/api/participants/${pid}/lodging-preference`, preference).catch(() => {});
        }
      } catch (err) {
        failed.push(errText(err));
      }
    }
    if (failed.length) toast(`部分专家未添加：${failed.slice(0, 2).join("；")}`, "err");
    else toast(`已添加 ${ids.length} 位专家`, "ok");
    m.close();
    if (after) after();
  };
}

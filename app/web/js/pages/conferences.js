import { api, qs } from "../api.js";
import { openImportWizard } from "./imports.js";
import * as insightPage from "./insight.js";
import {
  esc, fmtDay, fmtTime, badge, toast, errText, openForm, openDrawer, openModal, auditDialog, confirmBox,
  field, collect, genderText, attendanceText, lodgingText,
} from "../ui.js";

const statusBadge = (s) => (s === "archived" ? badge("已归档", "gray") : badge("进行中", "green"));
const FIELD_TYPE = { text: "文本", number: "数字", date: "日期", select: "单选", multi_select: "多选",
  boolean: "是/否", phone: "电话", email: "邮箱" };
const IMPORT_STATUS = { added: "新增", matched: "关联", duplicate: "重复", review: "待核实",
  failed: "失败", excluded: "已排除", skipped: "跳过" };

function mappingText(raw) {
  try {
    const m = JSON.parse(raw || "{}");
    const map = m.mapping || m;
    return Object.entries(map).map(([k, v]) => `${FIELD_LABEL[k] || k} ← ${v}`).join("；") || "—";
  } catch { return "—"; }
}
const FIELD_LABEL = { name: "姓名", phone: "手机号", org: "单位", org_name: "单位", province: "省份",
  gender: "性别", title: "职称", position: "职务", level: "职级", age: "年龄", note: "备注",
  room_type: "房型", room_no: "房号", hotel: "酒店", building: "楼栋", checkin_at: "入住时间",
  stay_start: "入住日期", stay_end: "退房日期", roommates: "合住人员", source: "来源" };

export async function mount(el, params) {
  if (params.id) return mountDetail(el, params.id, params.query);
  return mountList(el);
}

async function mountList(el) {
  const { items } = await api.get("/api/conferences");
  const draw = (list) => {
    el.querySelector("#tbody").innerHTML = list.length ? list.map((c) => `
      <tr class="clickable" data-id="${esc(c.conference_id)}">
        <td><b>${esc(c.name)}</b><div class="small muted">${esc(c.note || "")}</div></td>
        <td class="nowrap">${fmtDay(c.start_date)} ~ ${fmtDay(c.end_date)}</td>
        <td class="nowrap">${fmtDay(c.stay_start)} ~ ${fmtDay(c.stay_end)}</td>
        <td>${statusBadge(c.status)}</td>
        <td class="num">${c.participant_count}</td>
        <td class="num">${c.field_count}</td>
        <td class="nowrap small muted">${fmtTime(c.created_at)}</td>
      </tr>`).join("") : `<tr><td colspan="7"><div class="empty"><div class="big">▤</div>还没有会议，点击右上角新建</div></td></tr>`;
    el.querySelectorAll("tr[data-id]").forEach((tr) => { tr.onclick = () => { location.hash = `#/conferences/${tr.dataset.id}`; }; });
  };
  el.innerHTML = `
    <section class="card">
      <div class="toolbar">
        <input class="input search" id="q" placeholder="搜索会议名称 / 备注">
        <select class="select" id="status"><option value="">全部状态</option><option value="active">进行中</option><option value="archived">已归档</option></select>
        <span class="spacer"></span>
        <button class="btn primary" id="new">＋ 新建会议</button>
      </div>
      <div class="bd tight" style="max-height:calc(100vh - 220px);overflow:auto">
        <table class="tbl"><thead><tr><th>会议名称</th><th>会期</th><th>住宿期</th><th>状态</th><th>人员</th><th>会议字段</th><th>创建时间</th></tr></thead>
        <tbody id="tbody"></tbody></table>
      </div>
    </section>`;
  const filter = () => {
    const q = el.querySelector("#q").value.trim();
    const st = el.querySelector("#status").value;
    draw(items.filter((c) => (!st || c.status === st) && (!q || c.name.includes(q) || (c.note || "").includes(q))));
  };
  el.querySelector("#q").oninput = filter;
  el.querySelector("#status").onchange = filter;
  draw(items);
  el.querySelector("#new").onclick = () => createConference(el);
  return { title: "会议管理", crumb: `共 ${items.length} 场会议` };
}

export function createConference(root) {
  openForm({
    title: "新建会议",
    note: "会议是业务数据的顶层归属。创建后可在会议内维护人员名单与专属字段。",
    html: `${field("会议名称", "name", { required: true, placeholder: "如：2026 年全国体育教育专业研讨会" })}
      <div class="form-row">${field("会期开始", "start_date", { type: "date" })}${field("会期结束", "end_date", { type: "date" })}</div>
      <div class="form-row">${field("住宿开始", "stay_start", { type: "date" })}${field("住宿结束", "stay_end", { type: "date" })}</div>
      ${field("备注", "note", { type: "textarea", placeholder: "会务背景、地点等" })}`,
    onSubmit: async (data) => {
      if (!data.name.trim()) throw new Error("会议名称不能为空");
      const res = await api.post("/api/conferences", data);
      toast("会议已创建", "ok");
      location.hash = `#/conferences/${res.conference_id}`;
    },
  });
}

async function mountDetail(el, cid, query = null) {
  const [conf, parts, confFields] = await Promise.all([
    api.get(`/api/conferences/${cid}`),
    api.get(`/api/conferences/${cid}/participants`),
    api.get(`/api/fields${qs({ scope: "participant", conference_id: cid, conference_only: true })}`),
  ]);
  el.innerHTML = `
    <section class="card" style="margin-bottom:14px">
      <div class="hd">
        <h3>${esc(conf.name)}</h3>${statusBadge(conf.status)}
        <span class="sub">${fmtDay(conf.start_date)} ~ ${fmtDay(conf.end_date)} · 住宿 ${fmtDay(conf.stay_start)} ~ ${fmtDay(conf.stay_end)}</span>
        <span class="spacer right"></span>
        <button class="btn sm primary" id="import">⇪ Excel 增量导入</button>
        <button class="btn sm" id="copy">复制字段</button>
        <button class="btn sm" id="edit">编辑信息</button>
        <button class="btn sm danger" id="archive">归档</button>
        <button class="btn sm" id="back">← 返回列表</button>
      </div>
      <div class="bd flex wrap small muted">
        <span>人员 ${conf.participant_count} 人</span><span>·</span><span>会议专属字段 ${conf.field_count} 个</span>
        ${conf.note ? `<span>·</span><span>备注：${esc(conf.note)}</span>` : ""}
      </div>
    </section>
    <div class="tabs" id="tabs">
      <button class="active" data-tab="insight">会议总览（按省份）</button>
      <button data-tab="people">人员名单（${parts.items.filter((p) => !p.is_void).length}）</button>
      <button data-tab="fields">会议专属字段（${confFields.items.length}）</button>
      <button data-tab="batches">导入批次</button>
    </div>
    <section class="card" style="border-top-left-radius:0;border-top-right-radius:0">
      <div id="pane-insight"></div>
      <div id="pane-people" style="display:none"></div>
      <div id="pane-fields" style="display:none"></div>
      <div id="pane-batches" style="display:none"></div>
    </section>`;
  el.querySelector("#back").onclick = () => { location.hash = "#/conferences"; };
  el.querySelectorAll("#tabs button").forEach((b) => {
    b.onclick = () => {
      el.querySelectorAll("#tabs button").forEach((x) => x.classList.toggle("active", x === b));
      for (const t of ["insight", "people", "fields", "batches"]) {
        el.querySelector(`#pane-${t}`).style.display = b.dataset.tab === t ? "" : "none";
      }
      if (b.dataset.tab === "insight" && !el.querySelector("#pane-insight").dataset.loaded) {
        el.querySelector("#pane-insight").dataset.loaded = "1";
        insightPage.mount(el.querySelector("#pane-insight"), { id: conf.conference_id });
      }
    };
  });
  el.querySelector("#edit").onclick = () => editConference(conf, el);
  el.querySelector("#import").onclick = () => openImportWizard(conf, () => mountDetail(document.querySelector("#content"), conf.conference_id));
  el.querySelector("#archive").onclick = () => archiveConference(conf, el);
  el.querySelector("#copy").onclick = () => copyFields(conf, el);
  renderPeople(el.querySelector("#pane-people"), conf, parts.items);
  renderConfFields(el.querySelector("#pane-fields"), conf, confFields.items);
  renderBatches(el.querySelector("#pane-batches"), conf);
  el.querySelector("#pane-insight").dataset.loaded = "1";
  insightPage.mount(el.querySelector("#pane-insight"), { id: conf.conference_id });
  if (query && query.get("import")) openImportWizard(conf, () => mountDetail(document.querySelector("#content"), conf.conference_id));
  if (query && query.get("tab")) {
    const b = el.querySelector(`#tabs button[data-tab="${query.get("tab")}"]`);
    if (b) b.click();
  }
  return { title: conf.name, crumb: `会议详情 · ${statusBadge(conf.status).replace(/<[^>]+>/g, "")}` };
}

function renderPeople(pane, conf, items) {
  const active = items.filter((p) => !p.is_void);
  pane.innerHTML = `
    <div class="toolbar">
      <input class="input search" id="pq" placeholder="搜索姓名 / 单位 / 手机">
      <select class="select" id="pa"><option value="">全部参会状态</option>
        <option value="pending">待确认</option><option value="confirmed">已确认参会</option>
        <option value="declined">不参会</option><option value="alternate">备选</option></select>
      <span class="spacer"></span>
      <button class="btn primary" id="add">＋ 从专家库加入</button>
    </div>
    <div style="max-height:calc(100vh - 360px);overflow:auto">
      <table class="tbl"><thead><tr><th>姓名</th><th>性别</th><th>单位 / 部门</th><th>职称 / 职务</th><th>手机</th><th>参会状态</th><th>住宿状态</th><th style="width:120px">操作</th></tr></thead>
        <tbody id="pb"></tbody></table>
    </div>`;
  const draw = () => {
    const q = pane.querySelector("#pq").value.trim();
    const a = pane.querySelector("#pa").value;
    const list = active.filter((p) => (!a || p.attendance_status === a) &&
      (!q || `${p.name}${p.org_name_snapshot || ""}${p.dept_name_snapshot || ""}${p.phone || ""}`.includes(q)));
    pane.querySelector("#pb").innerHTML = list.length ? list.map((p) => `
      <tr class="clickable" data-pid="${esc(p.participant_id)}">
        <td><b>${esc(p.name)}</b>${p.needs_verification ? ` ${badge("待核实", "amber")}` : ""}</td>
        <td>${genderText[p.gender] || "未知"}</td>
        <td>${esc(p.org_name_snapshot || "—")}<div class="small muted">${esc(p.dept_name_snapshot || "")}</div></td>
        <td>${esc(p.title || "—")}<div class="small muted">${esc(p.position || "")}</div></td>
        <td class="mono">${esc(p.phone || "—")}</td>
        <td>${badge(attendanceText[p.attendance_status] || p.attendance_status, p.attendance_status === "confirmed" ? "green" : "")}</td>
        <td>${badge(lodgingText[p.lodging_status] || p.lodging_status)}</td>
        <td><button class="btn sm" data-edit="${esc(p.participant_id)}">编辑</button>
          <button class="btn sm danger" data-void="${esc(p.participant_id)}">移出</button></td>
      </tr>`).join("") : `<tr><td colspan="8"><div class="empty">名单为空，请从专家库加入人员</div></td></tr>`;
    pane.querySelectorAll("tr[data-pid]").forEach((tr) => {
      tr.onclick = (e) => { if (!e.target.closest("button")) openParticipant(tr.dataset.pid, pane, conf); };
    });
    pane.querySelectorAll("[data-edit]").forEach((b) => { b.onclick = () => openParticipant(b.dataset.edit, pane, conf); });
    pane.querySelectorAll("[data-void]").forEach((b) => {
      b.onclick = async () => {
        const p = active.find((x) => x.participant_id === b.dataset.void);
        const a = await auditDialog({ title: `移出会议人员：${p.name}`, note: "移出后该人员在本会议不再有效，历史记录与事件仍保留。" });
        if (!a) return;
        try {
          await api.post(`/api/participants/${p.participant_id}/void`, a.audit);
          toast("已移出名单", "ok");
          mountDetail(pane.closest(".content") || document.querySelector("#content"), conf.conference_id);
        } catch (err) { toast(errText(err), "err"); }
      };
    });
  };
  pane.querySelector("#pq").oninput = draw;
  pane.querySelector("#pa").onchange = draw;
  pane.querySelector("#add").onclick = () => pickExpert(conf, pane);
  draw();
}

async function pickExpert(conf, pane) {
  const { items } = await api.get("/api/experts");
  const m = openModal({
    title: "从永久专家库加入会议",
    html: `<div class="alert blue" style="margin-bottom:10px">加入后形成独立会议档案；修改会议内资料不会自动覆盖永久档案。</div>
      <input class="input" style="width:100%;margin-bottom:10px" id="pq" placeholder="搜索姓名 / 单位 / 职称 / 手机">
      <div class="list-pick" id="list"></div>`,
    footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok disabled>加入会议</button>`,
    wide: true,
  });
  let selected = null;
  const draw = () => {
    const q = m.body.querySelector("#pq").value.trim();
    const list = items.filter((e) => !q || `${e.name}${e.org_name || ""}${e.title || ""}${e.phone || ""}`.includes(q));
    m.body.querySelector("#list").innerHTML = list.length ? list.map((e) => `
      <div class="it" data-id="${esc(e.expert_id)}"><div><b>${esc(e.name)}</b> <span class="tag">${genderText[e.gender] || "未知"}</span>
        <div class="small muted">${esc(e.org_name || "未登记单位")} · ${esc(e.dept_name || "")} · ${esc(e.title || e.position || "")}</div></div>
        <div class="right small muted">${esc(e.phone || "")}</div></div>`).join("") : `<div class="empty">没有匹配的专家</div>`;
    m.body.querySelectorAll(".it").forEach((it) => {
      it.onclick = () => {
        selected = list.find((x) => x.expert_id === it.dataset.id);
        m.body.querySelectorAll(".it").forEach((x) => x.classList.toggle("on", x === it));
        m.foot.querySelector("[data-ok]").disabled = false;
      };
    });
  };
  m.body.querySelector("#pq").oninput = draw; draw();
  m.foot.querySelector("[data-no]").onclick = m.close;
  m.foot.querySelector("[data-ok]").onclick = async () => {
    if (!selected) return;
    try {
      await api.post(`/api/conferences/${conf.conference_id}/participants`, { expert_id: selected.expert_id });
      toast(`${selected.name} 已加入会议`, "ok");
      m.close();
      mountDetail(document.querySelector("#content"), conf.conference_id);
    } catch (err) { toast(errText(err), "err"); }
  };
}

async function openParticipant(pid, pane, conf) {
  const [p, confFields] = await Promise.all([
    api.get(`/api/participants/${pid}`),
    api.get(`/api/fields${qs({ scope: "participant", conference_id: conf.conference_id, conference_only: true })}`),
  ]);
  const customHtml = confFields.items.filter((f) => f.is_active).map((f) => field(f.label, `custom.${f.key}`, {
    value: customValue(p.custom, f.field_id), options: f.options && f.options.length ? f.options.map((o) => ({ value: o.code ?? o.label, label: o.label })) : null,
  })).join("");
  const drawer = openDrawer({
    title: p.name,
    subtitle: `${p.org_name_snapshot || "未登记单位"} · ${p.dept_name_snapshot || ""}`,
    html: `
      <dl class="kv">
        <dt>专家档案</dt><dd>${p.expert_id ? "已关联永久档案" : "未关联"}</dd>
        <dt>性别</dt><dd>${genderText[p.gender] || "未知"}</dd>
        <dt>手机</dt><dd>${esc(p.phone || "—")}</dd>
        <dt>职称 / 职务</dt><dd>${esc(p.title || "—")} / ${esc(p.position || "—")}</dd>
        <dt>省份</dt><dd>${esc(p.province || "—")}</dd>
        <dt>参会状态</dt><dd>${badge(attendanceText[p.attendance_status] || p.attendance_status)}</dd>
        <dt>住宿状态</dt><dd>${badge(lodgingText[p.lodging_status] || p.lodging_status)}</dd>
        <dt>联系 / 签到</dt><dd>${esc({ not_contacted: "未联系", contacted: "已联系", no_answer: "未接电话",
          waiting_feedback: "等待反馈", confirmed: "已确认" }[p.contact_status] || p.contact_status || "—")} · ${p.checkin_status === "checked_in" ? "已签到" : "未签到"}</dd>
      </dl>
      <div class="section-title">会议内资料</div>
      <div class="form-row">
        ${field("姓名", "name", { value: p.name, required: true })}
        ${field("手机", "phone", { value: p.phone || "" })}
      </div>
      <div class="form-row">
        ${field("职称", "title", { value: p.title || "" })}
        ${field("职务", "position", { value: p.position || "" })}
      </div>
      <div class="form-row">
        ${field("参会状态", "attendance_status", { value: p.attendance_status, options: Object.entries(attendanceText).map(([v, l]) => ({ value: v, label: l })) })}
        ${field("住宿状态", "lodging_status", { value: p.lodging_status, options: Object.entries(lodgingText).map(([v, l]) => ({ value: v, label: l })) })}
      </div>
      ${customHtml}
      ${field("备注", "note", { type: "textarea", value: p.note || "" })}
      <div class="checkline"><input type="checkbox" id="sync"><label for="sync">同时把本次修改同步回永久专家档案 <span class="muted">（默认不覆盖；同步也会单独留痕）</span></label></div>
      ${badge("修改需要填写变更说明", "blue")}`,
    actions: `<button class="btn" id="close">关闭</button><button class="btn primary" id="save">保存修改</button>`,
  });
  drawer.foot.querySelector("#close").onclick = drawer.close;
  drawer.foot.querySelector("#save").onclick = async () => {
    const raw = collect(drawer.body);
    const changes = {};
    const custom = {};
    Object.entries(raw).forEach(([k, v]) => {
      if (k === "sync" || k.startsWith("custom.")) return;
      changes[k] = v;
    });
    confFields.items.forEach((f) => {
      const v = raw[`custom.${f.key}`];
      if (v !== undefined && v !== "") custom[f.field_id] = v;
    });
    if (Object.keys(custom).length) changes.custom = custom;
    const a = await auditDialog({ title: `修改会议人员：${p.name}`, note: "字段前后值、提出人、来源与说明将一并写入动态中心。" });
    if (!a) return;
    try {
      await api.patch(`/api/participants/${pid}`, {
        changes, sync_to_expert: drawer.body.querySelector("#sync").checked, ...a.audit,
      });
      toast("人员资料已更新", "ok");
      drawer.close();
      mountDetail(document.querySelector("#content"), conf.conference_id);
    } catch (err) { toast(errText(err), "err"); }
  };
}

const customValue = (custom, fieldId) => {
  const v = (custom || {})[fieldId];
  if (v == null) return "";
  return Array.isArray(v) ? v.join("、") : String(v);
};

function editConference(conf, el) {
  openForm({
    title: "编辑会议信息",
    html: `${field("会议名称", "name", { value: conf.name, required: true })}
      <div class="form-row">${field("会期开始", "start_date", { type: "date", value: conf.start_date || "" })}${field("会期结束", "end_date", { type: "date", value: conf.end_date || "" })}</div>
      <div class="form-row">${field("住宿开始", "stay_start", { type: "date", value: conf.stay_start || "" })}${field("住宿结束", "stay_end", { type: "date", value: conf.stay_end || "" })}</div>
      ${field("备注", "note", { type: "textarea", value: conf.note || "" })}`,
    onSubmit: async (data) => {
      const a = await auditDialog({ title: "修改会议信息" });
      if (!a) throw new Error("已取消");
      await api.patch(`/api/conferences/${conf.conference_id}`, { ...data, ...a.audit });
      toast("会议信息已更新", "ok");
      mountDetail(el, conf.conference_id);
    },
  });
}

async function archiveConference(conf, el) {
  const a = await auditDialog({ title: "归档会议", note: "归档后会议仍在历史中可查，人员与字段记录不会被删除。" });
  if (!a) return;
  try {
    await api.post(`/api/conferences/${conf.conference_id}/archive`, a.audit);
    toast("会议已归档", "ok");
    mountDetail(el, conf.conference_id);
  } catch (err) { toast(errText(err), "err"); }
}

async function copyFields(conf, el) {
  const { items } = await api.get("/api/conferences");
  const others = items.filter((c) => c.conference_id !== conf.conference_id);
  if (!others.length) { toast("没有其他会议可作为来源", "err"); return; }
  openForm({
    title: "从其他会议复制字段",
    note: "仅复制字段定义，不复制人员数据。已存在的同名字段会跳过。",
    html: `${field("来源会议", "source_conference_id", { options: others.map((c) => ({ value: c.conference_id, label: c.name })), required: true })}`,
    onSubmit: async (data) => {
      const a = await auditDialog({ title: "复制会议字段" });
      if (!a) throw new Error("已取消");
      const res = await api.post(`/api/conferences/${conf.conference_id}/copy-fields`, { ...data, ...a.audit });
      toast(`已复制 ${res.copied} 个字段`, "ok");
      mountDetail(el, conf.conference_id);
    },
  });
}

function renderConfFields(pane, conf, items) {
  pane.innerHTML = `
    <div class="toolbar"><span class="small muted">会议专属字段仅用于本会议人员档案</span>
      <span class="spacer"></span><button class="btn primary" id="nf">＋ 新建会议字段</button></div>
    <div class="bd tight"><table class="tbl"><thead><tr><th>标签</th><th>类型</th><th>必填</th><th>选项</th><th>排序</th><th>状态</th><th>操作</th></tr></thead>
      <tbody>${items.length ? items.map((f) => `<tr>
        <td><b>${esc(f.label)}</b></td><td>${esc(FIELD_TYPE[f.data_type] || "文本")}</td>
        <td>${f.required ? "是" : "否"}</td><td class="small">${(f.options || []).map((o) => esc(o.label)).join("、") || "—"}</td>
        <td class="num">${f.order_index}</td><td>${f.is_active ? badge("启用", "green") : badge("停用", "gray")}</td>
        <td><button class="btn sm" data-fid="${esc(f.field_id)}">编辑</button></td></tr>`).join("")
        : `<tr><td colspan="7"><div class="empty">暂无会议专属字段</div></td></tr>`}</tbody></table></div>`;
  pane.querySelector("#nf").onclick = () => newFieldDialog(conf.conference_id, () => mountDetail(document.querySelector("#content"), conf.conference_id));
  pane.querySelectorAll("[data-fid]").forEach((b) => {
    b.onclick = () => editFieldDialog(items.find((x) => x.field_id === b.dataset.fid), () => mountDetail(document.querySelector("#content"), conf.conference_id));
  });
}

async function renderBatches(pane, conf) {
  let items = [];
  try { items = (await api.get(`/api/imports${qs({ conference_id: conf.conference_id })}`)).items; }
  catch (err) { pane.innerHTML = `<div class="alert red">读取导入批次失败：${esc(errText(err))}</div>`; return; }
  pane.innerHTML = `
    <div class="toolbar"><span class="small muted">每次导入均保留原始文件、字段映射、逐行结果与统计；导入只新增，不覆盖已有档案。</span>
      <span class="spacer"></span><button class="btn primary" id="new-import">⇪ 新建导入</button></div>
    <div style="max-height:calc(100vh - 360px);overflow:auto">
      <table class="tbl"><thead><tr><th>文件</th><th>工作表</th><th>状态</th><th>总数</th><th>新增</th><th>关联</th><th>重复</th><th>待核实</th><th>失败</th><th>时间</th><th>操作</th></tr></thead><tbody>
      ${items.length ? items.map((b) => `<tr>
        <td><b>${esc(b.filename)}</b></td>
        <td>${esc(b.sheet || "—")}</td><td>${badge(b.status === "committed" ? "已提交" : "待预览", b.status === "committed" ? "green" : "")}</td>
        <td class="num">${b.total_rows}</td><td class="num">${b.added_rows}</td><td class="num">${b.matched_rows}</td>
        <td class="num">${b.duplicate_rows}</td><td class="num">${b.review_rows}</td><td class="num">${b.failed_rows}</td>
        <td class="small muted">${fmtTime(b.created_at)}</td>
        <td><button class="btn sm" data-batch="${esc(b.batch_id)}">逐行结果</button></td></tr>`).join("")
        : `<tr><td colspan="11"><div class="empty">尚无导入批次</div></td></tr>`}
      </tbody></table></div>`;
  pane.querySelector("#new-import").onclick = () => openImportWizard(conf, () => mountDetail(document.querySelector("#content"), conf.conference_id));
  pane.querySelectorAll("[data-batch]").forEach((b) => {
    b.onclick = async () => {
      const detail = await api.get(`/api/imports/${b.dataset.batch}`);
      const m = openModal({
        title: `导入逐行结果 · ${detail.filename}`,
        wide: true,
        html: `<dl class="kv"><dt>原始文件</dt><dd>${esc(detail.filename)}</dd>
          <dt>工作表 / 表头行</dt><dd>${esc(detail.sheet || "—")} / ${detail.header_row || "—"}</dd>
          <dt>字段映射</dt><dd>${esc(mappingText(detail.mapping_json))}</dd></dl>
          <div style="max-height:340px;overflow:auto;margin-top:10px"><table class="tbl"><thead><tr><th>行号/拆分</th><th>工作表</th><th>状态</th><th>说明</th><th>人员匹配</th><th>原始记录</th></tr></thead><tbody>
          ${detail.rows.map((r) => `<tr><td class="mono">${r.row_no}-${r.split_index}</td><td>${esc(r.sheet)}</td>
            <td>${badge(IMPORT_STATUS[r.status] || r.status, r.status === "added" ? "green" : r.status === "failed" ? "red" : "")}</td>
            <td class="small">${esc(r.message || "")}</td><td>${r.participant_id ? "已匹配" : "未匹配"}</td>
            <td class="small mono">${esc(r.raw_json || "")}</td></tr>`).join("")}
          </tbody></table></div>
          <details class="tech"><summary>技术详情（排障用）</summary><dl class="kv">
            <dt>导入批次编号</dt><dd class="mono">${esc(detail.batch_id)}</dd>
            <dt>原始文件路径</dt><dd class="mono">${esc(detail.rel_path)}</dd>
            <dt>SHA-256</dt><dd class="mono small">${esc(detail.sha256)}</dd>
            <dt>字段映射原始值</dt><dd class="mono small">${esc(detail.mapping_json || "—")}</dd></dl></details>`,
        footer: `<button class="btn" data-no>关闭</button>`,
      });
      m.foot.querySelector("[data-no]").onclick = m.close;
    };
  });
}

export function fieldFormHTML(f = {}) {
  return `${field("标签", "label", { value: f.label || "", required: true, placeholder: "如：研究方向" })}
    <div class="form-row">${field("键（英文/数字/下划线）", "key", { value: f.key || "", required: true, disabled: f.is_locked, placeholder: "research_area" })}
    ${field("数据类型", "data_type", { value: f.data_type || "text", disabled: f.is_locked, options: [
      { value: "text", label: "文本" }, { value: "number", label: "数字" }, { value: "date", label: "日期" },
      { value: "select", label: "单选" }, { value: "multiselect", label: "多选" }, { value: "bool", label: "是/否" },
    ] })}</div>
    <div class="form-row">${field("排序", "order_index", { type: "number", value: f.order_index ?? 100 })}
    ${field("是否必填", "required", { value: String(!!f.required), options: [{ value: "false", label: "否" }, { value: "true", label: "是" }] })}</div>
    ${field("选项（每行一个，值|显示名）", "options_text", { type: "textarea", value: (f.options || []).map((o) => `${o.code ?? o.label}|${o.label}`).join("\n"), hint: "仅单选/多选需要；值可省略，默认用显示名" })}`;
}

export function parseFieldPayload(data, scope, conferenceId) {
  const baseScope = scope === "conference" ? "participant" : scope;
  const payload = {
    key: data.key.trim(), label: data.label.trim(), data_type: data.data_type, scope: baseScope,
    conference_id: scope === "conference" ? conferenceId : null,
    required: data.required === "true", order_index: Number(data.order_index || 100),
  };
  if (data.options_text && data.options_text.trim()) {
    const options = data.options_text.split("\n").map((line) => line.trim()).filter(Boolean).map((line) => {
      const [v, l] = line.includes("|") ? line.split("|", 2) : [line, line];
      return { code: v.trim(), label: (l || v).trim() };
    });
    payload.options = options;
  }
  return payload;
}

export function newFieldDialog(conferenceId, after) {
  openForm({
    title: "新建会议字段",
    html: fieldFormHTML({ data_type: "text", order_index: 100 }),
    onSubmit: async (data) => {
      if (!data.key.trim() || !data.label.trim()) throw new Error("标签与键不能为空");
      const a = await auditDialog({ title: "新建字段" });
      if (!a) throw new Error("已取消");
      await api.post("/api/fields", { ...parseFieldPayload(data, "conference", conferenceId), ...a.audit });
      toast("字段已创建", "ok");
      if (after) after();
    },
  });
}

export function editFieldDialog(f, after) {
  openForm({
    title: `编辑字段：${f.label}`,
    note: f.is_locked ? "内置字段已锁定：键、类型、作用域不可改，标签与排序可调整。" : "",
    html: fieldFormHTML(f),
    onSubmit: async (data) => {
      const a = await auditDialog({ title: "修改字段定义" });
      if (!a) throw new Error("已取消");
      const payload = parseFieldPayload(data, f.scope, f.conference_id);
      if (f.is_locked) { delete payload.key; delete payload.data_type; delete payload.scope; delete payload.conference_id; }
      await api.patch(`/api/fields/${f.field_id}`, { ...payload, ...a.audit });
      toast("字段已更新", "ok");
      if (after) after();
    },
  });
}


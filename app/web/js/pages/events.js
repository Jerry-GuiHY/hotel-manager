import { api, qs } from "../api.js";
import { esc, fmtTime, fmtSize, badge, toast, errText, openDrawer, field, optionsHTML } from "../ui.js";

const TYPE_LABEL = {
  conference_create: "新建会议", conference_update: "修改会议", conference_archive: "归档会议",
  conference_fields_copy: "复制会议字段", field_create: "新增字段", field_update: "修改字段",
  field_deactivate: "停用字段", expert_create: "新增专家", expert_update: "修改专家",
  expert_deactivate: "停用专家", org_create: "新增单位", org_update: "修改单位",
  org_alias_add: "登记别名", dept_create: "新增部门", dept_update: "修改部门",
  participant_create: "加入会议人员", participant_update: "修改会议人员", participant_void: "移出会议人员",
  identity_pair_decide: "身份核实", device_created: "设备标识建立", device_migrated: "完整迁移",
  device_copied: "复制协作", device_relocated: "迁移待确认", operator_set: "设置操作人",
  app_setting_update: "修改设置", note_update: "系统备注",
};
const OBJ_LABEL = { conference: "会议", expert: "专家", participant: "会议人员", org: "单位", dept: "部门", field: "字段定义", device: "设备", identity_pair: "身份配对", app_setting: "系统设置" };
const FIELD_LABEL = {
  name: "姓名", gender: "性别", phone: "手机", org_id: "标准单位", dept_id: "部门", province: "省份",
  title: "职称", position: "职务", level: "级别", age: "年龄", note: "备注", status: "状态",
  attendance_status: "参会状态", contact_status: "联系状态", lodging_status: "住宿状态", is_void: "是否作废",
  standard_name: "标准名称", aliases: "别名", label: "标签", key: "键", data_type: "类型", required: "必填",
  options: "选项", start_date: "开始日期", end_date: "结束日期", stay_start: "住宿开始", stay_end: "住宿结束",
};

const CATEGORY_LABEL = { participant: "人员", lodging: "住宿", checkin: "签到", stay: "入住", room: "房源",
  task: "任务", import: "导入", sync: "数据交换", conference: "会议", expert: "专家库", org: "单位库",
  field: "字段配置", system: "系统", device: "实例身份", report: "报表" };

let L = { objects: {}, fields: {}, statuses: {}, events: {}, codes: {} };

const typeLabel = (t) => L.events[t] || TYPE_LABEL[t] || "其他事件";
const objLabel = (t) => L.objects[t] || OBJ_LABEL[t] || "业务对象";
const fieldLabel = (k) => L.fields[k] || FIELD_LABEL[k] || (String(k).startsWith("custom.") ? "自定义字段" : "其他字段");
const statusLabel = (v) => L.statuses[v] || v;

export async function mount(el) {
  const [types, labels] = await Promise.all([api.get("/api/events/types"), api.get("/api/system/labels")]);
  L = { ...L, ...labels };
  el.innerHTML = `
    <section class="card">
      <div class="toolbar">
        <input class="input search" id="q" placeholder="搜索说明 / 原因 / 提出人">
        <select class="select" id="type">${optionsHTML(types.items.map((t) => ({ value: t, label: typeLabel(t) })), "", "全部事件类型")}</select>
        <input class="input" type="date" id="from"><span class="small muted">至</span><input class="input" type="date" id="to">
        <input class="input" id="operator" placeholder="操作人" style="width:120px">
        <button class="btn" id="apply">筛选</button>
        <span class="spacer"></span><a class="btn sm" href="#/attachments">证据附件库</a>
        <span class="small muted" id="total"></span>
      </div>
      <div class="bd tight" style="max-height:calc(100vh - 260px);overflow:auto">
        <table class="tbl"><thead><tr><th>序号</th><th>时间</th><th>事件</th><th>对象</th><th>说明</th><th>提出人 / 来源</th><th>操作人</th></tr></thead>
          <tbody id="tb"></tbody></table>
      </div>
      <div class="pager"><span id="pinfo"></span><span class="spacer right"></span>
        <button class="btn sm" id="prev">上一页</button><button class="btn sm" id="next">下一页</button></div>
    </section>`;
  let page = 1;
  const pageSize = 20;
  const load = async () => {
    const f = {
      q: el.querySelector("#q").value.trim(), event_type: el.querySelector("#type").value,
      from: el.querySelector("#from").value, to: el.querySelector("#to").value,
      operator: el.querySelector("#operator").value.trim(),
    };
    const res = await api.get(`/api/events${qs({ ...f, page, page_size: pageSize })}`);
    el.querySelector("#total").textContent = `共 ${res.total} 条事件`;
    el.querySelector("#pinfo").textContent = `第 ${res.page} 页 / 共 ${Math.max(1, Math.ceil(res.total / pageSize))} 页`;
    el.querySelector("#prev").disabled = res.page <= 1;
    el.querySelector("#next").disabled = res.page * pageSize >= res.total;
    el.querySelector("#tb").innerHTML = res.items.length ? res.items.map((e) => `
      <tr class="clickable" data-id="${esc(e.event_id)}">
        <td class="num">${e.seq}</td><td class="nowrap small">${fmtTime(e.recorded_at)}</td>
        <td><b>${esc(typeLabel(e.event_type))}</b><div class="small muted">${esc(CATEGORY_LABEL[e.category] || "其他")}</div></td>
        <td class="small">${e.objects.map((o) => esc(objLabel(o.object_type))).join("、")}</td>
        <td>${esc(e.description || "—")}<div class="small muted">${esc(e.reason_text || "")}</div></td>
        <td class="small">${esc(e.requested_by || "—")}<div class="muted">${esc(e.source_type || "")}</div></td>
        <td>${esc(e.operator || "—")}</td></tr>`).join("")
      : `<tr><td colspan="7"><div class="empty"><div class="big">◷</div>没有符合条件的事件</div></td></tr>`;
    el.querySelectorAll("tr[data-id]").forEach((tr) => { tr.onclick = () => openEvent(tr.dataset.id); });
  };
  el.querySelector("#apply").onclick = () => { page = 1; load(); };
  el.querySelector("#type").onchange = () => { page = 1; load(); };
  el.querySelector("#prev").onclick = () => { if (page > 1) { page -= 1; load(); } };
  el.querySelector("#next").onclick = () => { page += 1; load(); };
  await load();
  const raw = location.hash.split("?")[1] || "";
  const eventId = new URLSearchParams(raw).get("event");
  if (eventId) openEvent(eventId);
  return { title: "变更记录", crumb: "修改前后值、提出人与原因，历史记录不可修改" };
}

function val(v) {
  if (v === null || v === undefined || v === "") return `<span class="muted">（空）</span>`;
  if (typeof v === "object") return esc(JSON.stringify(v));
  return esc(v);
}

const VALUE_MAPS = {
  gender: { male: "男", female: "女", unknown: "未知" },
  attendance_status: { pending: "待确认", confirmed: "确认参会", declined: "确认不来", alternate: "备选" },
  contact_status: { not_contacted: "未联系", contacted: "已联系", no_answer: "未接电话",
    waiting_feedback: "等待反馈", confirmed: "已确认", invalid: "号码无效" },
  checkin_status: { not_checked_in: "未签到", checked_in: "已签到" },
  lodging_status: { pending: "待安排", arranged: "已安排", self: "自行住宿", none: "不需要住宿",
    checked_in: "已入住", cancelled: "已取消", checked_out: "已退房", coordinate: "待协调" },
  status: { planned: "计划占用", active: "有效", released: "已释放", cancelled: "已取消",
    checked_in: "已入住", open: "待处理", resolved: "已解决", deferred: "暂缓处理",
    pending: "待处理", done: "已完成", processing: "处理中" },
  verify_status: { pending: "待核实", verified: "已核实", rejected: "已驳回" },
  single_preference: { must_single: "必须单住", prefer_single: "优先单住",
    no_preference: "无特别要求", prefer_share: "优先合住" },
  occupancy_mode: { single: "单住", shared: "合住", exclusive: "独占单住", shareable: "可补位" },
  priority: { low: "低", normal: "普通", high: "高", urgent: "紧急" },
  severity: { info: "提示", warning: "提醒", blocker: "阻断" },
  is_void: { 1: "是", 0: "否", true: "是", false: "否" },
};
function fieldVal(key, v, raw) {
  if (key === "gender" && typeof v === "string") return esc(VALUE_MAPS.gender[v] || v);
  const m = VALUE_MAPS[key];
  if (m && v !== null && v !== undefined && m[String(v)] !== undefined) return esc(m[String(v)]);
  return raw;
}

async function openEvent(id) {
  const e = await api.get(`/api/events/${id}`);
  const grouped = {};
  e.items.forEach((it) => {
    const key = `${it.object_type}|${it.object_id}`;
    grouped[key] = grouped[key] || { type: it.object_type, id: it.object_id, rows: [] };
    grouped[key].rows.push(it);
  });
  const attachments = e.attachments || [];
  const drawer = openDrawer({
    title: e.description || typeLabel(e.event_type),
    subtitle: `第 ${e.seq} 条记录 · ${fmtTime(e.recorded_at)} · ${CATEGORY_LABEL[e.category] || "其他事件"}`,
    html: `<dl class="kv">
      <dt>事件类型</dt><dd>${esc(typeLabel(e.event_type))}</dd>
      <dt>操作人</dt><dd>${esc(e.operator || "—")}</dd>
      <dt>提出人</dt><dd>${esc(e.requested_by || "—")}</dd>
      <dt>原因类型</dt><dd>${esc(e.reason_type || "—")}</dd>
      <dt>原因说明</dt><dd>${esc(e.reason_text || "—")}</dd>
      <dt>信息来源</dt><dd>${esc(e.source_type || "—")} ${esc(e.source_ref || "")}</dd>
      <dt>记录时间</dt><dd>${esc(fmtTime(e.recorded_at))}</dd>
    </dl>
    <div class="section-title">字段级变更（${e.items.length}）</div>
    ${Object.values(grouped).map((g) => `<div class="diff">
      <div class="h"><b>${esc(objLabel(g.type))}</b></div>
      <table><thead><tr><th>字段</th><th>变更前</th><th>变更后</th></tr></thead><tbody>
        ${g.rows.map((r) => `<tr><th>${esc(fieldLabel(r.field_key))}</th>
          <td class="old">${fieldVal(r.field_key, r.before, val(r.before))}</td><td class="new">${fieldVal(r.field_key, r.after, val(r.after))}</td></tr>`).join("")}
      </tbody></table></div>`).join("")}
    <div class="section-title">证据附件（${attachments.length}）</div>
    ${e.attachments_omitted_count ? `<div class="alert" style="margin-bottom:8px">本事件另有 ${e.attachments_omitted_count} 个附件来源未授权共享。
      事件本身、人员身份与变更记录均完整，这不是数据损坏。</div>` : ""}
    <div id="atts">${attachments.length ? attachments.map((a) => `
      <div class="attach"><div class="nm"><b>${esc(a.original_name)}</b>
        <div class="small muted">${fmtSize(a.size)} · ${esc(a.mime)} · ${fmtTime(a.created_at)} · 录入 ${esc(a.created_by || "—")}</div></div>
        <a class="btn sm" href="/api/attachments/${esc(a.attachment_id)}/file" target="_blank">打开</a></div>`).join("")
      : `<div class="muted small" style="margin-bottom:8px">尚未关联证据附件</div>`}</div>
    <details class="tech"><summary>技术详情（排障与审计用）</summary>
      <dl class="kv"><dt>事件编号</dt><dd class="mono">${esc(e.event_id)}</dd>
        <dt>事件类型代码</dt><dd class="mono">${esc(e.event_type)}</dd>
        <dt>分类代码</dt><dd class="mono">${esc(e.category || "—")}</dd>
        <dt>来源设备标识</dt><dd class="mono">${esc(e.device_id || "—")}</dd>
        <dt>会议标识</dt><dd class="mono">${esc(e.conference_id || "—")}</dd>
        ${Object.values(grouped).map((g) => `<dt>${esc(objLabel(g.type))}标识</dt><dd class="mono">${esc(g.id)}</dd>`).join("")}
      </dl></details>
    <label class="fld"><span>补充证据附件</span><input class="input" type="file" id="evfile"></label>
    <button class="btn sm" id="evup">上传并关联到本事件</button>`,
    actions: `<button class="btn" id="close">关闭</button>`,
  });
  drawer.foot.querySelector("#close").onclick = drawer.close;
  drawer.body.querySelector("#evup").onclick = async () => {
    const file = drawer.body.querySelector("#evfile").files?.[0];
    if (!file) { toast("请选择文件", "err"); return; }
    const fd = new FormData();
    fd.append("file", file);
    fd.append("event_id", id);
    try {
      await api.upload("/api/attachments", fd);
      toast("附件已上传并关联", "ok");
      drawer.close();
      openEvent(id);
    } catch (err) { toast(errText(err), "err"); }
  };
}

import { api, qs } from "../api.js";
import {
  esc, toast, errText, openModal, openDrawer, auditDialog, field, badge,
  genderText, attendanceText, lodgingText,
} from "../ui.js";
import { prefForm } from "./pref.js";
import { provinceOptions } from "../regions.js";

const CONTACT_TEXT = {
  not_contacted: "未联系", contacted: "已联系", no_answer: "未接电话",
  waiting_feedback: "等待反馈", confirmed: "已确认", invalid: "号码无效",
};
const CHECKIN_TEXT = { not_checked_in: "未签到", checked_in: "已签到" };
const SINGLE_TEXT = { must_single: "必须单住", prefer_single: "优先单住", no_preference: "无偏好",
  prefer_share: "优先合住" };
const METRICS = [
  ["registered", "登记人数"], ["confirmed", "确认参会"], ["checked_in", "已签到"],
  ["pending_arrangement", "待安排"], ["coordination", "需协调"],
];

export async function mount(el, params) {
  const cid = params?.id;
  if (!cid) {
    el.innerHTML = `<div class="alert red">请从会议管理进入具体会议。</div>`;
    return { title: "会议总览", crumb: "未选择会议" };
  }
  const state = { cid, data: null, group: "province", expanded: new Set() };
  el.innerHTML = `<section class="card">
      <div class="toolbar"><b id="conf-name">会议总览</b>
        <span class="chip" id="conf-date">—</span>
        <span class="spacer"></span>
        <label class="small muted">分类方式</label>
        <select class="select" id="group">
          <option value="province">按省份（默认）</option><option value="org">按单位</option>
          <option value="position">按职务</option><option value="title">按职称</option>
          <option value="room_type">按房型</option><option value="checkin_status">按签到状态</option>
          <option value="custom">按自定义字段</option>
        </select>
        <select class="select" id="custom-field" style="display:none"></select>
        <button class="btn sm" id="refresh">刷新</button>
        <button class="btn sm" id="manage">会议管理</button>
      </div>
      <div class="bd"><div class="grid c3" id="stats"></div>
        <div class="hint" id="defs" style="margin-top:8px"></div></div>
    </section>
    <section class="card" style="margin-top:14px"><div class="hd"><h3 id="group-title">按省份查看</h3>
      <span class="sub">点击人数查看明细；点击姓名可直接修改个人档案</span></div>
      <div class="bd" id="groups"></div></section>`;

  const reload = async () => {
    try {
      state.data = await api.get(`/api/conferences/${cid}/insight/overview`);
      draw();
    } catch (err) {
      el.querySelector("#groups").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
    }
  };
  el.querySelector("#refresh").onclick = reload;
  el.querySelector("#manage").onclick = () => { location.hash = `#/conferences/${cid}`; };
  el.querySelector("#group").onchange = (e) => {
    state.group = e.target.value;
    state.expanded.clear();
    el.querySelector("#custom-field").style.display = state.group === "custom" ? "" : "none";
    draw();
  };
  el.querySelector("#custom-field").onchange = draw;

  async function loadFields() {
    const res = await api.get(`/api/fields${qs({ scope: "participant", conference_id: cid })}`);
    const fields = res.items.filter((f) => f.is_active);
    const sel = el.querySelector("#custom-field");
    sel.innerHTML = fields.map((f) => `<option value="${esc(f.field_id)}">${esc(f.label)}</option>`).join("")
      || `<option value="">无自定义字段</option>`;
    return fields;
  }

  function draw() {
    const d = state.data;
    if (!d) return;
    el.querySelector("#conf-name").textContent = d.conference.name;
    el.querySelector("#conf-date").textContent = `${d.conference.start_date || "—"} ~ ${d.conference.end_date || "—"}`;
    el.querySelector("#stats").innerHTML = METRICS.map(([key, label]) =>
      `<div class="card stat clickable" data-metric="${key}"><div class="k">${label}</div>
        <div class="v">${d.total[key] ?? 0}</div><div class="x">人 · 点击查看明细</div></div>`).join("");
    el.querySelectorAll("[data-metric]").forEach((x) => { x.onclick = () => drill(x.dataset.metric); });
    el.querySelector("#defs").innerHTML = Object.entries(d.definitions).map(([k, v]) =>
      `<span style="margin-right:16px"><b>${esc(METRICS.find(([m]) => m === k)?.[1] || k)}</b>：${esc(v)}</span>`).join("");
    const titleMap = { province: "按省份查看", org: "按单位查看", position: "按职务查看", title: "按职称查看",
      room_type: "按房型查看", checkin_status: "按签到状态查看", custom: "按自定义字段查看" };
    el.querySelector("#group-title").textContent = titleMap[state.group] || "分组查看";
    renderGroups();
  }

  function groupKey(p) {
    if (state.group === "province") return p.province || "未填写省份";
    if (state.group === "org") return p.org_name_snapshot || "未填写单位";
    if (state.group === "position") return p.position || "未填写职务";
    if (state.group === "title") return p.title || "未填写职称";
    if (state.group === "room_type") return p.assignment?.room_type_name || "未安排房型";
    if (state.group === "checkin_status") return CHECKIN_TEXT[p.checkin_status] || p.checkin_status || "未签到";
    if (state.group === "custom") {
      const fid = el.querySelector("#custom-field").value;
      const v = (p.custom || {})[fid];
      if (v == null || v === "") return "未填写";
      return Array.isArray(v) ? v.join("、") : String(v);
    }
    return p.province || "未填写省份";
  }

  function renderGroups() {
    const d = state.data;
    const groups = {};
    d.items.forEach((p) => {
      const key = groupKey(p);
      groups[key] = groups[key] || { key, items: [] };
      groups[key].items.push(p);
    });
    const sorted = Object.values(groups).sort((a, b) => b.items.length - a.items.length || a.key.localeCompare(b.key, "zh"));
    el.querySelector("#groups").innerHTML = sorted.map((g, idx) => {
      const stats = calcStats(g.items);
      const open = state.expanded.has(g.key);
      const orgs = state.group === "province" ? groupOrgs(g.items) : [];
      return `<div class="card" style="margin-bottom:10px;box-shadow:none;border:1px solid var(--line)">
        <div class="hd" style="cursor:pointer" data-toggle="${esc(g.key)}">
          <h3>${esc(g.key)}</h3>
          <span class="sub">${g.items.length} 人</span>
          <span class="spacer right"></span>
          ${METRICS.map(([k, l]) => `<span class="chip" data-metric="${k}" data-group="${esc(g.key)}">${l} ${stats[k]}</span>`).join(" ")}
          <span class="muted">${open ? "▾" : "▸"}</span>
        </div>
        <div class="bd" style="display:${open ? "" : "none"}">
          ${orgs.length ? orgs.map((o) => `<div style="margin-bottom:8px">
            <div class="flex" style="gap:8px;align-items:center"><b>${esc(o.key)}</b>
              <span class="small muted">${o.items.length} 人</span>
              ${METRICS.map(([k, l]) => `<span class="chip" data-metric="${k}" data-group="${esc(g.key)}" data-org="${esc(o.key)}">${l} ${calcStats(o.items)[k]}</span>`).join(" ")}
            </div>${peopleTable(o.items)}</div>`).join("") : peopleTable(g.items)}
        </div></div>`;
    }).join("") || `<div class="empty">暂无人员</div>`;
    el.querySelectorAll("[data-toggle]").forEach((h) => {
      h.onclick = (e) => {
        if (e.target.closest("[data-metric]")) return;
        const key = h.dataset.toggle;
        if (state.expanded.has(key)) state.expanded.delete(key); else state.expanded.add(key);
        renderGroups();
      };
    });
    el.querySelectorAll("[data-metric][data-group]").forEach((x) => {
      x.onclick = (e) => {
        e.stopPropagation();
        drill(x.dataset.metric, x.dataset.group, x.dataset.org || "");
      };
    });
    el.querySelectorAll("[data-person]").forEach((b) => { b.onclick = () => editPerson(b.dataset.person); });
  }

  function peopleTable(items) {
    return `<div style="overflow:auto"><table class="tbl sticky-first"><thead><tr>
      <th>姓名</th><th>性别 / 年龄</th><th>单位</th><th>职务 / 职称</th><th>参会</th><th>联系</th>
      <th>签到</th><th>住宿安排</th><th>协调</th></tr></thead><tbody>
      ${items.map((p) => `<tr>
        <td><button class="link" data-person="${esc(p.participant_id)}"><b>${esc(p.name)}</b></button></td>
        <td>${esc(genderText[p.gender] || "未知")} / ${p.age ?? "—"}</td>
        <td class="small">${esc(p.org_name_snapshot || "—")}</td>
        <td class="small">${esc(p.position || "—")} / ${esc(p.title || "—")}</td>
        <td>${badge(attendanceText[p.attendance_status] || p.attendance_status || "—")}</td>
        <td>${esc(CONTACT_TEXT[p.contact_status] || p.contact_status || "—")}</td>
        <td>${p.checkin_status === "checked_in" ? badge("已签到", "green") : badge("未签到", "gray")}</td>
        <td class="small">${p.assignment ? esc(`${p.assignment.hotel || ""} ${p.assignment.building || ""}${p.assignment.room_no || ""}`) : "—"}
          ${p.assignment?.locked ? badge("已锁定", "amber") : ""}</td>
                <td class="small">${p.needs_coordination ? `<span class="badge amber">${esc(p.coordination_reasons.join("、"))}</span>` : "—"}</td>
      </tr>`).join("")}</tbody></table></div>`;
  }

  async function drill(metric, province = "", org = "") {
    try {
      const res = await api.get(`/api/conferences/${cid}/insight/drill${qs({ metric, province, org })}`);
      const items = res.items || [];
      openDrawer({
        title: `${METRICS.find(([k]) => k === metric)?.[1] || metric}明细`,
        subtitle: `${province || "全部省份"}${org ? " · " + org : ""} · 共 ${res.total} 人`,
        html: `<div class="hint">${esc(res.definition || "")}</div>
          <div style="overflow:auto;max-height:60vh"><table class="tbl"><thead><tr>
            <th>姓名</th><th>单位</th><th>省份</th><th>参会</th><th>联系</th><th>签到</th><th>住宿安排</th></tr></thead>
            <tbody>${items.map((p) => `<tr><td>${esc(p.name)}</td><td class="small">${esc(p.org_name_snapshot || "—")}</td>
              <td>${esc(p.province || "—")}</td><td>${esc(attendanceText[p.attendance_status] || p.attendance_status || "—")}</td>
              <td>${esc(CONTACT_TEXT[p.contact_status] || p.contact_status || "—")}</td>
              <td>${esc(CHECKIN_TEXT[p.checkin_status] || p.checkin_status || "—")}</td>
              <td class="small">${p.assignment ? esc(`${p.assignment.hotel || ""} ${p.assignment.room_no || ""}`) : "—"}</td></tr>`).join("")}</tbody></table></div>`,
        actions: `<button class="btn" data-close>关闭</button>`,
      }).foot.querySelector("[data-close]").onclick = function () { this.closest(".drawer-wrap").remove(); };
    } catch (err) { toast(errText(err), "err"); }
  }

  async function editPerson(pid) {
    try {
      const [p, fields] = await Promise.all([
        api.get(`/api/participants/${pid}`), loadFields(),
      ]);
      const custom = p.custom || {};
      const row = state.data.items.find((x) => x.participant_id === pid);
      const pref = row?.preference;
      const m = openModal({
        title: `快速修改 · ${p.name}`,
        wide: true,
        html: `<div class="alert blue">只修改需要变更的字段；保存时必须填写变更原因，所有修改都会写入动态中心。
          正式分房、签到和入住是独立业务记录，请通过下方入口处理，避免绕过审计。</div>
          <div class="grid c3">
            ${field("姓名", "name", { value: p.name, required: true })}
            ${field("性别", "gender", { options: [["", "未填写"], ["male", "男"], ["female", "女"]], value: p.gender || "" })}
            ${field("年龄", "age", { type: "number", value: p.age ?? "" })}
            ${field("手机", "phone", { value: p.phone || "" })}
            ${field("省份", "province", { value: p.province || "", options: provinceOptions(p.province || "") })}
            ${field("单位", "org_name_snapshot", { value: p.org_name_snapshot || "" })}
            ${field("职务", "position", { value: p.position || "" })}
            ${field("职称", "title", { value: p.title || "" })}
            ${field("职级", "level", { value: p.level || "" })}
          </div>
          ${fields.length ? `<div class="section-title">自定义字段</div><div class="grid c3">${fields.map((f) => {
            const v = custom[f.field_id];
            return field(f.label, `custom_${f.field_id}`, { value: Array.isArray(v) ? v.join("、") : (v ?? "") });
          }).join("")}</div>` : ""}
          <div class="section-title">当前状态（只读）</div>
          <dl class="kv">
            <dt>住宿意愿</dt><dd>${pref ? esc(`${pref.needs_lodging ? "需要住宿" : "不需要住宿"} · ${SINGLE_TEXT[pref.single_preference] || "无偏好"} · ${pref.accept_share ? "接受合住" : "不接受合住"}`) : "未填写"}</dd>
            <dt>正式安排</dt><dd id="assign-info">读取中…</dd>
            <dt>合住人员</dt><dd id="roommate-info">读取中…</dd>
            <dt>联系 / 签到</dt><dd>${esc(CONTACT_TEXT[p.contact_status] || p.contact_status || "—")} / ${esc(CHECKIN_TEXT[p.checkin_status] || p.checkin_status || "—")}</dd>
          </dl>
          <div class="flex wrap" style="gap:8px">
            <button class="btn sm" data-pref>修改住宿意愿</button>
            <a class="btn sm" href="#/lodging?conference=${esc(cid)}">去调整分房</a>
            <a class="btn sm" href="#/onsite?conference=${esc(cid)}">去签到 / 联系</a>
          </div>`,
        footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-save>保存修改</button>`,
      });
      m.foot.querySelector("[data-no]").onclick = m.close;
      m.body.querySelector("[data-pref]").onclick = () => prefForm(pid, () => { m.close(); reload(); });
      const assign = row;
      m.body.querySelector("#assign-info").textContent = assign?.assignment
        ? `${assign.assignment.hotel || ""} ${assign.assignment.building || ""}${assign.assignment.room_no || ""} · ${assign.assignment.room_type_name || ""}${assign.assignment.locked ? "（人工锁定）" : ""}`
        : "尚未安排";
      m.body.querySelector("#roommate-info").textContent = assign?.roommate_names?.length ? assign.roommate_names.join("、") : "无或未记录";
      m.foot.querySelector("[data-save]").onclick = async () => {
        const changes = {};
        for (const [key, label] of [["name", "姓名"], ["gender", "性别"], ["age", "年龄"], ["phone", "手机"],
                                    ["province", "省份"], ["org_name_snapshot", "单位"], ["position", "职务"],
                                    ["title", "职称"], ["level", "职级"]]) {
          const elx = m.body.querySelector(`[name="${key}"]`);
          const val = elx.value.trim();
          if (key === "age") {
            if (val && Number(val) !== Number(p.age)) changes[key] = Number(val);
            if (!val && p.age != null) changes[key] = null;
            continue;
          }
          if (val !== (p[key] ?? "")) changes[key] = val;
        }
        const customChanges = {};
        fields.forEach((f) => {
          const elx = m.body.querySelector(`[name="custom_${f.field_id}"]`);
          const val = elx?.value.trim() ?? "";
          const old = custom[f.field_id];
          if (val !== (Array.isArray(old) ? old.join("、") : (old ?? ""))) customChanges[f.field_id] = val;
        });
        if (Object.keys(customChanges).length) changes.custom = { ...custom, ...customChanges };
        if (!Object.keys(changes).length) { toast("没有需要保存的修改", "err"); return; }
        const a = await auditDialog({ title: `修改 ${p.name} 的个人档案`, note: "请说明修改原因；修改前后值会写入动态记录。" });
        if (!a) return;
        try {
          await api.patch(`/api/participants/${pid}`, { changes, ...a.audit });
          toast("个人档案已更新", "ok");
          m.close();
          await reload();
        } catch (err) { toast(errText(err), "err"); }
      };
    } catch (err) { toast(errText(err), "err"); }
  }

  await loadFields();
  await reload();
  return { title: "会议总览", crumb: "默认按省份分类 · 统计下钻 · 人员快速修改" };
}

function calcStats(items) {
  return {
    registered: items.length,
    confirmed: items.filter((x) => x.attendance_status === "confirmed").length,
    checked_in: items.filter((x) => x.checkin_status === "checked_in").length,
    actual_stayed: items.filter((x) => x.actual_stayed).length,
    pending_arrangement: items.filter((x) => x.pending_arrangement).length,
    coordination: items.filter((x) => x.needs_coordination).length,
  };
}

function groupOrgs(items) {
  const map = {};
  items.forEach((p) => {
    const key = p.org_name_snapshot || "未填写单位";
    map[key] = map[key] || { key, items: [] };
    map[key].items.push(p);
  });
  return Object.values(map).sort((a, b) => b.items.length - a.items.length || a.key.localeCompare(b.key, "zh"));
}

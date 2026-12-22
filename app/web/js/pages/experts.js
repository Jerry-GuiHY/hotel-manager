import { api, qs } from "../api.js";
import {
  esc, fmtTime, badge, toast, errText, openForm, openDrawer, openModal, auditDialog, field, collect,
  genderText, optionsHTML,
} from "../ui.js";
import { provinceOptions } from "../regions.js";

let cache = { orgs: [], fields: [] };

export async function mount(el, params = {}) {
  const [experts, orgs, fields] = await Promise.all([
    api.get("/api/experts"), api.get("/api/orgs"), api.get("/api/fields?scope=expert"),
  ]);
  cache = { orgs: orgs.items, fields: fields.items };
  const provinces = orgs.provinces || [];
  el.innerHTML = `
    <section class="card">
      <div class="toolbar">
        <input class="input search" id="q" placeholder="搜索姓名 / 手机 / 职称">
        <select class="select" id="prov">${optionsHTML(provinces, "", "全部省份")}</select>
        <select class="select" id="org">${optionsHTML(orgs.items.map((o) => ({ value: o.org_id, label: o.standard_name })), "", "全部单位")}</select>
        <span class="spacer"></span>
        <button class="btn" id="merge">合并与拆分</button>
        <button class="btn" id="dup">待核实身份</button>
        <button class="btn primary" id="new">＋ 新增专家</button>
      </div>
      <div class="bd tight" style="max-height:calc(100vh - 220px);overflow:auto">
        <table class="tbl"><thead><tr><th>姓名</th><th>性别</th><th>标准单位 / 部门</th><th>职称 / 职务</th><th>手机</th><th>省份</th><th>参会</th><th style="width:110px">操作</th></tr></thead>
          <tbody id="tb"></tbody></table>
      </div>
    </section>`;
  const draw = () => {
    const q = el.querySelector("#q").value.trim();
    const prov = el.querySelector("#prov").value;
    const org = el.querySelector("#org").value;
    const list = experts.items.filter((e) => (!prov || e.province === prov) && (!org || e.org_id === org) &&
      (!q || `${e.name}${e.phone || ""}${e.title || ""}${e.position || ""}`.includes(q)));
    el.querySelector("#tb").innerHTML = list.length ? list.map((e) => `
      <tr class="clickable" data-id="${esc(e.expert_id)}">
        <td><b>${esc(e.name)}</b></td><td>${genderText[e.gender] || "未知"}</td>
        <td>${esc(e.org_name || "—")}<div class="small muted">${esc(e.dept_name || "")}</div></td>
        <td>${esc(e.title || "—")}<div class="small muted">${esc(e.position || "")}</div></td>
        <td class="mono">${esc(e.phone || "—")}</td><td>${esc(e.province || "—")}</td>
        <td class="num">${e.participation_count}</td>
        <td><button class="btn sm" data-edit="1">查看</button></td></tr>`).join("")
      : `<tr><td colspan="8"><div class="empty"><div class="big">◎</div>没有匹配的专家</div></td></tr>`;
    el.querySelectorAll("tr[data-id]").forEach((tr) => { tr.onclick = () => openExpert(tr.dataset.id); });
  };
  el.querySelector("#q").oninput = draw;
  el.querySelector("#prov").onchange = draw;
  el.querySelector("#org").onchange = draw;
  draw();
  el.querySelector("#new").onclick = () => expertDialog(null, () => mount(el));
  el.querySelector("#merge").onclick = () => mergeDialog(() => mount(el));
  el.querySelector("#dup").onclick = () => duplicatesDialog(() => mount(el));
  if (params.query && params.query.get("merge")) mergeDialog(() => mount(el));
  return { title: "永久专家数据库", crumb: `${experts.items.length} 位有效专家 · 手机号仅辅助识别身份` };
}

function baseForm(e = {}) {
  const orgs = cache.orgs;
  const custom = cache.fields.filter((f) => f.is_active).map((f) => field(f.label, `custom.${f.key}`, {
    value: customValue(e.custom, f.field_id),
    options: f.options && f.options.length ? f.options.map((o) => ({ value: o.code ?? o.label, label: o.label })) : null,
  })).join("");
  return `${field("姓名", "name", { value: e.name || "", required: true })}
    <div class="form-row">
      ${field("性别", "gender", { value: e.gender || "unknown", options: Object.entries(genderText).map(([v, l]) => ({ value: v, label: l })) })}
      ${field("手机", "phone", { value: e.phone || "", hint: "仅作辅助识别，不单独用于合并人员" })}
    </div>
    <div class="form-row">
      ${field("标准单位", "org_id", { value: e.org_id || "", options: orgs.map((o) => ({ value: o.org_id, label: o.standard_name })), placeholder: "未登记" })}
      <label class="fld"><span>部门</span><select class="select" name="dept_id" data-desired="${esc(e.dept_id || "")}"><option value="">未指定</option></select></label>
    </div>
    <div class="form-row">
      ${field("省份", "province", { value: e.province || "", options: provinceOptions(e.province || "") })}
      ${field("职称", "title", { value: e.title || "" })}
    </div>
    <div class="form-row">
      ${field("职务", "position", { value: e.position || "" })}
      ${field("级别", "level", { value: e.level || "" })}
    </div>
    <div class="form-row">
      ${field("年龄", "age", { type: "number", value: e.age ?? "" })}
      ${field("年龄基准日期", "age_as_of", { type: "date", value: e.age_as_of || "" })}
    </div>
    ${field("备注", "note", { type: "textarea", value: e.note || "" })}
    ${custom ? `<div class="section-title">自定义字段</div>${custom}` : ""}`;
}

const customValue = (custom, fieldId) => {
  const v = (custom || {})[fieldId];
  if (v == null) return "";
  return Array.isArray(v) ? v.join("、") : String(v);
};

async function fillDepts(root) {
  const orgSel = root.querySelector('[name="org_id"]');
  const deptSel = root.querySelector('[name="dept_id"]');
  if (!orgSel || !deptSel) return;
  const load = async () => {
    const id = orgSel.value;
    const desired = deptSel.dataset.desired || "";
    if (!id) { deptSel.innerHTML = `<option value="">未指定</option>`; return; }
    try {
      const d = await api.get(`/api/orgs/${id}`);
      deptSel.innerHTML = optionsHTML(d.depts.filter((x) => x.is_active).map((x) => ({ value: x.dept_id, label: x.name })),
        desired, "未指定");
      deptSel.dataset.desired = "";
    } catch { deptSel.innerHTML = `<option value="">未指定</option>`; }
  };
  orgSel.onchange = load;
  await load();
  // 选定单位后自动带出省份，减少手工填写
  const provSel = root.querySelector('[name="province"]');
  const applyProvince = () => {
    const o = cache.orgs.find((x) => x.org_id === orgSel.value);
    if (o && o.province && provSel && !provSel.value) provSel.value = o.province;
  };
  const loadAndFill = orgSel.onchange;
  orgSel.onchange = async () => { await loadAndFill(); applyProvince(); };
  applyProvince();
}

async function payloadFrom(data) {
  const p = {
    name: data.name.trim(), gender: data.gender, phone: data.phone.trim() || null,
    phone_alt: data.phone_alt || null, org_id: data.org_id || null, dept_id: data.dept_id || null,
    province: data.province.trim() || null, position: data.position.trim() || null,
    title: data.title.trim() || null, level: data.level.trim() || null,
    age: data.age === "" ? null : data.age, age_as_of: data.age_as_of || null,
    note: data.note.trim() || null,
  };
  const custom = {};
  cache.fields.filter((f) => f.is_active).forEach((f) => {
    const v = data[`custom.${f.key}`];
    if (v !== undefined && v !== "") custom[f.field_id] = v;
  });
  if (Object.keys(custom).length) p.custom = custom;
  return p;
}

async function expertDialog(expert, after) {
  const isEdit = !!expert;
  const m = openForm({
    title: isEdit ? `编辑专家：${expert.name}` : "新增专家",
    note: isEdit ? "修改会记录字段前后值与变更说明。" : "手机号、姓名、单位、部门共同参与身份匹配；仅手机号相同不会自动合并。",
    wide: true,
    html: baseForm(expert || {}),
    onSubmit: async (data) => {
      if (!data.name.trim()) throw new Error("姓名不能为空");
      const p = await payloadFrom(data);
      if (isEdit) {
        const a = await auditDialog({ title: `修改专家档案：${expert.name}` });
        if (!a) throw new Error("已取消");
        await api.patch(`/api/experts/${expert.expert_id}`, { ...p, ...a.audit });
        toast("专家档案已更新", "ok");
      } else {
        await api.post("/api/experts", p);
        toast("专家已加入永久库", "ok");
      }
      if (after) after();
    },
  });
  await fillDepts(m.body);
}

async function openExpert(id) {
  const e = await api.get(`/api/experts/${id}`);
  const drawer = openDrawer({
    title: e.name,
    subtitle: `${e.org_name || "未登记单位"} · ${e.dept_name || ""}`,
    html: `<dl class="kv">
      <dt>内部 ID</dt><dd class="mono">${esc(e.expert_id)}</dd>
      <dt>性别 / 年龄</dt><dd>${genderText[e.gender] || "未知"} · ${e.age ?? "—"}</dd>
      <dt>手机</dt><dd class="mono">${esc(e.phone || "—")}</dd>
      <dt>职称 / 职务</dt><dd>${esc(e.title || "—")} / ${esc(e.position || "—")}</dd>
      <dt>省份 / 级别</dt><dd>${esc(e.province || "—")} / ${esc(e.level || "—")}</dd>
      <dt>备注</dt><dd>${esc(e.note || "—")}</dd>
    </dl>
    ${e.custom_fields.length ? `<div class="section-title">自定义字段</div><dl class="kv">${e.custom_fields.map((c) => `<dt>${esc(c.label)}</dt><dd>${esc(c.value)}</dd>`).join("")}</dl>` : ""}
    <div class="section-title">参会历史（${e.history.length}）</div>
    ${e.history.length ? `<table class="tbl"><thead><tr><th>会议</th><th>会期</th><th>状态</th></tr></thead><tbody>
      ${e.history.map((h) => `<tr><td>${esc(h.conference_name)}</td><td>${esc(h.start_date || "—")}</td><td>${h.status === "archived" ? badge("已归档", "gray") : badge("进行中", "green")}</td></tr>`).join("")}
    </tbody></table>` : `<div class="empty">尚未加入任何会议</div>`}`,
    actions: `<button class="btn" id="close">关闭</button><button class="btn danger" id="off">停用档案</button><button class="btn primary" id="edit">编辑</button>`,
  });
  drawer.foot.querySelector("#close").onclick = drawer.close;
  drawer.foot.querySelector("#edit").onclick = async () => {
    drawer.close();
    expertDialog(e, () => mount(document.querySelector("#content")));
  };
  drawer.foot.querySelector("#off").onclick = async () => {
    const a = await auditDialog({ title: `停用专家：${e.name}`, note: "停用仅影响后续使用，历史会议与事件保留。" });
    if (!a) return;
    try {
      await api.post(`/api/experts/${e.expert_id}/deactivate`, a.audit);
      toast("专家档案已停用", "ok");
      drawer.close();
      mount(document.querySelector("#content"));
    } catch (err) { toast(errText(err), "err"); }
  };
}

async function mergeDialog(after) {
  const [{ items: experts }, { items: merges }] = await Promise.all([
    api.get("/api/experts"), api.get("/api/experts/merges/list?active_only=false"),
  ]);
  const m = openModal({
    title: "专家合并与拆分",
    wide: true,
    html: `<div class="alert blue" style="margin-bottom:10px">合并前会自动创建数据库与附件恢复点；来源档案停用但不删除，参会记录与事件引用会一并迁移。错误合并可随时拆分恢复。</div>
      <div class="section-title">新建合并</div>
      <div class="form-row">
        <label class="fld"><span>来源档案（并入后停用）</span><select class="select" id="src"><option value="">选择来源</option>
          ${experts.filter((e) => e.is_active).map((e) => `<option value="${esc(e.expert_id)}">${esc(e.name)} · ${esc(e.org_name || "未登记")} · ${esc(e.phone || "")}</option>`).join("")}</select></label>
        <label class="fld"><span>目标档案（保留）</span><select class="select" id="tgt"><option value="">选择目标</option>
          ${experts.filter((e) => e.is_active).map((e) => `<option value="${esc(e.expert_id)}">${esc(e.name)} · ${esc(e.org_name || "未登记")} · ${esc(e.phone || "")}</option>`).join("")}</select></label>
      </div>
      <div class="flex" style="margin:8px 0"><button class="btn sm" id="preview">预览双方档案与冲突</button></div>
      <div id="preview-box"></div>
      <div class="section-title">合并记录</div>
      ${merges.length ? `<table class="tbl"><thead><tr><th>来源</th><th>目标</th><th>状态</th><th>迁移人数</th><th>时间</th><th>操作</th></tr></thead><tbody>
        ${merges.map((x) => `<tr><td>${esc(x.source_name)}</td><td>${esc(x.master_name)}</td>
          <td>${badge(x.status === "active" ? "已合并" : "已拆分", x.status === "active" ? "amber" : "gray")}</td>
          <td class="num">${x.moves}</td><td class="small muted">${fmtTime(x.created_at)}</td>
          <td>${x.status === "active" ? `<button class="btn sm" data-split="${esc(x.merge_id)}">拆分纠正</button>` : "—"}</td></tr>`).join("")}
      </tbody></table>` : '<div class="empty">暂无合并记录</div>'}`,
    footer: `<button class="btn" data-no>关闭</button>`,
  });
  m.foot.querySelector("[data-no]").onclick = m.close;
  let preview = null;
  m.body.querySelector("#preview").onclick = async () => {
    const source_id = m.body.querySelector("#src").value;
    const target_id = m.body.querySelector("#tgt").value;
    if (!source_id || !target_id) { toast("请选择来源与目标档案", "err"); return; }
    try {
      preview = await api.get(`/api/experts/merge-preview${qs({ source_id, target_id })}`);
      m.body.querySelector("#preview-box").innerHTML = `<div class="diff"><div class="h"><b>合并预览</b><span class="muted">事件引用 ${preview.event_count} 条</span></div>
        <div style="padding:10px 12px" class="grid-2">
          <div><div class="small muted">来源（将停用）</div><b>${esc(preview.source.name)}</b><div class="small">${esc(preview.source.phone || "无手机")} · ${esc(preview.source.org_name || "未登记单位")} · ${esc(preview.source.title || "")}</div></div>
          <div><div class="small muted">目标（保留）</div><b>${esc(preview.target.name)}</b><div class="small">${esc(preview.target.phone || "无手机")} · ${esc(preview.target.org_name || "未登记单位")} · ${esc(preview.target.title || "")}</div></div>
        </div>
        <div style="padding:0 12px 10px" class="small">来源参会记录 ${preview.source_participants.length} 条；同会议冲突 ${preview.conflicts.length} 条${preview.conflicts.length ? "（冲突记录将保留并标记待人工核实）" : ""}。</div></div>
        <div class="flex"><button class="btn primary" id="do-merge">确认合并（需填写原因）</button></div>`;
      m.body.querySelector("#do-merge").onclick = async () => {
        const a = await auditDialog({ title: `合并专家：${preview.source.name} → ${preview.target.name}`, note: "请填写合并原因、提出人与具体事件；合并后来源档案停用但历史保留。" });
        if (!a) return;
        try {
          const res = await api.post("/api/experts/merge", { source_id, target_id, ...a.audit });
          toast(`合并完成，迁移 ${res.moved} 条参会记录，冲突 ${res.conflicts} 条`, "ok");
          m.close();
          after();
        } catch (err) { toast(errText(err), "err"); }
      };
    } catch (err) { toast(errText(err), "err"); }
  };
  m.body.querySelectorAll("[data-split]").forEach((b) => {
    b.onclick = async () => {
      const a = await auditDialog({ title: "拆分纠正错误合并", note: "拆分后来源档案恢复独立，迁移的参会记录与引用会重新关联，操作本身同样留痕。" });
      if (!a) return;
      try {
        const res = await api.post(`/api/experts/merges/${b.dataset.split}/split`, { ...a.audit });
        toast(`已拆分，恢复 ${res.moved_back} 条参会记录`, "ok");
        m.close();
        after();
      } catch (err) { toast(errText(err), "err"); }
    };
  });
}

async function duplicatesDialog(after) {
  const { groups } = await api.get("/api/experts/duplicates");
  const m = openModal({
    title: `待核实身份（${groups.length} 组）`,
    wide: true,
    html: groups.length ? `<div class="alert blue" style="margin-bottom:12px">系统只提示可能重复，不自动合并。请逐对确认；结论会保存，后续导入不再重复提示。</div>
      ${groups.map((g, i) => `<div class="diff"><div class="h"><b>${esc(g.reason)}</b><span class="muted">${esc(g.key)}</span></div>
        <div style="padding:10px 12px">${g.experts.map((x) => `<div class="attach"><div class="nm"><b>${esc(x.name)}</b>
          <span class="small muted">${esc(x.phone || "无手机")} · ${esc(x.title || "")} · ${esc(x.province || "")}</span></div>
          <span class="mono small">${esc(x.expert_id.slice(0, 8))}</span></div>`).join("")}
          <div class="flex wrap" style="margin-top:6px">${g.pairs.map(([a, b], j) => `
            <span class="small">第 ${j + 1} 对：</span>
            <button class="btn sm" data-pair="${a}|${b}|same">同一人</button>
            <button class="btn sm" data-pair="${a}|${b}|different">不是同一人</button>`).join("")}</div>
        </div></div>`).join("")}` : `<div class="empty"><div class="big">✓</div>当前没有待核实的身份疑点</div>`,
    footer: `<button class="btn" data-no>关闭</button>`,
  });
  m.foot.querySelector("[data-no]").onclick = m.close;
  m.body.querySelectorAll("[data-pair]").forEach((b) => {
    b.onclick = async () => {
      const [a, bb, decision] = b.dataset.pair.split("|");
      const a2 = await auditDialog({
        title: decision === "same" ? "确认同一人" : "确认不是同一人",
        note: decision === "same" ? "确认同一人后，两条档案仍保留各自历史，后续可在 P2 执行合并。" : "确认不同人后，该组合不再提示。",
      });
      if (!a2) return;
      try {
        await api.post("/api/experts/identity-pair", { a_expert_id: a, b_expert_id: bb, decision, ...a2.audit });
        toast("核实结论已保存", "ok");
        m.close();
        duplicatesDialog(after);
      } catch (err) { toast(errText(err), "err"); }
    };
  });
}


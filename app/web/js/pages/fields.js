import { api, qs } from "../api.js";
import { esc, badge, toast, errText, openForm, auditDialog, field, optionsHTML, confirmBox } from "../ui.js";
import { fieldFormHTML, parseFieldPayload, editFieldDialog } from "./conferences.js";
import { pageConference } from "../session.js";

const SCOPES = [
  { value: "expert", label: "专家库字段" },
  { value: "participant", label: "会议人员字段" },
  { value: "conference", label: "会议专属字段" },
  { value: "org", label: "单位字段" },
];
const scopeText = (v) => SCOPES.find((s) => s.value === v)?.label || v;

export async function mount(el, params) {
  const [confs, provinces] = await Promise.all([api.get("/api/conferences"), api.get("/api/orgs")]);
  const confId = pageConference(params) || confs.items[0]?.conference_id || "";
  el.innerHTML = `
    <section class="card">
      <div class="tabs" id="view-tabs">
        <button class="tab active" data-view="fields">字段设置</button>
        <button class="tab" data-view="statuses">会议状态配置</button>
      </div>
      <div id="fields-view">
        <div class="tabs" id="tabs">
          ${SCOPES.map((s, i) => `<button class="${i === 0 ? "active" : ""}" data-scope="${s.value}">${s.label}</button>`).join("")}
        </div>
        <div class="toolbar">
          <select class="select" id="conf" style="display:none">${optionsHTML(confs.items.map((c) => ({ value: c.conference_id, label: c.name })), confId, "选择会议")}</select>
          <span class="small muted" id="tip">内置字段已锁定，自定义字段可按会议复制。</span>
          <span class="spacer"></span>
          <button class="btn primary" id="new">＋ 新建字段</button>
        </div>
        <div class="bd tight" style="max-height:calc(100vh - 330px);overflow:auto">
          <table class="tbl"><thead><tr><th>标签</th><th>键</th><th>类型</th><th>必填</th><th>选项</th><th>排序</th><th>锁定</th><th>状态</th><th style="width:150px">操作</th></tr></thead>
            <tbody id="tb"></tbody></table>
        </div>
      </div>
      <div id="status-view" style="display:none"></div>
    </section>`;
  let scope = "expert";
  let current = [];
  const load = async () => {
    const cid = el.querySelector("#conf").value;
    if (scope === "conference" && !cid) { current = []; draw(); return; }
    const res = await api.get(`/api/fields${qs({
      scope: scope === "conference" ? "participant" : scope,
      conference_id: scope === "conference" ? cid : "",
      conference_only: scope === "conference" ? true : "",
    })}`);
    current = res.items;
    draw();
  };
  const draw = () => {
    el.querySelector("#tb").innerHTML = current.length ? current.map((f) => `
      <tr>
        <td><b>${esc(f.label)}</b>${f.is_locked ? ` ${badge("内置", "blue")}` : ""}</td>
        <td class="mono">${esc(f.key)}</td><td>${esc(f.data_type)}</td><td>${f.required ? "是" : "否"}</td>
        <td class="small">${(f.options || []).map((o) => esc(o.label)).join("、") || "—"}</td>
        <td class="num">${f.order_index}</td><td>${f.is_locked ? "是" : "否"}</td>
        <td>${f.is_active ? badge("启用", "green") : badge("停用", "gray")}</td>
        <td><button class="btn sm" data-edit="${esc(f.field_id)}">编辑</button>
          ${f.is_active && !f.is_locked ? `<button class="btn sm danger" data-off="${esc(f.field_id)}">停用</button>` : ""}</td>
      </tr>`).join("") : `<tr><td colspan="9"><div class="empty">${scope === "conference" ? "请选择会议，或该会议尚无专属字段" : "暂无字段定义"}</div></td></tr>`;
    el.querySelectorAll("[data-edit]").forEach((b) => {
      b.onclick = () => editFieldDialog(current.find((x) => x.field_id === b.dataset.edit), () => mount(el));
    });
    el.querySelectorAll("[data-off]").forEach((b) => {
      b.onclick = async () => {
        const f = current.find((x) => x.field_id === b.dataset.off);
        const a = await auditDialog({ title: `停用字段：${f.label}`, note: "停用后新记录不再显示该字段，已有字段值仍保留。" });
        if (!a) return;
        try {
          await api.post(`/api/fields/${f.field_id}/deactivate`, a.audit);
          toast("字段已停用", "ok");
          load();
        } catch (err) { toast(errText(err), "err"); }
      };
    });
  };
  el.querySelectorAll("#tabs button").forEach((b) => {
    b.onclick = () => {
      el.querySelectorAll("#tabs button").forEach((x) => x.classList.toggle("active", x === b));
      scope = b.dataset.scope;
      el.querySelector("#conf").style.display = scope === "conference" ? "" : "none";
      load();
    };
  });
  el.querySelector("#conf").onchange = load;
  el.querySelector("#new").onclick = () => newField({ scope, conferenceId: el.querySelector("#conf").value, confs: confs.items }, () => mount(el, params));
  el.querySelectorAll("#view-tabs button").forEach((b) => {
    b.onclick = () => {
      el.querySelectorAll("#view-tabs button").forEach((x) => x.classList.toggle("active", x === b));
      const isFields = b.dataset.view === "fields";
      el.querySelector("#fields-view").style.display = isFields ? "" : "none";
      el.querySelector("#status-view").style.display = isFields ? "none" : "";
      if (!isFields) drawStatuses(el.querySelector("#status-view"), el.querySelector("#conf").value || confId);
    };
  });
  load();
  return { title: "字段设置", crumb: "内置字段锁定 · 自定义字段与会议状态按会议管理" };
}

async function drawStatuses(panel, conferenceId) {
  const data = await api.get(`/api/conferences/${conferenceId}/statuses`);
  const dims = data.dimensions || {};
  const list = data.items || [];
  const byDim = new Map();
  list.forEach((s) => {
    if (!byDim.has(s.dimension)) byDim.set(s.dimension, []);
    byDim.get(s.dimension).push(s);
  });
  panel.innerHTML = `<div class="toolbar"><span class="small muted">状态名称可自定义；每个状态必须绑定明确的业务语义，避免统计口径漂移。</span>
      <span class="spacer"></span><button class="btn primary" id="new-status">＋ 新增状态</button></div>
    <div class="bd" id="st-body"></div>`;
  panel.querySelector("#st-body").innerHTML = [...byDim.entries()].map(([key, items]) => `<div class="section-title">${esc(dims[key] || key)}</div>
    <table class="tbl"><thead><tr><th>名称</th><th>编码</th><th>业务语义</th><th>说明</th><th>排序</th><th>状态</th><th></th></tr></thead><tbody>
    ${items.map((s) => `<tr><td><b>${esc(s.label)}</b></td><td class="mono">${esc(s.code)}</td><td class="small">${esc(s.semantic)}</td>
      <td class="small">${esc(s.description || "—")}</td><td>${s.order_index}</td><td>${s.is_active ? badge("启用", "green") : badge("停用", "gray")}</td>
      <td><button class="btn sm" data-st="${esc(s.status_id)}">编辑</button></td></tr>`).join("")}</tbody></table>`).join("");
  panel.querySelectorAll("[data-st]").forEach((b) => {
    b.onclick = () => {
      const s = list.find((x) => x.status_id === b.dataset.st);
      const m = openForm({
        title: `编辑状态 · ${s.label}`,
        html: `${field("名称", "label", { value: s.label, required: true })}
          ${field("说明", "description", { type: "textarea", rows: 2, value: s.description || "" })}
          ${field("排序", "order_index", { type: "number", value: s.order_index })}`,
        onSubmit: async (d) => {
          const a = await auditDialog({ title: `修改状态：${s.label}` });
          if (!a) throw new Error("已取消");
          await api.patch(`/api/statuses/${s.status_id}`, { ...d, ...a.audit });
          toast("状态已更新", "ok");
          drawStatuses(panel, conferenceId);
        },
      });
    };
  });
  panel.querySelector("#new-status").onclick = () => {
    const semantics = data.semantics || {};
    const dimOptions = Object.entries(dims).map(([v, l]) => ({ value: v, label: l }));
    const m = openForm({
      title: "新增会议状态", wide: true,
      html: `<div class="grid c2">${field("维度", "dimension", { options: dimOptions, value: dimOptions[0]?.value })}
        ${field("业务语义", "semantic", { options: semantics[dimOptions[0]?.value] || [] })}</div>
        <div class="grid c2">${field("名称", "label", { required: true })}${field("编码", "code", { required: true, placeholder: "小写字母开头，如 vip_room" })}</div>
        ${field("说明", "description", { type: "textarea", rows: 2 })}
        ${field("排序", "order_index", { type: "number", value: 100 })}`,
      onSubmit: async (d) => {
        const a = await auditDialog({ title: "新增自定义状态" });
        if (!a) throw new Error("已取消");
        await api.post(`/api/conferences/${conferenceId}/statuses`, { ...d, ...a.audit });
        toast("状态已新增", "ok");
        drawStatuses(panel, conferenceId);
      },
    });
    const dim = m.body.querySelector('[name="dimension"]');
    dim.onchange = () => {
      const sel = m.body.querySelector('[name="semantic"]');
      sel.innerHTML = (semantics[dim.value] || []).map((x) => `<option value="${esc(x.value)}">${esc(x.label)}</option>`).join("");
    };
  };
}

function newField({ scope, conferenceId, confs }, after) {
  const m = openForm({
    title: "新建字段",
    note: "字段键在同一作用域内唯一；内置字段不可删除。",
    wide: true,
    html: `${field("作用域", "scope", { value: scope, options: SCOPES })}
      <div id="conf-wrap" style="display:${scope === "conference" ? "" : "none"}">
        ${field("所属会议", "conference_id", { value: conferenceId, options: confs.map((c) => ({ value: c.conference_id, label: c.name })) })}
      </div>
      ${fieldFormHTML({ data_type: "text", order_index: 100 })}`,
    onSubmit: async (data) => {
      if (!data.key.trim() || !data.label.trim()) throw new Error("标签与键不能为空");
      if (data.scope === "conference" && !data.conference_id) throw new Error("请选择所属会议");
      const a = await auditDialog({ title: "新建字段" });
      if (!a) throw new Error("已取消");
      await api.post("/api/fields", { ...parseFieldPayload(data, data.scope, data.conference_id), ...a.audit });
      toast("字段已创建", "ok");
      if (after) after();
    },
  });
  const scopeSel = m.body.querySelector('[name="scope"]');
  if (scopeSel) scopeSel.onchange = () => {
    m.body.querySelector("#conf-wrap").style.display = scopeSel.value === "conference" ? "" : "none";
  };
}

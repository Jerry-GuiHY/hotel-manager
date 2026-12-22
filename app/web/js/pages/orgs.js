import { api } from "../api.js";
import {
  esc, badge, toast, errText, openForm, openDrawer, auditDialog, confirmBox, field, optionsHTML,
} from "../ui.js";
import { provinceOptions } from "../regions.js";

export async function mount(el) {
  const { items, provinces } = await api.get("/api/orgs");
  el.innerHTML = `
    <section class="card">
      <div class="toolbar">
        <input class="input search" id="q" placeholder="搜索标准名称 / 别名">
        <select class="select" id="prov">${optionsHTML(provinces, "", "全部省份")}</select>
        <span class="spacer"></span>
        <button class="btn primary" id="new">＋ 新增单位</button>
      </div>
      <div class="bd tight" style="max-height:calc(100vh - 220px);overflow:auto">
        <table class="tbl"><thead><tr><th>标准名称</th><th>省份</th><th>城市</th><th>部门</th><th>专家</th><th>类型</th><th style="width:90px">操作</th></tr></thead>
          <tbody id="tb"></tbody></table>
      </div>
    </section>`;
  const draw = () => {
    const q = el.querySelector("#q").value.trim();
    const prov = el.querySelector("#prov").value;
    const list = items.filter((o) => (!prov || o.province === prov) &&
      (!q || `${o.standard_name}${o.city || ""}`.includes(q)));
    el.querySelector("#tb").innerHTML = list.length ? list.map((o) => `
      <tr class="clickable" data-id="${esc(o.org_id)}">
        <td><b>${esc(o.standard_name)}</b></td><td>${esc(o.province || "—")}</td><td>${esc(o.city || "—")}</td>
        <td class="num">${o.dept_count}</td><td class="num">${o.expert_count}</td><td class="small">${esc(o.org_type || "—")}</td>
        <td><button class="btn sm" data-open="1">查看</button></td></tr>`).join("")
      : `<tr><td colspan="7"><div class="empty"><div class="big">⌂</div>没有匹配的单位</div></td></tr>`;
    el.querySelectorAll("tr[data-id]").forEach((tr) => { tr.onclick = () => openOrg(tr.dataset.id, () => mount(el)); });
  };
  el.querySelector("#q").oninput = draw;
  el.querySelector("#prov").onchange = draw;
  draw();
  el.querySelector("#new").onclick = () => orgDialog(null, () => mount(el));
  return { title: "永久单位数据库", crumb: `${items.length} 个标准单位 · 别名统一归并` };
}

function orgForm(o = {}) {
  return `${field("标准名称", "standard_name", { value: o.standard_name || "", required: true, placeholder: "以官方全称为准" })}
    <div class="form-row">${field("省份", "province", { value: o.province || "", options: provinceOptions(o.province || "") })}${field("城市", "city", { value: o.city || "" })}</div>
    <div class="form-row">${field("单位类型", "org_type", { value: o.org_type || "", placeholder: "高校 / 科研院所 / 协会" })}
    ${field("联系电话", "phone", { value: o.phone || "" })}</div>
    ${field("联系人", "contact", { value: o.contact || "" })}
    ${field("备注", "note", { type: "textarea", value: o.note || "" })}`;
}

function orgDialog(org, after) {
  const isEdit = !!org;
  openForm({
    title: isEdit ? `编辑单位：${org.standard_name}` : "新增单位",
    note: "标准名称是归并的唯一依据；别名用于识别回执中的不同写法。",
    html: orgForm(org || {}),
    onSubmit: async (data) => {
      if (!data.standard_name.trim()) throw new Error("标准名称不能为空");
      if (isEdit) {
        const a = await auditDialog({ title: "修改单位信息" });
        if (!a) throw new Error("已取消");
        await api.patch(`/api/orgs/${org.org_id}`, { ...data, ...a.audit });
        toast("单位信息已更新", "ok");
      } else {
        await api.post("/api/orgs", data);
        toast("单位已建立", "ok");
      }
      if (after) after();
    },
  });
}

async function openOrg(id, after) {
  const o = await api.get(`/api/orgs/${id}`);
  const drawer = openDrawer({
    title: o.standard_name,
    subtitle: `${o.province || ""} ${o.city || ""} · ${o.expert_count} 位专家`,
    html: `<dl class="kv">
      <dt>单位类型</dt><dd>${esc(o.org_type || "—")}</dd>
      <dt>联系人</dt><dd>${esc(o.contact || "—")} ${esc(o.phone || "")}</dd>
      <dt>备注</dt><dd>${esc(o.note || "—")}</dd>
    </dl>
    <div class="section-title">别名（${o.aliases.length}）</div>
    <div class="flex wrap" style="margin-bottom:8px">${o.aliases.length ? o.aliases.map((a) => `<span class="tag">${esc(a.alias)}</span>`).join("") : `<span class="muted small">暂无别名</span>`}</div>
    <button class="btn sm" id="add-alias">＋ 登记别名</button>
    <div class="section-title">部门（${o.depts.length}）</div>
    <table class="tbl"><thead><tr><th>部门</th><th>别名</th><th>状态</th><th>操作</th></tr></thead><tbody>
      ${o.depts.length ? o.depts.map((d) => `<tr><td>${esc(d.name)}</td><td class="small">${d.aliases.join("、") || "—"}</td>
        <td>${d.is_active ? badge("启用", "green") : badge("停用", "gray")}</td>
        <td><button class="btn sm" data-dept="${esc(d.dept_id)}">编辑</button></td></tr>`).join("") : `<tr><td colspan="4" class="muted">暂无部门</td></tr>`}
    </tbody></table>
    <button class="btn sm" id="add-dept" style="margin-top:8px">＋ 新增部门</button>`,
    actions: `<button class="btn" id="close">关闭</button><button class="btn primary" id="edit">编辑单位</button>`,
  });
  drawer.foot.querySelector("#close").onclick = drawer.close;
  drawer.foot.querySelector("#edit").onclick = () => { drawer.close(); orgDialog(o, after); };
  drawer.body.querySelector("#add-alias").onclick = async () => {
    const m = openForm({
      title: "登记单位别名",
      note: "别名会参与回执识别；若与其他单位冲突，系统会要求人工确认。",
      html: field("别名", "alias", { required: true, placeholder: "如：扬大" }),
      onSubmit: async (data) => {
        const a = await auditDialog({ title: "登记单位别名" });
        if (!a) throw new Error("已取消");
        let res = await api.post(`/api/orgs/${id}/aliases`, { ...data, ...a.audit });
        if (res.conflict && res.conflict.length) {
          const ok = await confirmBox({
            title: "别名与其他单位冲突",
            message: `以下单位已登记相同别名：${res.conflict.map((c) => esc(c.standard_name)).join("、")}。仍要为当前单位登记吗？`,
            okText: "仍然登记",
          });
          if (!ok) throw new Error("已取消");
          res = await api.post(`/api/orgs/${id}/aliases`, { ...data, confirm: true, ...a.audit });
        }
        toast("别名已登记", "ok");
        drawer.close();
        if (after) after();
      },
    });
  };
  drawer.body.querySelector("#add-dept").onclick = () => deptDialog(id, null, () => { drawer.close(); if (after) after(); });
  drawer.body.querySelectorAll("[data-dept]").forEach((b) => {
    b.onclick = () => {
      const d = o.depts.find((x) => x.dept_id === b.dataset.dept);
      deptDialog(id, d, () => { drawer.close(); if (after) after(); });
    };
  });
}

function deptDialog(orgId, dept, after) {
  const isEdit = !!dept;
  openForm({
    title: isEdit ? `编辑部门：${dept.name}` : "新增部门",
    html: `${field("部门名称", "name", { value: dept?.name || "", required: true })}
      ${field("别名（每行一个）", "aliases_text", { type: "textarea", value: (dept?.aliases || []).join("\n") })}`,
    onSubmit: async (data) => {
      const aliases = data.aliases_text.split("\n").map((x) => x.trim()).filter(Boolean);
      if (isEdit) {
        const a = await auditDialog({ title: "修改部门" });
        if (!a) throw new Error("已取消");
        await api.patch(`/api/depts/${dept.dept_id}`, { name: data.name, aliases, ...a.audit });
      } else {
        await api.post(`/api/orgs/${orgId}/depts`, { name: data.name, aliases });
      }
      toast("部门已保存", "ok");
      if (after) after();
    },
  });
}

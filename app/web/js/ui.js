import { ApiError } from "./api.js";

export const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));

export const fmtTime = (iso) => {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
};
export const fmtDay = (v) => (v ? String(v).slice(0, 10) : "—");
export const fmtSize = (n) => {
  if (n == null) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
};

const toastBox = () => {
  let box = document.querySelector(".toasts");
  if (!box) {
    box = document.createElement("div");
    box.className = "toasts";
    document.body.appendChild(box);
  }
  return box;
};

export function toast(message, type = "") {
  const item = document.createElement("div");
  item.className = `toast ${type}`;
  item.textContent = message;
  toastBox().appendChild(item);
  setTimeout(() => { item.style.opacity = "0"; item.style.transition = "opacity .3s"; }, 3200);
  setTimeout(() => item.remove(), 3600);
}

export function errText(err) {
  if (err instanceof ApiError) return err.message || "操作失败";
  return err?.message || String(err);
}

export function openModal({ title = "", html = "", footer = "", wide = false, onClose = null } = {}) {
  const wrap = document.createElement("div");
  wrap.className = "overlay";
  wrap.innerHTML = `<div class="modal ${wide ? "wide" : ""}" role="dialog" aria-modal="true">
      <div class="mh"><h3>${esc(title)}</h3><button class="x" aria-label="关闭">×</button></div>
      <div class="mb"></div><div class="mf"></div></div>`;
  const modal = wrap.querySelector(".modal");
  modal.querySelector(".mb").innerHTML = html;
  modal.querySelector(".mf").innerHTML = footer;
  const close = () => { wrap.remove(); if (onClose) onClose(); };
  modal.querySelector(".x").onclick = close;
  wrap.addEventListener("mousedown", (e) => { if (e.target === wrap) close(); });
  document.body.appendChild(wrap);
  return { root: wrap, modal, body: modal.querySelector(".mb"), foot: modal.querySelector(".mf"), close };
}

export function openDrawer({ title = "", subtitle = "", html = "", actions = "" } = {}) {
  const wrap = document.createElement("div");
  wrap.className = "drawer-wrap";
  wrap.innerHTML = `<aside class="drawer">
      <div class="mh"><div><h3 style="margin:0;font-size:16px">${esc(title)}</h3>
      <div class="small muted">${esc(subtitle)}</div></div><button class="x btn sm ghost" style="margin-left:auto">关闭</button></div>
      <div class="mb"></div><div class="mf"></div></aside>`;
  const drawer = wrap.querySelector(".drawer");
  drawer.querySelector(".mb").innerHTML = html;
  drawer.querySelector(".mf").innerHTML = actions;
  const close = () => wrap.remove();
  drawer.querySelector(".x").onclick = close;
  wrap.addEventListener("mousedown", (e) => { if (e.target === wrap) close(); });
  document.body.appendChild(wrap);
  return { root: wrap, body: drawer.querySelector(".mb"), foot: drawer.querySelector(".mf"), close };
}

export function confirmBox({ title = "请确认", message = "", okText = "确认", danger = false } = {}) {
  return new Promise((resolve) => {
    const m = openModal({
      title,
      html: `<div style="font-size:14px;line-height:1.8">${message}</div>`,
      footer: `<button class="btn" data-no>取消</button><button class="btn ${danger ? "danger" : "primary"}" data-yes>${esc(okText)}</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = () => { m.close(); resolve(false); };
    m.foot.querySelector("[data-yes]").onclick = () => { m.close(); resolve(true); };
  });
}

const REASONS = ["信息更正", "补充信息", "纠正错误", "领导或组织要求", "数据迁移", "其他"];

export function auditDialog({ title = "填写变更说明", note = "", requireFile = false } = {}) {
  return new Promise((resolve) => {
    const m = openModal({
      title,
      html: `${note ? `<div class="alert blue" style="margin-bottom:14px">${esc(note)}</div>` : ""}
        <div class="form-row">
          <label class="fld"><span>为什么修改<b>*</b></span>
            <select class="select" name="reason_type">${REASONS.map((r) => `<option>${r}</option>`).join("")}</select></label>
          <label class="fld"><span>谁提出或要求修改<b>*</b></span>
            <input class="input" name="requested_by" placeholder="姓名 / 部门 / 本人"></label>
        </div>
        <label class="fld"><span>信息来源<b>*</b></span>
          <input class="input" name="source_type" placeholder="如：邮件、电话、回执、现场记录"></label>
        <label class="fld"><span>具体发生了什么<b>*</b></span>
          <textarea name="description" placeholder="一句话说明本次变更内容，将作为事件标题"></textarea></label>
        <label class="fld"><span>补充说明（可选）</span>
          <textarea name="reason_text" placeholder="可选，展开说明本次修改的来龙去脉"></textarea></label>
        ${requireFile ? `<label class="fld"><span>证据附件（可选，单个不超过 30MB）</span><input class="input" type="file" name="evidence"></label>` : ""}
        <div class="hint">以上信息与字段前后值会一并写入动态中心，提交后不可修改。</div>`,
      footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>确认提交</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = () => { m.close(); resolve(null); };
    m.foot.querySelector("[data-ok]").onclick = () => {
      const data = collect(m.body);
      const missing = [["requested_by", "谁提出或要求修改"], ["source_type", "信息来源"], ["description", "具体发生了什么"]]
        .filter(([k]) => !String(data[k] || "").trim()).map(([, label]) => label);
      if (missing.length) { toast(`请填写：${missing.join("、")}`, "err"); return; }
      const file = m.body.querySelector('input[name="evidence"]')?.files?.[0] || null;
      delete data.evidence;
      m.close();
      resolve({ audit: data, file });
    };
  });
}

export function openForm({ title, html, okText = "保存", wide = false, onSubmit, note = "" }) {
  const m = openModal({
    title,
    html: `${note ? `<div class="alert blue" style="margin-bottom:14px">${esc(note)}</div>` : ""}${html}`,
    footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>${esc(okText)}</button>`,
    wide,
  });
  m.foot.querySelector("[data-no]").onclick = m.close;
  const okBtn = m.foot.querySelector("[data-ok]");
  okBtn.onclick = async () => {
    okBtn.disabled = true;
    try {
      await onSubmit(collect(m.body), m);
      m.close();
    } catch (err) {
      toast(errText(err), "err");
    } finally { okBtn.disabled = false; }
  };
  return m;
}

export function collect(root) {
  const data = {};
  root.querySelectorAll("input[name], select[name], textarea[name]").forEach((el) => {
    if (el.type === "checkbox") data[el.name] = el.checked;
    else if (el.type === "file") data[el.name] = el.files?.[0] || null;
    else if (el.type === "number") data[el.name] = el.value === "" ? null : Number(el.value);
    else data[el.name] = el.value;
  });
  return data;
}

function optionPair(o) {
  if (Array.isArray(o)) return { value: o[0] ?? "", label: o[1] ?? o[0] ?? "" };
  if (o && typeof o === "object") return { value: o.value ?? "", label: o.label ?? o.value ?? "" };
  return { value: o, label: o };
}

export function field(label, name, { value = "", type = "text", required = false, options = null, placeholder = "", hint = "", disabled = false, rows = 3 } = {}) {
  const req = required ? "<b>*</b>" : "";
  let control;
  if (options && type === "select-multi") {
    const chosen = new Set(Array.isArray(value) ? value.map(String) : []);
    control = `<select class="select" name="${name}" multiple size="6" ${disabled ? "disabled" : ""}>${options.map((o) => {
      const { value: v, label: t } = optionPair(o);
      return `<option value="${esc(v)}" ${chosen.has(String(v)) ? "selected" : ""}>${esc(t)}</option>`;
    }).join("")}</select>`;
  } else if (options) {
    control = `<select class="select" name="${name}" ${disabled ? "disabled" : ""}>${options.map((o) => {
      const { value: v, label: t } = optionPair(o);
      return `<option value="${esc(v)}" ${String(value) === String(v) ? "selected" : ""}>${esc(t)}</option>`;
    }).join("")}</select>`;
  } else if (type === "textarea") {
    control = `<textarea name="${name}" rows="${rows}" placeholder="${esc(placeholder)}" ${disabled ? "disabled" : ""}>${esc(value)}</textarea>`;
  } else {
    control = `<input class="input" type="${type}" name="${name}" value="${esc(value)}" placeholder="${esc(placeholder)}" ${disabled ? "disabled" : ""}>`;
  }
  return `<label class="fld"><span>${esc(label)}${req}</span>${control}${hint ? `<div class="hint">${esc(hint)}</div>` : ""}</label>`;
}

export function optionsHTML(items, selected, placeholder = "全部") {
  return `<option value="">${esc(placeholder)}</option>` + items.map((it) => {
    const { value: v, label: t } = optionPair(it);
    return `<option value="${esc(v)}" ${String(selected || "") === String(v) ? "selected" : ""}>${esc(t)}</option>`;
  }).join("");
}

export const genderText = { male: "男", female: "女", unknown: "未知" };
export const attendanceText = { pending: "待确认", confirmed: "已确认参会", declined: "不参会", alternate: "备选" };
export const lodgingText = { pending: "待安排", arranged: "已安排", self: "自行安排", none: "无需住宿" };
export function badge(text, tone = "") { return `<span class="badge ${tone}">${esc(text)}</span>`; }

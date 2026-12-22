import { api } from "../api.js";
import { esc, fmtTime, fmtSize, toast, errText, openModal, field, confirmBox } from "../ui.js";

const KIND = { auto: "自动备份", manual: "手动备份", pre_operation: "重要操作前恢复点",
  pre_restore: "恢复前自动备份", legacy_scan: "扫描发现的旧备份" };
const CONTENT = { full: "完整备份", db_only: "仅数据库", unknown: "内容不明" };
const COMPLETE = { complete: "完整", partial: "不完整", unusable: "不可用" };
const state = { items: [], keep: 30 };

export async function mount(el) {
  el.innerHTML = `<section class="card">
    <div class="toolbar"><b>备份与恢复</b>
      <button class="btn primary" id="create">创建完整备份</button>
      <button class="btn" id="scan">扫描旧备份</button>
      <span class="spacer"></span>
      <label class="small muted">自动备份保留份数</label>
      <input class="input" id="keep" type="number" min="1" max="365" style="width:90px">
      <button class="btn sm" id="save-keep">保存</button>
      <a class="btn sm" href="#/history">历史时点</a>
      <button class="btn sm" id="refresh">刷新</button>
    </div>
  </section>
  <section class="card" style="margin-top:14px"><div class="toolbar"><b>备份记录</b>
    <span class="chip" id="count">0 份</span><span class="spacer"></span>
    <span class="small muted" id="auto-count">自动 0 份</span></div>
    <div class="bd tight" id="list"><div class="empty">正在加载…</div></div></section>`;

  el.querySelector("#refresh").onclick = () => load(el);
  el.querySelector("#create").onclick = () => create(el);
  el.querySelector("#scan").onclick = () => scanLegacy(el);
  el.querySelector("#save-keep").onclick = () => saveKeep(el);
  await load(el);
  return { title: "备份与恢复", crumb: "完整备份、校验与灾难恢复；历史时点回退为独立入口" };

  async function load(root) {
    try {
      const res = await api.get("/api/backups");
      state.items = res.items || []; state.keep = res.keep_auto || 30;
      root.querySelector("#keep").value = state.keep;
      root.querySelector("#count").textContent = `${state.items.length} 份`;
      root.querySelector("#auto-count").textContent = `自动 ${res.auto_count || 0} 份`;
      draw(root);
    } catch (err) {
      root.querySelector("#list").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
    }
  }

  function draw(root) {
    root.querySelector("#list").innerHTML = state.items.length ? `<div style="overflow:auto"><table class="tbl"><thead><tr>
      <th>备份编号</th><th>类型</th><th>时间</th><th>内容 / 完整性</th><th>版本</th><th>大小</th><th>校验</th><th>操作</th></tr></thead><tbody>
      ${state.items.map((b) => `<tr>
        <td class="mono small">${esc(b.backup_id)}</td><td>${esc(KIND[b.kind] || b.kind)}<div class="small muted">${esc(b.reason || "")}</div></td>
        <td class="small">${esc(fmtTime(b.created_at))}</td>
        <td class="small">${esc(CONTENT[b.content_kind] || "完整备份")}
          <div>${b.completeness ? `<span class="badge ${b.completeness === "complete" ? "green" : (b.completeness === "partial" ? "amber" : "red")}">${esc(COMPLETE[b.completeness] || b.completeness)}</span>` : "—"}
          ${b.restorable === 0 ? `<span class="badge red">不可恢复</span>` : (b.restorable === 1 ? `<span class="badge gray">可恢复</span>` : "")}</div>
          ${b.scan_note ? `<div class="small muted">${esc(b.scan_note)}</div>` : ""}</td>
        <td class="small">v${esc(b.app_version || "—")} / 结构 ${esc(b.schema_version)}</td>
        <td>${fmtSize(b.size)}</td>
        <td>${verifyBadge(b)}</td>
        <td class="flex" style="gap:4px">
          <button class="btn sm" data-compat="${esc(b.backup_id)}">兼容性</button>
          <button class="btn sm" data-verify="${esc(b.backup_id)}">校验</button>
          <a class="btn sm" href="/api/backups/${esc(b.backup_id)}/download">下载</a>
          ${b.restorable === 0 ? `<span class="small muted">不可恢复</span>`
            : `<button class="btn sm danger" data-restore="${esc(b.backup_id)}">恢复</button>`}
        </td></tr>`).join("")}</tbody></table></div>`
      : `<div class="empty" style="padding:24px">暂无备份</div>`;
    root.querySelectorAll("[data-verify]").forEach((x) => x.onclick = () => verify(x.dataset.verify));
    root.querySelectorAll("[data-compat]").forEach((x) => x.onclick = () => compatibility(x.dataset.compat));
    root.querySelectorAll("[data-restore]").forEach((x) => x.onclick = () => restore(root, x.dataset.restore));
  }

  async function create(root) {
    openModal({
      title: "创建完整备份",
      html: `${field("备份原因", "reason", { value: "手动完整备份", required: true })}
        ${field("补充说明", "note", { type: "textarea", rows: 2 })}`,
      footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>开始备份</button>`,
      onClose: null,
    }).foot.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-ok]"); const no = e.target.closest("[data-no]");
      const modal = btn?.closest(".overlay") || no?.closest(".overlay");
      if (no) { modal.remove(); return; }
      if (!btn) return;
      const reason = modal.querySelector('[name="reason"]').value.trim();
      const note = modal.querySelector('[name="note"]').value.trim();
      if (!reason) { toast("请填写备份原因", "err"); return; }
      btn.disabled = true;
      try {
        const res = await api.post("/api/backups", { reason, note });
        modal.remove(); toast(`备份完成：${res.backup_id}`, "ok"); await load(root);
      } catch (err) { toast(errText(err), "err"); btn.disabled = false; }
    });
  }

  async function verify(id) {
    try {
      const res = await api.post(`/api/backups/${id}/verify`, {});
      if (res.ok) toast("完整性校验通过", "ok");
      else toast("校验发现问题：" + (res.problems || []).join("；"), "err");
      await load(el);
    } catch (err) { toast(errText(err), "err"); }
  }

  async function compatibility(id) {
    try {
      const r = await api.get(`/api/backups/${id}/compatibility`);
      openModal({
        title: "旧备份兼容性检查",
        wide: true,
        html: compatibilityHTML(r),
        footer: `<button class="btn" data-close>关闭</button>`,
      }).foot.querySelector("[data-close]").onclick = function () { this.closest(".overlay").remove(); };
    } catch (err) { toast(errText(err), "err"); }
  }

  function compatibilityHTML(r) {
    const mode = { direct: "可直接恢复（结构版本一致）", migrate_temp: "临时目录升级后恢复",
      blocked: "禁止恢复" }[r.restore_mode] || r.restore_mode;
    return `<div class="alert ${r.can_restore ? "blue" : "red"}">${esc(r.content_label)} · ${esc(mode)}</div>
      <dl class="kv"><dt>数据库完整性</dt><dd>${r.db_ok ? "通过" : "未通过"}</dd>
        <dt>备份结构版本</dt><dd>${r.schema_version}（当前支持 ${r.target_schema}）</dd>
        <dt>附件完整性</dt><dd>${r.attachments_complete ? "完整" : "不完整或无法核对"}
          ${r.attachment_count != null ? `（${r.attachment_count} 个）` : ""}</dd>
        <dt>原始导入文件</dt><dd>${r.has_imports ? "有" : "无"}</dd>
        <dt>覆盖行为</dt><dd>${r.can_restore ? "先完整备份当前数据，再恢复；失败自动回滚" : "不会修改当前系统"}</dd></dl>
      ${r.limits?.length ? `<div class="alert" style="margin-top:10px">${r.limits.map(esc).join("<br>")}</div>` : ""}
      <div class="hint">旧备份原文件只读，不会被覆盖或改写。${r.needs_migration ? "升级在独立临时目录完成，通过完整性、外键与业务不变量检查后才写入当前系统。" : ""}</div>`;
  }

  async function restore(root, id) {
    const b = state.items.find((x) => x.backup_id === id);
    if (!b) return;
    let report = null;
    try { report = await api.get(`/api/backups/${id}/compatibility`); }
    catch (err) { toast(errText(err), "err"); return; }
    if (!report.can_restore) {
      openModal({ title: "该备份不能安全恢复", wide: true, html: compatibilityHTML(report),
        footer: `<button class="btn" data-close>关闭</button>` });
      return;
    }
    const m = openModal({
      title: "灾难恢复（高风险）",
      wide: true,
      html: `<div class="alert red" style="margin-bottom:12px">灾难恢复会用备份数据库覆盖当前数据库；备份时间之后的记录可能丢失。恢复前系统会自动完整备份当前数据。若只是回退某次业务方案，请使用“历史时点与恢复”，不要使用本功能。</div>
        ${compatibilityHTML(report)}
        ${field("恢复原因", "reason", { required: true, type: "textarea", rows: 3, placeholder: "例如：数据库损坏，按最近完整备份恢复" })}
        <label class="fld"><span><input type="checkbox" name="allow"> 我已知晓备份时间之后的数据可能丢失，并保留当前完整备份</span></label>
        <label class="fld"><span><input type="checkbox" name="confirmed"> 确认执行灾难恢复</span></label>`,
      footer: `<button class="btn" data-no>取消</button><button class="btn danger" data-ok>校验并恢复</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = m.close;
    m.foot.querySelector("[data-ok]").onclick = async () => {
      const reason = m.body.querySelector('[name="reason"]').value.trim();
      const allow = m.body.querySelector('[name="allow"]').checked;
      const confirmed = m.body.querySelector('[name="confirmed"]').checked;
      if (!reason || !allow || !confirmed) { toast("必须填写原因、知晓数据风险并确认", "err"); return; }
      m.foot.querySelector("[data-ok]").disabled = true;
      try {
        const res = await api.post(`/api/backups/${id}/restore`, { confirmed: true, reason, allow_data_loss: allow });
        m.close();
        toast(`恢复完成；恢复前备份：${res.pre_restore_backup}`, "ok");
        await load(root);
      } catch (err) { toast(errText(err), "err"); m.foot.querySelector("[data-ok]").disabled = false; }
    };
  }

  async function scanLegacy(root) {
    const m = openModal({
      title: "扫描旧备份",
      wide: true,
      html: `<div class="alert blue">扫描只读取备份目录内容并登记，不会修改或删除任何备份文件，也不会覆盖当前数据库。
        判断依据：数据库可打开且完整性检查通过；附件目录、原始导入目录、manifest.json、报表模板与配置是否齐全。</div>
        <div id="scan-box" class="small muted" style="margin-top:12px">正在扫描…</div>`,
      footer: `<button class="btn" data-close>关闭</button>`,
    });
    m.foot.querySelector("[data-close]").onclick = m.close;
    try {
      const res = await api.post("/api/backups/scan", {});
      const rows = res.scanned || [];
      m.body.querySelector("#scan-box").innerHTML = rows.length ? `<table class="tbl"><thead><tr>
        <th>目录</th><th>内容类型</th><th>完整性</th><th>结构版本</th><th>可恢复</th><th>说明</th></tr></thead><tbody>
        ${rows.map((r) => `<tr><td class="mono small">${esc(r.backup_id || r.folder || "")}</td>
          <td>${esc(CONTENT[r.content_kind] || r.content_kind)}</td>
          <td><span class="badge ${r.completeness === "complete" ? "green" : (r.completeness === "partial" ? "amber" : "red")}">${esc(COMPLETE[r.completeness] || r.completeness)}</span></td>
          <td>${esc(r.schema_version || 0)}</td><td>${r.restorable ? "可恢复" : "不可恢复"}</td>
          <td class="small">${esc(r.scan_note || "")}</td></tr>`).join("")}</tbody></table>
        <div class="hint" style="margin-top:8px">本次已登记 ${res.registered || 0} 份；${esc(res.note || "")}</div>`
        : `<div class="empty">没有发现未登记的旧备份目录。</div>`;
      await load(root);
    } catch (err) {
      m.body.querySelector("#scan-box").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
    }
  }

  async function saveKeep(root) {
    const keep = +root.querySelector("#keep").value;
    if (!keep || keep < 1 || keep > 365) { toast("保留数量应在 1–365", "err"); return; }
    try { await api.put("/api/backups/settings", { keep_auto: keep }); toast("已保存保留规则", "ok"); }
    catch (err) { toast(errText(err), "err"); }
  }
}

function verifyBadge(b) {
  if (!b.verified_at) return `<span class="badge warning">未校验</span>`;
  if (b.status === "ok") return `<span class="badge">通过</span><div class="small muted">${esc(fmtTime(b.verified_at))}</div>`;
  return `<span class="badge red">异常</span><div class="small muted">${esc((b.verified_note || "").slice(0, 50))}</div>`;
}
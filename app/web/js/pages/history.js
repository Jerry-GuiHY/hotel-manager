import { api } from "../api.js";
import { esc, fmtTime, toast, errText, openModal, field, auditDialog, openDrawer } from "../ui.js";
import { pageConference } from "../session.js";

const state = { cid: "", at: "", seq: "", view: null, diff: null };

export async function mount(el, params) {
  state.cid = pageConference(params);
  el.innerHTML = `<section class="card">
    <div class="toolbar">
      <label class="small muted">历史时间</label>
      <input class="input" type="datetime-local" id="at" style="width:210px">
      <span class="small muted">或序号</span>
      <input class="input" id="seq" type="number" placeholder="历史 seq" style="width:110px">
      <button class="btn primary" id="load">查看历史时点</button>
      <span class="spacer"></span><button class="btn sm" id="diff">与当前比较</button>
      <button class="btn sm" id="restore">从此恢复…</button>
    </div>
    <div class="bd" id="notice"><div class="alert blue">历史视图只读，数据来自真实版本记录。</div></div>
  </section>
  <section class="card" style="margin-top:14px"><div class="toolbar"><b id="hist-title">历史时点</b>
    <span class="chip" id="hist-seq">seq —</span><span class="spacer"></span>
    <span class="small muted" id="hist-asof">—</span></div><div class="bd" id="history-box">
    <div class="empty">请选择日期时间或事件序号后查看。</div></div></section>
  <section class="card" style="margin-top:14px"><div class="toolbar"><b>与当前状态差异</b>
    <span class="spacer"></span><span class="small muted">差异方向：当前 → 历史方案</span></div>
    <div class="bd" id="diff-box"><div class="empty">点击“与当前比较”生成差异。</div></div></section>
  <section class="card" style="margin-top:14px"><div class="toolbar"><b>历史恢复记录</b></div>
    <div class="bd tight" id="restore-list"><div class="empty">暂无</div></div></section>`;

  if (state.seq) el.querySelector("#seq").value = state.seq;
  el.querySelector("#load").onclick = () => loadHistory(el);
  el.querySelector("#diff").onclick = () => loadDiff(el);
  el.querySelector("#restore").onclick = () => restoreFlow(el);
  if (!state.seq) {
    try {
      const cur = await api.post(`/api/conferences/${state.cid}/reports/preview`,
        { code: "participant_all", params: { scope: "all", fields: [], preview_rows: 1 } });
      state.seq = String(cur.seq || "");
      el.querySelector("#seq").value = state.seq;
      el.querySelector("#notice").innerHTML = `<div class="alert blue">已定位到当前数据版本 seq ${cur.seq}。历史视图只读。</div>`;
    } catch { /* 保持空状态 */ }
  }
  await Promise.all([loadHistory(el), loadRestores(el)]);
  return { title: "历史时点", crumb: "真实版本投影、只读历史视图与差异核查" };

  function query() {
    const at = el.querySelector("#at").value;
    const seq = el.querySelector("#seq").value;
    if (!at && !seq) return null;
    return { at: at ? new Date(at).toISOString() : "", seq: seq || "" };
  }

  async function loadHistory(root) {
    const q = query();
    if (!q) {
      root.querySelector("#history-box").innerHTML = `<div class="empty">请选择日期时间或事件序号后查看历史时点。</div>`;
      return;
    }
    try {
      const res = await api.get(`/api/conferences/${state.cid}/history/at?${new URLSearchParams(q)}`);
      state.at = q.at; state.seq = q.seq; state.view = res;
      renderView(root, res);
    } catch (err) {
      root.querySelector("#history-box").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
    }
  }

  function renderView(root, res) {
    root.querySelector("#hist-title").textContent = "历史时点（只读）";
    root.querySelector("#hist-seq").textContent = `seq ${res.seq}`;
    root.querySelector("#hist-asof").textContent = fmtTime(res.as_of);
    root.querySelector("#notice").innerHTML = `<div class="alert blue">${esc((res.warnings || []).join(" "))}</div>`;
    const counts = res.counts || {};
    const tables = res.tables || {};
    root.querySelector("#history-box").innerHTML = `
      <div class="grid c4" style="margin-bottom:12px">
        ${[["参会人员", counts["参会人员"]], ["住宿意愿", counts["住宿意愿"]], ["正式安排", counts["正式住宿安排"]],
           ["房间", counts["房间"]], ["已签到", counts["已签到"]], ["实际入住", counts["实际入住记录"]],
           ["工作任务", counts["工作任务"]], ["变更记录", counts["变更记录"]]].map(([k, v]) =>
          `<div class="card stat"><div class="k">${esc(k)}</div><div class="v">${v || 0}</div></div>`).join("")}
      </div>
      <div class="tabs"><button class="active" data-htab="participants">人员</button>
        <button data-htab="assignments">住宿安排</button><button data-htab="stays">实际入住</button>
        <button data-htab="checkins">签到</button><button data-htab="tasks">任务</button></div>
      <div id="htable" style="margin-top:10px"></div>`;
    const drawTable = (key) => {
      const rows = tables[key] || [];
      const cols = rows.length ? Object.keys(rows[0]).filter((c) => !/(_id|_json)$/.test(c)).slice(0, 10) : [];
      root.querySelector("#htable").innerHTML = rows.length ? `<div style="overflow:auto;max-height:360px"><table class="tbl">
        <thead><tr>${cols.map((c) => `<th>${esc(label(c))}</th>`).join("")}</tr></thead>
        <tbody>${rows.map((r) => `<tr>${cols.map((c) => `<td class="small">${esc(valueText(r[c]))}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`
        : `<div class="empty">该时点没有记录</div>`;
    };
    root.querySelectorAll("[data-htab]").forEach((b) => b.onclick = () => {
      root.querySelectorAll("[data-htab]").forEach((x) => x.classList.toggle("active", x === b));
      drawTable(b.dataset.htab);
    });
    drawTable("participants");
  }

  async function loadDiff(root) {
    const q = query();
    if (!q) { toast("请选择历史时间或填写历史序号", "err"); return; }
    try {
      const res = await api.get(`/api/conferences/${state.cid}/history/diff?${new URLSearchParams(q)}`);
      state.diff = res;
      renderDiff(root, res);
    } catch (err) {
      root.querySelector("#diff-box").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
    }
  }

  function renderDiff(root, res) {
    const s = res.summary || {};
    root.querySelector("#diff-box").innerHTML = `
      <div class="flex wrap" style="gap:8px;margin-bottom:10px">
        ${[["变更人员", s.persons_changed], ["变更房间", s.rooms_changed], ["受影响任务", s.tasks_affected],
           ["锁定变化", s.locks_changed], ["冲突", s.conflicts]].map(([k, v]) => `<span class="chip">${esc(k)} <b>${v || 0}</b></span>`).join("")}
        ${res.blocked ? `<span class="badge red">存在冲突，不能直接恢复</span>` : `<span class="badge">可恢复</span>`}
      </div>
      ${res.persons?.length ? `<table class="tbl"><thead><tr><th>人员</th><th>单位</th><th>差异</th><th>当前锁定 / 实际入住</th></tr></thead>
        <tbody>${res.persons.map((p) => `<tr><td>${esc(p.name)}</td><td>${esc(p.org || "")}</td>
          <td class="small">${p.changes.map((c) => `<b>${esc(c.field)}</b>：${esc(jsonText(c.before))} → ${esc(jsonText(c.after))}`).join("<br>")}</td>
          <td class="small">${p.locked_now ? "已锁定" : "未锁定"}${p.actual_stay?.room_no ? "；实际入住 " + esc(p.actual_stay.room_no) : ""}</td></tr>`).join("")}</tbody></table>`
        : `<div class="empty">人员与住宿安排无差异</div>`}
      ${res.rooms?.length ? `<h4 style="margin:12px 0 6px">房间差异</h4><div class="small">${res.rooms.map((r) => `${esc(r.label)}：` + r.changes.map((c) => `${esc(c.field)} ${esc(jsonText(c.before))}→${esc(jsonText(c.after))}`).join("；")).join("<br>")}</div>` : ""}
      ${res.tasks?.length ? `<h4 style="margin:12px 0 6px">受影响任务</h4><div class="small">${res.tasks.map((t) => `${esc(t.title)}（${esc({ pending: "待处理", processing: "处理中", in_progress: "处理中", done: "已完成", cancelled: "已取消" }[t.status] || "待处理")}）`).join("<br>")}</div>` : ""}
      ${res.conflicts?.length ? `<div class="alert red" style="margin-top:10px"><b>恢复冲突</b><br>${res.conflicts.map((c) => esc(c.message)).join("<br>")}</div>` : ""}`;
  }

  async function restoreFlow(root) {
    const q = query();
    if (!q) { toast("请选择历史时间或填写历史序号", "err"); return; }
    if (!state.diff) await loadDiff(root);
    if (!state.diff) return;
    if (state.diff.blocked) {
      toast("当前实际入住或人工锁定与历史方案冲突，已阻止直接恢复，请先人工核实", "err");
      return;
    }
    const diff = state.diff;
    const m = openModal({
      title: "从历史状态生成新版本",
      wide: true,
      html: `<div class="alert" style="margin-bottom:12px">恢复不会删除原历史，也不会覆盖已发生的签到/实际入住事实；系统将先自动创建恢复点，再生成一条新的变更事件。</div>
        ${field("恢复原因", "reason", { required: true, type: "textarea", rows: 3, placeholder: "说明为什么需要恢复，例如：按 12 月 2 日确认方案回退" })}
        ${field("恢复来源", "source_type", { required: true, placeholder: "例如：会议档案 / 领导确认 / 邮件" })}
        ${field("来源编号或链接", "source_ref", { placeholder: "可选" })}
        <div class="grid c3" style="margin:8px 0">${[["变更人员", diff.summary.persons_changed], ["变更房间", diff.summary.rooms_changed], ["受影响任务", diff.summary.tasks_affected]].map(([k, v]) => `<span class="chip">${k} <b>${v}</b></span>`).join("")}</div>
        <label class="fld"><span><input type="checkbox" name="confirmed"> 我已核对差异、实际入住与锁定情况，确认恢复</span></label>`,
      footer: `<button class="btn" data-no>取消</button><button class="btn danger" data-ok>确认恢复</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = m.close;
    m.foot.querySelector("[data-ok]").onclick = async () => {
      const reason = m.body.querySelector('[name="reason"]').value.trim();
      const sourceType = m.body.querySelector('[name="source_type"]').value.trim();
      const sourceRef = m.body.querySelector('[name="source_ref"]').value.trim();
      const confirmed = m.body.querySelector('[name="confirmed"]').checked;
      if (!reason || !sourceType || !confirmed) { toast("必须填写原因、来源并勾选确认", "err"); return; }
      try {
        const pv = await api.post(`/api/conferences/${state.cid}/history/restore/preview`, q);
        const res = await api.post(`/api/history/restore/${pv.restore_id}/confirm`, {
          reason, source_type: sourceType, source_ref: sourceRef, confirmed: true,
          reason_type: "历史状态恢复", requested_by: "管理员", source_type_audit: sourceType,
          description: "从历史时点恢复住宿方案",
        });
        m.close();
        toast(`已生成新事件 ${res.event.seq}，恢复点 ${res.restore_point}`, "ok");
        await Promise.all([loadHistory(root), loadRestores(root)]);
      } catch (err) { toast(errText(err), "err"); }
    };
  }

  async function loadRestores(root) {
    try {
      const res = await api.get(`/api/conferences/${state.cid}/history/restores`);
      const items = res.items || [];
      root.querySelector("#restore-list").innerHTML = items.length ? `<table class="tbl"><thead><tr>
        <th>时间</th><th>源时点</th><th>状态</th><th>原因 / 来源</th><th>恢复点</th></tr></thead><tbody>
        ${items.map((x) => `<tr><td class="small">${esc(fmtTime(x.created_at))}</td><td class="small">${esc(x.source_at)}<br><span class="mono">seq ${x.source_seq}</span></td>
          <td>${statusBadge(x.status)}</td><td class="small">${esc(x.reason || "—")}<br>${esc(x.source_type || "")}</td>
          <td class="mono small">${esc(x.restore_point || "—")}</td></tr>`).join("")}</tbody></table>`
        : `<div class="empty" style="padding:18px">暂无历史恢复记录</div>`;
    } catch (err) {
      root.querySelector("#restore-list").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
    }
  }
}

function label(key) {
  return { participant_id: "人员", room_id: "房间", room: "房间", room_type: "房型", occupancy_mode: "入住方式",
    stay_start: "入住", stay_end: "退房", checkin_at: "签到时间", title: "任务", status: "状态",
    event_type: "事件类型", recorded_at: "时间", seq: "序号", name: "姓名", org_name_snapshot: "单位",
    province: "省份", position: "职务", hotel: "酒店", room_no: "房号", verify_status: "核实" }[key] || key;
}
function jsonText(v) {
  if (v == null) return "空";
  return typeof v === "string" ? v : JSON.stringify(v, null, 0);
}
function valueText(v) {
  if (v === true) return "是";
  if (v === false) return "否";
  if (v == null) return "";
  return {
    confirmed: "已确认参会", declined: "不参会", pending: "待确认", alternate: "备选",
    checked_in: "已签到", not_checked_in: "未签到",
    arranged: "已安排", self: "自行住宿", none: "无需住宿",
    pending_lodging: "待安排", checked_out: "已退房", checked_in_stay: "已入住",
  }[v] || String(v);
}
function statusBadge(s) {
  return `<span class="badge ${s === "applied" ? "" : s === "blocked" ? "red" : "warning"}">${esc({ preview: "预览", applied: "已恢复", blocked: "已阻止" }[s] || s)}</span>`;
}
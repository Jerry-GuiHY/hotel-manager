import { api } from "../api.js";
import { esc, fmtTime, toast, errText, openDrawer } from "../ui.js";
import { pageConference } from "../session.js";

const state = { cid: "", data: null, from_at: "", to_at: "" };

export async function mount(el, params) {
  state.cid = pageConference(params);
  const now = new Date();
  const weekAgo = new Date(now.getTime() - 7 * 86400000);
  el.innerHTML = `<section class="card">
    <div class="toolbar">
      <label class="small muted">开始</label><input class="input" type="datetime-local" id="from" style="width:200px" value="${localValue(weekAgo)}">
      <label class="small muted">结束</label><input class="input" type="datetime-local" id="to" style="width:200px" value="${localValue(now)}">
      <button class="btn primary" id="load">统计</button>
      <span class="spacer"></span>
      <button class="btn sm" id="excel">导出 Excel</button><button class="btn sm" id="pdf">导出 PDF</button>
    </div>
    <div class="bd"><span class="small muted">统计口径见「使用帮助 · 报表与变更口径」。</span></div>
  </section>
  <section class="card" style="margin-top:14px"><div class="toolbar"><b>工作汇报</b>
    <span class="chip" id="event-chip">0 事件</span><span class="spacer"></span>
    <span class="small muted" id="range-text">—</span></div><div class="bd" id="summary-box">
    <div class="empty">选择时间范围后点击“统计”。</div></div></section>`;

  el.querySelector("#load").onclick = () => load(el);
  el.querySelector("#excel").onclick = () => exportFile(el, "xlsx");
  el.querySelector("#pdf").onclick = () => exportFile(el, "pdf");
  await load(el);
  return { title: "工作汇报", crumb: "按时间范围统计人员、住宿、签到、释放与未解决事项" };

  async function load(root) {
    const from = root.querySelector("#from").value;
    const to = root.querySelector("#to").value;
    if (!from || !to) { toast("请选择开始和结束时间", "err"); return; }
    const q = { from_at: new Date(from).toISOString(), to_at: new Date(to).toISOString() };
    try {
      const res = await api.get(`/api/conferences/${state.cid}/worklog?${new URLSearchParams(q)}`);
      state.data = res; state.from_at = q.from_at; state.to_at = q.to_at;
      render(root, res);
    } catch (err) {
      root.querySelector("#summary-box").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
    }
  }

  function render(root, res) {
    root.querySelector("#event-chip").textContent = `${res.events} 事件`;
    root.querySelector("#range-text").textContent = `${fmtTime(res.from_at)} ~ ${fmtTime(res.to_at)}`;
    const rows = (res.summary || []).filter((r) => r.key !== "stays");
    root.querySelector("#summary-box").innerHTML = `<div class="grid c4" style="margin-bottom:12px">
      ${[["新增参会", "new_participants"], ["取消参会", "cancelled_participants"], ["住宿变化", "lodging_changes"],
         ["签到", "checkins"], ["释放", "releases"], ["未解决", "unresolved"]]
        .map(([label, key]) => {
          const x = rows.find((r) => r.key === key) || {};
          const primary = x.primary_count ?? x.person_count ?? 0;
          return `<div class="card stat ${x.details?.length ? "clickable" : ""}" ${x.details?.length ? `data-sum="${esc(key)}"` : ""}><div class="k">${label}</div><div class="v">${primary}</div>
            <div class="x">${esc(x.primary_label || "")}</div>
            <div class="x muted">${esc(x.secondary_label || "")}${x.details?.length ? " · 点击查看明细" : ""}</div></div>`;
        }).join("")}
    </div>
    <div style="overflow:auto"><table class="tbl"><thead><tr><th>统计项</th><th>实际业务数量</th><th>事件次数</th>
      <th>涉及唯一人数</th><th>涉及唯一房间数</th><th>实际释放房间数</th><th>实际释放可分配床位</th>
      <th>当前未解决事项</th><th>明细</th></tr></thead>
      <tbody>${rows.map((r) => `<tr><td><b>${esc(r.label)}</b></td>
        <td><b>${r.details?.length ? `<button class="link" data-detail="${esc(r.key)}">${esc(r.primary_label || r.person_count || 0)}</button>` : esc(r.primary_label || r.person_count || 0)}</b></td>
        <td>${r.event_count ?? 0}</td><td>${r.person_count ?? 0}</td><td>${r.room_count ?? 0}</td>
        <td>${r.released_room_count ?? "—"}</td><td>${r.released_bed_count ?? "—"}</td>
        <td>${r.unresolved_total ?? "—"}</td>
        <td>${r.details?.length ? `<button class="btn sm" data-detail="${esc(r.key)}">展开 ${r.details.length} 条</button>` : "—"}</td></tr>`).join("")}</tbody></table></div>
      `;
    root.querySelectorAll("[data-detail]").forEach((b) => {
      b.onclick = () => openDetails(rows.find((r) => r.key === b.dataset.detail));
    });
    root.querySelectorAll("[data-sum]").forEach((b) => {
      b.onclick = () => openDetails(rows.find((r) => r.key === b.dataset.sum));
    });
  }

  function openDetails(item) {
    const rows = item.details || [];
    const cols = rows.length ? Object.keys(rows[0]) : [];
    const d = openDrawer({
      title: item.label,
      subtitle: `事件 ${item.event_count} 次 · 涉及 ${item.person_count} 人 · ${item.room_count} 房`,
      html: rows.length ? `<div style="overflow:auto"><table class="tbl"><thead><tr>${cols.map((c) => `<th>${esc(label(c))}</th>`).join("")}</tr></thead>
        <tbody>${rows.map((r) => `<tr>${cols.map((c) => `<td class="small">${esc(r[c] ?? "")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`
        : `<div class="empty">无明细</div>`,
      actions: `<button class="btn" data-close>关闭</button>`,
    });
    d.foot.querySelector("[data-close]").onclick = d.close;
  }

  async function exportFile(root, fmt) {
    if (!state.data) { toast("请先统计", "err"); return; }
    try {
      const res = await api.post(`/api/conferences/${state.cid}/worklog/export`, {
        format: fmt, from_at: state.from_at, to_at: state.to_at,
        title: "工作汇报",
      });
      toast(`已生成 ${fmt.toUpperCase()}：${res.filename}`, "ok");
      const a = document.createElement("a");
      a.href = `/api/exports/${res.export_id}/download`;
      a.download = res.filename;
      a.click();
    } catch (err) { toast(errText(err), "err"); }
  }
}

function localValue(d) {
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
function label(key) {
  return { time: "时间", type: "事件类型", name: "人员", room: "房间", detail: "说明",
    operator: "操作人", event_id: "事件编号", participant_id: "人员ID", room_id: "房间ID" }[key] || key;
}
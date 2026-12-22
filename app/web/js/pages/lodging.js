import { api, qs } from "../api.js";
import { esc, toast, errText, openModal, openDrawer, auditDialog, field, collect, badge } from "../ui.js";
import { pageConference, currentConference } from "../session.js";

const MODE_TEXT = { single: "单住", shared: "合住", exclusive: "独占整间", shareable: "可合住" };

export async function mount(el, params) {
  const conferenceId = pageConference(params);
  if (!conferenceId) {
    el.innerHTML = `<section class="card"><div class="empty">请先在「会议管理」中新建会议</div></section>`;
    return { title: "房源与分房", crumb: "尚未选择会议" };
  }
  const conf = await currentConference();
  const state = { conferenceId, stats: null, rooms: [], assignments: [], people: [], types: [] };

  el.innerHTML = `
    <div id="stats"></div>
    <section class="card">
      <div class="toolbar">
        <button class="btn primary" id="auto">智能分房</button>
        <button class="btn" id="manual">人工调整</button>
        <button class="btn" id="list">查看住宿名单</button>
        <button class="btn" id="release">释放房源</button>
        <span class="spacer"></span>
        <button class="btn sm" id="rules">分房设置</button>
        <button class="btn sm" id="refresh">刷新</button>
      </div>
      <div class="bd" id="type-table"></div>
    </section>
    <section class="card">
      <div class="card-head"><h3>当前住宿安排</h3><span class="spacer"></span><span class="small muted" id="assign-count"></span></div>
      <div class="bd tight" style="max-height:calc(100vh - 420px);overflow:auto">
        <table class="tbl"><thead><tr><th>姓名</th><th>单位</th><th>房型</th><th>房号</th><th>入住方式</th>
          <th>住宿日期</th><th>锁定</th><th></th></tr></thead><tbody id="assign-body"></tbody></table>
      </div>
    </section>`;

  const load = async () => {
    const [stats, rooms, assignments, people, types] = await Promise.all([
      api.get(`/api/conferences/${conferenceId}/lodging/stats`),
      api.get(`/api/conferences/${conferenceId}/rooms`).then((d) => d.items || []),
      api.get(`/api/conferences/${conferenceId}/lodging/assignments`).then((d) => d.items || []),
      api.get(`/api/participants/overview${qs({ conference_id: conferenceId })}`).then((d) => d.items || []),
      api.get(`/api/conferences/${conferenceId}/room-types`).then((d) => d.items || []),
    ]);
    Object.assign(state, { stats, rooms, assignments, people, types });
    draw();
  };

  const draw = () => {
    const s = state.stats;
    const remaining = Math.max(0, s.room_total - s.occupied_rooms - s.reserved_rooms - s.unavailable_rooms);
    el.querySelector("#stats").innerHTML = `<div class="stat-grid">
      <div class="stat"><div class="k">房间总数</div><div class="v">${s.room_total}</div></div>
      <div class="stat"><div class="k">已安排房间</div><div class="v">${s.occupied_rooms}</div></div>
      <div class="stat"><div class="k">预留房间</div><div class="v">${s.reserved_rooms}</div></div>
      <div class="stat"><div class="k">剩余房间</div><div class="v">${remaining}</div></div>
      <div class="stat"><div class="k">已安排人数</div><div class="v">${s.arranged}</div></div>
      <div class="stat"><div class="k">待安排人数</div><div class="v">${s.pending}</div></div>
    </div>`;
    const byType = new Map();
    state.types.forEach((t) => byType.set(t.room_type_id, { name: t.name, rooms: 0, beds: 0, used: 0, reserved: 0 }));
    state.rooms.forEach((r) => {
      const row = byType.get(r.room_type_id);
      if (!row) return;
      row.rooms += 1;
      if (r.status !== "unavailable") {
        row.beds += Number(r.max_occupancy || 0);
        row.reserved += Number(r.reserved_beds || 0);
        row.used += Number(r.assigned_count || 0);
      }
    });
    el.querySelector("#type-table").innerHTML = `<table class="tbl"><thead><tr><th>房型</th><th>房间数</th>
      <th>容量（床位）</th><th>已安排人数</th><th>预留床位</th><th>可用床位</th><th>使用率</th></tr></thead><tbody>
      ${[...byType.values()].map((r) => {
        const free = Math.max(0, r.beds - r.used - r.reserved);
        const pct = r.beds ? Math.round((r.used / r.beds) * 100) : 0;
        return `<tr><td><b>${esc(r.name)}</b></td><td>${r.rooms}</td><td>${r.beds}</td><td>${r.used}</td>
          <td>${r.reserved}</td><td>${free}</td><td>${pct}%</td></tr>`;
      }).join("") || `<tr><td colspan="7"><div class="empty">尚未录入房源，请到「房型与房源录入」添加</div></td></tr>`}
      </tbody></table>`;
    el.querySelector("#assign-count").textContent = `共 ${state.assignments.length} 人`;
    el.querySelector("#assign-body").innerHTML = state.assignments.map((a) => `<tr>
      <td><b>${esc(a.name)}</b></td><td class="small">${esc(a.org_name_snapshot || "—")}</td>
      <td>${esc(a.room_type_name || "—")}</td><td class="mono">${esc([a.hotel, a.building, a.room_no || a.internal_code].filter(Boolean).join(" "))}</td>
      <td>${esc(MODE_TEXT[a.occupancy_mode] || a.occupancy_mode || "—")}</td>
      <td class="small">${esc([a.stay_start, a.stay_end].filter(Boolean).join(" ~ ") || "—")}</td>
      <td>${a.locked ? badge("已锁定", "amber") : "—"}</td>
      <td class="small"><button class="btn sm" data-move="${esc(a.participant_id)}">调整</button>
        <button class="btn sm" data-lock="${esc(a.participant_id)}" data-locked="${a.locked ? 1 : 0}">${a.locked ? "解锁" : "锁定"}</button>
        <button class="btn sm danger" data-unassign="${esc(a.participant_id)}">取消安排</button></td></tr>`).join("")
      || `<tr><td colspan="8"><div class="empty">尚无住宿安排</div></td></tr>`;
    el.querySelectorAll("[data-move]").forEach((b) => { b.onclick = () => adjustDialog(b.dataset.move); });
    el.querySelectorAll("[data-unassign]").forEach((b) => { b.onclick = () => unassign(b.dataset.unassign); });
    el.querySelectorAll("[data-lock]").forEach((b) => { b.onclick = () => toggleLock(b.dataset.lock, b.dataset.locked === "1"); });
  };

  const freeBeds = (room) => Math.max(0, Number(room.max_occupancy || 0) - Number(room.reserved_beds || 0) - Number(room.assigned_count || 0));

  const adjustDialog = (pid) => {
    const p = state.people.find((x) => x.participant_id === pid);
    const rooms = state.rooms.filter((r) => r.status !== "unavailable" && freeBeds(r) > 0);
    const m = openModal({
      title: `人工调整 · ${p?.name || ""}`, wide: true,
      html: `<div class="grid c2">
          ${field("人员", "participant_id", { options: state.people.filter((x) => x.lodging_status !== "declined")
            .map((x) => ({ value: x.participant_id, label: `${x.name}（${x.org_name_snapshot || "未填单位"}）` })), value: pid, placeholder: "请选择" })}
          ${field("房间", "room_id", { options: rooms.map((r) => ({ value: r.room_id, label: `${[r.hotel, r.building, r.room_no || r.internal_code].filter(Boolean).join(" ")} · ${r.room_type_name} · 余 ${freeBeds(r)} 床` })), placeholder: "请选择房间" })}
        </div>
        <div class="grid c3">
          ${field("入住方式", "mode", { options: [["single", "单住"], ["shared", "合住"], ["exclusive", "独占整间"]], value: "single" })}
          ${field("住宿开始", "stay_start", { type: "date" })}
          ${field("住宿结束", "stay_end", { type: "date" })}
        </div>
        <label class="small"><input type="checkbox" name="locked" value="1"> 同时锁定该床位（自动分房不再改写）</label>`,
      footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>保存调整</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = m.close;
    m.foot.querySelector("[data-ok]").onclick = async () => {
      const d = collect(m.body);
      if (!d.participant_id || !d.room_id) { toast("请选择人员和房间", "err"); return; }
      const a = await auditDialog({ title: "人工调整住宿安排", note: "调整后人员安排、合住关系、房源占用和剩余房源数量会同步更新。" });
      if (!a) return;
      try {
        await api.post(`/api/participants/${d.participant_id}/lodging/assign`, {
          conference_id: conferenceId, room_id: d.room_id, mode: d.mode,
          stay_start: d.stay_start || null, stay_end: d.stay_end || null, locked: d.locked === "1", ...a.audit,
        });
        toast("住宿安排已调整", "ok");
        m.close();
        load();
      } catch (err) { toast(errText(err), "err"); }
    };
  };

  const unassign = async (pid) => {
    const a = await auditDialog({ title: "取消住宿安排", note: "取消后该人员回到待安排，房源占用与剩余房源同步更新。" });
    if (!a) return;
    try {
      await api.post(`/api/participants/${pid}/lodging/unassign`, { conference_id: conferenceId, ...a.audit });
      toast("已取消安排", "ok");
      load();
    } catch (err) { toast(errText(err), "err"); }
  };

  const toggleLock = async (pid, locked) => {
    try {
      await api.post(`/api/participants/${pid}/lodging/lock`, { conference_id: conferenceId, locked: !locked });
      toast(locked ? "已解锁" : "已锁定", "ok");
      load();
    } catch (err) { toast(errText(err), "err"); }
  };

  el.querySelector("#refresh").onclick = load;
  el.querySelector("#auto").onclick = () => autoDialog();
  el.querySelector("#manual").onclick = () => adjustDialog("");
  el.querySelector("#list").onclick = () => listDialog();
  el.querySelector("#release").onclick = () => releaseDialog();
  el.querySelector("#rules").onclick = () => rulesDialog();

  const autoDialog = async () => {
    let run = null;
    const m = openModal({
      title: "智能分房", wide: true,
      html: `<div class="grid c2">
          ${field("分房范围", "scope", { options: [["all", "全部需要住宿的人员"], ["selected", "仅选定人员（在人员总览勾选）"]], value: "all" })}
        </div>
        <div class="hint">默认目标：在满足全部强制约束的前提下最大化入住人数；人工锁定的安排不会被改写。</div>
        <div id="run-result" style="margin-top:10px"></div>`,
      footer: `<button class="btn" data-no>关闭</button><button class="btn primary" data-run>开始计算</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = m.close;
    m.foot.querySelector("[data-run]").onclick = async () => {
      const scope = m.body.querySelector("[name=scope]").value;
      const res = m.body.querySelector("#run-result");
      res.innerHTML = `<div class="muted small">正在计算，请稍候…</div>`;
      try {
        run = await api.post(`/api/conferences/${conferenceId}/lodging/allocation/preview`, { scope });
        const r = run.result || {};
        const sum = r.summary || {};
        res.innerHTML = `<div class="flex wrap" style="gap:8px"><span class="chip">拟安排 ${run.assignment_count || 0} 人</span>
          <span class="chip">未能安排 ${(r.unassigned || []).length} 人</span><span class="chip">方案状态 ${esc(r.status || "—")}</span></div>
          ${(r.unassigned || []).length ? `<div class="small muted" style="margin-top:8px">${(r.unassigned || []).slice(0, 12).map((u) => `${esc(u.name)}：${esc(u.reason)}`).join("<br>")}</div>` : ""}`;
        m.foot.querySelector("[data-run]").textContent = "写入正式安排";
        m.foot.querySelector("[data-run]").onclick = async () => {
          const a = await auditDialog({ title: "写入智能分房结果", note: "写入前会创建恢复点；写入后可在本页继续人工调整。" });
          if (!a) return;
          try {
            await api.post(`/api/lodging/allocation/runs/${run.run_id}/apply`, { ...a.audit });
            toast("分房结果已写入", "ok");
            m.close();
            load();
          } catch (err) { toast(errText(err), "err"); }
        };
      } catch (err) {
        res.innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
      }
    };
  };

  const listDialog = () => {
    const rows = [...state.assignments].sort((a, b) => String(a.internal_code || "").localeCompare(String(b.internal_code || "")));
    const d = openDrawer({
      title: "住宿名单", subtitle: `共 ${rows.length} 人 · ${conf?.name || ""}`,
      html: `<table class="tbl"><thead><tr><th>房间</th><th>姓名</th><th>单位</th><th>入住方式</th></tr></thead><tbody>
        ${rows.map((a) => `<tr><td class="mono">${esc([a.hotel, a.building, a.room_no || a.internal_code].filter(Boolean).join(" "))}</td>
        <td>${esc(a.name)}</td><td class="small">${esc(a.org_name_snapshot || "—")}</td><td>${esc(MODE_TEXT[a.occupancy_mode] || "—")}</td></tr>`).join("")}
        </tbody></table>`,
      actions: `<button class="btn" id="close">关闭</button>`,
    });
    d.foot.querySelector("#close").onclick = d.close;
  };

  const releaseDialog = () => {
    const occupied = [...new Set(state.assignments.map((a) => a.room_id))];
    const m = openModal({
      title: "释放房源", wide: true,
      html: `<div class="grid c2">
          ${field("房间", "room_id", { options: occupied.map((rid) => {
            const a = state.assignments.find((x) => x.room_id === rid);
            return { value: rid, label: `${[a.hotel, a.building, a.room_no || a.internal_code].filter(Boolean).join(" ")} · ${state.assignments.filter((x) => x.room_id === rid).length} 人` };
          }), placeholder: "选择要释放的房间" })}
        </div>
        <div id="rel-result" style="margin-top:8px"></div>`,
      footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-confirm>确认释放</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = m.close;
    m.body.querySelector("[name=room_id]").onchange = async (e) => {
      if (!e.target.value) return;
      try {
        const pre = await api.post(`/api/conferences/${conferenceId}/release/preview`, { room_id: e.target.value });
        m.body.querySelector("#rel-result").innerHTML = `<div class="flex wrap" style="gap:8px">
            <span class="chip">可整间释放：${pre.eligible_whole_room ? "是" : "否"}</span>
            <span class="chip">可释放 ${pre.summary.eligible} 人</span><span class="chip">受阻 ${pre.summary.blocked} 人</span></div>
          <table class="tbl" style="margin-top:8px"><thead><tr><th>姓名</th><th>结果</th><th>说明</th></tr></thead><tbody>
          ${(pre.candidates || []).map((c) => `<tr><td>${esc(c.name)}</td><td>${c.eligible ? badge("可释放", "green") : badge("不可释放", "red")}</td>
            <td class="small muted">${esc((c.messages || []).join("；") || "—")}</td></tr>`).join("")}</tbody></table>`;
      } catch (err) { toast(errText(err), "err"); }
    };
    m.foot.querySelector("[data-confirm]").onclick = async () => {
      const roomId = m.body.querySelector("[name=room_id]").value;
      if (!roomId) { toast("请选择房间", "err"); return; }
      const a = await auditDialog({ title: "确认释放房源", note: "释放后房源退回可安排，历史安排与变更记录完整保留。" });
      if (!a) return;
      try {
        await api.post(`/api/conferences/${conferenceId}/release/confirm`, {
          room_id: roomId, reason: a.audit.description || "释放房源",
          verification: { verified_no_actual_stay: true }, allow_locked: true, ...a.audit,
        });
        toast("房源已释放", "ok");
        m.close();
        load();
      } catch (err) { toast(errText(err), "err"); }
    };
  };

  const rulesDialog = async () => {
    const [pr, lo] = await Promise.all([api.get("/api/lodging/priority-rules"), api.get("/api/lodging/layer-order")]);
    const m = openModal({
      title: "分房设置", wide: true,
      html: `<div class="section-title">人员优先顺序（越靠上优先级越高；括号内为取值顺序，用“、”分隔）</div>
        <div id="rule-rows">${pr.rules.map((r, i) => `<div class="form-row" data-i="${i}">
          <label class="fld"><span>字段</span><input class="input" value="${esc(r.label || r.field)}" disabled></label>
          <label class="fld"><span>取值顺序</span><input class="input" name="order_${i}" value="${esc((r.order || []).join("、"))}" placeholder="如：正处、副处、科级"></label>
        </div>`).join("")}</div>
        <div class="grid c2" style="margin-top:10px">
          ${field("下层优化顺序", "layer", { options: lo.options.map((o) => ({ value: o.key, label: o.label })), value: lo.order[0] })}
          <div class="hint">下层优化只在入住人数最大化之后生效，不会牺牲已安排的床位。</div>
        </div>`,
      footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>保存设置</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = m.close;
    m.foot.querySelector("[data-ok]").onclick = async () => {
      const rules = pr.rules.map((r, i) => ({
        ...r, order: (m.body.querySelector(`[name="order_${i}"]`).value || "").split(/[、,，]/).map((s) => s.trim()).filter(Boolean),
      }));
      const first = m.body.querySelector("[name=layer]").value;
      const order = [first, ...lo.order.filter((k) => k !== first)];
      try {
        await api.put("/api/lodging/priority-rules", { rules });
        await api.put("/api/lodging/layer-order", { order });
        toast("分房设置已保存", "ok");
        m.close();
      } catch (err) { toast(errText(err), "err"); }
    };
  };

  await load();
  return { title: "房源与分房", crumb: `${conf?.name || ""} · 库存、分房与人工调整` };
}

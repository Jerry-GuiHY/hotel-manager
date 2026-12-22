import { api, qs } from "../api.js";
import { esc, toast, errText, openModal, auditDialog, field, collect, badge } from "../ui.js";
import { pageConference, currentConference } from "../session.js";

export async function mount(el, params) {
  const conferenceId = pageConference(params);
  if (!conferenceId) {
    el.innerHTML = `<section class="card"><div class="empty">请先在「会议管理」中新建会议</div></section>`;
    return { title: "房型与房源录入", crumb: "尚未选择会议" };
  }
  const conf = await currentConference();
  let types = [];
  let rooms = [];
  const load = async () => {
    [types, rooms] = await Promise.all([
      api.get(`/api/conferences/${conferenceId}/room-types`).then((d) => d.items || []),
      api.get(`/api/conferences/${conferenceId}/rooms`).then((d) => d.items || []),
    ]);
    draw();
  };
  const totalBeds = () => rooms.reduce((n, r) => n + Number(r.max_occupancy || 0), 0);

  el.innerHTML = `<div id="head"></div>
    <section class="card">
      <div class="card-head"><h3>房型</h3><span class="spacer"></span>
        <button class="btn sm primary" id="add-type">＋ 新增房型</button></div>
      <div class="bd" id="types"></div>
    </section>
    <section class="card">
      <div class="card-head"><h3>房间 / 房源</h3><span class="spacer"></span>
        <button class="btn sm" id="bulk">按数量批量生成房间</button>
        <button class="btn sm primary" id="add-room">＋ 新增房间</button></div>
      <div class="bd" id="rooms"></div>
    </section>`;

  const draw = () => {
    el.querySelector("#head").innerHTML = `<div class="stat-grid">
      <div class="stat"><div class="k">房型</div><div class="v">${types.length}</div></div>
      <div class="stat"><div class="k">房间</div><div class="v">${rooms.length}</div></div>
      <div class="stat"><div class="k">床位总数</div><div class="v">${totalBeds()}</div></div>
      <div class="stat"><div class="k">会议</div><div class="v sm">${esc(conf?.name || "—")}</div></div>
    </div>`;
    el.querySelector("#types").innerHTML = `<table class="tbl"><thead><tr><th>房型名称</th><th>编号</th>
      <th>最大入住</th><th>单住参考价</th><th>合住参考价</th><th>预留床位</th><th>房间数</th><th>备注</th><th></th></tr></thead><tbody>
      ${types.map((t) => `<tr><td><b>${esc(t.name)}</b></td><td class="mono">${esc(t.code)}</td>
        <td>${t.max_occupancy} 人</td><td>${t.price_single ?? "—"}</td><td>${t.price_shared ?? "—"}</td>
        <td>${t.reserved_beds || 0}</td><td>${rooms.filter((r) => r.room_type_id === t.room_type_id).length}</td>
        <td class="small">${esc(t.note || "—")}</td>
        <td><button class="btn sm" data-edit-type="${esc(t.room_type_id)}">编辑</button></td></tr>`).join("")
      || `<tr><td colspan="9"><div class="empty">尚未录入房型，点击右上角新增</div></td></tr>`}</tbody></table>`;
    el.querySelector("#rooms").innerHTML = `<table class="tbl"><thead><tr><th>酒店</th><th>楼栋</th><th>房号</th>
      <th>房型</th><th>容量</th><th>已安排</th><th>预留</th><th>住宿日期</th><th>备注</th><th></th></tr></thead><tbody>
      ${rooms.map((r) => `<tr><td>${esc(r.hotel || "—")}</td><td>${esc(r.building || "—")}</td>
        <td class="mono">${esc(r.room_no || r.internal_code)}</td><td>${esc(r.room_type_name || "")}</td>
        <td>${r.max_occupancy}</td><td>${r.assigned_count || 0}</td><td>${r.reserved_beds || 0}</td>
        <td class="small">${esc([r.stay_start, r.stay_end].filter(Boolean).join(" ~ ") || "—")}</td>
        <td class="small">${esc(r.note || "—")}</td>
        <td><button class="btn sm" data-edit-room="${esc(r.room_id)}">编辑</button></td></tr>`).join("")
      || `<tr><td colspan="10"><div class="empty">尚未录入房间；可以只录房型和数量，不填具体房号</div></td></tr>`}</tbody></table>`;
    el.querySelectorAll("[data-edit-type]").forEach((b) => { b.onclick = () => typeDialog(types.find((t) => t.room_type_id === b.dataset.editType)); });
    el.querySelectorAll("[data-edit-room]").forEach((b) => { b.onclick = () => roomDialog(rooms.find((r) => r.room_id === b.dataset.editRoom), types); });
  };

  const typeDialog = (t) => {
    let audit = null;
    const save = async () => {
      const d = collect(m.body);
      const payload = {
        name: d.name.trim(), code: d.code.trim(), max_occupancy: Number(d.max_occupancy || 1),
        price_single: d.price_single || null, price_shared: d.price_shared || null,
        reserved_beds: Number(d.reserved_beds || 0), note: d.note || null,
      };
      try {
        if (t) {
          if (!audit) audit = await auditDialog({ title: `修改房型：${t.name}` });
          if (!audit) return;
          await api.patch(`/api/room-types/${t.room_type_id}`, { ...payload, ...audit.audit });
        } else {
          await api.post(`/api/conferences/${conferenceId}/room-types`, payload);
        }
        toast(t ? "房型已更新" : "房型已新增", "ok");
        m.close();
        load();
      } catch (err) { toast(errText(err), "err"); }
    };
    const m = openModal({
      title: t ? `编辑房型 · ${t.name}` : "新增房型", wide: true,
      html: `<div class="grid c3">
          ${field("房型名称", "name", { required: true, value: t?.name || "", placeholder: "如：标准双人间" })}
          ${field("房型编号", "code", { required: true, value: t?.code || "", placeholder: "如：STD" })}
          ${field("最大入住人数", "max_occupancy", { type: "number", value: t?.max_occupancy ?? 2 })}
        </div>
        <div class="grid c3">
          ${field("单住参考价格", "price_single", { type: "number", value: t?.price_single ?? "" })}
          ${field("合住参考价格", "price_shared", { type: "number", value: t?.price_shared ?? "" })}
          ${field("预留床位", "reserved_beds", { type: "number", value: t?.reserved_beds ?? 0 })}
        </div>
        ${field("备注", "note", { value: t?.note || "" })}`,
      footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>保存</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = m.close;
    m.foot.querySelector("[data-ok]").onclick = save;
  };

  const roomDialog = (r, typeList) => {
    let audit = null;
    const m = openModal({
      title: r ? `编辑房间 · ${r.room_no || r.internal_code}` : "新增房间", wide: true,
      html: `<div class="grid c3">
          ${field("酒店 / 宿舍名称", "hotel", { value: r?.hotel || "", placeholder: "如：扬州会议中心" })}
          ${field("楼栋", "building", { value: r?.building || "" })}
          ${field("房型", "room_type_id", { options: typeList.map((t) => ({ value: t.room_type_id, label: `${t.name}（${t.max_occupancy}人）` })), value: r?.room_type_id || "", placeholder: "请选择" })}
        </div>
        <div class="grid c3">
          ${field("房号（可不填，系统自动编号）", "room_no", { value: r?.room_no || "" })}
          ${field("最大入住人数", "max_occupancy", { type: "number", value: r?.max_occupancy ?? "" })}
          ${field("备注", "note", { value: r?.note || "" })}
        </div>
        <details class="adv"><summary>高级设置（楼层、住宿日期、预留床位、排序）</summary>
          <div class="grid c3" style="margin-top:10px">
            ${field("楼层", "floor", { value: r?.floor || "" })}
            ${field("住宿开始日期", "stay_start", { type: "date", value: r?.stay_start || "" })}
            ${field("住宿结束日期", "stay_end", { type: "date", value: r?.stay_end || "" })}
            ${field("预留床位", "reserved_beds", { type: "number", value: r?.reserved_beds ?? 0 })}
            ${field("排序", "sort_order", { type: "number", value: r?.sort_order ?? 100 })}
            ${field("内部编号", "internal_code", { value: r?.internal_code || "" })}
          </div>
        </details>`,
      footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>保存</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = m.close;
    m.foot.querySelector("[data-ok]").onclick = async () => {
      const d = collect(m.body);
      if (!d.room_type_id) { toast("请选择房型", "err"); return; }
      const payload = {
        room_type_id: d.room_type_id, hotel: d.hotel || null, building: d.building || null,
        room_no: d.room_no || null, floor: d.floor || null,
        max_occupancy: d.max_occupancy ? Number(d.max_occupancy) : null,
        reserved_beds: Number(d.reserved_beds || 0),
        stay_start: d.stay_start || null, stay_end: d.stay_end || null,
        note: d.note || null, sort_order: Number(d.sort_order || 100),
        internal_code: d.internal_code || null,
      };
      try {
        if (r) {
          if (!audit) audit = await auditDialog({ title: `修改房间：${r.room_no || r.internal_code}` });
          if (!audit) return;
          await api.patch(`/api/rooms/${r.room_id}`, { ...payload, ...audit.audit });
        } else {
          await api.post(`/api/conferences/${conferenceId}/rooms`, payload);
        }
        toast(r ? "房间已更新" : "房间已新增", "ok");
        m.close();
        load();
      } catch (err) { toast(errText(err), "err"); }
    };
  };

  el.querySelector("#add-type").onclick = () => typeDialog(null);
  el.querySelector("#add-room").onclick = () => {
    if (!types.length) { toast("请先录入房型", "err"); return; }
    roomDialog(null, types);
  };
  el.querySelector("#bulk").onclick = () => {
    if (!types.length) { toast("请先录入房型", "err"); return; }
    const m = openModal({
      title: "按数量批量生成房间", wide: true,
      html: `<div class="grid c3">
          ${field("房型", "room_type_id", { options: types.map((t) => ({ value: t.room_type_id, label: t.name })), placeholder: "请选择" })}
          ${field("数量", "count", { type: "number", value: 5 })}
          ${field("起始房号", "start_no", { type: "number", value: 101 })}
        </div>
        <div class="grid c3">
          ${field("酒店 / 宿舍名称", "hotel", {})}
          ${field("楼栋", "building", {})}
          ${field("房号前缀（可留空）", "prefix", {})}
        </div>
        <div class="hint">生成规则：前缀 + 起始房号，按顺序递增；只需录入房型和数量时，可关闭“生成房号”仅登记数量。</div>`,
      footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>生成</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = m.close;
    m.foot.querySelector("[data-ok]").onclick = async () => {
      const d = collect(m.body);
      const count = Math.min(200, Math.max(1, Number(d.count || 1)));
      const prefix = (d.prefix || "").trim();
      const start = Number(d.start_no || 101);
      let ok = 0;
      for (let i = 0; i < count; i += 1) {
        try {
          await api.post(`/api/conferences/${conferenceId}/rooms`, {
            room_type_id: d.room_type_id, hotel: d.hotel || null, building: d.building || null,
            room_no: `${prefix}${start + i}`, internal_code: `${prefix}${start + i}`,
          });
          ok += 1;
        } catch { /* 单间冲突时跳过，最后汇总 */ }
      }
      toast(`已生成 ${ok} / ${count} 间`, ok === count ? "ok" : "warn");
      m.close();
      load();
    };
  };

  await load();
  return { title: "房型与房源录入", crumb: "酒店 / 楼栋 / 房型 / 房间，可按数量批量生成" };
}

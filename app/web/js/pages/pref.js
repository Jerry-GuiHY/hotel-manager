import { api } from "../api.js";
import { esc, toast, errText, openModal, auditDialog, field, optionsHTML, collect } from "../ui.js";

export const SINGLE_TEXT = { must_single: "必须单住", prefer_single: "优先单住", no_preference: "无特别要求" };

/**
 * 住宿意愿编辑弹窗。住宿意愿是会议专属信息，首次填写固化为原始意愿，后续修改只更新当前意愿。
 */
export async function prefForm({ participantId, name = "", roomTypes = [], onDone = null }) {
  const res = await api.get(`/api/participants/${participantId}/lodging-preference`);
  const cur = res.preference || {};
  let audit = null;
  if (res.preference) {
    audit = await auditDialog({ title: "修改住宿意愿", note: "原始意愿继续保留，仅更新当前意愿。" });
    if (!audit) return;
  }
  const rows = (cur.priorities?.length ? cur.priorities : [{ room_type_id: "", occupancy: "single" }]);
  const rowHTML = (x) => `<div class="flex pref-row" style="gap:8px;margin-bottom:6px">
    <select class="select prio-type">${optionsHTML(roomTypes.filter((t) => t.is_active)
    .map((t) => ({ value: t.room_type_id, label: `${t.name}（${t.code}）` })), x.room_type_id, "选择房型")}</select>
    <select class="select prio-occ"><option value="single" ${x.occupancy !== "shared" ? "selected" : ""}>单住</option>
      <option value="shared" ${x.occupancy === "shared" ? "selected" : ""}>合住</option></select>
    <button type="button" class="btn sm ghost del-row">移除</button></div>`;
  const m = openModal({
    title: `住宿意愿 · ${name}`, wide: true,
    html: `<div class="form-row">
        ${field("是否需要安排住宿", "needs_lodging", { options: [{ value: "1", label: "需要" }, { value: "0", label: "不需要（自行安排）" }], value: cur.needs_lodging === false ? "0" : "1" })}
        ${field("单住要求", "single_preference", { options: Object.entries(SINGLE_TEXT).map(([v, l]) => ({ value: v, label: l })), value: cur.single_preference || "no_preference" })}
      </div>
      <div class="form-row">
        ${field("是否接受合住", "accept_share", { options: [{ value: "1", label: "接受" }, { value: "0", label: "不接受" }], value: cur.accept_share === false ? "0" : "1" })}
        ${field("住宿开始", "stay_start", { type: "date", value: cur.stay_start || "" })}
        ${field("住宿结束", "stay_end", { type: "date", value: cur.stay_end || "" })}
      </div>
      <div class="fld"><span>房型及入住方式优先顺序（从高到低）</span><div id="prio-rows">${rows.map(rowHTML).join("")}</div>
        <button type="button" class="btn sm" id="add-prio">增加一项</button></div>
      <div class="fld"><span>明确拒绝的房型</span><div id="reject-box" class="flex wrap" style="gap:10px">${roomTypes.filter((t) => t.is_active).map((t) => `<label class="small"><input type="checkbox" class="reject-type" value="${esc(t.room_type_id)}" ${(cur.rejects || []).some((r) => r.room_type_id === t.room_type_id) ? "checked" : ""}> ${esc(t.name)}</label>`).join("") || '<span class="small muted">尚未录入房型</span>'}</div></div>
      ${field("特殊住宿要求", "special_needs", { type: "textarea", value: cur.special_needs || "" })}`,
    footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>保存意愿</button>`,
  });
  const bindDel = () => m.body.querySelectorAll(".del-row").forEach((b) => { b.onclick = () => b.closest(".pref-row").remove(); });
  bindDel();
  m.body.querySelector("#add-prio").onclick = () => {
    m.body.querySelector("#prio-rows").insertAdjacentHTML("beforeend", rowHTML({ room_type_id: "", occupancy: "single" }));
    bindDel();
  };
  m.foot.querySelector("[data-no]").onclick = m.close;
  m.foot.querySelector("[data-ok]").onclick = async () => {
    const priorities = [...m.body.querySelectorAll(".pref-row")].map((r) => ({
      room_type_id: r.querySelector(".prio-type").value, occupancy: r.querySelector(".prio-occ").value,
    })).filter((x) => x.room_type_id);
    const rejects = [...m.body.querySelectorAll(".reject-type:checked")].map((x) => ({ room_type_id: x.value, occupancy: "single" }));
    const data = collect(m.body);
    const payload = {
      needs_lodging: data.needs_lodging === "1", single_preference: data.single_preference,
      accept_share: data.accept_share === "1",
      stay_start: data.stay_start || null, stay_end: data.stay_end || null,
      priorities, rejects, special_needs: data.special_needs || null, ...(audit?.audit || {}),
    };
    try {
      await api.put(`/api/participants/${participantId}/lodging-preference`, payload);
      toast("住宿意愿已保存", "ok");
      m.close();
      if (onDone) onDone();
    } catch (err) { toast(errText(err), "err"); }
  };
}

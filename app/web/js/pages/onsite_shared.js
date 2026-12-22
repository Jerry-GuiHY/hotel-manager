import { api } from "../api.js";
import { esc, toast, errText, openModal, auditDialog, field, optionsHTML } from "../ui.js";

export async function conferenceOptions(selected) {
  const data = await api.get("/api/conferences");
  const items = data.items || [];
  const chosen = selected || items[0]?.conference_id || "";
  return {
    items,
    selected: chosen,
    html: `<select class="select" id="conf">${optionsHTML(items.map((c) => ({ value: c.conference_id, label: c.name })), chosen, "选择会议")}</select>`,
  };
}

const CHECKIN_FIELDS = [
  ["name", "姓名", true], ["phone", "手机号", false], ["org", "单位", false],
  ["checkin_code", "签到编码", false], ["checkin_time", "签到时间", false], ["note", "备注", false],
];
const STAY_FIELDS = [
  ["name", "姓名", true], ["phone", "手机号", false], ["org", "单位", false],
  ["hotel", "酒店", true], ["building", "楼栋", false], ["room_no", "房号", true],
  ["room_type", "实际房型", false], ["capacity", "物理容量", false],
  ["stay_start", "入住日期", false], ["stay_end", "退房日期", false],
  ["checkin_at", "入住时间", false], ["checkout_at", "退房时间", false],
  ["roommates", "合住人员", false], ["source", "信息来源", false],
];

function parseCodeMap(text) {
  const out = {};
  String(text || "").split(/\n|;/).forEach((line) => {
    const m = line.match(/^\s*([^=:：]+)\s*[=:：]\s*([a-z_]+)\s*$/i);
    if (m) out[m[1].trim()] = m[2].trim();
  });
  return out;
}

export function openImportWizard({ conferenceId, kind, onDone }) {
  const fields = kind === "checkin" ? CHECKIN_FIELDS : STAY_FIELDS;
  let batch = null;
  let sheets = [];
  let headers = [];
  let preview = null;
  let analysis = null;
  let headerStart = 1;
  const m = openModal({
    title: kind === "checkin" ? "导入签到表" : "导入酒店实际入住表",
    wide: true,
    html: `<div class="alert blue" style="margin-bottom:14px">导入只生成预览，管理员确认后才统一写入并产生一条审计事件；重复文件不会重复生成业务记录。</div>
      <label class="fld"><span>选择 Excel 文件（.xlsx / .xlsm）<b>*</b></span><input class="input" type="file" id="imp-file" accept=".xlsx,.xlsm"></label>
      <div id="imp-stage"></div>`,
    footer: `<button class="btn" data-close>取消</button><button class="btn primary" id="imp-next">上传并读取表头</button>`,
  });
  const stage = m.body.querySelector("#imp-stage");
  const next = m.foot.querySelector("#imp-next");
  m.foot.querySelector("[data-close]").onclick = m.close;

  next.onclick = async () => {
    const file = m.body.querySelector("#imp-file").files?.[0];
    if (!file) { toast("请选择文件", "err"); return; }
    const form = new FormData();
    form.append("file", file);
    next.disabled = true;
    try {
      batch = await api.upload(`/api/conferences/${conferenceId}/${kind}/import`, form);
      sheets = batch.sheet_names || [];
      if (batch.duplicate_of) toast("该文件此前已提交过，本次仍按新批次预览，提交时不会重复生成记录", "warn");
      await autoAnalyze();
      drawMapping();
      next.textContent = "预览匹配结果";
      next.onclick = doPreview;
    } catch (err) {
      toast(errText(err), "err");
    } finally { next.disabled = false; }
  };

  async function autoAnalyze(sheet = sheets[0]) {
    analysis = await api.get(`/api/ops-imports/${batch.batch_id}/analyze?sheet=${encodeURIComponent(sheet || "")}`);
    headerStart = analysis.header_start || 1;
    const headerRow = analysis.header_row || 1;
    await loadHeaders(sheet, headerRow, headerStart);
    return headerRow;
  }

  async function loadHeaders(sheet = sheets[0], headerRow = 1, start = headerStart) {
    const data = await api.get(`/api/ops-imports/${batch.batch_id}/headers?sheet=${encodeURIComponent(sheet)}&header_row=${headerRow}&header_start=${start}`);
    headers = data.headers || [];
  }

  function drawMapping() {
    const headerRow = analysis?.header_row || 1;
    const unmapped = analysis?.unmapped || [];
    const ambiguous = analysis?.ambiguous || [];
    stage.innerHTML = `
      <div class="form-row">
        ${field("工作表", "sheet", { options: sheets, value: sheets[0] })}
        ${field("表头起始行", "header_start", { type: "number", value: headerStart })}
        ${field("表头行", "header_row", { type: "number", value: headerRow })}
      </div>
      ${analysis ? `<div class="alert ${analysis.requires_manual_review ? "" : "blue"}" style="margin-bottom:10px">
        ${esc(analysis.review_message || "")}
        ${analysis.merged_ranges?.length ? `<div class="small muted">已识别合并单元格 ${analysis.merged_ranges.length} 处，多级表头已合并为“上级 / 字段”。</div>` : ""}
      </div>` : ""}
      ${unmapped.length || ambiguous.length ? `<div class="card" style="margin-bottom:10px"><div class="bd">
        <b class="small">需要人工核实（系统不猜测业务含义）</b>
        <div class="small muted" style="margin-top:6px">${unmapped.map((u) => `未识别列 ${esc(u.column)}「${esc(u.label)}」`).concat(ambiguous.map((a) => `相似列 ${esc(a.column)}「${esc(a.label)}」→ ${esc(a.field)}`)).join("<br>")}</div>
        <div class="hint">可保留为未映射列，或在下方手工映射到标准字段；无法确认的内容不会写入正式数据。</div>
      </div></div>` : ""}
      <div class="form-row">
        ${fields.map(([key, label, req]) => `<label class="fld"><span>${label}${req ? "<b>*</b>" : ""}</span>
          <select class="select" data-map="${key}"><option value="">未映射</option>
          ${headers.map((h) => `<option value="${esc(h)}">${esc(h)}</option>`).join("")}</select></label>`).join("")}
      </div>
      ${kind === "checkin" ? `<label class="fld"><span>签到编码含义（由管理员确认，每行“编码=状态”）<b>*</b></span>
        <textarea name="code_map" rows="3">1=checked_in
0=not_checked_in</textarea>
        <div class="hint">状态取值：checked_in（已签到）、not_checked_in（未签到）。程序不猜测编码含义。</div></label>` : ""}
      <div id="imp-preview"></div>`;
    // 先用自动识别映射，管理员仍可在下拉框修改
    stage.querySelectorAll("[data-map]").forEach((sel) => {
      const key = sel.dataset.map;
      const suggested = analysis?.suggested_mapping?.[key];
      if (suggested && headers.includes(suggested)) { sel.value = suggested; return; }
      const norm = (s) => String(s || "").replace(/\s|　/g, "").toLowerCase();
      const hit = headers.find((h) => {
        const n = norm(h);
        return n === key || n.includes({ name: "姓名", phone: "手机", org: "单位", hotel: "酒店",
          building: "楼栋", room_no: "房号", room_type: "房型", capacity: "容量", stay_start: "入住",
          stay_end: "退房", checkin_at: "入住时间", checkout_at: "退房时间", roommates: "合住",
          checkin_code: "签到", note: "备注", source: "来源" }[key] || key);
      });
      if (hit) sel.value = hit;
    });
    stage.querySelectorAll("select[name=sheet], input[name=header_row], input[name=header_start]").forEach((el) => {
      el.onchange = async () => {
        const sheet = stage.querySelector("[name=sheet]").value;
        headerStart = Number(stage.querySelector("[name=header_start]").value) || 1;
        const row = Number(stage.querySelector("[name=header_row]").value) || 1;
        await loadHeaders(sheet, row, headerStart);
        if (el.name === "sheet") await autoAnalyze(sheet).catch(() => {});
        drawMapping();
      };
    });
  }

  async function doPreview() {
    const mapping = {};
    stage.querySelectorAll("[data-map]").forEach((sel) => { if (sel.value) mapping[sel.dataset.map] = sel.value; });
    if (!mapping.name) { toast("必须映射姓名列", "err"); return; }
    const sheet = stage.querySelector("[name=sheet]").value;
    const headerRow = Number(stage.querySelector("[name=header_row]").value) || 1;
    const header_start = Number(stage.querySelector("[name=header_start]")?.value) || headerRow;
    const codeMap = kind === "checkin" ? parseCodeMap(stage.querySelector("[name=code_map]").value) : {};
    if (kind === "checkin" && !Object.keys(codeMap).length) { toast("请确认签到编码含义", "err"); return; }
    next.disabled = true;
    try {
      preview = await api.post(`/api/ops-imports/${batch.batch_id}/preview`, {
        sheet, header_row: headerRow, header_start, mapping, code_map: codeMap,
      });
      renderPreview(sheet, headerRow, mapping, codeMap, header_start);
      next.textContent = "确认写入";
      next.onclick = commit;
    } catch (err) {
      toast(errText(err), "err");
    } finally { next.disabled = false; }
  }

  function renderPreview(sheet, headerRow, mapping, codeMap, header_start) {
    const s = preview.summary || {};
    const isCheckin = kind === "checkin";
    stage.innerHTML = `
      <div class="flex wrap" style="gap:8px;margin:12px 0">
        <span class="chip">总行 ${s.total || 0}</span>
        <span class="chip">匹配 ${s.matched || 0}</span>
        <span class="chip">未匹配 ${s.unmatched || 0}</span>
        <span class="chip">身份疑问 ${s.ambiguous || 0}</span>
        ${isCheckin ? `<span class="chip">将签到 ${s.to_checkin || 0}</span><span class="chip">将撤销 ${s.to_revoke || 0}</span><span class="chip">无需变更 ${s.skip || 0}</span>`
          : `<span class="chip">将新增 ${s.create || 0}</span><span class="chip">重复跳过 ${s.duplicate || 0}</span>`}
      </div>
      <div class="alert" style="margin-bottom:10px">请逐行核对匹配结果；未匹配、重名或身份存疑的行建议排除，进入待核实。确认后整批统一写入审计记录。</div>
      <table class="tbl"><thead><tr><th><input type="checkbox" id="imp-all" checked></th><th>行</th><th>姓名</th><th>单位</th><th>房号</th><th>匹配</th><th>拟处理</th><th>说明</th></tr></thead>
        <tbody>${(preview.rows || []).map((r) => `<tr>
          <td><input type="checkbox" data-include="${r.row_no}" ${r.match_state === "matched" ? "checked" : ""}></td>
          <td>${r.row_no}</td><td>${esc(r.name || "—")}</td><td>${esc(r.org || "—")}</td><td>${esc(r.room_no || "—")}</td>
          <td>${esc(r.match_state)}</td><td>${esc(r.action)}</td><td class="small">${esc([r.reason, ...(r.issues || [])].filter(Boolean).join("；"))}</td></tr>`).join("")}</tbody></table>`;
    stage.querySelector("#imp-all").onchange = (e) => {
      stage.querySelectorAll("[data-include]").forEach((x) => { x.checked = e.target.checked; });
    };
    // 保存当前参数，提交时复用
    stage._params = { sheet, header_row: headerRow, header_start, mapping, code_map: codeMap };
  }

  async function commit() {
    const audit = await auditDialog({
      title: kind === "checkin" ? "确认写入签到结果" : "确认写入实际入住记录",
      note: "本批次将统一写入一条审计事件；未匹配或身份存疑人员不会静默覆盖已有信息。",
    });
    if (!audit) return;
    const p = stage._params;
    const rows = [...stage.querySelectorAll("[data-include]")].map((x) => ({
      row_no: Number(x.dataset.include), include: x.checked,
    }));
    next.disabled = true;
    try {
      const res = await api.post(`/api/ops-imports/${batch.batch_id}/commit`, {
        sheet: p.sheet, header_row: p.header_row, header_start: p.header_start, mapping: p.mapping, code_map: p.code_map,
        rows, ...audit.audit,
      });
      const sum = res.summary || {};
      toast(`导入完成：${Object.entries(sum).map(([k, v]) => `${k} ${v}`).join("，")}`, "ok");
      m.close();
      if (onDone) onDone();
    } catch (err) {
      toast(errText(err), "err");
    } finally { next.disabled = false; }
  }
}

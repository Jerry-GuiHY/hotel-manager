import { api } from "../api.js";
import { esc, toast, errText, openModal, field, optionsHTML } from "../ui.js";
import { pageConference } from "../session.js";

const state = {
  cid: "", templates: [], presets: [], fields: [], roomTypes: [], participants: [],
  template: null, columns: [], sort: [], groups: [], scope: "all", selectedIds: [], seq: "",
  preview: null, exporting: false,
};
let rootEl = null;

const PRESET_ORDER = [
  "participant_all", "participant_province", "key_reception", "lodging_master",
  "lodging_satisfied", "lodging_coordinate", "lodging_self", "lodging_shared",
  "checkin_list", "room_inventory", "task_list", "change_log", "expert_db", "org_db",
];

export async function mount(el, params) {
  state.cid = pageConference(params);
  state.seq = params?.query?.get("seq") || "";
  el.innerHTML = `<section class="card">
    <div class="toolbar">
      <button class="btn sm" id="refresh">刷新模板</button>
      <button class="btn sm" id="save-tpl">另存为模板</button>
      <span class="spacer"></span><span class="small muted" id="mode-tip">预设报表 ${PRESET_ORDER.length} 个</span>
    </div>
    <div class="bd">
      <div class="grid c2">
        <div><h3 style="margin:0 0 8px;font-size:15px">预设报表</h3><div id="presets" class="grid c3"></div></div>
        <div><h3 style="margin:0 0 8px;font-size:15px">自定义模板</h3><div id="customs"></div></div>
      </div>
    </div>
  </section>
  <section class="card" style="margin-top:14px">
    <div class="toolbar"><b id="current-title">选择报表</b>
      <span class="chip" id="row-chip">0 人</span>
      <span class="spacer"></span>
      <select class="select" id="scope"><option value="all">全部人员</option><option value="selected">手动选中人员</option></select>
      <input class="input" id="seq" placeholder="历史序号（可选）" style="width:150px" value="${esc(state.seq)}">
      <button class="btn primary" id="preview">生成预览</button>
      <button class="btn" id="excel">导出 Excel</button>
      <button class="btn" id="pdf">导出 PDF</button>
    </div>
    <div class="bd">
      <div id="people-box" style="display:none;margin-bottom:10px">
        <label class="fld"><span>选中人员（可多选）</span><select class="select" id="people" multiple size="6"></select></label>
      </div>
      <div class="grid c2">
        <div><h3 style="margin:0 0 6px;font-size:14px">字段、列顺序与列标题</h3>
          <div class="list-pick" id="field-list" style="max-height:300px"></div>
        </div>
        <div>
          <h3 style="margin:0 0 6px;font-size:14px">排序与分类</h3>
          <div id="sort-list"></div>
          <button class="btn sm" id="add-sort">＋ 增加排序</button>
          <div class="fld" style="margin-top:10px"><span>分类字段（最多三级）</span>
            <div class="grid c3" style="gap:6px">
              <select class="select" id="group-1"></select>
              <select class="select" id="group-2"></select>
              <select class="select" id="group-3"></select>
            </div></div>
          <label class="fld"><span>Sheet 方式</span><select class="select" id="sheet-mode">
            <option value="single">单 Sheet</option><option value="multi">每个分类一个 Sheet</option>
            <option value="separate">每个分类独立文件（打包 zip）</option></select></label>
          <div class="grid c2" style="margin-top:6px">
            <label class="fld"><span>表头底色</span><input class="input" id="header-fill" value="1F4E79" placeholder="1F4E79"></label>
            <label class="fld"><span>表头文字</span><input class="input" id="header-font" value="FFFFFF" placeholder="FFFFFF"></label>
          </div>
          <label class="fld"><span>导出标题（可选）</span><input class="input" id="title" placeholder="留空使用报表名称"></label>
          <label class="fld"><span>PDF 方向</span><select class="select" id="orientation">
            <option value="portrait">A4 纵向</option><option value="landscape">A4 横向</option></select></label>
          <label class="fld"><span><input type="checkbox" id="show-phone"> PDF 显示联系方式</span></label>
          <label class="fld"><span><input type="checkbox" id="include-note"> 包含人员备注（对外报表默认不导出）</span></label>
        </div>
      </div>
    </div>
  </section>
  <section class="card" style="margin-top:14px"><div class="toolbar"><b>预览</b><span class="spacer"></span>
    <button class="btn sm" id="full">全屏预览</button>
    <span class="small muted" id="preview-note">尚未生成</span></div><div class="bd" id="preview-box">
    <div class="empty">选择模板后点击“生成预览”。</div></div></section>
  <section class="card" style="margin-top:14px"><div class="toolbar"><b>最近导出</b></div>
    <div class="bd tight" id="export-list"><div class="empty">暂无导出</div></div></section>`;

  el.querySelector("#refresh").onclick = () => loadTemplates(el);
  el.querySelector("#scope").onchange = (e) => {
    state.scope = e.target.value;
    el.querySelector("#people-box").style.display = state.scope === "selected" ? "" : "none";
  };
  el.querySelector("#add-sort").onclick = () => { state.sort.push({ key: state.columns.find((c) => c.checked)?.key || "province", direction: "asc" }); drawSort(el); };
  el.querySelector("#preview").onclick = () => doPreview(el);
  el.querySelector("#full").onclick = () => fullPreview();
  el.querySelector("#excel").onclick = () => doExport(el, "xlsx");
  el.querySelector("#pdf").onclick = () => doExport(el, "pdf");
  el.querySelector("#save-tpl").onclick = () => saveTemplate(el);
  await reloadAll(el);
  if (params?.query?.get("preview") === "1" && state.template) await doPreview(el);
  return { title: "报表导出", crumb: "选择模板、调整字段与分类，导出 Excel / PDF" };

  async function reloadAll(root) {
    if (!state.cid) { root.querySelector("#presets").innerHTML = `<div class="empty">请先新建会议</div>`; return; }
    const [tpl, fld, people, exports] = await Promise.all([
      api.get(`/api/conferences/${state.cid}/reports/templates`),
      api.get(`/api/conferences/${state.cid}/reports/fields`),
      api.get(`/api/conferences/${state.cid}/participants`),
      api.get(`/api/conferences/${state.cid}/exports`),
    ]);
    state.templates = tpl.items || [];
    state.presets = tpl.presets || [];
    state.fields = fld.items || [];
    state.roomTypes = fld.room_types || [];
    state.participants = people.items || [];
    drawPresets(root);
    drawCustoms(root);
    drawPeople(root);
    drawExports(root, exports.items || []);
    if (!state.template) await selectTemplate(root, state.templates.find((t) => t.code === "participant_all") || state.templates[0]);
    else await drawTemplate(root);
  }

  function drawPresets(root) {
    const items = PRESET_ORDER.map((code) => state.templates.find((t) => t.code === code))
      .filter(Boolean);
    root.querySelector("#presets").innerHTML = items.map((t) => `<button class="btn sm" data-tpl="${esc(t.template_id)}"
      style="justify-content:flex-start;text-align:left">${esc(t.name)}</button>`).join("");
    root.querySelectorAll("[data-tpl]").forEach((b) => {
      b.onclick = () => selectTemplate(root, state.templates.find((t) => t.template_id === b.dataset.tpl));
    });
  }

  function drawCustoms(root) {
    const customs = state.templates.filter((t) => !t.is_preset);
    root.querySelector("#customs").innerHTML = customs.length ? customs.map((t) => `<div class="it" style="padding:8px 0;border-bottom:1px solid var(--line)">
      <button class="btn sm" data-ctpl="${esc(t.template_id)}">${esc(t.name)}</button>
      <button class="btn sm" data-copy="${esc(t.template_id)}">复制</button>
      <button class="btn sm danger" data-del="${esc(t.template_id)}">停用</button></div>`).join("")
      : `<div class="empty">尚未保存自定义模板。选择预设调整后可“另存为模板”。</div>`;
    root.querySelectorAll("[data-ctpl]").forEach((b) => b.onclick = () => selectTemplate(root, state.templates.find((t) => t.template_id === b.dataset.ctpl)));
    root.querySelectorAll("[data-copy]").forEach((b) => b.onclick = async () => {
      try { const r = await api.post(`/api/reports/templates/${b.dataset.copy}/copy`); toast("已复制模板", "ok"); await loadTemplates(root); selectTemplate(root, r); }
      catch (err) { toast(errText(err), "err"); }
    });
    root.querySelectorAll("[data-del]").forEach((b) => b.onclick = async () => {
      try { await api.del(`/api/reports/templates/${b.dataset.del}`); toast("已停用模板", "ok"); state.template = null; await loadTemplates(root); }
      catch (err) { toast(errText(err), "err"); }
    });
  }

  function drawPeople(root) {
    root.querySelector("#people").innerHTML = state.participants.map((p) =>
      `<option value="${esc(p.participant_id)}">${esc(p.name)} · ${esc(p.org_name_snapshot || "单位未填")} · ${esc(p.province || "")}</option>`).join("");
  }

  function drawExports(root, items) {
    root.querySelector("#export-list").innerHTML = items.length ? `<table class="tbl"><thead><tr>
      <th>时间</th><th>报表</th><th>格式</th><th>行数</th><th>范围</th><th>文件</th></tr></thead><tbody>
      ${items.map((x) => `<tr><td class="small">${esc(x.created_at)}</td><td>${esc(x.name)}</td>
        <td>${esc(x.format)}</td><td>${x.row_count}</td><td>${x.scope_kind === "history" ? "历史" : "当前"}</td>
        <td><a href="${esc(x.download_url)}">下载</a></td></tr>`).join("")}</tbody></table>`
      : `<div class="empty" style="padding:18px">暂无导出</div>`;
  }

  async function loadTemplates(root) {
    const tpl = await api.get(`/api/conferences/${state.cid}/reports/templates`);
    state.templates = tpl.items || [];
    drawPresets(root); drawCustoms(root);
    toast("模板已刷新", "ok");
  }

  async function selectTemplate(root, tpl) {
    if (!tpl) return;
    rootEl = root;
    state.template = tpl;
    const config = tpl.config || {};
    let baseColumns = [];
    try {
      const res = await api.post(`/api/conferences/${state.cid}/reports/preview`, {
        template_id: tpl.template_id, params: { scope: "all", fields: [], preview_rows: 1 },
      });
      baseColumns = res.columns || [];
    } catch (err) {
      toast("读取模板字段失败：" + errText(err), "err");
    }
    const labels = config.labels || {};
    state.columns = baseColumns.map((c) => ({
      key: c.key, label: labels[c.key] || c.label, width: c.width || 12, checked: true,
    }));
    // 自定义字段即使不在预设列中也可加入导出
    state.fields.filter((f) => f.custom && !state.columns.some((c) => c.key === f.key)).forEach((f) => {
      state.columns.push({ key: f.key, label: labels[f.key] || f.label, width: f.width || 12, checked: false });
    });
    const configured = config.fields || [];
    if (configured.length) {
      const byKey = new Map(state.columns.map((c) => [c.key, c]));
      state.columns = configured.map((k) => byKey.get(k)).filter(Boolean)
        .concat(state.columns.filter((c) => !configured.includes(c.key)));
    }
    // 备注默认不导出，但保留为可选列，勾选“包含备注”后可用
    if (!state.columns.some((c) => c.key === "note")) {
      state.columns.push({ key: "note", label: "备注", width: 30, checked: false });
    }
    state.sort = config.sort_by || [];
    state.groups = config.group_by || [];

    drawTemplate(root);
    state.preview = null;
    root.querySelector("#preview-box").innerHTML = `<div class="empty">已选择“${esc(tpl.name)}”，点击“生成预览”。</div>`;
  }

  function defaultFields(code) {
    if (code === "room_inventory") return ["hotel", "room_type", "rooms", "beds", "planned_rooms", "actual_rooms", "free_beds", "releasable_beds"];
    if (code === "lodging_shared") return ["pair", "hotel", "room_no", "name", "roommate", "relation"];
    if (code === "checkin_list") return ["seq", "name", "org", "checkin_at", "method"];
    if (code === "stay_list") return ["seq", "guest", "name", "hotel", "room_no", "stay_start", "verify"];
    if (code === "discrepancy_list") return ["seq", "code", "severity", "name", "room", "detail", "status"];
    if (code === "task_list") return ["seq", "title", "category", "name", "priority", "status", "assignee", "due_at"];
    if (code === "change_log") return ["seq", "time", "type", "category", "operator", "description", "items"];
    if (code === "expert_db") return ["seq", "name", "gender", "phone", "org", "province", "position", "title", "status"];
    if (code === "org_db") return ["seq", "name", "province", "city", "org_type", "contact", "phone", "status"];
    return ["seq", "name", "org", "province", "position", "phone", "attendance", "lodging_status",
            "hotel", "room_no", "room_type", "classification"];
  }

  function drawTemplate(root) {
    if (!state.template) return;
    root.querySelector("#current-title").textContent = state.template.name + (state.template.is_preset ? "（预设）" : "（自定义）");
    root.querySelector("#row-chip").textContent = `${state.participants.length} 名有效人员`;
    drawFields(root);
    drawSort(root);
    drawGroups(root);
  }

  function drawGroups(root) {
    const cols = state.columns.filter((c) => c.checked);
    [1, 2, 3].forEach((n) => {
      const sel = root.querySelector(`#group-${n}`);
      if (!sel) return;
      const current = state.groups[n - 1] || "";
      sel.innerHTML = `<option value="">不分组</option>` + cols.map((c) =>
        `<option value="${esc(c.key)}" ${c.key === current ? "selected" : ""}>${esc(c.label)}</option>`).join("");
    });
  }

  function collectGroups() {
    const picked = [1, 2, 3].map((n) => rootEl.querySelector(`#group-${n}`)?.value || "").filter(Boolean);
    return [...new Set(picked)];
  }

  function drawFields(root) {
    const list = root.querySelector("#field-list");
    list.innerHTML = state.columns.map((c, i) => `<div class="it" data-idx="${i}">
      <input type="checkbox" data-check="${i}" ${c.checked ? "checked" : ""}>
      <span class="small" style="min-width:80px">${esc(c.label)}</span>
      <input class="input" data-label="${i}" value="${esc(c.label)}" style="width:130px">
      <input class="input" data-width="${i}" type="number" value="${c.width}" style="width:64px">
      <button class="btn sm" data-up="${i}">↑</button><button class="btn sm" data-down="${i}">↓</button>
    </div>`).join("");
    list.querySelectorAll("[data-check]").forEach((x) => x.onchange = () => { state.columns[+x.dataset.check].checked = x.checked; });
    list.querySelectorAll("[data-label]").forEach((x) => x.onchange = () => { state.columns[+x.dataset.label].label = x.value; });
    list.querySelectorAll("[data-width]").forEach((x) => x.onchange = () => { state.columns[+x.dataset.width].width = +x.value || 12; });
    list.querySelectorAll("[data-up]").forEach((x) => x.onclick = () => moveColumn(+x.dataset.up, -1, root));
    list.querySelectorAll("[data-down]").forEach((x) => x.onclick = () => moveColumn(+x.dataset.down, 1, root));
  }

  function moveColumn(index, delta, root) {
    const target = index + delta;
    if (target < 0 || target >= state.columns.length) return;
    [state.columns[index], state.columns[target]] = [state.columns[target], state.columns[index]];
    drawFields(root);
  }

  function drawSort(root) {
    const box = root.querySelector("#sort-list");
    box.innerHTML = state.sort.map((s, i) => `<div class="flex" style="gap:6px;margin-bottom:6px">
      <select class="select" data-sort-key="${i}">${sortedFieldOptions(s.key)}</select>
      <select class="select" data-sort-dir="${i}" style="width:100px">
        <option value="asc" ${s.direction === "asc" ? "selected" : ""}>升序</option>
        <option value="desc" ${s.direction === "desc" ? "selected" : ""}>降序</option></select>
      <button class="btn sm danger" data-sort-del="${i}">删除</button></div>`).join("") || `<div class="hint">未设置排序，按报表默认顺序。</div>`;
    box.querySelectorAll("[data-sort-key]").forEach((x) => x.onchange = () => { state.sort[+x.dataset.sortKey].key = x.value; });
    box.querySelectorAll("[data-sort-dir]").forEach((x) => x.onchange = () => { state.sort[+x.dataset.sortDir].direction = x.value; });
    box.querySelectorAll("[data-sort-del]").forEach((x) => x.onclick = () => { state.sort.splice(+x.dataset.sortDel, 1); drawSort(root); });
  }

  function sortedFieldOptions(selected) {
    return state.columns.filter((c) => c.checked).map((c) =>
      `<option value="${esc(c.key)}" ${c.key === selected ? "selected" : ""}>${esc(c.label)}</option>`).join("");
  }

  function payload(extra = {}) {
    const fields = state.columns.filter((c) => c.checked).map((c) => c.key);
    const labels = {};
    state.columns.filter((c) => c.checked).forEach((c) => { if (c.label) labels[c.key] = c.label; });
    const scope = state.scope;
    const people = [...rootSelect("people").selectedOptions].map((o) => o.value);
    return {
      template_id: state.template?.template_id,
      params: {
        scope, participant_ids: scope === "selected" ? people : [],
        fields, labels,
        widths: Object.fromEntries(state.columns.filter((c) => c.checked).map((c) => [c.key, c.width])),
        sort_by: state.sort, group_by: state.groups,
        header_fill: rootValue("header-fill"), header_font: rootValue("header-font"),
        title: rootValue("title"), orientation: rootValue("orientation"),
        show_phone: rootSelect("show-phone").checked, seq: rootValue("seq") || undefined,
        include_note: rootSelect("include-note")?.checked || false,
        ...extra,
      },
    };
  }

  function rootSelect(id) { return rootEl.querySelector("#" + id); }
  function rootValue(id) { return rootEl.querySelector("#" + id)?.value || ""; }

  async function doPreview(root) {
    rootEl = root;
    if (!state.template) { toast("请先选择报表模板", "err"); return; }
    state.groups = collectGroups();
    state.scope = rootValue("scope");
    const body = payload();
    body.params.format = "xlsx";
    try {
      root.querySelector("#preview-note").textContent = "正在按统一口径计算…";
      const res = await api.post(`/api/conferences/${state.cid}/reports/preview`, body);
      state.preview = res;
      renderPreview(root, res);
    } catch (err) {
      root.querySelector("#preview-note").textContent = "预览失败";
      root.querySelector("#preview-box").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
    }
  }

  function colWidth(c) {
    return Math.max(84, Math.round((Number(c.width) || 12) * 9));
  }

  function tableHTML(res, { full = false } = {}) {
    const cols = res.columns || [];
    const rows = res.rows || [];
    const width = cols.reduce((s, c) => s + colWidth(c), 0);
    const nameKey = cols.find((c) => c.key === "name" || c.key === "guest")?.key;
    return `<div class="preview-wrap" style="${full ? "max-height:72vh" : "max-height:460px"}">
      <table class="tbl preview-tbl" style="min-width:${width}px;table-layout:fixed">
        <colgroup>${cols.map((c) => `<col style="width:${colWidth(c)}px">`).join("")}</colgroup>
        <thead><tr>${cols.map((c) => `<th class="${c.key === nameKey ? "stick-col" : ""}">${esc(c.label)}</th>`).join("")}</tr></thead>
        <tbody>${rows.map((r) => `<tr>${cols.map((c) => `<td class="small ${c.key === nameKey ? "stick-col" : ""}" title="${esc(r[c.key] ?? "")}">${esc(r[c.key] ?? "")}</td>`).join("")}</tr>`).join("")
          || `<tr><td colspan="${cols.length || 1}"><div class="empty">无数据</div></td></tr>`}</tbody></table></div>`;
  }

  function fullPreview() {
    if (!state.preview) { toast("请先生成预览", "err"); return; }
    const m = openModal({
      title: `全屏预览 · ${state.preview.name || state.template?.name || "报表"}`,
      wide: true,
      html: `${tableHTML(state.preview, { full: true })}
        <div class="hint" style="margin-top:8px">共 ${state.preview.total} 行，此处显示前 ${(state.preview.rows || []).length} 行；表头与姓名列固定，可横向滚动查看全部字段。</div>`,
      footer: `<button class="btn" data-close>关闭</button>`,
    });
    m.foot.querySelector("[data-close]").onclick = m.close;
  }

  function renderPreview(root, res) {
    const cols = res.columns || [];
    root.querySelector("#preview-note").textContent = `共 ${res.total} 行，预览前 ${(res.rows || []).length} 行 · 数据时点 ${res.is_history ? "历史 " + res.as_of : "当前"}`;
    root.querySelector("#row-chip").textContent = `${res.total} 人`;
    root.querySelector("#preview-box").innerHTML = `
      ${(res.problems || []).length ? `<div class="alert red" style="margin-bottom:10px">${res.problems.map((p) => esc(p.message)).join("<br>")}</div>` : ""}
      ${(res.warnings || []).length ? `<div class="alert" style="margin-bottom:10px">${res.warnings.map(esc).join("<br>")}</div>` : ""}
      ${tableHTML(res)}
      <div class="flex wrap" style="gap:8px;margin-top:10px">${Object.entries(res.totals || {}).map(([k, v]) => `<span class="chip">${esc(k)} <b>${esc(v)}</b></span>`).join("")}</div>
      <div class="hint" style="margin-top:8px">当前 ${cols.length} 个字段，表头与姓名列固定，窄屏可横向滚动；导出前会检查纸张方向与列宽。</div>
      ${(res.sections || []).length ? `<div class="hint">分类：${res.sections.map((s) => esc(s.title) + `（${s.count}）`).join("；")}</div>` : ""}`;
  }

  async function precheckPdf(root) {
    const cols = state.columns.filter((c) => c.checked);
    const orientation = rootValue("orientation");
    const widthPx = cols.reduce((s, c) => s + colWidth(c), 0);
    const showPhone = rootSelect("show-phone").checked;
    const problems = [];
    if (cols.length > 7 && orientation === "portrait") problems.push(`共 ${cols.length} 个字段，A4 纵向可能挤压成多页或截断，建议改为 A4 横向`);
    if (widthPx > 1100) problems.push(`字段合计宽度约 ${widthPx}px，超出单页可排宽度，建议减少字段或改用横向`);
    const m = openModal({
      title: "PDF 导出前检查",
      html: `<dl class="kv"><dt>纸张方向</dt><dd>${orientation === "portrait" ? "A4 纵向" : "A4 横向"}</dd>
        <dt>字段数量</dt><dd>${cols.length} 个</dd>
        <dt>预计列宽</dt><dd>约 ${widthPx}px</dd>
        <dt>联系方式</dt><dd>${showPhone ? "包含手机号等联系方式（内部报表）" : "已隐藏手机号等联系方式（对外报表默认）"}</dd></dl>
        ${problems.length ? `<div class="alert" style="margin-top:10px">${problems.map(esc).join("<br>")}</div>` : `<div class="alert blue" style="margin-top:10px">检查通过，可以导出。</div>`}`,
      footer: `<button class="btn" data-no>取消</button>
        ${problems.length && orientation === "portrait" ? `<button class="btn primary" data-fix>改为横向并导出</button>` : ""}
        <button class="btn ${problems.length ? "" : "primary"}" data-ok>按当前设置导出</button>`,
    });
    return new Promise((resolve) => {
      m.foot.querySelector("[data-no]").onclick = () => { m.close(); resolve(false); };
      const fix = m.foot.querySelector("[data-fix]");
      if (fix) fix.onclick = () => { root.querySelector("#orientation").value = "landscape"; m.close(); resolve(true); };
      m.foot.querySelector("[data-ok]").onclick = () => { m.close(); resolve(true); };
    });
  }

  async function doExport(root, fmt) {
    rootEl = root;
    if (!state.template) { toast("请先选择报表模板", "err"); return; }
    state.groups = collectGroups();
    state.scope = rootValue("scope");
    if (fmt === "pdf") {
      const ok = await precheckPdf(root);
      if (!ok) return;
    }
    const body = payload({ format: fmt, sheet_mode: rootValue("sheet-mode") });
    try {
      root.querySelector("#preview-note").textContent = "正在生成标准文件…";
      const res = await api.post(`/api/conferences/${state.cid}/reports/export`, body);
      toast(`已生成 ${res.format.toUpperCase()}：${res.filename}`, "ok");
      const a = document.createElement("a");
      a.href = `/api/exports/${res.export_id}/download`;
      a.download = res.filename;
      a.click();
      root.querySelector("#preview-note").textContent = `已导出 ${res.row_count} 行 · ${res.scope === "history" ? "历史时点 " + res.as_of : "当前数据"}`;
      const list = await api.get(`/api/conferences/${state.cid}/exports`);
      drawExports(root, list.items || []);
    } catch (err) {
      toast(errText(err), "err");
      root.querySelector("#preview-note").textContent = "导出失败";
    }
  }

  function saveTemplate(root) {
    if (!state.template) { toast("请先选择模板", "err"); return; }
    rootEl = root;
    const m = openModal({
      title: "另存为报表模板",
      html: `${field("模板名称", "name", { required: true, value: state.template.name + "（自定义）" })}
        <div class="hint">保存当前字段、列顺序、列标题、排序、分类与筛选设置；预设模板本身不会被修改。</div>`,
      footer: `<button class="btn" data-no>取消</button><button class="btn primary" data-ok>保存</button>`,
    });
    m.foot.querySelector("[data-no]").onclick = m.close;
    m.foot.querySelector("[data-ok]").onclick = async () => {
      const name = m.body.querySelector('[name="name"]').value.trim();
      if (!name) { toast("请填写模板名称", "err"); return; }
      const base = state.template.is_preset ? state.template.code : (state.template.base_code || state.template.code);
      try {
        const r = await api.post(`/api/conferences/${state.cid}/reports/templates`, {
          name, config: {
            base_code: base,
            fields: state.columns.filter((c) => c.checked).map((c) => c.key),
            labels: Object.fromEntries(state.columns.filter((c) => c.checked).map((c) => [c.key, c.label])),
            widths: Object.fromEntries(state.columns.filter((c) => c.checked).map((c) => [c.key, c.width])),
            sort_by: state.sort, group_by: collectGroups(),
          },
        });
        m.close(); toast("模板已保存", "ok");
        await loadTemplates(root);
        selectTemplate(root, state.templates.find((t) => t.template_id === r.template_id));
      } catch (err) { toast(errText(err), "err"); }
    };
  }
}

function splitList(text) {
  return String(text || "").split(/,|，/).map((x) => x.trim()).filter(Boolean);
}


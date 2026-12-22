import { api, qs } from "../api.js";
import { esc, badge, toast, errText, openModal, auditDialog, field } from "../ui.js";

const TARGETS = [
  ["name", "姓名", true], ["phone", "手机号", false], ["phone_alt", "备用电话", false],
  ["org", "单位", false], ["dept", "部门/学院", false], ["province", "省份", false],
  ["position", "职务", false], ["title", "职称", false], ["level", "职级", false],
  ["gender", "性别", false], ["age", "年龄", false], ["note", "备注", false],
  ["companions", "同行人（可拆分多人）", false],
];

export async function openImportWizard(conf, after) {
  const [templates, confFields] = await Promise.all([
    api.get(`/api/import-mappings${qs({ conference_id: conf.conference_id })}`),
    api.get(`/api/fields${qs({ scope: "participant", conference_id: conf.conference_id, conference_only: true })}`),
  ]);
  const customFields = confFields.items.filter((f) => f.is_active);
  let batch = null, sheets = [], headers = [], preview = null;
  let mapping = { name: "姓名", phone: "手机号", org: "单位", dept: "部门", title: "职称", position: "职务" };

  const m = openModal({
    title: `Excel 增量导入 · ${conf.name}`,
    wide: true,
    html: `<div id="step"></div>`,
    footer: `<button class="btn" data-no>取消</button><span class="spacer"></span><button class="btn primary" data-act>选择文件</button>`,
  });
  const step = (html) => { m.body.querySelector("#step").innerHTML = html; };
  const setAct = (label, handler, disabled = false) => {
    const b = m.foot.querySelector("[data-act]");
    b.textContent = label;
    b.disabled = disabled;
    b.onclick = handler;
  };
  m.foot.querySelector("[data-no]").onclick = m.close;

  const uploadStep = () => {
    step(`<div class="small muted" style="margin-bottom:8px">第 1 步 / 3 · 上传文件</div>
      <label class="fld"><span>选择 Excel 文件（.xlsx / .xlsm）</span><input class="input" type="file" id="file" accept=".xlsx,.xlsm"></label>
      <div class="small muted">仅批量新增，不覆盖已有人员信息；原始文件与原始记录完整保留。</div>`);
    setAct("上传并解析", async () => {
      const input = m.body.querySelector("#file");
      if (!input.files.length) { toast("请选择文件", "err"); return; }
      const form = new FormData();
      form.append("file", input.files[0]);
      form.append("conference_id", conf.conference_id);
      try {
        batch = await api.upload("/api/imports", form);
        sheets = batch.sheet_names || [];
        toast(batch.duplicate_of ? "该文件曾成功导入过，将进行重复检测" : "文件已上传", "ok");
        mappingStep();
      } catch (err) { toast(errText(err), "err"); }
    });
  };

  const loadHeaders = async () => {
    if (!batch) return;
    const sheet = m.body.querySelector("#sheet").value;
    const headerRow = Number(m.body.querySelector("#hrow").value || 1);
    try {
      const res = await api.get(`/api/imports/${batch.batch_id}/headers${qs({ sheet, header_row: headerRow })}`);
      headers = res.headers;
      drawMapping();
    } catch (err) { toast(errText(err), "err"); }
  };

  const drawMapping = () => {
    const head = m.body.querySelector("#map-grid");
    if (!head) return;
    const items = [...TARGETS.map(([key, label, required]) => ({ key, label, required, custom: false })),
      ...customFields.map((f) => ({ key: `custom.${f.key}`, label: `自定义：${f.label}`, required: false, custom: true }))];
    head.innerHTML = items.map((it) => `<label class="fld"><span>${esc(it.label)}${it.required ? "<b>*</b>" : ""}</span>
      <select class="select" data-target="${esc(it.key)}"><option value="">不导入</option>
        ${headers.map((h) => `<option value="${esc(h)}" ${mapping[it.key] === h ? "selected" : ""}>${esc(h)}</option>`).join("")}
      </select></label>`).join("");
    head.querySelectorAll("[data-target]").forEach((sel) => {
      sel.onchange = () => { mapping[sel.dataset.target] = sel.value; };
    });
  };

  const mappingStep = async () => {
    mapping = { ...mapping };
    step(`<div class="small muted" style="margin-bottom:8px">第 2 步 / 3 · 字段匹配</div>
      <details class="adv"><summary>高级选项：工作表、表头位置、映射模板</summary>
        <div class="form-row">
          <label class="fld"><span>工作表</span><select class="select" id="sheet">${sheets.map((s) => `<option value="${esc(s)}">${esc(s)}</option>`).join("")}</select></label>
          <label class="fld"><span>表头所在行</span><input class="input" id="hrow" type="number" min="1" value="1"></label>
          <label class="fld"><span>复用映射模板</span><select class="select" id="tpl"><option value="">不使用模板</option>
            ${templates.items.map((t) => `<option value="${esc(t.mapping_id)}">${esc(t.name)}</option>`).join("")}</select></label>
        </div>
        <button class="btn sm" id="save-tpl">保存为映射模板</button>
      </details>
      <div id="map-grid" class="grid-3" style="margin-top:6px"></div>
      <div class="small muted" style="margin-top:6px">带 * 为必填；同行人字段用“、，；/”分隔多人，系统自动拆分为独立记录。</div>`);
    m.body.querySelector("#sheet").onchange = loadHeaders;
    m.body.querySelector("#hrow").onchange = loadHeaders;
    m.body.querySelector("#tpl").onchange = (e) => {
      const t = templates.items.find((x) => x.mapping_id === e.target.value);
      if (t) { mapping = { ...mapping, ...t.mapping }; drawMapping(); toast("已载入映射模板", "ok"); }
    };
    m.body.querySelector("#save-tpl").onclick = async () => {
      const name = prompt("模板名称，例如：全国研讨会回执");
      if (!name) return;
      try {
        await api.post("/api/import-mappings", { name, conference_id: conf.conference_id, mapping });
        toast("映射模板已保存，可在下次导入时复用", "ok");
        const res = await api.get(`/api/import-mappings${qs({ conference_id: conf.conference_id })}`);
        templates.items = res.items;
      } catch (err) { toast(errText(err), "err"); }
    };
    await loadHeaders();
    setAct("预览导入结果", doPreview);
  };

  const doPreview = async () => {
    if (!mapping.name) { toast("必须映射姓名列", "err"); return; }
    const sheet = m.body.querySelector("#sheet").value;
    const headerRow = Number(m.body.querySelector("#hrow").value || 1);
    try {
      preview = await api.post(`/api/imports/${batch.batch_id}/preview`, { sheet, header_row: headerRow, mapping });
      drawPreview(sheet, headerRow);
    } catch (err) { toast(errText(err), "err"); }
  };

  const drawPreview = (sheet, headerRow) => {
    const s = preview.summary;
    step(`<div class="small muted" style="margin-bottom:8px">第 3 步 / 3 · 确认新增</div>
      <div class="flex wrap" style="margin-bottom:10px">
        <span class="chip">共 ${s.total}</span><span class="chip">新增 ${s.add}</span><span class="chip">关联 ${s.link}</span>
        <span class="chip">重复 ${s.duplicate}</span><span class="chip">待核实 ${s.review}</span><span class="chip">无效 ${s.invalid}</span></div>
      <div class="small muted" style="margin-bottom:8px">取消勾选可排除该记录；异常与待核实项不会被静默跳过。</div>
      <div style="max-height:380px;overflow:auto"><table class="tbl"><thead><tr><th style="width:30px">导入</th><th>行/拆分</th><th>姓名</th><th>单位 / 部门</th><th>手机</th><th>判定</th><th>说明</th></tr></thead><tbody>
      ${preview.rows.map((r, i) => `<tr>
        <td><input type="checkbox" data-row="${esc(r.row_key)}" ${r.action === "invalid" ? "disabled" : "checked"}></td>
        <td class="mono small">${r.row_no}-${r.split_index}</td>
        <td><b>${esc(r.data.name || "（空）")}</b>${r.needs_review ? ` ${badge("待核实", "amber")}` : ""}</td>
        <td>${esc(r.data.org || "—")}<div class="small muted">${esc(r.data.dept || "")}</div></td>
        <td class="mono">${esc(r.data.phone || "—")}</td>
        <td>${badge(actionText(r.action), r.action === "add" ? "green" : r.action === "invalid" ? "red" : "")}</td>
        <td class="small muted">${esc([r.reason, ...(r.issues || [])].filter(Boolean).join("；"))}</td>
      </tr>`).join("")}
      </tbody></table></div>`);
    setAct("确认提交导入", () => doCommit(sheet, headerRow));
  };

  const doCommit = async (sheet, headerRow) => {
    const rows = preview.rows.map((r) => ({ row_key: r.row_key, include: m.body.querySelector(`[data-row="${r.row_key}"]`)?.checked ?? false }));
    const included = rows.filter((r) => r.include).length;
    if (!included) { toast("没有勾选任何记录", "err"); return; }
    const a = await auditDialog({ title: "提交 Excel 导入", note: "提交前会自动创建数据库与附件的恢复点；失败时整体回滚，不产生半完成数据。" });
    if (!a) return;
    try {
      const res = await api.post(`/api/imports/${batch.batch_id}/commit`, { sheet, header_row: headerRow, mapping, rows, ...a.audit });
      const sum = res.summary;
      setAct("关闭", m.close);
      step(`<div class="alert green" style="margin-bottom:10px">导入完成：新增 ${sum.added}，关联 ${sum.linked}，待核实 ${sum.needs_review}，重复跳过 ${sum.duplicate_skip}，排除 ${sum.excluded}，失败 ${sum.failed}。</div>
        <div class="small muted">恢复点：${esc(res.restore_point?.path || "已创建")}</div>
        <div style="max-height:300px;overflow:auto;margin-top:8px"><table class="tbl"><thead><tr><th>姓名</th><th>结果</th><th>说明</th></tr></thead><tbody>
        ${res.rows.map((r) => `<tr><td>${esc(r.data.name)}</td><td>${badge(actionText(r.action === "review" ? "review" : r.status), r.status === "added" ? "green" : "")}</td><td class="small muted">${esc(r.message || "")}</td></tr>`).join("")}
        </tbody></table></div>`);
      toast("导入已完成", "ok");
      after();
    } catch (err) { toast(errText(err), "err"); }
  };

  uploadStep();
}

function actionText(action) {
  return { add: "新增", link: "关联已有", duplicate: "重复", review: "待核实", invalid: "无效" }[action] || action;
}

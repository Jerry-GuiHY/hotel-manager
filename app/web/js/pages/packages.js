import { api, qs } from "../api.js";
import { esc, fmtTime, fmtSize, toast, errText, openDrawer, badge, optionsHTML } from "../ui.js";
import { conferenceOptions } from "./onsite_shared.js";

const TYPE_LABEL = { full: "完整备份包", meeting: "单次会议包", incremental: "增量变更包" };
const TYPE_HINT = {
  full: "更换电脑、完整迁移与灾难恢复专用。包含永久专家库、单位库、全部会议、字段、历史、审计事件、原始导入文件、证据附件、报表模板与配置。完整包只允许导入全新实例，不能当作普通会议合并。",
  meeting: "把某次会议交给他人继续处理。只含本次会议的人员档案副本、房源、住宿、签到、实际入住、任务、字段与附件，不含其他会议与完整永久专家库。",
  incremental: "在已有共同会议基础数据的电脑之间交换后续变化。必须填写基础序号，接收方缺少基础数据或中间事件时会提示补齐，不会静默跳过。",
};
const LEVEL = { blocker: "red", warning: "amber", info: "blue" };
const STATUS_TEXT = { open: "待处理", deferred: "暂缓处理", resolved: "已解决" };

const state = {
  tab: "export", cid: "", conferences: [], instance: null, peers: [], plan: null,
  password: "", packageFile: null, conflicts: [], conflictSummary: {}, packages: [], labels: {},
};

let root = null;

export async function mount(el, params) {
  root = el;
  const opts = await conferenceOptions(params?.query?.get("conference"));
  state.cid = opts.selected;
  state.conferences = opts.items;
  el.innerHTML = `<section class="card">
      <div class="tabs" id="tabs">
        <button data-tab="export">① 导出数据包</button>
        <button data-tab="import">② 导入预览与合并</button>
        <button data-tab="conflicts">③ 冲突处理中心</button>
        <button data-tab="exchanges">④ 交换记录</button>
        <button data-tab="instance">⑤ 实例身份与对端</button>
      </div>
      <div class="bd" id="pane"></div>
    </section>`;
  el.querySelectorAll("[data-tab]").forEach((b) => {
    b.onclick = () => { state.tab = b.dataset.tab; drawTabs(); drawPane(); };
  });
  await loadInstance();
  drawTabs();
  await drawPane();
  return { title: "数据包与冲突", crumb: "加密数据包导出、导入预览、冲突处理与交换记录" };

  function drawTabs() {
    el.querySelectorAll("[data-tab]").forEach((b) => b.classList.toggle("active", b.dataset.tab === state.tab));
  }

  async function drawPane() {
    const pane = el.querySelector("#pane");
    if (state.tab === "export") drawExport(pane);
    else if (state.tab === "import") drawImport(pane);
    else if (state.tab === "conflicts") await drawConflicts(pane);
    else if (state.tab === "exchanges") await drawExchanges(pane);
    else drawInstance(pane);
  }
}

async function loadInstance() {
  try {
    const res = await api.get("/api/packages/instance");
    state.instance = res;
    state.peers = res.peers || [];
  } catch (err) {
    toast("读取实例身份失败：" + errText(err), "err");
  }
}

/* ------------------------------------------------------------ ① 导出 */

function drawExport(pane) {
  pane.innerHTML = `
    <div class="grid c2">
      <div>
        <label class="fld"><span>数据包类型<b>*</b></span>
          <select class="select" id="p-type">
            ${Object.entries(TYPE_LABEL).map(([k, v]) => `<option value="${k}" ${k === "meeting" ? "selected" : ""}>${v}</option>`).join("")}
          </select></label>
        <div class="hint" id="p-hint">${esc(TYPE_HINT.meeting)}</div>
        <div id="conf-pick">
          <span class="small muted">涉及会议（可多选）</span>
          <div id="conf-list" class="list-pick" style="max-height:160px;margin-top:6px">
            ${state.conferences.map((c) => `<label class="it"><input type="checkbox" data-conf="${esc(c.conference_id)}" ${c.conference_id === state.cid ? "checked" : ""}> ${esc(c.name)}</label>`).join("") || `<div class="empty">暂无会议</div>`}
          </div>
        </div>
        <div id="seq-box" style="display:none">
          <label class="fld"><span>基础序号（只导出该序号之后的变更）</span>
            <input class="input" type="number" id="since-seq" min="0" value="0" placeholder="0 表示导出全部变更">
            <div class="hint">填对方已收到的最大序号；不确定时先查看“实例身份与对端”中的同步进度。</div></label>
        </div>
        <label class="fld"><span>数据包密码<b>*</b></span>
          <input class="input" type="password" id="p-pass" placeholder="至少 8 位，导入时必须输入同一密码">
          <div class="hint">密码不会被保存到数据包、日志或配置文件中，请通过其他渠道告知接收方。</div></label>
        <label class="fld"><span>备注（可选）</span><input class="input" id="p-note" placeholder="例如：第二轮增量，含签到与附件"></label>
      </div>
      <div>
        <div class="section-title">共享内容选项</div>
        <label class="fld"><span><input type="checkbox" id="opt-contact"> 共享联系方式（手机号等）</span>
          <div class="hint">默认不共享；人员表、历史事件前后值、原始文件与附件会一并裁剪。</div></label>
        <label class="fld"><span><input type="checkbox" id="opt-raw"> 共享原始问卷 / 导入文件</span>
          <div class="hint">原始文件中可能包含未在当前人员表展示的信息，需单独授权。</div></label>
        <label class="fld"><span><input type="checkbox" id="opt-attach"> 共享证据附件（默认不共享）</span>
          <div class="hint">单次会议包与增量包默认不共享附件和原始问卷。勾选后请先“预览共享清单”，
            在清单中逐个选择要共享的附件；系统不检查附件正文，无法保证识别全部敏感信息。</div></label>
        <label class="fld"><span><input type="checkbox" id="opt-history" checked> 共享历史变更事件</span>
          <div class="hint">关闭后对方只拿到当前状态，无法做历史时点还原。</div></label>
        <label class="fld"><span><input type="checkbox" id="opt-templates"> 共享报表模板</span></label>
        <div class="flex wrap" style="gap:8px;margin-top:10px">
          <button class="btn" id="preview-scope">预览共享清单</button>
          <button class="btn primary" id="do-export">导出数据包</button>
        </div>
      </div>
    </div>
    <div id="export-result" style="margin-top:12px"></div>`;

  const type = pane.querySelector("#p-type");
  const syncType = () => {
    const v = type.value;
    pane.querySelector("#p-hint").textContent = TYPE_HINT[v];
    pane.querySelector("#conf-pick").style.display = v === "full" ? "none" : "";
    pane.querySelector("#seq-box").style.display = v === "incremental" ? "" : "none";
  };
  type.onchange = syncType;
  syncType();

  pane.querySelector("#preview-scope").onclick = async () => {
    const body = exportBody(pane);
    if ("error" in body) { toast(body.error, "err"); return; }
    delete body.password;
    try {
      const res = await api.post("/api/packages/scope-preview", body);
      pane.querySelector("#export-result").innerHTML = scopeHTML(res);
    } catch (err) {
      pane.querySelector("#export-result").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
    }
  };

  pane.querySelector("#do-export").onclick = async () => {
    const body = exportBody(pane, true);
    if ("error" in body) { toast(body.error, "err"); return; }
    if (body.include_attachments && !pane.querySelector("[data-att]")) {
      toast("请先点击“预览共享清单”，逐个确认要共享的附件后再导出", "err");
      return;
    }
    try {
      const res = await api.post("/api/packages/export", body);
      pane.querySelector("#export-result").innerHTML = `
        <div class="alert blue">数据包已生成：${esc(res.name)}（${fmtSize(res.size)}）</div>
        <dl class="kv"><dt>数据包编号</dt><dd class="mono">${esc(res.package_id)}</dd>
          <dt>类型</dt><dd>${esc(TYPE_LABEL[res.package_type] || res.package_type)}</dd>
          <dt>事件 / 对象 / 附件</dt><dd>${res.counts?.events ?? 0} / ${res.counts?.objects ?? 0} / ${res.counts?.attachments ?? 0}</dd>
          <dt>校验值（SHA-256）</dt><dd class="mono small">${esc(res.sha256)}</dd></dl>
        <a class="btn primary" href="/api/packages/${esc(res.package_id)}/download">下载数据包</a>
        ${(res.missing_attachments || []).length ? `<div class="alert" style="margin-top:10px">有 ${res.missing_attachments.length} 个附件在磁盘上缺失，未写入数据包；接收方会看到“附件缺失”而不是指向空文件的记录。</div>` : ""}`;
      await loadInstance();
    } catch (err) {
      pane.querySelector("#export-result").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
    }
  };
}

function exportBody(pane, needPassword = false) {
  const type = pane.querySelector("#p-type").value;
  const cids = [...pane.querySelectorAll("[data-conf]:checked")].map((x) => x.dataset.conf);
  if (type !== "full" && !cids.length) return { error: "请至少选择一个会议" };
  const password = pane.querySelector("#p-pass").value;
  if (needPassword && password.length < 8) return { error: "数据包密码至少 8 位" };
  return {
    package_type: type,
    conference_ids: cids,
    password,
    allow_contact: pane.querySelector("#opt-contact").checked,
    include_raw: pane.querySelector("#opt-raw").checked,
    include_attachments: pane.querySelector("#opt-attach").checked,
    include_history: pane.querySelector("#opt-history").checked,
    include_templates: pane.querySelector("#opt-templates").checked,
    selected_attachment_ids: [...pane.querySelectorAll("[data-att]:checked")].map((x) => x.dataset.att),
    since_seq: Number(pane.querySelector("#since-seq")?.value || 0),
    note: pane.querySelector("#p-note").value.trim(),
  };
}

function scopeHTML(res) {
  const s = res.summary || {};
  const warns = res.warnings || [];
  return `<div class="card"><div class="hd"><h3>共享清单预览</h3><span class="sub">确认无误后再导出</span></div>
    <div class="bd"><table class="tbl"><tbody>
      <tr><th>涉及会议</th><td>${s.conference_count || 0} 个</td></tr>
      <tr><th>涉及人员</th><td><b>${s.participant_count || 0}</b> 人</td></tr>
      <tr><th>个人信息字段</th><td>${esc((s.personal_fields || []).join("、") || "无")}</td></tr>
      <tr><th>敏感自定义字段</th><td>${esc((s.sensitive_custom_fields || []).join("、") || "无")}</td></tr>
      <tr><th>变更记录</th><td>${s.change_event_count || 0} 条</td></tr>
      <tr><th>证据附件</th><td>${s.attachment_count || 0} 个</td></tr>
      <tr><th>原始问卷 / 导入文件</th><td>${s.raw_file_count || 0} 份</td></tr>
      <tr><th>是否含联系方式</th><td>${s.contains_contact ? badge("含联系方式", "amber") : badge("不含联系方式", "green")}</td></tr>
      <tr><th>是否含原始问卷</th><td>${s.contains_raw_questionnaire ? badge("含原始文件", "amber") : "否"}</td></tr>
    </tbody></table>
    <div class="hint" style="margin-top:8px">${esc(s.note || "")}</div>
    ${warns.length ? `<div class="alert" style="margin-top:10px">${warns.map(esc).join("<br>")}</div>` : ""}
    ${attachmentPickHTML(res)}
    </div></div>`;
}

function attachmentPickHTML(res) {
  const a = res.attachments || {};
  const cat = a.catalog || [];
  const enabled = !!(res.options || {}).include_attachments;
  const selected = new Set(a.selected_ids || []);
  if (!cat.length) return `<div class="section-title">证据附件清单</div><div class="small muted">本包没有可共享的证据附件。</div>`;
  return `<div class="section-title">证据附件清单（${cat.length} 个，默认不共享）</div>
    <div class="alert ${enabled ? "blue" : ""}">${enabled
      ? "请逐个勾选要共享的附件；未勾选的附件显示为“未授权共享”，接收方不会把它当作数据损坏。系统不解析附件正文，请人工确认敏感信息。"
      : "当前未开启附件共享，下列附件都不会写入数据包。需要共享时先勾选“共享证据附件”再预览。"}</div>
    <div style="overflow:auto;max-height:320px"><table class="tbl"><thead><tr>
      <th style="width:42px">共享</th><th>附件名称</th><th>关联事件</th><th>文件类型</th><th>共享范围</th><th>风险提示</th>
    </tr></thead><tbody>${cat.map((x) => `<tr>
      <td><input type="checkbox" data-att="${esc(x.attachment_id)}" ${selected.has(x.attachment_id) ? "checked" : ""} ${enabled ? "" : "disabled"}></td>
      <td class="small">${esc(x.name)}</td><td class="small">${esc(x.event_label || "未挂接事件")}<br><span class="muted">${x.event_at ? esc(fmtTime(x.event_at)) : ""}</span></td>
      <td class="small">${esc(x.ext || x.mime || "未知")}</td><td class="small">${esc(x.scope || "")}</td>
      <td class="small">${esc(x.risk || "")}</td></tr>`).join("")}</tbody></table></div>`;
}

/* ------------------------------------------------------------ ② 导入 */

function drawImport(pane) {
  pane.innerHTML = `
    <div class="alert blue">导入分两步：先预览（只读，不改正式数据库），管理员确认后才写入。
      预览使用本机数据指纹；如果预览之后本机数据发生变化，写入会被拦截并要求重新预览。</div>
    <div class="grid c2" style="margin-top:12px">
      <div>
        <label class="fld"><span>数据包文件（.conference）<b>*</b></span>
          <input class="input" type="file" id="imp-file" accept=".conference"></label>
        <label class="fld"><span>数据包密码<b>*</b></span>
          <input class="input" type="password" id="imp-pass"></label>
        <div class="flex wrap" style="gap:8px">
          <button class="btn" id="do-inspect">检查文件</button>
          <button class="btn primary" id="do-preview">生成导入预览</button>
        </div>
        <div class="hint" style="margin-top:8px">密码错误、文件被篡改或格式异常时不会修改任何正式数据。</div>
      </div>
      <div id="inspect-box" class="small muted">尚未检查文件。</div>
    </div>
    <div id="plan-box" style="margin-top:12px"></div>`;

  pane.querySelector("#do-inspect").onclick = async () => {
    const file = pane.querySelector("#imp-file").files?.[0];
    if (!file) { toast("请选择数据包文件", "err"); return; }
    const fd = new FormData();
    fd.append("file", file);
    try {
      const res = await api.upload("/api/packages/inspect", fd);
      state.packageFile = file;
      pane.querySelector("#inspect-box").innerHTML = envelopeHTML(res.envelope, res.file);
    } catch (err) {
      pane.querySelector("#inspect-box").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
    }
  };

  pane.querySelector("#do-preview").onclick = async () => {
    const file = pane.querySelector("#imp-file").files?.[0];
    const password = pane.querySelector("#imp-pass").value;
    if (!file) { toast("请选择数据包文件", "err"); return; }
    if (!password) { toast("请输入数据包密码", "err"); return; }
    const fd = new FormData();
    fd.append("file", file);
    fd.append("password", password);
    fd.append("options", "{}");
    pane.querySelector("#plan-box").innerHTML = `<div class="empty">正在解密并试算合并计划…</div>`;
    try {
      const plan = await api.upload("/api/packages/preview", fd);
      state.plan = plan;
      state.password = password;
      renderPlan(pane, plan);
    } catch (err) {
      pane.querySelector("#plan-box").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
    }
  };
}

function envelopeHTML(e, file) {
  return `<dl class="kv"><dt>文件</dt><dd class="mono small">${esc(file)}</dd>
    <dt>数据包编号</dt><dd class="mono small">${esc(e.package_id)}</dd>
    <dt>类型</dt><dd>${esc(e.type_label || TYPE_LABEL[e.package_type] || e.package_type)}</dd>
    <dt>格式 / 程序 / 结构版本</dt><dd>${esc(e.format_version)} / ${esc(e.app_version)} / ${esc(e.schema_version)}</dd>
    <dt>创建时间</dt><dd>${esc(fmtTime(e.created_at))}</dd>
    <dt>来源实例</dt><dd class="mono small">${esc(e.source_label || "")} ${esc(e.source_instance)}</dd>
    <dt>加密</dt><dd>${esc(e.encryption || "AES-256-GCM")} · ${fmtSize(e.size)}</dd>
    <dt>附件共享范围</dt><dd>${e.attachment_scope?.included
      ? `含 ${(e.attachment_scope.selected_ids || []).length} 个附件；未共享 ${(e.attachment_scope.omitted_ids || []).length} 个`
      : `未共享附件（${(e.attachment_scope?.omitted_ids || []).length} 个）；不是数据损坏`}</dd>
    <dt>基础版本</dt><dd class="mono small">${esc(JSON.stringify(e.base || {}))}</dd></dl>`;
}

function renderPlan(pane, plan) {
  const s = plan.summary || {};
  const checks = plan.checks || [];
  const conf = plan.conflicts || [];
  const att = plan.attachments || {};
  const deps = plan.missing_dependencies || [];
  const pkg = plan.package || {};
  const mode = plan.mode === "full" ? "完整迁移（全新实例）" : "合并";
  pane.querySelector("#plan-box").innerHTML = `
    <div class="card"><div class="hd"><h3>导入预览 · ${esc(mode)}</h3>
      <span class="sub">预览编号 ${esc(plan.plan_id)} · 有效期至 ${esc(fmtTime(plan.expires_at))}</span></div>
      <div class="bd">
        <dl class="kv"><dt>数据包来源</dt><dd>${esc(pkg.source_label || "未命名实例")} <span class="mono small">${esc(pkg.package_id)}</span></dd>
          <dt>会议与基础版本</dt><dd>${esc((pkg.conference_ids || []).length)} 个会议 · 基础序号 ${esc((pkg.base || {}).since_seq ?? "全部")}</dd>
          <dt>实例关系</dt><dd>${esc((plan.checks || []).find((c) => c.code === "same_instance")?.message || "与本机实例不同（可合并）")}</dd>
        </dl>
        <div class="grid c4" style="margin:10px 0">
          ${[["事件计划", s.event_total ?? 0], ["可合并事件", s.event_applied ?? 0], ["待挂起", s.event_held ?? 0],
             ["新增对象", plan.new_objects ?? 0], ["重复事件", s.duplicates ?? 0], ["字段冲突", s.field_conflicts ?? 0],
             ["业务冲突", s.business_conflicts ?? 0], ["附件新增", att.new ?? 0]]
            .map(([k, v]) => `<div class="card stat"><div class="k">${k}</div><div class="v">${v}</div></div>`).join("")}
        </div>
        <div class="section-title">检查结果（${checks.length}）</div>
        <table class="tbl"><thead><tr><th>级别</th><th>项目</th><th>说明</th></tr></thead><tbody>
          ${checks.map((c) => `<tr><td>${badge(c.level === "blocker" ? "阻断" : (c.level === "warning" ? "提醒" : "说明"), LEVEL[c.level] || "gray")}</td>
            <td class="small">${esc(c.code)}</td><td>${esc(c.message)}</td></tr>`).join("")
            || `<tr><td colspan="3" class="muted">未发现问题</td></tr>`}</tbody></table>
        <div class="section-title">附件</div>
        <div class="small">新增 ${att.new || 0} · 重复 ${att.duplicate || 0} · 缺失 ${att.missing || 0} · 损坏 ${att.damaged || 0} · 编号冲突 ${att.conflict || 0}</div>
        ${renderAttachmentItems(plan.attachment_items)}
        <div class="section-title">缺失依赖（${deps.length}）</div>
        ${deps.length ? `<div class="alert red">缺少 ${deps.length} 项基础版本或中间事件：${esc(deps.map((d) => d.code || d.event_id || "").slice(0, 8).join("、"))}。请先补齐基础数据包，系统不会静默跳过。</div>`
          : `<div class="small muted">基础版本完整，无缺失中间事件。</div>`}
        <div class="section-title">冲突（${conf.length}）</div>
        ${conf.length ? `<div class="alert">预览发现 ${conf.length} 项冲突；冲突涉及的完整业务变更组会整体挂起，不做部分字段合并。确认导入后进入冲突处理中心。</div>`
          : `<div class="small muted">未发现字段冲突或业务冲突。</div>`}
        <div class="section-title">对永久数据库的影响</div>
        <div class="small">${esc(permanentNote(checks, pkg))}</div>
        <div class="flex wrap" style="gap:8px;margin-top:14px">
          <button class="btn primary" id="do-commit" ${plan.can_commit ? "" : "disabled"}>确认导入并写入</button>
          <span class="small muted">${plan.can_commit ? "写入前会自动创建完整恢复点。" : "存在阻断项，暂不能写入。"}</span>
        </div>
        <div id="commit-result" style="margin-top:10px"></div>
      </div></div>`;

  pane.querySelector("#do-commit").onclick = async () => {
    const btn = pane.querySelector("#do-commit");
    btn.disabled = true;
    try {
      const res = await api.post("/api/packages/commit", { plan_id: plan.plan_id, password: state.password, confirm: true });
      pane.querySelector("#commit-result").innerHTML = `<div class="alert blue">导入完成：${esc(res.mode === "full" ? "完整迁移" : "会议数据合并")}。
        新增对象 ${res.new_objects ?? 0}，写入事件 ${res.applied ?? 0}，重复跳过 ${res.duplicates ?? 0}，冲突 ${res.conflict_total ?? 0}，待处理 ${res.open_conflicts ?? 0}。
        恢复点：<span class="mono small">${esc(res.recovery_backup_id || "—")}</span></div>`;
      toast("导入完成", "ok");
      state.tab = "conflicts";
      drawTabs(); await drawPane();
    } catch (err) {
      pane.querySelector("#commit-result").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
      btn.disabled = false;
    }
  };
}

function renderAttachmentItems(items) {
  if (!items) return "";
  const rows = [];
  (items.new || []).forEach((a) => rows.push(`<tr><td class="small">${esc(a.name)}</td><td>新增</td></tr>`));
  (items.duplicate || []).forEach((a) => rows.push(`<tr><td class="small">${esc(a.name)}</td><td>已存在，跳过</td></tr>`));
  (items.missing || []).forEach((a) => rows.push(`<tr><td class="small">${esc(a.name)}</td><td class="warn">缺失，不生成记录</td></tr>`));
  (items.damaged || []).forEach((a) => rows.push(`<tr><td class="small">${esc(a.name)}</td><td class="warn">校验失败</td></tr>`));
  return rows.length ? `<div style="max-height:180px;overflow:auto"><table class="tbl"><thead><tr><th>附件</th><th>处理</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>` : "";
}

function permanentNote(checks, pkg) {
  if (pkg.package_type === "full") return "完整备份包会整体替换本机数据库内容（仅允许全新实例）。";
  const ref = checks.find((c) => c.code === "permanent_ref_only");
  if (ref) return ref.message + "；差异会进入待核实事项，管理员主动同步后才写入永久库。";
  return "本次导入不写入永久专家库与单位库；会议人员以独立档案副本保存。";
}

/* ------------------------------------------------------------ ③ 冲突 */

async function drawConflicts(pane) {
  pane.innerHTML = `<div class="toolbar">
      <select class="select" id="c-status">
        <option value="open">未解决（含暂缓）</option><option value="">全部</option>
        <option value="resolved">已解决</option></select>
      <span class="spacer"></span><span class="chip" id="c-count">…</span>
      <button class="btn sm" id="c-refresh">刷新</button>
    </div>
    <div class="alert blue" style="margin-top:10px">每项冲突都保留双方原始事件。解决冲突必须填写原因；业务冲突不能直接“采用导入”，只能保留本机、手动重新调整或暂缓。
      暂缓的冲突进入待核实区域，并限制合并、分房写入等可能扩大冲突的操作。</div>
    <div id="c-list" style="margin-top:12px"><div class="empty">正在加载…</div></div>`;

  const load = async () => {
    const status = pane.querySelector("#c-status").value;
    try {
      const res = await api.get(`/api/conflicts${qs({ status })}`);
      state.conflicts = res.items || [];
      state.conflictSummary = res.summary || {};
      pane.querySelector("#c-count").textContent =
        `共 ${res.summary.total} 项 · 待处理 ${res.summary.open} · 暂缓 ${res.summary.deferred} · 已解决 ${res.summary.resolved}`;
      renderConflicts(pane, res);
    } catch (err) {
      pane.querySelector("#c-list").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
    }
  };
  pane.querySelector("#c-refresh").onclick = load;
  pane.querySelector("#c-status").onchange = load;
  await load();
}

function renderConflicts(pane, res) {
  const items = res.items || [];
  pane.querySelector("#c-list").innerHTML = items.length
    ? `<div style="overflow:auto"><table class="tbl"><thead><tr>
        <th>对象</th><th>冲突</th><th>共同原始值</th><th>本机当前值</th><th>导入包中的值</th>
        <th>原因 / 提出人</th><th>来源实例 / 时间</th><th>影响范围</th><th>状态</th></tr></thead><tbody>
        ${items.map((c) => `<tr class="clickable" data-cid="${esc(c.conflict_id)}">
          <td><b>${esc(c.object_name || c.obj_label || "—")}</b><div class="small muted">${esc(c.obj_label || "")}${c.field_label ? " · " + esc(c.field_label) : ""}</div></td>
          <td>${badge(c.kind_label || c.kind, c.kind === "business" ? "amber" : (c.kind === "field" ? "blue" : "red"))}
            <div class="small">${esc(c.message || c.code_label || "")}</div></td>
          <td class="small">${esc(c.base_value || "—")}</td>
          <td class="small">${esc(c.local_value || "—")}</td>
          <td class="small">${c.kind === "business" ? "—" : esc(c.incoming_value || "—")}</td>
          <td class="small">${esc(c.origin_reason || "—")}<div class="muted">${esc(c.origin_operator || "")}</div></td>
          <td class="small mono">${esc((c.origin_instance || "").slice(0, 12))}<div>${esc(fmtTime(c.origin_changed_at))}</div></td>
          <td class="small">${esc(impactText(c.impact))}</td>
          <td>${badge(STATUS_TEXT[c.status] || c.status, c.status === "resolved" ? "green" : (c.status === "deferred" ? "gray" : "red"))}</td>
        </tr>`).join("")}</tbody></table></div>
        <div class="hint" style="margin-top:8px">${esc(res.definitions || "")}</div>`
    : `<div class="empty">没有符合条件的冲突。数据交换正常。</div>`;
  pane.querySelectorAll("[data-cid]").forEach((tr) => {
    tr.onclick = () => openConflict(tr.dataset.cid, () => drawConflicts(pane));
  });
}

function impactText(impact) {
  if (!impact) return "—";
  if (impact.message) return impact.message;
  const keys = Object.keys(impact);
  return keys.length ? keys.slice(0, 3).map((k) => `${k}: ${impact[k]}`).join(" · ") : "—";
}

function openConflict(id, onDone) {
  const c = state.conflicts.find((x) => x.conflict_id === id);
  if (!c) return;
  const kindText = c.kind_label || c.kind;
  const codeText = c.code_label || c.code;
  const tail = [kindText, codeText === kindText ? "" : codeText, STATUS_TEXT[c.status] || c.status]
    .filter(Boolean).join(" · ");
  const d = openDrawer({
    title: `冲突处理 · ${c.object_name || c.obj_label || ""}`,
    subtitle: tail,
    html: `<dl class="kv">
        <dt>涉及对象</dt><dd>${esc(c.obj_label || "")} ${esc(c.object_name || "")}</dd>
        <dt>关联人员 / 房间</dt><dd>${esc(c.participant_name || "—")} / ${esc(c.room_name || "—")}</dd>
        <dt>共同原始版本</dt><dd class="small">${esc(c.base_value || "—")}</dd>
        <dt>本机当前值</dt><dd class="small">${esc(c.local_value || "—")}</dd>
        <dt>导入包中的值</dt><dd class="small">${c.kind === "business" ? "（业务冲突无单一字段值）" : esc(c.incoming_value || "—")}</dd>
        <dt>双方修改原因</dt><dd class="small">${esc(c.origin_reason || "—")}</dd>
        <dt>提出人 / 信息来源</dt><dd>${esc(c.origin_operator || "—")} / ${esc(c.origin_source || "—")}</dd>
        <dt>修改时间</dt><dd>${esc(fmtTime(c.origin_changed_at))}</dd>
        <dt>来源实例</dt><dd class="mono small">${esc(c.origin_instance || "—")}</dd>
        <dt>证据附件</dt><dd>${esc((c.attachment_names || []).join("、") || "无")}</dd>
        <dt>冲突影响范围</dt><dd class="small">${esc(impactText(c.impact))}</dd>
        <dt>处理状态</dt><dd>${esc(STATUS_TEXT[c.status] || c.status)}${c.resolution ? " · " + esc(c.resolution) : ""}</dd>
      </dl>
      ${c.status === "resolved" ? `<div class="alert blue">该冲突已解决。双方原始事件仍保留在动态中心，可追溯。</div>` : `
      <div class="section-title">解决方式（必须填写原因）</div>
      <label class="fld"><span>处理原因<b>*</b></span><textarea id="c-note" rows="2" placeholder="例如：以本机签到结果为准，已电话核实"></textarea></label>
      <div id="manual-box" style="display:none">
        <label class="fld"><span>手动调整后的值</span><input class="input" id="c-value" placeholder="请输入最终采用的值"></label>
      </div>
      <div class="flex wrap" style="gap:8px;margin-top:8px">
        <button class="btn" data-act="mine">保留本机修改</button>
        <button class="btn" data-act="import" ${c.kind === "business" ? "disabled title='业务冲突不能直接采用导入'" : ""}>采用导入包修改</button>
        <button class="btn" data-act="manual">手动重新调整</button>
        <button class="btn" data-act="defer">暂不处理</button>
      </div>
      <div class="hint">解决冲突只新增一条处理事件，不删除双方原始事件。</div>`}`,
    actions: `<button class="btn" data-close>关闭</button>`,
  });
  d.foot.querySelector("[data-close]").onclick = d.close;
  if (c.status === "resolved") return;
  d.body.querySelectorAll("[data-act]").forEach((b) => {
    const act = b.dataset.act;
    if (act === "manual") {
      b.onclick = () => {
        d.body.querySelector("#manual-box").style.display = "";
        d.body.querySelector("#c-value").focus();
      };
      const manualBtn = d.body.querySelector("[data-act='manual']");
      const confirm = document.createElement("button");
      confirm.className = "btn primary";
      confirm.textContent = "确认执行手动调整";
      confirm.style.marginTop = "8px";
      confirm.onclick = async () => {
        const note = d.body.querySelector("#c-note").value.trim();
        const value = d.body.querySelector("#c-value").value;
        if (!note) { toast("请填写处理原因", "err"); return; }
        if (!value) { toast("请填写手动调整后的值", "err"); return; }
        await submitConflict(id, "manual", note, value, d, onDone);
      };
      manualBtn.after(confirm);
      return;
    }
    b.onclick = async () => {
      const note = d.body.querySelector("#c-note").value.trim();
      if (!note) { toast("请填写处理原因", "err"); return; }
      await submitConflict(id, act, note, null, d, onDone);
    };
  });
}

async function submitConflict(id, action, note, value, drawer, onDone) {
  try {
    const res = await api.post(`/api/conflicts/${id}/resolve`, { action, note, new_value: value });
    toast(`已处理：${STATUS_TEXT[res.status] || res.status}`, "ok");
    drawer.close();
    if (onDone) await onDone();
  } catch (err) {
    toast(errText(err), "err");
  }
}

/* ------------------------------------------------------------ ④ 交换记录 */

async function drawExchanges(pane) {
  pane.innerHTML = `<div class="toolbar"><b>数据包交换记录</b><span class="spacer"></span>
      <button class="btn sm" id="x-refresh">刷新</button></div>
    <div class="alert blue" style="margin-top:10px">导出与导入共用一张记录表：包含时间、来源与接收实例、编号、类型、会议、共享范围、新增与合并事件、重复、冲突、待处理、附件、结果与恢复点。</div>
    <div id="x-list" style="margin-top:12px"><div class="empty">正在加载…</div></div>`;
  const load = async () => {
    try {
      const res = await api.get("/api/packages");
      const items = res.items || [];
      state.packages = items;
      pane.querySelector("#x-list").innerHTML = items.length ? `<div style="overflow:auto"><table class="tbl"><thead><tr>
        <th>时间</th><th>方向</th><th>编号</th><th>类型</th><th>会议</th><th>共享范围</th>
        <th>新增 / 合并 / 重复</th><th>冲突 / 待处理</th><th>附件</th><th>结果</th><th>恢复点</th><th>文件</th></tr></thead><tbody>
        ${items.map((x) => {
          const c = x.counts || {};
          const s = x.scope || {};
          return `<tr><td class="small">${esc(fmtTime(x.created_at))}</td>
            <td>${badge(x.direction_label, x.direction === "export" ? "blue" : "green")}</td>
            <td class="mono small">${esc((x.package_id || "").slice(-12))}</td>
            <td>${esc(x.type_label || TYPE_LABEL[x.package_type] || x.package_type)}</td>
            <td class="small">${esc((x.conference_names || []).join("、") || "—")}</td>
            <td class="small">${s.participant_count != null ? `${s.participant_count} 人 · ${s.change_event_count || 0} 条变更` : "—"}</td>
            <td class="small">${c.new_objects ?? c.events ?? 0} / ${c.event_applied ?? 0} / ${c.duplicates ?? 0}</td>
            <td class="small">${c.conflict_total ?? 0} / ${c.open_conflicts ?? 0}</td>
            <td class="small">${c.attachments ?? s.attachment_count ?? 0}</td>
            <td>${badge(x.status_label, x.status === "merged" ? "green" : (x.status === "failed" ? "red" : "gray"))}</td>
            <td class="mono small">${esc(x.recovery_backup_id || "—")}</td>
            <td>${x.direction === "export" ? `<a class="btn sm" href="/api/packages/${esc(x.package_id)}/download">下载</a>` : (x.error ? `<span class="small muted">${esc(String(x.error).slice(0, 40))}</span>` : "—")}</td>
          </tr>`;
        }).join("")}</tbody></table></div>`
        : `<div class="empty">暂无交换记录。</div>`;
    } catch (err) {
      pane.querySelector("#x-list").innerHTML = `<div class="alert red">${esc(errText(err))}</div>`;
    }
  };
  pane.querySelector("#x-refresh").onclick = load;
  await load();
}

/* ------------------------------------------------------------ ⑤ 实例 */

function drawInstance(pane) {
  const info = state.instance || {};
  pane.innerHTML = `
    <div class="grid c2">
      <div class="card"><div class="hd"><h3>本机实例身份</h3></div><div class="bd">
        <dl class="kv"><dt>实例名称</dt><dd>${esc(info.label || "未命名")}</dd>
          <dt>实例标识</dt><dd class="mono small">${esc(info.instance_id || "—")}</dd>
          <dt>原始实例</dt><dd class="mono small">${esc(info.origin_device_id || "（本机即原始实例）")}</dd>
          <dt>迁移待确认</dt><dd>${info.pending_decision ? badge("存在待确认的身份变更", "amber") : "无"}</dd></dl>
        <label class="fld"><span>实例名称</span><input class="input" id="i-label" value="${esc(info.label || "")}" placeholder="例如：会务组主电脑 A"></label>
        <button class="btn primary" id="save-label">保存名称</button>
        <div class="hint" style="margin-top:8px">完整迁移可保留原实例身份（前提是原电脑不再产生新事件）；复制协作必须创建新的实例标识。
          历史事件保留原始来源标识，新产生的事件使用当前实例标识。</div>
      </div></div>
      <div class="card"><div class="hd"><h3>对端同步进度</h3></div><div class="bd tight">
        ${state.peers.length ? `<table class="tbl"><thead><tr><th>对端实例</th><th>已接收事件</th><th>已收到最大序号</th><th>缺失区间</th><th>最近交换</th></tr></thead><tbody>
          ${state.peers.map((p) => `<tr><td>${esc(p.label || "未命名")}<div class="mono small">${esc((p.instance_id || "").slice(0, 12))}</div></td>
            <td>${p.received_events || 0}</td><td>${p.last_origin_seq ?? "—"}</td>
            <td class="small">${(p.missing || []).length ? `<span class="badge red">缺 ${p.missing.length} 段</span> ${esc(p.missing.map((m) => (m.from === m.to ? `${m.from}` : `${m.from}-${m.to}`)).join("、"))}` : badge("连续", "green")}</td>
            <td class="small">${esc(fmtTime(p.last_package_at || p.last_seen_at))}</td></tr>`).join("")}
        </tbody></table>` : `<div class="empty" style="padding:20px">尚未与本机交换过数据包。</div>`}
      </div></div>
    </div>
    <div class="card" style="margin-top:14px"><div class="hd"><h3>身份与编号异常拦截</h3></div><div class="bd">
      <div class="alert blue">检测到实例身份重复、来源事件编号冲突，或同一事件编号对应不同内容时，导入会被直接拦截并进入异常处理；
        系统不会通过修改旧事件的来源标识来绕过冲突。</div>
      <div class="hint">设备名称、自述操作人与数据包内的校验值都不构成可信身份认证，冲突处理时必须人工确认信息来源。</div>
    </div></div>`;

  pane.querySelector("#save-label").onclick = async () => {
    const label = pane.querySelector("#i-label").value.trim();
    if (!label) { toast("请填写实例名称", "err"); return; }
    try {
      await api.put("/api/packages/instance/label", { label });
      toast("实例名称已保存", "ok");
      await loadInstance();
      drawInstance(pane);
    } catch (err) { toast(errText(err), "err"); }
  };
}

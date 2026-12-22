import { api } from "../api.js";
import { esc, fmtTime, fmtSize, badge, toast, errText, openForm, field, optionsHTML } from "../ui.js";

export async function mount(el) {
  const [atts, events] = await Promise.all([
    api.get("/api/attachments"),
    api.get("/api/events?page_size=50"),
  ]);
  el.innerHTML = `
    <section class="card" style="margin-bottom:14px">
      <div class="toolbar">
        <span class="small muted">附件按独立编号与 SHA-256 校验，使用相对路径存放于数据目录。</span>
        <span class="spacer"></span>
        <button class="btn" id="verify">浅层校验</button>
        <button class="btn" id="deep">深度校验（重算哈希）</button>
        <button class="btn primary" id="up">＋ 上传附件</button>
      </div>
      <div class="bd" id="verify-result" style="display:none"></div>
      <div class="bd tight" style="max-height:calc(100vh - 330px);overflow:auto">
        <table class="tbl"><thead><tr><th>原始文件名</th><th>大小</th><th>类型</th><th>录入时间</th><th>录入人</th><th>关联事件</th><th>SHA-256</th><th style="width:80px">操作</th></tr></thead>
          <tbody id="tb"></tbody></table>
      </div>
    </section>`;
  el.querySelector("#tb").innerHTML = atts.items.length ? atts.items.map((a) => `
    <tr><td><b>${esc(a.original_name)}</b><div class="small muted">${esc(a.source || "")}</div></td>
      <td class="num">${fmtSize(a.size)}</td><td class="small">${esc(a.mime)}</td>
      <td class="small nowrap">${fmtTime(a.created_at)}</td><td>${esc(a.created_by || "—")}</td>
      <td>${a.event_count ? badge(`${a.event_count} 条事件`, "blue") : badge("未关联", "amber")}</td>
      <td class="mono small">${esc((a.sha256 || "").slice(0, 16))}…</td>
      <td><a class="btn sm" href="/api/attachments/${esc(a.attachment_id)}/file" target="_blank">打开</a></td></tr>`).join("")
    : `<tr><td colspan="8"><div class="empty"><div class="big">⎘</div>还没有证据附件</div></td></tr>`;

  const verify = async (deep) => {
    const box = el.querySelector("#verify-result");
    box.style.display = "";
    box.innerHTML = `<span class="muted">正在校验…</span>`;
    try {
      const res = await api.get(`/api/attachments/verify${deep ? "?deep=true" : ""}`);
      box.innerHTML = res.ok
        ? `<div class="alert" style="border-color:#b7e0c4;background:#effaf3;color:#14532d">校验通过：共 ${res.total} 个附件，文件存在、大小一致${deep ? "、哈希一致" : ""}。</div>`
        : `<div class="alert red"><b>校验发现异常</b><div class="small">缺失：${esc(res.missing.join("；") || "无")}<br>大小不符：${esc(res.size_mismatch.join("；") || "无")}<br>哈希不符：${esc(res.hash_mismatch.join("；") || "无")}</div></div>`;
    } catch (err) { box.innerHTML = `<div class="alert red">${esc(errText(err))}</div>`; }
  };
  el.querySelector("#verify").onclick = () => verify(false);
  el.querySelector("#deep").onclick = () => verify(true);
  el.querySelector("#up").onclick = () => uploadDialog(events.items, () => mount(el));
  return { title: "证据附件", crumb: `${atts.items.length} 个附件 · 受管目录与完整性校验` };
}

function uploadDialog(events, after) {
  const recent = events.map((e) => ({
    value: e.event_id,
    label: `#${e.seq} · ${fmtTime(e.recorded_at)} · ${(e.description || e.event_type).slice(0, 42)}`,
  }));
  openForm({
    title: "上传证据附件",
    note: "每个附件必须关联到具体变更事件，形成可追溯的证据链。",
    html: `${field("关联事件", "event_id", { options: recent, required: true })}
      <label class="fld"><span>文件<b>*</b></span><input class="input" type="file" name="file"></label>
      <div class="hint">支持图片、PDF、Office 文档、文本与压缩包，单文件不超过 30MB；文件名与哈希会写入数据库。</div>`,
    okText: "上传",
    onSubmit: async (data) => {
      if (!data.file) throw new Error("请选择文件");
      if (!data.event_id) throw new Error("请选择关联事件");
      const fd = new FormData();
      fd.append("file", data.file);
      fd.append("event_id", data.event_id);
      fd.append("source", "证据附件页");
      await api.upload("/api/attachments", fd);
      toast("附件已上传并关联", "ok");
      if (after) after();
    },
  });
}

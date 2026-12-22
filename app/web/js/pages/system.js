import { api } from "../api.js";
import { esc, fmtTime, badge, toast, errText, openForm, field, confirmBox } from "../ui.js";

export async function mount(el) {
  const [info, integrity] = await Promise.all([api.get("/api/system/info"), api.get("/api/system/integrity")]);
  const identity = info.identity || {};
  const op = info.operator || {};
  el.innerHTML = `${identity.pending_decision ? `<div class="alert" style="margin-bottom:14px"><b>设备身份待确认：</b>当前数据目录位于新的电脑，确认前正式写入会被拦截。
    <div class="flex" style="margin-top:8px"><button class="btn primary" id="migrate">这是完整迁移</button>
    <button class="btn" id="copy">这是复制给他人使用</button></div></div>` : ""}
    <section class="card">
      <div class="tabs" id="tabs">
        <button class="tab active" data-tab="basic">基本设置</button>
        <button class="tab" data-tab="runtime">运行与数据</button>
        <button class="tab" data-tab="identity">设备与身份</button>
      </div>
      <div class="bd" id="panel"></div>
    </section>`;
  const panel = el.querySelector("#panel");

  const resolveIdentity = async (mode) => {
    const ok = await confirmBox({
      title: mode === "migrate" ? "确认为完整迁移" : "确认生成新副本身份",
      message: mode === "migrate"
        ? "保留原设备标识，适用于整台数据搬到新电脑继续使用。"
        : "当前实例退居历史，新实例获得新设备标识；历史来源标识不变。",
      okText: "确认", danger: mode === "copy",
    });
    if (!ok) return;
    try {
      await api.post(mode === "migrate" ? "/api/system/identity/resolve" : "/api/system/identity/rotate", { mode, label: "" });
      toast("身份已更新", "ok");
      location.reload();
    } catch (err) { toast(errText(err), "err"); }
  };

  const draw = (tab) => {
    el.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    if (tab === "basic") {
      panel.innerHTML = `<div class="grid c2">
        <div><dl class="kv"><dt>本机操作人</dt><dd><b>${esc(op.name || "未设置")}</b></dd>
          <dt>角色 / 分工</dt><dd>${esc(op.role || "—")}</dd></dl>
          <button class="btn sm" id="op" style="margin-top:12px">修改操作人</button></div>
        <div><dl class="kv"><dt>程序版本</dt><dd>v${esc(info.app_version)}</dd>
          <dt>数据结构版本</dt><dd>${esc(info.schema_version)}（目标 ${esc(info.target_schema_version)}）</dd>
          <dt>数据目录</dt><dd class="mono small">${esc(info.paths.data)}</dd></dl></div>
      </div>`;
      panel.querySelector("#op").onclick = () => openForm({
        title: "修改本机操作人",
        html: `${field("姓名", "name", { value: op.name || "", required: true })}${field("角色 / 分工", "role", { value: op.role || "" })}`,
        onSubmit: async (data) => {
          if (!data.name.trim()) throw new Error("姓名不能为空");
          await api.put("/api/system/operator", data);
          toast("操作人已更新", "ok");
          mount(el);
        },
      });
      return;
    }
    if (tab === "runtime") {
      panel.innerHTML = `<dl class="kv">
          <dt>运行端口</dt><dd class="mono">${esc(info.runtime.port)}</dd>
          <dt>启动时间</dt><dd>${fmtTime(info.runtime.started_at)}</dd>
          <dt>变更记录数</dt><dd>${info.event_count}</dd>
          <dt>完整性</dt><dd>${integrity.ok ? badge("通过", "green") : badge("存在异常", "red")}
            ${integrity.problems.length ? `<div class="small">${esc(integrity.problems.join("；"))}</div>` : ""}</dd>
          <dt>附件</dt><dd>${integrity.attachments.total} 个 · 缺失 ${integrity.attachments.missing.length} · 大小不符 ${integrity.attachments.size_mismatch.length}</dd>
        </dl>
        <div class="flex" style="margin-top:12px"><button class="btn sm" id="check">重新校验</button>
          <button class="btn sm" id="deep">深度校验附件</button></div>
        <details class="tech"><summary>高级信息（目录与进程，排障用）</summary>
          <dl class="kv"><dt>程序目录</dt><dd class="mono small">${esc(identity.program_root || "")}</dd>
            <dt>数据库</dt><dd class="mono small">${esc(info.paths.db)}</dd>
            <dt>附件目录</dt><dd class="mono small">${esc(info.paths.attachments)}</dd>
            <dt>备份目录</dt><dd class="mono small">${esc(info.paths.backups)}</dd>
            <dt>进程号</dt><dd class="mono">${esc(info.runtime.pid)}</dd></dl>
          ${info.runtime.upgrade && info.runtime.upgrade.applied && info.runtime.upgrade.applied.length
            ? `<div class="small muted">本次启动已升级结构：${esc((info.runtime.upgrade.applied || []).join("、"))}；升级前备份：${esc(info.runtime.upgrade.backup || "—")}</div>` : ""}
        </details>`;
      panel.querySelector("#check").onclick = async () => {
        try {
          const res = await api.get("/api/system/integrity");
          toast(res.ok ? "完整性校验通过" : "发现异常，请查看详情", res.ok ? "ok" : "err");
          mount(el);
        } catch (err) { toast(errText(err), "err"); }
      };
      panel.querySelector("#deep").onclick = async () => {
        try {
          const res = await api.get("/api/system/integrity?deep=true");
          toast(res.ok ? "深度校验通过" : "发现附件异常", res.ok ? "ok" : "err");
          mount(el);
        } catch (err) { toast(errText(err), "err"); }
      };
      return;
    }
    panel.innerHTML = `<dl class="kv">
        <dt>身份状态</dt><dd>${identity.pending_decision ? badge("待确认", "amber") : badge("已确认", "green")}</dd>
        <dt>来源</dt><dd>${identity.origin_device_id ? "迁移或复制的实例" : "本机原始实例"}</dd>
      </dl>
      <div class="flex wrap" style="margin-top:12px"><button class="btn sm" id="rotate">为副本生成新身份</button>
        <button class="btn sm" id="mig2">标记为完整迁移</button></div>
      <details class="tech"><summary>技术标识（交付与排障用）</summary>
        <dl class="kv"><dt>设备 ID</dt><dd class="mono small">${esc(identity.device_id || "—")}</dd>
          <dt>机器指纹</dt><dd class="mono small">${esc(identity.machine_key || "—")}</dd>
          <dt>来源设备</dt><dd class="mono small">${esc(identity.origin_device_id || "（原始）")}</dd></dl>
      </details>`;
    const resolve = resolveIdentity;
    panel.querySelector("#rotate").onclick = () => resolve("copy");
    panel.querySelector("#mig2").onclick = () => resolve("migrate");
  };

  el.querySelectorAll(".tab").forEach((b) => { b.onclick = () => draw(b.dataset.tab); });
  draw("basic");
  el.querySelector("#migrate") && (el.querySelector("#migrate").onclick = () => resolveIdentity("migrate"));
  el.querySelector("#copy") && (el.querySelector("#copy").onclick = () => resolveIdentity("copy"));
  return { title: "系统设置", crumb: "操作人、运行信息与设备身份" };
}

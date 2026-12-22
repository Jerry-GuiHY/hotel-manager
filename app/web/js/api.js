function showConflictNotice(detail) {
  let box = document.getElementById("conflict-notice");
  if (!box) {
    box = document.createElement("div");
    box.id = "conflict-notice";
    box.style.cssText = "position:fixed;left:50%;top:16px;transform:translateX(-50%);z-index:9999;" +
      "max-width:min(720px,92vw);background:#fff4e5;border:1px solid #f0b46b;border-radius:8px;" +
      "padding:10px 14px;box-shadow:0 6px 24px rgba(0,0,0,.12);font-size:13px;line-height:1.6";
    document.body.appendChild(box);
  }
  box.textContent = "";
  const text = document.createElement("span");
  text.textContent = `${detail} `;
  const link = document.createElement("a");
  link.href = "#/packages";
  link.textContent = "前往冲突处理 →";
  link.style.cssText = "color:#b45309;font-weight:600;white-space:nowrap";
  const close = document.createElement("button");
  close.type = "button";
  close.textContent = "关闭";
  close.style.cssText = "margin-left:10px;border:0;background:none;color:#666;cursor:pointer";
  close.onclick = () => box.remove();
  box.append(text, link, close);
}

const JSON_HEADERS = { "Content-Type": "application/json" };

export class ApiError extends Error {
  constructor(status, detail, code) {
    super(typeof detail === "string" ? detail : JSON.stringify(detail));
    this.status = status;
    this.detail = detail;
    this.code = code;
  }
}

async function request(path, { method = "GET", body, form } = {}) {
  const options = { method, headers: {} };
  if (body !== undefined) {
    options.headers = JSON_HEADERS;
    options.body = JSON.stringify(body);
  }
  if (form) options.body = form;
  let resp;
  try {
    resp = await fetch(path, options);
  } catch (err) {
    throw new ApiError(0, "无法连接本地服务，请确认程序仍在运行。", "offline");
  }
  const text = await resp.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!resp.ok) {
    const detail = data && data.detail ? data.detail : (data || `请求失败（${resp.status}）`);
    if (data && data.code === "conflict_blocked") showConflictNotice(detail);
    throw new ApiError(resp.status, detail, data && data.code);
  }
  return data;
}

export const api = {
  get: (path) => request(path),
  post: (path, body) => request(path, { method: "POST", body }),
  patch: (path, body) => request(path, { method: "PATCH", body }),
  put: (path, body) => request(path, { method: "PUT", body }),
  del: (path) => request(path, { method: "DELETE" }),
  upload: (path, form) => request(path, { method: "POST", form }),
};

export function qs(params) {
  const p = new URLSearchParams();
  Object.entries(params || {}).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "") p.set(k, v);
  });
  const s = p.toString();
  return s ? `?${s}` : "";
}

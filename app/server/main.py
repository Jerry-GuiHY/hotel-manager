"""FastAPI 应用：系统接口、业务路由、静态页面挂载。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import diagnostics
from .api import attachments as attachments_api
from .api import conferences, events as events_api, experts, fields, imports as imports_api, lodging, merges, orgs, participants, system_ext
from .api import onsite as onsite_api
from .api import reports as reports_api
from .api import history_api, worklog_api, allocation_api, packages_api, insight
from .config import APP_VERSION, TARGET_SCHEMA_VERSION, AppPaths
from .core import settings as app_settings
from .core.events import ChangeValidationError, write_event
from .core.identity import identity_info
from .core.invariants import InvariantError
from .db import connect, get_meta, now_iso


def create_app(paths: AppPaths, runtime: dict) -> FastAPI:
    app = FastAPI(title="会议嘉宾与住宿管理系统", version=APP_VERSION, docs_url="/api/docs", redoc_url=None)
    app.state.paths = paths
    app.state.runtime = runtime
    app.state.server = None

    def _db():
        return connect(paths.db)

    @app.exception_handler(LookupError)
    async def _not_found(request: Request, exc: LookupError):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(ChangeValidationError)
    async def _invalid_change(request: Request, exc: ChangeValidationError):
        return JSONResponse(status_code=422, content={"detail": str(exc), "code": "change_invalid"})

    @app.exception_handler(InvariantError)
    async def _invariant(request: Request, exc: InvariantError):
        return JSONResponse(status_code=409, content={"detail": str(exc), "code": "invariant_failed"})

    @app.exception_handler(sqlite3.IntegrityError)
    async def _integrity(request: Request, exc: sqlite3.IntegrityError):
        return JSONResponse(status_code=409, content={"detail": "数据约束冲突：" + str(exc), "code": "constraint"})

    from .domain.sync_import import ImportBlocked
    from .domain.sync_conflicts import ConflictBlocked

    @app.exception_handler(ConflictBlocked)
    async def _conflict_blocked(request: Request, exc: ConflictBlocked):
        return JSONResponse(status_code=409, content={"detail": str(exc), "code": "conflict_blocked"})

    @app.exception_handler(ImportBlocked)
    async def _import_blocked(request: Request, exc: ImportBlocked):
        code = getattr(exc, "code", "blocked")
        status = 409 if code in ("plan_stale", "plan_expired", "plan_used", "duplicate_instance",
                                 "file_changed", "package_mismatch", "plan_blocked",
                                 "duplicate_instance_event", "attachment_conflict") else 400
        return JSONResponse(status_code=status, content={"detail": str(exc), "code": code})

    @app.exception_handler(ValueError)
    async def _bad_request(request: Request, exc: ValueError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    IDENTITY_WRITE_EXEMPT = ("/api/system/identity", "/api/system/operator", "/api/system/shutdown",
                             "/api/system/note")

    @app.middleware("http")
    async def write_guard(request: Request, call_next):
        """身份未决或未设置操作人时拦截正式业务写入。"""
        path = request.url.path
        if path.startswith("/api") and request.method in ("POST", "PUT", "PATCH", "DELETE") \
                and not path.startswith(IDENTITY_WRITE_EXEMPT):
            with closing(_db()) as conn:
                identity = identity_info(conn)
                operator = (app_settings.get(conn, "operator") or {}).get("name") or \
                    paths.operator.get("name")
            if identity["pending_decision"]:
                return JSONResponse(status_code=409, content={
                    "detail": "检测到数据可能被复制到新电脑。请先在【系统与身份】确认这是完整迁移还是复制协作，再继续录入。",
                    "code": "identity_pending",
                })
            if not operator:
                return JSONResponse(status_code=409, content={
                    "detail": "请先在【系统与身份】填写本机操作人姓名，所有正式变更都需要记录操作人。",
                    "code": "operator_required",
                })
        return await call_next(request)

    @app.middleware("http")
    async def same_origin_guard(request: Request, call_next):
        """仅接受本机回环地址，并拒绝跨站写入，降低本地服务被网页驱动的风险。"""
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            host = request.headers.get("host", "")
            hostname = host.split(":")[0].strip("[]").lower()
            if hostname not in ("127.0.0.1", "localhost", "::1", "testserver"):
                return JSONResponse(status_code=403, content={
                    "detail": "只允许通过本机回环地址访问，请使用 http://127.0.0.1 打开系统。",
                    "code": "host_not_allowed"})
            origin = request.headers.get("origin")
            if origin:
                parsed = urlparse(origin)
                if parsed.netloc and parsed.netloc.lower() != host.lower():
                    return JSONResponse(status_code=403, content={
                        "detail": "跨站请求已被拒绝。请从系统页面内执行操作，不要从其他网站提交。",
                        "code": "cross_site_blocked"})
        return await call_next(request)

    @app.get("/api/system/health")
    def health():
        try:
            with closing(_db()) as conn:
                conn.execute("SELECT 1").fetchone()
            status = "ok"
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(status_code=503, content={"status": "degraded", "error": str(exc)})
        return {
            "status": status,
            "app_version": APP_VERSION,
            "schema_version": runtime.get("schema_version", TARGET_SCHEMA_VERSION),
            "device_id": runtime.get("device_id"),
            "port": runtime.get("port"),
            "pid": runtime.get("pid"),
            "data_dir": str(paths.data),
            "time": now_iso(),
        }

    @app.get("/api/system/info")
    def info():
        with closing(_db()) as conn:
            device_id = get_meta(conn, "device_id") or runtime.get("device_id")
            operator = app_settings.get(conn, "operator") or paths.operator
            events = conn.execute("SELECT COUNT(*) AS c FROM change_event").fetchone()["c"]
            row = conn.execute("SELECT MAX(version) AS v FROM schema_migration").fetchone()
            identity = identity_info(conn)
        return {
            "app_version": APP_VERSION,
            "target_schema_version": TARGET_SCHEMA_VERSION,
            "schema_version": row["v"],
            "device_id": device_id,
            "operator": operator,
            "identity": identity,
            "event_count": events,
            "paths": {
                "root": str(paths.root),
                "data": str(paths.data),
                "db": str(paths.db),
                "attachments": str(paths.attachments),
                "backups": str(paths.backups),
            },
            "runtime": {
                "port": runtime.get("port"),
                "pid": runtime.get("pid"),
                "python": runtime.get("python_version"),
                "started_at": runtime.get("started_at"),
                "upgrade": runtime.get("upgrade"),
            },
            "config": {k: v for k, v in paths.config.items() if k != "operator"},
        }

    @app.get("/api/system/diagnostics")
    def system_diagnostics():
        return diagnostics.run(paths, {"port": runtime.get("port"), "pid": runtime.get("pid")})

    @app.post("/api/system/shutdown")
    def shutdown():
        server = app.state.server
        if server is None:
            raise HTTPException(status_code=409, detail="服务实例未就绪")
        server.should_exit = True
        return {"ok": True, "message": "已请求安全停止"}

    @app.put("/api/system/operator")
    async def set_operator(request: Request):
        payload = await request.json()
        name = str(payload.get("name") or "").strip()
        role = str(payload.get("role") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="操作人姓名不能为空")
        with closing(_db()) as conn:
            device_id = get_meta(conn, "device_id") or runtime["device_id"]
            try:
                app_settings.set_value(
                    conn,
                    "operator",
                    {"name": name, "role": role},
                    device_id=device_id,
                    operator=name,
                    description="设置本机操作人：" + name + (f"（{role}）" if role else ""),
                    source_type="界面设置",
                )
            except ChangeValidationError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"ok": True, "operator": {"name": name, "role": role}}

    @app.put("/api/system/note")
    async def write_note(request: Request):
        """P0 自检接口：走统一写入通道写一条备注，用于验证审计链。"""
        payload = await request.json()
        key = str(payload.get("key") or "").strip()
        value = payload.get("value")
        if not key:
            raise HTTPException(status_code=400, detail="key 不能为空")
        with closing(_db()) as conn:
            device_id = get_meta(conn, "device_id") or runtime["device_id"]
            operator = (app_settings.get(conn, "operator") or {}).get("name") or paths.operator.get("name")
            result = write_event(
                conn,
                event_type="note_update",
                category="settings",
                mutations=[{"obj_type": "app_setting", "obj_id": key, "state": {"value": value}}],
                device_id=device_id,
                operator=operator,
                description="写入自检备注：" + key,
                source_type="系统自检",
            )
            return {"ok": True, "result": result, "value": app_settings.get(conn, key)}

    for router in (conferences.router, fields.router, merges.router, experts.router, orgs.router, orgs.dept_router,
                   participants.router, imports_api.router, events_api.router, attachments_api.router,
                   system_ext.router, system_ext.stats_router, lodging.router, onsite_api.router,
                   reports_api.router, history_api.router, worklog_api.router, worklog_api.backup_router,
                   allocation_api.router, packages_api.router, insight.router):
        app.include_router(router)

    # 静态页面（最后挂载，避免遮挡 /api）
    app.mount("/", StaticFiles(directory=str(paths.web), html=True), name="web")
    return app



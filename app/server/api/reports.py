"""P5 报表中心与导出接口。"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from ..config import read_config
from ..domain import exports, reporting, reports
from ..domain.snapshot import snapshot_at, snapshot_current
from .deps import audit, body, ctx

router = APIRouter(prefix="/api", tags=["reports"])


def _snapshot(conn, conference_id: str, params: dict):
    if params.get("at") or params.get("seq"):
        return snapshot_at(conn, conference_id, at=params.get("at"), seq=int(params["seq"]) if params.get("seq") else None)
    return snapshot_current(conn, conference_id)


def _report(conn, snap, payload: dict) -> dict:
    template_id = payload.get("template_id")
    code = payload.get("code") or payload.get("template_code")
    if template_id:
        report = reports.build_for_template(conn, snap, template_id)
    elif code:
        report = reports.build_preset(snap, code, payload.get("preset_options") or {})
    else:
        raise ValueError("必须选择报表模板")
    # 导出字段可超出预设默认列：从统一字段目录补齐列定义，保证自定义字段与未知/空值列可导出
    requested = (payload.get("params") or {}).get("fields") or []
    catalog = {c["key"]: c for c in reports.field_catalog(snap)}
    for key in requested:
        if key in catalog and not any(c.get("key") == key for c in report["columns"]):
            report["columns"].append(catalog[key])
    return report


def _bundle_problems(conn, snap, report: dict, payload: dict, scope: str) -> list[dict]:
    code = report.get("code")
    params = payload.get("params") or payload
    if scope == "selected":
        return []
    if code in ("lodging_master", "lodging_satisfied", "lodging_coordinate", "lodging_self"):
        tables = [reports.build_preset(snap, c) for c in
                  ("lodging_master", "lodging_satisfied", "lodging_coordinate", "lodging_self")]
        return reports.validate_bundle(snap, tables)
    if code == "room_inventory":
        summary = reporting.room_type_summary(snap, params.get("day"))
        return reports.validate_bundle(snap, [], room_summary=summary)
    return []


@router.get("/conferences/{conference_id}/reports/templates")
def template_list(conference_id: str, c=Depends(ctx)):
    config = read_config(c["paths"].root)
    return {"items": reports.list_templates(c["conn"]),
            "presets": [{"code": k, "name": v, "classification": reports.PRESET_CLASSIFICATION.get(k)}
                        for k, v in reports.PRESETS.items()],
            "status_colors": (config.get("report") or {}).get("status_colors"),
            "status_map": (config.get("report") or {}).get("status_map"),
            "pdf": (config.get("report") or {}).get("pdf")}


@router.get("/conferences/{conference_id}/reports/fields")
def field_list(conference_id: str, at: str = "", seq: int | None = None, c=Depends(ctx)):
    snap = _snapshot(c["conn"], conference_id, {"at": at, "seq": seq})
    return {"items": reports.field_catalog(snap),
            "room_types": [{"room_type_id": t.get("room_type_id"), "name": t.get("name"),
                            "code": t.get("code"), "sort_order": t.get("sort_order")}
                           for t in sorted(snap.room_types, key=lambda x: (x.get("sort_order", 100), x.get("name") or ""))],
            "provinces": sorted({p.get("province") for p in snap.active_participants() if p.get("province")}),
            "orgs": sorted({p.get("org_name_snapshot") for p in snap.active_participants() if p.get("org_name_snapshot")}),
            "positions": sorted({p.get("position") for p in snap.active_participants() if p.get("position")}),
            "titles": sorted({p.get("title") for p in snap.active_participants() if p.get("title")})}


@router.post("/conferences/{conference_id}/reports/preview")
async def preview_report(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    params = {**(payload.get("params") or {}), **{k: payload[k] for k in ("at", "seq") if k in payload}}
    params["operator"] = c["operator"]
    snap = _snapshot(c["conn"], conference_id, params)
    report = _report(c["conn"], snap, payload)
    report.setdefault("meta", {})["conference_name"] = snap.conference.get("name")
    if not ((payload.get("params") or {}).get("fields") or payload.get("fields")) \
            and not ((payload.get("params") or {}).get("include_contact") or payload.get("include_contact")):
        report = exports.scrub_contact(report, include_contact=False)
    scope = params.get("scope") or "all"
    problems = _bundle_problems(c["conn"], snap, report, payload, scope)
    report = _apply_note_policy(report, payload)
    result = exports.preview(c["conn"], c["paths"], snap, report, params, problems)
    result["fields"] = reports.field_catalog(snap)
    result["room_types"] = [{"room_type_id": t.get("room_type_id"), "name": t.get("name"),
                             "sort_order": t.get("sort_order")} for t in snap.room_types]
    result["scope_summary"] = {"all": len(report.get("member_ids") or []),
                               "selected": len(params.get("participant_ids") or [])}
    return result


@router.post("/conferences/{conference_id}/reports/export")
async def export_report(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    params = {**(payload.get("params") or {}), **{k: payload[k] for k in ("at", "seq") if k in payload}}
    params["operator"] = c["operator"]
    snap = _snapshot(c["conn"], conference_id, params)
    report = _report(c["conn"], snap, payload)
    report.setdefault("meta", {})["conference_name"] = snap.conference.get("name")
    if not ((payload.get("params") or {}).get("fields") or payload.get("fields")) \
            and not ((payload.get("params") or {}).get("include_contact") or payload.get("include_contact")):
        report = exports.scrub_contact(report, include_contact=False)
    scope = params.get("scope") or "all"
    problems = _bundle_problems(c["conn"], snap, report, payload, scope)
    if any(p.get("level") == "error" for p in problems):
        raise ValueError("导出前一致性检查未通过：" + "；".join(p["message"] for p in problems if p.get("level") == "error"))
    report = _apply_note_policy(report, payload)
    return exports.run_export(c["conn"], c["paths"], snap, report, params, operator=c["operator"],
                              device_id=c["device_id"])


def _apply_note_policy(report: dict, payload: dict) -> dict:
    """对外报表默认不导出人员备注；管理员显式勾选 include_note 才输出。"""
    params = payload.get("params") or {}
    include = bool(params.get("include_note") or payload.get("include_note"))
    if include:
        return report
    if not any(c.get("key") == "note" for c in report.get("columns", [])):
        return report
    return {
        **report,
        "columns": [c for c in report.get("columns", []) if c.get("key") != "note"],
        "rows": [{k: v for k, v in row.items() if k != "note"} for row in report.get("rows", [])],
        "sections": [{**s, "rows": [{k: v for k, v in row.items() if k != "note"} for row in s.get("rows", [])]}
                     for s in report.get("sections", [])],
    }


@router.post("/conferences/{conference_id}/reports/bundle-check")
async def bundle_check(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    snap = _snapshot(c["conn"], conference_id, payload)
    code = payload.get("code") or "lodging_master"
    report = reports.build_preset(snap, code)
    problems = _bundle_problems(c["conn"], snap, report, payload, payload.get("scope") or "all")
    return {"code": code, "problems": problems, "ok": not any(p.get("level") == "error" for p in problems)}


@router.get("/conferences/{conference_id}/exports")
def export_list(conference_id: str, c=Depends(ctx)):
    rows = c["conn"].execute(
        """SELECT * FROM report_export WHERE conference_id=? ORDER BY created_at DESC LIMIT 100""",
        (conference_id,)).fetchall()
    return {"items": [{**dict(r), "params": json.loads(r["params_json"] or "{}"),
                       "warnings": json.loads(r["warnings_json"] or "[]"),
                       "download_url": "/api/exports/" + r["export_id"] + "/download"} for r in rows]}


@router.get("/exports/{export_id}/download")
def export_download(export_id: str, c=Depends(ctx)):
    row = c["conn"].execute("SELECT * FROM report_export WHERE export_id=?", (export_id,)).fetchone()
    if not row or not row["file_rel"]:
        raise LookupError("导出文件不存在")
    path = c["paths"].data / row["file_rel"]
    if not path.is_file():
        raise LookupError("导出文件已被清理")
    media = {"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
             "pdf": "application/pdf", "zip": "application/zip"}.get(row["format"], "application/octet-stream")
    return FileResponse(str(path), filename=row["name"] + "." + row["format"], media_type=media)


@router.post("/conferences/{conference_id}/reports/templates")
async def template_create(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return reports.save_template(c["conn"], payload, device_id=c["device_id"], operator=c["operator"])


@router.patch("/reports/templates/{template_id}")
async def template_update(template_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return reports.save_template(c["conn"], payload, device_id=c["device_id"], operator=c["operator"],
                                 template_id=template_id)


@router.post("/reports/templates/{template_id}/copy")
async def template_copy(template_id: str, c=Depends(ctx)):
    return reports.copy_template(c["conn"], template_id, operator=c["operator"])


@router.delete("/reports/templates/{template_id}")
def template_delete(template_id: str, c=Depends(ctx)):
    reports.delete_template(c["conn"], template_id)
    return {"ok": True}
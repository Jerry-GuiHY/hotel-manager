"""P4 现场会务接口：状态、签到、实际入住、核查、释放、任务与总览。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

from ..domain import checkin as checkin_svc
from ..domain import onsite, reconcile, release, statuses, stay, tasks
from .deps import audit, body, ctx

router = APIRouter(prefix="/api", tags=["onsite"])


# ---------------- 状态 ----------------

@router.get("/conferences/{conference_id}/statuses")
def status_list(conference_id: str, dimension: str = "", c=Depends(ctx)):
    return {"items": statuses.list_statuses(c["conn"], conference_id, dimension or None),
            "dimensions": statuses.DIMENSIONS,
            "semantics": {k: [{"value": v, "label": l} for v, l in vals.items()]
                          for k, vals in statuses.SEMANTICS.items()}}


@router.post("/conferences/{conference_id}/statuses")
async def status_create(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return statuses.create_status(c["conn"], conference_id, payload, device_id=c["device_id"],
                                  operator=c["operator"], audit=audit(payload))


@router.patch("/statuses/{status_id}")
async def status_update(status_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return statuses.update_status(c["conn"], status_id, payload, device_id=c["device_id"],
                                  operator=c["operator"], audit=audit(payload))


@router.post("/participants/{participant_id}/status")
async def person_status(participant_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return statuses.set_person_status(c["conn"], participant_id, payload.get("dimension"), payload.get("code"),
                                      device_id=c["device_id"], operator=c["operator"], audit=audit(payload),
                                      note=payload.get("note"))


@router.post("/rooms/{room_id}/status")
async def room_status(room_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return statuses.set_room_status(c["conn"], room_id, payload.get("code"), device_id=c["device_id"],
                                    operator=c["operator"], audit=audit(payload), note=payload.get("note"))


# ---------------- 签到 ----------------

@router.get("/conferences/{conference_id}/checkin/overview")
def checkin_overview(conference_id: str, province: str = "", org: str = "", c=Depends(ctx)):
    return checkin_svc.overview(c["conn"], conference_id, {"province": province, "org": org})


@router.get("/conferences/{conference_id}/checkin/records")
def checkin_records(conference_id: str, c=Depends(ctx)):
    rows = c["conn"].execute(
        """SELECT r.*, p.name, p.org_name_snapshot FROM checkin_record r
           JOIN participant p ON p.participant_id=r.participant_id
           WHERE r.conference_id=? ORDER BY r.checkin_at DESC""", (conference_id,)).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.post("/participants/{participant_id}/checkin")
async def check_in(participant_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return checkin_svc.check_in(c["conn"], participant_id, at=payload.get("checkin_at"),
                                method=payload.get("method") or "manual", source=payload.get("source") or "现场签到",
                                note=payload.get("note"), device_id=c["device_id"], operator=c["operator"],
                                audit=audit(payload))


@router.post("/conferences/{conference_id}/checkin/batch")
async def check_in_batch(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return checkin_svc.batch_check_in(c["conn"], c["paths"], payload.get("participant_ids") or [],
                                      at=payload.get("checkin_at"), note=payload.get("note"),
                                      device_id=c["device_id"], operator=c["operator"], audit=audit(payload))


@router.post("/checkin/{checkin_id}/revoke")
async def check_in_revoke(checkin_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    reason = str(payload.get("reason") or "").strip()
    if not reason:
        raise ValueError("撤销签到必须填写原因")
    return checkin_svc.revoke(c["conn"], checkin_id, reason=reason, device_id=c["device_id"],
                              operator=c["operator"], audit=audit(payload))


@router.post("/participants/{participant_id}/arrival-plan")
async def arrival_plan(participant_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return checkin_svc.set_arrival_plan(c["conn"], participant_id, payload, device_id=c["device_id"],
                                        operator=c["operator"], audit=audit(payload))


@router.post("/participants/{participant_id}/contact-log")
async def contact_log(participant_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return checkin_svc.log_contact(c["conn"], participant_id, payload, device_id=c["device_id"],
                                   operator=c["operator"], audit=audit(payload))


@router.post("/conferences/{conference_id}/checkin/import")
async def checkin_import(conference_id: str, file: UploadFile = File(...), c=Depends(ctx)):
    return checkin_svc.save_batch(c["conn"], c["paths"], conference_id, "checkin",
                                  file.filename or "签到表.xlsx", await file.read(), c["operator"])


@router.post("/conferences/{conference_id}/stay/import")
async def stay_import(conference_id: str, file: UploadFile = File(...), c=Depends(ctx)):
    return checkin_svc.save_batch(c["conn"], c["paths"], conference_id, "stay",
                                  file.filename or "酒店入住表.xlsx", await file.read(), c["operator"])


@router.get("/ops-imports/{batch_id}")
def ops_batch(batch_id: str, c=Depends(ctx)):
    row = checkin_svc.get_batch(c["conn"], c["paths"], batch_id)
    row.pop("abs_path", None)
    return row


@router.get("/ops-imports/{batch_id}/headers")
def ops_headers(batch_id: str, sheet: str = "", header_row: int = 1, header_start: int = 0, c=Depends(ctx)):
    batch = checkin_svc.get_batch(c["conn"], c["paths"], batch_id)
    headers, rows = checkin_svc.read_rows(Path(batch["abs_path"]), sheet or "Sheet1", header_row,
                                          header_start or None)
    return {"headers": headers, "sample": rows[:5], "row_count": len(rows)}


@router.get("/ops-imports/{batch_id}/analyze")
def ops_analyze(batch_id: str, sheet: str = "", c=Depends(ctx)):
    """自动识别复杂 Excel：合并单元格、多级表头、同义字段；低置信度列转人工核实。"""
    from ..domain import excel_intake
    batch = checkin_svc.get_batch(c["conn"], c["paths"], batch_id)
    result = excel_intake.analyze(Path(batch["abs_path"]), sheet or None)
    result["batch_id"] = batch_id
    result["kind"] = batch["kind"]
    return result


@router.post("/ops-imports/{batch_id}/preview")
async def ops_preview(batch_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    batch = checkin_svc.get_batch(c["conn"], c["paths"], batch_id)
    sheet = payload.get("sheet") or "Sheet1"
    header_row = int(payload.get("header_row") or 1)
    header_start = payload.get("header_start")
    if header_start is not None:
        header_start = int(header_start)
    mapping = payload.get("mapping") or {}
    if batch["kind"] == "checkin":
        if not mapping.get("name"):
            raise ValueError("必须映射姓名列")
        return checkin_svc.preview_checkin(c["conn"], c["paths"], batch, sheet, header_row, mapping,
                                           payload.get("code_map") or {}, header_start)
    if not mapping.get("name"):
        raise ValueError("必须映射姓名列")
    return stay.preview_stay(c["conn"], c["paths"], batch, sheet, header_row, mapping, header_start)


@router.post("/ops-imports/{batch_id}/commit")
async def ops_commit(batch_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    batch = checkin_svc.get_batch(c["conn"], c["paths"], batch_id)
    sheet = payload.get("sheet") or batch.get("sheet") or "Sheet1"
    header_row = int(payload.get("header_row") or batch.get("header_row") or 1)
    header_start = payload.get("header_start")
    if header_start is not None:
        header_start = int(header_start)
    mapping = payload.get("mapping") or {}
    if batch["kind"] == "checkin":
        return checkin_svc.commit_checkin(c["conn"], c["paths"], batch, sheet=sheet, header_row=header_row,
                                          mapping=mapping, code_map=payload.get("code_map") or {},
                                          decisions=payload.get("rows") or [], device_id=c["device_id"],
                                          operator=c["operator"], audit=audit(payload),
                                          header_start=header_start)
    return stay.commit_stay(c["conn"], c["paths"], batch, sheet=sheet, header_row=header_row, mapping=mapping,
                            decisions=payload.get("rows") or [], device_id=c["device_id"],
                            operator=c["operator"], audit=audit(payload), header_start=header_start)


# ---------------- 实际入住 ----------------

@router.get("/conferences/{conference_id}/stay/records")
def stay_records(conference_id: str, hotel: str = "", building: str = "", room_no: str = "",
                 verify_status: str = "", c=Depends(ctx)):
    return {"items": stay.list_stays(c["conn"], conference_id,
                                     {"hotel": hotel, "building": building, "room_no": room_no,
                                      "verify_status": verify_status})}


@router.get("/conferences/{conference_id}/stay/room-state")
def stay_room_state(conference_id: str, hotel: str = "", building: str = "", room_no: str = "", day: str = "",
                    c=Depends(ctx)):
    return stay.room_actual_state(c["conn"], conference_id, hotel, building, room_no, day or None)


@router.post("/stay/{stay_id}/verify")
async def stay_verify(stay_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return stay.verify(c["conn"], stay_id, verify_status=payload.get("verify_status") or "verified",
                       note=payload.get("note"), evidence_attachment_id=payload.get("evidence_attachment_id"),
                       device_id=c["device_id"], operator=c["operator"], audit=audit(payload))


# ---------------- 核查 ----------------

@router.post("/conferences/{conference_id}/reconcile")
async def run_reconcile(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return reconcile.run(c["conn"], conference_id, device_id=c["device_id"], operator=c["operator"],
                         audit=audit(payload),
                         include_actual_stay=bool(payload.get("include_actual_stay")))


@router.get("/conferences/{conference_id}/discrepancies")
def discrepancies(conference_id: str, status: str = "open", code: str = "", c=Depends(ctx)):
    return {"items": reconcile.list_discrepancies(c["conn"], conference_id, status or None, code or None)}


@router.post("/discrepancies/{discrepancy_id}/resolve")
async def discrepancy_resolve(discrepancy_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    note = str(payload.get("note") or "").strip()
    if not note:
        raise ValueError("标注差异已处理必须填写说明")
    return reconcile.resolve(c["conn"], discrepancy_id, note=note, device_id=c["device_id"],
                             operator=c["operator"])


# ---------------- 释放 ----------------

@router.post("/conferences/{conference_id}/release/preview")
async def release_preview(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return release.preview(c["conn"], conference_id, room_id=payload.get("room_id"),
                           participant_ids=payload.get("participant_ids") or [],
                           days=payload.get("days") or None)


@router.post("/conferences/{conference_id}/release/confirm")
async def release_confirm(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    if not str(payload.get("reason") or "").strip():
        raise ValueError("释放房源必须填写原因")
    return release.confirm(c["conn"], conference_id, room_id=payload.get("room_id"),
                           participant_ids=payload.get("participant_ids") or [],
                           days=payload.get("days") or None, reason=payload.get("reason"),
                           verification=payload.get("verification") or {},
                           allow_locked=bool(payload.get("allow_locked")), device_id=c["device_id"],
                           operator=c["operator"], audit=audit(payload))


@router.get("/conferences/{conference_id}/release/stats")
def release_stats(conference_id: str, hotel: str = "", building: str = "", room_type_id: str = "",
                  day: str = "", c=Depends(ctx)):
    return release.stats(c["conn"], conference_id, hotel=hotel or None, building=building or None,
                         room_type_id=room_type_id or None, day=day or None)


# ---------------- 任务 ----------------

@router.get("/conferences/{conference_id}/tasks")
def task_list(conference_id: str, status: str = "", category: str = "", c=Depends(ctx)):
    return {"items": tasks.list_tasks(c["conn"], conference_id, status or None, category or None)}


@router.post("/conferences/{conference_id}/tasks")
async def task_create(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    if not str(payload.get("title") or "").strip():
        raise ValueError("任务名称不能为空")
    return tasks.create_task(c["conn"], conference_id=conference_id, title=payload["title"],
                             category=payload.get("category") or "manual",
                             source_type=payload.get("source_type") or "人工创建",
                             source_ref=payload.get("source_ref"), reason=payload.get("reason"),
                             priority=payload.get("priority") or "normal", assignee=payload.get("assignee"),
                             due_at=payload.get("due_at"),
                             related_participant_id=payload.get("related_participant_id"),
                             related_room_id=payload.get("related_room_id"),
                             related_org_name=payload.get("related_org_name"),
                             dedupe_key=payload.get("dedupe_key"), device_id=c["device_id"],
                             operator=c["operator"], audit=audit(payload))


@router.patch("/tasks/{task_id}")
async def task_update(task_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return tasks.update_task(c["conn"], task_id, payload, device_id=c["device_id"],
                             operator=c["operator"], audit=audit(payload))


@router.post("/tasks/{task_id}/log")
async def task_log(task_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return tasks.add_log(c["conn"], task_id, payload, device_id=c["device_id"],
                         operator=c["operator"], audit=audit(payload))


@router.post("/tasks/{task_id}/link-event")
async def task_link_event(task_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    event_id = str(payload.get("event_id") or "").strip()
    if not event_id:
        raise ValueError("必须提供关联事件编号")
    return tasks.link_event(c["conn"], task_id, event_id)


# ---------------- 现场总览 ----------------

@router.get("/conferences/{conference_id}/onsite/overview")
def onsite_overview(conference_id: str, day: str = "", c=Depends(ctx)):
    return onsite.overview(c["conn"], conference_id, day or None)


@router.get("/conferences/{conference_id}/onsite/drill")
def onsite_drill(conference_id: str, metric: str, day: str = "", c=Depends(ctx)):
    return onsite.drill(c["conn"], conference_id, metric, day or None)

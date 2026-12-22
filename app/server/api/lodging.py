"""P3 房源、住宿意愿、指定合住、自动分配与人工调整接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..core import settings
from ..domain import lodging_allocation as alloc
from ..domain import lodging_prefs as prefs
from ..domain import lodging_rooms as rooms
from .deps import audit, body, ctx

router = APIRouter(prefix="/api", tags=["lodging"])


@router.get("/conferences/{conference_id}/room-types")
def room_types(conference_id: str, c=Depends(ctx)):
    return {"items": rooms.list_room_types(c["conn"], conference_id)}


@router.post("/conferences/{conference_id}/room-types")
async def create_room_type(conference_id: str, request: Request, c=Depends(ctx)):
    return rooms.create_room_type(c["conn"], conference_id, body(await request.json()),
                                  device_id=c["device_id"], operator=c["operator"])


@router.patch("/room-types/{room_type_id}")
async def update_room_type(room_type_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return rooms.update_room_type(c["conn"], room_type_id, payload, device_id=c["device_id"],
                                  operator=c["operator"], audit=audit(payload))


@router.delete("/room-types/{room_type_id}")
async def delete_room_type(room_type_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return rooms.update_room_type(c["conn"], room_type_id, {"is_active": False}, device_id=c["device_id"],
                                  operator=c["operator"], audit=audit(payload))


@router.get("/conferences/{conference_id}/rooms")
def room_list(conference_id: str, room_type_id: str = "", c=Depends(ctx)):
    return {"items": rooms.list_rooms(c["conn"], conference_id, room_type_id or None)}


@router.post("/conferences/{conference_id}/rooms")
async def create_room(conference_id: str, request: Request, c=Depends(ctx)):
    return rooms.create_room(c["conn"], conference_id, body(await request.json()),
                             device_id=c["device_id"], operator=c["operator"])


@router.patch("/rooms/{room_id}")
async def update_room(room_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return rooms.update_room(c["conn"], room_id, payload, device_id=c["device_id"], operator=c["operator"],
                             audit=audit(payload))


@router.get("/conferences/{conference_id}/lodging/stats")
def lodging_stats(conference_id: str, day: str = "", c=Depends(ctx)):
    return rooms.stats(c["conn"], conference_id, day or None)


@router.get("/conferences/{conference_id}/lodging/preferences")
def preference_list(conference_id: str, c=Depends(ctx)):
    return {"items": prefs.list_prefs(c["conn"], conference_id)}


@router.get("/participants/{participant_id}/lodging-preference")
def preference_get(participant_id: str, c=Depends(ctx)):
    return {"preference": prefs.get_pref(c["conn"], participant_id)}


@router.put("/participants/{participant_id}/lodging-preference")
async def preference_set(participant_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    existing = prefs.get_pref(c["conn"], participant_id)
    a = audit(payload) if existing else {}
    return prefs.set_pref(c["conn"], participant_id, payload, device_id=c["device_id"],
                          operator=c["operator"], audit=a)


@router.post("/lodging/preferences/batch")
async def preference_batch(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return prefs.batch_set(c["conn"], payload.get("ids") or [], payload.get("changes") or {},
                           device_id=c["device_id"], operator=c["operator"], audit=audit(payload))


@router.get("/conferences/{conference_id}/roommate-requests")
def roommate_list(conference_id: str, c=Depends(ctx)):
    return {"items": prefs.roommates(c["conn"], conference_id)}


@router.post("/conferences/{conference_id}/roommate-requests")
async def roommate_create(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return prefs.create_roommate(c["conn"], conference_id, payload.get("requester_id"),
                                 target_id=payload.get("target_id"), target_name=payload.get("target_name"),
                                 note=payload.get("note"), device_id=c["device_id"], operator=c["operator"])


@router.post("/roommate-requests/{request_id}/status")
async def roommate_status(request_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return prefs.update_roommate(c["conn"], request_id, payload.get("status"), device_id=c["device_id"],
                                 operator=c["operator"], audit=audit(payload), allow_change=payload.get("allow_change"))


@router.post("/conferences/{conference_id}/lodging/allocation/preview")
async def allocation_preview(conference_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return alloc.preview(c["conn"], c["paths"], conference_id, scope=payload.get("scope") or "all",
                         selected=payload.get("selected") or [], params=payload.get("params") or {},
                         device_id=c["device_id"], operator=c["operator"])


@router.get("/conferences/{conference_id}/lodging/allocation/runs")
def allocation_runs(conference_id: str, c=Depends(ctx)):
    return {"items": alloc.list_runs(c["conn"], conference_id)}


@router.get("/lodging/allocation/runs/{run_id}")
def allocation_run(run_id: str, c=Depends(ctx)):
    return alloc.get_run(c["conn"], run_id)


@router.post("/lodging/allocation/runs/{run_id}/apply")
async def allocation_apply(run_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return alloc.apply_run(c["conn"], c["paths"], run_id, device_id=c["device_id"],
                           operator=c["operator"], audit=audit(payload))


@router.get("/conferences/{conference_id}/lodging/assignments")
def assignment_list(conference_id: str, c=Depends(ctx)):
    return {"items": alloc._active(c["conn"], conference_id)}


@router.post("/participants/{participant_id}/lodging/assign")
async def manual_assign(participant_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return alloc.assign(c["conn"], payload.get("conference_id"), participant_id, payload.get("room_id"),
                        mode=payload.get("mode"), locked=bool(payload.get("locked")),
                        stay_start=payload.get("stay_start"), stay_end=payload.get("stay_end"),
                        device_id=c["device_id"], operator=c["operator"], audit=audit(payload))


@router.post("/participants/{participant_id}/lodging/unassign")
async def manual_unassign(participant_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return alloc.unassign(c["conn"], payload.get("conference_id"), participant_id, device_id=c["device_id"],
                          operator=c["operator"], audit=audit(payload))


@router.post("/lodging/swap")
async def manual_swap(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return alloc.swap(c["conn"], payload.get("conference_id"), payload.get("a"), payload.get("b"),
                      device_id=c["device_id"], operator=c["operator"], audit=audit(payload))


@router.post("/participants/{participant_id}/lodging/mode")
async def manual_mode(participant_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return alloc.set_mode(c["conn"], payload.get("conference_id"), participant_id, payload.get("mode"),
                          device_id=c["device_id"], operator=c["operator"], audit=audit(payload))


@router.post("/participants/{participant_id}/lodging/lock")
async def manual_lock(participant_id: str, request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    return alloc.lock(c["conn"], payload.get("conference_id"), participant_id, bool(payload.get("locked", True)),
                      device_id=c["device_id"], operator=c["operator"], audit=audit(payload))


@router.get("/participants/{participant_id}/lodging/explain")
def lodging_explain(participant_id: str, c=Depends(ctx)):
    return alloc.explain(c["conn"], participant_id)


@router.get("/lodging/priority-rules")
def priority_rules(c=Depends(ctx)):
    rules = settings.get(c["conn"], "lodging_priority") or alloc.DEFAULT_PRIORITY
    return {"rules": rules, "fields": _priority_fields(c["conn"])}


@router.put("/lodging/priority-rules")
async def priority_rules_set(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    rules = payload.get("rules")
    if not isinstance(rules, list):
        raise ValueError("优先级规则必须是数组")
    event = settings.set_value(c["conn"], "lodging_priority", rules, device_id=c["device_id"],
                               operator=c["operator"], description="更新人员住宿优先级规则")
    return {"rules": rules, "event": event}


@router.get("/lodging/layer-order")
def layer_order(c=Depends(ctx)):
    order = settings.get(c["conn"], "lodging_lower_order") or ["priority", "social"]
    return {"order": order, "options": [{"key": "priority", "label": "人员等级/优先顺序"},
                                        {"key": "social", "label": "同单位、同省份、年龄相近"}]}


@router.put("/lodging/layer-order")
async def layer_order_set(request: Request, c=Depends(ctx)):
    payload = body(await request.json())
    order = payload.get("order")
    if not isinstance(order, list) or set(order) != {"priority", "social"}:
        raise ValueError("下层优化顺序必须同时包含“人员等级”和“合住偏好”两个层")
    event = settings.set_value(c["conn"], "lodging_lower_order", order, device_id=c["device_id"],
                               operator=c["operator"], description="更新住宿下层优化顺序")
    return {"order": order, "event": event}


def _priority_fields(conn):
    builtin = [{"key": "position", "label": "职务"}, {"key": "title", "label": "职称"},
               {"key": "level", "label": "职级"}, {"key": "age", "label": "年龄"}]
    custom = [{"key": f"custom:{r['field_id']}", "label": r["label"]}
              for r in conn.execute("SELECT field_id,label FROM field_def WHERE scope='participant' AND is_active=1").fetchall()]
    return builtin + custom

"""P5 统一报表中心：16 个预设报表、自定义模板、统一字段目录与多表一致性检查。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from ..core.ids import uuid7
from ..db import now_iso, transaction
from . import reporting
from .snapshot import Snapshot

PRESETS = {
    "participant_all": "参会人员总表",
    "participant_province": "按省份分类人员表",
    "key_reception": "嘉宾及重点接待人员表",
    "lodging_master": "住宿安排总表",
    "lodging_satisfied": "满足原意愿人员表",
    "lodging_coordinate": "需要协调人员表",
    "lodging_self": "自行住宿人员表",
    "lodging_shared": "合住人员表",
    "checkin_list": "签到人员表",
    "stay_list": "实际入住人员表",
    "room_inventory": "房源库存及释放统计表",
    "discrepancy_list": "待核实差异表",
    "task_list": "工作任务表",
    "change_log": "动态变更记录表",
    "expert_db": "永久专家数据库",
    "org_db": "永久单位数据库",
}

PRESET_CLASSIFICATION = {
    "participant_all": "mutually_exclusive",
    "participant_province": "mutually_exclusive",
    "key_reception": "mutually_exclusive",
    "lodging_master": "mutually_exclusive",
    "lodging_satisfied": "mutually_exclusive",
    "lodging_coordinate": "mutually_exclusive",
    "lodging_self": "mutually_exclusive",
    "lodging_shared": "dimension_overlap",
    "checkin_list": "dimension_overlap",
    "stay_list": "dimension_overlap",
    "room_inventory": "room_dimension",
    "discrepancy_list": "dimension_overlap",
    "task_list": "dimension_overlap",
    "change_log": "dimension_overlap",
    "expert_db": "reference",
    "org_db": "reference",
}

DISCREPANCY_LABELS = {
    "checked_in_no_stay": "已签到但无入住记录",
    "stay_no_checkin": "入住但未签到",
    "checked_in_external": "已签到但确认外住",
    "not_checked_in_no_stay": "未签到且无入住",
    "declined_but_occupied": "确认不来但仍占房",
    "declined_but_stay": "确认不来但酒店仍有入住",
    "room_type_mismatch": "实际房型与安排不一致",
    "room_no_mismatch": "实际房号与安排不一致",
    "roommate_mismatch": "合住人不一致",
    "unregistered_guest": "酒店入住表存在未登记人员",
    "capacity_exceeded": "房间容量异常",
    "date_mismatch": "入住日期不一致",
    "self_not_released": "放弃住宿但未核实释放",
}

TASK_STATUS = {"pending": "待处理", "doing": "处理中", "done": "已完成", "cancelled": "已取消",
               "blocked": "受阻"}
PRIORITY = {"low": "低", "normal": "普通", "high": "高", "urgent": "紧急"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _date(value) -> str:
    return str(value or "")[:10]


def _label(snap: Snapshot, dimension: str, code: str) -> str:
    if not code:
        return ""
    rows = [s for s in snap.status_defs if s.get("dimension") == dimension and s.get("code") == code
            and s.get("is_active", 1)]
    conf = [s for s in rows if s.get("conference_id") == snap.conference_id]
    if conf:
        return conf[0].get("label") or code
    glob = [s for s in rows if not s.get("conference_id")]
    return (glob[0].get("label") if glob else None) or code


def _status_meta(snap: Snapshot) -> dict:
    return {(s.get("dimension"), s.get("code")): s for s in snap.status_defs
            if s.get("is_active", 1)}


def field_catalog(snap: Snapshot) -> list[dict]:
    """导出可选字段：标准字段 + 用户自定义字段。"""
    fields = [
        ("seq", "序号", "number", 6), ("name", "姓名", "text", 10), ("gender", "性别", "text", 6),
        ("org", "单位", "text", 24), ("dept", "部门", "text", 16), ("province", "省份", "text", 9),
        ("position", "职务", "text", 14), ("title", "职称", "text", 12), ("level", "职级", "text", 10),
        ("age", "年龄", "number", 6), ("phone", "手机号", "phone", 14), ("email", "邮箱", "text", 20),
        ("note", "备注", "text", 20),
        ("attendance", "参会状态", "text", 10), ("contact", "联系状态", "text", 10),
        ("checkin", "签到状态", "text", 10), ("lodging_status", "住宿状态", "text", 10),
        ("needs_lodging", "是否需要住宿", "text", 9), ("single_pref", "单住意愿", "text", 10),
        ("accept_share", "接受合住", "text", 8), ("priorities", "房型优先", "text", 22),
        ("rejects", "拒绝房型", "text", 16), ("preferred_roommates", "指定合住", "text", 16),
        ("special_needs", "特殊需求", "text", 16),
        ("hotel", "酒店", "text", 12), ("building", "楼栋", "text", 8), ("room_no", "房号", "text", 8),
        ("room_type", "房型", "text", 12), ("occupancy", "入住方式", "text", 8),
        ("bed_no", "床位", "number", 6), ("stay_start", "入住日期", "date", 11),
        ("stay_end", "退房日期", "date", 11), ("roommates", "同住人员", "text", 16),
        ("locked", "是否锁定", "text", 8),
        ("actual_hotel", "实际酒店", "text", 12), ("actual_room", "实际房号", "text", 8),
        ("actual_room_type", "实际房型", "text", 12), ("actual_checkin", "实际入住时间", "date", 12),
        ("verify_status", "入住核实", "text", 10),
        ("classification", "住宿分类", "status", 9), ("classify_reason", "分类说明", "text", 26),
    ]
    items = [{"key": k, "label": l, "type": t, "width": w, "custom": False} for k, l, t, w in fields]
    for fd in sorted(snap.field_defs, key=lambda x: (x.get("order_index", 0), x.get("label", ""))):
        if fd.get("visible") == 0:
            continue
        items.append({"key": "cf:" + fd["field_id"], "label": fd["label"],
                      "type": "number" if fd.get("data_type") == "number" else "text",
                      "width": 12, "custom": True})
    return items


def _person_context(snap: Snapshot, p: dict, seq_index: int) -> dict:
    pid = p.get("participant_id")
    pref = snap.pref_of(pid) or {}
    current = reporting._pref_current(pref) if pref else {}
    assignment = snap.assignment_of(pid) or {}
    room = snap.room_of(assignment.get("room_id")) or {}
    rt = snap.room_type_of(room.get("room_type_id")) or {}
    mates = reporting.assignment_roommates(snap, assignment) if assignment else []
    mate_names = []
    for a in mates:
        other = next((x for x in snap.participants if x.get("participant_id") == a.get("participant_id")), {})
        mate_names.append(other.get("name") or a.get("participant_id"))
    stays = [s for s in snap.active_stays() if s.get("participant_id") == pid]
    stay = stays[0] if stays else {}
    checkin = next((c for c in snap.active_checkins() if c.get("participant_id") == pid), {})
    cls = reporting.classify_lodging(snap, p)
    priorities = current.get("priorities") or []
    priority_text = "；".join(
        f"{(snap.room_type_of(i.get('room_type_id')) or {}).get('name') or i.get('room_type_id')}"
        f"（{'单住' if i.get('occupancy') == 'single' else '合住'}）"
        for i in priorities if isinstance(i, dict))
    rejects = current.get("rejects") or []
    reject_text = "；".join((snap.room_type_of(i.get('room_type_id')) or {}).get("name") or str(i.get("room_type_id"))
                            for i in rejects if isinstance(i, dict))
    preferred = current.get("preferred_roommates") or []
    preferred_text = "；".join((i.get("name") if isinstance(i, dict) else str(i)) for i in preferred)
    return {
        "seq": seq_index, "name": p.get("name"), "gender": p.get("gender"),
        "org": p.get("org_name_snapshot") or (next((o.get("standard_name") for o in snap.orgs
                                                      if o.get("org_id") == p.get("org_id")), "")),
        "dept": p.get("dept_name_snapshot"), "province": p.get("province"), "position": p.get("position"),
        "title": p.get("title"), "level": p.get("level"), "age": p.get("age"), "phone": p.get("phone"),
        "email": p.get("email"), "note": p.get("note"),
        "attendance": _label(snap, "attendance", p.get("attendance_status")),
        "contact": _label(snap, "contact", p.get("contact_status")),
        "checkin": _label(snap, "checkin", p.get("checkin_status")),
        "lodging_status": _label(snap, "lodging", p.get("lodging_status")),
        "needs_lodging": "是" if current.get("needs_lodging", True) else "否",
        "single_pref": {"must_single": "必须单住", "prefer_single": "倾向单住",
                        "no_preference": "无单住要求"}.get(current.get("single_preference"), ""),
        "accept_share": "是" if current.get("accept_share", True) else "否",
        "priorities": priority_text, "rejects": reject_text, "preferred_roommates": preferred_text,
        "special_needs": current.get("special_needs"),
        "hotel": room.get("hotel"), "building": room.get("building"), "room_no": room.get("room_no"),
        "room_type": rt.get("name"), "bed_no": assignment.get("bed_no"),
        "occupancy": {"exclusive": "单住", "single": "单住", "shared": "合住",
                      "shareable": "可合住"}.get(assignment.get("occupancy_mode"), ""),
        "stay_start": _date(assignment.get("stay_start")), "stay_end": _date(assignment.get("stay_end")),
        "roommates": "、".join(mate_names), "locked": "是" if assignment.get("locked") else "否",
        "actual_hotel": stay.get("hotel"), "actual_room": stay.get("room_no"),
        "actual_room_type": stay.get("physical_room_type"), "actual_checkin": _date(stay.get("checkin_at")),
        "verify_status": {"pending": "待核实", "verified": "已核实", "rejected": "已排除"}.get(
            stay.get("verify_status"), ""),
        "classification": cls["label"], "classify_reason": "；".join(cls.get("reasons") or []) or "—",
        "_status": cls["status"], "_code": cls["code"], "_raw": p,
    }


def _add_custom(row: dict, snap: Snapshot, p: dict) -> None:
    values = snap.custom_values.get(p.get("participant_id"), {})
    for fd in snap.field_defs:
        row["cf:" + fd["field_id"]] = values.get(fd["field_id"], "")
        opt = {o.get("code"): o.get("label") for o in _options(fd)}
        if row["cf:" + fd["field_id"]] in opt:
            row["cf:" + fd["field_id"]] = opt[row["cf:" + fd["field_id"]]]


def _options(fd: dict) -> list[dict]:
    try:
        raw = fd.get("options_json")
        return json.loads(raw) if raw else []
    except Exception:  # noqa: BLE001
        return []


def _columns(keys: list[str], catalog: dict, labels: dict | None = None) -> list[dict]:
    cols = []
    for key in keys:
        meta = catalog.get(key)
        if not meta:
            continue
        cols.append({**meta, "label": (labels or {}).get(key) or meta["label"]})
    return cols


def _table(code: str, title: str, columns: list[dict], rows: list[dict], *, classification: str | None = None,
           member_ids: list[str] | None = None, sections=None, totals=None, meta=None) -> dict:
    return {"code": code, "title": title, "columns": columns, "rows": rows,
            "sections": sections or [], "totals": totals or {},
            "classification": classification or PRESET_CLASSIFICATION.get(code, "dimension_overlap"),
            "member_ids": member_ids or [], "meta": meta or {}}


def _participant_rows(snap: Snapshot, people: list[dict], include_extra: bool = True) -> tuple[list[dict], list[dict]]:
    catalog = {c["key"]: c for c in field_catalog(snap)}
    keys = ["seq", "name", "gender", "org", "dept", "province", "position", "title", "level", "age", "phone",
            "email", "attendance", "contact", "checkin", "lodging_status", "needs_lodging", "single_pref", "accept_share",
            "priorities", "rejects", "preferred_roommates", "special_needs", "hotel", "building", "room_no",
            "room_type", "occupancy", "roommates", "locked", "actual_hotel", "actual_room", "actual_room_type",
            "verify_status", "classification", "classify_reason"]
    rows = []
    for i, p in enumerate(people, start=1):
        row = _person_context(snap, p, i)
        _add_custom(row, snap, p)
        rows.append(row)
    return rows, _columns(keys, catalog)


def build_preset(snap: Snapshot, code: str, options: dict | None = None) -> dict:
    options = options or {}
    if code not in PRESETS:
        raise ValueError("报表模板不存在：" + str(code))
    people = sorted(snap.active_participants(), key=lambda p: (p.get("province") or "", p.get("org_name_snapshot") or "", p.get("name") or ""))
    catalog = {c["key"]: c for c in field_catalog(snap)}

    if code == "participant_all":
        rows, cols = _participant_rows(snap, people)
        return _table(code, PRESETS[code], cols, rows, member_ids=[p.get("participant_id") for p in people],
                      totals={"人员合计": len(people)}, meta={"count": len(people)})

    if code == "participant_province":
        rows, cols = _participant_rows(snap, people)
        sections = []
        for prov in sorted({p.get("province") or "未填写" for p in people}):
            sub = [r for r in rows if (r.get("province") or "未填写") == prov]
            sections.append({"title": f"{prov}（{len(sub)} 人）", "count": len(sub), "rows": sub})
        return _table(code, PRESETS[code], cols, rows, member_ids=[p.get("participant_id") for p in people],
                      sections=sections, totals={"省份数": len(sections), "人员合计": len(people)})

    if code == "key_reception":
        keywords = options.get("keywords") or ["嘉宾", "重要", "特邀", "VIP", "校长", "书记", "院长", "主任",
                                               "部长", "司长", "理事长", "会长", "秘书长", "教授", "研究员"]
        picked = []
        for p in people:
            text = " ".join(str(p.get(k) or "") for k in ("level", "position", "title", "note"))
            if any(k in text for k in keywords):
                picked.append(p)
        rows, cols = _participant_rows(snap, picked)
        for row in rows:
            p = row["_raw"]
            row["reception_type"] = p.get("level") or ("职务重点" if any(k in str(p.get("position") or "") for k in keywords)
                                                       else "职称重点")
        cols = cols + [{"key": "reception_type", "label": "接待类别", "type": "text", "width": 10}]
        return _table(code, PRESETS[code], cols, rows, member_ids=[p.get("participant_id") for p in picked],
                      totals={"重点接待人数": len(picked)})

    if code in ("lodging_master", "lodging_satisfied", "lodging_coordinate", "lodging_self"):
        sets = reporting.build_classification_sets(snap)
        if code == "lodging_master":
            # 总表覆盖全部有效参会人员，自行住宿也作为一类，保证与互斥子表并集一致
            picked = list(snap.active_participants())
        elif code == "lodging_satisfied":
            picked = [p for p, _ in sets["satisfied"]]
        elif code == "lodging_coordinate":
            picked = [p for p, _ in sets["coordinate"]]
        else:
            picked = [p for p, _ in sets["self"]]
        rows, cols = _participant_rows(snap, picked)
        for row in rows:
            c = reporting.classify_lodging(snap, row["_raw"])
            row["_status"] = c["status"]
            row["classification"] = c["label"]
            row["classify_reason"] = "；".join(c.get("reasons") or []) or ("已满足原意愿" if c["code"] == "satisfied"
                                                                         else "自行安排住宿")
        title = PRESETS[code]
        if code == "lodging_master":
            title += f"（{len(picked)} 人）"
        return _table(code, title, cols, rows, member_ids=[p.get("participant_id") for p in picked],
                      totals={"人员合计": len(picked)}, meta={"classification_counts": {
                          "satisfied": len(sets["satisfied"]), "coordinate": len(sets["coordinate"]),
                          "self": len(sets["self"]), "conflict": len(sets["conflict"])}})

    if code == "lodging_shared":
        pairs = reporting.shared_pairs(snap)
        rows = []
        for idx, pair in enumerate(pairs, start=1):
            a = next((x for x in snap.participants if x.get("participant_id") == pair["a_id"]), {})
            b = next((x for x in snap.participants if x.get("participant_id") == pair["b_id"]), {})
            for me, other in ((a, b), (b, a)):
                rows.append({"pair": idx, "hotel": pair["hotel"], "building": pair["building"],
                             "room_no": pair["room_no"], "room_type": pair["room_type"], "name": me.get("name"),
                             "org": me.get("org_name_snapshot"), "province": me.get("province"),
                             "phone": me.get("phone"), "roommate": other.get("name"),
                             "relation": f"第 {idx} 组合住：与{other.get('name')}同住（{pair['room_no']}）",
                             "stay_start": _date(pair["a_start"]), "stay_end": _date(pair["a_end"]),
                             "_me": me.get("participant_id"), "_mate": other.get("participant_id")})
        cols = [
            {"key": "pair", "label": "合住组", "type": "number", "width": 7},
            {"key": "hotel", "label": "酒店", "type": "text", "width": 12},
            {"key": "building", "label": "楼栋", "type": "text", "width": 7},
            {"key": "room_no", "label": "房号", "type": "text", "width": 8},
            {"key": "room_type", "label": "房型", "type": "text", "width": 12},
            {"key": "name", "label": "姓名", "type": "text", "width": 10},
            {"key": "org", "label": "单位", "type": "text", "width": 24},
            {"key": "province", "label": "省份", "type": "text", "width": 9},
            {"key": "phone", "label": "手机号", "type": "phone", "width": 14},
            {"key": "roommate", "label": "同住人", "type": "text", "width": 10},
            {"key": "relation", "label": "同住关系", "type": "text", "width": 26},
            {"key": "stay_start", "label": "入住日期", "type": "date", "width": 11},
            {"key": "stay_end", "label": "退房日期", "type": "date", "width": 11},
        ]
        return _table(code, PRESETS[code], cols, rows, member_ids=list({p["a_id"] for p in pairs} | {p["b_id"] for p in pairs}),
                      totals={"合住组数": len(pairs), "涉及人数": len({p["a_id"] for p in pairs} | {p["b_id"] for p in pairs})},
                      meta={"pairs": len(pairs)})

    if code == "checkin_list":
        records = sorted(snap.active_checkins(), key=lambda c: c.get("checkin_at") or "")
        rows = []
        for i, c in enumerate(records, start=1):
            p = next((x for x in snap.participants if x.get("participant_id") == c.get("participant_id")), {})
            rows.append({"seq": i, "name": p.get("name"), "org": p.get("org_name_snapshot"),
                         "province": p.get("province"), "phone": p.get("phone"),
                         "checkin_at": c.get("checkin_at"), "method": {"manual": "手工", "batch": "批量",
                                                                       "import": "导入"}.get(c.get("method"), c.get("method")),
                         "source": c.get("source"), "operator": c.get("operator"),
                         "attendance": _label(snap, "attendance", p.get("attendance_status")),
                         "lodging_status": _label(snap, "lodging", p.get("lodging_status"))})
        cols = [
            {"key": "seq", "label": "序号", "type": "number", "width": 6},
            {"key": "name", "label": "姓名", "type": "text", "width": 10},
            {"key": "org", "label": "单位", "type": "text", "width": 24},
            {"key": "province", "label": "省份", "type": "text", "width": 9},
            {"key": "phone", "label": "手机号", "type": "phone", "width": 14},
            {"key": "checkin_at", "label": "签到时间", "type": "date", "width": 20},
            {"key": "method", "label": "签到方式", "type": "text", "width": 10},
            {"key": "source", "label": "来源", "type": "text", "width": 12},
            {"key": "operator", "label": "操作人", "type": "text", "width": 10},
            {"key": "attendance", "label": "参会状态", "type": "text", "width": 10},
            {"key": "lodging_status", "label": "住宿状态", "type": "text", "width": 10},
        ]
        return _table(code, PRESETS[code], cols, rows, member_ids=list({c.get("participant_id") for c in records}),
                      totals={"签到人数": len(records)})

    if code == "stay_list":
        records = sorted(snap.active_stays(), key=lambda s: (s.get("hotel") or "", s.get("room_no") or ""))
        rows = []
        for i, s in enumerate(records, start=1):
            p = next((x for x in snap.participants if x.get("participant_id") == s.get("participant_id")), {})
            rows.append({"seq": i, "guest": s.get("guest_name_raw"), "name": p.get("name"),
                         "org": p.get("org_name_snapshot"), "hotel": s.get("hotel"),
                         "building": s.get("building"), "room_no": s.get("room_no"),
                         "room_type": s.get("physical_room_type"), "capacity": s.get("physical_capacity"),
                         "stay_start": _date(s.get("stay_start")), "stay_end": _date(s.get("stay_end")),
                         "checkin_at": s.get("checkin_at"), "share_mode": {"single": "单住", "shared": "合住",
                                                                          "unknown": "未知"}.get(s.get("share_mode"), s.get("share_mode")),
                         "roommates": s.get("roommates_text"),
                         "verify": {"pending": "待核实", "verified": "已核实", "rejected": "已排除"}.get(s.get("verify_status")),
                         "source": s.get("source")})
        cols = [
            {"key": "seq", "label": "序号", "type": "number", "width": 6},
            {"key": "guest", "label": "酒店登记姓名", "type": "text", "width": 12},
            {"key": "name", "label": "匹配人员", "type": "text", "width": 10},
            {"key": "org", "label": "单位", "type": "text", "width": 22},
            {"key": "hotel", "label": "酒店", "type": "text", "width": 14},
            {"key": "building", "label": "楼栋", "type": "text", "width": 7},
            {"key": "room_no", "label": "房号", "type": "text", "width": 8},
            {"key": "room_type", "label": "实际房型", "type": "text", "width": 12},
            {"key": "capacity", "label": "容量", "type": "number", "width": 6},
            {"key": "stay_start", "label": "入住日期", "type": "date", "width": 11},
            {"key": "stay_end", "label": "退房日期", "type": "date", "width": 11},
            {"key": "checkin_at", "label": "入住时间", "type": "date", "width": 18},
            {"key": "share_mode", "label": "合住方式", "type": "text", "width": 8},
            {"key": "roommates", "label": "合住人", "type": "text", "width": 18},
            {"key": "verify", "label": "核实状态", "type": "text", "width": 9},
            {"key": "source", "label": "来源", "type": "text", "width": 14},
        ]
        return _table(code, PRESETS[code], cols, rows, member_ids=list({s.get("participant_id") for s in records if s.get("participant_id")}),
                      totals={"入住记录": len(records)})

    if code == "room_inventory":
        summary = reporting.room_type_summary(snap, options.get("day"))
        summary = sorted(summary, key=lambda r: (r.get("hotel") or "", r.get("room_type_order", 100),
                                                 r.get("room_type") or ""))
        rows = summary
        totals = {k: sum(int(r.get(k) or 0) for r in rows) for k in
                  ("rooms", "beds", "planned_rooms", "actual_rooms", "locked_rooms", "reserved_rooms",
                   "vacant_rooms", "unavailable_rooms", "released_rooms", "planned_beds", "actual_beds",
                   "free_beds", "releasable_beds", "must_retain_rooms")}
        totals["房型数"] = len(rows)
        cols = [
            {"key": "hotel", "label": "酒店", "type": "text", "width": 12},
            {"key": "room_type", "label": "房型", "type": "text", "width": 14},
            {"key": "rooms", "label": "房间数", "type": "number", "width": 8},
            {"key": "beds", "label": "床位数", "type": "number", "width": 8},
            {"key": "planned_rooms", "label": "计划占用房", "type": "number", "width": 10},
            {"key": "actual_rooms", "label": "实际占用房", "type": "number", "width": 10},
            {"key": "locked_rooms", "label": "锁定房", "type": "number", "width": 8},
            {"key": "reserved_rooms", "label": "预留房", "type": "number", "width": 8},
            {"key": "vacant_rooms", "label": "空闲房", "type": "number", "width": 8},
            {"key": "unavailable_rooms", "label": "不可用房", "type": "number", "width": 9},
            {"key": "released_rooms", "label": "已释放整间", "type": "number", "width": 10},
            {"key": "planned_beds", "label": "计划床位", "type": "number", "width": 9},
            {"key": "actual_beds", "label": "实际床位", "type": "number", "width": 9},
            {"key": "free_beds", "label": "空闲床位", "type": "number", "width": 9},
            {"key": "releasable_beds", "label": "可释放床位", "type": "number", "width": 10},
            {"key": "must_retain_rooms", "label": "必须保留房", "type": "number", "width": 10},
        ]
        rows = [{**r, "day": r.get("day")} for r in summary]
        return _table(code, PRESETS[code], cols, rows, totals=totals,
                      meta={"day": rows[0]["day"] if rows else None,
                            "room_count": len(snap.rooms)})

    if code == "discrepancy_list":
        rows = []
        for i, d in enumerate(sorted(snap.open_discrepancies(), key=lambda x: x.get("detected_at") or ""), start=1):
            p = next((x for x in snap.participants if x.get("participant_id") == d.get("participant_id")), {})
            room = snap.room_of(d.get("room_id")) or {}
            detail = d.get("detail_json") or d.get("detail") or ""
            try:
                detail_obj = json.loads(detail) if isinstance(detail, str) else detail
            except Exception:  # noqa: BLE001
                detail_obj = detail
            detail_text = json.dumps(detail_obj, ensure_ascii=False) if isinstance(detail_obj, (dict, list)) else str(detail_obj)
            rows.append({"seq": i, "code": DISCREPANCY_LABELS.get(str(d.get("code") or "").lower(),
                                                                   d.get("code")),
                         "severity": {"error": "严重", "warning": "提示"}.get(d.get("severity"), d.get("severity")),
                         "name": p.get("name"), "room": f"{room.get('hotel') or ''} {room.get('room_no') or ''}".strip(),
                         "detail": detail_text, "detected_at": d.get("detected_at"),
                         "last_detected_at": d.get("last_detected_at"), "occurrence": d.get("occurrence_count"),
                         "status": "待核实"})
        cols = [
            {"key": "seq", "label": "序号", "type": "number", "width": 6},
            {"key": "code", "label": "差异类型", "type": "text", "width": 20},
            {"key": "severity", "label": "级别", "type": "text", "width": 7},
            {"key": "name", "label": "涉及人员", "type": "text", "width": 10},
            {"key": "room", "label": "涉及房间", "type": "text", "width": 16},
            {"key": "detail", "label": "差异详情", "type": "text", "width": 40},
            {"key": "detected_at", "label": "首次发现", "type": "date", "width": 18},
            {"key": "last_detected_at", "label": "最近发现", "type": "date", "width": 18},
            {"key": "occurrence", "label": "出现次数", "type": "number", "width": 8},
            {"key": "status", "label": "状态", "type": "text", "width": 8},
        ]
        return _table(code, PRESETS[code], cols, rows,
                      member_ids=list({d.get("participant_id") for d in snap.open_discrepancies() if d.get("participant_id")}),
                      totals={"待核实差异": len(rows)})

    if code == "task_list":
        rows = []
        for i, t in enumerate(sorted(snap.tasks, key=lambda x: (x.get("created_at") or "")), start=1):
            p = next((x for x in snap.participants if x.get("participant_id") == t.get("related_participant_id")), {})
            room = snap.room_of(t.get("related_room_id")) or {}
            rows.append({"seq": i, "title": t.get("title"), "category": t.get("category"),
                         "source": t.get("source_type"), "name": p.get("name"),
                         "room": f"{room.get('hotel') or ''} {room.get('room_no') or ''}".strip(),
                         "org": t.get("related_org_name"), "priority": PRIORITY.get(t.get("priority"), t.get("priority")),
                         "status": TASK_STATUS.get(t.get("status"), t.get("status")), "assignee": t.get("assignee"),
                         "due_at": _date(t.get("due_at")), "created_at": t.get("created_at"),
                         "closed_at": t.get("closed_at"), "result": t.get("result"), "reason": t.get("reason")})
        cols = [
            {"key": "seq", "label": "序号", "type": "number", "width": 6},
            {"key": "title", "label": "任务名称", "type": "text", "width": 30},
            {"key": "category", "label": "类别", "type": "text", "width": 10},
            {"key": "source", "label": "来源", "type": "text", "width": 10},
            {"key": "name", "label": "关联人员", "type": "text", "width": 10},
            {"key": "room", "label": "关联房间", "type": "text", "width": 14},
            {"key": "org", "label": "关联单位", "type": "text", "width": 18},
            {"key": "priority", "label": "优先级", "type": "text", "width": 7},
            {"key": "status", "label": "状态", "type": "text", "width": 8},
            {"key": "assignee", "label": "负责人", "type": "text", "width": 10},
            {"key": "due_at", "label": "截止日期", "type": "date", "width": 11},
            {"key": "created_at", "label": "创建时间", "type": "date", "width": 18},
            {"key": "closed_at", "label": "完成时间", "type": "date", "width": 18},
            {"key": "result", "label": "处理结果", "type": "text", "width": 24},
            {"key": "reason", "label": "原因", "type": "text", "width": 24},
        ]
        return _table(code, PRESETS[code], cols, rows, totals={"任务合计": len(rows),
                                                               "待处理": sum(1 for t in snap.tasks if t.get("status") in ("pending", "doing", "blocked"))})

    if code == "change_log":
        rows = []
        for i, e in enumerate(snap.events, start=1):
            item_count = sum(1 for x in snap.event_items if x.get("event_id") == e.get("event_id"))
            rows.append({"seq": e.get("seq"), "time": e.get("recorded_at"), "type": e.get("event_type"),
                         "category": e.get("category"), "operator": e.get("operator"),
                         "description": e.get("description"), "items": item_count,
                         "reason": e.get("reason_text"), "requested_by": e.get("requested_by"),
                         "source": e.get("source_type")})
        cols = [
            {"key": "seq", "label": "事件序号", "type": "number", "width": 8},
            {"key": "time", "label": "记录时间", "type": "date", "width": 20},
            {"key": "type", "label": "事件类型", "type": "text", "width": 22},
            {"key": "category", "label": "分类", "type": "text", "width": 10},
            {"key": "operator", "label": "操作人", "type": "text", "width": 10},
            {"key": "description", "label": "具体说明", "type": "text", "width": 36},
            {"key": "items", "label": "变更字段数", "type": "number", "width": 9},
            {"key": "reason", "label": "原因", "type": "text", "width": 20},
            {"key": "requested_by", "label": "提出人", "type": "text", "width": 10},
            {"key": "source", "label": "来源", "type": "text", "width": 12},
        ]
        return _table(code, PRESETS[code], cols, rows, totals={"变更事件": len(rows)})

    if code == "expert_db":
        rows = []
        for i, e in enumerate(sorted([x for x in snap.experts if x.get("is_active", 1)], key=lambda x: x.get("name") or ""), start=1):
            org = next((o.get("standard_name") for o in snap.orgs if o.get("org_id") == e.get("org_id")), "")
            dept = next((d.get("name") for d in snap.depts if d.get("dept_id") == e.get("dept_id")), "")
            rows.append({"seq": i, "name": e.get("name"), "gender": e.get("gender"), "phone": e.get("phone"),
                         "org": org, "dept": dept, "province": e.get("province"), "position": e.get("position"),
                         "title": e.get("title"), "level": e.get("level"), "age": e.get("age"),
                         "status": "在库" if e.get("merged_into") in (None, "") else "已合并", "note": e.get("note")})
        cols = [
            {"key": "seq", "label": "序号", "type": "number", "width": 6},
            {"key": "name", "label": "姓名", "type": "text", "width": 10},
            {"key": "gender", "label": "性别", "type": "text", "width": 6},
            {"key": "phone", "label": "手机号", "type": "phone", "width": 14},
            {"key": "org", "label": "单位", "type": "text", "width": 26},
            {"key": "dept", "label": "部门", "type": "text", "width": 16},
            {"key": "province", "label": "省份", "type": "text", "width": 9},
            {"key": "position", "label": "职务", "type": "text", "width": 14},
            {"key": "title", "label": "职称", "type": "text", "width": 12},
            {"key": "level", "label": "职级", "type": "text", "width": 10},
            {"key": "age", "label": "年龄", "type": "number", "width": 6},
            {"key": "status", "label": "档案状态", "type": "text", "width": 9},
            {"key": "note", "label": "备注", "type": "text", "width": 20},
        ]
        return _table(code, PRESETS[code], cols, rows, totals={"专家档案": len(rows)})

    if code == "org_db":
        rows = []
        for i, o in enumerate(sorted(snap.orgs, key=lambda x: x.get("standard_name") or ""), start=1):
            rows.append({"seq": i, "name": o.get("standard_name"), "province": o.get("province"),
                         "city": o.get("city"), "org_type": o.get("org_type"), "contact": o.get("contact"),
                         "phone": o.get("phone"), "status": "在用" if o.get("is_active", 1) else "停用",
                         "note": o.get("note")})
        cols = [
            {"key": "seq", "label": "序号", "type": "number", "width": 6},
            {"key": "name", "label": "单位名称", "type": "text", "width": 30},
            {"key": "province", "label": "省份", "type": "text", "width": 9},
            {"key": "city", "label": "城市", "type": "text", "width": 10},
            {"key": "org_type", "label": "类型", "type": "text", "width": 10},
            {"key": "contact", "label": "联系人", "type": "text", "width": 10},
            {"key": "phone", "label": "联系电话", "type": "phone", "width": 14},
            {"key": "status", "label": "状态", "type": "text", "width": 7},
            {"key": "note", "label": "备注", "type": "text", "width": 22},
        ]
        return _table(code, PRESETS[code], cols, rows, totals={"单位档案": len(rows)})

    raise ValueError("报表模板尚未实现：" + code)


def apply_template(snap: Snapshot, template: dict) -> dict:
    """按自定义模板配置投影预设报表：字段、列顺序、列标题、排序、分类、筛选。"""
    config = template.get("config") or {}
    base_code = config.get("base_code") or template.get("base_code") or template.get("code")
    report = build_preset(snap, base_code, config.get("preset_options") or {})
    rows = report["rows"]
    filters = config.get("filters") or {}
    if filters.get("province"):
        rows = [r for r in rows if (r.get("province") or "") == filters["province"]]
    if filters.get("org"):
        rows = [r for r in rows if filters["org"] in (r.get("org") or "")]
    if filters.get("room_type"):
        rows = [r for r in rows if filters["room_type"] in (r.get("room_type") or "")]
    if filters.get("position"):
        rows = [r for r in rows if filters["position"] in (r.get("position") or "")]
    if filters.get("title"):
        rows = [r for r in rows if filters["title"] in (r.get("title") or "")]
    if filters.get("classification"):
        rows = [r for r in rows if filters["classification"] in (r.get("classification") or "")]
    if filters.get("attendance"):
        rows = [r for r in rows if filters["attendance"] in (r.get("attendance") or "")]
    if filters.get("keyword"):
        kw = filters["keyword"]
        rows = [r for r in rows if kw in json.dumps(r, ensure_ascii=False, default=str)]

    catalog = {c["key"]: c for c in field_catalog(snap)}
    base_columns = {c["key"]: c for c in report["columns"]}
    fields = config.get("fields") or [r["key"] for r in report["columns"]]
    labels = config.get("labels") or {}
    widths = config.get("widths") or {}
    cols = []
    for key in fields:
        meta = catalog.get(key) or base_columns.get(key)
        if not meta:
            continue
        col = {**meta, "label": labels.get(key) or meta["label"]}
        if key in widths:
            col["width"] = widths[key]
        cols.append(col)

    sort_spec = config.get("sort_by") or []
    for spec in reversed(sort_spec):
        key = spec.get("key")
        if not key:
            continue
        reverse = spec.get("direction") == "desc"
        rows = sorted(rows, key=lambda r: (r.get(key) in (None, ""), str(r.get(key) if r.get(key) is not None else "")),
                      reverse=reverse)

    group_by = config.get("group_by") or []
    sections = []
    if group_by:
        keys = group_by if isinstance(group_by, list) else [group_by]
        groups: dict[tuple, list] = {}
        for r in rows:
            groups.setdefault(tuple(r.get(k) or "未填写" for k in keys), []).append(r)
        for gvals, sub in groups.items():
            sections.append({"title": " / ".join(str(v) for v in gvals) + f"（{len(sub)} 人）",
                             "count": len(sub), "rows": sub, "values": {k: v for k, v in zip(keys, gvals)}})
    else:
        sections = report.get("sections") or []
        if sections:
            sections = [s for s in sections if s["rows"]]

    projected = [{k: r.get(k, "") for k in fields} | {"_status": r.get("_status", "")} for r in rows]
    sections = [{**s, "rows": [{k: r.get(k, "") for k in fields} | {"_status": r.get("_status", "")}
                               for r in s["rows"]]} for s in sections]
    title = config.get("title") or template.get("name") or report["title"]
    return {**report, "code": template.get("code") or report["code"], "title": title,
            "columns": cols, "rows": projected, "sections": sections,
            "meta": {**report.get("meta", {}), "template": template.get("name"),
                     "filters": filters, "group_by": group_by}}


class _Desc:
    def __init__(self, v):
        self.v = v


def list_templates(conn) -> list[dict]:
    rows = conn.execute("SELECT * FROM report_template WHERE is_active=1 ORDER BY is_preset DESC, category, name").fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["config"] = json.loads(item["config_json"]) if item.get("config_json") else {}
        item["is_preset"] = bool(item["is_preset"])
        out.append(item)
    return out


def get_template(conn, template_id: str) -> dict:
    row = conn.execute("SELECT * FROM report_template WHERE template_id=?", (template_id,)).fetchone()
    if not row:
        raise LookupError("报表模板不存在")
    item = dict(row)
    item["config"] = json.loads(item["config_json"]) if item.get("config_json") else {}
    item["is_preset"] = bool(item["is_preset"])
    return item


def save_template(conn, payload: dict, *, device_id, operator, template_id: str | None = None) -> dict:
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("模板名称不能为空")
    config = payload.get("config") or {}
    base_code = config.get("base_code") or payload.get("base_code") or "participant_all"
    if base_code not in PRESETS:
        raise ValueError("基础报表不存在")
    code = str(payload.get("code") or "").strip() or ("custom_" + uuid7())
    now = now_iso()
    with transaction(conn):
        if template_id:
            row = conn.execute("SELECT * FROM report_template WHERE template_id=?", (template_id,)).fetchone()
            if not row:
                raise LookupError("模板不存在")
            if row["is_preset"]:
                raise ValueError("预设模板不能直接修改，请复制后保存为自定义模板")
            conn.execute(
                "UPDATE report_template SET name=?, config_json=?, base_code=?, updated_at=? WHERE template_id=?",
                (name, json.dumps(config, ensure_ascii=False), base_code, now, template_id))
            saved_id = template_id
        else:
            existing = conn.execute("SELECT template_id FROM report_template WHERE code=?", (code,)).fetchone()
            if existing:
                raise ValueError("模板编码已存在")
            saved_id = uuid7()
            conn.execute(
                """INSERT INTO report_template (template_id, code, name, category, base_code, is_preset,
                   is_active, config_json, created_by, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (saved_id, code, name, "custom", base_code, 0, 1, json.dumps(config, ensure_ascii=False),
                 operator, now, now))
    return get_template(conn, saved_id)


def copy_template(conn, template_id: str, *, operator) -> dict:
    src = get_template(conn, template_id)
    name = src["name"] + "（副本）"
    config = {**src["config"]}
    new_code = "custom_" + uuid7()
    now = now_iso()
    tid = uuid7()
    with transaction(conn):
        conn.execute(
            """INSERT INTO report_template (template_id, code, name, category, base_code, is_preset,
               is_active, config_json, created_by, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (tid, new_code, name, "custom", src.get("base_code") or src["code"], 0, 1,
             json.dumps(config, ensure_ascii=False), operator, now, now))
    return get_template(conn, tid)


def delete_template(conn, template_id: str) -> None:
    row = conn.execute("SELECT * FROM report_template WHERE template_id=?", (template_id,)).fetchone()
    if not row:
        raise LookupError("模板不存在")
    if row["is_preset"]:
        raise ValueError("预设模板不能删除")
    with transaction(conn):
        conn.execute("UPDATE report_template SET is_active=0 WHERE template_id=?", (template_id,))


def build_for_template(conn, snap: Snapshot, template_id: str) -> dict:
    tpl = get_template(conn, template_id)
    if tpl["is_preset"] and tpl["code"] in PRESETS:
        config = tpl.get("config") or {}
        report = build_preset(snap, tpl["code"], config.get("preset_options") or {})
        report["template"] = {"template_id": tpl["template_id"], "name": tpl["name"], "is_preset": True}
        return report
    report = apply_template(snap, tpl)
    report["template"] = {"template_id": tpl["template_id"], "name": tpl["name"], "is_preset": False}
    return report


def validate_bundle(snap: Snapshot, tables: list[dict], *, room_summary: list[dict] | None = None) -> list[dict]:
    """多表一致性检查：人员遗漏、重复、分类重叠、合住关系、房源统计。"""
    problems: list[dict] = []
    by_code = {t["code"]: t for t in tables}
    master = by_code.get("lodging_master")
    subsets = [by_code.get(k) for k in ("lodging_satisfied", "lodging_coordinate", "lodging_self") if k in by_code]
    if master:
        master_ids = [str(x) for x in master.get("member_ids") or []]
        master_set = set(master_ids)
        if len(master_ids) != len(master_set):
            dups = sorted({x for x in master_ids if master_ids.count(x) > 1})
            problems.append({"level": "error", "code": "duplicate_person", "table": "lodging_master",
                             "message": "住宿安排总表存在重复人员", "ids": dups})
        union: set[str] = set()
        for sub in subsets:
            ids = [str(x) for x in sub.get("member_ids") or []]
            if len(ids) != len(set(ids)):
                problems.append({"level": "error", "code": "duplicate_person", "table": sub["code"],
                                 "message": "分类子表内存在重复人员", "ids": ids})
            overlap = union & set(ids)
            if overlap:
                problems.append({"level": "error", "code": "classification_overlap", "table": sub["code"],
                                 "message": "互斥分类子表人员重叠", "ids": sorted(overlap)})
            union |= set(ids)
        missing_total = master_set - union
        if missing_total:
            problems.append({"level": "error", "code": "person_missing", "table": "lodging_master",
                             "message": "互斥分类子表未覆盖总表人员", "ids": sorted(missing_total)})
        extra = union - master_set
        if extra:
            problems.append({"level": "error", "code": "person_not_in_master", "table": "lodging_master",
                             "message": "分类子表出现总表之外的人员", "ids": sorted(extra)})
    # 分类重叠（按人员分类字段）
    for code in ("lodging_master",):
        t = by_code.get(code)
        if t:
            seen: dict[str, int] = {}
            for row in t["rows"]:
                pid = (row.get("_raw") or {}).get("participant_id") if isinstance(row.get("_raw"), dict) else None
                if pid:
                    seen[pid] = seen.get(pid, 0) + 1
            dups = [k for k, v in seen.items() if v > 1]
            if dups:
                problems.append({"level": "error", "code": "duplicate_person", "table": code,
                                 "message": "总表同一人员出现多次", "ids": dups})
    # 房源统计
    if room_summary is not None:
        summary_rooms = sum(int(r.get("rooms") or 0) for r in room_summary)
        if summary_rooms != len(snap.rooms):
            problems.append({"level": "error", "code": "room_count_mismatch", "table": "room_inventory",
                             "message": f"房源统计房间数 {summary_rooms} 与数据库实际 {len(snap.rooms)} 不一致"})
        summary_beds = sum(int(r.get("beds") or 0) for r in room_summary)
        db_beds = sum(int(r.get("max_occupancy") or 0) for r in snap.rooms)
        if summary_beds != db_beds:
            problems.append({"level": "error", "code": "bed_count_mismatch", "table": "room_inventory",
                             "message": f"房源统计床位数 {summary_beds} 与数据库实际 {db_beds} 不一致"})
    # 合住关系
    shared = by_code.get("lodging_shared")
    if shared:
        expected = {(a["a_id"], a["b_id"]) for a in reporting.shared_pairs(snap)}
        expected |= {(b, a) for a, b in expected}
        seen = set()
        for row in shared["rows"]:
            me = row.get("_me") or ""
            mate = row.get("_mate") or ""
            if me and mate:
                seen.add((me, mate))
        if not expected and shared["rows"]:
            problems.append({"level": "error", "code": "shared_mismatch", "table": "lodging_shared",
                             "message": "数据库不存在合住关系，但合住表有记录"})
        elif expected and shared["rows"]:
            missing = sorted(expected - seen)
            extra = sorted(seen - expected)
            if missing:
                problems.append({"level": "error", "code": "shared_mismatch", "table": "lodging_shared",
                                 "message": f"合住表缺少 {len(missing)} 组数据库中的同住关系", "pairs": missing[:20]})
            if extra:
                problems.append({"level": "error", "code": "shared_mismatch", "table": "lodging_shared",
                                 "message": f"合住表出现 {len(extra)} 组数据库中不存在的同住关系", "pairs": extra[:20]})
    return problems

"""P3 住宿分配：CP-SAT 分层优化、预览/正式写入、人工调整与结果解释。"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import date, timedelta

from ortools.sat.python import cp_model

from ..config import AppPaths
from ..core.backups import create_restore_point
from ..core.events import current_state, register_applier, write_event
from ..core.ids import uuid7
from ..db import now_iso, transaction
from . import sync_conflicts

MAX_SOLVE_SECONDS = 6.0
DEFAULT_PRIORITY = [
    {"field": "position", "label": "职务", "order": []},
    {"field": "title", "label": "职称", "order": []},
    {"field": "level", "label": "职级", "order": []},
    {"field": "age", "label": "年龄", "order": []},
]


def _sync_ctx():
    """当前同步写入上下文；普通本机写入返回 None。延迟导入避免循环依赖。"""
    try:
        from .sync_import import CURRENT_SYNC_OBJECT
        return CURRENT_SYNC_OBJECT.get()
    except Exception:  # noqa: BLE001
        return None


def _local_assignment_is_newer(conn, assignment_id, ctx) -> bool:
    """判断本机现有安排是否晚于导入事件，或属于不可被旧包改写的状态。

    规则：已锁定、已入住、存在有效实际入住，一律视为不可被旧计划取消；
    同一来源实例按来源序号比较，不同实例按业务发生时间比较（无法判定时按“较新”处理）。
    """
    row = conn.execute(
        """SELECT a.status, a.locked, a.participant_id, p.checkin_status
           FROM lodging_assignment a JOIN participant p ON p.participant_id=a.participant_id
           WHERE a.assignment_id=?""",
        (assignment_id,)).fetchone()
    if not row:
        return False
    if int(row["locked"] or 0) or row["status"] == "checked_in" or row["checkin_status"] == "checked_in":
        return True
    if conn.execute("SELECT 1 FROM stay_record WHERE participant_id=? AND status='active' LIMIT 1",
                    (row["participant_id"],)).fetchone():
        return True
    version = conn.execute(
        """SELECT origin_event_id FROM obj_version WHERE obj_type='lodging_assignment' AND obj_id=?
           ORDER BY valid_from_seq DESC LIMIT 1""", (assignment_id,)).fetchone()
    if not version or not version["origin_event_id"]:
        return False
    local_event = conn.execute(
        """SELECT origin_device, origin_seq, occurred_at, recorded_at
           FROM change_event WHERE event_id=?""", (version["origin_event_id"],)).fetchone()
    incoming_event = (ctx or {}).get("event") or {}
    if not local_event or not incoming_event:
        return False
    if (ctx or {}).get("base_origin_event_id") and \
            version["origin_event_id"] == ctx["base_origin_event_id"]:
        return False
    local_source = local_event["origin_device"] or ""
    incoming_source = incoming_event.get("origin_instance") or incoming_event.get("origin_device") or ""
    if local_source and incoming_source and local_source == incoming_source:
        return int(local_event["origin_seq"] or 0) > int(incoming_event.get("origin_seq") or 0)
    local_time = local_event["occurred_at"] or local_event["recorded_at"]
    incoming_time = incoming_event.get("occurred_at") or incoming_event.get("recorded_at")
    if local_time and incoming_time:
        from datetime import datetime
        try:
            l = datetime.fromisoformat(str(local_time).replace("Z", "+00:00"))
            i = datetime.fromisoformat(str(incoming_time).replace("Z", "+00:00"))
            # 两台设备时钟可能有秒级偏差；本地事件不早于导入事件 2 秒以上即视为“不旧于导入”，
            # 宁可生成冲突挂起，也不让旧包取消本机正式安排。
            return (l - i).total_seconds() >= -2.0
        except Exception:  # noqa: BLE001
            return True
    # 无法比较时间时按“较新”处理，交由业务不变量拦截，避免无痕覆盖。
    return True


def blocking_assignment(conn, obj_id, state, event, base_origin_event_id, is_delete=False):
    """同步预检：若旧包安排会取消本机更晚/锁定/已入住安排，返回冲突对象。

    在写入任何事件之前调用，避免先写版本、再被唯一约束打断造成半成品数据。
    """
    ctx = {"event": event or {}, "base_origin_event_id": base_origin_event_id}
    if is_delete:
        candidate = conn.execute(
            """SELECT a.assignment_id, a.room_id, a.status, a.locked, a.stay_start, a.stay_end,
                      p.participant_id, p.name AS participant_name, r.room_no, r.hotel, r.building
               FROM lodging_assignment a
               JOIN participant p ON p.participant_id=a.participant_id
               LEFT JOIN room r ON r.room_id=a.room_id
               WHERE a.assignment_id=?""", (obj_id,)).fetchone()
        if candidate and _local_assignment_is_newer(conn, obj_id, ctx):
            return {
                "assignment_id": obj_id, "participant_id": candidate["participant_id"],
                "participant_name": candidate["participant_name"], "room_id": candidate["room_id"],
                "room_no": candidate["room_no"], "hotel": candidate["hotel"],
                "building": candidate["building"], "status": candidate["status"],
                "locked": bool(candidate["locked"]), "stay_start": candidate["stay_start"],
                "stay_end": candidate["stay_end"],
            }
        return None
    if not state or not state.get("participant_id"):
        return None
    candidates = conn.execute(
        """SELECT a.assignment_id, a.room_id, a.status, a.locked, a.stay_start, a.stay_end,
                  p.name AS participant_name, r.room_no, r.hotel, r.building
           FROM lodging_assignment a
           JOIN participant p ON p.participant_id=a.participant_id
           LEFT JOIN room r ON r.room_id=a.room_id
           WHERE a.conference_id=? AND a.participant_id=? AND a.assignment_id<>?""",
        (state.get("conference_id"), state.get("participant_id"), obj_id)).fetchall()
    for candidate in candidates:
        if _local_assignment_is_newer(conn, candidate["assignment_id"], ctx):
            return {
                "assignment_id": candidate["assignment_id"],
                "participant_id": state.get("participant_id"),
                "participant_name": candidate["participant_name"],
                "room_id": candidate["room_id"],
                "room_no": candidate["room_no"], "hotel": candidate["hotel"],
                "building": candidate["building"], "status": candidate["status"],
                "locked": bool(candidate["locked"]), "stay_start": candidate["stay_start"],
                "stay_end": candidate["stay_end"],
            }
    return None


def _apply_assignment(conn, obj_id, state, is_delete, seq):
    if is_delete or not state:
        # 同步删除事件也不得取消本机锁定/已入住/更晚形成的安排（预检通常会提前挂起）。
        ctx = _sync_ctx()
        if ctx and _local_assignment_is_newer(conn, obj_id, ctx):
            return
        conn.execute("UPDATE lodging_assignment SET status='cancelled', updated_at=? WHERE assignment_id=?",
                     (now_iso(), obj_id))
        return
    # 跨设备重放“改房/新安排”事件时，同一人员在本机可能已有有效安排；
    # 先结束旧安排（保留为 cancelled 历史），再写入新安排，避免同一人员重复住宿。
    # P7 收紧：只允许取消基础版本及更早的本机安排；更晚、已锁定、已入住或有实际入住的
    # 本机安排一律保留，由业务不变量生成冲突并整体挂起，防止旧数据包无痕覆盖正式更新。
    ctx = _sync_ctx()
    candidates = conn.execute(
        """SELECT assignment_id FROM lodging_assignment
           WHERE conference_id=? AND participant_id=? AND assignment_id<>? AND status<>'cancelled'""",
        (state.get("conference_id"), state.get("participant_id"), obj_id)).fetchall()
    for candidate in candidates:
        if _local_assignment_is_newer(conn, candidate["assignment_id"], ctx):
            continue
        conn.execute("UPDATE lodging_assignment SET status='cancelled', updated_at=? WHERE assignment_id=?",
                     (now_iso(), candidate["assignment_id"]))
    conn.execute(
        """INSERT INTO lodging_assignment
           (assignment_id, conference_id, participant_id, room_id, bed_no, occupancy_mode, status, locked,
            run_id, stay_start, stay_end, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(assignment_id) DO UPDATE SET room_id=excluded.room_id, bed_no=excluded.bed_no,
             occupancy_mode=excluded.occupancy_mode, status=excluded.status, locked=excluded.locked,
             run_id=excluded.run_id, stay_start=excluded.stay_start, stay_end=excluded.stay_end,
             updated_at=excluded.updated_at""",
        (obj_id, state.get("conference_id"), state.get("participant_id"), state.get("room_id"),
         state.get("bed_no"), state.get("occupancy_mode") or "single", state.get("status") or "planned",
         int(bool(state.get("locked"))), state.get("run_id"), state.get("stay_start"), state.get("stay_end"),
         now_iso(), now_iso()),
    )


register_applier("lodging_assignment", _apply_assignment)


def _conf(conn, cid):
    row = conn.execute("SELECT * FROM conference WHERE conference_id=?", (cid,)).fetchone()
    if not row:
        raise LookupError("会议不存在")
    return dict(row)


def _active(conn, cid):
    return [dict(r) for r in conn.execute(
        """SELECT a.*, p.name, p.gender, p.org_name_snapshot, p.province, p.checkin_status, p.attendance_status,
                  r.internal_code, r.room_no, r.hotel, r.building, r.floor, t.name AS room_type_name
           FROM lodging_assignment a JOIN participant p ON p.participant_id=a.participant_id
           JOIN room r ON r.room_id=a.room_id JOIN room_type t ON t.room_type_id=r.room_type_id
           WHERE a.conference_id=? AND a.status NOT IN ('cancelled') ORDER BY a.room_id, a.bed_no""",
        (cid,)).fetchall()]


def _pref_map(conn, cid):
    rows = conn.execute("SELECT * FROM lodging_pref WHERE conference_id=? AND status='active'", (cid,)).fetchall()
    result = {}
    for row in rows:
        result[row["participant_id"]] = {
            **dict(row),
            "priorities": json.loads(row["priorities_json"] or "[]"),
            "rejects": json.loads(row["rejects_json"] or "[]"),
            "preferred_roommates": json.loads(row["preferred_roommates_json"] or "[]"),
            "original": json.loads(row["original_json"] or "{}"),
            "current": json.loads(row["current_json"] or "{}"),
        }
    return result


def _rooms(conn, cid):
    return [dict(r) for r in conn.execute(
        """SELECT r.*, t.name AS type_name, t.code AS type_code, t.max_occupancy AS type_capacity
           FROM room r JOIN room_type t ON t.room_type_id=r.room_type_id
           WHERE r.conference_id=? AND r.status IN ('available','locked') ORDER BY t.sort_order, r.sort_order""",
        (cid,)).fetchall()]


def _day_range(start, end):
    if not start and not end:
        return []
    start = start or "1900-01-01"
    end = end or "2999-12-31"
    try:
        d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
        if (d1 - d0).days > 3650:
            d1 = d0 + timedelta(days=3650)
        return [(d0 + timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)]
    except ValueError:
        return [start]


def _overlap(a_start, a_end, b_start, b_end):
    return not (a_end < b_start or b_end < a_start)


def _stay(conf, p, pref):
    start = (pref or {}).get("stay_start") or conf.get("stay_start") or conf.get("start_date") or "1900-01-01"
    end = (pref or {}).get("stay_end") or conf.get("stay_end") or conf.get("end_date") or "2999-12-31"
    if end < start:
        end = start
    return start, end


def _eligible_participants(conn, cid, conf, prefs):
    rows = conn.execute(
        """SELECT * FROM participant WHERE conference_id=? AND is_void=0 AND attendance_status<>'declined'
           AND lodging_status NOT IN ('self','none') ORDER BY name""", (cid,)).fetchall()
    return [dict(r) for r in rows if r["participant_id"] in prefs and prefs[r["participant_id"]]["needs_lodging"]]


def _mode_for(p, pref, blocked_shared):
    if p.get("gender") not in ("male", "female"):
        return "exclusive"
    if pref.get("single_preference") == "must_single" or not pref.get("accept_share", 1):
        return "exclusive"
    if p["participant_id"] in blocked_shared:
        return "exclusive"
    return "shareable"


def _room_allowed(conf, p, pref, room):
    start, end = _stay(conf, p, pref)
    rs, re_ = room.get("stay_start") or "1900-01-01", room.get("stay_end") or "2999-12-31"
    if rs > start or re_ < end:
        return False, "房间住宿日期不覆盖人员住宿日期"
    for reject in pref.get("rejects") or []:
        if reject.get("room_type_id") == room["room_type_id"]:
            return False, "该人员明确拒绝了此房型"
    return True, None


def _actual_stay_ids(conn, cid):
    """已有酒店实际入住记录的人员：普通自动分房不得改写。"""
    return {r["participant_id"] for r in conn.execute(
        "SELECT DISTINCT participant_id FROM stay_record WHERE conference_id=? AND status='active' "
        "AND participant_id IS NOT NULL", (cid,)).fetchall()}


def _version(conn, cid):
    seq = conn.execute("SELECT COALESCE(MAX(seq),0) s FROM change_event").fetchone()["s"]
    parts = [str(seq)]
    for sql in (
        "SELECT room_id,status,max_occupancy,reserved_beds,updated_at FROM room WHERE conference_id=? ORDER BY room_id",
        "SELECT assignment_id,participant_id,room_id,status,locked,updated_at FROM lodging_assignment WHERE conference_id=? ORDER BY assignment_id",
        "SELECT participant_id,updated_at FROM lodging_pref WHERE conference_id=? ORDER BY participant_id",
    ):
        parts.append(json.dumps([list(r) for r in conn.execute(sql, (cid,)).fetchall()], ensure_ascii=False, default=str))
    return hashlib.sha1("\n".join(parts).encode("utf-8")).hexdigest()[:20]


def _priority_rules(conn):
    from ..core import settings
    rules = settings.get(conn, "lodging_priority")
    return rules if isinstance(rules, list) else DEFAULT_PRIORITY


def _priority_score(p, rules, values):
    score = 0
    weight = len(rules) + 1
    for rule in rules:
        weight -= 1
        field = rule.get("field")
        value = p.get(field)
        if field and field.startswith("custom:"):
            value = values.get(field.split(":", 1)[1])
        order = rule.get("order") or []
        if not order or value in (None, ""):
            continue
        try:
            idx = order.index(value)
        except ValueError:
            idx = len(order)
        score += max(0, len(order) - idx) * (10 ** weight)
    return score


def _custom_values(conn, ids):
    out = {}
    if not ids:
        return out
    rows = conn.execute("SELECT owner_id, field_id, value_json FROM field_value WHERE owner_type='participant' AND owner_id IN (%s)"
                        % ",".join("?" * len(ids)), ids).fetchall()
    for row in rows:
        out.setdefault(row["owner_id"], {})[row["field_id"]] = json.loads(row["value_json"])
    return out


def _confirmed_pairs(conn, cid):
    rows = conn.execute("SELECT * FROM roommate_request WHERE conference_id=? AND status='confirmed'", (cid,)).fetchall()
    return [(r["requester_id"], r["target_id"], bool(r["allow_change"])) for r in rows if r["target_id"]]


def _blocked_shared(conn, cid):
    """指定对象取消/拒绝后，不擅自把提出方自动配给其他人。"""
    rows = conn.execute(
        """SELECT r.*, p2.is_void, p2.attendance_status FROM roommate_request r
           LEFT JOIN participant p2 ON p2.participant_id=r.target_id WHERE r.conference_id=?""", (cid,)).fetchall()
    blocked = set()
    for r in rows:
        if r["status"] == "confirmed":
            continue
        if r["target_id"] and (r["is_void"] or r["attendance_status"] == "declined"):
            blocked.add(r["requester_id"])
        if r["status"] in ("declined", "cancelled", "unregistered"):
            blocked.add(r["requester_id"])
    return blocked


def _layer_limit(params: dict) -> float:
    """单层求解超时（秒）：可在参数中配置，默认 6 秒，限制在 1–60 秒。"""
    raw = params.get("layer_time_limit") or params.get("time_limit") or MAX_SOLVE_SECONDS
    try:
        value = float(raw)
    except Exception:  # noqa: BLE001
        value = MAX_SOLVE_SECONDS
    return max(1.0, min(60.0, value))


def _solve_layer(model, objective, limit, workers=1, cancel=None):
    """单层求解；支持求解过程中主动中止（取消）与单层超时。"""
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(limit)
    solver.parameters.num_search_workers = max(1, int(workers))
    solver.parameters.random_seed = 42
    state = {"stopped": False}

    if cancel is None:
        status = solver.Solve(model)
        return solver, status

    outside = cancel

    class _StopOnCancel(cp_model.CpSolverSolutionCallback):
        def __init__(self):
            super().__init__()

        def on_solution_callback(self):
            try:
                if outside():
                    state["stopped"] = True
                    self.StopSearch()
            except Exception:  # noqa: BLE001
                self.StopSearch()

    status = solver.Solve(model, _StopOnCancel())
    if state["stopped"]:
        raise AllocationCancelled("计算已取消，未写入任何正式住宿数据")
    return solver, status


class AllocationCancelled(RuntimeError):
    """计算被安全取消：不写入任何正式业务数据。"""


def _status_name(status):
    return {cp_model.OPTIMAL: "optimal", cp_model.FEASIBLE: "feasible",
            cp_model.INFEASIBLE: "infeasible", cp_model.UNKNOWN: "timeout"}.get(status, "unknown")


def preview(conn, paths: AppPaths, conference_id, *, scope="all", selected=None, params=None,
            device_id, operator, progress=None, cancel_check=None) -> dict:
    def report(stage, percent):
        if progress:
            progress({"stage": stage, "percent": percent})

    def check():
        if cancel_check and cancel_check():
            raise AllocationCancelled("计算已取消，未写入任何正式住宿数据")

    report("读取会议、房源、意愿与锁定约束", 5)
    conf = _conf(conn, conference_id)
    rooms = _rooms(conn, conference_id)
    prefs = _pref_map(conn, conference_id)
    participants = _eligible_participants(conn, conference_id, conf, prefs)
    active = _active(conn, conference_id)
    selected = set(selected or [])
    params = params or {}
    blocked = _blocked_shared(conn, conference_id)
    pairs = _confirmed_pairs(conn, conference_id)

    if scope == "unassigned":
        candidate_ids = {p["participant_id"] for p in participants if p["participant_id"] not in {a["participant_id"] for a in active}}
    elif scope == "selected":
        candidate_ids = {p["participant_id"] for p in participants if p["participant_id"] in selected}
    elif scope == "unlocked":
        candidate_ids = {a["participant_id"] for a in active if not a["locked"] and a["status"] != "checked_in"}
        candidate_ids |= {p["participant_id"] for p in participants if p["participant_id"] not in {a["participant_id"] for a in active}}
    else:
        candidate_ids = {p["participant_id"] for p in participants}
    fixed = [a for a in active if a["participant_id"] not in candidate_ids]
    actual_ids = _actual_stay_ids(conn, conference_id)
    active_by_person = {a["participant_id"]: a for a in active}
    for a in active:
        if a["locked"] or a["status"] == "checked_in" or a.get("checkin_status") == "checked_in" \
                or a["participant_id"] in actual_ids:
            if a["participant_id"] in candidate_ids:
                candidate_ids.discard(a["participant_id"])
                fixed.append(a)
    for pid in list(candidate_ids):
        if pid in actual_ids:
            candidate_ids.discard(pid)
            if pid in active_by_person and active_by_person[pid] not in fixed:
                fixed.append(active_by_person[pid])
    candidates = [p for p in participants if p["participant_id"] in candidate_ids]

    room_by_id = {r["room_id"]: r for r in rooms}
    allowed = {}
    issues = []
    for p in candidates:
        pref = prefs[p["participant_id"]]
        allowed[p["participant_id"]] = []
        for room in rooms:
            if room["status"] == "locked":
                issues.append({"participant_id": p["participant_id"], "room_id": room["room_id"],
                               "code": "room_locked", "message": f"房间 {room['internal_code']} 已人工锁定，不参与自动分配"})
                continue
            ok, why = _room_allowed(conf, p, pref, room)
            if ok:
                allowed[p["participant_id"]].append(room["room_id"])
            elif why:
                issues.append({"participant_id": p["participant_id"], "room_id": room["room_id"],
                               "code": "room_rule", "message": f"房间 {room['internal_code']}：{why}"})
    candidates = [p for p in candidates if allowed.get(p["participant_id"])]

    model = cp_model.CpModel()
    x = {}
    x_by_person = {}
    for p in candidates:
        pid = p["participant_id"]
        x_by_person[pid] = []
        for rid in allowed[pid]:
            var = model.NewBoolVar(f"x_{pid}_{rid}")
            x[(pid, rid)] = var
            x_by_person[pid].append(var)
    for p in candidates:
        model.Add(sum(x_by_person[p["participant_id"]]) <= 1)

    # 固定占用按日期计入容量（含性别与独占）
    fixed_daily = {}
    fixed_gender = {}
    fixed_exclusive = {}
    participant_gender = {p["participant_id"]: p.get("gender") for p in participants}
    for a in fixed:
        start, end = a.get("stay_start") or conf.get("stay_start") or "1900-01-01", a.get("stay_end") or conf.get("stay_end") or "2999-12-31"
        gender = participant_gender.get(a["participant_id"])
        for day in _day_range(start, end):
            fixed_daily[(a["room_id"], day)] = fixed_daily.get((a["room_id"], day), 0) + 1
            if gender in ("male", "female"):
                fixed_gender[(a["room_id"], day, gender)] = fixed_gender.get((a["room_id"], day, gender), 0) + 1
            if a["occupancy_mode"] == "exclusive":
                fixed_exclusive[(a["room_id"], day)] = True

    all_days = set()
    stays = {}
    day_sets = {}
    for p in candidates:
        stay = _stay(conf, p, prefs[p["participant_id"]])
        stays[p["participant_id"]] = stay
        days = set(_day_range(*stay))
        day_sets[p["participant_id"]] = days
        all_days.update(days)

    # 房间级容量、性别、独占约束：按房间×日期聚合，避免人数平方级约束，
    # 以支撑 300–500 人真实会议规模。语义与逐对约束一致：
    # 同房只能同性；独占人员所在房间不得再安排他人；容量不超限。
    for rid, room in room_by_id.items():
        base_cap = int(room["max_occupancy"]) - int(room["reserved_beds"] or 0)
        if base_cap <= 0:
            continue
        for day in all_days:
            entries = [p for p in candidates if rid in allowed.get(p["participant_id"], [])
                       and day in day_sets[p["participant_id"]]]
            fixed_count = fixed_daily.get((rid, day), 0)
            if not entries and not fixed_count:
                continue
            cap = 0 if fixed_exclusive.get((rid, day)) else max(0, base_cap - fixed_count)
            if not entries:
                continue
            variables = [x[(p["participant_id"], rid)] for p in entries]
            model.Add(sum(variables) <= cap)
            if cap <= 0:
                continue
            male_vars = [x[(p["participant_id"], rid)] for p in entries if p.get("gender") == "male"]
            female_vars = [x[(p["participant_id"], rid)] for p in entries if p.get("gender") == "female"]
            fixed_male = fixed_gender.get((rid, day, "male"), 0)
            fixed_female = fixed_gender.get((rid, day, "female"), 0)
            if fixed_female and male_vars:
                model.Add(sum(male_vars) == 0)
            if fixed_male and female_vars:
                model.Add(sum(female_vars) == 0)
            if male_vars and female_vars:
                has_m = model.NewBoolVar(f"hm_{rid}_{day}")
                has_f = model.NewBoolVar(f"hf_{rid}_{day}")
                for v in male_vars:
                    model.Add(has_m >= v)
                for v in female_vars:
                    model.Add(has_f >= v)
                model.Add(has_m + has_f <= 1)
                model.Add(sum(male_vars) <= cap * (1 - has_f))
                model.Add(sum(female_vars) <= cap * (1 - has_m))
            exclusive_vars = [x[(p["participant_id"], rid)] for p in entries
                              if _mode_for(p, prefs[p["participant_id"]], blocked) == "exclusive"]
            if exclusive_vars:
                has_ex = model.NewBoolVar(f"hex_{rid}_{day}")
                for v in exclusive_vars:
                    model.Add(has_ex >= v)
                model.Add(sum(variables) <= cap * (1 - has_ex) + max(0, 1 - fixed_count) * has_ex)

    # 双方已确认指定合住：强制同房；如一人已固定，另一人只能去该房间
    for a_id, b_id, allow_change in pairs:
        if a_id not in candidate_ids and b_id not in candidate_ids:
            continue
        a_fixed = next((f for f in fixed if f["participant_id"] == a_id), None)
        b_fixed = next((f for f in fixed if f["participant_id"] == b_id), None)
        if a_fixed and b_fixed and a_fixed["room_id"] != b_fixed["room_id"]:
            issues.append({"participant_id": a_id, "code": "roommate_conflict",
                           "message": "已确认合住双方当前被锁定在不同房间，系统不会静默拆分，请人工协调"})
            continue
        if (a_id in candidate_ids and a_id not in allowed) or (b_id in candidate_ids and b_id not in allowed):
            issues.append({"participant_id": a_id if a_id in candidate_ids else b_id, "code": "roommate_no_room",
                           "message": "已确认合住组合中至少一人无可用房型，需人工协调"})
            continue
        if a_fixed and b_id in candidate_ids:
            if b_id not in allowed or a_fixed["room_id"] not in allowed[b_id]:
                issues.append({"participant_id": b_id, "code": "roommate_conflict", "message": "已确认合住对象已固定，但无可用同房"})
                continue
            model.Add(x[(b_id, a_fixed["room_id"])] == 1)
        elif b_fixed and a_id in candidate_ids:
            if a_id not in allowed or b_fixed["room_id"] not in allowed[a_id]:
                issues.append({"participant_id": a_id, "code": "roommate_conflict", "message": "已确认合住对象已固定，但无可用同房"})
                continue
            model.Add(x[(a_id, b_fixed["room_id"])] == 1)
        elif a_id in candidate_ids and b_id in candidate_ids:
            if not (set(allowed[a_id]) & set(allowed[b_id])):
                issues.append({"participant_id": a_id, "code": "roommate_conflict", "message": "已确认合住双方没有共同可用房间"})
                continue
            for rid in set(allowed[a_id]) | set(allowed[b_id]):
                if rid in allowed[a_id] and rid in allowed[b_id]:
                    model.Add(x[(a_id, rid)] == x[(b_id, rid)])
                else:
                    model.Add(x[(a_id, rid)] == 0)
                    model.Add(x[(b_id, rid)] == 0)

    # 构造一个满足硬约束的初始提示解，仅用于加速求解器找到第一个可行解，
    # 不替代全局优化，也不作为最终结果直接输出。
    occupancy = {}
    room_genders = {}
    room_exclusive = {}
    for (rid, day), count in fixed_daily.items():
        occupancy[(rid, day)] = count
    for (rid, day, gender), count in fixed_gender.items():
        room_genders.setdefault((rid, day), set()).add(gender)
    for (rid, day), flag in fixed_exclusive.items():
        room_exclusive[(rid, day)] = flag
    base_caps = {rid: int(r["max_occupancy"]) - int(r["reserved_beds"] or 0) for rid, r in room_by_id.items()}
    hint_map = {}
    order = sorted(candidates, key=lambda p: (
        0 if _mode_for(p, prefs[p["participant_id"]], blocked) == "exclusive" else 1,
        -len(day_sets[p["participant_id"]]), p["name"]))
    for p in order:
        pid = p["participant_id"]
        mode = _mode_for(p, prefs[pid], blocked)
        gender = p.get("gender")
        for rid in allowed[pid]:
            if base_caps[rid] <= 0:
                continue
            feasible = True
            for day in day_sets[pid]:
                key = (rid, day)
                if room_exclusive.get(key):
                    feasible = False
                    break
                count = occupancy.get(key, 0)
                if count >= base_caps[rid] or (mode == "exclusive" and count > 0):
                    feasible = False
                    break
                existing = room_genders.get(key)
                if existing and gender in ("male", "female") and any(g != gender for g in existing):
                    feasible = False
                    break
            if not feasible:
                continue
            hint_map[pid] = rid
            for day in day_sets[pid]:
                key = (rid, day)
                occupancy[key] = occupancy.get(key, 0) + 1
                if gender in ("male", "female"):
                    room_genders.setdefault(key, set()).add(gender)
                if mode == "exclusive":
                    room_exclusive[key] = True
            break
    for pid, rid in hint_map.items():
        if (pid, rid) in x:
            model.AddHint(x[(pid, rid)], 1)

    assigned_expr = sum(x.values())
    # 大规模模型变量多、房间同构性强，单线程在有限时间内难以找到首个可行解；
    # 超过 150 人时启用多线程搜索以提升时效。结果仍以求解器状态为准，
    # 可行解不会标记为最优。
    workers = 8 if len(candidates) > 150 else 1
    objective1 = assigned_expr
    model.Maximize(objective1)
    check()
    report("第 1 层：最大化已安排人数", 20)
    solver, status = _solve_layer(model, objective1, _layer_limit(params), workers, cancel=cancel_check)
    report("第 1 层完成：" + _status_name(status), 45)
    check()
    solution_status = _status_name(status)
    if status in (cp_model.INFEASIBLE, cp_model.UNKNOWN):
        result = {"status": solution_status, "assignments": [], "unassigned": [
            {"participant_id": p["participant_id"], "name": p["name"], "reason": "无可行分配方案" if status == cp_model.INFEASIBLE else "求解超时"} for p in participants],
            "issues": issues, "layers": []}
        check()
        report("生成求解结果", 95)
        run_id = _save_run(conn, conference_id, solution_status, {}, params, result,
                           _version(conn, conference_id), operator, scope, candidate_ids)
        return {"run_id": run_id, "scope": scope, "result": result, "assignment_count": 0,
                "changes": [], "data_version": result.get("data_version")}

    best_assigned = int(solver.Value(assigned_expr))
    if status == cp_model.OPTIMAL:
        assigned_upper_bound = best_assigned
    else:
        raw_bound = solver.BestObjectiveBound()
        assigned_upper_bound = int(math.floor(raw_bound + 0.999)) if raw_bound < 1e9 else len(candidates)
    max_assigned_proven = status == cp_model.OPTIMAL
    layers = [{"layer": "max_assigned", "value": best_assigned, "status": _status_name(status),
               "bound": assigned_upper_bound}]

    # 第二层：意愿满足
    sat_terms = []
    for p in candidates:
        pref = prefs[p["participant_id"]]
        ranks = {item.get("room_type_id"): idx for idx, item in enumerate(pref.get("priorities") or [])}
        for rid in allowed[p["participant_id"]]:
            rank = ranks.get(room_by_id[rid]["room_type_id"])
            if rank is not None:
                sat_terms.append((x[(p["participant_id"], rid)], 100 - rank * 5))
    model.Add(assigned_expr >= best_assigned)
    model.Maximize(sum(term * w for term, w in sat_terms))
    check()
    report("第 2 层：优化住宿意愿满足", 55)
    solver2, st2 = _solve_layer(model, None, _layer_limit(params), workers, cancel=cancel_check)
    report("第 2 层完成：" + _status_name(st2), 70)
    check()
    layers.append({"layer": "preference", "status": _status_name(st2),
                   "value": int(sum(solver2.Value(t) * w for t, w in sat_terms)) if st2 in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None})
    if st2 in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        solver = solver2
        status = st2
        best_sat = int(sum(solver.Value(t) * w for t, w in sat_terms))
        sat_expr = sum(term * w for term, w in sat_terms)
        model.Add(sat_expr >= best_sat)
        values = _custom_values(conn, [p["participant_id"] for p in candidates])
        rules = _priority_rules(conn)
        pri_terms = [(x[(p["participant_id"], rid)], _priority_score(p, rules, values.get(p["participant_id"], {})))
                     for p in candidates for rid in allowed[p["participant_id"]]]
        pri_expr = sum(term * w for term, w in pri_terms)
        social = []
        large = len(candidates) > 150
        pair_count = 0
        for i, p in enumerate(candidates):
            if large and pair_count > 3000:
                break
            for q in candidates[i + 1:]:
                pid, qid = p["participant_id"], q["participant_id"]
                same_org = bool(p.get("org_name_snapshot")) and p.get("org_name_snapshot") == q.get("org_name_snapshot")
                same_prov = bool(p.get("province")) and p.get("province") == q.get("province")
                if large and not (same_org or same_prov):
                    # 大规模会议只保留最强的合住偏好对，避免约束数量爆炸
                    continue
                weight = 0
                if same_org:
                    weight += 6
                if same_prov:
                    weight += 4
                if p.get("age") and q.get("age"):
                    weight += max(0, 3 - abs(int(p["age"]) - int(q["age"])) // 10)
                if not weight or not _overlap(stays[pid][0], stays[pid][1], stays[qid][0], stays[qid][1]):
                    continue
                pair_count += 1
                for rid in sorted(set(allowed[pid]) & set(allowed[qid])):
                    z = model.NewBoolVar(f"z_{pid}_{qid}_{rid}")
                    model.Add(z <= x[(pid, rid)])
                    model.Add(z <= x[(qid, rid)])
                    model.Add(z >= x[(pid, rid)] + x[(qid, rid)] - 1)
                    social.append((z, weight))
        social_expr = sum(term * w for term, w in social)
        from ..core import settings as app_settings
        lower_order = app_settings.get(conn, "lodging_lower_order") or ["priority", "social"]
        lower_order = [name for name in lower_order if name in ("priority", "social")]
        if set(lower_order) != {"priority", "social"}:
            lower_order = ["priority", "social"]
        best_lower = {}
        for layer_name in lower_order:
            for prev_name, prev_value in best_lower.items():
                model.Add((pri_expr if prev_name == "priority" else social_expr) >= prev_value)
            terms = pri_terms if layer_name == "priority" else social
            terms_expr = pri_expr if layer_name == "priority" else social_expr
            model.Maximize(terms_expr)
            check()
            report("第 3 层：优化" + ("优先级规则" if layer_name == "priority" else "合住偏好"), 78)
            solved, layer_status = _solve_layer(model, None, _layer_limit(params), workers, cancel=cancel_check)
            report("第 3 层完成：" + _status_name(layer_status), 85)
            check()
            layers.append({"layer": layer_name, "status": _status_name(layer_status)})
            if layer_status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                solver, status = solved, layer_status
                best_lower[layer_name] = int(sum(solver.Value(t) * w for t, w in terms))
            else:
                break

    solution_status = _status_name(status)

    proposed = []
    assigned_ids = set()
    for p in candidates:
        for rid in allowed[p["participant_id"]]:
            if solver.Value(x[(p["participant_id"], rid)]):
                pref = prefs[p["participant_id"]]
                mode = "exclusive" if _mode_for(p, pref, blocked) == "exclusive" else "shareable"
                proposed.append({"participant_id": p["participant_id"], "name": p["name"], "room_id": rid,
                                 "room_type_id": room_by_id[rid]["room_type_id"], "room_name": room_by_id[rid]["type_name"],
                                 "internal_code": room_by_id[rid]["internal_code"], "occupancy_mode": mode})
                assigned_ids.add(p["participant_id"])
                break

    room_occupants = {}
    for a in fixed:
        room_occupants.setdefault(a["room_id"], []).append(a["participant_id"])
    for a in proposed:
        room_occupants.setdefault(a["room_id"], []).append(a["participant_id"])
    for rid, ids in room_occupants.items():
        if len(ids) >= 2:
            for a in proposed:
                if a["room_id"] == rid:
                    a["occupancy_mode"] = "shared"
        elif len(ids) == 1:
            for a in proposed:
                if a["room_id"] == rid:
                    p = next(x for x in participants if x["participant_id"] == a["participant_id"])
                    if prefs[a["participant_id"]].get("single_preference") != "must_single" and a["occupancy_mode"] != "exclusive":
                        a["occupancy_mode"] = "shareable"

    unassigned = []
    for p in participants:
        if p["participant_id"] in assigned_ids:
            continue
        if p["participant_id"] in {f["participant_id"] for f in fixed}:
            continue
        reason = "未能安排：无可用房型或容量不足"
        if p["participant_id"] not in allowed and p["participant_id"] in candidate_ids:
            reason = "未能安排：住宿日期内没有符合意愿与约束的房间"
        if p["participant_id"] not in candidate_ids:
            reason = "本次范围外或已锁定，未重新分配"
        unassigned.append({"participant_id": p["participant_id"], "name": p["name"], "reason": reason})

    report("生成分配方案与差异", 95)
    check()
    final_assigned = len(proposed)
    if final_assigned >= assigned_upper_bound:
        max_assigned_proven = True
    if layers:
        layers[0]["final_value"] = final_assigned
        layers[0]["note"] = ("第一层只记录该层求解器当场找到的可行解；后续意愿层在不低于该值的前提下继续搜索，"
                             "最终写入的正式安排数单独记录为 final_value")
    result = {"status": solution_status, "assignments": proposed, "fixed": fixed, "unassigned": unassigned,
              "issues": issues, "layers": layers, "candidate_ids": sorted(candidate_ids),
              "summary": {"first_layer_value": best_assigned, "final_assigned": final_assigned,
                          "max_assigned_proven": max_assigned_proven,
                          "assigned_upper_bound": assigned_upper_bound,
                          "proposed": len(proposed), "unassigned": len(unassigned), "scope": scope}}
    run_id = _save_run(conn, conference_id, solution_status, {"layers": layers}, params, result,
                       _version(conn, conference_id), operator, scope, candidate_ids)
    changes = _changes(conn, conference_id, result, active)
    return {"run_id": run_id, "scope": scope, "data_version": _version(conn, conference_id),
            "result": result, "changes": changes, "assignment_count": len(proposed)}


def _save_run(conn, cid, status, objective, params, result, version, operator, scope, candidates):
    rid = uuid7()
    payload = {**result, "scope": scope, "candidate_ids": sorted(candidates), "data_version": version}
    conn.execute(
        """INSERT INTO allocation_run (run_id, conference_id, status, objective_json, params_json, result_json,
           data_version, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)""",
        (rid, cid, status, json.dumps(objective, ensure_ascii=False), json.dumps(params, ensure_ascii=False),
         json.dumps(payload, ensure_ascii=False), version, operator, now_iso()))
    for issue in result.get("issues", []):
        conn.execute("INSERT INTO allocation_issue (issue_id, run_id, participant_id, room_id, code, message) VALUES (?,?,?,?,?,?)",
                     (uuid7(), rid, issue.get("participant_id"), issue.get("room_id"), issue.get("code"), issue.get("message")))
    conn.commit()
    return rid


def _changes(conn, cid, result, active):
    current = {a["participant_id"]: a for a in active}
    changes = []
    proposed_ids = {a["participant_id"] for a in result.get("assignments", [])}
    for a in result.get("assignments", []):
        old = current.get(a["participant_id"])
        if old and old["room_id"] == a["room_id"] and old["occupancy_mode"] == a["occupancy_mode"]:
            continue
        changes.append({"type": "move" if old else "new", "participant_id": a["participant_id"], "name": a["name"],
                        "before": {"room_id": old["room_id"], "mode": old["occupancy_mode"]} if old else None,
                        "after": {"room_id": a["room_id"], "internal_code": a["internal_code"], "mode": a["occupancy_mode"]}})
    for pid, old in current.items():
        if pid not in proposed_ids and not old["locked"] and old["status"] != "checked_in" and old["participant_id"] in result.get("candidate_ids", []):
            changes.append({"type": "cancel", "participant_id": pid, "name": old["name"],
                            "before": {"room_id": old["room_id"]}, "after": None})
    return changes


def apply_run(conn, paths: AppPaths, run_id, *, device_id, operator, audit):
    row = conn.execute("SELECT * FROM allocation_run WHERE run_id=?", (run_id,)).fetchone()
    if not row:
        raise LookupError("分配计算记录不存在")
    if row["applied_at"]:
        raise ValueError("该分配结果已正式写入，不能重复应用")
    if _version(conn, row["conference_id"]) != row["data_version"]:
        raise ValueError("计算完成后房源、人员或规则已发生变化，请重新计算后再写入")
    result = json.loads(row["result_json"])
    proposed = result.get("assignments", [])
    if not proposed:
        raise ValueError("本次结果没有可写入的分配")
    # 冲突定向拦截：全局重算涉及整场会议，必须没有未解决冲突；
    # 局部重算只拦截本次涉及的人员、房间与原安排，无关人员仍可正常操作。
    if result.get("scope") == "all":
        sync_conflicts.ensure_no_open(conn, row["conference_id"], "全局智能分房写入")
    else:
        target_pids = [a["participant_id"] for a in proposed]
        target_rids = [a["room_id"] for a in proposed]
        target_aids = [a["assignment_id"] for a in proposed if a.get("assignment_id")]
        sync_conflicts.assert_no_conflict(conn, participant_ids=target_pids, room_ids=target_rids,
                                          assignment_ids=target_aids, action="局部重新分配")
    restore = None
    active = {a["participant_id"]: a for a in _active(conn, row["conference_id"])}
    actual_ids = _actual_stay_ids(conn, row["conference_id"])
    conf = conn.execute("SELECT * FROM conference WHERE conference_id=?", (row["conference_id"],)).fetchone()
    fallback_start = (conf["stay_start"] or conf["start_date"]) if conf else None
    fallback_end = (conf["stay_end"] or conf["end_date"]) if conf else None
    mutations = []
    for a in proposed:
        old = active.get(a["participant_id"])
        if old and (old["locked"] or old["status"] == "checked_in"):
            raise ValueError(f"{a['name']} 已锁定或已入住，不能由自动分房改写")
        if a["participant_id"] in actual_ids:
            raise ValueError(f"{a['name']} 已有酒店实际入住记录，不能由普通自动分房改写")
        if old and old["room_id"] == a["room_id"] and old["occupancy_mode"] == a["occupancy_mode"]:
            continue
        if old:
            mutations.append({"obj_type": "lodging_assignment", "obj_id": old["assignment_id"],
                              "state": {**old, "status": "cancelled"}})
        new_id = uuid7()
        state = {"conference_id": row["conference_id"], "participant_id": a["participant_id"],
                 "room_id": a["room_id"], "bed_no": a.get("bed_no"), "occupancy_mode": a["occupancy_mode"],
                 "status": "planned", "locked": False, "run_id": run_id,
                 "stay_start": a.get("stay_start") or fallback_start, "stay_end": a.get("stay_end") or fallback_end}
        mutations.append({"obj_type": "lodging_assignment", "obj_id": new_id, "state": state})
        a["assignment_id"] = new_id
    # 全局范围：未进入新结果的旧安排取消（锁定/入住除外）
    proposed_ids = {a["participant_id"] for a in proposed}
    for pid, old in active.items():
        if pid not in proposed_ids and not old["locked"] and old["status"] != "checked_in" \
                and pid not in actual_ids:
            mutations.append({"obj_type": "lodging_assignment", "obj_id": old["assignment_id"],
                              "state": {**old, "status": "cancelled"}})
    if not mutations:
        raise ValueError("本次结果与当前住宿安排一致，没有需要写入的变更")
    restore = create_restore_point(conn, paths, reason="lodging_apply", manual=False)
    event = write_event(conn, event_type="lodging_allocation_apply", category="lodging",
                        conference_id=row["conference_id"], mutations=mutations,
                        device_id=device_id, operator=operator, require_reason=True, **audit,
                        rule_snapshot={"run_id": run_id, "params": json.loads(row["params_json"] or "{}"),
                                       "status": row["status"]})
    with transaction(conn):
        conn.execute("UPDATE allocation_run SET applied_at=?, applied_event_id=? WHERE run_id=?",
                     (now_iso(), event["event_id"], run_id))
    return {"event": event, "run_id": run_id, "written": len(proposed), "restore_point": restore}


def _validate_manual(conn, cid, participant_id, room_id, mode, exclude_assignment=None):
    p = current_state(conn, "participant", participant_id)
    if not p or p.get("is_void"):
        raise ValueError("人员不存在")
    conf = _conf(conn, cid)
    if p.get("attendance_status") == "declined":
        raise ValueError("确认不来人员不参与住宿分配")
    room = conn.execute("SELECT * FROM room WHERE room_id=? AND conference_id=?", (room_id, cid)).fetchone()
    if not room:
        raise ValueError("房间不存在")
    if room["status"] == "unavailable":
        raise ValueError("房间不可用")
    pref = conn.execute("SELECT * FROM lodging_pref WHERE participant_id=?", (participant_id,)).fetchone()
    prefs = {participant_id: {"priorities": json.loads(pref["priorities_json"] or "[]") if pref else [],
                              "rejects": json.loads(pref["rejects_json"] or "[]") if pref else [],
                              "single_preference": pref["single_preference"] if pref else "no_preference",
                              "accept_share": bool(pref["accept_share"]) if pref else True,
                              "stay_start": pref["stay_start"] if pref else None, "stay_end": pref["stay_end"] if pref else None}}
    pm = prefs[participant_id]
    start, end = _stay(conf, p, pm)
    rs, re_ = room["stay_start"] or "1900-01-01", room["stay_end"] or "2999-12-31"
    if rs > start or re_ < end:
        raise ValueError("房间住宿日期不覆盖该人员")
    for reject in pm["rejects"]:
        if reject.get("room_type_id") == room["room_type_id"]:
            raise ValueError("该人员明确拒绝了此房型")
    if pm["single_preference"] == "must_single" and mode != "exclusive":
        raise ValueError("该人员必须单住，入住方式必须为独占")
    assignments = conn.execute(
        "SELECT * FROM lodging_assignment WHERE room_id=? AND status NOT IN ('cancelled') AND assignment_id<>?",
        (room_id, exclude_assignment or "")).fetchall()
    overlap = [a for a in assignments if _overlap(a["stay_start"] or start, a["stay_end"] or end, start, end)]
    if overlap:
        if mode == "exclusive" or any(a["occupancy_mode"] == "exclusive" for a in overlap):
            raise ValueError("房间在重叠日期内已有独占安排，不能继续入住")
        genders = {conn.execute("SELECT gender FROM participant WHERE participant_id=?", (a["participant_id"],)).fetchone()["gender"] for a in overlap}
        if p.get("gender") not in ("male", "female") or any(g not in ("male", "female") for g in genders) or p.get("gender") not in genders:
            raise ValueError("合住要求性别一致且已核实")
        if len(overlap) + 1 > int(room["max_occupancy"]) - int(room["reserved_beds"] or 0):
            raise ValueError("超出房间最大入住人数或预留床位")
    return p, room, start, end


def assign(conn, cid, participant_id, room_id, *, mode=None, locked=False, stay_start=None, stay_end=None,
           device_id, operator, audit):
    mode = mode or "exclusive"
    if mode not in ("exclusive", "shareable", "shared"):
        raise ValueError("入住方式不合法")
    if locked:
        mode = "exclusive"
    p, room, start, end = _validate_manual(conn, cid, participant_id, room_id, mode)
    existing = conn.execute("SELECT * FROM lodging_assignment WHERE conference_id=? AND participant_id=? AND status<>'cancelled'",
                            (cid, participant_id)).fetchone()
    sync_conflicts.assert_no_conflict(conn, participant_ids=[participant_id], room_ids=[room_id],
                                      assignment_ids=[existing["assignment_id"]] if existing else [],
                                      action="住宿安排")
    mutations = []
    if existing:
        if existing["locked"] or existing["status"] == "checked_in":
            raise ValueError("该人员已有锁定或已入住安排，不能直接改写")
        mutations.append({"obj_type": "lodging_assignment", "obj_id": existing["assignment_id"],
                          "state": {**{k: existing[k] for k in existing.keys()}, "status": "cancelled"}})
    aid = uuid7()
    state = {"conference_id": cid, "participant_id": participant_id, "room_id": room_id, "bed_no": None,
             "occupancy_mode": mode or "single", "status": "planned", "locked": locked,
             "stay_start": stay_start or start, "stay_end": stay_end or end}
    mutations.append({"obj_type": "lodging_assignment", "obj_id": aid, "state": state})
    event = write_event(conn, event_type="lodging_manual_assign", category="lodging", conference_id=cid,
                        mutations=mutations, device_id=device_id, operator=operator, require_reason=True, **audit)
    return {"assignment_id": aid, "event": event}


def unassign(conn, cid, participant_id, *, device_id, operator, audit):
    row = conn.execute("SELECT * FROM lodging_assignment WHERE conference_id=? AND participant_id=? AND status<>'cancelled'",
                       (cid, participant_id)).fetchone()
    if not row:
        raise LookupError("该人员没有有效住宿安排")
    if row["locked"] or row["status"] == "checked_in":
        raise ValueError("已锁定或已入住安排不能直接解除")
    sync_conflicts.assert_no_conflict(conn, participant_ids=[participant_id], room_ids=[row["room_id"]],
                                      assignment_ids=[row["assignment_id"]], action="解除住宿安排")
    event = write_event(conn, event_type="lodging_unassign", category="lodging", conference_id=cid,
                        mutations=[{"obj_type": "lodging_assignment", "obj_id": row["assignment_id"],
                                    "state": {**{k: row[k] for k in row.keys()}, "status": "cancelled"}}],
                        device_id=device_id, operator=operator, require_reason=True, **audit)
    return {"event": event}


def swap(conn, cid, a_id, b_id, *, device_id, operator, audit):
    a = conn.execute("SELECT * FROM lodging_assignment WHERE conference_id=? AND participant_id=? AND status<>'cancelled'",
                     (cid, a_id)).fetchone()
    b = conn.execute("SELECT * FROM lodging_assignment WHERE conference_id=? AND participant_id=? AND status<>'cancelled'",
                     (cid, b_id)).fetchone()
    if not a or not b:
        raise LookupError("交换双方必须都已有住宿安排")
    if a["locked"] or b["locked"] or "checked_in" in (a["status"], b["status"]):
        raise ValueError("已锁定或已入住的安排不能交换")
    sync_conflicts.assert_no_conflict(conn, participant_ids=[a_id, b_id],
                                      room_ids=[a["room_id"], b["room_id"]],
                                      assignment_ids=[a["assignment_id"], b["assignment_id"]],
                                      action="交换住宿安排")
    sa, sb = {k: a[k] for k in a.keys()}, {k: b[k] for k in b.keys()}
    sa["room_id"], sb["room_id"] = b["room_id"], a["room_id"]
    sa["bed_no"], sb["bed_no"] = b["bed_no"], a["bed_no"]
    event = write_event(conn, event_type="lodging_swap", category="lodging", conference_id=cid,
                        mutations=[{"obj_type": "lodging_assignment", "obj_id": a["assignment_id"], "state": sa},
                                   {"obj_type": "lodging_assignment", "obj_id": b["assignment_id"], "state": sb}],
                        device_id=device_id, operator=operator, require_reason=True, **audit)
    return {"event": event}


def set_mode(conn, cid, participant_id, mode, *, device_id, operator, audit):
    if mode not in ("exclusive", "shareable"):
        raise ValueError("入住方式只能为独占或可补位")
    row = conn.execute("SELECT * FROM lodging_assignment WHERE conference_id=? AND participant_id=? AND status<>'cancelled'",
                       (cid, participant_id)).fetchone()
    if not row:
        raise LookupError("该人员没有有效住宿安排")
    sync_conflicts.assert_no_conflict(conn, participant_ids=[participant_id], room_ids=[row["room_id"]],
                                      assignment_ids=[row["assignment_id"]], action="调整住宿方式")
    if mode == "exclusive":
        others = conn.execute("SELECT COUNT(*) c FROM lodging_assignment WHERE room_id=? AND status NOT IN ('cancelled') AND assignment_id<>?",
                              (row["room_id"], row["assignment_id"])).fetchone()["c"]
        if others:
            raise ValueError("房间已有其他入住人员，不能转为独占")
    state = {**{k: row[k] for k in row.keys()}, "occupancy_mode": mode}
    event = write_event(conn, event_type="lodging_mode_change", category="lodging", conference_id=cid,
                        mutations=[{"obj_type": "lodging_assignment", "obj_id": row["assignment_id"], "state": state}],
                        device_id=device_id, operator=operator, require_reason=True, **audit)
    return {"event": event}


def lock(conn, cid, participant_id, locked, *, device_id, operator, audit):
    row = conn.execute("SELECT * FROM lodging_assignment WHERE conference_id=? AND participant_id=? AND status<>'cancelled'",
                       (cid, participant_id)).fetchone()
    if not row:
        raise LookupError("该人员没有有效住宿安排")
    sync_conflicts.assert_no_conflict(conn, participant_ids=[participant_id], room_ids=[row["room_id"]],
                                      assignment_ids=[row["assignment_id"]], action="锁定/解除锁定住宿安排")
    state = {**{k: row[k] for k in row.keys()}, "locked": bool(locked)}
    if locked:
        state["occupancy_mode"] = "exclusive"
    event = write_event(conn, event_type="lodging_lock_change", category="lodging", conference_id=cid,
                        mutations=[{"obj_type": "lodging_assignment", "obj_id": row["assignment_id"], "state": state}],
                        device_id=device_id, operator=operator, require_reason=True, **audit)
    return {"event": event}


def explain(conn, participant_id):
    p = current_state(conn, "participant", participant_id)
    if not p:
        raise LookupError("人员不存在")
    pref = _pref_map(conn, p["conference_id"]).get(participant_id)
    a = conn.execute("SELECT a.*, r.room_type_id, r.internal_code, r.room_no, r.hotel, r.building, r.floor, t.name AS type_name "
                     "FROM lodging_assignment a JOIN room r ON r.room_id=a.room_id JOIN room_type t ON t.room_type_id=r.room_type_id "
                     "WHERE a.participant_id=? AND a.status<>'cancelled'", (participant_id,)).fetchone()
    assignment = dict(a) if a else None
    rank = None
    if a and pref:
        for idx, item in enumerate(pref.get("priorities") or []):
            if item.get("room_type_id") == a["room_type_id"]:
                rank = idx + 1
                break
    roommates = []
    if a:
        roommates = [dict(r) for r in conn.execute(
            "SELECT p.name, p.org_name_snapshot FROM lodging_assignment x JOIN participant p ON p.participant_id=x.participant_id "
            "WHERE x.room_id=? AND x.status<>'cancelled' AND x.participant_id<>?", (a["room_id"], participant_id)).fetchall()]
    latest = conn.execute("SELECT * FROM allocation_run WHERE conference_id=? ORDER BY created_at DESC LIMIT 1",
                          (p["conference_id"],)).fetchone()
    issues = []
    if latest:
        issues = [dict(x) for x in conn.execute("SELECT * FROM allocation_issue WHERE run_id=? AND participant_id=?",
                                                (latest["run_id"], participant_id)).fetchall()]
        if assignment:
            # 最终已安排的房间之外的“拒绝房型”属于计算过程中的正常排除，不作为该人员的限制展示
            issues = [x for x in issues if not (x["code"] == "room_rule" and x["room_id"] and x["room_id"] != assignment["room_id"])]
    limitation = None
    if a and rank is None:
        limitation = "最终房型不在原始优先顺序中，可能由房源或合住约束导致"
    elif a and rank and rank > 1:
        limitation = f"未满足首选意愿，最终安排为第 {rank} 优先；通常由房源数量、日期或合住约束导致"
    if not a:
        limitation = "未安排：请查看最近一次计算的未安排原因；无法确定的原因需进一步核实"
    return {"participant": p, "preference_original": pref.get("original") if pref else None,
            "preference_current": pref.get("current") if pref else None, "assignment": assignment,
            "preference_rank": rank, "roommates": roommates, "issues": issues,
            "needs_coordination": any(x.get("code") in ("roommate_conflict", "roommate_no_room") for x in issues),
            "limitation": limitation}


def list_runs(conn, cid):
    return [dict(r) for r in conn.execute(
        "SELECT run_id,status,created_at,applied_at,data_version,objective_json,params_json FROM allocation_run "
        "WHERE conference_id=? ORDER BY created_at DESC", (cid,)).fetchall()]


def get_run(conn, run_id):
    row = conn.execute("SELECT * FROM allocation_run WHERE run_id=?", (run_id,)).fetchone()
    if not row:
        raise LookupError("计算记录不存在")
    return {**dict(row), "result": json.loads(row["result_json"] or "{}"),
            "objective": json.loads(row["objective_json"] or "{}"), "params": json.loads(row["params_json"] or "{}")}


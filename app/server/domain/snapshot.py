"""统一数据投影：当前数据与历史时点数据使用同一套读取结构。

所有报表、统计、历史视图都只依赖 Snapshot，避免各页面各自实现统计口径。
历史投影只读取 obj_version（真实版本记录），不使用当前表伪装历史。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any

from ..core.events import seq_at_time

# 有版本记录的核心对象
CONFERENCE_TABLES = {
    "participant": "participant",
    "lodging_pref": "lodging_pref",
    "lodging_assignment": "lodging_assignment",
    "room": "room",
    "room_type": "room_type",
    "stay_record": "stay_record",
    "checkin_record": "checkin_record",
    "arrival_plan": "arrival_plan",
    "contact_log": "contact_log",
    "release_record": "release_record",
    "task": "task",
    "room_status": "room_status",
    "roommate_request": "roommate_request",
}
REFERENCE_TABLES = {"expert": "expert", "org": "org", "dept": "dept", "status_def": "status_def"}

SNAPSHOT_ATTR = {
    "participant": "participants", "expert": "experts", "org": "orgs", "dept": "depts",
    "stay_record": "stays", "checkin_record": "checkins", "arrival_plan": "arrivals",
    "contact_log": "contacts", "release_record": "releases", "room_status": "room_statuses",
    "lodging_pref": "prefs", "lodging_assignment": "assignments", "room_type": "room_types",
    "room": "rooms", "task": "tasks",
    "roommate_request": "roommate_requests", "status_def": "status_defs",
}


def _load(raw: str | None) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return raw


def _current_table(conn, table: str, conference_id: str | None, scoped: bool) -> list[dict]:
    if scoped:
        rows = conn.execute(f"SELECT * FROM {table} WHERE conference_id=?", (conference_id,)).fetchall()
    else:
        rows = conn.execute(f"SELECT * FROM {table}").fetchall()
    return [dict(r) for r in rows]


def _versions_at(conn, seq: int) -> dict[str, list[dict]]:
    rows = conn.execute(
        """SELECT obj_type, obj_id, state_json, is_delete, valid_from_seq, version_id
           FROM obj_version WHERE valid_from_seq <= ?
           ORDER BY valid_from_seq, version_id""",
        (seq,),
    ).fetchall()
    latest: dict[tuple[str, str], dict] = {}
    for row in rows:
        latest[(row["obj_type"], row["obj_id"])] = dict(row)
    grouped: dict[str, list[dict]] = {}
    for (obj_type, obj_id), row in latest.items():
        if row["is_delete"]:
            continue
        state = _load(row["state_json"])
        if not isinstance(state, dict):
            continue
        state = {**state}
        state.setdefault("_obj_id", obj_id)
        state.setdefault("_valid_from_seq", row["valid_from_seq"])
        grouped.setdefault(obj_type, []).append(state)
    return grouped


def _filter_conf(rows: list[dict], conference_id: str | None) -> list[dict]:
    if not conference_id:
        return rows
    return [r for r in rows if r.get("conference_id") in (conference_id, None)]


@dataclass
class Snapshot:
    conference_id: str
    seq: int
    as_of: str
    is_history: bool
    conference: dict
    participants: list[dict] = field(default_factory=list)
    experts: list[dict] = field(default_factory=list)
    orgs: list[dict] = field(default_factory=list)
    depts: list[dict] = field(default_factory=list)
    prefs: list[dict] = field(default_factory=list)
    assignments: list[dict] = field(default_factory=list)
    rooms: list[dict] = field(default_factory=list)
    room_types: list[dict] = field(default_factory=list)
    stays: list[dict] = field(default_factory=list)
    checkins: list[dict] = field(default_factory=list)
    arrivals: list[dict] = field(default_factory=list)
    contacts: list[dict] = field(default_factory=list)
    releases: list[dict] = field(default_factory=list)
    tasks: list[dict] = field(default_factory=list)
    room_statuses: list[dict] = field(default_factory=list)
    status_defs: list[dict] = field(default_factory=list)
    discrepancies: list[dict] = field(default_factory=list)
    roommate_requests: list[dict] = field(default_factory=list)
    field_defs: list[dict] = field(default_factory=list)
    custom_values: dict = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)
    event_items: list[dict] = field(default_factory=list)

    def active_participants(self) -> list[dict]:
        return [p for p in self.participants if not p.get("is_void")]

    def pref_of(self, participant_id: str) -> dict | None:
        return next((p for p in self.prefs if p.get("participant_id") == participant_id
                     and p.get("status", "active") == "active"), None)

    def assignment_of(self, participant_id: str) -> dict | None:
        rows = [a for a in self.assignments if a.get("participant_id") == participant_id
                and a.get("status") not in ("cancelled", "released")]
        return rows[0] if rows else None

    def room_of(self, room_id: str) -> dict | None:
        return next((r for r in self.rooms if r.get("room_id") == room_id or r.get("_obj_id") == room_id), None)

    def room_type_of(self, room_type_id: str) -> dict | None:
        return next((t for t in self.room_types
                     if t.get("room_type_id") == room_type_id or t.get("_obj_id") == room_type_id), None)

    def assignments_in_room(self, room_id: str) -> list[dict]:
        return [a for a in self.assignments if a.get("room_id") == room_id
                and a.get("status") not in ("cancelled", "released")]

    def active_stays(self) -> list[dict]:
        return [s for s in self.stays if s.get("status", "active") == "active"]

    def active_checkins(self) -> list[dict]:
        return [c for c in self.checkins if c.get("status", "active") == "active"]

    def open_tasks(self) -> list[dict]:
        return [t for t in self.tasks if t.get("status") not in ("done", "cancelled")]

    def open_discrepancies(self) -> list[dict]:
        return [d for d in self.discrepancies if d.get("status") == "open"]

    def person_id(self, row: dict, key: str = "participant_id") -> str | None:
        return row.get(key) or row.get("_obj_id")

    id_of = person_id


def _conf(conn, conference_id: str) -> dict:
    row = conn.execute("SELECT * FROM conference WHERE conference_id=?", (conference_id,)).fetchone()
    if not row:
        raise LookupError("会议不存在")
    return dict(row)


def snapshot_current(conn, conference_id: str) -> Snapshot:
    conf = _conf(conn, conference_id)
    snap = Snapshot(conference_id=conference_id, seq=0,
                    as_of=datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                    is_history=False, conference=conf)
    for key, table in CONFERENCE_TABLES.items():
        setattr(snap, SNAPSHOT_ATTR.get(key, key), _current_table(conn, table, conference_id, True))
    for key, table in REFERENCE_TABLES.items():
        setattr(snap, SNAPSHOT_ATTR.get(key, key), _current_table(conn, table, None, False))
    snap.discrepancies = [dict(r) for r in conn.execute(
        "SELECT * FROM discrepancy WHERE conference_id=?", (conference_id,)).fetchall()]
    snap.field_defs = [dict(r) for r in conn.execute(
        "SELECT * FROM field_def WHERE is_active=1 AND (scope='global' OR conference_id=?)",
        (conference_id,)).fetchall()]
    snap.custom_values = {}
    for row in conn.execute(
            """SELECT fv.owner_id, fv.field_id, fv.value_json, fv.updated_seq FROM field_value fv
               JOIN participant p ON p.participant_id=fv.owner_id
               WHERE p.conference_id=? AND fv.owner_type='participant'""", (conference_id,)).fetchall():
        snap.custom_values.setdefault(row["owner_id"], {})[row["field_id"]] = _load(row["value_json"])
    snap.events = [dict(r) for r in conn.execute(
        "SELECT * FROM change_event WHERE conference_id=? OR conference_id IS NULL ORDER BY seq",
        (conference_id,)).fetchall()]
    snap.event_items = [dict(r) for r in conn.execute(
        """SELECT i.* FROM change_item i JOIN change_event e ON e.event_id=i.event_id
           WHERE e.conference_id=? OR e.conference_id IS NULL ORDER BY i.seq""",
        (conference_id,)).fetchall()]
    row = conn.execute("SELECT COALESCE(MAX(seq),0) AS s FROM change_event").fetchone()
    snap.seq = int(row["s"] or 0)
    return snap


def seq_for_time(conn, at: str) -> int:
    if not str(at or "").strip():
        raise ValueError("必须指定历史时点")
    seq = int(seq_at_time(conn, at))
    if seq <= 0:
        raise ValueError("该时间点之前没有可还原的历史记录")
    return seq


def snapshot_at(conn, conference_id: str, *, at: str | None = None, seq: int | None = None) -> Snapshot:
    """按真实版本记录还原某个时点；未传 seq 时按时间转换为事件序号。"""
    if seq is None:
        seq = seq_for_time(conn, at or "")
    conf = _conf(conn, conference_id)
    conf_state = _state_at_type(conn, "conference", conference_id, seq) or conf
    snap = Snapshot(conference_id=conference_id, seq=seq,
                    as_of=at or _time_of_seq(conn, seq), is_history=True, conference=conf_state)
    grouped = _versions_at(conn, seq)
    mapping = SNAPSHOT_ATTR
    for obj_type in CONFERENCE_TABLES:
        rows = _filter_conf(grouped.get(obj_type, []), conference_id)
        setattr(snap, mapping.get(obj_type, obj_type), rows)
    for obj_type in REFERENCE_TABLES:
        setattr(snap, mapping.get(obj_type, obj_type), grouped.get(obj_type, []))
    snap.discrepancies = _filter_conf(grouped.get("discrepancy", []), conference_id)
    snap.field_defs = [dict(r) for r in conn.execute(
        "SELECT * FROM field_def WHERE is_active=1 AND (scope='global' OR conference_id=?)",
        (conference_id,)).fetchall()]
    snap.custom_values = {}
    pids = {p.get("participant_id") for p in snap.participants}
    for row in conn.execute(
            "SELECT owner_id, field_id, value_json FROM field_value WHERE owner_type='participant' AND updated_seq<=?",
            (seq,)).fetchall():
        if row["owner_id"] in pids:
            snap.custom_values.setdefault(row["owner_id"], {})[row["field_id"]] = _load(row["value_json"])
    snap.events = [dict(r) for r in conn.execute(
        """SELECT * FROM change_event WHERE seq<=? AND (conference_id=? OR conference_id IS NULL)
           ORDER BY seq""", (seq, conference_id)).fetchall()]
    snap.event_items = [dict(r) for r in conn.execute(
        """SELECT i.* FROM change_item i JOIN change_event e ON e.event_id=i.event_id
           WHERE e.seq<=? AND (e.conference_id=? OR e.conference_id IS NULL) ORDER BY i.seq""",
        (seq, conference_id)).fetchall()]
    # 历史时点房间仍按 room_id 对齐
    for room in snap.rooms:
        room.setdefault("room_id", room.get("_obj_id"))
    for rt in snap.room_types:
        rt.setdefault("room_type_id", rt.get("_obj_id"))
    for p in snap.participants:
        p.setdefault("participant_id", p.get("_obj_id"))
    for a in snap.assignments:
        a.setdefault("assignment_id", a.get("_obj_id"))
    for s in snap.stays:
        s.setdefault("stay_id", s.get("_obj_id"))
    for c in snap.checkins:
        c.setdefault("checkin_id", c.get("_obj_id"))
    for t in snap.tasks:
        t.setdefault("task_id", t.get("_obj_id"))
    for r in snap.releases:
        r.setdefault("release_id", r.get("_obj_id"))
    for rs in snap.room_statuses:
        rs.setdefault("room_id", rs.get("_obj_id"))
    return snap


def _state_at_type(conn, obj_type: str, obj_id: str, seq: int) -> dict | None:
    row = conn.execute(
        """SELECT state_json, is_delete FROM obj_version WHERE obj_type=? AND obj_id=? AND valid_from_seq<=?
           ORDER BY valid_from_seq DESC LIMIT 1""", (obj_type, obj_id, seq)).fetchone()
    if not row or row["is_delete"]:
        return None
    return _load(row["state_json"])


def _time_of_seq(conn, seq: int) -> str:
    row = conn.execute("SELECT recorded_at FROM change_event WHERE seq=?", (seq,)).fetchone()
    return row["recorded_at"] if row else ""

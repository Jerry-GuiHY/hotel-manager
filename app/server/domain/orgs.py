"""永久单位数据库：省份—单位—学院/部门，别名辅助匹配。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3

from ..core.events import current_state, register_applier, write_event
from ..core.ids import uuid7


def normalize(text: str | None) -> str:
    raw = (text or "").strip().lower()
    return re.sub(r"[\s\-—–_·,，。.、（）()【】\[\]]+", "", raw)


def _alias_id(org_id: str, norm: str) -> str:
    return "als_" + hashlib.sha1(f"{org_id}|{norm}".encode()).hexdigest()[:16]


def _origin_event(conn, obj_type, obj_id):
    row = conn.execute(
        "SELECT origin_event_id FROM obj_version WHERE obj_type=? AND obj_id=? ORDER BY valid_from_seq ASC LIMIT 1",
        (obj_type, obj_id),
    ).fetchone()
    return row["origin_event_id"] if row else None


def _apply(conn: sqlite3.Connection, obj_id: str, state: dict | None, is_delete: bool, seq: int) -> None:
    from ..db import now_iso

    if is_delete or state is None:
        conn.execute("DELETE FROM org_alias WHERE org_id=?", (obj_id,))
        conn.execute("DELETE FROM org WHERE org_id=?", (obj_id,))
        return
    stamp = now_iso()
    conn.execute(
        """INSERT INTO org (org_id, standard_name, province, city, org_type, parent_id, contact, phone, note, is_active,
                             created_at, updated_at, created_event_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(org_id) DO UPDATE SET
             standard_name=excluded.standard_name, province=excluded.province, city=excluded.city,
             org_type=excluded.org_type, parent_id=excluded.parent_id, contact=excluded.contact,
             phone=excluded.phone, note=excluded.note, is_active=excluded.is_active, updated_at=excluded.updated_at""",
        (
            obj_id, state.get("standard_name"), state.get("province"), state.get("city"), state.get("org_type"),
            state.get("parent_id"), state.get("contact"), state.get("phone"), state.get("note"),
            int(bool(state.get("is_active", True))), stamp, stamp, _origin_event(conn, "org", obj_id),
        ),
    )
    conn.execute("DELETE FROM org_alias WHERE org_id=?", (obj_id,))
    for item in state.get("aliases") or []:
        alias = str(item.get("alias") or "").strip()
        if not alias:
            continue
        norm = normalize(alias)
        conn.execute(
            "INSERT OR REPLACE INTO org_alias (alias_id, org_id, alias, norm, source, created_at) VALUES (?,?,?,?,?,?)",
            (_alias_id(obj_id, norm), obj_id, alias, norm, item.get("source"), stamp),
        )


register_applier("org", _apply)


def _state_from_row(conn, row) -> dict:
    aliases = [
        {"alias": item["alias"], "source": item["source"]}
        for item in conn.execute("SELECT alias, source FROM org_alias WHERE org_id=? ORDER BY alias", (row["org_id"],))
    ]
    return {
        "standard_name": row["standard_name"], "province": row["province"], "city": row["city"],
        "org_type": row["org_type"], "parent_id": row["parent_id"], "contact": row["contact"],
        "phone": row["phone"], "note": row["note"], "is_active": bool(row["is_active"]), "aliases": aliases,
    }


def create(conn, payload: dict, *, device_id: str, operator: str | None) -> dict:
    name = str(payload.get("standard_name") or "").strip()
    if not name:
        raise ValueError("单位标准名称不能为空")
    state = {
        "standard_name": name,
        "province": (payload.get("province") or "").strip() or None,
        "city": (payload.get("city") or "").strip() or None,
        "org_type": (payload.get("org_type") or "").strip() or None,
        "parent_id": payload.get("parent_id") or None,
        "contact": (payload.get("contact") or "").strip() or None,
        "phone": (payload.get("phone") or "").strip() or None,
        "note": (payload.get("note") or "").strip() or None,
        "is_active": True,
        "aliases": [{"alias": str(a).strip(), "source": "手工录入"} for a in (payload.get("aliases") or []) if str(a).strip()],
    }
    oid = uuid7()
    event = write_event(
        conn, event_type="org_create", category="org",
        mutations=[{"obj_type": "org", "obj_id": oid, "state": state}],
        device_id=device_id, operator=operator, source_type="界面新建",
        description=f"新增单位：{name}",
    )
    return {"org_id": oid, "event": event}


def update(conn, org_id: str, payload: dict, *, device_id: str, operator: str | None, audit: dict) -> dict:
    before = current_state(conn, "org", org_id)
    if not before:
        raise LookupError("单位不存在")
    after = dict(before)
    for key in ("standard_name", "province", "city", "org_type", "parent_id", "contact", "phone", "note", "is_active"):
        if key in payload:
            after[key] = payload[key]
    if "aliases" in payload:
        after["aliases"] = [{"alias": str(a).strip(), "source": "手工维护"} for a in payload["aliases"] if str(a).strip()]
    if not str(after.get("standard_name") or "").strip():
        raise ValueError("单位标准名称不能为空")
    event = write_event(
        conn, event_type="org_update", category="org",
        mutations=[{"obj_type": "org", "obj_id": org_id, "state": after}],
        device_id=device_id, operator=operator, require_reason=True, **audit,
    )
    return {"event": event, "org": after}


def add_alias(conn, org_id: str, alias: str, *, source: str | None, confirm: bool,
              device_id: str, operator: str | None, audit: dict) -> dict:
    alias = (alias or "").strip()
    if not alias:
        raise ValueError("别名不能为空")
    norm = normalize(alias)
    conflict = [
        dict(row) for row in conn.execute(
            """SELECT o.org_id, o.standard_name FROM org_alias a JOIN org o ON o.org_id = a.org_id
               WHERE a.norm = ? AND a.org_id <> ?""",
            (norm, org_id),
        ).fetchall()
    ]
    if conflict and not confirm:
        return {"conflict": conflict, "added": False}
    before = current_state(conn, "org", org_id)
    if not before:
        raise LookupError("单位不存在")
    aliases = list(before.get("aliases") or [])
    if not any(normalize(a["alias"]) == norm for a in aliases):
        aliases.append({"alias": alias, "source": source or "手工录入"})
    after = dict(before, aliases=aliases)
    event = write_event(
        conn, event_type="org_alias_add", category="org",
        mutations=[{"obj_type": "org", "obj_id": org_id, "state": after}],
        device_id=device_id, operator=operator, require_reason=True, **audit,
    )
    return {"conflict": [], "added": True, "event": event}


def list_all(conn, province: str = "", q: str = "") -> list[dict]:
    sql = """SELECT o.*,
                    (SELECT COUNT(*) FROM expert e WHERE e.org_id=o.org_id AND e.is_active=1) AS expert_count,
                    (SELECT COUNT(*) FROM dept d WHERE d.org_id=o.org_id AND d.is_active=1) AS dept_count
             FROM org o WHERE o.is_active=1"""
    params: list = []
    if province:
        sql += " AND o.province = ?"
        params.append(province)
    if q:
        sql += " AND (o.standard_name LIKE ? OR EXISTS (SELECT 1 FROM org_alias a WHERE a.org_id=o.org_id AND a.alias LIKE ?))"
        params += [f"%{q}%", f"%{q}%"]
    sql += " ORDER BY o.province, o.standard_name"
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def detail(conn, org_id: str) -> dict:
    row = conn.execute("SELECT * FROM org WHERE org_id=?", (org_id,)).fetchone()
    if not row:
        raise LookupError("单位不存在")
    state = _state_from_row(conn, row)
    depts = [
        dict(item) for item in conn.execute(
            "SELECT dept_id, name, alias_json, is_active FROM dept WHERE org_id=? ORDER BY name", (org_id,)
        ).fetchall()
    ]
    for dept in depts:
        dept["aliases"] = json.loads(dept.pop("alias_json") or "[]")
        dept["is_active"] = bool(dept["is_active"])
    return {
        "org_id": org_id, **state, "depts": depts,
        "expert_count": conn.execute("SELECT COUNT(*) c FROM expert WHERE org_id=? AND is_active=1", (org_id,)).fetchone()["c"],
    }


def provinces(conn) -> list[str]:
    return [row["province"] for row in conn.execute(
        "SELECT DISTINCT province FROM org WHERE province IS NOT NULL AND province <> '' ORDER BY province"
    ).fetchall()]


# ---- 部门 ----

def _apply_dept(conn: sqlite3.Connection, obj_id: str, state: dict | None, is_delete: bool, seq: int) -> None:
    from ..db import now_iso

    if is_delete or state is None:
        conn.execute("DELETE FROM dept WHERE dept_id=?", (obj_id,))
        return
    stamp = now_iso()
    conn.execute(
        """INSERT INTO dept (dept_id, org_id, name, alias_json, is_active, created_at, updated_at, created_event_id)
           VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(dept_id) DO UPDATE SET name=excluded.name, alias_json=excluded.alias_json,
             is_active=excluded.is_active, updated_at=excluded.updated_at""",
        (obj_id, state.get("org_id"), state.get("name"), json.dumps(state.get("aliases") or [], ensure_ascii=False),
         int(bool(state.get("is_active", True))), stamp, stamp, _origin_event(conn, "dept", obj_id)),
    )


register_applier("dept", _apply_dept)


def create_dept(conn, org_id: str, name: str, aliases: list[str], *, device_id: str, operator: str | None,
                source_type: str = "界面新建") -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("部门名称不能为空")
    if not conn.execute("SELECT 1 FROM org WHERE org_id=?", (org_id,)).fetchone():
        raise ValueError("所属单位不存在")
    did = uuid7()
    state = {"org_id": org_id, "name": name, "aliases": [a for a in aliases if str(a).strip()], "is_active": True}
    event = write_event(
        conn, event_type="dept_create", category="org",
        mutations=[{"obj_type": "dept", "obj_id": did, "state": state}],
        device_id=device_id, operator=operator, source_type=source_type,
        description=f"新增部门：{name}",
    )
    return {"dept_id": did, "event": event}


def update_dept(conn, dept_id: str, payload: dict, *, device_id: str, operator: str | None, audit: dict) -> dict:
    before = current_state(conn, "dept", dept_id)
    if not before:
        raise LookupError("部门不存在")
    after = dict(before)
    if "name" in payload:
        after["name"] = str(payload["name"]).strip()
    if "aliases" in payload:
        after["aliases"] = [a for a in payload["aliases"] if str(a).strip()]
    if "is_active" in payload:
        after["is_active"] = bool(payload["is_active"])
    if not after.get("name"):
        raise ValueError("部门名称不能为空")
    event = write_event(
        conn, event_type="dept_update", category="org",
        mutations=[{"obj_type": "dept", "obj_id": dept_id, "state": after}],
        device_id=device_id, operator=operator, require_reason=True, **audit,
    )
    return {"event": event, "dept": after}

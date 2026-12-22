"""P3 补充验收：300–500 人、248 间房的真实会议规模求解验证。

只作为测试场景，房型与数量不写入程序默认业务规则。
输出：docs/P4_规模测试结果.json
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from contextlib import closing
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.server.config import load_paths  # noqa: E402
from app.server.core.identity import ensure_identity  # noqa: E402
from app.server.db import connect, init_and_migrate  # noqa: E402
from app.server.main import create_app  # noqa: E402

AUDIT = {"reason_type": "规模测试", "reason_text": "P3 补充 300–500 人规模验证", "requested_by": "测试员",
         "source_type": "自动化规模测试", "description": "248 间房规模求解"}

ROOM_TYPES = [
    ("普通单间", "SGL", 1, 29),
    ("普通标间", "STD", 2, 70),
    ("豪华单间", "DLX", 1, 56),
    ("豪华标间", "DXT", 2, 74),
    ("套间", "STE", 1, 19),
]


def main(people_count=400):
    tmp = tempfile.TemporaryDirectory(prefix="p4_scale_")
    paths = load_paths(root=ROOT, data_dir=str(Path(tmp.name) / "data"))
    init_and_migrate(paths.db, paths.migrations, paths.backups)
    with closing(connect(paths.db)) as conn:
        ensure_identity(conn, paths, operator="规模测试")
    app = create_app(paths, {"port": 0, "device_id": "scale", "pid": 1})
    client = TestClient(app)
    assert client.put("/api/system/operator", json={"name": "测试员", "role": "规模测试"}).status_code == 200

    def ok(resp):
        assert resp.status_code == 200, resp.text
        return resp.json()

    cid = ok(client.post("/api/conferences", json={
        "name": "P4 规模测试会议", "start_date": "2026-12-10", "end_date": "2026-12-12",
        "stay_start": "2026-12-10", "stay_end": "2026-12-12"}))["conference_id"]
    type_ids = {}
    for name, code, cap, count in ROOM_TYPES:
        rt = ok(client.post(f"/api/conferences/{cid}/room-types", json={
            "code": code, "name": name, "max_occupancy": cap, "sort_order": len(type_ids) + 1}))["room_type_id"]
        type_ids[name] = rt
        for _ in range(count):
            ok(client.post(f"/api/conferences/{cid}/rooms", json={
                "room_type_id": rt, "hotel": "测试酒店", "building": "A", "max_occupancy": cap,
                "stay_start": "2026-12-10", "stay_end": "2026-12-12"}))
    rooms_total = sum(x[3] for x in ROOM_TYPES)
    beds_total = sum(x[2] * x[3] for x in ROOM_TYPES)

    people = []
    for i in range(people_count):
        gender = "male" if i % 2 == 0 else "female"
        expert = ok(client.post("/api/experts", json={
            "name": f"规模人员{i + 1:03d}", "gender": gender, "phone": f"1370000{i:04d}",
            "org_name": f"测试单位{i % 20:02d}", "position": "教授", "province": ["江苏", "浙江", "北京", "上海"][i % 4]}))["expert_id"]
        pid = ok(client.post(f"/api/conferences/{cid}/participants", json={"expert_id": expert}))["participant_id"]
        must_single = i < 40
        two_days = i % 4 == 0
        priorities = []
        if must_single:
            priorities = [{"room_type_id": type_ids[n], "occupancy": "single"} for n in ("普通单间", "豪华单间", "套间")]
            rejections = [{"room_type_id": type_ids[n]} for n in ("普通标间", "豪华标间")]
        else:
            priorities = ([{"room_type_id": type_ids["普通单间"], "occupancy": "single"},
                           {"room_type_id": type_ids["豪华单间"], "occupancy": "single"},
                           {"room_type_id": type_ids["套间"], "occupancy": "single"}] +
                          [{"room_type_id": type_ids["普通标间"], "occupancy": "shared"},
                           {"room_type_id": type_ids["豪华标间"], "occupancy": "shared"}])
            rejections = []
        ok(client.put(f"/api/participants/{pid}/lodging-preference", json={
            "needs_lodging": True, "single_preference": "prefer_single" if not must_single else "must_single",
            "accept_share": not must_single, "priorities": priorities, "rejects": rejections,
            "stay_start": "2026-12-10", "stay_end": "2026-12-11" if two_days else "2026-12-12", **AUDIT}))
        people.append({"pid": pid, "name": f"规模人员{i + 1:03d}", "gender": gender,
                       "must_single": must_single, "two_days": two_days})

    # 指定合住：10 对同性双方确认
    shareable_males = [p for p in people[40:] if p["gender"] == "male" and not p["must_single"]]
    for k in range(10):
        a = shareable_males[k * 2]
        b = shareable_males[k * 2 + 1]
        req = ok(client.post(f"/api/conferences/{cid}/roommate-requests", json={
            "requester_id": a["pid"], "target_id": b["pid"], "note": "规模测试指定合住"}))
        ok(client.post(f"/api/roommate-requests/{req['request_id']}/status",
                       json={"status": "confirmed", **AUDIT}))

    # 部分人员取消住宿（减少需求，构造紧张但不至于完全无解）
    for p in people[380:390]:
        ok(client.post(f"/api/participants/{p['pid']}/status", json={
            "dimension": "lodging", "code": "self", **AUDIT}))

    t0 = time.perf_counter()
    run = ok(client.post(f"/api/conferences/{cid}/lodging/allocation/preview",
                         json={"scope": "all", "params": {"time_limit": 30}}))
    elapsed = round(time.perf_counter() - t0, 2)
    result = run["result"]
    summary = result.get("summary") or {}
    assigned = len(result.get("assignments", []))
    unassigned = len(result.get("unassigned", []))
    status = result.get("status")

    # 约束校验在正式写入后直接查库执行，确保校验的是实际落库结果
    problems = []

    self_lodging = len([p for p in people[380:390]])
    out = {
        "people": people_count,
        "lodging_required": people_count - self_lodging,
        "self_lodging": self_lodging,
        "rooms": rooms_total,
        "beds": beds_total,
        "solve_seconds": elapsed,
        "status": status,
        "max_assigned_proven": summary.get("max_assigned_proven"),
        "assigned": assigned,
        "unassigned": unassigned,
        "best_bound": summary.get("assigned_upper_bound"),
        "theoretical_bed_bound": beds_total,
        "constraint_problems": problems,
        "unassigned_sample": result["unassigned"][:10],
        "layers": result.get("layers"),
        "run_id": run["run_id"],
    }
    # 应用、锁定、临时新增、局部重新分配
    if status in ("optimal", "feasible"):
        ok(client.post(f"/api/lodging/allocation/runs/{run['run_id']}/apply", json=AUDIT))
        problems = validate(paths.db, cid, run["run_id"])
        out["constraint_problems"] = problems
        assignments = ok(client.get(f"/api/conferences/{cid}/lodging/assignments"))["items"]
        for a in assignments[:40]:
            ok(client.post(f"/api/participants/{a['participant_id']}/lodging/lock",
                           json={"conference_id": cid, "locked": True, **AUDIT}))
        extra = []
        for i in range(20):
            expert = ok(client.post("/api/experts", json={
                "name": f"临时新增{i + 1:02d}", "gender": "male" if i % 2 == 0 else "female",
                "phone": f"1360000{i:04d}", "org_name": "临时单位", "province": "江苏"}))["expert_id"]
            pid = ok(client.post(f"/api/conferences/{cid}/participants", json={"expert_id": expert}))["participant_id"]
            ok(client.put(f"/api/participants/{pid}/lodging-preference", json={
                "needs_lodging": True, "single_preference": "no_preference", "accept_share": True,
                "priorities": [{"room_type_id": type_ids["普通标间"], "occupancy": "shared"}], "rejects": [],
                "stay_start": "2026-12-10", "stay_end": "2026-12-12", **AUDIT}))
            extra.append(pid)
        t1 = time.perf_counter()
        local = ok(client.post(f"/api/conferences/{cid}/lodging/allocation/preview",
                               json={"scope": "unassigned", "params": {"time_limit": 20}}))
        local_seconds = round(time.perf_counter() - t1, 2)
        out["after_lock_add"] = {
            "new_people": len(extra), "locked": len(assignments[:40]),
            "status": local["result"]["status"], "solve_seconds": local_seconds,
            "assigned": len(local["result"]["assignments"]),
            "unassigned": len(local["result"]["unassigned"]),
            "max_assigned_proven": (local["result"].get("summary") or {}).get("max_assigned_proven"),
            "assigned_upper_bound": (local["result"].get("summary") or {}).get("assigned_upper_bound"),
        }
        # 局部重新分配：仅选中 10 名未锁定人员
        unlocked = [a["participant_id"] for a in assignments[40:60]]
        t2 = time.perf_counter()
        local2 = ok(client.post(f"/api/conferences/{cid}/lodging/allocation/preview",
                                json={"scope": "selected", "selected": unlocked,
                                      "params": {"time_limit": 15}}))
        out["selected_reallocation"] = {
            "selected": len(unlocked), "status": local2["result"]["status"],
            "solve_seconds": round(time.perf_counter() - t2, 2),
            "assigned": len(local2["result"]["assignments"]),
        }
    docs = ROOT / "docs"
    docs.mkdir(exist_ok=True)
    (docs / "P4_规模测试结果.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    tmp.cleanup()


def validate(db_path, cid, run_id=None):
    problems = []
    conf = None
    with closing(connect(db_path)) as conn:
        conf = conn.execute("SELECT * FROM conference WHERE conference_id=?", (cid,)).fetchone()
        rows = conn.execute(
            """SELECT a.*, r.max_occupancy, r.reserved_beds, r.status AS room_status, p.gender
               FROM lodging_assignment a JOIN room r ON r.room_id=a.room_id
               JOIN participant p ON p.participant_id=a.participant_id
               WHERE a.conference_id=? AND a.status<>'cancelled'""", (cid,)).fetchall()
        seen = {}
        for row in rows:
            seen[row["participant_id"]] = seen.get(row["participant_id"], 0) + 1
        for pid, count in seen.items():
            if count > 1:
                problems.append(f"人员 {pid} 存在 {count} 条有效安排")
        by_room_day = {}
        for row in rows:
            if row["room_status"] in ("unavailable", "locked"):
                problems.append(f"房间 {row['room_id']} 状态 {row['room_status']} 仍有安排")
            start = row["stay_start"] or conf["stay_start"]
            end = row["stay_end"] or conf["stay_end"]
            d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
            for i in range((d1 - d0).days + 1):
                day = (d0.fromordinal(d0.toordinal() + i)).isoformat()
                by_room_day.setdefault((row["room_id"], day), []).append(row)
        for (rid, day), items in by_room_day.items():
            cap = int(items[0]["max_occupancy"]) - int(items[0]["reserved_beds"] or 0)
            if len(items) > cap:
                problems.append(f"房间 {rid} 在 {day} 超额：{len(items)}/{cap}")
            genders = {x["gender"] for x in items}
            if len(genders) > 1:
                problems.append(f"房间 {rid} 在 {day} 混住性别：{genders}")
            if any(x["occupancy_mode"] == "exclusive" for x in items) and len(items) > 1:
                problems.append(f"房间 {rid} 在 {day} 独占却有多人")
        if run_id:
            run = conn.execute("SELECT * FROM allocation_run WHERE run_id=?", (run_id,)).fetchone()
            if not run:
                problems.append("求解记录不存在")
    return problems


if __name__ == "__main__":
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 400
    main(count)

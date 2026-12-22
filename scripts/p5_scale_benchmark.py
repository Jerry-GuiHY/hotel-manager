"""P5 规模基准：520 人、3 家酒店、2 组入住日期、80 个锁定组合。"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.server.config import APP_VERSION, TARGET_SCHEMA_VERSION, load_paths  # noqa: E402
from app.server.core.identity import ensure_identity  # noqa: E402
from app.server.db import connect, init_and_migrate  # noqa: E402
from app.server.main import create_app  # noqa: E402

AUDIT = {"reason_type": "P5 规模基准", "reason_text": "520 人多酒店多日期锁定组合",
         "requested_by": "测试员", "source_type": "自动化基准", "description": "P5 规模与性能基准"}
PEOPLE = 520
HOTELS = ["扬州会议中心", "江都宾馆", "瘦西湖度假酒店"]
TYPES = [("普通单间", "SGL", 1, 30), ("普通标间", "STD", 2, 65), ("套间", "STE", 2, 10)]


def main():
    tmp = tempfile.TemporaryDirectory(prefix="p5_scale_")
    paths = load_paths(root=ROOT, data_dir=str(Path(tmp.name) / "data"))
    init_and_migrate(paths.db, paths.migrations, paths.backups)
    with closing(connect(paths.db)) as conn:
        ensure_identity(conn, paths, operator="规模测试")
    client = TestClient(create_app(paths, {"port": 0, "device_id": "p5scale", "pid": 1}))
    assert client.put("/api/system/operator", json={"name": "测试员", "role": "规模测试"}).status_code == 200

    def ok(resp):
        assert resp.status_code == 200, resp.text
        return resp.json()

    cid = ok(client.post("/api/conferences", json={
        "name": "P5 520 人规模基准会议", "start_date": "2026-12-10", "end_date": "2026-12-12",
        "stay_start": "2026-12-10", "stay_end": "2026-12-12"}))["conference_id"]
    type_ids = {}
    for name, code, cap, count in TYPES:
        type_ids[name] = ok(client.post(f"/api/conferences/{cid}/room-types", json={
            "code": code, "name": name, "max_occupancy": cap, "sort_order": len(type_ids) + 1}))["room_type_id"]
    rooms = {name: [] for name in type_ids}
    for hotel in HOTELS:
        for name, code, cap, count in TYPES:
            for i in range(count):
                r = ok(client.post(f"/api/conferences/{cid}/rooms", json={
                    "room_type_id": type_ids[name], "hotel": hotel, "building": code,
                    "room_no": f"{code}-{i + 1:03d}", "max_occupancy": cap,
                    "stay_start": "2026-12-10", "stay_end": "2026-12-11" if name == "套间" else "2026-12-12"}))
                rooms[name].append(r["room_id"])
    beds = sum(cap * count * len(HOTELS) for _, _, cap, count in TYPES)
    room_count = sum(count * len(HOTELS) for _, _, _, count in TYPES)

    people = []
    setup0 = time.perf_counter()
    for i in range(PEOPLE):
        expert = ok(client.post("/api/experts", json={
            "name": f"基准人员{i + 1:03d}", "gender": "male" if i % 2 == 0 else "female",
            "phone": f"1370000{i:04d}", "org_name": f"基准单位{i % 30:02d}", "position": "教授",
            "province": ["江苏", "浙江", "北京", "上海", "安徽"][i % 5]}))["expert_id"]
        pid = ok(client.post(f"/api/conferences/{cid}/participants", json={"expert_id": expert}))["participant_id"]
        self_lodging = i >= PEOPLE - 20
        single = i < 100
        end = "2026-12-11" if i % 4 == 0 else "2026-12-12"
        pref = {"needs_lodging": not self_lodging, "single_preference": "must_single" if single else "prefer_single",
                "accept_share": not single,
                "priorities": ([{"room_type_id": type_ids["普通单间"], "occupancy": "single"},
                                {"room_type_id": type_ids["套间"], "occupancy": "single"}] if single else
                               [{"room_type_id": type_ids["普通标间"], "occupancy": "shared"},
                                {"room_type_id": type_ids["套间"], "occupancy": "shared"},
                                {"room_type_id": type_ids["普通单间"], "occupancy": "single"}]),
                "rejects": [], "stay_start": "2026-12-10", "stay_end": end, **AUDIT}
        ok(client.put(f"/api/participants/{pid}/lodging-preference", json=pref))
        if self_lodging:
            ok(client.post(f"/api/participants/{pid}/status", json={"dimension": "lodging", "code": "self", **AUDIT}))
        people.append(pid)

    # 80 个锁定组合：40 个单间 + 40 个标间（各 1 人独占），跨 3 家酒店
    locked = 0
    for i in range(40):
        rid = rooms["普通单间"][i]
        ok(client.post(f"/api/participants/{people[i]}/lodging/assign", json={
            "conference_id": cid, "room_id": rid, "mode": "exclusive", "locked": True, **AUDIT}))
        locked += 1
    for j in range(40):
        rid = rooms["普通标间"][j]
        ok(client.post(f"/api/participants/{people[40 + j]}/lodging/assign", json={
            "conference_id": cid, "room_id": rid, "mode": "exclusive", "locked": True, **AUDIT}))
        locked += 1
    setup_seconds = round(time.perf_counter() - setup0, 2)

    t = time.perf_counter()
    report = ok(client.post(f"/api/conferences/{cid}/reports/preview",
                            json={"code": "lodging_master", "params": {"scope": "all", "fields": []}}))
    report_seconds = round(time.perf_counter() - t, 2)
    t = time.perf_counter()
    exported = ok(client.post(f"/api/conferences/{cid}/reports/export",
                              json={"code": "lodging_master", "params": {"scope": "all", "format": "xlsx"}}))
    export_seconds = round(time.perf_counter() - t, 2)

    t = time.perf_counter()
    job = ok(client.post(f"/api/conferences/{cid}/lodging/allocation/jobs",
                         json={"scope": "all", "params": {"time_limit": 60}}))
    start_latency = round(time.perf_counter() - t, 3)
    deadline = time.time() + 600
    state = job
    max_percent = 0
    while time.time() < deadline and state["status"] in ("queued", "running", "cancelling"):
        time.sleep(1)
        state = ok(client.get(f"/api/allocation/jobs/{job['job_id']}"))
        max_percent = max(max_percent, state.get("percent") or 0)
    solve_seconds = round(time.perf_counter() - t, 2)
    result = (state.get("result") or {}).get("result") or {}
    assignments = (state.get("result") or {}).get("assignment_count", 0)
    fixed_count = len(result.get("fixed") or [])
    summary = result.get("summary") or {}
    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "app_version": APP_VERSION, "schema_version": TARGET_SCHEMA_VERSION,
        "people": PEOPLE, "lodging_required": PEOPLE - 20, "self_lodging": 20,
        "hotels": len(HOTELS), "room_types": len(TYPES), "rooms": room_count, "beds": beds,
        "date_groups": 2, "locked_assignments": locked,
        "setup_seconds": setup_seconds,
        "report_preview_rows": report.get("total"), "report_preview_seconds": report_seconds,
        "excel_export_seconds": export_seconds, "excel_bytes": exported.get("size"),
        "async_start_latency_seconds": start_latency,
        "job_status": state.get("status"), "job_percent": max_percent,
        "solve_seconds": solve_seconds, "solver_status": result.get("status"),
        "max_assigned_proven": summary.get("max_assigned_proven"),
        "first_layer_feasible": summary.get("first_layer_value"),
        "final_assigned": summary.get("final_assigned"),
        "assigned_upper_bound": summary.get("assigned_upper_bound"),
        "fixed_locked": fixed_count, "assigned": assignments,
        "total_assigned": fixed_count + assignments,
        "unassigned": len(result.get("unassigned") or []),
        "layers": result.get("layers"),
        "batch_note": ("这是 P7 复跑批次；P5 历史批次的第一层可行解为 417，本次为 first_layer_feasible 值。"
                       "第一层可行解、求解上界与最终正式安排数是三个不同口径，不能相互替代。"),
        "note": "任务为异步作业；开始接口在 1 秒内返回，页面可轮询进度并安全取消。规模基准不阻止 P5 开发。",
    }
    (ROOT / "docs" / "P5_规模基准结果.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    try:
        client.close()
        tmp.cleanup()
    except OSError:
        pass  # Windows 下作业线程可能仍持有数据库句柄，临时目录留待系统清理

if __name__ == "__main__":
    main()
"""生成 P4 现场演示数据，用于界面截图与三方核查展示。

在现有开发库上新建一个独立会议，不影响其他会议数据。
用法：runtime\\python\\python.exe scripts\\p4_demo_seed.py
"""

from __future__ import annotations

import sys
import tempfile
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.server.config import load_paths  # noqa: E402
from app.server.db import connect, init_and_migrate  # noqa: E402
from app.server.main import create_app  # noqa: E402

AUDIT = {"reason_type": "补充信息", "reason_text": "P4 演示数据", "requested_by": "会务组",
         "source_type": "演示脚本", "description": "生成 P4 现场演示数据"}
NAMES = [
    "张伟", "王芳", "李强", "刘洋", "陈静", "杨帆", "赵磊", "黄敏", "周涛", "吴倩",
    "徐鹏", "孙莉", "马超", "朱琳", "胡军", "郭婷", "何平", "高雪", "林峰", "罗娜",
    "郑凯", "梁爽", "谢斌", "宋佳", "唐勇", "许薇", "韩冰", "冯波", "邓丽", "曹阳",
]
ORGS = ["扬州大学体育学院", "南京体育学院", "上海体育大学", "北京师范大学", "浙江大学教育学院", "苏州大学体育学院"]
PROVINCES = ["江苏", "江苏", "上海", "北京", "浙江", "江苏"]


def main():
    data_dir = str(ROOT / "data")
    if "--data-dir" in sys.argv:
        data_dir = sys.argv[sys.argv.index("--data-dir") + 1]
    paths = load_paths(root=ROOT, data_dir=data_dir)
    init_and_migrate(paths.db, paths.migrations, paths.backups)
    app = create_app(paths, {"port": 0, "device_id": "demo", "pid": 1})
    client = TestClient(app)
    resp = client.put("/api/system/operator", json={"name": "演示会务组", "role": "系统管理员"})
    assert resp.status_code == 200, resp.text

    def ok(resp):
        assert resp.status_code == 200, resp.text
        return resp.json()

    conf = ok(client.post("/api/conferences", json={
        "name": "2026 全国体育教育专业研讨会", "start_date": "2026-12-10", "end_date": "2026-12-12",
        "stay_start": "2026-12-10", "stay_end": "2026-12-12",
        "location": "扬州会议中心", "note": "P4 现场管理演示会议"}))
    cid = conf["conference_id"]

    org_ids = {}
    print("建立标准单位库…", flush=True)
    for i, name in enumerate(ORGS):
        org_ids[name] = ok(client.post("/api/orgs", json={
            "standard_name": name, "province": PROVINCES[i % len(PROVINCES)]}))["org_id"]

    types = {}
    print("生成房型与房源…", flush=True)
    for ti, (name, code, cap, count, psingle, pshared) in enumerate(
            [("普通单间", "SGL", 1, 8, "380", ""), ("普通标间", "STD", 2, 10, "420", "260"),
             ("豪华单间", "DLX", 1, 4, "680", "")]):
        rt = ok(client.post(f"/api/conferences/{cid}/room-types", json={
            "code": code, "name": name, "max_occupancy": cap,
            "price_single": psingle, "price_shared": pshared}))["room_type_id"]
        types[name] = rt
        floor = str(2 + ti)
        for i in range(count):
            ok(client.post(f"/api/conferences/{cid}/rooms", json={
                "room_type_id": rt, "hotel": "扬州会议中心", "building": "A" if i % 2 == 0 else "B",
                "floor": floor, "room_no": f"{floor}{i + 1:02d}",
                "max_occupancy": cap, "stay_start": "2026-12-10", "stay_end": "2026-12-12"}))

    people = []
    print("生成专家与参会人员…", flush=True)
    for i, name in enumerate(NAMES):
        org_name = ORGS[i % len(ORGS)]
        expert = ok(client.post("/api/experts", json={
            "name": name, "gender": "male" if i % 2 == 0 else "female", "phone": f"1380000{i:04d}",
            "org_id": org_ids[org_name], "position": "教授" if i % 3 else "副教授",
            "province": PROVINCES[i % len(PROVINCES)]}))["expert_id"]
        pid = ok(client.post(f"/api/conferences/{cid}/participants", json={"expert_id": expert}))["participant_id"]
        must_single = i < 6
        priorities = [{"room_type_id": types["普通单间"], "occupancy": "single"},
                      {"room_type_id": types["豪华单间"], "occupancy": "single"},
                      {"room_type_id": types["普通标间"], "occupancy": "shared"}]
        ok(client.put(f"/api/participants/{pid}/lodging-preference", json={
            "needs_lodging": True, "single_preference": "must_single" if must_single else "prefer_single",
            "accept_share": not must_single, "priorities": priorities,
            "rejects": [{"room_type_id": types["普通标间"]}] if must_single else [],
            "stay_start": "2026-12-10", "stay_end": "2026-12-12", **AUDIT}))
        people.append({"pid": pid, "name": name})

    # 两人确认自行住宿，并指定合住同一标间，用于整间释放演示
    print("设置住宿意愿与合住关系…", flush=True)
    pair_a, pair_b = people[24], people[26]
    req = ok(client.post(f"/api/conferences/{cid}/roommate-requests", json={
        "requester_id": pair_a["pid"], "target_id": pair_b["pid"], "note": "会务组安排同住"}))
    ok(client.post(f"/api/roommate-requests/{req['request_id']}/status", json={"status": "confirmed", **AUDIT}))

    print("执行智能分房…", flush=True)
    run = ok(client.post(f"/api/conferences/{cid}/lodging/allocation/preview",
                         json={"scope": "all", "params": {"time_limit": 8}}))
    assert run["result"]["status"] in ("optimal", "feasible"), run["result"]["status"]
    ok(client.post(f"/api/lodging/allocation/runs/{run['run_id']}/apply", json=AUDIT))
    assigned = ok(client.get(f"/api/conferences/{cid}/lodging/assignments"))["items"]
    by_pid = {a["participant_id"]: a for a in assigned}

    # 确认前 24 人参会
    print("设置签到、联系与入住记录…", flush=True)
    for p in people[:24]:
        ok(client.post(f"/api/participants/{p['pid']}/status", json={
            "dimension": "attendance", "code": "confirmed", "note": "已回复参会", **AUDIT}))

    # 签到：前 18 人，其中 1 人延迟到达、1 人未接电话
    checkin_ids = [p["pid"] for p in people[:18]]
    ok(client.post(f"/api/conferences/{cid}/checkin/batch", json={
        "participant_ids": checkin_ids, "checkin_at": "2026-12-10T14:30:00", **AUDIT}))
    ok(client.post(f"/api/participants/{people[18]['pid']}/arrival-plan", json={
        "expected_at": "2026-12-10T21:30:00", "delayed": True, "delay_reason": "航班延误",
        "transport_note": "MU2871", **AUDIT}))
    for idx, result in [(19, "no_answer"), (20, "waiting_feedback"), (21, "contacted")]:
        ok(client.post(f"/api/participants/{people[idx]['pid']}/contact-log", json={
            "channel": "电话", "result": result, "note": "会务组联系记录", **AUDIT}))
    ok(client.post(f"/api/participants/{people[22]['pid']}/status", json={
        "dimension": "attendance", "code": "declined", "note": "临时有公务不能到会", **AUDIT}))
    # 两人确认自行住宿，用于整间释放演示
    for p in (pair_a, pair_b):
        ok(client.post(f"/api/participants/{p['pid']}/status", json={
            "dimension": "lodging", "code": "self", "note": "家在本地，自行住宿", **AUDIT}))

    # 酒店实际入住表
    wb = Workbook()
    ws = wb.active
    ws.title = "酒店入住"
    ws.append(["姓名", "手机号", "酒店", "楼栋", "房号", "实际房型", "容量", "入住日期", "退房日期", "入住时间", "合住人员", "来源"])
    for i, p in enumerate(people[:12]):
        a = by_pid.get(p["pid"])
        room_no = a["room_no"] if a and a.get("room_no") else "201"
        building = a["building"] if a and a.get("building") else "A"
        hotel = a["hotel"] if a and a.get("hotel") else "扬州会议中心"
        rtype = a["room_type_name"] if a and a.get("room_type_name") else "普通标间"
        cap = 2 if "标间" in rtype else 1
        if i == 3:
            room_no = "305"  # 实际房号与原安排不一致
        if i == 5:
            rtype = "豪华标间"  # 实际房型与原安排不一致
            cap = 2
        ws.append([p["name"], f"1380000{(NAMES.index(p['name'])):04d}", hotel, building, room_no, rtype, cap,
                   "2026-12-10", "2026-12-12", "2026-12-10 15:20", "", "酒店前台"])
    # 未登记人员 + 同房超容量
    ws.append(["临时住客", "13900000000", "扬州会议中心", "A", "201", "普通标间", 2,
               "2026-12-10", "2026-12-11", "2026-12-10 18:00", "", "酒店前台"])
    ws.append(["王芳", "13800000001", "扬州会议中心", "A", "201", "普通标间", 2,
               "2026-12-10", "2026-12-12", "2026-12-10 18:10", "临时住客", "酒店前台"])
    # 确认不来但酒店仍显示入住
    ws.append(["曹阳", "13800000029", "扬州会议中心", "A", "201", "普通标间", 2,
               "2026-12-10", "2026-12-12", "2026-12-10 18:30", "", "酒店前台"])

    tmp = Path(tempfile.mkdtemp()) / "酒店入住表.xlsx"
    wb.save(tmp)
    with tmp.open("rb") as f:
        batch = ok(client.post(f"/api/conferences/{cid}/stay/import",
                               files={"file": ("酒店入住表.xlsx", f, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}))
    mapping = {"name": "姓名", "phone": "手机号", "hotel": "酒店", "building": "楼栋", "room_no": "房号",
               "room_type": "实际房型", "capacity": "容量", "stay_start": "入住日期", "stay_end": "退房日期",
               "checkin_at": "入住时间", "roommates": "合住人员", "source": "来源"}
    preview = ok(client.post(f"/api/ops-imports/{batch['batch_id']}/preview",
                             json={"sheet": "酒店入住", "header_row": 1, "mapping": mapping}))
    ok(client.post(f"/api/ops-imports/{batch['batch_id']}/commit", json={
        "sheet": "酒店入住", "header_row": 1, "mapping": mapping,
        "rows": [{"row_no": r["row_no"], "include": True} for r in preview["rows"]], **AUDIT}))

    # RC2：为部分人员写会议备注，演示备注录入、搜索与导出（备注只属于本次会议）
    demo_notes = {
        "周涛": "需无障碍房间，房间需带扶手；已与酒店确认 A 楼 201",
        "刘洋": "12 月 12 日晚需延迟退房，已向酒店报备",
        "吴倩": "对海鲜过敏，用餐需单独提示；住宿无特殊要求",
        "冯波": "与同单位同事同住一间，便于集体往返会场",
        "韩冰": "已完成电话确认，自行住宿，无需安排房间",
    }
    note_audit = {**AUDIT, "reason_type": "电话确认", "reason_text": "按回执与电话核实补充住宿说明"}
    print("写入人员备注…", flush=True)
    for p in people:
        if p["name"] in demo_notes:
            ok(client.patch(f"/api/participants/{p['pid']}",
                            json={"changes": {"note": demo_notes[p["name"]]}, **note_audit}))

    # 三方核查：生成差异与任务（RC2 起实际入住已停用日常流程，默认不再产出入住类差异与任务；
    # 历史入住记录仍保留在库中，供历史时点查阅与释放前的人工核实）
    rec = ok(client.post(f"/api/conferences/{cid}/reconcile", json=AUDIT))

    # 释放已确认自行住宿且无实际入住的房间
    room_id = by_pid.get(pair_a["pid"], {}).get("room_id") or by_pid.get(pair_b["pid"], {}).get("room_id")
    released = None
    if room_id:
        pv = ok(client.post(f"/api/conferences/{cid}/release/preview", json={"room_id": room_id}))
        if pv.get("summary", {}).get("eligible"):
            released = ok(client.post(f"/api/conferences/{cid}/release/confirm", json={
                "room_id": room_id, "reason": "两人均确认自行住宿，经电话核实无酒店实际入住",
                "verification": {"verified_no_actual_stay": True}, **AUDIT}))

    ok(client.post(f"/api/conferences/{cid}/tasks", json={
        "title": "核对 305 房实际入住人员与原安排差异", "category": "manual", "source_type": "人工创建",
        "reason": "酒店前台反馈房号调整", "priority": "high", "assignee": "会务组 张老师",
        "due_at": "2026-12-10T20:00:00", **AUDIT}))

    with closing(connect(paths.db)) as conn:
        counts = {t: conn.execute(f"SELECT COUNT(*) c FROM {t} WHERE conference_id=?", (cid,)).fetchone()["c"]
                  for t in ("participant", "room", "checkin_record", "stay_record", "discrepancy", "task", "release_record")}
    print({"conference_id": cid, "name": "2026 全国体育教育专业研讨会", "counts": counts, "reconcile": rec,
           "released": bool(released), "assigned": len(assigned)})


if __name__ == "__main__":
    main()

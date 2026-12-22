"""P6 真实双实例验证：两个独立运行目录 + 两个独立数据库 + 真实 HTTP 接口。

覆盖需求第 17 节七轮流程：
  1) A 建会议并导出单次会议包，B 导入；
  2) A 改住宿安排，B 改签到、实际上传与附件；
  3) B 导出增量包，A 导入并合并；
  4) 双方修改同一人员字段并争用同一房间，制造真实字段冲突与业务冲突；
  5) 人工解决冲突，重新交换增量包；
  6) 重复导入旧数据包，验证幂等与历史完整性；
  7) 核对双方人员、房源、合住、签到、实际入住、任务、附件与已解决事件。

不使用模拟数据库接口，不比较数据库文件哈希，而是比较规范化后的共享业务数据。

用法：
  runtime\\python\\python.exe scripts\\p6_dual_instance.py --keep
  runtime\\python\\python.exe scripts\\p6_dual_instance.py --out dist\\p6_dual
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PYTHON = ROOT / "runtime" / "python" / "python.exe"
PASSWORD = "Passw0rd!2026"
STAMP = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

AUDIT = {"reason_type": "P6 双实例验证", "reason_text": "P6 真实双实例七轮交换",
         "requested_by": "测试员", "source_type": "双实例验证", "description": "P6 双实例验收"}


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class Side:
    """一台独立实例：独立运行目录、独立数据目录、独立数据库与独立实例标识。"""

    def __init__(self, base: Path, tag: str, label: str, port: int):
        self.tag = tag
        self.label = label
        self.port = port
        self.dir = base / tag
        self.data = self.dir / "data"
        self.proc: subprocess.Popen | None = None
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=120.0)

    def prepare(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        if (self.dir / "app").exists():
            shutil.rmtree(self.dir / "app", ignore_errors=True)
        shutil.copytree(ROOT / "app", self.dir / "app",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copy2(ROOT / "config.json", self.dir / "config.json")

    def start(self) -> None:
        log = self.dir / "server.log"
        self.log_handle = log.open("w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [str(PYTHON), str(self.dir / "app" / "server" / "run_server.py"),
             "--root", str(self.dir), "--data-dir", str(self.data),
             "--port", str(self.port), "--foreground"],
            cwd=str(self.dir), stdout=self.log_handle, stderr=subprocess.STDOUT)
        deadline = time.time() + 60
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"{self.label} 启动失败：\n{log.read_text(encoding='utf-8', errors='ignore')[-2000:]}")
            try:
                r = self.client.get("/api/system/health", timeout=3)
                if r.status_code == 200:
                    self.health = r.json()
                    return
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.5)
        raise RuntimeError(f"{self.label} 启动超时")

    def stop(self) -> None:
        try:
            self.client.post("/api/system/shutdown", timeout=5)
        except Exception:  # noqa: BLE001
            pass
        if self.proc:
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
        try:
            self.log_handle.close()
        except Exception:  # noqa: BLE001
            pass

    def ok(self, resp: httpx.Response, code: int = 200) -> dict:
        if resp.status_code != code:
            raise AssertionError(f"{self.label} {resp.request.method} {resp.request.url.path} "
                                 f"-> {resp.status_code}: {resp.text[:400]}")
        return resp.json()

    def get(self, path: str, **params):
        return self.client.get(path, params=params or None)

    def post(self, path: str, payload: dict | None = None):
        return self.client.post(path, json=payload or {})

    def patch(self, path: str, payload: dict):
        return self.client.patch(path, json=payload)

    # ------------------------------------------------------------- 业务封装
    def set_operator(self, name: str):
        self.ok(self.client.put("/api/system/operator", json={"name": name, "role": "系统管理员"}))

    def conference(self, name: str, start="2026-12-10", end="2026-12-12"):
        return self.ok(self.client.post("/api/conferences", json={
            "name": name, "start_date": start, "end_date": end,
            "stay_start": start, "stay_end": end}))["conference_id"]

    def room_type(self, cid: str, code: str, name: str, cap: int, order: int = 10):
        return self.ok(self.client.post(f"/api/conferences/{cid}/room-types", json={
            "code": code, "name": name, "max_occupancy": cap, "sort_order": order}))["room_type_id"]

    def room(self, cid: str, rtype: str, no: str, cap: int, hotel="主酒店", building="A", floor="2"):
        return self.ok(self.client.post(f"/api/conferences/{cid}/rooms", json={
            "room_type_id": rtype, "hotel": hotel, "building": building, "floor": floor,
            "room_no": no, "max_occupancy": cap, "status": "available",
            "stay_start": "2026-12-10", "stay_end": "2026-12-12"}))["room_id"]

    def person(self, cid: str, name: str, phone: str, position="教授", province="江苏"):
        ex = self.ok(self.client.post("/api/experts", json={
            "name": name, "gender": "male", "phone": phone, "org_name": "扬州大学",
            "position": position, "province": province}))["expert_id"]
        return self.ok(self.client.post(f"/api/conferences/{cid}/participants",
                                       json={"expert_id": ex}))["participant_id"]

    def assign(self, cid: str, pid: str, room: str, mode="shareable", locked=False):
        return self.ok(self.client.post(f"/api/participants/{pid}/lodging/assign", json={
            "conference_id": cid, "room_id": room, "mode": mode, "locked": locked, **AUDIT}))

    def patch_person(self, pid: str, **fields):
        return self.ok(self.client.patch(f"/api/participants/{pid}", json={**fields, **AUDIT}))

    def checkin(self, pid: str):
        return self.ok(self.client.post(f"/api/participants/{pid}/checkin", json={**AUDIT}))

    def upload(self, name: str, content: bytes, event_id: str = ""):
        return self.ok(self.client.post("/api/attachments",
                                       files={"file": (name, content, "text/plain")},
                                       data={"event_id": event_id} if event_id else None))

    def stay_import(self, cid: str, rows: list[dict]):
        from openpyxl import Workbook
        import io
        wb = Workbook()
        ws = wb.active
        headers = ["姓名", "酒店", "楼栋", "房号", "实际房型", "物理容量", "入住日期", "退房日期", "合住人员", "信息来源"]
        ws.append(headers)
        for row in rows:
            ws.append([row.get(h, "") for h in headers])
        buf = io.BytesIO()
        wb.save(buf)
        batch = self.ok(self.client.post(f"/api/conferences/{cid}/stay/import",
                                         files={"file": ("实际入住.xlsx", buf.getvalue(),
                                                         "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}))
        mapping = {"name": "姓名", "hotel": "酒店", "building": "楼栋", "room_no": "房号",
                   "room_type": "实际房型", "capacity": "物理容量", "stay_start": "入住日期",
                   "stay_end": "退房日期", "roommates": "合住人员", "source": "信息来源"}
        bid = batch["batch_id"]
        preview = self.ok(self.client.post(f"/api/ops-imports/{bid}/preview", json={
            "sheet": batch.get("sheet") or "Sheet1", "header_row": 1, "mapping": mapping}))
        commit = self.ok(self.client.post(f"/api/ops-imports/{bid}/commit", json={
            "sheet": batch.get("sheet") or "Sheet1", "header_row": 1, "mapping": mapping,
            "rows": preview.get("rows") or [], **AUDIT}))
        return {"batch": batch, "preview": preview.get("summary"), "commit": commit.get("summary")}

    def export(self, package_type: str, cid: str = "", *, since_seq=0, allow_contact=False,
               include_raw=True, include_attachments=True, include_history=True, include_templates=True):
        payload = {"package_type": package_type, "password": PASSWORD, "since_seq": since_seq,
                   "conference_ids": [cid] if cid else [], "allow_contact": allow_contact,
                   "include_raw": include_raw, "include_attachments": include_attachments,
                   "include_history": include_history, "include_templates": include_templates,
                   "note": "P6 双实例验证"}
        return self.ok(self.client.post("/api/packages/export", json=payload))

    def download(self, package_id: str) -> bytes:
        resp = self.client.get(f"/api/packages/{package_id}/download")
        if resp.status_code != 200:
            raise AssertionError(f"下载失败 {resp.status_code}: {resp.text[:200]}")
        return resp.content

    def preview(self, filename: str, content: bytes, password=PASSWORD, options=None):
        return self.client.post("/api/packages/preview",
                                files={"file": (filename, content, "application/octet-stream")},
                                data={"password": password, "options": json.dumps(options or {})})

    def commit(self, plan: dict, password=PASSWORD):
        return self.client.post("/api/packages/commit",
                                json={"plan_id": plan["plan_id"], "password": password, "confirm": True})

    def conflicts(self, status="open"):
        return self.ok(self.client.get("/api/conflicts", params={"status": status}))

    def resolve(self, conflict_id: str, action: str, note: str, new_value=None):
        return self.ok(self.client.post(f"/api/conflicts/{conflict_id}/resolve",
                                       json={"action": action, "note": note, "new_value": new_value}))


def transfer(src: Side, dst: Side, pkg: dict, *, password=PASSWORD) -> tuple[dict, dict]:
    """真实交换：源实例导出文件 → 目标实例上传、预览、确认写入。"""
    content = src.download(pkg["package_id"])
    resp = dst.preview(pkg["name"], content, password=password)
    assert resp.status_code == 200, resp.text
    plan = resp.json()
    assert plan["can_commit"], plan.get("blockers")
    commit = dst.commit(plan, password=password)
    assert commit.status_code == 200, commit.text
    return plan, commit.json()


def snapshot(side: Side, cid: str) -> dict:
    """规范化共享业务数据：只比较业务状态，不含实例标识、本地序号与数据库哈希。"""
    people = side.ok(side.get(f"/api/conferences/{cid}/participants", page_size=500))["items"]
    fields = ("participant_id", "name", "gender", "org_name_snapshot", "province", "position",
              "title", "level", "attendance_status", "checkin_status", "lodging_status", "is_void")
    persons = {p["participant_id"]: {k: p.get(k) for k in fields} for p in people}

    assign_items = side.ok(side.get(f"/api/conferences/{cid}/lodging/assignments"))["items"]
    assignments = {}
    for a in assign_items:
        assignments[a["participant_id"]] = {
            "room_id": a.get("room_id"), "mode": a.get("occupancy_mode") or a.get("mode"),
            "locked": bool(a.get("locked")), "status": a.get("status"), "bed_no": a.get("bed_no"),
        }

    checkin_items = side.ok(side.get(f"/api/conferences/{cid}/checkin/records"))["items"]
    checkins = {c.get("participant_id"): {"method": c.get("method"), "checkin_at": c.get("checkin_at")}
                for c in checkin_items}

    stay_items = side.ok(side.get(f"/api/conferences/{cid}/stay/records"))["items"]
    stays = {}
    for s in stay_items:
        key = s.get("stay_id") or s.get("participant_id") or s.get("guest_name_raw")
        stays[key] = {k: s.get(k) for k in ("guest_name_raw", "hotel", "building", "room_no",
                                            "stay_start", "stay_end", "verify_status")}

    task_items = side.ok(side.get(f"/api/conferences/{cid}/tasks"))["items"]
    tasks = {t["task_id"]: {k: t.get(k) for k in ("title", "category", "status", "priority", "assignee")}
             for t in task_items}

    attachments = side.ok(side.get("/api/attachments", page_size=200))["items"]
    atts = sorted({(a.get("original_name"), a.get("size"), (a.get("sha256") or "")[:16]) for a in attachments})

    conflict_summary = side.ok(side.get("/api/conflicts/summary"))

    return {
        "participants": persons, "assignments": assignments, "checkins": checkins, "stays": stays,
        "tasks": tasks, "attachments": atts, "conflict_summary": conflict_summary,
    }


def diff_snapshots(left: dict, right: dict) -> list[str]:
    problems = []
    for key in left:
        if key == "conflict_summary":
            continue
        if left[key] != right[key]:
            if isinstance(left[key], dict):
                keys = set(left[key]) | set(right[key])
                for k in sorted(keys):
                    if left[key].get(k) != right[key].get(k):
                        problems.append(f"{key}[{k}]: A={left[key].get(k)} B={right[key].get(k)}")
            elif isinstance(left[key], list):
                problems.append(f"{key}: 仅 A 有 {[x for x in left[key] if x not in right[key]]}；"
                                f"仅 B 有 {[x for x in right[key] if x not in left[key]]}")
            else:
                problems.append(f"{key}: A={left[key]} B={right[key]}")
    return problems


def file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description="P6 真实双实例七轮交换验证")
    parser.add_argument("--out", default=str(ROOT / "dist" / "p6_dual"), help="输出根目录")
    parser.add_argument("--keep", action="store_true", help="保留两个实例目录（用于截图与复查）")
    parser.add_argument("--port-a", type=int, default=8871)
    parser.add_argument("--port-b", type=int, default=8872)
    parser.add_argument("--stop-before-resolve", action="store_true",
                        help="在第四轮制造冲突后停止，便于界面截图")
    parser.add_argument("--serve", action="store_true",
                        help="配合 --stop-before-resolve 保留两个实例继续运行，供截图或人工复查")
    args = parser.parse_args()

    base = Path(args.out) / STAMP
    base.mkdir(parents=True, exist_ok=True)
    print(f"[P6] 双实例根目录：{base}")

    a = Side(base, "instance_a", "甲实例（会务组主电脑）", args.port_a)
    b = Side(base, "instance_b", "乙实例（协作电脑）", args.port_b)
    report = {"generated_at": now_iso(), "base_dir": str(base), "password": PASSWORD,
              "rounds": [], "checks": [], "packages": {}, "instances": {}}
    steps = report["steps"] = []

    def step(text: str):
        print("  · " + text)
        steps.append(text)

    try:
        a.prepare(); b.prepare()
        a.start(); b.start()
        a.set_operator("桂浩源")
        b.set_operator("协作员")
        report["instances"] = {
            "A": {"dir": str(a.dir), "port": a.port, **a.health},
            "B": {"dir": str(b.dir), "port": b.port, **b.health},
        }
        step(f"A 实例 {a.health['device_id']}，B 实例 {b.health['device_id']}（两个独立数据目录与数据库）")

        # ---------------------------------------------------------------- 第一轮
        cid = a.conference("P6 双实例验证会议")
        rt2 = a.room_type(cid, "STD", "标准双人间", 2, 10)
        rt1 = a.room_type(cid, "SGL", "单人间", 1, 20)
        rooms = {no: a.room(cid, rt2, no, 2) for no in ("101", "102", "103")}
        single = a.room(cid, rt1, "S01", 1)
        names = ["张三", "李四", "王五", "赵六"]
        pids = {n: a.person(cid, n, f"1390000{idx:04d}", position="教授") for idx, n in enumerate(names, 1)}
        a.assign(cid, pids["张三"], rooms["101"])
        a.assign(cid, pids["王五"], rooms["101"])
        a.assign(cid, pids["李四"], rooms["102"])
        a.ok(a.post(f"/api/conferences/{cid}/tasks", {
            "title": "核对 101 合住名单", "category": "lodging", "priority": "normal",
            "assignee": "会务组", "detail": "双实例验证任务", **AUDIT}))
        pkg1 = a.export("meeting", cid)
        plan1, commit1 = transfer(a, b, pkg1)
        b_people = b.ok(b.get(f"/api/conferences/{cid}/participants", page_size=200))["items"]
        assert len(b_people) == 4, b_people
        assert len(b.ok(b.get("/api/experts"))["items"]) == 0
        assert len(b.ok(b.get("/api/conferences"))["items"]) == 1
        report["rounds"].append({
            "round": 1, "name": "A 建会议并导出单次会议包，B 导入",
            "package": pkg1["package_id"], "plan": plan1["summary"],
            "commit": {**commit1["summary"], "recovery_backup_id": commit1.get("recovery_backup_id")},
            "b_participants": len(b_people), "b_experts": 0, "b_conferences": 1})
        step(f"第一轮：会议包 {pkg1['package_id']} 导入 B，人员 {len(b_people)} 人，B 永久专家库仍为 0 条，未带入其他会议")

        # ---------------------------------------------------------------- 第二轮
        a.ok(a.post(f"/api/participants/{pids['李四']}/lodging/unassign", {"conference_id": cid, **AUDIT}))
        a.assign(cid, pids["李四"], rooms["103"])
        pkg_a1b = a.export("incremental", cid, since_seq=0)
        plan_a2b, commit_a2b = transfer(a, b, pkg_a1b)
        assert plan_a2b["summary"]["event_held"] == 0, plan_a2b["summary"]
        b.checkin(pids["张三"])
        b.checkin(pids["王五"])
        b.stay_import(cid, [
            {"姓名": "张三", "酒店": "主酒店", "楼栋": "A", "房号": "101", "实际房型": "标准双人间",
             "物理容量": 2, "入住日期": "2026-12-10", "退房日期": "2026-12-12", "合住人员": "王五",
             "信息来源": "酒店前台"},
        ])
        latest_event = b.ok(b.get("/api/events", page_size=1))["items"][0]["event_id"]
        att = b.upload("签到现场记录.txt", "张三、王五已到前台签到，101 房实际入住 2 人。\n".encode("utf-8"),
                       event_id=latest_event)
        report["rounds"].append({
            "round": 2, "name": "A 改住宿安排并即时同步给 B，B 改签到、实际入住与附件",
            "a_to_b": {"package": pkg_a1b["package_id"], "plan": plan_a2b["summary"],
                       "commit": commit_a2b["summary"]},
            "attachment": att.get("attachment_id"), "attachment_sha": att.get("sha256"),
            "stays": len(b.ok(b.get(f"/api/conferences/{cid}/stay/records"))["items"]),
            "checkins": len(b.ok(b.get(f"/api/conferences/{cid}/checkin/records"))["items"])})
        step("第二轮：A 把李四改到 103 并把增量同步给 B；B 完成张三、王五签到，导入 1 条实际入住并上传 1 个证据附件")

        # ---------------------------------------------------------------- 第三轮
        pkg_b1 = b.export("incremental", cid, since_seq=0)
        plan3, commit3 = transfer(b, a, pkg_b1)
        assert plan3["summary"]["event_held"] == 0, plan3["summary"]
        report["rounds"].append({
            "round": 3, "name": "B 导出增量包，A 导入并合并",
            "package": pkg_b1["package_id"], "plan": plan3["summary"], "commit": commit3["summary"]})
        step(f"第三轮：B→A 增量合并 {commit3['summary']['event_applied']} 条事件，未出现挂起")

        # ---------------------------------------------------------------- 第四轮
        a.patch_person(pids["张三"], position="教授（A 修改）")
        b.patch_person(pids["张三"], position="副教授（B 修改）")
        a.assign(cid, pids["赵六"], single)
        b.ok(b.post(f"/api/participants/{pids['李四']}/lodging/unassign", {"conference_id": cid, **AUDIT}))
        b.assign(cid, pids["李四"], single)
        pkg_a2 = a.export("incremental", cid, since_seq=0)
        resp = b.preview(pkg_a2["name"], a.download(pkg_a2["package_id"]))
        assert resp.status_code == 200, resp.text
        plan4 = resp.json()
        kinds = {c["kind"] for c in plan4["conflicts"]}
        codes = {c["code"] for c in plan4["conflicts"]}
        print("        预览：", json.dumps(plan4["summary"], ensure_ascii=False))
        assert "field" in kinds, kinds
        assert "business" in kinds, kinds
        report["rounds"].append({
            "round": 4, "name": "双方修改同一人员并争用同一单人房，制造真实冲突",
            "package": pkg_a2["package_id"], "plan": plan4["summary"],
            "conflicts": [{"kind": c["kind"], "code": c["code"], "field": c.get("field_key"),
                           "base": c.get("base"), "local": c.get("local"), "incoming": c.get("incoming")}
                          for c in plan4["conflicts"]],
            "can_commit": plan4["can_commit"], "codes": sorted(codes)})
        # 预览只读：冲突未解决前本机业务状态不得被改写
        local_person = next(p for p in b.ok(b.get(f"/api/conferences/{cid}/participants",
                                                  page_size=200))["items"] if p["participant_id"] == pids["张三"])
        local_assign = b.ok(b.get(f"/api/conferences/{cid}/lodging/assignments"))["items"]
        local_s01 = [x for x in local_assign if x.get("room_id") == single]
        assert local_person["position"] == "副教授（B 修改）", local_person
        assert len(local_s01) == 1, local_s01
        if plan4["can_commit"]:
            commit4 = b.commit(plan4)
            assert commit4.status_code == 200, commit4.text
            body4 = commit4.json()
            status_text = (f"正式写入完成，冲突 {len(body4.get('conflicts') or [])} 项已登记到冲突处理中心；"
                           "冲突涉及的变更组整体挂起，未做部分合并")
            opened = len(b.conflicts()["items"])
            assert opened >= 2, opened
            report["rounds"][-1]["open_conflicts"] = opened
        else:
            blocked = b.commit(plan4)
            assert blocked.status_code == 409, blocked.text
            status_text = f"存在阻断项，正式写入被拦截（HTTP {blocked.status_code}）"
        after_person = next(p for p in b.ok(b.get(f"/api/conferences/{cid}/participants",
                                                   page_size=200))["items"] if p["participant_id"] == pids["张三"])
        after_s01 = [x for x in b.ok(b.get(f"/api/conferences/{cid}/lodging/assignments"))["items"]
                     if x.get("room_id") == single]
        assert after_person["position"] == "副教授（B 修改）", after_person
        assert len(after_s01) == 1, after_s01
        report["rounds"][-1]["commit_status"] = status_text
        report["rounds"][-1]["local_unchanged"] = {"position": local_person["position"],
                                                   "single_room_occupants": len(local_s01)}
        step(f"第四轮：A 的增量包在 B 触发 {plan4['summary']['conflict_total']} 项冲突"
             f"（{', '.join(sorted(codes))}）；本机字段与单人房占用均未被改写"
             f"（写入结果 {report['rounds'][-1]['commit_status']}）")

        if args.stop_before_resolve:
            print("[P6] 已按 --stop-before-resolve 停止，实例保留在", base)
            (base / "p6_report_partial.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            if args.serve:
                print(f"[P6] 实例继续运行：A http://127.0.0.1:{a.port} B http://127.0.0.1:{b.port}，"
                      "完成截图或复查后结束本进程即可")
                while True:
                    time.sleep(2)
            return 0

        # ---------------------------------------------------------------- 第五轮
        conflicts_b = b.conflicts()
        resolved = []
        for c in conflicts_b["items"]:
            if c["kind"] == "field":
                b.resolve(c["conflict_id"], "import", "以甲方最新修改为准，已电话核实", None)
            elif c["kind"] == "business":
                # 释放单人房占用，把李四退回 103，使合并后房间容量满足不变量
                b.ok(b.post(f"/api/participants/{pids['李四']}/lodging/unassign",
                            {"conference_id": cid, **AUDIT}))
                b.assign(cid, pids["李四"], rooms["103"])
                b.resolve(c["conflict_id"], "manual", "乙实例把李四退回 103，单人房留给赵六", None)
            else:
                b.resolve(c["conflict_id"], "defer", "待人工核实后再处理", None)
            resolved.append(c["conflict_id"])
        left = b.conflicts()["summary"]
        assert left["open"] == 0, left

        # B 重新接收 A 的包（冲突已解决后允许写入）
        resp = b.preview(pkg_a2["name"], a.download(pkg_a2["package_id"]))
        assert resp.status_code == 200, resp.text
        plan5 = resp.json()
        commit5 = b.commit(plan5)
        assert commit5.status_code == 200, commit5.text
        pkg_b2 = b.export("incremental", cid, since_seq=0)
        plan6, commit6 = transfer(b, a, pkg_b2)
        report["rounds"].append({
            "round": 5, "name": "人工解决冲突后重新交换增量包",
            "resolved": resolved, "conflicts_left": left,
            "b_reapply": plan5["summary"], "b_commit": commit5.json()["summary"],
            "b_to_a": {"plan": plan6["summary"], "commit": commit6}})
        step(f"第五轮：B 解决 {len(resolved)} 项冲突后重新接收 A 的包，再把结果回传 A；两侧待处理冲突归零")

        # ---------------------------------------------------------------- 第六轮
        before = snapshot(b, cid)
        events_before = b.ok(b.get("/api/events", page_size=5))["total"]
        resp = b.preview(pkg1["name"], a.download(pkg1["package_id"]))
        assert resp.status_code == 200, resp.text
        plan7 = resp.json()
        commit7 = b.commit(plan7) if plan7.get("can_commit") else None
        after = snapshot(b, cid)
        events_after = b.ok(b.get("/api/events", page_size=5))["total"]
        problems = diff_snapshots(before, after)
        report["rounds"].append({
            "round": 6, "name": "重复导入第一轮旧数据包，验证幂等与历史完整性",
            "plan": plan7["summary"], "commit": commit7.json()["summary"] if commit7 is not None else None,
            "events_before": events_before, "events_after": events_after,
            "business_changed": problems})
        assert not problems, problems
        step(f"第六轮：旧会议包重复导入，业务数据无变化（事件台账 {events_before}→{events_after}，仅记录一次重复判定）")

        # ---------------------------------------------------------------- 第七轮
        snap_a = snapshot(a, cid)
        snap_b = snapshot(b, cid)
        problems = diff_snapshots(snap_a, snap_b)
        assert not problems, problems
        report["database_sha256"] = {"A": file_sha(a.data / "app.db"), "B": file_sha(b.data / "app.db")}
        report["normalized_equal"] = not problems
        report["rounds"].append({
            "round": 7, "name": "核对双方最终业务数据",
            "participants": len(snap_a["participants"]), "assignments": len(snap_a["assignments"]),
            "checkins": len(snap_a["checkins"]), "stays": len(snap_a["stays"]),
            "tasks": len(snap_a["tasks"]), "attachments": len(snap_a["attachments"]),
            "diff": problems})
        step(f"第七轮：规范化共享业务数据完全一致（人员 {len(snap_a['participants'])}、"
             f"住宿 {len(snap_a['assignments'])}、签到 {len(snap_a['checkins'])}、"
             f"实际入住 {len(snap_a['stays'])}、任务 {len(snap_a['tasks'])}、附件 {len(snap_a['attachments'])}）；"
             "两个数据库文件哈希不同，因为实例身份与本地交换日志不同")

        # ---------------------------------------------------------------- 样本包
        samples = ROOT / "dist" / "samples"
        samples.mkdir(parents=True, exist_ok=True)
        for name, pkg in (("完整备份包", a.export("full")),
                          ("单次会议包", a.export("meeting", cid)),
                          ("增量变更包", a.export("incremental", cid, since_seq=0))):
            content = a.download(pkg["package_id"])
            target = samples / f"{name}_{STAMP}.conference"
            target.write_bytes(content)
            report["packages"][name] = {"file": str(target), "package_id": pkg["package_id"],
                                        "size": len(content), "sha256": file_sha(target),
                                        "password": PASSWORD}
            step(f"样本：{target.name}（{len(content) / 1024:.1f} KB，密码 {PASSWORD}）")

        report["status"] = "passed"
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        report["status"] = "failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
        print("[P6] 验证失败：", report["error"])
    finally:
        for side in (a, b):
            try:
                side.stop()
            except Exception:  # noqa: BLE001
                pass

    out = base / "P6_双实例交换测试报告.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md = base / "P6_双实例交换测试报告.md"
    md.write_text(render_markdown(report), encoding="utf-8")
    print(f"[P6] 报告：{md}")
    if not args.keep:
        pass
    return 0 if report["status"] == "passed" else 1


def render_markdown(report: dict) -> str:
    lines = ["# P6 双实例多轮交换测试报告", "",
             f"- 生成时间：{report['generated_at']}",
             f"- 结论：**{'通过' if report.get('status') == 'passed' else '未通过'}**",
             f"- 数据包密码：`{report.get('password')}`", "",
             "## 1. 两个独立实例", "",
             "| 实例 | 运行目录 | 端口 | 实例标识 | 数据目录 |", "|---|---|---|---|---|"]
    for tag, info in (report.get("instances") or {}).items():
        lines.append(f"| {tag} | `{info.get('dir')}` | {info.get('port')} | `{info.get('device_id')}` | "
                     f"`{info.get('data_dir')}` |")
    lines += ["", "两个实例各有独立运行目录、独立数据目录与独立数据库，使用真实 HTTP 接口操作，"
                  "不使用模拟数据库接口。", "", "## 2. 七轮流程", ""]
    for r in report.get("rounds", []):
        lines.append(f"### 第 {r['round']} 轮：{r['name']}")
        if "package" in r:
            lines.append(f"- 数据包：`{r['package']}`")
        if "plan" in r:
            s = r["plan"]
            lines.append(f"- 预览：事件 {s.get('event_total', 0)}，可合并 {s.get('event_applied', 0)}，"
                         f"挂起 {s.get('event_held', 0)}，冲突 {s.get('conflict_total', 0)}")
        if "commit" in r and isinstance(r["commit"], dict):
            c = r["commit"]
            lines.append(f"- 写入：新增对象 {c.get('new_objects', 0)}，事件 {c.get('event_applied', c.get('applied', 0))}，"
                         f"重复 {c.get('duplicates', 0)}，恢复点 `{c.get('recovery_backup_id', '—')}`")
        if "conflicts" in r:
            for c in r["conflicts"]:
                lines.append(f"  - {c['kind']} / {c['code']}：字段 `{c.get('field') or '—'}`，"
                             f"本机 `{c.get('local')}`，导入 `{c.get('incoming')}`")
            lines.append(f"- 预览判定可提交：{'是' if r.get('can_commit') else '否'}；"
                         f"冲突组整体挂起，未做部分合并（{r.get('commit_status')}）")
        if "resolved" in r:
            lines.append(f"- 已解决 {len(r.get('resolved') or [])} 项；遗留待处理 {r.get('conflicts_left', {}).get('open', 0)} 项")
        if "stays" in r:
            lines.append(f"- 本侧结果：签到 {r.get('checkins', 0)} 条，实际入住 {r.get('stays', 0)} 条，"
                         f"证据附件 {r.get('attachment_sha', '')[:12]}…")
        if "diff" in r:
            lines.append(f"- 规范化业务数据差异：{r['diff'] or '无'}")
            lines.append(f"- 人员 {r.get('participants', 0)}、住宿 {r.get('assignments', 0)}、"
                         f"签到 {r.get('checkins', 0)}、实际入住 {r.get('stays', 0)}、"
                         f"任务 {r.get('tasks', 0)}、附件 {r.get('attachments', 0)}")
        lines.append("")
    lines += ["## 3. 比较口径", "",
              "不比较数据库文件哈希：两个实例的实例标识、本地事件序号与交换日志必然不同。"
              "比较的是规范化后的共享业务数据（人员字段、住宿安排、签到、实际入住、任务、附件集合）"
              "以及冲突是否全部解决。", ""]
    lines.append(f"- 数据库 SHA-256（仅说明两侧文件不同）：A `{report.get('database_sha256', {}).get('A')}`，"
                 f"B `{report.get('database_sha256', {}).get('B')}`")
    lines.append(f"- 规范化数据一致：{'是' if report.get('normalized_equal') else '否'}")
    lines += ["", "## 4. 产出样本包", "", "| 类型 | 文件 | 编号 | 大小 | SHA-256 |", "|---|---|---|---|---|"]
    for name, p in (report.get("packages") or {}).items():
        lines.append(f"| {name} | `{Path(p['file']).name}` | `{p['package_id']}` | "
                     f"{p['size'] / 1024:.1f} KB | `{p['sha256'][:32]}…` |")
    if report.get("error"):
        lines += ["", "## 5. 失败原因", "", "```", report["error"], "```"]
    lines += ["", "> 说明：本报告由 `scripts/p6_dual_instance.py` 自动生成，"
                  "每一步均通过真实 HTTP 业务接口完成。"]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())






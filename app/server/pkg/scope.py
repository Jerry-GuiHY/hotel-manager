"""共享范围：导出前的裁剪、清单预告与“缺失/未授权/空值”区分。

红线：不能只在当前人员表隐藏字段，而让历史版本、事件前后值、原始导入文件、
附件名或报表模板泄露同样的信息。因此裁剪在“统一结构”上执行，导出时逐处生效。
"""

from __future__ import annotations

import json
import re

SENSITIVE_KEYS = {
    "phone", "mobile", "tel", "telephone", "contact_phone", "contact_tel", "email",
    "id_card", "idcard", "id_number", "wechat", "weixin", "qq", "address", "home_address",
    "emergency_contact", "emergency_phone", "note", "remark", "notes",
}
SENSITIVE_LABEL = re.compile(r"(手机|电话|联系方式|邮箱|微信|QQ|身份证|住址|地址)", re.I)

PERSONAL_FIELDS = [
    ("name", "姓名"), ("gender", "性别"), ("phone", "手机号"), ("org_name_snapshot", "单位"),
    ("dept_name_snapshot", "部门"), ("province", "省份"), ("position", "职务"), ("title", "职称"),
    ("age", "年龄"), ("note", "备注"), ("email", "邮箱"), ("id_card", "身份证号"),
]


def sensitive_field_ids(field_defs: list[dict]) -> set[str]:
    ids = set()
    for f in field_defs or []:
        label = str(f.get("label") or "")
        key = str(f.get("key") or "")
        if SENSITIVE_LABEL.search(label) or key.lower() in SENSITIVE_KEYS:
            ids.add(str(f.get("field_id")))
    return ids


def redact_state(state: dict | None, *, allow_contact: bool, sensitive_ids: set[str] | None = None,
                 custom_key: str = "custom") -> dict | None:
    """返回裁剪后的状态副本；被裁剪的字段记入 __scope__.redacted。"""
    if not isinstance(state, dict):
        return state
    out = json.loads(json.dumps(state, ensure_ascii=False))
    redacted: list[str] = []
    if not allow_contact:
        for key in list(out.keys()):
            if key.lower() in SENSITIVE_KEYS and out[key] not in (None, ""):
                out.pop(key)
                redacted.append(key)
        if isinstance(out.get(custom_key), dict) and sensitive_ids:
            for fid in list(out[custom_key].keys()):
                if str(fid) in sensitive_ids:
                    out[custom_key].pop(fid)
                    redacted.append(f"{custom_key}.{fid}")
        # 原始行文本可能含联系方式，未授权时整体不共享
        for key in ("raw_json", "raw_text", "raw"):
            if key in out and out[key]:
                out.pop(key)
                redacted.append(key)
    if redacted:
        scope = out.get("__scope__") if isinstance(out.get("__scope__"), dict) else {}
        scope["redacted"] = sorted(set(list(scope.get("redacted") or []) + redacted))
        scope["reason"] = "未授权共享"
        out["__scope__"] = scope
    return out


def redact_rows(rows: list[dict], *, allow_contact: bool, sensitive_ids: set[str] | None = None) -> list[dict]:
    out = []
    for row in rows or []:
        clean = dict(row)
        if not allow_contact:
            for key in list(clean.keys()):
                if key.lower() in SENSITIVE_KEYS and clean[key] not in (None, ""):
                    clean.pop(key)
        out.append(clean)
    return out


def scope_summary(*, conference_ids: list[str], participants: list[dict], events: list[dict],
                  attachments: list[dict], raw_files: list[dict], fields: list[dict],
                  allow_contact: bool) -> dict:
    """共享清单预告：人数、个人信息字段、会议、变更记录、附件、是否含联系方式与原始问卷。"""
    present = []
    for key, label in PERSONAL_FIELDS:
        if key == "phone" and not allow_contact:
            continue
        if any(str(p.get(key) or "").strip() for p in participants if key in p):
            present.append(label)
    custom_sensitive = [f["label"] for f in fields if SENSITIVE_LABEL.search(str(f.get("label") or ""))]
    return {
        "conference_ids": conference_ids,
        "conference_count": len(conference_ids),
        "participant_count": len(participants),
        "personal_fields": present,
        "sensitive_custom_fields": custom_sensitive if allow_contact else [],
        "change_event_count": len(events),
        "attachment_count": len(attachments),
        "raw_file_count": len(raw_files),
        "contains_contact": bool(allow_contact),
        "contains_raw_questionnaire": bool(raw_files),
        "note": "未授权的字段在人员、历史事件前后值、原始文件与附件中一并裁剪，不会只隐藏当前表。",
    }


def compare_scope(incoming_state: dict | None, local_state: dict | None) -> dict:
    """判断一个字段在导入时属于“未授权/未包含/实际空值”中的哪一种。"""
    incoming_state = incoming_state or {}
    scope = incoming_state.get("__scope__") or {}
    redacted = set(scope.get("redacted") or [])
    result = {"missing": [], "redacted": [], "empty": []}
    for key, value in (local_state or {}).items():
        if key in redacted and key not in incoming_state:
            result["redacted"].append(key)
        elif key not in incoming_state:
            result["missing"].append(key)
        elif value is not None and incoming_state.get(key) is None:
            result["empty"].append(key)
    return result

"""中文化词表：内部字段名、英文状态码、对象类型的统一中文名称。

普通界面只展示中文业务名称；内部标识（field key、状态码、UUID、事件编号）只在
“技术详情”中提供，供排障与审计使用。
"""

from __future__ import annotations

OBJECT_LABELS = {
    "conference": "会议", "participant": "参会人员", "expert": "专家档案", "org": "单位", "dept": "部门",
    "field_def": "字段定义", "device": "实例身份", "app_setting": "系统设置", "identity_pair": "身份核实",
    "room": "房间", "room_type": "房型", "lodging_assignment": "住宿安排", "lodging_pref": "住宿意愿",
    "roommate_request": "合住请求", "checkin_record": "签到记录", "arrival_plan": "到达计划",
    "contact_log": "联系记录", "stay_record": "实际入住", "release_record": "房源释放",
    "room_status": "房源状态", "status_def": "状态定义", "task": "工作任务", "task_log": "任务记录",
    "discrepancy": "待核实差异", "import_batch": "导入批次", "import_row": "导入行",
    "report_template": "报表模板", "package": "数据包",
}

FIELD_LABELS = {
    "name": "姓名", "gender": "性别", "phone": "手机号", "org_id": "标准单位", "org_name_snapshot": "单位名称",
    "dept_id": "部门", "dept_name_snapshot": "部门名称", "province": "省份", "position": "职务", "title": "职称",
    "level": "级别", "age": "年龄", "age_as_of": "年龄计算日期", "note": "备注", "status": "状态",
    "attendance_status": "参会状态", "contact_status": "联系状态", "checkin_status": "签到状态",
    "arrival_status": "到达状态", "expected_arrival_date": "预计到达日期", "lodging_status": "住宿状态",
    "needs_verification": "是否需要核实", "dedupe_state": "判重状态", "is_void": "是否作废",
    "expert_id": "专家档案", "origin_expert_id": "来源专家档案", "source_batch_id": "来源导入批次",
    "standard_name": "标准名称", "aliases": "别名", "label": "显示名称", "key": "字段标识",
    "data_type": "数据类型", "required": "是否必填", "options": "选项", "order_index": "排序",
    "is_active": "是否启用", "is_locked": "是否锁定", "conference_id": "所属会议",
    "start_date": "开始日期", "end_date": "结束日期", "stay_start": "住宿开始", "stay_end": "住宿结束",
    "code": "编号", "max_occupancy": "每间最大入住人数", "price_single": "单住参考价",
    "price_shared": "合住参考价", "sort_order": "排序", "reserved_beds": "预留床位数",
    "hotel": "酒店", "building": "楼栋", "floor": "楼层", "room_no": "房号", "internal_code": "内部房间编号",
    "room_type_id": "房型", "room_id": "房间", "participant_id": "参会人员", "assignment_id": "住宿安排",
    "bed_no": "床位号", "occupancy_mode": "入住方式", "locked": "人工锁定", "run_id": "计算批次",
    "needs_lodging": "是否需要安排住宿", "single_preference": "单住要求", "accept_share": "是否接受合住",
    "priorities": "房型优先顺序", "rejects": "明确拒绝条件", "preferred_roommates": "指定合住人员",
    "allow_roommate_change": "是否允许更换合住人", "allow_auto_match": "是否允许系统匹配",
    "special_needs": "特殊住宿要求", "original": "原始住宿意愿", "current": "当前住宿意愿",
    "requester_id": "提出人", "target_id": "指定合住对象", "target_name": "指定对象姓名",
    "allow_change": "是否允许更换", "checkin_at": "签到时间", "method": "签到方式", "source": "信息来源",
    "revoked_at": "撤销时间", "revoke_reason": "撤销原因", "guest_name_raw": "入住人原始姓名",
    "physical_room_type": "实际房型", "physical_capacity": "实际容量", "checkout_at": "退房时间",
    "share_mode": "实际合住情况", "roommates_text": "同住人员", "verify_status": "核实状态",
    "verify_note": "核实说明", "evidence_attachment_id": "证据附件", "raw_json": "原始行数据",
    "scope": "释放范围", "days_json": "涉及日期", "reason": "原因", "requested_by": "提出人",
    "source_type": "信息来源", "source_ref": "来源编号", "before": "变更前", "after": "变更后",
    "title": "标题", "category": "分类", "priority": "优先级", "assignee": "处理人", "due_at": "截止时间",
    "related_participant_id": "关联人员", "related_room_id": "关联房间", "related_org_name": "关联单位",
    "dedupe_key": "去重标识", "result": "处理结果", "created_by": "创建人", "created_at": "创建时间",
    "updated_at": "更新时间", "closed_at": "关闭时间", "code": "编码", "severity": "严重程度",
    "detail": "明细", "fingerprint": "问题指纹", "task_id": "关联任务", "detected_at": "发现时间",
    "resolved_at": "解决时间", "resolved_note": "解决说明", "value": "值", "custom": "自定义字段",
    "__deleted__": "删除对象", "room_count": "房间数", "hours": "工时",
    "origin_instance": "来源实例", "merge_kind": "合并方式", "received_at": "本机接收时间",
    "occurred_at": "业务发生时间", "recorded_at": "记录时间", "operator": "操作人",
}

STATUS_LABELS = {
    # 参会
    "pending": "待确认", "confirmed": "确认参会", "declined": "确认不来",
    # 联系
    "not_contacted": "未联系", "contacted": "已联系", "no_answer": "未接电话", "waiting": "等待反馈",
    "contacted_no_answer": "已联系未接", "callback": "待回电",
    # 签到
    "not_checked_in": "未签到", "checked_in": "已签到", "revoked": "已撤销",
    # 到达
    "on_time": "按时到达", "delayed": "延迟到达", "unknown": "未确认",
    # 住宿
    "arranged": "已安排", "waiting_checkin": "待入住", "checked_in_stay": "实际入住",
    "self": "自行住宿", "none": "不需要住宿", "cancelled": "已取消", "checked_out": "已退房",
    "coordinate": "待协调", "unassigned": "未安排",
    # 入住方式
    "exclusive": "独占单住", "shareable": "可补位", "shared": "已合住", "single": "单住",
    # 住宿安排
    "planned": "计划占用", "active": "有效", "released": "已释放",
    # 房源
    "available": "空闲", "reserved": "预留", "locked": "锁定", "occupied": "计划占用",
    "in_use": "实际占用", "pending_release": "待核实释放", "unavailable": "不可用",
    # 任务
    "processing": "处理中", "waiting_feedback": "等待反馈", "done": "已完成",
    # 优先级
    "low": "低", "normal": "普通", "high": "高", "urgent": "紧急",
    # 核实
    "open": "待处理", "deferred": "暂缓处理", "resolved": "已解决", "verified": "已核实",
    # 合住请求
    "unregistered": "对方未录入",
    # 身份
    "migrate": "完整迁移", "copy": "复制协作",
    # 数据包/冲突
    "exported": "已导出", "previewed": "已预览", "merged": "已合并", "failed": "失败",
    "preview": "预览中", "committed": "已写入", "stale": "已过期",
    "field": "字段冲突", "business": "业务冲突", "identity": "身份异常", "dependency": "缺少依赖",
    "attachment": "附件异常", "mine": "保留本机", "import": "采用导入", "manual": "手动调整",
    "direct": "直接合并", "held": "已挂起",
    # 性别
    "male": "男", "female": "女", "other": "其他",
    # 单住要求
    "must_single": "必须单住", "prefer_single": "优先单住", "no_preference": "无特别要求",
}

EVENT_LABELS = {
    "conference_create": "新建会议", "conference_update": "修改会议", "conference_archive": "归档会议",
    "field_create": "新增字段", "field_update": "修改字段", "field_deactivate": "停用字段",
    "expert_create": "新增专家", "expert_update": "修改专家", "expert_deactivate": "停用专家",
    "org_create": "新增单位", "org_update": "修改单位", "org_alias_add": "登记单位别名",
    "dept_create": "新增部门", "dept_update": "修改部门",
    "participant_create": "加入会议人员", "participant_update": "修改会议人员", "participant_void": "移出会议人员",
    "device_created": "建立实例标识", "device_migrated": "完整迁移", "device_copied": "复制协作",
    "device_relocated": "迁移待确认", "operator_set": "设置操作人", "note_update": "系统备注",
    "app_setting_update": "修改设置", "room_type_create": "新增房型", "room_type_update": "修改房型",
    "room_create": "新增房间", "room_update": "修改房间", "room_bulk_create": "批量建立房间",
    "lodging_pref_save": "保存住宿意愿", "lodging_pref_batch": "批量设置住宿意愿",
    "lodging_manual_assign": "人工安排住宿", "lodging_unassign": "取消住宿安排", "lodging_swap": "交换房间",
    "lodging_mode_change": "调整单住方式", "lodging_lock_change": "调整人工锁定",
    "lodging_allocation_apply": "写入分房结果", "lodging_release": "释放房源",
    "checkin": "签到", "checkin_batch": "批量签到", "checkin_revoke": "撤销签到",
    "checkin_import_commit": "导入签到表", "stay_import_commit": "导入实际入住",
    "stay_verify": "核实实际入住", "contact_log": "联系登记", "arrival_plan": "设置到达计划",
    "participant_status": "修改人员状态", "batch_update": "批量修改人员",
    "task_create": "新增任务", "task_update": "更新任务", "task_log": "任务处理记录",
    "history_restore": "历史状态恢复", "package_merge": "数据包合并", "package_full_restore": "完整备份恢复",
    "sync_conflict_resolve": "冲突处理",
}

CODE_LABELS = {
    "room_over_capacity": "房间超额分配", "duplicate_lodging": "同一人员重复住宿",
    "assignment_newer_local": "本机已有更新的住宿安排",
    "duplicate_checkin": "多台设备重复签到",
    "roommate_relation_mismatch": "合住关系不一致", "exclusive_room_padded": "独占房间被补位",
    "checked_in_reassigned": "已入住人员被重新安排", "declined_with_actual_stay": "确认不来但存在实际入住",
    "field_def_inactive": "使用已停用字段", "expert_merged_reference": "引用已合并专家档案",
    "assignment_room_missing": "安排指向的房间不存在", "delete_vs_modify": "一方删除一方修改",
    "create_on_existing": "把已存在对象当作新建", "missing_base": "缺少基础版本",
    "unsupported_object": "不支持的对象类型", "delete_lock": "人工锁定被解除",
    "field_conflict": "字段冲突", "self_instance_full": "来源实例与本机相同",
    "duplicate_instance": "实例身份重复", "duplicate_instance_event": "来源事件与本机实例冲突",
    "scope_leak": "包含其他会议数据", "missing_dependency": "缺少基础版本或中间事件",
    "attachment_identity": "附件编号内容冲突", "attachment_incomplete": "附件缺失或损坏",
    "target_not_empty": "目标实例已有业务数据", "schema_too_new": "数据包版本高于本机",
    "schema_too_old": "数据包版本过旧", "plan_stale": "预览后数据已变化", "plan_expired": "预览已过期",
}


def field_label(key: str | None) -> str:
    if not key:
        return ""
    if str(key).startswith("custom."):
        return "自定义字段"
    return FIELD_LABELS.get(key, key)


def status_label(value: str | None) -> str:
    if value is None:
        return ""
    return STATUS_LABELS.get(str(value), str(value))


def object_label(value: str | None) -> str:
    return OBJECT_LABELS.get(str(value), str(value)) if value else ""


def event_label(value: str | None) -> str:
    return EVENT_LABELS.get(str(value), str(value)) if value else ""


def code_label(value: str | None) -> str:
    return CODE_LABELS.get(str(value), str(value)) if value else ""


def value_label(key: str, value):
    """状态类字段值转中文；其他值原样返回。"""
    if isinstance(value, bool):
        return "是" if value else "否"
    if value is None:
        return "（空）"
    if key in ("attendance_status", "contact_status", "checkin_status", "lodging_status", "status",
               "occupancy_mode", "priority", "severity", "verify_status", "single_preference",
               "arrival_status", "kind", "resolution", "merge_kind"):
        return status_label(value)
    return value


def dictionary() -> dict:
    return {"objects": OBJECT_LABELS, "fields": FIELD_LABELS, "statuses": STATUS_LABELS,
            "events": EVENT_LABELS, "codes": CODE_LABELS}

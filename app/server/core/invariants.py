"""业务不变量校验：在写入事务提交前执行，失败整次回滚（S1 5.2/5.3）。

覆盖 P1 相关项：
- 人员/会议/单位/部门/字段的归属关系必须有效；
- 同一会议同一专家不得有两条有效记录；
- 无有效归属的字段值不得存在；
- 历史表由数据库触发器保证不可改（见 002 迁移）。
"""

from __future__ import annotations

from collections.abc import Callable

import sqlite3


class InvariantError(RuntimeError):
    """不变量被破坏，事务必须回滚。"""


VALIDATORS: list[Callable[[sqlite3.Connection], list[str]]] = []


def validator(fn: Callable[[sqlite3.Connection], list[str]]) -> None:
    VALIDATORS.append(fn)


def run_validators(conn: sqlite3.Connection) -> None:
    problems: list[str] = []
    for fn in VALIDATORS:
        try:
            problems.extend(fn(conn))
        except sqlite3.OperationalError:
            # 早期结构（如仅 001）尚未建立业务表时，对应校验不适用
            continue
    if problems:
        head = "；".join(problems[:8])
        more = f"（共 {len(problems)} 项）" if len(problems) > 8 else ""
        raise InvariantError("数据不变量校验失败：" + head + more)


def _core(conn: sqlite3.Connection) -> list[str]:
    p: list[str] = []

    row = conn.execute("SELECT COUNT(*) AS c FROM conference WHERE TRIM(COALESCE(name,'')) = ''").fetchone()
    if row["c"]:
        p.append(f"存在 {row['c']} 个未命名会议")

    row = conn.execute(
        """SELECT COUNT(*) AS c FROM participant p
           LEFT JOIN conference c ON c.conference_id = p.conference_id
           WHERE c.conference_id IS NULL"""
    ).fetchone()
    if row["c"]:
        p.append(f"存在 {row['c']} 条人员记录归属的会议不存在")

    row = conn.execute(
        """SELECT COUNT(*) AS c FROM participant p
           LEFT JOIN expert e ON e.expert_id = p.expert_id
           WHERE p.expert_id IS NOT NULL AND e.expert_id IS NULL"""
    ).fetchone()
    if row["c"]:
        p.append(f"存在 {row['c']} 条人员记录关联的专家不存在")

    row = conn.execute(
        """SELECT conference_id, expert_id, COUNT(*) AS c FROM participant
           WHERE expert_id IS NOT NULL AND is_void = 0
           GROUP BY conference_id, expert_id HAVING c > 1"""
    ).fetchall()
    for item in row:
        p.append(f"会议 {item['conference_id']} 中专家 {item['expert_id']} 重复 {item['c']} 次")

    row = conn.execute(
        """SELECT COUNT(*) AS c FROM expert e
           LEFT JOIN org o ON o.org_id = e.org_id
           WHERE e.org_id IS NOT NULL AND o.org_id IS NULL"""
    ).fetchone()
    if row["c"]:
        p.append(f"存在 {row['c']} 位专家关联的单位不存在")

    row = conn.execute(
        """SELECT COUNT(*) AS c FROM expert e
           LEFT JOIN dept d ON d.dept_id = e.dept_id
           WHERE e.dept_id IS NOT NULL AND d.dept_id IS NULL"""
    ).fetchone()
    if row["c"]:
        p.append(f"存在 {row['c']} 位专家关联的部门不存在")

    row = conn.execute(
        """SELECT COUNT(*) AS c FROM dept d
           LEFT JOIN org o ON o.org_id = d.org_id
           WHERE o.org_id IS NULL"""
    ).fetchone()
    if row["c"]:
        p.append(f"存在 {row['c']} 个部门归属的单位不存在")

    row = conn.execute(
        """SELECT COUNT(*) AS c FROM org o
           LEFT JOIN org parent ON parent.org_id = o.parent_id
           WHERE o.parent_id IS NOT NULL AND parent.org_id IS NULL"""
    ).fetchone()
    if row["c"]:
        p.append(f"存在 {row['c']} 个单位归属的上级单位不存在")

    row = conn.execute(
        """SELECT COUNT(*) AS c FROM field_def f
           LEFT JOIN conference c ON c.conference_id = f.conference_id
           WHERE f.conference_id IS NOT NULL AND c.conference_id IS NULL"""
    ).fetchone()
    if row["c"]:
        p.append(f"存在 {row['c']} 个字段归属的会议不存在")

    row = conn.execute(
        """SELECT COUNT(*) AS c FROM field_def
           WHERE scope NOT IN ('expert','participant','org')"""
    ).fetchone()
    if row["c"]:
        p.append(f"存在 {row['c']} 个字段的作用域非法")

    row = conn.execute(
        """SELECT COUNT(*) AS c FROM field_value v
           LEFT JOIN expert e ON e.expert_id = v.owner_id
           WHERE v.owner_type = 'expert' AND e.expert_id IS NULL"""
    ).fetchone()
    if row["c"]:
        p.append(f"存在 {row['c']} 条无归属的专家字段值")

    row = conn.execute(
        """SELECT COUNT(*) AS c FROM field_value v
           LEFT JOIN participant pa ON pa.participant_id = v.owner_id
           WHERE v.owner_type = 'participant' AND pa.participant_id IS NULL"""
    ).fetchone()
    if row["c"]:
        p.append(f"存在 {row['c']} 条无归属的人员字段值")

    return p


validator(_core)

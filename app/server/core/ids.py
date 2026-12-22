"""唯一标识：UUIDv7（时间有序、跨设备不碰撞）。

约束（需求说明 §4.2、§12.3）：
- 不使用姓名、手机号、自增 ID 作为业务主键；
- 所有对象 ID 在任意设备生成都不重复。
"""

from __future__ import annotations

import os
import random
import time
import uuid

_COUNTER_LOCK = None


def uuid7() -> str:
    """RFC 9562 UUIDv7：48 位毫秒时间 + 版本位 + 随机。"""
    ms = int(time.time() * 1000) & ((1 << 48) - 1)
    rand_a = random.getrandbits(12)
    rand_b = random.getrandbits(62)
    value = (ms << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
    return str(uuid.UUID(int=value))


def uuid4() -> str:
    return str(uuid.uuid4())


def new_device_id() -> str:
    return "dev-" + uuid7()


def short_id(prefix: str = "") -> str:
    raw = uuid7().replace("-", "")[-16:]
    return f"{prefix}{raw}" if prefix else raw


def temp_dir_name() -> str:
    return os.urandom(8).hex()

"""数据包加解密：成熟库 AES-256-GCM + PBKDF2-HMAC-SHA256（不自行设计算法）。

- 每次加密使用独立随机盐与随机 nonce；
- 认证附加数据（AAD）绑定数据包编号、类型、格式版本与创建时间，防止清单被替换；
- 密码只以派生密钥形式存在于内存，不写入数据包、日志或配置；
- 解密失败不区分“密码错误”与“数据被篡改”，统一拒绝（这是 GCM 的正确行为）。
"""

from __future__ import annotations

import base64
import hashlib
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes

ALGORITHM = "AES-256-GCM"
KDF = "PBKDF2-HMAC-SHA256"
ITERATIONS = 300_000
SALT_BYTES = 16
NONCE_BYTES = 12
KEY_BYTES = 32
MIN_PASSWORD_LENGTH = 8


class PackageCryptoError(ValueError):
    """密码错误、数据被篡改或加密参数非法。"""


def derive_key(password: str, salt: bytes, iterations: int = ITERATIONS) -> bytes:
    if not password:
        raise PackageCryptoError("数据包密码不能为空")
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=salt, iterations=iterations)
    return kdf.derive(password.encode("utf-8"))


def check_password_strength(password: str) -> None:
    if len(str(password or "")) < MIN_PASSWORD_LENGTH:
        raise PackageCryptoError(f"数据包密码至少 {MIN_PASSWORD_LENGTH} 位")


def encrypt(plain: bytes, password: str, *, aad: bytes, iterations: int = ITERATIONS) -> dict:
    """返回加密参数（可公开写入清单）与密文。"""
    check_password_strength(password)
    salt = os.urandom(SALT_BYTES)
    nonce = os.urandom(NONCE_BYTES)
    key = derive_key(password, salt, iterations)
    ciphertext = AESGCM(key).encrypt(nonce, plain, aad)
    return {
        "algorithm": ALGORITHM,
        "kdf": KDF,
        "iterations": int(iterations),
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": ciphertext,
        "plain_sha256": hashlib.sha256(plain).hexdigest(),
    }


def decrypt(ciphertext: bytes, password: str, params: dict, *, aad: bytes) -> bytes:
    try:
        if params.get("algorithm") != ALGORITHM or params.get("kdf") != KDF:
            raise PackageCryptoError("加密算法不在支持范围")
        salt = base64.b64decode(params["salt"])
        nonce = base64.b64decode(params["nonce"])
        iterations = int(params.get("iterations") or ITERATIONS)
        if iterations < 100_000 or iterations > 5_000_000:
            raise PackageCryptoError("密钥派生参数不合理")
        if len(salt) != SALT_BYTES or len(nonce) != NONCE_BYTES:
            raise PackageCryptoError("加密参数长度异常")
        key = derive_key(password, salt, iterations)
        plain = AESGCM(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise PackageCryptoError("解密失败：密码不正确，或数据包已被修改/损坏") from exc
    except PackageCryptoError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PackageCryptoError("解密失败：加密参数损坏") from exc
    digest = hashlib.sha256(plain).hexdigest()
    if params.get("plain_sha256") and digest != params["plain_sha256"]:
        raise PackageCryptoError("解密后内容校验不一致，数据包可能被修改")
    return plain

"""数据包容器（.conference）：外层 ZIP + 加密负载。

结构：
    <名称>.conference            （ZIP，deflate）
      envelope.json              （明文信封：编号/类型/格式/版本/来源实例/份数统计/加密参数/负载校验）
      payload.enc                （加密负载：内层 ZIP 的全部字节，AES-256-GCM）

内层负载（解密后）：
      package.json               内容清单（完整、含附件与事件清单、逐文件校验值）
      events.jsonl               事件与对象版本
      objects.json               当前对象快照（完整备份/单会议初始数据）
      meta.json                  会议、字段定义、模板、配置等
      attachments/<sha256>_<名>   证据附件
      raw/<...>                  原始导入文件（仅完整备份或显式共享）
      legacy/<...>               历史版本导出（可选）

安全：
- 只按数据读取，任何文件都不会被打开或执行；
- 拒绝绝对路径、盘符、`..`、符号链接、Windows 非法名；
- 校验压缩比、条目数、解压总量，防止解压炸弹；
- 解密、逐文件 SHA-256、内容清单一致性三方校验全部通过才进入预览。
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path

from . import crypto

FORMAT_VERSION = 1
SUPPORTED_FORMAT_VERSIONS = {1}
MAX_PACKAGE_BYTES = 1024 * 1024 * 1024
MAX_PAYLOAD_BYTES = 1536 * 1024 * 1024
MAX_ENTRIES = 20000
MAX_RATIO = 300

CLASSIFY_EXT = {"full": "完整备份包", "meeting": "单次会议包", "incremental": "增量变更包"}

FORBIDDEN_EXTENSIONS = {
    ".exe", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse",
    ".scr", ".msi", ".msp", ".dll", ".sys", ".drv", ".lnk", ".reg", ".hta", ".jar",
    ".sh", ".py", ".pyw", ".wsf", ".cpl", ".inf", ".url", ".apk", ".app", ".dmg",
}
_FORBIDDEN_NAME = re.compile(r'(^[\\/])|(^[A-Za-z]:)|(\\\\)|(:)|(^~)')


class PackageFormatError(ValueError):
    """格式非法、版本不兼容、内容清单不一致。"""


class PackageSecurityError(ValueError):
    """路径越界、可疑内容、解压炸弹。"""


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def aad_text(envelope: dict) -> bytes:
    return "|".join([
        str(envelope.get("package_id")), str(envelope.get("package_type")),
        str(envelope.get("format_version")), str(envelope.get("created_at")),
        str(envelope.get("source_instance")),
    ]).encode("utf-8")


def _safe_rel(name: str) -> str:
    raw = str(name).replace("\\", "/")
    if not raw or raw.endswith("/"):
        raise PackageSecurityError("数据包内存在空路径或目录项")
    if _FORBIDDEN_NAME.search(raw) or ".." in raw.split("/"):
        raise PackageSecurityError(f"数据包内路径不安全：{name}")
    if any(part in ("", ".", "..") for part in raw.split("/")):
        raise PackageSecurityError(f"数据包内路径不规范：{name}")
    return raw


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return (mode & 0o170000) == 0o120000


def _check_limits(entries: list[zipfile.ZipInfo], total: int, compressed: int, where: str) -> None:
    if len(entries) > MAX_ENTRIES:
        raise PackageSecurityError(f"{where}条目过多（{len(entries)}），拒绝处理")
    if total > MAX_PAYLOAD_BYTES:
        raise PackageSecurityError(f"{where}解压后超过 1.5 GB 限制，拒绝处理")
    if compressed > 0 and total > max(compressed * MAX_RATIO, 64 * 1024 * 1024):
        raise PackageSecurityError(f"{where}压缩比异常，可能是解压炸弹，拒绝处理")


def build(payload_files: dict[str, bytes], *, envelope_core: dict, password: str,
          iterations: int | None = None, compress_level: int = 6) -> tuple[bytes, dict]:
    """生成完整数据包字节；返回 (文件字节, 信封)。"""
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED, compresslevel=compress_level) as zf:
        for name, data in payload_files.items():
            safe = _safe_rel(name)
            zf.writestr(safe, data)
    plain = inner.getvalue()

    aad = aad_text(envelope_core)
    params = ({"iterations": iterations} if iterations else {})
    enc = crypto.encrypt(plain, password, aad=aad, **params)
    enc_public = {k: v for k, v in enc.items() if k != "ciphertext"}
    ciphertext = enc["ciphertext"]

    envelope = {
        **envelope_core,
        "encryption": enc_public,
        "payload": {"name": "payload.enc", "size": len(ciphertext), "sha256": _sha_bytes(ciphertext),
                    "plain_sha256": enc["plain_sha256"], "plain_size": len(plain)},
    }
    envelope_json = json.dumps(envelope, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")

    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w", zipfile.ZIP_DEFLATED, compresslevel=compress_level) as zf:
        zf.writestr("envelope.json", envelope_json)
        zf.writestr("payload.enc", ciphertext)
    return outer.getvalue(), envelope


def read_envelope(path: Path) -> dict:
    """读取明文信封（不解密），用于导入前展示来源与类型。"""
    size = path.stat().st_size
    if size <= 0 or size > MAX_PACKAGE_BYTES:
        raise PackageFormatError("数据包文件大小异常")
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            if "envelope.json" not in names:
                raise PackageFormatError("不是有效的 .conference 数据包（缺少信封）")
            raw = zf.read("envelope.json")
    except zipfile.BadZipFile as exc:
        raise PackageFormatError("数据包文件已损坏，无法作为 ZIP 读取") from exc
    try:
        envelope = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise PackageFormatError("数据包信封损坏") from exc
    if int(envelope.get("format_version") or 0) not in SUPPORTED_FORMAT_VERSIONS:
        raise PackageFormatError(
            f"数据包格式版本 {envelope.get('format_version')} 不在当前程序支持范围"
            f"（支持 {sorted(SUPPORTED_FORMAT_VERSIONS)}），不能导入")
    if envelope.get("package_type") not in CLASSIFY_EXT:
        raise PackageFormatError("数据包类型未识别，拒绝导入")
    if not envelope.get("package_id") or not envelope.get("source_instance"):
        raise PackageFormatError("数据包信封缺少编号或来源实例")
    return envelope


def read_payload(path: Path, envelope: dict, password: str) -> dict[str, bytes]:
    """解密 + 校验 + 解出内层文件字典（键为安全相对路径）。"""
    size = path.stat().st_size
    if size <= 0 or size > MAX_PACKAGE_BYTES:
        raise PackageFormatError("数据包文件大小异常")
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
            total = sum(i.file_size for i in infos)
            _check_limits(infos, total, size, "数据包")
            for info in infos:
                if _is_symlink(info):
                    raise PackageSecurityError(f"数据包内含符号链接：{info.filename}")
                _safe_rel(info.filename) if not info.is_dir() else None
            if "payload.enc" not in zf.namelist():
                raise PackageFormatError("数据包缺少加密负载")
            ciphertext = zf.read("payload.enc")
    except zipfile.BadZipFile as exc:
        raise PackageFormatError("数据包文件已损坏，无法作为 ZIP 读取") from exc

    declared = (envelope.get("payload") or {})
    if declared.get("size") and int(declared["size"]) != len(ciphertext):
        raise PackageFormatError("加密负载长度与信封不一致，文件可能被替换或截断")
    if declared.get("sha256") and declared["sha256"] != _sha_bytes(ciphertext):
        raise PackageFormatError("加密负载校验值与信封不一致，文件已被修改")

    plain = crypto.decrypt(ciphertext, password, envelope.get("encryption") or {}, aad=aad_text(envelope))
    if declared.get("plain_size") and int(declared["plain_size"]) != len(plain):
        raise PackageFormatError("解密后长度与信封不一致")

    files: dict[str, bytes] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(plain)) as zf:
            infos = zf.infolist()
            total = sum(i.file_size for i in infos)
            _check_limits(infos, total, len(plain), "负载")
            for info in infos:
                if info.is_dir():
                    continue
                if _is_symlink(info):
                    raise PackageSecurityError(f"负载内含符号链接：{info.filename}")
                rel = _safe_rel(info.filename)
                if Path(rel).suffix.lower() in FORBIDDEN_EXTENSIONS:
                    raise PackageSecurityError(f"数据包内含不允许自动处理的文件：{info.filename}")
                files[rel] = zf.read(info)
    except zipfile.BadZipFile as exc:
        raise PackageSecurityError("解密后的负载不是有效 ZIP，数据包可能已损坏") from exc

    if "package.json" not in files:
        raise PackageFormatError("数据包缺少内容清单 package.json")
    manifest = json.loads(files["package.json"].decode("utf-8"))
    _verify_manifest(envelope, manifest, files)
    return files


def _verify_manifest(envelope: dict, manifest: dict, files: dict[str, bytes]) -> None:
    for key in ("package_id", "package_type", "created_at", "source_instance"):
        if str(manifest.get(key)) != str(envelope.get(key)):
            raise PackageFormatError(f"内容清单与信封不一致（{key}），数据包可能被替换")
    if int(manifest.get("format_version") or 0) != int(envelope.get("format_version") or 0):
        raise PackageFormatError("内容清单格式版本与信封不一致")
    for item in manifest.get("files") or []:
        rel = _safe_rel(item["path"])
        data = files.get(rel)
        if data is None:
            raise PackageFormatError(f"内容清单声明的文件缺失：{rel}")
        if int(item.get("size", -1)) != len(data):
            raise PackageFormatError(f"文件大小与清单不一致：{rel}")
        if item.get("sha256") and item["sha256"] != _sha_bytes(data):
            raise PackageFormatError(f"文件校验值与清单不一致：{rel}")
    for rel in files:
        if rel == "package.json":
            continue
        if not any(_safe_rel(i["path"]) == rel for i in manifest.get("files") or []):
            raise PackageFormatError(f"数据包含未登记文件：{rel}")


def write_to(path: Path, data: bytes) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    return {"size": path.stat().st_size, "sha256": _sha_bytes(data)}

"""Agent 的 API Key 存储。

只在当前 Windows 账户能解开（DPAPI），文件落在 data/agent_secrets.bin：

- 不进 gallery.db，也不进 data/index.json；
- 备份只打包 CODE_FILES + 库快照，天然不会带上它；
- 日志里永远不打印完整 key（对外只给掩码）。
"""
import ctypes
import ctypes.wintypes as wt
import json
import os

import db

_PATH = os.path.join(db.DATA_DIR, "agent_secrets.bin")

# CryptProtectData / CryptUnprotectData 的 DATA_BLOB
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> "_Blob":
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def _protect(data: bytes) -> bytes:
    src = _blob(data)
    out = _Blob()
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out))
    if not ok:
        raise OSError("DPAPI 加密失败")
    try:
        return bytes(ctypes.string_at(out.pbData, out.cbData))
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _unprotect(data: bytes) -> bytes:
    src = _blob(data)
    out = _Blob()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out))
    if not ok:
        raise OSError("DPAPI 解密失败（换 Windows 账户或文件被拷到别的机器就会这样）")
    try:
        return bytes(ctypes.string_at(out.pbData, out.cbData))
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


DEFAULTS = {"provider": "deepseek", "model": "deepseek-flash", "key": "", "thinking": ""}


def load() -> dict:
    """读配置；文件不在/解不开都当没配过，不让 Agent 因为配置坏了而整块挂掉。"""
    cfg = dict(DEFAULTS)
    try:
        with open(_PATH, "rb") as f:
            data = json.loads(_unprotect(f.read()).decode("utf-8"))
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
    except Exception:
        pass
    return cfg


def save(**patch) -> dict:
    cfg = load()
    for k, v in patch.items():
        if k in DEFAULTS and v is not None:
            cfg[k] = str(v).strip()
    os.makedirs(os.path.dirname(_PATH), exist_ok=True)
    with open(_PATH, "wb") as f:
        f.write(_protect(json.dumps(cfg, ensure_ascii=False).encode("utf-8")))
    return cfg


def masked(cfg: dict) -> str:
    key = cfg.get("key") or ""
    if len(key) <= 8:
        return "已配置" if key else ""
    return key[:4] + "…" + key[-4:]

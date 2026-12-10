"""离线卡密授权：Ed25519 验签 + 机器码绑定 + 试用期。

设计要点
--------
1. 私钥只存在于签发端（tools/keygen.py），永远不进安装包；程序里只内置公钥。
2. 卡密 = 10 字节 payload 的 base32 + "-" + 64 字节签名的 base32。
   可以整串粘贴，也可以做成 .key 文件让用户选择导入。
3. 完全不联网：到期日、绑定机器码全部写在被签名的 payload 里，本地验签即可。

payload 布局（10 字节，struct "<B I I B"）
    b0    版本号（当前 1）
    b1-4  到期日，自 EPOCH 起的天数（0 表示永久）
    b5-8  机器码前 4 字节（全 0 表示不绑机）
    b9    功能位（预留，当前 0）
"""
import base64
import datetime as _dt
import hashlib
import json
import os
import struct
import sys
import time

EPOCH = 1735689600          # 2025-01-01 00:00:00 UTC，到期天数从这里起算
TRIAL_DAYS = 7              # 未激活可全功能试用的天数
STATE_NAME = "license.json"  # 存在 GALLERY_HOME 下

# ---- 公钥：由 tools/keygen.py init 生成后回填（私钥绝不写入本文件） ----
PUB_B64 = "nh/1ER6BOBGIsBOpS2v1Yf43Hy9uYncqfsfK6q581nk="

# ---- 版本与授权中心 ----
# 出包前把这个号往上抬一位，客户端就靠它跟授权中心比对"该不该升级"。
# 注意：这里必须和 tools\ZhenCang.iss 里的 MyAppVersion 保持一致，
# 否则界面显示的版本号会和安装包对不上（1.0.3 / 1.0.5 那次就是这么错的）。
APP_VERSION = "1.0.50"

# 授权中心地址。留空 = 完全离线、不上报（也就看不见客户）；部署好之后填进来重新打包。
# 账号中心默认地址（客户端登录页可改，写进 center_url.txt 优先）。
# 现在是公网正式地址（腾讯云首尔 + zhencang.xyz 域名）。
# CENTER_URL 为域名（首选）。同一台服务器的 IP 兜底放在本地 local_secret.py（不进 Git）：
# 域名解析或证书万一出问题时客户端自动退回 IP；仓库里的版本没有该文件，只用域名。
CENTER_URL = "https://zhencang.xyz"
try:
    from local_secret import CENTER_URL_BACKUP  # noqa: F401  本机私有，见 .gitignore
except Exception:
    CENTER_URL_BACKUP = ""

# 收费策略：True = 测试阶段，到期也不锁功能、不提示续费；
#           正式按月收费时改成 False，到期即整站锁定，管理员续费后才解开。
TEST_PHASE = True

OFFLINE_DAYS = 30

_B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


# ---------------------------------------------------------------- 编解码
def _b32e(b: bytes) -> str:
    out = []
    for i in range(0, len(b), 5):
        chunk = b[i:i + 5]
        n = 0
        for j, byte in enumerate(chunk):
            n |= byte << (8 * (4 - j))
        for k in range(len(chunk) * 8 // 5 + (1 if len(chunk) * 8 % 5 else 0)):
            out.append(_B32[(n >> (35 - 5 * k)) & 31])
    return "".join(out).rstrip("=")


def _b32d(s: str) -> bytes:
    s = s.strip().replace("=", "").upper()
    n = 0
    bits = 0
    buf = bytearray()
    for ch in s:
        v = _B32.find(ch)
        if v < 0:
            continue
        n = (n << 5) | v
        bits += 5
        if bits >= 8:
            bits -= 8
            buf.append((n >> bits) & 0xFF)
    return bytes(buf)


# ---------------------------------------------------------------- 机器码
_machine_cache = None


def machine_id() -> str:
    """本机唯一标识：注册表 MachineGuid + 网卡 MAC，取 sha256 前 16 位十六进制。"""
    global _machine_cache
    if _machine_cache:
        return _machine_cache
    guid = ""
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography")
        guid, _ = winreg.QueryValueEx(k, "MachineGuid")
        winreg.CloseKey(k)
    except Exception:
        guid = ""
    try:
        import uuid
        mac = str(uuid.getnode())
    except Exception:
        mac = ""
    import platform
    raw = "|".join([str(guid), mac, platform.node()])
    _machine_cache = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16].upper()
    return _machine_cache


def machine_tag() -> int:
    """机器码压成 4 字节，供 payload 使用。"""
    h = hashlib.sha256(machine_id().encode("utf-8")).digest()
    return struct.unpack(">I", h[:4])[0]


# ---------------------------------------------------------------- 路径
def home() -> str:
    """数据根目录：优先环境变量，其次 exe 同级 data_home，不可写则退到 LOCALAPPDATA。"""
    h = os.environ.get("GALLERY_HOME")
    if h:
        return h
    if getattr(sys, "frozen", False):
        d = os.path.join(os.path.dirname(sys.executable), "data_home")
        try:
            os.makedirs(d, exist_ok=True)
            probe = os.path.join(d, ".w")
            with open(probe, "w") as f:
                f.write("1")
            os.remove(probe)
            return d
        except Exception:
            base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
            d2 = os.path.join(base, "ZhenCang", "data_home")
            os.makedirs(d2, exist_ok=True)
            return d2
    return os.path.dirname(os.path.abspath(__file__))


def state_path() -> str:
    d = home()
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, STATE_NAME)


def _read_state() -> dict:
    try:
        with open(state_path(), "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _write_state(st: dict):
    try:
        tmp = state_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
        os.replace(tmp, state_path())
    except Exception:
        pass


# ---------------------------------------------------------------- 卡密解析与验签
def _pubkey():
    if not PUB_B64:
        return None
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        return Ed25519PublicKey.from_public_bytes(base64.b64decode(PUB_B64))
    except Exception:
        return None


def parse_key(text: str):
    """解析并验签。成功返回 payload dict，失败返回 (None, 原因)。"""
    if not text:
        return None, "卡密是空的"
    clean = "".join(text.split())
    # 允许 "ARLIB-xxx-yyy" 这类前缀
    if "-" in clean and clean.upper().startswith("ARLIB"):
        clean = clean[5:]
    if "-" not in clean:
        return None, "卡密格式不对（缺少分段符）"
    head, _, tail = clean.partition("-")
    payload_b = _b32d(head)
    sig_b = _b32d(tail)
    if len(payload_b) < 10:
        return None, "卡密内容不完整"
    if len(sig_b) != 64:
        return None, "签名段长度不对"
    pk = _pubkey()
    if pk is None:
        return None, "本程序未内置公钥，无法校验"
    try:
        pk.verify(sig_b, payload_b[:10])
    except Exception:
        return None, "卡密无效（签名校验未通过）"
    ver, exp_days, mach_tag, flags = struct.unpack("<B I I B", payload_b[:10])
    if ver != 1:
        return None, f"卡密版本不认识（v{ver}）"
    until = 0
    if exp_days:
        until = EPOCH + exp_days * 86400
    if mach_tag and mach_tag != machine_tag():
        return None, "这张卡密绑定了另一台电脑"
    return {"until": until, "mach": mach_tag, "flags": flags}, ""


# ---------------------------------------------------------------- 状态
def status(force_trial_reset: bool = False) -> dict:
    """当前授权状态。任何调用都会顺手启动/推进试用计时。"""
    st = _read_state()
    if force_trial_reset:
        st.pop("first_run", None)
    now = int(time.time())
    # 试用起点：第一次运行时落盘
    first = st.get("first_run")
    if not first:
        first = now
        st["first_run"] = first
        _write_state(st)
    key = (st.get("key") or "").strip()
    result = {
        "activated": False,
        "ok": False,
        "until": 0,
        "until_text": "",
        "days_left": 0,
        "trial": True,
        "trial_left": max(0, TRIAL_DAYS - (now - int(first)) // 86400),
        "machine": machine_id(),
        "msg": "",
        "trial_days": TRIAL_DAYS,
    }
    if key:
        payload, why = parse_key(key)
        if payload is None:
            result["msg"] = why
        else:
            result["activated"] = True
            result["trial"] = False
            until = payload["until"]
            if until == 0:
                result["ok"] = True
                result["days_left"] = 9999
                result["until_text"] = "永久"
            else:
                left = (until - now) // 86400
                result["until"] = until
                result["days_left"] = int(left)
                result["until_text"] = _dt.datetime.fromtimestamp(until).strftime("%Y-%m-%d")
                if until <= now:
                    result["ok"] = False
                    result["msg"] = f"授权已于 {result['until_text']} 到期"
                    result["days_left"] = 0
                else:
                    result["ok"] = True
                    if left <= 15:
                        result["msg"] = f"授权还剩 {left} 天，记得续费"
                    else:
                        result["msg"] = ""
            _write_state(st)
            return result
    # 未激活：看试用
    if result["trial_left"] > 0:
        result["ok"] = True
        result["msg"] = f"试用中，还剩 {result['trial_left']} 天"
    else:
        result["ok"] = False
        result["msg"] = f"{TRIAL_DAYS} 天试用已结束，请输入卡密激活"
    return result


def activate(text: str) -> dict:
    """校验并保存卡密。返回 {"ok":bool, "msg":str, "status":...}"""
    payload, why = parse_key(text)
    if payload is None:
        return {"ok": False, "msg": why}
    st = _read_state()
    if not st.get("first_run"):
        st["first_run"] = int(time.time())
    st["key"] = "".join(text.split())
    st["activated_at"] = int(time.time())
    _write_state(st)
    s = status()
    return {"ok": bool(s["ok"]), "msg": s["msg"] or "激活成功", "status": s}

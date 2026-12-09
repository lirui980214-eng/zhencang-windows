"""启动资产库主服务 8848（不依附 Agent 会话，可被 WMI/计划任务安全拉起）。

用法：
    python tools\\serve_8848.py          # 默认 8848
    VALIB_PORT=8888 python tools\\serve_8848.py

为什么要单独写这个入口：
    通过 Win32_Process.Create 启动时拿不到外部环境变量；把模式写进脚本里就与启动方式无关了。
    本机网页版是「自己的库」：GALLERY_MULTI=0 + GALLERY_OPEN=1，打开即用、不要账密。
    stdout/stderr 写进 logs\\u8848.out|.err，保持原有排查口径。
"""
import os
import sys

LIB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(LIB)
if LIB not in sys.path:
    sys.path.insert(0, LIB)

LOG_DIR = os.path.join(LIB, "logs")
os.makedirs(LOG_DIR, exist_ok=True)

_out = open(os.path.join(LOG_DIR, "u8848.out"), "a", encoding="utf-8", buffering=1)
_err = open(os.path.join(LOG_DIR, "u8848.err"), "a", encoding="utf-8", buffering=1)
sys.stdout = _out
sys.stderr = _err

# 本机网页版 = 自己的资产库：不开多用户登录门（那是客户端/官网那套），
# 打开 8848 直接就是库，不用账密。账号中心在 8890，两边分开。
os.environ["GALLERY_MULTI"] = "0"
os.environ["GALLERY_OPEN"] = "1"
os.environ.pop("GALLERY_CLIENT", None)

import socket  # noqa: E402
import subprocess  # noqa: E402


def ensure_gateway():
    """AI 板块的 DeepSeek 走真域名（chat.deepseek.com → 本机 443 网关），
    网关没起来时那个 iframe 就只剩转圈。服务启动时顺手把它拉起来：
    已经在监听就直接返回；脚本缺失/启动失败只记日志，不影响主服务。
    """
    gw = os.path.join(LIB, "tools", "ds-gateway", "gateway.py")
    if not os.path.exists(gw):
        return
    probe = socket.socket()
    probe.settimeout(0.4)
    try:
        probe.connect(("127.0.0.1", 443))
        return
    except OSError:
        pass
    finally:
        probe.close()
    try:
        subprocess.Popen(
            [sys.executable, gw],
            cwd=os.path.dirname(gw),
            stdout=open(os.path.join(LOG_DIR, "ds-gateway.out"), "a", encoding="utf-8"),
            stderr=open(os.path.join(LOG_DIR, "ds-gateway.err"), "a", encoding="utf-8"),
            creationflags=0x00000008 | 0x08000000,  # DETACHED_PROCESS | CREATE_NO_WINDOW
        )
    except Exception as exc:
        sys.stderr.write("网关拉起失败：%r\n" % (exc,))


ensure_gateway()

import uvicorn  # noqa: E402

port = int(os.environ.get("VALIB_PORT", "8848"))
# 播放条（anime_bar）按 GALLERY_PORT 回连服务；源码版也要跟实际监听端口一致
os.environ["GALLERY_PORT"] = str(port)
uvicorn.run("app:app", host="0.0.0.0", port=port, log_level="info")

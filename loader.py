"""帧藏后台服务：由原生 Windows 客户端启动和管理，不打开外部浏览器。

无控制台打包（windowed）时 sys.stdout / sys.stderr 是 None，uvicorn 一写日志就炸，
所以进任何业务代码之前先把这两条兜住。
"""
import os
import socket
import sys
import time

_T0 = time.time()


def _mark(tag: str) -> None:
    """启动打点：写进客户端日志，慢在哪一段一眼能看出来。"""
    print("[startup] %5.1fs  %s" % (time.time() - _T0, tag), flush=True)


if getattr(sys, "frozen", False):
    import multiprocessing
    multiprocessing.freeze_support()

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

os.environ.setdefault("GALLERY_CLIENT", "1")
# 1.0.34 起账号统一走云端中心：客户端必须登录（密码只在中心校验）
os.environ.setdefault("GALLERY_MULTI", "1")

HOST = "127.0.0.1"
BASE_PORT = int(os.environ.get("GALLERY_PORT", "8848"))


def _try_bind(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((HOST, port))
            return True
        except OSError:
            return False


def _free_port() -> int:
    # 宿主重启服务时，上一个实例可能还在退、端口还没松手。这里先在本端口上等一会，
    # 别急着往上换端口——宿主只认 GALLERY_PORT，换到 8949 它就等成「本地服务没有就绪」。
    import time as _t
    for _ in range(12):
        if _try_bind(BASE_PORT):
            return BASE_PORT
        _t.sleep(0.5)
    for p in range(BASE_PORT, BASE_PORT + 20):
        if _try_bind(p):
            return p
    return BASE_PORT


def _banner(port: int, data_dir: str):
    lines = [
        "",
        "  ============================================================",
        "    帧藏  ·  已启动",
        "",
        f"    访问地址： http://{HOST}:{port}/",
        f"    数据目录： {data_dir}",
        "",
        "    这个窗口就是服务本体，关掉它网页就打不开了。",
        "    最小化即可，不用一直摆在前面。",
        "  ============================================================",
        "",
    ]
    print("\n".join(lines), flush=True)


_mark("bind port")
port = _free_port()
_mark("port=%d" % port)
# 端口要写进环境里：app 的 _SELF_PORT、动漫播放条（anime_bar）都靠它回连自己这台服务，
# 客户端挑到 8948+ 之后不能还去连 8848。
os.environ["GALLERY_PORT"] = str(port)


def _gc_cache_later(host_dir: str) -> None:
    """起个后台线程，等页面安稳了再去收 WebView2 缓存，别跟启动抢磁盘。"""
    import threading

    def _run():
        time.sleep(20)
        try:
            import cache_gc
            freed = cache_gc.sweep(host_dir)
            if freed:
                print("[startup] cache swept %.1f MB" % (freed / 1048576.0), flush=True)
        except Exception as exc:
            print("缓存回收跳过：%r" % (exc,), flush=True)

    threading.Thread(target=_run, daemon=True, name="cache-gc").start()


def _install_host_watchdog() -> None:
    """热更新时新服务由独立助手拉起，不归原生宿主直接管理。

    助手会设置 ZC_HOST_PID=宿主进程号；宿主一退出，新服务（连同它拉起的
    BiliHost 等子进程）必须跟着退，避免关软件后留下孤儿后台。
    """
    if os.name != "nt":
        return
    raw = (os.environ.get("ZC_HOST_PID") or "").strip()
    if not raw.isdigit():
        return
    try:
        import ctypes
        import subprocess
        import threading
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
    except Exception:
        return
    hp = int(raw)
    if hp <= 0:
        return

    def _alive() -> bool:
        h = k32.OpenProcess(0x1000, False, hp)
        if not h:
            return False
        try:
            code = wintypes.DWORD(0)
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return False
            return int(code.value) == 259
        finally:
            k32.CloseHandle(h)

    def _run() -> None:
        while True:
            time.sleep(2.0)
            try:
                if _alive():
                    continue
                print("[startup] host %d exited, closing service tree" % hp, flush=True)
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(os.getpid())],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=10, creationflags=0x08000000)
                except Exception:
                    pass
            except Exception:
                pass
            os._exit(0)

    if _alive():
        threading.Thread(target=_run, daemon=True, name="host-watchdog").start()
    else:
        os._exit(0)


def main():
    _install_host_watchdog()
    _mark("import db")
    import db
    _mark("import app")
    import app as appmod
    _mark("import uvicorn")
    import uvicorn

    _gc_cache_later(getattr(appmod, "BILI_DIR", ""))

    # AI 板块的 DeepSeek 走真域名（客户端内核把域名指到本机），这个网关必须先在。
    # 起不来也只影响那一个内嵌站点，不能拖垮整个资产库。
    try:
        import ds_gateway
        ds_gateway.start(443)
    except Exception as exc:
        print("网关未启动：%r" % (exc,), flush=True)
    _mark("gateway")

    _banner(port, db.BASE_DIR)
    # 退出时别拖：uvicorn 默认要等 30 秒让长连接自己断，宿主重启服务正好卡在这 30 秒上，
    # 等成「本地服务没有就绪」。这里 1 秒收尾，端口立刻让出来。
    _mark("uvicorn.run")
    uvicorn.run(appmod.app, host=HOST, port=port, log_level="warning",
                log_config=None, timeout_graceful_shutdown=1)


if __name__ == "__main__":
    main()

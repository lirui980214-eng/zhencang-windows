"""客户端播放内核：libmpv。

切走标签时把正在播的这一集交给 libmpv 接着放（硬件解码 d3d11va），
片源统一 1080P，不再挂超分/滤镜链。

libmpv 的 client API 不是线程安全的：同一个句柄上并发调用会让它直接断言崩溃。
所以这里把 create/initialize/命令/读属性全部收在一个专属线程里，
外部只往队列里丢命令、从快照里读状态。
"""
import ctypes
import json
import os
import queue
import re
import sys
import threading
import time

_ROOT = os.path.dirname(os.path.abspath(__file__))
if getattr(sys, "frozen", False):
    _TOOLS = os.path.join(os.path.dirname(sys.executable), "tools")
else:
    _TOOLS = os.path.join(_ROOT, "tools")
if not os.path.isdir(os.path.join(_TOOLS, "anime-republic")):
    _TOOLS = os.path.join(_ROOT, "tools")

MPV_DIR = os.path.join(_TOOLS, "anime-republic")
MPV_DLL = os.path.join(MPV_DIR, "libmpv-2.dll")

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


_U32 = ctypes.WinDLL("user32")
_U32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, ctypes.c_uint]
_U32.SetWindowPos.restype = ctypes.c_int
_U32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
_U32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
_U32.IsWindowVisible.argtypes = [ctypes.c_void_p]
_U32.IsWindow.argtypes = [ctypes.c_void_p]
_U32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_U32.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]


# ---------------------------------------------------------------- 观看进度
# 弹窗关掉以后再点同一集，要接着上次的地方放，不能从头开始。
# 进度按片源地址存一份小 JSON，播的时候每几秒回写一次，窗口被关/停片时再补一记。
_PROG_LOCK = threading.Lock()
_PROG = None
_PROG_PATH = ""


def _prog_path():
    global _PROG_PATH
    if _PROG_PATH:
        return _PROG_PATH
    try:
        import db
        home = os.path.join(db.DATA_DIR, "anime-home")
    except Exception:
        home = os.path.join(_ROOT, "data", "anime-home")
    _PROG_PATH = os.path.join(home, "watch_progress.json")
    return _PROG_PATH


def _prog_load():
    global _PROG
    with _PROG_LOCK:
        if _PROG is not None:
            return _PROG
        _PROG = {}
        try:
            with open(_prog_path(), encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                _PROG = d
        except Exception:
            pass
        return _PROG


def _prog_get(url):
    """上次看到哪儿（秒）。没有记录 / 已经快看完，都返回 0。"""
    d = _prog_load()
    with _PROG_LOCK:
        rec = d.get(url) or {}
    try:
        pos = float(rec.get("t") or 0)
        dur = float(rec.get("d") or 0)
    except Exception:
        return 0.0
    if pos < 5:
        return 0.0
    if dur > 30 and pos > dur - 15:
        return 0.0          # 上一遍已经播到尾，这一遍从头放
    return pos


def _prog_put(url, pos, dur):
    if not url or pos is None:
        return
    try:
        pos = float(pos)
        dur = float(dur or 0)
    except Exception:
        return
    if pos < 5:
        return
    if dur > 30 and pos > dur - 15:
        pos = 0.0           # 看完了就清零，下次从头
    d = _prog_load()
    with _PROG_LOCK:
        if pos <= 0:
            if d.pop(url, None) is None:
                return
        else:
            old = d.get(url) or {}
            if old.get("t") == round(pos, 1) and old.get("d") == round(dur, 1):
                return
            d[url] = {"t": round(pos, 1), "d": round(dur, 1),
                      "ts": int(time.time())}
        if len(d) > 400:                    # 别让它无限长大
            for k in sorted(d, key=lambda x: d[x].get("ts") or 0)[:80]:
                d.pop(k, None)
        snap = dict(d)
    try:
        p = _prog_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:
        pass


def _set_app_id():
    """给本进程单独一个 AppUserModelID：否则任务栏把窗口归到 python.exe 名下，
    不管窗口图标怎么设，任务栏按钮照旧显示 python 那个图标。"""
    try:
        ctypes.WinDLL("shell32").SetCurrentProcessExplicitAppUserModelID(
            ctypes.c_wchar_p("ZhenCang.Suite.Player"))
        return True
    except Exception:
        return False


_set_app_id()


def _caption(title):
    """窗口标题写成「帧藏 · 剧名 · 第N集」：
    '吞噬星空 · 第240集' -> '帧藏 · 吞噬星空 · 第240集'，'完美世界 · 第1集' -> '帧藏 · 完美世界 · 第1集'。
    """
    t = (title or "").strip()
    if not t:
        return "帧藏 · 高清播放"
    # 第一种：已经是「名称 · 第N集」这种页面标题
    m = re.match(r"^(.*?)[\s·｜|]*[（(]?(第\s*\d+\s*[集话話期])[)）]?\s*$", t)
    if m:
        name = (m.group(1) or "").strip(" ·-|｜")
        ep = re.sub(r"\s+", "", m.group(2))
        return ("帧藏 · %s · %s" % (name, ep)) if name else ("帧藏 · " + ep)
    # 第二种：标题里只有集数（比如详情页把剧名和集号拼在一起）
    m2 = re.search(r"(\d+)\s*[集话話期]", t)
    if m2:
        name = t[:m2.start()].strip(" ·-|｜")
        ep = "第%s集" % int(m2.group(1))
        return ("帧藏 · %s · %s" % (name, ep)) if name else ("帧藏 · " + ep)
    # 第三种：结尾就是个数字
    m3 = re.search(r"(\d+)\s*$", t)
    if m3:
        name = t[:m3.start()].strip(" ·-|｜")
        ep = "第%s集" % int(m3.group(1))
        return ("帧藏 · %s · %s" % (name, ep)) if name else ("帧藏 · " + ep)
    return "帧藏 · " + t

class Player:
    def __init__(self):
        self._lib = None
        self._h = None
        self._q = queue.Queue()
        self._th = None
        self._lock = threading.Lock()      # 页面预热和播放请求可能同时进来，别建两个实例
        self._alive = False
        self._win_tries = 0
        self._quit = False
        self._bar = None
        self._win = 0
        self._cap_need = ""
        self._cap_done = ""
        self._state = {
            "active": False, "title": "", "url": "", "w": 0, "h": 0,
            "time": 0.0, "dur": 0.0, "paused": False, "fmt": "", "hwdec": "",
            "err": "", "ended": False, "vol": 100, "rate": 1.0,
            "caption": "",
        }
        # loadfile 会把 speed/panscan 打回默认，等文件真读进来再补一次
        self._want_rate = None
        self._want_fit = None
        self._last_time = 0.0
        self._hidden = False
        self._size = None
        self._pos = None
        self._guard_on = False
        self._pkey = ""             # 当前这一集的稳定键（进度按它存）

    # ---------------------------------------------------------------- 能力
    def available(self):
        return sys.platform.startswith("win") and os.path.isfile(MPV_DLL)

    def status(self):
        s = dict(self._state)
        s["ready"] = bool(self._alive)
        return s

    # ---------------------------------------------------------------- 装载
    def _load(self):
        if self._lib:
            return True
        if not self.available():
            return False
        os.environ["PATH"] = MPV_DIR + os.pathsep + os.environ.get("PATH", "")
        try:
            os.add_dll_directory(MPV_DIR)
        except Exception:
            pass
        vp = ctypes.c_void_p
        lib = ctypes.CDLL(MPV_DLL)
        lib.mpv_create.restype = vp
        lib.mpv_set_option_string.argtypes = [vp, ctypes.c_char_p, ctypes.c_char_p]
        lib.mpv_set_option_string.restype = ctypes.c_int
        lib.mpv_set_property_string.argtypes = [vp, ctypes.c_char_p, ctypes.c_char_p]
        lib.mpv_set_property_string.restype = ctypes.c_int
        lib.mpv_get_property_string.argtypes = [vp, ctypes.c_char_p]
        lib.mpv_get_property_string.restype = vp
        lib.mpv_command_string.argtypes = [vp, ctypes.c_char_p]
        lib.mpv_command_string.restype = ctypes.c_int
        lib.mpv_initialize.argtypes = [vp]
        lib.mpv_initialize.restype = ctypes.c_int
        lib.mpv_wait_event.argtypes = [vp, ctypes.c_double]
        lib.mpv_wait_event.restype = vp
        lib.mpv_free.argtypes = [vp]
        lib.mpv_terminate_destroy.argtypes = [vp]
        self._lib = lib
        return True

    def _get(self, name):
        p = self._lib.mpv_get_property_string(self._h, name.encode())
        if not p:
            return None
        raw = ctypes.cast(p, ctypes.c_char_p).value
        self._lib.mpv_free(p)
        try:
            return raw.decode("utf-8", "ignore")
        except Exception:
            return None

    def start(self):
        with self._lock:
            return self._start_locked()

    def _start_locked(self):
        if self._alive:
            return True
        if not self._load():
            return False
        lib = self._lib
        h = lib.mpv_create()
        if not h:
            self._state["err"] = "mpv_create 失败"
            return False
        self._h = h
        opts = {
            "vo": "gpu",
            "hwdec": "auto-safe",
            "keep-open": "yes",
            "cache": "yes",
            # 缓存别贪多：网上直链开到 20 秒缓冲，起播（尤其续播 seek 到十几分钟处）要多等好几秒
            "cache-secs": "20",
            # 续播跳到指定秒数时按关键帧落点，不做逐帧精确 seek，能省一大截
            "hr-seek": "no",
            # seek 后别等着把缓存填满才开播，有一帧就先放
            "cache-pause": "no",
            "cache-pause-wait": "0.2",
            "border": "yes",
            "ontop": "yes",
            # 拖动进度条时别在画面上浮那条白色进度横杠（那是 mpv 自己的 seek OSD）
            "osd-on-seek": "no",
            "osd-level": "0",
            "title": "帧藏 · 高清播放",
            # 建窗就落在页面报过的矩形里：没报过才退回 1280x720 居中（见 play()）
            "geometry": (("%dx%d+%d+%d" % (int(self._size[0]), int(self._size[1]),
                                           int(self._pos[0]), int(self._pos[1])))
                         if (getattr(self, "_size", None) and getattr(self, "_pos", None))
                         else "1280x720"),
            "volume": "100",
            "user-agent": _UA,
        }
        if os.environ.get("MPV_LOG"):
            opts["log-file"] = os.environ["MPV_LOG"]
            opts["msg-level"] = "all=v"
        for k, v in opts.items():
            lib.mpv_set_option_string(h, k.encode(), str(v).encode())
        r = lib.mpv_initialize(h)
        if r < 0:
            self._state["err"] = "mpv_initialize 失败(%s)" % r
            return False
        self._alive = True
        self._quit = False
        self._th = threading.Thread(target=self._loop, daemon=True, name="mpv-loop")
        self._th.start()
        return True

    # ---------------------------------------------------------------- 线程
    def _loop(self):
        lib, h = self._lib, self._h
        tick = 0
        while self._alive:
            cmd = None
            try:
                cmd = self._q.get(timeout=0.05)
            except queue.Empty:
                pass
            while cmd is not None:
                try:
                    self._exec(cmd)
                except Exception as e:
                    self._state["err"] = str(e)
                try:
                    cmd = self._q.get_nowait()
                except queue.Empty:
                    cmd = None
            ev = lib.mpv_wait_event(h, 0.04)
            # 事件 id 1 = SHUTDOWN：用户直接把播放窗口关掉了，这里要跟着收内核
            if ev:
                eid = ctypes.cast(ev, ctypes.POINTER(ctypes.c_int)).contents.value
                if eid == 1:
                    self._state.update(active=False, ended=True, paused=False)
                    break
            tick += 1
            if tick % 6 == 0:
                self._poll()
            if self._quit:
                break
        # 停止时把内核连同独立窗口一起销毁，下次 play 重新 start，
        # 不然切回网页播放后桌面上会留一个黑窗口
        self._kill_bar()
        try:
            lib.mpv_terminate_destroy(h)
        except Exception:
            pass
        self._h = None
        self._alive = False

    def _exec(self, cmd):
        lib, h = self._lib, self._h
        op = cmd[0]
        if op == "play":
            url, title = cmd[1], cmd[2]
            try:
                start = float(cmd[3]) if len(cmd) > 3 and cmd[3] else 0.0
            except Exception:
                start = 0.0
            hidden = bool(cmd[4]) if len(cmd) > 4 and cmd[4] else False
            self._hidden = hidden
            self._state.update(active=True, title=title, url=url, err="",
                               ended=False, caption=_caption(title))
            self._cap_need = _caption(title)
            self._win_tries = 0
            # 关键顺序：先把 geometry 定好，再让 mpv 建窗。
            # mpv 建窗时用的是「最后一次设的 geometry」，晚设就会先在屏幕左上角 1280x720
            # 闪一下再被挪走 —— 用户看到的就是「动漫弹窗时左上角闪一下、还不在原位」。
            geo = None
            try:
                u32g = ctypes.WinDLL("user32")
                sz = getattr(self, "_size", None) or (1280, 720)
                ww0, hh0 = int(sz[0]), int(sz[1])
                pos0 = getattr(self, "_pos", None)
                if hidden:
                    geo = "1280x720+20000+20000"          # 预热：扔到屏幕外，别露脸
                else:
                    if pos0:
                        px0, py0 = int(pos0[0]), int(pos0[1])
                    else:
                        px0 = (u32g.GetSystemMetrics(0) - ww0) // 2
                        py0 = (u32g.GetSystemMetrics(1) - hh0) // 2 - 40
                    geo = "%dx%d+%d+%d" % (ww0, hh0, px0, py0)
                lib.mpv_set_property_string(h, b"geometry", geo.encode())
            except Exception:
                pass
            # 窗口立起来（黑底帧）再去 loadfile：远端片源首帧要等网络/seeking，
            # 不这样的话「切走标签后弹窗要等十来秒」的感觉全落在用户身上
            try:
                lib.mpv_set_property_string(h, b"force-window",
                                            b"no" if hidden else b"yes")
            except Exception:
                pass
            if hidden:
                # 预热用：不弹窗、先按住不播，免得先出声音。
                # 只 mute 不够用（实测：mpv 照样开音频设备解码，把 WebView2 页面那一路压成静音，
                # 表现就是「页面只有画面没声音，弹窗一开声音才回来」）；
                # 所以直接把整个音频输出关掉（audio=no），一张口都不占。
                self._kill_bar()
                try:
                    lib.mpv_set_property_string(h, b"audio", b"no")
                    lib.mpv_set_property_string(h, b"pause", b"yes")
                    lib.mpv_set_property_string(h, b"mute", b"yes")
                except Exception:
                    pass
                self._start_guard()
            else:
                # 从预热态/换档过来的：暂停、静音、音频输出都必须显式解开，
                # 不然接了新档还是一帧黑底不动（换档时 mpv 会停在黑底）
                try:
                    lib.mpv_set_property_string(h, b"audio", b"yes")
                    lib.mpv_set_property_string(h, b"aid", b"auto")
                    lib.mpv_set_property_string(h, b"pause", b"no")
                    lib.mpv_set_property_string(h, b"mute", b"no")
                except Exception:
                    pass
            # 切标签交接过来的续播位置：用 --start 让内核一开始就落在原进度，
            # 不要在 loadfile 之后 seek（文件没加载完的那次 seek 会被丢掉）
            lib.mpv_set_property_string(h, b"start", ("%.2f" % start if start > 0.5 else "0").encode())
            try:
                lib.mpv_set_property_string(h, b"title", self._cap_need.encode("utf-8"))
            except Exception:
                pass
            lib.mpv_command_string(h, ('loadfile "%s"' % url).encode())
            if hidden:
                # loadfile 会按新片源重建轨道/输出，前面的静音开关会被它冲掉，
                # 所以落地后再补一刀（mpv 客户端 API 是线程安全的）
                def _mute_again():
                    try:
                        lib.mpv_set_property_string(h, b"audio", b"no")
                        lib.mpv_set_property_string(h, b"mute", b"yes")
                        lib.mpv_set_property_string(h, b"pause", b"yes")
                    except Exception:
                        pass
                threading.Timer(0.7, _mute_again).start()
                threading.Timer(2.0, _mute_again).start()
                # 内核一拿到片源就会自己把窗口建出来，这里紧凑盯半秒，见窗立刻藏
                self._hide_now(0.5)
            else:
                # 换档/新起一集：等窗口立起来再摆到屏幕上（不然会停在预热时的屏幕外坐标）
                time.sleep(0.12)
                self._show_window()
        elif op == "unhide":
            # 预热好的片子直接接过来：露窗 + 解除暂停/静音，不用再 loadfile
            self._hidden = False
            self._win_tries = 0
            try:
                u32 = ctypes.WinDLL("user32")
                sz = getattr(self, "_size", None) or (1280, 720)
                ww, hh = int(sz[0]), int(sz[1])
                pos = getattr(self, "_pos", None)
                if pos:
                    px, py = int(pos[0]), int(pos[1])
                else:
                    px = (u32.GetSystemMetrics(0) - ww) // 2
                    py = (u32.GetSystemMetrics(1) - hh) // 2 - 40
                lib.mpv_set_property_string(h, b"geometry",
                                            ("%dx%d+%d+%d" % (ww, hh, px, py)).encode())
                # 露窗开播：音频输出要放回来（预热时被 audio=no 整个关掉了）
                lib.mpv_set_property_string(h, b"audio", b"yes")
                lib.mpv_set_property_string(h, b"aid", b"auto")
                lib.mpv_set_property_string(h, b"mute", b"no")
                lib.mpv_set_property_string(h, b"force-window", b"yes")
                lib.mpv_set_property_string(h, b"pause", b"no")
                # 等内核把这轮窗口布局做完，再把窗口摆回屏幕上（预热时它挂在 +20000 屏幕外）
                time.sleep(0.1)
                hw = self._win
                if not hw:
                    hits = self._find_mpv_windows()
                    hw = hits[0] if hits else 0
                    self._win = hw
                if hw:
                    _U32.ShowWindow(hw, 5)
                    _U32.SetWindowPos(hw, ctypes.c_void_p(-1), px, py, 0, 0, 0x0001)   # 只挪位置
                    _U32.SetForegroundWindow(hw)
                    self._set_icon(hw)
            except Exception:
                pass
        elif op == "hide":
            # 页面开始播了：把还在桌面上飘着的播放窗收回去，只留内核继续预热
            self._hidden = True
            self._win_tries = 0
            self._kill_bar()
            try:
                # 收回桌面后音频输出也一起关掉：否则 mpv 还在解码音频，
                # 会把页面里正在播的那一路压成静音（页面只有画面没声音）
                lib.mpv_set_property_string(h, b"audio", b"no")
                lib.mpv_set_property_string(h, b"aid", b"no")
                lib.mpv_set_property_string(h, b"mute", b"yes")
                lib.mpv_set_property_string(h, b"pause", b"yes")
                lib.mpv_set_property_string(h, b"force-window", b"no")
            except Exception:
                pass
            self._hide_now(0.3)
            self._start_guard()
        elif op == "toggle":
            lib.mpv_command_string(h, b"cycle pause")
        elif op == "pause":
            lib.mpv_set_property_string(h, b"pause", b"yes")
        elif op == "resume":
            lib.mpv_set_property_string(h, b"pause", b"no")
        elif op == "seek":
            lib.mpv_command_string(h, ("seek %.2f absolute" % float(cmd[1])).encode())
        elif op == "volume":
            lib.mpv_set_property_string(h, b"volume", str(int(cmd[1])).encode())
        elif op == "rate":
            lib.mpv_set_property_string(h, b"speed", str(float(cmd[1])).encode())
        elif op == "fullscreen":
            lib.mpv_command_string(h, b"cycle fullscreen")
        elif op == "fit":
            # 页面里的「适应 / 铺满」：卷进 panscan，比例不变，只是决定要不要切边填满
            lib.mpv_set_property_string(h, b"panscan", b"1" if cmd[1] == "cover" else b"0")
        elif op == "stop":
            # 只停片、不退出内核：留着实例，下次播放直接 loadfile，
            # 省掉 mpv 重新初始化那几秒（切标签交接时最明显）
            lib.mpv_set_property_string(h, b"force-window", b"no")
            lib.mpv_set_property_string(h, b"aid", b"no")
            lib.mpv_command_string(h, b"stop")
            self._kill_bar()          # 窗口跟着关，播控条也得退休（否则下次开播没有条）
            self._win = 0
            try:
                if float(self._state.get("time") or 0) > 3:
                    self._last_time = float(self._state["time"])
                    _prog_put(getattr(self, "_pkey", "") or (self._state.get("url") or ""),
                              self._state["time"], self._state.get("dur"))
            except Exception:
                pass
            self._state.update(active=False, time=0.0, w=0, h=0, paused=False, ended=False)

    # 宿主服务常用 -WindowStyle Hidden 启动，mpv 建出来的窗口会继承 SW_HIDE：
    # 解码、时间都在跑，桌面上却是一片空白。这里把自己的窗口显式弹出来。
    def _find_mpv_windows(self):
        """本进程里 mpv 的播放窗口（libmpv 同进程，所以按 pid 过滤）"""
        hits = []
        if not sys.platform.startswith("win"):
            return hits
        try:
            from ctypes import wintypes
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            my_pid = os.getpid()

            def _cb(hwnd, _lp):
                pid = wintypes.DWORD()
                u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value != my_pid:
                    return True
                cls = ctypes.create_unicode_buffer(128)
                u32.GetClassNameW(hwnd, cls, 128)
                title = ctypes.create_unicode_buffer(256)
                u32.GetWindowTextW(hwnd, title, 256)
                if (cls.value or "").lower().startswith("mpv") or "帧藏" in (title.value or ""):
                    hits.append(hwnd)
                return True

            u32.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(_cb), 0)
        except Exception:
            pass
        return hits

    def _hide_now(self, secs=0.5):
        try:
            u32 = ctypes.WinDLL("user32")
            end = time.time() + secs
            seen = 0
            while time.time() < end:
                hits = self._find_mpv_windows()
                for hwnd in hits:
                    u32.ShowWindow(hwnd, 0)          # SW_HIDE
                if hits:
                    self._win = hits[0]
                    if not getattr(self, "_icon_win", 0):
                        self._set_icon(hits[0])
                    seen += 1
                    if seen >= 3 and not u32.IsWindowVisible(hits[0]):
                        break
                time.sleep(0.02)
        except Exception:
            pass

    def _start_guard(self):
        """预热/收回状态下常驻一个看门线程：窗口一冒头（哪怕很晚才建）就按回去。"""
        if getattr(self, "_guard_on", False):
            return
        self._guard_on = True

        def loop():
            u32 = ctypes.WinDLL("user32")
            n = 0
            while self._alive and getattr(self, "_hidden", False):
                try:
                    if self._win and u32.IsWindowVisible(self._win):
                        u32.ShowWindow(self._win, 0)
                    n += 1
                    if n % 8 == 0 or not self._win:
                        for hwnd in self._find_mpv_windows():
                            if u32.IsWindowVisible(hwnd):
                                u32.ShowWindow(hwnd, 0)
                            self._win = hwnd
                except Exception:
                    pass
                time.sleep(0.04)
            self._guard_on = False

        threading.Thread(target=loop, daemon=True, name="mpv-hide-guard").start()

    def _show_window(self):
        if not sys.platform.startswith("win"):
            return False
        try:
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            hits = self._find_mpv_windows()
            if getattr(self, "_hidden", False):
                # 预热态：页面上播的时候不许它出来，见一次藏一次
                for hwnd in hits:
                    u32.ShowWindow(hwnd, 0)      # SW_HIDE
                if hits:
                    self._win = hits[0]
                    if not getattr(self, "_icon_win", 0):
                        self._set_icon(hits[0])
                    self._retitle(force=True)
                return bool(hits)
            for hwnd in hits:
                _U32.ShowWindow(hwnd, 5)          # SW_SHOW
                _U32.SetWindowPos(hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x0001 | 0x0002)  # 置顶，不改尺寸/位置
            if hits:
                self._win = hits[0]
                try:
                    from ctypes import wintypes as _wt
                    r = _wt.RECT()
                    u32.GetWindowRect(hits[0], ctypes.byref(r))
                    # 记「客户区」尺寸：mpv 的 geometry 只管客户区，拿外框去设会一圈圈变大
                    cr = _wt.RECT()
                    u32.GetClientRect(hits[0], ctypes.byref(cr))
                    if cr.right - cr.left > 320 and cr.bottom - cr.top > 200:
                        vx, vy = u32.GetSystemMetrics(76), u32.GetSystemMetrics(77)
                        vw, vh = u32.GetSystemMetrics(78), u32.GetSystemMetrics(79)
                        # 从预热状态接过来时窗口可能还挂在屏幕外（+20000），这里自愈拽回屏幕中央
                        if not (vx - 100 <= r.left <= vx + vw - 300 and vy - 100 <= r.top <= vy + vh - 300):
                            ww = r.right - r.left
                            hh = r.bottom - r.top
                            px = vx + (vw - ww) // 2
                            py = vy + (vh - hh) // 2 - 40
                            _U32.SetWindowPos(hits[0], ctypes.c_void_p(-1), px, py, 0, 0, 0x0001 | 0x0002)
                            _U32.GetWindowRect(hits[0], ctypes.byref(r))
                        self._size = (cr.right - cr.left, cr.bottom - cr.top)
                        if vx - 100 <= r.left <= vx + vw - 300 and vy - 100 <= r.top <= vy + vh - 300:
                            self._pos = (r.left, r.top)
                except Exception:
                    pass
                self._set_icon(hits[0])
                self._ensure_bar()
                self._retitle(force=True)
            return bool(hits)
        except Exception:
            return False

    def _set_icon(self, hwnd):
        """任务栏/Alt-Tab 上那个图标换成帧藏自己的标志，别显示成 python 脚本图标。"""
        try:
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            ico = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "ZhenCang.ico")
            if not os.path.isfile(ico):
                return False
            u32.LoadImageW.restype = ctypes.c_void_p
            u32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            u32.SendMessageW.restype = ctypes.c_void_p
            u32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                         ctypes.c_void_p, ctypes.c_void_p]
            # 从文件读图标不能用 LR_SHARED（那是给资源加载的），句柄自己留着别释放
            flags = 0x00000010                                   # LR_LOADFROMFILE
            big = u32.LoadImageW(None, ico, 1, 48, 48, flags)      # IMAGE_ICON
            small = u32.LoadImageW(None, ico, 1, 16, 16, flags)
            if big:
                u32.SendMessageW(hwnd, 0x0080, ctypes.c_void_p(1), ctypes.c_void_p(big))
                u32.SendMessageW(hwnd, 0x0080, ctypes.c_void_p(2),
                                 ctypes.c_void_p(big))            # ICON_BIG2
            if small:
                u32.SendMessageW(hwnd, 0x0080, ctypes.c_void_p(0), ctypes.c_void_p(small))
            # 任务栏有时读的是「窗口类图标」，一起换掉，再刷一次边框让它立刻重画
            try:
                u32.SetClassLongPtrW.restype = ctypes.c_void_p
                u32.SetClassLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
                if big:
                    u32.SetClassLongPtrW(hwnd, -14, ctypes.c_void_p(big))   # GCLP_HICON
                if small:
                    u32.SetClassLongPtrW(hwnd, -34, ctypes.c_void_p(small)) # GCLP_HICONSM
                u32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0020)
            except Exception:
                pass
            self._icons = [h for h in (big, small) if h]
            self._icon_win = hwnd
            return bool(big or small)
        except Exception:
            return False

    # 窗口标题跟集数走：「帧藏.239」，换集变「帧藏.240」（mpv 装载新文件会把标题刷回去，所以每轮轮询都盯一次）
    def _retitle(self, force=False):
        cap = getattr(self, "_cap_need", "") or ""
        hwnd = getattr(self, "_win", 0) or 0
        if not cap or not hwnd:
            return
        if not force and self._cap_done == cap:
            return
        try:
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            buf = ctypes.create_unicode_buffer(256)
            u32.GetWindowTextW(hwnd, buf, 256)
            if buf.value != cap:
                u32.SetWindowTextW(hwnd, cap)
                u32.GetWindowTextW(hwnd, buf, 256)
            if buf.value == cap:
                self._cap_done = cap
        except Exception:
            pass

    # 窗口有了，就把那一条悬浮播控条挂上去（平时透明，鼠标压上去才亮）
    def _ensure_bar(self):
        if self._bar is not None:
            return
        try:
            import anime_bar
            bar = anime_bar.PlayBar(self)
            bar.start()
            self._bar = bar
        except Exception as e:
            self._state["err"] = "播控条起不来: %s" % e

    def _kill_bar(self):
        bar = self._bar
        self._bar = None
        if bar is None:
            return
        try:
            bar.stop()          # 播控条自己的心跳线程会负责销毁窗口，别跨线程碰 Tk
        except Exception:
            pass

    def _poll(self):
        st = self._state
        if not st["active"]:
            return
        if self._win_tries < 20:
            self._win_tries += 1
            self._show_window()
        elif not getattr(self, "_hidden", False) and time.time() - getattr(self, "_show_ts", 0) > 2.0:
            # 露着窗的时候每 2 秒自愈一次位置：换档时 mpv 会按 geometry 重新摆窗，
            # 一旦摆歪（比如又跑到预热时的屏幕外坐标）就没人管了，这里兜住
            self._show_ts = time.time()
            self._show_window()
        # 窗口被 mpv 重建过（force-window 开关可能换句柄）：重新找窗、重新贴图标
        if self._win:
            try:
                u32 = ctypes.WinDLL("user32")
                u32.IsWindow.restype = ctypes.c_int
                u32.IsWindow.argtypes = [ctypes.c_void_p]
                if not u32.IsWindow(self._win):
                    # 弹窗被关掉了：先把进度存下来，再让窗口句柄作废
                    try:
                        _prog_put(getattr(self, "_pkey", "") or (st.get("url") or ""), st.get("time"), st.get("dur"))
                    except Exception:
                        pass
                    self._win = 0
                    self._win_tries = 1
                elif getattr(self, "_icon_win", 0) != self._win:
                    self._set_icon(self._win)
            except Exception:
                pass
        if getattr(self, "_hidden", False) and st.get("paused") is False:
            # 预热状态下万一它自己播起来了，立刻按住
            try:
                self._lib.mpv_set_property_string(self._h, b"pause", b"yes")
            except Exception:
                pass
        if getattr(self, "_hidden", False) and self._win:
            # 预热态兜底：窗口若被重建或又重新可见，继续按回去
            try:
                u32 = ctypes.WinDLL("user32")
                if u32.IsWindowVisible(self._win):
                    u32.ShowWindow(self._win, 0)
            except Exception:
                pass
        self._retitle()
        w = self._get("width")
        hgt = self._get("height")
        t = self._get("time-pos")
        d = self._get("duration")
        pa = self._get("pause")
        fmt = self._get("video-format")
        hw = self._get("hwdec-current")
        if w:
            st["w"] = int(float(w))
        if hgt:
            st["h"] = int(float(hgt))
        if t:
            st["time"] = round(float(t), 2)
        if d:
            st["dur"] = round(float(d), 2)
        # 进度回写：正常播着每 3 秒记一次，窗口被关会把上面 IsWindow 判掉的那一支也记一记
        if st["time"] > 0:
            now_p = time.time()
            if now_p - getattr(self, "_prog_ts", 0) > 3:
                self._prog_ts = now_p
                _prog_put(getattr(self, "_pkey", "") or (st.get("url") or ""), st["time"], st["dur"])
        st["paused"] = (pa == "yes")
        st["fmt"] = fmt or ""
        st["hwdec"] = hw or ""
        vol = self._get("volume")
        spd = self._get("speed")
        if vol:
            st["vol"] = round(float(vol))
        if spd:
            st["rate"] = round(float(spd), 3)
        # 文件读进来之后补一次倍速 / 画面比例（loadfile 会重置这两项）
        if st["dur"] > 0.5:
            if self._want_rate and spd:
                try:
                    if abs(float(spd) - float(self._want_rate)) > 0.01:
                        lib = self._lib
                        lib.mpv_set_property_string(self._h, b"speed",
                                                    str(float(self._want_rate)).encode())
                        st["rate"] = round(float(self._want_rate), 3)
                except Exception:
                    pass
            if self._want_fit:
                pan = self._get("panscan")
                try:
                    want = 1.0 if self._want_fit == "cover" else 0.0
                    if pan is not None and abs(float(pan) - want) > 0.01:
                        self._lib.mpv_set_property_string(self._h, b"panscan", b"%d" % int(want))
                except Exception:
                    pass
        eof = self._get("eof-reached")
        st["ended"] = (eof == "yes")
        if not w and not hgt and st["dur"] and st["time"] <= 0.5:
            st["err"] = st["err"] or ""

    # ---------------------------------------------------------------- 对外
    def set_rect(self, x, y, w, h):
        """切标签弹窗的落点：页面把板块里那块画面的屏幕矩形报过来，
        内核窗就按这个矩形立起来（原位、原尺寸），之后用户自己拖、自己拉。"""
        try:
            w = int(w)
            h = int(h)
            x = int(x)
            y = int(y)
        except Exception:
            return False
        if w < 240 or h < 160 or w > 8000 or h > 8000:
            return False
        self._size = (w, h)
        self._pos = (x, y)
        return True

    def play(self, url, title="", start=0.0, hidden=False, key=""):
        if not self.start():
            return False
        # 进度按「哪一集」记，不按签名地址记：密钥换了、清晰度换了还是同一集
        self._pkey = str(key or url or "")
        try:
            st = float(start or 0)
        except Exception:
            st = 0.0
        if st <= 0.5:
            # 页面没给进度（关掉弹窗后又点同一集）：接着上次的地方放
            got = _prog_get(self._pkey)
            if got:
                st = got
                try:
                    print("[anime-mpv] resume %.1fs %s" % (got, self._pkey[:80]), flush=True)
                except Exception:
                    pass
        self._q.put(("play", url, title, st, bool(hidden)))
        return True

    def ctl(self, action, value=None):
        if not self._alive:
            return False
        if action == "rate" and value is not None:
            try:
                self._want_rate = float(value)
            except Exception:
                pass
        elif action == "fit" and value:
            self._want_fit = str(value)
        self._q.put((action, value))
        return True

    def stop(self):
        if self._alive:
            self._q.put(("stop",))

    def shutdown(self):
        self._alive = False
        if self._lib and self._h:
            try:
                self._lib.mpv_terminate_destroy(self._h)
            except Exception:
                pass
        self._h = None


_player = Player()


def player():
    return _player

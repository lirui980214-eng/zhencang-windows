"""独立播放窗口（libmpv）的悬浮播控条。

这一份 libmpv 不带 osc 脚本（没有 Lua），窗口里只有画面、没有任何控件。
所以在窗口下沿贴一个自己的小窗：平时几乎全透明（只留一条可以悬停的热区），
鼠标移上去才亮出来，移走立刻收回；样式和页面里那条 .ctrl 对齐
（上排进度、下排 ▶ / 时间 / 清晰度 / 倍速 / 设置 / 音量 / 全屏）。
"""
import ctypes
import json
import os
import queue
import threading
import time
import urllib.request
from ctypes import wintypes

BAR_H = 78
HIDDEN_ALPHA = 0.06      # 收起来时接近全透明，但仍能被鼠标命中
SHOW_ALPHA = 0.95
RATES = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0, 5.0)

BG = "#0b0e14"
FG = "#e7eaf0"
DIM = "#cfd5df"
TRACK = "#3b424e"
RED = "#ff5a3c"
MENU_BG = "#17171b"
MENU_LINE = "#231a1a"
KEY_BG = "#010203"       # 弹层窗口的抠色，用来做出圆角

_u32 = ctypes.WinDLL("user32", use_last_error=True)
# 不声明签名的话，64 位下 HWND_TOPMOST(-1) 会被当成 32 位整数，SetWindowPos 直接返回 ERROR_INVALID_WINDOW_HANDLE
_u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, wintypes.UINT]
_u32.SetWindowPos.restype = wintypes.BOOL
_u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
_u32.SetWindowLongPtrW.restype = ctypes.c_void_p
_u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
_u32.GetAncestor.restype = wintypes.HWND

def _api_base():
    """控制条要回哪个服务：客户端会挑 8948 起的端口，不能写死 8848。
    服务进程自己带了 GALLERY_PORT 环境变量（宿主启动时注入），直接沿用；
    源码/开发机没这个变量时退回 8848。"""
    port = os.environ.get("GALLERY_PORT") or os.environ.get("GALLERY_PORT_ACTUAL") or "8848"
    return "http://127.0.0.1:%s" % str(port).strip()


def _post(path, obj):
    req = urllib.request.Request(_api_base() + path, data=json.dumps(obj).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            return json.loads(r.read().decode() or "{}")
    except Exception:
        return {}


def _get(path):
    try:
        with urllib.request.urlopen(_api_base() + path, timeout=8) as r:
            return json.loads(r.read().decode() or "{}")
    except Exception:
        return {}


def _client_rect(hwnd):
    """窗口客户区在屏幕上的位置与大小（含标题栏/边框的换算）。"""
    r = wintypes.RECT()
    _u32.GetClientRect(hwnd, ctypes.byref(r))
    pt = wintypes.POINT(0, 0)
    _u32.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x, pt.y, max(0, r.right - r.left), max(0, r.bottom - r.top)


def _win_by_class(prefix, largest=False):
    pid_me = os.getpid()
    hits = []

    def _cb(hwnd, _lp):
        pid = wintypes.DWORD()
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value != pid_me:
            return True
        cls = ctypes.create_unicode_buffer(128)
        _u32.GetClassNameW(hwnd, cls, 128)
        name = (cls.value or "").lower()
        if name.startswith(prefix):
            if largest:
                g = _client_rect(hwnd)
                hits.append((g[2] * g[3], hwnd))
            else:
                hits.append((0, hwnd))
        return True

    _u32.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(_cb), 0)
    if not hits:
        return 0
    hits.sort(reverse=True)
    return hits[0][1]


def _mpv_window():
    return _win_by_class("mpv", largest=True)


def _own_tk_window():
    """本进程里那条 TkTopLevel 的顶层句柄（GetAncestor 有时只给到 TkChild，后续 SetWindowPos 就白跑）。"""
    return _win_by_class("tktoplevel")


def _tk_windows():
    """本进程所有 TkTopLevel（控制条 + 弹层）。"""
    pid_me = os.getpid()
    out = []

    def _cb(hwnd, _lp):
        pid = wintypes.DWORD()
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value != pid_me:
            return True
        cls = ctypes.create_unicode_buffer(128)
        _u32.GetClassNameW(hwnd, cls, 128)
        if (cls.value or "") == "TkTopLevel":
            out.append(hwnd)
        return True

    _u32.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(_cb), 0)
    return out


def _fmt(sec):
    sec = max(0, int(sec or 0))
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    return "%d:%02d:%02d" % (h, m, s) if h else "%02d:%02d" % (m, s)


def _rate_text(r):
    return "1.0x" if abs(r - 1.0) < 0.01 else ("%.2fx" % r)


class _WheelHook(threading.Thread):
    """音量面板开着时用的全局滚轮钩子。

    Tk 的无边框弹层在 Windows 上抢不到焦点，WM_MOUSEWHEEL 只会发给有焦点的窗口，
    所以面板上的 <MouseWheel> 时灵时不灵。这里挂一个 WH_MOUSE_LL，按屏幕坐标判断
    光标是不是在音量面板里，是就把 ±5 丢给播控条的队列。
    """
    WM_MOUSEWHEEL = 0x020A
    WH_MOUSE_LL = 14

    def __init__(self, bar):
        super().__init__(daemon=True, name="mpv-wheel")
        self._bar = bar
        self._stop_ev = threading.Event()
        self._hw = 0
        self._tid = 0
        self._proc = None

    def stop(self):
        self._stop_ev.set()
        try:
            if self._tid:
                _u32.PostThreadMessageW(self._tid, 0x0012, 0, 0)     # WM_QUIT
        except Exception:
            pass

    def run(self):
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        class MSLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_size_t)]

        HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int,
                                      ctypes.c_size_t, ctypes.c_ssize_t)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, ctypes.c_void_p, ctypes.c_uint]
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                          ctypes.c_size_t, ctypes.c_ssize_t]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), ctypes.c_void_p,
                                       ctypes.c_uint, ctypes.c_uint]
        user32.GetMessageW.restype = ctypes.c_int

        def proc(n_code, w_param, l_param):
            if n_code >= 0 and w_param == self.WM_MOUSEWHEEL:
                try:
                    d = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    delta = ctypes.c_short((d.mouseData >> 16) & 0xFFFF).value
                    self._bar._hook_wheel(delta, d.pt.x, d.pt.y)
                except Exception:
                    pass
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        self._proc = HOOKPROC(proc)
        self._tid = ctypes.windll.kernel32.GetCurrentThreadId()
        try:
            self._hw = user32.SetWindowsHookExW(self.WH_MOUSE_LL, self._proc, None, 0)
        except Exception:
            self._hw = 0
        msg = wintypes.MSG()
        while not self._stop_ev.is_set():
            r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if r in (0, -1):
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        try:
            if self._hw:
                user32.UnhookWindowsHookEx(self._hw)
        except Exception:
            pass
        self._hw = 0


class PlayBar(threading.Thread):
    def __init__(self, player):
        super().__init__(daemon=True, name="mpv-bar")
        self.p = player
        self._stop_flag = threading.Event()
        self._shown = False
        self._mute = False
        self._speed = 1.0
        self._volume = 100
        self._geo = None
        self._menu = None
        self._menu_items = []
        self._menu_cv = None
        self._fonts = {}
        self._tkfont = None
        self._hover = ""
        self._lay = None
        self._note = ""
        self._menu_for = ""
        self._dragging = False
        self._drag_ratio = None
        self._menu_geo = None
        self._vol_redraw = None
        self._wheel_q = queue.Queue()
        self._wheel = None
        self._ended = False
        self._lastTitle = ""
        self._set = {"skip": 90, "autoskip": False, "autonext": False, "fit": "contain"}
        self.root = None
        self.hwnd = 0
        self._hwnd = 0
        self._w = 640

    # ------------------------------------------------------------ 生命周期
    def stop(self):
        self._stop_flag.set()
        if self._wheel:
            self._wheel.stop()

    def run(self):
        try:
            import tkinter as tk
            import tkinter.font as tkfont
        except Exception:
            return
        self._tk = tk
        self._tkfont = tkfont
        for _ in range(80):
            if self._stop_flag.is_set():
                return
            self.hwnd = _mpv_window()
            if self.hwnd:
                break
            time.sleep(0.1)
        if not self.hwnd:
            return
        try:
            self.root = tk.Tk()
        except Exception:
            return
        r = self.root
        r.overrideredirect(True)
        r.attributes("-topmost", True)
        r.attributes("-alpha", HIDDEN_ALPHA)
        # 这条窗万一被系统单列到任务栏，也别拿 python 脚本图标露脸
        try:
            _ico = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "ZhenCang.ico")
            if os.path.isfile(_ico):
                r.iconbitmap(_ico)
        except Exception:
            pass
        self.canvas = tk.Canvas(r, height=BAR_H, bg=BG, highlightthickness=0, bd=0, takefocus=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Enter>", lambda e: self._show())
        self.canvas.bind("<Leave>", lambda e: self._leave())
        self.canvas.bind("<Button-1>", self._click)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<Motion>", self._on_motion)
        r.update_idletasks()
        self._hwnd = _own_tk_window() or _u32.GetAncestor(r.winfo_id(), 2)
        # 认成视频窗的附属窗：内核再怎么 ontop / 抢焦点，这条都稳稳压在它上面
        try:
            if self._hwnd and self.hwnd:
                _u32.SetWindowLongPtrW(self._hwnd, -8, ctypes.c_void_p(self.hwnd))
        except Exception:
            pass
        self._place(force=True)
        self._hide(force=True)
        threading.Thread(target=self._sync_settings, daemon=True).start()
        r.after(80, self._tick)
        r.after(30, self._follow)
        self._wheel = _WheelHook(self)
        self._wheel.start()
        try:
            r.mainloop()
        except Exception:
            pass

    # ------------------------------------------------------------ 位置
    def _ensure_hwnd(self):
        if self.hwnd and _u32.IsWindow(self.hwnd):
            return self.hwnd
        self.hwnd = _mpv_window()
        return self.hwnd

    # Tk 的 geometry 在无边框窗口上偶尔不生效（窗口就停在 0,0 出不来），两边都钉一遍
    def _set_geom(self, x, y, w, h):
        try:
            self.root.geometry("%dx%d+%d+%d" % (int(w), int(h), int(x), int(y)))
        except Exception:
            pass
        if not self._hwnd:
            self._hwnd = _own_tk_window() or _u32.GetAncestor(self.root.winfo_id(), 2)
        flags = 0x0004 | 0x0010 | 0x0040        # NOZORDER | NOACTIVATE | SHOWWINDOW
        if not _u32.SetWindowPos(self._hwnd, -1, int(x), int(y), int(w), int(h), flags):
            self._hwnd = 0
            self._hwnd = _own_tk_window() or _u32.GetAncestor(self.root.winfo_id(), 2)
            _u32.SetWindowPos(self._hwnd, -1, int(x), int(y), int(w), int(h), flags)

    def _place(self, force=False):
        h = self._ensure_hwnd()
        if not h:
            return False
        x, y, w, ch = _client_rect(h)
        if w < 320 or ch < 120:
            return False
        target = (x, y + ch - BAR_H, w, BAR_H)
        changed = target != self._geo
        self._geo = target
        self._set_geom(*target)
        if changed:
            if w != self._w:          # 只有变宽才重画整条，纯拖动只挪窗口，省掉重绘卡顿
                self._w = w
                self._draw()
            if self._menu is not None:
                self._follow_menu()   # 弹层不因窗口移动而关掉，跟着窗口挪
        elif force:
            self._w = w
            self._draw()
        return True

    def _topmost(self):
        try:
            for _ in range(2):
                if not self._hwnd:
                    self._hwnd = _own_tk_window()
                flags = 0x0001 | 0x0002 | 0x0010      # NOMOVE | NOSIZE | NOACTIVATE
                if _u32.SetWindowPos(self._hwnd, -1, 0, 0, 0, 0, flags):
                    return
                self._hwnd = 0
        except Exception:
            pass

    # ------------------------------------------------------------ 显示/隐藏
    def _show(self, force=False):
        if self._stop_flag.is_set():
            return
        self._shown = True
        try:
            self._topmost()
            self.root.attributes("-alpha", SHOW_ALPHA)
        except Exception:
            pass
        self._draw()

    def _leave(self):
        # 菜单开着时别收，不然刚点开就没了
        if self._menu:
            return
        self._hide()

    def _hover_check(self):
        """不靠 Tk 的 Enter/Leave（无边框窗经常收不到），直接每 30ms 看光标在不在条上。"""
        if self._menu or self._dragging:
            return
        g = self._geo
        if not g:
            return
        try:
            pt = wintypes.POINT()
            if not _u32.GetCursorPos(ctypes.byref(pt)):
                return
            x, y, w, h = g
            inside = (x - 4 <= pt.x <= x + w + 4) and (y - 6 <= pt.y <= y + h + 6)
            if inside:
                if not self._shown:
                    self._show()
            elif self._shown:
                self._hide()
        except Exception:
            pass

    def _hide(self, force=False):
        self._shown = False
        self._close_menu()
        try:
            self.root.attributes("-alpha", HIDDEN_ALPHA)
        except Exception:
            pass

    # ------------------------------------------------------------ 状态
    def _now(self):
        st = self.p.status()
        self._paused = bool(st.get("paused"))
        self._time = float(st.get("time") or 0)
        self._dur = float(st.get("dur") or 0)
        self._quality = str(self._set.get("track") or "") or (
            "1080P" if int(st.get("w") or 0) >= 1800 else (
                "720P" if int(st.get("w") or 0) >= 1200 else "标清"))
        try:
            # 内核的 volume 是轮询回来的，天然慢半拍；刚动过滚轮/滑杆的 0.6 秒内以本地值为准，
            # 否则连滚几下会被旧值拽回去，数量就对不上了
            if time.time() - getattr(self, "_vol_ts", 0) > 0.6:
                self._volume = int(round(float(st.get("vol") or self._volume)))
        except Exception:
            pass
        try:
            self._speed = float(st.get("rate") or self._speed) or self._speed
        except Exception:
            pass
        self._ended = bool(st.get("ended"))
        self._title = str(st.get("title") or "")
        return st

    # ------------------------------------------------------------ 布局度量
    def _prog_box(self, w=None):
        w = w or self._w
        return 16, 24, w - 16          # x0, y, x1

    def _font(self, size, bold=False):
        key = (size, bold)
        f = self._fonts.get(key)
        if f is None:
            f = self._tkfont.Font(family="Segoe UI", size=size,
                                  weight=("bold" if bold else "normal"))
            self._fonts[key] = f
        return f

    def _measure(self, txt, size=12, bold=False):
        return self._font(size, bold).measure(txt or "")

    def _q_text(self):
        # 档名不再顶在条上（用户要的是固定写「画质」），点开菜单里才看具体档
        return "画质"

    def _rate_text(self):
        return ("倍速" if abs(getattr(self, "_speed", 1.0) - 1.0) < 0.01
                else ("%.2fx" % self._speed).replace("0x", "x"))

    def _build_layout(self, w):
        """按页面 .ctrlRow 的排布算盒子：▶ ⏭ 时间 … 清晰度 倍速 ⚙ 🔊 ⛶。"""
        by = BAR_H - 22
        lay = {"row": by, "play": (16, 46), "next": (46, 76), "time": 86}
        x = w - 16
        lay["full"] = (x - 34, x); x -= 38
        lay["vol"] = (x - 34, x); x -= 38
        lay["gear"] = (x - 34, x); x -= 38
        rw = max(46, self._measure(self._rate_text(), 12) + 18)
        lay["rate"] = (x - rw, x); x -= rw + 4
        qw = max(48, self._measure(self._q_text(), 12) + 18)
        lay["q"] = (x - qw, x)
        lay["q_btn"] = lay["q"]
        return lay

    def _center(self, box):
        return (box[0] + box[1]) // 2

    # ------------------------------------------------------------ 矢量图标（不靠字体字形，避免方框/emoji 味）
    def _rr(self, cv, x0, y0, x1, y1, r, fill="", outline="", width=1):
        """圆角矩形：Tk 没有原生圆角，用平滑多边形近似。"""
        pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
               x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
        return cv.create_polygon(pts, smooth=True, fill=fill, outline=outline, width=width)

    def _ico_play(self, c, cx, cy, paused):
        if paused:
            c.create_polygon(cx - 5, cy - 8, cx - 5, cy + 8, cx + 7, cy, fill=FG, outline="")
        else:
            c.create_rectangle(cx - 6, cy - 8, cx - 2, cy + 8, fill=FG, outline="")
            c.create_rectangle(cx + 2, cy - 8, cx + 6, cy + 8, fill=FG, outline="")

    def _ico_next(self, c, cx, cy):
        c.create_polygon(cx - 8, cy - 7, cx - 8, cy + 7, cx + 1, cy, fill=FG, outline="")
        c.create_rectangle(cx + 3, cy - 7, cx + 6, cy + 7, fill=FG, outline="")

    def _ico_gear(self, c, cx, cy):
        import math
        for i in range(8):
            a = math.radians(i * 45)
            c.create_line(cx + 5.2 * math.cos(a), cy + 5.2 * math.sin(a),
                          cx + 8.2 * math.cos(a), cy + 8.2 * math.sin(a), fill=DIM, width=2)
        c.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, outline=DIM, width=1.6)
        c.create_oval(cx - 2, cy - 2, cx + 2, cy + 2, outline=DIM, width=1)

    def _ico_vol(self, c, cx, cy, muted):
        c.create_polygon(cx - 9, cy - 3.5, cx - 5.5, cy - 3.5, cx - 1, cy - 8,
                         cx - 1, cy + 8, cx - 5.5, cy + 3.5, cx - 9, cy + 3.5,
                         fill=DIM, outline="")
        if muted:
            c.create_line(cx + 2, cy - 4, cx + 8, cy + 4, fill=RED, width=2)
            c.create_line(cx + 8, cy - 4, cx + 2, cy + 4, fill=RED, width=2)
        else:
            c.create_arc(cx + 1, cy - 5, cx + 9, cy + 5, start=-55, extent=110,
                         style="arc", outline=DIM, width=1.6)
            c.create_arc(cx + 1, cy - 9, cx + 12, cy + 9, start=-55, extent=110,
                         style="arc", outline=DIM, width=1.6)

    def _ico_full(self, c, cx, cy):
        for sx in (-1, 1):
            for sy in (-1, 1):
                c.create_line(cx + sx * 8, cy + sy * 8, cx + sx * 3.5, cy + sy * 8,
                              fill=DIM, width=1.6)
                c.create_line(cx + sx * 8, cy + sy * 8, cx + sx * 8, cy + sy * 3.5,
                              fill=DIM, width=1.6)

    # ------------------------------------------------------------ 绘制
    def _draw(self):
        c = self.canvas
        c.delete("all")
        w = max(360, self._w or 640)
        c.create_rectangle(0, 0, w, BAR_H, fill=BG, outline="")

        # 上排：进度（和页面一样 3px 灰轨 + 红进度 + 白点）
        x0, py, x1 = self._prog_box(w)
        c.create_line(x0, py, x1, py, fill=TRACK, width=3)
        dur = getattr(self, "_dur", 0) or 0
        t = getattr(self, "_time", 0) or 0
        if dur > 0:
            px = x0 + (x1 - x0) * min(1.0, t / dur)
            c.create_line(x0, py, px, py, fill=RED, width=3)
            c.create_oval(px - 6, py - 6, px + 6, py + 6, fill="#ffffff", outline="")

        lay = self._build_layout(w)
        by = lay["row"]
        hv = getattr(self, "_hover", "")

        def hot(name):
            box = lay.get(name)
            if hv == name and isinstance(box, tuple):
                self._rr(c, box[0], by - 14, box[1], by + 14, 8, fill="#2a3040")

        # ▶ / ⏸
        hot("play")
        self._ico_play(c, self._center(lay["play"]), by, getattr(self, "_paused", False))
        # ⏭
        hot("next")
        self._ico_next(c, self._center(lay["next"]), by)
        # 时间
        c.create_text(lay["time"], by, anchor="w", fill=DIM, font=("Segoe UI", 12),
                      text=("%s / %s" % (_fmt(t), _fmt(dur)) if dur else _fmt(t)))

        # 清晰度 / 倍速（文字按钮，和页面 .cBtn.txt 一致）
        hot("q")
        c.create_text(lay["q"][0] + 10, by, anchor="w", fill=DIM, font=("Segoe UI", 12),
                      text=self._q_text())
        hot("rate")
        c.create_text(lay["rate"][0] + 10, by, anchor="w", fill=DIM, font=("Segoe UI", 12),
                      text=self._rate_text())
        # ⚙
        hot("gear")
        self._ico_gear(c, self._center(lay["gear"]), by)
        # 🔊
        hot("vol")
        self._ico_vol(c, self._center(lay["vol"]) - 3, by, self._mute or self._volume <= 0)
        # ⛶
        hot("full")
        self._ico_full(c, self._center(lay["full"]), by)
        # 条上临时提示（换集失败之类的 toast）
        note = getattr(self, "_note", "")
        if note:
            tw = self._measure(("%s / %s" % (_fmt(t), _fmt(dur))), 12)
            c.create_text(lay["time"] + tw + 16, by, anchor="w", fill=RED,
                          font=("Segoe UI", 11), text=note)
        self._lay = lay

    def _on_motion(self, ev):
        w = max(360, self._w or 640)
        lay = getattr(self, "_lay", None) or self._build_layout(w)
        by = lay["row"]
        hit = ""
        if abs(ev.y - by) <= 16:
            for name in ("play", "next", "q", "rate", "gear", "vol", "full"):
                box = lay.get(name)
                if isinstance(box, tuple) and box[0] <= ev.x <= box[1]:
                    hit = name
                    break
        if hit != getattr(self, "_hover", ""):
            self._hover = hit
            self._draw()

    # ------------------------------------------------------------ 弹层外壳
    def _new_menu(self, wdt, h):
        tk = self._tk
        top = tk.Toplevel(self.root)
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        # 圆角靠「窗口底色当钥匙色」抠出来，不然四角会是一块方形底色
        top.configure(bg=KEY_BG)
        try:
            top.attributes("-transparentcolor", KEY_BG)
        except Exception:
            pass
        cv = tk.Canvas(top, width=wdt, height=h, bg=KEY_BG, highlightthickness=0, bd=0)
        cv.pack()
        # Windows 只把滚轮消息发给「有焦点的窗口」：无边框弹层不抢焦点就收不到滚轮，
        # 音量面板也就没法用滚轮调。这里先抢到焦点，收面板时再把焦点还给播放窗。
        try:
            top.focus_force()
        except Exception:
            pass
        self._menu = top
        self._menu_cv = cv
        return top, cv

    def _anchor(self, name):
        """按钮中心（canvas 局部坐标）。宽度取窗口真实宽度现算，不吃旧的布局缓存。"""
        w = int(self._geo[2]) if self._geo else int(self._w or 640)
        if w < 360:
            w = 360
        box = self._build_layout(w).get(name)
        if isinstance(box, tuple):
            return (box[0] + box[1]) // 2
        return w - 60

    def _place_menu(self, top, wdt, h, anchor_x, follow=False):
        g = self._geo or (0, 0, 0, 0)
        # anchor_x 是 canvas 局部坐标，必须加上窗口在屏幕上的 x 才是真的屏幕位置
        x = g[0] + int(anchor_x) - wdt // 2
        x = max(g[0] + 6, min(x, g[0] + g[2] - wdt - 6))
        ytop = max(8, g[1] - h - 6)
        if follow and self._menu_geo == (int(x), int(ytop), int(wdt), int(h)):
            return
        self._menu_geo = (int(x), int(ytop), int(wdt), int(h))
        top.geometry("%dx%d+%d+%d" % (wdt, h, int(x), int(ytop)))
        if follow:
            return
        top.lift()
        try:
            top.update_idletasks()
            others = [wnd for wnd in _tk_windows() if wnd != self._hwnd]
            if others and self._hwnd:
                _u32.SetWindowLongPtrW(others[-1], -8, ctypes.c_void_p(self._hwnd))
                _u32.SetWindowPos(others[-1], -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
        except Exception:
            pass

    def _follow_menu(self):
        """窗口被拖动/缩放时，弹层按当前按钮位置重新贴一遍。"""
        if self._menu is None or not self._menu_geo or not self._menu_for:
            return
        try:
            wdt, h = self._menu_geo[2], self._menu_geo[3]
            self._place_menu(self._menu, wdt, h, self._anchor(self._menu_for), follow=True)
        except Exception:
            pass

    def _close_menu(self):
        if self._menu:
            try:
                self._menu.destroy()
            except Exception:
                pass
            self._menu = None
            self._menu_cv = None
            self._menu_items = []
            self._menu_for = ""
            self._menu_geo = None
            self._vol_redraw = None
            try:
                self.root.after(700, self._maybe_hide)
            except Exception:
                pass

    def _maybe_hide(self):
        """弹层收掉后：鼠标已经不在条上了就顺势收回去。"""
        if self._menu or not self._shown or not self._geo:
            return
        pt = wintypes.POINT()
        _u32.GetCursorPos(ctypes.byref(pt))
        x0, y0, w, h = self._geo
        if not (x0 <= pt.x <= x0 + w and y0 <= pt.y <= y0 + h):
            self._hide()

    def _popup(self, anchor, items, on_pick, title=""):
        """列表式弹层（清晰度 / 倍速），外观对齐页面 .popMenu：圆角、当前项红色 + 左侧红标。
        anchor 传按钮名（"q"/"rate"），位置按窗口当前宽度现算，弹层跟着窗口走。"""
        self._close_menu()
        if not items:
            return
        self._menu_for = anchor if isinstance(anchor, str) else ""
        anchor_x = self._anchor(anchor) if isinstance(anchor, str) else int(anchor)
        row_h, pad, wdt = 34, 8, 196
        h = pad * 2 + row_h * len(items) + (20 if title else 0)
        top, cv = self._new_menu(wdt, h)
        self._rr(cv, 1, 1, wdt - 1, h - 1, 10, fill=MENU_BG)
        y = pad
        if title:
            cv.create_text(wdt // 2, y + 5, fill="#7f8a9c", font=("Segoe UI", 8), text=title)
            y += 20
        top_y = y
        for txt, val, cur, *rest in items:
            badge = rest[0] if rest else ""
            cy = y + row_h // 2
            tw = self._measure(txt, 11, cur)
            bw = (self._measure(badge, 8) + 12) if badge else 0
            total = tw + (bw + 6 if badge else 0)
            left = (wdt - total) // 2 + (6 if cur else 0)
            if cur:
                cv.create_rectangle(left - 11, cy - 8, left - 8, cy + 8, fill=RED, outline="")
            cv.create_text(left, cy, anchor="w", fill=(RED if cur else DIM),
                           font=("Segoe UI", 11, "bold" if cur else "normal"), text=txt)
            if badge:
                bx0 = left + tw + 6
                self._rr(cv, bx0, cy - 9, bx0 + bw, cy + 9, 4, fill="#24262b",
                         outline="#3c3f47")
                cv.create_text(bx0 + bw // 2, cy, fill="#8d929c", font=("Segoe UI", 8),
                               text=badge)
            y += row_h

        def _pick(ev):
            idx = (ev.y - top_y) // row_h
            if 0 <= idx < len(items):
                v = items[int(idx)][1]
                self._close_menu()
                on_pick(v)
        cv.bind("<Button-1>", _pick)
        self._place_menu(top, wdt, h, anchor_x)
        self._menu_items = items

    # ------------------------------------------------------------ 设置面板（对齐页面 #setMenu）
    def _open_settings(self):
        self._close_menu()
        # 打开面板前先跟服务端对一次，页面刚改过的值立刻就能看到
        try:
            self._sync_settings()
        except Exception:
            pass
        wdt, h = 300, 268
        top, cv = self._new_menu(wdt, h)
        hits = []
        pad = 16

        def chip(x0, y0, x1, y1, text, on, act, r=9, size=9):
            if on:
                self._rr(cv, x0, y0, x1, y1, r, fill=RED)
            else:
                self._rr(cv, x0, y0, x1, y1, r, fill="#26262c")
            cv.create_text((x0 + x1) // 2, (y0 + y1) // 2, text=text,
                           fill=("#ffffff" if on else DIM), font=("Segoe UI", size))
            hits.append((x0, y0, x1, y1, act))

        def draw():
            cv.delete("all")
            hits.clear()
            st = self._set
            self._rr(cv, 1, 1, wdt - 1, h - 1, 12, fill=MENU_BG)
            cv.create_text(pad, 20, anchor="w", text="设置", fill="#9aa1ad",
                           font=("Segoe UI", 11, "bold"))

            # 自动跳过片头
            cv.create_text(pad, 48, anchor="w", text="自动跳过片头", fill=DIM, font=("Segoe UI", 10))
            on = bool(st.get("autoskip"))
            x1 = wdt - pad
            self._rr(cv, x1 - 38, 39, x1, 57, 9, fill=("#3a3d44" if not on else RED))
            kx = (x1 - 20) if on else (x1 - 36)
            cv.create_oval(kx, 41, kx + 14, 55, fill="#ffffff", outline="")
            hits.append((x1 - 42, 36, x1 + 2, 60, ("autoskip", not on)))

            # 片头时长：− [90 秒] + [立即跳过]
            cv.create_text(pad, 76, anchor="w", text="片头时长", fill="#7c8390",
                           font=("Segoe UI", 9))
            chip(pad, 88, pad + 34, 116, "−", False, ("skip", -10))
            self._rr(cv, pad + 38, 88, pad + 128, 116, 9, fill="#26262c")
            cv.create_text(pad + 83, 102, text="%d 秒" % int(st.get("skip") or 90),
                           fill=FG, font=("Segoe UI", 10))
            chip(pad + 132, 88, pad + 166, 116, "+", False, ("skip", 10))
            chip(pad + 170, 88, wdt - pad, 116, "立即跳过", False, ("skipnow", 0))
            inner = wdt - pad * 2
            cw = (inner - 16) // 3
            for i, sec in enumerate((60, 90, 120)):
                x0 = pad + i * (cw + 8)
                chip(x0, 124, x0 + cw, 152, "%ds" % sec, int(st.get("skip") or 90) == sec,
                     ("skipset", sec))

            # 播放设置
            cv.create_text(pad, 170, anchor="w", text="播放设置", fill="#7c8390",
                           font=("Segoe UI", 9))
            chip(pad, 182, pad + (inner - 8) // 2, 210, "适应", st.get("fit") != "cover",
                 ("fit", "contain"))
            chip(pad + (inner - 8) // 2 + 8, 182, wdt - pad, 210, "铺满", st.get("fit") == "cover",
                 ("fit", "cover"))
            chip(pad, 218, wdt - pad, 250, "自动连播", bool(st.get("autonext")),
                 ("autonext", not st.get("autonext")))

        def click(ev):
            for x0, y0, x1, y1, act in list(hits):
                if x0 <= ev.x <= x1 and y0 <= ev.y <= y1:
                    kind, val = act
                    if kind == "skip":
                        new = max(10, min(300, int(self._set.get("skip") or 90) + val))
                        self._set["skip"] = new
                        _post("/api/anime/mpv/settings", {"skip": new})
                    elif kind == "skipset":
                        self._set["skip"] = val
                        _post("/api/anime/mpv/settings", {"skip": val})
                    elif kind == "skipnow":
                        self.p.ctl("seek", float(self._set.get("skip") or 90))
                    elif kind == "fit":
                        self._set["fit"] = val
                        _post("/api/anime/mpv/settings", {"fit": val})
                    elif kind in ("autoskip", "autonext"):
                        self._set[kind] = bool(val)
                        _post("/api/anime/mpv/settings", {kind: bool(val)})
                    draw()
                    return

        cv.bind("<Button-1>", click)
        draw()
        self._menu_for = "gear"
        self._place_menu(top, wdt, h, self._anchor("gear"))

    # ------------------------------------------------------------ 音量面板（对齐页面 #volPanel）
    def _open_volume(self):
        self._close_menu()
        wdt, h = 84, 218
        top, cv = self._new_menu(wdt, h)
        track_top, track_bot, tx = 44, h - 50, wdt // 2
        drag = [False]

        def draw():
            cv.delete("all")
            self._rr(cv, 1, 1, wdt - 1, h - 1, 12, fill=MENU_BG)
            vol = int(getattr(self, "_volume", 100))
            cv.create_text(tx, 22, text="%d" % vol, fill="#ffffff", font=("Segoe UI", 11, "bold"))
            cv.create_line(tx, track_top, tx, track_bot, fill="#33363d", width=3)
            yfill = track_bot - (track_bot - track_top) * (vol / 100.0)
            cv.create_line(tx, track_bot, tx, yfill, fill=RED, width=3)
            cv.create_oval(tx - 6, yfill - 6, tx + 6, yfill + 6, fill=RED, outline="")
            self._ico_vol(cv, tx - 2, h - 24, vol <= 0)

        def setvol(ev):
            r = (track_bot - ev.y) / float(track_bot - track_top)
            r = max(0.0, min(1.0, r))
            val = int(round(r * 100))
            self._volume = val
            self._vol_ts = time.time()
            self._mute = val == 0
            self.p.ctl("volume", val)
            draw()
            if self._shown:
                self._draw()

        def press(ev):
            if track_top - 14 <= ev.y <= track_bot + 14:
                drag[0] = True
                setvol(ev)

        def move(ev):
            if drag[0]:
                setvol(ev)

        def release(_ev):
            drag[0] = False

        cv.bind("<Button-1>", press)
        cv.bind("<B1-Motion>", move)
        cv.bind("<ButtonRelease-1>", release)
        self._vol_redraw = draw
        draw()
        self._menu_for = "vol"
        self._place_menu(top, wdt, h, self._anchor("vol"))

    # ------------------------------------------------------------ 交互
    def _click(self, ev):
        w = max(360, self._w or 640)
        lay = self._lay or self._build_layout(w)
        y, x = ev.y, ev.x
        if y < 32:                                    # 上排：进度条
            x0, _, x1 = self._prog_box(w)
            dur = getattr(self, "_dur", 0) or 0
            if dur > 0 and x0 <= x <= x1:
                self._seek((x - x0) / float(x1 - x0))
            return
        if abs(y - lay["row"]) > 16:
            return
        for name in ("play", "next", "q", "rate", "gear", "vol", "full"):
            box = lay.get(name)
            if box and box[0] <= x <= box[1]:
                self._on_btn(name)
                return

    def _nudge_volume(self, step):
        """滚轮调音量：一次 5，夹在 0–100 里，面板开着就同步刷面板。"""
        val = max(0, min(100, int(getattr(self, "_volume", 100)) + int(step)))
        self._volume = val
        self._vol_ts = time.time()
        self._mute = val == 0
        self.p.ctl("volume", val)
        if self._shown:
            self._draw()
        hook = getattr(self, "_vol_redraw", None)
        if hook:
            try:
                hook()
            except Exception:
                pass

    def _hook_wheel(self, delta, x, y):
        """滚轮钩子回调（钩子线程里跑）：面板开着且光标压在面板或音量图标上时才记一笔。"""
        if self._menu_for != "vol" or not self._menu_geo:
            return
        mx, my, mw, mh = self._menu_geo
        over_panel = mx - 6 <= x <= mx + mw + 6 and my - 6 <= y <= my + mh + 6
        if not over_panel and self._geo and self._lay:
            # 光标还停在音量图标上也认，免得刚点开面板不挪鼠标就滚不动
            g = self._geo
            box = self._lay.get("vol") or (0, 0)
            row = self._lay.get("row") or (BAR_H - 22)
            over_panel = (g[0] + box[0] - 4 <= x <= g[0] + box[1] + 4 and
                          g[1] + row - 20 <= y <= g[1] + row + 20)
        if over_panel:
            self._wheel_q.put(5 if delta > 0 else -5)

    def _on_btn(self, name):
        if name == "play":
            self.p.ctl("toggle")
            self._paused = not getattr(self, "_paused", False)
            self._draw()
        elif name == "next":
            self._go_next()
        elif name == "q":
            self._open_quality()
        elif name == "rate":
            cur = getattr(self, "_speed", 1.0)
            self._popup("rate",
                        [(_rate_text(r), r, abs(r - cur) < 0.01) for r in RATES],
                        self._set_rate, "")
        elif name == "gear":
            self._open_settings()
        elif name == "vol":
            self._open_volume()
        elif name == "full":
            self.p.ctl("fullscreen")

    def _go_next(self):
        def work():
            d = _post("/api/anime/mpv/ctl", {"action": "next"})
            if not d.get("ok"):
                self._ui(lambda: self._tip(d.get("err") or "没有下一集了"))
        threading.Thread(target=work, daemon=True).start()

    def _tip(self, msg):
        """条上临时提示（页面里是 toast）：直接画在时间位置右边 3 秒。"""
        self._note = msg
        self._draw()
        try:
            self.root.after(2600, self._tip_clear)
        except Exception:
            pass

    def _tip_clear(self):
        self._note = ""
        self._draw()

    def _drag(self, ev):
        self._dragging = True
        w = max(360, self._w or 640)
        dur = getattr(self, "_dur", 0) or 0
        x0, _, x1 = self._prog_box(w)
        if ev.y < 32 and dur > 0 and x1 > x0:
            self._seek(min(1.0, max(0.0, (ev.x - x0) / float(x1 - x0))))

    def _release(self, ev):
        was = self._dragging
        self._dragging = False
        if not was:
            return
        r = getattr(self, "_drag_ratio", None)
        dur = getattr(self, "_dur", 0) or 0
        if r is not None and dur > 0:
            self._time = dur * r
            self.p.ctl("seek", self._time)
            self._draw()

    def _seek(self, ratio):
        dur = getattr(self, "_dur", 0) or 0
        if dur <= 0:
            return
        t = dur * ratio
        self._time = t
        self._drag_ratio = ratio
        # 拖动时别把每个 motion 事件都塞进内核，8 次/秒够跟手了，松手再补最后一跳
        if self._dragging:
            now = time.time()
            if now - getattr(self, "_seek_ts", 0) < 0.12:
                self._draw()
                return
            self._seek_ts = now
        self.p.ctl("seek", t)
        self._draw()

    def _set_rate(self, r):
        self._speed = float(r)
        self.p.ctl("rate", self._speed)
        self._draw()

    def _open_quality(self):
        """清晰度列表来自 /api/anime/mpv/tracks（服务端按当前这一集现取）。"""
        self._popup("q",
                    [("正在取清晰度…", None, False)], lambda v: None)

        def work():
            d = _get("/api/anime/mpv/tracks")
            items = d.get("items") or []
            if not items:
                self._ui(lambda: self._close_menu())
                return
            cur_name = d.get("cur") or ""

            def pick(name):
                threading.Thread(target=lambda: _post("/api/anime/mpv/ctl",
                                                      {"action": "quality", "value": name}),
                                 daemon=True).start()

            rows = [(i.get("name") or "默认", i.get("name"), (i.get("name") == cur_name), "")
                    for i in items]
            self._ui(lambda: self._popup("q",
                                         rows, pick))

        threading.Thread(target=work, daemon=True).start()

    def _ui(self, fn):
        try:
            self.root.after(0, fn)
        except Exception:
            pass

    # ------------------------------------------------------------ 心跳
    def _sync_settings(self):
        """每 3 秒跟服务端对一次：片头时长 / 自动跳过 / 自动连播 / 适应铺满 / 当前清晰度档名。"""
        d = _get("/api/anime/mpv/settings")
        if isinstance(d, dict) and d:
            for k in ("skip", "autoskip", "autonext", "fit"):
                if k in d:
                    self._set[k] = d[k]
            if d.get("track"):
                self._set["track"] = str(d["track"])

    def _auto(self, st):
        """页面里那两个自动项：自动跳过片头 / 自动连播下一集。"""
        title = getattr(self, "_title", "")
        if title and title != getattr(self, "_lastTitle", ""):
            self._lastTitle = title
            self._nextSent = False
            self._skipPending = float(self._set.get("skip") or 0) if self._set.get("autoskip") else 0.0
        # 片源刚 loadfile 时 seek 会被丢掉：等它真出画面（有 dur、时间在走）再跳片头
        if getattr(self, "_skipPending", 0) > 0 and float(st.get("dur") or 0) > 0:
            t = float(st.get("time") or 0)
            if t > 0.4:
                if t < self._skipPending - 2:
                    self.p.ctl("seek", self._skipPending)
                self._skipPending = 0.0
        if self._ended and self._set.get("autonext") and not getattr(self, "_nextSent", False):
            self._nextSent = True
            self._go_next()
        if not self._ended:
            self._nextSent = False

    def _follow(self):
        """30ms 跟一次窗口位置：拖动/缩放 mpv 窗口时，条和弹层贴着走，不再按 350ms 跳。"""
        if self._stop_flag.is_set():
            if self._wheel:
                self._wheel.stop()
            try:
                self.root.destroy()
            except Exception:
                pass
            return
        try:
            while True:
                self._nudge_volume(self._wheel_q.get_nowait())
        except queue.Empty:
            pass
        try:
            if self._ensure_hwnd():
                self._place()
                self._hover_check()
                self._fastN = getattr(self, "_fastN", 0) + 1
                if self._fastN % 3 == 0:
                    self._topmost()
        except Exception:
            pass
        try:
            self.root.after(30, self._follow)
        except Exception:
            pass

    def _tick(self):
        if self._stop_flag.is_set():
            try:
                self.root.destroy()
            except Exception:
                pass
            return
        if not self._ensure_hwnd():
            try:
                self.root.destroy()
            except Exception:
                pass
            return
        if not self._place():
            try:
                self.root.after(150, self._tick)
            except Exception:
                pass
            return
        self._topmost()
        self._tickN = getattr(self, "_tickN", 0) + 1
        if self._tickN % 3 == 1:
            threading.Thread(target=self._sync_settings, daemon=True).start()
        st = self._now()
        self._auto(st)
        if self._menu is not None and self._shown and self._tickN % 2 == 0:
            # 弹层开着、鼠标又跑远了：把弹层收掉，条跟着隐回去
            pt = wintypes.POINT()
            _u32.GetCursorPos(ctypes.byref(pt))
            g = self._geo or (0, 0, 0, 0)
            inbar = g[0] <= pt.x <= g[0] + g[2] and g[1] <= pt.y <= g[1] + g[3]
            try:
                m = self._menu
                mx, my, mw, mh = m.winfo_rootx(), m.winfo_rooty(), m.winfo_width(), m.winfo_height()
                inmenu = mx - 6 <= pt.x <= mx + mw + 6 and my - 6 <= pt.y <= my + mh + 6
            except Exception:
                inmenu = False
            if not inbar and not inmenu:
                self._close_menu()
                self._hide()
        if self._shown:
            self._draw()
        try:
            self.root.after(350, self._tick)
        except Exception:
            pass

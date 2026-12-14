using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace ZhenCangHost
{
    /// <summary>
    /// 桌面级桌宠：真 alpha 的分层窗口（不是网页浮层），置顶、无边框、不进任务栏。
    /// 平时自己在桌面上溜达（走路 / 小跑 / 蹦一下 / 躺下睡），有一整套表情动作：
    /// 眨眼、打哈欠、犯困、扶下巴发呆、炸毛、揉鼻子、打喷嚏、挠头、抓耳挠腮、伸懒腰、转身。
    /// 助手面板打开时它趴到面板顶沿，会摇头晃脑；面板挪动它跟着挪。
    /// </summary>
    public sealed class PetForm : Form
    {
        private const int ULW_ALPHA = 0x02;
        private const byte AC_SRC_OVER = 0x00;
        private const byte AC_SRC_ALPHA = 0x01;
        private const int WS_EX_LAYERED = 0x00080000;
        private const int WS_EX_TOOLWINDOW = 0x00000080;
        private const int GWL_EXSTYLE = -20;
        private const int SWP_NOSIZE = 0x0001;
        private const int SWP_NOMOVE = 0x0002;
        private const int SWP_NOZORDER = 0x0004;
        private const int SWP_NOACTIVATE = 0x0010;
        private const int SWP_FRAMECHANGED = 0x0020;
        private static readonly IntPtr HwndTopmost = new IntPtr(-1);

        private const int WinW = 224;
        private const int WinH = 300;
        private const int FootPad = 16;
        private const int LeanW = 190;
        private const int LeanH = 172;
        private const int SleepW = 300;
        private const int SleepH = 186;

        [DllImport("user32.dll")] private static extern int GetWindowLong(IntPtr hWnd, int nIndex);
        [DllImport("user32.dll")] private static extern int SetWindowLong(IntPtr hWnd, int nIndex, int dwNewLong);
        [DllImport("user32.dll")] private static extern bool SetWindowPos(IntPtr hWnd, IntPtr after, int x, int y, int cx, int cy, uint flags);
        [DllImport("user32.dll")] private static extern IntPtr GetDC(IntPtr hWnd);
        [DllImport("user32.dll")] private static extern int ReleaseDC(IntPtr hWnd, IntPtr hdc);
        [DllImport("gdi32.dll")] private static extern IntPtr CreateCompatibleDC(IntPtr hdc);
        [DllImport("gdi32.dll")] private static extern bool DeleteDC(IntPtr hdc);
        [DllImport("gdi32.dll")] private static extern IntPtr SelectObject(IntPtr hdc, IntPtr obj);
        [DllImport("gdi32.dll")] private static extern bool DeleteObject(IntPtr obj);
        [DllImport("gdi32.dll")] private static extern IntPtr CreateDIBSection(IntPtr hdc, ref BitmapInfo pbmi, uint usage, out IntPtr bits, IntPtr section, uint offset);
        [DllImport("kernel32.dll", EntryPoint = "RtlMoveMemory")] private static extern void RtlMoveMemory(IntPtr dst, IntPtr src, int len);

        [StructLayout(LayoutKind.Sequential)]
        private struct BitmapInfoHeader
        {
            public int Size; public int Width; public int Height;
            public short Planes; public short BitCount;
            public int Compression; public int SizeImage;
            public int XPelsPerMeter; public int YPelsPerMeter;
            public int ClrUsed; public int ClrImportant;
        }
        [StructLayout(LayoutKind.Sequential)]
        private struct BitmapInfo { public BitmapInfoHeader Header; }

        [StructLayout(LayoutKind.Sequential)] private struct NativePoint { public int X; public int Y; }
        [StructLayout(LayoutKind.Sequential)] private struct NativeSize { public int CX; public int CY; }
        [StructLayout(LayoutKind.Sequential, Pack = 1)]
        private struct BlendFunc { public byte BlendOp; public byte BlendFlags; public byte SourceConstantAlpha; public byte AlphaFormat; }
        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool UpdateLayeredWindow(IntPtr hwnd, IntPtr hdcDst, ref NativePoint pptDst,
            ref NativeSize psize, IntPtr hdcSrc, ref NativePoint pptSrc, int crKey, ref BlendFunc pblend, int dwFlags);

        private string _dir;
        private readonly string _customPath;
        private readonly Action _onOpen;
        private readonly Action _onQuit;
        private readonly Action _onChat;
        private readonly Action<string> _log;
        private readonly Dictionary<string, Image> _sprites = new Dictionary<string, Image>();
        private readonly Timer _frame = new Timer();
        private readonly Random _rand = new Random();
        private readonly System.Diagnostics.Stopwatch _clock = System.Diagnostics.Stopwatch.StartNew();

        private Bitmap _canvas;
        private Graphics _g;
        private int _canvasW, _canvasH;
        private IntPtr _memDc = IntPtr.Zero;
        private IntPtr _hBmp = IntPtr.Zero;
        private IntPtr _bits = IntPtr.Zero;

        private string _emotion = "neutral";
        private int _mode;                       // 0 站着 / 1 走 / 2 干活 / 3 趴在面板顶沿 / 4 睡
        private string _act = "";                // 正在演的表情动作（帧名）
        private long _actUntil;
        private long _blinkUntil;
        private long _nextBlinkAt;
        private long _nextChipAt;
        private long _talkUntil;                 // 正在说话（口型交替 + 点头）
        private bool _talkHold;                  // 语音没播完就一直算"在说话"，由前端 idle 收尾
        private long _talkStart;
        private long _idleSince;
        private long _waveUntil;
        private bool _running;

        private float _phase;
        private float _bobY;
        private float _tilt;
        private bool _flip;
        private bool _paused;
        private float _zoom = 1f;                // 滚轮缩放：0.8 ~ 1.4
        private int _groundY;
        private int _targetX;
        private long _nextWanderAt;
        private long _nextTopMostAt;
        private int _anchorX, _anchorY, _anchorW;

        private Point _pressScreen;
        private Point _pressWin;
        private bool _pressed;
        private bool _dragging;
        private bool _painted;
        private bool _layeredLogged;
        private bool _frameDumped;
        private int _paintFails;
        private bool _trace = Environment.GetEnvironmentVariable("ZC_PET_TRACE") == "1";   // 带环境变量启动才记帧日志
        private bool _walk4;                     // 这套形象有没有四帧行走序列
        private long _turnUntil;                 // 掉头时露背影的那一小段
        private string _traceLast;

        // 可以"演一下"的表情动作，值和 web/pet 里的帧名一致
        private static readonly string[] CHIPS = { "yawn", "sleepy", "chin", "fluff", "nose", "sneeze", "scratch", "ear", "bored", "stretch" };
        private static readonly Dictionary<string, int> ACT_MS = new Dictionary<string, int> {
            { "yawn", 3200 }, { "sleepy", 3000 }, { "chin", 3000 }, { "fluff", 2600 },
            { "nose", 2200 }, { "sneeze", 1700 }, { "scratch", 3000 }, { "ear", 2600 },
            { "bored", 4200 }, { "stretch", 2800 }, { "wave", 1700 }, { "jump", 900 },
            { "turn", 2000 }, { "blink", 160 }, { "sleep", 5000 },
        };

        public PetForm(string petDir, string customPath, Action onOpen, Action onQuit, Action<string> log,
                       Action onChat = null)
        {
            _dir = petDir;
            _walk4 = File.Exists(Path.Combine(petDir, "walk_1.png")) && File.Exists(Path.Combine(petDir, "walk_4.png"));
            _customPath = customPath;
            _onOpen = onOpen;
            _onQuit = onQuit;
            _onChat = onChat;
            _log = log;

            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            TopMost = true;
            StartPosition = FormStartPosition.Manual;
            Size = new Size(WinW, WinH);
            BackColor = Color.Black;

            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            _groundY = wa.Bottom - WinH + 20;
            Location = new Point(Math.Max(wa.Left, wa.Right - WinW - 30), _groundY);
            _nextWanderAt = _clock.ElapsedMilliseconds + 4000;
            _nextBlinkAt = _clock.ElapsedMilliseconds + 2600;
            _nextChipAt = _clock.ElapsedMilliseconds + 7000;
            _idleSince = _clock.ElapsedMilliseconds;

            MakeCanvas(WinW, WinH);

            _frame.Interval = 33;
            _frame.Tick += delegate { Step(); };
        }

        protected override bool ShowWithoutActivation { get { return true; } }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            EnsureLayered();
            _frame.Start();
        }

        /// 分层样式每次画之前都要确认：窗体重建 Handle 会把这套扩展样式丢掉，
        /// 丢掉之后 UpdateLayeredWindow 直接报 87，窗口就是全透明什么都不显示。
        private void EnsureLayered()
        {
            if (!IsHandleCreated) return;
            int style = GetWindowLong(Handle, GWL_EXSTYLE);
            int want = style | WS_EX_LAYERED | WS_EX_TOOLWINDOW;
            if (style != want)
            {
                SetWindowLong(Handle, GWL_EXSTYLE, want);
                SetWindowPos(Handle, IntPtr.Zero, 0, 0, 0, 0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED);
            }
            if (_log != null && !_layeredLogged)
            {
                _layeredLogged = true;
                _log("pet exstyle=0x" + GetWindowLong(Handle, GWL_EXSTYLE).ToString("X"));
            }
        }

        private void MakeCanvas(int w, int h)
        {
            if (_g != null) { _g.Dispose(); _g = null; }
            if (_canvas != null) { _canvas.Dispose(); _canvas = null; }
            ReleaseSurface();
            _canvasW = w; _canvasH = h;
            _canvas = new Bitmap(w, h, PixelFormat.Format32bppPArgb);
            _g = Graphics.FromImage(_canvas);
            _g.SmoothingMode = SmoothingMode.AntiAlias;
            _g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            _g.PixelOffsetMode = PixelOffsetMode.HighQuality;
        }

        private void ReleaseSurface()
        {
            if (_hBmp != IntPtr.Zero) { DeleteObject(_hBmp); _hBmp = IntPtr.Zero; }
            if (_memDc != IntPtr.Zero) { DeleteDC(_memDc); _memDc = IntPtr.Zero; }
            _bits = IntPtr.Zero;
        }

        protected override void OnHandleDestroyed(EventArgs e)
        {
            _frame.Stop();
            base.OnHandleDestroyed(e);
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                _frame.Stop();
                _frame.Dispose();
                if (_g != null) { _g.Dispose(); _g = null; }
                if (_canvas != null) { _canvas.Dispose(); _canvas = null; }
                ReleaseSurface();
                foreach (Image img in _sprites.Values) { if (img != null) img.Dispose(); }
                _sprites.Clear();
            }
            base.Dispose(disposing);
        }

        // ---------------------------------------------------------- 对外接口

        /// <summary>助手说：我打开着，你趴我顶上去。坐标是屏幕像素。每次面板挪动都会再调一次。</summary>
        public void SetAnchor(int x, int y, int w)
        {
            if (_dragging) return;
            _anchorX = x; _anchorY = y; _anchorW = w;
            if (_mode != 3)
            {
                _mode = 3;
                _act = ""; _actUntil = 0;
                MakeCanvas(LeanW, LeanH);
                MoveTo(x + (w - LeanW) / 2, y - LeanH + 4, LeanW, LeanH);
            }
            else
            {
                MoveTo(x + (w - LeanW) / 2, y - LeanH + 4);   // 已经在趴着：跟着面板一起挪
            }
        }

        public void ClearAnchor()
        {
            if (_mode != 3) return;
            _mode = 0;
            _act = ""; _actUntil = 0;
            MakeCanvas(ZW, ZH);
            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            _groundY = wa.Bottom - ZH + 20;
            MoveTo(Left + (LeanW - ZW) / 2, _groundY, ZW, ZH);
            _nextWanderAt = _clock.ElapsedMilliseconds + 2500 + _rand.Next(4000);
            _idleSince = _clock.ElapsedMilliseconds;
        }

        /// <summary>主窗口告诉桌宠：现在是在干活（busy，配思考脸）、在说话（talk）还是闲下来了。</summary>
        public void SetPetState(string mode, string emotion, string act = null)
        {
            if (!string.IsNullOrEmpty(emotion)) _emotion = emotion;
            if (!string.IsNullOrEmpty(act)) Play(act);
            // 睡着的别被"在干活 / 说话"直接翻起来：先叫醒（伸个懒腰）再进新状态
            if (mode == "busy")
            {
                _talkHold = false;
                if (_mode == 4) Wake(false);
                if (_mode != 3) _mode = 2;
            }
            else if (mode == "talk")
            {
                _talkHold = true;
                _talkStart = _clock.ElapsedMilliseconds;
                _waveUntil = _clock.ElapsedMilliseconds + 1600;
                _talkUntil = _clock.ElapsedMilliseconds + 2400;   // 说话时口型交替；前端说完会再发 idle
                bool wantSleep = _act == "sleep" && _clock.ElapsedMilliseconds < _actUntil;
                if (_mode == 4 && !wantSleep) Wake(true);
                if (_mode != 3 && _mode != 4) _mode = 0;
                _idleSince = _clock.ElapsedMilliseconds;
            }
            else if (mode == "idle")
            {
                _talkHold = false;
                if (_mode == 4) return;                 // 睡着就让它睡，别一句话把它叫醒
                if (_mode != 3) _mode = 0;
                _nextWanderAt = _clock.ElapsedMilliseconds + 3000 + _rand.Next(4000);
                _idleSince = _clock.ElapsedMilliseconds;
            }
        }

        /// 立刻演一个动作（打电话、被叫醒、犯困都由它来）
        public void Play(string act)
        {
            if (string.IsNullOrEmpty(act)) return;
            if (act == "lean") { return; }
            if (act == "sleep")
            {
                EnterSleep();
                return;
            }
            if (_mode == 4) Wake(false);
            int ms;
            if (!ACT_MS.TryGetValue(act, out ms)) ms = 2400;
            _act = act;
            _actUntil = _clock.ElapsedMilliseconds + ms;
            _idleSince = _clock.ElapsedMilliseconds;
        }

        /// <summary>换角色包：换了目录就把旧帧丢掉重新读，脑子不动。</summary>
        public bool SetDir(string dir)
        {
            if (string.IsNullOrEmpty(dir) || !Directory.Exists(dir) || dir == _dir) return false;
            _dir = dir;
            _walk4 = File.Exists(Path.Combine(dir, "walk_1.png")) && File.Exists(Path.Combine(dir, "walk_4.png"));
            Reload();
            return true;
        }

        /// <summary>换了形象：把旧图丢掉重新读。</summary>
        public void Reload()
        {
            foreach (Image img in _sprites.Values) { if (img != null) img.Dispose(); }
            _sprites.Clear();
            _painted = false;
            if (_log != null) _frameDumped = false;   // 换形象后重抓一张调试帧，方便核对
            Push();
        }

        private bool CustomOn()
        {
            return !string.IsNullOrEmpty(_customPath) && File.Exists(_customPath);
        }

        private Image Sprite(string name)
        {
            if (string.IsNullOrEmpty(name)) name = "neutral";
            if (CustomOn()) name = "neutral";                   // 换了自己的形象：所有动作都画它那张
            Image img;
            if (_sprites.TryGetValue(name, out img)) return img;
            string path;
            if (name == "neutral" && !string.IsNullOrEmpty(_customPath) && File.Exists(_customPath))
                path = _customPath;
            else
                path = Path.Combine(_dir, name + ".png");
            if (!File.Exists(path)) path = Path.Combine(_dir, "neutral.png");
            if (File.Exists(path))
            {
                try
                {
                    using (FileStream fs = File.OpenRead(path))
                    using (Image raw = Image.FromStream(fs))
                    {
                        img = new Bitmap(raw);
                    }
                }
                catch (Exception) { img = null; }
            }
            _sprites[name] = img;
            return img;
        }

        private static bool HasActFrame(string a)
        {
            return a == "yawn" || a == "sleepy" || a == "chin" || a == "fluff" || a == "nose"
                || a == "sneeze" || a == "scratch" || a == "ear" || a == "bored" || a == "stretch"
                || a == "wave" || a == "jump" || a == "blink";
        }

        private string FrameName()
        {
            long now = _clock.ElapsedMilliseconds;
            if (CustomOn()) return "neutral";                   // 只有一张：动作靠身位、摆头、跳来表现
            if (!string.IsNullOrEmpty(_act) && now < _actUntil)
            {
                if (_act == "turn") return "back";
                if (HasActFrame(_act)) return _act;
            }
            if (_mode == 4) return "sleep";
            if (_mode == 3) return "lean";
            if (_talkHold || now < _talkUntil) return (now / 110) % 2 == 0 ? "neutral" : "happy";   // 说话：口型一张一合
            if (now < _waveUntil) return "wave";
            if (_mode == 2) return _emotion == "neutral" ? "thinking" : _emotion;
            if (now < _turnUntil) return "back";                 // 掉头：先给一帧背影，不要原地瞬间翻面
            if (_mode == 1)
            {
                // 四帧行走循环：1 左腿前 / 2 并拢 / 3 右腿前 / 4 并拢，跑动同一套只是更快
                int per = _running ? 140 : 200;
                if (_walk4)
                {
                    int wi = (int)(now / per) % 4 + 1;
                    return "walk_" + wi;
                }
                return _running ? ((now / 150) % 2 == 0 ? "run_a" : "run_b")
                                : ((now / 210) % 2 == 0 ? "walk_a" : "walk_b");
            }
            if (now < _blinkUntil) return "blink";
            return _emotion;
        }

        private void MoveTo(int x, int y)
        {
            MoveTo(x, y, Width, Height);
        }

        private void MoveTo(int x, int y, int w, int h)
        {
            if (Bounds.X == x && Bounds.Y == y && Width == w && Height == h) return;
            SetBounds(x, y, w, h, BoundsSpecified.All);
        }

        // ---------------------------------------------------------- 睡 / 醒
        private void EnterSleep()
        {
            if (_mode == 4) { _actUntil = _clock.ElapsedMilliseconds + 40000; return; }
            _mode = 4;
            _act = "sleep"; _actUntil = _clock.ElapsedMilliseconds + 40000;   // 最多睡 40 秒
            MakeCanvas(SleepW, SleepH);
            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            int nx = Left + (Width - SleepW) / 2;
            int ny = wa.Bottom - SleepH + 20;
            MoveTo(nx, ny, SleepW, SleepH);
        }

        private void Wake(bool stretch)
        {
            if (_mode != 4) return;
            _mode = 0;
            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            _groundY = wa.Bottom - ZH + 20;
            MakeCanvas(ZW, ZH);
            MoveTo(Left + (SleepW - ZW) / 2, _groundY, ZW, ZH);
            _idleSince = _clock.ElapsedMilliseconds;
            _nextWanderAt = _clock.ElapsedMilliseconds + 1500;
            if (stretch)
            {
                _act = "stretch";
                _actUntil = _clock.ElapsedMilliseconds + 2800;
            }
        }

        // ---------------------------------------------------------- 循环
        private void Step()
        {
            if (!IsHandleCreated || _canvas == null) return;
            _phase += 0.055f;
            long now = _clock.ElapsedMilliseconds;
            if (_talkUntil > 0 && now > _talkUntil) _talkUntil = 0;   // 说完话自动闭嘴
            if (_talkHold && _talkStart > 0 && now > _talkStart + 12000) _talkHold = false;   // 语音没回调时的兜底
            if (now - _nextTopMostAt > 1500)       // 别的置顶窗口（比如豆包工作窗）会压上来，隔一会儿顶回去
            {
                _nextTopMostAt = now;
                SetWindowPos(Handle, HwndTopmost, 0, 0, 0, 0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
            }

            if (_dragging)
            {
                _bobY = 0; _tilt = 0;
            }
            else if (_mode == 3)
            {
                // 趴着：说话点头，平时摇头晃脑（头的摆动靠整帧小角度旋转，轴在心口位置）
                bool talk = _talkHold || now < _waveUntil;
                _bobY = talk ? (float)(Math.Sin(_phase * 5.5) * 5.0) : (float)(Math.Sin(_phase * 0.8) * 1.4);
                _tilt = talk ? (float)(Math.Sin(_phase * 4.0) * 3.4) : (float)(Math.Sin(_phase * 0.55) * 5.0);
                if (now > _nextChipAt)
                {
                    _nextChipAt = now + 9000 + _rand.Next(12000);
                    Play(CHIPS[_rand.Next(CHIPS.Length)]);
                }
            }
            else if (_mode == 2)
            {
                _bobY = (float)(Math.Abs(Math.Sin(_phase * 2.1)) * 5.0);
                _tilt = 0;
            }
            else if (_mode == 4)
            {
                _bobY = (float)(Math.Sin(_phase * 0.28) * 2.0);         // 睡觉：很慢的呼吸
                _tilt = 0;
                if (_actUntil > 0 && now > _actUntil) Wake(true);
            }
            else if (_mode == 1)
            {
                float dx = _targetX - Left;
                float dist = Math.Abs(dx);
                if (dist < 2f)
                {
                    _mode = 0;
                    _nextWanderAt = now + 2500 + _rand.Next(5000);
                    _bobY = 0; _tilt = 0;
                    _running = false;
                }
                else
                {
                    float stepLen = Math.Min(_running ? 4.2f : 2.4f, dist);
                    int nx = (int)Math.Round(Left + Math.Sign(dx) * stepLen);
                    int ny = (int)Math.Round(Location.Y + (_groundY - Location.Y) * 0.08);
                    MoveTo(nx, ny);
                    bool wantFlip = dx < 0;
                    if (wantFlip != _flip)
                    {
                        _flip = wantFlip;
                        _turnUntil = now + 260;          // 掉头时先露一帧背影
                    }
                    // 走路要有起落：每迈一步重心上下 + 身体轻微前后晃，不然就是滑行
                    _bobY = CustomOn() ? (float)(Math.Sin(_phase * 3.4) * 3.4)
                                       : (float)(Math.Sin(_phase * 6.2) * 4.0);
                    _tilt = (float)(Math.Sin(_phase * 3.1) * 2.2);
                }
            }
            else
            {
                _bobY = (float)(Math.Sin(_phase * 0.6) * 0.9);
                _tilt = (float)(Math.Sin(_phase * 0.9) * 0.6);
                if (_talkHold || now < _talkUntil)
                {
                    // 说话：点头 + 轻微摇头，配合一张一合的口型
                    _bobY = (float)(Math.Sin(_phase * 6.0) * 2.2);
                    _tilt = (float)(Math.Sin(_phase * 2.2) * 1.8);
                }

                if (now >= _nextBlinkAt && now >= _actUntil && string.IsNullOrEmpty(_act))
                {
                    _nextBlinkAt = now + 2600 + _rand.Next(3200);
                    _blinkUntil = now + 160;
                }
                if (now >= _nextChipAt && now >= _actUntil)
                {
                    _nextChipAt = now + 4000 + _rand.Next(6000);
                    Play(CHIPS[_rand.Next(CHIPS.Length)]);
                }
                // 太久没人理它：自己躺下睡一会儿
                if (!_paused && now - _idleSince > 30000 && now >= _actUntil)
                {
                    _act = "";
                    EnterSleep();
                }
                else if (!_paused && now > _nextWanderAt)
                {
                    StartWander();
                }
            }

            Render();
        }

        private void StartWander()
        {
            Rectangle vs = SystemInformation.VirtualScreen;
            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            int minX = vs.Left + 4;
            int maxX = Math.Max(minX + 1, vs.Right - ZW - 4);
            int span = 180 + _rand.Next(520);
            int dir = _rand.Next(2) == 0 ? -1 : 1;
            int want = Left + dir * span;
            if (want < minX || want > maxX) want = Left - dir * span;
            _targetX = Math.Max(minX, Math.Min(maxX, want));
            _groundY = wa.Bottom - ZH + 20;
            _running = _rand.Next(4) == 0;                        // 四分之一的情况是小跑
            _mode = 1;
            _idleSince = _clock.ElapsedMilliseconds;
        }

        private void Render()
        {
            string fn = FrameName();
            if (_trace && fn != _traceLast)
            {
                _traceLast = fn;
                try
                {
                    File.AppendAllText(Path.Combine(Path.GetTempPath(), "pet_trace.log"),
                        DateTime.Now.ToString("HH:mm:ss.fff") + " mode=" + _mode + " hold=" + (_talkHold ? 1 : 0) + " frame=" + fn + Environment.NewLine);
                }
                catch (Exception) { }
            }
            Image sp = Sprite(fn);
            if (sp == null) return;
            bool custom = CustomOn();
            bool lean = _mode == 3;
            bool sleep = _mode == 4;
            // 趴着的时候一律只画上半截，才有"探出半个身子趴在沿上"的样子（连打哈欠也在这半截里）
            float srcH = lean ? sp.Height * 0.56f : (float)sp.Height;
            float srcW = (float)sp.Width;
            Graphics g = _g;
            g.Clear(Color.Transparent);
            float fitW = (float)(_canvasW - 10) / srcW;
            float fitH = (float)(_canvasH - (sleep ? 6 : FootPad + 6)) / srcH;
            float scale = Math.Min(fitW, fitH);
            // 呼吸：极轻微的整体缩放，站着 / 趴着频率不同，让它有"活物"感
            float breath = 1f + (float)Math.Sin(_phase * (lean ? 1.5f : 0.95f)) * 0.0075f;
            float dw = srcW * scale * breath, dh = srcH * scale * breath;
            float cx = _canvasW / 2f;
            float cy = (lean || sleep)
                ? _canvasH - dh / 2f + _bobY                    // 趴着 / 躺着：底边压住窗口底
                : _canvasH - FootPad - dh / 2f + _bobY;
            g.TranslateTransform(cx, cy);
            if (!sleep) g.RotateTransform(_tilt);
            if (_flip && !lean && !sleep) g.ScaleTransform(-1, 1);
            if (!string.IsNullOrEmpty(_act) && _act == "jump" && _clock.ElapsedMilliseconds < _actUntil)
            {
                // 蹦一下：整帧再往上抬一段，落地就回原位
                long left = _actUntil - _clock.ElapsedMilliseconds;
                float k = (float)(Math.Sin(Math.Min(1.0, left / 900.0) * Math.PI));
                g.TranslateTransform(0, -18f * k);
            }
            g.DrawImage(sp, new RectangleF(-dw / 2f, -dh / 2f, dw, dh),
                        new RectangleF(0f, 0f, srcW, srcH), GraphicsUnit.Pixel);
            g.ResetTransform();
            if (_log != null && !_frameDumped)
            {
                _frameDumped = true;
                try { _canvas.Save(Path.Combine(Path.GetTempPath(), "zc_pet_frame.png"), ImageFormat.Png); }
                catch (Exception) { }
            }
            Push();
        }

        private void EnsureSurface()
        {
            if (_hBmp != IntPtr.Zero) return;
            IntPtr screenDc = GetDC(IntPtr.Zero);
            _memDc = CreateCompatibleDC(screenDc);
            BitmapInfo bi = new BitmapInfo();
            bi.Header.Size = 40;
            bi.Header.Width = _canvasW;
            bi.Header.Height = -_canvasH;
            bi.Header.Planes = 1;
            bi.Header.BitCount = 32;
            bi.Header.Compression = 0;
            bi.Header.SizeImage = _canvasW * _canvasH * 4;
            _hBmp = CreateDIBSection(screenDc, ref bi, 0, out _bits, IntPtr.Zero, 0);
            SelectObject(_memDc, _hBmp);
            ReleaseDC(IntPtr.Zero, screenDc);
        }

        private void Blit()
        {
            if (_bits == IntPtr.Zero) return;
            BitmapData bd = _canvas.LockBits(new Rectangle(0, 0, _canvasW, _canvasH), ImageLockMode.ReadOnly, PixelFormat.Format32bppPArgb);
            try
            {
                for (int y = 0; y < _canvasH; y++)
                    RtlMoveMemory(IntPtr.Add(_bits, y * _canvasW * 4), IntPtr.Add(bd.Scan0, y * bd.Stride), _canvasW * 4);
            }
            finally { _canvas.UnlockBits(bd); }
        }

        private void Push()
        {
            EnsureLayered();
            EnsureSurface();
            Blit();
            IntPtr screenDc = GetDC(IntPtr.Zero);
            try
            {
                NativePoint dst = new NativePoint(); dst.X = Left; dst.Y = Top;
                NativeSize size = new NativeSize(); size.CX = _canvasW; size.CY = _canvasH;
                NativePoint src = new NativePoint();
                BlendFunc blend = new BlendFunc();
                blend.BlendOp = AC_SRC_OVER;
                blend.BlendFlags = 0;
                blend.SourceConstantAlpha = 255;
                blend.AlphaFormat = AC_SRC_ALPHA;
                bool ok = UpdateLayeredWindow(Handle, screenDc, ref dst, ref size, _memDc, ref src, 0, ref blend, ULW_ALPHA);
                if (!ok && _paintFails < 3)
                {
                    _paintFails++;
                    if (_log != null) _log("pet paint fail code=" + Marshal.GetLastWin32Error());
                }
                else if (ok && _paintFails == 0 && !_painted)
                {
                    _painted = true;
                    if (_log != null) _log("pet painted at " + Left + "," + Top);
                }
            }
            finally { ReleaseDC(IntPtr.Zero, screenDc); }
        }

        // ---------------------------------------------------------- 交互
        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            if (e.Button == MouseButtons.Right)
            {
                ShowMenu();
                return;
            }
            if (e.Button != MouseButtons.Left) return;
            _pressScreen = Cursor.Position;
            _pressWin = Location;
            _pressed = true;
            _dragging = false;
            Capture = true;
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            base.OnMouseMove(e);
            if (!_pressed) return;
            Point now = Cursor.Position;
            int dx = now.X - _pressScreen.X;
            int dy = now.Y - _pressScreen.Y;
            if (!_dragging && Math.Abs(dx) + Math.Abs(dy) > 8)
            {
                _dragging = true;
                if (_mode != 3) { if (_mode == 4) Wake(false); _mode = 0; }
            }
            if (_dragging) MoveTo(_pressWin.X + dx, _pressWin.Y + dy);
        }

        protected override void OnMouseUp(MouseEventArgs e)
        {
            base.OnMouseUp(e);
            if (e.Button != MouseButtons.Left) return;
            bool dragged = _dragging;
            _pressed = false;
            _dragging = false;
            Capture = false;
            if (!dragged)
            {
                if (_mode == 4) Wake(true);
                if (_mode != 3) _mode = 0;
                _nextWanderAt = _clock.ElapsedMilliseconds + 9000;
                _idleSince = _clock.ElapsedMilliseconds;
                if (_onOpen != null) _onOpen();
            }
            else
            {
                Rectangle wa = Screen.PrimaryScreen.WorkingArea;
                _groundY = wa.Bottom - ZH + 20;
                _nextWanderAt = _clock.ElapsedMilliseconds + 7000;
            }
        }

        /// <summary>双击 = 直接找它聊天</summary>
        protected override void OnDoubleClick(EventArgs e)
        {
            base.OnDoubleClick(e);
            _waveUntil = _clock.ElapsedMilliseconds + 1200;
            if (_onChat != null) _onChat();
            else if (_onOpen != null) _onOpen();
        }

        /// <summary>滚轮缩放：围着脚底放大缩小，脚底不挪位</summary>
        protected override void OnMouseWheel(MouseEventArgs e)
        {
            base.OnMouseWheel(e);
            if (_mode >= 3) return;                 // 趴着 / 躺着时按原尺寸画，不缩放
            SetZoom(_zoom + (e.Delta > 0 ? 0.06f : -0.06f));
        }

        public void SetZoom(float z)
        {
            z = Math.Max(0.78f, Math.Min(1.45f, z));
            if (Math.Abs(z - _zoom) < 0.002f) return;
            _zoom = z;
            if (_mode >= 3) return;
            int w = ZW, h = ZH;
            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            _groundY = wa.Bottom - h + 20;
            MakeCanvas(w, h);
            MoveTo(Left - (w - Width) / 2, _groundY, w, h);
        }

        private int ZW { get { return (int)Math.Round(WinW * _zoom); } }
        private int ZH { get { return (int)Math.Round(WinH * _zoom); } }

        // 只是把桌宠从桌面收起来：帧藏照常运行，重新显示由主窗口/网页那边调 Show 拉回来
        private void HidePet()
        {
            try { _paused = true; Hide(); } catch (Exception) { }
        }

        private void ShowMenu()
        {
            ContextMenuStrip menu = new ContextMenuStrip();
            menu.Items.Add("和桌宠聊聊", null, delegate
            {
                _waveUntil = _clock.ElapsedMilliseconds + 1200;
                if (_onChat != null) _onChat();
                else if (_onOpen != null) _onOpen();
            });
            menu.Items.Add("打开帧藏助手", null, delegate
            {
                if (_mode != 3) _mode = 0;
                _nextWanderAt = _clock.ElapsedMilliseconds + 9000;
                if (_onOpen != null) _onOpen();
            });
            menu.Items.Add("让它歇会儿", null, delegate { _paused = !_paused; if (!_paused) _nextWanderAt = _clock.ElapsedMilliseconds + 2000; });
            menu.Items.Add("变大一点", null, delegate { SetZoom(_zoom + 0.08f); });
            menu.Items.Add("变小一点", null, delegate { SetZoom(_zoom - 0.08f); });
            menu.Items.Add("还原大小", null, delegate { SetZoom(1f); });
            menu.Items.Add("打个哈欠", null, delegate { Play("yawn"); });
            menu.Items.Add("伸个懒腰", null, delegate { Play("stretch"); });
            menu.Items.Add("去睡觉", null, delegate { EnterSleep(); });
            menu.Items.Add("站回右下角", null, delegate
            {
                if (_mode == 4) Wake(false);
                Rectangle wa = Screen.PrimaryScreen.WorkingArea;
                _groundY = wa.Bottom - ZH + 20;
                _mode = 0;
                MoveTo(Math.Max(wa.Left, wa.Right - ZW - 30), _groundY, ZW, ZH);
                _nextWanderAt = _clock.ElapsedMilliseconds + 6000;
            });
            menu.Items.Add(new ToolStripSeparator());
            // 这里只收桌宠，不退出帧藏（以前写成「退出帧藏」，用户明确否掉：他要的是桌宠不出现在桌面）
            menu.Items.Add("隐藏桌宠（不出现在桌面）", null, delegate { HidePet(); });
            menu.Show(Cursor.Position);
        }
    }
}

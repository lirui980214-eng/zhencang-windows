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
    /// 空闲时自己在整块虚拟桌面里溜达、站着呼吸；点它才把帧藏的主窗口和助手面板叫出来。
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

        private const int WinW = 224;
        private const int WinH = 300;
        private const int DrawH = 252;      // 立绘在窗口里的实际高度
        private const int FootPad = 16;     // 脚下留的余量，脚底不顶着窗口边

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

        private readonly string _dir;
        private readonly Action _onOpen;
        private readonly Action _onQuit;
        private readonly Action<string> _log;
        private readonly Dictionary<string, Image> _sprites = new Dictionary<string, Image>();
        private readonly Timer _frame = new Timer();
        private readonly Random _rand = new Random();
        private readonly System.Diagnostics.Stopwatch _clock = System.Diagnostics.Stopwatch.StartNew();

        private Bitmap _canvas;
        private Graphics _g;
        private IntPtr _memDc = IntPtr.Zero;
        private IntPtr _hBmp = IntPtr.Zero;
        private IntPtr _bits = IntPtr.Zero;

        private string _emotion = "neutral";
        private int _mode;                       // 0 站着 / 1 走 / 2 干活
        private float _phase;
        private float _bobY;
        private float _tilt;
        private bool _flip;
        private bool _paused;
        private int _groundY;
        private int _targetX;
        private long _nextWanderAt;

        private Point _pressScreen;
        private Point _pressWin;
        private bool _pressed;
        private bool _dragging;
        private bool _painted;
        private bool _layeredLogged;
        private bool _frameDumped;
        private int _paintFails;

        public PetForm(string petDir, Action onOpen, Action onQuit, Action<string> log)
        {
            _dir = petDir;
            _onOpen = onOpen;
            _onQuit = onQuit;
            _log = log;

            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            TopMost = true;
            StartPosition = FormStartPosition.Manual;
            MinimumSize = Size.Empty;
            MaximumSize = Size.Empty;
            Size = new Size(WinW, WinH);
            BackColor = Color.Black;

            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            _groundY = wa.Bottom - WinH + 20;
            Location = new Point(Math.Max(wa.Left, wa.Right - WinW - 30), _groundY);
            _nextWanderAt = _clock.ElapsedMilliseconds + 4000;

            _canvas = new Bitmap(WinW, WinH, PixelFormat.Format32bppPArgb);
            _g = Graphics.FromImage(_canvas);
            _g.SmoothingMode = SmoothingMode.AntiAlias;
            _g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            _g.PixelOffsetMode = PixelOffsetMode.HighQuality;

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
        /// 丢掉之后 UpdateLayeredWindow 直接报 87（ERROR_INVALID_PARAMETER），窗口就是全透明什么都不显示。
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
                if (_hBmp != IntPtr.Zero) { DeleteObject(_hBmp); _hBmp = IntPtr.Zero; }
                if (_memDc != IntPtr.Zero) { DeleteDC(_memDc); _memDc = IntPtr.Zero; }
                foreach (Image img in _sprites.Values) { if (img != null) img.Dispose(); }
                _sprites.Clear();
            }
            base.Dispose(disposing);
        }

        /// <summary>主窗口告诉桌宠：现在是在干活（busy，配思考脸）还是闲下来了。</summary>
        public void SetPetState(string mode, string emotion)
        {
            if (!string.IsNullOrEmpty(emotion) && File.Exists(Path.Combine(_dir, emotion + ".png")))
                _emotion = emotion;
            if (mode == "busy") { _mode = 2; }
            else if (mode == "idle")
            {
                _mode = 0;
                _nextWanderAt = _clock.ElapsedMilliseconds + 3000 + _rand.Next(4000);
            }
        }

        private Image Sprite(string name)
        {
            if (string.IsNullOrEmpty(name)) name = "neutral";
            Image img;
            if (_sprites.TryGetValue(name, out img)) return img;
            string path = Path.Combine(_dir, name + ".png");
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

        private void Step()
        {
            if (!IsHandleCreated || _canvas == null) return;
            _phase += 0.055f;
            long now = _clock.ElapsedMilliseconds;

            if (_dragging)
            {
                _bobY = 0; _tilt = 0;
            }
            else if (_mode == 2)
            {
                _bobY = (float)(Math.Abs(Math.Sin(_phase * 2.1)) * 5.0);
                _tilt = 0;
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
                }
                else
                {
                    float step = Math.Min(2.1f, dist);
                    int nx = (int)Math.Round(Left + Math.Sign(dx) * step);
                    // 走到哪都保持在地面上，姿态自然
                    int ny = (int)Math.Round(Location.Y + (_groundY - Location.Y) * 0.08);
                    MoveTo(nx, ny);
                    _flip = dx < 0;
                    _bobY = (float)(Math.Abs(Math.Sin(_phase * 1.5)) * 3.0);
                    _tilt = (float)(Math.Sin(_phase * 1.5) * 3.0);
                }
            }
            else
            {
                _bobY = (float)(Math.Sin(_phase * 0.6) * 0.9);
                _tilt = 0;
                if (!_paused && now > _nextWanderAt) StartWander();
            }

            Render();
        }

        private void MoveTo(int x, int y)
        {
            SetBounds(x, y, WinW, WinH, BoundsSpecified.Location);
        }

        private void StartWander()
        {
            Rectangle vs = SystemInformation.VirtualScreen;
            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            int minX = vs.Left + 4;
            int maxX = Math.Max(minX + 1, vs.Right - WinW - 4);
            int span = 180 + _rand.Next(520);
            int dir = _rand.Next(2) == 0 ? -1 : 1;
            int want = Left + dir * span;
            if (want < minX || want > maxX) want = Left - dir * span;
            _targetX = Math.Max(minX, Math.Min(maxX, want));
            _groundY = wa.Bottom - WinH + 20;
            _mode = 1;
        }

        private void Render()
        {
            Image sp = Sprite(_emotion);
            if (sp == null) return;
            Graphics g = _g;
            g.Clear(Color.Transparent);
            float scale = (float)DrawH / sp.Height;
            float dw = sp.Width * scale, dh = DrawH;
            float cx = WinW / 2f;
            float cy = WinH - FootPad - dh / 2f + _bobY;
            g.TranslateTransform(cx, cy);
            g.RotateTransform(_tilt);
            if (_flip) g.ScaleTransform(-1, 1);
            g.DrawImage(sp, new RectangleF(-dw / 2f, -dh / 2f, dw, dh));
            g.ResetTransform();
            if (_log != null && !_frameDumped)
            {
                _frameDumped = true;
                try { _canvas.Save(Path.Combine(Path.GetTempPath(), "zc_pet_frame.png"), ImageFormat.Png); }
                catch (Exception) { }
            }
            Push();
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
                NativeSize size = new NativeSize(); size.CX = WinW; size.CY = WinH;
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

        /// 自己建一块 32bpp DIB 当画布：Bitmap.GetHbitmap 交给分层窗口时 alpha 会被抹平，
        /// 表现就是窗口在那儿、还置顶，但整块全透明什么也看不见。
        private void EnsureSurface()
        {
            if (_hBmp != IntPtr.Zero) return;
            IntPtr screenDc = GetDC(IntPtr.Zero);
            _memDc = CreateCompatibleDC(screenDc);
            BitmapInfo bi = new BitmapInfo();
            bi.Header.Size = 40;
            bi.Header.Width = WinW;
            bi.Header.Height = -WinH;          // 负数 = 从上往下存，跟 Bitmap 的扫描线方向一致
            bi.Header.Planes = 1;
            bi.Header.BitCount = 32;
            bi.Header.Compression = 0;
            bi.Header.SizeImage = WinW * WinH * 4;
            _hBmp = CreateDIBSection(screenDc, ref bi, 0, out _bits, IntPtr.Zero, 0);
            SelectObject(_memDc, _hBmp);
            ReleaseDC(IntPtr.Zero, screenDc);
        }

        private void Blit()
        {
            if (_bits == IntPtr.Zero) return;
            BitmapData bd = _canvas.LockBits(new Rectangle(0, 0, WinW, WinH), ImageLockMode.ReadOnly, PixelFormat.Format32bppPArgb);
            try
            {
                for (int y = 0; y < WinH; y++)
                    RtlMoveMemory(IntPtr.Add(_bits, y * WinW * 4), IntPtr.Add(bd.Scan0, y * bd.Stride), WinW * 4);
            }
            finally { _canvas.UnlockBits(bd); }
        }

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
                _mode = 0;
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
                _mode = 0;
                _nextWanderAt = _clock.ElapsedMilliseconds + 9000;
                if (_onOpen != null) _onOpen();
            }
            else
            {
                Rectangle wa = Screen.PrimaryScreen.WorkingArea;
                _groundY = wa.Bottom - WinH + 20;
                _nextWanderAt = _clock.ElapsedMilliseconds + 7000;
            }
        }

        private void ShowMenu()
        {
            ContextMenuStrip menu = new ContextMenuStrip();
            menu.Items.Add("打开帧藏助手", null, delegate
            {
                _mode = 0;
                _nextWanderAt = _clock.ElapsedMilliseconds + 9000;
                if (_onOpen != null) _onOpen();
            });
            menu.Items.Add(_paused ? "继续溜达" : "让它歇会儿", null, delegate
            {
                _paused = !_paused;
                if (!_paused) _nextWanderAt = _clock.ElapsedMilliseconds + 2000;
            });
            menu.Items.Add("站回右下角", null, delegate
            {
                Rectangle wa = Screen.PrimaryScreen.WorkingArea;
                _groundY = wa.Bottom - WinH + 20;
                _mode = 0;
                MoveTo(Math.Max(wa.Left, wa.Right - WinW - 30), _groundY);
                _nextWanderAt = _clock.ElapsedMilliseconds + 6000;
            });
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("退出帧藏", null, delegate { if (_onQuit != null) _onQuit(); });
            menu.Show(Cursor.Position);
        }
    }
}

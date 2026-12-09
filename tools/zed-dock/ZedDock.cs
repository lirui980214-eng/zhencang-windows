// 把 ZedSecure 自己的窗口贴进库里右侧那条面板（它是个 Java/Compose 桌面程序，
// 没法用 WebView2 嵌，只能按屏幕坐标摆过去）。编译：
//   csc /target:winexe /out:ZedDock.exe ZedDock.cs
// 用法：
//   ZedDock.exe SHOW x y w h    贴到指定位置（会顺手把归属窗口设成浏览器窗口）
//   ZedDock.exe HIDE            收起来（进程不退出，代理继续跑）
//   ZedDock.exe STATUS          输出 "OK 是否可见 左 上 宽 高"
using System;
using System.Text;
using System.Diagnostics;
using System.Runtime.InteropServices;

static class Program
{
    delegate bool EnumProc(IntPtr h, IntPtr l);

    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc cb, IntPtr l);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint f);
    [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr h, int cmd);
    [DllImport("user32.dll")] static extern IntPtr WindowFromPoint(POINT p);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr h, uint f);
    [DllImport("user32.dll")] static extern int SetWindowLong(IntPtr h, int i, int v);
    [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr h, int i);
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();

    [StructLayout(LayoutKind.Sequential)] struct RECT { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)] struct POINT { public int X, Y; }

    static uint[] _pids = new uint[0];
    static IntPtr _normal = IntPtr.Zero, _any = IntPtr.Zero;
    static long _normalArea = 0, _anyArea = 0;

    static bool IsZed(uint pid)
    {
        for (int i = 0; i < _pids.Length; i++) if (_pids[i] == pid) return true;
        return false;
    }

    static bool OnEnum(IntPtr h, IntPtr l)
    {
        uint pid;
        GetWindowThreadProcessId(h, out pid);
        if (!IsZed(pid)) return true;
        StringBuilder c = new StringBuilder(128);
        GetClassName(h, c, 128);
        string cls = c.ToString();
        StringBuilder t = new StringBuilder(256);
        GetWindowText(h, t, 256);
        string tt = t.ToString();
        // 默认仍只认 ZedSecure 的 Compose 主窗口；通用模式按 PID/路径限定后，
        // 接受有标题的顶层窗口（Flutter 的类名和标题可由应用自己决定），再按面积选主窗口。
        bool generic = !string.IsNullOrEmpty(Environment.GetEnvironmentVariable("ZC_DOCK_EXE"));
        bool main = generic
            ? (tt.Length > 0 || cls.IndexOf("Flutter", StringComparison.OrdinalIgnoreCase) >= 0)
            : (cls == "SunAwtFrame" || tt.IndexOf("Zed", StringComparison.OrdinalIgnoreCase) >= 0);
        if (!main) return true;
        RECT r;
        if (!GetWindowRect(h, out r)) return true;
        long area = (long)(r.Right - r.Left) * (r.Bottom - r.Top);
        // 最小化时窗口被塞到 -32000，面积很小；正常显示时的才是首选
        if (IsWindowVisible(h) && !IsIconic(h) && area > _normalArea) { _normalArea = area; _normal = h; }
        if (area > _anyArea) { _anyArea = area; _any = h; }
        return true;
    }

    // 找「完整包住这块区域」的浏览器窗口当归属窗口：这样它只压在浏览器上面，
    // 点资源管理器之类的其它程序会自动退到后面去
    static int ResolveOwner(int x, int y, int w, int h)
    {
        int[] xs = { x + w / 2, x + w / 2, x + w / 2, x - 8, x + w + 8, x + 8 };
        int[] ys = { y + h / 2, y - 8, y + h + 8, y + h / 2, y + h / 2, y + 8 };
        for (int i = 0; i < xs.Length; i++)
        {
            POINT p = new POINT();
            p.X = xs[i];
            p.Y = ys[i];
            IntPtr under = WindowFromPoint(p);
            if (under == IntPtr.Zero) continue;
            IntPtr root = GetAncestor(under, 2);
            if (root == IntPtr.Zero) continue;
            StringBuilder sb = new StringBuilder(128);
            GetClassName(root, sb, 128);
            string cls = sb.ToString();
            // 原生客户端主窗是 WinForms（WindowsForms10.Window.*）；浏览器是 Chrome/Mozilla。
            // 两类都认作归属窗口，否则贴片挂不上主窗、会游离在桌面上。
            bool hostCls = cls.StartsWith("Chrome_WidgetWin") || cls.StartsWith("MozillaWindowClass")
                || cls.StartsWith("WindowsForms10.Window");
            if (!hostCls) continue;
            uint pid;
            GetWindowThreadProcessId(root, out pid);
            if (IsZed(pid)) continue;
            RECT rr;
            if (!GetWindowRect(root, out rr)) continue;
            if (rr.Left <= x + 40 && rr.Top <= y + 40 && rr.Right >= x + w - 40 && rr.Bottom >= y + h - 40)
                return root.ToInt32();
        }
        // 几何位置对不上时退一步看前台窗口：正常贴片时前台就是浏览器
        IntPtr fg = GetForegroundWindow();
        if (fg != IntPtr.Zero)
        {
            StringBuilder fb = new StringBuilder(128);
            GetClassName(fg, fb, 128);
            string fcls = fb.ToString();
            bool fhost = fcls.StartsWith("Chrome_WidgetWin") || fcls.StartsWith("MozillaWindowClass")
                || fcls.StartsWith("WindowsForms10.Window");
            if (fhost)
            {
                uint fpid;
                GetWindowThreadProcessId(fg, out fpid);
                if (!IsZed(fpid) && fpid != (uint)Process.GetCurrentProcess().Id) return fg.ToInt32();
            }
        }
        return 0;
    }

    // 找 ZedSecure 的主窗口；wait=true 时最多等 24 秒（首次启动 Java 程序很慢，
    // 窗口要过一会儿才出来，等不到就贴不上去，只能干看着它自己弹个大窗）
    static IntPtr FindWindow(bool wait)
    {
        int wantedPid;
        string wantedPath = Environment.GetEnvironmentVariable("ZC_DOCK_EXE");
        if (string.IsNullOrEmpty(wantedPath)) wantedPath = Environment.GetEnvironmentVariable("ZC_ZED_EXE");
        string wantedPidText = Environment.GetEnvironmentVariable("ZC_DOCK_PID");
        if (string.IsNullOrEmpty(wantedPidText)) wantedPidText = Environment.GetEnvironmentVariable("ZC_ZED_PID");
        bool hasWanted = int.TryParse(wantedPidText, out wantedPid) && wantedPid > 0;
        if (string.IsNullOrEmpty(wantedPath) && hasWanted)
        {
            try { wantedPath = Process.GetProcessById(wantedPid).MainModule.FileName; }
            catch (Exception) { }
        }
        int tries = wait ? 80 : 1;
        for (int k = 0; k < tries; k++)
        {
            Process[] ps;
            if (!string.IsNullOrEmpty(wantedPath))
            {
                bool strictPid = !string.IsNullOrEmpty(Environment.GetEnvironmentVariable("ZC_DOCK_EXE"));
                System.Collections.Generic.List<Process> matches = new System.Collections.Generic.List<Process>();
                foreach (Process candidate in Process.GetProcessesByName(System.IO.Path.GetFileNameWithoutExtension(wantedPath)))
                {
                    try
                    {
                        // 动漫等通用宿主必须严格匹配本次 PID；ZedSecure 启动器会派生同路径的界面子进程。
                        if (string.Equals(candidate.MainModule.FileName, wantedPath, StringComparison.OrdinalIgnoreCase) &&
                        (!hasWanted || !strictPid || candidate.Id == wantedPid)) matches.Add(candidate);
                    }
                    catch (Exception) { }
                }
                ps = matches.ToArray();
            }
            else if (hasWanted)
            {
                try { ps = new Process[] { Process.GetProcessById(wantedPid) }; }
                catch (Exception) { ps = new Process[0]; }
            }
            else ps = Process.GetProcessesByName(!string.IsNullOrEmpty(wantedPath)
                ? System.IO.Path.GetFileNameWithoutExtension(wantedPath) : "ZedSecure");
            _pids = new uint[ps.Length];
            for (int i = 0; i < ps.Length; i++) _pids[i] = (uint)ps[i].Id;
            if (_pids.Length > 0)
            {
                _normal = IntPtr.Zero; _any = IntPtr.Zero;
                _normalArea = 0; _anyArea = 0;
                EnumWindows(OnEnum, IntPtr.Zero);
                IntPtr found = _normal != IntPtr.Zero ? _normal : _any;
                if (found != IntPtr.Zero) return found;
            }
            if (!wait) break;
            System.Threading.Thread.Sleep(300);
        }
        return IntPtr.Zero;
    }

    // 按 PID 把该进程下所有可见主窗口都藏起来（启动器派生多个界面子进程时，避免漏窗）
    static int HideAll()
    {
        if (_pids.Length == 0) { Console.WriteLine("NORUN"); return 2; }
        int hidden = 0;
        foreach (uint pid in _pids)
        {
            IntPtr[] wins = WindowsOfPid(pid);
            foreach (IntPtr w in wins)
            {
                ShowWindow(w, 0);
                hidden++;
            }
        }
        Console.WriteLine("OK all " + hidden);
        return 0;
    }

    static IntPtr[] WindowsOfPid(uint pid)
    {
        System.Collections.Generic.List<IntPtr> list = new System.Collections.Generic.List<IntPtr>();
        EnumWindows(delegate(IntPtr h, IntPtr l)
        {
            uint wpid;
            GetWindowThreadProcessId(h, out wpid);
            if (wpid == pid && IsWindowVisible(h))
            {
                StringBuilder c = new StringBuilder(128);
                GetClassName(h, c, 128);
                StringBuilder t = new StringBuilder(256);
                GetWindowText(h, t, 256);
                // 只收带标题或主窗口类名的，跳过 TRAY/IME/工具条这类辅助窗
                if (t.Length > 0 || c.ToString().IndexOf("Flutter", StringComparison.OrdinalIgnoreCase) >= 0
                    || c.ToString() == "SunAwtFrame")
                    list.Add(h);
            }
            return true;
        }, IntPtr.Zero);
        return list.ToArray();
    }

    static int Main(string[] args)
    {
        try { SetProcessDPIAware(); } catch (Exception) { }
        string cmd = args.Length > 0 ? args[0].ToUpperInvariant() : "STATUS";
        bool isShow = cmd == "SHOW" && args.Length >= 5;

        if (cmd == "HIDEALL")
        {
            FindWindow(false);
            return HideAll();
        }

        IntPtr h = FindWindow(isShow);
        if (h == IntPtr.Zero)
        {
            bool running = _pids.Length > 0;
            Console.WriteLine(running ? "NOWIN" : "NORUN");
            return running ? 3 : 2;
        }

        if (cmd == "SHOW" && args.Length >= 5)
        {
            int x = int.Parse(args[1]);
            int y = int.Parse(args[2]);
            int w = int.Parse(args[3]);
            int hh = int.Parse(args[4]);
            int owner = args.Length >= 6 ? int.Parse(args[5]) : 0;
            if (owner <= 0) owner = ResolveOwner(x, y, w, hh);
            if (owner > 0) { try { SetWindowLong(h, -8, owner); } catch (Exception) { } }
            // 贴进板块的窗口不该在任务栏/Alt+Tab 里单独占一格：
            // 加 WS_EX_TOOLWINDOW，去掉 WS_EX_APPWINDOW；改完隐藏再显示，任务栏才会立刻刷新。
            int exs = GetWindowLong(h, -20);
            int exsNew = (exs | 0x00000080) & ~0x00040000;
            if (exsNew != exs)
            {
                SetWindowLong(h, -20, exsNew);
                ShowWindow(h, 0);
            }
            // 贴片绝不全局置顶：先显式清掉可能残留的置顶标记（HWND_TOP 本身清不掉它），
            // 否则资源管理器点了多少次都被压在下面
            SetWindowPos(h, new IntPtr(-2), 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0010);
            // 去掉标题栏、边框和最大化按钮：在面板里看起来才是「嵌进去」，
            // 而不是又开了一个普通窗口，也不会被点成满屏
            int style = GetWindowLong(h, -16);
            int slim = style & ~(0x00C00000 | 0x00040000 | 0x00080000 | 0x00020000 | 0x00010000);
            if (slim != style) SetWindowLong(h, -16, slim);
            // 不抢焦点地显示出来；有些程序收到尺寸变更会自己回弹，
            // 多贴几次直到真的到位（两轮还不对，说明它是最大化状态，先还原）
            ShowWindow(h, 4);                                  // SW_SHOWNOACTIVATE
            for (int i = 0; i < 8; i++)
            {
                // 每轮都复查样式：Flutter / Compose 的窗口管理器会把标题栏加回来，
                // 回弹了就再剥一次，避免贴片又变成带边框的独立窗口
                int cur = GetWindowLong(h, -16);
                int slimCur = cur & ~(0x00C00000 | 0x00040000 | 0x00080000 | 0x00020000 | 0x00010000);
                if (slimCur != cur) SetWindowLong(h, -16, slimCur);
                int exCur = GetWindowLong(h, -20);
                int exWant = (exCur | 0x00000080) & ~0x00040000;
                if (exWant != exCur) SetWindowLong(h, -20, exWant);
                // SHOWWINDOW|NOACTIVATE|NOOWNERZORDER|FRAMECHANGED
                SetWindowPos(h, IntPtr.Zero, x, y, w, hh, 0x40 | 0x10 | 0x200 | 0x20);
                System.Threading.Thread.Sleep(70);
                RECT now;
                GetWindowRect(h, out now);
                if (Math.Abs((now.Right - now.Left) - w) <= 30 && Math.Abs((now.Bottom - now.Top) - hh) <= 30)
                    break;
                if (i == 1) ShowWindow(h, 9);                  // SW_RESTORE：最大化的先还原
            }
            Console.WriteLine("OK " + h.ToInt32());
            return 0;
        }

        // FLOAT：从「贴进板块」变成桌面弹窗 —— 脱离归属、把标题栏和边框还给应用，
        // 挪到指定位置，用户能拖着走
        if (cmd == "FLOAT" && args.Length >= 5)
        {
            int fx = int.Parse(args[1]);
            int fy = int.Parse(args[2]);
            int fw = int.Parse(args[3]);
            int fh = int.Parse(args[4]);
            try { SetWindowLong(h, -8, 0); } catch (Exception) { }
            // 不把系统标题栏加回来：Flutter 把整窗都当客户区，加了边框反而没有可视标题栏、
            // 应用自己的拖动条也会失效（实测拖不动）。保持无边框，它自带的顶栏照样能拖。
            ShowWindow(h, 9);                                   // SW_RESTORE
            SetWindowPos(h, IntPtr.Zero, fx, fy, fw, fh, 0x40 | 0x20);   // SHOWWINDOW|FRAMECHANGED
            try { SetForegroundWindow(h); } catch (Exception) { }
            Console.WriteLine("OK " + h.ToInt32());
            return 0;
        }

        if (cmd == "HIDE")
        {
            ShowWindow(h, 0);
            Console.WriteLine("OK " + h.ToInt32());
            return 0;
        }

        RECT r;
        GetWindowRect(h, out r);
        Console.WriteLine("OK " + (IsWindowVisible(h) ? 1 : 0) + " " +
                          r.Left + " " + r.Top + " " + (r.Right - r.Left) + " " + (r.Bottom - r.Top));
        return 0;
    }
}

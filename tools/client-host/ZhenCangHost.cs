using System;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace ZhenCangHost
{
    internal static class Native
    {
        [DllImport("user32.dll")] private static extern bool SetProcessDpiAwarenessContext(IntPtr value);
        [DllImport("user32.dll")] private static extern bool ShowWindowAsync(IntPtr hWnd, int command);
        [DllImport("user32.dll")] private static extern bool SetForegroundWindow(IntPtr hWnd);

        public struct Rect { public int Left, Top, Right, Bottom; }
        [DllImport("user32.dll")] private static extern bool GetWindowRect(IntPtr hWnd, out Rect rect);
        [DllImport("user32.dll")] private static extern bool SetWindowPos(IntPtr hWnd, IntPtr after,
            int x, int y, int cx, int cy, uint flags);
        [DllImport("user32.dll")] private static extern IntPtr GetParent(IntPtr hWnd);
        [DllImport("user32.dll")] private static extern bool ScreenToClient(IntPtr hWnd, ref Pt32 point);
        [StructLayout(LayoutKind.Sequential)]
        public struct Pt32 { public int X; public int Y; }
        private const uint SWP_NOZORDER = 0x0004;
        private const uint SWP_NOACTIVATE = 0x0010;

        /// 把窗口钉到指定屏幕矩形；只有位置/尺寸和期望值不一样才动手，避免每帧都挪。
        public static bool PinWindow(IntPtr hWnd, Rectangle want)
        {
            if (hWnd == IntPtr.Zero) return false;
            Rect now;
            if (!GetWindowRect(hWnd, out now)) return false;
            if (Math.Abs(now.Left - want.X) <= 2 && Math.Abs(now.Top - want.Y) <= 2 &&
                Math.Abs(now.Right - (want.X + want.Width)) <= 2 &&
                Math.Abs(now.Bottom - (want.Y + want.Height)) <= 2)
                return false;
            // SetWindowPos 对「子窗口」用的是父窗口客户区坐标，不是屏幕坐标。
            // 以前把 want（屏幕坐标）直接喂进去，等于把这个内核子窗又往右下推了窗体
            // 自身的屏幕位置那么远 —— 表现就是整块页面缩在窗口右下角、左上露出大片窗体
            // 底色、右边下边被窗口边缘裁掉。这里先换算成父客户区坐标再摆。
            IntPtr parent = GetParent(hWnd);
            Pt32 tl; tl.X = want.X; tl.Y = want.Y;
            Pt32 br; br.X = want.X + want.Width; br.Y = want.Y + want.Height;
            if (parent != IntPtr.Zero)
            {
                ScreenToClient(parent, ref tl);
                ScreenToClient(parent, ref br);
            }
            return SetWindowPos(hWnd, IntPtr.Zero, tl.X, tl.Y, br.X - tl.X, br.Y - tl.Y,
                                SWP_NOZORDER | SWP_NOACTIVATE);
        }
        [DllImport("shell32.dll")] private static extern int SetCurrentProcessExplicitAppUserModelID(string appId);

        public static void AppIdentity()
        {
            try { SetCurrentProcessExplicitAppUserModelID("ZhenCang.Client"); }
            catch (Exception) { }
        }
        public static void DpiAware()
        {
            try { SetProcessDpiAwarenessContext(new IntPtr(-4)); }
            catch (Exception) { }
        }
        // ---- 标题栏配色（Win11 DWM）。Win10/旧版不支持时静默失败，保持系统默认 ----
        [DllImport("dwmapi.dll")] private static extern int DwmSetWindowAttribute(
            IntPtr hwnd, int attribute, ref int value, int size);
        private const int DWMWA_USE_IMMERSIVE_DARK_MODE = 20;
        private const int DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19;
        private const int DWMWA_CAPTION_COLOR = 35;
        private const int DWMWA_TEXT_COLOR = 36;

        private static int ColorRef(Color c) { return c.R | (c.G << 8) | (c.B << 16); }

        public static void DarkCaption(IntPtr hwnd, Color caption, Color text)
        {
            if (hwnd == IntPtr.Zero) return;
            try
            {
                int on = 1;
                if (DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ref on, 4) != 0)
                    DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE_OLD, ref on, 4);
                int cap = ColorRef(caption);
                DwmSetWindowAttribute(hwnd, DWMWA_CAPTION_COLOR, ref cap, 4);
                int txt = ColorRef(text);
                DwmSetWindowAttribute(hwnd, DWMWA_TEXT_COLOR, ref txt, 4);
            }
            catch (Exception) { }
        }

        public static void FocusExisting()
        {
            foreach (Process process in Process.GetProcessesByName("ZhenCang"))
            {
                try
                {
                    if (process.Id == Process.GetCurrentProcess().Id || process.MainWindowHandle == IntPtr.Zero) continue;
                    ShowWindowAsync(process.MainWindowHandle, 9);
                    SetForegroundWindow(process.MainWindowHandle);
                    return;
                }
                catch (Exception) { }
            }
        }
    }

    [ComVisible(true)]
    [ClassInterface(ClassInterfaceType.AutoDual)]
    public sealed class HostBridge
    {
        private readonly MainForm _form;
        public HostBridge(MainForm form) { _form = form; }
        // 网页那边的 ✦ 浮球：打开 / 收起原生助手面板窗（网页层永远压不过影视浮窗，只能走原生）
        public void AgentWindow(bool on)
        {
            if (_form.InvokeRequired) { _form.BeginInvoke(new Action<bool>(AgentWindow), on); return; }
            _form.OpenAgentWindow(on);
        }
        // 网页那边的「显示 / 隐藏桌宠」：只动桌面那个小人，不退出程序
        public void PetVisible(bool on)
        {
            if (_form.InvokeRequired) { _form.BeginInvoke(new Action<bool>(PetVisible), on); return; }
            _form.SetPetVisible(on);
        }
        public string MapRect(double x, double y, double w, double h)
        {
            if (_form.InvokeRequired)
                return (string)_form.Invoke(new Func<double, double, double, double, string>(MapRect), x, y, w, h);
            return _form.MapRectJson(x, y, w, h);
        }
        public string PickFolder(string current)
        {
            if (_form.InvokeRequired)
                return (string)_form.Invoke(new Func<string, string>(PickFolder), current);
            using (FolderBrowserDialog dialog = new FolderBrowserDialog())
            {
                dialog.Description = "选择素材储存目录";
                dialog.ShowNewFolderButton = true;
                if (!string.IsNullOrWhiteSpace(current) && Directory.Exists(current)) dialog.SelectedPath = current;
                return dialog.ShowDialog(_form) == DialogResult.OK ? dialog.SelectedPath : "";
            }
        }
        public string PickFiles(string filter)        {
            if (_form.InvokeRequired)
                return (string)_form.Invoke(new Func<string, string>(PickFiles), filter);
            using (OpenFileDialog dialog = new OpenFileDialog())
            {
                dialog.Title = "选择要移入素材库的文件";
                dialog.Multiselect = true;
                dialog.CheckFileExists = true;
                dialog.RestoreDirectory = true;
                dialog.Filter = string.IsNullOrWhiteSpace(filter) ? "所有文件|*.*" : filter;
                return dialog.ShowDialog(_form) == DialogResult.OK ? string.Join("\n", dialog.FileNames) : "";
            }
        }
        // 前端把登录后的目标站点画好了 → 可以撤遮罩了。前端不一定会调（浏览器版没有这个对象），
        // 所以外壳那边还留着 18 秒兜底计时器。
        public void AppReady()
        {
            if (_form.InvokeRequired) { _form.BeginInvoke(new Action(AppReady)); return; }
            _form.PageReady();
        }
        // 助手的对话状态同步给桌面桌宠：干活时踏步 + 思考脸，答完回到站立
        public void PetState(string mode, string emotion, string act)
        {
            if (_form.InvokeRequired) { _form.BeginInvoke(new Action<string, string, string>(PetState), mode, emotion, act); return; }
            _form.PetStateFromPage(mode, emotion, act);
        }
        // 助手面板展开 / 收起时，桌宠跟着趴到面板顶沿、或者放回桌面
        public void PetAnchor(double x, double y, double w)
        {
            if (_form.InvokeRequired) { _form.BeginInvoke(new Action<double, double, double>(PetAnchor), x, y, w); return; }
            _form.PetAnchorFromPage((int)Math.Round(x), (int)Math.Round(y), (int)Math.Round(w));
        }
        public void PetFree()
        {
            if (_form.InvokeRequired) { _form.BeginInvoke(new Action(PetFree)); return; }
            _form.PetFreeFromPage();
        }
        // 换了桌宠形象，让宿主把旧图丢掉重读
        public void PetReload()
        {
            if (_form.InvokeRequired) { _form.BeginInvoke(new Action(PetReload)); return; }
            _form.PetReloadFromPage();
        }
    }

    public sealed class MainForm : Form
    {
        // 注入到每个文档的 B站 适配脚本（脚本内部自己判 host，别的站点直接 return）
        private const string BiliInPageScript = @"
(function () {
  try {
    var h = location.hostname || '';
    if (!/(^|\.)bilibili\.com$/.test(h) && !/(^|\.)b23\.tv$/.test(h)) return;
    if (window.__ZC_BILI__) return;
    window.__ZC_BILI__ = true;
    // 程序化的 window.open 一律吞掉。B站 视频页在播放过程中会反复调用它（打开 App、
    // 广告位、埋点、连播），以前把它改写成 location.href 等于让播放页自己不停重载 ——
    // 这就是「点播放之后一直在乱闪」的真正原因。真正要跳转的只有用户点击。
    window.open = function () { return null; };
    function strip(root) {
      if (!root || !root.querySelectorAll) return;
      var as = root.querySelectorAll('a[target]');
      for (var i = 0; i < as.length; i++) {
        var t = (as[i].getAttribute('target') || '').toLowerCase();
        if (t === '_blank') as[i].removeAttribute('target');
      }
    }
    var lastNav = 0, lastUrl = '';
    document.addEventListener('click', function (ev) {
      var n = ev.target;
      while (n && n.nodeType === 1 && n.tagName !== 'A') n = n.parentNode;
      if (!n || n.nodeType !== 1 || n.tagName !== 'A') return;
      var href = n.getAttribute('href') || '';
      if (!href || href === '#' || href.indexOf('javascript:') === 0) return;
      var t = (n.getAttribute('target') || '').toLowerCase();
      var abs = n.href || href;
      // 一次点击只走一次：B站 的卡片外面还套着播放/悬浮层，冒泡会上来好几次，
      // 不去重就会连着重载两三回，看着就是闪。
      var now = Date.now();
      if (abs === lastUrl && now - lastNav < 1500) { ev.preventDefault(); return; }
      lastNav = now; lastUrl = abs;
      if (t === '_blank') {
        ev.preventDefault(); ev.stopPropagation();
        location.href = abs;
      }
    }, true);
    function boot() {
      strip(document);
      try {
        new MutationObserver(function (ms) {
          for (var i = 0; i < ms.length; i++) strip(ms[i].target);
        }).observe(document.documentElement, { childList: true, subtree: true });
      } catch (e) {}
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot); else boot();
  } catch (e) {}
})();
";

        private readonly string _root;
        private readonly string _logPath;
        private readonly WebView2 _web;
        private readonly HostBridge _bridge;
        private readonly Timer _geometryTimer;
        private readonly Timer _webWatch;
        private Process _server;
        private Process _node;
        private bool _nodeStarted;
        private bool _closing;
        // 桌面桌宠：独立的分层窗口，不挂在主窗口上，主窗口最小化它也照走
        private PetForm _pet;
        private BallForm _ball;
        private CoreWebView2Environment _env;
        private AgentForm _agentWin;
        private int _port;
        private int _geometryTick;
        // 登录用的独立内核环境（主界面与登录链路共用同一个 profile，cookie 才共享）
        // 放行中的登录跳转属于哪个站点；走完落回站点主页后要把主界面切回帧藏
        private string _pendingLoginKind;
        private Timer _loginWatch;
        private int _loginTicks;
        private int _loginSettledTicks;
        // 登录期间盖在界面上的遮罩：DeepSeek 的微信回调会短暂把主窗口顶成站点页面，
        // 没有这层遮罩用户就会看到「全屏闪一下站点、再闪一下回来」。
        private Panel _loginMask;
        private Label _loginMaskText;
        // 遮罩兜底：切回帧藏的导航万一失败，6 秒后强制把 WebView2 显示回来
        private Timer _maskFallback;
        // 登录回切时遮罩不再「导航完成就撤」：改成等前端把目标站点真的画出来再撤，
        // 否则中间那几次白屏/跳转全被用户看见，就是「登录后闪得厉害」。
        private volatile bool _awaitAiReady;
        // 目标站点帧最后一次跳转的时刻：登录后站点常连跳两三次（回调 → 授权 → 主页），
        // 只看「前端说画好了」不够，得等这一帧真的安静下来再揭遮罩，否则就是那几下闪。
        private int _lastAiFrameTick;
        private int _maskSettleSince;
        private Timer _maskSettle;
        private Label _splash;
        // 登录回切时要带 ?ai=kind 直接落到对应 AI 板块；这一跳之后任何兜底导航都得带上它
        private string _autoAiKind;
        // 登录跳转还在飞的时候，CoreWebView2.Source 仍停在旧文档（app 页），
        // 直接拿它判断「已经回来了」会误判 —— 那一误判就会把登录链路掐断（用户看到的是又回到登录页）。
        private volatile bool _loginNavPending;
        private int _appNavSeq;
        private int _appSeqAtLogin;

        public MainForm()
        {
            _root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
            _logPath = Path.Combine(_root, "data_home", "logs", "client.log");
            Text = "帧藏";
            StartPosition = FormStartPosition.CenterScreen;
            Rectangle area = Screen.PrimaryScreen.WorkingArea;
            // 窗口给足宽度：扣子那套侧边栏是按 iframe 可用宽度自动收/展的，
            // 窗口窄它就收起来，用户要的是「一直展开」，所以默认开得更宽一点。
            Size = new Size(Math.Min(1780, (int)(area.Width * 0.96)), Math.Min(940, (int)(area.Height * 0.94)));
            MinimumSize = new Size(Math.Min(1180, Math.Max(900, area.Width - 120)),
                                   Math.Min(800, Math.Max(520, area.Height - 120)));
            BackColor = Color.FromArgb(11, 13, 16);
            // 标题栏跟上外套的深色，别一块白条顶在头上
            HandleCreated += delegate
            {
                Native.DarkCaption(Handle, Color.FromArgb(11, 13, 16), Color.FromArgb(226, 232, 240));
            };
            string iconPath = Path.Combine(_root, "ZhenCang.ico");
            if (File.Exists(iconPath))
            {
                try { Icon = new Icon(iconPath); } catch (Exception) { }
            }

            _web = new WebView2();
            _web.Dock = DockStyle.Fill;
            _web.DefaultBackgroundColor = BackColor;
            Controls.Add(_web);

            // 启动瞬间就有一块像样的画面：内核初始化要几秒，这段时间以前是纯白一块，
            // 看着就像「点了没反应」。这块牌子一出现就撤。
            _splash = new Label();
            _splash.Dock = DockStyle.Fill;
            _splash.TextAlign = ContentAlignment.MiddleCenter;
            _splash.BackColor = BackColor;
            _splash.ForeColor = Color.FromArgb(150, 158, 170);
            _splash.Font = new Font("Microsoft YaHei UI", 13f, FontStyle.Regular);
            _splash.Text = "帧藏 正在启动…";
            Controls.Add(_splash);
            _splash.BringToFront();

            // 登录遮罩：登录中途主窗口会被站点页面短暂顶掉，这层把它盖住，
            // 用户只看得到「正在完成登录…」，不会再看到整屏闪。
            _loginMask = new Panel();
            _loginMask.Dock = DockStyle.Fill;
            _loginMask.BackColor = Color.FromArgb(14, 16, 19);
            _loginMask.Visible = false;
            _loginMaskText = new Label();
            _loginMaskText.Dock = DockStyle.Fill;
            _loginMaskText.TextAlign = ContentAlignment.MiddleCenter;
            _loginMaskText.ForeColor = Color.FromArgb(231, 234, 238);
            _loginMaskText.Font = new Font("Microsoft YaHei UI", 15f, FontStyle.Regular);
            _loginMaskText.Text = "";
            _loginMask.Controls.Add(_loginMaskText);
            Controls.Add(_loginMask);
            _loginMask.BringToFront();

            _bridge = new HostBridge(this);
            _geometryTimer = new Timer();
            _geometryTimer.Interval = 50;
            _geometryTimer.Tick += delegate { _geometryTimer.Stop(); PublishGeometry(); };
            // WebView2 的宿主子窗口偶尔会被系统或浏览器内核挪到屏幕外（表现整窗纯黑、点哪都没反应），
            // 这里常驻一个低频巡检，位置不对就钉回客户区；位置正确时什么都不做。
            _webWatch = new Timer();
            _webWatch.Interval = 600;
            _webWatch.Tick += delegate { EnsureWebPlacement(); };
            _webWatch.Start();
            Load += OnLoad;
            Resize += OnGeometryChanged;
            Move += OnGeometryChanged;
            FormClosing += OnClosing;
        }

        private async void OnLoad(object sender, EventArgs e)
        {
            try { await InitializeClient(); }
            catch (Exception ex)
            {
                Log("fatal: " + ex);
                MessageBox.Show(this, "帧藏启动失败：" + ex.Message + "\n\n日志：" + _logPath,
                    "帧藏", MessageBoxButtons.OK, MessageBoxIcon.Error);
                Close();
            }
        }

        private async Task InitializeClient()
        {
            Directory.CreateDirectory(Path.GetDirectoryName(_logPath));
            ReapOrphanServers();
            _port = ConfiguredPort();
            Log("starting, port=" + _port);

            // 先把本地服务和多音源拉起来，让它跟 WebView2 初始化并行跑；
            // 原来是「先建浏览器再启动服务」，白白多等一两秒。
            StartServer();
            bool nodeAlive = await HttpOk("http://127.0.0.1:8868/health", 800);
            if (!nodeAlive) StartNode();
            Task<bool> serverReady = WaitReady("http://127.0.0.1:" + _port + "/health", 30, _server);

            CoreWebView2EnvironmentOptions options = new CoreWebView2EnvironmentOptions();
            // AI 板块的 DeepSeek / 椒图 用真域名（扫码、登录的 redirect_uri 与 cookie 才合法）：
            // 只在本内核里把域名指到本机网关，不动系统 hosts。
            // 走不走代理不再依赖系统代理的绕过规则（那条对内嵌页不生效，请求会被 Clash 截走），
            // 改成由本地 /zc.pac 统一裁决：网关域名直连。
            options.AdditionalBrowserArguments =
                "--autoplay-policy=no-user-gesture-required"
                // 内嵌站是跨站 iframe：Chromium 默认不发送 SameSite=Lax 的 Cookie，也不接受
                // 第三方 Cookie —— 表现就是「扫码成功 / 登录成功」却又弹回登录页。这几个特性
                // 在桌面壳里关掉，等价于早期内核行为，登录态才存得住。
                + " --disable-features=msWebOOUI,msPdfOOUI,SameSiteByDefaultCookies,"
                + "CookiesWithoutSameSiteMustBeSecure,ThirdPartyStoragePartitioning,TrackingProtection3pcd,"
                // 密码管理器/自动填充整条链路关掉：不然每次登录都弹「保存密码？」，
                // 点保存后凭据还会被自动填进搜索框。
                + "PasswordManagerEnabled,AutofillServerCommunication,PasswordLeakDetection,"
                + "AutofillEnableAccountWalletStorage,PasswordManagerOnboarding"
                + " --host-resolver-rules=\"MAP chat.deepseek.com 127.0.0.1,MAP jiaotuai.cn 127.0.0.1,"
                + "MAP www.jiaotuai.cn 127.0.0.1\""
                + " --proxy-pac-url=\"http://127.0.0.1:" + _port + "/zc.pac\""
                // QUIC 会绕开域名映射（走 UDP + 缓存里的 h3 记录），内嵌场景统一走 TCP，稳定优先。
                + " --disable-quic"
                // 只信任网关这一张叶子证书（按公钥指纹豁免），比整体忽略证书错误安全得多：
                // ServerCertificateErrorDetected 在「fetch 探活」这类子请求上并不可靠。
                + " --ignore-certificate-errors-spki-list=ulbhzw/Hok3prKayqRHf88lom2a6HbMDwbJP5UJLhA0=";
            string cdp = Environment.GetEnvironmentVariable("ZC_CDP");
            if (!string.IsNullOrEmpty(cdp)) options.AdditionalBrowserArguments += " --remote-debugging-port=" + cdp;
            string profile = Path.Combine(_root, "data_home", "client-profile");
            // profile 里已经存过的密码/表单库要清掉：只要旧记录还在，气泡就还会弹、
            // 自动填充也还会把账号糊进搜索框。浏览器还没起来，这时删不会被占用。
            try
            {
                string defDir = Path.Combine(profile, "Default");
                foreach (string f in new string[] {
                    "Login Data", "Login Data-journal",
                    "Login Data For Account", "Login Data For Account-journal",
                    "Web Data", "Web Data-journal" })
                {
                    string p = Path.Combine(defDir, f);
                    if (File.Exists(p)) File.Delete(p);
                }
            }
            catch (Exception) { }
            // 缓存回收也放在内核起来之前：起来之后就锁住目录了。
            ReapProfileCache(profile);
            // 浏览器内核的初始化也扔到后台跟服务一起跑，别再排成一条队。
            Task<CoreWebView2Environment> envTask = CoreWebView2Environment.CreateAsync(null, profile, options);
            CoreWebView2Environment environment = await envTask;
            _env = environment;
            await _web.EnsureCoreWebView2Async(environment);
            CoreWebView2 core = _web.CoreWebView2;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.AreDevToolsEnabled = false;
            core.Settings.IsPasswordAutosaveEnabled = false;   // 关掉自带「保存密码？」弹窗
            core.Settings.IsGeneralAutofillEnabled = false;     // 关掉通用自动填充：以前会把账号糊进搜索框
            core.AddHostObjectToScript("zcHost", _bridge);
            // 上面那几条域名打到的都是本机自签证书的网关：只对它们放行，别的证书错误
            // 照旧拦截，不整体降低内核的安全性。
            core.ServerCertificateErrorDetected += OnCertificateError;
            await core.AddScriptToExecuteOnDocumentCreatedAsync(
                "window.__ZC_NATIVE__=true;window.__ZC_MINIMIZED__=false;" +
                "window.__ZC_GEOMETRY_TICK__=0;window.__ZC_OWNER__=" + Handle.ToInt32() + ";");
            // B站是 iframe 内嵌的跨域站点，它的视频卡片全是 target="_blank"：点一下就走
            // window.open / 开新窗，外壳再把它塞回 iframe 时两条导航互相打断
            // （日志里就是 frame err: ConnectionAborted），用户看到的是「点了没反应 / 界面被顶掉」。
            // 只在 bilibili.com 的文档里生效：window.open 改成当前页跳转、剥掉 target="_blank"，
            // 行为就和豆包那种「整站都在框里走」一致了。
            await core.AddScriptToExecuteOnDocumentCreatedAsync(BiliInPageScript);
            core.NewWindowRequested += OnNewWindow;
            core.NavigationStarting += OnNavigationStarting;
            core.NavigationCompleted += OnMainNavigationCompleted;
            core.FrameNavigationStarting += OnFrameNavigationStarting;
            core.FrameNavigationCompleted += OnFrameNavigationCompleted;
            core.ProcessFailed += OnProcessFailed;
            core.NavigateToString(LoadingHtml("正在启动本地服务…"));

            if (!await serverReady) throw new Exception("本地服务没有就绪，请查看日志");
            core.Navigate(AppUrl());
            PublishGeometry();
            StartPet();
            // 多音源在后台继续就绪，不挡着主界面打开
            WaitSources(nodeAlive);
            Log("native window ready");
        }

        /// 当前该用哪套立绘：data_home\data\pet_pack.txt 里记着角色包 id，空就是默认那套
        private string ResolvePetDir()
        {
            string baseDir = Path.Combine(_root, "_internal", "web", "pet");
            if (!Directory.Exists(baseDir))
            {
                baseDir = Path.Combine(_root, "web", "pet");   // 源码运行时直接读仓库里的图
                if (!Directory.Exists(baseDir)) return null;
            }
            try
            {
                string f = Path.Combine(_root, "data_home", "data", "pet_pack.txt");
                if (File.Exists(f))
                {
                    string id = File.ReadAllText(f).Trim();
                    if (id.Length > 0)
                    {
                        string p = Path.Combine(baseDir, "packs", id);
                        if (Directory.Exists(p)) return p;
                    }
                }
            }
            catch (Exception ex) { Log("pet pack read: " + ex.Message); }
            return baseDir;
        }

        private void StartPet()
        {
            try
            {
                if (_pet != null) { _pet.Show(); return; }
                string dir = ResolvePetDir();
                if (dir == null) { Log("pet: 找不到立绘目录，跳过"); return; }
                _pet = new PetForm(dir, Path.Combine(_root, "data_home", "data", "pet_avatar.png"),
                                   OpenAgentPanel, delegate { Close(); }, Log, OpenPetChat);
                _pet.Show();
                _pet.BringToFront();
                Log("pet ready " + dir);
            }
            catch (Exception ex) { Log("pet fail: " + ex.Message); }
        }

        /// 助手入口球：也从网页搬到原生层。影视那些浮窗是原生窗口，网页里的球再高 z-index 也会被盖。
        private void StartBall()
        {
            try
            {
                if (_ball != null && !_ball.IsDisposed) { _ball.Show(); return; }
                _ball = new BallForm(delegate { OpenAgentWindow(true); });
                _ball.Show();
                Log("ball ready");
            }
            catch (Exception ex) { Log("ball fail: " + ex.Message); }
        }

        /// 网页（或托盘/菜单）要求显示或收起桌面桌宠：不关进程，只是窗口显隐
        public void SetPetVisible(bool on)
        {
            try
            {
                if (on) { StartPet(); if (_pet != null && !_pet.IsDisposed) { _pet.Show(); _pet.BringToFront(); } return; }
                if (_pet != null && !_pet.IsDisposed) _pet.Hide();
                Log("pet hidden");
            }
            catch (Exception ex) { Log("pet visible: " + ex.Message); }
        }

        /// 点桌宠 → 把帧藏叫出来并展开助手面板（主窗口最小化也拉回来）
        private void OpenAgentPanel()
        {
            try
            {
                if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
                Show();
                Activate();
                // 助手面板走原生置顶窗：影视/B站/抖音/红果 那些子窗口再压，也压不到它
                OpenAgentWindow(true);
            }
            catch (Exception ex) { Log("pet open: " + ex.Message); }
        }

        /// 助手面板的原生窗：和影视浮窗同一条原生层（TopMost），网页层永远压不到它
        public void OpenAgentWindow(bool on, string tab = null)
        {
            try
            {
                if (!on)
                {
                    if (_agentWin != null && !_agentWin.IsDisposed) { _agentWin.Close(); _agentWin = null; }
                    if (_web != null && _web.CoreWebView2 != null)
                        _web.CoreWebView2.ExecuteScriptAsync("window.__zcCloseAgent&&window.__zcCloseAgent()");
                    if (_ball != null && !_ball.IsDisposed) _ball.Show();
                    return;
                }
                // 回到网页层的助手面板：主窗里铺面板，浮球照旧是网页里那颗 ✦
                if (_web == null || _web.CoreWebView2 == null) { Log("agent panel: 页面还没就绪"); return; }
                string js = string.IsNullOrEmpty(tab)
                    ? "window.__zcOpenAgent&&window.__zcOpenAgent()"
                    : "window.__zcOpenAgent&&window.__zcOpenAgent('" + tab + "')";
                _web.CoreWebView2.ExecuteScriptAsync(js);
                Log("agent panel open" + (tab == null ? "" : " tab=" + tab));
            }
            catch (Exception ex) { Log("agent panel: " + ex.Message); }
        }

        /// 双击桌宠 → 直接把面板摊开在「和它聊聊」那一页
        private void OpenPetChat()
        {
            try
            {
                if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
                Show();
                Activate();
                // 桌宠双击要直接开到「和它聊聊」，同样走原生窗
                OpenAgentWindow(true, "pet");
            }
            catch (Exception ex) { Log("pet chat: " + ex.Message); }
        }

        private void SetPetState(string mode, string emotion, string act)
        {
            if (_pet == null || _pet.IsDisposed) return;
            _pet.SetPetState(mode, emotion, act);
        }
        // 给 HostBridge 用的公开入口（前端 chrome.webview.hostObjects.zcHost 调）
        public void PetStateFromPage(string mode, string emotion, string act) { SetPetState(mode, emotion, act); }

        public void PetAnchorFromPage(int x, int y, int w)
        {
            if (_pet == null || _pet.IsDisposed) return;
            _pet.SetAnchor(x, y, w);
        }

        public void PetFreeFromPage()
        {
            if (_pet == null || _pet.IsDisposed) return;
            _pet.ClearAnchor();
        }

        public void PetReloadFromPage()
        {
            if (_pet == null || _pet.IsDisposed) return;
            string dir = ResolvePetDir();
            if (!_pet.SetDir(dir)) _pet.Reload();   // 换了包就重读那套，没换就原地刷新
        }

        private async Task WaitSources(bool nodeAlive)
        {
            try
            {
                bool ok = await WaitReady("http://127.0.0.1:8868/health", 30, nodeAlive ? null : _node);
                Log("sources ready=" + ok);
                if (!ok) Log("sources 未就绪：音乐搜索可能暂时不可用");
            }
            catch (Exception ex) { Log("sources wait: " + ex.Message); }
        }

        private void StartServer()
        {
            string exe = Path.Combine(_root, "ZhenCangServer.exe");
            if (!File.Exists(exe)) throw new FileNotFoundException("缺少客户端后台程序", exe);
            ProcessStartInfo psi = HiddenProcess(exe, "", "server");
            psi.EnvironmentVariables["GALLERY_PORT"] = _port.ToString();
            psi.EnvironmentVariables["GALLERY_NO_BROWSER"] = "1";
            psi.EnvironmentVariables["GALLERY_PANEL_PORT_OFFSET"] = "20";
            _server = Launch(psi, "server");
        }

        private void StartNode()
        {
            string exe = Path.Combine(_root, "runtime", "node", "node.exe");
            string script = Path.Combine(_root, "lx-sources", "_host.js");
            if (!File.Exists(exe)) throw new FileNotFoundException("缺少内置音源运行环境", exe);
            if (!File.Exists(script)) throw new FileNotFoundException("缺少音源宿主", script);
            _node = Launch(HiddenProcess(exe, "\"" + script + "\" --port 8868", "sources", Path.GetDirectoryName(script)), "sources");
            _nodeStarted = true;
        }

        private ProcessStartInfo HiddenProcess(string exe, string args, string name, string workingDirectory = null)
        {
            return new ProcessStartInfo
            {
                FileName = exe,
                Arguments = args,
                WorkingDirectory = workingDirectory ?? _root,
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden,
                RedirectStandardOutput = true,
                RedirectStandardError = true
            };
        }

        private Process Launch(ProcessStartInfo psi, string name)
        {
            Process p = new Process();
            p.StartInfo = psi;
            p.EnableRaisingEvents = true;
            p.OutputDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) Log(name + ": " + e.Data); };
            p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) Log(name + " error: " + e.Data); };
            p.Exited += delegate { Log(name + " exited"); };
            p.Start();
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
            return p;
        }

        /// <summary>
        /// 上次被强杀（任务管理器 / 崩溃）会留下孤儿 ZhenCangServer 占着 8948，
        /// 新窗口只能落到 8949/8950；浏览器把 localStorage 按端口分仓，
        /// 用户的调音记录、界面设置就整片"消失"。启动时先把这个占位的清掉，
        /// 端口才会稳定落在 8948。只在本机只有我们一个客户端进程时才清，
        /// 不会误杀另一个正在用的实例。
        /// </summary>
        private void ReapOrphanServers()
        {
            try
            {
                if (Process.GetProcessesByName("ZhenCang").Length > 1) return;
                Process[] servers = Process.GetProcessesByName("ZhenCangServer");
                if (servers.Length == 0) return;
                foreach (Process p in servers)
                {
                    try { p.Kill(); Log("reap orphan server pid=" + p.Id); }
                    catch (Exception) { }
                }
                System.Threading.Thread.Sleep(400);
            }
            catch (Exception ex) { Log("reap: " + ex.Message); }
        }

        private static int ConfiguredPort()
        {
            int configured;
            if (int.TryParse(Environment.GetEnvironmentVariable("GALLERY_PORT"), out configured) && configured > 1024 && configured < 65535)
                return configured;
            // 优先固定端口，客户端的缓存与设置才不会因为每次换端口而丢失。
            for (int port = 8948; port <= 8968; port++)
            {
                try
                {
                    TcpListener listener = new TcpListener(IPAddress.Loopback, port);
                    listener.Start();
                    listener.Stop();
                    return port;
                }
                catch (SocketException) { }
            }
            TcpListener fallback = new TcpListener(IPAddress.Loopback, 0);
            fallback.Start();
            int free = ((IPEndPoint)fallback.LocalEndpoint).Port;
            fallback.Stop();
            return free;
        }

        private static async Task<bool> HttpOk(string url, int timeoutMs)
        {
            try
            {
                HttpWebRequest request = (HttpWebRequest)WebRequest.Create(url);
                request.Method = "GET";
                request.Timeout = timeoutMs;
                request.ReadWriteTimeout = timeoutMs;
                request.Proxy = null;
                using (HttpWebResponse response = (HttpWebResponse)await request.GetResponseAsync())
                    return (int)response.StatusCode == 200;
            }
            catch (Exception) { return false; }
        }

        private static async Task<bool> WaitReady(string url, int seconds, Process process)
        {
            DateTime deadline = DateTime.UtcNow.AddSeconds(seconds);
            while (DateTime.UtcNow < deadline)
            {
                if (process != null && process.HasExited) return false;
                if (await HttpOk(url, 1200)) return true;
                await Task.Delay(300);
            }
            return false;
        }

        private void OnCertificateError(object sender, CoreWebView2ServerCertificateErrorDetectedEventArgs e)
        {
            try
            {
                string host = new Uri(e.RequestUri).Host.ToLowerInvariant();
                if (IsGatewayHost(host))
                {
                    // 这些域名已被解析规则锁在本机回环，连的就是帧藏自己的网关
                    e.Action = CoreWebView2ServerCertificateErrorAction.AlwaysAllow;
                    Log("cert allow: " + host);
                    return;
                }
                Log("cert deny: " + host);
            }
            catch (Exception ex) { Log("cert handler: " + ex.Message); }
            e.Action = CoreWebView2ServerCertificateErrorAction.Default;
        }

        // 网关接管、用自签证书的域名。只放行这些，别的证书错误照旧拦截。
        private static readonly string[] GatewayHosts = {
            "deepseek.com", "jiaotuai.cn"
        };
        private static bool IsGatewayHost(string host)
        {
            foreach (string d in GatewayHosts)
                if (host == d || host.EndsWith("." + d, StringComparison.Ordinal)) return true;
            return false;
        }

        private void OnNewWindow(object sender, CoreWebView2NewWindowRequestedEventArgs e)
        {
            // 站点自己弹的窗口（WorkBuddy 扫码登录等）不再塞进主窗口。
            // 以前这里无条件把主窗口导航过去，登录一完成整个「帧藏」就被对方页面顶掉了。
            if (!string.IsNullOrEmpty(e.Uri) && IsSwallowHost(e.Uri))
            {
                e.Handled = true;   // DeepSeek 登录后的「跳回本站」：吞掉，界面留在帧藏里
                Log("swallow popup: " + e.Uri);
                return;
            }
            if (!string.IsNullOrEmpty(e.Uri) && IsEmbedHost(e.Uri))
            {
                e.Handled = false;   // 交给 WebView2 开独立小窗，登录态仍共享同一个 profile
                return;
            }
            // B站的点视频/播放走的是 window.open：以前落到下面那句 Navigate，
            // 等于把整个「帧藏」顶成 B站视频页（用户反馈的「点播放就占据整个界面」）。
            // 改成把这一跳塞回 B站 那个 iframe 里，界面框架原样留着。
            if (!string.IsNullOrEmpty(e.Uri) && IsBiliHost(e.Uri))
            {
                e.Handled = true;
                Log("bili popup -> iframe: " + Short(e.Uri));
                string u = e.Uri.Replace("\\", "\\\\").Replace("'", "\\'");
                try
                {
                    _web.CoreWebView2.ExecuteScriptAsync(
                        "(function(){var u='" + u + "';" +
                        "var c=document.querySelector('#filmSubTabs .chip[data-film=\"bili\"]');if(c)c.click();" +
                        "var f=document.getElementById('filmFrame-bili');" +
                        "if(f){f.src=u;}else{location.href=u;}})()");
                }
                catch (Exception) { }
                return;
            }
            e.Handled = true;
            if (!string.IsNullOrEmpty(e.Uri) && (e.Uri.StartsWith("http://") || e.Uri.StartsWith("https://")))
                _web.CoreWebView2.Navigate(e.Uri);
        }

        // 豆包 / 扣子 / WorkBuddy / 椒图AI 这些内嵌站：登录后有的会把顶层窗口整体跳走，
        // 一跳整个主界面就没了。这里把它们发起的顶层跳转拦下来，界面留在帧藏里。
        private static readonly string[] EmbedHosts = {
            "doubao.com", "coze.cn", "jiaotuai.cn", "deepseek.com"
        };
        // 这些站点登录后会自己 window.open 一个「本站」页面（DeepSeek 扫码成功后就干过这事），
        // 以前会落到下面 Navigate(e.Uri)，等于把整个帧藏换成对方页面。这里直接吞掉：
        // 登录态已经在 iframe 里拿到了，不需要再开窗。
        private static readonly string[] SwallowPopupHosts = {
            "deepseek.com"
        };
        private static bool IsSwallowHost(string uri)
        {
            Uri u;
            if (!Uri.TryCreate(uri, UriKind.Absolute, out u)) return false;
            string host = u.Host.ToLowerInvariant();
            foreach (string d in SwallowPopupHosts)
                if (host == d || host.EndsWith("." + d, StringComparison.Ordinal)) return true;
            return false;
        }
        private static bool IsEmbedHost(string uri)
        {
            Uri u;
            if (!Uri.TryCreate(uri, UriKind.Absolute, out u)) return false;
            string host = u.Host.ToLowerInvariant();
            foreach (string d in EmbedHosts)
                if (host == d || host.EndsWith("." + d, StringComparison.Ordinal)) return true;
            return false;
        }
        // 影视板块里内嵌的是 B站 官网：它点视频是 window.open，得塞回 iframe 而不是顶掉主界面
        private static bool IsBiliHost(string uri)
        {
            Uri u;
            if (!Uri.TryCreate(uri, UriKind.Absolute, out u)) return false;
            string host = u.Host.ToLowerInvariant();
            return host == "bilibili.com" || host.EndsWith(".bilibili.com", StringComparison.Ordinal)
                || host == "b23.tv" || host.EndsWith(".b23.tv", StringComparison.Ordinal);
        }
        private void OnNavigationStarting(object sender, CoreWebView2NavigationStartingEventArgs e)
        {
            if (string.IsNullOrEmpty(e.Uri)) return;
            if (IsEmbedHost(e.Uri))
            {
                // 登录回调这一跳绝对不能拦：实测拦下来时请求照样发出去了，
                // 微信的 code 是一次性的，被这半次请求吃掉之后，
                // 真正要走的那一次只能拿到 SWAP_CODE_INVALID（「微信登录请求未成功」）。
                // 所以放它走完，落回站点主页后由外壳把主界面切回帧藏。
                if (IsLoginStep(e.Uri))
                {
                    _loginNavPending = true;           // 这一跳还没落地，Source 还是旧的
                    StartLoginWatch(LoginKindFor(e.Uri));
                    Log("allow login nav (" + _pendingLoginKind + "): " + Short(e.Uri));
                    return;
                }
                e.Cancel = true;
                Log("block takeover nav: " + e.Uri);
                // 拦截后的兜底：不再把地址塞回 iframe（那同样会二次消费 code）。
                // 只把界面修一下，避免主窗口停在 loading 页。
                // 注意：登录回切那一跳带着 ?ai=，这里不能用裸地址再导航一次，
                // 否则会把「直接进 AI 板块」的参数冲掉（用户看到的就是回到素材库空页）。
                try
                {
                    string src = "";
                    try { src = _web.CoreWebView2.Source ?? ""; } catch (Exception) { }
                    if (src.IndexOf("127.0.0.1:" + _port, StringComparison.Ordinal) < 0)
                        _web.CoreWebView2.Navigate(AppUrl());
                }
                catch (Exception ex) { Log("block nav fix err: " + ex.Message); }
                return;
            }
            // 剩下的顶层跳转一律不许顶掉主界面：
            // 内嵌页里的 window.top.location / target="_top" 一旦放行，整个「帧藏」就变成对方网站，
            // 用户看到的就是「点一下播放，界面被占了」。B站 这类能嵌的站，改成塞回影视框里打开。
            string appBase = "http://127.0.0.1:" + _port + "/";
            if (e.Uri.StartsWith(appBase, StringComparison.Ordinal)) return;
            if (e.Uri.StartsWith("about:", StringComparison.OrdinalIgnoreCase)) return;
            if (e.Uri.StartsWith("data:", StringComparison.OrdinalIgnoreCase)) return;
            if (e.Uri.StartsWith("blob:", StringComparison.OrdinalIgnoreCase)) return;
            e.Cancel = true;
            Log("block frame takeover: " + Short(e.Uri));
            if (IsBiliHost(e.Uri)) OpenInFilmPane(e.Uri);
        }

        // 把「想顶掉整个窗口」的影视站地址塞回板块里的 iframe。
        // 加 1.2 秒去重：站点一次点击会连着抛好几条同样的跳转，全接就会连着重载 = 乱闪。
        private static readonly Stopwatch _clock = Stopwatch.StartNew();
        private long _filmOpenTick;
        private string _filmOpenUrl;
        private void OpenInFilmPane(string url)
        {
            try
            {
                long now = _clock.ElapsedMilliseconds;
                if (url == _filmOpenUrl && now - _filmOpenTick < 1500) return;
                _filmOpenTick = now;
                _filmOpenUrl = url;
                string js = "window.__FILM_OPEN && window.__FILM_OPEN(" +
                    JsonQuote(url) + ");";
                _web.CoreWebView2.ExecuteScriptAsync(js);
                Log("film open in pane: " + Short(url));
            }
            catch (Exception ex) { Log("film open err: " + ex.Message); }
        }

        private static string JsonQuote(string s)
        {
            StringBuilder sb = new StringBuilder("\"");
            foreach (char c in s ?? "")
            {
                switch (c)
                {
                    case '"': sb.Append("\\\""); break;
                    case '\\': sb.Append("\\\\"); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        if (c < ' ') sb.Append("\\u").Append(((int)c).ToString("x4"));
                        else sb.Append(c);
                        break;
                }
            }
            return sb.Append('"').ToString();
        }

        // 登录链路里的中间步骤：回调、授权、换 token 页。这些一步都不能拦。
        private static bool IsLoginStep(string uri)
        {
            string u = uri.ToLowerInvariant();
            if (u.Contains("error=")) return false;   // 失败回跳：别当步骤，赶紧退回帧藏
            return u.Contains("callback") || u.Contains("/oauth") || u.Contains("authorized")
                || u.Contains("code=") || u.Contains("get_token");
        }

        private static string LoginKindFor(string uri)
        {
            return "deepseek";   // 现役只有 DeepSeek 这一条扫码登录链
        }

        private static string KindLabel(string kind)
        {
            return kind == "deepseek" ? "DeepSeek" : (kind == "jiaotu" ? "椒图" : kind);
        }

        // 登录遮罩：主窗口会被站点页面（回调 → authorized → 主页）短暂顶掉，盖住它就看不到闪跳。
        // WebView2 是独立子窗口（airspace），叠在上面的 WinForms 面板挡不住它，
        // 所以这里直接把 WebView2 的 Visible 关掉再显示遮罩，恢复时反过来。
        private string AppUrl()
        {
            string u = "http://127.0.0.1:" + _port + "/";
            if (!string.IsNullOrEmpty(_autoAiKind)) u += "?ai=" + _autoAiKind;
            return u;
        }

        private void ShowLoginMask(string kind)
        {
            if (_loginMask == null) return;
            Log("mask on (" + kind + ")");
            _loginMaskText.Text = "正在完成 " + KindLabel(kind) + " 登录…\r\n\r\n请稍候，登录成功后会自动进入 " + KindLabel(kind);
            if (_web != null) _web.Visible = false;            _loginMask.Visible = true;
            _loginMask.BringToFront();
            if (_maskFallback == null)
            {
                _maskFallback = new Timer();
                _maskFallback.Interval = 9000;
                // 兜底不是「直接撤遮罩」：万一那时主窗口还停在站点页上，撤了就等于把对方网站
                // 留在界面上。先把界面拉回帧藏，再交给 settle 揭。
                _maskFallback.Tick += delegate
                {
                    _maskFallback.Stop();
                    try
                    {
                        string src = _web.CoreWebView2 != null ? (_web.CoreWebView2.Source ?? "") : "";
                        if (_web.CoreWebView2 != null && src.IndexOf("127.0.0.1:" + _port, StringComparison.Ordinal) < 0)
                        {
                            Log("mask fallback: not on app, returning");
                            _awaitAiReady = true;
                            _web.CoreWebView2.Navigate(AppUrl());
                            StartMaskSettle(2500);
                            return;
                        }
                    }
                    catch (Exception) { }
                    HideLoginMask();
                };
            }
            _maskFallback.Stop();
            _maskFallback.Start();
        }

        private void HideLoginMask()
        {
            _awaitAiReady = false;
            _autoAiKind = null;                 // 这一轮登录已经落地，参数不再往后带
            if (_maskFallback != null) _maskFallback.Stop();
            if (_loginMask == null) return;
            if (_loginMask.Visible) { _loginMask.Visible = false; Log("mask off"); }
            if (_web != null && !_web.Visible) _web.Visible = true;
        }

        // 前端把「登录后的目标站点」画好之后回调这里。但不是立刻揭：再等这一帧安静下来，
        // 期间站点自己的二次/三次跳转全被遮罩挡住 —— 用户看到的是一次到位，没有闪。
        public void PageReady()
        {
            Log("page ready -> settle");
            StartMaskSettle(600);
        }

        // delayMs：最短再等多久才允许揭遮罩。前端报「画好了」用 600ms；
        // 前端没报（旧缓存等）时用更长的一档兜底，避免遮罩一直盖着。
        private void StartMaskSettle(int delayMs)
        {
            _maskSettleSince = Environment.TickCount + delayMs - 600;
            if (_maskSettle == null)
            {
                _maskSettle = new Timer();
                _maskSettle.Interval = 120;
                _maskSettle.Tick += delegate { TickMaskSettle(); };
            }
            _maskSettle.Stop();
            _maskSettle.Start();
        }

        private void TickMaskSettle()
        {
            try
            {
                if (!_awaitAiReady) { _maskSettle.Stop(); return; }
                int now = Environment.TickCount;
                int sinceReady = unchecked(now - _maskSettleSince);
                int sinceNav = unchecked(now - _lastAiFrameTick);
                bool quiet = sinceNav < 0 || sinceNav > 900;
                if ((sinceReady > 600 && quiet) || sinceReady > 6000)
                {
                    _maskSettle.Stop();
                    Log("settle ok (" + sinceReady + "ms, quiet " + sinceNav + "ms) -> mask off");
                    HideLoginMask();
                }
            }
            catch (Exception ex)
            {
                _maskSettle.Stop();
                Log("settle err: " + ex.Message);
                HideLoginMask();
            }
        }

        // 放行的那条登录跳转落回站点主页后，说明 token 已经换完、cookie 也写进 profile 了。
        // 这时把主窗口切回帧藏，并让前端直接打开对应站点（登录态已经是好的）。
        private void OnMainNavigationCompleted(object sender, CoreWebView2NavigationCompletedEventArgs e)
        {
            try
            {
                string src = _web.CoreWebView2.Source ?? "";
                bool onApp = src.IndexOf("127.0.0.1:" + _port, StringComparison.Ordinal) >= 0;
                _loginNavPending = false;          // 这一跳已经落地，Source 现在是真的了
                if (onApp) _appNavSeq++;
                // 登录回切这一跳先别撤遮罩：等前端 zcHost.AppReady() 来撤，
                // 中间的内核启动、iframe 白屏就都被盖住了。
                // 注意：登录过程中内核会短暂报出一次「已在 app 上」（导航被 abort 时 Source 还停在旧文档），
                // 那时如果撤遮罩，遮罩会闪一下再盖上——这就是「登录后闪得厉害」的第二个来源。
                if (onApp)
                {
                    if (_splash != null && _splash.Visible) _splash.Visible = false;
                    if (_pendingLoginKind == null && !_awaitAiReady) HideLoginMask();
                    else Log("nav done on app but login pending, keep mask");
                    return;
                }
                if (!string.IsNullOrEmpty(_pendingLoginKind)) Log("nav done during login: " + Short(src));
            }
            catch (Exception) { }
        }

        // 登录期间盯着主窗口地址：一旦离开「登录步骤页」落到站点主页（或者超时还没回来），
        // 就把主界面切回帧藏。SPA 的路由切换不触发导航完成事件，只能这样盯。
        private void StartLoginWatch(string kind)
        {
            _pendingLoginKind = kind;
            _loginTicks = 0;
            _loginSettledTicks = 0;
            _lastAiFrameTick = Environment.TickCount;
            _appSeqAtLogin = _appNavSeq;
            _autoAiKind = kind;                  // 这一轮登录完成要落到的板块
            ShowLoginMask(kind);
            if (_loginWatch == null)
            {
                _loginWatch = new Timer();
                _loginWatch.Interval = 800;
                _loginWatch.Tick += delegate { TickLoginWatch(); };
            }
            _loginWatch.Stop();
            _loginWatch.Start();
        }

        private void TickLoginWatch()
        {
            try
            {
                string kind = _pendingLoginKind;
                if (string.IsNullOrEmpty(kind)) { _loginWatch.Stop(); HideLoginMask(); return; }
                if (_closing || _web.CoreWebView2 == null) { _loginWatch.Stop(); HideLoginMask(); return; }
                // 还在飞的登录跳转：Source 仍是旧文档，这一拍不作数（以前就在这里误判「已回到帧藏」，
                // 直接把登录链路掐断，用户扫完码又看到登录页）。
                if (_loginNavPending) return;
                _loginTicks++;
                string uri = _web.CoreWebView2.Source ?? "";
                bool onApp = uri.IndexOf("127.0.0.1:" + _port, StringComparison.Ordinal) >= 0;
                // 「回到帧藏」必须是登录开始之后真有一次 app 导航落地，光看地址串不算数
                if (onApp && _appNavSeq <= _appSeqAtLogin)
                {
                    Log("login watch: source says app but no app nav yet, ignore");
                    return;
                }
                if (onApp)
                {
                    _loginWatch.Stop();
                    _pendingLoginKind = null;
                    // 停在 app 上但还停在素材库：补一跳带 ?ai= 的地址，直接落到对应 AI 板块。
                    // （以前这里直接撤遮罩，用户看到的就是「登录完回到素材库空页」。）
                    if (!string.IsNullOrEmpty(_autoAiKind) &&
                        uri.IndexOf("ai=" + _autoAiKind, StringComparison.Ordinal) < 0)
                    {
                        Log("login watch: on app, jump to ai pane (" + _autoAiKind + ")");
                        _awaitAiReady = true;
                        _web.CoreWebView2.Navigate(AppUrl());
                        StartMaskSettle(2000);
                        return;
                    }
                    Log("login watch: back on app");
                    HideLoginMask();
                    return;
                }
                bool step = IsLoginStep(uri);
                bool embed = IsEmbedHost(uri);
                // 已经落到站点非登录页，稳定两拍（约 1.6 秒）就切回去；超时 20 秒也切
                if (!step && embed) _loginSettledTicks++;
                else _loginSettledTicks = 0;
                if (_loginSettledTicks >= 2 || _loginTicks > 25)
                {
                    _loginWatch.Stop();
                    _pendingLoginKind = null;
                    _loginSettledTicks = 0;
                    Log("login watch: returning (" + kind + ") from " + Short(uri));
                    _awaitAiReady = true;      // 遮罩交给前端撤（PageReady）
                    _autoAiKind = kind;        // 回切直接落到这个 AI 板块，不停在素材库
                    _web.CoreWebView2.Navigate(AppUrl());
                    // 兜底：前端万一没回调，也只在「帧安静 3.6 秒」之后才揭，不会提前闪出来
                    StartMaskSettle(3600);
                }
            }
            catch (Exception ex)
            {
                Log("login watch err: " + ex.Message);
                _loginWatch.Stop();
                HideLoginMask();
            }
        }
        // 帧内导航记录：内嵌站加载失败时，靠这几行才能看出到底是没连上网关、
        // 还是被对方站点拒绝了（WebErrorStatus）。
        private static string Short(string s)
        {
            if (string.IsNullOrEmpty(s)) return "";
            return s.Length <= 150 ? s : s.Substring(0, 150) + "…";
        }

        private void OnFrameNavigationStarting(object sender, CoreWebView2NavigationStartingEventArgs e)
        {
            try
            {
                if (string.IsNullOrEmpty(e.Uri)) return;
                string host = new Uri(e.Uri).Host.ToLowerInvariant();
                if (IsGatewayHost(host)) Log("frame nav: " + Short(e.Uri));
            }
            catch (Exception) { }
        }

        private void OnFrameNavigationCompleted(object sender, CoreWebView2NavigationCompletedEventArgs e)
        {
            try
            {
                string src = "";
                try { src = e.NavigationId >= 0 && _web.CoreWebView2 != null ? _web.CoreWebView2.Source : ""; } catch (Exception) { }
                // AI 站点的帧有动作就记一笔，遮罩要等它安静下来才揭
                if (!string.IsNullOrEmpty(_pendingLoginKind) || _awaitAiReady) _lastAiFrameTick = Environment.TickCount;
                if (e.IsSuccess) return;
                Log("frame err: " + e.WebErrorStatus + " " + Short(src));
            }
            catch (Exception) { }
        }

        private void OnProcessFailed(object sender, CoreWebView2ProcessFailedEventArgs e)
        {
            Log("webview process failed: " + e.ProcessFailedKind);
            if (!_closing) MessageBox.Show(this, "客户端页面进程异常，请重新启动帧藏。", "帧藏", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }

        /// 巡检：WebView2 的 HWND 必须正好盖住窗口客户区，偏了就钉回来。
        private void EnsureWebPlacement()
        {
            if (_closing || _web == null || !_web.IsHandleCreated) return;
            try
            {
                System.Drawing.Rectangle want = RectangleToScreen(ClientRectangle);
                if (Native.PinWindow(_web.Handle, want))
                    Log("webview 被挪走，已钉回 " + want.X + "," + want.Y + " " + want.Width + "x" + want.Height);
            }
            catch (Exception) { }
        }

        private void OnGeometryChanged(object sender, EventArgs e)
        {
            if (_closing) return;
            _geometryTimer.Stop();
            _geometryTimer.Start();
        }

        private void PublishGeometry()
        {
            if (_closing || _web.CoreWebView2 == null) return;
            // 窗口一动（放大、拖到另一个位置）就立刻核对内核子窗的位置，
            // 别等 600ms 的巡检 —— 那半秒里用户看到的就是错位+黑边。
            EnsureWebPlacement();
            _geometryTick++;
            string script = "window.__ZC_MINIMIZED__=" + (WindowState == FormWindowState.Minimized ? "true" : "false") +
                ";window.__ZC_GEOMETRY_TICK__=" + _geometryTick +
                ";window.dispatchEvent(new Event('zcgeometry'));";
            try { _web.CoreWebView2.ExecuteScriptAsync(script); } catch (Exception) { }
        }

        internal string MapRectJson(double x, double y, double w, double h)
        {
            Point origin = _web.PointToScreen(Point.Empty);
            double scale = _web.DeviceDpi / 96.0;
            int rx = origin.X + (int)Math.Round(x * scale);
            int ry = origin.Y + (int)Math.Round(y * scale);
            int rw = Math.Max(1, (int)Math.Round(w * scale));
            int rh = Math.Max(1, (int)Math.Round(h * scale));
            return string.Format(CultureInfo.InvariantCulture,
                "{{\"x\":{0},\"y\":{1},\"w\":{2},\"h\":{3}}}", rx, ry, rw, rh);
        }

        private void OnClosing(object sender, FormClosingEventArgs e)
        {
            if (_closing) return;
            _closing = true;
            if (_pet != null && !_pet.IsDisposed)
            {
                try { _pet.Close(); _pet.Dispose(); } catch (Exception) { }
                _pet = null;
            }
            if (_loginWatch != null) _loginWatch.Stop();
            HideLoginMask();
            _geometryTimer.Stop();
            _webWatch.Stop();
            ClosePanelHosts();
            StopBundledAnime();
            StopTree(_server);
            if (_nodeStarted) StopTree(_node);
            Log("closed");
        }

        private void ClosePanelHosts()
        {
            // 覆盖源码端口段与客户端偏移端口段，AI 宿主窗口关闭后不会残留进程
            foreach (int port in new int[] {
                8850, 8851, 8852, 8853, 8854, 8855, 8856, 8857, 8858, 8859, 8860, 8861,
                8870, 8871, 8872, 8873, 8874, 8875, 8876, 8877, 8878, 8879, 8880, 8881 })
            {
                try
                {
                    using (TcpClient client = new TcpClient())
                    {
                        if (!client.ConnectAsync(IPAddress.Loopback, port).Wait(180)) continue;
                        NetworkStream stream = client.GetStream();
                        byte[] data = Encoding.ASCII.GetBytes("CLOSE\n");
                        stream.Write(data, 0, data.Length);
                    }
                }
                catch (Exception) { }
            }
        }

        private void StopBundledAnime()
        {
            string expected = Path.Combine(_root, "tools", "anime-republic", "dmghg.exe");
            foreach (Process process in Process.GetProcessesByName("dmghg"))
            {
                try
                {
                    string actual = process.MainModule.FileName;
                    if (string.Equals(actual, expected, StringComparison.OrdinalIgnoreCase)) StopTree(process);
                }
                catch (Exception) { }
            }
        }

        private static void StopTree(Process process)
        {
            if (process == null) return;
            try
            {
                if (process.HasExited) return;
                ProcessStartInfo psi = new ProcessStartInfo("taskkill.exe", "/PID " + process.Id + " /T /F");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WindowStyle = ProcessWindowStyle.Hidden;
                Process killer = Process.Start(psi);
                if (killer != null) killer.WaitForExit(4000);
            }
            catch (Exception) { }
        }

        private static string LoadingHtml(string message)
        {
            return "<!doctype html><meta charset='utf-8'><style>html,body{height:100%;margin:0;background:#0b0d10;color:#ececec;font-family:'Microsoft YaHei',sans-serif}body{display:flex;align-items:center;justify-content:center}.box{text-align:center}.name{font-size:34px;letter-spacing:6px;margin-bottom:18px}.msg{font-size:13px;color:#8b94a0}</style><div class='box'><div class='name'>帧藏</div><div class='msg'>" +
                WebUtility.HtmlEncode(message) + "</div></div>";
        }

        private const long LogMaxBytes = 5L * 1024 * 1024;

        private void Log(string message)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(_logPath));
                // 单文件涨到 5MB 就切一份，留 .1/.2/.3 三份旧的：以前是永久追加，
                // 一个文件能到 13MB、14 万行，排障时光翻历史噪声就费劲。
                try
                {
                    FileInfo fi = new FileInfo(_logPath);
                    if (fi.Exists && fi.Length > LogMaxBytes) RollLog();
                }
                catch (Exception) { }
                File.AppendAllText(_logPath, DateTime.Now.ToString("MM-dd HH:mm:ss.fff ") + message + Environment.NewLine, Encoding.UTF8);
            }
            catch (Exception) { }
        }

        private void RollLog()
        {
            string p1 = _logPath + ".1", p2 = _logPath + ".2", p3 = _logPath + ".3";
            if (File.Exists(p3)) File.Delete(p3);
            if (File.Exists(p2)) File.Move(p2, p3);
            if (File.Exists(p1)) File.Move(p1, p2);
            File.Move(_logPath, p1);
        }

        private static long DirSizeOf(string dir)
        {
            long total = 0;
            try
            {
                foreach (string f in Directory.GetFiles(dir, "*", SearchOption.AllDirectories))
                {
                    try { total += new FileInfo(f).Length; }
                    catch (Exception) { }
                }
            }
            catch (Exception) { }
            return total;
        }

        // WebView2 的 Cache / Code Cache 纯属可再生数据，用一阵能涨到几百 MB
        // （实测装机后 464MB，占全部体积三分之一）。必须在 CreateAsync 之前调：
        // 内核一起来就锁住这些目录，删不掉。Local Storage / Network\Cookies / Preferences 一概不碰。
        private void ReapProfileCache(string profile)
        {
            string def = Path.Combine(profile, "EBWebView", "Default");
            if (!Directory.Exists(def)) return;
            string[] names = { "Cache", "Code Cache", "GPUCache", "DawnCache", "ShaderCache",
                               "GrShaderCache", "Crashpad", "component_crx_cache", "Subresource Filter" };
            long total = 0;
            for (int i = 0; i < names.Length; i++)
            {
                string d = Path.Combine(def, names[i]);
                if (Directory.Exists(d)) total += DirSizeOf(d);
            }
            if (total < 200L * 1024 * 1024) return;
            long freed = 0;
            for (int i = 0; i < names.Length; i++)
            {
                string d = Path.Combine(def, names[i]);
                if (!Directory.Exists(d)) continue;
                long sz = DirSizeOf(d);
                try
                {
                    Directory.Delete(d, true);
                    freed += sz;
                }
                catch (Exception) { }   // 有文件被占用就跳过，下次启动再收
            }
            Log("profile 缓存回收 " + (freed / 1048576) + " MB（清理前 " + (total / 1048576) + " MB）");
        }
    }

    /// 助手入口球：原生 56×56 小窗，TopMost，自己画（不依赖网页层，压不到）。
    internal sealed class BallForm : Form
    {
        private readonly Action _click;
        private bool _hot;

        public BallForm(Action onClick)
        {
            _click = onClick;
            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            TopMost = true;
            StartPosition = FormStartPosition.Manual;
            AutoScaleMode = AutoScaleMode.None;   // 不跟着字体/DPI 放大，否则 56 会变成 136
            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            const int S = 56;
            Bounds = new Rectangle(wa.Right - S - 12, wa.Bottom - S - 12, S, S);
            BackColor = Color.FromArgb(20, 22, 26);
            Cursor = Cursors.Hand;
            Load += delegate
            {
                Rectangle w2 = Screen.PrimaryScreen.WorkingArea;
                Bounds = new Rectangle(w2.Right - S - 12, w2.Bottom - S - 12, S, S);
            };
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
            using (var gp = new System.Drawing.Drawing2D.GraphicsPath())
            {
                gp.AddEllipse(0, 0, S, S);
                Region = new Region(gp);
            }
            MouseEnter += delegate { _hot = true; Invalidate(); };
            MouseLeave += delegate { _hot = false; Invalidate(); };
            // 用 MouseDown 而不是 MouseUp：第一下点击常常先去激活窗口，MouseUp 会丢
            MouseDown += delegate { if (_click != null) _click(); };
        }

        // 点了不抢焦点：它是桌面小挂件，激活会把正在编辑的窗口顶掉
        protected override bool ShowWithoutActivation { get { return true; } }

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams cp = base.CreateParams;
                cp.ExStyle |= 0x08000000;   // WS_EX_NOACTIVATE
                cp.ExStyle |= 0x00000080;   // WS_EX_TOOLWINDOW（不在 Alt+Tab 里）
                return cp;
            }
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
            Rectangle r = new Rectangle(1, 1, Width - 3, Height - 3);
            using (var b = new System.Drawing.Drawing2D.LinearGradientBrush(
                r, Color.FromArgb(43, 47, 54), Color.FromArgb(18, 20, 24), 55f))
                g.FillEllipse(b, r);
            using (var p = new Pen(Color.FromArgb(_hot ? 235 : 140, 216, 165, 87), 1.4f))
                g.DrawEllipse(p, r);
            // 中心四角星（自己画，避免字体缺字符变成口）
            float cx = Width / 2f, cy = Height / 2f, R = 9f, r2 = 2.4f;
            PointF[] pts = {
                new PointF(cx, cy - R), new PointF(cx + r2, cy - r2),
                new PointF(cx + R, cy), new PointF(cx + r2, cy + r2),
                new PointF(cx, cy + R), new PointF(cx - r2, cy + r2),
                new PointF(cx - R, cy), new PointF(cx - r2, cy - r2)
            };
            using (var br = new SolidBrush(Color.FromArgb(216, 165, 87)))
                g.FillPolygon(br, pts);
        }
    }

    /// 助手面板的原生窗：独立 WebView2、TopMost，影视那些子窗口再压也压不到它。
    /// 页面用 ?only=agent 打开：同一套 HTML，只留面板，主界面由 body.zca-only 藏掉。
    internal sealed class AgentForm : Form
    {
        private readonly Microsoft.Web.WebView2.WinForms.WebView2 _web;
        private readonly Action<string> _log;

        public AgentForm(CoreWebView2Environment env, string url, IntPtr owner, Action<string> log, object bridge)
        {
            _log = log;
            Text = "帧藏助手";
            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            TopMost = true;
            StartPosition = FormStartPosition.Manual;
            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            int w = 412, h = Math.Min(660, wa.Height - 80);
            Bounds = new Rectangle(wa.Right - w - 18, Math.Max(wa.Top + 30, wa.Bottom - h - 18), w, h);
            BackColor = Color.FromArgb(21, 24, 28);
            _web = new Microsoft.Web.WebView2.WinForms.WebView2();
            _web.Dock = DockStyle.Fill;
            Controls.Add(_web);
            Load += async delegate
            {
                try
                {
                    _log("agent load start");
                    await _web.EnsureCoreWebView2Async(env);
                    _log("agent web ready");
                    var c = _web.CoreWebView2;
                    c.Settings.AreDefaultContextMenusEnabled = false;
                    c.Settings.IsStatusBarEnabled = false;
                    // 面板窗也要挂 zcHost：设置页的「在桌面显示桌宠」、× 收起都靠它
                    if (bridge != null) c.AddHostObjectToScript("zcHost", bridge);
                    await c.AddScriptToExecuteOnDocumentCreatedAsync(
                        "window.__ZC_NATIVE__=true;window.__ZC_OWNER__=" + owner.ToInt32() + ";");
                    c.Navigate(url);
                }
                catch (Exception ex) { _log("agent web: " + ex.Message); }
            };
            FormClosed += delegate { _log("agent win closed"); };
        }
    }

    internal static class Program
    {
        [STAThread]
        private static void Main()
        {
            bool created;
            using (var mutex = new System.Threading.Mutex(true, @"Local\ZhenCang.Client", out created))
            {
                if (!created)
                {
                    Native.FocusExisting();
                    return;
                }
                Native.AppIdentity();
                Native.DpiAware();
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                try { Application.Run(new MainForm()); }
                catch (Exception ex) { MessageBox.Show("帧藏无法启动：" + ex.Message, "帧藏", MessageBoxButtons.OK, MessageBoxIcon.Error); }
                finally { try { mutex.ReleaseMutex(); } catch (Exception) { } }
            }
        }
    }
}

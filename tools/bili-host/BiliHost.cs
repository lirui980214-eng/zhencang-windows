// BiliHost：给「影视·B站」板块用的一块无边框 WebView2 页面。
//
// 为什么不直接用 iframe：B 站官网所有视频卡片都是 target="_blank"，iframe 里点了会被
// 浏览器静默拦截（表现为「点不动、只有预览声」），放开弹窗又会蹦新窗口。
// 这里自己开一个没有标题栏 / 没有任务栏图标 / 不抢焦点的窗口，由 AssetLib 服务把它
// 精确摆到影视板块那块舞台上，视觉上就是嵌在页面里；站点还是整个 B 站，登录、搜索、
// 弹幕、评论、收藏、追番全都能用。
//
// 控制通道：127.0.0.1:8850 的 TCP 行协议（一行一条命令，返回一行 "OK ..." / "ERR ..."）
//   PING                      -> OK
//   DOCK x y w h              -> 贴到物理像素矩形
//   HIDE                      -> 收起
//   CLOSE                     -> 退出
//   NAV <url>                 -> 当前窗口内跳转
//   BACK / FORWARD / REFRESH  -> 导航
//   STATUS                    -> OK {json}
//
// 这个窗口不许用户拖动：没有标题栏、没有边框，位置只由服务端 DOCK 决定，看起来才像嵌在页面里。
using System;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace BiliHost
{
    static class Native
    {
        [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] public static extern int GetWindowThreadProcessId(IntPtr hWnd, out int pid);
        [DllImport("user32.dll")] public static extern bool SetWindowPos(
            IntPtr hWnd, IntPtr after, int x, int y, int cx, int cy, uint flags);
        [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
        [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(POINT p);
        [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr hWnd, uint flags);
        [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr hWnd, int index);
        [DllImport("user32.dll")] public static extern int SetWindowLong(IntPtr hWnd, int index, int value);
        [DllImport("user32.dll")] public static extern IntPtr SetParent(IntPtr child, IntPtr parent);
        [DllImport("user32.dll")] public static extern bool ScreenToClient(IntPtr hWnd, ref POINT pt);
        [DllImport("user32.dll")] public static extern bool MoveWindow(IntPtr hWnd, int x, int y, int w, int h, bool repaint);
        [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int cmd);
        [DllImport("user32.dll")] public static extern bool EnableWindow(IntPtr hWnd, bool enable);
        [DllImport("user32.dll")] public static extern bool ReleaseCapture();
        [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr w, IntPtr l);
        [DllImport("user32.dll")] public static extern short GetAsyncKeyState(int vKey);
        [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT r);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(
            IntPtr hWnd, StringBuilder buf, int max);

        [StructLayout(LayoutKind.Sequential)]
        public struct POINT { public int X; public int Y; }
        [StructLayout(LayoutKind.Sequential)]
        public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
        [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
        [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr ctx);

        // 深色标题栏：和动漫那个弹窗同色，别在深色界面里露出一条白顶
        [DllImport("dwmapi.dll")] public static extern int DwmSetWindowAttribute(
            IntPtr hwnd, int attr, ref int value, int size);
        public static void DarkTitle(IntPtr h)
        {
            if (h == IntPtr.Zero) return;
            int on = 1;
            try { DwmSetWindowAttribute(h, 20, ref on, sizeof(int)); } catch (Exception) { }
            on = 1;
            try { DwmSetWindowAttribute(h, 19, ref on, sizeof(int)); } catch (Exception) { }
        }

        public static readonly IntPtr HWND_TOPMOST = new IntPtr(-1);        public static readonly IntPtr HWND_NOTOPMOST = new IntPtr(-2);
        public const uint SWP_NOSIZE = 0x0001;
        public const uint SWP_NOMOVE = 0x0002;
        public const uint SWP_NOZORDER = 0x0004;
        public const uint SWP_NOACTIVATE = 0x0010;
        public const uint SWP_NOREDRAW = 0x0008;
        public const uint SWP_FRAMECHANGED = 0x0020;
        public const uint SWP_SHOWWINDOW = 0x0040;
        public const uint SWP_NOOWNERZORDER = 0x0200;

        // 必须在任何窗口创建之前调用，否则 SetWindowPos 的坐标会被 DPI 虚拟化，
        // 和整屏截图里的物理像素对不上，贴出来就偏。
        public static void DpiAware()
        {
            try { SetProcessDpiAwarenessContext(new IntPtr(-4)); return; }
            catch (Exception) { }
            try { SetProcessDPIAware(); }
            catch (Exception) { }
        }
    }

    public class HostForm : Form
    {
        private readonly string _dataDir;
        private readonly string _home;
        private readonly string _strictHome;
        private readonly string _cookiesFile;
        private readonly string _baseTitle;
        private readonly WebView2 _web;
        private readonly System.Windows.Forms.Timer _watch;
        private readonly System.Windows.Forms.Timer _probe;
        private bool _ready;
        // WebView2 还没就绪时收到的 NAV：先记下来，等就绪后直接跳过去（否则会被首页覆盖）
        private string _pendingNav;
        private bool _docked;
        private bool _float;
        private bool _topmost;
        private int _ownerHwnd;
        // 作为子窗口挂进主窗口时的父句柄（0 = 还是普通顶层窗口）
        private IntPtr _parentHwnd = IntPtr.Zero;
        // 首次贴位先不显示：页面第一帧出来再一起显示，避免先闪一个大黑框
        private int _px, _py, _pw, _ph, _pOwner;
        // 弹窗拖动：页面顶部的拖动条按下后，这里跟着鼠标把窗口挪走
        private System.Windows.Forms.Timer _drag;
        private Point _dragStart;
        private Rectangle _dragWin;
        private volatile bool _playing;
        // 页面报上来的播放进度（0.1 秒为单位，-1 未知）/静音：判断「真在看」还是「首页静音预览」
        private volatile int _playPos10 = -1;
        private volatile bool _playMuted;
        // 页面报上来的「用户意图」：正式播放页 / 点过播放画面 / 有声放着 —— 首页静音自动预览是 false
        private volatile bool _playUser;
        private string _lastError = "";

        // 注入站点页面：只有正式播放才告诉本进程，首页/搜索页的自动预览不算。
        // __HOME_PATH__ 会被替换成该站点的首页路径
        private const string MEDIA_HOOK_JS = @"
(function(){
  if (window.__biliMediaHook) return;
  window.__biliMediaHook = 1;
  function post(s){ try { window.chrome.webview.postMessage(s); } catch(e) {} }
  function anyPlaying(){
    var v = document.querySelectorAll('video,audio');
    for (var i = 0; i < v.length; i++) {
      if (!v[i].paused && !v[i].ended) return true;   // 静音也算在播
    }
    return false;
  }
  var HOME = '__HOME_PATH__';
  var STRICT = __STRICT_HOME__;
  window.__bhUserPlay = false;
  window.__biliResetPlay = function(){ window.__bhUserPlay = false; };
  function formalPage(){
    try {
      var host = location.hostname.toLowerCase();
      var path = location.pathname || '/';
      var q = location.search || '';
      if (host.indexOf('youtube.com') >= 0)
        return path === '/watch' || path.indexOf('/shorts/') === 0 || path.indexOf('/live/') === 0;
      if (host.indexOf('bilibili.com') >= 0)
        return path.indexOf('/video/') === 0 || path.indexOf('/bangumi/play/') === 0 ||
               path.indexOf('/medialist/play/') === 0;
      if (host.indexOf('douyin.com') >= 0)
        return path.indexOf('/video/') === 0 || path.indexOf('/note/') === 0 ||
               /[?&]modal_id=/.test(q);
      return path !== HOME;
    } catch(e) { return false; }
  }
  // 在首页直接点击播放器也算主动播放；点击搜索框、翻页等普通操作不算。
  // 抖音/红果的播放器上面多半盖着一层 div，事件目标不是 video 本身，
  // 所以再按「点击点落在哪块 video 画面里」判断一次，播放画面都是一整块，认得很准。
  function hitVideoArea(e){
    try {
      var x = e.clientX, y = e.clientY;
      if (!(x > 0 && y > 0)) return false;
      var vs = document.querySelectorAll('video');
      for (var i = 0; i < vs.length && i < 12; i++) {
        var r = vs[i].getBoundingClientRect();
        if (r.width >= 240 && r.height >= 135 &&
            x >= r.left && x <= r.right && y >= r.top && y <= r.bottom) return true;
      }
    } catch(err) {}
    return false;
  }
  document.addEventListener('pointerdown', function(e){
    var t = e.target;
    if (t && t.closest && t.closest('video,audio')) { window.__bhUserPlay = true; return; }
    if (hitVideoArea(e)) window.__bhUserPlay = true;
  }, true);
  document.addEventListener('play', function(){
    if (isWatching()) post('media-play');
  }, true);
  document.addEventListener('pause', function(){
    setTimeout(function(){ if (!anyPlaying()) post('media-pause'); }, 120);
  }, true);
  // 用户意图：正式播放页 / 点过播放画面 / 有声且放了 2 秒以上。
  // 抖音、红果首页那种静音自动预览一律不算 —— 切标签时不该弹窗。
  function userIntent(){
    if (formalPage() || window.__bhUserPlay) return true;
    var m = mainMedia();
    if (m && !m.muted && !m.paused && m.currentTime > 2) return true;
    return false;
  }
  function isWatching(){
    if (!anyPlaying()) return false;
    if (!STRICT) return true;                       // 红果这类「点开就播」的站：在播就算
    return userIntent();
  }
  // 播放器是动态插入的，再补轮询；站内跳转后清掉上一页的主动播放状态。
  var lastState = false;
  var lastUrl = location.href;
  // 报给宿主的进度/静音：切标签时宿主据此判断「是在真看还是在首页浏览」
  var lastPos = -1, lastMuted = false, lastUser = false;
  function mainMedia(){
    var v = document.querySelectorAll('video,audio');
    var best = null;
    for (var i = 0; i < v.length; i++) {
      if (!v[i].paused && !v[i].ended) { best = v[i]; break; }
    }
    if (!best) return null;
    return best;
  }
  setInterval(function(){
    if (location.href !== lastUrl) {
      lastUrl = location.href;
      window.__bhUserPlay = false;
    }
    var s = isWatching();
    if (s !== lastState) { lastState = s; post(s ? 'media-play' : 'media-pause'); }
    var m = mainMedia();
    var pos = m ? Math.round(m.currentTime * 10) / 10 : -1;
    var muted = m ? !!m.muted : false;
    var user = userIntent();
    if (m && (pos !== lastPos || muted !== lastMuted || user !== lastUser)) {
      lastPos = pos; lastMuted = muted; lastUser = user;
      post('media-pos ' + pos + ' ' + (muted ? 1 : 0) + ' ' + (user ? 1 : 0));
    } else if (!m && lastPos !== -1) {
      lastPos = -1; lastUser = false; post('media-pos -1 0 0');
    }
  }, 600);
})();";

        // 弹窗（画中画）模式下在页面顶部盖一条拖动条：不用改窗口样式/尺寸，
        // 所以页面不会重排（红果不会换剧），但窗口照样能按住随意拖动。
        private const string DRAG_JS = @"
(function(){
  if (window.top !== window) return;
  if (window.__bhDragReady) return;
  window.__bhDragReady = 1;
  var bar = null;
  function ensure(){
    if (bar) return bar;
    var host = document.body || document.documentElement;
    if (!host) return null;
    bar = document.createElement('div');
    bar.style.cssText = 'position:fixed;left:0;top:0;right:0;height:28px;z-index:2147483647;cursor:move;display:none;background:linear-gradient(180deg,rgba(0,0,0,.5),rgba(0,0,0,0));';
    var tip = document.createElement('div');
    tip.textContent = '按住这里拖动窗口';
    tip.style.cssText = 'position:absolute;left:12px;top:5px;font:12px/18px ""Microsoft YaHei"",sans-serif;color:#fff;opacity:.9;pointer-events:none;';
    bar.appendChild(tip);
    bar.addEventListener('pointerdown', function(e){
      if (e.button !== 0) return;
      e.preventDefault();
      e.stopPropagation();
      try { window.chrome.webview.postMessage('DRAG'); } catch(err) {}
    }, true);
    host.appendChild(bar);
    return bar;
  }
  window.__bhSetFloat = function(on){
    var b = ensure();
    if (!b) return;
    b.style.display = on ? 'block' : 'none';
  };
})();";

        // 续播：弹窗/贴回都会改窗口尺寸，红果这类站点会重排甚至重载播放器，
        // 表现为「切一下小窗就从头开始」。这里把播放位置一直记在 sessionStorage，
        // 尺寸一变（或整页被重载）就把进度还回去，接着放。
        private const string RESUME_JS = @"
(function(){
  if (window.__bhResumeReady) return;
  window.__bhResumeReady = 1;
  var KEY = '__bhResume';
  function playingMedia(){
    var v = document.querySelectorAll('video,audio'), best = null;
    for (var i = 0; i < v.length; i++) {
      if (!v[i].paused && !v[i].ended) { best = v[i]; break; }
    }
    return best;
  }
  function save(){
    var m = playingMedia();
    if (!m || !(m.currentTime > 2)) return;
    try {
      sessionStorage.setItem(KEY, JSON.stringify({
        url: location.href, t: m.currentTime,
        src: m.currentSrc || m.src || '', muted: !!m.muted, rate: m.playbackRate || 1
      }));
    } catch(e) {}
  }
  setInterval(save, 1200);
  window.__bhResumeNow = function(){
    var raw = '';
    try { raw = sessionStorage.getItem(KEY) || ''; } catch(e) { return false; }
    if (!raw) return false;
    var s = null;
    try { s = JSON.parse(raw); } catch(e) { return false; }
    if (!s || !(s.t > 2)) return false;
    if (s.url !== location.href) return false;      // 已经换了页面：不硬跳回去
    var v = document.querySelectorAll('video,audio'), best = null;
    for (var i = 0; i < v.length; i++) {
      if (s.src && (v[i].currentSrc === s.src || v[i].src === s.src)) { best = v[i]; break; }
    }
    if (!best) {
      for (var j = 0; j < v.length; j++) { if (v[j].duration > s.t) { best = v[j]; break; } }
    }
    if (!best) return false;
    if (Math.abs(best.currentTime - s.t) < 1.2) return true;   // 本来就没被重置
    try {
      best.currentTime = s.t;
      if (typeof s.rate === 'number') best.playbackRate = s.rate;
      if (typeof s.muted === 'boolean') best.muted = s.muted;
      var p = best.play();
      if (p && p.catch) p.catch(function(){});
      return true;
    } catch(e) { return false; }
  };
  // 万一整页被重载：播放器是后面才插进来的，等它出来再续
  var tries = 0;
  var t = setInterval(function(){
    tries++;
    if (tries > 24) { clearInterval(t); return; }
    try { if (window.__bhResumeNow()) clearInterval(t); } catch(e) {}
  }, 500);
})();";

        public HostForm(string dataDir, string home, string title, string strict, string cookiesFile)
        {
            _dataDir = dataDir;
            _home = home;
            _strictHome = strict;
            _cookiesFile = cookiesFile;
            _baseTitle = string.IsNullOrEmpty(title) ? "B站" : title;
            Text = _baseTitle;
            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            StartPosition = FormStartPosition.Manual;
            AutoScaleMode = AutoScaleMode.None;
            BackColor = Color.FromArgb(16, 17, 22);
            MinimumSize = new Size(480, 320);
            Bounds = new Rectangle(40, 40, 1200, 780);
            LoadIcon();

            _web = new WebView2();
            _web.Dock = DockStyle.Fill;
            _web.DefaultBackgroundColor = Color.FromArgb(16, 17, 22);
            Controls.Add(_web);

            _watch = new System.Windows.Forms.Timer();
            _watch.Interval = 500;
            _watch.Tick += OnWatch;

            _probe = new System.Windows.Forms.Timer();
            _probe.Interval = 900;
            _probe.Tick += OnProbe;
        }

        protected override bool ShowWithoutActivation { get { return true; } }

        // 图标跟主程序一致：任务栏和弹窗标题栏都用它，不再露 C# 默认那个图标。
        // 安装目录里 {app}\ZhenCang.ico，宿主在 {app}\tools\bili-host\ 下，往上两级。
        private void LoadIcon()
        {
            try
            {
                string b = AppDomain.CurrentDomain.BaseDirectory;
                string[] cand = {
                    Path.Combine(b, "..", "..", "ZhenCang.ico"),
                    Path.Combine(b, "..", "ZhenCang.ico"),
                    Path.Combine(b, "ZhenCang.ico"),
                };
                foreach (string p in cand)
                {
                    string f = Path.GetFullPath(p);
                    if (File.Exists(f)) { Icon = new Icon(f); return; }
                }
            }
            catch (Exception) { }
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            Native.DarkTitle(Handle);
        }

        // 由 ApplicationContext 调用：先建句柄（窗口不显示），再把页面加载起来。
        public void Prepare()
        {
            IntPtr h = Handle;
            _web.CreateControl();
            InitBrowser();
            _watch.Start();
        }

        private async void InitBrowser()
        {
            try
            {
                CoreWebView2EnvironmentOptions opt = new CoreWebView2EnvironmentOptions();
                opt.AdditionalBrowserArguments =
                    "--autoplay-policy=no-user-gesture-required --disable-features=msWebOOUI,msPdfOOUI";
                string proxy = Environment.GetEnvironmentVariable("ZC_PROXY");
                if (!string.IsNullOrWhiteSpace(proxy))
                    opt.AdditionalBrowserArguments += " --proxy-server=" + proxy;
                CoreWebView2Environment env =
                    await CoreWebView2Environment.CreateAsync(null, _dataDir, opt);
                await _web.EnsureCoreWebView2Async(env);
                CoreWebView2 c = _web.CoreWebView2;
                c.Settings.IsStatusBarEnabled = false;
                c.Settings.AreDevToolsEnabled = false;
                c.Settings.IsPasswordAutosaveEnabled = true;
                c.Settings.IsGeneralAutofillEnabled = true;
                c.NewWindowRequested += OnNewWindow;
                c.PermissionRequested += OnPermission;
                c.SourceChanged += OnSourceChanged;
                c.WebMessageReceived += OnWebMessage;
                c.ProcessFailed += OnProcessFailed;
                c.NavigationCompleted += OnNavDone;
                string homePath = "/";
                try { homePath = new Uri(_home).AbsolutePath; } catch (Exception) { }
                await c.AddScriptToExecuteOnDocumentCreatedAsync(
                    MEDIA_HOOK_JS.Replace("__HOME_PATH__", homePath)
                                 .Replace("__STRICT_HOME__", _strictHome == "0" ? "0" : "1"));
                await c.AddScriptToExecuteOnDocumentCreatedAsync(DRAG_JS);
                await c.AddScriptToExecuteOnDocumentCreatedAsync(RESUME_JS);
                ImportCookies(c);
                string target = _pendingNav;
                _pendingNav = null;
                c.Navigate(string.IsNullOrEmpty(target) ? _home : target);
                if (!string.IsNullOrEmpty(target)) Log("nav pending applied: " + target);
                _ready = true;
                Log("browser ready");
            }
            catch (Exception ex)
            {
                _lastError = ex.Message;
                Log("init failed: " + ex);
            }
        }

        // 把「视频下载」里已配置的 cookies.txt（Netscape 格式）注入宿主 WebView2。
        // 宿主用独立 profile，主程序/下载器里登录好的抖音 cookie 它默认拿不到，
        // 不注入就会跳登录、无法播放。只导入与本站域名相关的条目。
        private void ImportCookies(CoreWebView2 c)
        {
            try
            {
                if (string.IsNullOrWhiteSpace(_cookiesFile) || !File.Exists(_cookiesFile)) return;
                string host = "";
                try { host = new Uri(_home).Host.ToLowerInvariant(); } catch (Exception) { }
                int n = 0;
                foreach (string raw in File.ReadLines(_cookiesFile))
                {
                    string line = raw.Trim();
                    if (line.Length == 0) continue;
                    bool httpOnly = line.StartsWith("#HttpOnly_", StringComparison.OrdinalIgnoreCase);
                    if (httpOnly) line = line.Substring(10);
                    else if (line.StartsWith("#")) continue;
                    string[] f = line.Split('\t');
                    if (f.Length < 7) f = line.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
                    if (f.Length < 7) continue;
                    string domain = f[0].Trim();
                    string bare = domain.TrimStart('.').ToLowerInvariant();
                    if (host.Length > 0 && host != bare && !host.EndsWith("." + bare)) continue;
                    var ck = c.CookieManager.CreateCookie(f[5], f[6], domain, f[2]);
                    ck.IsSecure = f[3].Equals("TRUE", StringComparison.OrdinalIgnoreCase);
                    ck.IsHttpOnly = httpOnly;
                    long exp;
                    if (long.TryParse(f[4], out exp) && exp > 0)
                        ck.Expires = DateTimeOffset.FromUnixTimeSeconds(exp).DateTime;
                    c.CookieManager.AddOrUpdateCookie(ck);
                    n++;
                }
                Log("cookies imported " + n + " for " + host);
            }
            catch (Exception ex) { Log("cookies import failed: " + ex.Message); }
        }

        // 回到首页/信息流：清掉「用户点过播放」的标记，首页轮播不能再算在看
        private void OnSourceChanged(object sender, CoreWebView2SourceChangedEventArgs e)
        {
            try
            {
                if (_web.CoreWebView2 == null) return;
                Uri u;
                Uri h;
                if (!Uri.TryCreate(_web.CoreWebView2.Source, UriKind.Absolute, out u)) return;
                if (!Uri.TryCreate(_home, UriKind.Absolute, out h)) return;
                if (u.Host == h.Host && u.AbsolutePath == h.AbsolutePath)
                {
                    _web.CoreWebView2.ExecuteScriptAsync(
                        "window.__biliResetPlay&&window.__biliResetPlay()");
                    _playing = false;
                    Log("back to home: reset play latch");
                }
            }
            catch (Exception) { }
        }

        private void OnWebMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            string m;
            try { m = e.TryGetWebMessageAsString(); }
            catch (Exception) { return; }
            if (m == "media-play") { _playing = true; Log("media playing"); }
            else if (m == "media-pause") { _playing = false; Log("media paused"); }
            else if (m != null && m.StartsWith("media-pos "))
            {
                string[] t = m.Split(' ');
                int pos10 = -1;
                if (t.Length >= 3)
                {
                    float pos = -1;
                    if (float.TryParse(t[1], NumberStyles.Float, CultureInfo.InvariantCulture, out pos))
                        pos10 = (int)Math.Round(pos * 10);
                    else
                        Log("pos parse fail: " + m);
                    _playMuted = t[2] == "1";
                    if (t.Length >= 4) _playUser = t[3] == "1";
                }
                else Log("pos short: " + m);
                _playPos10 = pos10;
            }
            else if (m == "DRAG") { BeginDrag(); }
        }

        // 官网里任何 target=_blank（视频卡片、UP 主、搜索、动态…）都在本窗口里打开，不蹦新窗口
        private void OnNewWindow(object sender, CoreWebView2NewWindowRequestedEventArgs e)        {
            e.Handled = true;
            string uri = e.Uri;
            if (string.IsNullOrEmpty(uri) || uri == "about:blank") return;
            if (uri.StartsWith("http://") || uri.StartsWith("https://"))
            {
                try { _web.CoreWebView2.Navigate(uri); }
                catch (Exception ex) { Log("newwindow navigate: " + ex.Message); }
            }
        }

        private void OnPermission(object sender, CoreWebView2PermissionRequestedEventArgs e)
        {
            try { e.State = CoreWebView2PermissionState.Allow; }
            catch (Exception) { }
        }

        private void OnProcessFailed(object sender, CoreWebView2ProcessFailedEventArgs e)
        {
            Log("process failed: " + e.ProcessFailedKind);
        }

        // 只要贴着就一直置顶：之前切到别的程序就放弃置顶，结果窗口被浏览器盖住，
        // 看起来就像「根本没弹出来」。收起本身由页面心跳负责，不靠这里。
        private void OnWatch(object sender, EventArgs e)
        {
            if (!Visible) return;
            // 弹窗不置顶（用户要求），贴片模式也只压在浏览器上面。
            // 这里只负责把「意外留在窗口上的置顶标记」清掉。
            if (_float && !_docked) return;
            // 贴片模式（影视/AI 全部站点）：任何时候发现窗口还带着置顶标记就立刻清掉。
            // 这样不管是谁（旧代码、系统、第三方工具）把它顶回去，下一拍都会退回普通层级，
            // 绝不影响用户点资源管理器、微信等其它窗口。
            int ex = Native.GetWindowLong(Handle, -20);
            if ((ex & 0x00000008) != 0)
            {
                Native.SetWindowPos(Handle, Native.HWND_NOTOPMOST, 0, 0, 0, 0,
                                    Native.SWP_NOMOVE | Native.SWP_NOSIZE | Native.SWP_NOACTIVATE);
                Log("clear stale topmost");
            }
        }

        // 弹窗没有标题栏，按住顶部 26px 也能拖着走
        protected override void WndProc(ref Message m)
        {
            if (m.Msg == 0x0201 && _float && !_docked && FormBorderStyle == FormBorderStyle.None)
            {
                int lp = m.LParam.ToInt32();
                int y = (short)((lp >> 16) & 0xFFFF);
                if (y >= 0 && y < 26)
                {
                    Native.ReleaseCapture();
                    Native.SendMessage(Handle, 0x00A1, (IntPtr)2, IntPtr.Zero);
                    return;
                }
            }
            base.WndProc(ref m);
        }

        public void Place(int x, int y, int w, int h, int owner)
        {
            if (w < MinimumSize.Width) w = MinimumSize.Width;
            if (h < MinimumSize.Height) h = MinimumSize.Height;
            _px = x; _py = y; _pw = w; _ph = h; _pOwner = owner;
            bool wasDocked = _docked;
            // 从画中画回来：拆掉系统标题栏，恢复无边框贴片
            try
            {
                Size client = ClientSize;
                if (FormBorderStyle != FormBorderStyle.None)
                {
                    FormBorderStyle = FormBorderStyle.None;
                    ShowInTaskbar = false;
                    Text = _baseTitle;
                    ClientSize = client;
                }
            }
            catch (Exception) { }
            // 边框风格改了要显式刷新一次非客户区，否则可能留着旧标题栏/旧边框
            Native.SetWindowPos(Handle, IntPtr.Zero, 0, 0, 0, 0,
                                Native.SWP_NOMOVE | Native.SWP_NOSIZE | Native.SWP_NOZORDER
                                | Native.SWP_NOACTIVATE | Native.SWP_FRAMECHANGED);
            SetFlat(true);
            _float = false;
            // 原生客户端会直接给准确的主窗口 HWND；旧浏览器模式才按几何位置猜归属。
            int o = owner > 0 ? owner : ResolveOwner(x, y, w, h);
            if (o > 0)
            {
                // ===== 子窗口贴片 =====
                // 以前的做法是「无边框顶层窗口 + SetWindowLong(GWL_HWNDPARENT) 认主」：
                // 主窗口一被拖动，宿主窗口只能靠 SetWindowPos 一次次追，追不上就慢半拍、画面拖影，
                // 用户实测就是这么被否掉的。现在把宿主窗口变成主窗口的真子窗口（WS_CHILD + SetParent），
                // 移动/缩放/最小化全部由 Windows 自己带着走，零延迟、不会跑到别的程序前面、
                // 也不会盖住资源管理器。坐标从屏幕物理像素换成父窗口的客户区坐标。
                if (_parentHwnd != (IntPtr)o)
                {
                    try
                    {
                        int style = Native.GetWindowLong(Handle, -16);
                        style &= ~unchecked((int)0x80000000);  // WS_POPUP
                        style &= ~0x00C00000;                  // WS_CAPTION
                        style &= ~0x00040000;                  // WS_THICKFRAME
                        style &= ~0x00010000;                  // WS_MAXIMIZEBOX
                        style |= 0x40000000;                   // WS_CHILD
                        style |= 0x02000000;                   // WS_CLIPCHILDREN
                        Native.SetWindowLong(Handle, -16, style);
                        Native.SetWindowLong(Handle, -8, 0);   // 清 GWL_HWNDPARENT，别双重父子
                        Native.SetParent(Handle, (IntPtr)o);
                        _parentHwnd = (IntPtr)o;
                        _ownerHwnd = o;
                        Log("child of " + o);
                    }
                    catch (Exception ex) { Log("setparent err " + ex.Message); }
                }
                Native.POINT pt = new Native.POINT();
                pt.X = x; pt.Y = y;
                try { if (_parentHwnd != IntPtr.Zero) Native.ScreenToClient(_parentHwnd, ref pt); }
                catch (Exception) { }
                try { Native.MoveWindow(Handle, pt.X, pt.Y, w, h, true); } catch (Exception) { }
                // 贴回板块前先退掉置顶：弹窗那次顶部标记不撤，贴片就会压在别的程序上面
                ClearTopmost();
                // 子窗口里它和主 WebView2 是同父兄弟，必须显式提到兄弟里最上面，
                // 否则页面一重绘就可能被主界面盖住（表现为画面消失）。
                try
                {
                    Native.SetWindowPos(Handle, IntPtr.Zero, 0, 0, 0, 0,
                                        Native.SWP_NOMOVE | Native.SWP_NOSIZE | Native.SWP_NOACTIVATE);
                }
                catch (Exception) { }
                if (!Visible)
                {
                    try { Visible = true; }
                    catch (Exception) { try { Native.ShowWindow(Handle, 5); } catch (Exception) { } }
                }
                try { if (_web.CoreWebView2 != null) _web.CoreWebView2.IsMuted = false; }
                catch (Exception) { }
                _web.Invalidate();
                _topmost = false;
                _docked = true;
                ApplyFloatFlag();
                ResetZoom();
                KickResume(700);
                Log("docked child " + pt.X + "," + pt.Y + "," + w + "," + h);
                _probe.Start();
                return;
            }
            Log("no owner");
            // 先把窗口按贴位摆好（此刻还不显示），再走正常 Show：
            // 既不会像以前那样先在构造时的 1200×780 默认位置露一帧（屏幕上整块闪一下），
            // 也不能跳过 Show —— 跳过的话 WebView2 没被真正显示过，页面会是一片黑。
            try
            {
                Native.SetWindowPos(Handle, IntPtr.Zero, x, y, w, h,
                                    Native.SWP_NOACTIVATE | Native.SWP_NOZORDER);
            }
            catch (Exception) { }
            if (!Visible) Visible = true;
            try { if (_web.CoreWebView2 != null) _web.CoreWebView2.IsMuted = false; }
            catch (Exception) { }
            ClearTopmost();
            _topmost = false;
            // SWP_SHOWWINDOW 不能省：只写 Visible=true 有时只改了 WinForms 自己的状态，
            // 窗口并没有真被显示，STATUS 报 visible=true，屏幕上却什么都没有。
            uint flags = Native.SWP_SHOWWINDOW | Native.SWP_NOACTIVATE | Native.SWP_NOOWNERZORDER;
            Native.SetWindowPos(Handle, IntPtr.Zero, x, y, w, h, flags);
            _web.Invalidate();
            _topmost = false;
            _docked = true;
            ApplyFloatFlag();
            ResetZoom();
            KickResume(700);
            Log("docked " + x + "," + y + "," + w + "," + h);
            _probe.Start();
        }

        // 从子窗口状态解开，才能变成独立的画中画弹窗（子窗口会被父窗口裁掉、跟着跑）
        private void Detach()
        {
            if (_parentHwnd == IntPtr.Zero) return;
            try
            {
                Native.SetParent(Handle, IntPtr.Zero);
                int style = Native.GetWindowLong(Handle, -16);
                style &= ~0x40000000;                     // 去 WS_CHILD
                style |= unchecked((int)0x80000000);      // 回 WS_POPUP
                Native.SetWindowLong(Handle, -16, style);
            }
            catch (Exception ex) { Log("detach err " + ex.Message); }
            _parentHwnd = IntPtr.Zero;
            _ownerHwnd = 0;
            Log("detached");
        }

        // 画中画弹窗：换成系统标准标题栏「帧藏 · 高清播放」，浅色、可拖、可缩放，
        // 下面只剩播放画面。换边框会让客户区缩水，所以先把内容尺寸记下来，
        // 换完再原样还原 —— 页面不会被 resize，红果这类站不会换剧/重载。
        public void Float(int x, int y, int w, int h)
        {
            if (w < 320) w = 880;
            if (h < 200) h = 495;
            int baseW = Math.Max(1, ClientSize.Width);
            try
            {
                Native.ShowWindow(Handle, 0);       // SW_HIDE：整段变形过程先藏住，别让用户看见中间态
            }
            catch (Exception) { }
            Native.RECT was = new Native.RECT();
            bool hadRect = false;
            try { hadRect = Native.GetWindowRect(Handle, out was); } catch (Exception) { }
            Detach();               // 画中画是独立窗口，必须先脱离父窗口
            // 子窗口用的是「父窗口客户区」坐标：SetParent(0) 一撤，同一组数字会被当成屏幕坐标，
            // 窗口先跳到屏幕左上角、再被摆回去 —— 用户看到的就是「弹窗时左上角闪一下」。
            // 这里把脱离前的屏幕位置立刻写回去，位置一动都没动过。
            if (hadRect && was.Right > was.Left && was.Bottom > was.Top)
            {
                try
                {
                    Native.SetWindowPos(Handle, IntPtr.Zero, was.Left, was.Top,
                                        was.Right - was.Left, was.Bottom - was.Top,
                                        Native.SWP_NOZORDER | Native.SWP_NOACTIVATE | Native.SWP_NOREDRAW);
                }
                catch (Exception) { }
            }
            _docked = false;
            _float = true;
            if (!Visible) Visible = true;
            try { if (_web.CoreWebView2 != null) _web.CoreWebView2.IsMuted = false; }
            catch (Exception) { }
            try
            {
                if (FormBorderStyle != FormBorderStyle.Sizable)
                {
                    // 只换边框，不动 ShowInTaskbar —— 那个属性一改 Windows 会重建窗口句柄，
                    // 贴回去时归属窗口就丢了，画面直接黑掉（还会被当成另开的后台窗口）。
                    FormBorderStyle = FormBorderStyle.Sizable;
                    MinimizeBox = false;
                    MaximizeBox = true;
                    Text = "帧藏 · " + _baseTitle;
                }
                ClientSize = new Size(w, h);   // 弹窗按板块里的尺寸开，别再沿用上一次的大小
                // 窗口变小了，但尽量别让页面「以为」自己变窄：按比例反推缩放，
                // 保持 CSS 视口宽度不变。红果这类短剧站对宽度很敏感，一变就重排/换剧。
                try
                {
                    double z = (double)w / baseW;
                    if (z < 0.35) z = 0.35;
                    if (z > 1.6) z = 1.6;
                    if (_web != null && _web.CoreWebView2 != null && Math.Abs(_web.ZoomFactor - z) > 0.02)
                        _web.ZoomFactor = z;
                }
                catch (Exception) { }
                // 换成系统标题栏后要重新上深色，否则会留一条白顶，和动漫弹窗不是一个色
                Native.DarkTitle(Handle);
                // 换边框会重做非客户区，标题栏那个小图标容易丢，这里重新挂一次
                try
                {
                    ShowIcon = true;
                    if (Icon != null)
                    {
                        Native.SendMessage(Handle, 0x0080, (IntPtr)1, Icon.Handle);   // WM_SETICON ICON_BIG
                        Native.SendMessage(Handle, 0x0080, (IntPtr)0, Icon.Handle);   // WM_SETICON ICON_SMALL
                    }
                }
                catch (Exception) { }
            }
            catch (Exception) { }
            // 有标题栏后客户区左上角会往右下偏一点，把窗口位置反推回去，
            // 让画面正好落在调用方给的矩形里
            int dw = Math.Max(0, Width - ClientSize.Width);
            int dh = Math.Max(0, Height - ClientSize.Height);
            int wx = x - dw / 2;
            int wy = y - (dh - dw / 2);
            // 弹窗置顶：和动漫那个内核窗（mpv ontop=yes）保持一个层级，
            // 不然切到别的程序就被盖住，用户得去任务栏翻（动漫不会被盖、这三个被盖，看着像坏了）
            Native.SetWindowPos(Handle, Native.HWND_TOPMOST, wx, wy, Width, Height,
                                Native.SWP_SHOWWINDOW | Native.SWP_NOACTIVATE);
            // 藏了这么一下再露出来，WebView2 可能留一帧黑：主动重绘一次
            try { _web.Invalidate(); } catch (Exception) { }
            _topmost = true;
            Log("float " + x + "," + y + "," + w + "," + h);
            ApplyFloatFlag();
            KickResume(700);
            KickResume(1600);
            _probe.Start();
        }

        // 贴回板块 = 恢复 1:1，不然弹窗时那条缩放会留在板块里
        private void ResetZoom()
        {
            try
            {
                if (_web != null && _web.CoreWebView2 != null && Math.Abs(_web.ZoomFactor - 1.0) > 0.02)
                    _web.ZoomFactor = 1.0;
            }
            catch (Exception) { }
        }

        // 尺寸变过之后把播放进度还回去（红果这类站会被重排打断）
        private void KickResume(int delayMs)
        {
            try
            {
                if (_web == null) return;
                Task.Delay(delayMs).ContinueWith(delegate
                {
                    try
                    {
                        BeginInvoke(new Action(delegate
                        {
                            try
                            {
                                if (_web != null && _web.CoreWebView2 != null)
                                    _web.CoreWebView2.ExecuteScriptAsync(
                                        "window.__bhResumeNow&&window.__bhResumeNow()");
                            }
                            catch (Exception) { }
                        }));
                    }
                    catch (Exception) { }
                });
            }
            catch (Exception) { }
        }

        // —— 弹窗拖动 ——
        private void BeginDrag()
        {
            if (!_float || _docked) return;
            _dragStart = Cursor.Position;
            _dragWin = Bounds;
            if (_drag == null)
            {
                _drag = new System.Windows.Forms.Timer();
                _drag.Interval = 15;
                _drag.Tick += DragTick;
            }
            _drag.Start();
            Log("drag start " + _dragWin.X + "," + _dragWin.Y);
        }

        private void DragTick(object sender, EventArgs e)
        {
            if ((Native.GetAsyncKeyState(1) & 0x8000) == 0)
            {
                _drag.Stop();
                Log("drag end " + Bounds.X + "," + Bounds.Y);
                return;
            }
            Point p = Cursor.Position;
            Native.SetWindowPos(Handle, IntPtr.Zero,
                _dragWin.X + (p.X - _dragStart.X), _dragWin.Y + (p.Y - _dragStart.Y), 0, 0,
                Native.SWP_NOSIZE | Native.SWP_NOZORDER | Native.SWP_NOACTIVATE);
        }

        // 告诉页面：现在是弹窗（顶部显示拖动条）还是贴着（不显示）
        // 退掉置顶：贴片/收起时用，避免以后又变成「永远压在其它程序上面」
        private void ClearTopmost()
        {
            try
            {
                Native.SetWindowPos(Handle, Native.HWND_NOTOPMOST, 0, 0, 0, 0,
                                    Native.SWP_NOMOVE | Native.SWP_NOSIZE | Native.SWP_NOACTIVATE);
            }
            catch (Exception) { }
        }

        private void ApplyFloatFlag()
        {
            try
            {
                if (_web == null || _web.CoreWebView2 == null) return;
                _web.CoreWebView2.ExecuteScriptAsync(
                    "window.__bhSetFloat&&window.__bhSetFloat(" + (_float && !_docked && FormBorderStyle == FormBorderStyle.None ? "true" : "false") + ")");
            }
            catch (Exception) { }
        }

        private void OnNavDone(object sender, CoreWebView2NavigationCompletedEventArgs e)
        {
            ApplyFloatFlag();
        }

        // 找出「包住整块舞台」的那个顶层窗口（也就是浏览器主窗口）。
        // 采样点取舞台四周和正中：正中可能被自己盖住、四周可能压着资源管理器，
        // 只有完整包住舞台的窗口才认，避免把资源管理器当成归属窗口。
        private int ResolveOwner(int x, int y, int w, int h)
        {
            int[] xs = { x + w / 2, x + w / 2, x + w / 2, x - 8, x + w + 8, x + 8 };
            int[] ys = { y + h / 2, y - 8, y + h + 8, y + h / 2, y + h / 2, y + 8 };
            for (int i = 0; i < xs.Length; i++)
            {
                Native.POINT p = new Native.POINT();
                p.X = xs[i];
                p.Y = ys[i];
                IntPtr under = Native.WindowFromPoint(p);
                if (under == IntPtr.Zero) continue;
                IntPtr root = Native.GetAncestor(under, 2);
                if (root == IntPtr.Zero || root == Handle) continue;
                // 只认浏览器/Electron 主窗口：输入法浮层、资源管理器这些类名不同，直接跳过
                StringBuilder sb = new StringBuilder(128);
                Native.GetClassName(root, sb, 128);
                string cls = sb.ToString();
                if (!(cls.StartsWith("Chrome_WidgetWin") || cls.StartsWith("MozillaWindowClass"))) continue;
                int pid;
                Native.GetWindowThreadProcessId(root, out pid);
                if (pid == Process.GetCurrentProcess().Id) continue;
                Native.RECT r;
                if (!Native.GetWindowRect(root, out r)) continue;
                // 允许 ±40px 误差：Chrome 刚布局完的那一瞬间边框可能还没对上
                if (r.Left <= x + 40 && r.Top <= y + 40 && r.Right >= x + w - 40 && r.Bottom >= y + h - 40)
                    return root.ToInt32();
            }
            // 几何位置对不上时，退一步看前台窗口：正常贴片时前台就是浏览器
            IntPtr fg = Native.GetForegroundWindow();
            if (fg != IntPtr.Zero && fg != Handle)
            {
                StringBuilder fb = new StringBuilder(128);
                Native.GetClassName(fg, fb, 128);
                string fcls = fb.ToString();
                if (fcls.StartsWith("Chrome_WidgetWin") || fcls.StartsWith("MozillaWindowClass"))
                {
                    int fpid;
                    Native.GetWindowThreadProcessId(fg, out fpid);
                    if (fpid != Process.GetCurrentProcess().Id) return fg.ToInt32();
                }
            }
            return 0;
        }

        // flat=true 去掉标题栏和边框（贴进板块用）
        // 弹窗也保持同样的无边框样式：只要改窗口样式，页面可视区就会重排一次，
        // 红果这类信息流会因此重新拉数据、正在看的剧直接换掉。所以这里只在需要时改一次
        private bool _flat = true;
        private void SetFlat(bool flat)
        {
            if (_flat == flat) return;
            _flat = flat;
            int style = Native.GetWindowLong(Handle, -16);
            if (flat)
            {
                style = style & ~0x00C00000;   // WS_CAPTION
                style = style & ~0x00040000;   // WS_THICKFRAME
            }
            else
            {
                style = style & ~0x00C00000;
                style = style | 0x00040000 | 0x00080000;
            }
            Native.SetWindowLong(Handle, -16, style);
            Native.SetWindowPos(Handle, IntPtr.Zero, 0, 0, 0, 0,
                                Native.SWP_NOMOVE | Native.SWP_NOSIZE | Native.SWP_NOZORDER
                                | Native.SWP_NOACTIVATE | Native.SWP_FRAMECHANGED);
        }

        // 音乐开播时把 B 站的播放暂停（两边只留一个出声）
        public void PauseMedia()
        {
            try
            {
                if (_web.CoreWebView2 == null) return;
                _web.CoreWebView2.ExecuteScriptAsync(
                    "(function(){var v=document.querySelectorAll('video,audio');" +
                    "for(var i=0;i<v.length;i++){try{v[i].pause();}catch(e){}}})();");
                Log("pause media");
            }
            catch (Exception) { }
        }

        private void OnProbe(object sender, EventArgs e)
        {
            _probe.Stop();
            try
            {
                Rectangle b = Bounds;
                Native.POINT p = new Native.POINT();
                p.X = b.X + b.Width / 2;
                p.Y = b.Y + b.Height / 2;
                IntPtr top = Native.GetAncestor(Native.WindowFromPoint(p), 2);
                Log("probe os_visible=" + Native.IsWindowVisible(Handle)
                    + " on_top=" + (top == Handle)
                    + " ws_ex_top=" + ((Native.GetWindowLong(Handle, -20) & 0x00000008) != 0)
                    + " rect=" + b.X + "," + b.Y + "," + b.Width + "," + b.Height);
            }
            catch (Exception ex) { Log("probe err " + ex.Message); }
        }

        public void Undock()
        {
            _docked = false;
            _float = false;
            _topmost = false;
            ClearTopmost();     // 收起时把置顶退掉，下次贴片不会带着「永远最上」的标记
            // 收起时静音：窗口看不见了还继续播声音，会以为关不掉
            try { if (_web.CoreWebView2 != null) _web.CoreWebView2.IsMuted = true; }
            catch (Exception) { }
            Visible = false;
            Log("undocked visible=" + Visible);
        }

        public void Navigate(string url)
        {
            if (string.IsNullOrWhiteSpace(url)) return;
            if (!_ready || _web.CoreWebView2 == null)
            {
                _pendingNav = url.Trim();
                Log("nav queued: " + _pendingNav);
                return;
            }
            _web.CoreWebView2.Navigate(url);
        }

        // 让 WebView2 自己把当前页面截成 PNG：GPU 合成的内容用 PrintWindow 抓不到，只能走这里。
        private async void ShotPage(string path)
        {
            try
            {
                if (!_ready || _web.CoreWebView2 == null) { Log("shot not ready"); return; }
                using (System.IO.FileStream fs = System.IO.File.Create(path))
                {
                    await _web.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, fs);
                }
                Log("shot saved " + path);
            }
            catch (Exception ex)
            {
                Log("shot failed: " + ex.Message);
            }
        }

        public string StatusJson()
        {
            string url = "";
            try { if (_web.CoreWebView2 != null) url = _web.CoreWebView2.Source; }
            catch (Exception) { }
            Rectangle b = Bounds;
            return "{\"ready\":" + ( _ready ? "true" : "false" )
                 + ",\"visible\":" + (Visible ? "true" : "false")
                 + ",\"os_visible\":" + (Native.IsWindowVisible(Handle) ? "true" : "false")
                 + ",\"x\":" + b.X + ",\"y\":" + b.Y
                 + ",\"w\":" + b.Width + ",\"h\":" + b.Height
                 + ",\"url\":\"" + JsonEsc(url) + "\""
                 + ",\"err\":\"" + JsonEsc(_lastError) + "\"}";
        }

        public string Dispatch(string line)
        {
            if (line == null) return "ERR empty";
            line = line.Trim();
            if (line.Length == 0) return "ERR empty";
            string[] p = line.Split(' ');
            string cmd = p[0].ToUpperInvariant();
            Log("cmd " + line);
            try
            {
                switch (cmd)
                {
                    case "PING": return "OK";
                    case "DOCK":
                        if (p.Length < 5) return "ERR args";
                        Place(int.Parse(p[1]), int.Parse(p[2]), int.Parse(p[3]), int.Parse(p[4]),
                              p.Length > 5 ? int.Parse(p[5]) : 0);
                        return "OK";
                    case "FLOAT":
                        if (p.Length < 5) return "ERR args";
                        Float(int.Parse(p[1]), int.Parse(p[2]), int.Parse(p[3]), int.Parse(p[4]));
                        return "OK";
                    case "PAUSE":
                        PauseMedia();
                        return "OK";
                    case "PLAYING":
                        // 页面在响 = 用户在看。抖音这类站把播放器塞在 shadow DOM 里时，
                        // 注入脚本摸不到 <video>，这条是唯一的兜底。
                        bool aud = false;
                        try
                        {
                            if (_web.CoreWebView2 != null)
                                aud = _web.CoreWebView2.IsDocumentPlayingAudio;
                        }
                        catch (Exception) { }
                        if (!_playing)
                        {
                            if (aud) return "OK 1 -1 0 1";
                            return "OK 0 -1 0 0";
                        }
                        return "OK 1 " + ((_playPos10 / 10.0).ToString("0.0", CultureInfo.InvariantCulture))
                             + " " + (_playMuted ? "1" : "0")
                             + " " + ((_playUser || aud) ? "1" : "0");
                    case "HIDE":
                        Undock();
                        return "OK";
                    case "CLOSE":
                        BeginInvoke(new Action(Close));
                        return "OK";
                    case "NAV":
                        if (line.Length > 4) Navigate(line.Substring(4).Trim());
                        return "OK";
                    case "SHOT":
                        if (line.Length > 5) ShotPage(line.Substring(5).Trim());
                        return "OK";
                    case "BACK":
                        if (_web.CoreWebView2 != null && _web.CoreWebView2.CanGoBack) _web.CoreWebView2.GoBack();
                        return "OK";
                    case "FORWARD":
                        if (_web.CoreWebView2 != null && _web.CoreWebView2.CanGoForward) _web.CoreWebView2.GoForward();
                        return "OK";
                    case "REFRESH":
                        if (_web.CoreWebView2 != null) _web.CoreWebView2.Reload();
                        return "OK";
                    case "STATUS":
                        return "OK " + StatusJson();
                    default:
                        return "ERR unknown " + cmd;
                }
            }
            catch (Exception ex)
            {
                return "ERR " + ex.Message;
            }
        }

        public static string JsonEsc(string s)
        {
            if (s == null) return "";
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < s.Length; i++)
            {
                char ch = s[i];
                if (ch == '"' || ch == '\\') sb.Append('\\').Append(ch);
                else if (ch == '\n') sb.Append("\\n");
                else if (ch == '\r') sb.Append("\\r");
                else if (ch < ' ') sb.Append(' ');
                else sb.Append(ch);
            }
            return sb.ToString();
        }

        public static void Log(string msg)
        {
            try
            {
                File.AppendAllText(
                    Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "host.log"),
                    DateTime.Now.ToString("MM-dd HH:mm:ss.fff ") + msg + Environment.NewLine,
                    Encoding.UTF8);
            }
            catch (Exception) { }
        }
    }

    // 端口轮询一类的行协议服务：一行命令，一行回复
    public class CommandServer
    {
        private readonly HostForm _form;
        private readonly TcpListener _listener;

        public CommandServer(HostForm form, int port)
        {
            _form = form;
            _listener = new TcpListener(IPAddress.Loopback, port);
        }

        public bool TryStart()
        {
            try { _listener.Start(); }
            catch (SocketException) { return false; }
            Thread t = new Thread(Loop);
            t.IsBackground = true;
            t.Start();
            return true;
        }

        private void Loop()
        {
            while (true)
            {
                TcpClient c;
                try { c = _listener.AcceptTcpClient(); }
                catch (Exception) { return; }
                Thread th = new Thread(delegate() { Serve(c); });
                th.IsBackground = true;
                th.Start();
            }
        }

        private void Serve(TcpClient client)
        {
            try
            {
                using (client)
                {
                    client.NoDelay = true;
                    NetworkStream ns = client.GetStream();
                    StreamReader rd = new StreamReader(ns, new UTF8Encoding(false));
                    StreamWriter wr = new StreamWriter(ns, new UTF8Encoding(false));
                    wr.AutoFlush = true;
                    string line;
                    while ((line = rd.ReadLine()) != null)
                    {
                        string resp;
                        try
                        {
                            // FLOAT / HIDE / CLOSE 这些「改窗口」的指令不等人：
                            // 以前是 Invoke 同步排队到 UI 线程，页面在重排时 UI 线程正忙，
                            // 调用方就得干等（弹窗看着就是「卡半天才出来」）。改成先回 OK 再去 UI 线程做。
                            string up = (line ?? "").Trim().ToUpperInvariant();
                            if (up.StartsWith("FLOAT") || up.StartsWith("HIDE") || up.StartsWith("CLOSE"))
                            {
                                try
                                {
                                    // 必须拷一份：闭包直接引用 line 时，客户端一关、下一轮 ReadLine 把它置空，
                                    // 排到 UI 线程上的那条指令就变成空串被丢掉了（弹窗偶发不出现）。
                                    string one = line;
                                    _form.BeginInvoke(new Action(delegate { _form.Dispatch(one); }));
                                    resp = "OK";
                                }
                                catch (Exception ex) { resp = "ERR " + ex.Message; }
                            }
                            else
                            {
                                resp = (string)_form.Invoke(new Func<string, string>(_form.Dispatch), line);
                            }
                        }
                        catch (Exception ex) { resp = "ERR " + ex.Message; }
                        wr.WriteLine(resp == null ? "OK" : resp);
                    }
                }
            }
            catch (Exception ex) { HostForm.Log("serve: " + ex.Message); }
        }
    }

    class AppContext : ApplicationContext
    {
        private readonly HostForm _form;

        public AppContext(HostForm form)
        {
            _form = form;
            _form.FormClosed += OnClosed;
            _form.Prepare();
        }

        private void OnClosed(object sender, FormClosedEventArgs e)
        {
            ExitThread();
        }
    }

    static class Program
    {
        [STAThread]
        static void Main(string[] args)
        {
            Native.DpiAware();
            string dataDir = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "profile");
            string home = "https://www.bilibili.com";
            string title = "";
            int port = 8850;
            string strict = "1";
            string cookiesFile = "";
            for (int i = 0; i < args.Length; i++)
            {
                if (args[i] == "--data" && i + 1 < args.Length) dataDir = args[++i];
                else if (args[i] == "--home" && i + 1 < args.Length) home = args[++i];
                else if (args[i] == "--port" && i + 1 < args.Length) port = int.Parse(args[++i]);
                else if (args[i] == "--title" && i + 1 < args.Length) title = args[++i];
                else if (args[i] == "--strict-home" && i + 1 < args.Length) strict = args[++i];
                else if (args[i] == "--cookies" && i + 1 < args.Length) cookiesFile = args[++i];
            }
            try { Directory.CreateDirectory(dataDir); }
            catch (Exception ex) { HostForm.Log("datadir: " + ex.Message); }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            HostForm form = new HostForm(dataDir, home, title, strict, cookiesFile);
            CommandServer srv = new CommandServer(form, port);
            if (!srv.TryStart())
            {
                // 端口被占：已经有一个内嵌窗口在跑，直接退出，别开第二个
                return;
            }
            Application.Run(new AppContext(form));
        }
    }
}

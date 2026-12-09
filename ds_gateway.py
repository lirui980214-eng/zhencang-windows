"""客户端内置的真域名网关（进程内线程版）。

客户端 WebView2 用 --host-resolver-rules 把 DeepSeek / 椒图 指到 127.0.0.1，本模块在 443
用自签证书接住 HTTPS，于是页面 origin 就是真域名：微信扫码的 redirect_uri 合法。

上游全部直连：DoH 查真实 IP + curl_cffi 的 Chrome 指纹回源。

另外提供 /__zc_ping：前端先用它探测网关活没活，不活就重试，避免停在拒绝连接。
"""

import json
import os
import ssl
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 精确匹配的域名：椒图只接管 apex 和 www。api./static. 这些子域必须按自己的域名
# 直连，否则接口会被错当成首页 HTML（上一版就是这么坏掉的）。
EXACT_RULES = {
    "jiaotuai.cn": "www.jiaotuai.cn",
    "www.jiaotuai.cn": "www.jiaotuai.cn",
}
# 后缀匹配的域名（含子域）
RULES = [
    ("chat.deepseek.com", "chat.deepseek.com"),
]
PING_PATH = "/__zc_ping"

DOH_URLS = [
    "https://223.5.5.5/resolve?name=%s&type=A",
    "https://doh.pub/dns-query?name=%s&type=A",
]
IP_TTL = 600
POOL_MAX = 24

DROP_REQ = {
    "host", "connection", "keep-alive", "proxy-connection", "content-length",
    "transfer-encoding", "accept-encoding", "upgrade", "te", "trailers",
}
DROP_RESP = {
    "connection", "keep-alive", "transfer-encoding", "content-length", "content-encoding",
    "content-security-policy", "content-security-policy-report-only", "x-frame-options",
    "strict-transport-security", "public-key-pins", "public-key-pins-report-only",
}

_ip_cache = {}
_ip_lock = threading.Lock()
_pool = []
_busy = {}
_pool_lock = threading.Lock()
_log_path = ""
_started = False


def _base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _cert_dir():
    if getattr(sys, "frozen", False):
        return os.path.join(getattr(sys, "_MEIPASS", _base_dir()), "tools", "ds-gateway", "certs")
    return os.path.join(_base_dir(), "tools", "ds-gateway", "certs")


def log(msg):
    line = "%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        if not _log_path:
            return
        folder = os.path.dirname(_log_path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        if os.path.exists(_log_path) and os.path.getsize(_log_path) > 8 * 1024 * 1024:
            open(_log_path, "w", encoding="utf-8").close()
        with open(_log_path, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def route(host):
    """返回该域名要回源的真实站点；不接管的域名返回 None。"""
    host = (host or "").lower().strip()
    hit = EXACT_RULES.get(host)
    if hit:
        return hit
    for suffix, upstream in RULES:
        if host == suffix or host.endswith("." + suffix):
            return upstream or host
    return None


def _doh(host):
    for tpl in DOH_URLS:
        try:
            req = urllib.request.Request(
                tpl % host, headers={"accept": "application/dns-json", "user-agent": "zc-gw"})
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=6) as r:
                data = json.loads(r.read().decode("utf-8", "ignore"))
            ips = [a["data"] for a in data.get("Answer", []) if a.get("type") == 1]
            if ips:
                return ips
        except Exception as e:
            log("DoH 失败 %s: %s" % (host, e))
    return []


def real_ips(host):
    with _ip_lock:
        ips, ts = _ip_cache.get(host, ([], 0))
        if ips and time.time() - ts < IP_TTL:
            return list(ips)
        ips = _doh(host)
        if ips:
            _ip_cache[host] = (ips, time.time())
            log("解析 %s -> %s" % (host, ", ".join(ips)))
        return list(ips)

def _new_session(key):
    from curl_cffi import CurlOpt
    from curl_cffi import requests as creq
    host, ips = key
    kw = {}
    # 国内站套 impersonate 会让握手偶发多花 8 秒——实测不走网关直连
    # chat.deepseek.com 也一样，所以这里用普通请求，稳定 0.15 秒。
    if ips:
        kw["curl_options"] = {CurlOpt.RESOLVE: ["%s:443:%s" % (host, ip) for ip in ips]}
    return creq.Session(**kw)


def _drop(s):
    try:
        s.close()
    except Exception:
        pass
    _busy.pop(id(s), None)


def upstream_session(key):
    # 每个站点（key）各自留一份会话，不能因为来了别的站点就把上一个踢掉：
    # 上一版那样做，DeepSeek 每次首次加载都要重新经历一遍握手，白等七秒。
    with _pool_lock:
        for s, k in _pool:
            if k == key and not _busy.get(id(s)):
                _busy[id(s)] = True
                return s
        s = _new_session(key)
        _busy[id(s)] = True
        _pool.append((s, key))
        while len(_pool) > POOL_MAX:
            victim = None
            for old, ok in _pool:
                if not _busy.get(id(old)):
                    victim = (old, ok)
                    break
            if victim is None:
                break
            _pool.remove(victim)
            _drop(victim[0])
        return s


def release_session(s):
    with _pool_lock:
        if any(x is s for x, _ in _pool):
            _busy[id(s)] = False
        else:
            _drop(s)


def _key_for(host):
    upstream = route(host)
    if not upstream:
        return None, None
    ips = tuple(real_ips(upstream))
    if not ips:
        return upstream, None
    return upstream, (upstream, ips)


UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")


def warm(host):
    """启动时先打通一次，把人机校验 / 建连开销挪到用户点进去之前。"""
    upstream, key = _key_for(host)
    if not key:
        log("预热跳过 %s：无法解析或未接管" % host)
        return
    t0 = time.time()
    sess = upstream_session(key)
    try:
        r = sess.get("https://%s/" % upstream,
                     headers={"User-Agent": UA, "Accept": "text/html,*/*"},
                     stream=True, timeout=60, allow_redirects=False)
        n = 0
        for chunk in r.iter_content(chunk_size=8192):
            n += len(chunk)
            if n > 200000:
                break
        try:
            r.close()
        except Exception:
            pass
        log("预热 %s -> %s %dB %.2fs" % (host, r.status_code, n, time.time() - t0))
    except Exception as e:
        log("预热失败 %s: %r" % (host, e))
    finally:
        release_session(sess)

class Gateway(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "zc-gw"

    def log_message(self, fmt, *args):
        pass

    def _read_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            parts = []
            while True:
                line = self.rfile.readline(65536).strip()
                if not line:
                    break
                try:
                    size = int(line.split(b";")[0], 16)
                except ValueError:
                    break
                if size == 0:
                    self.rfile.readline(65536)
                    break
                parts.append(self.rfile.read(size))
                self.rfile.readline(65536)
            return b"".join(parts)
        cl = self.headers.get("Content-Length")
        if cl:
            try:
                return self.rfile.read(int(cl))
            except Exception:
                return b""
        return b""

    def _ping(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

    def _handle(self):
        t0 = time.time()
        sent = 0
        host = (self.headers.get("Host") or "").split(":")[0].strip().lower()
        if self.path.split("?")[0] == PING_PATH:
            self._ping()
            return
        upstream, key = _key_for(host)
        if not upstream:
            log("未知域名 %s %s" % (host, self.path[:80]))
            self.send_error(421, "host not handled")
            return
        if key is None:
            self.send_error(502, "resolve failed")
            return

        path = self.path
        for pre in ("https://" + host, "https://" + upstream):
            if path.startswith(pre):
                path = path[len(pre):] or "/"
                break
        if not path.startswith("/"):
            path = "/" + path
        url = "https://%s%s" % (upstream, path)
        body = self._read_body()

        headers = {k: v for k, v in self.headers.items() if k.lower() not in DROP_REQ}
        headers["Host"] = upstream
        headers["Referer"] = "https://%s%s" % (host, path)
        if self.command in ("POST", "PUT", "PATCH", "DELETE"):
            headers["Origin"] = "https://" + host

        sess = upstream_session(key)
        try:
            r = sess.request(
                self.command, url, headers=headers,
                data=body if body and self.command not in ("GET", "HEAD") else None,
                stream=True, timeout=300, allow_redirects=False)
        except Exception as e:
            log("上游失败 %s %s %s: %s" % (host, self.command, path[:100], e))
            self.send_error(502, "upstream error")
            release_session(sess)
            return

        try:
            self.send_response(r.status_code)
            for k, v in r.headers.multi_items():
                if k.lower() in DROP_RESP:
                    continue
                self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                for chunk in r.iter_content(chunk_size=4096):
                    if chunk:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                        sent += len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            log("回写失败 %s: %s" % (path[:100], e))
        finally:
            try:
                r.close()
            except Exception:
                pass
            release_session(sess)
            ck = sum(1 for k, _ in r.headers.multi_items() if k.lower() == "set-cookie")
            log("%s %s%s -> %s %dB %dck %.2fs" % (
                self.command, host, path[:110], r.status_code, sent, ck, time.time() - t0))

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_HEAD = _handle


def _serve(port, cert_dir):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(os.path.join(cert_dir, "chain.pem"),
                        os.path.join(cert_dir, "leaf.key.pem"))
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Gateway)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    httpd.daemon_threads = True
    log("网关已监听 127.0.0.1:%d，接管 %s" % (
        port, ", ".join(sorted({s for s, _ in RULES} | set(EXACT_RULES)))))
    httpd.serve_forever()


def start(port=443):
    """在后台线程里拉起网关；已经有人占着端口、或证书缺失时安静跳过。"""
    global _log_path, _started
    if _started:
        return True
    _log_path = os.path.join(_base_dir(), "logs", "ds-gateway.log")
    certs = _cert_dir()
    chain = os.path.join(certs, "chain.pem")
    if not os.path.exists(chain):
        log("证书缺失，跳过网关：%s" % chain)
        return False
    try:
        import socket
        s = socket.socket()
        s.settimeout(0.4)
        try:
            s.connect(("127.0.0.1", port))
            log("端口 %d 已有网关在跑，跳过" % port)
            _started = True
            return True
        except OSError:
            pass
        finally:
            s.close()
    except Exception:
        pass
    try:
        t = threading.Thread(target=_serve, args=(port, certs), name="zc-gateway", daemon=True)
        t.start()
        _started = True
    except Exception as e:
        log("网关启动失败：%r" % (e,))
        return False

    def _warm_all():
        time.sleep(0.5)
        for host in ("chat.deepseek.com", "www.jiaotuai.cn"):
            try:
                warm(host)
            except Exception as e:
                log("预热异常 %s: %r" % (host, e))

    threading.Thread(target=_warm_all, name="zc-gateway-warm", daemon=True).start()
    return True

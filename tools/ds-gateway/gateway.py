# -*- coding: utf-8 -*-
"""真域名本机网关（客户端内部用）。

客户端 WebView2 用 --host-resolver-rules 把下面这些域名指到 127.0.0.1，
本进程在 443 用本机 CA 签的证书接住 HTTPS（页面 origin 就是真域名，
微信扫码的 redirect_uri 合法），上游用 curl_cffi 的 Chrome 指纹 + 指定真实 IP
回源（绕开解析劫持，也绕开 WAF 对非浏览器的拦截），响应原样流回。

不改 hosts、不装系统证书：只有帧藏自己的内核信任这张证书。
"""

import json
import os
import ssl
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from curl_cffi import CurlOpt
from curl_cffi import requests as creq

HERE = os.path.dirname(os.path.abspath(__file__))
CERT_DIR = os.path.join(HERE, "certs")
LOG = os.path.join(os.path.dirname(os.path.dirname(HERE)), "logs", "ds-gateway.log")

LISTEN_PORT = 443
HOSTS = {
    "chat.deepseek.com": "chat.deepseek.com",
    "jiaotuai.cn": "www.jiaotuai.cn",
    "www.jiaotuai.cn": "www.jiaotuai.cn",
}
DOH_URLS = [
    "https://223.5.5.5/resolve?name=%s&type=A",
    "https://doh.pub/dns-query?name=%s&type=A",
]
IP_TTL = 600

_ip_cache = {}
_ip_lock = threading.Lock()
_pool = []
_busy = {}
_pool_lock = threading.Lock()
POOL_MAX = 12

DROP_REQ = {
    "host", "connection", "keep-alive", "proxy-connection", "content-length",
    "transfer-encoding", "accept-encoding", "upgrade", "te", "trailers",
}
DROP_RESP = {
    "connection", "keep-alive", "transfer-encoding", "content-length", "content-encoding",
    "content-security-policy", "content-security-policy-report-only", "x-frame-options",
}


def log(msg):
    line = "%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        if os.path.exists(LOG) and os.path.getsize(LOG) > 8 * 1024 * 1024:
            open(LOG, "w", encoding="utf-8").close()
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def _doh(host):
    for tpl in DOH_URLS:
        try:
            req = urllib.request.Request(
                tpl % host, headers={"accept": "application/dns-json", "user-agent": "zc-gw"}
            )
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
            return ips
        return list(ips)


def _new_session(key):
    host, ips = key
    return creq.Session(
        impersonate="chrome",
        curl_options={CurlOpt.RESOLVE: ["%s:443:%s" % (host, ip) for ip in ips]},
    )


def _drop(s):
    try:
        s.close()
    except Exception:
        pass
    _busy.pop(id(s), None)


def upstream_session(key):
    with _pool_lock:
        for s, k in list(_pool):
            if k != key:
                _pool.remove((s, k))
                _drop(s)
        for s, _ in _pool:
            if not _busy.get(id(s)):
                _busy[id(s)] = True
                return s
        s = _new_session(key)
        _busy[id(s)] = True
        _pool.append((s, key))
        while len(_pool) > POOL_MAX:
            for old, ok in list(_pool):
                if not _busy.get(id(old)):
                    _pool.remove((old, ok))
                    _drop(old)
                    break
            else:
                break
        return s


def release_session(s):
    with _pool_lock:
        if any(x is s for x, _ in _pool):
            _busy[id(s)] = False
        else:
            _drop(s)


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

    def _handle(self):
        t0 = time.time()
        sent = 0
        host = (self.headers.get("Host") or "").split(":")[0].strip().lower()
        upstream_host = HOSTS.get(host)
        if not upstream_host:
            log("未知域名 %s %s" % (host, self.path[:80]))
            self.send_error(421, "host not handled")
            return
        ips = real_ips(upstream_host)
        if not ips:
            self.send_error(502, "DoH resolve failed")
            return

        path = self.path
        for pre in ("https://" + host, "https://" + upstream_host):
            if path.startswith(pre):
                path = path[len(pre):] or "/"
                break
        if not path.startswith("/"):
            path = "/" + path
        url = "https://%s%s" % (upstream_host, path)
        body = self._read_body()

        headers = {k: v for k, v in self.headers.items() if k.lower() not in DROP_REQ}
        headers["Host"] = upstream_host
        headers["Referer"] = "https://%s%s" % (host, path)
        if self.command in ("POST", "PUT", "PATCH", "DELETE"):
            headers["Origin"] = "https://" + host

        sess = upstream_session((upstream_host, tuple(ips)))
        try:
            r = sess.request(
                self.command, url, headers=headers,
                data=body if body and self.command not in ("GET", "HEAD") else None,
                stream=True, timeout=300, allow_redirects=False,
            )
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
            sent = 0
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


def build_server():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(os.path.join(CERT_DIR, "chain.pem"), os.path.join(CERT_DIR, "leaf.key.pem"))
    httpd = ThreadingHTTPServer(("127.0.0.1", LISTEN_PORT), Gateway)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    httpd.daemon_threads = True
    return httpd


def main():
    for up in set(HOSTS.values()):
        real_ips(up)
    try:
        httpd = build_server()
    except OSError as e:
        print("443 绑定失败：", e)
        sys.exit(1)
    print("帧藏网关已监听 443，接管：%s" % ", ".join(sorted(HOSTS)))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
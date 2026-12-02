"""`web` channel: a small local HTTP server shared by the captcha and the OTP steps.

  GET  /              page: pending image/summary and a box to answer
  GET  /captcha.png   the current captcha image
  GET  /status        {"pending": "captcha"|"otp"|null, "pid", "n", "summary"}
  POST /captcha       body = digits (text, JSON {"code":..}, or form code=)
  POST /otp           body = digits OR a whole SMS text (the code is extracted)   <- SMS forwarder / webhook target

Binds to 127.0.0.1 unless INBOX_HOST says otherwise; exposing it needs INBOX_KEY (?key= or X-Key header).
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, urlparse

from .base import LENGTHS, CaptchaChannel, OtpChannel, extract_code

PAGE = """<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>کپچا / رمز پویا</title>
<style>body{font-family:Tahoma,Arial,sans-serif;max-width:420px;margin:24px auto;padding:0 16px;text-align:center}
img{max-width:100%;border:1px solid #ccc;border-radius:6px;background:#fff}
input,button{font-size:22px;padding:10px;width:100%;box-sizing:border-box;margin-top:10px;text-align:center}
pre{white-space:pre-wrap;text-align:right;background:#f4f4f4;border-radius:6px;padding:10px;font:15px Tahoma,Arial,sans-serif}
.idle{color:#777}</style>
<div id="app"></div>
<script>
const KEY = new URLSearchParams(location.search).get('key') || '';
const q = KEY ? '?key=' + encodeURIComponent(KEY) : '';
let shown = '';
async function tick() {
  try {
    const s = await (await fetch('/status' + q)).json();
    const sig = (s.pending || '') + '|' + (s.pid || '') + '|' + (s.n || 0);
    if (sig === shown) return;
    shown = sig;
    const app = document.getElementById('app');
    if (!s.pending) { app.innerHTML = '<p class="idle">منتظر درخواست...</p>'; return; }
    const label = s.pending === 'captcha' ? 'کپچا' : 'رمز پویا';
    const img = s.pending === 'captcha' ? '<img src="/captcha.png' + q + (q ? '&' : '?') + 't=' + (s.n||0) + '">' : '';
    app.innerHTML = '<h3>' + label + ' - پرداخت ' + (s.pid || '') + '</h3><pre id="sum"></pre>' + img +
      '<form id="f"><input id="code" inputmode="numeric" autocomplete="off" autofocus placeholder="' + label + '">' +
      '<button>ارسال</button></form><p id="msg"></p>';
    document.getElementById('sum').textContent = s.summary || '';
    document.getElementById('sum').style.display = s.summary ? '' : 'none';
    document.getElementById('f').onsubmit = async (e) => {
      e.preventDefault();
      const r = await fetch('/' + s.pending + q, {method: 'POST', body: document.getElementById('code').value});
      document.getElementById('msg').textContent = r.ok ? 'ارسال شد' : 'نامعتبر';
    };
  } catch (e) {}
}
setInterval(tick, 1500); tick();
</script></html>"""


class LocalWeb:
    def __init__(self, host: str, port: int, key: str = ""):
        self.host, self.port, self.key = host, port, key
        self._lock = threading.Lock()
        self._items = {"captcha": None, "otp": None}   # kind -> (raw text, received_at)
        self._pending = None
        self._png = None
        self._n = 0
        self._server = None
        self.captcha = _WebCaptcha(self)
        self.otp = _WebOtp(self)

    # -- state used by the channels
    def _show(self, kind: str, pid: str, summary: str, png: Optional[bytes] = None) -> None:
        with self._lock:
            self._n += 1
            self._pending = {"kind": kind, "pid": pid, "n": self._n, "summary": summary}
            if png is not None:
                self._png = png

    def _hide(self, kind: str, pid: str) -> None:
        with self._lock:
            if self._pending and self._pending["kind"] == kind and self._pending["pid"] == pid:
                self._pending = None

    def _latest(self, kind: str, since: float) -> Optional[str]:
        with self._lock:
            it = self._items[kind]
            return it[0] if it and it[1] > since else None

    def put(self, kind: str, raw: str) -> None:
        with self._lock:
            self._items[kind] = (raw, time.time())

    # -- server
    def start(self) -> None:
        web = self

        class H(BaseHTTPRequestHandler):
            def _auth(self) -> bool:
                if not web.key:
                    return True
                given = parse_qs(urlparse(self.path).query).get("key", [""])[0] or self.headers.get("X-Key", "")
                return given == web.key

            def _send(self, code, body=b"", ctype="text/plain; charset=utf-8"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = urlparse(self.path).path
                if path == "/":
                    return self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
                if not self._auth():
                    return self._send(403)
                if path == "/status":
                    with web._lock:
                        p = dict(web._pending or {})
                    return self._send(200, json.dumps({"pending": p.get("kind"), "pid": p.get("pid"), "n": p.get("n"),
                                                       "summary": p.get("summary", "")}).encode(), "application/json")
                if path == "/captcha.png" and web._png:
                    return self._send(200, web._png, "image/png")
                self._send(404)

            def do_POST(self):
                if not self._auth():
                    return self._send(403)
                kind = urlparse(self.path).path.lstrip("/")
                if kind not in LENGTHS:
                    return self._send(404)
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8", "replace")
                ctype = self.headers.get("Content-Type", "")
                if "json" in ctype or body.lstrip().startswith("{"):
                    try:
                        d = json.loads(body)
                        body = d.get("code") or d.get("otp") or d.get("captcha") or d.get("message") or d.get("text") or ""
                    except Exception:
                        pass
                elif "x-www-form-urlencoded" in ctype and "code=" in body:
                    body = parse_qs(body).get("code", [""])[0]
                if not extract_code(body, kind):
                    return self._send(400)
                web.put(kind, body)
                self._send(204)

            def log_message(self, *a):  # keep codes out of console logs
                pass

        self._server = ThreadingHTTPServer((self.host, self.port), H)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()


class _WebCaptcha(CaptchaChannel):
    name = "web"

    def __init__(self, web: LocalWeb):
        self.web = web

    def submit(self, req) -> None:
        self.web._show("captcha", req.pid, req.summary, req.png)

    def poll(self, req) -> Optional[str]:
        return self.web._latest("captcha", req.created)

    def close(self, req) -> None:
        self.web._hide("captcha", req.pid)


class _WebOtp(OtpChannel):
    name = "web"

    def __init__(self, web: LocalWeb):
        self.web = web

    def prepare(self, req) -> None:
        self.web._show("otp", req.pid, req.summary)

    def poll(self, req) -> Optional[str]:
        return self.web._latest("otp", req.created)

    def close(self, req) -> None:
        self.web._hide("otp", req.pid)

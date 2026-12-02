"""HttpMessenger against a fake HTTP endpoint on localhost (no network).

  python tests/test_http_messenger.py
"""
import base64
import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autopay.channels import build_services  # noqa: E402
from autopay.channels.http_messenger import HttpMessenger  # noqa: E402

results = []


def check(name, cond, extra=""):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {name} {extra if not cond else ''}")


STATE = {"sent": [], "text": "48261", "fail_once": False}


class FakeHttpService(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.headers.get("X-API-Key") != "SECRET_KEY":
            self._reply(401, {"success": False, "error": "missing or invalid key", "code": "invalid_api_key"})
            return
        if STATE["fail_once"]:
            STATE["fail_once"] = False
            self._reply(503, {"success": False, "error": "quota exhausted", "code": "quota_exhausted"}, {"Retry-After": "1"})
            return
        if "image_base64" not in body:
            self._reply(422, {"success": False, "error": "no image", "code": "invalid_image"})
            return
        STATE["sent"].append(body)
        self._reply(200, {"success": True, "text": STATE["text"]})

    def _reply(self, status: int, data: dict, extra_headers=None):
        raw = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)


srv = HTTPServer(("127.0.0.1", 8796), FakeHttpService)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = "http://127.0.0.1:8796/solve/"

try:
    # 1. Non-local http:// rejected
    try:
        HttpMessenger("default", "http://example.com/solve/", "SECRET_KEY")
        check("non-local http:// URL is rejected", False)
    except ValueError:
        check("non-local http:// URL is rejected", True)

    # 2. Image upload, header auth, and immediate answer retrieval
    m = HttpMessenger("default", URL, "SECRET_KEY")
    png = Path(tempfile.mkdtemp()) / "cap.png"
    png.write_bytes(b"PNG_DATA")
    b1 = m.baseline()
    ref = m.send_image(png, "ignored caption")
    check("sends base64 image and receives message_id",
          base64.b64decode(STATE["sent"][-1]["image_base64"]) == b"PNG_DATA" and ref == "1")
    check("newer_text returns result matching reply_to", m.newer_text(b1, reply_to=ref) == "48261")
    check("wrong reply_to is ignored", m.newer_text(b1, reply_to="999") is None)

    # 3. Retry on 503 with Retry-After
    STATE["fail_once"] = True
    STATE["text"] = "91504"
    b2 = m.baseline()
    ref2 = m.send_image(png, "")
    check("retries on 503 and returns text", m.newer_text(b2, reply_to=ref2) == "91504")

    # 4. End-to-end CaptchaService + build_services
    shots = Path(tempfile.mkdtemp())
    cfg = SimpleNamespace(
        captcha_channels="messenger", otp_channels="remote", messenger="http",
        messenger_to="555", bale_token="", bale_image_as="file",
        http_messenger_url=URL, http_messenger_key="SECRET_KEY", http_messenger_to="default",
        remote_otp_url="http://127.0.0.1:9", remote_otp_key="K",
        shots_dir=shots, captcha_caption="0", captcha_reply_only=True,
    )
    svc = build_services(cfg)
    STATE["text"] = "73920"
    check("end-to-end CaptchaService solve via build_services",
          svc.captcha.solve("p1", b"IMG", "SUM", 5) == "73920")
finally:
    srv.shutdown()

print(f"\n{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)
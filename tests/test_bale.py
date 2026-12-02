"""BaleMessenger against a fake Bale bot API on localhost (no real Bale, no network).

  python tests/test_bale.py
"""
import json
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autopay.channels.bale import BaleMessenger  # noqa: E402
from autopay.channels.base import CaptchaService, OtpService  # noqa: E402
from autopay.channels.messenger import MessengerCaptcha, MessengerOtp  # noqa: E402

results = []


def check(name, cond, extra=""):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {name} {extra if not cond else ''}")


STATE = {"updates": [], "sent": [], "next": 100}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        method = self.path.rsplit("/", 1)[-1]
        if "/botTOKEN123/" not in self.path:
            out = {"ok": False, "description": "bad token"}
        elif method == "getUpdates":
            out = {"ok": True, "result": STATE["updates"]}
        elif method == "sendMessage":
            STATE["sent"].append(("text", json.loads(body)))
            out = {"ok": True, "result": {"message_id": 1}}
        elif method in ("sendDocument", "sendPhoto"):
            STATE["sent"].append((method, body))
            out = {"ok": True, "result": {"message_id": 77}}
        else:
            out = {"ok": False, "description": "unknown method"}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def say(chat, text, reply_to=None):
    STATE["next"] += 1
    m = {"chat": {"id": chat}, "text": text}
    if reply_to is not None:
        m["reply_to_message"] = {"message_id": reply_to}
    STATE["updates"].append({"update_id": STATE["next"], "message": m})


srv = HTTPServer(("127.0.0.1", 8798), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
API = "http://127.0.0.1:8798"
try:
    say(555, "old answer 11111")
    m = BaleMessenger("555", "TOKEN123", api=API, local_config=Path("/nonexistent"))
    check("numeric chat id needs no contacts file", m.chat_id() == 555)
    base = m.baseline()
    check("baseline = newest update of the chat", base == STATE["next"])
    check("nothing newer yet", m.newer_text(base) is None)
    say(999, "from another chat 22222")                       # must be ignored
    time.sleep(1.05)
    check("messages from other chats are ignored", m.newer_text(base) is None)
    say(555, "کد 33333")
    time.sleep(1.05)
    check("a new message from the chat is returned", m.newer_text(base) == "کد 33333")
    m.send_text("hello")
    check("send_text hits sendMessage with the chat id", STATE["sent"][-1] == ("text", {"chat_id": 555, "text": "hello"}))
    png = Path(tempfile.mkdtemp()) / "c.png"
    png.write_bytes(b"PNGDATA")
    m.send_image(png, "SUMMARY cap")
    ref = m.send_image(png, "SUMMARY cap")
    kind, body = STATE["sent"][-1]
    check("image goes as a document by default, with caption and bytes", kind == "sendDocument" and b"SUMMARY cap" in body and b"PNGDATA" in body)
    check("send_image returns the id of the sent message", ref == 77)
    b2 = m.baseline()
    say(555, "88888")                                          # plain message in the chat
    say(555, "99999", reply_to=5)                              # reply to another message
    say(555, "۴۲۴۲۴", reply_to=77)                             # reply to the captcha message
    time.sleep(1.05)
    check("reply_to: only the reply to the captcha message is returned", m.newer_text(b2, reply_to=77) == "۴۲۴۲۴")
    check("without reply_to the newest message wins (old behaviour)", m.newer_text(b2) == "۴۲۴۲۴")
    check("a reply to a different message is not accepted", m.newer_text(b2, reply_to=999) is None)
    mp = BaleMessenger("555", "TOKEN123", image_as="photo", api=API, local_config=Path("/nonexistent"))
    ref_p = mp.send_image(png, "content: sadad-payment")
    kind_p, body_p = STATE["sent"][-1]
    check("image_as=photo goes through sendPhoto with the caption, and still returns the message id",
          kind_p == "sendPhoto" and b'name="photo"' in body_p and b"content: sadad-payment" in body_p and b"PNGDATA" in body_p and ref_p == 77)
    check("any other image_as value falls back to a document", (BaleMessenger("555", "TOKEN123", image_as="x", api=API).image_as == "file"))
    try:
        BaleMessenger("555", "WRONG", api=API).send_text("x")
        check("a failed send raises (the channel is skipped, others continue)", False)
    except RuntimeError:
        check("a failed send raises (the channel is skipped, others continue)", True)

    # through the generic channels
    shots = Path(tempfile.mkdtemp())
    m2 = BaleMessenger("555", "TOKEN123", api=API, local_config=Path("/nonexistent"))
    cap = CaptchaService([MessengerCaptcha(m2, shots, every=0.3)])
    threading.Timer(1.5, lambda: say(555, "۴۸۲۶۱")).start()
    check("captcha end to end through the Bale API", cap.solve("b1", b"PNGDATA", "پذیرنده: تست", 8) == "48261")
    m3 = BaleMessenger("555", "TOKEN123", api=API, local_config=Path("/nonexistent"))
    otp = OtpService([MessengerOtp(m3, every=0.3)])
    threading.Timer(1.5, lambda: say(555, "رمز 2989361")).start()
    check("OTP end to end through the Bale API (old messages ignored)", otp.wait("b2", lambda: None, 8) == "2989361")
finally:
    srv.shutdown()

print(f"\n{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)

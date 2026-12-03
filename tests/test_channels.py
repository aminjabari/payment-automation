"""CaptchaService / OtpService rules with fake channels, plus the file/web OTP channels. No browser, no network.

  python tests/test_channels.py
"""
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autopay.channels.base import (CaptchaChannel, CaptchaService, OtpChannel, OtpService,  # noqa: E402
                                   extract_code)
from autopay.channels.file_otp import FileOtp  # noqa: E402
from autopay.channels.local_web import LocalWeb  # noqa: E402

results = []


def check(name, cond, extra=""):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {name} {extra if not cond else ''}")


class FakeCap(CaptchaChannel):
    def __init__(self, name, answer=None, after=0.0, boom_submit=False):
        self.name, self.answer, self.after, self.boom = name, answer, after, boom_submit
        self.closed = self.submitted = False
        self.t0 = None
        self.summary = None

    def submit(self, req):
        if self.boom:
            raise RuntimeError("channel down")
        self.submitted, self.t0, self.summary = True, time.time(), req.summary

    def poll(self, req):
        return self.answer if self.answer and time.time() - self.t0 >= self.after else None

    def close(self, req):
        self.closed = True


class FakeOtp(OtpChannel):
    def __init__(self, name, log, sms=None, after=0.0, boom_poll=False):
        self.name, self.log, self.sms, self.after, self.boom = name, log, sms, after, boom_poll
        self.t0 = None

    def prepare(self, req):
        self.log.append(f"prepare:{self.name}")
        self.t0 = time.time()

    def poll(self, req):
        if self.boom:
            raise RuntimeError("poll failed")
        return self.sms if self.sms and time.time() - self.t0 >= self.after else None


print("extract_code")
check("whole SMS", extract_code("رمز پویا شما: ۱۲۳۴۵۶ معتبر تا ...", "otp") == "123456")
check("too short / too long ignored", extract_code("12", "otp") is None and extract_code("123456789", "otp") is None)
check("captcha 5 digits", extract_code("۱۲۳۴۵", "captcha") == "12345")
check("None-safe", extract_code(None, "otp") is None)
REAL_SMS = chr(10).join(["بانک خاورمیانه", "خرید", "استعلام مدرک تح", "مبلغ 1,000,000", "رمز 2989361"])  # real Sadad SMS layout (2026-11-29)
check("real bank SMS: the number after رمز", extract_code(REAL_SMS, "otp") == "2989361")
check("last رمز wins; unseparated amount before it ignored", extract_code("مبلغ 1000000 رمز 2989361", "otp") == "2989361"
      and extract_code("رمز 1111111 مبلغ 1000000 رمز 2989361", "otp") == "2989361")
check("amount with separators is never a code", extract_code("مبلغ 1,000,000", "otp") is None)

print("CaptchaService")
a, b = FakeCap("a", "11111", after=0.6), FakeCap("b", "22222", after=0.1)
check("first valid answer wins, summary delivered", CaptchaService([a, b]).solve("p", b"x", "SUM", 3) == "22222" and b.summary == "SUM")
check("all channels closed", a.closed and b.closed)
check("timeout -> None", CaptchaService([FakeCap("c")]).solve("p", b"x", "", 1) is None)
dead, ok = FakeCap("d", boom_submit=True), FakeCap("e", "33333")
check("a broken channel does not stop the others", CaptchaService([dead, ok]).solve("p", b"x", "", 2) == "33333")
check("all channels broken -> None quickly", (lambda t: CaptchaService([FakeCap("f", boom_submit=True)]).solve("p", b"x", "", 5) is None
                                              and time.time() - t < 1)(time.time()))
check("garbage answer ignored", CaptchaService([FakeCap("g", "abc")]).solve("p", b"x", "", 1) is None)

print("Non-numeric reply = 'send another captcha' (person's chat only)")
from autopay.channels.base import UNREADABLE  # noqa: E402
from autopay.channels.messenger import Messenger, MessengerCaptcha  # noqa: E402


class SkipCap(FakeCap):
    allow_skip = True


check("allow_skip channel + non-numeric answer -> UNREADABLE (immediately, not a timeout)",
      (lambda t: CaptchaService([SkipCap("s", "نمیشه خوند")]).solve("p", b"x", "", 5) == UNREADABLE
       and time.time() - t < 2)(time.time()))
check("allow_skip channel + a numeric answer is still the answer", CaptchaService([SkipCap("s", "کد ۴۸۲۶۱")]).solve("p", b"x", "", 3) == "48261")
check("a channel without allow_skip ignores a non-numeric answer (waits, then None)",
      CaptchaService([FakeCap("n", "نمیشه خوند")]).solve("p", b"x", "", 1) is None)

OTHER = "__x__"
if True:
    # MessengerCaptcha + a person's chat (human_chat) + reply_only
    class HumanChat(Messenger):
        name = "humanchat"
        human_chat = True

        def __init__(self):
            self.inbox, self.n, self.sent = [], 0, 0

        def say(self, text, reply_to=None):
            self.n += 1
            self.inbox.append((self.n, text, reply_to))

        def send_text(self, text):
            pass

        def send_image(self, path, caption):
            self.sent += 1
            return 2000 + self.sent

        def baseline(self):
            return max((i for i, _, _ in self.inbox), default=0)

        def newer_text(self, baseline, reply_to=None):
            for i, t, r in reversed(self.inbox):
                if i > baseline and (reply_to is None or r == reply_to):
                    return t
            return None

    class BotChat(HumanChat):
        human_chat = False          # e.g. an HTTP service: never treated as a person typing "send another"

    sh = Path(tempfile.mkdtemp())
    hc = HumanChat()
    cap_h = MessengerCaptcha(hc, sh, every=0.1, caption="c", reply_only=True)
    check("person's chat + reply_only enables skip; reply_only off does not",
          cap_h.allow_skip is True and MessengerCaptcha(hc, sh, caption="c", reply_only=False).allow_skip is False)
    threading.Timer(0.3, lambda: hc.say("نمیشه بخونم", reply_to=2001)).start()
    check("a non-numeric REPLY to the captcha message -> UNREADABLE", CaptchaService([cap_h]).solve("h1", b"x", "", 4) == UNREADABLE)
    threading.Timer(0.3, lambda: hc.say("سلام به همه")).start()           # chatter, not a reply
    check("chatter that is not a reply is ignored", CaptchaService([cap_h]).solve("h2", b"x", "", 1.2) is None)
    threading.Timer(0.3, lambda: hc.say("۱۲۳۴۵", reply_to=2003)).start()
    check("a numeric reply is still the answer", CaptchaService([cap_h]).solve("h3", b"x", "", 4) == "12345")
    bc = BotChat()
    cap_b = MessengerCaptcha(bc, sh, every=0.1, caption="c", reply_only=True)
    threading.Timer(0.3, lambda: bc.say("no text detected", reply_to=2001)).start()
    check("a messenger that is not a person's chat never turns a non-numeric reply into 'send another'",
          cap_b.allow_skip is False and CaptchaService([cap_b]).solve("b1", b"x", "", 1.2) is None)

print("OtpService")
log = []
svc = OtpService([FakeOtp("a", log), FakeOtp("b", log, sms="کد 987654", after=0.2)])
code = svc.wait("p", lambda: log.append("trigger"), 3)
check("prepare on every channel BEFORE trigger", log[:3] == ["prepare:a", "prepare:b", "trigger"], str(log))
check("code extracted from the SMS text", code == "987654")
check("timeout -> None", OtpService([FakeOtp("c", [])]).wait("p", lambda: None, 1) is None)
check("a channel whose poll raises is skipped",
      OtpService([FakeOtp("d", [], boom_poll=True), FakeOtp("e", [], sms="55555")]).wait("p", lambda: None, 2) == "55555")


class Refuse(Exception):
    pass


def bad_trigger():
    raise Refuse()


try:
    OtpService([FakeOtp("f", [])]).wait("p", bad_trigger, 2)
    check("trigger exception propagates to the caller", False)
except Refuse:
    check("trigger exception propagates to the caller", True)

print("FileOtp (freshness)")
tmp = Path(tempfile.mkdtemp()) / "otp.txt"
tmp.write_text("111111", encoding="utf-8")
time.sleep(0.05)
check("file older than the request is ignored", OtpService([FileOtp(tmp)]).wait("p", lambda: None, 1) is None)
threading.Timer(0.4, lambda: tmp.write_text("کد: 222222", encoding="utf-8")).start()
check("file written after the request is used", OtpService([FileOtp(tmp)]).wait("p", lambda: None, 3) == "222222")

print("LocalWeb OTP endpoint")
web = LocalWeb("127.0.0.1", 8772)
web.start()
try:
    def post(path, body):
        return urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:8772{path}", body, method="POST"), timeout=2).status
    post("/otp", "رمز قدیمی 444444".encode())          # arrives before any request
    check("old SMS ignored", OtpService([web.otp]).wait("p", lambda: None, 1) is None)
    threading.Timer(0.4, lambda: post("/otp", "رمز پویا: 555555".encode())).start()
    check("whole forwarded SMS accepted (webhook)", OtpService([web.otp]).wait("p", lambda: None, 3) == "555555")
    try:
        post("/otp", b"no digits here")
        check("SMS without a code -> 400", False)
    except urllib.error.HTTPError as e:
        check("SMS without a code -> 400", e.code == 400)
finally:
    web.stop()

print("Messenger channels (any messenger) with a fake messenger")
from types import SimpleNamespace  # noqa: E402
from autopay.channels import build_services  # noqa: E402
from autopay.channels.messenger import (Messenger, MessengerCaptcha, MessengerNotifier, MessengerOtp)  # noqa: E402


class FakeMessenger(Messenger):
    name = "fakechat"

    def __init__(self):
        self.inbox, self.texts, self.images, self.n = [], [], [], 0     # inbox: (id, text, id of the message replied to)
        self.sent_ids = 0

    def say(self, text, reply_to=None):   # a person writes in the chat (optionally replying to a message)
        self.n += 1
        self.inbox.append((self.n, text, reply_to))

    def send_text(self, text):
        self.texts.append(text)

    def send_image(self, path, caption):
        self.images.append((Path(path).read_bytes(), caption))
        self.sent_ids += 1
        return 1000 + self.sent_ids

    def baseline(self):
        return max((i for i, _, _ in self.inbox), default=0)

    def newer_text(self, baseline, reply_to=None):
        for i, t, r in reversed(self.inbox):
            if i > baseline and (reply_to is None or r == reply_to):
                return t
        return None


fm = FakeMessenger()
fm.say("12345")                                                       # an old answer, before the request
shots = Path(tempfile.mkdtemp())
cap = CaptchaService([MessengerCaptcha(fm, shots, every=0.1)])
check("old chat message is not taken as the answer", cap.solve("m1", b"PNGDATA", "SUMMARY", 1) is None)
check("image sent with the payment summary in the caption", fm.images and fm.images[0][0] == b"PNGDATA" and "SUMMARY" in fm.images[0][1])
threading.Timer(0.5, lambda: fm.say("۴۸۲۶۱")).start()
check("a reply sent after the request is the answer", cap.solve("m2", b"PNGDATA", "S", 4) == "48261")
check("channel is named after the messenger (for logs)", MessengerCaptcha(fm, shots).name == "fakechat")
fm.images.clear()
bare = CaptchaService([MessengerCaptcha(fm, shots, every=0.1, caption="")])
bare.solve("m9", b"PNGDATA", "SUMMARY", 0.5)
check("CAPTCHA_CAPTION empty: the image is sent alone (empty caption, no summary text)",
      fm.images and fm.images[0][0] == b"PNGDATA" and fm.images[0][1] == "")
fm.images.clear()
CaptchaService([MessengerCaptcha(fm, shots, every=0.1, caption="content: sadad-payment-captcha")]).solve("m10", b"PNGDATA", "SUMMARY", 0.5)
check("a literal CAPTCHA_CAPTION is sent exactly, without the payment summary",
      fm.images and fm.images[0][1] == "content: sadad-payment-captcha")

# reply-only: in a busy group only a reply to the captcha message is an answer
grp = FakeMessenger()
grp.say("12345")                                              # chatter before the request
rc = CaptchaService([MessengerCaptcha(grp, shots, every=0.1, caption="content: x", reply_only=True)])
threading.Timer(0.3, lambda: grp.say("99999")).start()         # a number, but NOT a reply
check("reply-only: a number that is not a reply is ignored", rc.solve("g1", b"PNG", "", 1.2) is None)
threading.Timer(0.3, lambda: grp.say("77777")).start()         # not a reply
threading.Timer(0.6, lambda: grp.say("۳۳۳۳۳", reply_to=1002)).start()   # a reply to the 2nd captcha message sent (id 1002)
check("reply-only: a reply to the captcha message is the answer", rc.solve("g2", b"PNG", "", 4) == "33333")
grp.say("55555", reply_to=1)                                   # a reply to some OTHER message
check("reply-only: a reply to another message is ignored", rc.solve("g3", b"PNG", "", 1.2) is None)
fo = FakeMessenger()
fo.say("رمز 111111")
otp = OtpService([MessengerOtp(fo, every=0.1)])
threading.Timer(0.5, lambda: fo.say("بانک\nمبلغ 1,000,000\nرمز 2989361")).start()
check("OTP: old message ignored, forwarded SMS after the trigger used",
      otp.wait("m3", lambda: None, 4) == "2989361" and any("m3" in t for t in fo.texts))
note = FakeMessenger()
MessengerNotifier(note).notify("PAID")
check("notifier sends the result text", note.texts == ["PAID"])
base_cfg = dict(captcha_channels="messenger", otp_channels="fakechat", messenger="fakechat", messenger_to="chat1",
                otp_host="127.0.0.1", otp_port=8799, inbox_key="", shots_dir=shots, otp_file=Path("x"),
                remote_otp_url="", remote_otp_key="")
made_for = []
registry = {"fakechat": lambda cfg, to: (made_for.append(to), FakeMessenger())[1]}
svc = build_services(SimpleNamespace(**base_cfg), registry)
check("a new messenger is just a registry entry (captcha, otp and notifier built from it)",
      [c.name for c in svc.captcha.channels] == ["fakechat"] and [c.name for c in svc.otp.channels] == ["fakechat"]
      and isinstance(svc.notifier, MessengerNotifier) and made_for == ["chat1"])
try:
    build_services(SimpleNamespace(**dict(base_cfg, messenger_to="")), registry)
    check("a messenger channel without a chat is refused", False)
except SystemExit:
    check("a messenger channel without a chat is refused", True)
try:
    build_services(SimpleNamespace(**dict(base_cfg, messenger="nope", captcha_channels="messenger")), registry)
    check("unknown messenger name is refused", False)
except SystemExit:
    check("unknown messenger name is refused", True)

print("RemoteOtp vs the real tools-hub/payment-otp server (local port)")
SERVER = Path(__file__).resolve().parent.parent.parent / "tools-hub" / "payment-otp" / "server.py"
if SERVER.exists():
    import os
    import subprocess
    W, R = "w" * 20, "r" * 20
    env = dict(os.environ, WRITE_KEY=W, READ_KEY=R, PORT="8793")
    proc = subprocess.Popen([sys.executable, str(SERVER)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        from autopay.channels.remote_otp import RemoteOtp  # noqa: E402
        base = "http://127.0.0.1:8793"
        for _ in range(30):
            try:
                urllib.request.urlopen(base + "/health", timeout=1)
                break
            except Exception:
                time.sleep(0.2)

        def sms(text, key=W):
            return urllib.request.urlopen(urllib.request.Request(f"{base}/sms?key={key}", text.encode("utf-8"), method="POST"), timeout=3).status

        sms("رمز قدیمی 444444")                                   # arrives before the request
        check("SMS from before the request is ignored", OtpService([RemoteOtp(base, R, every=0.2)]).wait("p", lambda: None, 1.5) is None)
        threading.Timer(0.5, lambda: sms(REAL_SMS.replace("2989361", "5555555"))).start()
        check("real SMS layout posted after the request is used (code, not the amount)",
              OtpService([RemoteOtp(base, R, every=0.2)]).wait("p", lambda: None, 4) == "5555555")
        check("wrong read key -> channel silent, no crash", OtpService([RemoteOtp(base, "x" * 20, every=0.2)]).wait("p", lambda: None, 1.5) is None)
        try:
            sms("123456", key=R)
            check("read key cannot post", False)
        except urllib.error.HTTPError as e:
            check("read key cannot post", e.code == 403)
    finally:
        proc.terminate()
    check("unreachable server -> channel off, others still work",
          OtpService([RemoteOtp("http://127.0.0.1:9", R, every=0.1, timeout=1), FakeOtp("z", [], sms="88888")]).wait("p", lambda: None, 2) == "88888")
else:
    print("  (skipped: tools-hub/payment-otp/server.py not found)")

print(f"\n{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)

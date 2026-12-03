"""End-to-end test against the local mock gateway. No real card or money.

  python tests/run_e2e.py

A "phone simulator" thread plays the human: it answers the captcha (reading the
answer from the mock bank, since a test cannot read an image) and forwards the
fake SMS OTP, both through the automation's real HTTP endpoints.
"""
import csv
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = ROOT / "tests" / "tmp"
TMP.mkdir(exist_ok=True)
PY = sys.executable
OTP_PORT = 8766
MOCK_PORTS = (5055, 5056, 5057)

# The mock gateway's own fake test values (see mock/app.py) -- not a real card.
FAKE = dict(CARD_NUMBER="6037991111111111", CARD_CVV2="123", CARD_EXP_MONTH="12", CARD_EXP_YEAR="30")
results = []


def check(name, cond, extra=""):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {name} {extra if not cond else ''}")


def http(url, data=None, timeout=2):
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET")
    return urllib.request.urlopen(req, timeout=timeout).read()


def start_mock(port, tamper=False, captcha_at_otp=False):
    env = dict(os.environ, MOCK_PORT=str(port))
    if tamper:
        env["MOCK_TAMPER"] = "1"
    if captcha_at_otp:
        env["MOCK_CAPTCHA_AT_OTP"] = "1"
    p = subprocess.Popen([PY, str(ROOT / "mock" / "app.py")], env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            http(f"http://127.0.0.1:{port}/__orders", timeout=1)
            return p
        except Exception:
            time.sleep(0.2)
    p.kill()
    raise SystemExit("mock did not start")


class Phone(threading.Thread):
    """The human: answers captcha and forwards SMS OTP."""
    def __init__(self):
        super().__init__(daemon=True)
        self.otp_on = True
        self.captcha_mode = "right"       # right | wrong | silent | wrong_first (first captcha of each payment wrong)
        self.asked = set()
        self.stop = False
        self.sms = ROOT / "mock" / "sms_outbox.txt"
        self.seen_sms = 0
        self.last_n = 0

    def answer_captcha(self):
        try:
            s = json.loads(http(f"http://127.0.0.1:{OTP_PORT}/status"))
        except Exception:
            return
        if s.get("pending") is None:
            self.last_n = None            # new pay.py process restarts the counter
        if s.get("pending") != "captcha" or (s.get("pid"), s.get("n")) == self.last_n                 or self.captcha_mode == "silent":
            return
        self.last_n = (s.get("pid"), s.get("n"))
        try:
            http(f"http://127.0.0.1:{OTP_PORT}/captcha.png")        # the image must be downloadable
        except Exception:
            return
        answer = "00000"
        first = s.get("pid") not in self.asked
        self.asked.add(s.get("pid"))
        if self.captcha_mode == "right" or (self.captcha_mode == "wrong_first" and not first):
            for port in MOCK_PORTS:
                try:
                    orders = json.loads(http(f"http://127.0.0.1:{port}/__orders"))
                except Exception:
                    continue
                pend = [o for o in orders.values() if o["status"] == "PENDING"]
                if pend:
                    answer = pend[-1]["captcha"]
        time.sleep(0.5)
        http(f"http://127.0.0.1:{OTP_PORT}/captcha", answer.encode())

    def forward_otp(self):
        if not (self.otp_on and self.sms.exists()):
            return
        lines = self.sms.read_text(encoding="utf-8").splitlines()
        for line in lines[self.seen_sms:]:
            self.seen_sms = len(lines)
            time.sleep(0.8)
            try:
                http(f"http://127.0.0.1:{OTP_PORT}/otp", line.split("\t")[-1].encode("utf-8"))
            except Exception:
                pass

    def run(self):
        while not self.stop:
            self.answer_captcha()
            self.forward_otp()
            time.sleep(0.2)


def write_csv(name, rows):
    path = TMP / name
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "name", "dest_card", "amount"])
        w.writerows(rows)
    return path


def run_pay(csv_path, port, ledger, card=None, otp_timeout=30, captcha_timeout=30, args=(), extra=None):
    env = dict(os.environ, PROFILE="mock", SITE_URL=f"http://127.0.0.1:{port}/",
               OTP_PORT=str(OTP_PORT), OTP_TIMEOUT=str(otp_timeout),
               CAPTCHA_TIMEOUT=str(captcha_timeout), MESSENGER_TO="", CAPTCHA_CHANNELS="web", OTP_CHANNELS="web",
               LEDGER=str(ledger), SHOTS_DIR=str(TMP / "shots"), **(card or FAKE), **(extra or {}))
    r = subprocess.run([PY, str(ROOT / "pay.py"), str(csv_path), "--headless", *args],
                       env=env, capture_output=True, text=True, encoding="utf-8", cwd=ROOT, timeout=240)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def states(path):
    if not Path(path).exists():
        return []
    return [(j["id"], j["state"]) for j in map(json.loads, Path(path).read_text(encoding="utf-8").splitlines())]


def sms_count():
    f = ROOT / "mock" / "sms_outbox.txt"
    return len(f.read_text(encoding="utf-8").splitlines()) if f.exists() else 0


def main():
    for f in list(TMP.glob("*.jsonl")) + list((TMP / "shots").glob("*") if (TMP / "shots").exists() else []):
        f.unlink()
    sms = ROOT / "mock" / "sms_outbox.txt"
    if sms.exists():
        sms.unlink()
    mocks = [start_mock(5055), start_mock(5056, tamper=True), start_mock(5057, captcha_at_otp=True)]
    phone = Phone()
    phone.start()
    try:
        print("1. two payments succeed (captcha + OTP through the inbox)")
        L1 = TMP / "l1.jsonl"
        c1 = write_csv("two.csv", [("1", "Ali", "6037990000000001", "150000"),
                                   ("2", "Sara", "6037990000000002", "275000")])
        rc, out = run_pay(c1, 5055, L1)
        check("exit 0", rc == 0, out)
        check("ledger STARTED->PAID for both",
              states(L1) == [("1", "STARTED"), ("1", "PAID"), ("2", "STARTED"), ("2", "PAID")], str(states(L1)))
        orders = json.loads(http("http://127.0.0.1:5055/__orders"))
        check("bank saw 2 PAID orders with right amounts",
              sorted((o["amount"], o["status"]) for o in orders.values()) == [("150000", "PAID"), ("275000", "PAID")])
        check("card number never printed", FAKE["CARD_NUMBER"] not in out)

        print("2. re-run is blocked by ledger")
        rc, out = run_pay(c1, 5055, L1)
        check("both skipped", out.count("SKIP: already PAID") == 2 and "nothing to do" in out, out)
        check("no new orders at bank", len(json.loads(http("http://127.0.0.1:5055/__orders"))) == 2)

        print("3. dry run stops before captcha/card")
        L3 = TMP / "l3.jsonl"
        c3 = write_csv("dry.csv", [("9", "Dry", "6037990000000009", "5000")])
        n0 = sms_count()
        rc, out = run_pay(c3, 5055, L3, args=("--dry-run",))
        check("DRYRUN reported", "DRYRUN" in out, out)
        check("nothing in ledger, no OTP requested", states(L3) == [] and sms_count() == n0)

        print("3b. --stop-at captcha types the captcha but enters no card")
        rc, out = run_pay(c3, 5055, L3, args=("--stop-at", "captcha"))
        check("DRYRUN after captcha", "DRYRUN" in out and "captcha" in out, out)
        check("still no OTP requested", sms_count() == n0)

        print("3c. --stop-at otp: card entered, SMS requested and received, payment button NEVER pressed")
        paid = lambda: sum(o["status"] == "PAID" for o in json.loads(http("http://127.0.0.1:5055/__orders")).values())
        n_paid = paid()
        rc, out = run_pay(c3, 5055, L3, args=("--stop-at", "otp"))
        check("DRYRUN after the OTP arrived", "DRYRUN" in out and "OTP" in out and "NOT pressed" in out, out)
        check("an SMS was requested (card was entered)", sms_count() == n0 + 1)
        check("no STARTED/PAID in the ledger, no new PAID order at the bank",
              not [s for _, s in states(L3) if s in ("STARTED", "PAID")]
              and paid() == n_paid, f"ledger={states(L3)} paid {n_paid}->{paid()}")
        n0 = sms_count()

        print("4. amount mismatch aborts")
        L4 = TMP / "l4.jsonl"
        c4 = write_csv("tamper.csv", [("20", "Mismatch", "6037990000000020", "10000")])
        rc, out = run_pay(c4, 5056, L4)
        check("ABORTED with mismatch", "ABORTED" in out and "!= expected" in out, out)
        check("nothing STARTED, no OTP", states(L4) == [("20", "ABORTED")] and sms_count() == n0)

        print("5. missing OTP aborts safely")
        phone.otp_on = False
        L5 = TMP / "l5.jsonl"
        c5 = write_csv("noop.csv", [("30", "NoOtp", "6037990000000030", "10000")])
        rc, out = run_pay(c5, 5055, L5, otp_timeout=4)
        check("ABORTED no OTP", "no OTP received" in out, out)
        check("never STARTED", states(L5) == [("30", "ABORTED")])
        phone.otp_on = True
        time.sleep(1.5)

        print("5b. unanswered captcha aborts before any card data")
        phone.captcha_mode = "silent"
        L5b = TMP / "l5b.jsonl"
        c5b = write_csv("nocap.csv", [("31", "NoCaptcha", "6037990000000031", "10000")])
        n1 = sms_count()
        rc, out = run_pay(c5b, 5055, L5b, captcha_timeout=4)
        check("ABORTED no captcha, no OTP requested",
              "no captcha answer" in out and states(L5b) == [("31", "ABORTED")] and sms_count() == n1, out)

        print("6. wrong card is FAILED and stops the batch")
        phone.captcha_mode = "right"
        L6 = TMP / "l6.jsonl"
        c6 = write_csv("badcard.csv", [("40", "A", "6037990000000040", "10000"),
                                       ("41", "B", "6037990000000041", "10000")])
        rc, out = run_pay(c6, 5055, L6, card=dict(FAKE, CARD_NUMBER="6037991111111112"))
        check("exit 2, FAILED", rc == 2 and "FAILED" in out, out)
        check("second payment not attempted", all(i == "40" for i, _ in states(L6)), str(states(L6)))

        print("6b. wrong captcha answer is FAILED")
        phone.captcha_mode = "wrong"
        L6b = TMP / "l6b.jsonl"
        c6b = write_csv("badcap.csv", [("45", "W", "6037990000000045", "10000")])
        rc, out = run_pay(c6b, 5055, L6b)
        check("FAILED with gateway message", "FAILED" in out and "gateway message" in out, out)
        phone.captcha_mode = "right"

        print("6c. a wrong captcha at the OTP request gets a fresh captcha, then the payment completes")
        sms_before = sms_count()
        phone.captcha_mode, phone.asked = "wrong_first", set()
        L6c = TMP / "l6c.jsonl"
        c6c = write_csv("retry.csv", [("60", "R", "6037990000000060", "10000")])
        rc, out = run_pay(c6c, 5057, L6c)
        check("a new captcha was sent after the wrong one, then PAID", rc == 0 and "attempt 2/3" in out and "wrong captcha" in out and "PAID" in out, out)
        check("ledger STARTED->PAID once; exactly one SMS (none for the refused attempt)",
              states(L6c) == [("60", "STARTED"), ("60", "PAID")] and sms_count() == sms_before + 1, str(states(L6c)))

        print("6d. every captcha wrong -> ABORTED after CAPTCHA_TRIES attempts, nothing submitted")
        sms_before = sms_count()
        phone.captcha_mode = "wrong"
        L6d = TMP / "l6d.jsonl"
        c6d = write_csv("allwrong.csv", [("61", "W", "6037990000000061", "10000")])
        rc, out = run_pay(c6d, 5057, L6d, extra={"CAPTCHA_TRIES": "2"})
        check("two attempts, then ABORTED with the bank's message", "attempt 2/2" in out and "ABORTED" in out and "bank refused the OTP request" in out
              and "attempt 3" not in out, out)
        check("nothing STARTED, no SMS sent", states(L6d) == [("61", "ABORTED")] and sms_count() == sms_before, str(states(L6d)))
        phone.captcha_mode = "right"
        sys.path.insert(0, str(ROOT))
        from autopay.flow import _is_captcha_refusal
        check("only captcha refusals are retried (a card error is not)",
              _is_captcha_refusal("bank refused the OTP request: کد امنیتی اشتباه است") and not _is_captcha_refusal("اطلاعات کارت نامعتبر است"))

        print("7. interrupted payment blocks retry")
        L7 = TMP / "l7.jsonl"
        L7.write_text(json.dumps({"id": "50", "state": "STARTED", "at": "x"}) + "\n", encoding="utf-8")
        c7 = write_csv("crash.csv", [("50", "C", "6037990000000050", "10000")])
        rc, out = run_pay(c7, 5055, L7)
        check("skipped with bank-statement warning", "already STARTED" in out and "bank statement" in out, out)

        print("8. stale captcha/OTP from an earlier request is never reused")
        sys.path.insert(0, str(ROOT))
        from autopay.channels.base import CaptchaService
        from autopay.channels.local_web import LocalWeb
        web = LocalWeb("127.0.0.1", 8771)
        web.start()
        svc = CaptchaService([web.captcha])
        try:
            http("http://127.0.0.1:8771/captcha", b"11111")        # arrives before any request
            check("old captcha ignored", svc.solve("z", b"png", "", 2) is None)
            threading.Timer(0.5, lambda: http("http://127.0.0.1:8771/captcha", b"22222")).start()
            check("new captcha accepted", svc.solve("z", b"png", "", 5) == "22222")
        finally:
            web.stop()

        print("9. a reply with no number ('I cannot read it') gets a NEW captcha, in the real flow against the mock bank")
        import dataclasses
        from playwright.sync_api import sync_playwright
        from autopay.channels import Services
        from autopay.channels.base import UNREADABLE, Notifier
        from autopay.config import load
        from autopay.flow import run_payment
        from autopay.ledger import Ledger
        from autopay.profiles import PROFILES
        os.environ.update(PROFILE="mock", SITE_URL="http://127.0.0.1:5055/", LEDGER=str(TMP / "l9.jsonl"), SHOTS_DIR=str(TMP / "shots"), **FAKE)
        cfg9 = load(ROOT)
        (TMP / "l9.jsonl").unlink(missing_ok=True)

        def pending_order(dest):   # the order of THIS payment (orders of earlier tests may still be PENDING)
            orders = json.loads(http("http://127.0.0.1:5055/__orders"))
            return [o for o in orders.values() if o["status"] == "PENDING" and o["dest_card"] == dest][-1]

        class StubCaptcha:
            def __init__(self, unreadable_first, dest):
                self.calls, self.unreadable_first, self.dest = 0, unreadable_first, dest

            def solve(self, pid, png, summary, timeout):
                self.calls += 1
                if self.calls <= self.unreadable_first:
                    return UNREADABLE
                return pending_order(self.dest)["captcha"]

        class StubOtp:
            def wait(self, pid, trigger, timeout, summary=""):
                import re
                n0 = sms_count()
                trigger()
                for _ in range(40):
                    if sms_count() > n0:
                        break
                    time.sleep(0.25)
                last = (ROOT / "mock" / "sms_outbox.txt").read_text(encoding="utf-8").splitlines()[-1]
                return re.search(r"\d{5,8}", last.split("	")[-1]).group(0)

        def run9(captcha, cfg, pid, dest):
            with sync_playwright() as pw:
                try:
                    b = pw.chromium.launch(channel="msedge", headless=True)
                except Exception:
                    b = pw.chromium.launch(headless=True)
                page = b.new_page()
                out = run_payment(page, {"id": pid, "name": "S", "dest_card": dest, "amount": "10000"},
                                  PROFILES["mock"], cfg, Services(captcha, StubOtp(), Notifier()), Ledger(cfg.ledger_path), None, lambda m: None)
                b.close()
                return out

        cap_ok = StubCaptcha(1, "6037990000000070")
        out = run9(cap_ok, cfg9, "70", "6037990000000070")
        check("first reply unreadable -> a second captcha was requested and the payment completed", out.state == "PAID" and cap_ok.calls == 2, f"{out.state} {out.detail} calls={cap_ok.calls}")
        cap_bad = StubCaptcha(99, "6037990000000071")
        out = run9(cap_bad, dataclasses.replace(cfg9, captcha_tries=2), "71", "6037990000000071")
        check("unreadable on every attempt -> ABORTED after exactly 2 captchas, nothing submitted",
              out.state == "ABORTED" and "unreadable" in out.detail and cap_bad.calls == 2, f"{out.state} {out.detail} calls={cap_bad.calls}")
        rows = [json.loads(l) for l in (TMP / "l9.jsonl").read_text(encoding="utf-8").splitlines()] if (TMP / "l9.jsonl").exists() else []
        check("the unreadable run wrote no STARTED/PAID row", not [r for r in rows if r["id"] == "71"])
    finally:
        phone.stop = True
        for m in mocks:
            m.kill()
    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())

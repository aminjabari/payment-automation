"""Pay a list of people, one at a time, with guards against double payment.

  python pay.py payments.csv --dry-run          # open each page, verify amount/payee, stop
  python pay.py payments.csv --stop-at captcha  # also do the captcha with you (no card entered)
  python pay.py payments.csv                    # real run (captcha + OTP needed per payment)
  python pay.py payments.csv --only 3           # a single row by id

CSV columns:  mock profile  -> id,name,dest_card,amount
              sadad profile -> id,name,url,amount   (url = https://sadad.shaparak.ir/Purchase?Token=..., amount in rial)
"""
import argparse
import csv
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from autopay.config import load
from autopay.flow import Outcome, digits, run_payment
from autopay.channels import build_services
from autopay.ledger import Ledger
from autopay.profiles import PROFILES

ROOT = Path(__file__).parent


def result_message(r: dict, out: Outcome) -> str:
    """The Bale message that closes a payment. Contains no full card number or secrets."""
    head = {"PAID": "✅ پرداخت موفق (بانک تأیید کرد)", "FAILED": "❌ پرداخت ناموفق (بانک رد کرد)",
            "UNKNOWN": "⚠️ نتیجه نامشخص - حساب بانکی را چک کن",
            "ABORTED": "⛔ متوقف شد - پولی کم نشد"}.get(out.state, out.state)
    lines = [head, f"پرداخت {r['id']}"]
    if r.get("merchant"):
        lines.append(f"پذیرنده: {r['merchant']}")
    if str(r.get("amount", "")).isdigit():
        lines.append(f"مبلغ: {int(r['amount']):,} ریال ({int(r['amount']) // 10:,} تومان)")
    if out.ref:
        lines.append(f"شماره مرجع: {out.ref}")
    for label, value in (out.extra or {}).items():
        if value:
            lines.append(f"{label}: {value}")
    if out.detail:
        lines.append(f"توضیح: {out.detail}")
    note = {"confirmed": "بازگشت به سایت پذیرنده انجام شد.",
            "unconfirmed": "به سایت پذیرنده برگشت ولی بارگذاری صفحه‌اش تمام نشد؛ پرداخت تأیید بانک را دارد. صفحه ذخیره شد.",
            "not_left": "پس از زدن «تکمیل فرآیند خرید» از صفحه بانک خارج نشد؛ پرداخت تأیید بانک را دارد. صفحه ذخیره شد.",
            "not_pressed": "دکمه «تکمیل فرآیند خرید» زده نشد؛ پرداخت تأیید بانک را دارد."}.get(out.merchant_return or "")
    if out.state == "PAID" and note:
        lines.append(note)
    return "\n".join(lines)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Persian names on Windows consoles
    ap = argparse.ArgumentParser()
    ap.add_argument("csv", nargs="?", help="CSV of payments; omit to be asked for a single link")
    ap.add_argument("--url", help="a single Sadad payment link")
    ap.add_argument("--amount", help="amount in rial for --url; checked against the bank page (omit = taken from the page)")
    ap.add_argument("--dry-run", action="store_true", help="same as --stop-at gateway")
    ap.add_argument("--stop-at", choices=["gateway", "captcha", "otp"],
                    help="otp = enter the card, request the SMS, wait for it, then stop; the payment button is never pressed")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--only", help="run only this payment id")
    ap.add_argument("--check", action="store_true", help="validate .env card settings (shows only masked info) and exit")
    args = ap.parse_args()
    stop_at = args.stop_at or ("gateway" if args.dry_run else None)
    if args.check:
        c = load(ROOT).card
        issues = []
        if not (c.number.isdigit() and len(c.number) == 16):
            issues.append("CARD_NUMBER must be 16 digits")
        if not (c.cvv2.isdigit() and len(c.cvv2) in (3, 4)):
            issues.append("CARD_CVV2 must be 3-4 digits")
        if not (c.exp_month.isdigit() and 1 <= int(c.exp_month) <= 12):
            issues.append("CARD_EXP_MONTH must be 01-12")
        if not (c.exp_year.isdigit() and len(c.exp_year) == 2):
            issues.append("CARD_EXP_YEAR must be 2 digits")
        print(f"card ****{c.number[-4:]}  expiry {c.exp_month}/{c.exp_year}  (month/year)")
        print("OK" if not issues else "PROBLEMS: " + "; ".join(issues))
        return 0 if not issues else 1

    cfg = load(ROOT, require_card=stop_at in (None, "otp"))
    profile = PROFILES[cfg.profile]
    ledger = Ledger(cfg.ledger_path)

    if args.csv and args.csv.lower().startswith("http"):  # a link given directly after pay.py
        args.url, args.csv = args.csv, None
    if args.csv:
        with open(args.csv, encoding="utf-8-sig") as fh:
            rows = [{k.strip(): v.strip() for k, v in r.items()} for r in csv.DictReader(fh)]
    else:  # single link: from --url or pasted at the prompt
        url = (args.url or input("Paste the payment link: ")).strip().strip("\"'")
        # the amount is read from the bank page (it is part of the link); --amount makes it a hard check
        amount = digits(args.amount) if args.amount else "auto"
        # id derived from the token: the same link can never be paid twice
        rows = [{"id": "t" + url[-8:], "name": "link", "url": url, "amount": amount}]
    if args.only:
        rows = [r for r in rows if r["id"] == args.only]

    todo = []
    for r in rows:
        bad = profile.validate(r)
        if bad:
            print(f"[{r['id']}] SKIP: {bad}")
            continue
        b = ledger.blocked(r["id"])
        if b and not stop_at:
            hint = "" if b["state"] == "PAID" else " -- check your bank statement before retrying"
            print(f"[{r['id']}] SKIP: already {b['state']} at {b['at']}{hint}")
            continue
        todo.append(r)

    if not todo:
        print("nothing to do")
        return 0

    known = [int(r["amount"]) for r in todo if r["amount"].isdigit()]
    total = f"{sum(known):,}" if len(known) == len(todo) else "read from the bank page"
    print(f"\n{len(todo)} payment(s), total {total},{'from card ****' + cfg.card.number[-4:] + ', ' if stop_at in (None, 'otp') else ''}"
          f"profile {profile.name}{'  [STOP AT ' + stop_at.upper() + ']' if stop_at else ''}")
    for r in todo:
        shown = f"{int(r['amount']):,}" if r['amount'].isdigit() else 'auto'
        print(f"  {r['id']:>4}  {r['name']:<20} {profile.label(r):<22} {shown:>14}")
    services = build_services(cfg)
    services.start()
    if services.web:
        print(f"answer page: http://127.0.0.1:{cfg.otp_port}/" + (f"?key={cfg.inbox_key}" if cfg.inbox_key else "") + f"   (captcha: {cfg.captcha_channels}; otp: {cfg.otp_channels})")
    print("no separate confirmation: the OTP you send is the approval for each payment")
    exit_code = 0
    try:
        with sync_playwright() as pw:
            launch = dict(headless=args.headless)
            if cfg.browser_channel:
                launch["channel"] = cfg.browser_channel
            browser = pw.chromium.launch(**launch)
            for r in todo:
                ctx = browser.new_context(device_scale_factor=3)   # fresh cookies; sharper captcha for your phone
                page = ctx.new_page()

                def log(m, i=r["id"]):
                    print(f"[{i}] {m}")

                try:
                    out = run_payment(page, r, profile, cfg, services, ledger, stop_at, log)
                except Exception as e:  # message deliberately omits page/card content
                    last = ledger.last_state(r["id"])
                    started = bool(last and last["state"] == "STARTED")
                    out = Outcome("UNKNOWN" if started else "ABORTED", type(e).__name__)
                finally:
                    ctx.close()
                if out.state != "DRYRUN":
                    more = {k: v for k, v in (("merchant_return", out.merchant_return), ("merchant_url", out.merchant_url)) if v}
                    ledger.write(r["id"], out.state, detail=out.detail, ref=out.ref, amount=r["amount"], **more)
                    try:   # a no-op when no messenger chat is configured
                        services.notifier.notify(result_message(r, out))
                    except Exception as e:  # a failed notification must never hide the outcome
                        print(f"[{r['id']}] could not send the result to the messenger ({type(e).__name__})")
                print(f"[{r['id']}] {out.state} {out.detail} {out.ref or ''}")
                if out.state in ("UNKNOWN", "FAILED", "ABORTED") and not stop_at:
                    exit_code = 2
                    print("stopping: resolve this one before continuing the batch")
                    break
            browser.close()
    finally:
        services.stop()
    return exit_code


if __name__ == "__main__":
    sys.exit(main())

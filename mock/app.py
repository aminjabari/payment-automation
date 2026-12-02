"""Local mock of (a) a destination site and (b) a Shaparak-style bank gateway.

Everything here is fake: no real card is ever validated. It exists so the
automation in ../autopay can be exercised end to end without moving money.

Run:  python mock/app.py          (listens on http://127.0.0.1:5000)

Flow:  /  (site form)  ->  /gateway/<order>  (card + CVV2 + expiry + OTP)
       ->  /site/return/<order>  (result shown on the site)

The "SMS" the bank would send is appended to mock/sms_outbox.txt so a test
can play the role of the user's phone.
"""
import os
import random
import secrets
import time

from flask import Flask, jsonify, redirect, render_template_string, request, url_for

app = Flask(__name__)
HERE = os.path.dirname(os.path.abspath(__file__))
SMS_OUTBOX = os.path.join(HERE, "sms_outbox.txt")

# Fake test card the gateway accepts. Anything else is declined.
TEST_CARD = "6037991111111111"
TEST_CVV2 = "123"
TEST_EXP = ("12", "30")  # month, 2-digit year
OTP_TTL = 120

ORDERS = {}  # order_id -> dict

BASE_CSS = """
body{font-family:Tahoma,Arial,sans-serif;max-width:520px;margin:30px auto;padding:0 16px}
label{display:block;margin-top:12px} input,button{font-size:16px;padding:8px;width:100%;box-sizing:border-box}
.row{display:flex;gap:8px}.err{color:#b00020}.ok{color:#0a7a2f} .box{border:1px solid #ccc;padding:12px;border-radius:8px}
"""

SITE_TPL = """<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><title>سایت مقصد (آزمایشی)</title>
<style>{{css}}</style><h2>پرداخت به کارت (آزمایشی)</h2>
<form method="post" action="{{ url_for('site_pay') }}" id="site-form">
<label>نام گیرنده<input name="payee_name" id="payee_name" required></label>
<label>شماره کارت مقصد<input name="dest_card" id="dest_card" inputmode="numeric" maxlength="16" required></label>
<label>مبلغ (ریال)<input name="amount" id="amount" inputmode="numeric" required></label>
<button type="submit" id="site-submit" style="margin-top:16px">پرداخت</button></form>"""

GATEWAY_TPL = """<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><title>درگاه پرداخت (آزمایشی)</title>
<style>{{css}}</style><h2>درگاه پرداخت اینترنتی (آزمایشی)</h2>
<div class="box" id="order-info">
<div>پذیرنده: <b id="merchant">{{o.merchant}}</b></div>
<div>مبلغ: <b id="gw-amount">{{o.amount}}</b> ریال</div>
<div>شناسه سفارش: <span id="gw-order">{{oid}}</span></div></div>
<p class="err" id="gw-error">{{error}}</p>
<form method="post" id="gw-form">
<label>شماره کارت<input name="card" id="card" inputmode="numeric" maxlength="16" autocomplete="off"></label>
<label>CVV2<input name="cvv2" id="cvv2" inputmode="numeric" maxlength="4" autocomplete="off"></label>
<div class="row"><label style="flex:1">ماه انقضا<input name="exp_m" id="exp_m" maxlength="2"></label>
<label style="flex:1">سال انقضا<input name="exp_y" id="exp_y" maxlength="2"></label></div>
<label>کد امنیتی</label>
<div id="captcha-img" style="display:inline-block;padding:6px 18px;font:bold 34px monospace;letter-spacing:8px;background:#e8eef7;border:1px solid #99a;transform:skew(-6deg)">{{o.captcha}}</div>
<input name="captcha" id="captcha" inputmode="numeric" maxlength="5" autocomplete="off">
<button type="button" id="otp-request" style="margin-top:12px">دریافت رمز پویا</button>
<span id="otp-status"></span>
<label>رمز پویا<input name="otp" id="otp" inputmode="numeric" maxlength="8" autocomplete="off"></label>
<button type="submit" id="pay" style="margin-top:16px">پرداخت</button></form>
<script>
document.getElementById('otp-request').onclick = async () => {
  const r = await fetch('{{ url_for('gw_send_otp', oid=oid) }}', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({captcha: document.getElementById('captcha').value})});
  if (!r.ok) {
    const j = await r.json().catch(() => ({}));
    if (j.error) document.getElementById('gw-error').textContent = j.error;
    if (j.captcha) { document.getElementById('captcha-img').textContent = j.captcha; document.getElementById('captcha').value = ''; }
  }
  document.getElementById('otp-status').textContent = r.ok ? ' رمز ارسال شد' : ' خطا در ارسال';
};
</script>"""

RESULT_TPL = """<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><title>نتیجه پرداخت</title>
<style>{{css}}</style><h2>نتیجه پرداخت</h2>
<div class="box"><div id="result-status" class="{{'ok' if o.status=='PAID' else 'err'}}">
{{'پرداخت موفق' if o.status=='PAID' else 'پرداخت ناموفق'}}</div>
<div>گیرنده: <span id="result-payee">{{o.payee_name}}</span></div>
<div>مبلغ: <span id="result-amount">{{o.amount}}</span> ریال</div>
<div>کد رهگیری: <span id="result-ref">{{o.ref or '-'}}</span></div>
<div>شناسه سفارش: <span id="result-order">{{oid}}</span></div></div>"""


@app.get("/")
def site_home():
    return render_template_string(SITE_TPL, css=BASE_CSS)


@app.post("/pay")
def site_pay():
    amount = request.form.get("amount", "").strip()
    dest = request.form.get("dest_card", "").strip()
    if not amount.isdigit() or int(amount) <= 0 or not (dest.isdigit() and len(dest) == 16):
        return "ورودی نامعتبر", 400
    oid = secrets.token_hex(4)
    ORDERS[oid] = dict(
        merchant="سایت مقصد (آزمایشی)", payee_name=request.form.get("payee_name", ""),
        dest_card=dest, amount=amount, status="PENDING", ref=None,
        otp=None, otp_at=0, attempts=0, captcha=str(random.randint(10000, 99999)),
    )
    return redirect(url_for("gateway", oid=oid))


@app.route("/gateway/<oid>", methods=["GET", "POST"])
def gateway(oid):
    o = ORDERS.get(oid)
    if not o:
        return "سفارش یافت نشد", 404
    error = ""
    if request.method == "POST":
        f = request.form
        o["attempts"] += 1
        if o["status"] != "PENDING":
            error = "این سفارش قبلاً نهایی شده است"
        elif f.get("captcha") != o["captcha"]:
            error = "کد امنیتی اشتباه است"
        elif (f.get("card") != TEST_CARD or f.get("cvv2") != TEST_CVV2
              or (f.get("exp_m"), f.get("exp_y")) != TEST_EXP):
            error = "اطلاعات کارت نامعتبر است"
        elif not o["otp"] or time.time() - o["otp_at"] > OTP_TTL:
            error = "رمز پویا منقضی شده یا درخواست نشده است"
        elif f.get("otp") != o["otp"]:
            error = "رمز پویا اشتباه است"
        else:
            o["status"] = "PAID"
            o["ref"] = str(random.randint(10**9, 10**10 - 1))
            o["otp"] = None
            return redirect(url_for("site_return", oid=oid))
        if o["attempts"] >= 3 and o["status"] == "PENDING":
            o["status"] = "FAILED"
            return redirect(url_for("site_return", oid=oid))
    shown = dict(o)
    if os.environ.get("MOCK_TAMPER"):  # test hook: gateway charges more than requested
        shown["amount"] = str(int(o["amount"]) + 1000)
    return render_template_string(GATEWAY_TPL, css=BASE_CSS, o=shown, oid=oid, error=error)


@app.post("/gateway/<oid>/send-otp")
def gw_send_otp(oid):
    o = ORDERS.get(oid)
    if not o or o["status"] != "PENDING":
        return jsonify(ok=False), 404
    if os.environ.get("MOCK_CAPTCHA_AT_OTP"):  # test hook: like a bank that checks the captcha when the OTP is requested
        given = (request.get_json(silent=True) or {}).get("captcha")
        if given != o["captcha"]:
            o["captcha"] = str(random.randint(10000, 99999))      # a wrong answer rotates the captcha
            return jsonify(ok=False, error="کد امنیتی اشتباه است", captcha=o["captcha"]), 400
    o["otp"] = str(random.randint(10000, 99999))
    o["otp_at"] = time.time()
    with open(SMS_OUTBOX, "a", encoding="utf-8") as fh:
        fh.write(f"{time.time():.3f}\t{oid}\tرمز پویای شما: {o['otp']}\n")
    return jsonify(ok=True)


@app.get("/site/return/<oid>")
def site_return(oid):
    o = ORDERS.get(oid)
    if not o:
        return "سفارش یافت نشد", 404
    return render_template_string(RESULT_TPL, css=BASE_CSS, o=o, oid=oid)


@app.get("/__orders")
def dump_orders():  # test helper: lets the e2e test assert server-side state
    return jsonify({k: {kk: vv for kk, vv in v.items() if kk != "otp"} for k, v in ORDERS.items()})


if __name__ == "__main__":
    port = int(os.environ.get("MOCK_PORT", "5000"))
    app.run(host="127.0.0.1", port=port, debug=False)

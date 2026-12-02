# Sadad (Bank Melli) gateway page - findings, 2026-10-18

Observed by opening a real link of the form
`https://sadad.shaparak.ir/Purchase?Token=<one-time token>` (read-only; nothing was typed
or submitted). Merchant on that link: سازمان راهداری و حمل و نقل جاده ای (RMTO),
site `payment.rmto.ir`, amount 5,000,000 rial.

## Page facts

- Form `#sadadPaymentForm`, POST `/Purchase/Payment?Length=8`. No iframes.
- **Countdown ~15 min** (shown as `14:13`); hidden fields `TokenTimeOut`, `ReceiptTimeoutInSecond`.
  The token is single-use and expires, so links cannot be prepared long in advance.
- Amount shown in rial in `#Amount` (hidden, repeated) and as text `5,000,000 ریال`;
  merchant name and site shown in the "details" box. These are what the safety gate should compare.

| Purpose | Selector | Notes |
|---|---|---|
| Card number | `#CardNoPart1` .. `#CardNoPart4` | 4 boxes, maxlength 4 each |
| CVV2 | `#Cvv2` | maxlength 4 |
| Expiry | `#Month`, `#Year` | maxlength 2 each (2-digit year) |
| Captcha input | `#Captcha` | 5 digits |
| Captcha image | `img#captcha` | inline base64 PNG 160x46; refresh + audio buttons |
| OTP ("رمز دوم") | `#Pin` | maxlength 12 |
| Request OTP | `#getOTP` | type=button |
| Pay | `#doPayment` | type=button, label "پرداخت <amount> ریال" |
| Cancel | `#cancelPayment` | |
| Optional receipt | `#EmailAddress`, `#MobileNo` | hidden until expanded |
| After payment | `#backTomerchant` | "بازگشت" back to merchant |

Inputs are `type=text` (the accessibility tree reports `phonenumber`) with input masks/auto-advance,
so type with real key events (`press_sequentially`) rather than `fill`, and verify after typing.
A virtual keyboard is also offered by the page (not needed).

## Consequences for the tool

1. **Captcha is mandatory and is not automated.** The script must pause, save the `#captcha`
   image, and take the digits from a human (same inbox mechanism as the OTP, e.g. POST `/captcha`).
2. **Input = a token link per payment** (not a destination card). The mock's "destination site"
   step collapses to `page.goto(url)`; the CSV needs a `url` column.
3. **Token expiry** bounds one payment to ~15 minutes: link arrives -> captcha typed -> OTP arrives -> pay.
   Links should be consumed right after they are issued; the script should check the timer first.
4. Safety gate: assert the gateway merchant (`payment.rmto.ir` / merchant name) and amount equal
   the expected values before typing any card data; keep ledger/STARTED-before-click behaviour.
5. After the click the result lands on a receipt view on the same host (`#backTomerchant`), then
   redirects to the merchant; the exact success/failure markers are NOT yet observed (needs a real
   payment or a recorded receipt page) - do not assume them.

## Not yet known

- Exact DOM of success/failure receipt, error messages for wrong captcha/OTP, and whether a wrong
  captcha refreshes it or consumes an attempt. These must be observed in a real run, with the
  user performing the first one manually (or the script stopping before `#doPayment`).

## Using the tool on real links (sadad profile)

`.env` already has PROFILE=sadad and BALE_TO=امین; fill the four CARD_* lines yourself.
CSV: `id,name,url,amount` (see payments-sadad.csv; amount in rial, must equal what the bank page shows).

```
python pay.py payments-sadad.csv --dry-run          # open link, verify amount + payee, stop (no card needed)
python pay.py payments-sadad.csv --stop-at captcha  # also send you the captcha and type your answer (no card)
python pay.py payments-sadad.csv                    # full run: captcha, card, OTP, pay
```

Captcha answers: a person replies with the digits in the messenger chat (the image arrives as a file with the payment
summary). The OTP comes from the SMS inbox (`tools-hub/payment/sms_inbox.py`). Production runs through the API of the
`payment` tool (`tools-hub/README.md`); the commands above are the same runner used by hand.

Observed 2026-10-18: re-opening the same token link after the first open showed
"دسترسی به صفحه مورد نظر امکان پذیر نمی باشد! ID:20000051" (expired or already opened - cause not
yet known). Treat a link as single-use: do not open it in a browser yourself before the script runs.

Outcome markers in the profile are inferred from the page DOM (`#RetrivalRefNo` filled = paid,
`#cancle-message` filled = refused) and unconfirmed until the first real payment.

## Run sequence now (2026-10-18, verified on a real link up to the OTP step)

1. `python pay.py` -> paste link, Enter for the default amount.
2. Script opens the bank page and checks amount + `payment.rmto.ir`.
3. **Bale message to امین with the verified summary and buttons ✅ تأیید و ارسال کپچا / ❌ لغو**
   (no terminal question: the removed confirmation step is replaced by the captcha request showing the summary).
4. After ✅: captcha image to Bale -> reply digits (or http://127.0.0.1:8765/).
5. Card typed, OTP requested ("رمز پویا درخواست شد" in Bale) -> reply the code in Bale.
6. Pay clicked; outcome from `#RetrivalRefNo` / `#cancle-message` (still unconfirmed in a real payment).

Real run 2026-10-18: steps 2-5 worked on a live link; the user withheld the OTP, so nothing was paid
(ABORTED "no OTP received", never STARTED). Bale button confirmed working in a live test.

## First real payment, 2026-10-19 (5,000,000 rial to RMTO) - what it taught

- Receipt text observed: «پرداخت با موفقیت انجام شد», `#RetrivalRefNo` filled (ref <bank reference>),
  card shown masked `<masked card>`, `#backTomerchant` = «تکمیل فرآیند خرید». Success marker CONFIRMED.
- The same token link was reusable after an ABORTED attempt (first run withheld the OTP, link still worked
  ~10 min later); it is only consumed by a payment. The earlier "ID:20000051" page was expiry.
- GAP FOUND: that run closed the browser on the receipt page without pressing «تکمیل فرآیند خرید».
  The merchant learns of / verifies the payment through that return, so the script now presses it
  (`Result.finish_selector`) and reports whether it landed back on the merchant. Untested live.

## Wrong captcha / OTP handling (2026-11-29)

The real error markup is still unobserved. The sadad profile now uses a broad `error` selector list
(see `profiles.py`); only texts that are visible and NEW since before the click count.
- After `#getOTP`: a new error within 3 s -> ABORTED (never STARTED, nothing charged).
- After `#doPayment`: a new error that stays 2 s with no receipt -> FAILED (not blocking, same link retryable
  while the token lives; batch stops as before). A receipt appearing meanwhile always wins.
- No marker at all within 60 s -> UNKNOWN, as before.
- `shots/<id>-receipt.txt` is saved on every refusal. **First real wrong-captcha: read it, then tighten
  `error` to the exact selector** (broad `[class*='error']` can false-positive and abort an OTP request).
Tests: `python tests/test_samepage.py`.

## Headless is blocked (2026-11-29)

The same fresh token gave "ID:20000051" in `--headless` Edge but loaded fine headed (and in a normal browser).
Never use `--headless` with the sadad profile. The "ID:20000051" page therefore does NOT always mean
expired/used; try headed before blaming the link.
Links now also appear as `/VPG/Purchase/Index?token=...` (accepted). A link seen 2026-11-29 was for a different
merchant ("استعلام مدرک تحصیلی آموزش و پرورش", 1,000,000 rial); the `require_text=payment.rmto.ir` gate rejected it.

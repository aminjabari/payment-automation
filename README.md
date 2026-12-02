# payment-automation

Pays through a Sadad (Shaparak) gateway link from one card: the browser flow, the safety checks, the captcha / OTP
channels. **In production it runs on the VPS** as the tool `payment` of `C:\Users\AMINJ\tools-hub` (an API receives the
link; see `tools-hub/README.md`). This folder is the code that tool runs, plus a mock bank for tests.

## Layout

| Path | What |
|---|---|
| `autopay/flow.py` | One payment, start to finish, with the safety checks |
| `autopay/profiles.py` | Per-site selectors (`sadad` = real bank, `mock` = test bank) |
| `autopay/policy.py` + `policy.json` | Payee allowlist, max amount per payment, max payments per day; fail-closed |
| `autopay/ledger.py` | Append-only `ledger.jsonl`: STARTED is written before the pay click; PAID / STARTED / UNKNOWN block a second payment of the same link |
| `autopay/channels/base.py` | `CaptchaService`, `OtpService`: send a request to every channel, first fresh valid answer wins |
| `autopay/channels/messenger.py`, `bale.py` | Captcha image + payment summary go to one chat, a person replies with the digits; Bale is the only messenger written, new ones plug in via `MESSENGERS` (`docs/CHANNELS-DESIGN.md`) |
| `autopay/channels/remote_otp.py` | Reads the OTP from the SMS inbox (`tools-hub/payment/sms_inbox.py`) |
| `autopay/channels/local_web.py`, `manual.py`, `file_otp.py` | Local-only channels (answer page, terminal, file). Used by the tests; NOT shipped to the server |
| `pay.py` | The runner. One link: `python pay.py --url <link> --amount <rial>` (`--stop-at gateway\|captcha\|otp` are test modes that never press pay) |
| `mock/app.py`, `tests/` | Fake bank + tests |

## Settings (`.env` locally, `/etc/tools-hub/payment.env` on the server)

`PROFILE`, `SITE_URL`, `CARD_NUMBER/CVV2/EXP_MONTH/EXP_YEAR`, `CAPTCHA_CHANNELS` (default `messenger`),
`OTP_CHANNELS` (default `remote`), `MESSENGER` (`bale`), `MESSENGER_TO` (the one chat), `BALE_TOKEN`,
`REMOTE_OTP_URL`, `REMOTE_OTP_KEY`, `CAPTCHA_TIMEOUT`, `OTP_TIMEOUT`, `BROWSER_CHANNEL` (`""` = bundled Chromium).
See `.env.example`. Sadad blocks headless browsers: run headed (on the server, under Xvfb).

## Tests (no bank, no money)

```
python tests/test_channels.py   python tests/test_bale.py   python tests/test_policy.py
python tests/test_samepage.py   python tests/run_e2e.py      # e2e: pay.py against mock/app.py
python ../tools-hub/payment/test_api.py   python ../tools-hub/payment/test_sms_inbox.py
```

## Safety behaviour (all covered by tests)

- The gateway page amount must equal the amount you passed, and the payee must be in `policy.json`, before any card data is typed.
- Policy limits (per payment, per day) are counted from the ledger; a missing or broken `policy.json` blocks every payment.
- No separate confirmation step: sending the OTP is the approval, so the captcha request already shows payee, amount and card tail.
- OTP freshness: only a code that arrives after the bank was asked for one is used.
- Card data comes only from the environment; never printed, logged, put in the ledger, or screenshotted.
- A wrong captcha (the bank refuses the OTP request with a captcha message) gets a fresh captcha automatically, up to `CAPTCHA_TRIES` (3) attempts per run; any other refusal is not retried. A wrong captcha / OTP that is still unresolved ends as ABORTED (nothing submitted, the link can be retried); a crash after STARTED is UNKNOWN (check the bank statement first).

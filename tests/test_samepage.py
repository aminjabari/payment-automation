"""Same-page bank result detection (the sadad flow) against static HTML. No network, no card.

  python tests/test_samepage.py
"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autopay.flow import visible_texts, wait_same_page_result  # noqa: E402
from autopay.profiles import PROFILES  # noqa: E402

GW, RES = PROFILES["sadad"].gateway, PROFILES["sadad"].result
results = []


def check(name, cond, extra=""):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {name} {extra if not cond else ''}")


# A pre-existing hidden error template and a pre-existing visible label must NOT count as a refusal.
BASE = """<html><body>
<div class="validation-summary-errors" style="display:none">template text</div>
<span class="text-danger">* required</span>
<div id="RetrivalRefNo"></div><div id="cancle-message"></div>
<div id="slot"></div></body></html>"""


def run(page, js, **kw):
    page.set_content(BASE)
    seen = set(visible_texts(page, GW.error))
    page.evaluate(f"setTimeout(() => {{ {js} }}, 300)")
    return wait_same_page_result(page, RES, GW, seen, **kw)


def main():
    with sync_playwright() as pw:
        try:
            b = pw.chromium.launch(channel="msedge", headless=True)
        except Exception:
            b = pw.chromium.launch(headless=True)
        page = b.new_page()

        page.set_content(BASE)
        t = visible_texts(page, GW.error)
        check("hidden template ignored, visible label seen", t == ["* required"], str(t))

        k, txt = run(page, "document.getElementById('slot').innerHTML = '<div class=\"alert-danger\">کد امنیتی اشتباه است</div>'")
        check("new visible error -> error", k == "error" and "کد امنیتی" in txt, f"{k} {txt}")

        k, txt = run(page, "document.getElementById('RetrivalRefNo').textContent = '324726000000'")
        check("receipt ref -> ok", k == "ok" and txt == "324726000000", f"{k} {txt}")

        k, txt = run(page, "document.getElementById('cancle-message').textContent = 'تراکنش ناموفق'")
        check("bank refusal marker -> fail", k == "fail", f"{k} {txt}")

        # error flashes, then a receipt arrives within the confirm window: must be ok, never a refusal
        k, txt = run(page, "document.getElementById('slot').innerHTML = '<div class=\"alert-danger\">x</div>';"
                           "setTimeout(() => { document.getElementById('RetrivalRefNo').textContent = '777'; }, 800)")
        check("receipt after a flash of error -> ok", k == "ok", f"{k} {txt}")

        # error that disappears before confirm_s is not a verdict
        k, txt = run(page, "const s = document.getElementById('slot'); s.innerHTML = '<div class=\"alert-danger\">x</div>';"
                           "setTimeout(() => { s.innerHTML = ''; }, 600)", timeout=4)
        check("vanishing error -> no verdict (UNKNOWN path)", k is None, f"{k} {txt}")

        k, txt = run(page, "", timeout=2)
        check("nothing happens -> timeout (UNKNOWN path)", k is None, f"{k} {txt}")

        # ---- a person cannot read the captcha: the page's refresh control gives a different image
        from autopay.flow import _new_captcha_image
        page.set_content('<html><body><img id="captcha" src="data:,A"><img id="referesh-img" src="data:,r" '
                         'onclick="setTimeout(() => { document.getElementById(\'captcha\').src = \'data:,B\'; }, 400)"></body></html>')
        check("the captcha selectors of the real bank profile are set (refresh control #referesh-img)", GW.captcha_img == "#captcha" and GW.captcha_refresh == "#referesh-img")
        _new_captcha_image(page, GW)
        check("refresh control clicked: the captcha image changed", page.get_attribute("#captcha", "src") == "data:,B")
        page.set_content('<html><body><img id="captcha" src="data:,A"></body></html>')
        _new_captcha_image(page, GW, wait_s=1)
        check("no refresh control on the page: nothing breaks, the same image stays", page.get_attribute("#captcha", "src") == "data:,A")

        # ---- payee rule success_on_return: the bank hands the browser back to the payee's own site
        import tempfile
        from types import SimpleNamespace
        from autopay.flow import _assumed_paid, _host_of, _same_site
        cfg = SimpleNamespace(shots_dir=Path(tempfile.mkdtemp()))
        logs = []
        BANK = '<html><body><div id="x">bank page</div><a id="backTomerchant" href="https://tvto.example/done">back</a></body></html>'
        BANK_NO_BTN = '<html><body><div id="x">bank page, no button</div></body></html>'

        def fulfill(route):
            u = route.request.url
            if "sadad.shaparak.ir/nobtn" in u:
                body = BANK_NO_BTN
            elif "sadad.shaparak.ir" in u:
                body = BANK
            else:
                body = "<html><body>merchant page 4111111111111111</body></html>"
            route.fulfill(status=200, content_type="text/html", body=body)

        page.route("**/*", fulfill)

        check("host parsing: scheme, www and path are ignored",
              _host_of("https://www.tvto.ir/x") == "tvto.ir" and _host_of("TVTO.ir") == "tvto.ir" and _host_of("-") == "" and _host_of("") == "")
        check("same site: exact, subdomain either way; other hosts no",
              _same_site("tvto.ir", "tvto.ir") and _same_site("cert.tvto.ir", "tvto.ir") and _same_site("tvto.ir", "cert.tvto.ir")
              and not _same_site("evil-tvto.ir", "tvto.ir") and not _same_site("other.example", "tvto.ir"))

        page.goto("https://sadad.shaparak.ir/receipt")
        o = _assumed_paid(page, RES, logs.append, cfg, "tT1", "4111111111111111", "tvto.example")
        check("no receipt + return button + lands on the payee's site -> PAID (assumed), no ref",
              o is not None and o.state == "PAID" and o.ref is None and "ASSUMED PAID" in o.detail and "tvto.example" in o.detail, str(o))
        mtxt = (cfg.shots_dir / "tT1-merchant.txt").read_text(encoding="utf-8")
        check("the merchant page text was saved with the card number masked", "merchant page" in mtxt and "4111111111111111" not in mtxt)

        page.goto("https://sadad.shaparak.ir/receipt")
        o = _assumed_paid(page, RES, logs.append, cfg, "tT2", "4111111111111111", "other-site.example")
        check("lands on a site that is NOT the payee's declared site -> nothing assumed", o is None, str(o))

        page.goto("https://tvto.example/already-redirected")
        o = _assumed_paid(page, RES, logs.append, cfg, "tT3", "4111111111111111", "https://www.tvto.example/")
        check("the bank already redirected to the payee's site (no button needed) -> PAID (assumed)", o is not None and o.state == "PAID", str(o))

        page.goto("https://sadad.shaparak.ir/receipt")
        o = _assumed_paid(page, RES, logs.append, cfg, "tT4", "4111111111111111", "-")
        check("the bank page declares no site -> nothing assumed", o is None, str(o))

        page.goto("https://sadad.shaparak.ir/nobtn")
        o = _assumed_paid(page, RES, logs.append, cfg, "tT5", "4111111111111111", "tvto.example", wait_s=2)
        check("still on the bank, no return button -> nothing assumed (stays UNKNOWN/FAILED)", o is None, str(o))

        # ---- the page we return to is ALWAYS saved completely, and a slow merchant never turns a paid payment into a scare
        import autopay.flow as flow
        from autopay.flow import _return_to_merchant
        flow.SETTLE_SECONDS, flow.LOADING_SECONDS, flow.LEAVE_SECONDS, flow.CLICK_SECONDS = 8, 8, 3, 2
        CARD = "4111111111111111"

        def fulfill2(route):
            u = route.request.url
            if "sadad.shaparak.ir/stuck" in u:      # the return button does nothing
                body = '<html><body>bank receipt<a id="backTomerchant" href="#">back</a></body></html>'
            elif "sadad.shaparak.ir/nobutton" in u:
                body = "<html><body>bank receipt without the button</body></html>"
            elif "sadad.shaparak.ir" in u:
                body = '<html><body>bank receipt<a id="backTomerchant" href="https://pay.merchant.example/spa">back</a></body></html>'
            elif "merchant.example/spa" in u:       # a script-rendered page that shows only a placeholder at first
                body = ('<html><head><title>سامانه پذیرنده</title></head><body><div id="r">در حال بارگذاری…</div>'
                        '<input type="hidden" value="' + CARD + '">'
                        '<script>setTimeout(() => { document.getElementById("r").textContent = "پرداخت شما ثبت شد - کد پیگیری 99"; }, 1500)</script>'
                        '</body></html>')
            else:
                body = "<html><body>x</body></html>"
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)

        page.unroute("**/*")
        page.route("**/*", fulfill2)
        cfg2 = SimpleNamespace(shots_dir=Path(tempfile.mkdtemp()))
        page.goto("https://sadad.shaparak.ir/receipt")
        detail, status, url = _return_to_merchant(page, RES, logs.append, cfg2, "tR1", CARD, "325000000001")
        f = cfg2.shots_dir
        check("returned to a script-rendered merchant page -> status confirmed with the host", status == "confirmed" and "pay.merchant.example" in detail and "merchant.example/spa" in url, f"{status} {detail}")
        check("the saved merchant text is the FINAL content, not the loading placeholder",
              "کد پیگیری 99" in (f / "tR1-merchant.txt").read_text(encoding="utf-8"))
        check("png, html, txt and json of the merchant page are all saved", all((f / f"tR1-merchant.{x}").exists() for x in ("png", "html", "txt", "json")))
        check("the card number is masked in the saved html", CARD not in (f / "tR1-merchant.html").read_text(encoding="utf-8"))
        check("the message states the bank confirmed the payment and never says the return failed",
              "bank confirmed the payment (ref 325000000001)" in detail and "NOT CONFIRMED" not in detail)

        page.goto("https://sadad.shaparak.ir/stuck")
        detail, status, url = _return_to_merchant(page, RES, logs.append, cfg2, "tR2", CARD, "325000000002")
        check("the button does nothing -> not_left, page still saved, payment explicitly not in doubt",
              status == "not_left" and "payment itself is not in doubt" in detail and (f / "tR2-merchant.png").exists(), f"{status} {detail}")

        page.goto("https://sadad.shaparak.ir/nobutton")
        detail, status, url = _return_to_merchant(page, RES, logs.append, cfg2, "tR3", CARD, "325000000003")
        check("no button on the page -> not_pressed, page saved, payment explicitly not in doubt",
              status == "not_pressed" and "not in doubt" in detail and (f / "tR3-merchant.txt").exists(), f"{status} {detail}")

        page.unroute("**/*")
        page.route("**/*", fulfill)
        page.goto("https://sadad.shaparak.ir/nobtn")
        page.evaluate("setTimeout(() => { location.href = 'https://tvto.example/late'; }, 400)")
        k, txt = wait_same_page_result(page, RES, GW, set(), timeout=5, watch_leave=True)
        check("watch_leave: leaving the bank before any marker is reported as 'left'", k == "left" and "tvto.example" in txt, f"{k} {txt}")
        page.goto("https://sadad.shaparak.ir/nobtn")
        k, txt = wait_same_page_result(page, RES, GW, set(), timeout=1.5, watch_leave=False)
        check("without the rule, nothing changes (timeout)", k is None, f"{k} {txt}")
        b.close()
    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())

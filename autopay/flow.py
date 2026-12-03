"""One payment, start to finish, with checks before any money can move."""
import json
import re
from pathlib import Path
from urllib.parse import urlparse
import time
from dataclasses import dataclass
from typing import Optional

from playwright.sync_api import Page, TimeoutError as PWTimeout

from . import policy
from .channels import Services
from .channels.base import DIGITS_FA, UNREADABLE
from .config import Settings
from .ledger import Ledger
from .profiles import Profile


@dataclass
class Outcome:
    state: str            # PAID FAILED UNKNOWN DRYRUN ABORTED
    detail: str = ""
    ref: Optional[str] = None
    extra: Optional[dict] = None   # receipt fields for the result message
    merchant_return: Optional[str] = None   # confirmed | unconfirmed | not_left | not_pressed (only after a bank-confirmed payment)
    merchant_url: Optional[str] = None


CAPTCHA_WORDS = ("کپچا", "کد امنیتی", "تصویر امنیتی", "کد تصویر", "captcha", "security code")


def _is_captcha_refusal(text: str) -> bool:
    """True when the bank's refusal is about the captcha (the only refusal worth a fresh captcha)."""
    low = text.lower()
    return any(w in low for w in CAPTCHA_WORDS)


def _new_captcha_image(page: Page, gw, wait_s: float = 6.0) -> None:
    """Ask the bank page for a different captcha image (its refresh control) and wait until the image changes.
    Best effort: without a refresh control, or if it fails, the caller simply sends the page's current image again."""
    if not gw.captcha_refresh or not gw.captcha_img:
        return
    try:
        img = page.locator(gw.captcha_img).first
        before = img.get_attribute("src")
        page.locator(gw.captcha_refresh).first.click(timeout=5_000)
        deadline = time.time() + wait_s
        while time.time() < deadline:
            if img.get_attribute("src") != before:
                break
            time.sleep(0.3)
    except Exception:
        pass


def _captcha_on_page(page: Page, gw) -> bool:
    try:
        return page.locator(gw.captcha_img).first.is_visible()
    except Exception:
        return False


class _OtpRefused(Exception):
    pass


def digits(text: str) -> str:
    return re.sub(r"\D", "", text.translate(DIGITS_FA))


def read_value(page: Page, sel: str) -> str:
    """Text of an element or the value of an input (works for hidden inputs too)."""
    return page.locator(sel).first.evaluate("e => (e.value !== undefined && e.value !== '') ? e.value : e.innerText")


def type_into(page: Page, sel: str, text: str) -> bool:
    """Type with real key events (the bank page uses input masks); True if the field holds `text`."""
    loc = page.locator(sel).first
    loc.click()
    loc.fill("")
    loc.press_sequentially(text, delay=35)
    return loc.input_value() == text


def run_payment(page: Page, p: dict, profile: Profile, cfg: Settings, services: Services,
                ledger: Ledger, stop_at: Optional[str], log) -> Outcome:
    """stop_at: None (full run) | 'gateway' (verify only) | 'captcha' (also do the captcha, no card)."""
    pid, gw, card = p["id"], profile.gateway, cfg.card
    page.set_default_timeout(30_000)

    log("opening payment page")
    profile.open_site(page, cfg.site_url, p)
    page.wait_for_url(re.compile(gw.url_re))
    if gw.ready:
        try:
            page.wait_for_selector(gw.ready, state="visible", timeout=10_000)
        except PWTimeout:
            _shot(page, cfg, pid, "notready")
            return Outcome("ABORTED", "card form not shown (token expired or link already used?)")

    # --- Safety gate: what the BANK will charge, and to whom, must match what we intend.
    shown_amount = digits(read_value(page, gw.amount))
    auto = str(p.get("amount", "")).lower() in ("", "auto")
    if not shown_amount:
        _shot(page, cfg, pid, "mismatch")
        return Outcome("ABORTED", "could not read the amount from the bank page")
    if not auto:  # an explicit amount is a hard check
        want_amount = str(int(p["amount"]) * gw.amount_factor)
        if shown_amount != want_amount:
            _shot(page, cfg, pid, "mismatch")
            return Outcome("ABORTED", f"amount on gateway ({shown_amount}) != expected ({want_amount})")
    p["amount"] = shown_amount  # from here on the bank page is the source of truth (ledger, summary)
    body = page.inner_text("body")
    trust_return = False          # per payee (policy.json success_on_return): see _assumed_paid
    if profile.requires_policy:   # payee / amount / daily limits (policy.json); fail-closed
        try:
            pol = policy.load_policy(cfg.policy_path)
            reason = policy.check(pol, body, int(shown_amount), ledger.counted_today(policy.today_str()))
            trust_return = any(x.success_on_return for x in policy.matched_payees(pol, body))
        except policy.PolicyError as e:
            reason = f"policy error: {e}"
        if reason:
            _shot(page, cfg, pid, "mismatch")
            return Outcome("ABORTED", f"{reason} (payee: {_after_label(body, 'نام پذیرنده') or '?'})")
    for needle in gw.require_text:
        if needle not in body:
            _shot(page, cfg, pid, "mismatch")
            return Outcome("ABORTED", f"expected text {needle!r} not on the gateway page")
    if profile.expected_merchant and gw.merchant:
        shown_merchant = page.inner_text(gw.merchant)
        if profile.expected_merchant not in shown_merchant:
            _shot(page, cfg, pid, "mismatch")
            return Outcome("ABORTED", f"unexpected merchant on gateway: {shown_merchant!r}")
    log(f"gateway verified: amount {shown_amount}")
    _shot(page, cfg, pid, "gateway")  # taken BEFORE any card data is typed

    if stop_at == "gateway":
        return Outcome("DRYRUN", "stopped after verifying the gateway page")

    # --- No separate approval step: sending the OTP is the approval. So the person answering the captcha (and the
    # OTP) must see exactly what the bank page shows; the channels display this summary next to the request.
    merchant = _after_label(body, "نام پذیرنده") or "-"
    site = _after_label(body, "آدرس وب") or "-"
    merchant_no = _after_label(body, "شماره پذیرنده") or "-"
    rial = int(shown_amount)
    p["merchant"], p["site"] = merchant, site   # for the result message
    lines = [f"پرداخت {pid}", f"پذیرنده: {merchant}", f"سایت: {site}", f"شماره پذیرنده: {merchant_no}",
             f"مبلغ: {rial:,} ریال ({rial // 10:,} تومان)", f"از کارت: ****{card.number[-4:]}"]
    if stop_at == "otp":
        lines.append("(حالت تست: کارت وارد می‌شود و رمز پویا درخواست می‌شود، ولی پرداخت نهایی انجام نمی‌شود)")
    elif stop_at:
        lines.append("(حالت تست: کارت وارد نمی‌شود)")
    else:
        lines.append("فرستادن رمز پویا = تأیید این پرداخت.")
    summary = "\n".join(lines)

    # --- Captcha + card + OTP request. A person reads the captcha; it is never solved by the script.
    # If the bank refuses the OTP request because the captcha was wrong, the bank's (refreshed) captcha is sent
    # again, up to cfg.captcha_tries attempts in this run. Nothing is submitted before the OTP is typed, so
    # retrying here cannot move money. Any other refusal (card, etc.) is NOT retried.
    step = ["starting"]   # which step a timeout happened in (for the ABORTED message; never includes page or card content)
    try:
        tries = max(1, cfg.captcha_tries)
        code = None
        for attempt in range(1, tries + 1):
            step[0] = "reading the captcha image"
            if gw.captcha_img:
                png = page.locator(gw.captcha_img).first.screenshot()
                log(f"captcha sent to you (attempt {attempt}/{tries}); waiting up to {cfg.captcha_timeout}s")
                cap = services.captcha.solve(pid, png, summary, cfg.captcha_timeout)
                if cap == UNREADABLE:   # the person replied without a number: they cannot read this image
                    if attempt >= tries:
                        return Outcome("ABORTED", "the captcha was reported unreadable on every attempt")
                    log(f"captcha reported unreadable (attempt {attempt}/{tries}); getting a new captcha")
                    _new_captcha_image(page, gw)
                    continue
                if not cap:
                    return Outcome("ABORTED", "no captcha answer in time")
                step[0] = "typing the captcha answer"
                if not type_into(page, gw.captcha_input, cap):
                    return Outcome("ABORTED", "captcha field did not accept the input")
            if stop_at == "captcha":
                return Outcome("DRYRUN", "stopped after typing the captcha (no card entered)")

            # --- Card data (never logged, never screenshotted); typed again on every attempt, the page may have reset
            step[0] = "typing the card fields"
            if gw.card_parts:
                ok = all(type_into(page, sel, card.number[i * 4:(i + 1) * 4]) for i, sel in enumerate(gw.card_parts))
            else:
                ok = type_into(page, gw.card, card.number)
            ok = type_into(page, gw.cvv2, card.cvv2) and ok
            ok = type_into(page, gw.exp_month, card.exp_month) and ok
            ok = type_into(page, gw.exp_year, card.exp_year) and ok
            if not ok:
                return Outcome("ABORTED", "a card field did not accept the input")

            # --- OTP: the service prepares every channel, THEN calls trigger(), THEN waits (only a fresh answer counts).
            def trigger():
                seen = set(visible_texts(page, gw.error))
                step[0] = "pressing the OTP request button"
                page.click(gw.otp_request)
                if gw.error:  # a wrong captcha / card is usually refused right here, before any SMS is sent
                    time.sleep(3)
                    new = [t for t in visible_texts(page, gw.error) if t not in seen]
                    if new:
                        _save_receipt(page, cfg, pid, card.number)
                        raise _OtpRefused("bank refused the OTP request: " + " | ".join(new))
                    log("bank message after the OTP request: (none shown)")
                log(f"waiting for OTP (up to {cfg.otp_timeout}s)")

            try:
                code = services.otp.wait(pid, trigger, cfg.otp_timeout, summary)
            except _OtpRefused as e:
                if attempt < tries and gw.captcha_img and _is_captcha_refusal(str(e)) and _captcha_on_page(page, gw):
                    log(f"wrong captcha ({e}); sending a new captcha")
                    continue
                return Outcome("ABORTED", str(e))
            break
        if not code:
            return Outcome("ABORTED", "no OTP received in time")
        if stop_at == "otp":   # test mode: the code arrived; it is neither typed nor submitted, nothing is recorded as STARTED
            return Outcome("DRYRUN", f"stopped after receiving the OTP ({len(code)} digits); not typed, payment button NOT pressed")
        step[0] = "typing the OTP"
        if not type_into(page, gw.otp, code):
            return Outcome("ABORTED", "OTP field did not accept the input")
    except PWTimeout:   # before the ledger STARTED row: nothing was submitted
        try:
            _save_receipt(page, cfg, pid, card.number)   # page text with the card number masked, for diagnosis
        except Exception:
            pass
        return Outcome("ABORTED", f"timed out while {step[0]} (the page may have changed or expired)")

    # --- Point of no return. Record intent first so a crash can't cause a re-pay.
    ledger.write(pid, "STARTED", amount=p["amount"], to=profile.label(p))
    seen = set(visible_texts(page, gw.error))   # errors already on screen are not news after the click
    page.click(gw.pay)

    res = profile.result
    if res.url_re:
        try:
            page.wait_for_url(re.compile(res.url_re), timeout=60_000)
        except PWTimeout:
            return _no_result(page, cfg, pid, gw, card.number)
        _shot(page, cfg, pid, "result")
        status_text = page.inner_text(res.status)
        ref = page.inner_text(res.ref).strip() if res.ref else None
        if res.success_text and res.success_text in status_text:
            return Outcome("PAID", status_text.strip(), ref)
        return Outcome("FAILED", status_text.strip(), ref)

    # Same-page bank (receipt or failure block appears in place): poll for a marker.
    kind, text = wait_same_page_result(page, res, gw, seen, watch_leave=trust_return)
    if kind in ("left", None) and trust_return:
        assumed = _assumed_paid(page, res, log, cfg, pid, card.number, site)
        if assumed:
            return assumed
    if kind == "ok":
        _save_receipt(page, cfg, pid, card.number, screenshot=True)   # the bank's success page (card masked by the bank)
        extra = {k: _text_of(page, sel) for k, sel in res.extra}  # the receipt disappears after the return click
        out = Outcome("PAID", "", text, extra)
        out.detail, out.merchant_return, out.merchant_url = _return_to_merchant(page, res, log, cfg, pid, card.number, text)
        return out
    if kind in ("fail", "error"):
        # The bank refused (wrong captcha / OTP / card). Nothing was charged, and FAILED does not block the
        # ledger, so the same link can be retried while its token lives. The page text is kept to learn the markup.
        _save_receipt(page, cfg, pid, card.number)
        return Outcome("FAILED", f"gateway message: {text}")
    return _no_result(page, cfg, pid, gw, card.number)


def _is_info(t: str) -> bool:
    """Bank notices that match the broad error selectors but are good news, e.g. observed 2026-11-29 after #getOTP:
    «رمز دوم با موفقیت برای شما ارسال شد ...» (the SMS WAS sent; treating it as a refusal aborted a live payment)."""
    return "با موفقیت" in t and "ارسال شد" in t


def visible_texts(page: Page, sel: Optional[str]) -> list:
    """Texts of currently *visible*, non-empty elements matching `sel` (hidden templates don't count)."""
    if not sel:
        return []
    try:
        texts = page.evaluate(
            """sel => { const out = [];
                for (const e of document.querySelectorAll(sel)) {
                  const s = getComputedStyle(e);
                  if (!e.getClientRects().length || s.visibility === 'hidden' || s.display === 'none') continue;
                  const t = (e.innerText || '').trim();
                  if (t && t.length < 300) out.push(t);
                } return out; }""", sel)
        return [t for t in texts if not _is_info(t)]
    except Exception:   # the page navigated mid-evaluate
        return []


def _left_bank(page: Page) -> bool:
    try:
        host = (urlparse(page.url).hostname or "").lower()
    except Exception:
        return False
    return bool(host) and not host.endswith("shaparak.ir")


def wait_same_page_result(page: Page, res, gw, seen: set, timeout: float = 60.0, confirm_s: float = 2.0,
                          watch_leave: bool = False):
    """After the pay click on a bank that answers in place. Returns (kind, text):
    ok (receipt reference shown) | fail (bank's own refusal marker) | error (a NEW visible error text that
    stayed for `confirm_s`, with no receipt appearing meanwhile) | left (only with watch_leave: the browser is no
    longer on the bank, before any receipt/refusal marker was seen) | (None, "") on timeout (caller: UNKNOWN)."""
    deadline = time.time() + timeout
    err_text, err_since = "", None
    while time.time() < deadline:
        ok = _text_of(page, res.ok_selector)
        if ok:
            return "ok", ok
        fail = _text_of(page, res.fail_selector)
        if fail:
            return "fail", fail
        if watch_leave and _left_bank(page):
            return "left", page.url
        new = [t for t in visible_texts(page, gw.error) if t not in seen]
        if new:
            text = " | ".join(new)
            if text != err_text or err_since is None:
                err_text, err_since = text, time.time()
            elif time.time() - err_since >= confirm_s:
                ok = _text_of(page, res.ok_selector)   # last look: never call it a refusal if a receipt showed up
                return ("ok", ok) if ok else ("error", text)
        else:
            err_text, err_since = "", None
        time.sleep(0.5)
    return None, ""


LOADING_WORDS = ("در حال بارگذاری", "loading")
SETTLE_SECONDS, LOADING_SECONDS, LEAVE_SECONDS, CLICK_SECONDS = 60, 30, 60, 10   # module constants so tests can shorten them


def _settle_merchant_page(page: Page, cfg: Settings, pid: str, card_number: str):
    """After the bank handed the browser to the merchant: follow redirects until the URL is stable and the page is loaded,
    give a script-rendered page up to 30 s to replace its 'loading' placeholder, then save the page completely
    (<pid>-merchant.png/.html/.txt/.json, card masked). Saves even when it times out. Returns (host, settled)."""
    settled, stable, last, deadline = True, 0, None, time.time() + SETTLE_SECONDS
    try:
        while time.time() < deadline and stable < 2:
            page.wait_for_load_state("load", timeout=30_000)
            try:
                page.wait_for_load_state("networkidle", timeout=10_000)
            except PWTimeout:
                pass  # some pages poll forever; "load" + a stable URL is enough then
            time.sleep(3)
            stable = stable + 1 if page.url == last else 0
            last = page.url
        settled = stable >= 2
    except Exception:
        settled = False
    try:   # a single-page app often shows only "loading..." at first
        for _ in range(LOADING_SECONDS):
            body = page.inner_text("body").strip()
            if body and not any(w in body.lower() for w in LOADING_WORDS):
                break
            time.sleep(1)
    except Exception:
        pass
    _capture(page, cfg, pid, "merchant", card_number, screenshot=True)
    try:
        host = (urlparse(page.url).hostname or page.url).lower()
    except Exception:
        host = ""
    return host, settled


def _return_to_merchant(page: Page, res, log, cfg: Settings, pid: str, card_number: str, ref: str = ""):
    """The bank's receipt asks the user to press a button to go back to the merchant (the merchant only learns of the
    payment through that return), so the script presses it and waits for the merchant page. The payment is ALREADY
    confirmed by the bank here: whatever happens below can only change this note, never the outcome. Never raises.
    Returns (detail, status, url) with status confirmed | unconfirmed | not_left | not_pressed; the page it ends on is
    always saved completely (shots/<pid>-merchant.*)."""
    paid = f"bank confirmed the payment (ref {ref})" if ref else "bank confirmed the payment"
    if not res.finish_selector:
        return paid, "not_pressed", ""
    try:
        page.click(res.finish_selector, timeout=CLICK_SECONDS * 1000)
        log("pressed the return-to-merchant button; waiting for the merchant page")
    except Exception as e:
        log(f"could not press the return-to-merchant button ({type(e).__name__})")
        _capture(page, cfg, pid, "merchant", card_number, screenshot=True)
        return (f"{paid}. The return-to-merchant button could not be pressed; the page is saved in shots/{pid}-merchant.*. "
                "The payment itself is not in doubt."), "not_pressed", ""
    left = True
    try:
        page.wait_for_url(re.compile(r"^(?!.*shaparak\.ir)"), timeout=LEAVE_SECONDS * 1000)
    except PWTimeout:
        left = False
    host, settled = _settle_merchant_page(page, cfg, pid, card_number)
    url = page.url
    if not left:
        log("the browser stayed on the bank page after the return button")
        return (f"{paid}. The browser stayed on the bank page after the return button; page saved in shots/{pid}-merchant.*. "
                "The payment itself is not in doubt."), "not_left", url
    if not settled:
        log(f"returned to {host}, its page did not finish loading in time")
        return (f"{paid}. Returned to the merchant ({host}) but its page did not finish loading in time; "
                f"page saved in shots/{pid}-merchant.*. The payment itself is not in doubt."), "unconfirmed", url
    return f"{paid}. Returned to the merchant ({host}); page loaded, saved in shots/{pid}-merchant.*.", "confirmed", url


def _host_of(site: str) -> str:
    """Host of the merchant address the bank page shows ('tvto.ir', 'https://www.tvto.ir/x', ...), or ''."""
    s = (site or "").strip().lower()
    if not s or s == "-":
        return ""
    return (urlparse(s if "//" in s else "//" + s).hostname or "").removeprefix("www.")


def _same_site(host: str, want: str) -> bool:
    host = host.removeprefix("www.")
    return bool(host and want) and (host == want or host.endswith("." + want) or want.endswith("." + host))


def _assumed_paid(page: Page, res, log, cfg: Settings, pid: str, card_number: str, site: str, wait_s: float = 60.0):
    """Rule for payees with success_on_return (policy.json): the bank gave no readable receipt, but the browser is
    handed back to the payee's OWN site (the host the bank page itself declared) -> the payment is treated as
    successful, and the payee's system verifies it on its side. If the bank still shows its page (a refusal, an
    unreadable page) or lands anywhere else, nothing is assumed (None: the caller reports FAILED / UNKNOWN).
    This runs only after the pay click, so a wrong guess can never move money; it can only mislabel the outcome,
    which is why the detail says ASSUMED."""
    want = _host_of(site)
    if not want:
        return None
    try:
        if not _left_bank(page):
            if res.finish_selector and page.locator(res.finish_selector).first.is_visible():
                page.click(res.finish_selector, timeout=10_000)
                log("no receipt read; pressed the return-to-merchant button")
            page.wait_for_url(re.compile(r"^(?!.*shaparak\.ir)"), timeout=int(wait_s * 1000))
        host, _ = _settle_merchant_page(page, cfg, pid, card_number)
    except Exception as e:
        log(f"no receipt and no return to the merchant ({type(e).__name__})")
        return None
    if not _same_site(host, want):
        log(f"returned to {host}, not the payee's site {want}: nothing assumed")
        return None
    out = Outcome("PAID", f"ASSUMED PAID: the bank returned the browser to the payee's site ({host}); "
                          f"no bank receipt was read (payee rule success_on_return); saved shots/{pid}-merchant.*", None)
    out.merchant_return, out.merchant_url = "confirmed", page.url
    return out


def _text_of(page: Page, sel: Optional[str]) -> str:
    if not sel:
        return ""
    try:
        return page.locator(sel).first.inner_text(timeout=300).strip()
    except Exception:
        return ""


def _no_result(page: Page, cfg: Settings, pid: str, gw, card_number: str) -> Outcome:
    err = " | ".join(visible_texts(page, gw.error))
    if err:  # bank rejected on the same page: nothing was charged
        return Outcome("FAILED", f"gateway message: {err}")
    _save_receipt(page, cfg, pid, card_number)
    return Outcome("UNKNOWN", "clicked pay but no result was detected; masked page text saved in shots/")


def _after_label(body: str, label: str) -> str:
    lines = [l.strip() for l in body.splitlines() if l.strip()]
    for i, l in enumerate(lines):
        if l.startswith(label) and i + 1 < len(lines):
            return lines[i + 1].rstrip(":").strip()
    return ""


def _shot(page: Page, cfg: Settings, pid: str, tag: str) -> None:
    cfg.shots_dir.mkdir(exist_ok=True)
    page.screenshot(path=str(cfg.shots_dir / f"{pid}-{tag}.png"))


def _mask(text: str, card_number: str) -> str:
    text = digits_keep(text)
    if card_number:
        text = text.replace(card_number, "****")
    return re.sub(r"\d{16}", "****", text)


def _capture(page: Page, cfg: Settings, pid: str, tag: str, card_number: str, screenshot: bool = False) -> None:
    """Save the page exactly as it is, for reviewing payments afterwards: <pid>-<tag>.txt (visible text), .html (full
    markup) and .json (url, title, time); with screenshot=True also .png (whole page). The card number is masked
    everywhere. A screenshot is taken ONLY of pages that cannot show the typed card (the bank's receipt and the merchant
    page); on the card form it would show the number, so it is never taken there. Never raises."""
    cfg.shots_dir.mkdir(exist_ok=True)
    base = cfg.shots_dir / f"{pid}-{tag}"
    meta = {"url": "", "title": "", "saved_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        meta["url"] = page.url
        meta["title"] = page.title()
    except Exception:
        pass
    try:
        Path(str(base) + ".txt").write_text(_mask(page.inner_text("body"), card_number), encoding="utf-8")
    except Exception:
        pass
    try:
        Path(str(base) + ".html").write_text(_mask(page.content(), card_number), encoding="utf-8")
    except Exception:
        pass
    if screenshot:
        try:
            page.screenshot(path=str(base) + ".png", full_page=True)
        except Exception:
            pass
    try:
        Path(str(base) + ".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _save_receipt(page: Page, cfg: Settings, pid: str, card_number: str, screenshot: bool = False) -> None:
    """The bank page as it is now (text + html, masked) for learning the real success/failure markers."""
    _capture(page, cfg, pid, "receipt", card_number, screenshot)


def digits_keep(text: str) -> str:
    """Latin-ize Persian digits without dropping other characters."""
    return text.translate(DIGITS_FA)

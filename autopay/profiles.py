"""Per-site knowledge: how to reach the gateway and where its fields are.

A Profile = how a payment row becomes a bank page (open_site), which selectors
the bank page uses (GatewaySelectors), and how the outcome looks (Result).
"""
import re
from dataclasses import dataclass
from typing import Callable, Optional, Tuple


@dataclass(frozen=True)
class GatewaySelectors:
    url_re: str                          # regex matching the bank gateway URL
    amount: str                          # element (text or input value) with the amount the bank will charge
    card: Optional[str]                  # single card input, or...
    card_parts: Optional[Tuple[str, ...]]  # ...one input per 4 digits
    cvv2: str
    exp_month: str
    exp_year: str
    otp_request: str
    otp: str
    pay: str
    captcha_input: Optional[str] = None
    captcha_img: Optional[str] = None
    captcha_refresh: Optional[str] = None   # the page's "new captcha" control (used when a person cannot read the image)
    merchant: Optional[str] = None       # element showing the merchant (optional)
    require_text: Tuple[str, ...] = ()   # substrings that must appear on the bank page (payee check)
    error: Optional[str] = None
    amount_factor: int = 1               # gateway amount = payment amount * factor (rial/toman)
    ready: Optional[str] = None          # selector proving the card form is usable (else token expired)


@dataclass(frozen=True)
class Result:
    status: Optional[str] = None         # element with success/failure text
    success_text: Optional[str] = None   # substring present only on success; None = cannot classify yet
    ref: Optional[str] = None            # tracking-code element
    url_re: Optional[str] = None         # result page URL (if the site navigates)
    ok_selector: Optional[str] = None    # same-page sites: non-empty text here = paid (e.g. the bank reference no.)
    fail_selector: Optional[str] = None  # same-page sites: non-empty text here = bank refused (message)
    finish_selector: Optional[str] = None  # after PAID: button that returns the user to the merchant (it must be clicked)
    extra: Tuple[Tuple[str, str], ...] = ()  # (label, selector) receipt fields to report, read BEFORE leaving the receipt


@dataclass(frozen=True)
class Profile:
    name: str
    open_site: Callable                  # (page, site_url, row) -> None; ends on the gateway
    gateway: GatewaySelectors
    result: Result
    validate: Callable                   # row -> error string or None
    label: Callable                      # row -> short non-secret label for logs/ledger
    expected_merchant: Optional[str] = None
    requires_policy: bool = False        # real-money profile: policy.json must exist and allow the payment


# ---------------------------------------------------------------- mock
def _mock_open_site(page, site_url, p):
    page.goto(site_url)
    page.fill("#payee_name", p["name"])
    page.fill("#dest_card", p["dest_card"])
    page.fill("#amount", str(p["amount"]))
    page.click("#site-submit")


def _mock_validate(r):
    if not (r.get("dest_card", "").isdigit() and len(r["dest_card"]) == 16 and r.get("amount", "").isdigit()):
        return "invalid dest_card/amount"


# ---------------------------------------------------------------- sadad
SADAD_PREFIX = "https://sadad.shaparak.ir/Purchase?Token="
# Links come in two shapes: /Purchase?Token=... (2026-10) and /VPG/Purchase?token=... (2026-11).
SADAD_LINK_RE = re.compile(r"^https://sadad\.shaparak\.ir/(VPG/)?Purchase(/Index)?\?token=[0-9A-Za-z]+$", re.I)


def _sadad_open_site(page, site_url, p):
    page.goto(p["url"])


def _sadad_validate(r):
    if not SADAD_LINK_RE.match(r.get("url", "")):
        return "url must look like https://sadad.shaparak.ir/[VPG/]Purchase?token=..."
    if not (r.get("amount", "").isdigit() or r.get("amount", "").lower() in ("", "auto")):
        return "amount must be digits (rial) or 'auto' (read it from the bank page)"


PROFILES = {
    "mock": Profile(
        name="mock",
        open_site=_mock_open_site,
        gateway=GatewaySelectors(
            url_re=r"/gateway/", amount="#gw-amount", merchant="#merchant",
            card="#card", card_parts=None, cvv2="#cvv2", exp_month="#exp_m", exp_year="#exp_y",
            captcha_input="#captcha", captcha_img="#captcha-img",
            otp_request="#otp-request", otp="#otp", pay="#pay", error="#gw-error", ready="#card",
        ),
        result=Result(url_re=r"/site/return/", status="#result-status",
                      success_text="پرداخت موفق", ref="#result-ref"),
        validate=_mock_validate,
        label=lambda r: f"card ****{r['dest_card'][-4:]}",
        expected_merchant="سایت مقصد",
    ),
    # Selectors read from the live page DOM 2026-10-18 (see docs/SADAD-GATEWAY.md).
    # #RetrivalRefNo filled = paid: CONFIRMED in a real payment 2026-10-19 (receipt text "پرداخت با
    # موفقیت انجام شد"). #cancle-message = refused is still only inferred from the page DOM.
    "sadad": Profile(
        name="sadad",
        open_site=_sadad_open_site,
        gateway=GatewaySelectors(
            url_re=r"^https://sadad\.shaparak\.ir/(VPG/)?Purchase", amount="#Amount",
            card=None, card_parts=("#CardNoPart1", "#CardNoPart2", "#CardNoPart3", "#CardNoPart4"),
            cvv2="#Cvv2", exp_month="#Month", exp_year="#Year",
            captcha_input="#Captcha", captcha_img="#captcha", captcha_refresh="#referesh-img",
            otp_request="#getOTP", otp="#Pin", pay="#doPayment",
            ready="#CardNoPart1",
            # The real wrong-captcha / wrong-OTP markup has NOT been observed yet, so this is a broad
            # list of the usual validation/alert containers. Only texts that are visible AND new since
            # before the click count (flow.visible_texts), and the page text is saved to shots/ whenever
            # one fires, so the first real error tells us the exact selector to tighten this to.
            error=("#cancle-message, .validation-summary-errors, .field-validation-error, "
                   ".text-danger, .alert-danger, .error-message, #errorMessage, #ErrorMessage, "
                   "[id*='error' i], [class*='error' i]"),
        ),
        result=Result(ok_selector="#RetrivalRefNo", fail_selector="#cancle-message", ref="#RetrivalRefNo",
                      finish_selector="#backTomerchant",
                      extra=(("شماره پیگیری", "#SystemTraceNo"), ("کد درگاه", "#UniqueTerminalCode"),
                             ("کارت", "#PrimaryAccNo"), ("بانک صادرکننده", "#IssBankName"),
                             ("نوع تراکنش", "#TransactionTypeName"), ("زمان تراکنش", "#PersianTransactionDate"))),
        validate=_sadad_validate,
        label=lambda r: f"token...{r['url'][-6:]}",
        requires_policy=True,
    ),
}

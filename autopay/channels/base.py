"""Contracts for the two human-in-the-loop steps, kept apart so each can change transport on its own.

  captcha : send an image, wait for the digits           (CaptchaChannel -> CaptchaService.solve)
  otp     : wait for the SMS code after we trigger it    (OtpChannel     -> OtpService.wait)

A channel is three small non-blocking methods; the *service* owns the loop, the timeout, the
validation (4-6 / 4-8 digits) and the freshness rule, so a new transport cannot get those wrong.

Freshness (the safety rule): only an answer that arrives AFTER the request was created is accepted.
OtpService.wait enforces the order  prepare -> trigger -> poll  so the caller cannot mis-order it.
Codes are never logged.
"""
import re
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional

DIGITS_FA = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
LENGTHS = {"captcha": (4, 6), "otp": (4, 8)}


def extract_code(text, kind: str = "otp") -> Optional[str]:
    """Works on a whole SMS (Persian digits accepted). The number after "رمز" wins (the LAST one: the bank SMS puts it
    after the amount), then after other keywords, else the first standalone digit run of the right length.
    Amounts with separators (1,000,000) are never a code."""
    if text is None:
        return None
    lo, hi = LENGTHS[kind]
    t = str(text).translate(DIGITS_FA)
    num = rf"(?<![\d,])(\d{{{lo},{hi}}})(?![\d,])"
    for kw in (r"رمز", r"کد|پویا|pin|otp|code"):
        m = re.findall(rf"(?:{kw})\D{{0,25}}?{num}", t, re.I)
        if m:
            return m[-1]
    m = re.search(num, t)
    return m.group(1) if m else None


UNREADABLE = "__captcha_unreadable__"   # CaptchaService.solve result: a person answered "I cannot read it" (no number)


@dataclass
class CaptchaRequest:
    pid: str
    png: bytes
    summary: str = ""                       # what is being paid; shown next to the image (the OTP is the only approval)
    created: float = field(default_factory=time.time)


@dataclass
class OtpRequest:
    pid: str
    summary: str = ""
    created: float = field(default_factory=time.time)
    state: dict = field(default_factory=dict)   # per-channel scratch (e.g. a message baseline)


class _Channel:
    name = "channel"

    def close(self, req) -> None:
        pass


class CaptchaChannel(_Channel):
    allow_skip = False   # True: a non-numeric answer from this channel means "send me another captcha" (see CaptchaService)

    def submit(self, req: CaptchaRequest) -> None:      # deliver the image; must not block
        raise NotImplementedError

    def poll(self, req: CaptchaRequest) -> Optional[str]:   # raw answer if it arrived after req.created, else None
        raise NotImplementedError


class OtpChannel(_Channel):
    def prepare(self, req: OtpRequest) -> None:         # record a baseline BEFORE the code is requested
        pass

    def poll(self, req: OtpRequest) -> Optional[str]:   # raw text (e.g. the whole SMS) newer than the baseline, else None
        raise NotImplementedError


class Notifier:
    """Result/status messages. Never affects money; failures are swallowed by the caller."""
    def notify(self, text: str) -> None:
        pass


def _safe(fn, *a):
    try:
        return fn(*a)
    except Exception:           # a broken channel must not break the others (or hide the payment outcome)
        return None


class CaptchaService:
    def __init__(self, channels: List[CaptchaChannel], interval: float = 0.25):
        self.channels, self.interval = channels, interval

    def solve(self, pid: str, png: bytes, summary: str, timeout: float) -> Optional[str]:
        req = CaptchaRequest(pid, png, summary)
        try:
            live = [c for c in self.channels if _safe(lambda c=c: (c.submit(req), True)[1])]
            deadline = time.time() + timeout
            while live and time.time() < deadline:
                for c in live:
                    raw = _safe(c.poll, req)
                    code = extract_code(raw, "captcha")
                    if code:
                        return code
                    if raw and str(raw).strip() and getattr(c, "allow_skip", False):
                        return UNREADABLE   # a person replied without a number: they could not read it, send another
                time.sleep(self.interval)
            return None
        finally:
            for c in self.channels:
                _safe(c.close, req)


class OtpService:
    def __init__(self, channels: List[OtpChannel], interval: float = 0.25):
        self.channels, self.interval = channels, interval

    def wait(self, pid: str, trigger: Callable[[], None], timeout: float, summary: str = "") -> Optional[str]:
        """prepare every channel -> trigger() (the click that makes the bank send the SMS) -> poll."""
        req = OtpRequest(pid, summary)
        try:
            live = [c for c in self.channels if _safe(lambda c=c: (c.prepare(req), True)[1])]
            trigger()                        # exceptions here belong to the caller
            deadline = time.time() + timeout
            while live and time.time() < deadline:
                for c in live:
                    code = extract_code(_safe(c.poll, req), "otp")
                    if code:
                        return code
                time.sleep(self.interval)
            return None
        finally:
            for c in self.channels:
                _safe(c.close, req)

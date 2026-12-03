"""Messenger-agnostic captcha / OTP / result channels.

Everything that depends on WHICH messenger carries the messages lives in ONE small class implementing `Messenger`
(see bale.py). The three channels below are written only against that contract, so changing the messenger means
writing one new class (and registering it in channels/__init__.py), not touching the payment flow or these channels.

  MessengerCaptcha  sends the captcha image + the payment summary to the chat, a person replies with the digits
  MessengerOtp      tells the chat an OTP was requested; the reply (or a forwarded SMS) carries the code
  MessengerNotifier sends the result of a payment

Rules every messenger must keep (they are what makes these channels safe):
  * only messages from the ONE configured chat count as answers (nothing from other chats, groups or bots);
  * `baseline()` marks "now" in the incoming stream; `newer_text(marker)` returns only text that arrived AFTER it,
    so an old message can never be taken as the answer to a new request.
"""
import time
from pathlib import Path
from typing import Optional

from .base import CaptchaChannel, Notifier, OtpChannel


class Messenger:
    name = "messenger"
    human_chat = False   # True only for a chat where a person reads the image and types the reply (enables "non-numeric reply = send another")

    def send_text(self, text: str) -> None:
        raise NotImplementedError

    def send_image(self, path: Path, caption: str):
        """Show the image to the person (a messenger that cannot display images may send it as a file).
        Returns a reference to the sent message (its id) when the messenger can tell, else None."""
        raise NotImplementedError

    def baseline(self):
        """A marker for 'now' in the incoming stream (any comparable value, e.g. an update id)."""
        raise NotImplementedError

    def newer_text(self, baseline, reply_to=None) -> Optional[str]:
        """Text of the newest incoming message after `baseline`, or None. The caller extracts the digits.
        With `reply_to` (a reference returned by send_image) ONLY messages that are replies to that message count."""
        raise NotImplementedError


class _Throttle:
    def __init__(self, every: float = 2.5):
        self.every, self.last = every, 0.0

    def ready(self) -> bool:
        if time.time() - self.last >= self.every:
            self.last = time.time()
            return True
        return False


class MessengerCaptcha(CaptchaChannel):
    """caption: "summary" = payment summary + instruction, "" / None / False = the bare image, any other text = exactly that text.
    reply_only: an answer counts only if it is a REPLY to the captcha message (other chatter in the chat is ignored).
    If the messenger cannot tell which message was sent, nothing is accepted (fails closed)."""

    def __init__(self, messenger: Messenger, shots_dir: Path, every: float = 2.5, caption="summary", reply_only: bool = False):
        self.m, self.shots_dir, self._t, self._base = messenger, Path(shots_dir), _Throttle(every), None
        self.caption = "" if caption in (None, False) else ("summary" if caption is True else str(caption))
        self.reply_only, self._ref = reply_only, None
        # A reply with no number means "I cannot read it, send another". Only for a person's chat, and only when the answer
        # must be a reply to the captcha message (otherwise ordinary chatter in the chat would look like that).
        self.allow_skip = bool(getattr(messenger, "human_chat", False)) and reply_only
        self.name = messenger.name

    def submit(self, req) -> None:
        self._base = self.m.baseline()
        self.shots_dir.mkdir(exist_ok=True)
        f = self.shots_dir / f"{req.pid}-captcha.png"
        f.write_bytes(req.png)
        if self.caption == "summary":
            text = f"کپچا پرداخت {req.pid} - فقط عدد را جواب بده"
            text = (req.summary + chr(10) * 2 + text) if req.summary else text
        else:
            text = self.caption
        self._ref = self.m.send_image(f, text)

    def poll(self, req) -> Optional[str]:
        if not self._t.ready():
            return None
        if self.reply_only:
            return self.m.newer_text(self._base, reply_to=self._ref) if self._ref is not None else None
        return self.m.newer_text(self._base)


class MessengerOtp(OtpChannel):
    def __init__(self, messenger: Messenger, every: float = 2.5):
        self.m, self._t = messenger, _Throttle(every)
        self.name = messenger.name

    def prepare(self, req) -> None:
        req.state[self.name] = self.m.baseline()
        self.m.send_text(f"رمز پویا پرداخت {req.pid} درخواست شد - کد را همین‌جا بفرست")

    def poll(self, req) -> Optional[str]:
        return self.m.newer_text(req.state[self.name]) if self._t.ready() else None


class MessengerNotifier(Notifier):
    def __init__(self, messenger: Messenger):
        self.m = messenger

    def notify(self, text: str) -> None:
        self.m.send_text(text)

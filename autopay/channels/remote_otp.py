"""`remote` OTP channel: the SMS is posted to a small service on the VPS (tools-hub/payment-otp,
https://tools.fijital.ir/payment-otp) and this script polls it.

Freshness is by sequence number: prepare() reads the server's current seq BEFORE the OTP is requested from the
bank; poll() only accepts a code with a higher seq, so an SMS that arrived earlier can never be used.
If the baseline cannot be read, the channel stays silent for this request (other channels still work).

  REMOTE_OTP_URL=https://tools.fijital.ir/payment-otp
  REMOTE_OTP_KEY=<the READ key; the phone only knows the WRITE key>
"""
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from .base import OtpChannel


class RemoteOtp(OtpChannel):
    name = "remote"

    def __init__(self, base_url: str, key: str, every: float = 2.0, timeout: float = 8.0):
        self.base, self.key, self.every, self.timeout = base_url.rstrip("/"), key, every, timeout
        self._last = 0.0

    def _get(self, after: int) -> dict:
        url = f"{self.base}/latest?after={int(after)}"
        r = urllib.request.Request(url, headers={"X-Key": self.key, "User-Agent": "autopay-client"})
        with urllib.request.urlopen(r, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def prepare(self, req) -> None:
        try:
            req.state["remote"] = int(self._get(0)["seq"])
        except Exception as e:
            req.state["remote"] = None
            print(f"[remote otp] cannot reach {self.base}: {type(e).__name__} - this channel is off for this payment",
                  file=sys.stderr)

    def poll(self, req) -> Optional[str]:
        base = req.state.get("remote")
        if base is None or time.time() - self._last < self.every:
            return None
        self._last = time.time()
        try:
            return self._get(base).get("code")
        except Exception:
            return None            # a network blip: try again next time

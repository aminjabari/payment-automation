import base64
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, Optional

from .messenger import Messenger

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


class HttpMessenger(Messenger):
    name = "http"

    def __init__(self, to: str, url: str, key: str = "", retries: int = 2, timeout: float = 25.0):
        self.to = str(to).strip()
        self.url = url.strip()
        parsed = urllib.parse.urlparse(self.url)
        if parsed.scheme == "http" and (parsed.hostname or "").lower() not in LOCAL_HOSTS:
            raise ValueError(f"HttpMessenger requires https:// for non-local URLs (got {self.url!r})")
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"HttpMessenger invalid URL scheme: {self.url!r}")
        self.key = key
        self.retries = max(0, retries)
        self.timeout = timeout
        self._seq = 0
        self._seen: Dict[int, tuple] = {}   # seq -> (text, str(reply_to))

    def _post_image(self, b64_image: str) -> str:
        payload = json.dumps({"image_base64": b64_image}).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "autopay-http",
        }
        if self.key:
            headers["X-API-Key"] = self.key

        for attempt in range(self.retries + 1):
            req = urllib.request.Request(self.url, data=payload, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    if data.get("success"):
                        return str(data.get("text") or "")
                    raise RuntimeError(f"HTTP service failed ({data.get('code')}): {data.get('error')}")
            except urllib.error.HTTPError as e:
                body_str = e.read().decode("utf-8", "replace")
                try:
                    err = json.loads(body_str)
                    code, msg = err.get("code", e.code), err.get("error", body_str)
                except Exception:
                    code, msg = e.code, body_str
                if e.code in (503, 429) and attempt < self.retries:
                    try:
                        wait = min(float(e.headers.get("Retry-After") or 2), 10.0)
                    except ValueError:
                        wait = 2.0
                    time.sleep(wait)
                    continue
                raise RuntimeError(f"HTTP service {e.code} ({code}): {msg}")

    def send_text(self, text: str) -> None:
        # Image-only HTTP endpoint; text notifications/OTP prompts are no-ops
        pass

    def send_image(self, path: Path, caption: str):
        b64 = base64.b64encode(Path(path).read_bytes()).decode("ascii")
        try:
            text = self._post_image(b64)
        except Exception as e:
            print(f"[http messenger] {e}", file=sys.stderr)
            raise
        self._seq += 1
        msg_id = str(self._seq)
        self._seen[self._seq] = (text, msg_id)
        return msg_id

    def baseline(self) -> int:
        return self._seq

    def newer_text(self, baseline: int, reply_to=None) -> Optional[str]:
        want_reply = str(reply_to) if reply_to is not None else None
        for seq in sorted(self._seen, reverse=True):
            text, replied = self._seen[seq]
            if seq > baseline and (want_reply is None or replied == want_reply):
                return text
        return None
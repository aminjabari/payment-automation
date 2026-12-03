"""Bale (بله) implementation of `Messenger`, talking to the Bale bot API directly (no helper script, no local files),
so it works the same on a laptop and on a server.

This is the ONLY file that knows about Bale. The captcha / OTP / result channels are in messenger.py and work with
any `Messenger`; to use another messenger write a class like this one and register it in channels/__init__.py.

Settings (all from the environment, see config.py):
  BALE_TOKEN    bot token (server: in the secrets env file). If empty, the local helper's ~/.claude/bale-bot.json is used.
  MESSENGER_TO  the ONE chat: a numeric chat id, or (local only) a contact name from ~/.claude/bale-bot.json

The captcha image is sent as a photo (BALE_IMAGE_AS=photo) or a file (default; photos did not download in the Bale
app on 2026-11-29, files did). Text replies work. Only the configured chat counts: messages from other chats are ignored.
"""
import json
import mimetypes
import os
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Dict, Optional

from .messenger import Messenger

API = "https://tapi.bale.ai"
LOCAL_CONFIG = Path.home() / ".claude" / "bale-bot.json"


def _norm(t: str) -> str:
    return t.replace("ي", "ی").replace("ك", "ک").replace("‌", "").replace(" ", "").lower()


class BaleMessenger(Messenger):
    name = "bale"
    human_chat = True   # a person reads the captcha in the chat and replies

    def __init__(self, to: str, token: str = "", image_as: str = "file", api: str = API,
                 local_config: Path = LOCAL_CONFIG, timeout: float = 30.0):
        self.to, self.api, self.timeout = str(to), api.rstrip("/"), timeout
        self.image_as = "photo" if image_as == "photo" else "file"   # how the captcha image is sent
        self._local_config = Path(local_config)
        self._cfg = None
        self.token = token or self._local()["token"]
        self._chat_id: Optional[int] = None
        self._seen: Dict[int, tuple] = {}        # update_id -> (text, id of the message it replies to), configured chat only
        self._last_fetch = 0.0

    # -- config helpers
    def _local(self) -> dict:
        if self._cfg is None:
            try:
                self._cfg = json.loads(self._local_config.read_text(encoding="utf-8"))
            except OSError:
                raise SystemExit("Bale: set BALE_TOKEN (or have ~/.claude/bale-bot.json for local use)")
        return self._cfg

    def chat_id(self) -> int:
        if self._chat_id is None:
            if self.to.lstrip("-").isdigit():
                self._chat_id = int(self.to)
            else:
                for name, v in self._local().get("contacts", {}).items():
                    if _norm(name) == _norm(self.to):
                        self._chat_id = int(v["chat_id"])
                        break
                else:
                    raise SystemExit(f"Bale contact '{self.to}' not found (use a numeric chat id)")
        return self._chat_id

    # -- raw API
    def _call(self, method: str, fields: Optional[dict] = None, file: Optional[tuple] = None) -> dict:
        url = f"{self.api}/bot{self.token}/{method}"
        if file:   # (field name, path)
            b = uuid.uuid4().hex
            body = b""
            for k, v in (fields or {}).items():
                body += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
            field, path = file
            name = os.path.basename(str(path))
            mt = mimetypes.guess_type(name)[0] or "application/octet-stream"
            body += (f'--{b}\r\nContent-Disposition: form-data; name="{field}"; filename="{name.encode("utf-8").decode("latin-1")}"\r\n'
                     f'Content-Type: {mt}\r\n\r\n').encode() + Path(path).read_bytes() + b"\r\n" + f"--{b}--\r\n".encode()
            req = urllib.request.Request(url, body, {"Content-Type": f"multipart/form-data; boundary={b}"})
        else:
            req = urllib.request.Request(url, json.dumps(fields or {}).encode("utf-8"),
                                         {"Content-Type": "application/json; charset=utf-8"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            try:
                return json.load(e)
            except Exception:
                return {"ok": False, "description": f"HTTP {e.code}"}

    # -- Messenger contract
    def send_text(self, text: str) -> None:
        r = self._call("sendMessage", {"chat_id": self.chat_id(), "text": text})
        if not r.get("ok"):
            raise RuntimeError(f"Bale sendMessage failed: {r.get('description')}")

    def send_image(self, path: Path, caption: str):
        method, field = ("sendPhoto", "photo") if self.image_as == "photo" else ("sendDocument", "document")
        r = self._call(method, {"chat_id": self.chat_id(), "caption": caption}, (field, Path(path)))
        if not r.get("ok"):
            raise RuntimeError(f"Bale send image failed: {r.get('description')}")
        return (r.get("result") or {}).get("message_id")       # lets the caller accept only replies to this message

    def _refresh(self) -> None:
        """Merge pending updates of the configured chat into memory (at most one fetch per second)."""
        if time.time() - self._last_fetch < 1.0:
            return
        self._last_fetch = time.time()
        r = self._call("getUpdates")
        for u in r.get("result", []) if r.get("ok") else []:
            m = u.get("message") or {}
            if m.get("chat", {}).get("id") == self.chat_id() and m.get("text"):
                self._seen[u["update_id"]] = (m["text"], (m.get("reply_to_message") or {}).get("message_id"))

    def baseline(self) -> int:
        self._last_fetch = 0.0
        self._refresh()
        return max(self._seen, default=0)

    def newer_text(self, baseline: int, reply_to=None) -> Optional[str]:
        self._refresh()
        for uid in sorted(self._seen, reverse=True):
            text, replied = self._seen[uid]
            if uid > baseline and (reply_to is None or replied == reply_to):
                return text
        return None

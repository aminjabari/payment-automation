"""`manual` channels: you type the answer in the terminal. One background thread reads one line per request.
No terminal (EOF) just means this channel never answers; the other channels keep working."""
import queue
import threading
from pathlib import Path
from typing import Optional

from .base import CaptchaChannel, OtpChannel


class _Stdin:
    def __init__(self, prompt: str):
        self.prompt, self.q = prompt, queue.Queue()

    def ask(self) -> None:
        def run():
            try:
                self.q.put(input(self.prompt))
            except (EOFError, OSError):
                pass
        threading.Thread(target=run, daemon=True).start()

    def get(self) -> Optional[str]:
        try:
            return self.q.get_nowait()
        except queue.Empty:
            return None


class ManualCaptcha(CaptchaChannel):
    name = "manual"

    def __init__(self, shots_dir: Path):
        self.shots_dir, self._in = Path(shots_dir), _Stdin("Enter the captcha: ")

    def submit(self, req) -> None:
        self.shots_dir.mkdir(exist_ok=True)
        f = self.shots_dir / f"{req.pid}-captcha.png"
        f.write_bytes(req.png)
        print(f"[{req.pid}] captcha image saved: {f}")
        if req.summary:
            print(req.summary)
        self._in.ask()

    def poll(self, req) -> Optional[str]:
        return self._in.get()


class ManualOtp(OtpChannel):
    name = "manual"

    def __init__(self):
        self._in = _Stdin("Enter the SMS code: ")

    def prepare(self, req) -> None:
        if req.summary:
            print(req.summary)
        self._in.ask()

    def poll(self, req) -> Optional[str]:
        return self._in.get()

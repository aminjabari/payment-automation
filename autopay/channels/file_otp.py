"""`file` OTP channel: another program writes the SMS text to a file (OTP_FILE); only a file modified after the request counts."""
from pathlib import Path
from typing import Optional

from .base import OtpChannel


class FileOtp(OtpChannel):
    name = "file"

    def __init__(self, path: Path):
        self.path = Path(path)

    def poll(self, req) -> Optional[str]:
        try:
            if self.path.exists() and self.path.stat().st_mtime > req.created:
                return self.path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            pass
        return None

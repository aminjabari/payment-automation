"""Settings come from environment variables / a local .env file.

Card data is read once from the environment and never written to logs,
screenshots, the ledger, or exception messages.
"""
import os
from dataclasses import dataclass, field
from pathlib import Path


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)  # real env wins over .env


@dataclass(frozen=True)
class Card:
    number: str = field(repr=False)
    cvv2: str = field(repr=False)
    exp_month: str = field(repr=False)
    exp_year: str = field(repr=False)

    def __repr__(self) -> str:  # never print card data
        return f"Card(****{self.number[-4:]})"


@dataclass(frozen=True)
class Settings:
    profile: str
    site_url: str
    card: Card
    otp_timeout: int
    captcha_timeout: int
    browser_channel: str   # msedge | chrome | "" (bundled chromium)
    ledger_path: Path
    shots_dir: Path
    policy_path: Path = Path("policy.json")
    captcha_channels: str = "messenger"   # comma list: messenger | <messenger name> | web | manual
    otp_channels: str = "remote"          # comma list: remote | messenger | <messenger name> | web | file | manual
    captcha_tries: int = 3                # a wrong captcha gets a fresh captcha, up to this many attempts in one run
    captcha_caption: str = "summary"      # "summary" | "" (image alone) | any text = exactly that caption
    captcha_reply_only: bool = True       # an answer counts only if it is a reply to the captcha message
    messenger: str = "bale"               # which messenger `messenger` means (see channels/__init__.py MESSENGERS)
    messenger_to: str = ""                # the ONE chat that gets captchas / OTP prompts / results ("" = no messenger)
    bale_token: str = ""
    bale_image_as: str = "file"           # file | photo: how the captcha image is sent in Bale
    http_messenger_url: str = ""
    http_messenger_key: str = ""
    http_messenger_to: str = ""           # optional override for http channel when running alongside another messenger
    remote_otp_url: str = ""              # the SMS inbox (sms_inbox.py): URL of its internal listener
    remote_otp_key: str = ""
    # only for the local-only channels (web / file); the server does not use them
    otp_host: str = "127.0.0.1"
    otp_port: int = 8765
    otp_file: Path = Path("otp.txt")
    inbox_key: str = ""


def _caption(v: str) -> str:
    v = v.strip()
    low = v.lower()
    if low in ("", "0", "false", "no", "off", "none"):
        return ""
    if low in ("1", "true", "yes", "on", "summary"):
        return "summary"
    return v


def load(root: Path, require_card: bool = True) -> Settings:
    load_dotenv(root / ".env")
    env = os.environ.get

    def need(name: str) -> str:
        v = env(name, "").strip()
        if not v:
            raise SystemExit(f"Missing required setting {name} (see .env.example)")
        return v

    if require_card:
        card = Card(
            number=need("CARD_NUMBER").replace(" ", "").replace("-", ""),
            cvv2=need("CARD_CVV2"),
            exp_month=need("CARD_EXP_MONTH").zfill(2),
            exp_year=need("CARD_EXP_YEAR")[-2:],
        )
    else:  # verify-only runs never type card data
        card = Card(number="0000000000000000", cvv2="", exp_month="", exp_year="")
    return Settings(
        profile=env("PROFILE", "mock"),
        site_url=need("SITE_URL"),
        card=card,
        otp_timeout=int(env("OTP_TIMEOUT", "120")),
        captcha_timeout=int(env("CAPTCHA_TIMEOUT", "180")),
        browser_channel=env("BROWSER_CHANNEL", "msedge"),
        ledger_path=root / env("LEDGER", "ledger.jsonl"),
        shots_dir=root / env("SHOTS_DIR", "shots"),
        policy_path=root / env("POLICY", "policy.json"),
        captcha_channels=env("CAPTCHA_CHANNELS", "messenger"),
        otp_channels=env("OTP_CHANNELS", "remote"),
        captcha_tries=max(1, int(env("CAPTCHA_TRIES", "3"))),
        captcha_caption=_caption(env("CAPTCHA_CAPTION", "summary")),
        captcha_reply_only=env("CAPTCHA_REPLY_ONLY", "1").strip().lower() not in ("0", "false", "no", "off"),
        messenger=env("MESSENGER", "bale"),
        messenger_to=env("MESSENGER_TO", ""),
        bale_token=env("BALE_TOKEN", ""),
        bale_image_as=env("BALE_IMAGE_AS", "file").strip().lower(),
        http_messenger_url=env("HTTP_MESSENGER_URL", ""),
        http_messenger_key=env("HTTP_MESSENGER_KEY", ""),
        http_messenger_to=env("HTTP_MESSENGER_TO", ""),
        remote_otp_url=env("REMOTE_OTP_URL", ""),
        remote_otp_key=env("REMOTE_OTP_KEY", ""),
        otp_host=env("INBOX_HOST", "127.0.0.1"),
        otp_port=int(env("OTP_PORT", "8765")),
        otp_file=root / env("OTP_FILE", "otp.txt"),
        inbox_key=env("INBOX_KEY", ""),
    )
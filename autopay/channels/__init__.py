"""Build the captcha / OTP / notifier services from the settings.

  CAPTCHA_CHANNELS=messenger       (messenger | <messenger name, e.g. bale, http> | web | manual)
  OTP_CHANNELS=remote              (remote | messenger | <messenger name> | web | file | manual)   several = first valid, fresh answer wins
  MESSENGER=bale                   which messenger `messenger` means, and who gets the result message
  MESSENGER_TO=<chat>              the ONE chat used for captchas, OTP prompts and results

The server uses only `messenger` (captcha) and `remote` (SMS inbox). `web`, `manual` and `file` are local-only
channels: their modules are imported only when selected, so a deployment can leave those files out.
The messenger is pluggable: write a `Messenger` class (see messenger.py / bale.py) and add one line to MESSENGERS.
"""
from dataclasses import dataclass
from typing import List, Optional

from .bale import BaleMessenger
from .base import CaptchaService, Notifier, OtpService
from .http_messenger import HttpMessenger
from .messenger import Messenger, MessengerCaptcha, MessengerNotifier, MessengerOtp
from .remote_otp import RemoteOtp


def _bale(cfg, to: str) -> Messenger:
    return BaleMessenger(to, cfg.bale_token, getattr(cfg, "bale_image_as", "file"))


def _http(cfg, to: str) -> Messenger:
    if not cfg.http_messenger_url:
        raise SystemExit("HTTP messenger needs HTTP_MESSENGER_URL in the settings")
    target = getattr(cfg, "http_messenger_to", "").strip() or to
    return HttpMessenger(target, cfg.http_messenger_url, getattr(cfg, "http_messenger_key", ""))


# messenger name -> factory(cfg, chat). A new messenger = one class + one line here.
MESSENGERS = {
    "bale": _bale,
    "http": _http,
}


@dataclass
class Services:
    captcha: CaptchaService
    otp: OtpService
    notifier: Notifier
    web: Optional[object] = None      # the local `web` channel's server, when selected

    def start(self) -> None:
        if self.web:
            self.web.start()

    def stop(self) -> None:
        if self.web:
            self.web.stop()


def _names(value: str) -> List[str]:
    return [x.strip().lower() for x in value.split(",") if x.strip()]


def build_services(cfg, messengers=None) -> Services:
    """`messengers` (name -> factory) can be passed in tests; it defaults to MESSENGERS."""
    registry = messengers if messengers is not None else MESSENGERS
    cap_names, otp_names = _names(cfg.captcha_channels), _names(cfg.otp_channels)
    web = None
    if "web" in cap_names or "web" in otp_names:
        from .local_web import LocalWeb
        web = LocalWeb(cfg.otp_host, cfg.otp_port, cfg.inbox_key)
    default_name = (cfg.messenger or "bale").lower()
    chat = cfg.messenger_to
    made = {}

    def target_for(name: str) -> str:
        if name == "http":
            return getattr(cfg, "http_messenger_to", "").strip() or chat
        return chat

    def messenger_for(channel_name: str, kind: str) -> Messenger:
        name = default_name if channel_name == "messenger" else channel_name
        if name not in registry:
            raise SystemExit(f"unknown messenger {name!r} (known: {', '.join(registry)})")
        dest = target_for(name)
        if not dest:
            raise SystemExit(f"{kind} channel {channel_name!r} needs MESSENGER_TO in the settings")
        if name not in made:
            made[name] = registry[name](cfg, dest)
        return made[name]

    def is_messenger(n: str) -> bool:
        return n == "messenger" or n in registry

    captcha = []
    for n in cap_names:
        if n == "web":
            captcha.append(web.captcha)
        elif is_messenger(n):
            captcha.append(MessengerCaptcha(messenger_for(n, "captcha"), cfg.shots_dir, caption=getattr(cfg, "captcha_caption", "summary"),
                                          reply_only=getattr(cfg, "captcha_reply_only", False)))
        elif n == "manual":
            from .manual import ManualCaptcha
            captcha.append(ManualCaptcha(cfg.shots_dir))
        else:
            raise SystemExit(f"unknown CAPTCHA_CHANNELS entry: {n!r} (messenger, {', '.join(registry)}, web, manual)")
    otp = []
    for n in otp_names:
        if n == "web":
            otp.append(web.otp)
        elif is_messenger(n):
            otp.append(MessengerOtp(messenger_for(n, "otp")))
        elif n == "file":
            from .file_otp import FileOtp
            otp.append(FileOtp(cfg.otp_file))
        elif n == "remote":
            if not (cfg.remote_otp_url and cfg.remote_otp_key):
                raise SystemExit("otp channel 'remote' needs REMOTE_OTP_URL and REMOTE_OTP_KEY in the settings")
            otp.append(RemoteOtp(cfg.remote_otp_url, cfg.remote_otp_key))
        elif n == "manual":
            from .manual import ManualOtp
            otp.append(ManualOtp())
        else:
            raise SystemExit(f"unknown OTP_CHANNELS entry: {n!r} (remote, messenger, {', '.join(registry)}, web, file, manual)")
    if not captcha or not otp:
        raise SystemExit("CAPTCHA_CHANNELS and OTP_CHANNELS must each list at least one channel")
    notifier = MessengerNotifier(messenger_for("messenger", "result")) if target_for(default_name) and default_name in registry else Notifier()
    return Services(CaptchaService(captcha), OtpService(otp), notifier, web)
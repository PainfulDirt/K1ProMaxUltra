"""Settings of the Pi services, read from the environment.

systemd loads /etc/k1-pi/k1-pi.env (EnvironmentFile=) into the environment;
pi/k1-pi.env.example documents every variable. An empty value means the
default. Error messages name the variable but never contain its value.
"""
import logging
import sys
from dataclasses import dataclass, fields
from typing import Mapping

NOTIFY_CHOICES = ("none", "ntfy", "telegram")
_TRUE = ("1", "true", "yes", "on")
_FALSE = ("0", "false", "no", "off")


def _raw(environ: Mapping[str, str], name: str):
    value = environ.get(name)
    if value is None:
        return None
    value = value.strip()
    return value if value else None


def env_str(environ: Mapping[str, str], name: str, default: str) -> str:
    value = _raw(environ, name)
    return default if value is None else value


def env_int(environ: Mapping[str, str], name: str, default: int) -> int:
    value = _raw(environ, name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        raise ValueError(f"{name}: not a number") from None


def env_float(environ: Mapping[str, str], name: str, default: float) -> float:
    value = _raw(environ, name)
    if value is None:
        return default
    try:
        result = float(value)
    except ValueError:
        raise ValueError(f"{name}: not a number") from None
    if result != result or result in (float("inf"), float("-inf")):
        raise ValueError(f"{name}: not a number")
    return result


def env_bool(environ: Mapping[str, str], name: str, default: bool) -> bool:
    value = _raw(environ, name)
    if value is None:
        return default
    if value.lower() in _TRUE:
        return True
    if value.lower() in _FALSE:
        return False
    raise ValueError(f"{name}: not a boolean (use 0 or 1)")


# fields whose value is a credential or contains one (an ntfy topic URL is
# enough to read and post to the topic)
_SECRET_FIELDS = frozenset(
    ("api_key", "ntfy_url", "ntfy_token", "telegram_token", "telegram_chat"))


@dataclass
class Settings:
    printer_url: str = "http://192.168.50.2:7125"
    printer_fallback_url: str = ""
    api_key: str = ""
    snapshot_url: str = "http://192.168.50.2:8080/snapshot"
    state_dir: str = "/var/lib/k1-pi"
    notify: str = "none"
    ntfy_url: str = ""
    ntfy_token: str = ""
    telegram_token: str = ""
    telegram_chat: str = ""

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "Settings":
        d = cls()
        notify = env_str(environ, "K1PI_NOTIFY", d.notify).lower()
        if notify not in NOTIFY_CHOICES:
            raise ValueError("K1PI_NOTIFY: must be none, ntfy or telegram")
        return cls(
            printer_url=env_str(environ, "K1PI_PRINTER_URL", d.printer_url),
            printer_fallback_url=env_str(
                environ, "K1PI_PRINTER_FALLBACK_URL", d.printer_fallback_url),
            api_key=env_str(environ, "K1PI_MOONRAKER_API_KEY", d.api_key),
            snapshot_url=env_str(environ, "K1PI_SNAPSHOT_URL", d.snapshot_url),
            state_dir=env_str(environ, "K1PI_STATE_DIR", d.state_dir),
            notify=notify,
            ntfy_url=env_str(environ, "K1PI_NTFY_URL", d.ntfy_url),
            ntfy_token=env_str(environ, "K1PI_NTFY_TOKEN", d.ntfy_token),
            telegram_token=env_str(
                environ, "K1PI_TELEGRAM_TOKEN", d.telegram_token),
            telegram_chat=env_str(environ, "K1PI_TELEGRAM_CHAT", d.telegram_chat),
        )

    def __repr__(self) -> str:
        parts = []
        for f in fields(self):
            value = getattr(self, f.name)
            if f.name in _SECRET_FIELDS:
                shown = "'<set>'" if value else "''"
            else:
                shown = repr(value)
            parts.append(f"{f.name}={shown}")
        return "Settings(" + ", ".join(parts) + ")"

    __str__ = __repr__


def setup_logging(name: str) -> logging.Logger:
    """Log to stderr (the journal adds the time stamp) at INFO."""
    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
        root.setLevel(logging.INFO)
    return logging.getLogger(name)

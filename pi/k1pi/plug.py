"""Smart plug of the K1 Max (FG15): the k1-plug CLI on the Pi.

    k1-plug status|on|off|cycle [--force]

The plug is any HTTP plug driven by URL templates (Tasmota defaults, Shelly
Gen2 example in pi/k1-pi.env.example). "off" and "cycle" ask the printer's
Moonraker first and refuse (exit 2) while it prints, is paused, or the hotend
is above 50 °C. --force overrides only "unreachable" (the printer does not
answer) and "Klipper is down" (shutdown or error: the last hotend reading was
above 50 °C, but it is stale and the heaters are off), never "printing" or
"hot".

Moonraker's own [power] device (pi/moonraker/power.conf) has no temperature
check: this command is the guarded way to switch the printer off by hand.

Turning the plug off through the printer's own Moonraker stops that Moonraker
too, so power on and power cycle come from here. The URLs can hold the plug's
password, so they are never printed or logged.
"""
import argparse
import json
import logging
import sys
import urllib.request
from dataclasses import dataclass
from typing import Mapping, Optional

from . import config, net
from .moonraker import Moonraker, MoonrakerError

log = logging.getLogger("k1pi.plug")

HOT_C = 50.0
TIMEOUT_S = 5.0


@dataclass(repr=False)
class PlugConfig:
    on_url: str = ""
    off_url: str = ""
    status_url: str = ""
    cycle_url: str = ""
    status_key: str = "POWER"
    on_value: str = "ON"

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "PlugConfig":
        d = cls()
        return cls(
            on_url=config.env_str(environ, "K1PI_PLUG_ON_URL", d.on_url),
            off_url=config.env_str(environ, "K1PI_PLUG_OFF_URL", d.off_url),
            status_url=config.env_str(environ, "K1PI_PLUG_STATUS_URL", d.status_url),
            cycle_url=config.env_str(environ, "K1PI_PLUG_CYCLE_URL", d.cycle_url),
            status_key=config.env_str(environ, "K1PI_PLUG_STATUS_KEY", d.status_key),
            on_value=config.env_str(environ, "K1PI_PLUG_ON_VALUE", d.on_value),
        )

    @property
    def configured(self) -> bool:
        return bool(self.status_url)

    def __repr__(self) -> str:
        urls = ", ".join(
            "%s=%s" % (n, "'<set>'" if getattr(self, n) else "''")
            for n in ("on_url", "off_url", "status_url", "cycle_url"))
        return "PlugConfig(%s, status_key=%r, on_value=%r)" % (
            urls, self.status_key, self.on_value)


class Plug:
    def __init__(self, cfg: PlugConfig, opener: net.Opener = net.default_opener):
        self.cfg = cfg
        self._opener = opener

    def _get(self, url: str) -> Optional[bytes]:
        try:
            return self._opener(urllib.request.Request(url, method="GET"),
                                TIMEOUT_S)
        except Exception as e:
            log.warning("plug request failed: %s", type(e).__name__)
            return None

    def status(self) -> Optional[bool]:
        """True on, False off, None when not configured, unreachable or the
        reply is not understood."""
        if not self.cfg.configured:
            return None
        data = self._get(self.cfg.status_url)
        if data is None:
            return None
        try:
            value = json.loads(data)
        except ValueError:
            return None
        for part in self.cfg.status_key.split("."):
            if not isinstance(value, dict) or part not in value:
                return None
            value = value[part]
        if isinstance(value, (dict, list)) or value is None:
            return None
        return str(value).lower() == self.cfg.on_value.lower()

    def _switch(self, url: str) -> bool:
        if not url:
            return False
        return self._get(url) is not None

    def on(self) -> bool:
        return self._switch(self.cfg.on_url)

    def off(self) -> bool:
        return self._switch(self.cfg.off_url)

    def cycle(self) -> bool:
        return self._switch(self.cfg.cycle_url)


def printer_busy(client) -> Optional[str]:
    """Why the printer must not lose power now, or None.

    "printing" (printing or paused), "hot" (extruder above 50 °C),
    "klipper_down" (Klipper shutdown or error, last extruder reading above
    50 °C) or "unreachable" (no answer, or an answer without the needed
    fields).
    """
    try:
        status = client.query({"webhooks": ["state"],
                               "print_stats": ["state"],
                               "extruder": ["temperature"]})
    except MoonrakerError:
        return "unreachable"
    try:
        state = str(status["print_stats"]["state"])
        temp = float(status["extruder"]["temperature"])
    except (KeyError, TypeError, ValueError):
        return "unreachable"
    webhooks = status.get("webhooks")
    klippy = webhooks.get("state") if isinstance(webhooks, dict) else None
    if klippy in ("shutdown", "error"):
        # no print runs and the heaters are off; the reading is the last
        # one before the shutdown
        return "klipper_down" if temp > HOT_C else None
    if state in ("printing", "paused"):
        return "printing"
    if temp > HOT_C:
        return "hot"
    return None


_REASON_TEXT = {
    "printing": "the printer is printing or paused",
    "hot": "the hotend is above %.0f °C" % HOT_C,
    "unreachable": "the printer's Moonraker does not answer (--force overrides)",
    "klipper_down": "Klipper is down and its last hotend reading was above "
                    "%.0f °C; that reading is stale. Let the hotend cool "
                    "(its fan keeps running), then --force overrides" % HOT_C,
}
FORCEABLE = ("unreachable", "klipper_down")

_URL_ENV = {"on": "K1PI_PLUG_ON_URL", "off": "K1PI_PLUG_OFF_URL",
            "cycle": "K1PI_PLUG_CYCLE_URL", "status": "K1PI_PLUG_STATUS_URL"}


def main(argv=None, environ: Optional[Mapping[str, str]] = None,
         opener: net.Opener = net.default_opener, client=None,
         fallback=None) -> int:
    parser = argparse.ArgumentParser(
        prog="k1-plug", description="Smart plug of the K1 Max")
    parser.add_argument("command", choices=("status", "on", "off", "cycle"))
    parser.add_argument("--force", action="store_true",
                        help="off/cycle even when the printer does not answer "
                             "or Klipper is down")
    args = parser.parse_args(argv)

    if environ is None:
        environ = config.load_env()
    try:
        cfg = PlugConfig.from_env(environ)
        if client is None:
            settings = config.Settings.from_env(environ)
            client = Moonraker(settings.printer_url, settings.api_key,
                               opener=opener)
            if settings.printer_fallback_url:
                fallback = Moonraker(settings.printer_fallback_url,
                                     settings.api_key, opener=opener)
    except ValueError as e:
        print("k1-plug: %s" % e, file=sys.stderr)
        return 1
    p = Plug(cfg, opener)

    url = getattr(cfg, args.command + "_url")
    if not url:
        print("k1-plug: %s is not set in %s"
              % (_URL_ENV[args.command], config.ENV_FILE), file=sys.stderr)
        return 1

    if args.command == "status":
        state = p.status()
        print({True: "on", False: "off", None: "unknown"}[state])
        return 0 if state is not None else 1

    if args.command in ("off", "cycle"):
        reason = printer_busy(client)
        if reason == "unreachable" and fallback is not None:
            reason = printer_busy(fallback)
        if reason is not None and not (reason in FORCEABLE and args.force):
            print("k1-plug: refusing %s: %s" % (args.command, _REASON_TEXT[reason]),
                  file=sys.stderr)
            return 2
        if reason == "unreachable":
            print("k1-plug: printer does not answer; --force given", file=sys.stderr)
        elif reason == "klipper_down":
            print("k1-plug: Klipper is down; --force given", file=sys.stderr)

    ok = getattr(p, args.command)()
    if not ok:
        print("k1-plug: %s failed (plug did not answer)" % args.command,
              file=sys.stderr)
        return 1
    print("k1-plug: %s sent" % args.command)
    return 0


if __name__ == "__main__":
    config.setup_logging("k1pi.plug")
    sys.exit(main())

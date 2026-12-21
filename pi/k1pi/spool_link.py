"""Spool <-> filament_store link (FG20 part 2).

When a print starts, k1-watch reports the filament_store key of the print
("<filament key>|<nozzle>", printer["filament_store"].key) and this hook
compares it with the active Spoolman spool (Moonraker's [spoolman]). A
mismatch gives one warning: the learned PA/flow of one filament would be
applied while another one is loaded.

    python3 -m k1pi.spool_link report    each spool and the nozzles that
                                         have learned values in the store

Names are compared after the filament_store normalisation (spaces -> "_",
quotes removed; custom/filament_store.py filament_key()), and a trailing Orca
preset suffix " @<printer>" on the key side is ignored. A spool can name its
store filament explicitly in the Spoolman extra field "k1_filament" of its
filament (a JSON string, as Spoolman stores extra values).

Registered in k1-watch's HOOKS only when K1PI_SPOOLMAN_URL is set.
"""
import argparse
import json
import logging
import re
import sys
import urllib.request
from typing import List, Mapping, Optional, Tuple

from . import config, net
from .moonraker import Moonraker, MoonrakerError
from .watch import TITLE, Action

log = logging.getLogger("k1pi.spool_link")

DEFAULT_NOZZLE = 0.4  # contract: old keys without "|" are the 0.4 nozzle
EXPORT_PATH = "/server/files/config/filament_store_export.json"
TIMEOUT_S = 5.0
_PRESET_SUFFIX = re.compile(r"_@.*$")

# replaced in tests
CLIENT_FACTORY = lambda s: Moonraker(s.printer_url, s.api_key)  # noqa: E731
OPENER: net.Opener = net.default_opener


def store_name(name: str) -> str:
    """filament_store's normalisation: spaces -> "_", quotes removed."""
    return str(name or "").replace(" ", "_").replace('"', "").replace("'", "")


def split_key(key: str) -> Tuple[str, Optional[float]]:
    """("<name>", nozzle) of "<name>|<nozzle>"; no "|" means the 0.4 nozzle,
    an unparsable nozzle gives None."""
    if "|" not in key:
        return key, DEFAULT_NOZZLE
    name, _, nozzle = key.rpartition("|")
    try:
        return name, float(nozzle)
    except ValueError:
        return name, None


def same_filament(spool_name: str, key_name: str) -> bool:
    a, b = store_name(spool_name), store_name(key_name)
    if not a:
        return False
    return a == b or _PRESET_SUFFIX.sub("", b) == a


def spool_filament_name(spool: dict) -> str:
    """The filament's extra field k1_filament (JSON-encoded) when set, else
    the filament's name."""
    fil = spool.get("filament") if isinstance(spool, dict) else None
    fil = fil if isinstance(fil, dict) else {}
    extra = fil.get("extra")
    raw = extra.get("k1_filament") if isinstance(extra, dict) else None
    if isinstance(raw, str) and raw.strip():
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw.strip()
        if isinstance(value, str) and value.strip():
            return value.strip()
    name = fil.get("name")
    return name if isinstance(name, str) else ""


def export_keys(doc: dict) -> List[str]:
    """The keys of doc["filaments"] (contract "filament_store export")."""
    filaments = doc.get("filaments") if isinstance(doc, dict) else None
    return list(filaments) if isinstance(filaments, dict) else []


def check(spool: Optional[dict], key: str, keys: List[str]) -> List[str]:
    """Warnings for the print's filament_store key against the active spool.
    `keys` (the store's export) is not needed for the name check; it is
    passed so that callers hand over everything they know."""
    if not spool:
        return []
    key_name = split_key(key)[0]
    name = spool_filament_name(spool)
    if not same_filament(name, key_name):
        return [f"Active spool #{spool.get('id')} is '{name}', but this print "
                f"uses '{key_name}'"]
    return []


def report(spools: List[dict], keys: List[str]) -> str:
    lines = []
    for spool in spools:
        if not isinstance(spool, dict):
            continue
        name = spool_filament_name(spool)
        nozzles = set()
        for key in keys:
            key_name, nozzle = split_key(key)
            if nozzle is not None and same_filament(name, key_name):
                nozzles.add(nozzle)
        what = ("learned values for nozzle "
                + ", ".join("%.1f" % n for n in sorted(nozzles))
                if nozzles else "no learned values")
        lines.append(f"#{spool.get('id')} {store_name(name)}: {what}")
    return "\n".join(lines)


# --- I/O ------------------------------------------------------------------------
def _spoolman_get(base_url: str, path: str):
    req = urllib.request.Request(base_url.rstrip("/") + path,
                                 headers={"Accept": "application/json"})
    return json.loads(OPENER(req, TIMEOUT_S))


def _export_keys(client) -> List[str]:
    try:
        return export_keys(json.loads(client.get_raw(EXPORT_PATH)))
    except (MoonrakerError, ValueError) as e:
        # FILAMENT_STORE_EXPORT has not run yet: the name check still works
        log.info("filament_store export: %s", type(e).__name__)
        return []


def hook(action: Action, settings: config.Settings) -> List[Action]:
    """k1-watch hook for filament_key actions: warn notify Actions. Never
    raises: any error is logged (its class only) and gives []."""
    if action.kind != "filament_key" or not settings.spoolman_url:
        return []
    key = action.data.get("key") if isinstance(action.data, dict) else None
    if not isinstance(key, str) or not key:
        return []
    try:
        client = CLIENT_FACTORY(settings)
        reply = client.get("/server/spoolman/spool_id")
        spool_id = reply.get("spool_id") if isinstance(reply, dict) else None
        if spool_id is None:
            return []
        spool = _spoolman_get(settings.spoolman_url,
                              "/api/v1/spool/%d" % int(spool_id))
        if not isinstance(spool, dict):
            raise ValueError("not a spool")
        warnings = check(spool, key, _export_keys(client))
    except Exception as e:
        log.warning("spool check failed: %s", type(e).__name__)
        return []
    return [Action("notify", TITLE, w, "warn") for w in warnings]


def main(argv=None, environ: Optional[Mapping[str, str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="k1-spool-link",
                                     description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=["report"])
    parser.parse_args(argv)
    if environ is None:
        environ = config.load_env()
    try:
        settings = config.Settings.from_env(environ)
    except ValueError as e:
        print("spool_link: %s" % e, file=sys.stderr)
        return 1
    if not settings.spoolman_url:
        print("spool_link: K1PI_SPOOLMAN_URL is not set", file=sys.stderr)
        return 1
    try:
        spools = _spoolman_get(settings.spoolman_url, "/api/v1/spool")
    except (OSError, ValueError) as e:
        print("spool_link: Spoolman: %s" % type(e).__name__, file=sys.stderr)
        return 1
    keys = _export_keys(CLIENT_FACTORY(settings))
    print(report(spools if isinstance(spools, list) else [], keys))
    return 0


if __name__ == "__main__":
    config.setup_logging("k1pi.spool_link")
    sys.exit(main())

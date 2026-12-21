"""k1-watch: printer watchdog (FG13), "part ready" (FG21) and the opt-in auto
power-off (FG15).

Polls the printer's Moonraker every K1PI_POLL_S seconds and sends messages
straight from the Pi (ntfy/Telegram), so a dead printer is still reported.

    python3 -m k1pi.watch                 service loop (systemd: k1-watch)
    python3 -m k1pi.watch --once          print one snapshot and the actions
                                          it gives; sends nothing
    python3 -m k1pi.watch --duration S    run the loop for S seconds
    python3 -m k1pi.watch --silence 2h    no messages for 2 h (0 = end);
                                          k1-silence wraps this (needs sudo)

Watch.step holds every rule and does no I/O; main() fetches, steps and runs
the actions. Only one action writes to the printer: power_off, behind
K1PI_AUTO_OFF=1, through Moonraker's power API (which honours
locked_while_printing).

Auto power-off cuts the power only when all of these hold, on two snapshots
in a row (poll interval apart):
  - a print completed (never a cancel or an error) and armed the auto-off,
    at least K1PI_AUTO_OFF_DELAY_S ago; a print start or any heater target
    above 0 disarms it until the next completed print
  - idle_timeout is "Idle" (Klipper enters Idle only while the G-code mutex
    is free; "Ready" can mean a command such as a shell script is running)
  - configfile.save_config_pending is false and the forced calibration has
    nothing waiting for its save (gcode_macro _CALIB_STATE.pending is
    empty): the post-print backup and SAVE_CONFIG run while these are set
  - every heater target is 0, the hotend is below 50 °C and the bed at or
    below K1PI_PART_READY_C
A field the reply lacks counts as "not safe". Moonraker does not expose the
G-code mutex itself, so a non-moving command started after Idle (a shell
script outside the calibration save) can't be seen; the guards above cover
the saves that write printer.cfg.
"""
import argparse
import json
import logging
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Callable, List, Mapping, NamedTuple, Optional

from . import config
from .moonraker import Moonraker, MoonrakerError
from .notify import Notifier
from .plug import Plug, PlugConfig

log = logging.getLogger("k1pi.watch")

TITLE = "K1 Max"
SILENCE_FILE = "/run/k1-pi/silence-until"
PRINTING = ("printing", "paused")
KLIPPY_BAD = ("shutdown", "error")

# replaced in tests
_monotonic = time.monotonic
_time = time.time
_sleep = time.sleep


@dataclass
class Snapshot:
    reachable: bool = False
    via_fallback: bool = False
    klippy_state: str = ""  # ready|startup|shutdown|error|disconnected|""
    state_message: str = ""
    print_state: str = ""
    filename: str = ""
    current_layer: int = 0
    filament_used: float = 0.0
    bed_temp: float = 0.0
    extruder_temp: float = 0.0
    idle_state: str = ""
    filament_key: str = ""
    plug_on: Optional[bool] = None
    # None: the reply did not say (counts as "not safe" for the auto-off)
    extruder_target: Optional[float] = None
    bed_target: Optional[float] = None
    other_target: Optional[float] = None  # highest target of other heaters
    save_config_pending: Optional[bool] = None
    calib_pending: bool = False  # forced calibration results await the save


@dataclass
class Action:
    kind: str  # notify|power_off|print_started|filament_key
    title: str = ""
    message: str = ""
    level: str = "info"
    data: dict = field(default_factory=dict)


@dataclass
class WatchConfig:
    poll_s: float = 10
    down_after_s: float = 60
    stall_after_s: float = 900
    part_ready_c: float = 35.0
    part_ready_timeout_s: float = 14400
    auto_off: bool = False
    auto_off_delay_s: float = 600
    auto_off_extruder_c: float = 50.0
    auto_off_bed_c: float = 35.0  # follows part_ready_c (from_env)
    plug_device: str = "_printer_plug"

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "WatchConfig":
        d = cls()
        part_ready_c = config.env_float(environ, "K1PI_PART_READY_C",
                                        d.part_ready_c)
        c = cls(
            poll_s=config.env_float(environ, "K1PI_POLL_S", d.poll_s),
            down_after_s=config.env_float(environ, "K1PI_DOWN_AFTER_S",
                                          d.down_after_s),
            stall_after_s=config.env_float(environ, "K1PI_STALL_AFTER_S",
                                           d.stall_after_s),
            part_ready_c=part_ready_c,
            # auto-off waits for "part ready", so one message says both
            auto_off_bed_c=part_ready_c,
            auto_off=config.env_bool(environ, "K1PI_AUTO_OFF", d.auto_off),
            auto_off_delay_s=config.env_float(environ, "K1PI_AUTO_OFF_DELAY_S",
                                              d.auto_off_delay_s),
            plug_device=config.env_str(environ, "K1PI_PLUG_DEVICE", d.plug_device),
        )
        for name, value in (("K1PI_POLL_S", c.poll_s),
                            ("K1PI_DOWN_AFTER_S", c.down_after_s),
                            ("K1PI_STALL_AFTER_S", c.stall_after_s),
                            ("K1PI_AUTO_OFF_DELAY_S", c.auto_off_delay_s)):
            if value <= 0:
                raise ValueError(f"{name}: must be > 0")
        return c


class Watch:
    """All rules; step() is pure (no I/O). `now` is a monotonic time in s."""

    def __init__(self, cfg: WatchConfig):
        self.cfg = cfg
        self.started = False          # a reachable, ready snapshot was seen
        # unreachable
        self.down_since: Optional[float] = None
        self.down_alerted = False     # the alarm was handled (sent or silenced)
        self.down_notified = False    # ... and actually sent: "back" follows
        self.powered_off = False      # we switched the printer off ourselves
        # link and klippy
        self.via_fallback = False
        self.klippy_bad = False
        self.last_klippy = ""
        # print
        self.last_print_state = ""
        self.last_filename = ""
        self.key_seen = ""
        self.stall_ref: Optional[float] = None
        self.stall_ref_t = 0.0
        self.stall_alerted = False
        self.part_armed_at: Optional[float] = None
        self.part_filename = ""
        self.completed_at: Optional[float] = None  # auto-off armed
        self.auto_off_done = False
        self.off_safe_seen = False    # the last snapshot passed the gate

    def step(self, now: float, snap: Snapshot, silenced: bool = False) -> List[Action]:
        actions: List[Action] = []

        def notify(message: str, level: str = "info") -> None:
            if not silenced:
                actions.append(Action("notify", TITLE, message, level))

        if not snap.reachable:
            self._unreachable(now, snap, notify, silenced)
            return actions

        # --- 1. back after an outage
        if self.down_notified:
            notify(f"Printer back ({snap.klippy_state or 'unknown'})")
        self.down_since = None
        self.down_alerted = self.down_notified = False
        self.powered_off = False

        # --- 2. fallback link
        if snap.via_fallback and not self.via_fallback:
            notify("Direct Ethernet link to the printer is down (LAN works): "
                   "LiDAR jobs fall back to the probe", "warn")
        elif not snap.via_fallback and self.via_fallback:
            notify("Direct Ethernet link to the printer is back")
        self.via_fallback = snap.via_fallback

        # --- 3. klippy state
        if snap.klippy_state in KLIPPY_BAD and not self.klippy_bad:
            self.klippy_bad = True
            text = snap.state_message[:300] or "no message"
            notify(f"Klipper {snap.klippy_state}: {text}", "error")
        elif snap.klippy_state == "ready" and self.klippy_bad:
            self.klippy_bad = False
            notify("Klipper ready again")
        self.last_klippy = snap.klippy_state

        # print data is only valid while klippy is ready
        if snap.klippy_state != "ready":
            return actions
        if not self.started:
            # the first snapshot is the baseline: no transitions from it
            self.started = True
            self.last_print_state = snap.print_state
            self.last_filename = snap.filename
            self.key_seen = snap.filament_key
            return actions
        self._print_rules(now, snap, notify, actions)
        self.last_print_state = snap.print_state
        self.last_filename = snap.filename
        return actions

    # --- rule 1 -------------------------------------------------------------
    def _unreachable(self, now: float, snap: Snapshot, notify,
                     silenced: bool) -> None:
        if self.powered_off and snap.plug_on is True:
            # switched on again after our auto-off: a printer that does not
            # come up is reported (without a plug status this can't be told)
            self.powered_off = False
        if snap.plug_on is False or self.powered_off:
            # switched off on purpose: no alarm; the clock starts again
            # once the plug is no longer known to be off
            self.down_since = None
            return
        if self.down_since is None:
            self.down_since = now
        if self.down_alerted or now - self.down_since < self.cfg.down_after_s:
            return
        self.down_alerted = True
        last = self.last_print_state
        level = "error" if last in PRINTING else "warn"
        what = (f"{last} {self.last_filename}".strip() if last else "unknown")
        notify(f"Printer unreachable for {int(now - self.down_since)} s "
               f"(last: {what})", level)
        # a silenced alarm counts as handled; "back" only follows a sent one
        self.down_notified = not silenced

    # --- rules 4-7 ----------------------------------------------------------
    def _print_rules(self, now: float, snap: Snapshot, notify, actions) -> None:
        cfg = self.cfg
        state, last = snap.print_state, self.last_print_state

        # 5. print start (a resume from paused is not a start)
        if state == "printing" and last not in PRINTING:
            actions.append(Action("print_started", data={"filename": snap.filename}))
            self.key_seen = ""
            self.stall_ref = None
            self.stall_alerted = False
            self.part_armed_at = None
            self.completed_at = None
            self.auto_off_done = False
            self.off_safe_seen = False
        if state in PRINTING and snap.filament_key and \
                snap.filament_key != self.key_seen:
            actions.append(Action("filament_key", data={"key": snap.filament_key}))
            self.key_seen = snap.filament_key

        # 4. stall: only while printing from layer 1 on
        if state == "printing" and snap.current_layer >= 1:
            if self.stall_ref is None or snap.filament_used > self.stall_ref:
                self.stall_ref = snap.filament_used
                self.stall_ref_t = now
            elif not self.stall_alerted and \
                    now - self.stall_ref_t >= cfg.stall_after_s:
                self.stall_alerted = True
                minutes = int((now - self.stall_ref_t) // 60)
                notify(f"No extrusion for {minutes} min "
                       f"(layer {snap.current_layer})", "warn")
        else:
            self.stall_ref = None

        # 6./7. a complete print arms "part ready" and the auto-off
        if state == "complete" and last in PRINTING:
            self.part_armed_at = now
            self.part_filename = snap.filename or self.last_filename
            self.completed_at = now
            self.auto_off_done = False
            self.off_safe_seen = False

        # 7. auto power-off (before 6: when both are due, one message)
        if self.completed_at is not None and _heater_target_set(snap):
            # someone heats (preheat, load filament, a manual job): no
            # auto-off until the next completed print
            self.completed_at = None
            self.off_safe_seen = False
            log.info("auto power-off disarmed: a heater target was set")
        due = cfg.auto_off and self.completed_at is not None and \
            not self.auto_off_done and state not in PRINTING and \
            now - self.completed_at >= cfg.auto_off_delay_s and \
            self._off_safe(snap)
        if due and not self.off_safe_seen:
            self.off_safe_seen = True  # one more safe snapshot is needed
            due = False
        elif not due:
            self.off_safe_seen = False
        if due:
            self.auto_off_done = True
            self.completed_at = None
            self.off_safe_seen = False
            self.powered_off = True
            actions.append(Action("power_off"))
            if self._part_ready_due(now, snap):
                # the printer goes dark: say "part ready" now, in one message
                notify("Powering the printer off after cooldown. "
                       + self._part_ready_text(snap))
            else:
                notify(f"Powering the printer off after cooldown "
                       f"(bed {snap.bed_temp:.0f} °C)")
            self.part_armed_at = None
            return

        # 6. part ready (held back for one poll while the power-off is about
        # to follow: then one message says both)
        if self.part_armed_at is not None and not self.off_safe_seen:
            if self._part_ready_due(now, snap):
                notify(self._part_ready_text(snap))
                self.part_armed_at = None
            elif now - self.part_armed_at > cfg.part_ready_timeout_s:
                self.part_armed_at = None

    def _off_safe(self, snap: Snapshot) -> bool:
        """The state part of the auto-off gate (see the module docstring)."""
        cfg = self.cfg
        return snap.idle_state == "Idle" and \
            snap.save_config_pending is False and not snap.calib_pending and \
            snap.extruder_target == 0 and snap.bed_target == 0 and \
            snap.other_target == 0 and \
            snap.extruder_temp < cfg.auto_off_extruder_c and \
            snap.bed_temp <= cfg.auto_off_bed_c

    def _part_ready_due(self, now: float, snap: Snapshot) -> bool:
        return self.part_armed_at is not None and \
            now - self.part_armed_at <= self.cfg.part_ready_timeout_s and \
            snap.bed_temp <= self.cfg.part_ready_c

    def _part_ready_text(self, snap: Snapshot) -> str:
        return (f"Part ready to remove: {self.part_filename} "
                f"(bed {snap.bed_temp:.0f} °C)")


def _heater_target_set(snap: Snapshot) -> bool:
    return any(t is not None and t > 0 for t in
               (snap.extruder_target, snap.bed_target, snap.other_target))


# --- I/O ----------------------------------------------------------------------
MAIN_HEATERS = ("extruder", "heater_bed")
QUERY = {
    "webhooks": ["state", "state_message"],
    "print_stats": ["state", "filename", "filament_used", "info"],
    "heater_bed": ["temperature", "target"],
    "extruder": ["temperature", "target"],
    "heaters": ["available_heaters"],
    "idle_timeout": ["state"],
    "configfile": ["save_config_pending"],
    # missing on configs without them: then not in the reply
    "gcode_macro _CALIB_STATE": ["pending"],
    "filament_store": ["key"],
}


def _num(value, kind=float, default=0):
    try:
        return kind(value)
    except (TypeError, ValueError):
        return default


def _str(value) -> str:
    return value if isinstance(value, str) else ""


def _sub(status, name) -> dict:
    value = status.get(name) if isinstance(status, dict) else None
    return value if isinstance(value, dict) else {}


def _target(obj: dict) -> Optional[float]:
    value = obj.get("target")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _snapshot_from_status(status: dict, via_fallback: bool) -> Snapshot:
    wh = _sub(status, "webhooks")
    ps = _sub(status, "print_stats")
    info = ps.get("info") if isinstance(ps.get("info"), dict) else {}
    pending = _sub(status, "configfile").get("save_config_pending")
    calib = _sub(status, "gcode_macro _CALIB_STATE").get("pending")
    return Snapshot(
        reachable=True, via_fallback=via_fallback,
        klippy_state=_str(wh.get("state")),
        state_message=_str(wh.get("state_message")),
        print_state=_str(ps.get("state")),
        filename=_str(ps.get("filename")),
        current_layer=_num(info.get("current_layer"), int, 0),
        filament_used=_num(ps.get("filament_used"), float, 0.0),
        bed_temp=_num(_sub(status, "heater_bed").get("temperature"), float, 0.0),
        extruder_temp=_num(_sub(status, "extruder").get("temperature"), float, 0.0),
        idle_state=_str(_sub(status, "idle_timeout").get("state")),
        filament_key=_str(_sub(status, "filament_store").get("key")),
        extruder_target=_target(_sub(status, "extruder")),
        bed_target=_target(_sub(status, "heater_bed")),
        other_target=0.0,
        save_config_pending=pending if isinstance(pending, bool) else None,
        calib_pending=bool(calib),
    )


def _other_heaters(status) -> List[str]:
    names = _sub(status, "heaters").get("available_heaters")
    if not isinstance(names, list):
        return []
    return [n for n in names if isinstance(n, str) and n not in MAIN_HEATERS]


def _other_target(client, names: List[str]) -> Optional[float]:
    """The highest target of the other heaters, None when unknown."""
    try:
        status = client.query({n: ["target"] for n in names})
    except MoonrakerError:
        return None
    targets = [_target(_sub(status, n)) for n in names]
    if any(t is None for t in targets):
        return None
    return max(targets)


def _try_client(client, via_fallback: bool) -> Optional[Snapshot]:
    try:
        status = client.query(QUERY)
    except MoonrakerError:
        status = None
    if status is not None:
        snap = _snapshot_from_status(status, via_fallback)
        others = _other_heaters(status)
        if others:
            snap.other_target = _other_target(client, others)
        return snap
    try:
        info = client.get("/server/info")
    except MoonrakerError:
        return None
    state = _str(info.get("klippy_state")) if isinstance(info, dict) else ""
    return Snapshot(reachable=True, via_fallback=via_fallback, klippy_state=state)


def fetch_snapshot(primary, fallback, plug: Optional[Plug]) -> Snapshot:
    """One snapshot: primary first, then the fallback (LAN) URL. The plug is
    read only when the printer does not answer."""
    snap = _try_client(primary, False)
    if snap is None and fallback is not None:
        snap = _try_client(fallback, True)
    if snap is not None:
        return snap
    plug_on = plug.status() if plug is not None and plug.cfg.configured else None
    return Snapshot(reachable=False, plug_on=plug_on)


def read_silence(path: str = SILENCE_FILE, now: Optional[float] = None) -> bool:
    """True while the wall-clock time in `path` lies in the future."""
    if now is None:
        now = _time()
    try:
        with open(path) as f:
            until = float(f.read().strip())
    except (OSError, ValueError):
        return False
    return until > now


def parse_duration(text: str) -> int:
    """'2h', '30m', '45s' or plain seconds; 0 ends the silence."""
    m = re.fullmatch(r"(\d+)([hms]?)", text.strip())
    if not m:
        raise ValueError("duration: use e.g. 2h, 30m, 90s or 0")
    return int(m.group(1)) * {"h": 3600, "m": 60, "s": 1, "": 1}[m.group(2)]


def write_silence(seconds: int, path: str) -> None:
    if seconds <= 0:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write("%.0f\n" % (_time() + seconds))
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


class Clients(NamedTuple):
    primary: object
    fallback: Optional[object]
    plug: Optional[Plug]
    notifier: object


def make_clients(settings: config.Settings, environ: Mapping[str, str]) -> Clients:
    primary = Moonraker(settings.printer_url, settings.api_key)
    fallback = (Moonraker(settings.printer_fallback_url, settings.api_key)
                if settings.printer_fallback_url else None)
    plug_cfg = PlugConfig.from_env(environ)
    plug = Plug(plug_cfg) if plug_cfg.configured else None
    return Clients(primary, fallback, plug, Notifier(settings))


FACTORY: Callable[[config.Settings, Mapping[str, str]], Clients] = make_clients

# Hooks for print_started and filament_key actions: hook(action, settings)
# returns more actions (notify only). register_hooks adds the spool link.
HOOKS: List[Callable[[Action, config.Settings], List[Action]]] = []


def register_hooks(settings: config.Settings) -> None:
    """The spool link (FG20) only when K1PI_SPOOLMAN_URL is set."""
    if settings.spoolman_url:
        from . import spool_link  # imports this module: not at the top
        if spool_link.hook not in HOOKS:
            HOOKS.append(spool_link.hook)


def _run_simple(action: Action, clients: Clients, settings, cfg: WatchConfig,
                snap: Snapshot) -> None:
    if action.kind == "notify":
        clients.notifier.send(action.title or TITLE, action.message, action.level)
    elif action.kind == "power_off":
        client = clients.fallback if (snap.via_fallback and clients.fallback) \
            else clients.primary
        try:
            client.post("/machine/device_power/device",
                        {"device": cfg.plug_device, "action": "off"})
            log.info("auto power-off sent (%s)", cfg.plug_device)
        except MoonrakerError as e:
            # cutting the power can kill Moonraker before it answers
            if clients.plug is not None and clients.plug.status() is False:
                log.info("auto power-off: no reply, but the plug is off")
                return
            log.warning("auto power-off failed: %s", e)
            clients.notifier.send(TITLE, "Auto power-off failed", "warn")


def execute(actions: List[Action], clients: Clients, settings: config.Settings,
            cfg: WatchConfig, snap: Snapshot) -> None:
    for action in actions:
        if action.kind in ("print_started", "filament_key"):
            for hook in list(HOOKS):
                try:
                    extra = hook(action, settings) or []
                except Exception as e:
                    log.warning("hook %s failed: %s",
                                getattr(hook, "__name__", "?"), type(e).__name__)
                    continue
                for a in extra:
                    if a.kind == "notify":
                        _run_simple(a, clients, settings, cfg, snap)
        else:
            _run_simple(action, clients, settings, cfg, snap)


def main(argv=None, environ: Optional[Mapping[str, str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="k1-watch", description=__doc__.split("\n")[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true",
                       help="print one snapshot and its actions; send nothing")
    group.add_argument("--duration", type=float, metavar="S",
                       help="run the loop for S seconds")
    group.add_argument("--silence", type=parse_duration, metavar="2h|30m|0",
                       help="no messages for this long (0 ends the silence)")
    args = parser.parse_args(argv)

    if args.silence is not None:
        write_silence(args.silence, SILENCE_FILE)
        if args.silence:
            print("k1-watch: silenced for %d s" % args.silence)
        else:
            print("k1-watch: silence ended")
        return 0

    if environ is None:
        environ = config.load_env()
    try:
        settings = config.Settings.from_env(environ)
        cfg = WatchConfig.from_env(environ)
    except ValueError as e:
        print("k1-watch: %s" % e, file=sys.stderr)
        return 1
    register_hooks(settings)
    clients = FACTORY(settings, environ)
    watch = Watch(cfg)

    if args.once:
        snap = fetch_snapshot(clients.primary, clients.fallback, clients.plug)
        actions = watch.step(_monotonic(), snap, False)
        print(json.dumps(asdict(snap)))
        for a in actions:
            print(json.dumps(asdict(a), ensure_ascii=False))
        return 0

    deadline = None if args.duration is None else _monotonic() + args.duration
    log.info("k1-watch started (poll %.0f s, notify %s, auto-off %s)",
             cfg.poll_s, settings.notify, "on" if cfg.auto_off else "off")
    while True:
        now = _monotonic()
        try:
            snap = fetch_snapshot(clients.primary, clients.fallback, clients.plug)
            actions = watch.step(now, snap, read_silence(SILENCE_FILE, _time()))
            execute(actions, clients, settings, cfg, snap)
        except Exception as e:  # keep watching; never log the text
            log.error("watch step failed: %s", type(e).__name__)
        if deadline is not None and now >= deadline:
            return 0
        wait = cfg.poll_s if deadline is None else min(cfg.poll_s, deadline - now)
        _sleep(max(wait, 0.0))


if __name__ == "__main__":
    config.setup_logging("k1pi.watch")
    sys.exit(main())

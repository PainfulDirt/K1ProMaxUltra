"""Render Klipper G-code macro templates off the printer, for tests.

The .cfg files are parsed with the RawConfigParser options Klipper's
configfile uses, and one macro's `gcode:` template is rendered with Klipper's
Jinja environment, a fake `printer` dict and `params`. The emitted G-code
lines come back as a list, which the tests check.

    cfg = load_cfg(*CFG_FILES)
    p = make_printer(cfg, {"extruder": {"temperature": 220.0}})
    out = render(cfg, "gcode_macro _CHAMBER_HEAT_SOAK", p, {"TEMP": "45"})
    out.lines, out.responses

jinja2 is a test-only dependency of the PC. Without it HAVE_JINJA is False and
ENV is None; the render tests skip then.
"""
import ast
import configparser
import copy
import pathlib
import shlex

try:
    import jinja2
    HAVE_JINJA = True
except ImportError:     # pragma: no cover - depends on the PC
    jinja2 = None
    HAVE_JINJA = False

ROOT = pathlib.Path(__file__).resolve().parents[1]

# repo-relative, read in this order (later wins); a missing file is skipped
CFG_FILES = ("microprobe.cfg", "start_end.cfg", "tuning.cfg")

# Klipper's gcode_macro environment (klippy/extras/gcode_macro.py)
ENV = (jinja2.Environment('{%', '%}', '{', '}',
                          extensions=['jinja2.ext.do'])
       if HAVE_JINJA else None)


class MacroError(Exception):
    """action_raise_error / action_emergency_stop in a rendered template."""


class Rendered(object):
    def __init__(self, text, responses, remote_calls):
        self.text = text
        self.lines = [l.strip() for l in text.split("\n") if l.strip()]
        self.responses = responses
        self.remote_calls = remote_calls

    def __repr__(self):
        return "Rendered(lines=%r, responses=%r)" % (self.lines,
                                                     self.responses)


def load_cfg(*paths):
    """RawConfigParser of `paths` (repo-relative or absolute), read in order,
    later wins, no [include] handling. No paths: CFG_FILES."""
    cfg = configparser.RawConfigParser(strict=False,
                                       inline_comment_prefixes=(';', '#'))
    for p in (paths or CFG_FILES):
        path = pathlib.Path(p)
        if not path.is_absolute():
            path = ROOT / path
        if path.is_file():
            with open(str(path), encoding="utf-8") as f:
                cfg.read_file(f, str(path))
    return cfg


def macro_vars(cfg, section):
    """Every variable_<name> of `section`, literal-evaluated like Klipper."""
    out = {}
    for opt in cfg.options(section):
        if opt.startswith("variable_"):
            out[opt[len("variable_"):]] = ast.literal_eval(cfg.get(section,
                                                                   opt))
    return out


def typed(value):
    """A raw option as configfile.settings shows it: bool, float, list of
    floats (comma list) or str."""
    s = value.strip()
    if s == "True":
        return True
    if s == "False":
        return False
    try:
        return float(s)
    except ValueError:
        pass
    if "," in s:
        try:
            return [float(x) for x in s.split(",")]
        except ValueError:
            pass
    return value


def merged(printer, overrides):
    """Deep copy of `printer` with `overrides` merged in: a dict merges key
    by key, any other value replaces."""
    out = copy.deepcopy(printer)
    _merge_into(out, overrides or {})
    return out


def _merge_into(dst, src):
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge_into(dst[k], v)
        else:
            dst[k] = copy.deepcopy(v)


def make_printer(cfg, overrides=None):
    """The fake `printer` status dict, built from `cfg`, with `overrides`."""
    p = {}
    settings = {}
    config = {}
    for sec in cfg.sections():
        kind = sec.split()[0]
        if kind == "gcode_macro":
            p[sec] = macro_vars(cfg, sec)
        elif kind == "output_pin":
            p[sec] = {"value": float(cfg.get(sec, "value", fallback="0"))}
        opts = dict((o, cfg.get(sec, o)) for o in cfg.options(sec))
        config[sec] = opts
        # Klipper keys configfile.settings by the lower-case section name
        settings[sec.lower()] = dict((o, typed(v)) for o, v in opts.items())
    p.update({
        "configfile": {"settings": settings, "config": config,
                       "save_config_pending": False,
                       "save_config_pending_items": {}},
        "save_variables": {"variables": {}},
        "print_stats": {"state": "standby", "filename": "",
                        "print_duration": 0.0},
        "idle_timeout": {"state": "Idle"},
        "extruder": {"temperature": 25.0, "target": 0.0,
                     "can_extrude": False},
        "heater_bed": {"temperature": 25.0, "target": 0.0},
        "toolhead": {"homed_axes": "xyz",
                     "position": {"x": 150.0, "y": 150.0, "z": 10.0},
                     "axis_minimum": {"x": -2.0, "y": -2.0},
                     "axis_maximum": {"x": 300.0, "y": 300.0},
                     "max_velocity": 500.0},
        "pause_resume": {"is_paused": False},
        "exclude_object": {"objects": []},
        "temperature_sensor chamber_temp": {"temperature": 22.0},
        "lidar": {"first_layer_armed": False},
        "twist_touch": {"applied": False},
    })
    if overrides:
        _merge_into(p, overrides)
    return p


def render(cfg, section, printer, params=None, rawparams=""):
    """Render the gcode option of `section` ("gcode_macro X" or
    "delayed_gcode X") against `printer`; raises MacroError on
    action_raise_error / action_emergency_stop."""
    if not HAVE_JINJA:
        raise RuntimeError("jinja2 missing")
    responses = []
    remote_calls = []

    def action_respond_info(msg):
        responses.append(msg)
        return ""

    def action_raise_error(msg):
        raise MacroError(msg)

    def action_emergency_stop(msg="action_emergency_stop"):
        raise MacroError("Shutdown due to " + msg)

    def action_call_remote_method(method, **kwargs):
        remote_calls.append((method, kwargs))
        return ""

    ctx = {}
    if section.split()[0] == "gcode_macro":
        ctx.update(printer.get(section, {}))
    ctx.update({
        "printer": printer,
        "action_respond_info": action_respond_info,
        "action_raise_error": action_raise_error,
        "action_emergency_stop": action_emergency_stop,
        "action_call_remote_method": action_call_remote_method,
    })
    if section.split()[0] == "gcode_macro":
        ctx["params"] = dict((str(k).upper(), str(v))
                             for k, v in (params or {}).items())
        ctx["rawparams"] = rawparams
    text = ENV.from_string(cfg.get(section, "gcode")).render(ctx)
    return Rendered(str(text), responses, remote_calls)


def index_of(lines, prefix):
    """Index of the first line starting with `prefix`, or -1."""
    for i, line in enumerate(lines):
        if line.startswith(prefix):
            return i
    return -1


def literal_of(line, key="VALUE"):
    """ast.literal_eval of the KEY=... argument of a SAVE_VARIABLE /
    SET_GCODE_VARIABLE line, quoted or not (split like Klipper: shlex)."""
    want = key.upper() + "="
    for tok in shlex.split(line)[1:]:
        if tok.upper().startswith(want):
            return ast.literal_eval(tok[len(want):])
    raise KeyError("%s not in %r" % (key, line))

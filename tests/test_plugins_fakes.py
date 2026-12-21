"""Fakes for the plugin tests (W2). Helpers only, no TestCase.

They extend tests/klippy_stub.py by subclassing or by new classes; the stub
itself is not changed. Python 3.7 compatible, stdlib only.

    load(name) -> module            custom/<name>.py through load_plugin
    FakeGCmd(params, gcode)         klippy's GCodeCommand
    ScriptedGCode()                 a FakeGCode that runs scripts line by line
    FakeHeater, FakeExtruder, FakeHeaterBed
    FakeZMesh, FakeBedMesh, FakeGCodeMove, FakePrintStats, FakeFan,
    FakeTempSensor, FakeProbe, FakeLoadCell, FakeLoadCellObj, FakeKeepOut,
    FakeStartReport, ToolheadWithStatus
"""
import sys

from tests.klippy_stub import FakeGCode, FakeToolhead, command_error, \
    load_plugin

_SENTINEL = object()


def load(name):
    """custom/<name>.py, loaded fresh; registered in sys.modules."""
    mod = load_plugin("custom/%s.py" % (name,))
    if sys.modules.get(mod.__name__) is not mod:
        sys.modules[mod.__name__] = mod
    return mod


# --- gcode -----------------------------------------------------------------
class FakeGCmd:
    """klippy's GCodeCommand. ``params`` maps upper-case names to strings
    (other values are converted with str()). Responses go to
    ``gcode.responses``."""

    error = command_error

    def __init__(self, params=None, gcode=None):
        self.params = dict((str(k).upper(), v if isinstance(v, str) else
                            str(v)) for k, v in (params or {}).items())
        self.gcode = gcode if gcode is not None else FakeGCode()

    def get_command_parameters(self):
        return dict(self.params)

    def get_commandline(self):
        return " ".join("%s=%s" % kv for kv in sorted(self.params.items()))

    def respond_info(self, msg, log=True):
        self.gcode.responses.append(msg)

    def respond_raw(self, msg):
        self.gcode.responses.append(msg)

    def get(self, name, default=_SENTINEL, parser=str, minval=None,
            maxval=None, above=None, below=None):
        value = self.params.get(name)
        if value is None:
            if default is _SENTINEL:
                raise self.error("Error on '%s': missing %s" % (name, name))
            return default
        try:
            value = parser(value)
        except (TypeError, ValueError):
            raise self.error("Error on '%s': unable to parse %s"
                             % (name, self.params[name]))
        if minval is not None and value < minval:
            raise self.error("Error on '%s': %s must have minimum of %s"
                             % (name, name, minval))
        if maxval is not None and value > maxval:
            raise self.error("Error on '%s': %s must have maximum of %s"
                             % (name, name, maxval))
        if above is not None and value <= above:
            raise self.error("Error on '%s': %s must be above %s"
                             % (name, name, above))
        if below is not None and value >= below:
            raise self.error("Error on '%s': %s must be below %s"
                             % (name, name, below))
        return value

    def get_int(self, name, default=_SENTINEL, minval=None, maxval=None):
        return self.get(name, default, parser=int, minval=minval,
                        maxval=maxval)

    def get_float(self, name, default=_SENTINEL, minval=None, maxval=None,
                  above=None, below=None):
        return self.get(name, default, parser=float, minval=minval,
                        maxval=maxval, above=above, below=below)


def _params(line):
    """'G1 X10 Y-2.5 F900' -> {'X': '10', 'Y': '-2.5', 'F': '900'};
    'CMD A=1 B=2' -> {'A': '1', 'B': '2'}."""
    out = {}
    for word in line.split()[1:]:
        if "=" in word:
            k, v = word.split("=", 1)
            out[k.upper()] = v
        elif word:
            out[word[0].upper()] = word[1:]
    return out


class ScriptedGCode(FakeGCode):
    """A FakeGCode that runs scripts line by line:

    - every non-empty line of run_script_from_command goes to ``lines``;
    - G0/G1 update ``xyz`` (G90 absolute by default, G91 relative);
    - ``on(word, fn)`` calls ``fn(line)`` for lines whose first word is
      ``word`` (case-insensitive); a key with a space ("G1 E") matches lines
      starting with it. A handler may raise; the rest of the script is then
      not run, as in klippy;
    - run_script (the async path) only records its lines in ``async_lines``.
    """

    def __init__(self):
        FakeGCode.__init__(self)
        self.lines = []
        self.async_lines = []
        self.handlers = []
        self.xyz = [0.0, 0.0, 0.0]
        self.absolute = True

    def on(self, word, fn):
        self.handlers.append((word.strip().upper(), fn))

    def _matches(self, key, line):
        up = line.upper()
        if " " in key:
            return up.startswith(key)
        return up.split()[0] == key

    def run_script_from_command(self, script):
        FakeGCode.run_script_from_command(self, script)
        for line in script.split("\n"):
            line = line.strip()
            if not line:
                continue
            self.lines.append(line)
            word = line.split()[0].upper()
            if word == "G90":
                self.absolute = True
            elif word == "G91":
                self.absolute = False
            elif word in ("G0", "G1"):
                p = _params(line)
                for i, axis in enumerate("XYZ"):
                    if axis in p:
                        v = float(p[axis])
                        self.xyz[i] = v if self.absolute else self.xyz[i] + v
            for key, fn in list(self.handlers):
                if self._matches(key, line):
                    fn(line)

    def run_script(self, script):
        FakeGCode.run_script(self, script)
        self.async_lines.extend(l.strip() for l in script.split("\n")
                                if l.strip())

    def lines_starting(self, prefix):
        return [l for l in self.lines if l.upper().startswith(prefix.upper())]


# --- heaters ---------------------------------------------------------------
class FakeHeater:
    def __init__(self, temp=25.0, target=0.0):
        self.temp = float(temp)
        self.target_temp = float(target)
        self.set_calls = []

    def get_temp(self, eventtime):
        return self.temp, self.target_temp

    def set_temp(self, degrees):
        self.target_temp = float(degrees)
        self.set_calls.append(float(degrees))

    def get_status(self, eventtime):
        return {"temperature": self.temp, "target": self.target_temp,
                "power": 0.0}


class FakeExtruder:
    def __init__(self, heater=None):
        self.heater = heater if heater is not None else FakeHeater()

    def get_heater(self):
        return self.heater

    def get_status(self, eventtime):
        return self.heater.get_status(eventtime)


class FakeHeaterBed:
    """[heater_bed]; with a ScriptedGCode (``gcode=`` or ``attach``) it
    handles ``M140 S``, ``M190 S`` (the wait ends at once: temp = target) and
    ``SET_HEATER_TEMPERATURE HEATER=heater_bed TARGET=``."""

    def __init__(self, target=0.0, temp=25.0, gcode=None):
        self.heater = FakeHeater(temp, target)
        if gcode is not None:
            self.attach(gcode)

    def attach(self, gcode):
        gcode.on("M140", self._m140)
        gcode.on("M190", self._m190)
        gcode.on("SET_HEATER_TEMPERATURE", self._set_heater)

    def _m140(self, line):
        self.heater.set_temp(float(_params(line).get("S", "0")))

    def _m190(self, line):
        self._m140(line)
        self.heater.temp = self.heater.target_temp

    def _set_heater(self, line):
        p = _params(line)
        if p.get("HEATER", "").lower() == "heater_bed":
            self.heater.set_temp(float(p.get("TARGET", "0")))

    def get_heater(self):
        return self.heater

    def get_status(self, eventtime):
        return self.heater.get_status(eventtime)


# --- bed mesh --------------------------------------------------------------
class FakeZMesh:
    """bed_mesh.ZMesh: params (min_x, max_x, min_y, max_y, ...), the probed
    matrix (rows along Y, columns along X) and the profile name."""

    def __init__(self, params, matrix, name="default"):
        self.mesh_params = dict(params)
        self.probed_matrix = [list(r) for r in matrix]
        self.name = name

    def get_mesh_params(self):
        return dict(self.mesh_params)

    def get_probed_matrix(self):
        return [list(r) for r in self.probed_matrix]

    def get_profile_name(self):
        return self.name

    def calc_z(self, x, y):
        """Bilinear on the probed matrix (enough for tests)."""
        m = self.probed_matrix
        p = self.mesh_params
        ny, nx = len(m), len(m[0])

        def idx(v, lo, hi, n):
            if n == 1 or hi == lo:
                return 0, 0.0
            f = (min(max(v, lo), hi) - lo) / (hi - lo) * (n - 1)
            i = min(int(f), n - 2)
            return i, f - i
        i, fx = idx(x, p["min_x"], p["max_x"], nx)
        j, fy = idx(y, p["min_y"], p["max_y"], ny)
        i1, j1 = min(i + 1, nx - 1), min(j + 1, ny - 1)
        z0 = m[j][i] * (1 - fx) + m[j][i1] * fx
        z1 = m[j1][i] * (1 - fx) + m[j1][i1] * fx
        return z0 * (1 - fy) + z1 * fy


class _BedMeshCalibrate:
    def __init__(self):
        self.zero_ref_pos = (153.0, 173.3)


class FakeBedMesh:
    def __init__(self, zmesh=None):
        self.z_mesh = zmesh
        self.set_calls = []
        self.bmc = _BedMeshCalibrate()

    def get_mesh(self):
        return self.z_mesh

    def set_mesh(self, mesh):
        self.set_calls.append(mesh)
        self.z_mesh = mesh

    def get_status(self, eventtime=None):
        m = self.z_mesh
        if m is None:
            return {"profile_name": "", "probed_matrix": [[]],
                    "mesh_matrix": [[]]}
        return {"profile_name": m.name,
                "probed_matrix": m.get_probed_matrix(),
                "mesh_matrix": m.get_probed_matrix()}


# --- motion ------------------------------------------------------------------
class FakeGCodeMove:
    """gcode_move: ``homing_origin`` is [0, 0, z_offset, 0]. set_move_transform
    swaps ``transform`` and returns the previous one."""

    def __init__(self, z_offset=0.0, transform=None):
        self.homing_origin = [0.0, 0.0, float(z_offset), 0.0]
        self.transform = transform
        self.reset_count = 0

    def get_status(self, eventtime=None):
        return {"homing_origin": list(self.homing_origin),
                "gcode_position": [0.0, 0.0, 0.0, 0.0],
                "absolute_coordinates": True}

    def set_move_transform(self, transform, force=False):
        old = self.transform
        self.transform = transform
        return old

    def reset_last_position(self):
        self.reset_count += 1


class ToolheadWithStatus(FakeToolhead):
    """A homed toolhead whose status has the K1 Max axis limits."""

    def __init__(self, position=None):
        FakeToolhead.__init__(self, position)
        self.homed_axes = "xyz"
        self.axis_minimum = [-2.0, -2.0, 0.0]
        self.axis_maximum = [306.5, 306, 300]

    def get_status(self, eventtime):
        st = FakeToolhead.get_status(self, eventtime)
        st["axis_minimum"] = list(self.axis_minimum)
        st["axis_maximum"] = list(self.axis_maximum)
        return st


# --- status objects ----------------------------------------------------------
class FakePrintStats:
    def __init__(self, state="standby", filename=""):
        self.state = state
        self.filename = filename

    def get_status(self, eventtime=None):
        return {"state": self.state, "filename": self.filename}


class FakeFan:
    def __init__(self, speed=0.0, rpm=None):
        self.speed = speed
        self.rpm = rpm

    def get_status(self, eventtime=None):
        return {"speed": self.speed, "rpm": self.rpm}


class FakeTempSensor:
    def __init__(self, temp=25.0):
        self.temp = temp

    def get_temp(self, eventtime):
        return self.temp, 0.0

    def get_status(self, eventtime=None):
        return {"temperature": self.temp}


# --- probes ------------------------------------------------------------------
class FakeProbe:
    """[probe] (the Microprobe): offsets (0, 20.3, z_offset)."""

    def __init__(self, z_offset=0.0):
        self.z_offset = float(z_offset)
        self.last_z_result = 0.0

    def get_offsets(self):
        return 0.0, 20.3, self.z_offset

    def get_status(self, eventtime=None):
        return {"last_z_result": self.last_z_result}


class FakeLoadCell:
    """The load cell's probe (what get_printer_probe returns)."""

    def __init__(self):
        self.last_z_result = 0.0
        self.probe_calls = []

    def cmd_PROBE(self, gcmd):
        self.probe_calls.append(gcmd)

    def get_status(self, eventtime=None):
        return {"last_z_result": self.last_z_result}


class FakeLoadCellObj:
    """The "load_cell_probe" printer object of Kalico aug2026."""

    def __init__(self, lc=None):
        self.lc = lc if lc is not None else FakeLoadCell()

    def get_printer_probe(self):
        return self.lc


# --- our plugins -------------------------------------------------------------
class FakeKeepOut:
    """keep_out stand-in: ``blocked(p0_xy, p1_xy)`` returns a zone name or
    None; check_segment records ``calls`` and raises when blocked."""

    def __init__(self, blocked=None):
        self.blocked = blocked if blocked is not None else (lambda a, b: None)
        self.calls = []

    def check_segment(self, p0_xy, p1_xy):
        self.calls.append((tuple(p0_xy[:2]), tuple(p1_xy[:2])))
        name = self.blocked(p0_xy, p1_xy)
        if name:
            raise command_error(
                "Keep-out: X%.1f Y%.1f to X%.1f Y%.1f crosses %s"
                % (p0_xy[0], p0_xy[1], p1_xy[0], p1_xy[1], name))


class FakeStartReport:
    def __init__(self):
        self.steps = []
        self.bed_stable_since = None

    def step(self, name, **kw):
        self.steps.append((name, kw))

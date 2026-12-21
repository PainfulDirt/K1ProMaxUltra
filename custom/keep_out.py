# Keep the toolhead out of zones where it would hit something
#
# The Microprobe sits 20.3mm behind the nozzle; in the middle at the back it
# hits the Z rod housing. Every G-code move is checked before anything moves.
# The zones are closed rectangles: a move into, through or along the edge of a
# zone counts as crossing it. A travel move that would cross a zone is routed
# in front of it; any other such move is refused with an error. A move that
# starts inside a zone (or on its edge) may leave it, as long as it ends
# outside the zone and never goes further back (towards +Y).
#
# Not checked here: homing moves, FORCE_MOVE / SET_KINEMATIC_POSITION and
# Kalico's probe helpers (SCREWS_TILT_CALCULATE, BED_MESH_CALIBRATE, ...),
# which move the toolhead directly. Our plugins check their own moves
# (toolhead.manual_move) with check_segment(p0_xy, p1_xy), which raises a
# command_error naming the zone.
#
#   [keep_out]
#   zone1: x_min, y_min, x_max, y_max    (nozzle coordinates)
#
# Lives in pellcorp-overrides/custom and is symlinked into klippy/plugins.
#
# This file may be distributed under the terms of the GNU GPLv3 license.


class KeepOut:
    def __init__(self, config):
        self.printer = config.get_printer()
        # (x_min, y_min, x_max, y_max) per zone; names in parallel ("zone4")
        self.zones = []
        self.names = []
        for i in range(1, 10):
            name = "zone%d" % (i,)
            zone = config.getfloatlist(name, None, count=4)
            if zone is not None:
                x0, y0, x1, y1 = zone
                self.zones.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
                self.names.append(name)
        self.next_transform = None
        self.last = None
        self.printer.register_event_handler("klippy:connect", self._connect)
        gcode = self.printer.lookup_object("gcode")
        gcode.register_command(
            "KEEP_OUT_STATUS", self.cmd_KEEP_OUT_STATUS,
            desc="Show the zones the toolhead is kept out of")

    def _connect(self):
        gcode_move = self.printer.lookup_object("gcode_move")
        self.next_transform = gcode_move.set_move_transform(self, force=True)
        gcode_move.reset_last_position()

    def get_position(self):
        self.last = self.next_transform.get_position()
        return list(self.last)

    def _crosses(self, p0, p1, zone):
        # Liang-Barsky clip of the XY segment against the closed rectangle:
        # touching an edge or a corner counts
        x0, y0, x1, y1 = zone
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        t0, t1 = 0.0, 1.0
        for p, q in ((-dx, p0[0] - x0), (dx, x1 - p0[0]),
                     (-dy, p0[1] - y0), (dy, y1 - p0[1])):
            if p == 0.0:
                if q < 0.0:
                    return False
                continue
            t = q / p
            if p < 0.0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
            if t0 > t1:
                return False
        return True

    @staticmethod
    def _inside(pt, zone):
        x0, y0, x1, y1 = zone
        return x0 <= pt[0] <= x1 and y0 <= pt[1] <= y1

    def _blocked_index(self, p0, p1):
        """Index of the first zone the XY segment p0-p1 crosses, or None.
        A segment that starts inside a zone (or on its edge) may leave that
        zone: it must end outside it and never go further back."""
        for i, zone in enumerate(self.zones):
            if self._inside(p0, zone):
                if (not self._inside(p1, zone)
                        and p1[1] <= p0[1] + 1e-9):
                    continue
                return i
            if self._crosses(p0, p1, zone):
                return i
        return None

    def _blocked(self, p0, p1):
        # the zone tuple or None (lidar.py's reach check uses this)
        i = self._blocked_index(p0, p1)
        return None if i is None else self.zones[i]

    def _error(self, p0, p1, i):
        z = self.zones[i]
        return self.printer.command_error(
            "Keep-out: X%.1f Y%.1f to X%.1f Y%.1f crosses %s"
            " (X%.0f-%.0f Y%.0f-%.0f)" % (p0[0], p0[1], p1[0], p1[1],
                                          self.names[i], z[0], z[2], z[1],
                                          z[3]))

    def check_segment(self, p0_xy, p1_xy):
        """Raise command_error naming the zone if the XY segment from p0_xy
        to p1_xy (nozzle coordinates) crosses a zone. For moves our plugins
        make themselves (toolhead.manual_move bypasses the G-code check)."""
        i = self._blocked_index(p0_xy, p1_xy)
        if i is not None:
            raise self._error(p0_xy, p1_xy, i)

    def get_status(self, eventtime):
        return {"zones": [{"name": n, "x_min": z[0], "y_min": z[1],
                           "x_max": z[2], "y_max": z[3]}
                          for n, z in zip(self.names, self.zones)]}

    def _detour(self, start, newpos):
        safe_y = min(z[1] for z in self.zones) - 1.0
        z = max(start[2], newpos[2])
        pts = [[start[0], min(start[1], safe_y), z] + list(start[3:]),
               [newpos[0], min(newpos[1], safe_y), z] + list(start[3:])]
        path = [list(start)] + pts + [list(newpos)]
        for a, b in zip(path, path[1:]):
            if self._blocked(a, b):
                return None
        return pts

    def move(self, newpos, speed):
        start = self.last if self.last is not None else newpos
        i = self._blocked_index(start, newpos)
        if i is not None:
            travel = all(abs(a - b) < 1e-9 for a, b in zip(start[3:], newpos[3:]))
            pts = self._detour(start, newpos) if travel else None
            if pts is not None:
                for p in pts:
                    if any(abs(a - b) > 1e-9 for a, b in zip(p, self.last or start)):
                        self.next_transform.move(p, speed)
                        self.last = list(p)
                self.next_transform.move(newpos, speed)
                self.last = list(newpos)
                return
            raise self._error(start, newpos, i)
        self.next_transform.move(newpos, speed)
        self.last = list(newpos)

    def cmd_KEEP_OUT_STATUS(self, gcmd):
        for n, z in zip(self.names, self.zones):
            gcmd.respond_info("Keep-out %s: X%.1f-%.1f Y%.1f-%.1f (closed)"
                              % (n, z[0], z[2], z[1], z[3]))


def load_config(config):
    return KeepOut(config)

# Development

[← README](../README.md)

## Layout

```
tuning.cfg               all the printer-side changes (included from printer.cfg, line 1)
printer.cfg, *.cfg       Pellcorp overrides: only the lines that differ from Pellcorp's files
printer.cfg.save_config  SAVE_CONFIG block: probe offset, input shaper, MPC/PID, meshes
variables.cfg            switches and saved values (Klipper's save_variables)
grumpyscreen.ini         touch screen settings
custom/                  Kalico plugins, the LiDAR driver, boot and ops scripts: see custom/README.md
helper/                  the LiDAR service on the Pi
  lidar_service.py       captures and analysis
  lidar_bands.py, lidar_camera.py, lidar_pa_flow.py, lidar_trend.py   its analysis modules
  k1-lidar.service       systemd unit (runs as user k1lidar)
  install.sh             sudo sh helper/install.sh
  spike_*.py             spikes FL8-FL10 (see below)
pi/                      optional Pi services, one component at a time (see docs/pi.md)
  install.sh             sudo sh pi/install.sh <component>
  k1-pi.env.example      every K1PI_* setting with its default (secrets left empty)
  k1pi/                  the Python package (watch, timelapse, plug, detector, Spoolman link, notify)
  systemd/, moonraker/   units and Moonraker snippets
  spikes/                spikes FG11/FG22
kalico-nov2026/          Kalico nov2026 and phase correction on any Simple AF K1: guide, setup.sh, libraries
screen/                  the touch screen of this printer (GrumpyScreen fork): see screen/README.md
orcaslicer/              OrcaSlicer 2.4 profiles (5 nozzles, 59 processes, 13 filaments): see orcaslicer/README.md
docs/                    this documentation
ci/check.sh              repo checks: syntax, shellcheck, Python 3.7, cfg lint, secret scan, tests
tests/                   unit tests: python3 -I -m unittest discover -s tests -t .
```

## Checks

```sh
sh ci/check.sh                                    # everything GitHub runs
python3 -I -m unittest discover -s tests -t .     # only the unit tests
```

The tests need Python 3 with `jinja2` and `numpy`, no printer. shellcheck and busybox are used when installed. Code in `custom/*.py` runs on the printer's **Python 3.7**.

## Rules

- **The printer's checkout is where commits come from** (`/usr/data/pellcorp-overrides`): its backup commits and pushes there, so commit there too, or the history forks.
- That backup rewrites the root `*.cfg` files. Comments in `printer.cfg` don't survive it; put settings and comments into `tuning.cfg`.
- `.gitignore` is an allowlist: a new top-level file or folder has to be added there.
- Plugins reload only on a full service restart (`/etc/init.d/S55klipper_service restart`), not on `RESTART`.
- No heavy computing on the K1: ~200 MB of RAM, and a stalled host stops the print.

Open review findings and decisions are in [FOLLOWUPS.md](../FOLLOWUPS.md).

## Spikes

Small experiments that decide whether a feature is worth building. Each script's docstring says what it measures and the go/no-go rule.

- **FL8-FL10** (`helper/spike_shrink.py`, `spike_zdrift.py`, `spike_tare.py`): print shrink, Z drift during heat-up, load-cell tare with a part on the bed.
- **FG11/FG22** (`pi/spikes/loadcell_log.py`, `loadcell_report.py`): load-cell logging during prints, and the report.

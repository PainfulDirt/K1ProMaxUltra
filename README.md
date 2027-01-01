# K1ProMaxUltra

[![ci](https://github.com/PainfulDirt/K1ProMaxUltra/actions/workflows/ci.yml/badge.svg)](https://github.com/PainfulDirt/K1ProMaxUltra/actions/workflows/ci.yml)

A Creality **K1 Max** tuned for one thing: an accurate first layer on a **glass bed**, print after print, without touching anything by hand.

It runs [Pellcorp's Simple AF](https://github.com/pellcorp/creality) with [Kalico](https://github.com/KalicoCrew/kalico) and measures the bed three ways:

- the **stock load cells** find Z=0 by touching the bed with the nozzle itself,
- the **stock LiDAR**, driven by an open driver, makes the bed mesh in under a minute and measures pressure advance and the printed first layer,
- a **Microprobe V2** homes Z, checks the nozzle touch and takes over whenever the LiDAR can't.

| | |
|---|---|
| ![Home page of the touch screen](screen/screenshots/home_idle.png) | ![A print start, step by step](screen/screenshots/start_true_zero.png) |
| ![Overview of the printer's state](screen/screenshots/printer_overview_idle.png) | ![Print status with the print checks](screen/screenshots/print_status.png) |

*The touch screen is part of this repo too: [screen/](screen/README.md).*

> **This is the live configuration of one specific printer**, not a ready-made package. Copy ideas and plugins freely, but read [Using this on your own K1](docs/install.md) first: a wrong offset drives a hot nozzle into the bed. For the LiDAR alone, on any K1 Max, there is [FreeTheBeam](https://github.com/PainfulDirt/FreeTheBeam).

## What happens when a print starts

The slicer only sends `START_PRINT`. The printer does the rest, about 13 minutes on average, most of it waiting for the glass and heating:

1. **Checks.** Filament loaded? File sliced for the fitted nozzle? If not, it stops before anything heats.
2. **Home**, then calibrations that are due (optional).
3. **Nozzle cleaning** on the edge of the bed, then the **glass soak**: the glass bends while it heats, so the printer watches it until it stops moving.
4. **Z homing again**, now hot, and the **bed mesh** of the area to be printed.
5. **True Zero.** The clean nozzle touches the bed. That contact is Z=0, and the Microprobe checks it.
6. **Filament values** saved for this filament and nozzle: flow, pressure advance, Z offset.
7. **Purge** next to the print, and off it goes. Optionally the LiDAR measures the first layer once it is printed.

The soak, the cleaning, the touch, the calibrations and the LiDAR steps each have a [switch](docs/switches-and-commands.md#switches) in Fluidd and on the touch screen.

## Results

Measured on this printer; the details are in [docs/lidar.md](docs/lidar.md#lidar-vs-microprobe).

| | LiDAR | Microprobe |
|---|---|---|
| Full-bed mesh | 40 s (12×12) | ~13 min (12×12) |
| Error against 36 nozzle touches, hot bed | 18.3 µm rms | 18.9 µm rms |
| Printed first layer, spread over 9 pads (LiDAR: 20×20 mesh level, 80 s) | 16.8 µm rms | 17.7 µm rms |

## Documentation

| Page | What's in it |
|---|---|
| [Features](docs/features.md) | what is different from a stock Simple AF install, and why |
| [Switches and commands](docs/switches-and-commands.md) | every switch, button and console command |
| [LiDAR](docs/lidar.md) | bed mesh, calibrations, first-layer check, pressure advance, flow, camera |
| [Touch screen](screen/README.md) | the GrumpyScreen fork: pictures, install, build |
| [OrcaSlicer profiles](orcaslicer/README.md) | 5 nozzles, 13 filaments, and why the settings are what they are |
| [Updates and maintenance](docs/maintenance.md) | updates with rollback, cleanup, SSH, backups to this repo |
| [Network and the Pi](docs/pi.md) | the LiDAR service, optional services, phone notifications |
| [Using this on your own K1](docs/install.md) | what you need, what to change, the steps |
| [Kalico nov2026 and phase correction](kalico-nov2026/README.md) | the same versions on any Simple AF K1, with any probe |
| [Printer checklist](docs/printer-checklist.md) | what to check before the first print, with this printer's results |
| [Known limitations](docs/known-limitations.md) · [Roadmap](docs/roadmap.md) | what doesn't work yet, and what is next |
| [Development](docs/development.md) | layout of the repo, tests, rules for commits |
| [custom/](custom/README.md) · [LiDAR notes](custom/LIDAR-NOTES.md) | every plugin and script; the reverse-engineered LiDAR protocol |

## The repo in short

```
tuning.cfg       all the printer-side changes, commented
printer.cfg ...  Pellcorp's overrides: only the lines that differ
custom/          Kalico plugins, LiDAR driver, boot and update scripts
helper/, pi/     the LiDAR service and optional services on a Raspberry Pi
screen/          the touch screen
kalico-nov2026/  Kalico nov2026 and phase correction for any Simple AF K1
orcaslicer/      slicer profiles
docs/            the documentation
```

It is the printer's own **Pellcorp config overrides** folder: the printer commits and pushes here by itself, and after a Pellcorp update everything is applied again.

## Credits

- [Pellcorp / Simple AF](https://github.com/pellcorp/creality), [Kalico](https://github.com/KalicoCrew/kalico), and Pellcorp's [load-cell work](https://github.com/pellcorp/creality/issues/1500) built on OpenCentauri's hx711s driver
- The LiDAR grid calibration (`LIDAR_GRID_CALIBRATE`) follows [Axis Twist Mesh](https://github.com/sterling5241/axis-mesh) by sterling5241: its agreeing-taps method and its analysis (X curve, Y curve, interaction, suspect points, edge checks), used with the author's permission
- `screen/` is a fork of Pellcorp's [GrumpyScreen](https://github.com/pellcorp/grumpyscreen) (GPLv3, from GuppyScreen), built with LVGL; `screen/LICENSE`
- The profiles in `orcaslicer/` start from Creality's and Elegoo's presets
- `twist_touch.py`, `keep_out.py` and `lidar.py` are GPLv3, like Klipper and Kalico

Use at your own risk. This drives a hot nozzle into the bed on purpose.

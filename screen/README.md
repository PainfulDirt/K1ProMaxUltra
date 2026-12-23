# K1 Max touch screen (GrumpyScreen fork)

[← README](../README.md)

The touch screen of this printer: Pellcorp's
[GrumpyScreen](https://github.com/pellcorp/grumpyscreen) with a new look and a
**Printer** tab for the macros and switches in this repo.

> **Made for one printer.** The Printer tab calls macros from this repo's
> `tuning.cfg` and plugins from `custom/` (True Zero, LiDAR, start switches,
> maintenance, phone notifications). On a K1 Max without them those parts are
> empty or answer with "Unknown command". K1 Max only (800x480 screen, MIPS
> binary), on top of Simple AF. Use at your own risk.

| | |
|---|---|
| ![Home](screenshots/home_idle.png) | ![Print status](screenshots/print_status.png) |
| ![Printer overview](screenshots/printer_overview_idle.png) | ![Start switches](screenshots/start_switches.png) |
| ![LiDAR and tools](screenshots/tools.png) | ![Maintenance](screenshots/maintenance.png) |
| ![Print start, live](screenshots/start_true_zero.png) | ![Idle clock](screenshots/idle_clock.png) |

(Screenshots from the simulator.)

## What it adds

- **Status bar** on every page: state, what is going on, nozzle / bed / chamber.
- **Printer tab**: overview (last print start, printer health), the START_PRINT
  switches, LiDAR and tools, maintenance, phone notifications. Everything that
  moves or heats asks first and says what it will do.
- **Print checks** during a print: True Zero, bed mesh, first-layer check,
  filament values, from `print_starts.jsonl`.
- **Live print start**: the steps of START_PRINT with a countdown, from the
  status of `custom/start_report.py`.
- **Print done** page with a camera picture, **idle clock** after 3 minutes, a
  boot animation.
- Restarts and shutdown are refused while printing.
- Fixes a start-up race of the original (LVGL objects created without the lock
  after the websocket thread had started).

Optional settings in `grumpyscreen.ini`, section `[k1max]`: `clock_after_sec`
(180, 0 = off), `snapshot_url` (empty = no picture), `start_report_path`.

## Install

The printer must be idle. From this folder on a PC:

```sh
tar -C dist -cf - . | ssh root@<printer> 'mkdir -p /usr/data/k1-screen-dist && tar -xf - -C /usr/data/k1-screen-dist'
ssh root@<printer> 'sh /usr/data/k1-screen-dist/install.sh --check'   # changes nothing
ssh root@<printer> 'sh /usr/data/k1-screen-dist/install.sh'
```

`install.sh` checks the package, backs up `/usr/data/grumpyscreen`, replaces only
the binary, restarts the screen and watches it for 20 s; if it dies, the old one
goes back by itself. Undo: `sh /usr/data/k1-screen-dist/rollback.sh`.

Boot animation (optional, shows at the next boot): `install-boot.sh`, undo with
`rollback-boot.sh`. A Simple AF update that brings a newer GrumpyScreen puts the
original screen back.

## Source and build

`patches/` is the full change against GrumpyScreen commit `12bbc11`; together
they are the source of `dist/grumpyscreen` (see `dist/VERSION`).

```sh
git clone https://github.com/pellcorp/grumpyscreen.git src
git -C src checkout -b k1max-redesign 12bbc11
git -C src submodule update --init --recursive
git -C src am "$PWD"/patches/*.patch
tools/dmake.sh src mips    # needs Docker; -> src/build/mips/bin/grumpyscreen
tools/dmake.sh src sdl     # simulator    -> src/build/sdl/bin/grumpyscreen
```

`git am` gives new commit ids, so the version shown on the System page differs
from `dist/VERSION`.

| Folder | |
|---|---|
| `dist/` | the package: binary, scripts, boot frames, `SHA256SUMS` |
| `patches/` | the source changes |
| `sim/`, `fake-moonraker/` | scripted simulator runs, layout lint, memory and CPU measurements. The snapshot of a real printer they run on is not in the repo: make your own with `python3 fake-moonraker/capture.py http://<printer>:7125`. Some scripts also need an unpatched build in `orig/` or a camera picture in the snapshot |
| `tests/` | `sh tests/test_dist.sh`: install and rollback on a fake tree. `test_boot.sh` (boot animation) and `tools/make_boot.py` also need the original frames, copied from the printer's `/usr/data/boot-display/part0` to `printer-ro/boot-display/part0` |
| `tools/` | build in Docker, packaging, boot frames |

## License

GPLv3 like GrumpyScreen, see `LICENSE`. `k1_tjpgd` in the patches is TJpgDec by
ChaN; the fonts are Montserrat (OFL) and Material Design Icons.

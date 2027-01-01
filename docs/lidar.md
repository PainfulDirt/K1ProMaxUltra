# LiDAR

[← README](../README.md)

The K1 Max's own LiDAR, dead under a stock Simple AF, driven by the open driver in [`custom/`](../custom/README.md). The protocol and hardware notes are in [LIDAR-NOTES.md](../custom/LIDAR-NOTES.md), the service on the Pi in [pi.md](pi.md).

- [Bed mesh](#bed-mesh), [calibrating the mesh](#calibrating-the-mesh), [LiDAR vs Microprobe](#lidar-vs-microprobe)
- [First-layer check](#first-layer-check)
- [Pressure advance](#pressure-advance), [flow](#flow-experimental), [offset](#where-the-lidar-looks)
- [Status, camera and stream mode](#status-camera-and-stream-mode)
- [Microscope](#microscope)

## Bed mesh

`LIDAR_MESH LEVEL=1-5` (`ADAPTIVE=1` for the printed objects only) meshes with the LiDAR, with its own correction tables (`LIDAR_MESH_CALIBRATION`: X-beam twist and the error along Y). Measured 2026-11-01 on a cold plate (rms differences, raw / with a plane removed):

| Level | | Points | Time (full bed) | vs level 4 | vs level 5 |
|---|---|---|---|---|---|
| 1 | quick, moving 150 mm/s | 7×7 | 22 s | 13 / 13 µm | |
| 2 | fast, moving 120 mm/s | 12×12 | 40 s | 13 / 13 µm | 34 / 19 µm |
| 3 | normal, moving 60 mm/s | 20×20 | 1.8 min | 12 / 12 µm | 35 / 19 µm |
| 4 | fine, 10 strips with the whole laser line | 30×30 | 4.9 min | | 32 / 14 µm |
| 5 | level 4 + 5×5 nozzle touches (load cells), fitted to them | 30×30 | 13.5 min | | |
| Microprobe | 10×11 (Klipper's mesh, axis twist compensation) | | ~13 min | | 16 / 16 µm |

**Along Y the LiDAR reads a slope the nozzle doesn't**: +22 ± 4 µm per 100 mm (~57 µm front to back), measured by `LIDAR_MESH_CALIBRATION` with nozzle touches and LiDAR readings on the same spots, in alternating passes so the printer's drift cancels. Only the slope is kept: each spot's texture scatters ±13-20 µm between the nozzle's touch and the laser's view, more than the effect itself between neighbouring spots. Comparing meshes taken one after the other can't measure it: in the first hour after switching on, the printer itself moved by up to ~35 µm/100 mm between two meshes 20 minutes apart (2026-11-01).

**Tested with prints (2026-11-01):** 9 pads of 30×30 mm across the bed (X/Y 60, 150, 240), PLA, the first layer of each measured by `First_Layer_Check`, same file and settings, only the mesh changed:

| Mesh | Mesh time | Pads, rms around their mean | X tilt | Y tilt |
|---|---|---|---|---|
| LiDAR level 3, X twist table from 10-29 | 80 s | 21.7 µm | -3.5 | -0.9 µm/100 mm |
| Microprobe, twist table from 10-29 | ~13 min | 14.7 µm | -5.2 | +0.2 |
| LiDAR level 3, both tables measured that day | 80 s | **16.8 µm** | -3.3 | -3.5 |
| Microprobe, twist table measured that day | ~13 min | 17.7 µm | -10.6 | +0.4 |

With fresh tables (`AXIS_TWIST_TOUCH_CALIBRATE` for both X tables, `LIDAR_MESH_CALIBRATION` for the Y line) the LiDAR mesh is as good as the Microprobe's and a print starts ~12 minutes sooner, so it is the mesh this printer uses now. The old X table showed up as ~18 µm between the middle and the sides: rerun the calibrations after changes to the plate, the gantry or the LiDAR. All four prints seemed to have the middle column ~30 µm thinner, with either mesh: that was the first-layer check itself, fixed since (see below).

With the `LiDAR_Mesh` switch on, START_PRINT runs `LIDAR_BED_MESH LEVEL=<print_level> ADAPTIVE=1 FALLBACK=1` (`variable_print_level` in `LIDAR_MESH`, default 2: on a hot textured plate it was within 14.9 µm rms of 36 nozzle touches, level 3 within 14.3 µm, a minute slower). The switch is off in a fresh install: run `LIDAR_MESH_CALIBRATION` first. The area always includes the zero reference spot: the LiDAR has no absolute height, so the mesh is made 0 where Z is homed and touched. When the LiDAR can't do it (objects beyond what it sees, X 5–269 × Y 5–265; the service down; a failed scan) the Microprobe meshes instead and the print goes on. `MESH_COMPARE A= B=` compares two profiles, `MESH_BENCHMARK_RUN` all methods on a hot plate.

## Calibrating the mesh

`LIDAR_MESH_CALIBRATION` calibrates the LiDAR for bed meshes against nozzle touches (load cells): the X-beam twist along Y145 and the error along Y (straight line, from lines at X100 and X200) (~16 min, nozzle at 150 °C, one wipe; keep Y145 and X100/X200 clear). Rerun after changing the LiDAR mount or the gantry, and once for each new plate (tell the printer which plate is on with `LIDAR_PLATE NAME=`). Best on a bed heated like for a print: the bed heater is off only during each touch.

`GRID=7,5` measures a whole grid instead (~25 min): at every point the nozzle taps until 3 readings agree, then the LiDAR looks at the same spot; the difference splits into an X curve and a Y curve over the whole bed (saved) and what is left after both (reported, with suspect points). Method after [Axis Twist Mesh](https://github.com/sterling5241/axis-mesh).

Every run is kept with its bed temperature, and every LiDAR mesh uses the weighted mean of all runs of the current plate on a hot bed (45 °C and up) or on a cold one: grids at 60, 70 and 100 °C agreed within the scatter between runs (10-14 µm), so more runs give better tables. `BED_TEMPS=60,70,100` heats, soaks and calibrates at each of them; `RESET=1` forgets the earlier runs of the current plate (after changing the LiDAR mount or the gantry). `AXIS=X|Y` does one line only.

## LiDAR vs Microprobe

Everything measured on this printer (glass bed + textured PEI, cold plate unless noted), 2026-10-29 to 2026-11-01.

**Speed and reach**

| | LiDAR | Microprobe |
|---|---|---|
| Full-bed mesh | 22 s (7×7) · 40 s (12×12) · 1.8 min (20×20) · 4.9 min (30×30) | ~7 min (9×9) · ~13 min (12×12) |
| Mesh in START_PRINT (9 pads over X/Y 45-255) | 80 s (level 3, 17×17) | ~13 min |
| Whole test print, start to end | 28 min | 40 min |
| Area it can mesh | X 5-269 × Y 5-265 (to X 283 with levels 4-5) | X 5-295 × Y 20-295 |
| Blind spot | the right ~30 mm and the back ~35 mm (the laser looks 36 mm left of and 21 mm in front of the nozzle) | the front ~20 mm (it sits 20.3 mm behind the nozzle) |
| How it measures | looks down, no contact, a 29 mm wide line, ~1500 points per frame | touches each point with a pin, 3 samples |

**Accuracy**

| | LiDAR | Microprobe |
|---|---|---|
| **Against 36 nozzle touches** (`MESH_BENCHMARK`, bed 70 °C, grid tables) | **18.3-18.5 µm rms** (levels 1-3: 21 s, 35 s, 95 s) | **18.9 µm rms** (764 s) |
| Same mesh twice (level 3, 9 min apart) | 9.8 µm rms; level 2 twice: 8.3 µm | not measured |
| LiDAR mesh vs Microprobe mesh (one after the other) | 16-18 µm rms apart | (the same comparison) |
| X-beam twist it sees (the toolhead tips along X) | +0.06 to -0.10 mm across X (in front of the nozzle) | +0.14 to -0.13 mm across X (behind it: opposite sign) |
| Error along Y, against the nozzle | a curve rising ~50 µm front to back on a 70 °C bed (grid), +22 µm/100 mm on a cold one: taken off by its Y table; the same at 60, 70 and 100 °C within 10-14 µm | none seen (prints flat in Y) |
| Absolute height | no: relative, made 0 where the nozzle touches (True Zero) | yes, relative to the Z home |
| Calibration it needs | position (`LIDAR_OFFSET_CALIBRATION`), X twist + Y line (`LIDAR_MESH_CALIBRATION`, ~16 min) | Z offset, X twist (`AXIS_TWIST_TOUCH_CALIBRATE`) |
| Odd results seen | none since the skew fix (2026-11-01); needs the helper computer running (else the probe meshes) | one early trigger in a twist run ("triggered prior to movement", 2026-11-01) |

**First layer, printed** (9 pads 30×30 mm at X/Y 60, 150, 240, PLA, bed 70 °C, thickness by `First_Layer_Check`, sliced 0.200 mm):

| | LiDAR (fresh tables) | Microprobe (fresh table) |
|---|---|---|
| Pads, back row (X 60 / 150 / 240) | 204 / 185 / 199 µm | 222 / 191 / 208 µm |
| Pads, middle row | 196 / 161 / 179 µm | 214 / 168 / 180 µm |
| Pads, front row | 212 / 179 / 216 µm | 219 / 190 / 210 µm |
| Spread, rms around the mean | **16.8 µm** | 17.7 µm |
| Tilt X / Y | -3.3 / -3.5 µm/100 mm | -10.6 / +0.4 µm/100 mm |
| With the twist tables from 3 days earlier | 21.7 µm (an 18 µm X shape) | 14.7 µm |

The mean thickness of a print (192 vs 200 µm here) follows the True Zero touch, not the mesh. The thin middle column (X 150) that showed up with both was the first-layer check itself: the plate's change between its two scans is bowl-shaped and was taken off as a plane. Re-analysed with the curved surface (2026-11-02), the LiDAR-mesh pads spread **6.1 µm rms** (median 0.204 mm for 0.200).

## First-layer check

With `First_Layer_Check` on, the LiDAR scans the bare plate under the objects before the purge, and the first layer when layer 2 starts. The difference is the real thickness (about 3 minutes for a 100 mm part). The nozzle cools down and heats up again low over a spot in front of the objects (else beside or behind them), so what oozes lands there. A short prime line over that spot refills the nozzle, and it is wiped across the line before the print goes on.

- An object with **no plastic at all** has failed: with `First_Layer_Action` on it is excluded, and the print pauses when nothing is left. A partly seen object is only reported as borderline.
- **Raised plastic** (a blob, a curled corner) far above the layer is reported per object, nothing acts on it.
- The plate changes its shape between the two scans. With enough bare plate between the objects a curved surface is taken off, otherwise a plane.
- White PLA on black PEI reads ~0.035 mm too thin (light enters the plastic). `FIRST_LAYER_BIAS` stores a correction per plate and filament; `First_Layer_Learn` should stay off without one.
- The file must be sliced with the presets from this repo (they call `_FIRST_LAYER_AFTER` at layer 2), otherwise the check is skipped.

## Pressure advance

`LIDAR_PA_CALIBRATION`: `EXTRUDER_TEMP=`, `BED_TEMP=` (default 210/60), `FILAMENT_NAME=` (default: the last printed filament), `X=`/`Y=` (default 100/35; keep X86–124 Y33–157 clear), `PA_START=`/`PA_STEP=`, `METHOD=` (default `LIDAR`).

It prints 9 PA lines (PA 0.00–0.08) as a real print and measures them with the **LiDAR**: a bare strip over the lines before the purge, the same strip after the print and a cool-down, and from both the lines' cross-sections around the speed changes. PA comes from how the lines bulge after slowing down and thin after speeding up, and is applied and saved for this filament and nozzle. Thin translucent lines read wrong, and on black PEI the outer lines may fall outside the usable laser line (±9 mm vs ±10 mm).

`METHOD=IR` photographs the same lines with the LiDAR's camera instead (line width; inside START_PRINT, before the purge, the Pi picks the exposure for the plate and takes a plate photo). It was the default until 2026-12-31: up to then the camera gave a usable PA in 1 of 5 runs, the LiDAR in 3 of 3.

`METHOD=BOTH` is a benchmark: both are measured and reported, nothing is saved, and Fluidd asks which to save (buttons run `LIDAR_PA_SAVE METHOD=IR` / `METHOD=LIDAR`, also typed, for the last benchmark). Needs the Pi service; the report is `pf-<job>.html` on the Pi.

**Before every print:** the `PA_Calibration` switch (off by default) runs the LiDAR measurement (`METHOD=LIDAR`, no camera) inside START_PRINT, beside the part, and prints the part with the result (`LIDAR_PRINT_PA`, ~6 min; also saved for the filament):

- The spot (38 × 124 mm, lines along Y) is chosen before the bed mesh, clear of the first layer, the purge line and the keep-out zones, where nozzle and laser both reach. The LiDAR mesh covers it too; a Microprobe mesh keeps its edge values there. The bare strip is scanned with the nozzle still cool.
- After the heat-up and before the purge line it primes, prints the 9 lines, cools to 155 °C for the second strip and heats up again. The purge line then runs as always.
- It never stops a print. Without room, the Pi, `PRINT_MIN`/`PRINT_MAX` from the presets or a clear result, one console line says why and the print goes on with the saved or the file's PA.

## Flow (experimental)

`LIDAR_FLOW_CALIBRATION`: **Experimental.** Fluidd category *LiDAR*. Same temperature, filament and position parameters as above (keep X86–206 Y33–87 clear), `METHOD=` (default `BOTH`): 6 one-layer bands of 14 × 10 mm at 92–112 % flow.

- **Camera (`IR`)** photographs each band at exposure 1000; too little flow leaves gaps and a ridge pattern at the line spacing, the flow is the first band with gaps ≤ 0.05 % and pattern ≤ 5.5 % (the rule that picked the 104 % the user judged best on 2026-11-08; one run so far).
- **LiDAR (`LIDAR`)** takes one bare strip per band before the purge and the same strip after the print: per band thickness (after − before, only reported: thin white lines on black PEI read low), roughness and gaps; provisional rule until real band scans exist: the first band within 25 % of the way from the smoothest to the roughest band.

`BOTH` (the default while flow isn't trusted) judges with both, saves nothing and asks in Fluidd which to save (`LIDAR_FLOW_SAVE METHOD=IR` / `METHOD=LIDAR`, also typed); `IR` or `LIDAR` saves directly. Saved per filament (`lidar_flow`, applied as M221 at print start; keep the slicer's flow ratio at 1.0); nothing is saved when the lowest band already passes or none does. PA and flow in one print: type `LIDAR_PA_FLOW_CALIBRATE TESTS=PA,FLOW PA_METHOD=… FLOW_METHOD=…` (keep X86–206 Y33–182 clear).

## Checking the X/Y belts

`LIDAR_XY_CHECK_RUN` (button) shows how evenly the X and Y motors move the head, without a print and without an accelerometer. The LiDAR's camera photographs the plate's texture every 3 mm along a row that turns **one motor only** (on a CoreXY printer the diagonals: along X+Y only motor A = `stepper_x` turns, along X−Y only motor B = `stepper_y`). Two neighbouring photos overlap, so their shift is the way the head really went. 12 places are then reached once more from the other side. The plate must be empty (textured PEI works; on a plate without texture the command stops before the row); the bed can be cold or hot, the heaters are left alone. ~11 min per motor, `MOTOR=A` or `B` does one.

```
LiDAR XY check motor A: 1 spot, 0.09 mm at X+Y 289 (belt: look there and at every idler it passes), elsewhere even within 0.025 mm; pulley 0.007 mm: fine; other direction 0.10 mm; noise 0.005 mm
```

(numbers measured on this printer on 2026-12-31)

- **spot**: the head is off for a few centimetres of the belt and then right again. The place is given as X+Y (or X−Y) of the nozzle: the belt is always in the same place there, wherever on that diagonal the head is. Dirt or damage on the belt, or an idler. It counts when it stands well out of the rest of the row; under ~0.03 mm it isn't told from the plain ripple. The spot of the example was there all day on 2026-12-31 and gone the next day, after an 8-hour print.
- **even within**: the ripple of the rest, mostly a wave every ~40 mm of belt (one turn of a pulley). 0.02-0.035 mm here.
- **pulley**: an error that repeats every turn of the motor (`rotation_distance`). 5-10 µm is normal; above 0.02 mm the pulley runs out of true or has dirt between its teeth.
- **other direction**: how far apart the head stops when it comes from the other side (belt tension, friction, play). A number to compare with later runs, there is no limit for it yet.
- A run is compared with the last earlier one of the same motor ("same as on …" / "changed since …"): run it again after cleaning or tightening a belt. The page with the charts and the numbers stay on the Pi in `/var/lib/k1-lidar/xycheck/`; the photos are deleted (`KEEP=1` keeps them).

It is a check, not a calibration: it changes nothing, and it can't see an error that grows slowly over the whole bed (wrong `rotation_distance`, skew; measure a printed part for those). `LIDAR_XY_CHECK` is the command without homing and mesh (`STEP=`, `REVERSE=`, `KEEP=`). It needs the Pi: the photo analysis is too heavy for the printer.

## Where the LiDAR looks

`LIDAR_OFFSET_CALIBRATION` prints a small cross and finds the laser line's position from camera photos, checked against a LiDAR scan. Rerun it after changing the LiDAR mount, or when `LIDAR_STATUS` says that the module has changed since the last run.

## Status, camera and stream mode

- `LIDAR_STATUS` shows the module's firmware, serial number and temperature (and, with module firmware 1.0.16 or later, its own timing per frame). `SELFTEST=1` runs the module's laser and fill-light brightness test; `AMBIENT=1` counts the points it finds with the laser off, i.e. room light read as a line (several hundred per frame in a bright room: where the laser is weak, on dark filament, such points can replace real ones).
- Meshes and LiDAR calibrations log the module temperature before and after (console line `LiDAR module 46.0 -> 47.0 C`) and append one line per run to `lidar_runs.jsonl` next to `klippy.log`, for relating the warm-up drift to temperature (the module doesn't compensate for it).
- **Camera.** `lidar-direct.py` serves the LiDAR's IR camera on port 8081 (`http://<printer>:8081/` shows it, `/snapshot` is one JPEG): a ~3 cm wide close-up next to the nozzle, sharp at first-layer height. Only while the `LiDAR_Camera` switch is on, and only when the LiDAR hasn't measured for 10 s (otherwise the last picture comes back); the fill light stays on while somebody watches and is off for every LiDAR measurement. About one picture per second on the stock module firmware (800×300). To see it in Fluidd once: *Settings → Cameras → Add*, service *Adaptive MJPEG-Streamer*, stream and snapshot URL `http://<printer>:8081/snapshot`, name `LiDAR`; the switch then shows and hides that camera.
- **Exposure follows the plate.** A dark or glossy sheet returns much less light: on black smooth PEI the module found only −10…+9 mm of the 29 mm laser line at its default exposure (1000), at 4000 all of it. Every LiDAR job (scan, mesh, first-layer check, calibration) now has the Pi pick the lowest exposure that sees the whole line (1000/2000/4000/8000), once per print or command. The measured height doesn't change with exposure (within 2 µm on bare plate).
- **Thin translucent lines.** The LiDAR reads thin white lines too low (the laser light spreads inside the plastic; a 0.2 mm line read 0.11–0.19 mm), and a single white layer on black PEI reads ~0.035 mm thin. The camera measures line widths instead (PA/flow calibration, offset cross).
- **Over-temperature.** The module's own limit is 75 °C. Above it, it still measures; the console warns, at most every 10 minutes.
- `LIDAR_STREAM_MODE MODE=1` lets the module capture continuously (10.7 instead of 5 frames/s). It isn't the default: dwell scans only got ~15 % faster (moves dominate) and meshes were ~12 µm rms noisier. Each mode keeps its own `LIDAR_TIMING`.
- The driver refuses the commands that would change the module for good: Creality's sticker calibration, factory restore, firmware update, baud rate and watchdog settings (written to the module's flash), and the deliberate hang.

## Microscope

`LIDAR_MICROSCOPE_RUN` (button) makes one large close-up picture of the plate or of a printed surface with the LiDAR's camera: 0.02 mm per pixel, so every line of a first layer can be seen. One photo is well lit only in its middle, so the head takes one every ~12 x 10 mm and the Pi puts them together; ~5 s per photo, 30 x 30 mm takes about 1.5 min.

| Parameter | |
|---|---|
| `X=150 Y=150` | the middle of the area, plate coordinates |
| `SIZE=30` or `60,20` | mm; up to 150 photos. From about 110 x 110 mm on the pixels get larger |
| `SURFACE=0` | how high the surface lies above the plate (the part's height). The nozzle travels 3 mm above it: **nothing on the plate may be taller**, also not beside the area, because the X beam sweeps the whole width |

The picture is in Fluidd under Configuration, `microscope/mic-<time>.jpg` (the last 10 are kept, also on the Pi in `/var/lib/k1-lidar/microscope/`), with a scale bar and the place on the plate below it; right = +X, up = +Y.

- The button never homes: Z homing would come down on a print in the middle of the plate. Look at a finished print while the printer is still homed.
- Every run measures the camera first (scale, rotation and lens, from three photos 2.5 mm apart) and finds its own exposure. On a surface with too little detail the last measured camera is used; the message says so.
- The photos are placed where the head was sent. An error of the belts shows as a small step between two photos; see [the belt check](#checking-the-xy-belts).
- `LIDAR_MICROSCOPE` is the command (also `EXPOSURE=`, `KEEP=1` for the single photos). It needs the Pi and an idle printer.

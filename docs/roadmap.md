# Roadmap

[← README](../README.md)

The goal behind all of it: the best possible first layer.

## Open

### First layer and LiDAR

- **First-layer diagnosis: LiDAR + camera.** The first-layer check's thickness can't tell a nozzle that is too high from too much plastic: on a 6-pad test (2026-11-02) Z +0.05 mm read 0.225 mm and flow 115 % read 0.231 mm. The LiDAR's camera tells them apart: with the nozzle too high the lines stay round and bare PEI sparkles between them (1.55 % of the picture vs 0.38 % for flow 115 % and 0.37 % for the reference). Next: repeat the test, then let First_Layer_Learn change the Z offset only when the photo shows gaps, and report flow otherwise.
- **Flow, a rule that can be trusted.** `LIDAR_FLOW_CALIBRATION` prints one-layer bands at 92-112 %. The camera rule picked 104 % twice on PLA Matte, the same as a judgement by eye, but it sits on its edge. The LiDAR's roughness rule let every band through; the measured band thickness did cross the nominal 0.200 mm between 100 and 104 %, so a rule based on thickness is next.
- **Strings and blobs before a print.** Partly there: `Plate_Check` looks for debris after the mesh, before the purge. Left: a quick scan of the print area after the purge; warn or stop if something is lying where the part goes.
- **Faster scanning.** Dwell scans take one frame per row at the module's own rhythm (12-14 s for 51 rows). Left: every point's own Y and the full X resolution on the Pi.
- **LiDAR reports on the Pi.** `LIDAR_TREND` writes a trend page; still missing are pages to view the stored height maps and their history.
- **Shrink factor per filament** from the LiDAR's skew print (printed size against commanded).

### More calibrations

Ideas that need no ruler and no eye: they use the accelerometer, the LiDAR or the load cells.

- **VFA speed sweep (accelerometer, no print).** VFA (vertical fine artifacts, the fine regular ripples on walls) mostly comes from the stepper motors: the ripple period is the distance of a motor's electrical cycle (0.8 mm on a 20T GT2 pulley with 200-step motors), so it shows up at the speeds where `speed / period` hits a belt or frame resonance. Move at constant speed from 20 to 300 mm/s in small steps along X, Y and both diagonals, record vibration, and list the speeds with a peak. Result: speeds to avoid (or a wall speed picked between peaks) and a quick before/after number for every change below.
- **VFA stepper settings, A/B with the same sweep.** Compare `interpolate` on/off, microsteps (16 vs 32 vs 64), StealthChop vs SpreadCycle and run current. Pick the quietest, keep the result in `variables.cfg`.
- **VFA seen by the LiDAR.** The LiDAR looks down, so a vertical wall is invisible to it. A shallow slope (~20°) turns the ripple into a height wave on top. Print one, scan it, take the spectrum along the slope: shows the real period and amplitude, and whether it is the motors (fixed period) or the extruder (period follows the extruded length).
- **Extruder ripple check.** The same scan separates the extruder gear (one ripple per gear turn of extruded filament) from the motors. If it is the extruder, that is a `rotation_distance`/gear problem and not a speed one.
- **Max volumetric flow.** Print a line with rising speed and scan its cross-section: the speed where the area stops following the commanded flow is the real limit per filament and temperature. The slicer value comes from this.
- **Retraction.** Print two posts, scan the gap for strings, and step distance and speed to the lowest value that stays clean. Shares the "strings and blobs" scan above.
- **Ringing tower measured, not looked at.** Accelerometer on the toolhead during real corners at set acceleration and square corner velocity, to choose acceleration per axis from numbers.
- **Sensorless homing threshold.** The stall threshold (`SGTHRS`) auto-tuned by homing at several speeds and temperatures, picking the middle of the range that works.
- **Load cell `counts_per_gram`.** Weigh a known mass (a 100-500 g calibration weight) once; today the grams are approximate (see Known limitations).
- **Z lead screw error.** Step Z in small increments over the LiDAR's working range and compare the measured plate distance with the commanded move; a repeating error is the cause of Z banding. Only covers the first few mm, so a period seen there is a hint, not proof.

### From the web (2026-12-31)

What other people calibrate and this printer doesn't yet, in the order to do it. Read, not tested here.

1. **Nozzle growth with temperature.** The True Zero touch is at 150 °C, the first layer prints at 210-250 °C, and the hot nozzle is longer, so closer to the plate. `z_offset: -0.02` is one number for every material. Others measured 0.46-0.55 µm/°C ([Klipper forum](https://klipper.discourse.group/t/z-thermal-adjust-for-nozzles/22457)) and 1.13 µm/°C ([Sovol Zero](https://github.com/0dysseusRex/Rex-Sovol-Zero-Mainline/pull/16)): 0.02-0.045 mm between 210 and 250 °C. Plan: load-cell touches with a clean, empty nozzle at 100, 125, 150 and 170 °C, a line through them (the plate never sees 250 °C), then START_PRINT shifts Z by the first layer's temperature, with the PLA temperature that `z_offset` was tuned at as zero. Heatbreak lag: wait ~50 s per step.
2. **Max flow by weight.** Blobs of 200 mm filament at rising speed, each one weighed ([CNC Kitchen](https://www.cnckitchen.com/blog/extrusion-system-benchmark-tool-for-fast-prints)). Gives the limit per filament and temperature, and how much the flow drops before it. Needs a scale that reads 0.01 g; the bed's load cells might do it once their noise and drift are known (`counts_per_gram` first). Replaces the hand-set volumetric speeds in the Orca presets. [PrusaPATuner](https://github.com/CNCKitchen/PrusaPATuner) does it from nozzle pressure, which the K1's cells under the bed can't see in free air.
3. **Chopper settings of the X/Y drivers.** [chopper-autotune](https://github.com/anton-vinogradov/chopper-autotune) looks for the quietest TMC registers with the accelerometer (~25 min, no print); TOFF 1 / HEND 0 / HSTRT 0 were never tuned here. Calculate on the Pi. Phase correction has to be verified or calibrated again afterwards (it refused its profile after the TBL change). Its lowest-current and top-speed searches need physical endstops, so not on the K1.
4. **OverCalibrated**, an [OrcaSlicer plugin](https://cloud.orcaslicer.com/p/36056a166aeb) with 12 one-print tests: scarf seam, external bridges, overhang speeds, elephant foot, tolerances, small area flow compensation and more; writes the result into the preset. Needs Orca newer than 2.5.0. Version 0.1.0, code written by AI: back up the presets first. Small area flow by hand: [test model](https://www.printables.com/model/1084856-small-area-flow-rate-calibration).
5. **Shrinkage per filament.** [Califlower](https://vector3d.shop/products/califlower-calibration-tool-mk2) and calipers, or the LiDAR (`helper/spike_shrink.py`, accuracy not shown yet). Skew is already measured.
6. **XY accuracy map with the LiDAR camera**: its own project, for FreeTheBeam. The idea is Bambu's [Vision Encoder](https://us.store.bambulab.com/products/vision-encoder): photos of a pattern on the plate give the head's real position everywhere. [SkewCamera](https://github.com/undingen/SkewCamera) does it for Klipper with a ChArUco board, but fits only skew and scale. No finished XY map correction for Klipper was found.

Small ones: three tests of [MotionCal](https://github.com/akilgore8484/MotionCal) (rail drag along each axis, sensorless homing sensitivity, input shaper at several spots); [phase correction 0.17](https://github.com/tetsu97/klipper-phase-correction/blob/main/CHANGELOG.md) (0.16.0 here; compares off, new and previous profile in one run; skip the 0.18 betas); measured `damping_ratio_x/y` (default 0.1 here, small gain); part fan percent matched to its rpm ([Klipper PR 7378](https://github.com/Klipper3d/klipper/pull/7378), a draft; the fan's tachometer is commented out in `printer.cfg`).

Looked at and left out: [nonlinear pressure advance](https://docs.kalico.gg/Nonlinear_Pressure_Advance.html) (needs Kalico's `bleeding-edge-v2` branch), [autopa](https://github.com/G0BL1N/autopa) (needs a load cell on the toolhead), Orca's VFA test (vibration peaks already measured: 270 and 319 mm/s).

### Fun with the LiDAR camera

The camera sees ~3 cm, sharp at scan height.

- **Microscope mosaic.** Pictures in a grid over a print, stitched on the Pi into one ~20 µm/pixel image of the whole first layer.
- **Photo draped on the height scan.** The mosaic over the LiDAR height map of the same area, as a 3D view in the browser.
- **XY from the plate texture.** Pictures of the PEI before and after a move, matched against each other: the real travel to a few µm (skew, step length) without printing.

### Other

- **Klipper on the Pi**: only if the direct cable proves stable in a long soak test (the K1's Ethernet port hung after link drops with an earlier cable).
- **Silicone wipe pads** (K2 Plus) for the Nozzle Deep Clean.

## Done

| What | When | Result |
|---|---|---|
| Open LiDAR driver | 2026-10-12 | no Creality software needed, ~15 % more frames/s, 5 % CPU |
| First-layer thickness check | 2026-10-29 | pads spread 6-8 µm rms since the plate's curved change is taken off (2026-11-02) |
| Axis twist for probe and LiDAR in one run | 2026-10-29 | the two see it with opposite signs |
| XY skew | 2026-10-30 | -0.20° (-0.35 mm per 100 mm), profile `lidar` loaded at boot |
| LiDAR mesh in START_PRINT | 2026-11-01 | as good as the Microprobe's, ~12 minutes faster |
| LiDAR camera in Fluidd | 2026-11-02 | second webcam, switch `LiDAR_Camera` |
| Pressure advance by camera or LiDAR | 2026-11-14 | `LIDAR_PA_CALIBRATION` |
| Which mesh level is enough | 2026-11-17 | level 2: 14.9 µm rms against 36 nozzle touches on a hot bed |
| Calibrations kept per plate, laser-line ramp per filament | 2026-11-17 | `LIDAR_PLATE` |
| Vibration and phase correction | 2026-12-06 | klipper-phase-correction, about -80 % motor vibration on X and Y |
| Phone notifications | 2026-12-22 | Moonraker's notifier |
| Touch screen with this printer's functions | 2026-12-23 | [screen/](../screen/README.md) |

# Switches and commands

[← README](../README.md)

- [Switches](#switches): what START_PRINT does
- [Buttons](#buttons): Fluidd *Macros* and the touch screen
- [Console commands](#console-commands)
- [Used by the macros themselves](#used-by-the-macros-themselves)

## Switches

**Switches** are in Fluidd's *Outputs* panel. They decide what START_PRINT does and are remembered across restarts (`variables.cfg`). The default is what `tuning.cfg` sets for a fresh install; where this printer differed on 2026-12-23, its value is in brackets.

| Switch | Default | What it does |
|---|---|---|
| `Adaptive_Glass_Soak` | on | off: no waiting for the glass to settle before the mesh |
| `Nozzle_Deep_Clean` | on | off: True Zero Touch (and the `TRUE_ZERO_TOUCH` button) touches without cleaning the nozzle first |
| `True_Zero_Touch` | on | off: no load-cell touch, Z comes from the Microprobe (`z_offset` 1.326 in the SAVE_CONFIG block) |
| `Chamber_Heat_Soak` | on (here off) | off: ABS/ASA prints start without waiting for the chamber to warm up |
| `Forced_Calibration` | on (here off) | off: due calibrations are not run before prints |
| `First_Layer_Check` | off | on: the LiDAR scans the bare plate under the objects before the purge and the first layer when layer 2 starts, and reports the real first-layer thickness (~3 min for a 100 mm part) |
| `First_Layer_Learn` | off | on: the Z offset learned per filament from those checks is applied after the nozzle touch |
| `First_Layer_Action` | on | after the first-layer check, objects with no plastic at all are excluded, and the print is paused when none would be left. Off: the verdicts are only reported. A thin white part on black PEI can be missed: switch off if it excludes wrongly |
| `LiDAR_Soak` | off (here on) | on: START_PRINT soaks the glass with the LiDAR (`LIDAR_SOAK`) instead of probe touches |
| `Plate_Check` | off | on: after the mesh, this job's LiDAR scans are checked for debris (`LIDAR_PLATE_CHECK`); debris stops START_PRINT with an error before the heat-up and purge, and the heaters go off |
| `Purge_Check` | off | on: the purge is a solid patch measured by the LiDAR (`LIDAR_PURGE_CHECK`, report only) |
| `PA_Calibration` | off | on: every print start first prints 9 pressure-advance lines on a free spot beside the part (38 × 124 mm), the LiDAR measures them (not its camera) and the print runs with the result, which is also saved for the filament (~6 min, see [lidar.md](lidar.md#pressure-advance)). Needs the Pi and a file sliced with the K1 presets; without room or a clear result the print goes on with the saved or the file's PA |
| `LiDAR_Mesh` | off (here on) | on: START_PRINT meshes with the LiDAR instead of the Microprobe, ~12 min faster, same first layer (see [lidar.md](lidar.md#bed-mesh)); the Microprobe takes over when the LiDAR can't |
| `LiDAR_Camera` | off | on: the LiDAR's IR camera is a second webcam in Fluidd (see [lidar.md](lidar.md#status-camera-and-stream-mode)); off hides it and keeps the fill light off |
| `Power_On_Preheat` | on | the bed heats to the last print's bed temperature (at most 80 °C; 60 °C when none is saved) when the printer is switched on (not after a Klipper restart), so the first print starts sooner; off again after 60 min without a print |
| `Phase_Correction` | on | phase correction (klipper-phase-correction, when installed) on or off. A change during a print applies after it. Needs a profile: see [maintenance.md](maintenance.md#phase-correction) |

Notifications are not in this panel: `NOTIFY_ENABLE ENABLE=1` switches them on (off in a fresh install, on here). See [pi.md](pi.md#notifications).

Pellcorp's older **Bed_Warp_Stabilisation** (a fixed timer after the bed reaches temperature) is retired: Adaptive Glass Soak replaces it. `k1max-boot.sh` renames it to `_Bed_Warp_Stabilisation`, which hides it in Fluidd, and keeps it off. It does this at every boot and after every update, because Pellcorp updates restore it.

## Buttons

**Buttons** are in Fluidd's *Macros* panel and on the screen. They run whatever the switches say, except that `TRUE_ZERO_TOUCH` cleans the nozzle first only when `Nozzle_Deep_Clean` is on. `ADAPTIVE_GLASS_SOAK`, `NOZZLE_DEEP_CLEAN`, `TRUE_ZERO_TOUCH`, `CHAMBER_HEAT_SOAK`, `LIDAR_MESH_CALIBRATION`, `MESH_BENCHMARK_RUN`, `PRINTER_UPDATE_*`, `PRINTER_CLEANUP` and `SET_NOZZLE` refuse while a print is running or paused.

| Button | Does |
|---|---|
| `ADAPTIVE_GLASS_SOAK` | heats the bed (`BED_TEMP=`, default the current target or 70 °C) and waits until the glass stops moving |
| `NOZZLE_DEEP_CLEAN` | the nozzle clean on its own |
| `TRUE_ZERO_TOUCH` | Nozzle Deep Clean (when that switch is on), then set Z=0 by touching the bed with the nozzle |
| `CHAMBER_HEAT_SOAK` | heats the bed (`BED_TEMP=`, default 100 °C) until the chamber air reaches `TEMP=` (default 45 °C) |
| `CALIBRATION_STATUS` | print hours counted and when each forced calibration is due |
| `MAINTENANCE_STATUS` | belts, rods, PEI plate, phase correction, calibrations and bed screws: what is due and when; print hours per nozzle |
| `MAINTENANCE_DONE` | `ITEM=belts\|rods\|pei\|phase\|all`: marks an item as done now (`PHASE_CORRECTION_CALIBRATE` marks `phase` itself) |
| `LOAD_FILAMENT`, `UNLOAD_FILAMENT` | load or unload; START_PRINT refuses to start after an unload until the filament is loaded again |
| `BELTS_SHAPER_CALIBRATION` | measures both belts and draws the comparison |
| `LIDAR_MESH` | a LiDAR bed mesh now: see [lidar.md](lidar.md#bed-mesh) |
| `MESH_BENCHMARK_RUN` | compares all mesh methods on a hot plate |
| `CHOPPER_TUNE_RUN` | `MOTOR=A\|B\|BOTH`: tries other driver settings of the X/Y motors and measures how much the head shakes, ~15 min per motor, clear plate; reports only: see [maintenance.md](maintenance.md#driver-settings) |
| `NOZZLE_GROWTH_RUN` | cleans the nozzle and measures how much longer it gets per degree, ~15 min on the empty plate (best without filament): see [features.md](features.md#nozzle-growth) |
| `LIDAR_XY_CHECK_RUN` | `MOTOR=A\|B\|BOTH`: photos of the empty plate show bad spots of an X/Y belt or a pulley out of true, ~11 min per motor: see [lidar.md](lidar.md#checking-the-xy-belts) |
| `LIDAR_MICROSCOPE_RUN` | `X= Y= SIZE=30\|60,20 SURFACE=`: a large close-up picture (0.02 mm per pixel) of the plate or of a printed surface, in `config/microscope`: see [lidar.md](lidar.md#microscope) |
| `LIDAR_DRIVER` | restarts the LiDAR driver |
| `CALIBRATE_NEXT_PRINT` | `WHAT=shaper\|twist\|heaters\|all`: marks a calibration as due, so it runs before the next print |
| `BACKUP_TO_GITHUB` | saves the config overrides and pushes them here |
| `PRINTER_CHECK_UPDATES`, `PRINTER_UPDATE_PELLCORP`, `PRINTER_UPDATE_KALICO` | see [maintenance.md](maintenance.md#updates) |
| `LIDAR_PA_CALIBRATION` | prints 9 lines and measures the pressure advance: see [lidar.md](lidar.md#pressure-advance) |
| `LIDAR_FLOW_CALIBRATION` | **experimental**: prints 6 bands and measures the flow: see [lidar.md](lidar.md#flow-experimental) |
| `LIDAR_MESH_CALIBRATION` | calibrates the LiDAR for bed meshes against nozzle touches, ~16 min: see [lidar.md](lidar.md#calibrating-the-mesh) |
| `LIDAR_OFFSET_CALIBRATION`, `CREALITY_PA_TEST` | `EXTRUDER_TEMP=`, `BED_TEMP=` (default 250/70): print a 1-layer cross (arms ±7 mm) and find where the LiDAR looks, from camera photos (cross + laser line in the same picture) checked against a LiDAR scan (saved only when both agree within 0.15 mm); or Creality's PA pattern read by eye |

## Console commands

Typed in the console (some also have buttons).

| Command | Does |
|---|---|
| `SET_NOZZLE DIAMETER=` | the fitted nozzle, 0.1-1.2 (no argument: shows it). START_PRINT refuses a file sliced for a nozzle more than ±0.01 off, before anything heats; a different plate only warns |
| `BED_SCREWS_RECORD`, `BED_SCREWS_STATUS`, `BED_SCREWS_SHAPE`, `SCREWS_ADJUSTED` | the bed-screw watch: every print's mesh is fitted with a plane and kept as a tilt history; once 3 prints are on record and the tilt is above 0.15 mm it says how far to turn each screw, and a sudden change of 0.08 mm is flagged (shown in `MAINTENANCE_STATUS`). The mesh of a small part (under ~100 mm) says little about the screws, because the glass isn't flat: it is listed as "not used". The flag names the screw that moved; one tilt change can't tell opposite corners apart, so it names both ("rear left up 0.40 mm or front right down 0.40 mm"), or says "screw unknown" when no single screw explains it. `SCREWS_ADJUSTED` after turning screws |
| `SCREWS_TILT_TOUCH` | the screws measured with nozzle touches: `BED=` (0 or none: bed not heated; 1-39 °C is refused), `SOAK=`, `CLEAN=`, `TOL=`, `ITERATE=1` (measure, turn, measure again), `LEARN=<screw>` (finds which way a turn raises the bed). Config: pitch 0.7 mm per turn, `cw_raises: False` (tightening lowers the corner) |
| `HOTEND_GUARD_STATUS`, `HOTEND_GUARD_TEST` | the hotend guard: fan rpm from the tachometer (bad below `min_rpm`: 4000 here, half of the measured ~8000) and the MCU temperatures (bad above 80 °C). After 3 bad readings in a row the heater goes off and a print is paused. If the print heats again before it has paused (START_PRINT's own M109), the heater is switched off again at every check; only a RESUME after the pause, heating outside a print or a good reading ends the trip. `HOTEND_GUARD_TEST` fakes a trip (`ACT=0` only reports, `CLEAR=1` ends it) |
| `LIDAR_PREFLIGHT` | checks that the LiDAR and the Pi service are ready; START_PRINT runs it when a LiDAR switch is on |
| `LIDAR_SOAK` | the glass soak watched by the LiDAR (`BED_TEMP=`); when the LiDAR can't, the probe soak runs instead (`FALLBACK=0`, as START_PRINT uses it, only reports the failure and leaves the probe soak to START_PRINT). Settled: two changes in a row under 0.012 mm, or back within 0.012 mm of where the glass was two checks ago with only noise in between. `BASELINE=1` takes a single reading: START_PRINT does it before the nozzle wipe when the bed has been hot for 5 minutes, and one check after the wipe is then enough if the glass did not move |
| `LIDAR_PLATE_CHECK` | looks for debris in the job's scans (threshold 0.10 mm); with `ABORT=1` (as START_PRINT runs it) debris raises an error instead of pausing |
| `NOZZLE_SCRUB` | run by Kalico after a bad load-cell tap: a short scrub on the clean strip. It presses only against the strip height the last `NOZZLE_WIPE` measured in the same Z frame. After Z homing, `LOAD_CELL_PROBE HOME=`, `SET_KINEMATIC_POSITION`, a restart, `SCREWS_ADJUSTED` or a `SCREWS_TILT_TOUCH` run it refuses and moves nothing ("Nozzle scrub skipped: no fresh strip height ..."). The way back goes in front of the keep-out zones when the straight line would cross one |
| `LIDAR_PURGE_CHECK` | measures the purge patch (±0.05 mm); report only when called from START_PRINT |
| `LIDAR_PRINT_PA` | internal step (`STEP=PLAN`, `BARE`, `PRINT`) of the `PA_Calibration` switch; does nothing outside a file print |
| `LIDAR_LAYER_CHECK` | scans the tops at a layer: flags 0.5 mm low or 0.3 mm high, at most 60 s, report only. The layers are `variable_layers` of `_LIDAR_LAYER_CHECK` (`[]` = off), run from the slicer's `SET_PRINT_STATS_INFO CURRENT_LAYER=` |
| `LIDAR_TREND` | writes `/var/lib/k1-lidar/trend.html` on the Pi; with the Pi's `trend` component it shows in Fluidd as `config/lidar/trend.html` |
| `CHOPPER_TUNE_SAVE` | puts the better driver setting the last `CHOPPER_TUNE` found in `printer.cfg` (then `SAVE_CONFIG` and `PHASE_CORRECTION_CALIBRATE`) |
| `NOZZLE_GROWTH` | shows the nozzle growth in use; `VALUE=<um per C>` sets it by hand, `VALUE=0` forgets it. `NOZZLE_GROWTH_CALIBRATE TEMPS=100,125,150,170 SOAK=60 SAVE=0` is the measurement of the button alone |
| `FILAMENT_STATUS`, `FILAMENT_STORE_EXPORT` | the saved values per filament and nozzle; the export writes `filament_store_export.json` for the Orca presets. Keys are `<name>\|0.4`; old keys without `\|` count as the 0.4 nozzle. Saved flow is kept within 0.8-1.2 and the Z offset within ±0.15 mm |
| `FILAMENT_ALIAS` | `NAME= TO=`: a filament uses the values saved for another; `NAME= REMOVE=1` ends it |
| `LIDAR_PLATE NAME=` | the plate now on the bed (e.g. `textured_pei`): LiDAR calibrations are kept per plate. Without `NAME=` it lists them |
| `KEEP_OUT_STATUS` | the keep-out zones |
| `FLUSH_MONITOR` | step timing totals, for diagnosing "Timer too close" (`RESET=1` starts over) |
| `PROBE_DOWN`, `PROBE_UP` | Microprobe pin out / in |
| `PRINTER_CLEANUP` | lists what the cleanup would delete; `APPLY=1` deletes it |
| `SECURITY_STATUS` | the read-only security summary (SSH, Moonraker, Pi access) |
| `NOTIFY_ENABLE ENABLE=0\|1`, `NOTIFY_TEST` | notifications on/off, and a test message |
| `SET_ACTIVE_SPOOL ID=`, `CLEAR_ACTIVE_SPOOL` | the Spoolman spool in use (needs the `spoolman` component) |

## Used by the macros themselves

Not meant to be typed, listed so they can be recognised in the console: `START_REPORT`, `SOAK_MEMORY`, `FILAMENT_APPLY`, `NOZZLE_HOURS_ADD`, `NOZZLE_PREWIPE_DATA` (off: `prewipe_data` of `_LOAD_CELL_TOUCH_Z`), `PROBE_RETRY` (a `PROBE` that retries the Microprobe's rare "triggered prior to movement" glitch).

# Features

[← README](../README.md)

What this setup does differently from a stock Simple AF install, and why. The switches and commands are in [switches-and-commands.md](switches-and-commands.md).

## Adaptive Glass Soak

**Problem:** The mesh seemed to be ignored on the glass bed.

**Adaptive Glass Soak**: when the bed reaches 80 °C, the middle of the glass is 0.16 mm low. It then rises 0.25 mm over ~6.5 minutes, and the edges keep moving for 10+ minutes after that, so a mesh taken right away doesn't match the bed by the first layer. Every 40 s, START_PRINT probes the Z-home spot plus the corners of the print's own footprint (from the object outlines, like the adaptive mesh) until none of them moves. A small print in the middle watches 2 spots; a full-bed print watches 5. It checks at most 18 times (12 minutes), then the print goes on.

## Hot Z re-home

**Problem:** Z homing cold, meshing hot.

**Hot Z re-home** after the soak, then a mesh with `zero_reference_position` at the Z-home spot.

## True Zero Touch and Nozzle Deep Clean

**Problem:** First-layer height depends on the probe offset.

**True Zero Touch** sets Z=0 where the nozzle itself touches the bed, measured with the load cells. A dirty nozzle would touch early, so a **Nozzle Deep Clean** on the rear edge of the bed comes first, before the glass soak, so the glass settles while it runs ([custom/nozzle_wipe.py](../custom/nozzle_wipe.py): Creality's `NOZZLE_CLEAR` from the K1 source plus extras, no wipe pads needed):

1. A random start along the strip, so old residue isn't picked up again. Both ends of the wipe are touched with the load cells (mesh off), so it presses 0.15 mm into the real surface.
2. Ooze is anchored on the PEI while heating to the filament's print temperature.
3. A hot drag down into the PEI and scrub passes on fresh lines, then a 1 mm retract.
4. Cooling to 160 °C pressed into the PEI with the fan on, so the residue sets on the bed.
5. A slow 5 mm rising peel, then a fast flick that snaps off hanging strings.

After that the nozzle stays at 150 °C until the touch. It is cleaned again before the touch only if the first clean failed.

Then the nozzle taps the bed at the mesh zero point, and that contact becomes Z=0. A bad tap (Kalico's tap quality) cleans again on its own. The Microprobe checks the result: a touch that reads early gets one more clean and touch, and after that START_PRINT falls back to the Microprobe's Z instead of trusting it.

## Nozzle growth

**Problem:** the nozzle touches the bed at 150 °C (hotter would mark the plate) but prints at 210-250 °C, and a hot nozzle is longer.

`NOZZLE_GROWTH_RUN` ([custom/nozzle_growth.py](../custom/nozzle_growth.py)) cleans the nozzle and touches the plate at 100, 125, 150 and 170 °C and back down again. The Microprobe touches the same spot each time, so what the bed does meanwhile drops out; a line through the differences is the growth per degree. A run that doesn't fit a line (plastic on the nozzle) isn't saved. ~15 min on an empty plate, best without filament. Measure again after changing the nozzle or the hotend.

From then on a first layer hotter than `reference_temp` (220 °C, where `z_offset` of `[load_cell_probe]` is right) is lifted by the growth, at most 0.05 mm and never closer to the plate. A filament with a learned Z offset (`First_Layer_Learn`) keeps that one: it was learned with the hot nozzle, so the growth is already in it. `NOZZLE_GROWTH` shows what is in use. Measured here on 2027-01-01, with filament loaded: 0.44 ±0.08 µm per degree, so +0.013 mm at 250 °C and nothing for PLA; other people found 0.5-1.1 µm.

## Microprobe position and reach

**Problem:** Where the Microprobe can reach.

The Microprobe sits **20.3 mm behind the nozzle, in line on X** (moved 2026-10-06; it used to be 33 mm to the left). The mesh covers the full width, X 5–295 × Y 20–295. Only the front ~20 mm can't be probed, and Klipper holds the front row flat there.

## Keep-out zones

**Problem:** The probe behind the nozzle hits the Z rod housings at the back.

**Keep-out zones** ([custom/keep_out.py](../custom/keep_out.py)): measured by stepping the toolhead back until ~3 mm were left. Blocked for the nozzle: back-left corner X 0–19 beyond Y 292, middle X 130–170 beyond Y 293, back-right X 266–286 beyond Y 302 and X 286+ beyond Y 287. Klipper checks the G-code moves: travel moves that would cross a zone are routed in front of it, anything else is refused before it moves. The zones are closed rectangles, and a move that starts inside one may leave it toward the front. Not checked by `[keep_out]`: homing, `FORCE_MOVE`, `SCREWS_TILT_CALCULATE` and `BED_MESH_CALIBRATE`. The Nozzle Deep Clean, the LiDAR and the bed-screw moves check their own paths against the zones (`check_segment`). The Orca printers have the same zones (the corners are cut out of the bed shape, the middle is the excluded area), so nothing gets sliced there. The end-of-print park is at Y 270, and the Nozzle Deep Clean strip is at the back-left (X 40–100), where the probe clears the frame.

## LiDAR with an open driver

**Problem:** The stock LiDAR is dead under Simple AF (Creality's hotplug script switches it off).

**LiDAR** ([custom/lidar.py](../custom/lidar.py), [custom/lidar-start.sh](../custom/lidar-start.sh)): at boot the LiDAR is kept powered and the open driver is started ([custom/lidar-direct.py](../custom/lidar-direct.py) + [custom/lidar_serial.py](../custom/lidar_serial.py), reverse-engineered serial protocol in [custom/LIDAR-NOTES.md](../custom/LIDAR-NOTES.md)). It replaced Creality's closed `cx_ai_middleware` (same socket API), which is retired since 2026-11-01: it still ships on the printer but is never started (`LIDAR_DRIVER` restarts the open driver). The plugin moves the toolhead and collects height profiles, about 1500 points across a 29 mm laser line, repeatable to 1–2 µm. Because the plate's texture doesn't move, a bare-plate scan is subtracted from every measurement. **LiDAR PA calibration** (`LIDAR_PA_CALIBRATION`) prints a test as a real print, measures it, and saves the pressure advance it finds. Everything is reduced while scanning (580 bins per profile, plain Python a row at a time), because the K1 has ~200 MB of RAM and a heavy job stalls Klipper.

## LiDAR work on a helper computer

**Problem:** The K1 has ~200 MB of RAM and a slow CPU.

**LiDAR work on a helper computer** ([helper/](../helper/)): with `service:` in `[lidar]`, a Raspberry Pi (here a Pi 4B, 1 GB) runs `lidar_service.py`. It fetches the point clouds, reduces them, stores the raw captures and runs the analysis. The K1 only moves the toolhead and forwards bytes (`custom/lidar-bridge.py`) over a direct Ethernet cable (see [pi.md](pi.md)). Without `service:` everything runs on the printer as before, and when the service can't be reached the Microprobe takes over. Klipper itself stays on the K1, so a problem with the cable or the Pi never stops a print.

## Chamber Heat Soak

**Problem:** ABS/ASA warping in a cold chamber.

**Chamber Heat Soak**: the ABS/ASA Orca profiles pass `CHAMBER_TEMP=45`. With the bed at temperature and the chamber fan held off, START_PRINT waits until the chamber air reaches that. It gives up after 30 minutes so a cold room never blocks a print. PLA/PETG pass 0 and skip it.

## Filament check

**Problem:** Printing with filament that was unloaded.

The K1 filament sensor sits before the extruder, so it still reports filament after `UNLOAD_FILAMENT`. `LOAD_FILAMENT`/`UNLOAD_FILAMENT` remember the state, and START_PRINT refuses to start (before heating or homing) until the filament is loaded again.

## Same speed for homing and probing

**Problem:** Homing and mesh probes triggering at different heights.

The Z homing speed now matches the probe speed. At 1 mm/s vs 5 mm/s they triggered 0.03 mm apart.

## Axis twist compensation

**Problem:** X-rail wobble.

**Axis twist compensation**, measured with nozzle touch against the Microprobe at 7 spots. No paper test. With the Microprobe 20 mm behind the nozzle the twist is ~0.2 mm across X (2026-10-29). `AXIS_TWIST_TOUCH_CALIBRATE` repeats it inside Klipper (forced every 300 h). Drift between its passes (bed or hotend still settling) is fitted out, and a rejected run is retried before the next print.

## MPC for the hotend

**Problem:** Hotend temperature dips when the fan changes speed.

**MPC** (Kalico) instead of PID: 0.5 °C overshoot, ±1.5 °C on a 0→100% fan step.

`MPC_CALIBRATE` runs with `USE_DELTA=1`. Kalico's default formula mixes up a time and a temperature ([PR 966](https://github.com/KalicoCrew/kalico/pull/966), still open 2026-12-23): it made the sensor look four times slower than it is, and heating from 150 to 220 °C took about 72 s because the controller braked too early.

## Bed PID and input shaper

**Problem:** The glass changes how the bed heats.

Bed PID retuned at 80 °C with the glass on. The input shaper was re-run too (now X 3hump_ei 79.2 Hz, Y mzv 44.0 Hz).

## Forced calibrations

**Problem:** Calibrations go stale.

**Forced calibration intervals**: print hours are counted, and when a calibration is due it runs automatically before the next print. Input shaper + belt data every 200 h, axis twist (load-cell method, [custom/twist_touch.py](../custom/twist_touch.py)) every 300 h, hotend MPC + bed PID every 500 h. MPC and PID measure from cold: heaters off, toolhead at Z50, part fan on until hotend and bed are at the chamber + 10 °C (never below 40 °C); after 20 minutes it gives up, the print starts and the calibration stays due. Results are used right away where Klipper allows it, and saved (SAVE_CONFIG) automatically ~5 minutes after the print ends.

## Updates

**Problem:** Updates.

A **nightly check** writes `UPDATES.md` to the config folder, and there are one-click update macros with a snapshot and automatic rollback. See [maintenance.md](maintenance.md).

## Saved values per filament and nozzle

**Problem:** pressure advance, flow and the learned Z offset differ per filament, but the slicer sends one fixed value.

[custom/filament_store.py](../custom/filament_store.py) keeps them per filament name and nozzle. START_PRINT applies what is saved for the filament in the file. A saved pressure advance replaces the first one the file sends; when the file changes it mid-print (a PA test), the file wins. `FILAMENT_STATUS` shows the values, `FILAMENT_ALIAS` lets one filament use another's.

## Guards and reports

- **Hotend guard** ([custom/hotend_guard.py](../custom/hotend_guard.py)): a stopped hotend fan or an overheating MCU switches the heater off and pauses the print.
- **Bed screw watch** ([custom/bed_screw_watch.py](../custom/bed_screw_watch.py)): follows the bed's tilt from print to print and says which screw to turn, and how far.
- **Start report** ([custom/start_report.py](../custom/start_report.py)): every print start is logged step by step in `print_starts.jsonl`; the touch screen shows it live with a countdown.
- **Nozzle check**: START_PRINT refuses a file sliced for another nozzle before anything heats.
- **Phone notifications** through Moonraker: see [pi.md](pi.md#notifications).
- **Touch screen**: a GrumpyScreen fork with these functions, see [screen/README.md](../screen/README.md).

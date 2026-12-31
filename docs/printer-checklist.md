# Printer checklist

[← README](../README.md)

Check these once on a new printer, in this order (least risky first), in standby with nothing printing. Before changing the live config, copy `/usr/data/printer_data/config/*.cfg` to a dated backup folder; "undo" for any config step means copying that back and running `RESTART`.

## Results on this printer

| Step | Result |
|---|---|
| 1 Plugins load | passed 2026-12-21 |
| 2 START_PRINT parameters | passed 2026-12-21 |
| 3 TBL gate | passed 2026-12-21 |
| 4 Hotend fan and guard | passed 2026-12-21: ~8000 rpm, `min_rpm` set to 4000 |
| 5 keep_out seam | passed 2026-12-21 |
| 6 Screws and knob direction | passed 2026-12-31: tightening lowers the corner, `cw_raises: False` |
| 7 Runout distance | **open** |
| 8 MPC from cold | **open** |
| 9 Layer wrapper | **open** |
| 10 Orca presets | passed 2026-12-22, sliced from the command line instead of the GUI |
| 11 Nozzle refusal | passed 2026-12-21 |
| 12 flush_monitor leak | passed 2026-12-21: +0.9 MB |
| 13 SSH keys only | passed 2026-12-21 |
| 14 Strip height after a re-home | passed 2026-12-21 |
| 15 Pi plug and detector | not installed |

## Steps

1. **Plugins load.** Run `custom/k1max-boot.sh links`, then `RESTART`.
   - Pass: Klipper `ready`; `custom/k1max-boot.sh check` exits 0; klippy.log has `flush_monitor: active` and no `hotend_guard: no ...` line; the plugins folder has the 12 plugins (plus `phase_correction` if installed) and no `lidar-bridge.py` or `lidar-direct.py`.
   - Undo: restore the previous `custom/`, run `links` again, `RESTART`.
2. **Pellcorp's START_PRINT passes its parameters on.** In the live `start_end.cfg`, check that `START_PRINT` calls `_SAF_START_PRINT_BEFORE_BED_MESH` with `{rawparams}`, and that `_SAF_START_PRINT_START` comes before the first `M140`/`M104`.
   - Pass: both true. Otherwise `LIDAR_PREFLIGHT` runs without the job's plate and first-layer height, and the nozzle refusal may come after heating. Read-only, no undo.
3. **TBL gate (P9).** Before deploying, `G28` and `PHASE_CORRECTION_VERIFY` (about 7 min, bed clear); keep the figures. After deploying `driver_TBL: 2` on X/Y, `RESTART`.
   - Pass: klippy.log has no new `TBL=0` warning, and `PHASE_CORRECTION_VERIFY` is at most 10 % worse than before.
   - Undo: `PHASE_CORRECTION_CALIBRATE`, then VERIFY again; if still worse, `git revert 8e6bd5a`, deploy and `RESTART`.
4. **Hotend fan tachometer and guard thresholds.** Never stop the fan by hand. `M104 S60`, wait until the hotend fan runs, then `HOTEND_GUARD_STATUS`.
   - Pass: the rpm R is shown (the tachometer is seen) and is more than twice `min_rpm` (use 1000 for this test).
   - `HOTEND_GUARD_TEST MIN_RPM=<R+5000> ACT=0`: a `would ...` answer within about 25 s, heater still at 60. With `ACT=1`: the heater target goes to 0 with a `!!` message. Then `HOTEND_GUARD_TEST CLEAR=1`.
   - Afterwards set `min_rpm` in `[hotend_guard]` to R/2, and after the first real print set `nozzle_mcu_temp_max` / `mcu_temp_max` about 15 °C above the peaks seen.
   - Undo: `HOTEND_GUARD_TEST CLEAR=1`, `M104 S0`.
5. **keep_out seam.** `G28`, `G0 Z50 F900`, `G0 X286 Y280 F3000`, then `G0 Y300`.
   - Pass: refused with `zone4`, and `M114` is unchanged. `G0 X290 Y285` then `G0 X290 Y300`: refused too. Finish with `G0 X150 Y150`.
6. **Screw positions and the knob direction.** Bed cold, plate clear, a hand on the power switch. `G28`, `G0 Z10`, then move to 19,23 / 278,23 / 248,272 / 48,272 at `F3000`, watching the Microprobe at the rear points.
   - Pass: nothing touches the rear housings; with a ruler, the spacings are 259, 200 and 249 mm (±3 mm), and the nozzle stands over the front-left screw within 5 mm. `SCREWS_TILT_CALCULATE` stops at the same spots.
   - Then `SCREWS_TILT_TOUCH LEARN=front_left CLEAN=0`, turn that screw a quarter turn clockwise, and measure again. Pass: it answers with the direction and the pitch. Set `cw_raises` in `[bed_screw_watch]` to match.
   - Undo: turn the screw back, then `SCREWS_ADJUSTED`.
7. **Runout distance (FG5).** With the filament unloaded, push filament in until `QUERY_FILAMENT_SENSOR SENSOR=<name>` reports it and mark it at the inlet; push on to the extruder gears and mark again. L is the distance between the marks.
   - Uncomment the `[filament_switch_sensor ...]` block in the *Filament check* part of `tuning.cfg` with the live section name and `runout_distance: <L-50>`, then `RESTART`.
   - Pass: `ready`; a runout test with a short leftover piece pauses after about L-50 mm while the gears still grip it.
   - Undo: comment the block out again, `RESTART`.
8. **MPC from cold.** With `Forced_Calibration` on (it is off here), `CALIBRATE_NEXT_PRINT WHAT=heaters`, then a small print.
   - Pass: before the print the heaters go off, the toolhead goes to Z50 and the part fan runs until hotend and bed are at max(chamber + 10, 40) °C (at most 20 min); then `MPC_CALIBRATE` (with `USE_DELTA=1`: expect a block heat capacity of about 14 and a sensor responsiveness of about 0.4, not 16 and 0.09) and the bed PID run. About 5 minutes after the print the results are saved, and the boot after that says they were saved.
   - Undo: restore `printer.cfg` from the config backup (or the copy `backup-printer-cfg.sh` made before the save), and switch `Forced_Calibration` back off.
9. **Layer wrapper.** `SET_PRINT_STATS_INFO` is wrapped (`_SET_PRINT_STATS_INFO_BASE`) to run the layer check. During a print the layer X/Y counter in Fluidd must still advance. Then `SET_GCODE_VARIABLE MACRO=_LIDAR_LAYER_CHECK VARIABLE=layers VALUE="[10]"` and a part with a solid top.
   - Pass: the scan at layer 10 takes at most 60 s, says "ok", and the print resumes cleanly.
   - Undo: set `layers` back to `[]`.
10. **Orca presets in the GUI.** Back up `~/.config/OrcaSlicer/user/default`, import the zip, slice a 3DBenchy with the 0.4 printer and PETG Rapid, export the G-code.
    - Pass: 5 printers and 13 filaments, each printer offers only its own processes; exactly one `START_PRINT` line with `NOZZLE=0.4 PLATE=... FILAMENT_NAME=... FILAMENT_TYPE=...` and no `[` or `{` left in it; the filaments' *Pressure advance* switch is off and exactly one `SET_PRESSURE_ADVANCE` line comes after `START_PRINT`, with the nozzle conditional resolved to a number; one `_FIRST_LAYER_AFTER` right after `SET_PRINT_STATS_INFO CURRENT_LAYER=2`.
    - Also slice once with the 1.0 printer and check that the file starts (`NOZZLE=1` or `1.0`).
    - Undo: close Orca, restore the backup folder.
11. **Nozzle refusal.** `SET_NOZZLE DIAMETER=0.4`, then start a file sliced with the 0.6 printer.
    - Pass: START_PRINT errors out naming both nozzles, both heater targets stay 0 and nothing moves after homing. No undo needed.
12. **flush_monitor leak.** Note klippy's memory (RSS in `ps`) before and after 5 `RESTART`s.
    - Pass: it grows by less than 5 MB.
    - Undo if it leaks: comment out `[flush_monitor]` in `tuning.cfg`, `RESTART`.
13. **SSH key, then keys-only.** Keep the current SSH session (A) open throughout.
    - On the PC: `ssh-keygen -t ecdsa -b 256 -f ~/.ssh/k1max_ecdsa` (not ed25519: dropbear 2019.78 rejects it). Append the `.pub` to `/usr/data/k1max/authorized_keys`, run `custom/k1max-boot.sh ssh`.
    - In a **second terminal** (B): `ssh -i ~/.ssh/k1max_ecdsa -o PasswordAuthentication=no -o PreferredAuthentications=publickey root@<printer> true`. Pass: exit 0. If not, stop here.
    - `reboot`; pass: the key still works.
    - Only then, from session A: `touch /usr/data/printer_data/config/k1max_ssh_keys_only; custom/k1max-boot.sh ssh`. This restarts dropbear (in its own session, so the restart finishes even if session A drops). Pass: within a few seconds a new key session works, `ssh -o PubkeyAuthentication=no root@<printer>` is refused, `SECURITY_STATUS` shows no SSH warning, and after a `reboot` the same holds.
    - Undo: delete the marker (in Fluidd or from session A) and run `k1max-boot.sh ssh`. Last resort: the serial console.
14. **Strip height after a re-home.** Plate clear. `NOZZLE_DEEP_CLEAN`, then `G28 Z`, then `NOZZLE_SCRUB`.
    - Pass: "Nozzle scrub skipped: no fresh strip height (Z homed since the last NOZZLE_WIPE)" and nothing moves. Then `NOZZLE_DEEP_CLEAN`, `TRUE_ZERO_TOUCH`, `NOZZLE_SCRUB`: skipped again ("Z homed" or "LOAD_CELL_PROBE HOME=Z"). This shows that Kalico's homing event and the wrapped `LOAD_CELL_PROBE` both drop the strip. No undo needed.
15. **Pi plug and detector** (only with those components). Fluidd's power menu doesn't show `_printer_plug` (if it does, don't use it there: it has no temperature check). `k1-plug off` with the hotend above 50 °C is refused. Before enabling `k1-detector`, run the memory gate from `pi/systemd/k1-detector.service` and set MemoryHigh/MemoryMax to what it prints if 512M is too small.

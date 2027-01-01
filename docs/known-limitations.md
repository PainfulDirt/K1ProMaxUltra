# Known limitations

[← README](../README.md)

- The nozzle wipe can still leave a thin string hanging off the side of the nozzle. It doesn't affect the touch (the Microprobe check shows a clean contact), and the purge line picks it up. A silicone brush at the back edge would be the proper fix.
- The LiDAR position is measured by `LIDAR_OFFSET_CALIBRATION` (a printed cross, scanned at Z3 and Z5; saved in `variables.cfg`, overrides `[lidar]`). Rerun it after changing the plate or the LiDAR mount. Lines along X read up to ~0.3 mm off in Y (see [LIDAR-NOTES](../custom/LIDAR-NOTES.md)), lines along Y are exact in X.
- `counts_per_gram` was not weighed on this printer, so load-cell forces in grams are approximate. The touch height doesn't depend on it.
- START_PRINT holds Klipper's G-code queue through its waits: the glass soak (up to 12 min), the chamber soak (up to 30 min) and the cool-down before a forced MPC/PID (up to 20 min). A cancel from Fluidd only takes effect after START_PRINT ends; an emergency stop (`M112`) works at once.
- `NOZZLE_SCRUB` refuses after every Z re-home, including the True Zero touch, so a bad tap later in START_PRINT gets no scrub: the probe's own retry and fail rules handle it. It never presses against a strip height from another Z frame.
- An update can't start during a print, but START_PRINT isn't blocked while an update runs. A print started meanwhile isn't stopped: a failed update then leaves Klipper running and asks for `update.sh --rollback` after the print.
- The LiDAR misreads thin white or translucent plastic, most of all on black PEI: see [lidar.md](lidar.md#first-layer-check).
- Kalico `nov2026` needs a patched `c_helper.so` on the K1 for long prints: see [kalico-nov2026/](../kalico-nov2026/README.md).

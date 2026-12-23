# custom/

[← README](../README.md)

Things that live outside `printer_data`. `k1max-boot.sh` recreates them at every boot (from `/etc/init.d/S54k1max`, before Klipper starts) and after every update.

## Kalico plugins

`k1max-boot.sh` links these 12 into `klipper/klippy/plugins/` (the `PLUGINS=` line at the top of the script):

| File | What it does |
|---|---|
| `twist_touch.py` | `AXIS_TWIST_TOUCH_CALIBRATE`: axis twist measured with the load cells |
| `keep_out.py` | `[keep_out]`: keeps the toolhead out of the zones where the probe hits the frame (travel goes around, anything else is refused) |
| `lidar.py` | `[lidar]`: LiDAR scans, meshes, calibrations and the LiDAR checks (`LIDAR_PREFLIGHT`, `LIDAR_SOAK`, `LIDAR_PLATE_CHECK`, ...) |
| `lidar_serial.py` | the module's serial protocol; refuses the unsafe commands (flash writes, IR type 0, watchdog). No config section: `lidar.py` and `lidar-direct.py` import it |
| `lidar_checks.py` | pure checks shared by `lidar.py` and the Pi service; imported by `lidar.py` |
| `nozzle_wipe.py` | `NOZZLE_WIPE` / `NOZZLE_SCRUB`: the Nozzle Deep Clean on the rear edge of the bed. `NOZZLE_SCRUB` uses only a strip height from the same Z frame: Z homing, `LOAD_CELL_PROBE HOME=`, `SET_KINEMATIC_POSITION`, a restart and the bed-screw commands drop it, and the scrub then refuses |
| `probe_retry.py` | `PROBE` that retries the Microprobe's rare deploy glitch |
| `filament_store.py` | per-filament, per-nozzle saved values (`FILAMENT_APPLY`, `FILAMENT_STATUS`, `FILAMENT_STORE_EXPORT`, `NOZZLE_HOURS_ADD`) |
| `start_report.py` | START_PRINT's step report (`print_starts.jsonl`), the live progress and countdown the touch screen shows, and the bed/soak tracker |
| `bed_screw_watch.py` | how far to turn each bed screw (`BED_SCREWS_*`, `SCREWS_TILT_TOUCH`); a tilt jump names the screw that moved (or both of two opposite ones). Not called `bed_screws`: Klipper ships `extras/bed_screws.py` and `extras/bed_tilt.py` |
| `hotend_guard.py` | hotend fan rpm and MCU temperatures; heater off and pause when they go bad, and kept off until the print has paused and resumed |
| `shaper_remote.py` | `SHAPER_CALIBRATE` with the calculation on the Pi (`helper/lidar_shaper.py`) |
| `phase_remote.py` | phase correction measurements and graphs calculated on the Pi (`helper/lidar_phase.py`) |
| `flush_monitor.py` | step-flush timing monitor (diagnostic, changes nothing) |

`phase_correction.cfg` is linked to `/usr/data/k1max/` only when klipper-phase-correction and Kalico's `motion_queuing` are installed.

## LiDAR daemons (never linked into Klipper)

| File | What it does |
|---|---|
| `lidar-start.sh` | keeps the LiDAR powered and starts `lidar-direct.py` and `lidar-bridge.py` if they aren't running (with `service: 127.0.0.1:<port>` in `[lidar]` it runs `helper/lidar_service.py` here instead of on the Pi); `restart` stops them first (the `LIDAR_DRIVER` macro). Started in the background by `k1max-boot.sh` |
| `lidar-direct.py` | the open LiDAR driver (replaces Creality's `cx_ai_middleware`, same JSON API on `/tmp/ai_server_uds`, plus a time stamp per frame, the module's real state and its over-temperature warning); IR camera on port 8081; log `/tmp/lidar-direct.log` |
| `lidar-camera-off.jpg` | the picture the camera endpoint returns while `LiDAR_Camera` is off |
| `lidar-bridge.py` | forwards the driver's socket to the Pi over the Ethernet cable (port 7130, only from the Pi's address) |
| `k1max-net.env` | the cable's addresses and ports (`KEY=value`, read with sed, never sourced) |
| `LIDAR-NOTES.md` | what's known about the LiDAR: hardware, socket API, serial frames, Creality's calibrations, what not to run |

## Boot and ops scripts

| File | What it does |
|---|---|
| `k1max-boot.sh` | `all` (default): plugin links, pre-push hook, eth0, SSH keys, cron, background jobs; `links`, `ssh`, `cron` or `check` (changes nothing, exit 1 on a FAIL) for one part. Keys-only SSH needs a key in `/usr/data/k1max/authorized_keys` of a type the running dropbear accepts (ECDSA or RSA on 2019.78) |
| `S54k1max` | the init script (copied to `/etc/init.d/`) |
| `k1max-lib.sh` | shared functions of the shell scripts (BusyBox sh) |
| `crontab` | update check at 4:00, cleanup once a day (tried every hour until the printer is idle); merged into root's crontab, other entries kept |
| `check-updates.sh` | checks Pellcorp and Kalico for new commits and writes `UPDATES.md` (installs nothing); `--bg`, `--boot` (waits for the clock) |
| `update.sh` | snapshot, update Pellcorp or Kalico, re-link, check Klipper, roll back on failure; used by the `PRINTER_UPDATE_*` macros. Refuses without a set clock; never stops Klipper for a rollback while a print runs or is paused; a manual `--rollback` saves the current config folder into the snapshot first |
| `cleanup.sh` | disk cleanup (logs, old backups, old G-code and only its own thumbnails when space is low); keeps the oldest `deploy-backup-*` and any marked `.keep`; `--dry-run` only lists |
| `security-check.sh` | read-only security summary, including IPv4 and IPv6 wildcard listeners (`SECURITY_STATUS`, and the `## Security` part of `UPDATES.md`) |
| `prepush-scan.sh` | secret scan of what a push would publish (also blocks dropbear key files by name: `*_ecdsa`, `*_rsa`, `*_ed25519`, `*_dss`); pre-push hook on the PC, and on the printer before the overrides are pushed |
| `backup-printer-cfg.sh` | copies `printer.cfg` and `variables.cfg` locally and to the Pi before an automatic SAVE_CONFIG |

# Follow-ups

Everything still open after the final review (M4) and its fixes (M5), as of 2026-12-21. Line numbers are from commit a583a14.

## (a) Review findings not fixed

Deferred or rejected in the fix rounds (`review/fixes-{A,B,C,D}-report.md`), with the reason:

- **Config 5 / parked _NOTIFY item, hotend_guard part:** `custom/hotend_guard.py:325-326` still replaces only `"` in the `_NOTIFY` message; `;`, `#` and `*` would cut it and its `LEVEL=`. Out of group A's scope. lidar.py and `k1_say` are fixed.
- **Config 6 / plugins note:** a 0.25 nozzle is stored under the `|0.2` keys (`tuning.cfg:1219` rounds to 2 places, the keys use `%.1f`, `custom/filament_store.py:101`). Bound by the cross-plan contract: see (b).
- **Config 7 / parked rawparams item:** START_PRINT's assumptions about Pellcorp's macros can't be checked off the printer. Covered by step 2 of the [printer checklist](docs/printer-checklist.md) (passed 2026-12-21).
- **Config 8:** START_PRINT's waits can't be cancelled (it holds the G-code mutex). A "cancel" variable can't work for the same reason. Now documented in [known limitations](docs/known-limitations.md).
- **LiDAR 5:** the layer check's expected top ignores the mesh and twist difference (`custom/lidar.py:4010`). Changing it means revisiting decision D6: see (b). Report-only, so low risk.
- **LiDAR 6:** the LiDAR camera listens on every interface (`custom/lidar-start.sh:118`, no `--camera-bind`). Rejected as proposed: binding to the cable address breaks the Fluidd LAN camera. See (c) for an optional setting.
- **LiDAR 8:** the layer check can run auto-exposure mid-print over plastic (`custom/lidar.py:2428` `_job_exposure`). Not done (budget). Planned fix: a `measure` flag so `_layer_scan` only re-applies the job's exposure; test in `tests/test_lidar_layer.py`.
- **LiDAR 9:** `helper/spike_zdrift.py:189` `cycle_script` probes a spot the LiDAR doesn't see (move to y - probe_y_offset for PROBE). Not done (budget); spike only.
- **Pi M2:** timelapse HTTP server on 0.0.0.0 with unbounded threads (`pi/k1pi/timelapse.py:532`), and the installer suggests `SPOOLMAN_HOST=0.0.0.0` (`pi/install.sh:240`). The bind default reverses decisions D7/D9: see (b). The thread cap is a small change: see (c).
- **Pi M3:** Tailscale subnet route plus `trusted_clients 192.168.50.1` gives every tailnet node printer control (`pi/install.sh:216`). Needs a decision: see (b).
- **Pi M4:** FIXED 2026-12-22 (when the notifications were switched on): `_CALIB_BOOT` collects its messages and sends them after the `cal_pending` cleanup and `_SHAPER_TREND` (test `test_boot_notifies_last`). `_NOTIFY` itself still raises when Moonraker's `notify` isn't registered; the other callers (hotend_guard after its pause, lidar.py in try, `_SHAPER_TREND` at its end) have nothing left to skip. `NOTIFY_ENABLE` needs `notifier.conf` ([docs/pi.md](docs/pi.md#notifications)).
- **Pi M5:** the detector model's sha256 is trust-on-first-use and onnxruntime is unpinned (`pi/install.sh:271`, `:287`). Needs network or the Pi to get the real hash and a tested aarch64 wheel version.
- **Pi M6 / parked FG22 item:** the FG22 verdict ignores `peak_p999`/`peak_max` (`pi/spikes/loadcell_report.py:184` `verdicts`, `:228` `_merge_noise`). Not done (budget); spike only. Fix described in fixes-C-report.
- **Parked: SKEW_SCAN `NAME=` isn't checked on the K1 side** (`custom/lidar.py:7111`); only the Pi service sees it.
- **Parked: W6 batch-2 concerns 2-4** (StateDirectory permissions shared by four Pi units, the detector URL passed through the environment). Not re-checked in M4/M5.
- **Parked: C5 removed the `microprobe.cfg` override**; every option is now set in `tuning.cfg`, but Pellcorp's backup writes the file again at every run (2026-12-22). Harmless: `tuning.cfg` wins (all 9 options checked on the printer 2026-12-23), and `tests/test_cfg_static.py` checks that it sets each of them.

Fixed in M5, listed so the parked list can be closed: NOZZLE_SCRUB straight return (B4), jump flag never naming a rear screw (B3), `_CALIB_SAVE_COMMIT` busy timing (A3), LIDAR_SOAK default spot (A7), lidar.py `_NOTIFY` sanitising (A5), config 9 latch fight (B7). Already resolved before M4: `_START_STATE` write removed, FL9 hooks (`last_result`, `module_temp`), spike scripts installed, layer check only while printing, purge check without `APPLY=1` by design.

## (b) Decisions for the user

- **Pi network exposure (M2):** keep timelapse and Spoolman on all addresses (D7/D9), or bind them to the Pi's LAN address / 127.0.0.1 behind Tailscale serve.
- **Tailscale (M3):** a Tailscale ACL that limits `192.168.50.2:7125,80` to your own devices, or drop 192.168.50.1 from Moonraker's `trusted_clients` and use `K1PI_MOONRAKER_API_KEY`.
- **`update.sh --rollback --with-config`:** today a manual rollback always restores the snapshot's config folder (after saving the current one). Should restoring config be opt-in?
- **Binary files in a push:** should `custom/prepush-scan.sh` flag every added binary file (needs an allowlist, e.g. `custom/lidar-camera-off.jpg`)? Today it blocks dropbear key files by name only.
- **0.25 nozzle (config 6):** make `SET_NOZZLE` accept one decimal only, or change the filament-store key contract to `%.2f` with old keys read as before.
- **Layer check expected top (LiDAR 5, decision D6):** keep "the expected top is where the nozzle is now", or add the mesh and twist difference (needs `layer_analyze`'s frame and twist data from the printer).
- **LiDAR camera bind (LiDAR 6):** leave it on all addresses, or add the optional setting in (c).

## (c) Suggested improvements

- **NOZZLE_SCRUB should re-touch the strip instead of refusing after a re-home** (`custom/nozzle_wipe.py:347`). Today a bad tap after True Zero gets no scrub. A touch inside the running probe session would nest probe sessions, so it needs a design that runs the touch outside it.
- **Block START_PRINT while an update runs** (needs a `tuning.cfg` change). Proposal from fixes-D-report: `[gcode_macro _K1MAX_OPS]` with `variable_busy: 0`; `update.sh` sets `busy=1` after step 6 and clears it on exit; START_PRINT raises "update running" when it is set. The macro default resets a stale flag at every Klipper start.
- **Optional `LIDAR_CAMERA_BIND`** in `custom/k1max-net.env` (empty = all addresses), passed by `lidar-start.sh` as `--camera-bind`.
- **Cap the timelapse HTTP server's threads** (`pi/k1pi/timelapse.py:532`), whatever the bind decision.
- **Auto-off can't see a non-moving shell command** started after Klipper went Idle (Moonraker doesn't expose the G-code mutex; `pi/k1pi/watch.py:31`). A flag set by such commands would close the gap.
- **Detector memory:** after the model is unloaded (`pi/k1pi/detector.py:226`), numpy and onnxruntime stay imported (tens of MB). A worker process per print would free them.
- **Small cleanups:** `_touch_restore`'s `touch_temp` parameter is unused (`custom/bed_screw_watch.py:1810`); `dropbear -h` now runs at every boot while the keys-only marker exists (`custom/k1max-boot.sh:163`, harmless); the watchdog's `sleep 1` children outlive it by up to 1 s (pre-existing).

## (d) Printer checks

The code changes above that can only be confirmed on the printer are in the [printer checklist](docs/printer-checklist.md) (steps 1-15), in order of risk, with the results so far: steps 6 (screw direction), 7, 8 and 9 are open, 15 is not installed. The M5 fixes added or changed:

- step 13: the keys-only gate and the detached dropbear restart (needs the K1's `S50dropbear`);
- step 14: the strip height is dropped by Kalico's homing event and by the wrapped `LOAD_CELL_PROBE HOME=Z` (and `register_command(cmd, None)` returns the old handler);
- step 15: Fluidd hides `_printer_plug`, and the detector memory gate (512M is a starting value).

Not in the checklist yet: that Kalico's `pause_resume` status has `is_paused` (hotend_guard falls back to the `paused` print state, `custom/hotend_guard.py:168`), and `cw_raises` for the bed screws (step 6 sets it).
